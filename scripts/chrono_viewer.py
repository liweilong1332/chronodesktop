"""Read only saved Chrono poses. The viewer packet starts with a little-endian
uint32 JSON byte count, padded UTF-8 JSON, then packed 32-bit arrays. Each array
is addressed by its offset in 32-bit words relative to the payload and its length.
Distances are metres unless the key carries a unit. Matrices are column-major.
"""

import io
import json
from math import isfinite
from pathlib import Path
import struct
from zipfile import BadZipFile

from chrono_analysis import clearance_samples
from chrono_topology import flexible, path_slice, result_model, safety_gap_mm
from view_chrono_vsg import np


class Packet:
    def __init__(self):
        self.stream = io.BytesIO()

    def array(self, values, dtype='<f4'):
        offset = self.stream.tell() // 4
        data = np.ascontiguousarray(values, dtype=dtype)
        if not np.isfinite(data).all():
            raise ValueError('三维结果含有无效坐标或非有限数值。')
        self.stream.write(data.data)
        return offset, data.size

    def finish(self, metadata):
        header = json.dumps(metadata, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
        header += b' ' * (-len(header) % 4)
        return b''.join((struct.pack('<I', len(header)), header, self.stream.getbuffer()))


def _clearance(path, poses, kind, threshold):
    samples = clearance_samples(path, poses, kind, threshold)
    if not samples:
        return None
    return [dict(gap=sample['value'], part=sample['part'] or sample['parts'], hit=sample['interference'],
                 warning=sample['warning'], crossing=sample['crossing'],
                 point=[value / 1000 for value in sample['point_mm']] if sample['point_mm'] else None,
                 surfacePoint=[value / 1000 for value in sample['surface_point_mm']] if sample['surface_point_mm'] else None)
            if sample else None for sample in samples]


def _line(packet, curves, diameter, count):
    if (curves.ndim != 3 or curves.shape[0] != count or curves.shape[1] < 2 or curves.shape[2] != 3
            or not isfinite(diameter) or diameter <= 0):
        raise ValueError('线缆中心线或直径无效。')
    return {'points': packet.array(curves), 'count': curves.shape[1], 'radius': diameter / 2}


def _load_span(packet, folder, name, timeline, peaks, threshold):
    with np.load(folder / f'{name}.npz', allow_pickle=False) as archive:
        cycles, frames = archive['cycle'], archive['frames']
        if (archive['span'].item() != name or cycles.ndim != 1 or not len(cycles) or frames.shape != cycles.shape
                or not np.isfinite(cycles).all() or not np.isfinite(frames).all()
                or np.any(cycles != np.rint(cycles)) or np.any(frames != np.rint(frames))):
            raise ValueError(f'{name} 的线段或已保存帧无效。')
        poses = list(zip(cycles.astype(int).tolist(), frames.astype(int).tolist()))
        if not timeline:
            timeline.extend(poses)
        if timeline != poses or len(set(poses)) != len(poses):
            raise ValueError('活动段的回放轮次或帧号不匹配。')
        span = _line(packet, archive['centerline'], float(archive['diameter_m'].item()), len(timeline))
        path = folder / 'clearance' / f'{name}.csv'
        saved = [dict(cycle=cycle, frame=frame, time_s=float(time))
                 for (cycle, frame), time in zip(timeline, archive['times_s'], strict=True)]
        for kind, key, label in (('structure', 'clearance', '结构'), ('fixture', 'fixture_clearance', '夹具')):
            try:
                span[key] = _clearance(path, saved, kind, threshold)
            except (OSError, ValueError, TypeError, KeyError, OverflowError):
                span['warning'] = span.get('warning', '') + f'{name} 未能匹配{label}净空记录。'
        if 'section_wrenches' not in archive:
            return span
        loads = archive['section_wrenches']
        if (loads.ndim != 4 or loads.shape[0] != len(timeline) or loads.shape[2:] != (3, 6)
                or not loads.shape[1] or (span['count'] - 1) % loads.shape[1]):
            raise ValueError(f'{name} 截面数据和中心线不匹配。')
        span['wrenches'] = packet.array(loads)
        span['elements'] = loads.shape[1]
        metadata = json.loads(archive['meta_json'].item())
        for key, field in [('ea', 'EA_N'), ('ei', 'EI_N_m2'), ('gj', 'GJ_N_m2')]:
            value = metadata.get(field)
            span[key] = value if value and isfinite(value) and value > 0 else None
        if 'element_reference_arclength_m' in archive:
            arc = archive['element_reference_arclength_m']
            if arc.shape == (loads.shape[1] + 1,) and np.all(np.diff(arc) > 0):
                span['arc'] = packet.array(arc)
        for key, index in [('fx', 0), ('mz', 5)]:
            peaks[key] = max(peaks[key], float(np.abs(loads[..., index]).max()))
        return span


def _load_assembly(packet, inputs, timeline, model, spans, *, preview=False):
    parts = []
    with np.load(inputs / 'kinematics.npz', allow_pickle=False) as motion:
        source = motion['frames']
        frames = [frame for cycle, frame in timeline]
        indices = np.searchsorted(source, frames)
        if np.any(indices >= len(source)) or not np.array_equal(source[indices], frames):
            raise ValueError('算例运动输入缺少对应的回放帧。')
        paths = motion['paths'][indices]
        positions = motion['anchor_positions'][indices]
        anchors = {item['id']: packet.array(positions[:, column]) for column, item in enumerate(model['anchors'])}
        for cable in model['cables']:
            for segment in cable['spans']:
                if preview or segment['type'] == 'fixed':
                    line = paths[:, path_slice(model, segment)]
                    spans[segment['id']] = _line(packet, line, cable['diameter_mm'] / 1000, len(frames))
                spans[segment['id']].update(type=segment['type'], name=segment['name'], cable_id=cable['id'])
        for kind, path in [('part', 'rigid_meshes.npz'), ('fixture', 'fixture_meshes.npz')]:
            poses = motion[f'{kind}_world'][indices]
            names = motion[f'{kind}_names']
            with np.load(inputs / path, allow_pickle=False) as meshes:
                if (not np.array_equal(names, meshes[f'{kind}_names'])
                        or poses.shape != (len(frames), len(names), 4, 4)):
                    raise ValueError(f'{path} 与装配运动不一致。')
                for index, name in enumerate(names):
                    vertices = meshes[f'vertices_{index}']
                    faces = meshes[f'triangles_{index}']
                    if (vertices.ndim != 2 or vertices.shape[1] != 3 or faces.ndim != 2 or faces.shape[1] != 3
                            or not faces.size or faces.dtype.kind not in 'iu' or faces.min() < 0
                            or faces.max() >= len(vertices)):
                        raise ValueError(f'{name} 的三角网格无效。')
                    parts.append({'name': str(name), 'kind': kind, 'vertices': packet.array(vertices),
                                  'faces': packet.array(faces, '<u4'),
                                  'poses': packet.array(poses[:, index].transpose(0, 2, 1))})
    return parts, anchors


def preview_data(directory, model):
    packet = Packet()
    spans = {}
    timeline = [(1, model['motion']['start_frame'])]
    parts, anchors = _load_assembly(packet, directory, timeline, model, spans, preview=True)
    return packet.finish(dict(version=1, timeline=timeline, parts=parts, spans=spans, model=model,
                              anchors=anchors, peaks={'fx': 0., 'mz': 0.}))


def viewer_data(folder: Path) -> bytes:
    """Serialize the immutable results once per viewer load, without a per-frame API."""
    packet = Packet()
    timeline, peaks = [], {'fx': 0., 'mz': 0.}
    try:
        model = result_model(folder)
        threshold = safety_gap_mm(folder)
        spans = {item['id']: _load_span(packet, folder, item['id'], timeline, peaks, threshold) for item in flexible(model)}
        parts, anchors = _load_assembly(packet, folder / 'inputs', timeline, model, spans)
        return packet.finish(dict(version=1, timeline=timeline, parts=parts, spans=spans, model=model,
                                  anchors=anchors, peaks=peaks))
    except (OSError, KeyError, TypeError, IndexError, ValueError, BadZipFile, EOFError) as error:
        raise ValueError(f'无法读取三维回放数据。{error}') from error
