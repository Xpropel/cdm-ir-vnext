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
   From v2 on, a wall or wall column whose ``基础顶面`` bottom stands on a foundation member takes
   rule 5 first (owner ruling, work package G1): the top of the member ``foundation_top`` finds
   under it (a wall column at its centre, a wall at five points along its axis, all on one top) —
   so on a foundation beam inside a raft it stands on the beam, not in it; a wall over different
   tops keeps rule 3 and reports ``foundation_top_varies``.

Junction rules v2 (work package E), on the cards of one frame at a time (a detached sub-model
never joins the main building):

5. Column bottoms: a column stands on the column below it (same place — the centre of one inside
   the other's footprint — and the lower top equal to this bottom within ``ELEVATION_TOL_M``); an
   unresolved ``基础顶面`` bottom takes the top of the foundation member it stands on
   (``foundation_top``: the highest of the footings, foundation beams and rafts under its centre,
   so a column on a foundation beam inside a raft stands on the beam), else the top of the raft its
   footprint lies in; a resolved bottom stands on a raft whose top it equals, else on a footing,
   foundation beam, wall or beam whose top equals it. ``supported_by`` names the support; otherwise
   the record says why (``foundation_pending`` when no foundation top is known under it).
6. Column continuity and tops: the column above a column (same place, bottom = this top) takes it
   as ``supported_by`` (a section change is noted); a gap or overlap between the two is reported.
   Every column top must carry a beam or slab whose top is within ``JUNCTION_TOL_MM`` of it.
7. Beam ends: each span end (centre-line end) must stop on a support face — column, wall, wall
   column or beam reaching the beam's height, the end within ``JUNCTION_TOL_MM`` of its footprint
   (inside by no more than that) — preferring the reader's support kind and handles
   (``params.supports``); ``supported_by`` names it. Otherwise the nearest bearing member gives a gap
   (缝隙) or a penetration (穿插); the free end of a cantilever (``XL`` mark) needs no support.
8. Beam top vs slab top: a span with slabs along it (slab edge within half the beam width plus the
   tolerance, top within 0.5 m) must have its top equal to one of their tops (``ELEVATION_TOL_M``);
   with no level difference written that is the floor's slab top, with one it is the written top;
   a mismatch is reported, the written value is kept.
9. Slab edges: every edge of a slab (``>= 300 mm``) needs a beam or wall under it (edge midpoint
   within half the member width plus the tolerance of its axis, member top = slab top within the
   tolerance); ``supported_by`` names them, unsupported edges are reported.
10. Support chain: from rafts and footings upward — a sump through the raft it is part of, a
    foundation beam through the raft hosting it (or a carried end), a column through its support,
    a wall or wall column through its base or wall, a beam when every supported end is carried, a
    slab when half its checked edges are, a stair flight through a carried landing or floor at
    either end, a landing through a carried flight landing on it or a floor beside it, a post-pour
    strip through its slabs — the rest is ``floating``. Same-family pieces overlapping by more than a
    quarter of the smaller footprint and in height are reported (a post-pour strip is no slab, a
    stair flight no landing).

Junction rules for the foundation and detail members (work package F1):

11. A sump is ``part_of`` the raft it lies in (the one its reader names, else the one containing
    its footprint): inside the raft's outline within the tolerance, its rim at the raft top. A
    foundation beam is ``hosted_by`` the raft it lies in: inside the outline, its bottom within the
    raft's thickness. Off the raft or off those levels is reported.
12. Stair flights: each end of a flight (the low end at its bottom level, the high end at its top
    level; the end edge across the flight's drawn width) must land on a landing or a floor (slab or
    raft) whose top equals that level within ``ELEVATION_TOL_M`` and whose outline the edge
    reaches within ``JUNCTION_TOL_MM``; ``supported_by`` names them, a mismatch is reported with the
    nearest candidate's level and plan gap. An end with no landing or floor at its level nearby whose
    section writes a stair beam there (``end_beams``) rests on that beam, which has no plan position
    (no stair plan): ``stair_flight_end_on_unlocated_beam``, the end's support undetermined. A landing
    beside a slab or beam at its own top (within the tolerance) is ``supported_by`` it.
13. A post-pour strip is ``part_of`` the slabs of its floor it lies in (top equal within
    ``ELEVATION_TOL_M``, outlines overlapping); a strip in no slab is reported.

Members standing on beams (work package H3), for any vertical member (column, wall column, wall):

5a. A resolved bottom stands on a beam whose top equals it when its footprint overlaps the beam or
    lies within ``JUNCTION_TOL_MM`` of it (spans are drawn between the faces of the member, the
    beam runs on under it): ``supported_by`` names every such beam (``立在梁上``).
6a. A column top at a view's cut, with a column at the same place starting there (within
    ``ELEVATION_TOL_M``), is continuous (``column_top_capped`` ok, ``continuous``): no beam or slab
    is needed there.
7a. A vertical member standing on a beam end is a load on it, not its support. The beam end under
    it is a joint: it is carried when another beam meets under the same member at the same top
    (``support = "joint"``, ``partners``, ``frames_into`` them), else ``beam_end_unsupported``. In
    the support chain the joint is carried as soon as one of its beams has all its other ends
    carried.
9a. A slab edge is also carried by a beam or wall whose height spans the slab top (a raised edge
    beam), and, with no beam or wall there, by the face of a vertical member it runs along (a
    notch round a column, an edge against a wall: midpoint within the tolerance of the
    footprint, the edge no longer than the footprint along it).
10a. Floating members are grouped through their relations; ``root`` on the issue marks where a
    group's chain breaks (a member with no support relation, else when no member of the group
    reports a missing support itself, its lowest members); the others carry ``root: False``.
Distances compare with ``GEOMETRY_EPS_MM`` over the tolerance (float noise of the registration).
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

from .cards import END_RESOLVED, InstanceCard, VerticalEnd, symbol_elevation, symbol_ref

JUNCTION_TOL_MM = 50.0
GEOMETRY_EPS_MM = 0.5
LEVEL_TOL_M = 0.0005
ELEVATION_TOL_M = 0.020
SLAB_EDGE_MIN_MM = 300.0
BEAM_SLAB_BAND_M = 0.5
NEAREST_MM = 2000.0
OVERLAP_SHARE = 0.25
CELL_MM = 4000.0
BEARING = ("column", "wall_column", "wall", "beam", "foundation_beam")
VERTICAL = ("column", "wall_column", "wall")
ROOTS = ("raft", "footing")
STAIR_FLOORS = ("slab", "raft")
FoundationTop = Callable[[float, float], "Mapping[str, Any] | None"]
_FOUNDATION_LABELS = {"footing": "独立基础", "foundation_beam": "基础梁", "raft": "筏板"}
_POSITION_LABELS = {"point_on_slope": "的坡面上（不在顶台内）", "point_on_edge_tolerance": "的边缘容差内"}

