import os
import shutil
import subprocess
import tempfile

import cea_external_tools
import pytest

from cea.resources.radiation.epw_to_wea import epw_to_wea
from cea.resources.radiation.radiance import CEADaySim
from cea.tests.paths import REPO_ROOT

WEATHER_FILES = [
    REPO_ROOT / "cea" / "databases" / "weather" / "Zug-inducity_1990_2010_TMY.epw",
    REPO_ROOT / "cea" / "databases" / "weather" / "Singapore-Changi_1990_2010_TMY.epw",
]


@pytest.mark.parametrize("epw_path", WEATHER_FILES, ids=lambda p: p.name)
def test_epw_to_wea_matches_daysim_binary(epw_path):
    bin_dir = cea_external_tools.get_bin_path()
    epw2wea_bin = os.path.join(bin_dir, "epw2wea")
    if os.name == "nt" and not os.path.exists(epw2wea_bin):
        epw2wea_bin = f"{epw2wea_bin}.exe"

    # Use short paths for the C binary so epw2wea's fixed 200-byte buffer does not trap.
    with tempfile.TemporaryDirectory(prefix="epw_") as short_dir:
        short_epw = os.path.join(short_dir, "in.epw")
        bin_wea = os.path.join(short_dir, "bin.wea")
        py_wea = os.path.join(short_dir, "py.wea")
        if max(len(short_epw.encode()), len(bin_wea.encode())) >= 199:
            pytest.skip("Temporary directory path too long for epw2wea's 200-byte C buffer")
        shutil.copy2(epw_path, short_epw)

        proc = subprocess.run([epw2wea_bin, short_epw, bin_wea], capture_output=True, check=True)
        bin_stdout = proc.stdout.decode("utf-8").replace("\r", "")
        with open(bin_wea, "rb") as f:
            bin_bytes = f.read().replace(b"\r\n", b"\n")

        py_stdout = epw_to_wea(short_epw, py_wea)
        with open(py_wea, "rb") as f:
            py_bytes = f.read()

    assert py_stdout == bin_stdout
    assert py_bytes == bin_bytes


def test_epw_to_wea_handles_paths_over_200_chars(tmp_path):
    nested_in = tmp_path / ("a" * 60) / ("b" * 60) / ("c" * 60) / ("d" * 60)
    nested_out = tmp_path / ("x" * 60) / ("y" * 60) / ("z" * 60) / ("w" * 60)
    nested_in.mkdir(parents=True)
    nested_out.mkdir(parents=True)

    long_epw = nested_in / "weather_input.epw"
    long_wea = nested_out / "weather_output.wea"
    assert len(str(long_epw)) > 240
    assert len(str(long_wea)) > 240

    shutil.copy2(WEATHER_FILES[0], long_epw)
    header = epw_to_wea(str(long_epw), str(long_wea))

    assert header.startswith("place Inducity-Zug_-\n")
    with open(long_wea, encoding="utf-8") as f:
        lines = f.readlines()
    assert len(lines) == 8766


def test_epw_to_wea_rejects_invalid_header(tmp_path):
    bad_epw = tmp_path / "bad.epw"
    bad_epw.write_text("NOT_A_LOCATION,foo,bar\n", encoding="utf-8")
    out_wea = tmp_path / "out.wea"

    with pytest.raises(ValueError, match="LOCATION"):
        epw_to_wea(str(bad_epw), str(out_wea))


def test_epw_to_wea_rejects_missing_data_periods_header(tmp_path):
    data_row = ",".join(["2005", "1", "1", "1", "60"] + ["0"] * 30)
    lines = [
        "LOCATION,TestCity,-,CH,MN7,999,47.0,8.5,1,400",
        "DESIGN CONDITIONS,0",
        "TYPICAL/EXTREME PERIODS,0",
        "GROUND TEMPERATURES,0",
        "HOLIDAYS/DAYLIGHT SAVINGS,No,0,0,0",
        "COMMENTS 1,",
        "COMMENTS 2,",
        data_row,
    ]
    bad_epw = tmp_path / "missing_data_periods.epw"
    bad_epw.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out_wea = tmp_path / "out.wea"

    with pytest.raises(ValueError, match="DATA PERIODS"):
        epw_to_wea(str(bad_epw), str(out_wea))


