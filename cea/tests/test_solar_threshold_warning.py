import pandas as pd
from pyarrow import feather

import cea.config
from cea.utilities.solar_equations import filter_low_potential


def _write_sensor_inputs(tmp_path, sensors):
    """Write minimal feather radiation and metadata CSV files for `filter_low_potential`."""
    rad_data = {name: [float(total_wh)] for name, _, _, total_wh in sensors}
    rad_path = tmp_path / "sensors_rad.feather"
    feather.write_feather(pd.DataFrame(rad_data), rad_path)

    meta_rows = [
        {"SURFACE": name, "TYPE": srf_type, "AREA_m2": float(area_m2)}
        for name, srf_type, area_m2, _ in sensors
    ]
    meta_path = tmp_path / "sensors_meta.csv"
    pd.DataFrame(meta_rows).to_csv(meta_path, index=False)

    return str(rad_path), str(meta_path)


def _make_config(threshold_kwh):
    config = cea.config.Configuration(cea.config.DEFAULT_CONFIG)
    config.solar.annual_radiation_threshold = threshold_kwh
    config.solar.panel_on_roof = True
    config.solar.panel_on_wall = True
    return config


def test_warns_when_sensors_fall_within_boundary_band(tmp_path, capsys):
    rad_path, meta_path = _write_sensor_inputs(
        tmp_path,
        [
            ("s0", "roofs", 10.0, 795_000.0),   # -0.625% (inside band, excluded)
            ("s1", "walls", 5.5, 805_000.0),    # +0.625% (inside band, included)
            ("s2", "roofs", 12.0, 1_100_000.0), # far above band (included)
        ],
    )
    _, _, _, meta_clean = filter_low_potential(rad_path, meta_path, _make_config(800.0))

    assert list(meta_clean.index) == ["s1", "s2"]
    out = capsys.readouterr().out
    assert "Note: 2 sensor(s) (15.5 m2)" in out
    assert "annual-radiation-threshold (800 kWh/m2/yr)" in out


def test_no_warning_when_sensors_are_far_from_threshold(tmp_path, capsys):
    rad_path, meta_path = _write_sensor_inputs(
        tmp_path,
        [
            ("s0", "walls", 10.0, 500_000.0),
            ("s1", "roofs", 10.0, 1_200_000.0),
        ],
    )
    _, _, _, meta_clean = filter_low_potential(rad_path, meta_path, _make_config(800.0))

    assert list(meta_clean.index) == ["s1"]
    assert capsys.readouterr().out == ""


def test_no_warning_when_threshold_is_zero(tmp_path, capsys):
    rad_path, meta_path = _write_sensor_inputs(
        tmp_path,
        [
            ("s0", "walls", 10.0, 0.0),
            ("s1", "roofs", 10.0, 800_000.0),
        ],
    )
    _, _, _, meta_clean = filter_low_potential(rad_path, meta_path, _make_config(0.0))

    assert list(meta_clean.index) == ["s0", "s1"]
    assert capsys.readouterr().out == ""


def test_excluded_windows_and_undersides_do_not_trigger_warning(tmp_path, capsys):
    rad_path, meta_path = _write_sensor_inputs(
        tmp_path,
        [
            ("s0", "windows", 10.0, 800_000.0),
            ("s1", "undersides", 10.0, 801_000.0),
            ("s2", "roofs", 10.0, 1_200_000.0),
        ],
    )
    _, _, _, meta_clean = filter_low_potential(rad_path, meta_path, _make_config(800.0))

    assert list(meta_clean.index) == ["s2"]
    assert capsys.readouterr().out == ""
