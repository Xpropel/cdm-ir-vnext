"""闭合 bulge 圆、开口 bulge 弧。与 cad_ir_view 现逻辑收口。"""

from __future__ import annotations

import math
from typing import Any, Callable, Mapping, Sequence

from cdm_ir.spatial.axis_geometry import apply_matrix as _default_apply_matrix

ApplyMatrix = Callable[[Sequence[float], Any], Sequence[float]]


def polyline_vertex_nodes(
    data: Mapping[str, Any],
) -> list[tuple[Sequence[float], float]]:
    points = data.get("points") or data.get("vertices") or ()
    bulges = data.get("bulges") or ()
    nodes: list[tuple[Sequence[float], float]] = []
    for index, point in enumerate(points):
        bulge = 0.0
        vertex: Any = point
        if isinstance(point, Mapping):
            if point.get("bulge") is not None:
                try:
                    bulge = float(point.get("bulge") or 0.0)
                except (TypeError, ValueError):
                    bulge = 0.0
            vertex = point.get("point") or point.get("pt") or point
        if abs(bulge) < 1e-15 and index < len(bulges):
            try:
                bulge = float(bulges[index] or 0.0)
            except (TypeError, ValueError):
                bulge = 0.0
        if _point_like(vertex):
            nodes.append((vertex, bulge))
    return nodes


def closed_lwpolyline_circle_local(
    data: Mapping[str, Any],
) -> tuple[tuple[float, float], float] | None:
    """两点闭合且两段 |bulge|=1 的多段线是整圆，不是窗扇直径弦。"""

    if not data.get("closed"):
        return None
    nodes = polyline_vertex_nodes(data)
    if len(nodes) != 2:
        return None
    (start, bulge_a), (end, bulge_b) = nodes
    try:
        ba = float(bulge_a)
        bb = float(bulge_b)
    except (TypeError, ValueError):
        return None
    if abs(abs(ba) - 1.0) > 1e-6 or abs(abs(bb) - 1.0) > 1e-6:
        return None
    if ba * bb <= 0.0:
        return None
    x0, y0 = float(start[0]), float(start[1])
    x1, y1 = float(end[0]), float(end[1])
    radius = 0.5 * math.hypot(x1 - x0, y1 - y0)
    if radius <= 1e-9:
        return None
    return ((0.5 * (x0 + x1), 0.5 * (y0 + y1)), radius)


def closed_lwpolyline_circle(
    data: Mapping[str, Any],
    matrix: Any,
    *,
    apply_matrix: ApplyMatrix | None = None,
) -> dict[str, Any] | None:
    if closed_lwpolyline_circle_local(data) is None:
        return None
    mapper = apply_matrix or _default_apply_matrix
    nodes = polyline_vertex_nodes(data)
    world_start = mapper(nodes[0][0], matrix)
    world_end = mapper(nodes[1][0], matrix)
    radius = 0.5 * math.hypot(
        float(world_end[0]) - float(world_start[0]),
        float(world_end[1]) - float(world_start[1]),
    )
    if radius <= 1e-9:
        return None
    return {
        "center": (
            0.5 * (float(world_start[0]) + float(world_end[0])),
            0.5 * (float(world_start[1]) + float(world_end[1])),
        ),
        "radius": radius,
    }


def bulge_arc_ends(
    start: tuple[float, float],
    end: tuple[float, float],
    bulge: float,
) -> dict[str, Any] | None:
    """DXF bulge = tan(θ/4)。返回世界坐标下的圆心与两端。"""

    try:
        bulge_value = float(bulge)
    except (TypeError, ValueError):
        return None
    if abs(bulge_value) < 1e-12:
        return None
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    chord = math.hypot(dx, dy)
    if chord <= 1e-12:
        return None
    theta = 4.0 * math.atan(bulge_value)
    mx = 0.5 * (start[0] + end[0])
    my = 0.5 * (start[1] + end[1])
    nx, ny = -dy / chord, dx / chord
    offset = (chord / 2.0) * (1.0 - bulge_value * bulge_value) / (2.0 * bulge_value)
    center = (mx + nx * offset, my + ny * offset)
    radius = math.hypot(start[0] - center[0], start[1] - center[1])
    if radius <= 1e-9:
        return None
    return {
        "center": center,
        "radius": radius,
        "start": start,
        "end": end,
        "span_deg": abs(math.degrees(theta)),
        "start_angle_deg": math.degrees(math.atan2(start[1] - center[1], start[0] - center[0])),
        "end_angle_deg": math.degrees(math.atan2(end[1] - center[1], end[0] - center[0])),
    }


def open_bulge_arcs(
    data: Mapping[str, Any],
    matrix: Any,
    *,
    apply_matrix: ApplyMatrix | None = None,
) -> list[dict[str, Any]]:
    """开口 bulge 段 → Arc 几何。闭合整圆不在此展开。"""

    if closed_lwpolyline_circle_local(data) is not None:
        return []
    mapper = apply_matrix or _default_apply_matrix
    nodes = polyline_vertex_nodes(data)
    if len(nodes) < 2:
        return []
    world = [(float(mapper(point, matrix)[0]), float(mapper(point, matrix)[1]), bulge) for point, bulge in nodes]
    closed = bool(data.get("closed"))
    count = len(world)
    last = count if closed else count - 1
    arcs: list[dict[str, Any]] = []
    for index in range(last):
        start = (world[index][0], world[index][1])
        nxt = world[(index + 1) % count]
        end = (nxt[0], nxt[1])
        local = bulge_arc_ends(start, end, world[index][2])
        if local is None:
            continue
        arcs.append(local)
    return arcs


def _point_like(value: Any) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and len(value) >= 2
    )
