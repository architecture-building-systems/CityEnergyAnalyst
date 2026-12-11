"""Read a building or construction archetype's energy flows from native CEA inputs and outputs."""
import copy
import math
import operator
from collections.abc import Iterable
from dataclasses import dataclass
from functools import reduce
from pathlib import Path
from typing import Any, TypedDict

import geopandas as gpd
import pandas as pd

import cea.schemas
from cea.analysis.final_energy.calculation import (
    calculate_building_final_energy,
    parse_solar_panel_configuration,
    parse_supply_assembly,
)
from cea.analysis.final_energy.solar_dhw import validate_solar_dhw_assembly
from cea.config import Configuration
from cea.constants import HOURS_IN_YEAR
from cea.datamanagement.database.assemblies import HVAC, Supply
from cea.datamanagement.database.components import Conversion
from cea.inputlocator import InputLocator
from cea.technologies import components, energy_carriers
from cea.technologies.components import get_component_table
from cea.technologies.energy_carriers import combustible_carriers, electricity_carrier
from cea.utilities import parse_string_to_list, validate_path_within_root
from cea.utilities.date import get_date_range_hours_from_year
from cea.visualisation.format.plot_colours import (
    COLOURS_TO_RGB,
    get_carrier_colour,
    get_column_color,
)

# A node or edge of a graph, as the Dashboard API returns it (see ``api/energy_hub.py``).
Item = dict[str, Any]
# A supply system as ``parse_supply_assembly`` returns it, or as Final Energy saved it.
System = dict[str, Any]


class Result(TypedDict):
    """The columns read from one result file: a simulation day, or the whole year."""
    file: str  # Relative to the scenario.
    values: pd.DataFrame  # Numeric columns, one row per hour.
    day: int | None
    dates: pd.Series
    year: int | None  # Set only for a complete CEA simulation year.
    calculated: bool  # Final Energy's calculation, run now rather than read from its results.


# Keyed 'demand', 'final', 'DH' or 'DC'.
Datasets = dict[str, Result]


# Service keys follow the Final Energy supply configuration. Building-property suffix,
# assembly table, hourly column prefix.
SERVICES = (
    ('space_heating', 'hs', 'heating', 'Qhs'),
    ('hot_water', 'dhw', 'hot_water', 'Qww'),
    ('space_cooling', 'cs', 'cooling', 'Qcs'),
)

# What a line carries → its family (ports and legend), label and colour. Services take the
# colour the demand plots give their column; electricity is always E_sys green, whichever
# carrier supplies it. Any other flow is a carrier and takes the carrier's colour.
_FLOWS = {
    'electricity': ('Electricity', 'Electricity', get_column_color('E_sys_kWh')),
    'space_heating': ('Heat', 'Space heating', get_column_color('Qhs_sys_kWh')),
    'hot_water': ('Heat', 'Domestic hot water', get_column_color('Qww_kWh')),
    'space_cooling': ('Cooling', 'Space cooling', get_column_color('Qcs_sys_kWh')),
    'DH': ('Heat', 'District heating', get_column_color('Qhs_sys_kWh')),
    'DC': ('Cooling', 'District cooling', get_column_color('Qcs_sys_kWh')),
    'solar heat': ('Heat', 'Solar heat', get_carrier_colour('SOLAR')),
    'solar radiation': ('Solar radiation', 'Solar radiation', get_carrier_colour('SOLAR')),
    'condenser heat': ('Heat rejection', 'Heat rejection', 'grey_light'),  # Rejected to ambient.
}

# Performance columns of COMPONENTS/CONVERSION tables, in the order Final Energy picks one
# (see cea.technologies.components._pick_efficiency). Labels are for display; the column,
# unit and description come from the database and its schema.
_RATING_COLUMNS = {
    'therm_eff_design': 'Thermal efficiency',
    'elec_eff_design': 'Electrical efficiency',
    'min_eff_rating': None,  # A boiler efficiency or a chiller COP: told apart by the schema unit.
    'min_eff_rating_seasonal': 'Seasonal COP',
    'rated_COP_seasonal': 'Seasonal COP',
    'aux_power': 'Auxiliary electricity',
    'n_ch': 'Charging efficiency',
    'n_disch': 'Discharging efficiency',
}


# The schema that describes the columns of each dataset's result file.
_RESULT_SCHEMAS = {'demand': 'get_demand_results_file', 'final': 'get_final_energy_building_file',
                   'DH': 'get_thermal_network_substation_results_file',
                   'DC': 'get_thermal_network_substation_results_file'}


def _column_description(dataset: str, column: str) -> str | None:
    """The schema's description of a published result column."""
    columns = cea.schemas.schemas(plugins=[]).get(_RESULT_SCHEMAS.get(dataset, ''), {}).get('schema', {}).get('columns', {})
    description = (columns.get(column) or {}).get('description')
    return ' '.join(str(description).split()) if description else None


def _flow_colour(flow: str) -> str:
    return COLOURS_TO_RGB[_FLOWS[flow][2] if flow in _FLOWS else get_carrier_colour(flow)]


def _purchase_column(prefix: str, carrier: str, booster: bool = False) -> str:
    """Final Energy's column for a carrier bought for one service, e.g. ``Qhs_sys_OIL_kWh``.

    ``test_every_hub_column_is_published_by_final_energy`` keeps these names in step with
    ``calculate_building_final_energy``.
    """
    return f"{prefix}_{'booster' if booster else 'sys'}_{carrier}_kWh"


