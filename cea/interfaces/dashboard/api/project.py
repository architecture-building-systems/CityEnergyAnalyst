import glob
import json
import os
import re
import shutil
import tempfile
import traceback
from contextlib import asynccontextmanager
from typing import Dict, Any, Optional, List, Union, Literal

import geopandas
import pandas as pd
import sqlalchemy.exc
from fastapi import APIRouter, UploadFile, Form, HTTPException, Query, status, Path, Depends
from fastapi.concurrency import run_in_threadpool
from geopandas import GeoDataFrame
from pydantic import BaseModel
from shapely.geometry import shape
from starlette.datastructures import UploadFile as _UploadFile
from typing_extensions import Annotated

import cea.config
import cea.inputlocator
from cea.datamanagement.building_sources import BuildingSourceUnavailableError
from cea.datamanagement.provenance import record_input_provenance
from cea.datamanagement.utils import VOID_HEIGHT_COLUMN, generate_empty_surroundings
from cea.datamanagement.databases_verification import verify_input_geometry_zone, verify_input_geometry_surroundings, \
    verify_input_typology, COLUMNS_ZONE_TYPOLOGY, COLUMNS_ZONE_GEOMETRY, \
    OPTIONAL_COLUMNS_ZONE_GEOMETRY, verify_input_terrain
from cea.interfaces.dashboard.dependencies import CEAConfig, CEAProjectRoot, CEAProjectInfo, \
    create_project, CEAUserID, \
    CEAServerLimits
from cea.interfaces.dashboard.lib.database.session import SessionDep
from cea.interfaces.dashboard.lib.logs import getCEAServerLogger
from cea.interfaces.dashboard.settings import get_settings
from cea.interfaces.dashboard.utils import secure_path, secure_join_under_root, OutsideProjectRootError
from cea.interfaces.dashboard.api.utils import CEAScenario, CEAProject, validate_scenario_name
from cea.utilities.dbf import dbf_to_dataframe
from cea.utilities.standardize_coordinates import get_geographic_coordinate_system, raster_to_WSG_and_UTM

logger = getCEAServerLogger("cea-server-project")

router = APIRouter()

# PATH_REGEX = r'(^[a-zA-Z]:\\[\\\S|*\S]?.*$)|(^(/[^/ ]*)+/?$)'

GENERATE_ZONE_CEA = 'generate-zone-cea'
GENERATE_SURROUNDINGS_CEA = 'generate-surroundings-cea'
GENERATE_TYPOLOGY_CEA = 'generate-typology-cea'
GENERATE_TERRAIN_CEA = 'generate-terrain-cea'
GENERATE_STREET_CEA = 'generate-street-cea'
EMTPY_GEOMETRY = 'none'


def _input_filename(value: Union[str, UploadFile, None]) -> Optional[str]:
    if isinstance(value, _UploadFile):
        return value.filename or None
    if isinstance(value, str) and value:
        return os.path.basename(value)
    return None

class NewProject(BaseModel):
    project_name: str
    project_root: Optional[str] = None
    example_project: bool = False


