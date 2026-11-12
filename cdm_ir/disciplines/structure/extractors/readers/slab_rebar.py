"""Slab rebar texts bound to bar lines, and bar lines to panels.

``bind_rebar(view, faces=None, *, unit=None) -> RebarBinding``

Bars are the polylines on the bottom-bar and top-bar layers (roles ``slab_bottom_bar``,
``slab_top_bar``); a bar's direction is its longest straight piece (the main segment).
Texts are those on the matching text layers (``slab_bottom_bar_text``,
``slab_top_bar_text``) plus the top-bar dimension layer (``slab_top_bar_dimension``):

- ``spec`` — a text with ``@`` (``φ8@150``) or a bar count (``4φ12``);
- ``extension`` — a bare number (``1000``), the length a top bar reaches past the beam;
- ``label`` — a category such as ``板面通长筋`` (recorded only);
- ``legend`` — any of the above outside the view's axis range or inside its note blocks
  (e.g. the ``φ6@200`` / ``4φ12`` of the general notes); never bound.

A ``spec`` text is a candidate for a bar of its own family when the text runs parallel
to the main segment (within 5°), its centre lies 100–400 mm from the bar line (1–4
drawing units at 1:100; ⅓–1⅓ text heights when the unit is not proven) and its
projection falls on the main segment. Resolution, in order:

1. exactly one candidate → ``single_candidate``;
2. drop candidates already labelled with a *different* spec by a single-candidate text
   (a bar carries one spec; long through-bars may repeat the same spec); one left →
   ``other_candidates_labelled``;
3. the nearest remaining candidate when the next is at least 100 mm (⅓ text height)
   farther → ``nearest_with_margin``;
4. otherwise ``ambiguous`` with every candidate listed.

A bar that still ends up with two different specs keeps only its ``single_candidate``
texts; the others become ``ambiguous`` (reason ``bar_spec_conflict``). A spec outside
diameter 4–50 mm or spacing 50–500 mm (``φ8@15``, ``φ80@150``) is ``not_bindable``
(reason ``implausible_spec``).

An ``extension`` text (a length L in mm) labels the part of a top bar that reaches past
the beam, so it belongs to a bar END next to it. A top bar is a candidate when

- it runs parallel to the text (within 5°) and the text projects onto its main segment;
- its line passes 100–400 mm from the text centre (the spec window) and not through the
  text itself — a bar closer than half the text height (150 mm for 300 mm digits) runs
  through the digits and is never a candidate (``nearby`` ``failed = "through_text"``);
- one of its ends lies within L + 100 mm of the text's projection on it.

Exactly one candidate → bound, ``single_candidate`` (or ``end_distance_consistent`` when
other bars in the window failed only the end condition). Two or more → ``ambiguous``
(reason ``several_bars_end_near_text``); a top bar 400–600 mm away whose end is near the
text also counts towards this (a rival, listed among the candidates). There is no
nearest-with-margin step for extensions. One rule settles such an ambiguity (basis
``length_matches_value``), only when all of these hold: exactly one listed bar has a main
segment as long as the value (within 10 mm) with the text at its middle (projection
0.45–0.55), and it is a candidate, not a rival; every other listed bar is at least three
times the value long; no other extension text is bound to that bar. Two texts settled on
one bar both stay ambiguous. This is the short bar drawn for just that extension and
labelled at its middle, next to long bars that merely end nearby; nothing looser (no
percentage, no nearest length) is used.

Bars in the window whose ends are all farther → ``unbound``, reason
``no_bar_end_near_text``, flag ``far_from_bar_end``. When the only bars with an end near
the text run through its digits → ``unbound``, reason ``own_bar_through_text`` (no flag;
the bar is in ``nearby`` with ``failed = "through_text"``). Without a proven unit factor
an extension cannot be compared with bar lengths → ``unbound`` (``unit_unresolved``).

Bar polylines drawn twice (same vertices in either order, every coordinate within 0.05
drawing units, 5 mm at 1:100) are merged (``BarLine.duplicates``). Nothing is guessed: no
candidate → ``unbound`` with the nearest bars as ``nearby``. Only ``bound`` texts reach
panel records (``PanelRebar.bottom`` / ``top`` / ``extensions``); bound texts carry no
flags, so ``PanelRebar.flagged`` stays empty.

A bar belongs to every panel its main segment enters by more than 200 mm
(``SlabFaces.locator``); a bound text reaches those panels through its bar. Deterministic
only; geometry in DWG world coordinates.

The module also closes the pipeline: ``read_slab_view(view)`` runs notes → panels →
rebar and returns a ``SlabViewCoverage``; ``read_slab_sheet(sheet, units=..., related=...)``
does every slab-plan view of a sheet plus its marked slabs (``SlabSheetCoverage``).
"""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import InitVar, dataclass
from dataclasses import field as dataclass_field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from .entities import Box, Entity, GridIndex, Point, Sheet, point_in_box
from .scale import UnitFactor, unit_factor
from .slab_faces import BAR_PENETRATION_MM, BOTTOM_BAR_ROLE, TOP_BAR_ROLE, SlabFaces, main_segment, slab_faces
from .slab_notes import FrozenMap, SlabField, UnparsedClause, angle_gap, owner_handle, read_slab_notes, to_plain
from .subviews import SubView, split_subviews

if TYPE_CHECKING:
    from .marked_slab import MarkedSlab

FAMILY_BOTTOM = "bottom"
FAMILY_TOP = "top"
CATEGORY_SPEC = "spec"
CATEGORY_EXTENSION = "extension"
CATEGORY_LABEL = "label"
CATEGORY_LEGEND = "legend"
CATEGORY_OTHER = "other"
STATUS_BOUND = "bound"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_UNBOUND = "unbound"
STATUS_NOT_BINDABLE = "not_bindable"
BASIS_SINGLE = "single_candidate"
BASIS_LABELLED = "other_candidates_labelled"
BASIS_END_DISTANCE = "end_distance_consistent"
BASIS_NEAREST = "nearest_with_margin"
BASIS_LENGTH = "length_matches_value"
FLAG_FAR_FROM_END = "far_from_bar_end"
REASON_NO_END_NEAR = "no_bar_end_near_text"
REASON_SEVERAL_ENDS = "several_bars_end_near_text"
REASON_OWN_BAR_THROUGH = "own_bar_through_text"
REASON_IMPLAUSIBLE_SPEC = "implausible_spec"

