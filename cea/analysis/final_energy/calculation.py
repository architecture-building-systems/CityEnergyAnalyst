"""
Final Energy Calculation - Core Logic

This module implements the core calculation logic for converting building demand
to final energy consumption by carrier.

Key approach (from IMPLEMENTATION_PLAN.md):
- Use constant efficiency from COMPONENTS database (not part-load curves)
- Assembly → Component → Feedstock workflow
- District systems read from thermal-network results
- Booster systems handled separately

"""

__author__ = "Zhongming Shi"
__copyright__ = "Copyright 2026, Architecture and Building Systems - ETH Zurich"
__credits__ = ["Zhongming Shi"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Reynold Mok"
__email__ = "cea@arch.ethz.ch"
__status__ = "Production"

import os
import re
import pandas as pd
import numpy as np
from typing import TYPE_CHECKING, Dict, Optional, Set, Tuple

import cea.config
import cea.inputlocator
from cea.scripts import tool_ref

if TYPE_CHECKING:
    from cea.datamanagement.database.assemblies import Supply


# Constants
HOURS_IN_YEAR = 8760

# Carriers `cea/schemas.yml` declares for ``get_final_energy_buildings_file``
# (`_MWh`) and ``get_final_energy_file`` (`_kWh`). Both summaries always
# write these (zero-filled when a scenario's database doesn't
# include the carrier) so downstream consumers — KPIs, plots,
# emissions calculator — can read the schema's columns without a
# defensive missing-column branch. Extra carriers from
# ``available_carriers(locator)`` are written alongside but the
# schema-promised set is the floor.
_DECLARED_CARRIER_CODES = frozenset({
    'GRID',
    'NATURALGAS',
    'OIL',
    'COAL',
    'WOOD',
    'DH',
    'DC',
    'SOLAR',
    'PV',
})


# A carrier delivered to a service: `<service>_(sys|booster)_<CARRIER>_kWh`, e.g.
# `Qhs_sys_NATURALGAS_kWh`, `Qww_booster_GRID_kWh`. Demand totals (`Qhs_sys_kWh`) and booster
# heat demand (`Qhs_booster_kWh`) name no carrier, so they don't match.
_SERVICE_CARRIER_COLUMN = re.compile(r'^(?:Qhs|Qww|Qcs|E)_(?:sys|booster)_([^_]+)_kWh$')


def classify_carrier_column(col: str) -> Optional[Tuple[str, bool]]:
    """
    ``(carrier, is_consumption)`` for a column of a building's hourly final-energy table, or
    ``None`` for a column that is not a carrier.

    - Consumption: a carrier delivered to a service (see ``_SERVICE_CARRIER_COLUMN``).
    - Generation: on-site solar per facade -- ``PV_{facade}_kWh`` and ``PVT_*_E_kWh`` are PV,
      ``PVT_*_Q_kWh`` and ``SC_*_kWh`` are SOLAR.
    - Never a carrier: demand totals, booster heat demand, raw irradiation
      (``*_radiation_kWh``) and SC tank surplus (``*_dumped_kWh``).
    """
    if '_radiation_' in col or col.endswith('_dumped_kWh'):
        return None
    match = _SERVICE_CARRIER_COLUMN.match(col)
    if match:
        return match.group(1), True
    if col.startswith('PVT_'):
        if col.endswith('_E_kWh'):
            return 'PV', False
        if col.endswith('_Q_kWh'):
            return 'SOLAR', False
        return None
    if col.startswith('PV_') and col.endswith('_kWh'):
        return 'PV', False
    if col.startswith('SC_') and col.endswith('_kWh'):
        return 'SOLAR', False
    return None


def calculate_building_final_energy(
    building_name: str,
    locator: cea.inputlocator.InputLocator,
    config: cea.config.Configuration,
    supply_config: Optional[Dict] = None,
) -> pd.DataFrame:
    """
    Calculate hourly final energy consumption by carrier for one building.

    Workflow:
    1. Read hourly demand from demand/{building}.csv
    2. Load supply system configuration (from supply.csv or config parameters)
    3. For each service (heating, cooling, DHW):
       - Get assembly code → load component → get feedstock
       - Apply constant efficiency: final_energy = demand / efficiency
    4. Handle district heating/cooling (read from thermal-network results)
    5. Handle booster systems (read from booster substation files)
    6. Return DataFrame with 8760 rows and carrier columns

    :param building_name: Name of the building (e.g., 'B1001')
    :param locator: InputLocator instance
    :param config: Configuration instance
    :param supply_config: Supply configuration already loaded for this building; read when omitted
    :return: DataFrame with columns: date, Qhs_sys_kWh, ..., scale, case, case_description
    """
    # Step 1: Read demand
    demand_file = locator.get_demand_results_file(building_name)
    if not os.path.exists(demand_file):
        raise FileNotFoundError(
            f"Demand file not found for building {building_name}: {demand_file}\n"
            f"Please run {tool_ref('demand')} first."
        )

    demand_df = pd.read_csv(demand_file)

    # Initialize output DataFrame with demand columns
    final_energy = pd.DataFrame({
        'date': demand_df['date'],
        'Qhs_sys_kWh': demand_df['Qhs_sys_kWh'],
        'Qww_sys_kWh': demand_df['Qww_sys_kWh'],
        'Qcs_sys_kWh': demand_df['Qcs_sys_kWh'],
        'E_sys_kWh': demand_df['E_sys_kWh'],
    })

    # Step 2: Load supply configuration
    if supply_config is None:
        supply_config = load_supply_configuration(building_name, locator, config)

    # Step 2b: SC-primary sanity checks — must happen before any
    # downstream dispatch since a bad configuration should fail fast
    # with a useful error rather than dying in the solar time-series
    # aggregation below. (PVT is rejected as DHW primary by these
    # validators; PVT thermal continues to flow through the legacy
    # PVT_Q_offset path against space heating.)
    from cea.analysis.final_energy.solar_dhw import (
        validate_solar_dhw_assembly,
        validate_solar_dhw_building,
    )
    validate_solar_dhw_assembly(building_name, supply_config.get('hot_water'))
    validate_solar_dhw_building(
        building_name, supply_config.get('hot_water'), config, locator=locator,
    )

    # Step 3: Calculate final energy for each service
    # Space heating
    if supply_config['space_heating'] and supply_config['space_heating']['scale'] == 'BUILDING':
        # Building-scale: use component efficiency
        carrier = supply_config['space_heating']['carrier']
        efficiency = supply_config['space_heating']['efficiency']
        final_energy[f'Qhs_sys_{carrier}_kWh'] = demand_df['Qhs_sys_kWh'] / efficiency
    elif supply_config['space_heating'] and supply_config['space_heating']['scale'] == 'DISTRICT':
        # District heating: read from thermal-network
        # Skip if building has zero heating demand (no substation file will exist)
        if demand_df['Qhs_sys_kWh'].sum() > 0.0:
            network_name = supply_config['space_heating']['network_name']
            dh_data = load_district_heating_data(building_name, network_name, locator)
            final_energy['Qhs_sys_DH_kWh'] = dh_data['DH_hs_kWh']
    # else: no heating system — no column needed

    # Hot water (DHW)
    hot_water_cfg = supply_config['hot_water']
    uses_solar_dhw = (
        hot_water_cfg
        and hot_water_cfg.get('type') == 'SC'
        and hot_water_cfg.get('scale') == 'BUILDING'
    )
    _pumping_kwh = None
    if uses_solar_dhw:
        # Hourly dispatch: solar thermal into a temperature-tracking tank,
        # booster (secondary BO/HP) tops up the gap between tank temp and
        # the DHW setpoint for the drawn mass. See `solar_dhw.py` for the
        # full model. Cold-mains inlet is a climate-aware hourly series
        # computed from the scenario weather file (same helper the demand
        # pipeline uses to define Qww_sys_kWh).
        from cea.analysis.final_energy.solar_dhw import (
            aggregate_building_sc_thermal,
            compute_dhw_cold_inlet_hourly,
            dispatch_solar_dhw,
        )
        thermal_series, sc_aperture_m2 = aggregate_building_sc_thermal(
            building_name, locator, config
        )
        T_cold_hourly_C = compute_dhw_cold_inlet_hourly(locator)
        dispatch = dispatch_solar_dhw(
            dhw_demand_kwh=demand_df['Qww_sys_kWh'].to_numpy(dtype=float),
            solar_thermal_kwh=thermal_series,
            sc_aperture_m2=sc_aperture_m2,
            T_cold_hourly_C=T_cold_hourly_C,
        )
        final_energy['Qww_sys_SOLAR_kWh'] = dispatch['served_by_solar_kwh']
        # Diagnostic: hourly solar heat dumped at the tank's T_MAX pressure-
        # relief cap. Non-zero values flag an oversized SC for the DHW load.
        # Not a delivered carrier — excluded from carrier aggregation below.
        final_energy['Qww_sys_SOLAR_dumped_kWh'] = dispatch['surplus_dumped_kwh']
        # Note: gross Q_SC_gen is *not* persisted as a column here. Downstream
        # diagnostics (e.g. the Sankey source-side width for SC) recompute it
        # on-the-fly from the SC potential files on disk so the CSV schema
        # doesn't carry diagnostic-only data.
        backup_info = hot_water_cfg.get('secondary_info') or {}
        backup_carrier = backup_info.get('carrier')
        backup_eff = backup_info.get('efficiency') or 1.0
        if backup_carrier:
            final_energy[f'Qww_sys_{backup_carrier}_kWh'] = (
                dispatch['served_by_backup_kwh'] / backup_eff
            )
        # Pumping parasitic is added to the building's grid-electricity
        # stream below; stash it for that step.
        _pumping_kwh = dispatch['parasitic_electricity_kwh']
    elif hot_water_cfg and hot_water_cfg['scale'] == 'BUILDING':
        carrier = hot_water_cfg['carrier']
        efficiency = hot_water_cfg['efficiency']
        final_energy[f'Qww_sys_{carrier}_kWh'] = demand_df['Qww_sys_kWh'] / efficiency
    elif hot_water_cfg and hot_water_cfg['scale'] == 'DISTRICT':
        # Skip if building has zero DHW demand (no substation file will exist)
        if demand_df['Qww_sys_kWh'].sum() > 0.0:
            network_name = supply_config['hot_water']['network_name']
            dh_data = load_district_heating_data(building_name, network_name, locator)
            final_energy['Qww_sys_DH_kWh'] = dh_data['DH_ww_kWh']
    # else: no DHW system — no column needed

    # Space cooling
    if supply_config['space_cooling'] and supply_config['space_cooling']['scale'] == 'BUILDING':
        carrier = supply_config['space_cooling']['carrier']
        efficiency = supply_config['space_cooling']['efficiency']
        cooling_demand = demand_df['Qcs_sys_kWh']
        chiller_kWh = cooling_demand / efficiency
        # Include tertiary cooling tower fan electricity (aggregated into carrier total)
        tertiary_component = supply_config['space_cooling'].get('tertiary_component')
        if tertiary_component and tertiary_component.startswith('CT'):
            from cea.technologies.cooling_tower import calc_CT_const
            ct_info = load_component_info(tertiary_component, locator)
            heat_rejected_kWh = cooling_demand + chiller_kWh
            ct_fan_kWh, _ = calc_CT_const(heat_rejected_kWh, ct_info['efficiency'])
            final_energy[f'Qcs_sys_{carrier}_kWh'] = chiller_kWh + ct_fan_kWh
        else:
            final_energy[f'Qcs_sys_{carrier}_kWh'] = chiller_kWh
    elif supply_config['space_cooling'] and supply_config['space_cooling']['scale'] == 'DISTRICT':
        # Skip if building has zero cooling demand (no substation file will exist)
        if demand_df['Qcs_sys_kWh'].sum() > 0.0:
            network_name = supply_config['space_cooling']['network_name']
            dc_data = load_district_cooling_data(building_name, network_name, locator)
            final_energy['Qcs_sys_DC_kWh'] = dc_data['DC_cs_kWh']
    # else: no cooling system — no column needed

    # Electricity (always GRID)
    final_energy['E_sys_GRID_kWh'] = demand_df['E_sys_kWh']
    if _pumping_kwh is not None:
        # SC pumping parasitic from the DHW dispatch flows into grid.
        final_energy['E_sys_GRID_kWh'] = (
            final_energy['E_sys_GRID_kWh'].to_numpy() + _pumping_kwh
        )

    # Step 4: Handle booster systems (if configured)
    # Space heating booster
    if supply_config['space_heating_booster'] and supply_config['space_heating_booster']['network_name']:
        network_name = supply_config['space_heating_booster']['network_name']
        try:
            booster_data = load_booster_data(building_name, network_name, 'hs', locator)
            if booster_data['Qhs_booster_kWh'].sum() > 0:
                carrier = supply_config['space_heating_booster']['carrier']
                efficiency = supply_config['space_heating_booster']['efficiency']
                final_energy['Qhs_booster_kWh'] = booster_data['Qhs_booster_kWh']
                final_energy[f'Qhs_booster_{carrier}_kWh'] = booster_data['Qhs_booster_kWh'] / efficiency
        except FileNotFoundError:
            pass

    # Hot water booster
    if supply_config['hot_water_booster'] and supply_config['hot_water_booster']['network_name']:
        network_name = supply_config['hot_water_booster']['network_name']
        try:
            booster_data = load_booster_data(building_name, network_name, 'dhw', locator)
            if booster_data['Qww_booster_kWh'].sum() > 0:
                carrier = supply_config['hot_water_booster']['carrier']
                efficiency = supply_config['hot_water_booster']['efficiency']
                final_energy['Qww_booster_kWh'] = booster_data['Qww_booster_kWh']
                final_energy[f'Qww_booster_{carrier}_kWh'] = booster_data['Qww_booster_kWh'] / efficiency
        except FileNotFoundError:
            pass

    # Step 5: Add solar energy generation (broken down by facade)
    # Only for buildings in solar-technology:buildings (left blank, that is every building)
    solar_buildings = config.solar_technology.buildings
    if solar_buildings and building_name in solar_buildings:
        try:
            solar_generation = calculate_solar_generation(building_name, config, locator)

            # Add all columns from solar_generation (only non-zero facades included)
            for col_name, col_data in solar_generation.items():
                final_energy[col_name] = col_data

        except ValueError as e:
            # Solar potential files not found - re-raise with context
            raise ValueError(
                f"Error calculating solar generation for building {building_name}:\n{str(e)}"
            )

        if uses_solar_dhw:
            # SC thermal is booked against DHW via `Qww_sys_SOLAR_kWh`;
            # drop per-facade `SC_*_kWh` columns to stop the emissions
            # pipeline double-counting via the legacy `SC_Q_offset` path.
            # `PVT_*_Q_kWh` columns are deliberately kept — PVT is not a
            # DHW primary in this model, so its thermal output should
            # continue to be credited against space heating via the
            # legacy `PVT_Q_offset_kgCO2e` mechanism.
            # `_radiation_` columns (raw irradiation) are preserved.
            # Electrical columns (`PV_*_kWh`, `PVT_*_E_kWh`) are not
            # touched — they flow through the independent electricity-
            # offset path.
            thermal_cols_to_drop = [
                col for col in final_energy.columns
                if col.startswith('SC_') and col.endswith('_kWh')
                and '_radiation_' not in col
            ]
            if thermal_cols_to_drop:
                final_energy = final_energy.drop(columns=thermal_cols_to_drop)

    # Step 6: Add metadata columns
    final_energy['scale'] = 'BUILDING'
    case_num, case_desc = determine_case(supply_config)
    final_energy['case'] = case_num
    final_energy['case_description'] = case_desc

    return final_energy


def load_supply_configuration(
    building_name: str,
    locator: cea.inputlocator.InputLocator,
    config: cea.config.Configuration
) -> Dict:
    """
    Load supply system configuration for a building.

    Returns dict with structure:
    {
        'space_heating': {'scale': 'BUILDING'|'DISTRICT', 'carrier': 'NATURALGAS', 'efficiency': 0.85, ...},
        'hot_water': {...},
        'space_cooling': {...},
        'space_heating_booster': {...} or None,
        'hot_water_booster': {...} or None,
    }

    :param building_name: Name of the building
    :param locator: InputLocator instance
    :param config: Configuration instance
    :return: Supply configuration dict
    """
    if config.final_energy.overwrite_supply_settings:
        # What-if mode: use config parameters
        return load_whatif_supply_configuration(building_name, locator, config)
    else:
        # Production mode: use supply.csv
        # Warn if user has set parameters but overwrite is disabled
        # Booster params are always used (even in production mode), so exclude them from warning
        has_parameters_set = any([
            config.final_energy.supply_type_hs_building,
            config.final_energy.supply_type_hs_district,
            config.final_energy.supply_type_dhw_building,
            config.final_energy.supply_type_dhw_district,
            config.final_energy.supply_type_cs_building,
            config.final_energy.supply_type_cs_district,
        ])

        if has_parameters_set:
            import warnings
            warnings.warn(
                "Supply system parameters are set but 'overwrite-supply-settings' is False. "
                "User selections will be ignored and CEA will use supply.csv instead. "
                "Set 'overwrite-supply-settings = True' to apply your parameter selections.",
                UserWarning
            )

        return load_production_supply_configuration(building_name, locator, config)


def load_production_supply_configuration(
    building_name: str,
    locator: cea.inputlocator.InputLocator,
    config: cea.config.Configuration,
    supply_df: Optional[pd.DataFrame] = None,
    supply_db: 'Optional[Supply]' = None,
) -> Dict:
    """
    Load supply configuration from supply.csv (production mode).

    Callers that load several buildings can pass both tables to read them only once.

    :param building_name: Name of the building
    :param locator: InputLocator instance
    :param config: Configuration instance
    :param supply_df: supply.csv indexed by building name; read when omitted
    :param supply_db: Supply assemblies database; read when omitted
    :return: Supply configuration dict
    """
    from cea.datamanagement.database.assemblies import Supply

    # Read supply.csv
    if supply_df is None:
        supply_df = pd.read_csv(locator.get_building_supply()).set_index('name')
    if building_name not in supply_df.index:
        raise ValueError(f"Building {building_name} not found in Building properties/Supply")

    building_supply = supply_df.loc[building_name]

    # Load supply database
    if supply_db is None:
        supply_db = Supply.from_locator(locator)

    # Get network name from config (if specified)
    network_name = config.final_energy.network_name

    # Initialize supply config dict
    supply_config = {
        'space_heating': None,
        'hot_water': None,
        'space_cooling': None,
        'space_heating_booster': None,
        'hot_water_booster': None,
    }

    # Parse space heating
    if 'supply_type_hs' in building_supply and building_supply['supply_type_hs']:
        supply_config['space_heating'] = parse_supply_assembly(
            building_supply['supply_type_hs'],
            supply_db.heating,
            locator,
            'space_heating',
            network_name
        )

    # Parse hot water (DHW)
    if 'supply_type_dhw' in building_supply and building_supply['supply_type_dhw']:
        supply_config['hot_water'] = parse_supply_assembly(
            building_supply['supply_type_dhw'],
            supply_db.hot_water,
            locator,
            'hot_water',
            network_name
        )

    # Parse space cooling
    if 'supply_type_cs' in building_supply and building_supply['supply_type_cs']:
        supply_config['space_cooling'] = parse_supply_assembly(
            building_supply['supply_type_cs'],
            supply_db.cooling,
            locator,
            'space_cooling',
            network_name
        )

    # Parse booster systems (always building-scale)
    if config.final_energy.hs_booster_type_building:
        assembly_code = config.final_energy.hs_booster_type_building
        if assembly_code and assembly_code in supply_db.heating.index:
            supply_config['space_heating_booster'] = parse_supply_assembly(
                assembly_code,
                supply_db.heating,
                locator,
                'space_heating',
                network_name
            )
            supply_config['space_heating_booster']['network_name'] = network_name

    if config.final_energy.dhw_booster_type_building:
        assembly_code = config.final_energy.dhw_booster_type_building
        if assembly_code and assembly_code in supply_db.hot_water.index:
            supply_config['hot_water_booster'] = parse_supply_assembly(
                assembly_code,
                supply_db.hot_water,
                locator,
                'hot_water',
                network_name
            )
            supply_config['hot_water_booster']['network_name'] = network_name

    return supply_config


def parse_supply_assembly(
    assembly_code: str,
    assembly_df: pd.DataFrame,
    locator: cea.inputlocator.InputLocator,
    service_type: str,  # 'heating', 'hot_water', or 'cooling'
    network_name: Optional[str] = None
) -> Dict:
    """
    Parse an assembly code and return its configuration.

    :param assembly_code: Assembly code (e.g., 'SUPPLY_HEATING_AS3')
    :param assembly_df: Supply assembly DataFrame (from Supply.from_locator())
    :param locator: InputLocator instance
    :param service_type: Type of service
    :param network_name: Network name (required for DISTRICT scale)
    :return: Dict with scale, carrier, efficiency, assembly_code, component_code, network_name
    """
    if assembly_code not in assembly_df.index:
        raise ValueError(f"Assembly {assembly_code} not found in database")

    assembly = assembly_df.loc[assembly_code]

    # Get scale
    scale = assembly['scale']

    def _get_component(col):
        val = assembly.get(col)
        return None if pd.isna(val) or val == '-' else val

    if scale == 'NONE':
        return {
            'scale': 'NONE',
            'carrier': None,
            'efficiency': None,
            'assembly_code': assembly_code,
            'primary_component': None,
            'secondary_component': None,
            'tertiary_component': None,
            'network_name': None,
        }

    # Get component codes at each layer
    primary_component = _get_component('primary_components')
    secondary_component = _get_component('secondary_components')
    tertiary_component = _get_component('tertiary_components')

    if not primary_component:
        raise ValueError(f"Assembly {assembly_code} has no primary component")

    # Load component information from COMPONENTS database
    component_info = load_component_info(primary_component, locator)
    primary_type = component_info.get('type')

    # PV panels generate electricity from irradiance — they are not a supply
    # component for heating, cooling, or DHW services. Electricity supply is
    # handled separately via the solar technology settings and
    # calculate_solar_generation(); it never goes through this assembly path.
    if primary_type == 'PV':
        raise ValueError(
            f"Assembly {assembly_code!r}: primary component {primary_component!r} "
            f"is a photovoltaic panel (type='PV') and cannot be used in a "
            f"heating, cooling, or DHW supply assembly. "
            f"PV generation is configured via the solar technology settings, "
            f"not via supply assemblies."
        )

    # For district systems, carrier is DH or DC, not the plant fuel
    if scale == 'DISTRICT':
        if service_type in ['space_heating', 'hot_water']:
            carrier = 'DH'
        elif service_type == 'space_cooling':
            carrier = 'DC'
        else:
            carrier = 'DH'
        efficiency = None
    else:
        carrier = component_info['carrier']
        efficiency = component_info['efficiency']
        # Thermally-driven devices (e.g. absorption chillers) resolve to
        # carrier=None because their energy source depends on an upstream
        # heat supply — not representable in the building-scale carrier model.
        if carrier is None and primary_type not in ('SC', 'PVT'):
            raise ValueError(
                f"Assembly {assembly_code!r}: primary component {primary_component!r} "
                f"resolved to carrier=None (thermally-driven device). "
                f"Building-scale supply assemblies require a component with a direct "
                f"fuel or electricity carrier. Use a district-scale assembly for "
                f"thermally-driven equipment such as absorption chillers."
            )
        # efficiency=None would crash demand / efficiency downstream.
        if efficiency is None and primary_type not in ('SC', 'PVT'):
            raise ValueError(
                f"Assembly {assembly_code!r}: primary component {primary_component!r} "
                f"resolved to efficiency=None. Ensure the component row contains one "
                f"of: min_eff_rating, min_eff_rating_seasonal, rated_COP_seasonal, "
                f"therm_eff_design, elec_eff_design, or aux_power."
            )

    # When the primary is a solar-thermal component (SC or PVT), the caller
    # needs the secondary component's info too so it can back up the tank
    # when solar output is insufficient. Load it eagerly and stash it on the
    # supply config. We only block on this for building-scale hot-water
    # assemblies — district plants with SC primaries aren't supported.
    secondary_info = None
    if primary_type in ('SC', 'PVT') and secondary_component:
        secondary_info = load_component_info(secondary_component, locator)

    return {
        'scale': scale,
        'carrier': carrier,
        'efficiency': efficiency,
        'type': primary_type,
        'assembly_code': assembly_code,
        'primary_component': primary_component,
        'secondary_component': secondary_component,
        'tertiary_component': tertiary_component,
        'secondary_info': secondary_info,
        'network_name': network_name if scale == 'DISTRICT' else None,
    }


def load_component_info(
    component_code: str,
    locator: cea.inputlocator.InputLocator
) -> Dict:
    """
    Load component information from the COMPONENTS database.

    Fully data-driven: scans every CSV under
    ``COMPONENTS/CONVERSION/`` to find the row for ``component_code``
    and classifies the component purely from its columns (presence of
    ``fuel_code``, ``min_eff_rating_seasonal``, ``aux_power``, etc.).
    User-added component codes and tables work without any Python
    change — see :mod:`cea.technologies.components` for the
    classification rules.

    :param component_code: Component code from the database
        (e.g. ``'BO1'``, ``'HP1'``, ``'OEHR1'``, ``'ACH1'``).
    :param locator: Active :class:`InputLocator`.
    :return: Dict with ``'carrier'`` (carrier name or ``None``) and
        ``'efficiency'`` (float or ``None``). Solar delegation may add a
        ``'type'`` key for SC/PVT branches.
    """
    from cea.technologies.components import load_component_info as _resolve
    return _resolve(component_code, locator)


def derive_plant_config(
    building_configs: Dict,
    network_type: str,
    locator: cea.inputlocator.InputLocator
) -> Optional[Dict]:
    """
    Derive plant configuration from building district supply configs.

    Finds the first DISTRICT-scale building for the given network type and extracts
    primary/secondary/tertiary component codes plus carrier and efficiency for the plant.

    :param building_configs: Dict of building_name → supply config (from configuration.json)
    :param network_type: 'DH' or 'DC'
    :param locator: InputLocator instance
    :return: Plant config dict or None if no district buildings found
    """
    service_keys = ['space_heating', 'hot_water'] if network_type == 'DH' else ['space_cooling']
    carrier_label = 'DH' if network_type == 'DH' else 'DC'

    for supply_cfg in building_configs.values():
        for service_key in service_keys:
            cfg = supply_cfg.get(service_key)
            if not cfg or cfg.get('carrier') != carrier_label:
                continue

            primary_component = cfg.get('primary_component')
            if not primary_component:
                continue

            component_info = load_component_info(primary_component, locator)
            carrier = component_info['carrier']
            efficiency = component_info['efficiency']

            return {
                'network_type': network_type,
                'assembly_code': cfg.get('assembly_code', ''),
                'primary_component': primary_component,
                'secondary_component': cfg.get('secondary_component'),
                'tertiary_component': cfg.get('tertiary_component'),
                'carrier': carrier,
                'efficiency': efficiency,
            }

    return None


def map_fuel_code_to_carrier(fuel_code: str, locator) -> str:
    """
    Map a component's ``fuel_code`` to its carrier name.

    Data-driven: reads the scenario's ``ENERGY_CARRIERS.csv`` and returns
    the carrier named in that row's ``feedstock_file`` column. Users can
    add new fuel codes (and new carriers) by extending that CSV and the
    matching ``FEEDSTOCKS_LIBRARY/{name}.csv`` — no Python change needed.

    :param fuel_code: Fuel code from the component CSV (e.g. ``'Cgas'``,
        ``'Cwbm'``, ``'E230AC'``).
    :param locator: Active :class:`InputLocator` — used to reach the
        scenario's ``ENERGY_CARRIERS.csv``.
    :return: Carrier name (e.g. ``'NATURALGAS'``, ``'WETBIOMASS'``,
        ``'GRID'``).
    """
    from cea.technologies.energy_carriers import carrier_from_fuel_code
    return carrier_from_fuel_code(locator, fuel_code)


def load_whatif_supply_configuration(
    building_name: str,
    locator: cea.inputlocator.InputLocator,
    config: cea.config.Configuration
) -> Dict:
    """
    Load supply configuration from config parameters (what-if mode).

    Logic:
    1. Determine connectivity from connectivity.json (authoritative source)
    2. If connected to DH/DC → require and use the district assembly parameter
    3. If not connected → require and use the building assembly parameter
    4. If the required parameter is not set → raise ValueError (no silent fallback)

    :param building_name: Name of the building
    :param locator: InputLocator instance
    :param config: Configuration instance
    :return: Supply configuration dict
    """
    from cea.datamanagement.database.assemblies import Supply
    from cea.analysis.final_energy.supply_validation import load_network_connectivity

    supply_db = Supply.from_locator(locator)
    network_name = config.final_energy.network_name

    supply_config = {
        'space_heating': None,
        'hot_water': None,
        'space_cooling': None,
        'space_heating_booster': None,
        'hot_water_booster': None,
    }

    # Determine connectivity from connectivity.json (authoritative source)
    dh_buildings: set = set()
    dc_buildings: set = set()
    if network_name:
        try:
            connectivity = load_network_connectivity(locator, network_name)
            dh_buildings = set(
                connectivity.get('networks', {}).get('DH', {}).get('per_building_services', {}).keys()
            )
            dc_buildings = set(
                connectivity.get('networks', {}).get('DC', {}).get('per_building_services', {}).keys()
            )
        except ValueError:
            pass  # No connectivity.json → treat all buildings as standalone

    # Load building's annual demand to skip services with zero demand
    _demand_row = {}
    try:
        demand_df = pd.read_csv(locator.get_total_demand()).set_index('name')
        if building_name in demand_df.index:
            _demand_row = demand_df.loc[building_name].to_dict()
    except Exception:
        pass

    def _has_demand(col):
        return float(_demand_row.get(col, 1.0)) > 0.0

    def select_assembly(building_assembly, district_assembly, is_connected, param_building, param_district):
        if is_connected:
            if not district_assembly:
                raise ValueError(
                    f"Building '{building_name}' is connected to the district network "
                    f"but '{param_district}' is not set.\n\n"
                    f"Please specify a district-scale assembly in the what-if settings."
                )
            return district_assembly
        else:
            if not building_assembly:
                raise ValueError(
                    f"Building '{building_name}' is not connected to the district network "
                    f"but '{param_building}' is not set.\n\n"
                    f"Please specify a building-scale assembly in the what-if settings."
                )
            return building_assembly

    # Space heating — skip if building has no space heating demand
    if _has_demand('Qhs_sys_MWhyr'):
        assembly_code = select_assembly(
            config.final_energy.supply_type_hs_building,
            config.final_energy.supply_type_hs_district,
            building_name in dh_buildings,
            'supply-type-hs-building',
            'supply-type-hs-district'
        )
        if assembly_code and assembly_code in supply_db.heating.index:
            supply_config['space_heating'] = parse_supply_assembly(
                assembly_code, supply_db.heating, locator, 'space_heating', network_name
            )

    # Hot water (DHW) — uses DH network; skip if no hot water demand
    if _has_demand('Qww_sys_MWhyr'):
        assembly_code = select_assembly(
            config.final_energy.supply_type_dhw_building,
            config.final_energy.supply_type_dhw_district,
            building_name in dh_buildings,
            'supply-type-dhw-building',
            'supply-type-dhw-district'
        )
        if assembly_code and assembly_code in supply_db.hot_water.index:
            supply_config['hot_water'] = parse_supply_assembly(
                assembly_code, supply_db.hot_water, locator, 'hot_water', network_name
            )

    # Space cooling — skip if no cooling demand
    if _has_demand('Qcs_sys_MWhyr'):
        assembly_code = select_assembly(
            config.final_energy.supply_type_cs_building,
            config.final_energy.supply_type_cs_district,
            building_name in dc_buildings,
            'supply-type-cs-building',
            'supply-type-cs-district'
        )
        if assembly_code and assembly_code in supply_db.cooling.index:
            supply_config['space_cooling'] = parse_supply_assembly(
                assembly_code, supply_db.cooling, locator, 'space_cooling', network_name
            )

    # Boosters (always building-scale, same as production mode)
    if config.final_energy.hs_booster_type_building:
        assembly_code = config.final_energy.hs_booster_type_building
        if assembly_code and assembly_code in supply_db.heating.index:
            supply_config['space_heating_booster'] = parse_supply_assembly(
                assembly_code, supply_db.heating, locator, 'space_heating', network_name
            )
            supply_config['space_heating_booster']['network_name'] = network_name

    if config.final_energy.dhw_booster_type_building:
        assembly_code = config.final_energy.dhw_booster_type_building
        if assembly_code and assembly_code in supply_db.hot_water.index:
            supply_config['hot_water_booster'] = parse_supply_assembly(
                assembly_code, supply_db.hot_water, locator, 'hot_water', network_name
            )
            supply_config['hot_water_booster']['network_name'] = network_name

    return supply_config


def load_district_heating_data(
    building_name: str,
    network_name: str,
    locator: cea.inputlocator.InputLocator
) -> pd.DataFrame:
    """
    Load district heating consumption from thermal-network results.

    :param building_name: Name of the building
    :param network_name: Network layout name
    :param locator: InputLocator instance
    :return: DataFrame with columns: DH_hs_kWh, DH_ww_kWh
    """
    # Read substation file
    substation_file = locator.get_thermal_network_substation_results_file(
        building_name, 'DH', network_name
    )

    if not os.path.exists(substation_file):
        raise FileNotFoundError(
            f"District heating substation file not found for building {building_name}: {substation_file}\n"
            f"Please run {tool_ref('network-layout')} and {tool_ref('thermal-network')} first."
        )

    substation_df = pd.read_csv(substation_file)

    # Convert from W to kWh (Watts are hourly averages, so W = Wh for hourly data)
    result = pd.DataFrame({
        'DH_hs_kWh': substation_df['Qhs_dh_W'] / 1000.0,
        'DH_ww_kWh': substation_df['Qww_dh_W'] / 1000.0,
    })

    return result


def load_district_cooling_data(
    building_name: str,
    network_name: str,
    locator: cea.inputlocator.InputLocator
) -> pd.DataFrame:
    """
    Load district cooling consumption from thermal-network results.

    :param building_name: Name of the building
    :param network_name: Network layout name
    :param locator: InputLocator instance
    :return: DataFrame with columns: DC_cs_kWh, DC_cdata_kWh, DC_cre_kWh
    """
    # Read substation file
    substation_file = locator.get_thermal_network_substation_results_file(
        building_name, 'DC', network_name
    )

    if not os.path.exists(substation_file):
        raise FileNotFoundError(
            f"District cooling substation file not found for building {building_name}: {substation_file}\n"
            f"Please run {tool_ref('network-layout')} and {tool_ref('thermal-network')} first."
        )

    substation_df = pd.read_csv(substation_file)

    # Convert from W to kWh
    result = pd.DataFrame({
        'DC_cs_kWh': substation_df['Qcs_dc_W'] / 1000.0,
        'DC_cdata_kWh': substation_df['Qcdata_dc_W'] / 1000.0,
        'DC_cre_kWh': substation_df['Qcre_dc_W'] / 1000.0,
    })

    return result


def load_booster_data(
    building_name: str,
    network_name: str,
    service: str,  # 'hs' or 'dhw'
    locator: cea.inputlocator.InputLocator
) -> pd.DataFrame:
    """
    Load booster system demand from thermal-network booster results.

    :param building_name: Name of the building
    :param network_name: Network layout name
    :param service: 'hs' (space heating) or 'dhw' (hot water)
    :param locator: InputLocator instance
    :return: DataFrame with columns: Qhs_booster_kWh or Qww_booster_kWh
    """
    # Read substation file (booster data is in the same file as DH data)
    substation_file = locator.get_thermal_network_substation_results_file(
        building_name, 'DH', network_name
    )

    if not os.path.exists(substation_file):
        raise FileNotFoundError(
            f"District heating substation file not found for building {building_name}: {substation_file}\n"
            f"Please run {tool_ref('network-layout')} and {tool_ref('thermal-network')} first."
        )

    substation_df = pd.read_csv(substation_file)

    # Extract booster columns and convert from W to kWh
    if service == 'hs':
        result = pd.DataFrame({
            'Qhs_booster_kWh': substation_df['Qhs_booster_W'] / 1000.0
        })
    elif service == 'dhw':
        result = pd.DataFrame({
            'Qww_booster_kWh': substation_df['Qww_booster_W'] / 1000.0
        })
    else:
        raise ValueError(f"Invalid service type: {service}. Must be 'hs' or 'dhw'")

    return result


def validate_district_assembly_consistency(
    building_configs: Dict[str, Dict],
    locator: cea.inputlocator.InputLocator
) -> None:
    """
    Validate that all buildings connected to district use the same assembly,
    and that the hs and dhw assemblies reference the same equipment components.

    :param building_configs: Dict of building_name -> supply_configuration
    :param locator: InputLocator instance (for component-level cross-check)
    """
    from cea.analysis.final_energy.supply_validation import validate_component_levels_match

    hs_assemblies = set()
    dhw_assemblies = set()
    cs_assemblies = set()

    for building_name, cfg in building_configs.items():
        if cfg.get('space_heating') and cfg['space_heating']['scale'] == 'DISTRICT':
            hs_assemblies.add(cfg['space_heating']['assembly_code'])

        if cfg.get('hot_water') and cfg['hot_water']['scale'] == 'DISTRICT':
            dhw_assemblies.add(cfg['hot_water']['assembly_code'])

        if cfg.get('space_cooling') and cfg['space_cooling']['scale'] == 'DISTRICT':
            cs_assemblies.add(cfg['space_cooling']['assembly_code'])

    if len(hs_assemblies) > 1:
        raise ValueError(
            f"Multiple district heating assembly types detected for space heating: {hs_assemblies}\n"
            f"All buildings in a district heating network must use the same assembly.\n"
            f"Please select only one assembly in supply-type-hs-district."
        )

    if len(dhw_assemblies) > 1:
        raise ValueError(
            f"Multiple district heating assembly types detected for domestic hot water: {dhw_assemblies}\n"
            f"All buildings in a district heating network must use the same assembly.\n"
            f"Please select only one assembly in supply-type-dhw-district."
        )

    if len(cs_assemblies) > 1:
        raise ValueError(
            f"Multiple district cooling assembly types detected: {cs_assemblies}\n"
            f"All buildings in a district cooling network must use the same assembly.\n"
            f"Please select only one assembly in supply-type-cs-district."
        )

    # Cross-check: hs and dhw assemblies must reference the same equipment components
    # (the district plant is one physical installation serving both services)
    if hs_assemblies and dhw_assemblies:
        validate_component_levels_match(
            next(iter(hs_assemblies)),
            next(iter(dhw_assemblies)),
            locator
        )



def determine_case(supply_config: Dict) -> Tuple[float, str]:
    """
    Determine case number and description based on supply configuration.

    Case definitions (from IMPLEMENTATION_PLAN.md):
    1: Standalone (all services building-scale)
    2: DH + DC (both heating and cooling from district)
    3: DH only (district heating + standalone cooling)
    4: DC only (standalone heating + district cooling)
    4.01: DC + booster for space heating
    4.02: DC + booster for hot water
    4.03: DC + booster for both
    5: District plant (energy producer)

    :param supply_config: Supply configuration dict
    :return: (case_number, case_description)
    """
    hs_district = bool(supply_config['space_heating']) and supply_config['space_heating']['scale'] == 'DISTRICT'
    dhw_district = bool(supply_config['hot_water']) and supply_config['hot_water']['scale'] == 'DISTRICT'
    cs_district = bool(supply_config['space_cooling']) and supply_config['space_cooling']['scale'] == 'DISTRICT'

    hs_booster = supply_config['space_heating_booster'] is not None
    dhw_booster = supply_config['hot_water_booster'] is not None

    # Determine case
    if hs_district and dhw_district and cs_district:
        return (2, "DH + DC (centralised heating + cooling)")
    elif hs_district and dhw_district and not cs_district:
        return (3, "DH only (centralised heating + standalone cooling)")
    elif not hs_district and not dhw_district and cs_district:
        if hs_booster and dhw_booster:
            return (4.03, "DC + booster for both space heating and hot water")
        elif hs_booster:
            return (4.01, "DC + booster for space heating")
        elif dhw_booster:
            return (4.02, "DC + booster for hot water")
        else:
            return (4, "DC only (standalone heating + centralised cooling)")
    else:
        return (1, "Standalone (all services)")


def calculate_plant_final_energy(
    network_name: str,
    network_type: str,
    plant_name: str,
    locator: cea.inputlocator.InputLocator,
    config: cea.config.Configuration,
    plant_config: Optional[Dict] = None
) -> pd.DataFrame:
    """
    Calculate hourly final energy consumption for one district plant.

    :param network_name: Network layout name (e.g., 'xxx')
    :param network_type: 'DH' (district heating) or 'DC' (district cooling)
    :param plant_name: Plant node name from shapefile (e.g., 'NODE_001')
    :param locator: InputLocator instance
    :param config: Configuration instance
    :return: DataFrame with 8760 rows and carrier columns
    """
    # Step 1: Read plant thermal load
    network_folder = locator.get_output_thermal_network_type_folder(network_type, network_name)

    if network_type == 'DH':
        plant_load_file = os.path.join(network_folder, f'DH_{network_name}_plant_thermal_load_kW.csv')
    elif network_type == 'DC':
        plant_load_file = os.path.join(network_folder, f'DC_{network_name}_plant_thermal_load_kW.csv')
    else:
        raise ValueError(f"Unknown network type: {network_type}")

    if not os.path.exists(plant_load_file):
        raise FileNotFoundError(
            f"Plant thermal load file not found: {plant_load_file}\n"
            f"Please run {tool_ref('network-layout')} and {tool_ref('thermal-network')} first."
        )

    plant_load_df = pd.read_csv(plant_load_file)

    # Convert kW to kWh (hourly average power -> hourly energy)
    thermal_load_kWh = plant_load_df['thermal_load_kW'].values

    # Step 2: Read plant pumping load
    if network_type == 'DH':
        pumping_file = os.path.join(network_folder, f'DH_{network_name}_plant_pumping_load_kW.csv')
    else:
        pumping_file = os.path.join(network_folder, f'DC_{network_name}_plant_pumping_load_kW.csv')

    if os.path.exists(pumping_file):
        pumping_df = pd.read_csv(pumping_file)
        # Use total pressure loss as pumping load
        pumping_load_kWh = pumping_df['pressure_loss_total_kW'].values
    else:
        pumping_load_kWh = np.zeros(len(thermal_load_kWh))

    # Step 3: Get plant equipment configuration from building district configs
    if not plant_config:
        raise ValueError(
            f"No plant configuration found for {network_type} plant '{plant_name}'. "
            "Ensure district buildings are configured with a DISTRICT-scale supply assembly."
        )
    plant_carrier = plant_config['carrier']
    plant_efficiency = plant_config['efficiency']

    # Step 4: Calculate final energy consumption
    # Plant fuel/electricity = thermal load / efficiency
    final_energy_kWh = thermal_load_kWh / plant_efficiency

    # Step 5: Create output dataframe
    # Generate date column (assuming standard 8760 hours)
    import datetime
    start_date = datetime.datetime(2011, 1, 1)
    dates = [start_date + datetime.timedelta(hours=i) for i in range(len(thermal_load_kWh))]

    result = pd.DataFrame({
        'date': [d.strftime('%Y-%m-%d %H:%M:%S') for d in dates],
        'thermal_load_kWh': thermal_load_kWh,
        'pumping_load_kWh': pumping_load_kWh,
    })

    # Add primary component carrier column (includes network_type to avoid collision
    # when a plant serves both DH and DC with the same carrier, e.g. GRID)
    result[f'plant_primary_{network_type}_{plant_carrier}_kWh'] = final_energy_kWh

    # Add tertiary component carrier column (e.g. cooling tower fan electricity)
    from cea.technologies.energy_carriers import electricity_carrier
    elec = electricity_carrier(locator)
    tertiary_component = plant_config.get('tertiary_component')
    if tertiary_component and tertiary_component.startswith('CT'):
        from cea.technologies.cooling_tower import calc_CT_const
        ct_info = load_component_info(tertiary_component, locator)
        heat_rejected_kWh = thermal_load_kWh + final_energy_kWh
        ct_fan_kWh, _ = calc_CT_const(heat_rejected_kWh, ct_info['efficiency'])
        ct_carrier = ct_info['carrier'] or elec
        result[f'plant_tertiary_{network_type}_{ct_carrier}_kWh'] = ct_fan_kWh

    # Add pumping electricity
    result[f'plant_pumping_{network_type}_{elec}_kWh'] = pumping_load_kWh

    # Add metadata
    result['scale'] = 'DISTRICT'
    result['plant_name'] = plant_name
    result['network_name'] = network_name
    result['network_type'] = network_type

    return result


def aggregate_buildings_summary(
    building_dfs: Dict[str, pd.DataFrame],
    plant_dfs: Dict[str, pd.DataFrame],
    locator: cea.inputlocator.InputLocator
) -> pd.DataFrame:
    """
    Aggregate hourly data to annual summary (final_energy_buildings.csv).

    :param building_dfs: Dict of building_name -> final_energy DataFrame
    :param plant_dfs: Dict of plant_name -> final_energy DataFrame
    :param locator: InputLocator instance
    :return: Summary DataFrame with one row per building/plant
    """
    import geopandas as gpd

    # Read building metadata
    zone_gdf = gpd.read_file(locator.get_zone_geometry())
    zone_gdf = zone_gdf.set_index('name')

    # Read total demand for GFA
    total_demand_df = pd.read_csv(locator.get_total_demand()).set_index('name')

    summary_rows = []

    # Process buildings
    for building_name, df in building_dfs.items():
        # Get building metadata
        if building_name in zone_gdf.index:
            geom = zone_gdf.loc[building_name, 'geometry']
            x_coord = geom.centroid.x
            y_coord = geom.centroid.y
        else:
            x_coord = None
            y_coord = None

        GFA_m2 = total_demand_df.loc[building_name, 'GFA_m2'] if building_name in total_demand_df.index else None

        # Sum demand columns (kWh -> MWh)
        Qhs_sys_MWh = df['Qhs_sys_kWh'].sum() / 1000.0
        Qww_sys_MWh = df['Qww_sys_kWh'].sum() / 1000.0
        Qcs_sys_MWh = df['Qcs_sys_kWh'].sum() / 1000.0
        E_sys_MWh = df['E_sys_kWh'].sum() / 1000.0

        # Sum carrier columns by carrier (kWh -> MWh); TOTAL counts consumption only.
        carrier_totals = {}
        consumption_MWh = 0.0
        for col in df.columns:
            classified = classify_carrier_column(col)
            if classified is None:
                continue
            carrier, is_consumption = classified
            col_MWh = df[col].sum() / 1000.0
            carrier_totals[carrier] = carrier_totals.get(carrier, 0.0) + col_MWh
            if is_consumption:
                consumption_MWh += col_MWh

        # Calculate peak demand
        total_demand_kW = df['Qhs_sys_kWh'] + df['Qww_sys_kWh'] + df['Qcs_sys_kWh'] + df['E_sys_kWh']
        peak_idx = total_demand_kW.idxmax()
        peak_demand_kW = total_demand_kW.iloc[peak_idx] if len(total_demand_kW) > 0 else 0.0
        peak_datetime = df.loc[peak_idx, 'date'] if len(total_demand_kW) > 0 else None

        # Get case info
        scale = df['scale'].iloc[0] if 'scale' in df.columns else 'BUILDING'
        case = df['case'].iloc[0] if 'case' in df.columns else None
        case_description = df['case_description'].iloc[0] if 'case_description' in df.columns else None

        # Build row
        row = {
            'name': building_name,
            'type': 'building',
            'GFA_m2': GFA_m2,
            'x_coord': x_coord,
            'y_coord': y_coord,
            'scale': scale,
            'case': case,
            'case_description': case_description,
            'Qhs_sys_MWh': Qhs_sys_MWh,
            'Qww_sys_MWh': Qww_sys_MWh,
            'Qcs_sys_MWh': Qcs_sys_MWh,
            'E_sys_MWh': E_sys_MWh,
        }

        # Carrier columns delivered to services. Data-driven via
        # ENERGY_CARRIERS.csv; union in the routing-only carriers (DH,
        # DC) and SOLAR (on-site solar-thermal delivered to DHW via the
        # SC-DHW dispatch, booked as `Qww_sys_SOLAR_kWh`), which aren't
        # ``feedstock_file`` entries. Legacy solar PV/PVT electricity
        # offsets are still tracked separately via the emissions
        # offset path, not here.
        #
        # ``_DECLARED_CARRIER_CODES`` is unioned in so every column the
        # schema (`get_final_energy_buildings_file` in `cea/schemas.yml`)
        # declares is always written — zero-filled for carriers the
        # scenario's database doesn't include. Without this, KPIs and
        # other consumers reading the schema's columns hit silent
        # missing-column errors when (e.g.) a district has no PV.
        from cea.technologies.energy_carriers import available_carriers
        all_carriers = (
            available_carriers(locator) | {'DH', 'DC', 'SOLAR'} | _DECLARED_CARRIER_CODES
        )
        for carrier in sorted(all_carriers):
            row[f'{carrier}_MWh'] = carrier_totals.get(carrier, 0.0)

        # The total declared in `cea/schemas.yml`: final energy *consumed*. On-site
        # generation (PV, SOLAR from panels) has its own columns and is not added in.
        row['TOTAL_MWh'] = consumption_MWh

        row['peak_demand_kW'] = peak_demand_kW
        row['peak_datetime'] = peak_datetime

        summary_rows.append(row)

    # Process plants
    for plant_key, df in plant_dfs.items():
        # Parse plant key: "DH_NODE5" or "DC_NODE1"
        parts = plant_key.split('_', 1)
        if len(parts) == 2:
            network_type = parts[0]
            plant_name = parts[1]
        else:
            plant_name = plant_key
            network_type = df['network_type'].iloc[0] if 'network_type' in df.columns else 'UNKNOWN'

        # Get plant metadata
        network_name = df['network_name'].iloc[0] if 'network_name' in df.columns else None

        # Get plant coordinates from network nodes.shp
        x_coord = None
        y_coord = None
        if network_name:
            try:
                nodes_file = locator.get_network_layout_nodes_shapefile(network_type, network_name)
                if os.path.exists(nodes_file):
                    nodes_gdf = gpd.read_file(nodes_file)
                    plant_node = nodes_gdf[nodes_gdf['name'] == plant_name]
                    if not plant_node.empty:
                        geom = plant_node.iloc[0]['geometry']
                        x_coord = geom.x
                        y_coord = geom.y
            except Exception:
                pass  # Coordinates not critical, can be None

        # Sum thermal load
        thermal_load_MWh = df['thermal_load_kWh'].sum() / 1000.0 if 'thermal_load_kWh' in df.columns else 0.0
        pumping_MWh = df['pumping_load_kWh'].sum() / 1000.0 if 'pumping_load_kWh' in df.columns else 0.0

        # Calculate peak demand (thermal + pumping)
        thermal_load_kW = df['thermal_load_kWh'] if 'thermal_load_kWh' in df.columns else pd.Series([0] * len(df))
        pumping_load_kW = df['pumping_load_kWh'] if 'pumping_load_kWh' in df.columns else pd.Series([0] * len(df))
        total_load_kW = thermal_load_kW + pumping_load_kW

        if len(total_load_kW) > 0 and total_load_kW.max() > 0:
            peak_idx = total_load_kW.idxmax()
            peak_demand_kW = total_load_kW.iloc[peak_idx]
            peak_datetime = df.loc[peak_idx, 'date'] if 'date' in df.columns else None
        else:
            peak_demand_kW = 0.0
            peak_datetime = None

        # Sum carrier columns by type
        carrier_totals = {}
        for col in df.columns:
            if col.endswith('_kWh') and col not in ['thermal_load_kWh', 'pumping_load_kWh']:
                # Extract carrier from column name
                # Format: plant_{role}_{NT}_{CARRIER}_kWh -> CARRIER is parts[-2]
                # e.g. plant_primary_DH_NATURALGAS_kWh, plant_pumping_DH_GRID_kWh
                parts_col = col[:-len('_kWh')].split('_')
                carrier = parts_col[-1] if len(parts_col) >= 4 else None
                if not carrier:
                    continue
                if carrier not in carrier_totals:
                    carrier_totals[carrier] = 0.0
                carrier_totals[carrier] += df[col].sum() / 1000.0  # kWh -> MWh

        # Build row
        row = {
            'name': plant_name,
            'type': 'plant',
            'GFA_m2': 0,  # Not applicable for plants
            'x_coord': x_coord,
            'y_coord': y_coord,
            'scale': 'DISTRICT',
            'case': 5,  # Case 5: District plant
            'case_description': f'{network_type} plant',
            'Qhs_sys_MWh': thermal_load_MWh if network_type == 'DH' else 0.0,
            'Qww_sys_MWh': 0.0,
            'Qcs_sys_MWh': thermal_load_MWh if network_type == 'DC' else 0.0,
            'E_sys_MWh': pumping_MWh,
        }

        # Carrier columns delivered to services. See building loop above
        # for why DH/DC/SOLAR/_DECLARED_CARRIER_CODES are all unioned in
        # — keeps the column set identical between building and plant
        # rows so the resulting DataFrame's columns match the schema
        # declaration regardless of which carriers a given run uses.
        from cea.technologies.energy_carriers import available_carriers
        all_carriers = (
            available_carriers(locator) | {'DH', 'DC', 'SOLAR'} | _DECLARED_CARRIER_CODES
        )
        for carrier in sorted(all_carriers):
            row[f'{carrier}_MWh'] = carrier_totals.get(carrier, 0.0)

        # Same TOTAL_MWh rollup the building loop writes — keeps
        # plant + building rows column-aligned and matches the
        # `get_final_energy_buildings_file` schema.
        row['TOTAL_MWh'] = sum(carrier_totals.values())

        row['peak_demand_kW'] = peak_demand_kW
        row['peak_datetime'] = peak_datetime

        summary_rows.append(row)

    # Create summary DataFrame
    summary_df = pd.DataFrame(summary_rows)

    return summary_df


def _parse_plant_column(col: str) -> Optional[Tuple[str, str]]:
    """``(network_type, carrier)`` of a plant carrier column, else ``None``.

    Format: ``plant_{primary|tertiary|pumping}_{NT}_{CARRIER}_kWh``, e.g.
    ``plant_pumping_DH_GRID_kWh``; the carrier code may itself contain underscores.
    """
    parts = col.split('_')
    if len(parts) < 5 or parts[0] != 'plant' or parts[-1] != 'kWh':
        return None
    return parts[2], '_'.join(parts[3:-1])


def create_hourly_timeseries_aggregation(
    building_dfs: Dict[str, pd.DataFrame],
    plant_dfs: Dict[str, pd.DataFrame],
    plant_supplied_types: Optional[Set[str]] = None,
) -> pd.DataFrame:
    """
    Aggregate all buildings + plants into hourly timeseries (8760 rows).

    Output columns match final_energy_buildings.csv structure but with hourly data:
    - date: timestamp for each hour
    - Qhs_sys_kWh: total space heating demand
    - Qww_sys_kWh: total DHW demand
    - Qcs_sys_kWh: total cooling demand
    - E_sys_kWh: total electricity demand
    - NATURALGAS_kWh: total natural gas consumption
    - GRID_kWh: total grid electricity
    - DH_kWh: total district heating delivered to buildings
    - DC_kWh: total district cooling delivered to buildings
    - SOLAR_kWh: total solar thermal generation
    - SOLAR_DHW_kWh: net solar thermal energy delivered to DHW across buildings (from Qww_sys_SOLAR_kWh)
    - PV_kWh: total solar electrical generation
    - TOTAL_kWh: final energy entering the district. Each network type (DH / DC) is counted once:
      at the plant (its fuel and electricity) when every plant of that type has results, else at
      the buildings (their DH / DC). A partly computed network keeps the buildings' DH / DC in the
      total and leaves its plants' fuel out of it, so heat is neither dropped nor counted twice.

    :param building_dfs: Dict of building_name -> final_energy DataFrame (8760 rows each)
    :param plant_dfs: Dict of plant_name -> final_energy DataFrame (8760 rows each)
    :param plant_supplied_types: Network types whose plants all have results. ``None`` means every
        network type found in the plant columns.
    :return: Aggregated DataFrame with 8760 rows
    """
    if not building_dfs:
        raise ValueError("No building data to aggregate")

    # Start with first building's date column
    first_building_df = list(building_dfs.values())[0]
    aggregated = pd.DataFrame({'date': first_building_df['date']})

    # Initialize all possible columns with zeros
    demand_columns = ['Qhs_sys_kWh', 'Qww_sys_kWh', 'Qcs_sys_kWh', 'E_sys_kWh']
    for col in demand_columns:
        aggregated[col] = 0.0
    # Every carrier the schema declares, zero-filled (see `_DECLARED_CARRIER_CODES`)
    for carrier in sorted(_DECLARED_CARRIER_CODES):
        aggregated[f'{carrier}_kWh'] = 0.0
    aggregated['SOLAR_DHW_kWh'] = 0.0

    # Final energy consumed, hour by hour (on-site generation excluded)
    consumption_kWh = pd.Series(0.0, index=aggregated.index)
    plant_columns = {
        col: parts for df in plant_dfs.values() for col in df.columns
        if (parts := _parse_plant_column(col)) is not None
    }
    if plant_supplied_types is None:
        plant_supplied_types = {network_type for network_type, _ in plant_columns.values()}

    # Aggregate building data
    for building_name, df in building_dfs.items():
        # Sum demand columns
        for col in demand_columns:
            if col in df.columns:
                aggregated[col] += df[col].fillna(0)
        if 'Qww_sys_SOLAR_kWh' in df.columns:
            aggregated['SOLAR_DHW_kWh'] += df['Qww_sys_SOLAR_kWh'].fillna(0)

        # Sum carrier columns by carrier type (not by service)
        for col in df.columns:
            classified = classify_carrier_column(col)
            if classified is None:
                continue
            carrier, is_consumption = classified
            carrier_col = f'{carrier}_kWh'
            if carrier_col not in aggregated.columns:
                aggregated[carrier_col] = 0.0
            hourly = df[col].fillna(0)
            aggregated[carrier_col] += hourly
            if is_consumption and carrier not in plant_supplied_types:
                consumption_kWh += hourly

    # Aggregate plant data
    for plant_name, df in plant_dfs.items():
        # Plants contribute to carrier columns only (no demand columns)
        for col in df.columns:
            if col not in plant_columns:
                continue
            network_type, carrier = plant_columns[col]
            carrier_col = f"{carrier}_kWh"
            if carrier_col not in aggregated.columns:
                aggregated[carrier_col] = 0.0
            hourly = df[col].fillna(0)
            aggregated[carrier_col] += hourly
            if network_type in plant_supplied_types:
                consumption_kWh += hourly  # plants consume their fuel

    # Total final energy consumed (schema: TOTAL_kWh); on-site generation is not added in
    aggregated['TOTAL_kWh'] = consumption_kWh

    return aggregated


def create_final_energy_breakdown(
    building_dfs: Dict[str, pd.DataFrame],
    plant_dfs: Dict[str, pd.DataFrame],
    building_configs: Dict[str, Dict],
    locator: cea.inputlocator.InputLocator,
    config: cea.config.Configuration
) -> pd.DataFrame:
    """
    Create detailed carrier breakdown by service (final_energy.csv).

    :param building_dfs: Dict of building_name -> final_energy DataFrame
    :param plant_dfs: Dict of plant_name -> final_energy DataFrame
    :param building_configs: Dict of building_name -> supply_configuration
    :param locator: InputLocator instance
    :param config: Configuration instance
    :return: Breakdown DataFrame with multiple rows per building/plant
    """
    breakdown_rows = []

    # Service mapping
    service_map = {
        'space_heating': {
            'demand_col': 'Qhs_sys_kWh',
            'prefix': 'Qhs_sys',
        },
        'hot_water': {
            'demand_col': 'Qww_sys_kWh',
            'prefix': 'Qww_sys',
        },
        'space_cooling': {
            'demand_col': 'Qcs_sys_kWh',
            'prefix': 'Qcs_sys',
        },
        'electricity': {
            'demand_col': 'E_sys_kWh',
            'prefix': 'E_sys',
        },
    }

    # Process buildings
    for building_name, df in building_dfs.items():
        supply_config = building_configs.get(building_name, {})

        # Process each service
        for service_key, service_info in service_map.items():
            service_config = supply_config.get(service_key)

            if not service_config or service_config['scale'] == 'NONE':
                continue

            demand_col = service_info['demand_col']
            prefix = service_info['prefix']

            # Find carrier column
            carrier = service_config['carrier']
            carrier_col = f'{prefix}_{carrier}_kWh'

            if carrier_col not in df.columns:
                # Try alternative column names for district systems
                # District systems may use simplified names like Qhs_sys_DH_kWh
                continue

            # Calculate annual totals (kWh -> MWh)
            annual_demand_MWh = df[demand_col].sum() / 1000.0
            annual_final_energy_MWh = df[carrier_col].sum() / 1000.0

            # Calculate peaks
            peak_demand_idx = df[demand_col].idxmax()
            peak_demand_kW = df.loc[peak_demand_idx, demand_col] if len(df) > 0 else 0.0
            peak_final_energy_kW = df.loc[peak_demand_idx, carrier_col] if len(df) > 0 else 0.0
            peak_datetime = df.loc[peak_demand_idx, 'date'] if len(df) > 0 else None

            # Determine component type from component code
            component_code = service_config.get('component_code')
            if component_code:
                if component_code.startswith('BO'):
                    component_type = 'Boiler'
                elif component_code.startswith('HP'):
                    component_type = 'HeatPump'
                elif component_code.startswith('CH'):
                    component_type = 'VapourCompressionChiller'
                else:
                    component_type = 'Unknown'
            else:
                component_type = None

            # Build row
            row = {
                'name': building_name,
                'type': 'building',
                'scale': service_config['scale'],
                'service': service_key,
                'demand_column': demand_col,
                'carrier': carrier,
                'assembly_code': service_config.get('assembly_code'),
                'component_code': component_code,
                'component_type': component_type,
                'efficiency': service_config.get('efficiency'),
                'annual_demand_MWh': annual_demand_MWh,
                'annual_final_energy_MWh': annual_final_energy_MWh,
                'peak_demand_kW': peak_demand_kW,
                'peak_final_energy_kW': peak_final_energy_kW,
                'peak_datetime': peak_datetime,
            }

            breakdown_rows.append(row)

        # Process booster systems if present
        # Check both configured boosters and auto-detected boosters
        for booster_col in df.columns:
            if '_booster_' in booster_col and booster_col.endswith('_kWh'):
                annual_final_energy_MWh = df[booster_col].sum() / 1000.0
                if annual_final_energy_MWh > 0:
                    # Parse column name: Qhs_booster_NATURALGAS_kWh or Qww_booster_NATURALGAS_kWh
                    parts = booster_col.split('_')
                    if parts[0] == 'Qhs':
                        service = 'space_heating_booster'
                        demand_col = 'Qhs_booster_kWh'
                    elif parts[0] == 'Qww':
                        service = 'hot_water_booster'
                        demand_col = 'Qww_booster_kWh'
                    else:
                        continue

                    # Extract carrier from column name
                    carrier = parts[2]  # NATURALGAS, GRID, etc.

                    # Get booster config if available (what-if mode)
                    booster_config = supply_config.get(service)
                    if booster_config:
                        assembly_code = booster_config.get('assembly_code')
                        component_code = booster_config.get('component_code')
                        efficiency = booster_config.get('efficiency')
                    else:
                        # Auto-detected booster (production mode)
                        assembly_code = 'AUTO_DETECTED'
                        component_code = None
                        efficiency = 0.85  # Default

                    row = {
                        'name': building_name,
                        'type': 'building',
                        'scale': 'BUILDING',
                        'service': service,
                        'demand_column': demand_col,
                        'carrier': carrier,
                        'assembly_code': assembly_code,
                        'component_code': component_code,
                        'component_type': 'Booster',
                        'efficiency': efficiency,
                        'annual_demand_MWh': None,  # Booster demand is derived from network temp delta
                        'annual_final_energy_MWh': annual_final_energy_MWh,
                        'peak_demand_kW': None,
                        'peak_final_energy_kW': None,
                        'peak_datetime': None,
                    }
                    breakdown_rows.append(row)

    # Process plants
    for plant_key, df in plant_dfs.items():
        # Parse plant key: "DH_NODE5" or "DC_NODE1"
        parts = plant_key.split('_', 1)
        if len(parts) == 2:
            plant_name = parts[1]
        else:
            plant_name = plant_key

        # Process heating/cooling carrier
        for col in df.columns:
            if col.startswith('plant_primary_') or col.startswith('plant_tertiary_'):
                # Extract carrier: plant_primary_DH_NATURALGAS_kWh -> NATURALGAS
                parts_col = col.split('_')
                if len(parts_col) >= 4:
                    carrier = parts_col[3]
                    role = parts_col[1]  # 'primary' or 'tertiary'
                elif len(parts_col) >= 3:
                    carrier = parts_col[2]
                    role = parts_col[1]

                    annual_final_energy_MWh = df[col].sum() / 1000.0

                    if annual_final_energy_MWh > 0:
                        row = {
                            'name': plant_name,
                            'type': 'plant',
                            'scale': 'DISTRICT',
                            'service': f'plant_{role}',
                            'demand_column': 'thermal_load_kWh',
                            'carrier': carrier,
                            'assembly_code': None,
                            'component_code': None,
                            'component_type': role,
                            'efficiency': None,
                            'annual_demand_MWh': df['thermal_load_kWh'].sum() / 1000.0 if 'thermal_load_kWh' in df.columns else None,
                            'annual_final_energy_MWh': annual_final_energy_MWh,
                            'peak_demand_kW': None,
                            'peak_final_energy_kW': None,
                            'peak_datetime': None,
                        }
                        breakdown_rows.append(row)

        # Process pumping electricity (column: plant_pumping_{NT}_{elec}_kWh)
        from cea.technologies.energy_carriers import electricity_carrier
        elec = electricity_carrier(locator)
        pumping_suffix = f'_{elec}_kWh'
        pumping_col = next((c for c in df.columns if c.startswith('plant_pumping_') and c.endswith(pumping_suffix)), None)
        if pumping_col is not None:
            annual_pumping_MWh = df[pumping_col].sum() / 1000.0
            if annual_pumping_MWh > 0:
                row = {
                    'name': plant_name,
                    'type': 'plant',
                    'scale': 'DISTRICT',
                    'service': 'plant_pumping',
                    'demand_column': 'pumping_load_kWh',
                    'carrier': elec,
                    'assembly_code': None,
                    'component_code': None,
                    'component_type': 'Pump',
                    'efficiency': 1.0,
                    'annual_demand_MWh': df['pumping_load_kWh'].sum() / 1000.0 if 'pumping_load_kWh' in df.columns else None,
                    'annual_final_energy_MWh': annual_pumping_MWh,
                    'peak_demand_kW': None,
                    'peak_final_energy_kW': None,
                    'peak_datetime': None,
                }
                breakdown_rows.append(row)

    # Create breakdown DataFrame
    breakdown_df = pd.DataFrame(breakdown_rows)

    return breakdown_df


def parse_solar_panel_configuration(config: cea.config.Configuration) -> Dict[str, str]:
    """
    Parse solar panel configuration from config parameters.

    Returns dict mapping facade name to technology code:
    {
        'roof': 'PV_PV1' or 'PVT_PV1_FP' or 'SC_FP' or None,
        'wall_north': ...,
        'wall_south': ...,
        'wall_east': ...,
        'wall_west': ...
    }

    :param config: Configuration instance
    :return: Dict of facade -> technology code (or None if no panels)
    """
    facade_params = {
        'roof': 'panels_on_roof',
        'wall_north': 'panels_on_wall_north',
        'wall_south': 'panels_on_wall_south',
        'wall_east': 'panels_on_wall_east',
        'wall_west': 'panels_on_wall_west',
    }

    configuration = {}
    for facade, param_name in facade_params.items():
        tech_code = getattr(config.solar_technology, param_name, None)

        # Check if technology is installed
        if tech_code and tech_code != 'No solar technology installed':
            configuration[facade] = tech_code
        else:
            configuration[facade] = None

    return configuration


def get_solar_script_name(tech_code: str) -> str:
    """
    Map solar technology code to the script name for error messages.

    :param tech_code: Technology code (e.g., 'PV_PV1', 'PVT_PV1_FP', 'SC_FP')
    :return: Script name (e.g., 'photovoltaic', 'photovoltaic-thermal', 'solar-collector')
    """
    if tech_code.startswith('PV_'):
        return 'photovoltaic'
    elif tech_code.startswith('PVT_'):
        return 'photovoltaic-thermal'
    elif tech_code.startswith('SC_'):
        return 'solar-collector'
    else:
        return 'solar'


def read_solar_generation_file(
    building_name: str,
    tech_code: str,
    locator: cea.inputlocator.InputLocator
) -> pd.DataFrame:
    """
    Read solar generation results file for a given building and technology code.

    Uses InputLocator methods:
    - locator.PV_results(building, panel_type)
    - locator.PVT_results(building, pv_panel_type, sc_panel_type)
    - locator.SC_results(building, panel_type)

    :param building_name: Building name (e.g., 'B1001')
    :param tech_code: Technology code (e.g., 'PV_PV1', 'PVT_PV1_FP', 'SC_FP')
    :param locator: InputLocator instance
    :return: DataFrame with generation data (8760 rows, columns for each surface)
    :raises ValueError: If solar potential file not found
    """
    # Parse technology code
    parts = tech_code.split('_')
    tech_type = parts[0]  # 'PV', 'PVT', or 'SC'

    if tech_type == 'PV':
        # PV_PV1 -> locator.PV_results('B1001', 'PV1')
        panel_type = parts[1]  # 'PV1'
        solar_file = locator.PV_results(building_name, panel_type)
    elif tech_type == 'PVT':
        # PVT_PV1_FP -> locator.PVT_results('B1001', 'PV1', 'FP')
        pv_panel_type = parts[1]  # 'PV1'
        sc_panel_type = parts[2]  # 'FP'
        solar_file = locator.PVT_results(building_name, pv_panel_type, sc_panel_type)
    elif tech_type == 'SC':
        # SC_FP -> locator.SC_results('B1001', 'FP')
        panel_type = parts[1]  # 'FP'
        solar_file = locator.SC_results(building_name, panel_type)
    else:
        raise ValueError(f"Unknown solar technology type: {tech_type}")

    if not os.path.exists(solar_file):
        script_name = get_solar_script_name(tech_code)
        raise ValueError(
            f"Solar potential results not found for technology '{tech_code}' and building '{building_name}'.\n"
            f"File expected: {solar_file}\n"
            f"Please run 'cea {script_name}' script first with this panel type."
        )

    df = pd.read_csv(solar_file)
    return df


def calculate_solar_generation(
    building_name: str,
    config: cea.config.Configuration,
    locator: cea.inputlocator.InputLocator
) -> Dict[str, pd.Series]:
    """
    Calculate hourly solar energy generation for a building from all configured facades.

    Returns generation broken down by facade (only non-zero columns):
    - PV_{facade}_kWh                — electricity from PV
    - PVT_{collector}_{facade}_E_kWh — electricity from PVT (e.g. PVT_FP_roof_E_kWh)
    - PVT_{collector}_{facade}_Q_kWh — heat from PVT     (e.g. PVT_FP_roof_Q_kWh)
    - SC_{collector}_{facade}_kWh    — heat from SC      (e.g. SC_FP_roof_kWh, SC_ET_roof_kWh)

    All values are positive kWh (8760 hourly rows).

    :param building_name: Building name (e.g., 'B1001')
    :param config: Configuration instance
    :param locator: InputLocator instance
    :return: Dict with facade-level generation columns
    """
    # Parse panel configuration
    panel_config = parse_solar_panel_configuration(config)

    # Initialize generation dict - only add columns that have actual generation
    generation = {}

    # Track which tech types have already had their radiation column added.
    # radiation_kWh in solar files is a building-wide total (all surfaces of that tech),
    # so it must be written once per tech type, not once per facade.
    radiation_added: set = set()

    # Process each facade
    for facade, tech_code in panel_config.items():
        if tech_code is None:
            continue

        # Read solar generation file (already per-building)
        solar_df = read_solar_generation_file(building_name, tech_code, locator)

        # Parse technology code
        parts = tech_code.split('_')
        tech_type = parts[0]  # 'PV', 'PVT', or 'SC'

        # Map facade name to surface name used in source file columns
        surface_map = {
            'roof': 'roofs_top',
            'wall_north': 'walls_north',
            'wall_south': 'walls_south',
            'wall_east': 'walls_east',
            'wall_west': 'walls_west',
        }
        if facade not in surface_map:
            continue
        surface_name = surface_map[facade]

        if tech_type == 'PV':
            panel_type = parts[1]
            # Column: PV_roofs_top_E_kWh → output: PV_{facade}_kWh
            e_col = f'PV_{surface_name}_E_kWh'
            if e_col in solar_df.columns:
                pv_gen = solar_df[e_col].values
                if pv_gen.sum() > 0:
                    generation[f'PV_{facade}_kWh'] = pd.Series(pv_gen)
            # Radiation: total irradiation on all PV panels of this type (once per panel_type)
            rad_key = f'PV_{panel_type}'
            if rad_key not in radiation_added and 'radiation_kWh' in solar_df.columns:
                generation[f'PV_{panel_type}_radiation_kWh'] = pd.Series(solar_df['radiation_kWh'].values)
                radiation_added.add(rad_key)

        elif tech_type == 'PVT':
            # Columns: PVT_FP_roofs_top_E_kWh / PVT_FP_roofs_top_Q_kWh
            # Output:  PVT_FP_{facade}_E_kWh  / PVT_FP_{facade}_Q_kWh
            collector_type = parts[2] if len(parts) > 2 else parts[1]
            e_col = f'PVT_{collector_type}_{surface_name}_E_kWh'
            q_col = f'PVT_{collector_type}_{surface_name}_Q_kWh'

            if e_col in solar_df.columns:
                pv_gen = solar_df[e_col].values
                if pv_gen.sum() > 0:
                    generation[f'PVT_{collector_type}_{facade}_E_kWh'] = pd.Series(pv_gen)

            if q_col in solar_df.columns:
                solar_gen = solar_df[q_col].values
                if solar_gen.sum() > 0:
                    generation[f'PVT_{collector_type}_{facade}_Q_kWh'] = pd.Series(solar_gen)

            # Radiation: total irradiation on all PVT panels of this collector type (once)
            rad_key = f'PVT_{collector_type}'
            if rad_key not in radiation_added and 'radiation_kWh' in solar_df.columns:
                generation[f'PVT_{collector_type}_radiation_kWh'] = pd.Series(solar_df['radiation_kWh'].values)
                radiation_added.add(rad_key)

        elif tech_type == 'SC':
            # Column: SC_FP_roofs_top_Q_kWh → output: SC_FP_{facade}_kWh
            collector_type = parts[1]  # 'FP' or 'ET'
            q_col = f'SC_{collector_type}_{surface_name}_Q_kWh'

            if q_col in solar_df.columns:
                solar_gen = solar_df[q_col].values
                if solar_gen.sum() > 0:
                    generation[f'SC_{collector_type}_{facade}_kWh'] = pd.Series(solar_gen)

            # Radiation: total irradiation on all SC panels of this collector type (once)
            rad_key = f'SC_{collector_type}'
            if rad_key not in radiation_added and 'radiation_kWh' in solar_df.columns:
                generation[f'SC_{collector_type}_radiation_kWh'] = pd.Series(solar_df['radiation_kWh'].values)
                radiation_added.add(rad_key)

    return generation