class CreateScenario(BaseModel):
    scenario_name: str
    database: Union[str, UploadFile]
    user_zone: Union[str, UploadFile]
    user_surroundings: Union[str, UploadFile]
    generate_zone: Optional[str] = None
    generate_surroundings: Optional[int] = None
    typology: Optional[Union[str, UploadFile]] = None
    weather: Union[str, UploadFile]
    terrain: Union[str, UploadFile]
    street: Union[str, UploadFile]
    building_source: Literal["overture", "osm", "auto"] = "overture"

    @staticmethod
    async def _get_file_path(file: Union[str, UploadFile], directory: str, filename: str) -> str:
        if isinstance(file, str):
            return file

        elif isinstance(file, _UploadFile):
            filepath = os.path.join(directory, filename)
            with open(filepath, "wb") as f:
                f.write(await file.read())
            return filepath

        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f'Could not retrieve {filename}',
            )

    @staticmethod
    async def _get_geometry_data(file: Union[str, UploadFile], filename: str) -> GeoDataFrame:
        if isinstance(file, str):
            data = geopandas.read_file(file).to_crs(get_geographic_coordinate_system())
            return data
        
         # Save file to temporary directory if it is a UploadFile
        if isinstance(file, _UploadFile):                 
            with tempfile.TemporaryDirectory() as tmpdir:
                try:
                    import zipfile
                    from io import BytesIO

                    with zipfile.ZipFile(BytesIO(await file.read())) as zf:
                        zf.extractall(tmpdir)

                    file_path = os.path.join(tmpdir, filename)
                    if not os.path.exists(file_path):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f'Could not find {filename} in zip file',
                        )
                    
                    data = geopandas.read_file(file_path).to_crs(get_geographic_coordinate_system())
                    return data
                finally:
                    # Explicitly close file buffer
                    await file.close()

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f'Could not process file: {filename}',
        )

    async def get_zone_file(self):
        return await self._get_geometry_data(self.user_zone, "zone.shp")

    async def get_surroundings_file(self):
        return await self._get_geometry_data(self.user_surroundings, "surroundings.shp")

    async def get_street_file(self):
        return await self._get_geometry_data(self.street, "streets.shp")

    @asynccontextmanager
    async def get_weather_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            yield await self._get_file_path(self.weather, tmpdir, "weather.epw")

    @asynccontextmanager
    async def get_terrain_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            yield await self._get_file_path(self.terrain, tmpdir, "terrain.tif")

    def should_generate_zone(self) -> bool:
        return self.user_zone == GENERATE_ZONE_CEA

    def uploaded_zone(self) -> bool:
        return isinstance(self.user_zone, _UploadFile)

    def should_generate_surroundings(self) -> bool:
        return self.user_surroundings == GENERATE_SURROUNDINGS_CEA

    def should_generate_typology(self) -> bool:
        return self.typology == GENERATE_TYPOLOGY_CEA

    def should_generate_terrain(self) -> bool:
        return self.terrain == GENERATE_TERRAIN_CEA

    def should_generate_street(self) -> bool:
        return self.street == GENERATE_STREET_CEA


class ProjectInfo(BaseModel):
    name: str
    project: str
    scenarios_list: List[str]


class ConfigProjectInfo(BaseModel):
    project: str
    scenario: str

class NewScenarioInfo(BaseModel):
    name: str

# Prefix of transient staging folders created in the project root while fetching the example project
EXAMPLE_STAGING_PREFIX = ".cea_example_"


async def get_project_choices(project_root):
    try:
        projects = []
        for _path in os.listdir(project_root):
            full_path = os.path.join(project_root, _path)
            if _path.startswith(EXAMPLE_STAGING_PREFIX):
                continue  # in-flight example project staging folder, not a project
            if os.path.isdir(full_path) and os.access(full_path, os.R_OK):
                # Optionally: Add validation that this is a valid project directory
                projects.append(_path)
        if not projects:
            logger.warning("No valid projects found in directory")
    except PermissionError:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission denied accessing project root",
        )
    except FileNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project root directory not found",
        )
    except OSError as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to read project root: {str(e)}",
        )

    return projects

@router.get('/choices')
async def get_project_choices_route(project_root: CEAProjectRoot):
    """Return project choices based on the project root"""
    if project_root is None or project_root == "":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project root not defined",
        )

    return {
        "projects": await get_project_choices(project_root),
    }

@router.get('/config')
async def config_project_info(project_info: CEAProjectInfo) -> ConfigProjectInfo:
    """Return the current project and scenario in the config"""
    return ConfigProjectInfo(
        project=project_info.project,
        scenario=project_info.scenario,
    )


@router.get('/')
async def get_project_info(project: CEAProject) -> ProjectInfo:
    return ProjectInfo(
        name=os.path.basename(project),
        project=project,
        scenarios_list=cea.config.get_scenarios_list(project),
    )


