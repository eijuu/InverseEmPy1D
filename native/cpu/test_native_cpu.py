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


"""Integration checks on temporary copies of the public examples."""
from copy import deepcopy
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from scipy.optimize import minimize

from src.calculations import native_cpu
from src.calculations.calculation_job import run_calculation_job
from src.calculations.inversion import inverse_problem_for_one_point
from src.models import SurveyData


ROOT = Path(__file__).resolve().parents[2]
ENV = 'INVERSEEMPY1D_BACKEND'


def example(suffix=''):
    survey = SurveyData()
    path = ROOT/'example'/('synthetic_2profiles'+suffix+'.emp')
    with TemporaryDirectory() as tmp:
        survey.load_data(shutil.copy(path, tmp))
    if not survey.points:
        raise ValueError(f'No soundings in {path}')
    p = survey.points[0]
    p.hankel_func_arg, p.fourier_func_arg = (ROOT/'src/filters').read_text().splitlines()
    p.inverse_method, p.max_iterations = 'L-BFGS-B', 3
    return p


def relative(a, b):
    return np.linalg.norm(a-b)/max(np.linalg.norm(b), 1e-30)


class NativeCpuTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {ENV: 'empymod'})
        env.start()
        self.addCleanup(env.stop)

    def test_legacy_needs_no_dll(self):
        del os.environ[ENV]
        p = example()
        with patch.object(native_cpu, 'library', side_effect=AssertionError):
            p.direct_problem_calculate()
            self.assertTrue(np.isfinite(p.theory_curve).all())
            inverse_problem_for_one_point(p)
            self.assertTrue(np.isfinite(p.error_value))

    def test_receiver_area_preserves_empymod_polarity(self):
        p = example()
        p.loop_area = 127.5
        response = np.linspace(-1., 1., len(p.times))
        with patch('empymod.model.bipole', return_value=response.copy()):
            p.direct_problem_calculate()
        np.testing.assert_array_equal(p.theory_curve, response * p.loop_area)

    def test_single_delay(self):
        p = example()
        p.times = p.times[:1]
        p.direct_problem_calculate()
        reference = p.theory_curve
        self.assertEqual(reference.shape, (1,))
        p.backend = 'native'
        p.direct_problem_calculate()
        np.testing.assert_allclose(p.theory_curve, reference, rtol=1e-9)

    def test_examples(self):
        for suffix in ('', '_noise_5', '_noise_5_vci', '_vci'):
            with self.subTest(suffix=suffix):
                p = example(suffix)
                x = p.get_param_models().astype(float)
                n = len(p.get_param_rho())
                p.direct_problem_wrapper(x)
                a, jac = native_cpu.field(p, x[:n], x[n:].cumsum(), np.arange(len(x)))
                self.assertEqual(jac.shape, (len(p.times), 2*n-1))
                self.assertLess(relative(a, p.theory_curve), 1e-9)
                # Independent check of every column, including thickness in metres.
                step = np.r_[np.full(n, 1e-5), x[n:]*1e-5]
                def field(m):
                    p.direct_problem_wrapper(m)
                    return p.theory_curve.copy()
                fd = np.stack([(field(x+d)-field(x-d))/(2*h)
                               for d, h in zip(np.diag(step), step)], axis=1)
                np.testing.assert_allclose(jac, fd, rtol=2e-5, atol=1e-8*np.max(abs(fd)))

                # Move away from a near-zero norm for stable gradient checks.
                h_fixed = tuple(p.get_param_thickness()) if p.vci else None
                y = x[:n].copy() if p.vci else x.copy()
                y[:n] += np.linspace(.12, .06, n)
                value, g = native_cpu.objective(p, y, h_fixed)
                def legacy(v):
                    if p.vci:
                        return p.minimize_function_vci(v, h_fixed)
                    return p.minimize_function(v)
                self.assertAlmostEqual(value, legacy(y), places=10)
                fd = np.array([(legacy(y+d)-legacy(y-d))/2e-5 for d in np.eye(len(y))*1e-5])
                self.assertLess(relative(g, fd), 1e-5)

    def test_window_sign_and_special_cases(self):
        p = example()
        p.begin_time, p.end_time = 1, len(p.times)-2
        p.observed_curve[2:4] = [0., -abs(p.observed_curve[3])]
        x = p.get_param_models().astype(float)
        x[0] += .12
        for flag in (False, True):
            p.ignore_negative_value = flag
            value, g = native_cpu.objective(p, x)
            self.assertAlmostEqual(value, p.minimize_function(x), places=9)
            direction = np.linspace(.1, .7, len(x))
            fd = (p.minimize_function(x+direction*1e-5) -
                  p.minimize_function(x-direction*1e-5))/2e-5
            np.testing.assert_allclose(g @ direction, fd, rtol=2e-5, atol=1e-7)
        p.observed_curve[:] = 0.
        value, g = native_cpu.objective(p, x)
        self.assertEqual(value, 999.)
        np.testing.assert_array_equal(g, 0.)
        p.point_b_rel.z = 1.
        with self.assertRaises(ValueError):
            native_cpu.objective(p, x)

    def test_weighted_objective_and_gradient(self):
        for suffix in ('_noise_5', '_noise_5_vci'):
            with self.subTest(suffix=suffix):
                p = example(suffix)
                p.backend = 'native'
                p.begin_time, p.end_time = 1, len(p.times) - 2
                p.weights = np.linspace(.25, 3., len(p.times))
                p.weights[2] = 0.
                p.observed_curve[3] = 0.
                if p.vci:
                    h = tuple(p.get_param_thickness())
                    x = p.get_param_rho().astype(float)
                    def loss(v):
                        return p.minimize_function_vci(v, h)
                else:
                    h = None
                    x = p.get_param_models().astype(float)
                    loss = p.minimize_function
                direction = np.linspace(.1, .7, len(x))
                x += .1 * direction
                value, gradient = native_cpu.objective(p, x, h)
                self.assertAlmostEqual(value, loss(x), places=10)
                fd = (loss(x + 1e-5 * direction) - loss(x - 1e-5 * direction)) / 2e-5
                np.testing.assert_allclose(gradient @ direction, fd, rtol=2e-5, atol=1e-8)

    def test_log_thickness_derivatives(self):
        p = example('_noise_5')
        n = len(p.get_param_rho())
        h = p.get_param_thickness().astype(float)
        x = np.r_[p.get_param_rho(), np.log(h)]
        x[:n] += .12
        field, jac = native_cpu.field(p, x[:n], h.cumsum(), range(len(x)), log_thickness=True)
        value, gradient = native_cpu.objective(p, x, log_thickness=True)

        def empymod(v):
            loss = p.minimize_function(np.r_[v[:n], np.exp(v[n:])])
            return p.theory_curve.copy(), loss

        reference, loss = empymod(x)
        self.assertLess(relative(field, reference), 1e-9)
        self.assertAlmostEqual(value, loss, places=10)
        for i, step in enumerate(np.eye(len(x)) * 1e-5):
            plus, f_plus = empymod(x + step)
            minus, f_minus = empymod(x - step)
            self.assertLess(relative(jac[:, i], (plus - minus) / 2e-5), 2e-5)
            np.testing.assert_allclose(gradient[i], (f_plus - f_minus) / 2e-5, rtol=2e-5, atol=1e-8)

    def test_optimizer_logs_only_thickness_and_reports_metres(self):
        for backend in ('empymod', 'native'):
            with self.subTest(backend=backend):
                p = example('_noise_5')
                p.backend = backend
                n = len(p.get_param_rho())
                x = p.get_param_models().astype(float)
                bounds = np.array(p.get_param_borders(), dtype=float)
                previews = []
                with patch('src.calculations.inversion.minimize', wraps=minimize) as solver:
                    inverse_problem_for_one_point(p, callback=previews.append)
                start = solver.call_args.args[1]
                limits = np.asarray(solver.call_args.kwargs['bounds'])
                np.testing.assert_array_equal(start[:n], x[:n])
                np.testing.assert_allclose(start[n:], np.log(x[n:]), rtol=1e-14)
                np.testing.assert_array_equal(limits[:n], bounds[:n])
                np.testing.assert_allclose(limits[n:], np.log(bounds[n:]), rtol=1e-14)
                np.testing.assert_array_equal(p.get_param_borders(), bounds)
                self.assertTrue(previews)
                for params in previews:
                    self.assertTrue(np.all(params[n:] >= bounds[n:, 0] - 1e-10))
                    self.assertTrue(np.all(params[n:] <= bounds[n:, 1] + 1e-10))
                np.testing.assert_allclose(p.get_param_models(), previews[-1])

    def test_invalid_log_thickness(self):
        p = example('_noise_5')
        for name, value in (('thickness_value', 0.), ('thickness_value_min', -1.),
                            ('thickness_value_max', np.inf)):
            with self.subTest(name=name):
                q = deepcopy(p)
                getattr(q.model_environment, name)[0] = value
                with self.assertRaisesRegex(ValueError, 'layer 1'):
                    inverse_problem_for_one_point(q)

    def test_waveform_geometry_and_widths(self):
        lib, width = native_cpu.library()
        p = example()
        p.src_pts = 1
        p.turn_off = .21
        p.loop_area = 127.5
        p.loop_height = 0.
        p.point_a_rel.z = p.point_b_rel.z = -1.5
        p.coordinate_rel.y *= -1
        p.hankel_func_arg = 'key_101_2009'
        p.fourier_func_arg = 'key_201_2012'
        x = p.get_param_models().astype(float)
        n = len(p.get_param_rho())
        depths = x[n:].cumsum()
        indices = [0, n-1, len(x)-1]
        p.direct_problem_wrapper(x)
        full, jac = native_cpu.field(p, x[:n], depths, range(len(x)))
        self.assertLess(relative(full, p.theory_curve), 1e-9)
        for lanes in (1, 4, 8):
            with self.subTest(lanes=lanes), patch.object(native_cpu, 'library', return_value=(lib, lanes)):
                if lanes > width:
                    with self.assertRaises(RuntimeError):
                        native_cpu.field(p, x[:n], depths)
                    continue
                field, subset = native_cpu.field(p, x[:n], depths, indices)
                self.assertLess(relative(field, full), 1e-9)
                self.assertLess(relative(subset, jac[:, indices]), 1e-9)

    def test_vci_empty_window_and_exact_fit(self):
        p = example('_vci')
        x = p.get_param_rho().astype(float)
        fixed = tuple(p.get_param_thickness())
        p.observed_curve[:] = 0.
        value, grad = native_cpu.objective(p, x, fixed)
        exact = p.theory_curve.copy()
        self.assertAlmostEqual(value, p.minimize_function_vci(x, fixed), places=11)
        diff = p.alpha_coefficient_tikhonov * np.diff(x)
        np.testing.assert_allclose(grad, (np.r_[0., diff] - np.r_[diff, 0.]) / value)
        p.observed_curve = exact
        p.alpha_coefficient_tikhonov = 0.
        value, grad = native_cpu.objective(p, x, fixed)
        self.assertEqual(value, 0.)
        np.testing.assert_array_equal(grad, 0.)

    def test_homogeneous_half_space(self):
        p = example()
        p.src_pts = 3
        x = np.log([100.])
        p.direct_problem_wrapper(x)
        half_space, single = native_cpu.field(p, x, [], [0])
        self.assertLess(relative(half_space, p.theory_curve), 1e-9)
        model = np.repeat(x, 3)
        field, jac = native_cpu.field(p, model, [25., 70.], range(5))
        self.assertLess(relative(field, half_space), 1e-10)
        self.assertLess(relative(jac[:, :3].sum(axis=1), single[:, 0]), 1e-9)
        np.testing.assert_array_equal(jac[:, 3:], 0.)
        for indices in ([1, 1], [3, 0], [-1], [5]):
            with self.assertRaises(ValueError):
                native_cpu.field(p, model, [25., 70.], indices)
        with self.assertRaises(ValueError):
            native_cpu.field(p, model, [25., 25.])

    def test_methods(self):
        os.environ[ENV] = 'native'
        for method in ('L-BFGS-B', 'TNC', 'SLSQP', 'Powell', 'Nelder-Mead'):
            with self.subTest(method=method):
                p = example('_noise_5')
                p.inverse_method = method
                with patch.object(native_cpu, 'objective', wraps=native_cpu.objective) as fun:
                    inverse_problem_for_one_point(p)
                    self.assertEqual(fun.called, method in ('L-BFGS-B', 'TNC', 'SLSQP'))
                self.assertTrue(np.isfinite(p.error_value))

    def test_robust_numerical_gradients(self):
        for suffix in ('_noise_5', '_noise_5_vci'):
            for backend, method in (('native', 'L-BFGS-B'), ('native', 'TNC'),
                                    ('native', 'SLSQP'), ('empymod', 'TNC')):
                with self.subTest(suffix=suffix, backend=backend, method=method):
                    p = example(suffix)
                    p.backend, p.inverse_method = backend, method
                    p.use_robust, p.src_pts = True, 1
                    h = p.get_param_thickness().copy()
                    with patch.object(native_cpu, 'objective', side_effect=AssertionError):
                        inverse_problem_for_one_point(p)
                    self.assertTrue(np.isfinite(p.error_value))
                    if p.vci:
                        np.testing.assert_array_equal(p.get_param_thickness(), h)

    def test_spawn(self):
        for interactive in (False, True):
            p = example('_noise_5_vci')
            p.backend = 'native'  # The worker must use the point, even when ENV says empymod.
            h = p.get_param_thickness().copy()
            points = [p]
            if not interactive:
                q = deepcopy(p)
                q.pk += 1
                points.append(q)
            results, previews = [], []
            run_calculation_job(points, 'inverse', interactive=interactive, max_processes=2,
                                is_cancelled=lambda: False, on_result=results.append,
                                on_iteration=previews.append, on_processes_started=lambda _: None)
            self.assertEqual(len(results), len(points))
            expected = inverse_problem_for_one_point(deepcopy(p))
            np.testing.assert_allclose(results[0].params, expected.get_param_models(), atol=1e-12, rtol=1e-12)
            if interactive:
                self.assertTrue(previews)
            for item in results + previews:
                self.assertEqual(item.theory_curve.shape, p.times.shape)
                np.testing.assert_array_equal(item.params[-len(h):], h)
                self.assertTrue(np.isfinite(item.error_value))