Point = tuple[float, float]


def apply(
    instances: Iterable[InstanceCard],
    vertical: Any,
    *,
    verticals: Callable[[str], Any] | None = None,
    foundation_top: FoundationTop | None = None,
    version: int = 2,
) -> list[dict[str, Any]]:
    """Run the rules in order on the placed cards (an unplaced card is not in the scene and has
    its placement issue already); returns one record per junction checked
    (``{"rule", "component_id", "target", "status": "ok" | "issue", "detail"}``).

    ``verticals``: frame id → that frame's vertical system (default ``vertical`` for every frame);
    ``foundation_top``: the foundation top under a main-frame point, ``(x_mm, y_mm) -> {"status",
    "value_m", "component_id", "basis", "evidence"} | None`` (work package C); ``version`` 1 runs
    the v1 rules only."""

    cards = [card for card in instances if card.plan is not None]
    records: list[dict[str, Any]] = []
    main_frame = getattr(vertical, "frame_id", None)
    by_frame: dict[str, list[InstanceCard]] = defaultdict(list)
    for card in cards:
        by_frame[card.plan.frame_id].append(card)
    for frame, members in by_frame.items():
        frame_vertical = verticals(frame) if verticals is not None else vertical
        hook = foundation_top if frame == main_frame or main_frame is None else None
        records.extend(_frame_rules(members, frame_vertical, hook, version))
    return records


def _frame_rules(cards: list[InstanceCard], vertical: Any, foundation_top: FoundationTop | None, version: int = 2) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    rafts = [card for card in cards if card.family == "raft" and card.plan is not None and card.top.resolved]
    walls = [card for card in cards if card.family == "wall" and card.plan is not None]
    hook = foundation_top if version >= 2 else None
    maps = _maps(cards)
    for card in cards:
        if card.family == "column":
            records.extend(_column_levels(card, vertical))
        elif card.family == "slab":
            records.extend(_slab_level(card, vertical))
    for wall in walls:
        records.append(_on_foundation(wall, rafts, vertical, hook, maps))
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
        records.append(_on_foundation(column, rafts, vertical, hook, maps))
    if version < 2:
        return records
    records.extend(_column_bottoms(cards, rafts, vertical, foundation_top, maps))
    records.extend(_in_raft(cards, rafts))
    records.extend(_stairs(cards))
    records.extend(_strips(cards))
    items = [_item(card) for card in cards]
    index = _Index(item for item in items if item.z is not None)
    by_id = {item.card.component_id: item for item in items}
    records.extend(_column_tops(items, index))
    ends = _beam_ends(items, index)
    records.extend(record for _, record in ends)
    records.extend(_beam_tops(items, index))
    edges = _slab_edges(items, index)
    records.extend(record for _, record in edges)
    records.extend(_support_chain(items, by_id, ends, edges))
    records.extend(_overlaps(items, index))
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


def _on_foundation(card: InstanceCard, rafts: Sequence[InstanceCard], vertical: Any, foundation_top: FoundationTop | None,
                   maps: tuple[dict[str, InstanceCard], dict[str, str]]) -> dict[str, Any]:
    """Walls and wall columns whose bottom is the foundation top: the same rule as columns (rule 5,
    owner ruling on F1 item 7) — the bottom is the top of the foundation member the hook finds
    under the member, the same member at every sampled point (a wall column at its centre, a wall
    at five points along its axis); otherwise, or without the hook, the raft rule (v1)."""

    if foundation_top is None or card.bottom.resolved or not vertical.is_foundation(card.bottom):
        return _on_raft(card, rafts)
    hit = _hook_support(card, _sample_points(card), foundation_top, maps)
    if hit is None:
        return _on_raft(card, rafts)
    rule = f"{card.family}_bottom_on_support"
    if hit.get("varies"):
        card.add_issue("foundation_top_varies", f"墙下基础顶面不一：{hit['varies']}，按筏板规则")
        record = _on_raft(card, rafts)
        record["detail"] = f"{record['detail']}；墙下基础顶面不一".strip("；")
        return record
    value, target, family = hit["value_m"], hit["target"], hit["family"]
    if card.top.resolved and card.top.value_m <= value + LEVEL_TOL_M:
        card.add_issue("top_below_foundation_top", f"顶 {card.top.value_m} 不高于基础顶面 {value:+.3f}")
        return _record(rule, card, target, False, "顶不高于基础顶面", support=family)
    _stand_on(card, hit)
    label = _FOUNDATION_LABELS.get(family, family)
    return _record(rule, card, target, True, f"底 = {label}顶 {value:+.3f}", support=family)


def _sample_points(card: InstanceCard) -> list[Point]:
    plan = card.plan
    if plan.kind == "axis":
        (x0, y0), (x1, y1) = plan.start_mm, plan.end_mm
        return [(x0 + (x1 - x0) * t, y0 + (y1 - y0) * t) for t in (0.1, 0.3, 0.5, 0.7, 0.9)]
    if plan.kind == "point" and plan.point_mm:
        return [tuple(plan.point_mm)]
    return [_centre(plan.footprint())]


def _maps(cards: Sequence[InstanceCard]) -> tuple[dict[str, InstanceCard], dict[str, str]]:
    """Component id → card, and reader id → component id (the hook answers with reader ids)."""

    known = {other.component_id: other for other in cards}
    reader = {str(other.params.get("reader_id")): other.component_id for other in cards if other.params.get("reader_id")}
    return known, reader


def _hook_support(card: InstanceCard, points: Sequence[Point], foundation_top: FoundationTop,
                  maps: tuple[dict[str, InstanceCard], dict[str, str]]) -> dict[str, Any] | None:
    """The foundation member under ``points`` by the hook: ``{"value_m", "target", "family",
    "found"}``, ``{"varies": text}`` when the points stand on different tops, None when the hook
    resolves none of them."""

    known, reader = maps
    hits = []
    for x, y in points:
        found = foundation_top(x, y)
        value = (found or {}).get("value_m")
        if not found or found.get("status") != "resolved" or not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        raw = str(found.get("component_id") or "")
        target = raw if raw in known else reader.get(raw)
        family = known[target].family if target else str(found.get("family") or "foundation")
        hits.append({"value_m": round(float(value), 4), "target": target, "family": family, "found": found})
    if not hits:
        return None
    values = sorted({hit["value_m"] for hit in hits})
    if len(values) > 1 or len(hits) < len(points):
        shown = "、".join(f"{value:+.3f}" for value in values) + ("，部分点下没有基础" if len(hits) < len(points) else "")
        return {"varies": shown}
    return hits[0]


