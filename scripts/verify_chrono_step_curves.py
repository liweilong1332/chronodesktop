"""Check step-start contact timestamps, including the initial and cycle-boundary samples."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chrono_analysis import METRICS, analysis, curve, np
from chrono_topology import flexible, read_model


MODEL = Path(__file__).resolve().parents[1] / 'examples' / 'single' / 'model.json'
SPAN = flexible(read_model(MODEL))[0]['id']
FIELD = 'rigid_contact_penetration_mm'


class StepCurves(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix='chrono-step-curves-')
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        model = read_model(MODEL)
        model['motion'].update(end_frame=12, reference_frame=11)
        (self.folder / 'model.json').write_text(json.dumps(model), encoding='utf-8')
        frames = np.array([10., 10.5, 11., 11.5, 12., 11.5, 12.])
        cycles = np.array([1, 1, 1, 1, 1, 2, 2])
        times = np.arange(len(frames)) * .5
        saved = frames == np.rint(frames)
        values = np.array([0., 9., 1., 3., 1., 2., 4., 2., 5., 7., 6., 8., 1.])
        names = np.array([*METRICS.values(), FIELD])
        metrics = np.ones((len(frames), len(names)))
        metrics[:, -1] = values[::2]
        meta = dict(span=SPAN, dt_s=.25, refinements=2, cycle_reference_frame=11)
        self.data = dict(span=np.array(SPAN), rest_length_mm=np.array(275.), meta_json=np.array(json.dumps(meta)),
                         frames=frames[saved], cycle=cycles[saved], times_s=times[saved],
                         metric_cycle=cycles, metric_frames=frames, metric_times_s=times,
                         metrics=metrics, metric_names=names, step_contact_names=np.array([FIELD]),
                         step_contact_metrics=values[:, None])

    def read(self):
        np.savez(self.folder / f'{SPAN}.npz', **self.data)
        return curve(self.folder, SPAN, 'step_' + FIELD)

    def test_initial_state_and_first_step_are_distinct(self):
        result = self.read()
        self.assertEqual(result['x'][:3], [0., 0., .25])
        self.assertEqual(result['y'][:3], [0., 9., 1.])
        self.assertEqual(result['index'][:4], [0, 0, 0, 0])
        self.assertEqual(result['frame'][-1], 11.75)
        sampled = curve(self.folder, SPAN, FIELD)
        self.assertEqual(result['y'][::2], sampled['y'])
        self.assertNotEqual(max(result['y']), max(sampled['y']))
        self.assertEqual(analysis(self.folder)[SPAN]['step_curves'][0]['key'], 'step_' + FIELD)

    def test_wrap_matches_nearest_saved_pose_in_same_cycle(self):
        result = self.read()
        self.assertEqual(result['cycle'][9:], [1, 2, 2, 2])
        self.assertEqual(result['frame'][9:], [12., 11.25, 11.5, 11.75])
        self.assertEqual(result['index'][9:], [2, 3, 3, 3])

    def test_old_run_still_offers_source_samples(self):
        del self.data['step_contact_names'], self.data['step_contact_metrics']
        with self.assertRaisesRegex(ValueError, '未保存'):
            self.read()
        self.assertFalse(analysis(self.folder)[SPAN]['step_curves'])
        self.assertEqual(len(curve(self.folder, SPAN, FIELD)['x']), 7)

    def test_damaged_step_data_is_rejected(self):
        self.data['step_contact_metrics'][2, 0] = 42
        with self.assertRaisesRegex(ValueError, '源采样'):
            self.read()
        self.data['step_contact_metrics'] = self.data['step_contact_metrics'][:-1]
        with self.assertRaisesRegex(ValueError, '不完整'):
            self.read()


if __name__ == '__main__':
    unittest.main()
