"""结构身份提取器 → 效果展示器：只交已钉死的世界坐标几何。"""

from __future__ import annotations

from typing import Any, Mapping

from cdm_ir.disciplines.common.preview import records_of, view_origin, world_bbox
from cdm_ir.spatial.preview_geometry import PreviewRect, PreviewShape


def beam_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每道已提取梁一个世界坐标矩形。不交平法正文。"""

    del sheet
    origin = view_origin(observation)
    shapes: list[PreviewShape] = []
    for record in records_of(observation, ("beam",)):
        box = world_bbox(record, origin)
        if box is None:
            continue
        shapes.append(PreviewRect(bbox=box, role="beam"))
    return shapes


def slab_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每块已提取板一个世界坐标矩形。不交板号。"""

    del sheet
    origin = view_origin(observation)
    shapes: list[PreviewShape] = []
    for record in records_of(observation, ("slab",)):
        box = world_bbox(record, origin)
        if box is None:
            continue
        shapes.append(PreviewRect(bbox=box, role="slab"))
    return shapes


def column_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每根已提取柱一个世界坐标矩形。不交柱号。"""

    del sheet
    origin = view_origin(observation)
    shapes: list[PreviewShape] = []
    for record in records_of(observation, ("column",)):
        box = world_bbox(record, origin)
        if box is None:
            continue
        shapes.append(PreviewRect(bbox=box, role="column"))
    return shapes


def wall_band_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每道已提取墙厚带一个世界坐标矩形。不交墙身编号。"""

    del sheet
    origin = view_origin(observation)
    shapes: list[PreviewShape] = []
    for record in records_of(observation, ("wall_band",)):
        box = world_bbox(record, origin)
        if box is None:
            continue
        shapes.append(PreviewRect(bbox=box, role="wall_band"))
    return shapes


def schedule_row_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """只交已写出的世界坐标框。层高/标高数字不是平面几何。"""

    del sheet
    origin = view_origin(observation)
    shapes: list[PreviewShape] = []
    for record in records_of(observation, ("schedule_row",)):
        box = world_bbox(record, origin)
        if box is None:
            continue
        shapes.append(PreviewRect(bbox=box, role="schedule_row"))
    return shapes
