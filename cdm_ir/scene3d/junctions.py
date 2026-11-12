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

Junction rules v2 (work package E), on the cards of one frame at a time (a detached sub-model
never joins the main building):

5. Column bottoms: a column stands on the column below it (same place — the centre of one inside
   the other's footprint — and the lower top equal to this bottom within ``ELEVATION_TOL_M``), else
   on a raft (footprint inside the raft; an unresolved ``基础顶面`` bottom takes the raft top as for
   walls), else on the foundation top under it (``foundation_top``, work package C), else on a wall
   or beam whose top equals the bottom. ``supported_by`` names the support; otherwise the record
   says why (``foundation_pending`` when the foundation top is C's to give).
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
10. Support chain: from rafts, footings, sumps and foundation beams upward — a column through its
    support, a wall or wall column through its base or wall, a beam when every supported end is
    carried, a slab when half its checked edges are — the rest is ``floating``. Same-family pieces
    overlapping by more than a quarter of the smaller footprint and in height are reported.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

from .cards import END_RESOLVED, InstanceCard, VerticalEnd, symbol_elevation, symbol_ref

JUNCTION_TOL_MM = 50.0
LEVEL_TOL_M = 0.0005
ELEVATION_TOL_M = 0.020
SLAB_EDGE_MIN_MM = 300.0
BEAM_SLAB_BAND_M = 0.5
NEAREST_MM = 2000.0
OVERLAP_SHARE = 0.25
CELL_MM = 4000.0
BEARING = ("column", "wall_column", "wall", "beam", "foundation_beam")
ROOTS = ("raft", "footing", "sump", "foundation_beam")
FoundationTop = Callable[[float, float], "Mapping[str, Any] | None"]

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
    if version < 2:
        return records
    records.extend(_column_bottoms(cards, rafts, vertical, foundation_top))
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
                    foundation_top: FoundationTop | None) -> list[dict[str, Any]]:
    """Rule 5 (columns), plus walls not on a raft standing on the wall, beam or column below."""

    out: list[dict[str, Any]] = []
    columns = [card for card in cards if card.family == "column"]
    bearers = [card for card in cards if card.family in ("wall", "wall_column", "beam", "column", "foundation_beam")]
    reader = {str(card.params.get("reader_id")): card.component_id for card in cards if card.params.get("reader_id")}
    known = {card.component_id for card in cards}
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
        raft = next((item for item in rafts if _inside(ring, item.plan.footprint(), JUNCTION_TOL_MM)), None)
        foundation = not bottom.resolved and vertical.is_foundation(bottom)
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
            found = foundation_top(*column.plan.point_mm) if foundation_top is not None and column.plan.point_mm else None
            value = (found or {}).get("value_m")
            if found and found.get("status") == "resolved" and isinstance(value, (int, float)) and not isinstance(value, bool):
                raw = str(found.get("component_id") or "")
                target = raw if raw in known else reader.get(raw)
                symbol = symbol_ref(target, "top") if target else symbol_elevation(float(value))
                basis = "junction_on_foundation_top" + (f":{found['basis']}" if found.get("basis") else "")
                column.bottom = VerticalEnd(symbol, END_RESOLVED, round(float(value), 4), basis=basis, level_id=bottom.level_id,
                                            evidence=(f"was:{bottom.symbol}", *(str(item) for item in found.get("evidence") or ())))
                if target:
                    column.relate("supported_by", target)
                out.append(_record("column_bottom_on_support", column, target, True, f"柱底 = 基础顶面 {float(value):+.3f}", support="foundation"))
                continue
            column.add_issue("foundation_top_pending", f"柱底 {bottom.symbol} 待基础顶面（独立基础，C 包）给出")
            out.append(_record("column_bottom_on_support", column, None, False, "基础顶面待 C 包", support="foundation_pending"))
            continue
        if not bottom.resolved:
            out.append(_record("column_bottom_on_support", column, None, False, f"柱底 {bottom.symbol} 未解"))
            continue
        hosts = [other for other in bearers if other is not column and other.family != "column" and other.top.resolved
                 and abs(other.top.value_m - bottom.value_m) <= ELEVATION_TOL_M and _touch(ring, other.plan.footprint(), 0.0)]
        if hosts:
            for host in hosts:
                column.relate("supported_by", host.component_id)
            out.append(_record("column_bottom_on_support", column, hosts[0].component_id, True, f"立在{hosts[0].family}上", support=hosts[0].family))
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
                 and abs(other.top.value_m - wall.bottom.value_m) <= ELEVATION_TOL_M and _touch(ring, other.plan.footprint(), 0.0)]
        for host in hosts:
            wall.relate("supported_by", host.component_id)
        out.append(_record("wall_bottom_on_support", wall, hosts[0].component_id if hosts else None, bool(hosts),
                           f"立在{hosts[0].family}上" if hosts else "墙底下没有墙、梁、柱或基础"))
    return out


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
            cap = min(caps, key=lambda other: abs(other.z[1] - top))
            out.append(_record("column_top_capped", item.card, cap.cid, True, f"柱顶接{cap.family}"))
            continue
        above = [other for other in index.near(item.box, JUNCTION_TOL_MM) if other.family == item.family and other is not item
                 and other.z is not None and other.z[0] > item.z[0] and _same_place(item.card, other.card) and abs(other.z[0] - top) <= 1.0]
        detail = "柱顶没有同标高的梁或板"
        if above:
            gap = min((other.z[0] - top for other in above), key=abs)
            if abs(gap) > ELEVATION_TOL_M:
                word = "缝隙" if gap > 0 else "穿插"
                item.card.add_issue("column_continuity", f"与上柱底有{word} {abs(gap) * 1000:.0f} mm")
                out.append(_record("column_continuity", item.card, above[0].cid, False, f"{word} {abs(gap) * 1000:.0f} mm"))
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
                if other is beam or other.family not in BEARING or other.z is None:
                    continue
                overlap = _z_overlap(beam.z, other.z)
                if overlap <= -tol / 1000.0:
                    continue
                d = _signed_distance(point, other.ring)
                if d <= tol:
                    rank = (0 if other.cid in preferred else 1, 0 if other.family in _KIND_FAMILIES.get(kind, ()) else 1,
                            0 if overlap > tol / 1000.0 else 1, abs(d))
                    hosts.append((rank, d, other))
                elif nearest is None or d < nearest[0]:
                    nearest = (d, other)
            if hosts:
                rank, d, host = min(hosts, key=lambda entry: entry[0])
                beam.card.relate("supported_by", host.cid)
                ok = d >= -tol
                detail = f"落在{host.family}上" + ("" if ok else f"，穿插 {-d:.0f} mm")
                if not ok:
                    beam.card.add_issue("beam_end_penetrates", f"{which} 端伸进{host.family} {-d:.0f} mm", end=which)
                out.append(((beam.cid, which, {entry[2].cid for entry in hosts}),
                            _record("beam_end_on_support", beam.card, host.cid, ok, detail, end=which, gap_mm=round(max(d, -9999.0), 1), support=host.family)))
                continue
            if cantilever and kind in (None, "free"):
                out.append(((beam.cid, which, None), _record("beam_end_on_support", beam.card, None, True, "悬挑端", end=which, support="free")))
                continue
            if nearest is not None:
                detail = f"缝隙 {nearest[0]:.0f} mm 到{nearest[1].family}"
                target = nearest[1].cid
            else:
                detail, target = f"{NEAREST_MM / 1000:.0f} m 内没有支承构件", None
            beam.card.add_issue("beam_end_unsupported", f"{which} 端{detail}（读取器支座：{kind or '—'}）", end=which)
            out.append(((beam.cid, which, set()), _record("beam_end_on_support", beam.card, target, False, detail, end=which, support=kind or "")))
    return out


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
                if other.family in ("beam", "wall") and other.axis is not None and other.z is not None and abs(other.z[1] - slab.z[1]) <= tol_m]
        groups: list[set[str]] = []
        missing: list[str] = []
        for a, b in _edges(slab.ring):
            if math.dist(a, b) < SLAB_EDGE_MIN_MM:
                continue
            mid = _mid(a, b)
            hosts = {other.cid for other in near if _point_segment(mid, *other.axis) <= other.width / 2.0 + JUNCTION_TOL_MM}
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


