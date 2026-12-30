
"""
This script extracts surrounding buildings of the zone geometry from Open street maps
"""

import math
import os

import numpy as np
import osmnx  # noqa: F401 — kept for callers/tests patching surroundings_helper.osmnx.features_from_polygon
import pandas as pd
from geopandas import GeoDataFrame as gdf
from geopandas.tools import sjoin as spatial_join
from shapely import MultiPolygon

import cea.config
import cea.inputlocator
from cea.datamanagement._osmnx import configure_osmnx
from cea.datamanagement.building_sources import NoBuildingsFoundError, get_building_source
from cea.datamanagement.provenance import record_input_provenance
from cea.datamanagement.databases_verification import MINIMUM_STOREY_HEIGHT_M
from cea.datamanagement.utils import generate_empty_surroundings  # noqa: F401
from cea.datamanagement.zone_helper import parse_building_floors, clean_geometries
from cea.demand import constants
from cea.utilities.standardize_coordinates import get_projected_coordinate_system, get_geographic_coordinate_system, \
    get_lat_lon_projected_shapefile

configure_osmnx()

__author__ = "Jimeno Fonseca"
__copyright__ = "Copyright 2018, Architecture and Building Systems - ETH Zurich"
__credits__ = ["Jimeno Fonseca"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Daren Thomas"
__email__ = "cea@arch.ethz.ch"
__status__ = "Production"




def calc_surrounding_area(zone_gdf: gdf, buffer_m: float):
    """
    Adds buffer to zone to get surroundings area

    :param geopandas.GeoDataFrame zone_gdf: Zone GeoDataFrame
    :param float buffer_m: Buffer to add to zone building geometries
    :return: Surrounding area GeoDataFrame
    """
    merged_zone = zone_gdf.geometry.union_all()
    if isinstance(merged_zone, MultiPolygon):
        merged_zone = merged_zone.convex_hull

    surrounding_area = gdf(geometry=[merged_zone.buffer(buffer_m)], crs=zone_gdf.crs)
    return surrounding_area


def get_zone_and_surr_in_projected_crs(locator):
    # generate GeoDataFrames from files
    zone_gdf = gdf.from_file(locator.get_zone_geometry())
    surroundings_gdf = gdf.from_file(locator.get_surroundings_geometry())
    # get longitude and latitude of zone centroid
    lat, lon = get_lat_lon_projected_shapefile(zone_gdf)

    # check if the coordinate reference systems (crs) of the zone and its surroundings match
    if zone_gdf.crs != surroundings_gdf.crs or zone_gdf.crs != get_projected_coordinate_system(lat=lat, lon=lon):
        # if they don't match project the zone and its surroundings to the global crs...
        zone_gdf = zone_gdf.to_crs(get_projected_coordinate_system(lat=lat, lon=lon))
        surroundings_gdf = surroundings_gdf.to_crs(get_projected_coordinate_system(lat=lat, lon=lon))
        # and save the projected GDFs to their corresponding shapefiles
        zone_gdf.to_file(locator.get_zone_geometry())
        surroundings_gdf.to_file(locator.get_surroundings_geometry())
    return zone_gdf, surroundings_gdf


def clean_attributes(shapefile, key, source_label="OSM"):
    no_buildings = shapefile.shape[0]
    list_of_columns = shapefile.columns

    raw_height = (
        pd.to_numeric(shapefile['height'], errors='coerce').replace([np.inf, -np.inf], np.nan)
        if 'height' in list_of_columns
        else pd.Series(np.nan, index=shapefile.index, dtype=float)
    )
    valid_height = raw_height.notna() & (raw_height > 0)
    height_floors = (raw_height / constants.H_F).round().clip(lower=1).where(valid_height)

    if 'roof:levels' not in list_of_columns:
        shapefile['roof:levels'] = 0

    raw_levels = (
        shapefile['building:levels'].fillna(0)
        if 'building:levels' in list_of_columns
        else pd.Series(0, index=shapefile.index, dtype=float)
    )
    levels = pd.Series([parse_building_floors(x) for x in raw_levels], index=shapefile.index, dtype=float)
    roof_levels = pd.Series(
        [parse_building_floors(x) for x in shapefile['roof:levels'].fillna(0)],
        index=shapefile.index,
        dtype=float,
    )
    floors_from_levels = (levels + roof_levels).where(lambda s: s >= 1.0)

    measured_floors = floors_from_levels.where(floors_from_levels.notna(), height_floors)
    has_measured = measured_floors.notna() | valid_height

    if not has_measured.any():
        shapefile['building:levels'] = [3] * no_buildings
        shapefile['floors_ag'] = 3
        shapefile['height_ag'] = shapefile['floors_ag'] * constants.H_F
        shapefile['REFERENCE'] = "CEA - assumption"
    else:
        median_floors = int(math.ceil(np.nanmedian(measured_floors)))
        shapefile['floors_ag'] = measured_floors.fillna(median_floors).astype(int)
        default_height = (shapefile['floors_ag'] * constants.H_F).astype(float)
        # Prefer measured height when present and tall enough to fit the assigned storeys;
        # for height-only inputs, fall back to the median measured height when both are missing.
        if floors_from_levels.notna().any():
            use_measured_height = valid_height & (raw_height >= shapefile['floors_ag'] * MINIMUM_STOREY_HEIGHT_M)
            shapefile['height_ag'] = default_height.where(~use_measured_height, raw_height).astype(float)
        else:
            median_height = float(np.nanmedian(raw_height.where(valid_height)))
            shapefile['height_ag'] = raw_height.where(valid_height, median_height).astype(float)
            shapefile['floors_ag'] = (shapefile['height_ag'] / constants.H_F).round().clip(lower=1).astype(int)

        shapefile['REFERENCE'] = [
            f"{source_label} - as it is" if ok else f"{source_label} - median"
            for ok in has_measured
        ]

    # add description
    if "description" in list_of_columns:
        shapefile["description"] = shapefile['description']
    elif 'addr:housename' in list_of_columns:
        shapefile["description"] = shapefile['addr:housename']
    elif 'amenity' in list_of_columns:
        shapefile["description"] = shapefile['amenity']
    else:
        shapefile["description"] = [np.nan] * no_buildings

    shapefile["category"] = shapefile['building']
    shapefile["name"] = [key + str(x + 1000) for x in
                         range(no_buildings)]  # start in a big number to avoid potential confusion\
    result = shapefile[
        ["name", "height_ag", "floors_ag", "description", "category", "geometry", "REFERENCE"]]

    result.reset_index(inplace=True, drop=True)

    return result


def erase_no_surrounding_areas(all_surroundings, zone, area_with_buffer):
    """
    Remove buildings inside zone and outside of buffer from Surroundings GeoDataFrame

    :param geopandas.GeoDataFrame all_surroundings: Surroundings GeoDataFrame
    :param geopandas.GeoDataFrame zone: Zone GeoDataFrame
    :param geopandas.GeoDataFrame area_with_buffer: Buffer area GeoDataFrame
    :return: GeoDataFrame with surrounding buildings
    """
    buffer_polygon = area_with_buffer.to_crs(zone.crs).geometry.values[0]

    within_buffer = all_surroundings.geometry.intersects(buffer_polygon)
    surroundings = all_surroundings[within_buffer]

    footprints_without_overlaps = [s_building_footprint for s_building_footprint in surroundings.geometry
                                   if not any([s_building_footprint.intersects(z_building_footprint)
                                               for z_building_footprint in zone.geometry])]
    footprints_gdf = gdf(geometry=footprints_without_overlaps, crs=surroundings.crs)
    relevant_surroundings = spatial_join(surroundings, footprints_gdf, predicate='within')

    return relevant_surroundings.copy()


def geometry_extractor_osm(locator, config, *, use_cache: bool = True):
    """this is where the action happens if it is more than a few lines in ``main``.
    NOTE: ADD YOUR SCRIPT'S DOCUMENTATION HERE (how)
    NOTE: RENAME THIS FUNCTION (SHOULD PROBABLY BE THE SAME NAME AS THE MODULE)
    """

    # local variables:
    buffer_m = config.surroundings_helper.buffer
    source = config.surroundings_helper.source
    shapefile_out_path = locator.get_surroundings_geometry()
    zone = gdf.from_file(locator.get_zone_geometry())

    # trnasform zone file to geographic coordinates
    lat, lon = get_lat_lon_projected_shapefile(zone)
    zone = zone.to_crs(get_projected_coordinate_system(float(lat), float(lon)))

    # get a polygon of the surrounding area, and one polygon representative of the zone area
    print("Calculating surrounding area")
    area_with_buffer = calc_surrounding_area(zone, buffer_m)

    # get footprints of all the surroundings
    print("Getting building footprints")
    area_with_buffer_polygon = area_with_buffer.to_crs(get_geographic_coordinate_system()).geometry.values[0]
    try:
        fetched = get_building_source(source, use_cache=use_cache).fetch(area_with_buffer_polygon)
    except NoBuildingsFoundError:
        print('No buildings were found within range based on buffer parameter.')
        result = generate_empty_surroundings(zone.crs)
        result.to_file(shapefile_out_path)
        record_input_provenance(
            locator,
            "surroundings",
            shapefile_out_path,
            source=source,
            details={"buffer_m": buffer_m, "empty": True},
        )
        return

    all_surroundings = fetched.gdf.to_crs(get_projected_coordinate_system(float(lat), float(lon)))

    # erase overlapping area
    print("Removing unwanted buildings")
    surroundings = erase_no_surrounding_areas(all_surroundings, zone, area_with_buffer)

    is_empty = not surroundings.shape[0] > 0
    if is_empty:
        print('No buildings were found within range based on buffer parameter.')
        # Create an empty surroundings file
        result = generate_empty_surroundings(surroundings.crs)
    else:
        # clean attributes of height, name and number of floors
        result = clean_attributes(surroundings, key="CEA", source_label=fetched.source_label)
        result = result.to_crs(get_projected_coordinate_system(float(lat), float(lon)))
        result = clean_geometries(result)

    # save to shapefile
    result.to_file(shapefile_out_path)

    prov = dict(fetched.provenance)
    details = dict(prov.get("details") or {})
    details["buffer_m"] = buffer_m
    if is_empty:
        details["empty"] = True
    record_input_provenance(
        locator,
        "surroundings",
        shapefile_out_path,
        source=prov.get("source") or source,
        attribution=prov.get("attribution", ""),
        license=prov.get("license"),
        release=prov.get("release"),
        url=prov.get("url"),
        details=details,
    )


def main(config: cea.config.Configuration):
    """
    Create the surroundings.shp file

    :param config:
    :type config: cea.config.Configuration
    :return:
    """
    assert os.path.exists(config.scenario), 'Scenario not found: %s' % config.scenario
    locator = cea.inputlocator.InputLocator(config.scenario)

    geometry_extractor_osm(locator, config)


if __name__ == '__main__':
    main(cea.config.Configuration())
