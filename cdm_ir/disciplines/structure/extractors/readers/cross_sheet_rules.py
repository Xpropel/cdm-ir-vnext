"""Cross-sheet rules (design 2.5 R1–R4, 4.1–4.4): code decides which statements of the evidence
index can fill a gap of :mod:`.gaps`, and whether they may be used.

Pure, read-only, deterministic: the functions take gaps and an evidence index and return new
records. Nothing is written, no model is asked, Ground is never touched.

**The evidence index** is X2's (``readers/evidence_index.py``, design 5.2). Everything this module
reads from it is declared in the protocol section below and read only through the adapters there
(``_statements``, ``_said``, ``_pointers``, ``_target``, ``_room_labels``, ``_skeleton``); the
rules see normalized records (:class:`Said`) only.

**Checks** (4.1–4.3) are three-valued per statement and subject: ``holds``, ``fails``,
``undecidable``; an item the statement does not state is not checked.

- member type: a member word equal to one of the subject's words holds; member words all of
  other registered types fail (``scope_member_mismatch``); anything else is undecidable. A
  statement without member words holds when it says 本工程/本项目 outside a detail view, or when it
  is a sheet note on a drawing the subject is drawn on, else undecidable. 均/所有/全部/一律
  distribute over what the sentence names; they are not project-wide.
- part: one part noun (room, mark) equal to one of the subject's holds, otherwise undecidable (never
  fails). Parts a statement only takes from its view title or heading do not narrow 本工程/本项目
  of its own text outside a detail view (04/33 "本工程…抗渗等级为P8" under the sheet title 地下室…).
- restriction (仅用于…): an object among the subject's words holds; another object makes the
  statement ``restricted_elsewhere``: it does not apply, but if the value it restricts is what an
  applying statement gives, the two conflict (BPB01: P8 仅用于电梯基坑 against 本工程 P8).
- level (4.3): interval against interval, split where a bound falls inside the subject; a single
  level exactly on a bound follows the written ``含``/``不含`` and is undecidable when the text says
  neither. A lower bound named 基础顶面 holds for superstructure members (they stand on it); names
  otherwise compare verbatim only; a name R3 resolves to one project-wide number is used with its
  source (``level_basis``).
- axis: the subject's axis extent inside the statement's range holds, disjoint fails, else
  undecidable. Positions are the frame's axis coordinates; a subject without a known extent or
  frame, or a statement of another frame, is undecidable.
- qualifier other than ``eq`` (不小于, 约…), a value that is a range or one of several unsplit values
  of one statement, a thickness in a unit other than mm, a level that is not structural: never a
  value (``qualifier_not_accepted``, ``value_ambiguous_in_evidence``, ``unit_not_accepted``,
  ``value_kind_mismatch``).

**Outcome** (4.4): statements that apply and agree resolve the gap (``corroborated`` when two
drawings say it); applying statements that disagree, after a default (未注明…) yields to a specific
one, are kept as a conflict and no value is picked. Undecidable statements tied to the subject (a
member word or its member type, the subject's part, room or mark, a drawing the subject is on, a
project note naming a part, a project clause or table cell naming neither member nor part with a
usable value) are listed as related. One that does not allow the value (another single value; a
limit, range end or approximate value it does not meet; a unit that cannot be compared) blocks it:
candidates (``same_member_type_other_value_undecidable``, ``same_member_other_value_undecidable``,
``linked_other_value_undecidable``). So does an applying statement the value does not meet
(``applying_limit_not_met``, ``applying_unit_not_comparable``). Several values of one sentence never
block (``related_value_differs`` only). The one exemption is a bare value in a title's context (no
member word, no part, room or mark of its own): one in a view of another part (06/33 "C15" in
集水坑大样) or a loose text in a plan of the subject (05/33 "C15混凝土"); a different value is
flagged ``label_value_differs``. Nothing applying but complementary level rows that give the same
value for every possible level resolve by cases (``level_cases_agree``), through the same block;
otherwise candidates, or ``not_stated`` when nothing was found. An architectural level never becomes
a structural one.
"""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from .gaps import (
    APPLICABILITY_UNKNOWN,
    APPLIES,
    CHECK_FAILS,
    CHECK_HOLDS,
    CHECK_UNDECIDABLE,
    CUSHION_WORDS,
    DEFERRED_KINDS,
    FIELD_CONCRETE,
    FIELD_CUSHION_GRADE,
    FIELD_CUSHION_THICKNESS,
    FIELD_IMPERMEABILITY,
    FIELD_LEVEL_LOWER,
    FIELD_LEVEL_UPPER,
    FIELD_REFERENCE,
    FIELD_THICKNESS,
    FIELD_TOP_ELEVATION,
    GAP_NAME_UNRESOLVED,
    GAP_REFERENCE_EXPLICIT,
    GAP_SCOPE_UNLOCATED,
    GAP_VALUE_ABSENT,
    GAP_VALUE_CONFLICT,
    GAP_VALUE_CROSS_CHECK,
    GAP_VALUE_KIND_MISMATCH,
    MEMBER_COLUMN,
    MEMBER_CUSHION,
    MEMBER_FOUNDATION,
    MEMBER_SLAB,
    MODEL_ONLY_KINDS,
    NO_LOOKUP_KINDS,
    REASON_AMBIGUOUS,
    REASON_KIND_MISMATCH,
    REASON_LEVEL_MISMATCH,
    REASON_MEMBER_MISMATCH,
    REASON_QUALIFIER,
    RESTRICTED_ELSEWHERE,
    ROLE_CONFLICTING,
    ROLE_OVERRIDDEN_DEFAULT,
    ROLE_RELATED,
    ROLE_SOURCE,
    ROUTE_EXTERNAL,
    ROUTE_IN_SET,
    STATUS_CANDIDATES,
    STATUS_CONFLICT,
    STATUS_NOT_IN_SET,
    STATUS_NOT_STATED,
    STATUS_RESOLVED,
    STATUS_UNRESOLVED,
    Candidate,
    Check,
    CrossSheetValue,
    EvidenceRef,
    External,
    Gap,
    GapNeed,
    LevelBasis,
    NeedEnd,
    Note,
    Resolution,
    Segment,
    StatementUse,
    Target,
    Where,
    gap_sort_key,
    statement_gap,
)
from .levels import LEVEL_NAME_SUFFIXES, level_name_key

# =========================================================================== the evidence index (X2)
#
# The shapes of ``readers/evidence_index.py`` / ``readers/statement_scope.py`` (design 5.2), read
# through the adapters at the end of this section only. Optional, each read in one adapter:
# ``Statement.pointers`` (else the 5.2 ``pointer``), ``Statement.all_handles`` (own handles plus
# the header cells a table cell is read under; else ``handles``), ``Statement.flags``
# (``multi_value``; ``table_header`` is refused should an index ever emit header cells),
# ``Statement.view_kind`` (else from ``view_type``: ``detail``, ``…plan``), ``ParsedValue.unit`` /
# ``nature``, ``StatementScope.part_sources`` / ``frame_id``, ``Pointer.status`` / ``drawing_ids`` /
# ``formal_numbers`` (the index's own resolution; else ``targets(name)``, with ``from_drawing`` /
# ``from_view`` when it takes them), ``TargetMatch.status`` (else, or when it is ``unknown``,
# derived from the pointer's ``kind``), ``room_labels(name)`` (an index without it makes
# R4.room_extent answer ``unresolved``).


class ParsedValueLike(Protocol):
    quantity: str            # canonical property name (material.concrete.grade …)
    text: str                # verbatim, e.g. "C40"
    number: float | None
    handle: str              # entity holding the value
    range_role: str | None   # low | high for the ends of a written range
    qualifier: str           # eq | ge | le | gt | lt | approx
    members: tuple[str, ...]  # member words the value is said of
    # optional: unit (mm, m …), nature (levels: structural | architectural | architectural_slope | bottom …)


class LevelBoundLike(Protocol):
    written: str
    value_m: float | None
    name: str | None
    inclusive: bool | None   # True 含, False 不含, None not written


class LevelScopeLike(Protocol):
    kind: str                # range | below | above | at
    lower: LevelBoundLike | None
    upper: LevelBoundLike | None
    text: str


class AxisScopeLike(Protocol):
    kind: str                # range | list | single
    labels: tuple[str, ...]
    orientation: str | None  # x | y | mixed | None


class RestrictionLike(Protocol):
    marker: str              # 仅用于 …
    target: str              # verbatim object
    parts: tuple[str, ...]   # registered parts of the object; empty: unregistered object


class StatementScopeLike(Protocol):
    members: tuple[str, ...]
    level: LevelScopeLike | None
    axes: tuple[AxisScopeLike, ...]
    parts: tuple[str, ...]
    rooms: tuple[str, ...]
    marks: tuple[str, ...]
    default_marker: str | None
    restriction: RestrictionLike | None
    universal: str | None    # the universal word, None when not universal
    undetermined: tuple[str, ...]   # level_phrase_unparsed, level_name_unresolved:<name>, title_level_unresolved:<name>, …
    # optional: part_sources: tuple[tuple[str, str], ...]  (part, text | row_header | view_title | restriction)
    # optional: frame_id: str | None  (None: general notes, every frame)


class PointerLike(Protocol):
    word: str                # 详见 … ; 为准 for 以…为准
    target: str              # verbatim target name
    kind: str                # classify_target list kind
    # optional: status, drawing_ids, formal_numbers (as TargetMatchLike)


class StatementLike(Protocol):
    statement_id: str
    drawing_id: str
    formal_number: str
    view_key: str | None
    view_type: str | None
    source_kind: str         # note_clause | view_title | table_cell | loose_text
    tier: str                # project | sheet | view
    text: str
    handles: tuple[str, ...]
    topics: frozenset[str]
    values: tuple[ParsedValueLike, ...]
    scope: StatementScopeLike
    # pointers: tuple[PointerLike, ...] (or the 5.2 ``pointer``); optional all_handles, flags, view_kind


class TargetMatchLike(Protocol):
    status: str              # in_set | same_sheet | not_in_set | ambiguous | unresolved | needs_context | unknown
    kind: str                # classify_target list kind (not_in_set: other_discipline, atlas, missing_document …)
    drawing_ids: tuple[str, ...]      # in_set
    formal_numbers: tuple[str, ...]


class RoomLabelLike(Protocol):
    drawing_id: str
    formal_number: str
    view_key: str | None
    handles: tuple[str, ...]
    text: str


class EvidenceIndex(Protocol):
    skeleton: Any            # readers.skeleton.ProjectSkeleton: levels_named, levels, registration, schedules, frame

    def statements(self, *, topic: str | None = None, drawing_id: str | None = None) -> Sequence[StatementLike]: ...

    def targets(self, name: str) -> TargetMatchLike: ...   # optional keywords: from_drawing, from_view

    def room_labels(self, name: str) -> Sequence[RoomLabelLike] | None: ...   # optional; None: rooms not known


