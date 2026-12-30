import asyncio
import os
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import osmnx
import pandas as pd
import pytest
from fastapi import HTTPException
from osmnx._errors import InsufficientResponseError, ResponseStatusCodeError
from shapely import box

import cea.config
from cea.datamanagement import surroundings_helper, zone_helper
from cea.datamanagement.building_sources import (
    BuildingFetchResult,
    BuildingSourceAdapter,
    BuildingSourceUnavailableError,
    FallbackBuildingSource,
    NoBuildingsFoundError,
    OsmBuildingSource,
    OvertureBuildingSource,
    get_building_source,
)
from cea.datamanagement.building_sources import overture as overture_source
from cea.demand import constants
from cea.inputlocator import InputLocator
from cea.interfaces.dashboard.api import geometry as geometry_api
from cea.interfaces.dashboard.api import project as project_api
from cea.tests.datamanagement.fakes import (
    fake_features_from_polygon,
    fake_overture_layer,
    osm_buildings,
    overture_building_parts,
    overture_buildings,
)
from cea.utilities.standardize_coordinates import get_projected_coordinate_system

SITE_WGS84 = box(8.5130, 47.1755, 8.5155, 47.1780)
BUILDING_A = box(8.5135, 47.1760, 8.5138, 47.1763)
BUILDING_B = box(8.5141, 47.1760, 8.5144, 47.1763)
BUILDING_C = box(8.5147, 47.1760, 8.5150, 47.1763)
OUTSIDE_POLYGON_IN_BBOX = box(8.5156, 47.1760, 8.5159, 47.1763)
UTM32N = get_projected_coordinate_system(47.1767, 8.5143)


@pytest.fixture(autouse=True)
def _stub_release(monkeypatch):
    monkeypatch.setattr(overture_source, "_resolve_release", lambda: "2026-12-16.0")


class TestFactoryAndComposite:
    def test_factory_returns_expected_source_types(self):
        assert isinstance(get_building_source("osm"), OsmBuildingSource)
        assert isinstance(get_building_source("overture"), OvertureBuildingSource)
        auto = get_building_source("auto")
        assert isinstance(auto, FallbackBuildingSource)
        assert [type(s) for s in auto.sources] == [OsmBuildingSource, OvertureBuildingSource]

    def test_invalid_source_raises_value_error(self):
        with pytest.raises(ValueError, match="Unsupported building source"):
            get_building_source("unknown")

    def test_fallback_requires_at_least_one_source(self):
        with pytest.raises(ValueError, match="at least one source"):
            FallbackBuildingSource([])

    def test_adapter_template_method_returns_typed_result(self):
        class DummyAdapter(BuildingSourceAdapter):
            name = "dummy"
            label = "Dummy"

            def _fetch_raw_buildings(self, polygon):
                return gpd.GeoDataFrame(geometry=[BUILDING_A], crs="EPSG:4326")

        result = DummyAdapter().fetch(SITE_WGS84, geometry_only=True)
        assert isinstance(result, BuildingFetchResult)
        assert result.source_label == "Dummy"
        assert result.has_building_parts is False
        assert list(result.gdf.columns) == ["geometry"]


