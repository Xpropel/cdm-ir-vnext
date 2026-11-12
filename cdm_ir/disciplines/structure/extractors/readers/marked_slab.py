"""Marked slabs (有编号的板, e.g. the raft BPB01): mark, outline, values and occurrences.

``read_marked_slabs(sheet, *, related=(), units=None, peers=()) -> tuple[MarkedSlab, ...]``

1. Mark: a text such as ``BPB01 h=600`` (``LB|WB|XB|YXB|PTB|BPB|LPB`` + number, or ``B`` +
   number followed by ``h=``); ``h=N`` gives the thickness (``basis = mark_text``).
2. Outline: a closed region (closed polyline, or LINEs joined end to end; the same ring
   drawn twice counts once) on an outline layer (roles ``raft``, ``slab_edge``) containing
   the far end of the mark's leader, or the mark itself when there is no leader. A leader
   is a line or polyline on the mark's own layer or on a text / annotation layer (never a
   dimension or axis line) that starts next to the mark. Among the regions containing that
   point, one nested in another with a side shorter than 1500 mm (a sump pit) is dropped;
   of the rest the smallest is taken when every larger one holds another mark's leader end
   or text (a slab inside a slab), otherwise ``outline_status = "outline_ambiguous"``. No
   region → ``outline_unresolved``. Without an outline only the text is kept.
3. Bottom or top elevation: a ``板底标高`` / ``板面标高`` / ``板顶标高`` text next to the mark
   (within three text heights) or inside the outline (``basis = adjacent_text``).
4. Notes on the mark's sheet and on the sheets where it occurs whose sentence names the slab
   (``筏板`` / ``基础`` for rafts, or the mark itself) corroborate thickness, bottom
   elevation, concrete grade and impermeability grade; free texts such as
   ``混凝土:C35;抗渗等级:P8`` count only on a sheet whose title names the slab
   (``basis = detail_text``). A text or note of a view that draws something else (a detail
   or section whose title does not name the slab, an untitled one) is that view's object's,
   never the slab's. Equal values are ``corroboration``; different values are all
   kept under ``conflicts`` (status ``conflict``) — the drawing is not overruled.
5. Axis extent: the labelled axes inside the outline and how far it overhangs the outer
   ones, in mm when the unit factor is proven.
6. Another sheet's outline with the same axis labels, overhangs and size (within 50 mm)
   is a further occurrence (``matched_by = same_axis_relative_outline``), unless that
   outline holds another mark's leader end or text; one outline per sheet and place.
7. Top elevation = bottom + thickness (``basis = derived_bottom_plus_thickness``).
8. Rebar inside the outline: spec texts and category labels (``板顶筋``…) listed raw with
   handles. ``rebar_roles`` pairs each spec with the label written on its line just before
   it (``板顶附加筋`` → top, additional; ``板底通长筋`` → bottom, through; ``板顶筋`` → top,
   continuity unstated) and with the bar line it is written on (horizontal → X, vertical →
   Y; the labelled axes nearest its ends). What is not drawn stays None.
9. Features: labels inside an occurrence's outline naming a pit (``800x800x800(h)集水坑``,
   ``电梯基坑``), a 22G101-3 foundation beam (``JL2(2)400x1100``) or a post-cast strip
   (``后浇带``). A pit is placed at its leader's far end (a line from the label, or a shelf
   under it and the line on from the shelf's end), else at the label; a beam on the
   midline of the two parallel foundation lines its width apart nearest the label, with
   the labelled axis on that midline and the axes at the lines' ends. Only what is drawn
   is reported: no strip label means none is listed.

Handles: a slab spans sheets, so every value and occurrence carries ``refs`` —
``(drawing_id, handle)`` pairs. ``MarkedSlab.handles`` lists only handles on the slab's own
drawing (``drawing_id``); ``handles_by_drawing`` groups all of them per drawing.
``MarkedValue.handles`` are on ``MarkedValue.drawing_id`` (for a conflict, the first
statement's drawing).

Elevations in metres, lengths in millimetres; mm values only with a proven unit factor
(``units`` from ``project_unit_factors``, or ``peers`` for ``unit_factor``).
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from types import MappingProxyType
from typing import Any

from .entities import Box, Entity, Point, Sheet, box_gap, box_union, point_in_box
from .scale import UnitFactor, unit_factor
from .slab_notes import (
    FrozenMap,
    HandleRef,
    NoteClause,
    line_loops,
    note_clauses,
    owner_handle,
    point_in_polygon,
    polygon_area,
    to_plain,
)
from .subviews import SubView, split_subviews

OUTLINE_ROLES = frozenset({"raft", "slab_edge"})
LEADER_ROLES = frozenset({"beam_annotation", "note", "elevation_mark"})
NOT_LEADER_ROLES = frozenset({"dimension", "axis", "axis_annotation", "frame", "title_underline", "table", "table_text"})
MARK_RE = re.compile(
    r"^(?P<mark>(?:YXB|PTB|BPB|LPB|LB|WB|XB)-?\d+[A-Za-z]?|B-?\d+(?=\s*[,，]?\s*[hH]\s*=))"
    r"(?:\s*[,，]?\s*[hH]\s*=\s*(?P<h>\d{2,4})\s*(?:mm)?)?$"
)
SLAB_KINDS = MappingProxyType({
    "BPB": "raft", "LPB": "raft", "LB": "floor", "WB": "roof", "XB": "cantilever", "YXB": "cantilever",
    "PTB": "platform", "B": "unknown",
})
SUBJECT_WORDS = MappingProxyType({"raft": ("筏板", "基础")})
ELEVATION_TEXT_RE = re.compile(r"(?P<kind>板底|板面|板顶)标高\s*(?:为|:)?\s*(?P<num>-?\d+\.\d+)\s*(?:m|M|米)?")
THICKNESS_NOTE_RE = re.compile(r"(?<!保护层)(?<!垫层)厚(?:度)?\s*(?:为|:)?\s*(?P<num>\d{2,4})\s*(?:mm|MM|毫米)")
CONCRETE_RE = re.compile(r"(?:混凝土|砼)(?:强度)?(?:等级)?\s*(?:为|:)?\s*(?P<grade>C\d{2})(?!\d)")
IMPERMEABILITY_RE = re.compile(r"抗渗等级\s*(?:为|:)?\s*(?P<grade>P\d{1,2})(?!\d)")
EXCLUDE_CLAUSE_RE = re.compile(r"保护层|垫层")
REBAR_SPEC_RE = re.compile(r"^(?:\d{1,3})?(?:φ|Φ|Ф|%%1[3][0-9])\d{1,2}(?:@\d{2,3})?$")
REBAR_LABEL_RE = re.compile(r"^板[顶底面](?:通长|附加|分布|贯通|非贯通)?筋$")
PIT_LABEL_RE = re.compile(
    r"^(?:(?P<dims>\d{3,4}(?:\s*[xX×*]\s*\d{3,4}){1,2})\s*(?P<depth>\((?:h|H|深)\))?\s*)?"
    r"(?P<name>集水坑|集水井|电梯基坑|基坑|排水沟)$"
)
FOUNDATION_BEAM_RE = re.compile(
    r"^(?P<mark>(?:JL|JCL)\d+[A-Za-z]?)\s*(?:\((?P<spans>\d+)(?P<ends>[AB]{0,2})\))?\s*"
    r"(?P<b>\d{3,4})\s*[xX×*]\s*(?P<h>\d{3,4})"
)
POST_CAST_STRIP_RE = re.compile(r"^(?:沉降|温度|施工)?后浇带")
BEAM_LINE_ROLES = frozenset({"foundation", "beam"})
BEAM_LABEL_REACH_MM = 3000.0
BEAM_WIDTH_TOL = 0.15
ON_AXIS_TOL_MM = 100.0
MATCH_TOL_MM = 50.0
ADJACENT_HEIGHTS = 3.0
AXIS_INSIDE_TOL_MM = 50.0
PIT_MAX_SIDE_MM = 1500.0
TWIN_RING_TOL_UNITS = 0.05
OUTLINE_FOUND = "outline_found"
OUTLINE_AMBIGUOUS = "outline_ambiguous"
OUTLINE_UNRESOLVED = "outline_unresolved"
STATUS_STATED = "stated"
STATUS_CORROBORATED = "corroborated"
STATUS_CONFLICT = "conflict"
STATUS_DERIVED = "derived"
STATUS_MISSING = "missing"

# --------------------------------------------------------------------------- records


@dataclass(frozen=True, slots=True)
class Statement:
    """One place the drawing states a value: a note sentence, a text next to the mark, a
    detail text. ``agrees`` compares it with the slab's chosen value."""

    drawing_id: str
    handles: tuple[str, ...]
    raw: str
    value: float | str
    basis: str  # mark_text | adjacent_text | sheet_note_subject | detail_text
    agrees: bool
    source_raw: str = ""
    item: str | None = None


