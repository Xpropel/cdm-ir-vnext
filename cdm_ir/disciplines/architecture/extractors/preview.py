"""建筑身份提取器 → 效果展示器：只交已钉死的世界坐标几何。"""

from __future__ import annotations

from typing import Any, Mapping

from cdm_ir.disciplines.common.preview import (
    as_xy,
    identity_of,
    leader_segment,
    opening_bbox,
    records_of,
    selected_centerline,
    world_bbox,
)
from cdm_ir.spatial.axis_geometry import bbox as as_bbox
from cdm_ir.spatial.preview_geometry import PreviewDisk, PreviewRect, PreviewSegment, PreviewShape


def door_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每樘已提取门一个世界坐标矩形。不交门号。"""

    del sheet
    return _opening_rects(observation, ("door",))


def window_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每樘已提取窗一个世界坐标矩形。不交窗号。"""

    del sheet
    return _opening_rects(observation, ("window",))


def opening_symbol_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每个已提取洞口符号一个世界坐标矩形。不交编号。"""

    del sheet
    return _opening_rects(observation, ("quarter_swing", "window_sash"))


def wall_leaf_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每道已选定墙身一条世界坐标中线。不交墙厚数字。"""

    del sheet
    shapes: list[PreviewShape] = []
    for record in records_of(observation, ("wall_leaf",)):
        line = selected_centerline(record)
        if line is None:
            continue
        shapes.append(PreviewSegment(start=line[0], end=line[1], role="wall_leaf"))
    return shapes


def area_note_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每条已绑对象端的面积引出线一段世界坐标线段。不交面积名。"""

    del sheet
    shapes: list[PreviewShape] = []
    for record in records_of(observation, ("area_note",)):
        line = leader_segment(record)
        if line is None:
            continue
        shapes.append(PreviewSegment(start=line[0], end=line[1], role="area_note"))
    return shapes


def schedule_row_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每条已写出包围盒或中心的门窗表行一个世界坐标框架。不交表内文字。"""

    del sheet
    shapes: list[PreviewShape] = []
    for record in records_of(observation, ("schedule_row",)):
        box = world_bbox(record, None) or as_bbox(identity_of(record).get("bbox"))
        if box is not None:
            shapes.append(PreviewRect(bbox=box, role="schedule_row"))
            continue
        center = as_xy(identity_of(record).get("center") or record.get("center"))
        if center is None:
            continue
        shapes.append(PreviewDisk(center=center, radius=40.0, role="schedule_row"))
    return shapes


def _opening_rects(
    observation: Mapping[str, Any],
    kinds: tuple[str, ...],
) -> list[PreviewShape]:
    shapes: list[PreviewShape] = []
    for record in records_of(observation, kinds):
        box = opening_bbox(record)
        if box is None:
            continue
        role = str(record.get("candidate_kind") or kinds[0])
        shapes.append(PreviewRect(bbox=box, role=role))
    return shapes
