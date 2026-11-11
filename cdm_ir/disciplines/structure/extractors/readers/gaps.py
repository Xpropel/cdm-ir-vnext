"""Gaps: what a sheet's own reading lacks, what exactly is needed, where the code will look
(cross-sheet design 2.4, 5.1).

Built from reader results only (:mod:`.column_plan`, :mod:`.column_schedule`, :mod:`.column_bind`,
:mod:`.slab_rebar` with :mod:`.slab_notes` / :mod:`.slab_faces`, :mod:`.marked_slab`): no sheet,
no evidence index, no Ground is read and nothing is written. :mod:`.cross_sheet_rules` resolves
the gaps against the evidence index; the result records it fills (``Resolution``,
``CrossSheetValue``) are defined here so a consumer imports every shape from one place.

A gap is aggregated per (subject view, field, need signature): the 16 rows of 12/33 whose range is
``基础顶面 - (-0.050)`` are one gap with ``count`` 16 and every row in ``subject.refs``.
``gap_id`` hashes (kind, field, subject key, need signature), so it is the same on every run.

What a member is expected to state (owner decision 6, ``EXPECTED_ATTRIBUTES``): a column its
section, both level ends as numbers, its reinforcement and its concrete grade; a slab its
thickness, top elevation and concrete grade; a marked foundation slab also its impermeability
grade and its cushion (grade and thickness, two fields). The cover is a second-batch item.
Constructional columns (构造柱, ``4φ12`` on six slab sheets) are not checklist members and yield
no gap.

``value_cross_check`` is a kind beyond the design's list: a checklist attribute the subject's own
sheets state (BPB01's ``C35`` on 06/33) is still gathered from the other sheets by R2, because
the design's GX-9 and GX-10 compare every sheet; the gap says the value is there and asks for
the comparison only.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from .column_bind import ColumnBinding, CrossBinding
from .column_plan import ColumnInstance, ColumnPlanReading
from .column_schedule import ColumnScheduleReading, ScheduleRow
from .levels import LevelRange
from .marked_slab import SUBJECT_WORDS, MarkedSlab, MarkedValue
from .scale import UnitFactor
from .slab_notes import APPLICABLE_ELEVATION_KINDS, QUANTITY_THICKNESS, QUANTITY_TOP_ELEVATION, SlabField
from .slab_rebar import SlabSheetReading, SlabViewReading

# =========================================================================== closed sets

GAP_VALUE_ABSENT = "value_absent"
GAP_VALUE_SCOPED_ONLY = "value_scoped_only"
GAP_VALUE_KIND_MISMATCH = "value_kind_mismatch"
GAP_NAME_UNRESOLVED = "name_unresolved"
GAP_SCOPE_UNLOCATED = "scope_unlocated"
GAP_REFERENCE_EXPLICIT = "reference_explicit"
GAP_VALUE_CONFLICT = "value_conflict"
GAP_UNIT_UNPROVEN = "unit_unproven"
GAP_GRID_UNLABELLED = "grid_unlabelled"
GAP_BINDING_AMBIGUOUS = "binding_ambiguous"
GAP_CLAUSE_UNPARSED = "clause_unparsed"
GAP_VALUE_DOUBTFUL = "value_doubtful"
GAP_TEXT_INCOMPLETE = "text_incomplete"
GAP_VALUE_CROSS_CHECK = "value_cross_check"

GAP_KINDS = (
    GAP_VALUE_ABSENT, GAP_VALUE_SCOPED_ONLY, GAP_VALUE_KIND_MISMATCH, GAP_NAME_UNRESOLVED,
    GAP_SCOPE_UNLOCATED, GAP_REFERENCE_EXPLICIT, GAP_VALUE_CONFLICT, GAP_UNIT_UNPROVEN,
    GAP_GRID_UNLABELLED, GAP_BINDING_AMBIGUOUS, GAP_CLAUSE_UNPARSED, GAP_VALUE_DOUBTFUL,
    GAP_TEXT_INCOMPLETE, GAP_VALUE_CROSS_CHECK,
)
NO_LOOKUP_KINDS = frozenset({GAP_BINDING_AMBIGUOUS, GAP_CLAUSE_UNPARSED})
"""Kinds no other sheet can fill (design 5.1 "不找")."""
DEFERRED_KINDS = frozenset({GAP_GRID_UNLABELLED})
"""Kinds with a lookup the first batch does not do."""
MODEL_ONLY_KINDS = frozenset({GAP_VALUE_DOUBTFUL, GAP_TEXT_INCOMPLETE})
"""Kinds only a model raises (M3); this module never produces them."""
LOOKUP_KINDS = frozenset(GAP_KINDS) - NO_LOOKUP_KINDS - DEFERRED_KINDS - MODEL_ONLY_KINDS

STATUS_RESOLVED = "resolved_by_rule"
STATUS_CONFLICT = "conflict"
STATUS_CANDIDATES = "candidates_found"
STATUS_NOT_IN_SET = "not_in_set"
STATUS_NOT_STATED = "not_stated"
STATUS_UNRESOLVED = "unresolved"
RESOLUTION_STATUSES = (
    STATUS_RESOLVED, STATUS_CONFLICT, STATUS_CANDIDATES, STATUS_NOT_IN_SET, STATUS_NOT_STATED, STATUS_UNRESOLVED,
)
"""Code-decided statuses. ``proposal_available`` (design 5.1) is a model overlay and never set here."""

ROUTE_IN_SET = "in_set"
ROUTE_EXTERNAL = "external"
ROUTE_NO_POINTER = "no_pointer"

CHECK_HOLDS = "holds"
CHECK_FAILS = "fails"
CHECK_UNDECIDABLE = "undecidable"

APPLIES = "applies"
RESTRICTED_ELSEWHERE = "restricted_elsewhere"
APPLICABILITY_UNKNOWN = "unknown"

ROLE_SOURCE = "source"
ROLE_CONFLICTING = "conflicting"
ROLE_RELATED = "related"
ROLE_OVERRIDDEN_DEFAULT = "overridden_default"

# Reason codes shared with the model tasks (design GM-3) so X7 can reuse them.
REASON_MEMBER_MISMATCH = "scope_member_mismatch"
REASON_LEVEL_MISMATCH = "scope_level_mismatch"
REASON_KIND_MISMATCH = "kind_mismatch"
REASON_QUALIFIER = "qualifier_not_accepted"
REASON_AMBIGUOUS = "value_ambiguous_in_evidence"
REASON_CONFLICTS = "conflicts_with_deterministic"

# =========================================================================== fields and members

FIELD_CONCRETE = "material.concrete.grade"
FIELD_IMPERMEABILITY = "durability.impermeability_grade"
FIELD_COVER = "durability.concrete_cover"
FIELD_CUSHION_GRADE = "cushion.concrete.grade"
FIELD_CUSHION_THICKNESS = "cushion.thickness_mm"
FIELD_THICKNESS = QUANTITY_THICKNESS
FIELD_TOP_ELEVATION = QUANTITY_TOP_ELEVATION
FIELD_LEVEL_LOWER = "elevation_range.lower"
FIELD_LEVEL_UPPER = "elevation_range.upper"
FIELD_SECTION = "section"
FIELD_REINFORCEMENT = "reinforcement"
FIELD_MARK = "mark"
FIELD_GRID = "grid"
FIELD_UNIT = "unit_factor"
FIELD_REFERENCE = "reference"

EXPECTED_ATTRIBUTES: Mapping[str, tuple[str, ...]] = {
    "column": (FIELD_SECTION, FIELD_LEVEL_LOWER, FIELD_LEVEL_UPPER, FIELD_REINFORCEMENT, FIELD_CONCRETE),
    "slab": (FIELD_THICKNESS, FIELD_TOP_ELEVATION, FIELD_CONCRETE),
    "foundation_slab": (
        FIELD_THICKNESS, FIELD_TOP_ELEVATION, FIELD_CONCRETE, FIELD_IMPERMEABILITY,
        FIELD_CUSHION_GRADE, FIELD_CUSHION_THICKNESS,
    ),
}
"""Owner decision 6. A missing item is a gap; ``durability.concrete_cover`` waits for batch two."""

MEMBER_COLUMN = "column"
MEMBER_SLAB = "slab"
MEMBER_FOUNDATION = "foundation"
MEMBER_CUSHION = "cushion"
MEMBER_CONSTRUCTIONAL_COLUMN = "constructional_column"

COLUMN_FAMILIES: Mapping[str, tuple[str, tuple[str, ...]]] = {
    "KZ": (MEMBER_COLUMN, ("柱", "框架柱")),
    "LZ": (MEMBER_COLUMN, ("柱", "梁上柱")),
    "GZ": (MEMBER_CONSTRUCTIONAL_COLUMN, ("构造柱",)),
}
"""Mark family → (member type, member words). An unregistered family keeps the type and no words,
so a statement's member words can rule it out by type but never prove it."""

