"""Scenario input provenance tracking (``inputs/provenance.json``).

Records data sources, legal attributions, dataset releases, and portable
SHA256 file hashes for scenario inputs so CEA and the dashboard can
verify whether provenance still matches the files on disk.

Keep this module stdlib-only (plus ``file_lock`` and ``fingerprint``)
so dashboard startup never pulls in heavy geospatial dependencies.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import tempfile
import threading
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from cea.utilities.file_lock import FileLock, provenance_lock_path
from cea.utilities.fingerprint import hash_files

logger = logging.getLogger(__name__)

PROVENANCE_SCHEMA_VERSION = 1

_SHAPEFILE_SIDECARS = (".shp", ".shx", ".dbf", ".prj", ".cpg")
_MAX_VERIFY_CACHE_ENTRIES = 2048

OSM_LICENSE = "ODbL-1.0"
OSM_ATTRIBUTION = "© OpenStreetMap contributors"
OSM_URL = "https://www.openstreetmap.org/copyright"

OVERTURE_LICENSE = "ODbL-1.0"
OVERTURE_ATTRIBUTION = "© OpenStreetMap contributors, Overture Maps Foundation (overturemaps.org)"
OVERTURE_URL = "https://overturemaps.org"

TERRAIN_ATTRIBUTION = (
    "AWS Registry of Open Data — Terrain Tiles "
    "(Mapzen / ArcticDEM / EU-DEM / ETOPO1 / SRTM / USGS 3DEP)"
)
ONEBUILDING_ATTRIBUTION = "Climate.OneBuilding.Org"

_verify_cache_lock = threading.Lock()
_VERIFY_CACHE: dict[tuple[str, str, str, tuple[tuple[str, int, int], ...]], str] = {}


def clear_verification_cache() -> None:
    """Clear the process-local stat-gated provenance verification cache."""
    with _verify_cache_lock:
        _VERIFY_CACHE.clear()


def expand_input_files(path: str) -> list[str]:
    """Expand a shapefile path to all existing sidecar files, sorted."""
    if path.lower().endswith(".shp"):
        base, _ = os.path.splitext(path)
        existing = [f"{base}{ext}" for ext in _SHAPEFILE_SIDECARS if os.path.isfile(f"{base}{ext}")]
        return sorted(existing) if existing else [path]
    return [path]


def _normalize_input_paths(file_paths: str | Sequence[str]) -> list[str]:
    raw_paths = [file_paths] if isinstance(file_paths, str) else list(file_paths)
    expanded: dict[str, None] = {}
    for path in raw_paths:
        for item in expand_input_files(path):
            expanded[os.path.abspath(item)] = None
    return sorted(expanded.keys())


def _empty_document() -> dict[str, Any]:
    return {"schema_version": PROVENANCE_SCHEMA_VERSION, "entries": {}}


def _load_document(path: str) -> dict[str, Any]:
    """Load a provenance file. Only an absent file is empty; an unreadable or invalid one raises."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return _empty_document()

    if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
        raise ValueError("expected a JSON object with an 'entries' object")
    schema_version = data.get("schema_version")
    return {
        "schema_version": schema_version if isinstance(schema_version, int) else PROVENANCE_SCHEMA_VERSION,
        "entries": data["entries"],
    }


def read_input_provenance(locator) -> dict[str, Any]:
    """Read ``inputs/provenance.json``, returning an empty document if missing or invalid."""
    path = locator.get_input_provenance_file()
    try:
        return _load_document(path)
    except (OSError, ValueError) as exc:
        logger.warning("Could not read provenance file %s: %s", path, exc)
        return _empty_document()


def _write_json_atomic(path: str, payload: dict[str, Any]) -> None:
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".provenance_", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def record_input_provenance(
    locator,
    key: str,
    file_paths: str | Sequence[str],
    *,
    source: str,
    attribution: str = "",
    license: str | None = None,
    release: str | None = None,
    url: str | None = None,
    details: dict[str, Any] | None = None,
    accessed_at: str | None = None,
) -> dict[str, Any]:
    """Record or update a single entry in ``inputs/provenance.json`` atomically.

    Raises if an existing file cannot be read, since replacing it would discard its other entries.
    """
    abs_files = _normalize_input_paths(file_paths)
    rel_files = sorted(
        os.path.relpath(file_path, locator.scenario).replace("\\", "/")
        for file_path in abs_files
    )
    files_hash = hash_files(abs_files, base_dir=locator.scenario)

    entry: dict[str, Any] = {
        "source": source,
        "accessed_at": accessed_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "release": release,
        "license": license,
        "attribution": attribution,
        "url": url,
        "files": rel_files,
        "files_hash": files_hash,
        "details": dict(details) if details else {},
    }

    provenance_path = locator.get_input_provenance_file()
    with FileLock(provenance_lock_path(locator.scenario)):
        try:
            data = _load_document(provenance_path)
        except ValueError as exc:
            raise ValueError(
                f"Could not record the source of '{key}' because {provenance_path} is invalid ({exc}). "
                "Fix or delete the file, then try again."
            ) from exc
        data["schema_version"] = PROVENANCE_SCHEMA_VERSION
        data["entries"][key] = entry
        _write_json_atomic(provenance_path, data)

    return entry


