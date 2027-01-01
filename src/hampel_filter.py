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


import numpy as np
from numba import njit
from numpy.typing import NDArray


@njit
def __mad(uwn: NDArray[np.float64]) -> np.float64:
    m = np.median(uwn)
    uw = np.abs(uwn - m)
    return np.median(uw) * 1.4826


@njit
def __delta_psi_function(x: float, c1: float = 1.2, c2: float = 3.5, c3 : float = 8) -> float:
    abs_x = abs(x)
    if abs_x < c1:
        return 1
    elif c1 <= abs_x < c2:
        return 0
    elif c2 <= abs_x < c3:
        return c1 / (c2 - c3)
    else:
        return 0


@njit
def __psi_function(x: float, c1: float = 1.2, c2: float = 3.5, c3 : float = 8) -> float:
    abs_x = abs(x)
    if abs_x < c1:
        return x
    elif c1 <= abs_x < c2:
        return np.sign(x) * c1
    elif c2 <= abs_x < c3:
        return np.sign(x) * c1 * (c3 - abs_x) / (c3 - c2)
    else:
        return 0


@njit
def __mu_estimate(uwn: NDArray[np.float64], _concll: float):
    m = np.median(uwn)
    sigma = __mad(uwn)
    a = _concll * 2
    if sigma < 1e-10:
        a = 0
    while abs(a) > _concll:
        new_uwn = (uwn - m) / sigma
        upp = 0
        dawn = 0
        for u in new_uwn:
            upp += __psi_function(u)
            dawn += __delta_psi_function(u)
        if dawn > 1E-10:
            a = sigma * upp / dawn
        else:
            a = 0
        m += a
    return m


@njit
def mu_estimate_smooth(sm: NDArray[np.float64], size_win: int, _concll: float = 1e-7) -> NDArray[np.float64]:
    md2 = int((size_win - 1) / 2)
    um = np.zeros_like(sm)
    for i in range(md2, len(sm) - md2):
        fant = sm[i - md2: i + md2 + 1]
        um[i] = __mu_estimate(fant, _concll)
    for i in range(md2):
        um[i] = sm[i]
    for i in range(len(sm) - md2, len(sm)):
        um[i] = sm[i]
    return um


@njit
def mu_estimate_smooth_cutted(sm: NDArray[np.float64], size_win: int, _concll: float = 1e-7) -> NDArray[np.float64]:
    md2 = int((size_win - 1) / 2)
    valid_len = len(sm) - md2 * 2
    um = np.zeros(valid_len)
    for i in range(md2, len(sm) - md2):
        fant = sm[i - md2: i + md2 + 1]
        um[i - md2] = __mu_estimate(fant, _concll)
    return um
