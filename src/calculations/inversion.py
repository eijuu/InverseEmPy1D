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


def _log_parameters(point: PointSounding):
    """Convert the model and its bounds from [ln(rho), h in m] to [ln(rho), ln(h)]."""
    n = len(point.get_param_rho())
    x = point.get_param_models().astype(np.float64, copy=False)
    bounds = np.asarray(point.get_param_borders(), dtype=np.float64)
    for layer, (h, (lo, hi)) in enumerate(zip(x[n:], bounds[n:], strict=True), start=1):
        if not (np.isfinite([h, lo, hi]).all() and h > 0 and 0 < lo <= hi):
            raise ValueError(
                f'Profile {point.pr}, picket {point.pk}, layer {layer}. '
                'Expected finite thicknesses with h > 0 and 0 < h_min <= h_max in metres.'
            )
    x[n:] = np.log(x[n:])
    bounds[n:] = np.log(bounds[n:])
    return x, bounds


def _model_in_metres(x):
    """Decode an ordinary inversion iterate without modifying SciPy's vector."""
    n = len(x) // 2 + 1
    model = np.array(x, dtype=np.float64, copy=True)
    model[n:] = np.exp(model[n:])
    return model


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
    on_iteration = callback
    if point.vci:
        thickness = tuple(point.get_param_thickness())
        args = (thickness,)
        fun = point.minimize_function_vci
        x0 = point.get_param_rho()
        bounds = point.get_param_borders_rho()
    else:
        args = ()
        x0, bounds = _log_parameters(point)

        def fun(x):
            return point.minimize_function(_model_in_metres(x))

        if callback is not None:
            def on_iteration(x):
                return callback(_model_in_metres(x))

    if analytical:
        fun = partial(native_cpu.objective, point, log_thickness=not point.vci)
    if analytical or method == 'TNC':
        # TNC requires a double buffer even for numerical gradients of EMP models.
        x0 = x0.astype(np.float64, copy=False)

    result = minimize(fun, x0, args=args, jac=analytical, method=method,
                      bounds=bounds, callback=on_iteration, options=options)
    model = np.r_[result.x, thickness] if point.vci else _model_in_metres(result.x)
    point.set_model_value(model)
    point.direct_problem_calculate()
    return point


def inverse_problem_for_one_point(point, callback=None):
    with nullcontext() if native_cpu.enabled(point) else cached_dlf_points():
        result = _solve_point(point, callback=callback)
    result.error_value_calculate()
    return result