class TestAutoFallback:
    def test_auto_uses_osm_when_available_and_restores_timeout(self, monkeypatch):
        original_timeout = osmnx.settings.requests_timeout
        osm = osm_buildings([BUILDING_A], **{"building:levels": ["4"]})
        ov = overture_buildings([BUILDING_A, BUILDING_B], height=[12.0, 15.0])
        fake_ov = fake_overture_layer({"building": ov})

        monkeypatch.setattr(osmnx, "features_from_polygon", fake_features_from_polygon([osm]))
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_ov)

        result = get_building_source("auto").fetch(SITE_WGS84)

        assert result.source_label == "OSM"
        assert len(result.gdf) == 1
        assert fake_ov.calls == []
        assert osmnx.settings.requests_timeout == original_timeout

    def test_auto_falls_back_to_overture_on_overpass_error(self, monkeypatch):
        original_timeout = osmnx.settings.requests_timeout
        err = ResponseStatusCodeError("503 Service Unavailable")
        ov = overture_buildings([BUILDING_A], height=[12.0])
        fake_ov = fake_overture_layer({"building": ov})

        monkeypatch.setattr(osmnx, "features_from_polygon", fake_features_from_polygon([err]))
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_ov)

        result = get_building_source("auto").fetch(SITE_WGS84)

        assert result.source_label == "Overture"
        assert len(result.gdf) == 1
        assert [c[0] for c in fake_ov.calls] == ["building"]
        assert osmnx.settings.requests_timeout == original_timeout

    def test_auto_falls_back_to_overture_when_osm_empty(self, monkeypatch):
        ov = overture_buildings([BUILDING_A, BUILDING_B], num_floors=[3, 5])
        fake_ov = fake_overture_layer({"building": ov})

        monkeypatch.setattr(
            osmnx,
            "features_from_polygon",
            fake_features_from_polygon([InsufficientResponseError("empty")]),
        )
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_ov)

        result = get_building_source("auto").fetch(SITE_WGS84)

        assert result.source_label == "Overture"
        assert len(result.gdf) == 2

    def test_auto_preserves_unavailable_error_when_fallback_is_empty(self, monkeypatch):
        err = ResponseStatusCodeError("503 Service Unavailable")
        fake_ov = fake_overture_layer({"building": overture_buildings([OUTSIDE_POLYGON_IN_BBOX])})

        monkeypatch.setattr(osmnx, "features_from_polygon", fake_features_from_polygon([err]))
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_ov)

        with pytest.raises(BuildingSourceUnavailableError, match="503"):
            get_building_source("auto").fetch(SITE_WGS84)

    def test_auto_falls_back_to_overture_when_osm_parts_request_fails(self, monkeypatch):
        osm = osm_buildings([BUILDING_A], **{"building:levels": ["4"]})
        err = ResponseStatusCodeError("503 Service Unavailable")
        ov = overture_buildings([BUILDING_A], height=[12.0])

        monkeypatch.setattr(osmnx, "features_from_polygon", fake_features_from_polygon([osm, err]))
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_overture_layer({"building": ov}))

        result = get_building_source("auto").fetch(SITE_WGS84, include_parts=True)

        assert result.source_label == "Overture"

    def test_surroundings_helper_does_not_write_empty_file_on_unavailable_error(self, tmp_path, monkeypatch):
        config = cea.config.Configuration(cea.config.DEFAULT_CONFIG)
        config.project = str(tmp_path)
        config.scenario_name = "baseline"
        config.surroundings_helper.source = "auto"

        locator = InputLocator(config.scenario)
        os.makedirs(locator.get_building_geometry_folder(), exist_ok=True)
        gpd.GeoDataFrame({"name": ["B1000"]}, geometry=[BUILDING_A], crs="EPSG:4326").to_crs(UTM32N).to_file(
            locator.get_zone_geometry()
        )
        err = ResponseStatusCodeError("503 Service Unavailable")
        monkeypatch.setattr(osmnx, "features_from_polygon", fake_features_from_polygon([err]))
        monkeypatch.setattr(
            overture_source,
            "_fetch_overture_layer",
            fake_overture_layer({"building": overture_buildings([OUTSIDE_POLYGON_IN_BBOX])}),
        )

        with pytest.raises(BuildingSourceUnavailableError):
            surroundings_helper.main(config)
        assert not os.path.exists(locator.get_surroundings_geometry())


