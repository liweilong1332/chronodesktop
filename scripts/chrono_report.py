"""Printable, self-contained report for a completed calculation and optional reference."""

from html import escape
from math import isfinite

from chrono_topology import compatible, display_names, flexible, spans


CONSTRAINTS = {'clamped': '夹紧', 'pinned': '铰接', 'sliding': '直线滑动', 'free': '自由端', 'guide': '固定导向'}


MEASURES = (
    ('length_mm', '自由长度', 'mm', 2),
    ('min_radius_mm', '最小弯曲半径', 'mm', 2),
    ('max_tension_n', '最大截面拉力', 'N', 4),
    ('min_axial_force_n', '最小轴力', 'N', 4),
    ('min_structure_gap_mm', '最小采样结构净空', 'mm', 2),
    ('interference_frames', '结构干涉采样数', '帧', 0),
)


def number(value, digits=2):
    if not isinstance(value, (int, float)) or not isfinite(value):
        return '—'
    return f'{value:.3g}' if 0 < abs(value) < .5 * 10**-digits else f'{value:.{digits}f}'


def heading(run):
    params = run['params']
    return (f'<b>{escape(run["name"])}</b>　{escape(run["model"]["name"])}　'
            f'{params["elements"]} 单元　{params["cycles"]} 轮至 F{params["until"]:g} '
            f'<small>{escape(run["started_at"][:19].replace("T", " "))}　{escape(run["id"])}</small>')


def table(columns, rows):
    head = ''.join(f'<th scope="col">{title}</th>' for title in columns)
    body = ''.join('<tr>' + ''.join(f'<td>{escape(str(value))}</td>' for value in row) + '</tr>' for row in rows)
    return f'<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def contact_parameters(params):
    text = f'Kn {params["contact_kn"]:g} N/m，Gn {params["contact_gn"]:g} s⁻¹，μ {params.get("contact_mu", 0):g}'
    if params.get('contact_mu', 0) > 0:
        text += f'，Kt {params["contact_kt"]:g} N/m，Gt {params["contact_gt"]:g} s⁻¹'
    return text


def settings(run, names=None):
    params, model = run['params'], run['model']
    names = names or display_names(model)
    coupled = params.get('mode') == 'coupled'
    active = len(flexible(model))
    gravity = ', '.join(f'{params.get(f"gravity_{axis}_m_s2", 0):g}' for axis in 'xyz')
    structure = contact_parameters(params) if params['contact'] and model['parts'] else '关闭结构接触'
    if not coupled:
        cable_contact = '独立求解，不计算线间接触力'
    elif active < 2:
        cable_contact = '仅一段活动线，没有可配对的活动段'
    else:
        cable_contact = f'不同活动段之间，{contact_parameters(params)}'
    materials = ' / '.join(f'{names["cables"][cable["id"]]}　外径 {cable["diameter_mm"]:g} mm，E {cable["young_mpa"]:g} MPa，'
                        f'泊松比 {cable["poisson"]:g}，密度 {cable["density"]:g} kg/m³' for cable in model['cables'])
    guides = {guide for segment in spans(model) for guide in segment['guides']}
    conditions = '、'.join(f'{names["anchors"][point["id"]]}（{CONSTRAINTS[point["constraint"]]}）' for point in model['anchors']
                         if point['constraint'] not in ('clamped', 'guide') and point['id'] not in guides)
    return {
        '模型': f'{model["name"]}，{len(model["cables"])} 根线缆，{active} 段活动线，循环起点 F{model["motion"]["reference_frame"]}',
        '求解方式': '联合求解' if coupled else '独立求解',
        '端点': '默认夹紧' + (f'，例外为{conditions}' if conditions else ''),
        '等效材料': materials,
        '阻尼': f'α {params["rayleigh_alpha"]:g} s⁻¹，β {params["rayleigh_beta"]:g} s',
        '重力': f'({gravity}) m/s²' if params.get('gravity') else '零重力',
        '结构接触': structure if model['parts'] else '模型无碰撞结构',
        '线间接触': cable_contact,
        '离散与求解': f'{params["elements"]} 单元，积分细分 {params["refinements"]}，回放细分 {params["replay_divisions"]}，{params["solver"]}，最多 {params["max_iters"]} 次迭代',
        '净空检查': '启用' if params['clearance'] else '未启用',
    }


