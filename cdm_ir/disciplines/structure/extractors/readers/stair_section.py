"""Stair sections (楼梯剖面 / 楼梯结构布置图), by rule.

``read_stair_section(view, *, frame_axes, details) -> StairSection``,
``read_flight_details(views) -> {mark: FlightDetail}``

A stair section is a vertical cut: x runs along the flights, y is height. The reader proves its
own scale and places it, then reads flights and landings.

1. Levels: level texts (``4.150``, ``-0.050``) each above a level symbol (lines of the elevation
   mark role under the text); the symbol's lowest point is the level. Two or more levels give the
   vertical scale (mm per unit = Δvalue / Δy, every level within ``LEVEL_TOL_MM`` of the fit).
2. Plan placement: the view's two labelled axes, looked up by label in ``frame_axes`` (label ->
   frame coordinate in mm along the section's x), give the horizontal scale and the map to the
   frame (mirrored when the labels run the other way). The section is ``proven`` when both scales
   agree within ``SCALE_TOL``; it is never scaled by title.
3. Flights: runs of stair-layer treads (horizontal pieces of one length, each next one starting
   where the previous ends, one riser higher, a change of riser height ends the run); a run of at
   least ``MIN_TREADS`` treads is a flight with treads + 1 risers. Its levels come from the
   vertical scale; a written ``r×n=H`` (risers, rotated) and ``t×m=L`` (treads) whose counts and
   totals agree verify it. An unverified run that verifies once its first or last drawn tread is
   taken as landing (joining another flight's or a level's height) is trimmed, with the issue
   kept. Its mark is the ``TB…`` text written on it, else the nearest one within reach
   (``mark_not_written_on_flight``), preferring marks whose detail has the flight's steps.
4. Landings: stair-layer horizontal segments longer than ``MIN_LANDING_TREADS`` treads at a
   flight end; the parallel line below within ``MAX_LANDING_THICKNESS_MM`` gives the thickness.
5. The stairs the section stands for are named in its title (``楼梯1、3结构布置图`` -> 1, 3).
6. Flight details (``read_flight_details``): another view of the sheet with flight marks and one
   written tread run and one riser run gives those marks' steps; a flight whose mark's detail
   has other steps keeps its drawn steps and the issue ``mark_detail_steps_differ``.
7. Flat ends: a flight's slab runs on flat past its first or last riser where the section's
   dimension chain has a piece starting at that riser and running away from the flight, at least
   half a tread and shorter than a landing (``MIN_LANDING_TREADS`` treads), its written length
   agreeing with the drawn one within ``FLAT_TEXT_TOL_MM``, within ``FLAT_DIM_REACH_MM`` above the
   end's level (``flat_low_mm`` / ``flat_high_mm``). The stair beam written by an end
   (``TL…`` within ``MARK_REACH_MM``) is kept as ``low_beam`` / ``high_beam``.
8. Landing details (``read_landing_details``): a view with ``TB…`` marks, no step runs and one
   written thickness (a vertical dimension number between ``MIN_LANDING_THICKNESS_MM`` and
   ``MAX_LANDING_THICKNESS_MM``) gives those marks' thickness. ``mark_landings`` names each landing
   by the nearest ``TB…`` mark within ``MARK_REACH_MM`` that no flight carries; the thickness
   written in that mark's detail wins over the drawn one (``landing_drawn_thickness_differs``).

Plan width of a flight and the side it lies on are not in a section; callers take the stair's
region from the plans and keep side and width unresolved unless written.
"""

from __future__ import annotations

import dataclasses
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .entities import Entity, Point
from .slab_notes import to_plain
from .subviews import SubView

STAIR_SECTION_VERSION = "stair_section/2"
LEVEL_TEXT_RE = re.compile(r"^\s*(?P<value>[-+]?\d{1,3}\.\d{3})\s*$")
RISER_TEXT_RE = re.compile(r"^\s*(?P<each>\d{2,3}(?:\.\d+)?)\s*[xX×*]\s*(?P<count>\d{1,2})\s*=\s*(?P<total>\d{3,5})\s*$")
FLIGHT_MARK_RE = re.compile(r"^\s*(?P<mark>A?T[B][-]?\d{1,2}[A-Za-z]?)\s*$")
BEAM_MARK_RE = re.compile(r"^\s*(?P<mark>A?TL[-]?\d{1,2}[A-Za-z]?)\s*$")
NUMBER_TEXT_RE = re.compile(r"^\s*(?P<value>\d{2,5})\s*$")
TITLE_STAIRS_RE = re.compile(r"楼梯\s*(?P<numbers>\d+(?:\s*[、,，和及~～-]\s*\d+)*)")
STAIR_ROLES = frozenset({"stair"})
MIN_TREADS = 3
MIN_TREAD_MM = 200.0
MAX_TREAD_MM = 400.0
MAX_RISER_MM = 220.0
MIN_LANDING_TREADS = 3.0
MAX_LANDING_THICKNESS_MM = 300.0
MIN_LANDING_THICKNESS_MM = 60.0
LEVEL_TOL_MM = 20.0
SCALE_TOL = 0.01
JOIN_TOL = 0.02
TREAD_TOL = 0.02
DETAIL_TREAD_TOL_MM = 2.0
DETAIL_RISER_TOL_MM = 0.5
FLAT_DIM_REACH_MM = 800.0
FLAT_TEXT_TOL_MM = 10.0
FLAT_JOIN_MM = 10.0
MARK_REACH_MM = 1500.0
THICKNESS_TOL_MM = 2.0


