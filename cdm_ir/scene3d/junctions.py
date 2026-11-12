"""Junction rules v1 (``docs/scene3d-assembly.md`` §2.5, work package A), applied by code to the
registered cards. Nothing is filled in by guessing: a rule either settles an end from another
card's solved end, or records an issue on the card for QA to report.

1. Column ends sit at their levels: the sources take them from the view's title range through the
   vertical system; here an end that names a level of the table must equal that level's value.
2. A slab sits at its floor level: its top is the level (or the note's local elevation), its
   bottom the top minus the thickness; a slab top that is no level of the table is reported only
   when the slab's own notes do not state it.
3. A wall stands on the raft: a wall whose footprint lies on a raft (inside its outline within the
   junction tolerance) and whose lower end the level table cannot solve (``基础顶面``) gets the
   raft top as its bottom (``ref:<raft>.top``, ``supported_by`` the raft). A wall bottom that is resolved
   to another elevation keeps it and reports the gap or the penetration; a wall on no raft keeps
   an unresolved bottom and reports it.
4. A wall column is merged into the wall body: every wall whose footprint touches the column
   (within the junction tolerance) takes it as ``part_of``; the column then takes the walls' bottom
   rule (3). A wall column touching no wall is reported.
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

from .cards import END_RESOLVED, InstanceCard, VerticalEnd, symbol_ref

JUNCTION_TOL_MM = 50.0
LEVEL_TOL_M = 0.0005
ELEVATION_TOL_M = 0.020

Point = tuple[float, float]


def apply(instances: Iterable[InstanceCard], vertical: Any) -> list[dict[str, Any]]:
    """Run the rules in order on the placed cards (an unplaced card is not in the scene and has
    its placement issue already); returns one record per junction checked
    (``{"rule", "component_id", "target", "status": "ok" | "issue", "detail"}``)."""

    cards = [card for card in instances if card.plan is not None]
    records: list[dict[str, Any]] = []
    rafts = [card for card in cards if card.family == "raft" and card.plan is not None and card.top.resolved]
    walls = [card for card in cards if card.family == "wall" and card.plan is not None]
    for card in cards:
        if card.family == "column":
            records.extend(_column_levels(card, vertical))
        elif card.family == "slab":
            records.extend(_slab_level(card, vertical))
    for wall in walls:
        records.append(_on_raft(wall, rafts))
    for column in (card for card in cards if card.family == "wall_column" and card.plan is not None):
        hosts = [wall for wall in walls if _touch(column.plan.footprint(), wall.plan.footprint(), JUNCTION_TOL_MM)]
        if hosts:
            for wall in hosts:
                column.relate("part_of", wall.component_id)
            records.append({"rule": "wall_column_in_wall", "component_id": column.component_id, "target": hosts[0].component_id,
                            "status": "ok", "detail": f"并入 {len(hosts)} 道墙"})
        else:
            column.add_issue("wall_column_no_wall", "墙柱没有接到任何墙身，单独成体")
            records.append({"rule": "wall_column_in_wall", "component_id": column.component_id, "target": None,
                            "status": "issue", "detail": "墙柱没有接到墙身"})
        records.append(_on_raft(column, rafts))
    return records


def _column_levels(card: InstanceCard, vertical: Any) -> list[dict[str, Any]]:
    out = []
    for name in ("bottom", "top"):
        end: VerticalEnd = getattr(card, name)
        if not end.resolved:
            out.append({"rule": f"column_{name}_level", "component_id": card.component_id, "target": end.symbol, "status": "issue",
                        "detail": f"{end.symbol} 未解"})
            continue
        level = vertical.level(end.level_id) if end.level_id else None
        if level is not None and level.value_m is not None and abs(level.value_m - end.value_m) > LEVEL_TOL_M:
            card.add_issue("column_end_off_level", f"{name} {end.value_m} 与标高 {level.value_m} 不符", end=name)
            out.append({"rule": f"column_{name}_level", "component_id": card.component_id, "target": end.level_id, "status": "issue",
                        "detail": "柱端不在其标高上"})
        else:
            out.append({"rule": f"column_{name}_level", "component_id": card.component_id, "target": end.level_id or end.symbol,
                        "status": "ok", "detail": ""})
    return out


def _slab_level(card: InstanceCard, vertical: Any) -> list[dict[str, Any]]:
    top = card.top
    if not top.resolved:
        return [{"rule": "slab_at_floor", "component_id": card.component_id, "target": top.symbol, "status": "issue", "detail": f"{top.symbol} 未解"}]
    on_level = top.level_id is not None or any(abs(value - top.value_m) <= LEVEL_TOL_M for value in vertical.floor_levels())
    stated_here = top.basis in ("slab_local_text", "slab_sheet_note_exception")
    if not on_level and not stated_here:
        card.add_issue("slab_top_off_level", f"板面 {top.value_m} 不是标高表里的楼面标高")
        return [{"rule": "slab_at_floor", "component_id": card.component_id, "target": None, "status": "issue", "detail": "板面不在楼面标高"}]
    return [{"rule": "slab_at_floor", "component_id": card.component_id, "target": top.level_id, "status": "ok", "detail": top.basis}]


def _on_raft(card: InstanceCard, rafts: Sequence[InstanceCard]) -> dict[str, Any]:
    footprint = card.plan.footprint() if card.plan is not None else ()
    raft = next((item for item in rafts if footprint and _inside(footprint, item.plan.footprint(), JUNCTION_TOL_MM)), None)
    rule = "wall_on_raft" if card.family == "wall" else "wall_column_on_raft"
    if raft is None:
        if not card.bottom.resolved:
            card.add_issue("bottom_no_support", "墙底标高未解，且不在任何筏板上")
        return {"rule": rule, "component_id": card.component_id, "target": None, "status": "issue", "detail": "不在筏板上"}
    raft_top = raft.top.value_m
    if not card.bottom.resolved:
        if card.top.resolved and card.top.value_m <= raft_top + LEVEL_TOL_M:
            card.add_issue("top_below_raft_top", f"顶 {card.top.value_m} 不高于筏板顶 {raft_top}")
            return {"rule": rule, "component_id": card.component_id, "target": raft.component_id, "status": "issue", "detail": "顶不高于筏板顶"}
        card.bottom = VerticalEnd(symbol_ref(raft.component_id, "top"), END_RESOLVED, raft_top, basis="junction_on_raft_top",
                                  level_id=raft.top.level_id, evidence=(f"was:{card.bottom.symbol}",))
        card.relate("supported_by", raft.component_id)
        return {"rule": rule, "component_id": card.component_id, "target": raft.component_id, "status": "ok", "detail": f"墙底 = 筏板顶 {raft_top}"}
    gap = card.bottom.value_m - raft_top
    if abs(gap) <= ELEVATION_TOL_M:
        card.relate("supported_by", raft.component_id)
        return {"rule": rule, "component_id": card.component_id, "target": raft.component_id, "status": "ok", "detail": ""}
    word = "缝隙" if gap > 0 else "穿插"
    card.add_issue("bottom_vs_raft_top", f"底 {card.bottom.value_m} 与筏板顶 {raft_top} 有{word} {abs(gap) * 1000:.0f} mm")
    return {"rule": rule, "component_id": card.component_id, "target": raft.component_id, "status": "issue", "detail": word}


# ---------------------------------------------------------------------------- geometry


def _inside(ring: Sequence[Point], outer: Sequence[Point], tol: float) -> bool:
    return all(_point_in(point, outer) or _distance_to_ring(point, outer) <= tol for point in ring)


def _touch(a: Sequence[Point], b: Sequence[Point], tol: float) -> bool:
    if not a or not b:
        return False
    if any(_point_in(point, b) for point in a) or any(_point_in(point, a) for point in b):
        return True
    for i in range(len(a)):
        p, q = a[i], a[(i + 1) % len(a)]
        for j in range(len(b)):
            if _segment_distance(p, q, b[j], b[(j + 1) % len(b)]) <= tol:
                return True
    return False


def _point_in(point: Point, ring: Sequence[Point]) -> bool:
    x, y = point
    inside = False
    for i in range(len(ring)):
        (x0, y0), (x1, y1) = ring[i], ring[(i + 1) % len(ring)]
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
            inside = not inside
    return inside


def _distance_to_ring(point: Point, ring: Sequence[Point]) -> float:
    return min(_point_segment(point, ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring)))


def _point_segment(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _segment_distance(p: Point, q: Point, r: Point, s: Point) -> float:
    def orient(a: Point, b: Point, c: Point) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    if orient(p, q, r) * orient(p, q, s) < 0 and orient(r, s, p) * orient(r, s, q) < 0:
        return 0.0
    return min(_point_segment(p, r, s), _point_segment(q, r, s), _point_segment(r, p, q), _point_segment(s, p, q))
