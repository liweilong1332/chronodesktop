"""Offline regression checks for the Chrono workbench and its bundled models."""

import argparse
from copy import deepcopy
from html import escape
import json
from pathlib import Path
from shutil import copyfile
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
from solve_chrono import CHRONO_INSTALL, SlidingGuide, chrono_api, np, source_sample, timeline


CASES = {'single': 1, 'triple': 3, 'twin': 2, 'slider': 1}
FIXTURE_METRICS = {'fixture_contact_pairs', 'fixture_contact_penetration_mm', 'fixture_contact_peak_N',
                   'fixture_contact_sum_of_pair_force_N', 'fixture_friction_peak_N'}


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
    return data['spans']


def check_fixture_inputs(params, fixture):
    binding = {'anchor_id': fixture['anchor_id'], 'exclusion_mm': 10.25}
    for invalid in (dict(safety_gap_mm=-1), dict(fixture_kn=0), dict(fixture_mu=float('nan')),
                    dict(fixture_contact=True, fixture_mu=.2, fixture_kt=0, fixture_gt=0),
                    dict(fixture_bindings={'missing': binding}),
                    dict(fixture_bindings={fixture['name']: dict(binding, anchor_id='missing')}),
                    dict(fixture_bindings={fixture['name']: dict(binding, exclusion_mm=-1)})):
        try:
            inspect_model(ANALYSIS, params | invalid)
        except ValueError:
            continue
        raise AssertionError(f'接受了无效夹具设置 {invalid}')


def check_clearance(folder, key, line, packet, run):
    metrics = line['metrics']
    threshold = run['params']['safety_gap_mm']
    for kind, group, prefix in (('structure', 'parts', ''), ('fixture', 'fixtures', 'fixture_')):
        samples, markers = line[prefix + 'clearance'], packet[prefix + 'clearance']
        gap = metrics[f'min_{kind}_gap_mm']
        hits = metrics[prefix + 'interference_frames']
        warnings = metrics[kind + '_warning_frames']
        if not run['params']['clearance'] or not run['model'][group]:
            assert samples is markers is gap is hits is warnings is None, key
            continue
        series = curve(folder, key, prefix + 'gap')
        assert min(series['y']) == gap and series['y'] == [row['value'] for row in samples], key
        if kind == 'fixture':
            assert series['index'] == list(range(len(samples))), key
        assert hits == sum(row['interference'] for row in samples), key
        assert warnings == sum(row['warning'] for row in samples), key
        for sample, marker in zip(samples, markers, strict=True):
            assert sample['interference'] == (sample['crossing'] or sample['value'] < 0), key
            assert sample['warning'] == (not sample['interference'] and sample['value'] < threshold), key
            assert marker['hit'] == sample['interference'] and marker['warning'] == sample['warning'], key
            assert marker['part'] == sample['part'] and marker['gap'] == sample['value'], key
            assert marker['point'] == [value / 1000 for value in sample['point_mm']], key
            assert marker['crossing'] == sample['crossing'], key
            assert marker['surfacePoint'] == [value / 1000 for value in sample['surface_point_mm']], key
            distance = np.linalg.norm(np.subtract(marker['point'], marker['surfacePoint']))
            assert np.isclose((distance - packet['radius']) * 1000, sample['value'], atol=1.e-5), key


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


def check_guide_rebinding():
    """Rebuilding one load must preserve both guides' forces at the old HHT time."""
    ch, fea, dll_handle = chrono_api(CHRONO_INSTALL)
    system = ch.ChSystemSMC()
    system.SetNumThreads(1, 1, 1)
    mesh = fea.ChMesh()
    arc = np.arange(9) * .012
    nodes = []
    for distance in arc:
        frame = ch.ChFramed(ch.ChVector3d(float(distance), 0., 0.), ch.ChQuaterniond(1., 0., 0., 0.))
        nodes.append(fea.ChNodeFEAxyzrot(frame))
        mesh.AddNode(nodes[-1])
    system.Add(mesh)
    guides = []
    for index, dx, dy in ((2, -.0091, .0012), (6, -.0018, .00484)):
        trajectory = np.array([[arc[index], 0., 0.], [arc[index] + dx, dy, 0.]])
        guides.append(SlidingGuide(ch, system, nodes, arc, index, str(index), trajectory, 3000.))

    def check_forces(time_s, expected):
        system.Update(time_s)
        forces = [sum(guide.load.GetQ().GetVectorData(18)[1::6]) for guide in guides]
        np.testing.assert_allclose(forces, expected, atol=1.e-10)

    system.Setup()
    check_forces(.4667, [0., 0.])
    for guide in guides:
        guide.advance(0, 1, 1.)
    assert [guide.index for guide in guides] == [1, 6]
    system.Setup()
    check_forces(.4667, [0., 0.])
    check_forces(.475, [3.6, 14.52])
    print('通过双导向换绑前后载荷时刻检查', flush=True)


