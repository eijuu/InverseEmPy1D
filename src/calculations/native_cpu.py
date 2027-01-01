# InverseEmPy1D
# Copyright 2026 Bashkeev Aiur Saianovich by Siberian School of Geoscience (iPolytech)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


"""Optional FP64 CPU solver for InverseEmPy1D. No library is opened on import."""
import ctypes as ct
from functools import lru_cache
import os
from pathlib import Path
import sys

import empymod
import numpy as np

from ..utils import tdem_waveform


def enabled(point=None):
    name = point.backend if point is not None else None
    if name is None:
        name = os.environ.get('INVERSEEMPY1D_BACKEND', 'empymod').strip().lower()
    if name not in ('empymod', 'native'):
        raise ValueError('INVERSEEMPY1D_BACKEND must be empymod or native')
    return name == 'native'


@lru_cache(maxsize=1)
def library():
    path = Path(__file__).resolve().parents[2] / 'lib' / (
        'empymod_cpu.dll' if sys.platform == 'win32' else 'libempymod_cpu.so')
    try:
        lib = ct.CDLL(str(path))
        lib.ie_cpu_width.argtypes = []
        lib.ie_cpu_width.restype = ct.c_int
        lib.ie_cpu_solve.argtypes = [ct.c_int]*6 + [ct.c_void_p]*4
        lib.ie_cpu_solve.restype = ct.c_int
    except (OSError, AttributeError) as exc:
        raise RuntimeError(
            f'Cannot load {path}. Build the library with native/cpu/build.py '
            f'or select Options → Calculation mode → CPU Empymod. {exc}'
        ) from exc
    width = lib.ie_cpu_width()
    if width not in (1, 4, 8):
        raise RuntimeError(f'Invalid lane count {width}')
    return lib, width


@lru_cache(maxsize=64)
def _plan(src, rx, ry, height, count, hankel, fourier, turn_off, times, minima):
    # Same geometry and waveform as PointSounding._direct_problem in InverseEmPy1D.
    u = empymod.utils
    line = u.check_bipole(list(src), 'src', False, 0)[0]
    nodes, _, _, weights, ns, length = u.get_azm_dip(line, 0, 1, count, False, 1, 'src', 0)
    ns = int(ns)
    off, phi = u.get_off_ang(nodes, [np.array([rx]), np.array([ry])], ns, 1, 0)
    angle = empymod.kernel.angle_factor(phi, 16, False, True)
    filt = getattr(empymod.filters.Hankel(), hankel)
    lam = empymod.transform.get_dlf_points(filt, off, 0)[0]
    factors = -angle * weights * length[0] / (4 * np.pi * off)
    t, freq, ft, ftarg, signal = u.check_time(
        np.asarray(times), tdem_waveform(turn_off), 'dlf', {'dlf': fourier}, 0, new=True)
    freq = np.maximum(freq, dict(minima)['min_freq'])
    mu = 4e-7 * np.pi
    eps = 1 / (mu * 299792458**2)
    omega = (2 * np.pi * freq[:, None]) * np.array([mu, eps])
    packed = np.ascontiguousarray(np.r_[-nodes[2][0], height, omega.ravel(),
                                       np.square(lam).ravel(), filt.j1, factors], dtype=np.float64)
    nk = len(filt.j1)
    if packed.size != 2 + 2 * len(freq) + ns * nk + nk + ns or not np.isfinite(packed).all():
        raise ValueError('Invalid native geometry or frequency grid')
    return packed, ns, nk, t, freq, ft, ftarg, signal


def check_geometry(point):
    a, b = point.point_a_rel, point.point_b_rel
    if not (a.y == b.y and a.z == b.z and a.z <= 0 and b.x > a.x and point.loop_height >= 0):
        raise ValueError(
            f'Profile {point.pr}, picket {point.pk}. CPU Native requires a horizontal AB '
            'along local +X in air and a nonnegative loop height. Choose CPU Empymod.'
        )


