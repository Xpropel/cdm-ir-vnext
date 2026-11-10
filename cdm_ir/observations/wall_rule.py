"""结构墙厚带（再导出）。实现已迁 ``disciplines.structure.extractors.wall_band``。"""

from cdm_ir.disciplines.structure.extractors.wall_band import (  # noqa: F401
    MAX_THICKNESS,
    MIN_LENGTH,
    MIN_LENGTH_RATIO,
    MIN_THICKNESS,
    PLAN_VIEW_TYPES,
    RULE_ID,
    WallBand,
    identify_wall_bands,
)

__all__ = [
    "MAX_THICKNESS",
    "MIN_LENGTH",
    "MIN_LENGTH_RATIO",
    "MIN_THICKNESS",
    "PLAN_VIEW_TYPES",
    "RULE_ID",
    "WallBand",
    "identify_wall_bands",
]
