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


import os
from multiprocessing import TimeoutError, get_context
from traceback import format_exc
from typing import NamedTuple

import numpy as np

from .inversion import inverse_problem_for_one_point


class Result(NamedTuple):
    key: tuple[int, int]
    error_value: float
    theory_curve: np.ndarray
    params: np.ndarray | None


def _result(p, params=None):
    return Result((p.pr, p.pk), float(p.error_value), p.theory_curve.copy(),
                  None if params is None else np.array(params, copy=True))


def _direct(p):
    p.direct_problem_calculate()
    p.error_value_calculate()
    return _result(p)


def _inverse(p):
    p = inverse_problem_for_one_point(p)
    return _result(p, p.get_param_models())


def _interactive(p, send):
    with send:
        try:
            h = p.get_param_thickness().copy()

            def report(xk):
                model = np.r_[xk, h] if p.vci else xk
                p.direct_problem_wrapper(model)
                p.error_value_calculate()
                send.send(('iteration', _result(p, model)))

            p = inverse_problem_for_one_point(p, callback=report)
            send.send(('result', _result(p, p.get_param_models())))
        except Exception:
            send.send(('error', format_exc()))


def run_calculation_job(points, kind, *, interactive, max_processes, is_cancelled,
                        on_result, on_iteration, on_processes_started):
    if not points or is_cancelled():
        return
    solve = {'direct': _direct, 'inverse': _inverse}[kind]
    ctx = get_context('spawn')
    if interactive:
        if kind != 'inverse' or len(points) != 1:
            raise ValueError('Interactive mode requires one inverse picket')
        return _run_interactive(ctx, points[0], is_cancelled, on_result, on_iteration, on_processes_started)

    count = max(1, min(os.cpu_count() or 1, len(points), max_processes))
    with ctx.Pool(processes=count) as pool:
        on_processes_started(count)
        results = pool.imap_unordered(solve, points, chunksize=1)
        while not is_cancelled():
            try:
                item = results.next(timeout=0.1)
            except TimeoutError:
                continue
            except StopIteration:
                return
            if not is_cancelled():
                on_result(item)


def _run_interactive(ctx, point, is_cancelled, on_result, on_iteration, on_processes_started):
    receive, send = ctx.Pipe(duplex=False)
    with receive, send:
        process = ctx.Process(target=_interactive, args=(point, send))
        process.start()
        done = False
        try:
            send.close()
            on_processes_started(1)
            while not is_cancelled():
                if not receive.poll(0.1):
                    continue
                try:
                    event, data = receive.recv()
                except EOFError as exc:
                    raise RuntimeError('Worker exited without a result') from exc
                if is_cancelled():
                    return
                if event == 'iteration':
                    on_iteration(data)
                elif event == 'result':
                    done = True
                    on_result(data)
                    return
                else:
                    raise RuntimeError(data)
        finally:
            if not done and process.is_alive():
                process.terminate()
            process.join()
            process.close()