TOPIC_REFERENCE = "reference"
TOPIC_CUSHION = "cushion"
QUANTITY_LEVEL = "level"
PRECEDENCE_WORD = "为准"
IN_SET_TARGET_KINDS = frozenset({"general_notes", "column_schedule", "column_plan", "same_level_slab_plan"})
CONTEXT_TARGET_KINDS = frozenset({"same_sheet", "plan_view"})
EXTERNAL_TARGET_KINDS = frozenset({"atlas", "standard", "other_discipline", "external_document"})
MISSING_TARGET_KIND = "missing_document"
UNKNOWN_TARGET = "unknown"
"""Status and kind of a name the index's target lists do not know; the pointer's own kind then routes it."""
TITLE_PART_SOURCES = frozenset({"view_title", "heading", "title"})
"""Part sources that are the sheet's or view's context rather than the statement's own words."""
PROJECT_WIDE_WORDS = frozenset({"本工程", "本项目"})
"""Universal words that speak of the whole project; 均/所有/全部/一律 distribute over what the sentence names."""
DETAIL_VIEW = "detail"
PLAN_VIEW = "plan"
LOOSE_TEXT = "loose_text"
PROJECT_CLAUSE_SOURCES = frozenset({"note_clause", "table_cell"})
ACCEPTED_UNITS: Mapping[str, frozenset[str]] = {FIELD_THICKNESS: frozenset({"", "mm", "毫米"})}
"""Units a value of the quantity may be adopted in (a thickness in metres is no millimetre value)."""
STRUCTURAL = "structural"
_GENERIC_TOPICS = frozenset({TOPIC_REFERENCE, QUANTITY_LEVEL, "default_rule", "restriction"})


@dataclass(frozen=True)
class Bound:
    """One end of a statement's level scope, normalized."""

    written: str
    name: str | None
    value_m: float | None
    inclusive: bool | None

    @property
    def key(self) -> str:
        return level_name_key(self.name) if self.name else ""

    @property
    def floor(self) -> bool:
        return self.value_m is None and self.key in FLOOR_NAME_KEYS


@dataclass(frozen=True)
class AxisSpan:
    kind: str
    labels: tuple[str, ...]
    orientation: str | None


@dataclass(frozen=True)
class Said:
    """One value of one index statement with the scope it is said under. ``statement_id`` None
    marks a text only the sheet's reader cited (no index statement has its handles). ``handles``:
    what a citation names (with a table cell's header cells); ``own_handles``: the statement's text.
    ``title_parts_only``: every part noun comes from a view title or heading, none (nor a room or a
    mark) from the text. ``project_wide``: 本工程/本项目 outside a detail view."""

    statement_id: str | None
    drawing_id: str
    formal_number: str
    view_key: str | None
    view_type: str | None
    source_kind: str
    tier: str
    text: str
    handles: tuple[str, ...]
    own_handles: tuple[str, ...]
    quantity: str
    value: str
    number: float | None
    value_handle: str | None
    qualifier: str
    members: tuple[str, ...]
    parts: tuple[str, ...]
    lower: Bound | None
    upper: Bound | None
    level_text: str
    axes: tuple[AxisSpan, ...]
    project_wide: bool
    default: bool
    restriction: tuple[str, ...] | None
    restriction_text: str
    flags: tuple[str, ...] = ()
    title_parts_only: bool = False
    view_kind: str | None = None
    unit: str | None = None
    nature: str | None = None
    range_role: str | None = None
    frame_id: str | None = None

    @property
    def value_key(self) -> tuple[str, Any]:
        if self.number is not None:
            return (self.quantity, round(self.number, 3))
        return (self.quantity, re.sub(r"\s+", "", self.value).upper())


def _statements(index: EvidenceIndex, *, topic: str | None = None, drawing_id: str | None = None) -> tuple[StatementLike, ...]:
    found = index.statements(topic=topic, drawing_id=drawing_id)
    return tuple(sorted(found, key=lambda statement: (statement.formal_number, statement.statement_id)))


def _skeleton(index: EvidenceIndex) -> Any:
    return getattr(index, "skeleton", None)


def _pointers(statement: StatementLike) -> tuple[PointerLike, ...]:
    many = getattr(statement, "pointers", None)
    if many is not None:
        return tuple(many)
    one = getattr(statement, "pointer", None)
    return (one,) if one is not None else ()


def _flags(statement: StatementLike) -> tuple[str, ...]:
    return tuple(getattr(statement, "flags", ()) or ())


def _cited_handles(statement: StatementLike) -> tuple[str, ...]:
    return tuple(getattr(statement, "all_handles", None) or statement.handles)


def _title_parts_only(scope: StatementScopeLike) -> bool:
    """Every part noun is recorded as taken from a title or heading (a part without a recorded
    source is the statement's own), and there is no room or mark."""

    if not scope.parts or scope.rooms or scope.marks:
        return False
    sources = tuple(getattr(scope, "part_sources", ()) or ())
    titled = {part for part, source in sources if source in TITLE_PART_SOURCES}
    own = {part for part, source in sources if source not in TITLE_PART_SOURCES}
    return all(part in titled and part not in own for part in scope.parts)


def _view_kind(statement: StatementLike) -> str | None:
    kind = getattr(statement, "view_kind", None)
    if kind:
        return kind
    view_type = statement.view_type or ""
    if view_type == DETAIL_VIEW:
        return DETAIL_VIEW
    return PLAN_VIEW if view_type.endswith(PLAN_VIEW) else None


def _said(statement: StatementLike, quantities: Sequence[str]) -> tuple[Said, ...]:
    """The statement's values of these quantities, each with the statement's scope."""

    scope = statement.scope
    view_kind = _view_kind(statement)
    project_wide = (scope.universal or "") in PROJECT_WIDE_WORDS and view_kind != DETAIL_VIEW
    values = [value for value in statement.values if value.quantity in quantities]
    flags = list(_flags(statement))
    level = scope.level
    lower = _bound(level.lower) if level is not None else None
    upper = _bound(level.upper) if level is not None else None
    if level is not None and level.kind == "at" and lower is not None:
        lower = upper = replace(lower, inclusive=True)
    for item in scope.undetermined:
        flags.append(f"scope_undetermined:{item}")
    restriction = scope.restriction
    parts = tuple(dict.fromkeys((*scope.parts, *scope.rooms, *scope.marks)))
    title_parts_only = _title_parts_only(scope)
    axes = tuple(AxisSpan(axis.kind, tuple(axis.labels), axis.orientation) for axis in scope.axes)
    by_quantity: dict[str, list[ParsedValueLike]] = {}
    for value in values:
        by_quantity.setdefault(value.quantity, []).append(value)
    found: list[Said] = []
    for value in values:
        own = list(flags)
        siblings = by_quantity[value.quantity]
        if value.range_role is not None:
            own.append("range_value")
        elif len([item for item in siblings if tuple(item.members) == tuple(value.members)]) > 1:
            own.append("multi_value")
        found.append(Said(
            statement_id=statement.statement_id, drawing_id=statement.drawing_id, formal_number=statement.formal_number,
            view_key=statement.view_key, view_type=statement.view_type, source_kind=statement.source_kind,
            tier=statement.tier, text=statement.text, handles=_cited_handles(statement),
            own_handles=tuple(statement.handles), quantity=value.quantity,
            value=value.text, number=value.number, value_handle=value.handle, qualifier=value.qualifier or "eq",
            members=tuple(value.members) or tuple(scope.members), parts=parts, lower=lower, upper=upper,
            level_text=level.text if level is not None else "", axes=axes, project_wide=project_wide,
            default=bool(scope.default_marker), restriction=tuple(restriction.parts) if restriction is not None else None,
            restriction_text=restriction.target if restriction is not None else "", flags=tuple(dict.fromkeys(own)),
            title_parts_only=title_parts_only, view_kind=view_kind, unit=getattr(value, "unit", None),
            nature=getattr(value, "nature", None), range_role=value.range_role, frame_id=getattr(scope, "frame_id", None),
        ))
    return tuple(found)


def _bound(bound: LevelBoundLike | None) -> Bound | None:
    if bound is None:
        return None
    return Bound(bound.written, bound.name, bound.value_m, bound.inclusive)


@dataclass(frozen=True)
class _TargetMatch:
    """A target match in this module's terms: ``in_set`` (``drawings``), ``context`` (the same
    sheet), ``external``, ``missing`` (a named document the set does not have), ``ambiguous``,
    ``unresolved``, ``unknown``."""

    status: str
    kind: str
    drawings: tuple[tuple[str, str], ...]


_X2_STATUS = {"in_set": "in_set", "same_sheet": "context", "ambiguous": "ambiguous", "unresolved": "unresolved",
              "needs_context": "unresolved", "unknown": "unknown", "context": "context", "external": "external",
              "missing": "missing"}


def _match(found: Any, kind: str | None = None) -> _TargetMatch:
    status = getattr(found, "status", None)
    found_kind = getattr(found, "kind", None)
    match_kind = (found_kind if found_kind not in (None, "", UNKNOWN_TARGET) else None) or kind or ""
    if status == "not_in_set":
        status = "missing" if match_kind == MISSING_TARGET_KIND else "external"
    elif status is not None and status != UNKNOWN_TARGET:
        status = _X2_STATUS.get(status, UNKNOWN_TARGET)
    elif status == UNKNOWN_TARGET and getattr(found, "reason", None):
        status = UNKNOWN_TARGET
    elif match_kind in IN_SET_TARGET_KINDS:
        status = "in_set"
    elif match_kind in CONTEXT_TARGET_KINDS:
        status = "context"
    elif match_kind in EXTERNAL_TARGET_KINDS:
        status = "external"
    elif match_kind == MISSING_TARGET_KIND:
        status = "missing"
    else:
        status = UNKNOWN_TARGET
    drawing_ids = tuple(getattr(found, "drawing_ids", ()) or ())
    numbers = tuple(getattr(found, "formal_numbers", ()) or ())
    drawings = tuple(zip(drawing_ids, numbers)) if len(drawing_ids) == len(numbers) else ()
    if status == "in_set" and not drawings:
        status = "unresolved"
    return _TargetMatch(status, match_kind, tuple((str(a), str(b)) for a, b in drawings))


def _target(index: EvidenceIndex, name: str, kind: str | None = None, *, drawing_id: str | None = None,
            view_key: str | None = None) -> _TargetMatch:
    """The target lists by name, from the pointing sheet and view when the index takes them (a name
    written on that sheet is the sheet's own: ``same_sheet``)."""

    method = index.targets
    extra: dict[str, str] = {}
    if drawing_id is not None and _takes(method, "from_drawing"):
        extra["from_drawing"] = drawing_id
        if view_key is not None and _takes(method, "from_view"):
            extra["from_view"] = view_key
    return _match(method(name, **extra), kind)


def _takes(method: Callable[..., Any], keyword: str) -> bool:
    try:
        return keyword in inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False


def _pointer_match(index: EvidenceIndex, pointer: PointerLike, statement: StatementLike | None = None) -> _TargetMatch:
    """The pointer's own resolution when the index made one (from the statement's sheet and view),
    else the target lists by name."""

    if getattr(pointer, "status", None) is not None:
        return _match(pointer)
    if statement is None:
        return _target(index, pointer.target, pointer.kind)
    return _target(index, pointer.target, pointer.kind, drawing_id=statement.drawing_id, view_key=statement.view_key)


