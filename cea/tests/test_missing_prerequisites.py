"""Tests for resolving what is missing before a script can run, and how POST /tools/{tool_name}/check reports it."""
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import cea.config
import cea.interfaces.dashboard.utils as dashboard_utils
import cea.scripts
from cea.inputlocator import InputLocator
from cea.interfaces.dashboard.api.tools import router as tools_router
from cea.interfaces.dashboard.dependencies import CEALocalConfig, get_cea_config, require_authenticated
from cea.interfaces.dashboard.settings import Settings, get_settings
from cea.schemas import schemas
from cea.tests.fixtures.reference_case import materialize_reference_case


def _touch(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


@pytest.fixture
def config(tmp_path):
    """The reference case with every Step 1 input in place and no outputs."""
    materialize_reference_case(tmp_path / "baseline")
    config = CEALocalConfig(cea.config.DEFAULT_CONFIG)
    config.project = str(tmp_path)
    config.scenario_name = "baseline"

    locator = InputLocator(config.scenario)
    assert not Path(locator.get_total_demand()).exists()
    for path in (locator.get_surroundings_geometry(), locator.get_terrain(), locator.get_weather_file(),
                 locator.get_street_network()):
        if not Path(path).exists():
            _touch(path)
    return config


@pytest.fixture
def locator(config):
    return InputLocator(config.scenario)


@pytest.fixture
def client(config, monkeypatch):
    settings = Settings(local=True, project_root=None)
    # secure_path() calls get_settings() directly rather than through FastAPI DI
    monkeypatch.setattr(dashboard_utils, "get_settings", lambda: settings)
    app = FastAPI()
    app.include_router(tools_router, prefix="/tools")
    app.dependency_overrides[get_cea_config] = lambda: config
    app.dependency_overrides[require_authenticated] = lambda: None
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app, headers={"X-CEA-Project": config.project, "X-CEA-Scenario-Name": "baseline"})


def _resolve(name, config):
    prerequisites, missing_inputs = cea.scripts.missing_prerequisites(cea.scripts.by_name(name), config)
    return [script.name for script, _ in prerequisites], missing_inputs


def _finish_demand(locator):
    building = locator.get_zone_building_names()[0]
    _touch(locator.get_total_demand())
    _touch(locator.get_demand_results_file(building))


def _create_layout(locator, name):
    _touch(locator.get_network_layout_shapefile(name))


def test_returns_the_whole_chain_in_running_order(config):
    assert _resolve("final-energy", config) == (["radiation", "occupancy", "demand"], {})


def test_leaves_out_finished_scripts(config, locator):
    building = locator.get_zone_building_names()[0]
    _touch(locator.get_radiation_metadata(building))
    _touch(locator.get_radiation_building(building))
    assert _resolve("final-energy", config) == (["occupancy", "demand"], {})

    _finish_demand(locator)
    assert _resolve("final-energy", config) == ([], {})


def test_helpers_come_before_the_scripts_that_need_their_files(config, locator):
    Path(locator.get_street_network()).unlink()
    Path(locator.get_terrain()).unlink()
    Path(locator.get_surroundings_geometry()).unlink()
    prerequisites, missing_inputs = _resolve("network-layout", config)
    assert sorted(prerequisites) == ["demand", "occupancy", "radiation", "streets-helper", "surroundings-helper",
                                     "terrain-helper"]
    assert missing_inputs == {}
    # the streets and terrain helpers need the surroundings, and radiation needs the terrain
    order = prerequisites.index
    assert order("surroundings-helper") < order("streets-helper")
    assert order("surroundings-helper") < order("terrain-helper") < order("radiation") < order("demand")


def test_missing_zone_is_reported_instead_of_crashing(config, locator):
    Path(locator.get_zone_geometry()).unlink()
    prerequisites, missing_inputs = _resolve("sewage-potential", config)
    assert prerequisites[-1] == "demand"
    assert "get_zone_geometry" in missing_inputs


