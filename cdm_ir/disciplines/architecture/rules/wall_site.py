"""墙身落位：先对轴号。建筑构件住在轴网里，表格子和场外大样不是墙。

本规则只看图面几何：轴位围合 + 表格子成员。图层名不是门槛。
围合用两族轴的位置，不用轴线笔画端点（轴号泡外伸不是楼体）。
墙必须骑在围合上；整段脱离的场外双线不是墙。骑在最外轴上的外墙/阳台仍成立。
"""

from __future__ import annotations

import math
import statistics
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.architecture.extractors.wall_leaf import WallLeaf

OUTSIDE_AXIS_HULL = "outside_axis_hull"
TABLE_LATTICE_MEMBER = "table_lattice_member"

_ORTHOGONAL_COSINE = math.cos(math.radians(10.0))
_MIN_FAMILY = 2
_TABLE_OVERLAP_RATIO = 0.80


def drafting_exclusion_reason(
    wall: WallLeaf,
    *,
    named_axes: Sequence[Mapping[str, Any]] = (),
    table_lattices: Sequence[Mapping[str, Any]] = (),
) -> str | None:
    """表格子成员优先；否则墙厚带必须骑在轴位围合上。

    骑围合看中线或 ±半厚的两面，不用开间外扩盒，不用轴线笔画端点。
    """

    if _table_lattice_member(wall, table_lattices):
        return TABLE_LATTICE_MEMBER
    hull = axis_grid_hull(named_axes)
    if hull is None:
        return None
    if _wall_band_hits_box(wall, hull["bbox"]):
        return None
    return OUTSIDE_AXIS_HULL