# ---------------------------------------------------------------------------- v2: support chain and overlaps


def _support_chain(items: Sequence[_Item], by_id: Mapping[str, _Item], ends: Sequence[Any], edges: Sequence[Any]) -> list[dict[str, Any]]:
    """Rule 10: grounded from the foundation up; one record per drawn member."""

    drawn = [item for item in items if item.z is not None]
    grounded = {item.cid for item in drawn if item.family in ROOTS and item.card.bottom.resolved}
    needs: dict[str, tuple[str, list[set[str]]]] = {}
    beam_ends: dict[str, list[set[str]]] = defaultdict(list)
    for (cid, _which, hosts), _record_ in ends:
        if hosts is not None:
            beam_ends[cid].append(hosts)
    for item in drawn:
        if item.cid in grounded:
            continue
        relations = item.card.relations
        if item.family in ("column", "wall", "wall_column", "stair"):
            needs[item.cid] = ("any", [set(relations.get("supported_by", ())) | set(relations.get("part_of", ()))])
        elif item.family in ("beam", "wall_beam"):
            needs[item.cid] = ("all", beam_ends.get(item.cid, []))
    for (cid, groups), _record_ in edges:
        needs[cid] = ("half", groups)
    changed = True
    while changed:
        changed = False
        for cid, (rule, groups) in needs.items():
            if cid in grounded or not groups:
                continue
            carried = [bool(group & grounded) for group in groups]
            if (rule == "half" and sum(carried) * 2 >= len(carried)) or (rule != "half" and all(carried)):
                grounded.add(cid)
                changed = True
    out = []
    for item in drawn:
        ok = item.cid in grounded
        if not ok:
            item.card.add_issue("floating", "支承链没有落到基础（筏板、独立基础）")
        out.append(_record("support_chain", item.card, None, ok, "落到基础" if ok else "浮空"))
    return out


def _overlaps(items: Sequence[_Item], index: _Index) -> list[dict[str, Any]]:
    out = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if item.z is None:
            continue
        for other in index.near(item.box, 0.0):
            if other is item or other.family != item.family or other.z is None:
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
