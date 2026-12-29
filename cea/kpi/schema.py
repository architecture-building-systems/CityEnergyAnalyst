"""
Pydantic schema for a KPI definition (one entry in a
``definitions/<feature>.yml`` file).

The yml shape — every entry validates against :class:`KPIDefinition`:

.. code-block:: yaml

    - id: demand.eui_kwh_m2
      label: Energy Use Intensity
      category: demand
      unit: kWh/m²/yr
      better_direction: lower
      headline: true
      info_note: Normalised by gross floor area (GFA).
      source:
        locator: get_total_demand
        formula:
          kind: divide
          numerator:
            kind: aggregate
            op: sum
            of:
              kind: sum_columns
              columns: [E_sys_MWhyr, Qhs_sys_MWhyr, Qcs_sys_MWhyr, Qww_sys_MWhyr]
          denominator:
            kind: aggregate
            op: sum
            of:
              kind: column
              name: GFA_m2
          scale: 1000  # MWh -> kWh

The formula tree is recursive: every leaf produces a
``pandas.Series`` (one value per row of the source CSV), every
inner node consumes one or more children and produces either a
Series or a scalar. The root must yield a scalar — that's the KPI
value.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Callable, Dict, Iterable, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

from cea.kpi.exceptions import KPIDefinitionError, KPINotAvailable

__author__ = "Zhongming Shi"
__copyright__ = "Copyright 2026, UUEN PTE. LTD."
__credits__ = ["Zhongming Shi"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Reynold Mok"
__email__ = "cea@arch.ethz.ch"
__status__ = "Production"


class _StrictBase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ── Formula tree ────────────────────────────────────────────────────
# Pandas is imported lazily inside evaluate / helpers so importing
# ``cea.kpi.schema`` does not pull pandas into startup paths.

_AGGREGATE_OPS: dict[str, Callable[[Any], float]] = {
    "sum": lambda s: float(s.sum()),
    "max": lambda s: float(s.max()),
    "min": lambda s: float(s.min()),
    "mean": lambda s: float(s.mean()),
}


def _read_column(df, name: str, *, kpi_id: str):
    if name not in df.columns:
        # `compute_kpi` checks every referenced column first (and
        # names the tool to re-run); this is the backstop for
        # callers of `evaluate` that skip that check.
        raise KPINotAvailable(
            kpi_id,
            reason=f"source CSV is missing column '{name}'",
        )
    return df[name]


def _as_scalar(value, kpi_id: str, where: str) -> float:
    import pandas as pd

    if isinstance(value, pd.Series):
        # A Series reaching a scalar slot means the formula author
        # forgot an aggregate node — flag it loudly so registry
        # tests can catch it.
        raise KPIDefinitionError(
            f"{kpi_id}: {where} resolved to a Series; wrap it in an "
            f"`aggregate` node so the result is a scalar"
        )
    return float(value)


class _FormulaNode(_StrictBase):
    """Base class for self-evaluating KPI formula nodes.

    The column-listing method is named ``referenced_columns`` rather
    than ``columns`` so it never collides with the pydantic ``columns``
    field on :class:`_SumColumnsNode` and :class:`_MinColumnsNode`.
    """

    def evaluate(self, df, *, kpi_id: str):
        raise NotImplementedError

    def referenced_columns(self) -> Iterable[str]:
        raise NotImplementedError


class _ColumnNode(_FormulaNode):
    kind: Literal["column"]
    name: str  # column name, validated against schemas.yml at registry load

    def evaluate(self, df, *, kpi_id: str):
        return _read_column(df, self.name, kpi_id=kpi_id)

    def referenced_columns(self) -> Iterable[str]:
        yield self.name


class _SumColumnsNode(_FormulaNode):
    kind: Literal["sum_columns"]
    columns: List[str] = Field(min_length=1)

    def evaluate(self, df, *, kpi_id: str):
        import pandas as pd

        cols = [_read_column(df, c, kpi_id=kpi_id) for c in self.columns]
        # Concat → row-wise sum keeps NaN handling consistent with
        # ``pandas.DataFrame[columns].sum(axis=1)`` (NaN treated as 0).
        return pd.concat(cols, axis=1).sum(axis=1)

    def referenced_columns(self) -> Iterable[str]:
        yield from self.columns


class _MinColumnsNode(_FormulaNode):
    kind: Literal["min_columns"]
    columns: List[str] = Field(min_length=2)

    def evaluate(self, df, *, kpi_id: str):
        import pandas as pd

        cols = [_read_column(df, c, kpi_id=kpi_id).fillna(0.0) for c in self.columns]
        return pd.concat(cols, axis=1).min(axis=1)

    def referenced_columns(self) -> Iterable[str]:
        yield from self.columns


class _AggregateNode(_FormulaNode):
    kind: Literal["aggregate"]
    op: Literal["sum", "max", "min", "mean"]
    of: "FormulaNode"
    # Optional unit-conversion factor applied to the aggregated
    # scalar (e.g. 1000 to convert MWh→kWh or ton→kg without
    # introducing a denominator). Defaults to 1.0 (no-op).
    scale: float = 1.0

    def evaluate(self, df, *, kpi_id: str):
        import pandas as pd

        series = self.of.evaluate(df, kpi_id=kpi_id)
        if not isinstance(series, pd.Series):
            raise KPIDefinitionError(
                f"{kpi_id}: 'aggregate' expects a Series, got {type(series).__name__}"
            )
        op_fn = _AGGREGATE_OPS.get(self.op)
        if op_fn is None:
            raise KPIDefinitionError(f"{kpi_id}: unknown aggregate op '{self.op}'")
        return op_fn(series) * float(self.scale)

    def referenced_columns(self) -> Iterable[str]:
        yield from self.of.referenced_columns()


class _DivideNode(_FormulaNode):
    kind: Literal["divide"]
    numerator: "FormulaNode"
    denominator: "FormulaNode"
    # Optional unit conversion applied to the *result* (e.g. 1000 to
    # convert MWh→kWh when num is in MWh and den is in m²).
    scale: float = 1.0

    def evaluate(self, df, *, kpi_id: str):
        num_s = _as_scalar(
            self.numerator.evaluate(df, kpi_id=kpi_id), kpi_id, "divide.numerator"
        )
        den_s = _as_scalar(
            self.denominator.evaluate(df, kpi_id=kpi_id), kpi_id, "divide.denominator"
        )
        if den_s == 0:
            # Genuine zero denominator (e.g. zero GFA in an empty
            # scenario) — surface as not-available rather than
            # returning inf / NaN.
            raise KPINotAvailable(
                kpi_id, reason="zero denominator in divide"
            )
        result = float(num_s / den_s) * float(self.scale)
        if not math.isfinite(result):
            raise KPINotAvailable(kpi_id, reason="non-finite result in divide")
        return result

    def referenced_columns(self) -> Iterable[str]:
        yield from self.numerator.referenced_columns()
        yield from self.denominator.referenced_columns()


class _ShareOfNode(_FormulaNode):
    kind: Literal["share_of"]
    part: "FormulaNode"
    whole: "FormulaNode"
    # Returns ``part / whole * 100`` so consumers get a percentage
    # already; the unit on the KPI entry should be ``%``.
    # Shown to the user when ``whole`` is zero, so say what is missing
    # (e.g. "no PV generation in this what-if").
    zero_whole_reason: str = Field(default="zero whole in share_of", min_length=1)

    def evaluate(self, df, *, kpi_id: str):
        part = _as_scalar(
            self.part.evaluate(df, kpi_id=kpi_id), kpi_id, "share_of.part"
        )
        whole = _as_scalar(
            self.whole.evaluate(df, kpi_id=kpi_id), kpi_id, "share_of.whole"
        )
        if whole == 0:
            raise KPINotAvailable(kpi_id, reason=self.zero_whole_reason)
        result = float(part / whole) * 100.0
        if not math.isfinite(result):
            raise KPINotAvailable(kpi_id, reason="non-finite result in share_of")
        return result

    def referenced_columns(self) -> Iterable[str]:
        yield from self.part.referenced_columns()
        yield from self.whole.referenced_columns()


# Discriminated union over `kind` — pydantic picks the right node
# class by inspecting the literal field, so yml typos surface as
# crisp validation errors instead of silently picking the wrong
# variant.
FormulaNode = Annotated[
    Union[
        _ColumnNode,
        _SumColumnsNode,
        _MinColumnsNode,
        _AggregateNode,
        _DivideNode,
        _ShareOfNode,
    ],
    Field(discriminator="kind"),
]

_AggregateNode.model_rebuild()
_DivideNode.model_rebuild()
_ShareOfNode.model_rebuild()


# ── KPI parameters ──────────────────────────────────────────────────


class KPIParameter(_StrictBase):
    """A user-configurable input the KPI accepts at fetch time.

    Mirrors the shape of map-layer parameter definitions so the
    canvas's step-2 form can render the same primitives (dropdowns,
    text inputs) that already work for the map's
    ``MapLayerPropertiesCard``.

    ``options_generator`` names a Python function (resolved by the
    KPI parameter endpoint) that returns the choice list against the
    active scenario context — e.g. for ``panel_type`` it scans
    ``outputs/data/potentials/solar`` for actual ``PV_*_total.csv``
    files and returns the discovered codes. ``default`` is what the
    canvas pre-selects on first open and what the resolver falls
    back to when no override is supplied.

    ``depends_on`` declares other parameter names this generator
    reads from the user's current draft (e.g. ``phases_for_plan``
    depends on ``plan_name``). The picker watches those keys and
    re-fetches the parameter spec whenever a dependency changes so
    dependent dropdowns stay in sync.
    """

    label: str
    type: Literal["string"] = "string"
    options_generator: Optional[str] = None
    default: Optional[str] = None
    description: Optional[str] = None
    depends_on: List[str] = Field(default_factory=list)


class KPISource(_StrictBase):
    locator: str  # InputLocator method name, e.g. "get_total_demand"
    # Default kwargs forwarded to the locator method when it
    # requires them. Per-card overrides flow through the resolver's
    # ``locator_args_override`` parameter and merge over these
    # defaults (override wins on collisions). KPIs that take no
    # locator arguments omit this field entirely.
    locator_args: Dict[str, Any] = Field(default_factory=dict)
    # User-configurable inputs that the canvas's KPI picker
    # surfaces in step 2. Each parameter's name matches a key in
    # ``locator_args``; a card's saved override fills that key
    # at fetch time. KPIs whose locator_args are fully fixed in
    # the yml (e.g. demand reads ``get_total_demand`` with no
    # parameters) omit this field.
    parameters: Dict[str, KPIParameter] = Field(default_factory=dict)
    formula: FormulaNode


class KPIDefinition(_StrictBase):
    id: str  # globally unique, dotted: "<category>.<short_name>"
    label: str  # human label rendered on the tile
    category: str  # demand, emissions, costs, solar, networks, optimisation
    unit: str  # rendered inline by the frontend's formatter
    better_direction: Literal["lower", "higher", "neutral"] = "neutral"
    headline: bool = False  # surfaces in the OverviewCard ribbon
    info_note: Optional[str] = None  # tooltip body (e.g. GFA caveat)
    description: Optional[str] = None  # longer explainer for hover
    # Name of a provider in `cea/kpi/annotations.py` whose rows the KPI card
    # shows under the value (e.g. which PV panel type was measured).
    annotation: Optional[str] = None
    source: KPISource


class KPIDefinitionFile(_StrictBase):
    """Top-level shape of one ``definitions/<feature>.yml`` file."""

    feature: str  # must match the filename stem; double-checked at load
    kpis: List[KPIDefinition] = Field(min_length=1)
