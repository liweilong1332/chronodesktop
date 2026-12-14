"""Versioned cable definitions shared by Blender, the workbench, Chrono and replay."""

from collections import Counter
from copy import deepcopy
import json
from math import isfinite
from pathlib import Path
import re


MATERIAL = ('diameter_mm', 'young_mpa', 'density', 'poisson')
END_TYPES = ('clamped', 'pinned', 'sliding', 'free')
IDENTIFIER = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_-]{0,63}')
RESERVED = re.compile(r'con|prn|aux|nul|com[0-9]|lpt[0-9]|frames|__proto__|constructor|prototype|overview', re.I)
CLEARANCE_NAMES = ('assembly', 'pairs', 'fixed')


def spans(model):
    return [span for cable in model['cables'] for span in cable['spans']]


def flexible(model):
    return [span for span in spans(model) if span['type'] == 'flexible']


def index_by_id(records):
    return {entry['id']: entry for entry in records}


def cable_map(model):
    return {span['id']: cable for cable in model['cables'] for span in cable['spans']}


def display_names(model):
    """Qualify duplicate labels without changing the IDs stored in results."""
    def labels(items, owners=None):
        names = {item['id']: item['name'] for item in items}
        counts = Counter(names.values())
        if owners is not None:
            names = {key: f'{owners[key]} · {name}' if counts[name] > 1 else name for key, name in names.items()}
            counts = Counter(names.values())
        return {key: f'{name} · {key}' if counts[name] > 1 else name for key, name in names.items()}

    cables = labels(model['cables'])
    span_owners, anchor_owners = {}, {}
    for cable in model['cables']:
        for segment in cable['spans']:
            span_owners[segment['id']] = cables[cable['id']]
            for key in (segment['from'], *segment.get('guides', []), segment['to']):
                anchor_owners[key] = cables[cable['id']]
    return {'cables': cables, 'spans': labels(spans(model), span_owners),
            'anchors': labels(model['anchors'], anchor_owners)}


def path_slice(model, span):
    anchors = index_by_id(model['anchors'])
    return slice(anchors[span['from']]['vertex'], anchors[span['to']]['vertex'] + 1)


def _list(records, label, *, allow_empty=False):
    if not isinstance(records, list) or (not allow_empty and not records) or any(not isinstance(item, dict) for item in records):
        raise ValueError(f'请在模型中定义{label}列表。')
    return records


def _identity(item, label, seen):
    key = item.get('id')
    if not isinstance(key, str) or not IDENTIFIER.fullmatch(key) or RESERVED.fullmatch(key):
        raise ValueError(f'{label} ID 无效或为保留名称，需使用 1 至 64 位字母、数字、下划线或内部连字符。')
    if key.lower() in seen:
        raise ValueError(f'{label} ID 重复，请重新绑定 {key}。')
    seen.add(key.lower())
    if not isinstance(item.get('name'), str) or not item['name'].strip() or not item['name'].isprintable():
        raise ValueError(f'{label} {key} 缺少有效的显示名称。')


def _number(value, label, *, zero=False):
    if (type(value) not in (int, float) or not isfinite(value) or value < 0 or (not zero and not value)
            or value > 3.4e38 or 0 < value < 1.4e-45):
        raise ValueError(f'{label} 超出允许范围。')


