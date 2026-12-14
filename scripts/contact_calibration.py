"""Check moving rigid surface detection and force sign for native Chrono SMC."""

from pathlib import Path
import math
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from solve_chrono import CHRONO_INSTALL, chrono_api
from chrono_contact import BVH_MARGIN


def main(mode, shape):
    ch, fea, dll_hold = chrono_api(CHRONO_INSTALL)
    system = ch.ChSystemSMC()
    system.SetCollisionSystemType(ch.ChCollisionSystem.Type_BULLET)
    ch.ChCollisionModel.SetDefaultSuggestedEnvelope(0.)
    ch.ChCollisionModel.SetDefaultSuggestedMargin(BVH_MARGIN)
    system.UseMaterialProperties(False)
    system.SetContactForceModel(ch.ChSystemSMC.Hooke)
    system.SetGravitationalAcceleration(ch.ChVector3d())
    system.SetSolver(ch.ChSolverSparseQR())
    material = ch.ChContactMaterialSMC()
    material.SetFriction(0.)
    material.SetKn(300.)
    material.SetGn(0.)
    material.SetKt(0.)
    material.SetGt(0.)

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

    mesh = fea.ChMesh()
    mesh.SetAutomaticGravity(False)
    nodes = []
    for x in (.02,.03):
        node = fea.ChNodeFEAxyzrot(ch.ChFramed(ch.ChVector3d(x, 0., .005),ch.ChQuaterniond(1,0,0,0)))
        node.SetMass(.001)
        mesh.AddNode(node)
        nodes.append(node)
    beam = fea.ChElementBeamEuler()
    beam.SetNodes(*nodes)
    beam.SetSection(fea.ChBeamSectionEulerEasyCircular(.008,8e5,8e5/2.8,1500.))
    mesh.AddElement(beam)
    if mode == 'sphere':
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
    main(*sys.argv[1:])
