"""FastAPI app for the ATC region and traffic-light selection UI.

Run from the repository root:  uvicorn atc_api.main:app --port 8010
Conventions follow @rhoe/data: lists are {items, total}, ids are `_id` strings, 422s use FastAPI's shape
or {"code", "message"} for errors the UI explains.

The network is LuST unless a request names a Data module package (`package`): its network is then downloaded from
the Data module once and parsed once per process.
"""
from contextlib import asynccontextmanager
from functools import lru_cache
import json
from pathlib import Path
import threading
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from pydantic import BaseModel, Field, ValidationError
from shapely.geometry import shape

from atc_api import packages, settings
from atc_api.configs import ConfigStore
from atc_api.jobs import (DEMAND_PROFILES, PACKAGE_DEMAND, PROFILES, ComparisonCreate, JobCreate, JobStore,
                          TrainingSettings, kind_of, public)
from atc_api.network import Network
from atc_api.perimeter import Analysis, LightOverride, analyze
from atc_api.suggest import demand_load, route_files_of, suggest

_parsing = threading.Lock()


@lru_cache(maxsize=1)
def lust() -> Network:
    return Network(settings.NETWORK)


@lru_cache(maxsize=4)
def _package_network(sha256: str, path: str, title: str) -> Network:
    return Network(Path(path), network_id=f'net-{sha256[:12]}', name=title)


def _data_error(e: packages.DataModuleError) -> HTTPException:
    if e.status == 404:
        return HTTPException(404, detail={'code': 'unknown-package', 'message': str(e)})
    return HTTPException(502, detail={'code': 'data-module', 'message': str(e)})


def package_of(package_id: str) -> packages.Package:
    try:
        return packages.describe(package_id)
    except packages.DataModuleError as e:
        raise _data_error(e)


def network(package: str | None = None) -> Network:
    """LuST, or the network of a Data module package."""
    if package is None:
        return lust()
    pkg = package_of(package)
    try:
        path = packages.network_file(pkg)
    except packages.DataModuleError as e:
        raise _data_error(e)
    with _parsing:  # parse a large network once, even when the map asks for it three times at once
        return _package_network(pkg.net_sha256, str(path), pkg.title)


@lru_cache(maxsize=1)
def reference_region() -> list[str]:
    lines = settings.REGION_A.read_text(encoding='utf-8-sig').splitlines()
    return sorted(l.split(':', 1)[1].strip() for l in lines if l.startswith('edge:'))


store = JobStore()
configs = ConfigStore()


@asynccontextmanager
async def lifespan(app: FastAPI):
    network()  # parse once at start-up, not on the first request
    store.start()
    yield
    store.stop()


app = FastAPI(title='SUMA ATC API', version='0.1.0', lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=2048)
app.add_middleware(CORSMiddleware, allow_origins=settings.CORS_ORIGINS, allow_methods=['*'], allow_headers=['*'])


def cached_json(request: Request, body: str, tag: str) -> Response:
    """Large, unchanging GeoJSON: an ETag so the browser revalidates instead of downloading it again."""
    etag = f'"{tag}"'
    if request.headers.get('if-none-match') == etag:
        return Response(status_code=304, headers={'ETag': etag})
    return Response(body, media_type='application/geo+json', headers={'ETag': etag, 'Cache-Control': 'no-cache'})


@lru_cache(maxsize=8)
def _geojson(net: Network, kind: str) -> str:
    return json.dumps(net.edges_geojson() if kind == 'edges' else net.lights_geojson(), separators=(',', ':'))


PackageParam = Query(None, description='A Data module package id; leave out for the LuST reference network.')


# network -----------------------------------------------------------------------------------------------------

@app.get('/api/health')
def health():
    return {'status': 'ok'}


RUNNER_FILES = ('shared_green_rl/__init__.py', 'shared_green_rl/control.py', 'shared_green_rl/signals.py',
                'shared_green_rl/sumo_runtime.py', 'ddpg_agent.py')


