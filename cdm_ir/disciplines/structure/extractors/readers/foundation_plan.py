"""Foundation plans (基础平面图): isolated footings, pits and foundation beams, by rule.

``read_foundation_plan(view, *, unit) -> FoundationPlan``

Footings (22G101-3 平法: ``DJJ`` / ``DJZ`` stepped or conical, ``DJP`` sloped, ``BJ…`` cup-shaped)
1. Mark: a text that is one footing mark, optionally followed by the heights of its parts
   (``DJP01,400/800``: h1/h2 from the bottom up). The same mark written without heights takes them
   from the mark written with them (the concentrated annotation is written once per type).
2. Outline: closed rings (closed polylines, or lines joined end to end) that are no member of
   another kind (axis, dimension, column, wall, beam, hole, raft, text roles are skipped) and at
   least ``MIN_FOOTING_SIDE_MM`` wide. The mark's leader (a line starting at the text, followed on
   through lines joined end to end, at most ``LEADER_HOPS`` pieces) ends inside one ring, or the
   mark itself lies inside one; the footing is the largest such ring that holds no other mark's
   leader end or text. A mark reaching no ring keeps ``outline_unresolved``.
3. Parts inside the outline: the ring the slope lines (lines from the outline's corners inward)
   run to is the top (sloped footing); for a stepped footing the nested rings are its steps, the
   innermost the top. Plan sizes are the rings' extents in mm.
4. Bottom elevation: a statement of a footing bottom (``此柱基基底标高-3.000m``, or a bare
   ``(-3.000)`` line) in the mark's annotation stack (lines stacked under the mark, aligned on
   its left edge), or a free statement inside the outline, is the footing's own (``stated``);
   otherwise a note sentence about the unmarked footings' bottom (``未特殊标注的柱下独基的基础底标高
   均为-2.000m``) is the default (``note_default``). Neither: unresolved.
5. Top = bottom + the sum of the written heights (22G101-3: h1 … hn from the bottom up).

Pits: a label ``800x800x800(h)集水坑`` (``marked_slab.PIT_LABEL_RE``); its leader end is the
anchor; the lines drawn around the anchor (no leader, axis, dimension, wall or column line) whose
extent equals the written plan size within ``PIT_SIZE_TOL`` give the outline (``drawn_symbol``),
else the written size centred on the anchor (``label_size_at_leader_end``).

Foundation beams: a label ``JL2(2)400x1100`` (``marked_slab.FOUNDATION_BEAM_RE``); the two
parallel lines its width apart nearest the label, along the label's reading direction, are its
edges; their run, extended to the faces of the columns at its ends, is split into spans at the
columns on its midline.

Everything is in drawing units with mm only through a proven ``UnitFactor``; without one only the
texts are read (status ``unit_unresolved``). Deterministic: no model, no network.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from .entities import Box, Entity, Point, box_gap, box_union
from .marked_slab import FOUNDATION_BEAM_RE, PIT_LABEL_RE
from .scale import UnitFactor
from .slab_notes import line_loops, note_clauses, owner_handle, point_in_polygon, polygon_area, to_plain
from .subviews import SubView

FOUNDATION_PLAN_VERSION = "foundation_plan/1"

FOOTING_MARK_RE = re.compile(
    r"^(?P<mark>(?P<cup>[DB])J(?P<form>[JPZjpz])-?(?P<serial>\d{1,3})(?P<suffix>[A-Za-z]?))"
    r"(?:\s*[,，]\s*(?P<heights>\d{2,4}(?:\s*/\s*\d{2,4}){0,4}))?\s*$"
)
BOTTOM_STATEMENT_RE = re.compile(
    r"(?:基底|基础底面?|底面?)标高\s*(?:均)?\s*(?:为|:)?\s*(?P<num>[-+]?\d+\.\d+)\s*(?:m|M|米)?"
)
BARE_LEVEL_RE = re.compile(r"^\(\s*(?P<num>[-+]?\d+\.\d+)\s*\)$")
FOOTING_SUBJECT_RE = re.compile(r"柱基|独基|独立基础|柱下基础|基础")
DEFAULT_QUALIFIER_RE = re.compile(r"未(?:特殊|特别)?(?:标注|注明|标明)|除(?:特别|特殊)?注明外|均为")
NOT_FOOTING_SUBJECT_RE = re.compile(r"筏板|底板|承台梁|基础梁|水池|垫层")
FORMS = {"J": "stepped", "Z": "conical", "P": "sloped"}

RING_SKIP_ROLES = frozenset({
    "axis", "axis_annotation", "dimension", "frame", "title_underline", "table", "table_text", "column",
    "column_hatch", "wall", "wall_column", "beam", "beam_hidden", "hole", "raft", "slab_edge", "stair", "note",
    "elevation_mark", "rebar", "slab_top_bar", "slab_bottom_bar",
})
LINE_SKIP_ROLES = frozenset({
    "axis", "axis_annotation", "dimension", "frame", "title_underline", "table", "table_text", "column",
    "column_hatch", "wall", "wall_column", "elevation_mark",
})
BEAM_EDGE_SKIP_ROLES = LINE_SKIP_ROLES | {"hole", "stair", "slab_top_bar", "slab_bottom_bar", "rebar"}
MIN_FOOTING_SIDE_MM = 500.0
LEADER_HOPS = 3
STACK_GAP_HEIGHTS = 1.6
STACK_ALIGN_HEIGHTS = 1.5
CORNER_TOL_UNITS = 0.05
PIT_SIZE_TOL = 0.10
PIT_SEARCH = 0.65
BEAM_WIDTH_TOL = 0.15
BEAM_LABEL_REACH_MM = 3000.0
BEAM_END_REACH_MM = 1500.0
AXIS_ALIGN_TOL = 1e-3

STATUS_READ = "read"
STATUS_UNIT_UNRESOLVED = "unit_unresolved"
STATUS_NOTHING = "no_foundation_marks"

# --------------------------------------------------------------------------- records


@dataclass(frozen=True, slots=True)
class Elevation:
    """A written elevation (m). ``basis``: ``annotation_stack`` | ``inside_outline`` |
    ``note_default``; ``handles`` cite the text or the note lines."""

    value_m: float
    raw: str
    handles: tuple[str, ...]
    basis: str


@dataclass(frozen=True, slots=True)
class FootingType:
    """One footing mark: form (``sloped``, ``stepped``, ``conical``), ``cup`` (杯口), the written
    heights h1…hn (mm, bottom up) and the text they come from. ``conflicts`` lists other
    heights written for the same mark (``heights_mm`` is then empty)."""

    mark: str
    form: str
    cup: bool
    heights_mm: tuple[int, ...]
    text: str | None
    handle: str | None
    instances: int
    conflicts: tuple[tuple[str, tuple[int, ...]], ...] = ()

    @property
    def total_mm(self) -> int | None:
        return sum(self.heights_mm) if self.heights_mm else None


@dataclass(frozen=True, slots=True)
class Footing:
    """One footing drawn on the plan. ``outline`` is the outer ring and ``top`` the top face ring
    (drawing units); ``steps`` the nested rings of a stepped footing, outside in. ``size_mm`` /
    ``top_size_mm`` are the rings' extents (x, y). ``bottom`` None: no statement applies.
    ``status``: ``read`` | ``outline_unresolved`` | ``unit_unresolved``."""

    key: str
    mark: str
    mark_handle: str
    mark_text: str
    anchor: Point
    anchor_basis: str
    leader_handles: tuple[str, ...]
    stack_handles: tuple[str, ...]
    outline: tuple[Point, ...]
    outline_handles: tuple[str, ...]
    top: tuple[Point, ...]
    top_handles: tuple[str, ...]
    steps: tuple[tuple[Point, ...], ...]
    slope_handles: tuple[str, ...]
    size_mm: tuple[float, float] | None
    top_size_mm: tuple[float, float] | None
    column_handles: tuple[str, ...]
    bottom: Elevation | None
    status: str
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Pit:
    """A pit label and where it points. ``dims_mm`` as written; ``depth_mm`` when the label marks
    the depth (``(h)``). ``outline`` (drawing units) from the drawn symbol or the written size."""

    key: str
    name: str
    label_handle: str
    raw: str
    dims_mm: tuple[int, ...]
    depth_mm: int | None
    anchor: Point
    anchor_basis: str
    leader_handles: tuple[str, ...]
    outline: tuple[Point, ...]
    outline_basis: str
    symbol_handles: tuple[str, ...]
    size_mm: tuple[float, float] | None
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BeamSupport:
    kind: str  # column | free
    handles: tuple[str, ...]
    face: float  # coordinate along the beam (drawing units)


@dataclass(frozen=True, slots=True)
class FoundationBeamSpan:
    index: int
    start: Point
    end: Point
    length_mm: float | None
    start_support: BeamSupport
    end_support: BeamSupport


@dataclass(frozen=True, slots=True)
class FoundationBeam:
    """A foundation beam label and its drawn edges. ``level_diff_m``: the written bottom level
    difference (22G101-3: relative to the slab bottom; None when not written)."""

    key: str
    mark: str
    label_handle: str
    raw: str
    spans_written: int | None
    b_mm: int
    h_mm: int
    level_diff_m: float | None
    annotation_handles: tuple[str, ...]
    edge_handles: tuple[str, ...]
    orientation: str | None
    midline: float | None
    run: tuple[float, float] | None
    spans: tuple[FoundationBeamSpan, ...]
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FoundationPlan:
    drawing_id: str
    view_key: str
    mm_per_unit: float | None
    status: str
    footings: tuple[Footing, ...]
    types: tuple[FootingType, ...]
    pits: tuple[Pit, ...]
    beams: tuple[FoundationBeam, ...]
    default_bottom: Elevation | None
    flags: tuple[str, ...] = ()

    def type_of(self, mark: str) -> FootingType | None:
        return next((item for item in self.types if item.mark == mark), None)

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


# --------------------------------------------------------------------------- geometry helpers


@dataclass(frozen=True, slots=True)
class _Ring:
    points: tuple[Point, ...]
    handles: tuple[str, ...]
    bbox: Box

    @property
    def area(self) -> float:
        return abs(polygon_area(self.points))


@dataclass(frozen=True, slots=True)
class _Line:
    entity: Entity
    start: Point
    end: Point


def _bbox(points: Iterable[Point]) -> Box:
    box = box_union((x, y, x, y) for x, y in points)
    assert box is not None
    return box


def _inside(inner: Box, outer: Box, tol: float = 0.0) -> bool:
    return outer[0] - tol <= inner[0] and outer[1] - tol <= inner[1] and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol


def _rings(view: SubView, min_side: float) -> list[_Ring]:
    found: list[_Ring] = []
    pieces: list[tuple[Point, Point, str]] = []
    for entity in view.entities:
        if entity.is_text or (entity.role or "") in RING_SKIP_ROLES or (entity.role or "").endswith("_text"):
            continue
        if entity.kind == "polyline" and len(entity.points) >= 3 and (entity.closed or entity.points[0] == entity.points[-1]):
            ring = tuple(entity.points[:-1] if entity.points[0] == entity.points[-1] else entity.points)
            found.append(_Ring(ring, (owner_handle(entity),), entity.bbox))
        elif entity.kind == "segment" and len(entity.points) == 2:
            pieces.append((entity.points[0], entity.points[1], owner_handle(entity)))
    for ring, handles in line_loops(pieces):
        found.append(_Ring(tuple(ring), tuple(dict.fromkeys(handles)), _bbox(ring)))
    unique: list[_Ring] = []
    for ring in found:
        if min(ring.bbox[2] - ring.bbox[0], ring.bbox[3] - ring.bbox[1]) < min_side:
            continue
        if any(all(abs(p - q) <= CORNER_TOL_UNITS for p, q in zip(ring.bbox, other.bbox)) for other in unique):
            continue
        unique.append(ring)
    return unique


def _lines(view: SubView, skip: frozenset[str]) -> list[_Line]:
    found = []
    for entity in view.entities:
        role = entity.role or ""
        if entity.is_text or entity.dimension is not None or role in skip or role.endswith("_dimension"):
            continue
        if entity.kind not in {"segment", "polyline"}:
            continue
        for start, end in entity.segments():
            if math.dist(start, end) > 1e-9:
                found.append(_Line(entity, start, end))
    return found


def _gap(point: Point, box: Box) -> float:
    return box_gap((point[0], point[1], point[0], point[1]), box)


def _leader(text: Entity, lines: Sequence[_Line], stop: Any = None) -> tuple[Point | None, tuple[str, ...]]:
    """Far end of the leader drawn from ``text``: a line starting at the text box (or a shelf under
    it and the line on from either end), followed through lines joined end to end. ``stop(point)``
    ends the walk early (the point lies where the leader should end)."""

    box = text.text.box
    tol = max(float(text.text.height or 0.0), 1.0)
    join = 0.25 * tol
    best: tuple[tuple[Any, ...], Point, tuple[str, ...]] | None = None

    def onward(point: Point, used: set[int]) -> list[tuple[int, Point]]:
        found = []
        for index, line in enumerate(lines):
            if index in used:
                continue
            if math.dist(line.start, point) <= join:
                found.append((index, line.end))
            elif math.dist(line.end, point) <= join:
                found.append((index, line.start))
        return found

    def walk(point: Point, used: set[int], path: tuple[str, ...]) -> tuple[Point, tuple[str, ...]]:
        for _ in range(LEADER_HOPS):
            if stop is not None and stop(point):
                break
            following = onward(point, used)
            if len(following) != 1:
                break
            index, far = following[0]
            used.add(index)
            path += (owner_handle(lines[index].entity),)
            point = far
        return point, path

    for index, line in enumerate(lines):
        if line.entity.nested or box_gap(line.entity.bbox, box) > tol:
            continue
        for near, far in ((line.start, line.end), (line.end, line.start)):
            start_gap = _gap(near, box)
            if start_gap > tol:
                continue
            used = {index}
            path = (owner_handle(line.entity),)
            if _gap(far, box) <= tol:
                shelf = [item for item in onward(far, used) if _gap(item[1], box) > tol]
                if len(shelf) != 1:
                    continue
                used.add(shelf[0][0])
                path += (owner_handle(lines[shelf[0][0]].entity),)
                far = shelf[0][1]
            end, path = walk(far, used, path)
            landed = stop is not None and stop(end)
            rank = (not landed, round(start_gap / (0.5 * tol)), len(path), -_gap(end, box))
            if best is None or rank < best[0]:
                best = (rank, end, tuple(dict.fromkeys(path)))
    return (best[1], best[2]) if best else (None, ())


def _stack(text: Entity, texts: Sequence[Entity]) -> list[Entity]:
    """Lines stacked under ``text`` (same reading direction, aligned on its left edge)."""

    info = text.text
    if abs(info.rotation_deg % 360.0) > 1.0 and abs(info.rotation_deg % 360.0 - 360.0) > 1.0:
        return [text]
    stack = [text]
    left = info.box[0]
    bottom = info.box[1]
    height = float(info.height or 1.0)
    remaining = [item for item in texts if item is not text and abs(item.text.rotation_deg % 360.0) <= 1.0]
    while True:
        below = [
            item for item in remaining
            if abs(item.text.box[0] - left) <= STACK_ALIGN_HEIGHTS * height
            and bottom - STACK_GAP_HEIGHTS * max(height, item.text.height) <= item.text.box[3] <= bottom + 0.3 * height
        ]
        if not below:
            return stack
        nearest = max(below, key=lambda item: item.text.box[3])
        stack.append(nearest)
        remaining.remove(nearest)
        bottom = nearest.text.box[1]


def _corner_hits(outer: _Ring, inner: _Ring, lines: Sequence[_Line], tol: float) -> tuple[int, tuple[str, ...]]:
    corners_out = outer.points
    corners_in = inner.points
    hits = 0
    handles: list[str] = []
    for line in lines:
        for a, b in ((line.start, line.end), (line.end, line.start)):
            if any(math.dist(a, corner) <= tol for corner in corners_out) and any(math.dist(b, corner) <= tol for corner in corners_in):
                hits += 1
                handles.append(owner_handle(line.entity))
                break
    return hits, tuple(sorted(set(handles)))


def _size(ring: Sequence[Point], mpu: float | None) -> tuple[float, float] | None:
    if mpu is None:
        return None
    box = _bbox(ring)
    return round((box[2] - box[0]) * mpu, 1), round((box[3] - box[1]) * mpu, 1)


# --------------------------------------------------------------------------- notes


def _default_bottom(view: SubView) -> tuple[Elevation | None, tuple[str, ...]]:
    found: list[Elevation] = []
    for clause in note_clauses(view):
        text = clause.text
        if not FOOTING_SUBJECT_RE.search(text) or NOT_FOOTING_SUBJECT_RE.search(text):
            continue
        if not DEFAULT_QUALIFIER_RE.search(text):
            continue
        for match in BOTTOM_STATEMENT_RE.finditer(text):
            found.append(Elevation(float(match.group("num")), text[max(0, match.start() - 30):match.end()].strip(),
                                   clause.handles_for(match.start(), match.end()), "note_default"))
    values = {item.value_m for item in found}
    if len(values) > 1:
        return None, ("default_footing_bottom_conflict:" + ",".join(f"{value:+.3f}" for value in sorted(values)),)
    return (found[0] if found else None), ()


def _statement(entity: Entity, basis: str) -> Elevation | None:
    value = entity.text.value.replace("\n", "").strip()
    bare = BARE_LEVEL_RE.match(value)
    if bare is not None and basis == "annotation_stack":
        return Elevation(float(bare.group("num")), value, (owner_handle(entity),), basis)
    if not FOOTING_SUBJECT_RE.search(value) or NOT_FOOTING_SUBJECT_RE.search(value):
        return None
    match = BOTTOM_STATEMENT_RE.search(value)
    if match is None:
        return None
    return Elevation(float(match.group("num")), value, (owner_handle(entity),), basis)


# --------------------------------------------------------------------------- footings


@dataclass(frozen=True, slots=True)
class _Mark:
    entity: Entity
    match: re.Match[str]
    anchor: Point
    basis: str
    leader: tuple[str, ...]


def _note_handles(view: SubView) -> set[str]:
    return {handle for block in (*view.notes, *view.shared_notes) for handle in block.handles}


def _footings(view: SubView, mpu: float | None) -> tuple[list[Footing], list[FootingType], list[str]]:
    noted = _note_handles(view)
    texts = [entity for entity in view.texts() if owner_handle(entity) not in noted]
    min_side = MIN_FOOTING_SIDE_MM / mpu if mpu else 0.0
    rings = _rings(view, min_side)
    lines = _lines(view, LINE_SKIP_ROLES)
    ring_handles = {handle for ring in rings for handle in ring.handles}
    leader_lines = [line for line in lines if owner_handle(line.entity) not in ring_handles]

    def in_ring(point: Point) -> bool:
        return any(point_in_polygon(point, ring.points) for ring in rings)

    marks: list[_Mark] = []
    for entity in texts:
        match = FOOTING_MARK_RE.match(entity.text.value.replace("\n", "").strip())
        if match is None:
            continue
        end, path = _leader(entity, leader_lines, stop=in_ring)
        if end is not None and in_ring(end):
            marks.append(_Mark(entity, match, end, "leader_end", path))
        else:
            marks.append(_Mark(entity, match, entity.text.center, "label", ()))
    flags: list[str] = []
    types = _types(marks)
    footings: list[Footing] = []
    claimed: dict[tuple[str, ...], str] = {}
    stack_owner: dict[str, str] = {}
    stacks = {owner_handle(mark.entity): _stack(mark.entity, texts) for mark in marks}
    for handle, stack in stacks.items():
        for item in stack[1:]:
            stack_owner.setdefault(owner_handle(item), handle)
    default, note_flags = _default_bottom(view)
    flags.extend(note_flags)
    for mark in marks:
        footing = _footing(view, mark, marks, rings, lines, stacks, texts, mpu, default, stack_owner)
        if footing.outline_handles:
            previous = claimed.get(footing.outline_handles)
            if previous is not None:
                footing = _with_issue(footing, f"outline_also_marked_by:{previous}")
            claimed[footing.outline_handles] = footing.mark_handle
        footings.append(footing)
    return footings, types, flags


def _types(marks: Sequence[_Mark]) -> list[FootingType]:
    by_mark: dict[str, list[_Mark]] = {}
    for mark in marks:
        by_mark.setdefault(_mark_key(mark.match), []).append(mark)
    found = []
    for key, items in sorted(by_mark.items()):
        written = [(item, tuple(int(part) for part in re.findall(r"\d+", item.match.group("heights") or ""))) for item in items]
        written = [(item, heights) for item, heights in written if heights]
        distinct = {heights for _, heights in written}
        form = FORMS.get(items[0].match.group("form").upper(), "unknown")
        cup = items[0].match.group("cup").upper() == "B"
        if len(distinct) > 1:
            found.append(FootingType(key, form, cup, (), None, None, len(items),
                                     tuple((owner_handle(item.entity), heights) for item, heights in written)))
            continue
        source = written[0][0] if written else None
        found.append(FootingType(
            key, form, cup, written[0][1] if written else (),
            source.entity.text.value.strip() if source else None, owner_handle(source.entity) if source else None, len(items),
        ))
    return found


def _mark_key(match: re.Match[str]) -> str:
    return re.sub(r"[-\s]", "", match.group("mark")).upper()


def _footing(
    view: SubView, mark: _Mark, marks: Sequence[_Mark], rings: Sequence[_Ring], lines: Sequence[_Line],
    stacks: dict[str, list[Entity]], texts: Sequence[Entity], mpu: float | None, default: Elevation | None,
    stack_owner: dict[str, str],
) -> Footing:
    handle = owner_handle(mark.entity)
    key = _mark_key(mark.match)
    issues: list[str] = []
    others = [item for item in marks if item is not mark]

    def foreign(ring: _Ring) -> bool:
        return any(point_in_polygon(item.anchor, ring.points) or point_in_polygon(item.entity.text.center, ring.points) for item in others)

    holding = [ring for ring in rings if point_in_polygon(mark.anchor, ring.points)]
    free = sorted((ring for ring in holding if not foreign(ring)), key=lambda ring: -ring.area)
    stack = stacks.get(handle, [mark.entity])
    common = {
        "key": f"{view.sheet.drawing_id}|{view.key}|{handle}", "mark": key, "mark_handle": handle,
        "mark_text": mark.entity.text.value.strip(), "anchor": mark.anchor, "anchor_basis": mark.basis,
        "leader_handles": mark.leader, "stack_handles": tuple(owner_handle(item) for item in stack[1:]),
    }
    if not free:
        issues.append("outline_unresolved" if not holding else "outline_holds_other_marks")
        return Footing(**common, outline=(), outline_handles=(), top=(), top_handles=(), steps=(), slope_handles=(),
                       size_mm=None, top_size_mm=None, column_handles=(), bottom=_bottom(stack, None, texts, default, handle, stack_owner, issues),
                       status="outline_unresolved", issues=tuple(issues))
    outline = free[0]
    inner = sorted((ring for ring in rings if ring is not outline and _inside(ring.bbox, outline.bbox) and ring.area < outline.area),
                   key=lambda ring: -ring.area)
    form = FORMS.get(mark.match.group("form").upper(), "unknown")
    top: _Ring | None = None
    slope: tuple[str, ...] = ()
    steps: list[_Ring] = []
    tol = max(CORNER_TOL_UNITS, 0.002 * max(outline.bbox[2] - outline.bbox[0], outline.bbox[3] - outline.bbox[1]))
    if form in {"sloped", "conical"}:
        scored = [(ring, *_corner_hits(outline, ring, lines, tol)) for ring in inner]
        scored = [item for item in scored if item[1] >= 2]
        if scored:
            top, _, slope = max(scored, key=lambda item: (item[1], item[0].area))
        else:
            issues.append("slope_lines_not_found")
    else:
        chain = [outline]
        for ring in inner:
            if _inside(ring.bbox, chain[-1].bbox):
                chain.append(ring)
        steps = chain[1:]
        top = steps[-1] if steps else outline
    columns = tuple(
        owner_handle(entity) for entity in view.entities
        if entity.role == "column" and entity.kind == "polyline" and entity.closed and _inside(entity.bbox, outline.bbox)
    )
    if mpu is None:
        issues.append("unit_unresolved")
    bottom = _bottom(stack, outline, texts, default, handle, stack_owner, issues)
    return Footing(
        **common,
        outline=outline.points, outline_handles=outline.handles,
        top=top.points if top else (), top_handles=top.handles if top else (),
        steps=tuple(ring.points for ring in steps), slope_handles=slope,
        size_mm=_size(outline.points, mpu), top_size_mm=_size(top.points, mpu) if top else None,
        column_handles=tuple(dict.fromkeys(columns)), bottom=bottom,
        status=STATUS_READ if mpu is not None else STATUS_UNIT_UNRESOLVED, issues=tuple(issues),
    )


def _bottom(
    stack: Sequence[Entity], outline: _Ring | None, texts: Sequence[Entity], default: Elevation | None,
    mark_handle: str, stack_owner: dict[str, str], issues: list[str],
) -> Elevation | None:
    stated = [item for item in (_statement(entity, "annotation_stack") for entity in stack[1:]) if item is not None]
    if outline is not None:
        stack_handles = {owner_handle(entity) for entity in stack}
        for entity in texts:
            handle = owner_handle(entity)
            if handle in stack_handles or stack_owner.get(handle) not in (None, mark_handle):
                continue
            if point_in_polygon(entity.text.center, outline.points):
                found = _statement(entity, "inside_outline")
                if found is not None:
                    stated.append(found)
    values = {item.value_m for item in stated}
    if len(values) > 1:
        issues.append("bottom_statements_disagree:" + ",".join(f"{value:+.3f}" for value in sorted(values)))
        return None
    if stated:
        return stated[0]
    if default is not None:
        return default
    issues.append("bottom_unresolved")
    return None


def _with_issue(footing: Footing, issue: str) -> Footing:
    from dataclasses import replace

    return replace(footing, issues=tuple(dict.fromkeys((*footing.issues, issue))))


# --------------------------------------------------------------------------- pits


def _pits(view: SubView, mpu: float | None) -> list[Pit]:
    noted = _note_handles(view)
    lines = _lines(view, LINE_SKIP_ROLES)
    found: list[Pit] = []
    for entity in view.texts():
        value = entity.text.value.replace("\n", "").strip()
        match = PIT_LABEL_RE.match(value)
        if match is None or owner_handle(entity) in noted and not match.group("dims"):
            continue
        dims = tuple(int(part) for part in re.findall(r"\d{3,4}", match.group("dims") or ""))
        depth = dims[-1] if match.group("depth") and len(dims) == 3 else None
        end, path = _leader(entity, lines)
        anchor = end if end is not None else entity.text.center
        basis = "leader_end" if end is not None else "label"
        issues: list[str] = []
        outline: tuple[Point, ...] = ()
        outline_basis = "none"
        symbol: tuple[str, ...] = ()
        if mpu is not None and len(dims) >= 2:
            want = (dims[0] / mpu, dims[1] / mpu)
            drawn = _pit_symbol(anchor, want, lines, set(path))
            if drawn is not None:
                drawn_box, symbol = drawn
                middle = ((drawn_box[0] + drawn_box[2]) / 2.0, (drawn_box[1] + drawn_box[3]) / 2.0)
                box = (middle[0] - want[0] / 2.0, middle[1] - want[1] / 2.0, middle[0] + want[0] / 2.0, middle[1] + want[1] / 2.0)
                outline_basis = "drawn_symbol"
            else:
                half = (want[0] / 2.0, want[1] / 2.0)
                box = (anchor[0] - half[0], anchor[1] - half[1], anchor[0] + half[0], anchor[1] + half[1])
                outline_basis = "label_size_at_leader_end"
                issues.append("pit_symbol_not_found")
            outline = ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3]))
        elif mpu is None:
            issues.append("unit_unresolved")
        else:
            issues.append("pit_size_not_written")
        found.append(Pit(
            key=f"{view.sheet.drawing_id}|{view.key}|{owner_handle(entity)}", name=match.group("name"),
            label_handle=owner_handle(entity), raw=entity.text.raw.strip(), dims_mm=dims, depth_mm=depth,
            anchor=anchor, anchor_basis=basis, leader_handles=path, outline=outline, outline_basis=outline_basis,
            symbol_handles=symbol, size_mm=_size(outline, mpu) if outline else None, issues=tuple(issues),
        ))
    return found


def _pit_symbol(anchor: Point, want: tuple[float, float], lines: Sequence[_Line], leader: set[str]) -> tuple[Box, tuple[str, ...]] | None:
    reach = (PIT_SEARCH * want[0] + 1e-6, PIT_SEARCH * want[1] + 1e-6)

    def near(point: Point) -> bool:
        return abs(point[0] - anchor[0]) <= reach[0] and abs(point[1] - anchor[1]) <= reach[1]

    picked = [line for line in lines if owner_handle(line.entity) not in leader and near(line.start) and near(line.end)]
    if not picked:
        return None
    box = _bbox(point for line in picked for point in (line.start, line.end))
    size = (box[2] - box[0], box[3] - box[1])
    if all(abs(got - expected) <= PIT_SIZE_TOL * expected for got, expected in zip(size, want)):
        return box, tuple(sorted({owner_handle(line.entity) for line in picked}))
    return None


# --------------------------------------------------------------------------- foundation beams


def _beams(view: SubView, mpu: float | None) -> list[FoundationBeam]:
    found: list[FoundationBeam] = []
    noted = _note_handles(view)
    texts = [entity for entity in view.texts() if owner_handle(entity) not in noted]
    for entity in texts:
        value = entity.text.value.replace("\n", "").strip()
        match = FOUNDATION_BEAM_RE.match(value)
        if match is None:
            continue
        b, h = int(match.group("b")), int(match.group("h"))
        diff = re.search(r"\(\s*([-+]?\d+\.\d+)\s*\)\s*$", value)
        common = {
            "key": f"{view.sheet.drawing_id}|{view.key}|{owner_handle(entity)}", "mark": match.group("mark"),
            "label_handle": owner_handle(entity), "raw": entity.text.raw.strip(),
            "spans_written": int(match.group("spans")) if match.group("spans") else None, "b_mm": b, "h_mm": h,
            "level_diff_m": float(diff.group(1)) if diff else None,
            "annotation_handles": tuple(owner_handle(item) for item in _beam_annotation(entity, texts)),
        }
        if mpu is None:
            found.append(FoundationBeam(**common, edge_handles=(), orientation=None, midline=None, run=None, spans=(),
                                        issues=("unit_unresolved",)))
            continue
        found.append(_beam_geometry(view, entity, common, b / mpu, mpu))
    return found


def _beam_annotation(label: Entity, texts: Sequence[Entity]) -> list[Entity]:
    """Texts written beside the label in the same direction (the rest of the concentrated annotation)."""

    info = label.text
    direction = info.direction
    normal = (-direction[1], direction[0])
    height = float(info.height or 1.0)
    found = []
    for entity in texts:
        if entity is label or abs((entity.text.rotation_deg - info.rotation_deg + 180.0) % 360.0 - 180.0) > 1.0:
            continue
        offset = (entity.text.center[0] - info.center[0]) * normal[0] + (entity.text.center[1] - info.center[1]) * normal[1]
        along = (entity.text.center[0] - info.center[0]) * direction[0] + (entity.text.center[1] - info.center[1]) * direction[1]
        if abs(offset) <= 3.5 * height and abs(along) <= 6.0 * height:
            found.append(entity)
    return found


def _beam_geometry(view: SubView, label: Entity, common: dict[str, Any], width: float, mpu: float) -> FoundationBeam:
    angle = label.text.rotation_deg % 180.0
    if abs(angle - 90.0) <= 2.0:
        across, along, orientation = 0, 1, "y"
    elif min(angle, 180.0 - angle) <= 2.0:
        across, along, orientation = 1, 0, "x"
    else:
        return FoundationBeam(**common, edge_handles=(), orientation=None, midline=None, run=None, spans=(),
                              issues=("label_not_axis_parallel",))
    center = label.text.center
    pieces: list[tuple[float, float, float, str]] = []
    for line in _lines(view, BEAM_EDGE_SKIP_ROLES):
        start, end = line.start, line.end
        length = abs(end[along] - start[along])
        if length >= width and abs(end[across] - start[across]) <= AXIS_ALIGN_TOL * length:
            low, high = sorted((start[along], end[along]))
            pieces.append(((start[across] + end[across]) / 2.0, low, high, owner_handle(line.entity)))
    best: tuple[float, float] | None = None
    for first in pieces:
        for second in pieces:
            spacing = second[0] - first[0]
            if not (1.0 - BEAM_WIDTH_TOL) * width <= spacing <= (1.0 + BEAM_WIDTH_TOL) * width:
                continue
            middle = (first[0] + second[0]) / 2.0
            low, high = max(first[1], second[1]), min(first[2], second[2])
            if high <= low:
                continue
            distance = abs(center[across] - middle)
            if distance * mpu > BEAM_LABEL_REACH_MM or not low - width <= center[along] <= high + width:
                continue
            if best is None or distance < best[0]:
                best = (distance, middle)
    if best is None:
        return FoundationBeam(**common, edge_handles=(), orientation=orientation, midline=None, run=None, spans=(),
                              issues=("beam_edges_not_found",))
    middle = best[1]
    edges = [piece for piece in pieces if abs(abs(piece[0] - middle) - width / 2.0) <= BEAM_WIDTH_TOL * width / 2.0]
    low, high = min(piece[1] for piece in edges), max(piece[2] for piece in edges)
    columns = []
    for entity in view.entities:
        if entity.role != "column" or entity.kind != "polyline" or not entity.closed:
            continue
        box = entity.bbox
        if box[across] - 1e-6 <= middle <= box[across + 2] + 1e-6:
            columns.append((box[along], box[along + 2], owner_handle(entity)))
    reach = BEAM_END_REACH_MM / mpu
    issues: list[str] = []
    start_support = BeamSupport("free", (), low)
    end_support = BeamSupport("free", (), high)
    before = [item for item in columns if item[1] <= low + 1e-6 and low - item[1] <= reach]
    after = [item for item in columns if item[0] >= high - 1e-6 and item[0] - high <= reach]
    if before:
        column = max(before, key=lambda item: item[1])
        start_support = BeamSupport("column", (column[2],), column[1])
    if after:
        column = min(after, key=lambda item: item[0])
        end_support = BeamSupport("column", (column[2],), column[0])
    inner = sorted(item for item in columns if item[0] > start_support.face + 1e-6 and item[1] < end_support.face - 1e-6)
    spans = []
    current = start_support
    for index, item in enumerate([*inner, None], start=1):
        stop = end_support if item is None else BeamSupport("column", (item[2],), item[0])
        spans.append(FoundationBeamSpan(
            index, _point(across, middle, current.face), _point(across, middle, stop.face),
            round((stop.face - current.face) * mpu, 1), current, stop,
        ))
        if item is not None:
            current = BeamSupport("column", (item[2],), item[1])
    if common["spans_written"] is not None and common["spans_written"] != len(spans):
        issues.append(f"spans_written_{common['spans_written']}_found_{len(spans)}")
    if start_support.kind == "free" or end_support.kind == "free":
        issues.append("beam_end_without_column")
    return FoundationBeam(
        **common, edge_handles=tuple(sorted({piece[3] for piece in edges})), orientation=orientation,
        midline=middle, run=(start_support.face, end_support.face), spans=tuple(spans), issues=tuple(issues),
    )


def _point(across: int, middle: float, along_value: float) -> Point:
    return (middle, along_value) if across == 0 else (along_value, middle)


# --------------------------------------------------------------------------- entry


def read_foundation_plan(view: SubView, *, unit: UnitFactor | None) -> FoundationPlan:
    """Footings, pits and foundation beams of one plan view (see module docstring)."""

    mpu = float(unit.mm_per_unit) if unit is not None and unit.proven and unit.mm_per_unit else None
    footings, types, flags = _footings(view, mpu)
    pits = _pits(view, mpu)
    beams = _beams(view, mpu)
    default, _ = _default_bottom(view)
    if not footings and not pits and not beams:
        status = STATUS_NOTHING
    else:
        status = STATUS_READ if mpu is not None else STATUS_UNIT_UNRESOLVED
    return FoundationPlan(
        drawing_id=view.sheet.drawing_id, view_key=view.key, mm_per_unit=mpu, status=status,
        footings=tuple(footings), types=tuple(types), pits=tuple(pits), beams=tuple(beams),
        default_bottom=default, flags=tuple(dict.fromkeys(flags)),
    )


__all__ = [
    "FOOTING_MARK_RE",
    "FOUNDATION_PLAN_VERSION",
    "BeamSupport",
    "Elevation",
    "Footing",
    "FootingType",
    "FoundationBeam",
    "FoundationBeamSpan",
    "FoundationPlan",
    "Pit",
    "read_foundation_plan",
]
