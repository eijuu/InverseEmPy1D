# InverseEmPy1D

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

