# Final Energy Module

Upstream producer for `costs/`, `heat/`, and `lca/` (shared what-if I/O contract).

> **Legacy pattern — do not imitate**: the `{whatif_name}` sub-scenario folder, `overwrite-supply-settings` dual mode, `WhatIfName*Parameter` discovery, and `shutil.rmtree` cleanup in `main.py` are legacy exceptions in core CEA; do not replicate this pattern in new modules (see `docs/developer/core-vs-dashboard-architecture.md`).

## Entry Points & Layout

- `main.py::main(config)` — validates inputs, wipes `outputs/data/analysis/{whatif_name}/` before running (and cleans up on failure), writes shared `configuration.yml` via `InputLocator.write_analysis_configuration` (`configuration.json` is legacy read-only fallback via `read_analysis_configuration`), and runs buildings + plants.
- `calculation.py` — `calculate_building_final_energy`, `calculate_plant_final_energy`, `load_supply_configuration`, `validate_district_assembly_consistency(building_configs, locator)`, `aggregate_buildings_summary`, `create_hourly_timeseries_aggregation`.
- `supply_validation.py` — `validate_supply_consistency` dispatches `validate_standalone_mode`, `validate_network_mode`, `validate_whatif_params`, `validate_dh_consistency`, `validate_dc_consistency`, `validate_component_levels_match`, `validate_plant_temperature_vs_network_results`, `validate_booster_configuration`, `validate_booster_temperature_compatibility`, and `validate_no_orphaned_district_buildings(..., locator=...)`.

```text
outputs/data/analysis/{whatif_name}/
├── configuration.yml
└── final-energy/
    ├── final_energy.csv            # 8760-row district hourly aggregate
    ├── final_energy_buildings.csv  # Annual summary (1 row per building/plant)
    ├── B####.csv                   # Building hourly flows (8760 rows)
    └── {plant_name}.csv            # Plant hourly flows (merged across DH+DC per plant_name)
```

## Production vs What-If Mode

- **Production mode**: reads building assemblies from `supply.csv` (`BUILDING` or `DISTRICT`).
- **What-if mode**: uses 6 single-choice parameters (`supply_type_{hs,dhw,cs}_{building,district}` — no scale suffix to strip), reads network connectivity from `connectivity.yml` (fallback `connectivity.json`), skips zero-demand services, and fails fast on missing parameters (no silent fallback).
- **No `SupplySystem` / part-load curves**: efficiencies are constant from `COMPONENTS/CONVERSION/*.csv` via `cea.technologies.components.load_component_info` (column-driven; note `calculation.py` still checks `tertiary_component.startswith('CT')` for cooling towers).

## District, Plant & Auxiliary Accounting

- **District totals**: always read from `final_energy.csv` (`TOTAL_kWh`), never `Σ TOTAL_MWh` across `final_energy_buildings.csv` (which double-counts DH/DC bought by buildings and fuel burned at plants). `plant_supplied_types` omits building DH/DC from `TOTAL_kWh` only when every plant of that network type has results.
- **Plant config**: `derive_plant_config()` extracts config from connected buildings' `DISTRICT` assemblies and returns `None` when none match (direct callers must check for `None`); `calculate_plant_final_energy()` raises `ValueError` later if `plant_config` is absent (no hardcoded defaults). One physical plant requires matching `hs`/`dhw` component levels across connected buildings. Plant pumping reads `pumping_df['pressure_loss_total_kW']`.
- **`HYDRAULIC_PUMPS` (`PU*`)**: cost-only (`1:1` pumping electricity from `pressure_loss_total_kW`).
- **Cooling towers (`CT*`)**: fan electricity (`heat_rejected * aux_power`) is aggregated into `Qcs_sys_{carrier}_kWh` at building level and written as `plant_tertiary_{NT}_{carrier}_kWh` at plant level.
- **Boosters**: read `Qhs_booster_W` / `Qww_booster_W` from substation files and divide by booster efficiency.
- **Carrier classification**: `classify_carrier_column` is the single source of truth for summaries: `<service>_(sys|booster)_<CARRIER>_kWh` is consumption, `PV_{facade}_kWh` / `PVT_*_E/_Q` / `SC_*` are generation, and `*_radiation_kWh`, `*_dumped_kWh`, and booster heat demand (`Qhs_booster_kWh`) are excluded. `TOTAL` sums consumption only. Update `classify_carrier_column` and `cea/tests/test_final_energy_carrier_columns.py` when adding column patterns.
- **PV analytics**: `pv_analytics.py` (`calc_pv_analytics_by_period`, `district_pv_series`) is the single source of truth for PV self-consumption and self-sufficiency; do not re-implement elsewhere.

## SC-Primary DHW Dispatch (`solar_dhw.py`)

- **Per-surface aggregation**: always sum per-surface `SC_{type}_{surface}_{Q_kWh,m2}` via `solar_dhw.aggregate_sc_thermal_per_surface` (shared by dispatch and `energy_sankey.py`). File-wide `Q_SC_gen_kWh` / `area_SC_m2` in `potentials/solar/SC/` aggregate *all* simulated surfaces and inflate non-uniform configurations.
- **Emission & carrier semantics**: when `hot_water.type == 'SC'`, `calculation.py` drops per-facade `SC_*_kWh` columns from `B####.csv` to prevent double-counting in emissions (while keeping `PVT_*_Q_kWh`, since PVT cannot be DHW primary). Dispatch writes **net-delivered** `Qww_sys_SOLAR_kWh` (unlike gross fuel columns — see GitHub issue #4166), diagnostic `Qww_sys_SOLAR_dumped_kWh` (above `T_MAX_C = 105 °C`), and adds pump parasitic electricity to `E_sys_GRID_kWh`. District `final_energy.csv` also persists `SOLAR_DHW_kWh` (sum of `Qww_sys_SOLAR_kWh` across buildings) for the solar DHW fraction KPI without mixing in PVT or non-DHW SC generation.
- **Diagnostic exclusion**: `Qww_sys_SOLAR_dumped_kWh` is not a delivered carrier — exclude `*_dumped_kWh` in any pipeline scanning `Qww_sys_*_kWh`.
- **Tank sizing**: `TANK_CAPACITY_L_PER_M2 = 50` scales tank volume with SC aperture, so extreme SC oversizing shows up as high standing losses (note that `Q_SC_gen - Qww_sys_SOLAR_kWh - Qww_sys_SOLAR_dumped_kWh` reflects both standing losses and the change in stored tank energy whenever final and initial tank states differ, including in annual totals).
