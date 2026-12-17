# Solar Technology Module

Physics models (`photovoltaic.py`, `solar_collector.py`, `photovoltaic_thermal.py`) and operating setpoints (`constants.py`: `T_IN_SC_FP = 60 °C`, `T_IN_SC_ET = 75 °C`, `T_IN_PVT = 35 °C`).

## Three-Namespace Mapping

| Layer | PV | PVT | SC |
|---|---|---|---|
| **DB `code` column** | `PV1`, `PV2`, … | `PVT1` | `SC1`, `SC2` |
| **DB `type` column** | `PV` | `(n/a)` | `FP`, `ET` |
| **Per-building potential files** (`potentials/solar/{PV,PVT,SC}/`) | `B1000_PV1.csv` | `B1000_PV1_FP.csv` | `B1000_FP.csv` |
| **Scenario-level total files** (`potentials/solar/`) | `PV_PV1_total.csv` | `PVT_PV1_FP_total.csv` | `SC_FP_total.csv` |
| **Potential CSV columns** | `PV_{surface}_E_kWh` | `PVT_{SC_type}_{surface}_{E,Q}_kWh` | `SC_{SC_type}_{surface}_Q_kWh` |
| **Config `tech_code`** (`panels-on-*`) | `PV_PV1` | `PVT_PV1_FP` | `SC_FP` |
| **Final-energy `B####.csv` columns** | `PV_{facade}_kWh` | `PVT_{collector}_{facade}_{E,Q}_kWh` | `SC_{collector}_{facade}_kWh` *(dropped when SC-DHW active)* |

## Code Constraints & Bridges

- **Hardcoded DB mappings (`cea/analysis/costs/solar_costs.py::parse_solar_tech_code`)**: both `SC` (`FP -> SC1`, `ET -> SC2`) and `PVT` (`-> PVT1`) are hardcoded, so adding `SC3` or `PVT2` to the DB does not work end-to-end without code changes (PV works dynamically). See GitHub issue #4165 for unifying on DB codes.
- **Front-door DB-code aliases (`cea/config.py::SolarPanelChoicesMixin._try_db_code_alias`)**: normalises `SC1 -> SC_FP`, `SC2 -> SC_ET`, and `PV1 -> PV_PV1` at config load/save (`PVT1` is not aliased because the PV+SC pair is ambiguous). Downstream pipelines still receive `tech_code` form.
- **Per-surface SC bookkeeping**: `Q_SC_gen_kWh` and `area_SC_m2` in `potentials/solar/SC/` aggregate *all* simulated surfaces. Always aggregate configured surfaces via `cea/analysis/final_energy/solar_dhw.py::aggregate_sc_thermal_per_surface` rather than reading the file-wide totals.

## Related Docs & Cross-Module Caveats

- SC-DHW dispatch, `Qww_sys_SOLAR_dumped_kWh`, and gross-vs-net column naming (GitHub issue #4166): `cea/analysis/final_energy/AGENTS.md`
- Kusuda cold-mains inlet units bug (`hotwater_loads.py`, GitHub issue #4167): `cea/demand/AGENTS.md`
- Detailed module guide: `cea/technologies/solar/SOLAR_GUIDE.md`
