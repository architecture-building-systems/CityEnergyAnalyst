# Cost Calculations

Shared what-if I/O (`configuration.yml`, `final_energy_buildings.csv`, constant efficiencies, no `SupplySystem`) is documented in `../final_energy/AGENTS.md`.

## Entry Points & Legacy Files

- Active pipeline: `main.py::calculate_costs_for_whatif(whatif_name, locator)` and `main.py::main(config)`, plus `equations.py::calc_capex_annualized(InvC, IR_%, LT_yr)`.
- **Ignore legacy modules**: `supply_costs.py`, `solar_costs.py`, `system_costs.py`, and `format_simplified.py` are deprecated and not used by the what-if cost pipeline.

## Scale & Component Rules

- **No fallback logic**: building-scale `DISTRICT` services are zeroed (costs live on the plant). In `_process_plant_row`, if `plant_configs.get(plant_name)` is missing, it returns `[]` — there are no hardcoded plant defaults.
- **Plant `network_type`**: read primarily from `pc.get('network_type')` in `configuration.yml['plants']`, falling back to `case_description` (`DH` / `DC`) only for backwards compatibility.
- **Multi-component assemblies**: primary component gets full costs (CAPEX + fixed O&M + variable OPEX); secondary/tertiary components get CAPEX + fixed O&M only.
- **Component table lookup**: use `cea.technologies.components.get_component_table(code, locator)` (never hardcode prefixes) to detect `COOLING_TOWERS`, `SOLAR_COLLECTORS`, or `PHOTOVOLTAIC_THERMAL_PANELS`.
- **Solar primary skip**: `_process_building_service` skips primary CAPEX/OPEX when `primary_type in ('SC', 'PVT')` or the table is `SOLAR_COLLECTORS` / `PHOTOVOLTAIC_THERMAL_PANELS`, avoiding double-counting and feeding Watts where m² is expected.

## Sizing, Units & Formula Gotchas

- **Capacity & CAPEX (`_calc_cost_curve`)**: `capacity_kW = peak_service_kW / efficiency`; `Q_W = capacity_kW * 1000.0`. Bounds on the selected row (`cap_min`, `cap_max`) apply before evaluating `InvC_unit = a + b*Q_unit**c + (d + e*Q_unit)*ln(Q_unit)`: if `Q < cap_min`, clip `Q = cap_min` (e.g. a 0.4 kW DE `PU1` falling back to the last row clips to `37 kW`); if `Q > cap_max`, split across `n_units = ceil(Q / cap_max)` units of `Q_unit = Q / n_units`, then `CAPEX = InvC_unit * n_units`.
- **Fixed O&M**: `Opex_fixed_a = CAPEX * (O&M_% / 100.0)`.
- **Cooling towers (`COOLING_TOWERS`)**: size on heat-rejection load `peak_kW + capacity_kW` (`Q_cooling + W_compressor`), not cooling load alone.
- **Piecewise curves (`PU1`)**: always pass `capacity_W=Q_W` to `_get_component_row`, which picks the row matching `cap_min <= capacity_W < cap_max` and falls back to `rows.iloc[-1]` if no segment matches (including capacities below the lowest `cap_min`; e.g. `PU1` spans 4 ranges up to `10e9` W).
- **Variable OPEX**: uses mean of the 24 hourly rows in `FEEDSTOCKS_LIBRARY/{CARRIER}.csv` (`Opex_var_buy_USD2015kWh`).
  - Per-service MWh comes from `_per_service_peaks_and_booster` (`service_mwh` summing `Q*_sys_*_kWh` / `E_sys_*_kWh`, explicitly skipping `*_dumped_kWh`) — never use aggregate `GRID_MWh` from summary. `opex_var = service_mwh * 1000 * price`.
  - **Booster annual fuel**: summed directly from `Qhs_booster_{carrier}_kWh` / `Qww_booster_{carrier}_kWh` in **kWh** — multiply `annual_kWh * price` (do **not** multiply/divide by 1000).
- **Plant pumping**: `PU1` CAPEX uses peak `pumping_load_kWh`; electricity OPEX uses `electricity_carrier(locator)` and is only added when `dominant_carrier != elec` (already bundled when the primary is electricity).
- **Plant piping (`THERMAL_GRID`)**: multiply edge lengths by `Inv_USD2015perm` directly (already covers supply + return, no `× 2`), `OPEX = 0`, defaults `LT_yr = 40`, `IR_% = 5.0`. `capacity_kW` stores total pipe length in metres; `component_code = 'PIPES'`, `service = '{hs|cs}_piping'`.
- **Solar costs (`_calc_solar_costs_for_scenario`)**: overrides `area_*_m2` from `*_total_buildings.csv` with per-surface configured aperture via `_configured_solar_aperture_m2()`. PV uses `capacity_W = area * (capacity_Wp / module_area_m2)` (`unit='W'`); SC uses `area` directly (`unit='m2'`); PVT uses service label `PVT_{pv_type}_{sc_type}`.

## Output Files

- `outputs/data/analysis/{whatif_name}/costs/costs_buildings.csv` — metadata (`['name', 'type', 'GFA_m2', 'x_coord', 'y_coord', 'scale']`) + cost totals + `whatif_name`.
- `outputs/data/analysis/{whatif_name}/costs/costs_components.csv` — one row per **component** per service per building/plant (plus pumping, piping, solar, and boosters).
