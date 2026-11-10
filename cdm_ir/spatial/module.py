"""Geometry-channel extractor operations this package owns."""

from .annotation_extractor import (
    load_annotation_observations,
    run_project_annotation_extraction,
)
from .axis_extractor import load_axis_observations, run_project_axis_extraction
from .dimension_extractor import (
    load_dimension_observations,
    run_project_dimension_extraction,
)
from .grids import build_grid_graph
from .line_buckets import run_project_line_buckets
from .sheet_regions import run_project_sheet_regions
from .table_extractor import load_table_observations, run_project_table_extraction

OPERATIONS = {
    "axis_extractor": run_project_axis_extraction,
    "table_extractor": run_project_table_extraction,
    "annotation_extractor": run_project_annotation_extraction,
    "dimension_extractor": run_project_dimension_extraction,
    "sheet_regions": run_project_sheet_regions,
    "line_buckets": run_project_line_buckets,
    "grid_assembler": build_grid_graph,
}

__all__ = [
    "OPERATIONS",
    "build_grid_graph",
    "load_annotation_observations",
    "load_axis_observations",
    "load_dimension_observations",
    "load_table_observations",
    "run_project_annotation_extraction",
    "run_project_axis_extraction",
    "run_project_dimension_extraction",
    "run_project_line_buckets",
    "run_project_sheet_regions",
    "run_project_table_extraction",
]
