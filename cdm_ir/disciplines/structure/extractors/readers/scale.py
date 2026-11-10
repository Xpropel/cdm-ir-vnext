"""Unit factor of a sub-view: millimetres per drawing unit, proven by two independent pieces of evidence.

Evidence one is the view title's ``1:N`` text read against the frame's paper size.
Evidence two is the mode of ``dimension text ÷ span`` over dimensions whose BOTH
stops lie on axes of the view. Stops come from the dimension line's own ticks and
extension lines, never from where the text happens to sit, so a subdivision
dimension ending on a secondary beam is rejected instead of being matched to a
whole bay. Only agreement yields ``mm_per_unit``; anything else is
``unit_unresolved`` and no millimetre value may be derived.

A view without a ``1:N`` text (05/33, 06/33 and 18/33 here) may borrow the scale
text of a peer view whose own factor is proven, when the labelled axis grids are
congruent and the view's own dimensions agree. Which peers exist depends on what the
caller passes to :func:`unit_factor`; :func:`project_unit_factor` always considers
every self-proven view of the project, so readers use that.

Section details in column schedules have their own scale: ``b×h`` text ÷ detail
outline, every pair consistent, confirmed by detail dimensions whose stops lie on
opposite edges of one outline.
"""

from __future__ import annotations

import bisect
import math
import re
import statistics
import threading
from collections import OrderedDict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from .entities import (
    READER_VERSION,
    Box,
    Entity,
    GridIndex,
    SheetNotFound,
    box_gap,
    layer_role_table,
    load_sheet,
    on_cache_clear,
)

if TYPE_CHECKING:
    from .entities import SheetSource
    from .subviews import Axis, SubView

SCALE_TEXT_RE = re.compile(r"^1\s*:\s*(\d+(?:\.\d+)?)$")
SECTION_TEXT_RE = re.compile(r"^(\d{2,4})\s*x\s*(\d{2,4})$")
DIMENSION_VALUE_RE = re.compile(r"^\d{2,6}$")

STATUS_PROVEN = "proven"
STATUS_UNRESOLVED = "unit_unresolved"
RATIO_TOLERANCE = 0.005
MIN_DIMENSION_CHECKS = 3
MODE_SHARE = 0.6
MIN_SCALE_DENOMINATOR = 5.0
_FRAME_FACTORS = (1.0, 10.0, 20.0, 25.0, 50.0, 100.0, 150.0, 200.0, 250.0, 500.0, 1000.0)
PROJECT_INDEX_LIMIT = 4
_FORMAL_NUMBER_RE = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")

_CACHE_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class ScaleText:
    """A ``1:N`` text. ``bbox`` is presenter-view's box (what picking shows)."""

    raw: str
    denominator: float
    handle: str
    bbox: Box


@dataclass(frozen=True, slots=True)
class PaperMatch:
    name: str
    paper_mm: tuple[float, float]
    units_per_paper_mm: float
    frame_size: tuple[float, float]


@dataclass(frozen=True, slots=True)
class DimensionCheck:
    """One dimension judged against reference lines (axes, or detail outline edges).

    ``status``: ``accepted`` (both stops on references), ``off_centre`` (text not
    over its span), ``end_not_on_axis`` / ``end_not_on_outline``. ``ratio`` is
    value ÷ span in mm per drawing unit. ``source`` is ``exploded`` (text + lines)
    or ``native`` (a DIMENSION entity).
    """

    text_handle: str
    value_text: str
    value: float
    orientation: str
    start: float
    end: float
    span: float
    ratio: float
    start_ref: str | None
    end_ref: str | None
    status: str
    source: str
    handles: tuple[str, ...]

    @property
    def accepted(self) -> bool:
        return self.status == "accepted"


@dataclass(frozen=True, slots=True)
class SectionCheck:
    text_handle: str
    outline_handle: str
    value_text: str
    b: float
    h: float
    width_units: float
    height_units: float
    ratio: float
    swapped: bool
    status: str


@dataclass(frozen=True, slots=True)
class PeerEvidence:
    drawing_id: str
    view_key: str
    scale_text_handle: str
    mm_per_unit: float
    intervals: int
    max_interval_error: float
    shared_labels: tuple[str, ...]
    formal_number: str = ""


