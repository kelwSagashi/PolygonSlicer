"""Algoritmos de fatiamento retangular."""

from polygon_slicer.algorithms.rectangular.stacked import CUTMODE, StackedPolygonSlicer, StackedPolygonSlicerManager
from polygon_slicer.algorithms.rectangular.stacked_improved import (
    ImprovedStackedPolygonSlicer,
    ImprovedStackedPolygonSlicerManager,
    SlicerEvent,
    StackedPolygonSlicerManagerV2,
    StackedPolygonSlicerV2,
)

__all__ = [
    "CUTMODE",
    "StackedPolygonSlicer",
    "StackedPolygonSlicerManager",
    "StackedPolygonSlicerV2",
    "StackedPolygonSlicerManagerV2",
    "ImprovedStackedPolygonSlicer",
    "ImprovedStackedPolygonSlicerManager",
    "SlicerEvent",
]
