"""Packages of the SUMA Data module (antifragicity-data): what ATC needs from one, through its HTTP API only.

Packages are immutable, so a package's description is read once per process. Its network is downloaded once and
kept by the checksum its manifest pins: a package and the one its demand was built into share the network, so they
share the download, the parsed network and the saved configurations.

    outputs/packages/<sha256[:16]>/<city>.net.xml
    outputs/packages/<sha256[:16]>/gated/<gates hash>.net.xml.gz    the network with gates (gated_network)
"""
from dataclasses import dataclass
from functools import lru_cache
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import threading
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import urlopen
import xml.etree.ElementTree as ET

from atc_api import settings

PACKAGE_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$')
_download = threading.Lock()


class DataModuleError(Exception):
    """The Data module could not be reached, or answered with an error (`status`: its HTTP status, else None)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Package:
    id: str
    title: str
    city: str
    stages: tuple[str, ...]
    net_path: str          # in the package
    net_sha256: str


def _get(path: str, timeout: float = 30):
    try:
        with urlopen(f'{settings.DATA_URL}{path}', timeout=timeout) as r:
            return json.load(r)
    except HTTPError as e:
        raise DataModuleError(f'The Data module answered {e.code} for {path}.', e.code) from e
    except (URLError, OSError) as e:
        raise DataModuleError(f'The Data module ({settings.DATA_URL}) is not reachable: {e}.') from e


@lru_cache(maxsize=64)
def describe(package_id: str) -> Package:
    """The package's title, stages and network file. Errors are not cached: a package may appear later."""
    if not PACKAGE_ID.match(package_id):
        raise DataModuleError(f'{package_id!r} is not a package id.', 404)
    files = _get(f'/packages/{quote(package_id)}/files')
    net = next((f for f in files if f.get('role') == 'net' and f.get('sha256')), None)
    if net is None:
        raise DataModuleError(f'Package {package_id} has no road network.', 404)
    listed = next((p for p in _get('/packages') if p.get('packageId') == package_id), {})
    return Package(id=package_id, title=listed.get('title') or listed.get('city') or package_id,
                   city=listed.get('city') or '', stages=tuple(listed.get('stages') or ()),
                   net_path=net['path'], net_sha256=net['sha256'])


def _fetch(package_id: str, path: str, target: Path, sha256: str | None) -> Path:
    """A package file, downloaded to `target` unless it is there, checked against the manifest's checksum."""
    if target.is_file():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + '.part')
    digest = hashlib.sha256()
    try:
        with urlopen(f'{settings.DATA_URL}/packages/{quote(package_id)}/files/{quote(path)}', timeout=300) as r, \
                part.open('wb') as out:
            while chunk := r.read(1 << 20):
                digest.update(chunk)
                out.write(chunk)
    except (URLError, OSError) as e:
        part.unlink(missing_ok=True)
        raise DataModuleError(f'Could not download {path} of {package_id}: {e}.') from e
    if sha256 and digest.hexdigest() != sha256:
        part.unlink(missing_ok=True)
        raise DataModuleError(f'{path} of {package_id} does not match its manifest checksum.')
    part.replace(target)
    return target


def network_file(package: Package) -> Path:
    """The package's net.xml, downloaded on first use and checked against the manifest's checksum."""
    target = settings.PACKAGES_DIR / package.net_sha256[:16] / Path(package.net_path).name
    with _download:  # the map asks for the network, its roads and its lights at once
        return _fetch(package.id, package.net_path, target, package.net_sha256)


def run_config(package: Package) -> Path:
    """The package's own run configuration (run/baseline.sumocfg: network, routed demand, vehicle types, transit),
    with the files it loads, downloaded once into outputs/packages/<sha16>/<package id>/ under their package paths, so
    SUMO (and the trainer) can run it as it is. DataModuleError 404 when the package has no routed demand."""
    info = _get(f'/packages/{quote(package.id)}/run')
    block = info['run']
    shas = {f['path']: f.get('sha256') for f in _get(f'/packages/{quote(package.id)}/files')}
    root = settings.PACKAGES_DIR / package.net_sha256[:16] / package.id
    with _download:
        for path in [block['net'], *block.get('routes', []), *block.get('additional', [])]:
            _fetch(package.id, path, root / path, shas.get(path))
        config = root / block.get('config', 'run/baseline.sumocfg')
        if not config.is_file():
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text(info['sumocfg'], encoding='utf-8')
    return config