SLAB_WORDS = ("板", "楼板", "现浇板")
ROOF_SLAB_WORDS = ("屋面板",)
CUSHION_WORDS = ("垫层",)
TITLE_PART_NOUNS = (
    "电梯基坑", "电梯井", "电梯机房", "集水坑", "基坑", "地下水池", "水池", "地下室", "筏板", "基础",
    "底板", "顶板", "外墙", "楼梯", "屋面",
)
"""Registered nouns a subject takes from its view and drawing titles (design 4.3, third source)."""

_FAMILY_RE = re.compile(r"^([A-Z]+)")
_ROUND = 3

# =========================================================================== need


@dataclass(frozen=True)
class NeedEnd:
    """One end of a level the subject stands at: a name, a number, or both as written."""

    name: str | None = None
    value_m: float | None = None
    raw: str = ""


@dataclass(frozen=True)
class LevelItem:
    """``lower``..``upper``; ``single`` for one level (both ends the same)."""

    lower: NeedEnd
    upper: NeedEnd
    raw: str = ""
    handles: tuple[str, ...] = ()
    single: bool = False

    def signature(self) -> tuple[Any, ...]:
        return (
            self.single, self.lower.name or "", _rounded(self.lower.value_m), self.upper.name or "", _rounded(self.upper.value_m),
        )


@dataclass(frozen=True)
class LevelNeed:
    """The levels a gap's members stand at: one item for a column, one per distinct top elevation
    for a slab field. ``unknown``: some members stand at a level the reading does not give."""

    items: tuple[LevelItem, ...] = ()
    unknown: bool = False

    def signature(self) -> tuple[Any, ...]:
        return (tuple(item.signature() for item in self.items), self.unknown)


@dataclass(frozen=True)
class GapNeed:
    """What exactly is missing (design 5.1 ``need``). Unused items stay empty.

    ``member_type``/``member_words``: the subject's member type and words (from the mark family,
    the plan, the slab kind); ``part_words``: its mark and registered title nouns; ``drawings``:
    the drawings it is drawn on (their sheet notes count as its own); ``axes``: (orientation,
    (from, to)) when the subject's axis extent is known. ``name``/``end``: a level name to resolve;
    ``scope_texts``: rooms or axis ranges a clause names; ``value``/``number``/``nature``: a value
    whose kind is in question; ``target``/``target_kind``: a pointer's target as written and its
    list kind; ``topics``: what the pointing statement is about.
    """

    member_type: str | None = None
    member_words: tuple[str, ...] = ()
    part_words: tuple[str, ...] = ()
    drawings: tuple[str, ...] = ()
    level: LevelNeed | None = None
    axes: tuple[tuple[str, tuple[str, str]], ...] = ()
    name: str | None = None
    end: str | None = None
    scope_texts: tuple[str, ...] = ()
    value: str | None = None
    number: float | None = None
    nature: str | None = None
    target: str | None = None
    target_kind: str | None = None
    topics: tuple[str, ...] = ()

    def signature(self) -> tuple[Any, ...]:
        return (
            self.member_type or "", self.member_words, self.part_words, self.drawings,
            self.level.signature() if self.level else None, self.axes, self.name or "", self.end or "",
            self.scope_texts, self.value or "", _rounded(self.number), self.nature or "", self.target or "",
            self.target_kind or "", self.topics,
        )


# =========================================================================== subject and evidence


@dataclass(frozen=True)
class SubjectRef:
    """One reader record a gap covers: ``key`` is the reader's own key (instance anchor, row detail
    handle, panel key, mark key, statement id, view key) so a consumer can find the item."""

    kind: str
    drawing_id: str
    view_key: str | None
    key: str
    label: str = ""
    handles: tuple[str, ...] = ()


@dataclass(frozen=True)
class GapSubject:
    kind: str
    drawing_id: str
    formal_number: str
    view_key: str | None
    label: str
    refs: tuple[SubjectRef, ...]

    @property
    def count(self) -> int:
        return len(self.refs)


@dataclass(frozen=True)
class EvidenceRef:
    """A text the reading cites: ``role`` says what it is for the gap (``level``, ``clause``,
    ``mark``, ``value``…); ``value`` the value it states, when it states one."""

    drawing_id: str
    formal_number: str
    handles: tuple[str, ...]
    text: str
    role: str = ""
    value: str | None = None


@dataclass(frozen=True)
class Where:
    """Where the code looks (design 5.1 ``where``). ``route``: ``in_set`` | ``external`` |
    ``no_pointer`` (the sheet has no pointer for it). ``basis``: ``pointer`` | ``registered_rule``
    | ``convention`` | ``none``; ``rules``: the registered rules that will look; ``targets``: formal
    numbers (in set) or the target name as written (external); ``pointer``: the pointer text."""

    route: str = ROUTE_NO_POINTER
    basis: str = "none"
    rules: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()
    pointer: str | None = None


# =========================================================================== resolution records


@dataclass(frozen=True)
class Check:
    """One check of one statement against one subject: ``outcome`` holds | fails | undecidable."""

    name: str
    outcome: str
    reason: str = ""
    detail: str = ""


@dataclass(frozen=True)
class StatementUse:
    """A statement as a resolution uses it. ``applicability``: applies | restricted_elsewhere |
    unknown; ``role``: source | conflicting | related | overridden_default. ``statement_id`` None
    for a text only the sheet's reader cited (no index statement has its handles)."""

    statement_id: str | None
    drawing_id: str
    formal_number: str
    text: str
    handles: tuple[str, ...]
    value: str | None
    value_handle: str | None
    applicability: str
    role: str
    checks: tuple[Check, ...] = ()
    segment: int | None = None
    reason: str = ""


