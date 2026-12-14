"""SMC contacts between flexible beams and against prescribed rigid geometry."""

from dataclasses import dataclass
import math

import numpy as np


BVH_MARGIN = .0001


@dataclass(frozen=True)
class ContactLaw:
    kn: float
    gn: float
    mu: float
    kt: float
    gt: float

    def material(self, ch):
        material = ch.ChContactMaterialSMC()
        material.SetFriction(self.mu)
        material.SetRestitution(0.)
        material.SetKn(self.kn)
        material.SetGn(self.gn)
        material.SetKt(self.kt)
        material.SetGt(self.gt)
        return material

    def metadata(self):
        return dict(normal_stiffness_N_m=self.kn, normal_damping_s_inv=self.gn,
                    friction_coefficient=self.mu, tangential_stiffness_N_m=self.kt,
                    tangential_damping_s_inv=self.gt)


def fixture_material_callback(ch, law):
    """Assign the fixture law after Chrono combines the two surface materials."""
    class FixtureMaterial(ch.AddContactCallback):
        def OnAddContact(self, info, material):
            for model in (info.modelA, info.modelB):
                if model.GetFamily() == 1 and model.GetContactable().GetPhysicsItem().GetTag() < 0:
                    mixed = ch.CastToChContactMaterialCompositeSMC(material)
                    mixed.kn, mixed.gn, mixed.mu_eff = law.kn, law.gn, law.mu
                    mixed.kt, mixed.gt = law.kt, law.gt
                    break

    return FixtureMaterial()


def projected_arc(points, arc, target):
    """Project a sliding support onto the current polyline of contact nodes."""
    edges = np.diff(points, axis=0)
    lengths = np.diff(arc)
    fraction = np.sum((target - points[:-1]) * edges, axis=1) / np.maximum(lengths**2, 1.e-24)
    fraction = np.clip(fraction, 0., 1.)
    error = points[:-1] + fraction[:, None] * edges - target
    nearest = np.argmin(np.sum(error**2, axis=1))
    return arc[nearest] + fraction[nearest] * lengths[nearest]


