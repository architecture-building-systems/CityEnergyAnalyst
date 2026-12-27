import json
import math
import os
from typing import Literal, Optional

import pandas as pd
from fastapi import APIRouter, HTTPException, status
from fastapi.concurrency import run_in_threadpool

import geopandas as gpd
from pydantic import BaseModel

from cea.datamanagement.building_sources import (
    BuildingSourceUnavailableError,
    NoBuildingsFoundError,
    get_building_source,
)
from cea.datamanagement.databases_verification import verify_input_geometry_zone, verify_input_geometry_surroundings, \
    verify_input_typology, COLUMNS_ZONE_TYPOLOGY, COLUMNS_ZONE_GEOMETRY, \
    OPTIONAL_COLUMNS_ZONE_GEOMETRY
from cea.interfaces.dashboard.settings import get_settings
from cea.interfaces.dashboard.utils import secure_path, OutsideProjectRootError

router = APIRouter()

MAX_PREVIEW_BBOX_AREA_KM2 = 25.0


def _validate_wgs84_bounds(bounds: tuple[float, float, float, float]) -> None:
    minx, miny, maxx, maxy = bounds
    if not all(math.isfinite(v) for v in bounds):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Polygon coordinates must be finite WGS84 longitude/latitude values.",
        )
    if not (-180.0 <= minx <= maxx <= 180.0 and -90.0 <= miny <= maxy <= 90.0):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Polygon coordinates are outside valid WGS84 bounds "
                "(longitude -180..180, latitude -90..90)."
            ),
        )


def _approx_bbox_area_km2(bounds: tuple[float, float, float, float]) -> float:
    minx, miny, maxx, maxy = bounds
    mean_lat_rad = math.radians((miny + maxy) / 2.0)
    width_km = abs(maxx - minx) * 111.32 * abs(math.cos(mean_lat_rad))
    height_km = abs(maxy - miny) * 110.57
    return width_km * height_km


@router.get("/buildings")
async def fetch_buildings(
    generate: bool = False,
    polygon: str = None,
    path: str = None,
    source: Literal["overture", "osm"] = "overture",
):
    if generate:
        if polygon is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing polygon")
        try:
            site_polygon = gpd.read_file(polygon, crs="epsg:4326")

            if site_polygon.empty:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Empty polygon")

            geom = site_polygon['geometry'].values[0]
            _validate_wgs84_bounds(geom.bounds)
            settings = get_settings()
            if not settings.local:
                area_km2 = _approx_bbox_area_km2(geom.bounds)
                if area_km2 > MAX_PREVIEW_BBOX_AREA_KM2:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"Selected area is too large for preview ({area_km2:.1f} km²). "
                            f"Please draw a smaller polygon (max {MAX_PREVIEW_BBOX_AREA_KM2:.0f} km²)."
                        ),
                    )

            provider = get_building_source(source, use_cache=settings.local)
            try:
                # Blocking network I/O: keep it off the event loop
                fetched = await run_in_threadpool(provider.fetch, geom, geometry_only=True)
            except NoBuildingsFoundError:
                return {"type": "FeatureCollection", "features": []}

            # Drop all columns except geometry to reduce file size
            buildings = gpd.GeoDataFrame(geometry=fetched.gdf['geometry'], crs="epsg:4326")

            return json.loads(buildings.to_json())

        except HTTPException:
            raise
        except BuildingSourceUnavailableError as e:
            print(e)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"The {provider.label} service is currently unavailable or overloaded. "
                       "Please try again in a few minutes.",
            )
        except Exception as e:
            print(e)
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

    elif path is not None:
        try:
            _path = secure_path(path)
            buildings = gpd.read_file(_path).to_crs("epsg:4326")

            return json.loads(buildings.to_json())
        except OutsideProjectRootError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        except Exception as e:
            print(e)
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


class ValidateGeometry(BaseModel):
    type: Literal['path', 'file']
    building: Literal['zone', 'surroundings']
    path: Optional[str] = None
    file: Optional[str] = None

@router.post("/buildings/validate")
async def validate_building_geometry(data: ValidateGeometry):
    """Validate the given building geometry"""
    if data.type == 'path':
        if data.path is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing path")

        try:
            building_df = gpd.read_file(data.path)
            if data.building == 'zone':

                # Make sure zone column names are in correct case
                building_df.columns = [col.lower() for col in building_df.columns]
                rename_dict = {col.lower(): col
                               for col in COLUMNS_ZONE_GEOMETRY + OPTIONAL_COLUMNS_ZONE_GEOMETRY}
                building_df.rename(columns=rename_dict, inplace=True)

                verify_input_geometry_zone(building_df)
            elif data.building == 'surroundings':
                verify_input_geometry_surroundings(building_df)
        except Exception as e:
            print(e)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=str(e),
            )

        return {}


class ValidateTypology(BaseModel):
    type: Literal['path', 'file']
    path: Optional[str] = None
    file: Optional[str] = None


# TODO: Find a more suitable route
@router.post("/typology/validate")
async def validate_typology(data: ValidateTypology):
    """Validate the given typology"""
    if data.type == 'path':
        if data.path is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing path")

        _, extension = os.path.splitext(data.path)
        try:
            if extension == ".xlsx":
                typology_df = pd.read_excel(data.path)
            else:
                typology_df = gpd.read_file(data.path)


            # Make sure typology column names are in correct case
            typology_df.columns = [col.lower() for col in typology_df.columns]
            rename_dict = {col.lower(): col for col in COLUMNS_ZONE_TYPOLOGY}
            typology_df.rename(columns=rename_dict, inplace=True)

            verify_input_typology(typology_df)
        except Exception as e:
            print(e)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=str(e),
            )

        return {}
