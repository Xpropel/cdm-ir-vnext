"""Project skeleton (K1): one axis frame per building, one level table, and what each view shows.

``build_skeleton(port, *, level_statements=None) -> ProjectSkeleton`` reads every sheet behind
``port``. ``skeleton_from_sheets(sheets, *, units=None, level_statements=None)`` is the same build
for sheets already loaded (two different sheets with one drawing id are refused). Deterministic:
no model call, no network, no state outside the returned object (sheet, split and unit-factor
caches are the reader base's). The in-process cache belongs to the caller (the evidence index
keys it by ``skeleton_cache_key(port, level_statements=...)`` and clears it with
``entities.on_cache_clear``); ``fingerprint`` is the on-disk key: library versions, per sheet
the drawing id, formal number, title, revision (a digest of every entity field when the port
gives no revision) and layer-role table, every view's unit factor, the missing sheets and, when
supplied, the injected statements.

Build order (design 11.4): read and split → unit factors → frames and registration (axes only) →
level statements → level table → view coverage and zones.

Frames and registration
1. Unit: ``scale.project_unit_factors`` over every view. A plan view without a proven factor is
   ``unregistered`` (``unit_unresolved``): nothing about it is in millimetres.
2. Labelled frame (``main``): every plan view with a proven factor and axis labels votes, per
   orientation and label pair, for the distance between the two axes in
   mm (labelled axis = mean bubble centre, ``subviews.Axis``). Votes within ``AXIS_TOL_MM`` form
   one value; the value with the most views behind it wins, so a break-line view or a view with
   shifted labels is outvoted. A pair whose best values tie is not used (flag
   ``tied_distance_<o>:…``); labels that only tied pairs could place stay out of the frame
   (``tied_labels_<o>:…``), so two buildings drawn with the same labels never merge into one grid.
   Positions follow from the winning distances along a maximum-support spanning tree; the
   smallest position is 0 (origin = the first axis of each orientation, here ``("1", "A")``).
3. Registration, per view and orientation. Each labelled axis gives an offset frame − drawing
   (mm); offsets within ``AXIS_TOL_MM`` form a run. A spacing fit is a translation putting every
   bubbled axis line on a frame axis of its own (within ``AXIS_TOL_MM``; two drawn axes never
   share one frame axis). Runs "look like a break" when they follow each other in drawing order
   with growing offsets (each gap hides a positive length).
   - One run: one piece, translation = mean offset (``labels_and_spacing``).
   - Known labels drawn in the reverse of their frame order: ``view_reversed_against_frame_<o>``
     (a mirrored or rotated view; no translation places it, whatever the spacing says).
   - Exactly one spacing fit: registered by spacing, status ``label_conflict``, flag
     ``axis_label_conflict``, drawn labels kept in ``label_conflicts`` (never corrected). A break
     symbol between the runs does not override the fit; it is reported as
     ``break_symbol_ignored_<o>:<a>-<b>``.
   - Several spacing fits: ``break_or_label_conflict_undecided`` when the runs look like a break,
     else ``labels_contradict_spacing_ambiguous``.
   - No spacing fit and the runs look like a break: one break line per gap, the pieces between
     them. A gap with a break symbol must hide at least ``BREAK_MIN_OMITTED_MM`` (else
     ``break_rejected_<o>:break_symbol_omitted_too_small:<a>-<b>:…``, reported before any axis
     offset: the symbol accounts for it). A gap without one is accepted only when it is the
     orientation's only symbol-less gap, both pieces beside it carry two labels or more, and it
     hides at least the frame's smallest bay in that orientation (and ``BREAK_MIN_OMITTED_MM``).
     The symbol is the patch boundary; without one the whole drawn gap maps nowhere
     (``break_symbol_missing``).
   - Unlabelled axis lines beyond the outermost matched axis, with a break symbol between: the
     outer piece ends at the symbol (flag ``break_beyond_labels_<o>:<label>+`` past the last
     label, ``-`` before the first). No label says what that break omits, so nothing beyond the
     symbol is placed and its lines are no secondary axes. Without a symbol such lines are taken
     as secondary axes: 没有折断符号的单侧无号线和正常次轴区分不开 (a one-sided unlabelled line
     without a break symbol cannot be told from an ordinary secondary axis).
   - A piece on a single label (``label_only``, flag ``single_label_<o>``) counts only when an
     unlabelled line of it lands on a frame axis or on a secondary axis seen in views registered
     on two labels or more; else ``single_label_unconfirmed_<o>:<label>``.
   - Anything else is ``unregistered`` with the most specific reason found, in this order: a
     break symbol hiding too little (above), ``scale_inconsistent_with_frame:<o>:<ratio>`` (three
     labels or more fit the frame exactly at another scale; ratio = frame / drawn distance),
     ``axis_offset_exceeds_tolerance:<label>:<±mm>mm`` (one run of two labels or more places the
     view and the other labelled axes miss their frame axes by less than a break could hide;
     mm = drawn − frame), ``break_rejected_<o>:<conditions>``, else
     ``labels_contradict_spacing_no_fit``.
   A break symbol is one or more break lines parallel to the axes inside the gap: nearly straight
   pieces covering at least ``BREAK_COVER_SHARE`` of the view's labelled axis span in the other
   direction, joined within ``BREAK_JOIN_PAPER_MM``, and a slanted stroke (or chain of strokes)
   that crosses the line by ``BREAK_CROSS_PAPER_MM`` on both sides and starts or ends where a
   straight piece starts or ends. Only entities the reader base gave no role count (dashed beams,
   bars, dimension and axis lines have roles), and the accepted lines must lie at least
   ``BREAK_MIN_BAND_PAPER_MM`` apart across (a symbol is a pair of lines; a single line is not
   taken as one).
   A patch is the product of one X piece and one Y piece; its residual is the largest distance
   between a matched drawn axis and its frame axis. Flags ``unknown_labels_<o>:…`` (labels the
   frame lacks) and ``duplicate_labels_<o>:…`` (a label written on several lines; none of them is
   used) never block registration.
4. Secondary axes: unlabelled axis lines of registered views that reach the view's labelled axis
   span in the other direction (within ``GRID_MARGIN_PAPER_MM``; the short lines of an index
   sketch beside the grid are no axes), in frame mm, farther than ``AXIS_TOL_MM`` from every
   labelled frame axis, clustered within ``AXIS_TOL_MM``.
5. Plan views with no axis label at all whose axis lines are congruent (one translation per
   orientation maps every line of the smaller set onto the other) form their own frame
   ``annex:<drawing_id>`` (status ``own_frame``, basis ``congruent_views``, origin None, axes
   measured from the first line). ``located_in`` stays None: no drawing relates the frames.

Levels (per frame; sources are view titles, column-schedule range texts and note statements)
- A source with a number is ``stated``. Levels are keyed by frame, value (``LEVEL_TOL_M``) and
  nature: ``structural`` (titles, schedules, structural / slab-top notes), ``architectural``
  (``建筑…标高`` notes), ``bottom`` (``…底标高``). Ids: ``lv:<frame>:<value>`` for structural,
  ``lv:<frame>:<value>:<nature>`` otherwise, ``lv:<frame>:name:<name key>`` for an unresolved
  name, ``lv:<frame>:<low>~<high>`` for a range without a level at its lower end.
- A range statement (sloped roof ``22.500-23.000``) attaches to the level equal to its lower end
  (``value_range_m``).
- A default note statement (a slab note's default top elevation, a beam-top note saying
  ``未注明`` / ``未特殊说明`` / ``除注明外``) on a view whose title states one other number keeps
  its level but has status ``contradicts_view_title`` (flag ``view_title_states:<value>``): it
  counts for no support, role or zone.
- A name without a number (``主屋面``) borrows a value only by rule R3: some source of the same
  frame writes exactly this name (``levels.level_name_key``) with a structural number, and all
  such numbers are one value (``borrowed_exact_name``). When no source of the frame writes the
  name, the sources on no registered view (frame None, ``lv:unplaced:…``) lend instead, under the
  same rule and only a number that is already a stated structural level of the borrowing frame.
  A name valued only in another frame stays ``unresolved``
  (``identical_name_valued_in_other_frame_only``), as does anything else; names are never merged
  by likeness and no storey height is inferred.
- Role from the sources' own words: ``foundation`` for bottom levels; a level known only by
  name takes its name's role (``…屋面`` roof, ``基础…`` foundation, ``…楼面`` floor). Otherwise
  ``roof`` when a name or note says ``屋面``; else ``floor`` when a slab plan, column plan or
  foundation plan title, a slab note or a ``楼面`` / ``板面`` note states it; else
  ``member_level`` when only beam-plan titles or beam-top notes state it (crane beam 12.000);
  else None (schedule-only values). A title end with a name takes the name's role first; a
  single-level title saying ``屋面`` / ``楼面`` (``…楼面梁配筋图``) takes that role before its
  view type (range titles never: ``基础顶面至标高-0.050m…`` says nothing about −0.050).
  Room-scoped notes (``卫生间:7.700``) give no role.
- Zones of a level (``zone_ids``): the zones of the views its stated sources sit on (borrowed
  and unresolved references count only when nothing states the level; a level whose sources all
  contradict their view titles has none). An axis-scoped note names the axis rectangle of its
  labels within the patches of its view (created when no zone has it yet, rule
  ``axis_scoped_note``); labels the frame lacks keep the view's zones and flag the source
  ``axis_scope_unknown_labels:…``, and so does a note naming a single axis
  (``axis_scope_single_axis:<label>``). ``zone_status``: ``one`` (``zone_id`` names it),
  ``several``, ``room_only`` (only room-scoped notes place it: the level holds in rooms, not in
  a zone; ``zone_id`` and ``role`` None) or ``none``.
- Datum: ``±0.000相当于…高程X`` statements; ``此标高相当于…高程约X`` checks the level stated just
  before it in the same note item (relative + datum = stated absolute within ``DATUM_TOL_M``).
  Checks and absolute statements are kept without a datum (status ``not_stated``); one written
  in another elevation system than the datum is not compared (``system_matches`` False).
- ``level_statements`` supplied by the caller replace the own note collection; when the own
  collection finds a category the supplied set lacks (``datum``, ``datum_check``,
  ``absolute_elevation``, ``bottom_elevation``, ``beam_top``, ``slab_top``) the skeleton says
  ``injected_statements_missing:<category>`` in its ``flags``.

Views and zones
- Every view of every sheet has a ``ViewRegistration`` (non-plan views ``not_a_plan_view``).
- ``ViewLevel``: the title's level (single, range or none), each end with its level id and status.
- Zones: ``zone:<frame>`` (the rectangle between the frame's outermost axes, widened to take in
  every member its registered views draw) plus ``zone:<frame>:<x0>-<x1>/<y0>-<y1>`` for each
  patch of a registered view that covers at most ``ZONE_MAX_AREA_SHARE`` of the frame's axis
  rectangle (partial plans, break-line patches, axis-scoped titles). A zone says which axes a
  view draws there, not that members stand everywhere in it (29/33 draws 1-2/A-G and 9-10/A-G
  with members only near the corners).

Queries never extrapolate: ``to_frame`` is None inside a break gap, outside the view and for an
unregistered view; ``FramePoint.inside_grid`` is False for a point of the view outside the
patch's grid (titles, notes, tables). Patch edges are matched within ``EDGE_TOL_UNITS``.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
import re
import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass, replace
from types import MappingProxyType
from typing import Any

from .column_schedule import read_column_schedule
from .entities import READER_VERSION, Box, Entity, Sheet, SheetCorrupt, SheetNotFound, layer_role_table, load_sheet
from .levels import LevelEnd, LevelRange, level_name_key
from .marks import parse_mark
from .scale import RATIO_TOLERANCE, UnitFactor, project_unit_factors
from .slab_notes import note_clauses, read_slab_notes
from .subviews import Axis, SubView, split_sheet

SKELETON_VERSION = "skeleton/3"

AXIS_TOL_MM = 1.0  # one drawn axis on one frame axis; design 11.3 allows 1 mm per patch
LEVEL_TOL_M = 0.0005  # half the last digit of a three-decimal elevation (as levels.LevelRange)
DATUM_TOL_M = 0.0005
BREAK_COVER_SHARE = 0.75
BREAK_JOIN_PAPER_MM = 2.0
BREAK_MARGIN_PAPER_MM = 0.5
BREAK_PERPENDICULAR_SLOPE = 0.02
BREAK_OBLIQUE_SHARE = 0.25
BREAK_MIN_PIECE_SHARE = 0.05
BREAK_SKIP_ROLES = frozenset({"axis", "axis_annotation", "dimension"})  # kept for callers; every role is skipped
BREAK_CROSS_PAPER_MM = 0.5
BREAK_MIN_BAND_PAPER_MM = 0.5
BREAK_MIN_OMITTED_MM = 1000.0
SCALE_MISMATCH_RATIO = RATIO_TOLERANCE
GRID_MARGIN_PAPER_MM = 1.0
EDGE_TOL_UNITS = 1e-6
MEMBER_ROLES = frozenset({
    "column", "wall_column", "column_hatch", "beam", "beam_hidden", "wall", "hole", "stair",
    "slab_top_bar", "slab_bottom_bar", "raft", "rebar",
})
ZONE_MAX_AREA_SHARE = 0.5

PLAN_KIND = "plan"
SLAB_VIEW_TYPES = frozenset({"slab_plan", "beam_slab_plan"})
FLOOR_VIEW_TYPES = frozenset({"slab_plan", "beam_slab_plan", "column_plan", "foundation_plan"})
MEMBER_VIEW_TYPES = frozenset({"beam_plan"})
SCHEDULE_VIEW_TYPES = frozenset({"column_schedule"})

STATUS_REGISTERED = "registered"
STATUS_PATCHED = "patched"
STATUS_LABEL_CONFLICT = "label_conflict"
STATUS_OWN_FRAME = "own_frame"
STATUS_UNREGISTERED = "unregistered"
REGISTERED_STATUSES = frozenset({STATUS_REGISTERED, STATUS_PATCHED, STATUS_LABEL_CONFLICT, STATUS_OWN_FRAME})

BASIS_LABELS = "labels_and_spacing"
BASIS_LABEL_ONLY = "label_only"
BASIS_SPACING = "spacing_unique"
BASIS_CONGRUENT = "congruent_views"

FLAG_LABEL_CONFLICT = "axis_label_conflict"
FLAG_BREAK_LINE = "break_line"
FLAG_BREAK_SYMBOL_MISSING = "break_symbol_missing"
FLAG_BREAK_SYMBOL_IGNORED = "break_symbol_ignored"
FLAG_BREAK_BEYOND_LABELS = "break_beyond_labels"
_SYMBOL_TOO_SHORT = "break_symbol_omitted_too_small"

LEVEL_STATED = "stated"
LEVEL_BORROWED = "borrowed_exact_name"
LEVEL_UNRESOLVED = "unresolved"
LEVEL_CONTRADICTS_TITLE = "contradicts_view_title"
VIEW_LEVEL_NONE = "none"

ZONE_ONE = "one"
ZONE_SEVERAL = "several"
ZONE_ROOM_ONLY = "room_only"
ZONE_NONE = "none"

DATUM_STATED = "stated"
DATUM_CONFLICT = "conflict"
DATUM_NOT_STATED = "not_stated"

NATURE_STRUCTURAL = "structural"
NATURE_ARCHITECTURAL = "architectural"
NATURE_BOTTOM = "bottom"
ROLE_FLOOR = "floor"
ROLE_ROOF = "roof"
ROLE_MEMBER = "member_level"
ROLE_FOUNDATION = "foundation"

MAIN_FRAME = "main"
UNPLACED = "unplaced"

_ORIENTATION = {"x": "vertical", "y": "horizontal"}
_SLAB_NATURE = {
    "structural": NATURE_STRUCTURAL,
    "structural_slope": NATURE_STRUCTURAL,
    "slab_top": NATURE_STRUCTURAL,
    "architectural": NATURE_ARCHITECTURAL,
    "architectural_slope": NATURE_ARCHITECTURAL,
}
_NATURE_RANK = {NATURE_STRUCTURAL: 0, NATURE_ARCHITECTURAL: 1, NATURE_BOTTOM: 2}
_ROLE_RANK = (ROLE_ROOF, ROLE_FLOOR, ROLE_MEMBER, ROLE_FOUNDATION)

_NUM = r"(?P<num>[-+]?\d+\.\d+)\s*(?:m|M|米)?"
_SYSTEM = r"(?P<system>(?:\d{2,4})?[\u4e00-\u9fff]{0,10}?高程)"
BOTTOM_RE = re.compile(r"(?P<kind>基础底|基底|承台底|底板底|板底)标高\s*(?:均为|均|为|:)?\s*" + _NUM)
BEAM_TOP_RE = re.compile(r"梁顶(?:结构)?标高\s*(?:均为|均|为|:)?\s*" + _NUM)
DATUM_RE = re.compile(r"±\s*0\.0+\s*(?:m|M|米)?\s*相当于\s*" + _SYSTEM + r"\s*约?\s*(?P<num>\d+(?:\.\d+)?)\s*(?:m|M|米)")
ABS_CHECK_RE = re.compile(r"此标高相当于\s*" + _SYSTEM + r"\s*(?P<approx>约)?\s*(?P<num>[-+]?\d+(?:\.\d+)?)\s*(?:m|M|米)?")
ABS_LEVEL_RE = re.compile(
    r"(?P<subject>[\u4e00-\u9fff]{1,8}?)标高\s*(?:为|:)?\s*(?P<num>[-+]?\d+(?:\.\d+)?)\s*(?:m|M|米)?\s*[(（]\s*"
    + _SYSTEM
    + r"\s*[)）]"
)
FOUNDATION_WORDS = ("基础", "基底", "筏板", "承台", "底板", "柱基")
DEFAULT_CLAUSE_RE = re.compile(r"未(?:特殊|特别|另行)?(?:注明|标注|说明|标明)|除(?:图中|特殊|另行|特别)?(?:注明|标注|说明|标明)")
_AXIS_SCOPE_RE = re.compile(r"(?P<a>[0-9A-Za-z]{1,3}'?)\s*-\s*(?P<b>[0-9A-Za-z]{1,3}'?)\s*轴")
_FORMAL_RE = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")


# --------------------------------------------------------------------------- records


@dataclass(frozen=True)
class AxisSource:
    """A view that draws a frame axis, with the label as drawn there and its label handles."""

    drawing_id: str
    formal_number: str
    view_key: str
    drawn_label: str | None
    handles: tuple[str, ...]


@dataclass(frozen=True)
class FrameAxis:
    """A frame axis: label (None in a frame of unlabelled views), position in mm from the origin,
    the number of registered views drawing it with this label (``views``) and those views."""

    label: str | None
    coord_mm: float
    views: int
    sources: tuple[AxisSource, ...]


@dataclass(frozen=True)
class SecondaryAxis:
    """An unlabelled axis position in the frame and the views drawing a line there."""

    coord_mm: float
    views: int
    sources: tuple[AxisSource, ...]


@dataclass(frozen=True)
class FrameLink:
    """Where a frame sits in another (``x_other = x + tx_mm``). Not produced in this version."""

    frame_id: str
    tx_mm: float
    ty_mm: float
    basis: str


@dataclass(frozen=True)
class Frame:
    """One coordinate system: ``main`` (labelled axes) or ``annex:<drawing_id>`` (congruent
    unlabelled views). ``basis``: ``labelled_axes`` | ``congruent_views``."""

    frame_id: str
    origin: tuple[str, str] | None
    axes_x: tuple[FrameAxis, ...]
    axes_y: tuple[FrameAxis, ...]
    secondary_x: tuple[SecondaryAxis, ...]
    secondary_y: tuple[SecondaryAxis, ...]
    located_in: FrameLink | None
    basis: str
    views: tuple[tuple[str, str], ...]
    flags: tuple[str, ...] = ()

    def axes(self, orientation: str) -> tuple[FrameAxis, ...]:
        return self.axes_x if orientation == "x" else self.axes_y

    def axis(self, label: str, orientation: str) -> FrameAxis | None:
        return next((axis for axis in self.axes(orientation) if axis.label == label), None)

    def coord(self, label: str, orientation: str) -> float | None:
        axis = self.axis(label, orientation)
        return axis.coord_mm if axis is not None else None


@dataclass(frozen=True)
class Patch:
    """One rigid piece of a view: drawing point (x, y) inside ``region`` maps to
    ``(x * mm_per_unit + tx_mm, y * mm_per_unit + ty_mm)`` in ``frame_id``.

    ``matched``: frame axis labels this piece was registered on (X then Y; ``@<mm>`` in a frame of
    unlabelled views). ``drawn_x`` / ``drawn_y``: frame axes the piece draws, the matched ones
    plus unlabelled lines lying on a labelled frame axis (within ``AXIS_TOL_MM``; 18/33 draws axis
    10 without a bubble); ``x_span_mm`` / ``y_span_mm``: their outermost frame coordinates.
    ``basis``: ``labels_and_spacing`` | ``spacing_unique`` | ``congruent_views`` | ``label_only``
    (the weaker of the two orientations, which are kept in ``basis_x`` / ``basis_y``).
    ``grid_box``: the part of ``region`` the view draws as grid, in drawing coordinates: its axis
    lines (out to the bubbles; stub lines not counted) and the members drawn in the patch
    (``MEMBER_ROLES``), widened by ``GRID_MARGIN_PAPER_MM``. Titles, notes and tables lie outside."""

    frame_id: str
    region: Box
    tx_mm: float
    ty_mm: float
    matched: tuple[str, ...]
    residual_mm: float
    basis: str
    mm_per_unit: float
    matched_x: tuple[str, ...] = ()
    matched_y: tuple[str, ...] = ()
    x_span_mm: tuple[float, float] = (0.0, 0.0)
    y_span_mm: tuple[float, float] = (0.0, 0.0)
    residual_x_mm: float = 0.0
    residual_y_mm: float = 0.0
    basis_x: str = ""
    basis_y: str = ""
    drawn_x: tuple[str, ...] = ()
    drawn_y: tuple[str, ...] = ()
    grid_box: Box | None = None

    def contains(self, x: float, y: float, tol: float = 0.0) -> bool:
        x0, y0, x1, y1 = self.region
        return x0 - tol <= x <= x1 + tol and y0 - tol <= y <= y1 + tol

    def inside_grid(self, x: float, y: float) -> bool:
        if self.grid_box is None:
            return False
        x0, y0, x1, y1 = self.grid_box
        return x0 - EDGE_TOL_UNITS <= x <= x1 + EDGE_TOL_UNITS and y0 - EDGE_TOL_UNITS <= y <= y1 + EDGE_TOL_UNITS

    def to_frame(self, x: float, y: float) -> tuple[float, float]:
        return x * self.mm_per_unit + self.tx_mm, y * self.mm_per_unit + self.ty_mm

    def from_frame(self, x_mm: float, y_mm: float) -> tuple[float, float]:
        return (x_mm - self.tx_mm) / self.mm_per_unit, (y_mm - self.ty_mm) / self.mm_per_unit


@dataclass(frozen=True)
class BreakLine:
    """A break between two label runs of one orientation (``x``: the break cuts the X direction).

    ``drawn_gap``: drawing coordinates of the last axis before and the first after; ``band``: the
    drawing coordinates that map nowhere; ``omitted_mm``: the frame length the gap hides.
    ``basis``: ``break_symbol`` (``handles`` = the symbol) | ``axis_gap`` (no symbol found)."""

    orientation: str
    between: tuple[str, str]
    drawn_gap: tuple[float, float]
    band: tuple[float, float]
    omitted_mm: float
    basis: str
    handles: tuple[str, ...]


@dataclass(frozen=True)
class LabelConflict:
    """A bubbled axis line whose drawn label differs from the frame axis it sits on."""

    orientation: str
    drawn_label: str
    frame_label: str
    coord_mm: float
    handles: tuple[str, ...]


@dataclass(frozen=True)
class PlanExtent:
    """What part of the frame a view draws: matched axes, their ranges and the axis-to-axis
    rectangle of each patch (frame mm)."""

    frame_id: str
    x_axes: tuple[str, ...]
    y_axes: tuple[str, ...]
    x_range: tuple[str, str] | None
    y_range: tuple[str, str] | None
    boxes_mm: tuple[Box, ...]
    bbox_mm: Box


@dataclass(frozen=True)
class LevelEndRef:
    """One end of a view's title level. ``end``: ``at`` | ``lower`` | ``upper``. ``value_m`` is
    the written number, or the borrowed one (``borrowed_exact_name``, ``borrowed_from`` = the
    drawings and handles that write the name with the number); None when ``unresolved``."""

    end: str
    written: str
    name: str | None
    value_m: float | None
    level_id: str | None
    status: str
    borrowed_from: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class ViewLevel:
    """The level a view's title gives. ``kind``: ``single`` | ``range`` | ``none``. ``status``:
    ``stated`` | ``borrowed_exact_name`` | ``unresolved`` (the worst end) | ``none``."""

    kind: str
    raw: str | None
    title_handles: tuple[str, ...]
    ends: tuple[LevelEndRef, ...]
    status: str
    scope: str | None = None

    @property
    def level_ids(self) -> tuple[str, ...]:
        return tuple(end.level_id for end in self.ends if end.level_id is not None)


@dataclass(frozen=True)
class ViewRegistration:
    """How one view sits in a frame. ``status``: ``registered`` | ``patched`` | ``label_conflict``
    | ``own_frame`` | ``unregistered`` (``reason`` says why). ``flags``: ``axis_label_conflict``,
    ``break_line``, ``break_symbol_missing``, ``break_symbol_ignored_<o>:<a>-<b>``,
    ``single_label_<o>``, ``unknown_labels_<o>:…``, ``duplicate_labels_<o>:…``,
    ``single_view_frame``. ``residual_mm``: the largest patch residual."""

    drawing_id: str
    formal_number: str
    view_key: str
    view_index: int
    kind: str
    view_type: str | None
    title: str | None
    unit: UnitFactor | None
    frame_id: str | None
    patches: tuple[Patch, ...]
    status: str
    flags: tuple[str, ...]
    reason: str | None
    residual_mm: float | None
    breaks: tuple[BreakLine, ...]
    label_conflicts: tuple[LabelConflict, ...]
    extent: PlanExtent | None
    level: ViewLevel
    zone_ids: tuple[str, ...]

    @property
    def registered(self) -> bool:
        return self.status in REGISTERED_STATUSES

    @property
    def is_plan(self) -> bool:
        return self.kind == PLAN_KIND


@dataclass(frozen=True)
class LevelStatement:
    """An elevation statement from a note, as the skeleton consumes it.

    ``kind``: ``level`` (a relative elevation: ``value_m`` or ``value_range_m``, ``nature``),
    ``datum`` (``absolute_m`` of ±0.000), ``absolute_check`` (the level ``value_m`` stated just
    before ``此标高相当于…`` equals ``absolute_m``), ``absolute`` (an absolute elevation of
    ``subject``). ``view_key`` None for notes shared by the whole sheet. ``scope_kind``:
    ``axis_range`` (``scope_labels``, ``scope_orientation`` ``x``/``y``) | ``room`` | None.
    External statements (the evidence index) use the same shape."""

    kind: str
    drawing_id: str
    formal_number: str
    view_key: str | None
    source_kind: str
    text: str
    handles: tuple[str, ...]
    written: str = ""
    value_m: float | None = None
    value_range_m: tuple[float, float] | None = None
    nature: str | None = None
    role_hint: str | None = None
    scope_kind: str | None = None
    scope_text: str | None = None
    scope_labels: tuple[str, ...] = ()
    scope_orientation: str | None = None
    absolute_m: float | None = None
    system: str | None = None
    approximate: bool = False
    subject: str | None = None
    note_scope: str | None = None


@dataclass(frozen=True)
class LevelSource:
    """One place a level is written. ``source_kind``: ``view_title`` | ``schedule_range`` |
    ``slab_note`` | ``foundation_note`` | ``bottom_note`` | ``beam_note`` (or an external kind).
    Identical writings on one view are one source with all handles (``count`` = how many).
    ``status``: ``stated`` (the number is written here), ``borrowed_exact_name`` (only the name),
    ``unresolved`` (a name without a number that R3 cannot resolve), ``contradicts_view_title``
    (a default note number other than the one its view's title states; counted nowhere).
    ``flags``: ``view_title_states:<value>``, ``axis_scope_unknown_labels:…``,
    ``axis_scope_outside_view:<a>-<b>``."""

    drawing_id: str
    formal_number: str
    view_key: str | None
    source_kind: str
    handles: tuple[str, ...]
    text: str
    written: str
    name: str | None
    value_m: float | None
    value_range_m: tuple[float, float] | None
    nature: str
    role_hint: str | None
    scope_kind: str | None
    scope_text: str | None
    zone_ids: tuple[str, ...]
    status: str
    end: str | None = None
    count: int = 1
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Level:
    """A level of one frame (``frame_id`` None: its sources sit on no registered view).

    ``value_m`` None for an unresolved name or a range on its own. ``support``: drawings writing
    the number (``stated`` sources); ``support_kinds``: their source kinds. ``reason`` explains an
    unresolved level. ``zone_status``: ``one`` (``zone_id`` is the zone), ``several``,
    ``room_only`` (every source placing it on a zone is a room-scoped note, schedule ranges place
    nothing; ``zone_id`` and ``role`` None) or ``none``."""

    level_id: str
    frame_id: str | None
    names: tuple[str, ...]
    value_m: float | None
    value_range_m: tuple[float, float] | None
    nature: str
    role: str | None
    zone_id: str | None
    zone_ids: tuple[str, ...]
    sources: tuple[LevelSource, ...]
    status: str
    support: int = 0
    support_kinds: tuple[str, ...] = ()
    reason: str | None = None
    zone_status: str | None = None

    @property
    def name_keys(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(level_name_key(name) for name in self.names))


@dataclass(frozen=True)
class Zone:
    """A plan zone. ``kind``: ``frame`` (the rectangle between the frame's outermost axes,
    widened to take in every member its registered views draw) or ``axis_rectangle`` (closed
    rectangle between the named axes). ``derived_from``: (rule, drawing_id, formal_number,
    view_key, title or note text) of each view or note that yields it; rules ``partial_plan``,
    ``break_patch``, ``axis_scoped_title``, ``axis_scoped_note``. ``views``: views whose zone list
    names it. A zone records which axes are drawn there, not that members stand all over it."""

    zone_id: str
    frame_id: str
    kind: str
    x_range: tuple[str, str] | None
    y_range: tuple[str, str] | None
    bbox_mm: Box | None
    derived_from: tuple[tuple[str, str, str, str, str], ...]
    views: tuple[tuple[str, str], ...]

    def contains(self, x_mm: float, y_mm: float, tol: float = AXIS_TOL_MM) -> bool:
        if self.bbox_mm is None:
            return True
        x0, y0, x1, y1 = self.bbox_mm
        return x0 - tol <= x_mm <= x1 + tol and y0 - tol <= y_mm <= y1 + tol

    @property
    def area_mm2(self) -> float:
        if self.bbox_mm is None:
            return math.inf
        x0, y0, x1, y1 = self.bbox_mm
        return (x1 - x0) * (y1 - y0)


@dataclass(frozen=True)
class DatumCheck:
    """``此标高相当于…约X``: ``relative_m`` (the level stated just before) + datum =
    ``computed_absolute_m``; ``agrees`` when it equals ``stated_absolute_m`` within ``DATUM_TOL_M``
    (None when either side is unknown or the elevation systems differ). ``system_matches``: the
    check's system names the datum's (None when either is unnamed)."""

    drawing_id: str
    formal_number: str
    handles: tuple[str, ...]
    text: str
    relative_m: float | None
    stated_absolute_m: float
    computed_absolute_m: float | None
    approximate: bool
    system: str | None
    agrees: bool | None
    system_matches: bool | None = None


@dataclass(frozen=True)
class AbsoluteStatement:
    """An absolute elevation written for something (``室外地坪``); ``relative_m`` is derived when
    the datum is stated in the same elevation system (``system_matches`` as in ``DatumCheck``)."""

    drawing_id: str
    formal_number: str
    handles: tuple[str, ...]
    text: str
    subject: str | None
    absolute_m: float
    system: str | None
    relative_m: float | None
    system_matches: bool | None = None


@dataclass(frozen=True)
class Datum:
    """±0.000 = ``absolute_m`` in ``system``. ``status``: ``stated`` | ``conflict`` (several
    values, ``absolute_m`` None) | ``not_stated`` (checks or absolute statements without any
    ``±0.000相当于…``; ``absolute_m`` None). ``sources``: (drawing_id, formal_number, handles, text)."""

    relative_m: float
    absolute_m: float | None
    system: str | None
    status: str
    sources: tuple[tuple[str, str, tuple[str, ...], str], ...]
    checks: tuple[DatumCheck, ...]
    absolute_statements: tuple[AbsoluteStatement, ...]


@dataclass(frozen=True)
class ScheduleFrame:
    """Which frame a column schedule's ranges belong to: the frame whose column plans draw the
    most of its row marks, when that is at least half of them and more than any other frame."""

    drawing_id: str
    formal_number: str
    view_key: str
    frame_id: str | None
    marks: tuple[str, ...]
    drawn: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class FramePoint:
    """A drawing point in frame mm. ``inside_grid``: the point lies in the patch's grid
    (``Patch.grid_box``); False for titles, notes and tables of the view."""

    frame_id: str
    x_mm: float
    y_mm: float
    patch_index: int
    inside_grid: bool = True


@dataclass(frozen=True)
class GridRef:
    """Nearest labelled axes (signed offset = point − axis) and the bay the point lies in (None
    outside the outermost axes). ``text``: ``3+1200/C-500``."""

    frame_id: str
    x_label: str | None
    x_offset_mm: float | None
    y_label: str | None
    y_offset_mm: float | None
    bay_x: tuple[str, str] | None
    bay_y: tuple[str, str] | None
    text: str


@dataclass(frozen=True)
class ProjectSkeleton:
    """The project skeleton. ``registrations`` covers every view of every sheet in drawing order.
    ``flags``: ``duplicate_formal_number:<number>`` (lookups by that number fail; use the drawing
    id) and ``injected_statements_missing:<category>``."""

    fingerprint: str
    frames: tuple[Frame, ...]
    registrations: tuple[ViewRegistration, ...]
    levels: tuple[Level, ...]
    zones: tuple[Zone, ...]
    datum: Datum | None
    schedules: tuple[ScheduleFrame, ...]
    missing_sheets: tuple[tuple[str, str], ...] = ()
    reader_version: str = READER_VERSION
    skeleton_version: str = SKELETON_VERSION
    flags: tuple[str, ...] = ()
    _index: Mapping[str, Mapping[Any, Any]] = field(default_factory=dict, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        views: dict[tuple[str, str], ViewRegistration] = {}
        numbered: dict[tuple[str, str], set[str]] = {}
        for registration in self.registrations:
            key = (registration.drawing_id, registration.view_key)
            if key in views:
                raise ValueError(f"two registrations of view {key}")
            views[key] = registration
            numbered.setdefault((registration.formal_number, registration.view_key), set()).add(registration.drawing_id)
        for (number, view_key), drawing_ids in numbered.items():
            if len(drawing_ids) == 1 and (number, view_key) not in views:
                views[(number, view_key)] = views[(next(iter(drawing_ids)), view_key)]
        index = {
            "views": views,
            "frames": {frame.frame_id: frame for frame in self.frames},
            "levels": {level.level_id: level for level in self.levels},
            "zones": {zone.zone_id: zone for zone in self.zones},
        }
        object.__setattr__(self, "_index", MappingProxyType({name: MappingProxyType(table) for name, table in index.items()}))

    def __getstate__(self) -> dict[str, Any]:
        return {item.name: getattr(self, item.name) for item in fields(self) if item.init}

    def __setstate__(self, state: Mapping[str, Any]) -> None:
        for name, value in state.items():
            object.__setattr__(self, name, value)
        self.__post_init__()

    # ---------------------------------------------------------------- lookups

    def frame(self, frame_id: str) -> Frame | None:
        return self._index["frames"].get(frame_id)

    def level(self, level_id: str) -> Level | None:
        return self._index["levels"].get(level_id)

    def zone(self, zone_id: str) -> Zone | None:
        return self._index["zones"].get(zone_id)

    def registration(self, drawing_id: str, view_key: str) -> ViewRegistration:
        """The view's registration (``drawing_id`` may also be the formal number); KeyError if unknown."""

        found = self._index["views"].get((drawing_id, view_key))
        if found is None:
            raise KeyError((drawing_id, view_key))
        return found

    # ---------------------------------------------------------------- coordinates

    def to_frame(self, drawing_id: str, view_key: str, x: float, y: float) -> FramePoint | None:
        """Drawing point → frame mm; None for an unregistered view, a break gap or outside the view.
        ``inside_grid`` False: the view draws the point outside its grid (title, notes, tables)."""

        registration = self._index["views"].get((drawing_id, view_key))
        if registration is None or not registration.registered or registration.frame_id is None:
            return None
        for position, patch in enumerate(registration.patches):
            if patch.contains(x, y, EDGE_TOL_UNITS):
                x_mm, y_mm = patch.to_frame(x, y)
                return FramePoint(registration.frame_id, x_mm, y_mm, position, patch.inside_grid(x, y))
        return None

    def from_frame(self, frame_id: str, x_mm: float, y_mm: float, drawing_id: str, view_key: str) -> tuple[float, float] | None:
        """Frame mm → drawing point of the view; None when the view does not draw that place."""

        registration = self._index["views"].get((drawing_id, view_key))
        if registration is None or not registration.registered or registration.frame_id != frame_id:
            return None
        for patch in registration.patches:
            x, y = patch.from_frame(x_mm, y_mm)
            if patch.contains(x, y, EDGE_TOL_UNITS):
                return x, y
        return None

    def grid_ref(self, frame_id: str, x_mm: float, y_mm: float) -> GridRef:
        frame = self._index["frames"].get(frame_id)
        if frame is None:
            raise KeyError(frame_id)
        x_label, x_offset, bay_x = _nearest_axis(frame.axes_x, x_mm)
        y_label, y_offset, bay_y = _nearest_axis(frame.axes_y, y_mm)
        return GridRef(frame_id, x_label, x_offset, y_label, y_offset, bay_x, bay_y, _grid_text(x_label, x_offset, y_label, y_offset))

    def zones_at(self, frame_id: str, x_mm: float, y_mm: float, *, tol: float = AXIS_TOL_MM) -> tuple[str, ...]:
        """Zones of the frame containing the point (within ``tol`` mm), most specific first, the
        whole frame last; () for a point outside the frame zone."""

        found = [zone for zone in self.zones if zone.frame_id == frame_id and zone.contains(x_mm, y_mm, tol)]
        if not any(zone.kind == "frame" for zone in found):
            return ()
        found.sort(key=lambda zone: (zone.kind == "frame", zone.area_mm2, zone.zone_id))
        return tuple(zone.zone_id for zone in found)

    # ---------------------------------------------------------------- levels and views

    def levels_named(self, name: str, *, zone_id: str | None = None) -> tuple[Level, ...]:
        """Levels written with exactly this name (``level_name_key``), optionally only those whose
        zones meet ``zone_id``."""

        key = level_name_key(name)
        found = [level for level in self.levels if key and key in level.name_keys]
        if zone_id is not None:
            found = [level for level in found if any(self._zones_meet(zone_id, other) for other in level.zone_ids)]
        return tuple(found)

    def views_at(
        self, *, level_id: str | None = None, zone_id: str | None = None, view_type: str | None = None
    ) -> tuple[ViewRegistration, ...]:
        """Views whose title level names ``level_id`` (either end of a range), whose drawn extent
        meets ``zone_id``, and of ``view_type``; filters combine."""

        found = []
        for registration in self.registrations:
            if view_type is not None and registration.view_type != view_type:
                continue
            if level_id is not None and level_id not in registration.level.level_ids:
                continue
            if zone_id is not None and not self._view_meets_zone(registration, zone_id):
                continue
            found.append(registration)
        return tuple(found)

    def _zones_meet(self, zone_a: str, zone_b: str) -> bool:
        a, b = self._index["zones"].get(zone_a), self._index["zones"].get(zone_b)
        if a is None or b is None or a.frame_id != b.frame_id:
            return False
        if a.bbox_mm is None or b.bbox_mm is None:
            return True
        return _boxes_overlap(a.bbox_mm, b.bbox_mm)

    def _view_meets_zone(self, registration: ViewRegistration, zone_id: str) -> bool:
        zone = self._index["zones"].get(zone_id)
        if zone is None or registration.extent is None or registration.frame_id != zone.frame_id:
            return False
        if zone.bbox_mm is None:
            return True
        return any(_boxes_overlap(box, zone.bbox_mm) for box in registration.extent.boxes_mm)

    # ---------------------------------------------------------------- export

    def to_dict(self) -> dict[str, Any]:
        return {
            "fingerprint": self.fingerprint,
            "reader_version": self.reader_version,
            "skeleton_version": self.skeleton_version,
            "frames": [_plain(frame) for frame in self.frames],
            "registrations": [_plain(registration) for registration in self.registrations],
            "levels": [_plain(level) for level in self.levels],
            "zones": [_plain(zone) for zone in self.zones],
            "datum": _plain(self.datum),
            "schedules": [_plain(schedule) for schedule in self.schedules],
            "missing_sheets": [list(item) for item in self.missing_sheets],
            "flags": list(self.flags),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# --------------------------------------------------------------------------- entry points


def skeleton_cache_key(port: Any, *, level_statements: Sequence[LevelStatement] | None = None) -> tuple[Any, ...]:
    """In-process cache key for the skeleton of ``port``: library versions, the active layer-role
    table, every sheet's token and, when given, a digest of the injected ``level_statements``."""

    key = (READER_VERSION, SKELETON_VERSION, _roles_digest(layer_role_table()))
    key += tuple((drawing_id, port.cache_token(drawing_id)) for drawing_id in port.drawing_ids())
    if level_statements is not None:
        key += (("level_statements", _statements_digest(level_statements)),)
    return key


def build_skeleton(port: Any, *, level_statements: Sequence[LevelStatement] | None = None) -> ProjectSkeleton:
    """Read every sheet behind ``port`` and build the skeleton.

    ``level_statements``: note statements supplied by the caller (the evidence index); they replace
    the skeleton's own note collection (:func:`collect_level_statements`) as a whole, also where
    the supplied set has nothing (no datum, no bottom elevation). The own collection still runs to
    compare: each category it finds and the supplied set lacks is flagged
    ``injected_statements_missing:<category>`` on the skeleton. View titles and column-schedule
    ranges are always read here. A sheet that cannot be loaded is listed in ``missing_sheets``."""

    sheets: list[Sheet] = []
    missing: list[tuple[str, str]] = []
    for drawing_id in port.drawing_ids():
        try:
            sheets.append(load_sheet(port, drawing_id))
        except (SheetNotFound, SheetCorrupt) as error:
            missing.append((drawing_id, type(error).__name__))
    return skeleton_from_sheets(sheets, level_statements=level_statements, missing_sheets=missing)


def skeleton_from_sheets(
    sheets: Iterable[Sheet],
    *,
    units: Mapping[tuple[str, str], UnitFactor] | None = None,
    level_statements: Sequence[LevelStatement] | None = None,
    missing_sheets: Iterable[tuple[str, str]] = (),
) -> ProjectSkeleton:
    """The skeleton of loaded sheets. ``units`` defaults to ``project_unit_factors`` over every view.
    The same sheet passed twice counts once; two different sheets with one drawing id (different
    objects without a common revision) raise ``ValueError``. ``level_statements``: see
    :func:`build_skeleton`."""

    unique: dict[str, Sheet] = {}
    for sheet in sheets:
        known = unique.setdefault(sheet.drawing_id, sheet)
        if known is not sheet and not (known.source_revision and known.source_revision == sheet.source_revision):
            raise ValueError(f"two different sheets with drawing id {sheet.drawing_id!r}")
    ordered = sorted(unique.values(), key=_sheet_key)
    views = [view for sheet in ordered for view in split_sheet(sheet).views]
    if units is None:
        units = project_unit_factors(views)
    registry = _Registry(views, units)
    frames = registry.build()
    zones, view_zones = _zones(frames, registry)
    flags = [
        f"duplicate_formal_number:{number}"
        for number, count in sorted(Counter(sheet.formal_number for sheet in ordered if sheet.formal_number).items())
        if count > 1
    ]
    external = level_statements is not None
    own = collect_level_statements(views)
    if level_statements is None:
        level_statements = own
    else:
        lacking = sorted(_statement_categories(own) - _statement_categories(level_statements))
        flags.extend(f"injected_statements_missing:{category}" for category in lacking)
    schedules, schedule_frames = _schedule_frames(views, registry)
    levels, view_levels, note_zones = _level_table(views, registry, view_zones, schedule_frames, level_statements)
    zones = _merge_zones(frames, zones, note_zones)
    datum = _datum(level_statements)
    registrations = tuple(registry.record(view, view_zones, view_levels) for view in views)
    zones = _zones_with_views(zones, registrations)
    missing = tuple(sorted((str(a), str(b)) for a, b in missing_sheets))
    fingerprint = _fingerprint(ordered, level_statements, missing, units, external=external)
    return ProjectSkeleton(
        fingerprint=fingerprint,
        frames=tuple(frames),
        registrations=registrations,
        levels=levels,
        zones=zones,
        datum=datum,
        schedules=schedules,
        missing_sheets=missing,
        flags=tuple(flags),
    )


def _statement_categories(statements: Iterable[LevelStatement]) -> set[str]:
    found: set[str] = set()
    for statement in statements:
        if statement.kind == "datum":
            found.add("datum")
        elif statement.kind == "absolute_check":
            found.add("datum_check")
        elif statement.kind == "absolute":
            found.add("absolute_elevation")
        elif statement.kind == "level":
            if statement.nature == NATURE_BOTTOM:
                found.add("bottom_elevation")
            elif statement.source_kind == "beam_note":
                found.add("beam_top")
            elif statement.source_kind == "slab_note":
                found.add("slab_top")
    return found


# --------------------------------------------------------------------------- small helpers


def _vid(view: SubView) -> tuple[str, str]:
    return (view.drawing_id, view.key)


def _sheet_key(sheet: Sheet) -> tuple[Any, ...]:
    match = _FORMAL_RE.match(sheet.formal_number or "")
    if match:
        return (0, int(match.group(1)), int(match.group(2)), sheet.drawing_id)
    return (1, 0, 0, sheet.formal_number or "", sheet.drawing_id)


def _label_key(label: str | None) -> tuple[Any, ...]:
    if label is None:
        return ((2, 0, ""),)
    return tuple((0, int(part), "") if part.isdigit() else (1, 0, part) for part in re.findall(r"\d+|\D+", label))


def _clusters(values: Sequence[float], tol: float) -> list[list[int]]:
    """Indices grouped by single linkage on sorted values (gap > tol starts a new group)."""

    order = sorted(range(len(values)), key=lambda index: (values[index], index))
    groups: list[list[int]] = []
    for index in order:
        if groups and values[index] - values[groups[-1][-1]] <= tol:
            groups[-1].append(index)
        else:
            groups.append([index])
    return groups


def _near(sorted_values: Sequence[float], value: float) -> float:
    if not sorted_values:
        return math.inf
    position = bisect.bisect_left(sorted_values, value)
    best = math.inf
    for index in (position - 1, position):
        if 0 <= index < len(sorted_values):
            best = min(best, abs(sorted_values[index] - value))
    return best


def _proven(unit: UnitFactor | None) -> bool:
    return unit is not None and bool(getattr(unit, "proven", False)) and unit.mm_per_unit is not None and unit.mm_per_unit > 0


def _boxes_overlap(a: Box, b: Box, tol: float = AXIS_TOL_MM) -> bool:
    """Positive-area intersection (touching edges do not count)."""

    return min(a[2], b[2]) - max(a[0], b[0]) > tol and min(a[3], b[3]) - max(a[1], b[1]) > tol


def _box_inside(inner: Box, outer: Box, tol: float = AXIS_TOL_MM) -> bool:
    return inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol


def _value_text(value: float) -> str:
    text = f"{value:.3f}"
    return "0.000" if text == "-0.000" else text


def _nearest_axis(axes: Sequence[FrameAxis], coord: float) -> tuple[str | None, float | None, tuple[str, str] | None]:
    labelled = [axis for axis in axes if axis.label is not None]
    pool = labelled or list(axes)
    if not pool:
        return None, None, None
    best = min(pool, key=lambda axis: (abs(coord - axis.coord_mm), axis.coord_mm))
    label = best.label if best.label is not None else f"@{round(best.coord_mm)}"
    bay = None
    ordered = sorted(pool, key=lambda axis: axis.coord_mm)
    for left, right in zip(ordered, ordered[1:]):
        if left.coord_mm - AXIS_TOL_MM <= coord <= right.coord_mm + AXIS_TOL_MM:
            bay = (left.label or f"@{round(left.coord_mm)}", right.label or f"@{round(right.coord_mm)}")
            if coord <= right.coord_mm - AXIS_TOL_MM or right is ordered[-1]:
                break
    return label, coord - best.coord_mm, bay


def _grid_text(x_label: str | None, x_offset: float | None, y_label: str | None, y_offset: float | None) -> str:
    def part(label: str | None, offset: float | None) -> str:
        if label is None or offset is None:
            return "?"
        rounded = round(offset)
        if rounded == 0:
            return label
        return f"{label}{'+' if rounded > 0 else '-'}{abs(rounded)}"

    return f"{part(x_label, x_offset)}/{part(y_label, y_offset)}"


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if math.isinf(value) or math.isnan(value):
            return str(value)
        rounded = round(value, 4)
        return 0.0 if rounded == 0 else rounded
    if isinstance(value, UnitFactor):
        return {
            "status": value.status,
            "mm_per_unit": _plain(value.mm_per_unit),
            "basis": list(value.basis),
            "reasons": list(value.reasons),
        }
    if is_dataclass(value):
        out = {item.name: _plain(getattr(value, item.name)) for item in fields(value) if not item.name.startswith("_")}
        if isinstance(value, ViewLevel):
            out["level_ids"] = list(value.level_ids)
        return out
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return str(value)


# --------------------------------------------------------------------------- registration


@dataclass(frozen=True)
class _Piece:
    """One patch along one orientation: drawing coordinates ``lo``..``hi`` map by ``t_mm``."""

    lo: float
    hi: float
    t_mm: float
    pairs: tuple[tuple[str, float, Axis], ...]  # (frame label, frame mm, drawn axis)
    residual_mm: float
    basis: str


@dataclass(frozen=True)
class _Orient:
    pieces: tuple[_Piece, ...] = ()
    breaks: tuple[BreakLine, ...] = ()
    conflicts: tuple[LabelConflict, ...] = ()
    flags: tuple[str, ...] = ()
    reason: str | None = None


@dataclass
class _Result:
    frame_id: str | None
    status: str
    reason: str | None = None
    x: _Orient | None = None
    y: _Orient | None = None
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Symbol:
    band: tuple[float, float]
    handles: tuple[str, ...]


class _Registry:
    """Frames and per-view registration (internal; the result is plain records)."""

    def __init__(self, views: Sequence[SubView], units: Mapping[tuple[str, str], UnitFactor]) -> None:
        self.views = list(views)
        self.units = units
        self.results: dict[tuple[str, str], _Result] = {}
        self.frames: list[Frame] = []
        self.patches: dict[tuple[str, str], tuple[Patch, ...]] = {}
        self.member_extent: dict[str, Box] = {}

    def unit(self, view: SubView) -> UnitFactor | None:
        return self.units.get(_vid(view))

    def factor(self, view: SubView) -> float:
        unit = self.unit(view)
        assert unit is not None and unit.mm_per_unit is not None
        return float(unit.mm_per_unit)

    # ---------------------------------------------------------------- build

    def build(self) -> list[Frame]:
        labelled: list[SubView] = []
        unlabelled: list[SubView] = []
        for view in self.views:
            if view.kind != PLAN_KIND:
                self.results[_vid(view)] = _Result(None, STATUS_UNREGISTERED, "not_a_plan_view")
                continue
            unit = self.unit(view)
            if not _proven(unit):
                reasons = ",".join(unit.reasons) if unit is not None and unit.reasons else ""
                self.results[_vid(view)] = _Result(None, STATUS_UNREGISTERED, "unit_unresolved" + (f":{reasons}" if reasons else ""))
                continue
            has_x, has_y = bool(view.axis_table("vertical")), bool(view.axis_table("horizontal"))
            if has_x or has_y:
                labelled.append(view)
            elif _lines(view, "x") and _lines(view, "y"):
                unlabelled.append(view)
            else:
                self.results[_vid(view)] = _Result(None, STATUS_UNREGISTERED, "no_axes")
        if labelled:
            self._labelled_frame(labelled)
        self._annex_frames(unlabelled)
        return self.frames

    def _labelled_frame(self, views: Sequence[SubView]) -> None:
        positions: dict[str, dict[str, float]] = {}
        flags: list[str] = []
        for orientation in ("x", "y"):
            positions[orientation], found = self._consensus(views, orientation)
            flags.extend(found)
        oriented: dict[tuple[str, str], tuple[_Orient, _Orient]] = {}
        for view in views:
            f = self.factor(view)
            oriented[_vid(view)] = (_register_axis(view, "x", f, positions["x"]), _register_axis(view, "y", f, positions["y"]))
            self._record_main(view, *oriented[_vid(view)])
        firm = [
            view for view in views
            if self.results[_vid(view)].frame_id == MAIN_FRAME
            and all(piece.basis != BASIS_LABEL_ONLY for orient in oriented[_vid(view)] for piece in orient.pieces)
        ]
        references = {
            orientation: sorted([*positions[orientation].values(), *(axis.coord_mm for axis in self._secondary(firm, orientation, positions[orientation]))])
            for orientation in ("x", "y")
        }
        for view in views:
            x, y = oriented[_vid(view)]
            f = self.factor(view)
            self._record_main(view, _confirm_single(view, "x", f, x, references["x"]), _confirm_single(view, "y", f, y, references["y"]))
        members = [view for view in views if self.results[_vid(view)].frame_id == MAIN_FRAME]
        axes = {}
        for orientation in ("x", "y"):
            axes[orientation] = self._frame_axes(members, orientation, positions[orientation])
        secondary = {orientation: self._secondary(members, orientation, positions[orientation]) for orientation in ("x", "y")}
        origin = None
        if axes["x"] and axes["y"]:
            origin = (axes["x"][0].label, axes["y"][0].label)
        self.frames.append(
            Frame(
                frame_id=MAIN_FRAME,
                origin=origin,
                axes_x=axes["x"],
                axes_y=axes["y"],
                secondary_x=secondary["x"],
                secondary_y=secondary["y"],
                located_in=None,
                basis="labelled_axes",
                views=tuple(_vid(view) for view in members),
                flags=tuple(flags),
            )
        )
        for view in members:
            self.patches[_vid(view)] = self._patches(view, MAIN_FRAME)

    def _record_main(self, view: SubView, x: _Orient, y: _Orient) -> None:
        reason = x.reason or y.reason
        if reason:
            self.results[_vid(view)] = _Result(None, STATUS_UNREGISTERED, reason, x, y, x.flags + y.flags)
            return
        if x.conflicts or y.conflicts:
            status = STATUS_LABEL_CONFLICT
        elif len(x.pieces) > 1 or len(y.pieces) > 1:
            status = STATUS_PATCHED
        else:
            status = STATUS_REGISTERED
        self.results[_vid(view)] = _Result(MAIN_FRAME, status, None, x, y, x.flags + y.flags)

    def _consensus(self, views: Sequence[SubView], orientation: str) -> tuple[dict[str, float], list[str]]:
        votes: dict[tuple[str, str], list[tuple[float, int]]] = {}
        occurrences: Counter[str] = Counter()
        for position, view in enumerate(views):
            f = self.factor(view)
            table = view.axis_table(_ORIENTATION[orientation])
            labels = sorted(table, key=_label_key)
            occurrences.update(labels)
            for index, first in enumerate(labels):
                for second in labels[index + 1:]:
                    votes.setdefault((first, second), []).append(((table[second] - table[first]) * f, position))
        edges: dict[tuple[str, str], tuple[float, int]] = {}
        tied: list[tuple[str, str]] = []
        for pair, items in votes.items():
            values = [value for value, _ in items]
            scored = sorted(
                (
                    (len({items[index][1] for index in group}), statistics.median(values[index] for index in group))
                    for group in _clusters(values, AXIS_TOL_MM)
                ),
                key=lambda item: (-item[0], item[1]),
            )
            if len(scored) > 1 and scored[1][0] == scored[0][0]:
                tied.append(pair)
                continue
            edges[pair] = (scored[0][1], scored[0][0])
        if not occurrences:
            return {}, []
        order = sorted(occurrences, key=lambda label: (-occurrences[label], _label_key(label)))
        placed: dict[str, float] = {order[0]: 0.0}
        while True:
            choice: tuple[tuple[Any, ...], str, str, float] | None = None
            for (first, second), (distance, support) in edges.items():
                if (first in placed) == (second in placed):
                    continue
                new = second if first in placed else first
                key = (-support, _label_key(new), _label_key(first), _label_key(second))
                if choice is None or key < choice[0]:
                    choice = (key, first, second, distance)
            if choice is None:
                break
            _, first, second, distance = choice
            if first in placed:
                placed[second] = placed[first] + distance
            else:
                placed[first] = placed[second] - distance
        shift = min(placed.values())
        positions = {label: value - shift for label, value in placed.items()}
        flags = [
            f"inconsistent_distance_{orientation}:{first}-{second}"
            for (first, second), (distance, _) in sorted(edges.items(), key=lambda item: (_label_key(item[0][0]), _label_key(item[0][1])))
            if first in positions and second in positions and abs(positions[second] - positions[first] - distance) > AXIS_TOL_MM
        ]
        if tied:
            pairs = sorted(tied, key=lambda pair: (_label_key(pair[0]), _label_key(pair[1])))
            flags.append(f"tied_distance_{orientation}:{','.join(f'{first}-{second}' for first, second in pairs)}")
        dropped = sorted(set(occurrences) - set(positions), key=_label_key)
        contested = [label for label in dropped if any(label in pair for pair in tied)]
        isolated = [label for label in dropped if label not in contested]
        if contested:
            flags.append(f"tied_labels_{orientation}:{','.join(contested)}")
        if isolated:
            flags.append(f"disconnected_labels_{orientation}:{','.join(isolated)}")
        return positions, flags

    def _frame_axes(self, members: Sequence[SubView], orientation: str, positions: Mapping[str, float]) -> tuple[FrameAxis, ...]:
        sources: dict[str, list[AxisSource]] = {label: [] for label in positions}
        for view in members:
            result = self.results[_vid(view)]
            orient = result.x if orientation == "x" else result.y
            assert orient is not None
            seen: set[str] = set()
            for piece in orient.pieces:
                for label, _, axis in piece.pairs:
                    if axis.label != label or label in seen:
                        continue
                    seen.add(label)
                    sources[label].append(AxisSource(view.drawing_id, view.sheet.formal_number, view.key, axis.label, axis.label_handles))
        ordered = sorted(positions, key=lambda label: (positions[label], _label_key(label)))
        return tuple(FrameAxis(label, positions[label], len(sources[label]), tuple(sources[label])) for label in ordered)

    def _secondary(self, members: Sequence[SubView], orientation: str, positions: Mapping[str, float]) -> tuple[SecondaryAxis, ...]:
        labelled = sorted(positions.values())
        found: list[tuple[float, AxisSource]] = []
        for view in members:
            result = self.results[_vid(view)]
            orient = result.x if orientation == "x" else result.y
            assert orient is not None
            f = self.factor(view)
            across = [axis.coord for axis in _lines(view, "y" if orientation == "x" else "x", include_stubs=True) if axis.label]
            margin = GRID_MARGIN_PAPER_MM * (view.sheet.paper_scale or 1.0)
            for axis in _lines(view, orientation, include_stubs=True):
                if axis.label:
                    continue
                if across and (min(axis.extent) > max(across) + margin or max(axis.extent) < min(across) - margin):
                    continue
                piece = next((piece for piece in orient.pieces if piece.lo <= axis.coord <= piece.hi), None)
                if piece is None:
                    continue
                coord = axis.coord * f + piece.t_mm
                if _near(labelled, coord) <= AXIS_TOL_MM:
                    continue
                found.append((coord, AxisSource(view.drawing_id, view.sheet.formal_number, view.key, None, axis.line_handles)))
        out: list[SecondaryAxis] = []
        for group in _clusters([coord for coord, _ in found], AXIS_TOL_MM):
            coords = [found[index][0] for index in group]
            sources = sorted((found[index][1] for index in group), key=lambda source: (source.drawing_id, source.view_key, source.handles))
            views = {(source.drawing_id, source.view_key) for source in sources}
            out.append(SecondaryAxis(statistics.median(coords), len(views), tuple(sources)))
        return tuple(out)

    def _annex_frames(self, views: Sequence[SubView]) -> None:
        def size(view: SubView) -> int:
            return len(_lines(view, "x")) + len(_lines(view, "y"))

        order = {(_vid(view)): position for position, view in enumerate(self.views)}
        candidates = sorted(views, key=lambda view: (-size(view), order[_vid(view)]))
        groups: list[list[tuple[SubView, float, float]]] = []
        for view in candidates:
            f = self.factor(view)
            xs = [axis.coord * f for axis in _lines(view, "x")]
            ys = [axis.coord * f for axis in _lines(view, "y")]
            placed = False
            for group in groups:
                reference = group[0][0]
                fr = self.factor(reference)
                tx = _congruent(xs, [axis.coord * fr for axis in _lines(reference, "x")])
                ty = _congruent(ys, [axis.coord * fr for axis in _lines(reference, "y")])
                if tx is not None and ty is not None:
                    group.append((view, tx, ty))
                    placed = True
                    break
            if not placed:
                groups.append([(view, 0.0, 0.0)])
        used: Counter[str] = Counter()
        built: list[tuple[int, Frame, list[tuple[SubView, float, float]]]] = []
        for group in groups:
            reference = group[0][0]
            fr = self.factor(reference)
            min_x = min(axis.coord for axis in _lines(reference, "x")) * fr
            min_y = min(axis.coord for axis in _lines(reference, "y")) * fr
            used[reference.drawing_id] += 1
            frame_id = f"annex:{reference.drawing_id}" + (f":{used[reference.drawing_id]}" if used[reference.drawing_id] > 1 else "")
            members = sorted(group, key=lambda item: order[_vid(item[0])])
            axes = {}
            for orientation, shift, index in (("x", min_x, 1), ("y", min_y, 2)):
                points: list[tuple[float, AxisSource]] = []
                for view, tx, ty in members:
                    f = self.factor(view)
                    t = (tx if orientation == "x" else ty) - shift
                    for axis in _lines(view, orientation):
                        points.append((axis.coord * f + t, AxisSource(view.drawing_id, view.sheet.formal_number, view.key, None, axis.line_handles)))
                frame_axes = []
                for cluster in _clusters([coord for coord, _ in points], AXIS_TOL_MM):
                    coords = [points[item][0] for item in cluster]
                    sources = sorted((points[item][1] for item in cluster), key=lambda source: (source.drawing_id, source.view_key, source.handles))
                    views_here = {(source.drawing_id, source.view_key) for source in sources}
                    frame_axes.append(FrameAxis(None, statistics.median(coords), len(views_here), tuple(sources)))
                axes[orientation] = tuple(frame_axes)
            frame = Frame(
                frame_id=frame_id,
                origin=None,
                axes_x=axes["x"],
                axes_y=axes["y"],
                secondary_x=(),
                secondary_y=(),
                located_in=None,
                basis=BASIS_CONGRUENT,
                views=tuple(_vid(view) for view, _, _ in members),
                flags=("single_view_frame",) if len(members) == 1 else (),
            )
            built.append((order[_vid(members[0][0])], frame, members))
            for view, tx, ty in members:
                x = _annex_orient(view, "x", self.factor(view), tx - min_x, frame.axes_x)
                y = _annex_orient(view, "y", self.factor(view), ty - min_y, frame.axes_y)
                self.results[_vid(view)] = _Result(frame_id, STATUS_OWN_FRAME, None, x, y, frame.flags)
        for _, frame, members in sorted(built, key=lambda item: item[0]):
            self.frames.append(frame)
            for view, _, _ in members:
                self.patches[_vid(view)] = self._patches(view, frame.frame_id)

    # ---------------------------------------------------------------- records

    def _drawn(self, view: SubView, frame: Frame, orientation: str, piece: _Piece) -> tuple[tuple[str, ...], list[float]]:
        """Frame axes one piece draws and their coordinates (see ``Patch.drawn_x``)."""

        if frame.origin is None:
            pairs = sorted(piece.pairs, key=lambda pair: pair[1])
            return tuple(label for label, _, _ in pairs), [coord for _, coord, _ in pairs]
        axes = frame.axes(orientation)
        values = sorted(axis.coord_mm for axis in axes)
        found = {label for label, _, _ in piece.pairs}
        f = self.factor(view)
        for axis in _lines(view, orientation):
            if axis.label or not piece.lo <= axis.coord <= piece.hi:
                continue
            coord = axis.coord * f + piece.t_mm
            if _near(values, coord) <= AXIS_TOL_MM:
                found.add(min(axes, key=lambda item: abs(item.coord_mm - coord)).label or "")
        drawn = [axis for axis in axes if axis.label in found]
        return tuple(axis.label or "" for axis in drawn), [axis.coord_mm for axis in drawn]

    def _patches(self, view: SubView, frame_id: str) -> tuple[Patch, ...]:
        result = self.results[_vid(view)]
        assert result.x is not None and result.y is not None
        f = self.factor(view)
        frame = next(item for item in self.frames if item.frame_id == frame_id)
        x0, y0, x1, y1 = view.bbox
        lines = _lines(view, "x") + _lines(view, "y")
        members = [entity.bbox for entity in view.entities if entity.role in MEMBER_ROLES and not entity.text]
        margin = GRID_MARGIN_PAPER_MM * (view.sheet.paper_scale or 1.0)
        out: list[Patch] = []
        for y_piece in result.y.pieces:
            for x_piece in result.x.pieces:
                region = (max(x0, x_piece.lo), max(y0, y_piece.lo), min(x1, x_piece.hi), min(y1, y_piece.hi))
                if region[0] > region[2] or region[1] > region[3]:
                    continue
                inside = [box for box in members if _in_box(region, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2)]
                grid_box = _grid_box(region, lines, inside, margin)
                if inside:
                    drawn = _union(inside)
                    mapped = (drawn[0] * f + x_piece.t_mm, drawn[1] * f + y_piece.t_mm, drawn[2] * f + x_piece.t_mm, drawn[3] * f + y_piece.t_mm)
                    known = self.member_extent.get(frame_id)
                    self.member_extent[frame_id] = mapped if known is None else _union((known, mapped))
                labels_x = tuple(label for label, _, _ in sorted(x_piece.pairs, key=lambda pair: pair[1]))
                labels_y = tuple(label for label, _, _ in sorted(y_piece.pairs, key=lambda pair: pair[1]))
                drawn_x, xs = self._drawn(view, frame, "x", x_piece)
                drawn_y, ys = self._drawn(view, frame, "y", y_piece)
                bases = {x_piece.basis, y_piece.basis}
                basis = next(
                    (name for name in (BASIS_SPACING, BASIS_LABEL_ONLY, BASIS_CONGRUENT, BASIS_LABELS) if name in bases),
                    x_piece.basis,
                )
                out.append(
                    Patch(
                        frame_id=frame_id,
                        region=region,
                        tx_mm=x_piece.t_mm,
                        ty_mm=y_piece.t_mm,
                        matched=labels_x + labels_y,
                        residual_mm=max(x_piece.residual_mm, y_piece.residual_mm),
                        basis=basis,
                        mm_per_unit=f,
                        matched_x=labels_x,
                        matched_y=labels_y,
                        x_span_mm=(min(xs), max(xs)),
                        y_span_mm=(min(ys), max(ys)),
                        residual_x_mm=x_piece.residual_mm,
                        residual_y_mm=y_piece.residual_mm,
                        basis_x=x_piece.basis,
                        basis_y=y_piece.basis,
                        drawn_x=drawn_x,
                        drawn_y=drawn_y,
                        grid_box=grid_box,
                    )
                )
        out.sort(key=lambda patch: (patch.region[1], patch.region[0]))
        return tuple(out)

    def extent(self, view: SubView) -> PlanExtent | None:
        patches = self.patches.get(_vid(view))
        if not patches:
            return None
        frame_id = patches[0].frame_id
        frame = next(frame for frame in self.frames if frame.frame_id == frame_id)
        boxes = tuple((patch.x_span_mm[0], patch.y_span_mm[0], patch.x_span_mm[1], patch.y_span_mm[1]) for patch in patches)
        bbox = (min(box[0] for box in boxes), min(box[1] for box in boxes), max(box[2] for box in boxes), max(box[3] for box in boxes))

        def labels(orientation: str) -> tuple[str, ...]:
            names = {label for patch in patches for label in (patch.drawn_x if orientation == "x" else patch.drawn_y)}
            if frame.origin is None:
                return ()
            return tuple(axis.label for axis in frame.axes(orientation) if axis.label in names)

        x_axes, y_axes = labels("x"), labels("y")
        return PlanExtent(
            frame_id=frame_id,
            x_axes=x_axes,
            y_axes=y_axes,
            x_range=(x_axes[0], x_axes[-1]) if x_axes else None,
            y_range=(y_axes[0], y_axes[-1]) if y_axes else None,
            boxes_mm=boxes,
            bbox_mm=bbox,
        )

    def record(
        self,
        view: SubView,
        view_zones: Mapping[tuple[str, str], tuple[str, ...]],
        view_levels: Mapping[tuple[str, str], ViewLevel],
    ) -> ViewRegistration:
        result = self.results.get(_vid(view)) or _Result(None, STATUS_UNREGISTERED, "not_a_plan_view")
        patches = self.patches.get(_vid(view), ()) if result.frame_id else ()
        breaks: tuple[BreakLine, ...] = ()
        conflicts: tuple[LabelConflict, ...] = ()
        if result.frame_id and result.x is not None and result.y is not None:
            breaks = result.x.breaks + result.y.breaks
            conflicts = result.x.conflicts + result.y.conflicts
        flags = list(result.flags)
        if conflicts:
            flags.insert(0, FLAG_LABEL_CONFLICT)
        if breaks:
            flags.insert(0, FLAG_BREAK_LINE)
            if any(item.basis == "axis_gap" for item in breaks):
                flags.append(FLAG_BREAK_SYMBOL_MISSING)
        if any(flag.startswith(f"{FLAG_BREAK_SYMBOL_IGNORED}_") for flag in flags):
            flags.append(FLAG_BREAK_SYMBOL_IGNORED)
        title = view.title.text if view.title is not None else None
        return ViewRegistration(
            drawing_id=view.drawing_id,
            formal_number=view.sheet.formal_number,
            view_key=view.key,
            view_index=view.index,
            kind=view.kind,
            view_type=view.view_type,
            title=title,
            unit=self.unit(view),
            frame_id=result.frame_id,
            patches=patches,
            status=result.status,
            flags=tuple(dict.fromkeys(flags)),
            reason=result.reason,
            residual_mm=max((patch.residual_mm for patch in patches), default=None),
            breaks=breaks,
            label_conflicts=conflicts,
            extent=self.extent(view) if patches else None,
            level=view_levels.get(_vid(view)) or ViewLevel(VIEW_LEVEL_NONE, None, (), (), VIEW_LEVEL_NONE),
            zone_ids=view_zones.get(_vid(view), ()),
        )


def _lines(view: SubView, orientation: str, *, include_stubs: bool = False) -> list[Axis]:
    """Axis lines of one orientation (stub lines only on request), in drawing order."""

    lines = [
        axis
        for axis in view.axes
        if axis.orientation == _ORIENTATION[orientation] and (include_stubs or "stub" not in axis.flags)
    ]
    return sorted(lines, key=lambda axis: (axis.coord, _label_key(axis.label)))


def _register_axis(view: SubView, orientation: str, f: float, positions: Mapping[str, float]) -> _Orient:
    return _stop_at_breaks_beyond(view, orientation, _fit_axis(view, orientation, f, positions))


def _stop_at_breaks_beyond(view: SubView, orientation: str, orient: _Orient) -> _Orient:
    """``orient`` with its outer pieces ending at a break symbol drawn between the outermost
    matched axis and unlabelled axis lines beyond it (flag ``break_beyond_labels_<o>:<label>+``
    past the last matched label, ``-`` before the first). No label tells what such a break omits,
    so nothing beyond the symbol is placed. Without a symbol the lines stay in the piece: a
    one-sided unlabelled line without a break symbol cannot be told from an ordinary secondary
    axis."""

    if not orient.pieces:
        return orient
    unlabelled = [axis.coord for axis in _lines(view, orientation, include_stubs=True) if not axis.label]
    pieces = list(orient.pieces)
    flags: list[str] = []
    label, _, last = max(pieces[-1].pairs, key=lambda pair: pair[2].coord)
    beyond = [coord for coord in unlabelled if coord > last.coord]
    symbol = _break_symbol(view, orientation, last.coord, max(beyond)) if beyond else None
    if symbol is not None:
        pieces[-1] = replace(pieces[-1], hi=symbol.band[0])
        flags.append(f"{FLAG_BREAK_BEYOND_LABELS}_{orientation}:{label}+")
    label, _, first = min(pieces[0].pairs, key=lambda pair: pair[2].coord)
    beyond = [coord for coord in unlabelled if coord < first.coord]
    symbol = _break_symbol(view, orientation, min(beyond), first.coord) if beyond else None
    if symbol is not None:
        pieces[0] = replace(pieces[0], lo=symbol.band[1])
        flags.append(f"{FLAG_BREAK_BEYOND_LABELS}_{orientation}:{label}-")
    if not flags:
        return orient
    return replace(orient, pieces=tuple(pieces), flags=orient.flags + tuple(flags))


def _fit_axis(view: SubView, orientation: str, f: float, positions: Mapping[str, float]) -> _Orient:
    lines = _lines(view, orientation, include_stubs=True)
    if not lines:
        return _Orient(reason=f"no_axes_{orientation}")
    table = view.axis_table(_ORIENTATION[orientation])
    known = sorted(((label, coord) for label, coord in table.items() if label in positions), key=lambda item: (item[1], _label_key(item[0])))
    unknown = sorted((label for label in table if label not in positions), key=_label_key)
    duplicated = sorted({axis.label for axis in lines if axis.label and "duplicate_label" in axis.flags}, key=_label_key)
    flags: tuple[str, ...] = (f"unknown_labels_{orientation}:{','.join(unknown)}",) if unknown else ()
    if duplicated:
        flags += (f"duplicate_labels_{orientation}:{','.join(duplicated)}",)
    if not known:
        return _Orient(flags=flags, reason=f"no_frame_labels_{orientation}")
    axis_of = {}
    for axis in lines:
        if axis.label in table and axis.label not in axis_of:
            axis_of[axis.label] = axis
    offsets = [positions[label] - coord * f for label, coord in known]
    runs = [sorted(group, key=lambda index: known[index][1]) for group in _clusters(offsets, AXIS_TOL_MM)]
    runs.sort(key=lambda run: known[run[0]][1])
    run_t = [statistics.fmean(offsets[index] for index in run) for run in runs]
    run_residual = [max(abs(offsets[index] - t) for index in run) for run, t in zip(runs, run_t)]
    bubbled = [axis for axis in lines if axis.label]
    frame_values = sorted(positions.values())
    fits = _spacing_fits([axis.coord * f for axis in bubbled], frame_values)

    def pairs(run: Sequence[int]) -> tuple[tuple[str, float, Axis], ...]:
        return tuple((known[index][0], positions[known[index][0]], axis_of[known[index][0]]) for index in run)

    if len(runs) == 1 and run_residual[0] <= AXIS_TOL_MM:
        single = len(known) < 2
        piece = _Piece(-math.inf, math.inf, run_t[0], pairs(runs[0]), run_residual[0], BASIS_LABEL_ONLY if single else BASIS_LABELS)
        return _Orient(pieces=(piece,), flags=flags + ((f"single_label_{orientation}",) if single else ()))
    if len(known) >= 2 and all(positions[a] > positions[b] for (a, _), (b, _) in zip(known, known[1:])):
        return _Orient(flags=flags, reason=f"view_reversed_against_frame_{orientation}")
    contiguous = all(known[left[-1]][1] < known[right[0]][1] for left, right in zip(runs, runs[1:]))
    growing = all(t1 - t0 > AXIS_TOL_MM for t0, t1 in zip(run_t, run_t[1:]))
    consistent = all(residual <= AXIS_TOL_MM for residual in run_residual)
    breaklike = len(runs) > 1 and contiguous and growing and consistent
    gaps = [(known[left[-1]], known[right[0]]) for left, right in zip(runs, runs[1:])] if breaklike else []
    symbols = [_break_symbol(view, orientation, left[1], right[1]) for left, right in gaps]
    if len(fits) == 1:
        orient = _spacing_orient(orientation, f, positions, bubbled, fits[0], flags)
        ignored = [f"{left[0]}-{right[0]}" for (left, right), symbol in zip(gaps, symbols) if symbol is not None]
        if ignored:
            orient = replace(orient, flags=orient.flags + (f"{FLAG_BREAK_SYMBOL_IGNORED}_{orientation}:{','.join(ignored)}",))
        return orient
    if fits:
        return _Orient(flags=flags, reason="break_or_label_conflict_undecided" if breaklike else "labels_contradict_spacing_ambiguous")
    rejected = _break_conditions(known, runs, run_t, symbols, positions) if breaklike else []
    if breaklike and not rejected:
        pieces: list[_Piece] = []
        breaks: list[BreakLine] = []
        lo = -math.inf
        for index, run in enumerate(runs):
            hi = math.inf
            if index < len(runs) - 1:
                left, right = known[run[-1]][1], known[runs[index + 1][0]][1]
                symbol = symbols[index]
                band = symbol.band if symbol is not None else (left, right)
                hi = band[0]
                breaks.append(
                    BreakLine(
                        orientation=orientation,
                        between=(known[run[-1]][0], known[runs[index + 1][0]][0]),
                        drawn_gap=(left, right),
                        band=band,
                        omitted_mm=run_t[index + 1] - run_t[index],
                        basis="break_symbol" if symbol is not None else "axis_gap",
                        handles=symbol.handles if symbol is not None else (),
                    )
                )
            basis = BASIS_LABELS if len(run) >= 2 else BASIS_LABEL_ONLY
            pieces.append(_Piece(lo, hi, run_t[index], pairs(run), run_residual[index], basis))
            if index < len(runs) - 1:
                lo = breaks[-1].band[1]
        single = any(piece.basis == BASIS_LABEL_ONLY for piece in pieces)
        return _Orient(pieces=tuple(pieces), breaks=tuple(breaks), flags=flags + ((f"single_label_{orientation}",) if single else ()))
    symbol_refused = any(item.startswith(f"{_SYMBOL_TOO_SHORT}:") for item in rejected)
    reason = None if symbol_refused else _diagnosis(orientation, f, known, runs, run_t, offsets, positions)
    if reason is None:
        reason = f"break_rejected_{orientation}:{';'.join(rejected)}" if rejected else "labels_contradict_spacing_no_fit"
    return _Orient(flags=flags, reason=reason)


def _omission_floor(positions: Mapping[str, float]) -> float:
    """Least length a break may omit without a symbol: the frame's smallest bay, at least
    ``BREAK_MIN_OMITTED_MM``."""

    values = sorted(positions.values())
    bays = [b - a for a, b in zip(values, values[1:]) if b - a > AXIS_TOL_MM]
    return max(BREAK_MIN_OMITTED_MM, min(bays, default=0.0))


def _break_conditions(
    known: Sequence[tuple[str, float]],
    runs: Sequence[Sequence[int]],
    run_t: Sequence[float],
    symbols: Sequence[_Symbol | None],
    positions: Mapping[str, float],
) -> list[str]:
    """What keeps the breaks between label runs from being accepted; empty when they are."""

    floor = _omission_floor(positions)
    failed: list[str] = []
    bare = sum(symbol is None for symbol in symbols)
    if bare > 1:
        failed.append(f"breaks_without_symbol:{bare}")
    for index, symbol in enumerate(symbols):
        omitted = run_t[index + 1] - run_t[index]
        between = f"{known[runs[index][-1]][0]}-{known[runs[index + 1][0]][0]}"
        if symbol is not None:
            if omitted < BREAK_MIN_OMITTED_MM:
                failed.append(f"{_SYMBOL_TOO_SHORT}:{between}:{omitted:.1f}mm<{BREAK_MIN_OMITTED_MM:.1f}mm")
            continue
        for run in (runs[index], runs[index + 1]):
            if len(run) < 2:
                failed.append(f"single_label_piece:{known[run[0]][0]}")
        if omitted < floor:
            failed.append(f"omitted_too_small:{between}:{omitted:.1f}mm<{floor:.1f}mm")
    return list(dict.fromkeys(failed))


def _diagnosis(
    orientation: str,
    f: float,
    known: Sequence[tuple[str, float]],
    runs: Sequence[Sequence[int]],
    run_t: Sequence[float],
    offsets: Sequence[float],
    positions: Mapping[str, float],
) -> str | None:
    """The specific reason labelled axes fitting no translation cannot register: drawn to another
    scale than the frame (``scale_inconsistent_with_frame:<o>:<frame mm per drawn mm>``), or a few
    axes off the frame by less than the omission floor while the rest agree
    (``axis_offset_exceeds_tolerance:<label>:<signed mm>``); None otherwise."""

    drawn = [coord * f for _, coord in known]
    frame = [positions[label] for label, _ in known]
    fit = _line_fit(drawn, frame) if len(known) >= 3 else None
    if fit is not None:
        slope, worst = fit
        if abs(slope - 1.0) > SCALE_MISMATCH_RATIO and worst <= AXIS_TOL_MM * max(1.0, abs(slope)):
            return f"scale_inconsistent_with_frame:{orientation}:{slope:.3f}"
    sizes = sorted((len(run) for run in runs), reverse=True)
    if len(runs) == 1:
        t = statistics.median(offsets)
        members = {index for index, offset in enumerate(offsets) if abs(offset - t) <= AXIS_TOL_MM}
    elif sizes[0] >= 2 and sizes[1] < sizes[0]:
        main = max(range(len(runs)), key=lambda index: len(runs[index]))
        t, members = run_t[main], set(runs[main])
    else:
        return None
    floor = _omission_floor(positions)
    misses: list[str] = []
    for index, (label, coord) in enumerate(known):
        if index in members:
            continue
        deviation = coord * f + t - positions[label]
        if abs(deviation) >= floor:
            return None
        misses.append(f"{label}:{deviation:+.1f}mm")
    return "axis_offset_exceeds_tolerance:" + ",".join(misses) if misses else None


def _line_fit(xs: Sequence[float], ys: Sequence[float]) -> tuple[float, float] | None:
    """Least-squares slope of ``ys`` on ``xs`` and the largest residual, or None."""

    mean_x, mean_y = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mean_x) ** 2 for x in xs)
    if sxx <= 0:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / sxx
    intercept = mean_y - slope * mean_x
    return slope, max(abs(slope * x + intercept - y) for x, y in zip(xs, ys))


