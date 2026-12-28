"""
The weather-helper script sets the weather data used (``inputs/weather.epw``) for simulations.
"""

import os
import shutil
from io import BytesIO
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import geopandas as gpd
import requests
import cea.datamanagement.weather_helper.epwmorpher as epwmorpher

import cea.config
import cea.databases
import cea.inputlocator
from cea.datamanagement.provenance import ONEBUILDING_ATTRIBUTION, record_input_provenance

__author__ = "Daren Thomas"
__copyright__ = "Copyright 2019, Architecture and Building Systems - ETH Zurich"
__credits__ = ["Daren Thomas"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Reynold Mok"
__email__ = "cea@arch.ethz.ch"
__status__ = "Production"

from cea.datamanagement.weather_helper.generate_weather_data_sources import WEATHER_DATA_LOCATION


def fetch_weather_data(weather_file: str, zone_file: str):
    """
    Fetch weather data from Climate.OneBuilding based on zone location

    """
    zone_gdf = gpd.read_file(zone_file)
    weather_data = gpd.read_file(WEATHER_DATA_LOCATION)

    # Find nearest weather data based on centroid of zone
    centroid = zone_gdf.make_valid().to_crs(weather_data.crs).union_all().centroid
    index = weather_data.sindex.nearest(centroid)[1][0]
    url = f"https://climate.onebuilding.org/{weather_data.iloc[index]['url']}"
    data_source_url = "https://climate.onebuilding.org/sources/default.html"

    print(f"Downloading weather data: {url}")
    r = requests.get(url)
    if r.status_code != 200:
        raise ValueError(f"Failed to download weather data from {url}")

    epw_found = False
    with TemporaryDirectory() as tmpdir, ZipFile(BytesIO(r.content)) as z:
        for file_info in z.infolist():
            if file_info.filename.endswith('.epw'):
                z.extract(file_info, tmpdir)
                shutil.copyfile(os.path.join(tmpdir, file_info.filename), weather_file)
                epw_found = True
    if not epw_found:
        raise ValueError(f"No EPW file found in the weather data downloaded from {url}")
    print(f"For more information about TMYx weather files, visit {data_source_url}")
    return {"url": url, "data_source_url": data_source_url}


def _is_bundled_weather_file(path: str) -> bool:
    bundled_weather_dir = os.path.realpath(os.path.join(os.path.dirname(cea.databases.__file__), "weather"))
    resolved = os.path.realpath(path)
    try:
        return os.path.commonpath([bundled_weather_dir, resolved]) == bundled_weather_dir
    except ValueError:
        return False


def copy_weather_file(source_weather_file, locator, *, source_filename: str | None = None):
    """
    Copy a weather file to the scenario's inputs.

    :param string source_weather_file: path to a weather file (``*.epw``)
    :param cea.inputlocator.InputLocator locator: use the InputLocator to find output path
    :param string source_filename: original filename to record in provenance when copying from a temp path
    :return: (this script doesn't return anything)
    """
    from shutil import copyfile
    if not os.path.exists(source_weather_file):
        raise ValueError(f"Could not find weather file: {source_weather_file}")

    weather_path = locator.get_weather_file()
    locator.ensure_parent_folder_exists(weather_path)
    copyfile(source_weather_file, weather_path)

    filename = source_filename or os.path.basename(source_weather_file)
    if _is_bundled_weather_file(source_weather_file):
        source = "bundled"
        attribution = "City Energy Analyst bundled weather database"
    else:
        source = "user"
        attribution = ""

    record_input_provenance(
        locator,
        "weather",
        weather_path,
        source=source,
        attribution=attribution,
        details={"filename": filename},
    )

    print(f"Weather for scenario [{os.path.basename(locator.scenario)}] has been set to "
          f"{os.path.basename(source_weather_file)}")


def main(config: cea.config.Configuration):
    """
    Assign the weather file to the input folder.

    :param cea.config.Configuration config: Configuration object for this script
    :return:
    """
    locator = cea.inputlocator.InputLocator(config.scenario)
    weather = config.weather_helper.weather

    if not weather:
        raise ValueError("No weather file provided. "
                        "Please specify a weather file or select an option to fetch data automatically.")

    weather_path = locator.get_weather_file()
    if config.weather_helper.weather == 'climate.onebuilding.org':
        print("No weather provided, fetching from online sources.")
        locator.ensure_parent_folder_exists(weather_path)
        meta = fetch_weather_data(weather_path, locator.get_zone_geometry())
        record_input_provenance(
            locator,
            "weather",
            weather_path,
            source="climate.onebuilding.org",
            attribution=ONEBUILDING_ATTRIBUTION,
            url=meta["url"],
            details={"data_source_url": meta["data_source_url"]},
        )
    elif config.weather_helper.weather == 'pyepwmorph':
        # Ensure the weather file exists before morphing
        if not os.path.exists(weather_path):
            raise FileNotFoundError(f"Unable to morph weather file: File not found at {weather_path}. "
                                    f"Please provide a valid weather file path by fetching or importing it.")
        print(f"Morphing weather file {weather_path} using pyepwmorph")
        epwmorpher.main(config)
    else:
        print(f"Copying weather file {weather} to {weather_path}")
        copy_weather_file(weather, locator)


if __name__ == '__main__':
    main(cea.config.Configuration())
