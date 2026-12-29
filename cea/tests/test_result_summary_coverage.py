"""Coverage ratio and season wrap-around tests for result summaries and PV analytics.

- Full year (8760 h): all 4 seasons have coverage_ratio == 1.0, Winter has 2160 hours and wrapped
  hour_start > hour_end.
- Feb-Dec selection (hour_start=744, hour_end=8760): Winter has 1416 hours (Feb + Dec) and
  coverage_ratio == 0.66, not 1.00.
- Contiguous wrapped winter selection (Dec 15 - Feb 15): 1512 hours, coverage_ratio == 0.70.
- Hemisphere-safe wrap-around: any season spanning the year boundary (not just 'Winter') gets
  exact actual_selected_hours and wrapped hour_start / hour_end.
- Canonical column order (..., nominal_hours, actual_selected_hours, coverage_ratio) is kept.
"""
import os

import pandas as pd
import pytest

import cea.import_export.result_summary as rs
from cea.analysis.final_energy.pv_analytics import calc_pv_analytics_by_period
from cea.inputlocator import InputLocator
from cea.utilities.date import season_mapping


@pytest.fixture(autouse=True)
def emission_context(monkeypatch):
    monkeypatch.setattr(rs, "EMISSION_CONTEXT", {
        "list_metrics_lifecycle_emissions": [],
        "list_metrics_operational_emissions": [],
        "hourly_colnames": [],
        "yearly_colnames": [],
    })


def _full_year_df():
    return pd.DataFrame({
        "date": pd.date_range("2022-01-01", periods=8760, freq="h"),
        "E_sys_kWh": [1.0] * 8760,
    })


def _full_year_pv_df():
    return pd.DataFrame({
        "date": pd.date_range("2022-01-01", periods=8760, freq="h"),
        "generation_kWh": [1.0] * 8760,
        "load_kWh": [2.0] * 8760,
    })


def _assert_coverage_column_order(df):
    cols = list(df.columns)
    idx_nom = cols.index("nominal_hours")
    idx_act = cols.index("actual_selected_hours")
    idx_cov = cols.index("coverage_ratio")
    assert idx_nom + 1 == idx_act and idx_act + 1 == idx_cov


def test_full_year_seasonal_coverage_and_column_order():
    df = _full_year_df()
    result, _ = rs.exec_aggregate_time_period(True, [[df]], ["seasonally"])
    seasonally = result[0][0].set_index("period")

    assert seasonally["coverage_ratio"].tolist() == [1.0, 1.0, 1.0, 1.0]
    assert seasonally.loc["Winter", "actual_selected_hours"] == 2160
    assert seasonally.loc["Winter", "hour_start"] > seasonally.loc["Winter", "hour_end"]
    _assert_coverage_column_order(result[0][0])


def test_feb_to_dec_winter_coverage_district_and_pv():
    # Feb 1 (hour 744) through Dec 31 (hour 8760): 8016 h total, Winter = Feb (672) + Dec (744) = 1416 h
    df = rs.slice_hourly_results_for_custom_time_period(744, 8760, _full_year_df())
    assert len(df) == 8016

    result, _ = rs.exec_aggregate_time_period(True, [[df]], ["seasonally"])
    seasonally = result[0][0].set_index("period")
    assert seasonally.loc["Winter", "actual_selected_hours"] == 1416
    assert seasonally.loc["Winter", "nominal_hours"] == 2160
    assert seasonally.loc["Winter", "coverage_ratio"] == pytest.approx(round(1416 / 2160, 2))
    assert seasonally.loc["Winter", "hour_start"] > seasonally.loc["Winter", "hour_end"]
    _assert_coverage_column_order(result[0][0])

    # PV analytics matches district coverage
    pv_df = rs.slice_hourly_results_for_custom_time_period(744, 8760, _full_year_pv_df())
    pv_seasonally = rs.add_nominal_actual_and_coverage(
        calc_pv_analytics_by_period(pv_df, "seasonally")
    ).set_index("period")
    assert pv_seasonally.loc["Winter", "actual_selected_hours"] == 1416
    assert pv_seasonally.loc["Winter", "coverage_ratio"] == pytest.approx(round(1416 / 2160, 2))
    _assert_coverage_column_order(pv_seasonally)


