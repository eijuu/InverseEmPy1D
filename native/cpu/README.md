# CPU Native

Run the commands below from the repository root. CPU Empymod works without
a compiler or a shared library. CPU Native needs the same Python packages plus
a local C++17 build. All solver and build sources are here under Apache 2.0.
No GPU, vendor SDK or external solver is required.

## Windows x64

Use Python 3.14.4 and PowerShell. If the project environment already exists,
reuse it and skip its creation. Close running instances before rebuilding the DLL.

```powershell
py -3.14 -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -e .
& $py -m pip install --target build/tools ziglang==0.14.1
& $py native/cpu/build.py --zig build/tools/ziglang/zig.exe
& $py -c "from src.calculations.native_cpu import library; print(library()[1])"
& $py -m src.main
```

The output is `lib/empymod_cpu.dll`. You can also pass the path to a separate
Zig 0.14.1 installation. Zig is only needed at build time. The SIMD sources use
Clang/GCC vector extensions. The build script does not invoke MSVC.

## Linux

Install a C++17 toolchain with development headers, for example
`build-essential` on Debian or Ubuntu. Use Python 3.14.4 with venv support.

```sh
python3.14 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
CXX=g++ python native/cpu/build.py
python -c "from src.calculations.native_cpu import library; print(library()[1])"
python -m src.main
```

The output is `lib/libempymod_cpu.so`. Use `CXX=clang++` for Clang.
On x86-64 use a recent GCC or Clang with support for AVX-512 intrinsics
and `__builtin_convertvector`. Other architectures build the scalar kernel.
An alternative with a pinned compiler is

```sh
python -m pip install --target build/tools ziglang==0.14.1
python native/cpu/build.py --zig build/tools/ziglang/zig
```

## Selecting and checking a build

- In **Options → Calculation mode**, choose **CPU Native**. A missing or
  incompatible library produces an error. Choose **CPU Empymod** to continue
  without the library. Qt stores the choice under `calculation/backend` in
  the user's InverseEmPy1D settings, outside the EMP file.
- For scripts, set `point.backend` to `'empymod'` or `'native'`. The optional
  `INVERSEEMPY1D_BACKEND` environment variable sets the initial GUI choice
  and the default for points without an explicit mode. Clear it to start
  with the saved preference again.
- The diagnostic command prints the number of FP64 lanes. A value of 1 means
  Scalar, 4 means AVX2 with FMA, and 8 means AVX-512F. The baseline dispatcher
  checks CPUID and XGETBV before calling vector code. Add `--scalar` to the
  build command to disable both SIMD variants.
- Build products are local to `build/` and `lib/`. The loader resolves the
  library from the source tree, independent of the current directory. Use a
  checkout or unpack the source distribution and install with `pip install -e .`.
  The Python wheel does not bundle platform binaries.

Run the tests and comparison using the Python interpreter in that environment.
The tests use temporary EMP copies and isolated GUI settings.

```sh
python -m unittest discover -s native/cpu -v
python native/cpu/benchmark.py --workers 8
```

The benchmark runs every picket of every example. For a quicker check,
use `--skip-batch`. See [the benchmark report](BENCHMARKS.md) for the protocol.

## Check the Jacobian on fresh models

Run this from the checkout with the project interpreter. It reads no EMP
file. Omit `--seed` for fresh models, or pass the printed integer to replay.

```powershell
.\.venv\Scripts\python.exe -I native/cpu/verify_jacobian.py --cases 30
```

The script draws resistivities, thicknesses, source and receiver geometry,
times and filters. It calls the installed `empymod.model.bipole` directly
for all reference fields before importing the project or loading its library.
For each coordinate of `x = [ln(ρ), ln(h)]` it compares the native column to
a central difference at step 10⁻⁴. The relative Euclidean error must be at
most 2 × 10⁻⁵ **for each column**. In a separate direction v, halving t should
reduce ‖F(x + tv) − F(x) − tJv‖ by about four. The script checks two successive
halvings and exits with an error on failure.

Use `--report audit.json` with a new filename to save the raw values.
For case `c`, check any time index `i` and parameter index `j` by comparing
`c.native_jacobian[i][j]` to `(c.plus[j][i] - c.minus[j][i]) / (2 * step)`.
The report includes the SHA256 of the loaded library. To compare it to a
local rebuild without replacing that library, pass `--output-dir build/rebuilt`
to the build command above and compare the files with `Get-FileHash`.

## Numerical conventions

`forward.cpp` evaluates the isotropic TE reflection recursion from the bottom
up. A reverse pass differentiates the same recursion. `driver.cpp` selects
the kernel. Each worker loads its own library and uses a single calling thread.
The adapter in `src/calculations/native_cpu.py` caches geometry and sampling
grids per process. It passes conductivities in S/m and layer thicknesses in m
to the kernel. A row map selects which columns to compute.

- The source must be horizontal, along +X in local coordinates, at or above
  the surface. The receiver is vertical at a nonnegative height. The air
  resistivity is 2 × 10¹⁴ Ω·m. The last layer is a half-space.
- The field is dB/dt for unit current multiplied by the receiver area.
  The field and all Jacobian columns retain the empymod polarity.
  The trapezoid has a 10 ms plateau and equal ramps. The two bandpass poles
  are at 1 MHz and 300 kHz. Both modes use empymod for the waveform and the
  Fourier transform on all delays. The calculation uses V/A, the plots mV/A.
- `field(point, log_rho, depths, indices)` takes cumulative interface depths.
  It returns the field and a matrix with one row per delay. Request increasing
  zero-based indices into `[ln(ρ), h]`. By default the adapter divides the C++
  derivatives with respect to ln(h) by h to obtain derivatives per metre.
  With `log_thickness=True` it returns the original ln(h) columns.
- Ordinary inversion optimizes `[ln(ρ), ln(h)]` with logarithmic bounds.
  The native objective uses `log_thickness=True` for both its inputs and gradient.
  Depths, iteration previews and saved thicknesses use metres. VCI fixes all
  thicknesses and varies only ln(ρ). Both select the inclusive delay window and drop
  zero observations. The positive-only option also drops negatives.
- For M retained data, r = (F − d)/d and u = ln(ρ), the objective is
  E = √(mean(r²) + α ‖Du‖²), where D takes adjacent differences and α is zero
  outside VCI. Its gradient is (Jᵀ(r/d)/M + α DᵀDu)/E. With no valid data,
  the data term is 999² with zero derivative. At E = 0 the gradient is set
  to zero. Iteration previews and final results report the data RMS alone.
- L-BFGS-B, TNC and SLSQP use this gradient in non-robust Native mode.
  Robust mode retains the Hampel filter and numerical derivatives. Powell
  and Nelder-Mead request only the field. TNC retains SciPy's default
  evaluation budget because it does not accept the GUI's iteration limit.
