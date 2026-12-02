"""Execução reproduzível de experimentos para avaliação do Polygon Slicer.

O módulo não depende de Tkinter: a interface apenas o aciona em uma thread de
trabalho. Assim, as medições excluem importação, renderização e interação da UI.
"""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
from time import perf_counter
from typing import Callable, Sequence

import geopandas as gpd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from polygon_slicer.algorithms.rectangular.stacked import CUTMODE
from polygon_slicer.algorithms.rectangular.stacked_improved import (
    CRSPolicy,
    AreaStrategy,
    StackedPolygonSlicerManagerV2,
    evaluate_orientation_quality,
)


ProgressCallback = Callable[[int, int, str], None]


@dataclass(frozen=True)
class ExperimentConfig:
    input_path: str
    output_directory: str
    cuts: tuple[int, ...] = (10, 50, 100)
    repetitions: int = 5
    absorb_flag: bool = True
    direction: int = 0
    tolerance: float = 0.01
    offset: float = 0.0
    scale_of: float = 1.0
    angle: float = 0.0
    area_strategy: AreaStrategy = "split"
    crs_policy: CRSPolicy = "auto_utm"
    orientation_strategy: str = "manual"
    orientation_step: float = 10.0
    require_connected: bool = False
    write_freeze: bool = True


@dataclass(frozen=True)
class ExperimentArtifacts:
    output_directory: Path
    runs_csv: Path
    summary_csv: Path
    metadata_json: Path
    characteristics_csv: Path
    report_markdown: Path
    input_figure: Path
    area_figure: Path
    time_figure: Path
    result_figures: tuple[Path, ...]


def _polygon_members(geometry: BaseGeometry):
    if isinstance(geometry, Polygon):
        yield geometry
    elif isinstance(geometry, (MultiPolygon, GeometryCollection)):
        for member in geometry.geoms:
            yield from _polygon_members(member)


def _geometry_characteristics(gdf: gpd.GeoDataFrame) -> dict[str, object]:
    polygons = [polygon for geometry in gdf.geometry if geometry is not None for polygon in _polygon_members(geometry)]
    geometry = unary_union(polygons) if polygons else GeometryCollection()
    vertices = sum(len(polygon.exterior.coords) - 1 + sum(len(ring.coords) - 1 for ring in polygon.interiors) for polygon in polygons)
    return {
        "features": len(gdf),
        "components": len(polygons),
        "holes": sum(len(polygon.interiors) for polygon in polygons),
        "vertices": vertices,
        "area_m2": geometry.area,
        "area_ha": geometry.area / 10_000,
        "crs": str(gdf.crs),
    }


def _versions() -> dict[str, str]:
    packages = ("geopandas", "shapely", "pyproj", "fiona", "matplotlib", "numpy", "scipy")
    values = {"python": sys.version, "platform": platform.platform(), "architecture": platform.machine()}
    for package in packages:
        try:
            values[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            values[package] = "not-installed"
    return values


def _hardware() -> dict[str, object]:
    values: dict[str, object] = {
        "processor": platform.processor() or platform.machine(),
        "logical_processors": os.cpu_count(),
        "operating_system": platform.platform(),
    }
    if os.name == "nt":
        try:
            command = (
                "Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors | ConvertTo-Json -Compress; "
                "Get-CimInstance Win32_ComputerSystem | Select-Object TotalPhysicalMemory | ConvertTo-Json -Compress"
            )
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True, timeout=15, check=False
            )
            records = [line for line in result.stdout.splitlines() if line.strip()]
            if len(records) >= 2:
                values["windows_processor"] = json.loads(records[0])
                memory = json.loads(records[1])
                values["memory_bytes"] = memory.get("TotalPhysicalMemory")
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            values["hardware_collection"] = "unavailable"
    return values


def _source_hash() -> str:
    source = Path(__file__).parent / "algorithms" / "rectangular" / "stacked_improved.py"
    return hashlib.sha256(source.read_bytes()).hexdigest()


def _write_csv(path: Path, rows: Sequence[dict[str, object]]) -> None:
    fields = sorted({field for row in rows for field in row})
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _save_figure(figure: Figure, destination: Path) -> None:
    canvas = FigureCanvasAgg(figure)
    canvas.draw()
    canvas.print_png(str(destination))


