import contextlib
import io
import json

import geopandas as gpd
import pytest
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Point, Polygon, mapping, shape

from polygon_slicer.algorithms.rectangular.stacked import CUTMODE
from polygon_slicer.algorithms.rectangular.stacked import StackedPolygonSlicer as LegacyStackedPolygonSlicer
from polygon_slicer.algorithms.rectangular.stacked_improved import (
    AllocationError,
    GeometryNormalizationError,
    GeometryNormalizer,
    HalfPlaneAreaEvaluator,
    evaluate_orientation_quality,
    PolygonComponent,
    PrecomputedAreaEvaluator,
    ResultValidator,
    SplitAreaEvaluator,
    StackedPolygonSlicerManagerV2,
    StackedPolygonSlicerV2,
    TransformContext,
    allocate_largest_remainder,
)
from polygon_slicer.algorithms.rectangular.stacked_v2_core import CutSearchError, CutSearchStatus, fragment_adjacency


def component(component_id, geometry):
    return PolygonComponent(component_id, geometry, geometry.area, "test")


def test_normalizer_recursively_extracts_polygons_and_preserves_hole():
    polygon_with_hole = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)], holes=[[(2, 2), (8, 2), (8, 8), (2, 8)]])
    other = Polygon([(20, 0), (24, 0), (24, 4), (20, 4)])
    report = GeometryNormalizer().normalize(
        GeometryCollection([MultiPolygon([polygon_with_hole, other]), Point(0, 0), LineString([(0, 0), (1, 1)])]),
        "feature-7",
    )

    assert [item.component_id for item in report.components] == ["feature-7.0.0:polygon", "feature-7.0.1:polygon"]
    assert len(report.components[0].geometry.interiors) == 1
    assert report.components[0].area == 64
    assert len(report.ignored_geometries) == 2


def test_v2_public_core_does_not_inherit_from_legacy_implementation():
    assert not issubclass(StackedPolygonSlicerV2, LegacyStackedPolygonSlicer)


def test_v2_public_core_runs_without_the_legacy_manager():
    square = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])
    slicer = StackedPolygonSlicerV2(
        [{"geometry": mapping(square)}], "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 4
    )
    events = list(slicer.run())

    assert events[-1][1:] == (True, True, "")
    assert len(slicer.geometries) == 4
    assert sum(part.area for part in slicer.geometries) == pytest.approx(square.area)


def test_v2_stack_groups_are_estimated_from_edge_band_not_remaining_count():
    # Área-alvo 100; uma faixa horizontal de largura sqrt(100)=10 possui
    # área 500. Logo, o padrão empilhado deve produzir grupos de cinco, não
    # grupos que diminuem por sqrt(parcelas restantes).
    rectangle = Polygon([(0, 0), (50, 0), (50, 40), (0, 40)])
    slicer = StackedPolygonSlicerV2(
        [{"geometry": mapping(rectangle)}], "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 20
    )
    list(slicer.run())

    assert len(slicer.geometries) >= 19
    assert [part.area for part in slicer.geometries[:5]] == pytest.approx([100] * 5, abs=0.01)
    assert sum(part.area for part in slicer.geometries) == pytest.approx(rectangle.area, abs=0.01)


def test_normalizer_distinguishes_empty_from_invalid_and_reports_repair():
    empty = GeometryNormalizer().normalize(Polygon(), "empty")
    bow_tie = Polygon([(0, 0), (2, 2), (0, 2), (2, 0), (0, 0)])
    repaired = GeometryNormalizer().normalize(bow_tie, "invalid")

    assert empty.empty_geometries == ["empty"]
    assert repaired.repairs
    assert repaired.components
    assert all(part.geometry.is_valid for part in repaired.components)


def test_transform_context_round_trip_uses_one_global_origin():
    source = Polygon([(0, 0), (12, 0), (12, 8), (0, 8)], holes=[[(3, 2), (5, 2), (5, 4), (3, 4)]])
    context = TransformContext.from_components([component("a", source)], 1.75, 32.5)
    recovered = context.invert(context.apply(source))

    assert recovered.symmetric_difference(source).area < 1e-9
    assert context.apply(source).area == pytest.approx(source.area * 1.75**2)


@pytest.mark.parametrize("invalid_scale", [0, -1, float("inf"), float("nan")])
def test_transform_context_rejects_non_positive_or_non_finite_scale(invalid_scale):
    source = Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])
    with pytest.raises(Exception, match="escala"):
        TransformContext.from_components([component("a", source)], invalid_scale, 0)


