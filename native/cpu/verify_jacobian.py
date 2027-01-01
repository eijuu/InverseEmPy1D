"""Compare Native log-parameter derivatives to new, independent empymod runs.

Run from the checkout with python -I native/cpu/verify_jacobian.py [--seed N].
The first stage uses only NumPy and empymod. No survey or inversion is needed.
"""
import argparse
import hashlib
import json
from pathlib import Path
import secrets
import sys

import empymod
import numpy as np


STEP = 1e-4
FIELD_TOL = 1e-8
COLUMN_TOL = 2e-5
TAYLOR_STEPS = (0.01, 0.005, 0.0025)


def bandpass(_, data):
    f = data['freq'][:, None]
    data['EM'] /= (1 + 1j*f/1e6) * (1 + 1j*f/3e5)


def reference(c, x):
    """Call the installed empymod directly, independently of the project wrapper."""
    n = c['layers']
    ramp = c['turn_off_ms']
    signal = dict(nodes=np.array([-10-ramp, -10., 0., ramp])*1e-3,
                  amplitudes=np.array([0., 1., 1., 0.]), signal=-1)
    response = empymod.model.bipole(
        src=[0., c['length'], 0., 0., 0., 0.],
        rec=[c['rx'], c['ry'], -c['height'], 0., 90.],
        depth=np.r_[0., np.cumsum(np.exp(x[n:]))], res=np.r_[2e14, np.exp(x[:n])],
        freqtime=np.array(c['times']), strength=1, mrec='b', signal=signal,
        srcpts=c['srcpts'], htarg={'dlf': c['hankel'], 'pts_per_dec': 0},
        ftarg={'dlf': c['fourier']}, bandpass={'func': bandpass}, verb=0)
    return c['area'] * np.asarray(response)


def make_case(rng):
    n = int(rng.integers(2, 8))
    length = rng.uniform(350, 1800)
    x = np.r_[rng.uniform(np.log(20), np.log(1500), n),
              rng.uniform(np.log(3), np.log(65), n-1)]
    c = dict(layers=n, length=length, rx=length*rng.uniform(.1, .9),
             ry=float(rng.choice([-1, 1]))*rng.uniform(100, 490),
             height=rng.uniform(5, 80), area=rng.uniform(80, 3200),
             turn_off_ms=rng.uniform(.002, .023), srcpts=int(rng.choice([3, 5, 7])),
             hankel=str(rng.choice(['key_51_2012', 'key_101_2009'])),
             fourier=str(rng.choice(['key_81_2009', 'key_101_2012'])),
             times=np.geomspace(rng.uniform(6e-5, 1.3e-4), rng.uniform(.003, .008), 15).tolist())
    v = rng.normal(size=x.size)
    v /= np.linalg.norm(v)
    steps = STEP * np.eye(x.size)
    return dict(geometry=c, log_model=x.tolist(), direction=v.tolist(),
                field=reference(c, x).tolist(),
                plus=[reference(c, x+d).tolist() for d in steps],
                minus=[reference(c, x-d).tolist() for d in steps],
                shifted=[reference(c, x+t*v).tolist() for t in TAYLOR_STEPS])


def native(c, x):
    from src.calculations import native_cpu
    from src.models import PointSounding

    p = PointSounding()
    p.point_b_rel.x = c['length']
    p.coordinate_rel.x, p.coordinate_rel.y = c['rx'], c['ry']
    p.loop_height, p.loop_area = c['height'], c['area']
    p.turn_off, p.src_pts = c['turn_off_ms'], c['srcpts']
    p.hankel_func_arg, p.fourier_func_arg = c['hankel'], c['fourier']
    p.times = np.array(c['times'])
    n = c['layers']
    return native_cpu.field(p, x[:n], np.cumsum(np.exp(x[n:])), range(x.size),
                            log_thickness=True)


def check(case):
    x = np.array(case['log_model'])
    f, jac = native(case['geometry'], x)
    expected = np.array(case['field'])
    fd = (np.array(case['plus']) - np.array(case['minus'])).T / (2 * STEP)
    if f.shape != expected.shape or jac.shape != fd.shape:
        raise ValueError('Unexpected response or Jacobian shape')
    norm = np.linalg.norm
    with np.errstate(divide='raise', invalid='raise'):
        field_error = norm(f - expected) / norm(expected)
        errors = norm(jac - fd, axis=0) / norm(fd, axis=0)
        jv = jac @ case['direction']
        residuals = [norm(y - expected - t*jv) for y, t in zip(case['shifted'], TAYLOR_STEPS)]
        ratios = np.array(residuals[:-1]) / residuals[1:]
    passed = (field_error <= FIELD_TOL and np.all(errors <= COLUMN_TOL)
              and np.all((ratios > 3.) & (ratios < 5.)))
    case.update(native_field=f.tolist(), native_jacobian=jac.tolist(),
                field_error=float(field_error), column_errors=errors.tolist(),
                taylor_ratios=ratios.tolist(), passed=bool(passed))
    return case['passed']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', type=int, default=secrets.randbits(64))
    parser.add_argument('--cases', type=int, default=10)
    parser.add_argument('--report', type=Path, help='New JSON file for all inputs and raw responses')
    args = parser.parse_args()
    if args.cases < 1 or args.seed < 0:
        parser.error('Expected at least one case and a nonnegative seed')
    print(f'seed={args.seed} cases={args.cases} step={STEP} empymod={empymod.__version__}', flush=True)
    rng = np.random.default_rng(args.seed)
    cases = [make_case(rng) for _ in range(args.cases)]

    # All reference fields are complete before loading any project code or DLL.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from src.calculations import native_cpu
    dll, width = native_cpu.library()
    digest = hashlib.sha256(Path(dll._name).read_bytes()).hexdigest()
    print(f'lanes={width} library SHA256={digest}')
    for i, case in enumerate(cases, 1):
        passed = check(case)
        n = case['geometry']['layers']
        errors = case['column_errors']
        print(f'{i:3} {"PASS" if passed else "FAIL"}  layers={n}  field={case["field_error"]:.2e}'
              f'  max ln(rho)={max(errors[:n]):.2e}  max ln(h)={max(errors[n:]):.2e}'
              f'  Taylor={np.round(case["taylor_ratios"], 3)}')
    if args.report:
        report = dict(seed=args.seed, step=STEP, taylor_steps=TAYLOR_STEPS,
                      empymod=empymod.__version__, library_sha256=digest, cases=cases)
        with args.report.open('x', encoding='utf-8') as fp:
            json.dump(report, fp, allow_nan=False, indent=1)
    errors = [e for c in cases for e in c['column_errors']]
    print(f'Columns={len(errors)}, worst relative error={max(errors):.3e}, limit={COLUMN_TOL:.1e}')
    if not all(c['passed'] for c in cases):
        raise SystemExit('Jacobian verification failed')


if __name__ == '__main__':
    main()