def _solar_columns(face: str, model: str) -> dict[str, str]:
    """Final Energy's generation columns for one panel, as in ``calculate_solar_generation``."""
    parts = model.split('_')
    if parts[0] == 'PV':
        return {'electricity': f'PV_{face}_kWh'}
    if parts[0] == 'PVT' and len(parts) > 1:
        collector = parts[2] if len(parts) > 2 else parts[1]
        return {'electricity': f'PVT_{collector}_{face}_E_kWh', 'heat': f'PVT_{collector}_{face}_Q_kWh'}
    if parts[0] == 'SC' and len(parts) > 1:
        return {'heat': f'SC_{parts[1]}_{face}_kWh'}
    return {}


def _scenario_path(locator: InputLocator, path: str | Path) -> Path:
    return Path(validate_path_within_root(path, locator.scenario))


def _names(folder: Path) -> list[str]:
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if p.is_dir() and not p.is_symlink())


def _table(locator: InputLocator, path: str, index: str) -> pd.DataFrame:
    try:
        return pd.read_csv(_scenario_path(locator, path), dtype=str, keep_default_na=False).set_index(index)
    except FileNotFoundError:
        return pd.DataFrame()


def _read_result(locator: InputLocator, path: str, columns: set[str], day: int | None = None) -> Result | None:
    """Read one simulation day of hourly results, or the complete CEA simulation year."""
    full_path = _scenario_path(locator, path)
    try:
        data = pd.read_csv(full_path, usecols=lambda col: col in columns or col == 'date',
                           skiprows=range(1, (day - 1) * 24 + 1) if day else None,
                           nrows=24 if day else HOURS_IN_YEAR + 1)
    except (FileNotFoundError, pd.errors.EmptyDataError):
        return None
    if data.empty:
        return None
    return _result(data, full_path.relative_to(Path(locator.scenario).resolve()).as_posix(), day)


def _result(data: pd.DataFrame, file: str, day: int | None, calculated: bool = False) -> Result:
    dates = data.pop('date') if 'date' in data else pd.Series(None, index=data.index, dtype=object)
    year = None
    if not day and len(dates) == HOURS_IN_YEAR:
        index = pd.DatetimeIndex(pd.to_datetime(dates, errors='coerce'))
        if not index.hasnans and index.equals(get_date_range_hours_from_year(index[0].year)):
            year = index[0].year
    values = data.apply(pd.to_numeric, errors='coerce').replace([math.inf, -math.inf], float('nan'))
    return Result(file=file, values=values, day=day, dates=dates, year=year, calculated=calculated)


def _meter(data: Result | None, column: str | None, factor: float,
           station: Result | None, station_column: str | None) -> tuple[Item | None, bool]:
    """Return the displayed meter and whether it has any attributable hourly readings."""
    if not data or column not in data['values']:
        return None, False
    values = data['values'][column]
    if station_column:
        if not station or station_column not in station['values']:
            return None, False
        # Compare the two independently rounded publications at each hour before summing.
        matching_dates = data['dates'].eq(station['dates'])
        matching_load = (values - station['values'][station_column] * 0.001).abs().le(0.00051)
        values = values.where(matching_dates & matching_load)
    return _period_meter(data, values, column, factor)


def _period_meter(data: Result, values: pd.Series, column: str | None,
                  factor: float = 1) -> tuple[Item | None, bool]:
    """A day's hourly series, or the annual total of a complete simulation year."""
    if not values.notna().any():
        return None, False
    meter: Item = {'unit': 'kWh', 'column': column, 'file': data['file']}
    if data['calculated']:
        meter['calculated'] = True
    if data['day']:
        return {**meter, 'hour': (data['day'] - 1) * 24 + 1,
                'values': (values * factor).astype(object).where(values.notna(), None).tolist(),
                'dates': data['dates'].astype(object).where(data['dates'].notna(), None).tolist(),
                'formula': 'W × 1 h / 1000' if factor != 1 else None}, True
    value = float(values.sum()) * factor
    if data['year'] is None or values.hasnans or not math.isfinite(value):
        return None, True
    return {**meter, 'value': value, 'year': data['year'],
            'formula': 'Σ(W × 1 h) / 1000' if factor != 1 else None}, True


@dataclass
class Selection:
    """What one request reads for every graph: databases, carriers and the selected results.

    ``electricity`` and ``fuels`` are the scenario's carriers from ``ENERGY_CARRIERS.csv``.
    """
    locator: InputLocator
    db: Supply
    hvac: HVAC
    conversion: Conversion
    electricity: str
    fuels: set[str]
    network: str | None = None
    whatif_name: str | None = None
    phasing_plan: str | None = None
    day: int | None = None


