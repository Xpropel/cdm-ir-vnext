"""Slab panels (板区格) cut from beam, wall and column line work of one slab-plan view.

``slab_faces(view, *, field=None, unit=None, peers=()) -> SlabFaces``

1. Boundary segments are the straight pieces of BEAM, BEAM-DASH, WALL and COLU line work
   (layer roles ``beam``, ``beam_hidden``, ``wall``, ``column``) inside the view's axis
   grid grown by one bay.
2. Coordinates are snapped into a rectilinear grid (values less than 6 mm apart, chained,
   share a grid line, so line ends that meet stay joined under noise below 3 mm); a
   segment blocks the grid edges it covers; 4-connected cells form faces.
3. A face touching the range border is exterior; a face inside a column outline is a
   column. The face's equivalent width (area / long side for a nearly rectangular face,
   else 2 x area / perimeter) decides the rest: below 600 mm a beam or wall strip; 600–700
   mm (650 ± 50) a panel classified ``unresolved`` (``near_strip_width``: it may be a wide
   beam); above 700 mm a panel. There is no minimum area.
4. Each panel is classified from drawn cues only:
   void cues — a HOLE outline covering at least 90 % of it (``hole_symbol``), STAIR or HOLE
   fold lines crossing it (``stair_lines`` / ``hole_symbol``), a ``楼梯N`` text
   (``stair_label``), a shaft text such as ``电梯井`` (``shaft_label``), an ``h=0`` text
   (``h_zero``); slab cues — a bottom bar crossing it by more than 200 mm
   (``bottom_bar_crossing``), a top bar likewise (``top_bar_crossing``), an ``h=N`` text
   (``local_h_text``). Void cues only → ``void``; a bottom bar or ``h=N`` text without void
   cues → ``slab``; a top bar alone → ``unresolved`` (``top_bar_only``: top bars over a beam
   reach into whatever lies beside it); none → ``unresolved`` (``no_cues``); void cues
   together with a bottom bar or an ``h=N`` text → ``unresolved`` (``conflicting_cues``). A
   void cue with only top bars crossing is ``void``, and the crossing stays listed in
   ``cues``. A panel touched by a short oblique boundary piece (below 650 mm, which is
   ignored as a boundary) is ``unresolved`` (``oblique_piece``).
5. Thickness is the panel's own ``h=N`` (``local_text``) or the sheet default
   (``sheet_note_default``); top elevation is the sheet default unless a located
   exception applies (``sheet_note_exception``). Exceptions whose scope is not on the
   plan stay ``pending``; nothing is guessed. An ``unresolved`` panel gets no sheet value:
   ``basis = "missing"``, ``reason = "classification_unresolved"``, and the value it would
   have had is kept in ``candidate`` / ``candidates``.

Panel keys (``SlabPanel.key``) are ``g:{x-}-{x+}/{y-}-{y+}#{n}`` (axis labels) or, in a view
whose axes are not labelled both ways, ``u:{x-}-{x+}/{y-}-{y+}#{n}`` (axis-line ordinals):
the axes bracketing the panel and its 1-based reading-order ordinal within that bay (see
``panel_keys``). They contain no coordinates, so origin shifts and float noise do not change
them; they are stable within a version but renumber when a cell of the bay appears or
disappears. ``match_panels`` places two readings (versions) in one axis frame and pairs
their panels by face overlap within the same bay — use it, not key equality, to carry
panel facts from one version to the next.

The outline is a rectilinear polygon in DWG world coordinates derived from the line
work (``geometry.basis = "beam_line_face_decomposition"``), not a drawn entity. Views
with oblique (650 mm or longer) or curved boundary lines, without a proven unit factor
(reason ``unit_unresolved``), without axes, or whose bars mostly fall outside the faces
(broken layer conventions) degrade to ``status = "field_only"`` with reasons and no panels.
Deterministic only.
"""

from __future__ import annotations

import math
import re
from array import array
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any

from .entities import Box, Entity, GridIndex, Point, box_union, boxes_intersect
from .scale import UnitFactor, unit_factor
from .slab_notes import (
    BASIS_SHEET_DEFAULT,
    BASIS_SHEET_EXCEPTION,
    BINDING_AXIS_LOCATED,
    BINDING_AXIS_UNLOCATED,
    BINDING_LABELS_FOUND,
    BINDING_UNLOCATED,
    LOOP_TOL_UNITS,
    QUANTITY_THICKNESS,
    QUANTITY_TOP_ELEVATION,
    FrozenMap,
    SlabField,
    SlabNoteException,
    SlabNoteValue,
    line_loops,
    owner_handle,
    point_in_polygon,
    polygon_area,
    read_slab_notes,
    to_plain,
)
from .subviews import SubView

GEOMETRY_BASIS = "beam_line_face_decomposition"
STATUS_PANELS = "panels"
STATUS_FIELD_ONLY = "field_only"

CLASS_SLAB = "slab"
CLASS_VOID = "void"
CLASS_UNRESOLVED = "unresolved"

FACE_EXTERIOR = "exterior"
FACE_STRIP = "beam_or_wall"
FACE_COLUMN = "column"
FACE_PANEL = "panel"

BOUNDARY_ROLES = frozenset({"beam", "beam_hidden", "wall", "column"})
BOTTOM_BAR_ROLE = "slab_bottom_bar"
TOP_BAR_ROLE = "slab_top_bar"

SNAP_MM = 6.0
STRIP_WIDTH_MM = 650.0
STRIP_BAND_MM = 50.0
NEAR_RECT_SHARE = 0.9
BAR_PENETRATION_MM = 200.0
COLUMN_TOL_MM = 10.0
AXIS_SCOPE_TOL_MM = 500.0
OBLIQUE_MIN_MM = 6.0
OBLIQUE_PIECE_MAX_MM = STRIP_WIDTH_MM
HOLE_COVER_FULL = 0.9
HOLE_COVER_PARTIAL = 0.1
CROSSING_SHARE = 0.5
BAR_OUTSIDE_LIMIT = 0.5
KEY_INSET_MM = 150.0
KEY_ROW_TOL_MM = 100.0
KEY_AXIS_MERGE_MM = 50.0
MATCH_TOL_MM = 25.0
MATCH_MIN_IOU = 0.5
MATCH_LIST_SHARE = 0.05

VOID_CUES = frozenset({"hole_symbol", "stair_lines", "stair_label", "shaft_label", "h_zero"})
STRONG_VOID_CUES = frozenset({"hole_symbol", "stair_lines", "h_zero"})
SLAB_CUES = frozenset({"bottom_bar_crossing", "top_bar_crossing", "local_h_text"})
STRONG_SLAB_CUES = frozenset({"bottom_bar_crossing", "local_h_text"})
VOID_REASON_OF = MappingProxyType({
    "hole_symbol": "hole_symbol",
    "stair_lines": "stair",
    "stair_label": "stair",
    "shaft_label": "shaft_label",
    "h_zero": "h_zero",
})

H_TEXT_RE = re.compile(r"^[hH]\s*=\s*(\d{1,4})\s*(?:mm)?$")
STAIR_LABEL_RE = re.compile(r"^楼梯(?:间)?\s*[0-9A-Za-z]{0,3}$")
SHAFT_LABEL_RE = re.compile(r"^(?:电梯井道?|风井|管井|排风井|排烟井|送风井|烟道|采光井|设备井)\s*[0-9A-Za-z]{0,3}$")

# --------------------------------------------------------------------------- records


@dataclass(frozen=True, slots=True)
class CueEvidence:
    """One cue found on a panel. ``detail`` is e.g. ``coverage=0.98`` or the label text."""

    cue: str
    handles: tuple[str, ...]
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class PanelClassification:
    """``value``: ``slab`` | ``void`` | ``unresolved``. ``void_reasons`` uses the design
    vocabulary (``hole_symbol``, ``stair``, ``shaft_label``, ``h_zero``); ``reason`` is set
    for ``unresolved``: ``no_cues`` | ``conflicting_cues`` | ``top_bar_only`` |
    ``near_strip_width`` | ``oblique_piece``."""

    value: str
    cues: tuple[str, ...]
    void_reasons: tuple[str, ...]
    reason: str | None
    evidence: tuple[CueEvidence, ...]

    @property
    def cue_handles(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(handle for item in self.evidence for handle in item.handles))


@dataclass(frozen=True, slots=True)
class PanelGeometry:
    """World-coordinate outline derived from line work. ``outline`` is the outer ring
    (counter-clockwise, rectilinear, not closed); ``holes`` are inner rings (columns or
    strips standing inside the panel). ``size_mm`` is the bbox size; ``equivalent_width_mm``
    is 2 × area / perimeter (the design's measure). It is not the width the 650 ± 50 mm
    strip band tests: that is area / long side when the face fills at least 90 % of its bbox
    (else 2 × area / perimeter), reported as ``width=…mm`` in the ``near_strip_width`` cue.
    mm/m² values are None unless the unit factor is proven."""

    bbox: Box
    outline: tuple[Point, ...]
    holes: tuple[tuple[Point, ...], ...]
    is_rect: bool
    area_units: float
    area_m2: float | None
    size_mm: tuple[float, float] | None
    equivalent_width_mm: float | None
    boundary_handles: tuple[str, ...]
    basis: str = GEOMETRY_BASIS


@dataclass(frozen=True, slots=True)
class GridBay:
    """Labelled axes bracketing the panel bbox, ``(low side, high side)`` per direction
    (``None`` past the outermost axis): the last axis at or before the panel's low edge
    moved inward by the key inset, and the first at or after its high edge moved inward
    (the rule of ``panel_keys``)."""

    x: tuple[str | None, str | None]
    y: tuple[str | None, str | None]


@dataclass(frozen=True, slots=True)
class GridOrigin:
    """Reference for ``SlabPanel.grid_relative_mm``: the lowest vertical and horizontal axes
    — of the labelled axes in a direction with at least two, else of all its axis lines.
    ``labelled`` is true when both directions are labelled (keys of scheme ``g``).

    ``x_axes`` / ``y_axes`` list that direction's axes in ascending order as ``(label,
    position)``, the position in mm from the origin (rounded to 1 mm): the labelled axes, or
    in an unlabelled direction every distinct line (lines within 50 mm count once) with label
    None. ``match_panels`` places two readings in one frame with them. Empty when the view
    has no proven unit factor (it then has no panels either)."""

    x_label: str | None
    y_label: str | None
    x: float
    y: float
    labelled: bool
    x_axes: tuple[tuple[str | None, float], ...] = ()
    y_axes: tuple[tuple[str | None, float], ...] = ()


@dataclass(frozen=True, slots=True)
class PendingException:
    """A note clause that may concern this panel but was not applied.

    ``reason``: ``scope_unlocated`` (room not marked on this plan), ``axis_range_unlocated``,
    ``not_structural_elevation`` (e.g. 建筑找坡标高), ``partial_overlap`` (the panel straddles
    the axis range), ``unparsed_clauses_present``. ``note`` is a Chinese one-liner.
    """

    raw: str
    reason: str
    handles: tuple[str, ...]
    note: str


