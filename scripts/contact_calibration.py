"""Check native Chrono SMC contacts and fit single-pair Hooke measurements."""

import argparse
import csv
import json
from pathlib import Path
import math
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from solve_chrono import CHRONO_INSTALL, chrono_api, orientation_quaternion
from chrono_contact import BVH_MARGIN, CableContacts, ContactLaw
from chrono_contact_fit import DYNAMIC, STATIC, calibrate, fit_normal
import numpy as np


def test_beam(ch, fea, elements=1, crossing=False):
    mesh = fea.ChMesh()
    mesh.SetTag(2 if crossing else 1)
    mesh.SetAutomaticGravity(False)
    nodes = []
    orientation = ch.QuatFromAngleZ(math.pi/2 if crossing else 0.)
    for x in np.linspace(.02, .03, elements + 1):
        point = ch.ChVector3d(.025, x-.025, .012) if crossing else ch.ChVector3d(x, 0., .005)
        node = fea.ChNodeFEAxyzrot(ch.ChFramed(point, orientation))
        node.SetMass(.001)
        mesh.AddNode(node)
        nodes.append(node)
    for start, end in zip(nodes, nodes[1:]):
        beam = fea.ChElementBeamEuler()
        beam.SetNodes(start, end)
        beam.SetSection(fea.ChBeamSectionEulerEasyCircular(.008,8e5,8e5/2.8,1500.))
        mesh.AddElement(beam)
    return mesh, nodes


def check_fixture(ch, fea, system, cables=False):
    """Slide a 6 mm exclusion along two nodes pressing into coincident plates by 1 mm."""
    model = {'anchors': [dict(id='eye', constraint='sliding')],
             'fixtures': [dict(name='shoe', anchor_id='eye', exclusion_mm=6.)]}
    poses = np.tile(np.eye(4), (3, 1, 1, 1))
    poses[:, 0, 2, 3] = .002
    poses[:, 0, 0, 3] = [0., .001, .002]
    positions = np.array([[[.02, 0., .005]], [[.025, 0., .005]], [[.03, 0., .005]]])
    data = dict(anchor_positions=positions, part_world=poses, fixture_world=poses,
                part_names=np.array(['base']), fixture_names=np.array(['shoe']))
    geometry = dict(vertices_0=np.array([[-.1, -.1, 0], [.1, -.1, 0], [.1, .1, 0], [-.1, .1, 0]]),
                    triangles_0=np.array([[0, 1, 2], [0, 2, 3]]))
    with TemporaryDirectory(prefix='chrono-fixture-') as folder:
        directory = Path(folder)
        np.savez(directory / 'rigid_meshes.npz', part_names=data['part_names'], **geometry)
        np.savez(directory / 'fixture_meshes.npz', fixture_names=data['fixture_names'], **geometry)
        contact = CableContacts(ch, fea, system, np.zeros(3), data, orientation_quaternion, model=model, cables=cables,
                                directory=directory, law=ContactLaw(300., 0., 0., 0., 0.),
                                fixture_directory=directory, fixture_law=ContactLaw(900., 0., .2, 5000., 0.))
    mesh, nodes = test_beam(ch, fea)
    spans = [{'from': 'eye', 'to': 'end', 'guides': []}]
    contact.add_beam(mesh, nodes, .004, spans[0])
    system.Add(mesh)
    if cables:
        second, other_nodes = test_beam(ch, fea, crossing=True)
        spans.append({'from': 'left', 'to': 'right', 'guides': []})
        contact.add_beam(second, other_nodes, .004, spans[1])
        system.Add(second)
    contact.configure_filters(spans)
    system.Setup()
    for tick, pairs in enumerate((1, 0, 1)):
        contact.advance(tick, tick, 0., .001)
        system.Update()
        system.ComputeCollisions()
        contact.sample()
        results = contact.collect(1)
        np.testing.assert_allclose(results[:4], [2., 1., .3, .6], atol=1.e-5)
        friction = .18 if tick == 2 else 0.
        peak = math.hypot(.9 * pairs, friction)
        np.testing.assert_allclose(results[-5:], [pairs, pairs, peak, peak, friction], atol=1.e-5)
        if cables:
            crossing = [1., 1., .3, .3]
            np.testing.assert_allclose(results[4:8], crossing, atol=1.e-5)
            np.testing.assert_allclose(contact.collect(2), [0.] * 4 + crossing + [0.] * 5, atol=1.e-5)
        assert system.GetNumContacts() == 2 + pairs
        normal = .15 if cables else .3
        expected = [normal + (.9 if tick == 2 else 0.), normal + (.9 if tick == 0 else 0.)]
        np.testing.assert_allclose(nodal_residual(ch, system)[:2, 2], expected, atol=1.e-5)
        print(f'Fixture pairs {pairs}, peak {results[-3]:.6f} N, friction {results[-1]:.6f} N', flush=True)


