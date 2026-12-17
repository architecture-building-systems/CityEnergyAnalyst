# CEA Database Structure

Database regions live under `cea/databases/<region>/` (`CH`, `SG`, `DE`). Only `CH` ships `COMPONENTS/MATERIALS/MATERIALS.csv`. `cea/schemas.yml` is the schema authority.

## Key Relationships

- **`ASSEMBLIES/SUPPLY/SUPPLY_{HEATING,HOTWATER,COOLING}.csv`**: stores component references (`primary_components`, `secondary_components`, `tertiary_components`) and `scale` — no efficiency or cost columns.
- **`COMPONENTS/CONVERSION/*.csv`**: stores equipment efficiencies, lifetimes (`LT_yr`), and capacity-dependent cost curve parameters (`a`, `b`, `c`, `d`, `e`). Check assembly references before renaming or removing component codes.
- **`ASSEMBLIES/SUPPLY/SUPPLY_ELECTRICITY.csv`**: maps `feedstock` to `COMPONENTS/FEEDSTOCKS/FEEDSTOCKS_LIBRARY/*.csv` (hourly `GHG_kgCO2MJ` and buy/sell prices such as `GRID.csv`).

## Sign Conventions

**Biogenic carbon is negative everywhere.** Stored carbon reduces the CO2 balance, so it is negative in `COMPONENTS/MATERIALS/MATERIALS.csv` (`biogenic_carbon_in_product`, enforced by `max: 0.0`) and negative in envelope assemblies derived from it (`GHG_biogenic_*_kgCO2m2`). This is the opposite sign to KBOB, which publishes a positive magnitude.

Consumers must pass the value through without negating it. A compensating negation turns storage into emission silently; `cea/tests/test_biogenic_sign_convention.py` fails if one is reintroduced.

**Embodied carbon is split by phase.** `GHG_*_kgCO2m2` in envelope assemblies is the whole lifecycle; `GHG_production_*_kgCO2m2` and `GHG_demolition_*_kgCO2m2` split it and are derived from material layers, so they are absent for databases without `MATERIALS.csv`, for direct-property rows, and for windows. Read them via `cea.datamanagement.database.envelope_lookup.envelope_emission_intensities`, which decides per row — one file routinely holds both kinds, so testing whether the *column* exists gives `NaN` for unsplit rows.

The demolition term derives from `MATERIALS.csv`'s `GHG_emission_disposal` (KBOB *Entsorgung*, as `disposal_method` confirms). It represents EN 15978 **C2–C4** (transport to disposal plus incineration, landfill, or recycling processing) and excludes C1 deconstruction. Read `demolition` as "end of life". See `docs/developer/lca-standard-coverage.md` for full EN 15978 coverage.

## Related Files

- `cea/schemas.yml` — Database schema definitions
- `cea/datamanagement/database/envelope_lookup.py` — `envelope_emission_intensities` per-row split reader
- `cea/demand/building_properties/building_supply_systems.py` — `ASSEMBLIES/SUPPLY` usage
- `cea/analysis/costs/main.py` — `COMPONENTS/CONVERSION` cost curve calculations
- `cea/tests/test_biogenic_sign_convention.py` — Guard against sign negation
