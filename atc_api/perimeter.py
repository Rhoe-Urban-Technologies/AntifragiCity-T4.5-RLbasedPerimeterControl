"""Perimeter analysis: from a Region A selection to the lights the agent can control and their phase roles.

A light can be part of the perimeter when it controls a movement that crosses the A/B boundary. Each green
phase (uppercase G, as in the trainer) is classified from the movements it gives priority green to:

- `ba`: only B-to-A crossings (plus any A-to-A / B-to-B movements);
- `ab`: only A-to-B crossings;
- `mixed`: both directions at once. ATC separates it while it controls the light (`separate_phases`): the phase
  becomes a B-to-A phase, a yellow for the movements that stop, and an A-to-B phase (the light's program for ATC,
  `PerimeterSignal.program`; the network is not changed and the light runs its own program when not controlled);
- `none`: no crossing at all. Kept at its fixed duration, except at a light that only lets traffic into Region A:
  there it takes the green the B-to-A phases don't use (the "rest", like an A-to-B phase), so the light meters inflow.

The user can override the role of any green phase (`ba`, `ab` or `fixed`) and leave lights out. The action bounds
follow `shared_green_rl.signals.SignalMapping`: every service phase gets at least `min_green` seconds and the
cycle stays 90 seconds, so the same numbers come out when the trainer loads the perimeter.

Gates. Traffic that enters Region A at a junction without a light can't be metered, so the perimeter leaks there. A gate
is a new traffic light at such an entry (an infrastructure scenario, as in the gating literature): the analysis lists
the entries (`gate_candidates`, busiest first) and the chosen ones (`gates`) become lights ATC controls. Only priority
junctions are suitable (a signal at a right-before-left corner or an all-way stop is not plausible). The network with
the gates is built by the SUMA Data module, and every run compared with a controlled one (baseline, disruption) runs on
it too, the gates idle: one phase that gives way as the junction does today. Under control a gate gives its movements
into Region A the shared B-to-A budget, then a yellow and red for the rest of the cycle; its other movements stay as they
are. The trainer and the runner build that program from the gated network (`shared_green_rl.signals`).
"""
from collections import defaultdict
import math
from typing import Literal

from pydantic import BaseModel, Field, model_serializer

from atc_api.network import Network
from atc_api.settings import CYCLE_SECONDS

Role = Literal['ba', 'ab', 'fixed']


class LightOverride(BaseModel):
    include: bool | None = None
    #: phase index (as a string, JSON keys) -> role; only for green phases
    roles: dict[str, Role] = Field(default_factory=dict)


class PhaseReport(BaseModel):
    index: int
    state: str
    duration: float
    green: bool
    detected: Literal['ba', 'ab', 'mixed', 'none'] | None   # None for clearance / non-service phases
    role: Literal['ba', 'ab', 'fixed']
    overridden: bool = False
    #: the light's own phase this one was split from (a mixed phase ATC separates); None: the light's own phase
    split_from: int | None = None


class LightReport(BaseModel):
    id: str
    location: tuple[float, float]
    crossings_in: int       # B-to-A movements this light controls
    crossings_out: int      # A-to-B movements this light controls
    included: bool
    status: Literal['ok', 'warning', 'error', 'excluded']
    messages: list[str]
    phases: list[PhaseReport]
    green_budget: float     # cycle minus phases that keep their duration
    bounds: tuple[float, float] | None    # this light's feasible B-to-A budget
    #: a gate: a new light at an entry without one (not in the network yet; its phases stand for its movements into A)
    gate: bool = False


class GateCandidate(BaseModel):
    """A junction without a light where traffic enters Region A: where a gate could meter it."""
    junction: str
    location: tuple[float, float]
    inbound_crossings: int          # movements into Region A there
    inbound_demand: float | None    # vehicles making them in the package's demand (None: not known yet)
    roads: list[str]                # the roads from Region B they come from
    suitable: bool
    reason: str | None


class ProgramPhase(BaseModel):
    state: str
    duration: float


class PerimeterSignal(BaseModel):
    id: str
    ba_phases: list[int]
    ab_phases: list[int]
    #: the program ATC runs at this light (its mixed phases separated); None: the network's own program
    program: list[ProgramPhase] | None = None
    #: a gate: phase 0 lets its movements into Region A go, 1 is their yellow, 2 their red (built from the gated network)
    gate: bool = False

    @model_serializer(mode='wrap')
    def _without_gate(self, handler):
        data = handler(self)
        if not self.gate:
            data.pop('gate', None)  # perimeters without gates stay as they were
        return data


