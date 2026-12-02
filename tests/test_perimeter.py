"""The perimeter builder must reproduce the hand-made reference mapping the trainer was developed with."""
import pytest
from shapely.geometry import box

from atc_api.main import network, reference_region
from atc_api.perimeter import LightOverride, analyze
from shared_green_rl.signals import SignalMapping


@pytest.fixture(scope='module')
def reference():
    return analyze(network(), set(reference_region()))


def test_reference_finds_the_17_lights(reference):
    assert reference.valid
    assert {l.id for l in reference.lights if l.included} == {s.tls_id for s in SignalMapping().signals}
    assert all(l.status == 'ok' for l in reference.lights)
    assert reference.action_bounds == (10, 55)


def test_reference_phase_roles_match_the_manual_rule(reference):
    manual = {s.tls_id: (s.ba, s.ab) for s in SignalMapping().signals}
    for s in reference.perimeter.signals:
        assert (s.ba_phases, s.ab_phases) == manual[s.id], s.id


def test_trainer_mapping_from_perimeter_is_identical(reference):
    default = SignalMapping(5)
    built = SignalMapping(5, reference.perimeter.model_dump())
    assert (built.low, built.high) == (default.low, default.high)
    assert built.plan(32.5) == default.plan(32.5)


def test_leaving_a_light_out(reference):
    lid = reference.lights[0].id
    result = analyze(network(), set(reference_region()), {lid: LightOverride(include=False)})
    light = next(l for l in result.lights if l.id == lid)
    assert light.status == 'excluded' and not light.included
    assert lid not in {s.id for s in result.perimeter.signals}
    assert result.crossings['controlled'] < reference.crossings['controlled']


def test_a_light_without_an_ab_phase_is_an_error(reference):
    light = next(l for l in reference.lights if l.id == '-7124')  # one BA (0) and one AB (2) phase
    result = analyze(network(), set(reference_region()), {light.id: LightOverride(roles={'2': 'fixed'})})
    report = next(l for l in result.lights if l.id == light.id)
    assert report.status == 'error' and not report.included
    assert any('A→B' in m for m in report.messages)


def test_polygon_selects_edges_by_midpoint():
    net = network()
    w, s, e, n = net.bbox
    small = box(w + (e - w) * 0.45, s + (n - s) * 0.45, w + (e - w) * 0.55, s + (n - s) * 0.55)
    edges = net.edges_within(small)
    assert 0 < len(edges) < len(net.edges)
    assert all(small.contains(__import__('shapely').Point(net.edges[x].midpoint_lonlat)) for x in edges)


def test_empty_region_is_invalid():
    result = analyze(network(), set())
    assert not result.valid and result.errors


def test_mixed_phases_are_separated_for_atc():
    """A phase that gives B→A and A→B green at once becomes B→A, yellow, A→B; the next yellow keeps red what is red."""
    from types import SimpleNamespace

    from atc_api.perimeter import separate_phases

    # links 0-1 cross B→A, 2 crosses A→B, 3 crosses neither
    kinds = {0: {'ba'}, 1: {'ba'}, 2: {'ab'}, 3: set()}
    phases = [SimpleNamespace(index=0, state='GGGg', duration=40, is_green=True),
              SimpleNamespace(index=1, state='yyyy', duration=4, is_green=False)]
    program, split = separate_phases(phases, kinds)
    assert split == [0]
    assert [(st, d, own, t) for st, d, own, t in program] == [
        ('GGrg', 20, 0, False), ('yyrg', 4, 0, True), ('rrGg', 20, 0, False), ('rryy', 4, 1, False)]
    # a link that crosses both ways can't be split; an already separated program is left as it is
    assert separate_phases(phases, {0: {'ba', 'ab'}, 1: {'ba'}, 2: {'ab'}, 3: set()})[1] == []
    separated = [SimpleNamespace(index=0, state='GGrr', duration=40, is_green=True)]
    assert separate_phases(separated, kinds) == ([('GGrr', 40, 0, False)], [])


def test_signal_mapping_runs_the_perimeters_program():
    from shared_green_rl.signals import SignalMapping

    reference = SignalMapping()
    light = reference.signals[0]
    program = [{'state': st, 'duration': d} for st, d in zip(light.states, light.durations)]
    custom = SignalMapping(5, {'region_a_edges': ['x'], 'signals': [
        {'id': light.tls_id, 'ba_phases': light.ba, 'ab_phases': light.ab, 'program': program}]})
    assert custom.signals[0].states == light.states and custom.signals[0].durations == light.durations