class TestOvertureProvider:
    def test_clips_bbox_results_to_exact_polygon(self, monkeypatch):
        # Corner polygon excludes BUILDING_C even though it shares the site's bbox
        triangle = SITE_WGS84.intersection(box(8.5130, 47.1755, 8.5145, 47.1780))
        ov = overture_buildings([BUILDING_A, BUILDING_C, OUTSIDE_POLYGON_IN_BBOX], height=[10.0, 12.0, 15.0])
        fake_ov = fake_overture_layer({"building": ov})
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_ov)

        result = OvertureBuildingSource().fetch(triangle)

        assert result.source_label == "Overture"
        assert len(result.gdf) == 1

    def test_skips_building_part_fetch_when_no_building_has_parts(self, monkeypatch):
        ov = overture_buildings([BUILDING_A], has_parts=[False], height=[12.0])
        fake_ov = fake_overture_layer({"building": ov})
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_ov)

        result = OvertureBuildingSource().fetch(SITE_WGS84, include_parts=True)

        assert [c[0] for c in fake_ov.calls] == ["building"]
        assert result.has_building_parts is False

    def test_fetches_building_parts_and_inherits_parent_attributes(self, monkeypatch):
        ov = overture_buildings(
            [BUILDING_A],
            id=["bldg-1"],
            has_parts=[True],
            height=[9.0],
            **{
                "class": ["office"],
                "subtype": ["commercial"],
                "names": [{"primary": "Tower One"}],
            },
        )
        parts = overture_building_parts(
            [box(8.51355, 47.17605, 8.51375, 47.17625)],
            building_id=["bldg-1"],
            height=[24.0],
            min_height=[9.0],
            **{
                "class": [None],
                "subtype": [None],
                "names": [None],
            },
        )
        fake_ov = fake_overture_layer({"building": ov, "building_part": parts})
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_ov)

        result = OvertureBuildingSource().fetch(SITE_WGS84, include_parts=True)

        assert [c[0] for c in fake_ov.calls] == ["building", "building_part"]
        assert result.has_building_parts is True
        assert len(result.gdf) == 2
        assert list(result.gdf["building"]) == ["office", "office"]
        assert list(result.gdf["overture_subtype"]) == ["commercial", "commercial"]
        assert list(result.gdf["description"]) == ["Tower One", "Tower One"]
        assert result.gdf["min_height"].iloc[1] == 9.0

    def test_building_parts_outage_raises(self, monkeypatch):
        ov = overture_buildings([BUILDING_A], has_parts=[True], height=[12.0])
        outage = BuildingSourceUnavailableError("S3 timeout")
        monkeypatch.setattr(
            overture_source, "_fetch_overture_layer", fake_overture_layer({"building": ov, "building_part": outage})
        )

        with pytest.raises(BuildingSourceUnavailableError, match="S3 timeout"):
            OvertureBuildingSource().fetch(SITE_WGS84, include_parts=True)

    def test_mixed_height_and_num_floors_derives_missing_floors(self, monkeypatch):
        ov = overture_buildings(
            [BUILDING_A, BUILDING_B],
            height=[12.0, 15.0],
            num_floors=[np.nan, 5.0],
        )
        fake_ov = fake_overture_layer({"building": ov})
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_ov)

        result = OvertureBuildingSource().fetch(SITE_WGS84)

        # 12.0 m / 3.0 m = 4 floors instead of being coerced to 0
        assert list(result.gdf["building:levels"]) == [4.0, 5.0]

    def test_empty_result_raises_no_buildings_found(self, monkeypatch):
        fake_ov = fake_overture_layer({"building": overture_buildings([OUTSIDE_POLYGON_IN_BBOX])})
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_ov)

        with pytest.raises(NoBuildingsFoundError):
            OvertureBuildingSource().fetch(SITE_WGS84)

    def test_outward_bbox_covers_original_bounds_and_matches_cache_key(self):
        bbox = (8.513012, 47.175512, 8.515518, 47.178018)
        outward = overture_source._outward_bbox(bbox)
        assert outward[0] <= bbox[0]
        assert outward[1] <= bbox[1]
        assert outward[2] >= bbox[2]
        assert outward[3] >= bbox[3]
        assert overture_source._outward_bbox((8.513011, 47.175511, 8.515519, 47.178019)) == outward

    def test_fetch_overture_layer_passes_outward_bbox_when_cached(self, tmp_path, monkeypatch):
        import overturemaps.core as overture_core

        captured = {}

        def fake_gdf(overture_type, bbox, **kwargs):
            captured["bbox"] = bbox
            return gpd.GeoDataFrame(geometry=[BUILDING_A], crs="EPSG:4326")

        cache_file = tmp_path / "overture" / "v2" / "layer.parquet"
        monkeypatch.setattr(overture_source, "_cache_path", lambda *args: str(cache_file))
        monkeypatch.delenv(overture_source.DISABLE_CACHE_ENV, raising=False)
        monkeypatch.setattr(overture_core, "geodataframe", fake_gdf)

        bbox = (8.513012, 47.175512, 8.515518, 47.178018)
        expected = overture_source._outward_bbox(bbox)
        overture_source._fetch_overture_layer("building", bbox, release="2026-12-16.0", use_cache=True)
        assert captured["bbox"] == expected
        assert cache_file.exists()

    def test_unversioned_cache_files_are_deleted(self, tmp_path, monkeypatch):
        import overturemaps.core as overture_core

        folder = tmp_path / "overture"
        cache_file = folder / overture_source.CACHE_VERSION / "building_new.parquet"
        cache_file.parent.mkdir(parents=True)
        gpd.GeoDataFrame(geometry=[BUILDING_A], crs="EPSG:4326").to_parquet(cache_file)
        old_files = [folder / "building_abc.parquet", folder / "building_part_abc.parquet"]
        unrelated = folder / "notes.txt"
        for file in [*old_files, unrelated]:
            file.write_text("old")

        def no_download(*args, **kwargs):
            raise AssertionError("the current cache file should be used")

        monkeypatch.setattr(overture_source, "_cache_path", lambda *args: str(cache_file))
        monkeypatch.delenv(overture_source.DISABLE_CACHE_ENV, raising=False)
        monkeypatch.setattr(overture_core, "geodataframe", no_download)

        layer = overture_source._fetch_overture_layer("building", SITE_WGS84.bounds, release="2026-12-16.0")

        assert len(layer) == 1
        assert not any(file.exists() for file in old_files)
        assert unrelated.exists()


