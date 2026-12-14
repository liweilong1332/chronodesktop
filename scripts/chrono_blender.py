# SPDX-License-Identifier: GPL-3.0-or-later
"""Install this file as a Blender add-on, or use export_chrono_inputs.py in background mode.

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later version.

This program is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.

You should have received a copy of the GNU General Public License along with
this program. If not, see <https://www.gnu.org/licenses/>.
"""

bl_info = {
    'name': 'Chrono 线缆工作台',
    'author': 'Chrono Cable Workbench',
    'version': (2, 1, 0),
    'blender': (5, 3, 0),
    'location': '3D 视图 > 侧栏 > Chrono',
    'description': '绑定多条中心线、夹点与碰撞网格，导出 Chrono 运动输入',
    'category': 'Import-Export',
}

import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty, StringProperty
from mathutils import Matrix, Vector
import numpy as np


AXES = ('+Z', '-Z', '+X', '-X', '+Y', '-Y')
CONSTRAINTS = (
    ('clamped', '固支', '夹点位置和截面转动随绑定物体运动'),
    ('pinned', '铰接', '约束位置，允许截面自由转动'),
    ('free', '自由', '仅确定初始端点，求解时放开'),
    ('sliding', '轴向滑动', '限制横向位移，节点可沿所选轴线滑动'),
)
EXAMPLES = (
    ('single', '单段 · 摆动夹头', '一条预弯线缆，末端随夹头运动'),
    ('triple', '三活动段 · 折叠支架', '一条线缆，三段活动弯和两段随动走线'),
    ('twin', '双线缆 · 并行走线', '两条不同外径的线缆，含滑动导向和铰接端'),
    ('slider', '滑动导向 · 自由端', '首端夹头转动，中间导向沿轴移动，末端自由'),
)


def uid(prefix):
    return prefix + '_' + uuid4().hex[:20]


def tag_binding(item, _context):
    obj = item.obj
    if obj and not obj.library and not obj.chrono_binding_id:
        obj.chrono_binding_id = uid('object')


class CHRONO_PG_anchor(bpy.types.PropertyGroup):
    uid: StringProperty()
    name: StringProperty(name='夹点名')
    obj: PointerProperty(name='绑定物体', type=bpy.types.Object, update=tag_binding)
    axis: EnumProperty(name='沿线正向', items=[(axis, axis, '物体局部 ' + axis) for axis in AXES])
    role: EnumProperty(name='用途', items=[('end', '分段端点', '在这里分段'), ('guide', '段内导向', '不切断当前段')])
    constraint: EnumProperty(name='约束', items=CONSTRAINTS)
    span_uid: StringProperty()
    span_name: StringProperty(name='段名', description='留空时使用两个端点名')
    kind: EnumProperty(name='后续走线', items=[('flexible', '活动段', '用 Chrono 求解'), ('fixed', '固定段', '跟随输入走线')])
    length_mm: FloatProperty(name='自由长度 mm', min=0., precision=3, description='0 表示按首帧中心线弧长填写')


class CHRONO_PG_cable(bpy.types.PropertyGroup):
    uid: StringProperty()
    name: StringProperty(name='线缆名')
    obj: PointerProperty(name='中心线', type=bpy.types.Object, update=tag_binding,
                         poll=lambda self, obj: obj.type in {'CURVE', 'MESH'})
    reverse: BoolProperty(name='反向读取中心线', description='夹点和出线轴向都按反向后的点序确定')
    follow: EnumProperty(name='走线运动', items=[
        ('anchors', '随夹点运动', '用首帧走线和各夹点变换构造后续参考走线'),
        ('evaluated', '读取逐帧中心线', '读取约束、形态键或修改器后的中心线，夹点必须始终对齐'),
    ])
    diameter_mm: FloatProperty(name='外径 mm', default=6., min=.001, precision=3)
    young_mpa: FloatProperty(name='弹性模量 MPa', default=1.5, min=.000001, precision=4)
    density: FloatProperty(name='密度 kg/m³', default=1250., min=.001)
    poisson: FloatProperty(name='泊松比', default=.4, min=0., max=.49999, precision=4)
    anchors: CollectionProperty(type=CHRONO_PG_anchor)
    active_anchor: IntProperty(default=0, min=0)
    point_index: IntProperty(name='采样点序号', min=0, description='从 0 开始，沿首帧中心线的采样点序号')


class CHRONO_PG_surface(bpy.types.PropertyGroup):
    uid: StringProperty()
    obj: PointerProperty(name='网格', type=bpy.types.Object, update=tag_binding, poll=lambda self, obj: obj.type == 'MESH')
    kind: EnumProperty(name='用途', items=[('part', '碰撞结构', '参与结构接触和净空检查'),
                                           ('fixture', '夹具', '单独检查夹具净空，可在网页开启夹具接触')])
    owner: PointerProperty(name='所属夹点', type=bpy.types.Object, description='仅关联安装排除区，不改变父级或夹点约束',
                           poll=lambda self, obj: any(point.obj == obj for cable in self.id_data.chrono_model.cables
                                                      for point in cable.anchors))
    exclusion_mm: FloatProperty(name='安装排除 mm', min=0., default=14., precision=3,
                                description='从所属夹点沿活动段量取，段内导向前后各排除此长度，0 表示保留全部检查')


class CHRONO_PG_model(bpy.types.PropertyGroup):
    uid: StringProperty()
    name: StringProperty(name='模型名', default='线缆装配')
    cables: CollectionProperty(type=CHRONO_PG_cable)
    active_cable: IntProperty(default=0, min=0)
    surfaces: CollectionProperty(type=CHRONO_PG_surface)
    active_surface: IntProperty(default=0, min=0)
    show_exclusion: BoolProperty(name='预览安装排除', options={'SKIP_SAVE'},
                                 description='首帧用青色标出当前夹具在活动段上的排除范围')
    reference_frame: IntProperty(name='循环起点', default=1, description='多轮运行时从此帧之后继续播放')
    subframes: IntProperty(name='每帧子步', default=2, min=1, soft_max=16)
    tolerance_mm: FloatProperty(name='夹点对齐容差 mm', default=.1, min=.0001, precision=4)
    directory: StringProperty(name='输出目录', subtype='DIR_PATH')
    run_folder: StringProperty(name='算例目录', subtype='DIR_PATH')
    example: EnumProperty(name='新场景', items=EXAMPLES)
    status: StringProperty(options={'SKIP_SAVE'})
    failed: BoolProperty(options={'SKIP_SAVE'})


def add_cable(scene, obj, name, key=None):
    model = scene.chrono_model
    if not model.uid:
        model.uid = uid('model')
        model.reference_frame = scene.frame_start
    cable = model.cables.add()
    cable.uid, cable.obj, cable.name = key or uid('cable'), obj, name
    model.active_cable = len(model.cables) - 1
    return cable


def add_anchor(cable, obj, name, key=None):
    point = cable.anchors.add()
    point.uid, point.obj, point.name = key or uid('anchor'), obj, name
    point.span_uid = key + '_span' if key else uid('span')
    cable.active_anchor = len(cable.anchors) - 1
    return point


def add_surface(model, obj, kind, key=None):
    entry = model.surfaces.add()
    entry.uid, entry.obj, entry.kind = key or uid(kind), obj, kind
    model.active_surface = len(model.surfaces) - 1
    return entry


def chain_points(mesh):
    count = len(mesh.vertices)
    if count < 2 or len(mesh.edges) != count - 1 or mesh.polygons:
        raise ValueError('请使用无面、无分支、两端开放的连续边链。')
    adjacent = [[] for _ in range(count)]
    for edge in mesh.edges:
        left, right = edge.vertices
        adjacent[left].append(right)
        adjacent[right].append(left)
    ends = [index for index, row in enumerate(adjacent) if len(row) == 1]
    if len(ends) != 2 or any(len(row) not in (1, 2) for row in adjacent):
        raise ValueError('中心线需要正好两个端点，不能有分支或孤立顶点。')
    order = [ends[0]]
    while order[-1] != ends[1]:
        order.append(next(index for index in adjacent[order[-1]] if len(order) == 1 or index != order[-2]))
    if len(order) != count:
        raise ValueError('中心线包含与主走线分离的边。')
    return np.array([mesh.vertices[index].co[:] for index in order])


