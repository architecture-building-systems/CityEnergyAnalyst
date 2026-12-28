"""Unit tests for scenario input provenance (``inputs/provenance.json``)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import shutil
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

import geopandas as gpd
import networkx as nx
import numpy as np
import pandas as pd
import pytest
from aiocache import SimpleMemoryCache
from aiocache.serializers import PickleSerializer
from fastapi import FastAPI
from fastapi.testclient import TestClient
from osmnx._errors import ResponseStatusCodeError
from shapely import LineString, box

import cea.config
import cea.databases
import cea.interfaces.dashboard.lib.cache.provider as cache_provider
from cea.datamanagement import (
    provenance,
    streets_helper,
    surroundings_helper,
    zone_helper,
)
from cea.datamanagement.building_sources import overture as overture_source
from cea.datamanagement.provenance import (
    OSM_ATTRIBUTION,
    OVERTURE_ATTRIBUTION,
    clear_verification_cache,
    read_input_provenance,
    record_input_provenance,
    verify_input_provenance,
)
from cea.datamanagement.weather_helper import epwmorpher, weather_helper
from cea.inputlocator import InputLocator
from cea.interfaces.dashboard.api import inputs as inputs_api
from cea.interfaces.dashboard.api import project as project_api
from cea.interfaces.dashboard.api.utils import get_effective_scenario
from cea.interfaces.dashboard.lib.cache.settings import CACHE_NAME
from cea.interfaces.dashboard.settings import Settings
from cea.tests.datamanagement.fakes import (
    fake_features_from_polygon,
    fake_overture_layer,
    fake_terrain_tiles,
    osm_buildings,
    overture_building_parts,
    overture_buildings,
)
from cea.utilities.fingerprint import hash_files
from cea.utilities.standardize_coordinates import get_projected_coordinate_system

SITE_WGS84 = box(8.5130, 47.1755, 8.5155, 47.1780)
BUILDING_A = box(8.5135, 47.1760, 8.5138, 47.1763)
BUILDING_B = box(8.5141, 47.1760, 8.5144, 47.1763)
NEIGHBOUR_WGS84 = box(8.5157, 47.1760, 8.5160, 47.1763)
UTM32N = get_projected_coordinate_system(47.1767, 8.5143)


@pytest.fixture(autouse=True)
def _reset_provenance_cache():
    clear_verification_cache()
    yield
    clear_verification_cache()


def _make_scenario(tmp_path, name="baseline"):
    config = cea.config.Configuration(cea.config.DEFAULT_CONFIG)
    config.project = str(tmp_path)
    config.scenario_name = name
    locator = InputLocator(config.scenario)
    construction_csv = locator.get_database_archetypes_construction_type()
    os.makedirs(os.path.dirname(construction_csv), exist_ok=True)
    pd.DataFrame(
        {"year_start": [0, 2000], "year_end": [1999, 2100], "const_type": ["STANDARD1", "STANDARD2"]}
    ).to_csv(construction_csv, index=False)
    os.makedirs(locator.get_building_geometry_folder(), exist_ok=True)
    gpd.GeoDataFrame({"name": ["site"]}, geometry=[SITE_WGS84], crs="EPSG:4326").to_file(
        locator.get_site_polygon()
    )
    return config, locator


def _write_zone_shp(locator, geom=BUILDING_A, crs="EPSG:4326"):
    os.makedirs(locator.get_building_geometry_folder(), exist_ok=True)
    gdf = gpd.GeoDataFrame({"name": ["B1000"], "floors_ag": [3], "height_ag": [9.0]}, geometry=[geom], crs=crs)
    gdf.to_file(locator.get_zone_geometry())
    return gdf


def _write_weather(locator, content="LOCATION,Zug\n"):
    os.makedirs(os.path.dirname(locator.get_weather_file()), exist_ok=True)
    with open(locator.get_weather_file(), "w", encoding="utf-8") as handle:
        handle.write(content)


def _edit_provenance(locator, edit):
    document = read_input_provenance(locator)
    edit(document["entries"])
    with open(locator.get_input_provenance_file(), "w", encoding="utf-8") as handle:
        json.dump(document, handle)


def _make_morph_scenario(tmp_path):
    config, locator = _make_scenario(tmp_path)
    config.weather_helper.year = 2050
    config.weather_helper.climate_pathway = "Moderate"
    config.weather_helper.percentile = "50"
    config.weather_helper.variables = ["temperature"]
    _write_weather(locator)
    return config, locator


def _record_onebuilding_weather(locator):
    record_input_provenance(
        locator,
        "weather",
        locator.get_weather_file(),
        source="climate.onebuilding.org",
        attribution="Climate.OneBuilding.Org",
        url="https://climate.onebuilding.org/test.zip",
    )


@contextlib.contextmanager
def _fake_morphing(locator, on_load=lambda: None, on_download=lambda: None):
    """Stub pyepwmorph, with hooks that run while the EPW is loaded and while climate models are downloaded."""
    epw = MagicMock()
    epw.location = {"longitude": 8.51, "latitude": 47.17}
    epw.detect_baseline_range.return_value = (1990, 2010)

    morph_config = MagicMock()
    morph_config.epw = epw
    morph_config.output_directory = os.path.dirname(locator.get_weather_file())
    morph_config.model_pathways = ["historical", "Middle of the Road"]
    morph_config.model_variables = ["tas"]
    morph_config.model_sources = ["MRI-ESM2-0"]
    morph_config.user_variables = ["temperature"]
    morph_config.baseline_range = (1990, 2010)
    morph_config.percentiles = [50]

    morphed = MagicMock()
    morphed.dataframe = {"year": 2000}
    counter = {"n": 0}

    def write(path):
        counter["n"] += 1
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f"morphed-{counter['n']}")

    morphed.write_to_file.side_effect = write

    def load(*args, **kwargs):
        on_load()
        return morph_config

    def download(*args, **kwargs):
        on_download()
        return {}

    with (
        patch.object(epwmorpher.pyepwmorph_io, "Epw", return_value=epw),
        patch.object(epwmorpher.pyepwmorph_config, "MorphConfig", side_effect=load),
        patch.object(epwmorpher.pyepwmorph_workflow, "iterate_compile_model_data", side_effect=download),
        patch.object(epwmorpher.pyepwmorph_workflow, "morph_epw", return_value=morphed),
    ):
        yield


class TestFingerprintBaseDir:
    def test_hash_files_base_dir_is_portable_across_copies(self, tmp_path):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        (src / "inputs").mkdir(parents=True)
        file_a = src / "inputs" / "a.txt"
        file_b = src / "inputs" / "b.txt"
        file_a.write_text("alpha", encoding="utf-8")
        file_b.write_text("beta", encoding="utf-8")

        shutil.copytree(src, dst)

        hash_src = hash_files([str(file_a), str(file_b)], base_dir=str(src))
        hash_dst = hash_files(
            [str(dst / "inputs" / "b.txt"), str(dst / "inputs" / "a.txt")],
            base_dir=str(dst),
        )
        assert hash_src == hash_dst

        (dst / "inputs" / "b.txt").write_text("beta-modified", encoding="utf-8")
        hash_modified = hash_files(
            [str(dst / "inputs" / "a.txt"), str(dst / "inputs" / "b.txt")],
            base_dir=str(dst),
        )
        assert hash_modified != hash_src


class TestProvenanceCore:
    def test_missing_and_corrupt_provenance_return_empty(self, tmp_path):
        _, locator = _make_scenario(tmp_path)
        assert verify_input_provenance(locator) == {
            "schema_version": 1,
            "entries": {},
            "attributions": [],
        }

        os.makedirs(locator.get_input_folder(), exist_ok=True)
        with open(locator.get_input_provenance_file(), "w", encoding="utf-8") as handle:
            handle.write("{not valid json")

        assert read_input_provenance(locator) == {"schema_version": 1, "entries": {}}

    def test_record_merges_keys_and_tracks_shapefile_sidecars(self, tmp_path):
        _, locator = _make_scenario(tmp_path)
        _write_zone_shp(locator)

        weather_path = locator.get_weather_file()
        os.makedirs(os.path.dirname(weather_path), exist_ok=True)
        with open(weather_path, "w", encoding="utf-8") as handle:
            handle.write("epw-content")

        record_input_provenance(
            locator,
            "zone",
            locator.get_zone_geometry(),
            source="osm",
            license="ODbL-1.0",
            attribution=OSM_ATTRIBUTION,
        )
        record_input_provenance(
            locator,
            "weather",
            weather_path,
            source="climate.onebuilding.org",
            attribution="Climate.OneBuilding.Org",
        )

        verified = verify_input_provenance(locator)
        assert set(verified["entries"]) == {"zone", "weather"}
        assert verified["entries"]["zone"]["status"] == "verified"
        assert "inputs/building-geometry/zone.dbf" in verified["entries"]["zone"]["files"]
        assert verified["entries"]["weather"]["status"] == "verified"
        assert verified["attributions"] == [OSM_ATTRIBUTION, "Climate.OneBuilding.Org"]

    def test_status_transitions_verified_to_stale_to_missing(self, tmp_path):
        _, locator = _make_scenario(tmp_path)
        _write_zone_shp(locator)

        record_input_provenance(
            locator,
            "zone",
            locator.get_zone_geometry(),
            source="osm",
            attribution=OSM_ATTRIBUTION,
        )
        assert verify_input_provenance(locator)["entries"]["zone"]["status"] == "verified"

        # Modify attribute (dbf) only — hash must flip to stale while keeping attribution
        zone_df = gpd.read_file(locator.get_zone_geometry())
        zone_df["floors_ag"] = 9
        zone_df.to_file(locator.get_zone_geometry())

        stale = verify_input_provenance(locator)
        assert stale["entries"]["zone"]["status"] == "stale"
        assert stale["attributions"] == [OSM_ATTRIBUTION]

        # Delete backing file — status becomes missing and attribution drops
        os.remove(locator.get_zone_geometry())
        missing = verify_input_provenance(locator)
        assert missing["entries"]["zone"]["status"] == "missing"
        assert missing["attributions"] == []

    def test_path_traversal_entry_is_rejected_as_missing(self, tmp_path):
        _, locator = _make_scenario(tmp_path)
        outside = tmp_path / "secret.txt"
        outside.write_text("do-not-read", encoding="utf-8")

        os.makedirs(locator.get_input_folder(), exist_ok=True)
        payload = {
            "schema_version": 1,
            "entries": {
                "evil": {
                    "source": "user",
                    "accessed_at": "2026-12-27T00:00:00Z",
                    "attribution": "Bad",
                    "files": ["../secret.txt"],
                    "files_hash": "0" * 64,
                    "details": {},
                }
            },
        }
        with open(locator.get_input_provenance_file(), "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

        verified = verify_input_provenance(locator)
        assert verified["entries"]["evil"]["status"] == "missing"
        assert verified["attributions"] == []

    @pytest.mark.parametrize("content", ["{not valid json", "[]", '{"entries": []}'])
    def test_recording_does_not_replace_an_invalid_file(self, tmp_path, content):
        _, locator = _make_scenario(tmp_path)
        _write_weather(locator)
        path = locator.get_input_provenance_file()
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)

        with pytest.raises(ValueError, match="Fix or delete the file"):
            record_input_provenance(locator, "weather", locator.get_weather_file(), source="user")
        with open(path, encoding="utf-8") as handle:
            assert handle.read() == content

    def test_recording_does_not_replace_an_unreadable_file(self, tmp_path, monkeypatch):
        _, locator = _make_scenario(tmp_path)
        _write_weather(locator)
        record_input_provenance(locator, "zone", locator.get_weather_file(), source="osm")

        def unreadable(handle):
            raise OSError("transient read failure")

        with monkeypatch.context() as patched:
            patched.setattr(provenance.json, "load", unreadable)
            with pytest.raises(OSError, match="transient"):
                record_input_provenance(locator, "weather", locator.get_weather_file(), source="user")
        assert set(read_input_provenance(locator)["entries"]) == {"zone"}

    @pytest.mark.parametrize(
        "error", [PermissionError("unreadable"), UnicodeEncodeError("utf-8", "\udcff", 0, 1, "surrogates not allowed")]
    )
    def test_unusable_entry_does_not_block_other_entries(self, tmp_path, monkeypatch, error):
        _, locator = _make_scenario(tmp_path)
        _write_zone_shp(locator)
        _write_weather(locator)
        record_input_provenance(locator, "zone", locator.get_zone_geometry(), source="osm")
        record_input_provenance(locator, "weather", locator.get_weather_file(), source="user")
        _edit_provenance(locator, lambda entries: entries.update(nul={"files": ["inputs/a\0.epw"], "files_hash": "0"}))

        def unreadable_weather(paths, **kwargs):
            if any(path.endswith(".epw") for path in paths):
                raise error
            return hash_files(paths, **kwargs)

        with monkeypatch.context() as patched:
            patched.setattr(provenance, "hash_files", unreadable_weather)
            entries = verify_input_provenance(locator)["entries"]
        assert {key: entry["status"] for key, entry in entries.items()} == {
            "zone": "verified",
            "weather": "missing",
            "nul": "missing",
        }
        # The read failure must not be cached
        assert verify_input_provenance(locator)["entries"]["weather"]["status"] == "verified"

    def test_symlink_within_scenario_is_verified(self, tmp_path):
        _, locator = _make_scenario(tmp_path)
        shared = os.path.join(locator.get_input_folder(), "shared_weather")
        os.makedirs(shared)
        try:
            os.symlink(shared, os.path.dirname(locator.get_weather_file()), target_is_directory=True)
        except OSError:
            pytest.skip("symlinks are not available")
        _write_weather(locator)
        record_input_provenance(locator, "weather", locator.get_weather_file(), source="user")
        assert verify_input_provenance(locator)["entries"]["weather"]["status"] == "verified"


class TestHelperProvenance:
    def test_zone_helper_overture_records_release_datasets_and_parts(self, tmp_path, monkeypatch):
        config, locator = _make_scenario(tmp_path)
        config.zone_helper.source = "overture"
        config.zone_helper.include_building_parts = True
        config.zone_helper.fix_overlapping_geometries = False

        buildings = overture_buildings(
            [BUILDING_A, BUILDING_B],
            id=["b-1", "b-2"],
            has_parts=[True, False],
            height=[10.0, 12.0],
            sources=[
                [{"dataset": "OpenStreetMap"}],
                np.array([{"dataset": "Microsoft ML Buildings"}]),
            ],
        )
        parts = overture_building_parts(
            [BUILDING_A],
            building_id=["b-1"],
            height=[18.0],
            min_height=[10.0],
            sources=[[{"dataset": "OpenStreetMap"}]],
        )
        monkeypatch.setattr(overture_source, "_resolve_release", lambda: "2026-12-16.0")
        monkeypatch.setattr(
            overture_source,
            "_fetch_overture_layer",
            fake_overture_layer({"building": buildings, "building_part": parts}),
        )

        zone_helper.main(config)

        entry = verify_input_provenance(locator)["entries"]["zone"]
        assert entry["status"] == "verified"
        assert entry["source"] == "overture"
        assert entry["release"] == "2026-12-16.0"
        assert entry["license"] == "ODbL-1.0"
        assert entry["attribution"] == OVERTURE_ATTRIBUTION
        assert entry["details"]["include_building_parts"] is True
        assert entry["details"]["datasets"] == {
            "OpenStreetMap": 2,
            "Microsoft ML Buildings": 1,
        }

    def test_zone_helper_auto_fallback_records_fallback_from_osm(self, tmp_path, monkeypatch):
        config, locator = _make_scenario(tmp_path)
        config.zone_helper.source = "auto"
        config.zone_helper.include_building_parts = False
        config.zone_helper.fix_overlapping_geometries = False

        ov = overture_buildings([BUILDING_A], height=[12.0], sources=[[{"dataset": "OpenStreetMap"}]])
        monkeypatch.setattr(
            zone_helper.osmnx,
            "features_from_polygon",
            fake_features_from_polygon([ResponseStatusCodeError("503")]),
        )
        monkeypatch.setattr(overture_source, "_resolve_release", lambda: "2026-12-16.0")
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_overture_layer({"building": ov}))

        zone_helper.main(config)

        entry = verify_input_provenance(locator)["entries"]["zone"]
        assert entry["status"] == "verified"
        assert entry["source"] == "overture"
        assert entry["details"]["fallback_from"] == ["osm"]

    def test_zone_helper_osm_records_osm_provenance(self, tmp_path, monkeypatch):
        config, locator = _make_scenario(tmp_path)
        config.zone_helper.source = "osm"
        config.zone_helper.include_building_parts = False
        config.zone_helper.fix_overlapping_geometries = False

        osm = osm_buildings([BUILDING_A], **{"building:levels": ["4"]})
        monkeypatch.setattr(zone_helper.osmnx, "features_from_polygon", fake_features_from_polygon([osm]))

        zone_helper.main(config)

        entry = verify_input_provenance(locator)["entries"]["zone"]
        assert entry["status"] == "verified"
        assert entry["source"] == "osm"
        assert entry["attribution"] == OSM_ATTRIBUTION

    def test_surroundings_helper_records_provenance_and_empty_case(self, tmp_path, monkeypatch):
        config, locator = _make_scenario(tmp_path)
        _write_zone_shp(locator, geom=BUILDING_A, crs="EPSG:4326")
        config.surroundings_helper.source = "overture"
        config.surroundings_helper.buffer = 200

        ov = overture_buildings([NEIGHBOUR_WGS84], height=[15.0], sources=[[{"dataset": "OpenStreetMap"}]])
        monkeypatch.setattr(overture_source, "_resolve_release", lambda: "2026-12-16.0")
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_overture_layer({"building": ov}))

        surroundings_helper.main(config)

        entry = verify_input_provenance(locator)["entries"]["surroundings"]
        assert entry["status"] == "verified"
        assert entry["source"] == "overture"
        assert entry["details"]["buffer_m"] == 200
        assert "empty" not in entry["details"]

        # Empty surroundings case
        monkeypatch.setattr(
            overture_source,
            "_fetch_overture_layer",
            fake_overture_layer({"building": gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")}),
        )
        surroundings_helper.main(config)
        empty_entry = verify_input_provenance(locator)["entries"]["surroundings"]
        assert empty_entry["status"] == "verified"
        assert empty_entry["details"]["empty"] is True

    def test_streets_helper_records_osm_provenance(self, tmp_path, monkeypatch):
        config, locator = _make_scenario(tmp_path)
        _write_zone_shp(locator, geom=BUILDING_A, crs=UTM32N)
        gpd.GeoDataFrame({"name": ["S1"]}, geometry=[NEIGHBOUR_WGS84], crs="EPSG:4326").to_crs(UTM32N).to_file(
            locator.get_surroundings_geometry()
        )
        edges = gpd.GeoDataFrame(
            geometry=[LineString([(8.5135, 47.1760), (8.5150, 47.1760)])],
            crs="EPSG:4326",
        )
        monkeypatch.setattr(streets_helper.osmnx, "graph_from_bbox", lambda **kwargs: nx.MultiDiGraph())
        monkeypatch.setattr(streets_helper.osmnx, "graph_to_gdfs", lambda *args, **kwargs: edges)

        streets_helper.main(config)

        entry = verify_input_provenance(locator)["entries"]["streets"]
        assert entry["status"] == "verified"
        assert entry["source"] == "osm"
        assert entry["attribution"] == OSM_ATTRIBUTION
        assert entry["details"]["include_private_streets"] == config.streets_helper.include_private_streets

    def test_weather_helper_fetch_copy_and_no_legacy_reference_txt(self, tmp_path, monkeypatch):
        config, locator = _make_scenario(tmp_path)
        _write_zone_shp(locator)

        # Build a tiny zip with one EPW
        zip_buf = io.BytesIO()
        with ZipFile(zip_buf, "w") as zf:
            zf.writestr("station.epw", "LOCATION,Zug\n")
        fake_response = MagicMock(status_code=200, content=zip_buf.getvalue())
        monkeypatch.setattr(weather_helper.requests, "get", lambda url: fake_response)

        config.weather_helper.weather = "climate.onebuilding.org"
        weather_helper.main(config)

        assert not os.path.exists(os.path.join(os.path.dirname(locator.get_weather_file()), "reference.txt"))
        entry = verify_input_provenance(locator)["entries"]["weather"]
        assert entry["status"] == "verified"
        assert entry["source"] == "climate.onebuilding.org"
        assert entry["url"].startswith("https://climate.onebuilding.org/")

        # A download without an EPW fails and leaves the existing file and record alone
        empty_buf = io.BytesIO()
        with ZipFile(empty_buf, "w") as zf:
            zf.writestr("README.txt", "no weather here")
        fake_response.content = empty_buf.getvalue()
        with pytest.raises(ValueError, match="No EPW file found"):
            weather_helper.main(config)
        assert verify_input_provenance(locator)["entries"]["weather"] == entry

        # Bundled copy overwrites previous online provenance
        bundled_epw = os.path.join(os.path.dirname(cea.databases.__file__), "weather", "Zug-inducity_1990_2010_TMY.epw")
        weather_helper.copy_weather_file(bundled_epw, locator)
        bundled_entry = verify_input_provenance(locator)["entries"]["weather"]
        assert bundled_entry["status"] == "verified"
        assert bundled_entry["source"] == "bundled"
        assert bundled_entry["details"]["filename"] == "Zug-inducity_1990_2010_TMY.epw"

        # User copy
        user_epw = tmp_path / "my_station.epw"
        user_epw.write_text("LOCATION,Custom\n", encoding="utf-8")
        weather_helper.copy_weather_file(str(user_epw), locator)
        user_entry = verify_input_provenance(locator)["entries"]["weather"]
        assert user_entry["status"] == "verified"
        assert user_entry["source"] == "user"
        assert user_entry["details"]["filename"] == "my_station.epw"

    def test_epwmorpher_preserves_base_weather_without_nesting(self, tmp_path):
        config, locator = _make_morph_scenario(tmp_path)
        _record_onebuilding_weather(locator)

        with _fake_morphing(locator):
            epwmorpher.morphing_workflow(locator, config)
            first = verify_input_provenance(locator)["entries"]["weather"]
            assert first["status"] == "verified"
            assert first["source"] == "pyepwmorph"
            assert first["details"]["base_weather"]["source"] == "climate.onebuilding.org"

            # Re-morph keeps the original base_weather flat
            epwmorpher.morphing_workflow(locator, config)
            second = verify_input_provenance(locator)["entries"]["weather"]
            assert second["status"] == "verified"
            assert second["details"]["base_weather"]["source"] == "climate.onebuilding.org"
            assert "base_weather" not in second["details"]["base_weather"].get("details", {})

    def test_epwmorpher_keeps_unknown_base_weather_unknown(self, tmp_path):
        config, locator = _make_morph_scenario(tmp_path)

        with _fake_morphing(locator):
            for _ in range(2):
                epwmorpher.morphing_workflow(locator, config)
                entry = verify_input_provenance(locator)["entries"]["weather"]
                assert entry["source"] == "pyepwmorph"
                assert "base_weather" not in entry["details"]

    @pytest.mark.parametrize(
        "replaced_during, expected_source",
        [("load", None), ("download", "climate.onebuilding.org")],
    )
    def test_epwmorpher_base_weather_describes_the_loaded_epw(self, tmp_path, replaced_during, expected_source):
        config, locator = _make_morph_scenario(tmp_path)
        _record_onebuilding_weather(locator)

        def replace_weather():
            _write_weather(locator, "LOCATION,Replacement\n")
            record_input_provenance(locator, "weather", locator.get_weather_file(), source="user")

        with _fake_morphing(locator, **{f"on_{replaced_during}": replace_weather}):
            epwmorpher.morphing_workflow(locator, config)

        details = verify_input_provenance(locator)["entries"]["weather"]["details"]
        assert details.get("base_weather", {}).get("source") == expected_source


class TestScenarioCreationAndApi:
    def test_create_new_scenario_records_verified_user_inputs(self, tmp_path):
        projects = tmp_path / "projects"
        projects.mkdir()
        upload_dir = tmp_path / "upload"
        upload_dir.mkdir()

        x0, y0 = 465500.0, 5224500.0
        zone_path = upload_dir / "my_zone.shp"
        gpd.GeoDataFrame(
            {
                "name": ["B1", "B2"],
                "floors_bg": [0, 0],
                "floors_ag": [3, 4],
                "height_bg": [0.0, 0.0],
                "height_ag": [9.0, 12.0],
                "year": [1990, 2005],
                "const_type": ["STANDARD1", "STANDARD1"],
                "use_type1": ["MULTI_RES", "OFFICE"],
                "use_type1r": [1.0, 1.0],
                "use_type2": ["NONE", "NONE"],
                "use_type2r": [0.0, 0.0],
                "use_type3": ["NONE", "NONE"],
                "use_type3r": [0.0, 0.0],
            },
            geometry=[box(x0, y0, x0 + 20, y0 + 20), box(x0 + 40, y0, x0 + 60, y0 + 20)],
            crs="EPSG:32632",
        ).to_file(zone_path)

        weather = os.path.join(os.path.dirname(cea.databases.__file__), "weather", "Zug-inducity_1990_2010_TMY.epw")
        form = project_api.CreateScenario(
            scenario_name="user_scenario",
            database="CH",
            user_zone=str(zone_path),
            user_surroundings=project_api.EMTPY_GEOMETRY,
            typology=None,
            weather=weather,
            terrain=project_api.GENERATE_TERRAIN_CEA,
            street=project_api.EMTPY_GEOMETRY,
        )
        limits = SimpleNamespace(num_scenarios=None, num_buildings=None)
        with fake_terrain_tiles():
            asyncio.run(project_api.create_new_scenario(str(projects), form, limits))

        locator = InputLocator(str(projects / "user_scenario"))
        verified = verify_input_provenance(locator)
        assert verified["entries"]["zone"]["status"] == "verified"
        assert verified["entries"]["zone"]["source"] == "user"
        assert verified["entries"]["zone"]["details"]["filename"] == "my_zone.shp"
        assert verified["entries"]["terrain"]["status"] == "verified"
        assert verified["entries"]["terrain"]["source"] == "aws-terrain-tiles"
        assert verified["entries"]["weather"]["status"] == "verified"
        assert verified["entries"]["weather"]["source"] == "bundled"

    def test_get_inputs_provenance_endpoint_and_demo_route(self, tmp_path):
        _, locator = _make_scenario(tmp_path)
        app = FastAPI()
        app.include_router(inputs_api.router, prefix="/inputs")
        app.dependency_overrides[get_effective_scenario] = lambda: locator.scenario
        client = TestClient(app)

        # Missing provenance.json returns empty 200
        resp = client.get("/inputs/provenance")
        assert resp.status_code == 200
        assert resp.json() == {"schema_version": 1, "entries": {}, "attributions": []}

        # Populated with duplicate attribution across zone and streets
        _write_zone_shp(locator)
        record_input_provenance(
            locator, "zone", locator.get_zone_geometry(), source="osm", license="ODbL-1.0", attribution=OSM_ATTRIBUTION
        )
        record_input_provenance(
            locator, "streets", locator.get_zone_geometry(), source="osm", license="ODbL-1.0", attribution=OSM_ATTRIBUTION
        )
        resp = client.get("/inputs/provenance")
        assert resp.status_code == 200
        body = resp.json()
        assert body["attributions"] == [OSM_ATTRIBUTION]
        assert body["entries"]["zone"]["status"] == "verified"

        # Incomplete and malformed entries are reported as missing without failing the request
        malformed = {"source": None, "files": [None], "details": "x"}
        _edit_provenance(locator, lambda entries: entries.update(incomplete={}, malformed=malformed))
        resp = client.get("/inputs/provenance")
        assert resp.status_code == 200
        entries = resp.json()["entries"]
        assert entries["zone"]["status"] == "verified"
        for key in ("incomplete", "malformed"):
            assert entries[key]["status"] == "missing"
            assert entries[key]["source"] == ""
            assert entries[key]["files"] == []

        # Demo sub-app also exposes /scenarios/{demo_id}/inputs/provenance
        from cea.interfaces.dashboard.api.demo import app as demo_app
        from cea.interfaces.dashboard.settings import get_settings

        cache_provider._cache_instance = SimpleMemoryCache(serializer=PickleSerializer(), namespace=CACHE_NAME)
        settings = Settings.model_construct(public_demo_scenarios={"demo-1": locator.scenario})
        demo_app.dependency_overrides[get_settings] = lambda: settings
        try:
            demo_client = TestClient(demo_app, raise_server_exceptions=True)
            demo_resp = demo_client.get("/scenarios/demo-1/inputs/provenance")
            assert demo_resp.status_code == 200
            assert demo_resp.json()["attributions"] == [OSM_ATTRIBUTION]
        finally:
            demo_app.dependency_overrides.pop(get_settings, None)
            cache_provider._cache_instance = None