TEXT_ROLES = MappingProxyType({
    "slab_bottom_bar_text": FAMILY_BOTTOM,
    "slab_top_bar_text": FAMILY_TOP,
    "slab_top_bar_dimension": FAMILY_TOP,
})
BAR_ROLES = MappingProxyType({BOTTOM_BAR_ROLE: FAMILY_BOTTOM, TOP_BAR_ROLE: FAMILY_TOP})

PARALLEL_DEG = 5.0
OFFSET_MIN_MM = 100.0
OFFSET_MAX_MM = 400.0
MARGIN_MM = 100.0
EXTENSION_MAX_MM = 600.0
EXTENSION_END_TOL_MM = 100.0
THROUGH_TEXT_SHARE = 0.5
LENGTH_MATCH_TOL_MM = 10.0
LENGTH_MATCH_MID = 0.05
LENGTH_MATCH_OTHERS = 3.0
NEARBY_RADIUS_MM = 1000.0
DUPLICATE_TOL_UNITS = 0.05
SPEC_DIAMETER_MM = (4, 50)
SPEC_SPACING_MM = (50, 500)

SPEC_RE = re.compile(
    r"^(?P<count>\d{1,3})?(?P<grade>φ|Φ|Ф|%%1[3][0-9])(?P<dia>\d{1,2})(?:@(?P<spacing>\d{2,3}))?(?:\((?P<note>[^)]*)\))?$"
)
EXTENSION_RE = re.compile(r"^\d{3,4}$")
LABEL_RE = re.compile(r"^(?:板[面底顶])?(?:通长|附加|分布|构造|贯通|非贯通|负|底|面)(?:钢)?筋$|^板[面底顶](?:通长|附加)筋.*$")

# --------------------------------------------------------------------------- records


@dataclass(frozen=True, slots=True)
class RebarSpec:
    """``φ8@150`` → grade token ``φ``, diameter 8, spacing 150; ``4φ12`` → count 4.

    The grade token is the drawing's glyph (``φ`` or ``%%13N``); it is not translated
    into a steel grade.
    """

    grade_token: str
    diameter_mm: int
    spacing_mm: int | None
    count: int | None


@dataclass(frozen=True, slots=True)
class PanelSpan:
    """Length of a bar's main segment inside one panel."""

    panel_index: int
    panel_key: str
    length_units: float
    length_mm: float | None


@dataclass(frozen=True, slots=True)
class BarLine:
    """A bar polyline. ``direction``: ``x`` | ``y`` | ``oblique``; ``panels`` lists the
    panels entered by more than 200 mm; ``duplicates`` are identical polylines merged
    into this one; ``specs`` are the distinct spec values bound to it."""

    handle: str
    family: str
    start: Point
    end: Point
    direction: str
    angle_deg: float
    length_units: float
    length_mm: float | None
    bbox: Box
    panels: tuple[PanelSpan, ...]
    duplicates: tuple[str, ...] = ()
    specs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BarCandidate:
    """A bar that satisfies the binding conditions for a text."""

    bar_handle: str
    offset_units: float
    offset_mm: float | None
    projection: float
    end_distance_mm: float | None = None


@dataclass(frozen=True, slots=True)
class NearbyBar:
    """A bar close to an unbound text, with the condition it failed."""

    bar_handle: str
    distance_units: float
    failed: str  # direction | offset | projection | through_text | end_distance


@dataclass(frozen=True, slots=True)
class RebarText:
    """One rebar text and where it went.

    ``status``: ``bound`` (``basis``: ``single_candidate`` | ``other_candidates_labelled``
    | ``end_distance_consistent`` | ``nearest_with_margin`` | ``length_matches_value``),
    ``ambiguous`` (``candidates``), ``unbound`` (``nearby``), ``not_bindable`` (labels,
    legend texts, other). ``candidates`` are kept for bound texts too. ``panels`` are the
    keys of the bar's panels. ``reason`` (not bound): ``several_bars_within_margin``,
    ``bar_spec_conflict``, ``several_bars_end_near_text``, ``no_bar_meets_conditions``,
    ``no_bar_end_near_text``, ``own_bar_through_text``, ``unit_unresolved``,
    ``implausible_spec`` or the category. ``flags``: ``far_from_bar_end`` for an extension
    text next to bars whose ends are all farther than its value (such a text is never
    bound).
    """

    handle: str
    raw: str
    value: str
    family: str
    category: str
    role: str
    status: str
    basis: str | None
    bar_handle: str | None
    candidates: tuple[BarCandidate, ...]
    nearby: tuple[NearbyBar, ...]
    panels: tuple[str, ...]
    spec: RebarSpec | None
    extension_mm: int | None
    center: Point
    rotation_deg: float
    bbox: Box
    reason: str | None = None
    flags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PanelRebarItem:
    """A bound text as seen from one panel (``direction`` of its bar). ``flags`` are the
    text's flags (always empty: bound texts carry none)."""

    raw: str
    text_handle: str
    bar_handle: str
    direction: str
    basis: str
    spec: RebarSpec | None
    length_in_panel_mm: float | None
    flags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PanelAmbiguity:
    """An ambiguous text one of whose candidate bars enters this panel (``reason`` as on
    the text)."""

    raw: str
    text_handle: str
    bar_handles: tuple[str, ...]
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class PanelRebar:
    """Rebar of one panel: bottom and top spec texts, top-bar extensions (bound texts
    only), ambiguous texts whose candidate bars enter this panel and the bars without any
    bound spec text. ``flagged`` is kept for compatibility and stays empty (bound texts
    carry no flags)."""

    panel_index: int
    panel_key: str
    bottom: tuple[PanelRebarItem, ...]
    top: tuple[PanelRebarItem, ...]
    extensions: tuple[PanelRebarItem, ...]
    ambiguous: tuple[PanelAmbiguity, ...]
    bars_without_text: tuple[str, ...]
    flagged: tuple[PanelRebarItem, ...] = ()


