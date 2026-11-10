"""表格叠层：只画产物已证明的表矩形和单元格 bbox 格子。禁止就近文字、不猜空格。"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from matplotlib.lines import Line2D

from cdm_ir.evidence.compat import canonical_bbox
from cdm_ir.preview.overlay import DEFAULT_PALETTE, OverlayItem, draw_overlay
from cdm_ir.preview.style import PresenterStyle
from cdm_ir.primitives.coords import sheet_box_to_world
from cdm_ir.spatial.axis_geometry import bbox as as_bbox

EXTRACTOR_ID = "table_extractor"
ROLE_LABELS = {
    "table": "格子表",
    "notes": "附注栏",
}


def table_overlay_items(
    observation: Mapping[str, Any],
    *,
    sheet_context: Mapping[str, Any] | None = None,
    sheet: Mapping[str, Any] | None = None,
) -> tuple[list[OverlayItem], dict[str, int]]:
    """Proven table/notes rect plus cell-bbox grid edges already in the artifact."""

    del sheet_context
    frame, paper = _frame_and_paper(observation, sheet)
    items: list[OverlayItem] = []
    tables = 0
    notes = 0
    cells = 0
    for table in observation.get("tables") or ():
        if not isinstance(table, Mapping):
            continue
        box = _table_world_box(table, frame, paper)
        if box is None:
            continue
        role = _table_role(table)
        color = DEFAULT_PALETTE.color_for(EXTRACTOR_ID, role) or DEFAULT_PALETTE.color_for(
            EXTRACTOR_ID
        )
        items.append(
            OverlayItem(
                kind="rect",
                bbox=box,
                color=color,
                linewidth=1.45,
                zorder=7,
                fill_alpha=0.14,
                extractor_id=EXTRACTOR_ID,
                role=role,
            )
        )
        if role == "notes":
            notes += 1
        else:
            tables += 1
        for cell in table.get("cells") or ():
            grid = _cell_grid_item(cell, frame, paper, role, color)
            if grid is None:
                continue
            items.append(grid)
            cells += 1
    return items, {
        "tables": tables + notes,
        "lattice_tables": tables,
        "notes": notes,
        "cells": cells,
    }


def draw_table_overlay(
    axis,
    observation: Mapping[str, Any],
    *,
    sheet_context: Mapping[str, Any] | None = None,
    sheet: Mapping[str, Any] | None = None,
    style: PresenterStyle | None = None,
) -> dict[str, int]:
    items, counts = table_overlay_items(
        observation, sheet_context=sheet_context, sheet=sheet
    )
    draw_overlay(axis, items, style or PresenterStyle())
    return counts


def legend_handles() -> list[Line2D]:
    handles = []
    for role, title in ROLE_LABELS.items():
        color = DEFAULT_PALETTE.color_for(EXTRACTOR_ID, role)
        if not color:
            continue
        handles.append(Line2D([0], [0], color=color, lw=2.4, label=title))
    return handles


def _cell_grid_item(
    cell: Any,
    frame: Sequence[float] | None,
    paper: Sequence[float] | None,
    role: str,
    color: str | None,
) -> OverlayItem | None:
    if not isinstance(cell, Mapping):
        return None
    box = _sheet_box_to_world(cell.get("bbox"), frame, paper)
    if box is None:
        return None
    x0, y0, x1, y1 = box
    return OverlayItem(
        kind="polyline",
        coords=((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)),
        color=color,
        linewidth=0.7,
        zorder=8,
        extractor_id=EXTRACTOR_ID,
        role=role,
    )


def _table_world_box(
    table: Mapping[str, Any],
    frame: Sequence[float] | None,
    paper: Sequence[float] | None,
) -> tuple[float, float, float, float] | None:
    world = as_bbox(table.get("bbox_world"))
    if world is not None:
        return world
    return _sheet_box_to_world(table.get("bbox"), frame, paper)


def _sheet_box_to_world(
    raw: Any,
    frame: Sequence[float] | None,
    paper: Sequence[float] | None,
) -> tuple[float, float, float, float] | None:
    box = as_bbox(raw)
    if box is None or frame is None or paper is None:
        return None
    return sheet_box_to_world(box, frame, paper)


def _table_role(table: Mapping[str, Any]) -> str:
    kind = str(table.get("kind") or "")
    if kind == "notes" or "附注" in kind:
        return "notes"
    return "table"


def _frame_and_paper(
    observation: Mapping[str, Any],
    sheet: Mapping[str, Any] | None,
) -> tuple[tuple[float, float, float, float] | None, tuple[float, float] | None]:
    package = sheet or {}
    frame = canonical_bbox(observation) or canonical_bbox(package)
    paper_raw = (
        observation.get("paper_mm")
        or package.get("paper_mm")
        or package.get("sheet_mm_size")
    )
    paper = None
    if isinstance(paper_raw, Sequence) and not isinstance(paper_raw, (str, bytes)) and len(paper_raw) >= 2:
        try:
            paper = (float(paper_raw[0]), float(paper_raw[1]))
        except (TypeError, ValueError):
            paper = None
    if paper is not None and (paper[0] <= 0 or paper[1] <= 0):
        paper = None
    return frame, paper