@dataclass(frozen=True, slots=True)
class LevelMark:
    value_m: float
    y: float
    text_handle: str
    symbol_handles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Flight:
    index: int
    mark: str | None
    mark_handle: str | None
    layer: str
    x_range: tuple[float, float]
    ascending: str  # "+x" | "-x"
    y_range: tuple[float, float]
    treads: int
    tread_mm: float
    risers: int
    riser_mm: float
    run_mm: float
    rise_mm: float
    bottom_m: float | None
    top_m: float | None
    frame_range_mm: tuple[float, float] | None
    written_risers: str | None
    written_treads: str | None
    verified: tuple[str, ...]
    handles: tuple[str, ...]
    issues: tuple[str, ...] = ()
    mark_basis: str | None = None  # label_on_flight | nearest_label_matching_detail | nearest_label
    detail: FlightDetail | None = None
    flat_low_mm: float | None = None
    flat_high_mm: float | None = None
    flat_handles: tuple[str, ...] = ()
    low_beam: str | None = None
    high_beam: str | None = None


@dataclass(frozen=True, slots=True)
class FlightDetail:
    """A flight type's steps as written in its own detail (梯板详图): ``treads`` × ``tread_mm`` and
    ``risers`` × ``riser_mm`` for every mark written in it."""

    marks: tuple[str, ...]
    view_key: str
    treads: int
    tread_mm: float
    risers: int
    riser_mm: float
    handles: tuple[str, ...]

    def matches(self, treads: int, tread_mm: float, risers: int, riser_mm: float) -> bool:
        return (treads, risers) == (self.treads, self.risers) and abs(tread_mm - self.tread_mm) <= DETAIL_TREAD_TOL_MM \
            and abs(riser_mm - self.riser_mm) <= DETAIL_RISER_TOL_MM


@dataclass(frozen=True, slots=True)
class LandingDetail:
    """A landing type's slab as written in its own detail (平台板详图): ``thickness_mm`` (and the
    written length when there is one) for every mark written in it."""

    marks: tuple[str, ...]
    view_key: str
    thickness_mm: float
    length_mm: float | None
    handles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Landing:
    index: int
    x_range: tuple[float, float]
    y: float
    level_m: float | None
    thickness_mm: float | None
    frame_range_mm: tuple[float, float] | None
    flights: tuple[int, ...]
    handles: tuple[str, ...]
    issues: tuple[str, ...] = ()
    mark: str | None = None
    mark_handle: str | None = None
    drawn_thickness_mm: float | None = None
    thickness_basis: str | None = None  # drawn | written_detail
    detail: LandingDetail | None = None


@dataclass(frozen=True, slots=True)
class StairSection:
    drawing_id: str
    view_key: str
    title: str
    stairs: tuple[str, ...]
    status: str  # proven | scale_conflict | unplaced | no_levels | no_flights
    mm_per_unit: float | None
    scale_basis: tuple[str, ...]
    axes: tuple[tuple[str, float, float], ...]
    frame_sign: int
    levels: tuple[LevelMark, ...]
    flights: tuple[Flight, ...]
    landings: tuple[Landing, ...]
    issues: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


def view_title(view: SubView) -> str:
    return view.title.text if view.title is not None else str(view.key)


def stairs_in_title(title: str) -> tuple[str, ...]:
    found: list[str] = []
    for match in TITLE_STAIRS_RE.finditer(title or ""):
        found.extend(re.findall(r"\d+", match.group("numbers")))
    return tuple(dict.fromkeys(found))


def read_flight_details(views: Sequence[SubView]) -> dict[str, FlightDetail]:
    """Flight-type details: a view that is no stair section, with one or more flight marks, one written
    tread run ``t×m=L`` and one written (rotated) riser run ``r×n=H``. A mark detailed twice with
    different steps is left out."""

    found: dict[str, FlightDetail] = {}
    conflicting: set[str] = set()
    for view in views:
        if stairs_in_title(view_title(view)):
            continue
        marks, treads, risers, handles = [], {}, {}, []
        for entity in view.texts():
            value = str(entity.text.value or "") if entity.text is not None else ""
            mark = FLIGHT_MARK_RE.match(value)
            steps = RISER_TEXT_RE.match(value)
            if mark is not None:
                marks.append(mark.group("mark"))
                handles.append(entity.handle)
            elif steps is not None:
                rotated = abs(abs(float(entity.text.rotation_deg or 0.0)) - 90.0) <= 1.0
                key = (int(steps.group("count")), float(steps.group("each")))
                (risers if rotated else treads).setdefault(key, entity.handle)
        if not marks or len(treads) != 1 or len(risers) != 1:
            continue
        (tread_count, tread), tread_handle = next(iter(treads.items()))
        (riser_count, riser), riser_handle = next(iter(risers.items()))
        detail = FlightDetail(tuple(dict.fromkeys(marks)), view.key, tread_count, tread, riser_count, riser,
                              tuple(handles) + (tread_handle, riser_handle))
        for mark in detail.marks:
            other = found.get(mark)
            if other is not None and not other.matches(detail.treads, detail.tread_mm, detail.risers, detail.riser_mm):
                conflicting.add(mark)
            found.setdefault(mark, detail)
    return {mark: detail for mark, detail in found.items() if mark not in conflicting}


