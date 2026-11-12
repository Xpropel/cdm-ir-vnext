"""Structural drawing readers: common base shared by the column and slab readers.

Interface reference
===================

Pipeline::

    port  = CompilerSheetEntityPort(outputs_root)      # cdm_ir.capabilities.sheet_entities, read-only
    sheet = load_sheet(port, "08/33")                   # or the internal id "57C41"
    views = split_subviews(sheet)                       # reading order: rows top-down, then left-right;
                                                        # split_sheet(sheet) also lists what no view holds
    unit  = project_unit_factor(port, view)             # plans: own 1:N, or the best congruent peer of
                                                        # the whole project (05/33, 06/33, 18/33 need one);
                                                        # detail_unit_factor(view) for schedule sections
    mm    = unit.to_mm(length_in_drawing_units)         # None unless unit.status == "proven"
    rng   = view.level_range or parse_level_range(text, handles=(...))
    key   = mark_key("KZ-1")                            # "KZ1"; exact comparison only

Everything is deterministic: no LLM, no network, no writes. All records are frozen
dataclasses with slots; collections inside them are tuples, frozensets or
read-only mappings.

``entities`` — one sheet
------------------------
``Sheet``
    ``drawing_id`` (internal id, ``57C41``), ``formal_number`` (``08/33``), ``title``,
    ``frame_bbox``, ``drawing_area`` (inside the frame border, left of the title-block
    strip), ``title_block`` (the strip; None when not found), ``paper_scale`` (drawing
    units per paper mm *of the frame*, used only for tolerances), ``entities``,
    ``source_revision`` (presenter-view ``artifact_fingerprint``), ``layer_roles``,
    ``skipped`` (reason → count of rows dropped), ``handle_index``, ``grid``, ``context``
    (the sheet's ``documents/sheet_contexts.jsonl`` row, possibly empty), ``flags``
    (``layer_roles_pkpm_default`` or ``layer_roles_pkpm_default_after_error`` when the
    dialect pack supplied no layer roles).
    Methods: ``find(handle) -> tuple[Entity, ...]`` (every occurrence, including nested
    rows whose INSERT owner is ``handle``), ``entity(handle)`` (first top-level
    occurrence), ``query(box, *, tol=0.0, predicate=None)``, ``texts()``,
    ``in_drawing_area(entity, tol=0.0)``.
    Sheets compare and hash by identity (``eq=False``). Results derived from a sheet (its
    split, its views' unit factors) are cached on the sheet itself and go with it.
``Entity``
    ``index`` (position in ``Sheet.entities``), ``handle`` (upper-case hex, no ``0x``),
    ``occurrence_id``, ``dxf`` (``LINE``, ``MTEXT``, ``DIMENSION_LINEAR``…), ``kind``
    (presenter ``graphic_kind``: segment, polyline, circle, arc, text, insert, hatch,
    dimension…), ``layer``, ``role`` (see layer roles below; None when unknown),
    ``bbox``, ``nested`` (inside a block insert), ``owner_handle`` (the top-level INSERT
    for nested rows and ATTRIBs, else ``handle``), ``points``, ``closed``, ``bulges``,
    ``radius``, ``text: TextInfo | None``, ``block_name``, ``line_kind``,
    ``dimension: DimensionInfo | None``. Properties ``center``, ``is_text``, ``width``,
    ``height``; ``segments(*, include_bulged=False)`` gives straight pieces.
``TextInfo``
    ``raw`` (verbatim presenter text), ``value`` (normalised, see below), ``symbols``,
    ``flags`` (normalisation flags, plus ``rotation_in_radians`` when the rotation came from
    presenter ``text.rotation_deg``, which holds radians, because the row had no label
    rotation), ``height``, ``rotation_deg``, ``origin`` (insertion point), ``horiz``
    (0 left, 1 centre, 2 right), ``vert`` (0 baseline, 1 bottom, 2 middle, 3 top),
    ``width_factor``, ``center``, ``box``, ``markup`` (MTEXT source when it differs from
    ``raw``). ``box``/``center`` are estimated from alignment, height and glyph count;
    presenter ``bbox`` ignores MTEXT alignment, so use ``text.box`` for text geometry.
``TextSymbol`` (``token``, ``code``, ``source``, ``raw``; ``is_rebar_grade``) and
``NormalizedText`` (``raw``, ``value``, ``symbols``, ``flags``) come from
``normalize_text(raw, *, mtext=False)``.
``DimensionInfo``: ``subtype``, ``measurement``, ``text``, ``def_point``, ``ext_point1``,
``ext_point2`` (native DIMENSION entities only; PKPM chains are exploded lines and text).

Text normalisation (``TextInfo.value``):
    ``\\r\\n`` and a lone ``\\r`` → newline; MTEXT codes stripped (``\\P`` → newline; stacks
    ``\\S a/b;``, ``\\S a#b;`` and ``\\S a^b;`` → ``a/b``, while a ``^`` stack with one empty part
    is a super- or subscript and joins: ``DJ{\\S^P;}07`` → ``DJP07``); NFKC width folding
    (which also makes circled digits plain); dashes, including those NFKC keeps (en/em
    dash, minus sign), → ``-``, tildes → ``~``, ``×``/``X`` between digits → ``x``;
    ``%%c`` → ``Φ``, ``%%d`` → ``°``, ``%%p`` → ``±``, ``%%%`` → ``%``; super/subscript
    switches ``%%140``–``%%143`` removed. Rebar-grade glyphs stay as ``%%130``–``%%139``
    tokens whichever spelling the DWG used (``%%132``, the C1 control character
    ``\\x84``, private-use U+E532); they are never translated to steel grades.
    ``raw`` always keeps the original string.

Layer roles: ``layer_role_table()`` reads ``layer_roles`` from the active structure
dialect pack when it has one, otherwise the PKPM prior ``DEFAULT_LAYER_ROLES``
(``AXIS`` → axis, ``AXIS-DIM`` → axis_annotation, ``COLU-DE`` → column_detail,
``图名底线`` → title_underline, ``SM`` → note, ``TAB-TEXT`` → table_text, …);
``layer_role_source()`` also says which (``dialect_pack``, ``pkpm_default`` or
``pkpm_default_after_error``). Roles are hints; nothing below depends on a layer name
alone except the frame border and title-block search.

``load_sheet(port, drawing_id)`` accepts an internal id or a formal number in any case.
It raises ``SheetNotFound`` when the port cannot resolve or read the sheet, and
``SheetCorrupt`` (a ``SheetNotFound``) when rows are truncated, malformed or missing, or
when ``index.json`` exists but cannot be read (a missing one is allowed); a partial
sheet is never returned. Sheets are cached by the port's ``cache_token`` (the
entity file, ``index.json`` and the sheet's own context row): at most 8 are kept alive,
and a sheet someone still holds is handed out again for an unchanged token instead of
being rebuilt. ``clear_sheet_cache()`` forgets every sheet and everything derived from
them, also on sheets still held elsewhere. ``READER_VERSION`` (``"readers/4"``) names
the readers' output; any change to what they return bumps it (it keys the sheet cache
and goes into the revision hash of facts built on them).
``SheetSource`` is the port protocol (``drawing_ids``, ``resolve_drawing_id``,
``drawing_info``, ``sheet_index``, ``iter_entity_rows``, ``sheet_context``,
``cache_token``; ``drawing_ids`` is used only by ``project_unit_factor``).
``build_sheet(drawing_id, rows, *, index=None, formal_number="", title="",
layer_roles=None, context=None)`` is the pure constructor used by tests.

``subviews`` — views of a sheet
-------------------------------
``split_sheet(sheet) -> SheetSplit`` (cached on the sheet) and
``split_subviews(sheet) -> tuple[SubView, ...]`` (its ``views``).
``SheetSplit``: ``sheet``, ``views``, and ``OffView`` (``entity``, ``reason``) tuples for every
    entity in no view: ``shared`` (``shared_note``: a note block no title owns, or a glyph
    drawn over one; ``separator``: lines dividing the views), ``unassigned``
    (``loose_note_text``, ``unplaced``) and ``excluded`` (``frame``, ``title_block``,
    ``outside_drawing_area``); ``view_of(entity) -> SubView | None``.
``SubView``
    ``key`` (``"primary"`` when the sheet has exactly one plan or schedule view, generic
    tables such as ``材料表`` not counting when another one is there; otherwise the title
    text without whitespace, ``#2``… for repeats, ``"untitled"``),
    ``index`` (reading order), ``kind`` (``plan`` | ``schedule`` | ``detail`` | ``notes``
    | ``untitled``), ``view_type`` (``column_plan``, ``slab_plan``, ``beam_plan``,
    ``beam_slab_plan``, ``foundation_plan``, ``column_schedule``, ``table``,
    ``formwork``, ``detail``, ``general_notes`` or None), ``title: ViewTitle | None``,
    ``bbox``, ``entities`` (top-level members plus their nested rows), ``axes``,
    ``notes`` (blocks inside the view), ``shared_notes`` (blocks no view owns, e.g. the
    column notes of 33/33), ``basis`` (how the split was decided), ``sheet``,
    ``members`` (entity indices). Properties ``drawing_id``, ``level_range``; methods
    ``contains(entity)``, ``axis(label, orientation=None)`` (None when missing or
    ambiguous), ``axis_table(orientation) -> {label: coord}``, ``texts()``.
``ViewTitle``: ``text`` (fragments joined top to bottom), ``raw`` (fragments joined with
    newlines), ``handles``, ``bbox``, ``text_height``, ``cue``, ``underline_handles``,
    ``scale: ScaleText | None`` (the view's own ``1:N``), ``level_range``.
``Axis``: ``label`` (None for unlabelled grid lines), ``orientation`` (``vertical`` lines
    have an x ``coord``; ``horizontal`` lines a y ``coord``), ``extent``, ``line_handles``,
    ``label_handles``, ``bubble_handles``, ``flags`` (``unlabeled``; ``stub`` for an
    unlabelled line shorter than ``AXIS_STUB_PAPER_MM`` paper mm, never a dimension stop;
    ``duplicate_label``). Labels are 1–2 digits with an optional letter or prime (``12``,
    ``12A``, ``1'``), 1–2 letters with up to 2 digits (``A``, ``A1``), or subsidiary axes
    (``1/A``, ``A/1``); ``250`` is not a label. A bubble circle with no grid line, whose
    label a lined axis of the view already has, is not an axis.
``NoteBlock``: ``header`` (``说明``/``注``… or None), ``header_handle``, ``lines``
    (``NoteLine``: ``text``, ``raw``, ``handle``, ``bbox``, ``item``), ``items``
    (``NoteItem``: ``number``, ``text``, ``handles``), ``bbox``, ``handles``; ``text``.
    Lines are in reading order (rows by top edge, then left to right). A block is led by a
    header, led by a section heading (``(二)设计依据``, ``八.沉降观测``; the heading is the
    first item, ``header`` stays None) or numbered. A section heading always starts a
    block, never continues one; a heading line with nothing under it is no block, like a
    lone numbered line. A numbered list broken by a gap continues across it (items
    ``1``–``10`` then ``11``…) up to where the joined part's numbering restarts, and a
    phrase on the same row just right of a line continues that line.
``NOTE_HEADER_RE`` matches a header line (group 1 the header word, group 2 the rest) and
    ``NOTE_ITEM_RE`` an item number at the start of a line (group 1 the number); both are
    stable for readers that re-split note lines.

Titles are single-line CJK texts ending ``图``/``表``/``大样``/``详图``/``节点``/``剖面``/``构造``/``做法``
(a title ending ``构造``/``做法`` is a ``detail``; ``构造柱…平面图`` stays a plan), at
least 1.5 × the sheet's median text height, without ``见``, and with a cue (``cue``):
``scale_text`` (a ``1:N`` on its line or its underline), ``underline`` (a free-standing
line under it), ``large_text`` (twice the median height, outside note blocks),
``standalone_text`` (no layer role, outside note blocks, not on a leader shelf, an
underline or a table cell; a table title may sit on its table's top edge), or
``sheet_title`` (a single-view sheet with no title found takes the catalogue title,
citing the title-block text that spells it). A view takes the
pieces of drawing whose title is under them within 4 % of the sheet's size, the largest
title winning, then the nearest. A generic table title (``…表``) at the top edge of a
piece heads it: it owns that table's ruled grid and nothing above it; what only nearly
touches the grid is a piece of its own. A piece with no title under it continues the
titled piece it nearly touches (two text heights), else takes a title beside it, else
joins the nearest view within 4 % of the sheet's size only if that view is at least as
large (ties: the nearest member, then the larger view); otherwise it is ``untitled``.
Nothing is placed across a line that divides the sheet, and a schedule view whose table
was found (headed by or above its title) takes nothing from outside that frame.

Guarantees: ``views``, ``shared``, ``unassigned`` and ``excluded`` partition
``sheet.entities``; nested rows follow their top-level owner. An entity goes by majority
overlap: more than half inside the title block (and not more inside the drawing area) is
``title_block``, at most half inside the drawing area is ``outside_drawing_area``, so
nothing straddling an edge is dropped silently. Frame and title-block entities belong to
no view. Axes are computed per view, so two views reusing labels (29/33, 30/33) never
share axes.

``scale`` — drawing units to millimetres
----------------------------------------
``project_unit_factor(port, view) -> UnitFactor`` is the readers' entry point: the view's
own evidence, or the best peer among every self-proven view behind ``port``, so the
answer never depends on which other views the caller holds (the peer index is cached
per project state and dropped by ``clear_sheet_cache()``; an unreadable sheet adds the
note ``peer_sheet_unreadable:<id>``). ``unit_factor(view, *, peers=())`` weighs only the
peers given (none: own evidence only) and ``project_unit_factors(views)`` runs it over
many views keyed by ``(drawing_id, view_key)``; given every view of the project both
equal ``project_unit_factor``. ``detail_unit_factor(view)`` for schedule section details.
``UnitFactor``: ``status`` (``STATUS_PROVEN`` = ``"proven"`` or ``STATUS_UNRESOLVED`` =
    ``"unit_unresolved"``), ``mm_per_unit`` (None unless proven), ``basis``, ``reasons``
    (why not proven), ``scale_text``, ``paper``, ``dimension_mode``, ``dimension_checks``
    (agreeing), ``dissenting_checks``, ``rejected_checks`` (ends not on axes or text off
    the span centre), ``section_checks``, ``peer``, ``notes``; ``proven``, ``handles``
    (every CAD handle used as evidence), ``to_mm(length_units)``, ``as_fact()``.
``DimensionCheck``: ``text_handle``, ``value_text``, ``value``, ``orientation``, ``start``,
    ``end``, ``span`` (drawing units between the two stops), ``ratio`` (value / span),
    ``start_ref``/``end_ref`` (axis or outline edge each stop lies on), ``status``
    (``accepted``, ``off_centre``, ``end_not_on_axis``, ``end_not_on_outline``), ``source``
    (``exploded`` or ``native``), ``handles``.
``ScaleText`` (``raw``, ``denominator``, ``handle``, ``bbox``), ``PaperMatch`` (``name``,
``paper_mm``, ``units_per_paper_mm``, ``frame_size``), ``SectionCheck`` (``text_handle``,
``outline_handle``, ``value_text``, ``b``, ``h``, ``width_units``, ``height_units``,
``ratio``, ``swapped``, ``status``), ``PeerEvidence`` (``drawing_id``, ``view_key``,
``scale_text_handle``, ``mm_per_unit``, ``intervals``, ``max_interval_error``,
``shared_labels``, ``formal_number``).

Proof rule (plans): two independent pieces of evidence must agree within 0.5 %:
(1) the view's own ``1:N`` text (N ≥ 5), converted through the frame's paper size; and
(2) the mode of ``dimension value / span`` over dimensions whose *both* stops lie on the
view's axes (at least 3 checks, at least 60 % of them in the mode). A dimension's span is
taken between its own ticks or extension lines, never from where its text sits, so the
secondary-beam subdivisions that give 50/25/20 by position never count, and neither do
``stub`` axes. A view without its own scale text is proven only through a peer (basis
``("axis_dimension_mode", "peer_grid_scale_text")``): the view's own dimension mode must
agree with the peer's factor, its uniquely labelled axis grid must be congruent with the
peer's over at least 3 intervals, and the peer must be proven by its own ``1:N`` (a
borrowed factor is never lent on). The best peer has the most congruent intervals, then
the lowest formal number, then view key and drawing id.
Proof rule (schedules): every ``b x h`` section text over its ``COLU-DE`` outline agrees
(at least 3), and detail dimensions whose stops lie on the same outline's edges agree
with it (basis ``("section_text_over_outline", "detail_dimension_mode")``).

``levels`` — level text
-----------------------
``parse_level_range(text, *, handles=()) -> LevelRange | None`` finds the first level
range (``至``, ``~`` or ``-`` between two ends) in ``text``, else a single ``X处`` /
named level, else None. ``parse_level(text) -> LevelEnd | None`` when the whole text is
one level.
``LevelEnd``: ``raw``, ``name`` (``基础顶面``, ``主屋面``, ``楼梯屋面``… or None), ``value_m``
    (None for a bare name), ``value_raw``; ``is_symbolic``.
``LevelRange``: ``raw`` (the matched source span, verbatim), ``kind`` (``range`` | ``at``),
    ``lower``, ``upper`` (equal for ``at``), ``separator``, ``scope`` (``9-10轴``…),
    ``handles``, ``basis``; ``contains(value_m, tol=0.0005)``, ``overlaps(other,
    tol=0.0005, *, touching=False)`` and ``touches(other, tol=0.0005)`` answer True, False,
    or None when the text cannot decide.
    Each range runs from its lower to its upper end: numeric ends written in reverse are
    swapped, and a range with a symbolic end is taken in written order, first end
    strictly lower. Ends compare by value within ``tol``; two ends with the same
    ``level_name_key`` are one level when at least one of them has no value, and order
    follows transitively. ``overlaps`` means a shared interior point: a positive length
    for two ranges, strictly inside for a single level against a range, equality for two
    single levels. Meeting only at an end is ``touches`` (``4.150~7.750`` and
    ``7.750~11.500``), and ``touching=True`` accepts either. ``基础顶面至标高7.750m``
    overlaps ``基础顶面 - (-0.050)`` (same named lower end) and touches ``7.750~15.250``.
Named ends are never given numbers by inference: "楼梯屋面" means 26.200 or 31.600
depending on the axis range, and that mapping is not a parsing question. A name needs a
qualifier before its suffix (``基础顶面``, ``主屋面``; bare ``屋面`` is the exception), so
``楼面``, member faces such as ``板顶面`` and anything containing ``标高`` are not level
names. ``±0.000`` (also ``%%p0.000``) is 0.0 and keeps its ``±`` in ``raw``.

``marks`` — member marks
------------------------
``mark_key(text) -> str | None``: when the whole text is one member mark of a family in
``MEMBER_FAMILIES`` (columns, wall columns, slabs, beams, walls, stairs, foundations,
canopies…), the upper-case family plus digits and optional letter suffix, hyphen and
width variants removed (``KZ-1``, ``kz1``, ``ＫＺ－１`` → ``KZ1``; ``WKL1``, ``TB1A``,
``DJP05``); None for grades and counts (``C35``, ``HRB400``, ``Q235``, ``MU15``, ``T4``,
``B4``). Serials have at most 3 digits (2 for ``Q``).
``same_mark(a, b)`` compares keys exactly, so ``KZ-1`` never matches ``KZ-10`` or
``KZ-01``. ``parse_mark(text, *, categories=None, handles=())`` and ``find_marks`` (case
insensitive, like ``parse_mark``) accept only ``MARK_FAMILIES`` (column, wall_column,
slab; no bare ``B`` or ``Z``) and return ``Mark`` (``raw``, ``key``, ``family``,
``category``, ``serial`` (digits as written, ``"01"``), ``handles``).

Non-guarantees
--------------
* Titles, axes and notes are found by geometry and wording rules measured on the PKPM
  drawings of this project; another drafting style may need new rules. A view whose
  title is not found joins a neighbour at least its size or becomes ``untitled``; titles
  that are not CJK wording, such as the underlined ``GDL1`` of a steel assembly (31/33),
  are not found.
* ``paper_scale`` and any millimetre value are different things: only a proven
  ``UnitFactor`` converts lengths. Unresolved views must not emit millimetres.
* Axis labels are not checked against each other across views or sheets.
* Note blocks give lines and numbered items; reading their content (default slab
  thickness, top level) is the slab reader's job.
* ``TextInfo.box`` is an estimate (CJK glyph = 1 x height, others 0.6 x height).
"""

