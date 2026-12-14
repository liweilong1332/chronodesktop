"""Optional Chrono detail tables and a ParaView time series for an active span."""

import argparse
from contextlib import ExitStack
import csv
import json
from math import isfinite
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
from zipfile import BadZipFile


DEFAULT_SECTION_ETA = (-1., 0., 1.)
SAMPLE_COLUMNS = ('integration_step', 'time_s', 'source_frame', 'cycle')
NODE_COLUMNS = SAMPLE_COLUMNS + (
    'node_id', 'x_world_m', 'y_world_m', 'z_world_m',
    'vx_world_m_s', 'vy_world_m_s', 'vz_world_m_s',
)
ELEMENT_COLUMNS = SAMPLE_COLUMNS + (
    'element_id', 'eta', 'fx_local_N', 'fy_local_N', 'fz_local_N',
    'mx_local_Nm', 'my_local_Nm', 'mz_local_Nm', 'axial_strain_elastic',
    'twist_rate_elastic_rad_m', 'curvature_y_elastic_1_m', 'curvature_z_elastic_1_m',
)


def parse_section_eta(text: str) -> tuple[float, ...]:
    """Read an ordered, nonempty list of distinct local section stations."""
    if not isinstance(text, str):
        raise ValueError('截面位置 η 应使用逗号分隔的数值。')
    try:
        values = tuple(float(token.strip()) for token in text.replace('，', ',').split(','))
    except ValueError as error:
        raise ValueError('截面位置 η 应使用逗号分隔的数值，例如 -1,0,1。') from error
    if not all(isfinite(value) and -1. <= value <= 1. for value in values):
        raise ValueError('截面位置 η 必须为 −1 到 +1 之间的有限数值。')
    if len(values) != len(set(values)):
        raise ValueError('截面位置 η 不能重复。')
    return values


def circular_section_rigidities(beam):
    section = beam.GetSection()
    # The diagonal law applies to this model's centered, unrotated circular section.
    if any((section.GetSectionRotation(), section.GetCentroidY(), section.GetCentroidZ(),
            section.GetShearCenterY(), section.GetShearCenterZ())):
        raise ValueError('弹性应变导出要求梁截面居中且截面轴无附加旋转。')
    values = (section.GetAxialRigidity(), section.GetTorsionRigidityX(),
              section.GetBendingRigidityY(), section.GetBendingRigidityZ())
    if not all(isfinite(value) and value > 0. for value in values):
        raise ValueError('弹性应变导出需要有效的轴向、扭转和弯曲刚度。')
    return values


class DetailWriter:
    """Stream selected samples in SI units while the solver state is available."""

    def __init__(self, output_dir, *, nodes: bool, elements: bool, etas=DEFAULT_SECTION_ETA):
        self.directory = Path(output_dir)
        self.etas = tuple(etas)
        self.emit_nodes = nodes
        self.emit_elements = elements
        self._files = ExitStack()
        self._nodes = None
        self._elements = None
        self._rigidities = None
        self._section_vectors = None

    def __enter__(self):
        if not (self.emit_nodes or self.emit_elements):
            return self
        tables = ((self.emit_nodes, 'nodes.csv'), (self.emit_elements, 'elements.csv'))
        for enabled, name in tables:
            if enabled and (self.directory / name).exists():
                raise FileExistsError(f'明细导出文件已存在，请另选目录：{self.directory / name}')
        self.directory.mkdir(parents=True, exist_ok=True)
        with ExitStack() as files:
            if self.emit_nodes:
                self._nodes = self._open_tables(files, 'nodes.csv', NODE_COLUMNS)
            if self.emit_elements:
                self._elements = self._open_tables(files, 'elements.csv', ELEMENT_COLUMNS)
            self._files = files.pop_all()
        return self

    def _open_tables(self, files, name, header):
        stream = files.enter_context((self.directory / name).open('x', encoding='utf-8-sig', newline=''))
        writer = csv.writer(stream)
        writer.writerow(header)
        return writer

    def __exit__(self, *exc):
        return self._files.__exit__(*exc)

    def record_nodes(self, tick, time_s, source_frame, cycle, nodes, origin):
        if self._nodes is None:
            return
        ox, oy, oz = origin
        sample = (tick, time_s, source_frame, cycle)
        for node_id, node in enumerate(nodes):
            point, velocity = node.GetPos(), node.GetPosDt()
            self._nodes.writerow((*sample, node_id, point.x + ox, point.y + oy, point.z + oz,
                                  velocity.x, velocity.y, velocity.z))

    def record_elements(self, tick, time_s, source_frame, cycle, beams):
        if self._elements is None:
            return
        if self._section_vectors is None:
            from pychrono import ChVector3d

            self._section_vectors = ChVector3d(), ChVector3d()
            self._rigidities = [circular_section_rigidities(beam) for beam in beams]
        force, torque = self._section_vectors
        sample = (tick, time_s, source_frame, cycle)
        for element_id, (beam, stiffness) in enumerate(zip(beams, self._rigidities, strict=True)):
            ea, gj, eiy, eiz = stiffness
            for eta in self.etas:
                beam.EvaluateSectionForceTorque(eta, force, torque)
                # Euler EvaluateSectionStrain is a no-op in this Chrono build.
                # Recover the centered elastic measures from its section law.
                self._elements.writerow((*sample, element_id, eta, force.x, force.y, force.z,
                                         torque.x, torque.y, torque.z, force.x / ea, torque.x / gj,
                                         torque.y / eiy, torque.z / eiz))


