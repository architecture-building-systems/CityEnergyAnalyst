# Quick Reference Guide

This page provides a complete overview of all 48 features available in the CEA-4 App dashboard.

---

## Import & Export

| Feature | Description | Key Use |
|---------|-------------|---------|
| **Export to Rhino/Grasshopper** | Export CEA files to Rhino/Grasshopper-ready format | Share geometry and results with Rhino/GH workflows |
| **Import from Rhino/Grasshopper** | Import Rhino/Grasshopper-generated files into CEA | Bring externally designed geometry into CEA |
| **Export Results to .csv (Summary & Analytics)** | Generate CSV files with CEA results summary and analytics | Create custom reports and perform external analysis |

---

## Solar Radiation Analysis

| Feature | Description | Key Use |
|---------|-------------|---------|
| **Building Solar Radiation using DAYSIM** | Perform solar radiation analysis using DAYSIM | Accurate solar radiation for renewable energy assessment |
| **Building Solar Radiation using CRAX** [BETA] | Perform solar radiation analysis using CRAX model | Faster solar analysis for dense urban environments (experimental) |

---

## Renewable Energy Potential Assessment

| Feature | Description | Key Use |
|---------|-------------|---------|
| **Photovoltaic (PV) Panels** | Calculate PV electricity yields from solar panels | Assess rooftop and facade solar electricity potential |
| **Photovoltaic-Thermal (PVT) Panels** | Calculate PVT electricity and heat yields from hybrid panels | Evaluate combined electricity and heat generation |
| **Solar Collectors (SC)** | Calculate heat yields from solar collectors | Assess solar thermal heating potential |
| **Shallow Geothermal Potential** | Calculate heat extracted from shallow geothermal probes | Evaluate ground-source heat pump potential (up to 50m depth) |
| **Water Body Potential** | Calculate heat extracted from water bodies | Assess lake/reservoir heat extraction potential |
| **Sewage Heat Potential** | Calculate heat extracted from sewage heat exchangers | Evaluate wastewater heat recovery potential |

---

## Energy Demand Forecasting

| Feature | Description | Key Use |
|---------|-------------|---------|
| **Energy Demand Part 1: Building Occupancy** | Estimate building occupancy profiles using CEA models | Generate hourly occupancy patterns for demand calculation |
| **Energy Demand Part 2: Load Modelling** | Forecast energy demand of buildings using CEA models | Calculate hourly heating, cooling, electricity, and DHW demand |

---

## Thermal Network Design

| Feature | Description | Key Use |
|---------|-------------|---------|
| **Thermal Network Part 1: Layout** | Create thermal network piping layout using minimum spanning tree | Generate district heating/cooling network layout |
| **Thermal Network Part 2a: Flow & Sizing, Single-Phase** | Solve thermal hydraulic network flow and sizing | Size pipes and calculate pressure drops for networks |
| **Thermal Network Part 2b: Flow & Sizing, Multiple-Phase** | Size pipes across a sequence of phased networks | Plan phased rollout or decommissioning of a network |

---

## Life Cycle Analysis (LCA)

All four LCA features use a shared **what-if scenario** (a named supply configuration). **Run "LCA Part 1: Energy by Carrier" first** — its `configuration.json` is the prerequisite for the other three.

| Feature | Description | Key Use |
|---------|-------------|---------|
| **LCA Part 1: Energy by Carrier** | Calculate hourly and annual final energy by carrier for buildings and district plants under a what-if supply configuration | Quantify GRID, NG, DH, DC, OIL, COAL, WOOD, SOLAR, PV consumption; includes SC/PVT-primary DHW tank dispatch |
| **LCA Part 2a: GHG Emissions** | Calculate embodied + operational + biogenic + demolition emissions, with optional grid-decarbonisation trajectory | Assess lifecycle carbon footprint, year-by-year emission timeline, solar offsets |
| **LCA Part 2b: Costs** | Calculate CAPEX, OPEX, and total annualised cost (TAC) per building, plant, and component | Estimate capital and operational costs at building, component, and plant level |
| **LCA Part 2c: Heat Rejection** | Calculate anthropogenic waste heat rejected to the environment by buildings and district plants | Urban heat island assessment, heat-recovery scoping, map-layer visualisation |

---

## Energy Supply System Optimisation

| Feature | Description | Key Use |
|---------|-------------|---------|
| **Supply System Optimisation: Building-Scale** | Optimise decentralised energy supply systems *(CLI only)* | Find optimal building-level energy system configurations |
| **District Supply System Optimisation** | Optimise centralised energy supply systems | Find optimal district-level energy system configurations |

---

## Data Management