def read_landing_details(views: Sequence[SubView]) -> dict[str, LandingDetail]:
    """Landing-slab details: a view that is no stair section, with ``TB…`` marks, no written step run
    and one written thickness (a vertical dimension number between ``MIN_LANDING_THICKNESS_MM`` and
    ``MAX_LANDING_THICKNESS_MM``); its one horizontal number of a landing's length or more is the
    written length. A mark detailed twice with different thickness is left out."""

    found: dict[str, LandingDetail] = {}
    conflicting: set[str] = set()
    for view in views:
        if stairs_in_title(view_title(view)):
            continue
        marks, handles, thickness, lengths = [], [], {}, {}
        steps = False
        for entity in view.texts():
            value = str(entity.text.value or "") if entity.text is not None else ""
            mark = FLIGHT_MARK_RE.match(value)
            number = NUMBER_TEXT_RE.match(value)
            if RISER_TEXT_RE.match(value):
                steps = True
            elif mark is not None:
                marks.append(mark.group("mark"))
                handles.append(entity.handle)
            elif number is not None:
                rotated = abs(abs(float(entity.text.rotation_deg or 0.0)) - 90.0) <= 1.0
                size = float(number.group("value"))
                if rotated and MIN_LANDING_THICKNESS_MM <= size <= MAX_LANDING_THICKNESS_MM:
                    thickness.setdefault(size, entity.handle)
                elif not rotated and size >= MIN_LANDING_TREADS * MIN_TREAD_MM:
                    lengths.setdefault(size, entity.handle)
        if steps or not marks or len(thickness) != 1:
            continue
        (size, size_handle), = thickness.items()
        length = next(iter(lengths.items())) if len(lengths) == 1 else None
        detail = LandingDetail(tuple(dict.fromkeys(marks)), view.key, size, length[0] if length else None,
                               tuple(handles) + (size_handle,) + ((length[1],) if length else ()))
        for mark in detail.marks:
            other = found.get(mark)
            if other is not None and abs(other.thickness_mm - detail.thickness_mm) > THICKNESS_TOL_MM:
                conflicting.add(mark)
            found.setdefault(mark, detail)
    return {mark: detail for mark, detail in found.items() if mark not in conflicting}


def mark_landings(section: StairSection, view: SubView, details: Mapping[str, LandingDetail] | None = None) -> StairSection:
    """``section`` with each landing named by the nearest ``TB…`` mark of ``view`` within
    ``MARK_REACH_MM`` of its top line that no flight of the section carries, and its thickness from
    that mark's landing detail when there is one (``thickness_basis = written_detail``; a drawn
    thickness that differs by more than ``THICKNESS_TOL_MM`` stays as ``drawn_thickness_mm`` with the
    issue ``landing_drawn_thickness_differs``). Unscaled sections come back unchanged."""

    if not section.landings or not section.mm_per_unit:
        return section
    mpu = section.mm_per_unit
    details = details or {}
    carried = {flight.mark for flight in section.flights if flight.mark}
    marks = []
    for entity in view.texts():
        match = FLIGHT_MARK_RE.match(str(entity.text.value or "")) if entity.text is not None else None
        if match is not None and match.group("mark") not in carried:
            marks.append((entity, match.group("mark")))
    landings = []
    for landing in section.landings:
        low, high = landing.x_range
        best = None
        for entity, mark in marks:
            cx, cy = (entity.bbox[0] + entity.bbox[2]) / 2.0, (entity.bbox[1] + entity.bbox[3]) / 2.0
            gap = math.hypot(max(low - cx, 0.0, cx - high), cy - landing.y) * mpu
            if gap <= MARK_REACH_MM and (best is None or (gap, entity.handle) < best[:2]):
                best = (gap, entity.handle, mark)
        if best is None:
            landings.append(landing)
            continue
        mark = best[2]
        detail = details.get(mark)
        issues = [issue for issue in landing.issues if detail is None or issue != "landing_thickness_not_drawn"]
        thickness, basis = landing.thickness_mm, landing.thickness_basis
        if detail is not None:
            if landing.drawn_thickness_mm is not None and abs(landing.drawn_thickness_mm - detail.thickness_mm) > THICKNESS_TOL_MM:
                issues.append("landing_drawn_thickness_differs")
            thickness, basis = detail.thickness_mm, "written_detail"
        landings.append(dataclasses.replace(landing, mark=mark, mark_handle=best[1], detail=detail, thickness_mm=thickness,
                                            thickness_basis=basis, issues=tuple(dict.fromkeys(issues))))
    return dataclasses.replace(section, landings=tuple(landings))