@dataclass(frozen=True, slots=True)
class UnitFactor:
    """Millimetres per drawing unit, or why it is not known.

    ``mm_per_unit`` is set only when ``status == "proven"``; use :meth:`to_mm`
    rather than multiplying yourself so an unresolved factor can never leak.
    """

    status: str
    mm_per_unit: float | None
    basis: tuple[str, ...]
    reasons: tuple[str, ...]
    scale_text: ScaleText | None
    paper: PaperMatch | None
    dimension_mode: float | None
    dimension_checks: tuple[DimensionCheck, ...] = ()
    dissenting_checks: tuple[DimensionCheck, ...] = ()
    rejected_checks: tuple[DimensionCheck, ...] = ()
    section_checks: tuple[SectionCheck, ...] = ()
    peer: PeerEvidence | None = None
    notes: tuple[str, ...] = ()

    @property
    def proven(self) -> bool:
        return self.status == STATUS_PROVEN and self.mm_per_unit is not None

    @property
    def handles(self) -> tuple[str, ...]:
        found: list[str] = []
        if self.scale_text is not None:
            found.append(self.scale_text.handle)
        if self.peer is not None:
            found.append(self.peer.scale_text_handle)
        for check in self.section_checks:
            if check.status == "accepted":
                found.extend((check.text_handle, check.outline_handle))
        for check in self.dimension_checks:
            found.extend(check.handles)
        return tuple(dict.fromkeys(found))

    def to_mm(self, length_units: float | None) -> float | None:
        if not self.proven or length_units is None:
            return None
        return float(length_units) * self.mm_per_unit

    def as_fact(self) -> dict[str, Any]:
        """Compact, JSON-ready form for ``fields.unit_factor`` of a Ground fact."""

        return {
            "status": self.status,
            "mm_per_unit": self.mm_per_unit,
            "basis": list(self.basis),
            "scale_text_handle": self.scale_text.handle if self.scale_text else None,
            "scale_text": self.scale_text.raw if self.scale_text else None,
            "dimension_checks": [check.text_handle for check in self.dimension_checks],
            "dimension_mode": self.dimension_mode,
            "dissenting_checks": [check.text_handle for check in self.dissenting_checks],
            "section_checks": [check.text_handle for check in self.section_checks if check.status == "accepted"],
            "peer": (
                {
                    "drawing_id": self.peer.drawing_id,
                    "formal_number": self.peer.formal_number,
                    "view_key": self.peer.view_key,
                    "scale_text_handle": self.peer.scale_text_handle,
                    "intervals": self.peer.intervals,
                }
                if self.peer
                else None
            ),
            "reasons": list(self.reasons),
        }


def parse_scale_text(entity: Entity) -> ScaleText | None:
    """``1:N`` with ``N >= 5``; smaller ratios on structural sheets are slopes (``1:2`` haunch)."""

    if entity.text is None:
        return None
    match = SCALE_TEXT_RE.match(entity.text.value)
    if match is None:
        return None
    denominator = float(match.group(1))
    if denominator < MIN_SCALE_DENOMINATOR:
        return None
    return ScaleText(raw=entity.text.raw, denominator=denominator, handle=entity.handle, bbox=entity.bbox)


@lru_cache(maxsize=1)
def _paper_sizes() -> tuple[tuple[str, float, float], ...]:
    sizes: list[tuple[str, float, float]] = []
    for base, long_side, short_side, denominator, steps in (
        ("A0", 1189.0, 841.0, 8, 8),
        ("A1", 841.0, 594.0, 4, 6),
        ("A2", 594.0, 420.0, 4, 10),
        ("A3", 420.0, 297.0, 2, 7),
    ):
        for step in range(steps + 1):
            name = base if step == 0 else f"{base}+{step}/{denominator}"
            sizes.append((name, long_side * (1.0 + step / denominator), short_side))
    sizes.append(("A4", 297.0, 210.0))
    return tuple(sizes)


def paper_match(frame_bbox: Box | None) -> PaperMatch | None:
    """ISO 216 / GB/T 14689 sheet size of the frame (lengthened sizes included)."""

    if frame_bbox is None:
        return None
    width, height = frame_bbox[2] - frame_bbox[0], frame_bbox[3] - frame_bbox[1]
    long_side, short_side = max(width, height), min(width, height)
    if short_side <= 0:
        return None
    for factor in _FRAME_FACTORS:
        for name, paper_long, paper_short in _paper_sizes():
            if abs(long_side - paper_long * factor) <= 0.005 * paper_long * factor and abs(
                short_side - paper_short * factor
            ) <= 0.005 * paper_short * factor:
                return PaperMatch(name, (paper_long, paper_short), factor, (long_side, short_side))
    return None


# --------------------------------------------------------------------------- dimension measurement


@dataclass(frozen=True, slots=True)
class _Ref:
    coord: float
    label: str
    group: str
    handles: tuple[str, ...]


class _Refs:
    __slots__ = ("_coords", "_refs")

    def __init__(self, refs: Iterable[_Ref]) -> None:
        self._refs = sorted(refs, key=lambda ref: ref.coord)
        self._coords = [ref.coord for ref in self._refs]

    def near(self, coord: float, tolerance: float) -> list[_Ref]:
        low = bisect.bisect_left(self._coords, coord - tolerance)
        high = bisect.bisect_right(self._coords, coord + tolerance)
        return self._refs[low:high]


