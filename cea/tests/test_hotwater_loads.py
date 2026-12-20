import glob
import math
import unittest

import numpy as np

from cea.constants import HOURS_IN_YEAR, SECONDS_IN_YEAR
from cea.demand.hotwater_loads import calc_water_temperature
from cea.utilities.epwreader import epw_reader


class TestCalcWaterTemperature(unittest.TestCase):
    def test_damping_factor_uses_seconds_in_year(self):
        hours = np.arange(HOURS_IN_YEAR)
        amplitude = 10.0
        mean_temp = 12.0
        t_amb = mean_temp + amplitude * np.cos(2 * np.pi * hours / HOURS_IN_YEAR)

        t_ground = calc_water_temperature(t_amb, depth_m=1.0)
        measured_damping = (t_ground.max() - t_ground.min()) / (2.0 * amplitude)

        # Soil defaults used inside calc_water_temperature: cp=2000, rho=1600, k=1.6
        expected_e = math.sqrt((math.pi * 2000 * 1600) / (SECONDS_IN_YEAR * 1.6))
        expected_damping = math.exp(-expected_e)

        self.assertAlmostEqual(measured_damping, expected_damping, places=3)

    def test_phase_and_hemisphere_correctness(self):
        hours = np.arange(HOURS_IN_YEAR)
        omega = 2.0 * math.pi / HOURS_IN_YEAR
        expected_e = math.sqrt((math.pi * 2000 * 1600) / (SECONDS_IN_YEAR * 1.6))
        expected_lag_days = (expected_e / omega) / 24.0

        # Northern hemisphere: minimum around day 15 (Jan 15), maximum around day 197 (Jul 15)
        t_north = 10.0 - 10.0 * np.cos(omega * (hours - 15 * 24))
        tg_north = calc_water_temperature(t_north, depth_m=1.0)
        min_day_north = int(np.argmin(tg_north)) / 24.0
        max_day_north = int(np.argmax(tg_north)) / 24.0
        self.assertAlmostEqual(min_day_north, 15.0 + expected_lag_days, delta=1.0)
        self.assertAlmostEqual(max_day_north, 197.5 + expected_lag_days, delta=1.0)

        # Southern hemisphere: maximum around day 15 (Jan 15), minimum around day 197 (Jul 15)
        t_south = 18.0 + 8.0 * np.cos(omega * (hours - 15 * 24))
        tg_south = calc_water_temperature(t_south, depth_m=1.0)
        max_day_south = int(np.argmax(tg_south)) / 24.0
        min_day_south = int(np.argmin(tg_south)) / 24.0
        self.assertAlmostEqual(max_day_south, 15.0 + expected_lag_days, delta=1.0)
        self.assertAlmostEqual(min_day_south, 197.5 + expected_lag_days, delta=1.0)

    def test_mean_preserved_without_offset(self):
        hours = np.arange(HOURS_IN_YEAR)
        mean_temp = 11.25
        t_amb = mean_temp + 9.0 * np.cos(2 * np.pi * hours / HOURS_IN_YEAR)
        t_ground = calc_water_temperature(t_amb, depth_m=1.0)
        self.assertAlmostEqual(float(np.mean(t_ground)), mean_temp, places=9)

    def test_amplitude_decreases_with_depth(self):
        hours = np.arange(HOURS_IN_YEAR)
        t_amb = 12.0 + 10.0 * np.cos(2 * np.pi * hours / HOURS_IN_YEAR)

        amp_0 = np.ptp(calc_water_temperature(t_amb, depth_m=0.0))
        amp_1 = np.ptp(calc_water_temperature(t_amb, depth_m=1.0))
        amp_2 = np.ptp(calc_water_temperature(t_amb, depth_m=2.0))

        self.assertGreater(amp_0, amp_1)
        self.assertGreater(amp_1, amp_2)
        self.assertGreater(amp_2, 0.0)

    def test_constant_ambient_gives_constant_output(self):
        t_amb = np.full(HOURS_IN_YEAR, 15.0)
        t_ground = calc_water_temperature(t_amb, depth_m=1.0)
        self.assertAlmostEqual(float(np.ptp(t_ground)), 0.0, places=9)
        self.assertAlmostEqual(float(np.mean(t_ground)), 15.0, places=9)

    def test_swiss_and_tropical_epw_ranges(self):
        zug_path = glob.glob("cea/**/Zug-inducity_1990_2010_TMY.epw", recursive=True)[0]
        sg_path = glob.glob("cea/**/Singapore-Changi_1990_2010_TMY.epw", recursive=True)[0]

        t_zug = calc_water_temperature(epw_reader(zug_path)["drybulb_C"].to_numpy(dtype=float), depth_m=1.0)
        t_sg = calc_water_temperature(epw_reader(sg_path)["drybulb_C"].to_numpy(dtype=float), depth_m=1.0)

        self.assertGreater(float(t_zug.min()), 2.0)
        self.assertLess(float(t_zug.min()), 6.0)
        self.assertGreater(float(t_zug.max()), 14.0)
        self.assertLess(float(t_zug.max()), 19.0)
        zug_min_day = int(np.argmin(t_zug)) // 24
        zug_max_day = int(np.argmax(t_zug)) // 24
        self.assertTrue(15 <= zug_min_day <= 75, f"Unexpected Zug min day: {zug_min_day}")
        self.assertTrue(195 <= zug_max_day <= 255, f"Unexpected Zug max day: {zug_max_day}")

        self.assertGreater(float(t_sg.min()), 25.0)
        self.assertLess(float(t_sg.max()), 30.0)
        self.assertLess(float(np.ptp(t_sg)), 3.0)


if __name__ == "__main__":
    unittest.main()
