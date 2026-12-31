"""Tests for low-risk DAYSIM radiation optimizations (single-mass surroundings,
inactive-sensor skipping, and in-memory metadata aggregation)."""

import io
import os
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import shapely
from osgeo import gdal, osr
from py4design import urbangeom
from py4design.py3dmodel import calculate, construct
from pyarrow import feather

from cea.resources.radiation import daysim, geometry_generator
from cea.resources.radiation.daysim import GridSize
from cea.resources.radiation.geometry_generator import (
    BuildingGeometry,
    ElevationMap,
    _find_nearby_solids_per_zone,
    calc_building_solids,
    calc_windows_walls,
    geometry_main,
)
from cea.resources.radiation.radiance import DaySimProject, write_surface_polygons
from cea.resources.radiation.surface_areas import read_surface_areas

osr.UseExceptions()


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


def _write_building_sensors(locator, name, grid_size, *, terrain_elevation, walls, orientations, normals, intersects,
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
    daysim.write_building_sensors(name, bg, locator, grid_size)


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
    locator = _FakeInputLocator(tmp_path / "out")
    grid_size = GridSize(roof=200, walls=200)
    # B1: exposed wall (active), partition wall (skipped), roof (active), ground-contact underside (skipped)
    _write_building_sensors(
        locator, "B1", grid_size,
        terrain_elevation=10.0,
        walls=[_make_wall_face(0, 4, 0, 10, 13), _make_wall_face(0, 4, 4, 10, 13)],
        orientations=["south", "north"],
        normals=[(0.0, -1.0, 0.0), (0.0, 1.0, 0.0)],
        intersects=[0, 1],
        roofs=[_make_rect_face(0, 4, 0, 4, 13.0)],
        undersides=[_make_rect_face(0, 4, 0, 4, 10.0)],
    )
    # B2: void-deck underside elevated 3m above terrain (active)
    _write_building_sensors(
        locator, "B2", grid_size,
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
    weatherfile = {"date": pd.date_range("2020-01-01", periods=2, freq="h")}

    daysim.isolation_daysim(
        0, _FakeCEADaySim(project), ["B1", "B2"], locator, {}, write_sensor_data=True,
        max_global=1000.0, weatherfile=weatherfile,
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

    # Ground underside geometric area is preserved while kW matches active sensors
    rad_b1 = pd.read_csv(locator.get_radiation_building("B1"))
    assert not [c for c in rad_b1.columns if c.endswith("_m2")]
    assert read_surface_areas(locator, "B1")["undersides_bottom_m2"] == pytest.approx(16.0)
    assert list(rad_b1["undersides_bottom_kW"]) == [0.0, 0.0]
    assert list(rad_b1["walls_south_kW"]) == pytest.approx([1.2, 2.4])
    assert list(rad_b1["walls_north_kW"]) == [0.0, 0.0]
    assert list(rad_b1["roofs_top_kW"]) == pytest.approx([4.8, 6.4])


def test_isolation_daysim_skips_binaries_when_all_sensors_inactive(tmp_path):
    locator = _FakeInputLocator(tmp_path / "out")
    grid_size = GridSize(roof=200, walls=200)
    _write_building_sensors(
        locator, "B_INACTIVE", grid_size,
        terrain_elevation=5.0,
        walls=[_make_wall_face(0, 4, 0, 5, 8)],
        orientations=["south"],
        normals=[(0.0, -1.0, 0.0)],
        intersects=[1],
        roofs=[],
        undersides=[_make_rect_face(0, 4, 0, 4, 5.0)],
    )

    project = _FakeDaysimProject(str(tmp_path / "daysim"), np.empty((0, 3), dtype=np.float32))
    weatherfile = {"date": pd.date_range("2020-01-01", periods=3, freq="h")}

    daysim.isolation_daysim(
        0, _FakeCEADaySim(project), ["B_INACTIVE"], locator, {}, write_sensor_data=True,
        max_global=1000.0, weatherfile=weatherfile,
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
    areas = read_surface_areas(locator, "B_INACTIVE")
    assert areas["undersides_bottom_m2"] == pytest.approx(16.0)
    # Partition walls (intersection=1) have AREA_m2 scaled by (1 - intersection) = 0.0
    assert areas["walls_south_m2"] == pytest.approx(0.0)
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


def _make_mem_terrain(origin_x, origin_y, cell_size=10.0, nx=10, ny=10, elev=10.0):
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32632)
    ds = gdal.GetDriverByName("MEM").Create("", nx, ny, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((origin_x, cell_size, 0.0, origin_y, 0.0, -cell_size))
    ds.SetProjection(srs.ExportToWkt())
    ds.GetRasterBand(1).WriteArray(np.full((ny, nx), elev, dtype=np.float32))
    return ds


def _make_streaming_config():
    return SimpleNamespace(
        get_number_of_processes=lambda: 1,
        radiation=SimpleNamespace(
            zone_geometry=0.0,
            surrounding_geometry=0.0,
            neglect_adjacent_buildings=False,
        ),
    )


def test_geometry_main_streams_rad_and_sensors_without_pickles(tmp_path):
    # UTM zone 32N (Zurich-ish coordinates in metres)
    x0, y0 = 460000.0, 5240000.0
    crs = "EPSG:32632"
    zone_df = gpd.GeoDataFrame(
        {"name": ["B1", "B2"], "height_ag": [9.0, 6.0], "floors_ag": [3, 2]},
        geometry=[
            shapely.box(x0 + 20, y0 - 40, x0 + 30, y0 - 30),
            shapely.box(x0 + 50, y0 - 40, x0 + 60, y0 - 30),
        ],
        crs=crs,
    )
    surroundings_df = gpd.GeoDataFrame(
        {"name": ["S1"], "height_ag": [12.0], "floors_ag": [4]},
        geometry=[shapely.box(x0 + 20, y0 - 70, x0 + 30, y0 - 60)],
        crs=crs,
    )
    trees_df = gpd.GeoDataFrame(geometry=[], crs=crs)
    arch_df = pd.DataFrame({
        "name": ["B1", "B2"],
        "wwr_west": [0.3, 0.0],
        "wwr_east": [0.3, 0.0],
        "wwr_north": [0.3, 0.0],
        "wwr_south": [0.3, 0.0],
    }).set_index("name")
    materials_df = pd.DataFrame({
        "name": ["B1", "B2"],
        "type_win": ["WIN1", "WIN1"],
        "type_wall": ["WALL1", "WALL1"],
        "type_roof": ["ROOF1", "ROOF1"],
    }).set_index("name")
    config = _make_streaming_config()
    grid_size = GridSize(roof=200, walls=200)

    # Streaming mode: no pickles, sensors written only for selected building B1
    stream_rad = str(tmp_path / "stream.rad")
    fragments_dir = str(tmp_path / "rad_fragments")
    locator = _FakeInputLocator(tmp_path / "stream_out")
    stream_tin, stream_zone, stream_surr, _ = geometry_main(
        config, zone_df, surroundings_df, trees_df,
        _make_mem_terrain(x0, y0), arch_df,
        rad_geometry_path=stream_rad,
        rad_fragments_dir=fragments_dir,
        building_surface_properties=materials_df,
        locator=locator,
        grid_size=grid_size,
        selected_buildings={"B1"},
    )

    assert stream_tin is None
    assert stream_zone == ["B1", "B2"]
    assert stream_surr == ["S1"]
    assert not os.path.exists(fragments_dir)
    assert not os.path.exists(tmp_path / "stream_out" / "radiance_geometry_pickle")

    # Verify terrain -> zone B1 -> zone B2 -> surrounding S1 order, materials, and single-mass S1 walls
    rad_headers = [line for line in open(stream_rad, encoding="utf-8").read().splitlines() if " polygon " in line]
    terrain_idx = [i for i, h in enumerate(rad_headers) if h.startswith("reflectance0.2 polygon terrain_srf")]
    b1_idx = [i for i, h in enumerate(rad_headers) if "_B1_" in h]
    b2_idx = [i for i, h in enumerate(rad_headers) if "_B2_" in h]
    s1_walls = [i for i, h in enumerate(rad_headers) if h.startswith("reflectance0.2 polygon surrounding_buildings_wall_S1_")]
    s1_roofs = [i for i, h in enumerate(rad_headers) if h.startswith("reflectance0.2 polygon surrounding_buildings_roof_S1_")]
    assert 0 < len(terrain_idx) < 2 * 9 * 9  # flat 10x10 raster is simplified by RTIN
    assert any(h.startswith("win_WIN1 polygon win_B1_") for h in rad_headers)
    assert any(h.startswith("wall_WALL1 polygon wall_B1_") for h in rad_headers)
    assert any(h.startswith("roof_ROOF1 polygon roof_B1_") for h in rad_headers)
    assert any(h.startswith("wall_WALL1 polygon wall_B2_") for h in rad_headers)
    assert len(s1_walls) == 4  # single-mass surrounding building despite floors_ag=4
    assert len(s1_roofs) == 1
    assert max(terrain_idx) < min(b1_idx)
    assert max(b1_idx) < min(b2_idx)
    assert max(b2_idx) < min(s1_walls) < min(s1_roofs)

    assert os.path.exists(locator.get_radiation_metadata("B1"))
    assert not os.path.exists(locator.get_radiation_metadata("B2"))

    # Feed streamed B1_geometry.csv directly into isolation_daysim without pickles
    meta_b1 = pd.read_csv(locator.get_radiation_metadata("B1"))
    n_active = int(((meta_b1["intersection"] == 0) & ~(
        (meta_b1["TYPE"] == "undersides") & (meta_b1["Zcoor"] <= meta_b1["terrain_elevation"])
    )).sum())
    assert n_active > 0
    eval_matrix = np.full((n_active, 2), 250.0, dtype=np.float32)
    project = _FakeDaysimProject(str(tmp_path / "daysim_stream"), eval_matrix)
    weatherfile = {"date": pd.date_range("2020-01-01", periods=2, freq="h")}

    daysim.isolation_daysim(
        0, _FakeCEADaySim(project), ["B1"], locator, {}, write_sensor_data=True,
        max_global=1000.0, weatherfile=weatherfile,
    )

    assert project.gen_dc_called is True
    assert len(project.recorded_coords) == n_active
    sensors_b1 = feather.read_feather(locator.get_radiation_building_sensors("B1"))
    assert sensors_b1.shape == (2, len(meta_b1))
    ground_undersides = meta_b1[(meta_b1["TYPE"] == "undersides") & (meta_b1["Zcoor"] <= meta_b1["terrain_elevation"])]
    assert len(ground_undersides) > 0
    for srf in ground_undersides["SURFACE"]:
        assert (sensors_b1[srf] == 0.0).all()


def test_write_surface_polygons_accepts_arbitrary_mesh_tuples():
    buf = io.StringIO()
    write_surface_polygons(buf, [
        ("obj wall 1", [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)], "wall_default"),
    ])
    text = buf.getvalue()
    assert text.startswith("wall_default polygon obj_wall_1\n0\n0\n9\n")
    assert "1.0  0.0  2.0\n" in text


def test_eval_ill_fast_parser_matches_daysim_format(tmp_path):
    proj = object.__new__(DaySimProject)
    proj.project_path = str(tmp_path)
    proj.project_name = "chunk_0"

    # Multi-sensor with double-space after timestamp (real ds_illum format)
    ill_file = tmp_path / "chunk_0.ill"
    ill_file.write_text("1 1 0.500  0.00 12.34 56.78\n1 1 1.500  1.25 34.56 78.90\n", encoding="utf-8")
    arr = proj.eval_ill()
    assert arr.dtype == np.float32
    assert arr.shape == (3, 2)
    np.testing.assert_allclose(arr, [[0.0, 1.25], [12.34, 34.56], [56.78, 78.90]])

    # Single-sensor
    ill_file.write_text("1 1 0.500  42.50\n1 1 1.500  0.00\n", encoding="utf-8")
    single = proj.eval_ill()
    assert single.dtype == np.float32
    assert single.shape == (1, 2)
    np.testing.assert_allclose(single, [[42.5, 0.0]])

    # Empty file
    ill_file.write_text("", encoding="utf-8")
    assert proj.eval_ill().shape == (0, 0)


def test_strtree_adjacency_detects_touching_large_building(tmp_path):
    x0, y0 = 460000.0, 5240000.0
    crs = "EPSG:32632"
    # A is 150 m wide (SW corners of A and B are 150 m apart, which the old 100 m SW-corner heuristic missed)
    zone_df = gpd.GeoDataFrame(
        {"name": ["A", "B", "C"], "height_ag": [12.0, 12.0, 12.0], "floors_ag": [4, 4, 4]},
        geometry=[
            shapely.box(x0 + 20, y0 - 40, x0 + 170, y0 - 30),
            shapely.box(x0 + 170, y0 - 40, x0 + 180, y0 - 30),
            shapely.box(x0 + 320, y0 - 40, x0 + 330, y0 - 30),
        ],
        crs=crs,
    )
    surroundings_df = gpd.GeoDataFrame({"name": []}, geometry=[], crs=crs)
    trees_df = gpd.GeoDataFrame(geometry=[], crs=crs)
    arch_df = pd.DataFrame({
        "name": ["A", "B", "C"],
        "wwr_west": [0.2, 0.2, 0.2],
        "wwr_east": [0.2, 0.2, 0.2],
        "wwr_north": [0.2, 0.2, 0.2],
        "wwr_south": [0.2, 0.2, 0.2],
    }).set_index("name")
    materials_df = pd.DataFrame({
        "name": ["A", "B", "C"],
        "type_win": ["WIN1"] * 3,
        "type_wall": ["WALL1"] * 3,
        "type_roof": ["ROOF1"] * 3,
    }).set_index("name")

    terrain = _make_mem_terrain(x0, y0, cell_size=10.0, nx=40, ny=10, elev=10.0)
    em = ElevationMap.read_raster(terrain)
    solids, _ = calc_building_solids(zone_df.set_index("name"), 0.0, em, num_processes=1)
    nearby = _find_nearby_solids_per_zone(solids, [])
    assert len(nearby[0]) == 2  # A and B
    assert len(nearby[1]) == 2  # A and B
    assert len(nearby[2]) == 1  # C only

    locator = _FakeInputLocator(tmp_path / "out")
    geometry_main(
        _make_streaming_config(), zone_df, surroundings_df, trees_df,
        terrain, arch_df,
        rad_geometry_path=str(tmp_path / "scene.rad"),
        rad_fragments_dir=str(tmp_path / "frags"),
        building_surface_properties=materials_df,
        locator=locator,
        grid_size=GridSize(roof=200, walls=200),
        selected_buildings={"A", "B", "C"},
    )

    meta_a = pd.read_csv(locator.get_radiation_metadata("A"))
    meta_b = pd.read_csv(locator.get_radiation_metadata("B"))
    meta_c = pd.read_csv(locator.get_radiation_metadata("C"))
    assert (meta_a[(meta_a["TYPE"] == "walls") & (meta_a["orientation"] == "east")]["intersection"] == 1).all()
    assert (meta_b[(meta_b["TYPE"] == "walls") & (meta_b["orientation"] == "west")]["intersection"] == 1).all()
    assert (meta_c[meta_c["TYPE"] == "walls"]["intersection"] == 0).all()


def test_calc_windows_walls_aabb_rejects_and_short_circuits(monkeypatch):
    calls = []

    def spy_point_in_solid(pt, solid):
        calls.append(solid)
        return solid == "hit_1"

    monkeypatch.setattr(calculate, "point_in_solid", spy_point_in_solid)
    wall = _make_wall_face(0.0, 4.0, 0.0, 10.0, 13.0)

    # Normal points outward along -Y; outward-offset point lies outside the building's own AABB,
    # and wwr=0.3 splits the exposed wall into the 4-trapezoid analytic frame.
    self_bbox = (0.0, 0.0, 10.0, 4.0, 10.0, 13.0)
    _, _, _, _, intersects = calc_windows_walls([wall], 0.3, [("self_solid", self_bbox)])
    assert intersects == [0, 0, 0, 0]
    assert calls == []

    # When two solids' AABBs contain the offset point, stop after the first True hit
    hit_bbox = (-1.0, -1.0, 9.0, 5.0, 1.0, 14.0)
    _, _, _, _, intersects = calc_windows_walls([wall], 0.3, [("hit_1", hit_bbox), ("hit_2", hit_bbox)])
    assert intersects == [1]
    assert calls == ["hit_1"]


def test_calc_building_solids_preslices_elevation_map(monkeypatch):
    seen_shapes = []
    real_process = geometry_generator.process_geometries

    def spy_process(geom, em, z_levels):
        seen_shapes.append(em.elevation_map.shape)
        return real_process(geom, em, z_levels)

    monkeypatch.setattr(geometry_generator, "process_geometries", spy_process)

    values = np.full((100, 100), 10.0)
    em = ElevationMap(values, np.arange(100) * 10.0, np.arange(99, -1, -1) * 10.0, 10.0, -10.0, -9999.0)
    gdf = gpd.GeoDataFrame(
        {"height_ag": [9.0], "floors_ag": [3]},
        geometry=[shapely.box(500.0, 500.0, 520.0, 520.0)],
        index=["B1"],
    )

    calc_building_solids(gdf, 0.0, em, num_processes=1)
    assert len(seen_shapes) == 1
    assert seen_shapes[0][0] < values.shape[0]
    assert seen_shapes[0][1] < values.shape[1]


def test_feather_sensor_staging_isolates_run_and_publishes_identical_csv(tmp_path):
    x0, y0 = 460000.0, 5240000.0
    crs = "EPSG:32632"
    zone_df = gpd.GeoDataFrame(
        {"name": ["B1"], "height_ag": [6.0], "floors_ag": [2]},
        geometry=[shapely.box(x0 + 20, y0 - 40, x0 + 30, y0 - 30)],
        crs=crs,
    )
    surroundings_df = gpd.GeoDataFrame({"name": []}, geometry=[], crs=crs)
    trees_df = gpd.GeoDataFrame(geometry=[], crs=crs)
    arch_df = pd.DataFrame({
        "name": ["B1"],
        "wwr_west": [0.2], "wwr_east": [0.2], "wwr_north": [0.2], "wwr_south": [0.2],
    }).set_index("name")
    materials_df = pd.DataFrame({
        "name": ["B1"],
        "type_win": ["WIN1"], "type_wall": ["WALL1"], "type_roof": ["ROOF1"],
    }).set_index("name")
    grid_size = GridSize(roof=200, walls=200)
    config = _make_streaming_config()

    # Baseline direct CSV output (CRAX path: sensor_staging_dir=None)
    direct_locator = _FakeInputLocator(tmp_path / "direct_out")
    geometry_main(
        config, zone_df, surroundings_df, trees_df, _make_mem_terrain(x0, y0), arch_df,
        locator=direct_locator, grid_size=grid_size, selected_buildings={"B1"},
        generate_terrain_tin=False,
    )
    direct_csv_path = direct_locator.get_radiation_metadata("B1")
    direct_csv_bytes = open(direct_csv_path, "rb").read()
    expected_meta = pd.read_csv(direct_csv_path)

    # Staged Feather output (DAYSIM path)
    staged_locator = _FakeInputLocator(tmp_path / "staged_out")
    staging_dir = str(tmp_path / "staging_sensors")
    geometry_main(
        config, zone_df, surroundings_df, trees_df, _make_mem_terrain(x0, y0), arch_df,
        rad_geometry_path=str(tmp_path / "scene.rad"),
        rad_fragments_dir=str(tmp_path / "frags"),
        building_surface_properties=materials_df,
        locator=staged_locator, grid_size=grid_size, selected_buildings={"B1"},
        sensor_staging_dir=staging_dir,
    )
    staged_feather_path = os.path.join(staging_dir, "B1_geometry.feather")
    published_csv_path = staged_locator.get_radiation_metadata("B1")
    assert os.path.exists(staged_feather_path)
    assert not os.path.exists(published_csv_path)

    # Simulate another concurrent job overwriting the shared scenario output CSV mid-run
    staged_locator.ensure_parent_folder_exists(published_csv_path)
    with open(published_csv_path, "w", encoding="utf-8") as f:
        f.write("BUILDING,SURFACE\nOTHER,bogus\n")

    n_active = int(((expected_meta["intersection"] == 0) & ~(
        (expected_meta["TYPE"] == "undersides") & (expected_meta["Zcoor"] <= expected_meta["terrain_elevation"])
    )).sum())
    project = _FakeDaysimProject(
        str(tmp_path / "daysim_staged"),
        np.full((n_active, 2), 125.0, dtype=np.float32),
    )
    weatherfile = {"date": pd.date_range("2020-01-01", periods=2, freq="h")}

    daysim.isolation_daysim(
        0, _FakeCEADaySim(project), ["B1"], staged_locator, {}, write_sensor_data=False,
        max_global=1000.0, weatherfile=weatherfile, sensor_staging_dir=staging_dir,
    )

    assert len(project.recorded_coords) == n_active
    assert not os.path.exists(staged_feather_path)
    assert os.path.exists(staged_locator.get_radiation_building("B1"))
    assert open(published_csv_path, "rb").read() == direct_csv_bytes


def test_is_active_sensor_underside_offset_and_float_tolerance():
    assert daysim._is_active_sensor("undersides", (0.0, 0.0, 10.0 - 0.01), 0, 10.0) is False
    assert daysim._is_active_sensor("undersides", (0.0, 0.0, 10.1 - 0.01), 0, 10.1) is False
    assert daysim._is_active_sensor("undersides", (0.0, 0.0, 10.005 - 0.01), 0, 10.0) is True
    assert daysim._is_active_sensor("undersides", (0.0, 0.0, 13.0 - 0.01), 0, 10.0) is True
    assert daysim._is_active_sensor("walls", (0.0, 0.0, 13.0), 1, 10.0) is False


def test_buildings_to_simulate_deduplicates_preserving_order():
    from cea.resources.radiation.main import buildings_to_simulate

    settings = SimpleNamespace(name="radiation", buildings=["B2", "B1", "B2", "MISSING", "B1"])
    assert buildings_to_simulate(settings, ["B1", "B2", "B3"]) == ["B2", "B1"]


def test_building_2d_to_3d_rejects_duplicate_architecture_or_material_names(tmp_path):
    x0, y0 = 460000.0, 5240000.0
    crs = "EPSG:32632"
    zone_df = gpd.GeoDataFrame(
        {"name": ["B1", "B2"], "height_ag": [6.0, 6.0], "floors_ag": [2, 2]},
        geometry=[
            shapely.box(x0 + 20, y0 - 40, x0 + 30, y0 - 30),
            shapely.box(x0 + 50, y0 - 40, x0 + 60, y0 - 30),
        ],
        crs=crs,
    ).set_index("name", drop=False)
    surroundings_df = gpd.GeoDataFrame({"name": []}, geometry=[], crs=crs)
    em = ElevationMap.read_raster(_make_mem_terrain(x0, y0))
    config = _make_streaming_config()

    dup_arch_df = pd.DataFrame({
        "name": ["B1", "B1", "B2"],
        "wwr_west": [0.1, 0.2, 0.3],
        "wwr_east": [0.1, 0.2, 0.3],
        "wwr_north": [0.1, 0.2, 0.3],
        "wwr_south": [0.1, 0.2, 0.3],
    }).set_index("name")
    with pytest.raises(ValueError, match="Duplicate building names found in architecture lookup"):
        geometry_generator.building_2d_to_3d(zone_df, surroundings_df, dup_arch_df, em, config)

    valid_arch_df = dup_arch_df.iloc[1:]
    dup_materials_df = pd.DataFrame({
        "name": ["B1", "B1", "B2"],
        "type_win": ["W1", "W2", "W3"],
        "type_wall": ["A1", "A2", "A3"],
        "type_roof": ["R1", "R2", "R3"],
    }).set_index("name")
    with pytest.raises(ValueError, match="Duplicate building names found in material properties lookup"):
        geometry_generator.building_2d_to_3d(
            zone_df, surroundings_df, valid_arch_df, em, config,
            rad_fragments_dir=str(tmp_path / "frags"),
            building_surface_properties=dup_materials_df,
        )