@app.get('/api/runner')
def runner_zip():
    """ATC's runner for SUMA's runs (shared_green_rl/control.py and what it imports), as a zip the Data module puts in
    each run area with perimeter control, so a bundle runs it on a host without this repository (Python with SUMO's
    TraCI; numpy and PyTorch for a trained agent)."""
    import io
    import zipfile
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as z:
        for name in RUNNER_FILES:
            z.write(settings.ROOT / name, name)
        z.writestr('README.txt', 'ATC perimeter-control runner (the SUMA Data module runs it in place of sumo):\n'
                                 '  python shared_green_rl/control.py --help\n'
                                 'A fixed B-to-A green needs only SUMO (its TraCI). A trained agent needs numpy and torch.\n')
    return Response(buffer.getvalue(), media_type='application/zip',
                    headers={'Content-Disposition': 'attachment; filename="atc-runner.zip"'})


@app.get('/api/network')
def network_info(package: str | None = PackageParam):
    net = network(package)
    _movement_load(package)  # start reading the demand now: the gate candidates show it
    w, s, e, n = net.bbox
    pkg = package_of(package) if package else None
    return {'_id': net.id, 'name': net.name, 'bbox': [w, s, e, n], 'edges': len(net.edges),
            'traffic_lights': len(net.lights), 'cycle_seconds': settings.CYCLE_SECONDS,
            # the reference Region A and demand profiles belong to LuST
            'reference_region': pkg is None,
            'package': pkg and {'_id': pkg.id, 'title': pkg.title, 'city': pkg.city, 'stages': list(pkg.stages),
                                'network_sha256': pkg.net_sha256},
            # the demand built for it in SUMA (its own or a package built from it): what training and runs use
            'demand': _demand_or_none(pkg)}


def _demand_or_none(pkg) -> dict | None:
    if pkg is None:
        return None
    try:
        return packages.demand_of(pkg)
    except packages.DataModuleError:
        return None


@app.get('/api/packages')
def list_packages():
    """The SUMA Data module's packages, newest first: what the page's package picker offers."""
    try:
        listed = packages.listing()
    except packages.DataModuleError as e:
        raise _data_error(e)
    items = [{'_id': p['packageId'], 'title': p.get('title') or p.get('city') or p['packageId'], 'city': p.get('city'),
              'stages': p.get('stages') or [], 'built_at': p.get('builtAt'), 'parent': p.get('parent'),
              'has_demand': 'demand' in (p.get('stages') or [])} for p in listed if 'network' in (p.get('stages') or [])]
    return {'items': items, 'total': len(items)}


@app.get('/api/network/edges')
def network_edges(request: Request, package: str | None = PackageParam):
    net = network(package)
    return cached_json(request, _geojson(net, 'edges'), f'edges-{net.id}')


@app.get('/api/network/traffic-lights')
def network_lights(request: Request, package: str | None = PackageParam):
    net = network(package)
    return cached_json(request, _geojson(net, 'lights'), f'lights-{net.id}')


@app.get('/api/demand-profiles')
def demand_profiles():
    items = [p.model_dump(exclude={'option', 'path'}) | {'_id': p.id} for p in DEMAND_PROFILES]
    return {'items': items, 'total': len(items)}


# perimeter ---------------------------------------------------------------------------------------------------

class AnalyzeRequest(BaseModel):
    """Give the region one way: a drawn polygon, a list of edges, or the reference Region A (LuST only)."""
    package: str | None = Field(None, description='A Data module package id; None = the LuST reference network')
    polygon: dict | None = Field(None, description='GeoJSON Polygon or MultiPolygon geometry in lon/lat')
    region_a_edges: list[str] | None = None
    preset: Literal['reference'] | None = None
    overrides: dict[str, LightOverride] = Field(default_factory=dict)
    min_green: float = Field(5, ge=1, le=30)
    #: junctions to put a gate at (a new light metering an entry to Region A; see atc_api.perimeter)
    gates: list[str] = Field(default_factory=list, max_length=200)