def _confirm_single(view: SubView, orientation: str, f: float, orient: _Orient, references: Sequence[float]) -> _Orient:
    """``orient`` when every piece resting on one label also has an unlabelled line on another
    frame or secondary axis (``references``, sorted); otherwise unregistered."""

    if orient.reason:
        return orient
    unlabelled = [axis for axis in _lines(view, orientation) if not axis.label]
    unconfirmed: list[str] = []
    for piece in orient.pieces:
        if piece.basis != BASIS_LABEL_ONLY:
            continue
        own = [coord for _, coord, _ in piece.pairs]
        others = [value for value in references if all(abs(value - coord) > AXIS_TOL_MM for coord in own)]
        if not any(piece.lo <= axis.coord <= piece.hi and _near(others, axis.coord * f + piece.t_mm) <= AXIS_TOL_MM for axis in unlabelled):
            unconfirmed.extend(label for label, _, _ in piece.pairs)
    if not unconfirmed:
        return orient
    return _Orient(flags=orient.flags, reason=f"single_label_unconfirmed_{orientation}:{','.join(unconfirmed)}")


def _spacing_orient(
    orientation: str, f: float, positions: Mapping[str, float], bubbled: Sequence[Axis], t: float, flags: tuple[str, ...]
) -> _Orient:
    frame = sorted((coord, label) for label, coord in positions.items())
    values = [coord for coord, _ in frame]
    matched: list[tuple[str, float, Axis]] = []
    for axis in bubbled:
        mapped = axis.coord * f + t
        index = min(range(len(values)), key=lambda item: abs(values[item] - mapped))
        matched.append((frame[index][1], values[index], axis))
    t = statistics.fmean(coord - axis.coord * f for _, coord, axis in matched)
    residual = max(abs(axis.coord * f + t - coord) for _, coord, axis in matched)
    conflicts = tuple(
        LabelConflict(orientation, axis.label or "", label, coord, axis.label_handles + axis.bubble_handles)
        for label, coord, axis in matched
        if axis.label != label
    )
    piece = _Piece(-math.inf, math.inf, t, tuple(matched), residual, BASIS_SPACING)
    return _Orient(pieces=(piece,), conflicts=conflicts, flags=flags)