@router.post('/')
async def create_new_project(project_root: CEAProjectRoot, new_project: NewProject,
                             user_id: CEAUserID, session: SessionDep, limit_settings: CEAServerLimits):
    """
    Create new project folder
    """
    settings = get_settings()
    # FIXME: project_choices will not work if project_root is not a directory
    if not settings.local and os.path.exists(project_root):
        num_projects = len(await get_project_choices(project_root))
        if limit_settings.num_projects is not None and limit_settings.num_projects <= num_projects:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Maximum number of projects reached ({limit_settings.num_projects}). Number of projects found: {num_projects}",
            )

    if new_project.project_root is None and project_root is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project root not defined",
        )

    _root = new_project.project_root or project_root
    try:
        project = secure_path(os.path.join(_root, new_project.project_name))
    except OutsideProjectRootError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    # Check the normalised path (not the raw name, which "x/../.cea_example_y" would slip past):
    # folders with this prefix are hidden from project discovery
    if any(part.startswith(EXAMPLE_STAGING_PREFIX) for part in os.path.relpath(project, _root).split(os.sep)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Project names cannot start with '{EXAMPLE_STAGING_PREFIX}'",
        )
    try:
        if new_project.example_project:
            try:
                await run_in_threadpool(lambda: fetch_example_project(project))
            except ExampleProjectExistsError as e:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
            except ExampleProjectError as e:
                raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))
        else:
            os.makedirs(project, exist_ok=True)
        try:
            # Add project to database
            await create_project(project, user_id, session)
        except sqlalchemy.exc.IntegrityError as e:
            # Project uri already exists (e.g. concurrent request created it first) -- leave
            # the folder in place since another request may still be using it
            logger.error(e)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Project already exists",
            )
        except sqlalchemy.exc.SQLAlchemyError as e:
            # Remove folder if failed to create in database
            logger.error(e)
            os.rmdir(project)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Failed to create new project",
            )
    except OSError as e:
        logger.error(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to create new project",
        )

    return {'message': 'Project folder created', 'project': project}


class UpdateProjectScenario(BaseModel):
    scenario_name: str


@router.put('/')
async def update_project(config: CEAConfig, project: CEAProject, body: UpdateProjectScenario):
    """
    Update Project info in config.

    In local mode, persists the selection to ~/cea.config (keeps CLI parity).
    In non-local (stateless) mode, save() is a no-op so only validation occurs.
    """
    scenario_name = validate_scenario_name(body.scenario_name)

    config.project = project
    config.scenario_name = scenario_name
    config.save()

    return {'message': 'Updated project info in config', 'project': project, 'scenario_name': scenario_name}


@router.get('/state-folder')
async def get_state_folder(
    scenario: CEAScenario,
    pathway_name: str = Query(...),
    year: int = Query(...),
):
    """Return the path to a pathway state folder without mutating server state."""
    from cea.datamanagement.district_pathways.pathway_state import validate_pathway_name
    try:
        pathway_name = validate_pathway_name(pathway_name)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    locator = cea.inputlocator.InputLocator(scenario)
    state_folder = locator.get_state_in_time_scenario_folder(pathway_name, year)

    if not os.path.isdir(state_folder):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"State folder not found for pathway '{pathway_name}' year {year}.",
        )

    return {
        'scenario_path': state_folder,
        'parent_scenario': scenario,
        'pathway_name': pathway_name,
        'year': year,
    }


