# District Pathways

## Core Invariants

- **Stock vs manual/mixed years**: pathway YAML stores explicit user edits only (`modifications`, `building_events`). Never persist a `manual_state` flag in YAML — derive stock years via `DistrictEvolutionPathway.get_effective_construction_years()` and `required_state_years()`.
- **Log-only timeline edits**: timeline edits (`building_events`, templates, YAML) update the pathway log only and never materialise `state_{year}` folders until bake/simulate runs.
- **Edit-on-save for new/stock years**: creating or editing a stock-only year without saving an edit raises `YearRequiresEditError` / `StockYearRequiresEditError`.
- **`clear_state` contract**: `clear_state(config, pathway_name, year, *, delete_inputs, delete_outputs)` handles deletion asymmetrically — `delete_outputs` alone removes outputs while keeping the baked state; `delete_inputs` always removes the whole `state_{year}` folder (including outputs) plus manual log content (stock-only years keep their timeline slot) and emits `action="cleared_state"`.
- **Domain-neutral config/job naming**: keep CEA-side script/config names neutral (e.g. `pathway-state-edit`, `Save YAML`).

## `state_status/` Phase Semantics (`pathway_status.py`)

- **Freshness tracking**: `collect_state_phase_status` evaluates freshness via semantic `source_log_hash` (never content-hashing `inputs/` folders) and requires `outputs/` to exist for the `simulated` phase (since cleanup can wipe outputs for a failed re-run).
- **Guard missing folders**: `record_baked_state` refuses to stamp without `inputs/`; `record_simulated_state` refuses without `outputs/`.
- **Trust the phase — with `custom` caveat**: for regular `simulated` states, trust `collect_state_phase_status` instead of re-checking disk. For `custom` states (`primary_phase == "custom"` does not guarantee outputs exist or post-date `custom_at`), check `state_has_results()` for pathway-wide result views.

## Module Map & Public Facade

- `pathway_timeline.py` — public service facade (`get_pathway_overview`, `get_pathway_timeline`, `create_pathway_year`, `delete_pathway`, `clear_state`, `update_year_building_events`, `apply_templates_to_year`, `validate_baked_state`, `validate_all_baked_states`).
- `pathway_*_job.py` — sibling job wrapper modules (e.g. `pathway_validate_all_states_job.py`, `pathway_delete_pathway_job.py`, `pathway_save_yaml_job.py`), each exposing `main(config)`.
- `job_output.py` — `print_pathway_action_output` (formats mutation payloads for native job logs).
- `pathway_state.py` — `DistrictEvolutionPathway` (`required_state_years`, `get_combined_building_events`, `get_active_buildings_by_year`), bake/simulate helpers.
- `pathway_summary.py` — `build_pathway_year_row(*, pathway, year, issues)` (keyword-only) and YAML preview helpers.
- `pathway_validation.py` — `validate_pathway_log_data(*, config, pathway_name, log_data)` (keyword-only) and log/schema helpers.
- `pathway_status.py` — `state_status/` sidecar records, `collect_state_phase_status`, `state_has_results`.
- `pathway_integrity.py` — comprehensive baked-state validation.
- `state_simulation/` — state simulation runner helpers.
- `pathway_emissions_timeline.py` — pathway-level emission timeline CSV aggregation.