def _spacing_fits(points: Sequence[float], frame_values: Sequence[float]) -> list[float]:
    """Translations putting every point on a frame value of its own (within ``AXIS_TOL_MM``),
    ascending."""

    if len(points) < 2 or max(points) - min(points) <= AXIS_TOL_MM:
        return []
    first = min(points)
    fits: list[float] = []
    for value in frame_values:
        t = value - first
        hits = [_nearest(frame_values, point + t) for point in points]
        if len(set(hits)) == len(hits) and all(abs(frame_values[index] - (point + t)) <= AXIS_TOL_MM for index, point in zip(hits, points)):
            if not fits or t - fits[-1] > AXIS_TOL_MM:
                fits.append(t)
    return fits


def _nearest(sorted_values: Sequence[float], value: float) -> int:
    """Index of the entry of a non-empty sorted sequence nearest ``value``."""

    position = bisect.bisect_left(sorted_values, value)
    return min((index for index in (position - 1, position) if 0 <= index < len(sorted_values)), key=lambda index: abs(sorted_values[index] - value))


def _congruent(points: Sequence[float], reference: Sequence[float]) -> float | None:
    """The unique translation mapping ``points`` onto ``reference`` (the smaller set onto the
    larger), or None."""

    if len(points) < 2 or len(reference) < 2:
        return None
    small, large, sign = (sorted(points), sorted(reference), 1.0) if len(points) <= len(reference) else (sorted(reference), sorted(points), -1.0)
    fits: list[float] = []
    for value in large:
        t = value - small[0]
        if all(_near(large, point + t) <= AXIS_TOL_MM for point in small):
            if not fits or t - fits[-1] > AXIS_TOL_MM:
                fits.append(t)
    if len(fits) != 1:
        return None
    return sign * fits[0]


