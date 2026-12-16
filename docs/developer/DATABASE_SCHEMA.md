# CEA Database Schema Relationships

These diagrams show the detailed structure and relationships between CEA database files.

## Zone + Database → Building Properties

Where the [foreign-key diagram below](#database-internal-relationships-foreign-keys) shows
relationships *inside* the database, this first one shows how a
building picks up its properties in the first place, as done by
[`archetypes_mapper.py`](../../cea/datamanagement/archetypes_mapper.py). Each building in
`zone.shp` carries a `const_type` (construction standard) and up to three `use_type`s (with
occupancy shares, for mixed-use buildings). Those two keys are merged against two archetype
tables, and each table feeds several different output files — this is the "construction standard
affects HVAC" / "use type affects indoor comfort" relationship:

```mermaid
flowchart TD
    subgraph Legend["Legend"]
        direction LR
        L1["direct lookup"] -->|"merge, no computation"| L2["·"]
        L3["computed value"] -.->|"weighted avg / blended"| L4["·"]
    end

    subgraph ZoneInput["🗺️ zone.shp — one row per building"]
        ConstType["const_type<br/>(construction standard)"]
        UseTypes["use_type1 / use_type2 / use_type3<br/>+ occupancy shares"]
    end

    subgraph DBArchetypes["📚 technology/archetypes database"]
        CT["CONSTRUCTION_TYPES.csv<br/>keyed by const_type"]
        UT["USE_TYPES.csv<br/>keyed by use_type"]
    end

    ConstType -->|"merge on const_type"| CT
    UseTypes -.->|"get_occupant_densities_from_archetypes:<br/>look up density per use, then weight"| UT

    subgraph BuildingProps["🏢 building-properties outputs"]
        Arch["architecture — LOOKUP<br/>Hs, Ns, Es, wwr_*, envelope type codes"]
        Hvac["air_conditioning_systems — LOOKUP<br/>hvac_type_hs/cs/dhw/ctrl/vent,<br/>operating hours"]
        Supply["supply_systems — LOOKUP<br/>supply_type_hs/cs/dhw/el"]
        Comfort["indoor_comfort — COMPUTED<br/>Tcs_set/Ths_set, setbacks,<br/>RH bounds, Ve_lsp"]
        Internal["internal_loads — COMPUTED<br/>occupant density, Ea/El/Ed,<br/>DHW &amp; process loads"]
        Sched["schedules/&lt;building&gt;.csv — COMPUTED<br/>hourly occupancy/appliance/<br/>lighting/DHW profile"]
    end

    CT -->|"merge only:<br/>type_wall, type_roof, type_win, wwr_*"| Arch
    CT -->|"merge only:<br/>hvac_type_hs, hvac_type_cs, ..."| Hvac
    CT -->|"merge only:<br/>supply_type_hs, supply_type_cs, ..."| Supply
    UT -.->|"calculate_average_multiuse:<br/>occupant-density-weighted avg<br/>across use_type1/2/3"| Comfort
    UT -.->|"calculate_average_multiuse:<br/>occupant-density-weighted avg<br/>across use_type1/2/3"| Internal
    UT -.->|"calc_mixed_schedule:<br/>per-use profiles blended<br/>by occupancy share"| Sched

    classDef zone fill:#fff3e0,stroke:#e65100,stroke-width:2px,color:#1a1a1a
    classDef db fill:#e1f5fe,stroke:#01579b,stroke-width:2px,color:#1a1a1a
    classDef lookupOut fill:#e8f5e8,stroke:#1b5e20,stroke-width:2px,color:#1a1a1a
    classDef computedOut fill:#f3e5f5,stroke:#4a148c,stroke-width:2px,color:#1a1a1a
    classDef legend fill:none,stroke:none

    class ConstType,UseTypes zone
    class CT,UT db
    class Arch,Hvac,Supply lookupOut
    class Comfort,Internal,Sched computedOut
    class L1,L2,L3,L4 legend
```

- **Direct lookup** (solid arrows, green): `architecture`, `air_conditioning_systems`, and
  `supply_systems` are a plain merge of `CONSTRUCTION_TYPES.csv` onto `const_type` — the value in
  the output file is exactly the value in the database row, no math involved. (`archetypes_mapper.py`
  does define a `correct_archetype_areas` helper that would average architecture fields across
  uses, but nothing currently calls it — architecture stays a pure lookup even for mixed-use
  buildings.)
- **Computed** (dashed arrows, purple): `indoor_comfort`, `internal_loads`, and `schedules` all go
  through an occupant-density-weighted average across a building's `use_type1/2/3` shares
  (`calculate_average_multiuse` for comfort/internal loads, `calc_mixed_schedule` for schedules).
  For a single-use building the "average" reduces to a single lookup value, but the code path — and
  therefore how a database edit propagates — is a computation, not a merge.
- One `const_type` drives three lookup outputs at once; one dominant `use_type` (plus its
  co-occupants) drives three computed outputs — changing a construction standard's HVAC columns
  never touches architecture or supply, and vice versa.
- The exact output columns per table are the module constants `INDOOR_COMFORT_FIELDS` and
  `INTERNAL_LOADS_FIELDS` in `archetypes_mapper.py` — kept as constants specifically so other
  code (e.g. `archetype_lock.py`) can hash the same column set without a second copy that could
  drift.

## Database-Internal Relationships (Foreign Keys)

```mermaid
graph TD
    %% Building Assignment Layer
    subgraph BuildingLayer["🏢 Building Assignment"]
        Building[Building] 
        ConstructionType["Construction Type<br/>STANDARD1-6"]
        UseType["Use Type<br/>OFFICE, HOTEL, etc."]
    end
    
    %% ARCHETYPES Layer
    subgraph ArchetypeLayer["📋 ARCHETYPES Layer"]
        CT["<table><tr><th colspan='2'>CONSTRUCTION_TYPES.csv</th></tr><tr><td><b>const_type</b></td><td><b>PK</b></td></tr><tr><td>year_start</td><td>Data</td></tr><tr><td>year_end</td><td>Data</td></tr><tr><td><i>type_wall</i></td><td><i>FK → ENVELOPE_WALL.code</i></td></tr><tr><td><i>type_roof</i></td><td><i>FK → ENVELOPE_ROOF.code</i></td></tr><tr><td><i>type_win</i></td><td><i>FK → ENVELOPE_WINDOW.code</i></td></tr><tr><td><i>hvac_type_hs</i></td><td><i>FK → HVAC_HEATING.code</i></td></tr><tr><td><i>hvac_type_cs</i></td><td><i>FK → HVAC_COOLING.code</i></td></tr><tr><td><i>hvac_type_ctrl</i></td><td><i>FK → HVAC_CONTROLLER.code</i></td></tr><tr><td><i>supply_type_hs</i></td><td><i>FK → SUPPLY_HEATING.code</i></td></tr><tr><td><i>supply_type_cs</i></td><td><i>FK → SUPPLY_COOLING.code</i></td></tr><tr><td><i>supply_type_dhw</i></td><td><i>FK → SUPPLY_HOTWATER.code</i></td></tr><tr><td><i>supply_type_el</i></td><td><i>FK → SUPPLY_ELECTRICITY.code</i></td></tr></table>"]
        UT["<table><tr><th colspan='2'>USE_TYPES.csv</th></tr><tr><td><b>use_type</b></td><td><b>PK</b></td></tr><tr><td>Tcs_set_C</td><td>Data</td></tr><tr><td>Ths_set_C</td><td>Data</td></tr><tr><td>Occ_m2p</td><td>Data</td></tr><tr><td>Qs_Wp</td><td>Data</td></tr><tr><td>El_Wm2</td><td>Data</td></tr><tr><td>Vww_ldp</td><td>Data</td></tr><tr><td>Vw_ldp</td><td>Data</td></tr></table>"]
    end
    
    %% ASSEMBLIES Layer
    subgraph AssemblyLayer["🔧 ASSEMBLIES Layer"]
        subgraph EnvelopeGroup["Envelope Systems"]
            EW["<table><tr><th colspan='2'>ENVELOPE_WALL.csv</th></tr><tr><td><b>code</b></td><td><b>PK</b></td></tr><tr><td>material_name_1..3</td><td>Data</td></tr><tr><td>thickness_1..3_m</td><td>Data</td></tr><tr><td>a_wall</td><td>Data</td></tr><tr><td>e_wall</td><td>Data</td></tr><tr><td>r_wall</td><td>Data</td></tr><tr><td>Service_Life_wall</td><td>Data</td></tr></table>"]
            ER["<table><tr><th colspan='2'>ENVELOPE_ROOF.csv</th></tr><tr><td><b>code</b></td><td><b>PK</b></td></tr><tr><td>material_name_1..3</td><td>Data</td></tr><tr><td>thickness_1..3_m</td><td>Data</td></tr><tr><td>a_roof</td><td>Data</td></tr><tr><td>e_roof</td><td>Data</td></tr><tr><td>r_roof</td><td>Data</td></tr></table>"]
            EWin["<table><tr><th colspan='2'>ENVELOPE_WINDOW.csv</th></tr><tr><td><b>code</b></td><td><b>PK</b></td></tr><tr><td>U_win</td><td>Data</td></tr><tr><td>G_win</td><td>Data</td></tr><tr><td>e_win</td><td>Data</td></tr><tr><td>F_F</td><td>Data</td></tr><tr><td>GHG_win_kgCO2m2</td><td>Data</td></tr></table>"]
        end
        
        subgraph HVACGroup["HVAC Systems"]
            HH["<table><tr><th colspan='2'>HVAC_HEATING.csv</th></tr><tr><td><b>code</b></td><td><b>PK</b></td></tr><tr><td>class_hs</td><td>Data</td></tr><tr><td>convection_hs</td><td>Data</td></tr><tr><td>Qhsmax_Wm2</td><td>Data</td></tr><tr><td>Tshs0_shu_C</td><td>Data</td></tr></table>"]
            HC["<table><tr><th colspan='2'>HVAC_COOLING.csv</th></tr><tr><td><b>code</b></td><td><b>PK</b></td></tr><tr><td>class_cs</td><td>Data</td></tr><tr><td>convection_cs</td><td>Data</td></tr><tr><td>Qcsmax_Wm2</td><td>Data</td></tr><tr><td>Tscs0_scu_C</td><td>Data</td></tr></table>"]
            HCtrl["<table><tr><th colspan='2'>HVAC_CONTROLLER.csv</th></tr><tr><td><b>code</b></td><td><b>PK</b></td></tr><tr><td>dT_Qhs</td><td>Data</td></tr><tr><td>dT_Qcs</td><td>Data</td></tr></table>"]
        end
        
        subgraph SupplyGroup["Supply Systems"]
            SH["<table><tr><th colspan='2'>SUPPLY_HEATING.csv</th></tr><tr><td><b>code</b></td><td><b>PK</b></td></tr><tr><td><i>primary_components</i></td><td><i>FK → component code</i></td></tr><tr><td><i>secondary_components</i></td><td><i>FK → component code</i></td></tr><tr><td><i>tertiary_components</i></td><td><i>FK → component code</i></td></tr><tr><td>scale</td><td>Data</td></tr></table>"]
            SC["<table><tr><th colspan='2'>SUPPLY_COOLING.csv</th></tr><tr><td><b>code</b></td><td><b>PK</b></td></tr><tr><td><i>primary_components</i></td><td><i>FK → component code</i></td></tr><tr><td><i>secondary_components</i></td><td><i>FK → component code</i></td></tr><tr><td><i>tertiary_components</i></td><td><i>FK → component code</i></td></tr><tr><td>scale</td><td>Data</td></tr></table>"]
            SDHW["<table><tr><th colspan='2'>SUPPLY_HOTWATER.csv</th></tr><tr><td><b>code</b></td><td><b>PK</b></td></tr><tr><td><i>primary_components</i></td><td><i>FK → component code</i></td></tr><tr><td><i>secondary_components</i></td><td><i>FK → component code</i></td></tr><tr><td><i>tertiary_components</i></td><td><i>FK → component code</i></td></tr><tr><td>scale</td><td>Data</td></tr></table>"]
            SE["<table><tr><th colspan='2'>SUPPLY_ELECTRICITY.csv</th></tr><tr><td><b>code</b></td><td><b>PK</b></td></tr><tr><td><i>feedstock</i></td><td><i>FK → FEEDSTOCKS_LIBRARY</i></td></tr><tr><td>scale</td><td>Data</td></tr><tr><td>efficiency</td><td>Data</td></tr></table>"]
        end
    end
    
    %% COMPONENTS Layer
    subgraph ComponentLayer["⚙️ COMPONENTS Layer"]
        subgraph ConversionGroup["Conversion Equipment"]
            Boilers["<table><tr><th colspan='2'>BOILERS.csv</th></tr><tr><td><b>code</b></td><td><b>PK (with cap_min)</b></td></tr><tr><td><i>fuel_code</i></td><td><i>FK → ENERGY_CARRIERS.code</i></td></tr><tr><td>type</td><td>Data</td></tr><tr><td><b>cap_min</b></td><td><b>PK (with code)</b></td></tr><tr><td>cap_max</td><td>Data</td></tr><tr><td>min_eff_rating</td><td>Data</td></tr><tr><td>a..e (cost curve)</td><td>Data</td></tr></table>"]
            HeatPumps["<table><tr><th colspan='2'>HEAT_PUMPS.csv</th></tr><tr><td><b>code</b></td><td><b>PK (with cap_min)</b></td></tr><tr><td>type</td><td>Data</td></tr><tr><td><b>cap_min</b></td><td><b>PK (with code)</b></td></tr><tr><td>cap_max</td><td>Data</td></tr><tr><td>min_eff_rating_seasonal</td><td>Data</td></tr><tr><td>medium_evap_side</td><td>Data</td></tr><tr><td>medium_cond_side</td><td>Data</td></tr></table>"]
            Chillers["<table><tr><th colspan='2'>VAPOR_COMPRESSION_CHILLERS.csv</th></tr><tr><td><b>code</b></td><td><b>PK (with cap_min)</b></td></tr><tr><td>type</td><td>Data</td></tr><tr><td><b>cap_min</b></td><td><b>PK (with code)</b></td></tr><tr><td>cap_max</td><td>Data</td></tr><tr><td>min_eff_rating</td><td>Data</td></tr><tr><td>T_cond_design</td><td>Data</td></tr><tr><td>T_evap_design</td><td>Data</td></tr></table>"]
            CoolingTowers["<table><tr><th colspan='2'>COOLING_TOWERS.csv</th></tr><tr><td><b>code</b></td><td><b>PK (with cap_min)</b></td></tr><tr><td>type</td><td>Data</td></tr><tr><td><b>cap_min</b></td><td><b>PK (with code)</b></td></tr><tr><td>cap_max</td><td>Data</td></tr><tr><td>aux_power</td><td>Data</td></tr></table>"]
        end
        
        subgraph FeedstockGroup["Energy Carriers & Fuels"]
            EC["<table><tr><th colspan='2'>ENERGY_CARRIERS.csv</th></tr><tr><td><b>code</b></td><td><b>PK</b></td></tr><tr><td>type</td><td>Data</td></tr><tr><td>subtype</td><td>Data</td></tr><tr><td>qualifier</td><td>Data</td></tr><tr><td>unit_qual</td><td>Data</td></tr><tr><td>mean_qual</td><td>Data</td></tr><tr><td><i>feedstock_file</i></td><td><i>FK → FEEDSTOCKS_LIBRARY</i></td></tr></table>"]
            FL["<table><tr><th colspan='2'>FEEDSTOCKS_LIBRARY/</th></tr><tr><td><b>filename</b></td><td><b>PK (NATURALGAS.csv, GRID.csv)</b></td></tr><tr><td>hour</td><td>Data</td></tr><tr><td>GHG_kgCO2MJ</td><td>Data</td></tr><tr><td>Opex_var_buy_USD2015kWh</td><td>Data</td></tr><tr><td>Opex_var_sell_USD2015kWh</td><td>Data</td></tr></table>"]
        end
    end
    
    %% SCHEDULES Layer
    subgraph ScheduleLayer["📅 SCHEDULES Layer"]
        Schedules["<table><tr><th colspan='2'>SCHEDULES_LIBRARY/</th></tr><tr><td><b>filename</b></td><td><b>PK (OFFICE.csv, HOTEL.csv)</b></td></tr><tr><td>hour</td><td>Data</td></tr><tr><td>occupancy</td><td>Data</td></tr><tr><td>appliances</td><td>Data</td></tr><tr><td>lighting</td><td>Data</td></tr><tr><td>hot_water</td><td>Data</td></tr><tr><td>heating</td><td>Data</td></tr><tr><td>cooling</td><td>Data</td></tr></table>"]
        MM["<table><tr><th colspan='2'>MONTHLY_MULTIPLIERS.csv</th></tr><tr><td><b>use_type</b></td><td><b>PK</b></td></tr><tr><td>Jan</td><td>Data</td></tr><tr><td>Feb</td><td>Data</td></tr><tr><td>Mar</td><td>Data</td></tr><tr><td>Apr-Dec</td><td>Data</td></tr></table>"]
    end
    
    %% Connections
    Building --> ConstructionType
    Building --> UseType
    ConstructionType --> CT
    UseType --> UT
    
    %% Assembly Connections
    CT -->|type_wall| EW
    CT -->|type_roof| ER
    CT -->|type_win| EWin
    CT -->|hvac_type_hs| HH
    CT -->|hvac_type_cs| HC
    CT -->|hvac_type_ctrl| HCtrl
    CT -->|supply_type_hs| SH
    CT -->|supply_type_cs| SC
    CT -->|supply_type_dhw| SDHW
    CT -->|supply_type_el| SE
    
    %% Component Connections
    SH -->|primary_components| Boilers
    SH -->|primary_components| HeatPumps
    SC -->|primary_components| Chillers
    SC -->|tertiary_components| CoolingTowers
    SDHW -->|primary_components| Boilers
    SDHW -->|primary_components| HeatPumps
    Boilers -->|fuel_code| EC
    EC -->|feedstock_file| FL
    SE -->|feedstock| FL
    
    %% Schedule Connections
    UseType --> Schedules
    Schedules --> MM
    
    %% Styling
    classDef archetype fill:#e1f5fe,stroke:#01579b,stroke-width:2px,color:#1a1a1a
    classDef assembly fill:#f3e5f5,stroke:#4a148c,stroke-width:2px,color:#1a1a1a
    classDef component fill:#e8f5e8,stroke:#1b5e20,stroke-width:2px,color:#1a1a1a
    classDef schedule fill:#fff3e0,stroke:#e65100,stroke-width:2px,color:#1a1a1a
    
    class Building,ConstructionType,UseType,CT,UT archetype
    class EW,ER,EWin,HH,HC,HCtrl,SH,SC,SDHW,SE assembly
    class Boilers,HeatPumps,Chillers,CoolingTowers,EC,FL component
    class Schedules,MM schedule
```

In the tables, **bold** columns are primary keys and *italic* columns are foreign
keys. Conversion components repeat each `code` once per capacity range, so their key is
`(code, cap_min)`, and `primary/secondary/tertiary_components` reference only `code`. Tables
list only a selection of data columns. Some regions' supply assemblies also reference component
tables not drawn here (`SOLAR_COLLECTORS` in DE; `UNITARY_AIR_CONDITIONERS` and
`HEAT_EXCHANGERS` in SG).

## Key Relationships

- **Buildings** are assigned construction types (STANDARD1-6) and use types (OFFICE, HOTEL, etc.)
- **Construction types** reference specific assemblies via foreign keys (type_wall → ENVELOPE_WALL.code)
- **Supply assemblies** reference conversion components (`primary/secondary/tertiary_components`);
  energy carriers are reached through component columns such as `BOILERS.fuel_code`, except
  electricity, whose `feedstock` points straight at the feedstock library
- **Use types** link to operational schedules that define hourly patterns
- **Energy carriers** connect to detailed feedstock libraries with emissions and cost data

## Usage

When working with CEA databases:
1. Start with building assignments to construction and use types
2. Follow foreign key relationships to find specific system configurations
3. Use the `code` fields as primary keys for archetypes and assemblies; conversion components
   are keyed by `(code, cap_min)`, one row per capacity range
4. Reference schedule libraries by filename matching use types