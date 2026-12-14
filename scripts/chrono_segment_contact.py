"""Cable contact on Bullet candidates, with balanced ChSystemSMC loads on Euler beams."""

from dataclasses import dataclass
from weakref import ref


def unit_interval(value):
    return min(1., max(0., value))


def closest_parameters(start, edge, other, tangent):
    """Find closest points on finite segments, centering any parallel overlap."""
    delta = start - other
    length_a, length_b = edge.Length2(), tangent.Length2()
    if min(length_a, length_b) < 1.e-24:
        raise ValueError('梁单元长度接近零，请检查线长和初始形状。')
    axial_a, axial_b = edge.Dot(delta), tangent.Dot(delta)
    projection = edge.Dot(tangent)
    normal = edge.Cross(tangent)
    denominator = normal.Length2()
    interval = ()
    if denominator > 1.e-20 * length_a * length_b:
        first = unit_interval(tangent.Cross(delta).Dot(normal) / denominator)
    else:
        ends = sorted((-axial_a / length_a, (projection - axial_a) / length_a))
        low, high = map(unit_interval, ends)
        first = (low + high) * .5
        if high - low > 1.e-9:
            interval = tuple((value, unit_interval((axial_b + value * projection) / length_b))
                             for value in (low, high))
    second = (axial_b + first * projection) / length_b
    if second < 0. or second > 1.:
        second = unit_interval(second)
        first = unit_interval((second * projection - axial_a) / length_a)
    return first, second, interval


@dataclass
class Segment:
    tag: int
    index: int
    nodes: list
    radius: float
    body: object

    def __post_init__(self):
        self.left, self.right = self.nodes[self.index:self.index+2]
        self.start = self.left.GetPos()
        self.edge = self.right.GetPos() - self.start

    def local_minimum(self, fraction, toward_other):
        """Reject a segment end if moving onto the adjacent segment shortens the gap."""
        if fraction <= 1.e-10 and self.index:
            neighbor = self.nodes[self.index-1].GetPos() - self.start
        elif fraction >= 1.-1.e-10 and self.index + 2 < len(self.nodes):
            neighbor = self.nodes[self.index+2].GetPos() - self.right.GetPos()
        else:
            return True
        return toward_other.Dot(neighbor) <= 1.e-12 * neighbor.Length()

    def velocity(self, fraction, arm):
        first = self.left.GetPosDt() + self.left.GetAngVelParent().Cross(arm)
        second = self.right.GetPosDt() + self.right.GetAngVelParent().Cross(arm)
        return first * (1. - fraction) + second * fraction


def parallel_contacts(intervals):
    """Represent contiguous collinear overlap by a single pair at its physical midpoint."""
    ends = {end for end, *_ in intervals.values()}
    for start in sorted(intervals.keys() - ends):
        pieces = []
        total = 0.
        while start in intervals:
            end, length, left, right, limits, normal, depth = intervals[start]
            pieces.append((total, length, left, right, limits, normal, depth))
            total += length
            start = end
        for offset, length, left, right, limits, normal, depth in pieces:
            if offset + length < total * .5:
                continue
            fraction = (total * .5 - offset) / length
            first, second = [low + fraction * (high - low) for low, high in zip(*limits)]
            yield left, right, first, second, normal, depth
            break


def distinct_contacts(candidates):
    """Keep the deepest minimum where incident cells still overlap at their shared boundary."""
    selected = {}
    for pair in sorted(candidates, key=lambda value: -value[-1]):
        left, right, first, second, _, _ = pair
        neighbors = selected.setdefault((left.tag, right.tag), {})
        duplicate = False
        for delta_a in (-1, 0, 1):
            for delta_b in (-1, 0, 1):
                other = neighbors.get((left.index + delta_a, right.index + delta_b))
                if other is None:
                    continue
                where_a = float(delta_a > 0) if delta_a else .5 * (first + other[2])
                where_b = float(delta_b > 0) if delta_b else .5 * (second + other[3])
                delta = (left.start + left.edge * where_a) - (right.start + right.edge * where_b)
                if delta.Length() < left.radius + right.radius:
                    duplicate = True
                    break
            if duplicate:
                break
        if not duplicate:
            neighbors[left.index, right.index] = pair
            yield pair


