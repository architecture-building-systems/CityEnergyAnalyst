# Optimization New — Thermal Carriers & Compatibility

## Passive Thermal Carrier Rules

- Energy carriers carry `(subtype/medium, mean_qual/temp_C)` from `ENERGY_CARRIERS.csv`.
- **No passive water ↔ air conversion**: `HEX1` is water ↔ water only; different mediums cannot convert passively (`MEDIUM MISMATCH`).
- **Directionality**:
  - Heating steps down hotter -> cooler (`get_hotter_thermal_ecs` in `containerclasses/energyCarrier.py`).
  - Cooling steps up colder -> warmer (`get_colder_thermal_ecs`).
- **Temperature mapping (`temp_to_thermal_ec`)**: maps component temperature to the nearest `ENERGY_CARRIERS.csv` `mean_qual` in the matching medium, breaking ties toward the **lower** temperature (e.g. `BO5` at `80 °C` -> `T60W`; `BO1` at `82 °C` -> `T100W`).
- **Error priority (`error_diagnostics.py`)**: checks `medium_mismatches` before `temp_too_low`, so an air/water mismatch always reports `MEDIUM MISMATCH` rather than `TEMPERATURE TOO LOW`.

## Network Demand Carriers (`building.py`)

- `load_demand_profile()` hardcodes water carriers on the network interface: `'T30W'` (`QH_sys_kWh`) for `DH` and `'T10W'` (`QC_sys_kWh`) for `DC`.
- `check_demand_energy_carrier()` overrides the demand carrier to match the building's primary components (or preserves it for DHW-only `SUPPLY_HEATING_AS0` buildings).

## Database Caveat

- In `CH` and `DE`, `COMPONENTS/CONVERSION/HEAT_PUMPS.csv` sets `medium_cond_side = water` on `HP1`/`HP2` (`T30W`, compatible with DH). In `SG`, `HP1`/`HP2` still specify `medium_cond_side = air` (`T25A`), which raises `MEDIUM MISMATCH` against DH.

## Code References

- `containerclasses/energyCarrier.py` — `get_hotter_thermal_ecs`, `get_colder_thermal_ecs`, `temp_to_thermal_ec`
- `containerclasses/supplySystemStructure.py` — `_find_convertible_energy_carriers`
- `error_diagnostics.py` — carrier mismatch diagnostics and DB recommendations
- `building.py` — `load_demand_profile`, `check_demand_energy_carrier`
- `cea/databases/AGENTS.md` — `ASSEMBLIES/SUPPLY` vs `COMPONENTS/CONVERSION` schema