class PerimeterSpec(BaseModel):
    """The file the trainer reads with --perimeter."""
    version: int = 1
    network: str
    region_a_edges: list[str]
    signals: list[PerimeterSignal]
    #: the gates (junction ids): the perimeter runs on the network with them (see the module's docstring)
    gates: list[str] = Field(default_factory=list)

    @model_serializer(mode='wrap')
    def _without_gates(self, handler):
        data = handler(self)
        if not self.gates:
            data.pop('gates', None)
        return data


class Analysis(BaseModel):
    region_a_edges: list[str]
    region_edge_count: int
    region_length_km: float
    lights: list[LightReport]
    crossings: dict[str, int]   # controlled / other_lights / unsignalised (distinct boundary movements)
    action_bounds: tuple[float, float] | None
    min_green: int
    valid: bool
    errors: list[str]
    perimeter: PerimeterSpec | None
    #: junctions without a light where traffic enters Region A, busiest first
    gate_candidates: list[GateCandidate] = Field(default_factory=list)
    #: the chosen gates that are suitable entries of this Region A: lights in `lights`
    gates: list[str] = Field(default_factory=list)


def _side(edge: str, region_a: set[str]) -> str:
    return 'A' if edge in region_a else 'B'


YELLOW_S = 3.0  # the yellow ATC puts between a separated B-to-A and A-to-B phase, unless the light has its own


GATE_YELLOW_S = 3.0  # a gate's yellow between its B-to-A green and red
GATE_JUNCTIONS = {'priority', 'priority_stop'}
_NOT_A_GATE = {
    'traffic_light': 'Already a traffic light, which doesn\'t signal this movement.',
    'traffic_light_unregulated': 'Already a traffic light, which doesn\'t signal this movement.',
    'traffic_light_right_on_red': 'Already a traffic light, which doesn\'t signal this movement.',
    'right_before_left': 'A minor junction where traffic gives way to the right: a signal here is not plausible.',
    'left_before_right': 'A minor junction where traffic gives way to the left: a signal here is not plausible.',
    'allway_stop': 'An all-way stop: a signal here is not plausible.',
    'zipper': 'A merge (zipper) where lanes join.',
    'rail_crossing': 'A railway crossing.',
    'rail_signal': 'A railway signal.',
    'unregulated': 'The network gives this junction no right of way.',
}


def gate_candidates(network: Network, region_a: set[str], movement_load: dict | None = None) -> dict[str, GateCandidate]:
    """The junctions without a light where movements enter Region A, busiest first (else the most movements). A movement
    happens at the junction its road from Region B ends at."""
    inbound: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for pair, tl in network.movements.items():
        if tl is None and pair[0] not in region_a and pair[1] in region_a:
            inbound[network.edges[pair[0]].to_node].append(pair)
    out = []
    for jid, pairs in inbound.items():
        j = network.junctions.get(jid)
        kind = j.type if j else ''
        suitable = kind in GATE_JUNCTIONS
        demand = round(sum(movement_load.get(p, 0) for p in pairs), 1) if movement_load is not None else None
        out.append(GateCandidate(
            junction=jid, location=network.to_lonlat([j.xy])[0] if j else network.edges[pairs[0][0]].lonlat[-1],
            inbound_crossings=len(pairs), inbound_demand=demand, roads=sorted({f for f, _ in pairs}), suitable=suitable,
            reason=None if suitable else _NOT_A_GATE.get(kind, f'A {kind or "unknown"} junction: not a place for a signal.')))
    out.sort(key=lambda c: (-(c.inbound_demand or 0), -c.inbound_crossings, c.junction))
    return {c.junction: c for c in out}


