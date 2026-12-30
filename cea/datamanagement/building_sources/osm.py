"""OpenStreetMap building footprint adapter backed by osmnx / Overpass API."""

from contextlib import contextmanager

import geopandas as gpd
import osmnx
import requests
from osmnx._errors import InsufficientResponseError, ResponseStatusCodeError
from shapely.geometry.base import BaseGeometry

from cea.datamanagement._osmnx import configure_osmnx
from cea.datamanagement.building_sources.base import (
    BuildingSourceAdapter,
    BuildingSourceUnavailableError,
    NoBuildingsFoundError,
)
from cea.datamanagement.provenance import OSM_ATTRIBUTION, OSM_LICENSE, OSM_URL


@contextmanager
def _overpass_timeout(timeout_s: int | None):
    """Temporarily override ``osmnx.settings.requests_timeout``."""
    if timeout_s is None:
        yield
        return

    previous = getattr(osmnx.settings, "requests_timeout", None)
    osmnx.settings.requests_timeout = timeout_s
    try:
        yield
    finally:
        if previous is not None:
            osmnx.settings.requests_timeout = previous


class OsmBuildingSource(BuildingSourceAdapter):
    """Adapter for OpenStreetMap building footprints via ``osmnx.features_from_polygon``.

    Calls ``osmnx.features_from_polygon`` on the module directly so tests patching
    ``osmnx.features_from_polygon`` continue to intercept requests.
    """

    name = "osm"
    label = "OSM"

    def __init__(self, *, timeout_s: int | None = None):
        self.timeout_s = timeout_s

    def _fetch_raw_buildings(self, polygon: BaseGeometry) -> gpd.GeoDataFrame:
        configure_osmnx()
        with _overpass_timeout(self.timeout_s):
            try:
                return osmnx.features_from_polygon(polygon=polygon, tags={"building": True})
            except InsufficientResponseError as exc:
                raise NoBuildingsFoundError(
                    "No OpenStreetMap buildings found within the given polygon."
                ) from exc
            except (ResponseStatusCodeError, requests.RequestException, TimeoutError, ConnectionError) as exc:
                raise BuildingSourceUnavailableError(
                    f"OpenStreetMap (Overpass) request failed: {exc}"
                ) from exc

    def _fetch_raw_parts(
        self,
        polygon: BaseGeometry,
        buildings: gpd.GeoDataFrame,
    ) -> gpd.GeoDataFrame | None:
        configure_osmnx()
        with _overpass_timeout(self.timeout_s):
            try:
                return osmnx.features_from_polygon(polygon=polygon, tags={"building": ["part"]})
            except InsufficientResponseError:
                return None  # no building parts in the area
            except (ResponseStatusCodeError, requests.RequestException, TimeoutError, ConnectionError) as exc:
                raise BuildingSourceUnavailableError(
                    f"OpenStreetMap (Overpass) building parts request failed: {exc}"
                ) from exc

    def _build_provenance(
        self,
        raw_buildings: gpd.GeoDataFrame,
        *,
        has_parts: bool,
    ) -> dict:
        return {
            "source": self.name,
            "license": OSM_LICENSE,
            "attribution": OSM_ATTRIBUTION,
            "url": OSM_URL,
            "details": {
                "overpass_url": getattr(osmnx.settings, "overpass_url", None),
                "include_building_parts": has_parts,
            },
        }
