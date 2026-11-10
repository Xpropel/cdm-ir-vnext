"""五专业入口：建筑 / 结构 / 电气 / 暖通 / 给排水。

共享层（L0–L2、轴网、图线语法）不分专业。
L3 起按专业进不同观察模块。机电三专业先冻住，管线只跑建筑 / 结构。
现有结施通道收成 structure，默认仍只跑它。
"""

from .registry import (
    ACTIVE_DISCIPLINES,
    ALL_DISCIPLINES,
    DEFAULT_DISCIPLINES,
    FROZEN_DISCIPLINES,
    DisciplineSpec,
    active_disciplines,
    classify_artifact,
    classify_sheet,
    classify_text,
    collect_candidates,
    get_discipline,
    is_frozen_discipline,
    normalize_disciplines,
    specs,
)

__all__ = [
    "ACTIVE_DISCIPLINES",
    "ALL_DISCIPLINES",
    "DEFAULT_DISCIPLINES",
    "FROZEN_DISCIPLINES",
    "DisciplineSpec",
    "active_disciplines",
    "classify_artifact",
    "classify_sheet",
    "classify_text",
    "collect_candidates",
    "get_discipline",
    "is_frozen_discipline",
    "normalize_disciplines",
    "specs",
]