def _gate_report(candidate: GateCandidate, min_green: int) -> LightReport:
    """A gate as a light of the analysis: its movements into Region A green for the B-to-A budget, a yellow, then red."""
    n = candidate.inbound_crossings
    budget = CYCLE_SECONDS - GATE_YELLOW_S
    half = round(budget / 2, 2)
    phases = [
        PhaseReport(index=0, state='G' * n, duration=half, green=True, detected='ba', role='ba'),
        PhaseReport(index=1, state='y' * n, duration=GATE_YELLOW_S, green=False, detected=None, role='fixed'),
        PhaseReport(index=2, state='r' * n, duration=budget - half, green=True, detected='none', role='ab'),
    ]
    roads = ', '.join(candidate.roads[:3]) + (' …' if len(candidate.roads) > 3 else '')
    note = (f'A gate: a new traffic light at this entry (today a priority junction), metering the {n} movement'
            f'{"s" if n != 1 else ""} into Region A from {roads}. They get the shared B→A budget, then '
            f'{GATE_YELLOW_S:g} s of yellow and red for the rest of the cycle; the junction\'s other movements give way '
            'as today. The baseline and the disruption run with the gate too, idle (giving way as today).')
    return LightReport(id=candidate.junction, location=candidate.location, crossings_in=n, crossings_out=0, included=True,
                       status='ok', messages=[note], phases=phases, green_budget=budget,
                       bounds=(float(min_green), budget - min_green), gate=True)


def _greens(state: str) -> set[int]:
    return {i for i, ch in enumerate(state) if ch in 'Gg'}


def separate_phases(phases, link_kind: dict[int, set[str]]) -> tuple[list[tuple[str, float, int, bool]], list[int]]:
    """The light's program with every mixed green phase (priority green for B-to-A and A-to-B crossings at once)
    split into a B-to-A phase, a yellow for the movements that stop, and an A-to-B phase. A link stays green where it
    was unless it crosses the other way; the yellow after the A-to-B phase keeps red what is already red. Returns
    [(state, duration, own phase index)] and the own phases that were split. A phase with a link that crosses both
    ways (one signal for both directions) can't be separated and stays as it is. The fourth item is True for the yellows
    added between the separated phases (a transition, never a service phase, though movements green in both phases stay
    green in it)."""
    out: list[list] = []
    split: list[int] = []
    yellow_s = next((ph.duration for ph in phases if 'y' in ph.state.lower() and 'G' not in ph.state), YELLOW_S)
    after: str | None = None  # the A-to-B phase just added: the next phase's yellows end where it is red
    for ph in phases:
        state = ph.state
        if after is not None and not ph.is_green:
            state = ''.join('r' if ch in 'yY' and i not in _greens(after) else ch for i, ch in enumerate(state))
        after = None
        kinds = [link_kind.get(i, set()) for i, ch in enumerate(ph.state) if ch == 'G']
        if ph.is_green and set().union(*kinds) == {'ba', 'ab'} and not any(k == {'ba', 'ab'} for k in kinds):
            ba = ''.join('r' if ch in 'Gg' and 'ab' in link_kind.get(i, set()) else ch for i, ch in enumerate(ph.state))
            ab = ''.join('r' if ch in 'Gg' and 'ba' in link_kind.get(i, set()) else ch for i, ch in enumerate(ph.state))
            yellow = ''.join('y' if a in 'Gg' and b not in 'Gg' else 'r' if b in 'Gg' and a not in 'Gg' else b for a, b in zip(ba, ab))
            half = round(ph.duration / 2, 2)
            out += [[ba, half, ph.index, False], [yellow, yellow_s, ph.index, True], [ab, round(ph.duration - half, 2), ph.index, False]]
            split.append(ph.index)
            after = ab
        else:
            out.append([state, ph.duration, ph.index, False])
    if after is not None and out and not any(ch == 'G' for ch in out[0][0]):  # the program wraps round to a yellow
        out[0][0] = ''.join('r' if ch in 'yY' and i not in _greens(after) else ch for i, ch in enumerate(out[0][0]))
    return [tuple(x) for x in out], split