def test_largest_remainder_is_exact_and_deterministic():
    components = [
        component("c", Polygon([(0, 0), (3, 0), (3, 1), (0, 1)])),
        component("a", Polygon([(0, 0), (2, 0), (2, 1), (0, 1)])),
        component("b", Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])),
    ]
    result = allocate_largest_remainder(components, 10)

    assert sum(result.allocations.values()) == 10
    assert result.allocations == {"c": 5, "a": 3, "b": 2}


def test_largest_remainder_reports_impossible_require_one_policy():
    components = [component(str(index), Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])) for index in range(3)]
    with pytest.raises(AllocationError, match="parcelas suficientes"):
        allocate_largest_remainder(components, 2, require_one=True)


def test_validator_detects_overlap_and_hole_loss():
    source = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)], holes=[[(3, 3), (7, 3), (7, 7), (3, 7)]])
    invalid_partition = [Polygon([(0, 0), (10, 0), (10, 10), (0, 10)]), Polygon([(0, 0), (5, 0), (5, 10), (0, 10)])]
    result = ResultValidator.validate(source, invalid_partition)

    assert result.overlap_area > 0
    assert result.outside_area > 0
    assert result.symmetric_difference_area > 0


def test_validator_records_count_area_deviation_and_disconnected_parts():
    source = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])
    disconnected = MultiPolygon([
        Polygon([(0, 0), (4, 0), (4, 10), (0, 10)]),
        Polygon([(6, 0), (10, 0), (10, 10), (6, 10)]),
    ])
    result = ResultValidator.validate(source, [disconnected], expected_parts=2, target_area=50)

    assert result.part_count == 1
    assert result.expected_parts == 2
    assert result.disconnected_parts == 1
    assert result.max_target_area_error == pytest.approx(30)


def test_v2_keeps_incremental_json_contract_and_defers_to_new_file(tmp_path):
    path = tmp_path / "square.geojson"
    gpd.GeoDataFrame({"geometry": [Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManagerV2(str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 4)
        events = [json.loads(item) for item in manager.run()]

    assert any(not event["complete"] for event in events)
    assert events[-1]["complete"] is True
    assert events[-1]["success"] is True
    assert manager.validation.symmetric_difference_area < 1e-6


def test_v2_offset_changes_cut_target_instead_of_being_ignored():
    square = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])
    slicer = StackedPolygonSlicerV2(
        [{"geometry": mapping(square)}], "unused.geojson", True, 0, 0.01, 100, CUTMODE.Cuts.name, 1, 4
    )

    assert slicer.target_area == pytest.approx(2_600)


def test_v2_uses_split_evaluator_by_default_and_brent_returns_status():
    rectangle = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])
    slicer = StackedPolygonSlicerV2([], "unused", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 1)
    result = slicer.find_cut_coordinate(rectangle, 3_000, horizontal=True, forward=True)

    assert isinstance(slicer.area_evaluator.delegate, SplitAreaEvaluator)
    assert result.status is CutSearchStatus.CONVERGED
    assert result.coordinate == pytest.approx(30, abs=0.01)


def test_orientation_quality_penalizes_an_elongated_rectangle():
    square = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])
    elongated = Polygon([(0, 0), (100, 0), (100, 1), (0, 1)])

    square_quality = evaluate_orientation_quality([square], square.area, (1, 1, 1))
    elongated_quality = evaluate_orientation_quality([elongated], elongated.area, (1, 1, 1))

    assert elongated_quality.shape_irregularity > square_quality.shape_irregularity


