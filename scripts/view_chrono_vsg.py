"""Replay the assembly and cable shapes, bending moment, or axial force in Chrono VSG."""

import argparse
from contextlib import chdir
import csv
import ctypes
from dataclasses import dataclass
from itertools import product
import json
from math import ceil, floor, log10
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

# Load Windows' current C++ runtime before Chrono or NumPy can resolve an older PATH copy.
if os.name == 'nt':
    vc_runtime = ctypes.WinDLL(str(Path(os.environ['SystemRoot']) / 'System32' / 'MSVCP140.dll'))

# The embedded Python runtime omits the script's directory from its module search path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from chrono_replay_window import ESCAPE, HOME, LEFT, NODE_VIEW, RIGHT, SPACE, ReplayWindow
from solve_chrono import CHRONO_INSTALL, add_euler_beams, chrono_api, orientation_quaternion
from chrono_topology import display_names, flexible, path_slice, result_model, spans
import numpy as np


PART_COLORS = ((.45, .54, .64), (.53, .61, .70), (.32, .43, .54), (.55, .64, .74), (.69, .74, .80))
CABLE_COLORS = ((1., .30, .055), (.22, .76, .43), (.84, .37, 1.))
FIXED_SPAN_COLOR = (.29, .33, .37)
STRUCTURE_TAG = 10
NODE_TAG = 11
SIDES = 10
RING_ANGLES = 2 * np.pi * np.arange(SIDES) / SIDES
REFERENCE_DIRECTIONS = np.array([p for p in product((-1., 0., 1.), repeat=3) if p > (0., 0., 0.)])
REFERENCE_DIRECTIONS /= np.linalg.norm(REFERENCE_DIRECTIONS, axis=1, keepdims=True)
OVERVIEW_DIRECTION = np.array((.72, -1.65, .76))
DETAIL_DIRECTIONS = ((.382, -.103, .396), (.254, -.440, .237), (.490, -.132, .237))


@dataclass(frozen=True)
class BeamField:
    title: str
    symbol: str
    unit: str
    data_type: str
    wrench_column: int


BEAM_FIELDS = {
    'mz': BeamField('Mz 弯矩', 'Mz', 'N m', 'DataType_ELEM_BEAM_MZ', 5),
    'fx': BeamField('Fx 轴力', 'Fx', 'N', 'DataType_ELEM_BEAM_TX', 0),
}


@dataclass(frozen=True)
class FieldScale:
    limit: float
    unit: str
    multiplier: float
    clipped: bool


def field_scale(field, limit, peak):
    if limit is None:
        limit = 1.
        if peak:
            # Round upward to two significant digits without clipping any saved value.
            increment = 10. ** (floor(log10(peak)) - 1)
            limit = max(peak, ceil(peak / increment) * increment) if increment else peak
    multiplier, prefix = 1., ''
    if limit < .01:
        for multiplier, prefix in ((1.e3, 'm'), (1.e6, 'u'), (1.e9, 'n')):
            if limit * multiplier >= .01:
                break
    return FieldScale(limit, prefix + field.unit, multiplier, peak > limit)


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-folder', type=Path, required=True, help='Archived model, inputs and per-span results')
    parser.add_argument('--color', choices=('span', *BEAM_FIELDS), default='span',
                        help='Color by cable span, local Z bending moment (mz), or local axial force (fx)')
    parser.add_argument('--mz-limit', type=float,
                        help='Upper limit of the symmetric Mz color scale in N m (default: automatic)')
    parser.add_argument('--fx-limit', type=float,
                        help='Upper limit of the symmetric Fx color scale in N (default: automatic)')
    parser.add_argument('--chrono-root', type=Path, default=CHRONO_INSTALL)
    parser.add_argument('--cycle', type=int)
    parser.add_argument('--frame', type=int)
    parser.add_argument('--view', help='overview or a segment ID')
    parser.add_argument('--speed', type=float, default=1.)
    parser.add_argument('--play', action='store_true')
    parser.add_argument('--screenshot', type=Path, help='Save one PNG and close the viewer')
    args = parser.parse_args()
    if not np.isfinite(args.speed) or args.speed <= 0:
        parser.error('--speed must be positive')
    if args.mz_limit is not None and (not np.isfinite(args.mz_limit) or args.mz_limit <= 0):
        parser.error('--mz-limit must be positive')
    if args.fx_limit is not None and (not np.isfinite(args.fx_limit) or args.fx_limit <= 0):
        parser.error('--fx-limit must be positive')
    if args.screenshot and args.screenshot.suffix.lower() != '.png':
        parser.error('--screenshot requires a .png filename')
    return args