def new_system(ch):
    system = ch.ChSystemSMC()
    system.SetNumThreads(1, 1, 1)
    system.SetGravitationalAcceleration(ch.ChVector3d())
    system.SetSolver(ch.ChSolverSparseQR())
    return system


def nodal_residual(ch, system):
    size = system.GetNumCoordsVelLevel()
    residual = ch.ChVectorDynamicd(size)
    residual.SetZero()
    system.LoadResidual_F(residual, 1.)
    return np.asarray(residual.GetVectorData(size)).reshape(-1, 6)


def check_segments(ch, fea, case, counts, expected):
    """Measure the actual system residual, including force and angular balance."""
    system = new_system(ch)
    system.SetTimestepperType(ch.ChTimestepper.Type_HHT)
    hht = ch.CastToChTimestepperHHT(system.GetTimestepper())
    hht.SetAlpha(-.2)
    hht.SetMaxIters(32)
    hht.SetStepControl(False)
    law = ContactLaw(300., 2., .2, 5000., 1.)
    contact = CableContacts(ch, fea, system, np.zeros(3), {}, orientation_quaternion, model={}, cables=True,
                            directory=None, law=law, fixture_directory=None, fixture_law=law)
    shared = case in ('shared', 'shared-overlap', 'fold')
    spans = [{'from': 'start', 'to': 'middle', 'guides': []},
             {'from': 'middle' if shared else 'other', 'to': 'end', 'guides': []},
             {'from': 'third', 'to': 'last', 'guides': []}]
    nodes = []
    for index, elements in enumerate(counts):
        crossing = index > 0 and case not in ('parallel', 'partial', 'shared', 'shared-overlap')
        mesh, group = test_beam(ch, fea, elements, crossing=crossing)
        mesh.SetTag(index + 1)
        if index:
            offset = {'endpoint': (-.005, 0., 0.), 'quarter': (-.0025, .0025, 0.),
                      'parallel': (0., 0., .007), 'partial': (.004, 0., .007),
                      'shared': (.01, 0., 0.), 'shared-overlap': (.008, 0., 0.),
                      'coincident': (0., 0., -.007), 'separated': (0., 0., .0012)}.get(case, (0., 0., 0.))
            if index == 2:
                offset = (0., 0., -.014)
            for node in group:
                node.SetPos(node.GetPos() + ch.ChVector3d(*offset))
            if case == 'fold':
                for node, point in zip(group, ((.03, 0., .005), (.021, -.01, .012), (.021, .01, .012))):
                    node.SetPos(ch.ChVector3d(*point))
            if case == 'two-patches':
                for node, point in zip(group, ((.024, 0., .012), (.025, .01, .012), (.026, 0., .012))):
                    node.SetPos(ch.ChVector3d(*point))
            if case == 'bent':
                group[1].SetPos(ch.ChVector3d(.025, 0., .0121))
        contact.add_beam(mesh, group, .004, spans[index])
        system.Add(mesh)
        nodes.extend(group)
    contact.configure_filters(spans[:len(counts)])
    system.Setup()
    if case == 'quarter':
        nodes[0].SetPosDt(ch.ChVector3d(1., 0., 0.))
        nodes[1].SetPosDt(ch.ChVector3d(1., 0., .4))
    system.Update()
    baseline = nodal_residual(ch, system)
    for _ in range(2):
        system.ComputeCollisions()
        if case == 'coincident':
            with np.testing.assert_raises_regex(RuntimeError, '无法确定接触法向'):
                contact.sample()
            return
        contact.sample()
        assert system.GetNumContacts() == 0
        loads = nodal_residual(ch, system) - baseline
        if expected is not None:
            np.testing.assert_allclose(loads[:, 2], expected, atol=1.e-8)
        np.testing.assert_allclose(loads[:, :3].sum(axis=0), np.zeros(3), atol=1.e-8)
        torque = ch.ChVector3d()
        for node, load in zip(nodes, loads):
            torque += node.GetPos().Cross(ch.ChVector3d(*load[:3]))
            torque += node.TransformDirectionLocalToParent(ch.ChVector3d(*load[3:]))
        assert torque.Length() < 1.e-10, torque
        pairs = 0 if case in ('shared', 'shared-overlap', 'separated') else len(counts) - 1
        if case == 'two-patches':
            pairs = 2
        depth = 8. - 7.1 / math.hypot(1., .02) if case == 'bent' else 1.
        peak = math.hypot(.4, .08) if case == 'quarter' else .3 * depth
        if case == 'quarter':
            np.testing.assert_allclose(loads[:, 0], [-.06, -.02, .06, .02], atol=1.e-8)
        for tag in range(1, len(counts) + 1):
            count = 1 if case == 'multiple' and tag > 1 else pairs
            result = [count, depth, peak, peak*count] if count else [0.] * 4
            np.testing.assert_allclose(contact.collect(tag), result, atol=1.e-7)
    print(f'{case}, elements {counts}, pairs {pairs}, balanced nodal loads {loads[:, 2]} N')
    if case == 'center':
        system.DoStepDynamics(1.e-4)
        contact.sample()
        assert not hht.GetNumTerminated()
        assert all(node.GetPos().z < .005 for node in nodes[:2])
        assert all(node.GetPos().z > .012 for node in nodes[2:])
        for node in nodes[2:]:
            node.SetPos(node.GetPos() + ch.ChVector3d(0., 0., .01))
        system.Update()
        system.ComputeCollisions()
        contact.sample()
        assert not any(contact.collect(1))