@dataclass(frozen=True)
class Segment:
    """One level piece of a resolved value (design 5.3 ``segments``)."""

    lower: NeedEnd
    upper: NeedEnd
    value: str
    raw: str
    qualifier: str
    statement_ids: tuple[str, ...]
    single: bool = False
    length_m: float | None = None
    basis: str = "level_within"


@dataclass(frozen=True)
class LevelBasis:
    """A level name read as a number by R3 (``主屋面`` → 22.50 from 10/33 ``58AB2``)."""

    name: str
    value_m: float
    rule: str
    sources: tuple[EvidenceRef, ...]


@dataclass(frozen=True)
class Note:
    """A clause a resolution copies along, e.g. ``以建筑做法为准`` next to a source statement."""

    text: str
    drawing_id: str
    formal_number: str
    handles: tuple[str, ...]
    target: str | None = None
    kind: str = "precedence"


@dataclass(frozen=True)
class CrossSheetValue:
    """What X4 writes as ``cross_sheet_value`` (design 5.3); ``status`` resolved | conflict.
    ``value`` is the single value when every segment gives the same one."""

    gap_id: str
    property: str
    status: str
    value: str | None
    segments: tuple[Segment, ...]
    statements: tuple[StatementUse, ...]
    rule: str
    rules: tuple[str, ...]
    checks: tuple[str, ...]
    flags: tuple[str, ...] = ()
    level_basis: tuple[LevelBasis, ...] = ()
    notes: tuple[Note, ...] = ()
    number: float | None = None

    @property
    def occurrences(self) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
        """(drawing_id, formal_number, handles) of every statement listed, in order."""

        return tuple((use.drawing_id, use.formal_number, use.handles) for use in self.statements)


@dataclass(frozen=True)
class Candidate:
    """A statement or level that may fill the gap but is not adopted; ``reason`` says why."""

    statement_id: str | None
    drawing_id: str
    formal_number: str
    text: str
    handles: tuple[str, ...]
    value: str | None
    reason: str
    checks: tuple[Check, ...] = ()


@dataclass(frozen=True)
class External:
    """A target outside this drawing set, named as written (design 5.1 ``external``)."""

    target: str
    drawing_id: str
    formal_number: str
    handles: tuple[str, ...]
    text: str
    basis: str


@dataclass(frozen=True)
class Target:
    """An in-set drawing a pointer or a registered convention leads to."""

    drawing_id: str
    formal_number: str
    basis: str


@dataclass(frozen=True)
class Resolution:
    """How the code settled a gap. ``value`` for resolved_by_rule / conflict when a value is
    involved; ``targets`` for pointers and conventions; ``rules``: every rule consulted."""

    status: str
    rule: str | None
    rules: tuple[str, ...] = ()
    reason: str = ""
    value: CrossSheetValue | None = None
    candidates: tuple[Candidate, ...] = ()
    external: tuple[External, ...] = ()
    targets: tuple[Target, ...] = ()
    notes: tuple[Note, ...] = ()


# =========================================================================== gap


@dataclass(frozen=True)
class Gap:
    gap_id: str
    kind: str
    field: str
    subject: GapSubject
    need: GapNeed
    reason: str
    local_evidence: tuple[EvidenceRef, ...] = ()
    where: Where = field(default_factory=Where)
    origin: str = "rule"
    resolution: Resolution | None = None

    @property
    def count(self) -> int:
        return self.subject.count

    @property
    def lookup(self) -> bool:
        return self.kind in LOOKUP_KINDS

    def with_resolution(self, resolution: Resolution, where: Where | None = None) -> "Gap":
        return replace(self, resolution=resolution, where=where or self.where)


def gap_identity(kind: str, field_name: str, subject_key: Sequence[Any], signature: Sequence[Any]) -> str:
    payload = json.dumps([kind, field_name, list(subject_key), _plain(signature)], ensure_ascii=False, separators=(",", ":"))
    return "gap:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


# =========================================================================== builders


def column_gaps(
    plans: Iterable[ColumnPlanReading],
    schedules: Iterable[ColumnScheduleReading] = (),
    binding: CrossBinding | None = None,
) -> tuple[Gap, ...]:
    """Gaps of column plan instances and column schedule rows.

    Per instance: the concrete grade (never on a column plan), level ends written as names only,
    unlabelled axes, an ambiguous mark; with ``binding``: section and reinforcement taken from
    rows on other drawings (pre-resolved ``existing.cross_bind``), no row at all, and a plan mark
    that differs from the schedule cell's (``value_conflict`` on ``mark``). Per table row: the
    concrete grade, named level ends, the alias conflict. Per plan view: an unproven unit.
    """

    plans = tuple(plans)
    schedules = tuple(schedules)
    formals = {reading.drawing_id: reading.formal_number for reading in (*plans, *schedules)}
    collector = _Collector()
    for plan in plans:
        if plan.status != "read" or not plan.instances:
            continue
        _unit_gap(collector, plan.unit, plan.drawing_id, plan.formal_number, plan.view_key, plan.view_title, "column_plan_view")
        for instance in plan.instances:
            bound = binding.binding_for(instance.anchor, instance.drawing_id) if binding is not None else None
            _instance_gaps(collector, instance, bound, formals)
    for schedule in schedules:
        for row in schedule.rows:
            _row_gaps(collector, row)
    return collector.gaps()


def slab_gaps(readings: Iterable[SlabSheetReading]) -> tuple[Gap, ...]:
    """Gaps of slab fields and panels (per view) and of marked slabs (once per mark).

    Per view: the concrete grade (one gap for the field, every slab panel a ref); top elevations
    the notes give only for named scopes (``value_scoped_only``: no rule reads a slab top from the
    title's level name), only as an architectural level
    (``value_kind_mismatch``), only as a range (``value_kind_mismatch``, nature ``range``), for a
    room the plan does not mark (``scope_unlocated``); unparsed clauses, unproven units and
    rebar texts the reader could not bind. Per marked foundation slab: the checklist of
    ``EXPECTED_ATTRIBUTES["foundation_slab"]``.
    """

    readings = tuple(readings)
    titles = {reading.drawing_id: reading.coverage.title for reading in readings}
    collector = _Collector()
    for reading in readings:
        for view in reading.views:
            _slab_view_gaps(collector, view)
    seen: set[tuple[str, str]] = set()
    for reading in readings:
        for marked in reading.marked:
            key = (marked.drawing_id, marked.mark_key)
            if key in seen:
                continue
            seen.add(key)
            _marked_gaps(collector, marked, titles)
    return collector.gaps()


def merge_gaps(*groups: Iterable[Gap]) -> tuple[Gap, ...]:
    """Gaps of several builders in one deterministic order, each ``gap_id`` once."""

    found: dict[str, Gap] = {}
    for group in groups:
        for gap in group:
            found.setdefault(gap.gap_id, gap)
    return tuple(sorted(found.values(), key=gap_sort_key))


def gap_sort_key(gap: Gap) -> tuple[Any, ...]:
    return (
        gap.subject.formal_number, gap.subject.drawing_id, gap.subject.view_key or "", gap.field, gap.kind,
        json.dumps(_plain(gap.need.signature()), ensure_ascii=False), gap.gap_id,
    )


# --------------------------------------------------------------------------- columns


