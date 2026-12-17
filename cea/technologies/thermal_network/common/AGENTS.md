# Thermal Network Common & Phasing

## Canonical Edge Identity (`phasing.py`)

Each phase corresponds to one `network-name` with a complete per-phase layout (not a delta). Because each Part-1 run numbers `PIPE0`, `PIPE1`, ... independently, pipe names are unstable across phases.
- **Key on `CanonicalEdgeId`**: sorted pair of mm-rounded endpoint coordinates from `_canonical_edge_id(geometry, precision=CANONICAL_EDGE_PRECISION)` (`3` decimals) and `_build_edge_maps(edges_gdf)`.
- `phase_result['edge_diameters']`, `phase_result['edge_lengths']`, `sizing_decisions`, and `get_all_edges_across_phases()` (returns a sorted `list` of `CanonicalEdgeId` tuples) all use canonical IDs; writers recover display names via `edge_cid_to_name` (first-seen across phases).
- **Upstream Part-1 handoff**: `network-layout` preserves pipe names via `_resolve_duplicate_pipe_names`; see `../../network_layout/AGENTS.md`.

## Sunk-Infrastructure Model & Actions

Once installed, a pipe stays in the trench forever (no downsize, no salvage/removal cost), while connected buildings can be added or removed between phases:
- `none`: not yet installed in any prior phase (`CAPEX = 0`)
- `install`: installed for the first time this phase (`CAPEX = full`)
- `replace`: required DN > installed DN (`CAPEX = replace * multiplier`)
- `keep`: required DN <= installed DN, still flowing (`CAPEX = 0`)
- `idle`: installed earlier, zero flow this phase because downstream consumer was decommissioned (`CAPEX = 0`, `OPEX = 0`, DN preserved)

`get_all_edges_across_phases()` unions all phases, so no separate `installed_edges_gdf` is needed. For single-phase networks (e.g. `keep-existing-pipes`), `geometry.py::remove_idle_branches` strips dead-end `NONE`-junction branches before simulation so `edges.shp` omits them.

## Validation & Reporting Invariants

- **Pre-flight check**: `validate_phases()` intentionally allows building reductions (no `prev_buildings ⊆ curr_buildings` check) and calls `_validate_phase_graph()` per phase to catch orphaned downstream branches when a trunk building is decommissioned.
- **ESRI 10-character column limit**: shapefiles silently truncate longer column names (`pyogrio` only warns). Shapefile writers must use short names (`ph_intro`, `yr_intro`, `ph_last`, `yr_last`, `idle_final`, `num_repl`, `cost_USD`, `DN_final`), while CSVs use readable names (`phase_introduced`, `phase_last_seen`).
- **Writer contracts**:
  - `save_phasing_summary`: per-phase aggregates including `num_idle`.
  - `save_edges_timeline_csv` / `save_nodes_timeline_csv`: per-entity timeline across phases (edges skip `action='none'` and keep DN while `idle`; nodes track `phase_introduced` / `phase_last_seen`).
  - `save_final_network_shapefiles`: unions all ever-installed edges (including `idle_final`).
  - `save_phase_layout_shapefiles`: includes `idle` edges from union lookup, but excludes decommissioned consumer nodes.

## Files & Tests

- `phasing.py` — multi-phase validation, sizing, costing, and timeline/shapefile writers
- `run_loop.py` — runner helper (`validate_and_resolve_mode(..., multi_phase=...)` branches on single- vs multi-phase and reads `config.thermal_network_phasing.sizing_strategy`)
- `geometry.py` — node/edge extraction (rejects duplicate `NODE` and `PIPE` IDs) and `remove_idle_branches()`
- `costs.py`, `service_priority.py`, `utils.py` — shared thermal-network cost, service priority, and utility helpers
- `cea/tests/test_phasing_reductions.py` — synthetic-fixture unit tests (no CEA scenario required)