@dataclass(frozen=True, slots=True)
class RebarBinding:
    """Everything ``bind_rebar`` found on one view.

    ``status``: ``panels`` (bars attributed to panels) or ``bars_only`` (no panels:
    ``faces`` missing or ``field_only``; ``reasons`` says why). ``counts`` per category
    and status; ``nearest_baseline`` is the share of spec texts whose nearest and second
    nearest same-family bar differ by less than the margin when only distance is used
    (the design's ambiguity measure).
    """

    drawing_id: str
    formal_number: str
    view_key: str
    status: str
    reasons: tuple[str, ...]
    unit: UnitFactor
    bars: tuple[BarLine, ...]
    texts: tuple[RebarText, ...]
    panels: tuple[PanelRebar, ...]
    counts: Mapping[str, int]
    nearest_baseline: Mapping[str, int]

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)

    def text(self, handle: str) -> RebarText | None:
        for item in self.texts:
            if item.handle == handle:
                return item
        return None

    def bar(self, handle: str) -> BarLine | None:
        for item in self.bars:
            if item.handle == handle:
                return item
        return None

    @property
    def ambiguous(self) -> tuple[RebarText, ...]:
        return tuple(item for item in self.texts if item.status == STATUS_AMBIGUOUS)


# --------------------------------------------------------------------------- helpers


def parse_spec(value: str) -> RebarSpec | None:
    """``φ8@150``, ``φ10@200``, ``4φ12``; None for anything else, including a diameter
    outside 4–50 mm or a spacing outside 50–500 mm."""

    spec = _spec_match(value)
    return spec if spec is not None and _plausible(spec) else None


def _spec_match(value: str) -> RebarSpec | None:
    match = SPEC_RE.match(value.replace(" ", ""))
    if match is None:
        return None
    if match.group("spacing") is None and match.group("count") is None:
        return None
    return RebarSpec(
        grade_token=match.group("grade"),
        diameter_mm=int(match.group("dia")),
        spacing_mm=int(match.group("spacing")) if match.group("spacing") else None,
        count=int(match.group("count")) if match.group("count") else None,
    )


def _plausible(spec: RebarSpec) -> bool:
    low, high = SPEC_DIAMETER_MM
    if not low <= spec.diameter_mm <= high:
        return False
    low, high = SPEC_SPACING_MM
    return spec.spacing_mm is None or low <= spec.spacing_mm <= high


def _category(entity: Entity, value: str) -> str:
    if "@" in value or _spec_match(value) is not None:
        return CATEGORY_SPEC
    if EXTENSION_RE.match(value):
        return CATEGORY_EXTENSION
    if LABEL_RE.match(value):
        return CATEGORY_LABEL
    return CATEGORY_OTHER


def _angle(start: Point, end: Point) -> float:
    return math.degrees(math.atan2(end[1] - start[1], end[0] - start[0])) % 180.0


def _direction(angle: float) -> str:
    if angle <= PARALLEL_DEG or angle >= 180.0 - PARALLEL_DEG:
        return "x"
    if abs(angle - 90.0) <= PARALLEL_DEG:
        return "y"
    return "oblique"


def _geometry(point: Point, start: Point, end: Point) -> tuple[float, float, float]:
    """(perpendicular offset to the bar line, projection 0..1 on the main segment, segment distance)."""

    sx, sy = start
    dx, dy = end[0] - sx, end[1] - sy
    length = math.hypot(dx, dy)
    if length <= 0:
        distance = math.hypot(point[0] - sx, point[1] - sy)
        return distance, 0.0, distance
    px, py = point[0] - sx, point[1] - sy
    t = (px * dx + py * dy) / (length * length)
    offset = abs(px * dy - py * dx) / length
    clamped = min(max(t, 0.0), 1.0)
    distance = math.hypot(px - clamped * dx, py - clamped * dy)
    return offset, t, distance


@dataclass(slots=True)
class _Bar:
    entity: Entity
    handle: str
    family: str
    start: Point
    end: Point
    angle: float
    duplicates: list[str]


@dataclass(slots=True)
class _Prepared:
    entity: Entity
    value: str
    family: str
    category: str
    candidates: list[BarCandidate]
    nearby: list[NearbyBar]
    margin: float
    far: list[BarCandidate] = dataclass_field(default_factory=list)
    rivals: list[BarCandidate] = dataclass_field(default_factory=list)
    through: list[BarCandidate] = dataclass_field(default_factory=list)
    problem: str | None = None


@dataclass(frozen=True, slots=True)
class _Outcome:
    status: str
    candidate: BarCandidate | None = None
    basis: str | None = None
    reason: str | None = None
    listed: tuple[BarCandidate, ...] | None = None
    flags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Window:
    low: float
    high: float
    margin: float
    reach: float
    radius: float


# --------------------------------------------------------------------------- main entry