def beam_contact_load(ch, fea, system, material, beams, adjoining):
    """Avoid the degenerate (A,B,B) triangle's invalid barycentric weights in Chrono 11."""
    loadables = ch.vector_ChLoadable()
    offsets = {}
    indices = {}
    for tag, (nodes, _) in beams.items():
        for index, node in enumerate(nodes):
            indices[tag, node.GetIndex()] = index
            offsets[tag, index] = 6 * len(offsets)
            loadables.push_back(node)
    composite = ch.ChContactMaterialCompositeSMC(system.GetMaterialCompositionStrategy(), material, material)
    smc = ref(system)

    class SegmentLoad(ch.ChLoadCustomMultiple):
        def IsStiff(self):
            return False

        def ComputeQ(self, state, velocity):
            """Non-stiff SMC holds the step-start contact forces through the HHT iterations."""
            self.load_Q.SetZero()
            for index, value in self.active.items():
                self.load_Q.SetItem(index, value)

        def distribute(self, segment, fraction, arm, force):
            moment = arm.Cross(force)
            for side, (node, weight) in enumerate(((segment.left, 1. - fraction), (segment.right, fraction))):
                offset = offsets[segment.tag, segment.index + side]
                local = node.TransformDirectionParentToLocal(moment)
                for component, value in enumerate((force.x, force.y, force.z, local.x, local.y, local.z)):
                    index = offset + component
                    self.active[index] = self.active.get(index, 0.) + weight * value

    load = SegmentLoad(loadables)
    load.active = {}
    container = ch.ChLoadContainer()
    container.Add(load)
    system.Add(container)

    def segment(tag, body):
        triangle = fea.CastToChContactTriangleXYZRot(body)
        index = indices[tag, triangle.GetNode(0).GetIndex()]
        return Segment(tag, index, *beams[tag], body)

    class SegmentContacts(ch.CustomCollisionCallback):
        def __init__(self):
            super().__init__()
            self.metrics = {}
            self.contacts = {}
            self.intervals = {}
            self.boundaries = set()
            self.error = None

        def enqueue(self, first, second):
            try:
                left, right = first.GetPhysicsItem().GetTag(), second.GetPhysicsItem().GetTag()
                if left == right:
                    return
                if left > right:
                    left, right, first, second = right, left, second, first
                self.candidate(segment(left, first), segment(right, second))
            except Exception as error:
                self.error = f'线间接触几何计算失败。{error}'

        def candidate(self, left, right):
            first, second, interval = closest_parameters(left.start, left.edge, right.start, right.edge)
            center_a = left.start + left.edge * first
            center_b = right.start + right.edge * second
            delta = center_b - center_a
            distance = delta.Length()
            depth = left.radius + right.radius - distance
            if depth <= 1.e-12:
                return
            if not left.local_minimum(first, delta) or not right.local_minimum(second, -delta):
                return
            shared = adjoining.get((left.tag, right.tag))
            if shared is not None:
                node, clearance = shared
                midpoint = (center_a + center_b) * .5
                if distance > 1.e-12:
                    midpoint += delta * (.5 * (left.radius - right.radius) / distance)
                if (midpoint - node.GetPos()).Length() <= clearance:
                    return
            if distance <= 1.e-12:
                raise ValueError(f'活动段 {left.tag} 和 {right.tag} 的中心线重合，无法确定接触法向。请检查走线和时间步。')

            def key(position_a, position_b):
                return left.tag, right.tag, round(left.index + position_a, 9), round(right.index + position_b, 9)

            normal = delta / distance
            if interval and key(*interval[0]) != key(*interval[1]):
                low, high = interval
                length = (high[0] - low[0]) * left.edge.Length()
                self.boundaries.update((key(*low), key(*high)))
                direction = left.edge.GetNormalized()
                group = tuple(round(direction[axis], 9) for axis in range(3)) + (high[1] > low[1],)
                intervals = self.intervals.setdefault(group, {})
                intervals[key(*low)] = key(*high), length, left, right, interval, normal, depth
            else:
                self.contacts[key(first, second)] = (left, right, first, second, normal, depth)

        def apply(self, left, right, first, second, normal, depth):
            current = smc()
            center_a = left.start + left.edge * first
            center_b = right.start + right.edge * second
            point_a = center_a + normal * left.radius
            point_b = center_b - normal * right.radius
            midpoint = (point_a + point_b) * .5
            arm_a, arm_b = midpoint - center_a, midpoint - center_b
            wrench = current.GetContactForceTorqueAlgorithm().CalculateForceTorque(
                current, normal, point_a, point_b, left.velocity(first, arm_a), right.velocity(second, arm_b),
                composite, depth, ch.ChCollisionInfo.GetDefaultEffectiveCurvatureRadius(),
                left.body.GetContactableMass(), right.body.GetContactableMass(), left.body, right.body)
            load.distribute(left, first, arm_a, -wrench.force)
            load.distribute(right, second, arm_b, wrench.force)
            magnitude = wrench.force.Length()
            for tag in (left.tag, right.tag):
                values = self.metrics.setdefault((tag, 'cable'), [0.] * 4)
                values[0] += 1
                values[1] = max(values[1], 1000*depth)
                values[2] = max(values[2], magnitude)
                values[3] += magnitude

        def OnCustomCollision(self, current):
            self.metrics.clear()
            load.active.clear()
            try:
                candidates = [pair for key, pair in self.contacts.items() if key not in self.boundaries]
                for group in self.intervals.values():
                    candidates.extend(parallel_contacts(group))
                for pair in distinct_contacts(candidates):
                    self.apply(*pair)
            except Exception as error:
                self.error = f'线间接触载荷计算失败。{error}'
            self.contacts.clear()
            self.intervals.clear()
            self.boundaries.clear()
            load.ComputeQ(None, None)

    callback = SegmentContacts()
    system.RegisterCustomCollisionCallback(callback)
    return callback