def check_segment_cases(ch, fea):
    check_segments(ch, fea, 'center', (1, 1), [-.15, -.15, .15, .15])
    check_segments(ch, fea, 'quarter', (1, 1), [-.3, -.1, .3, .1])
    check_segments(ch, fea, 'endpoint', (1, 1), [-.3, 0., .15, .15])
    check_segments(ch, fea, 'node', (1, 2), [-.15, -.15, 0., .3, 0.])
    check_segments(ch, fea, 'node', (2, 2), [0., -.3, 0., 0., .3, 0.])
    check_segments(ch, fea, 'bent', (2, 2), None)
    check_segments(ch, fea, 'two-patches', (1, 2), [-.3, -.3, .3, 0., .3])
    check_segments(ch, fea, 'parallel', (2, 3), [0., -.3, 0., 0., .15, .15, 0.])
    check_segments(ch, fea, 'partial', (2, 3), [0., -.18, -.12, .03, .27, 0., 0.])
    check_segments(ch, fea, 'shared', (2, 2), [0.] * 6)
    check_segments(ch, fea, 'shared-overlap', (2, 3), [0.] * 7)
    check_segments(ch, fea, 'fold', (1, 2), [-.27, -.03, 0., .15, .15])
    check_segments(ch, fea, 'separated', (1, 1), [0.] * 4)
    check_segments(ch, fea, 'multiple', (1, 1, 1), [0., 0., .15, .15, -.15, -.15])
    check_segments(ch, fea, 'coincident', (1, 1), [])