def _leave_out_conflicts(chosen: list[LightReport], overrides: dict[str, LightOverride]) -> None:
    """The lights share one B-to-A budget, so their ranges must overlap. When they don't, keep the largest group that can
    share one (ties: the most boundary crossings) and leave the others out, saying why. A light the user included by
    hand stays in: if those conflict, the analysis reports it."""
    if not chosen or max(l.bounds[0] for l in chosen) <= min(l.bounds[1] for l in chosen):
        return
    forced = [l for l in chosen if (overrides.get(l.id) or LightOverride()).include is True]

    def fits(l, x):
        return l.bounds[0] <= x <= l.bounds[1]

    candidates = sorted({v for l in chosen for v in l.bounds})
    scored = [(sum(fits(l, x) for l in chosen), sum(l.crossings_in + l.crossings_out for l in chosen if fits(l, x)), x)
              for x in candidates if all(fits(l, x) for l in forced)]
    if not scored:
        return  # the lights included by hand conflict: the error below names them
    *_, x = max(scored)
    keep = [l for l in chosen if fits(l, x)]
    low, high = max(l.bounds[0] for l in keep), min(l.bounds[1] for l in keep)
    for l in chosen:
        if not fits(l, x):
            l.included, l.status = False, 'excluded'
            l.messages.insert(0, f'Left out automatically: its B→A range ({l.bounds[0]:g}–{l.bounds[1]:g} s) has no '
                                 f'time in common with the other lights\' ({low:g}–{high:g} s), and they share one budget. '
                                 'Turn it on by hand to control it instead of them, or lower the minimum green.')