class Hub:
    """One graph: a building in the selection, or a construction archetype."""

    def __init__(self, name: str, selection: Selection, historical: bool = False):
        self.name = name
        self.selection = selection
        self.historical = historical  # Drawn from a saved Final Energy analysis.
        self.sources = ('final', 'demand') if historical else ('demand', 'final')
        self.nodes: dict[str, Item] = {}
        self.edges: list[Item] = []
        self.notes: list[str] = []
        self.ventilation: dict[str, str] | None = None

    def node(self, key: str, label: str, kind: str, **fields: Any) -> str:
        self.nodes.setdefault(key, {'id': key, 'label': label, 'kind': kind, **fields})
        return key

    def source(self, carrier: str) -> str:
        # A supply node keeps the carrier's own colour, e.g. red for the GRID.
        flow = {'Solar radiation': 'solar radiation', 'Electricity': 'electricity'}.get(carrier, carrier)
        return self.node(f'input:{carrier}', carrier, 'input', carrier=flow,
                         family=self.style(flow)['family'], colour=_flow_colour(flow))

    def style(self, carrier: str) -> dict[str, str]:
        """A line's family, label and colour; any electricity carrier is drawn as electricity."""
        flow = 'electricity' if carrier == self.selection.electricity else carrier
        family = 'Fuel' if flow in self.selection.fuels else flow
        family, label, _ = _FLOWS.get(flow, (family, flow, None))
        return {'family': family, 'flow_label': label, 'colour': _flow_colour(flow)}

    def edge(self, source: str, target: str, carrier: str, column: str | None = None,
             **fields: Any) -> None:
        self.edges.append({'source': source, 'target': target, 'carrier': carrier, 'column': column,
                           **self.style(carrier), **fields})

    def finish(self, datasets: Datasets) -> dict[str, Any]:
        has_results = False
        for item in [*self.nodes.values(), *self.edges]:
            column = item.pop('column', None)
            # A substation line reads its own result; any other column is read from Demand
            # for the current building, or from the saved analysis.
            dataset = item.pop('dataset', None) or next(
                (name for name in self.sources if name in datasets and column in datasets[name]['values']), '')
            factor = item.pop('factor', 1)
            station_column = item.pop('station_column', None)
            if 'meter' not in item:
                item['meter'], item['has_readings'] = _meter(
                    datasets.get(dataset), column, factor, datasets.get(item.get('carrier') or ''), station_column)
                if item['meter'] and column:
                    item['meter']['description'] = _column_description(dataset, column)
            has_results |= item['has_readings']
        return {'name': self.name, 'nodes': list(self.nodes.values()), 'edges': self.edges, 'notes': self.notes,
                'has_results': has_results, 'ventilation': self.ventilation}


def _lookup(table: pd.DataFrame | None, code: str | None) -> dict[str, Any]:
    if table is None or not code or code not in table.index:
        return {}
    return {str(column): value for column, value in table.loc[code].dropna().items()}


def _resolve(hub: Hub, row: dict[str, Any]) -> dict[str, System]:
    supply, locator, network = hub.selection.db, hub.selection.locator, hub.selection.network
    systems: dict[str, System] = {}
    for service, suffix, table, _ in SERVICES:
        code = row.get(f'supply_type_{suffix}')
        if not code:
            continue
        try:
            db = getattr(supply, table)
            if db is None:
                raise ValueError(f'Missing {table} supply database.')
            system = parse_supply_assembly(code, db, locator, service, network)
            if service == 'hot_water':
                validate_solar_dhw_assembly(hub.name, system)
            systems[service] = system
        except (ValueError, KeyError) as exc:
            hub.notes.append(f'{code}: {exc}')
    return systems


def _device(hub: Hub, key: str, code: str | None, system: System, role: str | None = None) -> str:
    table = get_component_table(code, hub.selection.locator) if code else None
    rows = (getattr(hub.selection.conversion, table.lower(), None) or {}).get(code) if table else None
    # Like Final Energy, the first capacity row stands for the component.
    record = rows.iloc[0].to_dict() if rows is not None and not rows.empty else {}
    category = table.replace('_', ' ').title() if table else ''
    metadata = dict(system)
    if code != system.get('primary_component'):
        metadata.update({'type': None, 'efficiency': None, 'carrier': None})
        if code == system.get('secondary_component'):
            metadata.update(system.get('secondary_info') or {})
    if not metadata.get('type') and pd.notna(record.get('type')):
        metadata['type'] = record['type']
    description = record.get('description')
    description = description.strip() if isinstance(description, str) else ''
    metadata['description'] = description if description and description != '-' else None
    names = (metadata['description'], record.get('type'), metadata.get('type'), category, code)
    label = next((name.strip() for name in names if isinstance(name, str) and name.strip() not in ('', '-')),
                 str(system.get('assembly_code') or 'Component'))
    return hub.node(key, label, 'equipment', **metadata, component=code, table=table, role=role,
                    ratings=_ratings(table, record))


def _ratings(table: str | None, record: dict[str, Any]) -> list[Item]:
    """Every performance value the component's database row holds, with its schema unit."""
    if not table:
        return []
    columns = cea.schemas.schemas(plugins=[]).get(
        f'get_database_components_conversion_{table.lower()}', {}).get('schema', {}).get('columns', {})
    ratings: list[Item] = []
    for column, label in _RATING_COLUMNS.items():
        raw = record.get(column)
        if raw is None:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        schema = columns.get(column, {})
        unit = schema.get('unit')
        ratio = unit == '[W_th/W_el]' or column in ('min_eff_rating_seasonal', 'rated_COP_seasonal')
        ratings.append({'column': column, 'label': label or ('COP' if ratio else 'Efficiency'),
                        'value': value, 'format': 'ratio' if ratio else 'percent', 'unit': unit,
                        'description': ' '.join(str(schema.get('description', '')).split()) or None})
    return ratings