def _room_labels(index: EvidenceIndex, name: str) -> tuple[RoomLabelLike, ...] | None:
    method = getattr(index, "room_labels", None)
    found = method(name) if method is not None else None
    if found is None:
        return None
    return tuple(sorted(found, key=lambda hit: (hit.formal_number, hit.view_key or "", tuple(hit.handles))))


# =========================================================================== registered words

MEMBER_TYPES: Mapping[str, str] = {
    "柱": "column", "框架柱": "column", "梁上柱": "column", "平台柱": "column", "小柱": "column",
    "构造柱": "constructional_column",
    "墙": "wall", "墙体": "wall", "外墙": "wall", "内墙": "wall", "混凝土墙": "wall", "池壁": "wall", "水池壁": "wall",
    "剪力墙": "shear_wall",
    "填充墙": "infill_wall", "砌体填充墙": "infill_wall", "隔墙": "infill_wall", "内隔墙": "infill_wall",
    "女儿墙": "parapet",
    "梁": "beam", "框架梁": "beam", "次梁": "beam", "主梁": "beam", "非框架梁": "beam", "悬挑梁": "beam", "平台梁": "beam",
    "连梁": "coupling_beam", "暗梁": "concealed_beam", "基础梁": "foundation_beam", "圈梁": "ring_beam",
    "过梁": "lintel", "窗台梁": "sill_beam", "系梁": "tie_beam", "水平系梁": "tie_beam", "梯梁": "stair_beam",
    "吊车梁": "crane_beam",
    "板": "slab", "楼板": "slab", "现浇板": "slab", "屋面板": "slab", "顶板": "slab", "挑板": "slab",
    "斜板": "stair_slab", "梯板": "stair_slab",
    "底板": "base_slab", "筏板": "raft_slab", "窗台板带": "sill_band",
    "基础": "foundation", "独立基础": "foundation", "独基": "foundation", "柱基": "foundation",
    "承台": "pile_cap", "桩": "pile",
    "垫层": "cushion",
    "梯段": "stair",
    "牛腿": "corbel",
}
"""Member word → member type, equal to X2's ``statement_scope.MEMBER_TYPES`` (a test keeps them
equal): the words a statement's members are read with are the words ``fails`` is decided on. A
word missing here is undecidable, never a mismatch."""

SUPERSTRUCTURE_TYPES = frozenset({"column", "slab", "beam", "wall", "shear_wall"})
FLOOR_NAMES = ("基础顶面",)
FLOOR_NAME_KEYS = frozenset(level_name_key(name) for name in FLOOR_NAMES)
TOL_M = 0.0005
THIN_SEGMENT_M = 0.5

CHECK_MEMBER = "member_type"
CHECK_PART = "part"
CHECK_RESTRICTION = "restriction"
CHECK_AXIS = "axis_within"
CHECK_LEVEL = "level_within"
CHECK_READABLE = "scope_readable"
CHECK_QUALIFIER = "qualifier"
CHECK_VALUE_FORM = "value_form"
CHECK_HEADER = "not_table_header"
_SCOPE_CHECKS = frozenset({CHECK_MEMBER, CHECK_PART, CHECK_AXIS, CHECK_LEVEL, CHECK_READABLE})
_SPLIT = "split"

# =========================================================================== subject


@dataclass(frozen=True)
class _Subject:
    need: GapNeed
    designators: frozenset[str]
    types: frozenset[str]
    superstructure: bool
    drawings: frozenset[str]
    views: frozenset[tuple[str, str]]
    frame_id: str | None


def _subject(gap: Gap, index: EvidenceIndex | None) -> _Subject:
    need = gap.need
    words = (*need.member_words, *need.part_words)
    types = {MEMBER_TYPES[word] for word in words if word in MEMBER_TYPES}
    if need.member_type:
        types.add(need.member_type)
    views = {(ref.drawing_id, ref.view_key) for ref in gap.subject.refs if ref.view_key}
    if gap.subject.view_key:
        views.add((gap.subject.drawing_id, gap.subject.view_key))
    return _Subject(
        need=need, designators=frozenset(words), types=frozenset(types),
        superstructure=bool(types) and types <= SUPERSTRUCTURE_TYPES,
        drawings=frozenset(need.drawings or (gap.subject.drawing_id,)), views=frozenset(views),
        frame_id=_frame_of(gap, index),
    )


def _frame_of(gap: Gap, index: EvidenceIndex | None) -> str | None:
    skeleton = _skeleton(index) if index is not None else None
    if skeleton is None or not gap.subject.view_key:
        return None
    if gap.subject.kind == "column_schedule_row":
        for item in skeleton.schedules:
            if item.drawing_id == gap.subject.drawing_id and item.view_key == gap.subject.view_key:
                return item.frame_id
        return None
    try:
        return skeleton.registration(gap.subject.drawing_id, gap.subject.view_key).frame_id
    except KeyError:
        return None


# =========================================================================== level arithmetic


@dataclass(frozen=True)
class _End:
    name: str | None
    value: float | None
    raw: str
    basis: LevelBasis | None = None

    @property
    def key(self) -> str:
        return level_name_key(self.name) if self.name else ""

    @property
    def floor(self) -> bool:
        return self.value is None and self.key in FLOOR_NAME_KEYS

    def as_need(self) -> NeedEnd:
        return NeedEnd(self.name, self.value, self.raw)


@dataclass(frozen=True)
class _Item:
    lo: _End
    hi: _End
    single: bool
    raw: str
    handles: tuple[str, ...] = ()
    unknown: bool = False

    @property
    def length(self) -> float | None:
        if self.single:
            return 0.0
        if self.lo.value is None or self.hi.value is None:
            return None
        return self.hi.value - self.lo.value


_UNKNOWN_ITEM = _Item(_End(None, None, ""), _End(None, None, ""), single=False, raw="", unknown=True)


def _lower_check(item: _Item, bound: Bound | None, superstructure: bool) -> tuple[str | None, float | None]:
    if bound is None:
        return None, None
    if bound.floor:
        return (CHECK_HOLDS if superstructure else CHECK_UNDECIDABLE), None
    if bound.value_m is None:
        return (CHECK_HOLDS if bound.key and item.lo.key == bound.key else CHECK_UNDECIDABLE), None
    if item.unknown:
        return CHECK_UNDECIDABLE, None
    line = bound.value_m
    if item.single:
        level = item.lo.value
        if level is None:
            return (CHECK_HOLDS if bound.key and item.lo.key == bound.key else CHECK_UNDECIDABLE), None
        if level > line + TOL_M:
            return CHECK_HOLDS, None
        if level < line - TOL_M:
            return CHECK_FAILS, None
        return {True: CHECK_HOLDS, False: CHECK_FAILS}.get(bound.inclusive, CHECK_UNDECIDABLE), None
    low, high = item.lo.value, item.hi.value
    if low is not None and low >= line - TOL_M:
        return CHECK_HOLDS, None
    if high is not None and high <= line + TOL_M:
        return CHECK_FAILS, None
    if low is not None and high is not None:
        return _SPLIT, line
    return CHECK_UNDECIDABLE, None


def _upper_check(item: _Item, bound: Bound | None) -> tuple[str | None, float | None]:
    if bound is None:
        return None, None
    if bound.value_m is None:
        return (CHECK_HOLDS if bound.key and item.hi.key == bound.key else CHECK_UNDECIDABLE), None
    if item.unknown:
        return CHECK_UNDECIDABLE, None
    line = bound.value_m
    if item.single:
        level = item.hi.value
        if level is None:
            return (CHECK_HOLDS if bound.key and item.hi.key == bound.key else CHECK_UNDECIDABLE), None
        if level < line - TOL_M:
            return CHECK_HOLDS, None
        if level > line + TOL_M:
            return CHECK_FAILS, None
        return {True: CHECK_HOLDS, False: CHECK_FAILS}.get(bound.inclusive, CHECK_UNDECIDABLE), None
    low, high = item.lo.value, item.hi.value
    if high is not None and high <= line + TOL_M:
        return CHECK_HOLDS, None
    if low is not None and low >= line - TOL_M:
        return CHECK_FAILS, None
    if low is not None and high is not None:
        return _SPLIT, line
    return CHECK_UNDECIDABLE, None


def _level_unreadable(flag: str) -> bool:
    """A level phrase the index could not read. ``level_name_unresolved:<name>`` is not: the bound
    is there with its name, and the checks below compare names (or apply the floor rule)."""

    return flag.startswith("scope_undetermined:level") and not flag.startswith("scope_undetermined:level_name_unresolved")


def _level_check(said: Said, item: _Item, subject: _Subject) -> tuple[Check | None, tuple[float, ...]]:
    unreadable = next((flag for flag in said.flags if _level_unreadable(flag)), None)
    if unreadable is not None:
        return Check(CHECK_LEVEL, CHECK_UNDECIDABLE, unreadable.split(":", 1)[1]), ()
    if said.lower is None and said.upper is None:
        return None, ()
    low, split_low = _lower_check(item, said.lower, subject.superstructure)
    high, split_high = _upper_check(item, said.upper)
    detail = f"{said.level_text} ⟷ {item.raw or 'unknown'}"
    outcomes = [outcome for outcome in (low, high) if outcome is not None]
    if CHECK_FAILS in outcomes:
        return Check(CHECK_LEVEL, CHECK_FAILS, REASON_LEVEL_MISMATCH, detail), ()
    splits = tuple(sorted({value for value in (split_low, split_high) if value is not None}))
    if splits:
        return Check(CHECK_LEVEL, CHECK_UNDECIDABLE, "straddles_bound", detail), splits
    if CHECK_UNDECIDABLE in outcomes:
        reason = "floor_rule_not_applicable" if said.lower is not None and said.lower.floor and not subject.superstructure else "level_undecidable"
        return Check(CHECK_LEVEL, CHECK_UNDECIDABLE, reason, detail), ()
    floor = said.lower is not None and said.lower.floor
    return Check(CHECK_LEVEL, CHECK_HOLDS, "floor_rule" if floor else "", detail), ()


def _split_item(item: _Item, points: Sequence[float]) -> tuple[_Item, ...]:
    if item.unknown or item.single or item.lo.value is None or item.hi.value is None:
        return (item,)
    inside = sorted({p for p in points if item.lo.value + TOL_M < p < item.hi.value - TOL_M})
    if not inside:
        return (item,)
    ends = [item.lo, *(_End(None, p, f"{p:.3f}") for p in inside), item.hi]
    return tuple(
        _Item(ends[i], ends[i + 1], single=False, raw=f"{_end_text(ends[i])}~{_end_text(ends[i + 1])}", handles=item.handles)
        for i in range(len(ends) - 1)
    )


def _end_text(end: _End) -> str:
    if end.value is not None:
        return f"{end.value:.3f}"
    return end.name or "?"


# =========================================================================== checks


