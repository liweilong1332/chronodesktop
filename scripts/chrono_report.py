"""Printable, self-contained report for a completed calculation and optional reference."""

from html import escape
from math import isfinite

from chrono_topology import compatible, display_names, flexible, spans
from chrono_quality import TIME_LABELS


CONSTRAINTS = {'clamped': '夹紧', 'pinned': '铰接', 'sliding': '直线滑动', 'free': '自由端', 'guide': '固定导向'}


MEASURES = (
    ('length_mm', '自由长度', 'mm', 2),
    ('min_radius_mm', '最小弯曲半径', 'mm', 2),
    ('max_tension_n', '最大截面拉力', 'N', 4),
    ('min_axial_force_n', '最小轴力', 'N', 4),
    ('min_structure_gap_mm', '最小采样结构净空', 'mm', 2),
    ('interference_frames', '结构干涉', '帧', 0),
    ('structure_warning_frames', '结构间隙不足', '帧', 0),
    ('min_fixture_gap_mm', '最小采样夹具净空', 'mm', 2),
    ('fixture_interference_frames', '夹具干涉', '帧', 0),
    ('fixture_warning_frames', '夹具间隙不足', '帧', 0),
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


def contact_parameters(params, prefix='contact_'):
    friction = params.get(prefix + 'mu', 0)
    text = f'Kn {params[prefix + "kn"]:g} N/m，Gn {params[prefix + "gn"]:g} s⁻¹，μ {friction:g}'
    if friction > 0:
        text += f'，Kt {params[prefix + "kt"]:g} N/m，Gt {params[prefix + "gt"]:g} s⁻¹'
    return text


def settings(run, names=None):
    params, model = run['params'], run['model']
    names = names or display_names(model)
    coupled = params.get('mode') == 'coupled'
    active = len(flexible(model))
    gravity = ', '.join(f'{params.get(f"gravity_{axis}_m_s2", 0):g}' for axis in 'xyz')
    structure = contact_parameters(params) if params['contact'] and model['parts'] else '关闭结构接触'
    fixtures = model.get('fixtures', [])
    fixture = contact_parameters(params, 'fixture_') if params.get('fixture_contact') and fixtures else '关闭夹具接触'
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
        '夹具接触': fixture if fixtures else '模型无夹具',
        '线间接触': cable_contact,
        '离散与求解': f'{params["elements"]} 单元，积分细分 {params["refinements"]}，回放细分 {params["replay_divisions"]}，{params["solver"]}，最多 {params["max_iters"]} 次迭代',
        '净空检查': '启用' if params['clearance'] else '未启用',
        '活动段安全间隙': f'{params.get("safety_gap_mm", 0):g} mm' if params['clearance'] else '—',
        '时间步校验': TIME_LABELS.get(run.get('quality', {}).get('time_status'), '无校验记录'),
        '接触穿透阈值': f'{params["penetration_limit_mm"]:g} mm' if 'penetration_limit_mm' in params else '未设置',
    }


def fixture_settings(model, baseline):
    def mounts(source):
        anchors = display_names(source)['anchors']
        active = {key for span in flexible(source) for key in (span['from'], *span['guides'], span['to'])}
        active -= {point['id'] for point in source['anchors'] if point['constraint'] == 'free'}
        values = {}
        for fixture in source.get('fixtures', []):
            owner = fixture.get('anchor_id')
            width = fixture.get('exclusion_mm', 0.)
            suffix = '（未生效）' if width and owner not in active else ''
            values[fixture['name']] = (anchors.get(owner, '未关联'), f'{width:g}{suffix}')
        return values

    current = mounts(model)
    other = mounts(baseline['model']) if baseline else {}
    if not current and not other:
        return ''
    columns = ['夹具名称', '当前所属夹点', '当前安装排除 (mm)']
    if baseline:
        columns.extend(['基准所属夹点', '基准安装排除 (mm)'])
    rows = []
    for name in current | other:
        row = [name, *current.get(name, ('—', '—'))]
        if baseline:
            row.extend(other.get(name, ('—', '—')))
        rows.append(row)
    return ('<h2>夹具与安装排除</h2>' + table(columns, rows)
            + '<p>按夹具名称列出算例保存的绑定。排除长度从所属夹点沿关联活动段量取，段内导向两侧各排除该长度。自由端、未关联夹点或仅关联固定段的夹具不排除。</p>')