def _thermal(hub: Hub, service: str, prefix: str, system: System, target: str, connected: bool,
             booster: bool = False) -> None:
    network = hub.selection.network
    carrier: str = system.get('carrier') or ''
    scale = system.get('scale')
    if scale not in ('BUILDING', 'DISTRICT'):
        return
    code = system.get('primary_component')
    key = f'{service}:booster' if booster else f'{service}:primary'
    if scale == 'DISTRICT':
        key = f'{service}:substation'
    if booster and not (network and connected):
        return
    if scale == 'DISTRICT':
        # The primary components in a district assembly belong to its plant.
        metadata = dict(system)
        if not connected:
            metadata['network_name'] = None
        sub = hub.node(key, f'{carrier} substation', 'equipment', **metadata, role='District delivery')
        station_column = {'Qhs': 'Qhs_dh_W', 'Qww': 'Qww_dh_W', 'Qcs': 'Qcs_dc_W'}[prefix]
        if hub.historical:
            hub.edge(hub.source(carrier), sub, carrier, _purchase_column(prefix, carrier) if connected else None,
                     station_column=station_column)
        else:
            hub.edge(hub.source(carrier), sub, carrier, station_column if connected else None, dataset=carrier,
                 factor=0.001)
        hub.edge(sub, target, service)
        return
    if service == 'hot_water' and system.get('type') == 'SC':
        tank = hub.node(key, 'Solar hot water tank', 'equipment', **system)
        hub.edge(hub.source('Electricity') if 'electricity-bus' not in hub.nodes else 'electricity-bus',
                 tank, 'electricity')
        hub.edge(tank, target, service, _purchase_column('Qww', 'SOLAR'))
        backup = system.get('secondary_component')
        fuel = (system.get('secondary_info') or {}).get('carrier')
        if backup and fuel:
            aux = _device(hub, f'{service}:backup', backup, system, 'Solar backup')
            hub.edge(hub.source(fuel), aux, fuel, _purchase_column('Qww', fuel))
            hub.edge(aux, target, service)
        return
    device = _device(hub, key, code, system,
                     f'{_FLOWS[service][1]} booster' if booster else _FLOWS[service][1])
    purchase = _purchase_column(prefix, carrier, booster=booster)
    tower = system.get('tertiary_component')
    if service == 'space_cooling' and tower and tower.startswith('CT'):
        # CEA publishes one purchase for the chiller and tower together.
        bundle = hub.node('cooling-supply', 'Cooling assembly input', 'junction', assembly_code=system['assembly_code'])
        hub.edge(hub.source(carrier), bundle, carrier, purchase)
        hub.edge(bundle, device, carrier)
        fan = _device(hub, 'cooling-tower', tower, system)
        electricity = hub.selection.electricity
        hub.edge(bundle if carrier == electricity else hub.source(electricity), fan, electricity)
        hub.edge(device, fan, 'condenser heat')
    elif carrier:
        hub.edge(hub.source(carrier), device, carrier, purchase)
    hub.edge(device, target, service, f'{prefix}_booster_kWh' if booster else None)
    if hub.nodes[device].get('table') in ('COGENERATION_PLANTS', 'FUEL_CELLS'):
        hub.edge(device, hub.node('generation', 'Electricity generation', 'service'), 'electricity')


def _solar(hub: Hub, panels: dict[str, str] | None, solar_dhw: bool) -> None:
    for face, model in (panels or {}).items():
        if not model:
            continue
        tech = model.split('_')[0]
        columns = _solar_columns(face, model)
        if not columns:
            hub.notes.append(f'{face}: Final Energy publishes no column for {model}.')
        label = f'{model} on {face.replace("_", " ")}'
        panel = hub.node(f'panel:{face}', label, 'equipment', type=tech, surface=face)
        hub.edge(hub.source('Solar radiation'), panel, 'solar radiation')
        if tech in ('PV', 'PVT'):
            hub.edge(panel, hub.node('generation', 'Electricity generation', 'service'), 'electricity',
                     columns.get('electricity'))
        if tech in ('SC', 'PVT'):
            dest = ('hot_water:primary' if tech == 'SC' and solar_dhw else
                    hub.node('solar-heat', 'Solar heat generation', 'service'))
            hub.edge(panel, dest, 'solar heat', columns.get('heat'))


