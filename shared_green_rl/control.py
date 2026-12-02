"""Run one SUMO configuration under perimeter control: ATC's runner for the SUMA pipeline's response runs.

The SUMA Data module (antifragicity-data, sim/resources/run.py) starts this in place of `sumo` for an ATC response
run, with the same configuration, seed and output prefix and the same extra SUMO options (its progress log). The
configuration is used as it is: network, demand, a disruption's closures, the 5-minute outputs. SUMO is started
through TraCI and, every 90 s control cycle inside the control window, the perimeter's lights get one shared B-to-A
green budget: a trained agent's (deterministic, no exploration noise) or a fixed one, allocated as in training
(signals.SignalMapping). Outside the window every light runs its own program. The run goes on to the configuration's
end, so SUMO writes all its outputs as in a plain run.

    python -m shared_green_rl.control -c scenarios/x/x.sumocfg --seed 23 --output-prefix ../../runs/x/ \\
        --perimeter perimeter.json --agent agent.pt [--control-begin 25200 --control-end 39600] \\
        [-- --no-step-log false --step-log.period 300]

The control window can be as long as the run (hours, a day): every cycle in it is controlled. The agent's time input
(elapsed / time scale, as in training) runs over the longer of its trained episode (--episode-length) and the window,
so a window longer than the agent's episodes stretches it and never saturates it; --time-scale sets it outright. A fixed
budget needs only Python's standard library and SUMO's TraCI; a trained agent also needs numpy and PyTorch.

It can also be run as a file (python .../shared_green_rl/control.py ...). Next to SUMO's outputs (the output prefix,
relative to the configuration's folder, as SUMO resolves it) it writes:

    atc_control.json    the controller, the perimeter's lights, the window, the action range, status and totals
    atc_cycles.csv      one row per cycle (90 s; shorter at the window's edges and the end): time at its end,
                        controlled (1/0), ba_green_s, n_a and n_b (vehicles in Region A and outside at its end),
                        arrived (trips completed in it), running_veh_s (vehicle-seconds simulated in it)
    atc_perimeter.json  the perimeter file the run used (Region A's edges, the lights and their phase roles)
"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import shutil
import signal
import sys

if __package__ in (None, ''):  # run as a file: put the repository on the path, for shared_green_rl and ddpg_agent
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shared_green_rl.signals import SignalMapping, load_perimeter
from shared_green_rl.sumo_runtime import load_regions, load_traci, measure_accumulation, parse_xml, write_json

CYCLE = 90
CONTROL_FILE = 'atc_control.json'
CYCLES_FILE = 'atc_cycles.csv'
PERIMETER_FILE = 'atc_perimeter.json'
FIELDS = ['time', 'controlled', 'ba_green_s', 'n_a', 'n_b', 'arrived', 'running_veh_s']


def seconds(text):
    """A SUMO time value: seconds, or h:m:s."""
    if text is None:
        return None
    parts = [float(p) for p in str(text).split(':')]
    return sum(v * 60 ** i for i, v in enumerate(reversed(parts)))


def option(args, *names):
    """The value of a SUMO option in an argument list (`--end 100`, `--end=100`), or None."""
    for i, a in enumerate(args):
        for n in names:
            if a == n and i + 1 < len(args):
                return args[i + 1]
            if a.startswith(n + '='):
                return a.split('=', 1)[1]
    return None


def configuration(config: Path, extra: list[str]):
    """The configuration's network (absolute path) and its begin and end, the command line's taking precedence."""
    root = parse_xml(config).getroot()

    def value(section, name):
        e = root.find(f'{section}/{name}')
        return e.get('value') if e is not None else None

    net = option(extra, '-n', '--net-file') or value('input', 'net-file')
    if not net:
        raise ValueError(f'{config} names no net-file')
    begin = seconds(option(extra, '-b', '--begin') or value('time', 'begin')) or 0.0
    end = seconds(option(extra, '-e', '--end') or value('time', 'end'))
    if end is None:
        raise ValueError(f'{config} has no end time: perimeter control needs one')
    return (config.parent / net.split(',')[0]).resolve(), begin, end


def output_folder(config: Path, prefix: str | None) -> tuple[Path, str]:
    """Where SUMO writes this configuration's outputs, and the file-name prefix it adds. SUMO prepends the prefix to
    each output's (relative) name and puts the configuration's folder in front, as text: so does this."""
    target = Path(f'{config.parent}/{prefix or ""}x')
    return target.parent.resolve(), target.name[:-1]


class Fixed:
    def __init__(self, seconds_):
        self.seconds = seconds_

    def act(self, state):
        return self.seconds

    def describe(self):
        return {'type': 'fixed', 'fixed_s': self.seconds}


class Agent:
    """A trained agent's deterministic policy (no exploration noise, no learning), as in evaluate.py."""

    def __init__(self, path):
        try:
            import numpy as np
            import torch
            from ddpg_agent import DDPG
        except ImportError as e:
            raise SystemExit(f'A trained agent needs numpy and PyTorch in this Python ({sys.executable}): {e}. '
                             'Install them (pip install numpy torch), or run with a fixed B-to-A green.') from e
        torch.set_num_threads(1)
        self.np = np
        self.path = Path(path)
        self.agent = DDPG.load(self.path)

    def act(self, state):
        return float(self.agent.choose_action(self.np.asarray(state, dtype=self.np.float32), noise_std=0)[0])

    def describe(self):
        return {'type': 'agent', 'agent': self.path.name,
                'agent_sha256': hashlib.sha256(self.path.read_bytes()).hexdigest()}


