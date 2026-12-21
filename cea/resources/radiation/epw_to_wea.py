"""Pure-Python EPW to DAYSIM/Radiance ``.wea`` weather file converter."""

import csv


def epw_to_wea(epw_weather_path: str, wea_weather_path: str) -> str:
    """Convert an EnergyPlus Weather (``.epw``) file to a DAYSIM/Radiance ``.wea`` file.

    Replaces DAYSIM's ``epw2wea`` C binary, which copies both file paths into fixed 200-byte
    stack buffers with unchecked ``strcpy`` and traps on long paths (see #4080). Produces the
    standard ``.wea`` format consumed by both DAYSIM's ``ds_illum`` and upstream Radiance's
    ``gendaymtx``.

    :param str epw_weather_path: Path to input ``.epw`` weather file.
    :param str wea_weather_path: Path to output ``.wea`` weather file.
    :return: Site header block matching ``epw2wea`` stdout (west-positive longitude/timezone).
    :rtype: str
    :raises ValueError: If a required header is missing or the file does not contain hourly data.
    """
    with open(epw_weather_path, encoding="utf-8", errors="replace", newline="") as epw_file:
        # EPW fields are not quoted: a stray '"' in a header comment must not swallow the following lines.
        reader = csv.reader(epw_file, quoting=csv.QUOTE_NONE)
        site_row = next(reader, None)
        if not site_row or site_row[0].strip() != "LOCATION":
            raise ValueError(f"epw_to_wea: {epw_weather_path} does not start with a LOCATION header")

        station_name = site_row[1].strip()
        station_region = site_row[3].strip()
        epw_lat = site_row[6].strip()
        epw_lon = float(site_row[7])
        tz_hours = float(site_row[8])
        epw_elev = site_row[9].strip()

        lon_str = f"{-epw_lon:.2f}"
        tz_header_str = f"{-15.0 * tz_hours:.2f}"
        # epw2wea truncates half-hour time zones in the .wea header (UTC+5:30 -> -75); write the exact value instead.
        # ds_illum takes the time zone from the project header and only checks this one for a mismatch warning.
        tz_wea_str = f"{-15.0 * int(tz_hours):.0f}" if tz_hours.is_integer() else f"{-15.0 * tz_hours:.2f}"

        site_headers = (
            f"place {station_name}_{station_region}\n"
            f"latitude {epw_lat}\n"
            f"longitude {lon_str}\n"
            f"time_zone {tz_header_str}\n"
            f"site_elevation {epw_elev}\n"
            "weather_data_file_units 1\n"
        )
        wea_header = (
            f"place {station_name}_{station_region}\n"
            f"latitude {epw_lat}\n"
            f"longitude {lon_str}\n"
            f"time_zone {tz_wea_str}\n"
            f"site_elevation {epw_elev}\n"
            "weather_data_file_units 1\n"
        )

        # Skip EPW header lines 2-7 (6 lines), then read line 8 (DATA PERIODS).
        for _ in range(6):
            next(reader, None)
        data_periods = next(reader, None)
        if not data_periods or len(data_periods) < 3 or data_periods[0].strip() != "DATA PERIODS":
            raise ValueError(f"epw_to_wea: {epw_weather_path} is missing a valid DATA PERIODS header")

        records_per_hour = int(data_periods[2])
        if records_per_hour != 1:
            raise ValueError(
                f"epw_to_wea: {epw_weather_path} declares {records_per_hour} records per hour in its DATA PERIODS "
                "header, but CEA needs hourly weather data (1 record per hour)"
            )
        # EPW hours mark the end of the interval; .wea timestamps are its midpoint.
        half_step_hours = 0.5

        with open(wea_weather_path, "w", encoding="utf-8", newline="\n") as wea_file:
            wea_file.write(wea_header)
            for row in reader:
                if not row:
                    continue
                month = int(row[1])
                day = int(row[2])
                # Ignore the minute field (row[4]): EPW sources fill it with 0, 30 or 60 on hourly rows
                # (e.g. Climate.OneBuilding TMYx files for Asia use 30 everywhere), so it says nothing about timing.
                hour = int(row[3])
                dir_norm_rad = float(row[14])
                dif_hor_rad = float(row[15])
                wea_file.write(f"{month} {day} {hour - half_step_hours:.3f} {dir_norm_rad:.0f} {dif_hor_rad:.0f}\n")

    return site_headers