@dataclass(frozen=True, slots=True)
class PanelValue:
    """Thickness (mm) or top elevation (m) of a panel with its provenance.

    ``basis``: ``local_text`` | ``sheet_note_default`` | ``sheet_note_exception`` |
    ``conflict`` (``candidates`` lists the disagreeing sources) | ``missing`` (``reason``) |
    ``not_applicable`` (void panels). ``provenance`` is the short form the design asks for:
    ``local_text`` | ``sheet_default`` | ``sheet_exception`` | None. ``low``/``high`` carry a
    range (sloped roof); ``value`` is None for a range.

    On an ``unresolved`` panel a sheet value is withheld: ``basis = "missing"``,
    ``reason = "classification_unresolved"``, ``candidate`` is the value the panel would
    have had, and ``candidates`` lists it as ``(value, basis, handles)`` (``value`` None for
    a range). ``flags`` carries note flags such as ``implausible_thickness``.
    """

    quantity: str
    value: float | None
    low: float | None
    high: float | None
    raw: str | None
    handles: tuple[str, ...]
    basis: str
    provenance: str | None
    elevation_kind: str | None = None
    pending: tuple[PendingException, ...] = ()
    candidates: tuple[tuple[float | None, str, tuple[str, ...]], ...] = ()
    reason: str | None = None
    candidate: "PanelValue | None" = None
    flags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LocalText:
    """A text inside a panel: ``kind`` ``h_text`` | ``stair_label`` | ``shaft_label`` |
    ``room_label``; ``number`` is the ``h=`` value."""

    kind: str
    raw: str
    value: str
    handle: str
    bbox: Box
    number: float | None = None


@dataclass(frozen=True, slots=True)
class SlabPanel:
    """One panel (板区格).

    ``key`` (unique and stable within one reading of the view; with drawing_id and view_key a
    ``slab_panel`` id and display label within a version) is ``g:{x-}-{x+}/{y-}-{y+}#{n}``, or
    ``u:…`` with axis-line ordinals in a view without labelled axes — see ``panel_keys`` for
    the exact rule, its stability guarantee and why it is not a cross-version identity
    (``match_panels`` is). ``grid_relative_mm`` is the bbox relative to this reading's
    ``grid_origin`` in mm (rounded to 1 mm): data for ``match_panels``, which first places
    two readings in one frame; not part of the key. ``mark`` is always None here: the
    panel's identity comes from the sheet default (``identity_basis``)."""

    index: int
    key: str
    drawing_id: str
    view_key: str
    classification: PanelClassification
    geometry: PanelGeometry
    grid_bay: GridBay | None
    grid_relative_mm: tuple[float, float, float, float] | None
    thickness: PanelValue
    top_elevation: PanelValue
    local_texts: tuple[LocalText, ...]
    handles: tuple[str, ...]
    confidence_class: str
    identity: str = "slab_panel"
    identity_basis: str = "sheet_default"
    mark: str | None = None


@dataclass(frozen=True, slots=True)
class SlabFaces:
    """All panels of a view, or why there are none (``status = "field_only"``, ``reasons``).

    ``counts``: panels by class; ``faces``: every face by kind (exterior, beam_or_wall,
    column, panel); ``boundary``: boundary segments used, by layer role;
    ``unattached_h_texts``: ``h=`` texts that fell outside every panel. ``locator``
    answers point and segment queries against the faces (used by ``bind_rebar``; left out
    of ``to_dict``). Mapping fields are read-only ``dict`` subclasses: the record pickles,
    deep-copies and goes through ``dataclasses.asdict``.
    """

    drawing_id: str
    formal_number: str
    view_key: str
    status: str
    reasons: tuple[str, ...]
    warnings: tuple[str, ...]
    field: SlabField
    unit: UnitFactor
    range_bbox: Box | None
    grid_origin: GridOrigin | None
    panels: tuple[SlabPanel, ...]
    counts: Mapping[str, int]
    faces: Mapping[str, int]
    boundary: Mapping[str, int]
    unattached_h_texts: tuple[LocalText, ...]
    locator: "FaceLocator | None" = field(default=None, repr=False, compare=False, metadata={"plain": False})

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)

    def panel(self, key: str) -> SlabPanel | None:
        for panel in self.panels:
            if panel.key == key:
                return panel
        return None

    def panel_at(self, point: Point) -> SlabPanel | None:
        if self.locator is None:
            return None
        index = self.locator.panel_at(point)
        return self.panels[index] if index is not None else None


@dataclass(frozen=True, slots=True)
class MatchFrame:
    """The common frame ``match_panels`` compared two readings in (one object on every result).

    ``old_scheme`` / ``new_scheme``: ``g`` (axes labelled both ways) or ``u`` (axis-line
    ordinals); ``old_origin`` / ``new_origin``: the labels ``(x, y)`` of each reading's origin
    axes (None for an unlabelled line). All four are None for plain panel lists.

    ``status``:
    - ``aligned``: in each direction the new reading was placed on the old one at ``anchor``
      — in a labelled direction the lowest axis label of the old reading that both readings
      have once (the old origin's own label whenever the new reading has it), in an
      unlabelled one the lowest line (None), its lines at the same spacings as the old
      reading's within the tolerance. ``shift_mm`` is the anchor's grid-relative position in
      the new reading minus that in the old one, taken off the new panels before comparing
      (``(0.0, 0.0)`` when the origins agree).
    - ``unchecked``: panels passed as plain lists, whose frames cannot be checked; they are
      compared as given.
    - ``mismatch``: the frames cannot be aligned: nothing is paired and no overlaps are
      listed; ``reason`` is
      ``scheme_differs`` (``g`` against ``u``, or a direction labelled in one reading only),
      ``no_common_axis`` (a labelled direction without a usable shared label),
      ``axis_spacing_differs`` (unlabelled lines not at the same spacings: an added or
      removed line moves the origin or renumbers the ordinals) or ``no_grid``.
    """

    status: str
    reason: str | None = None
    old_scheme: str | None = None
    new_scheme: str | None = None
    old_origin: tuple[str | None, str | None] | None = None
    new_origin: tuple[str | None, str | None] | None = None
    anchor: tuple[str | None, str | None] | None = None
    shift_mm: tuple[float, float] = (0.0, 0.0)


@dataclass(frozen=True, slots=True)
class PanelMatch:
    """How a panel of one reading corresponds to a panel of another (``match_panels``).

    ``status``: ``same`` / ``rekeyed`` (paired; every bbox edge within the tolerance, as many
    holes, faces differing by at most tolerance × mean perimeter; key kept / changed),
    ``reshaped`` (paired, the geometry changed by more: carry the identity, re-read the
    facts from the new panel), ``removed`` (no partner in the new reading), ``added`` (no
    partner in the old one).

    For a pair: ``iou`` is the faces' intersection over union, ``old_share`` / ``new_share``
    the intersection as a share of the old / new face, ``edge_offsets_mm`` the bbox edges
    new − old (left, bottom, right, top) in the common frame and ``offset_mm`` the largest
    of them in absolute value. ``overlaps`` lists the other reading's panels covering at
    least 5 % of this panel as ``(key, share of this panel)``, largest first: new panels for
    an old panel (every status but ``added``), old panels for an ``added`` one — it shows
    what a removed panel was split into or an added panel was merged from.

    ``reason`` says why a ``removed`` / ``added`` panel has no partner: ``no_geometry`` (no
    grid-relative face), ``no_counterpart`` (no panel of the other reading overlaps it by
    IoU > 0.5), ``other_bay`` (one does, but between other axes: its ``grid_bay`` differs)
    or ``frame_mismatch`` (the readings' frames cannot be aligned, see ``frame.reason``).
    ``frame`` is the ``MatchFrame`` of the comparison.
    """

    old_key: str | None
    new_key: str | None
    status: str
    offset_mm: float | None = None
    iou: float | None = None
    old_share: float | None = None
    new_share: float | None = None
    edge_offsets_mm: tuple[float, float, float, float] | None = None
    overlaps: tuple[tuple[str, float], ...] = ()
    reason: str | None = None
    frame: MatchFrame | None = None


# --------------------------------------------------------------------------- helpers


@dataclass(frozen=True, slots=True)
class _Seg:
    vertical: bool
    coord: float
    low: float
    high: float
    handle: str
    role: str


def main_segment(entity: Entity) -> tuple[Point, Point] | None:
    """Longest straight piece of a LINE or polyline (the bar itself, not its hooks or legs)."""

    pieces = entity.segments()
    if not pieces:
        return None
    return max(pieces, key=lambda piece: math.hypot(piece[1][0] - piece[0][0], piece[1][1] - piece[0][1]))


def _row_crossings(polygon: Sequence[Point], y: float) -> list[float]:
    found: list[float] = []
    count = len(polygon)
    for index in range(count):
        x0, y0 = polygon[index]
        x1, y1 = polygon[(index + 1) % count]
        if (y0 > y) != (y1 > y):
            found.append(x0 + (y - y0) * (x1 - x0) / (y1 - y0))
    found.sort()
    return found


def _snap(values: Iterable[float], tol: float) -> tuple[list[float], list[float]]:
    """Cluster sorted values, a new cluster after a gap wider than ``tol`` (values closer
    than ``tol`` always share a cluster, so noise below ``tol / 2`` cannot split
    coincident line ends); returns (reps, lows)."""

    reps: list[float] = []
    lows: list[float] = []
    group: list[float] = []
    for value in sorted(values):
        if group and value - group[-1] > tol:
            reps.append(sum(group) / len(group))
            lows.append(group[0])
            group = []
        group.append(value)
    if group:
        reps.append(sum(group) / len(group))
        lows.append(group[0])
    return reps, lows


def _cluster(lows: Sequence[float], value: float) -> int:
    return max(bisect_right(lows, value + 1e-9) - 1, 0)


# --------------------------------------------------------------------------- face grid


