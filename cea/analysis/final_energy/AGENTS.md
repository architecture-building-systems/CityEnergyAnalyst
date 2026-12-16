# Final Energy Module - Agent Guide

## Quick Reference

**Purpose**: Convert building energy demand to final energy consumption by carrier type. Supports both building-scale and district-scale systems with what-if scenario analysis.

**Main API**:
- `main(config)` - Entry point, orchestrates calculation workflow
- `calculate_building_final_energy(building, locator, config) → DataFrame` - Calculate one building
- `calculate_plant_final_energy(network_name, network_type, plant_name, locator, config) → DataFrame` - Calculate district plant
- `load_supply_configuration(building, locator, config) → Dict` - Load supply system config (production or what-if mode)
- `validate_district_assembly_consistency(building_configs) → None` - Validate all district buildings use same assembly
- `aggregate_buildings_summary(building_dfs, plant_dfs, locator) → DataFrame` - Create annual summary
- `create_final_energy_breakdown(building_dfs, plant_dfs, building_configs, locator, config) → DataFrame` - Create detailed breakdown

**Supply Validation API** (`supply_validation.py`):
- `validate_supply_consistency(locator, config) → None` - Main entry point (called by main.py)
- `validate_standalone_mode(locator) → None` - No network: all buildings must be BUILDING scale
- `validate_network_mode(locator, network_name, config) → None` - Network selected: supply.csv must match connectivity.json
- `validate_dh_consistency(dh_network, supply_df, scale_mapping, locator, config) → None` - DH checks: scale, uniformity, component-level match, temperature compatibility
- `validate_component_levels_match(hs_code, dhw_code, locator) → None` - All three component levels must match between hs and dhw assemblies
- `validate_dc_consistency(dc_network, supply_df, scale_mapping) → None` - DC-specific checks
- `validate_no_orphaned_district_buildings(connectivity, supply_df, scale_mapping, network_name) → None` - DISTRICT scale in supply.csv must be in network

## Key Patterns

### ✅ DO: What-If Mode Assembly Selection (Override Logic)

```python
# User provides both building and district assemblies:
supply_type_hs = ['SUPPLY_HEATING_AS3 (building)', 'SUPPLY_HEATING_AS9 (district)']

# For each building:
# 1. Read supply.csv to get configured scale
# 2. Check network connectivity (substation file exists)
# 3. Apply override logic:

# supply.csv=DISTRICT + no connection → use building (fallback)
if configured == 'DISTRICT' and not is_connected:
    use_assembly = building_assembly  # AS3

# supply.csv=DISTRICT + has connection → use district (keep)
if configured == 'DISTRICT' and is_connected:
    use_assembly = district_assembly  # AS9

# supply.csv=BUILDING + no connection → use building (keep)
if configured == 'BUILDING' and not is_connected:
    use_assembly = building_assembly  # AS3

# supply.csv=BUILDING + has connection → use district (upgrade)
if configured == 'BUILDING' and is_connected:
    use_assembly = district_assembly  # AS9

# 4. Validate: All district buildings must use same assembly type
validate_district_assembly_consistency(building_configs)
```

## Key Patterns (continued)

### ✅ DO: Use constant efficiency from COMPONENTS

```python
# Load component to get efficiency
component_info = load_component_info('BO1', locator)
carrier = component_info['carrier']  # 'NATURALGAS'
efficiency = component_info['efficiency']  # 0.82

# Apply efficiency
final_energy_kWh = demand_kWh / efficiency
```

### ✅ DO: Aggregate CT fan electricity into carrier total (building and plant)

```python
# CT tertiary component adds fan electricity to the same GRID carrier column
# heat_rejected = cooling_demand + chiller_electricity
# ct_fan_kWh = heat_rejected * ct_info['efficiency']  (aux_power from COOLING_TOWERS.csv)
# Qcs_sys_GRID_kWh = chiller_kWh + ct_fan_kWh  (aggregated, no per-component split)
```

**Component support in `load_component_info`**:
- `BO*` → BOILERS, carrier=fuel, efficiency=`min_eff_rating`
- `HP*` → HEAT_PUMPS, carrier=GRID, efficiency=`min_eff_rating_seasonal`
- `CH*` → VAPOR_COMPRESSION_CHILLERS, carrier=GRID, efficiency=`min_eff_rating`
- `CT*` → COOLING_TOWERS, carrier=GRID, efficiency=`aux_power` (fan kWh per kWh heat rejected)
- `HEX*` → passive, carrier=None, efficiency=None (no energy consumption)
- `PU*` → HYDRAULIC_PUMPS — **cost only, no energy conversion**. Pumping load comes from thermal-network simulation (`pressure_loss_total_kW`), not from component efficiency. Currently treated as 1:1 (electricity in = work out). TODO: add COP to HYDRAULIC_PUMPS.csv so pumping electricity = pressure_loss / COP.