def _resolve_within_scenario(scenario_real: str, rel_path: str) -> str | None:
    """Resolve symlinks in ``rel_path``, returning None if it is invalid or leaves the scenario."""
    if not isinstance(rel_path, str) or not rel_path or os.path.isabs(rel_path):
        return None
    try:
        # realpath raises ValueError for unusable paths, e.g. an embedded NUL (on Windows, os.stat does)
        candidate = os.path.realpath(os.path.join(scenario_real, rel_path))
        if os.path.commonpath([scenario_real, candidate]) != scenario_real:
            return None
    except ValueError:
        return None
    if candidate == scenario_real:
        return None
    return candidate


def _verify_entry(scenario_real: str, key: str, entry: dict[str, Any]) -> str:
    rel_files = entry.get("files")
    expected_hash = entry.get("files_hash")
    if not isinstance(rel_files, list) or not rel_files or not isinstance(expected_hash, str):
        return "missing"

    abs_files: list[str] = []
    stat_sig_items: list[tuple[str, int, int]] = []
    for rel_path in rel_files:
        resolved = _resolve_within_scenario(scenario_real, rel_path)
        if resolved is None:
            return "missing"
        try:
            st = os.stat(resolved)
        except (OSError, ValueError):
            return "missing"
        if not stat.S_ISREG(st.st_mode):
            return "missing"
        # Hash under the recorded path, not the symlink target: the path is part of the hash
        abs_files.append(os.path.join(scenario_real, rel_path))
        stat_sig_items.append((rel_path, st.st_size, st.st_mtime_ns))

    cache_key = (scenario_real, key, expected_hash, tuple(sorted(stat_sig_items)))
    with _verify_cache_lock:
        cached = _VERIFY_CACHE.get(cache_key)
    if cached is not None:
        return cached

    try:
        actual_hash = hash_files(abs_files, base_dir=scenario_real)
    except (OSError, ValueError) as exc:  # ValueError: file name that cannot be encoded as UTF-8
        # Not cached: restoring read access does not change the stat signature
        logger.warning("Could not read files of provenance entry %s: %s", key, exc)
        return "missing"
    status = "verified" if actual_hash == expected_hash else "stale"

    with _verify_cache_lock:
        if len(_VERIFY_CACHE) >= _MAX_VERIFY_CACHE_ENTRIES:
            _VERIFY_CACHE.clear()
        _VERIFY_CACHE[cache_key] = status

    return status


def get_verified_entry(locator, key: str) -> dict[str, Any] | None:
    """Return one provenance entry if it matches the files on disk, without checking other entries."""
    entry = read_input_provenance(locator)["entries"].get(key)
    if not isinstance(entry, dict):
        return None
    if _verify_entry(os.path.realpath(locator.scenario), key, entry) != "verified":
        return None
    return entry


def verify_input_provenance(locator) -> dict[str, Any]:
    """Read ``inputs/provenance.json`` and verify each entry against current files on disk."""
    data = read_input_provenance(locator)
    scenario_real = os.path.realpath(locator.scenario)

    verified_entries: dict[str, dict[str, Any]] = {}
    attributions: list[str] = []
    seen_attributions: set[str] = set()

    for key, raw_entry in data["entries"].items():
        if not isinstance(raw_entry, dict):
            continue
        status = _verify_entry(scenario_real, key, raw_entry)
        verified_entry = {**raw_entry, "status": status}
        verified_entries[key] = verified_entry

        if status in ("verified", "stale"):
            attribution = raw_entry.get("attribution")
            if isinstance(attribution, str):
                cleaned = attribution.strip()
                if cleaned and cleaned not in seen_attributions:
                    seen_attributions.add(cleaned)
                    attributions.append(cleaned)

    return {
        "schema_version": data["schema_version"],
        "entries": verified_entries,
        "attributions": attributions,
    }