def _plot_input(gdf: gpd.GeoDataFrame, destination: Path, title: str) -> None:
    figure = Figure(figsize=(8, 5), dpi=160)
    axis = figure.add_subplot(111)
    gdf.plot(ax=axis, facecolor="#93c5fd", edgecolor="#1d4ed8", alpha=.45, linewidth=1.1)
    axis.set_title(title, fontweight="bold")
    axis.set_aspect("equal", adjustable="datalim")
    axis.grid(alpha=.2)
    figure.tight_layout()
    _save_figure(figure, destination)


def _plot_result(geojson: dict, crs, destination: Path, title: str) -> None:
    figure = Figure(figsize=(8, 5), dpi=160)
    axis = figure.add_subplot(111)
    frame = gpd.GeoDataFrame.from_features(geojson.get("features", []), crs=crs)
    if not frame.empty:
        # O resultado consolidado pode conter um único MultiPolygon. Explodir
        # seus membros antes de colorir garante uma cor por subdivisão, e não
        # uma única cor para toda a feição consolidada.
        frame = frame.explode(index_parts=False, ignore_index=True).copy()
        frame["_part_id"] = range(len(frame))
        frame.plot(ax=axis, column="_part_id", cmap="turbo", edgecolor="#1f2937", linewidth=.7, alpha=.88)
    axis.set_title(title, fontweight="bold")
    axis.set_aspect("equal", adjustable="datalim")
    axis.grid(alpha=.2)
    figure.tight_layout()
    _save_figure(figure, destination)


def _plot_summary(summary: Sequence[dict[str, object]], destination: Path, *, metric: str, title: str, ylabel: str) -> None:
    figure = Figure(figsize=(7, 4.5), dpi=160)
    axis = figure.add_subplot(111)
    cuts = [int(row["cuts_requested"]) for row in summary]
    values = [float(row[metric]) for row in summary]
    axis.plot(cuts, values, marker="o", linewidth=2, color="#2563eb")
    axis.set_title(title, fontweight="bold")
    axis.set_xlabel("Parcelas solicitadas")
    axis.set_ylabel(ylabel)
    axis.grid(alpha=.25)
    figure.tight_layout()
    _save_figure(figure, destination)


def _median(rows: Sequence[dict[str, object]], field: str) -> float:
    values = [float(row[field]) for row in rows if row.get(field) is not None]
    return statistics.median(values) if values else float("nan")


def _write_tcc_report(
    destination: Path,
    *,
    stem: str,
    characteristics: dict[str, object],
    metadata: dict[str, object],
    summary: Sequence[dict[str, object]],
) -> None:
    table = "\n".join(
        "| {cuts} | {runs}/{repetitions} | {time:.6f} | {area:.6f} | {symmetry:.6f} |".format(
            cuts=row["cuts_requested"], runs=row["successful_runs"], repetitions=row["repetitions"],
            time=float(row["median_algorithm_seconds"]), area=float(row["median_mean_relative_area_error_pct"]),
            symmetry=float(row["median_symmetric_difference_pct"]),
        )
        for row in summary
    )
    environment = metadata["environment"]
    content = f"""# Relatório de apoio ao TCC — {stem}

## Ambiente e procedimento

O experimento foi executado com Python {environment['python'].split()[0]}, Shapely {environment['shapely']}, GeoPandas {environment['geopandas']} e PyProj {environment['pyproj']}. O sistema identificado foi {environment['platform']}. O arquivo completo de dependências está em `requirements-experimento.txt`.

Cada cenário foi executado {metadata['configuration']['repetitions']} vezes. `algorithm_seconds` mede exclusivamente `manager.run()`: leitura da camada, renderização e exportação foram excluídas. A medida principal de tempo é a mediana.

## Geometria de entrada

| ID | Componentes | Buracos | Vértices | Área (ha) | CRS |
| -- | --: | --: | --: | --: | -- |
| {stem} | {characteristics['components']} | {characteristics['holes']} | {characteristics['vertices']} | {float(characteristics['area_ha']):.6f} | {characteristics['crs']} |

## Métricas

- Erro relativo por parcela: $E_i = |A_i-A_{{alvo}}|/A_{{alvo}} \times 100$.
- Integridade: diferença simétrica normalizada entre a entrada e a união das parcelas.
- Sobreposição, validade, conectividade e quantidade de parcelas são registrados em `execucoes.csv`.
- Tempo: mediana de `algorithm_seconds` por cenário.

## Resumo das execuções

| Parcelas solicitadas | Execuções bem-sucedidas | Tempo mediano (s) | Erro médio de área (%) | Diferença simétrica (%) |
| --: | --: | --: | --: | --: |
{table}

## Figuras exportadas

- `geometria_entrada.png`: figura da entrada para caracterização do cenário;
- `subdivisao_n*.png`: mapas das subdivisões representativas;
- `metricas_area.png` e `tempo_execucao.png`: gráficos para apresentação e discussão dos resultados.

Use este arquivo como apoio: revise o texto e não afirme conclusões que não estejam sustentadas pelos CSVs exportados.
"""
    destination.write_text(content, encoding="utf-8")


