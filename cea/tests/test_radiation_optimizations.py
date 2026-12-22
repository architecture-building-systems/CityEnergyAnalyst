"""Tests for low-risk DAYSIM radiation optimizations (single-mass surroundings,
inactive-sensor skipping, and in-memory metadata aggregation)."""

import os

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import shapely
from py4design import urbangeom
from py4design.py3dmodel import calculate, construct
from pyarrow import feather

from cea.resources.radiation import daysim
from cea.resources.radiation.daysim import GridSize
from cea.resources.radiation.geometry_generator import BuildingGeometry, ElevationMap, calc_building_solids


class _FakeInputLocator:
    def __init__(self, root):
        self.root = root

    def ensure_parent_folder_exists(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)

    def get_radiation_metadata(self, building_name):
        return str(self.root / f"{building_name}_geometry.csv")

    def get_radiation_building(self, building_name):
        return str(self.root / f"{building_name}_radiation.csv")

    def get_radiation_building_sensors(self, building_name):
        return str(self.root / f"{building_name}_insolation_Whm2.feather")


class _FakeDaysimProject:
    def __init__(self, project_path, eval_matrix):
        self.project_path = project_path
        self._eval_matrix = eval_matrix
        self.recorded_coords = None
        self.recorded_dirs = None
        self.gen_dc_called = False
        self.ds_illum_called = False
        self.cleaned_up = False

    def create_sensor_input_file(self, coords, dirs):
        self.recorded_coords = list(coords)
        self.recorded_dirs = list(dirs)

    def write_radiance_parameters(self, **kwargs):
        pass

    def execute_gen_dc(self):
        self.gen_dc_called = True

    def execute_ds_illum(self):
        self.ds_illum_called = True

    def eval_ill(self):
        return self._eval_matrix.copy()

    def cleanup_project(self):
        self.cleaned_up = True


class _FakeCEADaySim:
    def __init__(self, project):
        self.project = project

    def initialize_daysim_project(self, name):
        return self.project


def _make_rect_face(x0, x1, y0, y1, z):
    return construct.make_polygon([(x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)])


def _make_wall_face(x0, x1, y, z0, z1):
    return construct.make_polygon([(x0, y, z0), (x1, y, z0), (x1, y, z1), (x0, y, z1)])


def _save_building_pickle(pickle_dir, name, *, terrain_elevation, walls, orientations, normals, intersects,
                          roofs=None, undersides=None):
    roofs = roofs or []
    undersides = undersides or []
    bg = BuildingGeometry(
        name=name,
        terrain_elevation=terrain_elevation,
        footprint=undersides,
        windows=[], orientation_windows=[], normals_windows=[], intersect_windows=[],
        walls=walls,
        orientation_walls=orientations,
        normals_walls=normals,
        intersect_walls=intersects,
        roofs=roofs,
        orientation_roofs=["top"] * len(roofs),
        normals_roofs=[(0.0, 0.0, 1.0)] * len(roofs),
        intersect_roofs=[0] * len(roofs),
        undersides=undersides,
        orientation_undersides=["bottom"] * len(undersides),
        normals_undersides=[(0.0, 0.0, -1.0)] * len(undersides),
        intersect_undersides=[0] * len(undersides),
    )
    bg.save(os.path.join(pickle_dir, "zone", name))


def test_calc_building_solids_single_mass_surroundings():
    values = np.full((5, 5), 10.0)
    # Match GDAL north-up raster convention (descending y_coords, negative y_size)
    em = ElevationMap(values, np.arange(5) * 10.0, np.arange(4, -1, -1) * 10.0, 10.0, -10.0, -9999.0)
    gdf = gpd.GeoDataFrame(
        {"height_ag": [30.0], "floors_ag": [10]},
        geometry=[shapely.box(5.0, 5.0, 25.0, 20.0)],
        index=["S1"],
    )

    solids_sub, elev_sub = calc_building_solids(gdf, 0.0, em, num_processes=1, subdivide_floors=True)
    solids_flat, elev_flat = calc_building_solids(gdf, 0.0, em, num_processes=1, subdivide_floors=False)

    assert len(solids_sub) == len(solids_flat) == 1
    assert elev_sub == elev_flat
    assert calculate.get_bounding_box(solids_flat[0]) == pytest.approx(calculate.get_bounding_box(solids_sub[0]))

    walls_sub, roofs_sub, footprints_sub = urbangeom.identify_building_surfaces(solids_sub[0])
    walls_flat, roofs_flat, footprints_flat = urbangeom.identify_building_surfaces(solids_flat[0])
    assert len(walls_sub) == 40
    assert len(walls_flat) == 4
    assert len(roofs_flat) == len(roofs_sub)
    assert len(footprints_flat) == len(footprints_sub)


