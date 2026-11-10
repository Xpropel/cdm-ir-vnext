"""纸面符号尺寸（国标图面语法，不是模型毫米门槛）。

轴号泡与索引圈直径约 8–10 mm，钢筋编号圈约 5–6 mm，详图符号约 14 mm。
这些是图纸毫米，须先除以比例。同径圆靠“是否在轴线延长线上”分轴号泡和索引圈。

本函数是分类器：命中加分，未命中降级。禁止只靠直径给圆贴身份。
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from cdm_ir.primitives.coords import paper_diameter_mm

RULE_ID = "paper_symbol"

ROLE_REBAR_TAG = "rebar_tag"
ROLE_AXIS_BUBBLE = "axis_bubble"
ROLE_INDEX_CIRCLE = "index_circle"
ROLE_DETAIL_SYMBOL = "detail_symbol"
ROLE_UNKNOWN = "unknown"

# 圈内索引号：图号/详图号，不是就近文字。
INDEX_TOKEN_RE = re.compile(r"^[0-9A-Za-z/\-]{1,8}$")
SAME_AS_MARKERS = ("余同",)


def paper_circle_role(
    paper_diameter_mm: float,
    *,
    on_axis_extension: bool,
) -> str:
    """按纸面直径和是否在轴端延长线上，给出圆的候选角色。"""

    diameter = float(paper_diameter_mm)
    if 4.5 <= diameter <= 6.5:
        return ROLE_REBAR_TAG
    if 7.0 <= diameter <= 11.0:
        return ROLE_AXIS_BUBBLE if on_axis_extension else ROLE_INDEX_CIRCLE
    if 12.5 <= diameter <= 15.5:
        return ROLE_DETAIL_SYMBOL
    return ROLE_UNKNOWN


def confirmed_index_circle(
    paper_diameter_mm: float,
    *,
    on_axis_extension: bool,
    interior_texts: Sequence[str],
) -> bool:
    """索引圈：同径但不在轴端，且圆内有索引号。禁止只靠直径。"""

    if on_axis_extension:
        return False
    if paper_circle_role(paper_diameter_mm, on_axis_extension=False) != ROLE_INDEX_CIRCLE:
        return False
    return any(INDEX_TOKEN_RE.fullmatch(str(text).strip()) for text in interior_texts)


__all__ = [
    "INDEX_TOKEN_RE",
    "ROLE_AXIS_BUBBLE",
    "ROLE_DETAIL_SYMBOL",
    "ROLE_INDEX_CIRCLE",
    "ROLE_REBAR_TAG",
    "ROLE_UNKNOWN",
    "RULE_ID",
    "SAME_AS_MARKERS",
    "confirmed_index_circle",
    "paper_circle_role",
    "paper_diameter_mm",
]
