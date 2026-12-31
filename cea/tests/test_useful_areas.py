import math
import unittest

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import box

from cea.demand.building_properties.useful_areas import (
    calc_useful_areas,
    split_above_and_below_ground_shares,
)


def _square_with_area(area_m2: float, x0: float = 500000.0, y0: float = 5200000.0):
    side = math.sqrt(area_m2)
    return box(x0, y0, x0 + side, y0 + side)


class TestUsefulAreas(unittest.TestCase):
    def test_issue_4148_occupied_bg_no_double_weighting(self):
        footprint = 1975.903
        zone = gpd.GeoDataFrame(
            {
                "name": ["B1"],
                "floors_ag": [3],
                "floors_bg": [1],
                "geometry": [_square_with_area(footprint)],
            },
            crs="EPSG:32632",
        ).set_index("name")

        arch_false = pd.DataFrame(
            {"Hs": [0.82], "Ns": [0.82], "Es": [1.0], "occupied_bg": [False]},
            index=pd.Index(["B1"], name="name"),
        )
        arch_true = pd.DataFrame(
            {"Hs": [0.82], "Ns": [0.82], "Es": [1.0], "occupied_bg": [True]},
            index=pd.Index(["B1"], name="name"),
        )

        df_false = calc_useful_areas(zone, arch_false)
        df_true = calc_useful_areas(zone, arch_true)

        expected_false = 3 * footprint * 0.82
        expected_true = (3 + 1) * footprint * 0.82

        self.assertAlmostEqual(float(df_false.loc["B1", "Af"]), expected_false, places=1)
        self.assertAlmostEqual(float(df_false.loc["B1", "Aocc"]), expected_false, places=1)
        self.assertAlmostEqual(float(df_true.loc["B1", "Af"]), expected_true, places=1)
        self.assertAlmostEqual(float(df_true.loc["B1", "Aocc"]), expected_true, places=1)
        self.assertGreater(float(df_true.loc["B1", "Af"]), float(df_false.loc["B1", "Af"]))
        self.assertAlmostEqual(float(df_true.loc["B1", "Hs_ag"]), 0.82, places=6)
        self.assertAlmostEqual(float(df_true.loc["B1", "Hs_bg"]), 0.82, places=6)
        self.assertAlmostEqual(float(df_false.loc["B1", "Hs_ag"]), 0.82, places=6)
        self.assertAlmostEqual(float(df_false.loc["B1", "Hs_bg"]), 0.0, places=6)

    def test_mixed_batch_geodataframe(self):
        zone = gpd.GeoDataFrame(
            {
                "name": ["B1", "B2", "B3"],
                "floors_ag": [3, 2, 0],
                "floors_bg": [1, 0, 2],
                "geometry": [
                    _square_with_area(100.0, x0=500000.0),
                    _square_with_area(100.0, x0=500050.0),
                    _square_with_area(100.0, x0=500100.0),
                ],
            },
            crs="EPSG:32632",
        ).set_index("name")
        arch = pd.DataFrame(
            {
                "Hs": [0.8, 0.9, 0.7],
                "Ns": [0.6, 0.5, 0.4],
                "Es": [1.0, 1.0, 1.0],
                "occupied_bg": [True, True, True],
            },
            index=pd.Index(["B1", "B2", "B3"], name="name"),
        )

        df = calc_useful_areas(zone, arch)

        self.assertAlmostEqual(float(df.loc["B1", "Af"]), 400.0 * 0.8, places=2)
        self.assertAlmostEqual(float(df.loc["B1", "Aocc"]), 400.0 * 0.6, places=2)
        self.assertAlmostEqual(float(df.loc["B2", "Hs_bg"]), 0.0, places=6)
        self.assertAlmostEqual(float(df.loc["B2", "Af"]), 200.0 * 0.9, places=2)
        self.assertAlmostEqual(float(df.loc["B3", "Hs_ag"]), 0.0, places=6)
        self.assertAlmostEqual(float(df.loc["B3", "Hs_bg"]), 0.7, places=6)
        self.assertAlmostEqual(float(df.loc["B3", "Af"]), 200.0 * 0.7, places=2)

    def test_zero_floors_no_nan(self):
        hs_ag, hs_bg, ns_ag, ns_bg = split_above_and_below_ground_shares(
            Hs=np.array([0.8]),
            Ns=np.array([0.6]),
            occupied_bg=np.array([True]),
            floors_ag=np.array([0]),
            floors_bg=np.array([0]),
        )
        for arr in (hs_ag, hs_bg, ns_ag, ns_bg):
            self.assertEqual(float(arr[0]), 0.0)
            self.assertFalse(np.isnan(arr[0]))

    def test_void_deck_interaction(self):
        zone = gpd.GeoDataFrame(
            {
                "name": ["B_legacy", "B_height"],
                "floors_ag": [4, 3],
                "floors_bg": [1, 1],
                "void_deck": [1, np.nan],
                "height_vd": [np.nan, 3.0],
                "geometry": [
                    _square_with_area(100.0, x0=500000.0),
                    _square_with_area(100.0, x0=500050.0),
                ],
            },
            crs="EPSG:32632",
        ).set_index("name")
        arch = pd.DataFrame(
            {
                "Hs": [0.8, 0.8],
                "Ns": [0.8, 0.8],
                "Es": [1.0, 1.0],
                "occupied_bg": [True, True],
            },
            index=pd.Index(["B_legacy", "B_height"], name="name"),
        )

        df = calc_useful_areas(zone, arch)
        for name in ("B_legacy", "B_height"):
            expected = (df.loc[name, "GFA_ag_m2"] + df.loc[name, "GFA_bg_m2"]) * 0.8
            self.assertAlmostEqual(float(df.loc[name, "Af"]), float(expected), places=2)
            self.assertAlmostEqual(float(df.loc[name, "Aocc"]), float(expected), places=2)


if __name__ == "__main__":
    unittest.main()