def _graph(hub: Hub, row: dict[str, Any], systems: dict[str, Any], connections: dict[str, Any]) -> None:
    db, hvac, network, historical = hub.selection.db, hub.selection.hvac, hub.selection.network, hub.historical
    electric_code = row.get('supply_type_el')
    electric = _lookup(db.electricity, electric_code)
    if electric_code and not electric:
        hub.notes.append(f'Unknown electricity assembly {electric_code}.')
    hub.node('electricity', 'Building electricity', 'service', column='E_sys_kWh',
             supply=electric_code, supply_description=electric.get('description'))
    # Final Energy books all building electricity to the GRID carrier.
    feed = 'GRID' if historical else electric.get('feedstock')
    if feed and feed != 'NONE':
        bus = hub.node('electricity-bus', 'Electricity distribution', 'junction', assembly_code=electric_code,
                       family='Electricity', colour=_flow_colour('electricity'),
                       scale=electric.get('scale'))
        hub.edge(hub.source(feed), bus, feed, _purchase_column('E', 'GRID'))
        hub.edge(bus, 'electricity', 'electricity', 'E_sys_kWh')
    for service, suffix, table, prefix in SERVICES:
        label = _FLOWS[service][1]
        system = systems.get(service) or {}
        hvac_code = row.get(f'hvac_type_{suffix}')
        terminal = _lookup(getattr(hvac, table), hvac_code)
        supply_code = row.get(f'supply_type_{suffix}') or system.get('assembly_code')
        hub.node(service, label, 'service', column=f'{prefix}_sys_kWh',
                 supply=supply_code, supply_description=_lookup(getattr(db, table), supply_code).get('description'),
                 hvac=hvac_code, controller=row.get('hvac_type_ctrl'),
                 terminal=terminal.get('description') or terminal.get(f'class_{suffix}'))
        target = service
        if service == 'hot_water' and terminal.get('class_dhw') in ('HIGH_TEMP', 'MEDIUM_TEMP', 'LOW_TEMP'):
            target = hub.node('dhw-storage', 'DHW tank', 'equipment', auto_sized=True)
            hub.nodes[service]['column'] = 'Qww_kWh'
            hub.edge(target, service, service, 'Qww_kWh')
        network_type = 'DC' if service == 'space_cooling' else 'DH'
        membership = connections.get(network_type, {}).get('per_building_services', {}).get(hub.name, [])
        service_name = 'domestic_hot_water' if service == 'hot_water' else service
        connected = service_name in membership and network == system.get('network_name')
        _thermal(hub, service, prefix, system, target, connected)
        booster = systems.get(service + '_booster')
        if booster and booster.get('network_name') == network:
            _thermal(hub, service, prefix, booster, target, connected, booster=True)
    vent = row.get('hvac_type_vent')
    if vent:
        ventilation = _lookup(hvac.ventilation, vent)
        mechanical = ventilation.get('MECH_VENT')
        window = ventilation.get('WIN_VENT')
        # Demand books fan electricity into E_sys, so mechanical ventilation is part of the
        # building electricity end use, not a separate line. Eve_kWh is only published with
        # retain-technical-results and is not needed to draw it.
        label = ('Mechanical and window ventilation' if mechanical and window else
                 'Mechanical ventilation' if mechanical else
                 'Window ventilation' if window else 'Ventilation')
        hub.ventilation = {'label': label, 'hvac_type_vent': vent, 'description': ventilation.get('description', '')}
    hot_water = systems.get('hot_water') or {}
    _solar(hub, systems.get('solar'), hot_water.get('scale') == 'BUILDING' and hot_water.get('type') == 'SC')


def _network_context(locator: InputLocator, network_name: str | None, whatif_name: str | None,
                     phasing_plan: str | None
                     ) -> tuple[str | None, dict[str, Any], list[str], dict[str, set[str]]]:
    # Only a folder name from the scenario, never a path.
    known = _names(_scenario_path(locator, locator.get_thermal_network_folder()))
    network = network_name if network_name in known and locator.find_network_connectivity_file(network_name) else None
    connections: dict[str, Any] = {}
    connectivity = locator.find_network_connectivity_file(network) if network else None
    if connectivity:
        _scenario_path(locator, connectivity)
        connections = (locator.read_network_connectivity(network) or {}).get('networks', {})
    # CEA names a phase folder for the network simulated in that phase.
    plans: list[str] = []
    phase_buildings: dict[str, set[str]] = {}
    if network and not whatif_name:
        plans = [plan for plan in _names(_scenario_path(locator, locator.get_thermal_network_phasing_plans_folder()))
                 if any(_scenario_path(locator, locator.get_thermal_network_phase_nodes_shapefile(kind, plan, network)).is_file()
                        for kind in connections.keys() & {'DH', 'DC'})]
    if phasing_plan:
        if phasing_plan not in plans:
            raise KeyError('Unknown plan for this network phase.')
        for kind in connections.keys() & {'DH', 'DC'}:
            path = _scenario_path(locator, locator.get_thermal_network_phase_nodes_shapefile(kind, phasing_plan, network))
            if path.is_file():
                nodes = gpd.read_file(path, columns=['building'], ignore_geometry=True)
                phase_buildings[kind] = set(nodes['building'].dropna())
    return network, connections, plans, phase_buildings


def _final_energy(hub: Hub, config: Configuration) -> Result | None:
    """Final Energy of the current building properties, calculated by CEA without saving it."""
    locator = hub.selection.locator
    demand = _scenario_path(locator, locator.get_demand_results_file(hub.name))
    if not demand.is_file():
        return None
    config = copy.deepcopy(config)
    config.final_energy.overwrite_supply_settings = False
    config.final_energy.network_name = hub.selection.network or ''
    def calculate() -> tuple[pd.DataFrame | None, str]:
        try:
            return calculate_building_final_energy(hub.name, locator, config).round(3), ''
        except (ValueError, KeyError, FileNotFoundError) as exc:
            return None, ' '.join(str(exc.args[-1]).split())

    data, error = calculate()
    panels = [f'panels_on_{face}' for face in ('roof', 'wall_north', 'wall_south', 'wall_east', 'wall_west')]
    if data is None and any(getattr(config.solar_technology, panel) for panel in panels):
        # Missing solar potentials should not hide the building's other energy inputs.
        for panel in panels:
            setattr(config.solar_technology, panel, None)
        data, retry_error = calculate()
        if data is not None:
            hub.notes.append(f'Solar generation is unknown. {error}')
        error = retry_error or error
    if data is None:
        hub.notes.append(f'Energy inputs are unknown because Final Energy cannot be calculated. {error}')
        return None
    day = hub.selection.day
    if day:
        data = data.iloc[(day - 1) * 24:day * 24].reset_index(drop=True)
    if data.empty:
        return None
    return _result(data, demand.relative_to(Path(locator.scenario).resolve()).as_posix(), day, calculated=True)


