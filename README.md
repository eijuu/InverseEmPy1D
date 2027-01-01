# InverseEmPy1D 1.1.0

1D inverse modeling for semi-airborne UAV-TEM data using empymod and PySide6. Open source under Apache 2.0.

To use the program:
1. Download the project archive (*.zip)
2. Make sure you're using Python 3.14.4 (working with other versions is not guaranteed).
3. Create a virtual environment
4. Activate that virtual environment
5. From the project root, install the project and its dependencies with `python -m pip install -e .`.
6. Launch the application with `python -m src.main` or `python src/main.py`.

Left-click **Direct** or **Inverse** to calculate the selected rows of the current profile.
For a single selected picket, **Inverse** previews each iteration. Right-click either
button to select whole profiles. Click **Stop** to cancel and keep completed results
in memory. A successful multi-picket inversion automatically saves the open EMP file.

**Pseudo-section** plots Emf/I (mV/A) against distance along the selected profile (m).
Each delay has one color, with solid lines for observations and dashed lines for theory.
Right-click **Times, ms** to check all, none, or every Nth time. Selections persist
across profiles until you open another project. **Log Y** shows absolute amplitudes.
Turn it off to see signed amplitudes on a symmetric logarithmic scale.

## Calculation mode

Choose **Options → Calculation mode**. The setting is saved per user and applies
to the open survey and future projects. The status bar shows the active mode.

- **CPU Empymod** is the default. It runs with the Python dependencies alone.
- **CPU Native** uses the optional C++17 solver. It automatically selects Scalar,
  AVX2 or AVX-512 and calculates analytical derivatives for L-BFGS-B, TNC and
  SLSQP, including VCI. Robust inversion keeps numerical differentiation.
  Powell and Nelder-Mead use only the forward response.

Ordinary inversion optimizes both resistivity and layer thickness in natural
logarithms. Enter thicknesses and their bounds in metres, with positive
values for every finite layer. The interface, iteration previews and EMP files
keep these values in metres. VCI holds the thicknesses fixed.

Both CPU modes use the per-delay weights from the EMP file (`w_du.*`).
The data term is `sqrt(mean(weight * r²))`, where `r = (observed - theory) / observed`.
Weights must be finite and nonnegative. Missing weights default to one.
A zero weight removes that term from the sum but keeps the delay in the count.
Robust inversion smooths signed residuals in five-point Hampel windows before
squaring. Each estimate uses the centre delay's weight, including when a
neighbour has zero weight. With fewer than five valid delays, smoothing is skipped.

Use **Options → Max processes** to set how many pickets **Direct** and **Inverse**
can calculate in parallel. Both CPU modes and automatic `src_pts` fitting share
this limit, which is saved for future sessions. The default is the number of
logical CPUs, up to 30. You can choose any value from 1 to the number of logical
CPUs. A single picket always uses one worker. The status bar shows the actual
worker count during direct and inverse calculations.

Both modes use the selected filters, the same time window, waveform and
residual definition. Version 1.1.0 applies the filters shown in the GUI as
soon as an EMP file opens. Earlier versions could use different defaults until
you selected filters again. The EMP format is unchanged.

Both modes now compute `loop_area × dB/dt` with empymod's sign convention.
This reverses the sign of earlier predictions. Loading an EMP file preserves
the recorded observations. Check their polarity before inversion.

The synthetic projects in `example/` use the previous polarity. To invert
these examples, negate the `1_du.*` columns once in a copy of each project
and leave **Ignore Neg Value** off so the negative observations are included.

See [Windows and Linux build instructions](native/cpu/README.md) and
[accuracy and performance measurements](native/cpu/BENCHMARKS.md).

