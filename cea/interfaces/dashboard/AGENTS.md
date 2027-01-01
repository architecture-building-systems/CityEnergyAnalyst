# Dashboard Backend

FastAPI + SocketIO backend for the CEA dashboard: it serves scenario data and tool metadata over REST, runs CEA scripts as background worker jobs, and streams job progress to clients. It contains no frontend code.

The official React frontend is [CityEnergyAnalyst-GUI](https://github.com/architecture-building-systems/CityEnergyAnalyst-GUI), maintained by the same creators as CEA. To cross-check or edit frontend code, look for a local checkout first: try likely locations such as `../CityEnergyAnalyst-GUI` (relative to the repository root) and confirm with `git -C <path> remote -v`. If it is not there, ask the user for its location rather than searching the whole disk or assuming there is none.

## Startup, Logging & Architecture

- **Startup boundaries**: `bootstrap.initialize_dashboard()` runs once before workers start (DB migration, download recovery) from `dashboard.main()`. `app.lifespan()` is per-worker only (cache setup, cleanup).
- **Logging**: use `getCEAServerLogger("cea-server-<module>")` from `lib/logs.py` (exception: `settings.py` uses `logging.getLogger(__name__)` to avoid circular import with `lib/logs.py`).
- **Pull over push**: consumers fetch/compute on demand; decline post-job push hooks when the read path already recomputes fresh state (exception: returning a write's own state to the same caller).
- **Bounded per-request I/O**: scenarios are CSV/shapefile folders on disk, potentially over network storage in multi-user mode. Avoid full-folder hashes or O(N)-building scans per request, read summaries instead of full backing files, and flag any per-request cost that scales with scenario size (see `docs/developer/archetype-lock-drift-review.md`).
- **State ownership**: backend owns persisted domain files, derived reads, auth/sessions, and job lifecycle; frontend owns UI/form/selection state, multi-step sequence orchestration, optimistic updates, and refetch timing.
- **Core vs. dashboard boundary**: keep application/client-facing modules (editor endpoints, API caches, presentation metadata, workspace persistence) under `cea/interfaces/dashboard/` rather than core `cea/`, `cea/config.py`, `cea/scripts.yml`, or `InputLocator`. Handle fast CRUD mutations via typed REST routes rather than `cea-worker` jobs, and invoke core primitives behind dedicated workflows where appropriate.

## Auth & Public Demo

- **App-level auth**: `require_authenticated` runs on every main-app route (no proxy assumed). In non-local mode, unauthenticated callers resolve to `None` and are rejected (`LOCAL_USER_ID` is only returned when `settings.local` is `True`).
- **Public exemptions** (`dependencies.py`): list explicit public routes in `_PUBLIC_ROUTES` (includes `/server/version`) and prefixes in `_PUBLIC_ROUTE_PREFIXES` (`("/downloads/",)`). Use `CEAUser` / `CEAUserID` when a route needs caller identity.
- **Worker auth**: `start_job` mints a job-scoped JWT passed via `CEA_WORKER_TOKEN` env var (never argv) and sent back as `X-CEA-Worker-Token`. `get_user_id` restricts worker-token auth to the 5 `(method, route.name)` pairs in `_WORKER_CALLBACK_ROUTES` (`GET /server/jobs/{job_id}`, `POST /server/jobs/{started,success,error}/{job_id}`, `PUT /server/streams/write/{job_id}`).
- **Public demo sub-app** (`api/demo.py`): mounted at `/demo` by `app.py` when `Settings.public_demo_scenarios` is non-empty, overriding `get_effective_scenario*` via `require_public_demo_read(demo_id)`. Exposes filtered `GET` + read-only `POST` routes (`/map_layers` excluding `.../choice/delete`, `/reports/plot-custom`); its response cache must fail open on cache/lock/write errors without swallowing downstream exceptions.

## Statelessness & `X-CEA-*` Header Contract

- **Per-request config**: `get_cea_config()` creates `CEALocalConfig` (local) or `CEAStatelessConfig` (non-local) per request; `config.save()` writes disk locally and no-ops in stateless mode. Never persist request-scoped scenario selection server-side.
- **Context resolution** (`api/utils.py`): reads `X-CEA-Project`, `X-CEA-Scenario-Name`, and `X-CEA-Child-Scenario` (`<pathway_name>/<year>` logical token resolved via `InputLocator.get_state_in_time_scenario_folder`), falling back to `config` in local mode only (400 in non-local if missing; absolute `X-CEA-Project` rejected in non-local). See GitHub issue #4168 for future URL-hierarchy plans.
- **Dependencies** (`api/utils.py`): always use `CEAScenario` / `CEAScenarioLenient` / `CEAScenarioOptional` / `CEAParentScenario` (for `/pathways` routes) and `CEAProject` / `CEAProjectLenient` / `CEAProjectID` rather than hand-rolling `os.path.join` + `secure_path`.
- **Path & child-state safety**: pass `CEAScenario*` paths directly to `InputLocator(scenario)`; use `secure_join_under_root(base, user_segment)` for user-derived path segments; child-state saves mark custom via `inputs._mark_state_custom_if_child`.

## API Route Conventions (`api/`)

- **Route independence**: each route performs one operation with no cascading side effects and never calls another route. Client orchestrates fast sequences; use a shared service function for atomic multi-step ops; use the job system for long-running/logged work.
- **Conflicts (`409`) & pathway deletes**: duplicate creates return `409`; `POST /pathways/{pathway_name}/years/{year}` (`post_year`) preserves structured `{"message", "state_kind": "stock", "requires_edit": True}` on `StockYearRequiresEditError`; `DELETE .../years/{year}` never returns `409` on stock years (returns `200` with `state_kind`).
- **Missing database metadata**: `deconstruct_parameters` (`api/utils.py`) checks `.requires-database` (never `.locator`) and populates `params["unavailable"]` with empty `choices` instead of failing the request.
- **`/pathways/*` scope**: keep routes thin (delegate to `pathway_timeline`); never bake or simulate inline in route handlers.

## Job, Worker & Server Lifecycle (`server/`)

All job/stream/server endpoints live under `/server` (download state machine, temp zip cleanup, and SocketIO events live in `lib/downloads.py` so `bootstrap.py` stays decoupled from `server/` and `api/`).

- **Job creation (`POST /server/jobs/new`)**: stages uploads via `tempfile.mkdtemp` and overrides any client `parameters["scenario"]` using `server/jobs.py::resolve_job_scenario()` + `api/utils.py::script_takes_scenario_path()`. `scenario` is globally reserved across `default.config` (`test_only_general_scenario_is_named_scenario`).
- **States & locking**: `PENDING -> STARTED -> SUCCESS/ERROR/CANCELED/KILLED`; `DELETE /server/jobs/{id}` sets `deleted_at`/`deleted_by` (blocked if `STARTED`). HTTP transition endpoints use `LockedOwnedJob` (auth + `SELECT ... FOR UPDATE` + deferred `stdout`/`stderr`), whereas internal `kill_job()` uses `session.get` with neither.
- **Spawn & worker protocol (`cea/worker.py`)**: `POST /server/jobs/start/{job_id}` spawns `[sys.executable, "-m", "cea.worker", "--suppress-warnings", job.id, str(server_url)]` with `CEA_WORKER_TOKEN`. Worker `JobServerStream` **PUTs** chunks to `/server/streams/write/{job_id}`, `close_streams()` flushes before `post_success`/`post_error` (server kills worker immediately on callback), and `SIGTERM`/`SIGINT` handlers call `os._exit(0)`.
- **DB-before-SocketIO & payloads**: commit DB and `await session.refresh(job)` *before* emitting SocketIO outside try-except; build `JobSummaryResponse.from_job_info(job)` and emit `.to_event_payload()` to room `user-{user_id}`. Job lifecycle events use `emit_with_retry()`; `cea-worker-message` emits via `sio.emit()` directly.
- **Cache & PID 1**: `dependencies.py` caches `worker_processes` (`job_id -> PID`) and `streams`; `app.py::setup_sigchld_handler` reaps zombie workers when running as Docker PID 1.
