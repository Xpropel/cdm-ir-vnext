"""Beams of one beam-plan view (梁平法施工图): edge pairs, spans between supports, 集中标注 and 原位标注.

``read_beam_plan(view, *, unit, tables=()) -> BeamPlan``

Everything is measured in the view's drawing units and converted through the view's proven
``UnitFactor``; a view without one reads nothing (``status = "unit_unresolved"``).

1. Edges: straight pieces of beam line work (layer roles ``beam`` and ``beam_hidden``), grouped
   by direction (``ANGLE_TOL_DEG``). Offsets across a direction are clustered within
   ``OFFSET_TOL_MM``.
2. Strips: along each direction the edges are cut at every edge end; in each piece the edges
   present are paired with their next neighbour across when the gap is a beam width written on
   this view (any ``b×h`` text, ``WIDTH_TOL_MM``), or, when the view writes none, a width in
   ``GENERIC_WIDTH_MM``. Pieces with the same pair join into strips.
3. Lines: strips on one centre line (within half the wider strip) join across a gap no longer than
   ``BRIDGE_MAX_MM`` when one of their edges runs on through it (a member frames in from one
   side) or when columns, wall strips (wall line work paired like beams) or a crossing beam cover
   it. A line ends where nothing bridges. A line ending on nothing runs on to the face of the first
   member across it along one edge of its end strip that runs on alone to that face (the other
   edge left off or drawn on another layer; at most ``BRIDGE_MAX_MM``, span flag
   ``one_edge_drawn``), or across a gap of at most ``END_GAP_MM`` where both edges stop short of
   it (``end_gap_closed``).
4. Supports along a line: column outlines (roles ``column`` / ``column_hatch``) and wall strips
   (strong) and crossing beam strips (weak) that the centre line passes through; a member that
   only touches the line's side frames into it and is no support. The ends rest on what their
   end point touches (``END_TOL_MM``), else they are ``free``.
5. 集中标注: a text whose whole first line is a beam mark (``KL3(2A) 300x700``, ``L2(1)``,
   ``KZL1 300x600``) heads a stack of lines below it (same rotation and height, left edges within
   ``STACK_ALIGN_HEIGHTS``, line pitch at most ``STACK_PITCH_HEIGHTS``). A level line ``(-0.050)``
   in the stack is the beam's top level difference in metres. The beam is where the stack's
   leader ends: a straight piece running across the text direction along the stack's left edge;
   its far end must lie on a strip parallel to the text, or in a break of such a line's edges
   where a member frames in (not in a column, wall or crossing strip). Without a leader the
   nearest parallel strip beside the stack (``NEAR_TEXT_HEIGHTS``) takes it; failing that, a
   leader drawn from a bracket (a piece along the stack's left edge, wholly beside the stack) is
   followed through the pieces joined to it end to end to its far end.
6. Spans: a line's pieces between strong supports, then also at crossing beams deeper than the
   line's own (by ``h``, frame beams over secondary ones), then at every crossing beam; the
   first reading whose span count equals the mark's (``(2A)``: two spans and one cantilever) is
   used. A mark takes its anchor span and the spans next to it up to its count without crossing
   another mark's anchor; when several placements remain the one closed by line ends or other
   marks wins, else only the anchor span is taken (``span_extent_ambiguous``).
7. Section: the mark's own ``b×h``, else the one written for the same mark elsewhere on this view
   (all such must agree), else the sheet's beam table row. 原位标注: a lone ``b×h`` or level text
   parallel to a span and beside it overrides that span; so does a span level note
   (``此跨梁底标高4.500``: an absolute top or bottom level). Which line such a text is beside is
   judged by the column of 原位标注 lines it is written in: the line nearest to any of them.

Spans keep the edge handles they were measured from. Nothing is guessed: a span without a mark,
section or level says why in ``reasons``.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .entities import Entity, Point
from .scale import UnitFactor
from .slab_notes import owner_handle, to_plain
from .subviews import SubView

BEAM_PLAN_VERSION = "beam_plan/1"
BEAM_VIEW_TYPES = frozenset({"beam_plan", "beam_slab_plan"})

EDGE_ROLES = frozenset({"beam", "beam_hidden"})
COLUMN_ROLES = frozenset({"column", "column_hatch"})
WALL_ROLES = frozenset({"wall"})
MEMBER_ROLES = EDGE_ROLES | COLUMN_ROLES | WALL_ROLES | frozenset({"axis", "axis_annotation", "dimension"})
FRAME_FAMILIES = frozenset({"KL", "WKL", "KZL"})

ANGLE_TOL_DEG = 0.2
OFFSET_TOL_MM = 3.0
WIDTH_TOL_MM = 12.0
GENERIC_WIDTH_MM = (100.0, 1200.0)
WALL_WIDTH_MM = (100.0, 1500.0)
MIN_STRIP_MM = 50.0
BRIDGE_MAX_MM = 1500.0
NOISE_GAP_MM = 30.0
SUPPORT_TOL_MM = 30.0
END_TOL_MM = 60.0
END_GAP_MM = 150.0
ANCHOR_TOL_MM = 60.0
TEXT_ANGLE_TOL_DEG = 1.0
STACK_ALIGN_HEIGHTS = 1.5
STACK_PITCH_HEIGHTS = 2.2
STACK_MAX_LINES = 8
LEADER_REACH_HEIGHTS = 2.0
LEADER_CLEAR_HEIGHTS = 0.75
NEAR_TEXT_HEIGHTS = 6.0
IN_SITU_HEIGHTS = 6.0

MARK_LINE_RE = re.compile(
    r"^(?P<family>WKL|KZL|JZL|KL|LL|XL|JL|TL|L)(?P<number>\d{1,3})(?P<suffix>[a-z])?"
    r"\s*(?:\((?P<spans>\d{1,2})(?P<cantilever>[AB])?\))?"
    r"\s*(?:(?P<b>\d{2,4})\s*[xX×*]\s*(?P<h>\d{2,4})(?:/(?P<h2>\d{2,4}))?)?\s*$"
)
SECTION_RE = re.compile(r"(?<![\d.])(\d{2,4})\s*[xX×*]\s*(\d{2,4})(?![\d.])")
SECTION_ONLY_RE = re.compile(r"^(?P<b>\d{2,4})\s*[xX×*]\s*(?P<h>\d{2,4})(?:/(?P<h2>\d{2,4}))?$")
LEVEL_DIFF_RE = re.compile(r"^\(\s*(?P<value>[-+]?\d{1,3}\.\d{1,3})\s*\)$")
LEVEL_NOTE_RE = re.compile(
    r"^(?:此跨|本跨|该跨)?梁(?P<face>顶|底)(?:结构)?标高(?:为)?\s*[:：]?\s*(?P<value>[-+]?\d{1,3}\.\d{1,3})\s*(?:m|M|米)?$"
)

STATUS_READ = "read"
STATUS_UNIT_UNRESOLVED = "unit_unresolved"
STATUS_NO_LINE_WORK = "no_beam_line_work"

SUPPORT_COLUMN = "column"
SUPPORT_WALL = "wall"
SUPPORT_BEAM = "beam"
SUPPORT_FREE = "free"


# --------------------------------------------------------------------------- records


@dataclass(frozen=True, slots=True)
class BeamMarkText:
    """One 集中标注 (or a bare mark with a leader). ``span_count`` excludes cantilevers;
    ``pieces`` = spans plus cantilever ends (``A`` one, ``B`` two). ``anchor``: where the leader
    ends (drawing units), ``anchor_basis`` ``leader`` | ``beside`` | ``leader_off_beam`` (a leader
    whose end is on no beam; ``anchor`` None) | None."""

    handle: str
    text: str
    mark: str
    family: str
    span_count: int | None
    cantilever: str | None
    section_mm: tuple[int, int] | None
    level_diff_m: float | None
    level_handle: str | None
    lines: tuple[tuple[str, str], ...]
    rotation_deg: float
    anchor: Point | None
    anchor_basis: str | None
    leader_handle: str | None

    @property
    def pieces(self) -> int | None:
        if self.span_count is None:
            return None
        return self.span_count + {"A": 1, "B": 2}.get(self.cantilever or "", 0)


@dataclass(frozen=True, slots=True)
class SpanEnd:
    """What a span end rests on: ``kind`` column | wall | beam | free; ``handles`` the support's
    line work; ``point`` the end of the centre line (drawing units)."""

    kind: str
    handles: tuple[str, ...]
    point: Point


@dataclass(frozen=True, slots=True)
class BeamSpan:
    """One span: centre line ``start`` → ``end`` (drawing units), drawn width (mm), the section
    and level difference that apply to it and where they come from. ``level_abs_m``: an absolute
    level written for the span (``此跨梁底标高4.500``), of its ``level_abs_face`` (top | bottom);
    it replaces the view level plus difference."""

    index: int
    start: Point
    end: Point
    length_mm: float
    drawn_width_mm: float
    section_mm: tuple[int, int] | None
    section_basis: str | None
    section_handles: tuple[str, ...]
    level_diff_m: float
    level_basis: str
    level_handles: tuple[str, ...]
    start_support: SpanEnd
    end_support: SpanEnd
    edge_handles: tuple[str, ...]
    flags: tuple[str, ...] = ()
    level_abs_m: float | None = None
    level_abs_face: str | None = None
    level_abs_handles: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Beam:
    """A marked beam: its 集中标注, the spans it takes, the section it resolves to.
    ``status``: ``resolved`` (spans equal the mark's count) | ``partial`` | ``unplaced`` (no span
    found). ``key``: ``<mark handle>`` (stable within a drawing revision)."""

    key: str
    mark: str
    family: str
    mark_text: BeamMarkText
    section_mm: tuple[int, int] | None
    section_basis: str | None
    section_handles: tuple[str, ...]
    spans: tuple[BeamSpan, ...]
    segmentation: str | None
    status: str
    reasons: tuple[str, ...]
    line_id: int | None


@dataclass(frozen=True, slots=True)
class OrphanSpan:
    """Paired beam line work no mark reaches (a lead, not a beam)."""

    line_id: int
    start: Point
    end: Point
    drawn_width_mm: float
    edge_handles: tuple[str, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class BeamPlan:
    drawing_id: str
    view_key: str
    status: str
    mm_per_unit: float | None
    beams: tuple[Beam, ...]
    orphans: tuple[OrphanSpan, ...]
    marks: tuple[BeamMarkText, ...]
    widths_mm: tuple[int, ...]
    flags: tuple[str, ...]
    version: str = BEAM_PLAN_VERSION

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


# --------------------------------------------------------------------------- geometry


@dataclass(frozen=True, slots=True)
class _Dir:
    angle: float
    ux: float
    uy: float

    @property
    def nx(self) -> float:
        return -self.uy

    @property
    def ny(self) -> float:
        return self.ux

    def t(self, point: Point) -> float:
        return point[0] * self.ux + point[1] * self.uy

    def s(self, point: Point) -> float:
        return point[0] * self.nx + point[1] * self.ny

    def point(self, t: float, s: float) -> Point:
        return (t * self.ux + s * self.nx, t * self.uy + s * self.ny)


@dataclass(slots=True)
class _Edge:
    direction: int
    s: float
    t0: float
    t1: float
    handle: str


@dataclass(slots=True)
class _Strip:
    sid: int
    direction: int
    s_lo: float
    s_hi: float
    t0: float
    t1: float
    handles: set[str] = field(default_factory=set)
    run_on: list[tuple[float, float, str]] = field(default_factory=list)

    @property
    def centre(self) -> float:
        return (self.s_lo + self.s_hi) / 2.0

    @property
    def width(self) -> float:
        return self.s_hi - self.s_lo


@dataclass(slots=True)
class _Support:
    kind: str
    polygon: list[Point]
    handles: tuple[str, ...]
    strip: int | None = None
    direction: int | None = None


@dataclass(slots=True)
class _Line:
    lid: int
    direction: int
    strips: list[_Strip]

    @property
    def t0(self) -> float:
        return self.strips[0].t0

    @property
    def t1(self) -> float:
        return self.strips[-1].t1

    @property
    def centre(self) -> float:
        total = sum(strip.t1 - strip.t0 for strip in self.strips) or 1.0
        return sum(strip.centre * (strip.t1 - strip.t0) for strip in self.strips) / total


def _angle_of(a: Point, b: Point) -> float:
    angle = math.atan2(b[1] - a[1], b[0] - a[0]) % math.pi
    return 0.0 if angle > math.pi - 1e-9 else angle


def _angle_gap(a: float, b: float) -> float:
    gap = abs(a - b) % math.pi
    return min(gap, math.pi - gap)


def _directions(pieces: Sequence[tuple[Point, Point, str]], tol: float) -> tuple[list[_Dir], list[int]]:
    directions: list[_Dir] = []
    weights: list[float] = []
    assigned: list[int] = []
    order = sorted(range(len(pieces)), key=lambda i: -math.dist(pieces[i][0], pieces[i][1]))
    found: dict[int, int] = {}
    for index in order:
        a, b, _ = pieces[index]
        angle = _angle_of(a, b)
        best = next((k for k, d in enumerate(directions) if _angle_gap(d.angle, angle) <= tol), None)
        if best is None:
            directions.append(_Dir(angle, math.cos(angle), math.sin(angle)))
            weights.append(math.dist(a, b))
            best = len(directions) - 1
        found[index] = best
    assigned = [found[index] for index in range(len(pieces))]
    return directions, assigned


def _cluster_offsets(values: Sequence[float], tol: float) -> dict[float, float]:
    canonical: dict[float, float] = {}
    run: list[float] = []
    for value in sorted(set(values)):
        if run and value - run[-1] > tol:
            mean = sum(run) / len(run)
            canonical.update({item: mean for item in run})
            run = []
        run.append(value)
    if run:
        mean = sum(run) / len(run)
        canonical.update({item: mean for item in run})
    return canonical


def _line_interval(direction: _Dir, s: float, polygon: Sequence[Point], tol: float) -> tuple[float, float] | None:
    """The t-range where the line at offset ``s`` along ``direction`` lies in the convex
    ``polygon`` grown by ``tol``; None when it misses."""

    offsets = [direction.s(point) for point in polygon]
    if not offsets:
        return None
    low, high = min(offsets), max(offsets)
    if s < low - tol or s > high + tol:
        return None
    s = min(max(s, low), high)
    ts: list[float] = []
    count = len(polygon)
    for index in range(count):
        a, b = polygon[index], polygon[(index + 1) % count]
        sa, sb = offsets[index], offsets[(index + 1) % count]
        ta, tb = direction.t(a), direction.t(b)
        if abs(sb - sa) < 1e-12:
            if abs(sa - s) <= 1e-9:
                ts.extend((ta, tb))
            continue
        if (sa - s) * (sb - s) <= 0.0:
            ratio = (s - sa) / (sb - sa)
            ts.append(ta + ratio * (tb - ta))
    if not ts:
        return None
    return min(ts) - tol, max(ts) + tol


def _rect(direction: _Dir, t0: float, t1: float, s0: float, s1: float) -> list[Point]:
    return [direction.point(t0, s0), direction.point(t1, s0), direction.point(t1, s1), direction.point(t0, s1)]


def _bbox_polygon(points: Sequence[Point]) -> list[Point]:
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return [(min(xs), min(ys)), (max(xs), min(ys)), (max(xs), max(ys)), (min(xs), max(ys))]


# --------------------------------------------------------------------------- strips


def _pair_strips(
    edges: Sequence[_Edge], direction: int, widths: Sequence[float], width_tol: float,
    width_range: tuple[float, float], offset_tol: float, min_len: float, first_id: int,
) -> list[_Strip]:
    if not edges:
        return []
    canonical = _cluster_offsets([edge.s for edge in edges], offset_tol)
    for edge in edges:
        edge.s = canonical[edge.s]
    eps = offset_tol * 0.01
    breaks = sorted({round(value, 6) for edge in edges for value in (edge.t0, edge.t1)})
    order = sorted(edges, key=lambda edge: edge.t0)
    active: list[_Edge] = []
    position = 0
    runs: dict[tuple[float, float], _Strip] = {}
    strips: list[_Strip] = []

    def width_ok(gap: float) -> bool:
        if widths:
            return any(abs(gap - width) <= width_tol for width in widths)
        return width_range[0] <= gap <= width_range[1]

    for a, b in zip(breaks, breaks[1:]):
        if b - a <= eps:
            continue
        while position < len(order) and order[position].t0 <= a + eps:
            active.append(order[position])
            position += 1
        active = [edge for edge in active if edge.t1 >= b - eps]
        by_offset: dict[float, list[str]] = defaultdict(list)
        for edge in active:
            by_offset[edge.s].append(edge.handle)
        offsets = sorted(by_offset)
        pairs: list[tuple[float, float]] = []
        index = 0
        while index < len(offsets) - 1:
            if width_ok(offsets[index + 1] - offsets[index]):
                pairs.append((offsets[index], offsets[index + 1]))
                index += 2
            else:
                index += 1
        seen: set[tuple[float, float]] = set()
        for pair in pairs:
            seen.add(pair)
            run = runs.get(pair)
            if run is not None and abs(run.t1 - a) <= eps:
                run.t1 = b
            else:
                if run is not None:
                    strips.append(run)
                run = _Strip(first_id + len(strips) + len(runs), direction, pair[0], pair[1], a, b)
                runs[pair] = run
            run.handles.update(by_offset[pair[0]])
            run.handles.update(by_offset[pair[1]])
        for pair in [key for key in runs if key not in seen]:
            strips.append(runs.pop(pair))
    strips.extend(runs.values())
    kept = [strip for strip in strips if strip.t1 - strip.t0 >= min_len]
    for offset, strip in enumerate(sorted(kept, key=lambda item: (item.s_lo, item.t0))):
        strip.sid = first_id + offset
    return sorted(kept, key=lambda item: item.sid)


# --------------------------------------------------------------------------- texts


@dataclass(slots=True)
class _Text:
    entity: Entity
    value: str
    rotation: float
    height: float
    u: tuple[float, float]
    v: tuple[float, float]
    left: float
    right: float
    mid_v: float

    @property
    def handle(self) -> str:
        return owner_handle(self.entity)

    @property
    def centre(self) -> Point:
        return self.entity.text.center


def _text_record(entity: Entity) -> _Text | None:
    info = entity.text
    if info is None:
        return None
    value = info.value.strip()
    if not value or "\n" in value:
        return None
    rotation = info.rotation_deg % 360.0
    radians = math.radians(rotation)
    u = (math.cos(radians), math.sin(radians))
    v = (-u[1], u[0])
    x0, y0, x1, y1 = info.box
    corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    along = [corner[0] * u[0] + corner[1] * u[1] for corner in corners]
    centre = info.center
    return _Text(entity, value, rotation, info.height or 1.0, u, v, min(along), max(along),
                 centre[0] * v[0] + centre[1] * v[1])


def _same_rotation(a: float, b: float) -> bool:
    gap = abs(a - b) % 360.0
    return min(gap, 360.0 - gap) <= TEXT_ANGLE_TOL_DEG


def _stack(head: _Text, texts: Sequence[_Text]) -> list[_Text]:
    lines = [head]
    current = head
    used = {id(head.entity)}
    for _ in range(STACK_MAX_LINES):
        best: tuple[float, _Text] | None = None
        for text in texts:
            if id(text.entity) in used or not _same_rotation(text.rotation, head.rotation):
                continue
            if abs(text.height - head.height) > 0.25 * head.height:
                continue
            centre = text.centre
            drop = current.mid_v - (centre[0] * head.v[0] + centre[1] * head.v[1])
            if not 0.5 * head.height <= drop <= STACK_PITCH_HEIGHTS * head.height:
                continue
            left = min(c[0] * head.u[0] + c[1] * head.u[1] for c in _corners(text))
            if abs(left - head.left) > STACK_ALIGN_HEIGHTS * head.height:
                continue
            if best is None or drop < best[0]:
                best = (drop, text)
        if best is None or MARK_LINE_RE.match(best[1].value):
            break
        current = best[1]
        used.add(id(current.entity))
        lines.append(current)
    return lines


def _corners(text: _Text) -> tuple[Point, ...]:
    x0, y0, x1, y1 = text.entity.text.box
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def _leader(stack: Sequence[_Text], pieces: Sequence[tuple[Point, Point, str]]) -> tuple[Point, str] | None:
    head = stack[0]
    h = head.height
    top = head.mid_v + LEADER_CLEAR_HEIGHTS * h
    bottom = min(text.mid_v for text in stack) - LEADER_CLEAR_HEIGHTS * h
    best: tuple[float, Point, str] | None = None
    for a, b, handle in pieces:
        along_a = a[0] * head.u[0] + a[1] * head.u[1]
        along_b = b[0] * head.u[0] + b[1] * head.u[1]
        if abs(along_a - along_b) > 0.05 * h:
            continue
        along = (along_a + along_b) / 2.0
        if not head.left - LEADER_REACH_HEIGHTS * h <= along <= head.left + LEADER_REACH_HEIGHTS * h:
            continue
        va = a[0] * head.v[0] + a[1] * head.v[1]
        vb = b[0] * head.v[0] + b[1] * head.v[1]
        low, high = min(va, vb), max(va, vb)
        if high < bottom or low > top:
            continue
        mid = (top + bottom) / 2.0
        far = a if abs(va - mid) >= abs(vb - mid) else b
        far_v = va if far is a else vb
        if bottom <= far_v <= top:
            continue
        score = abs(along - head.left)
        if best is None or score < best[0]:
            best = (score, far, handle)
    if best is None:
        return None
    return best[1], best[2]


def _bracket_leader(
    stack: Sequence[_Text], pieces: Sequence[tuple[Point, Point, str]], taken: set[str],
) -> tuple[Point, str] | None:
    """A leader drawn from a bracket: a piece along the stack's left edge lying wholly beside the
    stack, from whose end the leader runs on through pieces joined end to end without branching;
    its far end. Pieces of leaders other marks already have are not used."""

    head = stack[0]
    h = head.height
    top = head.mid_v + LEADER_CLEAR_HEIGHTS * h
    bottom = min(text.mid_v for text in stack) - LEADER_CLEAR_HEIGHTS * h
    usable = [piece for piece in pieces if piece[2] not in taken]
    best: tuple[float, Point, str] | None = None
    for a, b, handle in usable:
        along_a = a[0] * head.u[0] + a[1] * head.u[1]
        along_b = b[0] * head.u[0] + b[1] * head.u[1]
        if abs(along_a - along_b) > 0.05 * h:
            continue
        along = (along_a + along_b) / 2.0
        if not head.left - LEADER_REACH_HEIGHTS * h <= along <= head.left + LEADER_REACH_HEIGHTS * h:
            continue
        va = a[0] * head.v[0] + a[1] * head.v[1]
        vb = b[0] * head.v[0] + b[1] * head.v[1]
        if not (bottom <= va <= top and bottom <= vb <= top):
            continue
        far = _chain_end((a, b), usable, 0.05 * h)
        if far is None:
            continue
        far_u = far[0] * head.u[0] + far[1] * head.u[1]
        far_v = far[0] * head.v[0] + far[1] * head.v[1]
        if bottom <= far_v <= top and abs(far_u - along) <= LEADER_REACH_HEIGHTS * h:
            continue
        score = abs(along - head.left)
        if best is None or score < best[0]:
            best = (score, far, handle)
    if best is None:
        return None
    return best[1], best[2]


def _chain_end(root: tuple[Point, Point], pieces: Sequence[tuple[Point, Point, str]], eps: float) -> Point | None:
    """The far end of the run of pieces joined end to end from ``root``; None if no run or two
    go on from it, the run branches, or it is longer than a leader is drawn."""

    def same(p: Point, q: Point) -> bool:
        return abs(p[0] - q[0]) <= eps and abs(p[1] - q[1]) <= eps

    ends: list[Point] = []
    for start, end in ((root[0], root[1]), (root[1], root[0])):
        current, previous, steps = end, start, 0
        while True:
            onward: list[Point] = []
            for a, b, _ in pieces:
                if (same(a, current) or same(b, current)) and not (same(a, previous) or same(b, previous)):
                    point = b if same(a, current) else a
                    if not any(same(point, other) for other in onward):
                        onward.append(point)
            if not onward:
                break
            if len(onward) > 1 or steps >= STACK_MAX_LINES:
                return None
            previous, current, steps = current, onward[0], steps + 1
        if steps:
            ends.append(current)
    return ends[0] if len(ends) == 1 else None


def _parse_mark(head: _Text, stack: Sequence[_Text]) -> dict[str, Any] | None:
    match = MARK_LINE_RE.match(head.value)
    if match is None:
        return None
    section = None
    if match.group("b"):
        section = (int(match.group("b")), int(match.group("h")))
    level_diff = None
    level_handle = None
    for text in stack[1:]:
        level = LEVEL_DIFF_RE.match(text.value)
        if level:
            level_diff = float(level.group("value"))
            level_handle = text.handle
        elif section is None:
            only = SECTION_ONLY_RE.match(text.value)
            if only:
                section = (int(only.group("b")), int(only.group("h")))
    family = match.group("family").upper()
    return {
        "mark": f"{family}{int(match.group('number'))}{match.group('suffix') or ''}",
        "family": family,
        "span_count": int(match.group("spans")) if match.group("spans") else None,
        "cantilever": match.group("cantilever"),
        "section_mm": section,
        "level_diff_m": level_diff,
        "level_handle": level_handle,
    }


# --------------------------------------------------------------------------- reader


def read_beam_plan(
    view: SubView,
    *,
    unit: UnitFactor | None,
    tables: Iterable[Any] = (),
) -> BeamPlan:
    """Beams of one beam-plan view; ``tables`` are the sheet's ``BeamTableRow`` (sections by mark)."""

    if unit is None or not unit.proven or not unit.mm_per_unit:
        return BeamPlan(view.drawing_id, view.key, STATUS_UNIT_UNRESOLVED, None, (), (), (), (), ("unit_unresolved",))
    k = float(unit.mm_per_unit)
    mm = lambda value: value / k  # noqa: E731 - mm → drawing units

    entities = [entity for entity in view.entities]
    edge_pieces: list[tuple[Point, Point, str]] = []
    wall_pieces: list[tuple[Point, Point, str]] = []
    column_polys: list[_Support] = []
    leader_pieces: list[tuple[Point, Point, str]] = []
    texts: list[_Text] = []
    for entity in entities:
        role = entity.role
        if entity.is_text:
            record = _text_record(entity)
            if record is not None:
                texts.append(record)
            continue
        if role in EDGE_ROLES:
            edge_pieces.extend((a, b, owner_handle(entity)) for a, b in entity.segments())
        elif role in WALL_ROLES:
            wall_pieces.extend((a, b, owner_handle(entity)) for a, b in entity.segments())
        elif role in COLUMN_ROLES:
            points = list(entity.points)
            if entity.kind == "circle" and entity.radius:
                cx, cy = entity.center
                points = [(cx - entity.radius, cy - entity.radius), (cx + entity.radius, cy + entity.radius)]
            if len(points) >= 2:
                column_polys.append(_Support(SUPPORT_COLUMN, _bbox_polygon(points), (owner_handle(entity),)))
        elif role not in MEMBER_ROLES:
            leader_pieces.extend((a, b, owner_handle(entity)) for a, b in entity.segments())

    flags: list[str] = []
    if not edge_pieces:
        return BeamPlan(view.drawing_id, view.key, STATUS_NO_LINE_WORK, k, (), (), (), (), ("no_beam_line_work",))

    # ---- marks and the widths they write
    marks_found: list[tuple[_Text, list[_Text], dict[str, Any]]] = []
    stacked: set[int] = set()
    for text in texts:
        if not MARK_LINE_RE.match(text.value):
            continue
        stack = _stack(text, texts)
        parsed = _parse_mark(text, stack)
        if parsed is None:
            continue
        marks_found.append((text, stack, parsed))
        stacked.update(id(line.entity) for line in stack)
    table_rows = [row for row in tables if getattr(row, "section_mm", None)]
    table_handles = {getattr(row, "mark_handle", None) for row in tables}
    marks_found = [item for item in marks_found if item[0].handle not in table_handles]
    width_values: set[int] = set()
    for text in texts:
        for match in SECTION_RE.finditer(text.value):
            width_values.add(int(match.group(1)))
    for row in table_rows:
        width_values.add(int(row.section_mm[0]))
    widths = sorted(mm(value) for value in width_values if GENERIC_WIDTH_MM[0] <= value <= GENERIC_WIDTH_MM[1])
    if not widths:
        flags.append("no_written_widths")

    # ---- strips
    angle_tol = math.radians(ANGLE_TOL_DEG)
    directions, assigned = _directions(edge_pieces + wall_pieces, angle_tol)
    edges_by_dir: dict[int, list[_Edge]] = defaultdict(list)
    walls_by_dir: dict[int, list[_Edge]] = defaultdict(list)
    for index, (a, b, handle) in enumerate(edge_pieces + wall_pieces):
        d = directions[assigned[index]]
        ta, tb = d.t(a), d.t(b)
        edge = _Edge(assigned[index], (d.s(a) + d.s(b)) / 2.0, min(ta, tb), max(ta, tb), handle)
        (edges_by_dir if index < len(edge_pieces) else walls_by_dir)[assigned[index]].append(edge)
    strips: list[_Strip] = []
    for direction, edges in sorted(edges_by_dir.items()):
        strips.extend(_pair_strips(edges, direction, widths, mm(WIDTH_TOL_MM), (mm(GENERIC_WIDTH_MM[0]), mm(GENERIC_WIDTH_MM[1])),
                                   mm(OFFSET_TOL_MM), mm(MIN_STRIP_MM), len(strips)))
    wall_strips: list[_Strip] = []
    for direction, edges in sorted(walls_by_dir.items()):
        wall_strips.extend(_pair_strips(edges, direction, (), 0.0, (mm(WALL_WIDTH_MM[0]), mm(WALL_WIDTH_MM[1])),
                                        mm(OFFSET_TOL_MM), mm(MIN_STRIP_MM), 100000 + len(wall_strips)))
    supports: list[_Support] = list(column_polys)
    for strip in wall_strips:
        d = directions[strip.direction]
        supports.append(_Support(SUPPORT_WALL, _rect(d, strip.t0, strip.t1, strip.s_lo, strip.s_hi), tuple(sorted(strip.handles))))
    for strip in strips:
        d = directions[strip.direction]
        supports.append(_Support(SUPPORT_BEAM, _rect(d, strip.t0, strip.t1, strip.s_lo, strip.s_hi), tuple(sorted(strip.handles)),
                                 strip=strip.sid, direction=strip.direction))
    edges_index: dict[tuple[int, float], list[_Edge]] = {}
    for direction, edges in edges_by_dir.items():
        grouped: dict[float, list[_Edge]] = defaultdict(list)
        for edge in edges:
            grouped[edge.s].append(edge)
        for offset, group in grouped.items():
            runs: list[_Edge] = []
            for edge in sorted(group, key=lambda item: item.t0):
                if runs and edge.t0 <= runs[-1].t1 + mm(OFFSET_TOL_MM):
                    runs[-1].t1 = max(runs[-1].t1, edge.t1)
                else:
                    runs.append(_Edge(direction, offset, edge.t0, edge.t1, edge.handle))
            edges_index[(direction, offset)] = runs

    # ---- lines
    lines = _join_lines(strips, directions, supports, edges_index, mm)
    strip_line = {strip.sid: line.lid for line in lines for strip in line.strips}
    # a member framing in breaks the edge on its side: the joined line still carries the end there
    gaps: list[_Support] = []
    for line in lines:
        d = directions[line.direction]
        for a, b in zip(line.strips, line.strips[1:]):
            if b.t0 > a.t1:
                gaps.append(_Support(
                    SUPPORT_BEAM, _rect(d, a.t1, b.t0, min(a.s_lo, b.s_lo), max(a.s_hi, b.s_hi)),
                    tuple(sorted(set(a.handles) | set(b.handles))), strip=a.sid, direction=line.direction,
                ))
    extended = _run_on(lines, edges_index, supports + gaps, directions, mm)
    if extended:
        supports = [support for support in supports if support.strip not in extended]
        for strip in strips:
            if strip.sid in extended:
                d = directions[strip.direction]
                supports.append(_Support(SUPPORT_BEAM, _rect(d, strip.t0, strip.t1, strip.s_lo, strip.s_hi),
                                         tuple(sorted(strip.handles)), strip=strip.sid, direction=strip.direction))
    end_supports = list(supports) + gaps
    solid = [support for support in supports if support.kind != SUPPORT_BEAM]

    def anchor_strip(point: Point, rotation: float) -> _Strip | None:
        return _anchor_strip(point, rotation, strips, gaps, solid, directions, mm(ANCHOR_TOL_MM))

    # ---- anchor marks
    leaders = {id(head.entity): _leader(stack, leader_pieces) for head, stack, _ in marks_found}
    taken = {found[1] for found in leaders.values() if found is not None}
    mark_texts: list[BeamMarkText] = []
    for head, stack, parsed in marks_found:
        anchor = None
        basis = None
        leader_handle = None
        leader = leaders[id(head.entity)]
        beside = None
        if leader is None:
            beside = _strip_beside(head, stack, strips, directions)
            if beside is None:
                leader = _bracket_leader(stack, leader_pieces, taken)
        if leader is not None:
            leader_handle = leader[1]
            if anchor_strip(leader[0], head.rotation) is not None:
                anchor, basis = leader[0], "leader"
            else:
                basis = "leader_off_beam"
        elif beside is not None:
            anchor, basis = beside[1], "beside"
        mark_texts.append(BeamMarkText(
            handle=head.handle, text=" | ".join(line.value for line in stack), mark=parsed["mark"],
            family=parsed["family"], span_count=parsed["span_count"], cantilever=parsed["cantilever"],
            section_mm=parsed["section_mm"], level_diff_m=parsed["level_diff_m"], level_handle=parsed["level_handle"],
            lines=tuple((line.handle, line.value) for line in stack), rotation_deg=head.rotation,
            anchor=anchor, anchor_basis=basis, leader_handle=leader_handle,
        ))

    # ---- in-situ texts (not in a stack)
    loose = [text for text in texts if id(text.entity) not in stacked]
    in_situ = [_block(text, loose) for text in loose
               if SECTION_ONLY_RE.match(text.value) or LEVEL_DIFF_RE.match(text.value) or LEVEL_NOTE_RE.match(text.value)]

    # ---- sections by mark
    definitions: dict[str, set[tuple[int, int]]] = defaultdict(set)
    definition_handles: dict[str, list[str]] = defaultdict(list)
    for mark in mark_texts:
        if mark.section_mm is not None:
            definitions[mark.mark].add(mark.section_mm)
            definition_handles[mark.mark].append(mark.handle)
    table_sections: dict[str, tuple[tuple[int, int], str]] = {}
    for row in table_rows:
        key = _mark_key(row.mark)
        if key:
            table_sections[key] = (tuple(int(value) for value in row.section_mm), row.mark_handle)

    beams: list[Beam] = []
    claimed: dict[int, set[int]] = defaultdict(set)
    line_by_id = {line.lid: line for line in lines}
    per_line: dict[int, list[tuple[float, BeamMarkText]]] = defaultdict(list)
    unplaced: list[BeamMarkText] = []
    for mark in mark_texts:
        if mark.anchor is None:
            unplaced.append(mark)
            continue
        strip = anchor_strip(mark.anchor, mark.rotation_deg)
        if strip is None:
            unplaced.append(mark)
            continue
        line = line_by_id[strip_line[strip.sid]]
        per_line[line.lid].append((directions[line.direction].t(mark.anchor), mark))

    line_rank: dict[int, tuple[int, bool]] = {}
    for lid, anchored in per_line.items():
        ranks = []
        for _, mark in anchored:
            section, _, _ = _section_for(mark, definitions, definition_handles, table_sections, [])
            if section is not None:
                ranks.append((section[1], mark.family in FRAME_FAMILIES))
        if ranks:
            line_rank[lid] = max(ranks)

    placements: dict[str, tuple[_Line, list[tuple[float, float]], str, list[str]]] = {}
    for lid, anchored in per_line.items():
        line = line_by_id[lid]
        own = line_rank.get(lid)

        def deeper(support: _Support, own: tuple[int, bool] | None = own) -> bool:
            other = line_rank.get(strip_line.get(support.strip, -1))
            return own is not None and other is not None and other > own

        placements.update(_place_marks(line, anchored, directions, supports, mm, deeper))

    for mark in mark_texts:
        reasons: list[str] = []
        section, section_basis, section_handles = _section_for(mark, definitions, definition_handles, table_sections, reasons)
        placement = placements.get(mark.handle)
        if placement is None:
            if mark.anchor_basis == "leader_off_beam":
                reasons.append("leader_end_not_on_paired_beam_lines")
            elif mark.anchor is None:
                reasons.append("no_leader_or_adjacent_beam")
            else:
                reasons.append("anchor_not_on_paired_beam_lines")
            beams.append(Beam(mark.handle, mark.mark, mark.family, mark, section, section_basis, section_handles, (), None,
                              "unplaced", tuple(reasons), None))
            continue
        line, ranges, segmentation, place_reasons = placement
        reasons.extend(place_reasons)
        spans = _spans(line, ranges, mark, section, section_basis, section_handles, directions, end_supports, in_situ, k, mm)
        for span_range in ranges:
            claimed[line.lid].add(_range_key(span_range))
        expected = mark.pieces
        status = "resolved" if expected is not None and expected == len(spans) and not place_reasons else "partial"
        if expected is None:
            reasons.append("span_count_not_written")
        beams.append(Beam(mark.handle, mark.mark, mark.family, mark, section, section_basis, section_handles, tuple(spans),
                          segmentation, status, tuple(dict.fromkeys(reasons)), line.lid))

    orphans = _orphans(lines, placements, directions, k)
    return BeamPlan(
        drawing_id=view.drawing_id, view_key=view.key, status=STATUS_READ, mm_per_unit=k,
        beams=tuple(beams), orphans=tuple(orphans), marks=tuple(mark_texts),
        widths_mm=tuple(sorted(width_values)), flags=tuple(flags),
    )