def run_experiment(config: ExperimentConfig, progress: ProgressCallback | None = None) -> ExperimentArtifacts:
    """Executa cenários, mede o núcleo e exporta artefatos acadêmicos.

    ``algorithm_seconds`` começa imediatamente antes de ``manager.run()``;
    portanto não inclui leitura do arquivo, renderização das figuras nem escrita
    dos resultados. Essas escolhas também ficam registradas no JSON final.
    """
    if config.repetitions < 1 or not config.cuts or any(cut < 1 for cut in config.cuts):
        raise ValueError("Informe ao menos uma quantidade positiva de parcelas e uma repetição positiva.")
    output = Path(config.output_directory)
    output.mkdir(parents=True, exist_ok=True)
    results_dir = output / "resultados_geojson"
    results_dir.mkdir(exist_ok=True)

    source = gpd.read_file(config.input_path)
    if source.empty or source.crs is None:
        raise ValueError("A geometria de teste precisa conter feições e CRS definido.")
    metric_source = source.to_crs(source.estimate_utm_crs()) if source.crs.is_geographic else source
    characteristics = _geometry_characteristics(metric_source)
    stem = Path(config.input_path).stem
    input_figure = output / "geometria_entrada.png"
    _plot_input(source, input_figure, f"Geometria de entrada — {stem}")

    total = len(config.cuts) * config.repetitions
    completed = 0
    run_rows: list[dict[str, object]] = []
    result_figures: list[Path] = []
    first_results: dict[int, dict] = {}
    for cuts in config.cuts:
        for repetition in range(1, config.repetitions + 1):
            manager = StackedPolygonSlicerManagerV2(
                config.input_path, "", config.absorb_flag, config.direction, config.tolerance, config.offset,
                CUTMODE.Cuts.name, 1.0, cuts, config.scale_of, config.angle,
                area_strategy=config.area_strategy, crs_policy=config.crs_policy,
                orientation_strategy=config.orientation_strategy, orientation_step=config.orientation_step,
                require_connected=config.require_connected, accumulate_results=True,
            )
            started = perf_counter()
            events = [json.loads(event) for event in manager.run()]
            algorithm_seconds = perf_counter() - started
            final = events[-1] if events else {"success": False, "error": "Sem evento final."}
            validation = manager.validation
            target = validation.target_area or (characteristics["area_m2"] / cuts)
            areas = [geometry.area for geometry in manager.geometries if not geometry.is_empty]
            relative_errors = [abs(area - target) / target * 100 for area in areas] if target > 0 else []
            shape_quality = evaluate_orientation_quality(manager.geometries, target, (0.0, 1.0, 0.0)) if areas else None
            result_name = f"{stem}_n{cuts:03d}_r{repetition}.geojson"
            result_path = results_dir / result_name
            result_path.write_text(json.dumps(final.get("geojson", {}), ensure_ascii=False, indent=2), encoding="utf-8")
            if final.get("success") and cuts not in first_results:
                first_results[cuts] = final.get("geojson", {})
            row = {
                "scenario_id": f"{stem}-N{cuts:03d}-R{repetition}",
                "geometry_id": stem,
                "cuts_requested": cuts,
                "repetition": repetition,
                "cuts_produced": validation.part_count,
                "target_area_m2": target,
                "mean_relative_area_error_pct": statistics.fmean(relative_errors) if relative_errors else None,
                "max_relative_area_error_pct": max(relative_errors, default=None),
                "symmetric_difference_pct": validation.symmetric_difference_area / characteristics["area_m2"] * 100,
                "overlap_pct": validation.overlap_area / characteristics["area_m2"] * 100,
                "invalid_parts": validation.invalid_parts,
                "disconnected_parts": validation.disconnected_parts,
                "shape_irregularity": shape_quality.shape_irregularity if shape_quality else None,
                "fragmentation": shape_quality.fragmentation if shape_quality else None,
                "algorithm_seconds": algorithm_seconds,
                "success": bool(final.get("success", False)),
                "area_strategy": config.area_strategy,
                "direction_used": manager.direction,
                "angle_used_degrees": manager.angle,
                "orientation_strategy": config.orientation_strategy,
                "tolerance_m2": config.tolerance,
                "relative_area_tolerance": manager.relative_area_tolerance,
                "require_connected": config.require_connected,
                "absorb_remainder": config.absorb_flag,
                "error": final.get("error", ""),
                "result_file": str(result_path.name),
            }
            run_rows.append(row)
            completed += 1
            if progress:
                progress(completed, total, f"Cenário N={cuts}, repetição {repetition}/{config.repetitions}")

    summary_rows: list[dict[str, object]] = []
    for cuts in config.cuts:
        rows = [row for row in run_rows if row["cuts_requested"] == cuts]
        summary_rows.append({
            "geometry_id": stem,
            "cuts_requested": cuts,
            "repetitions": len(rows),
            "successful_runs": sum(bool(row["success"]) for row in rows),
            "median_algorithm_seconds": _median(rows, "algorithm_seconds"),
            "minimum_algorithm_seconds": min(float(row["algorithm_seconds"]) for row in rows),
            "maximum_algorithm_seconds": max(float(row["algorithm_seconds"]) for row in rows),
            "median_mean_relative_area_error_pct": _median(rows, "mean_relative_area_error_pct"),
            "median_max_relative_area_error_pct": _median(rows, "max_relative_area_error_pct"),
            "median_symmetric_difference_pct": _median(rows, "symmetric_difference_pct"),
            "median_overlap_pct": _median(rows, "overlap_pct"),
            "median_invalid_parts": _median(rows, "invalid_parts"),
            "median_disconnected_parts": _median(rows, "disconnected_parts"),
        })

    runs_csv = output / "execucoes.csv"
    summary_csv = output / "resumo.csv"
    characteristics_csv = output / "caracteristicas_geometria.csv"
    _write_csv(runs_csv, run_rows)
    _write_csv(summary_csv, summary_rows)
    _write_csv(characteristics_csv, [{"geometry_id": stem, **characteristics, "cuts_requested": ", ".join(map(str, config.cuts))}])
    area_figure = output / "metricas_area.png"
    time_figure = output / "tempo_execucao.png"
    _plot_summary(summary_rows, area_figure, metric="median_mean_relative_area_error_pct", title="Erro relativo médio de área", ylabel="Erro (%)")
    _plot_summary(summary_rows, time_figure, metric="median_algorithm_seconds", title="Tempo mediano do algoritmo", ylabel="Tempo (s)")
    for cuts, geojson in first_results.items():
        destination = output / f"subdivisao_n{cuts:03d}.png"
        _plot_result(geojson, source.crs, destination, f"Subdivisão — {cuts} parcelas solicitadas")
        result_figures.append(destination)

    metadata = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "measurement_scope": "algorithm_seconds mede somente manager.run(); importação, renderização e exportação foram excluídas.",
        "code_sha256": _source_hash(),
        "configuration": asdict(config),
        "geometry": characteristics,
        "environment": _versions(),
        "hardware": _hardware(),
        "artifacts": {
            "runs_csv": runs_csv.name,
            "summary_csv": summary_csv.name,
            "input_figure": input_figure.name,
            "area_figure": area_figure.name,
            "time_figure": time_figure.name,
            "result_figures": [path.name for path in result_figures],
        },
    }
    metadata_json = output / "metadados_experimento.json"
    metadata_json.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    if config.write_freeze:
        try:
            freeze = subprocess.run(
                [sys.executable, "-m", "pip", "freeze"], capture_output=True, text=True, timeout=30, check=False
            )
            (output / "requirements-experimento.txt").write_text(freeze.stdout, encoding="utf-8")
        except (OSError, subprocess.SubprocessError):
            (output / "requirements-experimento.txt").write_text("Não foi possível coletar pip freeze.\n", encoding="utf-8")
    report_markdown = output / "relatorio_tcc.md"
    _write_tcc_report(report_markdown, stem=stem, characteristics=characteristics, metadata=metadata, summary=summary_rows)

    return ExperimentArtifacts(
        output, runs_csv, summary_csv, metadata_json, characteristics_csv, report_markdown,
        input_figure, area_figure, time_figure, tuple(result_figures),
    )
