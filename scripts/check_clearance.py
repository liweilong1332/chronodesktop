# SPDX-License-Identifier: GPL-3.0-or-later
"""Run with Blender in background mode. Inputs and geometry use SI units."""

import argparse
import csv
import json
from itertools import combinations
from pathlib import Path
import sys

from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chrono_contact import projected_arc
from chrono_topology import cable_map, flexible, index_by_id, load_model, path_slice, result_model, safety_gap_mm, spans


SAMPLE_STEP = 0.002
NEIGHBOR_ARC = 0.024


class Surface:
    def __init__(self, name, vertices, triangles, transforms):
        self.name = name
        left, _, right = np.linalg.svd(transforms[:, :3, :3])
        self.transform = left @ right
        vertices = vertices @ (self.transform[0].T @ transforms[0, :3, :3]).T
        self.low = vertices.min(axis=0)
        self.high = vertices.max(axis=0)
        self.tree = BVHTree.FromPolygons(vertices.tolist(), triangles.tolist(), all_triangles=True)
        self.origins = transforms[:, :3, 3]

    def check(self, index, samples, sample_arc, exclusion):
        origin = self.origins[index]
        inv = self.transform[index]
        if exclusion:
            center, width = exclusion
            for boundary in (center - width, center + width):
                right = np.searchsorted(sample_arc, boundary)
                if 0 < right < len(sample_arc) and sample_arc[right] > boundary:
                    ratio = (boundary - sample_arc[right - 1]) / (sample_arc[right] - sample_arc[right - 1])
                    point = samples[right - 1] + ratio * (samples[right] - samples[right - 1])
                    samples = np.insert(samples, right, point, axis=0)
                    sample_arc = np.insert(sample_arc, right, boundary)
            allowed = (sample_arc <= center - width) | (sample_arc >= center + width)
        else:
            allowed = np.ones(len(samples), dtype=bool)
        xyz = (samples-origin) @ inv
        bounds = np.linalg.norm(np.maximum(np.maximum(self.low - xyz, xyz - self.high), 0), axis=1)
        distance = float('inf')
        nearest = nearest_hit = None
        for i in np.argsort(bounds):
            if bounds[i] > distance:
                break
            if not allowed[i]:
                continue
            hit, _, _, gap = self.tree.find_nearest(Vector(xyz[i]), min(distance, 1.e20))
            if gap is None:
                continue
            nearest_hit = np.array(hit)
            distance = float(np.linalg.norm(xyz[i] - nearest_hit))
            nearest = i
        begins, ends = xyz[:-1], xyz[1:]
        crosses_box = np.all((np.minimum(begins, ends) <= self.high+1e-7) & (np.maximum(begins, ends) >= self.low-1e-7), axis=1)
        if exclusion:
            crosses_box &= (sample_arc[1:] <= center - width) | (sample_arc[:-1] >= center + width)
        for i in np.flatnonzero(crosses_box):
            vector = Vector(ends[i] - begins[i])
            if vector.length <= 1e-10:
                continue
            hit, _, _, gap = self.tree.ray_cast(Vector(begins[i]), vector, vector.length)
            if gap is not None:
                point = origin + inv @ np.array(hit)
                return 0., sample_arc[i] + gap, point, point, True
        if nearest is None:
            return distance, None, None, None, False
        return distance, sample_arc[nearest], samples[nearest], origin + inv @ nearest_hit, False


def densify(points):
    edges = points[1:]-points[:-1]
    lengths = np.linalg.norm(edges, axis=1)
    if not len(lengths) or not np.all(lengths > 1e-8):
        raise ValueError('净空检查发现重合或无效的中心线顶点。')
    cumulative = np.r_[0, np.cumsum(lengths)]
    counts = np.maximum(1, np.ceil(lengths/SAMPLE_STEP).astype(int))
    starts = np.repeat(np.arange(len(edges)), counts)
    progress = (np.arange(len(starts))-np.repeat(np.cumsum(counts)-counts, counts))/counts[starts]
    coords = points[starts]+progress[:, None]*edges[starts]
    arc = cumulative[starts]+progress*lengths[starts]
    return np.vstack((coords, points[-1])), np.r_[arc, cumulative[-1]]


def contact_between(first, second, *, second_is_same=False, arc_shift=None, neighbor=NEIGHBOR_ARC):
    positions, arc = first
    other, other_arc = second
    tree = KDTree(len(other))
    for index, point in enumerate(other):
        tree.insert(point, index)
    tree.balance()

    best = float('inf')
    for i, point in enumerate(positions):
        if arc_shift is None and not second_is_same:
            best = min(best, tree.find(point)[2])
            continue
        for _, j, distance in tree.find_range(point, min(best, 1.e15)):
            if second_is_same and j <= i:
                continue
            if abs(arc[i]-other_arc[j]-(arc_shift or 0)) >= neighbor:
                best = min(best, distance)
    return best