def region_from(req: AnalyzeRequest, net: Network) -> set[str]:
    given = [x is not None for x in (req.polygon, req.region_a_edges, req.preset)]
    if sum(given) != 1:
        raise HTTPException(422, detail={'code': 'region-source',
                                         'message': 'Send exactly one of polygon, region_a_edges or preset.'})
    if req.preset == 'reference':
        if req.package:
            raise HTTPException(422, detail={'code': 'no-reference',
                                             'message': 'The reference Region A belongs to LuST: draw a region instead.'})
        return set(reference_region())
    if req.region_a_edges is not None:
        return set(req.region_a_edges)
    try:
        polygon = shape(req.polygon)
    except Exception:
        raise HTTPException(422, detail={'code': 'invalid-polygon', 'message': 'The region is not a valid GeoJSON polygon.'})
    if polygon.geom_type not in ('Polygon', 'MultiPolygon') or not polygon.is_valid or polygon.is_empty:
        raise HTTPException(422, detail={'code': 'invalid-polygon',
                                         'message': 'Draw a simple polygon: at least three points, edges not crossing.'})
    return net.edges_within(polygon)


@app.post('/api/perimeter/analyze', response_model=Analysis)
def perimeter_analyze(req: AnalyzeRequest):
    net = network(req.package)
    return analyze(net, region_from(req, net), req.overrides, req.min_green, req.gates, _movement_load(req.package))


class SuggestRequest(BaseModel):
    package: str | None = Field(None, description='A Data module package id; None = the LuST reference network')
    min_green: float = Field(5, ge=1, le=30)


#: (vehicles per road, per movement), by demand package ('lust': LuST's routes); packages never change
_loads: dict[str, tuple[dict, dict]] = {}
_loading = threading.Lock()
_ready: dict[str | None, dict] = {}   # vehicles per movement, by the package asked for
_warming: set[str | None] = set()


def _loads_of(package_id: str | None) -> tuple[tuple[dict, dict] | None, dict | None]:
    """Vehicles per road and per movement of the demand built for the package in SUMA (or LuST's own), and that demand;
    (None, None) while the package has no demand."""
    if package_id is None:
        key, config = 'lust', settings.SCENARIO / 'dua.static_1h_phase_separation.sumocfg'
        demand = None
    else:
        demand = _demand_or_none(package_of(package_id))
        if demand is None:
            return None, None
        key, config = demand['package_id'], None
    with _loading:
        if key not in _loads:
            if config is None:
                try:
                    config = packages.run_config(package_of(key))
                except packages.DataModuleError as e:
                    raise _data_error(e)
            moves: dict = {}
            _loads[key] = (demand_load(route_files_of(config), moves), moves)
    return _loads[key], demand


def _load_of(package_id: str | None) -> tuple[dict | None, dict | None]:
    """Vehicles per road of the package's demand, and that demand; (None, None) while it has none."""
    loads, demand = _loads_of(package_id)
    return (loads[0] if loads else None), demand


def _movement_load(package_id: str | None) -> dict | None:
    """Vehicles per movement of the package's demand once it has been read; until then None, and it is read in the
    background (a city's demand takes a while), so the analysis never waits for it."""
    if package_id in _ready:
        return _ready[package_id]
    if settings.WARM_DEMAND and package_id not in _warming:
        _warming.add(package_id)

        def warm():
            try:
                loads, _ = _loads_of(package_id)
                if loads is not None:
                    _ready[package_id] = loads[1]
            except Exception:  # no demand reachable now: try again on a later request
                pass
            finally:
                _warming.discard(package_id)
        threading.Thread(target=warm, daemon=True, name=f'demand-{package_id}').start()
    return None


@app.post('/api/perimeter/suggest')
def perimeter_suggest(req: SuggestRequest):
    """Regions A to start from (small, medium, large), each trainable: busy for their size in the package's demand (the
    one built in SUMA; without it, from the network alone) and bounded as much as possible by lights ATC controls."""
    net = network(req.package)
    load, demand = _load_of(req.package)
    items = suggest(net, load or None, req.min_green)
    return {'items': items, 'total': len(items), 'basis': 'demand' if load else 'network', 'demand': demand}