def _stop(signum, frame):
    raise KeyboardInterrupt  # SIGTERM from the Data module's Stop: close SUMO and leave a failed status


def run(args, extra: list[str]) -> dict:
    config = Path(args.config).resolve()
    net, begin, end = configuration(config, extra)
    w0 = max(begin, args.control_begin if args.control_begin is not None else begin)
    w1 = min(end, args.control_end if args.control_end is not None else end)
    if w1 - w0 < CYCLE:
        raise ValueError(f'The control window {w0:g}–{w1:g} s is shorter than one {CYCLE} s cycle')
    perimeter = load_perimeter(args.perimeter)
    mapping = SignalMapping(args.min_green, perimeter, net)
    edges, region_a = load_regions(net, None, perimeter['region_a_edges'])
    controller = Agent(args.agent) if args.agent else Fixed(args.fixed)
    if isinstance(controller, Fixed) and not mapping.low <= args.fixed <= mapping.high:
        raise ValueError(f'A fixed B-to-A green must be within [{mapping.low:g}, {mapping.high:g}] s for this perimeter')
    # the agent's time input: over its trained episode, stretched to the window when the window is longer
    time_scale = args.time_scale or max(args.episode_length or 0, w1 - w0)
    scale = [args.state_scale] * 2 + [args.derivative_scale] * 4 + [time_scale]

    def scaled(values):
        return [v / d for v, d in zip(values, scale)]

    folder, name_prefix = output_folder(config, args.output_prefix)
    folder.mkdir(parents=True, exist_ok=True)
    out = lambda name: folder / f'{name_prefix}{name}'  # noqa: E731 (next to SUMO's outputs, with their prefix)
    shutil.copyfile(args.perimeter, out(PERIMETER_FILE))
    summary = {
        'version': 1, 'status': 'running', 'controller': controller.describe(),
        'network': net.name, 'signals': [s.tls_id for s in mapping.signals],
        'region_a_edges': len(region_a), 'window': [w0, w1], 'cycle_s': CYCLE, 'min_green': mapping.min_green,
        'action_bounds': [mapping.low, mapping.high], 'time_scale': time_scale,
        'sumo': {'config': str(config), 'seed': args.seed, 'begin': begin, 'end': end},
    }
    if perimeter.get('gates'):  # new lights at entries to Region A: the configuration's network has them
        summary['gates'] = list(perimeter['gates'])
    write_json(out(CONTROL_FILE), summary)

    binary = shutil.which(args.sumo) or args.sumo
    traci = load_traci(binary)
    command = [binary, '-c', str(config)]
    if args.seed is not None:
        command += ['--seed', str(args.seed)]
    if args.output_prefix:
        command += ['--output-prefix', args.output_prefix]
    command += extra
    label = summary['controller'].get('agent') or f"fixed {summary['controller'].get('fixed_s'):g} s"
    print(f'ATC: {label} on {len(mapping.signals)} lights, Region A {len(region_a)} edges, control {w0:g}–{w1:g} s',
          flush=True)

    previous = signal.signal(signal.SIGTERM, _stop)
    rows, started, totals = [], False, {'arrived': 0, 'running_veh_s': 0}
    with out(CYCLES_FILE).open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        try:
            traci.start(command)
            started = True
            if traci.simulation.getDeltaT() != 1:
                raise ValueError('Perimeter control expects one-second SUMO steps')
            tls = traci.trafficlight
            programs = {s.tls_id: tls.getProgram(s.tls_id) for s in mapping.signals}
            counts = measure_accumulation(traci, edges, region_a)
            n = [float(counts['A']), float(counts['B'])]
            dn = [0.0, 0.0]
            state = scaled(n + dn + dn + [0.0])
            controlling = False
            t = traci.simulation.getTime()
            while t < end:
                cycle = w0 <= t and t + CYCLE <= w1
                if cycle:
                    state[-1] = min(t - w0, time_scale) / time_scale
                    budget = min(max(float(controller.act(state)), mapping.low), mapping.high)
                    budget, plans = mapping.plan(budget)
                    for s in mapping.signals:
                        phases = [tls.Phase(d, st) for d, st in zip(plans[s.tls_id], s.states)]
                        tls.setProgramLogic(s.tls_id, tls.Logic('shared_green', 0, 0, phases))
                        tls.setProgram(s.tls_id, 'shared_green')
                        tls.setPhase(s.tls_id, 0)
                        tls.setPhaseDuration(s.tls_id, phases[0].duration)
                    controlling = True
                elif controlling:  # the window is over: every light back on its own program
                    for tls_id, program in programs.items():
                        tls.setProgram(tls_id, program)
                    controlling = False
                # a cycle, or up to the window's start or the next whole cycle, or the end
                stop = t + CYCLE if cycle else min(end, t + CYCLE, w0 if t < w0 else end)
                running = arrived = 0
                while traci.simulation.getTime() < stop:
                    traci.simulationStep()
                    running += traci.vehicle.getIDCount()
                    arrived += traci.simulation.getArrivedNumber()
                counts = measure_accumulation(traci, edges, region_a)
                new = [float(counts['A']), float(counts['B'])]
                diff = [a - b for a, b in zip(new, n)]
                state = scaled(new + diff + [a - b for a, b in zip(diff, dn)] + [0.0])
                dn, n = diff, new
                t = traci.simulation.getTime()
                row = {'time': t, 'controlled': int(cycle), 'ba_green_s': budget if cycle else '',
                       'n_a': int(n[0]), 'n_b': int(n[1]), 'arrived': arrived, 'running_veh_s': running}
                writer.writerow(row)
                f.flush()
                rows.append(row)
                totals['arrived'] += arrived
                totals['running_veh_s'] += running
            summary.update(status='finished', cycles=len(rows), controlled_cycles=sum(r['controlled'] for r in rows),
                           totals=totals)
        except BaseException as e:
            summary.update(status='failed', error=f'{type(e).__name__}: {e}', cycles=len(rows))
            raise
        finally:
            if started:
                try:
                    traci.close()
                except Exception:  # SUMO already gone (stopped, crashed)
                    pass
            signal.signal(signal.SIGTERM, previous)
            write_json(out(CONTROL_FILE), summary)
    return summary