def _mark_key(text: str) -> str | None:
    match = MARK_LINE_RE.match(str(text or "").strip())
    if match is None:
        return None
    return f"{match.group('family').upper()}{int(match.group('number'))}{match.group('suffix') or ''}"


def _range_key(span_range: tuple[float, float]) -> int:
    return int(round(span_range[0] * 1000))


def _section_for(
    mark: BeamMarkText,
    definitions: Mapping[str, set[tuple[int, int]]],
    definition_handles: Mapping[str, list[str]],
    table_sections: Mapping[str, tuple[tuple[int, int], str]],
    reasons: list[str],
) -> tuple[tuple[int, int] | None, str | None, tuple[str, ...]]:
    if mark.section_mm is not None:
        return mark.section_mm, "concentrated", (mark.handle,)
    found = definitions.get(mark.mark) or set()
    if len(found) == 1:
        return next(iter(found)), "same_mark_on_view", tuple(definition_handles[mark.mark])
    if len(found) > 1:
        reasons.append("same_mark_sections_disagree")
        return None, None, tuple(definition_handles[mark.mark])
    if mark.mark in table_sections:
        section, handle = table_sections[mark.mark]
        return section, "beam_table", (handle,)
    reasons.append("section_not_written")
    return None, None, ()


# --------------------------------------------------------------------------- lines and spans


