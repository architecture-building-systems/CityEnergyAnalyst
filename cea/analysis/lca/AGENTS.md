# Life-Cycle Assessment (LCA / Emissions)

Shared what-if I/O (`configuration.yml`, `final_energy_buildings.csv`, `B####.csv`, plant CSVs) is documented in `../final_energy/AGENTS.md`.

## Key Files

- `emission_time_dependent.py` — `calculate_emissions_for_whatif(whatif_name, config)` (what-if path) and legacy `total_yearly(config)`
- `emission_timeline.py` — `BuildingYearlyEmissionTimeline` (alias `BuildingEmissionTimeline` in `emission_time_dependent.py`)
- `hourly_operational_emission.py` — `OperationalHourlyTimeline` (legacy path) and `_tech_name_mapping`
- `component_lca.py` — `service_life_for_component`, `embodied_factor_for_component`

## EN 15978 & Embodied Accounting Invariants

See `docs/developer/lca-standard-coverage.md` for EN 15978 module boundaries, `demolition` = C2–C4, and RICS B2/B3 rationale.

- **Biogenic carbon**: already negative in `MATERIALS.csv` and envelope assemblies — log as-is, never negate (see `cea/databases/AGENTS.md`).
- **Maintenance (B2) & repair (B3)**: proportions of `production` (`DEFAULT_MAINTENANCE_FRACTION = 0.01`, `DEFAULT_REPAIR_FRACTION = 0.10`, set `0` to disable) logged once per installed replacement generation on each component's replacement cycle, not annually.
- **Technical systems (MEP)**: replacement uses each `{hs, cs, dhw}` primary component's `LT_yr` (`component_lca.service_life_for_component`), sharing blanket `EMISSIONS_EMBODIED_TECHNICAL_SYSTEMS` (`35 kgCO2e/m2` GFA) equally across active services (`SUPPLY_ELECTRICITY` excluded). Buildings with no supply components keep the blanket replacement cycle.
- **API signature gotchas**: `BuildingYearlyEmissionTimeline(building_properties, building_name, locator, end_year, ...)` takes no `envelope_lookup` argument; `fill_operational_emissions(..., operational_df=...)` requires `operational_df` as a keyword-only argument.

## What-If vs Legacy Paths & Outputs

- Dispatch: `main.py` runs `calculate_emissions_for_whatif` when `config.emissions.what_if_name` is set, otherwise legacy `emissions_detailed` (`operational_hourly` + `total_yearly`).
- **What-if inputs & outputs**: reads `building_configs` and `network_name` from `configuration.yml`, discovers plants from `final_energy_buildings.csv` (`type == 'plant'` and `case_description`), and reads DH/DC consumption from `*_DH_kWh` / `*_DC_kWh` in `B####.csv`. Writes `outputs/data/analysis/{whatif_name}/emissions/` (`emissions_buildings.csv`, `emissions_operational.csv`, `emissions_timeline.csv`, `operational/{building}.csv`, `timeline/{building}.csv`).
- **Legacy outputs**: writes `outputs/data/emissions/` (`operational/{building}_operational_hourly.csv`, `Total_yearly_operational_building.csv`, `Total_yearly_operational.csv`, `timeline/{building}_timeline.csv`, `Total_emission_building_{year_end}.csv`, `Total_emission_timeline_{year_end}.csv`).

## Operational Carriers, Plants & Solar Offsets

- **Zero-emission carriers**: `_ZERO_EMISSION_CARRIERS = {'DH', 'DC', 'NONE', 'SOLAR'}`.
  - Building-level DH/DC operational emissions are zero; plant emissions (`operation_DH_kgCO2e`, `operation_DC_kgCO2e`) are proportionally allocated across timeline years by cumulative demand of buildings with `construction_year <= Y` (proxy for connection date).
  - Do not remove `DH`/`DC` from `_ZERO_EMISSION_CARRIERS` without changing plant allocation, or emissions will double-count.
- **Plant column naming**: plant files use `plant_{primary|tertiary|pumping}_{NT}_{CARRIER}_kgCO2e` (handled separately in `_calc_plant_operational_emissions_from_fe()`), not building `{service}_{CARRIER}_kgCO2e` prefixes.
- **Adding a new operational service**: update all three of `hourly_operational_emission.py::_tech_name_mapping`, `emission_time_dependent.py::_CARRIER_COLUMN_PREFIXES`, and `cea/visualisation/special/emission_timeline.py`.
- **Solar offsets in timelines**:
  - `PV_{facade}_kWh` and `PVT_{type}_{facade}_{E,Q}_kWh` in `B####.csv` emit `PV_E_offset_kgCO2e`, `PVT_E_offset_kgCO2e`, and `PVT_Q_offset_kgCO2e` (metadata columns include `name` and `Note`).
  - When SC is DHW primary, `final_energy` drops per-facade `SC_*_kWh` columns and writes zero-emission `Qww_sys_SOLAR_kWh` (see `../final_energy/AGENTS.md`), so `SC_Q_offset_kgCO2e` is absent and savings appear as lower positive backup DHW emissions instead.

## Grid Intensity Override & Decarbonisation

- **`_load_grid_emission_intensity_override(config)`**: reads 8760 (or 8784, dropping Feb 29) values in `g CO2/kWh` via `_sniff_csv_delimiter` and lenient `_resolve_grid_intensity_column`, catches `UnicodeDecodeError` explicitly (`_NOT_UTF8_MESSAGE`), and reports basenames only in errors (uploads may be server temp paths). `csv-carbon-intensity-column-name` uses `CsvColumnNameParameter` (`source-parameter` metadata for UI pairing, no effect on `decode`/`encode`).
- **Feedstock decarbonisation**: `_build_feedstock_policies` keys on dynamic `electricity_carrier(locator)` (from `cea/databases/{region}/COMPONENTS/FEEDSTOCKS/FEEDSTOCKS_LIBRARY/`). `fill_operational_emissions` applies policies and discounts both electricity consumption and `PV_E` / `PVT_E` offsets.