def _write_data_array(parent, np, field, values, vtk_type='Float64', *, components=1, tuples=None):
    attributes = {'type': vtk_type, 'Name': field, 'format': 'ascii'}
    if components != 1:
        attributes['NumberOfComponents'] = str(components)
    if tuples is not None:
        attributes['NumberOfTuples'] = str(tuples)
    array = ET.SubElement(parent, 'DataArray', attributes)
    flat = np.asarray(values).ravel()
    array.text = ' '.join(map(str, flat))


def _write_vtu(path, np, positions, time_s, frame, cycle, cell_fields):
    point_count = len(positions)
    element_count = point_count - 1
    root = ET.Element('VTKFile', type='UnstructuredGrid', version='0.1', byte_order='LittleEndian')
    grid = ET.SubElement(root, 'UnstructuredGrid')
    metadata = ET.SubElement(grid, 'FieldData')
    _write_data_array(metadata, np, 'time_s', [time_s], tuples=1)
    _write_data_array(metadata, np, 'source_frame', [frame], tuples=1)
    _write_data_array(metadata, np, 'cycle', [cycle], 'Int64', tuples=1)
    piece = ET.SubElement(grid, 'Piece', NumberOfPoints=str(point_count), NumberOfCells=str(element_count))

    points = ET.SubElement(piece, 'PointData')
    _write_data_array(points, np, 'node_id', np.arange(point_count), 'Int64')
    cell_data = ET.SubElement(piece, 'CellData')
    element_ids = np.arange(element_count)
    _write_data_array(cell_data, np, 'element_id', element_ids, 'Int64')
    for name, values in cell_fields.items():
        components = values.shape[1] if values.ndim == 2 else 1
        _write_data_array(cell_data, np, name, values, components=components)

    geometry = ET.SubElement(piece, 'Points')
    _write_data_array(geometry, np, 'position_world_m', positions, components=3)
    cells = ET.SubElement(piece, 'Cells')
    _write_data_array(cells, np, 'connectivity', np.column_stack((element_ids, element_ids + 1)), 'Int64')
    _write_data_array(cells, np, 'offsets', 2 * (element_ids + 1), 'Int64')
    _write_data_array(cells, np, 'types', np.full(element_count, 3), 'UInt8')  # VTK_LINE
    with path.open('xb') as file:
        ET.ElementTree(root).write(file, encoding='utf-8', xml_declaration=True)


