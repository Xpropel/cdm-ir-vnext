"""提取器叠层适配：观察 → 统一 overlay primitives。"""

from cdm_ir.preview.overlays.annotation import (
    annotation_overlay_items,
    draw_annotation_overlay,
    legend_handles as annotation_legend_handles,
)
from cdm_ir.preview.overlays.axis import (
    axis_overlay_items,
    draw_axis_overlay,
    legend_handles as axis_legend_handles,
)
from cdm_ir.preview.overlays.candidates import (
    candidate_overlay_adapter,
    candidate_overlay_items,
    draw_candidate_overlay,
    legend_handles as candidate_legend_handles,
)
from cdm_ir.preview.overlays.identity import (
    area_note_overlay_items,
    beam_overlay_items,
    column_overlay_items,
    door_overlay_items,
    door_window_schedule_overlay_items,
    index_bubble_overlay_items,
    opening_symbol_overlay_items,
    slab_overlay_items,
    wall_band_overlay_items,
    wall_leaf_overlay_items,
    window_overlay_items,
)
from cdm_ir.preview.overlays.mep import (
    circuit_symbol_overlay_items,
    duct_run_overlay_items,
    pipe_run_overlay_items,
)
from cdm_ir.preview.overlays.dimension import (
    dim_line_segment,
    dimension_overlay_items,
    draw_dimension_overlay,
    legend_handles as dimension_legend_handles,
    plan_bbox,
)
from cdm_ir.preview.overlays.regions import (
    draw_region_overlay,
    legend_handles as region_legend_handles,
    region_overlay_items,
)
from cdm_ir.preview.overlays.table import (
    draw_table_overlay,
    legend_handles as table_legend_handles,
    table_overlay_items,
)
from cdm_ir.extractors.manifests import EXTRACTOR_OVERLAY_ROLES, IDENTITY_OVERLAY_IDS

OVERLAY_ADAPTERS = {
    "dimension_extractor": dimension_overlay_items,
    "region_extractor": region_overlay_items,
    "annotation_extractor": annotation_overlay_items,
    "axis_extractor": axis_overlay_items,
    "table_extractor": table_overlay_items,
    "candidates": candidate_overlay_items,
    "beam_extractor": beam_overlay_items,
    "slab_extractor": slab_overlay_items,
    "column_extractor": column_overlay_items,
    "structure_wall_band_extractor": wall_band_overlay_items,
    "door_extractor": door_overlay_items,
    "window_extractor": window_overlay_items,
    "opening_symbol_extractor": opening_symbol_overlay_items,
    "wall_leaf_extractor": wall_leaf_overlay_items,
    "area_note_extractor": area_note_overlay_items,
    "door_window_schedule_extractor": door_window_schedule_overlay_items,
    "index_bubble": index_bubble_overlay_items,
    "electrical_circuit_symbol": circuit_symbol_overlay_items,
    "hvac_duct_run": duct_run_overlay_items,
    "plumbing_pipe_run": pipe_run_overlay_items,
}

for _extractor_id in IDENTITY_OVERLAY_IDS:
    if _extractor_id not in OVERLAY_ADAPTERS:
        OVERLAY_ADAPTERS[_extractor_id] = candidate_overlay_adapter(
            _extractor_id, EXTRACTOR_OVERLAY_ROLES.get(_extractor_id)
        )

__all__ = [
    "OVERLAY_ADAPTERS",
    "annotation_legend_handles",
    "annotation_overlay_items",
    "area_note_overlay_items",
    "axis_legend_handles",
    "axis_overlay_items",
    "beam_overlay_items",
    "candidate_legend_handles",
    "candidate_overlay_adapter",
    "candidate_overlay_items",
    "column_overlay_items",
    "door_overlay_items",
    "door_window_schedule_overlay_items",
    "index_bubble_overlay_items",
    "opening_symbol_overlay_items",
    "slab_overlay_items",
    "wall_band_overlay_items",
    "wall_leaf_overlay_items",
    "window_overlay_items",
    "dim_line_segment",
    "dimension_legend_handles",
    "dimension_overlay_items",
    "draw_annotation_overlay",
    "draw_axis_overlay",
    "draw_candidate_overlay",
    "draw_dimension_overlay",
    "draw_region_overlay",
    "draw_table_overlay",
    "plan_bbox",
    "region_legend_handles",
    "region_overlay_items",
    "table_legend_handles",
    "table_overlay_items",
]