| Feature | Description | Key Use |
|---------|-------------|---------|
| **Database Helper** | Load CEA Database into current scenario | Import standard databases for building properties and systems |
| **Archetypes Mapper** | Populate building properties using archetypal database | Automatically assign building properties based on archetypes |
| **Weather Helper** | Fetch weather data from third-party sources or morph to future climate scenarios | Download .epw weather files or create future climate scenarios |
| **Surroundings Helper** | Query surrounding building geometry from Overture Maps or OpenStreetMap | Automatically fetch surrounding buildings for shading analysis |
| **Terrain Helper** | Fetch topography data from third-party sources | Download .tif terrain elevation data |
| **Streets Helper** | Query streets geometry from OpenStreetMap | Automatically fetch street networks for district analysis |
| **Trees Helper** | Import tree geometries into scenario | Add trees for shading and microclimate analysis |

---

## Utilities

| Feature | Description | Key Use |
|---------|-------------|---------|
| **CEA-4 Format Helper** | Verify and migrate inputs to CEA-4 format | Check data format compatibility and migrate from CEA-3 |
| **Generate Samples for Sensitivity Analysis (SA)** | Generate samples for sensitivity analysis using Sobol method | Create parameter samples for uncertainty analysis |
| **Batch Process Workflow** | *(Temporarily suspended from dashboard; available via CLI)* | — |
| **.dbf to .csv to .dbf** | Convert files between DBF and CSV formats | Edit .dbf files in Excel/CSV format |
| **.shp to .csv to .shp** | Convert files between shapefile and CSV formats | Edit shapefile attributes in Excel/CSV format |
| **Rename Building** | Facilitate renaming buildings in scenario | Change building IDs across all scenario files |

---

## Visualisation

| Feature | Description | Key Use |
|---------|-------------|---------|
| **Plot - Building Energy Demand** | Plot bar chart of building energy demand results | Visualise heating, cooling, electricity demand by building |
| **Plot - Lifecycle Emissions** | Plot bar chart of building lifecycle emissions | Visualise total embodied and operational emissions |
| **Plot - Emission Timeline** | Visualise how emissions evolve over time | Track cumulative emissions across different sources over time |
| **Plot - Operational Emissions** | Plot bar chart of building operational emissions | Visualise emissions from energy system operation |
| **Plot - Solar Technology** | Plot bar chart of solar energy technologies' yields | Visualise PV, PVT, and solar collector potential |
| **Plot - Building Comfort Chart** | Plot comfort and discomfort hours for buildings | Visualise thermal comfort analysis results |
| **Plot - Pareto Front** | Plot Pareto front for optimisation results | Visualise trade-offs between cost, emissions, and energy |

---

## District Evolution Pathways

Model how a district changes over time. See [District Evolution Pathways](11-district-pathways.md).

| Feature | Description | Key Use |
|---------|-------------|---------|
| **Create District Evolution Pathway** | Create a new pathway under the active scenario | Start a phasing or retrofit study |
| **Create Building Events** | Record constructions and demolitions for a year | Specific, named changes to the stock |
| **Define Intervention Template** | Define a reusable bundle of modifications | Programme-level changes across many buildings |
| **Apply Intervention Templates to Year** | Apply a template to one year | Roll a programme out in a chosen year |
| **Bake Pathway States** | Materialise `state_{year}` scenario folders | Required before anything can be simulated |
| **Simulate Pathway** | Run simulations across every state | Results per year rather than per scenario |
| **Validate State** / **Validate All States** | Check baked states against the definition | Detect states that drifted after edits |
| **Clear State** | Remove one year's inputs and/or outputs | Re-run a single year |
| **Delete Pathway** | Remove a whole pathway and its states | Discard a trajectory |

---

## Canvas Builder

Side-by-side comparison workspace. See [Canvas Builder](12-canvas-builder.md).

| Capability | Description | Key Use |
|---------|-------------|---------|
| **Inter-scenario mode** | Columns are sibling scenarios | Compare design alternatives |
| **Inter-what-if mode** | Columns are what-if variants | Compare supply options |
| **Pathway modes** | Columns are state years, or whole pathways | Read a trajectory over time |
| **KPI cards** | Headline numbers across nine domains | Scan results without opening plots |
| **Plot / map / text cards** | Drawn per column on a free-form grid | Assemble a comparison page |
| **Y-axis alignment** | One shared scale across columns | Compare magnitudes fairly |

---

## Common Workflows

### Basic Building Energy Analysis

**Initial Setup** (Steps 1-5 are typically automated by the Create New Scenario Wizard in CEA-4 App):
1. **Create New Scenario** using CEA-4 App wizard (automatically runs steps 2-5)
2. **Weather Helper** → Fetch weather data (automatic)
3. **Surroundings Helper** → Fetch surrounding buildings (automatic)
4. **Terrain Helper** → Fetch terrain data (automatic)
5. **Database Helper** → Load CEA database (automatic)
6. **Archetypes Mapper** → Assign building properties (automatic on first run)

**Analysis Workflow** (Manual steps):
7. **Building Solar Radiation** → Calculate solar radiation
8. **Energy Demand Part 1** → Calculate occupancy
9. **Energy Demand Part 2** → Calculate energy demand
10. **Plot - Building Energy Demand** → Visualise results