def _mesh_series(archive, np):
    positions = archive['nodes']
    frames, cycles, times = (archive[key] for key in ('frames', 'cycle', 'times_s'))
    pose_count = len(times)
    if (not pose_count or positions.ndim != 3 or positions.shape[0] != pose_count
            or positions.shape[1] < 2 or positions.shape[2] != 3
            or not np.isfinite(positions).all()):
        raise ValueError('回放结果缺少有效的三维梁节点坐标。')
    if (times.shape != (pose_count,) or frames.shape != times.shape or cycles.shape != times.shape
            or not all(np.isfinite(values).all() for values in (times, frames, cycles))
            or np.any(np.diff(times) <= 0.) or np.any(cycles < 1) or np.any(cycles != np.floor(cycles))):
        raise ValueError('回放结果的时间、源帧或轮次无效。')

    fields = {}
    topology = (pose_count, positions.shape[1] - 1)
    if 'element_axial_strain' in archive:
        strain = archive['element_axial_strain']
        if strain.shape != topology or not np.isfinite(strain).all():
            raise ValueError('回放结果的单元几何应变与梁网格不一致。')
        fields['axial_chord_strain'] = strain
    if 'section_wrenches' in archive:
        wrenches = archive['section_wrenches']
        if wrenches.shape != (*topology, 3, 6) or not np.isfinite(wrenches).all():
            raise ValueError('回放结果的截面载荷与梁网格不一致。')
        middle = wrenches[:, :, 1]
        fields['section_force_eta0_local_N'] = middle[..., :3]
        fields['section_torque_eta0_local_Nm'] = middle[..., 3:]
        if 'meta_json' in archive:
            metadata = json.loads(archive['meta_json'].item())
            axial_rigidity = metadata.get('EA_N')
            if isinstance(axial_rigidity, (int, float)) and isfinite(axial_rigidity) and axial_rigidity > 0:
                fields['axial_strain_eta0_elastic'] = middle[..., 0] / axial_rigidity
    return positions, frames, cycles.astype(np.int64), times, fields


def export_mesh(result_path, output_dir, *, frame_every=1):
    """Write one VTK_LINE per Euler beam, using the saved replay node positions."""
    if type(frame_every) is not int or frame_every < 1:
        raise ValueError('网格保存间隔应为正整数。')
    site_packages = Path(__file__).resolve().parent / 'sitepackages'
    if site_packages.is_dir() and str(site_packages) not in sys.path:
        sys.path.insert(0, str(site_packages))
    import numpy as np

    with np.load(result_path, allow_pickle=False) as archive:
        positions, frames, cycles, times, fields = _mesh_series(archive, np)

    output = Path(output_dir)
    timeline = output / 'mesh.pvd'
    output.mkdir(parents=True, exist_ok=True)
    if timeline.exists() or next(output.glob('frame_*.vtu'), None) is not None:
        raise FileExistsError(f'网格输出目录已有时间序列文件，请另选目录：{output}')
    indices = list(range(0, len(times), frame_every))
    if indices[-1] != len(times) - 1:
        indices.append(len(times) - 1)
    root = ET.Element('VTKFile', type='Collection', version='0.1', byte_order='LittleEndian')
    collection = ET.SubElement(root, 'Collection')
    for done, index in enumerate(indices, 1):
        name = f'frame_{index:06d}.vtu'
        cell_fields = {key: values[index] for key, values in fields.items()}
        _write_vtu(output / name, np, positions[index], times[index], frames[index], cycles[index], cell_fields)
        ET.SubElement(collection, 'DataSet', timestep=str(times[index]), group='', part='0', file=name)
        if done % 100 == 0 or done == len(indices):
            print(f'progress {done}/{len(indices)}', flush=True)
    temporary_timeline = timeline.with_suffix('.pvd.tmp')
    with temporary_timeline.open('xb') as file:
        ET.ElementTree(root).write(file, encoding='utf-8', xml_declaration=True)
    temporary_timeline.rename(timeline)
    return timeline


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('result_npz', type=Path, help='Chrono 求解生成的回放 NPZ')
    parser.add_argument('output_dir', type=Path, help='输出 PVD 和 VTU 的目录')
    parser.add_argument('--mesh-frame-every', type=int, default=1, help='每隔几个回放姿态导出一次')
    args = parser.parse_args()
    try:
        timeline = export_mesh(args.result_npz, args.output_dir, frame_every=args.mesh_frame_every)
    except (BadZipFile, KeyError, OSError, TypeError, ValueError) as error:
        sys.exit(f'Chrono 网格导出失败：{error}')
    print(f'Saved {timeline}', flush=True)


if __name__ == '__main__':
    main()
