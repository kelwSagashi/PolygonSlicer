"""Ferramentas para subdivisão de polígonos geoespaciais."""

from polygon_slicer.algorithms.rectangular.stacked import CUTMODE, StackedPolygonSlicer, StackedPolygonSlicerManager
from polygon_slicer.algorithms.rectangular.stacked_improved import (
    StackedPolygonSlicerManagerV2,
    StackedPolygonSlicerV2,
    SlicerEvent,
)

__all__ = [
    "CUTMODE",
    "StackedPolygonSlicer",
    "StackedPolygonSlicerManager",
    "StackedPolygonSlicerV2",
    "StackedPolygonSlicerManagerV2",
    "SlicerEvent",
]
