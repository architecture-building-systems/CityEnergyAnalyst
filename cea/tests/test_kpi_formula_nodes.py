"""Unit tests for self-evaluating KPI formula nodes and registry.get_kpi."""
import subprocess
import sys
import typing

import pandas as pd
import pytest
from pydantic import ValidationError

from cea.kpi import calculators, registry, schema
from cea.kpi.exceptions import KPIDefinitionError, KPINotAvailable


def _formula_node_classes():
    union_type = typing.get_args(schema.FormulaNode)[0]
    return typing.get_args(union_type)


def test_every_formula_node_implements_evaluate_and_referenced_columns():
    node_classes = _formula_node_classes()
    assert len(node_classes) == 6
    for cls in node_classes:
        assert issubclass(cls, schema._FormulaNode)
        assert cls.evaluate is not schema._FormulaNode.evaluate
        assert cls.referenced_columns is not schema._FormulaNode.referenced_columns


def test_min_columns_node_evaluation_nan_and_validation():
    df = pd.DataFrame({
        "a": [4.0, float("nan"), 1.0],
        "b": [1.0, 2.0, 3.0],
    })
    node = schema._MinColumnsNode(kind="min_columns", columns=["a", "b"])
    assert list(node.referenced_columns()) == ["a", "b"]
    assert list(calculators.columns_referenced(node)) == ["a", "b"]
    assert calculators.evaluate(node, df, kpi_id="test.min").tolist() == [1.0, 0.0, 1.0]

    with pytest.raises(ValidationError):
        schema._MinColumnsNode(kind="min_columns", columns=["a"])


@pytest.mark.parametrize("op,expected", [
    ("sum", 20.0),
    ("max", 12.0),
    ("min", 2.0),
    ("mean", 20.0 / 3.0),
])
def test_aggregate_node_ops_and_scale(op, expected):
    df = pd.DataFrame({"x": [1.0, 6.0, 3.0]})
    node = schema._AggregateNode(
        kind="aggregate",
        op=op,
        of=schema._ColumnNode(kind="column", name="x"),
        scale=2.0,
    )
    assert calculators.evaluate(node, df, kpi_id="test.agg") == pytest.approx(expected)


def test_divide_and_share_of_raise_on_zero_or_non_finite():
    df_zero = pd.DataFrame({"n": [1.0], "d": [0.0]})
    div = schema._DivideNode(
        kind="divide",
        numerator=schema._AggregateNode(kind="aggregate", op="sum", of=schema._ColumnNode(kind="column", name="n")),
        denominator=schema._AggregateNode(kind="aggregate", op="sum", of=schema._ColumnNode(kind="column", name="d")),
    )
    share = schema._ShareOfNode(
        kind="share_of",
        part=schema._AggregateNode(kind="aggregate", op="sum", of=schema._ColumnNode(kind="column", name="n")),
        whole=schema._AggregateNode(kind="aggregate", op="sum", of=schema._ColumnNode(kind="column", name="d")),
    )
    with pytest.raises(KPINotAvailable, match="zero denominator"):
        div.evaluate(df_zero, kpi_id="test.div")
    with pytest.raises(KPINotAvailable, match="zero whole"):
        share.evaluate(df_zero, kpi_id="test.share")

    df_inf = pd.DataFrame({"n": [float("inf")], "d": [1.0]})
    with pytest.raises(KPINotAvailable, match="non-finite"):
        div.evaluate(df_inf, kpi_id="test.div")
    with pytest.raises(KPINotAvailable, match="non-finite"):
        share.evaluate(df_inf, kpi_id="test.share")


def test_registry_get_kpi_resolves_canonical_alias_and_unknown():
    canonical = registry.get_kpi("final_energy.pv_generation_to_load_pct")
    aliased = registry.get_kpi("final_energy.solar_share_pct")
    assert canonical.id == "final_energy.pv_generation_to_load_pct"
    assert aliased.id == canonical.id

    with pytest.raises(KPIDefinitionError, match="unknown KPI id 'nope.missing'"):
        registry.get_kpi("nope.missing")


def test_importing_kpi_schema_does_not_import_pandas():
    script = (
        "import sys\n"
        "import cea.kpi.schema\n"
        "assert 'pandas' not in sys.modules, 'pandas was eagerly imported'\n"
    )
    subprocess.run([sys.executable, "-c", script], check=True)
