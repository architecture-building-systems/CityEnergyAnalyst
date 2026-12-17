"""
building properties algorithm
"""

# HISTORY:
# J. A. Fonseca  script development          22.03.15


import os

import numpy as np
import pandas as pd
import geopandas as gpd
import cea.config
import cea.inputlocator
from cea.datamanagement.schedule_helper import calc_mixed_schedule, get_lists_of_var_names_and_var_values, \
    get_occupant_densities_from_archetypes

__author__ = "Jimeno A. Fonseca"
__copyright__ = "Copyright 2015, Architecture and Building Systems - ETH Zurich"
__credits__ = ["Jimeno A. Fonseca", "Daren Thomas", "Martin Mosteiro"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Daren Thomas"
__email__ = "cea@arch.ethz.ch"
__status__ = "Production"


# The columns `indoor_comfort_mapper`/`internal_loads_mapper` write, excluding `name`. Module
# constants (not inline literals in those functions) so `archetype_lock.py` can hash exactly the
# columns the mapper produces, without a second, hand-maintained copy that could drift from it.
INDOOR_COMFORT_FIELDS = (
    'Tcs_set_C',
    'Ths_set_C',
    'Tcs_setb_C',
    'Ths_setb_C',
    'Ve_lsp',
    'RH_min_pc',
    'RH_max_pc',
)

INTERNAL_LOADS_FIELDS = (
    'Occ_m2p',
    'Qs_Wp',
    'X_ghp',
    'Ea_Wm2',
    'El_Wm2',
    'Ed_Wm2',
    'Ev_kWveh',
    'Qcre_Wm2',
    'Vww_ldp',
    'Vw_ldp',
    'Qhpro_Wm2',
    'Qcpro_Wm2',
    'Epro_Wm2',
)


def archetypes_mapper(locator: cea.inputlocator.InputLocator,
                      update_architecture_dbf: bool,
                      update_air_conditioning_systems_dbf: bool,
                      update_indoor_comfort_dbf: bool,
                      update_internal_loads_dbf: bool,
                      update_supply_systems_dbf: bool,
                      update_schedule_operation_cea: bool,
                      list_buildings: list[str],
                      ):
    """
    algorithm to query building properties from statistical database
    Archetypes_HVAC_properties.csv. for more info check the integrated demand
    model of Fonseca et al. 2015. Appl. energy.

    :param InputLocator locator: an InputLocator instance set to the scenario to work on
    :param boolean update_architecture_dbf: if True, update the construction and architecture properties.
    :param boolean update_indoor_comfort_dbf: if True, get properties about thermal comfort.
    :param boolean update_air_conditioning_systems_dbf: if True, get properties about types of HVAC systems, otherwise False.
    :param boolean update_internal_loads_dbf: if True, get properties about internal loads, otherwise False.

    The following files are created by this script, depending on which flags were set:

    - building_HVAC: .dbf
        describes the queried properties of HVAC systems.

    - architecture.dbf
        describes the queried properties of architectural features

    - building_thermal: .shp
        describes the queried thermal properties of buildings

    - indoor_comfort.shp
        describes the queried thermal properties of buildings
    """
    # Get occupancy and age files
    building_typology_df = gpd.read_file(locator.get_zone_geometry())
    db_standards = pd.read_csv(locator.get_database_archetypes_construction_type())['const_type']    # this is named as standard due to the legacy from CEA-3

    verify_building_standards(building_typology_df, db_standards)

    # Every building actually in the zone right now, independent of `list_buildings`. Passed
    # down to `write_building_properties` so it knows the mapping's real scope first-hand,
    # rather than guessing "was this a subset run?" from whether the on-disk CSV happens to
    # have the same columns as the fields it is about to write. That guess broke both ways: a
    # subset run against an old/differently-shaped file overwrote it with just the subset
    # (deleting every other building), and a full run after a building was deleted from the
    # zone left its now-orphaned row behind because the file's shape still matched.
    zone_buildings = set(building_typology_df['name'])

    # Filter by selected buildings
    building_typology_df = building_typology_df[building_typology_df['name'].isin(list_buildings)]

    # Get list of uses, validate, and calculate occupant densities
    list_uses, occupant_densities, _ = get_occupant_densities_from_archetypes(locator, building_typology_df)

    # Get properties about the construction and architecture
    if update_architecture_dbf:
        architecture_mapper(locator, building_typology_df, zone_buildings=zone_buildings)

    # Get properties about types of HVAC systems
    if update_air_conditioning_systems_dbf:
        aircon_mapper(locator, building_typology_df, zone_buildings=zone_buildings)

    if update_indoor_comfort_dbf:
        indoor_comfort_mapper(list_uses, locator, occupant_densities, building_typology_df,
                              zone_buildings=zone_buildings)

    if update_internal_loads_dbf:
        internal_loads_mapper(list_uses, locator, occupant_densities, building_typology_df,
                              zone_buildings=zone_buildings)

    if update_schedule_operation_cea:
        calc_mixed_schedule(locator, building_typology_df, zone_buildings=zone_buildings)

    if update_supply_systems_dbf:
        supply_mapper(locator, building_typology_df, zone_buildings=zone_buildings)



def write_building_properties(mapped_df, fields, path, locator, *, zone_buildings):
    """Write mapped building properties, preserving buildings this run did not map.

    Each mapper builds its frame from `building_typology_df`, which `archetypes_mapper` has
    already filtered to `list_buildings`. Writing that frame straight out replaced the whole
    file with the subset -- mapping one building of fifteen left a one-row file and silently
    deleted the other fourteen.

    Rows for buildings in `mapped_df` are replaced; rows for any other building still in the
    zone are kept, in their existing order, with newly-mapped buildings appended. A building no
    longer in the zone at all is dropped, whether or not this run was the one that remapped it --
    an orphaned row must not outlive the building it describes. A full-district run maps every
    zone building at once, so nothing else is left to keep; it behaves exactly as before.

    :param mapped_df: the freshly mapped properties, including a `name` column.
    :param fields: the columns to write, in order.
    :param path: the file to write.
    :param locator: used to create the parent folder.
    :param zone_buildings: every building currently in `zone.shp`, regardless of whether this
        run mapped it -- the caller's first-hand knowledge of the mapping's scope, rather than
        an inference this function would otherwise have to make from the on-disk CSV's columns.
    """
    locator.ensure_parent_folder_exists(path)
    mapped = mapped_df[fields].set_index('name')
    is_subset_run = not set(zone_buildings) <= set(mapped.index)

    if os.path.isfile(path):
        existing = pd.read_csv(path)
        # Compared as sets: the file on disk stores these columns in a different order from
        # `fields`, and requiring the same order meant the merge never ran at all.
        if 'name' in existing.columns and set(existing.columns) == set(fields):
            existing = existing.set_index('name')
            # Drop buildings no longer in the zone before deciding what to keep -- otherwise a
            # building removed from zone.shp would sit in this file forever, since nothing ever
            # asks the mapper to "remap" a building that no longer exists to remove it.
            existing = existing.loc[existing.index.isin(zone_buildings)]
            kept = existing.drop(index=mapped.index, errors='ignore')
            order = list(existing.index) + [n for n in mapped.index if n not in existing.index]
            mapped = pd.concat([kept, mapped]).reindex(order)
        elif 'name' in existing.columns and is_subset_run:
            # A subset run cannot safely blend into a file from an older/different CEA schema:
            # writing just the subset under the new columns would silently delete every building
            # this run did not touch. Stop rather than do that quietly. A full run has no such
            # risk -- it is about to write every zone building regardless.
            raise ValueError(
                f"Cannot merge a partial archetype re-map into {path}: its columns do not match "
                f"the current schema. Re-run the mapper for the whole district to rewrite it.")

    mapped.reset_index()[fields].to_csv(path, index=False)


def remove_building_properties(locator, buildings):
    """Remove `buildings` from every table and schedule `archetypes_mapper` writes.

    For buildings leaving the zone when nothing new is mapped: the mapper drops orphaned rows
    itself (`write_building_properties`), but only as part of mapping something, and never
    deletes per-building schedule files.
    """
    buildings = set(buildings)
    tables = [
        locator.get_building_architecture(),
        locator.get_building_air_conditioning(),
        locator.get_building_comfort(),
        locator.get_building_internal(),
        locator.get_building_supply(),
        locator.get_building_weekly_schedules_monthly_multiplier_csv(),
    ]
    for path in tables:
        if os.path.isfile(path):
            df = pd.read_csv(path)
            df[~df['name'].isin(buildings)].to_csv(path, index=False)
    for building in buildings:
        schedule = locator.get_building_weekly_schedules(building)
        if os.path.isfile(schedule):
            os.remove(schedule)


def indoor_comfort_mapper(list_uses, locator, occupant_densities, building_typology_df, *, zone_buildings):
    comfort_DB = pd.read_csv(locator.get_database_archetypes_use_type())
    # define comfort
    prop_comfort_df = building_typology_df.merge(comfort_DB, left_on='use_type1', right_on='use_type')
    # write to shapefile
    fields = ['name', *INDOOR_COMFORT_FIELDS]
    prop_comfort_df_merged = calculate_average_multiuse(fields,
                                                        prop_comfort_df,
                                                        occupant_densities,
                                                        list_uses,
                                                        comfort_DB)
    write_building_properties(prop_comfort_df_merged, fields, locator.get_building_comfort(), locator,
                              zone_buildings=zone_buildings)

def internal_loads_mapper(list_uses, locator, occupant_densities, building_typology_df, *, zone_buildings):
    internal_DB = pd.read_csv(locator.get_database_archetypes_use_type())
    # define comfort
    prop_internal_df = building_typology_df.merge(internal_DB, left_on='use_type1', right_on='use_type')
    # write to shapefile
    fields = ['name', *INTERNAL_LOADS_FIELDS]
    prop_internal_df_merged = calculate_average_multiuse(fields,
                                                         prop_internal_df,
                                                         occupant_densities,
                                                         list_uses,
                                                         internal_DB)
    write_building_properties(prop_internal_df_merged, fields, locator.get_building_internal(), locator,
                              zone_buildings=zone_buildings)


def supply_mapper(locator, building_typology_df, *, zone_buildings):
    supply_DB = pd.read_csv(locator.get_database_archetypes_construction_type())
    prop_supply_df = building_typology_df.merge(supply_DB, left_on='const_type', right_on='const_type')
    fields = ['name',
              'supply_type_cs',
              'supply_type_hs',
              'supply_type_dhw',
              'supply_type_el']
    write_building_properties(prop_supply_df, fields, locator.get_building_supply(), locator,
                              zone_buildings=zone_buildings)

def aircon_mapper(locator, typology_df, *, zone_buildings):
    air_conditioning_DB = pd.read_csv(locator.get_database_archetypes_construction_type())
    # define HVAC systems types
    prop_HVAC_df = typology_df.merge(air_conditioning_DB, left_on='const_type', right_on='const_type')
    # write to shapefile
    fields = ['name',
              'hvac_type_cs',
              'hvac_type_hs',
              'hvac_type_dhw',
              'hvac_type_ctrl',
              'hvac_type_vent',
              'hvac_heat_starts',
              'hvac_heat_ends',
              'hvac_cool_starts',
              'hvac_cool_ends']
    write_building_properties(prop_HVAC_df, fields, locator.get_building_air_conditioning(), locator,
                              zone_buildings=zone_buildings)


def architecture_mapper(locator, typology_df, *, zone_buildings):
    architecture_DB = pd.read_csv(locator.get_database_archetypes_construction_type())
    prop_architecture_df = typology_df.merge(architecture_DB, left_on='const_type', right_on='const_type')
    fields = ['name',
              'Hs',
              'Ns',
              'Es',
              'occupied_bg',
              'wwr_north',
              'wwr_west',
              'wwr_east',
              'wwr_south',
              'type_mass',
              'type_leak',
              'type_floor',
              'type_part',
              'type_base',
              'type_roof',
              'type_wall',
              'type_win',
              'type_shade']
    write_building_properties(prop_architecture_df, fields, locator.get_building_architecture(), locator,
                              zone_buildings=zone_buildings)

def calc_code(code1, code2, code3, code4):
    return str(code1) + str(code2) + str(code3) + str(code4)


def calc_mainuse(uses_df, uses):
    """
    Calculate a building's main use
    :param uses_df: DataFrame containing the share of each building that corresponds to each occupancy type
    :type uses_df: DataFrame
    :param uses: list of building uses actually available in the area
    :type uses: list

    :return mainuse: array containing each building's main occupancy
    :rtype mainuse: ndarray

    """

    # print a warning if there are equal shares of more than one "main" use
    # check if 'name' is already the index, this is necessary because the function is used in data-helper
    #  and in building properties
    if uses_df.index.name not in ['name']:
        # this is the behavior in data-helper
        indexed_df = uses_df.set_index('name')
    else:
        # this is the behavior in building-properties
        indexed_df = uses_df.copy()
        uses_df = uses_df.reset_index()

    for building in indexed_df.index:
        mainuses = [use for use in uses if
                    (indexed_df.loc[building, use] == indexed_df.max(axis=1)[building]) and (use != 'PARKING')]
        if len(mainuses) > 1:
            print("%s has equal share of %s; the construction properties and systems for %s will be used." % (
                building, ' and '.join(mainuses), mainuses[0]))

    # get array of main use for each building
    databaseclean = uses_df[uses].transpose()
    array_max = np.array(databaseclean[databaseclean[:] > 0].idxmax(skipna=True), dtype='S10')
    for i in range(len(array_max)):
        if databaseclean[i][array_max[i]] != 1:
            databaseclean[i][array_max[i]] = 0
    array_second = np.array(databaseclean[databaseclean[:] > 0].idxmax(skipna=True), dtype='S10')
    mainuse = np.array(map(calc_comparison, array_second, array_max))

    return mainuse


def calc_comparison(array_second, array_max):
    if array_max == 'PARKING':
        if array_second != 'PARKING':
            array_max = array_second
    return array_max


def correct_archetype_areas(prop_architecture_df, architecture_DB, list_uses):
    """
    Corrects the heated area 'Hs', occupied area 'Ns' and electrified area 'Es' for buildings with multiple uses.

    :var prop_architecture_df: DataFrame containing each building's occupancy, construction and renovation data as
         well as the architectural properties obtained from the archetypes.
    :type prop_architecture_df: DataFrame
    :var architecture_DB: architecture database for each archetype
    :type architecture_DB: DataFrame
    :var list_uses: list of all occupancy types in the project
    :type list_uses: list[str]

    :return: Hs_list, Ns_list, Es_list, occupied_bg_list: the corrected values for 'Hs', 'Ns', 'Es' and
             'occupied_bg' for each building

    :rtype Tuple[List[float], List[float], List[float], List[Boolean]]
    """

    indexed_DB = architecture_DB.set_index('Code')

    # weighted average of values
    def calc_average(last, current, share_of_use):
        return last + current * share_of_use

    Hs_list = []
    Ns_list = []
    Es_list = []
    occupied_bg_list = []
    for building in prop_architecture_df.index:
        Hs = 0.0
        Ns = 0.0
        Es = 0.0
        occupied_bg = 0.0
        for use in list_uses:
            # if the use is present in the building, find the building archetype properties for that use
            if prop_architecture_df[use][building] > 0.0:
                # get archetype code for the current occupancy type
                current_use_code = use + str(prop_architecture_df['year_start'][building]) + \
                                   str(prop_architecture_df['year_end'][building]) + \
                                   str(prop_architecture_df['standard'][building])
                # recalculate heated floor area as an average of the archetype value for each occupancy type in the
                # building
                Hs = calc_average(Hs, indexed_DB['Hs'][current_use_code], prop_architecture_df[use][building])
                Ns = calc_average(Ns, indexed_DB['Ns'][current_use_code], prop_architecture_df[use][building])
                Es = calc_average(Es, indexed_DB['Es'][current_use_code], prop_architecture_df[use][building])
                occupied_bg = calc_average(occupied_bg, indexed_DB['occupied_bg'][current_use_code],
                                                 prop_architecture_df[use][building])
        Hs_list.append(Hs)
        Ns_list.append(Ns)
        Es_list.append(Es)
        occupied_bg_list.append(occupied_bg > 0)  # if the basement is occupied for some of the uses, assume it is occupied for all

    return Hs_list, Ns_list, Es_list, occupied_bg_list


def get_prop_architecture(typology_df, architecture_DB):
    """
    This function obtains every building's architectural properties based on the construction and renovation years.

    :param typology_df: DataFrame containing each building's construction and renovation categories for each building
        component based on the construction and renovation years
    :type typology_df: DataFrame
    :param architecture_DB: DataFrame containing the archetypal architectural properties for each use type, construction
        and renovation year
    :type categories_df: DataFrame
    :return prop_architecture_df: DataFrame containing the architectural properties of each building in the area
    :rtype prop_architecture_df: DataFrame
    """
    # create prop_architecture_df based on the construction categories and archetype architecture database
    prop_architecture_df = typology_df.merge(architecture_DB, left_on='const_type', right_on='STANDARD')
    return prop_architecture_df


def _sum_over_use_slots(properties_df, list_uses, list_var_names, list_var_values, per_use_values):
    """
    For every building, sum ``share_i * per_use_values[use_i]`` over its use-type slots (use_type1/use_type1r, ...).

    Slots whose use is not in ``list_uses`` (e.g. 'NONE') contribute 0. A use missing from ``per_use_values`` or
    holding NaN propagates NaN.

    :param per_use_values: Series (or dict) mapping use type -> value
    :return: Series indexed like ``properties_df``
    """
    total = pd.Series(0.0, index=properties_df.index)
    for name_col, ratio_col in zip(list_var_names, list_var_values):
        contribution = properties_df[ratio_col] * properties_df[name_col].map(per_use_values)
        total += contribution.where(properties_df[name_col].isin(list_uses), 0.0)
    return total


def calculate_average_multiuse(fields, properties_df, occupant_densities, list_uses, properties_db, list_var_names=None,
                               list_var_values=None):
    """
    This script calculates the average internal loads and ventilation properties for multiuse buildings.

    :param properties_df: DataFrame containing the building's occupancy type and the corresponding indoor comfort
        properties or internal loads.
    :type properties_df: DataFrame
    :param occupant_densities: DataFrame containing the number of people per square meter for each occupancy type based
        on the archetypes
    :type occupant_densities: Dict
    :param list_uses: list of uses in the project
    :type list_uses: list[str]
    :param properties_db: DataFrame containing each occupancy type's indoor comfort properties or internal loads based
        on the corresponding archetypes
    :type properties_db: DataFrame
    :param list_var_names: List of column names in properties_df that contain the names of use-types being calculated
    :type: list_var_names: list[str]
    :param list_var_values: List of column names in properties_df that contain values of use-type ratio in respect to list_var_names
    :type: list_var_values: list[str]

    :return properties_df: the same DataFrame as the input parameter, but with the updated properties for multiuse
        buildings
    """

    list_var_names, list_var_values = get_lists_of_var_names_and_var_values(list_var_names, list_var_values,
                                                                            properties_df)
    if properties_db.index.name != 'use_type':
        properties_db = properties_db.set_index('use_type')

    def use_weighted_sum(per_use_values):
        return _sum_over_use_slots(properties_df, list_uses, list_var_names, list_var_values, per_use_values)

    for column in fields:
        if column in {'Ve_lsp', 'Qs_Wp', 'X_ghp', 'Vww_ldp', 'Vw_ldp'}:
            # some properties are imported from the Excel files as int instead of float
            properties_df[column] = properties_df[column].astype(float)
            # occupant-weighted average: sum(share * people/m2 * value) / sum(share * people/m2)
            people_per_m2 = pd.Series(occupant_densities, dtype=float)
            column_total = use_weighted_sum(properties_db[column] * people_per_m2)
            people_total = use_weighted_sum(people_per_m2)
            # 0 when nobody is present; a NaN database value with people present stays NaN
            properties_df[column] = (column_total / people_total).where(people_total > 0.0, 0.0)

        elif column in {'Ea_Wm2', 'El_Wm2', 'Epro_Wm2', 'Qcre_Wm2', 'Ed_Wm2', 'Qhpro_Wm2', 'Qcpro_Wm2'}:
            # floor-area-weighted average: sum(share * value)
            properties_df[column] = use_weighted_sum(properties_db[column])

        elif column == 'Occ_m2p':
            # Area-weighted harmonic mean: Occ_m2p[average] = 1 / sum_x(fraction[x] / Occ_m2p[x]).
            # Uses with Occ_m2p <= 0 (e.g. PARKING) hold no people and contribute nothing.
            m2p = properties_db[column]
            people_per_m2 = (1 / m2p.where(m2p > 0)).fillna(0.0)
            total_people_per_m2 = use_weighted_sum(people_per_m2)
            properties_df[column] = (1 / total_people_per_m2.where(total_people_per_m2 > 0)).fillna(0.0)

    return properties_df


def verify_building_standards(building_typology_df, db_standards):
    typology_standards = set(building_typology_df['const_type'].unique())
    db_standards = set(db_standards)

    if not typology_standards.issubset(db_standards):
        diff = typology_standards.difference(db_standards)
        raise ValueError(
            f'The following standards are not found in the database: {", ".join(sorted(diff))}. '
            f'Standards available in the database: {", ".join(sorted(db_standards))}. '
            "Either change the buildings' construction type (const_type) in the zone geometry to one of these, "
            'or use a database that defines the missing standards.')


def main(config: cea.config.Configuration):
    """
    Run the properties script with input from the reference case and compare the results. This ensures that changes
    made to this script (e.g. refactorings) do not stop the script from working and also that the results stay the same.
    """

    print('Running archetypes-mapper with scenario = %s' % config.scenario)

    update_architecture_dbf = 'architecture' in config.archetypes_mapper.input_databases
    update_air_conditioning_systems_dbf = 'air-conditioning' in config.archetypes_mapper.input_databases
    update_indoor_comfort_dbf = 'comfort' in config.archetypes_mapper.input_databases
    update_internal_loads_dbf = 'internal-loads' in config.archetypes_mapper.input_databases
    update_supply_systems_dbf = 'supply' in config.archetypes_mapper.input_databases
    update_schedule_operation_cea = 'schedules' in config.archetypes_mapper.input_databases

    locator = cea.inputlocator.InputLocator(config.scenario)
    list_buildings = config.archetypes_mapper.buildings

    archetypes_mapper(locator=locator,
                      update_architecture_dbf=update_architecture_dbf,
                      update_air_conditioning_systems_dbf=update_air_conditioning_systems_dbf,
                      update_indoor_comfort_dbf=update_indoor_comfort_dbf,
                      update_internal_loads_dbf=update_internal_loads_dbf,
                      update_supply_systems_dbf=update_supply_systems_dbf,
                      update_schedule_operation_cea=update_schedule_operation_cea,
                      list_buildings=list_buildings
                      )


if __name__ == '__main__':
    main(cea.config.Configuration())