def validate(model):
    if not isinstance(model, dict) or model.get('schema_version') != 2:
        raise ValueError('模型清单版本不匹配，请使用第 2 版插件导出。')
    _identity(model, '模型', set())
    motion = model.get('motion')
    if not isinstance(motion, dict) or any(type(motion.get(key)) is not int for key in ('start_frame', 'end_frame', 'reference_frame')):
        raise ValueError('请指定运动起止帧及循环起点的整数帧号。')
    if not motion['start_frame'] <= motion['reference_frame'] <= motion['end_frame'] or motion['start_frame'] >= motion['end_frame']:
        raise ValueError('循环起点应位于有效动画区间内。')
    anchor_ids, cable_ids, span_ids = set(), set(), set()
    vertices = set()
    for point in _list(model.get('anchors'), '夹点'):
        _identity(point, '夹点', anchor_ids)
        vertex = point.get('vertex')
        if type(vertex) is not int or vertex < 0 or vertex in vertices:
            raise ValueError(f'夹点 {point["name"]} 的走线顶点无效或重复。')
        vertices.add(vertex)
        if point.get('constraint') not in (*END_TYPES, 'guide') or point.get('axis') not in ('+X', '-X', '+Y', '-Y', '+Z', '-Z'):
            raise ValueError(f'夹点 {point["name"]} 的约束或切向轴无效。')
    anchors = index_by_id(model['anchors'])
    paths, used = [], set()
    for cable in _list(model.get('cables'), '线缆'):
        _identity(cable, '线缆', cable_ids)
        for key in MATERIAL:
            _number(cable.get(key), f'{cable["name"]} 的 {key}', zero=key == 'poisson')
        if cable['poisson'] >= .5:
            raise ValueError('泊松比应大于或等于 0，小于 0.5。')
        previous = None
        for segment in _list(cable.get('spans'), '线段'):
            _identity(segment, '线段', span_ids)
            name = segment['name']
            free = segment.get('type') == 'flexible'
            if free:
                if segment['id'].lower() in CLEARANCE_NAMES:
                    raise ValueError(f'活动段 {name} 的 ID {segment["id"]} 与净空汇总文件重名，请更换 ID。')
                _number(segment.get('length_mm'), f'{name} 自由长度')
            elif segment.get('type') != 'fixed':
                raise ValueError(f'{name} 需指定为活动段或固定段。')
            guides = segment.setdefault('guides', [])
            if not isinstance(guides, list):
                raise ValueError(f'{name} 的 guides 应为有序的导向点 ID 列表。')
            ends = [segment.get('from'), *guides, segment.get('to')]
            if any(not isinstance(key, str) or key not in anchors for key in ends):
                raise ValueError(f'{name} 引用了不存在的夹点。')
            indices = [anchors[key]['vertex'] for key in ends]
            if any(right <= left for left, right in zip(indices, indices[1:])):
                raise ValueError(f'{name} 的起点、导向点和终点应按中心线顺序排列。')
            if previous is not None and previous != ends[0]:
                raise ValueError(f'{name} 与上一段不连续，请检查起终点或将独立走线定义为另一根线缆。')
            if previous is not None and anchors[previous]['constraint'] in ('sliding', 'free'):
                raise ValueError(f'{name} 的公共端点不能自由或滑动。穿线导向请定义为连续活动段的中间导向点。')
            if any(anchors[key]['constraint'] != ('sliding' if free else 'guide') for key in guides):
                raise ValueError(f'{name} 的中间导向约束与线段类型不匹配。')
            if any(anchors[key]['constraint'] not in (END_TYPES if free else ('clamped',)) for key in (ends[0], ends[-1])):
                raise ValueError(f'{name} 端点约束无效，随动固定段的两端应夹紧。')
            if previous is None:
                start = indices[0]
            previous = ends[-1]
            used.update(ends)
        paths.append((start, indices[-1]))
    if anchors.keys() - used:
        raise ValueError('存在未连接的夹点，请检查绑定。')
    paths.sort()
    if any(right[0] <= left[1] for left, right in zip(paths, paths[1:])):
        raise ValueError('各根线缆必须分别保存独立的中心线顶点区间。')
    if not flexible(model):
        raise ValueError('至少需要一段参与求解的活动线缆。')
    for key in ('parts', 'fixtures'):
        names = set()
        for item in _list(model.setdefault(key, []), key, allow_empty=True):
            name = item.get('name')
            if not isinstance(name, str) or not name or name in names:
                raise ValueError(f'{key} 清单中的部件名为空或重复。')
            names.add(name)
            if key == 'fixtures':
                owner = item.get('anchor_id')
                if owner and (not isinstance(owner, str) or owner not in anchors):
                    raise ValueError(f'夹具 {name} 没有对应的夹点。')
                _number(item.setdefault('exclusion_mm', 0), f'{name} 的排除长度', zero=True)
    return model


