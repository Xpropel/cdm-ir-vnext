"""HATCH 回放：raw 边界环 + 图案线（裁进环内）。不另写构件身份。"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from cdm_ir.preview.dashes import cad_dash_lengths, tessellate_polyline
from cdm_ir.spatial.axis_geometry import apply_matrix, is_point

Point = tuple[float, float]
Segment = tuple[Point, Point]


def hatch_is_solid(data: Mapping[str, Any]) -> bool:
    if data.get("is_solid_fill") in (1, True, "1"):
        return True
    name = str(data.get("name") or "").strip().upper()
    return name in {"SOLID", "SOLIDHATCH", ""}


def hatch_loops(data: Mapping[str, Any], matrix: Any) -> list[list[Point]]:
    """polyline_paths / segs / 圆边 → 世界坐标闭合环。"""

    loops: list[list[Point]] = []
    for path in data.get("paths") or ():
        if not isinstance(path, Mapping):
            continue
        points = _path_loop(path, matrix)
        if len(points) >= 3:
            if points[0] != points[-1]:
                points.append(points[0])
            loops.append(points)
    return loops


def hatch_pattern_segments(
    data: Mapping[str, Any],
    loops: Sequence[Sequence[Point]],
    matrix: Any,
) -> list[Segment]:
    if hatch_is_solid(data) or not loops:
        return []
    world_loops = [list(loop) for loop in loops]
    box = _loops_bbox(world_loops)
    if box is None:
        return []
    segments: list[Segment] = []
    deflines = list(data.get("deflines") or ())
    if data.get("double_flag") in (1, True, "1"):
        deflines = list(deflines) + [_rotated_defline(item, math.pi / 2.0) for item in deflines]
    if not deflines:
        deflines = [_default_ansi31(box)]
    for raw in deflines:
        if not isinstance(raw, Mapping):
            continue
        segments.extend(_defline_segments(raw, world_loops, box, matrix))
    return segments


def _path_loop(path: Mapping[str, Any], matrix: Any) -> list[Point]:
    poly = path.get("polyline_paths") or ()
    if poly:
        nodes: list[tuple[Point, float]] = []
        for node in poly:
            if isinstance(node, Mapping):
                point = node.get("point") or node.get("pt")
                bulge = float(node.get("bulge") or 0.0)
            else:
                point, bulge = node, 0.0
            coerced = _world_point(point, matrix)
            if coerced is None:
                continue
            nodes.append((coerced, bulge))
        return _bulge_chain(nodes)

    points_raw = path.get("points") or ()
    if points_raw:
        points: list[Point] = []
        for item in points_raw:
            world = _world_point(item, matrix)
            if world is not None:
                points.append(world)
        return points

    return _seg_loop(path.get("segs") or (), matrix)


def _seg_loop(segs: Sequence[Any], matrix: Any) -> list[Point]:
    points: list[Point] = []

    def push(point: Point) -> None:
        if not points or points[-1] != point:
            points.append(point)

    for seg in segs:
        if not isinstance(seg, Mapping):
            continue
        curve = int(seg.get("curve_type") or 0)
        if curve == 1:
            start = _world_point(seg.get("first_endpoint"), matrix)
            end = _world_point(seg.get("second_endpoint"), matrix)
            if start is not None:
                push(start)
            if end is not None:
                push(end)
        elif curve == 2:
            center = _world_point(seg.get("center"), matrix)
            if center is None or seg.get("radius") is None:
                continue
            radius = float(seg["radius"]) * _matrix_scale(matrix)
            start = float(seg.get("start_angle") or 0.0)
            end = float(seg.get("end_angle") or (2.0 * math.pi))
            samples = 64 if abs(end - start) > 6.0 else max(8, int(24 * abs(end - start) / math.pi))
            sweep = end - start
            if abs(sweep) < 1e-9:
                sweep = 2.0 * math.pi
            for i in range(samples + 1):
                angle = start + sweep * i / samples
                push((center[0] + radius * math.cos(angle), center[1] + radius * math.sin(angle)))
    return points


def _bulge_chain(nodes: Sequence[tuple[Point, float]]) -> list[Point]:
    if not nodes:
        return []
    points: list[Point] = [nodes[0][0]]
    count = len(nodes)
    for index, (start, bulge) in enumerate(nodes):
        end = nodes[(index + 1) % count][0]
        if index == count - 1 and start == end:
            break
        if abs(bulge) < 1e-12:
            if points[-1] != end:
                points.append(end)
            continue
        points.extend(_bulge_arc(start, end, bulge)[1:])
    return points


def _bulge_arc(start: Point, end: Point, bulge: float, *, samples: int = 16) -> list[Point]:
    theta = 4.0 * math.atan(bulge)
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    chord = math.hypot(dx, dy)
    if chord <= 1e-12:
        return [start, end]
    mx = (start[0] + end[0]) / 2.0
    my = (start[1] + end[1]) / 2.0
    nx, ny = -dy / chord, dx / chord
    dist = (chord / 2.0) * (1.0 - bulge * bulge) / (2.0 * bulge)
    cx = mx + nx * dist
    cy = my + ny * dist
    a0 = math.atan2(start[1] - cy, start[0] - cx)
    radius = math.hypot(start[0] - cx, start[1] - cy)
    points = [start]
    n = max(4, int(samples * abs(theta) / math.pi))
    for i in range(1, n):
        angle = a0 + theta * i / n
        points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    points.append(end)
    return points


def tessellate_bulge_polyline(
    nodes: Sequence[tuple[Point, float]],
    *,
    closed: bool = False,
) -> list[Point]:
    """DXF bulge = tan(θ/4) circular arcs between vertices."""

    if not nodes:
        return []
    if len(nodes) == 1:
        return [nodes[0][0]]
    points: list[Point] = [nodes[0][0]]
    count = len(nodes)
    last_index = count if closed else count - 1
    for index in range(last_index):
        start, bulge = nodes[index]
        end = nodes[(index + 1) % count][0]
        try:
            bulge_value = float(bulge or 0.0)
        except (TypeError, ValueError):
            bulge_value = 0.0
        if abs(bulge_value) < 1e-12:
            if points[-1] != end:
                points.append(end)
            continue
        points.extend(_bulge_arc(start, end, bulge_value)[1:])
    if closed and points and points[0] != points[-1]:
        points.append(points[0])
    return points


def _world_point(value: Any, matrix: Any) -> Point | None:
    coerced = value
    if isinstance(value, Mapping) and "x" in value and "y" in value:
        coerced = [float(value["x"]), float(value["y"])]
    if not is_point(coerced):
        return None
    world = apply_matrix(coerced, matrix)
    return (world[0], world[1])


def _matrix_scale(matrix: Any) -> float:
    if not isinstance(matrix, Sequence) or len(matrix) < 2:
        return 1.0
    return math.hypot(float(matrix[0][0]), float(matrix[1][0]))


def _loops_bbox(loops: Sequence[Sequence[Point]]) -> tuple[float, float, float, float] | None:
    xs = [p[0] for loop in loops for p in loop]
    ys = [p[1] for loop in loops for p in loop]
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _rotated_defline(item: Mapping[str, Any], delta: float) -> dict[str, Any]:
    copied = dict(item)
    copied["angle"] = float(item.get("angle") or 0.0) + delta
    return copied


def _default_ansi31(box: tuple[float, float, float, float]) -> dict[str, Any]:
    span = max(box[2] - box[0], box[3] - box[1], 1.0)
    spacing = max(span * 0.04, 40.0)
    return {
        "angle": math.pi / 4.0,
        "pt0": [box[0], box[1]],
        "offset": [-spacing / math.sqrt(2.0), spacing / math.sqrt(2.0)],
        "dashes": [],
    }


def _defline_segments(
    raw: Mapping[str, Any],
    loops: Sequence[Sequence[Point]],
    box: tuple[float, float, float, float],
    matrix: Any,
) -> list[Segment]:
    angle = float(raw.get("angle") or 0.0)
    origin = _world_point(raw.get("pt0") or raw.get("base") or [0.0, 0.0], matrix)
    if origin is None:
        origin = (box[0], box[1])
    offset = raw.get("offset") or [0.0, 1.0]
    if isinstance(offset, Mapping):
        ox, oy = float(offset.get("x") or 0.0), float(offset.get("y") or 0.0)
    else:
        ox = float(offset[0]) if isinstance(offset, Sequence) and offset else 0.0
        oy = float(offset[1]) if isinstance(offset, Sequence) and len(offset) > 1 else 1.0
    # offset 已在实体坐标系；随 occurrence 矩阵的线性部分走
    if isinstance(matrix, Sequence) and len(matrix) >= 2:
        ox, oy = (
            float(matrix[0][0]) * ox + float(matrix[0][1]) * oy,
            float(matrix[1][0]) * ox + float(matrix[1][1]) * oy,
        )
    ux, uy = math.cos(angle), math.sin(angle)
    if isinstance(matrix, Sequence) and len(matrix) >= 2:
        ux, uy = (
            float(matrix[0][0]) * ux + float(matrix[0][1]) * uy,
            float(matrix[1][0]) * ux + float(matrix[1][1]) * uy,
        )
        length = math.hypot(ux, uy) or 1.0
        ux, uy = ux / length, uy / length
    diag = math.hypot(box[2] - box[0], box[3] - box[1]) + 1.0
    spacing = abs(ox * uy - oy * ux)
    if spacing <= 1e-9:
        spacing = math.hypot(ox, oy)
    if spacing <= 1e-9:
        spacing = max(diag * 0.05, 1.0)
        ox, oy = -uy * spacing, ux * spacing
    n = int(diag / spacing) + 4
    n = max(2, min(n, 240))
    cx = (box[0] + box[2]) / 2.0
    cy = (box[1] + box[3]) / 2.0
    denom = ox * uy - oy * ux
    if abs(denom) <= 1e-18:
        k_mid = 0.0
    else:
        k_mid = ((cx - origin[0]) * uy - (cy - origin[1]) * ux) / denom
    dashes = cad_dash_lengths(raw.get("dashes"))
    out: list[Segment] = []
    start_k = int(math.floor(k_mid)) - n
    end_k = int(math.ceil(k_mid)) + n
    for k in range(start_k, end_k + 1):
        px = origin[0] + k * ox
        py = origin[1] + k * oy
        along = (cx - px) * ux + (cy - py) * uy
        a = (px + ux * (along - diag * 2.0), py + uy * (along - diag * 2.0))
        b = (px + ux * (along + diag * 2.0), py + uy * (along + diag * 2.0))
        clipped = clip_segment_to_loops(a, b, loops)
        if dashes:
            for piece in clipped:
                out.extend(tessellate_polyline([piece[0], piece[1]], dashes))
        else:
            out.extend(clipped)
    return out


def clip_segment_to_loops(start: Point, end: Point, loops: Sequence[Sequence[Point]]) -> list[Segment]:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length <= 1e-12:
        return []
    hits = {0.0, 1.0}
    for loop in loops:
        for a, b in zip(loop, loop[1:]):
            t = _seg_t(start, end, a, b)
            if t is not None:
                hits.add(t)
    ordered = sorted(t for t in hits if 0.0 <= t <= 1.0)
    pieces: list[Segment] = []
    for t0, t1 in zip(ordered, ordered[1:]):
        if t1 - t0 <= 1e-12:
            continue
        mid = (start[0] + dx * (t0 + t1) / 2.0, start[1] + dy * (t0 + t1) / 2.0)
        if point_in_loops(mid, loops):
            pieces.append(
                (
                    (start[0] + dx * t0, start[1] + dy * t0),
                    (start[0] + dx * t1, start[1] + dy * t1),
                )
            )
    return pieces


def point_in_loops(point: Point, loops: Sequence[Sequence[Point]]) -> bool:
    inside = False
    for loop in loops:
        if _point_in_ring(point, loop):
            inside = not inside
    return inside


def _point_in_ring(point: Point, ring: Sequence[Point]) -> bool:
    x, y = point
    inside = False
    for (x0, y0), (x1, y1) in zip(ring, ring[1:]):
        if (y0 > y) != (y1 > y):
            xing = (x1 - x0) * (y - y0) / ((y1 - y0) or 1e-30) + x0
            if x < xing:
                inside = not inside
    return inside


def _seg_t(p1: Point, p2: Point, q1: Point, q2: Point) -> float | None:
    r = (p2[0] - p1[0], p2[1] - p1[1])
    s = (q2[0] - q1[0], q2[1] - q1[1])
    den = r[0] * s[1] - r[1] * s[0]
    if abs(den) <= 1e-18:
        return None
    qp = (q1[0] - p1[0], q1[1] - p1[1])
    t = (qp[0] * s[1] - qp[1] * s[0]) / den
    u = (qp[0] * r[1] - qp[1] * r[0]) / den
    if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
        return t
    return None
