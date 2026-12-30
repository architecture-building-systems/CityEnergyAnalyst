"""Regression coverage for read-only energy hub topology and published meters."""
from pathlib import Path
import shutil

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point

import cea
from cea.analysis.energy_hub import energy_hub
from cea.inputlocator import InputLocator
from cea.interfaces.dashboard.api.energy_hub import EnergyHubResponse
from cea.interfaces.dashboard.dependencies import CEAStatelessConfig
from cea.utilities.date import get_date_range_hours_from_year
from cea.analysis.final_energy.calculation import (
    calculate_building_final_energy,
    classify_carrier_column,
    load_supply_configuration,
)
from cea.visualisation.format.plot_colours import COLOURS_TO_RGB


def csv(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(path, index=False)


def _parent(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def scenario(tmp_path):
    locator = InputLocator(str(tmp_path), plugins=[])
    ch = Path(cea.__file__).parent / 'databases' / 'CH'
    for folder in ('ASSEMBLIES/SUPPLY', 'ASSEMBLIES/HVAC', 'COMPONENTS/CONVERSION', 'COMPONENTS/FEEDSTOCKS',
                   'ARCHETYPES/CONSTRUCTION'):
        shutil.copytree(ch / folder, Path(locator.get_db4_folder()) / folder)
    zone = Path(locator.get_zone_geometry())
    zone.parent.mkdir(parents=True)
    gpd.GeoDataFrame({'name': ['A', 'B']}, geometry=[Point(0, 0), Point(1, 1)], crs=2056).to_file(zone)
    archetype = pd.read_csv(locator.get_database_archetypes_construction_type()).iloc[0]
    for prefix, path in [('supply_', locator.get_building_supply()), ('hvac_', locator.get_building_air_conditioning())]:
        csv(path, [{'name': name, **archetype.filter(like=prefix).to_dict()} for name in ('A', 'B')])
    config = CEAStatelessConfig()
    config.scenario = str(tmp_path)
    return locator, config, archetype


def graph_items(graph):
    return graph['nodes'] + graph['edges']


def test_saved_archetype_matches_current_equipment_and_demand_marks_delivered_heat(scenario):
    locator, config, row = scenario
    response = energy_hub(locator, config, const_type=row.const_type)
    EnergyHubResponse.model_validate(response)
    archetype = response['graphs'][0]
    current = energy_hub(locator, config, ['A'])['graphs'][0]
    assert current['nodes'] == archetype['nodes']
    assert current['edges'] == archetype['edges']
    assert all(item['meter'] is None for item in graph_items(archetype))
    # Lines take the colour of what they carry, as in CEA's demand plots. Only the GRID supply
    # node keeps the GRID carrier's red; the line from it carries electricity.
    edges = {edge['carrier']: (edge['colour'], edge['family']) for edge in archetype['edges']}
    assert edges['GRID'] == (COLOURS_TO_RGB['green'], 'Electricity')
    assert edges['electricity'] == (COLOURS_TO_RGB['green'], 'Electricity')
    assert edges['OIL'] == (COLOURS_TO_RGB['grey'], 'Fuel')
    assert edges['space_heating'] == (COLOURS_TO_RGB['red'], 'Heat')
    assert edges['hot_water'] == (COLOURS_TO_RGB['orange'], 'Heat')
    nodes = {n['id']: n for n in archetype['nodes']}
    assert nodes['input:GRID']['colour'] == COLOURS_TO_RGB['red']
    # Each end use names its supply assembly, also when the assembly supplies nothing.
    assert nodes['space_cooling']['supply'] == row.supply_type_cs
    assert nodes['electricity']['supply'] == row.supply_type_el
    assert nodes['electricity-bus']['kind'] == 'junction'
    assert nodes['electricity-bus']['colour'] == COLOURS_TO_RGB['green']
    boiler = nodes['space_heating:primary']
    assert boiler['ratings'][0]['label'] == 'Efficiency' and boiler['ratings'][0]['format'] == 'percent'
    assert boiler['ratings'][0]['value'] == boiler['efficiency']
    csv(locator.get_demand_results_file('A'), [{'date': '2020-01-01 00:00:00', 'Qhs_sys_kWh': 0}])
    a, b = energy_hub(locator, config, ['A', 'B'], day=1)['graphs']
    heating, = [edge for edge in a['edges'] if edge['target'] == 'space_heating']
    assert heating['meter']['column'] == 'Qhs_sys_kWh' and heating['meter']['values'] == [0]
    # Demand publishes no fuel, so fuel and boiler losses stay unknown until Final Energy runs.
    assert all(item['meter'] is None for item in graph_items(a)
               if item.get('carrier') == 'OIL' or item.get('table') == 'BOILERS')
    assert all(item['meter'] is None for item in graph_items(b))


def test_boiler_losses_and_fuel_totals_come_from_final_energy_and_preserve_missing_hours(scenario):
    locator, config, _ = scenario
    boiler = {'scale': 'BUILDING', 'primary_component': 'BO1', 'carrier': 'OIL', 'assembly_code': 'oil',
              'efficiency': 0.8}
    locator.write_analysis_configuration('oil', {'buildings': {'A': {'space_heating': boiler, 'hot_water': boiler}}})
    csv(locator.get_final_energy_building_file('A', 'oil'), [
        {'date': '2020-01-01 00:00:00', 'Qhs_sys_kWh': 8, 'Qhs_sys_OIL_kWh': 10,
         'Qww_sys_kWh': 4, 'Qww_sys_OIL_kWh': 5},
        {'date': '2020-01-01 01:00:00', 'Qhs_sys_kWh': 0, 'Qhs_sys_OIL_kWh': 0,
         'Qww_sys_kWh': 1, 'Qww_sys_OIL_kWh': None}])
    daily = energy_hub(locator, config, ['A'], 'oil', day=1)
    EnergyHubResponse.model_validate(daily)
    nodes = {n['id']: n for n in daily['graphs'][0]['nodes']}
    heating_loss = nodes['space_heating:primary']['meter']
    assert heating_loss['values'] == [2, 0] and heating_loss['label'] == 'Conversion loss'
    assert nodes['hot_water:primary']['meter']['values'] == [1, None]
    total = nodes['input:OIL']['meter']
    assert total['values'] == [15, None] and total['calculated'] and total['label'] is None
    assert total['source_columns'] == ['Qhs_sys_OIL_kWh', 'Qww_sys_OIL_kWh']
    # A day keeps the annual graph's structure.
    annual = energy_hub(locator, config, ['A'], 'oil')['graphs'][0]
    assert {n['id'] for n in annual['nodes']} == set(nodes)


def test_every_hub_column_is_published_by_final_energy(scenario):
    """Contract: Final Energy writes every column the hub reads for its saved configuration."""
    locator, config, _ = scenario
    dates = get_date_range_hours_from_year(2020)
    csv(locator.get_demand_results_file('A'), pd.DataFrame(
        {'date': dates, 'Qhs_sys_kWh': 2., 'Qww_sys_kWh': 1., 'Qcs_sys_kWh': 3., 'E_sys_kWh': 4.}))
    systems = load_supply_configuration('A', locator, config)
    final = calculate_building_final_energy('A', locator, config)
    output = Path(locator.get_final_energy_building_file('A', 'run'))
    output.parent.mkdir(parents=True, exist_ok=True)
    final.to_csv(output, index=False)
    locator.write_analysis_configuration('run', {'buildings': {'A': systems}})
    response = energy_hub(locator, config, ['A'], 'run')
    EnergyHubResponse.model_validate(response)
    graph = response['graphs'][0]
    found = {item['meter']['column'] for item in graph_items(graph) if item['meter']}
    carriers = [c for c in final.columns if classify_carrier_column(c) and final[c].any()]
    assert carriers
    missing = [c for c in carriers if c not in found]
    assert not missing, f'Final Energy columns the hub does not attribute: {missing}'


def test_current_properties_and_a_saved_analysis_show_the_same_flows(scenario):
    """The same supply systems give the same lines and values, whichever view shows them."""
    locator, config, _ = scenario
    dates = get_date_range_hours_from_year(2020)
    demand = pd.DataFrame({'date': dates, 'Qhs_sys_kWh': 2., 'Qww_sys_kWh': 1., 'Qww_kWh': .75,
                           'Qcs_sys_kWh': 3., 'E_sys_kWh': 4.})
    csv(locator.get_demand_results_file('A'), demand)
    calculate_building_final_energy('A', locator, config).to_csv(
        _parent(locator.get_final_energy_building_file('A', 'run')), index=False, float_format='%.3f')
    locator.write_analysis_configuration('run', {'buildings': {'A': load_supply_configuration('A', locator, config)}})

    def flows(**kwargs):
        graph = energy_hub(locator, config, ['A'], **kwargs)['graphs'][0]
        return ({(e['source'], e['target'], (e['meter'] or {}).get('column'),
                  tuple((e['meter'] or {}).get('values', [(e['meter'] or {}).get('value')]))) for e in graph['edges']},
                {(n['id'], (n['meter'] or {}).get('label')) for n in graph['nodes']}, graph['notes'])

    for day in (None, 3):
        edges, nodes, notes = flows(day=day)
        assert (edges, nodes, notes) == flows(whatif_name='run', day=day)
        assert not notes and all(column for _, _, column, _ in edges)
        assert ('dhw-storage', 'Tank and distribution loss') in nodes
    # A saved analysis does not borrow the taps of a later Demand run.
    csv(locator.get_demand_results_file('A'), demand.assign(Qww_sys_kWh=5.))
    edges, _, notes = flows(whatif_name='run')
    assert next(column for source, _, column, _ in edges if source == 'dhw-storage') is None
    assert any('Demand has changed' in note for note in notes)


def test_supply_tables_are_read_once_per_request_not_once_per_building(scenario, monkeypatch):
    locator, config, _ = scenario
    demand = pd.DataFrame({'date': get_date_range_hours_from_year(2020), 'Qhs_sys_kWh': 2., 'Qww_sys_kWh': 1.,
                           'Qww_kWh': .75, 'Qcs_sys_kWh': 3., 'E_sys_kWh': 4.})
    for name in ('A', 'B'):
        csv(locator.get_demand_results_file(name), demand)
    folders = [Path(locator.get_building_supply()), Path(locator.get_db4_folder()) / 'ASSEMBLIES' / 'SUPPLY']
    reads = []
    read_csv = pd.read_csv

    def counted(path, *args, **kwargs):
        if any(Path(path).resolve().is_relative_to(folder.resolve()) for folder in folders):
            reads.append(Path(path).name)
        return read_csv(path, *args, **kwargs)

    monkeypatch.setattr(pd, 'read_csv', counted)
    one = energy_hub(locator, config, ['A'])['graphs']
    reads_for_one = sorted(reads)
    reads.clear()
    both = energy_hub(locator, config, ['A', 'B'])['graphs']
    assert all(graph['has_results'] and not graph['notes'] for graph in both)
    assert both[0] == one[0]
    assert reads_for_one and sorted(reads) == reads_for_one


def test_a_booster_is_drawn_only_when_final_energy_uses_it(scenario):
    locator, config, _ = scenario
    district = {'scale': 'DISTRICT', 'carrier': 'DH', 'assembly_code': 'dh', 'network_name': 'north'}
    booster = {'scale': 'BUILDING', 'carrier': 'WOOD', 'primary_component': 'BO6', 'assembly_code': 'wood',
               'network_name': 'north'}
    locator.write_network_connectivity('north', {'networks': {'DH': {'per_building_services': {'A': ['space_heating']}}}})
    locator.write_analysis_configuration('run', {
        'metadata': {'network_name': 'north'},
        'buildings': {'A': {'space_heating': district, 'space_heating_booster': booster}}})

    def nodes(**columns):
        csv(locator.get_final_energy_building_file('A', 'run'),
            [{'date': '2020-01-01 00:00:00', 'Qhs_sys_kWh': 3, **columns}])
        return {n['id'] for n in energy_hub(locator, config, ['A'], 'run', day=1)['graphs'][0]['nodes']}

    assert not {'space_heating:booster', 'input:WOOD'} & nodes()
    assert {'space_heating:booster', 'input:WOOD'} <= nodes(Qhs_booster_kWh=1, Qhs_booster_WOOD_kWh=2)


def test_networks_are_offered_only_for_a_district_supply(scenario):
    locator, config, _ = scenario
    for name in ('north', 'south'):
        locator.write_network_connectivity(name, {'networks': {}})
    response = energy_hub(locator, config, ['A'])
    assert response['networks'] == [] and response['network'] is None
    heating = pd.read_csv(locator.get_database_assemblies_supply_heating())
    props = pd.read_csv(locator.get_building_supply())
    props['supply_type_hs'] = heating.loc[heating.scale == 'DISTRICT', 'code'].iloc[0]
    props.to_csv(locator.get_building_supply(), index=False)
    response = energy_hub(locator, config, ['A'])
    assert response['networks'] == ['north', 'south'] and response['network'] is None
    shutil.rmtree(Path(locator.get_thermal_network_folder()) / 'south')
    response = energy_hub(locator, config, ['A'])
    assert response['networks'] == ['north'] and response['network'] == 'north'


def test_every_hub_solar_column_is_published_by_final_energy(scenario, monkeypatch):
    """Contract: the hub's panel columns are the ones Final Energy writes for each facade."""
    import cea.analysis.final_energy.calculation as calculation
    from cea.analysis.energy_hub import _solar_columns
    locator, config, _ = scenario
    panels = {'roof': 'PV_PV1', 'wall_south': 'PVT_PV1_FP', 'wall_north': 'SC_ET'}
    for face, model in panels.items():
        csv(Path(locator.get_potentials_solar_folder()) / f'{model}_total.csv', [{'energy': 8}])
        setattr(config.solar_technology, f'panels_on_{face}', model)
    # Every surface of every potential file produces one unit, so every column is written.
    surfaces = ('roofs_top', 'walls_north', 'walls_south', 'walls_east', 'walls_west')
    columns = [f'{prefix}_{surface}_{kind}_kWh' for surface in surfaces for kind in ('E', 'Q')
               for prefix in ('PV', 'PVT_FP', 'SC_ET')]
    monkeypatch.setattr(calculation, 'read_solar_generation_file',
                        lambda *_: pd.DataFrame(1.0, index=range(2), columns=columns))
    published = {c for c in calculation.calculate_solar_generation('A', config, locator) if 'radiation' not in c}
    assert published == {c for face, model in panels.items() for c in _solar_columns(face, model).values()}


def test_ventilation_is_part_of_building_electricity_without_technical_results(scenario):
    locator, config, _ = scenario
    path = locator.get_building_air_conditioning()
    hvac = pd.read_csv(path)
    hvac['hvac_type_vent'] = hvac.name.map({'A': 'HVAC_VENTILATION_AS1', 'B': 'HVAC_VENTILATION_AS0'})
    hvac.to_csv(path, index=False)
    # Default Demand output: fan electricity is inside E_sys and Eve_kWh is not published.
    csv(locator.get_demand_results_file('A'), [{'date': '2020-01-01 00:00:00', 'E_sys_kWh': 3.5}])
    mechanical, window = energy_hub(locator, config, ['A', 'B'], day=1)['graphs']
    for graph in (mechanical, window):
        assert not any(n['id'] == 'ventilation-system' for n in graph['nodes'])
        assert not any(e['carrier'] == 'air' for e in graph['edges'])
        assert not any('Eve_kWh' in note or 'retain' in note for note in graph['notes'])
    electricity = next(n for n in mechanical['nodes'] if n['id'] == 'electricity')
    assert electricity['meter']['values'] == [3.5] and 'Eve' in electricity['meter']['description']
    assert mechanical['ventilation']['label'] == 'Mechanical ventilation'
    assert window['ventilation']['label'] == 'Window ventilation'
    assert window['ventilation']['hvac_type_vent'] == 'HVAC_VENTILATION_AS0'


def test_building_area_comes_from_demand_or_the_selected_analysis(scenario):
    locator, config, row = scenario
    csv(locator.get_total_demand(), [{'name': 'A', 'GFA_m2': 400}, {'name': 'B', 'GFA_m2': 200}])
    current = energy_hub(locator, config, ['B', 'A'])['graphs']
    assert [g['GFA_m2'] for g in current] == [200, 400]
    assert 'GFA_m2' not in energy_hub(locator, config, const_type=row.const_type)['graphs'][0]
    csv(locator.get_final_energy_buildings_file('saved'), [{'name': 'A', 'type': 'building', 'GFA_m2': 320.5}])
    locator.write_analysis_configuration('saved', {'buildings': {'A': {'solar': {}}}})
    assert energy_hub(locator, config, ['A'], 'saved')['graphs'][0]['GFA_m2'] == 320.5


def test_tank_size_and_daily_readings_keep_the_charge_and_tap_boundaries(scenario):
    locator, config, _ = scenario
    dates = get_date_range_hours_from_year(2020)
    schedule = pd.DataFrame({'date': dates, 'Vww_lph': 10.})
    schedule.loc[25, 'Vww_lph'] = 250.
    csv(locator.get_occupancy_model_file('A'), schedule)
    csv(locator.get_demand_results_file('A'), pd.DataFrame({'date': dates[:26], 'Qww_sys_kWh': 3., 'Qww_kWh': 2.}))
    annual = energy_hub(locator, config, ['A'])['graphs'][0]
    tank = next(n for n in annual['nodes'] if n['id'] == 'dhw-storage')
    assert tank['V_tank_m3'] == .25 and tank['size_file'].endswith('/occupancy/A.csv')
    # An analysis saves no tank size, so it does not borrow today's.
    locator.write_analysis_configuration('run', {'buildings': {'A': load_supply_configuration('A', locator, config)}})
    csv(locator.get_final_energy_building_file('A', 'run'), [{'date': dates[0], 'Qww_sys_kWh': 3.}])
    saved = next(n for n in energy_hub(locator, config, ['A'], 'run')['graphs'][0]['nodes'] if n['id'] == 'dhw-storage')
    assert 'V_tank_m3' not in saved
    daily = energy_hub(locator, config, ['A'], day=2)['graphs'][0]
    charge, = [e['meter'] for e in daily['edges'] if e['target'] == 'dhw-storage']
    taps, = [e['meter'] for e in daily['edges'] if e['source'] == 'dhw-storage']
    assert (charge['hour'], charge['column'], charge['values']) == (25, 'Qww_sys_kWh', [3., 3.])
    assert (taps['column'], taps['values']) == ('Qww_kWh', [2., 2.])
    assert pd.Timestamp(taps['dates'][1]) == dates[25]
    # Heat charged into the tank minus heat at the taps: tank and distribution losses.
    loss = next(n['meter'] for n in daily['nodes'] if n['id'] == 'dhw-storage')
    assert (loss['values'], loss['label'], loss['calculated']) == ([1., 1.], 'Tank and distribution loss', True)
    assert loss['source_columns'] == ['Qww_sys_kWh', 'Qww_kWh']


def test_archetype_reloads_an_edited_component(scenario):
    locator, config, archetype = scenario
    def heating():
        graph = energy_hub(locator, config, const_type=archetype.const_type)['graphs'][0]
        return next(n for n in graph['nodes'] if n['id'] == 'space_heating:primary')

    before = heating()
    path = locator.get_db4_components_conversion_conversion_technology_csv('BOILERS')
    components = pd.read_csv(path)
    selected = components.code == before['component']
    assert before['table'] == 'BOILERS'
    assert before['description'] == before['label'] == components.loc[selected, 'description'].iloc[0]
    components.loc[selected, ['min_eff_rating', 'description']] = [0.65, 'Custom scenario boiler']
    components.to_csv(path, index=False)
    after = heating()
    assert after['efficiency'] == 0.65 != before['efficiency']
    assert after['description'] == after['label'] == 'Custom scenario boiler'
    components.loc[selected, 'description'] = ''
    components.to_csv(path, index=False)
    missing = heating()
    assert missing['description'] is None
    assert missing['label'] == components.loc[selected, 'type'].iloc[0]


def test_annual_default_uses_complete_meters_and_keeps_partial_years_inspectable(scenario):
    locator, config, _ = scenario
    dates = get_date_range_hours_from_year(2020)
    readings = pd.DataFrame({'date': dates, 'Qhs_sys_kWh': 2.0, 'E_sys_kWh': 0.0, 'Qcs_sys_kWh': 1.0})
    readings.loc[0, 'Qhs_sys_kWh'] = 3
    readings.loc[4, 'Qcs_sys_kWh'] = float('nan')
    csv(locator.get_demand_results_file('A'), readings)
    a, b = energy_hub(locator, config, ['A', 'B'])['graphs']
    meters = {n['id']: n['meter'] for n in a['nodes']}
    assert meters['space_heating']['value'] == 2 * len(dates) + 1
    assert meters['space_heating']['year'] == 2020 and 'hour' not in meters['space_heating']
    assert meters['electricity']['value'] == 0 and meters['space_cooling'] is None
    assert a['has_results'] and not b['has_results']
    csv(locator.get_demand_results_file('B'), readings.head(1))
    partial = energy_hub(locator, config, ['B'])['graphs'][0]
    assert partial['has_results'] and not any(i['meter'] for i in graph_items(partial))


def test_saved_system_selects_its_panels_and_building_results(scenario):
    locator, config, _ = scenario
    system = {'scale': 'BUILDING', 'carrier': 'NATURALGAS', 'assembly_code': 'historical',
              'primary_component': 'BO1', 'type': None}
    selected = {'space_heating': system, 'solar': {'roof': 'PVT_PV1_FP'}}
    for model in ('PVT_PV1_FP', 'PV_PV2'):
        csv(Path(locator.get_potentials_solar_folder()) / f'{model}_total.csv', [{'energy': 8}])
    locator.write_analysis_configuration('retrofit', {'buildings': {'A': selected, 'B': selected}})
    output = locator.get_final_energy_building_file('A', 'retrofit')
    csv(output, [{'date': f'2020-01-01 0{i}:00:00', 'Qhs_sys_NATURALGAS_kWh': i * 2,
                  'PV_roof_kWh': 80, 'PVT_FP_roof_E_kWh': 0, 'PVT_FP_roof_Q_kWh': 4} for i in range(2)])
    a, b = energy_hub(locator, config, ['A', 'B'], 'retrofit', day=1)['graphs']
    values = {e['meter']['column']: e['meter'] for e in a['edges'] if e['meter']}
    assert {c: m['values'][1] for c, m in values.items()} == {
        'Qhs_sys_NATURALGAS_kWh': 2, 'PVT_FP_roof_E_kWh': 0, 'PVT_FP_roof_Q_kWh': 4}
    assert all(m['file'].endswith('/retrofit/final-energy/A.csv') and m['dates'][1] == '2020-01-01 01:00:00'
               and m['hour'] == 1 and m['unit'] == 'kWh' for m in values.values())
    assert all(item['meter'] is None for item in graph_items(b))
    # A CSV on its own cannot attribute a meter to current equipment.
    locator.write_analysis_configuration('retrofit', {'buildings': {}})
    assert all(item['meter'] is None for item in graph_items(energy_hub(locator, config, ['A'], 'retrofit')['graphs'][0]))


def test_solar_potentials_do_not_select_equipment(scenario):
    locator, config, _ = scenario
    for model in ('PV_PV1', 'PV_PV2'):
        csv(Path(locator.get_potentials_solar_folder()) / f'{model}_total.csv', [{'energy': 8}])
    assert not any(n.get('surface') for n in energy_hub(locator, config, ['A'])['graphs'][0]['nodes'])
    config.solar_technology.panels_on_roof = 'PV_PV2'
    config.solar_technology.buildings = ['A']
    a, b = energy_hub(locator, config, ['A', 'B'])['graphs']
    assert [n['label'] for n in a['nodes'] if n.get('surface')] == ['PV_PV2 on roof']
    assert not any(n.get('surface') for n in b['nodes'])
    assert all(e['meter'] is None for e in a['edges'])


def test_chp_output_and_cooling_tower_share_only_attributable_meters(scenario):
    locator, config, _ = scenario
    chp = pd.read_csv(locator.get_db4_components_conversion_conversion_technology_csv('COGENERATION_PLANTS')).iloc[0].code
    systems = {
        'space_heating': {'scale': 'BUILDING', 'primary_component': chp, 'carrier': 'NATURALGAS', 'assembly_code': 'CHP'},
        'space_cooling': {'scale': 'BUILDING', 'primary_component': 'CH2', 'tertiary_component': 'CT1',
                          'carrier': 'GRID', 'assembly_code': 'cooling', 'efficiency': 4},
        'hot_water': {'scale': 'BUILDING', 'primary_component': 'HP1', 'carrier': 'GRID', 'assembly_code': 'hp'},
    }
    locator.write_analysis_configuration('coupled', {'buildings': {'A': systems}})
    csv(locator.get_final_energy_building_file('A', 'coupled'),
        [{'date': '2020-01-01 00:00:00', 'Qcs_sys_kWh': 30, 'Qcs_sys_GRID_kWh': 8, 'Qhs_sys_NATURALGAS_kWh': 21}])
    response = energy_hub(locator, config, ['A'], 'coupled', day=1)
    EnergyHubResponse.model_validate(response)
    graph = response['graphs'][0]
    assert next(e for e in graph['edges'] if e['target'] == 'generation')['meter'] is None
    assert next(n for n in graph['nodes'] if n['id'] == 'cooling-supply')['kind'] == 'junction'
    assert next(e for e in graph['edges'] if e['target'] == 'cooling-supply')['meter']['values'] == [8]
    assert all(e['meter'] is None for e in graph['edges']
               if e['target'] == 'cooling-tower' and e['carrier'] != 'condenser heat')
    assert not any(e['source'] == 'cooling-tower' for e in graph['edges'])
    # Condenser heat is rejected to ambient: neutral grey, its own family, never "heating".
    condenser, = [e for e in graph['edges'] if e['carrier'] == 'condenser heat']
    assert (condenser['colour'], condenser['family'], condenser['flow_label']) == (
        COLOURS_TO_RGB['grey_light'], 'Heat rejection', 'Heat rejection')
    # Cooling load plus the chiller's own electricity; the purchase (8) also holds the tower fan.
    assert condenser['meter']['values'] == [37.5] and condenser['meter']['calculated']
    assert condenser['meter']['source_columns'] == ['Qcs_sys_kWh']
    nodes = {n['id']: n for n in graph['nodes']}
    chiller, = nodes['space_cooling:primary']['ratings']
    assert chiller['value'] == 4  # The analysis's own COP, not the database's.
    assert (chiller['column'], chiller['label'], chiller['format'], chiller['unit']) == (
        'min_eff_rating', 'COP', 'ratio', '[W_th/W_el]')
    tower, = nodes['cooling-tower']['ratings']
    assert (tower['column'], tower['format']) == ('aux_power', 'percent') and tower['value'] > 0
    assert {r['column'] for r in nodes['space_heating:primary']['ratings']} == {'therm_eff_design', 'elec_eff_design'}
    heat_pump, = nodes['hot_water:primary']['ratings']
    # The analysis saved no efficiency for this heat pump or the tower, so theirs are today's.
    assert (heat_pump['label'], heat_pump['format']) == ('Seasonal COP (current database)', 'ratio') and heat_pump['value'] > 1
    assert sum(1 for e in graph['edges'] if e['meter']) == 4


def test_network_substation_meters_only_connected_buildings(scenario):
    locator, config, _ = scenario
    heating = pd.read_csv(locator.get_database_assemblies_supply_heating())
    props = pd.read_csv(locator.get_building_supply())
    props['supply_type_hs'] = heating.loc[heating.scale == 'DISTRICT', 'code'].iloc[0]
    props.to_csv(locator.get_building_supply(), index=False)
    locator.write_network_connectivity('north', {'networks': {'DH': {'per_building_services': {'A': ['space_heating']}}}})

    def deliveries(**kwargs):
        graphs = energy_hub(locator, config, ['A', 'B'], day=1, network_name='north', **kwargs)['graphs']
        return [next(e['meter'] for e in g['edges'] if e['carrier'] == 'DH') for g in graphs]

    assert deliveries() == [None, None]
    for name in ('A', 'B'):
        csv(locator.get_thermal_network_substation_results_file(name, 'DH', 'north'),
            [{'date': '2020-01-01 00:00:00', 'Qhs_dh_W': 2500}])
    a, b = deliveries()
    assert a['values'] == [2.5] and a['column'] == 'Qhs_dh_W' and b is None


def test_a_failed_solar_retry_keeps_the_original_error(scenario, monkeypatch):
    import cea.analysis.energy_hub as hub_module
    locator, config, _ = scenario
    csv(locator.get_demand_results_file('A'), [{'date': '2020-01-01 00:00:00', 'Qww_sys_kWh': 1.}])
    csv(Path(locator.get_potentials_solar_folder()) / 'SC_ET_total.csv', [{'energy': 8}])
    config.solar_technology.panels_on_roof = 'SC_ET'

    def calculate(name, locator, config, *_):
        raise ValueError('Run solar-collector first.' if config.solar_technology.panels_on_roof
                         else 'No SC panel is configured.')

    monkeypatch.setattr(hub_module, 'calculate_building_final_energy', calculate)
    notes = ' '.join(energy_hub(locator, config, ['A'])['graphs'][0]['notes'])
    assert 'Run solar-collector first.' in notes and 'No SC panel is configured.' not in notes


@pytest.mark.parametrize('day', [None, 1])
def test_boosters_from_another_period_are_unknown(scenario, day):
    locator, config, _ = scenario
    heating = pd.read_csv(locator.get_database_assemblies_supply_heating())
    props = pd.read_csv(locator.get_building_supply())
    props['supply_type_hs'] = heating.loc[heating.scale == 'DISTRICT', 'code'].iloc[0]
    original = pd.read_csv(locator.get_database_archetypes_construction_type()).iloc[0].supply_type_hs
    props.to_csv(locator.get_building_supply(), index=False)
    config.final_energy.hs_booster_type_building = original
    locator.write_network_connectivity('north', {'networks': {'DH': {'per_building_services': {'A': ['space_heating']}}}})
    csv(locator.get_demand_results_file('A'), pd.DataFrame({
        'date': get_date_range_hours_from_year(2021), 'Qhs_sys_kWh': 3., 'Qww_sys_kWh': 1., 'Qww_kWh': .75,
        'Qcs_sys_kWh': 0., 'E_sys_kWh': 4.}))

    def meters(year):
        csv(locator.get_thermal_network_substation_results_file('A', 'DH', 'north'), pd.DataFrame({
            'date': get_date_range_hours_from_year(year), 'Qhs_dh_W': 2000., 'Qww_dh_W': 0.,
            'Qhs_booster_W': 1000., 'Qww_booster_W': 0.}))
        graph = energy_hub(locator, config, ['A'], network_name='north', day=day)['graphs'][0]
        boosters = [e['meter'] for e in graph['edges'] if 'space_heating:booster' in (e['source'], e['target'])]
        electricity = next(n['meter'] for n in graph['nodes'] if n['id'] == 'electricity')
        return boosters, electricity, ' '.join(graph['notes'])

    boosters, electricity, notes = meters(2021)
    assert len(boosters) == 2 and all(boosters) and electricity and 'different periods' not in notes
    boosters, electricity, notes = meters(2019)
    assert len(boosters) == 2 and not any(boosters) and electricity and 'different periods' in notes