def bind_rebar(view: SubView, faces: SlabFaces | None = None, *, unit: UnitFactor | None = None) -> RebarBinding:
    """Bind rebar texts to bars and bars to the panels of ``faces`` (see module docstring)."""

    factor = unit if unit is not None else (faces.unit if faces is not None else unit_factor(view))
    mpu = float(factor.mm_per_unit) if factor.proven else None
    reasons: list[str] = []
    if faces is None:
        reasons.append("no_faces")
    elif faces.status != "panels" or faces.locator is None:
        reasons.extend(faces.reasons or ("field_only",))
    if mpu is None:
        reasons.append("unit_unresolved")
    bars = _bars(view)
    spans = _spans(bars, faces, mpu)
    bar_index = GridIndex([bar.entity.bbox for bar in bars]) if bars else None
    legend_boxes = _legend_boxes(view)
    range_box = faces.range_bbox if faces is not None else None
    baseline = {"spec_texts": 0, "nearest_ambiguous": 0}
    prepared: list[_Prepared] = []
    for entity in view.texts():
        family = TEXT_ROLES.get(entity.role or "")
        if family is None:
            continue
        value = entity.text.spec[1].replace("\n", "").strip()
        category = _category(entity, value)
        center = entity.text.center
        legend = (range_box is not None and not point_in_box(center, range_box)) or any(
            point_in_box(center, box) for box in legend_boxes
        )
        if legend and category in {CATEGORY_SPEC, CATEGORY_EXTENSION, CATEGORY_LABEL}:
            category = CATEGORY_LEGEND
        prepared.append(_prepare(entity, value, family, category, bars, bar_index, mpu, baseline))
    lengths = {bar.handle: math.dist(bar.start, bar.end) * mpu for bar in bars} if mpu is not None else {}
    texts = _resolve(prepared, spans, mpu, lengths)
    bar_specs: dict[str, list[str]] = {}
    for item in texts:
        if item.category == CATEGORY_SPEC and item.status == STATUS_BOUND and item.bar_handle is not None:
            bar_specs.setdefault(item.bar_handle, []).append(item.value)
    panels = _panel_rebar(faces, bars, spans, texts, mpu)
    counts: dict[str, int] = {}
    for item in texts:
        counts[f"{item.category}"] = counts.get(item.category, 0) + 1
        counts[f"{item.category}.{item.status}"] = counts.get(f"{item.category}.{item.status}", 0) + 1
        if item.basis:
            counts[f"{item.category}.{item.basis}"] = counts.get(f"{item.category}.{item.basis}", 0) + 1
    counts["bars"] = len(bars)
    counts["bars_duplicate_merged"] = sum(len(bar.duplicates) for bar in bars)
    counts["bars_with_spec_text"] = sum(1 for bar in bars if bar.handle in bar_specs)
    bar_records = tuple(
        _bar_record(bar, spans.get(bar.handle, ()), mpu, tuple(dict.fromkeys(bar_specs.get(bar.handle, ()))))
        for bar in bars
    )
    return RebarBinding(
        drawing_id=view.sheet.drawing_id,
        formal_number=view.sheet.formal_number,
        view_key=view.key,
        status="panels" if not reasons else "bars_only",
        reasons=tuple(dict.fromkeys(reasons)),
        unit=factor,
        bars=bar_records,
        texts=tuple(texts),
        panels=panels,
        counts=FrozenMap(dict(sorted(counts.items()))),
        nearest_baseline=FrozenMap(baseline),
    )


def _bars(view: SubView) -> list[_Bar]:
    drawn: list[tuple[Entity, str, tuple[Point, Point]]] = []
    for entity in view.entities:
        family = BAR_ROLES.get(entity.role or "")
        if family is None or entity.kind not in {"polyline", "segment"}:
            continue
        segment = main_segment(entity)
        if segment is not None:
            drawn.append((entity, family, segment))
    index = GridIndex([entity.bbox for entity, _, _ in drawn]) if drawn else None
    found: list[_Bar] = []
    kept: dict[int, _Bar] = {}
    for position, (entity, family, segment) in enumerate(drawn):
        handle = owner_handle(entity)
        twin = next((
            kept[other] for other in index.query(entity.bbox, DUPLICATE_TOL_UNITS)  # type: ignore[union-attr]
            if other in kept and kept[other].family == family and _same_points(kept[other].entity.points, entity.points)
        ), None)
        if twin is not None:
            if handle != twin.handle and handle not in twin.duplicates:
                twin.duplicates.append(handle)
            continue
        bar = _Bar(entity=entity, handle=handle, family=family, start=segment[0], end=segment[1],
                   angle=_angle(*segment), duplicates=[])
        kept[position] = bar
        found.append(bar)
    return found


def _same_points(a: Sequence[Point], b: Sequence[Point]) -> bool:
    """Same vertices, in either order, each coordinate within ``DUPLICATE_TOL_UNITS``."""

    if len(a) != len(b):
        return False

    def close(p: Point, q: Point) -> bool:
        return abs(p[0] - q[0]) <= DUPLICATE_TOL_UNITS and abs(p[1] - q[1]) <= DUPLICATE_TOL_UNITS

    return all(map(close, a, b)) or all(map(close, a, reversed(b)))


def _spans(bars: Sequence[_Bar], faces: SlabFaces | None, mpu: float | None) -> dict[str, tuple[PanelSpan, ...]]:
    if faces is None or faces.locator is None or mpu is None:
        return {}
    threshold = BAR_PENETRATION_MM / mpu
    found: dict[str, tuple[PanelSpan, ...]] = {}
    for bar in bars:
        lengths = faces.locator.panel_lengths(bar.start, bar.end)
        found[bar.handle] = tuple(
            PanelSpan(panel_index=index, panel_key=faces.panels[index].key, length_units=length, length_mm=round(length * mpu, 1))
            for index, length in sorted(lengths.items())
            if length > threshold
        )
    return found


def _legend_boxes(view: SubView) -> list[Box]:
    return [block.bbox for block in (*view.notes, *view.shared_notes) if block.bbox is not None]


def _bar_record(bar: _Bar, spans: tuple[PanelSpan, ...], mpu: float | None, specs: tuple[str, ...]) -> BarLine:
    length = math.hypot(bar.end[0] - bar.start[0], bar.end[1] - bar.start[1])
    return BarLine(
        handle=bar.handle,
        family=bar.family,
        start=bar.start,
        end=bar.end,
        direction=_direction(bar.angle),
        angle_deg=round(bar.angle, 3),
        length_units=length,
        length_mm=round(length * mpu, 1) if mpu is not None else None,
        bbox=bar.entity.bbox,
        panels=spans,
        duplicates=tuple(bar.duplicates),
        specs=specs,
    )


def _window(height: float, mpu: float | None) -> _Window:
    if mpu is not None:
        return _Window(OFFSET_MIN_MM / mpu, OFFSET_MAX_MM / mpu, MARGIN_MM / mpu, EXTENSION_MAX_MM / mpu, NEARBY_RADIUS_MM / mpu)
    return _Window(height / 3.0, 4.0 * height / 3.0, height / 3.0, 2.0 * height, 10.0 * height / 3.0)


