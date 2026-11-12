"""Post-pour strips (后浇带) on plans, by rule.

``read_post_pour_strips(view, *, unit) -> PostPourStripPlan``

1. Labels: texts naming a post-pour strip (``后浇带``, ``沉降后浇带``, ``后浇带做法参见…``) outside the
   view's note blocks; the end of the label's leader (lines from the text, joined end to end) is a
   point inside the band.
2. One end of the band, around the leader end:
   * a hatch whose box holds the leader end and is a band (short side ``MIN_WIDTH_MM`` to
     ``MAX_WIDTH_MM``, long side at least ``MIN_BAND_RATIO`` short sides): its long sides; else
   * the two parallel line pieces nearest the leader end on either side of it, both running past
     it, ``MIN_WIDTH_MM`` to ``MAX_WIDTH_MM`` apart and overlapping at least ``MIN_OVERLAP_WIDTHS``
     spacings (a strip drawn by its two edges, or by its two end marks with a break line).
   A linear dimension near the end whose measured span equals the spacing (within ``WIDTH_TOL``)
   corroborates the width (``width_basis = "dimension"``); otherwise the drawing alone gives it.
3. Ends of the same width and direction whose midlines coincide (within half a width) belong to one
   strip; the strip runs between their outer extents (``ends_paired``). A lone end keeps its own
   extent and is flagged ``single_end`` (the band is not extended by guess).
4. End marks are drawn across the slab edge: at each end the strip stops at the outermost slab
   edge (a beam, wall or slab-edge line crossing the band within that end's marks); an end with no
   such line keeps the mark's extent and is flagged ``end_not_on_slab_edge``.

Everything is in drawing units with mm only through a proven ``UnitFactor``; without one only the
labels are listed (status ``unit_unresolved``). Deterministic: no model, no network.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .entities import Entity, Point, box_gap
from .foundation_plan import _leader, _Line, _lines
from .scale import UnitFactor
from .slab_notes import note_clauses, owner_handle, to_plain
from .subviews import SubView

POST_POUR_STRIP_VERSION = "post_pour_strip/1"
STRIP_LABEL_RE = re.compile(r"(?P<kind>沉降|温度|施工|膨胀)?后浇带")
NOT_LABEL_RE = re.compile(r"^\s*\d+\s*[.、．]")
EDGE_SKIP_ROLES = frozenset({"frame", "title_underline", "table", "table_text", "dimension", "note", "elevation_mark"})
SLAB_EDGE_ROLES = frozenset({"beam", "wall", "slab_edge"})
MIN_WIDTH_MM = 300.0
MAX_WIDTH_MM = 3000.0
MIN_OVERLAP_WIDTHS = 1.5
MIN_BAND_RATIO = 3.0
WIDTH_TOL = 0.02
PARALLEL_TOL = 1e-3

STATUS_READ = "read"
STATUS_UNIT_UNRESOLVED = "unit_unresolved"
STATUS_NOTHING = "no_strip_labels"


@dataclass(frozen=True, slots=True)
class StripEnd:
    """One drawn end (or the hatched body) of a strip, in drawing units."""

    label_handle: str
    label_text: str
    leader_handles: tuple[str, ...]
    anchor: Point
    orientation: str  # "x" (runs along x) | "y" | "skew"
    direction: Point
    across: float
    low_across: float
    high_across: float
    along: tuple[float, float]
    width_mm: float
    width_basis: str
    width_handles: tuple[str, ...]
    edge_handles: tuple[str, ...]
    drawn_as: str  # "edge_lines" | "hatch"


@dataclass(frozen=True, slots=True)
class PostPourStrip:
    key: str
    kind: str | None
    ends: tuple[StripEnd, ...]
    orientation: str
    direction: Point
    across: float
    width_mm: float
    width_basis: str
    along: tuple[float, float]
    start: Point
    end: Point
    length_mm: float
    corners: tuple[Point, Point, Point, Point]
    extent_basis: str  # "ends_paired" | "hatched_body" | "single_end"
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StripLabel:
    handle: str
    text: str
    anchor: Point | None
    leader_handles: tuple[str, ...]
    status: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class PostPourStripPlan:
    drawing_id: str
    view_key: str
    mm_per_unit: float | None
    status: str
    strips: tuple[PostPourStrip, ...]
    labels: tuple[StripLabel, ...]

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


def read_post_pour_strips(view: SubView, *, unit: UnitFactor | None) -> PostPourStripPlan:
    drawing_id = view.sheet.drawing_id
    noted = {handle for clause in note_clauses(view) for handle in clause.handles}
    candidates = [
        entity for entity in view.texts()
        if entity.text is not None and STRIP_LABEL_RE.search(str(entity.text.value or ""))
        and owner_handle(entity) not in noted and entity.handle not in noted and not NOT_LABEL_RE.match(str(entity.text.value or ""))
    ]
    if not candidates:
        return PostPourStripPlan(drawing_id, view.key, unit.mm_per_unit if unit else None, STATUS_NOTHING, (), ())
    if unit is None or not unit.proven or not unit.mm_per_unit:
        labels = tuple(StripLabel(item.handle, str(item.text.value), None, (), "unit_unresolved") for item in candidates)
        return PostPourStripPlan(drawing_id, view.key, None, STATUS_UNIT_UNRESOLVED, (), labels)
    mpu = float(unit.mm_per_unit)
    lines = _lines(view, EDGE_SKIP_ROLES)
    hatches = [entity for entity in view.entities if entity.kind == "hatch" and entity.bbox is not None and not entity.nested]
    dimensions = _dimension_spans(view, mpu)
    ends: list[StripEnd] = []
    labels: list[StripLabel] = []
    for text in sorted(candidates, key=lambda item: item.handle):
        anchor, path = _leader(text, lines)
        if anchor is None:
            labels.append(StripLabel(text.handle, str(text.text.value), None, (), "unresolved", "leader_not_found"))
            continue
        end = _hatched_end(text, anchor, path, hatches, mpu) or _edge_end(text, anchor, path, lines, dimensions, mpu)
        if end is None:
            labels.append(StripLabel(text.handle, str(text.text.value), anchor, path, "unresolved", "band_edges_not_found"))
            continue
        labels.append(StripLabel(text.handle, str(text.text.value), anchor, path, "read"))
        ends.append(end)
    edges = [line for line in lines if line.entity.role in SLAB_EDGE_ROLES]
    strips = tuple(_strips(ends, mpu, edges))
    return PostPourStripPlan(drawing_id, view.key, mpu, STATUS_READ, strips, tuple(labels))


def _hatched_end(text: Entity, anchor: Point, path: tuple[str, ...], hatches: Sequence[Entity], mpu: float) -> StripEnd | None:
    for hatch in hatches:
        x1, y1, x2, y2 = hatch.bbox
        if not (x1 <= anchor[0] <= x2 and y1 <= anchor[1] <= y2):
            continue
        dx, dy = x2 - x1, y2 - y1
        short, long_ = min(dx, dy), max(dx, dy)
        if not (MIN_WIDTH_MM <= short * mpu <= MAX_WIDTH_MM and long_ >= MIN_BAND_RATIO * short):
            continue
        if dx >= dy:
            return StripEnd(text.handle, str(text.text.value), path, anchor, "x", (1.0, 0.0), (y1 + y2) / 2.0, y1, y2, (x1, x2),
                            round(dy * mpu, 1), "hatch", (hatch.handle,), (hatch.handle,), "hatch")
        return StripEnd(text.handle, str(text.text.value), path, anchor, "y", (0.0, 1.0), (x1 + x2) / 2.0, x1, x2, (y1, y2),
                        round(dx * mpu, 1), "hatch", (hatch.handle,), (hatch.handle,), "hatch")
    return None


def _edge_end(
    text: Entity, anchor: Point, path: tuple[str, ...], lines: Sequence[_Line], dimensions: Sequence[tuple[float, Any, str]], mpu: float,
) -> StripEnd | None:
    used = set(path)
    low_width, high_width = MIN_WIDTH_MM / mpu, MAX_WIDTH_MM / mpu
    sides: dict[tuple[float, float], list[tuple[float, float, float, float, str]]] = {}
    for line in lines:
        handle = owner_handle(line.entity)
        if handle in used:
            continue
        dx, dy = line.end[0] - line.start[0], line.end[1] - line.start[1]
        length = math.hypot(dx, dy)
        if length <= 0.0:
            continue
        ux, uy = dx / length, dy / length
        if ux < -PARALLEL_TOL or (abs(ux) <= PARALLEL_TOL and uy < 0.0):
            ux, uy = -ux, -uy
        nx, ny = -uy, ux
        offset = (line.start[0] - anchor[0]) * nx + (line.start[1] - anchor[1]) * ny
        if abs(offset) > high_width or abs(offset) < 1e-9:
            continue
        a = (line.start[0] - anchor[0]) * ux + (line.start[1] - anchor[1]) * uy
        b = (line.end[0] - anchor[0]) * ux + (line.end[1] - anchor[1]) * uy
        low, high = min(a, b), max(a, b)
        if not (low <= 0.0 <= high):
            continue
        key = (round(ux, 3), round(uy, 3))
        sides.setdefault(key, []).append((offset, low, high, length, handle))
    best = None
    for (ux, uy), pieces in sides.items():
        below = [item for item in pieces if item[0] < 0.0]
        above = [item for item in pieces if item[0] > 0.0]
        if not below or not above:
            continue
        lower = max(below, key=lambda item: item[0])
        upper = min(above, key=lambda item: item[0])
        spacing = upper[0] - lower[0]
        if not (low_width <= spacing <= high_width):
            continue
        overlap = min(lower[2], upper[2]) - max(lower[1], upper[1])
        if overlap < MIN_OVERLAP_WIDTHS * spacing:
            continue
        dimension = next((item for item in dimensions if abs(item[0] - spacing) <= WIDTH_TOL * spacing
                          and box_gap(item[1], (anchor[0] - 3 * spacing, anchor[1] - 3 * spacing,
                                                anchor[0] + 3 * spacing, anchor[1] + 3 * spacing)) <= 0.0), None)
        rank = (dimension is None, -overlap / spacing)
        if best is None or rank < best[0]:
            best = (rank, (ux, uy), lower, upper, spacing, dimension)
    if best is None:
        return None
    _, (ux, uy), lower, upper, spacing, dimension = best
    nx, ny = -uy, ux
    base_along = anchor[0] * ux + anchor[1] * uy
    base_across = anchor[0] * nx + anchor[1] * ny
    low_along = base_along + max(lower[1], upper[1])
    high_along = base_along + min(lower[2], upper[2])
    orientation = "x" if abs(uy) <= PARALLEL_TOL else "y" if abs(ux) <= PARALLEL_TOL else "skew"
    return StripEnd(
        label_handle=text.handle, label_text=str(text.text.value), leader_handles=path, anchor=anchor,
        orientation=orientation, direction=(ux, uy), across=base_across + (lower[0] + upper[0]) / 2.0,
        low_across=base_across + lower[0], high_across=base_across + upper[0], along=(low_along, high_along),
        width_mm=round(spacing * mpu, 1), width_basis="dimension" if dimension else "drawn_spacing",
        width_handles=(dimension[2],) if dimension else (), edge_handles=(lower[4], upper[4]), drawn_as="edge_lines",
    )


def _dimension_spans(view: SubView, mpu: float) -> list[tuple[float, Any, str]]:
    """Linear dimensions whose written value agrees with their measured span: ``(span, box, handle)``."""

    found = []
    for entity in view.entities:
        info = entity.dimension
        if info is None or info.ext_point1 is None or info.ext_point2 is None or entity.bbox is None:
            continue
        (ax, ay), (bx, by) = info.ext_point1, info.ext_point2
        span = max(abs(bx - ax), abs(by - ay))
        written = info.text.strip() if info.text else ""
        value = float(written) if re.fullmatch(r"\d+(?:\.\d+)?", written) else info.measurement
        if span <= 0.0 or not value or abs(float(value) - span * mpu) > WIDTH_TOL * span * mpu:
            continue
        found.append((span, entity.bbox, entity.handle))
    return found


def _crossings(edges: Sequence[_Line], direction: Point, across: float, window: tuple[float, float]) -> list[float]:
    """Along-coordinates where slab-edge lines cross the band's midline inside ``window``."""

    ux, uy = direction
    nx, ny = -uy, ux
    found = []
    for line in edges:
        a_across = line.start[0] * nx + line.start[1] * ny - across
        b_across = line.end[0] * nx + line.end[1] * ny - across
        if a_across * b_across > 0.0 or abs(a_across - b_across) <= 1e-9:
            continue
        a_along = line.start[0] * ux + line.start[1] * uy
        b_along = line.end[0] * ux + line.end[1] * uy
        t = a_across / (a_across - b_across)
        along = a_along + t * (b_along - a_along)
        if window[0] - 1e-9 <= along <= window[1] + 1e-9:
            found.append(along)
    return found


