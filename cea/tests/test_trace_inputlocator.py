"""The trace output is saved in the scenario, so it must not hold host paths."""

import os
from types import SimpleNamespace

import yaml

from cea.inputlocator import InputLocator
from cea.utilities.trace_inputlocator import trace_inputlocator


def test_meta_to_yaml_writes_scenario_relative_paths(tmp_path, monkeypatch):
    scenario = tmp_path / "scenario"
    locator = InputLocator(str(scenario))
    demand = locator.get_total_demand()
    os.makedirs(os.path.dirname(demand))
    with open(demand, "w") as handle:
        handle.write("name\nB1\n")

    monkeypatch.setattr(InputLocator, "get_zone_building_names", lambda self: ["B1"])
    monkeypatch.setattr(trace_inputlocator.cea.utilities.doc_schemas, "read_schema_details", lambda *args: {})

    # An entry from an older version, for a method that this run does not trace
    output = scenario / "outputs" / "trace.yml"
    zone = locator.get_zone_geometry()
    output.write_text(yaml.dump({"get_zone_geometry": {"file_path": zone, "created_by": [], "used_by": ["demand"]}}))

    folder, name = os.path.split(os.path.relpath(demand, scenario))
    trace_inputlocator.meta_to_yaml(
        SimpleNamespace(scenario=str(scenario)),
        {("output", "demand", "get_total_demand", folder, name)},
        str(output),
    )

    written = yaml.safe_load(output.read_text())
    for method, path in (("get_total_demand", demand), ("get_zone_geometry", zone)):
        assert written[method]["file_path"] == os.path.relpath(path, scenario).replace("\\", "/")