@app.get('/api/presets/reference')
def preset_reference():
    """The Region A of the existing experiments (Region_A.txt) and its 17 boundary lights."""
    return {'_id': 'reference', 'name': 'Reference Region A', 'region_a_edges': reference_region()}


# saved configurations ----------------------------------------------------------------------------------------

class ConfigCreate(AnalyzeRequest):
    """A perimeter configuration: the region and light choices (as for analyze) and the training settings. The
    server analyses it again and keeps only a perimeter that can be trained."""
    name: str = Field('', max_length=80)
    #: 'package': the package's own demand (built in the SUMA Simulate panel); for LuST a demand profile id
    demand: str = 'package'
    training: TrainingSettings = Field(default_factory=TrainingSettings)


def _count(n: int, noun: str) -> str:
    return f'{n} {noun}' if n == 1 else f'{n} {noun}s'


def _config_record(req: ConfigCreate) -> dict:
    net = network(req.package)
    pkg = package_of(req.package) if req.package else None
    if (req.demand != 'package') if pkg else (req.demand not in PROFILES):
        raise HTTPException(422, detail={'code': 'unknown-demand', 'message': (
            "A package trains on its own demand: use 'package'." if pkg else
            f'Unknown demand profile. Use one of: {", ".join(PROFILES)}.')})
    result = analyze(net, region_from(req, net), req.overrides, req.min_green, req.gates, _movement_load(req.package))
    if not result.valid:
        raise HTTPException(422, detail={'code': 'invalid-perimeter', 'message': ' '.join(result.errors) or
                                         'The selection has no controllable perimeter.'})
    _check_gates(req.gates, result, pkg)
    signals = len(result.perimeter.signals)
    region = ({'polygon': req.polygon} if req.polygon else {'preset': 'reference'} if req.preset
              else {'region_a_edges': result.region_a_edges})
    return {
        'name': req.name.strip() or f'{_count(signals, "light")} · {_count(result.region_edge_count, "road")}',
        'package_id': req.package,
        'network': {'_id': net.id, 'name': net.name, 'sha256': pkg.net_sha256 if pkg else None},
        'region': region,
        'overrides': {k: v.model_dump(exclude_defaults=True) for k, v in req.overrides.items()},
        'min_green': req.min_green,
        'demand': req.demand,
        'training': req.training.model_dump() | {'min_green': req.min_green},
        'perimeter': result.perimeter.model_dump(),
        # new lights at entries to Region A: every run with this configuration (and its baseline) uses the gated network
        'gates': result.gates,
        'summary': {'signals': signals, 'region_edge_count': result.region_edge_count,
                    'region_length_km': result.region_length_km, 'action_bounds': result.action_bounds,
                    'crossings': result.crossings, 'gates': len(result.gates)},
    }


def _check_gates(gates: list[str], result: Analysis, pkg) -> None:
    """Gates must be suitable entries of the region, and need a package: the Data module builds the network with them."""
    if not gates:
        return
    if pkg is None:
        raise HTTPException(422, detail={'code': 'invalid-gate', 'message': (
            'Gates need a SUMA package: the Data module builds the network with them.')})
    wrong = sorted(set(gates) - set(result.gates))
    if wrong:
        candidate = {c.junction: c for c in result.gate_candidates}.get(wrong[0])
        why = candidate.reason if candidate else 'no traffic enters Region A there without a light'
        raise HTTPException(422, detail={'code': 'invalid-gate', 'message': (
            f'No gate can go at junction {wrong[0]}: {why}' + (f' (and {len(wrong) - 1} more)' if len(wrong) > 1 else ''))})


@app.get('/api/configs')
def list_configs(package: str | None = Query(None, description="Only the configurations for this package's network")):
    items = configs.all()
    if package:
        sha = package_of(package).net_sha256
        items = [c for c in items if c['network']['sha256'] == sha]
    return {'items': items, 'total': len(items)}


@app.get('/api/configs/{config_id}')
def get_config(config_id: str):
    config = configs.get(config_id)
    if config is None:
        raise HTTPException(404, 'Configuration not found')
    return config