### ✅ DO: Read carriers from columns with `classify_carrier_column`

Both summaries (`final_energy_buildings.csv`, `final_energy.csv`) take carriers from a
building's hourly columns through `classify_carrier_column` -- never by splitting the name.
Only `<service>_(sys|booster)_<CARRIER>_kWh` is consumption; `PV_{facade}_kWh`, `PVT_*_E/_Q`
and `SC_*` are generation (PV / SOLAR); `*_radiation_kWh`, `*_dumped_kWh` and booster heat
demand (`Qhs_booster_kWh`) are not carriers. `TOTAL` sums consumption only. A new column
pattern goes into the classifier (and `test_final_energy_carrier_columns.py`).

### ✅ DO: Take district totals from `final_energy.csv`, never Σ `TOTAL_MWh`

A building's `TOTAL_MWh` includes the DH / DC it buys; a plant's includes the fuel making it.
Summing rows counts network heat and cold twice. The district `TOTAL_kWh` counts energy
entering the district: DH / DC is left out where **every** plant of that network type has
results (`plant_supplied_types`, built in `main.py`), and kept otherwise. A partly computed
network keeps the buildings' DH / DC in `TOTAL` and leaves its plants' fuel out of it.

### ✅ DO: Compute PV analytics only in `pv_analytics.py`

Generation-to-load, self-consumption and self-sufficiency (PV against GRID, matched hour by
hour) live in `pv_analytics.py` (pandas/numpy only). The Summary & Analytics tool and the
Canvas KPI node `kind: pv_analytics` both call `calc_pv_analytics_by_period`; the district
series is `final_energy.csv` via `district_pv_series`. Don't re-implement them elsewhere.

### ✅ DO: Read district consumption from thermal-network

```python
# For district systems, read actual consumption
if scale == 'DISTRICT':
    dh_data = load_district_heating_data(building, network_name, locator)
    final_energy['Qhs_sys_DH_kWh'] = dh_data['DH_hs_kWh']
```

### ✅ DO: Handle missing network files gracefully

```python
try:
    booster_data = load_booster_data(building, network_name, 'hs', locator)
    # Process booster data
except FileNotFoundError:
    # Building not connected to network or network not calculated
    pass
```

### ❌ DON'T: Use part-load curves or variable efficiency

```python
# ❌ WRONG - No part-load curves
efficiency = calculate_partload_efficiency(load_ratio)

# ✅ CORRECT - Use constant efficiency from COMPONENTS
efficiency = component_info['efficiency']
```

### ❌ DON'T: Calculate district energy with efficiency

```python
# ❌ WRONG - Don't apply efficiency to district consumption
final_energy = district_consumption / efficiency

# ✅ CORRECT - Use consumption directly (efficiency at plant)
final_energy = district_consumption
```

## Data Flow

```
1. Load supply configuration
   supply.csv OR config params → ASSEMBLIES → COMPONENTS → efficiency + carrier

2. Calculate building-scale systems
   demand / efficiency → final_energy_by_carrier

3. Load district-scale systems
   thermal-network substation files → actual_consumption

4. Aggregate and export
   individual files + summary + breakdown + JSON config
```

## Important Database Workflow

```python
# Assembly → Component → Feedstock. Component/carrier resolution is
# fully data-driven (see cea/technologies/components.py and
# energy_carriers.py) — no prefix or code hardcoding.
from cea.technologies.components import load_component_info
info = load_component_info('BO1', locator)
# info == {'carrier': 'NATURALGAS', 'efficiency': 0.82}

# For a bare fuel_code, resolve carrier directly:
from cea.technologies.energy_carriers import carrier_from_fuel_code
carrier = carrier_from_fuel_code(locator, 'Cgas')  # 'NATURALGAS'
```

## Output Structure

```
outputs/data/final-energy/{whatif-name}/
├── B####.csv               # Individual buildings (8760 rows)
├── final_energy_buildings.csv  # Annual summary (1 row/building)
├── final_energy.csv        # Detailed breakdown (multiple rows/building)
└── supply_configuration.json    # Configuration used
```

### ✅ DO: District Plant Calculation

