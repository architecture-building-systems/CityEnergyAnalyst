# Core CEA vs. Dashboard / API Layer Architecture

This document records the architectural boundary between **core CEA** (the headless simulation and data-processing library) and the **dashboard / API layer** (`cea/interfaces/dashboard/`). It applies to all new features and refactors across the repository.

## Decision

1. **Core CEA (`cea/`, CLI, `cea.api`) is a headless simulation and data-processing library.**
   It owns physical models, simulation pipelines, data-preparation primitives, and canonical scenario data contracts (`InputLocator`, `cea/schemas.yml`, `cea/config.py`, `cea/scripts.yml`). Core modules must work standalone via CLI or Python with no UI widget, layout, or frontend workflow assumptions, and must not import from `cea.interfaces.dashboard`.
2. **The dashboard / API layer (`cea/interfaces/dashboard/`) owns application workflows, workspace state, and client-facing API contracts.**
   It exposes a **frontend-agnostic** FastAPI + SocketIO + background-job interface so any client can build on top of CEA without coupling core simulation code to a specific UI.
3. **Pure physics remains isolated inside core CEA.**
   Auditable equations and empirical correlations live in pure functions/modules taking explicit physical quantities with units and no `Configuration`, `InputLocator`, or disk I/O (see `docs/developer/documenting-physics/docstring-specification.md`).

## Why This Separation Matters

Putting UI shortcuts, variant registries, or workflow state directly into core modules often feels faster for a single feature, but it compounds maintenance cost across the whole codebase:

- **Prevents viral coupling across downstream modules.** When one core script introduces a nested sub-scenario tree (such as `{what-if-name}`) or a dual input mode (`overwrite-*` + `configuration.yml`), every downstream tool (`emissions`, `system-costs`, `anthropogenic-heat`, plots, `InputLocator`, `cea/config.py`) has to learn that convention and maintain parallel code paths.
- **Keeps physical models auditable and easy to test.** Most CEA contributors are domain researchers verifying equations and single-scenario energy balances. Keeping physics and single-world pipelines free of UI assumptions, folder-wiping logic, and multi-run dispatch makes simulations deterministic, reviewable, and straightforward to unit-test.
- **Decouples fast-changing UX from stable simulation contracts.** Interactive forms, comparison views, and confirmation flows evolve much faster than building-energy physics. Isolating them in the dashboard/API (or sibling orchestration) layer lets UI workflows change without breaking CLI scripts, Python callers, or scenario data schemas.
- **Enables multi-user deployment, object storage, and clean packaging.** One-way dependencies (`dashboard / orchestrator → core CEA → pure physics`) prevent local-disk assumptions (mutable directory scans, cascading `rmtree` deletes) from leaking into simulation code, allow deployed orchestrators to share heavy upstream artifacts (`radiation/`, `demand/`) across variants by reference, and let headless users install core CEA without web-server dependencies.

## Three-Layer Model

| Layer | Location | Owns | Must Not Own |
|---|---|---|---|
| **Pure physics** | `cea/.../physics/`, `equations.py` | Standalone thermodynamic, hydraulic, solar, and building-physics equations with units and citations | `Configuration`, `InputLocator`, CSV/disk I/O, workflow state |
| **Core CEA engine** | `cea/` (excluding `interfaces/dashboard/`), `cea/scripts.yml`, `cea/config.py`, `InputLocator` | Headless simulation scripts, data-prep primitives (e.g. `weather-helper`, `archetypes-mapper`), single-scenario pipeline execution, simulation inputs/outputs/databases, dataset provenance | Interactive editor flows, fast UI CRUD shims, workspace sidecars/caches, multi-scenario/sub-scenario/variant orchestration, frontend HTML/widget contracts, imports from `cea.interfaces.dashboard` |
| **Dashboard / API layer** | `cea/interfaces/dashboard/` | REST endpoints for interactive editors and fast CRUD, job and multi-scenario/variant orchestration, auth/sessions, workspace state & API caches, canonical client schemas, client-facing metadata and error payloads | Duplicated simulation/physics calculations or frontend-specific UI rendering |

