"""Run and archive cable analyses for the local Chrono control panel."""

from collections import deque
from copy import deepcopy
import csv
import ctypes
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from itertools import product
import json
from math import isfinite, prod
import os
from pathlib import Path
import re
from shutil import copyfile, rmtree
import subprocess
from threading import Lock, Thread
from uuid import uuid4
from zipfile import BadZipFile
from zlib import error as ZlibError

from view_chrono_vsg import CHRONO_INSTALL, Playback, np
from chrono_contact import BVH_MARGIN
from chrono_convergence import compare_steps
from chrono_exports import parse_section_eta
from chrono_quality import assess_result, mesh_elements, step_status
from chrono_topology import (MATERIAL, configured_model, display_names, flexible,
                             index_by_id, load_model, result_model, spans, validate)


DEFAULTS = {
    'mode': 'independent', 'model_id': '', 'expected_digest': '', 'lengths': {}, 'materials': {}, 'constraints': {},
    'name': '', 'input_dir': '', 'elements': 72, 'cycles': 1,
    'solver': 'LU', 'refinements': 2, 'until': None, 'contact': True,
    'gravity': False, 'gravity_x_m_s2': 0., 'gravity_y_m_s2': 0., 'gravity_z_m_s2': -9.80665,
    'contact_kn': 300., 'contact_gn': .025, 'contact_mu': 0., 'contact_kt': 300., 'contact_gt': 0.,
    'fixture_bindings': {}, 'fixture_contact': False, 'fixture_kn': 300., 'fixture_gn': .025,
    'fixture_mu': 0., 'fixture_kt': 300., 'fixture_gt': 0., 'safety_gap_mm': 0.,
    'diameter_mm': 8., 'young_mpa': .8,
    'poisson': .4, 'density': 1500., 'rayleigh_alpha': .12, 'rayleigh_beta': .003,
    'max_iters': 32, 'replay_divisions': 4, 'clearance': True,
    'verify_steps': False, 'max_doublings': 2, 'tolerance_pct': 5., 'tolerance_mm': .1,
    'penetration_limit_mm': .5, 'auto_mesh': False,
    'output_nodes': False, 'node_output_every': 4,
    'output_sections': False, 'section_output_every': 4, 'section_eta': '-1,0,1',
    'output_mesh': False, 'mesh_frame_every': 1,
}
NUMERIC_OPTIONS = {
    'elements': '梁单元数', 'cycles': '循环次数', 'refinements': '积分细分数', 'until': '结束帧',
    'gravity_x_m_s2': '重力 X 分量', 'gravity_y_m_s2': '重力 Y 分量', 'gravity_z_m_s2': '重力 Z 分量',
    'contact_kn': '接触法向刚度', 'contact_gn': '接触法向阻尼', 'contact_mu': '摩擦系数',
    'contact_kt': '接触切向刚度', 'contact_gt': '接触切向阻尼', 'diameter_mm': '线缆外径',
    'fixture_kn': '夹具法向刚度', 'fixture_gn': '夹具法向阻尼', 'fixture_mu': '夹具滑动摩擦系数',
    'fixture_kt': '夹具切向刚度', 'fixture_gt': '夹具切向阻尼', 'safety_gap_mm': '安全间隙',
    'young_mpa': '弹性模量', 'poisson': '泊松比', 'density': '密度',
    'rayleigh_alpha': '瑞利阻尼 α', 'rayleigh_beta': '瑞利阻尼 β',
    'max_iters': '最大迭代次数', 'replay_divisions': '回放梁单元细分数',
    'node_output_every': '节点输出步距', 'section_output_every': '截面输出步距',
    'mesh_frame_every': '网格输出帧距',
    'max_doublings': '最多加密次数', 'tolerance_pct': '力与曲率相对容差',
    'tolerance_mm': '位置和距离容差', 'penetration_limit_mm': '穿透报警阈值',
}
GRAVITY_COMPONENTS = ('gravity_x_m_s2', 'gravity_y_m_s2', 'gravity_z_m_s2')
SOLVER_OPTIONS = (
    'elements', 'cycles', 'solver', 'refinements', 'until',
    'rayleigh_alpha', 'rayleigh_beta', 'max_iters', 'replay_divisions',
)
INTEGER_MINIMUMS = {'elements': 4, 'cycles': 1, 'refinements': 1, 'max_iters': 1, 'replay_divisions': 1, 'max_doublings': 1,
                    'node_output_every': 1, 'section_output_every': 1, 'mesh_frame_every': 1}
NONNEGATIVE_OPTIONS = ('contact_gn', 'contact_mu', 'contact_kt', 'contact_gt', 'rayleigh_alpha', 'rayleigh_beta',
                       'fixture_gn', 'fixture_mu', 'fixture_kt', 'fixture_gt', 'safety_gap_mm', 'penetration_limit_mm')
INPUT_FILES = ('kinematics.npz', 'rigid_meshes.npz', 'fixture_meshes.npz')
MODEL_FILES = (*INPUT_FILES, 'model.json')
SOURCE_TOLERANCE = 1.e-9  # The solver uses this frame tolerance for the end of the first cycle.
REPLAY_MODES = ('fx', 'mz', 'span')
ACTIVE = ('queued', 'running', 'cancelling')
TERMINAL = ('complete', 'failed', 'cancelled')
MAX_BATCH = 512
MAX_ITERATION = int(np.iinfo(np.int32).max)
MAX_SCALAR = float(np.finfo(np.float32).max)
MIN_SCALAR = float(np.finfo(np.float32).smallest_subnormal)
RECENT_LINES = 120
PROGRESS_LINE = re.compile(r'\b(?:progress|positions processed)\s+(\d+)\s*/\s*(\d+)')
RUN_ID = re.compile(r'[0-9a-f]{32}')
SCRIPTS = Path(__file__).resolve().parent
PYTHON = SCRIPTS / 'python312' / 'python.exe'


class Cancelled(Exception):
    """The user stopped the current run before it reached a terminal state."""


class IntegrationError(RuntimeError):
    """A smaller time step may resolve HHT or sliding guide tracking failure."""


@dataclass
class Run:
    folder: Path
    state: dict
    logs: deque = field(default_factory=lambda: deque(maxlen=RECENT_LINES))

    @property
    def inputs(self):
        return self.folder / 'inputs'

    def snapshot(self, *, include_logs=True):
        state = self.state.copy()
        if not include_logs and 'quality' in state:
            state['quality'] = {key: state['quality'][key] for key in ('time_status', 'warning_count')}
        state = deepcopy(state)
        if include_logs:
            state['logs'] = list(self.logs)
        return state

    def persist(self, **changes):
        state = self.state | changes
        temporary = self.folder / '.run.json.tmp'
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
        temporary.replace(self.folder / 'run.json')
        self.state = state