def _results(hub: Hub, config: Configuration, membership: dict[str, Any]) -> Datasets:
    """Every graph reads Demand, Final Energy and its substations; only the source of Final Energy differs."""
    selection = hub.selection
    locator, whatif_name, network, phasing_plan = (selection.locator, selection.whatif_name, selection.network,
                                                   selection.phasing_plan)
    if whatif_name and not hub.historical:
        return {}  # A file without its building configuration cannot establish device attribution.
    files = {'demand': locator.get_demand_results_file(hub.name)}
    if hub.historical:
        files['final'] = locator.get_final_energy_building_file(hub.name, whatif_name)
    if network:
        for kind in membership.keys() & {'DH', 'DC'}:
            files[kind] = (locator.get_thermal_network_phasing_substation_results_file(hub.name, kind, phasing_plan, network)
                           if phasing_plan else locator.get_thermal_network_substation_results_file(hub.name, kind, network))
    items = [*hub.nodes.values(), *hub.edges]
    columns = {item['column'] for item in items if item.get('column')}
    columns |= {edge['station_column'] for edge in hub.edges if edge.get('station_column') and edge['column']}
    columns.add('Qww_sys_kWh')
    datasets: Datasets = {}
    for dataset, file in files.items():
        result = _read_result(locator, file, columns, selection.day)
        if result:
            datasets[dataset] = result
    if hub.historical:
        _keep_matching_demand(hub, datasets)
    else:
        calculated = _final_energy(hub, config)
        if calculated:
            datasets['final'] = calculated
    demand = datasets.get('demand')
    for kind in ('DH', 'DC'):
        network_data = datasets.get(kind)
        if network_data and demand and not network_data['dates'].equals(demand['dates']):
            hub.notes.append(f'{kind} substation and Demand results cover different periods.')
            if not selection.day:
                del datasets[kind]
            else:
                aligned = network_data['dates'].eq(demand['dates']).reindex(network_data['values'].index, fill_value=False)
                network_data['values'].loc[~aligned] = float('nan')
    return datasets


def _keep_matching_demand(hub: Hub, datasets: Datasets) -> None:
    """An analysis saves no hot water tank, so its taps come from the Demand run it was made from."""
    demand, final = datasets.pop('demand', None), datasets.get('final')
    column = 'Qww_sys_kWh'
    if 'dhw-storage' not in hub.nodes or not demand or not final:
        return
    if column in demand['values'] and column in final['values'] and demand['dates'].equals(final['dates']):
        # Both files are rounded to three decimals.
        if (demand['values'][column] - final['values'][column]).abs().le(0.0015).all():
            datasets['demand'] = demand
            return
    hub.notes.append('Demand has changed since this analysis, so the hot water at the taps is unknown.')


def _settle(hub: Hub, datasets: Datasets) -> None:
    """Drop boosters that Final Energy does not use, and label the only heat or cold line into a service."""
    final = datasets.get('final')
    for service, _, _, prefix in SERVICES:
        booster = f'{service}:booster'
        if booster in hub.nodes and (not final or f'{prefix}_booster_kWh' not in final['values']):
            del hub.nodes[booster]
            feeds = {edge['source'] for edge in hub.edges if edge['target'] == booster}
            hub.edges = [edge for edge in hub.edges if booster not in (edge['source'], edge['target'])]
            for feed in feeds - {edge['source'] for edge in hub.edges}:
                del hub.nodes[feed]
        target = 'dhw-storage' if service == 'hot_water' and 'dhw-storage' in hub.nodes else service
        inlets = [edge for edge in hub.edges if edge['target'] == target]
        if len(inlets) == 1 and not inlets[0]['column']:
            inlets[0]['column'] = f'{prefix}_sys_kWh'


def _calculated_meter(item: Item, data: Result, values: pd.Series, columns: list[str], formula: str,
                      label: str | None = None) -> None:
    item['meter'], item['has_readings'] = _period_meter(data, values, None)
    if item['meter']:
        item['meter'].update(calculated=True, source_columns=list(dict.fromkeys(columns)), formula=formula,
                             label=label)


def _balances(hub: Hub, datasets: Datasets) -> None:
    """Add the values CEA defines by a balance of published columns rather than publishing.

    Each one uses only columns of a single result file, so it never repeats a conversion.
    """
    _fuel_balances(hub, datasets)
    _tank_balance(hub, datasets)
    _condenser_heat(hub, datasets)


def _fuel_balances(hub: Hub, datasets: Datasets) -> None:
    """Show boiler conversion losses and total fuel from one building's Final Energy."""
    data = datasets.get('final')
    if not data:
        return
    columns = data['values']
    for source in hub.nodes.values():
        if source['kind'] != 'input' or source.get('carrier') not in hub.selection.fuels:
            continue
        branches = [edge for edge in hub.edges if edge['source'] == source['id']]
        inputs, source_columns = [], []
        for edge in branches:
            fuel_column = edge['column']
            if fuel_column not in columns:
                continue
            fuel = columns[fuel_column]
            device = hub.nodes[edge['target']]
            heat_column = next((e['column'] for e in hub.edges if e['source'] == device['id']
                                and e['carrier'] in ('space_heating', 'hot_water')
                                and e['column'] in columns), None)
            if device.get('table') == 'BOILERS' and heat_column:
                _calculated_meter(device, data, (fuel - columns[heat_column]).clip(lower=0),
                                  [fuel_column, heat_column], f'max(0, {fuel_column} − {heat_column})',
                                  'Conversion loss')
            inputs.append(fuel)
            source_columns.append(fuel_column)
        # A missing branch makes the total unknown.
        if inputs and len(inputs) == len(branches):
            _calculated_meter(source, data, reduce(operator.add, inputs), source_columns, ' + '.join(source_columns))