def _prepare(
    entity: Entity,
    value: str,
    family: str,
    category: str,
    bars: Sequence[_Bar],
    bar_index: GridIndex | None,
    mpu: float | None,
    baseline: dict[str, int],
) -> _Prepared:
    """Every bar meeting the conditions for this text (no resolution yet)."""

    height = float(entity.text.height or 0.0) or 3.0
    window = _window(height, mpu)
    prepared = _Prepared(entity=entity, value=value, family=family, category=category, candidates=[], nearby=[],
                         margin=window.margin)
    if category not in {CATEGORY_SPEC, CATEGORY_EXTENSION}:
        return prepared
    extension = category == CATEGORY_EXTENSION
    if category == CATEGORY_SPEC and _spec_match(value) is not None and parse_spec(value) is None:
        prepared.problem = REASON_IMPLAUSIBLE_SPEC
        return prepared
    if extension and mpu is None:
        prepared.problem = "unit_unresolved"
        return prepared
    if bar_index is None:
        return prepared
    through = THROUGH_TEXT_SHARE * height if extension else 0.0
    low, high = max(window.low, through), window.high
    reach = window.reach if extension else high
    center = entity.text.center
    rotation = float(entity.text.rotation_deg or 0.0) % 180.0
    distances: list[float] = []
    for _, position in bar_index.nearest(center, max(window.radius, 2.0 * reach)):
        bar = bars[position]
        if bar.family != family:
            continue
        offset, t, segment_distance = _geometry(center, bar.start, bar.end)
        distances.append(segment_distance)
        end_mm = None
        if mpu is not None:
            end_mm = min(t, 1.0 - t) * math.hypot(bar.end[0] - bar.start[0], bar.end[1] - bar.start[1]) * mpu
        candidate = BarCandidate(
            bar_handle=bar.handle,
            offset_units=round(offset, 4),
            offset_mm=round(offset * mpu, 1) if mpu is not None else None,
            projection=round(t, 4),
            end_distance_mm=round(end_mm, 1) if end_mm is not None else None,
        )
        if angle_gap(rotation, bar.angle) > PARALLEL_DEG:
            failed = "direction"
        elif not (0.0 <= t <= 1.0):
            failed = "projection"
        elif offset < through:
            failed = "through_text"
            if extension and _near_end(candidate, value):
                prepared.through.append(candidate)
        elif not (low <= offset <= reach):
            failed = "offset"
        else:
            if not extension:
                prepared.candidates.append(candidate)
                continue
            near = _near_end(candidate, value)
            if offset <= high and near:
                prepared.candidates.append(candidate)
                continue
            if offset <= high:
                prepared.far.append(candidate)
                failed = "end_distance"
            else:
                if near:
                    prepared.rivals.append(candidate)
                failed = "offset"
        prepared.nearby.append(NearbyBar(bar_handle=bar.handle, distance_units=round(segment_distance, 4), failed=failed))
    if category == CATEGORY_SPEC:
        baseline["spec_texts"] += 1
        distances.sort()
        if len(distances) >= 2 and distances[1] - distances[0] < window.margin:
            baseline["nearest_ambiguous"] += 1
    for found in (prepared.candidates, prepared.far, prepared.rivals, prepared.through):
        found.sort(key=lambda item: (item.offset_units, item.bar_handle))
    prepared.nearby.sort(key=lambda item: (item.distance_units, item.bar_handle))
    return prepared


def _resolve(
    prepared: Sequence[_Prepared],
    spans: Mapping[str, tuple[PanelSpan, ...]],
    mpu: float | None,
    lengths: Mapping[str, float] | None = None,
) -> list[RebarText]:
    labelled: dict[str, set[str]] = {}
    for item in prepared:
        if item.category == CATEGORY_SPEC and len(item.candidates) == 1:
            labelled.setdefault(item.candidates[0].bar_handle, set()).add(item.value)
    outcomes = [
        _resolve_extension(item) if item.category == CATEGORY_EXTENSION else _resolve_spec(item, labelled)
        for item in prepared
    ]
    for position, candidate in _length_matches(prepared, outcomes, lengths or {}).items():
        outcomes[position] = _Outcome(STATUS_BOUND, candidate, BASIS_LENGTH, listed=outcomes[position].listed)
    specs: dict[str, set[str]] = {}
    for item, outcome in zip(prepared, outcomes):
        if outcome.candidate is not None and item.category == CATEGORY_SPEC:
            specs.setdefault(outcome.candidate.bar_handle, set()).add(item.value)
    texts: list[RebarText] = []
    for item, outcome in zip(prepared, outcomes):
        if (
            outcome.candidate is not None and item.category == CATEGORY_SPEC and outcome.basis != BASIS_SINGLE
            and len(specs.get(outcome.candidate.bar_handle, ())) > 1
        ):
            outcome = _Outcome(STATUS_AMBIGUOUS, reason="bar_spec_conflict")
        texts.append(_text_record(item, outcome, spans))
    return texts


def _resolve_spec(item: _Prepared, labelled: Mapping[str, set[str]]) -> _Outcome:
    if item.category != CATEGORY_SPEC:
        return _Outcome(STATUS_NOT_BINDABLE, reason=item.category)
    if item.problem is not None:
        return _Outcome(STATUS_NOT_BINDABLE, reason=item.problem)
    options = item.candidates
    if len(options) == 1:
        return _Outcome(STATUS_BOUND, options[0], BASIS_SINGLE)
    if not options:
        return _Outcome(STATUS_UNBOUND, reason="no_bar_meets_conditions")
    free = [c for c in options if not (labelled.get(c.bar_handle, set()) - {item.value})]
    if len(free) == 1:
        return _Outcome(STATUS_BOUND, free[0], BASIS_LABELLED)
    options = free or options
    if len(options) > 1 and options[1].offset_units - options[0].offset_units >= item.margin:
        return _Outcome(STATUS_BOUND, options[0], BASIS_NEAREST)
    return _Outcome(STATUS_AMBIGUOUS, reason="several_bars_within_margin")