def _annex_orient(view: SubView, orientation: str, f: float, t: float, axes: Sequence[FrameAxis]) -> _Orient:
    values = [axis.coord_mm for axis in axes]
    matched: list[tuple[str, float, Axis]] = []
    for axis in _lines(view, orientation):
        mapped = axis.coord * f + t
        index = min(range(len(values)), key=lambda item: abs(values[item] - mapped))
        if abs(values[index] - mapped) <= AXIS_TOL_MM:
            matched.append((f"@{round(values[index])}", values[index], axis))
    t = statistics.fmean(coord - axis.coord * f for _, coord, axis in matched)
    residual = max(abs(axis.coord * f + t - coord) for _, coord, axis in matched)
    return _Orient(pieces=(_Piece(-math.inf, math.inf, t, tuple(matched), residual, BASIS_CONGRUENT),))


def _break_symbol(view: SubView, orientation: str, left: float, right: float) -> _Symbol | None:
    """The break line(s) drawn between two axes of a broken orientation, or None.

    A break line is a role-less straight line along the axes, interrupted by a stroke: straight
    pieces covering ``BREAK_COVER_SHARE`` of the other orientation's labelled span, and a chain of
    oblique segments crossing the line by ``BREAK_CROSS_PAPER_MM`` on both sides whose ends meet
    the ends of the straight pieces (within ``BREAK_JOIN_PAPER_MM``). Lines within
    ``BREAK_JOIN_PAPER_MM`` of each other form one symbol; its band must be at least
    ``BREAK_MIN_BAND_PAPER_MM`` wide."""

    k = 0 if orientation == "x" else 1
    scale = view.sheet.paper_scale or 1.0
    margin, join = BREAK_MARGIN_PAPER_MM * scale, BREAK_JOIN_PAPER_MM * scale
    cross, least_band = BREAK_CROSS_PAPER_MM * scale, BREAK_MIN_BAND_PAPER_MM * scale
    lo, hi = left + margin, right - margin
    if hi <= lo:
        return None
    other_orientation = "y" if orientation == "x" else "x"
    other = [axis.coord for axis in _lines(view, other_orientation, include_stubs=True) if axis.label]
    if len(other) < 2:
        other = [axis.coord for axis in _lines(view, other_orientation, include_stubs=True)]
    if len(other) < 2:
        return None
    o_lo, o_hi = min(other), max(other)
    span = o_hi - o_lo
    if span <= 0:
        return None
    perpendicular: list[tuple[float, float, float, str]] = []
    strokes: list[tuple[tuple[float, float], tuple[float, float], str]] = []
    for entity in view.entities:
        if entity.nested or entity.kind not in ("segment", "polyline") or entity.role is not None:
            continue
        if entity.bbox[k] > hi or entity.bbox[k + 2] < lo:
            continue
        for p, q in entity.segments():
            c0, c1 = p[k], q[k]
            if min(c0, c1) < lo or max(c0, c1) > hi:
                continue
            across, along = abs(c1 - c0), abs(q[1 - k] - p[1 - k])
            length = math.hypot(across, along)
            if length <= 0:
                continue
            if across <= BREAK_PERPENDICULAR_SLOPE * along and along >= BREAK_MIN_PIECE_SHARE * span:
                perpendicular.append(((c0 + c1) / 2, min(p[1 - k], q[1 - k]), max(p[1 - k], q[1 - k]), entity.handle))
            elif across >= BREAK_OBLIQUE_SHARE * length and along >= BREAK_OBLIQUE_SHARE * length:
                strokes.append(((c0, p[1 - k]), (c1, q[1 - k]), entity.handle))
    if not perpendicular or not strokes:
        return None
    chains = _stroke_chains(strokes, margin)
    accepted: list[tuple[float, float, tuple[str, ...]]] = []
    for group in _clusters([item[0] for item in perpendicular], join):
        pieces = [perpendicular[index] for index in group]
        covered = _covered(((max(piece[1], o_lo), min(piece[2], o_hi)) for piece in pieces))
        if covered < BREAK_COVER_SHARE * span:
            continue
        ends = [end for piece in pieces for end in piece[1:3]]
        crossing = [
            chain for chain in chains
            if any(chain[0] <= piece[0] - cross and chain[1] >= piece[0] + cross for piece in pieces)
            and any(abs(end - along) <= join for end in ends for along in chain[2:4])
        ]
        if not crossing:
            continue
        handles = tuple(piece[3] for piece in pieces) + tuple(handle for chain in crossing for handle in chain[4])
        accepted.append((min(piece[0] for piece in pieces), max(piece[0] for piece in pieces), handles))
    if not accepted:
        return None
    band = (min(item[0] for item in accepted), max(item[1] for item in accepted))
    if band[1] - band[0] < least_band:
        return None
    return _Symbol(band, tuple(sorted({handle for item in accepted for handle in item[2]})))