def _member_check(said: Said, subject: _Subject) -> Check:
    words = said.members
    if not words:
        if said.project_wide:
            return Check(CHECK_MEMBER, CHECK_HOLDS, "universal")
        if _subject_sheet_note(said, subject) and not said.parts:
            return Check(CHECK_MEMBER, CHECK_HOLDS, "sheet_note_on_subject_drawing")
        return Check(CHECK_MEMBER, CHECK_UNDECIDABLE, "no_member_words")
    hit = [word for word in words if word in subject.designators]
    if hit:
        return Check(CHECK_MEMBER, CHECK_HOLDS, "", "、".join(hit))
    types = [MEMBER_TYPES.get(word) for word in words]
    if subject.types and all(kind is not None and kind not in subject.types for kind in types):
        return Check(CHECK_MEMBER, CHECK_FAILS, REASON_MEMBER_MISMATCH, "、".join(words))
    same = any(kind in subject.types for kind in types if kind is not None)
    return Check(CHECK_MEMBER, CHECK_UNDECIDABLE, "member_word_not_identical" if same else "member_word_unregistered",
                 "、".join(words))


def _subject_sheet_note(said: Said, subject: _Subject) -> bool:
    if said.drawing_id not in subject.drawings:
        return False
    if said.tier == "sheet":
        return True
    return said.tier == "view" and said.view_type != "detail" and (said.drawing_id, said.view_key) in subject.views


def _part_check(said: Said, subject: _Subject) -> Check | None:
    if not said.parts:
        return None
    hit = [part for part in said.parts if part in subject.designators]
    if hit:
        return Check(CHECK_PART, CHECK_HOLDS, "", "、".join(hit))
    if said.project_wide and said.title_parts_only:
        return Check(CHECK_PART, CHECK_HOLDS, "universal_word_over_title_part", "、".join(said.parts))
    return Check(CHECK_PART, CHECK_UNDECIDABLE, "part_not_identical", "、".join(said.parts))


def _restriction_check(said: Said, subject: _Subject) -> Check | None:
    if said.restriction is None:
        return None
    if not said.restriction:
        return Check(CHECK_RESTRICTION, CHECK_UNDECIDABLE, "restriction_target_unregistered", said.restriction_text)
    hit = [part for part in said.restriction if part in subject.designators]
    if hit:
        return Check(CHECK_RESTRICTION, CHECK_HOLDS, "", "、".join(hit))
    return Check(CHECK_RESTRICTION, CHECK_FAILS, RESTRICTED_ELSEWHERE, said.restriction_text)


def _axis_check(said: Said, subject: _Subject, skeleton: Any) -> Check | None:
    if not said.axes:
        return None
    text = _axes_text(said.axes)
    if not subject.need.axes:
        return Check(CHECK_AXIS, CHECK_UNDECIDABLE, "subject_axes_unknown", text)
    if said.frame_id and subject.frame_id and said.frame_id != subject.frame_id:
        return Check(CHECK_AXIS, CHECK_UNDECIDABLE, "axis_frame_differs", text)
    frame = skeleton.frame(subject.frame_id) if skeleton is not None and subject.frame_id else None
    if frame is None:
        return Check(CHECK_AXIS, CHECK_UNDECIDABLE, "axis_frame_unknown", text)
    extent = dict(subject.need.axes)
    outcomes = []
    for axis in said.axes:
        span = extent.get(axis.orientation or "")
        if span is None:
            outcomes.append(CHECK_UNDECIDABLE)
            continue
        low, high = sorted((_axis_position(span[0], axis.orientation, frame), _axis_position(span[1], axis.orientation, frame)),
                           key=lambda v: (v is None, v))
        positions = [_axis_position(label, axis.orientation, frame) for label in axis.labels]
        if low is None or high is None or any(p is None for p in positions):
            outcomes.append(CHECK_UNDECIDABLE)
            continue
        if axis.kind == "range" and len(positions) == 2:
            a, b = sorted(positions)
            if a - TOL_M <= low and high <= b + TOL_M:
                outcomes.append(CHECK_HOLDS)
            elif high <= a + TOL_M or low >= b - TOL_M:
                outcomes.append(CHECK_FAILS)
            else:
                outcomes.append(CHECK_UNDECIDABLE)
        elif all(p < low - TOL_M or p > high + TOL_M for p in positions):
            outcomes.append(CHECK_FAILS)
        else:
            outcomes.append(CHECK_UNDECIDABLE)
    if CHECK_FAILS in outcomes:
        return Check(CHECK_AXIS, CHECK_FAILS, "scope_axis_mismatch", text)
    if CHECK_UNDECIDABLE in outcomes:
        return Check(CHECK_AXIS, CHECK_UNDECIDABLE, "axis_undecidable", text)
    return Check(CHECK_AXIS, CHECK_HOLDS, "", text)


def _axes_text(axes: Sequence[AxisSpan]) -> str:
    return ";".join("-".join(axis.labels) for axis in axes)


def _axis_position(label: str, orientation: str | None, frame: Any) -> float | None:
    if orientation not in ("x", "y"):
        return None
    coord = frame.coord(label, orientation)
    return float(coord) if coord is not None else None


# =========================================================================== evaluation


@dataclass(frozen=True)
class _Eval:
    said: Said
    checks: tuple[Check, ...]
    status: str            # applies | fails | restricted | unknown | excluded
    adoptable: bool
    splits: tuple[float, ...] = ()

    @property
    def level_only(self) -> bool:
        undecided = [check for check in self.checks if check.name in _SCOPE_CHECKS | {CHECK_RESTRICTION}
                     and check.outcome == CHECK_UNDECIDABLE]
        return self.status == "unknown" and bool(undecided) and all(check.name == CHECK_LEVEL for check in undecided)

    @property
    def same_type(self) -> bool:
        return any(check.name == CHECK_MEMBER and check.reason == "member_word_not_identical" for check in self.checks)

    @property
    def member_holds(self) -> bool:
        return self.holds(CHECK_MEMBER)

    def holds(self, name: str) -> bool:
        return any(check.name == name and check.outcome == CHECK_HOLDS for check in self.checks)

    @property
    def reason(self) -> str:
        for name in (CHECK_MEMBER, CHECK_LEVEL, CHECK_AXIS, CHECK_PART, CHECK_RESTRICTION, CHECK_READABLE,
                     CHECK_QUALIFIER, CHECK_VALUE_FORM, CHECK_HEADER):
            for check in self.checks:
                if check.name == name and check.outcome != CHECK_HOLDS:
                    return check.reason
        return ""


def _evaluate(said: Said, subject: _Subject, item: _Item, skeleton: Any) -> _Eval:
    if "table_header" in said.flags:
        return _Eval(said, (Check(CHECK_HEADER, CHECK_FAILS, "table_header_value"),), "excluded", False)
    checks: list[Check] = [_member_check(said, subject)]
    for check in (_part_check(said, subject), _restriction_check(said, subject), _axis_check(said, subject, skeleton)):
        if check is not None:
            checks.append(check)
    level, splits = _level_check(said, item, subject)
    if level is not None:
        checks.append(level)
    for flag in said.flags:
        if flag.startswith("scope_undetermined:") and not flag.startswith((
                "scope_undetermined:level", "scope_undetermined:title_level", "scope_undetermined:restriction")):
            checks.append(Check(CHECK_READABLE, CHECK_UNDECIDABLE, flag.split(":", 1)[1]))
    adoptable = True
    if said.qualifier != "eq":
        checks.append(Check(CHECK_QUALIFIER, CHECK_FAILS, REASON_QUALIFIER, said.qualifier))
        adoptable = False
    if "multi_value" in said.flags or "range_value" in said.flags:
        checks.append(Check(CHECK_VALUE_FORM, CHECK_FAILS, REASON_AMBIGUOUS,
                            "multi_value" if "multi_value" in said.flags else "range_value"))
        adoptable = False
    if not _unit_accepted(said):
        checks.append(Check(CHECK_VALUE_FORM, CHECK_FAILS, "unit_not_accepted", said.unit or ""))
        adoptable = False
    if said.quantity == QUANTITY_LEVEL and said.nature != STRUCTURAL:
        checks.append(Check(CHECK_VALUE_FORM, CHECK_FAILS, REASON_KIND_MISMATCH, said.nature or "not_written"))
        adoptable = False
    scope = [check for check in checks if check.name in _SCOPE_CHECKS]
    restriction = next((check for check in checks if check.name == CHECK_RESTRICTION), None)
    if any(check.outcome == CHECK_FAILS for check in scope):
        status = "fails"
    elif restriction is not None and restriction.outcome == CHECK_FAILS:
        status = "restricted"
    elif any(check.outcome == CHECK_UNDECIDABLE for check in [*scope, *([restriction] if restriction else [])]):
        status = "unknown"
    else:
        status = "applies"
    return _Eval(said, tuple(checks), status, adoptable, splits)


def _unit_accepted(said: Said) -> bool:
    accepted = ACCEPTED_UNITS.get(said.quantity)
    return accepted is None or (said.unit or "").strip().lower() in accepted


@dataclass(frozen=True)
class _Outcome:
    item: _Item
    status: str            # resolved | conflict | candidates | none
    value: Said | None = None
    sources: tuple[_Eval, ...] = ()
    conflicting: tuple[_Eval, ...] = ()
    overridden: tuple[_Eval, ...] = ()
    related: tuple[_Eval, ...] = ()
    candidates: tuple[_Eval, ...] = ()
    basis: str = "level_within"
    reason: str = ""


def _decide(item: _Item, evals: Sequence[_Eval], subject: _Subject) -> _Outcome:
    applying = [e for e in evals if e.status == "applies" and e.adoptable]
    weak = [e for e in evals if e.status == "applies" and not e.adoptable]
    restricted = [e for e in evals if e.status == "restricted"]
    unknown = [e for e in evals if e.status == "unknown"]
    overridden: list[_Eval] = []
    values = {e.said.value_key for e in applying}
    if len(values) > 1:
        specific = [e for e in applying if not e.said.default]
        defaults = [e for e in applying if e.said.default]
        if specific and defaults:
            overridden, applying = defaults, specific
            values = {e.said.value_key for e in applying}
    converse = [e for e in restricted if e.adoptable and e.said.value_key in values]
    if len(values) > 1 or converse:
        return _Outcome(item, "conflict", conflicting=(*applying, *converse), overridden=tuple(overridden),
                        related=(*unknown, *weak, *(e for e in restricted if e not in converse)),
                        reason="statements_disagree" if len(values) > 1 else "restricted_value_also_stated_for_subject")
    if len(values) == 1:
        related = (*unknown, *weak, *restricted)
        blockers = _blockers(applying[0].said, unknown, weak)
        if blockers:
            return _Outcome(item, "candidates", candidates=(*applying, *blockers), related=related, reason=_block_reason(blockers))
        return _Outcome(item, "resolved", value=applying[0].said, sources=tuple(applying), overridden=tuple(overridden),
                        related=related)
    cases = _cases_agree(unknown, subject)
    if cases:
        rest = tuple(e for e in (*unknown, *weak, *restricted) if e not in cases)
        blockers = _blockers(cases[0].said, [e for e in unknown if e not in cases], weak)
        if blockers:
            return _Outcome(item, "candidates", candidates=(*cases, *blockers), related=rest, reason=_block_reason(blockers))
        return _Outcome(item, "resolved", value=cases[0].said, sources=cases, related=rest, basis="level_cases_agree")
    if unknown or weak:
        return _Outcome(item, "candidates", candidates=(*unknown, *weak), related=tuple(restricted),
                        reason=_candidate_reason(unknown, weak))
    if restricted:
        return _Outcome(item, "none", related=tuple(restricted), reason="only_restricted_elsewhere")
    return _Outcome(item, "none", reason="no_applying_statement")