def parser():
    p = argparse.ArgumentParser(description='Run a SUMO configuration with ATC perimeter control (TraCI).',
                                epilog='Arguments after "--" go to SUMO as they are.')
    p.add_argument('--sumo', default='sumo', help='the SUMO binary (default: sumo on PATH)')
    p.add_argument('-c', '--config', required=True, help='the .sumocfg, used as it is')
    p.add_argument('--seed', type=int, help="SUMO's --seed")
    p.add_argument('--output-prefix', help="SUMO's --output-prefix")
    p.add_argument('--perimeter', required=True, help='perimeter JSON: Region A edges, the lights and their phase roles')
    controller = p.add_mutually_exclusive_group(required=True)
    controller.add_argument('--agent', help="a trained agent's checkpoint (agent.pt)")
    controller.add_argument('--fixed', type=float, help='a fixed B-to-A green budget, seconds per cycle')
    p.add_argument('--control-begin', type=float, help="start of control, simulation seconds (default: the run's begin)")
    p.add_argument('--control-end', type=float, help="end of control, simulation seconds (default: the run's end)")
    p.add_argument('--min-green', type=float, default=5, help='minimum green per phase, as in training')
    p.add_argument('--episode-length', type=float,
                   help="the agent's training episode, seconds (its time input runs over the longer of this and the "
                        'control window)')
    p.add_argument('--time-scale', type=float,
                   help="seconds that make the agent's time input 1 (default: the longer of --episode-length and the "
                        'control window)')
    p.add_argument('--state-scale', type=float, default=1000, help='accumulation scale, as in training')
    p.add_argument('--derivative-scale', type=float, default=100, help='difference scale, as in training')
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    extra = argv[argv.index('--') + 1:] if '--' in argv else []
    args = parser().parse_args(argv[:argv.index('--')] if '--' in argv else argv)
    try:
        summary = run(args, extra)
    except KeyboardInterrupt:
        print('ATC: stopped', flush=True)
        return 130
    print(f"ATC: finished, {summary['controlled_cycles']} controlled cycles of {summary['cycles']}", flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