def measures(span, result, frames, baseline, reference):
    rows = []
    for key, name, unit, digits in MEASURES:
        value = result['metrics'].get(key)
        point = result['extrema'].get(key)
        location = '—'
        if point:
            saved = frames[point['index']]
            prefix = '首次 ' if key.endswith('_frames') else ''
            location = f'{prefix}第 {point["cycle"]} 轮 F{point["frame"]:g}'
            if saved['frame'] != point['frame']:
                location += f'（回放 F{saved["frame"]}）'
        row = [f'{name} ({unit})', number(value, digits)]
        if baseline:
            other = (reference['metrics'] if reference else baseline['metrics'][span]).get(key)
            change = '—'
            if other is not None and value is not None:
                delta = value - other
                change = f'{delta:+.{digits}f}' if delta else '0'
                if 0 < abs(delta) < .5 * 10**-digits:
                    change = '≈0'
            row.extend([number(other, digits), change])
        rows.append([*row, location])
    return table(['指标', '当前', *(['基准', '当前减基准'] if baseline else []), '当前源帧'], rows)


def gap_plot(result, reference, prefix, label, threshold):
    key = prefix + 'clearance'
    records = [row for row in result.get(key) or () if row]
    if len(records) < 2:
        return ''
    other = [row for row in (reference or {}).get(key) or () if row]
    series = [records, other] if other else [records]
    start = min(rows[0]['time_s'] for rows in series)
    end = max(rows[-1]['time_s'] for rows in series)
    low = min(0., min(row['value'] for rows in series for row in rows))
    high = max(threshold, max(row['value'] for rows in series for row in rows))
    if high == low:
        high, low = 1., -1.

    def position(row):
        return 60 + 680 * (row['time_s'] - start) / (end - start), 10 + 86 * (high - row['value']) / (high - low)

    def trace(rows, color, dash):
        points = []
        for index, row in enumerate(rows):
            left, top = position(row)
            if not index or row['index'] != rows[index-1]['index'] + 1:
                points.append(f'M{left:.2f},{top:.2f}h0')
            else:
                points.append(f'L{left:.2f},{top:.2f}')
        return f'<path d="{"".join(points)}" fill="none" stroke="{color}" stroke-linecap="round" stroke-dasharray="{dash}" stroke-width="1.6"/>'

    zero = 10 + 86 * high / (high - low)
    left, top = position(result['extrema']['min_fixture_gap_mm' if prefix else 'min_structure_gap_mm'])
    ticks = ''.join(f'<text x="{60 + step * 170}" y="116" text-anchor="middle">{start + step * (end - start) / 4:.4g}</text>'
                    for step in range(5))
    caption = f'采样{label}净空（mm）随仿真时间（s）变化，实线为当前，圆点为当前最小值'
    warning_zone = ''
    if threshold:
        limit = 10 + 86 * (high - threshold) / (high - low)
        warning_zone = (f'<rect x="60" y="{limit}" width="680" height="{zero - limit}" fill="#fff6d6"/>'
                        f'<path d="M60 {limit}H740" stroke="#a36b14" stroke-dasharray="2 3"/>')
        caption += f'，浅黄区为当前安全间隙 {threshold:g} mm 以下的非负净空'
    if other:
        same = len(other) == len(records) and all(position(row) == position(base) for row, base in zip(records, other))
        caption += '，两组曲线重合' if same else '，虚线为基准'
    return f'''<figure><figcaption>{caption}</figcaption>
<svg viewBox="0 0 780 122" role="img" aria-label="{label}净空时程">
<rect x="60" y="{zero}" width="680" height="{96 - zero}" fill="#fff0ec"/>
<path d="M60 10H740 M60 96H740" stroke="#cad9e4"/>{warning_zone}<path d="M60 {zero}H740" stroke="#bd6354"/>
<text x="53" y="14" text-anchor="end">{high:.3g}</text><text x="53" y="100" text-anchor="end">{low:.3g}</text>{ticks}
{trace(other, '#aa5113', '5 3') if other else ''}{trace(records, '#12569b', 'none')}
<circle cx="{left}" cy="{top}" r="4" fill="#12569b" stroke="white"/></svg></figure>'''


