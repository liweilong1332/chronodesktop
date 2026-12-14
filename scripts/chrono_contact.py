"""SMC contacts between flexible beams and against prescribed rigid geometry."""

import numpy as np


BVH_MARGIN = .0001


class CableContacts:
    """Manage separate collision surfaces for the beams and rigid structure."""

    def __init__(self, ch, fea, system, origin, directory, data, matrix_to_quaternion, *,
                 stiffness, damping, cables,
                 friction=0., tangent_stiffness=0., tangent_damping=0.):
        self.ch = ch
        self.fea = fea
        self.system = system
        self.cables = cables
        self.end_nodes = {}
        self.bodies = []

        system.SetCollisionSystemType(ch.ChCollisionSystem.Type_BULLET)
        # A positive BVH margin enables this Bullet triangle interaction and is
        # added to the reported penetration. Compensate it in the node radius.
        ch.ChCollisionModel.SetDefaultSuggestedEnvelope(0.)
        ch.ChCollisionModel.SetDefaultSuggestedMargin(BVH_MARGIN)
        system.UseMaterialProperties(False)
        system.SetContactForceModel(ch.ChSystemSMC.Hooke)
        system.SetTangentialDisplacementModel(ch.ChSystemSMC.OneStep if friction else ch.ChSystemSMC._None)
        system.SetContactStiff(False)
        material = ch.ChContactMaterialSMC()
        material.SetFriction(friction)
        material.SetRestitution(0.)
        material.SetKn(stiffness)
        material.SetGn(damping)
        # Explicit Hooke scales each material damping rate by the contact effective mass.
        # OneStep estimates tangential displacement from slip velocity times the step size.
        material.SetKt(tangent_stiffness if friction else 0.)
        material.SetGt(tangent_damping if friction else 0.)

        self.material = material
        self.previous_pose = None
        self.report = contact_report(ch)
        if directory is not None and len(data.get('part_names', ())):
            self._load_bodies(data, directory, origin, matrix_to_quaternion)

    def vec(self, point):
        return self.ch.ChVector3d(*map(float, point))

    def add_beam(self, mesh, nodes, radius):
        if self.bodies:
            if radius <= BVH_MARGIN:
                raise ValueError('结构接触的线缆半径必须大于碰撞网格余量。')
            surface = self.fea.ChContactSurfaceNodeCloud(self.material, mesh)
            surface.DisableSelfCollisions(2)
            for node in nodes:
                surface.AddNode(node, radius - BVH_MARGIN)
            mesh.AddContactSurface(surface)
        if self.cables:
            capsules = self.fea.ChContactSurfaceMesh(self.material, mesh)
            capsules.AddFacesFromBoundary(mesh, radius)
            mesh.AddContactSurface(capsules)
            self.end_nodes[mesh.GetTag()] = nodes[-1], radius

    def pair_beams(self, spans):
        adjoining = {}
        for tag, (first, second) in enumerate(zip(spans, spans[1:]), 1):
            if first['to'] == second['from']:
                node, radius = self.end_nodes[tag]
                adjoining[tag, tag+1] = node, radius + self.end_nodes[tag+1][1]
        self.filters = cable_contact_filter(self.ch, self.system, adjoining)

    def _load_bodies(self, data, directory, origin, matrix_to_quaternion):
        ch = self.ch
        transforms = data['part_world']
        self.positions = transforms[:, :, :3, 3] - origin
        u, _, v = np.linalg.svd(transforms[:, :, :3, :3])
        rotations = u @ v
        if not np.allclose(np.linalg.det(rotations), 1, atol=1.e-8):
            raise ValueError('Expected proper rigid part transforms for contact.')
        mesh_transform = np.swapaxes(rotations, -2, -1) @ transforms[:, :, :3, :3]
        if np.max(np.abs(mesh_transform - mesh_transform[0])) > 5.e-6:
            raise ValueError('A prescribed contact surface changes scale during motion.')
        self.quaternions = np.array([
            [matrix_to_quaternion(rotation) for rotation in sample]
            for sample in rotations
        ])
        dots = (self.quaternions[:-1] * self.quaternions[1:]).sum(axis=-1, keepdims=True)
        self.quaternions[1:] *= np.cumprod(np.where(dots < 0, -1., 1.), axis=0)

        with np.load(directory / 'rigid_meshes.npz', allow_pickle=False) as geometry:
            for i, name in enumerate(data['part_names']):
                vertices = geometry[f'vertices_{i}'] @ mesh_transform[0, i].T
                triangles = geometry[f'triangles_{i}']
                coords = [self.vec(vertex) for vertex in vertices]
                soup = ch.ChTriangleMeshSoup()
                for a, b, c in triangles:
                    soup.AddTriangle(coords[a], coords[b], coords[c])
                if soup.GetNumTriangles() != len(triangles):
                    raise RuntimeError(f'Rigid mesh omitted triangles in {name}.')
                body = ch.ChBody()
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

    def collect(self, tag):
        kinds = [kind for kind, enabled in (('rigid', self.bodies), ('cable', self.cables)) if enabled]
        return tuple(value for kind in kinds for value in self.report.metrics.get((tag, kind), (0, 0., 0., 0.)))


def contact_report(ch):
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
            kind = 'cable' if len(spans) == 2 else 'rigid'
            magnitude = force.Length()
            for tag in spans:
                values = self.metrics.setdefault((tag, kind), [0, 0., 0., 0.])
                values[0] += 1
                values[1] = max(values[1], -1000*distance)
                values[2] = max(values[2], magnitude)
                values[3] += magnitude
            return True

    return ContactReport()


def cable_contact_filter(ch, system, adjoining):
    """Keep segment capsules and rigid-mesh point contacts on disjoint channels."""
    class CablePairs(ch.BroadphaseCallback):
        def OnBroadphase(self, first, second):
            families = first.GetFamily(), second.GetFamily()
            if 0 not in families:
                return True
            if families != (0, 0):
                return False
            left, right = (model.GetContactable().GetPhysicsItem().GetTag() for model in (first, second))
            return left != right

    class SharedEnds(ch.NarrowphaseCallback):
        def OnNarrowphase(self, info):
            first, second = info.modelA, info.modelB
            if first.GetFamily() or second.GetFamily():
                return True
            left, right = (model.GetContactable().GetPhysicsItem().GetTag() for model in (first, second))
            shared = adjoining.get((min(left, right), max(left, right)))
            if shared is None:
                return True
            node, clearance = shared
            midpoint = (info.vpA + info.vpB)*.5
            return (midpoint - node.GetPos()).Length() > clearance

    callback = CablePairs()
    shared = SharedEnds() if adjoining else None
    system.GetCollisionSystem().RegisterBroadphaseCallback(callback)
    if shared:
        system.GetCollisionSystem().RegisterNarrowphaseCallback(shared)
    return callback, shared
