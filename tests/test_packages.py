"""A Data module package as the network, and saved configurations. The Data module is faked: its package is the
LuST network under a package id, so the reference Region A gives a known, trainable perimeter."""
from pathlib import Path
import shutil

import pytest
from fastapi.testclient import TestClient

from atc_api import packages, settings
from atc_api.main import app, reference_region, store

PACKAGE = 'luxembourg-0123456789ab'
DEMAND = 'luxembourg-demand000001'  # the package SUMA's Simulate panel built PACKAGE's demand into
SHA = 'ab' * 32


@pytest.fixture
def client(monkeypatch):
    def fake_get(path, timeout=30):
        if path == f'/packages/{PACKAGE}/files':
            return [{'path': 'manifest.json', 'sha256': None, 'role': 'manifest'},
                    {'path': 'network/luxembourg.net.xml', 'sha256': SHA, 'role': 'net'}]
        if path == '/packages':
            return [{'packageId': PACKAGE, 'city': 'luxembourg', 'title': 'Luxembourg', 'stages': ['network', 'zone'], 'builtAt': '2026-11-26T09:00'},
                    {'packageId': DEMAND, 'city': 'luxembourg', 'title': 'Luxembourg', 'stages': ['network', 'zone', 'demand'],
                     'parent': PACKAGE, 'builtAt': '2026-11-26T10:00'}]
        if path == f'/packages/{DEMAND}/files':
            return [{'path': 'network/luxembourg.net.xml', 'sha256': SHA, 'role': 'net'}]
        if path == f'/packages/{DEMAND}':
            return {'stages': [{'stage': 'demand', 'params': {'begin_s': 21600, 'end_s': 64800, 'standard': {'name': 'lux'}},
                                'record': {'vehicles': 1234}}]}
        raise packages.DataModuleError(f'{path}: not found', 404)

    monkeypatch.setattr(packages, '_get', fake_get)
    monkeypatch.setattr(packages, 'network_file', lambda pkg: settings.NETWORK)
    packages.describe.cache_clear()
    with TestClient(app) as c:
        yield c
    packages.describe.cache_clear()
    shutil.rmtree(settings.CONFIGS_DIR, ignore_errors=True)


def test_package_network(client):
    info = client.get('/api/network', params={'package': PACKAGE}).json()
    assert info['name'] == 'Luxembourg' and info['_id'] == f'net-{SHA[:12]}' and not info['reference_region']
    assert info['package']['network_sha256'] == SHA
    edges = client.get('/api/network/edges', params={'package': PACKAGE})
    assert len(edges.json()['features']) == info['edges']
    r = client.get('/api/network', params={'package': 'nowhere-000'})
    assert r.status_code == 404 and r.json()['detail']['code'] == 'unknown-package'


def test_reference_region_is_lust_only(client):
    r = client.post('/api/perimeter/analyze', json={'package': PACKAGE, 'preset': 'reference'})
    assert r.status_code == 422 and r.json()['detail']['code'] == 'no-reference'
    r = client.post('/api/perimeter/analyze', json={'package': PACKAGE, 'region_a_edges': reference_region()})
    assert r.status_code == 200 and len(r.json()['perimeter']['signals']) == 17


def test_save_and_update_a_configuration(client):
    body = {'package': PACKAGE, 'region_a_edges': reference_region(), 'min_green': 6,
            'training': {'episodes': 10, 'duration': 1800}}
    r = client.post('/api/configs', json=body)
    assert r.status_code == 201, r.text
    saved = r.json()
    assert saved['name'] == '17 lights · %d roads' % saved['summary']['region_edge_count']
    assert saved['training']['min_green'] == 6 and saved['network']['sha256'] == SHA
    assert len(saved['perimeter']['signals']) == 17 and saved['demand'] == 'package'

    listed = client.get('/api/configs', params={'package': PACKAGE}).json()
    assert [c['_id'] for c in listed['items']] == [saved['_id']]

    again = client.put(f'/api/configs/{saved["_id"]}', json=body | {'name': 'Centre'}).json()
    assert again['_id'] == saved['_id'] and again['name'] == 'Centre' and again['created_at'] == saved['created_at']
    assert client.get(f'/api/configs/{saved["_id"]}').json()['name'] == 'Centre'


