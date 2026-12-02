"""Caracterização da API pública do algoritmo legado antes da evolução V2."""

import contextlib
import io
import json

import geopandas as gpd
from shapely.geometry import Polygon

from polygon_slicer.algorithms.rectangular.stacked import (
    CUTMODE,
    StackedPolygonSlicerManager,
)


def _write_geojson(tmp_path, geometry, name="input.geojson"):
    path = tmp_path / name
    gpd.GeoDataFrame({"geometry": [geometry]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    return path


def _legacy_events(path, *, mode=CUTMODE.Cuts.name, area=1.0, cuts=4, absorb=True, direction=0):
    # O legado produz diagnóstico em stdout; suprimimos-o para a saída do pytest ser legível.
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManager(
            str(path), "unused.geojson", absorb, direction, 0.01, 0.0, mode, area, cuts, 1.0, 0.0
        )
        return [json.loads(event) for event in manager.run()]


def test_legacy_cuts_emits_incremental_events_and_a_final_event(tmp_path):
    events = _legacy_events(_write_geojson(tmp_path, Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])))

    assert len(events) >= 2
    assert any(not event["complete"] for event in events)
    final = events[-1]
    assert final["complete"] is True
    assert final["success"] is True
    assert final["geojson"]["type"] == "FeatureCollection"
    assert final["m2"] == 10_000


def test_legacy_area_mode_preserves_area_for_a_square(tmp_path):
    source = _write_geojson(tmp_path, Polygon([(0, 0), (100, 0), (100, 100), (0, 100)]))
    events = _legacy_events(source, mode=CUTMODE.Area.name, area=2_500, cuts=1)

    final = events[-1]
    assert final["complete"] and final["success"]
    assert abs(final["m2"] - 10_000) < 1e-6


def test_legacy_serializer_exposes_json_wkt_and_geojson():
    payload = json.loads(StackedPolygonSlicerManager.JsonGenerator(Polygon([(0, 0), (2, 0), (2, 2), (0, 2)]), estimate_crs="EPSG:3857", original_crs="EPSG:3857"))

    assert {"wkt", "geojson", "m2", "km2", "ha", "complete", "success"} <= payload.keys()
    assert payload["m2"] == 4