def _stand_on(card: InstanceCard, hit: Mapping[str, Any]) -> None:
    found, target, value = hit["found"], hit["target"], hit["value_m"]
    bottom = card.bottom
    symbol = symbol_ref(target, "top") if target else symbol_elevation(value)
    basis = "junction_on_foundation_top" + (f":{found['basis']}" if found.get("basis") else "")
    card.bottom = VerticalEnd(symbol, END_RESOLVED, value, basis=basis, level_id=bottom.level_id,
                              evidence=(f"was:{bottom.symbol}", *(str(item) for item in found.get("evidence") or ())))
    if target:
        card.relate("supported_by", target)
    label = _FOUNDATION_LABELS.get(hit["family"], hit["family"])
    for note in found.get("issues") or ():
        card.add_issue("foundation_top_position", f"{'柱心' if card.family != 'wall' else '墙'}在{label}{_POSITION_LABELS.get(str(note), str(note))}")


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


# ---------------------------------------------------------------------------- v2: items and index


@dataclass
class _Item:
    card: InstanceCard
    family: str
    ring: list[Point]
    box: tuple[float, float, float, float]
    z: tuple[float, float] | None
    axis: tuple[Point, Point] | None
    width: float

    @property
    def cid(self) -> str:
        return self.card.component_id


def _item(card: InstanceCard) -> _Item:
    plan = card.plan
    ring = [(float(x), float(y)) for x, y in plan.footprint()]
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    axis = (tuple(plan.start_mm), tuple(plan.end_mm)) if plan.kind == "axis" else None
    return _Item(card, card.family, ring, (min(xs), min(ys), max(xs), max(ys)), card.z_range, axis, float(plan.width_mm or 0.0))


class _Index:
    """Items bucketed by plan cells, for neighbour queries by box."""

    def __init__(self, items: Iterable[_Item], cell: float = CELL_MM) -> None:
        self.cell = cell
        self.grid: dict[tuple[int, int], list[_Item]] = defaultdict(list)
        for item in items:
            for key in self._keys(item.box, 0.0):
                self.grid[key].append(item)

    def _keys(self, box: Sequence[float], pad: float) -> Iterable[tuple[int, int]]:
        c = self.cell
        for i in range(math.floor((box[0] - pad) / c), math.floor((box[2] + pad) / c) + 1):
            for j in range(math.floor((box[1] - pad) / c), math.floor((box[3] + pad) / c) + 1):
                yield i, j

    def near(self, box: Sequence[float], pad: float) -> list[_Item]:
        seen: set[int] = set()
        out = []
        for key in self._keys(box, pad):
            for item in self.grid.get(key, ()):
                if id(item) in seen:
                    continue
                seen.add(id(item))
                b = item.box
                if b[0] <= box[2] + pad and box[0] - pad <= b[2] and b[1] <= box[3] + pad and box[1] - pad <= b[3]:
                    out.append(item)
        return out


def _record(rule: str, card: InstanceCard, target: str | None, ok: bool, detail: str, **extra: Any) -> dict[str, Any]:
    return {"rule": rule, "component_id": card.component_id, "target": target, "status": "ok" if ok else "issue", "detail": detail, **extra}


# ---------------------------------------------------------------------------- v2: column and wall bottoms


def _column_bottoms(cards: Sequence[InstanceCard], rafts: Sequence[InstanceCard], vertical: Any,
                    foundation_top: FoundationTop | None, maps: tuple[dict[str, InstanceCard], dict[str, str]] | None = None) -> list[dict[str, Any]]:
    """Rule 5 (columns), plus walls not on a raft standing on the wall, beam or column below."""

    out: list[dict[str, Any]] = []
    columns = [card for card in cards if card.family == "column"]
    bearers = [card for card in cards if card.family in ("wall", "wall_column", "beam", "column", "foundation_beam", "footing")]
    maps = maps or _maps(cards)
    for column in columns:
        ring = column.plan.footprint()
        bottom = column.bottom
        if bottom.resolved:
            below = [other for other in columns if other is not column and other.top.resolved
                     and abs(other.top.value_m - bottom.value_m) <= ELEVATION_TOL_M and _same_place(column, other)]
            if below:
                lower = below[0]
                column.relate("supported_by", lower.component_id)
                out.append(_record("column_continuity", column, lower.component_id, True, _section_change(lower, column)))
                continue
        foundation = not bottom.resolved and vertical.is_foundation(bottom)
        hit = (_hook_support(column, [tuple(column.plan.point_mm)], foundation_top, maps)
               if foundation and foundation_top is not None and column.plan.point_mm else None)
        if hit is not None and not hit.get("varies"):
            value, target, family = hit["value_m"], hit["target"], hit["family"]
            if column.top.resolved and column.top.value_m <= value + LEVEL_TOL_M:
                column.add_issue("top_below_foundation_top", f"顶 {column.top.value_m} 不高于基础顶面 {value:+.3f}")
                out.append(_record("column_bottom_on_support", column, target, False, "顶不高于基础顶面", support=family))
                continue
            _stand_on(column, hit)
            label = _FOUNDATION_LABELS.get(family, family)
            out.append(_record("column_bottom_on_support", column, target, True, f"柱底 = {label}顶 {value:+.3f}", support=family))
            continue
        raft = next((item for item in rafts if _inside(ring, item.plan.footprint(), JUNCTION_TOL_MM)), None)
        if raft is not None and (foundation or (bottom.resolved and abs(bottom.value_m - raft.top.value_m) <= ELEVATION_TOL_M)):
            raft_top = raft.top.value_m
            if foundation:
                if column.top.resolved and column.top.value_m <= raft_top + LEVEL_TOL_M:
                    column.add_issue("top_below_raft_top", f"顶 {column.top.value_m} 不高于筏板顶 {raft_top}")
                    out.append(_record("column_bottom_on_support", column, raft.component_id, False, "顶不高于筏板顶"))
                    continue
                column.bottom = VerticalEnd(symbol_ref(raft.component_id, "top"), END_RESOLVED, raft_top, basis="junction_on_raft_top",
                                            level_id=raft.top.level_id, evidence=(f"was:{bottom.symbol}",))
            column.relate("supported_by", raft.component_id)
            out.append(_record("column_bottom_on_support", column, raft.component_id, True, f"柱底 = 筏板顶 {raft_top}", support="raft"))
            continue
        if foundation:
            column.add_issue("foundation_top_pending", f"柱底 {bottom.symbol} 下没有读到基础（独立基础、基础梁、筏板）")
            out.append(_record("column_bottom_on_support", column, None, False, "柱下没有读到基础", support="foundation_pending"))
            continue
        if not bottom.resolved:
            out.append(_record("column_bottom_on_support", column, None, False, f"柱底 {bottom.symbol} 未解"))
            continue
        hosts = [other for other in bearers if other is not column and other.family != "column" and other.top.resolved
                 and abs(other.top.value_m - bottom.value_m) <= ELEVATION_TOL_M and _reaches(ring, other)]
        if hosts:
            for host in hosts:
                column.relate("supported_by", host.component_id)
            out.append(_record("column_bottom_on_support", column, hosts[0].component_id, True, _standing_detail(hosts), support=hosts[0].family))
            continue
        near = [other for other in columns if other is not column and other.top.resolved and _same_place(column, other)
                and abs(other.top.value_m - bottom.value_m) <= 1.0]
        if near:
            gap = bottom.value_m - min(near, key=lambda other: abs(other.top.value_m - bottom.value_m)).top.value_m
            word = "缝隙" if gap > 0 else "穿插"
            column.add_issue("column_continuity", f"与下柱顶有{word} {abs(gap) * 1000:.0f} mm")
            out.append(_record("column_continuity", column, near[0].component_id, False, f"{word} {abs(gap) * 1000:.0f} mm"))
        column.add_issue("column_bottom_unsupported", f"柱底 {bottom.value_m:+.3f} 下没有柱、墙、梁或基础")
        out.append(_record("column_bottom_on_support", column, None, False, "柱底下没有支承"))
    for wall in (card for card in cards if card.family == "wall" and not card.relations.get("supported_by") and card.bottom.resolved):
        ring = wall.plan.footprint()
        hosts = [other for other in bearers if other is not wall and other.top.resolved
                 and abs(other.top.value_m - wall.bottom.value_m) <= ELEVATION_TOL_M and _reaches(ring, other)]
        for host in hosts:
            wall.relate("supported_by", host.component_id)
        out.append(_record("wall_bottom_on_support", wall, hosts[0].component_id if hosts else None, bool(hosts),
                           _standing_detail(hosts) if hosts else "墙底下没有墙、梁、柱或基础"))
    return out