def _column_member(families: Sequence[str | None]) -> tuple[str | None, tuple[str, ...]]:
    """Member type and words of a column whose mark is of these families (an alias conflict
    gives two): the words all families share, the type when they agree."""

    known = [COLUMN_FAMILIES.get(family or "", (MEMBER_COLUMN, ())) for family in families if family is not None]
    if not known:
        return MEMBER_COLUMN, ()
    types = {member_type for member_type, _ in known}
    words = [word for word in known[0][1] if all(word in other for _, other in known[1:])]
    return (types.pop() if len(types) == 1 else None), tuple(words)


def _family(mark: str | None) -> str | None:
    match = _FAMILY_RE.match((mark or "").strip().upper())
    return match.group(1) if match else None


def _level_need(level: LevelRange | None, handles: Sequence[str]) -> LevelNeed:
    if level is None:
        return LevelNeed(unknown=True)
    item = LevelItem(
        lower=NeedEnd(level.lower.name, level.lower.value_m, level.lower.raw),
        upper=NeedEnd(level.upper.name, level.upper.value_m, level.upper.raw),
        raw=level.raw,
        handles=tuple(level.handles or handles),
        single=level.kind == "at",
    )
    return LevelNeed(items=(item,))


def _instance_gaps(collector: "_Collector", instance: ColumnInstance, bound: ColumnBinding | None,
                   formals: Mapping[str, str]) -> None:
    aliases = bound.alias_conflicts if bound is not None else ()
    families = [instance.mark.family or _family(instance.mark.raw)]
    families.extend(_family(alias.schedule_mark) for alias in aliases if alias.schedule_mark)
    member_type, words = _column_member(families)
    if member_type == MEMBER_CONSTRUCTIONAL_COLUMN:
        return
    label = instance.mark.raw or "?"
    ref = SubjectRef("column_instance", instance.drawing_id, instance.view_key, instance.anchor, label,
                     tuple(dict.fromkeys((instance.anchor, *instance.mark.text_handles))))
    title_handles = tuple(instance.view_title_handles)
    level_evidence = _level_evidence(instance.drawing_id, instance.formal_number, instance.elevation_range, title_handles)
    base = dict(
        subject_kind="column_instance", drawing_id=instance.drawing_id, formal_number=instance.formal_number,
        view_key=instance.view_key, label=instance.view_title or instance.view_key, ref=ref,
    )
    collector.add(
        kind=GAP_VALUE_ABSENT, field_name=FIELD_CONCRETE,
        need=GapNeed(member_type=member_type, member_words=words, drawings=(instance.drawing_id,),
                     level=_level_need(instance.elevation_range, title_handles)),
        reason="not_on_column_plan", evidence=level_evidence,
        where=Where(basis="registered_rule", rules=("R1.concrete_grade_by_level",)), **base,
    )
    _named_end_gaps(collector, instance.elevation_range, level_evidence, base)
    if instance.grid.status == "axes_unlabeled":
        collector.add(kind=GAP_GRID_UNLABELLED, field_name=FIELD_GRID, need=GapNeed(), reason="axes_unlabeled",
                      evidence=(), **base)
    if instance.mark.state == "ambiguous":
        collector.add(
            kind=GAP_BINDING_AMBIGUOUS, field_name=FIELD_MARK, need=GapNeed(), reason="mark_ambiguous",
            evidence=tuple(EvidenceRef(instance.drawing_id, instance.formal_number, (c.handle,), c.raw, "mark", c.raw)
                           for c in instance.mark.candidates),
            **base,
        )
    if bound is None:
        return
    for alias in aliases:
        evidence = [
            EvidenceRef(instance.drawing_id, instance.formal_number, tuple(alias.plan_text_handles), alias.plan_mark,
                        "plan_mark", alias.plan_mark),
        ]
        formal = _formal_of(bound, alias.drawing_id) or formals.get(alias.drawing_id, "")
        if alias.schedule_mark:
            evidence.append(EvidenceRef(alias.drawing_id, formal, tuple(alias.row_handles[:1]),
                                        alias.schedule_mark, "schedule_cell_mark", alias.schedule_mark))
        if alias.header_mark:
            evidence.append(EvidenceRef(alias.drawing_id, formal, tuple(alias.row_handles[1:2]),
                                        alias.header_mark, "schedule_header_mark", alias.header_mark))
        collector.add(
            kind=GAP_VALUE_CONFLICT, field_name=FIELD_MARK,
            need=GapNeed(member_type=member_type, member_words=words, value=alias.plan_mark),
            reason="mark_alias_conflict", evidence=tuple(evidence),
            where=Where(basis="registered_rule", rules=("R2.same_attribute",)), **base,
        )
    _binding_gaps(collector, instance, bound, base)


def _formal_of(bound: ColumnBinding, drawing_id: str) -> str:
    for link in (*bound.rows, *bound.excluded):
        if link.row.drawing_id == drawing_id:
            return link.row.formal_number
    return ""


def _binding_gaps(collector: "_Collector", instance: ColumnInstance, bound: ColumnBinding, base: Mapping[str, Any]) -> None:
    if bound.source == "in_place":
        return
    if bound.source == "table" and bound.rows:
        others = sorted({(link.row.formal_number, link.row.drawing_id) for link in bound.rows
                         if link.row.drawing_id != instance.drawing_id})
        if not others:
            return
        targets = tuple(Target(drawing_id, formal, "mark_convention") for formal, drawing_id in others)
        resolution = Resolution(
            status=STATUS_RESOLVED, rule="existing.cross_bind", rules=("existing.cross_bind",),
            reason="bound_by_mark_to_schedule_rows", targets=targets,
        )
        where = Where(route=ROUTE_IN_SET, basis="convention", rules=("existing.cross_bind",),
                      targets=tuple(formal for formal, _ in others))
        for field_name in (FIELD_SECTION, FIELD_REINFORCEMENT):
            collector.add(kind=GAP_VALUE_ABSENT, field_name=field_name, need=GapNeed(target="column_schedule"),
                          reason="schedule_on_other_drawing", evidence=(), where=where, resolution=resolution, **base)
        return
    reason = ",".join(bound.reasons) or "no_schedule_row"
    for field_name in (FIELD_SECTION, FIELD_REINFORCEMENT):
        collector.add(kind=GAP_VALUE_ABSENT, field_name=field_name, need=GapNeed(target="column_schedule"),
                      reason=reason, evidence=(), **base)


