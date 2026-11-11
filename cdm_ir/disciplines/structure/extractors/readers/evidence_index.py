"""Project evidence index (cross-sheet design 5.2): every statement of the set, where it is written
and what it applies to, read by code. A pure, read-only function of the sheets: nothing is written
anywhere; two builds of the same sheets give the same bytes (:meth:`ProjectEvidence.to_json`).

A statement is one sentence, one table-cell value or one view title:

- ``note_clause``: the sentences of note paragraphs. A paragraph is X1's ``join_same_line`` reading
  of note text, so pieces the note block misses join in (04/33 ``82B88`` "…抗渗等级为" + ``82D00``
  "P8"; a bar size drawn over a blank, "内配 的钢筋" + ``4%%13212``); the reader's note blocks
  say which paragraphs are notes and which view owns them. Sentences are cut as
  ``slab_notes.note_clauses`` cuts them (``;`` ``。`` and ``.`` not before a digit; reader text
  has no full-width ``；``) after the item marker. General-notes sheets are joined whole; other
  sheets only around their note blocks.
- ``table_cell``: on general-notes sheets, each body and footer cell of X1's ``read_tables`` grids, one
  statement per sentence of each cell item. Header cells are context (:class:`TableContext`), never
  statements: the C25 ``94200`` / C35 ``941FC`` / C40 ``941FA`` of 01/33's anchorage-length header
  state no grade. Cells of schedule tables on drawing sheets are left to their own readers.
- ``view_title``: every titled view; its level comes from the skeleton's ``ViewLevel``.
- ``loose_text``: a text in a view outside notes, titles and tables carrying a registered value
  (C15–C80, P4–P12, 标高 with an elevation, or a sentence with 标高) or a pointer sentence of
  ``LOOSE_MIN_CHARS`` or more: 06/33 ``6C5AF`` "混凝土:C35;抗渗等级:P8" in "电梯基坑大样", 29/33
  ``406D0`` "…详见'梁配筋补充表'". Identical texts of one view are one statement (flag ``repeated:n``).

A sentence with two values of one quantity said of different members ("柱、剪力墙C40,梁板C35")
becomes one statement per member group (flag ``member_split``); one that cannot be cut so is kept
whole with flag ``multi_value`` (a candidate only, never a rule's value). A sentence whose default
word (未注明, 其余…) comes after values is cut before the default's clause (flag ``default_split``):
"屋面标高见22.500-23.000,图中未注明的现浇板厚均为120" is two statements, the default only in the second.

Scope (``statement_scope.read_scope``) is checked against the skeleton: axis labels (``known`` /
``unknown_labels``), level bounds and level values (``level_ids``), and the frame the statement
belongs to (``frame_id``: the view's frame, else the sheet's single frame; general notes belong to
every frame). A level name the skeleton has no number for is in ``undetermined``:
``level_name_unresolved:<name>`` when the text writes it, ``title_level_unresolved:<name>`` when it
comes from the view title.

Pointers are resolved (:meth:`ProjectEvidence.targets`) by drawing number (``结施-06``, ``06/33``),
by full title, by the target lists, then for a name on no list: a text on the pointing sheet that is
or holds the name (a table title, ``same_sheet``), a title the name loosely matches (the name's
characters in order in the title, at most two runs: 梁配筋图 → 地下室顶板梁配筋图; or the title's in
the name with only 布置/结构/施工/平法/层/详/图 left over: 基础平面布置图 → 基础平面图; ``ambiguous``
when the name is short), a text on another sheet (``in_set`` for one drawing, ``ambiguous`` for
several). A name of document words only (``结构施工图``, ``结构布置图``, ``结构设计说明``) never
gives one drawing: ``unknown`` instead. A document name found nowhere is ``not_in_set`` only when
it is specific (four characters or more without 图/表/说明/附图/图中), names no floor (层 anywhere,
or 屋顶… / 出屋面…: ``各层…``, ``标准层…``, ``B1层…``, another name of a plan of the set), its
subject (the name without 施工图/平面图/配筋图/详图/大样/说明… at its end) has two characters or
more and its first two are in no sheet or view title (``水池平面图``, ``楼梯大样图`` may be the
set's own sheets under another name) and every sheet of the set was read; else
``unknown`` (kind ``unknown``). While a sheet is missing, no name but a drawing number is
``in_set``: one found is ``ambiguous`` (``set_incomplete``). :meth:`ProjectEvidence.room_labels`
gives the plan-view texts labelling a room.

Ids: ``st:<drawing_id>:<first handle>``, with ``~2``, ``~3``… for further statements starting in the
same entity, in reading order. :meth:`ProjectEvidence.render_statements` gives the model opaque ids
(``t1``…) and no handles or coordinates.

The build is cached in-process by ``skeleton_cache_key(port)`` plus the index versions and dropped
by ``entities.clear_sheet_cache``. ``ProjectEvidence.fingerprint`` hashes the output;
``ProjectEvidence.input_key`` hashes the inputs (see :class:`ProjectEvidence`).
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass, replace
from types import MappingProxyType
from typing import Any

from cdm_ir.reading.cad_escapes import apply_grade_escapes
from cdm_ir.spatial.text_layout import JoinedText, Segment, TableGrid, TextBox, join_same_line, read_tables

from .entities import READER_VERSION, Box, Entity, Sheet, SheetCorrupt, SheetNotFound, load_sheet, on_cache_clear
from .levels import level_name_key
from .slab_notes import _room_name, owner_handle
from .skeleton import (
    LEVEL_TOL_M,
    SKELETON_VERSION,
    LevelStatement,
    ProjectSkeleton,
    ViewLevel,
    ViewRegistration,
    skeleton_cache_key,
    skeleton_from_sheets,
)
from .statement_scope import (
    CONTEXT_KINDS,
    DRAWING_NUMBER_RE,
    GRADE_RE,
    IMPERMEABILITY_RE,
    KIND_DRAWING_NUMBER,
    KIND_MISSING,
    KIND_UNKNOWN,
    LEVEL_VALUE_RE,
    NOT_IN_SET_KINDS,
    QUANTITY_LEVEL,
    SCOPE_VERSION,
    VALID_GRADES,
    VALID_IMPERMEABILITY,
    AxisScope,
    LevelBound,
    LevelScope,
    ParsedValue,
    PointerMention,
    ScopeContext,
    StatementScope,
    classify_target,
    clean_target,
    default_clause_start,
    find_pointers,
    fold,
    own_members_by_value,
    parse_values,
    read_level_scope,
    read_scope,
    topics_of,
    whole_ranges,
)
from .subviews import NOTE_ITEM_RE, NoteBlock, SheetSplit, SubView, split_sheet


INDEX_VERSION = "evidence-index/4"
"""Version of the index; bump on any change to what it returns."""

SOURCE_NOTE = "note_clause"
SOURCE_TITLE = "view_title"
SOURCE_TABLE = "table_cell"
SOURCE_LOOSE = "loose_text"
SOURCE_KINDS = (SOURCE_NOTE, SOURCE_TITLE, SOURCE_TABLE, SOURCE_LOOSE)

TIER_PROJECT = "project"
TIER_SHEET = "sheet"
TIER_VIEW = "view"
TIERS = (TIER_PROJECT, TIER_SHEET, TIER_VIEW)

FLAG_MULTI_VALUE = "multi_value"
FLAG_MEMBER_SPLIT = "member_split"
FLAG_DEFAULT_SPLIT = "default_split"
FLAG_HEADING = "heading"
FLAG_SUBHEADING = "subheading"
FLAG_REPEATED = "repeated"
FLAG_LAYOUT = "layout:"

TARGET_IN_SET = "in_set"
TARGET_SAME_SHEET = "same_sheet"
TARGET_NOT_IN_SET = "not_in_set"
TARGET_AMBIGUOUS = "ambiguous"
TARGET_UNRESOLVED = "unresolved"
TARGET_UNKNOWN = "unknown"
TARGET_NEEDS_CONTEXT = "needs_context"
TARGET_STATUSES = (
    TARGET_IN_SET, TARGET_SAME_SHEET, TARGET_NOT_IN_SET, TARGET_AMBIGUOUS, TARGET_UNRESOLVED, TARGET_UNKNOWN,
    TARGET_NEEDS_CONTEXT,
)
KIND_TITLE = "title"
KIND_SHEET_TEXT = "sheet_text"
SPECIFIC_NAME_CHARS = 4
"""A document name found nowhere is ``not_in_set`` only with this many characters left without
图/表/说明/附图/图中 (``桩基础工程说明`` → 桩基础工程); shorter names are ``unknown``."""

LEVEL_NAME_UNRESOLVED = "level_name_unresolved"
TITLE_LEVEL_UNRESOLVED = "title_level_unresolved"

NOTES_KIND = "notes"
DETAIL_KIND = "detail"
SKIP_LOOSE_VIEW_TYPES = frozenset({"column_schedule", "wall_column_schedule", "table"})
SLAB_PLAN_TYPES = frozenset({"slab_plan", "beam_slab_plan"})
REGION_MARGIN_H = 3.0
"""Text heights a note block (or a loose value text) is grown by before its texts are joined."""
LOOSE_MIN_CHARS = 8
"""A loose text with 标高 and no elevation, or with a pointer, needs this many characters to be a
sentence, not a label."""

_SENTENCE_RE = re.compile(r"[;。]|\.(?!\d)")
_POINTER_WORD_RE = re.compile(r"见|详|参照|为准|按|根据|配合")
_GENERIC_NAME_RE = re.compile(r"附图|图中|说明|图|表")
_NAME_NOISE_RE = re.compile(r"[\s“”\"'‘’「」『』《》〈〉<>、,，·:：()（）]")
_POINTER_BEFORE_RE = re.compile(r"见|详|参照|按|根据|依据|以$")
_FORMAL_NUMBER_RE = re.compile(r"(\d{1,3})\s*/\s*(\d{1,3})")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
NAME_TEXT_CHARS = (2, 40)
"""Length of a text that can be a name a pointer targets (a table title, a detail name)."""
NAME_TEXT_SLACK = 10
"""A text holding a pointer target name may be this many characters longer (``梁配筋补充表(一)``)."""
_FLOOR_NAME_RE = re.compile(r"层|^(?:屋顶|出屋面)")
"""A name of a floor's drawing (``各层梁配筋图``, ``标准层…``, ``B1层…``, ``夹层…``, ``屋顶…``,
``出屋面…``): the set's plans are titled by level, so it may be one of them under another name."""
_DOCUMENT_WORDS_RE = re.compile(r"(?:结构|施工|布置|平面|配筋|设计|平法|说明|详|大样|示意|附图|图中|图|表)+")
"""A name made of these words only (``结构施工图``, ``结构布置图``, ``结构设计说明``) singles out no
drawing: a text or loose title match to one drawing, or none, is ``unknown``; several stay
``ambiguous`` (``配筋图``); a title that is exactly the name still counts."""
_DOCUMENT_TAIL_RE = re.compile(
    r"(?:平法施工图|施工图|平面布置图|布置图|平面图|配筋图|结构图|详图|大样图|大样|示意图|设计图|说明|图|表)+$"
)
"""The end of a document name that says what kind of drawing it is, not what it shows."""
_LOOSE_EXTRA_RE = re.compile(r"(?:布置|结构|施工|平法|层|详|图)+")
"""What a name may have beyond a title it holds (基础平面布置图 → 基础平面图; not 桩基础平面图)."""
_HEADER_PREFIX_RE = re.compile(r"^\s*(?:说明|注|附注|备注|注意)\s*[:：]\s*")
_HEADER_ONLY_RE = re.compile(r"^\s*(?:说明|注|附注|备注|注意)\s*[:：]?\s*$")
_ITEM_MARK_RE = re.compile(
    r"^\s*(?:"
    r"[(（]\s*(?P<p>\d{1,2})\s*[)）]"
    r"|(?P<d>\d{1,2})\s*(?:[.．](?!\d)|[、:)）])"
    r"|[(（]\s*(?P<pl>[a-hA-H])\s*[)）]"
    r"|(?P<l>[a-hA-H])\s*[.．、)）](?![A-Za-z0-9])"
    r"|[(（]\s*(?P<pc>[一二三四五六七八九十]+)\s*[)）]\s*、?"
    r"|(?P<c>[一二三四五六七八九十]+)\s*[、.．]"
    r")\s*"
)
_SECTION_MARK_RE = re.compile(r"^\s*(?:[(（]\s*[一二三四五六七八九十]+\s*[)）]|[一二三四五六七八九十]+\s*[、.．])")
_RANK1_RE = re.compile(r"^\s*\d{1,2}\s*(?:[.．](?!\d)|[、:：])")
_RANK2_RE = re.compile(r"^\s*(?:[(（]\s*\d{1,2}\s*[)）]|\d{1,2}\s*[)）])")
_RANK3_RE = re.compile(r"^\s*(?:[(（]\s*[a-hA-H]\s*[)）]|[a-hA-H]\s*[.．、)）](?![A-Za-z0-9]))")
_MARKER_ONLY_RE = re.compile(r"[(（]?\s*(?:\d{1,2}|[a-hA-H]|[一二三四五六七八九十]+)\s*[)）]?")
_ITEM_NUMBER_RE = re.compile(r"\s*[(（]?\s*(\d{1,2})")
_LEAD_END_RE = re.compile(r"(?:[:：]|下列[\u4e00-\u9fff]{0,8}|如下|以下几点)\s*[.．。]?\s*$")
_CLAUSE_PUNCT_RE = re.compile(r"[,，;；。]")
_WORD_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
_DIGIT_RE = re.compile(r"\d")
_TRIM = " \t,，、"
SECTION_MAX_CHARS = 24
SUBHEADING_MAX_CHARS = 30


