"""Regression tests ensuring heavy optional packages stay off startup import paths."""
import logging
import os
import subprocess
import sys

import pytest

HEAVY_MODULES = (
    "matplotlib",
    "osmnx",
    "sklearn",
    "scipy",
    "libpysal",
    "numba",
    "llvmlite",
    "fiona",
    "osgeo",
    "rasterio",
    "osmium",
    "networkx",
)

LAUNCHER_FORBIDDEN_MODULES = (
    "cea.interfaces.dashboard.api",
    "cea.interfaces.dashboard.server",
    "pandas",
    "geopandas",
    *HEAVY_MODULES,
)


def _loaded_forbidden_modules(entry_module: str, forbidden: tuple[str, ...], tmp_path) -> list[str]:
    script = (
        f"import importlib, json, sys\n"
        f"importlib.import_module({entry_module!r})\n"
        f"forbidden = {list(forbidden)!r}\n"
        f"loaded = sorted(m for m in forbidden if m in sys.modules)\n"
        f"print(json.dumps(loaded))\n"
    )
    env = os.environ.copy()
    env["MPLCONFIGDIR"] = str(tmp_path / "mpl")
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    import json

    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize(
    "entry_module,forbidden",
    [
        ("cea.interfaces.dashboard.app", HEAVY_MODULES),
        ("cea.interfaces.dashboard.bootstrap", LAUNCHER_FORBIDDEN_MODULES),
        ("cea.interfaces.dashboard.dashboard", LAUNCHER_FORBIDDEN_MODULES),
        ("cea.worker", LAUNCHER_FORBIDDEN_MODULES),
    ],
)
def test_startup_avoids_heavy_imports(entry_module, forbidden, tmp_path):
    loaded = _loaded_forbidden_modules(entry_module, forbidden, tmp_path)
    assert loaded == [], f"Importing {entry_module} unexpectedly loaded: {loaded}"


def test_configure_osmnx_sets_expected_settings():
    import osmnx.settings

    from cea.datamanagement import _osmnx

    _osmnx._configured = False
    _osmnx.configure_osmnx()

    assert osmnx.settings.use_cache is True
    assert osmnx.settings.cache_folder.endswith(os.path.join(".cache", "osmnx"))
    assert osmnx.settings.log_level == logging.ERROR
