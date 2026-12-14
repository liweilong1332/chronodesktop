"""Saved cable results, using the solver's source samples and integer replay poses."""

import csv
from functools import lru_cache
import json
from math import isfinite
from pathlib import Path

from view_chrono_vsg import np
from chrono_topology import display_names, flexible, index_by_id, result_model


METRICS = {
    'radius': 'reconstructed_bend_radius_mm',
    'max_fx': 'max_axial_force_N',
    'min_fx': 'min_axial_force_N',
    'start_force': 'end_a_force_N',
    'end_force': 'end_b_force_N',
}
COMPONENTS = ('arc_fx', 'arc_fy', 'arc_fz', 'arc_mx', 'arc_my', 'arc_mz')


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


def _nearest(replay, samples):
    """Stay in the same cycle even across a loop boundary."""
    cycles, frames, _ = replay
    sample_cycles, sample_frames, _ = samples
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


def clearance_samples(path, poses):
    if not path.is_file():
        return None
    records = []
    with path.open(encoding='utf-8-sig', newline='') as source:
        rows = csv.DictReader(source)
        required = ('cycle', 'frame', 'time_s', 'structure_closest_point_mm', 'structure_closest_arc_mm',
                    'structure_gap_mm', 'structure_closest_part', 'structure_interference_parts',
                    'structure_centerline_crossing', 'structure_interference')
        missing = set(required).difference(rows.fieldnames or ())
        if missing:
            raise ValueError(f'净空报告缺少字段 {", ".join(sorted(missing))}。')
        for index, (pose, row) in enumerate(zip(poses, rows, strict=True)):
            if any(row[key] is None for key in required):
                raise ValueError(f'净空报告第 {rows.line_num} 行数据不完整。')
            if (pose['cycle'] != int(row['cycle']) or pose['frame'] != _finite(row['frame'])
                    or abs(pose['time_s'] - _finite(row['time_s'])) > 1e-7):
                raise ValueError('净空报告与求解时间轴不匹配。')
            if not row['structure_gap_mm'] and row.get('structure_available') == 'False':
                if records:
                    raise ValueError('结构清单在计算中发生变化。')
                continue
            if index != len(records):
                raise ValueError('部分结构净空数据缺失。')
            point = json.loads(row['structure_closest_point_mm']) if row['structure_closest_point_mm'] else None
            if point is not None and (not isinstance(point, list) or len(point) != 3):
                raise ValueError('最近结构点的三维位置无效。')
            arc = row['structure_closest_arc_mm']
            records.append(dict(pose, index=index, value=_finite(row['structure_gap_mm']),
                                part=row['structure_closest_part'], parts=row['structure_interference_parts'],
                                arc_mm=_finite(arc) if arc else None,
                                point_mm=list(map(_finite, point)) if point else None,
                                crossing=_flag(row['structure_centerline_crossing']),
                                interference=_flag(row['structure_interference'])))
    return records or None


def _intervals(records):
    intervals = []
    for entry in records:
        if not entry['interference']:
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
    labels = {'cable_contact_peak_N': ('线间接触力峰值', 'N'),
              'cable_contact_penetration_mm': ('线间最大穿透', 'mm')}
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


def _span_summary(archive, replay, poses, clearance_path, diagnostic_labels):
    columns, (cycles, frames, times), nearest = _samples(archive, replay)
    length = float(_field(archive, 'rest_length_mm').item())
    if not isfinite(length) or length <= 0:
        raise ValueError('无效的活动段长度。')
    metrics = dict(length_mm=length, min_structure_gap_mm=None, interference_frames=None)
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
    warning = ''
    try:
        clearance = clearance_samples(clearance_path, poses)
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
        clearance = None
        warning = f'无法定位结构净空，{error}'
    if clearance:
        lowest = min(clearance, key=lambda entry: entry['value'])
        metrics['min_structure_gap_mm'] = lowest['value']
        extrema['min_structure_gap_mm'] = lowest
        metrics['interference_frames'] = sum(entry['interference'] for entry in clearance)
        extrema['interference_frames'] = next((entry for entry in clearance if entry['interference']), None)
    saved = frames == np.rint(frames)
    frame_metrics = {key: columns[METRICS[key]][saved].tolist() for key in ('radius', 'min_fx', 'max_fx')}
    diagnostics = []
    for key, (label, unit) in diagnostic_labels.items():
        if key in columns:
            series = columns[key]
            row = int(series.argmax())
            diagnostics.append(dict(key=key, label=label, unit=unit, value=float(series[row]), minimum=float(series.min()),
                                    index=int(nearest[row]), frame=float(frames[row]), cycle=int(cycles[row]), time_s=float(times[row])))
    return dict(metrics=metrics, extrema=extrema, frame_metrics=frame_metrics, clearance=clearance,
                intervals=_intervals(clearance or []), warning=warning, diagnostics=diagnostics)


def analysis(folder):
    """Return the replay timeline with subframe extremes and whole-pose contact intervals."""
    folder = Path(folder)
    result = {}
    model = result_model(folder)
    diagnostic_labels = _diagnostic_labels(model)
    for span in index_by_id(flexible(model)):
        with np.load(folder / f'{span}.npz', allow_pickle=False) as archive:
            if _field(archive, 'span').item() != span:
                raise ValueError(f'{span} 的保存结果与活动段不匹配。')
            replay = _timeline(archive)
            poses = _poses(replay)
            if result.setdefault('frames', poses) != poses:
                raise ValueError('活动段的回放时间轴不同。')
            result[span] = _span_summary(archive, replay, poses, folder / 'clearance' / f'{span}.csv', diagnostic_labels)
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


def curve(folder, span, metric, index='0'):
    """Return one series. Moments are displayed in mN·m, forces in N and lengths in mm."""
    model = result_model(folder)
    fields = METRICS | {key: key for key in _diagnostic_labels(model)}
    if span not in index_by_id(flexible(model)) or metric not in (*fields, 'gap', 'mz', *COMPONENTS):
        raise ValueError('请选择有效的活动段和曲线。')
    path = Path(folder) / f'{span}.npz'
    with np.load(path, allow_pickle=False) as archive:
        if _field(archive, 'span').item() != span:
            raise ValueError('求解结果与所选活动段不匹配。')
        replay = _timeline(archive)
        if metric in fields:
            columns, (cycles, frames, times), nearest = _samples(archive, replay)
            if fields[metric] not in columns:
                raise ValueError('此算例未保存所选指标。')
            values = columns[fields[metric]]
            return dict(x=times.tolist(), y=values.tolist(), frame=frames.tolist(),
                        cycle=cycles.tolist(), index=nearest.tolist())
    if metric == 'gap':
        rows = clearance_samples(path.parent / 'clearance' / f'{span}.csv', _poses(replay))
        if not rows:
            raise ValueError('此算例未保存结构净空，需启用净空检查后求解。')
        return dict(x=replay[2].tolist(), y=[row['value'] for row in rows])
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