def _reaches(ring: Sequence[Point], bearer: InstanceCard) -> bool:
    """A vertical member's footprint stands on ``bearer``: overlapping it, or for a beam within
    ``JUNCTION_TOL_MM`` (spans are drawn between column faces; the beam runs on under the member)."""

    tol = JUNCTION_TOL_MM + GEOMETRY_EPS_MM if bearer.family in ("beam", "foundation_beam") else 0.0
    return _touch(ring, bearer.plan.footprint(), tol)


def _standing_detail(hosts: Sequence[InstanceCard]) -> str:
    beams = [host for host in hosts if host.family == "beam"]
    if beams and len(beams) == len(hosts):
        marks = "、".join(sorted({str(host.mark or "梁") for host in beams}))
        return f"立在梁上（{len(beams)} 根梁：{marks}，梁顶 = 底）"
    return f"立在{hosts[0].family}上"


def _same_place(a: InstanceCard, b: InstanceCard) -> bool:
    ra, rb = a.plan.footprint(), b.plan.footprint()
    ca, cb = _centre(ra), _centre(rb)
    return (_point_in(ca, rb) or _distance_to_ring(ca, rb) <= JUNCTION_TOL_MM) or (_point_in(cb, ra) or _distance_to_ring(cb, ra) <= JUNCTION_TOL_MM)


def _section_change(lower: InstanceCard, upper: InstanceCard) -> str:
    def size(card: InstanceCard) -> tuple[int, int]:
        ring = card.plan.footprint()
        xs, ys = [p[0] for p in ring], [p[1] for p in ring]
        return round(max(xs) - min(xs)), round(max(ys) - min(ys))

    a, b = size(lower), size(upper)
    if abs(a[0] - b[0]) <= 10 and abs(a[1] - b[1]) <= 10:
        return "上下柱对接"
    return f"上下柱对接，截面 {a[0]}×{a[1]} → {b[0]}×{b[1]}"


# ---------------------------------------------------------------------------- foundation and detail members


def _in_raft(cards: Sequence[InstanceCard], rafts: Sequence[InstanceCard]) -> list[dict[str, Any]]:
    """Rule 11: sumps ``part_of`` and foundation beams ``hosted_by`` the raft they lie in."""

    out = []
    for card in cards:
        if card.family not in ("sump", "foundation_beam"):
            continue
        relation, rule = ("part_of", "sump_in_raft") if card.family == "sump" else ("hosted_by", "foundation_beam_in_raft")
        ring = card.plan.footprint()
        named = set(card.relations.get(relation, ()))
        raft = next((item for item in rafts if item.component_id in named), None) \
            or next((item for item in rafts if _inside(ring, item.plan.footprint(), JUNCTION_TOL_MM)), None)
        if raft is None:
            card.add_issue(f"{card.family}_off_raft", "不在任何筏板内")
            out.append(_record(rule, card, None, False, "不在任何筏板内"))
            continue
        card.relate(relation, raft.component_id)
        problems = []
        if not _inside(ring, raft.plan.footprint(), JUNCTION_TOL_MM):
            problems.append("平面出了筏板外轮廓")
        raft_z, z = raft.z_range, card.z_range
        if card.family == "sump" and card.top.resolved and abs(card.top.value_m - raft.top.value_m) > ELEVATION_TOL_M:
            problems.append(f"坑口 {card.top.value_m:+.3f} ≠ 筏板顶 {raft.top.value_m:+.3f}")
        if card.family == "foundation_beam" and z is not None and raft_z is not None \
                and not raft_z[0] - ELEVATION_TOL_M <= z[0] <= raft_z[1] + ELEVATION_TOL_M:
            problems.append(f"梁底 {z[0]:+.3f} 不在筏板厚度 {raft_z[0]:+.3f}~{raft_z[1]:+.3f} 内")
        for problem in problems:
            card.add_issue(f"{card.family}_vs_raft", problem)
        out.append(_record(rule, card, raft.component_id, not problems, "；".join(problems) or f"在筏板 {raft.mark or ''} 内".strip()))
    return out


def _part(card: InstanceCard) -> str:
    return str(card.params.get("part") or "")