def interference(result, prefix, label):
    message = result.get(prefix + 'warning', '')
    if not result.get(prefix + 'clearance'):
        return '<p>' + escape(message or f'无有效{label}净空数据，无法判断{label}干涉。') + '</p>'
    info = f'<p>{escape(message)}</p>' if message else ''
    events = [*result.get(prefix + 'intervals', []), *result.get(prefix + 'warning_intervals', [])]
    if not events:
        return info + f'<p>有效采样帧中未检出{label}干涉或间隙不足。</p>'
    rows = []
    for entry in sorted(events, key=lambda item: item['start_index']):
        source = f'F{entry["start"]}'
        if entry['end'] != entry['start']:
            source += f'–{entry["end"]}'
        state = '中心线穿越' if entry['crossing'] else ('干涉' if entry['interference'] else '间隙不足')
        rows.append([state, entry['cycle'], source, f'F{entry["frame"]}', number(entry['value'], 3),
                     entry['part'] or entry['parts'] or '—', number(entry['arc_mm'], 1)])
    return info + f'<p>{label}共 {len(events)} 个异常区间，按各区间最小净空列出位置。</p>' + table(
        ['状态', '轮次', '源帧区间', '最差帧', '净空 (mm)', '部件', '沿线距离 (mm)'], rows)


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