def _run_on(
    lines: Sequence[_Line], edges_index: Mapping[tuple[int, float], Sequence[_Edge]], members: Sequence[_Support],
    directions: Sequence[_Dir], mm: Any,
) -> set[int]:
    """Lines that end on nothing, up to the face of the first member across the line when no other
    strip on the line's centre lies between: along one edge of the end strip that runs on alone to
    the face (the other edge left off or drawn on another layer; at most ``BRIDGE_MAX_MM``,
    ``one_edge_drawn``), or across a gap of at most ``END_GAP_MM`` where both edges stop short
    (``end_gap_closed``). The stretch and its reason are kept in the strip's ``run_on``. Returns
    the ids of the strips extended."""

    tol = mm(SUPPORT_TOL_MM)
    reach = mm(END_TOL_MM + SUPPORT_TOL_MM)
    extended: set[int] = set()
    for line in lines:
        for forward in (True, False):
            strip = line.strips[-1] if forward else line.strips[0]
            d = directions[strip.direction]
            faces = []
            collinear = []
            for member in members:
                if member.strip == strip.sid:
                    continue
                if member.kind == SUPPORT_BEAM and member.direction == strip.direction:
                    offsets = [d.s(corner) for corner in member.polygon]
                    if min(offsets) - tol <= strip.centre <= max(offsets) + tol:
                        along = [d.t(corner) for corner in member.polygon]
                        collinear.append((min(along), max(along)))
                    continue
                interval = _line_interval(d, strip.centre, member.polygon, 0.0)
                if interval is not None:
                    faces.append(interval)
            end = strip.t1 if forward else strip.t0
            if any(low - reach <= end <= high + reach for low, high in faces):
                continue
            ahead = [low if forward else high for low, high in faces if (low > end if forward else high < end)]
            if not ahead:
                continue
            face = min(ahead) if forward else max(ahead)
            if any(low < max(end, face) and high > min(end, face) for low, high in collinear):
                continue
            stops = []
            for offset in (strip.s_lo, strip.s_hi):
                for edge in edges_index.get((strip.direction, offset), ()):
                    if edge.t0 - mm(OFFSET_TOL_MM) <= end <= edge.t1 + mm(OFFSET_TOL_MM):
                        stop = edge.t1 if forward else edge.t0
                        if abs(stop - end) > mm(MIN_STRIP_MM):
                            stops.append((stop, edge.handle))
            if len(stops) == 1 and abs(stops[0][0] - face) <= tol and abs(stops[0][0] - end) <= mm(BRIDGE_MAX_MM):
                target, reason = stops[0][0], "one_edge_drawn"
                strip.handles.add(stops[0][1])
            elif not stops and abs(face - end) <= mm(END_GAP_MM):
                target, reason = face, "end_gap_closed"
            else:
                continue
            strip.run_on.append((min(end, target), max(end, target), reason))
            if forward:
                strip.t1 = target
            else:
                strip.t0 = target
            extended.add(strip.sid)
    return extended


