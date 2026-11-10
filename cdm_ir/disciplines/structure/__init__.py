"""结构专业入口。结施身份在 extractors/，旧路径由 observations 再导出。"""

from __future__ import annotations

from typing import Any

from cdm_ir.observations.annotation_analyzer import RULE_ID as ANNOTATION_RULE_ID
from cdm_ir.observations.line_kind import RULE_ID as LINE_KIND_RULE_ID
from cdm_ir.observations.paper_symbol import RULE_ID as PAPER_SYMBOL_RULE_ID
from cdm_ir.observations.symbol_variants import RULE_ID as LEGEND_RULE_ID

from cdm_ir.disciplines.structure.extractors import EXTRACTOR_IDS

DISCIPLINE_ID = "structure"
CODE_RULE_IDS = (
    "slab_identity",
    ANNOTATION_RULE_ID,
    LEGEND_RULE_ID,
    LINE_KIND_RULE_ID,
    PAPER_SYMBOL_RULE_ID,
    "beam_band",
    "wall_band",
)

__all__ = [
    "CODE_RULE_IDS",
    "DISCIPLINE_ID",
    "EXTRACTOR_IDS",
    "collect_candidate_groups",
    "collect_candidates",
    "identify_slabs",
    "identify_wall_bands",
]


def __getattr__(name: str) -> Any:
    if name == "identify_slabs":
        from cdm_ir.disciplines.structure.extractors.slab import identify_slabs as value
    elif name == "identify_wall_bands":
        from cdm_ir.disciplines.structure.extractors.wall_band import (
            identify_wall_bands as value,
        )
    elif name in {"collect_candidate_groups", "collect_candidates"}:
        from .candidates import collect_candidate_groups, collect_candidates

        value = (
            collect_candidate_groups
            if name == "collect_candidate_groups"
            else collect_candidates
        )
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return value