def test_isolation_daysim_skips_partition_and_ground_underside_sensors(tmp_path):
    pickle_dir = str(tmp_path / "pickles")
    # B1: exposed wall (active), partition wall (skipped), roof (active), ground-contact underside (skipped)
    _save_building_pickle(
        pickle_dir, "B1",
        terrain_elevation=10.0,
        walls=[_make_wall_face(0, 4, 0, 10, 13), _make_wall_face(0, 4, 4, 10, 13)],
        orientations=["south", "north"],
        normals=[(0.0, -1.0, 0.0), (0.0, 1.0, 0.0)],
        intersects=[0, 1],
        roofs=[_make_rect_face(0, 4, 0, 4, 13.0)],
        undersides=[_make_rect_face(0, 4, 0, 4, 10.0)],
    )
    # B2: void-deck underside elevated 3m above terrain (active)
    _save_building_pickle(
        pickle_dir, "B2",
        terrain_elevation=10.0,
        walls=[], orientations=[], normals=[], intersects=[],
        roofs=[],
        undersides=[_make_rect_face(10, 14, 0, 4, 13.0)],
    )

    # 3 active sensors across B1+B2: B1 exposed wall, B1 roof, B2 elevated underside
    eval_matrix = np.array([
        [100.0, 200.0],
        [300.0, 400.0],
        [50.0, 60.0],
    ], dtype=np.float32)
    project = _FakeDaysimProject(str(tmp_path / "daysim"), eval_matrix)
    locator = _FakeInputLocator(tmp_path / "out")
    weatherfile = {"date": pd.date_range("2020-01-01", periods=2, freq="h")}

    daysim.isolation_daysim(
        0, _FakeCEADaySim(project), ["B1", "B2"], locator, {}, write_sensor_data=True,
        grid_size=GridSize(roof=200, walls=200), max_global=1000.0, weatherfile=weatherfile,
        geometry_pickle_dir=pickle_dir,
    )

    assert project.gen_dc_called is True
    assert project.ds_illum_called is True
    assert project.cleaned_up is True
    assert len(project.recorded_coords) == 3
    assert len(project.recorded_dirs) == 3
    # Elevated void-deck underside sensor must be sent (z = 13.0 - 0.01 = 12.99 > 10.0)
    assert project.recorded_coords[2][2] == pytest.approx(12.99, abs=1e-6)

    # Full metadata preserved for B1 (all 4 sensors)
    meta_b1 = pd.read_csv(locator.get_radiation_metadata("B1"))
    assert list(meta_b1["SURFACE"]) == ["srf0", "srf1", "srf2", "srf3"]

    # Feather contains all 4 sensors for B1 with exact zeros on skipped sensors
    sensors_b1 = feather.read_feather(locator.get_radiation_building_sensors("B1"))
    assert list(sensors_b1.columns) == ["srf0", "srf1", "srf2", "srf3"]
    np.testing.assert_allclose(sensors_b1["srf0"].to_numpy(), [100.0, 200.0])  # exposed wall
    np.testing.assert_allclose(sensors_b1["srf1"].to_numpy(), [0.0, 0.0])      # partition wall
    np.testing.assert_allclose(sensors_b1["srf2"].to_numpy(), [300.0, 400.0])  # roof
    np.testing.assert_allclose(sensors_b1["srf3"].to_numpy(), [0.0, 0.0])      # ground underside

    # B2 elevated underside kept its non-zero results
    sensors_b2 = feather.read_feather(locator.get_radiation_building_sensors("B2"))
    np.testing.assert_allclose(sensors_b2["srf0"].to_numpy(), [50.0, 60.0])

    # Aggregated CSV preserves ground underside geometric area while kW matches active sensors
    rad_b1 = pd.read_csv(locator.get_radiation_building("B1"))
    assert rad_b1["undersides_bottom_m2"].iloc[0] == pytest.approx(16.0)
    assert list(rad_b1["undersides_bottom_kW"]) == [0.0, 0.0]
    assert list(rad_b1["walls_south_kW"]) == pytest.approx([1.2, 2.4])
    assert list(rad_b1["walls_north_kW"]) == [0.0, 0.0]
    assert list(rad_b1["roofs_top_kW"]) == pytest.approx([4.8, 6.4])