def _stroke_chains(
    strokes: Sequence[tuple[tuple[float, float], tuple[float, float], str]], tie: float
) -> list[tuple[float, float, float, float, tuple[str, ...]]]:
    """Oblique strokes linked end to end (within ``tie``): (across lo, across hi, along lo, along
    hi, handles) per chain, coordinates as (across, along)."""

    parent = list(range(len(strokes)))

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for first in range(len(strokes)):
        for second in range(first + 1, len(strokes)):
            if any(math.dist(p, q) <= tie for p in strokes[first][:2] for q in strokes[second][:2]):
                parent[root(first)] = root(second)
    groups: dict[int, list[int]] = {}
    for index in range(len(strokes)):
        groups.setdefault(root(index), []).append(index)
    chains = []
    for members in groups.values():
        points = [point for index in members for point in strokes[index][:2]]
        chains.append((
            min(point[0] for point in points),
            max(point[0] for point in points),
            min(point[1] for point in points),
            max(point[1] for point in points),
            tuple(dict.fromkeys(strokes[index][2] for index in members)),
        ))
    return chains


def _in_box(box: Box, x: float, y: float) -> bool:
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _union(boxes: Iterable[Box]) -> Box:
    boxes = list(boxes)
    return (min(box[0] for box in boxes), min(box[1] for box in boxes), max(box[2] for box in boxes), max(box[3] for box in boxes))