def test_v2_auto_orientation_evaluates_candidates_and_selects_deterministically(tmp_path):
    source = Polygon([(0, 0), (140, 0), (140, 60), (0, 60)])
    path = tmp_path / "auto-orientation.geojson"
    gpd.GeoDataFrame({"geometry": [source]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    manager = StackedPolygonSlicerManagerV2(
        str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 6,
        orientation_strategy="auto", orientation_angles=(0, 45), orientation_directions=(0, 2),
    )
    events = [json.loads(item) for item in manager.run()]

    assert events[-1]["success"] is True
    assert manager.orientation_result is not None
    assert len(manager.orientation_result.candidates) == 4
    selected = manager.orientation_result.selected
    assert selected.valid and selected.quality is not None
    assert (manager.direction, manager.angle) == (selected.direction, selected.angle)
    assert selected.quality.cost == min(
        candidate.quality.cost for candidate in manager.orientation_result.candidates if candidate.quality is not None
    )


def test_brent_reports_non_convergence_as_a_distinct_error():
    triangle = Polygon([(0, 0), (100, 0), (0, 100)])
    slicer = StackedPolygonSlicerV2(
        [{"geometry": mapping(triangle)}], "unused", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 1,
        max_iterations=1,
    )
    with pytest.raises(CutSearchError) as captured:
        slicer.find_cut_coordinate(triangle, 1_234, horizontal=True, forward=True)

    assert captured.value.status is CutSearchStatus.NON_CONVERGENCE


def test_v2_validates_after_inverse_scale_and_rotation(tmp_path):
    path = tmp_path / "transformed-square.geojson"
    gpd.GeoDataFrame({"geometry": [Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManagerV2(
            str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 4, scale_of=1.5, angle=27
        )
        events = [json.loads(item) for item in manager.run()]

    assert events[-1]["success"] is True
    assert manager.validation.symmetric_difference_area < 1e-6


def test_v2_preserves_a_hole_in_the_consolidated_result(tmp_path):
    source_polygon = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)], holes=[[(40, 40), (60, 40), (60, 60), (40, 60)]])
    path = tmp_path / "hole.geojson"
    gpd.GeoDataFrame({"geometry": [source_polygon]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManagerV2(str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 4)
        events = [json.loads(item) for item in manager.run()]

    result = shape(events[-1]["geojson"]["features"][0]["geometry"])
    assert events[-1]["success"] is True
    assert result.symmetric_difference(source_polygon).area < 1e-6
    assert manager.validation.symmetric_difference_area < 1e-6


def test_v2_preserves_multiple_holes_and_a_narrow_polygon(tmp_path):
    source = Polygon(
        [(0, 0), (200, 0), (200, 10), (0, 10)],
        holes=[[(20, 2), (30, 2), (30, 8), (20, 8)], [(160, 2), (170, 2), (170, 8), (160, 8)]],
    )
    path = tmp_path / "narrow-with-holes.geojson"
    gpd.GeoDataFrame({"geometry": [source]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    manager = StackedPolygonSlicerManagerV2(
        str(path), "unused.geojson", True, 2, 0.01, 0, CUTMODE.Cuts.name, 1, 4, area_strategy="precomputed"
    )
    events = [json.loads(item) for item in manager.run()]

    assert events[-1]["success"] is True
    assert manager.validation.symmetric_difference_area < 1e-6


@pytest.mark.parametrize("direction", [0, 1, 2, 3])
@pytest.mark.parametrize("absorb", [False, True])
def test_v2_preserves_geometry_for_all_directions_and_residual_policies(tmp_path, direction, absorb):
    source = Polygon([(0, 0), (120, 0), (120, 90), (0, 90)])
    path = tmp_path / f"direction-{direction}-{absorb}.geojson"
    gpd.GeoDataFrame({"geometry": [source]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    manager = StackedPolygonSlicerManagerV2(
        str(path), "unused.geojson", absorb, direction, 0.01, 0, CUTMODE.Area.name, 2_500, 1
    )
    events = [json.loads(item) for item in manager.run()]

    assert events[-1]["success"] is True
    assert manager.validation.symmetric_difference_area < 1e-6


def test_v2_distributes_disconnected_components_by_largest_remainder(tmp_path):
    large = Polygon([(0, 0), (20, 0), (20, 20), (0, 20)])
    small = Polygon([(40, 0), (50, 0), (50, 10), (40, 10)])
    path = tmp_path / "multipart.geojson"
    gpd.GeoDataFrame({"geometry": [MultiPolygon([large, small])]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManagerV2(str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 5)
        events = [json.loads(item) for item in manager.run()]

    assert sorted(manager.allocation.allocations.values()) == [1, 4]
    assert events[-1]["success"] is True
    assert manager.validation.symmetric_difference_area < 1e-6


def test_v2_preserves_zero_allocated_component_as_explicit_residual(tmp_path):
    large = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])
    tiny = Polygon([(30, 0), (31, 0), (31, 1), (30, 1)])
    path = tmp_path / "small-component.geojson"
    gpd.GeoDataFrame({"geometry": [MultiPolygon([large, tiny])]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManagerV2(str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 1)
        events = [json.loads(item) for item in manager.run()]

    assert manager.allocation.zero_allocations
    assert any("residuais" in message for message in manager.diagnostics)
    assert events[-1]["success"] is True
    assert manager.validation.symmetric_difference_area < 1e-6


def test_v2_does_not_merge_disconnected_residuals_from_a_concave_cut():
    # A linha horizontal cria duas hastes superiores desconectadas e uma base.
    u_shape = Polygon([(0, 0), (6, 0), (6, 6), (4, 6), (4, 2), (2, 2), (2, 6), (0, 6)])
    slicer = StackedPolygonSlicerV2([], "unused", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 1)
    left, right, residuals = slicer.splitPoly(u_shape, [(0, 3), (6, 3)], horizontal=True, forward=True)

    assert left.area > 0 and right.area > 0
    assert len(residuals) == 1
    assert left.boundary.intersection(residuals[0].boundary).length == 0


def test_normalizer_keeps_components_that_touch_only_at_a_point():
    first = Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])
    second = Polygon([(1, 1), (2, 1), (2, 2), (1, 2)])
    report = GeometryNormalizer().normalize(MultiPolygon([first, second]), "touch")

    assert len(report.components) == 2


def test_fragment_adjacency_excludes_point_only_contact():
    first = Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])
    point_touch = Polygon([(1, 1), (2, 1), (2, 2), (1, 2)])
    edge_touch = Polygon([(1, 0), (2, 0), (2, 1), (1, 1)])

    graph = fragment_adjacency([first, point_touch, edge_touch], 1e-9)
    assert graph[0] == {2}
    assert graph[1] == {2}


@pytest.mark.parametrize(
    ("horizontal", "forward", "coordinate", "expected"),
    [
        (True, True, 30, 3_000),
        (True, False, 30, 7_000),
        (False, True, 30, 3_000),
        (False, False, 30, 7_000),
    ],
)
def test_half_plane_matches_historical_strategy_on_a_rectangle(horizontal, forward, coordinate, expected):
    rectangle = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])
    slicer = StackedPolygonSlicerV2([], "unused", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 1)
    fixed = (0, 100)

    historical = slicer.getSliceArea(coordinate, rectangle, *fixed, horizontal, forward)
    half_plane = HalfPlaneAreaEvaluator().evaluate(coordinate, rectangle, *fixed, horizontal, forward)

    assert historical == pytest.approx(expected)
    assert half_plane == pytest.approx(historical)


def test_half_plane_preserves_hole_when_computing_accumulated_area():
    donut = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)], holes=[[(2, 2), (8, 2), (8, 8), (2, 8)]])
    area = HalfPlaneAreaEvaluator().evaluate(5, donut, 0, 10, horizontal=False, forward=True)

    # Metade externa (50) menos a metade esquerda do buraco (18).
    assert area == pytest.approx(32)


def test_area_evaluator_cache_is_limited_and_reuses_identical_query():
    rectangle = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])
    slicer = StackedPolygonSlicerV2([], "unused", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 1, area_cache_size=2)
    slicer.getSliceArea(5, rectangle, 0, 10, False, True)
    slicer.getSliceArea(5, rectangle, 0, 10, False, True)

    assert slicer.area_evaluation_statistics.evaluations == 2
    assert slicer.area_evaluation_statistics.cache_hits == 1
    assert slicer.area_evaluation_statistics.geometry_operations == 1


