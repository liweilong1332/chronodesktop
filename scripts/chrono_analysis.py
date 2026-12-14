"""Saved cable results, using the solver's source samples and integer replay poses."""

import csv
from functools import lru_cache
import json
from math import isfinite
from pathlib import Path

from view_chrono_vsg import np
from chrono_topology import display_names, flexible, index_by_id, result_model, safety_gap_mm


METRICS = {
    'radius': 'reconstructed_bend_radius_mm',
    'max_fx': 'max_axial_force_N',
    'min_fx': 'min_axial_force_N',
    'start_force': 'end_a_force_N',
    'end_force': 'end_b_force_N',
}
COMPONENTS = ('arc_fx', 'arc_fy', 'arc_fz', 'arc_mx', 'arc_my', 'arc_mz')
SURFACES = {'structure': '结构', 'fixture': '夹具'}
CONTACT_LABELS = {
    'rigid_contact_penetration_mm': ('结构最大穿透', 'mm'),
    'rigid_contact_peak_N': ('结构单对接触力峰值', 'N'),
    'cable_contact_peak_N': ('线间接触力峰值', 'N'),
    'cable_contact_penetration_mm': ('线间最大穿透', 'mm'),
    'fixture_contact_pairs': ('夹具接触对数', '对'),
    'fixture_contact_penetration_mm': ('夹具最大穿透', 'mm'),
    'fixture_contact_peak_N': ('夹具单对接触力峰值', 'N'),
    'fixture_contact_sum_of_pair_force_N': ('夹具接触力幅值之和', 'N'),
    'fixture_friction_peak_N': ('夹具单对摩擦力峰值', 'N'),
}
STEP_CURVES = {'step_' + key: key for key in CONTACT_LABELS if key.endswith(('_penetration_mm', '_peak_N'))}


def _field(source, name):
    try:
        return source[name]
    except KeyError as error:
        raise ValueError(f'求解结果缺少字段 {name}。') from error


def _timeline(archive, prefix=''):
    cycle, frame, time = (_field(archive, prefix + key) for key in ('cycle', 'frames', 'times_s'))
    if (not frame.size or frame.ndim != 1 or frame.shape != time.shape or frame.shape != cycle.shape
            or not all(column.dtype.kind in 'iuf' and np.isfinite(column).all() for column in (cycle, frame, time))
            or not np.all(time[1:] > time[:-1]) or not np.all(cycle == np.rint(cycle))
            or not np.all(cycle[1:] >= cycle[:-1])
            or np.any((cycle[1:] == cycle[:-1]) & (frame[1:] <= frame[:-1]))
            or (not prefix and not np.all(frame == np.rint(frame)))):
        raise ValueError('保存的帧号、轮次和时间序列不一致。')
    return cycle, frame, time


def _poses(timeline):
    return [dict(cycle=int(cycle), frame=int(frame), time_s=float(time))
            for cycle, frame, time in zip(*timeline)]


def _nearest(replay, samples, *, source_samples=True):
    """Stay in the same cycle even across a loop boundary."""
    cycles, frames, _ = replay
    sample_cycles, sample_frames, _ = samples
    if source_samples:
        saved = sample_frames == np.rint(sample_frames)
        if any(not np.array_equal(sample[saved], pose) for sample, pose in zip(samples, replay)):
            raise ValueError('求解指标中的整数帧与回放的轮次、帧号或时间不一致。')
    right = np.searchsorted(replay[2], samples[2]).clip(0, len(frames) - 1)
    left = np.maximum(right - 1, 0)
    earlier = (cycles[left] == sample_cycles) & ((cycles[right] != sample_cycles)
               | (abs(sample_frames - frames[left]) <= abs(sample_frames - frames[right])))
    indices = np.where(earlier, left, right)
    if not np.array_equal(cycles[indices], sample_cycles):
        raise ValueError('某一轮没有可用的回放帧。')
    return indices


def _samples(archive, replay):
    samples = _timeline(archive, 'metric_')
    values = _field(archive, 'metrics')
    names = _field(archive, 'metric_names')
    if (names.ndim != 1 or names.dtype.kind != 'U' or len(np.unique(names)) != len(names)
            or values.shape != (len(samples[0]), len(names)) or values.dtype.kind not in 'iuf'
            or not np.isfinite(values).all()):
        raise ValueError('求解指标不完整。')
    return {name: values[:, index] for index, name in enumerate(names)}, samples, _nearest(replay, samples)


def _finite(value):
    number = float(value)
    if not isfinite(number):
        raise ValueError('净空报告含无效数值。')
    return number


def _flag(value):
    if value not in ('True', 'False'):
        raise ValueError('净空报告含无效判断值。')
    return value == 'True'


