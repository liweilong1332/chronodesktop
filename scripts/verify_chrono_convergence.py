"""Synthetic regression tests for the time-step comparison, without a Chrono installation."""

import csv
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chrono_convergence import SpanResult, compare_steps, np
from chrono_topology import flexible, read_model


MODEL = read_model(Path(__file__).resolve().parents[1] / 'examples' / 'slider' / 'model.json')
MODEL['motion']['end_frame'] = 11
SPAN = flexible(MODEL)[0]['id']
METRICS = ('max_axial_force_N', 'min_axial_force_N', 'end_a_force_N', 'end_b_force_N',
           'reconstructed_bend_radius_mm', 'guide_slider_guide_error_mm',
           'guide_slider_guide_force_N', 'guide_slider_guide_rest_position_mm')


def results(subdivisions, contacts=False, short=False, friction=0.):
    frames = np.array([10., 10.5, 11., 10.5, 11.])[:2 if short else 5]
    cycles = np.array([1, 1, 1, 2, 2])[:len(frames)]
    times = np.arange(len(frames)) * .5
    saved = frames == np.rint(frames)
    meta = dict(span=SPAN, elements=4, dt_s=.5 / subdivisions, cycle_reference_frame=MODEL['motion']['reference_frame'],
                structure_contact=contacts,
                fixture_contact=contacts, cable_contact=contacts, substeps_per_frame=2 * subdivisions)
    steps = [f'{kind}_contact_{field}' for kind in ('rigid', 'cable', 'fixture')
             for field in ('pairs', 'penetration_mm', 'peak_N', 'sum_of_pair_force_N')] if contacts else []
    if contacts:
        meta['fixture_contact_law'] = dict(friction_coefficient=friction)
        steps.append('fixture_friction_peak_N')
    metrics = np.zeros((len(frames), len(METRICS) + len(steps)))
    metrics[:, METRICS.index('reconstructed_bend_radius_mm')] = 1e15
    return dict(span=np.array(SPAN), meta_json=np.array(json.dumps(meta)),
                frames=frames[saved], cycle=cycles[saved], times_s=times[saved],
                metric_cycle=cycles, metric_frames=frames, metric_times_s=times,
                metric_names=np.array([*METRICS, *steps]), metrics=metrics,
                nodes=np.zeros((saved.sum(), 5, 3)), element_reference_arclength_m=np.arange(5) * .05,
                step_contact_names=np.asarray(steps, dtype=str),
                step_contact_metrics=np.zeros(((len(frames) - 1) * subdivisions + 1, len(steps))))


def clearance_csv(folder, archive, gaps, crossing, fixture):
    path = folder / 'clearance' / f'{SPAN}.csv'
    path.parent.mkdir(exist_ok=True)
    with path.open('w', newline='', encoding='utf-8') as output:
        writer = csv.writer(output)
        writer.writerow(('cycle', 'frame', 'time_s', 'structure_gap_mm', 'structure_centerline_crossing',
                         'structure_interference', 'structure_interference_parts', 'structure_closest_part',
                         'structure_closest_point_mm', 'structure_closest_arc_mm', 'fixture_gap_mm',
                         'fixture_centerline_crossing', 'fixture_interference', 'fixture_interference_parts'))
        for index, pose in enumerate(zip(archive['cycle'], archive['frames'], archive['times_s'])):
            writer.writerow((*pose, gaps[index], crossing[index], True, '板', '板', '', '',
                             fixture[index], False, False, ''))


