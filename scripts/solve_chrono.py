"""Dynamic Chrono FEA for independently or jointly solved cable spans.

Input is the SI kinematics export from Blender. Output stores integer-frame
shapes and subframe metrics. Cable material is modeled as a homogeneous circular
preformed Euler beam with prescribed, pinned, sliding or free ends.
"""
import argparse
from contextlib import ExitStack
from copy import copy
import csv
import json
import math
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
CHRONO_INSTALL = HERE.parent / 'chrono_install_win64'
# The embedded runtime omits the script directory from its module search path.
sys.path.insert(0, str(HERE))
if (HERE / 'sitepackages').is_dir():
    sys.path.insert(0, str(HERE / 'sitepackages'))
import numpy as np

from chrono_contact import CableContacts, ContactLaw
from chrono_exports import DEFAULT_SECTION_ETA, DetailWriter, parse_section_eta
from chrono_coupled import EndConstraint, GuideTrackingError, SlidingGuide, guide_preform
from chrono_topology import MATERIAL, cable_map, display_names, flexible, index_by_id, path_slice, read_model

METRIC_NAMES = (
    'node_bend_radius_mm', 'reconstructed_bend_radius_mm', 'node_bend_at_rest_mm',
    'end_a_force_N', 'end_b_force_N', 'end_a_moment_Nm', 'end_b_moment_Nm',
    'min_axial_strain', 'max_axial_strain', 'mean_axial_strain', 'max_axial_force_N',
    'min_axial_force_N', 'max_elastic_bend_curvature_1_m', 'max_twist_change_rad_m',
    'end_a_position_error_mm', 'end_b_position_error_mm',
    'end_a_rotation_error_deg', 'end_b_rotation_error_deg', 'step_iterations',
)
CONTACT_METRIC_NAMES = (
    'rigid_contact_pairs', 'rigid_contact_penetration_mm', 'rigid_contact_peak_N',
    'rigid_contact_sum_of_pair_force_N',
)
CABLE_METRIC_NAMES = tuple(name.replace('rigid_', 'cable_') for name in CONTACT_METRIC_NAMES)
FIXTURE_METRIC_NAMES = tuple(name.replace('rigid_', 'fixture_') for name in CONTACT_METRIC_NAMES) + ('fixture_friction_peak_N',)


def norms(vectors):
    return np.linalg.norm(vectors, axis=-1)


def unit(vectors):
    return vectors / norms(vectors)[..., None]


def arc(points):
    return np.r_[0., np.cumsum(norms(np.diff(points, axis=0)))]


def resample(points, distance, targets):
    return np.column_stack([np.interp(targets, distance, xyz) for xyz in points.T])


def hermite(p0, p1, d0, d1, t):
    return (
        (2*t**3 - 3*t**2 + 1)*p0 + (-2*t**3 + 3*t**2)*p1
        + (t**3 - 2*t**2 + t)*d0 + (t**3 - t**2)*d1
    )


def make_reference(path, tangents, elements, target_length):
    """Keep both measured outlet directions and vary a smooth preform excursion."""
    reference_arc = arc(path)
    p0, p1 = path[[0, -1]]
    first, last = tangents
    dense_s = np.linspace(0., reference_arc[-1], 1001)
    source = resample(path, reference_arc, dense_s)
    t = (dense_s / dense_s[-1])[:, None]
    # Patch the very short secant-based end tangents to the exact clamp axes.
    first_delta = (first - unit(path[1] - path[0])) * reference_arc[-1]
    last_delta = (last - unit(path[-1] - path[-2])) * reference_arc[-1]
    source += t * (1 - t)**18 * first_delta + t**18 * (t - 1) * last_delta
    end_scale = 0.26 * norms(p1 - p0)
    base = hermite(p0, p1, end_scale*first, end_scale*last, t)

    def nodes(scale):
        line = base + scale*(source - base)
        s = arc(line)
        # Refine the clamp neighborhoods to resolve the endpoint bend.
        weight = 1 + 0.75*np.exp(-(s/.025)**2) + 0.75*np.exp(-((s[-1]-s)/.025)**2)
        weighted = np.r_[0, np.cumsum(0.5*(weight[1:]+weight[:-1])*np.diff(s))]
        return resample(line, weighted, np.linspace(0., weighted[-1], elements+1))

    lower, upper = 0., 2.
    lower_length, upper_length = arc(nodes(lower))[-1], arc(nodes(upper))[-1]
    if abs(reference_arc[-1] - norms(p1-p0)) < 1.e-12 and abs(target_length-reference_arc[-1]) < 1.e-12:
        return nodes(1.), 1., reference_arc[-1]
    while upper_length < target_length and upper < 16:
        upper *= 2
        upper_length = arc(nodes(upper))[-1]
    if not lower_length - 1.e-12 <= target_length <= upper_length + 1.e-12:
        raise ValueError(
            f'Candidate {1000*target_length:.2f} mm is outside this preform family '
            f'[{1000*lower_length:.2f}, {1000*upper_length:.2f}] mm.'
        )
    for _ in range(46):
        middle = (lower + upper) / 2
        if arc(nodes(middle))[-1] < target_length:
            lower = middle
        else:
            upper = middle
    scale = (lower + upper) / 2
    return nodes(scale), scale, reference_arc[-1]


