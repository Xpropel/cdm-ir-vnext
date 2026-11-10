"""电气回路符号 → 效果展示器：只交已写出的框或圆心，不交回路号。"""

from __future__ import annotations

from typing import Any, Mapping

from cdm_ir.disciplines.common.preview import (
    as_xy,
    identity_of,
    records_of,
    view_origin,
    world_bbox,
)
from cdm_ir.spatial.axis_geometry import bbox as as_bbox
from cdm_ir.spatial.preview_geometry import PreviewDisk, PreviewRect, PreviewShape

CIRCUIT_SYMBOL_KINDS = ("circuit_symbol", "lamp", "switch", "socket", "panel")
_SMALL_DISK = 40.0


def circuit_symbol_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每只已提取回路符号一个世界坐标框或小圆。不交回路号。"""

    del sheet
    origin = view_origin(observation)
    shapes: list[PreviewShape] = []
    for record in records_of(observation, CIRCUIT_SYMBOL_KINDS):
        box = _symbol_bbox(record, origin)
        if box is not None:
            shapes.append(PreviewRect(bbox=box, role="circuit_symbol"))
            continue
        center = as_xy(identity_of(record).get("center") or record.get("center"))
        if center is None:
            continue
        shapes.append(PreviewDisk(center=center, radius=_SMALL_DISK, role="circuit_symbol"))
    return shapes


def _symbol_bbox(
    record: Mapping[str, Any],
    origin: tuple[float, float] | None,
) -> tuple[float, float, float, float] | None:
    box = world_bbox(record, origin)
    if box is not None:
        return box
    identity = identity_of(record)
    return as_bbox(identity.get("source_bbox") or identity.get("bbox"))
