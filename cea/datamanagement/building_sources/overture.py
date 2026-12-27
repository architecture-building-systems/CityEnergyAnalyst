"""Overture Maps building footprint adapter backed by cloud-hosted GeoParquet."""

import glob
import hashlib
import logging
import math
import os
import threading
import time

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry.base import BaseGeometry

from cea.datamanagement.building_sources.base import (
    BuildingSourceAdapter,
    BuildingSourceUnavailableError,
)
from cea.datamanagement.provenance import OVERTURE_ATTRIBUTION, OVERTURE_LICENSE, OVERTURE_URL
from cea.demand import constants

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 15
REQUEST_TIMEOUT_S = 60
RELEASE_CACHE_TTL_S = 86400  # 24 hours
OVERTURE_RELEASE_ENV = "OVERTURE_RELEASE"
DISABLE_CACHE_ENV = "CEA_DISABLE_OVERTURE_CACHE"
# Bump when cached files written by earlier code must not be reused
CACHE_VERSION = "v2"
_PARENT_INHERITED_COLUMNS = ("class", "subtype", "names")

_release_lock = threading.Lock()
_release_cache: dict[str, object] = {"value": None, "expires_at": 0.0}


def _resolve_release() -> str | None:
    """Resolve the Overture release string (env override or cached latest release)."""
    env_release = os.environ.get(OVERTURE_RELEASE_ENV, "").strip()
    if env_release:
        return env_release

    now = time.monotonic()
    with _release_lock:
        cached = _release_cache["value"]
        expires_at = float(_release_cache["expires_at"])
        if cached is not None and now < expires_at:
            return str(cached)

    try:
        import overturemaps.core as overture_core

        release = overture_core.get_latest_release()
    except Exception as exc:
        logger.warning(
            "Could not resolve latest Overture release (%s); delegating to overturemaps default.",
            exc,
        )
        return None

    with _release_lock:
        _release_cache["value"] = release
        _release_cache["expires_at"] = now + RELEASE_CACHE_TTL_S
    return release


def _outward_bbox(
    bbox: tuple[float, float, float, float],
    decimals: int = 5,
) -> tuple[float, float, float, float]:
    """Round bounds outward to ``decimals`` so the fetched envelope covers every key sharing it."""
    scale = 10**decimals
    minx, miny, maxx, maxy = bbox
    return (
        max(-180.0, math.floor(minx * scale) / scale),
        max(-90.0, math.floor(miny * scale) / scale),
        min(180.0, math.ceil(maxx * scale) / scale),
        min(90.0, math.ceil(maxy * scale) / scale),
    )


def _cache_path(
    overture_type: str,
    bbox: tuple[float, float, float, float],
    release: str | None,
) -> str:
    cache_root = os.path.join(os.path.expanduser("~"), ".cache", "cea", "overture", CACHE_VERSION)
    key = f"{release or 'latest'}|{overture_type}|{bbox}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    return os.path.join(cache_root, f"{overture_type}_{digest}.parquet")


def _read_cached_parquet(path: str) -> gpd.GeoDataFrame | None:
    try:
        if not os.path.isfile(path):
            return None
        cached = gpd.read_parquet(path)
        return cached if cached.crs is not None else cached.set_crs("EPSG:4326")
    except (OSError, Exception):
        return None


def _write_cached_parquet(path: str, gdf: gpd.GeoDataFrame) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        gdf.to_parquet(path)
    except (OSError, Exception):
        # Fail open if cache directory is read-only or complex Arrow types cannot round-trip
        pass


def _clear_unversioned_cache(path: str) -> None:
    """Delete cache files written directly in the ``overture`` folder, before it had version folders.

    Those files may miss buildings at the edges of the requested area.
    """
    overture_folder = os.path.dirname(os.path.dirname(path))
    for old_file in glob.glob(os.path.join(glob.escape(overture_folder), "building_*.parquet")):
        try:
            os.remove(old_file)
        except OSError as exc:
            # Harmless: files outside the version folder are never read
            logger.debug("Could not delete old Overture cache file %s (%s)", old_file, exc)


