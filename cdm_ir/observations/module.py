"""L3/L4 observation-channel operations this package owns."""

from .block_identity import run_project_block_census
from .builder import build_spatial_observations, build_spatial_semantic_layer
from .candidates import build_candidate_groups
from .labels import disambiguate_label_assignments
from .storey_heights import collect_storey_height_schedule
from cdm_ir.extractors.common.level_elevation import resolve_level_elevations
from cdm_ir.extractors.common.index_bubble import identify_index_bubbles

OPERATIONS = {
    "L3_L4_spatial_observations": build_spatial_semantic_layer,
    "candidates": build_candidate_groups,
    "labels": disambiguate_label_assignments,
    "storey_heights": collect_storey_height_schedule,
    "storey_height": collect_storey_height_schedule,
    "level_elevation": resolve_level_elevations,
    "index_bubble": identify_index_bubbles,
    "block_census": run_project_block_census,
}

__all__ = [
    "OPERATIONS",
    "build_spatial_observations",
    "build_spatial_semantic_layer",
]