@app.post('/api/configs', status_code=201)
def create_config(req: ConfigCreate):
    return configs.save(_config_record(req))


@app.put('/api/configs/{config_id}')
def update_config(config_id: str, req: ConfigCreate):
    if configs.get(config_id) is None:
        raise HTTPException(404, 'Configuration not found')
    return configs.save(_config_record(req), config_id)


# training jobs -----------------------------------------------------------------------------------------------

def _package_scenario(package_id: str, gates: list[str] | None = None):
    """The run configuration of the demand built for the package in SUMA (its own, or a package built from it), downloaded:
    what a training job on the package runs. With gates: the same on the network with the gates (from the Data module)."""
    demand = _demand_or_none(package_of(package_id))
    if demand is None:
        raise HTTPException(422, detail={'code': 'no-demand', 'message': (
            f"Package {package_id} has no routed demand yet: build it in SUMA's Simulate panel first.")})
    try:
        config = packages.run_config(package_of(demand['package_id']))
        if gates:
            config = packages.gated_config(config, packages.gated_network(package_of(demand['package_id']), gates))
        return config
    except packages.DataModuleError as e:
        if e.status == 422:
            raise HTTPException(422, detail={'code': 'invalid-gate', 'message': str(e)})
        raise _data_error(e)


@app.post('/api/training-jobs', status_code=201)
def create_job(spec: JobCreate):
    result = analyze(network(spec.package), set(spec.region_a_edges), spec.overrides, spec.training.min_green, spec.gates)
    if not result.valid:
        raise HTTPException(422, detail={'code': 'invalid-perimeter', 'message': ' '.join(result.errors) or
                                         'The selection has no controllable perimeter.'})
    _check_gates(spec.gates, result, package_of(spec.package) if spec.package else None)
    summary = dict(region_edge_count=result.region_edge_count, region_length_km=result.region_length_km,
                   signals=[s.id for s in result.perimeter.signals], action_bounds=result.action_bounds,
                   crossings=result.crossings)
    if result.gates:
        summary['gates'] = result.gates
    scenario = _package_scenario(spec.package, result.gates) if spec.package else None
    job = store.create(spec, result.perimeter, summary, scenario)
    store.tick()  # start now if a slot is free
    return public(store.get(job['_id']), store)


class ConfigTraining(BaseModel):
    """Train a saved configuration: on `package` (a package with routed demand and the configuration's network; default
    the configuration's own package), optionally over another window (`begin`, `duration`: the period the runs it will
    control simulate, so the agent learns on the same horizon)."""
    name: str | None = Field(None, max_length=80)
    package: str | None = None
    begin: int | None = Field(None, ge=0, le=86400)
    duration: int | None = Field(None, ge=90, le=24 * 3600)


@app.post('/api/configs/{config_id}/training-jobs', status_code=201)
def train_config(config_id: str, req: ConfigTraining | None = None):
    """A training job for a saved configuration: its Region A, light roles and training settings, on its package's own
    demand (a LuST configuration: on its demand profile)."""
    config = get_config(config_id)
    req = req or ConfigTraining()
    package = req.package or config['package_id']
    if package and package != config['package_id'] and package_of(package).net_sha256 != config['network']['sha256']:
        raise HTTPException(422, detail={'code': 'atc-network', 'message': (
            f'Package {package} has another road network than the configuration "{config["name"]}".')})
    training = config['training'] | {k: v for k, v in (('begin', req.begin), ('duration', req.duration)) if v is not None}
    try:
        spec = JobCreate(name=req.name or config['name'], region_a_edges=config['perimeter']['region_a_edges'],
                         overrides=config['overrides'], demand_profile=PACKAGE_DEMAND if package else config['demand'],
                         training=training, package=package, config_id=config_id, gates=config.get('gates') or [])
    except ValidationError as e:
        raise HTTPException(422, detail={'code': 'invalid-training', 'message': e.errors()[0]['msg']})
    return create_job(spec)