def _blockers(value: Said, unknown: Sequence[_Eval], weak: Sequence[_Eval]) -> list[_Eval]:
    """What keeps one value from being adopted: a linked statement that may apply and does not
    allow it (bare title-context labels exempt), or an applying one that does not. A text only the
    sheet's reader cited is weighed by ``reader_value_differs`` instead."""

    found = [e for e in unknown if e.said.statement_id is not None and not _exempt_label(e) and not _allows(e, value)]
    found.extend(e for e in weak if e.said.statement_id is not None and not _allows(e, value))
    return found


def _block_reason(blockers: Sequence[_Eval]) -> str:
    applying = [e for e in blockers if e.status == "applies"]
    if applying:
        return "applying_limit_not_met" if all(_unit_accepted(e.said) for e in applying) else "applying_unit_not_comparable"
    if any(e.same_type for e in blockers):
        return "same_member_type_other_value_undecidable"
    if any(e.member_holds for e in blockers):
        return "same_member_other_value_undecidable"
    return "linked_other_value_undecidable"


_LIMITS: Mapping[str, Callable[[float, float], bool]] = {
    "ge": lambda value, bound: value >= bound - TOL_M,
    "gt": lambda value, bound: value > bound + TOL_M,
    "le": lambda value, bound: value <= bound + TOL_M,
    "lt": lambda value, bound: value < bound - TOL_M,
    "approx": lambda value, bound: abs(value - bound) <= TOL_M,
}
_RANGE_LIMITS = {"low": "ge", "high": "le"}


def _allows(evaluated: _Eval, value: Said) -> bool:
    """Whether a statement leaves room for the value: its own single value is the value; a limit,
    a range end or an approximate value the value meets. A unit that cannot be compared does not;
    several values of one sentence decide nothing (they are only flagged)."""

    said = evaluated.said
    if "multi_value" in said.flags:
        return True
    if not _unit_accepted(said):
        return False
    if evaluated.adoptable:
        return said.value_key == value.value_key
    limit = _LIMITS.get(said.qualifier) or _LIMITS.get(_RANGE_LIMITS.get(said.range_role or "", ""))
    if limit is None or said.number is None or value.number is None:
        return said.value_key == value.value_key
    return limit(value.number, said.number)


def _exempt_label(evaluated: _Eval) -> bool:
    """A bare value in a title's context (no member word, no part, room or mark of its own): one in
    a view titled after another part that is still weighed (a plan, a detail the subject is drawn in),
    or a loose text in a plan of the subject (05/33 "C15混凝土"), labels something drawn there. A loose
    value in a detail of the subject's part speaks of the subject; one in a detail of another part is
    not weighed at all (_other_part_detail)."""

    said = evaluated.said
    if said.members or not said.title_parts_only:
        return False
    if not evaluated.holds(CHECK_PART):
        return True
    return said.source_kind == LOOSE_TEXT and said.view_kind == PLAN_VIEW


def _linked(evaluated: _Eval, subject: _Subject) -> bool:
    """An undecidable statement is weighed only when something ties it to the subject: a member
    word or a word of its member type, its part, room or mark, a drawing the subject is on, project
    notes naming a part, or a project clause or table cell naming neither member nor part with a
    usable value. A loose value in another sheet's detail, or a project clause naming no member and
    no part with a value it cannot be (01/33 "混凝土强度等级不大于C25时…"), is not the subject's."""

    if evaluated.status != "unknown" or evaluated.member_holds or evaluated.same_type or evaluated.holds(CHECK_PART):
        return True
    said = evaluated.said
    if _other_part_detail(said, subject):
        return False
    if said.drawing_id in subject.drawings:
        return True
    if said.tier != "project":
        return False
    return bool(said.parts) or (not said.members and said.source_kind in PROJECT_CLAUSE_SOURCES and evaluated.adoptable)


def _other_part_detail(said: Said, subject: _Subject) -> bool:
    """A value naming no member in a detail the subject is not drawn in, whose title names another part
    (抗渗等级:P8 in a 电梯基坑大样 on the subject's sheet): the detail's own object's, as the sheet readers
    take it, even on a sheet the subject is on."""

    return (said.view_kind == DETAIL_VIEW and bool(said.view_key) and not said.members and said.title_parts_only
            and (said.drawing_id, said.view_key) not in subject.views)


def _member_linked(use_: StatementUse) -> bool:
    return any(check.name == CHECK_MEMBER and (check.outcome == CHECK_HOLDS or check.reason == "member_word_not_identical")
               for check in use_.checks)


def _candidate_reason(unknown: Sequence[_Eval], weak: Sequence[_Eval]) -> str:
    reasons = sorted({e.reason for e in (*unknown, *weak) if e.reason})
    return ",".join(reasons) or "undecidable"


def _cases_agree(unknown: Sequence[_Eval], subject: _Subject) -> tuple[_Eval, ...]:
    """Statements undecidable on the level alone whose level ranges together cover every level
    with one value: whatever the subject's level, one of them applies and says that value."""

    pool = [e for e in unknown if e.level_only and e.adoptable and not any(_level_unreadable(flag) for flag in e.said.flags)]
    if len(pool) < 2 or len({e.said.value_key for e in pool}) != 1:
        return ()
    spans = []
    for e in pool:
        lower, upper = e.said.lower, e.said.upper
        if lower is not None and lower.value_m is None and not (lower.floor and subject.superstructure):
            return ()
        if upper is not None and upper.value_m is None:
            return ()
        low = float("-inf") if lower is None or lower.value_m is None else lower.value_m
        high = float("inf") if upper is None else upper.value_m
        spans.append((low, True if lower is None or lower.value_m is None else lower.inclusive,
                      high, True if upper is None else upper.inclusive))
    spans.sort(key=lambda span: span[0])
    reach, reach_inclusive = float("-inf"), True
    for low, low_inclusive, high, high_inclusive in spans:
        if low > reach + TOL_M:
            return ()
        if abs(low - reach) <= TOL_M and low != float("-inf") and not (reach_inclusive is True or low_inclusive is True):
            return ()
        if high > reach + TOL_M or (abs(high - reach) <= TOL_M and high_inclusive is True):
            reach, reach_inclusive = high, high_inclusive
    return tuple(pool) if reach == float("inf") else ()


# =========================================================================== R1 / R2: values by scope


@dataclass(frozen=True)
class _Query:
    topics: tuple[str, ...]
    quantities: tuple[str, ...]
    require_members: tuple[str, ...] = ()


FIELD_QUERIES: Mapping[str, _Query] = {
    FIELD_CONCRETE: _Query((FIELD_CONCRETE,), (FIELD_CONCRETE,)),
    FIELD_IMPERMEABILITY: _Query((FIELD_IMPERMEABILITY,), (FIELD_IMPERMEABILITY,)),
    FIELD_THICKNESS: _Query((FIELD_THICKNESS,), (FIELD_THICKNESS,)),
    FIELD_CUSHION_GRADE: _Query((FIELD_CONCRETE, TOPIC_CUSHION), (FIELD_CONCRETE,), CUSHION_WORDS),
    FIELD_CUSHION_THICKNESS: _Query((FIELD_THICKNESS, TOPIC_CUSHION), (FIELD_THICKNESS,), CUSHION_WORDS),
}
"""Where a field's statements are (topics) and which of their values count (quantity; the cushion
fields take only values said of 垫层)."""


def _gather(index: EvidenceIndex, query: _Query) -> tuple[Said, ...]:
    found: dict[str, StatementLike] = {}
    for topic in query.topics:
        for statement in _statements(index, topic=topic):
            found.setdefault(statement.statement_id, statement)
    saids: list[Said] = []
    for statement in sorted(found.values(), key=lambda item: (item.formal_number, item.statement_id)):
        for said in _said(statement, query.quantities):
            if query.require_members and not set(query.require_members) & set(said.members):
                continue
            saids.append(said)
    return tuple(saids)


def _local_saids(gap: Gap, saids: Sequence[Said], quantity: str) -> tuple[Said, ...]:
    """Values the sheet's reader cited for the gap that no index statement carries."""

    covered = {handle for said in saids for handle in said.handles}
    found = []
    for item in gap.local_evidence:
        if item.value is None or not item.handles or set(item.handles) & covered:
            continue
        found.append(Said(
            statement_id=None, drawing_id=item.drawing_id, formal_number=item.formal_number, view_key=None, view_type=None,
            source_kind="reader_text", tier="sheet", text=item.text, handles=tuple(item.handles),
            own_handles=tuple(item.handles), quantity=quantity,
            value=item.value, number=None, value_handle=item.handles[0], qualifier="eq", members=(), parts=(),
            lower=None, upper=None, level_text="", axes=(), project_wide=False, default=False, restriction=None,
            restriction_text="", flags=("local_reader_text",),
        ))
    return tuple(found)


def _resolve_by_scope(gap: Gap, index: EvidenceIndex, rule_id: str) -> Resolution:
    query = FIELD_QUERIES[gap.field]
    subject = _subject(gap, index)
    skeleton = _skeleton(index)
    saids = _gather(index, query)
    local = _local_saids(gap, saids, query.quantities[0]) if gap.kind in (GAP_VALUE_CROSS_CHECK, GAP_VALUE_CONFLICT) else ()
    items, level_basis = _items(gap, index)
    outcomes: list[_Outcome] = []
    for item in items:
        points: set[float] = set()
        for said in saids:
            evaluated = _evaluate(said, subject, item, skeleton)
            if evaluated.status != "fails":
                points.update(evaluated.splits)
        for piece in _split_item(item, sorted(points)):
            evals = [e for e in (_evaluate(said, subject, piece, skeleton) for said in saids) if _linked(e, subject)]
            evals.extend(_Eval(said, (Check(CHECK_MEMBER, CHECK_UNDECIDABLE, "reader_text_not_indexed"),), "unknown", True)
                         for said in local)
            outcomes.append(_decide(piece, evals, subject))
    rules = tuple(dict.fromkeys((*(["R3.named_level"] if level_basis else []), rule_id)))
    return _assemble(gap, index, outcomes, rule_id, rules, level_basis, subject)


