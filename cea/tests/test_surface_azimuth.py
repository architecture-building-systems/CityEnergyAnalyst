"""`calc_surface_azimuth` is called with whole sensor columns, including a column of one sensor."""

import numpy as np
import pandas as pd
import pytest

from cea.utilities.solar_equations import calc_surface_azimuth


def test_scalar_input_returns_a_float():
    azimuth = calc_surface_azimuth(0.5, 0.5, 45.0)
    assert isinstance(azimuth, float)


@pytest.mark.parametrize('as_column', [np.array, pd.Series], ids=['array', 'series'])
def test_a_single_sensor_column_stays_a_column(as_column):
    # a building with one sensor: numpy refuses float() on a one-element 1-D array
    azimuth = calc_surface_azimuth(as_column([0.5]), as_column([0.5]), as_column([45.0]))
    assert np.shape(azimuth) == (1,)
    assert azimuth[0] == pytest.approx(calc_surface_azimuth(0.5, 0.5, 45.0))


def test_a_column_of_sensors_is_evaluated_elementwise():
    xdir, ydir, tilt = np.array([0.5, -0.5, 0.2]), np.array([0.5, -0.5, -0.3]), np.array([45.0, 45.0, 30.0])
    azimuth = calc_surface_azimuth(xdir, ydir, tilt)
    expected = [calc_surface_azimuth(x, y, b) for x, y, b in zip(xdir, ydir, tilt)]
    assert azimuth == pytest.approx(expected)


@pytest.mark.parametrize('xdir, ydir, expected', [
    (0.0, -0.5, 180.0),   # tilted towards south
    (0.5, 0.0, 90.0),     # east
    (-0.5, 0.0, 270.0),   # west
    (0.0, 0.5, 0.0),      # north
    (0.35, -0.35, 135.0),  # south-east (was swapped with south-west before #4143)
    (-0.35, -0.35, 225.0),  # south-west
], ids=['south', 'east', 'west', 'north', 'south-east', 'south-west'])
def test_azimuth_follows_the_surface_normal(xdir, ydir, expected):
    tilt = np.degrees(np.arcsin(np.hypot(xdir, ydir)))
    assert calc_surface_azimuth(xdir, ydir, tilt) == pytest.approx(expected)


def test_flat_sensors_face_south():
    # panels on flat roofs are tilted towards the equator (northern hemisphere): south, not north
    assert calc_surface_azimuth(0.0, 0.0, 0.0) == pytest.approx(180.0)
    assert calc_surface_azimuth(0.01, 0.01, 1.0) == pytest.approx(180.0)


def test_flat_sensors_face_north_in_the_southern_hemisphere():
    # optimal_angle_and_tilt tilts flat-roof panels towards the equator
    assert calc_surface_azimuth(0.0, 0.0, 0.0, latitude=-35.0) == pytest.approx(0.0)
    assert calc_surface_azimuth(0.0, -0.5, 30.0, latitude=-35.0) == pytest.approx(180.0)  # tilted roofs keep their normal


@pytest.mark.parametrize('panel_type', ['FP', 'ET'])
def test_beam_iam_takes_the_north_based_azimuth(panel_type):
    # PVT passes the sensor azimuth (north = 0) and calc_IAM_beam_SC converts it: a south-facing panel tilted 30 degree
    # with the sun due south at zenith 30 degree has normal incidence, so its IAM equals the one at 0 degree
    from cea.technologies.solar.solar_collector import calc_IAM_beam_SC
    sun = pd.DataFrame({'Az': [180.0], 'Sz': [30.0]})
    normal = pd.DataFrame({'Az': [180.0], 'Sz': [0.0]})
    iam = calc_IAM_beam_SC(sun, 180.0, 30.0, panel_type, 48.3)
    iam_normal = calc_IAM_beam_SC(normal, 180.0, 0.0, panel_type, 48.3)
    assert iam[0] == pytest.approx(iam_normal[0], abs=1e-3)