def _row_gaps(collector: "_Collector", row: ScheduleRow) -> None:
    families = [row.mark_family or _family(row.mark)]
    if row.alias_conflict and row.header_mark:
        families.append(_family(row.header_mark))
    member_type, words = _column_member(families)
    if member_type == MEMBER_CONSTRUCTIONAL_COLUMN:
        return
    anchor = row.detail_handle or row.mark_handle or ""
    level_raw = row.elevation.raw if row.elevation else ""
    ref = SubjectRef("column_schedule_row", row.drawing_id, row.view_key, anchor, f"{row.mark or '?'} {level_raw}".strip(),
                     tuple(h for h in (anchor, row.mark_handle) if h))
    text_handles = (row.elevation_text.handle,) if row.elevation_text is not None else ()
    level_evidence = _level_evidence(row.drawing_id, row.formal_number, row.elevation, text_handles)
    base = dict(
        subject_kind="column_schedule_row", drawing_id=row.drawing_id, formal_number=row.formal_number,
        view_key=row.view_key, label=row.view_title or row.view_key, ref=ref,
    )
    collector.add(
        kind=GAP_VALUE_ABSENT, field_name=FIELD_CONCRETE,
        need=GapNeed(member_type=member_type, member_words=words, drawings=(row.drawing_id,),
                     level=_level_need(row.elevation, text_handles)),
        reason="not_in_column_schedule", evidence=level_evidence,
        where=Where(basis="registered_rule", rules=("R1.concrete_grade_by_level",)), **base,
    )
    _named_end_gaps(collector, row.elevation, level_evidence, base)
    if row.alias_conflict:
        evidence = (
            EvidenceRef(row.drawing_id, row.formal_number, (row.mark_handle,) if row.mark_handle else (), row.mark or "",
                        "schedule_cell_mark", row.mark),
            EvidenceRef(row.drawing_id, row.formal_number, tuple(row.header_handles), row.header_mark or "",
                        "schedule_header_mark", row.header_mark),
        )
        collector.add(
            kind=GAP_VALUE_CONFLICT, field_name=FIELD_MARK,
            need=GapNeed(member_type=member_type, member_words=words, value=row.mark),
            reason="mark_alias_conflict", evidence=evidence,
            where=Where(basis="registered_rule", rules=("R2.same_attribute",)), **base,
        )


def _named_end_gaps(collector: "_Collector", level: LevelRange | None, evidence: tuple[EvidenceRef, ...],
                    base: Mapping[str, Any]) -> None:
    if level is None:
        return
    ends = [("lower", level.lower)] if level.kind == "at" else [("lower", level.lower), ("upper", level.upper)]
    for end_name, end in ends:
        if end.name and end.value_m is None:
            collector.add(
                kind=GAP_NAME_UNRESOLVED, field_name=FIELD_LEVEL_LOWER if end_name == "lower" else FIELD_LEVEL_UPPER,
                need=GapNeed(name=end.name, end=end_name), reason="level_name_without_number", evidence=evidence,
                where=Where(basis="registered_rule", rules=("R3.named_level",)), **base,
            )


def _level_evidence(drawing_id: str, formal_number: str, level: LevelRange | None, handles: Sequence[str]) -> tuple[EvidenceRef, ...]:
    if level is None:
        return ()
    return (EvidenceRef(drawing_id, formal_number, tuple(level.handles or handles), level.raw, "level"),)


def _unit_gap(collector: "_Collector", unit: UnitFactor | None, drawing_id: str, formal_number: str, view_key: str,
              label: str | None, subject_kind: str) -> None:
    if unit is None:
        return
    ref = SubjectRef(subject_kind, drawing_id, view_key, view_key, label or view_key)
    base = dict(subject_kind=subject_kind, drawing_id=drawing_id, formal_number=formal_number, view_key=view_key,
                label=label or view_key, ref=ref)
    if unit.peer is not None:
        peer = unit.peer
        resolution = Resolution(
            status=STATUS_RESOLVED, rule="existing.project_unit_factor", rules=("existing.project_unit_factor",),
            reason="unit_borrowed_from_same_level_grid",
            targets=(Target(peer.drawing_id, peer.formal_number or "", "same_level_grid"),),
        )
        collector.add(
            kind=GAP_UNIT_UNPROVEN, field_name=FIELD_UNIT, need=GapNeed(), reason="no_scale_text",
            evidence=(), resolution=resolution,
            where=Where(route=ROUTE_IN_SET, basis="convention", rules=("existing.project_unit_factor",),
                        targets=(peer.formal_number or peer.drawing_id,)),
            **base,
        )
    elif not unit.proven:
        collector.add(kind=GAP_UNIT_UNPROVEN, field_name=FIELD_UNIT, need=GapNeed(),
                      reason=",".join(unit.reasons) or unit.status, evidence=(), **base)


# --------------------------------------------------------------------------- slabs


def _slab_view_gaps(collector: "_Collector", view: SlabViewReading) -> None:
    slab_field, faces = view.field, view.faces
    drawing_id, formal_number, view_key = slab_field.drawing_id, slab_field.formal_number, slab_field.view_key
    title = slab_field.title.text if slab_field.title else (view.coverage.title or view_key)
    panels = [panel for panel in faces.panels if panel.classification.value != "void"]
    field_ref = SubjectRef("slab_field", drawing_id, view_key, view_key, title)
    refs = [SubjectRef("slab_panel", drawing_id, view_key, panel.key, panel.key) for panel in panels] or [field_ref]
    kind = "slab_panel" if panels else "slab_field"

    def base(ref: SubjectRef, subject_kind: str = kind) -> dict[str, Any]:
        return dict(subject_kind=subject_kind, drawing_id=drawing_id, formal_number=formal_number, view_key=view_key,
                    label=title, ref=ref)

    words = SLAB_WORDS + (ROOF_SLAB_WORDS if "屋面" in (title or "") else ())
    level = _slab_level(slab_field)
    level_evidence = tuple(
        EvidenceRef(drawing_id, formal_number, item.handles, item.raw, "level") for item in level.items if item.handles
    )
    for ref in refs:
        collector.add(
            kind=GAP_VALUE_ABSENT, field_name=FIELD_CONCRETE,
            need=GapNeed(member_type=MEMBER_SLAB, member_words=words, drawings=(drawing_id,), level=level),
            reason="not_on_slab_plan", evidence=level_evidence,
            where=Where(basis="registered_rule", rules=("R1.concrete_grade_by_level",)), **base(ref),
        )
    exceptions = {tuple(item.handles): item for item in slab_field.exceptions}
    missing = {item.quantity: item for item in slab_field.missing}
    for panel in panels or ():
        ref = SubjectRef("slab_panel", drawing_id, view_key, panel.key, panel.key)
        for value in (panel.thickness, panel.top_elevation):
            _panel_value_gaps(collector, value, slab_field, exceptions, missing, base(ref))
    if not panels:
        for quantity, item in missing.items():
            _missing_gap(collector, quantity, item.reason, item.handles, slab_field, base(field_ref, "slab_field"))
    _unit_gap(collector, faces.unit, drawing_id, formal_number, view_key, title, "slab_plan_view")
    coverage = view.coverage
    loose = tuple(dict.fromkeys((*coverage.ambiguous_rebar, *coverage.unbound_rebar)))
    if loose:
        collector.add(
            kind=GAP_BINDING_AMBIGUOUS, field_name=FIELD_REINFORCEMENT, need=GapNeed(), reason="rebar_text_unbound",
            evidence=(EvidenceRef(drawing_id, formal_number, loose, "", "rebar_text"),),
            **base(field_ref, "slab_field"),
        )


