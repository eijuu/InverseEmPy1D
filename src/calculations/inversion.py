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


from contextlib import nullcontext
from functools import partial

import numpy as np
from scipy.optimize import minimize

from ..models import PointSounding
from . import native_cpu
from .dlf_cache import cached_dlf_points


def _solve_point(point: PointSounding, callback=None):
    method = point.inverse_method
    # TNC uses a function evaluation budget. Keep its existing SciPy default.
    options = {} if method == 'TNC' else {'maxiter': point.max_iterations}
    if method == 'Nelder-Mead':
        options['adaptive'] = True
    else:
        options['ftol'] = 1e-7
    if method in ('L-BFGS-B', 'TNC'):
        options['gtol'] = 1e-6

    gradient_method = method in ('L-BFGS-B', 'TNC', 'SLSQP')
    analytical = gradient_method and native_cpu.enabled(point) and not point.use_robust
    if gradient_method and not analytical:
        options['eps'] = 1e-6
    if point.vci:
        thickness = tuple(point.get_param_thickness())
        args = (thickness,)
        fun = point.minimize_function_vci
        x0 = point.get_param_rho()
        bounds = point.get_param_borders_rho()
    else:
        args = ()
        fun = point.minimize_function
        x0 = point.get_param_models()
        bounds = point.get_param_borders()
    if analytical:
        fun = partial(native_cpu.objective, point)
    if analytical or method == 'TNC':
        # TNC requires a double buffer even for numerical gradients of EMP models.
        x0 = x0.astype(np.float64, copy=False)

    result = minimize(fun, x0, args=args, jac=analytical, method=method,
                      bounds=bounds, callback=callback, options=options)
    point.set_model_value(np.r_[result.x, thickness] if point.vci else result.x)
    point.direct_problem_calculate()
    return point


def inverse_problem_for_one_point(point, callback=None):
    with nullcontext() if native_cpu.enabled(point) else cached_dlf_points():
        result = _solve_point(point, callback=callback)
    result.error_value_calculate()
    return result
