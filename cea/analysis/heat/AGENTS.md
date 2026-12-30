# Heat Rejection (Anthropogenic Heat)

Shared what-if I/O (`configuration.yml` via `read_analysis_configuration()`, `final_energy_buildings.csv`, `B####.csv`, plant hourly CSVs, no `SupplySystem`) is documented in `../final_energy/AGENTS.md`.

## Entry Points & Outputs

- `main.py::main(config)` iterates `config.what_ifs.what_if_name` and calls `heat_rejection.py::calculate_heat_rejection_for_whatif(whatif_name, locator) -> (buildings_df, components_df)`.
- Outputs to `outputs/data/analysis/{whatif_name}/heat/`: `heat_rejection_buildings.csv` (one row per building/plant), `heat_rejection_components.csv` (one row per service per building/plant), and `{name}.csv` (8760-row `heat_rejection_kW`).

## Heat Rejection Rules

### Building-scale
- Combustible fuels (`cea.technologies.energy_carriers.combustible_carriers(locator)`): `hs`/`ww` = `fuel_kWh - demand_kWh`; `hs_booster`/`ww_booster` = `fuel_kWh * (1 - eff)`.
- Electricity (`electricity_carrier(locator)`): heat pumps (`HP`), electric boilers/boosters = `0`.
- District (`DH` / `DC`): `0` at building level (attributed to plant).
- Space cooling (`cs` with electricity chiller): `q_cond_kWh = Qcs_sys_kWh + Qcs_sys_{elec}_kWh`. If `tertiary_component` is present, pass `q_cond_kWh` directly in kWh (do not convert to Wh) to `cea.technologies.cooling_tower.calc_CT_const(q_hot_Wh, eff_rating)` using `aux_power` from `COOLING_TOWERS.csv` — `calc_CT_const` is linear and preserves its input unit (`q_anth_kWh = q_cond_kWh * (1 + aux_power)`); otherwise reject `q_cond_kWh` directly.

### Plant-scale
- Infer `network_type` from `case_description` (`DH` / `DC`) and look up `plant_configs` by `plant_name` or `network_type`.
- `DH` combustible: `fuel_col_kWh - thermal_load_kWh`; `DH` electricity (`HP`): `0`.
- `DC` chiller: `q_cond = thermal_load_kWh + plant_primary_DC_{carrier}_kWh + sum(plant_tertiary_DC_*_kWh)` -> `calc_CT_const`.

## Visualisation Integration

- **Bar chart (`plot-heat-rejection`)**: `[plots-heat-rejection]` (`mode = heat_rejection`, `WhatIfNameMultiChoiceParameter`) bypasses `result_summary.py` via `cea/visualisation/a_data_loader.py::_export_heat_rejection_to_plots_folder()`, dispatched from `csv_pointer.execute_summary()`.
- **Map layer (`AnthropogenicHeatMapLayer` in `cea/interfaces/dashboard/map_layers/life_cycle_analysis/layers.py`)**: `_get_whatif_names()` discovers scenarios by scanning `outputs/data/analysis/*/heat/heat_rejection_buildings.csv` ordered by mtime descending.