class _Primitives:
    """Axis-parallel straight pieces and small stop marks of a set of entities."""

    __slots__ = ("marks", "marks_index", "natives", "parallel", "parallel_index", "texts")

    def __init__(self, entities: Sequence[Entity]) -> None:
        horizontal: list[tuple[float, float, float, str]] = []
        vertical: list[tuple[float, float, float, str]] = []
        marks: list[tuple[float, float, float, str]] = []
        self.texts: list[Entity] = []
        self.natives: list[Entity] = []
        heights = [
            entity.text.height
            for entity in entities
            if entity.text is not None and DIMENSION_VALUE_RE.match(entity.text.value)
        ]
        mark_cap = (max(heights) if heights else 0.0) * 0.8
        for entity in entities:
            if entity.kind == "dimension":
                self.natives.append(entity)
                continue
            if entity.text is not None:
                if DIMENSION_VALUE_RE.match(entity.text.value):
                    self.texts.append(entity)
                continue
            for (ax, ay), (bx, by) in entity.segments():
                dx, dy = bx - ax, by - ay
                length = math.hypot(dx, dy)
                if length <= 1e-9:
                    continue
                if abs(dy) <= 1e-6 * length:
                    horizontal.append((min(ax, bx), max(ax, bx), (ay + by) / 2.0, entity.handle))
                elif abs(dx) <= 1e-6 * length:
                    vertical.append((min(ay, by), max(ay, by), (ax + bx) / 2.0, entity.handle))
            if (
                not entity.nested
                and entity.kind in {"insert", "segment", "polyline", "hatch", "circle", "arc"}
                and max(entity.width, entity.height) <= mark_cap
            ):
                cx, cy = entity.center
                marks.append((cx, cy, max(entity.width, entity.height), entity.handle))
        cell = max(mark_cap * 8.0, 1.0)
        self.parallel = {"horizontal": horizontal, "vertical": vertical}
        self.parallel_index = {
            "horizontal": GridIndex([(u0, v, u1, v) for u0, u1, v, _ in horizontal], cell),
            "vertical": GridIndex([(v, u0, v, u1) for u0, u1, v, _ in vertical], cell),
        }
        self.marks = marks
        self.marks_index = GridIndex([(cx, cy, cx, cy) for cx, cy, _, _ in marks], cell)


def _text_frame(entity: Entity) -> tuple[str, int] | None:
    """Reading orientation and which side the dimension line is on (−1 below/left, +1 above/right)."""

    rotation = entity.text.rotation_deg % 360.0 if entity.text is not None else 0.0
    for angle, orientation, down in ((0.0, "horizontal", -1), (360.0, "horizontal", -1), (180.0, "horizontal", 1),
                                     (90.0, "vertical", 1), (270.0, "vertical", -1)):
        if abs(rotation - angle) <= 1.0:
            return orientation, down
    return None


def _measure(
    entities: Sequence[Entity],
    refs: dict[str, _Refs],
    *,
    ref_kind: str,
    same_group: bool,
) -> list[DimensionCheck]:
    prims = _Primitives(entities)
    checks: list[DimensionCheck] = []
    for entity in prims.texts:
        check = _measure_text(entity, prims, refs, ref_kind=ref_kind, same_group=same_group)
        if check is not None:
            checks.append(check)
    for entity in prims.natives:
        check = _measure_native(entity, refs, ref_kind=ref_kind, same_group=same_group)
        if check is not None:
            checks.append(check)
    return checks