def axis_grid_hull(
    named_axes: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """两族正交轴各至少两根才成网。围合 = 竖轴 x 范围 × 横轴 y 范围。"""

    families: dict[str, list[float]] = {"h": [], "v": []}
    for item in named_axes:
        start = _point(item.get("start"))
        end = _point(item.get("end"))
        if start is None or end is None:
            continue
        family, position = _axis_family(start, end)
        if family is None or position is None:
            continue
        families[family].append(position)
    if any(len(positions) < _MIN_FAMILY for positions in families.values()):
        return None
    spacings = [
        gap
        for positions in families.values()
        for gap in _adjacent_gaps(positions)
    ]
    if not spacings:
        return None
    margin = float(statistics.median(spacings))
    if not math.isfinite(margin) or margin <= 0.0:
        return None
    xs = families["v"]
    ys = families["h"]
    bbox = (min(xs), min(ys), max(xs), max(ys))
    if bbox[2] - bbox[0] <= 1e-9 or bbox[3] - bbox[1] <= 1e-9:
        return None
    return {
        "bbox": bbox,
        "margin": margin,
        "expanded_bbox": (
            bbox[0] - margin,
            bbox[1] - margin,
            bbox[2] + margin,
            bbox[3] + margin,
        ),
        "spacings": spacings,
    }


def _table_lattice_member(
    wall: WallLeaf,
    tables: Sequence[Mapping[str, Any]],
) -> bool:
    handles = _wall_handles(wall)
    start, end = wall.centerline
    for table in tables:
        if str(table.get("kind") or "table").lower() == "notes":
            continue
        strokes = {
            _handle(value)
            for value in table.get("strokes") or ()
            if _handle(value)
        }
        if handles.intersection(strokes):
            return True
        box = _box(table.get("bbox") if table.get("bbox") is not None else table.get("bbox_world"))
        if box is None:
            continue
        if _segment_overlap_ratio(start, end, box) >= _TABLE_OVERLAP_RATIO:
            return True
    return False


def _wall_handles(wall: WallLeaf) -> set[str]:
    found: set[str] = set()
    for ref in (
        *wall.evidence_refs,
        *wall.primary_face_refs,
        *wall.primary_face_keys,
    ):
        handle = _handle(ref)
        if handle:
            found.add(handle)
    source = wall.source if isinstance(wall.source, Mapping) else {}
    for side in ("left", "right"):
        face = source.get(side)
        if not isinstance(face, Mapping):
            continue
        for key in ("source_record_id", "cad_object_ref", "cad_entity_id", "entity_id"):
            handle = _handle(face.get(key))
            if handle:
                found.add(handle)
    return found


def _handle(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    if ":" in text:
        text = text.rsplit(":", 1)[-1]
    return text.strip().upper()


def _axis_family(
    start: tuple[float, float],
    end: tuple[float, float],
) -> tuple[str | None, float | None]:
    vector = (end[0] - start[0], end[1] - start[1])
    length = math.hypot(vector[0], vector[1])
    if length <= 1e-9:
        return None, None
    direction = (vector[0] / length, vector[1] / length)
    if abs(direction[0]) >= _ORTHOGONAL_COSINE:
        return "h", (start[1] + end[1]) / 2.0
    if abs(direction[1]) >= _ORTHOGONAL_COSINE:
        return "v", (start[0] + end[0]) / 2.0
    return None, None


def _adjacent_gaps(positions: Sequence[float]) -> list[float]:
    ordered = sorted(positions)
    return [
        later - earlier
        for earlier, later in zip(ordered, ordered[1:])
        if later - earlier > 1e-6
    ]


def _wall_band_hits_box(
    wall: WallLeaf,
    box: tuple[float, float, float, float],
) -> bool:
    """墙厚带骑盒：中线或 ±半厚两面任一段与轴位盒相交。"""

    start, end = wall.centerline
    if _segment_hits_box(start, end, box):
        return True
    axis_x = end[0] - start[0]
    axis_y = end[1] - start[1]
    length = math.hypot(axis_x, axis_y)
    if length <= 1e-9:
        return False
    half = float(wall.thickness) / 2.0
    if not math.isfinite(half) or half <= 0.0:
        return False
    normal = (-axis_y / length, axis_x / length)
    for sign in (-1.0, 1.0):
        shift = (normal[0] * half * sign, normal[1] * half * sign)
        if _segment_hits_box(
            (start[0] + shift[0], start[1] + shift[1]),
            (end[0] + shift[0], end[1] + shift[1]),
            box,
        ):
            return True
    return False


def _segment_hits_box(
    start: tuple[float, float],
    end: tuple[float, float],
    box: tuple[float, float, float, float],
) -> bool:
    if _point_in_box(start, box) or _point_in_box(end, box):
        return True
    return _clip_segment(start, end, box) is not None


def _segment_overlap_ratio(
    start: tuple[float, float],
    end: tuple[float, float],
    box: tuple[float, float, float, float],
) -> float:
    length = math.hypot(end[0] - start[0], end[1] - start[1])
    if length <= 1e-9:
        return 1.0 if _point_in_box(start, box) else 0.0
    clipped = _clip_segment(start, end, box)
    if clipped is None:
        return 0.0
    clip_start, clip_end = clipped
    return math.hypot(clip_end[0] - clip_start[0], clip_end[1] - clip_start[1]) / length


def _clip_segment(
    start: tuple[float, float],
    end: tuple[float, float],
    box: tuple[float, float, float, float],
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    x_min, y_min, x_max, y_max = box
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    u_min, u_max = 0.0, 1.0
    for p_value, q_value in (
        (-dx, start[0] - x_min),
        (dx, x_max - start[0]),
        (-dy, start[1] - y_min),
        (dy, y_max - start[1]),
    ):
        if abs(p_value) <= 1e-15:
            if q_value < 0.0:
                return None
            continue
        bound = q_value / p_value
        if p_value < 0.0:
            if bound > u_max:
                return None
            if bound > u_min:
                u_min = bound
        else:
            if bound < u_min:
                return None
            if bound < u_max:
                u_max = bound
    return (
        (start[0] + u_min * dx, start[1] + u_min * dy),
        (start[0] + u_max * dx, start[1] + u_max * dy),
    )


def _point_in_box(
    point: tuple[float, float],
    box: tuple[float, float, float, float],
) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def _point(value: Any) -> tuple[float, float] | None:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or len(value) < 2
    ):
        return None
    try:
        point = (float(value[0]), float(value[1]))
    except (TypeError, ValueError):
        return None
    return point if all(math.isfinite(number) for number in point) else None


def _box(value: Any) -> tuple[float, float, float, float] | None:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or len(value) < 4
    ):
        return None
    try:
        raw = [float(item) for item in value[:4]]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in raw):
        return None
    return (min(raw[0], raw[2]), min(raw[1], raw[3]), max(raw[0], raw[2]), max(raw[1], raw[3]))


__all__ = [
    "OUTSIDE_AXIS_HULL",
    "TABLE_LATTICE_MEMBER",
    "axis_grid_hull",
    "drafting_exclusion_reason",
]
