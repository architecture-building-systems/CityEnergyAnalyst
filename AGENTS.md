# Guidelines for LLMs

**Creating new documentation for agents (e.g. `AGENTS.md` or `CLAUDE.md`)**:
- **Always** create context-specific documentation as `AGENTS.md` (not `CLAUDE.md`)
- **Always** symlink the new `AGENTS.md` file as `CLAUDE.md` in the same directory
- **Don't create AGENTS.md in every directory** - Only create when the directory contains complex patterns that aren't obvious from code

**When to create AGENTS.md**:
- **DO create** when the directory has:
  - Complex architectural patterns not obvious from code

- **DON'T create** when:
  - Directory contains simple utility functions
  - Code is self-explanatory with good docstrings
  - It's a small module with straightforward logic
  - Parent directory's AGENTS.md already covers it adequately
  - Would duplicate information already in code/docstrings

**Writing style for AGENTS.md**:
- **Be concise and actionable** - ALWAYS aim for <150 lines when possible
- **Focus on patterns, not details** - What to do, not why it exists
- **Scannable structure** - Use headers, bullets, and short paragraphs

**Updating existing agent documentation**:
- **IMPORTANT**: When a code change makes AGENTS.md content in that directory inaccurate (a documented pattern, gotcha, limitation, or API changed) — or introduces a new pattern/gotcha as non-obvious as what's already there — update AGENTS.md in the same change: fix or remove what's now wrong, add what's now missing.
- **Never add**: status/progress notes, "completed features" checklists, changelog entries, time/scope estimates, or GitHub issue/PR references. Keep AGENTS.md self-contained; put lasting architectural decisions and rationale in `docs/developer/` and link the local doc instead.
- **Don't commit planning documents** (`*-plan.md`, design notes, implementation checklists) anywhere in the repo, including `docs/`. Put proposals in a GitHub issue before the work, implementation decisions in the PR description, and only lasting rules in AGENTS.md or `docs/`.
- **Create comprehensive user documentation** - When detailed explanations are needed, create proper documentation in `docs/` with sections, examples, and context for human readers. AGENTS.md should remain concise LLM reference only

**Code quality directives**:
- **Extract meaningful patterns, not trivial wrappers** - Only create helper functions when they add real value:
  - **DON'T extract** when:
    - It's just a 1-2 line wrapper around existing functions
    - It's standard library usage (file I/O, simple pandas operations)
    - The abstraction obscures rather than clarifies intent
    - It would be clearer to just write inline
  - **Rule of thumb**: If the helper function is shorter/simpler than its call sites, don't extract it
  - **Exception — physics equations**: a short, named physics/engineering formula with units and citations is *not* a trivial wrapper; keep it as a standalone auditable function.
---
## Project Overview

City Energy Analyst (CEA) - Urban building energy simulation platform for low-carbon city design.

## Architecture Context to Keep in Mind

- **File-based today, object storage planned**: a scenario is a folder of CSV/shapefiles on disk,
  not a database — there is a plan to move towards object storage, but that has not happened yet.
  Don't assume today's file layout is permanent; don't assume a future object store either.
- **Both a local tool and a deployed multi-user web app**: the same code runs as a single-user
  local CLI/dashboard and as a web app serving concurrent users, potentially across containers
  with network-backed scenario storage. A solution that is fine for one user on local disk (a
  full-file re-read, a folder hash, an uncached recomputation on every request) can become a
  scaling or concurrency problem once deployed. When proposing a solution, say explicitly which
  of these two contexts it was designed for, and flag the tradeoff rather than silently picking
  whichever is simplest to implement. See `cea/interfaces/dashboard/AGENTS.md` for the concrete
  patterns this leads to (statelessness, pull-over-push, avoiding unbounded I/O per request).
