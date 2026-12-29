"""Golden-output snapshot tests for ``cea.import_export.result_summary``.

Covers every summary feature, all five time periods, district and per-building
outputs, ``bool_use_acronym`` True/False, plot mode, all four what-if exporters,
``map_metrics_*`` round-trips, ``get_results_path``, and metric selectors.

Metric names and CSV contents are an output contract read by ``c_plotter.py``
and by users; refactors to ``result_summary.py`` must keep these goldens intact.

Regenerate intentionally only with:
    UPDATE_GOLDEN=1 env HOME=/tmp pixi run --no-install pytest cea/tests/test_result_summary_golden.py
"""
import json
import os
import re
from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely.geometry import box

import cea.config
import cea.import_export.result_summary as rs
from cea.inputlocator import InputLocator

GOLDEN_PATH = Path(__file__).parent / "fixtures" / "result_summary_golden.json"
ALL_PERIODS = ["hourly", "daily", "monthly", "seasonally", "annually"]
PLOT_FEATURES = [
    "demand",
    "solar_irradiation",
    "pv",
    "pvt",
    "sc",
    "dh",
    "dc",
    "operational_emissions",
    "lifecycle_emissions",
    "heat_rejection",
]
# 72 hours crossing month (Feb -> Mar) and season (Winter -> Spring) boundaries.
DATES = pd.date_range("2022-02-28 00:00:00", periods=72, freq="h")
DATE_STRS = DATES.strftime("%Y-%m-%d %H:%M:%S").tolist()
BUILDINGS = ["B1000", "B1001"]
NETWORK = "net1"
WHATIF = "w1"


def _write_csv(path, df):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    df.to_csv(path, index=False)