@dataclass
class EulerState:
    positions: np.ndarray
    rotations: np.ndarray
    young_mpa: float
    shear_mpa: float
    density: float


@dataclass
class CableRun:
    frames: np.ndarray
    cycles: np.ndarray
    times: np.ndarray
    centerlines: np.ndarray
    radius: float
    length_mm: float
    contact: bool
    gaps_mm: dict
    euler: EulerState | None = None
    field_extrema: np.ndarray | None = None


def load_euler_state(data, metadata, run, path):
    fields = ('initial_reference_frame', 'elements', 'young_MPa', 'shear_MPa', 'density_kg_m3')
    if not {'nodes', 'node_frames'} <= set(data.files) or not all(key in metadata for key in fields):
        raise ValueError(f'{path.name} lacks Euler beam state and material data. Use --color span.')
    if not len(run.frames) or run.frames[0] != metadata['initial_reference_frame'] or run.cycles[0] != 1:
        raise ValueError(f'{path.name} lacks the undeformed Euler beam reference frame. Use --color span.')
    count = int(metadata['elements']) + 1
    positions, rotations = data['nodes'], data['node_frames']
    if (count < 2 or positions.shape != (len(run.frames), count, 3)
            or rotations.shape != (len(run.frames), count, 4)
            or not np.isfinite(positions).all() or not np.allclose(np.linalg.norm(rotations, axis=2), 1.)):
        raise ValueError(f'{path.name} has invalid Euler beam nodes or rotations')
    young, shear, density = (metadata[key] for key in fields[2:])
    if not all(np.isfinite(value) and value > 0 for value in (young, shear, density, run.radius)):
        raise ValueError(f'{path.name} has invalid Euler beam material or diameter')
    return EulerState(positions, rotations, young, shear, density)


def load_run(path, span, *, field=None):
    with np.load(path, allow_pickle=False) as data:
        if data['span'].item() != span:
            raise ValueError(f'{path.name} is not a {span} result')
        metadata = json.loads(data['meta_json'].item())
        run = CableRun(data['frames'], data['cycle'], data['times_s'], data['centerline'],
                       data['diameter_m'].item() / 2, data['rest_length_mm'].item(),
                       metadata['physical_contact'], {})
        if field:
            run.euler = load_euler_state(data, metadata, run, path)
            if 'section_wrenches' in data:
                wrenches = data['section_wrenches']
                expected = (len(run.frames), run.euler.positions.shape[1] - 1, 3, 6)
                if wrenches.shape != expected or not np.isfinite(wrenches).all():
                    raise ValueError(f'{path.name} has invalid saved section forces or torques')
                values = wrenches[..., field.wrench_column]
                run.field_extrema = np.column_stack((values.min(axis=(1, 2)), values.max(axis=(1, 2))))
    clearance = path.parent / 'clearance' / f'{span}.csv'
    if clearance.is_file():
        with clearance.open(encoding='utf-8-sig', newline='') as file:
            run.gaps_mm = {(int(row['cycle']), int(float(row['frame']))): float(row['structure_gap_mm'])
                           for row in csv.DictReader(file) if row['structure_gap_mm']}
    return run