def _join_lines(
    strips: Sequence[_Strip], directions: Sequence[_Dir], supports: Sequence[_Support],
    edges_index: Mapping[tuple[int, float], Sequence[_Edge]], mm: Any,
) -> list[_Line]:
    by_dir: dict[int, list[_Strip]] = defaultdict(list)
    for strip in strips:
        by_dir[strip.direction].append(strip)
    following: dict[int, int] = {}
    preceding: dict[int, int] = {}
    for direction, group in by_dir.items():
        d = directions[direction]
        ordered = sorted(group, key=lambda strip: strip.t0)
        for strip in ordered:
            best: tuple[float, _Strip] | None = None
            for other in ordered:
                if other.sid == strip.sid or other.t0 < strip.t1 - mm(NOISE_GAP_MM):
                    continue
                gap = other.t0 - strip.t1
                if gap > mm(BRIDGE_MAX_MM):
                    continue
                if abs(other.centre - strip.centre) > max(strip.width, other.width) / 2.0 + mm(OFFSET_TOL_MM):
                    continue
                if best is not None and gap >= best[0]:
                    continue
                if _bridged(strip, other, d, supports, edges_index, mm):
                    best = (gap, other)
            if best is not None:
                other = best[1]
                if other.sid in preceding:
                    previous = preceding[other.sid]
                    previous_gap = other.t0 - next(s for s in group if s.sid == previous).t1
                    if previous_gap <= best[0]:
                        continue
                    following.pop(previous, None)
                following[strip.sid] = other.sid
                preceding[other.sid] = strip.sid
    by_id = {strip.sid: strip for strip in strips}
    lines: list[_Line] = []
    for strip in sorted(strips, key=lambda item: (item.direction, item.centre, item.t0)):
        if strip.sid in preceding:
            continue
        chain = [strip]
        while chain[-1].sid in following:
            chain.append(by_id[following[chain[-1].sid]])
        lines.append(_Line(len(lines), strip.direction, chain))
    return lines