def _tank_balance(hub: Hub, datasets: Datasets) -> None:
    """Demand's DHW tank: heat charged (Qww_sys) minus useful heat at the taps (Qww).

    The difference holds the tank's standing losses, distribution losses and the change in
    stored heat, so a single hour can be negative.
    """
    tank = hub.nodes.get('dhw-storage')
    data = datasets.get('demand')
    if not tank or not data or not {'Qww_sys_kWh', 'Qww_kWh'} <= set(data['values']):
        return
    values = data['values']
    _calculated_meter(tank, data, values['Qww_sys_kWh'] - values['Qww_kWh'], ['Qww_sys_kWh', 'Qww_kWh'],
                      'Qww_sys_kWh − Qww_kWh', 'Tank and distribution loss')


def _condenser_heat(hub: Hub, datasets: Datasets) -> None:
    """
    Calculate the heat a chiller rejects into its cooling tower.

    Formula
    -------
    Q_cond = Q_cs × (1 + 1 / COP_c)

    where Q_cs is the cooling load ``Qcs_sys_kWh`` [kWh], COP_c is the chiller's cooling COP
    (``min_eff_rating``, W_th/W_el) [-], and Q_cs / COP_c is the chiller electricity [kWh], as
    Final Energy calculates it.

    Parameters
    ----------
    hub : Hub
        The building graph. Its chiller node gives COP_c [-].
    datasets : Datasets
        Hourly results. ``datasets['final']`` gives Q_cs [kWh] for each hour.

    Returns
    -------
    None
        Sets the meter of each condenser heat edge to Q_cond [kWh], hourly or annual.

    Notes
    -----
    Final Energy publishes the chiller and tower fan electricity together, so the chiller's
    part is derived from its COP. The tower fan is a separate input and is not part of Q_cond.
    """
    data = datasets.get('final')
    chiller = hub.nodes.get('space_cooling:primary') or {}
    cop = chiller.get('efficiency')
    if not data or 'Qcs_sys_kWh' not in data['values'] or not cop:
        return
    for edge in hub.edges:
        if edge['carrier'] == 'condenser heat':
            _calculated_meter(edge, data, data['values']['Qcs_sys_kWh'] * (1 + 1 / cop), ['Qcs_sys_kWh'],
                              f'Qcs_sys_kWh × (1 + 1 / COP_c), COP_c = {cop:g}')


