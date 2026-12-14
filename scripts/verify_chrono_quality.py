"""Exercise the workbench's verification queue against short, temporary Chrono runs."""

import csv
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chrono_analysis import analysis
from chrono_model import inspect_model
from chrono_report import render_report
from chrono_runs import RunManager, normalized_parameters
from chrono_workbench import ANALYSIS
from solve_chrono import np
from verify_chrono_models import run_case


SPAN = 'single_0_span'
SETTINGS = dict(input_dir=str(ANALYSIS / 'examples' / 'single'), elements=12, refinements=1, until=11,
                contact=False, clearance=False, verify_steps=True, max_doublings=2, tolerance_pct=100, tolerance_mm=10)


class VerificationQueue(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix='chrono-quality-')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manager = RunManager(ANALYSIS, runs_directory=self.root)
        self.addCleanup(self.manager.shutdown)

    def solve(self, expected='complete', **options):
        result = run_case(self.manager, SETTINGS | options)
        self.assertEqual(result['status'], expected, result['message'])
        folder = Path(result['folder'])
        saved = json.loads((folder / 'run.json').read_text(encoding='utf-8'))
        self.assertEqual(saved, {key: value for key, value in result.items() if key != 'logs'})
        quality = result['quality']
        self.assertNotEqual(quality['time_status'], 'checking')
        self.assertNotIn('running', [level['status'] for level in quality['levels']])
        if expected == 'complete':
            self.assertEqual(result['progress'], 1.)
            self.assertEqual(result['metrics'][SPAN], analysis(folder)[SPAN]['metrics'])
            summary = json.loads((folder / 'quality.json').read_text(encoding='utf-8'))
            self.assertEqual(summary, dict(quality, requested=result['requested'], params=result['params']))
            self.assertEqual(quality['levels'][-1]['warning_count'], len(quality['warnings']))
            self.assertEqual(quality['levels'][-1]['extrema'][0]['span'], SPAN)
        else:
            self.assertIsNone(result['metrics'])
            self.assertFalse(result['replay_modes'])
            with self.assertRaises(ValueError):
                self.manager.result_folder(result['id'])
        return result

    def test_parameters(self):
        invalid = dict(verify_steps=(1, 'false'), auto_mesh=(0, None), max_doublings=(0, 1.5, 5, True),
                       tolerance_pct=(0, -1, 101, float('inf')), tolerance_mm=(0, -1, float('nan')),
                       penetration_limit_mm=(-1, False, float('inf')), refinements=(2**30,))
        for key, values in invalid.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    normalized_parameters(SETTINGS | {key: value})
        valid = normalized_parameters(dict(SETTINGS, penetration_limit_mm=0, max_doublings=4))
        self.assertEqual(valid['penetration_limit_mm'], 0.)
        self.assertFalse(normalized_parameters({})['verify_steps'])

    def test_early_stop_details_and_history(self):
        result = self.solve(mode='coupled', output_nodes=True, output_sections=True, output_mesh=True,
                            node_output_every=1, section_output_every=1, safety_gap_mm=2.)
        quality = result['quality']
        self.assertEqual(quality['time_status'], 'pass')
        self.assertEqual([level['refinements'] for level in quality['levels']], [1, 2])
        self.assertTrue(all(check['passed'] for check in quality['levels'][1]['checks']))
        folder = self.manager.result_folder(result['id'])
        coarse = folder / 'verification' / 'r1'
        self.assertEqual(list((folder / 'verification').iterdir()), [coarse])
        self.assertFalse((coarse / 'mesh').exists())
        manifest = json.loads((coarse / 'run.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['status'], 'complete')
        self.assertEqual(manifest['params']['safety_gap_mm'], 2.)
        self.assertEqual(manifest['params']['refinements'], 1)
        self.assertTrue((folder / 'mesh' / SPAN / 'mesh.pvd').is_file())
        for archive, level in zip((coarse, folder), quality['levels'], strict=True):
            self.assertTrue((archive / f'{SPAN}.csv').is_file())
            with np.load(archive / f'{SPAN}.npz', allow_pickle=False) as data:
                ticks = (len(data['metric_frames']) - 1) * level['refinements'] + 1
                self.assertEqual(len(data['step_contact_metrics']), ticks)
                self.assertAlmostEqual(json.loads(data['meta_json'].item())['dt_s'] * 1000, level['dt_ms'])
            for table, count in (('nodes', level['elements'] + 1), ('elements', 3 * level['elements'])):
                with (archive / 'details' / SPAN / f'{table}.csv').open(encoding='utf-8-sig', newline='') as file:
                    steps = [int(row['integration_step']) for row in csv.DictReader(file)]
                self.assertEqual(steps, np.repeat(np.arange(ticks), count).tolist())
        self.manager.shutdown()
        restored = RunManager(ANALYSIS, runs_directory=self.root)
        self.addCleanup(restored.shutdown)
        self.assertEqual(restored.get(result['id'])['quality'], quality)
        self.assertEqual(restored.list()[0]['quality'], dict(time_status='pass', warning_count=quality['warning_count']))

    def test_strict_tolerances_keep_finest_result(self):
        result = self.solve(tolerance_pct=1e-6, tolerance_mm=1e-7)
        levels = result['quality']['levels']
        self.assertEqual(result['quality']['time_status'], 'sensitive')
        self.assertEqual(result['requested']['refinements'], 1)
        self.assertEqual(result['params']['refinements'], 4)
        self.assertEqual([level['refinements'] for level in levels], [1, 2, 4])
        for level in levels[1:]:
            self.assertEqual(level['comparison'], 'sensitive')
            self.assertTrue(any(check['passed'] is False for check in level['checks']))
        self.assertTrue((Path(result['folder']) / 'verification' / 'r2' / f'{SPAN}.npz').is_file())

    def test_no_dynamic_replay_is_inconclusive(self):
        result = self.solve(until=10.5, max_doublings=1)
        self.assertEqual(result['quality']['time_status'], 'insufficient')
        self.assertTrue(any(check['passed'] is None for check in result['quality']['levels'][-1]['checks']))

    def test_mesh_density_stays_fixed_between_levels(self):
        check = inspect_model(ANALYSIS, dict(SETTINGS, contact=True, auto_mesh=True))
        result = self.solve(contact=True, auto_mesh=True)
        elements = result['params']['elements']
        self.assertEqual(check['planned_elements'], elements)
        self.assertGreater(elements, result['requested']['elements'])
        self.assertEqual([level['elements'] for level in result['quality']['levels']], [elements, elements])
        mesh = result['quality']['mesh'][0]
        self.assertLessEqual(mesh['initial_mm'], mesh['target_mm'] + 1e-8)
        off = self.solve(verify_steps=False, auto_mesh=True)
        self.assertEqual(off['params']['elements'], SETTINGS['elements'])
        self.assertEqual(off['quality']['time_status'], 'unchecked')
        self.assertFalse((Path(off['folder']) / 'verification').exists())

    def test_integration_error_and_manual_retry(self):
        failed = self.solve('failed', max_iters=1, max_doublings=1)
        self.assertEqual(failed['quality']['time_status'], 'failed')
        levels = failed['quality']['levels']
        self.assertEqual([level['refinements'] for level in levels], [1, 2])
        for level in levels:
            self.assertEqual(level['status'], 'failed')
            self.assertIn('HHT 未收敛', level['error'])
            self.assertNotIn('comparison', level)
        fixed = self.solve('failed', max_iters=1, verify_steps=False)
        self.assertEqual(len(fixed['quality']['levels']), 1)
        self.manager.set_paused(True)
        queued = self.manager.retry(failed['id'])
        self.assertEqual(queued['params']['refinements'], failed['requested']['refinements'])
        self.assertEqual(queued['retry_of'], failed['id'])
        self.assertEqual(self.manager.cancel(queued['id'])['status'], 'cancelled')

    def test_recovered_level_needs_a_successful_neighbor(self):
        build = self.manager._solve_command

        def fail_second_level(run, span):
            command = build(run, span)
            if run.state['params']['refinements'] == 2:
                command[command.index('--max-iters') + 1] = 1
            return command

        with patch.object(self.manager, '_solve_command', side_effect=fail_second_level):
            result = self.solve(output_nodes=True)
        quality = result['quality']
        self.assertEqual(quality['time_status'], 'insufficient')
        self.assertEqual([level['status'] for level in quality['levels']], ['complete', 'failed', 'complete'])
        self.assertNotIn('comparison', quality['levels'][-1])
        folder = Path(result['folder'])
        self.assertTrue((folder / 'verification' / 'r2' / 'details' / SPAN / 'nodes.csv').is_file())
        self.assertTrue((folder / 'details' / SPAN / 'nodes.csv').is_file())

    def test_legacy_history_without_quality_fields(self):
        result = self.solve(verify_steps=False)
        self.manager.shutdown()
        path = Path(result['folder']) / 'run.json'
        legacy = json.loads(path.read_text(encoding='utf-8'))
        del legacy['quality'], legacy['requested']
        for key in ('verify_steps', 'max_doublings', 'tolerance_pct', 'tolerance_mm', 'auto_mesh', 'penetration_limit_mm'):
            del legacy['params'][key]
        path.write_text(json.dumps(legacy), encoding='utf-8')
        restored = RunManager(ANALYSIS, runs_directory=self.root)
        self.addCleanup(restored.shutdown)
        self.assertEqual(restored.list()[0]['metrics'], result['metrics'])
        self.assertEqual(restored.get(result['id'])['status'], 'complete')
        self.assertEqual(restored.result_folder(result['id']), path.parent)
        self.assertIn('没有逐积分步的校验记录', render_report(legacy, analysis(path.parent)))

    def test_other_errors_do_not_retry(self):
        with patch.object(self.manager, '_solve_command', return_value=[sys.executable, '-c', 'raise ValueError()']):
            failed = self.solve('failed')
        self.assertEqual(failed['quality']['time_status'], 'failed')
        self.assertEqual(len(failed['quality']['levels']), 1)
        self.assertFalse((Path(failed['folder']) / 'verification').exists())

    def test_cancellation_stops_further_levels(self):
        solve = self.manager._solve_level

        def cancel_second(run, *args):
            if len(run.state['quality']['levels']) == 2:
                self.manager.cancel(run.state['id'])
            return solve(run, *args)

        with patch.object(self.manager, '_solve_level', side_effect=cancel_second):
            cancelled = self.solve('cancelled')
        self.assertEqual(cancelled['quality']['time_status'], 'cancelled')
        self.assertEqual([level['status'] for level in cancelled['quality']['levels']], ['complete', 'cancelled'])


if __name__ == '__main__':
    unittest.main()