from __future__ import annotations

from .entities import (
    DEFAULT_LAYER_ROLES,
    READER_VERSION,
    REBAR_GRADES,
    REBAR_SYMBOL_CODES,
    Box,
    DimensionInfo,
    Entity,
    GridIndex,
    NormalizedText,
    Point,
    Sheet,
    SheetCorrupt,
    SheetNotFound,
    SheetSource,
    TextInfo,
    TextSymbol,
    box_center,
    box_contains,
    box_gap,
    box_of,
    box_size,
    box_union,
    boxes_intersect,
    build_sheet,
    clear_sheet_cache,
    entity_from_row,
    fold_text,
    handle_key,
    layer_role,
    layer_role_source,
    layer_role_table,
    load_sheet,
    normalize_text,
    pad_box,
    point_in_box,
    strip_mtext,
)
from .levels import LEVEL_NAME_SUFFIXES, LevelEnd, LevelRange, level_name_key, parse_level, parse_level_range
from .marks import MARK_FAMILIES, MEMBER_FAMILIES, Mark, find_marks, mark_key, parse_mark, same_mark
from .scale import (
    STATUS_PROVEN,
    STATUS_UNRESOLVED,
    DimensionCheck,
    PaperMatch,
    PeerEvidence,
    ScaleText,
    SectionCheck,
    UnitFactor,
    axis_dimension_checks,
    detail_unit_factor,
    grid_congruence,
    paper_match,
    parse_scale_text,
    project_unit_factor,
    project_unit_factors,
    unit_factor,
)
from .subviews import (
    AXIS_STUB_PAPER_MM,
    NOTE_HEADER_RE,
    NOTE_ITEM_RE,
    Axis,
    NoteBlock,
    NoteItem,
    NoteLine,
    OffView,
    SheetSplit,
    SubView,
    ViewTitle,
    split_sheet,
    split_subviews,
)