def test_isolation_daysim_skips_binaries_when_all_sensors_inactive(tmp_path):
    pickle_dir = str(tmp_path / "pickles")
    _save_building_pickle(
        pickle_dir, "B_INACTIVE",
        terrain_elevation=5.0,
        walls=[_make_wall_face(0, 4, 0, 5, 8)],
        orientations=["south"],
        normals=[(0.0, -1.0, 0.0)],
        intersects=[1],
        roofs=[],
        undersides=[_make_rect_face(0, 4, 0, 4, 5.0)],
    )

    project = _FakeDaysimProject(str(tmp_path / "daysim"), np.empty((0, 3), dtype=np.float32))
    locator = _FakeInputLocator(tmp_path / "out")
    weatherfile = {"date": pd.date_range("2020-01-01", periods=3, freq="h")}

    daysim.isolation_daysim(
        0, _FakeCEADaySim(project), ["B_INACTIVE"], locator, {}, write_sensor_data=True,
        grid_size=GridSize(roof=200, walls=200), max_global=1000.0, weatherfile=weatherfile,
        geometry_pickle_dir=pickle_dir,
    )

    assert project.recorded_coords is None
    assert project.gen_dc_called is False
    assert project.ds_illum_called is False
    assert project.cleaned_up is True

    sensors = feather.read_feather(locator.get_radiation_building_sensors("B_INACTIVE"))
    assert list(sensors.columns) == ["srf0", "srf1"]
    assert np.all(sensors.to_numpy() == 0.0)

    rad = pd.read_csv(locator.get_radiation_building("B_INACTIVE"))
    assert len(rad) == 3
    assert rad["undersides_bottom_m2"].iloc[0] == pytest.approx(16.0)
    # Partition walls (intersection=1) have AREA_m2 scaled by (1 - intersection) = 0.0
    assert rad["walls_south_m2"].iloc[0] == pytest.approx(0.0)
    assert (rad["walls_south_kW"] == 0.0).all()


def test_write_aggregated_results_in_memory_matches_disk(tmp_path):
    metadata_df = pd.DataFrame({
        "BUILDING": ["B1", "B1"],
        "SURFACE": ["srf0", "srf1"],
        "orientation": ["south", "top"],
        "intersection": [0, 0],
        "terrain_elevation": [0.0, 0.0],
        "Xcoor": [1.0, 1.0], "Ycoor": [0.0, 1.0], "Zcoor": [1.5, 3.0],
        "Xdir": [0.0, 0.0], "Ydir": [-1.0, 0.0], "Zdir": [0.0, 1.0],
        "AREA_m2": [10.0, 20.0],
        "TYPE": ["walls", "roofs"],
    })
    sensor_values = pd.DataFrame([[100.0, 250.5], [300.0, 400.25]], index=["srf0", "srf1"])
    dates = pd.date_range("2020-01-01", periods=2, freq="h")

    loc_disk = _FakeInputLocator(tmp_path / "disk")
    loc_mem = _FakeInputLocator(tmp_path / "mem")
    loc_disk.ensure_parent_folder_exists(loc_disk.get_radiation_metadata("B1"))
    metadata_df.to_csv(loc_disk.get_radiation_metadata("B1"), index=False)

    daysim.write_aggregated_results("B1", sensor_values, loc_disk, dates)
    daysim.write_aggregated_results("B1", sensor_values, loc_mem, dates, geometry=metadata_df)

    disk_text = open(loc_disk.get_radiation_building("B1"), encoding="utf-8").read()
    mem_text = open(loc_mem.get_radiation_building("B1"), encoding="utf-8").read()
    assert mem_text == disk_text
    assert not os.path.exists(loc_mem.get_radiation_metadata("B1"))
