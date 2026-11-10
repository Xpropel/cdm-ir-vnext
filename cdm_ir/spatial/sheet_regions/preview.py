"""图面分区 → 效果展示器：每个区一个世界坐标矩形。不交区名。"""

from __future__ import annotations

from typing import Any, Mapping

from cdm_ir.spatial.preview_geometry import (
    PreviewRect,
    PreviewShape,
    frame_and_paper,
    polygon_bounds,
    world_box,
)

KIND_ROLES = {
    "主体": "main",
    "结构信息": "main",
    "详图": "detail",
    "表格": "table",
    "说明": "note",
    "文字标注": "note",
    "图签": "title_block",
    "轴外块": "leftover",
    "图例区": "legend",
}


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    frame, paper = frame_and_paper(observation, sheet)
    if frame is None or paper is None:
        return []
    shapes: list[PreviewShape] = []
    seen: set[tuple[float, float, float, float]] = set()
    for region in observation.get("regions") or ():
        if not isinstance(region, Mapping):
            continue
        box = world_box(region.get("bbox"), frame, paper)
        if box is None:
            sheet_bounds = polygon_bounds(region.get("polygon") or region.get("points"))
            box = world_box(sheet_bounds, frame, paper)
        if box is None or box in seen:
            continue
        seen.add(box)
        shapes.append(PreviewRect(bbox=box, role=_region_role(region)))
    return shapes


def _region_role(region: Mapping[str, Any]) -> str:
    role = str(region.get("role") or "")
    if role:
        return role
    kind = str(region.get("kind") or "")
    if kind in KIND_ROLES:
        return KIND_ROLES[kind]
    if "轴外" in kind:
        return "leftover"
    if "文字" in kind or region.get("has_table"):
        return "note"
    return "region_fill"