def energy_hub(locator: InputLocator, config: Configuration, buildings: Iterable[str] = (),
               whatif_name: str | None = None, const_type: str | None = None, network_name: str | None = None,
               phasing_plan: str | None = None, day: int | None = None) -> dict[str, Any]:
    """Return one graph per building or construction type, with annual meters by default.

    ``day`` (1..365) returns hourly series for that simulation day with the annual
    response's structure.
    """
    if bool(buildings) == bool(const_type):
        raise ValueError('Select buildings or one construction type.')
    if day is not None and (const_type or not 1 <= day <= HOURS_IN_YEAR // 24):
        raise ValueError('Select a simulation day between 1 and 365 for a building selection.')
    # The Dashboard process outlives edits made in the Database Editor, so read the
    # scenario's component and carrier tables again instead of a cached copy.
    components._scan_conversion_tables.cache_clear()
    energy_carriers._load_cached_by_path.cache_clear()
    selection = Selection(locator, Supply.from_locator(locator), HVAC.from_locator(locator),
                          Conversion.from_locator(locator), electricity_carrier(locator), combustible_carriers(locator),
                          whatif_name=whatif_name, phasing_plan=phasing_plan, day=day)
    if const_type:
        return _archetype_hub(selection, const_type)
    return _building_hubs(selection, config, buildings, network_name)


def _archetype_hub(selection: Selection, const_type: str) -> dict[str, Any]:
    """A construction type's equipment, which has no results of its own."""
    rows = _table(selection.locator, selection.locator.get_database_archetypes_construction_type(), 'const_type')
    if const_type not in rows.index:
        raise KeyError(f'Unknown saved construction type {const_type}.')
    hub = Hub(const_type, selection)
    row = _lookup(rows, const_type)
    _graph(hub, row, _resolve(hub, row), {})
    return {'graphs': [hub.finish({})], 'analyses': [], 'networks': [], 'network': None, 'plans': []}


def _building_hubs(selection: Selection, config: Configuration, buildings: Iterable[str],
                   network_name: str | None) -> dict[str, Any]:
    locator, whatif_name, phasing_plan = selection.locator, selection.whatif_name, selection.phasing_plan
    annual = selection.day is None
    names = list(dict.fromkeys(buildings))
    geometry = _scenario_path(locator, locator.get_zone_geometry())
    zone = set(gpd.read_file(geometry, columns=['name'], ignore_geometry=True)['name']) if geometry.is_file() else set()
    if any(name not in zone or Path(name).name != name or '/' in name or '\\' in name for name in names):
        raise KeyError('Selection contains an unknown building.')
    analyses = [name for name in _names(_scenario_path(locator, locator.get_analysis_parent_folder()))
                if _scenario_path(locator, locator.get_final_energy_folder(name)).is_dir()]
    if whatif_name and whatif_name not in analyses:
        raise KeyError('Unknown Final Energy analysis.')
    areas = pd.Series(dtype=float)
    if annual:
        # Gross floor area as Demand, or the selected Final Energy analysis, published it.
        summary = _scenario_path(locator, locator.get_final_energy_buildings_file(whatif_name) if whatif_name
                                 else locator.get_total_demand())
        if summary.is_file():
            try:
                table = pd.read_csv(summary, dtype={'name': str}, usecols=lambda col: col in ('name', 'GFA_m2', 'type'))
            except pd.errors.EmptyDataError:
                table = pd.DataFrame()
            if {'name', 'GFA_m2'} <= set(table.columns):
                if 'type' in table:
                    table = table[table['type'] == 'building']
                areas = pd.to_numeric(table.set_index('name')['GFA_m2'], errors='coerce')
    saved: dict[str, Any] = {}
    if whatif_name:
        path = locator.find_analysis_configuration_file(whatif_name)
        if path:
            _scenario_path(locator, path)
            saved = locator.read_analysis_configuration(whatif_name) or {}
    metadata = saved.get('metadata') or {}
    if metadata.get('whatif_name', whatif_name) != whatif_name:
        raise ValueError('The saved configuration belongs to a different Final Energy analysis.')
    db = selection.db
    supply_rows = _table(locator, locator.get_building_supply(), 'name')
    hvac_rows = _table(locator, locator.get_building_air_conditioning(), 'name')
    networks: list[str] = []
    if whatif_name:
        network_name = metadata.get('network_name')
    else:
        # A network matters only to a building whose supply is at the district scale.
        if any(_lookup(getattr(db, table), _lookup(supply_rows, name).get(f'supply_type_{suffix}')).get('scale') == 'DISTRICT'
               for name in names for _, suffix, table, _ in SERVICES):
            networks = [name for name in _names(_scenario_path(locator, locator.get_thermal_network_folder()))
                        if locator.find_network_connectivity_file(name)]
        if network_name is None:
            network_name = networks[0] if len(networks) == 1 else config.final_energy.network_name
    network, connections, plans, phase_buildings = _network_context(locator, network_name, whatif_name, phasing_plan)
    selection.network = network
    panels = parse_solar_panel_configuration(config) if not whatif_name else {}
    solar_buildings: set[str] = set()
    if any(panels.values()):
        # An empty building selection means the whole zone, as for the solar technology tool.
        parameter = config.get_parameter('solar-technology:buildings')
        selected = parameter.replace_references(parameter.get_raw())
        solar_buildings = (set(parse_string_to_list(selected)) & zone) if selected else zone
    graphs: list[dict[str, Any]] = []
    for name in names:
        snapshot = (saved.get('buildings') or {}).get(name)
        hub = Hub(name, selection, historical=bool(whatif_name and snapshot))
        if hub.historical and snapshot:
            # An analysis changes the supply systems only; HVAC is always the building's own.
            row, systems = _lookup(hvac_rows, name), snapshot
        else:
            row = {**_lookup(supply_rows, name), **_lookup(hvac_rows, name)}
            systems = _resolve(hub, row)
            if network and not whatif_name:
                for service, table, code in (
                    ('space_heating', db.heating, config.final_energy.hs_booster_type_building),
                    ('hot_water', db.hot_water, config.final_energy.dhw_booster_type_building),
                ):
                    if code and (systems.get(service) or {}).get('scale') == 'DISTRICT':
                        if table is None:
                            hub.notes.append(f'{code}: Missing {service} supply database.')
                            continue
                        try:
                            booster = parse_supply_assembly(code, table, locator, service, network)
                            systems[service + '_booster'] = {**booster, 'network_name': network}
                        except (ValueError, KeyError) as exc:
                            hub.notes.append(f'{code}: {exc}')
            if name in solar_buildings:
                systems['solar'] = panels
            dhw = systems.get('hot_water') or {}
            if dhw.get('type') == 'SC' and not any(
                    (code or '').startswith('SC_') for code in systems.get('solar', {}).values()):
                hub.notes.append(f"{dhw['assembly_code']} requires a selected solar collector on this building.")
            if whatif_name:
                hub.notes.append('No saved supply configuration for this building. Showing current equipment.')
            if not row:
                hub.notes.append('Building supply and HVAC properties are unavailable.')
        membership = connections if not phasing_plan else {
            kind: info for kind, info in connections.items() if name in phase_buildings.get(kind, set())
        }
        _graph(hub, row, systems, membership)
        if annual and not hub.historical and 'dhw-storage' in hub.nodes:
            # Demand uses one hour of peak draw from the building's occupancy schedule. An analysis
            # saves no tank size, and today's schedule may not be the one it used.
            schedule = _read_result(locator, locator.get_occupancy_model_file(name), {'Vww_lph'})
            if schedule and schedule['year'] and 'Vww_lph' in schedule['values']:
                draw = schedule['values']['Vww_lph']
                if draw.notna().all() and draw.ge(0).all():
                    hub.nodes['dhw-storage'].update(V_tank_m3=float(draw.max()) / 1000, size_file=schedule['file'])
        datasets = _results(hub, config, membership)
        _settle(hub, datasets)
        _balances(hub, datasets)
        graph = hub.finish(datasets)
        area = areas.get(name)
        if pd.notna(area) and math.isfinite(area) and area >= 0:
            graph['GFA_m2'] = float(area)
        if not graph['has_results']:
            hub.notes.append('No published readings for this building.' if annual else
                             'No published readings for this period.')
        elif annual and not any(item['meter'] for item in graph['nodes'] + graph['edges']):
            hub.notes.append('Only hourly results are available for this building.')
        graphs.append(graph)
    return {'graphs': graphs, 'analyses': analyses, 'networks': networks, 'network': network, 'plans': plans}