def interval_records(records, key):
    found = []
    for row in records:
        if not row[key]:
            continue
        if found and found[-1][0] == row['cycle'] and row['frame']-found[-1][2] <= 1.001:
            found[-1][2] = row['frame']
        else:
            found.append([row['cycle'], row['frame'], row['frame']])
    return found


def load_surfaces(directory, motion, fixture=False):
    name_key = 'fixture' if fixture else 'part'
    file = 'fixture_meshes.npz' if fixture else 'rigid_meshes.npz'
    transforms = motion[f'{name_key}_world']
    with np.load(directory/file) as source:
        return [
            Surface(str(name), source[f'vertices_{index}'], source[f'triangles_{index}'], transforms[:, index])
            for index, name in enumerate(motion[f'{name_key}_names'])
        ]


def nearest_block(surfaces, index, samples, arc, own_clips, radius):
    best = float('inf')
    hit_name, hit_arc, hit_point, hit_surface_point = '', None, None, None
    crossings, violations = [], []
    for surface in surfaces:
        clamp = own_clips.get(surface.name)
        distance, at, point, surface_point, through = surface.check(index, samples, arc, clamp)
        if distance < best or (through and not crossings):
            best = distance
            hit_name = surface.name
            hit_arc = float(at)*1000
            hit_point = (point*1000).tolist()
            hit_surface_point = (surface_point*1000).tolist()
        if through:
            crossings.append(surface.name)
        if through or distance < radius:
            violations.append(surface.name)
    return dict(gap_mm=1000*(best-radius) if np.isfinite(best) else None,
                distance_mm=1000*best if np.isfinite(best) else None, part=hit_name, arc_mm=hit_arc,
                point_mm=hit_point, surface_point_mm=hit_surface_point,
                crossed=bool(crossings), crossings=tuple(crossings), collision=bool(violations), violations=tuple(violations))


def surface_columns(kind, block, threshold):
    gap = block['gap_mm']
    columns = dict(available=gap is not None, gap_mm=gap, center_distance_mm=block['distance_mm'],
                   uncertainty_mm=SAMPLE_STEP*500, closest_part=block['part'], closest_arc_mm=block['arc_mm'],
                   closest_point_mm=block['point_mm'], closest_surface_point_mm=block['surface_point_mm'],
                   centerline_crossing=block['crossed'] if gap is not None else None,
                   crossed_parts=' | '.join(block['crossings']), interference=block['collision'] if gap is not None else None,
                   interference_parts=' | '.join(block['violations']),
                   warning=(not block['collision'] and 0 <= gap < threshold) if gap is not None else None)
    return {f'{kind}_{key}': value for key, value in columns.items()}


def check_span(motion, rigid, fixtures, run, radius, model, fixed_gaps=None, threshold=0.):
    span = str(run['span'])
    definition = index_by_id(spans(model))[span]
    frames = run['frames']
    path = run['centerline']
    cycles, times = (run[key] for key in ('cycle', 'times_s'))
    index_array = np.searchsorted(motion['frames'], frames)
    if not np.array_equal(motion['frames'][index_array], frames):
        raise ValueError('净空检查姿态与运动输入不一致。')
    point_indices = {point['id']: number for number, point in enumerate(model['anchors'])}
    endpoints = index_by_id(model['anchors'])
    fixed = [item for item in spans(model) if item['type'] == 'fixed']
    owners = cable_map(model)
    results = []
    for row, index in enumerate(index_array):
        curve = path[row]
        samples, arc = densify(curve)
        own_clips = {}
        for clip in model['fixtures']:
            owner = clip.get('anchor_id')
            if not owner or not clip.get('exclusion_mm') or endpoints[owner]['constraint'] == 'free':
                continue
            if owner not in (definition['from'], definition['to'], *definition.get('guides', [])):
                continue
            if endpoints[owner]['constraint'] == 'sliding' or owner in definition['guides']:
                position = motion['anchor_positions'][index, point_indices[owner]]
                center = projected_arc(samples, arc, position)
            else:
                center = 0 if owner == definition['from'] else arc[-1]
            own_clips[clip['name']] = (center, clip['exclusion_mm']/1000)
        block = nearest_block(rigid, index, samples, arc, {}, radius)
        fixture = nearest_block(fixtures, index, samples, arc, own_clips, radius)
        self_distance = contact_between((samples, arc), (samples, arc), second_is_same=True, neighbor=max(NEIGHBOR_ARC, 6*radius))
        if fixed_gaps is None:
            fixed_gap = min((pair_gap(definition, other, (samples, arc),
                                      densify(motion['paths'][index, path_slice(model, other)]),
                                      radius + owners[other['id']]['diameter_mm']/2000) for other in fixed), default=float('inf'))
        else:
            fixed_gap = fixed_gaps[row]
        results.append(dict(
            frame=float(frames[row]), time_s=float(times[row]), cycle=int(cycles[row]),
            safety_gap_mm=threshold,
            **surface_columns('structure', block, threshold), **surface_columns('fixture', fixture, threshold),
            self_gap_within_mm=1000*(self_distance-2*radius) if np.isfinite(self_distance) else None, self_overlap=self_distance<2*radius,
            self_gap_against_fixed_mm=float(fixed_gap) if np.isfinite(fixed_gap) else None, fixed_span_overlap=bool(fixed_gap<0),
        ))
        if row and row % 250 == 0:
            print(span, float(run['rest_length_mm']), 'positions processed', row, '/', len(path), flush=True)
    return results