# =========================================================================== records


@dataclass(frozen=True)
class HeaderRef:
    """A table cell read as context: its text and handles."""

    text: str
    handles: tuple[str, ...]


@dataclass(frozen=True)
class TableContext:
    """Where a table-cell statement sits. ``role``: ``body`` | ``footer``. ``row_headers`` /
    ``column_headers``: the header cells X1 asserts on evidence (title rows excluded); ``row_labels``:
    word-only body cells left of it in its row (an environment class "二 a"), shown to the model only;
    ``caption``: the table's title rows, else the note paragraph right above the table."""

    table_id: str
    shape: tuple[int, int]
    row: int
    col: int
    role: str
    row_headers: tuple[HeaderRef, ...]
    column_headers: tuple[HeaderRef, ...]
    row_labels: tuple[HeaderRef, ...]
    caption: HeaderRef | None

    @property
    def context_handles(self) -> tuple[str, ...]:
        found = [handle for ref in self.row_headers + self.column_headers for handle in ref.handles]
        return tuple(dict.fromkeys(found))


@dataclass(frozen=True)
class TargetMatch:
    """Where a pointer target is. ``status``: ``in_set`` (drawings of the set), ``same_sheet`` (this
    sheet: 本图, 图中, 平面图 on a plan sheet, a table title on it), ``not_in_set`` (``kind`` says why:
    ``other_discipline``, ``atlas``, ``standard``, ``external_document``, ``missing_document``),
    ``ambiguous`` (no single place: 平面图 on a notes sheet, a name several drawings loosely match),
    ``unresolved`` (本层… whose level the code cannot tie, a drawing number the set lacks),
    ``needs_context`` (本图/本层 asked without ``from_drawing``), ``unknown`` (kind ``unknown``: on no
    list and found nowhere, or too generic to say it is not in the set). ``kind``: the list kind, or
    ``drawing_number``, ``title`` (a view or sheet title), ``sheet_text`` (a text on a sheet: ``handles``
    are those texts)."""

    name: str
    status: str
    kind: str
    rule: str | None = None
    drawing_ids: tuple[str, ...] = ()
    formal_numbers: tuple[str, ...] = ()
    views: tuple[tuple[str, str], ...] = ()
    reason: str | None = None
    handles: tuple[str, ...] = ()

    @property
    def in_set(self) -> bool:
        return self.status in (TARGET_IN_SET, TARGET_SAME_SHEET)


@dataclass(frozen=True)
class Pointer:
    """A pointer phrase of a statement and where its target is (resolved from the statement's own
    drawing and view). ``target_handles``: the texts the target was found by (``TargetMatch.handles``)."""

    word: str
    target: str
    kind: str
    status: str
    drawing_ids: tuple[str, ...]
    formal_numbers: tuple[str, ...]
    span: tuple[int, int]
    rule: str | None = None
    target_handles: tuple[str, ...] = ()


@dataclass(frozen=True)
class RoomLabel:
    """A text labelling a room in a plan view, by the slab reader's rule (``slab_notes._room_labels``:
    the whole text is the room name once blanks and a trailing ``处`` are dropped; note and title
    texts are no labels). ``handles``: the text, or the block insert holding it."""

    drawing_id: str
    formal_number: str
    view_key: str
    handles: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class Statement:
    """One statement (design 5.2). ``view_type``: the reader's view type (``general_notes``,
    ``slab_plan``, ``detail``…; None for notes shared by a multi-view sheet), ``view_kind`` the view
    kind (``notes``, ``plan``, ``schedule``, ``detail``, ``untitled``). ``tier``: ``project`` (a
    general-notes sheet), ``sheet`` (notes of the whole sheet), ``view`` (inside one view of several).
    ``heading``: the innermost heading above it on a notes sheet (``heading_path`` all of them, outer
    first: section, sub-heading, and the numbered item a list of sub-items hangs from, "8.防水混凝土
    的配合比,应符合下列规定" above "(1)水泥用量…"). ``handles``: every entity of its text in reading
    order (``table.context_handles`` holds the header cells). ``group_id``: the paragraph, cell or
    title it is cut from; ``item`` its marker."""

    statement_id: str
    drawing_id: str
    formal_number: str
    view_key: str | None
    view_type: str | None
    view_kind: str | None
    view_title: str | None
    source_kind: str
    tier: str
    heading: str | None
    text: str
    handles: tuple[str, ...]
    topics: frozenset[str]
    values: tuple[ParsedValue, ...]
    scope: StatementScope
    pointers: tuple[Pointer, ...] = ()
    heading_path: tuple[str, ...] = ()
    item: str | None = None
    group_id: str | None = None
    table: TableContext | None = None
    flags: tuple[str, ...] = ()

    @property
    def pointer(self) -> Pointer | None:
        return self.pointers[0] if self.pointers else None

    @property
    def all_handles(self) -> tuple[str, ...]:
        """Its own handles, then the header cells it is read under (what a citation names)."""

        if self.table is None:
            return self.handles
        return tuple(dict.fromkeys(self.handles + self.table.context_handles))

    @property
    def multi_value(self) -> bool:
        return FLAG_MULTI_VALUE in self.flags

    def values_of(self, quantity: str) -> tuple[ParsedValue, ...]:
        return tuple(value for value in self.values if value.quantity == quantity)

    def to_dict(self) -> dict[str, Any]:
        return _plain(self)


@dataclass(frozen=True)
class ViewEntry:
    """A view of the set: its registration and level from the skeleton, and its statements (title,
    own notes, loose texts; shared notes are on no view). ``level_ends``: (end, written, value_m,
    status) per end of the title level."""

    drawing_id: str
    formal_number: str
    sheet_title: str
    view_key: str
    view_index: int
    kind: str
    view_type: str | None
    title: str | None
    title_handles: tuple[str, ...]
    frame_id: str | None
    registration: str
    level_kind: str
    level_status: str
    level_ids: tuple[str, ...]
    level_ends: tuple[tuple[str, str, float | None, str], ...]
    zone_ids: tuple[str, ...]
    statement_ids: tuple[str, ...]


@dataclass(frozen=True)
class SheetEntry:
    drawing_id: str
    formal_number: str
    title: str
    notes_sheet: bool
    view_keys: tuple[str, ...]
    statement_count: int


@dataclass(frozen=True)
class _Inventory:
    """Texts of the set read once for :meth:`ProjectEvidence.targets` and :meth:`ProjectEvidence.room_labels`:
    per drawing, (handle, name key, view key) of every text that can be a name; room key → labels."""

    texts: Mapping[str, tuple[tuple[str, str, str | None], ...]]
    rooms: Mapping[str, tuple[RoomLabel, ...]]