def _point_mm(coords, label):
    point = json.loads(coords) if coords else None
    if point is None:
        return None
    if not isinstance(point, list) or len(point) != 3:
        raise ValueError(f'最近{label}点的三维位置无效。')
    return list(map(_finite, point))


def clearance_samples(path, poses, kind='structure', safety_gap_mm=0.):
    """Preserve pose indices when a fixture's mounting exclusion covers the entire span."""
    if not path.is_file():
        return None
    label = SURFACES[kind]
    prefix = kind + '_'
    records = []
    with path.open(encoding='utf-8-sig', newline='') as source:
        rows = csv.DictReader(source)
        columns = set(rows.fieldnames or ())
        if kind == 'fixture' and not any(name.startswith(prefix) for name in columns):
            return None
        required = {'cycle', 'frame', 'time_s', prefix + 'gap_mm', prefix + 'interference_parts',
                    prefix + 'centerline_crossing', prefix + 'interference'}
        position = {prefix + 'closest_' + field for field in ('point_mm', 'arc_mm', 'part')}
        if kind == 'structure' or columns.intersection(position):
            required.update(position)
        missing = required.difference(columns)
        if missing:
            raise ValueError(f'净空报告缺少字段 {", ".join(sorted(missing))}。')
        for index, (pose, row) in enumerate(zip(poses, rows, strict=True)):
            if any(row[key] is None for key in required):
                raise ValueError(f'净空报告第 {rows.line_num} 行数据不完整。')
            if (pose['cycle'] != int(row['cycle']) or pose['frame'] != _finite(row['frame'])
                    or abs(pose['time_s'] - _finite(row['time_s'])) > 1e-7):
                raise ValueError('净空报告与求解时间轴不匹配。')
            gap = row[prefix + 'gap_mm']
            available = _flag(row[prefix + 'available']) if prefix + 'available' in columns else bool(gap)
            if not available:
                if gap or (kind == 'structure' and prefix + 'available' not in columns):
                    raise ValueError(f'{label}净空数据不完整。')
                records.append(None)
                continue
            value = _finite(gap)
            crossing = _flag(row[prefix + 'centerline_crossing'])
            interference = _flag(row[prefix + 'interference']) or crossing or value < 0
            arc = row.get(prefix + 'closest_arc_mm')
            records.append(dict(pose, index=index, value=value,
                                part=row.get(prefix + 'closest_part', ''), parts=row[prefix + 'interference_parts'],
                                arc_mm=_finite(arc) if arc else None,
                                point_mm=_point_mm(row.get(prefix + 'closest_point_mm'), label),
                                surface_point_mm=_point_mm(row.get(prefix + 'closest_surface_point_mm'), label + '表面'),
                                crossing=crossing, interference=interference,
                                warning=not interference and 0 <= value < safety_gap_mm))
    if kind == 'structure' and any(records) and not all(records):
        raise ValueError('部分结构净空数据缺失。')
    return records if any(records) else None


def _intervals(records, flag='interference'):
    intervals = []
    for entry in records:
        if not entry[flag]:
            continue
        previous = intervals[-1] if intervals else None
        if previous and previous['cycle'] == entry['cycle'] and previous['end'] + 1 == entry['frame']:
            if entry['value'] < previous['value']:
                previous.update(entry)
            previous.update(end=entry['frame'], end_index=entry['index'])
        else:
            intervals.append(dict(entry, start=entry['frame'], end=entry['frame'],
                                  start_index=entry['index'], end_index=entry['index']))
    return intervals


def _diagnostic_labels(model):
    labels = {key: (name + '（采样·步末）', unit) for key, (name, unit) in CONTACT_LABELS.items()}
    names = display_names(model)['anchors']
    for point in model['anchors']:
        if point['constraint'] != 'sliding':
            continue
        prefix = f'guide_{point["id"]}_'
        name = names[point['id']]
        labels[prefix + 'error_mm'] = (name + ' · 导向误差', 'mm')
        labels[prefix + 'force_N'] = (name + ' · 导向反力', 'N')
        labels[prefix + 'rest_position_mm'] = (name + ' · 材料坐标', 'mm')
    return labels


def _surface_summary(path, poses, kind, threshold, metrics, extrema):
    prefix = '' if kind == 'structure' else 'fixture_'
    label = SURFACES[kind]
    message = ''
    try:
        samples = clearance_samples(path, poses, kind, threshold)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, csv.Error) as error:
        samples = None
        message = f'无法定位{label}净空，{error}'
    valid = [row for row in samples or () if row]
    if valid and len(valid) != len(poses):
        message = f'{len(poses) - len(valid)} 帧无有效{label}净空，仅统计其余姿态。'
    lowest = min(valid, key=lambda entry: entry['value'], default=None)
    gap_key = f'min_{kind}_gap_mm'
    metrics[gap_key] = lowest['value'] if lowest else None
    extrema[gap_key] = lowest
    for flag, key in (('interference', prefix + 'interference_frames'), ('warning', kind + '_warning_frames')):
        metrics[key] = sum(entry[flag] for entry in valid) if valid else None
        extrema[key] = next((entry for entry in valid if entry[flag]), None)
    return {prefix + 'clearance': samples, prefix + 'intervals': _intervals(valid),
            prefix + 'warning_intervals': _intervals(valid, 'warning'), prefix + 'warning': message}


