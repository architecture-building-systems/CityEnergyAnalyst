# Special Visualisation Modules

## Sankey Scaling (`sankey_scale.py`)

- Never hand-set a Sankey figure's `height`; call `sankey_scale.scale_figures(figures, unit_label)` so equal flows draw at equal pixel width across a batch.
- Plotly's flow scale depends on node padding and per-column node counts, not just total flow. `scale_figures` solves the height exactly (250 px minimum wins over 750 px maximum for the plot tool) and records `layout.meta.sankey_scale`, which the GUI canvas (`sankeyScale.js` in `CityEnergyAnalyst-GUI`) mirrors without a minimum — keep both in sync.

## Pathway Emission Timeline (`pathway_emission_timeline.py`)

- **Entry points**: `create_pathway_emission_timeline_plot(config)` and `main(config)` under section `plots-pathway-emission-timeline`.
- **Bypass `plot_input_processor` / `result_summary`**: never route pathway plots through summary export files; reuse `EmissionTimelinePlot` styling via `_TimelineConfigAdapter`.
- **Aggregation source**: prefer `_aggregate_building_pathway_timelines(locator, pathway_name, selected_buildings)` from per-building CSVs; fall back to district timeline only for full-district views when per-building files are absent.
- **Period bounds & `cutoff_year`**: `_resolve_period_bounds(context)` treats `(0, 0)` as no filter. `_apply_cutoff_year(timeline_df, cutoff_year)` validates that data exists at/after `cutoff_year` *without* dropping pre-cutoff rows — zeroing pre-cutoff cumulative values happens via `period_start` from `_resolve_effective_year_bounds(context, cutoff_year)` so multi-pathway x-axes stay aligned.

## Related Files

- `emission_timeline.py` — shared timeline figure rendering (`EmissionTimelinePlot`)
- `../../datamanagement/district_pathways/pathway_emissions_timeline.py` — pathway timeline CSV generation