def _stairs(cards: Sequence[InstanceCard]) -> list[dict[str, Any]]:
    """Rule 12: flight ends on landings or floors; landings beside a floor."""

    out = []
    landings = [card for card in cards if card.family == "stair" and _part(card) == "landing" and card.top.resolved]
    floors = [card for card in cards if card.family in STAIR_FLOORS and card.top.resolved]
    carriers = [card for card in cards if card.family in ("slab", "beam") and card.top.resolved]
    for landing in landings:
        ring = landing.plan.footprint()
        for host in carriers:
            if abs(host.top.value_m - landing.top.value_m) <= ELEVATION_TOL_M and _near_box(ring, host.plan.footprint(), JUNCTION_TOL_MM) \
                    and _touch(ring, host.plan.footprint(), JUNCTION_TOL_MM):
                landing.relate("supported_by", host.component_id)
    for flight in cards:
        if flight.family != "stair" or _part(flight) != "flight" or flight.plan.kind != "axis":
            continue
        if not (flight.bottom.resolved and flight.top.resolved):
            flight.add_issue("stair_flight_levels_unresolved", "梯段两端标高未解")
            out.append(_record("stair_flight_end", flight, None, False, "梯段两端标高未解"))
            continue
        for which, edge, level in (("low", _end_edge(flight, "start"), flight.bottom.value_m), ("high", _end_edge(flight, "end"), flight.top.value_m)):
            near = [card for card in (*landings, *floors) if card is not flight and _near_box(edge, card.plan.footprint(), NEAREST_MM)]
            hosts = [card for card in near if abs(card.top.value_m - level) <= ELEVATION_TOL_M and _touch(edge, card.plan.footprint(), JUNCTION_TOL_MM)]
            word = "低端" if which == "low" else "高端"
            if hosts:
                hosts.sort(key=lambda card: (card.family != "stair", card.component_id))
                for host in hosts:
                    flight.relate("supported_by", host.component_id)
                landing = "平台" if hosts[0].family == "stair" else "楼面"
                out.append(_record("stair_flight_end", flight, hosts[0].component_id, True, f"{word} {level:+.3f} 落在{landing}上", end=which,
                                   support=hosts[0].family))
                if all(host.z_range is None for host in hosts):
                    flight.add_issue("stair_flight_end_on_undrawn_landing",
                                     f"{word} {level:+.3f} 落在平台上；这块平台图上只有顶面标高，没有板厚，未画（见未画出清单）", end=which)
                continue
            gaps = sorted(((_ring_gap(edge, card.plan.footprint()), abs(card.top.value_m - level), card) for card in near),
                          key=lambda item: (item[1] > ELEVATION_TOL_M, item[0], item[1]))
            if gaps:
                gap, dz, card = gaps[0]
                lead = "同标高的平台或楼面没接上" if dz <= ELEVATION_TOL_M else "没有同标高的平台或楼面"
                detail = f"{word} {level:+.3f} {lead}；最近 {card.family} 顶 {card.top.value_m:+.3f}，平面距 {gap:.0f} mm，高差 {dz * 1000:.0f} mm"
                target = card.component_id
            else:
                detail, target = f"{word} {level:+.3f} 在 {NEAREST_MM / 1000:.0f} m 内没有平台或楼面", None
            beam = (flight.params.get("end_beams") or {}).get(which) if isinstance(flight.params.get("end_beams"), Mapping) else None
            if beam and not (gaps and gaps[0][1] <= ELEVATION_TOL_M):
                head = f"{word} {level:+.3f} "
                detail = (f"{head}按剖面落在梯梁 {beam} 上；结构图没有楼梯平面，梯梁只有剖面与截面详图，平面位置未定，未建模，"
                          f"这一端的落点待定（{detail.removeprefix(head)}）")
                flight.add_issue("stair_flight_end_on_unlocated_beam", detail, end=which)
                out.append(_record("stair_flight_end", flight, target, False, detail, end=which, support="stair_beam_unlocated", beam=beam))
                continue
            if beam:
                detail += f"；剖面上这一端写着梯梁 {beam}（梯梁只有剖面与截面详图，没有平面位置，未建模）"
            flight.add_issue("stair_flight_end_unsupported", detail, end=which)
            out.append(_record("stair_flight_end", flight, target, False, detail, end=which, support=""))
    return out


def _end_edge(card: InstanceCard, which: str) -> list[Point]:
    start, end = card.plan.start_mm, card.plan.end_mm
    length = math.dist(start, end) or 1.0
    nx, ny = -(end[1] - start[1]) / length, (end[0] - start[0]) / length
    half = float(card.plan.width_mm or 0.0) / 2.0
    x, y = start if which == "start" else end
    return [(x + nx * half, y + ny * half), (x - nx * half, y - ny * half)]


def _strips(cards: Sequence[InstanceCard]) -> list[dict[str, Any]]:
    """Rule 13: a post-pour strip is part of the slabs of its floor it lies in."""

    out = []
    slabs = [card for card in cards if card.family == "slab" and card.top.resolved]
    for strip in cards:
        if strip.family != "post_pour_strip":
            continue
        if not strip.top.resolved:
            strip.add_issue("strip_top_unresolved", "后浇带板面标高未解")
            out.append(_record("strip_in_slab", strip, None, False, "板面标高未解"))
            continue
        ring = strip.plan.footprint()
        hosts = [slab for slab in slabs if abs(slab.top.value_m - strip.top.value_m) <= ELEVATION_TOL_M
                 and _near_box(ring, slab.plan.footprint(), 0.0) and _overlap_area(ring, slab.plan.footprint()) > 0.0]
        for slab in hosts:
            strip.relate("part_of", slab.component_id)
        if not hosts:
            strip.add_issue("strip_no_slab", f"{strip.top.value_m:+.3f} 楼面没有与后浇带重叠的板")
        out.append(_record("strip_in_slab", strip, hosts[0].component_id if hosts else None, bool(hosts),
                           f"并入同板面 {len(hosts)} 块板" if hosts else "所在楼面没有与之重叠的板"))
    return out


def _near_box(a: Sequence[Point], b: Sequence[Point], pad: float) -> bool:
    return (min(p[0] for p in a) - pad <= max(p[0] for p in b) and min(p[0] for p in b) <= max(p[0] for p in a) + pad
            and min(p[1] for p in a) - pad <= max(p[1] for p in b) and min(p[1] for p in b) <= max(p[1] for p in a) + pad)


def _ring_gap(a: Sequence[Point], b: Sequence[Point]) -> float:
    if _touch(a, b, 0.0):
        return 0.0
    return min(min(_distance_to_ring(point, b) for point in a), min(_distance_to_ring(point, a) for point in b) if len(a) > 1 else math.inf)


# ---------------------------------------------------------------------------- v2: column tops


def _column_tops(items: Sequence[_Item], index: _Index) -> list[dict[str, Any]]:
    out = []
    tol_m = JUNCTION_TOL_MM / 1000.0
    for item in items:
        if item.family not in ("column", "wall_column") or item.z is None:
            continue
        top = item.z[1]
        caps = [other for other in index.near(item.box, JUNCTION_TOL_MM)
                if other.family in ("beam", "slab", "raft") and other.z is not None and abs(other.z[1] - top) <= tol_m
                and _touch(item.ring, other.ring, JUNCTION_TOL_MM)]
        if caps:
            cap = min(caps, key=lambda other: (bool(other.card.params.get("indicative")), abs(other.z[1] - top)))
            if cap.card.params.get("indicative"):
                out.append(_record("column_top_capped", item.card, cap.cid, True, f"柱顶接{cap.family}（示意）", indicative=True))
            else:
                out.append(_record("column_top_capped", item.card, cap.cid, True, f"柱顶接{cap.family}"))
            continue
        above = [other for other in index.near(item.box, JUNCTION_TOL_MM) if other.family in ("column", "wall_column") and other is not item
                 and other.z is not None and other.z[0] > item.z[0] and _same_place(item.card, other.card) and abs(other.z[0] - top) <= 1.0]
        detail = "柱顶没有同标高的梁或板"
        if above:
            nearest = min(above, key=lambda other: abs(other.z[0] - top))
            gap = nearest.z[0] - top
            if abs(gap) <= ELEVATION_TOL_M:
                out.append(_record("column_top_capped", item.card, nearest.cid, True, f"柱顶在视图分段处，上接 {nearest.card.mark or '柱'}（连续）",
                                   continuous=True))
                continue
            word = "缝隙" if gap > 0 else "穿插"
            item.card.add_issue("column_continuity", f"与上柱底有{word} {abs(gap) * 1000:.0f} mm")
            out.append(_record("column_continuity", item.card, nearest.cid, False, f"{word} {abs(gap) * 1000:.0f} mm"))
        item.card.add_issue("column_top_free", detail)
        out.append(_record("column_top_capped", item.card, None, False, detail))
    return out


