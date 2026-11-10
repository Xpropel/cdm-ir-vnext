"""图面分区叠层：只画提取器交给展示器的分区矩形。不写区名。"""

from __future__ import annotations

from typing import Any, Mapping

from matplotlib.lines import Line2D

from cdm_ir.preview.overlay import DEFAULT_PALETTE, OverlayItem, draw_overlay, items_from_preview_shapes
from cdm_ir.preview.style import PresenterStyle
from cdm_ir.spatial.sheet_regions import preview_geometry

EXTRACTOR_ID = "sheet_regions"
ROLE_LABELS = {
    "main": "主体",
    "table": "表格",
    "note": "说明",
    "title_block": "图签",
    "detail": "详图",
    "leftover": "轴外块",
    "text": "文字区",
    "legend": "图例",
    "region_fill": "分区",
}


def region_overlay_items(
    observation: Mapping[str, Any],
    *,
    sheet_context: Mapping[str, Any] | None = None,
    sheet: Mapping[str, Any] | None = None,
) -> tuple[list[OverlayItem], dict[str, int]]:
    del sheet_context
    shapes = preview_geometry(observation, sheet=sheet)
    items = items_from_preview_shapes(shapes, extractor_id=EXTRACTOR_ID)
    return items, {"regions": len(items)}


def draw_region_overlay(
    axis,
    observation: Mapping[str, Any],
    *,
    sheet_context: Mapping[str, Any] | None = None,
    sheet: Mapping[str, Any] | None = None,
    style: PresenterStyle | None = None,
) -> dict[str, int]:
    items, counts = region_overlay_items(
        observation, sheet_context=sheet_context, sheet=sheet
    )
    draw_overlay(axis, items, style or PresenterStyle())
    return counts


def legend_handles() -> list[Line2D]:
    handles = []
    for role in ("main", "table", "note", "title_block", "detail"):
        title = ROLE_LABELS[role]
        color = DEFAULT_PALETTE.color_for(EXTRACTOR_ID, role)
        if not color:
            continue
        handles.append(Line2D([0], [0], color=color, lw=2.4, label=title))
    return handles
