# CEA Source

## Core Architecture

Work is organised around scenarios (folders with `inputs/` and `outputs/`):

- `InputLocator` (`cea/inputlocator.py`) — canonical path resolver for simulation inputs, outputs, and databases. Never hardcode paths, and do not add dashboard workspace state, editor locks, or UI cache paths here.
- `Configuration` (`cea/config.py`) — typed parameter access (`PathParameter`, `ChoiceParameter`, etc.) for scripts, `cea.api`, and dashboard routes.
- `cea/scripts.yml` — script registry and interface metadata.
- `cea/default.config` — default values for all parameters.

## Writing & Runtime Conventions

- **No emoticons in code**: never add emoji or emoticons to code, comments, or print statements.
- **British English**: use British English spelling in prose, UI copy, and docs.
- **F-strings**: only use f-strings when interpolating variables.
- **Persisted paths**: paths stored in or hashed for a scenario file must be scenario-relative with forward slashes; use `portable_path()` / `hash_files(..., base_dir=scenario)` from `cea/utilities/fingerprint.py`. Never persist absolute host paths.
- **Test location**: all test files belong under `cea/tests/` only.
- **Config in workers**: never mutate a shared `config` instance in worker functions; pass kwargs or build a new instance.
- **Multiprocessing**: check `config.multiprocessing` before creating a `Pool`.

## Physics vs Workflow Composition

Keep physical/engineering models cleanly separated from single-scenario workflow composition so domain engineers can audit calculations without wading through plumbing:

- **Pure physics modules/functions**: place equations, empirical correlations, and standards-based calculations in pure functions or dedicated modules (e.g. `cea/technologies/thermal_network/physics/`, `equations.py`) that take explicit physical quantities (numbers/arrays with units in names and docstrings) and contain **no** `Configuration`, `InputLocator`, CSV/disk I/O, or workflow state.
- **Workflow composition**: keep single-scenario config reading, database lookups, validation, and file I/O in separate entry/service modules (`main.py`, `calculation.py`) that compose the physics functions. Do not add multi-scenario/sub-scenario/variant orchestration (`what-if`, named layouts/pathways, `overwrite-*` dual modes) to core modules — see `docs/developer/core-vs-dashboard-architecture.md`.
- **Auditable docstrings & references**: every physics function must follow `docs/developer/documenting-physics/docstring-specification.md` — include Unicode formulas, valid ranges, `[units]` on all parameters and returns, and verified `[Tag] Author (Year)` / standard citations. Never guess or fabricate a standard reference.
- **Do not inline to avoid "small helpers"**: a short, named, cited physics equation is worth extracting even if its body is only a few lines.

## Adding Scripts

1. Only register a script in `cea/scripts.yml` if it is a standalone headless CLI / `cea.api` simulation or data-processing entry point (not a fast CRUD mutation or dashboard-only job wrapper).
2. Add `main(config: Configuration)` in `cea/<module>/<script>.py`.
3. Register the script in `cea/scripts.yml`. Only include `dashboard` in `interfaces` if it should appear as a generic runnable tool; scripts invoked behind a dedicated dashboard workflow stay `[cli]` (or library-only).
4. Use a dedicated config section matching plot scripts when adding plots (e.g. `plot-foo -> plots-foo`).

## Configuration Parameters (`cea/config.py`)

### `decode()` vs `encode()`

- `decode(value: str) -> Any` runs on every config load: keep it lenient (security checks only) and **I/O-free** (no disk writes or writability probes).
- **Never substitute fallback values in `decode()`**: return the stored value, `None` (if nullable), or raise. Never fall back to `self._choices[0]` or "most recent X", which silently changes simulation results.
- `encode(value: Any) -> str` runs on save: apply all security and business validation here.
- Extract shared checks into a helper (e.g. `_validate_security`) used by both `decode()` and `encode()`, keeping business rules in `encode()` only.

### Writing Parameter Classes

- **I/O-free initialisation & import**: parameter `__init__` and class-level definitions must not read files, scan directories, or load CSV/JSON (`Configuration()` is instantiated broadly). Use `@property` or lazy helpers for filesystem-backed choices (`ChoiceParameterBase._choices`).
- **Reuse before writing**: check `cea/config.py` for existing helpers/mixins first (`_validate_no_filesystem_invalid_chars`, `ColumnChoicesMixin`, `SubfolderChoiceParameter`) rather than copy-pasting character checks or near-identical classes.
- **Choice cardinality**: distinguish `isinstance(..., ChoiceParameter)` vs `isinstance(..., MultiChoiceParameter)`.
- **One null sentinel**: `''` on disk, `None` decoded — no new magic strings (`'(none)'`, `'null'`, `'Nothing Selected'`).
- **Logging & error handling**: log via `logging`, never `print()`. Never swallow unexpected failures in `_choices` with bare `except Exception: return []`; catch expected errors (`OSError`, `FileNotFoundError`, `KeyError`) and `logger.warning` them.
- **GUI payload normalisation**: normalise form payloads at `cea/interfaces/dashboard/api/tools.py`, never inside `encode()`.
- **No second init path**: read dotted metadata options in `__init__`; do not add new `initialize(parser)` hooks.
- **No hardcoded section names**: avoid `getattr(config.<section>, ...)` in parameter classes; put cross-parameter script validation in `tools.py::check_tool_inputs`.
- **Real docstrings**: write accurate docstrings; never copy-paste from a neighbouring class.
- **Regenerate stubs**: after changing parameters in `cea/config.py` or `cea/default.config`, run `pixi run python scripts/config_type_generator.py` to update `cea/config.pyi`.

## Frontend vs Backend: Decide the Layer First

User requests are often phrased in UI terms ("dropdown should show...", "default to most recent..."). Do not translate UI phrasing directly into `config.py` changes:

| Concern | Owner |
|---|---|
| Headless simulation models, data-prep primitives, scenario I/O | `cea/` modules + `InputLocator` |
| App workflows, editor endpoints, fast CRUD, workspace state & caches | `cea/interfaces/dashboard/` |
| Value storage, types, validation, available choices (data) | `cea/config.py` parameter classes |
| GUI payload normalisation, form metadata, pre-selection/fallback for forms | `cea/interfaces/dashboard/api/tools.py` |
| Widgets, display labels, placeholders (`"Nothing Selected"`), ordering | Frontend clients (e.g. `CityEnergyAnalyst-GUI`) |

- A "default shown in the form" is API/frontend behaviour, not a `decode()` fallback.
- Display sentinels shown in the UI must never be parsed or stored by `config.py`.
- Pure presentation changes (labels, ordering, visibility) belong in frontend clients (e.g. `CityEnergyAnalyst-GUI`).
- Any backend behaviour added for the dashboard must still make sense for headless `cea` CLI and `cea.api` runs.

## Common Pitfalls

1. Validating business rules or touching disk in `decode()`.
2. Missing `depends_on` declarations on parameters with dynamic choices, or caching choices without invalidation.
3. Silent fallbacks in `decode()` running a script with unconfigured parameters.
4. Filesystem I/O at import time or inside parameter `__init__`.
5. Hardcoding scenario/database paths instead of calling `InputLocator`.