@dataclass(frozen=True, slots=True)
class MarkedValue:
    """``quantity``: ``thickness_mm`` | ``bottom_elevation_m`` | ``top_elevation_m`` |
    ``concrete_grade`` | ``impermeability_grade``. ``status``: ``stated``,
    ``corroborated``, ``conflict`` (``value`` None, every statement in ``conflicts``),
    ``derived``, ``missing``. ``handles`` resolve on ``drawing_id``; ``refs`` are every cited
    ``(drawing_id, handle)`` (the value's statements, corroboration and conflicts)."""

    quantity: str
    value: float | str | None
    raw: str | None
    handles: tuple[str, ...]
    drawing_id: str | None
    basis: str | None
    status: str
    corroboration: tuple[Statement, ...] = ()
    conflicts: tuple[Statement, ...] = ()
    reason: str | None = None
    refs: tuple[HandleRef, ...] = ()


@dataclass(frozen=True, slots=True)
class AxisExtent:
    """Outermost labelled axes inside the outline and the overhang beyond them
    (``x_min``, ``x_max``, ``y_min``, ``y_max``; positive = outline outside the axis)."""

    x: tuple[str, str] | None
    y: tuple[str, str] | None
    overhang_mm: Mapping[str, float] | None
    overhang_units: Mapping[str, float] | None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class SlabOccurrence:
    """Where the slab is drawn. ``matched_by``: ``mark_leader`` | ``mark_inside`` |
    ``same_axis_relative_outline``."""

    drawing_id: str
    formal_number: str
    view_key: str
    outline_handles: tuple[str, ...]
    outline: tuple[Point, ...]
    bbox: Box
    matched_by: str
    grid: AxisExtent
    leader_handle: str | None = None
    mark_handle: str | None = None
    size_mm: tuple[float, float] | None = None
    refs: tuple[HandleRef, ...] = ()


@dataclass(frozen=True, slots=True)
class RawText:
    """A rebar spec or category text inside the outline, verbatim."""

    drawing_id: str
    handle: str
    raw: str
    value: str
    layer: str
    role: str | None
    bbox: Box


@dataclass(frozen=True, slots=True)
class RebarRole:
    """A rebar spec inside the outline and what the drawing says about it. ``face`` (``top`` |
    ``bottom``) and ``continuity`` (``through`` | ``additional`` | ``distribution``) come from
    the label written on its line just before it; ``direction`` (``X`` | ``Y``), ``ends`` (each
    end's nearest labelled axis and offset in mm) and ``length_mm`` from the bar line it is
    written on. None wherever the drawing does not say."""

    drawing_id: str
    spec_handle: str
    spec: str
    label_handle: str | None = None
    label: str | None = None
    face: str | None = None
    continuity: str | None = None
    direction: str | None = None
    bar_handle: str | None = None
    ends: tuple[tuple[str | None, float | None], tuple[str | None, float | None]] | None = None
    length_mm: float | None = None


