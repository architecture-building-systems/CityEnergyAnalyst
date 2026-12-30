"""
Total area of each building surface group (e.g. ``walls_north``), as used by the radiation results.

Areas are constant over the year, so they are not part of the hourly ``{building}_radiation.csv``. They are derived from
the sensor areas in ``{building}_geometry.csv``. Results written before this change repeat the areas on every row of the
hourly file; these are still supported.
"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pandas as pd

from cea import MissingInputDataException

if TYPE_CHECKING:
    from cea.inputlocator import InputLocator

SURFACE_DIRECTION_LABELS = {'windows_east',
                            'windows_west',
                            'windows_south',
                            'windows_north',
                            'walls_east',
                            'walls_west',
                            'walls_south',
                            'walls_north',
                            'roofs_top',
                            'undersides_bottom',
                            }


def _read_areas_from_hourly_results(locator: InputLocator, building_name: str) -> pd.Series | None:
    """Return the areas repeated in older hourly results, or None if the file is missing or has no areas."""
    path = locator.get_radiation_building(building_name)
    if not os.path.exists(path):
        return None
    first_row = pd.read_csv(path, nrows=1)
    area_columns = [f"{label}_m2" for label in SURFACE_DIRECTION_LABELS if f"{label}_m2" in first_row.columns]
    if first_row.empty or not area_columns:
        return None
    return first_row[area_columns].iloc[0]


def surface_areas_exist(locator: InputLocator, building_name: str) -> bool:
    """Whether :func:`read_surface_areas` has a source to read the areas of this building from."""
    return (os.path.exists(locator.get_radiation_metadata(building_name))
            or _read_areas_from_hourly_results(locator, building_name) is not None)


def read_surface_areas(locator: InputLocator, building_name: str) -> pd.Series:
    """
    Read the total area of each surface group of a building.

    :return: areas in [m2], rounded to 2 decimals and indexed by ``{type}_{orientation}_m2`` (e.g. ``walls_north_m2``).
        Every label in ``SURFACE_DIRECTION_LABELS`` is present; surfaces the building does not have are 0.
    """
    areas = _read_areas_from_hourly_results(locator, building_name)

    if areas is None:
        metadata_path = locator.get_radiation_metadata(building_name)
        if not os.path.exists(metadata_path):
            raise MissingInputDataException(
                f"No surface areas found for building {building_name} (missing {metadata_path}). "
                "Please re-run the radiation script.")
        geometry = pd.read_csv(metadata_path, float_precision='round_trip')
        labels = geometry['TYPE'] + '_' + geometry['orientation']
        unrecognized = set(labels.unique()) - SURFACE_DIRECTION_LABELS
        if unrecognized:
            raise ValueError(f"Unrecognized surface names {unrecognized} in {metadata_path}")
        areas = geometry['AREA_m2'].groupby(labels).sum().add_suffix('_m2').round(2)

    return areas.reindex([f"{label}_m2" for label in sorted(SURFACE_DIRECTION_LABELS)], fill_value=0.0).astype(float)