def check_coverage(ch, fea, elements):
    """Move a narrow triangular ridge through the middle of a 10 mm beam."""
    system = new_system(ch)
    poses = np.tile(np.eye(4), (3, 1, 1, 1))
    poses[:, 0, 2, 3] = [0., .002, .002]
    sine, cosine = math.sin(.1), math.cos(.1)
    poses[2, 0, 1:3, 1:3] = [[cosine, -sine], [sine, cosine]]
    data = dict(part_names=np.array(['ridge']), part_world=poses)
    with TemporaryDirectory(prefix='chrono-coverage-') as folder:
        directory = Path(folder)
        np.savez(directory / 'rigid_meshes.npz', part_names=data['part_names'],
                 vertices_0=np.array([[.015, -.05, 0.], [.035, -.05, 0.], [.025, .01, 0.]]),
                 triangles_0=np.array([[0, 1, 2]]))
        contact = CableContacts(ch, fea, system, np.zeros(3), data, orientation_quaternion, model={}, cables=True,
                                directory=directory, law=ContactLaw(300., 0., 0., 0., 0.),
                                fixture_directory=None, fixture_law=ContactLaw(300., 0., 0., 0., 0.))
    mesh, nodes = test_beam(ch, fea, elements)
    span = {'from': 'a', 'to': 'b', 'guides': []}
    contact.add_beam(mesh, nodes, .004, span)
    system.Add(mesh)
    contact.configure_filters([span])
    system.Setup()
    for tick, overlap in ((0, 0.), (1, 1.), (0, 0.), (2, 4. - 3.*cosine)):
        contact.advance(tick, tick, 0., .001)
        system.Update()
        system.ComputeCollisions()
        contact.sample()
        results = contact.collect(1)
        penetration = overlap if elements == 2 else 0.
        expected = [int(penetration > 0), penetration, .3 * penetration, .3 * penetration]
        np.testing.assert_allclose(results, expected + [0.] * 4, atol=1.e-5)
        print(f'Node pitch {10/elements:g} mm, midspan overlap {overlap:.4f} mm, '
              f'pairs {results[0]:g}, peak {results[2]:.6f} N', flush=True)


def check_fit_files():
    with TemporaryDirectory(prefix='chrono-fit-') as folder:
        train = Path(folder) / 'train.csv'
        check = Path(folder) / 'check.csv'
        static, dynamic = ','.join(STATIC) + '\n', ','.join(DYNAMIC) + '\n'
        train.write_text(static + '0.5,0.15\n1,0.3\n', encoding='utf-8-sig')
        result = calibrate(train)
        np.testing.assert_allclose(result['normal_stiffness_N_m'], 300.)
        assert result['normal_damping_s_inv'] is None
        check.write_text(dynamic + '1,0.45,0.1,0.75\n1,0,-0.4,0.5\n0,0,0.1,0.5\n', encoding='utf-8')
        with np.testing.assert_raises(ValueError):
            calibrate(train, check)
        train.write_text(dynamic + '0.5,0.15,0,0.5\n1,0.4,0.1,0.5\n1,0.15,-0.1,0.75\n', encoding='utf-8')
        result = calibrate(train, check)
        np.testing.assert_allclose([result['normal_stiffness_N_m'], result['normal_damping_s_inv']], [300., 2.])
        for group in ('fit', 'check'):
            assert result[group]['samples'] == 3 and result[group]['max_abs_error_N'] < 1.e-12
        for invalid in (static, static + '1,0\n', static + '-1,1\n', static + '1,nan\n',
                        ','.join(DYNAMIC[:-1]) + '\n1,0.3,0.1\n', dynamic + '1,0.3,0.1,0\n',
                        dynamic + '1,0.4,0.1,0.5\n2,0.8,0.2,0.5\n',
                        dynamic + '1,0.2,0.1,0.5\n1,0.4,-0.1,0.5\n'):
            train.write_text(invalid, encoding='utf-8')
            with np.testing.assert_raises(ValueError):
                calibrate(train)
        print('Static and dynamic calibration, holdout and invalid CSV checks passed.')