class Playback:
    def __init__(self, folder, *, color='span'):
        self.field = BEAM_FIELDS.get(color)
        folder = Path(folder)
        directory = folder / 'inputs'
        model = result_model(folder)
        active = flexible(model)
        files = {segment['id']: folder / (segment['id'] + '.npz') for segment in active}
        self.runs = {name: load_run(path, name, field=self.field) for name, path in files.items()}
        labels = display_names(model)['spans']
        self.labels = [labels[segment['id']] for segment in active]
        self.line_indices = {item['id']: index for index, item in enumerate(spans(model))}
        self.active_indices = [self.line_indices[name] for name in self.runs]
        first = self.first = next(iter(self.runs.values()))
        if any(not np.array_equal(getattr(first, key), getattr(run, key)) for key in ('frames', 'cycles', 'times')
               for run in self.runs.values()):
            raise ValueError('Cable span timelines do not match')
        if not len(first.frames) or np.any(np.diff(first.times) <= 0):
            raise ValueError('The result needs a strictly increasing time array')
        self.field_extrema = [run.field_extrema for run in self.runs.values()]
        self.has_field_extrema = all(values is not None for values in self.field_extrema)
        self.field_peak = max((float(np.abs(values).max()) for values in self.field_extrema
                               if values is not None), default=0.)
        self.indices = {(int(cycle), int(frame)): i for i, (cycle, frame) in enumerate(zip(first.cycles, first.frames))}
        if len(self.indices) != len(first.frames) or not np.array_equal(first.frames, first.frames.astype(int)):
            raise ValueError('Each result row needs a unique cycle and integer source frame')
        with np.load(directory / 'kinematics.npz', allow_pickle=False) as motion:
            frames = motion['frames']
            rows = np.searchsorted(frames, first.frames)
            if np.any(rows >= len(frames)) or not np.array_equal(frames[rows], first.frames):
                raise ValueError('The motion input does not contain the result frames')
            anchors = motion['anchor_positions'][rows]
            anchor_index = {point['id']: col for col, point in enumerate(model['anchors'])}
            paths = motion['paths']
            self.lines, self.radii = [], []
            for cable in model['cables']:
                for segment in cable['spans']:
                    if segment['type'] == 'fixed':
                        self.lines.append(paths[rows, path_slice(model, segment)])
                        self.radii.append(cable['diameter_mm'] / 2000)
                        continue
                    run = self.runs[segment['id']]
                    if not np.isfinite(run.centerlines).all() or run.centerlines.shape[0] != len(first.frames):
                        raise ValueError('Invalid cable centerlines')
                    for side, vertex in [('from', 0), ('to', -1)]:
                        column = anchor_index[segment[side]]
                        if model['anchors'][column]['constraint'] in ('free', 'sliding'):
                            continue
                        mismatch = run.centerlines[:, vertex] - anchors[:, column]
                        if np.linalg.norm(mismatch, axis=-1).max() > .00005:
                            raise ValueError(f'{labels[segment["id"]]} 的端点与输入夹点位置不符。')
                    self.lines.append(run.centerlines)
                    self.radii.append(run.radius)
            self.zero = int(motion['reference_frames'][1])
            self.poses = {name: motion[f'{name}_world'][rows] for name in ('part', 'fixture')}
        self.directory = directory
        self.presets = [(int(first.cycles[row]), int(first.frames[row]), self.active_indices[i % len(self.runs)])
                        for i, row in enumerate(np.linspace(0, len(first.frames) - 1, 4, dtype=int))]

    def focus(self, view):
        if view in (None, 'overview'):
            return None
        if view in self.line_indices:
            return self.line_indices[view]
        raise ValueError(f'Unknown view {view}')

    def row_at(self, cycle, frame):
        if frame is None:
            zero = self.indices.get((cycle, self.zero))
            if zero is not None:
                return zero
            available = np.flatnonzero(self.first.cycles == cycle)
            if len(available):
                return int(available[0])
        elif (cycle, frame) in self.indices:
            return self.indices[cycle, frame]
        raise ValueError(f'No pose for cycle {cycle}, frame {frame}')

    def field_focus(self, cycle):
        rows = np.arange(len(self.first.frames)) if cycle is None else np.flatnonzero(self.first.cycles == cycle)
        if self.has_field_extrema and len(rows):
            variation = np.stack([np.diff(values[rows], axis=1).ravel() for values in self.field_extrema])
            span, row = np.unravel_index(variation.argmax(), variation.shape)
            if variation[span, row] > 0.:
                return int(rows[row]), self.active_indices[span]
        return self.row_at(1 if cycle is None else cycle, None), None

    def caption(self, row, playing, scale=None):
        cycle, frame = int(self.first.cycles[row]), int(self.first.frames[row])
        mode = '接触' if self.first.contact else '自由空间'
        state = '播放' if playing else '暂停'
        view = f'Chrono VSG · {self.field.title}' if self.field else 'Chrono VSG'
        title = f'{view} · {mode} · 第 {cycle} 轮 F{frame} · {state}'
        if scale is not None and self.has_field_extrema:
            ranges = []
            for name, extrema in zip(self.labels, self.field_extrema):
                low, high = extrema[row] * scale.multiplier
                ranges.append(f'{name} {low:+.3g}～{high:+.3g}')
            title += f'  |  {" / ".join(ranges)} {scale.unit}'
            if scale.clipped:
                title += ' · 峰值超色标'
        gaps = []
        for name, run in zip(self.labels, self.runs.values()):
            gap = run.gaps_mm.get((cycle, frame))
            if gap is not None:
                gaps.append(f'{name} {gap:+.2f} mm')
        if gaps:
            title += '  |  结构净空 ' + ' / '.join(gaps)
        return title