@router.post('/scenario')
async def create_new_scenario(cea_project: CEAProject, scenario_form: Annotated[CreateScenario, Form()],
                                 limit_settings: CEAServerLimits):
    settings = get_settings()
    if not settings.local:
        num_scenarios = len(cea.config.get_scenarios_list(cea_project))
        if limit_settings.num_scenarios is not None and limit_settings.num_scenarios <= num_scenarios:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Maximum number of scenarios reached ({limit_settings.num_scenarios}). Number of scenarios found: {num_scenarios}",
            )

    scenario_name = validate_scenario_name(scenario_form.scenario_name)

    new_scenario_path = secure_path(os.path.join(cea_project, str(scenario_name).strip()))
    if os.path.exists(new_scenario_path):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f'Scenario already exists - project: {cea_project}, scenario_name: {scenario_name}',
        )

    async def create_zone(scenario_form, locator):
        # Generate / Copy zone and surroundings
        if scenario_form.should_generate_zone():
            site_geojson = json.loads(scenario_form.generate_zone)
            site_df = geopandas.GeoDataFrame(crs=get_geographic_coordinate_system(),
                                             geometry=[shape(site_geojson['features'][0]['geometry'])])
            site_path = locator.get_site_polygon()
            locator.ensure_parent_folder_exists(site_path)
            site_df.to_file(site_path)
            # Generate using zone helper (disable host-level Overture disk cache in non-local mode)
            config.zone_helper.source = scenario_form.building_source
            from cea.datamanagement.zone_helper import zone_helper
            zone_helper(locator, config, use_cache=settings.local)

            # Ensure that zone exists
            zone_df = geopandas.read_file(locator.get_zone_geometry())

            if not settings.local:
                num_buildings = len(zone_df)
                if limit_settings.num_buildings is not None and limit_settings.num_buildings <= num_buildings:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Maximum number of buildings reached ({limit_settings.num_buildings}). Number of buildings found: {num_buildings}",
                    )

        # Copy zone from user-input
        else:
            # Copy zone using path
            zone_df = await scenario_form.get_zone_file()

            # Make sure zone column names are in correct case
            zone_df.columns = [col.lower() for col in zone_df.columns]
            rename_dict = {col.lower(): col
                           for col in COLUMNS_ZONE_GEOMETRY + OPTIONAL_COLUMNS_ZONE_GEOMETRY}
            zone_df.rename(columns=rename_dict, inplace=True)

            verify_input_geometry_zone(zone_df)

            # Replace invalid characters in building name (characters that would affect path and csv files)
            zone_df["name"] = zone_df["name"].str.replace(r'[\\\/\.,\s]', '_', regex=True)

            zone_path = locator.get_zone_geometry()
            locator.ensure_parent_folder_exists(zone_path)
            # Give every new scenario a void-deck column so it can be edited later. An upload
            # carrying `void_deck` keeps it -- converting would rewrite the user's data -- and
            # one carrying neither gets `height_vd = 0`, meaning "enclosed to the ground".
            if not any(c in zone_df.columns for c in OPTIONAL_COLUMNS_ZONE_GEOMETRY):
                zone_df[VOID_HEIGHT_COLUMN] = 0.0

            # Keep any optional columns the upload carried; selecting a fixed list would
            # silently strip them from the user's data on write.
            optional = [c for c in OPTIONAL_COLUMNS_ZONE_GEOMETRY if c in zone_df.columns]
            zone_df[COLUMNS_ZONE_GEOMETRY + optional + ['geometry']].to_file(zone_path)

        return zone_df

    async def create_surroundings(scenario_form, zone_df, locator):
        if scenario_form.should_generate_surroundings():
            # Generate using surroundings helper (disable host-level Overture disk cache in non-local mode)
            config.surroundings_helper.buffer = scenario_form.generate_surroundings
            config.surroundings_helper.source = scenario_form.building_source

            from cea.datamanagement.surroundings_helper import geometry_extractor_osm
            geometry_extractor_osm(locator, config, use_cache=settings.local)
        elif scenario_form.user_surroundings == EMTPY_GEOMETRY:
            # Generate empty surroundings
            surroundings_df = generate_empty_surroundings(zone_df.crs)

            surroundings_path = locator.get_surroundings_geometry()
            locator.ensure_parent_folder_exists(surroundings_path)
            surroundings_df.to_file(surroundings_path)
        else:
            # Copy surroundings using path
            surroundings_df = await scenario_form.get_surroundings_file()
            verify_input_geometry_surroundings(surroundings_df)

            surroundings_path = locator.get_surroundings_geometry()
            locator.ensure_parent_folder_exists(surroundings_path)
            surroundings_df.to_file(surroundings_path)
            filename = _input_filename(scenario_form.user_surroundings)
            record_input_provenance(
                locator,
                "surroundings",
                surroundings_path,
                source="user",
                attribution="",
                details={"filename": filename} if filename else {},
            )

    def add_typology(scenario_form, zone_df, locator):
        # Only process typology if zone is not generated from OSM
        if scenario_form.should_generate_zone():
            return

        # Add typology to zone if provided
        if scenario_form.typology is not None:
            # Copy typology using path
            _, extension = os.path.splitext(scenario_form.typology)
            if extension == ".dbf":
                typology_df = dbf_to_dataframe(scenario_form.typology)
            elif extension == ".xlsx":
                # Explicitly handle Excel file resources
                try:
                    typology_df = pd.read_excel(scenario_form.typology)
                except Exception as e:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Failed to read Excel file: {str(e)}"
                    )
            else:
                raise Exception("Typology file must be a .dbf or .xlsx file")

            # Make sure typology column names are in correct case
            typology_df.columns = [col.lower() for col in typology_df.columns]
            rename_dict = {col.lower(): col for col in COLUMNS_ZONE_TYPOLOGY}
            typology_df.rename(columns=rename_dict, inplace=True)

            verify_input_typology(typology_df)

            # Check if typology index matches zone
            zone_names = set(zone_df["name"])
            typology_names = set(typology_df["name"])
            if not zone_names == typology_names:
                only_in_zone = zone_names.difference(typology_names)
                only_in_typology = typology_names.difference(zone_names)

                zone_message = f'zone has additional names: {", ".join(only_in_zone)} ' if only_in_zone else ''
                typology_message = f'typology has additional names: {", ".join(only_in_typology)}' if only_in_typology else ''

                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail='Building names found in Building geometries (zone) and Building information (typology) do not match. '
                           'Ensure the `name` columns of the two files are identical. '
                           f'{zone_message}{"," if zone_message and typology_message else ""}{typology_message}',
                )

            # merge the typology with the zone
            merged_gdf = zone_df.merge(typology_df, on='name', how='left')

            # create new file
            merged_gdf.to_file(locator.get_zone_geometry(), driver='ESRI Shapefile')

        # Ensure that typology columns exists in written files
        # At this point there should be a file with zone and typology information
        if not os.path.exists(locator.get_zone_geometry()):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail= "No building information (typology) found. It was neither generated nor provided.")

        zone_typology_df = geopandas.read_file(locator.get_zone_geometry())
        # If typology columns are missing but found in the original zone dataframe, we add it back in to written file
        if set(COLUMNS_ZONE_TYPOLOGY).difference(zone_typology_df.columns) and not set(COLUMNS_ZONE_TYPOLOGY).difference(zone_df.columns):
            for col in COLUMNS_ZONE_TYPOLOGY:
                if col in zone_df.columns and col not in zone_typology_df.columns:
                    zone_typology_df[col] = zone_df[col]
            zone_typology_df.to_file(locator.get_zone_geometry())
            return

        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail='Unable to determine building information (typology). '
                                   'User to provide Building information: construction year, '
                                   'construction type, use types and their ratios.',
                            )

    async def create_terrain(scenario_form, zone_df, locator):
        if scenario_form.should_generate_terrain():
            # Run terrain helper
            from cea.datamanagement.terrain_helper import main as terrain_helper
            terrain_helper(config)
        else:
            # Copy terrain using path
            centroid = zone_df.dissolve().centroid.values[0]
            lat, lon = centroid.y, centroid.x
            locator.ensure_parent_folder_exists(locator.get_terrain())

            async with scenario_form.get_terrain_file() as terrain_path:
                # Ensure terrain is the same projection system
                from osgeo import gdal

                terrain = raster_to_WSG_and_UTM(terrain_path, lat, lon)
                try:
                    driver = gdal.GetDriverByName('GTiff')
                    verify_input_terrain(terrain)
                    driver.CreateCopy(locator.get_terrain(), terrain)
                finally:
                    # Properly close GDAL objects to prevent resource warnings
                    if terrain is not None:
                        terrain = None
                    driver = None

                filename = _input_filename(scenario_form.terrain)
                record_input_provenance(
                    locator,
                    "terrain",
                    locator.get_terrain(),
                    source="user",
                    attribution="",
                    details={"filename": filename} if filename else {},
                )

    async def create_street(scenario_form, locator):
        if scenario_form.should_generate_street():
            # Run street helper
            from cea.datamanagement.streets_helper import main as streets_helper
            streets_helper(config)
        elif scenario_form.street != EMTPY_GEOMETRY:
            # Copy street using path
            street_df = await scenario_form.get_street_file()
            locator.ensure_parent_folder_exists(locator.get_street_network())
            street_df.to_file(locator.get_street_network())
            filename = _input_filename(scenario_form.street)
            record_input_provenance(
                locator,
                "streets",
                locator.get_street_network(),
                source="user",
                attribution="",
                details={"filename": filename} if filename else {},
            )

    with tempfile.TemporaryDirectory() as tmp:
        # Create temporary project before copying to actual scenario path
        config = cea.config.Configuration(cea.config.DEFAULT_CONFIG)
        config.project = tmp
        config.scenario_name = "temp_scenario"
        locator = cea.inputlocator.InputLocator(config.scenario)

        from cea.datamanagement.database_helper import main as database_helper

        try:
            # Run database-helper to copy databases to input
            config.database_helper.databases_path = scenario_form.database
            database_helper(config)

            # Generate / Copy zone
            zone_df = await create_zone(scenario_form, locator)

            # Add typology to zone
            add_typology(scenario_form, zone_df, locator)

            if not scenario_form.should_generate_zone():
                zone_details: Dict[str, Any] = {}
                zone_filename = _input_filename(scenario_form.user_zone)
                if zone_filename:
                    zone_details["filename"] = zone_filename
                typology_filename = _input_filename(scenario_form.typology)
                if typology_filename:
                    zone_details["typology_filename"] = typology_filename
                record_input_provenance(
                    locator,
                    "zone",
                    locator.get_zone_geometry(),
                    source="user",
                    attribution="",
                    details=zone_details,
                )

            # Generate / Copy surroundings
            await create_surroundings(scenario_form, zone_df, locator)

            # Run weather helper
            async with scenario_form.get_weather_file() as weather_path:
                if isinstance(scenario_form.weather, _UploadFile) and scenario_form.weather.filename:
                    from cea.datamanagement.weather_helper.weather_helper import copy_weather_file
                    copy_weather_file(weather_path, locator, source_filename=scenario_form.weather.filename)
                else:
                    config.weather_helper.weather = weather_path
                    from cea.datamanagement.weather_helper import main as weather_helper
                    weather_helper(config)

            # Generate / Copy terrain
            await create_terrain(scenario_form, zone_df, locator)

            # Generate / Copy street
            await create_street(scenario_form, locator)

            # Run archetypes mapper
            from cea.datamanagement.archetypes_mapper import main as archetypes_mapper
            archetypes_mapper(config)

            # The scenario has just been mapped, so it starts locked: CEA owns the
            # archetype-derived tables until the user chooses to take them over.
            from cea.datamanagement import archetype_lock
            archetype_lock.write_lock(locator, locked=True)

            # Move temp scenario to correct path
            print(f"Moving from {config.scenario} to {new_scenario_path}")
            shutil.move(config.scenario, new_scenario_path)
        except HTTPException as e:
            raise e from e
        except BuildingSourceUnavailableError as e:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f'Building source unavailable: {e}',
            ) from e
        except Exception as e:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f'Uncaught exception: [{e.__class__.__name__}] {e}',
            ) from e

    return {
        'message': 'Scenario created successfully',
        'project': cea_project,
        'scenario_name': scenario_name
    }


