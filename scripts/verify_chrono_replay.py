# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify all integer and half-frame replay positions against solver outputs.

Blender --background --factory-startup --disable-autoexec replay.blend
        --python-exit-code 1 --python scripts/verify_chrono_replay.py -- --run-folder data/ui_runs/ID
"""

import argparse
from pathlib import Path
import sys

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chrono_blender import replay_snapshot


def verify_run(directory):
    saved = replay_snapshot(directory)
    scene = bpy.context.scene
    records = saved['records']
    lines = {obj['chrono_span_id']: obj for obj in scene.objects if 'chrono_span_id' in obj}
    meshes = {obj['chrono_mesh_index']: obj for obj in scene.objects if 'chrono_mesh_index' in obj}
    assert records.keys() == lines.keys(), (records.keys(), lines.keys())
    assert set(meshes) == set(range(len(saved['meshes'])))
    assert np.array_equal(scene['chrono_source_frames'], saved['frames'])
    assert np.array_equal(scene['chrono_cycles'], saved['cycles'])
    assert np.array_equal(scene['chrono_times_s'], saved['times'])
    assert scene.frame_end - scene.frame_start + 1 == len(saved['frames'])
    for key, obj in lines.items():
        assert np.isclose(obj.data.bevel_depth*2, records[key]['diameter'])
        evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        mesh = evaluated.to_mesh()
        try:
            assert mesh is not None and mesh.polygons, obj.name
        finally:
            evaluated.to_mesh_clear()
    maximum = 0.
    for step in range(len(saved['frames'])*2-1):
        row, half = divmod(step, 2)
        scene.frame_set(scene.frame_start+row, subframe=half*.5)
        graph = bpy.context.evaluated_depsgraph_get()
        for key, obj in lines.items():
            active = obj.evaluated_get(graph)
            curve = active.to_curve(graph, apply_modifiers=True)
            try:
                points = np.array([point.co[:3] for point in curve.splines[0].points])
                world = np.array(active.matrix_world)
                points = points @ world[:3, :3].T + world[:3, 3]
            finally:
                active.to_curve_clear()
            samples = records[key]['points']
            expected = (samples[row] + samples[row+half])/2
            assert points.shape == expected.shape
            error = np.linalg.norm(points - expected, axis=1).max()
            assert error < 1.e-5, (step, key, error)
            maximum = max(maximum, error)
        if not half:
            for index, entry in enumerate(saved['meshes']):
                obj = meshes[index].evaluated_get(graph)
                assert np.allclose(obj.matrix_world, entry['world'][row], atol=1.e-5), (row, index, obj.name)
                if row == 0:
                    assert np.allclose([vertex.co[:] for vertex in obj.data.vertices], entry['vertices'])
                    assert np.array_equal([face.vertices[:] for face in obj.data.polygons], entry['faces'])
    print(f'PASS {len(lines)} spans, {len(meshes)} meshes, {step+1} poses, max cable difference {maximum*1000:.8g} mm')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-folder', type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
    verify_run(args.run_folder)