def add_mesh(ch, system, vertices, faces, color, *, dynamic=False):
    mesh = ch.ChTriangleMeshConnected()
    coords = mesh.GetCoordsVertices()
    indices = mesh.GetIndicesVertices()
    for point in vertices.tolist():
        coords.push_back(ch.ChVector3d(*point))
    for triangle in faces.tolist():
        indices.push_back(ch.ChVector3i(*triangle))
    shape = ch.ChVisualShapeTriangleMesh(mesh, False)
    shape.SetColor(ch.ChColor(*color))
    shape.SetBackfaceCull(False)
    shape.SetMutable(dynamic)
    body = ch.ChBody()
    body.SetFixed(True)
    if not dynamic:
        body.SetTag(STRUCTURE_TAG)
    body.AddVisualShape(shape)
    system.Add(body)
    return body, mesh


def tube_vertices(points, radius):
    tangent = np.gradient(points, axis=0)
    tangent /= np.linalg.norm(tangent, axis=1, keepdims=True)
    worst_alignment = np.abs(tangent @ REFERENCE_DIRECTIONS.T).max(axis=0)
    normal = np.cross(tangent, REFERENCE_DIRECTIONS[worst_alignment.argmin()])
    normal /= np.linalg.norm(normal, axis=1, keepdims=True)
    binormal = np.cross(tangent, normal)
    radial = normal[:, None] * np.cos(RING_ANGLES)[None, :, None]
    radial += binormal[:, None] * np.sin(RING_ANGLES)[None, :, None]
    return (points[:, None] + radius * radial).reshape(-1, 3)


def tube_faces(count):
    rings = np.arange(count * SIDES, dtype=np.int32).reshape(count, SIDES)
    a, b = rings[:-1], rings[1:]
    a_next, b_next = np.roll(a, -1, axis=1), np.roll(b, -1, axis=1)
    return np.concatenate((np.stack((a, a_next, b), axis=-1).reshape(-1, 3),
                           np.stack((a_next, b_next, b), axis=-1).reshape(-1, 3)))