class TestZoneAndSurroundingsWithOverture:
    def test_zone_helper_end_to_end_overture_subtype_and_provenance(self, tmp_path, monkeypatch):
        config = cea.config.Configuration(cea.config.DEFAULT_CONFIG)
        config.project = str(tmp_path)
        config.scenario_name = "baseline"
        config.zone_helper.source = "overture"
        config.zone_helper.include_building_parts = False
        config.zone_helper.fix_overlapping_geometries = False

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

        ov = overture_buildings(
            [BUILDING_A, BUILDING_B, BUILDING_C],
            height=[12.0, 15.0, 6.0],
            num_floors=[4, np.nan, 2],
            **{
                "class": ["house", None, None],
                "subtype": ["residential", "education", "agricultural"],
            },
        )
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_overture_layer({"building": ov}))

        zone_helper.main(config)

        zone = gpd.read_file(locator.get_zone_geometry())
        assert len(zone) == 3
        assert list(zone["use_type1"]) == ["SINGLE_RES", "SCHOOL", "PARKING"]
        assert list(zone["floors_ag"]) == [4, 5, 2]
        assert set(zone["reference"]) == {"Overture - as it is"}

    def test_assign_attributes_preserves_missing_measurements_for_median(self):
        shapefile = gpd.GeoDataFrame(
            {
                "building": ["office", "office"],
                "building:levels": [4.0, np.nan],
                "height": [12.0, np.nan],
            },
            geometry=[BUILDING_A, BUILDING_B],
            crs="EPSG:4326",
        )
        result = zone_helper.assign_attributes(
            shapefile, None, None, 3.0, 1, key="B", source_label="Overture"
        )
        assert list(result["floors_ag"]) == [4, 4]
        assert list(result["height_ag"]) == [12.0, 12.0]
        assert list(result["reference"]) == [
            "Overture - as it is",
            "Overture - median values of all buildings",
        ]

    @pytest.mark.parametrize("columns, floors, height, reference", [
        # Roof levels alone are a measurement, with or without a `building:levels` column
        ({"building:levels": ["0"], "roof:levels": ["5"]}, 5, 15.0, "OSM - as it is"),
        ({"roof:levels": ["5"]}, 5, 15.0, "OSM - as it is"),
        # A measured height says more than an attic tagged without a positive `building:levels`
        ({"building:levels": [None], "roof:levels": ["1"], "height": ["12"]}, 4, 12.0, "OSM - as it is"),
        ({"building:levels": ["0"], "roof:levels": ["1"], "height": ["12"]}, 4, 12.0, "OSM - as it is"),
        ({"building:levels": ["3"], "roof:levels": ["1"], "height": ["15"]}, 4, 15.0, "OSM - as it is"),
        ({"building:levels": ["1.11.1"]}, 3, 9.0, "CEA Assumption"),
    ])
    def test_assign_attributes_roof_levels_and_malformed_tags(self, columns, floors, height, reference):
        shapefile = gpd.GeoDataFrame({"building": ["yes"], **columns}, geometry=[BUILDING_A], crs="EPSG:4326")
        result = zone_helper.assign_attributes(shapefile, None, None, 3.0, 1, key="B")
        assert result["floors_ag"].iloc[0] == floors
        assert result["height_ag"].iloc[0] == height
        assert result["reference"].iloc[0] == reference

    @pytest.mark.parametrize("column", ["height", "min_height", "building:min_level", "roof:levels"])
    def test_infinite_tags_are_treated_as_missing(self, column):
        def buildings():
            return gpd.GeoDataFrame({"building": ["yes"], column: ["inf"]}, geometry=[BUILDING_A], crs="EPSG:4326")

        zone = zone_helper.assign_attributes(buildings(), None, None, 3.0, 1, key="B")
        surroundings = surroundings_helper.clean_attributes(buildings(), key="CEA")
        for result in (zone, surroundings):
            assert result["floors_ag"].iloc[0] == 3
            assert result["height_ag"].iloc[0] == 9.0

    def test_height_only_building_keeps_footprint_over_taller_estimated_one(self):
        measured = box(8.5135, 47.1760, 8.5140, 47.1763)
        estimated = box(8.5138, 47.1760, 8.5143, 47.1763)
        shapefile = gpd.GeoDataFrame(
            {"building": ["yes"] * 3, "height": [6.0, np.nan, 18.0]},
            geometry=[measured, estimated, BUILDING_C],
            crs="EPSG:4326",
        )
        buildings = zone_helper.assign_attributes(shapefile, None, None, 3.0, 1, key="B", source_label="Overture")
        assert list(buildings["height_ag"]) == [6.0, 12.0, 18.0]
        assert list(buildings["reference"]) == [
            "Overture - as it is",
            "Overture - median values of all buildings",
            "Overture - as it is",
        ]

        fixed = zone_helper.fix_overlapping_geoms(buildings, gpd.GeoDataFrame(geometry=[SITE_WGS84], crs="EPSG:4326"))

        assert fixed.geometry.iloc[0].area == pytest.approx(measured.area)
        assert fixed.geometry.iloc[1].area < estimated.area

    def test_surroundings_clean_attributes_keeps_roof_levels_without_building_levels(self):
        shapefile = gpd.GeoDataFrame(
            {"building": ["yes"], "roof:levels": [5]},
            geometry=[BUILDING_A],
            crs="EPSG:4326",
        )
        result = surroundings_helper.clean_attributes(shapefile, key="CEA", source_label="OSM")
        assert result["floors_ag"].iloc[0] == 5
        assert result["height_ag"].iloc[0] == 5 * constants.H_F
        assert result["REFERENCE"].iloc[0] == "OSM - as it is"

    def test_fix_overlapping_geoms_prioritizes_overture_measured_over_imputed(self):
        overlap_a = box(8.5135, 47.1760, 8.5140, 47.1763)
        overlap_b = box(8.5138, 47.1760, 8.5143, 47.1763)
        buildings = gpd.GeoDataFrame(
            {
                "name": ["B1000", "B1001"],
                "height_ag": [6.0, 18.0],
                "height_bg": [3.0, 3.0],
                "height_vd": [0.0, 0.0],
                "reference": ["Overture - as it is", "Overture - median values of all buildings"],
            },
            geometry=[overlap_a, overlap_b],
            crs="EPSG:4326",
        )
        zone = gpd.GeoDataFrame(geometry=[SITE_WGS84], crs="EPSG:4326")

        fixed = zone_helper.fix_overlapping_geoms(buildings, zone)

        # B1000 keeps its full footprint because measured vertical data wins over median
        assert fixed.geometry.iloc[0].area == pytest.approx(overlap_a.area)
        assert fixed.geometry.iloc[1].area < overlap_b.area

    def test_surroundings_helper_uses_height_only_overture_buildings(self, tmp_path, monkeypatch):
        config = cea.config.Configuration(cea.config.DEFAULT_CONFIG)
        config.project = str(tmp_path)
        config.scenario_name = "baseline"
        config.surroundings_helper.source = "overture"
        config.surroundings_helper.buffer = 200

        locator = InputLocator(config.scenario)
        os.makedirs(locator.get_building_geometry_folder(), exist_ok=True)
        gpd.GeoDataFrame({"name": ["B1000"]}, geometry=[BUILDING_A], crs="EPSG:4326").to_crs(UTM32N).to_file(
            locator.get_zone_geometry()
        )

        neighbour = box(8.5152, 47.1760, 8.5156, 47.1764)
        ov = overture_buildings([BUILDING_A, neighbour], height=[9.0, 21.0])
        monkeypatch.setattr(overture_source, "_fetch_overture_layer", fake_overture_layer({"building": ov}))

        surroundings_helper.main(config)

        result = gpd.read_file(locator.get_surroundings_geometry())
        assert len(result) == 1
        assert result["height_ag"].iloc[0] == pytest.approx(21.0)
        assert result["floors_ag"].iloc[0] == int(round(21.0 / constants.H_F))
        assert result["REFERENCE"].iloc[0] == "Overture - as it is"

    def test_surroundings_helper_writes_empty_file_on_no_buildings_found(self, tmp_path, monkeypatch):
        config = cea.config.Configuration(cea.config.DEFAULT_CONFIG)
        config.project = str(tmp_path)
        config.scenario_name = "baseline"
        config.surroundings_helper.source = "overture"

        locator = InputLocator(config.scenario)
        os.makedirs(locator.get_building_geometry_folder(), exist_ok=True)
        gpd.GeoDataFrame({"name": ["B1000"]}, geometry=[BUILDING_A], crs="EPSG:4326").to_crs(UTM32N).to_file(
            locator.get_zone_geometry()
        )

        monkeypatch.setattr(
            overture_source,
            "_fetch_overture_layer",
            fake_overture_layer({"building": NoBuildingsFoundError("empty")}),
        )

        surroundings_helper.main(config)

        result = gpd.read_file(locator.get_surroundings_geometry())
        assert result.empty
        assert result.crs.to_epsg() == 32632