def quality_report(run, names):
    quality, params = run.get('quality'), run['params']
    if not quality or 'levels' not in quality:
        return '<h2>求解校验</h2><p>没有逐积分步的校验记录，无法确认全程接触峰值或时间步稳定性。</p>'
    status = quality['time_status']
    requested = run['requested']
    report = [f'<h2>求解校验 · {TIME_LABELS[status]}</h2>']
    if status == 'sensitive':
        report.append('<p class="alert">最后两档仍有超差项。以下采用最细档结果，建议继续核对步长、网格与接触参数。</p>')
    if status == 'insufficient':
        report.append('<p class="alert">连续成功的相邻档或有效样本不足，无法确认时间步稳定性。</p>')
    if not quality['clearance_checked']:
        report.append('<p>本次未检查几何净空。</p>')
    if quality['warnings']:
        report.append('<ul class="alert">' + ''.join(f'<li>{escape(item)}</li>' for item in quality['warnings']) + '</ul>')
    steps = f'最多加密 {params["max_doublings"]} 次' if params['verify_steps'] else '未启用自动复算'
    mesh = '已启用按线径加密' if params['auto_mesh'] else '按设定网格计算'
    report.append(f'<p>初始积分细分 {requested["refinements"]}，{steps}，最终细分 {params["refinements"]}。'
                  f'{mesh}，每段梁单元设定 {requested["elements"]} 个，实际 {params["elements"]} 个。'
                  f'接触穿透超过 {params["penetration_limit_mm"]:g} mm 时报警。阈值只用于筛查，需结合实测材料与项目要求复核。</p>')
    summary, extrema, comparisons = [], [], []
    for level in quality['levels']:
        checks = level.get('checks', [])
        detail = level.get('error', '')
        if checks:
            detail = f'{sum(row["passed"] is False for row in checks)}/{len(checks)} 项超差，{sum(row["passed"] is None for row in checks)} 项缺数据'
        state = TIME_LABELS.get(level.get('comparison'), '完成' if level['status'] == 'complete' else '失败')
        summary.append([level['refinements'], number(level['dt_ms'], 6), state, detail or '未比较'])
        for item in level.get('extrema', []):
            peaks = '，'.join(f'{kind} {number(value, 5)}' for kind, value in item['penetration_mm'].items())
            extrema.append([level['refinements'], names['spans'][item['span']], peaks or '—',
                            number(item['structure_mm'], 5), number(item['fixture_mm'], 5)])
        if not checks:
            continue
        refine = level['refinements']
        comparisons.append(f'<h3>积分细分 {refine//2} → {refine}</h3>')
        for span in flexible(run['model']):
            key = span['id']
            rows = []
            for item in sorted((row for row in checks if row['span'] == key), key=lambda row: row['passed'] is True):
                pose = f'第 {item["cycle"]} 轮 F{item["frame"]:.7g}' if item['cycle'] else item.get('note', '')
                values = ['—' if item[name] is None else f'{item[name]:.6g}' for name in ('coarse', 'fine', 'delta', 'limit')]
                rows.append([f'{item["label"]} ({item["unit"]})', *values, pose or '—',
                             {True: '符合', False: '超差', None: '缺数据'}[item['passed']]])
            if rows:
                comparisons.append(f'<h4>{escape(names["spans"][key])}</h4>')
                comparisons.append(table(['指标', '粗档', '细档', '差值', '容差', '最大偏差或峰值位置', '判断'], rows))
    report.append(table(['细分', '积分步长 (ms)', '结果', '相邻档比较或失败原因'], summary))
    if extrema:
        report.append(table(['细分', '活动段', '各通道最大穿透 (mm)', '最小结构净空 (mm)', '最小夹具净空 (mm)'], extrema))
    report.append('<h3>最终档 · 逐步接触</h3>')
    if quality['channels']:
        def location(peak):
            return f'第 {peak["cycle"]} 轮 F{peak["frame"]:.7g}，{peak["time_s"]:.7g} s' if peak['value'] else '—'
        report.append(table(['活动段', '对象', '接触步数 / 总步数', '穿透 (mm)', '穿透峰值位置', '单对力 (N)', '力峰值位置'], [
            [names['spans'][item['span']], item['label'], f'{item["contact_steps"]} / {item["steps"]}',
             number(item['penetration']['value'], 6) + (' 超限' if item['exceeded'] else ''), location(item['penetration']),
             number(item['force']['value'], 6), location(item['force'])] for item in quality['channels']]))
        report.append('<p>峰值包含初态，帧号取碰撞检测的步初。接触步数仅计实际积分步。最后一个步末姿态需另查几何净空。不同活动段之间的同一对接触会在两段中各记录一次。</p>')
    else:
        report.append('<p>本次未计算接触力。</p>')
    report.append(table(['活动段', '外径 (mm)', '预形最大间距 (mm)', '源采样最大间距 (mm)', '间距目标 (mm)', '单步最多迭代'], [
        [names['spans'][item['span']], number(item['diameter_mm'], 3), number(item['initial_mm'], 4),
         number(item['max_mm'], 4), number(item['target_mm'], 4), item['iterations']] for item in quality['mesh']]))
    for item in quality['mesh']:
        for guide in item['guides']:
            report.append(f'<p>{escape(names["anchors"][guide["id"]])} 的逐步最大导向偏差为 {number(guide["max_error_mm"], 5)} mm。</p>')
    report.append('<p>工作台通过 PyChrono 调用 Project Chrono 的 HHT 积分器。结构与夹具用梁节点球接触，小障碍可能漏检。时间步校验仅覆盖所列指标，网格收敛和参数标定需单独核对。</p>')
    if any(item['kind'] == 'cable' for item in quality['channels']):
        report.append('<p>线间接触按步初有限线段计算，工作台将 Chrono 的接触力分配到梁节点。连续平行贴靠以重叠区中点的一对集中力近似。</p>')
    if comparisons:
        report.append(f'<h2>相邻时间步对比</h2><p>位置和距离容差 {params["tolerance_mm"]:g} mm。力和曲率容差为两档序列最大绝对值的 '
                      f'{params["tolerance_pct"]:g}% 加 0.001 N 或 0.001 m⁻¹。干涉、负净空和中心线穿越标记须一致。'
                      '时程列出最大差值所在的同步读数，峰值项分别取各档全程最大值。节点偏差只列两位置间距离。</p>')
        report.extend(comparisons)
    return ''.join(report)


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
        if run['params'].get('safety_gap_mm', 0.) != baseline['params'].get('safety_gap_mm', 0.):
            report.append('<p>两个算例的安全间隙设置不同，间隙不足帧数按各自阈值统计。</p>')
    report.append(quality_report(run, names))
    report.append('<h2>工况与求解设置</h2>')
    report.append(table(['设置', '当前', *(['基准'] if baseline else [])],
                        [[name, value, *([other[name]] if baseline else [])] for name, value in setup.items()]))
    report.append(fixture_settings(model, baseline))
    for segment in flexible(model):
        span = segment['id']
        route = (segment['from'], *segment['guides'], segment['to'])
        ends = ' → '.join(escape(names['anchors'][key]) for key in route)
        report.append(f'<section><h2>{escape(names["spans"][span])} <small>{ends}</small></h2>')
        reference = baseline_result[span] if baseline_result else None
        report.append(measures(span, result[span], frames, baseline, reference))
        diagnostics = result[span].get('diagnostics')
        if diagnostics:
            report.append('<p>下表按源姿态采样。接触量标在积分步末，检测发生在步初，可能遗漏采样之间的峰值。</p>')
            report.append(table(['接触与滑动导向（采样）', '最小值', '最大值', '最大值所在采样'], [
                [f'{item["label"]} ({item["unit"]})', number(item['minimum'], 0 if item['unit'] == '对' else 5),
                 number(item['value'], 0 if item['unit'] == '对' else 5),
                 f'第 {item["cycle"]} 轮 F{item["frame"]:g}'] for item in diagnostics]))
        for prefix, label, objects in (('', '结构', model['parts']), ('fixture_', '夹具', model.get('fixtures'))):
            if objects:
                report.append(gap_plot(result[span], reference, prefix, label, run['params'].get('safety_gap_mm', 0.)))
                report.append(interference(result[span], prefix, label))
        report.append('</section>')
    report.append(assembly_results(run, names))
    report.append('<footer>回放定位到同轮最近保存帧。活动段的结构、夹具净空为采样中心线到表面的距离减去护套半径，沿线距离从各段起点量取。夹具测量跳过对应夹点的安装排除区。负净空或中心线穿越计为干涉，其余帧中小于安全间隙的计为间隙不足。表中横线表示缺少数据或没有对应帧。接触力幅值之和不代表合力，滑动导向采用无摩擦罚力近似。自交及使用寿命需单独复核，等效材料结果不可直接作为下料依据。</footer>')
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
body{{margin:24px auto;padding:0 18px;max-width:940px;color:#162c40;font:14px/1.6 "Segoe UI","Microsoft YaHei UI",sans-serif;overflow-wrap:anywhere}}
h1{{font-size:24px}}h2{{font-size:18px;margin-top:24px;border-bottom:2px solid #12569b}}h1,h2{{break-after:avoid}}
.alert{{color:#913e12;background:#fff5e4;padding:9px 14px;border-left:3px solid #bd7617}}ul.alert{{padding-left:30px}}h3,h4{{break-after:avoid}}h4{{margin-bottom:5px}}
small,footer{{display:block;color:#52697a;font-size:12px}}footer{{margin:24px 0}}table{{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}}
th,td{{padding:5px 8px;border-bottom:1px solid #d8e3eb;text-align:left;overflow-wrap:anywhere}}th{{background:#edf4fa}}tr{{break-inside:avoid}}
button{{background:#12569b;color:white;border:0;border-radius:6px;padding:9px 15px;cursor:pointer}}nav{{float:right}}
figure{{margin:12px 0 0;font-size:13px;color:#435d75;break-inside:avoid}}svg{{display:block;width:100%;fill:currentColor}}
@media print{{nav{{display:none}}body{{margin:0;padding:0;line-height:1.4}}h1,h2,p{{margin:8px 0}}section,body>h2+table{{break-inside:avoid}}
th,td{{font-size:9pt;padding:3px 6px}}body>table td:first-child{{min-width:7em}}@page{{margin:12mm;size:A4}}}}
</style><body><nav><button onclick="print()">打印或另存 PDF</button></nav>{''.join(report)}</body></html>'''
