"""
This script calculates the location of substations in case we do not have it.
it is estimated as the centroid of buildings.
"""

import pandas as pd
from geopandas import GeoDataFrame as gdf
from shapely import Point, STRtree
from cea.technologies.network_layout.graph_utils import normalize_coords, normalize_geometry
from cea.utilities.standardize_coordinates import get_projected_coordinate_system, get_lat_lon_projected_shapefile
from cea.constants import SHAPEFILE_TOLERANCE, SNAP_TOLERANCE
__author__ = "Jimeno A. Fonseca"
__copyright__ = "Copyright 2017, Architecture and Building Systems - ETH Zurich"
__credits__ = ["Jimeno A. Fonseca"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Daren Thomas"
__email__ = "cea@arch.ethz.ch"
__status__ = "Production"


def calc_building_centroids(zone_df: gdf,
                            list_district_scale_buildings: list[str],
                            plant_buildings: list[str],
                            consider_only_buildings_with_demand: bool,
                            type_network: str,
                            total_demand_path: str,
                            snap_tolerance: float = SNAP_TOLERANCE):
    # # get coordinate system and project to WSG 84
    zone_df = zone_df.loc[zone_df['name'].isin(list_district_scale_buildings + plant_buildings)]
    zone_df = zone_df.reset_index(drop=True)

    # get only buildings with a demand, send out a message if there are less than 2 buildings.
    if consider_only_buildings_with_demand:
        total_demand = pd.read_csv(total_demand_path)
        if type_network == "DH":
            field = "QH_sys_MWhyr"
        elif type_network == "DC":
            field = "QC_sys_MWhyr"
        buildings_with_load = total_demand[total_demand[field] > 0.0].name.tolist()
        selected_buildings = list(set(buildings_with_load).union(set(plant_buildings)))
        if len(selected_buildings) >= 2:
            zone_df = zone_df.loc[zone_df['name'].isin(selected_buildings)]
            zone_df = zone_df.reset_index(drop=True)
        else:
            raise Exception("We could not find two or more buildings with thermal energy demand the network layout "
                            "will not work unless the consider_only_buildings_with_demand parameter is set to False")

    # get coordinate system and re project to UTM
    lat, lon = get_lat_lon_projected_shapefile(zone_df)
    zone_df = zone_df.to_crs(get_projected_coordinate_system(lat, lon))

    points = distinct_building_connection_points(zone_df, snap_tolerance)

    # # decrease the number of units of the points
    building_centroids_df = simplify_points_accurracy(points, SHAPEFILE_TOLERANCE, points.crs)

    return building_centroids_df


def distinct_building_connection_points(footprints, clearance, existing_nodes=()):
    """Give coincident buildings separate XY terminals while preserving inherited nodes."""
    footprints = footprints.reset_index(drop=True)
    points = footprints.copy()
    points.geometry = footprints.geometry.centroid
    existing_nodes = list(existing_nodes)
    occupied = set(normalize_coords([point.coords[0] for point in existing_nodes]))
    reserved = None
    relocated = []
    step = max(1.0, 2 * clearance)
    directions = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1))

    for index in points['name'].sort_values(kind='stable').index:
        center = normalize_geometry(points.geometry.iloc[index], SHAPEFILE_TOLERANCE)
        if center.coords[0] in occupied:
            if reserved is None:
                reserved = STRtree(existing_nodes + list(points.geometry))
            footprint = footprints.geometry.iloc[index]
            interior = footprint.representative_point()
            anchor = center if footprint.contains(center) else interior
            candidates = [Point(anchor.x + dx * step * scale, anchor.y + dy * step * scale)
                          for scale in range(1, 5) for dx, dy in directions]
            for candidate in (*candidates, interior):
                candidate = normalize_geometry(candidate, SHAPEFILE_TOLERANCE)
                if (footprint.contains(candidate)
                        and candidate.coords[0] not in occupied
                        and not reserved.query(candidate, predicate='dwithin', distance=clearance).size
                        and all(candidate.distance(point) > clearance for point in relocated)):
                    center = candidate
                    relocated.append(center)
                    break
            else:
                raise ValueError(f"Cannot place a separate thermal network connection for {points.at[index, 'name']} "
                                 f"inside its footprint with {clearance:g} m clearance.")
        occupied.add(center.coords[0])
        points.at[index, 'geometry'] = center
    return points

def simplify_points_accurracy(buiding_centroids, decimals, crs):
    new_points = []
    names = []
    for point, name in zip(buiding_centroids.geometry, buiding_centroids.name):
        x = round(point.x, decimals)
        y = round(point.y, decimals)
        new_points.append(Point(x, y))
        names.append(name)
    df = gdf(geometry=new_points, crs=crs)
    df["name"] = names
    return df
