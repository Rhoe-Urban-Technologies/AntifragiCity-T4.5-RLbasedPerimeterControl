"""Read the edited network and allocate one shared green budget."""
from dataclasses import dataclass
import json
import math
from pathlib import Path

from shared_green_rl.sumo_runtime import parse_xml

SCENARIO = Path(__file__).resolve().parent.parent / "LuSTScenario-master/scenario"
NETWORK = SCENARIO / 'lust_phase_separation.net.xml'
SPECIAL = {'-4214', '-8782', '-29900', '-17072', '-12'}
GATE_YELLOW = 3.0


@dataclass
class Signal:
    tls_id: str
    states: list[str]
    durations: list[float]
    ba: list[int]
    ab: list[int]


def gate_program(net, tls_id, idle_state, region_a):
    """A gate's program for ATC (atc_api.perimeter): phase 0 is the gate's idle state (as the junction gave way before
    it had a light), 1 turns its movements into Region A yellow, 2 holds them red; its other movements stay idle. The
    gated network (built by the SUMA Data module) gives the gate one idle phase and its links (connection linkIndex)."""
    inbound = {int(c.get('linkIndex')) for c in net.findall('connection')
               if c.get('tl') == tls_id and not c.get('from', '').startswith(':')
               and c.get('from') not in region_a and c.get('to') in region_a}
    if not inbound:
        raise ValueError(f'Gate {tls_id} lets no traffic into Region A')
    yellow = ''.join('y' if i in inbound else ch for i, ch in enumerate(idle_state))
    red = ''.join('r' if i in inbound else ch for i, ch in enumerate(idle_state))
    half = (90 - GATE_YELLOW) / 2
    return [idle_state, yellow, red], [half, GATE_YELLOW, 90 - GATE_YELLOW - half]


def load_perimeter(path):
    """Read a perimeter file: Region A edges and, per light, which phase indices are B-to-A and A-to-B.

    Green phases listed in neither keep their stored durations, like clearance phases.
    """
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if not data.get('region_a_edges') or not data.get('signals'):
        raise ValueError(f'Perimeter needs region_a_edges and signals: {path}')
    return data


class SignalMapping:
    def __init__(self, min_green=5, perimeter=None, network=NETWORK):
        """Without a perimeter: the 17 reference lights and the first-green/SPECIAL rule.

        `network`: the net.xml (or .net.xml.gz) the perimeter's lights are in; LuST unless a SUMA package's is given.
        """
        self.min_green = math.ceil(min_green)
        net = parse_xml(network)
        self.signals = []
        programs = {}
        for t in net.findall('tlLogic'):
            programs.setdefault(t.get('id'), t)  # the first program per light, as before
        if perimeter is None:
            ids = json.loads((SCENARIO / 'boundary_intersections.json').read_text())['intersections']
            roles = {tls: None for tls in ids}
        else:
            roles = {s['id']: (list(s['ba_phases']), list(s['ab_phases'])) for s in perimeter['signals']}
        # a light whose mixed phases ATC separates runs the perimeter's program instead of the network's
        own = {s['id']: s['program'] for s in (perimeter or {}).get('signals', []) if s.get('program')}
        # a gate (a light added at an entry to Region A) runs a program built from its idle one
        gates = {s['id'] for s in (perimeter or {}).get('signals', []) if s.get('gate')}
        region_a = set(perimeter['region_a_edges']) if gates else set()
        for tls, role in roles.items():
            if tls not in programs:
                raise ValueError(f'Traffic light {tls} is not in the network'
                                 + (' (a gate: run on the network with the gates)' if tls in gates else ''))
            if tls in gates:
                states, durations = gate_program(net, tls, programs[tls].find('phase').get('state'), region_a)
            elif tls in own:
                states = [p['state'] for p in own[tls]]
                durations = [float(p['duration']) for p in own[tls]]
            else:
                phases = programs[tls].findall('phase')
                states = [p.get('state') for p in phases]
                durations = [float(p.get('duration')) for p in phases]
            if role is None:
                green_idx = [i for i, state in enumerate(states) if 'G' in state]
                split = 2 if tls in SPECIAL else 1
                ba, ab = green_idx[:split], green_idx[split:]
            else:
                ba, ab = role
                if not ba or not ab or set(ba) & set(ab) or not set(ba + ab) <= set(range(len(states))):
                    raise ValueError(f'Light {tls} needs distinct, existing B-to-A and A-to-B phases')
            self.signals.append(Signal(tls, states, durations, ba, ab))
        # Shared B-to-A budget bounds preserve every phase's minimum green.
        self.low = max(len(s.ba) * self.min_green for s in self.signals)
        self.high = min(self.green_budget(s) - len(s.ab) * self.min_green for s in self.signals)
        if self.min_green <= 0 or self.low > self.high:
            raise ValueError('Infeasible minimum green')

    @staticmethod
    def green_budget(signal):
        return 90 - sum(d for i, d in enumerate(signal.durations)
                        if i not in signal.ba + signal.ab)

    def plan(self, seconds):
        if not math.isfinite(seconds) or not self.low <= seconds <= self.high:
            raise ValueError(f'B-to-A budget must be within [{self.low}, {self.high}]')
        budget = round(seconds, 2)
        plans = {}
        for s in self.signals:
            durations = s.durations.copy()
            for indices, total in ((s.ba, budget), (s.ab, self.green_budget(s) - budget)):
                # Allocate integer hundredths so the phase sum stays exact.
                base, extra = divmod(round(total * 100), len(indices))
                for j, index in enumerate(indices):
                    durations[index] = (base + (j < extra)) / 100
            plans[s.tls_id] = durations
        return budget, plans