def _grid_box(region: Box, lines: Sequence[Axis], members: Sequence[Box], margin: float) -> Box | None:
    """The part of a patch region the grid occupies (see ``Patch.grid_box``), or None."""

    x0, y0, x1, y1 = region
    vertical: list[Box] = []
    horizontal: list[Box] = []
    for axis in lines:
        a, b = sorted(axis.extent)
        if axis.orientation == "vertical" and x0 <= axis.coord <= x1 and max(a, y0) <= min(b, y1):
            vertical.append((axis.coord, max(a, y0), axis.coord, min(b, y1)))
        elif axis.orientation == "horizontal" and y0 <= axis.coord <= y1 and max(a, x0) <= min(b, x1):
            horizontal.append((max(a, x0), axis.coord, min(b, x1), axis.coord))
    if not vertical or not horizontal:
        return None
    grid = _union([*vertical, *horizontal, *members])
    return (max(x0, grid[0] - margin), max(y0, grid[1] - margin), min(x1, grid[2] + margin), min(y1, grid[3] + margin))


def _covered(intervals: Iterable[tuple[float, float]]) -> float:
    total, end = 0.0, -math.inf
    for a, b in sorted(item for item in intervals if item[1] > item[0]):
        if b <= end:
            continue
        total += b - max(a, end)
        end = b
    return total


# --------------------------------------------------------------------------- zones


def _zones(frames: Sequence[Frame], registry: _Registry) -> tuple[list[Zone], dict[tuple[str, str], tuple[str, ...]]]:
    zones: list[Zone] = []
    view_zones: dict[tuple[str, str], tuple[str, ...]] = {}
    for frame in frames:
        whole = Zone(
            zone_id=f"zone:{frame.frame_id}",
            frame_id=frame.frame_id,
            kind="frame",
            x_range=(frame.axes_x[0].label, frame.axes_x[-1].label) if frame.origin is not None else None,
            y_range=(frame.axes_y[0].label, frame.axes_y[-1].label) if frame.origin is not None else None,
            bbox_mm=_frame_box(frame, registry.member_extent.get(frame.frame_id)),
            derived_from=(),
            views=(),
        )
        subs: dict[tuple[str, str, str, str], list[tuple[str, str, str, str, str]]] = {}
        boxes: dict[tuple[str, str, str, str], Box] = {}
        if frame.origin is not None and len(frame.axes_x) >= 2 and len(frame.axes_y) >= 2:
            full = (frame.axes_x[0].coord_mm, frame.axes_y[0].coord_mm, frame.axes_x[-1].coord_mm, frame.axes_y[-1].coord_mm)
            full_area = (full[2] - full[0]) * (full[3] - full[1])
            for view_id in frame.views:
                view = next(item for item in registry.views if _vid(item) == view_id)
                patches = registry.patches.get(view_id, ())
                scope = _title_scope(view)
                for patch in patches:
                    if len(patch.drawn_x) < 2 or len(patch.drawn_y) < 2:
                        continue
                    box = (patch.x_span_mm[0], patch.y_span_mm[0], patch.x_span_mm[1], patch.y_span_mm[1])
                    area = (box[2] - box[0]) * (box[3] - box[1])
                    if full_area <= 0 or area > ZONE_MAX_AREA_SHARE * full_area:
                        continue
                    key = (patch.drawn_x[0], patch.drawn_x[-1], patch.drawn_y[0], patch.drawn_y[-1])
                    if len(patches) > 1:
                        rule = "break_patch"
                    elif scope is not None and (scope == (key[0], key[1]) or scope == (key[2], key[3])):
                        rule = "axis_scoped_title"
                    else:
                        rule = "partial_plan"
                    title = view.title.text if view.title is not None else ""
                    subs.setdefault(key, []).append((rule, view.drawing_id, view.sheet.formal_number, view.key, title))
                    boxes[key] = box
        ordered = sorted(subs, key=lambda key: (boxes[key][0], boxes[key][1], boxes[key][2], boxes[key][3]))
        sub_zones = [
            Zone(
                zone_id=f"zone:{frame.frame_id}:{key[0]}-{key[1]}/{key[2]}-{key[3]}",
                frame_id=frame.frame_id,
                kind="axis_rectangle",
                x_range=(key[0], key[1]),
                y_range=(key[2], key[3]),
                bbox_mm=boxes[key],
                derived_from=tuple(sorted(set(subs[key]), key=lambda item: (item[1], item[3], item[0]))),
                views=(),
            )
            for key in ordered
        ]
        zones.append(whole)
        zones.extend(sub_zones)
        by_area = sorted(sub_zones, key=lambda zone: (zone.area_mm2, zone.zone_id))
        for view_id in frame.views:
            found: list[str] = []
            for patch in registry.patches.get(view_id, ()):
                box = (patch.x_span_mm[0], patch.y_span_mm[0], patch.x_span_mm[1], patch.y_span_mm[1])
                zone = next((zone for zone in by_area if zone.bbox_mm is not None and _box_inside(box, zone.bbox_mm)), None)
                found.append(zone.zone_id if zone is not None else whole.zone_id)
            rank = {zone.zone_id: position for position, zone in enumerate([whole] + sub_zones)}
            view_zones[view_id] = tuple(sorted(set(found), key=lambda zone_id: rank[zone_id]))
    return zones, view_zones


def _frame_box(frame: Frame, members: Box | None) -> Box | None:
    """The frame zone: the rectangle between the outermost axes, widened to the members drawn."""

    if not frame.axes_x or not frame.axes_y:
        return members
    xs = [axis.coord_mm for axis in frame.axes_x]
    ys = [axis.coord_mm for axis in frame.axes_y]
    axes = (min(xs), min(ys), max(xs), max(ys))
    return axes if members is None else _union((axes, members))


def _zones_with_views(zones: Sequence[Zone], registrations: Sequence[ViewRegistration]) -> tuple[Zone, ...]:
    out = []
    for zone in zones:
        views = tuple((item.drawing_id, item.view_key) for item in registrations if zone.zone_id in item.zone_ids)
        out.append(replace(zone, views=views))
    return tuple(out)


def _title_scope(view: SubView) -> tuple[str, str] | None:
    text = None
    if view.level_range is not None and view.level_range.scope:
        text = view.level_range.scope
    elif view.title is not None:
        text = view.title.text
    match = _AXIS_SCOPE_RE.search(text or "")
    return (match.group("a"), match.group("b")) if match else None


# --------------------------------------------------------------------------- level statements


def collect_level_statements(views: Iterable[SubView]) -> tuple[LevelStatement, ...]:
    """The skeleton's own minimal note collection: slab-note top elevations (``read_slab_notes``),
    bottom and beam-top elevations, the datum and its checks from note clauses, and bottom
    elevations written as loose texts on plan views. Identical statements count once."""

    out: list[LevelStatement] = []
    seen: set[tuple[Any, ...]] = set()
    for view in views:
        if view.view_type in SLAB_VIEW_TYPES:
            out.extend(_slab_statements(view))
        out.extend(_clause_statements(view, seen))
        if view.kind == PLAN_KIND:
            out.extend(_loose_statements(view))
    unique: dict[tuple[Any, ...], LevelStatement] = {}
    for statement in out:
        key = (
            statement.kind, statement.drawing_id, statement.view_key, statement.source_kind, statement.text,
            statement.handles, statement.value_m, statement.value_range_m, statement.absolute_m,
        )
        unique.setdefault(key, statement)
    return tuple(unique.values())


def _role_from_words(text: str | None) -> str | None:
    text = text or ""
    if "屋面" in text:
        return ROLE_ROOF
    if "楼面" in text or "板面" in text:
        return ROLE_FLOOR
    if "梁顶" in text:
        return ROLE_MEMBER
    if any(word in text for word in FOUNDATION_WORDS):
        return ROLE_FOUNDATION
    return None


def _slab_statements(view: SubView) -> list[LevelStatement]:
    reading = read_slab_notes(view)
    out: list[LevelStatement] = []
    top = reading.default_top_elevation
    if top is not None and _SLAB_NATURE.get(top.elevation_kind or ""):
        out.append(
            LevelStatement(
                kind="level",
                drawing_id=view.drawing_id,
                formal_number=view.sheet.formal_number,
                view_key=view.key if top.note_scope == "view" else None,
                source_kind="slab_note",
                text=top.raw,
                handles=tuple(top.handles),
                written=top.value_raw,
                value_m=top.value,
                value_range_m=None if top.value is not None else (top.low, top.high),
                nature=_SLAB_NATURE[top.elevation_kind or ""],
                role_hint=_role_from_words(top.raw) or ROLE_FLOOR,
                note_scope=top.note_scope,
            )
        )
    for item in reading.exceptions:
        if item.quantity != "top_elevation_m" or not _SLAB_NATURE.get(item.elevation_kind or ""):
            continue
        labels: tuple[str, ...] = ()
        orientation = None
        if item.scope_kind == "axis_range" and item.axis_range is not None:
            labels = tuple(item.axis_range.labels)
            orientation = {"vertical": "x", "horizontal": "y"}.get(item.axis_range.orientation or "")
        out.append(
            LevelStatement(
                kind="level",
                drawing_id=view.drawing_id,
                formal_number=view.sheet.formal_number,
                view_key=view.key if item.note_scope == "view" else None,
                source_kind="slab_note",
                text=item.raw,
                handles=tuple(item.handles),
                written=item.value_raw,
                value_m=item.value,
                value_range_m=None if item.value is not None else (item.low, item.high),
                nature=_SLAB_NATURE[item.elevation_kind or ""],
                role_hint=_role_from_words(item.subject or item.raw) or ROLE_FLOOR,
                scope_kind=item.scope_kind,
                scope_text=item.scope_text,
                scope_labels=labels,
                scope_orientation=orientation,
                subject=item.subject,
                note_scope=item.note_scope,
            )
        )
    return out