```python
# Plant final energy calculated from thermal-network results
plant_load_df = pd.read_csv(f'{network_folder}/DH_{network_name}_plant_thermal_load_kW.csv')
pumping_df = pd.read_csv(f'{network_folder}/DH_{network_name}_plant_pumping_load_kW.csv')

# Apply plant efficiency (default: gas boiler 0.85 for DH, electric chiller COP 3.0 for DC)
fuel_kWh = plant_load_df['thermal_load_kW'] / 0.85
pumping_kWh = pumping_df.iloc[:, 0]

# Output includes:
# - plant_primary_DH_NATURALGAS_kWh (or plant_primary_DC_GRID_kWh, plant_tertiary_DC_GRID_kWh)
# - plant_pumping_DH_GRID_kWh (or plant_pumping_DC_GRID_kWh)
# - Metadata: scale, plant_name, network_name, network_type
```

### ✅ DO: Booster Systems (Requires Thermal-Network)

```python
# Boosters are read from substation files (not calculated from scratch)
substation_df = pd.read_csv(f'{network_folder}/DH/substation/DH_{network}_substation_{building}.csv')

# Extract booster columns
Qhs_booster_W = substation_df['Qhs_booster_W']  # Space heating booster
Qww_booster_W = substation_df['Qww_booster_W']  # Hot water booster

# Apply booster efficiency from config (what-if) or default (production)
booster_fuel_kWh = booster_demand_kWh / efficiency

# Note: Boosters require thermal-network to have been run first
```

## Common Issues

**Issue**: "Multiple district heating assembly types detected"
→ What-if mode validation failed - all district buildings must use same assembly
→ Solution: Provide only one district assembly in supply-type-hs (e.g., only AS9, not AS9+AS10)

**Issue**: "District substation file not found"
→ Building has district assembly but thermal-network not run for this network
→ Solution: Run `cea thermal-network --network-name xxx` first

**Issue**: "Component {code} not found"
→ Check ASSEMBLIES primary_components references valid COMPONENTS codes

**Issue**: Wrong efficiency values
→ Boilers use `min_eff_rating`, heat pumps use `min_eff_rating_seasonal`
→ Check component file structure for correct column name

**Issue**: What-if mode not working as expected
→ Check that you've provided both building AND district assemblies for the same service
→ Example: `['SUPPLY_HEATING_AS3 (building)', 'SUPPLY_HEATING_AS9 (district)']`
→ The code uses override logic based on supply.csv + network connectivity

## Config Parameters

**What-if mode**:
- Assembly codes in config include scale labels: `"SUPPLY_HEATING_AS3 (building)"`
- Strip labels before database lookup: `assembly_code.split(' (')[0]`

**Production mode**:
- Read from `supply.csv` with `building_supply['supply_type_hs']`
- No scale labels in CSV, use raw codes

## Prerequisites and Limitations

**Prerequisites:**
- **Demand calculation**: `cea demand` must run first
- **Thermal-network** (for district systems): `cea thermal-network --network-name xxx` must run before final-energy
- **supply.csv**: Must be populated with building supply configurations (production mode only)

**Limitations:**
- Plant equipment type currently uses defaults (gas boiler for DH, electric chiller for DC)
- Booster calculation requires pre-existing thermal-network results (cannot synthesize standalone)
- Solar thermal not yet implemented

## Testing

```python
# Test what-if mode with override logic
config.final_energy.overwrite_supply_settings = True
config.final_energy.network_name = 'xxx'
config.final_energy.supply_type_hs = ['SUPPLY_HEATING_AS3', 'SUPPLY_HEATING_AS9']

# Buildings will be assigned AS3 (building) or AS9 (district) based on:
# 1. Their configured scale in supply.csv
# 2. Actual network connectivity (substation file exists)

# Test single building calculation
building = 'B1000'
final_energy_df = calculate_building_final_energy(building, locator, config)
print(final_energy_df[['Qhs_sys_kWh', 'Qhs_sys_NATURALGAS_kWh']].sum())

# Verify efficiency
demand = final_energy_df['Qhs_sys_kWh'].sum()
final = final_energy_df['Qhs_sys_NATURALGAS_kWh'].sum()
efficiency = demand / final  # Should match component efficiency

# Test validation
building_configs = {...}  # Dict of building -> supply_config
validate_district_assembly_consistency(building_configs)  # Should not raise if consistent
```

## Related Files

- `main.py` - Entry point, workflow orchestration
- `calculation.py` - Core calculation logic
- `BACKEND_PLAN.md` - File schemas, CSV structures
- `IMPLEMENTATION_PLAN.md` - Design decisions, approach
- `cea/databases/AGENTS.md` - Database structure (ASSEMBLIES vs COMPONENTS)