def _slab_level(slab_field: SlabField) -> LevelNeed:
    """The top elevations a field's slabs stand at: the default and every applicable exception
    (a room or axis exception may hold for some panels), else the title's level. ``unknown`` when
    some panels have only an architectural level or none at all."""

    items: list[LevelItem] = []
    unknown = False
    default = slab_field.default_top_elevation
    if default is not None:
        if default.elevation_kind in APPLICABLE_ELEVATION_KINDS:
            items.append(_note_item(default.low, default.high, default.raw, default.handles))
        else:
            unknown = True
    for exception in slab_field.exceptions:
        if exception.quantity != QUANTITY_TOP_ELEVATION:
            continue
        if exception.applies:
            items.append(_note_item(exception.low, exception.high, exception.raw, exception.handles))
        else:
            unknown = True
    if any(item.quantity == QUANTITY_TOP_ELEVATION for item in slab_field.missing):
        unknown = True
    if not items and slab_field.title is not None and slab_field.title.level is not None:
        level = slab_field.title.level
        items.append(LevelItem(
            lower=NeedEnd(level.lower.name, level.lower.value_m, level.lower.raw),
            upper=NeedEnd(level.upper.name, level.upper.value_m, level.upper.raw),
            raw=level.raw, handles=tuple(slab_field.title.handles), single=level.kind == "at",
        ))
    elif not items:
        unknown = True
    unique: dict[tuple[Any, ...], LevelItem] = {}
    for item in items:
        unique.setdefault(item.signature(), item)
    ordered = sorted(unique.values(), key=lambda item: (item.lower.value_m is None, item.lower.value_m or 0.0, item.raw))
    return LevelNeed(items=tuple(ordered), unknown=unknown)


def _note_item(low: float, high: float, raw: str, handles: Sequence[str]) -> LevelItem:
    single = abs(high - low) < 0.0005
    return LevelItem(lower=NeedEnd(None, low, raw), upper=NeedEnd(None, high, raw), raw=raw, handles=tuple(handles), single=single)


def _panel_value_gaps(collector: "_Collector", value, slab_field: SlabField, exceptions: Mapping[tuple[str, ...], Any],
                      missing: Mapping[str, Any], base: Mapping[str, Any]) -> None:
    drawing_id, formal_number = slab_field.drawing_id, slab_field.formal_number
    for pending in value.pending:
        exception = exceptions.get(tuple(pending.handles))
        evidence = (EvidenceRef(drawing_id, formal_number, tuple(pending.handles), pending.raw, "clause",
                                exception.value_raw if exception is not None else None),)
        if pending.reason == "scope_unlocated":
            scope = tuple(exception.scope_texts) if exception is not None else ()
            collector.add(
                kind=GAP_SCOPE_UNLOCATED, field_name=value.quantity, need=GapNeed(scope_texts=scope),
                reason="room_not_marked_on_plan", evidence=evidence,
                where=Where(basis="registered_rule", rules=("R4.room_extent",)), **base,
            )
        elif pending.reason == "axis_range_unlocated":
            scope = (exception.scope_text,) if exception is not None else ()
            collector.add(kind=GAP_SCOPE_UNLOCATED, field_name=value.quantity, need=GapNeed(scope_texts=scope),
                          reason="axis_range_unlocated", evidence=evidence, **base)
        elif pending.reason == "not_structural_elevation":
            collector.add(
                kind=GAP_VALUE_KIND_MISMATCH, field_name=value.quantity,
                need=GapNeed(value=exception.value_raw if exception is not None else None,
                             number=exception.value if exception is not None else None,
                             nature=exception.elevation_kind if exception is not None else None,
                             scope_texts=(exception.scope_text,) if exception is not None else ()),
                reason="not_structural_elevation", evidence=evidence,
                where=Where(basis="registered_rule", rules=("R3.level_nature_candidates",)), **base,
            )
        elif pending.reason == "partial_overlap":
            collector.add(kind=GAP_BINDING_AMBIGUOUS, field_name=value.quantity, need=GapNeed(),
                          reason="panel_straddles_axis_range", evidence=evidence, **base)
        elif pending.reason == "unparsed_clauses_present":
            collector.add(kind=GAP_CLAUSE_UNPARSED, field_name=value.quantity, need=GapNeed(),
                          reason="unparsed_clauses_present", evidence=evidence, **base)
    if value.basis == "missing" and value.reason not in (None, "classification_unresolved", "void"):
        if not any(p.reason == "not_structural_elevation" for p in value.pending):
            _missing_gap(collector, value.quantity, value.reason, missing[value.quantity].handles if value.quantity in missing else (),
                         slab_field, base)
    elif value.basis == "conflict":
        evidence = tuple(
            EvidenceRef(drawing_id, formal_number, tuple(handles), "", "value", None if number is None else f"{number:g}")
            for number, _, handles in value.candidates
        )
        collector.add(kind=GAP_VALUE_CONFLICT, field_name=value.quantity, need=GapNeed(), reason=value.reason or "conflict",
                      evidence=evidence, **base)
    elif value.basis == "sheet_note_default" and value.low is not None and value.high is not None and value.high - value.low > 0.0005:
        collector.add(
            kind=GAP_VALUE_KIND_MISMATCH, field_name=value.quantity,
            need=GapNeed(value=value.raw, nature="range"), reason="value_is_a_range",
            evidence=(EvidenceRef(drawing_id, formal_number, tuple(value.handles), value.raw or "", "value", value.raw),),
            where=Where(basis="registered_rule", rules=("R3.level_nature_candidates",)), **base,
        )


def _missing_gap(collector: "_Collector", quantity: str, reason: str | None, handles: Sequence[str],
                 slab_field: SlabField, base: Mapping[str, Any]) -> None:
    evidence = (EvidenceRef(slab_field.drawing_id, slab_field.formal_number, tuple(handles), "", "clause"),) if handles else ()
    if reason == "only_scoped_clauses":
        collector.add(kind=GAP_VALUE_SCOPED_ONLY, field_name=quantity, need=GapNeed(), reason=reason, evidence=evidence, **base)
    elif reason == "not_structural_elevation":
        collector.add(kind=GAP_VALUE_KIND_MISMATCH, field_name=quantity, need=GapNeed(nature="architectural"),
                      reason=reason, evidence=evidence,
                      where=Where(basis="registered_rule", rules=("R3.level_nature_candidates",)), **base)
    elif reason == "conflicting_defaults":
        collector.add(kind=GAP_VALUE_CONFLICT, field_name=quantity, need=GapNeed(), reason=reason, evidence=evidence, **base)
    elif reason == "clause_unparsed":
        collector.add(kind=GAP_CLAUSE_UNPARSED, field_name=quantity, need=GapNeed(), reason=reason, evidence=evidence, **base)
    else:
        collector.add(kind=GAP_VALUE_ABSENT, field_name=quantity, need=GapNeed(), reason=reason or "no_clause",
                      evidence=evidence, **base)


# --------------------------------------------------------------------------- marked slabs

_MARKED_FIELDS = (
    (FIELD_CONCRETE, "concrete"),
    (FIELD_IMPERMEABILITY, "impermeability"),
    (FIELD_THICKNESS, "thickness"),
    (FIELD_TOP_ELEVATION, "top_elevation"),
)


