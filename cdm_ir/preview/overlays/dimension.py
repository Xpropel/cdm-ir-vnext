"""尺寸叠层：画在原图尺寸线上（过 def_pt），不画界线点。

颜色只当图例，不是识别规则。标高分流画点，不画成距离。
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from matplotlib.lines import Line2D

from cdm_ir.preview.frame import pad_box, union_boxes
from cdm_ir.preview.overlay import (
    DEFAULT_PALETTE,
    DIMENSION_ROLE_COLORS,
    OverlayItem,
    draw_overlay,
)
from cdm_ir.preview.style import PresenterStyle
from cdm_ir.primitives.coords import parse_sheet_scale
from cdm_ir.spatial.axis_geometry import is_point

EXTRACTOR_ID = "dimension_extractor"
USAGE_LABELS = {
    "axis_bay": "开间",
    "offset": "定位",
    "object_size": "构件尺寸",
    "unclassified": "未分类",
}
USAGE_STYLE = {
    key: (DIMENSION_ROLE_COLORS[key], USAGE_LABELS[key]) for key in USAGE_LABELS
}
ELEVATION_COLOR = DIMENSION_ROLE_COLORS["elevation"]
TICK_PAPER_MM = 2.0
_TICK_DIR = (math.sqrt(0.5), math.sqrt(0.5))


def dim_line_segment(
    record: Mapping[str, Any],
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """原图尺寸线：横过 def_pt 的 y，竖过 def_pt 的 x。"""

    start = record.get("start")
    end = record.get("end")
    if not (is_point(start) and is_point(end)):
        return None
    a = (float(start[0]), float(start[1]))
    b = (float(end[0]), float(end[1]))
    def_pt = record.get("def_pt")
    if not is_point(def_pt):
        return a, b
    pivot = (float(def_pt[0]), float(def_pt[1]))
    orientation = str(record.get("orientation") or "")
    if orientation == "h":
        return (a[0], pivot[1]), (b[0], pivot[1])
    if orientation == "v":
        return (pivot[0], a[1]), (pivot[0], b[1])
    return a, b


def tick_segment(
    point: tuple[float, float], length: float
) -> tuple[tuple[float, float], tuple[float, float]]:
    half = length / 2.0
    dx = _TICK_DIR[0] * half
    dy = _TICK_DIR[1] * half
    return (point[0] - dx, point[1] - dy), (point[0] + dx, point[1] + dy)


def plan_bbox(
    observation: Mapping[str, Any],
    *,
    ratio: float = 0.1,
    minimum: float = 900.0,
) -> tuple[float, float, float, float] | None:
    boxes: list[tuple[float, float, float, float]] = []
    for item in observation.get("dimensions") or ():
        if str(item.get("usage") or "") != "axis_bay":
            continue
        segment = dim_line_segment(item)
        if segment is None:
            continue
        (x0, y0), (x1, y1) = segment
        boxes.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
        center = item.get("text_center")
        if is_point(center):
            boxes.append(
                (
                    float(center[0]),
                    float(center[1]),
                    float(center[0]),
                    float(center[1]),
                )
            )
    united = union_boxes(boxes)
    if united is None:
        return None
    return pad_box(united, ratio=ratio, minimum=minimum)


def legend_handles() -> list[Line2D]:
    handles = [
        Line2D([0], [0], color=color, lw=2.4, label=label)
        for color, label in (
            USAGE_STYLE["axis_bay"],
            USAGE_STYLE["offset"],
            USAGE_STYLE["unclassified"],
        )
    ]
    handles.append(
        Line2D(
            [0],
            [0],
            color=ELEVATION_COLOR,
            marker="o",
            lw=0,
            markersize=6,
            label="标高分流",
        )
    )
    return handles


def dimension_overlay_items(
    observation: Mapping[str, Any],
    *,
    sheet_context: Mapping[str, Any] | None = None,
    sheet: Mapping[str, Any] | None = None,
) -> tuple[list[OverlayItem], dict[str, int]]:
    """Turn dimension observations into overlay primitives. Not used by the underlay."""

    del sheet
    scale = parse_sheet_scale(sheet_context or {})
    tick_len = TICK_PAPER_MM * scale
    items: list[OverlayItem] = []
    drawn = 0
    for item in observation.get("dimensions") or ():
        segment = dim_line_segment(item)
        if segment is None:
            continue
        usage = str(item.get("usage") or "unclassified")
        if usage not in USAGE_STYLE:
            usage = "unclassified"
        color = DEFAULT_PALETTE.color_for(EXTRACTOR_ID, usage) or USAGE_STYLE[usage][0]
        items.append(
            OverlayItem(
                kind="segment",
                coords=segment,
                color=color,
                linewidth=1.55,
                zorder=8,
                extractor_id=EXTRACTOR_ID,
                role=usage,
            )
        )
        for tick in (tick_segment(segment[0], tick_len), tick_segment(segment[1], tick_len)):
            items.append(
                OverlayItem(
                    kind="segment",
                    coords=tick,
                    color=color,
                    linewidth=1.15,
                    zorder=9,
                    extractor_id=EXTRACTOR_ID,
                    role=usage,
                    extras={"part": "tick"},
                )
            )
        drawn += 1
    elevations = 0
    for item in observation.get("deferred_elevation") or ():
        center = item.get("center")
        if not is_point(center):
            continue
        items.append(
            OverlayItem(
                kind="disk",
                center=(float(center[0]), float(center[1])),
                radius=tick_len * 0.45,
                color=ELEVATION_COLOR,
                facecolor=ELEVATION_COLOR,
                edgecolor="#ffffff",
                edgewidth=0.4,
                zorder=9,
                extractor_id=EXTRACTOR_ID,
                role="elevation",
            )
        )
        elevations += 1
    return items, {"dimensions": drawn, "elevations": elevations}


def draw_dimension_overlay(
    axis,
    observation: Mapping[str, Any],
    *,
    sheet_context: Mapping[str, Any] | None = None,
    sheet: Mapping[str, Any] | None = None,
    style: PresenterStyle | None = None,
) -> dict[str, int]:
    items, counts = dimension_overlay_items(
        observation, sheet_context=sheet_context, sheet=sheet
    )
    draw_overlay(axis, items, style or PresenterStyle())
    return counts
