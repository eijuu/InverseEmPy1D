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
from scipy.optimize import minimize

from ..models import PointSounding
from .dlf_cache import cached_dlf_points


def _solve_point(point: PointSounding, callback=None):
    method = point.inverse_method
    options = {'maxiter': point.max_iterations, 'disp': False}
    if method == 'Nelder-Mead':
        options['adaptive'] = True
    else:
        options['ftol'] = 1e-7
    if method in ('L-BFGS-B', 'TNC', 'SLSQP'):
        options['eps'] = 1e-6
    if method in ('L-BFGS-B', 'TNC'):
        options['gtol'] = 1e-6

    if point.vci:
        thickness = tuple(point.get_param_thickness())
        result = minimize(
            point.minimize_function_vci, point.get_param_rho(), args=(thickness,),
            method=method, bounds=point.get_param_borders_rho(), callback=callback, options=options,
        )
        point.set_model_value(np.r_[result.x, thickness])
    else:
        result = minimize(
            point.minimize_function, point.get_param_models(),
            method=method, bounds=point.get_param_borders(), callback=callback, options=options,
        )
        point.set_model_value(result.x)

    point.direct_problem_calculate()
    return point


def inverse_problem_for_one_point(point, callback=None):
    with cached_dlf_points():
        result = _solve_point(point, callback=callback)
    result.error_value_calculate()
    return result