def _span_summary(archive, replay, poses, clearance_path, diagnostic_labels, threshold):
    columns, (cycles, frames, times), nearest = _samples(archive, replay)
    length = float(_field(archive, 'rest_length_mm').item())
    if not isfinite(length) or length <= 0:
        raise ValueError('无效的活动段长度。')
    metrics = dict(length_mm=length)
    extrema = dict.fromkeys(metrics)
    for key, series, reduction in (('min_radius_mm', 'radius', np.argmin), ('max_tension_n', 'max_fx', np.argmax),
                                   ('min_axial_force_n', 'min_fx', np.argmin)):
        values = _field(columns, METRICS[series])
        row = reduction(values)
        value = float(values[row])
        if key == 'max_tension_n' and value < 0:
            metrics[key], extrema[key] = 0., None
            continue
        metrics[key] = value
        extrema[key] = dict(index=int(nearest[row]), cycle=int(cycles[row]), frame=float(frames[row]),
                            time_s=float(times[row]), value=value)
    surfaces = {}
    for kind in SURFACES:
        surfaces.update(_surface_summary(clearance_path, poses, kind, threshold, metrics, extrema))
    saved = frames == np.rint(frames)
    frame_metrics = {key: columns[METRICS[key]][saved].tolist() for key in ('radius', 'min_fx', 'max_fx')}
    diagnostics = []
    for key, (label, unit) in diagnostic_labels.items():
        if key in columns:
            series = columns[key]
            row = int(series.argmax())
            diagnostics.append(dict(key=key, label=label, unit=unit, value=float(series[row]), minimum=float(series.min()),
                                    index=int(nearest[row]), frame=float(frames[row]), cycle=int(cycles[row]), time_s=float(times[row])))
    step_curves = []
    if {'step_contact_names', 'step_contact_metrics'} <= set(archive.files):
        for key, field in STEP_CURVES.items():
            if field in columns:
                label, unit = CONTACT_LABELS[field]
                step_curves.append(dict(key=key, label=label + '（逐步·步初）', unit=unit))
    return dict(metrics=metrics, extrema=extrema, frame_metrics=frame_metrics, diagnostics=diagnostics,
                step_curves=step_curves, **surfaces)


def analysis(folder):
    """Return the replay timeline with subframe extremes and whole-pose contact intervals."""
    folder = Path(folder)
    result = {}
    model = result_model(folder)
    threshold = safety_gap_mm(folder)
    diagnostic_labels = _diagnostic_labels(model)
    for span in index_by_id(flexible(model)):
        with np.load(folder / f'{span}.npz', allow_pickle=False) as archive:
            if _field(archive, 'span').item() != span:
                raise ValueError(f'{span} 的保存结果与活动段不匹配。')
            replay = _timeline(archive)
            poses = _poses(replay)
            if result.setdefault('frames', poses) != poses:
                raise ValueError('活动段的回放时间轴不同。')
            result[span] = _span_summary(archive, replay, poses, folder / 'clearance' / f'{span}.csv', diagnostic_labels, threshold)
    return result


@lru_cache(maxsize=4)
def _sections(path, modified_ns, size):
    """Reuse decompressed sections while advancing a profile through saved poses."""
    with np.load(path, allow_pickle=False) as archive:
        if 'section_wrenches' not in archive or 'element_reference_arclength_m' not in archive:
            raise ValueError('此算例未保存截面内力。')
        edges = archive['element_reference_arclength_m'] * 1000
        wrenches = archive['section_wrenches']
        if (edges.ndim != 1 or len(edges) < 2 or not np.isfinite(edges).all() or not np.all(np.diff(edges) > 0)
                or wrenches.shape != (len(_field(archive, 'frames')), len(edges) - 1, 3, 6)
                or not np.isfinite(wrenches).all()):
            raise ValueError('截面内力与单元或帧数不一致。')
        positions = np.column_stack((edges[:-1], (edges[:-1] + edges[1:]) / 2, edges[1:])).ravel()
        return positions, wrenches


