"""
Energy Hub API: a read-only graph of one building's or construction type's supply equipment and
energy flows, with readings from published Demand, Final Energy and thermal-network results.

A saved Final Energy analysis shows its own results. The current building properties show the
Final Energy that CEA calculates from them for the request, so both read the same quantities.

Endpoint:
  GET /energy-hub/?building=&const_type=&whatif_name=&network_name=&phasing_plan=&day=
    Scenario is resolved from X-CEA-* headers. Without ``day`` each meter is the annual total
    of a complete simulation year; with ``day`` each meter carries that day's 24 hourly values.
"""
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict

import cea.inputlocator
from cea.interfaces.dashboard.api.utils import CEAScenario
from cea.interfaces.dashboard.dependencies import CEAConfig

router = APIRouter()


class Meter(BaseModel):
    """A published result column, or a value calculated from published columns."""
    model_config = ConfigDict(extra='forbid')

    unit: Literal['kWh']
    file: str
    column: Optional[str] = None
    description: Optional[str] = None  # The column's description in CEA's schema.
    hour: Optional[int] = None  # First simulation hour of a day's ``values``.
    value: Optional[float] = None
    values: Optional[list[Optional[float]]] = None
    dates: Optional[list[Optional[str]]] = None
    year: Optional[int] = None
    formula: Optional[str] = None
    calculated: bool = False
    source_columns: Optional[list[str]] = None
    label: Optional[str] = None


class Rating(BaseModel):
    """A performance value from the component's database row, with its schema unit."""
    model_config = ConfigDict(extra='forbid')

    column: str
    label: str
    value: float
    format: Literal['percent', 'ratio']
    unit: Optional[str] = None
    description: Optional[str] = None


class Node(BaseModel):
    """Supply (``input``), equipment, junction or delivered service. Equipment also carries
    its assembly and component fields from the scenario database."""
    model_config = ConfigDict(extra='allow')

    id: str
    label: str
    kind: Literal['input', 'equipment', 'junction', 'service']
    carrier: Optional[str] = None
    family: Optional[str] = None
    colour: Optional[str] = None
    table: Optional[str] = None
    component: Optional[str] = None
    role: Optional[str] = None
    supply: Optional[str] = None  # The building's or archetype's supply assembly code for a service.
    supply_description: Optional[str] = None
    ratings: list[Rating] = []
    auto_sized: bool = False
    meter: Optional[Meter] = None
    has_readings: bool = False


class Edge(BaseModel):
    """One line, coloured by what it carries (see ``_FLOWS`` in ``cea.analysis.energy_hub``)."""
    model_config = ConfigDict(extra='forbid')

    source: str
    target: str
    carrier: str
    family: str
    flow_label: str
    colour: str
    meter: Optional[Meter] = None
    has_readings: bool = False


class Ventilation(BaseModel):
    model_config = ConfigDict(extra='forbid')

    label: str
    hvac_type_vent: str
    description: str = ''


class Graph(BaseModel):
    name: str
    nodes: list[Node]
    edges: list[Edge]
    notes: list[str]
    has_results: bool
    ventilation: Optional[Ventilation] = None
    GFA_m2: Optional[float] = None


class EnergyHubResponse(BaseModel):
    graphs: list[Graph]
    analyses: list[str]
    networks: list[str]
    network: Optional[str] = None
    plans: list[str]


@router.get("/", response_model=EnergyHubResponse, response_model_exclude_none=True)
def get_energy_hub(scenario: CEAScenario, config: CEAConfig, building: list[str] | None = Query(None),
                   const_type: str | None = None, whatif_name: str | None = None,
                   network_name: str | None = None, phasing_plan: str | None = None,
                   day: int | None = Query(None, ge=1, le=365)):
    """Read a building selection or one saved construction type."""
    from cea.analysis.energy_hub import energy_hub

    config.scenario = scenario
    locator = cea.inputlocator.InputLocator(scenario, plugins=[])
    try:
        return energy_hub(locator, config, building or [], whatif_name, const_type, network_name, phasing_plan, day)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc.args[0])) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
