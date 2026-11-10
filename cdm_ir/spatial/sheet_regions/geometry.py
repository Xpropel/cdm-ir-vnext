"""Sheet-mm rectangles, union-find, and a/b coverage. No layer names."""

from __future__ import annotations

import math
from typing import Sequence

from cdm_ir.primitives.coords import world_box_to_sheet

BBox = list[float]


def median(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(value) for value in values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


def center(box: Sequence[float]) -> tuple[float, float]:
    return ((box[0] + box[2]) * 0.5, (box[1] + box[3]) * 0.5)


def rect_area(box: Sequence[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def point_in_box(xy: Sequence[float], box: Sequence[float]) -> bool:
    return box[0] <= xy[0] <= box[2] and box[1] <= xy[1] <= box[3]


def intersection(a: Sequence[float], b: Sequence[float]) -> BBox | None:
    x0 = max(a[0], b[0])
    y0 = max(a[1], b[1])
    x1 = min(a[2], b[2])
    y1 = min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return [x0, y0, x1, y1]


def x_overlap_frac(a: Sequence[float], b: Sequence[float]) -> float:
    hit = min(a[2], b[2]) - max(a[0], b[0])
    if hit <= 0:
        return 0.0
    return hit / max(1e-6, min(a[2] - a[0], b[2] - b[0]))


def box_gap_xy(a: Sequence[float], b: Sequence[float]) -> tuple[float, float]:
    gx = max(0.0, b[0] - a[2], a[0] - b[2])
    gy = max(0.0, b[1] - a[3], a[1] - b[3])
    return gx, gy


def same_text_box(a: Sequence[float], b: Sequence[float]) -> bool:
    return bool(intersection(a, b)) and x_overlap_frac(a, b) >= 0.55


def fully_inside(inner: Sequence[float], outer: Sequence[float], eps: float = 1.0) -> bool:
    return (
        inner[0] >= outer[0] - eps
        and inner[1] >= outer[1] - eps
        and inner[2] <= outer[2] + eps
        and inner[3] <= outer[3] + eps
    )


def coverage_detail(inner: Sequence[float], outer: Sequence[float]) -> dict:
    """Overlap short-side vs the small box's full side in that direction."""

    hit = intersection(inner, outer)
    if not hit:
        return {"ratio": 0.0, "a": 0.0, "b": 0.0, "axis": None, "overlap": None}
    overlap_w = hit[2] - hit[0]
    overlap_h = hit[3] - hit[1]
    inner_w = inner[2] - inner[0]
    inner_h = inner[3] - inner[1]
    if overlap_w <= 0 or overlap_h <= 0 or inner_w <= 0 or inner_h <= 0:
        return {"ratio": 0.0, "a": 0.0, "b": 0.0, "axis": None, "overlap": hit}
    if overlap_w <= overlap_h:
        a, b, axis = overlap_w, inner_w, "x"
    else:
        a, b, axis = overlap_h, inner_h, "y"
    return {"ratio": a / b, "a": a, "b": b, "axis": axis, "overlap": hit}


def trim_outer(outer: Sequence[float], inner: Sequence[float], axis: str) -> BBox:
    box = list(outer)
    if axis == "x":
        if (inner[0] + inner[2]) * 0.5 <= (outer[0] + outer[2]) * 0.5:
            box[0] = max(box[0], inner[2])
        else:
            box[2] = min(box[2], inner[0])
    else:
        if (inner[1] + inner[3]) * 0.5 <= (outer[1] + outer[3]) * 0.5:
            box[1] = max(box[1], inner[3])
        else:
            box[3] = min(box[3], inner[1])
    if box[2] - box[0] < 24 or box[3] - box[1] < 24:
        return list(outer)
    return box


def to_sheet(box: Sequence[float], frame: Sequence[float], paper: Sequence[float]) -> BBox:
    return list(world_box_to_sheet(box, frame, paper))


def title_right(paper_w: float) -> float:
    """Fallback only. Prefer the title-block region from documents."""

    return 140.0 if paper_w >= 800 else 95.0


def content_box(
    paper_w: float,
    paper_h: float,
    title_sheet: Sequence[float] | None = None,
    right: float | None = None,
) -> BBox:
    """Paper minus the title-block side. Width strip is the dialect fallback."""

    domain = [0.0, 0.0, float(paper_w), float(paper_h)]
    if title_sheet and rect_area(title_sheet) > 0:
        tx0, ty0, tx1, ty1 = (float(value) for value in title_sheet)
        width, height = tx1 - tx0, ty1 - ty0
        if height >= width:
            if tx0 > paper_w * 0.5:
                domain[2] = min(domain[2], tx0)
            else:
                domain[0] = max(domain[0], tx1)
        elif ty0 > paper_h * 0.5:
            domain[3] = min(domain[3], ty0)
        else:
            domain[1] = max(domain[1], ty1)
        return domain
    strip = float(right) if right is not None else title_right(paper_w)
    domain[2] = max(domain[0], domain[2] - strip)
    return domain


def clamp_box(box: Sequence[float], domain: Sequence[float]) -> BBox | None:
    clamped = [
        max(domain[0], box[0]),
        max(domain[1], box[1]),
        min(domain[2], box[2]),
        min(domain[3], box[3]),
    ]
    if clamped[2] - clamped[0] < 8 or clamped[3] - clamped[1] < 8:
        return None
    return [round(value, 1) for value in clamped]


def in_content(
    box: Sequence[float],
    paper_w: float,
    paper_h: float,
    right: float | None = None,
    *,
    title_sheet: Sequence[float] | None = None,
    content: Sequence[float] | None = None,
) -> bool:
    cx, cy = center(box)
    width, height = box[2] - box[0], box[3] - box[1]
    if width <= 0 or height <= 0 or width > paper_w * 0.72 or height > paper_h * 0.72:
        return False
    if rect_area(box) > paper_w * paper_h * 0.18:
        return False
    if title_sheet and point_in_box((cx, cy), title_sheet):
        return False
    domain = content or content_box(paper_w, paper_h, title_sheet, right)
    if not point_in_box((cx, cy), domain):
        return False
    if cx < 10 or cy < 8 or cy > paper_h - 8:
        return False
    return True


def find_parent(parent: list[int], index: int) -> int:
    while parent[index] != index:
        parent[index] = parent[parent[index]]
        index = parent[index]
    return index


def union(parent: list[int], left: int, right: int) -> None:
    root_l, root_r = find_parent(parent, left), find_parent(parent, right)
    if root_l != root_r:
        parent[root_r] = root_l


def cluster_gap(a: dict, b: dict) -> float:
    ax0, ay0, ax1, ay1 = a["bbox"]
    bx0, by0, bx1, by1 = b["bbox"]
    gx = max(0.0, bx0 - ax1, ax0 - bx1)
    gy = max(0.0, by0 - ay1, ay0 - by1)
    edge = math.hypot(gx, gy)
    centroid = math.hypot(a["xy"][0] - b["xy"][0], a["xy"][1] - b["xy"][1])
    return min(edge if edge > 0 else centroid, centroid)