def glob_shapefile_auxilaries(shapefile_path):
    """Returns a list of files in the same folder as ``shapefile_path``, but allows for varying extensions.
    This gets the .dbf, .shx, .prj, .shp and .cpg files"""
    return glob.glob('{basepath}.*'.format(basepath=os.path.splitext(shapefile_path)[0]))


async def check_scenario_exists(project: CEAProject, scenario: str = Path()):
    choices = cea.config.get_scenarios_list(project)
    if scenario not in choices:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Scenario does not exist.',
        )


# FIXME: Potential Issue. Need to check if the scenario being deleted/renamed is running in scripts.
@router.get('/scenario/{scenario}', dependencies=[Depends(check_scenario_exists)])
async def get(scenario: str):
    """Scenario details"""
    return {'name': scenario}


@router.put('/scenario/{scenario}', dependencies=[Depends(check_scenario_exists)])
async def put(config: CEAConfig, project: CEAProject, scenario: str, payload: Dict[str, Any]):
    """Update scenario"""
    scenario_path = secure_path(os.path.join(project, scenario))
    new_scenario_name = payload.get('name')

    # Assume no operations done, return None
    if new_scenario_name is None:
        return None
    else:
        new_scenario_name = validate_scenario_name(new_scenario_name)

    try:
        new_path = secure_path(os.path.join(project, new_scenario_name))
        os.rename(scenario_path, new_path)
        if config.scenario_name == scenario:
            config.scenario_name = new_scenario_name
            config.save()
        return {'name': new_scenario_name}
    except OSError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Make sure that the scenario you are trying to rename is not open in any application. '
                   'Try and refresh the page again.',
        )