def normalized_parameters(raw):
    if not isinstance(raw, dict):
        raise ValueError('算例参数应为对象。')
    unknown = raw.keys() - DEFAULTS.keys()
    if unknown:
        raise ValueError(f'未知参数 {next(iter(unknown))}。')
    params = deepcopy(DEFAULTS | raw)
    if params['mode'] not in ('independent', 'coupled'):
        raise ValueError('请选择独立求解或联合求解。')
    for key in ('lengths', 'materials', 'constraints', 'fixture_bindings'):
        if not isinstance(params[key], dict):
            raise ValueError(f'{key} 应为按 ID 记录的模型参数。')
    for key in ('name', 'input_dir', 'model_id', 'expected_digest'):
        if not isinstance(params[key], str) or '\0' in params[key]:
            raise ValueError(f'{key} 应为文本。')
        params[key] = params[key].strip()
    if params['name'] and not params['name'].isprintable():
        raise ValueError('算例名称应为单行文本。')
    if params['solver'] not in ('LU', 'QR'):
        raise ValueError('求解器应为 LU 或 QR。')
    for key in ('contact', 'fixture_contact', 'clearance', 'gravity', 'output_nodes', 'output_sections', 'output_mesh',
                'verify_steps', 'auto_mesh'):
        if type(params[key]) is not bool:
            raise ValueError(f'{key} 应为开关值。')
    for key, label in NUMERIC_OPTIONS.items():
        raw_value = params[key]
        if key == 'until' and raw_value is None:
            continue
        try:
            if isinstance(raw_value, bool):
                raise TypeError
            value = float(raw_value)
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError(f'{label}应为有限数值。') from error
        if not isfinite(value):
            raise ValueError(f'{label}应为有限数值。')
        if key in INTEGER_MINIMUMS:
            minimum = INTEGER_MINIMUMS[key]
            if not value.is_integer() or value < minimum:
                raise ValueError(f'{label}应为大于或等于 {minimum} 的整数。')
            if value > MAX_ITERATION:
                raise ValueError(f'{label}超出 32 位整数范围。')
            params[key] = int(value)
            continue
        if value != 0 and not MIN_SCALAR <= abs(value) <= MAX_SCALAR:
            raise ValueError(f'{label}超出求解与回放支持的数值范围。')
        if key == 'poisson':
            if not 0 <= value < .5:
                raise ValueError('泊松比应大于或等于 0，小于 0.5。')
        elif key == 'until':
            if abs(value) > MAX_ITERATION:
                raise ValueError('结束帧超出支持范围。')
        elif key in NONNEGATIVE_OPTIONS:
            if value < 0:
                raise ValueError(f'{label}应大于或等于 0。')
        elif key not in GRAVITY_COMPONENTS and value <= 0:
            raise ValueError(f'{label}应大于 0。')
        params[key] = value
    if params['max_doublings'] > 4 or params['tolerance_pct'] > 100:
        raise ValueError('最多加密 1 至 4 次，相对容差须大于 0 且不超过 100%。')
    if params['verify_steps'] and params['refinements'] * 2**params['max_doublings'] > MAX_ITERATION:
        raise ValueError('自动加密后的积分细分超出 32 位整数范围。')
    stations = parse_section_eta(params['section_eta'])
    params['section_eta'] = ','.join(str(int(eta)) if eta.is_integer() else str(eta) for eta in stations)
    if (params['contact'] or params['fixture_contact']) and params['diameter_mm'] / 2000 <= BVH_MARGIN:
        raise ValueError(f'启用结构或夹具接触时，线缆外径需大于 {BVH_MARGIN * 2000:g} mm，以保留正的接触球半径。')
    if ((params['contact'] or params['mode'] == 'coupled') and params['contact_mu'] > 0
            and params['contact_kt'] == params['contact_gt'] == 0):
        raise ValueError('启用滑动摩擦时，切向刚度和切向阻尼至少有一项须大于 0。')
    if params['fixture_contact'] and params['fixture_mu'] > 0 and params['fixture_kt'] == params['fixture_gt'] == 0:
        raise ValueError('启用夹具滑动摩擦时，切向刚度和切向阻尼至少有一项须大于 0。')
    return params


def input_directory(base, params, *, inspect_only=False):
    if not params['input_dir']:
        raise ValueError('请选择示例或包含 model.json 的模型目录。')
    requested = Path(params['input_dir'])
    if (requested.drive and not requested.is_absolute()) or requested.anchor.startswith('\\\\'):
        raise ValueError('请输入本机导出文件夹的路径。')
    try:
        source = (base / requested).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ValueError(f'无法读取运动输入 {requested}。{error}') from error
    for name in MODEL_FILES:
        if not (source / name).is_file():
            raise ValueError(f'输入文件夹缺少 {name}。')
    if not inspect_only:
        model = load_model(source)
        if params['until'] is None:
            params['until'] = model['motion']['end_frame']
        validate_source_timeline(source / INPUT_FILES[0], params, model)
    return source


def input_digest(directory, expected=None):
    digest = sha256()
    for name in MODEL_FILES:
        with (directory / name).open('rb') as source:
            digest.update(source.seek(0, os.SEEK_END).to_bytes(8, 'big'))
            source.seek(0)
            for block in iter(lambda: source.read(1024 * 1024), b''):
                digest.update(block)
    value = digest.hexdigest()
    if expected and expected != value:
        raise ValueError('模型、运动或网格在载入后发生变化。请重新载入历史参数，或在「模型与夹点」恢复模型默认属性以读取新输入。')
    return value


def batch_axis(values, label):
    if not isinstance(values, list) or not values or len(values) > MAX_BATCH:
        raise ValueError(f'{label} 需要 1 至 {MAX_BATCH} 个数值。')
    if any(type(value) not in (int, float) or not 0 < value < float('inf') for value in values):
        raise ValueError(f'{label} 需要大于 0 的有限数值。')
    if any(not MIN_SCALAR <= value <= MAX_SCALAR for value in values):
        raise ValueError(f'{label}超出求解与回放支持的数值范围。')
    axis = list(map(float, values))
    if len(set(axis)) != len(axis):
        raise ValueError(f'{label} 存在重复值。')
    return axis


def available_commit_bytes():
    if os.name != 'nt':
        return np.iinfo(np.intp).max

    class MemoryStatus(ctypes.Structure):
        _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong), *[
            (name, ctypes.c_ulonglong) for name in ('total_physical', 'available_physical',
             'total_pagefile', 'available_pagefile', 'total_virtual', 'available_virtual', 'extended_virtual')
        ]]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return min(status.available_pagefile, status.available_virtual)
    return np.iinfo(np.intp).max