def field(point, log_rho, depths, indices=(), *, log_thickness=False):
    """Depths are in metres. Return derivatives in ln(rho) and h or ln(h)."""
    check_geometry(point)
    a, b, r = point.point_a_rel, point.point_b_rel, point.coordinate_rel
    minima = empymod.get_minimum()
    geom, ns, nk, t, freq, ft, ftarg, signal = _plan(
        (a.x, b.x, a.y, b.y, a.z, b.z), r.x, r.y, point.loop_height, point.src_pts,
        point.hankel_func_arg, point.fourier_func_arg, point.turn_off, tuple(point.times),
        tuple(minima.items()))
    # Preserve the input rounding of the empymod path for stored float32 models.
    rho = np.asarray(np.exp(log_rho), dtype=np.float64)
    depth = np.asarray(depths, dtype=np.float64)
    n = rho.size
    if rho.shape != (n,) or not n or depth.shape != (n - 1,):
        raise ValueError('Expected N log resistivities and N-1 interface depths')
    h = np.diff(depth, prepend=0.)
    if not np.isfinite(rho).all() or not np.isfinite(h).all() or np.any(h <= 0):
        raise ValueError('Invalid native model')
    model = np.ascontiguousarray(np.r_[1 / np.maximum(rho, minima['min_res']), h], dtype=np.float64)
    idx = np.asarray(indices)
    if (idx.ndim != 1 or (idx.size and idx.dtype.kind not in 'iu')
            or np.any(idx < 0) or np.any(idx >= len(model))
            or np.any(idx[1:] <= idx[:-1])):
        raise ValueError('Expected increasing model indices')
    idx = idx.astype(np.intp, copy=False)
    rows = np.zeros(2 * n - 1, dtype=np.int32)
    nr = 1 + len(idx)
    rows[idx] = np.arange(1, nr)
    spectrum = np.empty((nr, len(freq)), dtype=np.complex128)
    lib, width = library()
    code = lib.ie_cpu_solve(width, len(freq), ns, nk, n, nr, geom.ctypes.data,
                            model.ctypes.data, rows.ctypes.data, spectrum.ctypes.data)
    if code == 2:
        raise MemoryError('Cannot allocate native layer workspace')
    if code:
        raise RuntimeError(f'Native TE kernel failed with status {code}')
    # Filter every column before applying the common linear Fourier transform.
    point.bandpass(None, {'freq': freq, 'EM': spectrum.T})
    tem = empymod.model.tem(spectrum.T, np.empty(nr), freq, t, signal, ft, ftarg)[0]
    # Apply the same receiver area and polarity to the field and all derivatives.
    curves = np.asarray(tem).reshape(len(point.times), nr) * point.loop_area
    if not np.isfinite(curves).all():
        raise FloatingPointError('Non-finite native response')
    jac = curves[:, 1:]
    # C++ already differentiates ln(h). Only convert for callers requesting dF/dh.
    if idx.size:
        if not log_thickness:
            thickness = idx >= n
            jac[:, thickness] /= h[idx[thickness] - n]
        clamped = np.flatnonzero(rho < minima['min_res'])
        if clamped.size:
            jac[:, np.isin(idx, clamped)] = 0.
    return curves[:, 0].copy(), jac


def objective(point, x, thickness=None, *, log_thickness=False):
    """Return the weighted objective and gradient in x's coordinates. VCI thicknesses are in metres."""
    if point.use_robust:
        raise ValueError('Hampel smoothing requires numerical differentiation')
    x = np.asarray(x, dtype=np.float64)
    vci = thickness is not None
    n = len(point.get_param_rho())
    if x.shape != ((n if vci else 2 * n - 1),):
        raise ValueError('Incorrect optimizer coordinates')
    if vci:
        h = thickness
    else:
        h = np.exp(x[n:]) if log_thickness else x[n:]
    theory, jac = field(point, x[:n], np.cumsum(h), np.arange(len(x)),
                        log_thickness=log_thickness)
    point.theory_curve = theory
    window, keep, d = point.error_window()
    grad = np.zeros_like(x)
    if d.size:
        weights = point.error_weights(window, keep)
        residual = (d - theory[window][keep]) / d
        square = np.mean(weights * residual**2)
        grad[:] = jac[window][keep].T @ (-weights * residual / d) / d.size
    else:
        square = 999.**2
    if vci:
        alpha = point.alpha_coefficient_tikhonov
        delta = np.diff(x)
        square += alpha * (delta @ delta)
        grad[:-1] -= alpha * delta
        grad[1:] += alpha * delta
    value = float(np.sqrt(square))
    if value:
        grad /= value
    else:
        grad.fill(0.)
    point.error_value = value
    return value, grad