# ---------------------------------------------------------------------------- v2: beam ends and tops


_KIND_FAMILIES = {"column": ("column", "wall_column"), "wall": ("wall", "wall_column"), "beam": ("beam", "foundation_beam")}


def _beam_ends(items: Sequence[_Item], index: _Index) -> list[tuple[tuple[str, str, set[str] | None], dict[str, Any]]]:
    """Rule 7; each entry ``((beam id, end, host ids or None for a free cantilever end), record)``."""

    out = []
    tol = JUNCTION_TOL_MM
    for beam in items:
        if beam.family not in ("beam", "foundation_beam") or beam.axis is None or beam.z is None:
            continue
        supports = {entry.get("end"): entry for entry in beam.card.params.get("supports") or () if entry.get("relation") == "supported_by"}
        cantilever = str(beam.card.mark or "").upper().startswith("XL")
        for which, point in (("start", beam.axis[0]), ("end", beam.axis[1])):
            meta = supports.get(which) or {}
            kind = meta.get("kind")
            preferred = set(meta.get("component_ids") or ())
            hosts: list[tuple[tuple[int, int, int, float], float, _Item]] = []
            nearest: tuple[float, _Item] | None = None
            for other in index.near((point[0], point[1], point[0], point[1]), NEAREST_MM):
                if other is beam or other.family not in BEARING or other.z is None or (beam.family == "beam" and _carried_by(other, beam)):
                    continue
                overlap = _z_overlap(beam.z, other.z)
                if overlap <= -tol / 1000.0:
                    continue
                d = _signed_distance(point, other.ring)
                if d <= tol + GEOMETRY_EPS_MM:
                    rank = (0 if other.cid in preferred else 1, 0 if other.family in _KIND_FAMILIES.get(kind, ()) else 1,
                            0 if overlap > tol / 1000.0 else 1, abs(d))
                    hosts.append((rank, d, other))
                elif nearest is None or d < nearest[0]:
                    nearest = (d, other)
            if hosts:
                rank, d, host = min(hosts, key=lambda entry: entry[0])
                beam.card.relate("supported_by", host.cid)
                ok = d >= -(tol + GEOMETRY_EPS_MM)
                detail = f"落在{host.family}上" + ("" if ok else f"，穿插 {-d:.0f} mm")
                if not ok:
                    beam.card.add_issue("beam_end_penetrates", f"{which} 端伸进{host.family} {-d:.0f} mm", end=which)
                out.append(((beam.cid, which, {entry[2].cid for entry in hosts}),
                            _record("beam_end_on_support", beam.card, host.cid, ok, detail, end=which, gap_mm=round(max(d, -9999.0), 1), support=host.family)))
                continue
            if cantilever and kind in (None, "free"):
                out.append(((beam.cid, which, None), _record("beam_end_on_support", beam.card, None, True, "悬挑端", end=which, support="free")))
                continue
            joint = _joint(beam, point, index) if beam.family == "beam" else None
            if joint is not None:
                member, partners = joint
                label = member.card.mark or member.family
                if partners:
                    for partner in partners:
                        beam.card.relate("frames_into", partner.cid)
                    detail = f"梁上柱节点：在 {label} 下与 {len(partners)} 根梁相接（{'、'.join(sorted({str(p.card.mark or '梁') for p in partners}))}）"
                    out.append(((beam.cid, which, {f"joint:{member.cid}"}),
                                _record("beam_end_on_support", beam.card, partners[0].cid, True, detail, end=which, support="joint",
                                        joint=member.cid, partners=[p.cid for p in partners])))
                    continue
                detail = f"端部在 {label}（立在梁上）下，没有其它梁相接"
                beam.card.add_issue("beam_end_unsupported", f"{which} 端{detail}", end=which)
                out.append(((beam.cid, which, set()), _record("beam_end_on_support", beam.card, member.cid, False, detail, end=which, support="joint")))
                continue
            if nearest is not None:
                detail = f"缝隙 {nearest[0]:.0f} mm 到{nearest[1].family}"
                target = nearest[1].cid
            else:
                detail, target = f"{NEAREST_MM / 1000:.0f} m 内没有支承构件", None
            beam.card.add_issue("beam_end_unsupported", f"{which} 端{detail}（读取器支座：{kind or '—'}）", end=which)
            out.append(((beam.cid, which, set()), _record("beam_end_on_support", beam.card, target, False, detail, end=which, support=kind or "")))
    return out


def _carried_by(member: _Item, beam: _Item) -> bool:
    """``member`` is a vertical member starting at ``beam``'s top (standing on it): a load on the
    beam, not a support for it."""

    return member.family in VERTICAL and member.z is not None and beam.z is not None and member.z[0] >= beam.z[1] - ELEVATION_TOL_M


def _joint(beam: _Item, point: Point, index: _Index) -> tuple[_Item, list[_Item]] | None:
    """The vertical member standing on this beam end (bottom at the beam top, the end within
    ``JUNCTION_TOL_MM`` of its footprint) and the other beams meeting under it at the same top."""

    tol = JUNCTION_TOL_MM + GEOMETRY_EPS_MM
    members = [other for other in index.near((point[0], point[1], point[0], point[1]), tol)
               if other.family in VERTICAL and other.z is not None and abs(other.z[0] - beam.z[1]) <= ELEVATION_TOL_M
               and _signed_distance(point, other.ring) <= tol]
    if not members:
        return None
    member = min(members, key=lambda other: _signed_distance(point, other.ring))
    partners = [other for other in index.near(member.box, tol) if other is not beam and other.family == beam.family
                and other.axis is not None and other.z is not None and abs(other.z[1] - beam.z[1]) <= ELEVATION_TOL_M
                and _touch(member.ring, other.ring, tol)]
    return member, partners


