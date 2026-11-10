"""CAD 线型：按图面单位铺 dash/gap，不交给 matplotlib 的点单位 dashed。"""

from __future__ import annotations

import math
from typing import Any, Sequence

Point = tuple[float, float]
Segment = tuple[Point, Point]


def _as_length(item: Any) -> float | None:
    value = item.get("length") if isinstance(item, dict) else item
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def cad_dash_lengths(dashes: Any) -> list[float]:
    if not isinstance(dashes, Sequence) or isinstance(dashes, (str, bytes)):
        return []
    lengths: list[float] = []
    for item in dashes:
        value = _as_length(item)
        if value is None:
            continue
        lengths.append(value)
    return lengths


def is_continuous_pattern(dashes: Any, name: str = "") -> bool:
    lengths = cad_dash_lengths(dashes)
    if not lengths:
        return True
    has_gap = any(item < 0.0 for item in lengths)
    has_dot = any(abs(item) < 1e-12 for item in lengths)
    if has_gap or has_dot:
        return False
    raw = str(name or "").upper()
    if raw in {"CONTINUOUS", "CONTINOUS", "BYLAYER", "BYBLOCK"}:
        return True
    return True


def scaled_pattern(dashes: Any, scale: float) -> list[float]:
    """dashes × (drawing ltscale × entity ltscale)。0 点变成短画。"""

    factor = float(scale) if scale else 1.0
    pattern: list[float] = []
    for length in cad_dash_lengths(dashes):
        if abs(length) < 1e-15:
            pattern.append(max(abs(factor) * 0.02, 1.0))
        else:
            pattern.append(length * factor)
    return pattern


def tessellate_polyline(points: Sequence[Point], pattern: Sequence[float]) -> list[Segment]:
    """沿折线铺 dash/gap。pattern 已是图面单位；空/全正 → 原折线各边。"""

    verts = [(float(p[0]), float(p[1])) for p in points if p is not None]
    if len(verts) < 2:
        return []
    if not pattern or all(item > 0.0 for item in pattern):
        return [(verts[i], verts[i + 1]) for i in range(len(verts) - 1)]
    signed = list(pattern)
    cycle_len = sum(abs(item) for item in signed)
    if cycle_len <= 1e-15:
        return [(verts[i], verts[i + 1]) for i in range(len(verts) - 1)]
    out: list[Segment] = []
    index = 0
    remaining = abs(signed[0])
    draw = signed[0] >= 0.0
    for start, end in zip(verts, verts[1:]):
        dx = end[0] - start[0]
        dy = end[1] - start[1]
        edge = math.hypot(dx, dy)
        if edge <= 1e-12:
            continue
        ux, uy = dx / edge, dy / edge
        walked = 0.0
        cx, cy = start
        while walked < edge - 1e-12:
            if remaining <= 1e-15:
                index = (index + 1) % len(signed)
                remaining = abs(signed[index])
                draw = signed[index] >= 0.0
                if remaining <= 1e-15:
                    remaining = max(abs(signed[index]) if signed else 1.0, 1.0)
                    draw = True
            take = min(remaining, edge - walked)
            nx = cx + ux * take
            ny = cy + uy * take
            if draw and take > 1e-12:
                out.append(((cx, cy), (nx, ny)))
            cx, cy = nx, ny
            walked += take
            remaining -= take
    return out


def tessellate_segment(segment: Segment, pattern: Sequence[float]) -> list[Segment]:
    return tessellate_polyline([segment[0], segment[1]], pattern)


def circle_polyline(center: Point, radius: float, *, samples: int = 96) -> list[Point]:
    cx, cy = center
    n = max(16, int(samples))
    return [
        (cx + radius * math.cos(2.0 * math.pi * i / n), cy + radius * math.sin(2.0 * math.pi * i / n))
        for i in range(n + 1)
    ]


def arc_polyline(
    center: Point,
    radius: float,
    start_deg: float,
    end_deg: float,
    *,
    samples: int = 48,
) -> list[Point]:
    cx, cy = center
    start = math.radians(start_deg)
    end = math.radians(end_deg)
    sweep = end - start
    while sweep <= 0.0:
        sweep += 2.0 * math.pi
    n = max(8, int(samples * sweep / math.pi))
    return [
        (
            cx + radius * math.cos(start + sweep * i / n),
            cy + radius * math.sin(start + sweep * i / n),
        )
        for i in range(n + 1)
    ]