def _build_synthetic_scenario(root: Path) -> InputLocator:
    locator = InputLocator(str(root))

    # Zone geometry in EPSG:2056: 100 m2 and 200 m2 footprints.
    zone = gpd.GeoDataFrame(
        {
            "name": BUILDINGS,
            "floors_ag": [2, 3],
            "floors_bg": [0, 1],
            "height_ag": [6.0, 9.0],
            "height_bg": [0.0, 3.0],
            "void_deck": [0, 0],
            "year": [1990, 2010],
            "const_type": ["T1", "T2"],
            "use_type1": ["MULTI_RES", "OFFICE"],
            "use_type1r": [1.0, 0.7],
            "use_type2": ["NONE", "RETAIL"],
            "use_type2r": [0.0, 0.3],
            "use_type3": ["NONE", "NONE"],
            "use_type3r": [0.0, 0.0],
        },
        geometry=[box(2680000, 1248000, 2680010, 1248010), box(2680020, 1248000, 2680040, 1248010)],
        crs="EPSG:2056",
    )
    os.makedirs(os.path.dirname(locator.get_zone_geometry()), exist_ok=True)
    zone.to_file(locator.get_zone_geometry())

    _write_csv(
        locator.get_building_architecture(),
        pd.DataFrame({
            "name": BUILDINGS,
            "const_type": ["T1", "T2"],
            "Hs": [1.0, 0.8],
            "Ns": [1.0, 0.9],
            "Es": [1.0, 1.0],
            "occupied_bg": [0, 1],
        }),
    )

    # Databases needed by build_emission_context, filter_buildings, and what-if final-energy.
    _write_csv(
        locator.get_db4_components_conversion_conversion_technology_csv("PHOTOVOLTAIC_PANELS"),
        pd.DataFrame({"code": ["PV1", "PV2"]}),  # only PV1 has results on disk
    )
    _write_csv(
        locator.get_database_archetypes_construction_type(),
        pd.DataFrame({"const_type": ["T1", "T2"]}),
    )
    _write_csv(
        locator.get_database_archetypes_use_type(),
        pd.DataFrame({"use_type": ["MULTI_RES", "OFFICE", "RETAIL"]}),
    )
    _write_csv(
        locator.get_database_components_feedstocks_energy_carriers(),
        pd.DataFrame({
            "code": ["GRID", "NATURALGAS"],
            "feedstock_file": ["GRID", "NATURALGAS"],
            "type": ["electric", "combustible"],
        }),
    )
    for carrier in ("GRID", "NATURALGAS"):
        _write_csv(
            os.path.join(locator.get_db4_components_feedstocks_library_folder(), f"{carrier}.csv"),
            pd.DataFrame({"code": [carrier]}),
        )

    for idx, b in enumerate(BUILDINGS, start=1):
        scale = float(idx)
        # Demand
        _write_csv(
            locator.get_demand_results_file(b),
            pd.DataFrame({
                "date": DATE_STRS,
                "E_sys_kWh": [2.0 * scale] * 72,
                "QC_sys_kWh": [1.0 * scale] * 72,
                "Qcs_sys_kWh": [0.8 * scale] * 72,
                "QH_sys_kWh": [3.0 * scale] * 72,
                "Qhs_sys_kWh": [2.0 * scale] * 72,
                "Qww_sys_kWh": [1.0 * scale] * 72,
            }),
        )
        # Solar irradiation
        _write_csv(
            locator.get_radiation_building(b),
            pd.DataFrame({
                "Date": DATE_STRS,
                "roofs_top_kW": [10.0 * scale] * 72,
                "windows_north_kW": [1.0 * scale] * 72,
                "walls_north_kW": [2.0 * scale] * 72,
                "windows_south_kW": [3.0 * scale] * 72,
                "walls_south_kW": [4.0 * scale] * 72,
                "windows_east_kW": [1.5 * scale] * 72,
                "walls_east_kW": [2.5 * scale] * 72,
                "windows_west_kW": [1.2 * scale] * 72,
                "walls_west_kW": [2.2 * scale] * 72,
            }),
        )
        # PV (PV1 only; PV2 intentionally absent)
        _write_csv(
            locator.PV_results(b, "PV1"),
            pd.DataFrame({
                "Date": DATE_STRS,
                "area_PV_m2": [10.0 * scale] * 72,
                "E_PV_gen_kWh": [5.0 * scale] * 72,
                "PV_roofs_top_m2": [6.0 * scale] * 72,
                "PV_roofs_top_E_kWh": [3.0 * scale] * 72,
                "PV_walls_north_m2": [1.0 * scale] * 72,
                "PV_walls_north_E_kWh": [0.5 * scale] * 72,
                "PV_walls_south_m2": [1.0 * scale] * 72,
                "PV_walls_south_E_kWh": [0.5 * scale] * 72,
                "PV_walls_east_m2": [1.0 * scale] * 72,
                "PV_walls_east_E_kWh": [0.5 * scale] * 72,
                "PV_walls_west_m2": [1.0 * scale] * 72,
                "PV_walls_west_E_kWh": [0.5 * scale] * 72,
            }),
        )
        # PVT_ET and PVT_FP (PV1 only)
        for sc_type in ("ET", "FP"):
            _write_csv(
                locator.PVT_results(b, "PV1", sc_type),
                pd.DataFrame({
                    "Date": DATE_STRS,
                    "area_PVT_m2": [8.0 * scale] * 72,
                    "E_PVT_gen_kWh": [2.0 * scale] * 72,
                    "Q_PVT_gen_kWh": [4.0 * scale] * 72,
                    f"PVT_{sc_type}_roofs_top_m2": [4.0 * scale] * 72,
                    f"PVT_{sc_type}_roofs_top_E_kWh": [1.0 * scale] * 72,
                    f"PVT_{sc_type}_roofs_top_Q_kWh": [2.0 * scale] * 72,
                    f"PVT_{sc_type}_walls_north_m2": [1.0 * scale] * 72,
                    f"PVT_{sc_type}_walls_north_E_kWh": [0.25 * scale] * 72,
                    f"PVT_{sc_type}_walls_north_Q_kWh": [0.5 * scale] * 72,
                    f"PVT_{sc_type}_walls_south_m2": [1.0 * scale] * 72,
                    f"PVT_{sc_type}_walls_south_E_kWh": [0.25 * scale] * 72,
                    f"PVT_{sc_type}_walls_south_Q_kWh": [0.5 * scale] * 72,
                    f"PVT_{sc_type}_walls_east_m2": [1.0 * scale] * 72,
                    f"PVT_{sc_type}_walls_east_E_kWh": [0.25 * scale] * 72,
                    f"PVT_{sc_type}_walls_east_Q_kWh": [0.5 * scale] * 72,
                    f"PVT_{sc_type}_walls_west_m2": [1.0 * scale] * 72,
                    f"PVT_{sc_type}_walls_west_E_kWh": [0.25 * scale] * 72,
                    f"PVT_{sc_type}_walls_west_Q_kWh": [0.5 * scale] * 72,
                }),
            )
        # SC_ET and SC_FP
        for sc_type, total_col in (("ET", "Q_SC_gen_kWh"), ("FP", "Q_FP_gen_kWh")):
            _write_csv(
                locator.SC_results(b, sc_type),
                pd.DataFrame({
                    "Date": DATE_STRS,
                    "area_SC_m2": [6.0 * scale] * 72,
                    total_col: [3.0 * scale] * 72,
                    f"SC_{sc_type}_roofs_top_m2": [2.0 * scale] * 72,
                    f"SC_{sc_type}_roofs_top_Q_kWh": [1.0 * scale] * 72,
                    f"SC_{sc_type}_walls_north_m2": [1.0 * scale] * 72,
                    f"SC_{sc_type}_walls_north_Q_kWh": [0.5 * scale] * 72,
                    f"SC_{sc_type}_walls_south_m2": [1.0 * scale] * 72,
                    f"SC_{sc_type}_walls_south_Q_kWh": [0.5 * scale] * 72,
                    f"SC_{sc_type}_walls_east_m2": [1.0 * scale] * 72,
                    f"SC_{sc_type}_walls_east_Q_kWh": [0.5 * scale] * 72,
                    f"SC_{sc_type}_walls_west_m2": [1.0 * scale] * 72,
                    f"SC_{sc_type}_walls_west_Q_kWh": [0.5 * scale] * 72,
                }),
            )
        # Operational emissions
        _write_csv(
            locator.get_lca_operational_hourly_building(b),
            pd.DataFrame({
                "date": DATE_STRS,
                "Qhs_sys_NATURALGAS_kgCO2e": [0.5 * scale] * 72,
                "E_sys_GRID_kgCO2e": [0.3 * scale] * 72,
                "Qhs_sys_kgCO2e": [0.5 * scale] * 72,
                "E_sys_kgCO2e": [0.3 * scale] * 72,
                "NATURALGAS_kgCO2e": [0.5 * scale] * 72,
                "GRID_kgCO2e": [0.3 * scale] * 72,
            }),
        )
        # Lifecycle emissions (timeline)
        _write_csv(
            locator.get_lca_timeline_building(b),
            pd.DataFrame({
                "period": ["Y_2022", "Y_2023"],
                "name": [b, b],
                "operation_Qhs_sys_kgCO2e": [10.0 * scale, 11.0 * scale],
                "operation_E_sys_kgCO2e": [5.0 * scale, 5.5 * scale],
            }),
        )
        # Heat rejection (buildings)
        _write_csv(
            locator.get_heat_rejection_hourly_building(b),
            pd.DataFrame({"date": DATE_STRS, "heat_rejection_kW": [1.5 * scale] * 72}),
        )

    # Heat rejection includes a plant entity P1 (both default and network-scoped paths).
    for net in (None, NETWORK):
        _write_csv(
            locator.get_heat_rejection_buildings(network_name=net),
            pd.DataFrame({"name": BUILDINGS + ["P1"], "type": ["building", "building", "plant"]}),
        )
        for entity, val in ((BUILDINGS[0], 1.5), (BUILDINGS[1], 3.0), ("P1", 4.0)):
            _write_csv(
                locator.get_heat_rejection_hourly_building(entity, network_name=net),
                pd.DataFrame({"date": DATE_STRS, "heat_rejection_kW": [val] * 72}),
            )

    # DH and DC thermal networks (net1).
    for nt, mult in (("DH", 1.0), ("DC", 0.5)):
        _write_csv(
            locator.get_thermal_network_plant_heat_requirement_file(nt, NETWORK),
            pd.DataFrame({"date": DATE_STRS, "thermal_load_kW": [10.0 * mult] * 72}),
        )
        _write_csv(
            locator.get_network_energy_pumping_requirements_file(nt, NETWORK),
            pd.DataFrame({"date": DATE_STRS, "pressure_loss_total_kW": [1.0 * mult] * 72}),
        )

    # What-if w1: final-energy, emissions, heat-rejection, costs.
    _write_csv(
        locator.get_final_energy_buildings_file(WHATIF),
        pd.DataFrame({
            "name": BUILDINGS,
            "type": ["building", "building"],
            "case_description": ["Building", "Building"],
            "GFA_m2": [200.0, 800.0],
            "GRID_MWh": [1.0, 2.0],
            "NATURALGAS_MWh": [3.0, 4.0],
        }),
    )
    _write_csv(
        locator.get_final_energy_file(WHATIF),
        pd.DataFrame({
            "date": DATE_STRS,
            "GRID_kWh": [5.0] * 72,
            "PV_kWh": [2.0 if i % 2 == 0 else 0.0 for i in range(72)],
            "NATURALGAS_kWh": [6.0] * 72,
            "TOTAL_kWh": [11.0] * 72,
        }),
    )
    for idx, b in enumerate(BUILDINGS, start=1):
        _write_csv(
            locator.get_final_energy_building_file(b, WHATIF),
            pd.DataFrame({
                "date": DATE_STRS,
                "E_sys_GRID_kWh": [2.0 * idx] * 72,
                "Qhs_sys_NATURALGAS_kWh": [3.0 * idx] * 72,
                "PV_roof_kWh": [1.0 * idx if i % 2 == 0 else 0.0 for i in range(72)],
            }),
        )

    _write_csv(
        locator.get_emissions_whatif_buildings_file(WHATIF),
        pd.DataFrame({
            "name": BUILDINGS,
            "type": ["building", "building"],
            "case_description": ["Building", "Building"],
            "GFA_m2": [200.0, 800.0],
            "total_kgCO2e": [100.0, 200.0],
        }),
    )
    _write_csv(
        locator.get_emissions_whatif_timeline_file(WHATIF),
        pd.DataFrame({
            "period": ["Y_2022", "Y_2023"],
            "operation_Qhs_sys_kgCO2e": [10.0, 12.0],
        }),
    )
    for idx, b in enumerate(BUILDINGS, start=1):
        _write_csv(
            locator.get_emissions_whatif_building_file(b, WHATIF),
            pd.DataFrame({
                "date": DATE_STRS,
                "Qhs_sys_NATURALGAS_kgCO2e": [0.5 * idx] * 72,
                "E_sys_GRID_kgCO2e": [0.2 * idx] * 72,
            }),
        )

    _write_csv(
        locator.get_heat_rejection_whatif_buildings_file(WHATIF),
        pd.DataFrame({
            "name": BUILDINGS,
            "type": ["building", "building"],
            "case_description": ["Building", "Building"],
            "GFA_m2": [200.0, 800.0],
            "heat_rejection_annual_MWh": [5.0, 8.0],
        }),
    )
    for idx, b in enumerate(BUILDINGS, start=1):
        _write_csv(
            locator.get_heat_rejection_whatif_building_file(b, WHATIF),
            pd.DataFrame({"date": DATE_STRS, "heat_rejection_kW": [1.0 * idx] * 72}),
        )

    _write_csv(
        locator.get_costs_whatif_buildings_file(WHATIF),
        pd.DataFrame({
            "name": BUILDINGS,
            "type": ["building", "building"],
            "CAPEX_USD": [1000.0, 2000.0],
            "OPEX_USD": [100.0, 200.0],
        }),
    )
    _write_csv(
        locator.get_costs_whatif_components_file(WHATIF),
        pd.DataFrame({
            "name": BUILDINGS,
            "component": ["BO1", "HP1"],
            "CAPEX_USD": [1000.0, 2000.0],
        }),
    )

    return locator