def read_stair_section(
    view: SubView, *, frame_axes: Mapping[str, float] | None = None, details: Mapping[str, FlightDetail] | None = None,
) -> StairSection:
    drawing_id = view.sheet.drawing_id
    title = view_title(view)
    stairs = stairs_in_title(title)
    texts = [entity for entity in view.texts() if entity.text is not None]
    levels = _levels(view, texts)
    issues: list[str] = []
    mpu_y, level_fit = _vertical_scale(levels)
    axes = _axes(view, frame_axes or {})
    mpu_x, sign = _horizontal_scale(axes)
    basis = []
    if mpu_y is not None:
        basis.append("level_marks")
    if mpu_x is not None:
        basis.append("axes")
    if mpu_y is None and mpu_x is None:
        return StairSection(drawing_id, view.key, title, stairs, "no_levels", None, (), tuple(axes), 1, tuple(levels), (), (), ("no_scale",))
    if mpu_y is not None and mpu_x is not None and abs(mpu_x - mpu_y) > SCALE_TOL * mpu_y:
        issues.append(f"scale_conflict:levels_{mpu_y:.2f}_axes_{mpu_x:.2f}")
        status = "scale_conflict"
    elif mpu_x is None:
        status = "unplaced"
        issues.append("axes_not_in_frame")
    else:
        status = "proven" if mpu_y is not None else "unplaced"
    mpu = mpu_y if mpu_y is not None else mpu_x

    def level_at(y: float) -> float | None:
        if level_fit is None:
            return None
        y0, v0 = level_fit
        return round(v0 + (y - y0) * mpu / 1000.0, 4)

    def frame_x(x: float) -> float | None:
        if mpu_x is None or not axes:
            return None
        label, x_view, x_frame = axes[0]
        return round(x_frame + sign * (x - x_view) * mpu, 1)

    segments = _stair_segments(view)
    flights = _flights(segments, texts, mpu, level_at, frame_x, [mark.value_m for mark in levels], details)
    flights = _flat_ends(view, flights, texts, mpu)
    flights = _end_beams(flights, texts, mpu)
    landings = _landings(view, segments, flights, mpu, level_at, frame_x)
    if not flights:
        issues.append("no_flights")
    return StairSection(
        drawing_id=drawing_id, view_key=view.key, title=title, stairs=stairs,
        status=status if flights else "no_flights", mm_per_unit=round(mpu, 4), scale_basis=tuple(basis), axes=tuple(axes),
        frame_sign=sign, levels=tuple(levels), flights=tuple(flights), landings=tuple(landings), issues=tuple(issues),
    )


def _levels(view: SubView, texts: Sequence[Entity]) -> list[LevelMark]:
    symbols = [entity for entity in view.entities if entity.role == "elevation_mark" and entity.kind != "text"]
    found = []
    for text in texts:
        match = LEVEL_TEXT_RE.match(str(text.text.value or ""))
        if match is None or abs(float(text.text.rotation_deg or 0.0)) > 1.0:
            continue
        height = max(float(text.text.height or 0.0), 1e-6)
        x1, y1, x2, _ = text.bbox
        near = [entity for entity in symbols
                if entity.bbox[3] <= y1 + 0.5 * height and entity.bbox[1] >= y1 - 3.0 * height
                and entity.bbox[2] >= x1 - 3.0 * height and entity.bbox[0] <= x2 + 3.0 * height]
        if not near:
            continue
        near = _connected(near, symbols, 0.05 * height)
        tip = min(point[1] for entity in near for point in (entity.points or ((entity.bbox[0], entity.bbox[1]),)))
        found.append(LevelMark(float(match.group("value")), tip, text.handle, tuple(entity.handle for entity in near)))
    by_value: dict[float, LevelMark] = {}
    for mark in found:
        by_value.setdefault(mark.value_m, mark)
    return sorted(by_value.values(), key=lambda item: item.y)


def _connected(seed: Sequence[Entity], pool: Sequence[Entity], tol: float) -> list[Entity]:
    """``seed`` and every piece of ``pool`` joined to it end to end (one level symbol)."""

    found = {entity.handle: entity for entity in seed}
    changed = True
    while changed:
        changed = False
        ends = [point for entity in found.values() for point in entity.points]
        for entity in pool:
            if entity.handle in found or not entity.points:
                continue
            if any(math.dist(point, other) <= tol for point in entity.points for other in ends):
                found[entity.handle] = entity
                changed = True
    return list(found.values())


def _vertical_scale(levels: Sequence[LevelMark]) -> tuple[float | None, tuple[float, float] | None]:
    if len(levels) < 2:
        return None, None
    first, last = levels[0], levels[-1]
    if abs(last.y - first.y) <= 1e-9:
        return None, None
    mpu = (last.value_m - first.value_m) * 1000.0 / (last.y - first.y)
    if mpu <= 0:
        return None, None
    for mark in levels:
        predicted = first.value_m + (mark.y - first.y) * mpu / 1000.0
        if abs(predicted - mark.value_m) * 1000.0 > LEVEL_TOL_MM:
            return None, None
    return mpu, (first.y, first.value_m)


def _axes(view: SubView, frame_axes: Mapping[str, float]) -> list[tuple[str, float, float]]:
    found = []
    for axis in view.axes or ():
        if getattr(axis, "orientation", None) != "vertical":
            continue
        label = str(axis.label)
        if label in frame_axes:
            found.append((label, float(axis.coord), float(frame_axes[label])))
    return sorted(found, key=lambda item: item[1])


