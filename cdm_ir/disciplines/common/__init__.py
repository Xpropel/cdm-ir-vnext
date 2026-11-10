"""五专业共用工具：CAD-IR 视图 + 图线/纸面符号。图层名和颜色仍是编码，不是身份。"""

from cdm_ir.disciplines.common.cad_ir_view import (
    iter_views,
    leaders_from_texts,
    load_cad_ir,
    supplement_occurrence_bboxes,
    parallel_pairs,
    quarter_swings_from_rays,
    try_load_bundle,
    view_arcs,
    view_paths,
    view_texts,
    window_leaves_in_bands,
)
from cdm_ir.primitives.annotation_analyzer import RULE_ID as ANNOTATION_RULE_ID
from cdm_ir.primitives.annotation_analyzer import resolve_polarity
from cdm_ir.primitives.line_kind import (
    KIND_CENTER,
    KIND_DASHED,
    KIND_PHANTOM,
    KIND_SOLID,
)
from cdm_ir.primitives.line_kind import RULE_ID as LINE_KIND_RULE_ID
from cdm_ir.primitives.line_kind import line_kind
from cdm_ir.primitives.paper_symbol import RULE_ID as PAPER_SYMBOL_RULE_ID
from cdm_ir.primitives.paper_symbol import paper_circle_role, paper_diameter_mm

__all__ = [
    "ANNOTATION_RULE_ID",
    "KIND_CENTER",
    "KIND_DASHED",
    "KIND_PHANTOM",
    "KIND_SOLID",
    "LINE_KIND_RULE_ID",
    "PAPER_SYMBOL_RULE_ID",
    "iter_views",
    "leaders_from_texts",
    "line_kind",
    "load_cad_ir",
    "supplement_occurrence_bboxes",
    "paper_circle_role",
    "paper_diameter_mm",
    "parallel_pairs",
    "quarter_swings_from_rays",
    "resolve_polarity",
    "try_load_bundle",
    "view_arcs",
    "view_paths",
    "view_texts",
    "window_leaves_in_bands",
]
