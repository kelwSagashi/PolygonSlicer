"""Benchmark reproduzível das estratégias de avaliação de área da V2.

Execute da raiz do projeto, por exemplo:
    python benchmarks/benchmark_area_evaluators.py --repetitions 5

O arquivo JSON produzido é deliberadamente separado do código-fonte e contém
tanto as medições quanto os contadores internos das estratégias.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import platform
import statistics
import sys
import tempfile
import tracemalloc
from pathlib import Path
from time import perf_counter

import geopandas as gpd
import shapely
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon, shape


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from polygon_slicer.algorithms.rectangular.stacked import CUTMODE, StackedPolygonSlicerManager
from polygon_slicer.algorithms.rectangular.stacked_improved import StackedPolygonSlicerManagerV2


def benchmark_case(name: str) -> Polygon:
    if name == "square":
        return Polygon([(0, 0), (1_000, 0), (1_000, 1_000), (0, 1_000)])
    if name == "concave_with_hole":
        return Polygon(
            [(0, 0), (1_000, 0), (1_000, 1_000), (650, 1_000), (650, 350), (350, 350), (350, 1_000), (0, 1_000)],
            holes=[[(75, 75), (275, 75), (275, 275), (75, 275)]],
        )
    if name == "disconnected":
        return MultiPolygon([
            Polygon([(0, 0), (700, 0), (700, 700), (0, 700)]),
            Polygon([(1_000, 100), (1_300, 100), (1_300, 500), (1_000, 500)]),
        ])
    raise ValueError(f"Caso de benchmark desconhecido: {name}")


def polygon_count(geometry) -> int:
    if isinstance(geometry, Polygon):
        return 1
    if isinstance(geometry, (MultiPolygon, GeometryCollection)):
        return sum(polygon_count(member) for member in geometry.geoms)
    return 0


def run_once(path: Path, strategy: str, cuts: int) -> dict[str, object]:
    started = perf_counter()
    tracemalloc.start()
    # O algoritmo legado ainda escreve mensagens; o benchmark mede apenas o
    # processamento, sem tornar a saída do terminal dependente dele.
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManagerV2(
            str(path), "unused.geojson", True, 0, 0.01, 0,
            CUTMODE.Cuts.name, 1, cuts, area_strategy=strategy,
        )
        events = [json.loads(event) for event in manager.run()]
    elapsed = perf_counter() - started
    _, peak_memory = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    final = events[-1]
    stats = manager.area_evaluation_statistics
    final_geometry = (
        shape(final["geojson"]["features"][0]["geometry"])
        if final.get("geojson", {}).get("features")
        else GeometryCollection()
    )
    return {
        "elapsed_seconds": elapsed,
        "success": bool(final["success"]),
        "parts": polygon_count(final_geometry),
        "topology_error": manager.validation.symmetric_difference_area,
        "area_evaluations": stats.evaluations,
        "geometry_operations": stats.geometry_operations,
        "cache_hits": stats.cache_hits,
        "index_builds": stats.index_builds,
        "area_evaluation_seconds": stats.elapsed_seconds,
        "peak_python_bytes": peak_memory,
        "error": final.get("error", ""),
    }


def run_legacy_once(path: Path, cuts: int) -> dict[str, object]:
    """Executa a referência adaptada sem forçar métricas inexistentes nela."""
    started = perf_counter()
    tracemalloc.start()
    with contextlib.redirect_stdout(io.StringIO()):
        manager = StackedPolygonSlicerManager(str(path), "unused.geojson", True, 0, 0.01, 0, CUTMODE.Cuts.name, 1, cuts)
        events = [json.loads(event) for event in manager.run()]
    elapsed = perf_counter() - started
    _, peak_memory = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    final = events[-1] if events else {"success": False, "error": "O gerador legado não emitiu eventos."}
    result_geometry = shape(final["geojson"]["features"][0]["geometry"]) if final.get("geojson") else GeometryCollection()
    return {
        "elapsed_seconds": elapsed,
        "success": bool(final.get("success", False)),
        "parts": polygon_count(result_geometry),
        "topology_error": None,
        "area_evaluations": None,
        "geometry_operations": None,
        "cache_hits": None,
        "index_builds": None,
        "area_evaluation_seconds": None,
        "peak_python_bytes": peak_memory,
        "error": final.get("error", ""),
    }


def summarize(samples: list[dict[str, object]]) -> dict[str, object]:
    numeric = (
        "elapsed_seconds", "topology_error", "area_evaluations",
        "geometry_operations", "cache_hits", "index_builds", "area_evaluation_seconds", "peak_python_bytes",
    )
    summary: dict[str, object] = {
        "repetitions": len(samples),
        "successful_runs": sum(sample["success"] for sample in samples),
        "parts": [sample["parts"] for sample in samples],
        "errors": [sample["error"] for sample in samples if sample["error"]],
    }
    for field in numeric:
        values = [float(sample[field]) for sample in samples if sample[field] is not None]
        if not values:
            summary[field] = None
            continue
        summary[field] = {
            "mean": statistics.fmean(values),
            "stdev": statistics.stdev(values) if len(values) > 1 else 0.0,
            "min": min(values),
            "max": max(values),
        }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--cuts", type=int, default=12)
    parser.add_argument("--include-legacy", action="store_true", help="Inclui a referência adaptada legada, sem métricas internas.")
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "benchmarks" / "results" / "area-evaluators.json")
    args = parser.parse_args()
    if args.repetitions < 1 or args.cuts < 1:
        parser.error("--repetitions e --cuts devem ser positivos.")

    report: dict[str, object] = {
        "schema_version": 1,
        "environment": {
            "python": sys.version,
            "platform": platform.platform(),
            "geopandas": gpd.__version__,
            "shapely": shapely.__version__,
        },
        "repetitions": args.repetitions,
        "cuts": args.cuts,
        "strategies": ("split", "half_plane", "precomputed"),
        "cases": {},
    }
    with tempfile.TemporaryDirectory(prefix="polygon-slicer-benchmark-") as temporary:
        temporary_path = Path(temporary)
        for case_name in ("square", "concave_with_hole", "disconnected"):
            input_path = temporary_path / f"{case_name}.geojson"
            gpd.GeoDataFrame({"geometry": [benchmark_case(case_name)]}, crs="EPSG:3857").to_file(input_path, driver="GeoJSON")
            case_results: dict[str, object] = {}
            for strategy in report["strategies"]:
                samples = [run_once(input_path, strategy, args.cuts) for _ in range(args.repetitions)]
                case_results[strategy] = {"samples": samples, "summary": summarize(samples)}
            if args.include_legacy:
                samples = [run_legacy_once(input_path, args.cuts) for _ in range(args.repetitions)]
                case_results["legacy"] = {"samples": samples, "summary": summarize(samples)}
            report["cases"][case_name] = case_results

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Benchmark salvo em: {args.output}")


if __name__ == "__main__":
    main()
