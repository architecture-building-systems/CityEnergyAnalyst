"""
Read / write the per-scenario KPI cache record.

The file lives at ``<scenario>/outputs/kpis/kpi_status.json`` (path
owned by :meth:`InputLocator.get_kpi_status_file`) and carries one
record per KPI:

.. code-block:: json

    {
      "schema_version": 1,
      "kpis": {
        "demand.eui_kwh_m2": {
          "value": 78.4,
          "unit": "kWh/m\u00b2/yr",
          "computed_at": "2026-05-05T18:42:00+00:00",
          "upstream_outputs_hash": "...",
          "kpi_definition_hash": "...",
          "sources_read": ["outputs/data/demand/Total_demand.csv"]
        }
      }
    }

``sources_read`` paths are scenario-relative, never absolute host paths.

Writes are atomic via temp-file + ``os.replace`` so a crashed
process can never leave the JSON half-written. Reads return ``{}``
on a missing or malformed file — a corrupted cache is recoverable
by recomputing, never a hard failure.

Concurrency: every read-modify-write sequence (``write_kpi``,
``clear_kpi``) holds a cross-process file lock on the JSON's
sidecar so two parallel /kpis/ requests, two pre-warm
fan-outs, or one of each cannot interleave a stale read with a
fresh write and clobber each other's entries. Lone reads
(``read_status``, ``read_kpi``) are uncontended and skip the
lock — a stale read is the cache's fast-path, validated by the
three-hash gate at the call site.

Mirrors :mod:`cea.datamanagement.district_pathways.pathway_status`'s
shape so the two status records read consistently in tests / debug.

Fail open on write: a read-only scenario (e.g. a public demo mount)
must still let ``compute_kpi_cached`` return a freshly computed
value even though the cache can't be persisted. ``write_kpi`` and
``clear_kpi`` catch ``OSError`` (permission denied, read-only
filesystem, ...), log a warning, and return instead of raising.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any

from cea.inputlocator import InputLocator
from cea.utilities.file_lock import FileLock, kpi_status_lock_path

logger = logging.getLogger(__name__)

__author__ = "Zhongming Shi"
__copyright__ = "Copyright 2026, UUEN PTE. LTD."
__credits__ = ["Zhongming Shi"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Reynold Mok"
__email__ = "cea@arch.ethz.ch"
__status__ = "Production"

SCHEMA_VERSION = 1

# Most per-card variants (``<kpi_id>::<args_hash>``) kept for one KPI. A KPI whose
# effective args change leaves its old variants unreadable, and nothing else
# removes them; the oldest are dropped once a KPI passes this.
MAX_VARIANTS_PER_KPI = 32

# `FileLock` serialises processes; this serialises the threads of one process
# (the dashboard runs KPI requests in a threadpool).
_WRITE_LOCK = threading.Lock()


def read_status(scenario: str) -> dict[str, Any]:
    """Return the full status record for a scenario, or an empty
    dict if the file doesn't exist or can't be parsed."""
    path = InputLocator(scenario).get_kpi_status_file()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        # A corrupted cache is recoverable — caller will recompute.
        return {}


def read_kpi(scenario: str, kpi_id: str) -> dict[str, Any] | None:
    """Return the single KPI record, or ``None`` if absent."""
    record = read_status(scenario).get("kpis", {}).get(kpi_id)
    return record if isinstance(record, dict) else None


def write_kpi(scenario: str, kpi_id: str, payload: dict[str, Any]) -> None:
    """Insert or replace one KPI record. Other entries in the file
    are preserved. Atomic via temp-file + ``os.replace`` and
    serialised against parallel writers via the sidecar file
    lock.

    Fails open: a read-only scenario directory (e.g. a public demo
    mount) raises ``OSError`` somewhere in the makedirs/lock/write
    chain — caught, logged, and swallowed so the caller still gets
    the freshly computed value even though it couldn't be cached."""
    try:
        path = InputLocator(scenario).get_kpi_status_file()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with _WRITE_LOCK, FileLock(kpi_status_lock_path(scenario)):
            # Read inside the lock so a competing writer can't slip a
            # newer record in between our read and our write — that
            # would have us round-trip its update right back out.
            current = read_status(scenario)
            current.setdefault("schema_version", SCHEMA_VERSION)
            kpis = current.setdefault("kpis", {})
            kpis[kpi_id] = payload
            _prune_orphans(kpis, kpi_id)
            _atomic_write_json(path, current)
    except OSError:
        logger.warning(
            "KPI cache write failed for scenario=%s kpi_id=%s; "
            "continuing without caching",
            scenario,
            kpi_id,
            exc_info=True,
        )