@router.delete('/')
async def delete_project(project: CEAProject, project_root: CEAProjectRoot):
    """Delete project"""
    if project_root is not None and os.path.realpath(project) == os.path.realpath(project_root):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete the project root directory.",
        )
    try:
        # TODO: Check for any current open scenarios or jobs
        shutil.rmtree(project)
        return {'message': 'Project deleted', 'project': project}
    except OSError as e:
        traceback.print_exc()
        logger.error(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Make sure that the project you are trying to delete is not open in any application. '
                   'Try and refresh the page again.',
        )


class DeleteScenarioBody(BaseModel):
    scenario_name: str


@router.delete('/scenario')
async def delete_scenario(project: CEAProject, body: DeleteScenarioBody):
    """Delete scenario from project"""
    scenario = validate_scenario_name(body.scenario_name)

    scenario_path = secure_path(os.path.join(project, scenario))
    if not os.path.exists(scenario_path):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Scenario does not exist.',
        )

    try:
        # TODO: Check for any current open scenarios or jobs
        shutil.rmtree(scenario_path)
        return {'scenarios': cea.config.get_scenarios_list(project)}
    except OSError as e:
        traceback.print_exc()
        logger.error(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Make sure that the scenario you are trying to delete is not open in any application. '
                   'Try and refresh the page again.',
        )