def _resolve_extension(item: _Prepared) -> _Outcome:
    if item.problem is not None:
        return _Outcome(STATUS_UNBOUND, reason=item.problem, listed=())
    plausible = sorted((*item.candidates, *item.rivals), key=lambda c: (c.offset_units, c.bar_handle))
    if len(item.candidates) == 1 and not item.rivals:
        basis = BASIS_END_DISTANCE if item.far else BASIS_SINGLE
        listed = tuple(sorted((*item.candidates, *item.far), key=lambda c: (c.offset_units, c.bar_handle)))
        return _Outcome(STATUS_BOUND, item.candidates[0], basis, listed=listed)
    if item.candidates:
        return _Outcome(STATUS_AMBIGUOUS, reason=REASON_SEVERAL_ENDS, listed=tuple(plausible))
    if item.through:
        return _Outcome(STATUS_UNBOUND, reason=REASON_OWN_BAR_THROUGH, listed=())
    if item.far:
        return _Outcome(STATUS_UNBOUND, reason=REASON_NO_END_NEAR, listed=(), flags=(FLAG_FAR_FROM_END,))
    return _Outcome(STATUS_UNBOUND, reason="no_bar_meets_conditions", listed=())


def _length_matches(
    prepared: Sequence[_Prepared],
    outcomes: Sequence[_Outcome],
    lengths: Mapping[str, float],
) -> dict[int, BarCandidate]:
    """Ambiguous extension texts that ``length_matches_value`` settles, by position (the rule
    is in the module docstring)."""

    taken = {
        outcome.candidate.bar_handle
        for item, outcome in zip(prepared, outcomes)
        if item.category == CATEGORY_EXTENSION and outcome.status == STATUS_BOUND and outcome.candidate is not None
    }
    picks: dict[int, BarCandidate] = {}
    for position, (item, outcome) in enumerate(zip(prepared, outcomes)):
        if item.category != CATEGORY_EXTENSION or outcome.reason != REASON_SEVERAL_ENDS:
            continue
        value, listed = float(item.value), outcome.listed or ()
        matching = [
            candidate for candidate in listed
            if candidate.bar_handle in lengths
            and abs(lengths[candidate.bar_handle] - value) <= LENGTH_MATCH_TOL_MM
            and abs(candidate.projection - 0.5) <= LENGTH_MATCH_MID
        ]
        if len(matching) != 1 or matching[0].bar_handle in taken:
            continue
        (chosen,) = matching
        if not any(candidate.bar_handle == chosen.bar_handle for candidate in item.candidates):
            continue
        if all(lengths.get(candidate.bar_handle, 0.0) >= LENGTH_MATCH_OTHERS * value for candidate in listed if candidate is not chosen):
            picks[position] = chosen
    chosen_bars = [candidate.bar_handle for candidate in picks.values()]
    return {position: candidate for position, candidate in picks.items() if chosen_bars.count(candidate.bar_handle) == 1}


def _near_end(candidate: BarCandidate, value: str) -> bool:
    return candidate.end_distance_mm is not None and candidate.end_distance_mm <= float(value) + EXTENSION_END_TOL_MM


def _text_record(item: _Prepared, outcome: _Outcome, spans: Mapping[str, tuple[PanelSpan, ...]]) -> RebarText:
    text = item.entity.text
    status, candidate = outcome.status, outcome.candidate
    listed = tuple(item.candidates) if outcome.listed is None else outcome.listed
    return RebarText(
        handle=owner_handle(item.entity),
        raw=text.raw,
        value=item.value,
        family=item.family,
        category=item.category,
        role=item.entity.role or "",
        status=status,
        basis=outcome.basis,
        bar_handle=candidate.bar_handle if candidate is not None else None,
        candidates=listed,
        nearby=tuple(item.nearby[:3]) if status == STATUS_UNBOUND else (),
        panels=tuple(span.panel_key for span in spans.get(candidate.bar_handle, ())) if candidate is not None else (),
        spec=parse_spec(item.value) if item.category in {CATEGORY_SPEC, CATEGORY_LEGEND} else None,
        extension_mm=int(item.value) if item.category == CATEGORY_EXTENSION else None,
        center=text.center,
        rotation_deg=float(text.rotation_deg or 0.0) % 360.0,
        bbox=item.entity.bbox,
        reason=None if status == STATUS_BOUND else outcome.reason,
        flags=outcome.flags,
    )


def _panel_rebar(
    faces: SlabFaces | None,
    bars: Sequence[_Bar],
    spans: Mapping[str, tuple[PanelSpan, ...]],
    texts: Sequence[RebarText],
    mpu: float | None,
) -> tuple[PanelRebar, ...]:
    if faces is None or faces.locator is None or not faces.panels:
        return ()
    bar_by_handle = {bar.handle: bar for bar in bars}
    per_panel: dict[int, dict[str, list]] = {}

    def slot(index: int) -> dict[str, list]:
        return per_panel.setdefault(index, {"bottom": [], "top": [], "extensions": [], "ambiguous": [], "bars": [], "flagged": []})

    for bar in bars:
        for span in spans.get(bar.handle, ()):
            slot(span.panel_index)["bars"].append(bar.handle)
    texted: set[str] = set()
    for item in texts:
        if item.status == STATUS_BOUND and item.bar_handle is not None:
            bar = bar_by_handle.get(item.bar_handle)
            if bar is None:
                continue
            if item.category == CATEGORY_SPEC:
                texted.add(bar.handle)
            for span in spans.get(bar.handle, ()):
                record = PanelRebarItem(
                    raw=item.value,
                    text_handle=item.handle,
                    bar_handle=bar.handle,
                    direction=_direction(bar.angle),
                    basis=item.basis or "",
                    spec=item.spec,
                    length_in_panel_mm=span.length_mm,
                    flags=item.flags,
                )
                slot(span.panel_index)["extensions" if item.category == CATEGORY_EXTENSION else bar.family].append(record)
        elif item.status == STATUS_AMBIGUOUS:
            touched: set[int] = set()
            for candidate in item.candidates:
                for span in spans.get(candidate.bar_handle, ()):
                    touched.add(span.panel_index)
            for index in sorted(touched):
                slot(index)["ambiguous"].append(PanelAmbiguity(
                    raw=item.value, text_handle=item.handle, bar_handles=tuple(c.bar_handle for c in item.candidates),
                    reason=item.reason))
    records: list[PanelRebar] = []
    for index in sorted(per_panel):
        data = per_panel[index]
        records.append(PanelRebar(
            panel_index=index,
            panel_key=faces.panels[index].key,
            bottom=tuple(data["bottom"]),
            top=tuple(data["top"]),
            extensions=tuple(data["extensions"]),
            ambiguous=tuple(data["ambiguous"]),
            bars_without_text=tuple(dict.fromkeys(h for h in data["bars"] if h not in texted)),
            flagged=tuple(data["flagged"]),
        ))
    return tuple(records)