class TestDashboardRoutes:
    def _site_geojson_file(self, tmp_path, polygon=SITE_WGS84):
        path = tmp_path / "site.geojson"
        gpd.GeoDataFrame(geometry=[polygon], crs="EPSG:4326").to_file(path, driver="GeoJSON")
        return str(path)

    def test_geometry_buildings_defaults_to_overture(self, tmp_path, monkeypatch):
        captured = {}

        class FakeProvider:
            label = "Overture"

            def fetch(self, geom, **kwargs):
                captured["fetch_kwargs"] = kwargs
                return BuildingFetchResult(
                    gdf=gpd.GeoDataFrame(geometry=[BUILDING_A], crs="EPSG:4326"),
                    source_label="Overture",
                )

        def fake_get_source(source, *, use_cache=True):
            captured["source"] = source
            captured["use_cache"] = use_cache
            return FakeProvider()

        monkeypatch.setattr(geometry_api, "get_building_source", fake_get_source)
        monkeypatch.setattr(geometry_api, "get_settings", lambda: SimpleNamespace(local=True))

        geojson = asyncio.run(
            geometry_api.fetch_buildings(generate=True, polygon=self._site_geojson_file(tmp_path))
        )

        assert captured["source"] == "overture"
        assert captured["use_cache"] is True
        assert captured["fetch_kwargs"] == {"geometry_only": True}
        assert len(geojson["features"]) == 1

    def test_geometry_buildings_supports_osm_and_empty_and_503(self, tmp_path, monkeypatch):
        site_path = self._site_geojson_file(tmp_path)
        monkeypatch.setattr(geometry_api, "get_settings", lambda: SimpleNamespace(local=True))

        class EmptyOsm:
            label = "OSM"

            def fetch(self, geom, **kwargs):
                raise NoBuildingsFoundError("none")

        monkeypatch.setattr(geometry_api, "get_building_source", lambda source, **kw: EmptyOsm())
        empty = asyncio.run(geometry_api.fetch_buildings(generate=True, polygon=site_path, source="osm"))
        assert empty == {"type": "FeatureCollection", "features": []}

        class DownOverture:
            label = "Overture"

            def fetch(self, geom, **kwargs):
                raise BuildingSourceUnavailableError("S3 timeout")

        monkeypatch.setattr(geometry_api, "get_building_source", lambda source, **kw: DownOverture())
        with pytest.raises(HTTPException) as exc:
            asyncio.run(geometry_api.fetch_buildings(generate=True, polygon=site_path, source="overture"))
        assert exc.value.status_code == 503
        assert "Overture" in exc.value.detail

    def test_geometry_buildings_rejects_oversized_polygon_in_non_local_mode(self, tmp_path, monkeypatch):
        huge = box(8.0, 47.0, 8.5, 47.5)
        site_path = self._site_geojson_file(tmp_path, polygon=huge)
        monkeypatch.setattr(geometry_api, "get_settings", lambda: SimpleNamespace(local=False))

        with pytest.raises(HTTPException) as exc:
            asyncio.run(geometry_api.fetch_buildings(generate=True, polygon=site_path))
        assert exc.value.status_code == 400
        assert "too large" in exc.value.detail

    def test_geometry_buildings_rejects_out_of_range_wgs84_bounds(self, tmp_path, monkeypatch):
        invalid_lat = box(8.0, 95.0, 8.5, 100.0)
        site_path = self._site_geojson_file(tmp_path, polygon=invalid_lat)
        monkeypatch.setattr(geometry_api, "get_settings", lambda: SimpleNamespace(local=False))

        with pytest.raises(HTTPException) as exc:
            asyncio.run(geometry_api.fetch_buildings(generate=True, polygon=site_path))
        assert exc.value.status_code == 400
        assert "WGS84" in exc.value.detail

    def test_helpers_forward_use_cache_flag(self, tmp_path, monkeypatch):
        captured = []

        class FakeSource:
            def fetch(self, geom, **kwargs):
                return SimpleNamespace(
                    gdf=gpd.GeoDataFrame(
                        {"building": ["yes"], "building:levels": [2]},
                        geometry=[BUILDING_A],
                        crs="EPSG:4326",
                    ),
                    source_label="Overture",
                    has_building_parts=False,
                    provenance={},
                )

        def fake_get_source(source, *, use_cache=True):
            captured.append((source, use_cache))
            return FakeSource()

        monkeypatch.setattr(zone_helper, "get_building_source", fake_get_source)
        monkeypatch.setattr(surroundings_helper, "get_building_source", fake_get_source)

        config = cea.config.Configuration(cea.config.DEFAULT_CONFIG)
        config.project = str(tmp_path)
        config.scenario_name = "baseline"
        config.zone_helper.source = "overture"
        config.zone_helper.include_building_parts = False
        config.zone_helper.fix_overlapping_geometries = False
        config.surroundings_helper.source = "overture"
        locator = InputLocator(config.scenario)
        construction_csv = locator.get_database_archetypes_construction_type()
        os.makedirs(os.path.dirname(construction_csv), exist_ok=True)
        pd.DataFrame(
            {"year_start": [0], "year_end": [2100], "const_type": ["STANDARD1"]}
        ).to_csv(construction_csv, index=False)
        os.makedirs(locator.get_building_geometry_folder(), exist_ok=True)
        gpd.GeoDataFrame({"name": ["site"]}, geometry=[SITE_WGS84], crs="EPSG:4326").to_file(
            locator.get_site_polygon()
        )

        zone_helper.zone_helper(locator, config, use_cache=False)
        surroundings_helper.geometry_extractor_osm(locator, config, use_cache=False)
        assert captured == [("overture", False), ("overture", False)]

    def _scenario_form(self):
        return project_api.CreateScenario(
            scenario_name="test",
            database="CH",
            user_zone=project_api.GENERATE_ZONE_CEA,
            user_surroundings=project_api.GENERATE_SURROUNDINGS_CEA,
            generate_zone=gpd.GeoSeries([SITE_WGS84]).to_json(),
            generate_surroundings=50,
            weather="Zug.epw",
            terrain=project_api.GENERATE_TERRAIN_CEA,
            street=project_api.EMTPY_GEOMETRY,
        )

    def test_create_scenario_defaults_building_source_to_overture(self):
        assert self._scenario_form().building_source == "overture"

    def test_create_scenario_maps_source_outage_to_503(self, tmp_path, monkeypatch):
        projects = tmp_path / "project"
        projects.mkdir()
        monkeypatch.setattr(project_api, "secure_path", lambda path: path)
        monkeypatch.setattr(
            overture_source,
            "_fetch_overture_layer",
            fake_overture_layer({"building": BuildingSourceUnavailableError("S3 timeout")}),
        )
        limits = SimpleNamespace(num_scenarios=None, num_buildings=None)

        with pytest.raises(HTTPException) as exc:
            asyncio.run(project_api.create_new_scenario(str(projects), self._scenario_form(), limits))

        assert exc.value.status_code == 503
        assert "S3 timeout" in exc.value.detail
        assert os.listdir(projects) == []