def _strips(ends: Sequence[StripEnd], mpu: float, edges: Sequence[_Line] = ()) -> list[PostPourStrip]:
    groups: list[list[StripEnd]] = []
    for end in sorted(ends, key=lambda item: (item.orientation, item.across, item.along[0])):
        for group in groups:
            first = group[0]
            if (first.direction == end.direction and abs(first.width_mm - end.width_mm) <= WIDTH_TOL * first.width_mm + 1.0
                    and abs(first.across - end.across) <= 0.5 * (first.high_across - first.low_across)):
                group.append(end)
                break
        else:
            groups.append([end])
    strips = []
    for group in groups:
        first = group[0]
        ux, uy = first.direction
        nx, ny = -uy, ux
        across = sum(item.across for item in group) / len(group)
        half = (first.high_across - first.low_across) / 2.0
        low_end = min(group, key=lambda item: item.along[0])
        high_end = max(group, key=lambda item: item.along[1])
        low, high = low_end.along[0], high_end.along[1]
        hatched = any(item.drawn_as == "hatch" for item in group)
        basis = "hatched_body" if hatched else "ends_paired" if len(group) >= 2 else "single_end"
        issues: tuple[str, ...] = ("single_end",) if basis == "single_end" else ()
        if not hatched and basis == "ends_paired":
            low_cross = _crossings(edges, first.direction, across, low_end.along)
            high_cross = _crossings(edges, first.direction, across, high_end.along)
            if low_cross:
                low = min(low_cross)
            if high_cross:
                high = max(high_cross)
            if not low_cross or not high_cross:
                issues += ("end_not_on_slab_edge",)
        if len({item.width_mm for item in group}) > 1:
            issues += ("end_widths_differ",)
        start = (low * ux + across * nx, low * uy + across * ny)
        stop = (high * ux + across * nx, high * uy + across * ny)
        corners = (
            (start[0] - half * nx, start[1] - half * ny), (stop[0] - half * nx, stop[1] - half * ny),
            (stop[0] + half * nx, stop[1] + half * ny), (start[0] + half * nx, start[1] + half * ny),
        )
        kinds = {match.group("kind") for item in group if (match := STRIP_LABEL_RE.search(item.label_text)) and match.group("kind")}
        strips.append(PostPourStrip(
            key="|".join(sorted(item.label_handle for item in group)), kind=next(iter(kinds)) if len(kinds) == 1 else None,
            ends=tuple(group), orientation=first.orientation, direction=first.direction, across=across,
            width_mm=first.width_mm, width_basis="dimension" if any(item.width_basis == "dimension" for item in group) else first.width_basis,
            along=(low, high), start=start, end=stop, length_mm=round((high - low) * mpu, 1), corners=corners,
            extent_basis=basis, issues=issues,
        ))
    return strips


__all__ = [
    "POST_POUR_STRIP_VERSION", "PostPourStrip", "PostPourStripPlan", "STRIP_LABEL_RE", "StripEnd", "StripLabel",
    "read_post_pour_strips",
]
