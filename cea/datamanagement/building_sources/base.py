"""ABC hierarchy, adapters, fallback composite, and factory for building footprint sources."""

import logging
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import geopandas as gpd
import pandas as pd
from shapely.geometry.base import BaseGeometry

logger = logging.getLogger(__name__)

BUILDING_SOURCES = ("auto", "osm", "overture")
AUTO_OSM_TIMEOUT_S = 20


class BuildingSourceUnavailableError(RuntimeError):
    """Raised when an external building footprint source cannot be reached or fails."""


class NoBuildingsFoundError(RuntimeError):
    """Raised when a building footprint query succeeds but returns no buildings."""


@dataclass(frozen=True)
class BuildingFetchResult:
    """Normalized building footprints returned by a ``BuildingSource``."""

    gdf: gpd.GeoDataFrame
    source_label: str
    has_building_parts: bool = False
    provenance: dict[str, Any] = field(default_factory=dict)


class BuildingSource(ABC):
    """Abstract interface for fetching building footprints for a study-area polygon."""

    name: str
    label: str

    @abstractmethod
    def fetch(
        self,
        polygon: BaseGeometry,
        *,
        include_parts: bool = False,
        geometry_only: bool = False,
    ) -> BuildingFetchResult:
        """Return building footprints intersecting ``polygon`` (EPSG:4326)."""


class BuildingSourceAdapter(BuildingSource):
    """Template Method base class adapting a raw provider into CEA's normalized schema.

    Subclasses implement ``_fetch_raw_buildings`` and optionally override
    ``_fetch_raw_parts``, ``_merge_parts``, and ``_normalize``.
    """

    def fetch(
        self,
        polygon: BaseGeometry,
        *,
        include_parts: bool = False,
        geometry_only: bool = False,
    ) -> BuildingFetchResult:
        buildings = self._fetch_raw_buildings(polygon)
        if buildings is None or buildings.empty:
            raise NoBuildingsFoundError(f"No {self.label} buildings found within the given polygon.")

        if geometry_only:
            return BuildingFetchResult(
                gdf=gpd.GeoDataFrame(geometry=buildings["geometry"], crs="EPSG:4326"),
                source_label=self.label,
                has_building_parts=False,
                provenance=self._build_provenance(buildings, has_parts=False),
            )

        has_parts = False
        if include_parts:
            parts = self._fetch_raw_parts(polygon, buildings)
            if parts is not None and not parts.empty:
                buildings = self._merge_parts(buildings, parts)
                has_parts = True

        provenance = self._build_provenance(buildings, has_parts=has_parts)
        return BuildingFetchResult(
            gdf=self._normalize(buildings),
            source_label=self.label,
            has_building_parts=has_parts,
            provenance=provenance,
        )

    def _build_provenance(
        self,
        raw_buildings: gpd.GeoDataFrame,
        *,
        has_parts: bool,
    ) -> dict[str, Any]:
        """Build structured provenance metadata before ``_normalize`` drops raw columns."""
        return {"source": self.name}

    @abstractmethod
    def _fetch_raw_buildings(self, polygon: BaseGeometry) -> gpd.GeoDataFrame:
        """Fetch raw building footprints intersecting ``polygon`` (EPSG:4326)."""

    def _fetch_raw_parts(
        self,
        polygon: BaseGeometry,
        buildings: gpd.GeoDataFrame,
    ) -> gpd.GeoDataFrame | None:
        """Optionally fetch building part polygons for the area."""
        return None

    def _merge_parts(
        self,
        buildings: gpd.GeoDataFrame,
        parts: gpd.GeoDataFrame,
    ) -> gpd.GeoDataFrame:
        """Merge raw building parts into the parent buildings frame."""
        return pd.concat([buildings, parts], ignore_index=True)

    def _normalize(self, gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
        """Adapt provider-specific columns into CEA's normalized input format."""
        return gdf


class FallbackBuildingSource(BuildingSource):
    """Composite source that tries each child source in order until one succeeds."""

    name = "auto"
    label = "Auto"

    def __init__(self, sources: Sequence[BuildingSource]):
        if not sources:
            raise ValueError("FallbackBuildingSource requires at least one source.")
        self.sources = tuple(sources)

    def fetch(
        self,
        polygon: BaseGeometry,
        *,
        include_parts: bool = False,
        geometry_only: bool = False,
    ) -> BuildingFetchResult:
        last_error: Exception | None = None
        unavailable_error: BuildingSourceUnavailableError | None = None
        failed_sources: list[str] = []
        for index, source in enumerate(self.sources):
            try:
                result = source.fetch(
                    polygon,
                    include_parts=include_parts,
                    geometry_only=geometry_only,
                )
                if failed_sources:
                    provenance = dict(result.provenance)
                    details = dict(provenance.get("details") or {})
                    details["fallback_from"] = list(failed_sources)
                    provenance["details"] = details
                    return BuildingFetchResult(
                        gdf=result.gdf,
                        source_label=result.source_label,
                        has_building_parts=result.has_building_parts,
                        provenance=provenance,
                    )
                return result
            except (BuildingSourceUnavailableError, NoBuildingsFoundError) as exc:
                last_error = exc
                failed_sources.append(source.name)
                if isinstance(exc, BuildingSourceUnavailableError) and unavailable_error is None:
                    unavailable_error = exc
                if index + 1 < len(self.sources):
                    next_source = self.sources[index + 1]
                    logger.warning(
                        "%s building query failed or returned no buildings (%s). "
                        "Falling back to %s.",
                        source.label,
                        exc,
                        next_source.label,
                    )
        # Preserve an earlier availability outage rather than downgrading it to "no buildings found"
        if unavailable_error is not None:
            raise unavailable_error
        assert last_error is not None
        raise last_error


def get_building_source(source: str = "auto", *, use_cache: bool = True) -> BuildingSource:
    """Return a configured ``BuildingSource`` instance for ``source``."""
    from cea.datamanagement.building_sources.osm import OsmBuildingSource
    from cea.datamanagement.building_sources.overture import OvertureBuildingSource

    builders = {
        "osm": lambda: OsmBuildingSource(),
        "overture": lambda: OvertureBuildingSource(use_cache=use_cache),
        "auto": lambda: FallbackBuildingSource(
            [
                OsmBuildingSource(timeout_s=AUTO_OSM_TIMEOUT_S),
                OvertureBuildingSource(use_cache=use_cache),
            ]
        ),
    }

    try:
        return builders[source]()
    except KeyError as exc:
        raise ValueError(
            f"Unsupported building source {source!r}. Expected one of {BUILDING_SOURCES}."
        ) from exc