def orientation_quaternion(matrix):
    """Convert a proper rotation matrix to a quaternion with positive root."""
    tr = np.trace(matrix)
    if tr > 0:
        factor = 2 * math.sqrt(1 + tr)
        return np.array((factor/4, (matrix[2,1]-matrix[1,2])/factor,
                         (matrix[0,2]-matrix[2,0])/factor, (matrix[1,0]-matrix[0,1])/factor))
    i = int(np.argmax(np.diag(matrix)))
    j, k = (i+1) % 3, (i+2) % 3
    factor = 2*math.sqrt(1+matrix[i,i]-matrix[j,j]-matrix[k,k])
    result = np.zeros(4)
    result[0] = (matrix[k,j]-matrix[j,k])/factor
    result[1+i] = factor/4
    result[1+j] = (matrix[j,i]+matrix[i,j])/factor
    result[1+k] = (matrix[k,i]+matrix[i,k])/factor
    return result


def quaternion_axis_x(q):
    w, x, y, z = q.T
    return np.column_stack((1-2*(y*y+z*z),2*(x*y+w*z),2*(x*z-w*y)))


def chrono_api(installation):
    bin_path = installation.resolve() / 'bin'
    dll_directory = os.add_dll_directory(str(bin_path)) if os.name == 'nt' else None
    sys.path.insert(0, str(bin_path))
    import pychrono as ch
    import pychrono.fea as fea
    ch.SetChronoDataPath(str(installation.resolve() / 'data') + '/')
    return ch, fea, dll_directory


def timeline(data, cycles, refinements, until):
    source_frames, source_t = data['frames'], data['times_s']
    zero_frame = data['reference_frames'][1]
    matching = np.flatnonzero(source_frames == zero_frame)
    if not len(matching) or until < source_frames[0] or not np.isfinite(source_frames).all():
        raise ValueError('运动输入缺少循环零位，或者截止帧早于起始帧。')
    zero_idx = int(matching[0])
    if cycles > 1 and zero_idx == len(source_frames)-1:
        raise ValueError('多轮求解需要循环零位之后的运动。')
    indices = np.where(source_frames <= until + 1.e-9)[0]
    rounds = [indices]
    for _ in range(1, cycles):
        if until < source_frames[-1]:
            raise ValueError('A truncated first cycle cannot be repeated.')
        rounds.append(np.arange(zero_idx + 1, len(source_frames)))
    indices = np.concatenate(rounds)
    round_ids = np.concatenate([np.full(len(indices), i) for i, indices in enumerate(rounds, 1)])
    basic_dt = float(source_t[1] - source_t[0])
    times = np.arange(len(indices), dtype=float)*basic_dt
    main_ticks = np.arange(len(indices))*refinements
    ticks = np.arange(main_ticks[-1]+1)
    alpha = ((ticks % refinements) / refinements)[:, None, None]
    previous = ticks//refinements
    following = np.minimum(previous+1, len(indices)-1)
    return indices, round_ids, times, alpha, previous, following


def source_sample(data, clock, tick):
    """Identify a fractional frame, including the step across a cycle boundary."""
    indices, cycles, _, interp, previous, following = clock
    frames = data['frames']
    left, right = previous[tick], following[tick]
    fraction = interp[tick, 0, 0]
    first, last = frames[indices[left]], frames[indices[right]]
    if fraction and cycles[left] != cycles[right]:
        first = data['reference_frames'][1]
        return first + fraction * (last - first), cycles[right]
    return first + fraction * (last - first), cycles[left]


def step_description(data, clock, tick, dt):
    frame, cycle = source_sample(data, clock, tick)
    return f'第 {cycle} 轮 F{frame:.9g}，t={tick*dt:.6f} s，步长 {dt*1000:.6g} ms'


def section_geometry(points, directors, s0, divisions):
    """Reconstruct the preformed smooth centerline using Chrono nodal positions and X directors."""
    t = np.linspace(0., 1., divisions + 1)[None, :, None]
    p0, p1 = points[:-1, None, :], points[1:, None, :]
    metric_scale = norms(points[1:] - points[:-1])[:, None, None]
    d0 = directors[:-1, None, :]*metric_scale
    d1 = directors[1:, None, :]*metric_scale
    # Use relative positions so nearby floating coordinates do not cancel.
    edge = p1 - p0
    line = p0 + hermite(0.0, edge, d0, d1, t)
    dp = (-6*t**2 + 6*t)*edge + (3*t**2 - 4*t + 1)*d0 + (3*t**2-2*t)*d1
    ddp = (-12*t+6)*edge + (6*t-4)*d0 + (6*t-2)*d1
    speed = norms(dp)
    curvature = norms(np.cross(dp, ddp)) / np.maximum(speed**3, 1e-25)
    el, q = np.unravel_index(np.argmax(curvature), curvature.shape)
    along = s0[el] + t[0,q,0]*(s0[el+1] - s0[el])
    return np.concatenate((line[:, :-1].reshape(-1,3), points[-1:])), curvature[el,q], along


