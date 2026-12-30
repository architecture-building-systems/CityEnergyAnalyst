"""Programmatic end-to-end test for CEA-3 -> CEA-4 scenario and database migration.

Builds a minimal v3 scenario on disk inside ``tmp_path`` (shapefiles, DBFs, Excel workbooks,
and schedule CSVs generated in memory — zero binary fixtures committed to git), runs
``migrate_cea3_to_cea4`` and ``migrate_cea3_to_cea4_db``, and asserts the resulting v4 layout
and column renames.
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely.geometry import Polygon

from cea.datamanagement.format_helper.cea4_migrate import (
    COLUMNS_AIR_CONDITIONING_3,
    COLUMNS_ARCHITECTURE_3,
    COLUMNS_INDOOR_COMFORT_3,
    COLUMNS_INTERNAL_LOADS_3,
    COLUMNS_SUPPLY_SYSTEMS_3,
    COLUMNS_SURROUNDINGS_3,
    COLUMNS_TYPOLOGY_3,
    COLUMNS_ZONE_3,
    migrate_cea3_to_cea4,
)
from cea.datamanagement.format_helper.cea4_migrate_db import migrate_cea3_to_cea4_db
from cea.datamanagement.format_helper.cea4_verify_db import path_to_db_file_4
from cea.utilities.dbf import dataframe_to_dbf

CRS = "EPSG:32632"


def _write_schedule_csv(path: Path) -> None:
    """Write a minimal CEA-3 style building/archetype schedule CSV with metadata + 24x3 rows."""
    lines = [
        "METADATA,OFFICE",
        "MONTHLY_MULTIPLIER," + ",".join(["1.0"] * 12),
        "DAY,HOUR,OCCUPANCY,APPLIANCES,LIGHTING,WATER,HEATING,COOLING,PROCESSES,SERVERS,ELECTROMOBILITY",
    ]
    for day in ("WEEKDAY", "SATURDAY", "SUNDAY"):
        for hour in range(24):
            lines.append(f"{day},{hour},0.5,0.5,0.5,0.2,SETPOINT,SETPOINT,0.0,0.0,0.0")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_v3_excel(path: Path, sheets: dict[str, pd.DataFrame]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for sheet_name, df in sheets.items():
            df.to_excel(writer, sheet_name=sheet_name, index=False)


def build_v3_scenario(scenario: Path, void_deck_by_building: dict[str, int] | None = None) -> None:
    """Construct a minimal valid CEA-3 scenario under ``scenario``."""
    void_deck_by_building = void_deck_by_building or {}
    # 1. Building geometry shapefiles (v3 columns, uppercase Name)
    geom_dir = scenario / "inputs" / "building-geometry"
    geom_dir.mkdir(parents=True, exist_ok=True)

    zone = gpd.GeoDataFrame(
        [
            ("B1000", 1, 4, 3.0, 12.0),
            ("B1001", 0, 3, 0.0, 9.0),
            ("B1014", 0, 5, 0.0, 15.0),
        ],
        columns=COLUMNS_ZONE_3,
        geometry=[
            Polygon([(0, 0), (10, 0), (10, 10), (0, 10)]),
            Polygon([(20, 0), (30, 0), (30, 10), (20, 10)]),
            Polygon([(40, 0), (50, 0), (50, 10), (40, 10)]),
        ],
        crs=CRS,
    )
    zone.to_file(geom_dir / "zone.shp", driver="ESRI Shapefile")

    surroundings = gpd.GeoDataFrame(
        [("S1000", 9.0, 3)],
        columns=COLUMNS_SURROUNDINGS_3,
        geometry=[Polygon([(60, 0), (70, 0), (70, 10), (60, 10)])],
        crs=CRS,
    )
    surroundings.to_file(geom_dir / "surroundings.shp", driver="ESRI Shapefile")

    # 2. Building property DBFs (v3 schema)
    bp_dir = scenario / "inputs" / "building-properties"
    bp_dir.mkdir(parents=True, exist_ok=True)

    dataframe_to_dbf(
        pd.DataFrame(
            [
                ("B1000", 2000, "T1", "OFFICE", 1.0, "NONE", 0.0, "NONE", 0.0),
                ("B1001", 2010, "T1", "OFFICE", 1.0, "NONE", 0.0, "NONE", 0.0),
                ("B1014", 2010, "T1", "OFFICE", 1.0, "NONE", 0.0, "NONE", 0.0),
            ],
            columns=COLUMNS_TYPOLOGY_3,
        ),
        str(bp_dir / "typology.dbf"),
    )
    dataframe_to_dbf(
        pd.DataFrame(
            [
                ("B1000", "HVAC_COOLING_AS1", "HVAC_HEATING_AS1", "HVAC_HOTWATER_AS1", "HVAC_CONTROLLER_AS1",
                 "HVAC_VENTILATION_AS1", "01|01", "31|12", "01|05", "30|09"),
                ("B1001", "HVAC_COOLING_AS1", "HVAC_HEATING_AS1", "HVAC_HOTWATER_AS1", "HVAC_CONTROLLER_AS1",
                 "HVAC_VENTILATION_AS1", "01|01", "31|12", "01|05", "30|09"),
                ("B1014", "HVAC_COOLING_AS1", "HVAC_HEATING_AS1", "HVAC_HOTWATER_AS1", "HVAC_CONTROLLER_AS1",
                 "HVAC_VENTILATION_AS1", "01|01", "31|12", "01|05", "30|09"),
            ],
            columns=COLUMNS_AIR_CONDITIONING_3,
        ),
        str(bp_dir / "air_conditioning.dbf"),
    )
    dataframe_to_dbf(
        pd.DataFrame(
            [
                ("B1000", 0.9, 0.5, 0.9, 0.5, 0.2, 0.2, 0.2, 0.2,
                 "CONSTRUCTION_AS1", "TIGHTNESS_AS1", "FLOOR_AS1", "FLOOR_AS1", "FLOOR_AS1",
                 "ROOF_AS1", "WALL_AS1", "WINDOW_AS1", "SHADING_AS1", void_deck_by_building.get("B1000", 0)),
                ("B1001", 0.9, 0.0, 0.9, 0.5, 0.2, 0.2, 0.2, 0.2,
                 "CONSTRUCTION_AS1", "TIGHTNESS_AS1", "FLOOR_AS1", "FLOOR_AS1", "FLOOR_AS1",
                 "ROOF_AS1", "WALL_AS1", "WINDOW_AS1", "SHADING_AS1", void_deck_by_building.get("B1001", 0)),
                ("B1014", 0.9, 0.0, 0.9, 0.5, 0.2, 0.2, 0.2, 0.2,
                 "CONSTRUCTION_AS1", "TIGHTNESS_AS1", "FLOOR_AS1", "FLOOR_AS1", "FLOOR_AS1",
                 "ROOF_AS1", "WALL_AS1", "WINDOW_AS1", "SHADING_AS1", void_deck_by_building.get("B1014", 0)),
            ],
            columns=COLUMNS_ARCHITECTURE_3 + ["void_deck"],
        ),
        str(bp_dir / "architecture.dbf"),
    )
    dataframe_to_dbf(
        pd.DataFrame(
            [
                ("B1000", 24.0, 21.0, 28.0, 17.0, 10.0, 30.0, 70.0),
                ("B1001", 24.0, 21.0, 28.0, 17.0, 10.0, 30.0, 70.0),
                ("B1014", 24.0, 21.0, 28.0, 17.0, 10.0, 30.0, 70.0),
            ],
            columns=COLUMNS_INDOOR_COMFORT_3,
        ),
        str(bp_dir / "indoor_comfort.dbf"),
    )
    dataframe_to_dbf(
        pd.DataFrame(
            [
                ("B1000", 20.0, 70.0, 80.0, 5.0, 10.0, 0.0, 0.0, 0.0, 10.0, 20.0, 0.0, 0.0, 0.0),
                ("B1001", 20.0, 70.0, 80.0, 5.0, 10.0, 0.0, 0.0, 0.0, 10.0, 20.0, 0.0, 0.0, 0.0),
                ("B1014", 20.0, 70.0, 80.0, 5.0, 10.0, 0.0, 0.0, 0.0, 10.0, 20.0, 0.0, 0.0, 0.0),
            ],
            columns=COLUMNS_INTERNAL_LOADS_3,
        ),
        str(bp_dir / "internal_loads.dbf"),
    )
    dataframe_to_dbf(
        pd.DataFrame(
            [
                ("B1000", "SUPPLY_COOLING_AS1", "SUPPLY_HEATING_AS1", "SUPPLY_HOTWATER_AS1", "SUPPLY_ELECTRICITY_AS1"),
                ("B1001", "SUPPLY_COOLING_AS1", "SUPPLY_HEATING_AS1", "SUPPLY_HOTWATER_AS1", "SUPPLY_ELECTRICITY_AS1"),
                ("B1014", "SUPPLY_COOLING_AS1", "SUPPLY_HEATING_AS1", "SUPPLY_HOTWATER_AS1", "SUPPLY_ELECTRICITY_AS1"),
            ],
            columns=COLUMNS_SUPPLY_SYSTEMS_3,
        ),
        str(bp_dir / "supply_systems.dbf"),
    )

    # 3. Building schedules
    sched_dir = bp_dir / "schedules"
    _write_schedule_csv(sched_dir / "B1000.csv")
    _write_schedule_csv(sched_dir / "B1001.csv")
    _write_schedule_csv(sched_dir / "B1014.csv")

    # 4. v3 Excel technology databases under inputs/technology/
    tech_dir = scenario / "inputs" / "technology"
    _write_v3_excel(
        tech_dir / "archetypes" / "CONSTRUCTION_STANDARD.xlsx",
        {
            "STANDARD_DEFINITION": pd.DataFrame(
                [{"STANDARD": "T1", "YEAR_START": 1990, "YEAR_END": 2020, "Description": "Test"}]
            ),
            "ENVELOPE_ASSEMBLIES": pd.DataFrame(
                [{"STANDARD": "T1", "type_cons": "CONSTRUCTION_AS1", "Hs_ag": 0.9, "Hs_bg": 0.5}]
            ),
        },
    )
    _write_v3_excel(
        tech_dir / "archetypes" / "use_types" / "USE_TYPE_PROPERTIES.xlsx",
        {
            "INDOOR_COMFORT": pd.DataFrame([{"code": "OFFICE", "Tcs_set_C": 24.0}]),
            "INTERNAL_LOADS": pd.DataFrame([{"code": "OFFICE", "Occ_m2p": 20.0}]),
        },
    )
    _write_schedule_csv(tech_dir / "archetypes" / "use_types" / "OFFICE.csv")

    _write_v3_excel(
        tech_dir / "assemblies" / "ENVELOPE.xlsx",
        {
            "WALL": pd.DataFrame([{"code": "WALL_AS1", "Description": "Wall"}]),
            "ROOF": pd.DataFrame([{"code": "ROOF_AS1", "Description": "Roof"}]),
        },
    )
    _write_v3_excel(
        tech_dir / "assemblies" / "HVAC.xlsx",
        {
            "HEATING": pd.DataFrame([{"code": "HVAC_HEATING_AS1", "Description": "Heating"}]),
        },
    )
    _write_v3_excel(
        tech_dir / "assemblies" / "SUPPLY.xlsx",
        {
            "HEATING": pd.DataFrame([{"code": "SUPPLY_HEATING_AS1", "Description": "Supply"}]),
            "HOT_WATER": pd.DataFrame([{"code": "SUPPLY_HOTWATER_AS1", "Description": "DHW"}]),
        },
    )
    _write_v3_excel(
        tech_dir / "components" / "CONVERSION.xlsx",
        {
            "BOILERS": pd.DataFrame([{"code": "B1", "Description": "Boiler"}]),
        },
    )
    _write_v3_excel(
        tech_dir / "components" / "DISTRIBUTION.xlsx",
        {
            "THERMAL_GRID": pd.DataFrame([{"code": "TG1", "Pipe_DN": 100}]),
        },
    )
    _write_v3_excel(
        tech_dir / "components" / "FEEDSTOCKS.xlsx",
        {
            "ENERGY_CARRIERS": pd.DataFrame([{"code": "GRID", "Description": "Grid"}]),
            "GRID": pd.DataFrame([{"HOUR": 1, "cost_and_ghg_tab": "GRID"}]),
        },
    )


def test_migrate_cea3_to_cea4_scenario_and_db(tmp_path):
    scenario = tmp_path / "baseline"
    build_v3_scenario(scenario)

    migrate_cea3_to_cea4(str(scenario))
    migrate_cea3_to_cea4_db(str(scenario))

    # zone.shp migrated to lowercase 'name' with typology merged and typology.dbf removed
    zone = gpd.read_file(scenario / "inputs" / "building-geometry" / "zone.shp")
    assert "name" in zone.columns
    assert "Name" not in zone.columns
    for col in ("year", "const_type", "use_type1", "use_type1r"):
        assert col in zone.columns
    assert not (scenario / "inputs" / "building-properties" / "typology.dbf").exists()

    # surroundings.shp migrated to lowercase 'name'
    surroundings = gpd.read_file(scenario / "inputs" / "building-geometry" / "surroundings.shp")
    assert "name" in surroundings.columns

    # building-properties migrated from .dbf to v4 .csv files with renamed headers
    bp_dir = scenario / "inputs" / "building-properties"
    for filename in ("envelope.csv", "hvac.csv", "supply.csv", "indoor_comfort.csv", "internal_loads.csv"):
        assert (bp_dir / filename).is_file(), f"Missing migrated {filename}"

    envelope = pd.read_csv(bp_dir / "envelope.csv").set_index("name")
    assert "occupied_bg" in envelope.columns
    assert "Hs" in envelope.columns
    assert "type_mass" in envelope.columns
    assert bool(envelope.loc["B1000", "occupied_bg"]) is True
    assert bool(envelope.loc["B1001", "occupied_bg"]) is False

    hvac = pd.read_csv(bp_dir / "hvac.csv")
    assert "hvac_type_hs" in hvac.columns
    supply = pd.read_csv(bp_dir / "supply.csv")
    assert "supply_type_hs" in supply.columns

    # monthly multipliers extracted from schedule CSVs
    assert (bp_dir / "schedules" / "MONTHLY_MULTIPLIERS.csv").is_file()

    # databases migrated from Excel to v4 CSV hierarchy
    ct_path = Path(path_to_db_file_4(str(scenario), "CONSTRUCTION_TYPES"))
    assert ct_path.is_file()
    ct_df = pd.read_csv(ct_path)
    assert "const_type" in ct_df.columns
    assert "occupied_bg" in ct_df.columns
    assert "Hs" in ct_df.columns

    ut_path = Path(path_to_db_file_4(str(scenario), "USE_TYPES"))
    assert ut_path.is_file()
    assert "use_type" in pd.read_csv(ut_path).columns

    assert Path(path_to_db_file_4(str(scenario), "ENVELOPE"), "ENVELOPE_WALL.csv").is_file()
    assert Path(path_to_db_file_4(str(scenario), "HVAC"), "HVAC_HEATING.csv").is_file()
    assert Path(path_to_db_file_4(str(scenario), "SUPPLY"), "SUPPLY_HEATING.csv").is_file()
    assert Path(path_to_db_file_4(str(scenario), "CONVERSION"), "BOILERS.csv").is_file()
    assert Path(path_to_db_file_4(str(scenario), "DISTRIBUTION"), "THERMAL_GRID.csv").is_file()
    assert Path(path_to_db_file_4(str(scenario), "FEEDSTOCKS"), "ENERGY_CARRIERS.csv").is_file()
    assert Path(path_to_db_file_4(str(scenario), "FEEDSTOCKS_LIBRARY"), "GRID.csv").is_file()