def test_precomputed_event_index_records_vertices_but_keeps_exact_fallback():
    polygon = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)], holes=[[(3, 3), (7, 3), (7, 7), (3, 7)]])
    evaluator = PrecomputedAreaEvaluator()

    assert evaluator.evaluate(5, polygon, 0, 10, False, True) == pytest.approx(42)
    assert evaluator.events_for(polygon, horizontal=False) == (0.0, 3.0, 7.0, 10.0)


def test_precomputed_model_cache_is_bounded():
    evaluator = PrecomputedAreaEvaluator(max_models=2)
    for start in (0, 20, 40):
        geometry = Polygon([(start, 0), (start + 10, 0), (start + 10, 10), (start, 10)])
        evaluator.evaluate(start + 5, geometry, 0, 10, False, True)

    assert len(evaluator.models) == 2
    assert len(evaluator.event_coordinates) == 2


@pytest.mark.parametrize("horizontal", [False, True])
@pytest.mark.parametrize("forward", [False, True])
def test_precomputed_area_matches_exact_half_plane_for_holes_and_disconnected_parts(horizontal, forward):
    first = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)], holes=[[(3, 3), (7, 3), (7, 7), (3, 7)]])
    second = Polygon([(15, 2), (21, 2), (21, 8), (15, 8)])
    geometry = MultiPolygon([first, second])
    analytic = PrecomputedAreaEvaluator()
    exact = HalfPlaneAreaEvaluator()

    for coordinate in (-2, 0, 2.5, 5, 8.5, 10, 16, 22):
        assert analytic.evaluate(coordinate, geometry, 0, 22, horizontal, forward) == pytest.approx(
            exact.evaluate(coordinate, geometry, 0, 22, horizontal, forward), abs=1e-8
        )