def validate_source_timeline(path, params, model=None):
    try:
        with np.load(path, allow_pickle=False) as archive:
            frames, times, reference_frames = (archive[key] for key in ('frames', 'times_s', 'reference_frames'))
    except (OSError, KeyError, TypeError, ValueError, BadZipFile, EOFError) as error:
        raise ValueError(f'无法读取运动输入 {path.name}。{error}') from error
    if (frames.ndim != 1 or len(frames) < 2 or times.shape != frames.shape
            or frames.dtype.kind not in 'iuf' or times.dtype.kind not in 'iuf'
            or not np.isfinite(frames).all() or not np.isfinite(times).all()):
        raise ValueError('运动输入需要一维、长度相同且有限的帧号和时间序列。')
    for values in (frames, times):
        steps = np.diff(values.astype(float))
        if np.any(steps <= 0) or not np.allclose(steps, steps[0], rtol=0., atol=SOURCE_TOLERANCE):
            raise ValueError('运动输入的帧号与时间均须递增且等间隔。')
    model = model or load_model(path.parent)
    motion = model['motion']
    reference = motion['reference_frame']
    matching_zero = np.flatnonzero(frames == reference)
    if (reference_frames.dtype.kind not in 'iuf' or not np.array_equal(reference_frames, [frames[0], reference])
            or frames[0] != motion['start_frame'] or frames[-1] != motion['end_frame'] or not len(matching_zero)):
        raise ValueError('动画起止帧、初始姿态或循环起点与模型清单不一致。')
    if params['until'] + SOURCE_TOLERANCE < frames[1]:
        raise ValueError(f'结束帧应至少包含两个姿态采样，最早为 F{frames[1]:g}。')
    integer_frames = frames == np.rint(frames)
    if np.count_nonzero(integer_frames) != int(frames[-1] - frames[0]) + 1:
        raise ValueError('运动输入需保留每个整数帧的姿态，以供 Chrono 回放。')
    continuation = int(matching_zero[0]) + 1
    repeats = params['cycles'] - 1
    if repeats:
        if continuation == len(frames):
            raise ValueError(f'多轮运行需要 F{reference} 之后的工作姿态。')
        if params['until'] < frames[-1]:
            raise ValueError(f'多轮运行需覆盖完整姿态，结束帧至少为 {frames[-1]:g}。')
    last = np.searchsorted(frames, params['until'] + SOURCE_TOLERANCE, side='right')
    samples = int(last) + repeats * (len(frames) - continuation)
    replay_samples = int(integer_frames[:last].sum()) + repeats * int(integer_frames[continuation:].sum())
    refinements = params['refinements'] * (2**params['max_doublings'] if params.get('verify_steps') else 1)
    ticks = (samples - 1) * refinements + 1
    # Per tick: 3 scalar arrays and 2 ends with 3 position and 4 quaternion values.
    # Reconstructed centerlines are also retained for every replay frame until writing.
    bytes_per_float = np.dtype(np.float64).itemsize
    contacts = 4 * bool(params['contact'] and model['parts']) + 5 * bool(params.get('fixture_contact') and model['fixtures'])
    if params.get('mode') == 'coupled' and len(flexible(model)) > 1:
        contacts += 4
    trajectory_bytes = ticks * (3 + 2 * (3 + 4) + contacts) * bytes_per_float
    centerline_bytes = replay_samples * (params['elements'] * params['replay_divisions'] + 1) * 3 * bytes_per_float
    parallel = len(flexible(model)) if params.get('mode') == 'coupled' else 1
    if parallel * (trajectory_bytes + centerline_bytes) > available_commit_bytes():
        raise ValueError('按当前循环数、积分细分和回放细分生成的轨迹已超出本机可用内存。')
    return (0, continuation - 1)


def validate_motion_fields(motion, paths, model):
    count = len(motion['frames'])
    if (paths.ndim != 3 or paths.shape[0] != count or paths.shape[2] != 3
            or paths.dtype.kind not in 'iuf' or not np.isfinite(paths).all()):
        raise ValueError('走线 paths 需要逐帧保存有限的三维坐标。')
    anchors = model['anchors']
    vertices = [item['vertex'] for item in anchors]
    if (max(vertices) >= paths.shape[1] or not np.array_equal(motion['anchor_path_indices'], vertices)
            or not np.array_equal(motion['anchor_ids'], list(index_by_id(anchors)))):
        raise ValueError('夹点 ID、次序或中心线顶点与运动输入不一致，请重新导出。')
    for name, shape in (('anchor_positions', (count, len(anchors), 3)), ('anchor_tangents', (count, len(anchors), 3)),
                        ('anchor_world', (count, len(anchors), 4, 4))):
        values = motion[name]
        if values.shape != shape or values.dtype.kind not in 'iuf' or not np.isfinite(values).all():
            raise ValueError(f'{name} 需要维度为 {shape} 的有限数值。')
    positions, tangents, matrices = (motion[key] for key in ('anchor_positions', 'anchor_tangents', 'anchor_world'))
    if not np.allclose(positions, matrices[..., :3, 3], rtol=0, atol=2.e-5) or not np.allclose(
            positions, paths[:, vertices], rtol=0, atol=2.e-5):
        raise ValueError('逐帧夹点与世界变换或走线顶点不一致。')
    if not np.allclose(np.linalg.norm(tangents, axis=-1), 1., atol=1.e-5) or np.any(np.linalg.det(matrices[..., :3, :3]) <= 0):
        raise ValueError('夹口切向应为单位向量，夹口坐标系不能退化或镜像。')
    for column, anchor in enumerate(anchors):
        axis = anchor['axis']
        vector = matrices[:, column, :3, 'XYZ'.index(axis[1])] * (1 if axis[0] == '+' else -1)
        if not np.allclose(vector / np.linalg.norm(vector, axis=1)[:, None], tangents[:, column], atol=1.e-5):
            raise ValueError(f'{anchor["name"]} 的切向和所选局部轴不一致。')


def validate_display_geometry(directory, reference_rows, model=None):
    model = model or load_model(directory)
    with np.load(directory / INPUT_FILES[0], allow_pickle=False) as motion:
        paths = motion['paths']
        validate_motion_fields(motion, paths, model)
        if not np.array_equal(motion['references'], paths[list(reference_rows)]):
            raise ValueError('导出的参考中心线与初始帧、循环起点对应的中心线不一致。')
        for kind, filename in zip(('part', 'fixture'), INPUT_FILES[1:]):
            names_key, world_key = f'{kind}_names', f'{kind}_world'
            names, transforms = motion[names_key], motion[world_key]
            if (names.ndim != 1 or names.tolist() != [item['name'] for item in model[kind + 's']]
                    or transforms.shape != (len(paths), len(names), 4, 4)
                    or transforms.dtype.kind not in 'iuf' or not np.isfinite(transforms).all()
                    or not np.allclose(transforms[..., 3, :], (0., 0., 0., 1.), rtol=0., atol=SOURCE_TOLERANCE)):
                raise ValueError(f'{filename} 对应的运动矩阵与部件清单不一致。')
            linear = transforms[..., :3, :3].astype(np.float64, copy=False)
            u, singular, v = np.linalg.svd(linear)
            rotations = u @ v
            stretch = np.swapaxes(rotations, -1, -2) @ linear
            if (np.any(singular <= 0) or not np.allclose(np.linalg.det(rotations), 1., rtol=0., atol=1.e-8)
                    or not np.allclose(stretch, stretch[0], rtol=0., atol=5.e-6)):
                raise ValueError(f'{filename} 的部件需要使用有限且尺度恒定的刚体运动。')
            with np.load(directory / filename, allow_pickle=False) as geometry:
                if names_key not in geometry or not np.array_equal(geometry[names_key], names):
                    raise ValueError(f'{filename} 的网格清单与运动数据不一致。')
                for index, name in enumerate(names):
                    try:
                        vertices, triangles = (geometry[f'{key}_{index}'] for key in ('vertices', 'triangles'))
                    except KeyError as error:
                        raise ValueError(f'{filename} 缺少部件 {name} 的网格数据。') from error
                    if (vertices.ndim != 2 or vertices.shape[1] != 3 or not len(vertices)
                            or vertices.dtype.kind not in 'iuf' or not np.isfinite(vertices).all()
                            or triangles.ndim != 2 or triangles.shape[1] != 3 or not len(triangles)
                            or triangles.dtype.kind not in 'iu' or triangles.min() < 0
                            or triangles.max() >= len(vertices)):
                        raise ValueError(f'{filename} 中部件 {name} 的顶点或三角面无效。')


