"""The trace output is saved in the scenario, so it must not hold host paths."""

import os
from types import SimpleNamespace

import pytest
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


@pytest.mark.parametrize("old_path, expected", [
    # written before the scenario was copied or moved, on either operating system
    ("/home/alice/original/inputs/building-geometry/zone.shp", "inputs/building-geometry/zone.shp"),
    (r"C:\Users\alice\original\inputs\building-geometry\zone.shp", "inputs/building-geometry/zone.shp"),
    # not in this scenario: only the file name is kept
    ("/home/alice/databases/weather.epw", "external/weather.epw"),
    (r"C:\Users\alice\databases\weather.epw", "external/weather.epw"),
    # outside the scenario, but next to it
    ("/project/scenario/../weather/weather.epw", "external/weather.epw"),
    (r"C:\project\scenario\..\weather\weather.epw", "external/weather.epw"),
    # a matching file name alone does not make it a scenario file
    ("/home/alice/databases/notes.txt", "external/notes.txt"),
    # already relative
    ("outputs/deleted.csv", "outputs/deleted.csv"),
])
def test_old_paths_are_migrated(tmp_path, old_path, expected):
    scenario = tmp_path / "scenario"
    zone = scenario / "inputs" / "building-geometry" / "zone.shp"
    sibling = tmp_path / "weather" / "weather.epw"
    for path in (zone, sibling, scenario / "notes.txt"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    assert trace_inputlocator._migrate_file_path(old_path, str(scenario)) == expected
