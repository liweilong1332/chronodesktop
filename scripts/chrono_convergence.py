"""Compare two successful Chrono runs at the same poses with dt and dt/2."""

import json
import math
from pathlib import Path

from chrono_analysis import _field, _poses, _samples, _timeline, clearance_samples, np
from chrono_topology import display_names, flexible, index_by_id, load_model


CONTACTS = (('structure_contact', 'rigid', '结构'), ('cable_contact', 'cable', '线间'),
            ('fixture_contact', 'fixture', '夹具'))
FORCES = (('max_axial_force_N', '最大轴力', None), ('min_axial_force_N', '最小轴力', None),
          ('end_a_force_N', '起点反力', 'from'), ('end_b_force_N', '终点反力', 'to'))


def _pose(timeline, tick, subdivisions=1, reference=None):
    cycles, frames, _ = timeline
    index, offset = divmod(int(tick), subdivisions)
    cycle, frame = int(cycles[index]), float(frames[index])
    if offset:
        if cycle != cycles[index + 1]:
            cycle, frame = int(cycles[index + 1]), reference
        frame += (float(frames[index + 1]) - frame) * offset / subdivisions
    return cycle, frame


class SpanResult:
    def __init__(self, folder, key):
        with np.load(folder / f'{key}.npz', allow_pickle=False) as archive:
            self.meta = json.loads(_field(archive, 'meta_json').item())
            if not isinstance(self.meta, dict) or _field(archive, 'span').item() != key or self.meta.get('span') != key:
                raise ValueError(f'{key} 的结果与活动段不匹配。')
            self.replay = _timeline(archive)
            self.values, self.samples, _ = _samples(archive, self.replay)
            self.grid = _field(archive, 'element_reference_arclength_m')
            self.nodes = _field(archive, 'nodes')
            if (self.grid.ndim != 1 or self.grid.size < 2 or self.grid.dtype.kind not in 'iuf'
                    or self.grid[0] != 0 or not np.isfinite(self.grid).all() or np.any(self.grid[1:] <= self.grid[:-1])
                    or self.meta.get('elements') != self.grid.size - 1
                    or self.nodes.shape != (len(self.replay[0]), self.grid.size, 3)
                    or self.nodes.dtype.kind not in 'iuf' or not np.isfinite(self.nodes).all()):
                raise ValueError(f'{key} 的梁网格或节点坐标无效。')
            self.dt = self.meta.get('dt_s')
            times = self.samples[2]
            if (type(self.dt) not in (int, float) or not math.isfinite(self.dt) or self.dt <= 0
                    or times[0] != 0 or len(times) < 2):
                raise ValueError(f'{key} 缺少有效步长或初始姿态之后的源采样。')
            ratio = float(times[1]) / self.dt
            if not math.isfinite(ratio):
                raise ValueError(f'{key} 的积分细分无效。')
            self.subdivisions = round(ratio)
            if self.subdivisions < 1 or not np.allclose(np.diff(times), self.dt * self.subdivisions, atol=0, rtol=1e-8):
                raise ValueError(f'{key} 的积分步长与源采样间隔不匹配。')
            self.contacts = self._step_contacts(archive, key)

    def _step_contacts(self, archive, key):
        expected = []
        for flag, prefix, label in CONTACTS:
            enabled = self.meta.get(flag)
            if type(enabled) is not bool:
                raise ValueError(f'{key} 缺少{label}接触开关。')
            if enabled:
                expected.extend(f'{prefix}_contact_{suffix}' for suffix in
                                ('pairs', 'penetration_mm', 'peak_N', 'sum_of_pair_force_N'))
                if prefix == 'fixture':
                    expected.append('fixture_friction_peak_N')
        names = _field(archive, 'step_contact_names')
        data = _field(archive, 'step_contact_metrics')
        rows = (len(self.samples[0]) - 1) * self.subdivisions + 1
        recorded = {name for name in self.values if name.startswith(('rigid_contact_', 'cable_contact_',
                                                                    'fixture_contact_', 'fixture_friction_'))}
        if (names.tolist() != expected or recorded != set(expected) or data.shape != (rows, len(expected))
                or data.dtype.kind not in 'iuf' or not np.isfinite(data).all() or np.any(data < 0)):
            raise ValueError(f'{key} 的逐步接触数据不完整。')
        columns = dict(zip(expected, data.T))
        if any(not np.array_equal(values[::self.subdivisions], _field(self.values, name))
               for name, values in columns.items()):
            raise ValueError(f'{key} 的逐步接触数据与源采样不一致。')
        return columns

    def contact_peak(self, name):
        column = self.contacts[name]
        step = int(column.argmax())
        detected = max(0, step - 1)
        cycle, frame = _pose(self.samples, detected, self.subdivisions, self.meta['cycle_reference_frame'])
        peak = dict(value=float(column[step]), step=step, time_s=detected*self.dt, cycle=cycle, frame=frame)
        stored = self.meta['contact_peaks'][name]
        if any(not math.isclose(stored[field], value, rel_tol=1e-12, abs_tol=1e-12) for field, value in peak.items()):
            raise ValueError(f'{self.meta["span"]} 的 {name} 峰值或检测时刻与逐步记录不一致。')
        return peak


