from __future__ import annotations

import os
import subprocess
import sys
from typing import NamedTuple, TYPE_CHECKING

import numpy as np
import pandas as pd
from py4design import py3dmodel, py2radiance

__author__ = "Jimeno A. Fonseca"
__copyright__ = "Copyright 2017, Architecture and Building Systems - ETH Zurich"
__credits__ = ["Jimeno A. Fonseca", "Kian Wee Chen"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Daren Thomas"
__email__ = "cea@arch.ethz.ch"
__status__ = "Production"

from pyarrow import feather

from cea.constants import HOURS_IN_YEAR
from cea.resources.radiation.geometry_generator import BuildingGeometry, SURFACE_TYPES, SURFACE_DIRECTION_LABELS
from cea.resources.utils import get_radiation_bin_path

if TYPE_CHECKING:
    from cea.inputlocator import InputLocator
    from cea.resources.radiation.radiance import CEADaySim

REQUIRED_BINARIES = {"ds_illum", "gen_dc", "oconv", "radfiles2daysim", "rtrace_dc"}
SENSOR_SURFACE_OFFSET_M = 0.01
GROUND_CONTACT_TOLERANCE_M = 1e-6


class GridSize(NamedTuple):
    roof: int
    walls: int


def check_daysim_bin_directory() -> str:
    """
    Check for the Daysim bin directory and return it on success.

    Checks the external tools package (cea_external_tools) for binaries.

    If the binaries can't be found, raise an exception.

    :return: bin_path containing the Daysim binaries - otherwise an exception occurs.
    """

    def contains_binaries(path):
        """True if all the required binaries are found in path - note that binaries might have an extension"""
        try:
            found_binaries = set(binary for binary, _ in map(os.path.splitext, os.listdir(path)))
        except OSError:
            # could not find the binaries, bogus path
            return False
        return all(binary in found_binaries for binary in REQUIRED_BINARIES)

    # Check external tools package location (where binaries are installed)
    external_tools_path = get_radiation_bin_path()
    if external_tools_path and contains_binaries(external_tools_path):
        bin_path = os.path.abspath(os.path.normpath(os.path.normcase(external_tools_path)))

        if sys.platform == "darwin":
            # Remove unidentified developer warning when running binaries on mac
            for binary in REQUIRED_BINARIES:
                binary_path = os.path.join(bin_path, binary)
                result = subprocess.run(["xattr", "-l", binary_path], capture_output=True)
                if "com.apple.quarantine" in result.stdout.decode('utf-8'):
                    subprocess.run(["xattr", "-d", "com.apple.quarantine", binary_path])

        return str(bin_path)

    raise ValueError("Could not find Daysim binaries. Please install cea-external-tools package.")


def create_sensor_input_file(rad, chunk_n):
    sensor_file_path = os.path.join(rad.data_folder_path, "points_" + str(chunk_n) + ".pts")
    sensor_file = open(sensor_file_path, "w")
    sensor_pts_data = py2radiance.write_rad.sensor_file(rad.sensor_positions, rad.sensor_normals)
    sensor_file.write(sensor_pts_data)
    sensor_file.close()
    rad.sensor_file_path = sensor_file_path


def generate_sensor_surfaces(occface, grid_size, srf_type, orientation, normal, intersection):
    mid_pt = py3dmodel.calculate.face_midpt(occface)
    location_pt = py3dmodel.modify.move_pt(mid_pt, normal, SENSOR_SURFACE_OFFSET_M)
    moved_oface = py3dmodel.fetch.topo2topotype(py3dmodel.modify.move(mid_pt, location_pt, occface))

    # put it into occ and subdivide surfaces
    sensor_surfaces = py3dmodel.construct.grid_face(moved_oface, grid_size, grid_size)

    # calculate list of properties per surface
    sensor_intersection = [intersection for x in sensor_surfaces]
    sensor_dir = [normal for x in sensor_surfaces]
    sensor_cord = [py3dmodel.calculate.face_midpt(x) for x in sensor_surfaces]
    sensor_type = [srf_type for x in sensor_surfaces]
    sensor_orientation = [orientation for x in sensor_surfaces]
    sensor_area = [py3dmodel.calculate.face_area(x) * (1.0 - scalar)
                   for x, scalar in zip(sensor_surfaces, sensor_intersection)]

    return sensor_dir, sensor_cord, sensor_type, sensor_area, sensor_orientation, sensor_intersection


def calc_sensors_building(building_geometry: BuildingGeometry, grid_size: GridSize):
    sensor_dir_list = []
    sensor_cord_list = []
    sensor_type_list = []
    sensor_area_list = []
    sensor_orientation_list = []
    sensor_intersection_list = []

    for srf_type in SURFACE_TYPES:
        occface_list = getattr(building_geometry, srf_type)
        orientation_list = getattr(building_geometry, "orientation_{srf_type}".format(srf_type=srf_type))
        normals_list = getattr(building_geometry, "normals_{srf_type}".format(srf_type=srf_type))
        interesection_list = getattr(building_geometry, "intersect_{srf_type}".format(srf_type=srf_type))
        for orientation, normal, face, intersection in zip(orientation_list, normals_list, occface_list,
                                                           interesection_list):
            sensor_dir, \
                sensor_cord, \
                sensor_type, \
                sensor_area, \
                sensor_orientation, \
                sensor_intersection = generate_sensor_surfaces(face,
                                                               grid_size.roof if srf_type == "roofs" else grid_size.walls,
                                                               srf_type,
                                                               orientation,
                                                               normal,
                                                               intersection)
            sensor_intersection_list.extend(sensor_intersection)
            sensor_dir_list.extend(sensor_dir)
            sensor_cord_list.extend(sensor_cord)
            sensor_type_list.extend(sensor_type)
            sensor_area_list.extend(sensor_area)
            sensor_orientation_list.extend(sensor_orientation)

    return sensor_dir_list, sensor_cord_list, sensor_type_list, sensor_area_list, sensor_orientation_list, sensor_intersection_list


def _is_active_sensor(srf_type: str,
                      coord: tuple[float, float, float],
                      intersection: int,
                      terrain_elevation: float | None) -> bool:
    """Return True if a sensor needs DAYSIM ray-tracing.

    Intersecting/partition wall sensors are unconditionally zeroed after DAYSIM, and
    ground-contact undersides (no void deck, offset below terrain elevation) are never
    consumed downstream. Elevated void-deck undersides remain active.
    """
    if intersection == 1:
        return False
    if (
        srf_type == "undersides"
        and terrain_elevation is not None
        and coord[2] + SENSOR_SURFACE_OFFSET_M <= terrain_elevation + GROUND_CONTACT_TOLERANCE_M
    ):
        return False
    return True


def write_building_sensors(building_name: str,
                           building_geometry: BuildingGeometry,
                           locator: InputLocator | None,
                           grid_size: GridSize,
                           sensor_staging_dir: str | None = None) -> pd.DataFrame:
    """Generate sensor points for one building and write its metadata.

    When ``sensor_staging_dir`` is provided, writes a zstd-compressed Feather file there so
    DAYSIM chunks read run-local inputs and publish ``_geometry.csv`` with their results.
    Otherwise writes ``_geometry.csv`` directly to ``locator.get_radiation_metadata(...)``.
    """
    (sensors_dir_building,
     sensors_coords_building,
     sensors_type_building,
     sensors_area_building,
     sensor_orientation_building,
     sensor_intersection_building) = calc_sensors_building(building_geometry, grid_size)

    sensors_code = ['srf' + str(x) for x in range(len(sensors_coords_building))]
    metadata_df = pd.DataFrame({'BUILDING': building_name,
                                'SURFACE': sensors_code,
                                'orientation': sensor_orientation_building,
                                'intersection': sensor_intersection_building,
                                'terrain_elevation': building_geometry.terrain_elevation,
                                'Xcoor': [x[0] for x in sensors_coords_building],
                                'Ycoor': [x[1] for x in sensors_coords_building],
                                'Zcoor': [x[2] for x in sensors_coords_building],
                                'Xdir': [x[0] for x in sensors_dir_building],
                                'Ydir': [x[1] for x in sensors_dir_building],
                                'Zdir': [x[2] for x in sensors_dir_building],
                                'AREA_m2': sensors_area_building,
                                'TYPE': sensors_type_building})
    if sensor_staging_dir is not None:
        os.makedirs(sensor_staging_dir, exist_ok=True)
        staged_path = os.path.join(sensor_staging_dir, f"{building_name}_geometry.feather")
        feather.write_feather(metadata_df, staged_path, compression="zstd")
    else:
        if locator is None:
            raise ValueError("locator is required when sensor_staging_dir is None.")
        metadata_path = locator.get_radiation_metadata(building_name)
        locator.ensure_parent_folder_exists(metadata_path)
        metadata_df.to_csv(metadata_path, index=False)
    return metadata_df


def read_sensors_zone(building_names, locator: InputLocator, sensor_staging_dir: str | None = None):
    """Read pre-generated sensor metadata files for a DAYSIM chunk."""
    sensors_coords_zone = []
    sensors_dir_zone = []
    sensors_total_number_list = []
    names_zone = []
    sensors_code_zone = []
    sensor_intersection_zone = []
    sensors_active_zone = []
    metadata_zone = []

    for building_name in building_names:
        if sensor_staging_dir is not None:
            staged_path = os.path.join(sensor_staging_dir, f"{building_name}_geometry.feather")
            metadata_df = feather.read_feather(staged_path)
        else:
            metadata_df = pd.read_csv(locator.get_radiation_metadata(building_name), float_precision="round_trip")
        coords = list(zip(metadata_df['Xcoor'].tolist(), metadata_df['Ycoor'].tolist(), metadata_df['Zcoor'].tolist()))
        dirs = list(zip(metadata_df['Xdir'].tolist(), metadata_df['Ydir'].tolist(), metadata_df['Zdir'].tolist()))
        sensors_code = metadata_df['SURFACE'].tolist()
        intersections = metadata_df['intersection'].astype(int).tolist()
        types = metadata_df['TYPE'].tolist()
        terrain_elevs = metadata_df['terrain_elevation'].tolist()

        sensors_total_number_list.append(len(coords))
        sensors_code_zone.append(sensors_code)
        sensors_coords_zone.extend(coords)
        sensors_dir_zone.extend(dirs)
        sensor_intersection_zone.append(intersections)
        sensors_active_zone.extend(
            _is_active_sensor(t, c, inter, None if pd.isna(elev) else float(elev))
            for t, c, inter, elev in zip(types, coords, intersections, terrain_elevs)
        )
        names_zone.append(building_name)
        metadata_zone.append(metadata_df)

    return (sensors_coords_zone, sensors_dir_zone, sensors_total_number_list, names_zone,
            sensors_code_zone, sensor_intersection_zone, sensors_active_zone, metadata_zone)


def isolation_daysim(chunk_n, cea_daysim: CEADaySim, building_names, locator, radiance_parameters, write_sensor_data,
                     max_global, weatherfile, sensor_staging_dir: str | None = None):
    # initialize daysim project
    daysim_project = cea_daysim.initialize_daysim_project('chunk_{n}'.format(n=chunk_n))
    print('Creating daysim project in: {daysim_dir}'.format(daysim_dir=daysim_project.project_path))

    print("Loading and sending sensor points")
    (sensors_coords_zone,
     sensors_dir_zone,
     sensors_number_zone,
     names_zone,
     sensors_code_zone,
     sensor_intersection_zone,
     sensors_active_zone,
     metadata_zone) = read_sensors_zone(building_names, locator, sensor_staging_dir=sensor_staging_dir)

    active_mask = np.asarray(sensors_active_zone, dtype=bool)
    active_coords = [c for c, active in zip(sensors_coords_zone, active_mask) if active]
    active_dirs = [d for d, active in zip(sensors_dir_zone, active_mask) if active]
    total_sensors = len(sensors_coords_zone)

    print(f"Starting Daysim simulation for buildings: {names_zone}")
    print(f"Total number of sensors: {total_sensors} (active: {len(active_coords)}, skipped: {total_sensors - len(active_coords)})")

    if len(active_coords) > 0:
        daysim_project.create_sensor_input_file(active_coords, active_dirs)

        print('Writing radiance parameters')
        daysim_project.write_radiance_parameters(**radiance_parameters)

        print('Executing hourly solar isolation calculation')
        import time
        start = time.time()
        daysim_project.execute_gen_dc()
        daysim_project.execute_ds_illum()
        print(f"Daysim calculation took {time.time() - start} seconds")

        print('Reading results...')
        active_res = daysim_project.eval_ill()

        # check inconsistencies and replace by max value of weather file
        print('Fixing inconsistencies, if any')
        active_res = np.clip(active_res, a_min=0.0, a_max=max_global)

        # Check if leap year and remove extra day
        if active_res.shape[1] == HOURS_IN_YEAR + 24:
            print('Removing leap day')
            leap_day_hours = range(1416, 1440)
            active_res = np.delete(active_res, leap_day_hours, axis=1)

        solar_res = np.zeros((total_sensors, active_res.shape[1]), dtype=np.float32)
        solar_res[active_mask] = active_res
    else:
        print('No active sensors to simulate; skipping Daysim execution')
        solar_res = np.zeros((total_sensors, len(weatherfile["date"])), dtype=np.float32)

    print("Writing results to disk")
    index = 0
    for building_name, sensors_number, sensor_code, sensor_intersection, metadata_df \
            in zip(names_zone, sensors_number_zone, sensors_code_zone, sensor_intersection_zone, metadata_zone):

        # select sensors data
        sensor_data = solar_res[index:index + sensors_number]
        # set sensors that intersect with buildings to 0
        sensor_data[np.array(sensor_intersection) == 1] = 0
        items_sensor_name_and_result = pd.DataFrame(sensor_data, index=sensor_code)

        # create summary and save to disk
        if sensor_staging_dir is not None:
            metadata_path = locator.get_radiation_metadata(building_name)
            locator.ensure_parent_folder_exists(metadata_path)
            metadata_df.to_csv(metadata_path, index=False)

        date = weatherfile["date"]
        write_aggregated_results(building_name, items_sensor_name_and_result, locator, date, geometry=metadata_df)

        if write_sensor_data:
            sensor_data_path = locator.get_radiation_building_sensors(building_name)
            write_sensor_results(sensor_data_path, items_sensor_name_and_result)

        if sensor_staging_dir is not None:
            staged_path = os.path.join(sensor_staging_dir, f"{building_name}_geometry.feather")
            try:
                os.remove(staged_path)
            except FileNotFoundError:
                pass

        # Increase sensor index
        index = index + sensors_number

    # erase daysim folder to avoid conflicts after every iteration
    print('Removing results folder')
    daysim_project.cleanup_project()


def write_sensor_results(sensor_data_path, sensor_values):
    feather.write_feather(sensor_values.T, sensor_data_path, compression="zstd")


def write_aggregated_results(building_name, sensor_values: pd.DataFrame, locator: InputLocator, date,
                             geometry: pd.DataFrame | None = None):
    # Get sensor properties
    if geometry is None:
        geometry = pd.read_csv(locator.get_radiation_metadata(building_name)).set_index('SURFACE')
    elif geometry.index.name != 'SURFACE':
        geometry = geometry.set_index('SURFACE')

    # Create map between sensors and building surfaces
    labels = geometry['TYPE'] + '_' + geometry['orientation']
    group_dict = labels.to_dict()

    # Ensure surface columns (sometimes windows do not exist)
    current_labels = set(labels.unique())
    missing_labels = SURFACE_DIRECTION_LABELS - current_labels

    extra_labels = current_labels - SURFACE_DIRECTION_LABELS
    if len(extra_labels) > 0:
        raise ValueError(f"Unrecognized surface names {extra_labels}")

    # Transform data
    sensor_values_kw = sensor_values.multiply(geometry['AREA_m2'], axis="index") / 1000
    data = sensor_values_kw.groupby(group_dict).sum().T.add_suffix('_kW')

    # TODO: Remove total sensor area information from output. Area information is repeated over rows.
    # Add area to data
    area = geometry['AREA_m2'].groupby(group_dict).sum().add_suffix('_m2')
    for col, val in area.items():
        data[col] = val

    # Add missing surfaces to output
    for surface in sorted(missing_labels):
        data[f"{surface}_kW"] = 0.0
        data[f"{surface}_m2"] = 0.0

    # Round values and add date index
    data = data.round(2)
    data["Date"] = date
    data.set_index("Date", inplace=True)

    locator.ensure_parent_folder_exists(locator.get_radiation_building(building_name))
    data.to_csv(locator.get_radiation_building(building_name))