@router.post('/scenario/{scenario}/duplicate')
async def duplicate_scenario(project: CEAProject, scenario: str, new_scenario_info: NewScenarioInfo):
    """Duplicate Scenario"""
    scenario = validate_scenario_name(scenario)
    scenario_path = secure_join_under_root(project, scenario)

    if not os.path.exists(scenario_path):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Scenario does not exist.',
        )

    new_scenario_name = validate_scenario_name(new_scenario_info.name)

    new_path = secure_join_under_root(project, new_scenario_name)
    try:
        # TODO: Check for any current open scenarios or jobs
        # TODO: Copy only necessary files
        shutil.copytree(scenario_path, new_path)
        return {'scenarios': cea.config.get_scenarios_list(project)}
    except OSError as e:
        logger.error(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Unable to duplicate scenario.',
        )

EXAMPLE_PROJECT_NAME = "reference-case-open"
EXAMPLE_PROJECT_FALLBACK_REF = "main"
# Refs that are immutable and safe to cache: commit SHAs and version tags (e.g. v4.0.0-beta.3).
# Anything else is treated as a branch (e.g. main), which moves, so it is never cached.
_IMMUTABLE_REF = re.compile(r"^([0-9a-f]{7,40}|v?\d+(\.\d+)*([-.+\w]*))$")


class ExampleProjectError(Exception):
    """Raised when the example project cannot be fetched from cea-examples."""


class ExampleProjectExistsError(ExampleProjectError):
    """Raised when the destination project folder already exists."""