def _validate_pair(key, coarse, fine, reference):
    if any(not np.array_equal(left, right) for left, right in zip(coarse.samples, fine.samples)):
        raise ValueError(f'{key} 的轮次、帧号或源采样时间不一致。')
    if reference is not None:
        samples, subdivisions = reference
        if subdivisions != coarse.subdivisions or any(not np.array_equal(left, right)
                                                      for left, right in zip(samples, coarse.samples)):
            raise ValueError(f'{key} 的时间轴或积分细分与其他活动段不一致。')
    if not np.array_equal(coarse.grid, fine.grid):
        raise ValueError(f'{key} 的参考梁网格不一致。')
    if fine.subdivisions != 2 * coarse.subdivisions or not math.isclose(coarse.dt, 2 * fine.dt, rel_tol=1e-10):
        raise ValueError(f'{key} 的细步长必须等于粗步长的一半。')
    settings = ('coupled', 'gravity_m_s2', 'rayleigh_alpha_s_inv', 'rayleigh_beta_s', 'hht_alpha',
                'rest_length_mm', 'diameter_mm', 'young_MPa', 'poisson_ratio', 'density_kg_m3',
                'endpoint_constraints', 'contact', 'fixture_contact_law')
    stiffness = [[(guide['id'], guide['stiffness_N_m']) for guide in data.meta.get('sliding_guides', [])]
                 for data in (coarse, fine)]
    if (coarse.values.keys() != fine.values.keys() or coarse.contacts.keys() != fine.contacts.keys()
            or stiffness[0] != stiffness[1]
            or any(coarse.meta.get(name) != fine.meta.get(name) for name in settings)):
        raise ValueError(f'{key} 的求解配置或指标不一致。')


def _check(span, label, unit, coarse=None, fine=None, delta=None, limit=None, pose=(None, None), note=''):
    if any(number is not None and not math.isfinite(number) for number in (coarse, fine, delta, limit)):
        raise ValueError(f'{span} 的{label}对比数值无效。')
    return dict(span=span, label=label, unit=unit, coarse=coarse, fine=fine, delta=delta, limit=limit,
                passed=None if delta is None else delta <= limit, cycle=pose[0], frame=pose[1], note=note)


def _scalar(span, label, unit, left, right, locate, pct, mm, *, peak=False, note=''):
    if unit in ('N', '1/m'):
        scale = max(abs(float(extreme(values))) for values in (left, right) for extreme in (np.min, np.max))
        limit = .001 + pct / 100 * scale
        note += f'容差为 0.001 {unit} 加两档最大绝对值的 {pct:g}%。'
    else:
        limit = mm if unit == 'mm' else 0.
    if peak:
        first, second = int(np.argmax(left)), int(np.argmax(right))
        cycle, frame = locate(first)
        fine_cycle, fine_frame = locate(second, fine=True)
        note += f'粗档第 {cycle} 轮 F{frame:g}，细档第 {fine_cycle} 轮 F{fine_frame:g}。'
        pose = (None, None)
    else:
        first = second = int(np.argmax(np.abs(np.subtract(left, right, dtype=float))))
        pose = locate(first)
    coarse, fine = float(left[first]), float(right[second])
    return _check(span, label, unit, coarse, fine, abs(coarse - fine), limit, pose, note)


def _nodes(key, coarse, fine, mm):
    label = '节点三维偏差（回放帧）'
    if len(coarse.nodes) < 2:
        return _check(key, label, 'mm', note='仅有初始回放帧，无法判断后续节点轨迹。')
    maximum = -1.
    for start in range(0, len(coarse.nodes), 256):
        block = slice(start, start + 256)
        offset = np.subtract(coarse.nodes[block], fine.nodes[block], dtype=float)
        distances = np.linalg.norm(offset, axis=-1)
        row, column = np.unravel_index(distances.argmax(), distances.shape)
        if distances[row, column] > maximum:
            maximum, index, node = float(distances[row, column]), start + int(row), int(column)
    positions = [', '.join(f'{float(value)*1000:.8g}' for value in data.nodes[index, node]) for data in (coarse, fine)]
    note = f'节点 {node}（从 0 起），粗档 ({positions[0]})，细档 ({positions[1]})，单位 mm。'
    return _check(key, label, 'mm', delta=1000 * maximum, limit=mm, pose=_pose(coarse.replay, index), note=note)


