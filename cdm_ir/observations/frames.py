"""梁/板构件候选配方（再导出）。

实现已迁 ``disciplines.structure.extractors.beam``；板身份见
``disciplines.structure.extractors.slab``。指示路径原语仍由 beam 再导出
``cdm_ir.primitives.leaders``，本文件保持旧 import 路径。
"""

from cdm_ir.disciplines.structure.extractors.beam import *  # noqa: F401,F403
from cdm_ir.disciplines.structure.extractors.slab import (
    SlabIdentity,
    axis_bay,
    closed_quad_around_point,
    identify_slabs,
    mark_is_centered,
    outline_segments,
    stroke_kind,
)

is_dashed_style = stroke_kind
outline_segments_from_lines = outline_segments
mark_is_centered_in_cell = mark_is_centered
bind_slab_marks_to_outline_quads = identify_slabs
grid_bay_for_cell = axis_bay
SlabMarkBinding = SlabIdentity