def _download_example_project(project_path, ref, example_project_name):
    """Copy ``example_project_name`` from cea-examples at ``ref`` into ``project_path``.

    Tags and SHAs are cached in the temp dir; branches are downloaded fresh every time.
    Raises ``requests.HTTPError`` (404 if the ref does not exist) or ``zipfile.BadZipFile``.
    """
    import zipfile
    import requests
    from io import BytesIO

    cacheable = bool(_IMMUTABLE_REF.match(ref))
    project_repo = "cea-examples"
    # generic archive URL resolves tags, branches and SHAs
    url = f"https://github.com/architecture-building-systems/{project_repo}/archive/{ref}.zip"

    cache_dir = os.path.join(tempfile.gettempdir(), f"cea_example_project_{ref.replace('/', '_')}")
    if cacheable and os.path.exists(cache_dir):
        logger.info(f"Using cached example project from {cache_dir} to {project_path}")
        shutil.copytree(cache_dir, project_path)
        return

    extract_path = tempfile.mkdtemp(prefix="cea_example_project_")
    try:
        response = requests.get(url, timeout=60)
        response.raise_for_status()  # Raise an error for bad status codes

        with zipfile.ZipFile(BytesIO(response.content)) as zf:
            # GitHub names the top-level folder after the ref (tag "v" prefix stripped, "/" -> "-"),
            # so read it from the archive instead of guessing
            root = zf.namelist()[0].split('/')[0]
            example_path = f"{root}/{example_project_name}"
            members = [m for m in zf.namelist() if m.startswith(example_path + '/') and not m.endswith('/')]
            if not members:
                raise FileNotFoundError(f"'{example_project_name}' not found in {project_repo}@{ref}")
            zf.extractall(path=extract_path, members=members)

        extracted = os.path.join(extract_path, example_path)
        if cacheable:
            logger.info(f"Moving example project from {extracted} to {cache_dir}")
            try:
                # rename is atomic and fails if cache_dir already exists (unlike shutil.move, which
                # would nest the folder inside it), so concurrent downloads cannot corrupt the cache
                os.rename(extracted, cache_dir)
            except OSError:
                if not os.path.exists(cache_dir):
                    raise
                logger.info(f"Example project cache {cache_dir} was published by another request")
            shutil.copytree(cache_dir, project_path)
        else:
            shutil.copytree(extracted, project_path)
    finally:
        shutil.rmtree(extract_path, ignore_errors=True)


def fetch_example_project(project_path, ref=None, example_project_name=EXAMPLE_PROJECT_NAME):
    """Fetch example project into the given project folder.

    ``ref`` is a cea-examples tag, branch or commit SHA. If not given, ``Settings.example_project_ref``
    (env ``CEA_EXAMPLE_PROJECT_REF``) is used. If that is unset too, the tag for the running CEA version
    (``v{cea.__version__}``) is tried first, falling back to ``main`` when that tag does not exist.
    An explicitly configured ref never falls back.

    :raises ExampleProjectExistsError: if ``project_path`` already exists (it is never overwritten)
    :raises ExampleProjectError: if the example project could not be downloaded or extracted
    """
    # TODO: Replace this with a more robust method of fetching example projects
    import zipfile
    import requests

    if os.path.exists(project_path):
        raise ExampleProjectExistsError(f"Project folder already exists: {os.path.basename(project_path)}")

    explicit = ref or get_settings().example_project_ref
    refs = [explicit] if explicit else [f"v{cea.__version__}", EXAMPLE_PROJECT_FALLBACK_REF]

    # Stage in a request-owned folder next to the destination (same filesystem), then publish with a
    # non-overwriting rename. Cleanup only ever touches the staging folder, never project_path, so a
    # concurrent request that created project_path first is left intact.
    parent = os.path.dirname(os.path.abspath(project_path))
    os.makedirs(parent, exist_ok=True)
    staging = tempfile.mkdtemp(prefix=EXAMPLE_STAGING_PREFIX, dir=parent)
    try:
        staged_project = os.path.join(staging, "project")
        for i, candidate in enumerate(refs):
            try:
                _download_example_project(staged_project, candidate, example_project_name)
                break
            except requests.HTTPError as e:
                is_last = i == len(refs) - 1
                if is_last or e.response is None or e.response.status_code != 404:
                    raise
                logger.info(f"cea-examples ref '{candidate}' not found, falling back to '{refs[i + 1]}'")
        try:
            os.rename(staged_project, project_path)
        except OSError as e:
            if os.path.exists(project_path):
                raise ExampleProjectExistsError(
                    f"Project folder already exists: {os.path.basename(project_path)}") from e
            raise
    except ExampleProjectError:
        raise
    except requests.RequestException as e:
        logger.error(f"Failed to download example project: {e}")
        raise ExampleProjectError(f"Failed to download example project (ref: {', '.join(refs)}): {e}") from e
    except zipfile.BadZipFile as e:
        logger.error(f"Downloaded file is not a valid zip file: {e}")
        raise ExampleProjectError("Downloaded example project is not a valid zip file") from e
    except (OSError, ValueError) as e:
        logger.error(f"An error occurred while fetching the example project: {e}")
        raise ExampleProjectError(f"Unable to fetch example project: {e}") from e
    finally:
        shutil.rmtree(staging, ignore_errors=True)


class ZoneFileNotFound(ValueError):
    """Raised when a zone file is not found."""