def _clause_statements(view: SubView, seen: set[tuple[Any, ...]]) -> list[LevelStatement]:
    out: list[LevelStatement] = []
    last: dict[tuple[str, str | None], float] = {}
    for clause in note_clauses(view, shared=True):
        key = (view.drawing_id, view.key if clause.note_scope == "view" else None, clause.note_scope, clause.item, clause.text, clause.handles)
        group = (clause.note_scope, clause.item)
        fresh = key not in seen
        seen.add(key)
        view_key = view.key if clause.note_scope == "view" else None
        common = dict(drawing_id=view.drawing_id, formal_number=view.sheet.formal_number, view_key=view_key, note_scope=clause.note_scope)
        found: list[tuple[int, LevelStatement]] = []
        for match in BOTTOM_RE.finditer(clause.text):
            value = float(match.group("num"))
            foundation = match.group("kind") != "板底" or any(word in clause.text for word in FOUNDATION_WORDS)
            found.append((match.start(), LevelStatement(
                kind="level", source_kind="foundation_note" if foundation else "bottom_note", text=clause.text,
                handles=clause.handles_for(match.start(), match.end()), written=match.group(0), value_m=value,
                nature=NATURE_BOTTOM, role_hint=ROLE_FOUNDATION if foundation else None, **common,
            )))
        for match in BEAM_TOP_RE.finditer(clause.text):
            found.append((match.start(), LevelStatement(
                kind="level", source_kind="beam_note", text=clause.text, handles=clause.handles_for(match.start(), match.end()),
                written=match.group(0), value_m=float(match.group("num")), nature=NATURE_STRUCTURAL, role_hint=ROLE_MEMBER, **common,
            )))
        for match in DATUM_RE.finditer(clause.text):
            found.append((match.start(), LevelStatement(
                kind="datum", source_kind="datum_note", text=clause.text, handles=clause.handles_for(match.start(), match.end()),
                written=match.group(0), value_m=0.0, absolute_m=float(match.group("num")), system=match.group("system"), **common,
            )))
        for match in ABS_CHECK_RE.finditer(clause.text):
            found.append((match.start(), LevelStatement(
                kind="absolute_check", source_kind="datum_check", text=clause.text, handles=clause.handles_for(match.start(), match.end()),
                written=match.group(0), value_m=None, absolute_m=float(match.group("num")), system=match.group("system"),
                approximate=bool(match.group("approx")), **common,
            )))
        for match in ABS_LEVEL_RE.finditer(clause.text):
            found.append((match.start(), LevelStatement(
                kind="absolute", source_kind="absolute_note", text=clause.text, handles=clause.handles_for(match.start(), match.end()),
                written=match.group(0), absolute_m=float(match.group("num")), system=match.group("system"),
                subject=match.group("subject"), **common,
            )))
        for _, statement in sorted(found, key=lambda item: item[0]):
            if statement.kind == "absolute_check":
                statement = replace(statement, value_m=last.get(group))
            elif statement.kind == "level" and statement.value_m is not None:
                last[group] = statement.value_m
            if fresh:
                out.append(statement)
    return out


def _loose_statements(view: SubView) -> list[LevelStatement]:
    in_notes = {handle for block in view.notes + view.shared_notes for handle in block.handles}
    out: list[LevelStatement] = []
    for entity in view.texts():
        if entity.handle in in_notes or entity.text is None or "底标高" not in entity.text.value:
            continue
        text = entity.text.value
        for match in BOTTOM_RE.finditer(text):
            foundation = match.group("kind") != "板底" or any(word in text for word in FOUNDATION_WORDS)
            out.append(LevelStatement(
                kind="level", drawing_id=view.drawing_id, formal_number=view.sheet.formal_number, view_key=view.key,
                source_kind="foundation_note" if foundation else "bottom_note", text=text, handles=(entity.handle,),
                written=match.group(0), value_m=float(match.group("num")), nature=NATURE_BOTTOM,
                role_hint=ROLE_FOUNDATION if foundation else None, note_scope="loose",
            ))
    return out


# --------------------------------------------------------------------------- schedules


def _schedule_frames(views: Sequence[SubView], registry: _Registry) -> tuple[tuple[ScheduleFrame, ...], dict[tuple[str, str], Any]]:
    drawn: dict[str, set[str]] = {}
    for view in views:
        result = registry.results.get(_vid(view))
        if view.view_type != "column_plan" or result is None or result.frame_id is None:
            continue
        marks = drawn.setdefault(result.frame_id, set())
        for entity in view.texts():
            mark = parse_mark(entity.text.value, categories=None) if entity.text is not None else None
            if mark is not None and mark.category == "column":
                marks.add(mark.key)
    out: list[ScheduleFrame] = []
    readings: dict[tuple[str, str], Any] = {}
    for view in views:
        if view.view_type not in SCHEDULE_VIEW_TYPES:
            continue
        reading = read_column_schedule(view)
        marks = sorted({row.mark_key for row in reading.rows if row.mark_key}, key=_label_key)
        counts = sorted(((frame_id, len(set(marks) & keys)) for frame_id, keys in drawn.items()), key=lambda item: (-item[1], item[0]))
        frame_id = None
        if marks and counts and counts[0][1] * 2 >= len(marks) and (len(counts) == 1 or counts[0][1] > counts[1][1]):
            frame_id = counts[0][0]
        out.append(ScheduleFrame(view.drawing_id, view.sheet.formal_number, view.key, frame_id, tuple(marks), tuple(counts)))
        readings[_vid(view)] = (frame_id, reading)
    return tuple(out), readings


# --------------------------------------------------------------------------- level table


@dataclass(frozen=True)
class _Src:
    frame_id: str | None
    order: tuple[Any, ...]
    source: LevelSource


def _level_id(frame_id: str | None, value: float, nature: str) -> str:
    base = f"lv:{frame_id or UNPLACED}:{_value_text(value)}"
    return base if nature == NATURE_STRUCTURAL else f"{base}:{nature}"


def _range_id(frame_id: str | None, low: float, high: float, nature: str) -> str:
    base = f"lv:{frame_id or UNPLACED}:{_value_text(low)}~{_value_text(high)}"
    return base if nature == NATURE_STRUCTURAL else f"{base}:{nature}"


def _name_id(frame_id: str | None, name: str) -> str:
    return f"lv:{frame_id or UNPLACED}:name:{level_name_key(name)}"


def _title_role(view: SubView, level: LevelRange, end: LevelEnd) -> str | None:
    named = _name_role(level_name_key(end.name)) if end.name else None
    if named is not None:
        return named
    title = view.title.text if view.title is not None else ""
    if level.kind == "at":
        if "屋面" in title:
            return ROLE_ROOF
        if "楼面" in title:
            return ROLE_FLOOR
    if view.view_type in FLOOR_VIEW_TYPES:
        return ROLE_FLOOR
    if view.view_type in MEMBER_VIEW_TYPES:
        return ROLE_MEMBER
    return None


def _name_role(name: str) -> str | None:
    if name.endswith("屋面"):
        return ROLE_ROOF
    if "基础" in name:
        return ROLE_FOUNDATION
    if name.endswith(("楼面", "地面", "地坪")):
        return ROLE_FLOOR
    return None


def _ends(level: LevelRange) -> list[tuple[str, LevelEnd]]:
    if level.kind == "at":
        return [("at", level.lower)]
    return [("lower", level.lower), ("upper", level.upper)]


def _sheet_frames(registry: _Registry) -> dict[str, str | None]:
    frames: dict[str, set[str]] = {}
    for view in registry.views:
        result = registry.results.get(_vid(view))
        if result is not None and result.frame_id is not None:
            frames.setdefault(view.drawing_id, set()).add(result.frame_id)
    return {drawing_id: (next(iter(found)) if len(found) == 1 else None) for drawing_id, found in frames.items()}


def _level_table(
    views: Sequence[SubView],
    registry: _Registry,
    view_zones: Mapping[tuple[str, str], tuple[str, ...]],
    schedule_frames: Mapping[tuple[str, str], Any],
    statements: Sequence[LevelStatement],
) -> tuple[tuple[Level, ...], dict[tuple[str, str], ViewLevel], dict[str, Zone]]:
    """Levels, the title level of each view, and the zones axis-scoped notes name."""

    order = {_vid(view): (position, view.index) for position, view in enumerate(views)}
    drawing_order = {}
    for position, view in enumerate(views):
        drawing_order.setdefault(view.drawing_id, position)
    by_id = {_vid(view): view for view in views}
    sheet_frame = _sheet_frames(registry)
    sheet_zones: dict[str, list[str]] = {}
    for view in views:
        for zone_id in view_zones.get(_vid(view), ()):
            if zone_id not in sheet_zones.setdefault(view.drawing_id, []):
                sheet_zones[view.drawing_id].append(zone_id)
    frame_by_id = {frame.frame_id: frame for frame in registry.frames}
    title_values: dict[tuple[str, str], float] = {}
    sheet_titles: dict[str, set[float]] = {}
    for view in views:
        level = view.level_range
        if level is None or level.kind != "at":
            continue
        for _, end in _ends(level):
            if end.value_m is not None:
                title_values[_vid(view)] = round(end.value_m, 3)
                sheet_titles.setdefault(view.drawing_id, set()).add(round(end.value_m, 3))
    sources: list[_Src] = []
    title_sources: dict[tuple[str, str], list[tuple[str, _Src]]] = {}
    note_zones: dict[str, Zone] = {}

    def frame_of(view: SubView) -> str | None:
        result = registry.results.get(_vid(view))
        return result.frame_id if result is not None else None

    # view titles
    for view in views:
        level = view.level_range
        if level is None:
            continue
        frame_id = frame_of(view)
        for end_name, end in _ends(level):
            source = LevelSource(
                drawing_id=view.drawing_id,
                formal_number=view.sheet.formal_number,
                view_key=view.key,
                source_kind="view_title",
                handles=tuple(view.title.handles) if view.title is not None else tuple(level.handles),
                text=view.title.text if view.title is not None else level.raw,
                written=end.raw,
                name=end.name,
                value_m=end.value_m,
                value_range_m=None,
                nature=NATURE_STRUCTURAL,
                role_hint=_title_role(view, level, end),
                scope_kind="axis_range" if level.scope else None,
                scope_text=level.scope,
                zone_ids=view_zones.get(_vid(view), ()),
                status=LEVEL_STATED if end.value_m is not None else LEVEL_UNRESOLVED,
                end=end_name,
            )
            item = _Src(frame_id, (order[_vid(view)], 0, end_name), source)
            title_sources.setdefault(_vid(view), []).append((end_name, item))
            sources.append(item)

    # column-schedule ranges
    grouped: dict[tuple[Any, ...], list[Any]] = {}
    for view_id, (frame_id, reading) in schedule_frames.items():
        view = by_id[view_id]
        for row in reading.rows:
            if row.elevation is None or row.elevation_basis == "view_title":
                continue
            for end_name, end in _ends(row.elevation):
                key = (view_id, frame_id, end.raw, end.name, end.value_m, end_name)
                grouped.setdefault(key, []).append(row)
    for (view_id, frame_id, written, name, value, end_name), rows in sorted(
        grouped.items(), key=lambda item: (order[item[0][0]], str(item[0][2]), item[0][5])
    ):
        view = by_id[view_id]
        handles = tuple(dict.fromkeys(row.elevation_text.handle for row in rows if row.elevation_text is not None))
        texts = tuple(dict.fromkeys(row.elevation_text.raw for row in rows if row.elevation_text is not None))
        source = LevelSource(
            drawing_id=view.drawing_id,
            formal_number=view.sheet.formal_number,
            view_key=view.key,
            source_kind="schedule_range",
            handles=handles,
            text=" | ".join(texts),
            written=written,
            name=name,
            value_m=value,
            value_range_m=None,
            nature=NATURE_STRUCTURAL,
            role_hint=_name_role(level_name_key(name)) if name else None,
            scope_kind=None,
            scope_text=None,
            zone_ids=(),
            status=LEVEL_STATED if value is not None else LEVEL_UNRESOLVED,
            end=end_name,
            count=len(rows),
        )
        sources.append(_Src(frame_id, (order[view_id], 1, written, end_name), source))

    # note statements
    note_groups: dict[tuple[Any, ...], list[LevelStatement]] = {}
    for statement in statements:
        if statement.kind != "level" or statement.nature is None:
            continue
        if statement.value_m is None and statement.value_range_m is None:
            continue
        key = (
            statement.drawing_id, statement.view_key, statement.source_kind, statement.text, statement.written,
            statement.value_m, statement.value_range_m, statement.nature, statement.role_hint, statement.scope_kind,
            statement.scope_text, statement.scope_labels, statement.scope_orientation,
        )
        note_groups.setdefault(key, []).append(statement)
    for key, items in note_groups.items():
        statement = items[0]
        view = by_id.get((statement.drawing_id, statement.view_key)) if statement.view_key else None
        if view is not None and frame_of(view) is not None:
            frame_id = frame_of(view)
            located = list(view_zones.get(_vid(view), ()))
        else:
            frame_id = sheet_frame.get(statement.drawing_id)
            located = [zone_id for zone_id in sheet_zones.get(statement.drawing_id, []) if zone_id.startswith(f"zone:{frame_id}")] if frame_id else []
        status = LEVEL_STATED
        flags: list[str] = []
        if view is not None:
            title_value = title_values.get(_vid(view))
        else:
            values = sheet_titles.get(statement.drawing_id, set())
            title_value = next(iter(values)) if len(values) == 1 else None
        if title_value is not None and _default_statement(statement) and abs(statement.value_m - title_value) > LEVEL_TOL_M:
            status = LEVEL_CONTRADICTS_TITLE
            flags.append(f"view_title_states:{_value_text(title_value)}")
        if statement.scope_kind == "axis_range" and statement.scope_labels and frame_id is not None:
            patches = registry.patches.get(_vid(view), ()) if view is not None else ()
            named_zones, found = _note_zones(frame_by_id[frame_id], statement, patches)
            flags.extend(found)
            if named_zones:
                located = [zone.zone_id for zone in named_zones]
            for zone in named_zones:
                known = note_zones.get(zone.zone_id)
                if known is not None:
                    zone = replace(zone, derived_from=tuple(sorted(set(known.derived_from) | set(zone.derived_from))))
                note_zones[zone.zone_id] = zone
        handles = tuple(dict.fromkeys(handle for item in items for handle in item.handles))
        first = drawing_order.get(statement.drawing_id, len(views))
        view_rank = order[_vid(view)] if view is not None else (first, -1)
        source = LevelSource(
            drawing_id=statement.drawing_id,
            formal_number=statement.formal_number,
            view_key=statement.view_key,
            source_kind=statement.source_kind,
            handles=handles,
            text=statement.text,
            written=statement.written,
            name=None,
            value_m=statement.value_m,
            value_range_m=statement.value_range_m,
            nature=statement.nature,
            role_hint=statement.role_hint,
            scope_kind=statement.scope_kind,
            scope_text=statement.scope_text,
            zone_ids=tuple(located),
            status=status,
            count=len(items),
            flags=tuple(flags),
        )
        sources.append(_Src(frame_id, (view_rank, 2, statement.text, str(statement.value_m)), source))

    sources.sort(key=lambda item: (item.order, item.source.handles))
    levels, view_levels = _assemble_levels(sources, title_sources, views)
    return levels, view_levels, note_zones


def _default_statement(statement: LevelStatement) -> bool:
    """A note stating the elevation of everything on its view not marked otherwise: the slab
    top without a scope, or a beam top under a default clause (``未注明…``)."""

    if statement.value_m is None or statement.nature != NATURE_STRUCTURAL or statement.scope_kind is not None:
        return False
    if statement.source_kind == "slab_note":
        return True
    return statement.source_kind == "beam_note" and DEFAULT_CLAUSE_RE.search(statement.text) is not None