def _fetch_overture_layer(
    overture_type: str,
    bbox: tuple[float, float, float, float],
    *,
    release: str | None = None,
    use_cache: bool = True,
) -> gpd.GeoDataFrame:
    """Fetch a raw Overture layer for ``bbox`` (EPSG:4326), with optional local parquet cache."""
    cache_enabled = use_cache and not os.environ.get(DISABLE_CACHE_ENV)
    query_bbox = _outward_bbox(bbox) if cache_enabled else bbox
    path = _cache_path(overture_type, query_bbox, release) if cache_enabled else None
    if path is not None:
        _clear_unversioned_cache(path)
        cached = _read_cached_parquet(path)
        if cached is not None:
            return cached

    try:
        import overturemaps.core as overture_core

        gdf = overture_core.geodataframe(
            overture_type,
            bbox=query_bbox,
            release=release,
            connect_timeout=CONNECT_TIMEOUT_S,
            request_timeout=REQUEST_TIMEOUT_S,
        )
    except Exception as exc:
        raise BuildingSourceUnavailableError(
            f"Overture Maps request failed for type={overture_type!r}: {exc}"
        ) from exc

    if gdf is None:
        gdf = gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")
    elif gdf.crs is None:
        gdf = gdf.set_crs("EPSG:4326")

    if path is not None:
        _write_cached_parquet(path, gdf)

    return gdf


def _extract_primary_name(names) -> object:
    if isinstance(names, dict):
        primary = names.get("primary")
        if isinstance(primary, str) and primary.strip():
            return primary
    return np.nan


def _non_empty_series(gdf: gpd.GeoDataFrame, column: str) -> pd.Series:
    if column not in gdf.columns:
        return pd.Series(np.nan, index=gdf.index, dtype=object)
    return gdf[column].replace("", np.nan)


def _numeric_series_if_present(gdf: gpd.GeoDataFrame, column: str) -> pd.Series | None:
    if column not in gdf.columns:
        return None
    parsed = pd.to_numeric(gdf[column], errors="coerce")
    return parsed if parsed.notna().any() else None


def _extract_dataset_counts(gdf: gpd.GeoDataFrame) -> dict[str, int]:
    """Count primary upstream datasets referenced in Overture's ``sources`` column."""
    if "sources" not in gdf.columns:
        return {}
    counts: dict[str, int] = {}
    for raw_sources in gdf["sources"]:
        if not isinstance(raw_sources, (list, tuple, np.ndarray)):
            continue
        for item in raw_sources:
            if isinstance(item, dict):
                dataset = item.get("dataset")
                if isinstance(dataset, str) and dataset.strip():
                    name = dataset.strip()
                    counts[name] = counts.get(name, 0) + 1
                    break
    return dict(sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])))