def _bridged(
    a: _Strip, b: _Strip, d: _Dir, supports: Sequence[_Support],
    edges_index: Mapping[tuple[int, float], Sequence[_Edge]], mm: Any,
) -> bool:
    gap0, gap1 = a.t1, b.t0
    if gap1 - gap0 <= mm(NOISE_GAP_MM):
        return True
    for s_a, s_b in ((a.s_lo, b.s_lo), (a.s_hi, b.s_hi)):
        if abs(s_a - s_b) > mm(OFFSET_TOL_MM):
            continue
        for edge in edges_index.get((a.direction, s_a), ()):
            if edge.t0 <= gap0 + mm(OFFSET_TOL_MM) and edge.t1 >= gap1 - mm(OFFSET_TOL_MM):
                return True
    centre = (a.centre + b.centre) / 2.0
    band = (min(a.s_lo, b.s_lo), max(a.s_hi, b.s_hi))
    covered: list[tuple[float, float]] = []
    for support in supports:
        if support.strip in (a.sid, b.sid):
            continue
        if support.kind == SUPPORT_BEAM and support.direction == a.direction:
            continue
        offsets = (centre, *band) if support.kind == SUPPORT_BEAM else (centre,)
        for offset in offsets:
            interval = _line_interval(d, offset, support.polygon, mm(SUPPORT_TOL_MM))
            if interval is not None and interval[1] >= gap0 and interval[0] <= gap1:
                covered.append(interval)
                break
    if not covered:
        return False
    covered.sort()
    reach = gap0
    for low, high in covered:
        if low > reach + mm(NOISE_GAP_MM):
            return False
        reach = max(reach, high)
        if reach >= gap1:
            return True
    return reach >= gap1 - mm(NOISE_GAP_MM)