# --------------------------------------------------------------------------- coverage


CANTILEVER_MARK_RE = re.compile(r"^(?:YP|XB|YXB|TB)-?\d+[A-Za-z]?$")


@dataclass(frozen=True, slots=True)
class SlabViewCoverage:
    """What one slab-plan view yielded (``slab_extraction_coverage`` per view).

    ``panel_counts`` has ``slab``/``void``/``unresolved``/``total`` (empty when the view is
    ``field_only``); ``defaults_found`` names the quantities the sheet note supplied;
    ``missing`` gives ``quantity:reason`` for the others; ``h_texts`` counts ``h=`` texts
    attached to / outside panels; ``rebar`` repeats ``RebarBinding.counts``;
    ``ambiguous_rebar`` / ``unbound_rebar`` list text handles; ``uncovered`` names drawn
    things this reader does not turn into panels (e.g. ``cantilever_marks:YP1,YP2``).
    """

    drawing_id: str
    formal_number: str
    view_key: str
    title: str | None
    status: str
    reasons: tuple[str, ...]
    panel_counts: Mapping[str, int]
    panel_area_m2: Mapping[str, float]
    default_thickness_mm: float | None
    default_top_elevation_m: tuple[float, float] | None
    defaults_found: tuple[str, ...]
    missing: tuple[str, ...]
    exceptions: Mapping[str, int]
    unparsed_clauses: tuple[UnparsedClause, ...]
    panels_with_pending: int
    h_texts: Mapping[str, int]
    h_texts_unattached: tuple[str, ...]
    rebar: Mapping[str, int]
    ambiguous_rebar: tuple[str, ...]
    unbound_rebar: tuple[str, ...]
    nearest_baseline: Mapping[str, int]
    uncovered: tuple[str, ...]
    uncovered_handles: tuple[str, ...]
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


@dataclass(frozen=True)
class SlabViewReading:
    """Notes, panels, rebar and coverage of one slab-plan view.

    ``view`` (the ``SubView`` read) is a constructor argument and an attribute, but not a
    dataclass field: the base's ``SubView`` cannot be pickled or deep-copied, so it stays
    out of ``asdict`` / ``to_dict`` / pickling (an unpickled reading has ``view = None``;
    ``copy.deepcopy`` shares it). ``status`` / ``reasons`` repeat the panel status
    (``field_only`` with e.g. ``unit_unresolved``).
    """

    field: SlabField
    faces: SlabFaces
    rebar: RebarBinding
    coverage: SlabViewCoverage
    view: InitVar[SubView | None] = None

    def __post_init__(self, view: SubView | None) -> None:
        object.__setattr__(self, "_view", view)

    @property
    def status(self) -> str:
        return self.faces.status

    @property
    def reasons(self) -> tuple[str, ...]:
        return self.faces.reasons

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)

    def __getstate__(self) -> dict[str, Any]:
        return {name: value for name, value in self.__dict__.items() if name != "_view"}

    def __setstate__(self, state: Mapping[str, Any]) -> None:
        self.__dict__.update(state)
        self.__dict__.setdefault("_view", None)

    def __deepcopy__(self, memo: dict[int, Any]) -> "SlabViewReading":
        clone = object.__new__(type(self))
        for name, value in self.__dict__.items():
            clone.__dict__[name] = value if name == "_view" else copy.deepcopy(value, memo)
        return clone


SlabViewReading.view = property(lambda self: self.__dict__.get("_view"), doc="The SubView read (None after unpickling).")  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class SlabSheetCoverage:
    """Per sheet: the slab views read, marked slabs found, and the views not read."""

    drawing_id: str
    formal_number: str
    title: str
    views: tuple[SlabViewCoverage, ...]
    marked_slabs: tuple[str, ...]
    other_views: tuple[tuple[str, str, str | None, str | None], ...]
    totals: Mapping[str, int]
    uncovered: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


@dataclass(frozen=True, slots=True)
class SlabSheetReading:
    drawing_id: str
    views: tuple[SlabViewReading, ...]
    marked: tuple["MarkedSlab", ...]
    coverage: SlabSheetCoverage

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


def read_slab_view(view: SubView, *, unit: UnitFactor | None = None, peers: Iterable[SubView] = ()) -> SlabViewReading:
    """``read_slab_notes`` → ``slab_faces`` → ``bind_rebar`` → ``view_coverage`` for one view."""

    slab_field = read_slab_notes(view)
    faces = slab_faces(view, field=slab_field, unit=unit, peers=peers)
    rebar = bind_rebar(view, faces)
    return SlabViewReading(field=slab_field, faces=faces, rebar=rebar, coverage=view_coverage(view, faces, rebar), view=view)


