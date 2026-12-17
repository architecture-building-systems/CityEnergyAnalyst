"""Regression tests for the removable singularity at normal solar incidence."""

import numpy as np
import pvlib
import pytest

from cea.technologies.solar import constants
from cea.technologies.solar.photovoltaic import (
    calc_absorbed_radiation_PV,
    calc_diffuseground_comp,
)


@pytest.fixture
def panel_properties():
    # A constant air-mass modifier isolates the glazing and incidence calculation.
    return {'PV_a0': 1.0, 'PV_a1': 0.0, 'PV_a2': 0.0,
            'PV_a3': 0.0, 'PV_a4': 0.0, 'PV_th': 0.002}


@pytest.mark.parametrize('irradiance', [0.0, 800.0])
def test_normal_incidence_has_finite_absorption(panel_properties, irradiance):
    # Sun at zenith, horizontal panel: no diffuse or ground-reflected contribution.
    incidence = np.radians(pvlib.irradiance.aoi(0.0, 0.0, 0.0, 0.0))
    assert incidence == 0.0
    diffuse_angle, ground_angle = calc_diffuseground_comp(0.0)
    with np.errstate(divide='raise', invalid='raise'):
        absorbed = calc_absorbed_radiation_PV(
            irradiance, irradiance, 0.0, 0.0, 0.0, incidence,
            diffuse_angle, ground_angle, panel_properties, 47.0, 8.0)
    normal_transmittance = np.exp(-constants.K * panel_properties['PV_th']) * (
        1 - ((constants.n - 1) / (constants.n + 1)) ** 2)
    assert isinstance(absorbed, float)
    assert absorbed == pytest.approx(irradiance * normal_transmittance)


@pytest.mark.parametrize('as_scalar', [True, False], ids=['scalar', 'mixed-array'])
def test_tilted_panel_absorption_matches_physical_iam(panel_properties, as_scalar):
    # Both corrected azimuths are south-based: this yields exactly zero incidence.
    normal_incidence = pvlib.irradiance.aoi(30.0, 0.0, 30.0, 0.0)
    assert normal_incidence == 0.0
    angles = normal_incidence if as_scalar else np.array([normal_incidence, 1e-6, 30.0, 80.0])
    tilt = np.radians(30.0)
    diffuse_angle, ground_angle = calc_diffuseground_comp(tilt)
    with np.errstate(divide='raise', invalid='raise'):
        absorbed = calc_absorbed_radiation_PV(
            900.0, 800.0, 100.0, tilt, tilt, np.radians(angles),
            diffuse_angle, ground_angle, panel_properties, 47.0, 8.0)

    # pvlib's physical IAM independently evaluates the same glazing model,
    # including its analytical limit at normal incidence.
    iam = pvlib.iam.physical(
        angles, n=constants.n, K=constants.K, L=panel_properties['PV_th'])
    diffuse_iam, ground_iam = pvlib.iam.physical(
        np.degrees([diffuse_angle, ground_angle]),
        n=constants.n, K=constants.K, L=panel_properties['PV_th'])
    normal_transmittance = np.exp(-constants.K * panel_properties['PV_th']) * (
        1 - ((constants.n - 1) / (constants.n + 1)) ** 2)
    expected = normal_transmittance * (
        iam * 800.0 * np.cos(np.radians(angles)) / np.cos(tilt)
        + diffuse_iam * 100.0 * (1 + np.cos(tilt)) / 2
        + ground_iam * 900.0 * constants.Pg * (1 - np.cos(tilt)) / 2)
    assert np.shape(absorbed) == np.shape(angles)
    assert np.all(np.isfinite(absorbed))
    np.testing.assert_allclose(absorbed, expected, rtol=1e-12)