class FeaSpan:
    """Rebuild the native Chrono FEA display from archived Euler node poses."""

    def __init__(self, ch, fea, system, run, field, limit, colormap):
        self.ch = ch
        self.state = run.euler
        mesh = fea.ChMesh()
        mesh.SetAutomaticGravity(False)
        self.mesh = mesh
        self.nodes, self.markers = [], []
        dot = ch.ChVisualShapeSphere(run.radius * .48)
        dot.SetColor(ch.ChColor(.11, .12, .16))

        for coords, rotation in zip(self.state.positions[0], self.state.rotations[0]):
            position = ch.ChVector3d(*coords)
            frame = ch.ChFramed(position, ch.ChQuaterniond(*rotation))
            node = fea.ChNodeFEAxyzrot(frame)
            mesh.AddNode(node)
            self.nodes.append(node)

            marker = ch.ChBody()
            marker.SetTag(NODE_TAG)
            marker.SetFixed(True)
            marker.AddVisualShape(dot)
            system.Add(marker)
            self.markers.append(marker)

        material = fea.ChBeamSectionEulerEasyCircular(
            2 * run.radius, self.state.young_mpa * 1e6, self.state.shear_mpa * 1e6, self.state.density,
        )
        add_euler_beams(ch, fea, mesh, self.nodes, material)
        shape = ch.ChVisualShapeFEA()
        shape.SetFEMdataType(getattr(ch.ChVisualShapeFEA, field.data_type))
        shape.SetColormap(colormap)
        shape.SetColormapRange(-limit, limit)
        shape.SetSmoothFaces(True)
        mesh.AddVisualShapeFEA(shape)
        system.Add(mesh)
        mesh.InitializePhase(ch.ChPhysicsItem.InitPhase_STRUCTURE)
        mesh.InitializePhase(ch.ChPhysicsItem.InitPhase_STATE)

    def update(self, row):
        for node, marker, coords, rotation in zip(self.nodes, self.markers,
                                                   self.state.positions[row], self.state.rotations[row]):
            position = self.ch.ChVector3d(*coords)
            node.SetPos(position)
            node.SetRot(self.ch.ChQuaterniond(*rotation))
            marker.SetPos(position)


class Scene:
    def __init__(self, ch, playback, first, *, fea=None, field_limit=None):
        self.ch = ch
        self.playback = playback
        self.system = ch.ChSystemSMC()
        # Chrono's FAST table and legend texture use the same color gradient.
        self.field_colormap = ch.ChColormap.Type_FAST
        self.parts = []
        lower_bounds, upper_bounds = [], []
        for kind, archive in (('part', 'rigid_meshes.npz'), ('fixture', 'fixture_meshes.npz')):
            transforms = playback.poses[kind]
            linear = transforms[:, :, :3, :3]
            u, _, v = np.linalg.svd(linear)
            rotations = u @ v
            scale = np.swapaxes(rotations, -1, -2) @ linear
            if not np.allclose(np.linalg.det(rotations), 1.) or not np.allclose(scale, scale[0], atol=5e-6):
                raise ValueError('The display meshes need rigid motion and constant scale')
            with np.load(playback.directory / archive, allow_pickle=False) as geometry:
                for i in range(transforms.shape[1]):
                    vertices = geometry[f'vertices_{i}']
                    triangles = geometry[f'triangles_{i}']
                    corners = np.array(list(product(*zip(vertices.min(axis=0), vertices.max(axis=0)))))
                    corners_world = corners @ np.swapaxes(linear[:, i], -1, -2) + transforms[:, i, None, :3, 3]
                    lower_bounds.append(corners_world.min(axis=1))
                    upper_bounds.append(corners_world.max(axis=1))
                    color = PART_COLORS[i % len(PART_COLORS)] if kind == 'part' else (.37, .45, .55)
                    body, _ = add_mesh(ch, self.system, vertices @ scale[0, i].T, triangles, color)
                    quaternions = [ch.ChQuaterniond(*orientation_quaternion(r)) for r in rotations[:, i]]
                    self.parts.append((body, transforms[:, i, :3, 3], quaternions))
        self.fea_spans = ()
        tube_specs = [(line, radius, CABLE_COLORS[index % len(CABLE_COLORS)])
                      for index, (line, radius) in enumerate(zip(playback.lines, playback.radii))]
        for line, radius in zip(playback.lines, playback.radii):
            lower_bounds.append(line.min(axis=1) - radius)
            upper_bounds.append(line.max(axis=1) + radius)
        if playback.field is not None:
            self.fea_spans = tuple(FeaSpan(ch, fea, self.system, run, playback.field, field_limit, self.field_colormap)
                                   for run in playback.runs.values())
            tube_specs = [(line, radius, FIXED_SPAN_COLOR) for index, (line, radius, _) in enumerate(tube_specs)
                          if index not in playback.active_indices]
            self.system.Setup()

        self.tubes = []
        for lines, radius, color in tube_specs:
            points = lines[first]
            _, mesh = add_mesh(ch, self.system, tube_vertices(points, radius), tube_faces(len(points)),
                               color, dynamic=True)
            self.tubes.append((mesh, lines, radius))
        self.lower_frame = np.min(lower_bounds, axis=0)
        self.upper_frame = np.max(upper_bounds, axis=0)
        self.update(first)

    def update(self, row):
        for body, centers, rotations in self.parts:
            body.SetPos(self.ch.ChVector3d(*centers[row]))
            body.SetRot(rotations[row])
        vector = self.ch.ChVector3d
        for mesh, lines, radius in self.tubes:
            vertices = mesh.GetCoordsVertices()
            for i, point in enumerate(tube_vertices(lines[row], radius).tolist()):
                vertices[i] = vector(*point)
        self.system.SetChTime(self.playback.first.times[row])
        if self.fea_spans:
            for span in self.fea_spans:
                span.update(row)
            self.system.Update()
            # Rebuild colors after the update has refreshed the elements' local frames.
            for span in self.fea_spans:
                span.mesh.UpdateVisualModel()

    def camera(self, row, span=None, direction=None, *, full_sweep=False):
        if span is None:
            low, high = self.lower_frame[row], self.upper_frame[row]
            if full_sweep:
                low, high = self.lower_frame.min(axis=0), self.upper_frame.max(axis=0)
            center, distance, direction = (low + high) / 2, 1.44 * np.linalg.norm(high - low), OVERVIEW_DIRECTION
        else:
            points = self.playback.lines[span][row]
            center = (points.min(axis=0) + points.max(axis=0)) / 2
            distance = max(6 * self.playback.radii[span], 2.1 * np.linalg.norm(np.ptp(points, axis=0)))
            if direction is None:
                direction = DETAIL_DIRECTIONS[0 if span == 0 else 1]
        eye = center + (distance / np.linalg.norm(direction)) * np.asarray(direction)
        return self.ch.ChVector3d(*eye), self.ch.ChVector3d(*center)