def measures(span, result, frames, baseline):
    rows = []
    for key, name, unit, digits in MEASURES:
        value = result['metrics'][key]
        point = result['extrema'][key]
        location = '—'
        if point:
            saved = frames[point['index']]
            prefix = '首次 ' if key == 'interference_frames' else ''
            location = f'{prefix}第 {point["cycle"]} 轮 F{point["frame"]:g}'
            if saved['frame'] != point['frame']:
                location += f'（回放 F{saved["frame"]}）'
        row = [f'{name} ({unit})', number(value, digits)]
        if baseline:
            other = baseline['metrics'][span].get(key)
            change = '—'
            if other is not None and value is not None:
                delta = value - other
                change = f'{delta:+.{digits}f}' if delta else '0'
                if 0 < abs(delta) < .5 * 10**-digits:
                    change = '≈0'
            row.extend([number(other, digits), change])
        rows.append([*row, location])
    return table(['指标', '当前', *(['基准', '当前减基准'] if baseline else []), '当前源帧'], rows)


def gap_plot(result, reference):
    records = result['clearance']
    if not records or len(records) < 2:
        return ''
    other = reference['clearance'] if reference else None
    series = [records, other] if other else [records]
    start = min(rows[0]['time_s'] for rows in series)
    end = max(rows[-1]['time_s'] for rows in series)
    low = min(0., min(row['value'] for rows in series for row in rows))
    high = max(0., max(row['value'] for rows in series for row in rows))
    if high == low:
        high, low = 1., -1.

    def position(row):
        return 60 + 680 * (row['time_s'] - start) / (end - start), 10 + 86 * (high - row['value']) / (high - low)

    def trace(rows, color, dash):
        points = ' '.join(f'{left:.2f},{top:.2f}' for left, top in map(position, rows))
        return f'<polyline points="{points}" fill="none" stroke="{color}" stroke-dasharray="{dash}" stroke-width="1.6"/>'

    zero = 10 + 86 * high / (high - low)
    left, top = position(result['extrema']['min_structure_gap_mm'])
    ticks = ''.join(f'<text x="{60 + step * 170}" y="116" text-anchor="middle">{start + step * (end - start) / 4:.4g}</text>'
                    for step in range(5))
    caption = '采样结构净空（mm）随仿真时间（s）变化，实线为当前，圆点为当前最小值'
    if other:
        same = len(other) == len(records) and all(position(row) == position(base) for row, base in zip(records, other))
        caption += '，两组曲线重合' if same else '，虚线为基准'
    return f'''<figure><figcaption>{caption}</figcaption>
<svg viewBox="0 0 780 122" role="img" aria-label="结构净空时程">
<rect x="60" y="{zero}" width="680" height="{96 - zero}" fill="#fff0ec"/>
<path d="M60 10H740 M60 96H740" stroke="#cad9e4"/><path d="M60 {zero}H740" stroke="#bd6354"/>
<text x="53" y="14" text-anchor="end">{high:.3g}</text><text x="53" y="100" text-anchor="end">{low:.3g}</text>{ticks}
{trace(other, '#aa5113', '5 3') if other else ''}{trace(records, '#12569b', 'none')}
<circle cx="{left}" cy="{top}" r="4" fill="#12569b" stroke="white"/></svg></figure>'''


def interference(result):
    if not result['clearance']:
        return '<p>' + escape(result['warning'] or '未取得逐帧净空数据，无法判断结构干涉。') + '</p>'
    events = result['intervals']
    if not events:
        return '<p>已检查的保存姿态中未检出结构干涉。</p>'
    rows = []
    for entry in events:
        source = f'F{entry["start"]}'
        if entry['end'] != entry['start']:
            source += f'–{entry["end"]}'
        rows.append([entry['cycle'], source, f'F{entry["frame"]}', number(entry['value'], 3),
                     entry['part'], number(entry['arc_mm'], 1)])
    return f'<p>检出 {len(events)} 个连续干涉区间，按各区间最小净空列出位置。</p>' + table(
        ['轮次', '源帧区间', '最差帧', '净空 (mm)', '最近部件', '沿线距离 (mm)'], rows)


def assembly_results(run, names=None):
    if 'pairs' not in run and 'fixed' not in run:
        return ''
    names = (names or display_names(run['model']))['spans']
    rows = []
    for entry in run.get('pairs', []):
        rows.append((names[entry['from']], names[entry['to']], entry))
    for key, entry in run.get('fixed', {}).items():
        rows.append((names[key], entry['part'] or '结构', entry))
    if not rows:
        return ''
    checks = []
    for left, right, entry in rows:
        where = f'第 {entry["cycle"]} 轮 F{entry["frame"]}' if entry['frame'] is not None else '—'
        checks.append((left, right, number(entry['gap_mm'], 3), number(entry['interference_frames'], 0), where))
    return ('<h2>跨段与固定段净空</h2>' + table(['线段', '检查对象', '最小净空 (mm)', '干涉帧数', '最差姿态'], checks)
            + '<p>按同轮同帧计算，中心线采样步长不超过 2 mm。相连线段在共同夹点附近按沿线距离排除 24 mm 或三倍半径之和，取较大值。缺失值表示无有效样本。</p>')