def _line_supports(
    line: _Line, d: _Dir, supports: Sequence[_Support], mm: Any, *, touching: bool = False,
) -> list[tuple[float, float, _Support]]:
    """Supports the line's centre line passes through; with ``touching`` also crossing beams drawn
    broken on both sides of the line (a beam strip ending on each edge over one stretch). Found
    within ``SUPPORT_TOL_MM``; the range returned is the support's faces along the line."""

    found = []
    own = {strip.sid for strip in line.strips}
    centre = line.centre
    half = max(strip.width for strip in line.strips) / 2.0
    tol = mm(SUPPORT_TOL_MM)
    sides: dict[str, list[tuple[float, float, _Support]]] = {"low": [], "high": []}
    for support in supports:
        if support.strip in own:
            continue
        if support.kind == SUPPORT_BEAM and support.direction == line.direction:
            continue
        interval = _line_interval(d, centre, support.polygon, tol)
        if interval is None:
            if touching and support.kind == SUPPORT_BEAM:
                for side, offset in (("low", centre - half), ("high", centre + half)):
                    edge = _line_interval(d, offset, support.polygon, tol)
                    if edge is not None and line.t0 - mm(END_TOL_MM) <= edge[1] and edge[0] <= line.t1 + mm(END_TOL_MM):
                        sides[side].append((edge[0] + tol, edge[1] - tol, support))
            continue
        if interval[1] < line.t0 - mm(END_TOL_MM) or interval[0] > line.t1 + mm(END_TOL_MM):
            continue
        found.append((interval[0] + tol, interval[1] - tol, support))
    for low_a, high_a, support in sides["low"]:
        for low_b, high_b, _ in sides["high"]:
            if min(high_a, high_b) - max(low_a, low_b) > 0.5 * min(high_a - low_a, high_b - low_b):
                found.append((min(low_a, low_b), max(high_a, high_b), support))
                break
    return found