def analyze(network: Network, region_a: set[str], overrides: dict[str, LightOverride] | None = None,
            min_green: float = 5, gates: list[str] | None = None, movement_load: dict | None = None) -> Analysis:
    """`gates`: junctions to put a gate at (those that are not suitable entries of this Region A are dropped);
    `movement_load`: vehicles per movement (from road, to road) in the demand, for the gate candidates."""
    overrides = overrides or {}
    mg = math.ceil(min_green)
    errors: list[str] = []
    unknown = region_a - network.edges.keys()
    if unknown:
        errors.append(f'{len(unknown)} Region A edges are not in the network (e.g. {sorted(unknown)[0]}).')
        region_a = region_a & network.edges.keys()
    if not region_a:
        errors.append('Region A is empty: draw a region that contains at least one road.')
    elif len(region_a) == len(network.edges):
        errors.append('Region A contains the whole network, so there is no boundary to control.')

    def crossing(pair):
        a, b = _side(pair[0], region_a), _side(pair[1], region_a)
        return 'ba' if (a, b) == ('B', 'A') else 'ab' if (a, b) == ('A', 'B') else None

    lights: list[LightReport] = []
    programs: dict[str, list[ProgramPhase]] = {}  # the lights whose phases ATC separates
    for light in network.lights.values():
        link_kind = {i: {crossing(p) for p in pairs} - {None} for i, pairs in light.links.items()}
        n_in = sum(1 for pairs in light.links.values() for p in pairs if crossing(p) == 'ba')
        n_out = sum(1 for pairs in light.links.values() for p in pairs if crossing(p) == 'ab')
        if not (n_in or n_out):
            continue  # not on this perimeter
        override = overrides.get(light.id, LightOverride())
        messages: list[str] = []
        notes: list[str] = []  # information: they don't make a light "partly controllable"
        phases: list[PhaseReport] = []
        program, split = separate_phases(light.phases, link_kind)
        for own in split:
            notes.append(f'Phase {own} served B→A and A→B at once: ATC separates it (B→A, yellow, A→B) while it '
                         'controls this light.')
        detected_of = {}
        for index, (state, duration, own, transition) in enumerate(program):
            if 'G' not in state or transition:
                continue
            kinds = set().union(*(link_kind.get(i, set()) for i, ch in enumerate(state) if ch == 'G'))
            detected_of[index] = 'mixed' if kinds == {'ba', 'ab'} else kinds.pop() if kinds else 'none'
        # a light that only lets traffic in: its phases without a crossing take the rest (it meters inflow)
        inflow_only = 'ba' in detected_of.values() and 'ab' not in detected_of.values()
        for index, (state, duration, own, _) in enumerate(program):
            origin = own if split else None
            if index not in detected_of:
                phases.append(PhaseReport(index=index, state=state, duration=duration, green=False,
                                          detected=None, role='fixed', split_from=origin))
                continue
            detected = detected_of[index]
            default = detected if detected in ('ba', 'ab') else 'ab' if inflow_only and detected == 'none' else 'fixed'
            role = override.roles.get(str(index), default)
            phases.append(PhaseReport(index=index, state=state, duration=duration, green=True,
                                      detected=detected, role=role, overridden=role != default, split_from=origin))
            ph = phases[-1]
            if detected == 'none' and default == 'ab' and role == 'ab':
                notes.append(f'Phase {ph.index} serves no boundary crossing: at this light, which only lets traffic '
                             'into Region A, it takes the green the B→A phases don\'t use.')
            elif detected == 'mixed' and role == 'fixed':
                messages.append(f'Phase {ph.index} serves B→A and A→B at once, so it keeps its {ph.duration:g} s. '
                                'Separate those movements in the network to control it.')
            elif detected == 'none' and role == 'fixed':
                messages.append(f'Phase {ph.index} serves no boundary crossing and keeps its {ph.duration:g} s.')
            elif role != default:
                serves = {'ba': 'B→A', 'ab': 'A→B', 'mixed': 'both directions', 'none': 'no crossing'}[detected]
                given = {'ba': 'the B→A budget', 'ab': 'the A→B share', 'fixed': 'its fixed duration'}[role]
                messages.append(f'Phase {ph.index} serves {serves} but was set by hand to {given}.')
        ba = [p.index for p in phases if p.role == 'ba']
        ab = [p.index for p in phases if p.role == 'ab']
        budget = CYCLE_SECONDS - sum(p.duration for p in phases if p.role == 'fixed')
        problems = []
        if not ba:
            problems.append('No B→A phase to give the shared budget to.')
        if not ab:
            problems.append('No A→B phase to give the remaining green to.')
        bounds = None
        if ba and ab:
            low, high = len(ba) * mg, budget - len(ab) * mg
            if low > high:
                problems.append(f'{len(ba) + len(ab)} service phases at {mg} s minimum don\'t fit in the '
                                f'{budget:g} s of green this light has.')
            else:
                bounds = (float(low), float(high))
        # A light with problems can't be controlled; otherwise it's in unless the user left it out.
        if problems:
            included, status = False, 'error'
        elif override.include is False:
            included, status = False, 'excluded'
        else:
            included, status = True, 'warning' if messages else 'ok'
        lights.append(LightReport(id=light.id, location=light.lonlat, crossings_in=n_in, crossings_out=n_out,
                                  included=included, status=status, messages=problems + messages + notes, phases=phases,
                                  green_budget=budget, bounds=bounds))
        if split:
            programs[light.id] = [ProgramPhase(state=st, duration=d) for st, d, _, _ in program]

    candidates = gate_candidates(network, region_a, movement_load) if region_a else {}
    chosen_gates = sorted({g for g in gates or () if g in candidates and candidates[g].suitable})
    lights += [_gate_report(candidates[g], mg) for g in chosen_gates]
    lights.sort(key=lambda l: (not l.included, l.id))
    included = {l.id for l in lights if l.included}
    counts = {'controlled': 0, 'other_lights': 0, 'unsignalised': 0}
    for pair, tl in network.movements.items():
        if crossing(pair):
            gated = tl is None and crossing(pair) == 'ba' and network.edges[pair[0]].to_node in chosen_gates
            counts['controlled' if tl in included or gated else 'other_lights' if tl else 'unsignalised'] += 1

    bounds = None
    chosen = [l for l in lights if l.included]
    _leave_out_conflicts(chosen, overrides)
    chosen = [l for l in lights if l.included]
    if region_a and not chosen:
        errors.append('No traffic light on this boundary can be controlled. Include at least one, or add a gate at an entry.')
    if chosen:
        low = max(l.bounds[0] for l in chosen)
        high = min(l.bounds[1] for l in chosen)
        if low > high:
            tight = min(chosen, key=lambda l: l.bounds[1])
            errors.append(f'The lights have no common B→A budget: one needs at least {low:g} s, but light {tight.id} '
                          f'allows at most {high:g} s. Leave a light out or lower the minimum green.')
        else:
            bounds = (low, high)

    valid = not errors and bounds is not None
    edges = [network.edges[e] for e in region_a]
    return Analysis(
        region_a_edges=sorted(region_a), region_edge_count=len(region_a),
        region_length_km=round(sum(e.length for e in edges) / 1000, 1),
        lights=lights, crossings=counts, action_bounds=bounds, min_green=mg, valid=valid, errors=errors,
        perimeter=PerimeterSpec(network=network.id, region_a_edges=sorted(region_a), gates=chosen_gates, signals=[
            PerimeterSignal(id=l.id, ba_phases=[p.index for p in l.phases if p.role == 'ba'],
                            ab_phases=[p.index for p in l.phases if p.role == 'ab'], program=programs.get(l.id),
                            gate=l.gate)
            for l in chosen]) if valid else None,
        gate_candidates=list(candidates.values()), gates=chosen_gates)