@dataclass(frozen=True)
class ProjectEvidence:
    """The index. Queries: :meth:`statements`, :meth:`with_number`, :meth:`statement`,
    :meth:`statements_with_handle`, :meth:`named_levels`, :meth:`views`, :meth:`targets`,
    :meth:`room_labels`, :meth:`render_statements`. ``all_statements`` are in drawing order, then
    reading order.

    ``fingerprint``: sha256 of the output (index and scope versions, the skeleton's fingerprint, every
    statement, view and missing sheet): equal outputs have equal fingerprints. It exists only once the
    index is built, so it cannot key a cache of the build. ``input_key``: sha256 of what the build
    reads (index, scope, reader and skeleton versions; per sheet its id, number, title, layer roles and
    content hash, the export's ``source_revision`` or else a hash of every field of the sheet and its
    entities; the missing sheets; a skeleton passed in by its fingerprint), known before the build:
    :func:`evidence_input_key`. X1's ``text_layout`` has no version constant and is not in it.
    Built here without ``_inventory`` (the sheets' texts), :meth:`room_labels` is None and the set
    counts as incomplete for :meth:`targets`."""

    fingerprint: str
    skeleton: ProjectSkeleton
    all_statements: tuple[Statement, ...]
    view_entries: tuple[ViewEntry, ...]
    sheets: tuple[SheetEntry, ...]
    missing_sheets: tuple[tuple[str, str], ...] = ()
    flags: tuple[str, ...] = ()
    index_version: str = INDEX_VERSION
    scope_version: str = SCOPE_VERSION
    input_key: str = ""
    _inventory: _Inventory | None = field(default=None, repr=False, compare=False)
    _index: Mapping[str, Any] = field(default_factory=dict, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        by_id: dict[str, Statement] = {}
        by_handle: dict[tuple[str, str], list[Statement]] = {}
        by_context: dict[tuple[str, str], list[Statement]] = {}
        for statement in self.all_statements:
            if statement.statement_id in by_id:
                raise ValueError(f"duplicate statement id {statement.statement_id}")
            by_id[statement.statement_id] = statement
            for handle in statement.handles:
                by_handle.setdefault((statement.drawing_id, handle), []).append(statement)
            if statement.table is not None:
                for handle in statement.table.context_handles:
                    by_context.setdefault((statement.drawing_id, handle), []).append(statement)
        numbers: dict[str, list[str]] = {}
        for sheet in self.sheets:
            numbers.setdefault(sheet.formal_number, []).append(sheet.drawing_id)
        render = {f"t{position}": statement.statement_id for position, statement in enumerate(self.all_statements, 1)}
        index = {
            "by_id": MappingProxyType(by_id),
            "by_handle": MappingProxyType({key: tuple(value) for key, value in by_handle.items()}),
            "by_context": MappingProxyType({key: tuple(value) for key, value in by_context.items()}),
            "numbers": MappingProxyType({key: tuple(value) for key, value in numbers.items()}),
            "sheets": MappingProxyType({sheet.drawing_id: sheet for sheet in self.sheets}),
            "render": MappingProxyType(render),
            "order": MappingProxyType({sheet.drawing_id: position for position, sheet in enumerate(self.sheets)}),
            "resolver": _TargetResolver(self.skeleton, self.sheets, self._inventory, self.missing_sheets),
        }
        object.__setattr__(self, "_index", MappingProxyType(index))

    # ---------------------------------------------------------------- lookups

    def drawing_id(self, drawing_id_or_number: str) -> str | None:
        """The drawing id of an id or a formal number (None if unknown or the number is not unique)."""

        if drawing_id_or_number in self._index["sheets"]:
            return drawing_id_or_number
        found = self._index["numbers"].get(drawing_id_or_number, ())
        return found[0] if len(found) == 1 else None

    def statement(self, statement_id: str) -> Statement:
        """The statement with this id; KeyError if there is none."""

        return self._index["by_id"][statement_id]

    def statements(
        self,
        *,
        topic: str | None = None,
        drawing_id: str | None = None,
        exclude_drawing: str | None = None,
        view_type: str | None = None,
        tier: str | None = None,
        source_kind: str | None = None,
        view_key: str | None = None,
        quantity: str | None = None,
    ) -> tuple[Statement, ...]:
        """Statements matching every given filter (``drawing_id`` / ``exclude_drawing`` take an id or
        a formal number; ``quantity``: statements with a value of that quantity)."""

        wanted = self.drawing_id(drawing_id) if drawing_id is not None else None
        if drawing_id is not None and wanted is None:
            return ()
        excluded = self.drawing_id(exclude_drawing) if exclude_drawing is not None else None
        found = []
        for statement in self.all_statements:
            if topic is not None and topic not in statement.topics:
                continue
            if wanted is not None and statement.drawing_id != wanted:
                continue
            if excluded is not None and statement.drawing_id == excluded:
                continue
            if view_type is not None and statement.view_type != view_type:
                continue
            if tier is not None and statement.tier != tier:
                continue
            if source_kind is not None and statement.source_kind != source_kind:
                continue
            if view_key is not None and statement.view_key != view_key:
                continue
            if quantity is not None and not statement.values_of(quantity):
                continue
            found.append(statement)
        return tuple(found)

    def with_number(self, quantity: str, number: float, tol: float = 0.001) -> tuple[Statement, ...]:
        """Statements with a value of ``quantity`` within ``tol`` of ``number`` (values only: a number
        that bounds a level scope, ``7.750以下``, is in ``scope.level``)."""

        return tuple(
            statement for statement in self.all_statements
            if any(
                value.quantity == quantity and value.number is not None and abs(value.number - number) <= tol
                for value in statement.values
            )
        )

    def statements_with_handle(
        self, handle: str, drawing_id: str | None = None, *, include_context: bool = False,
    ) -> tuple[Statement, ...]:
        """Statements whose text holds this entity (on ``drawing_id`` when given); with
        ``include_context``, also table cells read under it as a header (01/33 row header ``93EEC``
        "基础" → the C35 cell ``94132``)."""

        if drawing_id is not None:
            resolved = self.drawing_id(drawing_id)
            drawings = [resolved] if resolved else []
        else:
            drawings = [sheet.drawing_id for sheet in self.sheets]
        found: list[Statement] = []
        for drawing in drawings:
            found.extend(self._index["by_handle"].get((drawing, handle), ()))
            if include_context:
                found.extend(self._index["by_context"].get((drawing, handle), ()))
        return tuple(dict.fromkeys(found))

    def named_levels(self) -> Mapping[str, tuple[LevelStatement, ...]]:
        """Every place a level name is written, keyed by ``level_name_key``: view titles and column
        schedule ranges as the skeleton read them, in the skeleton's ``LevelStatement`` shape.
        ``value_m`` is set only where the number is written with the name (``主屋面(标高22.50m)``);
        ``subject`` holds the name as written."""

        found: dict[str, list[LevelStatement]] = {}
        for level in self.skeleton.levels:
            for source in level.sources:
                if not source.name:
                    continue
                found.setdefault(level_name_key(source.name), []).append(LevelStatement(
                    kind="level",
                    drawing_id=source.drawing_id,
                    formal_number=source.formal_number,
                    view_key=source.view_key,
                    source_kind=source.source_kind,
                    text=source.text,
                    handles=source.handles,
                    written=source.written,
                    value_m=source.value_m if source.status == "stated" else None,
                    value_range_m=source.value_range_m,
                    nature=source.nature,
                    role_hint=source.role_hint,
                    scope_kind=source.scope_kind,
                    scope_text=source.scope_text,
                    subject=source.name,
                ))
        order = self._index["order"]
        out = {}
        for key in sorted(found):
            items = sorted(
                dict.fromkeys(found[key]),
                key=lambda item: (order.get(item.drawing_id, len(order)), item.view_key or "", item.handles, item.written),
            )
            out[key] = tuple(items)
        return MappingProxyType(out)

    def views(self, *, view_type: str | None = None, level_m: float | None = None, drawing_id: str | None = None) -> tuple[ViewEntry, ...]:
        """Views of ``view_type`` whose title level is ``level_m`` (a single level within
        ``LEVEL_TOL_M``) or brackets it (a range whose two ends have numbers)."""

        wanted = self.drawing_id(drawing_id) if drawing_id is not None else None
        found = []
        for entry in self.view_entries:
            if view_type is not None and entry.view_type != view_type:
                continue
            if wanted is not None and entry.drawing_id != wanted:
                continue
            if level_m is not None and not _view_at_level(entry, level_m):
                continue
            found.append(entry)
        return tuple(found)

    def targets(self, name: str, *, from_drawing: str | None = None, from_view: str | None = None) -> TargetMatch:
        """Where a pointer target is: ``"施工总说明"`` → 01/33 and 04/33; ``"建筑图"`` → not in the set;
        ``"结施-06"`` → 06/33. ``from_drawing`` / ``from_view`` resolve 本图, 图中, 平面图, 本层… and
        names written on the pointing sheet (``"梁配筋补充表"`` from 15/33 → ``same_sheet``)."""

        drawing = self.drawing_id(from_drawing) if from_drawing is not None else None
        return self._index["resolver"].resolve(name, from_drawing=drawing, from_view=from_view)

    def room_labels(self, name: str) -> tuple[RoomLabel, ...] | None:
        """Texts labelling the room ``name`` in the plan views of the set (``卫生间`` → each plan text
        that reads 卫生间 or 卫生间处), by formal number, view and handle. Rooms in notes, tables and
        details are no labels. None (not known) for an index built without the sheets' texts."""

        if self._inventory is None:
            return None
        return self._inventory.rooms.get(_room_name(fold(name)), ())

    # ---------------------------------------------------------------- model view

    def render_statements(self) -> list[dict[str, str]]:
        """The statements for a model to read, once each: ``{id, sheet, place, text}``. ``id`` is
        ``t<n>`` (:meth:`render_ids` maps it back); no handles, no coordinates. A table cell's text
        carries its caption, row and column headers."""

        return [
            {"id": render_id, "sheet": statement.formal_number, "place": _place(statement), "text": _render_text(statement)}
            for render_id, statement in zip(self._index["render"], self.all_statements)
        ]

    def render_ids(self) -> Mapping[str, str]:
        """``t<n>`` → statement id."""

        return self._index["render"]

    # ---------------------------------------------------------------- export

    def stats(self) -> dict[str, Any]:
        """Counts for reports: statements by source, tier and topic; scope items stated."""

        def count(values: Iterable[str]) -> dict[str, int]:
            out: dict[str, int] = {}
            for value in values:
                out[value] = out.get(value, 0) + 1
            return dict(sorted(out.items()))

        statements = self.all_statements
        return {
            "statements": len(statements),
            "source_kind": count(statement.source_kind for statement in statements),
            "tier": count(statement.tier for statement in statements),
            "topics": count(topic for statement in statements for topic in sorted(statement.topics)),
            "scope_items": count(item for statement in statements for item in statement.scope.stated_items),
            "level_source": count(statement.scope.level.source for statement in statements if statement.scope.level),
            "axis_status": count(axis.status for statement in statements for axis in statement.scope.axes),
            "frame_basis": count(statement.scope.frame_basis or "none" for statement in statements),
            "undetermined": count(
                item.split(":", 1)[0] for statement in statements for item in statement.scope.undetermined
            ),
            "pointer_status": count(pointer.status for statement in statements for pointer in statement.pointers),
            "flags": count(
                flag if flag.startswith(FLAG_LAYOUT) else flag.split(":", 1)[0] for statement in statements for flag in statement.flags
            ),
            "values": count(value.quantity for statement in statements for value in statement.values),
            "views": len(self.view_entries),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "fingerprint": self.fingerprint,
            "input_key": self.input_key,
            "index_version": self.index_version,
            "scope_version": self.scope_version,
            "reader_version": READER_VERSION,
            "skeleton_version": SKELETON_VERSION,
            "skeleton_fingerprint": self.skeleton.fingerprint,
            "sheets": [_plain(sheet) for sheet in self.sheets],
            "views": [_plain(entry) for entry in self.view_entries],
            "statements": [_plain(statement) for statement in self.all_statements],
            "missing_sheets": [list(item) for item in self.missing_sheets],
            "flags": list(self.flags),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# =========================================================================== entry points

_CACHE: dict[tuple[Any, ...], ProjectEvidence] = {}
_CACHE_LOCK = threading.Lock()
CACHE_LIMIT = 4


def _clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


on_cache_clear(_clear_cache)


def evidence_cache_key(port: Any) -> tuple[Any, ...]:
    """In-process cache key: the index versions plus ``skeleton_cache_key(port)`` (library versions,
    layer roles, every sheet's token)."""

    return ("evidence", INDEX_VERSION, SCOPE_VERSION) + skeleton_cache_key(port)


def build_project_evidence(port: Any) -> ProjectEvidence:
    """Read every sheet behind ``port`` and build the index (cached in-process; see the module doc).
    A sheet that cannot be loaded is listed in ``missing_sheets``."""

    key = evidence_cache_key(port)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
    if cached is not None:
        return cached
    sheets: list[Sheet] = []
    missing: list[tuple[str, str]] = []
    for drawing_id in port.drawing_ids():
        try:
            sheets.append(load_sheet(port, drawing_id))
        except (SheetNotFound, SheetCorrupt) as error:
            missing.append((drawing_id, type(error).__name__))
    evidence = evidence_from_sheets(sheets, missing_sheets=missing)
    with _CACHE_LOCK:
        _CACHE[key] = evidence
        while len(_CACHE) > CACHE_LIMIT:
            _CACHE.pop(next(iter(_CACHE)))
    return evidence


def evidence_from_sheets(
    sheets: Iterable[Sheet],
    *,
    missing_sheets: Iterable[tuple[str, str]] = (),
    skeleton: ProjectSkeleton | None = None,
) -> ProjectEvidence:
    """The index of loaded sheets (no cache). ``skeleton`` defaults to the skeleton of the same
    sheets with its own note collection (``skeleton_from_sheets``). The same sheet given twice counts
    once; two different sheets with one drawing id are a ValueError."""

    unique = _unique_sheets(sheets)
    missing = _sorted_missing(missing_sheets)
    input_key = _input_key(unique, missing, skeleton)
    if skeleton is None:
        skeleton = skeleton_from_sheets(unique.values(), missing_sheets=missing)
    order: list[str] = []
    for registration in skeleton.registrations:
        if registration.drawing_id not in order:
            order.append(registration.drawing_id)
    ordered = [unique[drawing_id] for drawing_id in order if drawing_id in unique]
    ordered += sorted((sheet for drawing_id, sheet in unique.items() if drawing_id not in order), key=lambda item: item.drawing_id)
    entries = [
        SheetEntry(sheet.drawing_id, sheet.formal_number, sheet.title or "", _is_notes_sheet(split_sheet(sheet)),
                   tuple(view.key for view in split_sheet(sheet).views), 0)
        for sheet in ordered
    ]
    inventory = _inventory(ordered)
    resolver = _TargetResolver(skeleton, tuple(entries), inventory, missing)
    checker = _SkeletonChecks(skeleton)
    statements: list[Statement] = []
    counts: dict[str, int] = {}
    for sheet in ordered:
        found = _SheetReader(sheet, skeleton, resolver, checker).statements()
        counts[sheet.drawing_id] = len(found)
        statements.extend(found)
    entries = [
        SheetEntry(entry.drawing_id, entry.formal_number, entry.title, entry.notes_sheet, entry.view_keys, counts.get(entry.drawing_id, 0))
        for entry in entries
    ]
    views = _view_entries(skeleton, entries, statements)
    payload = {
        "index_version": INDEX_VERSION,
        "scope_version": SCOPE_VERSION,
        "skeleton": skeleton.fingerprint,
        "statements": [_plain(statement) for statement in statements],
        "views": [_plain(view) for view in views],
        "missing": [list(item) for item in missing],
    }
    return ProjectEvidence(
        fingerprint=f"sha256:{_digest(payload)}",
        skeleton=skeleton,
        all_statements=tuple(statements),
        view_entries=tuple(views),
        sheets=tuple(entries),
        missing_sheets=missing,
        input_key=input_key,
        _inventory=inventory,
    )


def evidence_input_key(
    sheets: Iterable[Sheet],
    missing_sheets: Iterable[tuple[str, str]] = (),
    skeleton: ProjectSkeleton | None = None,
) -> str:
    """The ``input_key`` :func:`evidence_from_sheets` gives for the same arguments, without building
    the index (so it can key a cache of the build)."""

    return _input_key(_unique_sheets(sheets), _sorted_missing(missing_sheets), skeleton)


def _unique_sheets(sheets: Iterable[Sheet]) -> dict[str, Sheet]:
    unique: dict[str, Sheet] = {}
    for sheet in sheets:
        known = unique.setdefault(sheet.drawing_id, sheet)
        if known is not sheet and _sheet_digest(known) != _sheet_digest(sheet):
            raise ValueError(f"two different sheets with drawing id {sheet.drawing_id}")
    return unique


def _sorted_missing(missing_sheets: Iterable[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((str(a), str(b)) for a, b in missing_sheets))


def _input_key(unique: Mapping[str, Sheet], missing: Sequence[tuple[str, str]], skeleton: ProjectSkeleton | None) -> str:
    inputs = {
        "versions": [INDEX_VERSION, SCOPE_VERSION, READER_VERSION, SKELETON_VERSION],
        "sheets": [
            [sheet.drawing_id, sheet.formal_number, sheet.title or "", sorted(sheet.layer_roles.items()), _sheet_digest(sheet)]
            for sheet in sorted(unique.values(), key=lambda item: item.drawing_id)
        ],
        "missing": [list(item) for item in missing],
        "skeleton": None if skeleton is None else skeleton.fingerprint,
    }
    return f"sha256:{_digest(inputs)}"


def _digest(payload: Any) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


_SHEET_DIGEST_SKIPS = frozenset({"entities", "handle_index", "grid", "source_revision"})


def _sheet_digest(sheet: Sheet) -> str:
    """The sheet's ``source_revision`` (the export's artifact fingerprint), else a hash of every field
    of the sheet and of its entities (not the handle index and grid derived from them)."""

    if sheet.source_revision:
        return sheet.source_revision
    head = {
        item.name: _plain(getattr(sheet, item.name))
        for item in fields(sheet) if not item.name.startswith("_") and item.name not in _SHEET_DIGEST_SKIPS
    }
    return "entities:" + _digest([head, [_plain(entity) for entity in sheet.entities]])


def _name_key(text: str | None) -> str:
    """A name for comparison: folded, without blanks, quotes, brackets and list punctuation."""

    return _NAME_NOISE_RE.sub("", fold(text))


def _inventory(sheets: Sequence[Sheet]) -> _Inventory:
    """Every text of each sheet that can be a name (by handle, the block insert for a nested text),
    and the room labels of its plan views (``slab_notes._room_labels``' rule)."""

    texts: dict[str, tuple[tuple[str, str, str | None], ...]] = {}
    rooms: dict[str, list[RoomLabel]] = {}
    for sheet in sheets:
        split = split_sheet(sheet)
        found: dict[tuple[str, str], str | None] = {}
        for entity in sheet.entities:
            if entity.text is None:
                continue
            key = _name_key(entity.text.value)
            if NAME_TEXT_CHARS[0] <= len(key) <= NAME_TEXT_CHARS[1] and _CJK_RE.search(key):
                view = split.view_of(entity)
                found.setdefault((owner_handle(entity), key), view.key if view is not None else None)
        texts[sheet.drawing_id] = tuple((handle, key, view_key) for (handle, key), view_key in found.items())
        for view in split.views:
            if view.kind != "plan":
                continue
            excluded = {handle for block in (*view.notes, *view.shared_notes) for handle in block.handles}
            if view.title is not None:
                excluded.update(view.title.handles)
            seen: set[tuple[str, str]] = set()
            for entity in view.texts():
                handle = owner_handle(entity)
                room = _room_name(entity.text.value)
                if handle in excluded or (room, handle) in seen or len(room) > NAME_TEXT_CHARS[1] or not _CJK_RE.search(room):
                    continue
                seen.add((room, handle))
                rooms.setdefault(room, []).append(
                    RoomLabel(sheet.drawing_id, sheet.formal_number, view.key, (handle,), entity.text.value)
                )
    ordered = {
        key: tuple(sorted(labels, key=lambda label: (label.formal_number, label.view_key, label.handles)))
        for key, labels in sorted(rooms.items())
    }
    return _Inventory(MappingProxyType(texts), MappingProxyType(ordered))


# =========================================================================== reading one sheet


def _is_notes_sheet(split: SheetSplit) -> bool:
    return any(view.kind == NOTES_KIND for view in split.views)


def layout_inputs(entities: Iterable[Entity]) -> tuple[list[TextBox], list[Segment]]:
    """Reader entities as X1 inputs: texts with box, insertion point, height, rotation and layer;
    every straight piece of lines and polylines."""

    texts: list[TextBox] = []
    segments: list[Segment] = []
    for entity in entities:
        if entity.text is not None:
            info = entity.text
            texts.append(TextBox(
                handle=entity.handle, text=info.value, bbox=info.box, insert=info.origin,
                height=info.height, rotation_deg=info.rotation_deg, layer=entity.layer,
            ))
        elif entity.kind in ("segment", "polyline"):
            for start, end in entity.segments():
                segments.append(Segment(entity.handle, start, end, entity.layer))
    return texts, segments


def _reading(joined: JoinedText) -> tuple[str, tuple[tuple[int, int, str], ...]]:
    """``joined.reading`` and the span of every part and overlay in it, in reading order."""

    overlays = sorted(joined.overlays, key=lambda item: (item.offset, item.handle))

    def shift(offset: int) -> int:
        return sum(len(item.text) - item.replaces for item in overlays if item.offset + item.replaces <= offset)

    spans = [(part.start + shift(part.start), part.end + shift(part.end), part.handle) for part in joined.parts]
    for item in overlays:
        start = item.offset + shift(item.offset)
        spans.append((start, start + len(item.text), item.handle))
    spans.sort(key=lambda span: (span[0], span[1], span[2]))
    return joined.reading, tuple(spans)


def _handles_in(spans: Sequence[tuple[int, int, str]], start: int, end: int) -> tuple[str, ...]:
    found = [handle for a, b, handle in spans if a < end and start < b]
    if not found:
        found = [handle for a, _, handle in spans if a <= start][-1:] or [span[2] for span in spans[:1]]
    return tuple(dict.fromkeys(found))


def _clip(spans: Sequence[tuple[int, int, str]], start: int, end: int) -> tuple[tuple[int, int, str], ...]:
    return tuple(
        (max(a, start) - start, min(b, end) - start, handle) for a, b, handle in spans if a < end and start < b
    )


def _grow(box: Box, margin: float) -> Box:
    return (box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin)


def _meets(a: Box, b: Box) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _merge_boxes(boxes: Sequence[Box]) -> list[Box]:
    merged: list[Box] = []
    for box in sorted(boxes):
        current = box
        changed = True
        while changed:
            changed = False
            for position, other in enumerate(merged):
                if _meets(current, other):
                    current = (min(current[0], other[0]), min(current[1], other[1]), max(current[2], other[2]), max(current[3], other[3]))
                    merged.pop(position)
                    changed = True
                    break
        merged.append(current)
    return sorted(merged)


def _median(values: Sequence[float], default: float) -> float:
    ordered = sorted(value for value in values if value > 0)
    return ordered[len(ordered) // 2] if ordered else default


def _sentences(text: str, *, numbered_item: bool = False) -> tuple[str | None, list[tuple[int, int]]]:
    """(item marker, sentence spans) of one paragraph: a leading ``说明:`` and the item marker are
    left out; marker-only pieces join the next sentence; pieces without a word character drop.
    ``numbered_item``: the reader's note block starts a numbered item here, so its marker is read
    as the reader reads it (``2.1-2轴…`` is item 2), not by the stricter rule for other text
    (``3.5 KN/m2`` is no item)."""

    if _HEADER_ONLY_RE.match(text):
        return None, []
    start = 0
    header = _HEADER_PREFIX_RE.match(text)
    if header is not None:
        start = header.end()
    item = None
    reader_marker = NOTE_ITEM_RE.match(text[start:]) if numbered_item else None
    if reader_marker is not None and start + reader_marker.end() < len(text):
        item = reader_marker.group(1)
        start += reader_marker.end()
    else:
        marker = _ITEM_MARK_RE.match(text[start:])
        if marker is not None and start + marker.end() < len(text):
            item = next(group for group in marker.groups() if group)
            start += marker.end()
    pieces: list[tuple[int, int, str]] = []
    cursor = start
    for match in _SENTENCE_RE.finditer(text, start):
        pieces.append((cursor, match.start(), match.group()))
        cursor = match.end()
    pieces.append((cursor, len(text), ""))
    out: list[tuple[int, int]] = []
    pending: int | None = None
    for a, b, stop in pieces:
        while a < b and text[a] in _TRIM:
            a += 1
        while b > a and text[b - 1] in _TRIM:
            b -= 1
        if b <= a or not _WORD_CHAR_RE.search(text[a:b]):
            continue
        if stop in (".", "．") and _MARKER_ONLY_RE.fullmatch(text[a:b]):
            pending = a if pending is None else pending
            continue
        if pending is not None:
            a, pending = pending, None
        out.append((a, b))
    return item, out


def _marker_rank(text: str) -> int | None:
    """Depth of a paragraph's item marker: 0 "(一)" "一、", 1 "1." "1、", 2 "1)" "(1)", 3 "a." "(a)";
    None without a marker."""

    if _SECTION_MARK_RE.match(text):
        return 0
    if _RANK2_RE.match(text):
        return 2
    if _RANK1_RE.match(text):
        return 1
    if _RANK3_RE.match(text):
        return 3
    return None


def _heading_body(text: str) -> str:
    return _ITEM_MARK_RE.sub("", text, count=1).strip().rstrip(".．:：")


def _section_heading(text: str) -> bool:
    body = _heading_body(text)
    return _marker_rank(text) == 0 and 0 < len(body) <= SECTION_MAX_CHARS and not re.search(r"[;；。]", body)


def _subheading(text: str, following: "_Element | None") -> bool:
    """A "1." item that is a title: short, one clause, no value, and followed by a table, an
    unnumbered paragraph or deeper items ("2.基础设计" before "1)本工程采用…"); "9.悬挑构件需待砼
    强度达到100%方可拆模." before "10.…" is an item."""

    if _marker_rank(text) != 1:
        return False
    body = _heading_body(text)
    if not 0 < len(body) <= SUBHEADING_MAX_CHARS or re.search(r"[;；。]", body) or _has_registered_value(body):
        return False
    if _CLAUSE_PUNCT_RE.search(body) and len(body) > 10:
        return False
    if following is None:
        return False
    if following.kind == "table":
        return True
    rank = _marker_rank(following.payload.reading)
    return rank is None or rank >= 2


def _item_number(text: str) -> int | None:
    found = _ITEM_NUMBER_RE.match(text)
    return int(found.group(1)) if found is not None else None


def _lead_in(text: str, following: "_Element | None") -> int | None:
    """The rank of the items a "N." item introduces: deeper items right after it
    ("8.防水混凝土的配合比,应符合下列规定." before "(1)水泥用量…"), or items numbered from 1 again
    after one that ends announcing them (``:``, 下列…, 如下, 以下几点); None when it introduces none."""

    if _marker_rank(text) != 1 or following is None or following.kind != "paragraph":
        return None
    reading = following.payload.reading
    rank = _marker_rank(reading)
    if rank is not None and rank >= 2:
        return rank
    if rank == 1 and _item_number(reading) == 1 and (_item_number(text) or 0) > 1 and _LEAD_END_RE.search(text):
        return 1
    return None


def _has_registered_value(text: str) -> bool:
    if any(int(match.group("n")) in VALID_GRADES for match in GRADE_RE.finditer(text)):
        return True
    if any(int(match.group("n")) in VALID_IMPERMEABILITY for match in IMPERMEABILITY_RE.finditer(text)):
        return True
    return bool(LEVEL_VALUE_RE.search(text))


def _loose_candidate(text: str) -> bool:
    """A loose text that is a statement: a registered value, or a sentence (``LOOSE_MIN_CHARS``) with
    标高 or a pointer."""

    if _has_registered_value(text):
        return True
    if len(text.replace(" ", "")) < LOOSE_MIN_CHARS:
        return False
    return "标高" in text or (_POINTER_WORD_RE.search(text) is not None and bool(find_pointers(text)))


def _loose_seed(text: str) -> bool:
    """A text worth joining with its line to see whether the line is a loose statement."""

    return _has_registered_value(text) or "标高" in text or _POINTER_WORD_RE.search(text) is not None


@dataclass
class _Draft:
    """A statement before ids and scope: text with its handle spans and where it sits."""

    source_kind: str
    view: SubView | None
    tier: str
    text: str
    spans: tuple[tuple[int, int, str], ...]
    group: str
    order: tuple[Any, ...]
    heading_path: tuple[str, ...] = ()
    item: str | None = None
    context: ScopeContext = field(default_factory=ScopeContext)
    table: TableContext | None = None
    caption: str | None = None
    column_headers: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()
    extra_handles: tuple[str, ...] = ()


class _LooseGroups:
    """Identical loose texts of one view: the first copy is the statement; later copies add their
    handles to it and flag it ``repeated:<copies>``."""

    def __init__(self) -> None:
        self.drafts: dict[tuple[str | None, str], list[_Draft]] = {}
        self.copies: dict[tuple[str | None, str], int] = {}

    @staticmethod
    def _key(view: SubView | None, text: str) -> tuple[str | None, str]:
        return (view.key if view is not None else None, text)

    def repeat(self, view: SubView | None, text: str, handles: Sequence[str]) -> bool:
        key = self._key(view, text)
        if key not in self.drafts:
            return False
        self.copies[key] += 1
        for draft in self.drafts[key]:
            draft.extra_handles += tuple(handle for handle in handles if handle not in draft.extra_handles)
        return True

    def add(self, view: SubView | None, text: str, drafts: list[_Draft]) -> None:
        key = self._key(view, text)
        self.drafts[key] = drafts
        self.copies[key] = 1

    def flag(self) -> None:
        for key, drafts in self.drafts.items():
            if self.copies[key] > 1:
                for draft in drafts:
                    draft.flags += (f"{FLAG_REPEATED}:{self.copies[key]}",)


@dataclass
class _Element:
    """A paragraph or a table on a page, for reading order and headings."""

    kind: str
    bbox: Box
    owner: tuple[int, str]
    payload: Any
    order: tuple[Any, ...] = ()


class _SheetReader:
    def __init__(self, sheet: Sheet, skeleton: ProjectSkeleton, resolver: "_TargetResolver", checker: "_SkeletonChecks") -> None:
        self.sheet = sheet
        self.skeleton = skeleton
        self.resolver = resolver
        self.checker = checker
        self.split = split_sheet(sheet)
        self.views = self.split.views
        self.notes_sheet = _is_notes_sheet(self.split)
        excluded = {item.entity.index for item in self.split.excluded}
        self.entities = [entity for entity in sheet.entities if entity.index not in excluded and not entity.nested]
        self.allowed = {entity.index for entity in self.entities}
        self.by_handle: dict[str, Entity] = {}
        for entity in self.entities:
            self.by_handle.setdefault(entity.handle, entity)
        self.blocks: list[tuple[NoteBlock, SubView | None]] = [(block, view) for view in self.views for block in view.notes]
        if self.views:
            self.blocks.extend((block, None) for block in self.views[0].shared_notes)
        self.block_of: dict[str, int] = {}
        self.item_starts: set[str] = set()
        for position, (block, _) in enumerate(self.blocks):
            for handle in block.handles:
                self.block_of.setdefault(handle, position)
            self.item_starts.update(item.handles[0] for item in block.items if item.number and item.handles)
        self.title_handles = {handle for view in self.views if view.title for handle in view.title.handles}
        self.registrations: dict[str, ViewRegistration] = {}
        for view in self.views:
            try:
                self.registrations[view.key] = skeleton.registration(sheet.drawing_id, view.key)
            except KeyError:
                pass
        frames = sorted({reg.frame_id for reg in self.registrations.values() if reg.registered and reg.frame_id})
        self.sheet_frame = frames[0] if len(frames) == 1 else None
        self.multi_view = sum(1 for view in self.views if view.title is not None) > 1 or len(self.views) > 1

    # ---------------------------------------------------------------- overall

    def statements(self) -> list[Statement]:
        drafts: list[_Draft] = []
        drafts.extend(self._title_drafts())
        if self.notes_sheet:
            texts, segments = layout_inputs(self.entities)
            joins = join_same_line(texts, segments)
            grids = read_tables(texts, segments).grids
            drafts.extend(self._notes_page_drafts(joins, grids))
        else:
            drafts.extend(self._plan_note_drafts())
            drafts.extend(self._loose_drafts())
        drafts.sort(key=lambda draft: draft.order)
        return self._finish(drafts)

    # ---------------------------------------------------------------- views and tiers

    def _view_level(self, view: SubView | None) -> ViewLevel | None:
        if view is None:
            return None
        registration = self.registrations.get(view.key)
        return registration.level if registration is not None else None

    def _title_level(self, view: SubView | None) -> LevelScope | None:
        return self.checker.title_scope(self._view_level(view))

    def _tier(self, view: SubView | None) -> str:
        if self.notes_sheet:
            return TIER_PROJECT
        if view is None or not self.multi_view:
            return TIER_SHEET
        return TIER_VIEW

    def _context(self, view: SubView | None) -> ScopeContext:
        if view is None:
            return ScopeContext()
        title = view.title.text if view.title is not None else None
        return ScopeContext(view_title=title, view_kind=view.kind, title_level=self._title_level(view))

    def _view_of_handle(self, handle: str) -> SubView | None:
        entity = self.by_handle.get(handle)
        if entity is None:
            return None
        return self.split.view_of(entity)

    # ---------------------------------------------------------------- titles

    def _title_drafts(self) -> list[_Draft]:
        out = []
        for view in self.views:
            if view.title is None or not view.title.text.strip():
                continue
            text = view.title.text
            spans = _entity_spans(text, [(handle, self._entity_text(handle)) for handle in view.title.handles])
            out.append(_Draft(
                SOURCE_TITLE, view, self._tier(view), text, spans, group=view.title.handles[0] if view.title.handles else view.key,
                order=(0, view.index, 0, 0),
                context=ScopeContext(view_title=None, view_kind=view.kind, title_level=self._title_level(view)),
                extra_handles=tuple(view.title.handles),
            ))
        return out

    def _entity_text(self, handle: str) -> str:
        entity = self.by_handle.get(handle)
        return entity.text.value if entity is not None and entity.text is not None else ""

    # ---------------------------------------------------------------- notes pages

    def _notes_page_drafts(self, joins: Sequence[JoinedText], grids: Sequence[TableGrid]) -> list[_Draft]:
        table_handles: set[str] = set()
        for grid in grids:
            for cell in grid.cells:
                table_handles.update(cell.handles)
                for item in cell.items:
                    table_handles.update(item.all_handles)
                for label in (cell.column_label, cell.row_label):
                    if label is not None:
                        table_handles.update(label.all_handles)
        elements: list[_Element] = []
        loose: list[JoinedText] = []
        for joined in joins:
            handles = joined.all_handles
            if any(handle in table_handles for handle in handles):
                continue
            if not any(handle in self.block_of for handle in handles):
                if not any(handle in self.title_handles for handle in handles):
                    loose.append(joined)
                continue
            elements.append(_Element("paragraph", joined.bbox, (0, ""), joined))
        for grid in grids:
            elements.append(_Element("table", grid.bbox, (0, ""), grid))
        _flow_order(elements, self._text_height())
        out: list[_Draft] = []
        section: str | None = None
        sub: str | None = None
        leads: list[tuple[str, int | None, int]] = []
        previous_paragraph: _Element | None = None
        for position, element in enumerate(elements):
            if element.kind == "table":
                path = tuple(item for item in (section, sub, *(lead[0] for lead in leads)) if item)
                caption = self._caption(element, previous_paragraph)
                out.extend(self._table_drafts(element.payload, element.order, path, caption))
                continue
            joined: JoinedText = element.payload
            text, spans = _reading(joined)
            flags = tuple(f"{FLAG_LAYOUT}{note.code}" for note in joined.notes if note.code == "possible_continuation")
            following = elements[position + 1] if position + 1 < len(elements) else None
            if _section_heading(text):
                section, sub, leads = text.strip(), None, []
                path: tuple[str, ...] = ()
                flags += (FLAG_HEADING,)
            elif _subheading(text, following):
                sub, leads = text.strip(), []
                path = tuple(item for item in (section,) if item)
                flags += (FLAG_SUBHEADING,)
            else:
                rank = _marker_rank(text)
                while leads and rank is not None and (
                    rank < leads[-1][2] or (rank == leads[-1][2] == 1 and _item_number(text) == (leads[-1][1] or 0) + 1)
                ):
                    leads.pop()
                if rank == 1:
                    sub = None
                path = tuple(item for item in (section, sub, *(lead[0] for lead in leads)) if item)
                child_rank = _lead_in(text, following)
                if child_rank is not None:
                    leads.append((text.strip().rstrip(":：.．。"), _item_number(text), child_rank))
            view = self.blocks[self.block_of[next(h for h in joined.all_handles if h in self.block_of)]][1]
            out.extend(self._paragraph_drafts(SOURCE_NOTE, view, text, spans, element.order, path, flags))
            previous_paragraph = element
        grouped = _LooseGroups()
        for joined in loose:
            text, spans = _reading(joined)
            if not _loose_candidate(text):
                continue
            view = self._view_of_handle(joined.handles[0]) if joined.handles else None
            if grouped.repeat(view, text, joined.all_handles):
                continue
            order = (3, view.index if view is not None else len(self.views), -joined.bbox[3], joined.bbox[0])
            drafts = self._paragraph_drafts(SOURCE_LOOSE, view, text, spans, order, (), ())
            grouped.add(view, text, drafts)
            out.extend(drafts)
        grouped.flag()
        return out

    def _text_height(self) -> float:
        heights = [entity.text.height for entity in self.entities if entity.text is not None and entity.text.height]
        return _median(heights, 3.0)

    def _caption(self, table: _Element, previous: _Element | None) -> HeaderRef | None:
        grid: TableGrid = table.payload
        titles = [cell for cell in grid.cells if "title_row" in cell.hints and cell.content is not None]
        if titles:
            text = " ".join(cell.reading for cell in titles)
            return HeaderRef(text, tuple(handle for cell in titles for handle in cell.handles))
        if previous is None:
            return None
        joined: JoinedText = previous.payload
        gap = joined.bbox[1] - grid.bbox[3]
        if -grid.text_height <= gap <= 4 * max(grid.text_height, joined.height) and _meets(
            (joined.bbox[0], 0.0, joined.bbox[2], 1.0), (grid.bbox[0], 0.0, grid.bbox[2], 1.0)
        ):
            return HeaderRef(joined.reading.strip(), joined.all_handles)
        return None

    def _table_drafts(self, grid: TableGrid, order: tuple[Any, ...], path: tuple[str, ...], caption: HeaderRef | None) -> list[_Draft]:
        view = self.views[0] if self.views else None
        first = next((cell.handles[0] for cell in grid.cells if cell.handles), "")
        table_id = f"tb:{self.sheet.drawing_id}:{first}"
        body = set(id(cell) for cell in grid.body_cells())
        out: list[_Draft] = []
        for position, cell in enumerate(grid.cells):
            footer = "footer_row" in cell.hints
            if id(cell) not in body and not footer:
                continue
            if "outside" in cell.hints or cell.not_applicable:
                continue
            items = tuple(cell.items) or ((cell.content,) if cell.content is not None else ())
            items += tuple(cell.other_texts)
            if not items:
                continue
            row_headers = tuple(HeaderRef(item.reading, item.handles) for item in grid.row_headers(cell) if item.content is not None) if not footer else ()
            column_headers = tuple(
                HeaderRef(item.reading, item.handles) for item in grid.column_headers(cell)
                if item.content is not None and "title_row" not in item.hints
            ) if not footer else ()
            row_labels = ()
            if not footer:
                row_labels = tuple(
                    HeaderRef(other.reading, other.handles) for other in grid.cells
                    if id(other) in body and other is not cell and other.content is not None
                    and other.row <= cell.last_row and cell.row <= other.last_row and other.last_col < cell.col
                    and not _DIGIT_RE.search(other.reading)
                )
            context = TableContext(
                table_id=table_id, shape=(grid.n_rows, grid.n_cols), row=cell.row, col=cell.col,
                role="footer" if footer else "body", row_headers=row_headers, column_headers=column_headers,
                row_labels=row_labels, caption=caption,
            )
            scope_context = ScopeContext(
                row_headers=tuple(ref.text for ref in row_headers),
                column_headers=tuple(ref.text for ref in column_headers),
                table_cell=not footer,
            )
            for item_index, item in enumerate(items):
                text, spans = _reading(item)
                drafts = self._paragraph_drafts(
                    SOURCE_TABLE, view, text, spans, order + (position, item_index), path, (), context=scope_context,
                )
                for draft in drafts:
                    draft.table = context
                    draft.caption = caption.text if caption is not None else None
                    draft.column_headers = tuple(ref.text for ref in column_headers)
                out.extend(drafts)
        return out

    # ---------------------------------------------------------------- drawing sheets

    def _plan_note_drafts(self) -> list[_Draft]:
        if not self.blocks:
            return []
        regions = []
        for block, _ in self.blocks:
            height = _median([line.bbox[3] - line.bbox[1] for line in block.lines], 3.0)
            regions.append(_grow(block.bbox, REGION_MARGIN_H * height))
        joins = self._region_joins(_merge_boxes(regions))
        elements: list[_Element] = []
        seen: set[int] = set()
        for joined in joins:
            blocks = [self.block_of[handle] for handle in joined.all_handles if handle in self.block_of]
            if not blocks or id(joined) in seen:
                continue
            seen.add(id(joined))
            view = self.blocks[blocks[0]][1]
            owner = (view.index if view is not None else len(self.views), view.key if view is not None else "")
            elements.append(_Element("paragraph", joined.bbox, owner, joined))
        _flow_order(elements, self._text_height())
        out: list[_Draft] = []
        for element in elements:
            joined = element.payload
            text, spans = _reading(joined)
            view = self.blocks[self.block_of[next(h for h in joined.all_handles if h in self.block_of)]][1]
            flags = tuple(f"{FLAG_LAYOUT}{note.code}" for note in joined.notes if note.code == "possible_continuation")
            out.extend(self._paragraph_drafts(SOURCE_NOTE, view, text, spans, element.order, (), flags))
        return out

    def _region_joins(self, regions: Sequence[Box]) -> list[JoinedText]:
        out: list[JoinedText] = []
        claimed: set[str] = set()
        for region in regions:
            members = [entity for entity in self.sheet.query(region) if entity.index in self.allowed]
            texts, segments = layout_inputs(members)
            for joined in join_same_line(texts, segments):
                if any(handle in claimed for handle in joined.all_handles):
                    continue
                claimed.update(joined.all_handles)
                out.append(joined)
        return out

    def _loose_drafts(self) -> list[_Draft]:
        note_handles = set(self.block_of)
        candidates: list[tuple[SubView, Entity]] = []
        for view in self.views:
            if view.view_type in SKIP_LOOSE_VIEW_TYPES:
                continue
            for entity in view.texts():
                if entity.handle in note_handles or entity.handle in self.title_handles or entity.text is None:
                    continue
                if entity.index not in self.allowed:
                    continue
                if _loose_seed(entity.text.value):
                    candidates.append((view, entity))
        out: list[_Draft] = []
        claimed: set[str] = set()
        grouped = _LooseGroups()
        for view, entity in candidates:
            if entity.handle in claimed:
                continue
            height = entity.text.height or 3.0
            joins = self._region_joins([_grow(entity.bbox, REGION_MARGIN_H * height)])
            joined = next((item for item in joins if entity.handle in item.all_handles), None)
            if joined is None:
                continue
            if any(handle in note_handles or handle in self.title_handles for handle in joined.all_handles):
                continue
            claimed.update(joined.all_handles)
            text, spans = _reading(joined)
            if not _loose_candidate(text):
                continue
            if grouped.repeat(view, text, joined.all_handles):
                continue
            order = (3, view.index, -joined.bbox[3], joined.bbox[0])
            drafts = self._paragraph_drafts(SOURCE_LOOSE, view, text, spans, order, (), ())
            for draft in drafts:
                draft.extra_handles = tuple(joined.all_handles)
            grouped.add(view, text, drafts)
            out.extend(drafts)
        grouped.flag()
        return out

    # ---------------------------------------------------------------- sentences

    def _paragraph_drafts(
        self,
        source_kind: str,
        view: SubView | None,
        text: str,
        spans: tuple[tuple[int, int, str], ...],
        order: tuple[Any, ...],
        path: tuple[str, ...],
        flags: tuple[str, ...],
        *,
        context: ScopeContext | None = None,
    ) -> list[_Draft]:
        group = spans[0][2] if spans else ""
        numbered = source_kind == SOURCE_NOTE and group in self.item_starts
        item, pieces = _sentences(text, numbered_item=numbered)
        out = []
        for position, (start, end) in enumerate(pieces):
            out.append(_Draft(
                source_kind, view, self._tier(view), text[start:end], _clip(spans, start, end), group,
                order + (position,), heading_path=path, item=item,
                context=context if context is not None else self._context(view), flags=flags,
            ))
        return out

    # ---------------------------------------------------------------- statements

    def _finish(self, drafts: Sequence[_Draft]) -> list[Statement]:
        out: list[Statement] = []
        seen: dict[str, int] = {}
        for draft in drafts:
            for piece in self._split_members(draft):
                handles = tuple(dict.fromkeys(span[2] for span in sorted(piece.spans)))
                if piece.extra_handles:
                    handles = tuple(dict.fromkeys(handles + piece.extra_handles))
                if not handles:
                    continue
                base = f"st:{self.sheet.drawing_id}:{handles[0]}"
                count = seen.get(base, 0) + 1
                seen[base] = count
                statement_id = base if count == 1 else f"{base}~{count}"
                out.append(self._statement(piece, statement_id, handles))
        return out

    def _split_members(self, draft: _Draft) -> list[_Draft]:
        """The statements of one sentence: cut before a default word's clause that follows values
        (``default_split``), then between values of one quantity said of different members."""

        level, taken = read_level_scope(draft.text)
        values = parse_values(draft.text, draft.spans, exclude=taken, column_headers=draft.column_headers, caption=draft.caption)
        default_cut = default_clause_start(draft.text, values)
        if default_cut is not None:
            halves = (_piece(draft, 0, default_cut, FLAG_DEFAULT_SPLIT), _piece(draft, default_cut, len(draft.text), FLAG_DEFAULT_SPLIT))
            return [item for half in halves if half is not None for item in self._split_members(half)]
        cuts = _member_cuts(draft.text, values)
        if cuts is None:
            return [draft]
        if cuts == "multi":
            draft.flags += (FLAG_MULTI_VALUE,)
            return [draft]
        pieces = []
        start = 0
        for cut in list(cuts) + [len(draft.text)]:
            piece = _piece(draft, start, cut, FLAG_MEMBER_SPLIT)
            if piece is not None:
                pieces.append(piece)
            start = cut
        return pieces

    def _statement(self, draft: _Draft, statement_id: str, handles: tuple[str, ...]) -> Statement:
        view = draft.view
        level, taken = read_level_scope(draft.text)
        values = parse_values(draft.text, draft.spans, exclude=taken, column_headers=draft.column_headers, caption=draft.caption)
        scope = read_scope(draft.text, values, draft.context, level=level)
        frame_id, basis = self._frame(view)
        scope = self.checker.check(scope, frame_id, basis, draft.tier)
        values = self.checker.check_values(values, frame_id)
        mentions = find_pointers(draft.text)
        pointers = tuple(self._pointer(mention, view) for mention in mentions)
        topics = topics_of(
            draft.text, values, pointers=bool(pointers), default=scope.default_marker is not None,
            restricted=scope.restriction is not None,
        )
        heading = draft.heading_path[-1] if draft.heading_path else None
        title = view.title.text if view is not None and view.title is not None else None
        return Statement(
            statement_id=statement_id,
            drawing_id=self.sheet.drawing_id,
            formal_number=self.sheet.formal_number,
            view_key=view.key if view is not None else None,
            view_type=view.view_type if view is not None else None,
            view_kind=view.kind if view is not None else None,
            view_title=title,
            source_kind=draft.source_kind,
            tier=draft.tier,
            heading=heading,
            text=draft.text,
            handles=handles,
            topics=topics,
            values=values,
            scope=scope,
            pointers=pointers,
            heading_path=draft.heading_path,
            item=draft.item,
            group_id=f"{self.sheet.drawing_id}:{draft.group}" if draft.group else None,
            table=draft.table,
            flags=tuple(dict.fromkeys(draft.flags)),
        )

    def _frame(self, view: SubView | None) -> tuple[str | None, str]:
        if self.notes_sheet:
            return None, "project"
        if view is not None:
            registration = self.registrations.get(view.key)
            if registration is not None and registration.registered and registration.frame_id:
                return registration.frame_id, "view"
        if self.sheet_frame is not None:
            return self.sheet_frame, "sheet"
        return None, "none"

    def _pointer(self, mention: PointerMention, view: SubView | None) -> Pointer:
        match = self.resolver.resolve(mention.target, from_drawing=self.sheet.drawing_id, from_view=view.key if view else None)
        return Pointer(
            word=mention.word, target=mention.target, kind=match.kind, status=match.status,
            drawing_ids=match.drawing_ids, formal_numbers=match.formal_numbers, span=mention.span, rule=match.rule,
            target_handles=match.handles,
        )


def _piece(draft: _Draft, start: int, end: int, flag: str) -> _Draft | None:
    """``draft.text[start:end]`` without edge punctuation as a statement of its own, or None if empty."""

    while start < end and draft.text[start] in _TRIM:
        start += 1
    while end > start and draft.text[end - 1] in _TRIM + ";；":
        end -= 1
    if end <= start:
        return None
    return _Draft(
        draft.source_kind, draft.view, draft.tier, draft.text[start:end], _clip(draft.spans, start, end), draft.group,
        draft.order, heading_path=draft.heading_path, item=draft.item, context=draft.context,
        table=draft.table, caption=draft.caption, column_headers=draft.column_headers,
        flags=draft.flags + (flag,),
    )


def _member_cuts(text: str, values: Sequence[ParsedValue]) -> tuple[int, ...] | str | None:
    """Where to cut a sentence holding several values of one quantity, each with its own member
    words (after each value but the last, a range after its high end, over trailing punctuation);
    ``"multi"`` when they cannot be told apart; None when there is nothing to cut."""

    quantities: list[str] = []
    for value in values:
        if value.quantity not in quantities:
            quantities.append(value.quantity)
    for quantity in quantities:
        group = [value for value in whole_ranges(values) if value.quantity == quantity]
        if len(group) < 2:
            continue
        own = own_members_by_value(text, group)
        if not all(own) or len(set(own)) < len(own):
            return "multi"
        cuts = []
        for value in group[:-1]:
            cut = value.span[1]
            while cut < len(text) and text[cut] in _TRIM + ";；":
                cut += 1
            cuts.append(cut)
        return tuple(cuts)
    return None


def _entity_spans(text: str, parts: Sequence[tuple[str, str]]) -> tuple[tuple[int, int, str], ...]:
    """Spans of entity texts found in order inside ``text``; an entity not found covers nothing."""

    spans = []
    cursor = 0
    for handle, value in parts:
        value = value.strip()
        position = text.find(value, cursor) if value else -1
        if position < 0:
            continue
        spans.append((position, position + len(value), handle))
        cursor = position + len(value)
    if not spans and parts:
        spans.append((0, len(text), parts[0][0]))
    return tuple(spans)


def _flow_order(elements: list[_Element], text_height: float) -> None:
    """Reading order of page elements: grouped by owner, then into columns (elements whose x
    extents overlap by 30 % of the narrower), columns left to right, each top down."""

    groups: dict[tuple[int, str], list[_Element]] = {}
    for element in elements:
        groups.setdefault(element.owner, []).append(element)
    for owner in sorted(groups):
        members = sorted(groups[owner], key=lambda item: (item.bbox[0], -item.bbox[3], item.bbox[2]))
        parent = list(range(len(members)))

        def find(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for i, a in enumerate(members):
            for j in range(i + 1, len(members)):
                b = members[j]
                if b.bbox[0] > a.bbox[2]:
                    continue
                overlap = min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0])
                narrower = max(min(a.bbox[2] - a.bbox[0], b.bbox[2] - b.bbox[0]), text_height)
                if overlap >= 0.3 * narrower:
                    parent[find(j)] = find(i)
        columns: dict[int, list[_Element]] = {}
        for i, element in enumerate(members):
            columns.setdefault(find(i), []).append(element)
        ranked = sorted(columns.values(), key=lambda items: (min(item.bbox[0] for item in items), -max(item.bbox[3] for item in items)))
        for column_index, column in enumerate(ranked):
            for row_index, element in enumerate(sorted(column, key=lambda item: (-item.bbox[3], item.bbox[0], item.bbox[2]))):
                element.order = (1, owner[0], column_index, row_index)
    elements.sort(key=lambda item: item.order)


# =========================================================================== skeleton checks


class _SkeletonChecks:
    """Scope items checked against the skeleton: axis labels, level bounds and level values."""

    def __init__(self, skeleton: ProjectSkeleton) -> None:
        self.skeleton = skeleton
        self.labels: dict[str, tuple[frozenset[str], frozenset[str]]] = {}
        for frame in skeleton.frames:
            x = frozenset(axis.label.upper() for axis in frame.axes_x if axis.label)
            y = frozenset(axis.label.upper() for axis in frame.axes_y if axis.label)
            if x or y:
                self.labels[frame.frame_id] = (x, y)

    def title_scope(self, level: ViewLevel | None) -> LevelScope | None:
        if level is None or level.kind == "none" or not level.ends:
            return None
        bounds = {end.end: self._title_bound(end) for end in level.ends}
        if level.kind == "single":
            bound = bounds.get("at") or next(iter(bounds.values()))
            return LevelScope("at", bound, bound, level.raw or bound.written, "view_title")
        return LevelScope("range", bounds.get("lower"), bounds.get("upper"), level.raw or "", "view_title")

    @staticmethod
    def _title_bound(end) -> LevelBound:
        value = end.value_m if end.status == "stated" else None
        return LevelBound(end.written, value, end.name, None, (end.level_id,) if end.level_id else (), end.status)

    def check(self, scope: StatementScope, frame_id: str | None, basis: str, tier: str) -> StatementScope:
        """Level bounds and axis labels against the skeleton. A view-title level is the skeleton's
        own reading and is kept as it is; an end of it without a number is marked
        ``title_level_unresolved:<name>`` (a text-written one ``level_name_unresolved:<name>``)."""

        undetermined = list(scope.undetermined)
        level = scope.level
        if level is not None and level.source == "view_title":
            for bound in dict.fromkeys(item for item in (level.lower, level.upper) if item is not None):
                if bound.status == "unresolved":
                    undetermined.append(f"{TITLE_LEVEL_UNRESOLVED}:{bound.name or bound.written}")
        elif level is not None:
            lower = self._bound(level.lower, frame_id, undetermined)
            upper = self._bound(level.upper, frame_id, undetermined) if level.upper is not level.lower else lower
            level = LevelScope(level.kind, lower, upper, level.text, level.source)
        axes = []
        for axis in scope.axes:
            checked = self._axis(axis, frame_id)
            if checked.status != "known":
                undetermined.append(f"axis_labels_unknown:{'-'.join(axis.labels)}")
            axes.append(checked)
        return replace(
            scope, level=level, axes=tuple(axes), tier=tier, frame_id=frame_id, frame_basis=basis,
            undetermined=tuple(dict.fromkeys(undetermined)),
        )

    def _frames(self, frame_id: str | None) -> list[str]:
        if frame_id is not None:
            return [frame_id]
        return [frame.frame_id for frame in self.skeleton.frames]

    def _bound(self, bound: LevelBound | None, frame_id: str | None, undetermined: list[str]) -> LevelBound | None:
        if bound is None:
            return None
        frames = self._frames(frame_id)
        if bound.value_m is not None:
            ids = tuple(
                level.level_id for level in self.skeleton.levels
                if level.frame_id in frames and level.value_m is not None and abs(level.value_m - bound.value_m) <= LEVEL_TOL_M
            )
            status = "stated" if ids else "not_in_skeleton"
        elif bound.name:
            levels = [level for level in self.skeleton.levels_named(bound.name) if level.frame_id in frames]
            ids = tuple(level.level_id for level in levels)
            if any(level.value_m is not None for level in levels):
                status = "borrowed_exact_name"
            else:
                status = "unresolved"
                undetermined.append(f"{LEVEL_NAME_UNRESOLVED}:{bound.name}")
        else:
            ids, status = (), "not_in_skeleton"
        return LevelBound(bound.written, bound.value_m, bound.name, bound.inclusive, ids, status)

    def _axis(self, axis: AxisScope, frame_id: str | None) -> AxisScope:
        frames = [frame_id] if frame_id in self.labels else ([] if frame_id is not None else sorted(self.labels))
        for frame in frames:
            x, y = self.labels[frame]
            labels = set(axis.labels)
            if labels <= x | y:
                orientation = "x" if labels <= x else ("y" if labels <= y else "mixed")
                zones = tuple(
                    zone.zone_id for zone in self.skeleton.zones
                    if zone.frame_id == frame and zone.kind == "axis_rectangle" and axis.kind == "range"
                    and (zone.x_range == axis.labels or zone.y_range == axis.labels)
                )
                return AxisScope(axis.kind, axis.labels, axis.text, "known", (frame,), orientation, zones)
        return AxisScope(axis.kind, axis.labels, axis.text, "unknown_labels", tuple(frames), None, ())

    def check_values(self, values: Sequence[ParsedValue], frame_id: str | None) -> tuple[ParsedValue, ...]:
        frames = self._frames(frame_id)
        out = []
        for value in values:
            if value.quantity == QUANTITY_LEVEL and value.number is not None:
                ids = tuple(
                    level.level_id for level in self.skeleton.levels
                    if level.frame_id in frames and level.value_m is not None and abs(level.value_m - value.number) <= LEVEL_TOL_M
                )
                value = ParsedValue(
                    value.quantity, value.text, value.number, value.unit, value.handle, value.range_role, value.qualifier,
                    value.members, value.nature, value.span, value.basis, value.room, ids,
                )
            out.append(value)
        return tuple(out)


def _view_at_level(entry: ViewEntry, level_m: float) -> bool:
    values = [end for end in entry.level_ends if end[2] is not None]
    if entry.level_kind == "single":
        return any(abs(end[2] - level_m) <= LEVEL_TOL_M for end in values)
    if entry.level_kind == "range":
        lower = next((end[2] for end in entry.level_ends if end[0] == "lower"), None)
        upper = next((end[2] for end in entry.level_ends if end[0] == "upper"), None)
        if lower is None or upper is None:
            return False
        low, high = sorted((lower, upper))
        return low - LEVEL_TOL_M <= level_m <= high + LEVEL_TOL_M
    return False


def _view_entries(skeleton: ProjectSkeleton, sheets: Sequence[SheetEntry], statements: Sequence[Statement]) -> list[ViewEntry]:
    titles = {sheet.drawing_id: sheet.title for sheet in sheets}
    known = set(titles)
    by_view: dict[tuple[str, str], list[str]] = {}
    title_handles: dict[tuple[str, str], tuple[str, ...]] = {}
    for statement in statements:
        if statement.view_key is not None:
            by_view.setdefault((statement.drawing_id, statement.view_key), []).append(statement.statement_id)
            if statement.source_kind == SOURCE_TITLE:
                title_handles.setdefault((statement.drawing_id, statement.view_key), statement.handles)
    out = []
    for registration in skeleton.registrations:
        if registration.drawing_id not in known:
            continue
        level = registration.level
        out.append(ViewEntry(
            drawing_id=registration.drawing_id,
            formal_number=registration.formal_number,
            sheet_title=titles.get(registration.drawing_id, ""),
            view_key=registration.view_key,
            view_index=registration.view_index,
            kind=registration.kind,
            view_type=registration.view_type,
            title=registration.title,
            title_handles=title_handles.get((registration.drawing_id, registration.view_key), level.title_handles),
            frame_id=registration.frame_id,
            registration=registration.status,
            level_kind=level.kind,
            level_status=level.status,
            level_ids=level.level_ids,
            level_ends=tuple((end.end, end.written, end.value_m, end.status) for end in level.ends),
            zone_ids=registration.zone_ids,
            statement_ids=tuple(by_view.get((registration.drawing_id, registration.view_key), ())),
        ))
    return out


# =========================================================================== pointer targets


class _TargetResolver:
    """Pointer targets → drawings of the set (by drawing number, title, registered view type or a text
    on a sheet), or not in the set; see the module doc for the order."""

    def __init__(self, skeleton: ProjectSkeleton, sheets: Sequence[SheetEntry], inventory: _Inventory | None = None,
                 missing_sheets: Sequence[tuple[str, str]] = ()) -> None:
        self.skeleton = skeleton
        self.sheets = {sheet.drawing_id: sheet for sheet in sheets}
        self.order = {sheet.drawing_id: position for position, sheet in enumerate(sheets)}
        self.texts = inventory.texts if inventory is not None else {}
        self.complete = inventory is not None and not missing_sheets
        self.level_values = {level.level_id: level.value_m for level in skeleton.levels}
        self.titles = [
            (item, tuple(dict.fromkeys(title for title in (
                _name_key(item.title),
                _name_key(self.sheets[item.drawing_id].title) if item.view_index == 0 else "",
            ) if title)))
            for item in skeleton.registrations if item.drawing_id in self.sheets
        ]
        self.title_words = tuple(dict.fromkeys(
            [_name_key(sheet.title) for sheet in sheets if sheet.title]
            + [title for _, titles in self.titles for title in titles]
        ))
        numbers: dict[tuple[int, int], list[str]] = {}
        for sheet in sheets:
            found = _FORMAL_NUMBER_RE.fullmatch(sheet.formal_number.strip())
            if found is not None:
                numbers.setdefault((int(found.group(1)), int(found.group(2))), []).append(sheet.drawing_id)
        self.numbers = numbers

    def _match(self, name: str, kind: str, rule: str | None, registrations: Iterable[ViewRegistration], *,
               status: str = TARGET_IN_SET, reason: str | None = None) -> TargetMatch:
        found = [registration for registration in registrations if registration.drawing_id in self.sheets]
        if not found:
            return TargetMatch(name, TARGET_UNRESOLVED, kind, rule, reason=reason or "no_view_of_that_type")
        found.sort(key=lambda item: (self.order[item.drawing_id], item.view_index))
        drawings = tuple(dict.fromkeys(item.drawing_id for item in found))
        return TargetMatch(
            name, status, kind, rule, drawings, tuple(self.sheets[drawing].formal_number for drawing in drawings),
            tuple((item.drawing_id, item.view_key) for item in found), reason,
        )

    def _place(self, name: str, kind: str, drawings: Iterable[str], from_drawing: str | None, *, several: str,
               reason: str, views: Sequence[tuple[str, str]] = (), handles: Sequence[str] = ()) -> TargetMatch:
        """A name found on ``drawings``: ``same_sheet`` when that is only the pointing sheet, ``in_set``
        for one other drawing, ``several`` (``in_set`` or ``ambiguous``) for more."""

        ordered = tuple(sorted(dict.fromkeys(drawings), key=lambda drawing: self.order[drawing]))
        if ordered == (from_drawing,):
            status = TARGET_SAME_SHEET
        else:
            status = TARGET_IN_SET if len(ordered) == 1 else several
        return TargetMatch(
            name, status, kind, None, ordered, tuple(self.sheets[drawing].formal_number for drawing in ordered),
            tuple(views), reason, tuple(handles),
        )

    def resolve(self, name: str, *, from_drawing: str | None = None, from_view: str | None = None) -> TargetMatch:
        match = self._resolve(name, from_drawing=from_drawing, from_view=from_view)
        if not self.complete and match.status == TARGET_IN_SET and match.kind != KIND_DRAWING_NUMBER:
            return replace(match, status=TARGET_AMBIGUOUS, reason="set_incomplete")
        return match

    def _resolve(self, name: str, *, from_drawing: str | None, from_view: str | None) -> TargetMatch:
        cleaned = clean_target(name)
        kind, rule = classify_target(cleaned)
        key = _name_key(cleaned)
        core = _GENERIC_NAME_RE.sub("", key)
        registrations = self.skeleton.registrations
        if kind == KIND_DRAWING_NUMBER:
            return self._by_number(name, cleaned, rule, from_drawing)
        if kind not in CONTEXT_KINDS and len(core) >= 2:
            exact = [item for item, titles in self.titles if key in titles]
            if exact:
                return self._place(
                    name, KIND_TITLE, (item.drawing_id for item in exact), from_drawing, several=TARGET_IN_SET,
                    reason="title", views=[(item.drawing_id, item.view_key) for item in self._sorted(exact)],
                )
        if kind == "general_notes":
            return self._match(name, kind, rule, (
                item for item in registrations
                if item.view_type == "general_notes"
                and ("总说明" in (item.title or "") or "总说明" in self.sheets.get(item.drawing_id, SheetEntry("", "", "", False, (), 0)).title)
            ))
        if kind == "column_schedule":
            return self._match(name, kind, rule, (item for item in registrations if item.view_type == "column_schedule"))
        if kind == "column_plan":
            return self._match(name, kind, rule, (item for item in registrations if item.view_type == "column_plan"))
        if kind == "same_level_slab_plan":
            return self._same_level(name, kind, rule, from_drawing, from_view)
        if kind in CONTEXT_KINDS:
            if from_drawing is None:
                return TargetMatch(name, TARGET_NEEDS_CONTEXT, kind, rule, reason="needs_from_drawing")
            own = [item for item in registrations if item.drawing_id == from_drawing]
            if kind == "plan_view":
                plans = [item for item in own if item.kind == "plan"]
                if not plans:
                    return TargetMatch(name, TARGET_AMBIGUOUS, kind, rule, reason="no_plan_view_on_this_sheet")
                return self._match(name, kind, rule, plans, status=TARGET_SAME_SHEET)
            return self._match(name, kind, rule, own, status=TARGET_SAME_SHEET)
        if kind in NOT_IN_SET_KINDS and kind != KIND_MISSING:
            return TargetMatch(name, TARGET_NOT_IN_SET, kind, rule, reason="on_not_in_set_list")
        if len(core) < 2:
            return TargetMatch(name, TARGET_UNKNOWN, KIND_UNKNOWN, None, reason="generic_name")
        words_only = _DOCUMENT_WORDS_RE.fullmatch(key) is not None
        if from_drawing is not None:
            hits = self._texts_naming(key, (from_drawing,))
            if hits:
                return _not_one_by_words(words_only, self._place(
                    name, KIND_SHEET_TEXT, (from_drawing,), from_drawing, several=TARGET_AMBIGUOUS,
                    reason="text_on_this_sheet", handles=[handle for _, handle in hits],
                ))
        loose = [item for item, titles in self.titles if any(_loosely_named(key, title) for title in titles)]
        if loose:
            match = self._place(
                name, KIND_TITLE, (item.drawing_id for item in loose), from_drawing, several=TARGET_AMBIGUOUS,
                reason="title_loose", views=[(item.drawing_id, item.view_key) for item in self._sorted(loose)],
            )
            if len(core) < SPECIFIC_NAME_CHARS and match.status != TARGET_AMBIGUOUS:
                match = replace(match, status=TARGET_AMBIGUOUS, reason="title_loose_short_name")
            return _not_one_by_words(words_only, match)
        hits = self._texts_naming(key, [drawing for drawing in self.sheets if drawing != from_drawing])
        if hits:
            return _not_one_by_words(words_only, self._place(
                name, KIND_SHEET_TEXT, (drawing for drawing, _ in hits), from_drawing,
                several=TARGET_AMBIGUOUS, reason="text_on_another_sheet", handles=[handle for _, handle in hits],
            ))
        if kind == KIND_MISSING:
            if words_only:
                return TargetMatch(name, TARGET_UNKNOWN, KIND_UNKNOWN, None, reason="generic_name")
            if len(core) < SPECIFIC_NAME_CHARS:
                return TargetMatch(name, TARGET_UNKNOWN, KIND_UNKNOWN, None, reason="name_too_generic")
            if _FLOOR_NAME_RE.search(key):
                return TargetMatch(name, TARGET_UNKNOWN, KIND_UNKNOWN, None, reason="floor_named")
            subject = _DOCUMENT_TAIL_RE.sub("", key)
            if len(subject) < 2:
                return TargetMatch(name, TARGET_UNKNOWN, KIND_UNKNOWN, None, reason="subject_too_generic")
            if any(subject[:2] in title for title in self.title_words):
                return TargetMatch(name, TARGET_UNKNOWN, KIND_UNKNOWN, None, reason="subject_named_in_set")
            if not self.complete:
                return TargetMatch(name, TARGET_UNKNOWN, KIND_UNKNOWN, None, reason="set_incomplete")
            return TargetMatch(name, TARGET_NOT_IN_SET, kind, rule, reason="named_document_not_in_set")
        return TargetMatch(name, TARGET_UNKNOWN, KIND_UNKNOWN, None, reason="on_no_list")

    def _sorted(self, registrations: Iterable[ViewRegistration]) -> list[ViewRegistration]:
        return sorted(registrations, key=lambda item: (self.order[item.drawing_id], item.view_index))

    def _by_number(self, name: str, cleaned: str, rule: str | None, from_drawing: str | None) -> TargetMatch:
        """``结施-06`` → the set's sheet 6; ``06/33`` → the sheet numbered so."""

        found = DRAWING_NUMBER_RE.match(cleaned)
        drawings: list[str] = []
        if found is not None and found.group("n"):
            position = int(found.group("n"))
            drawings = [drawing for (number, _), items in self.numbers.items() if number == position for drawing in items]
        elif found is not None:
            drawings = list(self.numbers.get((int(found.group("a")), int(found.group("b"))), ()))
        if len(drawings) != 1:
            reason = "no_sheet_with_that_number" if not drawings else "number_not_unique"
            return TargetMatch(name, TARGET_UNRESOLVED, KIND_DRAWING_NUMBER, rule, reason=reason)
        match = self._place(name, KIND_DRAWING_NUMBER, drawings, from_drawing, several=TARGET_IN_SET, reason="drawing_number")
        return replace(match, rule=rule)

    def _same_level(self, name: str, kind: str, rule: str | None, from_drawing: str | None, from_view: str | None) -> TargetMatch:
        """本层…板…图: a slab plan of the pointing sheet sharing its level, else the slab plans at the
        same numbered level (a level known by name only ties nothing: two roofs are both 屋面)."""

        if from_drawing is None:
            return TargetMatch(name, TARGET_NEEDS_CONTEXT, kind, rule, reason="needs_from_drawing")
        registrations = self.skeleton.registrations
        sources = [
            item for item in registrations
            if item.drawing_id == from_drawing and (from_view is None or item.view_key == from_view)
        ]
        level_ids = {level_id for item in sources for level_id in item.level.level_ids}
        if not level_ids:
            return TargetMatch(name, TARGET_UNRESOLVED, kind, rule, reason="source_view_has_no_level")
        own = [
            item for item in registrations
            if item.drawing_id == from_drawing and item.view_type in SLAB_PLAN_TYPES and level_ids & set(item.level.level_ids)
        ]
        if own:
            return self._match(name, kind, rule, own, status=TARGET_SAME_SHEET, reason="same_title_level_on_this_sheet")
        numbered = {level_id for level_id in level_ids if self.level_values.get(level_id) is not None}
        if not numbered:
            return TargetMatch(name, TARGET_UNRESOLVED, kind, rule, reason="source_level_has_no_number")
        found = [item for item in registrations if item.view_type in SLAB_PLAN_TYPES and numbered & set(item.level.level_ids)]
        if not found:
            return TargetMatch(name, TARGET_UNRESOLVED, kind, rule, reason="no_slab_plan_at_that_level")
        return self._match(name, kind, rule, found, reason="same_title_level")

    def _texts_naming(self, key: str, drawings: Iterable[str]) -> list[tuple[str, str]]:
        """(drawing, handle) of texts that are the name or hold it as a title does (``梁配筋补充表(一)``),
        not a sentence pointing at it (``…详见梁配筋补充表``)."""

        found = []
        for drawing in drawings:
            for handle, text, _ in self.texts.get(drawing, ()):
                if text == key:
                    found.append((drawing, handle))
                    continue
                if len(key) < SPECIFIC_NAME_CHARS or len(text) > len(key) + NAME_TEXT_SLACK:
                    continue
                position = text.find(key)
                if position >= 0 and not _POINTER_BEFORE_RE.search(text[:position]):
                    found.append((drawing, handle))
        return found


def _not_one_by_words(words_only: bool, match: TargetMatch) -> TargetMatch:
    if words_only and len(match.drawing_ids) == 1:
        return TargetMatch(match.name, TARGET_UNKNOWN, KIND_UNKNOWN, None, reason="generic_name")
    return match


def _leftover(short: str, long: str, limit: int = 2) -> str | None:
    """The characters of ``long`` outside ``short`` when ``short`` is a subsequence of ``long`` in at
    most ``limit`` pieces (each piece as long as it can be), else None."""

    if not short or not set(short) <= set(long):
        return None
    runs, position, rest, outside = 0, 0, short, []
    while rest:
        size = len(rest)
        while size and long.find(rest[:size], position) < 0:
            size -= 1
        if not size:
            return None
        runs += 1
        if runs > limit:
            return None
        found = long.find(rest[:size], position)
        outside.append(long[position:found])
        position = found + size
        rest = rest[size:]
    outside.append(long[position:])
    return "".join(outside)


def _loosely_named(name: str, title: str) -> bool:
    """A title the name loosely matches: the name's characters in order in the title in at most two
    pieces (梁配筋图 → 地下室顶板梁配筋图), or the title's in the name when the title is specific and
    most of the name and the rest of the name is generic (基础平面布置图 → 基础平面图; 桩基础平面图
    is another drawing)."""

    if name == title or len(_GENERIC_NAME_RE.sub("", name)) < 2:
        return False
    if _leftover(name, title) is not None:
        return True
    if len(title) < SPECIFIC_NAME_CHARS or len(title) < 0.6 * len(name):
        return False
    extra = _leftover(title, name)
    return extra is not None and _LOOSE_EXTRA_RE.fullmatch(extra) is not None


# =========================================================================== rendering and export


def _place(statement: Statement) -> str:
    """Where a statement sits, for the model: a notes-sheet statement with its headings, outer first
    (``总说明（五.防水混凝土 / 8.防水混凝土的配合比,应符合下列规定）``)."""

    headings = " / ".join(apply_grade_escapes(item) for item in statement.heading_path)
    if statement.source_kind == SOURCE_TITLE:
        return "图名"
    if statement.source_kind == SOURCE_TABLE:
        place = "总说明表格" if statement.tier == TIER_PROJECT else "表格"
        return f"{place}（{headings}）" if headings else place
    if statement.source_kind == SOURCE_LOOSE:
        return f"视图内文字（{statement.view_title or '未命名视图'}）"
    if statement.tier == TIER_PROJECT:
        return f"总说明（{headings}）" if headings else "总说明"
    if statement.tier == TIER_VIEW and statement.view_title:
        return f"视图说明（{statement.view_title}）"
    return "图面说明"


def _render_text(statement: Statement) -> str:
    """The statement's text for the model, rebar grade codes as letters (``4%%13212`` → ``4C12``,
    as ``reading.cad_escapes`` writes them); a table cell with its caption and headers."""

    table = statement.table
    text = apply_grade_escapes(statement.text)
    if table is None:
        return text
    parts = []
    if table.caption is not None:
        parts.append(apply_grade_escapes(table.caption.text))
    if table.role == "footer":
        parts.append(f"表注：{text}")
        return "｜".join(parts)
    row = "、".join(apply_grade_escapes(ref.text) for ref in table.row_headers + table.row_labels)
    column = "/".join(apply_grade_escapes(ref.text) for ref in table.column_headers)
    if row:
        parts.append(f"行：{row}")
    if column:
        parts.append(f"列：{column}")
    parts.append(f"格：{text}")
    return "｜".join(parts)


def _plain(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: _plain(getattr(value, item.name)) for item in fields(value) if not item.name.startswith("_")}
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (frozenset, set)):
        return sorted(_plain(item) for item in value)
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


__all__ = [
    "CACHE_LIMIT",
    "FLAG_DEFAULT_SPLIT",
    "FLAG_HEADING",
    "FLAG_MEMBER_SPLIT",
    "FLAG_MULTI_VALUE",
    "FLAG_REPEATED",
    "FLAG_SUBHEADING",
    "INDEX_VERSION",
    "KIND_SHEET_TEXT",
    "KIND_TITLE",
    "LEVEL_NAME_UNRESOLVED",
    "SOURCE_KINDS",
    "SOURCE_LOOSE",
    "SOURCE_NOTE",
    "SOURCE_TABLE",
    "SOURCE_TITLE",
    "SPECIFIC_NAME_CHARS",
    "TARGET_AMBIGUOUS",
    "TARGET_IN_SET",
    "TARGET_NEEDS_CONTEXT",
    "TARGET_NOT_IN_SET",
    "TARGET_SAME_SHEET",
    "TARGET_STATUSES",
    "TARGET_UNKNOWN",
    "TARGET_UNRESOLVED",
    "TIERS",
    "TIER_PROJECT",
    "TIER_SHEET",
    "TIER_VIEW",
    "TITLE_LEVEL_UNRESOLVED",
    "HeaderRef",
    "Pointer",
    "ProjectEvidence",
    "RoomLabel",
    "SheetEntry",
    "Statement",
    "TableContext",
    "TargetMatch",
    "ViewEntry",
    "build_project_evidence",
    "evidence_cache_key",
    "evidence_from_sheets",
    "evidence_input_key",
    "layout_inputs",
]