def summaries(records, reference):
    keys = ('structure_centerline_crossing', 'structure_interference', 'structure_warning',
            'fixture_centerline_crossing', 'fixture_interference', 'fixture_warning', 'self_overlap', 'fixed_span_overlap')
    phases = {'all': records}
    for row in records:
        phase = 'before_reference' if row['frame'] < reference else f'cycle_{row["cycle"]}'
        phases.setdefault(phase, []).append(row)
    result = {}
    for name, group in phases.items():
        result[name] = dict(samples=len(group))
        for key in keys:
            valid = [row for row in group if row[key] is not None]
            result[name][key] = dict(count=sum(row[key] for row in valid) if valid else None,
                                     samples=len(valid), intervals=interval_records(valid, key))
        for key in ('structure_gap_mm', 'fixture_gap_mm', 'self_gap_within_mm', 'self_gap_against_fixed_mm'):
            extreme = min((row for row in group if row[key] is not None), key=lambda row: row[key], default=None)
            result[name][key] = extreme
        result[name]['structure_parts'] = sorted({part for row in group for part in row['structure_interference_parts'].split(' | ') if part})
        result[name]['fixture_parts'] = sorted({part for row in group for part in row['fixture_interference_parts'].split(' | ') if part})
    return result


def pair_gap(first, second, left, right, radii):
    shift = None
    if first['to'] == second['from']:
        shift = left[1][-1]
    elif second['to'] == first['from']:
        shift = -right[1][-1]
    return 1000 * (contact_between(left, right, arc_shift=shift, neighbor=max(NEIGHBOR_ARC, 3*radii)) - radii)


def read_run(path):
    with np.load(path, allow_pickle=False) as source:
        keys = ('span', 'frames', 'cycle', 'times_s', 'centerline', 'diameter_m', 'rest_length_mm')
        return {key: source[key] for key in keys}


def write_results(prefix, name, radius, results, model):
    prefix.parent.mkdir(parents=True, exist_ok=True)
    with prefix.with_suffix('.csv').open('w', newline='', encoding='utf-8-sig') as output:
        writer = csv.DictWriter(output, fieldnames=results[0].keys())
        writer.writeheader()
        writer.writerows(results)
    summary = summaries(results, model['motion']['reference_frame'])
    report = dict(source_run=name, radius_mm=1000*radius, safety_gap_mm=results[0]['safety_gap_mm'],
                  separate_arc_mm=1000*max(NEIGHBOR_ARC, 6*radius),
                  fixture_exclusions=model['fixtures'], sample_step_mm=1000*SAMPLE_STEP, summary=summary)
    prefix.with_suffix('.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    print(name, 'poses', len(results), 'structural crossings', summary['all']['structure_centerline_crossing']['count'],
          'structure interference', summary['all']['structure_interference']['count'],
          'minimum sampled structure surface gap (mm)', (summary['all']['structure_gap_mm'] or {}).get('structure_gap_mm'),
          'fixture interference', summary['all']['fixture_interference']['count'],
          'minimum sampled fixture surface gap (mm)', (summary['all']['fixture_gap_mm'] or {}).get('fixture_gap_mm'), flush=True)