def _items(gap: Gap, index: EvidenceIndex) -> tuple[tuple[_Item, ...], tuple[LevelBasis, ...]]:
    level = gap.need.level
    if level is None:
        return (_UNKNOWN_ITEM,), ()
    items: list[_Item] = []
    basis: dict[str, LevelBasis] = {}
    for need_item in level.items:
        ends = []
        for end in (need_item.lower, need_item.upper):
            current = _End(end.name, end.value_m, end.raw)
            if current.value is None and current.name and not current.floor:
                found = named_level(index, current.name)
                if found.status == "numbered" and found.value_m is not None:
                    level_basis = LevelBasis(current.name, found.value_m, "R3.named_level", found.sources)
                    basis.setdefault(current.name, level_basis)
                    current = _End(current.name, found.value_m, current.raw, level_basis)
            ends.append(current)
        items.append(_Item(ends[0], ends[1], single=need_item.single, raw=need_item.raw, handles=need_item.handles))
    if level.unknown or not items:
        items.append(_UNKNOWN_ITEM)
    return tuple(items), tuple(basis.values())


_ROLE_RANK = {ROLE_SOURCE: 0, ROLE_CONFLICTING: 1, ROLE_OVERRIDDEN_DEFAULT: 2, ROLE_RELATED: 3}


def _assemble(gap: Gap, index: EvidenceIndex, outcomes: Sequence[_Outcome], rule_id: str, rules: tuple[str, ...],
              level_basis: tuple[LevelBasis, ...], subject: _Subject) -> Resolution:
    uses: dict[tuple[Any, ...], StatementUse] = {}

    def use(evaluated: _Eval, role: str, segment: int | None) -> None:
        said = evaluated.said
        applicability = {"applies": APPLIES, "restricted": RESTRICTED_ELSEWHERE}.get(evaluated.status, APPLICABILITY_UNKNOWN)
        key = (said.statement_id or "", said.handles, said.value)
        record = StatementUse(
            statement_id=said.statement_id, drawing_id=said.drawing_id, formal_number=said.formal_number, text=said.text,
            handles=said.handles, value=said.value, value_handle=said.value_handle, applicability=applicability, role=role,
            checks=evaluated.checks, segment=segment, reason=evaluated.reason,
        )
        current = uses.get(key)
        if current is None or _ROLE_RANK[role] < _ROLE_RANK[current.role]:
            uses[key] = record

    statuses = [outcome.status for outcome in outcomes]
    segments: list[Segment] = []
    flags: list[str] = []
    for index_no, outcome in enumerate(outcomes):
        for evaluated in outcome.sources:
            use(evaluated, ROLE_SOURCE, index_no)
        for evaluated in outcome.conflicting:
            use(evaluated, ROLE_CONFLICTING, index_no)
        for evaluated in outcome.overridden:
            use(evaluated, ROLE_OVERRIDDEN_DEFAULT, index_no)
        for evaluated in (*outcome.related, *outcome.candidates):
            use(evaluated, ROLE_RELATED, index_no)
        if outcome.status == "resolved" and outcome.value is not None:
            item = outcome.item
            segments.append(Segment(
                lower=item.lo.as_need(), upper=item.hi.as_need(), value=outcome.value.value, raw=outcome.value.text,
                qualifier=outcome.value.qualifier,
                statement_ids=tuple(dict.fromkeys(e.said.statement_id for e in outcome.sources if e.said.statement_id)),
                single=item.single, length_m=None if item.unknown else item.length, basis=outcome.basis,
            ))
            if outcome.basis == "level_cases_agree":
                flags.append("level_cases_agree")
            length = item.length
            if not item.unknown and not item.single and length is not None and length < THIN_SEGMENT_M - TOL_M:
                flags.append("thin_segment")
    statements = tuple(sorted(uses.values(), key=lambda u: (_ROLE_RANK[u.role], u.formal_number, u.statement_id or "", u.handles)))
    notes = _precedence_notes(index, statements)
    if subject.frame_id and subject.frame_id.startswith("annex:") and any(
            use_.role in (ROLE_SOURCE, ROLE_CONFLICTING) and _tier_project(use_, index) for use_ in statements):
        flags.append("general_notes_not_per_building")
        notes = (*notes, Note("总说明未区分单体", gap.subject.drawing_id, gap.subject.formal_number, (), None,
                              "general_notes_not_per_building"))
    if "conflict" in statuses:
        value = _value_record(gap, STATUS_CONFLICT, None, (), statements, rule_id, rules, flags, level_basis, notes)
        return Resolution(STATUS_CONFLICT, rule_id, rules, _first_reason(outcomes, "conflict"), value=value, notes=notes)
    if statuses and all(status == "resolved" for status in statuses):
        common = {segment.value for segment in segments}
        single = segments[0].value if len(common) == 1 else None
        if single is not None and _corroborated(outcomes):
            flags.append("corroborated")
        if any(use_.role == ROLE_RELATED and use_.value is not None and _member_linked(use_)
               and _value_differs(use_.value, single, segments) for use_ in statements):
            flags.append("related_value_differs")
        if any(_exempt_label(e) and not _allows(e, outcome.value)
               for outcome in outcomes if outcome.value is not None for e in outcome.related):
            flags.append("label_value_differs")
        local_conflict = _reader_disagrees(gap, single)
        if local_conflict:
            candidates = tuple(_candidate(u, "reader_value_differs") for u in statements if u.role in (ROLE_SOURCE, ROLE_RELATED))
            return Resolution(STATUS_CANDIDATES, rule_id, rules, "reader_value_differs", candidates=candidates, notes=notes)
        number = next((outcome.value.number for outcome in outcomes if outcome.value is not None), None) if single else None
        value = _value_record(gap, STATUS_RESOLVED, single, tuple(segments), statements, rule_id, rules, flags, level_basis,
                              notes, number=number)
        return Resolution(STATUS_RESOLVED, rule_id, rules, "", value=value, notes=notes)
    if any(status in ("resolved", "candidates") for status in statuses):
        candidates = tuple(_candidate(u, u.reason or "undecidable") for u in statements if u.role in (ROLE_SOURCE, ROLE_RELATED)
                           and u.applicability != RESTRICTED_ELSEWHERE)
        return Resolution(STATUS_CANDIDATES, rule_id, rules, _first_reason(outcomes, "candidates"), candidates=candidates,
                          notes=notes)
    restricted = tuple(_candidate(u, RESTRICTED_ELSEWHERE) for u in statements if u.applicability == RESTRICTED_ELSEWHERE)
    reason = "only_restricted_elsewhere" if restricted else "no_statement_in_set"
    return Resolution(STATUS_NOT_STATED, rule_id, rules, reason, candidates=restricted)


def _first_reason(outcomes: Sequence[_Outcome], status: str) -> str:
    return next((outcome.reason for outcome in outcomes if outcome.status == status and outcome.reason), "")


def _comparable(value: str) -> str:
    """A written value for comparison: no spaces, upper case, ``mm`` dropped, numbers as numbers
    ("100" = "100mm", "-3.100" = "-3.1")."""

    text = re.sub(r"\s+", "", value).upper()
    text = text[:-2] if text.endswith("MM") else text
    try:
        return f"{float(text):g}"
    except ValueError:
        return text


def _value_differs(value: str, single: str | None, segments: Sequence[Segment]) -> bool:
    known = {single} if single is not None else {segment.value for segment in segments}
    return _comparable(value) not in {_comparable(item) for item in known if item}


def _corroborated(outcomes: Sequence[_Outcome]) -> bool:
    drawings: set[str] = set()
    for outcome in outcomes:
        if outcome.value is None:
            continue
        drawings.update(e.said.drawing_id for e in outcome.sources)
        drawings.update(
            e.said.drawing_id for e in outcome.related
            if e.status == "unknown" and e.member_holds and e.adoptable and e.said.value_key == outcome.value.value_key
            and not any(check.name == CHECK_READABLE for check in e.checks)
            and e.said.statement_id is not None
        )
    return len(drawings) >= 2


def _reader_disagrees(gap: Gap, single: str | None) -> bool:
    if single is None or gap.kind not in (GAP_VALUE_CROSS_CHECK, GAP_VALUE_CONFLICT):
        return False
    stated = {_comparable(item.value) for item in gap.local_evidence if item.value}
    return bool(stated) and stated != {_comparable(single)}


def _tier_project(use_: StatementUse, index: EvidenceIndex) -> bool:
    if use_.statement_id is None:
        return False
    for statement in _statements(index, drawing_id=use_.drawing_id):
        if statement.statement_id == use_.statement_id:
            return statement.tier == "project"
    return False


def _candidate(use_: StatementUse, reason: str) -> Candidate:
    return Candidate(use_.statement_id, use_.drawing_id, use_.formal_number, use_.text, use_.handles, use_.value, reason,
                     use_.checks)


def _value_record(gap: Gap, status: str, single: str | None, segments: tuple[Segment, ...], statements: tuple[StatementUse, ...],
                  rule_id: str, rules: tuple[str, ...], flags: Sequence[str], level_basis: tuple[LevelBasis, ...],
                  notes: tuple[Note, ...], number: float | None = None) -> CrossSheetValue:
    applied = tuple(dict.fromkeys(
        check.name for use_ in statements if use_.role in (ROLE_SOURCE, ROLE_CONFLICTING)
        for check in use_.checks if check.outcome == CHECK_HOLDS
    ))
    return CrossSheetValue(
        gap_id=gap.gap_id, property=gap.field, status=status, value=single, segments=segments, statements=statements,
        rule=rule_id, rules=rules, checks=applied, flags=tuple(dict.fromkeys(flags)), level_basis=level_basis, notes=notes,
        number=number,
    )


def _precedence_notes(index: EvidenceIndex, statements: Sequence[StatementUse]) -> tuple[Note, ...]:
    """``以…为准`` clauses written in or beside a listed statement (same drawing, shared handle)."""

    found: dict[tuple[str, tuple[str, ...], str], Note] = {}
    drawings = sorted({use_.drawing_id for use_ in statements if use_.statement_id is not None})
    for drawing_id in drawings:
        listed = [use_ for use_ in statements if use_.drawing_id == drawing_id and use_.statement_id is not None]
        handles = {handle for use_ in listed for handle in use_.handles}
        for statement in _statements(index, drawing_id=drawing_id):
            if not handles & set(statement.handles):
                continue
            for pointer in _pointers(statement):
                if pointer.word != PRECEDENCE_WORD:
                    continue
                note = Note(statement.text, statement.drawing_id, statement.formal_number, tuple(statement.handles),
                            pointer.target, "precedence")
                found.setdefault((note.drawing_id, note.handles, pointer.target), note)
    return tuple(sorted(found.values(), key=lambda note: (note.formal_number, note.handles, note.target or "")))


# =========================================================================== R2: local conflicts


def _local_conflict(gap: Gap, index: EvidenceIndex, rule_id: str) -> Resolution:
    """A conflict the sheets' readers found themselves (a mark written two ways, two thickness
    texts in one panel): kept with every text, no value picked."""

    values = {re.sub(r"\s+", "", item.value).upper() for item in gap.local_evidence if item.value}
    statements = tuple(
        StatementUse(None, item.drawing_id, item.formal_number, item.text, item.handles, item.value,
                     item.handles[0] if item.handles else None, APPLIES, ROLE_CONFLICTING, (), None, item.role)
        for item in gap.local_evidence if item.value
    )
    if len(values) < 2:
        return Resolution(STATUS_UNRESOLVED, rule_id, (rule_id,), "conflict_without_two_values")
    value = _value_record(gap, STATUS_CONFLICT, None, (), statements, rule_id, (rule_id,), (), (), ())
    return Resolution(STATUS_CONFLICT, rule_id, (rule_id,), gap.reason, value=value)


