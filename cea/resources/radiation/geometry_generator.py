"""
Geometry generator from
Shapefiles (building footprint)
and .tiff (terrain)

into 3D geometry with windows and roof equivalent to LOD3

"""
from __future__ import annotations
import math
import os
import shutil
import time
from itertools import repeat

import numpy as np
import pandas as pd
import py4design.py3dmodel.calculate as calculate
import py4design.py3dmodel.construct as construct
import py4design.py3dmodel.fetch as fetch
import py4design.py3dmodel.modify as modify
import py4design.py3dmodel.utility as utility
from OCC.Core.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCC.Core.gp import gp_Pnt, gp_Lin, gp_Ax1, gp_Dir
from osgeo import osr, gdal
from py4design import urbangeom
from scipy.spatial import Delaunay
from shapely import STRtree, box as shapely_box
from typing import TYPE_CHECKING, List, Tuple, Literal

import cea
import cea.config
import cea.inputlocator
import cea.utilities.parallel
from cea.datamanagement.utils import resolve_enclosed_floors_ag, resolve_void_height

if TYPE_CHECKING:
    import geopandas as gpd
    from OCC.Core.TopoDS import TopoDS_Face, TopoDS_Solid
    import shapely

__author__ = "Jimeno A. Fonseca"
__copyright__ = "Copyright 2017, Architecture and Building Systems - ETH Zurich"
__credits__ = ["Jimeno A. Fonseca", "Kian Wee Chen"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Daren Thomas"
__email__ = "cea@arch.ethz.ch"
__status__ = "Production"

from cea.utilities.standardize_coordinates import (get_lat_lon_projected_shapefile, get_projected_coordinate_system,
                                                   crs_to_epsg)

osr.UseExceptions()

SURFACE_TYPES = ['walls', 'windows', 'roofs', 'undersides']
SURFACE_DIRECTION_LABELS = {'windows_east',
                            'windows_west',
                            'windows_south',
                            'windows_north',
                            'walls_east',
                            'walls_west',
                            'walls_south',
                            'walls_north',
                            'roofs_top',
                            'undersides_bottom',
                            }


def identify_surfaces_type(occface_list: List[TopoDS_Face]) -> Tuple[List[TopoDS_Face], 
                                                                     List[TopoDS_Face], 
                                                                     List[TopoDS_Face], 
                                                                     List[TopoDS_Face], 
                                                                     List[TopoDS_Face], 
                                                                     List[TopoDS_Face]]:
    roof_list = []
    footprint_list = []
    facade_list_north = []
    facade_list_west = []
    facade_list_east = []
    facade_list_south = []
    vec_vertical = (0, 0, 1)
    vec_horizontal = (0, 1, 0)

    # distinguishing between facade, roof and footprint.
    for f in occface_list:
        # get the normal of each face
        n = calculate.face_normal(f)
        flatten_n = [n[0], n[1], 0]  # need to flatten to erase Z just to consider vertical surfaces.
        angle_to_vertical = calculate.angle_bw_2_vecs(vec_vertical, n)
        # means its a facade
        if angle_to_vertical > 45 and angle_to_vertical < 135:
            angle_to_horizontal = calculate.angle_bw_2_vecs_w_ref(vec_horizontal, flatten_n, vec_vertical)
            if (0 <= angle_to_horizontal <= 45) or (315 <= angle_to_horizontal <= 360):
                facade_list_north.append(f)
            elif (45 < angle_to_horizontal < 135):
                facade_list_west.append(f)
            elif (135 <= angle_to_horizontal <= 225):
                facade_list_south.append(f)
            elif 225 < angle_to_horizontal < 315:
                facade_list_east.append(f)
        elif angle_to_vertical <= 45:
            roof_list.append(f)
        elif angle_to_vertical >= 135:
            footprint_list.append(f)

    return facade_list_north, facade_list_west, facade_list_east, facade_list_south, roof_list, footprint_list


def calc_intersection(surface, edges_coords, edges_dir, tolerance):
    """
    This script calculates the intersection of the building edges to the terrain,
    """
    point = gp_Pnt(edges_coords[0], edges_coords[1], edges_coords[2])
    direction = gp_Dir(edges_dir[0], edges_dir[1], edges_dir[2])
    line = gp_Lin(gp_Ax1(point, direction))

    terrain_intersection_curves = IntCurvesFace_ShapeIntersector()
    terrain_intersection_curves.Load(surface, tolerance)
    terrain_intersection_curves.PerformNearest(line, float("-inf"), float("+inf"))

    if terrain_intersection_curves.IsDone():
        npts = terrain_intersection_curves.NbPnt()
        if npts != 0:
            return terrain_intersection_curves.Pnt(1), terrain_intersection_curves.Face(1)
        else:
            return None, None
    else:
        return None, None


def create_windows(surface: TopoDS_Face, 
                   wwr: float, 
                   ref_pypt: Tuple[float, float, float],
                   ) -> TopoDS_Face:
    """
    This function creates a window by schrinking the surface according to the wwr around the reference point.
    The generated window has the same shape as the original surface.
    Each side of the surface is shrunk by `sqrt(wwr)`, so that the area is scaled down to `wwr * A_surface`.

    :param surface: the surface to be shrunk.
    :type surface: OCCface
    :param wwr: Window-to-Wall Ratio: the ratio of the surface that will be a window, ranges from 0 to 1.
    :type wwr: float
    :param ref_pypt: the reference point for the scaling operation. Usually the center point of the surface.
    :type ref_pypt: tuple
    :return: the scaled surface which represents the window.
    :rtype: OCCface
    """
    scaler = math.sqrt(wwr)
    return fetch.topo2topotype(modify.uniform_scale(surface, scaler, scaler, scaler, ref_pypt))


def _planar_quad_points(occface: TopoDS_Face) -> list[tuple[float, float, float]] | None:
    """The face's 4 corners, in order, if it is a simple planar quadrilateral -- ``None`` otherwise.

    A wall face from `calc_solid`'s loft is always such a quad (two footprint points x two z-levels), which is
    what `create_hollowed_facade` below relies on to avoid an OCC boolean cut. Any other shape falls back to it.
    """
    points = fetch.points_frm_occface(occface)
    if len(points) != 4:
        return None
    if abs(calculate.face_area(occface) - calculate.face_area(construct.make_polygon(points))) > 1E-6:
        return None  # non-planar or self-intersecting: the flat polygon through these points has a different area
    return points


def create_hollowed_facade(surface_facade: TopoDS_Face,
                           window: TopoDS_Face,
                           ) -> Tuple[List[TopoDS_Face], TopoDS_Face | None]:
    """
    Removes the window from the facade to create a hollowed facade, as a list of faces covering the remaining area.

    For the common case -- a planar quadrilateral facade with a window that is a uniformly scaled copy of it (as
    `create_windows` produces) -- the hollowed facade is exactly 4 trapezoids, one per edge, running from each
    outer corner to the corresponding (nearest) inner corner. This is exact (no tolerance, no discarded slivers)
    and, unlike an OCC boolean difference followed by `BRepMesh_IncrementalMesh` triangulation, does not depend on
    the OCCT build: a symmetric hole in a rectangle is exactly the kind of shape where a triangulator's
    floating-point tie-breaking differs between platforms, which is what made wall sensor grids differ across
    OSes (see #4080). Other shapes (non-planar or non-quad facades) fall back to the OCC-based approach.

    :param surface_facade: the facade surface to be hollowed.
    :type surface_facade: OCCface
    :param window: the window surface to be subtracted from the facade, generated by `create_windows`.
    :type window: OCCface
    :return: the hollowed facade as a mesh (list of `OCCface` triangles or trapezoids).
    :rtype: list[OCCface]
    :return: the hollowed facade created by the window subtraction on the OCC fallback path,
        or ``None`` on the analytic quad fast path.
    :rtype: OCCface | None
    """
    outer_pts = _planar_quad_points(surface_facade)
    window_pts = _planar_quad_points(window) if outer_pts is not None else None
    if outer_pts is not None and window_pts is not None:
        frame = [construct.make_polygon([outer_pts[i], outer_pts[(i + 1) % 4],
                                        min(window_pts, key=lambda p: calculate.distance_between_2_pts(p, outer_pts[(i + 1) % 4])),
                                        min(window_pts, key=lambda p: calculate.distance_between_2_pts(p, outer_pts[i]))])
                for i in range(4)]
        # Verify against the OCC-computed areas rather than trust the corner-matching blindly: falls back safely
        # if a real facade ever breaks an assumption above (e.g. a non-convex quad) instead of silently mis-areaing it.
        expected_area = calculate.face_area(surface_facade) - calculate.face_area(window)
        if abs(sum(calculate.face_area(f) for f in frame) - expected_area) < 1E-6 * max(expected_area, 1.0):
            return frame, None

    b_facade_cmpd = fetch.topo2topotype(construct.boolean_difference(surface_facade, window))
    hole_facade = fetch.topo_explorer(b_facade_cmpd, "face")[0]
    hollowed_facade = construct.simple_mesh(hole_facade)
    # Clean small triangles: this is a despicable source of error
    hollowed_facade_clean = [x for x in hollowed_facade if calculate.face_area(x) > 1E-3]

    return hollowed_facade_clean, hole_facade


def calc_building_solids(buildings_df: gpd.GeoDataFrame, 
                         geometry_simplification: float, 
                         elevation_map: ElevationMap, 
                         num_processes: int,
                         subdivide_floors: bool = True,
                         ) -> Tuple[List[TopoDS_Solid], List[float]]:
    """create building solids respecting their elevation, from building GeoDataFrame and elevation map.

    :param buildings_df: either the zone or surroundings buildings dataframe. 
        It should be read from either `"\\scenario\\inputs\\building-geometry\\zone.shp"` 
        or `"\\scenario\\inputs\\building-geometry\\surroundings.shp"`, 
        and the index of this GeoDataFrame should be the building names.
    :type buildings_df: GeoDataFrame
    :param geometry_simplification: the tolerance of simplification. 
        "All parts of a simplified geometry will be no more than tolerance distance from the original." 
        (from `geopandas.GeoSeries.simplify`)
    :type geometry_simplification: float
    :param elevation_map: an instance of `ElevationMap` that contains the terrain elevation data, read from a raster file 
    `"\\scenario\\inputs\\topography\\terrain.tif"`.
    :type elevation_map: ElevationMap
    :param num_processes: number of processes to use for parallel computation.
    :type num_processes: int
    :param subdivide_floors: if ``True`` (default), subdivide vertical facades along enclosed storey
        lines for the radiation sensor mesh. Set ``False`` for shading-only context geometry
        (surroundings) to extrude a single vertical face per footprint edge.
    :type subdivide_floors: bool
    :return: a list of solids representing the building external shells, each made from footprint + vertical external walls + roof.
    :rtype: list[OCCsolid]
    :return: a list of elevations corresponding to each building solid, where each elevation is a float value.
    :rtype: list[float]
    """

    # simplify geometry for buildings of interest
    geometries = buildings_df.geometry.simplify(geometry_simplification, preserve_topology=True)

    height = buildings_df['height_ag'].astype(float)
    void_heights = resolve_void_height(buildings_df)
    if subdivide_floors:
        enclosed_floors = resolve_enclosed_floors_ag(buildings_df)
    else:
        enclosed_floors = np.ones(len(buildings_df), dtype=float)

    too_tall = void_heights >= height
    if too_tall.any():
        names = buildings_df.index[too_tall].tolist()
        raise ValueError(
            f"The void deck must be lower than the building. These buildings have a void deck "
            f"at or above their full height: {names}."
        )

    z_levels = [calc_z_levels(v, h, n) for v, h, n in zip(void_heights, height, enclosed_floors)]

    elevation_maps = [elevation_map.get_elevation_map_from_geometry(geom) for geom in geometries]
    out = cea.utilities.parallel.vectorize(process_geometries, num_processes,
                                           on_complete=print_terrain_intersection_progress)(
        geometries, elevation_maps, z_levels)

    solids, elevations = zip(*out)
    return list(solids), list(elevations)

# Two lofted faces closer than this are treated as the same level. `make_loft` builds the
# vertical shell between consecutive faces, and a near-zero-height segment produces a
# degenerate face that can stop the solid from closing. A void deck sitting exactly on a
# storey line is the ordinary way to hit this, so it must be handled, not guarded against.
Z_LEVEL_TOLERANCE_M = 1e-6

# Offset outward from each surface centroid before testing whether it lies inside another solid.
ADJACENCY_OFFSET_M = 0.1
# Padding around each building's 3D AABB when querying nearby solids so offset test points
# near adjacent walls are guaranteed to be included.
ADJACENCY_QUERY_PADDING_M = 0.2


def calc_z_levels(void_height: float, height_ag: float, enclosed_floors: float) -> list:
    """Ascending heights of the faces that make up one building solid.

    The first is the underside -- the top of the void deck, or the ground where there is none
    -- and the last is the roof. The storey lines in between are kept because they subdivide
    the facade, which is what gives the radiation model its wall mesh.

    The enclosed height is divided evenly among the enclosed storeys, so the void deck is
    independent of the storey grid and may be taller or shorter than a normal storey.

    A void deck is always at the *bottom* of the building; CEA does not model an open storey
    part-way up.

    :param void_height: height of the open void deck in metres, 0 for none.
    :param height_ag: total height above ground in metres, void deck included.
    :param enclosed_floors: number of enclosed storeys sitting above the void deck.
    :return: ascending list of z offsets in metres, first = underside, last = roof.
    """
    void_height = float(void_height)
    height_ag = float(height_ag)
    storeys = max(int(round(enclosed_floors)), 1)
    storey_height = (height_ag - void_height) / storeys

    levels = [void_height]
    for floor in range(1, storeys + 1):
        level = void_height + floor * storey_height
        # Strictly above the running last level, so a degenerate storey cannot produce a
        # zero-height loft segment and stop the solid closing.
        if level > levels[-1] + Z_LEVEL_TOLERANCE_M:
            levels.append(level)

    # Accumulated storey heights reach `height_ag` only up to floating-point error; pin the
    # roof to the reported height so the solid is exactly as tall as the building.
    levels[-1] = height_ag
    return levels


def process_geometries(geometry: shapely.Polygon,
                       elevation_map: ElevationMap,
                       z_levels: list,
                       ) -> Tuple[TopoDS_Solid, float]:
    """
    gets the 2D geometry as well as the vertical levels, and returns a solid representing the building.
    Also returns the elevation of the building footprint using elevation_map.

    :param geometry: one building geometry from the buildings GeoDataFrame.
    :type geometry: shapely.Polygon
    :param elevation_map: cropped elevation map covering ``geometry``.
    :type elevation_map: ElevationMap
    :param z_levels: ascending heights in metres of the faces making up the solid, from
        `calc_z_levels`. The first is the underside, the last is the roof.
    :type z_levels: list[float]
    :return: a solid representing the building, made from footprint + vertical external walls + roof.
    :rtype: OCCsolid
    :return: the elevation of the terrain at the footprint of the building.
    :rtype: float
    """
    # burn buildings footprint into the terrain and return the location of the new face
    face_footprint, elevation = burn_buildings(geometry, elevation_map, 1e-12)
    # create floors and form a solid
    building_solid = calc_solid(face_footprint, z_levels)

    return building_solid, elevation


def building_2d_to_3d(zone_df: gpd.GeoDataFrame, 
                      surroundings_df: gpd.GeoDataFrame, 
                      architecture_wwr_df: pd.DataFrame, 
                      elevation_map: ElevationMap, 
                      config: cea.config.Configuration, 
                      rad_fragments_dir: str | None = None,
                      building_surface_properties: pd.DataFrame | None = None,
                      locator: cea.inputlocator.InputLocator | None = None,
                      grid_size=None,
                      selected_buildings: set[str] | None = None,
                      sensor_staging_dir: str | None = None,
                      ) -> Tuple[List[str], List[str]]:
    """Reconstruct 3D building geometries with windows, streaming Radiance fragments and
    sensor CSVs directly per building and discarding OCC objects immediately.

    :param zone_df: data and 2D geometry of all analyzed building in the site, typically read from `zone.shp`.
    :type zone_df: GeoDataFrame
    :param surroundings_df: data and 2D geometry of surrounding buildings.
    :type surroundings_df: GeoDataFrame
    :param architecture_wwr_df: building envelope data.
    :type architecture_wwr_df: DataFrame
    :param elevation_map: 3D elevation map of the site.
    :type elevation_map: ElevationMap
    :param config: Configuration object with the settings (general and radiation)
    :type config: cea.config.Configuration
    :param rad_fragments_dir: optional directory where per-building ``.rad`` fragments are streamed.
    :type rad_fragments_dir: str | None
    :param building_surface_properties: material lookup table indexed by building name (required
        when ``rad_fragments_dir`` is set).
    :type building_surface_properties: pd.DataFrame | None
    :param locator: CEA InputLocator used when generating sensor CSVs inside geometry workers.
    :type locator: cea.inputlocator.InputLocator | None
    :param grid_size: sensor ``GridSize`` used when generating sensor CSVs inside geometry workers.
    :param selected_buildings: set of zone building names that need sensor CSVs written.
    :type selected_buildings: set[str] | None
    :return: names of analyzed buildings.
    :rtype: list[str]
    :return: names of surrounding buildings.
    :rtype: list[str]
    """
    # Config variables
    num_processes = config.get_number_of_processes()
    zone_simplification = config.radiation.zone_geometry
    surroundings_simplification = config.radiation.surrounding_geometry
    neglect_adjacent_buildings = config.radiation.neglect_adjacent_buildings

    print('Calculating terrain intersection of building geometries')
    zone_buildings_df: pd.DataFrame = zone_df.set_index('name')
    # merge architecture wwr data into zone buildings dataframe with "name" column,
    # because we want to use the void deck when creating the building solid.
    zone_building_names = zone_buildings_df.index.values
    missing_envelope = sorted(set(zone_building_names) - set(architecture_wwr_df.index))
    if missing_envelope:
        raise ValueError(
            f"The following buildings are in the zone geometry but have no envelope properties: "
            f"{', '.join(map(str, missing_envelope))}. Run Archetypes Mapper to assign building properties "
            "to all buildings before running this script.")
    zone_building_solid_list, zone_elevations = calc_building_solids(zone_buildings_df, zone_simplification,
                                                                     elevation_map, num_processes)

    # Check if there are any buildings in surroundings_df before processing
    if not surroundings_df.empty:
        surroundings_buildings_df = surroundings_df.set_index('name')
        # Surroundings carry neither void-deck column; `resolve_void_height` returns 0 for
        # them, which is the right assumption for context geometry.
        surroundings_building_names = surroundings_buildings_df.index.values
        surroundings_building_solid_list, _ = calc_building_solids(
            surroundings_buildings_df, surroundings_simplification, elevation_map, num_processes,
            subdivide_floors=False)
        # calculate geometry for the surroundings
        print('Generating geometry for surrounding buildings')
        if rad_fragments_dir is not None:
            from cea.resources.radiation.radiance import write_surrounding_building_rad

            os.makedirs(rad_fragments_dir, exist_ok=True)
            surroundings_rad_path = os.path.join(rad_fragments_dir, 'surroundings.rad')
            with open(surroundings_rad_path, 'w', newline='\n') as frag_file:
                for name, solid in zip(surroundings_building_names, surroundings_building_solid_list):
                    walls, roofs, _ = urbangeom.identify_building_surfaces(solid)
                    write_surrounding_building_rad(frag_file, name, walls, roofs)
        geometry_3D_surroundings = [str(name) for name in surroundings_building_names]
    else:
        surroundings_building_solid_list = []
        geometry_3D_surroundings = []

    # calculate geometry for the zone of analysis
    print('Generating geometry for buildings in the zone of analysis')
    n = len(zone_building_names)
    calc_zone_geometry_multiprocessing = cea.utilities.parallel.vectorize(calc_building_geometry_zone,
                                                                          num_processes,
                                                                          on_complete=print_progress)

    if not neglect_adjacent_buildings:
        nearby_solids_per_zone = _find_nearby_solids_per_zone(
            zone_building_solid_list, surroundings_building_solid_list
        )
    else:
        nearby_solids_per_zone = [[] for _ in range(n)]
        surroundings_building_solid_list = []

    if architecture_wwr_df.index.has_duplicates:
        duplicates = architecture_wwr_df.index[architecture_wwr_df.index.duplicated()].unique().tolist()
        raise ValueError(f"Duplicate building names found in architecture lookup: {duplicates}")

    wwr_tuples = [
        (float(row.wwr_west), float(row.wwr_east), float(row.wwr_north), float(row.wwr_south))
        for row in architecture_wwr_df.loc[
            zone_building_names, ['wwr_west', 'wwr_east', 'wwr_north', 'wwr_south']
        ].itertuples(index=False)
    ]

    if rad_fragments_dir is not None:
        if building_surface_properties is None:
            raise ValueError("building_surface_properties is required when rad_fragments_dir is provided.")
        if building_surface_properties.index.has_duplicates:
            duplicates = building_surface_properties.index[
                building_surface_properties.index.duplicated()
            ].unique().tolist()
            raise ValueError(f"Duplicate building names found in material properties lookup: {duplicates}")
        os.makedirs(rad_fragments_dir, exist_ok=True)
        rad_fragment_paths = [os.path.join(rad_fragments_dir, f'zone_{i}.rad') for i in range(n)]
        material_dicts = building_surface_properties.loc[
            zone_building_names, ['type_win', 'type_wall', 'type_roof']
        ].to_dict('records')
    else:
        rad_fragment_paths = [None] * n
        material_dicts = [None] * n

    if selected_buildings is not None and (locator is not None or sensor_staging_dir is not None) and grid_size is not None:
        if sensor_staging_dir is not None:
            os.makedirs(sensor_staging_dir, exist_ok=True)
        generate_sensors_flags = [name in selected_buildings for name in zone_building_names]
    else:
        generate_sensors_flags = [False] * n

    geometry_3D_zone = calc_zone_geometry_multiprocessing(zone_building_names,
                                                          zone_building_solid_list,
                                                          nearby_solids_per_zone,
                                                          wwr_tuples,
                                                          zone_elevations,
                                                          rad_fragment_paths,
                                                          material_dicts,
                                                          repeat(locator, n),
                                                          repeat(grid_size, n),
                                                          generate_sensors_flags,
                                                          repeat(sensor_staging_dir, n))

    return geometry_3D_zone, geometry_3D_surroundings


def print_progress(i, n, _, __):
    print("Generating geometry for building {i} completed out of {n}".format(i=i + 1, n=n))


def print_terrain_intersection_progress(i, n, _, __):
    print("Creating geometry for building {i} completed out of {n}".format(i=i + 1, n=n))


def _find_nearby_solids_per_zone(
    zone_solids: List[TopoDS_Solid],
    surroundings_solids: List[TopoDS_Solid],
    padding: float = ADJACENCY_QUERY_PADDING_M,
) -> List[List[Tuple[TopoDS_Solid, Tuple[float, float, float, float, float, float]]]]:
    """Precompute 3D AABBs once and return only solids overlapping each zone building's padded AABB."""
    all_solids = list(zone_solids) + list(surroundings_solids)
    all_boxes = [calculate.get_bounding_box(solid) for solid in all_solids]
    tree = STRtree([shapely_box(b[0], b[1], b[3], b[4]) for b in all_boxes])

    nearby_per_zone = []
    for i in range(len(zone_solids)):
        xmin, ymin, zmin, xmax, ymax, zmax = all_boxes[i]
        candidates = tree.query(shapely_box(xmin - padding, ymin - padding, xmax + padding, ymax + padding))
        nearby = [
            (all_solids[int(j)], all_boxes[int(j)])
            for j in candidates
            if all_boxes[int(j)][2] <= zmax + padding and all_boxes[int(j)][5] >= zmin - padding
        ]
        nearby_per_zone.append(nearby)
    return nearby_per_zone


class BuildingGeometry(object):
    __slots__ = ["name", "terrain_elevation", "footprint",
                 "windows",    "orientation_windows",    "normals_windows",    "intersect_windows",
                 "walls",      "orientation_walls",      "normals_walls",      "intersect_walls",
                 "roofs",      "orientation_roofs",      "normals_roofs",      "intersect_roofs",
                 "undersides", "orientation_undersides", "normals_undersides", "intersect_undersides",
                 ]
    # footprint means the building's projection on the ground, 
    # undersides means the bottom surface of the building.

    def __init__(self, **kwargs):
        for key in self.__slots__:
            value = kwargs.get(key)
            setattr(self, key, value)


def calc_building_geometry_zone(name: str,
                                building_solid: TopoDS_Solid,
                                nearby_solids: List[Tuple[TopoDS_Solid, Tuple[float, float, float, float, float, float]]],
                                wwr_by_orientation: Tuple[float, float, float, float],
                                elevation: float,
                                rad_fragment_path: str | None = None,
                                building_materials: dict[str, str] | None = None,
                                locator: cea.inputlocator.InputLocator | None = None,
                                grid_size=None,
                                generate_sensors: bool = False,
                                sensor_staging_dir: str | None = None,
                                ) -> str:
    """Reconstruct one zone building's 3D surfaces, optionally write its sensor CSV and stream
    its Radiance polygons to ``rad_fragment_path``, and discard the OCC objects on return.

    :param name: name of building.
    :type name: str
    :param building_solid: 
        a closed geometry representing the building external shells, 
        made from footprint + vertical external walls + roof (without windows).
    :type building_solid: OCCsolid
    :param nearby_solids: ``(solid, bbox)`` pairs for solids overlapping this building's padded
        3D AABB, or an empty list if adjacent buildings are neglected.
    :type nearby_solids: list[tuple[OCCsolid, tuple[float, float, float, float, float, float]]]
    :param wwr_by_orientation: ``(wwr_west, wwr_east, wwr_north, wwr_south)`` window-to-wall ratios.
    :type wwr_by_orientation: tuple[float, float, float, float]
    :param elevation: elevation of building footprint's middle point.
    :type elevation: float
    :param rad_fragment_path: optional path to stream this building's Radiance polygons into.
    :type rad_fragment_path: str | None
    :param building_materials: material code dict (``type_win``, ``type_wall``, ``type_roof``)
        required when ``rad_fragment_path`` is provided.
    :type building_materials: dict[str, str] | None
    :param locator: CEA InputLocator required when ``generate_sensors`` is True.
    :type locator: cea.inputlocator.InputLocator | None
    :param grid_size: sensor ``GridSize`` required when ``generate_sensors`` is True.
    :param generate_sensors: if True, write ``{name}_geometry.csv`` directly before returning.
    :type generate_sensors: bool
    :return: name of building.
    :rtype: str
    """
    # now get all surfaces and create windows only if the buildings are in the area of study
    window_list = []
    wall_list = []
    orientation = []
    orientation_win = []
    normals_walls = []
    normals_win = []
    intersect_wall = []

    # identify building surfaces according to angle:
    face_list = fetch.faces_frm_solid(building_solid)
    facade_list_north, facade_list_west, \
    facade_list_east, facade_list_south, roof_list, footprint_list = identify_surfaces_type(face_list)

    # get window properties
    wwr_west, wwr_east, wwr_north, wwr_south = wwr_by_orientation

    def process_facade(facade_list, wwr, orientation_label):
        window, wall, normals_window, normals_wall, wall_intersects = calc_windows_walls(
            facade_list, wwr, nearby_solids)
        if len(window) != 0:
            window_list.extend(window)
            orientation_win.extend([orientation_label] * len(window))
            normals_win.extend(normals_window)
        wall_list.extend(wall)
        orientation.extend([orientation_label] * len(wall))
        normals_walls.extend(normals_wall)
        intersect_wall.extend(wall_intersects)

    process_facade(facade_list_west, wwr_west, 'west')
    process_facade(facade_list_east, wwr_east, 'east')
    process_facade(facade_list_north, wwr_north, 'north')
    process_facade(facade_list_south, wwr_south, 'south')

    intersect_windows = [0] * len(window_list)

    _, _, _, normals_roof, intersect_roof = calc_windows_walls(roof_list, 0.0, nearby_solids)
    orientation_roofs = ["top"] * len(roof_list)

    _, _, _, normals_footprint, intersect_footprint = calc_windows_walls(footprint_list, 0.0, nearby_solids)
    orientation_footprint = ["bottom"] * len(footprint_list)

    geometry_3D_zone = {"name": name, "footprint": footprint_list,
                        "windows": window_list,       "orientation_windows": orientation_win,          "normals_windows": normals_win,          "intersect_windows": intersect_windows,
                        "walls": wall_list,           "orientation_walls": orientation,                "normals_walls": normals_walls,          "intersect_walls": intersect_wall,
                        "roofs": roof_list,           "orientation_roofs": orientation_roofs,          "normals_roofs": normals_roof,           "intersect_roofs": intersect_roof,
                        "undersides": footprint_list, "orientation_undersides": orientation_footprint, "normals_undersides": normals_footprint, "intersect_undersides": intersect_footprint, 
                        }
    # see class BuildingGeometry for the difference between footprint and undersides.

    building_geometry = BuildingGeometry(**geometry_3D_zone, terrain_elevation=elevation)
    if generate_sensors:
        if (locator is None and sensor_staging_dir is None) or grid_size is None:
            raise ValueError("locator (or sensor_staging_dir) and grid_size are required when generate_sensors is True.")
        from cea.resources.radiation.daysim import write_building_sensors

        write_building_sensors(name, building_geometry, locator, grid_size, sensor_staging_dir=sensor_staging_dir)
    if rad_fragment_path is not None:
        if building_materials is None:
            raise ValueError("building_materials is required when rad_fragment_path is provided.")
        from cea.resources.radiation.radiance import write_zone_building_rad

        with open(rad_fragment_path, 'w', newline='\n') as frag_file:
            write_zone_building_rad(frag_file, building_geometry, building_materials)
    return name


def burn_buildings(geometry: shapely.Polygon, 
                   elevation_map: ElevationMap, 
                   tolerance: float,
                   ) -> Tuple[TopoDS_Face, float]:
    """find the elevation of building footprint polygon by intersecting the center point of the polygon 
    with the terrain elevation map, then move the polygon to that elevation.

    :param geometry: a polygon representing the building footprint.
    :type geometry: shapely.Polygon
    :param elevation_map: elevation map that contains the building footprint polygon.
    :type elevation_map: ElevationMap
    :param tolerance: The minimal surface area of each triangulated face. Any faces smaller than the tolerance will be deleted.
    :type tolerance: float
    :return: the bottom surface of the building.
    :rtype: OCCface
    :return: the elevation of the terrain at the footprint of the building.
    :rtype: float
    """
    if geometry.has_z:
        # remove elevation - we'll add it back later by intersecting with the topography
        point_list_2D = ((a, b) for (a, b, _) in geometry.exterior.coords)
    else:
        point_list_2D = geometry.exterior.coords
    point_list_3D = [(a, b, 0) for (a, b) in point_list_2D]  # add 0 elevation

    # creating floor surface in pythonocc
    face = construct.make_polygon(point_list_3D)
    # get the midpt of the face
    face_midpt = calculate.face_midpt(face)

    grid_z = elevation_map.elevation_at_point(face_midpt[0], face_midpt[1])
    if grid_z is not None:
        elevation = grid_z
    else:
        # fall back to the OCC ray-cast path: the footprint centroid falls outside the elevation map's grid,
        # or its cell touches nodata, so there is no clean regular-grid cell to interpolate within.
        inter_pt = None
        terrain_tin = elevation_map.generate_tin(tolerance)
        if len(terrain_tin) > 0:
            terrain_shell = construct.make_shell([construct.make_polygon(points) for points in terrain_tin.tolist()])
            # project the face_midpt to the terrain and get the elevation
            inter_pt, _ = calc_intersection(terrain_shell, face_midpt, (0, 0, 1), tolerance)
        if inter_pt is None:
            raise ValueError(f"Terrain has no elevation data at the building or tree footprint centred on "
                             f"({face_midpt[0]:.2f}, {face_midpt[1]:.2f}). "
                             f"Provide a terrain raster without gaps at this location.")
        elevation = inter_pt.Z()

    # reconstruct the footprint with the elevation
    loc_pt = (face_midpt[0], face_midpt[1], elevation)
    face = fetch.topo2topotype(modify.move(face_midpt, loc_pt, face))
    return face, elevation


def calc_solid(face_footprint: TopoDS_Face,
               z_levels: list,
               ) -> TopoDS_Solid:
    """
    extrudes the footprint surface into a 3D solid.

    :param face_footprint: footprint of the building.
    :type face_footprint: OCCface
    :param z_levels:
        ascending heights in metres of the faces making up the solid, from `calc_z_levels`.
        The first is the underside of the building -- the top of the void deck, or the ground
        where there is none -- and the last is the roof. Levels in between subdivide the
        facade for the radiation mesh.
    :type z_levels: list[float]
    :return: a solid representing the building, made from footprint + vertical external walls + roof.
    :rtype: OCCsolid
    """
    # create faces for every level and extrude the solid
    orig_pt = calculate.face_midpt(face_footprint)
    moved_face_list = [
        modify.move(orig_pt, modify.move_pt(orig_pt, (0, 0, 1), dist2mve), face_footprint)
        for dist2mve in z_levels
    ]
    # make checks to satisfy a closed geometry also called a shell

    vertical_shell = construct.make_loft(moved_face_list)
    vertical_face_list = fetch.topo_explorer(vertical_shell, "face")
    roof = moved_face_list[-1]
    footprint = moved_face_list[0]
    all_faces = []
    all_faces.append(footprint)
    all_faces.extend(vertical_face_list)
    all_faces.append(roof)
    building_shell_list = construct.sew_faces(all_faces)

    # make sure all the normals are correct (they are pointing out)
    bldg_solid = construct.make_solid(building_shell_list[0])
    bldg_solid = modify.fix_close_solid(bldg_solid)
    return bldg_solid


def calc_windows_walls(facade_list: List[TopoDS_Face],
                       wwr: float,
                       potentially_intersecting_solids: List[Tuple[TopoDS_Solid, Tuple[float, float, float, float, float, float]]],
                       ) -> Tuple[List[TopoDS_Face],
                                  List[TopoDS_Face],
                                  List[Tuple[float, float, float]],
                                  List[Tuple[float, float, float]],
                                  List[Literal[0, 1]]]:
    """
    Classify each façade face as window or wall, generate any required geometry
    (triangulated wall panels, punched windows), and return normals plus an intersection flag.

    :param facade_list: a list of vertical faces representing the facades of a building.
    :type facade_list: list[OCCface]
    :param wwr: window to wall ratio, ranges from 0 to 1.
    :type wwr: float
    :param potentially_intersecting_solids:
        ``(solid, bbox)`` pairs for buildings that might intersect with the currently analysed
        building facade. May be empty; when non-empty it may contain the building itself.
    :type potentially_intersecting_solids: list[tuple[OCCsolid, tuple[float, float, float, float, float, float]]]
    :raises ValueError: if wwr is not `float` or cannot be turned into `float`, raise ValueError.
    :return: windows on the facade surfaces.
    :rtype: list[OCCface]
    :return: opaque wall faces (triangulated where windows were created).
    :rtype: list[OCCface]
    :return: window surface normal vectors.
    :rtype: list[tuple[float, float, float]]
    :return: unit normals for every element in the previous *wall_list*
    (duplicates exist because walls may be triangulated).
    :rtype: list[tuple[float, float, float]]
    :return: `1` if the original surface intersects with any other solid, or `0` otherwise.
    :rtype: list[Literal[0, 1]]
    """
    window_list = []
    wall_list = []
    normals_win = []
    normals_wall = []
    wall_intersects = []
    for surface_facade in facade_list:
        # get coordinates of surface
        ref_pypt = calculate.face_midpt(surface_facade)
        standard_normal = calculate.face_normal(surface_facade)  # to avoid problems with fuzzy normals

        # evaluate if the surface intersects any other solid (important to erase non-active surfaces in the building
        # simulation model)
        pt = modify.move_pt(ref_pypt, standard_normal, ADJACENCY_OFFSET_M)
        px, py, pz = pt

        intersects = 0
        for solid, (xmin, ymin, zmin, xmax, ymax, zmax) in potentially_intersecting_solids:
            if xmin <= px <= xmax and ymin <= py <= ymax and zmin <= pz <= zmax:
                if calc_intersection_face_solid(solid, pt):
                    intersects = 1
                    break

        if intersects > 0:  # the face intersects so it is a partition wall, and no window is created
            wall_list.append(surface_facade)
            normals_wall.append(standard_normal)
            wall_intersects.append(1)
        else:
            try:    # Ensure wwr is a float
                wwr = float(wwr)
            except ValueError:
                raise ValueError(f"Invalid value for wwr: {wwr}. It must be a numeric value.")

            # offset the facade to create a window according to the wwr
            if 0.0 < wwr < 1.0:
                # for window
                window = create_windows(surface_facade, wwr, ref_pypt)
                window_list.append(window)
                normals_win.append(standard_normal)
                # for walls
                hollowed_facades, _ = create_hollowed_facade(surface_facade, window)  # accounts for hole created by window
                wall_intersects.extend([intersects] * len(hollowed_facades))
                wall_list.extend(hollowed_facades)
                normals_wall.extend([standard_normal] * len(hollowed_facades))

            elif wwr == 1.0:
                window_list.append(surface_facade)
                normals_win.append(standard_normal)
            else:
                wall_list.append(surface_facade)
                normals_wall.append(standard_normal)
                wall_intersects.append(intersects)

    return window_list, wall_list, normals_win, normals_wall, wall_intersects


def calc_intersection_face_solid(potentially_intersecting_solid: TopoDS_Solid,
                                 point: Tuple[float, float, float]) -> bool:
    with cea.utilities.devnull():
        return bool(calculate.point_in_solid(point, potentially_intersecting_solid))


class ElevationMap(object):
    __slots__ = ['elevation_map', 'x_coords', 'y_coords', 'x_size', 'y_size', 'nodata']

    def __init__(self, elevation_map, x_coords, y_coords, x_size, y_size, nodata=None):
        self.elevation_map = elevation_map
        self.x_coords = x_coords
        self.y_coords = y_coords

        self.x_size = x_size
        self.y_size = y_size

        self.nodata = nodata

    @classmethod
    def read_raster(cls, raster):
        band = raster.GetRasterBand(1)
        nodata = band.GetNoDataValue()

        a = band.ReadAsArray()

        y, x = np.shape(a)
        upper_left_x, x_size, x_rotation, upper_left_y, y_rotation, y_size = raster.GetGeoTransform()

        if x_rotation != 0 or y_rotation != 0:
            raise ValueError("Rotation in raster is not supported.")

        x_coords = np.arange(start=0, stop=x) * x_size + upper_left_x + (x_size / 2)  # add half the cell size
        y_coords = np.arange(start=0, stop=y) * y_size + upper_left_y + (y_size / 2)  # to centre the point

        return cls(a, x_coords, y_coords, x_size, y_size, nodata)

    def get_elevation_map_from_geometry(self, geometry, extra_points=3):
        minx, miny, maxx, maxy = geometry.bounds

        # Ensure geometry bounds is within elevation map
        if (minx < self.x_coords[0] - self.x_size or maxx > self.x_coords[-1] + self.x_size
                or miny < self.y_coords[-1] + self.y_size or maxy > self.y_coords[0] - self.y_size):
            raise ValueError("Geometry bounds not within the elevation map.")

        x_start = np.searchsorted(self.x_coords - self.x_size, minx, side='left') - 1
        x_end = np.searchsorted(self.x_coords + self.x_size, maxx, side='right')
        y_start = len(self.y_coords) - np.searchsorted((self.y_coords - self.y_size)[::-1], maxy, side='left') - 1
        y_end = len(self.y_coords) - np.searchsorted((self.y_coords + self.y_size)[::-1], miny, side='right')

        # Consider extra points
        x_start = max(x_start - extra_points, 0)
        x_end = min(x_end + extra_points, len(self.x_coords))
        y_start = max(y_start - extra_points, 0)
        y_end = min(y_end + extra_points, len(self.y_coords))

        new_elevation_map = self.elevation_map[y_start:y_end + 1, x_start:x_end + 1]
        new_x_coords = self.x_coords[x_start:x_end + 1]
        new_y_coords = self.y_coords[y_start:y_end + 1]

        return ElevationMap(new_elevation_map, new_x_coords, new_y_coords, self.x_size, self.y_size, self.nodata)

    def valid_samples(self) -> np.ndarray:
        """Boolean mask of the raster samples that hold an elevation, i.e. are neither nodata nor NaN."""
        valid = ~np.isnan(self.elevation_map)
        if self.nodata is not None:
            valid &= self.elevation_map != self.nodata
        return valid

    def generate_tin(self, tolerance=1e-6) -> np.ndarray:
        """generates a triangle mesh of the terrain from the elevation raster map.

        Cells with four valid corners are split along the fixed ``(1, 0)-(0, 1)`` diagonal that
        `elevation_at_point` interpolates on, in row-major order. Cells touching nodata/NaN are bridged by
        `_triangulate_gaps`, whose triangles follow those of the valid cells.

        :param tolerance: The minimal surface area of each triangulated face.
            Any faces smaller than or equal to the tolerance will be deleted. Defaults to `1e-6`.
        :type tolerance: float, optional
        :return: array of shape (number of triangles, 3 vertices, xyz) with vertices wound anticlockwise
            seen from above, i.e. with upward normals.
        :rtype: np.ndarray
        """
        ncols = self.elevation_map.shape[1]
        valid = self.valid_samples()
        full_cells = valid[:-1, :-1] & valid[:-1, 1:] & valid[1:, :-1] & valid[1:, 1:]

        # vertices are handled as flat indices into the raster: row * ncols + col
        row, col = np.nonzero(full_cells)
        c00 = row * ncols + col
        c10, c01, c11 = c00 + 1, c00 + ncols, c00 + ncols + 1
        vertices = np.stack([c00, c10, c01, c10, c11, c01], axis=1).reshape(-1, 3)
        if not valid.all():
            vertices = np.concatenate([vertices, self._triangulate_gaps(valid, full_cells)])

        x, y = np.meshgrid(self.x_coords, self.y_coords)
        points = np.stack([x, y, self.elevation_map], axis=-1).astype(float).reshape(-1, 3)
        triangles = points[vertices]

        normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
        downward = normals[:, 2] < 0
        triangles[downward] = triangles[downward][:, [0, 2, 1]]

        return triangles[0.5 * np.linalg.norm(normals, axis=1) > tolerance]

    def _triangulate_gaps(self, valid: np.ndarray, full_cells: np.ndarray) -> np.ndarray:
        """Triangles bridging the nodata gaps inside the convex hull of the valid samples.

        Every fully valid cell is a pair of triangles in any Delaunay triangulation of the samples (no other
        sample lies within its circumcircle), so dropping those pairs leaves exactly the gaps, sharing their
        edges with the cells that `generate_tin` splits itself.

        Samples around a gap are often cocircular too, which would leave the choice of triangles to
        floating-point tie-breaking that differs between platforms. A fixed, tiny shift of the samples (used to
        choose the triangles only, not in their coordinates) settles those ties the same way everywhere.

        :return: flat raster indices of the triangle vertices, shape (number of triangles, 3)
        """
        row, col = np.nonzero(valid)
        if len(row) < 3:
            return np.empty((0, 3), dtype=int)

        cell_size = np.abs([self.x_size, self.y_size])
        samples = np.stack([col, row], axis=1) * (cell_size / cell_size.max())
        samples += np.random.RandomState(0).uniform(-1e-4, 1e-4, samples.shape)
        # sorted, since the order of simplices is not guaranteed either
        simplices = np.sort(Delaunay(samples).simplices, axis=1)
        simplices = simplices[np.lexsort(simplices.T[::-1])]

        r, c = row[simplices], col[simplices]
        r_min, c_min = r.min(axis=1), c.min(axis=1)
        within_one_cell = (np.ptp(r, axis=1) == 1) & (np.ptp(c, axis=1) == 1)
        in_full_cell = within_one_cell.copy()
        in_full_cell[within_one_cell] = full_cells[r_min[within_one_cell], c_min[within_one_cell]]
        # samples in line on the hull only form a triangle because of the shift
        in_line = ((c[:, 1] - c[:, 0]) * (r[:, 2] - r[:, 0]) == (c[:, 2] - c[:, 0]) * (r[:, 1] - r[:, 0]))

        keep = ~in_full_cell & ~in_line
        return r[keep] * valid.shape[1] + c[keep]

    def elevation_at_point(self, x: float, y: float) -> float | None:
        """The terrain elevation at (x, y), found directly by indexing the regular raster grid.

        (x, y) is linearly interpolated within whichever of its cell's two triangles contains it, so the result
        lies on the surface made by `generate_tin`, which splits cells along the same *fixed* diagonal. Do not
        replace either with a Delaunay triangulation of the raster: the corners of a regular cell are cocircular,
        so both diagonals are equally valid and the choice comes down to floating-point tie-breaking that differs
        across platforms, shifting whole buildings vertically (see #4080).

        The diagonal does not follow the terrain's actual shape, so on steep terrain it is only an approximation
        of the surface within the cell: the two possible diagonals of one cell can disagree by roughly 0.1-2m at
        gentle (~2%) slopes, but by tens of metres at steep (>30%) ones. A finer terrain raster narrows that gap.

        :return: the elevation at (x, y), or ``None`` if (x, y) falls outside the grid or its cell touches
            nodata -- the caller should fall back to `generate_tin` + `calc_intersection` in that case.
        """
        fx = (x - self.x_coords[0]) / self.x_size
        fy = (y - self.y_coords[0]) / self.y_size
        col, row = math.floor(fx), math.floor(fy)
        if not (0 <= col < len(self.x_coords) - 1 and 0 <= row < len(self.y_coords) - 1):
            return None
        corners = {(0, 0): self.elevation_map[row, col], (1, 0): self.elevation_map[row, col + 1],
                  (0, 1): self.elevation_map[row + 1, col], (1, 1): self.elevation_map[row + 1, col + 1]}
        if any(np.isnan(z) or (self.nodata is not None and z == self.nodata) for z in corners.values()):
            return None
        tx, ty = fx - col, fy - row
        # the fixed diagonal runs from (1, 0) to (0, 1)
        triangle = ((0, 0), (1, 0), (0, 1)) if tx + ty <= 1 else ((1, 0), (1, 1), (0, 1))
        (u0, v0), (u1, v1), (u2, v2) = triangle
        z0, z1, z2 = (corners[p] for p in triangle)
        denom = (v1 - v2) * (u0 - u2) + (u2 - u1) * (v0 - v2)
        w0 = ((v1 - v2) * (tx - u2) + (u2 - u1) * (ty - v2)) / denom
        w1 = ((v2 - v0) * (tx - u2) + (u0 - u2) * (ty - v2)) / denom
        return float(w0 * z0 + w1 * z1 + (1 - w0 - w1) * z2)


def standardize_coordinate_systems(zone_df, surroundings_df, trees_df, terrain_raster):
    # Change all to projected cr (to meters)
    lat, lon = get_lat_lon_projected_shapefile(zone_df)
    crs = get_projected_coordinate_system(lat, lon)

    reprojected_zone_df = zone_df.to_crs(crs)
    reprojected_surroundings_df = surroundings_df.to_crs(crs)
    reprojected_trees_df = trees_df.to_crs(crs)

    reprojected_terrain = gdal.Warp(
        '',  # Empty string as the output file path means in-memory
        terrain_raster,
        format='VRT',  # Use VRT format for in-memory operation
        dstSRS=crs
    )

    print(f"Reprojected scene to `EPSG:{crs_to_epsg(crs)}`")
    return reprojected_zone_df, reprojected_surroundings_df, reprojected_trees_df, reprojected_terrain


def check_terrain_bounds(zone_df, surroundings_df, trees_df, terrain_raster):
    total_df = pd.concat([zone_df, surroundings_df, trees_df])

    # minx, miny, maxx, maxy
    geometry_bounds = total_df.total_bounds

    upper_left_x, x_size, x_rotation, upper_left_y, y_rotation, y_size = terrain_raster.GetGeoTransform()
    minx = upper_left_x
    maxy = upper_left_y
    maxx = minx + x_size * terrain_raster.RasterXSize
    miny = maxy + y_size * terrain_raster.RasterYSize

    if minx > geometry_bounds[0] or miny > geometry_bounds[1] or maxx < geometry_bounds[2] or maxy < geometry_bounds[3]:
        raise ValueError('Terrain provided does not cover all geometries. '
                         'Bounds of terrain must be larger than the total bounds of the scene.')


def tree_geometry_generator(tree_df, terrain_raster, num_processes: int = 1,
                            elevation_map: ElevationMap | None = None):
    terrian_projection = terrain_raster.GetProjection()
    proj4_str = osr.SpatialReference(wkt=terrian_projection).ExportToProj4()
    tree_df = tree_df.to_crs(proj4_str)

    if elevation_map is None:
        elevation_map = ElevationMap.read_raster(terrain_raster)

    # a tree of no height is nothing to cast a shadow, and a zero-height loft cannot close into a solid
    tree_df = tree_df[tree_df['height_tc'] > Z_LEVEL_TOLERANCE_M]

    tree_elevation_maps = [elevation_map.get_elevation_map_from_geometry(geom) for geom in tree_df['geometry']]
    out = cea.utilities.parallel.vectorize(process_geometries, num_processes)(
        tree_df['geometry'], tree_elevation_maps, [[0, z] for z in tree_df['height_tc']])
    surfaces = [fetch.faces_frm_solid(solid) for (solid, _) in out]

    return surfaces


def geometry_main(config: cea.config.Configuration,
                  zone_df: gpd.GeoDataFrame,
                  surroundings_df: gpd.GeoDataFrame,
                  trees_df: gpd.GeoDataFrame,
                  terrain_raster: gdal.Dataset,
                  architecture_wwr_df: pd.DataFrame,
                  rad_geometry_path: str | None = None,
                  rad_fragments_dir: str | None = None,
                  building_surface_properties: pd.DataFrame | None = None,
                  locator: cea.inputlocator.InputLocator | None = None,
                  grid_size=None,
                  selected_buildings: set[str] | None = None,
                  generate_terrain_tin: bool = True,
                  sensor_staging_dir: str | None = None,
                  ) -> Tuple[np.ndarray | None,
                             List[str],
                             List[str],
                             List[List[TopoDS_Face]]]:
    """Read scenario inputs, generate 3D geometry of buildings and terrain, and stream Radiance
    polygons and sensor CSVs directly per building while discarding OCC objects immediately.

    :param config: Configuration object with the settings (general and radiation)
    :type config: cea.config.Configuration
    :param zone_df: data and 2D geometry of all analyzed building in the site, typically read from `zone.shp`.
    :type zone_df: gpd.GeoDataFrame
    :param surroundings_df: data and 2D geometry of surrounding buildings.
    :type surroundings_df: gpd.GeoDataFrame
    :param trees_df: geometry and data of trees in the site (if any).
    :type trees_df: gpd.GeoDataFrame
    :param terrain_raster: the raw terrain grayscale graph containing elevation information.
    :type terrain_raster: gdal.Dataset
    :param architecture_wwr_df: detailed envelope information of each building.
    :type architecture_wwr_df: pd.DataFrame
    :param rad_geometry_path: optional destination ``.rad`` path for streaming Radiance geometry.
    :type rad_geometry_path: str | None
    :param rad_fragments_dir: optional scratch directory for per-building ``.rad`` fragments (deleted after assembly).
    :type rad_fragments_dir: str | None
    :param building_surface_properties: material lookup table indexed by building name.
    :type building_surface_properties: pd.DataFrame | None
    :param locator: CEA InputLocator used when writing sensor CSVs inside geometry workers.
    :type locator: cea.inputlocator.InputLocator | None
    :param grid_size: sensor ``GridSize`` used when writing sensor CSVs inside geometry workers.
    :param selected_buildings: set of zone building names that need sensor CSVs written.
    :type selected_buildings: set[str] | None
    :param generate_terrain_tin: if ``False``, skip generating the terrain triangle mesh.
    :type generate_terrain_tin: bool
    :return: triangles of the terrain mesh (or ``None`` if streamed or skipped), see `ElevationMap.generate_tin`.
    :rtype: np.ndarray | None
    :return: names of analyzed buildings within the scenario.
    :rtype: list[str]
    :return: names of surrounding buildings within the scenario.
    :rtype: list[str]
    :return: list of tree geometries (if any)
    :rtype: list[list[OCCface]]
    """
    print("Standardizing coordinate systems")
    zone_df, surroundings_df, trees_df, terrain_raster = standardize_coordinate_systems(
        zone_df, surroundings_df, trees_df, terrain_raster)

    # clear in case there are repeated buildings from zone in surroundings file
    filter_surrounding_buildings = ~surroundings_df["name"].isin(zone_df["name"])
    surroundings_df = surroundings_df[filter_surrounding_buildings]

    check_terrain_bounds(zone_df, surroundings_df, trees_df, terrain_raster)

    # Create a triangulated irregular network of terrain from raster
    print("Reading terrain geometry")
    elevation_map = ElevationMap.read_raster(terrain_raster)
    terrain_tin = elevation_map.generate_tin() if generate_terrain_tin else None

    if rad_geometry_path is not None:
        from cea.resources.radiation.radiance import write_terrain_rad

        if rad_fragments_dir is None:
            rad_fragments_dir = os.path.join(os.path.dirname(rad_geometry_path), "rad_fragments")
        os.makedirs(rad_fragments_dir, exist_ok=True)
        # Write terrain first and release the TIN array before constructing building solids
        with open(rad_geometry_path, "w", newline="\n") as rad_file:
            if terrain_tin is not None:
                write_terrain_rad(rad_file, terrain_tin)
        terrain_tin = None
        try:
            print("Creating 3D building surfaces")
            geometry_3D_zone, geometry_3D_surroundings = building_2d_to_3d(
                zone_df, surroundings_df, architecture_wwr_df, elevation_map, config,
                rad_fragments_dir=rad_fragments_dir,
                building_surface_properties=building_surface_properties,
                locator=locator,
                grid_size=grid_size,
                selected_buildings=selected_buildings,
                sensor_staging_dir=sensor_staging_dir,
            )
            fragment_paths = [os.path.join(rad_fragments_dir, f"zone_{i}.rad") for i in range(len(geometry_3D_zone))]
            surroundings_frag = os.path.join(rad_fragments_dir, "surroundings.rad")
            if os.path.exists(surroundings_frag):
                fragment_paths.append(surroundings_frag)
            with open(rad_geometry_path, "ab") as rad_file:
                for frag_path in fragment_paths:
                    with open(frag_path, "rb") as frag_file:
                        shutil.copyfileobj(frag_file, rad_file, length=1024 * 1024)
        finally:
            if os.path.exists(rad_fragments_dir):
                shutil.rmtree(rad_fragments_dir)
    else:
        # transform buildings 2D to 3D and add windows
        print("Creating 3D building surfaces")
        geometry_3D_zone, geometry_3D_surroundings = building_2d_to_3d(
            zone_df, surroundings_df, architecture_wwr_df, elevation_map, config,
            locator=locator,
            grid_size=grid_size,
            selected_buildings=selected_buildings,
            sensor_staging_dir=sensor_staging_dir,
        )

    tree_surfaces = []
    if len(trees_df.geometry) > 0:
        print("Creating tree surfaces")
        tree_surfaces = tree_geometry_generator(
            trees_df, terrain_raster, config.get_number_of_processes(), elevation_map=elevation_map
        )

    return terrain_tin, geometry_3D_zone, geometry_3D_surroundings, tree_surfaces


if __name__ == '__main__':
    config = cea.config.Configuration()
    locator = cea.inputlocator.InputLocator(scenario=config.scenario)
    settings = config.radiation

    # run routine City GML LOD 1
    time1 = time.time()
    geometry_terrain, geometry_3D_zone, geometry_3D_surroundings = geometry_main(locator, config)

    # to visualize the results
    geometry_buildings = []
    geometry_buildings_nonop = []
    walls_intercept = [val for sublist in geometry_3D_zone for val, inter in
                       zip(sublist['walls'], sublist['intersect_walls']) if inter > 0]
    windows = [val for sublist in geometry_3D_zone for val in sublist['windows']]
    walls = [val for sublist in geometry_3D_zone for val in sublist['walls']]
    roofs = [val for sublist in geometry_3D_zone for val in sublist['roofs']]
    footprint = [val for sublist in geometry_3D_zone for val in sublist['footprint']]
    walls_s = [val for sublist in geometry_3D_surroundings for val in sublist['walls']]
    windows_s = [val for sublist in geometry_3D_surroundings for val in sublist['windows']]
    roof_s = [val for sublist in geometry_3D_surroundings for val in sublist['roofs']]

    geometry_buildings_nonop.extend(windows)
    geometry_buildings_nonop.extend(windows_s)
    geometry_buildings.extend(walls)
    geometry_buildings.extend(roofs)
    geometry_buildings.extend(footprint)
    geometry_buildings.extend(walls_s)
    geometry_buildings.extend(roof_s)
    geometry_terrain = [construct.make_polygon(points) for points in geometry_terrain.tolist()]
    utility.visualise([geometry_terrain, geometry_buildings, geometry_buildings_nonop, walls_intercept],
                      ["GREEN", "WHITE", "BLUE", "RED"])  # install Wxpython

    utility.visualise([walls_intercept],
                      ["RED"])

    utility.visualise([walls],
                      ["RED"])

    utility.visualise([windows],
                      ["RED"])
