"""
Option generators for KPI parameter dropdowns.

Each KPI yml's ``source.parameters`` block names a generator (e.g.
``solar_panel_types``) that the canvas's KPI picker step-2 form
calls to populate a dropdown's choices. Generators take an
:class:`InputLocator` (so they can scan the active scenario's
output folders) and return a list of ``{value, label}`` dicts.

Generators are registered via the ``register`` decorator below;
:func:`run_generator` is the dispatch entry point used by the
``/kpis/<id>/parameters`` endpoint.

Adding a new generator:

1. Decorate a function with ``@register("<name>")``.
2. Reference the name from a yml ``parameters:`` block's
   ``options_generator`` field.
3. The endpoint resolves it on the next request.
"""

from __future__ import annotations

import glob
import inspect
import os
from typing import Any, Callable, Dict, List, Mapping, Optional

from cea.inputlocator import InputLocator
from cea.kpi.exceptions import KPIDefinitionError
from cea.kpi.pv_panels import describe_pv_panel, pv_panel_descriptions

__author__ = "Zhongming Shi"
__copyright__ = "Copyright 2026, UUEN PTE. LTD."
__credits__ = ["Zhongming Shi"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Reynold Mok"
__email__ = "cea@arch.ethz.ch"
__status__ = "Production"

# Each generator returns ``[{"value": ..., "label": ...}, ...]``.
# Value is what the resolver receives as ``locator_args[<key>]``;
# label is what the dropdown renders.
#
# Generators accept the active draft of parameter values as a
# second argument. Most ignore it (their choice list doesn't
# depend on what the user has picked elsewhere); dependent ones
# (e.g. ``phases_for_plan`` reads the picked ``plan_name``) opt
# in. Frontend re-fetches the parameter spec whenever any draft
# value changes, so dependent generators see the latest picks.
ChoiceList = List[Dict[str, str]]
ParamContext = Mapping[str, Any]
GeneratorFn = Callable[..., ChoiceList]

# name -> (generator, whether it takes the parameter context as a second argument)
_GENERATORS: Dict[str, tuple[GeneratorFn, bool]] = {}


def register(name: str) -> Callable[[GeneratorFn], GeneratorFn]:
    """Decorator: bind a generator function to a name reachable
    from yml ``options_generator`` fields."""

    def decorator(fn: GeneratorFn) -> GeneratorFn:
        # Inspected once here, so a ``TypeError`` raised inside a generator is
        # never mistaken for a signature mismatch at call time.
        signature = inspect.signature(fn).parameters.values()
        positional = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        takes_parameters = sum(p.kind in positional for p in signature) >= 2 or any(
            p.kind is inspect.Parameter.VAR_POSITIONAL for p in signature
        )
        _GENERATORS[name] = (fn, takes_parameters)
        return fn

    return decorator


def run_generator(
    name: str,
    locator: InputLocator,
    parameters: Optional[ParamContext] = None,
) -> ChoiceList:
    """Dispatch entry point. Raises :class:`KPIDefinitionError` for
    unregistered names so a typo in a yml fails loudly.

    ``parameters`` is the user's current draft of parameter values
    (a dict like ``{"plan_name": "MyPlan"}``). Forwarded to
    generators that opted into a 2-arg signature so they can
    filter their choices by what's already picked. Single-arg
    generators (the common case) are called with the locator only.
    """
    entry = _GENERATORS.get(name)
    if entry is None:
        raise KPIDefinitionError(
            f"unknown options_generator '{name}'. "
            f"Known: {sorted(_GENERATORS)}"
        )
    fn, takes_parameters = entry
    return fn(locator, parameters or {}) if takes_parameters else fn(locator)


# ── Generators ──────────────────────────────────────────────────────


@register("solar_panel_types")
def _pv_panel_types(locator: InputLocator) -> ChoiceList:
    """Scan ``outputs/data/potentials/solar`` for `PV_<code>_total_buildings.csv`
    files and return the discovered panel codes. Mirrors the same
    on-disk scan the renewable-energy-potentials map layer uses for
    its panel-type dropdown so the two surfaces stay in sync. Labels
    carry the panel's database description."""
    folder = locator.get_potentials_solar_folder()
    if not os.path.isdir(folder):
        return []
    codes = set()
    for path in glob.glob(os.path.join(folder, "PV_*_total_buildings.csv")):
        stem = os.path.basename(path)[len("PV_"):-len("_total_buildings.csv")]
        if not stem or stem.startswith("PVT"):
            continue
        codes.add(stem)
    descriptions = pv_panel_descriptions(locator)
    return [{"value": c, "label": describe_pv_panel(c, descriptions)} for c in sorted(codes)]


@register("whatif_names")
def _whatif_names(locator: InputLocator) -> ChoiceList:
    """List analyses found under ``outputs/data/analysis/``. Always
    seeds the empty-string baseline first so users see a sensible
    default even when no what-if folders exist yet."""
    out: ChoiceList = [{"value": "", "label": "(baseline)"}]
    folder = locator.get_analysis_parent_folder()
    if not os.path.isdir(folder):
        return out
    for entry in sorted(os.listdir(folder)):
        full = os.path.join(folder, entry)
        if entry.startswith(".") or not os.path.isdir(full):
            continue
        out.append({"value": entry, "label": entry})
    return out


@register("network_types")
def _network_types(_: InputLocator) -> ChoiceList:
    """Static list — DH / DC. CEA's thermal-network model only
    ships these two; new types would be added here when they
    land."""
    return [
        {"value": "DH", "label": "District Heating"},
        {"value": "DC", "label": "District Cooling"},
    ]


@register("network_names")
def _network_names(locator: InputLocator) -> ChoiceList:
    """Scan the thermal-network folder for named-network sub-
    folders. The empty-string default (``""``) covers the most
    common single-network case where CEA omits the named subfolder
    entirely."""
    out: ChoiceList = [{"value": "", "label": "(default)"}]
    folder = locator.get_thermal_network_folder()
    if not os.path.isdir(folder):
        return out
    for entry in sorted(os.listdir(folder)):
        full = os.path.join(folder, entry)
        if entry.startswith(".") or not os.path.isdir(full):
            continue
        # Skip the sub-folders the network tool creates per type
        # (DH / DC) — those aren't network NAMES, they're types.
        if entry in {"DH", "DC"}:
            continue
        out.append({"value": entry, "label": entry})
    return out


@register("phasing_plans")
def _phasing_plans(locator: InputLocator) -> ChoiceList:
    """List phasing plans by scanning ``thermal-network/phasing-plans/``.
    Each direct subfolder is a plan name. Empty list when no plans
    exist — the multi-phase KPIs surface as "not available" until
    a plan is published."""
    folder = locator.get_thermal_network_phasing_plans_folder()
    if not os.path.isdir(folder):
        return []
    plans = []
    for entry in sorted(os.listdir(folder)):
        full = os.path.join(folder, entry)
        if entry.startswith(".") or not os.path.isdir(full):
            continue
        plans.append({"value": entry, "label": entry})
    return plans


@register("phases_for_plan")
def _phases_for_plan(
    locator: InputLocator,
    parameters: ParamContext,
) -> ChoiceList:
    """List phase folders for the picked plan + network type.

    Reads ``parameters['plan_name']`` and
    ``parameters['network_type']`` (defaults to DH if missing) and
    enumerates direct subfolders of
    ``phasing-plans/<plan>/<network_type>/`` excluding the
    ``layout`` folder (which holds the plan-level timeline view,
    not a phase). Returns empty when the plan isn't picked yet so
    the dropdown stays empty until the user resolves the
    dependency.
    """
    plan_name = parameters.get("plan_name") if parameters else None
    network_type = (parameters.get("network_type") if parameters else None) or "DH"
    if not plan_name:
        return []
    folder = locator.get_thermal_network_phasing_folder(network_type, plan_name)
    if not os.path.isdir(folder):
        return []
    phases = []
    for entry in sorted(os.listdir(folder)):
        full = os.path.join(folder, entry)
        if entry.startswith(".") or not os.path.isdir(full):
            continue
        if entry == "layout":
            continue
        phases.append({"value": entry, "label": entry})
    return phases


@register("district_energy_system_ids")
def _district_energy_system_ids(locator: InputLocator) -> ChoiceList:
    """List published Pareto-front DES ids (e.g. ``DHS_000``,
    ``DCS_001``) — falls back to ``current_DES`` (the locator's
    default) when no optimisation results are on disk yet."""
    try:
        ids = locator.get_new_optimization_des_solution_folders()
    except (FileNotFoundError, StopIteration):
        ids = []
    if not ids:
        return [{"value": "current_DES", "label": "current_DES"}]
    return [{"value": i, "label": i} for i in sorted(ids)]