def _horizontal_scale(axes: Sequence[tuple[str, float, float]]) -> tuple[float | None, int]:
    if len(axes) < 2:
        return None, 1
    (_, x1, f1), (_, x2, f2) = axes[0], axes[-1]
    if abs(x2 - x1) <= 1e-9 or abs(f2 - f1) <= 1e-9:
        return None, 1
    ratio = (f2 - f1) / (x2 - x1)
    return abs(ratio), 1 if ratio > 0 else -1


@dataclass(frozen=True, slots=True)
class _Seg:
    handle: str
    layer: str
    a: Point
    b: Point

    @property
    def kind(self) -> str:
        if abs(self.a[1] - self.b[1]) <= 1e-6:
            return "h"
        if abs(self.a[0] - self.b[0]) <= 1e-6:
            return "v"
        return "d"

    @property
    def length(self) -> float:
        return math.dist(self.a, self.b)


def _stair_segments(view: SubView) -> list[_Seg]:
    found = []
    for entity in view.entities:
        if entity.role not in STAIR_ROLES or entity.kind == "text":
            continue
        for a, b in entity.segments():
            if math.dist(a, b) > 1e-9:
                found.append(_Seg(entity.owner_handle or entity.handle, entity.layer, a, b))
    return found


def _tread_runs(segments: Sequence[_Seg], mpu: float) -> list[tuple[str, list[_Seg]]]:
    """Runs of treads: each next tread starts where the previous one ends, one riser higher."""

    horizontal = [segment for segment in segments if segment.kind == "h"]
    if not horizontal:
        return []
    lengths: dict[float, int] = {}
    for segment in horizontal:
        key = round(segment.length, 2)
        lengths[key] = lengths.get(key, 0) + 1
    runs: list[tuple[str, list[_Seg]]] = []
    max_rise = MAX_RISER_MM / mpu
    for tread, count in sorted(lengths.items(), key=lambda item: -item[1]):
        if count < MIN_TREADS or tread * mpu < MIN_TREAD_MM or tread * mpu > MAX_TREAD_MM:
            continue
        treads = {}
        for segment in horizontal:
            if abs(segment.length - tread) <= TREAD_TOL * tread:
                low, high = sorted((segment.a[0], segment.b[0]))
                treads.setdefault((round(low / JOIN_TOL), round(high / JOIN_TOL), round(segment.a[1] / JOIN_TOL)), (low, high, segment.a[1], segment))
        items = sorted(treads.values(), key=lambda item: item[2])
        for direction in ("+x", "-x"):
            successor: dict[int, int] = {}
            predecessor: dict[int, int] = {}
            for index, (low, high, y, _) in enumerate(items):
                best = None
                for other, (o_low, o_high, o_y, _) in enumerate(items):
                    rise = o_y - y
                    if rise <= 1e-9 or rise > max_rise:
                        continue
                    joined = abs(o_low - high) <= JOIN_TOL if direction == "+x" else abs(o_high - low) <= JOIN_TOL
                    if joined and (best is None or rise < best[0]):
                        best = (rise, other)
                if best is not None and best[1] not in predecessor:
                    successor[index] = best[1]
                    predecessor[best[1]] = index
            for start in range(len(items)):
                if start in predecessor or start not in successor:
                    continue
                chain = [start]
                while chain[-1] in successor:
                    chain.append(successor[chain[-1]])
                rises = [items[b][2] - items[a][2] for a, b in zip(chain, chain[1:])]
                split = [chain[0]]
                for (a, b), rise in zip(zip(chain, chain[1:]), rises):
                    if abs(rise - rises[0]) > TREAD_TOL * rises[0] and len(split) >= MIN_TREADS:
                        runs.append((direction, [items[i][3] for i in split]))
                        split = [b]
                        continue
                    split.append(b)
                if len(split) >= MIN_TREADS:
                    runs.append((direction, [items[i][3] for i in split]))
    return runs


def _flights(
    segments: Sequence[_Seg], texts: Sequence[Entity], mpu: float, level_at: Any, frame_x: Any, level_values: Sequence[float] = (),
    details: Mapping[str, FlightDetail] | None = None,
) -> list[Flight]:
    written = [(entity, RISER_TEXT_RE.match(str(entity.text.value or ""))) for entity in texts]
    written = [(entity, match) for entity, match in written if match is not None]
    marks = [(entity, FLIGHT_MARK_RE.match(str(entity.text.value or ""))) for entity in texts]
    marks = [(entity, match.group("mark")) for entity, match in marks if match is not None]
    details = details or {}
    runs = _tread_runs(segments, mpu)
    found = [_flight(direction, steps, written, marks, details, mpu, level_at, frame_x) for direction, steps in runs]
    ends = [value for flight in found if "risers_written" in flight.verified for value in (flight.bottom_m, flight.top_m)]
    ends += list(level_values)
    changed = True
    while changed:
        changed = False
        for index, ((direction, steps), flight) in enumerate(zip(runs, found)):
            if "risers_written" in flight.verified or len(steps) <= MIN_TREADS:
                continue
            options = []
            for trimmed, side in ((steps[1:], "first"), (steps[:-1], "last")):
                candidate = _flight(direction, trimmed, written, marks, details, mpu, level_at, frame_x)
                joined = sum(any(value is not None and abs(value - end) * 1000.0 <= LEVEL_TOL_MM for end in ends)
                             for value in (candidate.bottom_m, candidate.top_m))
                if "risers_written" in candidate.verified and joined:
                    options.append((joined, side, candidate))
            options.sort(key=lambda item: -item[0])
            if options and (len(options) == 1 or options[0][0] > options[1][0]):
                joined, side, candidate = options[0]
                found[index] = _with_issues(candidate, (f"{side}_drawn_tread_on_landing_dropped",))
                ends += [candidate.bottom_m, candidate.top_m]
                changed = True
    found.sort(key=lambda item: (item.y_range[0], item.x_range[0]))
    return [_reindex(flight, index + 1) for index, flight in enumerate(found)]