def test_configuration_must_be_trainable(client):
    r = client.post('/api/configs', json={'package': PACKAGE, 'region_a_edges': ['--30244#0']})
    assert r.status_code == 422 and r.json()['detail']['code'] == 'invalid-perimeter'
    r = client.post('/api/configs', json={'package': PACKAGE, 'region_a_edges': reference_region(), 'demand': 'baseline'})
    assert r.status_code == 422 and r.json()['detail']['code'] == 'unknown-demand'
    assert client.put('/api/configs/000000000000', json={'package': PACKAGE, 'preset': 'reference'}).status_code == 404


def test_training_a_configuration_on_its_package(client, monkeypatch):
    # the package's run configuration: LuST's own here (the fake package's network is LuST's)
    lust_config = settings.SCENARIO / 'dua.static_1h_phase_separation.sumocfg'
    monkeypatch.setattr(packages, 'run_config', lambda pkg: lust_config)
    saved = client.post('/api/configs', json={'package': PACKAGE, 'region_a_edges': reference_region(),
                                              'training': {'episodes': 3, 'generators': 2}}).json()
    r = client.post(f'/api/configs/{saved["_id"]}/training-jobs', json={'package': PACKAGE})
    assert r.status_code == 201, r.text
    job = r.json()
    assert job['config_id'] == saved['_id'] and job['package_id'] == PACKAGE and job['demand_profile'] == "The package's demand"
    cmd = store.command(store.get(job['_id']))
    assert cmd[cmd.index('--scenario') + 1] == str(lust_config) and cmd[cmd.index('--episodes') + 1] == '3'
    assert '--extra-routes' not in cmd and '--route-files' not in cmd
    listed = client.get('/api/training-jobs', params={'config': saved['_id']}).json()
    assert [j['_id'] for j in listed['items']] == [job['_id']]
    assert client.get('/api/training-jobs', params={'config': 'other'}).json()['total'] == 0
    r = client.get(f'/api/training-jobs/{job["_id"]}/agent')
    assert r.status_code == 404 and r.json()['detail']['code'] == 'no-agent'
    client.post(f'/api/training-jobs/{job["_id"]}/cancel')


def test_training_needs_the_package_demand(client, monkeypatch):
    monkeypatch.setattr(packages, 'demand_of', lambda pkg: None)
    saved = client.post('/api/configs', json={'package': PACKAGE, 'region_a_edges': reference_region()}).json()
    r = client.post(f'/api/configs/{saved["_id"]}/training-jobs')
    assert r.status_code == 422 and r.json()['detail']['code'] == 'no-demand'


def test_training_over_the_runs_period_and_the_runner(client, monkeypatch):
    import io
    import zipfile
    monkeypatch.setattr(packages, 'run_config', lambda pkg: settings.SCENARIO / 'dua.static_1h_phase_separation.sumocfg')
    saved = client.post('/api/configs', json={'package': PACKAGE, 'region_a_edges': reference_region()}).json()
    r = client.post(f'/api/configs/{saved["_id"]}/training-jobs', json={'package': PACKAGE, 'begin': 21600, 'duration': 43200})
    assert r.status_code == 201, r.text
    cmd = store.command(store.get(r.json()['_id']))
    assert cmd[cmd.index('--begin') + 1] == '21600' and cmd[cmd.index('--duration') + 1] == '43200'  # a 12 h episode
    client.post(f'/api/training-jobs/{r.json()["_id"]}/cancel')
    bad = client.post(f'/api/configs/{saved["_id"]}/training-jobs', json={'package': PACKAGE, 'duration': 100})
    assert bad.status_code == 422
    z = zipfile.ZipFile(io.BytesIO(client.get('/api/runner').content))
    assert 'shared_green_rl/control.py' in z.namelist() and 'ddpg_agent.py' in z.namelist()


def test_the_demand_built_in_suma(client):
    """A zones package's demand is the one SUMA built from it (a child package): shown with the network, listed."""
    info = client.get('/api/network', params={'package': PACKAGE}).json()
    assert info['demand'] == {'package_id': DEMAND, 'title': 'Luxembourg', 'vehicles': 1234, 'begin_s': 21600, 'end_s': 64800,
                              'standard': 'lux', 'scale': None, 'built_at': '2026-11-26T10:00'}
    assert client.get('/api/network').json()['demand'] is None  # LuST
    listed = client.get('/api/packages').json()['items']
    assert [p['_id'] for p in listed] == [DEMAND, PACKAGE] and listed[0]['has_demand'] and not listed[1]['has_demand']


