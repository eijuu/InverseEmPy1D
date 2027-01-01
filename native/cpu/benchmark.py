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


"""Compare the two CPU solvers on temporary copies of every example survey."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
for variable in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS',
                 'VECLIB_MAXIMUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ[variable] = '1'

import numpy as np

from src.calculations import native_cpu
from src.calculations.calculation_job import run_calculation_job
from src.calculations.inversion import inverse_problem_for_one_point
from src.models import SurveyData


def relative(a, b):
    return float(np.linalg.norm(a - b) / max(np.linalg.norm(b), 1e-30))


def derivatives(p):
    p.backend = 'empymod'
    x = p.get_param_models().astype(float)
    n = len(p.get_param_rho())
    _, jac = native_cpu.field(p, x[:n], x[n:].cumsum(), np.arange(len(x)), log_thickness=True)
    x[n:] = np.log(x[n:])

    def in_metres(model):
        return np.r_[model[:n], np.exp(model[n:])]

    def field(model):
        p.direct_problem_wrapper(in_metres(model))
        return p.theory_curve.copy()

    fd = np.stack([(field(x + d) - field(x - d)) / 2e-5 for d in np.eye(len(x)) * 1e-5], axis=1)
    np.testing.assert_allclose(jac, fd, rtol=2e-5, atol=1e-8 * np.max(abs(fd)))
    # Avoid taking finite differences of the norm at a near-perfect fit.
    y = x[:n].copy() if p.vci else x.copy()
    y[:n] += np.linspace(.12, .06, n)
    fixed = tuple(p.get_param_thickness()) if p.vci else None
    value, grad = native_cpu.objective(p, y, fixed, log_thickness=not p.vci)

    def loss(model):
        return p.minimize_function_vci(model, fixed) if p.vci else p.minimize_function(in_metres(model))

    np.testing.assert_allclose(value, loss(y), atol=1e-12)
    diff = np.array([(loss(y + d) - loss(y - d)) / 2e-5 for d in np.eye(len(y)) * 1e-5])
    return dict(jacobian=relative(jac, fd), gradient=relative(grad, diff),
                columns=[relative(a, b) for a, b in zip(jac.T, fd.T)])


def single(point, backend):
    p = deepcopy(point)
    p.backend = backend
    p.direct_problem_calculate()  # Warm up imports, JIT and geometry.
    direct, inverse = [], []
    for _ in range(11):
        start = perf_counter()
        p.direct_problem_calculate()
        direct.append(perf_counter() - start)
    for _ in range(3):
        q = deepcopy(p)
        start = perf_counter()
        inverse_problem_for_one_point(q)
        inverse.append(perf_counter() - start)
    return dict(direct_s=median(direct), inverse_s=median(inverse), rms=float(q.error_value),
                rho=np.exp(q.get_param_rho()).tolist(), h=q.get_param_thickness().tolist())


def batch(points, backend, workers):
    for p in points:
        p.backend = backend
    received = {}
    start = perf_counter()
    run_calculation_job(points, 'inverse', interactive=False, max_processes=workers,
                        is_cancelled=lambda: False, on_processes_started=lambda _: None,
                        on_result=lambda item: received.update({item.key: item}),
                        on_iteration=lambda _: None)
    elapsed = perf_counter() - start
    if len(received) != len(points):
        raise RuntimeError('Missing batch results')
    print(backend, 'batch', elapsed, flush=True)
    return elapsed, [received[p.pr, p.pk] for p in points]


def compare_batches(points, workers):
    t1, ref = batch(points, 'empymod', workers)
    t2, test = batch(points, 'native', workers)
    differences = []
    for p, a, b in zip(points, ref, test):
        n = len(p.get_param_rho())
        if p.vci:
            for result in (a, b):
                np.testing.assert_array_equal(result.params[n:], p.get_param_thickness())
        differences.append([
            abs(a.error_value - b.error_value),
            np.max(abs(np.expm1(b.params[:n] - a.params[:n]))),
            np.max(abs(b.params[n:] - a.params[n:]), initial=0.),
        ])
    if not np.isfinite(differences).all():
        raise ValueError('Non-finite batch result')
    return dict(empymod_s=t1, native_s=t2, speedup=t1 / t2,
                mean_rms=[float(np.mean([r.error_value for r in results])) for results in (ref, test)],
                median=np.median(differences, axis=0).tolist(), maximum=np.max(differences, axis=0).tolist(),
                worst_keys=[ref[i].key for i in np.argmax(differences, axis=0)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--iterations', type=int, default=30)
    parser.add_argument('--skip-batch', action='store_true')
    args = parser.parse_args()
    filters = (ROOT / 'src/filters').read_text(encoding='utf-8').splitlines()
    output = ROOT / 'build' / 'benchmarks'
    output.mkdir(parents=True, exist_ok=True)
    for path in sorted((ROOT / 'example').glob('*.emp')):
        print(path.name, flush=True)
        survey = SurveyData()
        with TemporaryDirectory() as tmp:
            survey.load_data(shutil.copy(path, tmp))
        points = survey.points
        errors = []
        for p in points:
            p.hankel_func_arg, p.fourier_func_arg = filters
            p.inverse_method, p.max_iterations = 'L-BFGS-B', args.iterations
            p.backend = 'empymod'
            p.direct_problem_calculate()
            ref = p.theory_curve
            p.backend = 'native'
            p.direct_problem_calculate()
            errors.append(relative(p.theory_curve, ref))
        if not np.isfinite(errors).all() or max(errors) > 1e-9:
            raise ValueError(f'Field mismatch: {max(errors)}')
        report = dict(count=len(points), filters=filters, lanes=native_cpu.library()[1],
                      iterations=args.iterations, workers=args.workers, field_max=max(errors),
                      **derivatives(points[0]))
        for backend in ('empymod', 'native'):
            report[backend] = single(points[0], backend)
        print(report, flush=True)
        if not args.skip_batch:
            report['batch'] = compare_batches(points, args.workers)
            print(report['batch'], flush=True)
        filename = path.stem + ('-single' if args.skip_batch else '') + '.json'
        (output / filename).write_text(json.dumps(report, indent=2, allow_nan=False), encoding='utf-8')


if __name__ == '__main__':
    main()
