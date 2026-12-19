"""Verify DAYSIM produces bit-identical output when Monte Carlo parameters are disabled.

Setting ``rad-ab=0``, ``rad-dj=0``, and ``rad-sj=0`` removes every random draw in DAYSIM
(see #4080 and #4088). This test runs a minimal 1-building scene twice and checks exact
bit-for-bit equality without changing the default physics parameters used by integration tests.
"""

import os
import shutil
import tempfile

import numpy as np

from cea.resources.radiation.daysim import check_daysim_bin_directory
from cea.resources.radiation.radiance import CEADaySim
from cea.tests.paths import REPO_ROOT

WEATHER_EPW = REPO_ROOT / "cea" / "databases" / "weather" / "Zug-inducity_1990_2010_TMY.epw"

RAD_MATERIAL = """void plastic reflectance0.2
0
0
5 0.2 0.2 0.2 0 0
"""

RAD_GEOMETRY = """reflectance0.2 polygon ground
0
0
12
-20 -20 0
20 -20 0
20 20 0
-20 20 0
reflectance0.2 polygon roof
0
0
12
0 0 6
10 0 6
10 10 6
0 10 6
reflectance0.2 polygon wall_south
0
0
12
0 0 0
10 0 0
10 0 6
0 0 6
reflectance0.2 polygon wall_north
0
0
12
10 10 0
0 10 0
0 10 6
10 10 6
reflectance0.2 polygon wall_west
0
0
12
0 10 0
0 0 0
0 0 6
0 10 6
reflectance0.2 polygon wall_east
0
0
12
10 0 0
10 10 0
10 10 6
10 0 6
"""

SENSOR_POSITIONS = [
    (5.0, 5.0, 6.05),   # roof center
    (5.0, -0.05, 3.0),  # south wall center
]
SENSOR_NORMALS = [
    (0.0, 0.0, 1.0),
    (0.0, -1.0, 0.0),
]


def _run_deterministic_daysim(daysim_bin_dir: str) -> np.ndarray:
    # Keep paths short so DAYSIM's epw2wea C binary does not trap before PR #4171 merges.
    with tempfile.TemporaryDirectory(prefix="cea_det_") as tmpdir:
        short_epw = os.path.join(tmpdir, "w.epw")
        shutil.copy2(WEATHER_EPW, short_epw)

        cea_daysim = CEADaySim(tmpdir, daysim_bin_dir)
        with open(cea_daysim.rad_material_path, "w", newline="\n") as f:
            f.write(RAD_MATERIAL)
        with open(cea_daysim.rad_geometry_path, "w", newline="\n") as f:
            f.write(RAD_GEOMETRY)

        cea_daysim.execute_epw2wea(short_epw)
        cea_daysim.execute_radfiles2daysim()

        project = cea_daysim.initialize_daysim_project("det")
        project.create_sensor_input_file(SENSOR_POSITIONS, SENSOR_NORMALS)
        project.write_radiance_parameters(
            rad_ab=0,
            rad_ad=512,
            rad_as=32,
            rad_ar=20,
            rad_aa=0.25,
            rad_lr=8,
            rad_st=0.5,
            rad_sj=0.0,
            rad_lw=0.05,
            rad_dj=0.0,
            rad_ds=0.5,
            rad_dr=0,
            rad_dp=32,
        )
        project.execute_gen_dc()
        project.execute_ds_illum()
        return project.eval_ill()


def test_daysim_is_bit_identical_with_zero_monte_carlo_params():
    daysim_bin_dir = check_daysim_bin_directory()

    first = _run_deterministic_daysim(daysim_bin_dir)
    second = _run_deterministic_daysim(daysim_bin_dir)

    assert first.shape == (len(SENSOR_POSITIONS), 8760)
    assert first.sum() > 0
    assert np.array_equal(first, second)