## Decision Criteria for New Features

Before adding code to `cea/`, `cea/scripts.yml`, `cea/config.py`, or `InputLocator`, apply this litmus test:

> *Does this serve a standalone headless CLI, Python library, or simulation data contract—or does it only exist to drive an interactive client workflow?*

### Where each concern belongs

- **Headless simulation & data-prep primitives** (e.g. `demand`, `radiation`, `weather-helper`, `archetypes-mapper`): implement in core `cea/` and expose via `cea.api` / CLI.
- **Dedicated interactive workflows wrapping core primitives**: own the endpoint and orchestration in `cea/interfaces/dashboard/` and invoke the core primitive in the background (for example, a weather editor endpoint calling `weather-helper`). Do not default to exposing every core script as a generic runnable dashboard tool in `cea/scripts.yml`.
- **Fast CRUD mutations** (create, rename, delete, save edits): expose as typed FastAPI REST routes under `cea/interfaces/dashboard/api/`. Do not register fake CLI scripts in `cea/scripts.yml` or spawn `cea-worker` subprocesses for millisecond file mutations.
- **Background jobs**: reserve `cea-worker` / background jobs for genuinely long-running simulation or data-processing scripts. Do not register dashboard-only shims in `cea/scripts.yml` and `cea/default.config`.
- **Scenario data vs. workspace sidecars**: `InputLocator` resolves simulation inputs, databases, simulation outputs, and dataset provenance (`inputs/provenance.json`). Workspace state and caches (editor locks, canvas layouts, API/KPI caches, UI hints) belong to dashboard-owned storage helpers under `cea/interfaces/dashboard/`.
- **Config parameters vs. client form metadata**: `cea/config.py` owns value storage, types, and domain validation (`decode()`/`encode()`). Client payload normalisation, canonical field/widget schemas, form defaults, and tool-catalogue filtering belong in `cea/interfaces/dashboard/api/` (and visual presentation in frontend clients). Never couple `cea/config.py` class names or help text to a specific frontend's widget switch or styling.
- **Visualisation & error states**: core `cea/visualisation/` modules compute data and figures, raising typed domain exceptions (or returning structured per-slot error descriptors for multi-scenario batches) on missing or mismatched inputs. Client-facing error payloads or styled error cards belong in `cea/interfaces/dashboard/` or frontend clients—never rendered inline by core plotting modules.

### Single-World Scenarios (No Sub-Scenarios in Core)

Core CEA models **one physical world per scenario** (`inputs/` → `outputs/`, with one canonical output per simulation stage). When deciding whether a feature belongs in core or in the orchestration/app layer, apply these four criteria:

1. **Single run vs. multi-run management**: core runs the physics and math of one world (or one physically coupled problem, such as multi-phase pipe sizing where phases jointly constrain one pipe diameter—taking explicit input specs rather than owning a named registry). Naming variants, tracking staleness, cascading invalidation, and side-by-side comparison belong in the orchestration/app layer.
2. **One canonical input contract**: avoid dual bulk-override modes (`overwrite-*` flags that bypass canonical `inputs/` tables and write sidecar `configuration.yml` files for downstream modules). When a workflow needs bulk overrides, the orchestration layer should materialise a variant's canonical input table instead of adding a second input schema to core.
3. **Explicit I/O, no sibling discovery or wiping**: a core script reads only its own inputs and writes only its own outputs. Do not scan `outputs/` directories in `cea/config.py` parameters to discover named variants or `shutil.rmtree` sibling modules' outputs on re-run.
4. **Object-storage & multi-user readiness**: keeping core single-world with clean input/output contracts lets deployed orchestrators share upstream artifacts (e.g. `radiation/`, `demand/`) across variants by reference without local POSIX sub-folder conventions.