class CompareSteps(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folders = (Path(temp.name) / 'coarse', Path(temp.name) / 'fine')
        for folder in self.folders:
            folder.mkdir()
            (folder / 'model.json').write_text(json.dumps(MODEL), encoding='utf-8')
        self.coarse, self.fine = results(2), results(4)

    def compare(self, clearance=False):
        for folder, data in zip(self.folders, (self.coarse, self.fine)):
            np.savez_compressed(folder / f'{SPAN}.npz', **data)
        checks = compare_steps(*self.folders, MODEL, clearance=clearance, tolerance_pct=5, tolerance_mm=.1)
        json.dumps(checks, allow_nan=False)
        self.assertTrue(all(check['span'] == SPAN for check in checks))
        self.assertEqual(len(checks), len({check['label'] for check in checks}))
        return {check['label']: check for check in checks}

    def test_identical_and_nearly_straight(self):
        self.fine['metrics'][:, METRICS.index('reconstructed_bend_radius_mm')] = 1e11
        checks = self.compare()
        self.assertTrue(all(check['passed'] for check in checks.values()))
        self.assertFalse(any('接触' in label or '净空' in label for label in checks))
        self.assertNotIn('终点反力', checks)
        self.assertAlmostEqual(checks['最大重构曲率']['limit'], .001 + 5e-10)

    def test_same_peak_different_history_and_direction(self):
        self.coarse['metrics'][3, 0] = 2
        self.fine['metrics'][4, 0] = 2
        self.coarse['nodes'][1, 2, 0] = .00008
        self.fine['nodes'][1, 2, 1] = .00008
        self.fine['metrics'][1, -1] = .12
        checks = self.compare()
        force, position = checks['最大轴力'], checks['节点三维偏差（回放帧）']
        self.assertEqual((force['cycle'], force['frame'], force['coarse'], force['fine']), (2, 10.5, 2., 0.))
        self.assertAlmostEqual(force['limit'], .101)
        self.assertFalse(force['passed'])
        self.assertGreater(position['delta'], .1)
        self.assertFalse(position['passed'])
        self.assertIsNone(position['coarse'])
        self.assertIn('节点 2', position['note'])
        self.assertFalse(next(check['passed'] for name, check in checks.items() if name.endswith('导向材料位置')))

    def test_step_start_alignment_and_extra_fine_peak(self):
        self.coarse, self.fine = results(2, True), results(4, True)
        self.coarse['step_contact_metrics'][6, 1] = .3
        self.fine['step_contact_metrics'][11, 1] = .3
        self.fine['step_contact_metrics'][11, 6] = .5
        self.fine['step_contact_metrics'][12, 10] = .1
        self.fine['step_contact_metrics'][0, 9] = .2
        for archive, subdivisions in ((self.coarse, 2), (self.fine, 4)):
            archive['metrics'][:, len(METRICS):] = archive['step_contact_metrics'][::subdivisions]
        checks = self.compare()
        self.assertTrue(checks['结构穿透（同步）']['passed'])
        force = checks['线间单对接触力（同步）']
        self.assertFalse(force['passed'])
        self.assertEqual((force['cycle'], force['frame']), (2, 10.25))
        self.assertTrue(checks['夹具单对接触力（同步）']['passed'])
        peak = checks['夹具单对接触力峰值（全部步）']
        self.assertFalse(peak['passed'])
        self.assertIn('第 2 轮 F10.375', peak['note'])
        self.assertFalse(checks['夹具穿透峰值（全部步）']['passed'])
        self.assertTrue(checks['夹具穿透（同步）']['passed'])
        self.assertNotIn('夹具单对摩擦力峰值（全部步）', checks)
        self.fine['step_contact_metrics'][12, 10] = 0
        with self.assertRaises(ValueError):
            self.compare()

    def test_friction_peak_between_aligned_steps(self):
        self.coarse, self.fine = results(2, True, friction=.3), results(4, True, friction=.3)
        self.fine['step_contact_metrics'][10, -5:] = (1, .4, .2, .2, .05)
        checks = self.compare()
        self.assertTrue(checks['夹具单对摩擦力（同步）']['passed'])
        peak = checks['夹具单对摩擦力峰值（全部步）']
        self.assertFalse(peak['passed'])
        self.assertEqual((peak['coarse'], peak['fine'], peak['unit']), (0., .05, 'N'))
        self.assertIn('第 2 轮 F10.125', peak['note'])

    def test_tampered_contact_peak_rejected(self):
        name = 'rigid_contact_penetration_mm'
        archive = results(4, True)
        archive['step_contact_metrics'][10, 1] = .75
        peak = dict(value=.75, step=10, time_s=1.125, cycle=2, frame=10.125)
        meta = json.loads(archive['meta_json'].item())

        def load(stored):
            meta['contact_peaks'] = {name: stored}
            archive['meta_json'] = np.array(json.dumps(meta))
            np.savez_compressed(self.folders[1] / f'{SPAN}.npz', **archive)
            return SpanResult(self.folders[1], SPAN).contact_peak(name)

        self.assertEqual(load(peak), peak)
        for field in peak:
            with self.subTest(field=field), self.assertRaises(ValueError):
                load(peak | {field: 0})

    def test_clearance_states_and_exclusions(self):
        self.assertIsNone(self.compare(True)['结构净空覆盖']['passed'])
        clearance_csv(self.folders[0], self.coarse, [1., .01, 1.], [False] * 3, [None, .1, .1])
        clearance_csv(self.folders[1], self.fine, [1., -.01, 1.], [False, False, True], [None, .1, -.2])
        checks = self.compare(True)
        self.assertTrue(checks['结构净空']['passed'])
        self.assertFalse(checks['结构负净空']['passed'])
        self.assertFalse(checks['结构中心线穿越']['passed'])
        self.assertFalse(checks['夹具干涉']['passed'])
        self.assertIsNone(checks['夹具净空覆盖']['passed'])
        self.assertEqual(checks['夹具净空']['cycle'], 2)

    def test_no_dynamic_replay(self):
        self.coarse, self.fine = results(2, short=True), results(4, short=True)
        checks = self.compare(True)
        self.assertIsNone(checks['节点三维偏差（回放帧）']['passed'])
        self.assertIsNone(checks['夹具净空覆盖']['passed'])

    def test_bad_contacts_rejected(self):
        self.coarse = results(2, True)
        for bad_value in (float('nan'), float('inf'), -.01):
            with self.subTest(bad_value=bad_value), self.assertRaises(ValueError):
                self.fine = results(4, True)
                self.fine['step_contact_metrics'][3, 2] = bad_value
                self.compare()
        self.fine = results(4, True)
        self.fine['step_contact_metrics'] = self.fine['step_contact_metrics'][:-1]
        with self.assertRaises(ValueError):
            self.compare()

    def test_different_manifest_or_solver_settings_rejected(self):
        self.fine['meta_json'] = np.array(json.dumps(dict(json.loads(self.fine['meta_json'].item()),
                                                         gravity_m_s2=[0., 0., -9.81])))
        with self.assertRaises(ValueError):
            self.compare()
        self.fine = results(4)
        (self.folders[1] / 'model.json').write_text(json.dumps(dict(MODEL, name='其他模型')), encoding='utf-8')
        with self.assertRaises(ValueError):
            self.compare()

    def test_bad_data_rejected(self):
        for field, index, value in (('metric_frames', 1, 10.45), ('metric_times_s', 1, .4),
                                    ('element_reference_arclength_m', 1, .04), ('nodes', (1, 1, 0), float('nan')),
                                    ('metrics', (1, 1), float('inf')), ('metrics', (1, 4), 0.)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.fine = results(4)
                self.fine[field][index] = value
                self.compare()
        for field in ('metric_cycle', 'step_contact_names', 'step_contact_metrics', 'span'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.fine = results(4)
                del self.fine[field]
                self.compare()
        self.fine = results(3)
        with self.assertRaises(ValueError):
            self.compare()


if __name__ == '__main__':
    unittest.main()