def test_precomputed_strategy_performs_no_geometric_evaluation_per_cache_miss():
    rectangle = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])
    slicer = StackedPolygonSlicerV2(
        [], "unused", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 1, area_strategy="precomputed"
    )
    slicer.getSliceArea(5, rectangle, 0, 10, False, True)
    slicer.getSliceArea(7, rectangle, 0, 10, False, True)

    assert slicer.area_evaluation_statistics.geometry_operations == 0
    assert slicer.area_evaluation_statistics.index_builds == 1


def test_v2_half_plane_strategy_reports_metrics(tmp_path):
    path = tmp_path / "half-plane-square.geojson"
    gpd.GeoDataFrame({"geometry": [Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManagerV2(
            str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 4, area_strategy="half_plane"
        )
        events = [json.loads(item) for item in manager.run()]

    assert events[-1]["success"] is True
    assert manager.area_evaluation_statistics.evaluations > 0
    assert manager.area_evaluation_statistics.geometry_operations > 0


def test_v2_precomputed_strategy_partitions_and_validates(tmp_path):
    path = tmp_path / "precomputed.geojson"
    source = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)], holes=[[(40, 40), (60, 40), (60, 60), (40, 60)]])
    gpd.GeoDataFrame({"geometry": [source]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManagerV2(
            str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 4, area_strategy="precomputed"
        )
        events = [json.loads(item) for item in manager.run()]

    assert events[-1]["success"] is True
    assert manager.validation.symmetric_difference_area < 1e-6
    assert manager.area_evaluation_statistics.index_builds > 0
    assert manager.area_evaluation_statistics.geometry_operations == 0


def test_v2_area_mode_preserves_total_area(tmp_path):
    path = tmp_path / "area-mode.geojson"
    source = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])
    gpd.GeoDataFrame({"geometry": [source]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManagerV2(
            str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Area.name, 2_500, 1
        )
        events = [json.loads(item) for item in manager.run()]

    assert events[-1]["success"] is True
    assert manager.validation.symmetric_difference_area < 1e-6


def test_v2_structured_events_keep_completion_separate_from_parts(tmp_path):
    path = tmp_path / "events.geojson"
    gpd.GeoDataFrame({"geometry": [Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManagerV2(str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 3)
        events = list(manager.run_events())

    assert [event.kind for event in events].count("part") == 3
    assert [event.kind for event in events].count("progress") == 3
    assert events[-1].kind == "completed"
    assert events[-1].payload["complete"] is True


def test_v2_can_stream_without_retaining_emitted_parts(tmp_path):
    path = tmp_path / "stream.geojson"
    gpd.GeoDataFrame({"geometry": [Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManagerV2(
            str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 3, accumulate_results=False
        )
        events = [json.loads(item) for item in manager.run()]

    assert events[-1]["success"] is True
    assert manager.geometries == []


def test_v2_supports_local_equal_area_processing_crs(tmp_path):
    path = tmp_path / "geographic.geojson"
    gpd.GeoDataFrame(
        {"geometry": [Polygon([(-54.75, -2.42), (-54.74, -2.42), (-54.74, -2.41), (-54.75, -2.41)])]}, crs="EPSG:4326"
    ).to_file(path, driver="GeoJSON")
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManagerV2(
            str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 2, crs_policy="local_equal_area"
        )
        events = [json.loads(item) for item in manager.run()]

    assert "+proj=laea" in str(manager.processing_crs)
    assert events[-1]["success"] is True


def test_explicit_crs_policy_requires_crs_argument(tmp_path):
    path = tmp_path / "explicit.geojson"
    gpd.GeoDataFrame({"geometry": [Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])]}, crs="EPSG:3857").to_file(path, driver="GeoJSON")

    with pytest.raises(GeometryNormalizationError, match="processing_crs"):
        StackedPolygonSlicerManagerV2(
            str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, 2, crs_policy="explicit"
        )