def spline_points(data):
    if not data or len(data.splines) != 1 or data.splines[0].use_cyclic_u:
        raise ValueError('中心线需要一条两端开放的曲线。')
    spline = data.splines[0]
    if spline.type == 'POLY' and len(spline.points) >= 2:
        return np.array([point.co[:3] for point in spline.points])
    if spline.type != 'BEZIER' or len(spline.bezier_points) < 2:
        raise ValueError('请使用至少两个控制点的贝塞尔曲线或多段线。')
    knots = spline.bezier_points
    fractions = np.linspace(0., 1., max(2, spline.resolution_u) + 1)[:-1, None]
    complement = 1 - fractions
    rows = []
    for left, right in zip(knots, list(knots)[1:]):
        rows.append(complement**3 * left.co[:] + 3 * complement**2 * fractions * left.handle_right[:]
                    + 3 * complement * fractions**2 * right.handle_left[:] + fractions**3 * right.co[:])
    return np.vstack([*rows, knots[-1].co[:]])


def sample_path(cable, graph, metres):
    obj = cable.obj.evaluated_get(graph)
    try:
        if obj.type == 'MESH':
            points = chain_points(obj.data)
        else:
            try:
                points = spline_points(obj.to_curve(graph, apply_modifiers=True))
            finally:
                obj.to_curve_clear()
    except ValueError as error:
        raise ValueError(f'线缆「{cable.name}」{error}') from error
    world = np.array(obj.matrix_world, dtype=np.float64)
    points = (points @ world[:3, :3].T + world[:3, 3]) * metres
    if not np.isfinite(points).all() or np.any(np.linalg.norm(np.diff(points, axis=0), axis=1) < 1.e-8):
        raise ValueError(f'线缆「{cable.name}」存在无效坐标或相邻重合点。')
    return points[::-1] if cable.reverse else points


def pose(obj, graph, metres):
    matrix = np.array(obj.evaluated_get(graph).matrix_world, dtype=np.float64)
    linear = matrix[:3, :3]
    if not np.isfinite(matrix).all() or np.linalg.det(linear) <= 0.:
        raise ValueError(f'「{obj.name}」的世界变换无效，请应用镜像或修复零缩放。')
    scale = np.linalg.norm(linear, axis=0)
    linear /= scale
    if not np.allclose(linear.T @ linear, np.eye(3), atol=2.e-5):
        raise ValueError(f'「{obj.name}」含剪切变换，请检查父物体的旋转及非均匀缩放。')
    matrix[:3, 3] *= metres
    return matrix, scale


def tangent(matrix, axis):
    return matrix[:3, 'XYZ'.index(axis[1])] * (-1 if axis[0] == '-' else 1)


def route_direction(points, index):
    direction = points[min(index + 1, len(points) - 1)] - points[max(index - 1, 0)]
    magnitude = np.linalg.norm(direction)
    if magnitude < 1.e-8:
        raise ValueError(f'中心线在采样点 {index} 折返，无法确定沿线方向。')
    return direction / magnitude


def distinct(names, group):
    seen = set()
    for name in names:
        key = name.strip().casefold()
        if not key or not key.isprintable() or key in seen:
            raise ValueError(f'{group}的名称「{name}」为空或重名，请改名后重试。')
        seen.add(key)


def bindings(model):
    for cable in model.cables:
        yield cable, '线缆 ' + cable.name
        for point in cable.anchors:
            yield point, '夹点 ' + point.name
    for surface in model.surfaces:
        yield surface, '碰撞结构或夹具'


def check_bindings(scene):
    model = scene.chrono_model
    if not model.cables:
        raise ValueError('请先选择一条中心线并添加线缆。')
    if not model.name.strip() or not model.name.isprintable():
        raise ValueError('请填写模型名。')
    if scene.frame_end <= scene.frame_start or not scene.frame_start <= model.reference_frame <= scene.frame_end:
        raise ValueError('请至少设置两帧运动，并把循环起点设在场景帧范围内。')
    distinct((cable.name for cable in model.cables), '线缆')
    for cable in model.cables:
        distinct((point.name for point in cable.anchors), f'「{cable.name}」的夹点')
    identifiers, objects = {model.uid}, set()
    for item, label in bindings(model):
        if not item.obj or item.obj.name not in scene.objects:
            raise ValueError(f'{label}缺少当前场景中的绑定物体。')
        if item.obj in objects:
            raise ValueError(f'「{item.obj.name}」被重复绑定，请为每个夹点分别设置物体。')
        objects.add(item.obj)
        keys = [item.uid]
        if hasattr(item, 'span_uid'):
            keys.append(item.span_uid)
        for key in keys:
            if key in identifiers or not re.fullmatch('[A-Za-z0-9_][A-Za-z0-9_-]{0,63}', key):
                raise ValueError(f'{label}的持久 ID 不合法或重复，请执行「修复复制 ID」。')
            identifiers.add(key)
    registered = {obj.chrono_binding_id for obj in objects if obj.chrono_binding_id}
    found = {}
    for obj in scene.objects:
        key = obj.chrono_binding_id
        if key in registered:
            if key in found:
                raise ValueError(f'「{found[key]}」与「{obj.name}」复制了同一 ID，请执行「修复复制 ID」。')
            found[key] = obj.name
    for other in bpy.data.scenes:
        if other != scene and model.uid and other.chrono_model.uid == model.uid:
            raise ValueError(f'当前场景与「{other.name}」的模型 ID 相同，请在副本中执行「修复复制 ID」。')


class Route:
    def __init__(self, cable, graph, metres, offset, tolerance):
        self.cable = cable
        self.tolerance = tolerance
        self.path = sample_path(cable, graph, metres)
        ordered = []
        for item in cable.anchors:
            matrix, _ = pose(item.obj, graph, metres)
            distances = np.linalg.norm(self.path - matrix[:3, 3], axis=1)
            index = int(distances.argmin())
            if distances[index] > tolerance:
                raise ValueError(f'夹点「{item.name}」距首帧最近中心线采样点 {distances[index]*1000:.3f} mm，请对齐物体原点。')
            if np.dot(tangent(matrix, item.axis), route_direction(self.path, index)) <= 0.:
                raise ValueError(f'夹点「{item.name}」的 {item.axis} 没有沿走线正向，请检查局部轴。')
            ordered.append((index, item, matrix))
        ordered.sort(key=lambda row: row[0])
        if (len(ordered) < 2 or ordered[0][0] != 0 or ordered[-1][0] != len(self.path) - 1
                or ordered[0][1].role != 'end' or ordered[-1][1].role != 'end'):
            raise ValueError(f'请为「{cable.name}」的首尾各绑定一个分段端点。')
        self.indices = [row[0] for row in ordered]
        if len(set(self.indices)) != len(ordered):
            raise ValueError(f'「{cable.name}」有多个夹点落在同一个采样点。')
        self.items = [row[1] for row in ordered]
        self.initial = np.array([row[2] for row in ordered])
        self.path[self.indices] = self.initial[:, :3, 3]
        arc = np.r_[0., np.cumsum(np.linalg.norm(np.diff(self.path, axis=0), axis=1))]
        self.weights = []
        for first, last in zip(self.indices, self.indices[1:]):
            ratio = (arc[first:last+1] - arc[first]) / (arc[last] - arc[first])
            self.weights.append((ratio**2 * (3 - 2 * ratio))[:, None])
        self.anchors, self.spans = [], []
        previous = None
        guides = []
        for index, item, _matrix in ordered:
            constraint = item.constraint
            if item.role == 'guide':
                constraint = 'guide' if previous.kind == 'fixed' else 'sliding'
                guides.append(item.uid)
            else:
                if previous is not None:
                    if previous.kind == 'fixed' and (item.constraint != 'clamped' or previous.constraint != 'clamped'):
                        raise ValueError(f'固定段「{previous.name} → {item.name}」两端都要设为固支。')
                    if len(self.spans) and previous.constraint in ('sliding', 'free'):
                        raise ValueError(f'公共端点「{previous.name}」不能自由或滑动。连续穿线处可选择段内导向。')
                    span = dict(id=previous.span_uid, name=previous.span_name.strip() or previous.name + ' → ' + item.name,
                                type=previous.kind, **{'from': previous.uid, 'to': item.uid}, guides=guides)
                    if previous.kind == 'flexible':
                        span['length_mm'] = previous.length_mm or float((arc[index] - arc[start]) * 1000)
                    self.spans.append(span)
                previous, start, guides = item, index, []
            self.anchors.append(dict(id=item.uid, name=item.name.strip(), constraint=constraint,
                                     axis=item.axis, vertex=offset + index))
        distinct((span['name'] for span in self.spans), f'「{cable.name}」的分段')
        self.record = dict(id=cable.uid, name=cable.name.strip(), diameter_mm=cable.diameter_mm,
                           young_mpa=cable.young_mpa, density=cable.density, poisson=cable.poisson, spans=self.spans)

    def sample(self, graph, metres):
        matrices = np.array([pose(item.obj, graph, metres)[0] for item in self.items])
        axes = np.array([tangent(matrix, item.axis) for matrix, item in zip(matrices, self.items)])
        if self.cable.follow == 'evaluated':
            path = sample_path(self.cable, graph, metres)
            if len(path) != len(self.path):
                raise ValueError(f'「{self.cable.name}」的中心线采样点数发生变化。')
            gaps = np.linalg.norm(path[self.indices] - matrices[:, :3, 3], axis=1)
            if gaps.max() > self.tolerance:
                raise ValueError(f'夹点「{self.items[gaps.argmax()].name}」偏离中心线 {1000*gaps.max():.3f} mm。')
        else:
            path = np.empty_like(self.path)
            rotations = matrices[:, :3, :3] @ np.swapaxes(self.initial[:, :3, :3], -1, -2)
            for row, weight in enumerate(self.weights):
                segment = slice(self.indices[row], self.indices[row+1] + 1)
                moving = [(self.path[segment] - self.initial[anchor, :3, 3]) @ rotations[anchor].T + matrices[anchor, :3, 3]
                          for anchor in (row, row+1)]
                path[segment] = moving[0] * (1 - weight) + moving[1] * weight
        path[self.indices] = matrices[:, :3, 3]
        if np.any(np.linalg.norm(np.diff(path, axis=0), axis=1) < 1.e-8):
            raise ValueError(f'「{self.cable.name}」出现重合的相邻走线点。')
        return path, matrices, axes