def check_normal_response(ch, system, wall):
    class Measurements(ch.ReportContactCallback):
        def __init__(self):
            super().__init__()
            self.pairs = []

        def OnReportContact(self, point_a, point_b, plane, distance, radius, force, torque,
                            contact_a, contact_b, offset):
            first, second = contact_a.GetContactableMass(), contact_b.GetContactableMass()
            self.pairs.append((-distance, force.x, first*second/(first+second)))
            return True

    samples = []
    wall.SetPos(ch.ChVector3d(0., 0., .002))
    for wall_mass in (1., 3.):
        wall.SetMass(wall_mass)
        for speed in (0., .1, -.1, -.4):
            wall.SetPosDt(ch.ChVector3d(0., 0., speed))
            system.Update()
            system.ComputeCollisions()
            report = Measurements()
            system.GetContactContainer().ReportAllContacts(report)
            assert len(report.pairs) == 2
            for depth, force, mass in report.pairs:
                np.testing.assert_allclose([depth, mass], [.001, wall_mass / (1.+wall_mass)], atol=1.e-8)
                np.testing.assert_allclose(force, max(0., 300.*depth + 2.*mass*speed), atol=1.e-7)
                if force > 0.:
                    samples.append((depth, mass * speed, force))
            print(f'Effective mass {mass:g} kg, closing speed {speed:g} m/s, normal force {force:.6f} N')
    kn, gn = fit_normal(np.asarray(samples))
    np.testing.assert_allclose([kn, gn], [300., 2.], atol=1.e-6)
    print(f'Native SMC fit recovered Kn={kn:.6f} N/m, Gn={gn:.6f} 1/s.')