def _step_curve(archive, replay, field):
    """Keep row zero for the initial state and row one for the first step at the same time."""
    if not {'step_contact_names', 'step_contact_metrics'} <= set(archive.files):
        raise ValueError('此算例未保存逐积分步接触记录。')
    columns, (cycles, frames, times), _ = _samples(archive, replay)
    names = archive['step_contact_names']
    if names.ndim != 1 or names.dtype.kind != 'U' or len(np.unique(names)) != len(names):
        raise ValueError('逐积分步接触指标名称无效。')
    if field not in names or field not in columns:
        raise ValueError('此算例未保存所选逐步接触指标。')
    meta = json.loads(_field(archive, 'meta_json').item())
    if not isinstance(meta, dict):
        raise ValueError('逐积分步接触元数据无效。')
    dt, subdivisions, reference = (meta.get(key) for key in ('dt_s', 'refinements', 'cycle_reference_frame'))
    if (type(dt) not in (int, float) or not isfinite(dt) or dt <= 0
            or type(subdivisions) is not int or subdivisions < 1 or type(reference) is not int
            or len(times) < 2 or times[0] != 0 or not np.allclose(np.diff(times), dt * subdivisions, atol=0, rtol=1e-8)):
        raise ValueError('逐积分步接触时间轴与运动采样不符。')
    steps = archive['step_contact_metrics']
    if steps.shape != ((len(times) - 1) * subdivisions + 1, len(names)) or steps.dtype.kind not in 'iuf':
        raise ValueError('逐积分步接触记录不完整。')
    values = steps[:, names.tolist().index(field)]
    if (not np.isfinite(values).all() or np.any(values < 0)
            or not np.array_equal(values[::subdivisions], columns[field])):
        raise ValueError('逐积分步接触读数无效或与源采样不符。')
    detected = np.maximum(0, np.arange(len(values)) - 1)
    left, offset = np.divmod(detected, subdivisions)
    right = left + 1
    wrapped = (offset > 0) & (cycles[left] != cycles[right])
    step_cycles = np.where(wrapped, cycles[right], cycles[left])
    first = np.where(wrapped, reference, frames[left])
    step_frames = first + (offset / subdivisions) * (frames[right] - first)
    step_times = detected * dt
    nearest = _nearest(replay, (step_cycles, step_frames, step_times), source_samples=False)
    return dict(x=step_times.tolist(), y=values.tolist(), frame=step_frames.tolist(), cycle=step_cycles.tolist(),
                index=nearest.tolist(), timing='step_start')


def curve(folder, span, metric, index='0'):
    """Return one series. Moments are displayed in mN·m, forces in N and lengths in mm."""
    model = result_model(folder)
    fields = METRICS | {key: key for key in _diagnostic_labels(model)}
    if span not in index_by_id(flexible(model)) or metric not in (*fields, *STEP_CURVES, 'gap', 'fixture_gap', 'mz', *COMPONENTS):
        raise ValueError('请选择有效的活动段和曲线。')
    path = Path(folder) / f'{span}.npz'
    with np.load(path, allow_pickle=False) as archive:
        if _field(archive, 'span').item() != span:
            raise ValueError('求解结果与所选活动段不匹配。')
        replay = _timeline(archive)
        if metric in STEP_CURVES:
            return _step_curve(archive, replay, STEP_CURVES[metric])
        if metric in fields:
            columns, (cycles, frames, times), nearest = _samples(archive, replay)
            if fields[metric] not in columns:
                raise ValueError('此算例未保存所选指标。')
            values = columns[fields[metric]]
            return dict(x=times.tolist(), y=values.tolist(), frame=frames.tolist(),
                        cycle=cycles.tolist(), index=nearest.tolist())
    if metric in ('gap', 'fixture_gap'):
        kind = 'structure' if metric == 'gap' else 'fixture'
        rows = clearance_samples(path.parent / 'clearance' / f'{span}.csv', _poses(replay), kind)
        if not rows:
            raise ValueError(f'此算例无有效{SURFACES[kind]}净空，请核对检查选项和可测范围。')
        valid = [row for row in rows if row]
        series = dict(x=[row['time_s'] for row in valid], y=[row['value'] for row in valid])
        if kind == 'fixture':
            series['index'] = [row['index'] for row in valid]
        return series
    info = path.stat()
    positions, wrenches = _sections(path, info.st_mtime_ns, info.st_size)
    if metric == 'mz':
        maximum = np.max(np.abs(wrenches[..., 5]), axis=(1, 2))
        return dict(x=replay[2].tolist(), y=(maximum * 1000).tolist())
    if not str(index).isascii() or not str(index).isdigit() or int(index) >= len(replay[0]):
        raise ValueError('所选帧不在回放范围内。')
    component = COMPONENTS.index(metric)
    values = wrenches[int(index), :, :, component].ravel()
    return dict(x=positions.tolist(), y=(values * (1000 if component >= 3 else 1)).tolist())