def _measure_text(
    entity: Entity,
    prims: _Primitives,
    refs: dict[str, _Refs],
    *,
    ref_kind: str,
    same_group: bool,
) -> DimensionCheck | None:
    frame = _text_frame(entity)
    info = entity.text
    if frame is None or info is None or info.height <= 0:
        return None
    height = info.height
    orientation, down = frame
    x0, y0, x1, y1 = info.box
    if orientation == "horizontal":
        text_u, extent = info.center[0], x1 - x0
        base = y0 if down < 0 else y1
    else:
        text_u, extent = info.center[1], y1 - y0
        base = x1 if down > 0 else x0
    low, high = (base - 1.5 * height, base + 0.3 * height) if down < 0 else (base - 0.3 * height, base + 1.5 * height)
    perpendicular = "vertical" if orientation == "horizontal" else "horizontal"
    probe = (text_u, low, text_u, high) if orientation == "horizontal" else (low, text_u, high, text_u)
    pieces = prims.parallel[orientation]
    best: tuple[float, float, float, str] | None = None
    for index in prims.parallel_index[orientation].query(probe):
        u0, u1, v, handle = pieces[index]
        if low <= v <= high and u0 - 1e-6 <= text_u <= u1 + 1e-6:
            if best is None or abs(v - base) < abs(best[2] - base):
                best = (u0, u1, v, handle)
    if best is None:
        return None
    line_u0, line_u1, line_v, line_handle = best
    stops: list[tuple[float, str]] = []
    pad = 0.6 * height
    probe = (
        (line_u0 - pad, line_v - pad, line_u1 + pad, line_v + pad)
        if orientation == "horizontal"
        else (line_v - pad, line_u0 - pad, line_v + pad, line_u1 + pad)
    )
    for index in prims.marks_index.query(probe):
        cx, cy, size, handle = prims.marks[index]
        mark_u, mark_v = (cx, cy) if orientation == "horizontal" else (cy, cx)
        if (
            handle != line_handle
            and size <= 0.8 * height
            and abs(mark_v - line_v) <= 0.3 * height
            and line_u0 - 0.5 * height <= mark_u <= line_u1 + 0.5 * height
        ):
            stops.append((mark_u, handle))
    others = prims.parallel[perpendicular]
    for index in prims.parallel_index[perpendicular].query(probe):
        s0, s1, s_v, handle = others[index]
        if line_u0 - 1e-6 <= s_v <= line_u1 + 1e-6 and (abs(s0 - line_v) <= pad or abs(s1 - line_v) <= pad):
            stops.append((s_v, handle))
    before = [stop for stop in stops if stop[0] < text_u - 1e-6]
    after = [stop for stop in stops if stop[0] > text_u + 1e-6]
    if not before or not after:
        return None
    start = max(before, key=lambda stop: stop[0])
    end = min(after, key=lambda stop: stop[0])
    span = end[0] - start[0]
    if span <= 1e-9:
        return None
    value = float(info.value)
    centred = abs(text_u - (start[0] + end[0]) / 2.0) <= 0.5 * extent + height
    start_ref, end_ref, ref_handles = _ref_pair(refs[orientation], start[0], end[0], height, same_group)
    if not centred:
        status = "off_centre"
    elif start_ref is not None and end_ref is not None:
        status = "accepted"
    else:
        status = f"end_not_on_{ref_kind}"
    return DimensionCheck(
        text_handle=entity.handle,
        value_text=info.value,
        value=value,
        orientation=orientation,
        start=start[0],
        end=end[0],
        span=span,
        ratio=value / span,
        start_ref=start_ref,
        end_ref=end_ref,
        status=status,
        source="exploded",
        handles=tuple(dict.fromkeys((entity.handle, line_handle, start[1], end[1], *ref_handles))),
    )


def _measure_native(
    entity: Entity,
    refs: dict[str, _Refs],
    *,
    ref_kind: str,
    same_group: bool,
) -> DimensionCheck | None:
    info = entity.dimension
    if info is None or info.ext_point1 is None or info.ext_point2 is None:
        return None
    value_text = info.text.strip()
    if not DIMENSION_VALUE_RE.match(value_text):
        if info.measurement is None or info.measurement <= 0:
            return None
        value_text = f"{info.measurement:g}"
    (ax, ay), (bx, by) = info.ext_point1, info.ext_point2
    orientation = "horizontal" if abs(bx - ax) >= abs(by - ay) else "vertical"
    start, end = sorted((ax, bx) if orientation == "horizontal" else (ay, by))
    span = end - start
    if span <= 1e-9:
        return None
    height = 1.0
    value = float(value_text)
    start_ref, end_ref, ref_handles = _ref_pair(refs[orientation], start, end, height, same_group)
    status = "accepted" if start_ref is not None and end_ref is not None else f"end_not_on_{ref_kind}"
    return DimensionCheck(
        text_handle=entity.handle,
        value_text=value_text,
        value=value,
        orientation=orientation,
        start=start,
        end=end,
        span=span,
        ratio=value / span,
        start_ref=start_ref,
        end_ref=end_ref,
        status=status,
        source="native",
        handles=tuple(dict.fromkeys((entity.handle, *ref_handles))),
    )


def _ref_pair(
    refs: _Refs,
    start: float,
    end: float,
    height: float,
    same_group: bool,
) -> tuple[str | None, str | None, tuple[str, ...]]:
    tolerance = max(0.15 * height, 1e-3)
    near_start, near_end = refs.near(start, tolerance), refs.near(end, tolerance)
    if same_group:
        groups = {ref.group for ref in near_start} & {ref.group for ref in near_end}
        if not groups:
            return (near_start[0].label if near_start else None), None, ()
        group = min(groups)
        near_start = [ref for ref in near_start if ref.group == group]
        near_end = [ref for ref in near_end if ref.group == group]
    first = min(near_start, key=lambda ref: abs(ref.coord - start)) if near_start else None
    second = min(near_end, key=lambda ref: abs(ref.coord - end)) if near_end else None
    handles = (first.handles if first else ()) + (second.handles if second else ())
    return (first.label if first else None), (second.label if second else None), handles


def _axis_refs(axes: Sequence["Axis"]) -> dict[str, _Refs]:
    def ref(axis: "Axis") -> _Ref:
        label = axis.label if axis.label else f"{'x' if axis.orientation == 'vertical' else 'y'}={axis.coord:.2f}"
        return _Ref(axis.coord, label, "axes", axis.line_handles[:1] or axis.bubble_handles[:1])

    usable = [axis for axis in axes if "stub" not in axis.flags]
    return {
        "horizontal": _Refs(ref(axis) for axis in usable if axis.orientation == "vertical"),
        "vertical": _Refs(ref(axis) for axis in usable if axis.orientation == "horizontal"),
    }