def _marked_gaps(collector: "_Collector", marked: MarkedSlab, titles: Mapping[str, str]) -> None:
    if marked.slab_kind != "raft":
        return
    drawings = tuple(dict.fromkeys((marked.drawing_id, *(occurrence.drawing_id for occurrence in marked.occurrences))))
    nouns: list[str] = []
    for drawing_id in drawings:
        title = titles.get(drawing_id) or ""
        nouns.extend(noun for noun in TITLE_PART_NOUNS if noun in title)
    family_words = tuple(SUBJECT_WORDS.get(marked.slab_kind, ()))
    part_words = tuple(dict.fromkeys((marked.mark, *family_words, *nouns)))
    level = _marked_level(marked)
    axes: tuple[tuple[str, tuple[str, str]], ...] = ()
    if marked.grid is not None and marked.grid.x and marked.grid.y:
        axes = (("x", tuple(marked.grid.x)), ("y", tuple(marked.grid.y)))
    ref = SubjectRef("marked_slab", marked.drawing_id, marked.view_key, marked.mark_key, marked.mark,
                     (marked.mark_handle,))
    base = dict(subject_kind="marked_slab", drawing_id=marked.drawing_id, formal_number=marked.formal_number,
                view_key=marked.view_key, label=marked.mark, ref=ref)
    need = GapNeed(member_type=MEMBER_FOUNDATION, member_words=family_words, part_words=part_words,
                   drawings=drawings, level=level, axes=axes)
    where = Where(basis="registered_rule", rules=("R2.same_attribute",))
    for field_name, attribute in _MARKED_FIELDS:
        value: MarkedValue = getattr(marked, attribute)
        evidence = _marked_evidence(marked, value)
        if value.status == "missing":
            kind, reason = GAP_VALUE_ABSENT, value.reason or "not_stated_on_subject_sheets"
        elif value.status == "conflict":
            kind, reason = GAP_VALUE_CONFLICT, "subject_sheets_disagree"
        elif field_name in (FIELD_CONCRETE, FIELD_IMPERMEABILITY):
            kind, reason = GAP_VALUE_CROSS_CHECK, "stated_on_subject_sheets"
        else:
            continue
        collector.add(kind=kind, field_name=field_name, need=need, reason=reason, evidence=evidence, where=where, **base)
    cushion = replace(need, member_type=MEMBER_CUSHION, member_words=CUSHION_WORDS)
    for field_name in (FIELD_CUSHION_GRADE, FIELD_CUSHION_THICKNESS):
        collector.add(kind=GAP_VALUE_ABSENT, field_name=field_name, need=cushion, reason="cushion_not_read_by_marked_slab",
                      evidence=(), where=where, **base)


def _marked_level(marked: MarkedSlab) -> LevelNeed:
    bottom, top = marked.bottom_elevation, marked.top_elevation
    low = bottom.value if isinstance(bottom.value, (int, float)) else None
    high = top.value if isinstance(top.value, (int, float)) else None
    handles = tuple(dict.fromkeys((*bottom.handles, *top.handles)))
    if low is None and high is None:
        return LevelNeed(unknown=True)
    if low is None or high is None:
        value = low if low is not None else high
        end = NeedEnd(None, float(value), str(value))
        return LevelNeed(items=(LevelItem(end, end, raw=str(value), handles=handles, single=True),))
    raw = f"{bottom.raw or low} ~ {top.raw or high}"
    return LevelNeed(items=(LevelItem(NeedEnd(None, float(low), bottom.raw or ""), NeedEnd(None, float(high), top.raw or ""),
                                      raw=raw, handles=handles),))


def _marked_evidence(marked: MarkedSlab, value: MarkedValue) -> tuple[EvidenceRef, ...]:
    formal = {marked.drawing_id: marked.formal_number}
    formal.update({occurrence.drawing_id: occurrence.formal_number for occurrence in marked.occurrences})
    found: list[EvidenceRef] = []
    if value.handles and value.drawing_id:
        found.append(EvidenceRef(value.drawing_id, formal.get(value.drawing_id, ""), tuple(value.handles), value.raw or "",
                                 "value", None if value.value is None else str(value.value)))
    for statement, role in [(item, "corroboration") for item in value.corroboration] + [(item, "conflict") for item in value.conflicts]:
        found.append(EvidenceRef(statement.drawing_id, formal.get(statement.drawing_id, ""), tuple(statement.handles),
                                 statement.raw, role, str(statement.value)))
    unique: dict[tuple[str, tuple[str, ...], str], EvidenceRef] = {}
    for item in found:
        unique.setdefault((item.drawing_id, item.handles, item.value or ""), item)
    return tuple(unique.values())


# =========================================================================== collector


class _Collector:
    """Aggregates gap drafts per (kind, field, subject kind, drawing, view, need signature)."""

    def __init__(self) -> None:
        self._drafts: dict[tuple[Any, ...], dict[str, Any]] = {}

    def add(self, *, kind: str, field_name: str, subject_kind: str, drawing_id: str, formal_number: str,
            view_key: str | None, label: str, ref: SubjectRef, need: GapNeed, reason: str,
            evidence: Sequence[EvidenceRef] = (), where: Where | None = None, resolution: Resolution | None = None) -> None:
        signature = need.signature()
        subject_key = (subject_kind, drawing_id, view_key or "", ref.key if subject_kind in _SINGLE_SUBJECTS else "")
        key = (kind, field_name, subject_key, json.dumps(_plain(signature), ensure_ascii=False))
        draft = self._drafts.get(key)
        if draft is None:
            self._drafts[key] = dict(
                kind=kind, field_name=field_name, subject_kind=subject_kind, drawing_id=drawing_id,
                formal_number=formal_number, view_key=view_key, label=label, need=need, reasons=[reason],
                refs={ref.key: ref}, evidence=list(evidence), where=where or Where(), resolution=resolution,
                subject_key=subject_key,
            )
            return
        draft["refs"].setdefault(ref.key, ref)
        if reason not in draft["reasons"]:
            draft["reasons"].append(reason)
        for item in evidence:
            if item not in draft["evidence"]:
                draft["evidence"].append(item)

    def gaps(self) -> tuple[Gap, ...]:
        found = []
        for draft in self._drafts.values():
            refs = tuple(sorted(draft["refs"].values(), key=lambda ref: (ref.drawing_id, ref.view_key or "", ref.key)))
            subject = GapSubject(draft["subject_kind"], draft["drawing_id"], draft["formal_number"], draft["view_key"],
                                 draft["label"], refs)
            gap_id = gap_identity(draft["kind"], draft["field_name"], draft["subject_key"], draft["need"].signature())
            found.append(Gap(
                gap_id=gap_id, kind=draft["kind"], field=draft["field_name"], subject=subject, need=draft["need"],
                reason=",".join(sorted(draft["reasons"])), local_evidence=tuple(draft["evidence"]), where=draft["where"],
                resolution=draft["resolution"],
            ))
        return tuple(sorted(found, key=gap_sort_key))


_SINGLE_SUBJECTS = frozenset({"marked_slab", "statement"})
"""Subject kinds whose gaps never aggregate across records (one mark, one statement)."""


def statement_gap(*, kind: str, field_name: str, statement_id: str, drawing_id: str, formal_number: str,
                  view_key: str | None, label: str, need: GapNeed, reason: str, evidence: Sequence[EvidenceRef],
                  where: Where) -> Gap:
    """A gap whose subject is one index statement (a pointer, design 甲5/丙4/丙5)."""

    collector = _Collector()
    ref = SubjectRef("statement", drawing_id, view_key, statement_id, label, tuple(h for e in evidence for h in e.handles))
    collector.add(kind=kind, field_name=field_name, subject_kind="statement", drawing_id=drawing_id,
                  formal_number=formal_number, view_key=view_key, label=label, ref=ref, need=need, reason=reason,
                  evidence=evidence, where=where)
    return collector.gaps()[0]


# =========================================================================== dict forms