def _clearance(key, folders, replay, kind, label, mm):
    poses = _poses(replay)
    reports = [clearance_samples(folder / 'clearance' / f'{key}.csv', poses, kind) for folder in folders]
    indices = [] if None in reports else [index for index, pair in enumerate(zip(*reports)) if all(pair)]
    if len(poses) < 2:
        yield _check(key, label + '净空覆盖', '帧', note='仅有初始回放帧，无法判断后续净空。')
        return
    if len(indices) < len(poses):
        yield _check(key, label + '净空覆盖', '帧', note=f'共 {len(poses)} 帧，两档均有净空的为 {len(indices)} 帧。')
    if not indices or indices == [0]:
        return
    fields = (('净空', 'mm', 'value'), ('负净空', '标记', 'negative'),
              ('干涉', '标记', 'interference'), ('中心线穿越', '标记', 'crossing'))
    for suffix, unit, field in fields:
        values = [np.array([report[index]['value'] < 0 if field == 'negative' else report[index][field]
                            for index in indices], dtype=float) for report in reports]
        yield _scalar(key, label + suffix, unit, *values, lambda index: _pose(replay, indices[index]), 0., mm)


def _span_checks(span, pair, folders, model, names, clearance, pct, mm):
    key = span['id']
    coarse, fine = pair
    yield _nodes(key, coarse, fine, mm)

    def source(index):
        return _pose(coarse.samples, index)

    def step(index, fine=False):
        return _pose(coarse.samples, index, pair[int(fine)].subdivisions, model['motion']['reference_frame'])

    def detected(tick, fine=False):
        return step(max(0, tick - 1), fine)

    anchors = index_by_id(model['anchors'])
    for field, label, end in FORCES:
        if end and anchors[span[end]]['constraint'] == 'free':
            continue
        values = [_field(data.values, field) for data in pair]
        yield _scalar(key, label, 'N', *values, source, pct, mm)
    radii = [_field(data.values, 'reconstructed_bend_radius_mm') for data in pair]
    if any(np.any(radius <= 0) for radius in radii):
        raise ValueError(f'{key} 的重构弯曲半径无效。')
    yield _scalar(key, '最大重构曲率', '1/m', 1000 / radii[0], 1000 / radii[1], source, pct, mm,
                  note='取每个源采样的最小重构弯曲半径（米）的倒数。')
    for guide in span['guides']:
        for field, label, unit in (('error_mm', '导向误差', 'mm'), ('force_N', '导向反力', 'N'),
                                   ('rest_position_mm', '导向材料位置', 'mm')):
            values = [_field(data.values, f'guide_{guide}_{field}') for data in pair]
            yield _scalar(key, names[guide] + ' · ' + label, unit, *values, source, pct, mm)
    for flag, prefix, label in CONTACTS:
        if not coarse.meta[flag]:
            continue
        fields = [(f'{prefix}_contact_penetration_mm', '穿透', 'mm'), (f'{prefix}_contact_peak_N', '单对接触力', 'N')]
        if prefix == 'fixture' and coarse.meta.get('fixture_contact_law', {}).get('friction_coefficient'):
            fields.append(('fixture_friction_peak_N', '单对摩擦力', 'N'))
        for field, suffix, unit in fields:
            left, right = (data.contacts[field] for data in pair)
            note = '帧号对应积分步开始时刻。' if unit == 'mm' else '比较各步报告的力，帧号对应积分步开始时刻。'
            yield _scalar(key, label + suffix + '（同步）', unit, left[1:], right[1::2], step, pct, mm, note=note)
            yield _scalar(key, label + suffix + '峰值（全部步）', unit, left, right, detected, pct, mm, peak=True, note=note)
    if clearance:
        for group, kind, label in (('parts', 'structure', '结构'), ('fixtures', 'fixture', '夹具')):
            if model[group]:
                yield from _clearance(key, folders, coarse.replay, kind, label, mm)


def compare_steps(coarse: Path, fine: Path, model: dict, *, clearance: bool,
                  tolerance_pct: float, tolerance_mm: float) -> list[dict]:
    """Report worst same-time differences, with separate peaks over all contact steps."""
    if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0
           for value in (tolerance_pct, tolerance_mm)):
        raise ValueError('步长对比容差需要有限的非负数。')
    folders = (Path(coarse), Path(fine))
    if any(load_model(folder) != model for folder in folders):
        raise ValueError('步长对比的模型清单不一致。')
    names = display_names(model)['anchors']
    checks, reference = [], None
    for span in flexible(model):
        pair = tuple(SpanResult(folder, span['id']) for folder in folders)
        _validate_pair(span['id'], *pair, reference)
        reference = pair[0].samples, pair[0].subdivisions
        checks.extend(_span_checks(span, pair, folders, model, names, clearance, float(tolerance_pct), float(tolerance_mm)))
        del pair
    return checks