def node_bend(points, reference_arc):
    edges = np.diff(points, axis=0)
    left, right = edges[:-1], edges[1:]
    curvature = 2 * norms(np.cross(left, right)) / (
        norms(left) * norms(right) * norms(left+right)
    )
    peak = int(np.argmax(curvature))
    return 1000/max(curvature[peak], 1.e-12), 1000*reference_arc[peak+1]


def add_euler_beams(ch, fea, mesh, nodes, material):
    """Join preformed cable nodes while preserving their reference orientations."""
    basis = ch.ChMatrix33d()
    beams = []
    for left, right in zip(nodes, nodes[1:]):
        beam = fea.ChElementBeamEuler()
        beam.SetNodes(left, right)
        beam.SetSection(material)
        y = (left.GetRot().GetAxisY() + right.GetRot().GetAxisY()).GetNormalized()
        basis.SetFromAxisX(right.GetPos() - left.GetPos(), y)
        q_inv = basis.GetQuaternion().GetConjugate()
        beam.SetNodeAreferenceRot(q_inv * left.GetRot())
        beam.SetNodeBreferenceRot(q_inv * right.GetRot())
        mesh.AddElement(beam)
        beams.append(beam)
    return beams


def span_spec(model, span):
    segment = index_by_id(flexible(model))[span]
    indices = {anchor['id']: index for index, anchor in enumerate(model['anchors'])}
    ends = [indices[segment[key]] for key in ('from', 'to')]
    kinds = [model['anchors'][index]['constraint'] for index in ends]
    guides = [indices[key] for key in segment['guides']]
    return ends, path_slice(model, segment), kinds, guides


def beam_preform(data, model, span, origin, elements, length_mm):
    ends, path, _, guide_ids = span_spec(model, span)
    a = ends[0]
    shape = data['paths'][0, path].copy()-origin
    shape[[0,-1]] = data['anchor_positions'][0,ends]-origin
    tangents = data['anchor_tangents'][0,ends]
    if len(shape) < 2 or np.any(norms(np.diff(shape, axis=0)) < 1.e-12):
        raise ValueError(f'{span} 预形中心线包含缺失或重合的点。')
    knots = ()
    if guide_ids:
        vertices = [model['anchors'][index]['vertex'] - path.start for index in guide_ids]
        shape[vertices] = data['anchor_positions'][0,guide_ids]-origin
        directions = data['anchor_tangents'][0,[a, *guide_ids, ends[1]]]
        start, preform_scale, guide_length, knots = guide_preform(
            shape, directions, vertices, elements, length_mm/1000, make_reference)
    else:
        start, preform_scale, guide_length = make_reference(shape, tangents, elements, length_mm/1000)
    node_tangents = np.vstack((tangents[0], unit(start[2:] - start[:-2]), tangents[1]))
    if guide_ids:
        node_tangents[knots] = directions[1:-1]
    return start, node_tangents, knots, preform_scale, guide_length