def render(visual):
    visual.BeginScene()
    visual.Render()
    visual.EndScene()


def save_png(visual, target):
    target = target.resolve()
    if target.exists():
        raise FileExistsError(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    # An ASCII basename also works when the project path contains Chinese characters.
    with TemporaryDirectory(dir=target.parent) as scratch, chdir(scratch):
        image = Path('frame.png')
        # Give ImGui a frame to size its panels before reading the previous swapchain image.
        for _ in range(3):
            render(visual)
        visual.WriteImageToFile(image.name)
        render(visual)
        if not image.is_file():
            render(visual)
        if not image.is_file():
            raise RuntimeError('Chrono VSG did not write the requested screenshot')
        image.rename(target)
    print(f'Saved {target}', flush=True)


def play(visual, window, scene, row, args, scale):
    playback = scene.playback
    times = playback.first.times
    playing, structure_visible = args.play and len(times) > 1, True
    nodes_visible = False
    position = times[row]
    previous_time = time.monotonic()
    shown = None
    if playback.field:
        print(f'{playback.field.symbol} | Gray: fixed spans | F5: beam surfaces / FEA nodes', flush=True)
    else:
        print('Active spans:', ', '.join(playback.labels), flush=True)
    print('Timeline seek | Space play/pause | Left/Right step | Home start | Z zero | 1-4 inspect | R first span | T last span | O overview | H structure', flush=True)

    while visual.Run():
        now = time.monotonic()
        old_row = row
        if playing:
            position = min(times[-1], position + (now - previous_time) * args.speed)
            row = int(np.searchsorted(times, position, side='right') - 1)
            playing = position < times[-1]
        previous_time = now
        keys, seek_row = window.events()
        if ESCAPE in keys:
            return
        if SPACE in keys and len(times) > 1 and not window.dragging:
            if not playing and row == len(times) - 1:
                row, position = 0, times[0]
            playing = not playing
        if seek_row is not None:
            row = seek_row
            position, playing = times[row], False
        if LEFT in keys or RIGHT in keys:
            row = int(np.clip(row + (1 if RIGHT in keys else -1), 0, len(times) - 1))
            position, playing = times[row], False
        if HOME in keys or ord('Z') in keys:
            row = 0 if HOME in keys else playback.indices.get((1, playback.zero), 0)
            position, playing = times[row], False
            keys.add(ord('O'))
        if keys.intersection(map(ord, 'ORT')):
            span = None if ord('O') in keys else playback.active_indices[0 if ord('R') in keys else -1]
            eye, center = scene.camera(row, span, full_sweep=HOME in keys)
            visual.SetCameraPosition(eye)
            visual.SetCameraTarget(center)
        if ord('H') in keys:
            structure_visible = not structure_visible
            visual.SetBodyObjVisibility(structure_visible, STRUCTURE_TAG)
        if NODE_VIEW in keys and scene.fea_spans:
            nodes_visible = not nodes_visible
            visual.SetBodyObjVisibility(nodes_visible, NODE_TAG)
            visual.SetFeaMeshVisibility(not nodes_visible)
        for i, (cycle, frame, span) in enumerate(playback.presets):
            if ord('1') + i in keys and (cycle, frame) in playback.indices:
                row = playback.indices[cycle, frame]
                position, playing = times[row], False
                eye, center = scene.camera(row, span, DETAIL_DIRECTIONS[min(i, 2)])
                visual.SetCameraPosition(eye)
                visual.SetCameraTarget(center)
                break
        if row != old_row:
            scene.update(row)
        if (row, playing) != shown:
            window.title(playback.caption(row, playing, scale))
            cycle, frame = int(playback.first.cycles[row]), int(playback.first.frames[row])
            window.show_frame(row, f'第 {cycle} 轮 · F{frame} · {times[row]:.2f} / {times[-1]:.2f} s', playing)
            shown = row, playing
        render(visual)
        time.sleep(.008)


def main():
    args = arguments()
    try:
        playback = Playback(args.run_folder, color=args.color)
        field = playback.field
        focus = playback.focus(args.view)
        if field and args.frame is None and args.view is None and not args.play:
            row, focus = playback.field_focus(args.cycle)
        else:
            row = playback.row_at(1 if args.cycle is None else args.cycle, args.frame)
        scale = None
        if field:
            manual = args.fx_limit if args.color == 'fx' else args.mz_limit
            scale = field_scale(field, manual, playback.field_peak)
        ch, fea, dll_handle = chrono_api(args.chrono_root)
        import pychrono.vsg3d as vsg

        scene = Scene(ch, playback, row, fea=fea, field_limit=scale.limit if scale else None)
        visual = vsg.ChVisualSystemVSG()
        visual.AttachSystem(scene.system)
        title = f'Chrono Cable Replay {os.getpid()}'
        visual.SetWindowTitle(title)
        visual.SetWindowSize(1180, 760)
        visual.SetBackgroundColor(ch.ChColor(.86, .89, .93))
        visual.SetCameraVertical(ch.CameraVerticalDir_Z)
        visual.SetCameraAngleDeg(36)
        visual.SetLightIntensity(1.)
        visual.SetLightDirection(5.55, .52)
        eye, center = scene.camera(row, focus,
                                   full_sweep=args.play or int(playback.first.frames[row]) < playback.zero)
        visual.AddCamera(eye, center)
        visual.SetBaseGuiVisibility(field is not None)
        if field:
            visual.EnableSkyTexture()
            visual.EnableShadows()
            display_limit = scale.limit * scale.multiplier
            label = f'{field.symbol} ({scale.unit})' + (' | peak clipped' if scale.clipped else '')
            visual.AddGuiColorbar(label, ch.ChVector2d(-display_limit, display_limit),
                                  scene.field_colormap, False, 300)
        visual.Initialize()
        if field:
            visual.SetBodyObjVisibility(False, NODE_TAG)
        else:
            visual.HideLogo()
        window = ReplayWindow(title)
        try:
            if args.screenshot:
                if not visual.Run():
                    raise RuntimeError('The Chrono VSG window closed before rendering')
                window.title(playback.caption(row, False, scale))
                save_png(visual, args.screenshot)
            else:
                window.add_timeline(len(playback.first.frames), reserve_chrono_panel=field is not None)
                play(visual, window, scene, row, args, scale)
        finally:
            window.close()
            visual.Quit()
            del visual
    except (ImportError, OSError, KeyError, ValueError, RuntimeError) as error:
        raise SystemExit(f'Chrono VSG: {error}') from error


if __name__ == '__main__':
    main()