def validate_csv_timeline(path, frames, cycles, times):
    with path.open(encoding='utf-8-sig', newline='') as file:
        rows = csv.DictReader(file)
        if not {'frame', 'cycle', 'time_s'} <= set(rows.fieldnames or ()):
            raise ValueError(f'{path.name} 缺少帧号、轮次或时间。')
        for row, frame, cycle, when in zip(rows, frames, cycles, times, strict=True):
            if float(row['frame']) != frame or int(row['cycle']) != cycle or float(row['time_s']) != when:
                raise ValueError(f'{path.name} 与结果中的姿态时间轴不一致。')


def summarize_span(path, clearance):
    with np.load(path, allow_pickle=False) as archive:
        names = archive['metric_names'].tolist()
        values = archive['metrics']
        frames, cycles, times = (archive[key] for key in ('metric_frames', 'metric_cycle', 'metric_times_s'))
        if values.shape != (len(frames), len(names)) or not len(frames) or not np.isfinite(values).all():
            raise ValueError(f'{path.name} 中的求解指标不完整。')
        if not np.isfinite(times).all() or not np.all(np.diff(times) > 0):
            raise ValueError(f'{path.name} 中的求解指标时间轴无效。')
        validate_csv_timeline(path.with_suffix('.csv'), frames, cycles, times)
        metrics = {
            'length_mm': float(archive['rest_length_mm'].item()),
            'min_radius_mm': float(values[:, names.index('reconstructed_bend_radius_mm')].min()),
            'max_tension_n': max(0., float(values[:, names.index('max_axial_force_N')].max())),
            'min_axial_force_n': float(values[:, names.index('min_axial_force_N')].min()),
            'min_structure_gap_mm': None,
            'interference_frames': None,
            'structure_warning_frames': None,
            'min_fixture_gap_mm': None,
            'fixture_interference_frames': None,
            'fixture_warning_frames': None,
        }
        if clearance:
            prefix = path.parent / 'clearance' / path.stem
            replay_frames, replay_cycles, replay_times = (archive[key] for key in ('frames', 'cycle', 'times_s'))
            validate_csv_timeline(prefix.with_suffix('.csv'), replay_frames, replay_cycles, replay_times)
            report = json.loads(prefix.with_suffix('.json').read_text(encoding='utf-8'))
            summary = report['summary']['all']
            if report['source_run'] != path.name or summary['samples'] != len(replay_frames):
                raise ValueError(f'{prefix.name} 的净空检查与求解结果不一致。')
            for kind, count_key in (('structure', 'interference_frames'), ('fixture', 'fixture_interference_frames')):
                gap = f'{kind}_gap_mm'
                if summary[gap] is not None:
                    metrics[f'min_{gap}'] = float(summary[gap][gap])
                    metrics[count_key] = int(summary[f'{kind}_interference']['count'])
                    metrics[f'{kind}_warning_frames'] = int(summary[f'{kind}_warning']['count'])
        if any(value is not None and not isfinite(value) for value in metrics.values()):
            raise ValueError(f'{path.name} 的参考长度或净空无效。')
        return metrics