def _make_config(locator: InputLocator) -> cea.config.Configuration:
    config = cea.config.Configuration(cea.config.DEFAULT_CONFIG)
    config.scenario = locator.scenario
    config.result_summary.folder_name_to_save_exported_results = "golden"
    config.result_summary.building_energy_demand = True
    config.result_summary.solar_irradiation = True
    config.result_summary.solar_energy_potentials = True
    config.result_summary.network_name = [NETWORK]
    config.result_summary.what_if_name = [WHATIF]
    config.result_summary.aggregate_by_building = True
    config.result_summary.aggregate_by_time_period = ALL_PERIODS
    config.result_summary.include_advanced_analytics = True
    config.result_summary.use_conditioned_floor_area_for_normalisation = False
    config.plots_building_filter.buildings = []
    config.plots_building_filter.filter_buildings_by_year_start = 0
    config.plots_building_filter.filter_buildings_by_year_end = 9999
    config.plots_building_filter.filter_buildings_by_construction_type = []
    config.plots_building_filter.filter_buildings_by_use_type = []
    config.plots_building_filter.min_ratio_as_main_use = 0.0
    config.plots_include_plants_buildings.include = ["buildings", "plants"]
    return config


def _collect_csvs(folder: str) -> dict[str, str]:
    out = {}
    base = Path(folder)
    for path in sorted(base.rglob("*.csv")):
        rel = path.relative_to(base).as_posix()
        # Normalize volatile folder timestamps if any slipped into a filename.
        rel = re.sub(r"\d{8}-\d{6}", "TIMESTAMP", rel)
        out[rel] = path.read_text(encoding="utf-8")
    return out


