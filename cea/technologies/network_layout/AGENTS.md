# Network Layout

## Core Architecture & Outputs

Part 1 builds a universal pipe trench (`outputs/thermal-network/{network_name}/layout.shp`, union of heating + cooling buildings) and service-specific node files (`outputs/thermal-network/{network_name}/{DH|DC}/layout/nodes.shp`). Part 2 (`thermal_network`) later generates `{DH|DC}/layout/edges.shp`.

## Building Selection & Existing Networks

- **Connected-buildings params**: blank `heating-connected-buildings` / `cooling-connected-buildings` selects all buildings in the user layout (if user-defined and both blank) or all zone buildings; demand filtering only runs when `consider-only-buildings-with-demand = true` (which must also run in `process_user_defined_network()` before `augment`/`filter` validation).
- **Itemised DH demand**: when filtering DH by demand, follow `itemised-dh-services` via `_DH_DEMAND_COLUMN` in `main.py` (shared by `get_buildings_with_demand` and `filter_dh_services_by_demand`).
- **`existing-network` & `keep-existing-pipes`**: `_load_existing_network_node_paths()` (`main.py`) merges existing DH and DC node files deduplicated on `(building, geometry)` so DH-only buildings survive. With `keep-existing-pipes = true`, `detach_buildings_from_network()` turns removed/extra buildings into `NONE` junctions while keeping pipes; `thermal-network` drops dead-end branches via `cea/technologies/thermal_network/common/geometry.py::remove_idle_branches` (see `../thermal_network/common/AGENTS.md`).
- **Existing DH plant reconciliation**: when reusing an existing DH network, reconcile copied plant node types with current `itemised-dh-services` (`auto_create_plant_nodes` in `main.py`) before saving `DH/layout/nodes.shp`.

## User-Defined Modes (`cea/optimization_new/user_network_loader.py`)

User disk files (`edges-shp-path`, `nodes-shp-path`, `network-geojson-path`) are never modified.
- **`augment` (`augment_user_network_with_buildings`)**: prepares streets (`prepare_street_network` + `repair_connectivity` with *all* terminals including plants) and never splits or merges user edges (`_merge_augmented_network` matches user edges by exact endpoints and preserves pipe names across phases). Connect new terminals to streets only (`create_terminals`), pass user nodes as `fixed_nodes` to `calc_steiner_spanning_tree`, split streets at user nodes (`split_streets_at_points`), and route user edges at `weight=0.0` without removing underlying streets.
- **`filter` (`filter_network_to_buildings`)**: removes excluded buildings and incident edges, keeps components anchored by surviving buildings or plants (plants are protected infrastructure, never pruned), and iteratively drops degree-≤1 non-terminal/non-plant stubs via `_prune_dangling_stubs()`. Does not take `connection_candidates`.

## Graph, Geometry & Plant Invariants

- **Steiner & snapping constants**: `SNAP_TOLERANCE = 0.1` m (`cea/constants.py`, fallback when `snap-tolerance` is blank); `connection-candidates` defaults to `2` in `cea/default.config` (`3` in `calc_steiner_spanning_tree`); `SHAPEFILE_TOLERANCE = 6` decimal places. Only Kou uses `connection_candidates > 1`; Mehlhorn always uses greedy nearest.
- **Coordinate normalisation**: always call `normalize_geometry` / `normalize_coords` / `normalize_gdf_geometries(..., SHAPEFILE_TOLERANCE)` immediately after `interpolate()`, `substring()`, or combining networks.
- **Orphan street merging (`graph_utils.py::_merge_orphan_nodes_to_nearest`)**: `repair_connectivity()` passes `merge_threshold=50.0` (no default on `_merge_orphan_nodes_to_nearest(G, terminal_nodes, merge_threshold)`). Explicitly **skips** any component containing terminals (`len(component_terminals) > 0`) so terminal disconnections surface in diagnostics; prefers non-terminal bridge points and falls back to terminals only if no non-terminal pair exists.
- **Terminal lookups**: use `graph.graph['building_terminals']` rather than coordinate distance search. Note `calc_connectivity_network_with_geometry(..., snap_tolerance=SNAP_TOLERANCE)` also sets `graph.graph['original_junctions']`.
- **Plant & node creation (`plant_node_operations.py`)**: plants must be separate `type='PLANT*'` (`building='NONE'`) nodes created via `add_plant_close_to_anchor()`, never converted from `CONSUMER` nodes. Always name new nodes with `get_next_node_name(nodes_gdf)`, never `len()`/`count()`.

## Related Files

- `main.py` — entry point, `_load_existing_network_node_paths`, `_DH_DEMAND_COLUMN`, `auto_create_plant_nodes`
- `connectivity_potential.py` — `prepare_street_network`, `repair_connectivity`, `create_terminals`, `calc_connectivity_network_with_geometry`
- `graph_utils.py` — `gdf_to_nx`, `nx_to_gdf`, `_merge_orphan_nodes_to_nearest`, `normalize_*`
- `plant_node_operations.py` — `add_plant_close_to_anchor`, `get_next_node_name`
- `steiner_spanning_tree.py` — `calc_steiner_spanning_tree`
- `cea/optimization_new/user_network_loader.py` — `augment_user_network_with_buildings`, `filter_network_to_buildings`
- `cea/tests/test_network_layout_integration.py` — integration coverage