def surface_mesh(obj, graph, metres, scale):
    mesh = obj.evaluated_get(graph).data
    mesh.calc_loop_triangles()
    vertices = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get('co', vertices)
    vertices = vertices.reshape(-1, 3) * (scale * metres)
    faces = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get('vertices', faces)
    faces = faces.reshape(-1, 3)
    if not len(faces) or not np.isfinite(vertices).all():
        raise ValueError(f'「{obj.name}」缺少有效三角网格。')
    left, right, apex = vertices[faces].transpose(1, 0, 2)
    if np.any(np.linalg.norm(np.cross(right - left, apex - left), axis=1) <= 1.e-16):
        raise ValueError(f'「{obj.name}」存在零面积三角面，请清理碰撞网格。')
    return vertices, faces


class Surfaces:
    def __init__(self, model, kind, owners, graph, metres):
        self.items = [entry for entry in model.surfaces if entry.kind == kind]
        self.names = np.array([entry.obj.name for entry in self.items], dtype=str)
        self.archive = {kind + '_names': self.names}
        self.records, self.scales = [], []
        for index, item in enumerate(self.items):
            record = dict(id=item.uid, name=item.obj.name)
            if kind == 'fixture':
                if item.owner and item.owner not in owners:
                    raise ValueError(f'「{item.obj.name}」所属的物体未绑定为夹点。')
                record.update(anchor_id=owners.get(item.owner), exclusion_mm=item.exclusion_mm if item.owner else 0.)
            self.records.append(record)
            _matrix, scale = pose(item.obj, graph, metres)
            self.scales.append(scale)
            vertices, triangles = surface_mesh(item.obj, graph, metres, scale)
            self.archive[f'vertices_{index}'] = vertices
            self.archive[f'triangles_{index}'] = triangles

    def sample(self, graph, metres):
        result = np.empty((len(self.items), 4, 4))
        for index, entry in enumerate(self.items):
            obj = entry.obj
            result[index], scale = pose(obj, graph, metres)
            if not np.allclose(scale, self.scales[index], atol=1.e-7, rtol=1.e-6):
                raise ValueError(f'「{obj.name}」的缩放在运动中改变，请使用刚体碰撞网格。')
            if obj.modifiers or obj.data.shape_keys or obj.data.animation_data:
                vertices, faces = surface_mesh(obj, graph, metres, self.scales[index])
                if not np.array_equal(faces, self.archive[f'triangles_{index}']) or not np.array_equal(vertices, self.archive[f'vertices_{index}']):
                    raise ValueError(f'「{obj.name}」顶点或拓扑随时间改变，请使用独立的刚体碰撞网格。')
        return result


def collect_scene(context, subframes=None):
    scene = context.scene
    model = scene.chrono_model
    check_bindings(scene)
    steps = model.subframes if subframes is None else subframes
    if steps < 1:
        raise ValueError('每帧子步必须为正整数。')
    first, last = scene.frame_start, scene.frame_end
    metres = scene.unit_settings.scale_length
    saved = scene.frame_current, scene.frame_subframe
    ticks = np.arange(first * steps, last * steps + 1)
    frames = ticks / steps
    manager = context.window_manager
    manager.progress_begin(0, len(ticks))
    try:
        scene.frame_set(first)
        graph = context.evaluated_depsgraph_get()
        routes, anchors, offset = [], [], 0
        for cable in model.cables:
            route = Route(cable, graph, metres, offset, model.tolerance_mm / 1000)
            anchors.extend(route.anchors)
            routes.append(route)
            offset += len(route.path)
        if not any(span['type'] == 'flexible' for route in routes for span in route.spans):
            raise ValueError('请至少设置一个活动段。')
        owners = {point.obj: point.uid for route in routes for point in route.items}
        parts = Surfaces(model, 'part', owners, graph, metres)
        fixtures = Surfaces(model, 'fixture', owners, graph, metres)
        manifest = dict(schema_version=2, id=model.uid, name=model.name.strip(),
                        motion=dict(start_frame=first, end_frame=last, reference_frame=model.reference_frame),
                        anchors=anchors, cables=[route.record for route in routes],
                        fixtures=fixtures.records, parts=parts.records)
        paths = np.empty((len(ticks), offset, 3))
        transforms = np.empty((len(ticks), len(anchors), 4, 4))
        axes = np.empty((len(ticks), len(anchors), 3))
        part_world = np.empty((len(ticks), len(parts.items), 4, 4))
        fixture_world = np.empty((len(ticks), len(fixtures.items), 4, 4))
        for row, tick in enumerate(ticks):
            frame, substep = divmod(int(tick), steps)
            scene.frame_set(frame, subframe=substep/steps)
            graph = context.evaluated_depsgraph_get()
            try:
                values = [route.sample(graph, metres) for route in routes]
                paths[row], transforms[row], axes[row] = [np.concatenate(batch) for batch in zip(*values)]
                part_world[row] = parts.sample(graph, metres)
                fixture_world[row] = fixtures.sample(graph, metres)
            except ValueError as error:
                raise ValueError(f'F{frames[row]:g} {error}') from error
            manager.progress_update(row + 1)
    finally:
        scene.frame_set(saved[0], subframe=saved[1])
        manager.progress_end()
    reference_frames = np.array([first, model.reference_frame], dtype=np.int32)
    motion = dict(frames=frames, times_s=(frames-first) * scene.render.fps_base / scene.render.fps,
                  paths=paths, reference_frames=reference_frames, references=paths[(reference_frames-first)*steps],
                  anchor_ids=np.array([anchor['id'] for anchor in anchors]),
                  anchor_path_indices=np.array([anchor['vertex'] for anchor in anchors]),
                  anchor_positions=transforms[:, :, :3, 3], anchor_world=transforms, anchor_tangents=axes,
                  angles_deg=np.empty((len(ticks), 0)), diameter_m=np.array(model.cables[0].diameter_mm / 1000),
                  part_world=part_world, part_names=parts.names, fixture_world=fixture_world, fixture_names=fixtures.names)
    return manifest, motion, parts.archive, fixtures.archive


def export_scene(context, directory, subframes=None):
    target = Path(directory).expanduser().resolve()
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError('输出目录已有文件，请选择空目录或新建一个文件夹。')
    manifest, motion, parts, fixtures = collect_scene(context, subframes)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.chrono-', dir=target.parent) as temporary:
        folder = Path(temporary) / 'package'
        folder.mkdir()
        np.savez_compressed(folder / 'kinematics.npz', **motion)
        np.savez_compressed(folder / 'rigid_meshes.npz', **parts)
        np.savez_compressed(folder / 'fixture_meshes.npz', **fixtures)
        (folder / 'model.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        if not target.exists():
            folder.rename(target)
        else:
            if any(target.iterdir()):
                raise ValueError('导出期间目录已被占用，请更换路径。')
            for filename in ('kinematics.npz', 'rigid_meshes.npz', 'fixture_meshes.npz', 'model.json'):
                (folder / filename).rename(target / filename)
    return manifest


def make_point(scene, name, position, direction):
    obj = bpy.data.objects.new(name, None)
    scene.collection.objects.link(obj)
    obj.empty_display_type = 'ARROWS'
    obj.empty_display_size = .018 / scene.unit_settings.scale_length
    obj.location = Vector(position) / scene.unit_settings.scale_length
    obj.rotation_euler = Vector(direction).to_track_quat('Z', 'Y').to_euler()
    return obj


def preview_material(name, color):
    material = bpy.data.materials.new(name)
    material.diffuse_color = (*color, 1.)
    return material


def example_mesh(scene, name, size, position, material, kind, key, parent=None):
    mesh = bpy.data.meshes.new(name)
    vertices = [(sign_x*size[0]/2, sign_y*size[1]/2, sign_z*size[2]/2)
                for sign_z in (-1, 1) for sign_y in (-1, 1) for sign_x in (-1, 1)]
    mesh.from_pydata(vertices, [], [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)])
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    obj.parent = parent
    obj.location = position
    item = add_surface(scene.chrono_model, obj, kind, key)
    if parent:
        item.owner = parent
        item.exclusion_mm = 10.
    return item