def _capture_snapshot(root: Path) -> dict:
    locator = _build_synthetic_scenario(root)
    config = _make_config(locator)
    # get_db4_components_feedstocks_all preserves unsorted os.listdir() order, which varies by OS.
    orig_feedstocks_all = locator.get_db4_components_feedstocks_all
    locator.get_db4_components_feedstocks_all = lambda: dict(sorted(orig_feedstocks_all().items()))
    rs.get_emission_context(locator)

    # Non-plot summaries for both acronym modes (distinct folders to avoid same-second collision).
    config.result_summary.folder_name_to_save_exported_results = "golden_true"
    summary_acronym_true = rs.process_building_summary(
        config, locator, 0, 8760, [], 0, 9999, [], [], 0.0,
        bool_use_acronym=True,
        bool_aggregate_by_building=True,
        bool_include_advanced_analytics=True,
        list_selected_time_period=ALL_PERIODS,
        bool_use_conditioned_floor_area_for_normalisation=False,
        plot=False,
    )
    config.result_summary.folder_name_to_save_exported_results = "golden_false"
    summary_acronym_false = rs.process_building_summary(
        config, locator, 0, 8760, [], 0, 9999, [], [], 0.0,
        bool_use_acronym=False,
        bool_aggregate_by_building=True,
        bool_include_advanced_analytics=True,
        list_selected_time_period=ALL_PERIODS,
        bool_use_conditioned_floor_area_for_normalisation=False,
        plot=False,
    )

    # Plot mode summary.
    plot_summary = rs.process_building_summary(
        config, locator, 0, 8760, [], 0, 9999, [], [], 0.0,
        bool_use_acronym=True,
        bool_aggregate_by_building=True,
        bool_include_advanced_analytics=True,
        list_selected_time_period=ALL_PERIODS,
        bool_use_conditioned_floor_area_for_normalisation=False,
        plot=True,
        list_cea_feature_to_plot=PLOT_FEATURES,
    )

    # Contract snapshots for maps, paths, and selectors.
    all_features = list(rs.dict_plot_metrics_cea_feature.keys())
    features_to_metrics = {
        f: rs.map_metrics_cea_features([f], direction="features_to_metrics")
        for f in all_features
    }
    metrics_to_features = {
        f: rs.map_metrics_cea_features(ms, direction="metrics_to_features")
        for f, ms in features_to_metrics.items()
    }
    dup_cea_cols = ["area_PVT_m2", "area_SC_m2", "thermal_load_kW", "pressure_loss_total_kW"]
    metrics_to_columns = {
        f: rs.map_metrics_and_cea_columns(ms, direction="metrics_to_columns")
        for f, ms in features_to_metrics.items()
    }
    columns_to_metrics_dups = {
        col: rs.map_metrics_and_cea_columns([col], direction="columns_to_metrics")
        for col in dup_cea_cols
    }

    def _rel(item):
        if isinstance(item, list):
            return [_rel(x) for x in item]
        return os.path.relpath(item, locator.scenario).replace("\\", "/")

    results_paths = {}
    for f in all_features:
        paths, appendix = rs.get_results_path(locator, f, BUILDINGS, network_name=NETWORK)
        results_paths[f] = {"paths": _rel(paths), "appendix": appendix}

    selectors = {
        "with_date": rs.get_list_list_metrics_with_date(config, locator, BUILDINGS),
        "building": rs.get_list_list_metrics_building(config, locator, BUILDINGS),
        "network": [[net, cols] for net, cols in rs.get_network_metric_lists(config)],
        "with_date_plot": rs.get_list_list_metrics_with_date_plot(PLOT_FEATURES),
        "without_date_plot": rs.get_list_list_metrics_without_date_plot(PLOT_FEATURES),
        "building_plot": rs.get_list_list_metrics_building_plot(PLOT_FEATURES),
    }

    return {
        "dict_plot_metrics_cea_feature": rs.dict_plot_metrics_cea_feature,
        "features_to_metrics": features_to_metrics,
        "metrics_to_features": metrics_to_features,
        "metrics_to_columns": metrics_to_columns,
        "columns_to_metrics_dups": columns_to_metrics_dups,
        "results_paths": results_paths,
        "selectors": selectors,
        "errors": {
            "summary_acronym_true": summary_acronym_true["errors"],
            "summary_acronym_false": summary_acronym_false["errors"],
            "plot_summary": plot_summary["errors"],
        },
        "csvs": {
            "summary_acronym_true": _collect_csvs(summary_acronym_true["summary_folder"]),
            "summary_acronym_false": _collect_csvs(summary_acronym_false["summary_folder"]),
            "plot_summary": _collect_csvs(plot_summary["summary_folder"]),
        },
    }


def test_result_summary_golden_outputs(tmp_path):
    actual = _capture_snapshot(tmp_path)
    if os.environ.get("UPDATE_GOLDEN") == "1":
        GOLDEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN_PATH.write_text(json.dumps(actual, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    expected = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    assert actual["dict_plot_metrics_cea_feature"] == expected["dict_plot_metrics_cea_feature"]
    assert actual["features_to_metrics"] == expected["features_to_metrics"]
    assert actual["metrics_to_features"] == expected["metrics_to_features"]
    assert actual["metrics_to_columns"] == expected["metrics_to_columns"]
    assert actual["columns_to_metrics_dups"] == expected["columns_to_metrics_dups"]
    assert actual["results_paths"] == expected["results_paths"]
    assert actual["selectors"] == expected["selectors"]
    assert actual["errors"] == expected["errors"]
    assert actual["csvs"] == expected["csvs"]