@dataclass(frozen=True, slots=True)
class SlabFeature:
    """Something drawn in the slab, from its label: ``kind`` ``pit`` | ``foundation_beam`` |
    ``post_cast_strip``; ``name`` the label's noun or the beam mark.

    ``dims_mm`` as written (pit ``800x800x800``; beam ``b``, ``h``); ``depth_mm`` only when the
    label marks the depth (``(h)``). ``anchor`` is where the label points (drawing units),
    ``anchor_basis`` ``leader_end`` | ``label`` | ``beam_lines``. ``bay`` holds the labelled
    axes either side of the anchor (x, then y) and ``offset_mm`` its distance from the first
    of each. A beam has ``axis`` (the labelled axis on its midline, None when off-axis),
    ``axis_range`` (the axes at its lines' ends) and ``line_handles``."""

    kind: str
    name: str
    drawing_id: str
    handle: str
    raw: str
    anchor: Point
    anchor_basis: str
    bay: tuple[tuple[str | None, str | None], tuple[str | None, str | None]]
    offset_mm: tuple[float | None, float | None]
    dims_mm: tuple[int, ...] = ()
    depth_mm: int | None = None
    spans: int | None = None
    axis: str | None = None
    axis_range: tuple[str | None, str | None] | None = None
    leader_handles: tuple[str, ...] = ()
    line_handles: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MarkedSlab:
    """A slab with a mark. ``mark_key`` is the stable key (mark without separators).

    ``outline_status``: ``outline_found`` | ``outline_ambiguous`` | ``outline_unresolved``.
    ``handles``: cited handles on ``drawing_id`` only; ``handles_by_drawing`` /
    ``refs``: every cited handle with its drawing."""

    mark: str
    mark_key: str
    slab_kind: str
    mark_text: str
    mark_handle: str
    drawing_id: str
    formal_number: str
    view_key: str
    outline_status: str
    thickness: MarkedValue
    bottom_elevation: MarkedValue
    top_elevation: MarkedValue
    concrete: MarkedValue
    impermeability: MarkedValue
    occurrences: tuple[SlabOccurrence, ...]
    size_mm: tuple[float, float] | None
    grid: AxisExtent | None
    rebar_texts: tuple[RawText, ...]
    rebar_labels: tuple[RawText, ...]
    handles: tuple[str, ...]
    source_handle: str
    source_bbox: Box
    confidence_class: str
    unit: UnitFactor | None
    warnings: tuple[str, ...] = ()
    handles_by_drawing: Mapping[str, tuple[str, ...]] = dataclass_field(default_factory=FrozenMap)
    refs: tuple[HandleRef, ...] = ()
    features: tuple[SlabFeature, ...] = ()
    rebar_roles: tuple[RebarRole, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


# --------------------------------------------------------------------------- helpers


@dataclass(frozen=True, slots=True)
class _Region:
    view: SubView
    ring: tuple[Point, ...]
    handles: tuple[str, ...]
    bbox: Box

    @property
    def area(self) -> float:
        return abs(polygon_area(self.ring))


@dataclass(frozen=True, slots=True)
class _Mark:
    entity: Entity
    value: str
    match: re.Match[str]
    key: str
    leader: Entity | None
    anchor: Point


def _plan_views(sheet: Sheet) -> list[SubView]:
    views = list(split_subviews(sheet))
    plans = [view for view in views if view.kind == "plan"]
    return plans or views


def _regions(view: SubView) -> list[_Region]:
    """Closed outline rings of ``view``; a ring drawn twice (polyline and LINEs) counts once."""

    found: list[_Region] = []
    pieces: list[tuple[Point, Point, str]] = []
    for entity in view.entities:
        if entity.role not in OUTLINE_ROLES:
            continue
        if entity.kind == "polyline" and len(entity.points) >= 3 and (entity.closed or entity.points[0] == entity.points[-1]):
            ring = tuple(entity.points[:-1] if entity.points[0] == entity.points[-1] else entity.points)
            found.append(_Region(view, ring, (owner_handle(entity),), entity.bbox))
        elif entity.kind == "segment" and len(entity.points) == 2:
            pieces.append((entity.points[0], entity.points[1], owner_handle(entity)))
        elif entity.kind == "polyline":
            for start, end in entity.segments():
                pieces.append((start, end, owner_handle(entity)))
    for ring, handles in line_loops(pieces):
        bbox = box_union((x, y, x, y) for x, y in ring)
        if bbox is not None:
            found.append(_Region(view, ring, tuple(dict.fromkeys(handles)), bbox))
    regions: list[_Region] = []
    for region in found:
        twin = next((index for index, item in enumerate(regions) if _twins(item, region)), None)
        if twin is None:
            regions.append(region)
        else:
            kept = regions[twin]
            regions[twin] = replace(kept, handles=tuple(dict.fromkeys((*kept.handles, *region.handles))))
    return regions


def _twins(a: _Region, b: _Region) -> bool:
    tol = TWIN_RING_TOL_UNITS
    if not all(abs(p - q) <= tol for p, q in zip(a.bbox, b.bbox)):
        return False
    perimeter = 2.0 * ((a.bbox[2] - a.bbox[0]) + (a.bbox[3] - a.bbox[1]))
    return abs(a.area - b.area) <= tol * perimeter


def _note_handles(view: SubView) -> set[str]:
    return {handle for block in (*view.notes, *view.shared_notes) for handle in block.handles}


def _leader_line(entity: Entity, mark: Entity) -> bool:
    """Lines that can be a leader: on the mark's own layer or a text / annotation layer, and
    never a dimension, axis, frame, table or outline line (whatever its layer)."""

    if entity.kind not in {"segment", "polyline"} or entity.dimension is not None:
        return False
    role = entity.role or ""
    if role in OUTLINE_ROLES or role in NOT_LEADER_ROLES or role.endswith("_dimension"):
        return False
    return entity.layer == mark.layer or role.endswith("_text") or role in LEADER_ROLES


def _leader(view: SubView, mark: Entity, regions: Sequence[_Region]) -> tuple[Entity | None, Point | None]:
    """An annotation line starting at the mark whose far end lies inside a region: (line, far end)."""

    tol = max(float(mark.text.height or 0.0), 1.0)
    best: tuple[float, str, Entity, Point] | None = None
    for entity in view.entities:
        if entity is mark or not _leader_line(entity, mark):
            continue
        if len(entity.points) < 2 or box_gap(entity.bbox, mark.bbox) > tol:
            continue
        ends = (entity.points[0], entity.points[-1])
        for near, far in (ends, ends[::-1]):
            gap = box_gap((near[0], near[1], near[0], near[1]), mark.bbox)
            if gap > tol:
                continue
            if not any(point_in_polygon(far, region.ring) for region in regions):
                continue
            rank = (gap, owner_handle(entity))
            if best is None or rank < best[:2]:
                best = (gap, owner_handle(entity), entity, far)
    return (best[2], best[3]) if best else (None, None)


def _view_marks(view: SubView, regions: Sequence[_Region]) -> list[_Mark]:
    noted = _note_handles(view)
    marks: list[_Mark] = []
    for entity in view.texts():
        value = entity.text.value.replace("\n", " ").strip()
        match = MARK_RE.match(value)
        if match is None or owner_handle(entity) in noted:
            continue
        leader, far = _leader(view, entity, regions)
        key = re.sub(r"[-\s]", "", match.group("mark")).upper()
        marks.append(_Mark(entity, value, match, key, leader, far if far is not None else entity.text.center))
    return marks


def _labelled_by_other(region: _Region, marks: Sequence[_Mark], key: str) -> bool:
    return any(
        mark.key != key and (point_in_polygon(mark.anchor, region.ring) or point_in_polygon(mark.entity.text.center, region.ring))
        for mark in marks
    )


def _choose_outline(
    point: Point,
    regions: Sequence[_Region],
    marks: Sequence[_Mark],
    key: str,
    factor: UnitFactor | None,
) -> tuple[_Region | None, str, int]:
    """(region, outline status, number of plausible regions) for the mark anchored at ``point``."""

    inside = sorted((region for region in regions if point_in_polygon(point, region.ring)), key=lambda item: (item.area, item.handles))
    if factor is not None and factor.proven:
        pit = PIT_MAX_SIDE_MM / float(factor.mm_per_unit)
        inside = [
            region for region in inside
            if not (
                min(region.bbox[2] - region.bbox[0], region.bbox[3] - region.bbox[1]) < pit
                and any(other is not region and other.area > region.area and _contains(other.bbox, region.bbox) for other in inside)
            )
        ]
    if not inside:
        return None, OUTLINE_UNRESOLVED, 0
    if len(inside) == 1 or all(_labelled_by_other(region, marks, key) for region in inside[1:]):
        return inside[0], OUTLINE_FOUND, len(inside)
    return None, OUTLINE_AMBIGUOUS, len(inside)


def _contains(outer: Box, inner: Box) -> bool:
    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


def _axis_extent(view: SubView, bbox: Box, factor: UnitFactor | None) -> AxisExtent:
    mpu = float(factor.mm_per_unit) if factor is not None and factor.proven else None
    tol = (AXIS_INSIDE_TOL_MM / mpu) if mpu else 0.5

    def inside(orientation: str, low: float, high: float) -> list[tuple[float, str]]:
        return sorted(
            (axis.coord, axis.label) for axis in view.axes
            if axis.orientation == orientation and axis.label and low - tol <= axis.coord <= high + tol
        )

    xs = inside("vertical", bbox[0], bbox[2])
    ys = inside("horizontal", bbox[1], bbox[3])
    if not xs or not ys:
        return AxisExtent(x=None, y=None, overhang_mm=None, overhang_units=None, reason="no_labelled_axes_inside")
    units = {
        "x_min": xs[0][0] - bbox[0],
        "x_max": bbox[2] - xs[-1][0],
        "y_min": ys[0][0] - bbox[1],
        "y_max": bbox[3] - ys[-1][0],
    }
    mm = {key: round(value * mpu, 1) for key, value in units.items()} if mpu else None
    return AxisExtent(
        x=(xs[0][1], xs[-1][1]),
        y=(ys[0][1], ys[-1][1]),
        overhang_mm=FrozenMap(mm) if mm is not None else None,
        overhang_units=FrozenMap({key: round(value, 4) for key, value in units.items()}),
        reason=None if mm is not None else "unit_unresolved",
    )


def _size_mm(bbox: Box, factor: UnitFactor | None) -> tuple[float, float] | None:
    if factor is None or not factor.proven:
        return None
    mpu = float(factor.mm_per_unit)
    return (round((bbox[2] - bbox[0]) * mpu, 1), round((bbox[3] - bbox[1]) * mpu, 1))


def _factor(view: SubView, units: Mapping[tuple[str, str], UnitFactor] | None, peers: Sequence[SubView]) -> UnitFactor:
    if units is not None and (view.sheet.drawing_id, view.key) in units:
        return units[(view.sheet.drawing_id, view.key)]
    return unit_factor(view, peers=peers)


def _same_place(a: SlabOccurrence, grid: AxisExtent, size: tuple[float, float] | None) -> bool:
    if a.grid.x is None or grid.x is None or a.grid.x != grid.x or a.grid.y != grid.y:
        return False
    if a.grid.overhang_mm is None or grid.overhang_mm is None or a.size_mm is None or size is None:
        return False
    if any(abs(a.grid.overhang_mm[key] - grid.overhang_mm[key]) > MATCH_TOL_MM for key in a.grid.overhang_mm):
        return False
    return all(abs(p - q) <= MATCH_TOL_MM for p, q in zip(a.size_mm, size))


# --------------------------------------------------------------------------- statements


def _subject_ok(text: str, kind: str, mark: str) -> bool:
    return mark in text or any(word in text for word in SUBJECT_WORDS.get(kind, ()))


def _clause_statements(clause: NoteClause, drawing_id: str, kind: str, mark: str) -> list[tuple[str, Statement]]:
    found: list[tuple[str, Statement]] = []
    if not _subject_ok(clause.text, kind, mark):
        return found
    text = clause.text

    def statement(match: re.Match[str], value: float | str) -> Statement:
        start, end = _piece_span(text, match.start(), match.end())
        return Statement(
            drawing_id=drawing_id,
            handles=clause.handles_for(start, end),
            raw=text[start:end].strip(),
            value=value,
            basis="sheet_note_subject",
            agrees=False,
            source_raw=clause.source_raw_for(start, end),
            item=clause.item,
        )

    for match in ELEVATION_TEXT_RE.finditer(text):
        quantity = "bottom_elevation_m" if match.group("kind") == "板底" else "top_elevation_m"
        found.append((quantity, statement(match, float(match.group("num")))))
    for match in THICKNESS_NOTE_RE.finditer(text):
        piece = _clause_piece(text, match.start(), match.end())
        if not EXCLUDE_CLAUSE_RE.search(piece):
            found.append(("thickness_mm", statement(match, float(match.group("num")))))
    for match in CONCRETE_RE.finditer(text):
        piece = _clause_piece(text, match.start(), match.end())
        if not EXCLUDE_CLAUSE_RE.search(piece):
            found.append(("concrete_grade", statement(match, match.group("grade"))))
    for match in IMPERMEABILITY_RE.finditer(text):
        found.append(("impermeability_grade", statement(match, match.group("grade"))))
    return found


def _piece_span(text: str, start: int, end: int) -> tuple[int, int]:
    """The comma-delimited piece of ``text`` around ``[start, end)``: what is cited (raw and
    handles of every note line it spans)."""

    left = max(text.rfind(",", 0, start), text.rfind("，", 0, start))
    right_candidates = [index for index in (text.find(",", end), text.find("，", end)) if index >= 0]
    right = min(right_candidates) if right_candidates else len(text)
    return left + 1, right


def _clause_piece(text: str, start: int, end: int) -> str:
    a, b = _piece_span(text, start, end)
    return text[a:b].strip()


def _foreign_view(view: SubView, own_keys: Collection[str], kind: str, mark: str) -> bool:
    """A view that draws something other than the slab: not the view its outline is on, not a notes
    view, and without a title naming the slab (``电梯基坑大样``, an untitled detail)."""

    if view.key in own_keys or view.kind == "notes":
        return False
    return view.title is None or not _subject_ok(view.title.text, kind, mark)


def _detail_statements(
    sheet: Sheet, views: Sequence[SubView], kind: str, mark: str, own_keys: Collection[str],
) -> list[tuple[str, Statement]]:
    """Free texts like ``混凝土:C35;抗渗等级:P8`` on a sheet whose title names the slab, outside the
    views that draw something else: a detail's text belongs to the detail's own object."""

    if not _subject_ok(sheet.title or "", kind, mark):
        return []
    noted: set[str] = set()
    foreign: set[int] = set()
    for view in views:
        noted |= _note_handles(view)
        if _foreign_view(view, own_keys, kind, mark):
            foreign |= view.members
    found: list[tuple[str, Statement]] = []
    for entity in sheet.texts():
        handle = owner_handle(entity)
        if handle in noted or entity.index in foreign:
            continue
        value = entity.text.value.replace("\n", "")
        for pattern, quantity in ((CONCRETE_RE, "concrete_grade"), (IMPERMEABILITY_RE, "impermeability_grade")):
            for match in pattern.finditer(value):
                if ":" not in value[max(0, match.start() - 1):match.end()] and "等级" not in value:
                    continue
                found.append((quantity, Statement(
                    drawing_id=sheet.drawing_id, handles=(handle,), raw=value, value=match.group("grade"),
                    basis="detail_text", agrees=False, source_raw=entity.text.raw,
                )))
    return found


def _resolve(quantity: str, primary: Statement | None, others: Sequence[Statement]) -> MarkedValue:
    """Primary statement (mark text / adjacent text) or the first note; equal values
    corroborate, different values make a conflict that keeps every statement."""

    statements = ([primary] if primary is not None else []) + list(others)
    unique: list[Statement] = []
    seen: set[tuple[str, tuple[str, ...], object]] = set()
    for item in statements:
        key = (item.drawing_id, item.handles, item.value)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    if not unique:
        return MarkedValue(quantity=quantity, value=None, raw=None, handles=(), drawing_id=None, basis=None,
                           status=STATUS_MISSING, reason="not_stated")
    chosen = unique[0]
    values = {item.value for item in unique}
    refs = _refs(unique)
    if len(values) > 1:
        first = chosen.drawing_id
        return MarkedValue(quantity=quantity, value=None, raw=None,
                           handles=tuple(dict.fromkeys(h for s in unique if s.drawing_id == first for h in s.handles)),
                           drawing_id=first, basis=None, status=STATUS_CONFLICT, conflicts=tuple(unique),
                           reason="statements_disagree", refs=refs)
    rest = tuple(_agree(item) for item in unique[1:])
    return MarkedValue(
        quantity=quantity,
        value=chosen.value,
        raw=chosen.raw,
        handles=chosen.handles,
        drawing_id=chosen.drawing_id,
        basis=chosen.basis,
        status=STATUS_CORROBORATED if rest else STATUS_STATED,
        corroboration=rest,
        refs=refs,
    )


def _refs(statements: Iterable[Statement]) -> tuple[HandleRef, ...]:
    return tuple(dict.fromkeys(HandleRef(item.drawing_id, handle) for item in statements for handle in item.handles))


def _agree(item: Statement) -> Statement:
    return Statement(item.drawing_id, item.handles, item.raw, item.value, item.basis, True, item.source_raw, item.item)


# --------------------------------------------------------------------------- main entry


def read_marked_slabs(
    sheet: Sheet,
    *,
    related: Iterable[Sheet] = (),
    units: Mapping[tuple[str, str], UnitFactor] | None = None,
    peers: Iterable[SubView] = (),
) -> tuple[MarkedSlab, ...]:
    """Every marked slab on ``sheet`` (see module docstring); ``related`` sheets supply
    further occurrences, notes and rebar texts."""

    peer_views = tuple(peers)
    others = [item for item in related if item.drawing_id != sheet.drawing_id]
    cache: dict[tuple[str, str], tuple[list[_Region], list[_Mark]]] = {}
    slabs: list[MarkedSlab] = []
    for view in _plan_views(sheet):
        regions, marks = _view_index(view, cache)
        for mark in marks:
            slabs.append(_marked_slab(sheet, view, mark, regions, marks, others, units, peer_views, cache))
    return tuple(slabs)


def _view_index(view: SubView, cache: dict[tuple[str, str], tuple[list[_Region], list[_Mark]]]) -> tuple[list[_Region], list[_Mark]]:
    key = (view.sheet.drawing_id, view.key)
    if key not in cache:
        regions = _regions(view)
        cache[key] = (regions, _view_marks(view, regions))
    return cache[key]


def _occurrence_refs(occurrence: SlabOccurrence) -> tuple[HandleRef, ...]:
    handles = (*occurrence.outline_handles, occurrence.leader_handle, occurrence.mark_handle)
    return tuple(dict.fromkeys(HandleRef(occurrence.drawing_id, handle) for handle in handles if handle))


def _marked_slab(
    sheet: Sheet,
    view: SubView,
    mark_record: _Mark,
    regions: Sequence[_Region],
    marks: Sequence[_Mark],
    others: Sequence[Sheet],
    units: Mapping[tuple[str, str], UnitFactor] | None,
    peers: Sequence[SubView],
    cache: dict[tuple[str, str], tuple[list[_Region], list[_Mark]]],
) -> MarkedSlab:
    mark_entity, value, match, mark_key = mark_record.entity, mark_record.value, mark_record.match, mark_record.key
    mark = match.group("mark")
    prefix = re.match(r"[A-Z]+", mark_key).group(0)
    kind = SLAB_KINDS.get(prefix, "unknown")
    mark_handle = owner_handle(mark_entity)
    factor = _factor(view, units, peers)
    warnings: list[str] = []
    leader = mark_record.leader
    matched_by = "mark_leader" if leader is not None else "mark_inside"
    region, outline_status, plausible = _choose_outline(mark_record.anchor, regions, marks, mark_key, factor)
    occurrences: list[SlabOccurrence] = []
    grid: AxisExtent | None = None
    size = None
    if region is not None:
        grid = _axis_extent(view, region.bbox, factor)
        size = _size_mm(region.bbox, factor)
        first = SlabOccurrence(
            drawing_id=sheet.drawing_id, formal_number=sheet.formal_number, view_key=view.key,
            outline_handles=region.handles, outline=region.ring, bbox=region.bbox, matched_by=matched_by,
            grid=grid, leader_handle=owner_handle(leader) if leader is not None else None, mark_handle=mark_handle,
            size_mm=size,
        )
        occurrences.append(replace(first, refs=_occurrence_refs(first)))
        if not factor.proven:
            warnings.append("unit_unresolved")
    elif outline_status == OUTLINE_AMBIGUOUS:
        warnings.append(f"{OUTLINE_AMBIGUOUS}:{plausible}_regions")
    else:
        warnings.append(OUTLINE_UNRESOLVED)
    occurrence_sheets: list[tuple[Sheet, list[SubView]]] = [(sheet, _plan_views(sheet))]
    if occurrences:
        for other in others:
            views = _plan_views(other)
            for other_view in views:
                other_factor = _factor(other_view, units, peers)
                other_regions, other_marks = _view_index(other_view, cache)
                for candidate in other_regions:
                    if _labelled_by_other(candidate, other_marks, mark_key):
                        continue
                    candidate_grid = _axis_extent(other_view, candidate.bbox, other_factor)
                    candidate_size = _size_mm(candidate.bbox, other_factor)
                    if not _same_place(occurrences[0], candidate_grid, candidate_size):
                        continue
                    if any(item.drawing_id == other.drawing_id and item.view_key == other_view.key for item in occurrences):
                        warnings.append(f"duplicate_outline_ignored:{other.drawing_id}:{candidate.handles[0]}")
                        continue
                    found = SlabOccurrence(
                        drawing_id=other.drawing_id, formal_number=other.formal_number, view_key=other_view.key,
                        outline_handles=candidate.handles, outline=candidate.ring, bbox=candidate.bbox,
                        matched_by="same_axis_relative_outline", grid=candidate_grid, size_mm=candidate_size,
                    )
                    occurrences.append(replace(found, refs=_occurrence_refs(found)))
            if any(item.drawing_id == other.drawing_id for item in occurrences):
                occurrence_sheets.append((other, views))
    statements = _statements(sheet, view, mark_entity, region, occurrence_sheets, occurrences, kind, mark_key)
    thickness_primary = None
    if match.group("h"):
        thickness_primary = Statement(
            drawing_id=sheet.drawing_id, handles=(mark_handle,), raw=value, value=float(match.group("h")),
            basis="mark_text", agrees=True, source_raw=mark_entity.text.raw,
        )
    thickness = _resolve("thickness_mm", thickness_primary, statements.get("thickness_mm", []))
    adjacent = [item for item in statements.get("bottom_elevation_m", []) if item.basis == "adjacent_text"]
    noted = [item for item in statements.get("bottom_elevation_m", []) if item.basis != "adjacent_text"]
    bottom = _resolve("bottom_elevation_m", adjacent[0] if adjacent else None, adjacent[1:] + noted)
    top_stated = statements.get("top_elevation_m", [])
    if top_stated:
        top = _resolve("top_elevation_m", None, top_stated)
    elif isinstance(bottom.value, float) and isinstance(thickness.value, float):
        primary = [HandleRef(item.drawing_id, handle) for item in (bottom, thickness) if item.drawing_id for handle in item.handles]
        drawings = {ref.drawing_id for ref in primary}
        home = next(iter(drawings)) if len(drawings) == 1 else sheet.drawing_id
        top = MarkedValue(
            quantity="top_elevation_m", value=round(bottom.value + thickness.value / 1000.0, 3), raw=None,
            handles=tuple(dict.fromkeys(ref.handle for ref in primary if ref.drawing_id == home)), drawing_id=home,
            basis="derived_bottom_plus_thickness", status=STATUS_DERIVED,
            refs=tuple(dict.fromkeys((*primary, *_value_refs(bottom), *_value_refs(thickness)))),
        )
    else:
        top = MarkedValue(quantity="top_elevation_m", value=None, raw=None, handles=(), drawing_id=None, basis=None,
                          status=STATUS_MISSING, reason="bottom_or_thickness_missing")
    concrete = _resolve("concrete_grade", None, statements.get("concrete_grade", []))
    impermeability = _resolve("impermeability_grade", None, statements.get("impermeability_grade", []))
    rebar_texts, rebar_labels = _rebar_texts(occurrences, occurrence_sheets)
    refs: list[HandleRef] = [HandleRef(sheet.drawing_id, mark_handle)]
    for occurrence in occurrences:
        refs.extend(occurrence.refs)
    for item in (thickness, bottom, concrete, impermeability):
        refs.extend(_value_refs(item))
    refs = list(dict.fromkeys(refs))
    by_drawing: dict[str, list[str]] = {}
    for ref in refs:
        by_drawing.setdefault(ref.drawing_id, []).append(ref.handle)
    return MarkedSlab(
        mark=mark,
        mark_key=mark_key,
        slab_kind=kind,
        mark_text=value,
        mark_handle=mark_handle,
        drawing_id=sheet.drawing_id,
        formal_number=sheet.formal_number,
        view_key=view.key,
        outline_status=outline_status,
        thickness=thickness,
        bottom_elevation=bottom,
        top_elevation=top,
        concrete=concrete,
        impermeability=impermeability,
        occurrences=tuple(occurrences),
        size_mm=size,
        grid=grid,
        rebar_texts=rebar_texts,
        rebar_labels=rebar_labels,
        handles=tuple(by_drawing.get(sheet.drawing_id, ())),
        source_handle=mark_handle,
        source_bbox=mark_entity.bbox,
        confidence_class=_confidence(region is not None, factor, thickness, bottom, concrete, impermeability),
        unit=factor,
        warnings=tuple(dict.fromkeys(warnings)),
        handles_by_drawing=FrozenMap({drawing: tuple(handles) for drawing, handles in by_drawing.items()}),
        refs=tuple(refs),
        features=_features(occurrences, occurrence_sheets, units, peers),
        rebar_roles=_rebar_roles(rebar_texts, rebar_labels, occurrences, occurrence_sheets, units, peers),
    )


def _value_refs(value: MarkedValue) -> tuple[HandleRef, ...]:
    if value.refs:
        return value.refs
    return tuple(HandleRef(value.drawing_id, handle) for handle in value.handles) if value.drawing_id else ()


def _statements(
    sheet: Sheet,
    view: SubView,
    mark: Entity,
    region: _Region | None,
    occurrence_sheets: Sequence[tuple[Sheet, Sequence[SubView]]],
    occurrences: Sequence[SlabOccurrence],
    kind: str,
    mark_key: str,
) -> dict[str, list[Statement]]:
    found: dict[str, list[Statement]] = {}

    def add(quantity: str, statement: Statement) -> None:
        bucket = found.setdefault(quantity, [])
        if all((item.drawing_id, item.handles, item.value) != (statement.drawing_id, statement.handles, statement.value) for item in bucket):
            bucket.append(statement)

    noted = _note_handles(view)
    reach = ADJACENT_HEIGHTS * max(float(mark.text.height or 0.0), 1.0)
    for entity in view.texts():
        handle = owner_handle(entity)
        if entity is mark or handle in noted:
            continue
        near = box_gap(entity.bbox, mark.bbox) <= reach
        inside = region is not None and point_in_polygon(entity.text.center, region.ring)
        if not (near or inside):
            continue
        value = entity.text.value.replace("\n", "")
        for match in ELEVATION_TEXT_RE.finditer(value):
            quantity = "bottom_elevation_m" if match.group("kind") == "板底" else "top_elevation_m"
            add(quantity, Statement(drawing_id=sheet.drawing_id, handles=(handle,), raw=value, value=float(match.group("num")),
                                    basis="adjacent_text", agrees=False, source_raw=entity.text.raw))
    own_keys: dict[str, set[str]] = {sheet.drawing_id: {view.key}}
    for occurrence in occurrences:
        own_keys.setdefault(occurrence.drawing_id, set()).add(occurrence.view_key)
    note_sheets = list(dict.fromkeys([sheet, *(item for item, _ in occurrence_sheets)]))
    for note_sheet in note_sheets:
        seen: set[tuple[str, ...]] = set()
        own = own_keys.get(note_sheet.drawing_id, set())
        for note_view in split_subviews(note_sheet):
            foreign = _foreign_view(note_view, own, kind, mark_key)
            for clause in note_clauses(note_view):
                if clause.handles in seen or (foreign and clause.note_scope == "view"):
                    continue
                seen.add(clause.handles)
                for quantity, statement in _clause_statements(clause, note_sheet.drawing_id, kind, mark_key):
                    add(quantity, statement)
    for occurrence_sheet, views in occurrence_sheets:
        own = own_keys.get(occurrence_sheet.drawing_id, set())
        for quantity, statement in _detail_statements(occurrence_sheet, list(split_subviews(occurrence_sheet)), kind, mark_key, own):
            add(quantity, statement)
    return found


def _rebar_texts(
    occurrences: Sequence[SlabOccurrence],
    occurrence_sheets: Sequence[tuple[Sheet, Sequence[SubView]]],
) -> tuple[tuple[RawText, ...], tuple[RawText, ...]]:
    texts: list[RawText] = []
    labels: list[RawText] = []
    sheets = {item.drawing_id: item for item, _ in occurrence_sheets}
    for occurrence in occurrences:
        sheet = sheets.get(occurrence.drawing_id)
        if sheet is None:
            continue
        for entity in sheet.texts():
            if not point_in_box(entity.text.center, occurrence.bbox) or not point_in_polygon(entity.text.center, occurrence.outline):
                continue
            value = entity.text.spec[1].replace("\n", "").replace(" ", "")
            record = RawText(drawing_id=sheet.drawing_id, handle=owner_handle(entity), raw=entity.text.raw, value=value,
                             layer=entity.layer, role=entity.role, bbox=entity.bbox)
            if REBAR_SPEC_RE.match(value):
                texts.append(record)
            elif REBAR_LABEL_RE.match(value):
                labels.append(record)
    return tuple(texts), tuple(labels)


def _rebar_roles(
    texts: Sequence[RawText],
    labels: Sequence[RawText],
    occurrences: Sequence[SlabOccurrence],
    occurrence_sheets: Sequence[tuple[Sheet, Sequence[SubView]]],
    units: Mapping[tuple[str, str], UnitFactor] | None,
    peers: Sequence[SubView],
) -> tuple[RebarRole, ...]:
    views = {(sheet.drawing_id, view.key): (sheet, view) for sheet, sheet_views in occurrence_sheets for view in sheet_views}
    roles: dict[tuple[str, str], RebarRole] = {}
    for occurrence in occurrences:
        if (occurrence.drawing_id, occurrence.view_key) not in views:
            continue
        sheet, view = views[(occurrence.drawing_id, occurrence.view_key)]
        factor = _factor(view, units, peers)
        mpu = float(factor.mm_per_unit) if factor.proven else None
        named = [sheet.entity(item.handle) for item in labels if item.drawing_id == sheet.drawing_id]
        named = [entity for entity in named if entity is not None and entity.text is not None]
        taken: set[str] = set()
        for item in texts:
            spec = sheet.entity(item.handle) if item.drawing_id == sheet.drawing_id else None
            if spec is None or spec.text is None or (sheet.drawing_id, item.handle) in roles:
                continue
            label = _role_label(spec, named, taken)
            face, continuity = _label_role(label.text.value if label is not None else "")
            role = RebarRole(
                drawing_id=sheet.drawing_id, spec_handle=item.handle, spec=item.value,
                label_handle=owner_handle(label) if label is not None else None,
                label=label.text.value.strip() if label is not None else None, face=face, continuity=continuity,
            )
            bar = _bar_under(view, spec)
            if bar is not None:
                line, start, end = bar
                horizontal = abs(end[0] - start[0]) >= abs(end[1] - start[1])
                role = replace(
                    role, direction="X" if horizontal else "Y", bar_handle=owner_handle(line),
                    ends=tuple(_axis_offset(view, point, horizontal, mpu) for point in sorted((start, end))),
                    length_mm=round(math.dist(start, end) * mpu, 1) if mpu else None,
                )
            roles[(sheet.drawing_id, item.handle)] = role
    return tuple(roles.values())


def _label_role(label: str) -> tuple[str | None, str | None]:
    face = "bottom" if "底" in label else ("top" if "顶" in label or "面" in label else None)
    if "非贯通" in label or "附加" in label:
        continuity = "additional"
    elif "通长" in label or "贯通" in label:
        continuity = "through"
    elif "分布" in label:
        continuity = "distribution"
    else:
        continuity = None
    return face, continuity


def _along(box: Box, direction: Point) -> tuple[float, float]:
    projections = [x * direction[0] + y * direction[1] for x in (box[0], box[2]) for y in (box[1], box[3])]
    return min(projections), max(projections)


def _role_label(spec: Entity, labels: Sequence[Entity], taken: set[str]) -> Entity | None:
    """The label on the spec's line that ends just before it (same rotation)."""

    info = spec.text
    direction = info.direction
    normal = (-direction[1], direction[0])
    start = _along(info.box, direction)[0]
    best: tuple[float, Entity] | None = None
    for label in labels:
        other = label.text
        if label.handle in taken or abs((other.rotation_deg - info.rotation_deg + 180.0) % 360.0 - 180.0) > 2.0:
            continue
        height = max(other.height, info.height)
        offset = (other.center[0] - info.center[0]) * normal[0] + (other.center[1] - info.center[1]) * normal[1]
        gap = start - _along(other.box, direction)[1]
        if abs(offset) <= 0.5 * height and -height <= gap <= 2.0 * height and (best is None or gap < best[0]):
            best = (gap, label)
    if best is None:
        return None
    taken.add(best[1].handle)
    return best[1]


def _bar_under(view: SubView, spec: Entity) -> tuple[Entity, Point, Point] | None:
    """The straight line, parallel to the spec and longer than it, that the spec is written on."""

    info = spec.text
    direction = info.direction
    normal = (-direction[1], direction[0])
    low, high = _along(info.box, direction)
    middle = info.center[0] * direction[0] + info.center[1] * direction[1]
    best: tuple[float, Entity, Point, Point] | None = None
    for entity in view.entities:
        role = entity.role or ""
        if entity.kind not in {"segment", "polyline"} or entity.dimension is not None or role in OUTLINE_ROLES:
            continue
        if role in NOT_LEADER_ROLES or role.endswith("_dimension") or role in {"wall", "column", "column_hatch", "foundation"}:
            continue
        for start, end in entity.segments():
            length = math.dist(start, end)
            if length <= high - low or abs((end[0] - start[0]) * direction[1] - (end[1] - start[1]) * direction[0]) > 0.02 * length:
                continue
            offset = abs((start[0] - info.center[0]) * normal[0] + (start[1] - info.center[1]) * normal[1])
            first, last = sorted((start[0] * direction[0] + start[1] * direction[1], end[0] * direction[0] + end[1] * direction[1]))
            if offset > 1.5 * info.height or not first - info.height <= middle <= last + info.height:
                continue
            if best is None or offset < best[0]:
                best = (offset, entity, start, end)
    return best[1:] if best is not None else None


def _axis_offset(view: SubView, point: Point, horizontal: bool, mpu: float | None) -> tuple[str | None, float | None]:
    """The labelled axis across the bar nearest ``point`` and the point's offset from it in mm."""

    coord = point[0] if horizontal else point[1]
    orientation = "vertical" if horizontal else "horizontal"
    near = [(abs(axis.coord - coord), axis.coord, axis.label) for axis in view.axes if axis.orientation == orientation and axis.label]
    if not near:
        return None, None
    _, axis_coord, label = min(near)
    return label, round((coord - axis_coord) * mpu, 1) if mpu else None


def _features(
    occurrences: Sequence[SlabOccurrence],
    occurrence_sheets: Sequence[tuple[Sheet, Sequence[SubView]]],
    units: Mapping[tuple[str, str], UnitFactor] | None,
    peers: Sequence[SubView],
) -> tuple[SlabFeature, ...]:
    views = {(sheet.drawing_id, view.key): view for sheet, sheet_views in occurrence_sheets for view in sheet_views}
    found: list[SlabFeature] = []
    for occurrence in occurrences:
        view = views.get((occurrence.drawing_id, occurrence.view_key))
        if view is None:
            continue
        factor = _factor(view, units, peers)
        mpu = float(factor.mm_per_unit) if factor.proven else None
        noted = _note_handles(view)
        for entity in view.texts():
            center = entity.text.center
            if owner_handle(entity) in noted or not point_in_box(center, occurrence.bbox):
                continue
            if not point_in_polygon(center, occurrence.outline):
                continue
            feature = _feature(view, entity, entity.text.value.replace("\n", "").strip(), mpu)
            if feature is not None:
                found.append(feature)
    return tuple(found)


def _feature(view: SubView, label: Entity, value: str, mpu: float | None) -> SlabFeature | None:
    common: dict[str, Any] = {"drawing_id": view.sheet.drawing_id, "handle": owner_handle(label), "raw": label.text.raw.strip()}
    pit = PIT_LABEL_RE.match(value)
    beam = FOUNDATION_BEAM_RE.match(value) if pit is None else None
    if pit is None and beam is None and not POST_CAST_STRIP_RE.match(value):
        return None
    if beam is not None:
        placed = _beam_lines(view, label, int(beam.group("b")), mpu)
        if placed is None:
            anchor, basis, axis, axis_range, lines = label.text.center, "label", None, None, ()
        else:
            anchor, axis, axis_range, lines = placed
            basis = "beam_lines"
        bay, offset = _bay(view, anchor, mpu)
        return SlabFeature(
            kind="foundation_beam", name=beam.group("mark"), anchor=anchor, anchor_basis=basis, bay=bay, offset_mm=offset,
            dims_mm=(int(beam.group("b")), int(beam.group("h"))),
            spans=int(beam.group("spans")) if beam.group("spans") else None,
            axis=axis, axis_range=axis_range, line_handles=lines, **common,
        )
    point, leader = _pointed_at(view, label)
    anchor = point if point is not None else label.text.center
    bay, offset = _bay(view, anchor, mpu)
    placed = {"anchor": anchor, "anchor_basis": "leader_end" if leader else "label", "bay": bay, "offset_mm": offset,
              "leader_handles": leader}
    if pit is None:
        return SlabFeature(kind="post_cast_strip", name="后浇带", **placed, **common)
    dims = tuple(int(part) for part in re.findall(r"\d{3,4}", pit.group("dims") or ""))
    return SlabFeature(
        kind="pit", name=pit.group("name"), dims_mm=dims,
        depth_mm=dims[-1] if pit.group("depth") and len(dims) == 3 else None, **placed, **common,
    )


def _feature_leader_line(entity: Entity, label: Entity) -> bool:
    if entity is label or entity.kind not in {"segment", "polyline"} or entity.dimension is not None or len(entity.points) < 2:
        return False
    role = entity.role
    if role is None or entity.layer == label.layer:
        return role not in OUTLINE_ROLES and role not in NOT_LEADER_ROLES
    return role.endswith("_text") or role in LEADER_ROLES


def _pointed_at(view: SubView, label: Entity) -> tuple[Point | None, tuple[str, ...]]:
    """Far end of the label's leader: a line from the label, or a shelf under it and the line
    on from the shelf's end. ``(None, ())`` without one."""

    tol = max(float(label.text.height or 0.0), 1.0)
    box = label.text.box
    lines = [entity for entity in view.entities if _feature_leader_line(entity, label)]

    def gap(point: Point) -> float:
        return box_gap((point[0], point[1], point[0], point[1]), box)

    best: tuple[float, Point, tuple[str, ...]] | None = None
    for line in lines:
        if box_gap(line.bbox, box) > tol:
            continue
        ends = (line.points[0], line.points[-1])
        for start, end in (ends, ends[::-1]):
            if gap(start) > tol:
                continue
            chain: tuple[Point, tuple[str, ...]] | None = (end, (owner_handle(line),)) if gap(end) > tol else None
            if chain is None:
                for onward in lines:
                    if onward is line:
                        continue
                    far = _far_end(onward, end, 0.25 * tol)
                    if far is not None and gap(far) > tol:
                        chain = (far, (owner_handle(line), owner_handle(onward)))
                        break
            if chain is not None and (best is None or -gap(chain[0]) < best[0]):
                best = (-gap(chain[0]), chain[0], chain[1])
    return (best[1], best[2]) if best else (None, ())


def _far_end(line: Entity, point: Point, tol: float) -> Point | None:
    first, last = line.points[0], line.points[-1]
    if abs(first[0] - point[0]) <= tol and abs(first[1] - point[1]) <= tol:
        return last
    if abs(last[0] - point[0]) <= tol and abs(last[1] - point[1]) <= tol:
        return first
    return None


def _beam_lines(
    view: SubView, label: Entity, width_mm: int, mpu: float | None
) -> tuple[Point, str | None, tuple[str | None, str | None] | None, tuple[str, ...]] | None:
    """(anchor on the midline, labelled axis on the midline, axes at the lines' ends, line handles)
    for the two parallel foundation lines ``width_mm`` apart nearest the label; None without them."""

    if mpu is None:
        return None
    angle = label.text.rotation_deg % 180.0
    if abs(angle - 90.0) <= 2.0:
        across, along, orientation, crossing = 0, 1, "vertical", "horizontal"
    elif min(angle, 180.0 - angle) <= 2.0:
        across, along, orientation, crossing = 1, 0, "horizontal", "vertical"
    else:
        return None
    width = width_mm / mpu
    center = label.text.center
    pieces: list[tuple[float, float, float, str]] = []
    for entity in view.entities:
        if entity.role not in BEAM_LINE_ROLES or entity.kind not in {"segment", "polyline"}:
            continue
        for start, end in entity.segments():
            length = abs(end[along] - start[along])
            if length >= width and abs(end[across] - start[across]) <= 0.01 * length:
                low, high = sorted((start[along], end[along]))
                pieces.append(((start[across] + end[across]) / 2.0, low, high, owner_handle(entity)))
    best: tuple[float, float] | None = None
    for first in pieces:
        for second in pieces:
            spacing = second[0] - first[0]
            if not (1.0 - BEAM_WIDTH_TOL) * width <= spacing <= (1.0 + BEAM_WIDTH_TOL) * width:
                continue
            middle = (first[0] + second[0]) / 2.0
            distance = abs(center[across] - middle)
            low, high = max(first[1], second[1]), min(first[2], second[2])
            if distance * mpu > BEAM_LABEL_REACH_MM or not low - width <= center[along] <= high + width:
                continue
            if best is None or distance < best[0]:
                best = (distance, middle)
    if best is None:
        return None
    middle = best[1]
    edges = [piece for piece in pieces if abs(abs(piece[0] - middle) - width / 2.0) <= BEAM_WIDTH_TOL * width]
    low, high = min(piece[1] for piece in edges), max(piece[2] for piece in edges)
    axis = _nearest_axis(view, orientation, middle, ON_AXIS_TOL_MM / mpu)
    reach = PIT_MAX_SIDE_MM / mpu
    ends = (_nearest_axis(view, crossing, low, reach), _nearest_axis(view, crossing, high, reach))
    anchor = (middle, center[1]) if across == 0 else (center[0], middle)
    return anchor, axis, ends, tuple(sorted({piece[3] for piece in edges}))


def _nearest_axis(view: SubView, orientation: str, coord: float, reach: float) -> str | None:
    near = [(abs(axis.coord - coord), axis.label) for axis in view.axes if axis.orientation == orientation and axis.label]
    near = [item for item in near if item[0] <= reach]
    return min(near)[1] if near else None


def _bay(
    view: SubView, point: Point, mpu: float | None
) -> tuple[tuple[tuple[str | None, str | None], tuple[str | None, str | None]], tuple[float | None, float | None]]:
    """The labelled axes either side of ``point`` (x, then y) and its distance in mm from the first."""

    bays: list[tuple[str | None, str | None]] = []
    offsets: list[float | None] = []
    for orientation, coord in (("vertical", point[0]), ("horizontal", point[1])):
        axes = sorted((axis.coord, axis.label) for axis in view.axes if axis.orientation == orientation and axis.label)
        low = max((item for item in axes if item[0] <= coord), default=None)
        high = min((item for item in axes if item[0] > coord), default=None)
        bays.append((low[1] if low else None, high[1] if high else None))
        offsets.append(round((coord - low[0]) * mpu, 1) if low is not None and mpu else None)
    return (bays[0], bays[1]), (offsets[0], offsets[1])


def _confidence(
    outline: bool,
    factor: UnitFactor,
    thickness: MarkedValue,
    bottom: MarkedValue,
    concrete: MarkedValue,
    impermeability: MarkedValue,
) -> str:
    """Mechanical: low on a conflict in a primary value or a missing outline; medium on a
    secondary conflict, a missing value or an unproven unit; high otherwise."""

    if not outline or STATUS_CONFLICT in (thickness.status, bottom.status, concrete.status):
        return "low"
    if (
        STATUS_CONFLICT == impermeability.status
        or STATUS_MISSING in (thickness.status, bottom.status, concrete.status)
        or not factor.proven
    ):
        return "medium"
    return "high"


__all__ = [
    "MARK_RE",
    "OUTLINE_ROLES",
    "AxisExtent",
    "MarkedSlab",
    "MarkedValue",
    "RawText",
    "RebarRole",
    "SlabFeature",
    "SlabOccurrence",
    "Statement",
    "read_marked_slabs",
]