def gated_network(package: Package, gates: list[str]) -> Path:
    """The package's network with gates at these junctions (new lights metering entries to Region A), as the Data module
    builds it (GET /packages/{id}/gated-network): downloaded once per (network, gates), checked against the checksum it
    sends. DataModuleError 422 (its message) when a junction can't take a gate."""
    names = sorted(set(gates))
    key = hashlib.sha256(','.join(names).encode()).hexdigest()[:12]
    target = settings.PACKAGES_DIR / package.net_sha256[:16] / 'gated' / f'{key}.net.xml.gz'
    if target.is_file():
        return target
    url = f'{settings.DATA_URL}/packages/{quote(package.id)}/gated-network?gates={quote(",".join(names))}'
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + '.part')
    with _download:
        try:
            with urlopen(url, timeout=900) as r, part.open('wb') as out:  # the first request builds it (netconvert)
                expected = r.headers.get('X-Network-Sha256')   # of the network itself (uncompressed)
                while chunk := r.read(1 << 20):
                    out.write(chunk)
        except HTTPError as e:
            part.unlink(missing_ok=True)
            try:
                message = json.load(e).get('detail', {}).get('message')
            except Exception:
                message = None
            raise DataModuleError(message or f'The Data module answered {e.code} for the gated network.', e.code) from e
        except (URLError, OSError) as e:
            part.unlink(missing_ok=True)
            raise DataModuleError(f'Could not download the gated network of {package.id}: {e}.') from e
        digest = hashlib.sha256()
        with gzip.open(part) as f:
            while chunk := f.read(1 << 20):
                digest.update(chunk)
        if expected and digest.hexdigest() != expected:
            part.unlink(missing_ok=True)
            raise DataModuleError(f'The gated network of {package.id} does not match its checksum.')
        part.replace(target)
    return target


def gated_config(config: Path, net: Path) -> Path:
    """A copy of a run configuration, next to it (its demand and other inputs resolve as before), that loads `net`."""
    tree = ET.parse(config)
    tree.getroot().find('input/net-file').set('value', os.path.relpath(net, config.parent))
    target = config.with_name(f'{config.stem}.{net.name.split(".")[0]}.sumocfg')
    tree.write(target, encoding='utf-8', xml_declaration=True)
    return target


def listing() -> list[dict]:
    """The Data module's packages (newest first), as its GET /packages lists them."""
    return sorted(_get('/packages'), key=lambda p: p.get('builtAt') or '', reverse=True)


def demand_of(package: Package) -> dict | None:
    """The demand a package trains and runs on: its own routed demand, or (it holds none) the newest package built from it
    (at any depth: network → zones → demand) that has routed demand on the same network: SUMA's Simulate panel builds the
    demand into a new package. None while no demand has been built."""
    listed = listing()
    children: dict[str, list[dict]] = {}
    for p in listed:
        children.setdefault(p.get('parent'), []).append(p)
    found, todo = [], [p for p in listed if p.get('packageId') == package.id]
    while todo:
        p = todo.pop()
        if 'demand' in (p.get('stages') or []):
            found.append(p)
        todo += children.get(p.get('packageId'), [])
    # its own demand first, else the newest descendant's
    own = [p for p in found if p['packageId'] == package.id]
    for p in own + sorted([p for p in found if p['packageId'] != package.id], key=lambda x: x.get('builtAt') or '', reverse=True):
        if describe(p['packageId']).net_sha256 != package.net_sha256:
            continue
        stage = next((st for st in _get(f"/packages/{quote(p['packageId'])}").get('stages', []) if st.get('stage') == 'demand'), None)
        if stage is None:
            continue
        params, record = stage.get('params') or {}, stage.get('record') or {}
        standard = params.get('standard')
        return {
            'package_id': p['packageId'],
            'title': p.get('title') or p.get('city') or p['packageId'],
            'vehicles': record.get('vehicles'),
            'begin_s': params.get('begin_s', 0),
            'end_s': params.get('end_s', 43200),
            'standard': standard.get('name') if isinstance(standard, dict) else standard,
            'scale': params.get('scale'),
            'built_at': p.get('builtAt'),
        }
    return None