__all__ = [
    "AXIS_STUB_PAPER_MM",
    "DEFAULT_LAYER_ROLES",
    "LEVEL_NAME_SUFFIXES",
    "MARK_FAMILIES",
    "MEMBER_FAMILIES",
    "NOTE_HEADER_RE",
    "NOTE_ITEM_RE",
    "READER_VERSION",
    "REBAR_GRADES",
    "REBAR_SYMBOL_CODES",
    "STATUS_PROVEN",
    "STATUS_UNRESOLVED",
    "Axis",
    "Box",
    "DimensionCheck",
    "DimensionInfo",
    "Entity",
    "GridIndex",
    "LevelEnd",
    "LevelRange",
    "Mark",
    "NormalizedText",
    "NoteBlock",
    "NoteItem",
    "NoteLine",
    "OffView",
    "PaperMatch",
    "PeerEvidence",
    "Point",
    "ScaleText",
    "SectionCheck",
    "Sheet",
    "SheetCorrupt",
    "SheetNotFound",
    "SheetSource",
    "SheetSplit",
    "SubView",
    "TextInfo",
    "TextSymbol",
    "UnitFactor",
    "ViewTitle",
    "axis_dimension_checks",
    "box_center",
    "box_contains",
    "box_gap",
    "box_of",
    "box_size",
    "box_union",
    "boxes_intersect",
    "build_sheet",
    "clear_sheet_cache",
    "detail_unit_factor",
    "entity_from_row",
    "find_marks",
    "fold_text",
    "grid_congruence",
    "handle_key",
    "layer_role",
    "layer_role_source",
    "layer_role_table",
    "level_name_key",
    "load_sheet",
    "mark_key",
    "normalize_text",
    "pad_box",
    "paper_match",
    "parse_level",
    "parse_level_range",
    "parse_mark",
    "parse_scale_text",
    "point_in_box",
    "project_unit_factor",
    "project_unit_factors",
    "same_mark",
    "split_sheet",
    "split_subviews",
    "strip_mtext",
    "unit_factor",
]
