"""Núcleo independente da segunda versão do fatiador empilhado.

Este módulo nasce da estrutura do ``stacked.py``, mas não importa nem herda o
algoritmo legado. Mantém a característica do Polygon Divider: extrai uma fatia
principal e a subdivide na orientação transversal, alternando os dois eixos.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Any, Callable, Iterator

from shapely.geometry import LineString
from shapely.geometry.base import BaseGeometry
from shapely.ops import split as shapely_split
from shapely.ops import unary_union


class CutSearchError(RuntimeError):
    """Falha estruturada ao encontrar uma coordenada de corte."""

    def __init__(self, status: "CutSearchStatus", message: str) -> None:
        super().__init__(message)
        self.status = status


class CutTopologyError(RuntimeError):
    """Um corte não produziu duas regiões poligonais utilizáveis."""


class CutSearchStatus(str, Enum):
    """Resultado ou motivo de falha da busca numérica de um corte."""

    CONVERGED = "converged"
    LOWER_ENDPOINT = "lower_endpoint"
    UPPER_ENDPOINT = "upper_endpoint"
    INVALID_INTERVAL = "invalid_interval"
    NOT_BRACKETED = "not_bracketed"
    CONSTANT_AREA = "constant_area"
    NON_CONVERGENCE = "non_convergence"


@dataclass(frozen=True)
class CutSearchResult:
    coordinate: float
    area_error: float
    iterations: int
    status: CutSearchStatus = CutSearchStatus.CONVERGED


def _polygon_members(geometry: BaseGeometry):
    if geometry.geom_type == "Polygon":
        yield geometry
    elif geometry.geom_type in {"MultiPolygon", "GeometryCollection"}:
        for member in geometry.geoms:
            yield from _polygon_members(member)


def fragment_adjacency(fragments: list[BaseGeometry], minimum_shared_border: float) -> dict[int, set[int]]:
    """Grafo de adjacência por fronteira, sem confundir contato pontual.

    Uma aresta só é criada quando duas parcelas compartilham um segmento com
    comprimento positivo acima da tolerância topológica. O grafo é pequeno
    (fragmentos de um único corte) e torna explícita a política usada para
    tratar resíduos.
    """
    graph = {index: set() for index in range(len(fragments))}
    for left_index, left in enumerate(fragments):
        for right_index in range(left_index + 1, len(fragments)):
            if left.boundary.intersection(fragments[right_index].boundary).length > minimum_shared_border:
                graph[left_index].add(right_index)
                graph[right_index].add(left_index)
    return graph


class StackedPolygonSlicerV2Core:
    """Implementação V2 do núcleo, sem dependência do fatiador legado.

    ``evaluator_factory`` injeta as estratégias de área da V2 sem acoplar este
    módulo aos detalhes de serialização e gerenciamento de CRS.
    """

    def __init__(
        self,
        geometry: BaseGeometry,
        *,
        absorb_flag: bool,
        direction: int,
        tolerance: float,
        mode: str,
        area: float,
        cuts: int,
        offset: float,
        coordinate_tolerance: float,
        relative_area_tolerance: float,
        topology_tolerance: float,
        max_iterations: int,
        require_connected: bool,
        evaluator_factory: Callable[[Any], Any],
    ) -> None:
        if geometry.is_empty or geometry.area <= 0:
            raise CutTopologyError("A geometria de entrada não possui área positiva.")
        self.geometry = geometry
        self.absorb_flag = absorb_flag
        self.direction = direction
        self.tolerance = tolerance
        self.mode = mode
        self.requested_cuts = max(1, int(cuts))
        self.offset = offset
        self.coordinate_tolerance = coordinate_tolerance
        self.relative_area_tolerance = relative_area_tolerance
        self.topology_tolerance = topology_tolerance
        self.max_iterations = max_iterations
        self.require_connected = require_connected
        self.geometries: list[BaseGeometry] = []
        self.area_evaluator = evaluator_factory(self)

        if mode == "Cuts":
            # Compatibilidade com o algoritmo histórico: no modo por
            # quantidade, offset é uma área adicionada ao alvo de cada parcela.
            self.target_area = geometry.area / self.requested_cuts + offset
        elif mode == "Area":
            if area <= 0:
                raise ValueError("A área-alvo deve ser maior que zero.")
            self.target_area = area
        else:
            raise ValueError(f"Modo de corte desconhecido: {mode}")

    @property
    def area_evaluation_statistics(self):
        return self.area_evaluator.statistics

    def getSliceArea(self, slice_coord, poly, fixed_coord1, fixed_coord2, horizontal, forward):
        return self.area_evaluator.evaluate(slice_coord, poly, fixed_coord1, fixed_coord2, horizontal, forward)

    def _area_tolerance(self, target: float) -> float:
        return max(self.tolerance, abs(target) * self.relative_area_tolerance)

    def find_cut_coordinate(
        self, polygon: BaseGeometry, target: float, horizontal: bool, forward: bool
    ) -> CutSearchResult:
        """Busca Brent-Dekker delimitada, com erros e tolerâncias explícitos."""
        min_x, min_y, max_x, max_y = polygon.bounds
        lower, upper = (min_y, max_y) if horizontal else (min_x, max_x)
        fixed_1, fixed_2 = (min_x, max_x) if horizontal else (min_y, max_y)
        area_tolerance = self._area_tolerance(target)
        if not lower < upper:
            raise CutSearchError(CutSearchStatus.INVALID_INTERVAL, "O intervalo de busca do corte é vazio.")

        # ``split`` sobre uma borda não produz duas regiões. A margem é uma
        # tolerância de coordenada (não de área), como no ``buffer`` do legado.
        margin = max(self.coordinate_tolerance, (upper - lower) * 1e-12)
        lower += margin
        upper -= margin
        if not lower < upper:
            raise CutSearchError(CutSearchStatus.INVALID_INTERVAL, "O intervalo interno de busca do corte é vazio.")

        # Os extremos são avaliados antes da iteração: falhas de delimitação
        # ficam distintas de uma coordenada válida igual a zero.
        low_value = self.getSliceArea(lower, polygon, fixed_1, fixed_2, horizontal, forward) - target
        high_value = self.getSliceArea(upper, polygon, fixed_1, fixed_2, horizontal, forward) - target
        if abs(low_value) <= area_tolerance:
            return CutSearchResult(lower, low_value, 0, CutSearchStatus.LOWER_ENDPOINT)
        if abs(high_value) <= area_tolerance:
            return CutSearchResult(upper, high_value, 0, CutSearchStatus.UPPER_ENDPOINT)
        if low_value * high_value > 0:
            status = CutSearchStatus.CONSTANT_AREA if math.isclose(low_value, high_value, abs_tol=area_tolerance) else CutSearchStatus.NOT_BRACKETED
            raise CutSearchError(status, "A área-alvo não está delimitada no intervalo de corte.")

        # Implementação Brent-Dekker: interpolação secante/quadrática quando
        # segura, com bisseção como salvaguarda. Mantém a semântica numérica do
        # Polygon Divider, mas não confunde coordenada 0 com falha.
        a, b = lower, upper
        fa, fb = low_value, high_value
        c, fc = a, fa
        d = e = b - a
        epsilon = math.ulp(1.0)
        for iteration in range(1, self.max_iterations + 1):
            if (fb > 0 and fc > 0) or (fb < 0 and fc < 0):
                c, fc = a, fa
                d = e = b - a
            if abs(fc) < abs(fb):
                a, b, c = b, c, b
                fa, fb, fc = fb, fc, fb

            coordinate_tolerance = 2 * epsilon * abs(b) + self.coordinate_tolerance / 2
            midpoint = (c - b) / 2
            if abs(fb) <= area_tolerance or abs(midpoint) <= coordinate_tolerance:
                return CutSearchResult(b, fb, iteration, CutSearchStatus.CONVERGED)

            if abs(e) >= coordinate_tolerance and abs(fa) > abs(fb):
                ratio = fb / fa
                if a == c:
                    p = 2 * midpoint * ratio
                    q = 1 - ratio
                else:
                    q = fa / fc
                    r = fb / fc
                    p = ratio * (2 * midpoint * q * (q - r) - (b - a) * (r - 1))
                    q = (q - 1) * (r - 1) * (ratio - 1)
                if p > 0:
                    q = -q
                else:
                    p = -p
                previous_step = e
                e = d
                if q != 0 and 2 * p < min(3 * midpoint * q - abs(coordinate_tolerance * q), abs(previous_step * q)):
                    d = p / q
                else:
                    d = midpoint
                    e = midpoint
            else:
                d = e = midpoint

            a, fa = b, fb
            b += d if abs(d) > coordinate_tolerance else math.copysign(coordinate_tolerance, midpoint)
            fb = self.getSliceArea(b, polygon, fixed_1, fixed_2, horizontal, forward) - target

        raise CutSearchError(
            CutSearchStatus.NON_CONVERGENCE,
            f"A busca de Brent não convergiu em {self.max_iterations} iterações.",
        )

    def splitPoly(self, polygon, splitter, horizontal, forward):
        """Cópia evoluída da classificação do núcleo legado.

        Resíduos só são incorporados quando compartilham fronteira de comprimento
        positivo; contato em um único ponto não cria uma parcela multipartes.
        """
        pieces = list(_polygon_members(shapely_split(polygon, LineString(splitter))))
        if len(pieces) <= 1:
            raise CutTopologyError("A linha de corte não dividiu a geometria.")

        if forward and horizontal:
            left = max(pieces, key=lambda item: (item.bounds[3], item.bounds[0]))
            right = min(pieces, key=lambda item: (item.bounds[1], item.bounds[0]))
        elif forward:
            left = max(pieces, key=lambda item: (item.bounds[2], item.bounds[1]))
            right = min(pieces, key=lambda item: (item.bounds[0], item.bounds[1]))
        elif horizontal:
            left = min(pieces, key=lambda item: (item.bounds[1], item.bounds[0]))
            right = max(pieces, key=lambda item: (item.bounds[3], item.bounds[0]))
        else:
            left = min(pieces, key=lambda item: (item.bounds[0], item.bounds[1]))
            right = max(pieces, key=lambda item: (item.bounds[2], item.bounds[1]))

        remaining = list(pieces)
        remaining.remove(left)
        remaining.remove(right)
        adjacency = fragment_adjacency([left, *remaining], self.topology_tolerance)
        contiguous = [candidate for index, candidate in enumerate(remaining, start=1) if index in adjacency[0]]
        residuals = [candidate for index, candidate in enumerate(remaining, start=1) if index not in adjacency[0]]
        if contiguous:
            left = unary_union([left, *contiguous])
        return left, right, residuals

    def _split_at(self, polygon: BaseGeometry, target: float, horizontal: bool, forward: bool):
        result = self.find_cut_coordinate(polygon, target, horizontal, forward)
        min_x, min_y, max_x, max_y = polygon.bounds
        line = [(min_x, result.coordinate), (max_x, result.coordinate)] if horizontal else [
            (result.coordinate, min_y), (result.coordinate, max_y)
        ]
        return (*self.splitPoly(polygon, line, horizontal, forward), result)

    def _subdivide_slice(self, polygon: BaseGeometry, count: int, horizontal: bool, forward: bool) -> Iterator[BaseGeometry]:
        """Subdivide uma fatia no eixo transversal, como o segundo laço legado."""
        remaining = polygon
        target = polygon.area / count if self.absorb_flag else self.target_area
        for _ in range(max(0, count - 1)):
            left, right, residuals, _result = self._split_at(remaining, target, horizontal, forward)
            if self.require_connected and len(list(_polygon_members(right))) != 1:
                raise CutTopologyError("A política exige parcelas conectadas, mas o corte gerou múltiplos componentes.")
            yield right
            # Resíduos permanecem na geometria de trabalho (possivelmente um
            # MultiPolygon), sem união artificial por toque. Assim, a área e a
            # quantidade ainda disponíveis permanecem consistentes.
            remaining = unary_union([left, *residuals])
        if self.require_connected and len(list(_polygon_members(remaining))) != 1:
            raise CutTopologyError("A política exige parcelas conectadas, mas o resíduo não é conectado.")
        yield remaining

    def run(self) -> Iterator[tuple[BaseGeometry, bool, bool, str]]:
        """Executa o mesmo ciclo estrutural de fatias do algoritmo legado.

        A quantidade de parcelas de uma linha não é função da quantidade que
        resta. Ela é estimada pela área de uma faixa de largura ``sqrt(alvo)``
        na borda atual. Essa é a regra que evita o padrão artificial 5, 4, 3,
        2, 1 causado por uma raiz quadrada das parcelas restantes.
        """
        try:
            total = self.geometry.area
            requested = (
                self.requested_cuts
                if self.mode == "Cuts"
                else max(1, int(round((total - self.offset) / self.target_area)))
            )
            target = total / requested + self.offset if self.mode == "Cuts" else (
                total / requested if self.absorb_flag else self.target_area
            )
            horizontal = self.direction < 2
            forward = self.direction in (0, 2)

            pending = [self.geometry]
            while pending:
                polygon = pending.pop(0)
                if polygon.is_empty or polygon.area <= 0:
                    continue
                remaining = polygon
                while remaining.area > target + self._area_tolerance(target):
                    min_x, min_y, max_x, max_y = remaining.bounds
                    lower, upper = (min_y, max_y) if horizontal else (min_x, max_x)
                    span = upper - lower
                    side = math.sqrt(target)

                    # Uma faixa cujo vão é igual ao lado estimado deve seguir
                    # diretamente para a subdivisão transversal. Sem a margem,
                    # ruído de ponto flutuante faz a sonda cair exatamente na
                    # borda e a linha não divide a geometria.
                    if span > side + self.coordinate_tolerance:
                        probe = lower + side if forward else upper - side
                        probe = min(upper - self.coordinate_tolerance, max(lower + self.coordinate_tolerance, probe))
                        fixed_1, fixed_2 = (min_x, max_x) if horizontal else (min_y, max_y)
                        probe_area = self.getSliceArea(probe, remaining, fixed_1, fixed_2, horizontal, forward)
                        subdivisions = max(1, int(round(probe_area / target)))
                        # Não pede uma fatia maior do que a geometria atual.
                        subdivisions = min(subdivisions, max(1, int(remaining.area // target)))
                        slice_target = subdivisions * target
                        left, initial_slice, residuals, _result = self._split_at(
                            remaining, slice_target, horizontal, forward
                        )
                        pending.extend(residuals)
                        remaining = left
                    else:
                        initial_slice = remaining
                        remaining = None
                        subdivisions = max(1, int(initial_slice.area // target))

                    for piece in self._subdivide_slice(initial_slice, subdivisions, not horizontal, forward):
                        self.geometries.append(piece)
                        yield piece, False, True, ""

                    if remaining is None:
                        break

                if remaining is not None and not remaining.is_empty and remaining.area > 0:
                    if remaining.area <= self._area_tolerance(target) and self.geometries:
                        # Preserva a área sem anunciar uma microfatia como uma
                        # nova parcela. O consolidado usará a geometria unida.
                        self.geometries[-1] = unary_union([self.geometries[-1], remaining])
                    else:
                        self.geometries.append(remaining)
                        yield remaining, False, True, ""

            yield self.geometry, True, True, ""
        except Exception as exc:
            yield self.geometry, True, False, str(exc)
