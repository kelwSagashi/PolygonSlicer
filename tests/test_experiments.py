import csv
import json

import geopandas as gpd
from shapely.geometry import Polygon

from polygon_slicer.experiments import ExperimentConfig, run_experiment


def test_experiment_exports_reproducible_metrics_results_and_figures(tmp_path):
    input_path = tmp_path / "reference.geojson"
    output_directory = tmp_path / "evaluation"
    gpd.GeoDataFrame(
        {"geometry": [Polygon([(0, 0), (120, 0), (120, 80), (0, 80)])]}, crs="EPSG:3857"
    ).to_file(input_path, driver="GeoJSON")

    artifacts = run_experiment(
        ExperimentConfig(
            input_path=str(input_path), output_directory=str(output_directory), cuts=(2, 3), repetitions=2, write_freeze=False
        )
    )

    for path in (
        artifacts.runs_csv,
        artifacts.summary_csv,
        artifacts.metadata_json,
        artifacts.characteristics_csv,
        artifacts.report_markdown,
        artifacts.input_figure,
        artifacts.area_figure,
        artifacts.time_figure,
    ):
        assert path.is_file()
        assert path.stat().st_size > 0
    assert len(artifacts.result_figures) == 2
    assert all(path.is_file() for path in artifacts.result_figures)

    with artifacts.runs_csv.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 4
    assert {row["cuts_requested"] for row in rows} == {"2", "3"}
    assert all(row["algorithm_seconds"] for row in rows)
    assert all(row["success"] == "True" for row in rows)

    metadata = json.loads(artifacts.metadata_json.read_text(encoding="utf-8"))
    assert metadata["measurement_scope"].startswith("algorithm_seconds")
    assert metadata["geometry"]["vertices"] == 4
    assert metadata["configuration"]["repetitions"] == 2
    assert "Erro relativo por parcela" in artifacts.report_markdown.read_text(encoding="utf-8")
