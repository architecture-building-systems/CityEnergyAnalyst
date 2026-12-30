# Test Suite

## Running Tests

- Unit tests: `pixi run unittest` (`pytest cea/tests/`)
- Integration tests: `pixi run integration` (`cea test --type integration`)

## Key Patterns

- **Isolated temporary scenarios**: construct `Configuration(cea.config.DEFAULT_CONFIG)` pointing at `tmp_path` (`config.project = str(project_root)`, `config.scenario_name = "baseline"`). Never depend on developer projects or `~/cea.config`.
- **No import-time monkeypatching**: never mutate classes at module import time (e.g. `InputLocator._cleanup_temp_directory = ...`), which leaks across tests. Use pytest's `monkeypatch` fixture so patches restore after each test.
- **Network-free tests & workflows**: use `cea/tests/datamanagement/fakes.py` (`fake_features_from_polygon`, `osm_buildings`, `fake_terrain_tiles`) for OSM/terrain unit tests. Integration workflows (`cea/tests/workflows/*.yml`) must never call network-backed helpers.
- **Dashboard middleware/cache failure tests**: drive middleware with direct ASGI stubs and mocked `cache.get` / `cache.set` / `RedLock` without requiring Redis (see `cea/tests/test_dashboard_demo.py`).
- **Use shared anchors & fixtures**:
  - `cea/tests/paths.py`: use `REPO_ROOT`, `FIXTURES_DIR`, and `WORKFLOWS_DIR` instead of `__file__`-relative path math.
  - `cea/tests/fixtures/`: use `ReferenceCaseLocator`, `materialize_reference_case`, and `write_synthetic_radiation` for the plain-text v4 reference-case test fixture.
  - `cea/tests/conftest.py`: reuse `envelope_scenario` and `write_database_csv` (note: do not use the shared `config` fixture for isolated tests, as it calls `Configuration()` and reads `~/cea.config` instead of `DEFAULT_CONFIG`).
  - Check `cea/tests/datamanagement/` for database/envelope/material derivation test helpers and suites.