def render_report(run, result, baseline=None, baseline_result=None):
    model = run['model']
    if baseline and not compatible(model, baseline['model']):
        raise ValueError('模型或线段连接关系不同，无法逐段比较。')
    names = display_names(model)
    frames = result['frames']
    title = f'线缆分析报告 · {escape(run["name"])}'
    report = [f'<h1>{escape(model["name"])} · 线缆分析报告</h1><p>当前　{heading(run)}</p>',
              f'<p>共 {len(frames):,} 个保存姿态，首帧 F{frames[0]["frame"]}，末帧位于第 {frames[-1]["cycle"]} 轮 F{frames[-1]["frame"]}，'
              f'回放时长 {frames[-1]["time_s"]:.3f} s。</p>']
    setup = settings(run, names)
    other = settings(baseline) if baseline else {}
    if baseline:
        report.append(f'<p>基准　{heading(baseline)}</p>')
        if not baseline_result:
            report.append('<p>未能读取基准时序，仅列出基准归档指标。</p>')
        different_inputs = (run.get('input_digest') and baseline.get('input_digest')
                            and run['input_digest'] != baseline['input_digest'])
        if different_inputs or any(run['params'].get(key) != baseline['params'].get(key)
                                   for key in ('cycles', 'until', 'input_dir')):
            report.append('<p>两组输入或运动设置不同，请核对工况和采样范围后再比较。</p>')
    report.append(table(['设置', '当前', *(['基准'] if baseline else [])],
                        [[name, value, *([other[name]] if baseline else [])] for name, value in setup.items()]))
    for segment in flexible(model):
        span = segment['id']
        route = (segment['from'], *segment['guides'], segment['to'])
        ends = ' → '.join(escape(names['anchors'][key]) for key in route)
        report.append(f'<section><h2>{escape(names["spans"][span])} <small>{ends}</small></h2>')
        report.append(measures(span, result[span], frames, baseline))
        diagnostics = result[span].get('diagnostics')
        if diagnostics:
            report.append(table(['联合接触与滑动导向', '最小值', '最大值', '最大值所在姿态'], [
                [f'{item["label"]} ({item["unit"]})', number(item['minimum'], 5), number(item['value'], 5),
                 f'第 {item["cycle"]} 轮 F{item["frame"]:g}'] for item in diagnostics]))
        report.append(gap_plot(result[span], baseline_result[span] if baseline_result else None))
        report.append(interference(result[span]))
        report.append('</section>')
    report.append(assembly_results(run, names))
    report.append('<footer>回放定位到同轮最近保存帧。结构净空为采样中心线到结构表面的距离减去护套半径，负值表示几何干涉。沿线距离从各段起点量取。滑动导向采用无摩擦罚力近似。表中横线表示缺少数据或没有对应帧。夹具、自交及使用寿命需单独复核，等效材料结果不可直接作为下料依据。</footer>')
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
body{{margin:24px auto;padding:0 18px;max-width:940px;color:#162c40;font:14px/1.6 "Segoe UI","Microsoft YaHei UI",sans-serif;overflow-wrap:anywhere}}
h1{{font-size:24px}}h2{{font-size:18px;margin-top:24px;border-bottom:2px solid #12569b}}h1,h2{{break-after:avoid}}
small,footer{{display:block;color:#52697a;font-size:12px}}footer{{margin:24px 0}}table{{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}}
th,td{{padding:5px 8px;border-bottom:1px solid #d8e3eb;text-align:left;overflow-wrap:anywhere}}th{{background:#edf4fa}}tr{{break-inside:avoid}}
button{{background:#12569b;color:white;border:0;border-radius:6px;padding:9px 15px;cursor:pointer}}nav{{float:right}}
figure{{margin:12px 0 0;font-size:13px;color:#435d75;break-inside:avoid}}svg{{display:block;width:100%;fill:currentColor}}
@media print{{nav{{display:none}}body{{margin:0;padding:0;line-height:1.4}}h1,h2,p{{margin:8px 0}}section,body>h2+table{{break-inside:avoid}}
th,td{{font-size:9pt;padding:3px 6px}}body>table td:first-child{{min-width:7em}}@page{{margin:12mm;size:A4}}}}
</style><body><nav><button onclick="print()">打印或另存 PDF</button></nav>{''.join(report)}</body></html>'''