def clear_kpi(
    scenario: str,
    *,
    kpi_id: str | None = None,
    feature: str | None = None,
) -> None:
    """Remove cache entries.

    * ``kpi_id`` set → drop that one entry.
    * ``feature`` set → drop every entry whose id starts with
      ``"<feature>."``.
    * Both unset → drop every entry (full reset).

    Same lock discipline as :func:`write_kpi` — without it a
    post-tool ``clear_kpi(feature=...)`` could race against the
    very pre-warm it precedes and either lose its invalidation
    (clear lands first, then a stale write reinstates the old
    record) or its write (write lands first, then the clear
    drops the just-computed value).

    Fails open the same way :func:`write_kpi` does: ``OSError`` is
    caught, logged, and swallowed rather than raised.
    """
    try:
        path = InputLocator(scenario).get_kpi_status_file()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with _WRITE_LOCK, FileLock(kpi_status_lock_path(scenario)):
            if not os.path.isfile(path):
                return
            current = read_status(scenario)
            kpis = current.get("kpis", {})
            if kpi_id is not None:
                # The cache layer keys variants under ``<kpi_id>::<args_hash>``
                # (per-card configurations) alongside the bare ``<kpi_id>``
                # for the no-args path — drop both the simple key AND every
                # compound variant so a single ``clear_kpi(kpi_id=...)`` call
                # invalidates the whole logical KPI.
                variant_prefix = f"{kpi_id}::"
                for key in [
                    k
                    for k in kpis
                    if k == kpi_id or k.startswith(variant_prefix)
                ]:
                    kpis.pop(key, None)
            elif feature is not None:
                # Feature-prefix sweep; compound keys still start with
                # ``<feature>.`` so a single startswith filter catches
                # both bare and ``::``-suffixed variants.
                prefix = f"{feature}."
                for key in [k for k in kpis if k.startswith(prefix)]:
                    kpis.pop(key)
            else:
                kpis.clear()
            current["kpis"] = kpis
            _atomic_write_json(path, current)
    except OSError:
        logger.warning(
            "KPI cache clear failed for scenario=%s kpi_id=%s feature=%s; "
            "continuing without clearing",
            scenario,
            kpi_id,
            feature,
            exc_info=True,
        )


def _prune_orphans(kpis: dict[str, Any], written_key: str) -> None:
    """Drop records of the same logical KPI as ``written_key`` that can no longer hit.

    A variant recorded under another ``kpi_definition_hash`` never matches again.
    Past :data:`MAX_VARIANTS_PER_KPI`, the oldest by ``computed_at`` go too, which
    also catches variants whose args stopped being produced. The record just
    written is always kept."""
    base = written_key.split("::", 1)[0]
    definition_hash = kpis[written_key].get("kpi_definition_hash")
    siblings = {k: v for k, v in kpis.items() if k.split("::", 1)[0] == base}

    for key, record in siblings.items():
        if key != written_key and (
            not isinstance(record, dict) or record.get("kpi_definition_hash") != definition_hash
        ):
            del kpis[key]

    live = [k for k in siblings if k in kpis and k != written_key]
    live.sort(key=lambda k: str(kpis[k].get("computed_at", "")))
    for key in live[: max(0, len(live) + 1 - MAX_VARIANTS_PER_KPI)]:
        del kpis[key]


def _atomic_write_json(path: str, payload: dict[str, Any]) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
    os.replace(tmp, path)
