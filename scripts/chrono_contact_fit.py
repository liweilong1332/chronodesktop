"""Fit the untruncated, non-adhesive branch of a single Chrono Hooke contact."""

import csv
from pathlib import Path

import numpy as np


STATIC = ('penetration_mm', 'normal_force_N')
DYNAMIC = STATIC + ('closing_speed_m_s', 'effective_mass_kg')


def read_trials(path, *, validation=False):
    samples = []
    with Path(path).open('r', encoding='utf-8-sig', newline='') as source:
        reader = csv.DictReader(source, strict=True)
        fields = reader.fieldnames or []
        if sorted(fields) not in (sorted(STATIC), sorted(DYNAMIC)):
            raise ValueError(f'{path} 应包含 {", ".join(STATIC)}，动态试验还需同时提供 {", ".join(DYNAMIC[2:])}。')
        for row in reader:
            location = f'{path} 第 {reader.line_num} 行'
            if None in row or None in row.values():
                raise ValueError(f'{location} 的列数与表头不一致。')
            try:
                depth, force = (float(row[name]) for name in STATIC)
                speed = float(row['closing_speed_m_s']) if 'closing_speed_m_s' in row else 0.
                mass = float(row['effective_mass_kg']) if 'effective_mass_kg' in row else None
            except ValueError as error:
                raise ValueError(f'{location} 需要完整的数值。') from error
            if mass is not None and (not np.isfinite(mass) or mass <= 0.):
                raise ValueError(f'{location} 的有效接触质量必须为有限正数。')
            momentum = speed * mass if mass is not None else 0.
            if not np.isfinite([depth, force, momentum]).all() or force < 0.:
                raise ValueError(f'{location} 需要有限数值，压缩力不能为负。')
            if not validation and (depth <= 0. or force <= 0.):
                raise ValueError(f'{location} 拟合只接受正压入量和正法向力，分离和零力数据请用于 --check。')
            samples.append((depth / 1000., momentum, force))
    if not samples:
        raise ValueError(f'{path} 没有试验数据。')
    return np.asarray(samples)


def fit_normal(samples):
    columns = 2 if np.any(samples[:, 1]) else 1
    design = samples[:, :columns]
    scale = np.max(np.abs(design), axis=0)
    if not np.all(scale > 0.):
        raise ValueError('试验数据过小，无法拟合。')
    coefficients, _, rank, _ = np.linalg.lstsq(design / scale, samples[:, 2], rcond=1.e-8)
    if rank < columns:
        raise ValueError('压入量与质量乘闭合速度无法独立辨识 Kn、Gn，请增加不同速度或静态试验。')
    if columns == 2 and abs(coefficients[1]) <= 1.e-14 * max(samples[:, 2]):
        coefficients[1] = 0.
    coefficients /= scale
    if not np.all(np.isfinite(coefficients)) or coefficients[0] <= 0. or np.any(coefficients < 0.):
        raise ValueError('拟合结果不满足 Kn > 0、Gn ≥ 0，请核对速度方向、单位和接触规律。')
    return float(coefficients[0]), float(coefficients[1]) if columns == 2 else None


def residuals(samples, kn, gn):
    depth, momentum, force = samples.T
    if gn is None and np.any(momentum):
        raise ValueError('静态试验无法确定 Gn，不能校验非零速度数据。')
    predicted = np.where(depth > 0., np.maximum(0., kn * depth + (gn or 0.) * momentum), 0.)
    errors = predicted - force
    rmse = np.sqrt(np.mean(errors**2))
    if not np.isfinite(rmse):
        raise ValueError('残差计算溢出，请检查数据量纲。')
    return dict(samples=len(samples), rmse_N=float(rmse), max_abs_error_N=float(np.max(np.abs(errors))))


def calibrate(path, check=None):
    samples = read_trials(path)
    kn, gn = fit_normal(samples)
    result = dict(normal_stiffness_N_m=kn, normal_damping_s_inv=gn, fit=residuals(samples, kn, gn))
    if check is not None:
        result['check'] = residuals(read_trials(check, validation=True), kn, gn)
    return result