def _note_zones(frame: Frame, statement: LevelStatement, patches: Sequence[Patch]) -> tuple[list[Zone], list[str]]:
    """The axis rectangles an axis-scoped note names: between its labels, across the other
    orientation's axes of each patch of its view drawing both labels (across the whole frame for
    a note on no registered view or on a view not drawing them). A note naming one axis names a
    line, not a rectangle: no zone (flag ``axis_scope_single_axis:<label>``)."""

    labels = tuple(dict.fromkeys(statement.scope_labels[:1] + statement.scope_labels[-1:]))
    named = {orientation: {axis.label: axis.coord_mm for axis in frame.axes(orientation) if axis.label} for orientation in ("x", "y")}
    orientation = statement.scope_orientation
    if orientation not in named:
        orientation = next((item for item in ("x", "y") if all(label in named[item] for label in labels)), None)
    unknown = [label for label in labels if orientation is None or label not in named[orientation]]
    if unknown:
        return [], [f"axis_scope_unknown_labels:{','.join(unknown)}"]
    other = "y" if orientation == "x" else "x"
    if not named[other]:
        return [], [f"axis_scope_unknown_labels:{other}"]
    first, second = min(labels, key=named[orientation].__getitem__), max(labels, key=named[orientation].__getitem__)
    if named[orientation][first] == named[orientation][second]:
        return [], [f"axis_scope_single_axis:{first}"]
    flags: list[str] = []

    def drawn(patch: Patch, which: str) -> list[str]:
        return [label for label in (patch.drawn_x if which == "x" else patch.drawn_y) if label in named[which]]

    holding = [patch for patch in patches if first in drawn(patch, orientation) and second in drawn(patch, orientation)]
    if patches and not holding:
        flags.append(f"axis_scope_outside_view:{first}-{second}")
    spans = [drawn(patch, other) for patch in holding if drawn(patch, other)] or [list(named[other])]
    zones: dict[str, Zone] = {}
    for across in spans:
        low, high = min(across, key=named[other].__getitem__), max(across, key=named[other].__getitem__)
        key = (first, second, low, high) if orientation == "x" else (low, high, first, second)
        zone_id = f"zone:{frame.frame_id}:{key[0]}-{key[1]}/{key[2]}-{key[3]}"
        zones[zone_id] = Zone(
            zone_id=zone_id,
            frame_id=frame.frame_id,
            kind="axis_rectangle",
            x_range=(key[0], key[1]),
            y_range=(key[2], key[3]),
            bbox_mm=(named["x"][key[0]], named["y"][key[2]], named["x"][key[1]], named["y"][key[3]]),
            derived_from=(("axis_scoped_note", statement.drawing_id, statement.formal_number, statement.view_key or "", statement.text),),
            views=(),
        )
    return sorted(zones.values(), key=lambda zone: (zone.bbox_mm, zone.zone_id)), flags


def _merge_zones(frames: Sequence[Frame], zones: Sequence[Zone], extra: Mapping[str, Zone]) -> list[Zone]:
    """``zones`` with the note zones added (or their derivations merged into a zone of the same
    axes), the frame zone first and the axis rectangles by position, per frame."""

    if not extra:
        return list(zones)
    known = {zone.zone_id: zone for zone in zones}
    for zone_id, zone in extra.items():
        if zone_id in known:
            merged = set(known[zone_id].derived_from) | set(zone.derived_from)
            known[zone_id] = replace(known[zone_id], derived_from=tuple(sorted(merged, key=lambda item: (item[1], item[3], item[0], item[4]))))
        else:
            known[zone_id] = zone
    out: list[Zone] = []
    for frame in frames:
        here = [zone for zone in known.values() if zone.frame_id == frame.frame_id]
        out.extend(zone for zone in here if zone.kind == "frame")
        out.extend(sorted((zone for zone in here if zone.kind != "frame"), key=lambda zone: (zone.bbox_mm or (0.0, 0.0, 0.0, 0.0), zone.zone_id)))
    return out


def _assemble_levels(
    sources: Sequence[_Src], title_sources: Mapping[tuple[str, str], list[tuple[str, _Src]]], views: Sequence[SubView]
) -> tuple[tuple[Level, ...], dict[tuple[str, str], ViewLevel]]:
    position_of = {id(item): position for position, item in enumerate(sources)}
    members: dict[str, list[int]] = {}
    level_frame: dict[str, str | None] = {}
    level_value: dict[str, float | None] = {}
    level_nature: dict[str, str] = {}
    level_range: dict[str, tuple[float, float] | None] = {}
    level_reason: dict[str, str | None] = {}
    status_of: dict[int, str] = {}
    level_of: dict[int, str] = {}

    stated = [index for index, item in enumerate(sources) if item.source.value_m is not None]
    for index in stated:
        item = sources[index]
        value = round(item.source.value_m, 3)
        level_id = _level_id(item.frame_id, value, item.source.nature)
        if level_id not in members:
            members[level_id] = []
            level_frame[level_id] = item.frame_id
            level_value[level_id] = value
            level_nature[level_id] = item.source.nature
            level_range[level_id] = None
            level_reason[level_id] = None
        members[level_id].append(index)
        level_of[index] = level_id
        status_of[index] = LEVEL_CONTRADICTS_TITLE if item.source.status == LEVEL_CONTRADICTS_TITLE else LEVEL_STATED

    for index, item in enumerate(sources):
        if item.source.value_m is not None or item.source.value_range_m is None:
            continue
        low, high = sorted(item.source.value_range_m)
        target = next(
            (
                level_id for level_id in members
                if level_frame[level_id] == item.frame_id
                and level_nature[level_id] == item.source.nature
                and level_value[level_id] is not None
                and abs(level_value[level_id] - low) <= LEVEL_TOL_M
            ),
            None,
        )
        if target is None:
            target = _range_id(item.frame_id, low, high, item.source.nature)
            if target not in members:
                members[target] = []
                level_frame[target] = item.frame_id
                level_value[target] = None
                level_nature[target] = item.source.nature
                level_range[target] = None
                level_reason[target] = None
        current = level_range[target]
        level_range[target] = (low, high) if current is None else (min(current[0], low), max(current[1], high))
        members[target].append(index)
        level_of[index] = target
        status_of[index] = LEVEL_STATED

    named_values: dict[tuple[str | None, str], set[float]] = {}
    named_refs: dict[tuple[str | None, str], list[int]] = {}
    for index in stated:
        source = sources[index].source
        if source.name and source.nature == NATURE_STRUCTURAL and status_of[index] == LEVEL_STATED:
            key = (sources[index].frame_id, level_name_key(source.name))
            named_values.setdefault(key, set()).add(round(source.value_m, 3))
            named_refs.setdefault(key, []).append(index)
    lender_of: dict[int, tuple[str | None, str]] = {}
    for index, item in enumerate(sources):
        source = item.source
        if source.value_m is not None or source.value_range_m is not None or not source.name:
            continue
        name_key = level_name_key(source.name)
        lender = (item.frame_id, name_key) if (item.frame_id, name_key) in named_values else (None, name_key)
        values = named_values.get(lender, set())
        target = None
        if len(values) == 1:
            candidate = _level_id(item.frame_id, next(iter(values)), NATURE_STRUCTURAL)
            if candidate in members:
                target = candidate
            reason = "identical_name_valued_in_other_frame_only"
        elif len(values) > 1:
            reason = "identical_name_with_several_values"
        elif any(key[1] == name_key for key in named_values):
            reason = "identical_name_valued_in_other_frame_only"
        else:
            reason = "no_identical_name_with_value"
        if target is not None:
            members[target].append(index)
            level_of[index] = target
            status_of[index] = LEVEL_BORROWED
            lender_of[index] = lender
            continue
        level_id = _name_id(item.frame_id, source.name)
        if level_id not in members:
            members[level_id] = []
            level_frame[level_id] = item.frame_id
            level_value[level_id] = None
            level_nature[level_id] = NATURE_STRUCTURAL
            level_range[level_id] = None
            level_reason[level_id] = reason
        members[level_id].append(index)
        level_of[index] = level_id
        status_of[index] = LEVEL_UNRESOLVED

    levels: list[Level] = []
    for level_id, indices in members.items():
        items = [sources[index] for index in sorted(indices)]
        final_sources = tuple(replace(item.source, status=status_of[index]) for index, item in zip(sorted(indices), items))
        stated_sources = [source for source in final_sources if source.status == LEVEL_STATED]
        counted = [source for source in final_sources if source.status != LEVEL_CONTRADICTS_TITLE]
        names: list[str] = []
        for source in counted:
            if source.name and source.name not in names and (source.status == LEVEL_STATED or level_value[level_id] is None):
                names.append(source.name)
        nature = level_nature[level_id]
        located = stated_sources or counted
        zone_ids = tuple(dict.fromkeys(zone_id for source in located for zone_id in source.zone_ids))
        zoned = [source for source in located if source.zone_ids]
        room_only = bool(zoned) and all(source.scope_kind == "room" for source in zoned)
        hints = {source.role_hint for source in counted if source.role_hint and not (room_only and source.scope_kind == "room")}
        if nature == NATURE_BOTTOM:
            role = ROLE_FOUNDATION
        elif level_value[level_id] is None and level_range[level_id] is None and names:
            role = _name_role(level_name_key(names[0]))
        else:
            role = next((name for name in _ROLE_RANK if name in hints), None)
        if stated_sources:
            status = LEVEL_STATED
        elif counted:
            status = LEVEL_UNRESOLVED
        else:
            status = LEVEL_CONTRADICTS_TITLE
        if room_only:
            zone_status = ZONE_ROOM_ONLY
        else:
            zone_status = ZONE_ONE if len(zone_ids) == 1 else (ZONE_SEVERAL if zone_ids else ZONE_NONE)
        levels.append(
            Level(
                level_id=level_id,
                frame_id=level_frame[level_id],
                names=tuple(names),
                value_m=level_value[level_id],
                value_range_m=level_range[level_id],
                nature=nature,
                role=role,
                zone_id=zone_ids[0] if zone_status == ZONE_ONE else None,
                zone_ids=zone_ids,
                sources=final_sources,
                status=status,
                support=len({source.drawing_id for source in stated_sources}),
                support_kinds=tuple(sorted({source.source_kind for source in stated_sources})),
                reason=level_reason[level_id] if status == LEVEL_UNRESOLVED else None,
                zone_status=zone_status,
            )
        )
    frame_rank: dict[str | None, int] = {}
    for level in levels:
        if level.frame_id not in frame_rank:
            frame_rank[level.frame_id] = 0 if level.frame_id == MAIN_FRAME else (2 if level.frame_id is None else 1)

    def level_key(level: Level) -> tuple[Any, ...]:
        if level.value_m is not None:
            head = (0, level.value_m)
        elif level.value_range_m is not None:
            head = (0, level.value_range_m[0])
        else:
            head = (1, 0.0)
        return (frame_rank[level.frame_id], level.frame_id or "", head, _NATURE_RANK.get(level.nature, 9), level.level_id)

    levels.sort(key=level_key)
    level_by_id = {level.level_id: level for level in levels}

    view_levels: dict[tuple[str, str], ViewLevel] = {}
    for view in views:
        level_range_ = view.level_range
        if level_range_ is None:
            continue
        refs: list[LevelEndRef] = []
        for end_name, item in title_sources.get(_vid(view), []):
            source = item.source
            level_id = level_of.get(position_of[id(item)])
            status = status_of.get(position_of[id(item)], LEVEL_UNRESOLVED)
            value = source.value_m
            borrowed: tuple[tuple[str, tuple[str, ...]], ...] = ()
            if status == LEVEL_BORROWED and level_id is not None:
                value = level_by_id[level_id].value_m
                refs_here = [sources[ref].source for ref in named_refs.get(lender_of[position_of[id(item)]], [])]
                grouped: dict[str, list[str]] = {}
                for ref in refs_here:
                    grouped.setdefault(ref.drawing_id, [])
                    for handle in ref.handles:
                        if handle not in grouped[ref.drawing_id]:
                            grouped[ref.drawing_id].append(handle)
                borrowed = tuple((drawing_id, tuple(handles)) for drawing_id, handles in grouped.items())
            refs.append(LevelEndRef(end_name, source.written, source.name, value, level_id, status, borrowed))
        statuses = {ref.status for ref in refs}
        if LEVEL_UNRESOLVED in statuses:
            overall = LEVEL_UNRESOLVED
        elif LEVEL_BORROWED in statuses:
            overall = LEVEL_BORROWED
        else:
            overall = LEVEL_STATED
        view_levels[_vid(view)] = ViewLevel(
            kind="single" if level_range_.kind == "at" else "range",
            raw=level_range_.raw,
            title_handles=tuple(view.title.handles) if view.title is not None else tuple(level_range_.handles),
            ends=tuple(refs),
            status=overall,
            scope=level_range_.scope,
        )
    return tuple(levels), view_levels


# --------------------------------------------------------------------------- datum


def _datum(statements: Sequence[LevelStatement]) -> Datum | None:
    """The ±0.000 datum; None when the notes state neither it nor any absolute elevation."""

    stated = [statement for statement in statements if statement.kind == "datum" and statement.absolute_m is not None]
    written = [statement for statement in statements if statement.kind in ("absolute_check", "absolute") and statement.absolute_m is not None]
    if not stated and not written:
        return None
    values = sorted({round(statement.absolute_m, 4) for statement in stated})
    absolute = values[0] if len(values) == 1 else None
    system = stated[0].system if stated else None

    def matches(other: str | None) -> bool | None:
        mine, theirs = _system_key(system), _system_key(other)
        return None if mine is None or theirs is None else mine == theirs

    checks = []
    absolutes = []
    for statement in written:
        same = matches(statement.system)
        known = absolute if same is not False else None
        if statement.kind == "absolute_check":
            computed = round(statement.value_m + known, 4) if statement.value_m is not None and known is not None else None
            agrees = None if computed is None else abs(computed - statement.absolute_m) <= DATUM_TOL_M
            checks.append(DatumCheck(
                statement.drawing_id, statement.formal_number, statement.handles, statement.text, statement.value_m,
                statement.absolute_m, computed, statement.approximate, statement.system, agrees, same,
            ))
        else:
            absolutes.append(AbsoluteStatement(
                statement.drawing_id, statement.formal_number, statement.handles, statement.text, statement.subject,
                statement.absolute_m, statement.system, round(statement.absolute_m - known, 4) if known is not None else None, same,
            ))
    if absolute is not None:
        status = DATUM_STATED
    else:
        status = DATUM_CONFLICT if stated else DATUM_NOT_STATED
    return Datum(
        relative_m=0.0,
        absolute_m=absolute,
        system=system,
        status=status,
        sources=tuple((statement.drawing_id, statement.formal_number, statement.handles, statement.text) for statement in stated),
        checks=tuple(checks),
        absolute_statements=tuple(absolutes),
    )


def _system_key(system: str | None) -> str | None:
    """Comparable name of an elevation system (``85高程`` = ``1985国家高程``; ``黄海高程`` without a
    year is the 1956 one); None for an unnamed or generic one (``高程``, ``绝对高程``)."""

    if not system:
        return None
    match = re.fullmatch(r"(\d{2,4})?(.*?)高程", system.strip())
    if match is None:
        return system.strip()
    year = int(match.group(1)) if match.group(1) else None
    if year is not None and year < 100:
        year += 1900
    name = re.sub(r"国家|基准|系统?|绝对", "", match.group(2))
    if name == "黄海" and year != 1985:
        return f"{year or 1956}:黄海"
    if name in ("", "黄海"):
        return f"{year or 1985}:national" if year or "国家" in match.group(2) else None
    return f"{year}:{name}" if year else name


# --------------------------------------------------------------------------- fingerprint


def _fingerprint(
    sheets: Sequence[Sheet],
    statements: Sequence[LevelStatement],
    missing: Sequence[tuple[str, str]],
    units: Mapping[tuple[str, str], UnitFactor],
    *,
    external: bool,
) -> str:
    """Hash of everything the skeleton is built from: library versions, each sheet (number,
    title, paper scale, layer roles, flags, and its source revision or else its full content),
    the unit factors, the missing sheets and injected statements."""

    payload: dict[str, Any] = {
        "reader_version": READER_VERSION,
        "skeleton_version": SKELETON_VERSION,
        "sheets": [
            [
                sheet.drawing_id, sheet.formal_number, sheet.title, sheet.paper_scale, _roles_digest(sheet.layer_roles),
                list(sheet.flags), sheet.source_revision or _content_digest(sheet),
            ]
            for sheet in sheets
        ],
        "units": [[list(key), _plain(units[key])] for key in sorted(units)],
        "missing": [list(item) for item in missing],
    }
    if external:
        payload["statements"] = _statements_digest(statements)
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def _content_digest(sheet: Sheet) -> str:
    """Hash of every entity field but the row index (geometry, text, layer, role, block…)."""

    digest = hashlib.sha256()
    names = [item.name for item in fields(Entity) if item.name != "index"]
    for entity in sheet.entities:
        digest.update(repr(tuple(getattr(entity, name) for name in names)).encode("utf-8"))
        digest.update(b"\n")
    return "content:" + digest.hexdigest()


def _roles_digest(roles: Mapping[str, str] | None) -> str:
    items = sorted((str(key), str(value)) for key, value in (roles or {}).items())
    return "roles:" + hashlib.sha256(json.dumps(items, ensure_ascii=False).encode("utf-8")).hexdigest()


def _statements_digest(statements: Sequence[LevelStatement]) -> str:
    plain = [_plain(statement) for statement in statements]
    return hashlib.sha256(json.dumps(plain, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


__all__ = [
    "AXIS_TOL_MM",
    "AbsoluteStatement",
    "AxisSource",
    "BreakLine",
    "Datum",
    "DatumCheck",
    "Frame",
    "FrameAxis",
    "FrameLink",
    "FramePoint",
    "GridRef",
    "LabelConflict",
    "Level",
    "LevelEndRef",
    "LevelSource",
    "LevelStatement",
    "Patch",
    "PlanExtent",
    "ProjectSkeleton",
    "SKELETON_VERSION",
    "ScheduleFrame",
    "SecondaryAxis",
    "ViewLevel",
    "ViewRegistration",
    "Zone",
    "build_skeleton",
    "collect_level_statements",
    "skeleton_cache_key",
    "skeleton_from_sheets",
]