def _beam_tops(items: Sequence[_Item], index: _Index) -> list[dict[str, Any]]:
    """Rule 8."""

    out = []
    for beam in items:
        if beam.family != "beam" or beam.axis is None or beam.z is None:
            continue
        reach = beam.width / 2.0 + JUNCTION_TOL_MM
        tops = []
        for slab in index.near(beam.box, reach):
            if slab.family != "slab" or slab.z is None or abs(slab.z[1] - beam.z[1]) > BEAM_SLAB_BAND_M:
                continue
            if any(_point_segment(_mid(a, b), *beam.axis) <= reach for a, b in _edges(slab.ring) if math.dist(a, b) >= SLAB_EDGE_MIN_MM):
                tops.append((slab.z[1], slab.cid))
        if not tops:
            continue
        written = beam.card.top.offset_mm
        match = [cid for value, cid in tops if abs(value - beam.z[1]) <= ELEVATION_TOL_M]
        basis = f"注写标高差 {written:+.0f} mm" if written else "无标高差注写"
        if match:
            out.append(_record("beam_top_vs_slab_top", beam.card, match[0], True, f"{basis}，梁顶 = 板顶 {beam.z[1]:+.3f}"))
            continue
        shown = "、".join(sorted({f"{value:+.3f}" for value, _ in tops}))
        beam.card.add_issue("beam_top_vs_slab_top", f"{basis}：梁顶 {beam.z[1]:+.3f} 与两侧板顶 {shown} 都不相等")
        out.append(_record("beam_top_vs_slab_top", beam.card, tops[0][1], False, f"{basis}：梁顶 {beam.z[1]:+.3f}，板顶 {shown}"))
    return out


# ---------------------------------------------------------------------------- v2: slab edges


def _slab_edges(items: Sequence[_Item], index: _Index) -> list[tuple[tuple[str, list[set[str]]], dict[str, Any]]]:
    """Rule 9; each entry ``((slab id, host ids per checked edge), record)``."""

    out = []
    tol_m = JUNCTION_TOL_MM / 1000.0
    for slab in items:
        if slab.family != "slab" or slab.z is None:
            continue
        near = [other for other in index.near(slab.box, 1000.0)
                if other.family in ("beam", "wall") and other.axis is not None and other.z is not None
                and (abs(other.z[1] - slab.z[1]) <= tol_m or other.z[0] < slab.z[1] - tol_m <= other.z[1])]
        faces = [other for other in index.near(slab.box, JUNCTION_TOL_MM)
                 if other.family in VERTICAL and other.z is not None and other.z[0] < slab.z[1] - tol_m <= other.z[1]]
        groups: list[set[str]] = []
        missing: list[str] = []
        for a, b in _edges(slab.ring):
            if math.dist(a, b) < SLAB_EDGE_MIN_MM:
                continue
            mid = _mid(a, b)
            hosts = {other.cid for other in near if _point_segment(mid, *other.axis) <= other.width / 2.0 + JUNCTION_TOL_MM}
            if not hosts:
                hosts = {other.cid for other in faces if _along_face(a, b, other.ring)}
            groups.append(hosts)
            if not hosts:
                missing.append(f"({mid[0]:.0f}, {mid[1]:.0f})")
        if not groups:
            continue
        for hosts in groups:
            for cid in sorted(hosts):
                slab.card.relate("supported_by", cid)
        held = sum(1 for hosts in groups if hosts)
        if missing:
            slab.card.add_issue("slab_edge_unsupported", f"{len(missing)}/{len(groups)} 条边下没有梁或墙：中点 " + "、".join(missing[:6]))
        out.append(((slab.cid, groups), _record("slab_edges_on_support", slab.card, None, not missing, f"{held}/{len(groups)} 条边有梁或墙承托",
                                                edges=len(groups), supported=held)))
    return out


def _along_face(a: Point, b: Point, ring: Sequence[Point]) -> bool:
    """The slab edge ``a``–``b`` runs along a face of the vertical member ``ring`` (a notch round a
    column, an edge against a wall): its midpoint within ``JUNCTION_TOL_MM`` of the footprint and
    the edge no longer than the footprint's extent along it plus the tolerance at both ends."""

    tol = JUNCTION_TOL_MM + GEOMETRY_EPS_MM
    if _distance_to_ring(_mid(a, b), ring) > tol:
        return False
    length = math.dist(a, b)
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    along = [p[0] * ux + p[1] * uy for p in ring]
    return length <= max(along) - min(along) + 2 * tol


# ---------------------------------------------------------------------------- v2: support chain and overlaps


def _support_chain(items: Sequence[_Item], by_id: Mapping[str, _Item], ends: Sequence[Any], edges: Sequence[Any]) -> list[dict[str, Any]]:
    """Rule 10: grounded from the foundation up; one record per drawn member."""

    drawn = [item for item in items if item.z is not None]
    grounded = {item.cid for item in drawn if item.family in ROOTS and item.card.bottom.resolved}
    needs: dict[str, tuple[str, list[set[str]]]] = {}
    beam_ends: dict[str, list[set[str]]] = defaultdict(list)
    joints: dict[str, set[str]] = defaultdict(set)
    for (cid, _which, hosts), record in ends:
        if hosts is not None:
            beam_ends[cid].append(hosts)
        if record.get("joint") and record["status"] == "ok":
            joints[f"joint:{record['joint']}"].update({cid, *record.get("partners", ())})
    landed: dict[str, set[str]] = defaultdict(set)
    for item in drawn:
        if item.family == "stair" and _part(item.card) == "flight":
            for cid in item.card.relations.get("supported_by", ()):
                landed[cid].add(item.cid)
    for item in drawn:
        if item.cid in grounded:
            continue
        relations = item.card.relations
        if item.family in ("column", "wall", "wall_column", "stair"):
            needs[item.cid] = ("any", [set(relations.get("supported_by", ())) | set(relations.get("part_of", ())) | landed.get(item.cid, set())])
        elif item.family in ("sump", "post_pour_strip"):
            needs[item.cid] = ("any", [set(relations.get("part_of", ()))])
        elif item.family == "foundation_beam":
            needs[item.cid] = ("any", [set(relations.get("hosted_by", ())) | set(relations.get("supported_by", ()))])
        elif item.family in ("beam", "wall_beam"):
            needs[item.cid] = ("all", beam_ends.get(item.cid, []))
    for (cid, groups), _record_ in edges:
        needs[cid] = ("half", groups)
    changed = True
    while changed:
        changed = False
        for joint, beams in joints.items():
            if joint in grounded:
                continue
            for cid in beams:
                others = [group for group in beam_ends.get(cid, []) if joint not in group]
                if others and all(group & grounded for group in others):
                    grounded.add(joint)
                    changed = True
                    break
        for cid, (rule, groups) in needs.items():
            if cid in grounded or not groups:
                continue
            carried = [bool(group & grounded) for group in groups]
            if (rule == "half" and sum(carried) * 2 >= len(carried)) or (rule != "half" and all(carried)):
                grounded.add(cid)
                changed = True
    floating = [item for item in drawn if item.cid not in grounded]
    roots = _floating_roots(floating)
    out = []
    for item in drawn:
        ok = item.cid in grounded
        if not ok:
            size = roots[item.cid]
            root = size > 0
            detail = "支承链没有落到基础（筏板、独立基础）" + (f"；同组 {size} 件浮空，这里是组内最低处" if size > 1 else "")
            item.card.add_issue("floating", detail if root else "支承链没有落到基础：支承它的构件浮空（断点在组内另有问题或最低处）", root=root)
        out.append(_record("support_chain", item.card, None, ok, "落到基础" if ok else "浮空"))
    return out