def main(mode, shape='soup'):
    ch, fea, dll_hold = chrono_api(CHRONO_INSTALL)
    system = new_system(ch)
    if mode == 'coverage':
        check_segment_cases(ch, fea)
        for elements in (1, 2):
            check_coverage(ch, fea, elements)
        return check_fixture(ch, fea, system, cables=True)
    if mode == 'fixture':
        return check_fixture(ch, fea, system)
    system.SetCollisionSystemType(ch.ChCollisionSystem.Type_BULLET)
    ch.ChCollisionModel.SetDefaultSuggestedEnvelope(0.)
    ch.ChCollisionModel.SetDefaultSuggestedMargin(BVH_MARGIN)
    system.UseMaterialProperties(False)
    system.SetContactForceModel(ch.ChSystemSMC.Hooke)
    material = ContactLaw(300., 2. if mode == 'fit-test' else 0., 0., 0., 0.).material(ch)

    wall = ch.ChBody()
    wall.SetFixed(True)
    verts = [ch.ChVector3d(-.1, -.1, 0), ch.ChVector3d(.1, -.1, 0),
             ch.ChVector3d(.1, .1, 0), ch.ChVector3d(-.1, .1, 0)]
    if shape == 'box':
        wall.AddCollisionShape(ch.ChCollisionShapeBox(material,.2,.2,.01),
                               ch.ChFramed(ch.ChVector3d(0,0,-.005),ch.ChQuaterniond(1,0,0,0)))
    elif shape == 'soup':
        triangles = ch.ChTriangleMeshSoup()
        for a,b,c in ((0,1,2),(0,2,3)):
            triangles.AddTriangle(verts[a],verts[b],verts[c])
        wall.AddCollisionShape(ch.ChCollisionShapeTriangleMesh(material,triangles,True,False,0.))
    else:
        triangles = ch.ChTriangleMeshConnected()
        mesh_points = triangles.GetCoordsVertices()
        mesh_faces = triangles.GetIndicesVertices()
        for v in verts:
            mesh_points.push_back(v)
        for tri in ((0, 1, 2), (0, 2, 3)):
            mesh_faces.push_back(ch.ChVector3i(*tri))
        assert triangles.GetNumTriangles() == 2
        wall.AddCollisionShape(ch.ChCollisionShapeTriangleMesh(material,triangles, shape == 'static',False,0.))
    wall.EnableCollision(True)
    system.Add(wall)

    mesh, nodes = test_beam(ch, fea)
    if mode in ('sphere', 'fit-test'):
        surface = fea.ChContactSurfaceNodeCloud(material,mesh)
        surface.DisableSelfCollisions(2)
        radius = .004 - BVH_MARGIN if shape == 'soup' else .004
        surface.AddAllNodes(mesh,radius)
    else:
        surface = fea.ChContactSurfaceMesh(material,mesh)
        surface.DisableSelfCollisions(2)
        surface.AddFacesFromBoundary(mesh,.004,True,False,True)
        print('beam collision capsules',surface.GetNumTriangles())
    mesh.AddContactSurface(surface)
    system.Add(mesh)
    system.Setup()
    system.Update()
    if mode == 'fit-test':
        check_fit_files()
        return check_normal_response(ch, system, wall)

    class ContactReport(ch.ReportContactCallback):
        def __init__(self):
            super().__init__()
            self.contacts = []

        def OnReportContact(self, point_a, point_b, plane, distance, radius, force, torque,
                            contact_a, contact_b, offset):
            self.contacts.append((distance, force.Length(), (plane.GetAxisX().x,plane.GetAxisX().y,plane.GetAxisX().z)))
            return True

    for z in (0.,.002,.003,-.01):
        wall.SetPos(ch.ChVector3d(0,0,z))
        system.Update()
        system.ComputeCollisions()
        callback = ContactReport()
        system.GetContactContainer().ReportAllContacts(callback)
        print(mode,shape,'wall z',z,'pairs',system.GetNumContacts(),'reaction z', wall.GetContactForce().z,
              'data',callback.contacts,flush=True)
        if mode == 'sphere':
            if z == .002:
                assert len(callback.contacts) == 2
                assert all(abs(pair[0]+.001)<1e-6 for pair in callback.contacts)
                assert all(abs(pair[1]-.3)<.002 for pair in callback.contacts)
            if z in (0.,-.01):
                assert not callback.contacts

    if mode == 'sphere' and shape == 'soup':
        wall.SetPos(ch.ChVector3d(0, 0, .002))
        wall.SetRot(ch.QuatFromAngleX(.1))
        system.Update()
        system.ComputeCollisions()
        callback = ContactReport()
        system.GetContactContainer().ReportAllContacts(callback)
        expected = .004 - .003 * math.cos(.1)
        assert len(callback.contacts) == 2
        assert all(abs(pair[0]+expected)<2e-6 for pair in callback.contacts)
        z0 = nodes[0].GetPos().z
        system.DoStepDynamics(1.e-4)
        delta_z = nodes[0].GetPos().z - z0
        assert delta_z > 1.e-7, delta_z
        print('Moved and rotated wall repelled beam node by',delta_z,'m',flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='mode', required=True)
    fit = commands.add_parser('fit', help='从单对法向接触试验 CSV 拟合 Kn 和可辨识的 Gn。')
    fit.add_argument('csv', type=Path, help='拟合试验 CSV')
    fit.add_argument('--check', type=Path, help='独立验证试验 CSV')
    commands.add_parser('fit-test', help='校验 CSV 拟合及原生接触质量、速度方向和阻尼。')
    commands.add_parser('coverage', help='校验跨中漏检、节点加密及联合接触。')
    commands.add_parser('fixture', help='校验滑动排除、结构和夹具接触。')
    for mode in ('sphere', 'capsule'):
        command = commands.add_parser(mode)
        command.add_argument('shape', nargs='?', choices=('soup', 'box', 'static', 'mesh'), default='soup')
    args = parser.parse_args()
    if args.mode == 'fit':
        try:
            print(json.dumps(calibrate(args.csv, args.check), indent=2, allow_nan=False))
        except (OSError, csv.Error, ValueError, np.linalg.LinAlgError) as error:
            parser.error(str(error))
    else:
        main(args.mode, getattr(args, 'shape', 'soup'))
