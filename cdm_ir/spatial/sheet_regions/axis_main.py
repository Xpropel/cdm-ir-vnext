"""Axis grid claims its own structure frame.

When axis_extractor has formed families, the axis region — CAD segments
plus 轴号泡 on the extensions — is one AABB. Y projection is row-max of
an occupancy grid that is 1 only on those strokes and disks. The top and
bottom of that plateau are mandatory cuts.

Layer names are not rules. Bubbles use paper_circle_role (GB 8–10 mm on
the extension). Occupancy is the frame, not a leftover-heat cut.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.primitives.paper_symbol import ROLE_AXIS_BUBBLE, paper_circle_role

from .geometry import to_sheet
from .heat import HeatGrid

# Same fractions as axis_geometry.extension_window, already in paper mm here.
PAPER_ALIGN_FRAC = 0.015
PAPER_BEYOND_FRAC = 0.15
PAPER_INWARD_FRAC = 0.03
PLATEAU_THR = 0.999


def load_axis_by_drawing(axis_extraction_dir: str | Path | None) -> dict[str, dict]:
    if axis_extraction_dir is None:
        return {}
    path = Path(axis_extraction_dir) / "observations.jsonl"
    if not path.is_file():
        return {}
    by_sheet: dict[str, dict] = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            number = str(row.get("drawing_number") or "")
            if number:
                by_sheet[number] = row
    return by_sheet


def _point_to_sheet(xy: Sequence[float], frame: Sequence[float], paper: Sequence[float]) -> list[float]:
    box = to_sheet([xy[0], xy[1], xy[0], xy[1]], frame, paper)
    return [float(box[0]), float(box[1])]


def sheet_axis_segments(
    observation: Mapping[str, Any] | None,
    frame: Sequence[float],
    paper: Sequence[float],
) -> list[tuple[list[float], list[float]]]:
    segments: list[tuple[list[float], list[float]]] = []
    if not observation:
        return segments
    for axis in list(observation.get("numeric_axes") or []) + list(
        observation.get("letter_axes") or []
    ):
        start = axis.get("start")
        end = axis.get("end")
        if not (isinstance(start, (list, tuple)) and isinstance(end, (list, tuple))):
            continue
        if len(start) < 2 or len(end) < 2:
            continue
        segments.append(
            (
                _point_to_sheet(start, frame, paper),
                _point_to_sheet(end, frame, paper),
            )
        )
    return segments


def _paper_circles(entities: Sequence[Mapping[str, Any]] | None) -> list[dict[str, float | tuple[float, float]]]:
    found: list[dict[str, float | tuple[float, float]]] = []
    for entity in entities or []:
        if str(entity.get("dxf") or "") != "CIRCLE":
            continue
        box = entity.get("bbox_sheet_mm")
        if not (isinstance(box, (list, tuple)) and len(box) >= 4):
            continue
        diameter = 0.5 * ((float(box[2]) - float(box[0])) + (float(box[3]) - float(box[1])))
        found.append(
            {
                "center": ((float(box[0]) + float(box[2])) * 0.5, (float(box[1]) + float(box[3])) * 0.5),
                "radius": 0.5 * diameter,
                "diameter": diameter,
            }
        )
    return found


def _on_extension(
    center: Sequence[float],
    p0: Sequence[float],
    p1: Sequence[float],
    *,
    max_perp: float,
    max_beyond: float,
    max_inward: float,
) -> float | None:
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return None
    ux, uy = dx / length, dy / length
    vx, vy = center[0] - p0[0], center[1] - p0[1]
    along = vx * ux + vy * uy
    perp = abs(vx * (-uy) + vy * ux)
    if perp > max_perp:
        return None
    if along < -max_beyond or along > length + max_beyond:
        return None
    if max_inward < along < length - max_inward:
        return None
    return perp


def pair_axis_number_bubbles(
    segments: Sequence[tuple[Sequence[float], Sequence[float]]],
    entities: Sequence[Mapping[str, Any]] | None,
    paper: Sequence[float],
) -> list[dict[str, Any]]:
    """Paper circles on axis extensions. Diameter is evidence, not the only gate."""

    if not segments:
        return []
    span = max(float(paper[0]), float(paper[1]), 1.0)
    max_perp = PAPER_ALIGN_FRAC * span
    max_beyond = PAPER_BEYOND_FRAC * span
    max_inward = PAPER_INWARD_FRAC * span
    bubbles: list[dict[str, Any]] = []
    seen: set[tuple[float, float]] = set()
    for circle in _paper_circles(entities):
        center = circle["center"]
        assert isinstance(center, tuple)
        hit = False
        for p0, p1 in segments:
            if _on_extension(
                center,
                p0,
                p1,
                max_perp=max(max_perp, float(circle["radius"]) + 1.0),
                max_beyond=max_beyond,
                max_inward=max_inward,
            ) is None:
                continue
            if paper_circle_role(float(circle["diameter"]), on_axis_extension=True) != ROLE_AXIS_BUBBLE:
                continue
            hit = True
            break
        if not hit:
            continue
        key = (round(center[0], 1), round(center[1], 1))
        if key in seen:
            continue
        seen.add(key)
        bubbles.append({"center": center, "radius": float(circle["radius"])})
    return bubbles


def extend_segments_to_bubbles(
    segments: Sequence[tuple[Sequence[float], Sequence[float]]],
    bubbles: Sequence[Mapping[str, Any]],
    paper: Sequence[float],
) -> list[tuple[list[float], list[float]]]:
    span = max(float(paper[0]), float(paper[1]), 1.0)
    max_perp = PAPER_ALIGN_FRAC * span
    max_beyond = PAPER_BEYOND_FRAC * span
    max_inward = PAPER_INWARD_FRAC * span
    extended: list[tuple[list[float], list[float]]] = []
    for p0, p1 in segments:
        points = [list(p0), list(p1)]
        for bubble in bubbles:
            center = bubble["center"]
            if _on_extension(
                center,
                p0,
                p1,
                max_perp=max(max_perp, float(bubble["radius"]) + 1.0),
                max_beyond=max_beyond,
                max_inward=max_inward,
            ) is None:
                continue
            points.append([float(center[0]), float(center[1])])
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        length = math.hypot(dx, dy) or 1.0
        ux, uy = dx / length, dy / length
        ranked = sorted(
            (((pt[0] - p0[0]) * ux + (pt[1] - p0[1]) * uy), pt) for pt in points
        )
        extended.append((list(ranked[0][1]), list(ranked[-1][1])))
    return extended


def paint_axis_occupancy(
    width_mm: float,
    height_mm: float,
    cell: float,
    segments: Sequence[tuple[Sequence[float], Sequence[float]]],
    bubbles: Sequence[Mapping[str, Any]],
) -> HeatGrid:
    heat = HeatGrid(width_mm, height_mm, cell)

    def stamp(x: float, y: float) -> None:
        heat.set_at_least(x, y, 1.0)

    for p0, p1 in segments:
        length = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        steps = max(2, int(length / max(cell * 0.4, 1e-6)))
        for step in range(steps + 1):
            t = step / steps
            stamp(p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t)
    for bubble in bubbles:
        cx, cy = bubble["center"]
        rad = float(bubble["radius"])
        x0, x1 = cx - rad, cx + rad
        y0, y1 = cy - rad, cy + rad
        col0 = int(math.floor(x0 / cell))
        col1 = int(math.ceil(x1 / cell))
        row0 = int(math.floor(y0 / cell))
        row1 = int(math.ceil(y1 / cell))
        for row in range(row0, row1 + 1):
            for col in range(col0, col1 + 1):
                x = (col + 0.5) * cell
                y = (row + 0.5) * cell
                if math.hypot(x - cx, y - cy) <= rad + cell * 0.5:
                    stamp(x, y)
    return heat


def plateau_row_span(series: Sequence[float], thr: float = PLATEAU_THR) -> tuple[int, int] | None:
    best: tuple[int, int] | None = None
    index = 0
    while index < len(series):
        if series[index] < thr:
            index += 1
            continue
        stop = index
        while stop < len(series) and series[stop] >= thr:
            stop += 1
        if best is None or (stop - index) > (best[1] - best[0]):
            best = (index, stop)
        index = stop
    return best


def claim_axis_region(
    observation: Mapping[str, Any] | None,
    frame: Sequence[float],
    paper: Sequence[float],
    *,
    entities: Sequence[Mapping[str, Any]] | None = None,
    cell: float = 8.0,
) -> dict[str, Any]:
    empty = {
        "has_axes": False,
        "n_segments": 0,
        "n_bubbles": 0,
        "envelope": None,
        "cut_y": None,
        "source": None,
    }
    segments = sheet_axis_segments(observation, frame, paper)
    if not segments:
        return empty
    bubbles = pair_axis_number_bubbles(segments, entities, paper)
    extended = extend_segments_to_bubbles(segments, bubbles, paper)
    occupancy = paint_axis_occupancy(float(paper[0]), float(paper[1]), cell, extended, bubbles)
    span = plateau_row_span(occupancy.row_maxima())
    if span is None:
        return {**empty, "n_segments": len(segments), "n_bubbles": len(bubbles)}
    box = occupancy.bbox_ge(PLATEAU_THR, span[0], span[1], min_cells=1)
    if box is None:
        return {**empty, "n_segments": len(segments), "n_bubbles": len(bubbles)}
    y0 = round(span[0] * occupancy.cell, 1)
    y1 = round(span[1] * occupancy.cell, 1)
    return {
        "has_axes": True,
        "n_segments": len(segments),
        "n_bubbles": len(bubbles),
        "envelope": [round(float(value), 1) for value in box],
        "cut_y": [y0, y1],
        "source": "axis_occupancy_row_max",
        "projection": "row_max",
    }
