"""Constraints on moving Euler beams and frictionless sliding guides."""

import math

import numpy as np


def xyz(vector):
    return np.array((vector.x, vector.y, vector.z))


class EndConstraint:
    def __init__(self, ch, system, ground, node, kind):
        self.kind = kind
        self.node = node
        self.link = None
        if kind == 'free':
            return
        if kind == 'clamped':
            self.link = ch.ChLinkMotionImposed()
            self.link.Initialize(node, ground, True, ch.ChFramed(), ch.ChFramed())
            self.position = ch.ChFunctionPositionSetpoint()
            self.rotation = ch.ChFunctionRotationSetpoint()
            self.link.SetPositionFunction(self.position)
            self.link.SetRotationFunction(self.rotation)
        else:
            if kind not in ('pinned', 'sliding'):
                raise ValueError(f'不支持的梁端约束 {kind}。')
            self.support = ch.ChBody()
            self.support.SetFixed(True)
            system.Add(self.support)
            self.link = ch.ChLinkMateGeneric(kind == 'pinned', True, True, False, False, False)
            self.link.Initialize(node, self.support, True, ch.ChFramed(), ch.ChFramed())
        system.Add(self.link)

    def prescribe(self, position, rotation, time, dt):
        if self.kind == 'clamped':
            self.position.SetSetpoint(position, time)
            self.rotation.SetSetpoint(rotation, time)
        elif self.kind in ('pinned', 'sliding'):
            if time:
                self.support.SetPosDt((position - self.support.GetPos()) / dt)
                if self.kind == 'sliding':
                    change = rotation * self.support.GetRot().GetConjugate()
                    if change.e0 < 0:
                        change = -change
                    self.support.SetAngVelParent(change.GetRotVec() / dt)
            self.support.SetPos(position)
            if self.kind == 'sliding':
                self.support.SetRot(rotation)

    def errors(self, position, rotation):
        if self.kind == 'free':
            return 0., 0.
        displacement = self.node.GetPos() - position
        if self.kind == 'sliding':
            displacement = displacement.Cross(rotation.GetAxisX())
        angle = 0.
        if self.kind == 'clamped':
            delta = rotation.GetConjugate() * self.node.GetRot()
            angle = math.degrees(2*math.atan2(math.sqrt(delta.e1**2 + delta.e2**2 + delta.e3**2), abs(delta.e0)))
        return 1000*displacement.Length(), angle

    def reaction(self):
        if self.kind == 'free':
            return 0., 0.
        wrench = self.link.GetReaction2()
        if self.kind != 'clamped':
            return wrench.force.Length(), 0.
        moment = wrench.torque - self.node.GetPos().Cross(wrench.force)
        return wrench.force.Length(), moment.Length()


def guide_preform(shape, tangents, indices, elements, target_length, make_reference):
    """Include each initially threaded guide as a knot, retaining one continuous mesh."""
    limits = [0, *indices, len(shape)-1]
    pieces = [shape[left:right+1] for left, right in zip(limits, limits[1:])]
    lengths = np.array([np.linalg.norm(np.diff(part, axis=0), axis=1).sum() for part in pieces])
    if elements < len(pieces)*2 or np.any(lengths <= 0):
        raise ValueError('请给每两个相邻夹点或导向之间保留至少两个梁单元和正的走线长度。')
    allocation = np.full(len(pieces), 2)
    for _ in range(elements - allocation.sum()):
        allocation[np.argmax(lengths / allocation)] += 1
    nodes, scales = [], []
    for index, (part, count, length) in enumerate(zip(pieces, allocation, lengths)):
        points, scale, _ = make_reference(part, tangents[index:index+2], count, target_length*length/lengths.sum())
        nodes.append(points if index == 0 else points[1:])
        scales.append(scale)
    return np.concatenate(nodes), scales, lengths.sum(), np.cumsum(allocation)[:-1]


def _axis(quaternion):
    real, axial, second, third = quaternion
    return np.array((1-2*(second**2+third**2), 2*(axial*second+real*third), 2*(axial*third-real*second)))


def _local_moment(quaternion, force, coefficient):
    real, axial, second, third = quaternion
    transverse_y = (2*(axial*second-real*third), 1-2*(axial**2+third**2), 2*(second*third+real*axial))
    transverse_z = (2*(axial*third+real*second), 2*(second*third-real*axial), 1-2*(axial**2+second**2))
    return -coefficient*np.dot(transverse_z, force), coefficient*np.dot(transverse_y, force)