def beam_steps(data, args, ch, fea, system, origin, tag, contact, detail_writer, clock):
    """Supply boundary conditions before the common step, then read this beam's state."""
    ends, _, kinds, guide_ids = span_spec(args.model, args.span)
    a = ends[0]
    start, node_tangents, knots, preform_scale, guide_length = beam_preform(
        data, args.model, args.span, origin, args.elements, args.length_mm)
    reference_arc = arc(start)
    mesh = fea.ChMesh()
    mesh.SetTag(tag)
    mesh.SetName(args.span)

    def vec(xyz):
        return ch.ChVector3d(*map(float,xyz))

    gravity = args.gravity
    mesh.SetAutomaticGravity(any(gravity))

    material = fea.ChBeamSectionEulerEasyCircular(
        args.diameter_mm / 1000, args.young_mpa * 1e6,
        args.young_mpa * 1e6 / (2*(1+args.poisson)), args.density,
    )
    material.SetRayleighDampingBeta(args.rayleigh_beta)
    material.SetRayleighDampingAlpha(args.rayleigh_alpha)
    nodes = []
    normal = unit(data['anchor_world'][0,a,:3,0])
    if abs(normal @ node_tangents[0]) > .99:
        normal = unit(data['anchor_world'][0,a,:3,1])
    basis = ch.ChMatrix33d()
    for point, tangent in zip(start, node_tangents):
        basis.SetFromAxisX(vec(tangent),vec(normal))
        q = basis.GetQuaternion()
        n = fea.ChNodeFEAxyzrot(ch.ChFramed(vec(point),q))
        mesh.AddNode(n)
        nodes.append(n)
        axis_y = q.GetAxisY()
        normal = np.asarray((axis_y.x,axis_y.y,axis_y.z))

    beams = add_euler_beams(ch, fea, mesh, nodes, material)

    structure = contact is not None and contact.structure
    fixtures = contact is not None and contact.fixtures
    cable_contact = contact is not None and contact.cables
    if contact is not None:
        contact.add_beam(mesh, nodes, args.diameter_mm/2000, index_by_id(flexible(args.model))[args.span])
    system.Add(mesh)

    ground = ch.ChBody()
    ground.SetFixed(True)
    system.Add(ground)
    links = [EndConstraint(ch, system, ground, node, kind)
             for node, kind in zip((nodes[0], nodes[-1]), kinds)]
    guides = [SlidingGuide(ch, system, nodes, reference_arc, knot, args.model['anchors'][index]['id'],
                           data['anchor_positions'][:,index]-origin, args.guide_stiffness)
              for knot, index in zip(knots, guide_ids)] if guide_ids else []
    guide_peaks = np.zeros(len(guides))
    indices, cycle, times, interp, previous, following = clock
    pos0 = data['anchor_positions'][indices][:,ends,:] - origin
    poses = data['anchor_world'][indices][:,ends,:3,:3].copy()
    # Remove scale and numerical non-orthogonality by orthogonal polar decomposition.
    r_u, _, r_v = np.linalg.svd(poses)
    rigid = r_u @ r_v
    initial_nodes = np.stack([

        np.column_stack([[x.x,x.y,x.z] for x in (nodes[n].GetRot().GetAxisX(),
                         nodes[n].GetRot().GetAxisY(),nodes[n].GetRot().GetAxisZ())])
        for n in (0,-1)
    ])
    pin_orientations = rigid @ (np.swapaxes(rigid[0],-2,-1) @ initial_nodes)
    q0 = np.array([[orientation_quaternion(r) for r in rr] for rr in pin_orientations])
    position_targets = (1-interp)*pos0[previous] + interp*pos0[following]
    # Keep each prescribed quaternion in the same hemisphere as its predecessor.
    sign_change = np.where((q0[:-1]*q0[1:]).sum(axis=-1,keepdims=True)<0,-1.,1.)
    q0[1:] *= np.cumprod(sign_change, axis=0)
    quat_targets = unit((1-interp)*q0[previous] + interp*q0[following])
    cubic = int(args.replay_divisions)
    dt = float(data['times_s'][1] - data['times_s'][0]) / args.refinements
    frames = data['frames'][indices]
    frame_spacing = data['frames'][1] - data['frames'][0]
    last_tick = len(position_targets) - 1
    contact_names = ((CONTACT_METRIC_NAMES if structure else ()) + (CABLE_METRIC_NAMES if cable_contact else ())
                     + (FIXTURE_METRIC_NAMES if fixtures else ()))
    step_contacts = np.empty((last_tick + 1, len(contact_names)))
    max_spacing = 0.
    node_stride = args.node_output_every if detail_writer is not None else 0
    section_stride = args.section_output_every if detail_writer is not None else 0
    coordinates, node_frames, centerlines = [], [], []
    replay_ids, stats = [], []
    element_strain, section_wrenches = [], []
    wrenches = [ch.ChVector3d(), ch.ChVector3d()]
    worst_follow = 0.
    max_step_iters = 0
    max_position_error = .01
    max_rotation_error = .01
    print(f'{args.span} {args.length_mm:g} mm; F{frames[0]:g} guide {1000*guide_length:.3f} mm; {len(position_targets)} integration samples, dt={dt:.6g} s',flush=True)

    for tick, (targets, orientation) in enumerate(zip(position_targets, quat_targets)):
        targets_p = [vec(v) for v in targets]
        targets_q = [ch.ChQuaterniond(*map(float,q)) for q in orientation]
        time = tick*dt
        for link, p, q in zip(links, targets_p, targets_q):
            link.prescribe(p, q, time, dt)
        for guide in guides:
            guide.advance(indices[previous[tick]], indices[following[tick]], float(interp[tick,0,0]))
        iterations = yield
        max_step_iters = max(max_step_iters, int(iterations))
        pi, ri = zip(*(link.errors(p, q) for link, p, q in zip(links, targets_p, targets_q)))
        try:
            readings = [guide.measure() for guide in guides]
        except GuideTrackingError as error:
            label = display_names(args.model)['anchors'][str(error)]
            raise RuntimeError(
                f'滑动导向超出可追踪区间（{label}）。{step_description(data, clock, tick, dt)}。'
                '请检查导向轨迹和线长，或增加「每子步积分细分」后复算。') from None
        for index, (error, _, position) in enumerate(readings):
            guide_peaks[index] = max(guide_peaks[index], error)
            if index and readings[index-1][2] >= position:
                raise RuntimeError('相邻导向的材料位置交叉，请检查导向轨迹和穿线顺序。')
        worst_follow=max(worst_follow,max(pi))
        if max(pi)>max_position_error or max(ri)>max_rotation_error:
            raise RuntimeError(f'At simulation t={time:.6f} s endpoint-follow error {max(pi):.4g} mm, {max(ri):.4g} deg.')
        record_nodes = node_stride and (tick % node_stride == 0 or tick == last_tick)
        record_sections = section_stride and (tick % section_stride == 0 or tick == last_tick)
        if record_nodes or record_sections:
            source_frame, source_cycle = source_sample(data, clock, tick)
            if record_nodes:
                detail_writer.record_nodes(tick, time, source_frame, source_cycle, nodes, origin)
            if record_sections:
                detail_writer.record_elements(tick, time, source_frame, source_cycle, beams)

        if contact is not None:
            step_contacts[tick] = contact.collect(tag)
            if not np.isfinite(step_contacts[tick]).all():
                raise RuntimeError(f'{args.span} 接触指标无效。{step_description(data, clock, tick, dt)}。')
        if tick % args.refinements:
            continue

        idx = tick//args.refinements
        p = np.asarray([[n.GetPos().x,n.GetPos().y,n.GetPos().z] for n in nodes])
        q = np.asarray([[n.GetRot().e0,n.GetRot().e1,n.GetRot().e2,n.GetRot().e3] for n in nodes])
        if not np.isfinite(p).all() or not np.isfinite(q).all():
            raise RuntimeError(f'Non-finite state at t={time:.6f} s.')
        phys = p+origin
        line, bend, _ = section_geometry(p, quaternion_axis_x(q), reference_arc, cubic)
        geometric_radius, at = node_bend(p, reference_arc)
        spacing = norms(np.diff(p, axis=0))
        max_spacing = max(max_spacing, float(spacing.max()))
        strain = spacing/np.diff(reference_arc)-1.
        if tick:
            force_moment = np.asarray([link.reaction() for link in links])
        else:
            force_moment = np.zeros((2,2))
        forces = np.empty(len(beams))
        max_k, max_twist = 0., 0.
        e_i = material.GetBendingRigidityY()
        g_j = material.GetTorsionRigidityX()
        values = np.empty((len(beams),3,6))
        for j,beam in enumerate(beams):
            for k,eta in enumerate((-1.,0.,1.)):
                force, torque = wrenches
                if tick:
                    beam.EvaluateSectionForceTorque(eta, force, torque)
                values[j,k] = [force.x,force.y,force.z,torque.x,torque.y,torque.z]
            forces[j] = values[j,1,0]
            max_k = max(max_k, (norms(values[j,:,4:6])/e_i).max())
            max_twist = max(max_twist, np.abs(values[j,:,3]/g_j).max())
        stats.append((geometric_radius,1000/max(bend,1e-12),at,
                      force_moment[0,0],force_moment[1,0],force_moment[0,1],force_moment[1,1],
                      strain.min(),strain.max(),(spacing.sum()/reference_arc[-1])-1.,
                      forces.max(),forces.min(),max_k,max_twist,*pi,*ri,iterations if tick else 0.))
        if contact is not None:
            stats[-1] += tuple(step_contacts[tick])
        stats[-1] += tuple(value for row in readings for value in row)
        frame = frames[idx]
        if abs(frame-round(frame))<1e-8:
            replay_ids.append(idx)
            coordinates.append(phys)
            node_frames.append(q)
            centerlines.append(line+origin)
            element_strain.append(strain)
            section_wrenches.append(values)
        if tag == 1 and idx and idx % max(1, 240 // args.refinements) == 0:
            print(f'progress {idx}/{len(indices)-1}, source frame {frame:g}, cycle {cycle[idx]}, max iterations {max_step_iters}',flush=True)

    rest_length_mm = 1000*sum(beam.GetRestLength() for beam in beams)
    if abs(rest_length_mm-args.length_mm)>1.e-7:
        raise RuntimeError(f'Chrono rest length mismatch: {rest_length_mm:.9f} mm')
    meta = {
        'span': args.span, 'rest_length_mm': rest_length_mm, f'guide_length_at_F{frames[0]:g}_mm': 1000*guide_length,
        'diameter_mm': args.diameter_mm, 'young_MPa': args.young_mpa, 'poisson_ratio': args.poisson,
        'shear_MPa': args.young_mpa/(2*(1+args.poisson)), 'density_kg_m3': args.density,
        'rayleigh_alpha_s_inv': args.rayleigh_alpha, 'rayleigh_beta_s': args.rayleigh_beta,
        'EA_N': material.GetAxialRigidity(), 'EI_N_m2': material.GetBendingRigidityY(),
        'GJ_N_m2': material.GetTorsionRigidityX(),
        'elements': args.elements, 'initial_reference_frame': int(frames[0]), 'preform_scale': preform_scale,
        'max_sample_spacing_mm': 1000*max_spacing, 'refinements': args.refinements,
        'dt_s': dt, 'hht_alpha': -.2, 'nonlinear_iterations_limit': args.max_iters,
        'nonlinear_step_iterations_max': max_step_iters, 'cycles': args.cycles,
        'gravity_m_s2': list(gravity),
        'gravity_initialization': f'F{frames[0]:g} is the stress-free preform at rest; gravity first acts during time integration.',
        'physical_contact': contact is not None,
        'max_endpoint_tracking_error_mm': worst_follow, 'last_time_s': float(times[-1]),
        'last_source_frame': float(data['frames'][indices[-1]]),
        'coupled': args.coupled, 'endpoint_constraints': kinds, 'structure_contact': structure,
        'fixture_contact': fixtures,
        'cable_contact': cable_contact, 'cycle_reference_frame': int(data['reference_frames'][1]),
        'tracking_note': 'Only constrained components contribute to tracking errors. Free components have zero reaction.',
        'material_note': 'Homogeneous circular beam using the cable properties from the model manifest.',
        'preform_note': 'Initial stress-free preform. Internal guides divide the reference shape only, not the beam.',
        'bend_note': 'node-bend circumcircle or analytic Hermite reconstruct using actual nodal section X axes; not raw EvaluateSectionFrame joints',
        'reaction_note': 'force norm of constraint; moment norm about clamp after removing fixed-frame lever term',
        'substeps_per_frame': int(round(1/frame_spacing))*args.refinements,
    }
    if guides:
        meta['sliding_guides'] = [dict(id=guide.name, stiffness_N_m=guide.stiffness, max_error_mm=float(error),
                                      model='Frictionless transverse penalty at a moving point on a continuous Hermite curve; '
                                            'element association updated between integration steps, no eye clearance or friction.')
                                  for guide, error in zip(guides, guide_peaks)]
    if structure or cable_contact:
        model = 'Hooke SMC with OneStep friction' if contact.law.mu else 'frictionless Hooke SMC'
        meta['contact'] = {
            'model': f'{model}; Beam FE node spheres vs rigid triangle meshes',
            **contact.law.metadata(),
            'contact_radius_mm': args.diameter_mm/2,
            'note': 'Structure contact law. Fixed spans and self-contact are excluded.',
            'metrics_note': 'contact pairs evaluated at integration step start; each force is its vector magnitude, '
                            'including friction when enabled; sum of magnitudes is not a resultant',
        }
        if cable_contact:
            meta['contact'].update(model=f'{model}; swept beam segments' + (' and node spheres vs rigid meshes' if structure else ''),
                                   note='Distinct flexible spans. Linear segment weights and balanced forces and moments '
                                        'at the common contact midpoint. Shared terminal region, fixed spans and '
                                        'within-span self-contact excluded.')
    if fixtures:
        meta['fixture_contact_law'] = {
            **contact.fixture_law.metadata(),
            'model': 'Hooke SMC with OneStep friction' if contact.fixture_law.mu else 'frictionless Hooke SMC',
            'contact_radius_mm': args.diameter_mm/2,
            'note': 'Beam node spheres vs prescribed fixture meshes. Exclusions use current nodal polyline arc '
                    'from the matching end or projected sliding support. Free ends have no exclusion.',
            'metrics_note': 'Pairs at step start. Peaks are the largest single-pair force magnitude and tangential '
                            'force magnitude per sample. The sum of magnitudes is not a resultant.',
        }
    meta['contact_peaks'] = {}
    for column, name in enumerate(contact_names):
        if name.endswith(('_penetration_mm', '_peak_N')):
            step = int(step_contacts[:, column].argmax())
            detected = max(0, step-1)
            frame, round_id = source_sample(data, clock, detected)
            meta['contact_peaks'][name] = dict(value=float(step_contacts[step, column]), step=step,
                                               time_s=detected*dt, cycle=int(round_id), frame=float(frame))
    metric_names = METRIC_NAMES + contact_names
    metric_names += tuple(f'guide_{guide.name}_{field}' for guide in guides
                          for field in ('error_mm', 'force_N', 'rest_position_mm'))
    metrics = np.asarray(stats)
    return dict(frames=frames[replay_ids],times_s=times[replay_ids],cycle=cycle[replay_ids],
                nodes=np.asarray(coordinates),node_frames=np.asarray(node_frames),centerline=np.asarray(centerlines),
                metric_frames=frames,metric_times_s=times,metric_cycle=cycle,metrics=metrics,
                step_contact_names=np.asarray(contact_names, dtype=str), step_contact_metrics=step_contacts,
                metric_names=np.asarray(metric_names),element_reference_arclength_m=reference_arc,
                element_axial_strain=np.asarray(element_strain),section_wrenches=np.asarray(section_wrenches),
                meta_json=np.array(json.dumps(meta,ensure_ascii=False)),diameter_m=args.diameter_mm/1000,
                span=np.asarray(args.span), rest_length_mm=rest_length_mm)


def contact_law(args, prefix):
    kn, gn, mu, kt, gt = (getattr(args, f'{prefix}_{key}') for key in ('kn', 'gn', 'mu', 'kt', 'gt'))
    if kt is None:
        kt = kn
    return ContactLaw(kn, gn, mu, kt if mu else 0., gt if mu else 0.)


def solve_system(data, settings, ch, fea, writers):
    args = settings[0]
    clock = timeline(data, args.cycles, args.refinements, args.until)
    indices, _, _, interp, previous, following = clock
    dt = float(data['times_s'][1]-data['times_s'][0])/args.refinements
    origin = data['anchor_positions'][0, span_spec(args.model, args.span)[0][0]].copy()
    system = ch.ChSystemSMC()
    system.SetNumThreads(1, 1, 1)
    system.SetGravitationalAcceleration(ch.ChVector3d(*args.gravity))
    structure = args.contact_geometry is not None and len(data.get('part_names', ())) > 0
    fixtures = args.fixture_geometry is not None and len(data.get('fixture_names', ())) > 0
    cable_contact = len(settings) > 1
    contact = None
    if structure or fixtures or cable_contact:
        contact = CableContacts(ch, fea, system, origin, data, orientation_quaternion, model=args.model,
                                cables=cable_contact, directory=args.contact_geometry, law=contact_law(args, 'contact'),
                                fixture_directory=args.fixture_geometry, fixture_law=contact_law(args, 'fixture'))
    solver = ch.ChSolverSparseQR() if args.solver == 'QR' else ch.ChSolverSparseLU()
    solver.UseSparsityPatternLearner(True)
    solver.LockSparsityPattern(True)
    system.SetSolver(solver)
    system.SetTimestepperType(ch.ChTimestepper.Type_HHT)
    hht = ch.CastToChTimestepperHHT(system.GetTimestepper())
    hht.SetAlpha(-.2)
    hht.SetMaxIters(args.max_iters)
    hht.SetRelTolerance(1.e-4)
    hht.SetAbsTolerances(1.e-7,1.e-9)
    hht.SetStepControl(False)

    beams = [beam_steps(data, options, ch, fea, system, origin, tag, contact, writer, clock)
             for tag, (options, writer) in enumerate(zip(settings, writers, strict=True), 1)]
    for beam in beams:
        next(beam)
    if contact is not None:
        contact.configure_filters(flexible(args.model) if cable_contact else ())
    results = []
    for tick in range(len(interp)):
        if contact is not None:
            # Chrono detects collisions against the beam at the beginning of the step.
            start = max(0, tick - 1)
            contact.advance(indices[previous[start]], indices[following[start]], float(interp[start,0,0]), dt)
        iterations = 0
        if tick == 0:
            system.Setup()
            system.Update()
            if contact is not None:
                system.ComputeCollisions()
        else:
            system.DoStepDynamics(dt)
            time = tick*dt
            if abs(system.GetChTime()-time)>1.e-8:
                raise RuntimeError(f'Chrono time {system.GetChTime():.9f} missed target {time:.9f}')
            iterations = hht.GetNumStepIterations()
            if hht.GetNumTerminated():
                raise RuntimeError(
                    f'HHT 未收敛。{step_description(data, clock, tick, dt)}，本步迭代 {int(iterations)} 次'
                    f'（上限 {args.max_iters} 次）。请核对运动和接触穿透，或增加「每子步积分细分」后复算。')
        if contact is not None:
            contact.sample()
        for beam in beams:
            try:
                beam.send(iterations)
            except StopIteration as done:
                if tick != len(interp)-1:
                    raise RuntimeError('活动段提前结束。') from done
                results.append(done.value)
    if len(results) != len(settings):
        raise RuntimeError('未能收集全部活动段的求解结果。')
    return results


def solve(data, args, ch, fea, detail_writer=None):
    return solve_system(data, [args], ch, fea, [detail_writer])[0]


def save_output(path, output):
    path.parent.mkdir(parents=True,exist_ok=True)
    np.savez_compressed(path, **output)
    csv_path = path.with_suffix('.csv')
    with csv_path.open('w',newline='',encoding='utf-8-sig') as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(('frame','time_s','cycle',*output['metric_names']))
        writer.writerows(zip(output['metric_frames'],output['metric_times_s'],output['metric_cycle'],*output['metrics'].T))
    print(output['meta_json'].item(), flush=True)
    print(f'Saved {path} and {csv_path}',flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kinematics', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--chrono-root', type=Path, default=CHRONO_INSTALL)
    parser.add_argument('--model', type=Path, help='Cable and span definitions (default: model.json beside kinematics.npz)')
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument('--coupled', action='store_true', help='Solve all flexible spans together; output is a directory')
    selection.add_argument('--span', help='Solve one flexible span by its ID in model.json; output is an NPZ file')
    parser.add_argument('--length-mm', type=float, help='Override length for a single span')
    parser.add_argument('--guide-stiffness', type=float, default=3000., help='Sliding guide transverse penalty in N/m')
    parser.add_argument('--rayleigh-beta', type=float, default=.003)
    parser.add_argument('--rayleigh-alpha', type=float, default=.12)
    parser.add_argument('--elements', type=int, default=36)
    parser.add_argument('--refinements', type=int, default=1)
    parser.add_argument('--cycles', type=int, default=1)
    parser.add_argument('--max-iters', type=int, default=32)
    parser.add_argument('--replay-divisions', type=int, default=4)
    parser.add_argument('--until', type=float, default=np.inf)
    parser.add_argument('--solver', choices=('QR','LU'), default='QR')
    parser.add_argument('--gravity', nargs=3, metavar=('GX', 'GY', 'GZ'), type=float, default=(0., 0., 0.),
                        help='Global acceleration in m/s² (default: 0 0 0; starts from the unloaded preform)')
    for prefix, filename in (('contact', 'rigid_meshes.npz'), ('fixture', 'fixture_meshes.npz')):
        parser.add_argument(f'--{prefix}-geometry', type=Path, help=f'Directory containing {filename}')
        parser.add_argument(f'--{prefix}-kn', type=float, default=300., help='Normal Hooke stiffness in N/m')
        parser.add_argument(f'--{prefix}-gn', type=float, default=.025, help='Normal mass-scaled damping parameter in s^-1')
        parser.add_argument(f'--{prefix}-mu', type=float, default=0., help='Contact friction coefficient (default: 0)')
        parser.add_argument(f'--{prefix}-kt', type=float, help='Tangential OneStep stiffness in N/m (default: Kn when friction is enabled)')
        parser.add_argument(f'--{prefix}-gt', type=float, default=0., help='Tangential mass-scaled damping parameter in s^-1')
    parser.add_argument('--detail-dir', type=Path, help='Optional detail output directory (default: <output-stem>_details)')
    parser.add_argument('--node-output-every', type=int, default=0, metavar='N',
                        help='Write nodes.csv every N integration steps including initial/final (0: off)')
    parser.add_argument('--section-output-every', type=int, default=0, metavar='N',
                        help='Write elements.csv every N integration steps including initial/final (0: off)')
    parser.add_argument('--section-eta', default=None, metavar='LIST',
                        help='Comma-separated ordered section stations in [-1, 1] (use --section-eta=-1,0,1)')
    args = parser.parse_args()
    try:
        args.model = read_model(args.model or args.kinematics.parent / 'model.json')
    except (OSError, ValueError) as error:
        parser.error(f'Cannot load model manifest: {error}')
    if args.coupled and args.length_mm is not None:
        parser.error('--coupled uses all lengths and flexible spans from model.json.')
    if not args.coupled and args.span not in index_by_id(flexible(args.model)):
        parser.error('Please select a flexible span from model.json with --span.')
    positive = (args.contact_kn, args.fixture_kn, args.guide_stiffness)
    if args.length_mm is not None:
        positive += (args.length_mm,)
    if not all(math.isfinite(value) and value > 0 for value in positive):
        parser.error('Length, contact stiffness and guide stiffness must be finite and positive.')
    nonnegative = (args.contact_gn, args.contact_mu, args.contact_gt, args.fixture_gn, args.fixture_mu,
                   args.fixture_gt, args.rayleigh_alpha, args.rayleigh_beta)
    nonnegative += tuple(value for value in (args.contact_kt, args.fixture_kt) if value is not None)
    if not all(math.isfinite(value) and value >= 0 for value in nonnegative):
        parser.error('Contact friction, damping, and tangential stiffness must be finite and nonnegative.')
    if (args.contact_geometry is not None or args.coupled) and args.contact_mu and args.contact_kt == args.contact_gt == 0:
        parser.error('Contact friction needs positive tangential stiffness or damping.')
    if args.fixture_geometry is not None and args.fixture_mu and args.fixture_kt == args.fixture_gt == 0:
        parser.error('Fixture friction needs positive tangential stiffness or damping.')
    if not all(math.isfinite(value) for value in args.gravity):
        parser.error('Gravity acceleration components must be finite.')
    if args.elements<4 or min(args.refinements,args.cycles,args.replay_divisions,args.max_iters)<1 or math.isnan(args.until):
        parser.error('Invalid discretization or timeline.')
    if min(args.node_output_every, args.section_output_every) < 0:
        parser.error('Detail output strides must be nonnegative integers.')
    try:
        etas = DEFAULT_SECTION_ETA if args.section_eta is None else parse_section_eta(args.section_eta)
    except ValueError as error:
        parser.error(str(error))
    with np.load(args.kinematics,allow_pickle=False) as archive:
        keys = ('frames', 'times_s', 'paths', 'anchor_positions', 'anchor_tangents', 'anchor_world')
        if args.contact_geometry is not None and 'part_names' in archive:
            keys += ('part_names',)
            if len(archive['part_names']):
                keys += ('part_world',)
        if args.fixture_geometry is not None:
            if 'fixture_names' not in archive or not len(archive['fixture_names']):
                parser.error('Fixture contact requires fixture meshes and prescribed motion.')
            keys += ('fixture_names', 'fixture_world')
        data = {key:archive[key] for key in keys}
        motion = args.model['motion']
        data['reference_frames'] = archive.get('reference_frames')
        if (not np.array_equal(data['reference_frames'], [motion['start_frame'], motion['reference_frame']])
                or data['frames'][0] != motion['start_frame'] or data['frames'][-1] != motion['end_frame']):
            parser.error('Motion frames do not match model.json.')
        if 'anchor_ids' in archive and archive['anchor_ids'].tolist() != list(index_by_id(args.model['anchors'])):
            parser.error('Anchor order does not match model.json.')
    settings = []
    cables = cable_map(args.model)
    for span in flexible(args.model):
        if args.coupled or span['id'] == args.span:
            options = copy(args)
            options.span = span['id']
            options.length_mm = args.length_mm if args.length_mm is not None else span['length_mm']
            for key in MATERIAL:
                setattr(options, key, cables[options.span][key])
            settings.append(options)
    paths = [args.output / f'{options.span}.npz' if args.coupled else args.output for options in settings]
    ch, fea, dll_hold = chrono_api(args.chrono_root)
    with ExitStack() as files:
        writers = []
        for options in settings:
            if args.coupled:
                directory = (args.detail_dir or args.output / 'details') / options.span
            else:
                directory = args.detail_dir or args.output.with_name(f'{args.output.stem}_details')
            writers.append(files.enter_context(DetailWriter(directory, nodes=bool(args.node_output_every),
                                                           elements=bool(args.section_output_every), etas=etas)))
        outputs = solve_system(data, settings, ch, fea, writers)
    for path, output in zip(paths, outputs):
        save_output(path, output)


if __name__=='__main__':
    main()