def test_lights_without_a_common_budget_are_left_out():
    """One light needs at least 30 s B→A, another allows at most 17 s: the one that fits fewer others is left out,
    unless it was included by hand."""
    from atc_api.perimeter import LightOverride, LightReport, _leave_out_conflicts

    def light(i, lo, hi, crossings=2):
        return LightReport(id=i, location=(0, 0), crossings_in=crossings, crossings_out=0, included=True, status='ok',
                           messages=[], phases=[], green_budget=80, bounds=(lo, hi))
    a, b, c = light('a', 30, 60), light('b', 10, 17), light('c', 10, 55)
    _leave_out_conflicts([a, b, c], {})
    assert (a.included, b.included, c.included) == (True, False, True) and b.status == 'excluded'
    assert b.messages[0].startswith('Left out automatically')
    a, b, c = light('a', 30, 60), light('b', 10, 17), light('c', 10, 55)
    _leave_out_conflicts([a, b, c], {'b': LightOverride(include=True)})
    assert (a.included, b.included) == (False, True)


def test_gates_meter_unsignalised_entries(reference):
    """A gate at a priority junction where traffic enters Region A without a light: a light ATC controls."""
    candidates = reference.gate_candidates
    assert candidates and all(c.suitable for c in candidates)   # LuST's entries are priority junctions
    assert reference.gates == [] and 'gates' not in reference.perimeter.model_dump()
    assert all('gate' not in s for s in reference.perimeter.model_dump()['signals'])
    gates = [candidates[0].junction, candidates[1].junction]
    result = analyze(network(), set(reference_region()), gates=gates + ['nowhere'])
    assert result.valid and result.gates == sorted(gates)
    reports = {l.id: l for l in result.lights if l.gate}
    assert set(reports) == set(gates)
    for g in gates:
        r = reports[g]
        assert r.included and r.status == 'ok' and r.bounds == (5.0, 82.0) and r.crossings_out == 0
        assert [p.role for p in r.phases] == ['ba', 'fixed', 'ab']
    added = sum(reports[g].crossings_in for g in gates)
    assert result.crossings['controlled'] == reference.crossings['controlled'] + added
    assert result.crossings['unsignalised'] == reference.crossings['unsignalised'] - added
    assert result.action_bounds == reference.action_bounds   # a gate's range is the widest there is
    spec = result.perimeter.model_dump()
    assert spec['gates'] == sorted(gates)
    gate_signals = [s for s in spec['signals'] if s.get('gate')]
    assert {s['id'] for s in gate_signals} == set(gates)
    assert all((s['ba_phases'], s['ab_phases']) == ([0], [2]) for s in gate_signals)


def test_gates_alone_make_a_region_controllable():
    """A region whose boundary has no light at all (a city without lights) can be controlled with gates."""
    net = network()
    region = set(reference_region())
    plain = analyze(net, region, {l: LightOverride(include=False) for l in {s.tls_id for s in SignalMapping().signals}})
    assert not plain.valid
    gate = plain.gate_candidates[0].junction
    gated = analyze(net, region, {l: LightOverride(include=False) for l in {s.tls_id for s in SignalMapping().signals}},
                    gates=[gate])
    assert gated.valid and [s.id for s in gated.perimeter.signals] == [gate] and gated.action_bounds == (5, 82)


def test_gate_program_from_the_gated_network(tmp_path):
    """The trainer and the runner build a gate's program from the gated network: its idle phase, then its movements into
    Region A yellow and red; its other movements stay as they are."""
    net = tmp_path / 'gated.net.xml'
    net.write_text('''<net>
  <tlLogic id="J" type="static" programID="0" offset="0"><phase duration="90" state="GgG"/></tlLogic>
  <connection from="b1" to="a1" fromLane="0" toLane="0" tl="J" linkIndex="0"/>
  <connection from="b2" to="a1" fromLane="0" toLane="0" tl="J" linkIndex="1"/>
  <connection from="a2" to="b1" fromLane="0" toLane="0" tl="J" linkIndex="2"/>
</net>''')
    perimeter = {'region_a_edges': ['a1', 'a2'], 'signals': [{'id': 'J', 'ba_phases': [0], 'ab_phases': [2], 'gate': True}]}
    mapping = SignalMapping(5, perimeter, net)
    s = mapping.signals[0]
    assert s.states == ['GgG', 'yyG', 'rrG'] and (mapping.low, mapping.high) == (5, 82)
    budget, plans = mapping.plan(30)
    assert plans['J'] == [30, 3, 57]