class RunManager:
    def __init__(self, base_directory: Path, blender: Path | None = None, *, runs_directory: Path | None = None):
        self.base = Path(base_directory).resolve()
        self.root = Path(runs_directory or self.base / 'data' / 'ui_runs').resolve()
        self.library = self.root / 'models'
        self.blender = Path(blender).resolve() if blender is not None else None
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._jobs = {}
        self._pending = deque()
        self._sequence = 0
        self._paused = False
        self._active_id = None
        self._worker = None
        self._process = None
        self._closing = False
        self._restore_history()

    def _restore_history(self):
        queued_models = {}
        read_errors = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError,
                       EOFError, BadZipFile, ZlibError, RuntimeError)
        for status_file in self.root.glob('*/run.json'):
            folder = status_file.parent
            try:
                if not RUN_ID.fullmatch(folder.name) or folder.resolve() != folder:
                    continue
                state = json.loads(status_file.read_text(encoding='utf-8-sig'))
                if (state['id'] != folder.name or state['status'] not in (*ACTIVE, *TERMINAL)
                        or not isinstance(state['started_at'], str) or not isinstance(state['params'], dict)
                        or type(state.get('queue_order', 0)) is not int):
                    continue
                if 'batch_id' in state and (not RUN_ID.fullmatch(state['batch_id'])
                        or any(type(state.get(key)) is not int for key in ('batch_index', 'batch_count', 'attempt'))
                        or not 1 <= state['batch_index'] <= state['batch_count'] or state['attempt'] < 1):
                    continue
                state['folder'] = str(folder)
                params = state['params']
                run = Run(folder, state)
                if 'model' in state:
                    validate(state['model'])
                log = folder / 'run.log'
                if log.is_file():
                    with log.open(encoding='utf-8', errors='replace') as file:
                        run.logs.extend(line.rstrip('\r\n') for line in file)
                try:
                    if state['status'] == 'queued':
                        state['params'] = normalized_parameters(params)
                    if 'model' not in state:
                        if (folder / 'model.json').is_file() or (run.inputs / 'model.json').is_file():
                            state['model'] = result_model(folder)
                        elif state['status'] == 'queued':
                            source = input_directory(self.base, state['params'], inspect_only=True)
                            if source not in queued_models:
                                queued_models[source] = load_model(source)
                            state['model'] = configured_model(queued_models[source], state['params'])
                        else:
                            continue
                    if params.get('model_id') and params['model_id'] != state['model']['id']:
                        continue
                except read_errors as error:
                    if 'model' not in state or state['status'] != 'queued':
                        continue
                    if state['status'] in ACTIVE:
                        self._finish(run, 'failed', f'无法恢复算例。{error}')
                if run.state['status'] == 'queued':
                    state['message'] = '上次未开始计算，继续队列后将按顺序求解。'
                elif run.state['status'] in ACTIVE:
                    self._finish(run, 'failed', '上次程序退出，算例未运行完毕。')
                self._jobs[folder.name] = run
                self._sequence = max(self._sequence, state.get('queue_order', 0))
            except read_errors:
                continue
        queued = [run.state for run in self._jobs.values() if run.state['status'] == 'queued']
        self._pending.extend(item['id'] for item in sorted(queued, key=lambda item: (item.get('queue_order', 0), item['started_at'])))
        self._paused = bool(self._pending)

    def _source(self, params):
        if params['clearance'] and (self.blender is None or not self.blender.is_file()):
            raise ValueError('净空检查需要本机 Blender。可关闭净空检查后运行线缆求解。')
        return input_directory(self.base, params)

    def _enqueue(self, entries, source, digest):
        if self._closing:
            raise ValueError('程序正在退出。')
        created = []
        definition = load_model(source)
        span_names = display_names(definition)['spans']
        try:
            for params, metadata in entries:
                model = configured_model(definition, params)
                params['model_id'] = model['id']
                params['lengths'] = {span['id']: span['length_mm'] for span in flexible(model)}
                params['materials'] = {cable['id']: {key: cable[key] for key in MATERIAL} for cable in model['cables']}
                params.update(params['materials'][model['cables'][0]['id']])
                params['until'] = min(params['until'], model['motion']['end_frame'])
                job_id = uuid4().hex
                folder = self.root / job_id
                self._sequence += 1
                name = params['name'] or '，'.join(
                    f"{span_names[span['id']]} {span['length_mm']:g} mm" for span in flexible(model))
                state = dict(id=job_id, name=name, status='queued', stage='queued', progress=0.,
                             params=params, model=model, started_at=datetime.now().astimezone().isoformat(timespec='microseconds'),
                             folder=str(folder), input_label=str(source), input_digest=digest, message='已加入计算队列。',
                             queue_order=self._sequence, metrics=None, replay_modes=[], **metadata)
                run = Run(folder, state)
                folder.mkdir()
                created.append(run)
                run.persist()
        except Exception:
            for run in created:
                (run.folder / '.run.json.tmp').unlink(missing_ok=True)
                (run.folder / 'run.json').unlink(missing_ok=True)
                run.folder.rmdir()
            raise
        for run in created:
            job_id = run.state['id']
            self._jobs[job_id] = run
            self._pending.append(job_id)
        self._start_next()
        return created[0].snapshot()

    def _start_next(self):
        if self._closing or self._paused or self._active_id is not None:
            return
        while self._pending:
            job_id = self._pending.popleft()
            run = self._jobs[job_id]
            self._active_id = job_id
            self._worker = Thread(target=self._run_job, args=(run,), name=f'chrono-run-{job_id[:8]}', daemon=True)
            try:
                self._worker.start()
                return
            except RuntimeError as error:
                self._active_id = self._worker = None
                self._finish(run, 'failed', str(error))

    def create(self, params: dict) -> dict:
        params = normalized_parameters(params)
        source = self._source(params)
        digest = input_digest(source, params.pop('expected_digest'))
        with self._lock:
            if self._active_id is not None or self._pending:
                raise ValueError('队列中已有算例，请等队列完成或停止后再提交。')
            self._paused = False
            return self._enqueue([(params, {})], source, digest)

    def create_batch(self, params: dict, *, lengths, young=None) -> dict:
        params = normalized_parameters(params)
        source = self._source(params)
        model = configured_model(load_model(source), params)
        active = index_by_id(flexible(model))
        if not isinstance(lengths, dict) or lengths.keys() - active.keys() or (not lengths and young is None):
            raise ValueError('请选择当前模型的活动段或弹性模量扫描。')
        span_names = display_names(model)['spans']
        axes = [batch_axis(values, span_names[key]) for key, values in lengths.items()]
        if young is not None:
            axes.append(batch_axis(young, '弹性模量'))
        count = prod(len(axis) for axis in axes)
        if count > MAX_BATCH:
            raise ValueError(f'本次共有 {count} 组参数，请拆分为每批不超过 {MAX_BATCH} 组。')
        digest = input_digest(source, params.pop('expected_digest'))
        batch_id = uuid4().hex
        entries = []
        for index, values in enumerate(product(*axes), start=1):
            item = deepcopy(params)
            item['lengths'].update(zip(lengths, values))
            if young is not None:
                item['young_mpa'] = values[-1]
                for cable in model['cables']:
                    item['materials'].setdefault(cable['id'], {})['young_mpa'] = values[-1]
            entries.append((item, dict(batch_id=batch_id, batch_index=index, batch_count=count, attempt=1)))
        with self._lock:
            first = self._enqueue(entries, source, digest)
        return dict(batch_id=batch_id, first_id=first['id'], count=count)

    def _retry(self, states):
        entries = []
        for state in states:
            metadata = dict(retry_of=state['id'], attempt=state.get('attempt', 1) + 1)
            if state.get('batch_id'):
                metadata.update({key: state[key] for key in ('batch_id', 'batch_index', 'batch_count')})
            entries.append((normalized_parameters(state['params'] | state.get('requested', {})), metadata))
        source = self._source(entries[0][0])
        digest = input_digest(source)
        if any(state.get('input_digest', digest) != digest for state in states):
            raise ValueError('原始运动或网格输入已变更。请载入参数并创建新算例。')
        return self._enqueue(entries, source, digest)

    def retry(self, job_id: str) -> dict:
        with self._lock:
            state = self._jobs[job_id].state
            if state['status'] not in ('failed', 'cancelled'):
                raise ValueError('只能重试失败或已取消的算例。')
            if state.get('batch_id') and any(
                run.state['batch_index'] == state['batch_index'] and run.state['attempt'] > state['attempt']
                for run in self._batch_members(state['batch_id'])
            ):
                raise ValueError('该组合已经重试，请查看批次中的最新记录。')
            if any(run.state.get('retry_of') == job_id for run in self._jobs.values()):
                raise ValueError('该记录已经重试，请查看最新记录。')
            return self._retry([state])

    def _batch_members(self, batch_id):
        if not batch_id:
            raise ValueError('未指定批次。')
        members = [run for run in self._jobs.values() if run.state.get('batch_id') == batch_id]
        if not members:
            raise ValueError('未找到此批次。')
        return members

    def retry_batch(self, batch_id: str) -> dict:
        with self._lock:
            latest = {}
            for run in self._batch_members(batch_id):
                state = run.state
                index = state['batch_index']
                if index not in latest or state['attempt'] > latest[index]['attempt']:
                    latest[index] = state
            failed = [latest[index] for index in sorted(latest) if latest[index]['status'] == 'failed']
            if not failed:
                raise ValueError('此批次没有待重试的失败算例。')
            first = self._retry(failed)
        return dict(batch_id=batch_id, count=len(failed), first_id=first['id'])

    def _queue_status(self):
        return dict(paused=self._paused, pending=len(self._pending), active_id=self._active_id, max_batch=MAX_BATCH)

    def queue_status(self) -> dict:
        with self._lock:
            return self._queue_status()

    def set_paused(self, paused: bool) -> dict:
        with self._lock:
            self._paused = paused
            self._start_next()
            return self._queue_status()

    def workbench_state(self) -> dict:
        with self._lock:
            ordered = sorted(self._jobs.values(), key=lambda item: (item.state['started_at'], item.state.get('queue_order', 0)), reverse=True)
            return {'runs': [run.snapshot(include_logs=False) for run in ordered], 'queue': self._queue_status()}

    def list(self) -> list[dict]:
        return self.workbench_state()['runs']

    def get(self, job_id: str) -> dict:
        with self._lock:
            return self._jobs[job_id].snapshot()

    def active(self) -> bool:
        with self._lock:
            return self._active_id is not None or bool(self._pending)

    def cancel(self, job_id: str) -> dict:
        with self._lock:
            run = self._jobs[job_id]
            if run.state['status'] in ('cancelling', 'cancelled'):
                return run.snapshot()
            if run.state['status'] not in ACTIVE:
                raise ValueError('只能停止正在排队或运行的算例。')
            self._cancel(run)
            return run.snapshot()

    def cancel_batch(self, batch_id: str) -> dict:
        with self._lock:
            members = [run for run in self._batch_members(batch_id) if run.state['status'] in ('running', 'queued')]
            for run in members:
                self._cancel(run)
        return dict(batch_id=batch_id, count=len(members))

    def delete(self, job_id: str) -> dict:
        with self._lock:
            run = self._jobs[job_id]
            if job_id == self._active_id or run.state['status'] not in TERMINAL:
                raise ValueError('请在算例结束后删除。')
            folder = self.root / job_id
            if not RUN_ID.fullmatch(job_id) or folder.resolve() != folder:
                raise ValueError('算例结果文件夹位置无效。')
            if not folder.exists():
                del self._jobs[job_id]
                return {'id': job_id}
            if not folder.is_dir():
                raise ValueError('算例结果文件夹位置无效。')

            # Rename first so a partial filesystem cleanup cannot restore the run on restart.
            pending = self.root / f'.deleting-{job_id}'
            if pending.resolve() != pending or pending.exists():
                raise ValueError('算例文件夹无法移出历史目录。')
            try:
                folder.rename(pending)
            except PermissionError as exc:
                raise ValueError('无法删除算例文件夹。请关闭此算例的 Chrono 回放和占用结果文件的程序，并检查文件夹权限。') from exc
            del self._jobs[job_id]

        try:
            if pending.resolve(strict=True) != pending:
                raise OSError('待清理文件夹的位置已变更。')
            rmtree(pending)
        except OSError:
            return {'id': job_id, 'warning': f'算例已从历史中移除。部分文件未能删除，请检查文件夹 {pending}。'}
        return {'id': job_id}

    def shutdown(self) -> None:
        with self._lock:
            self._closing = True
            worker = self._worker
            if self._active_id is not None:
                self._cancel(self._jobs[self._active_id])
        if worker is not None:
            worker.join()

    def _cancel(self, run):
        if run.state['id'] != self._active_id:
            self._finish(run, 'cancelled', '已从队列取消，未开始求解。')
            self._pending.remove(run.state['id'])
            return
        run.state.update(status='cancelling', message='正在停止当前算例。')
        try:
            if self._process is not None:
                self._terminate(self._process)
        finally:
            run.persist()

    @staticmethod
    def _terminate(process):
        if process.poll() is None:
            try:
                process.terminate()
            except OSError:
                if process.poll() is None:
                    raise

    @staticmethod
    def _check_cancelled(run):
        if run.state['status'] == 'cancelling':
            raise Cancelled

    def _stage(self, run, stage, text, progress):
        with self._lock:
            self._check_cancelled(run)
            run.persist(status='running', stage=stage, message=text, progress=progress)

    @staticmethod
    def _finish(run, status, text, metrics=None):
        quality = run.state.get('quality')
        if quality and status in ('failed', 'cancelled'):
            if quality['time_status'] == 'checking':
                quality['time_status'] = status
            if quality['levels'][-1]['status'] == 'running':
                quality['levels'][-1].update(status=status, error=text)
        run.persist(status=status, stage=status, message=text, metrics=metrics,
                    progress=1. if status == 'complete' else run.state['progress'],
                    replay_modes=list(REPLAY_MODES) if status == 'complete' else [])

    def _record(self, run, line, stage, stage_count):
        line = line.rstrip('\r\n')
        if not line:
            return
        with (run.folder / 'run.log').open('a', encoding='utf-8') as log:
            log.write(line + '\n')
        fraction = PROGRESS_LINE.search(line)
        with self._lock:
            run.logs.append(line)
            if fraction and run.state['status'] == 'running':
                done, total = map(int, fraction.groups())
                if total > 0:
                    value = (stage + min(done / total, 1.)) / stage_count
                    run.state['progress'] = max(run.state['progress'], value)

    def _execute(self, run, command, stage, stage_count):
        command = list(map(str, command))
        self._record(run, subprocess.list2cmdline(command), stage, stage_count)
        env = os.environ | {'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8', 'PYTHONUNBUFFERED': '1'}
        with self._lock:
            self._check_cancelled(run)
            process = subprocess.Popen(
                command, cwd=run.folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding='utf-8', errors='replace', env=env,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            self._process = process
        integration_error = None
        try:
            with process.stdout as output:
                for line in output:
                    self._record(run, line, stage, stage_count)
                    if line.startswith(('RuntimeError: HHT 未收敛', 'RuntimeError: 滑动导向超出可追踪区间')):
                        integration_error = line.removeprefix('RuntimeError: ').strip()
            result = process.wait()
        finally:
            self._terminate(process)
            process.wait()
            with self._lock:
                self._process = None
        with self._lock:
            self._check_cancelled(run)
        if result != 0:
            if integration_error:
                raise IntegrationError(f'{run.state["message"]}{integration_error}')
            raise RuntimeError(f'{run.state["message"]}退出代码 {result}。详情见运行日志。')

    def _solve_command(self, run, span=None):
        params = run.state['params']
        model = run.state['model']
        command = [PYTHON, '-B', '-X', 'utf8', '-u', SCRIPTS / 'solve_chrono.py',
                   run.inputs / 'kinematics.npz', run.folder / f'{span}.npz' if span else run.folder,
                   '--chrono-root', CHRONO_INSTALL, '--model', run.folder / 'model.json']
        if span:
            command.extend(('--span', span))
        else:
            command.append('--coupled')
        for key in SOLVER_OPTIONS:
            command.extend(('--' + key.replace('_', '-'), params[key]))
        if params['gravity']:
            command.append('--gravity')
            # Avoid negative exponential tokens being parsed as switches by argparse.
            command.extend(np.format_float_positional(params[key], trim='-') for key in GRAVITY_COMPONENTS)
        if params['contact'] and model['parts']:
            command.extend(('--contact-geometry', run.inputs))
        fixture = params['fixture_contact'] and model['fixtures']
        if fixture:
            command.extend(('--fixture-geometry', run.inputs))
        for prefix, enabled in (('contact', params['contact'] or not span), ('fixture', fixture)):
            if enabled:
                for suffix in ('kn', 'gn', 'mu', 'kt', 'gt'):
                    command.extend((f'--{prefix}-{suffix}', params[f'{prefix}_{suffix}']))
        if params['output_nodes'] or params['output_sections']:
            command.extend(('--detail-dir', run.folder / 'details' / (span or '')))
        if params['output_nodes']:
            command.extend(('--node-output-every', params['node_output_every']))
        if params['output_sections']:
            command.extend(('--section-output-every', params['section_output_every'],
                            '--section-eta=' + params['section_eta']))
        return command

    def _solve_level(self, run, solves, offset, stage_count, prefix):
        model, params = run.state['model'], run.state['params']
        names = display_names(model)['spans']
        for index, span in enumerate(solves, start=offset):
            title = f'正在计算 {names[span]}。' if span else f'正在联合计算 {len(flexible(model))} 段。'
            self._stage(run, f'solve_{span.lower()}' if span else 'solve_coupled', prefix + title, index / stage_count)
            self._execute(run, self._solve_command(run, span), index, stage_count)
        for span in flexible(model):
            key = span['id']
            details = run.folder / 'details' / key
            for option, filename in (('output_nodes', 'nodes.csv'), ('output_sections', 'elements.csv')):
                if params[option] and not (details / filename).is_file():
                    raise RuntimeError(f'{names[key]} 活动段的 {filename} 未生成。')
        if not params['clearance']:
            return {}
        stage = offset + len(solves)
        self._stage(run, 'pairs', prefix + '正在检查结构、夹具与线段间的净空。', stage / stage_count)
        command = [self.blender, '--background', '--factory-startup', '--disable-autoexec',
                   '--python-exit-code', '1', '--python', SCRIPTS / 'check_clearance.py', '--',
                   '--run-folder', run.folder]
        self._execute(run, command, stage, stage_count)
        return json.loads((run.folder / 'clearance/assembly.json').read_text(encoding='utf-8'))

    @staticmethod
    def _archive_level(run, active, refinements):
        destination = run.folder / 'verification' / f'r{refinements}'
        destination.mkdir(parents=True)
        copyfile(run.folder / 'model.json', destination / 'model.json')
        level = run.state['quality']['levels'][-1]
        manifest = dict(parent_id=run.state['id'], input_digest=run.state.get('input_digest'),
                        params=run.state['params'], status=level['status'], error=level.get('error'))
        outputs = [f'{span}.{ext}' for span in active for ext in ('npz', 'csv')]
        for name in (*outputs, 'clearance', 'details'):
            path = run.folder / name
            if path.exists():
                path.rename(destination / name)
        (destination / 'run.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
        return destination

    def _solve_levels(self, run, active, solves, attempts, stage_count):
        model, params = run.state['model'], run.state['params']
        requested = {key: params[key] for key in ('elements', 'refinements')}
        motion = run.inputs / 'kinematics.npz'
        elements = mesh_elements(motion, model, params)
        if elements != params['elements']:
            validate_source_timeline(motion, dict(params, elements=elements), model)
            self._record(run, f'按线径加密，每段梁单元由 {params["elements"]} 增至 {elements}。', 0, stage_count)
        with np.load(motion, allow_pickle=False) as archive:
            interval_ms = float(np.diff(archive['times_s'][:2])[0]) * 1000
        levels, previous = [], None
        quality = dict(time_status='checking' if params['verify_steps'] else 'unchecked', warning_count=0, levels=levels)
        for index in range(attempts):
            refinements = requested['refinements'] * 2**index
            current = dict(params, refinements=refinements, elements=elements)
            offset = index * (len(solves) + params['clearance'])
            dt = interval_ms / refinements
            level = dict(refinements=refinements, dt_ms=dt, elements=elements, status='running')
            levels.append(level)
            prefix = f'第 {index+1}/{attempts} 档，细分 {refinements}，步长 {dt:.6g} ms。' if attempts > 1 else ''
            with self._lock:
                self._check_cancelled(run)
                run.persist(params=current, requested=requested, quality=deepcopy(quality))
            try:
                assembly = self._solve_level(run, solves, offset, stage_count, prefix)
                metrics = {span: summarize_span(run.folder / f'{span}.npz', params['clearance']) for span in active}
                assessment = assess_result(run.folder, model, current, metrics, assembly)
                level.update(status='complete', warning_count=assessment['warning_count'],
                             extrema=[dict(span=key, structure_mm=row['min_structure_gap_mm'], fixture_mm=row['min_fixture_gap_mm'],
                                           penetration_mm={item['label']: item['penetration']['value']
                                                           for item in assessment['channels'] if item['span'] == key})
                                      for key, row in metrics.items()])
                if previous is not None:
                    self._stage(run, 'compare', prefix + '正在对齐时程并比较相邻步长。',
                                (offset + len(solves) + params['clearance']) / stage_count)
                    checks = compare_steps(previous, run.folder, model, clearance=params['clearance'],
                                           tolerance_pct=params['tolerance_pct'], tolerance_mm=params['tolerance_mm'])
                    level.update(checks=checks, comparison=step_status(checks))
                    self._record(run, f'细分 {refinements//2} → {refinements}，{len(checks)} 项中 '
                                 f'{sum(row["passed"] is False for row in checks)} 项超差，'
                                 f'{sum(row["passed"] is None for row in checks)} 项无法比较。', offset, stage_count)
                if index + 1 == attempts or level.get('comparison') == 'pass':
                    if params['verify_steps']:
                        quality['time_status'] = level.get('comparison', 'insufficient')
                    quality.update(assessment)
                    (run.folder / 'quality.json').write_text(json.dumps(dict(quality, requested=requested, params=current),
                                ensure_ascii=False, allow_nan=False, indent=2), encoding='utf-8')
                    with self._lock:
                        self._check_cancelled(run)
                        run.persist(quality=quality, pairs=assembly.get('pairs', []), fixed=assembly.get('fixed', {}))
                    return metrics
            except IntegrationError as error:
                level.update(status='failed', error=str(error))
                if index + 1 == attempts:
                    with self._lock:
                        run.persist(quality=dict(quality, time_status='failed' if params['verify_steps'] else 'unchecked'))
                    raise
                self._record(run, f'{error} 将以一半步长从初态重算全部活动段。', offset, stage_count)
            with self._lock:
                self._check_cancelled(run)
                run.persist(quality=deepcopy(quality))
            archived = self._archive_level(run, active, refinements)
            previous = archived if level['status'] == 'complete' else None

    def _run_job(self, run):
        model = run.state['model']
        active = index_by_id(flexible(model))
        span_names = display_names(model)['spans']
        params = run.state['params']
        solves = [None] if params.get('mode') == 'coupled' else list(active)
        attempts = 1 + (params['max_doublings'] if params['verify_steps'] else 0)
        mesh_stage = attempts * (len(solves) + params['clearance'])
        stage_count = mesh_stage + 1 + len(active) * params['output_mesh']
        status, text, metrics = 'failed', '算例执行中断。', None
        try:
            self._stage(run, 'snapshot', '正在保存模型、运动与网格输入。', 0.)
            source = self._source(params)
            run.inputs.mkdir()
            for name in MODEL_FILES:
                with self._lock:
                    self._check_cancelled(run)
                copyfile(source / name, run.inputs / name)
            if run.state.get('input_digest') and input_digest(run.inputs) != run.state['input_digest']:
                raise ValueError('排队后运动或网格输入发生变更，请核对输入后重新提交。')
            if configured_model(load_model(run.inputs), params) != model:
                raise ValueError('入队后的模型与当前配置不一致。')
            reference_rows = validate_source_timeline(run.inputs / INPUT_FILES[0], params, model)
            validate_display_geometry(run.inputs, reference_rows, model)
            (run.folder / 'model.json').write_text(json.dumps(model, ensure_ascii=False, allow_nan=False, indent=2), encoding='utf-8')
            metrics = self._solve_levels(run, active, solves, attempts, stage_count)
            if params['output_mesh']:
                for index, span in enumerate(active, start=mesh_stage):
                    self._stage(run, f'mesh_{span.lower()}', f'正在导出 {span_names[span]} 活动段的回放网格。', index / stage_count)
                    destination = run.folder / 'mesh' / span
                    command = [PYTHON, '-B', '-X', 'utf8', '-u', SCRIPTS / 'chrono_exports.py',
                               run.folder / f'{span}.npz', destination,
                               '--mesh-frame-every', params['mesh_frame_every']]
                    self._execute(run, command, index, stage_count)
                    if not (destination / 'mesh.pvd').is_file():
                        raise RuntimeError(f'{span_names[span]} 活动段的 mesh.pvd 未生成。')

            self._stage(run, 'summary', '正在核对结果并汇总指标。', (stage_count - 1) / stage_count)
            Playback(run.folder, color='mz')
            status, text = 'complete', '计算完成，可以打开 Chrono 回放。'
            quality = run.state['quality']
            if quality['warning_count'] or quality['time_status'] in ('sensitive', 'insufficient'):
                text = '计算完成，结果需复核。请查看求解校验和风险提示。'
        except Cancelled:
            status, text, metrics = 'cancelled', '算例已停止。', None
        except Exception as error:
            metrics = None
            text = str(error) or type(error).__name__
            line = f'{type(error).__name__}: {text}'
            try:
                self._record(run, line, 0, stage_count)
            except OSError:
                with self._lock:
                    run.logs.append(line)
        finally:
            with self._lock:
                if run.state['status'] == 'cancelling':
                    status, text, metrics = 'cancelled', '算例已停止。', None
                try:
                    self._finish(run, status, text, metrics)
                except (OSError, ValueError) as error:
                    message = f'无法保存算例状态。{error}'
                    run.state.update(status='failed', stage='failed', message=message, metrics=None, replay_modes=[])
                    run.logs.append(message)
                finally:
                    self._active_id = self._worker = None
                    self._start_next()

    def _job_folder(self, job_id):
        folder = self._jobs[job_id].folder
        if folder.resolve() != folder or not folder.is_dir():
            raise ValueError('算例结果文件夹不可用。')
        return folder

    def result_folder(self, job_id: str) -> Path:
        with self._lock:
            if self._jobs[job_id].state['status'] != 'complete':
                raise ValueError('请在算例完成后查看结果。')
            return self._job_folder(job_id)

    def open_folder(self, job_id: str) -> dict:
        with self._lock:
            folder = self._job_folder(job_id)
            os.startfile(str(folder))
        return {'id': job_id, 'folder': str(folder)}

    def replay(self, job_id: str, color: str, limit=None, *, cycle=None, frame=None, view=None) -> dict:
        if limit is not None and (color not in ('fx', 'mz') or type(limit) not in (float, int)
                                  or not MIN_SCALAR <= limit <= MAX_SCALAR):
            raise ValueError('轴力或弯矩的色标上限应为大于 0 的有限数值。')
        if (cycle is not None and (type(cycle) is not int or not 1 <= cycle <= MAX_ITERATION)
                or frame is not None and (type(frame) is not int or abs(frame) > MAX_ITERATION)):
            raise ValueError('回放轮次需要正整数，源帧号需要整数。')
        with self._lock:
            folder = self._job_folder(job_id)
            run = self._jobs[job_id]
            if (run.state['status'] != 'complete' or color not in REPLAY_MODES
                    or color not in run.state['replay_modes']):
                raise ValueError('算例完成后可选择轴力、弯矩或分段回放。')
            model = run.state['model']
            if view not in (None, 'overview', *index_by_id(spans(model))):
                raise ValueError('请选择有效的回放线段。')
            files = [folder / f'{item["id"]}.npz' for item in flexible(model)]
            if not all(path.is_file() for path in (*files, *(folder / 'inputs' / name for name in MODEL_FILES))):
                raise ValueError('回放所需的算例输入或结果文件不完整。')
            command = [PYTHON, '-B', '-X', 'utf8', '-u', SCRIPTS / 'view_chrono_vsg.py',
                       '--run-folder', folder, '--chrono-root', CHRONO_INSTALL, '--color', color]
            if limit is not None:
                command.extend((f'--{color}-limit', limit))
            if cycle is not None or frame is not None:
                cycle = cycle or 1
                for path in files:
                    with np.load(path, allow_pickle=False) as archive:
                        available = archive['cycle'] == cycle
                        if frame is not None:
                            available &= archive['frames'] == frame
                        if not available.any():
                            raise ValueError('所选轮次或源帧在该算例中没有保存的回放姿态。')
                command.extend(('--cycle', cycle))
                if frame is not None:
                    command.extend(('--frame', frame))
            if view is not None:
                command.extend(('--view', view))
            log_path = folder / f'replay-{color}-{uuid4().hex[:8]}.log'
            env = os.environ | {'PYTHONIOENCODING': 'utf-8'}
            with log_path.open('x', encoding='utf-8') as output:
                try:
                    process = subprocess.Popen(list(map(str, command)), cwd=folder, stdin=subprocess.DEVNULL,
                                               stdout=output, stderr=subprocess.STDOUT, env=env,
                                               creationflags=getattr(subprocess, 'DETACHED_PROCESS', 0))
                except OSError as error:
                    output.write(f'{error}\n')
                    raise
        try:
            exit_code = process.wait(timeout=2.)
        except subprocess.TimeoutExpired:
            Thread(target=process.wait, daemon=True).start()
        else:
            if exit_code:
                with self._lock:
                    self._job_folder(job_id)
                    with log_path.open(encoding='utf-8', errors='replace') as output:
                        tail = deque((line.strip() for line in output if line.strip()), maxlen=2)
                details = ' '.join(tail)
                raise ValueError(f'Chrono 回放启动失败（退出代码 {exit_code}）。{details} 日志见 {log_path.name}。')
        return {'id': job_id, 'color': color, 'pid': process.pid, 'log': str(log_path)}