def _segment(
    line: _Line, d: _Dir, supports: Sequence[_Support], mode: str, mm: Any,
    deeper: Any = None,
) -> list[tuple[float, float]]:
    interior = []
    for low, high, support in _line_supports(line, d, supports, mm, touching=mode != "strong"):
        if mode == "strong" and support.kind == SUPPORT_BEAM:
            continue
        if mode == "deeper" and support.kind == SUPPORT_BEAM and (deeper is None or not deeper(support)):
            continue
        middle = (low + high) / 2.0
        if line.t0 + mm(END_TOL_MM) < middle < line.t1 - mm(END_TOL_MM):
            interior.append((max(low, line.t0), min(high, line.t1)))
    interior.sort()
    merged: list[list[float]] = []
    for low, high in interior:
        if merged and low <= merged[-1][1] + mm(NOISE_GAP_MM):
            merged[-1][1] = max(merged[-1][1], high)
        else:
            merged.append([low, high])
    spans = []
    start = line.t0
    for low, high in merged:
        if low - start > mm(MIN_STRIP_MM):
            spans.append((start, low))
        start = max(start, high)
    if line.t1 - start > mm(MIN_STRIP_MM):
        spans.append((start, line.t1))
    return spans


def _place_marks(
    line: _Line, anchored: Sequence[tuple[float, BeamMarkText]], directions: Sequence[_Dir],
    supports: Sequence[_Support], mm: Any, deeper: Any = None,
) -> dict[str, tuple[_Line, list[tuple[float, float]], str, list[str]]]:
    """Spans of the marks on one line: between columns and walls (``strong``), also at crossing
    beams deeper than this one (``deeper``), or at every crossing beam (``all``); the first
    reading that gives every mark its written count wins, else the one that gives the most."""

    d = directions[line.direction]
    anchored = sorted(anchored, key=lambda item: item[0])
    best: tuple[int, str, dict[str, tuple[list[tuple[float, float]], list[str]]]] | None = None
    for mode in ("strong", "deeper", "all"):
        spans = _segment(line, d, supports, mode, mm, deeper)
        if not spans:
            continue
        result = _partition(spans, anchored)
        score = sum(1 for ranges, reasons in result.values() if not reasons)
        if best is None or score > best[0]:
            best = (score, mode, result)
        if score == len(anchored):
            break
    if best is None:
        return {}
    _, mode, result = best
    return {handle: (line, ranges, mode, reasons) for handle, (ranges, reasons) in result.items()}


def _span_index(spans: Sequence[tuple[float, float]], t: float) -> int:
    for index, (low, high) in enumerate(spans):
        if low <= t <= high:
            return index
    return min(range(len(spans)), key=lambda index: min(abs(spans[index][0] - t), abs(spans[index][1] - t)))


def _partition(
    spans: Sequence[tuple[float, float]], anchored: Sequence[tuple[float, BeamMarkText]],
) -> dict[str, tuple[list[tuple[float, float]], list[str]]]:
    count = len(spans)
    anchors = [(_span_index(spans, t), mark) for t, mark in anchored]
    result: dict[str, tuple[list[tuple[float, float]], list[str]]] = {}
    pieces = [mark.pieces for _, mark in anchors]
    if all(value is not None for value in pieces) and sum(pieces) == count:
        start = 0
        ok = True
        blocks = []
        for (index, mark), size in zip(anchors, pieces):
            if not start <= index < start + size:
                ok = False
                break
            blocks.append((start, start + size))
            start += size
        if ok:
            for (index, mark), (low, high) in zip(anchors, blocks):
                result[mark.handle] = (list(spans[low:high]), [])
            return result
    anchor_spans = [index for index, _ in anchors]
    for position, (index, mark) in enumerate(anchors):
        low_bound = max((other for other in anchor_spans[:position] if other < index), default=-1) + 1
        high_bound = min((other for other in anchor_spans[position + 1:] if other > index), default=count) - 1
        if any(other == index for pos, other in enumerate(anchor_spans) if pos != position):
            result[mark.handle] = ([spans[index]], ["anchor_span_shared"])
            continue
        size = mark.pieces
        if size is None:
            result[mark.handle] = (list(spans[low_bound:high_bound + 1]), [])
            continue
        options = [start for start in range(index - size + 1, index + 1)
                   if start >= low_bound and start + size - 1 <= high_bound]
        if len(options) == 1:
            start = options[0]
            result[mark.handle] = (list(spans[start:start + size]), [])
            continue
        closed = [start for start in options if start == low_bound and start + size - 1 == high_bound]
        if len(closed) == 1:
            start = closed[0]
            result[mark.handle] = (list(spans[start:start + size]), [])
            continue
        if not options:
            room = high_bound - low_bound + 1
            reason = "fewer_spans_than_written" if room < size else "span_extent_ambiguous"
            result[mark.handle] = (list(spans[low_bound:high_bound + 1]) if room < size else [spans[index]], [reason])
            continue
        result[mark.handle] = ([spans[index]], ["span_extent_ambiguous"])
    return result


def _end_support(line: _Line, d: _Dir, t: float, supports: Sequence[_Support], mm: Any) -> SpanEnd:
    point = d.point(t, line.centre)
    best: tuple[int, _Support] | None = None
    rank = {SUPPORT_COLUMN: 0, SUPPORT_WALL: 1, SUPPORT_BEAM: 2}
    reach = mm(END_TOL_MM + SUPPORT_TOL_MM)
    for low, high, support in _line_supports(line, d, supports, mm):
        if low - reach <= t <= high + reach:
            if best is None or rank[support.kind] < best[0]:
                best = (rank[support.kind], support)
    if best is None:
        return SpanEnd(SUPPORT_FREE, (), point)
    return SpanEnd(best[1].kind, best[1].handles, point)


def _spans(
    line: _Line, ranges: Sequence[tuple[float, float]], mark: BeamMarkText,
    section: tuple[int, int] | None, section_basis: str | None, section_handles: tuple[str, ...],
    directions: Sequence[_Dir], supports: Sequence[_Support], in_situ: Sequence[tuple[_Text, ...]], k: float, mm: Any,
) -> list[BeamSpan]:
    d = directions[line.direction]
    spans = []
    for index, (t0, t1) in enumerate(ranges):
        pieces = [strip for strip in line.strips if strip.t1 > t0 and strip.t0 < t1]
        weight = sum(min(strip.t1, t1) - max(strip.t0, t0) for strip in pieces) or 1.0
        centre = sum(strip.centre * (min(strip.t1, t1) - max(strip.t0, t0)) for strip in pieces) / weight if pieces else line.centre
        main = max(pieces, key=lambda strip: min(strip.t1, t1) - max(strip.t0, t0)) if pieces else None
        width_mm = (main.width * k) if main is not None else 0.0
        flags: list[str] = []
        if pieces and max(abs(strip.width - main.width) for strip in pieces) > mm(OFFSET_TOL_MM):
            flags.append("width_varies_in_span")
        flags.extend(dict.fromkeys(reason for strip in pieces for low, high, reason in strip.run_on if low < t1 and high > t0))
        span_section, span_basis, span_handles = section, section_basis, section_handles
        level_diff, level_basis, level_handles = 0.0, "none_written", ()
        level_abs: tuple[float, str, tuple[str, ...]] | None = None
        if mark.level_diff_m is not None:
            level_diff, level_basis, level_handles = mark.level_diff_m, "concentrated", (mark.level_handle or mark.handle,)
        for block in in_situ:
            text = block[0]
            if not _parallel(text.rotation, d):
                continue
            if not t0 <= d.t(text.centre) <= t1:
                continue
            if min(abs(d.s(line_text.centre) - centre) for line_text in block) > IN_SITU_HEIGHTS * text.height:
                continue
            if _nearer_line_exists(block, d, centre, line, supports):
                continue
            only = SECTION_ONLY_RE.match(text.value)
            if only:
                span_section = (int(only.group("b")), int(only.group("h")))
                span_basis, span_handles = "in_situ", (text.handle,)
                continue
            level = LEVEL_DIFF_RE.match(text.value)
            if level:
                level_diff, level_basis, level_handles = float(level.group("value")), "in_situ", (text.handle,)
                continue
            note = LEVEL_NOTE_RE.match(text.value)
            if note:
                level_abs = (float(note.group("value")), "top" if note.group("face") == "顶" else "bottom", (text.handle,))
        if span_section is not None and abs(span_section[0] - width_mm) > WIDTH_TOL_MM:
            flags.append("drawn_width_differs_from_section")
        start_support = _end_support(line, d, t0, supports, mm)
        end_support = _end_support(line, d, t1, supports, mm)
        spans.append(BeamSpan(
            index=index, start=d.point(t0, centre), end=d.point(t1, centre), length_mm=(t1 - t0) * k,
            drawn_width_mm=round(width_mm, 1), section_mm=span_section, section_basis=span_basis,
            section_handles=span_handles, level_diff_m=level_diff, level_basis=level_basis, level_handles=level_handles,
            start_support=start_support, end_support=end_support,
            edge_handles=tuple(sorted({handle for strip in pieces for handle in strip.handles})), flags=tuple(flags),
            level_abs_m=level_abs[0] if level_abs else None, level_abs_face=level_abs[1] if level_abs else None,
            level_abs_handles=level_abs[2] if level_abs else (),
        ))
    return spans