def test_suggested_perimeters_are_trainable(client, monkeypatch):
    """Suggestions from the package's demand (stubbed: busy roads in the reference Region A), each one trainable."""
    from atc_api import main
    monkeypatch.setattr(packages, 'run_config', lambda pkg: settings.SCENARIO / 'dua.static_1h_phase_separation.sumocfg')
    busy = {e: 100.0 for e in reference_region()}
    monkeypatch.setattr(main, 'demand_load', lambda files, moves=None: busy)
    main._loads.clear()
    r = client.post('/api/perimeter/suggest', json={'package': PACKAGE})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['basis'] == 'demand' and body['demand']['package_id'] == DEMAND and body['total'] >= 1
    for s in body['items']:
        a = client.post('/api/perimeter/analyze', json={'package': PACKAGE, 'polygon': s['polygon']}).json()
        assert a['valid'] and a['region_edge_count'] == s['region_edge_count'] and s['lights'] >= 1
        assert s['size'] in ('small', 'medium', 'large') and 0 <= s['controlled_share'] <= 1 and s['demand_density'] > 0
    main._loads.clear()


def test_a_configuration_with_gates_trains_on_the_gated_network(client, monkeypatch, tmp_path):
    """Gates (new lights at entries to Region A) are saved with the configuration, and its training runs on the network
    with the gates that the Data module builds."""
    import json
    import xml.etree.ElementTree as ET
    config = tmp_path / 'run' / 'baseline.sumocfg'
    config.parent.mkdir()
    config.write_text('<configuration><input><net-file value="../network/x.net.xml"/>'
                      '<route-files value="r.rou.xml"/></input></configuration>')
    gated = tmp_path / 'gated' / '0123456789ab.net.xml.gz'
    asked = []
    monkeypatch.setattr(packages, 'run_config', lambda pkg: config)
    monkeypatch.setattr(packages, 'gated_network', lambda pkg, gates: asked.append(sorted(gates)) or gated)
    analysis = client.post('/api/perimeter/analyze', json={'package': PACKAGE, 'region_a_edges': reference_region()}).json()
    gates = [c['junction'] for c in analysis['gate_candidates'][:2]]
    assert all(c['inbound_demand'] is None for c in analysis['gate_candidates'])  # the demand is not read in tests

    r = client.post('/api/configs', json={'package': PACKAGE, 'region_a_edges': reference_region(), 'gates': gates})
    assert r.status_code == 201, r.text
    saved = r.json()
    assert saved['gates'] == sorted(gates) and saved['summary']['gates'] == 2 and saved['perimeter']['gates'] == sorted(gates)
    assert len(saved['perimeter']['signals']) == 19

    job = client.post(f'/api/configs/{saved["_id"]}/training-jobs', json={'package': PACKAGE}).json()
    assert asked == [sorted(gates)] and job['perimeter']['gates'] == sorted(gates)
    scenario = Path(store.get(job['_id'])['scenario'])
    assert scenario.parent == config.parent and scenario != config
    assert ET.parse(scenario).getroot().find('input/net-file').get('value') == '../gated/0123456789ab.net.xml.gz'
    assert ET.parse(scenario).getroot().find('input/route-files').get('value') == 'r.rou.xml'
    perimeter = json.loads((store.folder(job['_id']) / 'perimeter.json').read_text())
    assert perimeter['gates'] == sorted(gates) and sum(1 for s in perimeter['signals'] if s.get('gate')) == 2
    client.post(f'/api/training-jobs/{job["_id"]}/cancel')


def test_gates_must_be_entries_and_need_a_package(client):
    r = client.post('/api/configs', json={'package': PACKAGE, 'region_a_edges': reference_region(), 'gates': ['nowhere']})
    assert r.status_code == 422 and r.json()['detail']['code'] == 'invalid-gate'
    gate = client.post('/api/perimeter/analyze', json={'preset': 'reference'}).json()['gate_candidates'][0]['junction']
    r = client.post('/api/configs', json={'preset': 'reference', 'demand': 'baseline', 'gates': [gate]})
    assert r.status_code == 422 and r.json()['detail']['code'] == 'invalid-gate'