@pytest.mark.parametrize("records_per_hour", ["0", "4"])
def test_epw_to_wea_rejects_non_hourly_data_periods(tmp_path, records_per_hour):
    lines = WEATHER_FILES[0].read_text(encoding="utf-8", errors="replace").splitlines()
    data_periods = lines[7].split(",")
    assert data_periods[0] == "DATA PERIODS"
    data_periods[2] = records_per_hour
    lines[7] = ",".join(data_periods)
    non_hourly_epw = tmp_path / "non_hourly.epw"
    non_hourly_epw.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out_wea = tmp_path / "out.wea"

    with pytest.raises(ValueError, match="hourly weather data"):
        epw_to_wea(str(non_hourly_epw), str(out_wea))
    assert not out_wea.exists()


@pytest.mark.parametrize("comments", [
    ('COMMENTS 1,"unbalanced', "COMMENTS 2,"),
    ('COMMENTS 1,"opened here', 'COMMENTS 2,closed here"'),
], ids=["unbalanced", "spans_two_lines"])
def test_epw_to_wea_ignores_quotes_in_header_comments(tmp_path, comments):
    lines = WEATHER_FILES[0].read_text(encoding="utf-8", errors="replace").splitlines()
    clean_epw = tmp_path / "clean.epw"
    clean_epw.write_text("\n".join(lines) + "\n", encoding="utf-8")
    lines[5:7] = comments
    quoted_epw = tmp_path / "quoted.epw"
    quoted_epw.write_text("\n".join(lines) + "\n", encoding="utf-8")

    clean_wea, quoted_wea = tmp_path / "clean.wea", tmp_path / "quoted.wea"
    assert epw_to_wea(str(quoted_epw), str(quoted_wea)) == epw_to_wea(str(clean_epw), str(clean_wea))
    assert quoted_wea.read_bytes() == clean_wea.read_bytes()


def test_execute_epw2wea_does_not_invoke_subprocess(tmp_path):
    staging = tmp_path / "staging"
    dummy_bin = tmp_path / "no_binaries_here"
    dummy_bin.mkdir()

    cea_daysim = CEADaySim(str(staging), str(dummy_bin))
    cea_daysim.execute_epw2wea(str(WEATHER_FILES[0]), ground_reflectance=0.25)

    assert os.path.exists(cea_daysim.wea_weather_path)
    assert "ground_reflectance 0.25\n" in cea_daysim.site_info
    weather_info = staging / "common_inputs" / "weather_info.txt"
    assert weather_info.exists()


@pytest.mark.parametrize("minute", ["0", "30"])
def test_weather_readers_ignore_minute_column(tmp_path, minute):
    from cea.utilities.epwreader import epw_reader

    lines = WEATHER_FILES[0].read_text(encoding="utf-8", errors="replace").splitlines()
    assert lines[8].split(",")[4] == "60"
    for i in range(8, len(lines)):
        fields = lines[i].split(",")
        fields[4] = minute
        lines[i] = ",".join(fields)
    shifted_epw = tmp_path / "shifted.epw"
    shifted_epw.write_text("\n".join(lines) + "\n", encoding="utf-8")

    original_wea, shifted_wea = tmp_path / "original.wea", tmp_path / "shifted.wea"
    epw_to_wea(str(WEATHER_FILES[0]), str(original_wea))
    epw_to_wea(str(shifted_epw), str(shifted_wea))
    assert shifted_wea.read_bytes() == original_wea.read_bytes()

    original, shifted = epw_reader(str(WEATHER_FILES[0])), epw_reader(str(shifted_epw))
    assert (shifted["date"] == original["date"]).all()
    assert shifted.drop(columns="minute").equals(original.drop(columns="minute"))
