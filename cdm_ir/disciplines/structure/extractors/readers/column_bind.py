"""Cross-binding of plan column instances with schedule rows (design §4.3).

Pipeline::

    plans     = [read_column_plan(view, port=port) for view in plan_views]
    schedules = [read_column_schedule(view) for view in schedule_views]
    instances = [i for reading in plans for i in reading.instances]
    rows      = [r for s in schedules for r in s.rows] + [r for p in plans for r in inline_rows(p)]
    result    = cross_bind(instances, rows)
    for binding in result.bindings:
        binding.section_agreement     # agree / conflict / partial / no_schedule / mark_alias_conflict / not_compared
        binding.rows                  # RowLink(row, relation, section_match) for every same-mark row not proven disjoint
        binding.excluded              # the same-mark rows proven disjoint, with the relation that excluded them
        binding.confidence_class      # high / medium / low (design §3.2)
    runs = group_column_runs(instances, building="main")

Rules
-----
* Rows of an instance: same mark key, range not proven disjoint. A view that carries its
  own in-place section annotations (``section_on_plan`` rows, 33/33) binds only to
  those rows of the same view, never to the project's tables.
* Range overlap (``column_plan.relate_ranges``) is three-valued: ``overlap``,
  ``disjoint`` (ranges that only touch are disjoint) or ``undetermined``. Numbers written
  high to low are swapped. Equal names compare equal; names are never matched to other
  names (楼梯屋面 ≠ 楼电梯屋面). Within one mark a range's order bounds its named end
  (``基础顶面 - (-0.050)`` → 基础顶面 < -0.050): a mark is a type placed at many
  positions and each of its rows applies at every one of them, so the bound holds at
  the instance's position too.
* Joint (``JOINT_TOLERANCE_M`` = 0.1 m, the same parameter as ``schedule_continuity``):
  an end of the plan range and an end of a row range less than 0.1 m apart are one level
  only when one of the two is a name written with its number (22.450 against
  主屋面(22.500)) and neither range is itself 0.1 m or shorter. Plain numbers are never
  joined, so a real overlap of numbers stays an overlap.
* Borrowed numbers: only when the rules above leave a relation open, a bare name takes
  the number written next to the same name on its own drawing: in a range without an
  axis scope (all such numbers on that drawing must agree), or in a range whose axis
  scope (``9-10轴``) contains the instance's axes. Never across drawings; a name that is
  unknown in the relation (see ``column_plan.relate_ranges``) borrows nothing.
* ``section_agreement`` compares outline size × unit factor with each linked row's
  section: ``agree`` (all linked rows equal; a 90° turn also counts, flagged
  ``section_rotated_90``), ``partial`` (the schedule changes section inside the plan's
  range and the outline matches only some segments), ``conflict`` (none equal),
  ``no_schedule``, ``mark_alias_conflict`` (no row under the plan's mark, but a table
  column headed with it whose cell says another mark: F2, reported and never merged) or
  ``not_compared`` (mark not bound, unit not proven, or an enlarged in-place drawing).
* ``confidence_class``: ``high`` = bound, scale proven, every linked row equal (not
  turned) with at least one proven overlap, no linked row of undetermined range whose
  section, longitudinal bars, stirrups or side bars no proven row has
  (``undetermined_row_differs:<field>``), and no relation of the binding (linked or
  excluded) decided by the joint or a borrowed number; ``medium`` = bound but the
  cross-check is not proven that way (``reasons`` says why); ``low`` = ambiguous,
  unlabeled, conflict, partial or alias conflict.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from .column_plan import (
    BOUND_STATES,
    JOINT_TOLERANCE_M,
    LEVEL_TOLERANCE_M,
    SECTION_TOLERANCE_MM,
    ColumnInstance,
    LevelBound,
    NamedLevel,
    RangeRelation,
    level_bounds,
    named_levels,
    relate_ranges,
)
from .column_schedule import STYLE_SECTION_DETAIL, STYLE_SECTION_ON_PLAN, ScheduleRow
from .levels import LevelRange

RUN_TOLERANCE_MM = 0.0
RUN_SIDE_TOLERANCE_MM = 1.0

AGREE = "agree"
CONFLICT = "conflict"
PARTIAL = "partial"
NO_SCHEDULE = "no_schedule"
MARK_ALIAS_CONFLICT = "mark_alias_conflict"
NOT_COMPARED = "not_compared"

_Bound = LevelBound


# --------------------------------------------------------------------------- level relations


def symbol_bounds(ranges: Iterable[LevelRange | None]) -> dict[str, LevelBound]:
    """Limits on bare level names implied by range order; see ``column_plan.level_bounds``."""

    return level_bounds(ranges)


def range_relation(
    a: LevelRange | None,
    b: LevelRange | None,
    *,
    named: Mapping[str, NamedLevel] | None = None,
    symbols: Mapping[str, LevelBound] | None = None,
    named_b: Mapping[str, NamedLevel] | None = None,
    joint_tolerance_m: float | None = JOINT_TOLERANCE_M,
) -> RangeRelation:
    """Three-valued overlap of a plan range ``a`` and a schedule range ``b`` (``column_plan.relate_ranges``).

    ``named``: numbers a bare name of ``a`` may borrow, and of ``b`` too unless ``named_b``
    is given; ``symbols``: limits on names from sibling ranges (the two ranges' own order
    is always added).
    """

    return relate_ranges(
        a, b, named_a=named, named_b=named if named_b is None else named_b, bounds=symbols,
        joint_tolerance_m=joint_tolerance_m,
    )


_SCOPE_RE = re.compile(r"^\s*([0-9]{1,3}|[A-Za-z])\s*-\s*([0-9]{1,3}|[A-Za-z])\s*轴\s*$")


def _axis_rank(label: str | None) -> tuple[str, float] | None:
    if not label:
        return None
    if label.isdigit():
        return ("number", float(label))
    if len(label) == 1 and label.isalpha():
        return ("letter", float(ord(label.upper())))
    return None


def scope_contains(scope: str | None, instance: ColumnInstance) -> bool:
    """Whether an axis scope such as ``9-10轴`` or ``A-C轴`` contains the instance's axis label.

    Only plain numbers or single letters; anything else (``1/A-B轴``) never matches.
    """

    match = _SCOPE_RE.match(scope or "")
    if match is None:
        return False
    low, high = _axis_rank(match.group(1)), _axis_rank(match.group(2))
    if low is None or high is None or low[0] != high[0]:
        return False
    for axis in (instance.grid.x_axis, instance.grid.y_axis):
        rank = _axis_rank(axis.label if axis is not None else None)
        if rank is not None and rank[0] == low[0]:
            return min(low[1], high[1]) <= rank[1] <= max(low[1], high[1])
    return False


def level_scopes(
    instances: Iterable[ColumnInstance],
    rows: Iterable[ScheduleRow],
) -> dict[str, dict[str, NamedLevel]]:
    """Per drawing id: names whose attached numbers agree on that drawing (plan titles and rows).

    Ranges with an axis scope are left out here; on their own drawing they apply only where
    the scope contains the instance (see :func:`cross_bind`).
    """

    by_drawing: dict[str, list[LevelRange | None]] = {}
    for instance in instances:
        level = instance.elevation_range
        if level is not None and level.scope is None:
            by_drawing.setdefault(instance.drawing_id, []).append(level)
    for row in rows:
        level = row.elevation
        if level is not None and level.scope is None:
            by_drawing.setdefault(row.drawing_id, []).append(level)
    return {drawing: named_levels(levels) for drawing, levels in sorted(by_drawing.items())}


def _with_scoped(
    base: Mapping[str, NamedLevel],
    scoped: Sequence[tuple[str, Mapping[str, NamedLevel]]],
    instance: ColumnInstance,
) -> dict[str, NamedLevel]:
    merged = dict(base)
    dropped: set[str] = set()
    for scope, levels in scoped:
        if not scope_contains(scope, instance):
            continue
        for key, level in levels.items():
            known = merged.get(key)
            if key in dropped or (known is not None and abs(known.value_m - level.value_m) > LEVEL_TOLERANCE_M):
                merged.pop(key, None)
                dropped.add(key)
            else:
                merged[key] = level
    return merged


# --------------------------------------------------------------------------- records


@dataclass(frozen=True, slots=True)
class RowLink:
    """One schedule row of the instance's mark with its range relation.

    ``section_match``: ``equal``, ``rotated`` (b and h swapped), ``different`` or
    ``not_compared`` (outline not measured or row without a section).
    """

    row: ScheduleRow
    relation: RangeRelation
    section_match: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "detail_handle": self.row.detail_handle, "drawing_id": self.row.drawing_id, "style": self.row.style,
            "mark": self.row.mark, "elevation_range": self.row.elevation.raw if self.row.elevation else None,
            "section": self.row.section.raw, "range_relation": self.relation.as_dict(),
            "section_match": self.section_match, "handles": list(self.row.handles),
        }


@dataclass(frozen=True, slots=True)
class MarkAliasConflict:
    """Plan mark ≠ schedule cell mark under a header that repeats the plan mark (F2)."""

    plan_mark: str
    plan_mark_key: str
    schedule_mark: str | None
    schedule_mark_key: str | None
    header_mark: str | None
    detail_handle: str | None
    drawing_id: str
    row_handles: tuple[str, ...]
    section_match: str
    instance_anchors: tuple[str, ...] = ()
    plan_text_handles: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "plan_mark": self.plan_mark, "plan_mark_key": self.plan_mark_key,
            "schedule_mark": self.schedule_mark, "schedule_mark_key": self.schedule_mark_key,
            "header_mark": self.header_mark, "detail_handle": self.detail_handle, "drawing_id": self.drawing_id,
            "row_handles": list(self.row_handles), "section_match": self.section_match,
            "instance_anchors": list(self.instance_anchors), "plan_text_handles": list(self.plan_text_handles),
        }


@dataclass(frozen=True, slots=True)
class ColumnBinding:
    """Cross-binding result for one instance. ``source``: ``table``, ``in_place`` or ``none``.

    ``rows`` are the linked rows; ``excluded`` the same-mark rows whose range was proven
    disjoint (with the relation that proved it), so a consumer can see what was left out.
    """

    instance: ColumnInstance
    source: str
    rows: tuple[RowLink, ...]
    section_agreement: str
    confidence_class: str
    reasons: tuple[str, ...] = ()
    alias_conflicts: tuple[MarkAliasConflict, ...] = ()
    excluded: tuple[RowLink, ...] = ()

    @property
    def handles(self) -> tuple[str, ...]:
        found = list(self.instance.handles)
        for link in self.rows:
            found.extend(link.row.handles)
            found.extend(link.relation.evidence)
        for alias in self.alias_conflicts:
            found.extend(alias.row_handles)
        return tuple(dict.fromkeys(found))

    def as_dict(self) -> dict[str, Any]:
        """The ``schedule`` block of a ``column_instance`` value (design §3.3), plus trace."""

        return {
            "agreement": self.section_agreement, "source": self.source,
            "rows": [link.as_dict() for link in self.rows],
            "row_handles": [link.row.detail_handle for link in self.rows if link.row.detail_handle],
            "excluded_rows": [link.as_dict() for link in self.excluded],
            "alias_conflicts": [alias.as_dict() for alias in self.alias_conflicts],
            "reasons": list(self.reasons), "confidence_class": self.confidence_class,
        }


@dataclass(frozen=True, slots=True)
class CrossBinding:
    """All bindings plus the project-level findings.

    ``named_levels``: names whose attached numbers agree across every plan title and table
    row given (informational; borrowing uses ``level_scopes``, drawing id → name → level).
    ``unused_rows``: rows linked to no instance.
    """

    bindings: tuple[ColumnBinding, ...]
    alias_conflicts: tuple[MarkAliasConflict, ...]
    named_levels: Mapping[str, NamedLevel]
    unused_rows: tuple[ScheduleRow, ...]
    level_scopes: Mapping[str, Mapping[str, NamedLevel]] = field(
        default_factory=lambda: MappingProxyType({}),
    )

    def binding_for(self, anchor: str, drawing_id: str | None = None) -> ColumnBinding | None:
        for binding in self.bindings:
            if binding.instance.anchor == anchor and (drawing_id is None or binding.instance.drawing_id == drawing_id):
                return binding
        return None

    def summary(self) -> dict[str, Any]:
        return binding_summary(self.bindings)


# --------------------------------------------------------------------------- binding


def _section_match(instance: ColumnInstance, row: ScheduleRow) -> str:
    section = instance.section
    spec = row.section
    if not section.measured or spec.state != "found":
        return "not_compared"
    tol = SECTION_TOLERANCE_MM
    if section.diameter_mm is not None or spec.shape == "circle":
        if section.diameter_mm is None or spec.diameter_mm is None:
            return "different"
        return "equal" if abs(section.diameter_mm - spec.diameter_mm) <= tol else "different"
    mm = row.section_mm
    if mm is None or section.b_mm is None or section.h_mm is None:
        return "not_compared"
    if abs(section.b_mm - mm[0]) <= tol and abs(section.h_mm - mm[1]) <= tol:
        return "equal"
    if abs(section.b_mm - mm[1]) <= tol and abs(section.h_mm - mm[0]) <= tol:
        return "rotated"
    return "different"


def _view_key(item: ColumnInstance | ScheduleRow) -> tuple[str, str]:
    return (item.drawing_id, item.view_key)


def cross_bind(
    instances: Sequence[ColumnInstance],
    rows: Sequence[ScheduleRow],
    *,
    joint_tolerance_m: float | None = JOINT_TOLERANCE_M,
) -> CrossBinding:
    """Bind every instance to its schedule rows (see the module docstring for the rules)."""

    table = [row for row in rows if row.style == STYLE_SECTION_DETAIL and row.mark_key and row.mark_basis in {"cell", "header"}]
    in_place: dict[tuple[str, str], list[ScheduleRow]] = {}
    for row in rows:
        if row.style == STYLE_SECTION_ON_PLAN and row.mark_key:
            in_place.setdefault(_view_key(row), []).append(row)
    by_mark: dict[str, list[ScheduleRow]] = {}
    by_header: dict[str, list[ScheduleRow]] = {}
    for row in table:
        by_mark.setdefault(row.mark_key, []).append(row)
        if row.header_mark_key and row.header_mark_key != row.mark_key:
            by_header.setdefault(row.header_mark_key, []).append(row)
    table_instances = [i for i in instances if _view_key(i) not in in_place]
    project_named = named_levels([i.elevation_range for i in table_instances] + [r.elevation for r in table])
    scopes = level_scopes(table_instances, table)
    scoped: dict[str, list[tuple[str, Mapping[str, NamedLevel]]]] = {}
    sources = [*((i.drawing_id, i.elevation_range) for i in table_instances), *((r.drawing_id, r.elevation) for r in table)]
    for drawing, level in sources:
        if level is not None and level.scope:
            scoped.setdefault(drawing, []).append((level.scope, named_levels([level])))
    bindings: list[ColumnBinding] = []
    used: set[int] = set()
    alias_index: dict[tuple[str, str | None], list[ColumnInstance]] = {}
    alias_rows: dict[tuple[str, str | None], tuple[ScheduleRow, str]] = {}
    for instance in instances:
        local = in_place.get(_view_key(instance))
        source = "in_place" if local is not None else "table"
        reasons: list[str] = []
        mark = instance.mark
        if mark.state not in BOUND_STATES or not mark.key:
            reasons.append(f"mark_{mark.state}")
            bindings.append(ColumnBinding(
                instance=instance, source="none", rows=(), section_agreement=NOT_COMPARED,
                confidence_class="low", reasons=tuple(reasons),
            ))
            continue
        if local is not None:
            view_named = named_levels([instance.elevation_range, *(r.elevation for r in local)])

            def named_for(row: ScheduleRow, view_named: Mapping[str, NamedLevel] = view_named) -> Mapping[str, NamedLevel]:
                return view_named

            plan_named: Mapping[str, NamedLevel] = view_named
        else:
            plan_named = _with_scoped(scopes.get(instance.drawing_id, {}), scoped.get(instance.drawing_id, ()), instance)
            row_named: dict[str, dict[str, NamedLevel]] = {}

            def named_for(row: ScheduleRow, instance: ColumnInstance = instance,
                          row_named: dict[str, dict[str, NamedLevel]] = row_named) -> Mapping[str, NamedLevel]:
                if row.drawing_id not in row_named:
                    row_named[row.drawing_id] = _with_scoped(
                        scopes.get(row.drawing_id, {}), scoped.get(row.drawing_id, ()), instance,
                    )
                return row_named[row.drawing_id]

        candidates = [r for r in (local or by_mark.get(mark.key, [])) if r.mark_key == mark.key]
        bounds = level_bounds([instance.elevation_range, *(row.elevation for row in candidates)])
        links: list[RowLink] = []
        excluded: list[RowLink] = []
        for row in candidates:
            relation = relate_ranges(
                instance.elevation_range, row.elevation, named_a=plan_named, named_b=named_for(row),
                bounds=bounds, joint_tolerance_m=joint_tolerance_m,
            )
            link = RowLink(row, relation, _section_match(instance, row))
            if relation.relation == "disjoint":
                excluded.append(link)
                continue
            links.append(link)
            used.add(id(row))
        order = lambda link: (link.row.drawing_id, link.row.detail.bbox[1] if link.row.detail else 0.0)  # noqa: E731
        links.sort(key=order)
        excluded.sort(key=order)
        aliases: list[MarkAliasConflict] = []
        if not links and local is None:
            headed = by_header.get(mark.key, [])
            alias_bounds = level_bounds([instance.elevation_range, *(row.elevation for row in headed)])
            for row in headed:
                relation = relate_ranges(
                    instance.elevation_range, row.elevation, named_a=plan_named, named_b=named_for(row),
                    bounds=alias_bounds, joint_tolerance_m=joint_tolerance_m,
                )
                if relation.relation == "disjoint":
                    continue
                match = _section_match(instance, row)
                key = (mark.key, row.detail_handle)
                alias_index.setdefault(key, []).append(instance)
                alias_rows[key] = (row, match)
                aliases.append(_alias(instance, row, match))
                used.add(id(row))
        agreement, confidence, why = _agreement(instance, links, aliases, excluded)
        reasons.extend(why)
        bindings.append(ColumnBinding(
            instance=instance, source=source if links else ("none" if not aliases else "table"),
            rows=tuple(links), section_agreement=agreement, confidence_class=confidence,
            reasons=tuple(dict.fromkeys(reasons)), alias_conflicts=tuple(aliases), excluded=tuple(excluded),
        ))
    conflicts = []
    for key, members in alias_index.items():
        row, match = alias_rows[key]
        base = _alias(members[0], row, match)
        conflicts.append(MarkAliasConflict(
            plan_mark=base.plan_mark, plan_mark_key=base.plan_mark_key, schedule_mark=base.schedule_mark,
            schedule_mark_key=base.schedule_mark_key, header_mark=base.header_mark, detail_handle=base.detail_handle,
            drawing_id=base.drawing_id, row_handles=base.row_handles, section_match=base.section_match,
            instance_anchors=tuple(f"{m.drawing_id}:{m.anchor}" for m in members),
            plan_text_handles=tuple(dict.fromkeys(h for m in members for h in m.mark.text_handles)),
        ))
    unused = tuple(row for row in rows if id(row) not in used)
    return CrossBinding(
        tuple(bindings), tuple(conflicts), MappingProxyType(project_named), unused,
        MappingProxyType({drawing: MappingProxyType(levels) for drawing, levels in scopes.items()}),
    )


def _alias(instance: ColumnInstance, row: ScheduleRow, match: str) -> MarkAliasConflict:
    return MarkAliasConflict(
        plan_mark=instance.mark.raw or "", plan_mark_key=instance.mark.key or "",
        schedule_mark=row.mark, schedule_mark_key=row.mark_key, header_mark=row.header_mark,
        detail_handle=row.detail_handle, drawing_id=row.drawing_id, row_handles=row.handles,
        section_match=match, instance_anchors=(f"{instance.drawing_id}:{instance.anchor}",),
        plan_text_handles=instance.mark.text_handles,
    )


def _agreement(
    instance: ColumnInstance,
    links: Sequence[RowLink],
    aliases: Sequence[MarkAliasConflict],
    excluded: Sequence[RowLink] = (),
) -> tuple[str, str, list[str]]:
    agreement, confidence, reasons = _section_agreement(instance, links, aliases)
    decided = [rule for link in (*links, *excluded) for rule in link.relation.decided_by]
    for rule in dict.fromkeys(decided):
        if rule.startswith("named_level:"):
            reasons.append(f"range_decided_by_borrowed_level:{rule.split(':', 1)[1]}")
        else:
            reasons.append("range_decided_by_joint_tolerance")
    if confidence == "high" and decided:
        confidence = "medium"
    return agreement, confidence, reasons


def _section_agreement(
    instance: ColumnInstance,
    links: Sequence[RowLink],
    aliases: Sequence[MarkAliasConflict],
) -> tuple[str, str, list[str]]:
    reasons: list[str] = []
    if not links:
        if aliases:
            return MARK_ALIAS_CONFLICT, "low", ["header_mark_differs_from_cell_mark"]
        return NO_SCHEDULE, "medium", ["no_row_for_mark_in_range"]
    if any(link.relation.relation == "undetermined" for link in links):
        reasons.append("range_relation_undetermined")
    if any(link.row.style == STYLE_SECTION_ON_PLAN for link in links):
        reasons.append("defined_in_place")
    section = instance.section
    if not section.measured:
        reasons.append(section.status)
        return NOT_COMPARED, "medium", reasons
    matches = [link.section_match for link in links]
    compared = [match for match in matches if match != "not_compared"]
    if not compared:
        reasons.append("rows_without_section")
        return NOT_COMPARED, "medium", reasons
    good = [match in {"equal", "rotated"} for match in compared]
    if all(good):
        proven = any(link.relation.relation == "overlap" and link.section_match == "equal" for link in links)
        if "rotated" in compared:
            reasons.append("section_rotated_90")
        differs = _open_row_differences(links)
        reasons.extend(f"undetermined_row_differs:{name}" for name in differs)
        if not instance.unit.proven or "rotated" in compared or differs:
            return AGREE, "medium", reasons
        return AGREE, ("high" if proven else "medium"), reasons
    if any(good):
        reasons.append("section_changes_within_range")
        return PARTIAL, "low", reasons
    return CONFLICT, "low", reasons


_ROW_SPEC_FIELDS = ("section", "longitudinal", "stirrup", "side_bars")
_SPEC_NOISE = frozenset({"raw", "handle", "candidates", "issues"})


def _spec_key(spec: Any) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((name, repr(value)) for name, value in spec.as_dict().items() if name not in _SPEC_NOISE))


def _row_spec(row: ScheduleRow, name: str) -> Any:
    value = getattr(row, name)
    if name == "side_bars":
        return tuple(sorted(_spec_key(spec) for spec in value))
    return _spec_key(value)


def _open_row_differences(links: Sequence[RowLink]) -> list[str]:
    """Fields (section, longitudinal, stirrup, side_bars) in which a linked row of undetermined
    range holds a value that no linked row of proven overlap holds."""

    proven = [link.row for link in links if link.relation.relation == "overlap"]
    open_rows = [link.row for link in links if link.relation.relation == "undetermined"]
    if not proven or not open_rows:
        return []
    return [
        name for name in _ROW_SPEC_FIELDS
        if any(_row_spec(row, name) not in {_row_spec(known, name) for known in proven} for row in open_rows)
    ]


# --------------------------------------------------------------------------- runs and coverage

Footprint = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class ColumnRun:
    """Instances of one column line across views (design §4.1 step 8).

    Members share both axis labels and their outlines overlap with positive area in the
    axis frame (millimetres from the axis crossing); two outlines of one view are never
    in one run. ``run_key`` = ``"<building>|<x axis>|<y axis>|<x side>|<y side>"``, a
    member's side being ``0`` when its outline reaches more than 1 mm past that axis line
    on both sides and ``+`` / ``-`` for the side it lies on. The run takes the side every
    member gives and ``0`` for an axis on which members differ (flag
    ``sides_differ_between_members``); only such a run can change its key when the sheets
    that gave the other side are left out. When several runs share axes and sides they
    are numbered ``#2``, ``#3``… by distance from the axis crossing, which leaving sheets
    out can also change. The key is a grouping aid for one call, not a fact identity.
    ``offset_mm`` is the centre of ``footprint_mm`` (union of the member
    outlines); ``marks`` lists every bound mark key seen (more than one = a mark change);
    ``flags``: ``sides_differ_between_members``, ``overlaps_two_outlines_of_one_view``.
    """

    run_key: str
    x_axis: str
    y_axis: str
    offset_mm: tuple[float, float]
    members: tuple[ColumnInstance, ...]
    marks: tuple[str, ...]
    side: str = "0|0"
    footprint_mm: Footprint | None = None
    flags: tuple[str, ...] = ()

    @property
    def mark_changes(self) -> bool:
        return len(self.marks) > 1

    @property
    def drawings(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(member.drawing_id for member in self.members))


def footprint_mm(instance: ColumnInstance) -> Footprint | None:
    """Outline box in millimetres (0.1 mm) from its axis crossing, or None (no labelled axes, no proven size)."""

    grid = instance.grid
    if grid.x_axis is None or grid.y_axis is None or not grid.x_axis.label or not grid.y_axis.label:
        return None
    if not instance.unit.proven or not instance.section.measured:
        return None
    factor = float(instance.unit.mm_per_unit)
    x0, y0, x1, y1 = instance.outline.bbox
    ax, ay = grid.x_axis.coord, grid.y_axis.coord
    return tuple(round(value, 1) for value in ((x0 - ax) * factor, (y0 - ay) * factor, (x1 - ax) * factor, (y1 - ay) * factor))


def _side(low: float, high: float) -> str:
    tol = RUN_SIDE_TOLERANCE_MM
    if low < -tol and high > tol:
        return "0"
    return "+" if low >= -tol else "-"


def _run_side(sides: Sequence[str]) -> str:
    """Per axis the side every member gives, else ``0``; independent of member order and counts."""

    found = [{side.split("|")[axis] for side in sides} for axis in (0, 1)]
    return "|".join(next(iter(values)) if len(values) == 1 else "0" for values in found)


def _overlap(a: Footprint, b: Footprint, tolerance: float) -> bool:
    return min(a[2], b[2]) - max(a[0], b[0]) > -tolerance and min(a[3], b[3]) - max(a[1], b[1]) > -tolerance


def _member_order(instance: ColumnInstance) -> tuple[Any, ...]:
    return (instance.formal_number, instance.drawing_id, instance.view_key, int(instance.anchor, 16) if _is_hex(instance.anchor) else 0)


def group_column_runs(
    instances: Iterable[ColumnInstance],
    *,
    building: str = "building",
    tolerance_mm: float = RUN_TOLERANCE_MM,
) -> tuple[tuple[ColumnRun, ...], tuple[ColumnInstance, ...]]:
    """``(runs, ungrouped)``: see :class:`ColumnRun`.

    ``tolerance_mm``: footprints this close count as overlapping (0: positive overlap
    needed). Instances without both labelled axes, a proven unit or a measured section
    are returned ungrouped.
    """

    placed: list[tuple[ColumnInstance, Footprint]] = []
    ungrouped: list[ColumnInstance] = []
    for instance in instances:
        found = footprint_mm(instance)
        if found is None:
            ungrouped.append(instance)
        else:
            placed.append((instance, found))
    placed.sort(key=lambda item: _member_order(item[0]))
    parent = list(range(len(placed)))
    views = [{_view_key(instance)} for instance, _ in placed]
    clashes: set[int] = set()

    def find(item: int) -> int:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    by_label: dict[tuple[str, str], list[int]] = {}
    for position, (instance, _) in enumerate(placed):
        by_label.setdefault((instance.grid.x_axis.label, instance.grid.y_axis.label), []).append(position)
    for members in by_label.values():
        for index, a in enumerate(members):
            for b in members[index + 1:]:
                if not _overlap(placed[a][1], placed[b][1], tolerance_mm):
                    continue
                ra, rb = find(a), find(b)
                if ra == rb:
                    continue
                if views[ra] & views[rb]:
                    clashes.update((ra, rb))
                    continue
                low, high = min(ra, rb), max(ra, rb)
                parent[high] = low
                views[low] |= views[high]
                if high in clashes:
                    clashes.add(low)
    groups: dict[int, list[int]] = {}
    for position in range(len(placed)):
        groups.setdefault(find(position), []).append(position)
    drafts = []
    for root in sorted(groups):
        positions = groups[root]
        members = [placed[p][0] for p in positions]
        prints = [placed[p][1] for p in positions]
        union = (min(p[0] for p in prints), min(p[1] for p in prints), max(p[2] for p in prints), max(p[3] for p in prints))
        sides = [f"{_side(p[0], p[2])}|{_side(p[1], p[3])}" for p in prints]
        side = _run_side(sides)
        flags = []
        if len(set(sides)) > 1:
            flags.append("sides_differ_between_members")
        if root in clashes:
            flags.append("overlaps_two_outlines_of_one_view")
        x_label, y_label = members[0].grid.x_axis.label, members[0].grid.y_axis.label
        center = (round((union[0] + union[2]) / 2.0, 1), round((union[1] + union[3]) / 2.0, 1))
        drafts.append((f"{building}|{x_label}|{y_label}|{side}", x_label, y_label, side, center, union, members, flags))
    by_key: dict[str, list[int]] = {}
    for position, draft in enumerate(drafts):
        by_key.setdefault(draft[0], []).append(position)
    keys = [draft[0] for draft in drafts]
    for base, positions in by_key.items():
        if len(positions) < 2:
            continue
        ranked = sorted(positions, key=lambda p: (abs(drafts[p][4][0]) + abs(drafts[p][4][1]), drafts[p][4], p))
        for number, position in enumerate(ranked[1:], start=2):
            keys[position] = f"{base}#{number}"
    runs = []
    for key, (_, x_label, y_label, side, center, union, members, flags) in zip(keys, drafts):
        marks = tuple(sorted({m.mark.key for m in members if m.mark.bound and m.mark.key}))
        runs.append(ColumnRun(
            run_key=key, x_axis=x_label, y_axis=y_label, offset_mm=center, members=tuple(members), marks=marks,
            side=side, footprint_mm=tuple(round(value, 1) for value in union), flags=tuple(flags),
        ))
    return tuple(runs), tuple(ungrouped)


def _is_hex(text: str) -> bool:
    try:
        int(text, 16)
    except ValueError:
        return False
    return True


COVERAGE_KEYS = (
    "outlines", "bound", "bound_leader", "bound_adjacent", "ambiguous", "unlabeled", "base_outlines",
    "rejected_outlines", "stray_marks", "wall_column_marks", "notes_bound", "notes_unbound",
    "line_loop_outlines", "section_measured", "detail_scale_outlines", "grid_located",
)


def plan_coverage(readings: Iterable[Any]) -> dict[str, dict[str, int]]:
    """Per drawing (formal number): summed ``ColumnPlanReading.counts`` of its views, plus view counts."""

    found: dict[str, dict[str, int]] = {}
    for reading in readings:
        entry = found.setdefault(reading.formal_number or reading.drawing_id, {
            "views": 0, "views_read": 0, "views_without_instances": 0, **dict.fromkeys(COVERAGE_KEYS, 0),
        })
        entry["views"] += 1
        if reading.status == "read":
            entry["views_read"] += 1
            if not reading.instances:
                entry["views_without_instances"] += 1
        counts = reading.counts
        for key in COVERAGE_KEYS:
            entry[key] += counts.get(key, 0)
    return found


def binding_summary(bindings: Iterable[ColumnBinding]) -> dict[str, Any]:
    """Counts of agreement states, confidence classes and mark states, overall and per drawing."""

    total: dict[str, int] = {}
    per_drawing: dict[str, dict[str, int]] = {}
    for binding in bindings:
        instance = binding.instance
        keys = (
            "instances", f"mark:{instance.mark.state}", f"agreement:{binding.section_agreement}",
            f"confidence:{binding.confidence_class}",
        )
        entry = per_drawing.setdefault(instance.formal_number or instance.drawing_id, {})
        for key in keys:
            total[key] = total.get(key, 0) + 1
            entry[key] = entry.get(key, 0) + 1
    return {"total": dict(sorted(total.items())), "per_drawing": {k: dict(sorted(v.items())) for k, v in sorted(per_drawing.items())}}


__all__ = [
    "AGREE",
    "CONFLICT",
    "COVERAGE_KEYS",
    "JOINT_TOLERANCE_M",
    "LEVEL_TOLERANCE_M",
    "MARK_ALIAS_CONFLICT",
    "NOT_COMPARED",
    "NO_SCHEDULE",
    "PARTIAL",
    "RUN_TOLERANCE_MM",
    "ColumnBinding",
    "ColumnRun",
    "CrossBinding",
    "LevelBound",
    "MarkAliasConflict",
    "NamedLevel",
    "RangeRelation",
    "RowLink",
    "binding_summary",
    "cross_bind",
    "footprint_mm",
    "group_column_runs",
    "level_scopes",
    "named_levels",
    "plan_coverage",
    "range_relation",
    "scope_contains",
    "symbol_bounds",
]