SUPPORT_ISSUES = frozenset({
    "beam_end_unsupported", "column_bottom_unsupported", "slab_edge_unsupported", "stair_flight_end_unsupported",
    "stair_flight_end_on_unlocated_beam",
    "foundation_top_pending", "wall_column_no_wall", "strip_no_slab", "column_continuity", "top_below_foundation_top",
    "top_below_raft_top", "foundation_top_varies", "landing_unsupported",
})


def _floating_roots(floating: Sequence[_Item]) -> dict[str, int]:
    """Floating member id → the size of its floating group where the chain breaks there, else 0.
    Groups join floating members through their relations. A member with no support relation is
    where the chain breaks; so are the lowest members of a group none of whose members reports a
    missing support itself (a support issue, ``SUPPORT_ISSUES``) — a closed group such as columns
    on ground beams that stand on nothing drawn."""

    ids = {item.cid for item in floating}
    parent = {cid: cid for cid in ids}

    def find(cid: str) -> str:
        while parent[cid] != cid:
            parent[cid] = parent[parent[cid]]
            cid = parent[cid]
        return cid

    for item in floating:
        for targets in item.card.relations.values():
            for target in targets:
                if target in ids:
                    parent[find(item.cid)] = find(target)
    groups: dict[str, list[_Item]] = defaultdict(list)
    for item in floating:
        groups[find(item.cid)].append(item)
    out = {}
    for members in groups.values():
        explained = any(issue.get("code") in SUPPORT_ISSUES for item in members for issue in item.card.issues)
        lowest = min(item.z[0] for item in members)
        for item in members:
            alone = not any(item.card.relations.get(kind) for kind in ("supported_by", "part_of", "hosted_by", "frames_into"))
            out[item.cid] = len(members) if alone or (not explained and item.z[0] <= lowest + ELEVATION_TOL_M) else 0
    return out


def _overlaps(items: Sequence[_Item], index: _Index) -> list[dict[str, Any]]:
    out = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if item.z is None:
            continue
        for other in index.near(item.box, 0.0):
            if other is item or other.family != item.family or _part(other.card) != _part(item.card) or other.z is None:
                continue
            key = tuple(sorted((item.cid, other.cid)))
            if key in seen:
                continue
            seen.add(key)
            if _z_overlap(item.z, other.z) <= 0.05:
                continue
            common = _overlap_area(item.ring, other.ring)
            smaller = min(_area(item.ring), _area(other.ring)) or 1e-9
            if common / smaller > OVERLAP_SHARE:
                item.card.add_issue("overlap_same_family", f"与 {other.cid} 重叠 {common / smaller:.0%}")
                out.append(_record("overlap_same_family", item.card, other.cid, False, f"重叠 {common / smaller:.0%}"))
    return out


# ---------------------------------------------------------------------------- v2 geometry


def _z_overlap(a: tuple[float, float], b: tuple[float, float]) -> float:
    return min(a[1], b[1]) - max(a[0], b[0])


def _signed_distance(point: Point, ring: Sequence[Point]) -> float:
    d = _distance_to_ring(point, ring)
    return -d if _point_in(point, ring) else d


def _centre(ring: Sequence[Point]) -> Point:
    return sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring)


def _mid(a: Point, b: Point) -> Point:
    return (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0


def _edges(ring: Sequence[Point]) -> Iterable[tuple[Point, Point]]:
    for i in range(len(ring)):
        yield ring[i], ring[(i + 1) % len(ring)]


def _area(ring: Sequence[Point]) -> float:
    return abs(sum(ring[i][0] * ring[(i + 1) % len(ring)][1] - ring[(i + 1) % len(ring)][0] * ring[i][1] for i in range(len(ring)))) / 2.0


def _convex(ring: Sequence[Point]) -> bool:
    signs = set()
    n = len(ring)
    for i in range(n):
        a, b, c = ring[i], ring[(i + 1) % n], ring[(i + 2) % n]
        cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
        if abs(cross) > 1e-6:
            signs.add(cross > 0)
    return len(signs) <= 1


def _clip(subject: Sequence[Point], clip: Sequence[Point]) -> list[Point]:
    def inside(p: Point, a: Point, b: Point, sign: float) -> bool:
        return sign * ((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])) >= 0

    def cut(p: Point, q: Point, a: Point, b: Point) -> Point:
        x1, y1, x2, y2 = p[0], p[1], q[0], q[1]
        x3, y3, x4, y4 = a[0], a[1], b[0], b[1]
        den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
        if abs(den) < 1e-12:
            return q
        t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
        return x1 + t * (x2 - x1), y1 + t * (y2 - y1)

    orientation = sum(clip[i][0] * clip[(i + 1) % len(clip)][1] - clip[(i + 1) % len(clip)][0] * clip[i][1] for i in range(len(clip)))
    sign = 1.0 if orientation >= 0 else -1.0
    output = list(subject)
    for a, b in _edges(clip):
        if not output:
            break
        current, output = output, []
        for i, p in enumerate(current):
            q = current[(i + 1) % len(current)]
            if inside(q, a, b, sign):
                if not inside(p, a, b, sign):
                    output.append(cut(p, q, a, b))
                output.append(q)
            elif inside(p, a, b, sign):
                output.append(cut(p, q, a, b))
    return output


def _overlap_area(p: Sequence[Point], q: Sequence[Point]) -> float:
    if _convex(p) and _convex(q):
        clipped = _clip(p, q)
        return _area(clipped) if len(clipped) >= 3 else 0.0
    x0, y0 = max(min(a[0] for a in p), min(b[0] for b in q)), max(min(a[1] for a in p), min(b[1] for b in q))
    x1, y1 = min(max(a[0] for a in p), max(b[0] for b in q)), min(max(a[1] for a in p), max(b[1] for b in q))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    steps = 16
    sx, sy = (x1 - x0) / steps, (y1 - y0) / steps
    hits = sum(1 for i in range(steps) for j in range(steps)
               if _point_in((x0 + (i + 0.5) * sx, y0 + (j + 0.5) * sy), p) and _point_in((x0 + (i + 0.5) * sx, y0 + (j + 0.5) * sy), q))
    return hits * sx * sy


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
