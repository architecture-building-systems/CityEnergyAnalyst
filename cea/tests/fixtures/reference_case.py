"""Plain-text v4 reference-case test fixture and materializer.

Stores only plain-text scenario inputs (GeoJSON geometries, JSON terrain grid, and the 5
building-properties CSVs) under ``cea/tests/fixtures/reference_case/`` so git and wheels carry
zero binary fixture files. Weather, CH database files, and building schedules are seeded/generated
from ``cea/databases/`` at materialization time.
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import tempfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from rasterio.transform import Affine
from shapely.geometry import shape

import cea.databases
from cea.inputlocator import InputLocator

FIXTURES_DIR = Path(__file__).resolve().parent / "reference_case"
_DATABASES_DIR = Path(cea.databases.__file__).resolve().parent

_SHAPEFILE_LAYERS = (
    "inputs/building-geometry/zone",
    "inputs/building-geometry/surroundings",
    "inputs/building-geometry/site",
    "inputs/networks/streets",
)

_CACHED_TEMP_DIR: tempfile.TemporaryDirectory | None = None
_CACHED_SCENARIO_PATH: Path | None = None


def _build_template_scenario(dest_scenario: Path) -> None:
    """Materialize the plain-text v4 reference-case fixture into ``dest_scenario``."""
    dest_scenario.mkdir(parents=True, exist_ok=True)

    # 1. Copy building-properties CSVs and schedules
    src_bp = FIXTURES_DIR / "inputs" / "building-properties"
    dst_bp = dest_scenario / "inputs" / "building-properties"
    shutil.copytree(src_bp, dst_bp)

    # 2. Convert GeoJSON layers back to ESRI Shapefiles with exact WKT CRS
    crs_map = json.loads((FIXTURES_DIR / "crs.json").read_text(encoding="utf-8"))
    for rel_layer in _SHAPEFILE_LAYERS:
        geojson_path = FIXTURES_DIR / f"{rel_layer}.geojson"
        shp_path = dest_scenario / f"{rel_layer}.shp"
        shp_path.parent.mkdir(parents=True, exist_ok=True)

        fc = json.loads(geojson_path.read_text(encoding="utf-8"))
        rows = []
        geoms = []
        for feat in fc["features"]:
            geoms.append(shape(feat["geometry"]) if feat["geometry"] is not None else None)
            rows.append(feat.get("properties") or {})

        gdf = gpd.GeoDataFrame(rows, geometry=geoms)
        wkt = crs_map.get(rel_layer)
        if wkt:
            gdf = gdf.set_crs(wkt, allow_override=True)
        gdf.to_file(shp_path, driver="ESRI Shapefile")

    # 3. Reconstruct terrain.tif from terrain.json
    terrain_meta = json.loads(
        (FIXTURES_DIR / "inputs" / "topography" / "terrain.json").read_text(encoding="utf-8")
    )
    terrain_tif = dest_scenario / "inputs" / "topography" / "terrain.tif"
    terrain_tif.parent.mkdir(parents=True, exist_ok=True)
    arr = np.asarray(terrain_meta["data"], dtype=terrain_meta["dtype"])
    transform = Affine(*terrain_meta["transform"])
    profile = {
        "driver": "GTiff",
        "height": terrain_meta["height"],
        "width": terrain_meta["width"],
        "count": 1,
        "dtype": terrain_meta["dtype"],
        "crs": terrain_meta["crs"],
        "transform": transform,
    }
    if terrain_meta.get("nodata") is not None:
        profile["nodata"] = terrain_meta["nodata"]
    with rasterio.open(terrain_tif, "w", **profile) as dst:
        dst.write(arr, 1)

    # 4. Seed weather.epw from cea/databases/weather/
    weather_dst = dest_scenario / "inputs" / "weather" / "weather.epw"
    weather_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(_DATABASES_DIR / "weather" / "Zug_inducity_2009.epw", weather_dst)

    # 5. Seed inputs/database/ from cea/databases/CH/
    db_dst = dest_scenario / "inputs" / "database"
    shutil.copytree(_DATABASES_DIR / "CH", db_dst)

    # 6. Generate inputs/building-properties/schedules/ from the CH database via archetypes_mapper
    from cea.datamanagement.archetypes_mapper import archetypes_mapper

    locator = InputLocator(str(dest_scenario))
    archetypes_mapper(
        locator=locator,
        update_architecture_dbf=False,
        update_air_conditioning_systems_dbf=False,
        update_indoor_comfort_dbf=False,
        update_internal_loads_dbf=False,
        update_supply_systems_dbf=False,
        update_schedule_operation_cea=True,
        list_buildings=locator.get_zone_building_names(),
    )


def _get_cached_template() -> Path:
    """Return a process-local materialized template scenario (built once per process)."""
    global _CACHED_TEMP_DIR, _CACHED_SCENARIO_PATH
    if _CACHED_SCENARIO_PATH is None or not _CACHED_SCENARIO_PATH.exists():
        temp_dir = tempfile.TemporaryDirectory(prefix="cea_ref_template_")
        scenario_path = Path(temp_dir.name) / "baseline"
        try:
            _build_template_scenario(scenario_path)
        except Exception:
            temp_dir.cleanup()
            raise
        atexit.register(temp_dir.cleanup)
        _CACHED_TEMP_DIR = temp_dir
        _CACHED_SCENARIO_PATH = scenario_path
    return _CACHED_SCENARIO_PATH


def materialize_reference_case(dest_scenario: str | os.PathLike, overwrite: bool = True) -> Path:
    """Copy the materialized v4 reference-case scenario into ``dest_scenario``."""
    dest = Path(dest_scenario)
    if dest.exists():
        if not overwrite:
            return dest
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(_get_cached_template(), dest)
    return dest


class ReferenceCaseLocator(InputLocator):
    """InputLocator backed by a fresh temporary copy of the plain-text v4 reference case."""

    def __init__(self):
        self.temp_directory = tempfile.TemporaryDirectory(prefix="cea_ref_case_")
        atexit.register(self.temp_directory.cleanup)

        self.project_path = os.path.join(self.temp_directory.name, "reference-case-open")
        reference_case = os.path.join(self.project_path, "baseline")
        materialize_reference_case(reference_case)

        super().__init__(scenario=reference_case)

    def get_default_weather(self):
        """The reference-case-open uses the Zug weather file."""
        return self.get_weather("Zug-inducity_1990_2010_TMY")


def write_synthetic_radiation(locator: InputLocator, date_range: pd.DatetimeIndex) -> None:
    """Write deterministic synthetic ``{building}_radiation.csv`` files for demand unit tests.

    Surface areas are derived from each building's actual geometry (``zone.shp``) and window-to-wall
    ratios (``envelope.csv``). Hourly irradiance follows a smooth deterministic diurnal and
    seasonal profile (0 at night, peaking around 0.6 kW/m2 on roofs at summer noon).
    """
    zone = gpd.read_file(locator.get_zone_geometry()).set_index("name")
    envelope = pd.read_csv(locator.get_building_architecture()).set_index("name")

    n_hours = len(date_range)
    hours = date_range.hour.to_numpy(dtype=float)
    doy = date_range.dayofyear.to_numpy(dtype=float)

    # Smooth seasonal factor in [0.35, 1.0], peaking near summer solstice (day ~172)
    seasonal = 0.675 + 0.325 * np.cos(2.0 * np.pi * (doy - 172.0) / 365.0)
    # Diurnal factor in [0.0, 1.0], daylight between 06:00 and 18:00
    diurnal = np.maximum(0.0, np.sin(np.pi * (hours - 6.0) / 12.0))
    # Slight east (morning) / west (afternoon) phase shift
    east_diurnal = np.maximum(0.0, np.sin(np.pi * (hours - 5.0) / 12.0))
    west_diurnal = np.maximum(0.0, np.sin(np.pi * (hours - 7.0) / 12.0))

    # Irradiance in kW/m2
    irr_roof = 0.65 * seasonal * diurnal
    irr_south = 0.45 * seasonal * diurnal
    irr_east = 0.35 * seasonal * east_diurnal
    irr_west = 0.35 * seasonal * west_diurnal
    irr_north = 0.12 * seasonal * diurnal

    dates_str = date_range.strftime("%Y-%m-%d %H:%M:%S")
    assert len(dates_str) == n_hours

    for building in locator.get_zone_building_names():
        geom = zone.loc[building, "geometry"]
        footprint_m2 = float(geom.area)
        perimeter_m = float(geom.length)
        height_ag = float(zone.loc[building, "height_ag"])
        wall_gross_per_dir = (perimeter_m * height_ag) / 4.0

        data: dict[str, object] = {"Date": dates_str}
        data["roofs_top_kW"] = np.round(irr_roof * footprint_m2, 2)
        data["roofs_top_m2"] = round(footprint_m2, 2)

        orientations = (
            ("east", irr_east),
            ("north", irr_north),
            ("south", irr_south),
            ("west", irr_west),
        )
        wall_areas = {}
        win_areas = {}
        for direction, irr in orientations:
            wwr = float(envelope.loc[building, f"wwr_{direction}"])
            win_area = wall_gross_per_dir * wwr
            wall_area = wall_gross_per_dir * (1.0 - wwr)
            wall_areas[direction] = wall_area
            win_areas[direction] = win_area
            data[f"walls_{direction}_kW"] = np.round(irr * wall_area, 2)
            data[f"walls_{direction}_m2"] = round(wall_area, 2)

        for direction, irr in orientations:
            win_area = win_areas[direction]
            data[f"windows_{direction}_kW"] = np.round(irr * win_area, 2)
            data[f"windows_{direction}_m2"] = round(win_area, 2)

        out_path = Path(locator.get_radiation_building(building))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(data).to_csv(out_path, index=False)