def project(point, edge, first, last, seed):
    """Closest material coordinate on a cubic; allow small steps across a mesh knot."""
    quadratic = 3*edge - 2*first - last
    cubic = first + last - 2*edge
    coordinate = seed
    for _ in range(8):
        offset = point + coordinate*(first + coordinate*(quadratic + coordinate*cubic))
        tangent = first + coordinate*(2*quadratic + 3*coordinate*cubic)
        second = 2*quadratic + 6*coordinate*cubic
        denominator = tangent @ tangent + offset @ second
        if denominator <= 1.e-20:
            break
        increment = (offset @ tangent)/denominator
        if abs(increment) < 1.e-12:
            break
        coordinate = min(1.5, max(-.5, coordinate-increment))
    offset = point + coordinate*(first + coordinate*(quadratic + coordinate*cubic))
    tangent = first + coordinate*(2*quadratic + 3*coordinate*cubic)
    normal = offset - ((offset @ tangent)/max(tangent @ tangent, 1.e-25))*tangent
    return coordinate, normal


class GuideTrackingError(ValueError):
    """A sliding support has left the two elements available for this step."""


class SlidingGuide:
    """A moving eye on a continuous Hermite centerline, including nodal moment work."""

    def __init__(self, ch, system, nodes, arc, index, name, trajectory, stiffness):
        self.ch = ch
        self.system = system
        self.nodes = nodes
        self.arc = arc
        self.index = int(index)
        self.name = name
        self.trajectory = trajectory
        self.stiffness = stiffness
        self.seed = 0.
        self.target = trajectory[0]
        self.start_target = self.target
        self.start_time = system.GetChTime()
        self.container = None
        self.bind()

    def bind(self):
        if self.container is not None:
            self.system.Remove(self.container)
        self.container = self.ch.ChLoadContainer()
        self.load = guide_load(self.ch, self, self.nodes[self.index-1:self.index+2])
        self.container.Add(self.load)
        self.system.Add(self.container)
        self.system.ForceUpdate()

    def location(self):
        center = self.nodes[self.index]
        delta = self.target - xyz(center.GetPos())
        side = -1 if delta @ xyz(center.GetRot().GetAxisX()) < 0. else 0
        left, right = self.nodes[self.index+side:self.index+side+2]
        point = xyz(left.GetPos())
        edge = xyz(right.GetPos()) - point
        scale = np.linalg.norm(edge)
        first = scale*xyz(left.GetRot().GetAxisX())
        last = scale*xyz(right.GetRot().GetAxisX())
        coordinate, normal = project(point-self.target, edge, first, last, self.seed-side)
        return coordinate + side, normal

    def advance(self, previous, following, fraction):
        self.start_time = self.system.GetChTime()
        self.start_target = self.target
        self.target = (1.-fraction)*self.trajectory[previous] + fraction*self.trajectory[following]
        coordinate, _ = self.location()
        if abs(coordinate) > .75:
            direction = -1 if coordinate < 0 else 1
            if 1 <= self.index + direction <= len(self.nodes)-2:
                self.index += direction
                self.seed = coordinate - direction
                coordinate, _ = self.location()
                self.bind()
        self.seed = coordinate

    def measure(self):
        coordinate, normal = self.location()
        if not abs(coordinate) <= 1.+1.e-6:
            raise GuideTrackingError(self.name)
        error = np.linalg.norm(normal)
        neighbour = self.index + (1 if coordinate >= 0 else -1)
        position = self.arc[self.index] + abs(coordinate)*(self.arc[neighbour]-self.arc[self.index])
        return error*1000, error*self.stiffness, position*1000


def guide_load(ch, guide, nodes):
    class GuideLoad(ch.ChLoadCustomMultiple):
        def IsStiff(self):
            return True

        def ComputeQ(self, state, velocity):
            """Rebinding can make HHT re-evaluate the old load before computing the new one."""
            target = guide.start_target if self.GetChTime() <= guide.start_time else guide.target
            raw = state.GetVectorData(21)
            side = -1 if (target-raw[7:10]) @ _axis(raw[10:14]) < 0. else 0
            start = 7*(side+1)
            values = raw[start:start+14]
            point = np.asarray(values[:3])
            edge = values[7:10] - point
            length = max(np.linalg.norm(edge), 1.e-15)
            first = _axis(values[3:7])
            last = _axis(values[10:14])
            coordinate, normal = project(point-target, edge, length*first, length*last, guide.seed-side)
            force = -guide.stiffness*normal
            remainder = 1.-coordinate
            blend = (1.+2*coordinate)*remainder**2
            left_weight = coordinate*remainder**2
            right_weight = -coordinate**2*remainder
            stretch = ((left_weight*first + right_weight*last) @ force)*edge/length
            load = self.load_Q
            load.SetZero()
            for offset, vector, rotation, weight in ((0, blend*force-stretch, values[3:7], left_weight),
                                                    (6, (1.-blend)*force+stretch, values[10:14], right_weight)):
                offset += 6*(side+1)
                for component, value in enumerate(vector):
                    load.SetItem(offset+component, float(value))
                torque_y, torque_z = _local_moment(rotation, force, weight*length)
                load.SetItem(offset+4, float(torque_y))
                load.SetItem(offset+5, float(torque_z))

    return GuideLoad(*nodes)