def gap_dict(gap: Gap) -> dict[str, Any]:
    """JSON form (design 5.1) plus ``count``, ``lookup`` and the reader refs X4 maps to items."""

    return {
        "gap_id": gap.gap_id,
        "kind": gap.kind,
        "field": gap.field,
        "subject": {
            "kind": gap.subject.kind, "drawing_id": gap.subject.drawing_id, "formal_number": gap.subject.formal_number,
            "view_key": gap.subject.view_key, "label": gap.subject.label, "count": gap.subject.count,
            "refs": [_plain(ref) for ref in gap.subject.refs],
        },
        "need": _need_dict(gap.need),
        "reason": gap.reason,
        "local_evidence": [_plain(item) for item in gap.local_evidence],
        "where": _plain(gap.where),
        "origin": gap.origin,
        "count": gap.count,
        "lookup": gap.lookup,
        "resolution": resolution_dict(gap.resolution) if gap.resolution is not None else None,
    }


def resolution_dict(resolution: Resolution) -> dict[str, Any]:
    return {
        "status": resolution.status,
        "rule": resolution.rule,
        "rules": list(resolution.rules),
        "reason": resolution.reason,
        "value_ref": None,
        "value": cross_sheet_value_dict(resolution.value) if resolution.value is not None else None,
        "candidates": [_plain(item) for item in resolution.candidates],
        "external": [_plain(item) for item in resolution.external],
        "targets": [_plain(item) for item in resolution.targets],
        "notes": [_plain(item) for item in resolution.notes],
    }


def cross_sheet_value_dict(value: CrossSheetValue) -> dict[str, Any]:
    """The ``cross_sheet_value`` fact value of design 5.3 without what X4 adds (``stable_key``,
    ``scope``, ``source`` and boxes)."""

    return {
        "gap_id": value.gap_id,
        "property": value.property,
        "status": "resolved" if value.status == STATUS_RESOLVED else value.status,
        "value": value.value,
        "number": value.number,
        "segments": [
            {
                "level": {"lower": _plain(item.lower), "upper": _plain(item.upper), "single": item.single},
                "value": item.value, "raw": item.raw, "qualifier": item.qualifier,
                "statement_id": item.statement_ids[0] if item.statement_ids else None,
                "statement_ids": list(item.statement_ids), "length_m": item.length_m, "basis": item.basis,
            }
            for item in value.segments
        ],
        "statements": [
            {
                "statement_id": use.statement_id, "drawing_id": use.drawing_id, "formal_number": use.formal_number,
                "text": use.text, "handles": list(use.handles), "value": use.value, "value_handle": use.value_handle,
                "applicability": use.applicability, "role": use.role, "segment": use.segment, "reason": use.reason,
                "checks": [_plain(check) for check in use.checks],
            }
            for use in value.statements
        ],
        "rule": value.rule,
        "rules": list(value.rules),
        "checks": list(value.checks),
        "flags": list(value.flags),
        "provenance": "cross_sheet",
        "level_basis": [_plain(item) for item in value.level_basis],
        "notes": [_plain(item) for item in value.notes],
        "occurrences": [
            {"drawing_id": drawing_id, "formal_number": formal, "handles": list(handles)}
            for drawing_id, formal, handles in value.occurrences
        ],
    }


def _need_dict(need: GapNeed) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, item in _plain(need).items():
        if item in (None, "", [], ()):
            continue
        out[key] = item
    return out


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(float(value), _ROUND)


def _plain(item: Any) -> Any:
    if hasattr(item, "__dataclass_fields__"):
        return {name: _plain(getattr(item, name)) for name in item.__dataclass_fields__}
    if isinstance(item, Mapping):
        return {str(key): _plain(value) for key, value in item.items()}
    if isinstance(item, (list, tuple)):
        return [_plain(value) for value in item]
    if isinstance(item, (set, frozenset)):
        return sorted(_plain(value) for value in item)
    if isinstance(item, float):
        return round(item, 6)
    return item


__all__ = [
    "APPLICABILITY_UNKNOWN",
    "APPLIES",
    "CHECK_FAILS",
    "CHECK_HOLDS",
    "CHECK_UNDECIDABLE",
    "COLUMN_FAMILIES",
    "CUSHION_WORDS",
    "DEFERRED_KINDS",
    "EXPECTED_ATTRIBUTES",
    "FIELD_CONCRETE",
    "FIELD_COVER",
    "FIELD_CUSHION_GRADE",
    "FIELD_CUSHION_THICKNESS",
    "FIELD_GRID",
    "FIELD_IMPERMEABILITY",
    "FIELD_LEVEL_LOWER",
    "FIELD_LEVEL_UPPER",
    "FIELD_MARK",
    "FIELD_REFERENCE",
    "FIELD_REINFORCEMENT",
    "FIELD_SECTION",
    "FIELD_THICKNESS",
    "FIELD_TOP_ELEVATION",
    "FIELD_UNIT",
    "GAP_BINDING_AMBIGUOUS",
    "GAP_CLAUSE_UNPARSED",
    "GAP_GRID_UNLABELLED",
    "GAP_KINDS",
    "GAP_NAME_UNRESOLVED",
    "GAP_REFERENCE_EXPLICIT",
    "GAP_SCOPE_UNLOCATED",
    "GAP_TEXT_INCOMPLETE",
    "GAP_UNIT_UNPROVEN",
    "GAP_VALUE_ABSENT",
    "GAP_VALUE_CONFLICT",
    "GAP_VALUE_CROSS_CHECK",
    "GAP_VALUE_DOUBTFUL",
    "GAP_VALUE_KIND_MISMATCH",
    "GAP_VALUE_SCOPED_ONLY",
    "LOOKUP_KINDS",
    "MEMBER_COLUMN",
    "MEMBER_CONSTRUCTIONAL_COLUMN",
    "MEMBER_CUSHION",
    "MEMBER_FOUNDATION",
    "MEMBER_SLAB",
    "MODEL_ONLY_KINDS",
    "NO_LOOKUP_KINDS",
    "REASON_AMBIGUOUS",
    "REASON_CONFLICTS",
    "REASON_KIND_MISMATCH",
    "REASON_LEVEL_MISMATCH",
    "REASON_MEMBER_MISMATCH",
    "REASON_QUALIFIER",
    "RESOLUTION_STATUSES",
    "RESTRICTED_ELSEWHERE",
    "ROLE_CONFLICTING",
    "ROLE_OVERRIDDEN_DEFAULT",
    "ROLE_RELATED",
    "ROLE_SOURCE",
    "ROUTE_EXTERNAL",
    "ROUTE_IN_SET",
    "ROUTE_NO_POINTER",
    "SLAB_WORDS",
    "STATUS_CANDIDATES",
    "STATUS_CONFLICT",
    "STATUS_NOT_IN_SET",
    "STATUS_NOT_STATED",
    "STATUS_RESOLVED",
    "STATUS_UNRESOLVED",
    "TITLE_PART_NOUNS",
    "Candidate",
    "Check",
    "CrossSheetValue",
    "EvidenceRef",
    "External",
    "Gap",
    "GapNeed",
    "GapSubject",
    "LevelBasis",
    "LevelItem",
    "LevelNeed",
    "NeedEnd",
    "Note",
    "Resolution",
    "Segment",
    "StatementUse",
    "SubjectRef",
    "Target",
    "Where",
    "column_gaps",
    "cross_sheet_value_dict",
    "gap_dict",
    "gap_identity",
    "gap_sort_key",
    "merge_gaps",
    "resolution_dict",
    "slab_gaps",
    "statement_gap",
]
