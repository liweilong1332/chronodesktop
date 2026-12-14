"""Local model selection and checks shared with the Chrono solver."""

import ctypes
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4
from zipfile import BadZipFile

from chrono_quality import mesh_elements
from chrono_runs import (INPUT_FILES, SOURCE_TOLERANCE, input_digest, input_directory, normalized_parameters,
                         validate_display_geometry, validate_source_timeline)
from chrono_topology import configured_model, flexible, load_model, read_model
from view_chrono_vsg import np


_picker = Lock()


def choose_input_directory():
    if os.name != 'nt':
        raise ValueError('请直接填写本机模型目录。')
    if not _picker.acquire(blocking=False):
        raise ValueError('请先完成已打开的文件夹选择。')
    try:
        class BrowseInfo(ctypes.Structure):
            _fields_ = [('owner', ctypes.c_void_p), ('root', ctypes.c_void_p),
                        ('display', ctypes.c_wchar_p), ('title', ctypes.c_wchar_p),
                        ('flags', ctypes.c_uint), ('callback', ctypes.c_void_p),
                        ('param', ctypes.c_ssize_t), ('image', ctypes.c_int)]

        shell, ole = ctypes.windll.shell32, ctypes.windll.ole32
        shell.SHBrowseForFolderW.restype = ctypes.c_void_p
        if ole.CoInitializeEx(None, 2) < 0:
            raise ValueError('无法启动文件夹选择器，请直接填写完整路径。')
        try:
            display = ctypes.create_unicode_buffer(260)
            info = BrowseInfo(display=ctypes.cast(display, ctypes.c_wchar_p),
                              title='选择包含 model.json、运动和两组网格的 Chrono 输入文件夹', flags=0x51)
            item = shell.SHBrowseForFolderW(ctypes.byref(info))
            if not item:
                return None
            try:
                path = ctypes.create_unicode_buffer(260)
                if not shell.SHGetPathFromIDListW(ctypes.c_void_p(item), path):
                    raise ValueError('无法读取选定的目录，请直接填写完整路径。')
                return path.value
            finally:
                ole.CoTaskMemFree(ctypes.c_void_p(item))
        finally:
            ole.CoUninitialize()
    finally:
        _picker.release()


def inspect_model(base, settings):
    params = normalized_parameters(settings)
    folder = input_directory(base, params, inspect_only=True)
    try:
        digest = input_digest(folder, params['expected_digest'])
        original = load_model(folder)
        if params['until'] is None:
            params['until'] = original['motion']['end_frame']
        model = configured_model(original, params)
        reference = validate_source_timeline(folder / INPUT_FILES[0], params, model)
        validate_display_geometry(folder, reference, model)
        planned_elements = mesh_elements(folder / INPUT_FILES[0], model, params)
        if planned_elements != params['elements']:
            validate_source_timeline(folder / INPUT_FILES[0], dict(params, elements=planned_elements), model)
        with np.load(folder / INPUT_FILES[0], allow_pickle=False) as motion:
            frames, times = motion['frames'], motion['times_s']
            positions = motion['anchor_positions']
            count = int(np.searchsorted(frames, params['until'] + SOURCE_TOLERANCE, side='right'))
            distances = {}
            ids = {point['id']: index for index, point in enumerate(model['anchors'])}
            for span in flexible(model):
                ends = [ids[span[key]] for key in ('from', 'to')]
                lengths = np.linalg.norm(positions[:count, ends[1]] - positions[:count, ends[0]], axis=1) * 1000
                peak = int(lengths.argmax())
                distances[span['id']] = {'mm': float(lengths[peak]), 'frame': float(frames[peak])}
            sample_interval = float(times[1] - times[0])
            fps = float(frames[1] - frames[0]) / sample_interval
            subframes = round(1 / float(frames[1] - frames[0]))
            rate = params['refinements'] / sample_interval
            parts, fixtures = len(motion['part_names']), len(motion['fixture_names'])
    except (KeyError, IndexError, TypeError, BadZipFile, EOFError) as exc:
        raise ValueError(f'运动输入或几何数据不完整，{exc}') from exc
    return dict(folder=str(folder), digest=digest, first=float(frames[0]),
                last=float(frames[-1]), checked_until=float(frames[count - 1]),
                rate=rate, fps=fps, subframes_per_frame=subframes, parts=parts, fixtures=fixtures,
                planned_elements=planned_elements, distances=distances, model=model)


def draft_source(base, run):
    params = run['params']
    archive = Path(run['folder']) / 'inputs'
    expected = run.get('input_digest')
    if not expected and run['status'] == 'complete':
        try:
            expected = input_digest(archive)
        except OSError as error:
            raise ValueError('旧算例缺少完整的输入快照。请在「模型与夹点」选择模型并核对运动。') from error
    settings = dict(input_dir=params.get('input_dir', ''), expected_digest=expected or '')
    archived = False
    try:
        checked = inspect_model(base, settings)
    except (ValueError, OSError):
        if not expected:
            raise
        settings['input_dir'] = str(archive)
        try:
            checked = inspect_model(base, settings)
        except (ValueError, OSError) as error:
            raise ValueError('原输入和算例快照均无法通过核对。请检查模型包或重新导入。') from error
        archived = True
    return dict(input_dir=settings['input_dir'], archived=archived, digest=checked['digest'],
                rate=checked['rate'], fps=checked['fps'],
                subframes_per_frame=checked['subframes_per_frame'])


def list_models(base, library):
    models = []
    for kind, root in (('example', base / 'examples'), ('saved', library)):
        for manifest in sorted(root.glob('*/model.json')):
            if manifest.parent.name.startswith('.'):
                continue
            try:
                model = read_model(manifest)
            except (OSError, ValueError):
                continue
            models.append(dict(id=model['id'], name=model['name'], input_dir=str(manifest.parent), kind=kind))
    return models


def save_model(base, library, arguments):
    name = arguments.get('name')
    if not isinstance(name, str) or not name.strip() or not name.isprintable():
        raise ValueError('请填写单行模型名称。')
    params = arguments.get('params', {})
    if not isinstance(params, dict):
        raise ValueError('模型参数应为对象。')
    settings = dict(input_dir=arguments.get('input_dir', ''), expected_digest=params.get('expected_digest', ''))
    checked = inspect_model(base, settings)
    source = Path(checked['folder'])
    if arguments.get('source_id') and checked['model']['id'] != arguments['source_id']:
        raise ValueError('所选模型已变更，请重新载入。')
    model = configured_model(checked['model'], params)
    model.update(id=uuid4().hex, name=name.strip())
    library.mkdir(parents=True, exist_ok=True)
    destination = library / model['id']
    with TemporaryDirectory(dir=library, prefix='.import-') as scratch:
        staging = Path(scratch) / 'model'
        staging.mkdir()
        for filename in INPUT_FILES:
            copyfile(source / filename, staging / filename)
        (staging / 'model.json').write_text(json.dumps(model, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
        inspect_model(base, {'input_dir': str(staging)})
        staging.rename(destination)
    return dict(id=model['id'], name=model['name'], input_dir=str(destination), kind='saved')
