"""尺寸数字分流：标高、图签/表格区、负筋伸出。剩下的才谈配对失败。"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from cdm_ir.spatial.annotation_kinds import (
    is_elevation_measure_text,
    is_likely_date_text,
    parse_measure_number,
)
from cdm_ir.spatial.axis_geometry import is_point


REBAR_EXTENT_MIN_MM = 200.0
REBAR_EXTENT_MAX_MM = 3000.0
TEXT_END_TOL_MM = 800.0
AXIS_MARGIN_MM = 1500.0
TITLE_RIGHT_FRACTION = 0.22
TITLE_BOTTOM_FRACTION = 0.22
ELEVATION_VIEW_TYPES = frozenset({"elevation", "section", "wall_section"})
ELEVATION_TITLE_MARKERS = ("立面", "剖面")
DETAIL_TITLE_MARKERS = ("详图", "节点", "大样", "束形")


def sheet_dimension_kind(context: Mapping[str, Any] | None) -> str:
    """图种语法：立面/剖面竖向链，详图只认对象边。不用图号当规则。"""

    record = context or {}
    view_type = str(record.get("view_type") or "")
    title = "".join(
        str(record.get(key) or "")
        for key in ("original_title", "normalized_title", "declared_title")
    )
    if view_type in ELEVATION_VIEW_TYPES or any(marker in title for marker in ELEVATION_TITLE_MARKERS):
        return "elevation"
    if view_type == "detail" or any(marker in title for marker in DETAIL_TITLE_MARKERS):
        return "detail"
    return "plan"


def storey_heights_from_schedule(payload: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """层高表毫米值。室内外高差一并收入，供立面链对账，不是分类门槛。"""

    if not payload:
        return []
    notes = payload.get("notes") if isinstance(payload.get("notes"), Mapping) else {}
    found: list[dict[str, Any]] = []
    for item in notes.get("heights") or ():
        if not isinstance(item, Mapping) or item.get("height_m") is None:
            continue
        height_m = float(item["height_m"])
        found.append(
            {
                "label": item.get("label"),
                "height_m": height_m,
                "height_mm": height_m * 1000.0,
                "source": "notes",
            }
        )
    indoor = notes.get("indoor_outdoor_diff_m")
    if indoor is not None:
        height_m = float(indoor)
        found.append(
            {
                "label": "室内外高差",
                "height_m": height_m,
                "height_mm": height_m * 1000.0,
                "source": "indoor_outdoor",
            }
        )
    table = payload.get("storey_table") if isinstance(payload.get("storey_table"), Mapping) else {}
    for item in table.get("rows") or ():
        if not isinstance(item, Mapping) or item.get("height_m") is None:
            continue
        height_m = float(item["height_m"])
        found.append(
            {
                "label": item.get("label"),
                "height_m": height_m,
                "height_mm": height_m * 1000.0,
                "source": "storey_table",
            }
        )
    return found


def route_measure_texts(
    texts: Sequence[Mapping[str, Any]],
    *,
    view_bbox: tuple[float, float, float, float] | None,
    axis_envelope: tuple[float, float, float, float] | None = None,
    rebar_paths: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """把纯数字度量字按归属切开。日期在进入前就应剔除。"""

    routed = {
        "candidates": [],
        "deferred_elevation": [],
        "deferred_rebar_extent": [],
        "deferred_margin": [],
        "skipped_date": [],
    }
    paths = list(rebar_paths or ())
    for text in texts:
        raw = str(text.get("value") or "")
        if is_likely_date_text(raw):
            routed["skipped_date"].append(_record(text, "skipped_date"))
            continue
        if is_elevation_measure_text(raw):
            routed["deferred_elevation"].append(_record(text, "deferred_elevation"))
            continue
        center = text.get("center")
        if is_point(center) and _in_margin_zone(
            (float(center[0]), float(center[1])),
            view_bbox,
            axis_envelope,
        ):
            routed["deferred_margin"].append(_record(text, "deferred_margin"))
            continue
        if is_point(center) and _near_rebar_end((float(center[0]), float(center[1])), paths):
            routed["deferred_rebar_extent"].append(_record(text, "deferred_rebar_extent"))
            continue
        routed["candidates"].append(dict(text))
    return routed


def collect_rebar_extent_paths(
    polylines: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """短开口折线：板负筋伸出的几何载体。层名只是编码。"""

    result: list[dict[str, Any]] = []
    for item in polylines:
        points = item.get("points") or item.get("vertices") or ()
        if not isinstance(points, Sequence) or len(points) < 2 or len(points) > 6:
            continue
        if item.get("closed"):
            continue
        world = [(float(point[0]), float(point[1])) for point in points if is_point(point)]
        if len(world) < 2:
            continue
        extent = max(
            max(point[0] for point in world) - min(point[0] for point in world),
            max(point[1] for point in world) - min(point[1] for point in world),
        )
        if extent < REBAR_EXTENT_MIN_MM or extent > REBAR_EXTENT_MAX_MM:
            continue
        result.append(
            {
                "start": world[0],
                "end": world[-1],
                "points": world,
                "extent": extent,
                "hooked": _has_end_hook(world),
                "source_record_id": item.get("source_record_id"),
            }
        )
    return result


def axis_envelope_from_detection(detection: Mapping[str, Any] | None) -> tuple[float, float, float, float] | None:
    if not detection:
        return None
    points: list[tuple[float, float]] = []
    for family in (detection.get("numeric_axes") or [], detection.get("letter_axes") or []):
        for axis in family:
            for key in ("start", "end", "midpoint"):
                value = axis.get(key) if isinstance(axis, Mapping) else None
                if is_point(value):
                    points.append((float(value[0]), float(value[1])))
    if len(points) < 2:
        return None
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def _in_margin_zone(
    point: tuple[float, float],
    view_bbox: tuple[float, float, float, float] | None,
    axis_envelope: tuple[float, float, float, float] | None,
) -> bool:
    if axis_envelope is not None:
        x0, y0, x1, y1 = axis_envelope
        if point[0] > x1 + AXIS_MARGIN_MM:
            return True
        if point[0] < x0 - AXIS_MARGIN_MM:
            return True
        if point[1] < y0 - AXIS_MARGIN_MM:
            return True
        if point[1] > y1 + AXIS_MARGIN_MM:
            return True
        return False
    if view_bbox is None:
        return False
    width = view_bbox[2] - view_bbox[0]
    height = view_bbox[3] - view_bbox[1]
    right = point[0] >= view_bbox[2] - TITLE_RIGHT_FRACTION * width
    bottom = point[1] <= view_bbox[1] + TITLE_BOTTOM_FRACTION * height
    return right or bottom


def _near_rebar_end(
    point: tuple[float, float],
    paths: Sequence[Mapping[str, Any]],
) -> bool:
    for path in paths:
        start = path.get("start")
        end = path.get("end")
        if is_point(start) and math.hypot(point[0] - float(start[0]), point[1] - float(start[1])) <= TEXT_END_TOL_MM:
            return True
        if is_point(end) and math.hypot(point[0] - float(end[0]), point[1] - float(end[1])) <= TEXT_END_TOL_MM:
            return True
    return False


def _has_end_hook(points: Sequence[tuple[float, float]]) -> bool:
    if len(points) < 3:
        return False
    for first, mid, last in ((points[0], points[1], points[2]), (points[-1], points[-2], points[-3])):
        incoming = (mid[0] - last[0], mid[1] - last[1])
        hook = (first[0] - mid[0], first[1] - mid[1])
        incoming_len = math.hypot(*incoming)
        hook_len = math.hypot(*hook)
        if incoming_len < 1.0 or hook_len < 1.0:
            continue
        if hook_len > 0.35 * incoming_len:
            continue
        dot = abs(incoming[0] * hook[0] + incoming[1] * hook[1]) / (incoming_len * hook_len)
        if dot <= 0.35:
            return True
    return False


def _record(text: Mapping[str, Any], reason: str) -> dict[str, Any]:
    return {
        "value": parse_measure_number(str(text.get("value") or "")),
        "raw_text": text.get("value"),
        "center": list(text.get("center") or []),
        "source_record_id": text.get("source_record_id"),
        "occurrence_id": text.get("occurrence_id"),
        "evidence_state": reason,
        "reason": reason,
    }