def _with_issues(flight: Flight, issues: tuple[str, ...]) -> Flight:
    values = {name: getattr(flight, name) for name in Flight.__slots__}
    values["issues"] = tuple(dict.fromkeys(flight.issues + issues))
    return Flight(**values)


def _flight(
    ascending: str, steps: Sequence[_Seg], written: Sequence[tuple[Entity, Any]], marks: Sequence[tuple[Entity, str]],
    details: Mapping[str, FlightDetail], mpu: float, level_at: Any, frame_x: Any,
) -> Flight:
    tread = sum(piece.length for piece in steps) / len(steps)
    ys = [piece.a[1] for piece in steps]
    rise_each = (ys[-1] - ys[0]) / (len(steps) - 1)
    first_x = sorted((steps[0].a[0], steps[0].b[0]))
    last_x = sorted((steps[-1].a[0], steps[-1].b[0]))
    low_x, high_x = (first_x[0], last_x[1]) if ascending == "+x" else (last_x[0], first_x[1])
    low_y, high_y = ys[0] - rise_each, ys[-1] + rise_each
    tread_count = len(steps)
    riser_count = len(steps) + 1
    rise_mm = (high_y - low_y) * mpu
    riser_mm = rise_mm / riser_count
    run_mm = tread_count * tread * mpu
    verified, written_r, written_t = [], None, None
    for entity, match in written:
        each, count, total = float(match.group("each")), int(match.group("count")), float(match.group("total"))
        rotated = abs(abs(float(entity.text.rotation_deg or 0.0)) - 90.0) <= 1.0
        if rotated and count == riser_count and abs(total - rise_mm) <= LEVEL_TOL_MM and _overlap(entity.bbox[1], entity.bbox[3], low_y, high_y):
            verified.append("risers_written")
            written_r = written_r or f"{entity.text.value}@{entity.handle}"
        if not rotated and count == tread_count and abs(total - run_mm) <= LEVEL_TOL_MM and abs(each - tread * mpu) <= 2.0 \
                and _overlap(entity.bbox[0], entity.bbox[2], low_x, high_x):
            verified.append("treads_written")
            written_t = written_t or f"{entity.text.value}@{entity.handle}"
    issues = [] if "risers_written" in verified else ["risers_not_matched_to_text"]
    shape = (tread_count, round(tread * mpu, 1), riser_count, round(riser_mm, 2))
    mark, mark_basis = _flight_mark(marks, details, (low_x, low_y, high_x, high_y), shape)
    detail = details.get(mark[1]) if mark else None
    if mark_basis is not None and mark_basis != "label_on_flight":
        issues.append("mark_not_written_on_flight")
    if detail is not None and not detail.matches(*shape):
        issues.append("mark_detail_steps_differ")
    start, end = (low_x, high_x) if ascending == "+x" else (high_x, low_x)
    frame = (frame_x(start), frame_x(end)) if frame_x(start) is not None else None
    return Flight(
        index=0, mark=mark[1] if mark else None, mark_handle=mark[0].handle if mark else None,
        layer=sorted({piece.layer for piece in steps})[0], x_range=(start, end), ascending=ascending, y_range=(low_y, high_y),
        treads=tread_count, tread_mm=shape[1], risers=riser_count, riser_mm=shape[3],
        run_mm=round(run_mm, 1), rise_mm=round(rise_mm, 1), bottom_m=level_at(low_y), top_m=level_at(high_y),
        frame_range_mm=frame, written_risers=written_r, written_treads=written_t, verified=tuple(sorted(set(verified))),
        handles=tuple(sorted({piece.handle for piece in steps})), issues=tuple(issues), mark_basis=mark_basis, detail=detail,
    )


def _reindex(flight: Flight, index: int) -> Flight:
    values = {name: getattr(flight, name) for name in Flight.__slots__}
    values["index"] = index
    return Flight(**values)