@pytest.mark.parametrize("name", ["thermal-network", "thermal-network-multiple-phase", "thermal-network-detailed"])
def test_thermal_network_needs_a_layout(name, config, locator):
    assert _resolve(name, config)[0] == ["radiation", "occupancy", "demand", "network-layout"]
    _finish_demand(locator)
    assert _resolve(name, config)[0] == ["network-layout"]


def test_every_selected_layout_is_checked(config, locator):
    _finish_demand(locator)
    _create_layout(locator, "first")
    _create_layout(locator, "second")
    config.thermal_network.network_name = ["first", "second"]
    script = cea.scripts.by_name("thermal-network")
    assert list(script.missing_input_files(config)) == []

    # an unselected layout is a matter of validation, not a missing file
    config.sections["thermal-network"].parameters["network-name"].set_empty()
    assert list(script.missing_input_files(config)) == []


@pytest.mark.parametrize("name", ["system-costs", "anthropogenic-heat"])
def test_legacy_json_configuration_is_accepted(name, config, locator):
    _touch(locator.get_final_energy_buildings_file("old"))
    config.sections["what-ifs"].parameters["what-if-name"].set(["old"])
    script = cea.scripts.by_name(name)
    yaml_path = locator.get_analysis_configuration_file("old")
    assert list(script.missing_input_files(config)) == [["get_analysis_configuration_file", yaml_path]]

    _touch(Path(yaml_path).with_suffix(".json"))
    assert list(script.missing_input_files(config)) == []


def test_check_returns_ordered_suggestions(client):
    response = client.post("/tools/demand/check", json={})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert [s["name"] for s in detail["script_suggestions"]] == ["radiation", "occupancy"]
    assert "missing_inputs" not in detail


def test_check_names_the_files_users_can_provide_instead_of_running_a_helper(client, locator):
    Path(locator.get_street_network()).unlink()
    response = client.post("/tools/network-layout/check", json={})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "missing_inputs" not in detail
    suggestions = {s["name"]: s for s in detail["script_suggestions"]}
    assert suggestions["streets-helper"]["missing_files"] == ["inputs/networks/streets.shp"]
    # simulation results are not for users to provide
    assert "missing_files" not in suggestions["demand"]


def test_check_reports_inputs_that_no_script_creates(client, locator):
    Path(locator.get_zone_geometry()).unlink()
    response = client.post("/tools/surroundings-helper/check", json={})
    assert response.status_code == 400
    assert response.json()["detail"] == {
        "message": "Missing input files",
        "missing_inputs": [{"name": "get_zone_geometry", "path": "inputs/building-geometry/zone.shp"}],
    }


def test_streets_helper_needs_the_zone(config, locator):
    Path(locator.get_zone_geometry()).unlink()
    assert _resolve("streets-helper", config) == ([], {"get_zone_geometry": locator.get_zone_geometry()})


def test_suggested_scripts_can_be_opened_in_the_dashboard():
    scripts = [script for script in cea.scripts.list_scripts([]) if "dashboard" in script.interfaces]
    creators = {creator for script in scripts for method_name, *_ in script.input_files
                for creator in schemas([]).get(method_name, {}).get("created_by", [])}
    assert "streets_helper" in creators
    for creator in creators:
        assert "dashboard" in cea.scripts.by_name(creator).interfaces, creator


def test_check_suggests_layout_when_there_is_none_to_select(client, locator):
    _finish_demand(locator)
    response = client.post("/tools/thermal-network/check", json={"network-name": []})
    assert response.status_code == 400
    assert [s["name"] for s in response.json()["detail"]["script_suggestions"]] == ["network-layout"]


def test_check_still_validates_layout_selection(client, locator):
    _finish_demand(locator)
    _create_layout(locator, "first")
    assert client.post("/tools/thermal-network/check", json={"network-name": ["first"]}).status_code == 200

    response = client.post("/tools/thermal-network/check", json={"network-name": []})
    assert response.status_code == 400
    assert "network-name" in response.json()["detail"]["field_errors"]