def run_case(manager, params):
    job = manager.create(params)
    deadline = time.monotonic() + 180
    while manager.active():
        if time.monotonic() > deadline:
            raise TimeoutError(f'{job["name"]} 求解超时')
        time.sleep(.1)
    return manager.get(job['id'])


def check_guide_failure(manager):
    """A sudden slide past the tracked elements must identify the correct duplicate label."""
    source = ANALYSIS / 'examples' / 'slider'
    moving = manager.root / 'guide-jump'
    moving.mkdir()
    for filename in ('rigid_meshes.npz', 'fixture_meshes.npz'):
        copyfile(source / filename, moving / filename)
    model = read_model(source / 'model.json')
    for point in model['anchors']:
        point['name'] = '导向'
    (moving / 'model.json').write_text(json.dumps(model, ensure_ascii=False), encoding='utf-8')
    with np.load(source / 'kinematics.npz', allow_pickle=False) as archive:
        motion = dict(archive)
    guide = model['anchors'][1]
    vertex = guide['vertex']
    target = motion['paths'][0, vertex + 3]
    motion['anchor_positions'][1:, 1] = target
    motion['anchor_world'][1:, 1, :3, 3] = target
    motion['paths'][1:, vertex] = target
    np.savez(moving / 'kinematics.npz', **motion)
    failed = run_case(manager, dict(input_dir=str(moving), elements=36, refinements=1, until=10.5,
                                    contact=False, clearance=False))
    assert failed['status'] == 'failed'
    saved = json.loads((Path(failed['folder']) / 'run.json').read_text(encoding='utf-8'))
    assert saved['message'] == failed['message']
    label = display_names(model)['anchors'][guide['id']]
    assert guide['id'] in label and f'滑动导向超出可追踪区间（{label}）。第 1 轮 F10.5' in saved['message'], saved['message']
    print('通过重名导向越界定位与失败归档检查', flush=True)


def check_step_timing(manager):
    """A moving plate cannot touch a node until the beginning of the next step."""
    source = ANALYSIS / 'examples' / 'single'
    moving = manager.root / 'moving-plate'
    moving.mkdir()
    for filename in ('model.json', 'rigid_meshes.npz', 'fixture_meshes.npz'):
        copyfile(source / filename, moving / filename)
    with np.load(source / 'kinematics.npz', allow_pickle=False) as archive:
        motion = dict(archive)
    motion['part_world'][1:, 0, 2, 3] = -.006
    np.savez(moving / 'kinematics.npz', **motion)
    params = dict(input_dir=str(moving), elements=12, refinements=1, contact=True, clearance=False, until=11)
    run = run_case(manager, params)
    assert run['status'] == 'complete', run['message']
    with np.load(manager.result_folder(run['id']) / 'single_0_span.npz', allow_pickle=False) as result:
        columns = dict(zip(result['metric_names'], result['metrics'].T))
        pairs = columns['rigid_contact_pairs']
        assert pairs[0] == pairs[1] == 0 and pairs[2] > 0, pairs
        first_iterations = int(columns['step_iterations'][1])
    assert first_iterations > 1
    with np.load(source / 'kinematics.npz', allow_pickle=False) as archive:
        motion['part_world'][2:] = archive['part_world'][2:]
    np.savez(moving / 'kinematics.npz', **motion)
    refined = run_case(manager, dict(params, refinements=5, penetration_limit_mm=.5, until=12))
    assert refined['status'] == 'complete', refined['message']
    with np.load(manager.result_folder(refined['id']) / 'single_0_span.npz', allow_pickle=False) as result:
        steps = result['step_contact_metrics']
        names = result['step_contact_names'].tolist()
        assert len(steps) == (len(result['metric_frames']) - 1) * 5 + 1
        columns = dict(zip(result['metric_names'], result['metrics'].T))
        assert all(np.array_equal(steps[::5, index], columns[name]) for index, name in enumerate(names))
        penetration = steps[:, names.index('rigid_contact_penetration_mm')]
        assert max(columns['rigid_contact_penetration_mm']) == 0 < .5 < max(penetration)
        assert np.any(np.diff(penetration)[np.arange(1, len(steps)) % 5 != 0] != 0), penetration
        channel = refined['quality']['channels'][0]
        assert channel['exceeded'] and channel['penetration']['value'] == max(penetration)
        assert channel['penetration']['step'] == penetration.argmax()
        assert np.isclose(channel['penetration']['frame'], 10 + (penetration.argmax()-1) / 10)
    exact = run_case(manager, dict(params, until=10.5, max_iters=first_iterations))
    assert exact['status'] == 'complete', exact['message']
    failed = run_case(manager, dict(params, until=10.5, max_iters=1))
    assert failed['status'] == 'failed'
    saved = json.loads((Path(failed['folder']) / 'run.json').read_text(encoding='utf-8'))
    assert saved['message'] == failed['message']
    assert all(term in saved['message'] for term in ('HHT 未收敛', '第 1 轮 F10.5', 't=0.016667 s', '步长', '积分细分'))
    motion['reference_frames'] = [10, 12]
    clock = timeline(motion, 2, 2, 22)
    last_tick = 2 * (len(motion['frames']) - 1)
    assert source_sample(motion, clock, last_tick) == (22, 1)
    assert source_sample(motion, clock, last_tick + 1) == (12.25, 2)
    print('通过随动接触时刻、HHT 收敛判定及跨轮源帧检查', flush=True)