def _dimension_spans(view: SubView, texts: Sequence[Entity]) -> list[tuple[float, float, float, float, tuple[str, ...]]]:
    """Horizontal dimensions of the view as ``(x_low, x_high, y, written value, handles)``: dimension
    entities by their measurement, exploded ones (a dimension-role line) by the one plain number
    written over the line (within four text heights above it, overlapping it along x)."""

    numbers = []
    for entity in texts:
        match = NUMBER_TEXT_RE.match(str(entity.text.value or ""))
        if match is not None and abs(float(entity.text.rotation_deg or 0.0)) <= 1.0:
            numbers.append((entity, float(match.group("value")), max(float(entity.text.height or 0.0), 1e-6)))
    found = []
    for entity in view.entities:
        info = entity.dimension
        if entity.kind == "dimension" and info is not None and info.ext_point1 and info.ext_point2 and info.measurement:
            (x1, _), (x2, _) = info.ext_point1, info.ext_point2
            if abs(x2 - x1) > 1e-9 and info.def_point:
                found.append((min(x1, x2), max(x1, x2), float(info.def_point[1]), float(info.measurement), (entity.handle,)))
            continue
        if entity.role != "dimension" or entity.kind == "text":
            continue
        for a, b in entity.segments():
            if abs(a[1] - b[1]) > 1e-6 or abs(a[0] - b[0]) <= 1e-9:
                continue
            low, high = sorted((a[0], b[0]))
            over = [(text, value) for text, value, height in numbers
                    if text.bbox[2] > low and text.bbox[0] < high and 0.0 <= text.bbox[1] - a[1] <= 4.0 * height]
            if len(over) == 1:
                found.append((low, high, a[1], over[0][1], (entity.owner_handle or entity.handle, over[0][0].handle)))
    return found


def _flat_ends(view: SubView, flights: Sequence[Flight], texts: Sequence[Entity], mpu: float) -> list[Flight]:
    spans = _dimension_spans(view, texts) if flights else []
    out = []
    for flight in flights:
        direction = 1.0 if flight.x_range[1] >= flight.x_range[0] else -1.0
        flats, handles = {}, []
        for end, x, y, away in (("low", flight.x_range[0], flight.y_range[0], -direction),
                                ("high", flight.x_range[1], flight.y_range[1], direction)):
            found = set()
            for low, high, y_dim, value, span_handles in spans:
                near, far = (low, high) if away > 0 else (high, low)
                length = abs(far - near) * mpu
                if 0.0 <= (y_dim - y) * mpu <= FLAT_DIM_REACH_MM and abs(near - x) * mpu <= FLAT_JOIN_MM \
                        and 0.5 * flight.tread_mm <= length < MIN_LANDING_TREADS * flight.tread_mm \
                        and abs(value - length) <= FLAT_TEXT_TOL_MM:
                    found.add((value, span_handles))
            if len({value for value, _ in found}) == 1:
                value, span_handles = sorted(found)[0]
                flats[end] = value
                handles.extend(span_handles)
        if flats:
            flight = dataclasses.replace(flight, flat_low_mm=flats.get("low"), flat_high_mm=flats.get("high"),
                                         flat_handles=tuple(dict.fromkeys(handles)))
        out.append(flight)
    return out


def _end_beams(flights: Sequence[Flight], texts: Sequence[Entity], mpu: float) -> list[Flight]:
    """The stair beam (``TL…``) written nearest each end of a flight, within ``MARK_REACH_MM``."""

    beams = [(entity, match.group("mark")) for entity in texts
             for match in (BEAM_MARK_RE.match(str(entity.text.value or "")),) if match is not None]
    out = []
    for flight in flights:
        named = {}
        for end, x, y in (("low", flight.x_range[0], flight.y_range[0]), ("high", flight.x_range[1], flight.y_range[1])):
            near = [(math.dist(((entity.bbox[0] + entity.bbox[2]) / 2.0, (entity.bbox[1] + entity.bbox[3]) / 2.0), (x, y)) * mpu,
                     entity.handle, mark) for entity, mark in beams]
            near = [item for item in near if item[0] <= MARK_REACH_MM]
            named[end] = min(near)[2] if near else None
        out.append(dataclasses.replace(flight, low_beam=named["low"], high_beam=named["high"]) if any(named.values()) else flight)
    return out


def _flight_mark(
    marks: Sequence[tuple[Entity, str]], details: Mapping[str, FlightDetail], box: tuple[float, float, float, float],
    shape: tuple[int, float, int, float],
) -> tuple[tuple[Entity, str] | None, str | None]:
    """The mark written on the flight (its text inside the flight's box), else the nearest one within a
    quarter of the box's long side, preferring marks whose detail has the flight's steps."""

    def fits(mark: str) -> bool:
        detail = details.get(mark)
        return detail is not None and detail.matches(*shape)

    middle = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
    scored = []
    for entity, mark in marks:
        cx, cy = (entity.bbox[0] + entity.bbox[2]) / 2.0, (entity.bbox[1] + entity.bbox[3]) / 2.0
        gap = math.hypot(max(box[0] - cx, 0.0, cx - box[2]), max(box[1] - cy, 0.0, cy - box[3]))
        scored.append((gap, not fits(mark), math.dist((cx, cy), middle), entity.handle, entity, mark))
    on = [item for item in scored if item[0] <= 0.0]
    if on:
        best = min(on, key=lambda item: item[1:4])
        return (best[4], best[5]), "label_on_flight"
    near = [item for item in scored if item[0] <= 0.25 * max(box[2] - box[0], box[3] - box[1])]
    if not near:
        return None, None
    best = min(near, key=lambda item: (item[1], item[0], item[3]))
    return (best[4], best[5]), "nearest_label_matching_detail" if not best[1] else "nearest_label"


def _overlap(a1: float, a2: float, b1: float, b2: float) -> bool:
    return min(a2, b2) - max(a1, b1) > 0.0