def view_coverage(view: SubView, faces: SlabFaces, rebar: RebarBinding) -> SlabViewCoverage:
    slab_field = faces.field
    counts: dict[str, int] = {}
    areas: dict[str, float] = {}
    if faces.status == "panels":
        counts = {key: int(value) for key, value in faces.counts.items()}
        counts["total"] = len(faces.panels)
        for panel in faces.panels:
            key = panel.classification.value
            areas[key] = areas.get(key, 0.0) + (panel.geometry.area_m2 or 0.0)
    attached = sum(1 for panel in faces.panels for text in panel.local_texts if text.kind == "h_text")
    defaults_found = tuple(
        name for name, value in (("thickness_mm", slab_field.default_thickness), ("top_elevation_m", slab_field.default_top_elevation))
        if value is not None
    )
    top = slab_field.default_top_elevation
    exceptions: dict[str, int] = {}
    for exception in slab_field.exceptions:
        exceptions[exception.binding] = exceptions.get(exception.binding, 0) + 1
    marks = [
        entity for entity in view.texts()
        if CANTILEVER_MARK_RE.match(entity.text.value.replace("\n", "").strip())
    ]
    uncovered: list[str] = []
    if marks:
        names = sorted({entity.text.value.strip() for entity in marks})
        uncovered.append("cantilever_marks:" + ",".join(names))
    return SlabViewCoverage(
        drawing_id=view.sheet.drawing_id,
        formal_number=view.sheet.formal_number,
        view_key=view.key,
        title=view.title.text if view.title is not None else None,
        status=faces.status,
        reasons=faces.reasons,
        panel_counts=FrozenMap(counts),
        panel_area_m2=FrozenMap({key: round(value, 1) for key, value in sorted(areas.items())}),
        default_thickness_mm=slab_field.default_thickness.value if slab_field.default_thickness else None,
        default_top_elevation_m=(top.low, top.high) if top is not None else None,
        defaults_found=defaults_found,
        missing=tuple(f"{item.quantity}:{item.reason}" for item in slab_field.missing),
        exceptions=FrozenMap(exceptions),
        unparsed_clauses=slab_field.unparsed_clauses,
        panels_with_pending=sum(1 for panel in faces.panels if panel.thickness.pending or panel.top_elevation.pending),
        h_texts=FrozenMap({"attached": attached, "unattached": len(faces.unattached_h_texts)}),
        h_texts_unattached=tuple(text.handle for text in faces.unattached_h_texts),
        rebar=rebar.counts,
        ambiguous_rebar=tuple(text.handle for text in rebar.texts if text.status == STATUS_AMBIGUOUS),
        unbound_rebar=tuple(text.handle for text in rebar.texts if text.status == STATUS_UNBOUND),
        nearest_baseline=rebar.nearest_baseline,
        uncovered=tuple(uncovered),
        uncovered_handles=tuple(dict.fromkeys(owner_handle(entity) for entity in marks)),
        warnings=tuple(dict.fromkeys((*faces.warnings, *rebar.reasons))),
    )


def read_slab_sheet(
    sheet: Sheet,
    *,
    units: Mapping[tuple[str, str], UnitFactor] | None = None,
    peers: Iterable[SubView] = (),
    related: Iterable[Sheet] = (),
) -> SlabSheetReading:
    """Every slab-plan view of ``sheet`` plus its marked slabs, with per-sheet coverage.

    ``units`` (from ``project_unit_factors``) or ``peers`` supply proven unit factors for
    views that cannot prove their own; ``related`` sheets feed ``read_marked_slabs``.
    """

    from .marked_slab import read_marked_slabs

    peer_views = tuple(peers)
    views = split_subviews(sheet)
    readings: list[SlabViewReading] = []
    others: list[tuple[str, str, str | None, str | None]] = []
    for view in views:
        if view.kind == "plan" and view.view_type == "slab_plan":
            unit = units.get((sheet.drawing_id, view.key)) if units is not None else None
            readings.append(read_slab_view(view, unit=unit, peers=peer_views))
        else:
            others.append((view.key, view.kind, view.view_type, view.title.text if view.title is not None else None))
    marked = read_marked_slabs(sheet, related=related, units=units, peers=peer_views)
    totals: dict[str, int] = {}
    for reading in readings:
        for key, value in reading.coverage.panel_counts.items():
            totals[key] = totals.get(key, 0) + value
    uncovered = [item for reading in readings for item in reading.coverage.uncovered]
    untitled = [key for key, kind, _, _ in others if kind == "untitled"]
    if untitled:
        uncovered.append(f"untitled_views:{len(untitled)}")
    uncovered.extend(f"field_only:{reading.faces.view_key}:{'+'.join(reading.faces.reasons)}"
                     for reading in readings if reading.faces.status != "panels")
    coverage = SlabSheetCoverage(
        drawing_id=sheet.drawing_id,
        formal_number=sheet.formal_number,
        title=sheet.title,
        views=tuple(reading.coverage for reading in readings),
        marked_slabs=tuple(slab.mark_key for slab in marked),
        other_views=tuple(others),
        totals=FrozenMap(totals),
        uncovered=tuple(uncovered),
    )
    return SlabSheetReading(drawing_id=sheet.drawing_id, views=tuple(readings), marked=marked, coverage=coverage)


__all__ = [
    "BASIS_END_DISTANCE",
    "BASIS_LABELLED",
    "BASIS_NEAREST",
    "BASIS_SINGLE",
    "CATEGORY_EXTENSION",
    "CATEGORY_LABEL",
    "CATEGORY_LEGEND",
    "CATEGORY_OTHER",
    "CATEGORY_SPEC",
    "FLAG_FAR_FROM_END",
    "FAMILY_BOTTOM",
    "FAMILY_TOP",
    "STATUS_AMBIGUOUS",
    "STATUS_BOUND",
    "STATUS_NOT_BINDABLE",
    "STATUS_UNBOUND",
    "BarCandidate",
    "BarLine",
    "NearbyBar",
    "PanelAmbiguity",
    "PanelRebar",
    "PanelRebarItem",
    "PanelSpan",
    "RebarBinding",
    "RebarSpec",
    "RebarText",
    "SlabSheetCoverage",
    "SlabSheetReading",
    "SlabViewCoverage",
    "SlabViewReading",
    "bind_rebar",
    "parse_spec",
    "read_slab_sheet",
    "read_slab_view",
    "view_coverage",
]
