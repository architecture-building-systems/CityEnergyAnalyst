# Demand Calculations

## Boundaries: HVAC vs SUPPLY & End Use vs Final Energy

- **HVAC vs SUPPLY**: CEA separates distribution/emission (`ASSEMBLIES/HVAC/*.csv` — affects demand only, no costs) from generation (`ASSEMBLIES/SUPPLY/*.csv` -> `COMPONENTS/CONVERSION/*.csv` — holds costs and emissions).
- **End Use only**: `cea/demand` outputs end-use demand (`Q*_sys_kWh`, `QH_sys_kWh`, `QC_sys_kWh`) via `thermal_loads.py` and `demand_writers.py`. Final energy conversion (`<service>_(sys|booster)_<CARRIER>_kWh`) lives in `cea/analysis/final_energy/`.
- **District totals**: `QH_sys_kWh = Qhs_sys_kWh + Qww_sys_kWh + Qhpro_sys_kWh` (used by DH networks); `QC_sys_kWh = Qcs_sys_kWh + Qcre_sys_kWh + Qcdata_sys_kWh + Qcpro_sys_kWh` (used by DC networks).

## `floors_ag` Dual Semantics

A void deck (open, unenclosed ground level) changes how `floors_ag` is defined:

| Scenario column | `height_ag` | `floors_ag` |
|---|---|---|
| `height_vd` (metres) | void deck + enclosed building | **enclosed storeys only** |
| `void_deck` (legacy floors) | void deck + enclosed building | **every storey**, void ones included |

Never read `floors_ag` directly or divide `height_ag / floors_ag` for storey height. Use the resolvers in `cea.datamanagement.utils`:
- DataFrame resolvers: `resolve_void_height(df)`, `resolve_enclosed_floors_ag(df)`, `enclosed_storey_height(df)`.
- Row resolvers (for `BuildingGeometry[name]` dicts): `resolve_void_height_for_row`, `enclosed_storey_height_for_row`.
- Calculation rules (`docs/tutorials/building-height-columns.md`): `ventilation_air_flows_detailed` uses the enclosed height and offsets leakage paths by void height, whereas the DHW riser in `building_properties/building_properties_row.py` deliberately keeps full `height_ag`.

## Shading & DHW Cold-Mains Caveats

- **Shading (`cea/technologies/blinds.py`)**: `calc_blinds_activation(radiation_wm2, g_gl, Rf_sh, shading_location=ShadingLocation.INTERIOR, shading_setpoint_Wm2=300)` is applied in `cea/demand/building_properties/building_solar.py`. For `EXTERIOR`, it returns `g_gl` unchanged because exterior reduction is applied beforehand in `building_solar.py`. Parameters come from `ASSEMBLIES/ENVELOPE/ENVELOPE_SHADING.csv` (`shading_location`, `shading_setpoint_Wm2`, `Rf_sh`).
- **Kusuda cold-mains units bug (`hotwater_loads.py::calc_water_temperature`)**: pre-existing bug uses `HOURS_IN_YEAR` (`8760`) instead of seconds/year (`31,536,000`) in the annual damping term, flattening ZRH cold-inlet to ~9.4 °C (see GitHub issue #4167). Do not change this without running Swiss and tropical demand regressions.

## Related Files

- `cea/demand/thermal_loads.py` — End-use demand simulation
- `cea/demand/building_properties/building_hvac.py` — HVAC assemblies (temperatures, capacities)
- `cea/demand/building_properties/building_solar.py` — Shading & solar gains
- `cea/demand/building_properties/building_properties_row.py` — Geometry/DHW riser height usage
- `cea/technologies/blinds.py` — `calc_blinds_activation`