def read_model(path):
    try:
        return validate(json.loads(Path(path).read_text(encoding='utf-8-sig')))
    except (json.JSONDecodeError, UnicodeError, TypeError, OverflowError) as error:
        raise ValueError(f'模型清单格式无效。{error}') from error


def load_model(directory):
    manifest = Path(directory) / 'model.json'
    if not manifest.is_file():
        raise ValueError('该模型缺少 model.json。请在 Blender 中重新导出完整模型包。')
    return read_model(manifest)


def configured_model(source, params):
    model = deepcopy(source)
    if params.get('model_id') and params['model_id'] != source['id']:
        raise ValueError('当前模型与已加载的参数不一致，请重新选择模型。')
    lengths = params.get('lengths', {})
    materials = params.get('materials', {})
    constraints = params.get('constraints', {})
    for values, items, label in ((lengths, flexible(model), '活动段'), (materials, model['cables'], '线缆'),
                                 (constraints, model['anchors'], '夹点')):
        if not isinstance(values, dict) or values.keys() - index_by_id(items).keys():
            raise ValueError(f'{label}参数与模型不匹配，请重新检查模型。')
    for anchor in model['anchors']:
        if anchor['id'] in constraints:
            anchor['constraint'] = constraints[anchor['id']]
    bindings = params.get('fixture_bindings', {})
    fixtures = {item['name']: item for item in model['fixtures']}
    if not isinstance(bindings, dict) or bindings.keys() - fixtures.keys():
        raise ValueError('夹具设置与当前模型不匹配，请重新载入。')
    for name, binding in bindings.items():
        if not isinstance(binding, dict) or binding.keys() != {'anchor_id', 'exclusion_mm'}:
            raise ValueError(f'请核对夹具 {name} 的所属夹点和安装排除长度。')
        if binding['anchor_id'] is not None and not isinstance(binding['anchor_id'], str):
            raise ValueError(f'夹具 {name} 的所属夹点应为夹点 ID 或留空。')
        _number(binding['exclusion_mm'], f'{name} 的安装排除长度', zero=True)
        fixtures[name].update(anchor_id=binding['anchor_id'] or None,
                              exclusion_mm=binding['exclusion_mm'] if binding['anchor_id'] else 0.)
    for cable in model['cables']:
        overrides = materials.get(cable['id'], {})
        if not isinstance(overrides, dict) or overrides.keys() - set(MATERIAL):
            raise ValueError(f'{cable["name"]} 的材料字段无效。')
        cable.update(overrides)
        if ((params.get('contact') or params.get('fixture_contact'))
                and isinstance(cable['diameter_mm'], (int, float)) and cable['diameter_mm'] <= .2):
            raise ValueError('启用结构或夹具接触时外径需大于 0.2 mm。')
    for span in flexible(model):
        key = span['id']
        span['length_mm'] = lengths.get(key, span['length_mm'])
    return validate(model)


def safety_gap_mm(folder):
    status = Path(folder) / 'run.json'
    if not status.is_file():
        return 0.
    threshold = json.loads(status.read_text(encoding='utf-8-sig')).get('params', {}).get('safety_gap_mm', 0.)
    if type(threshold) not in (int, float) or not isfinite(threshold) or threshold < 0:
        raise ValueError('安全间隙应为非负有限数值。')
    return float(threshold)


def result_model(folder):
    folder = Path(folder)
    if (folder / 'model.json').is_file():
        return read_model(folder / 'model.json')
    status = folder / 'run.json'
    params = json.loads(status.read_text(encoding='utf-8-sig')).get('params', {}) if status.is_file() else {}
    return configured_model(load_model(folder / 'inputs'), params)


def compatible(left, right):
    def signature(model):
        return [(cable['id'], span['id'], span['type'], span['from'], span['to'], span.get('guides', []))
                for cable in model['cables'] for span in cable['spans']]
    return left['id'] == right['id'] and signature(left) == signature(right)
