"""L4 observations derived from drawing and spatial context."""

from .models import (
    BeamPlanObservation,
    ColumnPlanObservation,
    FoundationPlanObservation,
    NoteSheetObservation,
    PilePlanObservation,
    RiskListObservation,
    SheetObservation,
    SlabPlanObservation,
)

__all__ = [
    "BeamPlanObservation",
    "ColumnPlanObservation",
    "FoundationPlanObservation",
    "NoteSheetObservation",
    "PilePlanObservation",
    "RiskListObservation",
    "SheetObservation",
    "SlabPlanObservation",
    "build_spatial_observations",
    "build_spatial_semantic_layer",
]


def __getattr__(name: str):
    if name in {"build_spatial_observations", "build_spatial_semantic_layer"}:
        from .builder import build_spatial_observations, build_spatial_semantic_layer

        return {
            "build_spatial_observations": build_spatial_observations,
            "build_spatial_semantic_layer": build_spatial_semantic_layer,
        }[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
