"""
Thin entry points for evaluating KPI formula trees defined in ``schema.py``.

Every yml leaf produces a ``pandas.Series`` (one value per row of
the source CSV); inner nodes consume children and return either a
Series or a scalar. The root must produce a scalar — that's the
KPI value the resolver reports back to the API.

Adding a new node kind is a two-step change in ``schema.py``:

1. subclass :class:`cea.kpi.schema._FormulaNode` with a
   ``Literal["my_kind"]`` field and implement both ``evaluate`` and
   ``referenced_columns``;
2. add the class to the ``FormulaNode`` union.

Keep the set small — every new kind is forever, every yml author
has to learn it. Available kinds: ``column``, ``sum_columns``,
``min_columns``, ``aggregate``, ``divide``, and ``share_of``.
"""

from __future__ import annotations

from typing import Iterable

import pandas as pd

__author__ = "Zhongming Shi"
__copyright__ = "Copyright 2026, UUEN PTE. LTD."
__credits__ = ["Zhongming Shi"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Reynold Mok"
__email__ = "cea@arch.ethz.ch"
__status__ = "Production"


def evaluate(node, df: pd.DataFrame, *, kpi_id: str):
    """Walk a formula node, returning a Series or a scalar."""
    return node.evaluate(df, kpi_id=kpi_id)


def columns_referenced(node) -> Iterable[str]:
    """Yield every column name the formula reads — registry uses
    this to validate against ``schemas.yml`` at load time so typos
    fail fast instead of at request time."""
    return node.referenced_columns()