⚠️ **Important**: Remember to re-run **Archetypes Mapper** every time you manually edit input files (zone.shp, building properties, etc.)

### Renewable Energy Assessment
1. Complete Basic Building Energy Analysis (steps 1-10 above)
2. **Photovoltaic Panels** → Calculate PV potential
3. **Solar Collectors** → Calculate solar thermal potential
4. **Shallow Geothermal Potential** → Calculate geothermal potential
5. **Plot - Solar Technology** → Visualise renewable potential

### District Energy System Design
1. Complete Basic Building Energy Analysis (use Create New Scenario Wizard, then run steps 7-10)
2. **Streets Helper** → Fetch street network (may be automatic in wizard)
3. **Thermal Network Part 1** → Generate network layout
4. **Thermal Network Part 2** → Size network pipes
5. **District Supply System Optimisation** → Optimise system
6. **LCA Part 1: Energy by Carrier** → Carrier consumption per what-if scenario *(prerequisite for steps 7-9)*
7. **LCA Part 2a: GHG Emissions** → Calculate lifecycle emissions
8. **LCA Part 2b: Costs** → Calculate system costs
9. **LCA Part 2c: Heat Rejection** → Calculate anthropogenic waste heat
10. **Plot - Pareto Front** → Visualise optimisation results

### Climate Impact Assessment
1. Complete Basic Building Energy Analysis (use Create New Scenario Wizard, then run steps 7-10)
2. **LCA Part 1: Energy by Carrier** → Define what-if supply scenario and compute carrier consumption *(prerequisite)*
3. **LCA Part 2a: GHG Emissions** → Calculate lifecycle emissions (optionally with grid-decarbonisation trajectory)
4. **LCA Part 2c: Heat Rejection** → Quantify anthropogenic waste heat for the same what-if
5. **Plot - Lifecycle Emissions** → Visualise total emissions
6. **Plot - Operational Emissions** → Visualise operational emissions
7. **Plot - Emission Timeline** → Track emissions over time

---

## Feature Dependencies

Most CEA-4 features have dependencies on other features. Here are the key dependency chains:

1. **Solar-dependent features** require:
   - Building Solar Radiation (DAYSIM or CRAX)

2. **Demand-dependent features** require:
   - Energy Demand Part 1 (Occupancy)
   - Energy Demand Part 2 (Load Modelling)

3. **Optimisation features** require:
   - Energy Demand Part 2 (Load Modelling)

4. **Network features** require:
   - Energy Demand Part 2 (Load Modelling)
   - Streets Helper (for network layout)

5. **LCA features** (Parts 2a, 2b, 2c) require:
   - **LCA Part 1: Energy by Carrier** — produces `configuration.json` and per-entity carrier flows
   - LCA Part 1 itself requires Energy Demand Part 2 (Load Modelling)

---

## Data Preparation Checklist

Before running any analysis, ensure you have:

- [ ] **Zone geometry** - Building footprints with height information
- [ ] **Weather file** - .epw weather data (use Weather Helper if needed)
- [ ] **Surroundings** - Surrounding buildings for shading (use Surroundings Helper)
- [ ] **Terrain** - Elevation data .tif file (use Terrain Helper)
- [ ] **Building properties** - Use Archetypes Mapper or manual entry
- [ ] **Database files** - Use Database Helper to load standard databases
- [ ] **CEA-4 format verification** - Use CEA-4 Format Helper to verify/migrate data

---

## Getting Started Tips

1. **Use Create New Scenario Wizard**: The CEA-4 App wizard automates initial data setup (weather, surroundings, terrain, databases, archetypes)
2. **Re-run Archetypes Mapper after edits**: Always run Archetypes Mapper again if you manually edit input files
3. **Start small**: Test workflows on a single building before scaling to entire districts
4. **Follow the sequence**: Respect feature dependencies (e.g., run solar before PV)
5. **Check inputs first**: Use CEA-4 Format Helper to verify data quality
6. **Visualise often**: Use plotting features to verify results at each step
7. **Save scenarios**: Create separate scenarios for different design alternatives

---

## Where to Find More Information

For detailed information about each feature, refer to the category-specific guides:

- [Import & Export](01-import-export.md)
- [Solar Radiation Analysis](02-solar-radiation.md)
- [Renewable Energy Potential Assessment](03-renewable-energy.md)
- [Energy Demand Forecasting](04-demand-forecasting.md)
- [Thermal Network Design](05-thermal-network.md)
- [Life Cycle Analysis (LCA)](06-0-life-cycle-analysis.md)
- [Energy Supply System Optimisation](07-supply-optimisation.md)
- [Data Management](08-data-management.md)
- [Utilities](09-utilities.md)
- [Visualisation](10-visualisation.md)
- [District Evolution Pathways](11-district-pathways.md)
- [Canvas Builder](12-canvas-builder.md)

---

[← Back to Index](index.md)