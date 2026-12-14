"""Offline regression checks for the Chrono workbench and its bundled models."""

import argparse
from copy import deepcopy
from html import escape
import json
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chrono_analysis import analysis, curve
from chrono_model import draft_source, inspect_model, list_models
from chrono_report import render_report
from chrono_runs import RunManager, input_digest
from chrono_topology import compatible, display_names, flexible, index_by_id, read_model, spans, validate
from chrono_viewer import preview_data, viewer_data
from chrono_workbench import ANALYSIS, BLENDER, configuration


CASES = {'single': 1, 'triple': 3, 'twin': 2, 'slider': 1}


def check_packet(packet, model, timeline):
    end = 4 + struct.unpack_from('<I', packet)[0]
    data = json.loads(packet[4:end])
    assert data['model'] == model and data['timeline'] == timeline, model['id']
    assert data['anchors'].keys() == index_by_id(model['anchors']).keys()
    assert data['spans'].keys() == index_by_id(spans(model)).keys()
    assert len(data['parts']) == len(model['parts']) + len(model['fixtures'])
    for key, line in data['spans'].items():
        offset, size = line['points']
        assert size == 3 * line['count'] * len(timeline) and end + 4 * (offset + size) <= len(packet), key


def check_names(original):
    model = deepcopy(original)
    for segment in flexible(model):
        segment['name'] = '活动弯'
    for point in model['anchors']:
        point['name'] = '夹点'
    validate(model)
    assert compatible(original, model)
    names = display_names(model)
    for cable in model['cables']:
        assert names['spans'][cable['spans'][0]['id']] == f'{cable["name"]} · 活动弯'
    assert all(label.endswith(key) for key, label in names['anchors'].items())
    flexible(model)[0]['to'] = 'missing_anchor'
    assert not compatible(original, model)
    try:
        validate(model)
    except ValueError:
        return
    raise AssertionError('模型接受了不存在的夹点')


def check_draft(run):
    checked = draft_source(ANALYSIS, run)
    assert not checked['archived'] and checked['digest'] == run['input_digest']
    assert abs(checked['fps'] - 30) < 1.e-6 and checked['subframes_per_frame'] == 2
    changed = deepcopy(run)
    changed['params']['input_dir'] = str(Path(run['folder']) / 'moved')
    checked = draft_source(ANALYSIS, changed)
    assert checked['archived'] and checked['digest'] == run['input_digest']
    assert Path(checked['input_dir']) == Path(run['folder']) / 'inputs'
    try:
        inspect_model(ANALYSIS, dict(run['params'], expected_digest='0' * 64))
    except ValueError as error:
        assert '载入后发生变化' in str(error)
        return
    raise AssertionError('载入后发生变更的输入未被拦截')


def check_solve(manager, params, model):
    first = model['motion']['start_frame']
    last = min(first + 4, model['motion']['end_frame'])
    coupled = len(model['cables']) > 1
    job = manager.create(dict(params, model_id=model['id'], cycles=1, until=last, elements=18,
                              mode='coupled' if coupled else 'independent', contact=not coupled))
    deadline = time.monotonic() + 180
    while manager.active():
        if time.monotonic() > deadline:
            raise TimeoutError(f'{model["id"]} 求解超时')
        time.sleep(.1)
    run = manager.get(job['id'])
    if run['status'] != 'complete':
        raise RuntimeError(f'{model["id"]} {run["message"]}\n' + '\n'.join(run['logs'][-12:]))
    folder = manager.result_folder(job['id'])
    assert read_model(folder / 'model.json') == run['model'] == model
    assert input_digest(folder / 'inputs') == run['input_digest']
    check_draft(run)
    result = analysis(folder)
    timeline = [[1, frame] for frame in range(first, last + 1)]
    assert [[pose['cycle'], pose['frame']] for pose in result['frames']] == timeline
    check_packet(viewer_data(folder), model, timeline)
    report = render_report(run, result)
    assert f'首帧 F{first}' in report and '线间接触' in report
    labels = display_names(model)['spans']
    for segment in flexible(model):
        key = segment['id']
        summary = result[key]
        assert escape(labels[key]) in report and summary['metrics'] == run['metrics'][key], key
        assert min(curve(folder, key, 'radius')['y']) == summary['metrics']['min_radius_mm'], key
        assert len(curve(folder, key, 'arc_fx')['y']) == 3 * run['params']['elements'], key
        gap = summary['metrics']['min_structure_gap_mm']
        if params['clearance'] and model['parts']:
            assert min(curve(folder, key, 'gap')['y']) == gap, key
        else:
            assert gap is None and summary['metrics']['interference_frames'] is None, key
        diagnostics = {item['key']: item['value'] for item in summary['diagnostics']}
        assert ('cable_contact_peak_N' in diagnostics) == coupled, key
        for guide in segment['guides']:
            metric = f'guide_{guide}_error_mm'
            assert max(curve(folder, key, metric)['y']) == diagnostics[metric], key
    print(f'通过短算与归档检查  {model["name"]}  F{first}–F{last}', flush=True)


def main():
    parser = argparse.ArgumentParser(description='离线检查四个示例的模型清单、首帧预览及连接关系。')
    parser.add_argument('--solve', action='store_true', help='在临时目录中逐个短算并检查结果')
    parser.add_argument('--clearance', action='store_true', help='短算时调用 Blender 检查净空，需同时指定 --solve')
    args = parser.parse_args()
    if not __debug__:
        parser.error('请关闭 Python 优化模式以启用回归断言')
    if args.clearance and not args.solve:
        parser.error('--clearance 需同时指定 --solve')
    if args.clearance and not BLENDER.is_file():
        parser.error(f'未找到 Blender，无法检查净空。{BLENDER}')
    config = configuration(ANALYSIS, None)
    assert inspect_model(ANALYSIS, config['defaults'])['model'] == config['model']
    assert Path(config['defaults']['input_dir']) == ANALYSIS / 'examples' / 'triple'
    with TemporaryDirectory(prefix='chrono-library-') as directory:
        library = Path(directory)
        models = list_models(ANALYSIS, library)
        assert {Path(item['input_dir']).name for item in models} == CASES.keys()
        assert all(item['kind'] == 'example' for item in models)
    cases = []
    for case, count in CASES.items():
        params = dict(input_dir=str(ANALYSIS / 'examples' / case), clearance=args.clearance)
        checked = inspect_model(ANALYSIS, params)
        model = checked['model']
        assert checked['checked_until'] == model['motion']['end_frame'], case
        assert len(flexible(model)) == count and checked['distances'].keys() == index_by_id(flexible(model)).keys(), case
        check_packet(preview_data(Path(checked['folder']), model), model, [[1, model['motion']['start_frame']]])
        if case == 'twin':
            check_names(model)
        cases.append((params, model))
        print(f'通过预检与预览  {model["name"]}  {count} 个活动段', flush=True)
    if args.solve:
        with TemporaryDirectory(prefix='chrono-verify-') as directory:
            manager = RunManager(ANALYSIS, BLENDER if args.clearance else None, runs_directory=Path(directory))
            try:
                for params, model in cases:
                    check_solve(manager, params, model)
            finally:
                manager.shutdown()


if __name__ == '__main__':
    main()