class FixtureExclusions:
    """Exclude only the matching span's installed nodes from a particular fixture."""

    def __init__(self, model, positions, origin):
        anchors = {item['id']: (index, item['constraint']) for index, item in enumerate(model['anchors'])}
        self.mounts = []
        for index, fixture in enumerate(model['fixtures'], 1):
            owner = fixture.get('anchor_id')
            if not owner or not fixture['exclusion_mm']:
                continue
            point, kind = anchors[owner]
            if kind != 'free':
                trajectory = positions[:, point] - origin if kind == 'sliding' else None
                self.mounts.append((-index, owner, trajectory, fixture['exclusion_mm']/1000))
        self.beams = []
        self.excluded = {}

    def add_beam(self, tag, span, nodes):
        anchors = {span['from'], span['to'], *span['guides']}
        matches = [(fixture, 0 if owner == span['from'] else -1, trajectory, width)
                   for fixture, owner, trajectory, width in self.mounts if owner in anchors]
        if matches:
            indices = np.array([node.GetIndex() for node in nodes])
            self.beams.append((tag, nodes, indices, matches))

    def advance(self, previous, following, fraction):
        for tag, nodes, indices, matches in self.beams:
            points = np.array([(pos.x, pos.y, pos.z) for pos in (node.GetPos() for node in nodes)])
            arc = np.r_[0., np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
            for fixture, end, trajectory, width in matches:
                center = arc[end]
                if trajectory is not None:
                    target = (1. - fraction)*trajectory[previous] + fraction*trajectory[following]
                    center = projected_arc(points, arc, target)
                self.excluded[tag, fixture] = set(indices[np.abs(arc - center) < width])


class CableContacts:
    """Manage separate collision surfaces for the beams and rigid structure."""

    def __init__(self, ch, fea, system, origin, data, matrix_to_quaternion, *, model, cables,
                 directory, law, fixture_directory, fixture_law):
        self.ch = ch
        self.fea = fea
        self.system = system
        self.cables = cables
        self.structure = directory is not None and len(data.get('part_names', ())) > 0
        self.fixtures = fixture_directory is not None and len(data.get('fixture_names', ())) > 0
        self.law = law
        self.fixture_law = fixture_law
        self.exclusions = None
        self.beams = {}
        self.cable_load = None
        self.bodies = []

        system.SetCollisionSystemType(ch.ChCollisionSystem.Type_BULLET)
        # A positive BVH margin enables this Bullet triangle interaction and is
        # added to the reported penetration. Compensate it in the node radius.
        ch.ChCollisionModel.SetDefaultSuggestedEnvelope(0.)
        ch.ChCollisionModel.SetDefaultSuggestedMargin(BVH_MARGIN)
        system.UseMaterialProperties(False)
        system.SetContactForceModel(ch.ChSystemSMC.Hooke)
        friction = ((self.structure or cables) and law.mu) or (self.fixtures and fixture_law.mu)
        system.SetTangentialDisplacementModel(ch.ChSystemSMC.OneStep if friction else ch.ChSystemSMC._None)
        system.SetContactStiff(False)
        self.material = (law if self.structure or cables else fixture_law).material(ch)
        self.previous_pose = None
        self.report = contact_report(ch, fixture_law.mu)
        if self.structure:
            self._load_bodies(data, directory / 'rigid_meshes.npz', 'part', origin, matrix_to_quaternion)
        if self.fixtures:
            if data['fixture_names'].tolist() != [item['name'] for item in model['fixtures']]:
                raise ValueError('夹具顺序与模型清单不匹配。')
            self.exclusions = FixtureExclusions(model, data['anchor_positions'], origin)
            self._load_bodies(data, fixture_directory / 'fixture_meshes.npz', 'fixture', origin, matrix_to_quaternion)
            if self.structure or cables:
                self.material_filter = fixture_material_callback(ch, fixture_law)
                system.GetContactContainer().RegisterAddContactCallback(self.material_filter)

    def vec(self, point):
        return self.ch.ChVector3d(*map(float, point))

    def add_beam(self, mesh, nodes, radius, span):
        if self.bodies:
            if radius <= BVH_MARGIN:
                raise ValueError('计算结构或夹具接触时，线缆外径需大于 0.2 mm。')
            surface = self.fea.ChContactSurfaceNodeCloud(self.material, mesh)
            surface.DisableSelfCollisions(2)
            for node in nodes:
                surface.AddNode(node, radius - BVH_MARGIN)
            mesh.AddContactSurface(surface)
            if self.exclusions:
                self.exclusions.add_beam(mesh.GetTag(), span, nodes)
        if self.cables:
            capsules = self.fea.ChContactSurfaceMesh(self.material, mesh)
            capsules.AddFacesFromBoundary(mesh, radius)
            mesh.AddContactSurface(capsules)
            self.beams[mesh.GetTag()] = nodes, radius

    def configure_filters(self, spans):
        adjoining = {}
        for tag, (first, second) in enumerate(zip(spans, spans[1:]), 1):
            if first['to'] == second['from']:
                nodes, radius = self.beams[tag]
                adjoining[tag, tag+1] = nodes[-1], radius + self.beams[tag+1][1]
        if self.cables:
            from chrono_segment_contact import beam_contact_load
            self.cable_load = beam_contact_load(self.ch, self.fea, self.system, self.material, self.beams, adjoining)
        self.filters = cable_contact_filter(self.ch, self.fea, self.system, self.cable_load, self.exclusions)

    def _load_bodies(self, data, path, kind, origin, matrix_to_quaternion):
        ch = self.ch
        transforms = data[f'{kind}_world']
        positions = transforms[:, :, :3, 3] - origin
        u, _, v = np.linalg.svd(transforms[:, :, :3, :3])
        rotations = u @ v
        if not np.allclose(np.linalg.det(rotations), 1, atol=1.e-8):
            raise ValueError('Expected proper rigid part transforms for contact.')
        mesh_transform = np.swapaxes(rotations, -2, -1) @ transforms[:, :, :3, :3]
        if np.max(np.abs(mesh_transform - mesh_transform[0])) > 5.e-6:
            raise ValueError('A prescribed contact surface changes scale during motion.')
        quaternions = np.array([
            [matrix_to_quaternion(rotation) for rotation in sample]
            for sample in rotations
        ])
        dots = (quaternions[:-1] * quaternions[1:]).sum(axis=-1, keepdims=True)
        quaternions[1:] *= np.cumprod(np.where(dots < 0, -1., 1.), axis=0)
        self.positions = np.concatenate((self.positions, positions), axis=1) if self.bodies else positions
        self.quaternions = np.concatenate((self.quaternions, quaternions), axis=1) if self.bodies else quaternions

        names = data[f'{kind}_names']
        with np.load(path, allow_pickle=False) as geometry:
            if not np.array_equal(geometry[f'{kind}_names'], names):
                raise ValueError(f'{path.name} 网格顺序与运动输入不匹配。')
            for i, name in enumerate(names):
                vertices = geometry[f'vertices_{i}'] @ mesh_transform[0, i].T
                triangles = geometry[f'triangles_{i}']
                coords = [self.vec(vertex) for vertex in vertices]
                soup = ch.ChTriangleMeshSoup()
                for a, b, c in triangles:
                    soup.AddTriangle(coords[a], coords[b], coords[c])
                if soup.GetNumTriangles() != len(triangles):
                    raise RuntimeError(f'Rigid mesh omitted triangles in {name}.')
                body = ch.ChBody()
                body.SetTag(-i-1 if kind == 'fixture' else 0)
                body.SetName(str(name))
                body.SetFixed(True)
                body.AddCollisionShape(ch.ChCollisionShapeTriangleMesh(self.material, soup, True, False, 0.))
                body.GetCollisionModel().SetFamily(1)
                body.GetCollisionModel().DisallowCollisionsWith(1)
                body.EnableCollision(True)
                self.system.Add(body)
                self.bodies.append(body)

    def advance(self, previous, following, fraction, dt):
        if not self.bodies:
            return
        if self.exclusions:
            self.exclusions.advance(previous, following, fraction)
        position = (1. - fraction)*self.positions[previous] + fraction*self.positions[following]
        q_now = self.quaternions[previous]
        q_next = self.quaternions[following]
        same_hemisphere = np.einsum('ij,ij->i', q_now, q_next) >= 0
        q_next = np.where(same_hemisphere[:, None], q_next, -q_next)
        quaternion = (1. - fraction)*q_now + fraction*q_next
        quaternion /= np.linalg.norm(quaternion, axis=1)[:, None]
        rotations = [self.ch.ChQuaterniond(*map(float, q)) for q in quaternion]
        if self.previous_pose is None:
            previous_pos, previous_rot = position, rotations
        else:
            previous_pos, previous_rot = self.previous_pose
        for body, p, last_p, rotation, last_rotation in zip(
                self.bodies, position, previous_pos, rotations, previous_rot):
            body.SetPos(self.vec(p))
            body.SetRot(rotation)
            body.SetPosDt(self.vec((p - last_p)/dt))
            angular = rotation * last_rotation.GetConjugate()
            if angular.e0 < 0.:
                angular = -angular
            body.SetAngVelParent(angular.GetRotVec()/dt)
        self.previous_pose = position, rotations

    def sample(self):
        self.report.reset()
        self.system.GetContactContainer().ReportAllContacts(self.report)
        if self.cable_load is not None:
            if self.cable_load.error:
                raise RuntimeError(self.cable_load.error)
            self.report.metrics.update(self.cable_load.metrics)

    def collect(self, tag):
        channels = (('rigid', self.structure), ('cable', self.cables), ('fixture', self.fixtures))
        return tuple(value for kind, enabled in channels if enabled
                     for value in self.report.metrics.get((tag, kind), (0.,) * (5 if kind == 'fixture' else 4)))


def contact_report(ch, fixture_friction):
    class ContactReport(ch.ReportContactCallback):
        def __init__(self):
            super().__init__()
            self.reset()

        def reset(self):
            self.metrics = {}

        def OnReportContact(self, point_a, point_b, plane, distance, radius, force,
                            torque, contact_a, contact_b, offset):
            tags = {item.GetPhysicsItem().GetTag() for item in (contact_a, contact_b)}
            spans = [tag for tag in tags if tag > 0]
            kind = 'fixture' if min(tags) < 0 else 'cable' if len(spans) == 2 else 'rigid'
            magnitude = force.Length()
            for tag in spans:
                values = self.metrics.setdefault((tag, kind), [0.] * (5 if kind == 'fixture' else 4))
                values[0] += 1
                values[1] = max(values[1], -1000*distance)
                values[2] = max(values[2], magnitude)
                values[3] += magnitude
                if kind == 'fixture' and fixture_friction:
                    values[4] = max(values[4], math.hypot(force.y, force.z))
            return True

    return ContactReport()


def cable_contact_filter(ch, fea, system, cable_load, exclusions):
    """Keep segment capsules and rigid-mesh point contacts on disjoint channels."""
    class CablePairs(ch.BroadphaseCallback):
        def OnBroadphase(self, first, second):
            families = first.GetFamily(), second.GetFamily()
            if 0 not in families:
                return True
            if families != (0, 0):
                return False
            cable_load.enqueue(first.GetContactable(), second.GetContactable())
            return False

    class InstalledNodes(ch.NarrowphaseCallback):
        def OnNarrowphase(self, info):
            first, second = info.modelA, info.modelB
            body, cloud = (first, second) if first.GetFamily() == 1 else (second, first)
            point = cloud.GetContactable()
            key = point.GetPhysicsItem().GetTag(), body.GetContactable().GetPhysicsItem().GetTag()
            excluded = exclusions.excluded.get(key)
            if not excluded:
                return True
            node = fea.CastToChContactNodeXYZRot(point).GetNode()
            return node.GetIndex() not in excluded

    callback = CablePairs() if cable_load is not None else None
    installed = InstalledNodes() if exclusions and exclusions.beams else None
    if callback:
        system.GetCollisionSystem().RegisterBroadphaseCallback(callback)
    if installed:
        system.GetCollisionSystem().RegisterNarrowphaseCallback(installed)
    return callback, installed