def assembly(folder, motion, model, rigid, fixtures):
    destination = folder / 'clearance'
    threshold = safety_gap_mm(folder)
    destination.mkdir(exist_ok=True)
    runs = {span['id']: read_run(folder / (span['id'] + '.npz')) for span in flexible(model)}
    first = next(iter(runs.values()))
    for key, run in runs.items():
        if str(run['span']) != key or any(not np.array_equal(run[field], first[field]) for field in ('cycle', 'frames', 'times_s')):
            raise ValueError('各活动段必须按同一轮次、姿态及时间检查。')
    indices = np.searchsorted(motion['frames'], first['frames'])
    if not np.array_equal(motion['frames'][indices], first['frames']):
        raise ValueError('回放帧在运动文件中缺失。')
    definitions = index_by_id(spans(model))
    owners = cable_map(model)
    radii = {key: float(runs[key]['diameter_m'])/2 if key in runs else cable['diameter_mm']/2000 for key, cable in owners.items()}
    lines = {key: runs[key]['centerline'] if key in runs else motion['paths'][indices, path_slice(model, span)]
             for key, span in definitions.items()}
    pairs = {(left, right): {'from': left, 'to': right, 'gap_mm': None, 'cycle': None, 'frame': None,
                            'interference_frames': 0, 'samples': 0} for left, right in combinations(definitions, 2)}
    fixed = {key: dict(gap_mm=None, part=None, cycle=None, frame=None, interference_frames=0 if rigid else None)
             for key in definitions if key not in runs}
    fixed_gaps = {key: np.full(len(indices), np.inf) for key in runs}
    with (destination / 'pairs.csv').open('w', encoding='utf-8-sig', newline='') as pair_file, \
            (destination / 'fixed.csv').open('w', encoding='utf-8-sig', newline='') as fixed_file:
        pair_writer, fixed_writer = csv.writer(pair_file), csv.writer(fixed_file)
        pair_writer.writerow(('cycle', 'frame', 'time_s', 'from', 'to', 'gap_mm', 'interference'))
        fixed_writer.writerow(('cycle', 'frame', 'time_s', 'span', 'gap_mm', 'part', 'interference'))
        for row, index in enumerate(indices):
            cycle, frame, when = int(first['cycle'][row]), int(first['frames'][row]), float(first['times_s'][row])
            dense = {key: densify(paths[row]) for key, paths in lines.items()}
            for (left, right), record in pairs.items():
                gap = pair_gap(definitions[left], definitions[right], dense[left], dense[right], radii[left]+radii[right])
                if not np.isfinite(gap):
                    pair_writer.writerow((cycle, frame, when, left, right, None, None))
                    continue
                pair_writer.writerow((cycle, frame, when, left, right, gap, gap < 0))
                if record['gap_mm'] is None or gap < record['gap_mm']:
                    record.update(gap_mm=float(gap), cycle=cycle, frame=frame, index=row)
                record['samples'] += 1
                record['interference_frames'] += int(gap < 0)
                if (left in fixed) != (right in fixed):
                    gaps = fixed_gaps[right if left in fixed else left]
                    gaps[row] = min(gaps[row], gap)
            for key, record in fixed.items():
                block = nearest_block(rigid, index, *dense[key], {}, radii[key])
                gap = block['gap_mm']
                fixed_writer.writerow((cycle, frame, when, key, gap, block['part'], block['collision'] if rigid else None))
                if gap is not None:
                    record['interference_frames'] += int(block['collision'])
                    if record['gap_mm'] is None or gap < record['gap_mm']:
                        record.update(gap_mm=gap, cycle=cycle, frame=frame, part=block['part'], index=row)
    for record in pairs.values():
        if not record['samples']:
            record['interference_frames'] = None
    for key, run in runs.items():
        results = check_span(motion, rigid, fixtures, run, radii[key], model, fixed_gaps[key], threshold)
        write_results(destination / key, key + '.npz', radii[key], results, model)
    summary = dict(pairs=list(pairs.values()), fixed=fixed, sample_step_mm=1000*SAMPLE_STEP,
                   adjacent_exclusion='max(24 mm, 3 × sum of radii) along connected centerline')
    (destination / 'assembly.json').write_text(json.dumps(summary, ensure_ascii=False, allow_nan=False, indent=2), encoding='utf-8')


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-folder', type=Path, help='Check all spans in a workbench run directory')
    for key in ('input_dir', 'run', 'output_prefix'):
        parser.add_argument(key, type=Path, nargs='?')
    args = parser.parse_args(argv)
    if args.run_folder:
        if args.input_dir or args.run or args.output_prefix:
            parser.error('Use --run-folder alone, or input_dir run output_prefix for one span.')
        directory = args.run_folder / 'inputs'
        model = result_model(args.run_folder)
    elif args.input_dir and args.run and args.output_prefix:
        directory = args.input_dir
        model = load_model(directory)
    else:
        parser.error('Provide --run-folder or input_dir run output_prefix.')
    with np.load(directory/'kinematics.npz', allow_pickle=False) as source:
        keys = ('frames', 'part_names', 'part_world', 'fixture_names', 'fixture_world', 'paths', 'anchor_positions')
        motion = {key: source[key] for key in keys}
    rigid = load_surfaces(directory, motion)
    fixtures = load_surfaces(directory, motion, True)
    if args.run_folder:
        return assembly(args.run_folder, motion, model, rigid, fixtures)
    run = read_run(args.run)
    radius = float(run['diameter_m'])/2
    results = check_span(motion, rigid, fixtures, run, radius, model, threshold=safety_gap_mm(args.run.parent))
    write_results(args.output_prefix, args.run.name, radius, results, model)


if __name__ == '__main__':
    main(sys.argv[sys.argv.index('--')+1:])
