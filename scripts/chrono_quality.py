"""Evaluate mesh spacing, contact peaks and independent geometric checks for a run."""

import json
import math

from chrono_topology import cable_map, display_names, flexible
from chrono_convergence import SpanResult
from solve_chrono import beam_preform, np, span_spec


SPACING_RATIO = .75
AUTO_ELEMENT_LIMIT = 512
CHANNELS = {'rigid': '结构', 'fixture': '夹具', 'cable': '线间'}
TIME_LABELS = {'unchecked': '未验证', 'checking': '验证中', 'pass': '所查指标在容差内',
               'sensitive': '步长敏感', 'insufficient': '验证不足', 'failed': '验证失败', 'cancelled': '验证已停止'}


def mesh_elements(path, model, params):
    count = params['elements']
    if not params['auto_mesh'] or not (params['contact'] and model['parts'] or params['fixture_contact'] and model['fixtures']):
        return count
    active, cables = flexible(model), cable_map(model)
    ceiling = max(count, AUTO_ELEMENT_LIMIT)
    with np.load(path, allow_pickle=False) as archive:
        data = {key: archive[key][:1].copy() for key in ('paths', 'anchor_positions', 'anchor_tangents')}
    targets = {span['id']: SPACING_RATIO * cables[span['id']]['diameter_mm'] for span in active}
    for span in active:
        count = max(count, 2 * (len(span['guides']) + 1), math.ceil(span['length_mm'] / targets[span['id']]))
    while count <= ceiling:
        needed = count
        for span in active:
            key = span['id']
            first = active[0]['id'] if params['mode'] == 'coupled' else key
            origin = data['anchor_positions'][0, span_spec(model, first)[0][0]]
            start = beam_preform(data, model, key, origin, count, span['length_mm'])[0]
            spacing = float(np.linalg.norm(np.diff(start, axis=0), axis=1).max()) * 1000
            if spacing > targets[key] * (1 + 1.e-9):
                needed = max(needed, math.ceil(count * spacing / targets[key]))
        if needed == count:
            return count
        if count == ceiling:
            count = needed
            break
        count = min(needed, ceiling)
    raise ValueError(f'按线径加密预计每段需 {count} 个梁单元，超过自动上限 {ceiling}。请核对线径与长度，或关闭自动网格后手动设置单元数。')


def step_status(checks):
    if any(item['passed'] is False for item in checks):
        return 'sensitive'
    if not checks or any(item['passed'] is not True for item in checks):
        return 'insufficient'
    return 'pass'


def assess_result(folder, model, params, metrics, assembly):
    names = display_names(model)
    mesh, channels, warnings = [], [], []
    for span in flexible(model):
        key = span['id']
        label = names['spans'][key]
        result = SpanResult(folder, key)
        meta = result.meta
        initial = float(np.diff(result.grid).max()) * 1000
        expected = (bool(params['contact'] and model['parts']), bool(params['fixture_contact'] and model['fixtures']),
                    params['mode'] == 'coupled' and len(flexible(model)) > 1)
        if (result.subdivisions != params['refinements'] or meta['elements'] != params['elements']
                or (meta['structure_contact'], meta['fixture_contact'], meta['cable_contact']) != expected):
            raise ValueError(f'{label} 的网格、步长或接触通道与本次设置不一致。')
        diameter = meta['diameter_mm']
        maximum = meta['max_sample_spacing_mm']
        target = diameter * SPACING_RATIO if meta['structure_contact'] or meta['fixture_contact'] else None
        mesh.append(dict(span=key, initial_mm=initial, max_mm=maximum, diameter_mm=diameter, target_mm=target,
                         iterations=meta['nonlinear_step_iterations_max'], guides=meta.get('sliding_guides', [])))
        if target and maximum > target * (1 + 1.e-9):
            warnings.append(f'{label} 的采样节点最大间距 {maximum:.4g} mm 超过 {target:.4g} mm，窄障碍可能漏检。请加密梁网格核对。')
        for kind, title in CHANNELS.items():
            if not meta[('structure' if kind == 'rigid' else kind) + '_contact']:
                continue
            penetration = result.contact_peak(f'{kind}_contact_penetration_mm')
            force = result.contact_peak(f'{kind}_contact_peak_N')
            pairs = result.contacts[f'{kind}_contact_pairs'][1:]
            hits = int(np.count_nonzero(pairs))
            exceeded = penetration['value'] > params['penetration_limit_mm']
            channels.append(dict(span=key, kind=kind, label=title, penetration=penetration, force=force,
                                 contact_steps=hits, steps=len(pairs), exceeded=exceeded))
            if exceeded:
                warnings.append(f'{label} 的{title}穿透 {penetration["value"]:.5g} mm 超限（第 {penetration["cycle"]} 轮 F{penetration["frame"]:.7g}）。请核对步长、网格和接触参数。')
        if not params['clearance']:
            continue
        report = json.loads((folder / 'clearance' / f'{key}.json').read_text(encoding='utf-8'))['summary']['all']
        for kind, group, title in (('structure', 'parts', '结构'), ('fixture', 'fixtures', '夹具')):
            if not model[group]:
                continue
            checked = report[f'{kind}_interference']['samples']
            if checked < report['samples']:
                warnings.append(f'{label} 的{title}净空仅有 {checked}/{report["samples"]} 帧可检查，请核对几何与安装排除。')
            crossing = report[f'{kind}_centerline_crossing']['count']
            count = report[f'{kind}_interference']['count']
            if count:
                gap = metrics[key][f'min_{kind}_gap_mm']
                warnings.append(f'{label} 与{title}干涉 {count} 帧，最小采样净空 {gap:.5g} mm，中心线穿越 {crossing} 帧。')
            short = report[f'{kind}_warning']['count']
            if short:
                warnings.append(f'{label} 与{title}另有 {short} 帧低于安全间隙。')
        if report['self_overlap']['count']:
            warnings.append(f'{label} 存在段内自交风险，当前求解不计算段内自接触力。')
    for key, row in assembly.get('fixed', {}).items():
        if row['interference_frames']:
            warnings.append(f'固定段 {names["spans"][key]} 与结构干涉 {row["interference_frames"]} 帧。')
    for row in assembly.get('pairs', []):
        if row['interference_frames']:
            warnings.append(f'{names["spans"][row["from"]]} 与 {names["spans"][row["to"]]} 线间干涉 {row["interference_frames"]} 帧。')
    return dict(mesh=mesh, channels=channels, warnings=warnings, warning_count=len(warnings),
                clearance_checked=params['clearance'], spacing_ratio=SPACING_RATIO)