class FaceLocator:
    """Point and segment queries against the face grid of one view (world coordinates)."""

    __slots__ = ("xs", "ys", "nx", "ny", "labels", "panel_of_face", "kind_of_face")

    def __init__(self, xs, ys, labels, panel_of_face, kind_of_face) -> None:
        self.xs = xs
        self.ys = ys
        self.nx = len(xs) - 1
        self.ny = len(ys) - 1
        self.labels = labels
        self.panel_of_face = panel_of_face
        self.kind_of_face = kind_of_face

    def face_at(self, point: Point) -> int | None:
        x, y = point
        if not (self.xs[0] <= x <= self.xs[-1] and self.ys[0] <= y <= self.ys[-1]):
            return None
        i = min(max(bisect_right(self.xs, x) - 1, 0), self.nx - 1)
        j = min(max(bisect_right(self.ys, y) - 1, 0), self.ny - 1)
        return self.labels[i * self.ny + j]

    def panel_at(self, point: Point) -> int | None:
        face = self.face_at(point)
        if face is None:
            return None
        index = self.panel_of_face[face]
        return index if index >= 0 else None

    def kind_at(self, point: Point) -> str | None:
        face = self.face_at(point)
        return None if face is None else self.kind_of_face[face]

    def face_lengths(self, start: Point, end: Point, step: float = 0.25) -> dict[int, float]:
        """Length of the segment inside each face it passes through (faces outside the grid omitted)."""

        (x0, y0), (x1, y1) = start, end
        found: dict[int, float] = {}
        if abs(y1 - y0) <= 1e-9 * max(abs(x1 - x0), 1.0) and abs(x1 - x0) > 0:
            a, b = sorted((x0, x1))
            if not (self.ys[0] <= y0 <= self.ys[-1]):
                return found
            j = min(max(bisect_right(self.ys, y0) - 1, 0), self.ny - 1)
            i0 = max(bisect_right(self.xs, a) - 1, 0)
            i1 = min(bisect_right(self.xs, b) - 1, self.nx - 1)
            for i in range(i0, i1 + 1):
                overlap = min(b, self.xs[i + 1]) - max(a, self.xs[i])
                if overlap > 0:
                    face = self.labels[i * self.ny + j]
                    found[face] = found.get(face, 0.0) + overlap
            return found
        if abs(x1 - x0) <= 1e-9 * max(abs(y1 - y0), 1.0) and abs(y1 - y0) > 0:
            a, b = sorted((y0, y1))
            if not (self.xs[0] <= x0 <= self.xs[-1]):
                return found
            i = min(max(bisect_right(self.xs, x0) - 1, 0), self.nx - 1)
            j0 = max(bisect_right(self.ys, a) - 1, 0)
            j1 = min(bisect_right(self.ys, b) - 1, self.ny - 1)
            for j in range(j0, j1 + 1):
                overlap = min(b, self.ys[j + 1]) - max(a, self.ys[j])
                if overlap > 0:
                    face = self.labels[i * self.ny + j]
                    found[face] = found.get(face, 0.0) + overlap
            return found
        length = math.hypot(x1 - x0, y1 - y0)
        if length <= 0:
            return found
        count = max(int(math.ceil(length / step)), 1)
        piece = length / count
        for k in range(count):
            t = (k + 0.5) / count
            face = self.face_at((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
            if face is not None:
                found[face] = found.get(face, 0.0) + piece
        return found

    def panel_lengths(self, start: Point, end: Point) -> dict[int, float]:
        found: dict[int, float] = {}
        for face, length in self.face_lengths(start, end).items():
            index = self.panel_of_face[face]
            if index >= 0:
                found[index] = found.get(index, 0.0) + length
        return found


@dataclass(slots=True)
class _Face:
    label: int
    cells: list[int]
    area: float
    perimeter: float
    bbox: Box
    border: bool
    kind: str = FACE_PANEL
    boundary_segments: set[int] | None = None


class _Grid:
    """The rectilinear decomposition: snapped coordinates, blocked edges, labelled cells."""

    def __init__(self, segments: Sequence[_Seg], range_box: Box, snap: float) -> None:
        rx0, ry0, rx1, ry1 = range_box
        xs_raw = [rx0 - 1.0, rx1 + 1.0]
        ys_raw = [ry0 - 1.0, ry1 + 1.0]
        for seg in segments:
            if seg.vertical:
                xs_raw.append(seg.coord)
                ys_raw.extend((seg.low, seg.high))
            else:
                ys_raw.append(seg.coord)
                xs_raw.extend((seg.low, seg.high))
        self.xs, xlows = _snap(xs_raw, snap)
        self.ys, ylows = _snap(ys_raw, snap)
        nx, ny = len(self.xs) - 1, len(self.ys) - 1
        self.nx, self.ny = nx, ny
        self.vwall = bytearray((nx + 1) * ny)
        self.hwall = bytearray((ny + 1) * nx)
        self.vown = array("i", [-1]) * ((nx + 1) * ny)
        self.hown = array("i", [-1]) * ((ny + 1) * nx)
        order = sorted(range(len(segments)), key=lambda position: _ROLE_ORDER.get(segments[position].role, 9))
        for position in order:
            seg = segments[position]
            if seg.vertical:
                line = _cluster(xlows, seg.coord)
                a, b = _cluster(ylows, seg.low), _cluster(ylows, seg.high)
                if a == b:
                    continue
                base = line * ny
                self.vwall[base + a:base + b] = b"\x01" * (b - a)
                self.vown[base + a:base + b] = array("i", [position]) * (b - a)
            else:
                line = _cluster(ylows, seg.coord)
                a, b = _cluster(xlows, seg.low), _cluster(xlows, seg.high)
                if a == b:
                    continue
                base = line * nx
                self.hwall[base + a:base + b] = b"\x01" * (b - a)
                self.hown[base + a:base + b] = array("i", [position]) * (b - a)
        self.labels = array("i", [-1]) * (nx * ny)
        self.count = self._label()

    def _label(self) -> int:
        nx, ny = self.nx, self.ny
        labels, vwall, hwall = self.labels, self.vwall, self.hwall
        count = 0
        for start in range(nx * ny):
            if labels[start] >= 0:
                continue
            labels[start] = count
            stack = [start]
            while stack:
                cell = stack.pop()
                i, j = divmod(cell, ny)
                if i > 0 and not vwall[i * ny + j] and labels[cell - ny] < 0:
                    labels[cell - ny] = count
                    stack.append(cell - ny)
                if i < nx - 1 and not vwall[(i + 1) * ny + j] and labels[cell + ny] < 0:
                    labels[cell + ny] = count
                    stack.append(cell + ny)
                if j > 0 and not hwall[j * nx + i] and labels[cell - 1] < 0:
                    labels[cell - 1] = count
                    stack.append(cell - 1)
                if j < ny - 1 and not hwall[(j + 1) * nx + i] and labels[cell + 1] < 0:
                    labels[cell + 1] = count
                    stack.append(cell + 1)
            count += 1
        return count

    def faces(self) -> list[_Face]:
        nx, ny, xs, ys, labels = self.nx, self.ny, self.xs, self.ys, self.labels
        widths = [xs[i + 1] - xs[i] for i in range(nx)]
        heights = [ys[j + 1] - ys[j] for j in range(ny)]
        cells: list[list[int]] = [[] for _ in range(self.count)]
        area = [0.0] * self.count
        perimeter = [0.0] * self.count
        bounds = [[nx, ny, -1, -1] for _ in range(self.count)]
        border = [False] * self.count
        owners: list[set[int]] = [set() for _ in range(self.count)]
        for cell in range(nx * ny):
            label = labels[cell]
            i, j = divmod(cell, ny)
            cells[label].append(cell)
            area[label] += widths[i] * heights[j]
            b = bounds[label]
            if i < b[0]:
                b[0] = i
            if j < b[1]:
                b[1] = j
            if i > b[2]:
                b[2] = i
            if j > b[3]:
                b[3] = j
            if i == 0 or j == 0 or i == nx - 1 or j == ny - 1:
                border[label] = True
            if i == 0 or labels[cell - ny] != label:
                perimeter[label] += heights[j]
                owner = self.vown[i * ny + j]
                if owner >= 0:
                    owners[label].add(owner)
            if i == nx - 1 or labels[cell + ny] != label:
                perimeter[label] += heights[j]
                owner = self.vown[(i + 1) * ny + j]
                if owner >= 0:
                    owners[label].add(owner)
            if j == 0 or labels[cell - 1] != label:
                perimeter[label] += widths[i]
                owner = self.hown[j * nx + i]
                if owner >= 0:
                    owners[label].add(owner)
            if j == ny - 1 or labels[cell + 1] != label:
                perimeter[label] += widths[i]
                owner = self.hown[(j + 1) * nx + i]
                if owner >= 0:
                    owners[label].add(owner)
        faces: list[_Face] = []
        for label in range(self.count):
            b = bounds[label]
            faces.append(_Face(
                label=label,
                cells=cells[label],
                area=area[label],
                perimeter=perimeter[label],
                bbox=(xs[b[0]], ys[b[1]], xs[b[2] + 1], ys[b[3] + 1]),
                border=border[label],
                boundary_segments=owners[label],
            ))
        return faces

    def rings(self, face: _Face) -> tuple[tuple[Point, ...], tuple[tuple[Point, ...], ...], bool]:
        """(outer ring, holes, pinched) traced along the face's boundary edges."""

        nx, ny, labels, label = self.nx, self.ny, self.labels, face.label
        edges: dict[tuple[int, int], list[tuple[int, int]]] = {}

        def add(a: tuple[int, int], b: tuple[int, int]) -> None:
            edges.setdefault(a, []).append(b)

        for cell in face.cells:
            i, j = divmod(cell, ny)
            if j == 0 or labels[cell - 1] != label:
                add((i, j), (i + 1, j))
            if i == nx - 1 or labels[cell + ny] != label:
                add((i + 1, j), (i + 1, j + 1))
            if j == ny - 1 or labels[cell + 1] != label:
                add((i + 1, j + 1), (i, j + 1))
            if i == 0 or labels[cell - ny] != label:
                add((i, j + 1), (i, j))
        loops: list[list[tuple[int, int]]] = []
        pinched = any(len(targets) > 1 for targets in edges.values())
        while edges:
            start = min(edges)
            loop = [start]
            current = start
            previous: tuple[int, int] | None = None
            while True:
                targets = edges[current]
                if len(targets) == 1 or previous is None:
                    nxt = targets.pop(0)
                else:
                    direction = (current[0] - previous[0], current[1] - previous[1])
                    nxt = _turn_left_first(current, direction, targets)
                    targets.remove(nxt)
                if not targets:
                    del edges[current]
                previous, current = current, nxt
                if current == start:
                    break
                loop.append(current)
            loops.append(loop)
        rings = [self._world(_compress(loop)) for loop in loops]
        rings = [ring for ring in rings if len(ring) >= 3]
        outer = max((ring for ring in rings if polygon_area(ring) > 0), key=polygon_area, default=())
        holes = tuple(ring for ring in rings if polygon_area(ring) < 0)
        extra = sum(1 for ring in rings if polygon_area(ring) > 0) > 1
        return outer, holes, pinched or extra

    def _world(self, loop: Sequence[tuple[int, int]]) -> tuple[Point, ...]:
        return tuple((self.xs[i], self.ys[j]) for i, j in loop)


_ROLE_ORDER = {"column": 0, "wall": 1, "beam_hidden": 2, "beam": 3}


def _turn_left_first(
    current: tuple[int, int],
    direction: tuple[int, int],
    targets: Sequence[tuple[int, int]],
) -> tuple[int, int]:
    dx, dy = (1 if direction[0] > 0 else -1 if direction[0] < 0 else 0), (1 if direction[1] > 0 else -1 if direction[1] < 0 else 0)
    for turn in ((-dy, dx), (dx, dy), (dy, -dx)):
        for target in targets:
            step = (target[0] - current[0], target[1] - current[1])
            sx = 1 if step[0] > 0 else -1 if step[0] < 0 else 0
            sy = 1 if step[1] > 0 else -1 if step[1] < 0 else 0
            if (sx, sy) == turn:
                return target
    return targets[0]


def _compress(loop: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Drop collinear vertices of an integer rectilinear loop."""

    points = list(loop)
    changed = True
    while changed and len(points) > 3:
        changed = False
        kept: list[tuple[int, int]] = []
        count = len(points)
        for index in range(count):
            prev = points[index - 1]
            here = points[index]
            nxt = points[(index + 1) % count]
            if (prev[0] == here[0] == nxt[0]) or (prev[1] == here[1] == nxt[1]):
                changed = True
                continue
            kept.append(here)
        points = kept if len(kept) >= 3 else points
        if len(kept) < 3:
            break
    return points


# --------------------------------------------------------------------------- range and segments


def _axis_range(view: SubView) -> tuple[Box | None, GridOrigin | None]:
    def pick(orientation: str) -> tuple[list[float], bool]:
        labelled = sorted(axis.coord for axis in view.axes if axis.orientation == orientation and axis.label)
        if len(labelled) >= 2:
            return labelled, True
        every = sorted(axis.coord for axis in view.axes if axis.orientation == orientation)
        return every, False

    xs, x_labelled = pick("vertical")
    ys, y_labelled = pick("horizontal")
    if not xs or not ys:
        return None, None

    def margin(values: Sequence[float], other: Sequence[float]) -> float:
        gaps = [b - a for a, b in zip(values, values[1:]) if b - a > 0]
        if gaps:
            return max(gaps)
        others = [b - a for a, b in zip(other, other[1:]) if b - a > 0]
        return max(others) if others else 0.0

    mx, my = margin(xs, ys), margin(ys, xs)
    if mx <= 0 and my <= 0:
        return None, None
    box = (xs[0] - mx, ys[0] - my, xs[-1] + mx, ys[-1] + my)
    x_axis = next((axis for axis in view.axes if axis.orientation == "vertical" and abs(axis.coord - xs[0]) < 1e-9), None)
    y_axis = next((axis for axis in view.axes if axis.orientation == "horizontal" and abs(axis.coord - ys[0]) < 1e-9), None)
    origin = GridOrigin(
        x_label=x_axis.label if x_axis is not None else None,
        y_label=y_axis.label if y_axis is not None else None,
        x=xs[0],
        y=ys[0],
        labelled=x_labelled and y_labelled,
    )
    return box, origin


def _with_axes(view: SubView, origin: GridOrigin, mpu: float) -> GridOrigin:
    """``origin`` with the axes of each direction placed in mm from it (see ``GridOrigin``)."""

    def placed(orientation: str, start: float) -> tuple[tuple[str | None, float], ...]:
        lines: list[tuple[float, str | None]] = list(_labelled_lines(view, orientation))
        if len(lines) < 2:
            lines = [(coord, None) for coord, _ in _ordinal_lines(view, orientation, KEY_AXIS_MERGE_MM / mpu)]
        return tuple((label, float(round((coord - start) * mpu))) for coord, label in lines)

    return replace(origin, x_axes=placed("vertical", origin.x), y_axes=placed("horizontal", origin.y))


def _boundary_segments(
    view: SubView,
    box: Box,
    oblique_min: float,
    oblique_piece_max: float | None = None,
    pieces: list[tuple[Point, Point, str]] | None = None,
) -> tuple[list[_Seg], dict[str, int], list[str]]:
    """Axis-parallel boundary pieces, per-role counts, and problems that make the view
    field-only. Oblique pieces shorter than ``oblique_piece_max`` are not problems: they
    go to ``pieces`` (start, end, handle) and only the panels they touch become unresolved."""

    segments: list[_Seg] = []
    roles: dict[str, int] = {}
    problems: list[str] = []
    rx0, ry0, rx1, ry1 = box
    for entity in view.entities:
        if entity.role not in BOUNDARY_ROLES:
            continue
        if not boxes_intersect(entity.bbox, box):
            continue
        if entity.kind in {"circle", "arc", "ellipse", "spline"}:
            problems.append(f"curved_boundary_lines:{owner_handle(entity)}")
            continue
        if entity.kind not in {"segment", "polyline"}:
            continue
        if entity.kind == "polyline" and any(abs(b) > 1e-9 for b in entity.bulges[: max(len(entity.points) - (0 if entity.closed else 1), 0)]):
            problems.append(f"curved_boundary_lines:{owner_handle(entity)}")
        for start, end in entity.segments():
            dx, dy = end[0] - start[0], end[1] - start[1]
            length = math.hypot(dx, dy)
            if length <= 1e-9:
                continue
            if abs(dx) <= 1e-6 * length:
                coord = (start[0] + end[0]) / 2.0
                low, high = sorted((start[1], end[1]))
                if not (rx0 <= coord <= rx1):
                    continue
                low, high = max(low, ry0), min(high, ry1)
                if high - low > 1e-9:
                    segments.append(_Seg(True, coord, low, high, owner_handle(entity), entity.role))
                    roles[entity.role] = roles.get(entity.role, 0) + 1
            elif abs(dy) <= 1e-6 * length:
                coord = (start[1] + end[1]) / 2.0
                low, high = sorted((start[0], end[0]))
                if not (ry0 <= coord <= ry1):
                    continue
                low, high = max(low, rx0), min(high, rx1)
                if high - low > 1e-9:
                    segments.append(_Seg(False, coord, low, high, owner_handle(entity), entity.role))
                    roles[entity.role] = roles.get(entity.role, 0) + 1
            elif length >= oblique_min:
                if oblique_piece_max is not None and pieces is not None and length < oblique_piece_max:
                    pieces.append((start, end, owner_handle(entity)))
                else:
                    problems.append(f"oblique_boundary_lines:{owner_handle(entity)}")
    return segments, roles, problems


def _column_boxes(view: SubView) -> list[Box]:
    boxes: list[Box] = []
    pieces: list[tuple[Point, Point, str]] = []
    for entity in view.entities:
        if entity.role != "column":
            continue
        if entity.kind == "polyline" and (entity.closed or (len(entity.points) > 3 and entity.points[0] == entity.points[-1])):
            boxes.append(entity.bbox)
        elif entity.kind == "segment" and len(entity.points) == 2:
            pieces.append((entity.points[0], entity.points[1], owner_handle(entity)))
    for ring, _ in line_loops(pieces):
        boxes.append(box_union((x, y, x, y) for x, y in ring))
    return boxes


# --------------------------------------------------------------------------- main entry


def slab_faces(
    view: SubView,
    *,
    field: SlabField | None = None,
    unit: UnitFactor | None = None,
    peers: Iterable[SubView] = (),
) -> SlabFaces:
    """Panels of ``view`` (see module docstring). ``field`` defaults to ``read_slab_notes(view)``;
    ``unit`` defaults to ``unit_factor(view, peers=peers)``."""

    slab_field = field if field is not None else read_slab_notes(view)
    factor = unit if unit is not None else unit_factor(view, peers=tuple(peers))
    reasons: list[str] = []
    warnings: list[str] = []
    if not factor.proven:
        reasons.append("unit_unresolved")
    box, origin = _axis_range(view)
    if box is None:
        reasons.append("no_axis_grid")
    if reasons:
        return _field_only(view, slab_field, factor, box, origin, reasons, warnings, {})
    mpu = float(factor.mm_per_unit)
    if origin is not None:
        origin = _with_axes(view, origin, mpu)
    short_oblique: list[tuple[Point, Point, str]] = []
    segments, roles, problems = _boundary_segments(view, box, OBLIQUE_MIN_MM / mpu, OBLIQUE_PIECE_MAX_MM / mpu, short_oblique)
    if problems:
        kinds = sorted({problem.split(":", 1)[0] for problem in problems})
        reasons.extend(kinds)
        warnings.extend(problems[:20])
    if not segments:
        reasons.append("no_boundary_lines")
    if reasons:
        return _field_only(view, slab_field, factor, box, origin, reasons, warnings, roles)
    if origin is not None and not origin.labelled:
        warnings.append("axis_grid_unlabelled")
    grid = _Grid(segments, box, SNAP_MM / mpu)
    faces = grid.faces()
    columns = _column_boxes(view)
    column_index = GridIndex(columns) if columns else None
    column_tol = COLUMN_TOL_MM / mpu
    strip_low = (STRIP_WIDTH_MM - STRIP_BAND_MM) / mpu
    strip_high = (STRIP_WIDTH_MM + STRIP_BAND_MM) / mpu
    near_strip: dict[int, float] = {}
    for face in faces:
        if face.border:
            face.kind = FACE_EXTERIOR
        elif column_index is not None and any(
            _inside(face.bbox, columns[position], column_tol) for position in column_index.query(face.bbox, column_tol)
        ):
            face.kind = FACE_COLUMN
        else:
            width = _face_width(face)
            face.kind = FACE_STRIP if width < strip_low else FACE_PANEL
            if face.kind == FACE_PANEL and width <= strip_high:
                near_strip[face.label] = width * mpu
    panel_faces = sorted((face for face in faces if face.kind == FACE_PANEL), key=lambda face: (-face.bbox[3], face.bbox[0], face.bbox[1]))
    panel_of_face = array("i", [-1]) * len(faces)
    for position, face in enumerate(panel_faces):
        panel_of_face[face.label] = position
    locator = FaceLocator(grid.xs, grid.ys, grid.labels, panel_of_face, tuple(face.kind for face in faces))
    cues = _Cues(view, grid, faces, panel_faces, locator, mpu, slab_field)
    outside = cues.bar_outside_share()
    if outside is not None and outside > BAR_OUTSIDE_LIMIT:
        reasons.append("bars_outside_panels")
        warnings.append(f"bar_length_outside_panels={outside:.2f}")
        return _field_only(view, slab_field, factor, box, origin, reasons, warnings, roles)
    for position, face in enumerate(panel_faces):
        if face.label in near_strip:
            boundary = sorted({segments[index].handle for index in face.boundary_segments or ()})
            cues.add(position, "near_strip_width", boundary, f"width={near_strip[face.label]:.0f}mm")
    for start, end, handle in short_oblique:
        touched = set(locator.panel_lengths(start, end))
        touched.update(index for index in (locator.panel_at(start), locator.panel_at(end)) if index is not None)
        length = math.hypot(end[0] - start[0], end[1] - start[1]) * mpu
        for position in sorted(touched):
            cues.add(position, "oblique_piece", (handle,), f"length={length:.0f}mm")
        warnings.append(f"oblique_piece_ignored:{handle}")
    keys = panel_keys(view, [face.bbox for face in panel_faces], mpu)
    panels: list[SlabPanel] = []
    for position, face in enumerate(panel_faces):
        panels.append(_panel(view, grid, segments, face, position, keys[position], cues, slab_field, factor, origin, mpu))
    counts = {CLASS_SLAB: 0, CLASS_VOID: 0, CLASS_UNRESOLVED: 0}
    for panel in panels:
        counts[panel.classification.value] += 1
    face_counts: dict[str, int] = {FACE_EXTERIOR: 0, FACE_STRIP: 0, FACE_COLUMN: 0, FACE_PANEL: 0}
    for face in faces:
        face_counts[face.kind] += 1
    if not panels:
        warnings.append("no_panels_found")
    return SlabFaces(
        drawing_id=view.sheet.drawing_id,
        formal_number=view.sheet.formal_number,
        view_key=view.key,
        status=STATUS_PANELS,
        reasons=(),
        warnings=tuple(dict.fromkeys(warnings)),
        field=slab_field,
        unit=factor,
        range_bbox=box,
        grid_origin=origin,
        panels=tuple(panels),
        counts=FrozenMap(counts),
        faces=FrozenMap(face_counts),
        boundary=FrozenMap(sorted(roles.items())),
        unattached_h_texts=tuple(cues.unattached_h),
        locator=locator,
    )


def _field_only(
    view: SubView,
    slab_field: SlabField,
    factor: UnitFactor,
    box: Box | None,
    origin: GridOrigin | None,
    reasons: Sequence[str],
    warnings: Sequence[str],
    roles: Mapping[str, int],
) -> SlabFaces:
    return SlabFaces(
        drawing_id=view.sheet.drawing_id,
        formal_number=view.sheet.formal_number,
        view_key=view.key,
        status=STATUS_FIELD_ONLY,
        reasons=tuple(dict.fromkeys(reasons)),
        warnings=tuple(warnings),
        field=slab_field,
        unit=factor,
        range_bbox=box,
        grid_origin=origin,
        panels=(),
        counts=FrozenMap(),
        faces=FrozenMap(),
        boundary=FrozenMap(sorted(roles.items())),
        unattached_h_texts=(),
        locator=None,
    )


def _face_width(face: _Face) -> float:
    """Area over the long side for a (nearly) rectangular face, else 2 x area / perimeter.

    2A/P of a w x l rectangle is wl/(w+l), which calls a 780 x 2350 mm panel 586 mm wide;
    area / long side is the true width there, also when column corners notch the panel.
    Strips around corners fill little of their bbox and keep 2A/P.
    """

    width, height = face.bbox[2] - face.bbox[0], face.bbox[3] - face.bbox[1]
    if width > 0 and height > 0 and face.area >= NEAR_RECT_SHARE * width * height:
        return face.area / max(width, height)
    return 2.0 * face.area / face.perimeter if face.perimeter > 0 else 0.0


def _inside(inner: Box, outer: Box, tol: float) -> bool:
    return (
        inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol
        and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol
    )


# --------------------------------------------------------------------------- cues


class _Cues:
    """Every drawn cue located on panel faces, computed once per view."""

    def __init__(
        self,
        view: SubView,
        grid: _Grid,
        faces: Sequence[_Face],
        panel_faces: Sequence[_Face],
        locator: FaceLocator,
        mpu: float,
        slab_field: SlabField,
    ) -> None:
        self.view = view
        self.grid = grid
        self.faces = faces
        self.panel_faces = panel_faces
        self.locator = locator
        self.mpu = mpu
        self.evidence: dict[int, list[CueEvidence]] = {}
        self.local: dict[int, list[LocalText]] = {}
        self.unattached_h: list[LocalText] = []
        self.bar_lengths = {"inside": 0.0, "outside": 0.0}
        self.room_panels: dict[str, set[int]] = {}
        self._texts(slab_field)
        self._bars()
        self._crossing_lines()
        self._hole_polygons()

    def add(self, panel: int, cue: str, handles: Iterable[str], detail: str | None = None) -> None:
        self.evidence.setdefault(panel, []).append(CueEvidence(cue=cue, handles=tuple(dict.fromkeys(handles)), detail=detail))

    def _texts(self, slab_field: SlabField) -> None:
        room_handles: dict[str, str] = {}
        for exception in slab_field.exceptions:
            if exception.binding == BINDING_LABELS_FOUND:
                for handle in exception.label_handles:
                    room_handles[handle] = exception.scope_text
        for entity in self.view.texts():
            value = entity.text.value.replace("\n", "").strip()
            handle = owner_handle(entity)
            h_match = H_TEXT_RE.match(value)
            kind = None
            number = None
            if h_match is not None:
                kind, number = "h_text", float(h_match.group(1))
            elif STAIR_LABEL_RE.match(value):
                kind = "stair_label"
            elif SHAFT_LABEL_RE.match(value):
                kind = "shaft_label"
            elif handle in room_handles:
                kind = "room_label"
            if kind is None:
                continue
            local = LocalText(kind=kind, raw=entity.text.raw, value=value, handle=handle, bbox=entity.bbox, number=number)
            panel = self.locator.panel_at(entity.text.center)
            if panel is None:
                if kind == "h_text":
                    self.unattached_h.append(local)
                continue
            self.local.setdefault(panel, []).append(local)
            if kind == "h_text":
                self.add(panel, "h_zero" if number == 0 else "local_h_text", (handle,), value)
            elif kind in {"stair_label", "shaft_label"}:
                self.add(panel, kind, (handle,), value)
            else:
                self.room_panels.setdefault(handle, set()).add(panel)

    def _bars(self) -> None:
        threshold = BAR_PENETRATION_MM / self.mpu
        for entity in self.view.entities:
            if entity.role not in {BOTTOM_BAR_ROLE, TOP_BAR_ROLE}:
                continue
            segment = main_segment(entity)
            if segment is None:
                continue
            lengths = self.locator.face_lengths(*segment)
            cue = "bottom_bar_crossing" if entity.role == BOTTOM_BAR_ROLE else "top_bar_crossing"
            for face_label, length in lengths.items():
                face = self.faces[face_label]
                if face.kind == FACE_PANEL:
                    self.bar_lengths["inside"] += length
                    if length > threshold:
                        self.add(self.locator.panel_of_face[face_label], cue, (owner_handle(entity),), f"length={length * self.mpu:.0f}mm")
                elif face.kind == FACE_EXTERIOR:
                    self.bar_lengths["outside"] += length
                else:
                    self.bar_lengths["inside"] += length

    def bar_outside_share(self) -> float | None:
        total = self.bar_lengths["inside"] + self.bar_lengths["outside"]
        return None if total <= 0 else self.bar_lengths["outside"] / total

    def _crossing_lines(self) -> None:
        """STAIR lines and oblique HOLE (fold) lines crossing a panel over half its diagonal."""

        totals: dict[tuple[int, str], tuple[float, list[str]]] = {}
        for entity in self.view.entities:
            if entity.role not in {"stair", "hole"} or entity.kind not in {"segment", "polyline"}:
                continue
            for start, end in entity.segments():
                dx, dy = end[0] - start[0], end[1] - start[1]
                length = math.hypot(dx, dy)
                if length <= 0:
                    continue
                oblique = abs(dx) > 1e-6 * length and abs(dy) > 1e-6 * length
                if entity.role == "hole" and not oblique:
                    continue
                cue = "stair_lines" if entity.role == "stair" else "hole_symbol"
                for panel, inside in self.locator.panel_lengths(start, end).items():
                    total, handles = totals.get((panel, cue), (0.0, []))
                    handles.append(owner_handle(entity))
                    totals[(panel, cue)] = (total + inside, handles)
        for (panel, cue), (total, handles) in totals.items():
            bbox = self.panel_faces[panel].bbox
            diagonal = math.hypot(bbox[2] - bbox[0], bbox[3] - bbox[1])
            if diagonal > 0 and total >= CROSSING_SHARE * diagonal:
                detail = f"crossing={total / diagonal:.2f}" + ("" if cue == "stair_lines" else ",fold_line")
                self.add(panel, cue, handles, detail)

    def _hole_polygons(self) -> None:
        polygons: list[tuple[tuple[Point, ...], tuple[str, ...]]] = []
        pieces: list[tuple[Point, Point, str]] = []
        for entity in self.view.entities:
            if entity.role != "hole":
                continue
            if entity.kind == "polyline" and len(entity.points) >= 3 and (entity.closed or entity.points[0] == entity.points[-1]):
                polygons.append((entity.points, (owner_handle(entity),)))
            elif entity.kind == "segment" and len(entity.points) == 2:
                pieces.append((entity.points[0], entity.points[1], owner_handle(entity)))
            elif entity.kind == "polyline" and not entity.closed:
                for start, end in entity.segments():
                    pieces.append((start, end, owner_handle(entity)))
        polygons.extend(line_loops(pieces, max(LOOP_TOL_UNITS, 2.0 / self.mpu)))
        if not polygons:
            return
        grid = self.grid
        best: dict[int, tuple[float, tuple[str, ...]]] = {}
        for ring, handles in polygons:
            pbox = box_union((x, y, x, y) for x, y in ring)
            if pbox is None:
                continue
            rows: dict[int, list[float]] = {}
            for panel, face in enumerate(self.panel_faces):
                if not boxes_intersect(face.bbox, pbox):
                    continue
                covered = 0.0
                for cell in face.cells:
                    i, j = divmod(cell, grid.ny)
                    cx = (grid.xs[i] + grid.xs[i + 1]) / 2.0
                    if not (pbox[0] <= cx <= pbox[2]):
                        continue
                    cy = (grid.ys[j] + grid.ys[j + 1]) / 2.0
                    if not (pbox[1] <= cy <= pbox[3]):
                        continue
                    crossings = rows.get(j)
                    if crossings is None:
                        crossings = rows[j] = _row_crossings(ring, cy)
                    if bisect_right(crossings, cx) % 2 == 1:
                        covered += (grid.xs[i + 1] - grid.xs[i]) * (grid.ys[j + 1] - grid.ys[j])
                share = covered / face.area if face.area > 0 else 0.0
                if share > best.get(panel, (0.0, ()))[0]:
                    best[panel] = (share, handles)
        for panel, (share, handles) in best.items():
            if share >= HOLE_COVER_FULL:
                self.add(panel, "hole_symbol", handles, f"coverage={share:.2f}")
            elif share >= HOLE_COVER_PARTIAL:
                self.add(panel, "partial_hole", handles, f"coverage={share:.2f}")


# --------------------------------------------------------------------------- panels


def _classify(evidence: Sequence[CueEvidence]) -> PanelClassification:
    cues = sorted({item.cue for item in evidence})
    void = [cue for cue in cues if cue in VOID_CUES]
    slab = [cue for cue in cues if cue in SLAB_CUES]
    strong_slab = any(cue in STRONG_SLAB_CUES for cue in slab)
    reason: str | None = None
    if "oblique_piece" in cues:
        value, reason = CLASS_UNRESOLVED, "oblique_piece"
    elif "near_strip_width" in cues:
        value, reason = CLASS_UNRESOLVED, "near_strip_width"
    elif void and strong_slab:
        value, reason = CLASS_UNRESOLVED, "conflicting_cues"
    elif void:
        value = CLASS_VOID
    elif strong_slab:
        value = CLASS_SLAB
    elif slab:
        value, reason = CLASS_UNRESOLVED, "top_bar_only"
    else:
        value, reason = CLASS_UNRESOLVED, "no_cues"
    void_reasons = tuple(dict.fromkeys(VOID_REASON_OF[cue] for cue in void)) if value == CLASS_VOID else ()
    ordered = tuple(sorted(evidence, key=lambda item: (item.cue, item.handles)))
    return PanelClassification(value=value, cues=tuple(cues), void_reasons=void_reasons, reason=reason, evidence=ordered)


# --------------------------------------------------------------------------- panel keys

_KEY_QUOTE_RE = re.compile(r"[-/#:_\[\]\s]")


def _bracket(lines: Sequence[tuple[float, str]], low: float, high: float, inset: float) -> tuple[str | None, str | None]:
    """(last line at or before ``low + inset``, first line at or after ``high - inset``)."""

    inset = min(inset, max(high - low, 0.0) / 2.0)
    below = [name for coord, name in lines if coord <= low + inset]
    above = [name for coord, name in lines if coord >= high - inset]
    return (below[-1] if below else None, above[0] if above else None)


def _labelled_lines(view: SubView, orientation: str) -> list[tuple[float, str]]:
    return sorted((axis.coord, axis.label) for axis in view.axes if axis.orientation == orientation and axis.label)


def _ordinal_lines(view: SubView, orientation: str, merge: float) -> list[tuple[float, str]]:
    """Distinct axis lines of one orientation (lines within ``merge`` count once), numbered 1, 2, …"""

    groups: list[list[float]] = []
    for coord in sorted(axis.coord for axis in view.axes if axis.orientation == orientation):
        if groups and coord - groups[-1][-1] <= merge:
            groups[-1].append(coord)
        else:
            groups.append([coord])
    return [(sum(group) / len(group), str(number)) for number, group in enumerate(groups, 1)]


def _key_part(name: str | None) -> str:
    if name is None:
        return "_"
    return "[" + name.replace("]", "]]") + "]" if _KEY_QUOTE_RE.search(name) else name


def _reading_order(boxes: Sequence[Box], tol: float) -> list[int]:
    """Positions of ``boxes`` top row first, left to right; tops (lefts) closer than ``tol``
    (single linkage) share a row (column)."""

    by_top = sorted(range(len(boxes)), key=lambda index: -boxes[index][3])
    row: dict[int, int] = {}
    current, previous = 0, None
    for index in by_top:
        top = boxes[index][3]
        if previous is not None and previous - top > tol:
            current += 1
        row[index] = current
        previous = top
    column: dict[int, int] = {}
    for number in set(row.values()):
        members = sorted((index for index in by_top if row[index] == number), key=lambda index: boxes[index][0])
        current, previous = 0, None
        for index in members:
            left = boxes[index][0]
            if previous is not None and left - previous > tol:
                current += 1
            column[index] = current
            previous = left
    return sorted(range(len(boxes)), key=lambda index: (row[index], column[index], -boxes[index][1], boxes[index][2], index))


def panel_keys(view: SubView, boxes: Sequence[Box], mm_per_unit: float) -> list[str]:
    """Keys for the panel bboxes of one view: ``{scheme}:{x-}-{x+}/{y-}-{y+}#{n}``.

    - ``scheme`` is ``g`` when both directions have at least two labelled axes (the parts
      are axis labels), else ``u`` (the parts are 1-based ordinals of the view's distinct
      axis lines in that direction, left to right / bottom to top; lines within 50 mm count
      once).
    - ``x-`` is the last axis at or left of the panel's left edge moved 150 mm inward, ``x+``
      the first axis at or right of its right edge moved 150 mm inward (the inset is at most
      half the panel side); ``y-`` / ``y+`` likewise bottom / top. ``_`` means past the
      outermost axis. A label containing ``- / # : _ [ ]`` or a blank is written ``[label]``,
      a ``]`` in it doubled (``1]A`` → ``[1]]A]``).
    - ``n`` (1-based) orders the panels of one bay: rows by top edge from the top (tops
      within 100 mm share a row), then by left edge within a row (lefts within 100 mm share
      a column), then bottom edge descending, right edge.

    Within one reading keys are unique in a view and stable, so they serve as ids and display
    labels within a version. They contain no coordinates; one changes only when an axis
    line comes within the perturbation of an inset edge (150 mm inside the panel), when two
    panel tops or lefts of one bay come within the perturbation of 100 mm apart, or when the
    faces themselves change. On the ten real slab sheets every key and every panel's class
    are unchanged when the origin moves by ±0.2 / ±1 mm or every entity moves independently
    by up to ±0.2 / ±1 mm (``tests.test_slab_reader.PanelKeyStabilityTest``).

    Keys are not identities across versions: when a cell appears in or disappears from a bay
    (a beam added, removed or moved), the later panels of that bay are renumbered, and an
    equal key in the next version may name a different panel. Carry panel facts from one
    version to the next with ``match_panels``, which pairs panels by face overlap. Keys are
    meant to be compared, not parsed.
    """

    tol = KEY_ROW_TOL_MM / mm_per_unit
    inset = KEY_INSET_MM / mm_per_unit
    x_lines, y_lines = _labelled_lines(view, "vertical"), _labelled_lines(view, "horizontal")
    scheme = "g"
    if len(x_lines) < 2 or len(y_lines) < 2:
        scheme = "u"
        merge = KEY_AXIS_MERGE_MM / mm_per_unit
        x_lines, y_lines = _ordinal_lines(view, "vertical", merge), _ordinal_lines(view, "horizontal", merge)
    bays: dict[str, list[int]] = {}
    for position, (x0, y0, x1, y1) in enumerate(boxes):
        xl, xh = _bracket(x_lines, x0, x1, inset)
        yl, yh = _bracket(y_lines, y0, y1, inset)
        bay = f"{scheme}:{_key_part(xl)}-{_key_part(xh)}/{_key_part(yl)}-{_key_part(yh)}"
        bays.setdefault(bay, []).append(position)
    keys = [""] * len(boxes)
    for bay, positions in bays.items():
        order = _reading_order([boxes[position] for position in positions], tol)
        for number, local in enumerate(order, 1):
            keys[positions[local]] = f"{bay}#{number}"
    return keys


def _grid_bay(view: SubView, bbox: Box, inset: float) -> GridBay | None:
    if not any(axis.label for axis in view.axes):
        return None
    return GridBay(
        x=_bracket(_labelled_lines(view, "vertical"), bbox[0], bbox[2], inset),
        y=_bracket(_labelled_lines(view, "horizontal"), bbox[1], bbox[3], inset),
    )


def _grid_relative(bbox: Box, origin: GridOrigin | None, mpu: float) -> tuple[float, float, float, float] | None:
    if origin is None:
        return None
    base = (origin.x, origin.y, origin.x, origin.y)
    return tuple(float(round((value - start) * mpu)) for value, start in zip(bbox, base))  # type: ignore[return-value]


@dataclass(frozen=True, slots=True)
class _MatchShape:
    """A panel face in grid-relative mm: bbox edges, disjoint boxes tiling the face (outline
    minus holes), area, perimeter (outline plus holes) and number of holes."""

    edges: tuple[float, float, float, float]
    rects: tuple[Box, ...]
    area: float
    perimeter: float
    holes: int


def _rectilinear_rects(rings: Sequence[Sequence[Point]]) -> list[Box]:
    """Disjoint boxes covering the even-odd interior of rectilinear rings: one horizontal
    band per pair of consecutive vertex heights, split at the vertical edges crossing it."""

    verticals = [
        (a[0], min(a[1], b[1]), max(a[1], b[1]))
        for ring in rings
        for a, b in zip(ring, (*ring[1:], ring[0]))
        if a[0] == b[0] and a[1] != b[1]
    ]
    heights = sorted({y for _, low, high in verticals for y in (low, high)})
    rects: list[Box] = []
    for low, high in zip(heights, heights[1:]):
        middle = (low + high) / 2.0
        crossings = sorted(x for x, bottom, top in verticals if bottom < middle < top)
        rects.extend((crossings[k], low, crossings[k + 1], high) for k in range(0, len(crossings) - 1, 2) if crossings[k + 1] > crossings[k])
    return rects


def _match_shape(panel: SlabPanel, shift: tuple[float, float] = (0.0, 0.0)) -> _MatchShape | None:
    edges = panel.grid_relative_mm
    x0, y0, x1, y1 = panel.geometry.bbox
    if edges is None or x1 <= x0 or y1 <= y0:
        return None
    edges = (edges[0] - shift[0], edges[1] - shift[1], edges[2] - shift[0], edges[3] - shift[1])
    sx, sy = (edges[2] - edges[0]) / (x1 - x0), (edges[3] - edges[1]) / (y1 - y0)
    if len(panel.geometry.outline) >= 3:
        rings = [panel.geometry.outline, *(hole for hole in panel.geometry.holes if len(hole) >= 3)]
    else:
        rings = [((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    placed = [tuple((edges[0] + (x - x0) * sx, edges[1] + (y - y0) * sy) for x, y in ring) for ring in rings]
    rects = _rectilinear_rects(placed)
    area = sum((box[2] - box[0]) * (box[3] - box[1]) for box in rects)
    if area <= 0.0:
        return None
    perimeter = sum(math.dist(a, b) for ring in placed for a, b in zip(ring, (*ring[1:], ring[0])))
    return _MatchShape(tuple(float(value) for value in edges), tuple(rects), area, perimeter, len(rings) - 1)  # type: ignore[arg-type]


def _shared_area(a: _MatchShape, b: _MatchShape) -> float:
    if a.edges[2] <= b.edges[0] or b.edges[2] <= a.edges[0] or a.edges[3] <= b.edges[1] or b.edges[3] <= a.edges[1]:
        return 0.0
    total = 0.0
    for ax0, ay0, ax1, ay1 in a.rects:
        for bx0, by0, bx1, by1 in b.rects:
            width = min(ax1, bx1) - max(ax0, bx0)
            if width > 0.0:
                height = min(ay1, by1) - max(ay0, by0)
                if height > 0.0:
                    total += width * height
    return total


def _shared_axis(
    old_axes: Sequence[tuple[str | None, float]],
    new_axes: Sequence[tuple[str | None, float]],
) -> tuple[str, float] | None:
    """The lowest axis label of the old reading that both readings place once (axes of one
    label within 50 mm count once) and its position in the new reading minus that in the old."""

    def places(axes: Sequence[tuple[str | None, float]]) -> dict[str, float]:
        found: dict[str, list[float]] = {}
        for label, position in axes:
            if label is not None:
                found.setdefault(label, []).append(position)
        return {label: spots[0] for label, spots in found.items() if spots[-1] - spots[0] <= KEY_AXIS_MERGE_MM}

    at_old, at_new = places(old_axes), places(new_axes)
    for label, _ in old_axes:
        if label is not None and label in at_old and label in at_new:
            return label, at_new[label] - at_old[label]
    return None


def _match_frame(old: object, new: object, tolerance_mm: float) -> MatchFrame:
    """How the new reading is placed on the old one (see ``MatchFrame``)."""

    if not (isinstance(old, SlabFaces) and isinstance(new, SlabFaces)):
        return MatchFrame("unchecked")
    before, after = old.grid_origin, new.grid_origin
    if before is None or after is None:
        return MatchFrame("mismatch", "no_grid")
    schemes = ("g" if before.labelled else "u", "g" if after.labelled else "u")
    origins = ((before.x_label, before.y_label), (after.x_label, after.y_label))

    def frame(status: str, reason: str | None = None, anchor=None, shift=(0.0, 0.0)) -> MatchFrame:
        return MatchFrame(status, reason, schemes[0], schemes[1], origins[0], origins[1], anchor, shift)

    if schemes[0] != schemes[1]:
        return frame("mismatch", "scheme_differs")
    anchor: list[str | None] = []
    shift: list[float] = []
    for old_axes, new_axes in ((before.x_axes, after.x_axes), (before.y_axes, after.y_axes)):
        labelled = [bool(axes) and all(label is not None for label, _ in axes) for axes in (old_axes, new_axes)]
        if labelled[0] != labelled[1]:
            return frame("mismatch", "scheme_differs")
        if labelled[0]:
            found = _shared_axis(old_axes, new_axes)
            if found is None:
                return frame("mismatch", "no_common_axis")
            anchor.append(found[0])
            shift.append(found[1])
        elif len(old_axes) != len(new_axes) or any(abs(p - q) > tolerance_mm for (_, p), (_, q) in zip(old_axes, new_axes)):
            return frame("mismatch", "axis_spacing_differs")
        else:
            anchor.append(None)
            shift.append(0.0)
    return frame("aligned", anchor=(anchor[0], anchor[1]), shift=(shift[0], shift[1]))


def match_panels(
    old: SlabFaces | Iterable[SlabPanel],
    new: SlabFaces | Iterable[SlabPanel],
    tolerance_mm: float = MATCH_TOL_MM,
) -> tuple[PanelMatch, ...]:
    """Pair the panels of two readings of one view (two exports or versions of the sheet).

    Pass the two ``SlabFaces``. Each reading measures its panels (``grid_relative_mm``) from
    its own lowest axes, so a deleted or added outer axis moves every panel of one reading
    by a bay; the frames are aligned first (``MatchFrame``, on every result as ``frame``):

    - ``g`` keys against ``u`` keys: ``mismatch`` (``scheme_differs``);
    - a labelled direction is aligned on the lowest axis label of the old reading that both
      readings have once — the old origin's own label whenever the new reading has it; with
      none: ``mismatch`` (``no_common_axis``);
    - an unlabelled direction is aligned on its lowest line only when both readings have
      their lines at the same spacings (within ``tolerance_mm``); else ``mismatch``
      (``axis_spacing_differs``).

    On a ``mismatch`` nothing pairs: every panel is ``removed`` / ``added`` with reason
    ``frame_mismatch``. Plain panel lists carry no frame: they are compared as given
    (``unchecked``), and the caller vouches that both readings share origin axes and scheme.

    Pairs rest on geometry, never on keys. Two panels pair when the intersection of their
    faces (outline minus holes, in the common frame) is more than half of their union
    (IoU > 0.5) and they lie between the same axes (equal ``grid_bay``, compared when both
    carry one, as every ``SlabPanel`` does). The panels of one reading are disjoint, so a
    panel has at most one such partner; pairs are assigned one to one by descending IoU,
    ties by old, then new position. A pair is ``same`` (equal keys) or
    ``rekeyed`` when every bbox edge moved by at most ``tolerance_mm``, the faces have as many
    holes and their symmetric difference is at most ``tolerance_mm`` × their mean perimeter,
    otherwise ``reshaped``. The others are ``removed`` / ``added`` with a ``reason``
    (``no_geometry``, ``no_counterpart``, ``other_bay``, ``frame_mismatch``).

    Splits and merges follow from the same rule. A panel cut in two continues in the piece
    holding more than half of it (``reshaped``; the other piece is ``added``); cut into
    halves or smaller pieces it is ``removed`` and every piece ``added``. Of panels joined
    into one, the one making up more than half of the result continues (``reshaped``) and
    the others are ``removed``; with no such part the joined panel is ``added``. ``overlaps``
    names the pieces either way (and, for ``other_bay``, the panel in the other bay).

    Only ``same`` and ``rekeyed`` carry a panel's facts over (``rekeyed`` under the new key).
    A ``reshaped`` panel keeps its identity, but its facts are read again from the new
    reading: a continuation just above IoU 0.5 (a beam moved far, an uneven split) is weak,
    and ``iou`` is there for a caller that wants a higher bar. Results follow the old
    panels' order, then the added ones.
    """

    olds = list(old.panels if isinstance(old, SlabFaces) else old)
    news = list(new.panels if isinstance(new, SlabFaces) else new)
    frame = _match_frame(old, new, tolerance_mm)
    if frame.status == "mismatch":
        return (
            *(PanelMatch(a.key, None, "removed", reason="frame_mismatch", frame=frame) for a in olds),
            *(PanelMatch(None, b.key, "added", reason="frame_mismatch", frame=frame) for b in news),
        )
    old_shapes = [_match_shape(panel) for panel in olds]
    new_shapes = [_match_shape(panel, frame.shift_mm) for panel in news]
    shared: dict[tuple[int, int], float] = {}
    for i, a in enumerate(old_shapes):
        for j, b in enumerate(new_shapes):
            if a is not None and b is not None:
                area = _shared_area(a, b)
                if area > 0.0:
                    shared[i, j] = area

    def iou(i: int, j: int) -> float:
        area = shared[i, j]
        return area / (old_shapes[i].area + new_shapes[j].area - area)  # type: ignore[union-attr]

    def other_bays(a: object, b: object) -> bool:
        return hasattr(a, "grid_bay") and hasattr(b, "grid_bay") and a.grid_bay != b.grid_bay  # type: ignore[attr-defined]

    pair_of: dict[int, int] = {}
    taken: set[int] = set()
    other_bay: tuple[set[int], set[int]] = (set(), set())
    for _, i, j in sorted((-iou(i, j), i, j) for i, j in shared if iou(i, j) > MATCH_MIN_IOU):
        if other_bays(olds[i], news[j]):
            other_bay[0].add(i)
            other_bay[1].add(j)
        elif i not in pair_of and j not in taken:
            pair_of[i] = j
            taken.add(j)
    seen_by_old: dict[int, list[tuple[str, float]]] = {}
    seen_by_new: dict[int, list[tuple[str, float]]] = {}
    for (i, j), area in shared.items():
        old_area, new_area = old_shapes[i].area, new_shapes[j].area  # type: ignore[union-attr]
        if area >= MATCH_LIST_SHARE * old_area:
            seen_by_old.setdefault(i, []).append((news[j].key, round(area / old_area, 4)))
        if area >= MATCH_LIST_SHARE * new_area:
            seen_by_new.setdefault(j, []).append((olds[i].key, round(area / new_area, 4)))

    def overlaps(found: list[tuple[str, float]] | None) -> tuple[tuple[str, float], ...]:
        return tuple(sorted(found or (), key=lambda item: (-item[1], item[0])))

    def unpaired(shape: _MatchShape | None, elsewhere: bool) -> str:
        return "no_geometry" if shape is None else "other_bay" if elsewhere else "no_counterpart"

    results: list[PanelMatch] = []
    for i, a in enumerate(olds):
        j = pair_of.get(i)
        if j is None:
            results.append(PanelMatch(
                a.key, None, "removed", overlaps=overlaps(seen_by_old.get(i)),
                reason=unpaired(old_shapes[i], i in other_bay[0]), frame=frame,
            ))
            continue
        before, after, area = old_shapes[i], new_shapes[j], shared[i, j]
        edges = tuple(round(q - p, 1) for p, q in zip(before.edges, after.edges))  # type: ignore[union-attr]
        offset = max(abs(value) for value in edges)
        symmetric = before.area + after.area - 2.0 * area  # type: ignore[union-attr]
        close = (
            offset <= tolerance_mm
            and before.holes == after.holes  # type: ignore[union-attr]
            and symmetric <= tolerance_mm * (before.perimeter + after.perimeter) / 2.0  # type: ignore[union-attr]
        )
        status = ("same" if a.key == news[j].key else "rekeyed") if close else "reshaped"
        results.append(PanelMatch(
            a.key, news[j].key, status, offset,
            iou=round(iou(i, j), 4), old_share=round(area / before.area, 4), new_share=round(area / after.area, 4),  # type: ignore[union-attr]
            edge_offsets_mm=edges, overlaps=overlaps(seen_by_old.get(i)), frame=frame,  # type: ignore[arg-type]
        ))
    results.extend(
        PanelMatch(
            None, b.key, "added", overlaps=overlaps(seen_by_new.get(j)),
            reason=unpaired(new_shapes[j], j in other_bay[1]), frame=frame,
        )
        for j, b in enumerate(news) if j not in taken
    )
    return tuple(results)


def _panel(
    view: SubView,
    grid: _Grid,
    segments: Sequence[_Seg],
    face: _Face,
    position: int,
    key: str,
    cues: _Cues,
    slab_field: SlabField,
    factor: UnitFactor,
    origin: GridOrigin | None,
    mpu: float,
) -> SlabPanel:
    outer, holes, pinched = grid.rings(face)
    bbox = face.bbox
    classification = _classify(cues.evidence.get(position, ()))
    local = tuple(sorted(cues.local.get(position, ()), key=lambda item: (item.kind, item.handle)))
    boundary = tuple(dict.fromkeys(segments[index].handle for index in sorted(face.boundary_segments or ())))
    width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]
    geometry = PanelGeometry(
        bbox=bbox,
        outline=outer,
        holes=holes,
        is_rect=len(outer) == 4 and not holes and not pinched,
        area_units=face.area,
        area_m2=face.area * mpu * mpu / 1e6,
        size_mm=(round(width * mpu, 1), round(height * mpu, 1)),
        equivalent_width_mm=round(2.0 * face.area / face.perimeter * mpu, 1) if face.perimeter else None,
        boundary_handles=boundary,
    )
    rooms = {handle for handle, panels in cues.room_panels.items() if position in panels}
    thickness = _thickness(classification, local, slab_field, view, bbox, rooms, mpu)
    elevation = _elevation(classification, slab_field, view, bbox, rooms, mpu)
    handles = tuple(dict.fromkeys((*classification.cue_handles, *(item.handle for item in local))))
    return SlabPanel(
        index=position,
        key=key,
        drawing_id=view.sheet.drawing_id,
        view_key=view.key,
        classification=classification,
        geometry=geometry,
        grid_bay=_grid_bay(view, bbox, KEY_INSET_MM / mpu),
        grid_relative_mm=_grid_relative(bbox, origin, mpu),
        thickness=thickness,
        top_elevation=elevation,
        local_texts=local,
        handles=handles,
        confidence_class=_confidence(classification, thickness, elevation),
        identity_basis="local_text" if thickness.basis == "local_text" else "sheet_default",
    )


def _default_value(quantity: str, value: SlabNoteValue | None, slab_field: SlabField, pending: tuple[PendingException, ...]) -> PanelValue:
    if value is None:
        reason = next((item.reason for item in slab_field.missing if item.quantity == quantity), "no_clause")
        return PanelValue(quantity=quantity, value=None, low=None, high=None, raw=None, handles=(), basis="missing",
                          provenance=None, pending=pending, reason=reason)
    return PanelValue(
        quantity=quantity,
        value=value.value,
        low=value.low,
        high=value.high,
        raw=value.raw,
        handles=value.handles,
        basis=BASIS_SHEET_DEFAULT,
        provenance="sheet_default",
        elevation_kind=value.elevation_kind,
        pending=pending,
        flags=value.flags,
    )


def _withheld(value: PanelValue) -> PanelValue:
    """The panel value of an ``unresolved`` panel: a sheet value only as a candidate (the
    panel's own ``h=`` text stays as it is)."""

    sheet_level = value.basis in {BASIS_SHEET_DEFAULT, BASIS_SHEET_EXCEPTION} or value.reason == "exceptions_disagree"
    if not sheet_level:
        return value
    candidates = value.candidates or ((value.value, value.basis, value.handles),)
    return PanelValue(
        quantity=value.quantity, value=None, low=None, high=None, raw=None, handles=(),
        basis="missing", provenance=None, pending=value.pending, candidates=candidates,
        reason="classification_unresolved", candidate=value, flags=value.flags,
    )


def _in_axis_range(exception: SlabNoteException, bbox: Box, tol: float) -> str:
    """``inside`` | ``outside`` | ``partial`` for a located axis-range exception."""

    axis_range = exception.axis_range
    if axis_range is None or axis_range.coords is None:
        return "outside"
    low, high = axis_range.coords
    a, b = (bbox[0], bbox[2]) if axis_range.orientation == "vertical" else (bbox[1], bbox[3])
    if a >= low - tol and b <= high + tol:
        return "inside"
    if b <= low + tol or a >= high - tol:
        return "outside"
    return "partial"


def _scoped(
    quantity: str,
    slab_field: SlabField,
    bbox: Box,
    rooms: set[str],
    tol: float,
) -> tuple[list[SlabNoteException], list[PendingException]]:
    applied: list[SlabNoteException] = []
    pending: list[PendingException] = []
    for exception in slab_field.exceptions:
        if exception.quantity != quantity:
            continue
        if exception.binding == BINDING_AXIS_LOCATED:
            where = _in_axis_range(exception, bbox, tol)
            if where == "outside":
                continue
            if where == "partial":
                pending.append(_pending(exception, "partial_overlap", "（区格跨越该轴线范围的边界，未套用）"))
            elif not exception.applies:
                pending.append(_pending(exception, "not_structural_elevation", "（非结构板面标高，未套用）"))
            else:
                applied.append(exception)
        elif exception.binding == BINDING_LABELS_FOUND:
            if rooms.intersection(exception.label_handles):
                if exception.applies:
                    applied.append(exception)
                else:
                    pending.append(_pending(exception, "not_structural_elevation", "（非结构板面标高，未套用）"))
        elif exception.binding == BINDING_UNLOCATED:
            pending.append(_pending(exception, "scope_unlocated", "（范围未在本图标出）"))
        elif exception.binding == BINDING_AXIS_UNLOCATED:
            pending.append(_pending(exception, "axis_range_unlocated", "（轴线范围无法在本图定位）"))
    if slab_field.unparsed_clauses:
        handles = tuple(dict.fromkeys(h for clause in slab_field.unparsed_clauses for h in clause.handles))
        pending.append(PendingException(raw="；".join(clause.text for clause in slab_field.unparsed_clauses), reason="unparsed_clauses_present",
                                        handles=handles, note="本图有未解析的例外条款"))
    return applied, pending


def _pending(exception: SlabNoteException, reason: str, suffix: str) -> PendingException:
    return PendingException(raw=exception.raw, reason=reason, handles=exception.handles, note=f"{exception.raw}{suffix}")


def _thickness(
    classification: PanelClassification,
    local: Sequence[LocalText],
    slab_field: SlabField,
    view: SubView,
    bbox: Box,
    rooms: set[str],
    mpu: float,
) -> PanelValue:
    if classification.value == CLASS_VOID:
        return PanelValue(quantity=QUANTITY_THICKNESS, value=None, low=None, high=None, raw=None, handles=(),
                          basis="not_applicable", provenance=None, reason="void")
    texts = [item for item in local if item.kind == "h_text" and item.number]
    values = sorted({item.number for item in texts})
    if len(values) == 1:
        handles = tuple(item.handle for item in texts)
        return PanelValue(quantity=QUANTITY_THICKNESS, value=values[0], low=values[0], high=values[0], raw=texts[0].value,
                          handles=handles, basis="local_text", provenance="local_text")
    if len(values) > 1:
        candidates = tuple((item.number, "local_text", (item.handle,)) for item in texts)
        return PanelValue(quantity=QUANTITY_THICKNESS, value=None, low=None, high=None, raw=None,
                          handles=tuple(item.handle for item in texts), basis="conflict", provenance=None,
                          candidates=candidates, reason="local_texts_disagree")
    applied, pending = _scoped(QUANTITY_THICKNESS, slab_field, bbox, rooms, AXIS_SCOPE_TOL_MM / mpu)
    value = _resolve_scoped(QUANTITY_THICKNESS, applied, tuple(pending), slab_field.default_thickness, slab_field)
    return _withheld(value) if classification.value == CLASS_UNRESOLVED else value


def _elevation(
    classification: PanelClassification,
    slab_field: SlabField,
    view: SubView,
    bbox: Box,
    rooms: set[str],
    mpu: float,
) -> PanelValue:
    if classification.value == CLASS_VOID:
        return PanelValue(quantity=QUANTITY_TOP_ELEVATION, value=None, low=None, high=None, raw=None, handles=(),
                          basis="not_applicable", provenance=None, reason="void")
    applied, pending = _scoped(QUANTITY_TOP_ELEVATION, slab_field, bbox, rooms, AXIS_SCOPE_TOL_MM / mpu)
    value = _resolve_scoped(QUANTITY_TOP_ELEVATION, applied, tuple(pending), slab_field.default_top_elevation, slab_field)
    return _withheld(value) if classification.value == CLASS_UNRESOLVED else value


def _resolve_scoped(
    quantity: str,
    applied: Sequence[SlabNoteException],
    pending: tuple[PendingException, ...],
    default: SlabNoteValue | None,
    slab_field: SlabField,
) -> PanelValue:
    distinct = {(item.low, item.high) for item in applied}
    if len(distinct) == 1:
        first = applied[0]
        handles = tuple(dict.fromkeys(h for item in applied for h in (*item.handles, *item.label_handles)))
        return PanelValue(quantity=quantity, value=first.value, low=first.low, high=first.high, raw=first.raw,
                          handles=handles, basis=BASIS_SHEET_EXCEPTION, provenance="sheet_exception",
                          elevation_kind=first.elevation_kind, pending=pending,
                          flags=tuple(dict.fromkeys(flag for item in applied for flag in item.flags)))
    if len(distinct) > 1:
        candidates = tuple((item.value if item.value is not None else item.low, "sheet_exception", item.handles) for item in applied)
        return PanelValue(quantity=quantity, value=None, low=None, high=None, raw=None,
                          handles=tuple(dict.fromkeys(h for item in applied for h in item.handles)), basis="conflict",
                          provenance=None, pending=pending, candidates=candidates, reason="exceptions_disagree")
    return _default_value(quantity, default, slab_field, pending)


def _confidence(classification: PanelClassification, thickness: PanelValue, elevation: PanelValue) -> str:
    """Mechanical mapping of statuses to the design's three classes (no numeric score)."""

    if classification.value == CLASS_UNRESOLVED:
        return "low"
    if classification.value == CLASS_VOID:
        return "high" if any(cue in STRONG_VOID_CUES for cue in classification.cues) else "medium"
    if "conflict" in (thickness.basis, elevation.basis) or "missing" in (thickness.basis, elevation.basis):
        return "low"
    if thickness.flags or elevation.flags:
        return "low"
    if thickness.basis == "local_text" and elevation.basis == BASIS_SHEET_EXCEPTION and not elevation.pending:
        return "high"
    return "medium"


__all__ = [
    "BAR_PENETRATION_MM",
    "BOTTOM_BAR_ROLE",
    "BOUNDARY_ROLES",
    "CLASS_SLAB",
    "CLASS_UNRESOLVED",
    "CLASS_VOID",
    "FACE_COLUMN",
    "FACE_EXTERIOR",
    "FACE_PANEL",
    "FACE_STRIP",
    "GEOMETRY_BASIS",
    "KEY_INSET_MM",
    "KEY_ROW_TOL_MM",
    "MATCH_MIN_IOU",
    "MATCH_TOL_MM",
    "STATUS_FIELD_ONLY",
    "STATUS_PANELS",
    "STRIP_BAND_MM",
    "STRIP_WIDTH_MM",
    "TOP_BAR_ROLE",
    "CueEvidence",
    "FaceLocator",
    "GridBay",
    "GridOrigin",
    "LocalText",
    "MatchFrame",
    "PanelClassification",
    "PanelGeometry",
    "PanelMatch",
    "PanelValue",
    "PendingException",
    "SlabFaces",
    "SlabPanel",
    "line_loops",
    "main_segment",
    "match_panels",
    "panel_keys",
    "point_in_polygon",
    "polygon_area",
    "slab_faces",
]