# =========================================================================== R3: named levels


@dataclass(frozen=True)
class NamedLevel:
    """R3 for one name. ``status``: ``numbered`` (one structural number project-wide, ``value_m``),
    ``several`` (different numbers), ``unnumbered`` (the name is written nowhere with a number;
    ``candidates`` are numbered levels whose name ends with the same registered suffix) or
    ``unknown`` (no index skeleton)."""

    name: str
    status: str
    value_m: float | None = None
    sources: tuple[EvidenceRef, ...] = ()
    candidates: tuple[tuple[str, float, EvidenceRef], ...] = ()


def named_level(index: EvidenceIndex, name: str) -> NamedLevel:
    skeleton = _skeleton(index)
    if skeleton is None:
        return NamedLevel(name, "unknown")
    usable = [
        level for level in skeleton.levels_named(name)
        if level.value_m is not None and level.nature == "structural" and level.zone_status != "room_only"
    ]
    values = sorted({round(level.value_m, 3) for level in usable})
    if len(values) == 1:
        sources = _level_sources(usable, values[0], name)
        return NamedLevel(name, "numbered", values[0], sources)
    if len(values) > 1:
        return NamedLevel(name, "several", candidates=tuple(
            (level.level_id, round(level.value_m, 3), _level_sources([level], round(level.value_m, 3), name)[0])
            for level in sorted(usable, key=lambda level: (level.value_m, level.level_id))
        ))
    key = level_name_key(name)
    suffix = next((suffix for suffix in LEVEL_NAME_SUFFIXES if key.endswith(suffix)), None)
    candidates = []
    if suffix is not None:
        for level in skeleton.levels:
            if level.value_m is None or level.nature != "structural" or level.zone_status == "room_only":
                continue
            names = [item for item in level.names if level_name_key(item).endswith(suffix) and level_name_key(item) != key]
            if names:
                sources = _level_sources([level], round(level.value_m, 3), None)
                if sources:
                    candidates.append((level.level_id, round(level.value_m, 3), sources[0]))
    candidates.sort(key=lambda item: (item[1], item[0]))
    return NamedLevel(name, "unnumbered", candidates=tuple(candidates))


def _level_sources(levels: Sequence[Any], value: float, name: str | None) -> tuple[EvidenceRef, ...]:
    key = level_name_key(name) if name else None
    found: dict[tuple[str, tuple[str, ...]], EvidenceRef] = {}
    for level in levels:
        for source in level.sources:
            if source.status != "stated" or source.value_m is None or abs(source.value_m - value) > TOL_M:
                continue
            if key is not None and (not source.name or level_name_key(source.name) != key):
                continue
            ref = EvidenceRef(source.drawing_id, source.formal_number, tuple(source.handles), source.text, "level_source",
                              source.written)
            found.setdefault((ref.drawing_id, ref.handles), ref)
    return tuple(sorted(found.values(), key=lambda ref: (ref.formal_number, ref.handles)))


def _resolve_named(gap: Gap, index: EvidenceIndex, rule_id: str) -> Resolution:
    name = gap.need.name
    if not name:
        return Resolution(STATUS_UNRESOLVED, rule_id, (rule_id,), "no_level_name")
    found = named_level(index, name)
    if found.status == "numbered" and found.value_m is not None:
        statements = tuple(
            StatementUse(None, ref.drawing_id, ref.formal_number, ref.text, ref.handles, ref.value,
                         ref.handles[0] if ref.handles else None, APPLIES, ROLE_SOURCE, (Check("name_identical", CHECK_HOLDS, "", name),))
            for ref in found.sources
        )
        basis = (LevelBasis(name, found.value_m, rule_id, found.sources),)
        value = _value_record(gap, STATUS_RESOLVED, f"{found.value_m:.3f}", (), statements, rule_id, (rule_id,),
                              ("corroborated",) if len({ref.drawing_id for ref in found.sources}) >= 2 else (), basis, (),
                              number=found.value_m)
        return Resolution(STATUS_RESOLVED, rule_id, (rule_id,), "", value=value)
    if found.status == "several":
        candidates = tuple(Candidate(None, ref.drawing_id, ref.formal_number, ref.text, ref.handles, f"{value:.3f}",
                                     "name_has_several_numbers") for _, value, ref in found.candidates)
        return Resolution(STATUS_CANDIDATES, rule_id, (rule_id,), "name_has_several_numbers", candidates=candidates)
    if found.status == "unnumbered" and found.candidates:
        candidates = tuple(Candidate(None, ref.drawing_id, ref.formal_number, ref.text, ref.handles, f"{value:.3f}",
                                     "same_suffix_other_name") for _, value, ref in found.candidates)
        return Resolution(STATUS_CANDIDATES, rule_id, (rule_id,), "no_identical_name_with_number", candidates=candidates)
    if found.status == "unknown":
        return Resolution(STATUS_UNRESOLVED, rule_id, (rule_id,), "index_without_skeleton")
    return Resolution(STATUS_NOT_STATED, rule_id, (rule_id,), "name_never_written_with_number")


def _resolve_level_nature(gap: Gap, index: EvidenceIndex, rule_id: str) -> Resolution:
    """乙2/丙2: an architectural level or a range is never a structural slab top. Same-number
    structural levels elsewhere are listed as candidates for a reader; a range stays a range."""

    need = gap.need
    if need.nature == "range":
        return Resolution(STATUS_UNRESOLVED, rule_id, (rule_id,), "range_value_kept")
    local = tuple(Candidate(None, item.drawing_id, item.formal_number, item.text, item.handles, item.value, REASON_KIND_MISMATCH)
                  for item in gap.local_evidence)
    others: list[Candidate] = []
    skeleton = _skeleton(index)
    if skeleton is not None and need.number is not None:
        for level in skeleton.levels:
            if level.value_m is None or level.nature != "structural" or abs(level.value_m - need.number) > TOL_M:
                continue
            if level.zone_status == "room_only":
                continue
            for ref in _level_sources([level], round(level.value_m, 3), None):
                others.append(Candidate(None, ref.drawing_id, ref.formal_number, ref.text, ref.handles, ref.value,
                                        "same_number_structural_level_elsewhere"))
    unique = {(item.drawing_id, item.handles): item for item in (*local, *others)}
    candidates = tuple(sorted(unique.values(), key=lambda item: (item.reason != REASON_KIND_MISMATCH, item.formal_number, item.handles)))
    return Resolution(STATUS_CANDIDATES, rule_id, (rule_id,), REASON_KIND_MISMATCH, candidates=candidates)


# =========================================================================== R4: pointers and room extents


def pointer_gaps(index: EvidenceIndex, *, drawing_ids: Iterable[str] | None = None) -> tuple[Gap, ...]:
    """One ``reference_explicit`` gap per pointer target of each statement (design 甲5, 丙4, 丙5);
    pointers to the same sheet or to its plan views are context, not gaps. A precedence clause
    (以…为准) is a gap only when its target is outside the set and the statement does not point there
    otherwise (7.3); :func:`resolve_gaps` drops it where a result carries it as a note. A target one
    statement names twice gives two gaps with one ``gap_id``: callers merge them (:func:`.gaps.merge_gaps`)."""

    wanted = set(drawing_ids) if drawing_ids is not None else None
    found: list[Gap] = []
    for statement in _statements(index, topic=TOPIC_REFERENCE):
        if wanted is not None and statement.drawing_id not in wanted:
            continue
        pointers = _pointers(statement)
        plain = {pointer.target for pointer in pointers if pointer.word != PRECEDENCE_WORD}
        for pointer in pointers:
            match = _pointer_match(index, pointer, statement)
            if match.status == "context":
                continue
            if pointer.word == PRECEDENCE_WORD and (match.status not in ("external", "missing") or pointer.target in plain):
                continue
            if match.status == "in_set":
                where = Where(ROUTE_IN_SET, "pointer", ("R4.pointer_targets",), tuple(formal for _, formal in match.drawings),
                              statement.text)
            elif match.status in ("external", "missing"):
                where = Where(ROUTE_EXTERNAL, "pointer", ("R4.pointer_targets",), (pointer.target,), statement.text)
            else:
                where = Where(basis="pointer", rules=("R4.pointer_targets",), pointer=statement.text)
            topics = tuple(sorted(set(statement.topics) - _GENERIC_TOPICS))
            found.append(statement_gap(
                kind=GAP_REFERENCE_EXPLICIT, field_name=FIELD_REFERENCE, statement_id=statement.statement_id,
                drawing_id=statement.drawing_id, formal_number=statement.formal_number, view_key=statement.view_key,
                label=statement.text, need=GapNeed(target=pointer.target, target_kind=pointer.kind, topics=topics),
                reason=f"pointer:{pointer.word}",
                evidence=(EvidenceRef(statement.drawing_id, statement.formal_number, _cited_handles(statement),
                                      statement.text, "pointer"),),
                where=where,
            ))
    return tuple(sorted(found, key=gap_sort_key))


def _gap_pointer(gap: Gap, index: EvidenceIndex) -> tuple[StatementLike | None, PointerLike | None]:
    statement_id = gap.subject.refs[0].key if gap.subject.refs else None
    word = gap.reason.split(":", 1)[1] if gap.reason.startswith("pointer:") else None
    for statement in _statements(index, drawing_id=gap.subject.drawing_id):
        if statement.statement_id == statement_id:
            return statement, next((pointer for pointer in _pointers(statement) if pointer.target == gap.need.target
                                    and (pointer.word == word if word else pointer.word != PRECEDENCE_WORD)), None)
    return None, None


def _resolve_pointer(gap: Gap, index: EvidenceIndex, rule_id: str) -> Resolution:
    target = gap.need.target or ""
    statement, pointer = _gap_pointer(gap, index)
    if pointer is not None:
        match = _pointer_match(index, pointer, statement)
    else:
        match = _target(index, target, gap.need.target_kind, drawing_id=gap.subject.drawing_id, view_key=gap.subject.view_key)
    evidence = gap.local_evidence[0] if gap.local_evidence else None
    if match.status == "in_set" and match.drawings:
        targets = tuple(Target(drawing_id, formal, "pointer_target_list") for drawing_id, formal in match.drawings)
        topics = set(gap.need.topics)
        candidates: list[Candidate] = []
        for drawing_id, _ in match.drawings:
            for statement in _statements(index, drawing_id=drawing_id):
                if topics and topics & set(statement.topics):
                    candidates.append(Candidate(statement.statement_id, statement.drawing_id, statement.formal_number,
                                                statement.text, tuple(statement.handles), None, "clause_on_target_topic"))
        return Resolution(STATUS_RESOLVED, rule_id, (rule_id,), "target_in_set", targets=targets, candidates=tuple(candidates))
    if match.status in ("external", "missing") and evidence is not None:
        basis = "named_document_not_in_set" if match.status == "missing" else f"pointer_target_list:{match.kind or 'external'}"
        external = (External(target, evidence.drawing_id, evidence.formal_number, evidence.handles, evidence.text, basis),)
        return Resolution(STATUS_NOT_IN_SET, rule_id, (rule_id,), basis, external=external)
    return Resolution(STATUS_UNRESOLVED, rule_id, (rule_id,), f"target_{match.status}")


