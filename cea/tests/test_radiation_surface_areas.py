"""Tests that surface areas are read identically from current and older radiation results."""
from types import SimpleNamespace

import pandas as pd
import pytest

from cea import MissingInputDataException
from cea.demand.demand_main import radiation_files_exist
from cea.plots.solar_potential import SolarPotentialPlotBase
from cea.resources.radiation import daysim
from cea.resources.radiation.surface_areas import SURFACE_DIRECTION_LABELS, read_surface_areas

DATES = pd.date_range("2020-01-01", periods=2, freq="h")


class _Locator:
    def __init__(self, root):
        self.root = root

    def ensure_parent_folder_exists(self, path):
        pass

    def get_radiation_metadata(self, building):
        return str(self.root / f"{building}_geometry.csv")

    def get_radiation_building(self, building):
        return str(self.root / f"{building}_radiation.csv")


@pytest.fixture
def locator(tmp_path):
    """Current-format results of a building without windows: areas are only in the geometry file."""
    locator = _Locator(tmp_path)
    geometry = pd.DataFrame({
        "SURFACE": ["srf0", "srf1", "srf2", "srf3"],
        "TYPE": ["walls", "walls", "roofs", "undersides"],
        "orientation": ["south", "south", "top", "bottom"],
        "AREA_m2": [10.123, 5.001, 20.0, 16.0],
    })
    geometry.to_csv(locator.get_radiation_metadata("B1"), index=False)
    sensor_values = pd.DataFrame([[100.0, 200.0]] * 4, index=geometry["SURFACE"])
    daysim.write_aggregated_results("B1", sensor_values, locator, DATES)
    return locator


def _convert_to_old_format(locator, drop=()):
    """Repeat the areas on every hourly row and remove the geometry file, so they can only come from there."""
    areas = read_surface_areas(locator, "B1").drop(list(drop))
    path = locator.get_radiation_building("B1")
    pd.read_csv(path).assign(**areas).to_csv(path, index=False)
    (locator.root / "B1_geometry.csv").unlink()


def test_hourly_results_have_no_areas(locator):
    columns = pd.read_csv(locator.get_radiation_building("B1")).columns
    assert set(columns) == {"Date"} | {f"{label}_kW" for label in SURFACE_DIRECTION_LABELS}


def test_areas_from_geometry(locator):
    areas = read_surface_areas(locator, "B1")
    assert set(areas.index) == {f"{label}_m2" for label in SURFACE_DIRECTION_LABELS}
    assert areas["walls_south_m2"] == 15.12
    assert areas["undersides_bottom_m2"] == 16.0
    assert areas["windows_north_m2"] == 0.0


def test_old_format_gives_same_areas(locator):
    expected = read_surface_areas(locator, "B1")
    _convert_to_old_format(locator)
    pd.testing.assert_series_equal(read_surface_areas(locator, "B1"), expected, check_names=False)


def test_old_format_without_undersides(locator):
    _convert_to_old_format(locator, drop=["undersides_bottom_m2"])
    assert read_surface_areas(locator, "B1")["undersides_bottom_m2"] == 0.0


def test_missing_geometry_asks_to_rerun_radiation(locator):
    (locator.root / "B1_geometry.csv").unlink()
    with pytest.raises(MissingInputDataException, match="re-run the radiation script"):
        read_surface_areas(locator, "B1")


def test_unrecognized_surface_raises(locator):
    path = locator.get_radiation_metadata("B1")
    pd.read_csv(path).replace({"orientation": {"south": "up"}}).to_csv(path, index=False)
    with pytest.raises(ValueError, match="walls_up"):
        read_surface_areas(locator, "B1")


def test_demand_input_check(locator):
    config = SimpleNamespace(demand=SimpleNamespace(buildings=["B1"]))
    assert radiation_files_exist(locator, config)

    _convert_to_old_format(locator)
    assert radiation_files_exist(locator, config)

    path = locator.get_radiation_building("B1")
    pd.read_csv(path).filter(regex="Date|_kW").to_csv(path, index=False)
    assert not radiation_files_exist(locator, config)


def test_solar_plot_normalizes_by_total_surface_area(locator, monkeypatch):
    for name in ("geometry", "radiation"):
        (locator.root / f"B2_{name}.csv").write_bytes((locator.root / f"B1_{name}.csv").read_bytes())

    plot = SolarPotentialPlotBase.__new__(SolarPotentialPlotBase)
    monkeypatch.setattr(SolarPotentialPlotBase, "locator", locator)
    plot.normalization = "surface area"
    plot.buildings = ["B1", "B2"]
    plot.solar_analysis_fields = ["walls_south_kW", "windows_north_kW"]
    plot.solar_analysis_fields_area = ["walls_south_m2", "windows_north_m2"]

    data = plot._calculate_input_data_aggregated_kW()
    assert list(data["walls_south_m2"]) == [30.24, 30.24]
    normalized = plot.normalize_data(data, plot.buildings, plot.solar_analysis_fields, plot.solar_analysis_fields_area)
    assert list(normalized["walls_south_kW"]) == pytest.approx([0.1, 0.2], abs=1e-3)
    assert list(normalized["windows_north_kW"]) == [0.0, 0.0]