def axis_dimension_checks(view: "SubView") -> tuple[DimensionCheck, ...]:
    """Every dimension of the view with two stops, judged against the view's axes."""

    return tuple(_measure(view.entities, _axis_refs(view.axes), ref_kind="axis", same_group=False))


def _mode_cluster(values: Sequence[float]) -> tuple[float | None, list[int], list[int]]:
    best: tuple[float, list[int]] | None = None
    for value in values:
        members = [index for index, other in enumerate(values) if abs(other - value) <= RATIO_TOLERANCE * value]
        if best is None or len(members) > len(best[1]) or (len(members) == len(best[1]) and value < best[0]):
            best = (value, members)
    if best is None:
        return None, [], []
    members = best[1]
    chosen = set(members)
    return (
        statistics.median(values[index] for index in members),
        members,
        [index for index in range(len(values)) if index not in chosen],
    )


def _agree(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and b > 0 and abs(a - b) <= RATIO_TOLERANCE * b


# --------------------------------------------------------------------------- plan-like views


@dataclass(frozen=True, slots=True, eq=False)
class _Peer:
    """A view whose own factor is proven by its scale text, kept as plain data (no sheet reference)."""

    drawing_id: str
    formal_number: str
    view_key: str
    scale_text_handle: str
    mm_per_unit: float
    labels: tuple[Mapping[str, float], Mapping[str, float]]


_PROJECT_PEERS: OrderedDict[Hashable, tuple[tuple[_Peer, ...], tuple[str, ...]]] = OrderedDict()


def unit_factor(view: "SubView", *, peers: Iterable["SubView"] = ()) -> UnitFactor:
    """``mm_per_unit`` of a plan-like view, or ``unit_unresolved`` with reasons.

    Without ``peers`` only the view's own evidence counts. A view with no ``1:N``
    text whose own on-axis dimensions are consistent may borrow the scale text of a
    peer whose OWN factor is proven by scale text and dimensions (a borrowed factor
    is never lent on), when the view's dimension mode agrees with the peer's factor
    and the uniquely labelled axis grids are congruent over at least
    ``MIN_DIMENSION_CHECKS`` intervals (``basis = axis_dimension_mode +
    peer_grid_scale_text``). The best peer wins: most congruent intervals, then the
    lowest formal drawing number, then view key and drawing id, so the order of
    ``peers`` never matters, but which peers are offered does. Readers should call
    :func:`project_unit_factor`, which always offers the whole project.
    """

    own = _own_unit_factor(view)
    if not _may_borrow(own):
        return own
    return _borrow(view, own, (_peer_of(peer) for peer in peers if peer is not view))


def project_unit_factor(port: "SheetSource", view: "SubView") -> UnitFactor:
    """The unit factor of ``view`` with every self-proven view behind ``port`` as a candidate peer.

    This is how readers get a factor: the result does not depend on which other
    views the caller holds. ``port`` must also provide ``drawing_ids()``. The peer
    index is plain data built once per project state (keyed by every sheet's
    ``cache_token``), at most ``PROJECT_INDEX_LIMIT`` states are kept, and
    ``clear_sheet_cache()`` drops them. Equal to ``unit_factor(view, peers=<every
    view of the project>)`` and to ``project_unit_factors(<every view>)``.
    """

    own = _own_unit_factor(view)
    if not _may_borrow(own):
        return own
    peers, unreadable = _project_peers(port)
    factor = _borrow(view, own, peers)
    if unreadable:
        factor = replace(factor, notes=(*factor.notes, *(f"peer_sheet_unreadable:{item}" for item in unreadable)))
    return factor


def project_unit_factors(views: Iterable["SubView"]) -> dict[tuple[str, str], UnitFactor]:
    """``unit_factor`` for many views keyed by ``(drawing_id, view_key)``, every given view a candidate peer.

    Given every view of the project this equals :func:`project_unit_factor` per view.
    """

    items = list(views)
    peers = [peer for peer in (_peer_of(view) for view in items) if peer is not None]
    factors: dict[tuple[str, str], UnitFactor] = {}
    for view in items:
        own = _own_unit_factor(view)
        factors[(view.sheet.drawing_id, view.key)] = _borrow(view, own, peers) if _may_borrow(own) else own
    return factors


def _may_borrow(own: UnitFactor) -> bool:
    return not own.proven and own.scale_text is None and _dimensions_ok(own)


def _peer_of(view: "SubView") -> _Peer | None:
    factor = _own_unit_factor(view)
    if not factor.proven or "title_scale_text" not in factor.basis or factor.scale_text is None:
        return None
    return _Peer(
        drawing_id=view.sheet.drawing_id,
        formal_number=view.sheet.formal_number,
        view_key=view.key,
        scale_text_handle=factor.scale_text.handle,
        mm_per_unit=factor.mm_per_unit,
        labels=(_unique_labels(view.axes, "vertical"), _unique_labels(view.axes, "horizontal")),
    )


def _formal_key(text: str) -> tuple[int, int, int]:
    match = _FORMAL_NUMBER_RE.match(text or "")
    return (0, int(match.group(1)), int(match.group(2))) if match else (1, 0, 0)


def _borrow(view: "SubView", own: UnitFactor, peers: Iterable[_Peer | None]) -> UnitFactor:
    labels = (_unique_labels(view.axes, "vertical"), _unique_labels(view.axes, "horizontal"))
    identity = (view.sheet.drawing_id, view.key)
    best: tuple[tuple[Any, ...], _Peer, tuple[int, float, tuple[str, ...]]] | None = None
    for peer in peers:
        if peer is None or (peer.drawing_id, peer.view_key) == identity:
            continue
        if not _agree(own.dimension_mode, peer.mm_per_unit):
            continue
        congruence = _label_congruence(labels, peer.labels)
        if congruence is None or congruence[0] < MIN_DIMENSION_CHECKS:
            continue
        rank = (-congruence[0], _formal_key(peer.formal_number), peer.view_key, peer.drawing_id)
        if best is None or rank < best[0]:
            best = (rank, peer, congruence)
    if best is None:
        return own
    _, peer, (intervals, worst, shared) = best
    evidence = PeerEvidence(
        drawing_id=peer.drawing_id,
        view_key=peer.view_key,
        scale_text_handle=peer.scale_text_handle,
        mm_per_unit=peer.mm_per_unit,
        intervals=intervals,
        max_interval_error=worst,
        shared_labels=shared,
        formal_number=peer.formal_number,
    )
    return replace(
        own,
        status=STATUS_PROVEN,
        mm_per_unit=peer.mm_per_unit,
        basis=("axis_dimension_mode", "peer_grid_scale_text"),
        reasons=(),
        peer=evidence,
    )


def _project_peers(port: "SheetSource") -> tuple[tuple[_Peer, ...], tuple[str, ...]]:
    from .subviews import split_subviews

    drawing_ids = tuple(port.drawing_ids())
    key = (
        READER_VERSION,
        tuple(sorted(layer_role_table().items())),
        tuple((drawing_id, port.cache_token(drawing_id)) for drawing_id in drawing_ids),
    )
    with _CACHE_LOCK:
        cached = _PROJECT_PEERS.get(key)
        if cached is not None:
            _PROJECT_PEERS.move_to_end(key)
            return cached
    peers: list[_Peer] = []
    unreadable: list[str] = []
    for drawing_id in drawing_ids:
        try:
            sheet = load_sheet(port, drawing_id)
        except SheetNotFound:
            unreadable.append(drawing_id)
            continue
        peers.extend(peer for peer in map(_peer_of, split_subviews(sheet)) if peer is not None)
    result = (tuple(peers), tuple(unreadable))
    with _CACHE_LOCK:
        _PROJECT_PEERS[key] = result
        _PROJECT_PEERS.move_to_end(key)
        while len(_PROJECT_PEERS) > PROJECT_INDEX_LIMIT:
            _PROJECT_PEERS.popitem(last=False)
    return result


@on_cache_clear
def _clear_project_peers() -> None:
    with _CACHE_LOCK:
        _PROJECT_PEERS.clear()


def _dimensions_ok(factor: UnitFactor) -> bool:
    accepted = len(factor.dimension_checks) + len(factor.dissenting_checks)
    count = len(factor.dimension_checks)
    return factor.dimension_mode is not None and count >= MIN_DIMENSION_CHECKS and count >= MODE_SHARE * accepted


def _cached(view: Any, key: str) -> UnitFactor | None:
    derived = getattr(view, "_derived", None)
    if derived is None:
        return None
    with _CACHE_LOCK:
        return derived.get(key)


def _remember(view: Any, key: str, factor: UnitFactor) -> UnitFactor:
    derived = getattr(view, "_derived", None)
    if derived is None:
        return factor
    with _CACHE_LOCK:
        return derived.setdefault(key, factor)


def _own_unit_factor(view: "SubView") -> UnitFactor:
    cached = _cached(view, "own_unit_factor")
    if cached is not None:
        return cached
    checks = axis_dimension_checks(view)
    accepted = [check for check in checks if check.accepted]
    rejected = tuple(check for check in checks if not check.accepted)
    mode, members, dissent = _mode_cluster([check.ratio for check in accepted])
    title = getattr(view, "title", None)
    scale = title.scale if title is not None else None
    sheet = getattr(view, "sheet", None)
    paper = paper_match(sheet.frame_bbox if sheet is not None else None)
    agreeing = tuple(accepted[index] for index in members)
    dissenting = tuple(accepted[index] for index in dissent)
    reasons: list[str] = []
    notes: list[str] = []
    if not accepted:
        reasons.append("no_axis_dimension_evidence")
    elif len(agreeing) < MIN_DIMENSION_CHECKS:
        reasons.append("too_few_axis_dimension_checks")
    elif len(agreeing) < MODE_SHARE * len(accepted):
        reasons.append("axis_dimensions_inconsistent")
    expected: float | None = None
    if scale is None:
        reasons.append("no_scale_text")
    elif paper is None:
        reasons.append("frame_not_standard_paper")
    else:
        expected = scale.denominator / paper.units_per_paper_mm
    status, mm_per_unit, basis = STATUS_UNRESOLVED, None, ()
    if not reasons and expected is not None:
        if _agree(mode, expected):
            status, mm_per_unit, basis = STATUS_PROVEN, expected, ("title_scale_text", "axis_dimension_mode")
        else:
            reasons.append("scale_text_disagrees_with_dimensions")
    factor = UnitFactor(
        status=status,
        mm_per_unit=mm_per_unit,
        basis=basis,
        reasons=tuple(reasons),
        scale_text=scale,
        paper=paper,
        dimension_mode=mode,
        dimension_checks=agreeing,
        dissenting_checks=dissenting,
        rejected_checks=rejected,
        notes=tuple(notes),
    )
    return _remember(view, "own_unit_factor", factor)


def grid_congruence(
    axes_a: Sequence["Axis"],
    axes_b: Sequence["Axis"],
    *,
    relative_tolerance: float = 0.002,
    absolute_tolerance: float = 0.05,
) -> tuple[int, float, tuple[str, ...]] | None:
    """Compare consecutive intervals between uniquely labelled axes of two grids.

    Returns ``(intervals, worst_error_units, shared_labels)``, or ``None`` when any
    shared interval differs or nothing is shared.
    """

    return _label_congruence(
        (_unique_labels(axes_a, "vertical"), _unique_labels(axes_a, "horizontal")),
        (_unique_labels(axes_b, "vertical"), _unique_labels(axes_b, "horizontal")),
        relative_tolerance=relative_tolerance,
        absolute_tolerance=absolute_tolerance,
    )


def _label_congruence(
    labels_a: Sequence[Mapping[str, float]],
    labels_b: Sequence[Mapping[str, float]],
    *,
    relative_tolerance: float = 0.002,
    absolute_tolerance: float = 0.05,
) -> tuple[int, float, tuple[str, ...]] | None:
    total, worst, labels = 0, 0.0, []
    for coords_a, coords_b in zip(labels_a, labels_b):
        shared = sorted(set(coords_a) & set(coords_b), key=lambda label: coords_a[label])
        for first, second in zip(shared, shared[1:]):
            delta_a = coords_a[second] - coords_a[first]
            delta_b = coords_b[second] - coords_b[first]
            error = abs(delta_a - delta_b)
            if error > max(absolute_tolerance, relative_tolerance * abs(delta_b)):
                return None
            total += 1
            worst = max(worst, error)
        labels.extend(shared)
    return (total, worst, tuple(labels)) if total else None


def _unique_labels(axes: Sequence["Axis"], orientation: str) -> dict[str, float]:
    seen: dict[str, list[float]] = {}
    for axis in axes:
        if axis.orientation == orientation and axis.label:
            seen.setdefault(axis.label, []).append(axis.coord)
    return {label: coords[0] for label, coords in seen.items() if len(coords) == 1}


# --------------------------------------------------------------------------- schedule section details


def detail_unit_factor(view: "SubView") -> UnitFactor:
    """Scale of section details: ``b×h`` text ÷ detail outline, every pair consistent.

    The second evidence is the mode of detail dimensions whose two stops lie on
    opposite edges of the same outline. Both must agree.
    """

    cached = _cached(view, "detail_unit_factor")
    if cached is not None:
        return cached
    outlines = _detail_outlines(view.entities)
    sections = [
        entity for entity in view.entities if entity.text is not None and SECTION_TEXT_RE.match(entity.text.value)
    ]
    section_checks = tuple(_section_check(text, outline) for text, outline in _pair_sections(outlines, sections))
    accepted = [check for check in section_checks if check.status == "accepted"]
    reasons: list[str] = []
    section_mode, members, dissent = _mode_cluster([check.ratio for check in accepted])
    if len(accepted) < MIN_DIMENSION_CHECKS:
        reasons.append("too_few_section_outline_pairs")
    elif dissent or len(accepted) < len(section_checks):
        reasons.append("section_text_inconsistent")
    refs = _outline_refs(outlines)
    checks = _measure(view.entities, refs, ref_kind="outline", same_group=True)
    dims = [check for check in checks if check.accepted]
    dim_mode, dim_members, dim_dissent = _mode_cluster([check.ratio for check in dims])
    if len(dim_members) < MIN_DIMENSION_CHECKS:
        reasons.append("too_few_detail_dimension_checks")
    elif len(dim_members) < MODE_SHARE * len(dims):
        reasons.append("detail_dimensions_inconsistent")
    status, mm_per_unit, basis = STATUS_UNRESOLVED, None, ()
    if not reasons:
        if _agree(dim_mode, section_mode):
            status, mm_per_unit = STATUS_PROVEN, section_mode
            basis = ("section_text_over_outline", "detail_dimension_mode")
        else:
            reasons.append("section_text_disagrees_with_detail_dimensions")
    factor = UnitFactor(
        status=status,
        mm_per_unit=mm_per_unit,
        basis=basis,
        reasons=tuple(reasons),
        scale_text=None,
        paper=None,
        dimension_mode=dim_mode,
        dimension_checks=tuple(dims[index] for index in dim_members),
        dissenting_checks=tuple(dims[index] for index in dim_dissent),
        rejected_checks=tuple(check for check in checks if not check.accepted),
        section_checks=section_checks,
    )
    return _remember(view, "detail_unit_factor", factor)


def _detail_outlines(entities: Sequence[Entity]) -> list[Entity]:
    rectangles: list[Entity] = []
    for entity in entities:
        if entity.kind != "polyline" or any(abs(bulge) > 1e-9 for bulge in entity.bulges):
            continue
        points = list(entity.points)
        if len(points) >= 2 and points[0] == points[-1]:
            points = points[:-1]
        elif not entity.closed:
            continue
        if len(points) != 4:
            continue
        edges = zip(points, points[1:] + points[:1])
        if all(abs(a[0] - b[0]) <= 1e-6 or abs(a[1] - b[1]) <= 1e-6 for a, b in edges) and min(
            entity.width, entity.height
        ) > 1e-6:
            rectangles.append(entity)
    preferred = [entity for entity in rectangles if entity.role == "column_detail"]
    return preferred or rectangles


def _pair_sections(outlines: Sequence[Entity], sections: Sequence[Entity]) -> list[tuple[Entity, Entity]]:
    if not outlines or not sections:
        return []
    candidates: dict[int, list[tuple[float, int]]] = {}
    for text_index, text in enumerate(sections):
        cx, cy = text.center
        for outline_index, outline in enumerate(outlines):
            x0, y0, x1, y1 = outline.bbox
            if x0 < cx < x1 and y0 < cy < y1:
                continue
            gap = box_gap(text.text.box if text.text else text.bbox, outline.bbox)
            if gap <= 2.0 * max(outline.width, outline.height):
                candidates.setdefault(text_index, []).append((gap, outline_index))
    nearest_outline = {index: min(items)[1] for index, items in candidates.items()}
    nearest_text: dict[int, tuple[float, int]] = {}
    for text_index, items in candidates.items():
        for gap, outline_index in items:
            current = nearest_text.get(outline_index)
            if current is None or gap < current[0]:
                nearest_text[outline_index] = (gap, text_index)
    return [
        (sections[text_index], outlines[outline_index])
        for text_index, outline_index in nearest_outline.items()
        if nearest_text.get(outline_index, (0.0, -1))[1] == text_index
    ]


def _section_check(text: Entity, outline: Entity) -> SectionCheck:
    match = SECTION_TEXT_RE.match(text.text.value)
    b, h = float(match.group(1)), float(match.group(2))
    width, height = outline.width, outline.height
    swapped = False
    ratio_b, ratio_h = b / width, h / height
    status = "accepted"
    if not _agree(ratio_b, ratio_h):
        if _agree(b / height, h / width):
            swapped, ratio_b = True, b / height
        else:
            status = "aspect_mismatch"
    return SectionCheck(
        text_handle=text.handle,
        outline_handle=outline.handle,
        value_text=text.text.value,
        b=b,
        h=h,
        width_units=width,
        height_units=height,
        ratio=ratio_b,
        swapped=swapped,
        status=status,
    )


def _outline_refs(outlines: Sequence[Entity]) -> dict[str, _Refs]:
    horizontal: list[_Ref] = []
    vertical: list[_Ref] = []
    for outline in outlines:
        x0, y0, x1, y1 = outline.bbox
        handle = outline.handle
        horizontal.extend(
            (_Ref(x0, f"{handle}:left", handle, (handle,)), _Ref(x1, f"{handle}:right", handle, (handle,)))
        )
        vertical.extend(
            (_Ref(y0, f"{handle}:bottom", handle, (handle,)), _Ref(y1, f"{handle}:top", handle, (handle,)))
        )
    return {"horizontal": _Refs(horizontal), "vertical": _Refs(vertical)}


__all__ = [
    "DimensionCheck",
    "MIN_DIMENSION_CHECKS",
    "MODE_SHARE",
    "PROJECT_INDEX_LIMIT",
    "PaperMatch",
    "PeerEvidence",
    "RATIO_TOLERANCE",
    "SCALE_TEXT_RE",
    "SECTION_TEXT_RE",
    "STATUS_PROVEN",
    "STATUS_UNRESOLVED",
    "ScaleText",
    "SectionCheck",
    "UnitFactor",
    "axis_dimension_checks",
    "detail_unit_factor",
    "grid_congruence",
    "paper_match",
    "parse_scale_text",
    "project_unit_factor",
    "project_unit_factors",
    "unit_factor",
]
