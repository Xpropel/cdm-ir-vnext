"""门窗立面样式：A1 题写位 + B1 包络 + B2 附属。不进默认管线。"""

from cdm_ir.disciplines.architecture.opening_style.axis_elevation import (
    binding_lookup,
    collect_axis_elevation_sills,
)
from cdm_ir.disciplines.architecture.opening_style.envelope import (
    attach_construction_parts,
    envelope_from_frame,
)
from cdm_ir.disciplines.architecture.opening_style.identity import (
    Binding,
    ClosedFrame,
    TypeMarkTitle,
    bind_titles_to_frames,
    closed_frames_from_polylines,
    type_mark_titles,
)
from cdm_ir.disciplines.architecture.opening_style.instantiate import (
    instantiate_by_type_mark,
)

__all__ = [
    "Binding",
    "ClosedFrame",
    "TypeMarkTitle",
    "attach_construction_parts",
    "bind_titles_to_frames",
    "binding_lookup",
    "closed_frames_from_polylines",
    "collect_axis_elevation_sills",
    "envelope_from_frame",
    "instantiate_by_type_mark",
    "type_mark_titles",
]