class OvertureBuildingSource(BuildingSourceAdapter):
    """Adapter for Overture Maps ``building`` and ``building_part`` GeoParquet layers."""

    name = "overture"
    label = "Overture"

    def __init__(self, *, use_cache: bool = True, release: str | None = None):
        self.use_cache = use_cache
        self.release = release

    def _fetch_clipped(self, overture_type: str, polygon: BaseGeometry) -> gpd.GeoDataFrame:
        release = self.release or _resolve_release()
        bbox = tuple(float(v) for v in polygon.bounds)
        layer = _fetch_overture_layer(
            overture_type,
            bbox,
            release=release,
            use_cache=self.use_cache,
        )
        if layer is None or layer.empty:
            empty = gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")
            empty.attrs["overture_release"] = release
            return empty
        clipped = layer[layer.geometry.notna() & layer.geometry.intersects(polygon)].copy()
        clipped.attrs["overture_release"] = release
        return clipped

    def _fetch_raw_buildings(self, polygon: BaseGeometry) -> gpd.GeoDataFrame:
        return self._fetch_clipped("building", polygon)

    def _fetch_raw_parts(
        self,
        polygon: BaseGeometry,
        buildings: gpd.GeoDataFrame,
    ) -> gpd.GeoDataFrame | None:
        if "has_parts" not in buildings.columns:
            return None
        if not buildings["has_parts"].fillna(False).astype(bool).any():
            return None
        # An outage here must raise: footprints alone would silently simplify the geometry
        return self._fetch_clipped("building_part", polygon)

    def _merge_parts(
        self,
        buildings: gpd.GeoDataFrame,
        parts: gpd.GeoDataFrame,
    ) -> gpd.GeoDataFrame:
        release = buildings.attrs.get("overture_release")
        if "building_id" not in parts.columns or "id" not in buildings.columns:
            merged = pd.concat([buildings, parts], ignore_index=True)
            merged.attrs["overture_release"] = release
            return merged

        parent_cols = [col for col in _PARENT_INHERITED_COLUMNS if col in buildings.columns]
        if not parent_cols:
            merged = pd.concat([buildings, parts], ignore_index=True)
            merged.attrs["overture_release"] = release
            return merged

        parents = buildings.dropna(subset=["id"]).drop_duplicates(subset=["id"]).set_index("id")
        enriched_parts = parts.copy()
        for col in parent_cols:
            inherited = enriched_parts["building_id"].map(parents[col])
            existing = enriched_parts[col] if col in enriched_parts.columns else None
            enriched_parts[col] = existing.where(existing.notna(), inherited) if existing is not None else inherited

        merged = pd.concat([buildings, enriched_parts], ignore_index=True)
        merged.attrs["overture_release"] = release
        return merged

    def _build_provenance(
        self,
        raw_buildings: gpd.GeoDataFrame,
        *,
        has_parts: bool,
    ) -> dict:
        details: dict = {"include_building_parts": has_parts}
        datasets = _extract_dataset_counts(raw_buildings)
        if datasets:
            details["datasets"] = datasets
        return {
            "source": self.name,
            "release": raw_buildings.attrs.get("overture_release"),
            "license": OVERTURE_LICENSE,
            "attribution": OVERTURE_ATTRIBUTION,
            "url": OVERTURE_URL,
            "details": details,
        }

    def _normalize(self, gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
        out = gpd.GeoDataFrame(index=gdf.index, geometry=gdf.geometry, crs="EPSG:4326")

        building_class = _non_empty_series(gdf, "class")
        subtype = _non_empty_series(gdf, "subtype")
        out["building"] = building_class.fillna(subtype).fillna("yes")

        if "subtype" in gdf.columns:
            out["overture_subtype"] = subtype

        if "names" in gdf.columns:
            out["description"] = gdf["names"].apply(_extract_primary_name)

        height = _numeric_series_if_present(gdf, "height")
        if height is not None:
            out["height"] = height.astype(float)

        min_height = _numeric_series_if_present(gdf, "min_height")
        if min_height is not None:
            out["min_height"] = min_height.astype(float)

        floors = _numeric_series_if_present(gdf, "num_floors")
        if floors is not None:
            if height is not None:
                # `zone_helper.assign_attributes` coerces NaNs in `building:levels` to 0 when
                # the column exists; derive missing floors from height instead.
                missing = floors.isna() & height.notna() & (height > 0)
                floors = floors.where(~missing, (height / constants.H_F).round().clip(lower=1))
            out["building:levels"] = floors

        # Overture preserves OSM `building:levels` and `building:min_level` verbatim
        # (`num_floors` already includes skipped levels beneath a raised part).
        min_floor = _numeric_series_if_present(gdf, "min_floor")
        if min_floor is not None:
            out["building:min_level"] = min_floor

        return out