- **Core CEA is the simulation engine; dashboard/API layer owns application workflows and UI state**:
  treat `cea/` (CLI, `cea.api`, simulation and data-prep modules) as a headless simulation and
  data-processing library. Keep application-level business logic, interactive workflows, and
  client-facing state in `cea/interfaces/dashboard/` (or in frontend clients, keeping the API
  frontend-agnostic). Before building a feature, decide its layer first:
  - **Core CEA**: only add modules, `cea/scripts.yml` entries, `cea/config.py` parameters, or
    `InputLocator` paths when they serve a standalone CLI, Python library, or simulation data
    contract—with no UI widget, layout, or frontend workflow assumptions.
  - **Dashboard / API layer**: own endpoints for interactive editors, fast CRUD mutations (use
    REST routes, not `cea-worker` jobs), workspace state/sidecars (editor locks, canvas layouts,
    API caches), and client-facing metadata (tooltips, pickers, error payloads). Do not default
    to exposing a core script as a generic dashboard tool when the right flow is a dedicated
    endpoint/editor that invokes the core primitive in the background (e.g. a weather endpoint
    running `weather-helper`).
  - **Do not extend existing leaks**: existing exceptions in core `cea/` (such as UI sidecars in
    `InputLocator`, `archetype_lock.py`, UI metadata/caching in `cea/kpi/`, or dashboard-only
    `pathway_*_job.py` wrappers in `cea/scripts.yml`) are legacy—do not copy those patterns for
    new features.
  - **One scenario = one physical world (`inputs/` → `outputs/`)**: keep core `cea/` free of
    nested sub-scenarios/variants (`what-if`, named variants/pathways), dual override modes
    (`overwrite-*`), config parameters that scan `outputs/` for named variants, and cross-module `rmtree` invalidation.
    Existing `what-if`, `network-name`, and `pathway` sub-folders are legacy—do not replicate them.
  - **Flag boundary crossings before coding**: if a request would place multi-run orchestration,
    variant management, or UI workflow state inside core `cea/`, pause before implementing: give a
    brief (1–2 sentence) explanation of why core stays single-world and headless, suggest where
    that piece belongs instead, and link `docs/developer/core-vs-dashboard-architecture.md` so the
    contributor can read the full rationale before deciding how to proceed.
  - See `docs/developer/core-vs-dashboard-architecture.md` for full layer criteria and tradeoffs.
- **Separate auditable physics from workflow composition**: most CEA users and contributors are domain engineers auditing physical models, while software engineers own single-scenario workflow composition and data plumbing. Isolate physics/engineering calculations (thermodynamics, heat transfer, hydraulics, fluid properties, solar/building physics, equations) into pure functions/modules that take explicit physical quantities (scalars/arrays with units) and have no `Configuration`, `InputLocator`, or disk I/O. Document formulas, units, valid ranges, and verified references per `docs/developer/documenting-physics/docstring-specification.md` (reference pattern: `cea/technologies/thermal_network/physics/`).

## Commits & Pull Requests

Follow `CONTRIBUTING.md` when branching, committing, or opening PRs. Key repo rules:
- Branch from `master`; PRs are **squash-merged**, so the PR title becomes the permanent commit subject (plain imperative sentence, e.g. `Handle empty weather files`, no `feat:`/`fix:` prefix).
- Run `pixi run lint` and `pixi run unittest` before opening a PR that touches Python code; keep PRs single-scope and avoid unrelated `pixi.lock` churn.
- When drafting a PR description (including via `gh` or MCP tools, which bypass GitHub's template auto-fill), read and follow `.github/pull_request_template.md` — fill every section concisely and report exact test commands and results.
- When working as an AI agent, follow "Using AI tools" in `CONTRIBUTING.md`: get the human's review before each commit, push, PR or comment, and disclose in `## AI use` which tool was used and for what.

## Environment Setup

See `pyproject.toml` for pixi tasks (`unittest`, `integration`, `lint`, `build-wheel`), environments (`default` for dev with editable CEA, `test` for CI, `prod` for Docker/runtime), and the `cea` CLI entry point (`[project.scripts]`), and `Dockerfile` for the container build.