def _landings(view: SubView, segments: Sequence[_Seg], flights: Sequence[Flight], mpu: float, level_at: Any, frame_x: Any) -> list[Landing]:
    if not flights:
        return []
    tread = sorted(flight.tread_mm for flight in flights)[len(flights) // 2] / mpu
    tops = [segment for segment in segments if segment.kind == "h" and segment.length >= MIN_LANDING_TREADS * tread]
    found = []
    seen: set[tuple[int, int, int]] = set()
    for top in sorted(tops, key=lambda item: (item.a[1], min(item.a[0], item.b[0]))):
        low, high = sorted((top.a[0], top.b[0]))
        y = top.a[1]
        touching = tuple(flight.index for flight in flights
                         if any(abs(y - level) <= 0.05 for level in flight.y_range)
                         and any(min(abs(x - low), abs(x - high)) <= 0.6 * tread for x in flight.x_range))
        if not touching:
            continue
        key = (round(low * 10), round(high * 10), round(y * 10))
        if key in seen:
            continue
        seen.add(key)
        below = [segment for segment in segments if segment.kind == "h" and segment is not top
                 and MIN_LANDING_THICKNESS_MM / mpu <= y - segment.a[1] <= MAX_LANDING_THICKNESS_MM / mpu
                 and min(max(segment.a[0], segment.b[0]), high) - max(min(segment.a[0], segment.b[0]), low) >= 0.6 * (high - low)]
        thickness = round((y - max(below, key=lambda item: item.a[1]).a[1]) * mpu, 1) if below else None
        issues = () if thickness is not None else ("landing_thickness_not_drawn",)
        frame = (frame_x(low), frame_x(high)) if frame_x(low) is not None else None
        found.append(Landing(len(found) + 1, (low, high), y, level_at(y), thickness, frame, touching,
                             (top.handle,) + ((max(below, key=lambda item: item.a[1]).handle,) if below else ()), issues,
                             drawn_thickness_mm=thickness, thickness_basis="drawn" if thickness is not None else None))
    return found


STAIR_LABEL_RE = re.compile(r"^\s*楼梯\s*(?P<number>\d+)\s*$")


@dataclass(frozen=True, slots=True)
class StairRegion:
    """A stairwell on a plan: the label ``楼梯N`` inside two crossing diagonals (drawing units)."""

    number: str
    label_handle: str
    box: tuple[float, float, float, float]
    diagonal_handles: tuple[str, str]


def read_stair_regions(view: SubView) -> tuple[StairRegion, ...]:
    """Stairwells marked by their label inside a crossed box (the plan convention for an opening)."""

    labels = [(entity, STAIR_LABEL_RE.match(str(entity.text.value or ""))) for entity in view.texts() if entity.text is not None]
    labels = [(entity, match.group("number")) for entity, match in labels if match is not None]
    if not labels:
        return ()
    diagonals = []
    for entity in view.entities:
        if entity.kind == "text" or entity.role in ("axis", "axis_annotation", "dimension", "frame"):
            continue
        for a, b in entity.segments():
            if abs(a[0] - b[0]) > 1e-6 and abs(a[1] - b[1]) > 1e-6:
                diagonals.append((entity.owner_handle or entity.handle, a, b))
    found = []
    for label, number in labels:
        cx, cy = (label.bbox[0] + label.bbox[2]) / 2.0, (label.bbox[1] + label.bbox[3]) / 2.0
        best = None
        for i, (h1, a1, b1) in enumerate(diagonals):
            box1 = (min(a1[0], b1[0]), min(a1[1], b1[1]), max(a1[0], b1[0]), max(a1[1], b1[1]))
            if not (box1[0] <= cx <= box1[2] and box1[1] <= cy <= box1[3]):
                continue
            slope1 = (b1[1] - a1[1]) / (b1[0] - a1[0])
            for h2, a2, b2 in diagonals[i + 1:]:
                slope2 = (b2[1] - a2[1]) / (b2[0] - a2[0])
                if slope1 * slope2 >= 0.0 or not _segments_cross(a1, b1, a2, b2):
                    continue
                box = (min(box1[0], a2[0], b2[0]), min(box1[1], a2[1], b2[1]), max(box1[2], a2[0], b2[0]), max(box1[3], a2[1], b2[1]))
                if not (box[0] <= cx <= box[2] and box[1] <= cy <= box[3]):
                    continue
                area = (box[2] - box[0]) * (box[3] - box[1])
                if best is None or area < best[0]:
                    best = (area, box, (h1, h2))
        if best is not None:
            found.append(StairRegion(number, label.handle, best[1], best[2]))
    return tuple(found)


def _segments_cross(a1: Point, b1: Point, a2: Point, b2: Point) -> bool:
    def side(p: Point, q: Point, r: Point) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    return side(a1, b1, a2) * side(a1, b1, b2) < 0.0 and side(a2, b2, a1) * side(a2, b2, b1) < 0.0


__all__ = [
    "Flight", "FlightDetail", "Landing", "LandingDetail", "LevelMark", "STAIR_SECTION_VERSION", "StairRegion", "StairSection",
    "mark_landings", "read_flight_details", "read_landing_details", "read_stair_regions", "read_stair_section", "stairs_in_title",
    "view_title",
]