### Multi-Scenario Orchestration as a Sibling Layer

Dependency direction is strictly one-way: **orchestrators import core CEA (`cea.api`), never the reverse.**

Multi-scenario, nested-scenario, pathway, and general workflow orchestration can incubate in `cea/interfaces/dashboard/` by keeping its DAG, artifact-reuse, and step-execution logic in a plain-Python subpackage with zero FastAPI/SocketIO imports (and a thin storage/runner boundary so local disk + `cea.api` works alongside deployed object storage + worker queues). When CLI and Python users need it directly (e.g. to replace `cea/workflows/workflow.py`), promote it **sideways** into a web-free sibling package in the same monorepo (e.g. `cea-orchestrator` alongside `cea-core` and `cea-server`), wired into the `cea` CLI via entry points or an umbrella distribution—never pulled back down into core `cea/`.

## Local Single-User vs. Deployed Multi-User Tradeoffs

CEA runs both as a local single-user CLI/desktop tool and as a deployed multi-user web service (potentially across containers with network-backed or read-only demo storage, and future object storage):

- **Single-world core vs. avoiding local duplication of heavy upstream outputs:** locally on disk, nested sub-folders (`{what-if-name}`, `{network-name}`) avoided duplicating heavy `radiation/` and `demand/` outputs across supply experiments, whereas in a deployed/object-storage system variants share upstream artifacts by reference. Keeping core single-world while supporting explicit input/output paths (or overlays) avoids both core coupling and unnecessary data duplication.
- **Fast CRUD on REST routes vs. worker subprocesses:** avoiding `cea-worker` subprocesses for quick edits prevents subprocess and database-lock churn under concurrent users while also reducing local latency.
- **Separating workspace state from `InputLocator`:** locally, co-locating workspace sidecars inside a scenario folder is convenient for zipping a scenario, but in multi-user deployments, read-only demo mounts, or future object storage, mixing simulation artefacts with UI caches and editor locks complicates permissions, caching, and portability. Keeping path resolution in `cea/interfaces/dashboard/` decouples the code immediately while allowing on-disk compatibility where needed.
- **Zero core-to-dashboard imports:** keeping core `cea/` free of `cea.interfaces.dashboard` imports allows headless Python and CLI users to install CEA without web-server dependencies (e.g. FastAPI, SocketIO, SQLModel, Redis) once server dependencies are factored into an optional extra or separate workspace package.

## Legacy Exceptions (Do Not Imitate)

Several existing modules in core `cea/` predate this boundary and remain until refactored:

- Direct core-to-dashboard imports in `cea/worker.py` and `cea/utilities/rename_building.py`.
- Nested sub-scenario/variant registries and dual-override modes in core `cea/` (`outputs/data/analysis/{what-if-name}/`, `overwrite-supply-settings`, and `WhatIfName*Parameter` in `cea/analysis/final_energy/` and downstream LCA/cost/heat modules; named layouts under `thermal-network/{network-name}/`; nested pathway state trees under `outputs/pathways/{pathway_name}/state_{year}/`).
- Dashboard-only job wrappers (`cea/datamanagement/district_pathways/pathway_*_job.py`) and `[pathway-state-*]` config sections.
- Client-driven features and UI layers in core directories (UI metadata, annotations, display units, and caching inside `cea/kpi/`; `cea/datamanagement/archetype_lock.py`; legacy dashboard CRUD in `cea/plots/__init__.py`).
- Workspace/UI sidecar paths in `cea/inputlocator.py` (`get_canvas_*`, `get_kpi_*`, `get_archetype_lock_file`).
- Frontend-styled HTML error cards in `cea/visualisation/special/_error_html.py` and `config._feature_label` coupling between `cea/interfaces/dashboard/lib/plot_dispatch.py` and `cea/visualisation/special/` plot modules (e.g. `energy_sankey.py`).

Do not copy these patterns for new features; follow the layer rules above instead.