def example_scene(context, key):
    title = dict((code, label) for code, label, _info in EXAMPLES)[key]
    scene = bpy.data.scenes.new(title)
    context.window.scene = scene
    scene.unit_settings.system = 'METRIC'
    scene.unit_settings.length_unit = 'MILLIMETERS'
    scene.frame_start, scene.frame_end = 10, 22
    scene.render.fps = 30
    scene.frame_set(10)
    model = scene.chrono_model
    model.name = title
    model.uid = 'demo_' + key
    if any(other != scene and other.chrono_model.uid == model.uid for other in bpy.data.scenes):
        model.uid = uid('model')
    model.reference_frame, model.example = 10, key
    coating = preview_material('铝合金 · 蓝灰', (.23, .33, .45))
    copper = preview_material('夹头 · 黄铜', (.88, .51, .14))
    widths = [.160, .065, .190, .065, .155] if key == 'triple' else [.250]
    total = sum(widths)
    example_mesh(scene, title + ' · 安装板', (total+.06, .145, .008), (0., 0., -.028), coating, 'part', 'platform')
    for line in range(2 if key == 'twin' else 1):
        line_key = ('signal' if line else 'power') if key == 'twin' else key
        name = ('信号线' if line else '供电线') if key == 'twin' else ('主干线' if key == 'triple' else '柔性连接线')
        diameter = 4.5 if line else 6.
        level = (-.026 if line else .026) if key == 'twin' else 0.
        coords = []
        stops = [0]
        left = -total/2
        for segment, width in enumerate(widths):
            count = 32 if segment % 2 == 0 else 8
            height = width * (.18 if line else .225) if segment % 2 == 0 else 0.
            for ratio in np.linspace(0., 1., count+1)[:-1]:
                coords.append((left + width*ratio, level, height*math.sin(math.pi*ratio)**2))
            left += width
            stops.append(len(coords))
        coords.append((total/2, level, 0.))
        data = bpy.data.curves.new(name, 'CURVE')
        data.dimensions = '3D'
        data.bevel_depth, data.bevel_resolution = diameter/2000, 3
        data.materials.append(preview_material(name + ' · 护套', (.018, .45, .52) if line else (.89, .23, .048)))
        spline = data.splines.new('POLY')
        spline.points.add(len(coords)-1)
        for control, xyz in zip(spline.points, coords):
            control.co = (*xyz, 1.)
        obj = bpy.data.objects.new(name, data)
        scene.collection.objects.link(obj)
        cable = add_cable(scene, obj, name, line_key)
        cable.diameter_mm, cable.young_mpa = diameter, 2. if line else 1.5
        names = ['机座', '内臂入口', '内臂出口', '外臂入口', '外臂出口', '工具头'] if key == 'triple' else ['源端', '随动端']
        if key == 'slider':
            names = ['旋转夹头', '自由端']
        span_names = ['根部弯', '内臂束线', '中间弯', '外臂束线', '腕部弯'] if key == 'triple' else [name + '弯']
        for index, vertex in enumerate(stops):
            anchor_key = f'{line_key}_{index}'
            label = name + ' · ' + names[index]
            control = make_point(scene, label, coords[vertex], (1., 0., 0.))
            point = add_anchor(cable, control, label, anchor_key)
            if index != len(stops)-1:
                point.kind = 'flexible' if index % 2 == 0 else 'fixed'
                point.span_name = span_names[index]
                if point.kind == 'fixed':
                    station = (vertex + stops[index+1])//2
                    guide = make_point(scene, label + ' · 导向', coords[station], (1., 0., 0.))
                    add_anchor(cable, guide, guide.name, anchor_key + '_guide').role = 'guide'
            elif line:
                point.constraint = 'pinned'
            elif key == 'slider':
                point.constraint = 'free'
                continue
            example_mesh(scene, label + ' · 夹头', (.017, .017, .012), (0., 0., 0.), copper, 'fixture', anchor_key + '_shoe', control)
        if key in ('slider', 'twin') and not line:
            guide = make_point(scene, name + ' · 浮动导向', coords[len(coords)//2], (1., 0., 0.))
            add_anchor(cable, guide, guide.name, line_key + '_guide').role = 'guide'
            if key == 'slider':
                example_mesh(scene, '滑动导向座', (.021, .021, .009), (0., 0., 0.), copper, 'fixture', 'sliding_holder', guide)
        for frame, amplitude in ((10, 0.), (16, 1.), (22, 0.)):
            if key == 'slider':
                root = cable.anchors[0].obj
                root.rotation_mode = 'QUATERNION'
                root.rotation_quaternion = Vector((1., 0., .025*amplitude)).to_track_quat('Z', 'Y')
                root.keyframe_insert(data_path='rotation_quaternion', frame=frame)
                guide.location = Vector(coords[len(coords)//2]) + amplitude * Vector((.004, 0., .0003))
                guide.keyframe_insert(data_path='location', frame=frame)
                continue
            movement = amplitude * (.006 if line else -.008)
            control.location.z = movement
            control.keyframe_insert(data_path='location', frame=frame)
            start = stops[-2] if key != 'twin' or line else len(coords)//2
            arc = np.r_[0., np.cumsum(np.linalg.norm(np.diff(coords[start:], axis=0), axis=1))]
            for step, percent in enumerate(arc/arc[-1]):
                vertex = start+step
                spline.points[vertex].co.z = coords[vertex][2] + movement * percent**2 * (3-2*percent)
                spline.points[vertex].keyframe_insert(data_path='co', index=2, frame=frame)
        cable.active_anchor = 0
    model.active_cable = model.active_surface = 0
    scene.frame_set(scene.frame_start)
    return scene


def selected(collection, index):
    return collection[index] if 0 <= index < len(collection) else None


def current_cable(model):
    return selected(model.cables, model.active_cable)


def match_fixtures(context, objects):
    scene = context.scene
    model = scene.chrono_model
    points = {point.obj: point for cable in model.cables for point in cable.anchors
              if point.obj and point.obj.name in scene.objects}
    matches = {}
    if not points or not objects:
        return matches
    saved = scene.frame_current, scene.frame_subframe
    try:
        scene.frame_set(scene.frame_start)
        graph = context.evaluated_depsgraph_get()
        anchors = list(points)
        positions = np.array([obj.evaluated_get(graph).matrix_world.translation[:] for obj in anchors])
        margin = min(model.tolerance_mm, .1) / (1000 * scene.unit_settings.scale_length)
        for obj in objects:
            owner = obj.parent
            while owner and owner not in points:
                owner = owner.parent
            if owner is None:
                mesh = obj.evaluated_get(graph)
                bounds = np.array(mesh.bound_box)
                matrix = np.array(mesh.matrix_world)
                scale = np.linalg.norm(matrix[:3, :3], axis=0)
                if not np.any(np.ptp(bounds, axis=0)) or np.any(scale == 0):
                    continue
                try:
                    local = (positions - matrix[:3, 3]) @ np.linalg.inv(matrix[:3, :3]).T
                except np.linalg.LinAlgError:
                    continue
                inside = (local >= bounds.min(axis=0) - margin/scale) & (local <= bounds.max(axis=0) + margin/scale)
                candidates = np.flatnonzero(inside.all(axis=1))
                if len(candidates) != 1:
                    continue
                owner = anchors[candidates[0]]
            point = points[owner]
            if point.role == 'guide' or point.constraint != 'free':
                matches[obj] = owner
    finally:
        scene.frame_set(saved[0], subframe=saved[1])
    return matches


def exclusion_preview(context, fixture):
    scene = context.scene
    model = scene.chrono_model
    if scene.frame_current != scene.frame_start or scene.frame_subframe:
        return [], f'请回到首帧 F{scene.frame_start} 查看排除范围。'
    cable = next((line for line in model.cables if any(point.obj == fixture.owner for point in line.anchors)), None)
    if not cable or not cable.obj or any(not point.obj for point in cable.anchors):
        return [], '请先检查中心线和夹点绑定。'
    metres = scene.unit_settings.scale_length
    try:
        route = Route(cable, context.evaluated_depsgraph_get(), metres, 0, model.tolerance_mm / 1000)
    except (ValueError, RuntimeError) as error:
        return [], str(error)
    anchor = next(record for point, record in zip(route.items, route.anchors) if point.obj == fixture.owner)
    if anchor['constraint'] == 'free' or fixture.exclusion_mm <= 0:
        return [], '自由端或排除长度为 0 时不排除安装区。'
    vertices = {item['id']: item['vertex'] for item in route.anchors}
    arc = np.r_[0., np.cumsum(np.linalg.norm(np.diff(route.path, axis=0), axis=1))]
    center = arc[anchor['vertex']]
    width = fixture.exclusion_mm / 1000
    sections = []
    covered = False
    for span in route.spans:
        if span['type'] != 'flexible' or anchor['id'] not in (span['from'], span['to'], *span['guides']):
            continue
        start, end = arc[vertices[span['from']]], arc[vertices[span['to']]]
        left, right = max(start, center-width), min(end, center+width)
        covered |= left == start and right == end
        cuts = np.r_[left, arc[(arc > left) & (arc < right)], right]
        sections.append(np.column_stack([np.interp(cuts, arc, axis) for axis in route.path.T]) / metres)
    if not sections:
        return [], '此夹点不属于活动段，无安装排除区。'
    return sections, '排除范围覆盖整个活动段，请核对长度。' if covered else '青色线为首帧活动段的安装排除范围。'


def draw_exclusion():
    context = bpy.context
    model = context.scene.chrono_model
    if not model.show_exclusion or context.mode != 'OBJECT' or not context.space_data.overlay.show_overlays:
        return
    fixture = selected(model.surfaces, model.active_surface)
    if not fixture or fixture.kind != 'fixture' or not fixture.owner:
        return
    sections, _hint = exclusion_preview(context, fixture)
    if not sections:
        return
    import gpu
    from gpu_extras.batch import batch_for_shader

    lines = np.vstack([np.stack((path[:-1], path[1:]), axis=1).reshape(-1, 3) for path in sections], dtype=np.float32)
    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    batch = batch_for_shader(shader, 'LINES', {'pos': lines})
    depth, blend = gpu.state.depth_test_get(), gpu.state.blend_get()
    try:
        gpu.state.depth_test_set('NONE')
        gpu.state.blend_set('ALPHA')
        shader.bind()
        shader.uniform_float('viewportSize', gpu.state.viewport_get()[2:])
        for width, color in ((8., (.02, .07, .10, 1.)), (5., (0., .95, 1., 1.))):
            shader.uniform_float('lineWidth', width)
            shader.uniform_float('color', color)
            batch.draw(shader)
    finally:
        gpu.state.depth_test_set(depth)
        gpu.state.blend_set(blend)


def repair_ids(scene):
    model = scene.chrono_model
    if not model.uid or any(other != scene and other.chrono_model.uid == model.uid for other in bpy.data.scenes):
        model.uid = uid('model')
    registered, objects = {model.uid}, []
    for item, _label in bindings(model):
        for field in ('uid', 'span_uid'):
            if not hasattr(item, field):
                continue
            key = getattr(item, field)
            if not key or key in registered:
                key = uid('span' if field == 'span_uid' else 'binding')
                setattr(item, field, key)
            registered.add(key)
        if item.obj and item.obj not in objects:
            objects.append(item.obj)
    seen = set()
    for obj in [*objects, *(obj for obj in scene.objects if obj not in objects and obj.chrono_binding_id)]:
        if obj.chrono_binding_id in seen or not obj.chrono_binding_id:
            if obj.library:
                raise ValueError(f'「{obj.name}」是链接物体，请先制作本地副本。')
            obj.chrono_binding_id = uid('object')
        seen.add(obj.chrono_binding_id)


def anchor_at(scene, cable, path, index):
    if not 0 <= index < len(path):
        raise ValueError(f'采样点序号范围为 0 到 {len(path)-1}。')
    position = path[index]
    for item in cable.anchors:
        if item.obj and np.linalg.norm(position - np.array(item.obj.matrix_world.translation[:]) * scene.unit_settings.scale_length) < 1.e-8:
            raise ValueError(f'采样点 {index} 已绑定到「{item.name}」。')
    label = f'{cable.name} · 夹点 {index}'
    obj = make_point(scene, label, position, route_direction(path, index))
    add_anchor(cable, obj, obj.name)


def path_action(context, cable, action):
    if not cable or not cable.obj:
        raise ValueError('请先指定中心线。')
    scene = context.scene
    saved = scene.frame_current, scene.frame_subframe
    try:
        scene.frame_set(scene.frame_start)
        path = sample_path(cable, context.evaluated_depsgraph_get(), scene.unit_settings.scale_length)
        if action == 'endpoints':
            if cable.anchors:
                raise ValueError('自动生成两端夹点仅用于未绑定夹点的线缆。')
            anchor_at(scene, cable, path, 0)
            anchor_at(scene, cable, path, len(path)-1)
            cable.active_anchor = 0
        elif action in ('point', 'cursor'):
            if action == 'cursor':
                position = np.array(scene.cursor.location[:]) * scene.unit_settings.scale_length
                cable.point_index = int(np.linalg.norm(path-position, axis=1).argmin())
            anchor_at(scene, cable, path, cable.point_index)
        elif action == 'sort':
            if any(item.obj is None for item in cable.anchors):
                raise ValueError('请先补齐夹点物体。')

            def order(item):
                position = np.array(item.obj.matrix_world.translation[:]) * scene.unit_settings.scale_length
                return np.linalg.norm(path-position, axis=1).argmin()

            order_ids = [item.uid for item in sorted(cable.anchors, key=order)]
            for index, key in enumerate(order_ids):
                source = next(row for row, item in enumerate(cable.anchors) if item.uid == key)
                cable.anchors.move(source, index)
            cable.active_anchor = 0
        elif action == 'cable':
            cable.point_index = len(path)//2
        else:
            raise ValueError('未知的中心线操作。')
    finally:
        scene.frame_set(saved[0], subframe=saved[1])
    return f'首帧中心线有 {len(path)} 个采样点，序号 0 至 {len(path)-1}。'


class CHRONO_OT_example(bpy.types.Operator):
    """在独立新场景创建示例，保留当前场景和所有已有物体"""
    bl_idname = 'chrono.create_example'
    bl_label = '新建示例场景'
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        scene = example_scene(context, context.scene.chrono_model.example)
        focus_view(context)
        self.report({'INFO'}, f'已创建「{scene.name}」，原场景仍可从场景菜单切回。')
        return {'FINISHED'}


class CHRONO_OT_edit(bpy.types.Operator):
    bl_idname = 'chrono.edit'
    bl_label = '编辑线缆绑定'
    bl_options = {'UNDO'}
    action: StringProperty()
    hint: StringProperty()

    @classmethod
    def description(cls, context, properties):
        return properties.hint or cls.bl_label

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        model = context.scene.chrono_model
        try:
            message = self.edit(context, model)
        except (ValueError, RuntimeError, OSError) as error:
            model.status, model.failed = str(error), True
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        model.status, model.failed = message or '', False
        if message:
            self.report({'INFO'}, message)
        return {'FINISHED'}

    def edit(self, context, model):
        scene, obj = context.scene, context.active_object
        cable = current_cable(model)
        action = self.action
        if action == 'repair':
            repair_ids(scene)
            return '已为重复副本分配独立 ID，请重新检查模型。'
        if action == 'first_frame':
            scene.frame_set(scene.frame_start)
            return ''
        if action in ('delete_cable', 'delete_anchor', 'delete_surface'):
            target, collection, index_name = {
                'delete_cable': (model, 'cables', 'active_cable'),
                'delete_anchor': (cable, 'anchors', 'active_anchor'),
                'delete_surface': (model, 'surfaces', 'active_surface'),
            }[action]
            if not target:
                raise ValueError('请先选择一条线缆。')
            items = getattr(target, collection)
            index = getattr(target, index_name)
            if not selected(items, index):
                raise ValueError('请先选择要移除的绑定。')
            items.remove(index)
            setattr(target, index_name, max(0, min(index, len(items)-1)))
            return '已移除绑定，场景物体保留。'
        if action == 'cable':
            if not obj or obj.type not in {'CURVE', 'MESH'}:
                raise ValueError('请先选择一条开放曲线或连续网格边链。')
            if any(other.obj == obj for other in model.cables):
                raise ValueError('这条中心线已经绑定，请在列表中选择它。')
            cable = add_cable(scene, obj, obj.name)
            try:
                return path_action(context, cable, action)
            except (RuntimeError, ValueError):
                model.cables.remove(len(model.cables)-1)
                model.active_cable = max(0, len(model.cables)-1)
                raise
        if action in ('part', 'fixture'):
            used = {item.obj for item, _label in bindings(model)}
            objects = [value for value in context.selected_objects if value.type == 'MESH' and value not in used]
            if not objects:
                raise ValueError('请在场景中选择尚未绑定的网格物体。')
            matches = match_fixtures(context, objects) if action == 'fixture' else {}
            for surface in sorted(objects, key=lambda value: value.name):
                item = add_surface(model, surface, action)
                if surface in matches:
                    item.owner = matches[surface]
            if action == 'fixture':
                return f'已添加 {len(objects)} 个夹具，自动关联 {len(matches)} 个。请核对所属夹点与安装排除。'
            return f'已绑定 {len(objects)} 个网格。'
        if action == 'match_fixtures':
            pending = [item for item in model.surfaces if item.kind == 'fixture' and item.obj and not item.owner]
            matches = match_fixtures(context, [item.obj for item in pending])
            for item in pending:
                if item.obj in matches:
                    item.owner = matches[item.obj]
            return f'已补全 {len(matches)} 个夹具，{len(pending)-len(matches)} 个未关联。请核对所属夹点与安装排除。'
        if not cable:
            raise ValueError('请先选择一条线缆。')
        if action == 'bind':
            if not obj or any(item.obj == obj for item, _label in bindings(model)):
                raise ValueError('请选择一个尚未绑定的夹点物体。')
            add_anchor(cable, obj, obj.name)
            return '已绑定物体原点，请核对沿线正向。'
        if action == 'parent':
            selected_point = selected(cable.anchors, cable.active_anchor)
            if not selected_point or not selected_point.obj or not obj:
                raise ValueError('请选择要随动的夹点和场景中的目标父物体。')
            child = selected_point.obj
            if child == obj or obj in child.children_recursive or obj == cable.obj:
                raise ValueError('请选择独立的结构或控制物体作为父级。')
            if child.parent or child.animation_data or child.constraints:
                raise ValueError('该夹点已有父级、约束或动画，请在 Blender 原生工具中调整。')
            saved = scene.frame_current, scene.frame_subframe
            try:
                scene.frame_set(scene.frame_start)
                inverse = obj.matrix_world.inverted()
                child.parent = obj
                child.matrix_parent_inverse = inverse
            finally:
                scene.frame_set(saved[0], subframe=saved[1])
            return f'已保持首帧姿态，夹点跟随「{obj.name}」。'
        return path_action(context, cable, action)


def focus_view(context):
    if context.area and context.area.type == 'VIEW_3D':
        region = next((region for region in context.area.regions if region.type == 'WINDOW'), None)
        if region:
            with context.temp_override(region=region):
                bpy.ops.view3d.view_all(center=False)


def replay_snapshot(folder):
    """Read motion and results exclusively from the selected workbench archive."""
    directory = Path(folder).expanduser().resolve()
    inputs = directory / 'inputs'
    status_path = directory / 'run.json'
    status = json.loads(status_path.read_text(encoding='utf-8-sig')) if status_path.is_file() else {}
    if status.get('status', 'complete') != 'complete':
        raise ValueError('请选择已完成的算例文件夹。')
    manifest = directory / 'model.json'
    if not manifest.is_file():
        manifest = inputs / 'model.json'
    if not manifest.is_file():
        raise ValueError('算例缺少模型清单 model.json，请选择包含完整输入和结果的算例目录。')
    model = json.loads(manifest.read_text(encoding='utf-8-sig'))
    if model.get('schema_version') != 2:
        raise ValueError('此版模型清单暂不支持回放。')
    cables = model['cables']
    anchors = {entry['id']: entry['vertex'] for entry in model['anchors']}
    with np.load(inputs / 'kinematics.npz', allow_pickle=False) as motion:
        reference = int(motion['reference_frames'][1])
        records, rigid = {}, []
        frames = cycles = times = None
        for cable in cables:
            for span in cable['spans']:
                key = span['id']
                if not re.fullmatch('[A-Za-z0-9_][A-Za-z0-9_-]{0,63}', key) or key in records:
                    raise ValueError('算例线段 ID 重复或无效。')
                entry = records[key] = dict(name=span['name'], cable=cable['name'], kind=span['type'])
                if span['type'] == 'fixed':
                    entry.update(diameter=cable['diameter_mm']/1000, start=anchors[span['from']], end=anchors[span['to']])
                    continue
                with np.load(directory / (key + '.npz'), allow_pickle=False) as result:
                    if result['span'].item() != key:
                        raise ValueError(f'「{key}」的保存结果与线段 ID 不一致。')
                    timeline = [result[field] for field in ('frames', 'cycle', 'times_s')]
                    if frames is None:
                        frames, cycles, times = timeline
                    elif not all(np.array_equal(saved, expected) for saved, expected in zip(timeline, (frames, cycles, times))):
                        raise ValueError(f'「{key}」与其他线段的保存帧不一致。')
                    entry.update(diameter=float(result['diameter_m']), points=result['centerline' if 'centerline' in result else 'nodes'])
        if (frames is None or not frames.size or frames.ndim != 1 or frames.shape != cycles.shape or frames.shape != times.shape
                or not np.all(np.diff(times) > 0.) or not np.all(np.isfinite(times)) or not np.all(frames == np.rint(frames))
                or not np.all(cycles == np.rint(cycles)) or not np.all(cycles[1:] >= cycles[:-1])):
            raise ValueError('算例缺少可回放的运动帧或时间顺序无效。')
        source = motion['frames']
        rows = np.searchsorted(source, frames)
        if np.any(rows >= len(source)) or not np.array_equal(source[rows], frames):
            raise ValueError('保存帧与算例中的运动文件不一致。')
        paths = motion['paths']
        for entry in records.values():
            if entry['kind'] == 'fixed':
                entry['points'] = paths[rows, entry['start']:entry['end']+1]
            coords = entry['points']
            if (coords.ndim != 3 or coords.shape[0] != len(frames) or coords.shape[1] < 2 or coords.shape[2] != 3
                    or not np.isfinite(coords).all() or not 0 < entry['diameter'] < math.inf):
                raise ValueError(f'「{entry["name"]}」缺少有效的逐帧中心线或外径。')
        for kind, filename in (('part', 'rigid_meshes.npz'), ('fixture', 'fixture_meshes.npz')):
            names = motion[kind + '_names']
            matrices = motion[kind + '_world'][rows]
            if matrices.shape != (len(frames), len(names), 4, 4) or not np.isfinite(matrices).all():
                raise ValueError(f'{filename} 缺少对应的运动矩阵。')
            with np.load(inputs / filename, allow_pickle=False) as meshes:
                if not np.array_equal(meshes[kind + '_names'], names):
                    raise ValueError(f'{filename} 的网格名称与运动文件不一致。')
                for index, name in enumerate(names):
                    vertices, faces = meshes[f'vertices_{index}'], meshes[f'triangles_{index}']
                    if (vertices.ndim != 2 or vertices.shape[1] != 3 or not np.isfinite(vertices).all()
                            or faces.ndim != 2 or faces.shape[1] != 3 or faces.dtype.kind not in 'ui' or not len(faces)
                            or faces.min() < 0 or faces.max() >= len(vertices)):
                        raise ValueError(f'「{name}」的顶点或面数据无效。')
                    rigid.append(dict(name=str(name), kind=kind, vertices=vertices, faces=faces, world=matrices[:, index]))
        source_time = motion['times_s']
        fps = (source[1]-source[0])/(source_time[1]-source_time[0])
    return dict(name=status.get('name') or model['name'], reference=reference, fps=float(fps), frames=frames.astype(int),
                cycles=cycles.astype(int), times=times, records=records, meshes=rigid)


def animation_channel(obj, path, index, frames, values):
    animation = obj.animation_data_create()
    if not animation.action:
        animation.action = bpy.data.actions.new('Chrono · ' + obj.name)
    curve = animation.action.fcurve_ensure_for_datablock(obj, path, index=index)
    curve.keyframe_points.add(len(frames))
    curve.keyframe_points.foreach_set('co', np.column_stack((frames, values)).astype(np.float32).ravel())
    for point in curve.keyframe_points:
        point.interpolation = 'LINEAR'
    curve.update()


def replay_cable(collection, key, entry, material, frames):
    coords = np.ascontiguousarray(entry['points'], dtype=np.float32)
    data = bpy.data.curves.new(entry['name'], 'CURVE')
    data.dimensions, data.bevel_depth, data.bevel_resolution = '3D', entry['diameter']/2, 3
    data.use_fill_caps = True
    data.materials.append(material)
    spline = data.splines.new('POLY')
    spline.points.add(coords.shape[1]-1)
    spline.points.foreach_set('co', np.column_stack((coords[0], np.ones(len(coords[0]), dtype=np.float32))).ravel())
    obj = bpy.data.objects.new(entry['name'], data)
    collection.objects.link(obj)
    obj['chrono_span_id'] = key
    obj['线缆'] = entry['cable']
    obj['类型'] = '固定段' if entry['kind'] == 'fixed' else '活动段'
    if len(frames) > 1 and not np.all(coords == coords[0]):
        obj.shape_key_add(name='初始姿态', from_mix=False)
        keys = data.shape_keys
        keys.use_relative = False
        times = [0.]
        for frame, points in zip(frames[1:], coords[1:]):
            shape = obj.shape_key_add(name=f'F{frame}', from_mix=False)
            shape.interpolation = 'KEY_LINEAR'
            shape.data.foreach_set('co', points.ravel())
            times.append(shape.frame)
        animation_channel(keys, 'eval_time', 0, frames, times)
    return obj


def replay_body(collection, entry, material, frames, index):
    data = bpy.data.meshes.new(entry['name'])
    data.from_pydata(entry['vertices'].tolist(), [], entry['faces'].tolist())
    data.materials.append(material)
    obj = bpy.data.objects.new(entry['name'], data)
    collection.objects.link(obj)
    obj['chrono_mesh_index'] = index
    obj['类型'] = '结构' if entry['kind'] == 'part' else '夹具'
    obj.rotation_mode = 'QUATERNION'
    transforms = [Matrix(matrix).decompose() for matrix in entry['world']]
    obj.location, obj.rotation_quaternion, obj.scale = transforms[0]
    for name, sequence in zip(('location', 'rotation_quaternion', 'scale'), zip(*transforms)):
        components = np.array(sequence, dtype=np.float64)
        if name == 'rotation_quaternion':
            dots = (components[1:] * components[:-1]).sum(axis=1)
            components[1:] *= np.cumprod(np.where(dots < 0, -1., 1.))[:, None]
        for axis, values in enumerate(components.T):
            if np.any(values != values[0]):
                animation_channel(obj, name, axis, frames, values)
    return obj


def import_run(context, folder, view_frame=None):
    result = replay_snapshot(folder)
    source, cycles = result['frames'], result['cycles']
    first = max(0, int(source[0]))
    frames = np.arange(first, first + len(source))
    if len(frames) > 104858 or int(frames[-1]) > bpy.types.Scene.bl_rna.properties['frame_end'].hard_max:
        raise ValueError('回放超出 Blender 绝对形态键或时间轴范围，请用较短工况。')
    default = np.flatnonzero(source == result['reference'])
    frame = first + int(default[0]) if len(default) else first
    if view_frame is not None:
        if not first <= view_frame <= frames[-1]:
            raise ValueError('指定帧超出算例的回放范围。')
        frame = view_frame
    original = context.scene
    scene = bpy.data.scenes.new('Chrono · ' + result['name'])
    try:
        context.window.scene = scene
        scene.unit_settings.system = 'METRIC'
        scene.unit_settings.length_unit = 'MILLIMETERS'
        scene.frame_start, scene.frame_end = first, int(frames[-1])
        scene.render.fps = max(1, round(result['fps']))
        scene.render.fps_base = scene.render.fps / result['fps']
        scene['chrono_source_frames'] = source.tolist()
        scene['chrono_cycles'] = cycles.tolist()
        scene['chrono_times_s'] = result['times'].tolist()
        scene['chrono_run'] = result['name']
        for row, number in enumerate(frames):
            if row == 0 or cycles[row] != cycles[row-1] or source[row] == result['reference']:
                scene.timeline_markers.new(f'第 {cycles[row]} 轮 · 源 F{source[row]}', frame=int(number))
        groups = {}

        def group(key, name):
            if key not in groups:
                groups[key] = bpy.data.collections.new(name)
                scene.collection.children.link(groups[key])
            return groups[key]

        colors = ((.95, .23, .045), (.42, .085, .8), (.015, .43, .79), (.92, .48, .03), (.82, .08, .22))
        materials = {'part': preview_material('结构 · 蓝灰', (.27, .36, .48)),
                     'fixture': preview_material('夹具 · 黄铜', (.82, .43, .085)),
                     'fixed': preview_material('固定走线 · 绿', (.05, .55, .27))}
        for index, entry in enumerate(result['meshes']):
            kind = entry['kind']
            collection = group(kind, '结构' if kind == 'part' else '夹具')
            replay_body(collection, entry, materials[kind], frames, index)
        index = 0
        for key, entry in result['records'].items():
            material = materials['fixed']
            if entry['kind'] != 'fixed':
                material = preview_material(entry['name'], colors[index % len(colors)])
                index += 1
            collection = group(('line', entry['cable']), '线缆 · ' + entry['cable'])
            replay_cable(collection, key, entry, material, frames)
        scene.frame_set(frame)
        focus_view(context)
    except Exception:
        context.window.scene = original
        bpy.data.scenes.remove(scene)
        raise
    return scene


class CHRONO_OT_import_run(bpy.types.Operator):
    """选择工作台的已完成算例目录，在独立新场景中回放全部保存姿态"""
    bl_idname = 'chrono.import_run'
    bl_label = '导入算例到新场景'
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        model = context.scene.chrono_model
        try:
            if not model.run_folder.strip():
                raise ValueError('请选择工作台「打开结果文件夹」对应的算例目录。')
            scene = import_run(context, bpy.path.abspath(model.run_folder))
        except (OSError, ValueError, KeyError, IndexError, TypeError, RuntimeError, MemoryError) as error:
            model.status, model.failed = f'无法导入回放。{error}', True
            self.report({'ERROR'}, model.status)
            return {'CANCELLED'}
        self.report({'INFO'}, f'已导入「{scene.name}」全部 {len(scene["chrono_source_frames"])} 帧，空格播放。')
        return {'FINISHED'}


class CHRONO_OT_package(bpy.types.Operator):
    """检查首帧绑定、夹点顺序及所有采样姿态。导出目标需要为空"""
    bl_idname = 'chrono.package'
    bl_label = '检查或导出模型'
    write: BoolProperty(default=False)

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        model = context.scene.chrono_model
        try:
            if self.write:
                if not model.directory.strip():
                    raise ValueError('请选择空目录或填写新文件夹路径。')
                folder = Path(bpy.path.abspath(model.directory)).expanduser()
                if not folder.is_absolute():
                    raise ValueError('请填写完整路径或用文件夹按钮选择目录。')
                manifest = export_scene(context, folder)
                text = f'已导出 {len(manifest["cables"])} 条线缆到 {folder}'
            else:
                manifest, motion, parts, fixtures = collect_scene(context)
                total = sum(span['type'] == 'flexible' for cable in manifest['cables'] for span in cable['spans'])
                faces = sum(len(value) for archive in (parts, fixtures) for name, value in archive.items() if name.startswith('triangles_'))
                text = f'检查通过。{len(manifest["cables"])} 条线缆，{total} 个活动段，{len(motion["frames"])} 个姿态，{faces} 个碰撞及夹具三角面。'
        except (ValueError, RuntimeError, OSError, MemoryError) as error:
            model.status, model.failed = str(error) or '内存不足，请缩短运动范围或降低采样频率。', True
            self.report({'ERROR'}, model.status)
            return {'CANCELLED'}
        model.status, model.failed = text, False
        self.report({'INFO'}, text)
        return {'FINISHED'}


class CHRONO_UL_bindings(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index, flt_flag):
        if not item.obj:
            layout.label(text='请重新指定物体', icon='ERROR')
        elif hasattr(item, 'anchors'):
            layout.label(text=item.name, icon='CURVE_DATA', translate=False)
            layout.label(text=f'{len(item.anchors)} 个夹点')
        elif hasattr(item, 'constraint'):
            layout.label(text=item.name, icon='EMPTY_AXIS', translate=False)
            layout.label(text='段内导向' if item.role == 'guide' else dict((key, name) for key, name, _ in CONSTRAINTS)[item.constraint])
        else:
            layout.label(text=item.obj.name, icon='MESH_DATA', translate=False)
            if item.kind == 'fixture':
                layout.label(text=item.owner.name if item.owner else '未关联', icon='LINKED' if item.owner else 'UNLINKED', translate=False)
            else:
                layout.label(text='结构')


def button(layout, action, text, icon='ADD', hint=''):
    op = layout.operator('chrono.edit', text=text, icon=icon)
    op.action, op.hint = action, hint or text


def list_rows(layout, data, collection, index):
    rows = min(4, max(2, len(getattr(data, collection))))
    layout.template_list('CHRONO_UL_bindings', collection, data, collection, data, index, rows=rows)


def subpanel(layout, key, title, closed=False):
    header, body = layout.panel('chrono_' + key, default_closed=closed)
    header.label(text=title)
    if body:
        body.use_property_split = True
        body.use_property_decorate = False
    return body


class CHRONO_PT_workbench(bpy.types.Panel):
    bl_label = '线缆工作台'
    bl_idname = 'CHRONO_PT_workbench'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Chrono'

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        model = scene.chrono_model
        cable = current_cable(model)
        if 'chrono_source_frames' in scene:
            row = scene.frame_current - scene.frame_start
            layout.label(text='Chrono 求解回放', icon='SCENE_DATA')
            if 0 <= row < len(scene['chrono_source_frames']):
                layout.label(text=f'第 {scene["chrono_cycles"][row]} 轮 · 源 F{scene["chrono_source_frames"][row]} · {scene["chrono_times_s"][row]:.3f} s')
            layout.label_multiline(text='空格播放。切回原场景可继续编辑模型。')
        if context.mode != 'OBJECT':
            layout.label(text='请回到物体模式编辑绑定。', icon='INFO')
        if model.status:
            message = layout.box()
            message.alert = model.failed
            message.label_multiline(text=model.status, icon='ERROR' if model.failed else 'INFO', translate=False)
        body = subpanel(layout, 'import', '导入已完成的算例', bool(cable))
        if body:
            body.prop(model, 'run_folder', text='')
            body.operator('chrono.import_run', icon='APPEND_BLEND')
        if 'chrono_source_frames' in scene:
            return
        body = subpanel(layout, 'examples', '示例 · 创建独立场景', bool(cable))
        if body:
            body.prop(model, 'example', text='')
            body.operator('chrono.create_example', icon='SCENE_DATA')
        body = subpanel(layout, 'motion', '1   模型与运动')
        if body:
            body.prop(model, 'name')
            body.prop(scene, 'frame_start', text='首帧')
            body.prop(scene, 'frame_end', text='末帧')
            body.prop(model, 'reference_frame')
            body.prop(model, 'subframes')
            body.label(text=f'{scene.render.fps/scene.render.fps_base:g} 帧/秒   ·   1 BU = {scene.unit_settings.scale_length:g} m')
        body = subpanel(layout, 'cables', '2   线缆与材料')
        if body:
            row = body.row(align=True)
            button(row, 'cable', '添加所选中心线')
            if cable:
                button(row, 'delete_cable', '', 'REMOVE', '移除当前线缆绑定，保留场景物体')
                list_rows(body, model, 'cables', 'active_cable')
                for field in ('name', 'obj', 'follow', 'reverse', 'diameter_mm', 'young_mpa', 'density', 'poisson'):
                    body.prop(cable, field)
            else:
                body.label_multiline(text='选择开放贝塞尔曲线、多段线或无面边链。各条线缆独立绑定。')
        if cable:
            body = subpanel(layout, 'anchors', '3   夹点与分段')
            if body:
                if not cable.anchors:
                    button(body, 'endpoints', '自动创建首尾夹点', 'EMPTY_AXIS')
                row = body.row(align=True)
                button(row, 'bind', '绑定所选物体')
                if cable.anchors:
                    button(row, 'delete_anchor', '', 'REMOVE', '移除选中夹点绑定，保留场景物体')
                button(body, 'cursor', '在靠近游标处创建', 'SNAP_VERTEX', '按 3D 游标位置选首帧走线上最近的采样点')
                row = body.row(align=True)
                row.prop(cable, 'point_index', text='采样点序号')
                button(row, 'point', '创建')
                if cable.anchors:
                    list_rows(body, cable, 'anchors', 'active_anchor')
                    button(body, 'sort', '按首帧走线排序', 'SORT_ASC')
                    point = selected(cable.anchors, cable.active_anchor)
                    if point:
                        for field in ('name', 'obj', 'axis', 'role'):
                            body.prop(point, field)
                        button(body, 'parent', '跟随所选父物体', 'LINKED', '给无父级的夹点设父级，保持首帧世界变换')
                        if point.role == 'end':
                            body.prop(point, 'constraint')
                            body.label_multiline(text='以下设置从本夹点延伸至下一端点，末端忽略。')
                            body.prop(point, 'kind')
                            body.prop(point, 'span_name')
                            if point.kind == 'flexible':
                                body.prop(point, 'length_mm')
                                body.label(text='填 0 时采用首帧中心线弧长。')
                        else:
                            body.label_multiline(text='活动段内为滑动导向，固定段内为随动走线点。')
        body = subpanel(layout, 'surfaces', '4   结构与夹具', True)
        if body:
            row = body.row(align=True)
            button(row, 'part', '结构')
            button(row, 'fixture', '夹具')
            if model.surfaces:
                button(row, 'delete_surface', '', 'REMOVE', '移除所选绑定，保留网格物体')
                list_rows(body, model, 'surfaces', 'active_surface')
                if any(item.kind == 'fixture' and item.obj and not item.owner for item in model.surfaces):
                    button(body, 'match_fixtures', '补全未关联夹具', 'LINKED',
                           '对所有未关联夹具，优先查找父级中的夹点，再尝试首帧包围盒中的唯一夹点。保留已有绑定')
                entry = selected(model.surfaces, model.active_surface)
                if entry:
                    body.prop(entry, 'obj')
                    body.prop(entry, 'kind')
                    if entry.kind == 'fixture':
                        body.prop(entry, 'owner')
                        if entry.owner:
                            body.prop(entry, 'exclusion_mm')
                            body.prop(model, 'show_exclusion')
                            if model.show_exclusion:
                                sections, hint = exclusion_preview(context, entry)
                                if scene.frame_current != scene.frame_start or scene.frame_subframe:
                                    button(body, 'first_frame', f'转到首帧 F{scene.frame_start}', 'REW')
                                elif sections and not context.space_data.overlay.show_overlays:
                                    hint = '请打开视图叠加层以显示安装排除。'
                                body.label_multiline(text=hint, icon='INFO', translate=False)
                        else:
                            body.label_multiline(text='未关联夹点，保留全部检查。可手动选择已绑定的夹点。')
            else:
                body.label_multiline(text='多选网格后添加。夹具自动匹配所属夹点，请核对安装排除。')
        body = subpanel(layout, 'output', '5   检查与导出')
        if body:
            body.prop(model, 'tolerance_mm')
            button(body, 'repair', '修复复制 ID', 'FILE_REFRESH')
            body.operator('chrono.package', text='检查模型', icon='CHECKMARK').write = False
            body.prop(model, 'directory', text='')
            body.operator('chrono.package', text='导出模型包', icon='EXPORT').write = True


CLASSES = (CHRONO_PG_anchor, CHRONO_PG_cable, CHRONO_PG_surface, CHRONO_PG_model, CHRONO_OT_edit,
           CHRONO_OT_example, CHRONO_OT_package, CHRONO_OT_import_run, CHRONO_UL_bindings, CHRONO_PT_workbench)
EXCLUSION_HANDLER = None


def register():
    global EXCLUSION_HANDLER
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Object.chrono_binding_id = StringProperty()
    bpy.types.Scene.chrono_model = PointerProperty(type=CHRONO_PG_model)
    if not bpy.app.background:
        EXCLUSION_HANDLER = bpy.types.SpaceView3D.draw_handler_add(draw_exclusion, (), 'WINDOW', 'POST_VIEW')


def unregister():
    global EXCLUSION_HANDLER
    if EXCLUSION_HANDLER is not None:
        bpy.types.SpaceView3D.draw_handler_remove(EXCLUSION_HANDLER, 'WINDOW')
        EXCLUSION_HANDLER = None
    del bpy.types.Scene.chrono_model
    del bpy.types.Object.chrono_binding_id
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)


if __name__ == '__main__':
    register()