def test_feb_to_dec_winter_coverage_per_building(tmp_path):
    locator = InputLocator(str(tmp_path / "scenario"))
    summary_folder = str(tmp_path / "summary")
    df = rs.add_period_columns(
        rs.slice_hourly_results_for_custom_time_period(744, 8760, _full_year_df())
    )

    rs.exec_aggregate_building(
        locator,
        hour_start=744,
        hour_end=8760,
        summary_folder=summary_folder,
        list_metrics=["enduse_electricity_demand[kWh]"],
        bool_use_acronym=True,
        list_list_useful_cea_results=[[df]],
        list_buildings=["B1000"],
        list_appendix=["demand"],
        list_selected_time_period=["seasonally"],
    )

    out_path = locator.get_export_results_summary_cea_feature_time_resolution_buildings_file(
        summary_folder, "demand", "demand", "seasonally", 744, 8760
    )
    assert os.path.exists(out_path)
    out = pd.read_csv(out_path)
    winter = out.set_index("period").loc["Winter"]
    assert winter["actual_selected_hours"] == 1416
    assert winter["nominal_hours"] == 2160
    assert winter["coverage_ratio"] == pytest.approx(round(1416 / 2160, 2))
    _assert_coverage_column_order(out)


def test_contiguous_wrapped_winter_selection():
    # Dec 15 (348 * 24 = 8352) through Feb 15 ((31 + 15) * 24 = 1104): 17 + 31 + 15 = 63 days = 1512 h
    hour_start = 348 * 24
    hour_end = 46 * 24
    df = rs.slice_hourly_results_for_custom_time_period(hour_start, hour_end, _full_year_df())
    assert len(df) == 1512

    result, _ = rs.exec_aggregate_time_period(True, [[df]], ["seasonally"])
    winter = result[0][0].set_index("period").loc["Winter"]
    assert winter["actual_selected_hours"] == 1512
    assert winter["nominal_hours"] == 2160
    assert winter["coverage_ratio"] == pytest.approx(round(1512 / 2160, 2))


def test_hemisphere_safe_wrap_around_for_summer(monkeypatch):
    # Southern-hemisphere mapping where Summer is Dec/Jan/Feb and wraps across year boundary
    sh_season_mapping = {
        m: {"Winter": "Summer", "Summer": "Winter", "Spring": "Autumn", "Autumn": "Spring"}[s]
        for m, s in season_mapping.items()
    }
    monkeypatch.setattr(rs, "season_mapping", sh_season_mapping)
    import cea.analysis.final_energy.pv_analytics as pva
    monkeypatch.setattr(pva, "season_mapping", sh_season_mapping)

    # Feb-Dec selection: Summer has Feb (672) + Dec (744) = 1416 h across a gap
    df = rs.slice_hourly_results_for_custom_time_period(744, 8760, _full_year_df())
    result, _ = rs.exec_aggregate_time_period(True, [[df]], ["seasonally"])
    summer = result[0][0].set_index("period").loc["Summer"]
    assert summer["actual_selected_hours"] == 1416
    assert summer["hour_start"] > summer["hour_end"]

    pv_df = rs.slice_hourly_results_for_custom_time_period(744, 8760, _full_year_pv_df())
    pv_summer = rs.add_nominal_actual_and_coverage(
        calc_pv_analytics_by_period(pv_df, "seasonally")
    ).set_index("period").loc["Summer"]
    assert pv_summer["actual_selected_hours"] == 1416
    assert pv_summer["hour_start"] > pv_summer["hour_end"]