def _parallel(rotation: float, d: _Dir) -> bool:
    angle = math.radians(rotation) % math.pi
    return _angle_gap(angle, d.angle) <= math.radians(TEXT_ANGLE_TOL_DEG)


def _nearer_line_exists(block: Sequence[_Text], d: _Dir, centre: float, line: _Line, supports: Sequence[_Support]) -> bool:
    """Whether another parallel line beside the block's first text is nearer to the block (its
    nearest line of text) than the line at ``centre``."""

    own = min(abs(d.s(text.centre) - centre) for text in block)
    t = d.t(block[0].centre)
    for support in supports:
        if support.kind != SUPPORT_BEAM or support.direction != line.direction:
            continue
        if any(strip.sid == support.strip for strip in line.strips):
            continue
        offsets = [d.s(point) for point in support.polygon]
        ts = [d.t(point) for point in support.polygon]
        if not min(ts) <= t <= max(ts):
            continue
        other = (min(offsets) + max(offsets)) / 2.0
        if min(abs(d.s(text.centre) - other) for text in block) < own:
            return True
    return False


def _block(text: _Text, texts: Sequence[_Text]) -> tuple[_Text, ...]:
    """The column of 原位标注 lines an in-situ text is written in, itself first: texts of the same
    rotation and height with left edges within ``STACK_ALIGN_HEIGHTS`` and a line pitch of at most
    ``STACK_PITCH_HEIGHTS``, above and below it."""

    h = text.height
    lines = [text]
    used = {id(text.entity)}
    for sign in (1.0, -1.0):
        current = text
        for _ in range(STACK_MAX_LINES):
            best: tuple[float, _Text] | None = None
            for other in texts:
                if id(other.entity) in used or not _same_rotation(other.rotation, text.rotation):
                    continue
                if abs(other.height - h) > 0.25 * h or abs(other.left - text.left) > STACK_ALIGN_HEIGHTS * h:
                    continue
                step = sign * (current.mid_v - other.mid_v)
                if 0.5 * h <= step <= STACK_PITCH_HEIGHTS * h and (best is None or step < best[0]):
                    best = (step, other)
            if best is None:
                break
            current = best[1]
            used.add(id(current.entity))
            lines.append(current)
    return tuple(lines)


def _strip_at(
    point: Point, head: _Text | None, strips: Sequence[_Strip], directions: Sequence[_Dir], tol: float,
    *, rotation: float | None = None,
) -> _Strip | None:
    rotation = head.rotation if head is not None else rotation
    found = []
    for strip in strips:
        d = directions[strip.direction]
        s, t = d.s(point), d.t(point)
        if strip.s_lo - tol <= s <= strip.s_hi + tol and strip.t0 - tol <= t <= strip.t1 + tol:
            parallel = rotation is not None and _parallel(rotation, d)
            inside = strip.s_lo <= s <= strip.s_hi
            found.append((not parallel, not inside, abs(s - strip.centre), strip.sid, strip))
    if not found:
        return None
    found.sort(key=lambda item: item[:4])
    best = found[0]
    if best[0] and any(not item[0] for item in found):
        return None
    if best[0]:
        return None
    return best[4]


def _anchor_strip(
    point: Point, rotation: float, strips: Sequence[_Strip], gaps: Sequence[_Support], solid: Sequence[_Support],
    directions: Sequence[_Dir], tol: float,
) -> _Strip | None:
    """The strip a leader end lies on. Where a member framing in from one side breaks the line's
    edge there is no pair of edges: an end in that break belongs to the line (its strip before the
    break), unless the end is in a column, a wall or a crossing beam's strip."""

    strip = _strip_at(point, None, strips, directions, tol, rotation=rotation)
    if strip is not None:
        return strip
    for other in strips:
        d = directions[other.direction]
        if other.s_lo <= d.s(point) <= other.s_hi and other.t0 <= d.t(point) <= other.t1:
            return None
    if any(_contains(support.polygon, point) for support in solid):
        return None
    best: tuple[float, int] | None = None
    for gap in gaps:
        d = directions[gap.direction]
        if not _parallel(rotation, d):
            continue
        offsets = [d.s(corner) for corner in gap.polygon]
        along = [d.t(corner) for corner in gap.polygon]
        s, t = d.s(point), d.t(point)
        if not (min(offsets) - tol <= s <= max(offsets) + tol and min(along) <= t <= max(along)):
            continue
        distance = abs(s - (min(offsets) + max(offsets)) / 2.0)
        if best is None or distance < best[0]:
            best = (distance, gap.strip)
    if best is None:
        return None
    return next(strip for strip in strips if strip.sid == best[1])


def _contains(polygon: Sequence[Point], point: Point) -> bool:
    x, y = point
    inside = False
    for (x0, y0), (x1, y1) in zip(polygon, [*polygon[1:], polygon[0]]):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            inside = not inside
    return inside


def _strip_beside(head: _Text, stack: Sequence[_Text], strips: Sequence[_Strip], directions: Sequence[_Dir]) -> tuple[_Strip, Point] | None:
    reach = NEAR_TEXT_HEIGHTS * head.height
    best: tuple[float, _Strip, Point] | None = None
    centre = head.centre
    for strip in strips:
        d = directions[strip.direction]
        if not _parallel(head.rotation, d):
            continue
        t = d.t(centre)
        if not strip.t0 <= t <= strip.t1:
            continue
        distance = abs(d.s(centre) - strip.centre)
        if distance > reach:
            continue
        if best is None or distance < best[0]:
            best = (distance, strip, d.point(t, strip.centre))
    if best is None:
        return None
    return best[1], best[2]


def _orphans(lines: Sequence[_Line], placements: Mapping[str, Any], directions: Sequence[_Dir], k: float) -> list[OrphanSpan]:
    used: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for line, ranges, _, _ in placements.values():
        used[line.lid].extend(ranges)
    orphans = []
    for line in lines:
        d = directions[line.direction]
        taken = sorted(used.get(line.lid, ()))
        cursor = line.t0
        free: list[tuple[float, float]] = []
        for low, high in taken:
            if low - cursor > 1e-6:
                free.append((cursor, low))
            cursor = max(cursor, high)
        if line.t1 - cursor > 1e-6:
            free.append((cursor, line.t1))
        for low, high in free:
            pieces = [strip for strip in line.strips if strip.t1 > low and strip.t0 < high]
            if not pieces:
                continue
            length = sum(min(strip.t1, high) - max(strip.t0, low) for strip in pieces)
            if length * k < 2.0 * max(strip.width for strip in pieces) * k:
                continue
            main = max(pieces, key=lambda strip: min(strip.t1, high) - max(strip.t0, low))
            orphans.append(OrphanSpan(
                line_id=line.lid, start=d.point(max(low, pieces[0].t0), main.centre), end=d.point(min(high, pieces[-1].t1), main.centre),
                drawn_width_mm=round(main.width * k, 1),
                edge_handles=tuple(sorted({handle for strip in pieces for handle in strip.handles})),
                reason="no_mark_reaches" if line.lid not in used else "beyond_marked_spans",
            ))
    return orphans


__all__ = [
    "BEAM_PLAN_VERSION",
    "BEAM_VIEW_TYPES",
    "Beam",
    "BeamMarkText",
    "BeamPlan",
    "BeamSpan",
    "OrphanSpan",
    "SpanEnd",
    "read_beam_plan",
]