def check_solve(manager, params, model):
    first = model['motion']['start_frame']
    last = min(first + 4, model['motion']['end_frame'])
    coupled = len(model['cables']) > 1
    run = run_case(manager, dict(params, model_id=model['id'], cycles=1, until=last, elements=36 if coupled else 18,
                                 mode='coupled' if coupled else 'independent', contact=not coupled))
    if run['status'] != 'complete':
        raise RuntimeError(f'{model["id"]} {run["message"]}\n' + '\n'.join(run['logs'][-12:]))
    folder = manager.result_folder(run['id'])
    assert read_model(folder / 'model.json') == run['model'] == model
    assert input_digest(folder / 'inputs') == run['input_digest']
    if params.get('fixture_contact'):
        assert all(run['params'][name] == params[name] for name in params), model['id']
        assert read_model(folder / 'inputs/model.json')['fixtures'] != model['fixtures']
        for fixture in model['fixtures']:
            binding = params['fixture_bindings'].get(fixture['name'])
            if binding:
                assert all(fixture[name] == value for name, value in binding.items())
    check_draft(run)
    result = analysis(folder)
    timeline = [[1, frame] for frame in range(first, last + 1)]
    assert [[pose['cycle'], pose['frame']] for pose in result['frames']] == timeline
    packet = check_packet(viewer_data(folder), model, timeline)
    report = render_report(run, result)
    assert f'首帧 F{first}' in report and '线间接触' in report
    assert '最终档 · 逐步接触' in report and '每段梁单元设定' in report
    assert ('线间接触按步初有限线段计算' in report) == (run['params']['mode'] == 'coupled' and len(flexible(model)) > 1)
    assert all(escape(item['name']) in report for item in model['fixtures'])
    assert ('夹具净空时程' in report) == (params['clearance'] and bool(model['fixtures']))
    if params.get('fixture_contact'):
        assert '夹具单对摩擦力峰值' in report and 'μ 0.12' in report
        unbound = model['fixtures'][0]['anchor_id'] is None
        assert ('未关联' if unbound else '10.25') in report
        first_line = result[flexible(model)[0]['id']]
        if unbound:
            peaks = {item['key']: item['value'] for item in first_line['diagnostics']}
            assert 0 < peaks['fixture_friction_peak_N'] <= peaks['fixture_contact_peak_N']
        if params['clearance']:
            events = first_line['fixture_intervals' if unbound else 'fixture_warning_intervals']
            assert len(events) == 1 and (events[0]['start'], events[0]['end']) == (first, last)
    labels = display_names(model)['spans']
    for segment in flexible(model):
        key = segment['id']
        summary = result[key]
        assert escape(labels[key]) in report and summary['metrics'] == run['metrics'][key], key
        assert min(curve(folder, key, 'radius')['y']) == summary['metrics']['min_radius_mm'], key
        assert len(curve(folder, key, 'arc_fx')['y']) == 3 * run['params']['elements'], key
        check_clearance(folder, key, summary, packet[key], run)
        diagnostics = {item['key']: item['value'] for item in summary['diagnostics']}
        assert ('cable_contact_peak_N' in diagnostics) == coupled, key
        fixture_metrics = FIXTURE_METRICS & diagnostics.keys()
        assert fixture_metrics == (FIXTURE_METRICS if params.get('fixture_contact') else set()), key
        for metric in fixture_metrics:
            assert max(curve(folder, key, metric)['y']) == diagnostics[metric], key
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
        if case in ('single', 'twin'):
            fixture = read_model(Path(params['input_dir']) / 'model.json')['fixtures'][0]
            if case == 'single':
                check_fixture_inputs(params, fixture)
                binding = dict(anchor_id=fixture['anchor_id'], exclusion_mm=10.25)
            else:
                binding = dict(anchor_id=None, exclusion_mm=0.)
            params.update(fixture_contact=True, fixture_kn=40., fixture_mu=.12, safety_gap_mm=2.,
                          fixture_bindings={fixture['name']: binding})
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
        check_guide_rebinding()
        with TemporaryDirectory(prefix='chrono-verify-') as directory:
            manager = RunManager(ANALYSIS, BLENDER if args.clearance else None, runs_directory=Path(directory))
            try:
                check_step_timing(manager)
                check_guide_failure(manager)
                for params, model in cases:
                    check_solve(manager, params, model)
            finally:
                manager.shutdown()


if __name__ == '__main__':
    main()