@app.get('/api/training-jobs')
def list_jobs(status: str | None = None, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
              config: str | None = Query(None, description='Only the jobs started from this saved configuration')):
    jobs = [j for j in store.all('training') if (status is None or j['status'] == status)
            and (config is None or j['spec'].get('config_id') == config)]
    items = [public(j, store) for j in jobs[(page - 1) * page_size: page * page_size]]
    return {'items': items, 'total': len(jobs)}


def _job_or_404(job_id: str, kind: str = 'training') -> dict:
    job = store.get(job_id)
    if job is None or kind_of(job) != kind:
        raise HTTPException(404, 'Training job not found' if kind == 'training' else 'Comparison not found')
    return job


@app.get('/api/training-jobs/{job_id}')
def get_job(job_id: str):
    job = _job_or_404(job_id)
    return public(job, store) | {'rounds': store.rounds(job_id)}


@app.get('/api/training-jobs/{job_id}/perimeter')
def get_job_perimeter(job_id: str):
    _job_or_404(job_id)
    return json.loads((store.folder(job_id) / 'perimeter.json').read_text(encoding='utf-8'))


@app.get('/api/training-jobs/{job_id}/agent')
def get_job_agent(job_id: str):
    """The trained agent as it is now (agent.pt, written after each round): what perimeter control runs with."""
    _job_or_404(job_id)
    path = store.agent_checkpoint(job_id)
    if path is None:
        raise HTTPException(404, detail={'code': 'no-agent', 'message': 'This training job has no trained agent yet.'})
    return FileResponse(path, media_type='application/octet-stream', filename=f'{job_id}-agent.pt')


@app.get('/api/training-jobs/{job_id}/log')
def get_job_log(job_id: str, lines: int = Query(200, ge=1, le=2000)):
    _job_or_404(job_id)
    return {'lines': store.log_tail(job_id, lines)}


@app.post('/api/training-jobs/{job_id}/cancel')
def cancel_job(job_id: str):
    job = _job_or_404(job_id)
    if job['status'] not in ('queued', 'running'):
        raise HTTPException(409, detail={'code': 'not-active', 'message': f'The job is already {job["status"]}.'})
    return public(store.cancel(job_id), store)


# comparisons with fixed-time control -------------------------------------------------------------------------

@app.post('/api/training-jobs/{job_id}/comparisons', status_code=201)
def create_comparison(job_id: str, spec: ComparisonCreate):
    """Run the job's agent (as it is now) and fixed-time budgets on the same demand and seeds (D4.5, 5.1)."""
    training = _job_or_404(job_id)
    try:
        job = store.create_comparison(training, spec)
    except ValueError as e:
        raise HTTPException(422, detail={'code': 'invalid-comparison', 'message': str(e)})
    store.tick()
    return public(store.get(job['_id']), store)


@app.get('/api/comparisons')
def list_comparisons(training_job: str | None = None, page: int = Query(1, ge=1),
                     page_size: int = Query(20, ge=1, le=100)):
    jobs = [j for j in store.all('comparison') if training_job is None or j['spec']['training_job_id'] == training_job]
    items = [public(j, store) | {'results': store.comparison_results(j)['summary']}
             for j in jobs[(page - 1) * page_size: page * page_size]]
    return {'items': items, 'total': len(jobs)}


@app.get('/api/comparisons/{job_id}')
def get_comparison(job_id: str):
    job = _job_or_404(job_id, 'comparison')
    return public(job, store) | {'results': store.comparison_results(job)}


@app.get('/api/comparisons/{job_id}/log')
def get_comparison_log(job_id: str, lines: int = Query(200, ge=1, le=2000)):
    _job_or_404(job_id, 'comparison')
    return {'lines': store.log_tail(job_id, lines)}


@app.post('/api/comparisons/{job_id}/cancel')
def cancel_comparison(job_id: str):
    job = _job_or_404(job_id, 'comparison')
    if job['status'] not in ('queued', 'running'):
        raise HTTPException(409, detail={'code': 'not-active', 'message': f'The comparison is already {job["status"]}.'})
    return public(store.cancel(job_id), store)
