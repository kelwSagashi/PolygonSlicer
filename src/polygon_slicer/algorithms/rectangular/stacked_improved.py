"""Evolução incremental do algoritmo ``stacked``.

Esta implementação preserva o núcleo de cortes de :mod:`stacked` na Fase 1,
mas substitui a preparação acoplada de dados por normalização explícita,
transformações reversíveis e validação topológica.  Não altera o módulo legado.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from collections import OrderedDict
from bisect import bisect_right
import io
import json
import logging
import math
from pathlib import Path
from time import perf_counter
from typing import Iterable, Iterator, Literal, Sequence

import fiona
import geopandas as gpd
from shapely.affinity import rotate, scale
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Polygon, box, mapping, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import split as shapely_split
from shapely.ops import unary_union
from shapely.validation import make_valid

from polygon_slicer.algorithms.rectangular.stacked import (
    CUTMODE,
    StackedPolygonSlicer as LegacyStackedPolygonSlicer,
    StackedPolygonSlicerManager as LegacyManager,
)
from polygon_slicer.algorithms.rectangular.stacked_v2_core import StackedPolygonSlicerV2Core


LOGGER = logging.getLogger(__name__)
SmallComponentPolicy = Literal["preserve", "require_one", "error"]
AreaStrategy = Literal["split", "half_plane", "precomputed"]
CRSPolicy = Literal["auto_utm", "local_equal_area", "explicit"]
EventKind = Literal["part", "progress", "warning", "failure", "completed"]
OrientationStrategy = Literal["manual", "auto"]


class GeometryNormalizationError(ValueError):
    """A entrada não contém uma geometria poligonal utilizável."""


class AllocationError(ValueError):
    """As restrições de quantidade de parcelas são incompatíveis."""


class TransformParameterError(ValueError):
    """Escala ou rotação informada não pode ser aplicada."""


class TopologyError(RuntimeError):
    """Uma operação de corte não produziu a topologia esperada."""


class AreaEvaluationError(RuntimeError):
    """Uma estratégia de avaliação de área não pode avaliar o corte."""


class OrientationOptimizationError(RuntimeError):
    """Nenhuma orientação candidata produziu uma partição utilizável."""


@dataclass(frozen=True)
class SlicerEvent:
    """Evento estruturado da API incremental V2.

    ``payload`` preserva o objeto serializado compatível com ``run()`` quando
    houver geometria. Consumidores novos devem distinguir ``kind`` em vez de
    inferir uma parcela a partir do evento consolidado.
    """

    kind: EventKind
    payload: dict[str, object] | None = None
    message: str = ""
    produced_parts: int = 0


@dataclass(frozen=True)
class OrientationQuality:
    """Métricas normalizadas de qualidade de uma orientação candidata."""

    area_error: float
    shape_irregularity: float
    fragmentation: float
    cost: float


@dataclass(frozen=True)
class OrientationCandidate:
    """Resultado reproduzível de uma combinação direção/rotação testada."""

    direction: int
    angle: float
    quality: OrientationQuality | None
    valid: bool
    message: str = ""


@dataclass(frozen=True)
class OrientationOptimizationResult:
    """Relatório da busca automática, incluindo candidatos rejeitados."""

    selected: OrientationCandidate
    candidates: tuple[OrientationCandidate, ...]


@dataclass(frozen=True)
class PolygonComponent:
    """Componente poligonal normalizado, com identificador determinístico."""

    component_id: str
    geometry: Polygon
    area: float
    source_id: str
    repaired: bool = False
    area_before_repair: float | None = None


@dataclass
class NormalizationReport:
    components: list[PolygonComponent] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    repairs: list[str] = field(default_factory=list)
    empty_geometries: list[str] = field(default_factory=list)
    ignored_geometries: list[str] = field(default_factory=list)


class GeometryNormalizer:
    """Extrai polígonos sem descartar buracos ou coleções silenciosamente.

    Componentes não poligonais são ignorados e registrados em ``warnings``.
    Geometrias inválidas são reparadas exclusivamente com ``make_valid``; toda
    alteração de área é registrada.  ``buffer(0)`` não é usado como reparo.
    """

    def __init__(self, repair_invalid: bool = True) -> None:
        self.repair_invalid = repair_invalid

    def normalize(self, geometry: BaseGeometry | None, source_id: str) -> NormalizationReport:
        report = NormalizationReport()
        if geometry is None:
            report.warnings.append(f"{source_id}: geometria nula foi ignorada")
            return report
        self._visit(geometry, source_id, source_id, report, repaired=False, area_before_repair=None)
        return report

    def _visit(
        self,
        geometry: BaseGeometry,
        source_id: str,
        path: str,
        report: NormalizationReport,
        *,
        repaired: bool,
        area_before_repair: float | None,
    ) -> None:
        if geometry.is_empty:
            report.empty_geometries.append(path)
            return

        if not geometry.is_valid:
            if not self.repair_invalid:
                raise GeometryNormalizationError(f"{path}: geometria inválida e reparo desabilitado")
            original_area = geometry.area
            repaired_geometry = make_valid(geometry)
            report.repairs.append(
                f"{path}: make_valid aplicado; área {original_area:.12g} → {repaired_geometry.area:.12g}"
            )
            self._visit(
                repaired_geometry,
                source_id,
                path,
                report,
                repaired=True,
                area_before_repair=original_area,
            )
            return

        if isinstance(geometry, Polygon):
            component_id = f"{path}:polygon"
            report.components.append(
                PolygonComponent(component_id, geometry, geometry.area, source_id, repaired, area_before_repair)
            )
            return

        if isinstance(geometry, (MultiPolygon, GeometryCollection)):
            for index, child in enumerate(geometry.geoms):
                self._visit(
                    child,
                    source_id,
                    f"{path}.{index}",
                    report,
                    repaired=repaired,
                    area_before_repair=area_before_repair,
                )
            return

        report.ignored_geometries.append(path)
        report.warnings.append(f"{path}: componente {geometry.geom_type} não poligonal foi ignorado")


@dataclass(frozen=True)
class TransformContext:
    """Transformações afins em CRS projetado, sempre em torno da mesma origem global."""

    origin: BaseGeometry
    scale_factor: float
    angle_degrees: float

    @classmethod
    def from_components(
        cls, components: Sequence[PolygonComponent], scale_factor: float, angle_degrees: float
    ) -> "TransformContext":
        if not math.isfinite(scale_factor) or scale_factor <= 0:
            raise TransformParameterError("A escala deve ser um número finito maior que zero.")
        if not math.isfinite(angle_degrees):
            raise TransformParameterError("A rotação deve ser um número finito.")
        if not components:
            raise GeometryNormalizationError("Não há componentes poligonais para transformar.")
        # Uma origem global evita que a origem seja sobrescrita componente a componente.
        origin = unary_union([item.geometry for item in components]).centroid
        return cls(origin=origin, scale_factor=scale_factor, angle_degrees=angle_degrees)

    def apply(self, geometry: BaseGeometry) -> BaseGeometry:
        scaled = scale(geometry, xfact=self.scale_factor, yfact=self.scale_factor, origin=self.origin)
        return rotate(scaled, self.angle_degrees, origin=self.origin)

    def invert(self, geometry: BaseGeometry) -> BaseGeometry:
        unrotated = rotate(geometry, -self.angle_degrees, origin=self.origin)
        return scale(unrotated, xfact=1 / self.scale_factor, yfact=1 / self.scale_factor, origin=self.origin)


@dataclass(frozen=True)
class AllocationResult:
    allocations: dict[str, int]
    zero_allocations: tuple[str, ...]


def allocate_largest_remainder(
    components: Sequence[PolygonComponent], requested_parts: int, *, require_one: bool = False
) -> AllocationResult:
    """Distribui parcelas pelo método dos maiores restos, com desempate por ID.

    Se ``require_one`` for verdadeiro, solicitações menores que o número de
    componentes são matematicamente incompatíveis e levantam ``AllocationError``.
    """
    if requested_parts < 1:
        raise AllocationError("A quantidade solicitada de parcelas deve ser maior que zero.")
    if not components:
        raise AllocationError("Não há componentes para distribuir.")
    if require_one and requested_parts < len(components):
        raise AllocationError("Não há parcelas suficientes para atribuir ao menos uma a cada componente.")

    total_area = sum(item.area for item in components)
    if total_area <= 0:
        raise AllocationError("A área total dos componentes deve ser positiva.")

    quotas = {item.component_id: (item.area / total_area) * requested_parts for item in components}
    allocations = {component_id: math.floor(quota) for component_id, quota in quotas.items()}
    remaining = requested_parts - sum(allocations.values())
    ranking = sorted(quotas, key=lambda component_id: (-(quotas[component_id] % 1), component_id))
    for component_id in ranking[:remaining]:
        allocations[component_id] += 1

    if require_one:
        # Esta condição só é possível em geometrias muito desbalanceadas. A
        # transferência é determinística e mantém a soma exatamente solicitada.
        missing = [key for key, value in allocations.items() if value == 0]
        for receiver in missing:
            donors = sorted((key for key, value in allocations.items() if value > 1), key=lambda key: (-allocations[key], key))
            if not donors:
                raise AllocationError("Não foi possível garantir uma parcela por componente.")
            allocations[donors[0]] -= 1
            allocations[receiver] += 1

    zero = tuple(sorted(key for key, value in allocations.items() if value == 0))
    return AllocationResult(allocations=allocations, zero_allocations=zero)


@dataclass(frozen=True)
class TopologyValidation:
    input_area: float
    output_area: float
    symmetric_difference_area: float
    overlap_area: float
    uncovered_area: float
    outside_area: float
    invalid_parts: int
    part_count: int
    expected_parts: int | None = None
    target_area: float | None = None
    max_target_area_error: float | None = None
    disconnected_parts: int = 0

    @property
    def is_valid(self) -> bool:
        return self.invalid_parts == 0 and self.overlap_area == 0 and self.symmetric_difference_area == 0

    def within_tolerance(
        self, area_tolerance: float, topology_tolerance: float, *, require_connected: bool = False
    ) -> bool:
        return (
            self.invalid_parts == 0
            and self.symmetric_difference_area <= area_tolerance
            and self.overlap_area <= topology_tolerance
            and (not require_connected or self.disconnected_parts == 0)
        )


class ResultValidator:
    """Valida cobertura, sobreposição e validade de um conjunto de parcelas."""

    @staticmethod
    def validate(
        input_geometry: BaseGeometry,
        parts: Sequence[BaseGeometry],
        *,
        expected_parts: int | None = None,
        target_area: float | None = None,
    ) -> TopologyValidation:
        polygonal_parts = [part for part in parts if not part.is_empty]
        union = unary_union(polygonal_parts) if polygonal_parts else GeometryCollection()
        overlap_area = 0.0
        for index, left in enumerate(polygonal_parts):
            for right in polygonal_parts[index + 1 :]:
                overlap_area += left.intersection(right).area
        difference = input_geometry.symmetric_difference(union)
        return TopologyValidation(
            input_area=input_geometry.area,
            output_area=sum(part.area for part in polygonal_parts),
            symmetric_difference_area=difference.area,
            overlap_area=overlap_area,
            uncovered_area=input_geometry.difference(union).area,
            outside_area=union.difference(input_geometry).area,
            invalid_parts=sum(not part.is_valid for part in polygonal_parts),
            part_count=len(polygonal_parts),
            expected_parts=expected_parts,
            target_area=target_area,
            max_target_area_error=(
                max((abs(part.area - target_area) for part in polygonal_parts), default=0.0)
                if target_area is not None else None
            ),
            disconnected_parts=sum(len(list(_polygon_members(part))) != 1 for part in polygonal_parts),
        )


def _polygon_members(geometry: BaseGeometry) -> Iterator[Polygon]:
    """Extrai membros Polygon sem tentar reparar um MultiPolygon consolidado.

    Um MultiPolygon formado por parcelas adjacentes pode ser inválido segundo OGC
    por compartilhar bordas; isso não torna inválida cada parcela individual.
    """
    if isinstance(geometry, Polygon):
        yield geometry
    elif isinstance(geometry, (MultiPolygon, GeometryCollection)):
        for member in geometry.geoms:
            yield from _polygon_members(member)


def _minimum_rectangle_aspect_penalty(geometry: BaseGeometry) -> float:
    """Penalidade [0, 1] para retângulos envolventes muito alongados."""
    rectangle = geometry.minimum_rotated_rectangle
    coordinates = list(rectangle.exterior.coords)
    lengths = [math.dist(start, end) for start, end in zip(coordinates, coordinates[1:])]
    sides = [length for length in lengths if length > 1e-12]
    if len(sides) < 2:
        return 1.0
    unique_sides = sorted({round(length, 12) for length in sides})
    shortest = min(unique_sides)
    longest = max(unique_sides)
    if shortest <= 1e-12:
        return 1.0
    ratio = longest / shortest
    return (ratio - 1) / (ratio + 1)


def evaluate_orientation_quality(
    parts: Sequence[BaseGeometry],
    target_area: float,
    weights: tuple[float, float, float],
) -> OrientationQuality:
    """Avalia área, formato e fragmentação de uma partição.

    ``shape_irregularity`` combina: falta de preenchimento do retângulo mínimo
    orientado, alongamento e perda de compacidade Polsby--Popper. Cada parcela
    tem o mesmo peso para que uma única parcela muito grande não oculte formas
    ruins menores. O custo é ``αE_A + βE_R + γE_F``.
    """
    if not parts or target_area <= 0:
        raise OrientationOptimizationError("Não há parcelas ou área-alvo válida para avaliar a orientação.")
    alpha, beta, gamma = weights
    if any(not math.isfinite(value) or value < 0 for value in weights) or alpha + beta + gamma <= 0:
        raise ValueError("Os pesos de orientação devem ser finitos, não negativos e ter soma positiva.")

    area_errors: list[float] = []
    irregularities: list[float] = []
    extra_components = 0
    for part in parts:
        members = list(_polygon_members(part))
        extra_components += max(0, len(members) - 1)
        for polygon in members:
            if polygon.is_empty or polygon.area <= 0:
                continue
            area_errors.append(abs(polygon.area - target_area) / target_area)
            rectangle_area = polygon.minimum_rotated_rectangle.area
            rectangularity = polygon.area / rectangle_area if rectangle_area > 0 else 0.0
            compactness = min(1.0, (4 * math.pi * polygon.area) / (polygon.length**2)) if polygon.length > 0 else 0.0
            irregularities.append(
                0.50 * (1 - min(1.0, rectangularity))
                + 0.35 * _minimum_rectangle_aspect_penalty(polygon)
                + 0.15 * (1 - compactness)
            )
    if not area_errors:
        raise OrientationOptimizationError("A orientação não gerou parcelas poligonais positivas.")
    area_error = sum(area_errors) / len(area_errors)
    shape_irregularity = sum(irregularities) / len(irregularities)
    fragmentation = extra_components / len(area_errors)
    cost = alpha * area_error + beta * shape_irregularity + gamma * fragmentation
    return OrientationQuality(area_error, shape_irregularity, fragmentation, cost)


@dataclass
class AreaEvaluationStatistics:
    """Métricas de custo para comparação reproduzível entre estratégias."""

    evaluations: int = 0
    geometry_operations: int = 0
    cache_hits: int = 0
    index_builds: int = 0
    elapsed_seconds: float = 0.0

    def merge(self, other: "AreaEvaluationStatistics") -> None:
        self.evaluations += other.evaluations
        self.geometry_operations += other.geometry_operations
        self.cache_hits += other.cache_hits
        self.index_builds += other.index_builds
        self.elapsed_seconds += other.elapsed_seconds


class AreaEvaluator:
    """Interface interna: retorna apenas a área acumulada de um lado do corte."""

    name = "base"

    def __init__(self) -> None:
        self.statistics = AreaEvaluationStatistics()

    def evaluate(
        self,
        slice_coord: float,
        polygon: BaseGeometry,
        fixed_coord1: float,
        fixed_coord2: float,
        horizontal: bool,
        forward: bool,
    ) -> float:
        raise NotImplementedError


class SplitAreaEvaluator(AreaEvaluator):
    """Estratégia histórica: calcula a área chamando ``splitPoly``."""

    name = "split"

    def __init__(self, slicer: "StackedPolygonSlicerV2") -> None:
        super().__init__()
        self.slicer = slicer

    def evaluate(self, slice_coord, polygon, fixed_coord1, fixed_coord2, horizontal, forward) -> float:
        start = perf_counter()
        try:
            splitter = (
                [(fixed_coord1, slice_coord), (fixed_coord2, slice_coord)]
                if horizontal
                else [(slice_coord, fixed_coord1), (slice_coord, fixed_coord2)]
            )
            _, chip, _ = self.slicer.splitPoly(polygon, splitter, horizontal, forward)
            return chip.area
        finally:
            self.statistics.evaluations += 1
            self.statistics.geometry_operations += 1
            self.statistics.elapsed_seconds += perf_counter() - start


class HalfPlaneAreaEvaluator(AreaEvaluator):
    """Calcula área acumulada pela interseção exata com um semiplano limitado.

    A região de interseção usa exclusivamente os limites da geometria: não há
    extensão arbitrária da linha. Em polígonos côncavos, ela mede todo o lado do
    corte (inclusive ilhas desconectadas), diferente do ``chip`` histórico.
    """

    name = "half_plane"

    def evaluate(self, slice_coord, polygon, fixed_coord1, fixed_coord2, horizontal, forward) -> float:
        start = perf_counter()
        try:
            min_x, min_y, max_x, max_y = polygon.bounds
            if horizontal:
                region = box(min_x, min_y, max_x, slice_coord) if forward else box(min_x, slice_coord, max_x, max_y)
            else:
                region = box(min_x, min_y, slice_coord, max_y) if forward else box(slice_coord, min_y, max_x, max_y)
            return polygon.intersection(region).area
        finally:
            self.statistics.evaluations += 1
            self.statistics.geometry_operations += 1
            self.statistics.elapsed_seconds += perf_counter() - start


@dataclass(frozen=True)
class CumulativeAreaModel:
    """Área acumulada exata por trechos quadráticos entre eventos de vértices."""

    coordinates: tuple[float, ...]
    prefix_areas: tuple[float, ...]
    # Em cada intervalo, a largura é ``slope * coordinate + intercept``.
    slopes: tuple[float, ...]
    intercepts: tuple[float, ...]
    total_area: float


class PrecomputedAreaEvaluator(AreaEvaluator):
    """Consulta analítica da área acumulada entre eventos de vértices.

    Para cada intervalo aberto delimitado por coordenadas de vértices, a seção
    transversal de cada anel é soma de segmentos lineares. A largura total é,
    portanto, linear e sua integral é quadrática. O modelo atende exteriores,
    interiores, ``MultiPolygon`` e geometrias desconectadas sem aproximação por
    amostragem e sem operações Shapely durante cada consulta.
    """

    name = "precomputed"

    def __init__(self, max_models: int = 512) -> None:
        super().__init__()
        self.max_models = max(1, max_models)
        self.event_coordinates: OrderedDict[tuple[int, bool], tuple[float, ...]] = OrderedDict()
        self.models: OrderedDict[tuple[int, bool], CumulativeAreaModel] = OrderedDict()

    def events_for(self, polygon: BaseGeometry, horizontal: bool) -> tuple[float, ...]:
        key = (id(polygon), horizontal)
        if key not in self.models:
            self.models[key] = self._build_model(polygon, horizontal)
            self.event_coordinates[key] = self.models[key].coordinates
            self.statistics.index_builds += 1
            if len(self.models) > self.max_models:
                expired_key, _ = self.models.popitem(last=False)
                self.event_coordinates.pop(expired_key, None)
        else:
            self.models.move_to_end(key)
            self.event_coordinates.move_to_end(key)
        return self.event_coordinates[key]

    @staticmethod
    def _ring_width_coefficients(ring, coordinate: float, horizontal: bool) -> tuple[float, float]:
        """Retorna coeficientes da largura de um anel no intervalo aberto."""
        axis = 1 if horizontal else 0
        ordinate = 0 if horizontal else 1
        intersections: list[tuple[float, float]] = []
        points = list(ring.coords)
        for start, end in zip(points, points[1:]):
            x1, y1 = start[axis], start[ordinate]
            x2, y2 = end[axis], end[ordinate]
            if x1 == x2 or not (min(x1, x2) < coordinate < max(x1, x2)):
                continue
            slope = (y2 - y1) / (x2 - x1)
            intercept = y1 - slope * x1
            intersections.append((slope, intercept))
        intersections.sort(key=lambda item: item[0] * coordinate + item[1])
        if len(intersections) % 2:
            raise AreaEvaluationError("Interseções ímpares ao construir área acumulada.")
        slope_total = 0.0
        intercept_total = 0.0
        for lower, upper in zip(intersections[::2], intersections[1::2]):
            slope_total += upper[0] - lower[0]
            intercept_total += upper[1] - lower[1]
        return slope_total, intercept_total

    def _build_model(self, polygon: BaseGeometry, horizontal: bool) -> CumulativeAreaModel:
        axis = 1 if horizontal else 0
        coordinates = sorted(
            {point[axis] for member in _polygon_members(polygon) for ring in [member.exterior, *member.interiors] for point in ring.coords}
        )
        if len(coordinates) < 2:
            raise AreaEvaluationError("A geometria não possui intervalo para uma área acumulada.")

        prefix = [0.0]
        slopes: list[float] = []
        intercepts: list[float] = []
        for lower, upper in zip(coordinates, coordinates[1:]):
            midpoint = (lower + upper) / 2
            slope = 0.0
            intercept = 0.0
            for member in _polygon_members(polygon):
                outer_slope, outer_intercept = self._ring_width_coefficients(member.exterior, midpoint, horizontal)
                slope += outer_slope
                intercept += outer_intercept
                for interior in member.interiors:
                    hole_slope, hole_intercept = self._ring_width_coefficients(interior, midpoint, horizontal)
                    slope -= hole_slope
                    intercept -= hole_intercept
            area = 0.5 * slope * (upper**2 - lower**2) + intercept * (upper - lower)
            # Pequenos negativos são apenas ruído de cancelamento numérico.
            prefix.append(prefix[-1] + max(0.0, area))
            slopes.append(slope)
            intercepts.append(intercept)

        return CumulativeAreaModel(
            tuple(coordinates), tuple(prefix), tuple(slopes), tuple(intercepts), max(0.0, prefix[-1])
        )

    def evaluate(self, slice_coord, polygon, fixed_coord1, fixed_coord2, horizontal, forward) -> float:
        start = perf_counter()
        try:
            self.events_for(polygon, horizontal)
            model = self.models[(id(polygon), horizontal)]
            if slice_coord <= model.coordinates[0]:
                accumulated = 0.0
            elif slice_coord >= model.coordinates[-1]:
                accumulated = model.total_area
            else:
                index = bisect_right(model.coordinates, slice_coord) - 1
                lower = model.coordinates[index]
                accumulated = model.prefix_areas[index] + (
                    0.5 * model.slopes[index] * (slice_coord**2 - lower**2)
                    + model.intercepts[index] * (slice_coord - lower)
                )
                accumulated = min(model.total_area, max(0.0, accumulated))
            return accumulated if forward else model.total_area - accumulated
        finally:
            self.statistics.evaluations += 1
            self.statistics.elapsed_seconds += perf_counter() - start


class CachedAreaEvaluator(AreaEvaluator):
    """LRU limitado; cada geometria residual possui identidade própria."""

    def __init__(self, delegate: AreaEvaluator, max_entries: int = 512) -> None:
        super().__init__()
        self.delegate = delegate
        self.max_entries = max_entries
        self._cache: OrderedDict[tuple[object, ...], float] = OrderedDict()

    def evaluate(self, slice_coord, polygon, fixed_coord1, fixed_coord2, horizontal, forward) -> float:
        start = perf_counter()
        key = (id(polygon), slice_coord, fixed_coord1, fixed_coord2, horizontal, forward)
        self.statistics.evaluations += 1
        try:
            if key in self._cache:
                self.statistics.cache_hits += 1
                self._cache.move_to_end(key)
                return self._cache[key]
            before_operations = self.delegate.statistics.geometry_operations
            before_indexes = self.delegate.statistics.index_builds
            value = self.delegate.evaluate(slice_coord, polygon, fixed_coord1, fixed_coord2, horizontal, forward)
            self.statistics.geometry_operations += self.delegate.statistics.geometry_operations - before_operations
            self.statistics.index_builds += self.delegate.statistics.index_builds - before_indexes
            self._cache[key] = value
            self._cache.move_to_end(key)
            if len(self._cache) > self.max_entries:
                self._cache.popitem(last=False)
            return value
        finally:
            self.statistics.elapsed_seconds += perf_counter() - start


def build_area_evaluator(
    strategy: AreaStrategy, slicer: "StackedPolygonSlicerV2", cache_size: int = 512
) -> AreaEvaluator:
    if strategy == "split":
        evaluator: AreaEvaluator = SplitAreaEvaluator(slicer)
    elif strategy == "half_plane":
        evaluator = HalfPlaneAreaEvaluator()
    elif strategy == "precomputed":
        evaluator = PrecomputedAreaEvaluator(max_models=max(1, cache_size))
    else:
        raise ValueError(f"Estratégia de área desconhecida: {strategy}")
    return CachedAreaEvaluator(evaluator, cache_size) if cache_size > 0 else evaluator


class _LegacyDelegatingStackedPolygonSlicerV2(LegacyStackedPolygonSlicer):
    """Núcleo V2 compatível, com avaliação de área configurável e tolerâncias."""

    def __init__(
        self,
        *args,
        coordinate_tolerance: float = 1e-6,
        relative_area_tolerance: float = 1e-9,
        topology_tolerance: float = 1e-9,
        area_strategy: AreaStrategy = "split",
        area_cache_size: int = 512,
        **kwargs,
    ) -> None:
        self.coordinate_tolerance = coordinate_tolerance
        self.relative_area_tolerance = relative_area_tolerance
        self.topology_tolerance = topology_tolerance
        super().__init__(*args, **kwargs)
        self.area_strategy = area_strategy
        self.area_evaluator = build_area_evaluator(area_strategy, self, area_cache_size)

    @property
    def area_evaluation_statistics(self) -> AreaEvaluationStatistics:
        return self.area_evaluator.statistics

    def getSliceArea(self, slice_coord, poly, fixed_coord1, fixed_coord2, horizontal, forward):
        return self.area_evaluator.evaluate(
            slice_coord, poly, fixed_coord1, fixed_coord2, horizontal, forward
        )

    def brent(self, xa, xb, xtol, ftol, max_iter, geom, fixedCoord1, fixedCoord2, targetArea, horizontal, forward):
        """Compatibiliza tolerâncias sem usar a tolerância de área como distância."""
        effective_xtol = self.coordinate_tolerance if self.coordinate_tolerance > 0 else xtol
        effective_ftol = max(ftol, abs(targetArea) * self.relative_area_tolerance)
        return super().brent(
            xa, xb, effective_xtol, effective_ftol, max_iter, geom, fixedCoord1, fixedCoord2,
            targetArea, horizontal, forward,
        )

    def splitPoly(self, polygon, splitter, horizontal, forward):
        """Divide e classifica resíduos por adjacência de borda, não mero toque.

        A seleção de ``left``/``right`` é compatível com o legado. A diferença é
        que polígonos que tocam apenas em um ponto permanecem resíduos separados.
        """
        pieces = list(_polygon_members(shapely_split(polygon, LineString(splitter))))
        if len(pieces) <= 1:
            raise TopologyError("A linha de corte não dividiu a geometria em parcelas poligonais.")

        def choose_min(index, tie_index, tie_min=True):
            return min(
                range(len(pieces)),
                key=lambda item: (pieces[item].bounds[index], pieces[item].bounds[tie_index] if tie_min else -pieces[item].bounds[tie_index]),
            )

        def choose_max(index, tie_index, tie_max=True):
            return max(
                range(len(pieces)),
                key=lambda item: (pieces[item].bounds[index], pieces[item].bounds[tie_index] if tie_max else -pieces[item].bounds[tie_index]),
            )

        if forward and horizontal:  # baixo → cima
            left = pieces.pop(choose_max(3, 0))
            right = pieces.pop(choose_min(1, 0))
        elif forward and not horizontal:  # esquerda → direita
            left = pieces.pop(choose_max(2, 1))
            right = pieces.pop(choose_min(0, 1))
        elif not forward and horizontal:  # cima → baixo
            left = pieces.pop(choose_min(1, 0))
            right = pieces.pop(choose_max(3, 0))
        else:  # direita → esquerda
            left = pieces.pop(choose_min(0, 1))
            right = pieces.pop(choose_max(2, 1))

        contiguous, residuals = [], []
        for candidate in pieces:
            shared_border = left.boundary.intersection(candidate.boundary).length
            if shared_border > self.topology_tolerance:
                contiguous.append(candidate)
            else:
                residuals.append(candidate)
        if contiguous:
            left = unary_union([left, *contiguous])
        return left, right, residuals


class StackedPolygonSlicerV2(StackedPolygonSlicerV2Core):
    """Fachada compatível para o núcleo V2 independente.

    Aceita a assinatura histórica baseada em ``layer``, mas extrai a geometria
    uma única vez e executa exclusivamente :class:`StackedPolygonSlicerV2Core`.
    A classe delegadora antiga permanece privada somente para referência de
    migração e não é usada pelo gerenciador V2 nem exportada publicamente.
    """

    def __init__(
        self,
        layer,
        outFilePath: str,
        absorb_flag: bool,
        direction: int,
        tolerance: float,
        offset: float,
        mode: str,
        area: float = 1,
        cuts: int = 1,
        *,
        max_iterations: int = 500,
        require_connected: bool = False,
        coordinate_tolerance: float = 1e-6,
        relative_area_tolerance: float = 1e-9,
        topology_tolerance: float = 1e-9,
        area_strategy: AreaStrategy = "split",
        area_cache_size: int = 512,
    ) -> None:
        geometries = []
        for feature in layer:
            raw_geometry = feature.get("geometry") if hasattr(feature, "get") else None
            if raw_geometry:
                geometries.append(shape(raw_geometry))
        # Permite testar utilitários como splitPoly sem uma camada real.
        geometry = unary_union(geometries) if geometries else box(0, 0, 1, 1)
        self.outFilePath = outFilePath
        self.offset = offset
        self.area_strategy = area_strategy
        super().__init__(
            geometry,
            absorb_flag=absorb_flag,
            direction=direction,
            tolerance=tolerance,
            mode=mode,
            area=area,
            cuts=cuts,
            offset=offset,
            coordinate_tolerance=coordinate_tolerance,
            relative_area_tolerance=relative_area_tolerance,
            topology_tolerance=topology_tolerance,
            max_iterations=max_iterations,
            require_connected=require_connected,
            evaluator_factory=lambda core: build_area_evaluator(area_strategy, core, area_cache_size),
        )


class StackedPolygonSlicerManagerV2:
    """Gerenciador V2 com a assinatura compatível do gerenciador legado.

    A política ``preserve`` mantém como parcela residual um componente que recebeu
    zero partes na alocação proporcional; portanto, o número efetivo pode exceder
    o solicitado. Isso é preferível a descartá-lo silenciosamente.
    """

    def __init__(
        self,
        file_name: str,
        outFilePath: str,
        absorb_flag: bool,
        direction: int,
        tolerance: float,
        offset: float,
        mode: str,
        area: float = 1,
        cuts: int = 1,
        scale_of: float = 1.0,
        angle: float = 0.0,
        *,
        processing_crs: str | None = None,
        repair_invalid: bool = True,
        small_component_policy: SmallComponentPolicy = "preserve",
        require_connected: bool = False,
        coordinate_tolerance: float = 1e-6,
        relative_area_tolerance: float = 1e-9,
        topology_tolerance: float = 1e-9,
        area_strategy: AreaStrategy = "split",
        area_cache_size: int = 512,
        max_iterations: int = 500,
        accumulate_results: bool = True,
        crs_policy: CRSPolicy = "auto_utm",
        orientation_strategy: OrientationStrategy = "manual",
        orientation_step: float = 10.0,
        orientation_angles: Sequence[float] | None = None,
        orientation_directions: Sequence[int] | None = None,
        orientation_weights: tuple[float, float, float] = (1.0, 1.0, 1.0),
    ) -> None:
        self.file_name = file_name
        self.outFilePath = outFilePath
        self.absorb_flag = absorb_flag
        self.direction = direction
        self.tolerance = tolerance
        self.offset = offset
        self.mode = mode
        self.area = area
        self.cuts = cuts
        self.scale_of = scale_of
        self.angle = angle
        self.repair_invalid = repair_invalid
        self.small_component_policy = small_component_policy
        self.require_connected = require_connected
        self.coordinate_tolerance = coordinate_tolerance
        self.relative_area_tolerance = relative_area_tolerance
        self.topology_tolerance = topology_tolerance
        self.area_strategy = area_strategy
        self.area_cache_size = area_cache_size
        self.max_iterations = max_iterations
        self.accumulate_results = accumulate_results
        self.crs_policy = crs_policy
        self.orientation_strategy = orientation_strategy
        self.orientation_step = orientation_step
        self.orientation_angles = tuple(orientation_angles) if orientation_angles is not None else None
        self.orientation_directions = tuple(orientation_directions) if orientation_directions is not None else None
        self.orientation_weights = orientation_weights
        self.orientation_result: OrientationOptimizationResult | None = None
        self.geometries: list[BaseGeometry] = []
        self.diagnostics: list[str] = []
        self.area_evaluation_statistics = AreaEvaluationStatistics()

        if area_strategy not in {"split", "half_plane", "precomputed"}:
            raise ValueError(f"Estratégia de área desconhecida: {area_strategy}")
        if area_cache_size < 0:
            raise ValueError("O tamanho do cache de área não pode ser negativo.")
        if max_iterations < 1:
            raise ValueError("max_iterations deve ser maior que zero.")
        if min(tolerance, coordinate_tolerance, relative_area_tolerance, topology_tolerance) < 0:
            raise ValueError("As tolerâncias devem ser maiores ou iguais a zero.")
        if crs_policy not in {"auto_utm", "local_equal_area", "explicit"}:
            raise ValueError(f"Política de CRS desconhecida: {crs_policy}")
        if small_component_policy not in {"preserve", "require_one", "error"}:
            raise ValueError(f"Política de componente pequeno desconhecida: {small_component_policy}")
        if orientation_strategy not in {"manual", "auto"}:
            raise ValueError(f"Estratégia de orientação desconhecida: {orientation_strategy}")
        if not math.isfinite(orientation_step) or orientation_step <= 0 or orientation_step > 90:
            raise ValueError("orientation_step deve ser finito, maior que zero e menor ou igual a 90 graus.")
        if self.orientation_directions is not None and any(direction not in {0, 1, 2, 3} for direction in self.orientation_directions):
            raise ValueError("orientation_directions deve conter apenas direções entre 0 e 3.")
        if self.orientation_angles is not None and any(not math.isfinite(angle) for angle in self.orientation_angles):
            raise ValueError("orientation_angles deve conter apenas ângulos finitos.")
        if (
            len(orientation_weights) != 3
            or any(not math.isfinite(value) or value < 0 for value in orientation_weights)
            or sum(orientation_weights) <= 0
        ):
            raise ValueError("orientation_weights deve possuir três pesos finitos, não negativos e com soma positiva.")

        source = gpd.read_file(file_name)
        if source.crs is None:
            raise GeometryNormalizationError("A camada de entrada precisa definir um CRS.")
        self.original_crs = source.crs
        self.processing_crs = self._select_processing_crs(source, processing_crs, crs_policy)
        if self.processing_crs is None:
            raise GeometryNormalizationError("Não foi possível estimar um CRS de processamento projetado.")
        if source.crs.is_geographic or str(source.crs) != str(self.processing_crs):
            source = source.to_crs(self.processing_crs)

        normalizer = GeometryNormalizer(repair_invalid=repair_invalid)
        self.normalization_report = NormalizationReport()
        for source_index, geometry in enumerate(source.geometry):
            report = normalizer.normalize(geometry, str(source_index))
            self.normalization_report.components.extend(report.components)
            self.normalization_report.warnings.extend(report.warnings)
            self.normalization_report.repairs.extend(report.repairs)
            self.normalization_report.empty_geometries.extend(report.empty_geometries)
            self.normalization_report.ignored_geometries.extend(report.ignored_geometries)
        self.components = self.normalization_report.components
        if not self.components:
            raise GeometryNormalizationError("Nenhum componente Polygon/MultiPolygon válido foi encontrado.")

        self._set_orientation(direction, angle)
        self.allocation: AllocationResult | None = None
        if mode == CUTMODE.Cuts.name:
            require_one = small_component_policy == "require_one"
            self.allocation = allocate_largest_remainder(self.components, int(cuts), require_one=require_one)
            if self.allocation.zero_allocations and small_component_policy == "error":
                raise AllocationError("Há componentes sem parcela na distribuição proporcional.")
            if self.allocation.zero_allocations:
                self.diagnostics.append(
                    "Componentes preservados como residuais: " + ", ".join(self.allocation.zero_allocations)
                )
        elif mode == CUTMODE.Area.name and area <= 0:
            raise ValueError("A área-alvo deve ser maior que zero.")
        elif mode not in {CUTMODE.Area.name, CUTMODE.Cuts.name}:
            raise ValueError(f"Modo de corte desconhecido: {mode}")
        LOGGER.info(
            "V2 preparada: componentes=%d, crs_processamento=%s, estratégia_área=%s",
            len(self.components), self.processing_crs, self.area_strategy,
        )

    def _set_orientation(self, direction: int, angle: float) -> None:
        """Aplica uma orientação absoluta sem alterar as geometrias de origem."""
        if direction not in {0, 1, 2, 3}:
            raise ValueError("direction deve estar entre 0 e 3.")
        if not math.isfinite(angle):
            raise TransformParameterError("A rotação deve ser um número finito.")
        self.direction = direction
        self.angle = float(angle)
        self.transform_context = TransformContext.from_components(self.components, self.scale_of, self.angle)
        self.transformed_components = {
            component.component_id: self.transform_context.apply(component.geometry) for component in self.components
        }

    def _orientation_candidates(self) -> tuple[tuple[int, float], ...]:
        if self.orientation_angles is None:
            count = int(math.floor(90 / self.orientation_step))
            angles = tuple(round(index * self.orientation_step, 12) for index in range(count + 1))
            if angles[-1] != 90:
                angles = (*angles, 90.0)
        else:
            angles = tuple(sorted({float(angle) for angle in self.orientation_angles}))
        directions = tuple(sorted(set(self.orientation_directions or (0, 1, 2, 3))))
        if not angles or not directions:
            raise OrientationOptimizationError("A busca automática precisa de ao menos um ângulo e uma direção.")
        return tuple((direction, angle) for angle in angles for direction in directions)

    def _evaluate_orientation_candidate(self, direction: int, angle: float) -> OrientationCandidate:
        """Executa candidato isolado para impedir que caches/resíduos vazem ao final."""
        try:
            candidate_manager = StackedPolygonSlicerManagerV2(
                self.file_name, self.outFilePath, self.absorb_flag, direction, self.tolerance, self.offset,
                self.mode, self.area, self.cuts, self.scale_of, angle,
                processing_crs=str(self.processing_crs),
                repair_invalid=self.repair_invalid,
                small_component_policy=self.small_component_policy,
                require_connected=self.require_connected,
                coordinate_tolerance=self.coordinate_tolerance,
                relative_area_tolerance=self.relative_area_tolerance,
                topology_tolerance=self.topology_tolerance,
                area_strategy=self.area_strategy,
                area_cache_size=self.area_cache_size,
                max_iterations=self.max_iterations,
                accumulate_results=True,
                crs_policy="explicit",
                orientation_strategy="manual",
            )
            events = list(candidate_manager.run())
            final = json.loads(events[-1]) if events else {"success": False, "error": "O candidato não emitiu eventos."}
            if not final.get("success", False):
                return OrientationCandidate(direction, angle, None, False, str(final.get("error", "Partição inválida.")))
            quality = evaluate_orientation_quality(
                candidate_manager.geometries,
                candidate_manager.validation.target_area or 0.0,
                self.orientation_weights,
            )
            return OrientationCandidate(direction, angle, quality, True)
        except Exception as exc:
            return OrientationCandidate(direction, angle, None, False, str(exc))

    def optimize_orientation(self) -> OrientationOptimizationResult:
        """Busca em grade por direção e ângulo e seleciona o menor custo.

        Empates são determinísticos: custo, ângulo e direção. A busca é
        deliberadamente *opt-in*, pois executa uma partição por candidato.
        """
        candidates = tuple(
            self._evaluate_orientation_candidate(direction, angle)
            for direction, angle in self._orientation_candidates()
        )
        valid_candidates = [candidate for candidate in candidates if candidate.valid and candidate.quality is not None]
        if not valid_candidates:
            details = "; ".join(
                f"direção={candidate.direction}, ângulo={candidate.angle:g}: {candidate.message}"
                for candidate in candidates
            )
            raise OrientationOptimizationError(f"Nenhuma orientação candidata foi válida. {details}")
        selected = min(valid_candidates, key=lambda candidate: (candidate.quality.cost, candidate.angle, candidate.direction))
        result = OrientationOptimizationResult(selected, candidates)
        self.orientation_result = result
        self._set_orientation(selected.direction, selected.angle)
        self.diagnostics.append(
            "Orientação automática selecionada: "
            f"direção={selected.direction}, rotação={selected.angle:g}°, custo={selected.quality.cost:.6g}; "
            f"candidatos válidos={len(valid_candidates)}/{len(candidates)}."
        )
        return result

    @staticmethod
    def _select_processing_crs(source: gpd.GeoDataFrame, processing_crs: str | None, policy: CRSPolicy):
        """Escolhe CRS métrico sem tratar UTM como equivalente em área."""
        if processing_crs is not None:
            return processing_crs
        if policy == "explicit":
            raise GeometryNormalizationError("A política 'explicit' exige processing_crs.")
        if policy == "auto_utm":
            return source.estimate_utm_crs() if source.crs.is_geographic else source.crs

        # LAEA local: apropriada para preservar área na vizinhança da entrada,
        # mas não substitui projeções regionais adequadas para grandes extensões.
        geographic = source.to_crs("EPSG:4326") if not source.crs.is_geographic else source
        centre = geographic.geometry.union_all().centroid
        return f"+proj=laea +lat_0={centre.y:.12g} +lon_0={centre.x:.12g} +datum=WGS84 +units=m +no_defs"

    @staticmethod
    def format_geodataframe(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
        """Compatibilidade: mantém a assinatura, sem colapsar componentes na V2."""
        return gdf.copy()

    @staticmethod
    def JsonGenerator(*args, **kwargs):
        return LegacyManager.JsonGenerator(*args, **kwargs)

    @staticmethod
    def GeoJsonGenerator(*args, **kwargs):
        return LegacyManager.GeoJsonGenerator(*args, **kwargs)

    @staticmethod
    def open_wkt_or_geojson(*args, **kwargs):
        return LegacyManager.open_wkt_or_geojson(*args, **kwargs)

    def _layer_for(self, geometry: BaseGeometry, component_id: str):
        feature_collection = {
            "type": "FeatureCollection",
            "features": [{"type": "Feature", "id": component_id, "properties": {}, "geometry": mapping(geometry)}],
        }
        return fiona.open(io.BytesIO(json.dumps(feature_collection).encode("utf-8")), driver="GeoJSON")

    def _restore(self, geometry: BaseGeometry) -> BaseGeometry:
        return self.transform_context.invert(geometry)

    def _yield_json(self, geometry: BaseGeometry, complete: bool = False, success: bool = True, error: str = "") -> str:
        restored = self._restore(geometry)
        return self.JsonGenerator(restored, complete, success, error, self.processing_crs, self.original_crs)

    def run(self) -> Iterator[str]:
        """Gera parcelas parciais e um único evento consolidado de conclusão."""
        if self.orientation_strategy == "auto" and self.orientation_result is None:
            self.optimize_orientation()
        completed_parts: list[Polygon] = []
        had_error = False
        for component in self.components:
            component_id = component.component_id
            transformed = self.transformed_components[component_id]
            allocated = self.allocation.allocations[component_id] if self.allocation else None
            if allocated == 0:
                completed_parts.append(transformed)
                if self.accumulate_results:
                    self.geometries.append(self._restore(transformed))
                yield self._yield_json(transformed)
                continue

            # Área e offset são convertidos para o espaço escalado (A' = s²A).
            scaled_area = self.area * self.scale_of**2
            scaled_offset = self.offset * self.scale_of**2
            core_mode = CUTMODE.Cuts.name if self.mode == CUTMODE.Cuts.name else CUTMODE.Area.name
            core_cuts = allocated if allocated is not None else 1
            slicer = StackedPolygonSlicerV2Core(
                    transformed,
                    absorb_flag=self.absorb_flag,
                    direction=self.direction,
                    tolerance=self.tolerance * self.scale_of**2,
                    mode=core_mode,
                    area=scaled_area,
                    cuts=core_cuts,
                    offset=scaled_offset,
                    coordinate_tolerance=self.coordinate_tolerance * self.scale_of,
                    relative_area_tolerance=self.relative_area_tolerance,
                    topology_tolerance=self.topology_tolerance * self.scale_of,
                    max_iterations=self.max_iterations,
                    require_connected=self.require_connected,
                    evaluator_factory=lambda core: build_area_evaluator(self.area_strategy, core, self.area_cache_size),
            )
            for geometry, complete, success, error in slicer.run():
                if complete:
                    if success:
                        for part in slicer.geometries:
                            completed_parts.extend(_polygon_members(part))
                    else:
                        had_error = True
                        self.diagnostics.append(f"{component_id}: {error}")
                    continue
                restored = self._restore(geometry)
                if self.accumulate_results:
                    self.geometries.append(restored)
                yield self._yield_json(geometry, success=success, error=error)
            self.area_evaluation_statistics.merge(slicer.area_evaluation_statistics)

        input_geometry = unary_union([component.geometry for component in self.components])
        # Em falha do núcleo, serializa a entrada normalizada para que o evento
        # final preserve o diagnóstico em vez de falhar ao calcular centróide de
        # uma geometria vazia.
        output_geometry = MultiPolygon(completed_parts) if completed_parts else (input_geometry if had_error else GeometryCollection())
        # A validação ocorre no CRS de processamento depois da transformação
        # inversa, portanto compara a mesma região física da entrada.
        restored_parts = [self._restore(part) for part in completed_parts]
        expected_parts = None
        if self.allocation is not None:
            # Residual explícito de um componente com alocação zero conta como
            # uma parcela de saída; não é descartado para forçar o número.
            expected_parts = sum(max(1, amount) for amount in self.allocation.allocations.values())
        validation_target = (
            input_geometry.area / max(1, int(self.cuts)) + self.offset
            if self.mode == CUTMODE.Cuts.name else self.area
        )
        self.validation = ResultValidator.validate(
            input_geometry,
            restored_parts,
            expected_parts=expected_parts,
            target_area=validation_target,
        )
        area_validation_tolerance = max(self.tolerance, input_geometry.area * self.relative_area_tolerance)
        if not self.validation.within_tolerance(
            area_validation_tolerance, self.topology_tolerance, require_connected=self.require_connected
        ):
            self.diagnostics.append(
                "Validação topológica falhou: "
                f"diferença simétrica={self.validation.symmetric_difference_area:.12g}, "
                f"sobreposição={self.validation.overlap_area:.12g}, "
                f"parcelas inválidas={self.validation.invalid_parts}"
            )
            had_error = True
        if expected_parts is not None and self.validation.part_count != expected_parts:
            self.diagnostics.append(
                f"Quantidade de parcelas divergente: esperadas={expected_parts}, geradas={self.validation.part_count}. "
                "A geometria exigiu resíduos adicionais; a conservação topológica foi verificada separadamente."
            )
        yield self._yield_json(
            output_geometry,
            complete=True,
            success=not had_error,
            error="; ".join(self.diagnostics),
        )

    def run_events(self) -> Iterator[SlicerEvent]:
        """Expõe parcela, progresso, aviso e conclusão sem alterar ``run()``.

        A compatibilidade permanece em ``run()``, que entrega apenas os JSONs
        históricos. Este adaptador evita que o consolidado final seja consumido
        como se fosse mais uma parcela.
        """
        produced_parts = 0
        for serialized in self.run():
            payload = json.loads(serialized)
            if not payload["complete"]:
                produced_parts += 1
                yield SlicerEvent("part", payload, produced_parts=produced_parts)
                yield SlicerEvent("progress", message="Parcela gerada", produced_parts=produced_parts)
                continue
            message = str(payload.get("error", ""))
            if message:
                yield SlicerEvent("warning", message=message, produced_parts=produced_parts)
            if payload["success"]:
                yield SlicerEvent("completed", payload, message=message, produced_parts=produced_parts)
            else:
                yield SlicerEvent("failure", payload, message=message, produced_parts=produced_parts)


# Nome explícito para adoção gradual por aplicações externas.
ImprovedStackedPolygonSlicerManager = StackedPolygonSlicerManagerV2
ImprovedStackedPolygonSlicer = StackedPolygonSlicerV2

