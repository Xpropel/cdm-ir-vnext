"""效果展示器窄接口：提取器只交世界坐标的矩形、线段或圆，不交正文。

完整观察仍走各提取器原产物。本模块不写盘、不改识别。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence, Union

from cdm_ir.primitives.coords import sheet_box_to_world
from cdm_ir.spatial.axis_geometry import bbox as as_bbox
from cdm_ir.spatial.axis_geometry import is_point


@dataclass(frozen=True, slots=True)
class PreviewRect:
    bbox: tuple[float, float, float, float]
    role: str = ""
    kind: str = "rect"


@dataclass(frozen=True, slots=True)
class PreviewSegment:
    start: tuple[float, float]
    end: tuple[float, float]
    role: str = ""
    kind: str = "segment"


@dataclass(frozen=True, slots=True)
class PreviewDisk:
    center: tuple[float, float]
    radius: float
    role: str = ""
    kind: str = "disk"


PreviewShape = Union[PreviewRect, PreviewSegment, PreviewDisk]


def frame_and_paper(
    observation: Mapping[str, Any],
    sheet: Mapping[str, Any] | None = None,
) -> tuple[tuple[float, float, float, float] | None, tuple[float, float] | None]:
    package = sheet or {}
    frame = as_bbox(observation.get("frame_bbox")) or as_bbox(package.get("frame_bbox"))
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


def world_box(
    raw: Any,
    frame: Sequence[float] | None,
    paper: Sequence[float] | None,
) -> tuple[float, float, float, float] | None:
    box = as_bbox(raw)
    if box is None or frame is None or paper is None:
        return None
    return sheet_box_to_world(box, frame, paper)


def polygon_bounds(raw: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return None
    xs: list[float] = []
    ys: list[float] = []
    for item in raw:
        if not is_point(item):
            return None
        xs.append(float(item[0]))
        ys.append(float(item[1]))
    if len(xs) < 3:
        return None
    return (min(xs), min(ys), max(xs), max(ys))
