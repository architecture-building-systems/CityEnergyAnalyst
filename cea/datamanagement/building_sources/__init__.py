from cea.datamanagement.building_sources.base import (
    BUILDING_SOURCES,
    BuildingFetchResult,
    BuildingSource,
    BuildingSourceAdapter,
    BuildingSourceUnavailableError,
    FallbackBuildingSource,
    NoBuildingsFoundError,
    get_building_source,
)

__all__ = [
    "BUILDING_SOURCES",
    "BuildingFetchResult",
    "BuildingSource",
    "BuildingSourceAdapter",
    "BuildingSourceUnavailableError",
    "FallbackBuildingSource",
    "NoBuildingsFoundError",
    "OsmBuildingSource",
    "OvertureBuildingSource",
    "get_building_source",
]


def __getattr__(name: str):
    if name == "OsmBuildingSource":
        from cea.datamanagement.building_sources.osm import OsmBuildingSource

        return OsmBuildingSource
    if name == "OvertureBuildingSource":
        from cea.datamanagement.building_sources.overture import OvertureBuildingSource

        return OvertureBuildingSource
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
