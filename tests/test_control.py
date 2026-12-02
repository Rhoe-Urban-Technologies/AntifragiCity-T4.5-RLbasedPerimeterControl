"""The perimeter-control runner (shared_green_rl/control.py) that the SUMA pipeline starts for ATC response runs."""
import csv
import json
import os
from pathlib import Path
import shutil

import pytest

from atc_api.main import lust, reference_region
from atc_api.perimeter import analyze
from shared_green_rl import control
from shared_green_rl.signals import NETWORK, SignalMapping

CONFIG = NETWORK.parent / 'dua.static_1h_phase_separation.sumocfg'


def test_sumo_options_and_times():
    assert control.option(['--end', '100', '-b=5'], '-e', '--end') == '100'
    assert control.option(['-b=5'], '-b', '--begin') == '5'
    assert control.option([], '--end') is None
    assert control.seconds('01:30:00') == 5400 and control.seconds('28800') == 28800 and control.seconds(None) is None


def test_outputs_follow_sumo_prefix_rule(tmp_path):
    config = tmp_path / 'scenarios' / 'x' / 'x.sumocfg'
    assert control.output_folder(config, '../../runs/a/') == ((tmp_path / 'runs' / 'a').resolve(), '')
    assert control.output_folder(config, 'r1_') == (config.parent.resolve(), 'r1_')
    assert control.output_folder(config, None) == (config.parent.resolve(), '')


def test_configuration_reads_network_and_window():
    net, begin, end = control.configuration(CONFIG, [])
    assert net == NETWORK.resolve() and (begin, end) == (28800, 32400)
    assert control.configuration(CONFIG, ['--end', '29000'])[2] == 29000


def test_signal_mapping_takes_a_network():
    assert len(SignalMapping(5, None, NETWORK).signals) == len(SignalMapping().signals) == 17


@pytest.mark.skipif(shutil.which('sumo') is None, reason='needs SUMO')
def test_controlled_run(tmp_path):
    perimeter = tmp_path / 'perimeter.json'
    perimeter.write_text(json.dumps(analyze(lust(), set(reference_region())).perimeter.model_dump()))
    prefix = os.path.relpath(tmp_path / 'run', CONFIG.parent) + '/'
    code = control.main(['-c', str(CONFIG), '--seed', '42', '--output-prefix', prefix, '--perimeter', str(perimeter),
                         '--fixed', '32.5', '--control-begin', '28890', '--', '--end', '29160'])
    assert code == 0
    run = tmp_path / 'run'
    rows = list(csv.DictReader((run / control.CYCLES_FILE).open()))
    assert [r['controlled'] for r in rows] == ['0', '1', '1', '1'] and rows[-1]['time'] == '29160.0'
    assert {r['ba_green_s'] for r in rows[1:]} == {'32.5'}
    summary = json.loads((run / control.CONTROL_FILE).read_text())
    assert summary['status'] == 'finished' and summary['controlled_cycles'] == 3 and len(summary['signals']) == 17
    assert (run / control.PERIMETER_FILE).is_file() and any(run.glob('*tripinfo*'))


def test_environment_takes_a_scenario():
    from shared_green_rl.environment import Environment
    lust, package_like = Environment(), Environment(scenario=CONFIG)
    assert lust.scenario is None and package_like.network == NETWORK.resolve()
    assert len(package_like.mapping.signals) == len(lust.mapping.signals) == 17