ROOM_EXTENT_TARGET = "建筑图"


def _resolve_room_extent(gap: Gap, index: EvidenceIndex, rule_id: str) -> Resolution:
    """丙1: a room a clause names but the plan does not mark. Labels of that room on other sheets
    are candidates; with none, the extent is in the architectural drawings (outside this set)."""

    names = gap.need.scope_texts
    if not names or gap.reason == "axis_range_unlocated":
        return Resolution(STATUS_UNRESOLVED, rule_id, (rule_id,), "not_a_room_scope")
    hits: list[Candidate] = []
    own = {(ref.drawing_id, ref.view_key) for ref in gap.subject.refs}
    for name in names:
        found = _room_labels(index, name)
        if found is None:
            return Resolution(STATUS_UNRESOLVED, rule_id, (rule_id,), "index_without_room_labels")
        for hit in found:
            if (hit.drawing_id, hit.view_key) in own:
                continue
            hits.append(Candidate(None, hit.drawing_id, hit.formal_number, hit.text, tuple(hit.handles), name,
                                  "room_label_on_other_sheet"))
    if hits:
        return Resolution(STATUS_CANDIDATES, rule_id, (rule_id,), "room_label_on_other_sheet", candidates=tuple(hits))
    external = tuple(
        External(ROOM_EXTENT_TARGET, item.drawing_id, item.formal_number, item.handles, item.text,
                 "registered:room_extents_are_in_architectural_plans")
        for item in gap.local_evidence
    )
    return Resolution(STATUS_NOT_IN_SET, rule_id, (rule_id,), "room_not_labelled_in_set", external=external)


# =========================================================================== registry and resolve


@dataclass(frozen=True)
class Rule:
    """A registered rule: which gaps it takes (kinds, fields, member types; None = any) and the
    function deciding them. ``run`` None: the reader's own logic decides (pre-resolved gaps)."""

    rule_id: str
    kinds: frozenset[str]
    fields: frozenset[str] | None
    member_types: frozenset[str] | None
    run: Callable[[Gap, EvidenceIndex, str], Resolution] | None
    description: str

    def takes(self, gap: Gap) -> bool:
        if gap.kind not in self.kinds or self.run is None:
            return False
        if self.fields is not None and gap.field not in self.fields:
            return False
        return self.member_types is None or gap.need.member_type in self.member_types


RULES: tuple[Rule, ...] = (
    Rule("R1.concrete_grade_by_level", frozenset({GAP_VALUE_ABSENT}), frozenset({FIELD_CONCRETE}),
         frozenset({MEMBER_COLUMN, MEMBER_SLAB}), lambda gap, index, rule: _resolve_by_scope(gap, index, rule),
         "Concrete grade of a column or slab from the statements whose member words and level range cover it."),
    Rule("R2.same_attribute", frozenset({GAP_VALUE_ABSENT, GAP_VALUE_CONFLICT, GAP_VALUE_CROSS_CHECK}),
         frozenset(FIELD_QUERIES), frozenset({MEMBER_FOUNDATION, MEMBER_CUSHION}),
         lambda gap, index, rule: _resolve_by_scope(gap, index, rule),
         "A marked foundation slab's attribute from every sheet that says it of the slab; disagreement is kept."),
    Rule("R2.local_conflict", frozenset({GAP_VALUE_CONFLICT}), None, None,
         lambda gap, index, rule: _local_conflict(gap, index, rule),
         "A disagreement the readers found on the subject's own sheets, kept with every text."),
    Rule("R3.named_level", frozenset({GAP_NAME_UNRESOLVED}), None, None,
         lambda gap, index, rule: _resolve_named(gap, index, rule),
         "A level name read as the one structural number written with exactly that name in the project "
         "(never a slab top from a view title's level name)."),
    Rule("R3.level_nature_candidates", frozenset({GAP_VALUE_KIND_MISMATCH}), None, None,
         lambda gap, index, rule: _resolve_level_nature(gap, index, rule),
         "An architectural level or a range is never a structural slab top; same-number levels are listed."),
    Rule("R4.pointer_targets", frozenset({GAP_REFERENCE_EXPLICIT}), None, None,
         lambda gap, index, rule: _resolve_pointer(gap, index, rule),
         "A pointer's target name resolved by the target lists to in-set drawings, or copied as external."),
    Rule("R4.room_extent", frozenset({GAP_SCOPE_UNLOCATED}), None, None,
         lambda gap, index, rule: _resolve_room_extent(gap, index, rule),
         "A room scope the plan does not mark: labels elsewhere in the set, else the architectural drawings."),
    Rule("existing.cross_bind", frozenset({GAP_VALUE_ABSENT}), None, None, None,
         "Column plan instances bound to schedule rows by mark (readers.column_bind, 甲7)."),
    Rule("existing.project_unit_factor", frozenset(), None, None, None,
         "A plan without a scale text borrows the unit of a same-level plan with the same axes (readers.scale, 甲6)."),
)
"""Registered rules in order; the first that takes a gap decides it. X10 adds R5 here."""


def rule_for(gap: Gap) -> Rule | None:
    return next((rule for rule in RULES if rule.takes(gap)), None)


def resolve_gap(gap: Gap, index: EvidenceIndex) -> Gap:
    """The gap with ``resolution`` filled (a gap the reader already settled is returned as is)."""

    if gap.resolution is not None:
        return gap
    if gap.kind in MODEL_ONLY_KINDS:
        return gap.with_resolution(Resolution(STATUS_UNRESOLVED, None, (), "model_only_kind"))
    if gap.kind in NO_LOOKUP_KINDS:
        return gap.with_resolution(Resolution(STATUS_UNRESOLVED, None, (), "no_cross_sheet_lookup"))
    if gap.kind in DEFERRED_KINDS:
        return gap.with_resolution(Resolution(STATUS_UNRESOLVED, None, (), "lookup_not_in_first_batch"))
    rule = rule_for(gap)
    if rule is None or rule.run is None:
        return gap.with_resolution(Resolution(STATUS_UNRESOLVED, None, (), "no_registered_rule"))
    resolution = rule.run(gap, index, rule.rule_id)
    return gap.with_resolution(resolution)


def resolve_gaps(gaps: Iterable[Gap], index: EvidenceIndex) -> tuple[Gap, ...]:
    """Every gap resolved, but a precedence clause (以…为准) that a result carries as a note is not a
    gap of its own (:func:`resolve_gap` alone keeps it: ``not_in_set``)."""

    resolved = [resolve_gap(gap, index) for gap in gaps]
    noted = {
        (note.drawing_id, handle, note.target) for gap in resolved if gap.resolution is not None
        for note in gap.resolution.notes if note.kind == "precedence" for handle in note.handles
    }
    kept = [
        gap for gap in resolved
        if not (_precedence_gap(gap) and any((gap.subject.drawing_id, handle, gap.need.target) in noted
                                             for ref in gap.subject.refs for handle in ref.handles))
    ]
    return tuple(sorted(kept, key=gap_sort_key))


def _precedence_gap(gap: Gap) -> bool:
    return gap.kind == GAP_REFERENCE_EXPLICIT and gap.reason == f"pointer:{PRECEDENCE_WORD}"


# =========================================================================== single statement check (X7)


@dataclass(frozen=True)
class StatementCheck:
    """One statement value against one gap's subject, per level piece of the subject."""

    statement_id: str | None
    value: str
    applicability: str
    checks: tuple[Check, ...]
    adoptable: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)


LEVEL_FIELDS = frozenset({FIELD_TOP_ELEVATION, FIELD_LEVEL_LOWER, FIELD_LEVEL_UPPER})


def check_statement(gap: Gap, statement: StatementLike, index: EvidenceIndex | None = None) -> tuple[StatementCheck, ...]:
    """How the code judges a statement for a gap (the checks a model proposal is held to). Only
    values of the gap's quantity are judged: a field's registered query, a level for the level
    fields, else the quantity named like the field."""

    query = FIELD_QUERIES.get(gap.field)
    if query is not None:
        quantities = query.quantities
    else:
        quantities = (QUANTITY_LEVEL,) if gap.field in LEVEL_FIELDS else (gap.field,)
    subject = _subject(gap, index)
    skeleton = _skeleton(index) if index is not None else None
    items, _ = _items(gap, index) if index is not None else ((_UNKNOWN_ITEM,), ())
    found: list[StatementCheck] = []
    for said in _said(statement, quantities):
        for item in items:
            evaluated = _evaluate(said, subject, item, skeleton)
            applicability = {"applies": APPLIES, "restricted": RESTRICTED_ELSEWHERE, "fails": "fails",
                             "excluded": "fails"}.get(evaluated.status, APPLICABILITY_UNKNOWN)
            reasons = tuple(dict.fromkeys(check.reason for check in evaluated.checks if check.outcome != CHECK_HOLDS and check.reason))
            found.append(StatementCheck(said.statement_id, said.value, applicability, evaluated.checks, evaluated.adoptable, reasons))
    return tuple(found)


def resolution_summary(gaps: Iterable[Gap]) -> dict[str, Any]:
    """Counts by kind and status (for coverage reports)."""

    counts: dict[str, dict[str, int]] = {}
    for gap in gaps:
        status = gap.resolution.status if gap.resolution is not None else "open"
        counts.setdefault(gap.kind, {}).setdefault(status, 0)
        counts[gap.kind][status] += 1
    return json.loads(json.dumps(counts, sort_keys=True))


__all__ = [
    "CHECK_AXIS",
    "CHECK_LEVEL",
    "CHECK_MEMBER",
    "CHECK_PART",
    "CHECK_QUALIFIER",
    "CHECK_RESTRICTION",
    "CHECK_VALUE_FORM",
    "FIELD_QUERIES",
    "FLOOR_NAMES",
    "MEMBER_TYPES",
    "ROOM_EXTENT_TARGET",
    "RULES",
    "THIN_SEGMENT_M",
    "TITLE_PART_SOURCES",
    "AxisScopeLike",
    "Bound",
    "EvidenceIndex",
    "LEVEL_FIELDS",
    "LevelBoundLike",
    "LevelScopeLike",
    "NamedLevel",
    "PROJECT_WIDE_WORDS",
    "ParsedValueLike",
    "PointerLike",
    "RestrictionLike",
    "RoomLabelLike",
    "Rule",
    "Said",
    "StatementCheck",
    "StatementLike",
    "StatementScopeLike",
    "TargetMatchLike",
    "check_statement",
    "named_level",
    "pointer_gaps",
    "resolution_summary",
    "resolve_gap",
    "resolve_gaps",
    "rule_for",
]
