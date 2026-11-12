"""Column schedule reader (截面大样式柱表): one row per section-detail cell.

Pipeline (design §4.2)::

    view    = next(v for v in split_subviews(load_sheet(port, "12/33")) if v.view_type == "column_schedule")
    reading = read_column_schedule(view)            # detail_unit=detail_unit_factor(view) unless given
    for row in reading.rows:
        row.mark, row.header_mark                   # "KZ-1", "KZ-1" (11/33: "KZ-36" in the cell, "LZ-36" in the header)
        row.section.b_mm, row.section.h_mm          # 700.0, 700.0
        row.longitudinal.raw, row.stirrup.raw       # "16%%13925", "φ10@100"
        row.elevation                               # LevelRange "基础顶面 - (-0.050)"; named ends stay symbolic

Layout read (each table column is one mark, cells stacked bottom-up, one per level segment)::

    ┌──────────────────────┐  ← line above the detail
    │  [detail]  KZ-1      │    detail outline (COLU-DE), mark / b×h / bars / stirrups stack,
    │            700x700   │    side bars (COLU-YW)
    │            16%%13925 │
    │            φ10@100   │
    ├──────────────────────┤  ← first line below the detail
    │ 基础顶面 - (-0.050)   │    "标高" sub-row: the range text, any layer, separators - ~ 至
    ├──────────────────────┤  ← second line below
    │  KZ-1                │    header ("柱名") band, only under the bottom cell
    └──────────────────────┘

Steps
-----
1. Region: a view whose type is ``column_schedule`` (or that has table lines and detail
   outlines). Detail outlines on column-detail layers, closed polylines or LINE loops.
2. Grid from line segments (F3): every axis-aligned table segment, polyline sides
   included, merged into maximal runs; cells are never assumed closed.
3. Per detail: the nearest vertical runs left and right that pass its centre bound the
   table column; the nearest horizontal runs spanning that column above and below bound
   the cell; the next one below bounds the "标高" sub-row.
4. Cell fields: the column mark (cell text) heads a left-aligned stack of section,
   longitudinal bars and stirrups; anything not found in the stack is looked up once in
   the cell by pattern (several hits → ``ambiguous``). Side bars are ``column_side_bar``
   texts. Rebar glyphs keep their CAD token (``%%139`` → code 139).
5. Range (F1): a level-range text in the sub-row whatever its layer, ``-``/``~``/``至``.
   Named ends stay symbolic (F4).
6. Header mark: a mark in the same table column outside every cell and sub-row. When it
   differs from the cell mark the row carries ``mark_alias_conflict`` (F2); the row's
   ``mark`` stays the cell text and nothing is merged.
7. Detail check: outline × the view's proven detail factor (1:25 → 25 mm/unit) against
   the section text.

Missing pieces are reported on the row (``issues``, ``state``), never filled in.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .column_plan import (
    JOINT_TOLERANCE_M,
    LEVEL_TOLERANCE_M,
    LOOP_TOLERANCE,
    SECTION_TOLERANCE_MM,
    ColumnPlanReading,
    Outline,
    RebarSpec,
    SectionSpec,
    StirrupSpec,
    annotation_kind,
    annotation_stack,
    find_outlines,
    level_range_dict,
    ordered_ends,
    parse_bars,
    parse_section,
    parse_stirrup,
    relate_ends,
    top_level_texts,
)
from .entities import Box, Entity, GridIndex, grade_fields
from .levels import LevelEnd, LevelRange, level_name_key, parse_level_range
from .marks import parse_mark
from .scale import UnitFactor, detail_unit_factor
from .subviews import SubView

DETAIL_ROLES = frozenset({"column_detail"})
TABLE_ROLES = frozenset({"table"})
GRID_TOLERANCE = 0.05
SPAN_SLACK = 0.1

STYLE_SECTION_DETAIL = "section_detail"
STYLE_SECTION_ON_PLAN = "section_on_plan"

ISSUE_MARK_ALIAS = "mark_alias_conflict"


@dataclass(frozen=True, slots=True)
class TextRef:
    raw: str
    value: str
    handle: str
    layer: str
    box: Box

    def as_dict(self) -> dict[str, Any]:
        return {"raw": self.raw, "value": self.value, "handle": self.handle, "layer": self.layer, "box": list(self.box)}


def _ref(entity: Entity) -> TextRef:
    info = entity.text
    return TextRef(info.raw, info.value, entity.handle, entity.layer, info.box)


@dataclass(frozen=True, slots=True)
class ScheduleCell:
    """Where a row was read. ``basis``: ``grid_lines``, ``no_grid`` or ``plan_view`` (inline rows)."""

    basis: str
    column_x: tuple[float, float] | None = None
    cell_box: Box | None = None
    range_box: Box | None = None
    line_handles: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "basis": self.basis, "column_x": list(self.column_x) if self.column_x else None,
            "cell_box": list(self.cell_box) if self.cell_box else None,
            "range_box": list(self.range_box) if self.range_box else None,
            "line_handles": list(self.line_handles),
        }


@dataclass(frozen=True, slots=True)
class DetailCheck:
    """Detail outline × detail unit factor against the section text.

    ``status``: ``agree``, ``rotated`` (b and h swapped; ``reasons`` has
    ``detail_drawn_turned_90``), ``conflict``, ``unresolved`` (factor not proven) or
    ``not_checked`` (no detail or no section). A circular section compares diameters.
    """

    status: str
    detail_mm: tuple[float, float] | None = None
    mm_per_unit: float | None = None
    reasons: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "detail_mm": list(self.detail_mm) if self.detail_mm else None,
            "mm_per_unit": self.mm_per_unit, "reasons": list(self.reasons),
        }


def _bars_dict(spec: RebarSpec) -> dict[str, Any]:
    return {
        "raw": spec.raw, "count": spec.count, "bar_code": spec.grade_code, "grade_token": spec.grade_token,
        **grade_fields(spec.grade_code),
        "diameter_mm": spec.diameter_mm, "handle": spec.handle, "state": spec.state,
        "parts": [
            {"count": p.count, "bar_code": p.grade_code, "grade_token": p.grade_token, **grade_fields(p.grade_code),
             "diameter_mm": p.diameter_mm}
            for p in spec.parts
        ],
        "issues": list(spec.issues),
    }


@dataclass(frozen=True, slots=True)
class ScheduleRow:
    """One schedule row (one level segment of one mark).

    ``style``: ``section_detail`` (schedule table) or ``section_on_plan`` (in-place
    annotation on a plan view; binds only within that view). ``mark`` is the cell text
    (``mark_basis`` ``cell``), else the header (``header``) or the plan label
    (``plan_label``); ``missing``/``ambiguous`` otherwise (``mark_candidates`` handles).
    ``elevation_basis``: ``range_band``, ``below_band`` (found under the cell but outside
    its sub-row), ``view_title`` (inline rows), ``missing`` or ``ambiguous``.
    ``state``: ``parsed`` (every field found), ``partial`` (some bar/section field
    missing) or ``unresolved`` (no usable mark or range).
    """

    drawing_id: str
    formal_number: str
    drawing_title: str
    view_key: str
    view_title: str | None
    style: str
    mark: str | None
    mark_key: str | None
    mark_family: str | None
    mark_handle: str | None
    mark_basis: str
    header_mark: str | None
    header_mark_key: str | None
    header_handles: tuple[str, ...]
    section: SectionSpec
    longitudinal: RebarSpec
    stirrup: StirrupSpec
    side_bars: tuple[RebarSpec, ...]
    elevation: LevelRange | None
    elevation_text: TextRef | None
    elevation_basis: str
    detail: Outline | None
    detail_check: DetailCheck
    cell: ScheduleCell
    issues: tuple[str, ...] = ()
    state: str = "parsed"
    mark_candidates: tuple[str, ...] = ()
    elevation_candidates: tuple[str, ...] = ()

    @property
    def detail_handle(self) -> str | None:
        return self.detail.anchor if self.detail is not None else None

    @property
    def section_mm(self) -> tuple[float, float] | None:
        """``(b, h)`` of a rectangular section; None otherwise (a circle has ``section.diameter_mm``)."""

        if self.section.state != "found" or self.section.b_mm is None or self.section.h_mm is None:
            return None
        return (self.section.b_mm, self.section.h_mm)

    @property
    def alias_conflict(self) -> bool:
        return ISSUE_MARK_ALIAS in self.issues

    @property
    def handles(self) -> tuple[str, ...]:
        found: list[str | None] = [self.mark_handle, *self.header_handles]
        found.extend(spec.handle for spec in (self.section, self.longitudinal, self.stirrup))
        found.extend(bar.handle for bar in self.side_bars)
        if self.elevation_text is not None:
            found.append(self.elevation_text.handle)
        if self.detail is not None:
            found.extend(self.detail.handles)
        return tuple(dict.fromkeys(handle for handle in found if handle))

    @property
    def stable_key_parts(self) -> tuple[str, str | None, str | None]:
        """``(drawing_id, mark, elevation raw)`` for ``("ground.schedule-row", project, …)``."""

        return (self.drawing_id, self.mark, self.elevation.raw if self.elevation else None)

    @property
    def source(self) -> dict[str, Any]:
        anchor = self.detail_handle or self.mark_handle
        return {
            "drawing_number": self.drawing_id, "formal_number": self.formal_number,
            "drawing_title": self.drawing_title, "handle": anchor,
            "bbox": list(self.detail.bbox) if self.detail else None,
        }

    def as_dict(self) -> dict[str, Any]:
        """JSON-ready reader record; names follow the ``schedule_row`` value fields of §3.3."""

        level = self.elevation
        return {
            "style": self.style,
            "mark": self.mark, "mark_key": self.mark_key, "mark_basis": self.mark_basis,
            "mark_handle": self.mark_handle, "mark_candidates": list(self.mark_candidates),
            "header_mark": self.header_mark, "header_mark_key": self.header_mark_key,
            "header_handles": list(self.header_handles),
            "section": self.section.raw, "section_mm": list(self.section_mm) if self.section_mm else None,
            "section_detail": self.section.as_dict(),
            "elevation_range": level.raw if level else None,
            "elevation": level_range_dict(level),
            "elevation_basis": self.elevation_basis,
            "elevation_candidates": list(self.elevation_candidates),
            "rebar_text": " ".join(spec.raw for spec in (self.longitudinal, self.stirrup) if spec.raw) or None,
            "longitudinal": _bars_dict(self.longitudinal),
            "stirrup": {
                "raw": self.stirrup.raw, "diameter_mm": self.stirrup.diameter_mm,
                "spacing_dense_mm": self.stirrup.spacing_dense_mm, "spacing_mm": self.stirrup.spacing_mm,
                "bar_code": self.stirrup.grade_code, "grade_token": self.stirrup.grade_token,
                **grade_fields(self.stirrup.grade_code),
                "legs": self.stirrup.legs, "handle": self.stirrup.handle, "state": self.stirrup.state,
                "issues": list(self.stirrup.issues),
            },
            "side_bars": [{**_bars_dict(bar), "position": bar.position} for bar in self.side_bars],
            "detail_handle": self.detail_handle,
            "detail_check": self.detail_check.as_dict(),
            "cell": self.cell.as_dict(),
            "issues": list(self.issues), "state": self.state,
            "handles": list(self.handles), "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class ColumnScheduleReading:
    """Result of :func:`read_column_schedule` for one view.

    ``status``: ``read``, ``not_a_column_schedule`` or ``no_details``.
    ``unassigned_marks`` are column marks in the view that are neither a cell mark nor a
    header (e.g. a stack whose detail outline is missing); ``out_of_scope`` counts cells
    whose mark is a wall-column mark (YBZ…, design §4.8).
    """

    drawing_id: str
    formal_number: str
    view_key: str
    view_title: str | None
    status: str
    detail_unit: UnitFactor | None
    rows: tuple[ScheduleRow, ...] = ()
    unassigned_marks: tuple[TextRef, ...] = ()
    out_of_scope: tuple[str, ...] = ()

    @property
    def counts(self) -> dict[str, int]:
        return schedule_counts(self.rows)


# --------------------------------------------------------------------------- table grid


@dataclass(slots=True)
class _Run:
    coord: float
    lo: float
    hi: float
    handles: list[str] = field(default_factory=list)


def _merge_runs(pieces: list[tuple[float, float, float, str]], tol: float) -> list[_Run]:
    runs: list[_Run] = []
    pieces.sort(key=lambda item: (item[0], item[1]))
    group: list[tuple[float, float, float, str]] = []

    def flush() -> None:
        if not group:
            return
        coord = sum(item[0] for item in group) / len(group)
        current: _Run | None = None
        for _, lo, hi, handle in sorted(group, key=lambda item: item[1]):
            if current is not None and lo <= current.hi + tol:
                current.hi = max(current.hi, hi)
                if handle not in current.handles:
                    current.handles.append(handle)
                continue
            current = _Run(coord, lo, hi, [handle])
            runs.append(current)

    for piece in pieces:
        if group and piece[0] - group[-1][0] > tol:
            flush()
            group = []
        group.append(piece)
    flush()
    return runs


class _TableGrid:
    def __init__(self, entities: Iterable[Entity], tol: float) -> None:
        self.tol = tol
        horizontal: list[tuple[float, float, float, str]] = []
        vertical: list[tuple[float, float, float, str]] = []
        for entity in entities:
            if entity.nested or entity.role not in TABLE_ROLES or entity.kind not in {"segment", "polyline"}:
                continue
            for (x0, y0), (x1, y1) in entity.segments():
                if abs(y0 - y1) <= tol and abs(x0 - x1) > tol:
                    horizontal.append(((y0 + y1) / 2.0, min(x0, x1), max(x0, x1), entity.handle))
                elif abs(x0 - x1) <= tol and abs(y0 - y1) > tol:
                    vertical.append(((x0 + x1) / 2.0, min(y0, y1), max(y0, y1), entity.handle))
        self.h = _merge_runs(horizontal, tol)
        self.v = _merge_runs(vertical, tol)

    @property
    def empty(self) -> bool:
        return not self.h or not self.v

    def column(self, box: Box) -> tuple[_Run, _Run] | None:
        cy = (box[1] + box[3]) / 2.0
        tol = self.tol
        left = [run for run in self.v if run.coord <= box[0] + tol and run.lo - tol <= cy <= run.hi + tol]
        right = [run for run in self.v if run.coord >= box[2] - tol and run.lo - tol <= cy <= run.hi + tol]
        if not left or not right:
            return None
        return max(left, key=lambda run: run.coord), min(right, key=lambda run: run.coord)

    def spanning(self, x0: float, x1: float) -> list[_Run]:
        slack = SPAN_SLACK * (x1 - x0)
        return sorted(
            (run for run in self.h if run.lo <= x0 + slack and run.hi >= x1 - slack),
            key=lambda run: run.coord,
        )


@dataclass(frozen=True, slots=True)
class _Cell:
    x0: float
    x1: float
    top: _Run | None
    below: _Run | None
    floor: _Run | None
    sides: tuple[_Run, _Run]

    @property
    def cell_box(self) -> Box | None:
        if self.top is None or self.below is None:
            return None
        return (self.x0, self.below.coord, self.x1, self.top.coord)

    @property
    def range_box(self) -> Box | None:
        if self.below is None or self.floor is None:
            return None
        return (self.x0, self.floor.coord, self.x1, self.below.coord)

    @property
    def handles(self) -> tuple[str, ...]:
        found: list[str] = []
        for run in (*self.sides, self.top, self.below, self.floor):
            if run is not None:
                found.extend(run.handles[:2])
        return tuple(dict.fromkeys(found))


def _cell(grid: _TableGrid, box: Box) -> _Cell | None:
    sides = grid.column(box)
    if sides is None:
        return None
    x0, x1 = sides[0].coord, sides[1].coord
    tol = grid.tol
    runs = grid.spanning(x0, x1)
    above = [run for run in runs if run.coord >= box[3] - tol]
    below = [run for run in runs if run.coord <= box[1] + tol]
    top = above[0] if above else None
    first = below[-1] if below else None
    floor = next((run for run in reversed(below) if first is not None and run.coord < first.coord - tol), None)
    return _Cell(x0, x1, top, first, floor, sides)


# --------------------------------------------------------------------------- cell fields


def _inside(box: Box | None, point: tuple[float, float]) -> bool:
    return box is not None and box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def _texts_in(index: GridIndex, texts: Sequence[Entity], box: Box | None) -> list[Entity]:
    if box is None:
        return []
    return [texts[i] for i in index.query(box) if _inside(box, texts[i].text.center)]


def _column_marks(entities: Iterable[Entity]) -> tuple[list[tuple[Entity, Any]], list[Entity]]:
    columns, walls = [], []
    for entity in entities:
        mark = parse_mark(entity.text.value)
        if mark is None:
            continue
        if mark.category == "column":
            columns.append((entity, mark))
        elif mark.category == "wall_column":
            walls.append(entity)
    return columns, walls


def _pick(cell_texts: Sequence[Entity], kind: str, used: set[str]) -> tuple[Entity | None, tuple[str, ...]]:
    hits = [
        entity for entity in cell_texts
        if entity.handle not in used
        and entity.role not in {"column_side_bar", "column_detail_dimension"}
        and annotation_kind(entity.text.value) == kind
    ]
    if len(hits) == 1:
        return hits[0], ()
    return None, tuple(entity.handle for entity in hits)


def _section_spec(entity: Entity | None, candidates: tuple[str, ...]) -> SectionSpec:
    if entity is not None:
        return parse_section(entity.text.raw, entity.text.value, entity.handle)
    return SectionSpec(state="ambiguous" if candidates else "missing", candidates=candidates)


def _bars_spec(entity: Entity | None, candidates: tuple[str, ...]) -> RebarSpec:
    if entity is not None:
        return parse_bars(entity.text.raw, entity.text.value, entity.handle)
    return RebarSpec(state="ambiguous" if candidates else "missing", candidates=candidates)


def _stirrup_spec(entity: Entity | None, candidates: tuple[str, ...]) -> StirrupSpec:
    if entity is not None:
        return parse_stirrup(entity.text.raw, entity.text.value, entity.handle)
    return StirrupSpec(state="ambiguous" if candidates else "missing", candidates=candidates)


def _side_bars(cell_texts: Sequence[Entity], detail: Outline | None) -> tuple[RebarSpec, ...]:
    bars = []
    for entity in cell_texts:
        if entity.role != "column_side_bar" or annotation_kind(entity.text.value) != "longitudinal":
            continue
        position = None
        if detail is not None:
            cy = entity.text.center[1]
            position = "h_side" if detail.bbox[1] <= cy <= detail.bbox[3] else "b_side"
        bars.append(parse_bars(entity.text.raw, entity.text.value, entity.handle, position=position))
    return tuple(sorted(bars, key=lambda bar: (bar.position or "", bar.handle or "")))


def _range_candidates(texts: Iterable[Entity]) -> list[tuple[Entity, LevelRange]]:
    found = []
    for entity in texts:
        level = parse_level_range(entity.text.value, handles=(entity.handle,))
        if level is not None and level.kind == "range":
            found.append((entity, level))
    return found


def _detail_check(detail: Outline | None, section: SectionSpec, factor: UnitFactor | None) -> DetailCheck:
    if detail is None or section.state != "found":
        return DetailCheck(status="not_checked", reasons=("no_detail" if detail is None else "no_section",))
    if factor is None or not factor.proven:
        return DetailCheck(status="unresolved", reasons=("detail_unit_unresolved",))
    scale = float(factor.mm_per_unit)
    width, height = round(detail.width * scale, 1), round(detail.height * scale, 1)
    tol = SECTION_TOLERANCE_MM
    reasons: tuple[str, ...] = ()
    if section.shape == "circle" or detail.kind == "circle":
        same_shape = section.shape == "circle" and detail.kind == "circle"
        agree = same_shape and abs(width - section.diameter_mm) <= tol
        status = "agree" if agree else "conflict"
        reasons = () if same_shape else ("section_shape_differs",)
    elif abs(width - section.b_mm) <= tol and abs(height - section.h_mm) <= tol:
        status = "agree"
    elif abs(width - section.h_mm) <= tol and abs(height - section.b_mm) <= tol:
        status = "rotated"
        reasons = ("detail_drawn_turned_90",)
    else:
        status = "conflict"
    return DetailCheck(status=status, detail_mm=(width, height), mm_per_unit=scale, reasons=reasons)


def _row_state(issues: Sequence[str], mark_basis: str, elevation_basis: str) -> str:
    if mark_basis in {"missing", "ambiguous"} or elevation_basis in {"missing", "ambiguous"}:
        return "unresolved"
    blocking = {"section_missing", "section_ambiguous", "longitudinal_missing", "longitudinal_ambiguous",
                "stirrup_missing", "stirrup_ambiguous", "detail_outline_missing"}
    return "partial" if blocking.intersection(issues) else "parsed"


# --------------------------------------------------------------------------- entry points


def read_column_schedule(view: SubView, *, detail_unit: UnitFactor | None = None) -> ColumnScheduleReading:
    """Rows of one schedule view (see the module docstring for the rules)."""

    sheet = view.sheet
    scale = sheet.paper_scale or 1.0
    title = view.title.text if view.title is not None else None
    base = dict(drawing_id=sheet.drawing_id, formal_number=sheet.formal_number, view_key=view.key, view_title=title)
    details, _, _ = find_outlines(view.entities, roles=DETAIL_ROLES, tolerance=LOOP_TOLERANCE * scale)
    grid = _TableGrid(view.entities, GRID_TOLERANCE * scale)
    if view.view_type != "column_schedule" and (grid.empty or not details):
        return ColumnScheduleReading(status="not_a_column_schedule", detail_unit=None, **base)
    if not details:
        return ColumnScheduleReading(status="no_details", detail_unit=None, **base)
    factor = detail_unit if detail_unit is not None else detail_unit_factor(view)
    texts = top_level_texts(view)
    index = GridIndex([entity.text.box for entity in texts] or [(0.0, 0.0, 0.0, 0.0)])
    cells = {detail.anchor: _cell(grid, detail.bbox) for detail in details}
    headers = _headers(cells, texts, index)
    used_marks: set[str] = {handle for found in headers.values() for handle in found[1]}
    rows: list[ScheduleRow] = []
    out_of_scope: list[str] = []
    for detail in details:
        row = _read_cell(view, detail, cells[detail.anchor], headers, texts, index, factor)
        if row is None:
            out_of_scope.append(detail.anchor)
            continue
        rows.append(row)
        if row.mark_handle:
            used_marks.add(row.mark_handle)
    columns, _ = _column_marks(texts)
    unassigned = tuple(_ref(entity) for entity, _ in columns if entity.handle not in used_marks)
    rows.sort(key=lambda row: (row.cell.column_x or (math.inf, math.inf), row.detail.bbox[1] if row.detail else math.inf))
    return ColumnScheduleReading(
        status="read", detail_unit=factor, rows=tuple(rows), unassigned_marks=unassigned,
        out_of_scope=tuple(out_of_scope), **base,
    )


def _headers(
    cells: dict[str, _Cell | None],
    texts: Sequence[Entity],
    index: GridIndex,
) -> dict[tuple[float, float], tuple[str | None, tuple[str, ...], str | None]]:
    """Per table column ``(x0, x1)``: ``(header mark raw, handles, key or None when ambiguous)``."""

    by_column: dict[tuple[float, float], list[_Cell]] = {}
    for cell in cells.values():
        if cell is not None:
            by_column.setdefault((round(cell.x0, 3), round(cell.x1, 3)), []).append(cell)
    found: dict[tuple[float, float], tuple[str | None, tuple[str, ...], str | None]] = {}
    for key, members in by_column.items():
        x0, x1 = members[0].x0, members[0].x1
        lo = min(min(cell.sides[0].lo, cell.sides[1].lo) for cell in members)
        hi = max(max(cell.sides[0].hi, cell.sides[1].hi) for cell in members)
        bands = [box for cell in members for box in (cell.cell_box, cell.range_box) if box is not None]
        candidates = []
        for entity in _texts_in(index, texts, (x0, lo, x1, hi)):
            if any(_inside(band, entity.text.center) for band in bands):
                continue
            mark = parse_mark(entity.text.value)
            if mark is not None and mark.category == "column":
                candidates.append((entity, mark))
        if not candidates:
            continue
        keys = {mark.key for _, mark in candidates}
        handles = tuple(entity.handle for entity, _ in candidates)
        if len(keys) == 1:
            found[key] = (candidates[0][0].text.raw.strip(), handles, candidates[0][1].key)
        else:
            found[key] = (None, handles, None)
    return found


def _read_cell(
    view: SubView,
    detail: Outline,
    cell: _Cell | None,
    headers: dict[tuple[float, float], tuple[str | None, tuple[str, ...], str | None]],
    texts: Sequence[Entity],
    index: GridIndex,
    factor: UnitFactor | None,
) -> ScheduleRow | None:
    sheet = view.sheet
    issues: list[str] = []
    if cell is None or cell.cell_box is None:
        issues.append("no_table_grid")
        reach = 1.5 * max(detail.width, detail.height)
        cell_box = (detail.bbox[0] - 0.25 * reach, detail.bbox[1], detail.bbox[2] + reach, detail.bbox[3] + reach)
        range_box = (detail.bbox[0] - 0.25 * reach, detail.bbox[1] - reach, detail.bbox[2] + reach, detail.bbox[1])
        cell_record = ScheduleCell(basis="no_grid", cell_box=cell_box, range_box=range_box)
        header = None
    else:
        cell_box, range_box = cell.cell_box, cell.range_box
        cell_record = ScheduleCell(
            basis="grid_lines", column_x=(cell.x0, cell.x1), cell_box=cell_box, range_box=range_box,
            line_handles=cell.handles,
        )
        header = headers.get((round(cell.x0, 3), round(cell.x1, 3)))
    cell_texts = _texts_in(index, texts, cell_box)
    marks, walls = _column_marks(cell_texts)
    if not marks and walls:
        return None
    header_raw, header_handles, header_key = header if header is not None else (None, (), None)
    mark_entity = None
    mark_candidates: tuple[str, ...] = ()
    if marks:
        keys = {mark.key for _, mark in marks}
        if len(keys) == 1:
            mark_entity, mark_parsed = min(marks, key=lambda item: -item[0].text.center[1])
            mark_basis = "cell"
        else:
            mark_basis = "ambiguous"
            mark_candidates = tuple(entity.handle for entity, _ in marks)
            issues.append("mark_ambiguous")
    elif header_key is not None:
        mark_basis = "header"
        issues.append("mark_from_header")
    else:
        mark_basis = "missing"
        issues.append("mark_missing")
    if mark_entity is not None:
        mark_raw, mark_key, mark_family, mark_handle = (
            mark_entity.text.raw.strip(), mark_parsed.key, mark_parsed.family, mark_entity.handle,
        )
    elif mark_basis == "header":
        header_mark = parse_mark(header_raw)
        mark_raw, mark_key, mark_family, mark_handle = header_raw, header_key, header_mark.family, header_handles[0]
    else:
        mark_raw = mark_key = mark_family = mark_handle = None
    if header is not None and header_key is None:
        issues.append("header_ambiguous")
    if mark_entity is not None and header_key is not None and header_key != mark_key:
        issues.append(ISSUE_MARK_ALIAS)
    used: set[str] = set()
    stack: dict[str, Entity] = {}
    if mark_entity is not None:
        for kind, entity in annotation_stack(mark_entity, index, texts):
            if _inside(cell_box, entity.text.center):
                stack[kind] = entity
                used.add(entity.handle)
    picked: dict[str, tuple[Entity | None, tuple[str, ...]]] = {}
    for kind in ("section", "longitudinal", "stirrup"):
        picked[kind] = (stack[kind], ()) if kind in stack else _pick(cell_texts, kind, used)
    section = _section_spec(*picked["section"])
    longitudinal = _bars_spec(*picked["longitudinal"])
    stirrup = _stirrup_spec(*picked["stirrup"])
    for name, spec in (("section", section), ("longitudinal", longitudinal), ("stirrup", stirrup)):
        if spec.state in {"missing", "ambiguous"}:
            issues.append(f"{name}_{spec.state}")
    side_bars = _side_bars(cell_texts, detail)
    elevation, elevation_text, elevation_basis, elevation_candidates = _elevation(index, texts, range_box, detail, cell)
    if elevation_basis in {"missing", "ambiguous"}:
        issues.append(f"elevation_{elevation_basis}")
    elif elevation_basis == "below_band":
        issues.append("elevation_outside_band")
    check = _detail_check(detail, section, factor)
    if check.status == "conflict":
        issues.append("detail_size_conflict")
    elif check.status == "rotated":
        issues.append("detail_rotated")
    return ScheduleRow(
        drawing_id=sheet.drawing_id, formal_number=sheet.formal_number, drawing_title=sheet.title,
        view_key=view.key, view_title=view.title.text if view.title is not None else None,
        style=STYLE_SECTION_DETAIL,
        mark=mark_raw, mark_key=mark_key, mark_family=mark_family, mark_handle=mark_handle, mark_basis=mark_basis,
        header_mark=header_raw, header_mark_key=header_key, header_handles=header_handles,
        section=section, longitudinal=longitudinal, stirrup=stirrup, side_bars=side_bars,
        elevation=elevation, elevation_text=elevation_text, elevation_basis=elevation_basis,
        detail=detail, detail_check=check, cell=cell_record,
        issues=tuple(dict.fromkeys(issues)), state=_row_state(issues, mark_basis, elevation_basis),
        mark_candidates=mark_candidates, elevation_candidates=elevation_candidates,
    )


def _elevation(
    index: GridIndex,
    texts: Sequence[Entity],
    range_box: Box | None,
    detail: Outline,
    cell: _Cell | None,
) -> tuple[LevelRange | None, TextRef | None, str, tuple[str, ...]]:
    found = _range_candidates(_texts_in(index, texts, range_box))
    if len(found) == 1:
        entity, level = found[0]
        return level, _ref(entity), "range_band", ()
    if len(found) > 1:
        return None, None, "ambiguous", tuple(entity.handle for entity, _ in found)
    if cell is None:
        return None, None, "missing", ()
    depth = 2.0 * max(detail.height, 1e-9)
    probe = (cell.x0, detail.bbox[1] - depth, cell.x1, detail.bbox[1])
    below = sorted(
        _range_candidates(_texts_in(index, texts, probe)),
        key=lambda item: detail.bbox[1] - item[0].text.center[1],
    )
    if len(below) == 1:
        entity, level = below[0]
        return level, _ref(entity), "below_band", ()
    if len(below) > 1:
        return None, None, "ambiguous", tuple(entity.handle for entity, _ in below)
    return None, None, "missing", ()


def inline_rows(reading: ColumnPlanReading) -> tuple[ScheduleRow, ...]:
    """``section_on_plan`` rows from in-place section annotations of a plan reading (33/33).

    One row per instance whose bound label carries a section text; the range is the
    view title's. These rows define sections for that view only (see ``cross_bind``).
    """

    rows: list[ScheduleRow] = []
    for instance in reading.instances:
        inline = instance.inline
        if inline is None or not instance.mark.bound:
            continue
        issues: list[str] = []
        for name, spec in (("section", inline.section), ("longitudinal", inline.longitudinal), ("stirrup", inline.stirrup)):
            if spec.state in {"missing", "ambiguous"}:
                issues.append(f"{name}_{spec.state}")
        elevation = instance.elevation_range
        basis = "view_title" if elevation is not None else "missing"
        if elevation is None:
            issues.append("elevation_missing")
        rows.append(ScheduleRow(
            drawing_id=instance.drawing_id, formal_number=instance.formal_number,
            drawing_title=instance.drawing_title, view_key=instance.view_key, view_title=instance.view_title,
            style=STYLE_SECTION_ON_PLAN,
            mark=instance.mark.raw, mark_key=instance.mark.key, mark_family=instance.mark.family,
            mark_handle=instance.mark.text_handles[0] if instance.mark.text_handles else None,
            mark_basis="plan_label", header_mark=None, header_mark_key=None, header_handles=(),
            section=inline.section, longitudinal=inline.longitudinal, stirrup=inline.stirrup,
            side_bars=inline.side_bars, elevation=elevation,
            elevation_text=None, elevation_basis=basis,
            detail=instance.outline,
            detail_check=DetailCheck(status="not_checked", reasons=("in_place_section_scale_not_proven",)),
            cell=ScheduleCell(basis="plan_view", cell_box=inline.block_box),
            issues=tuple(issues), state=_row_state(issues, "plan_label", basis),
        ))
    return tuple(rows)


# --------------------------------------------------------------------------- continuity and counts


@dataclass(frozen=True, slots=True)
class SegmentJoint:
    """How one segment's upper end meets the next segment's lower end.

    ``relation``: ``joined``, ``gap``, ``overlap`` or ``undetermined`` (a symbolic end
    without a number that cannot be compared). ``basis``: ``numeric``, ``same_name`` or
    ``joint_within_0.1m`` (a name written with its number less than the joint tolerance
    from a number: ``22.450`` against ``主屋面(22.500)``, as in cross-binding).
    """

    lower_row: str | None
    upper_row: str | None
    lower_end: str
    upper_start: str
    relation: str
    basis: str | None


@dataclass(frozen=True, slots=True)
class MarkContinuity:
    """Segments of one mark ordered bottom-up; ``status`` ``continuous`` when every joint is joined."""

    mark_key: str
    rows: tuple[str | None, ...]
    joints: tuple[SegmentJoint, ...]
    status: str
    unplaced: tuple[str | None, ...] = ()


def _row_order(row: ScheduleRow) -> float:
    level = row.elevation
    if level is None:
        return math.inf
    low, high, _ = ordered_ends(level)
    if low.value_m is not None:
        return low.value_m
    if high.value_m is not None:
        return high.value_m - 1e-6
    return -math.inf


def end_relation(
    upper: LevelEnd,
    lower: LevelEnd,
    *,
    joint_tolerance_m: float | None = JOINT_TOLERANCE_M,
) -> tuple[str, str | None]:
    """Joint between the upper end of one segment and the lower end of the next.

    The same rule and tolerance as cross-binding (``column_plan.relate_ends``).
    """

    return relate_ends(upper, lower, joint_tolerance_m=joint_tolerance_m)


def schedule_continuity(
    rows: Iterable[ScheduleRow],
    *,
    joint_tolerance_m: float | None = JOINT_TOLERANCE_M,
) -> tuple[MarkContinuity, ...]:
    """Per mark key: are the segments end-to-end (design §4.2 step 5)? Rows of all tables may be mixed.

    Ranges written high to low are read low to high. As in cross-binding, two segments are
    never joined when either is itself no longer than the joint, a bare name taking the
    number written with the same name in the two segments.
    """

    by_mark: dict[str, list[ScheduleRow]] = {}
    for row in rows:
        if row.style == STYLE_SECTION_DETAIL and row.mark_key and row.mark_basis in {"cell", "header"}:
            by_mark.setdefault(row.mark_key, []).append(row)
    result = []
    for key in sorted(by_mark, key=_mark_sort_key):
        members = by_mark[key]
        placed = sorted((row for row in members if row.elevation is not None), key=_row_order)
        unplaced = tuple(row.detail_handle for row in members if row.elevation is None)
        joints = []
        for lower, upper in zip(placed, placed[1:]):
            lower_top = ordered_ends(lower.elevation)[1]
            upper_bottom = ordered_ends(upper.elevation)[0]
            joint = joint_tolerance_m
            if joint and _short_segment((lower.elevation, upper.elevation), joint):
                joint = None
            relation, basis = end_relation(lower_top, upper_bottom, joint_tolerance_m=joint)
            joints.append(SegmentJoint(
                lower_row=lower.detail_handle, upper_row=upper.detail_handle,
                lower_end=lower_top.raw, upper_start=upper_bottom.raw,
                relation=relation, basis=basis,
            ))
        relations = {joint.relation for joint in joints}
        if unplaced:
            status = "incomplete"
        elif relations <= {"joined"}:
            status = "continuous"
        elif relations & {"gap", "overlap"}:
            status = "broken"
        else:
            status = "undetermined"
        result.append(MarkContinuity(
            mark_key=key, rows=tuple(row.detail_handle for row in placed), joints=tuple(joints),
            status=status, unplaced=unplaced,
        ))
    return tuple(result)


def _short_segment(levels: Sequence[LevelRange], length: float) -> bool:
    ends = [ordered_ends(level)[:2] for level in levels]
    found: dict[str, list[float]] = {}
    for pair in ends:
        for end in pair:
            if end.name and end.value_m is not None:
                found.setdefault(level_name_key(end.name), []).append(end.value_m)
    known = {key: values[0] for key, values in found.items() if max(values) - min(values) <= LEVEL_TOLERANCE_M}
    for pair in ends:
        values = [end.value_m if end.value_m is not None else known.get(level_name_key(end.name)) if end.name else None
                  for end in pair]
        if None not in values and values[1] - values[0] <= length + LEVEL_TOLERANCE_M:
            return True
    return False


def _mark_sort_key(key: str) -> tuple[str, int, str]:
    head = key.rstrip("0123456789")
    tail = key[len(head):]
    return (head, int(tail) if tail.isdigit() else -1, key)


def schedule_counts(rows: Iterable[ScheduleRow]) -> dict[str, int]:
    """Coverage counts: rows by state, marks, alias conflicts, kinds of range ends."""

    rows = list(rows)
    lower_names: dict[str, int] = {}
    upper_names: dict[str, int] = {}
    numeric = 0
    for row in rows:
        level = row.elevation
        if level is None:
            continue
        if level.lower.value_m is not None and level.upper.value_m is not None:
            numeric += 1
        if level.lower.value_m is None and level.lower.name:
            lower_names[level.lower.name] = lower_names.get(level.lower.name, 0) + 1
        if level.upper.value_m is None and level.upper.name:
            upper_names[level.upper.name] = upper_names.get(level.upper.name, 0) + 1
    counts = {
        "rows": len(rows),
        "parsed": sum(row.state == "parsed" for row in rows),
        "partial": sum(row.state == "partial" for row in rows),
        "unresolved": sum(row.state == "unresolved" for row in rows),
        "marks": len({row.mark_key for row in rows if row.mark_key}),
        "alias_conflicts": sum(row.alias_conflict for row in rows),
        "numeric_ends": numeric,
        "attached_number_ends": sum(
            1 for row in rows if row.elevation is not None
            for end in (row.elevation.lower, row.elevation.upper) if end.name and end.value_m is not None
        ),
        "detail_agree": sum(row.detail_check.status == "agree" for row in rows),
        "detail_rotated": sum(row.detail_check.status == "rotated" for row in rows),
        "detail_conflict": sum(row.detail_check.status == "conflict" for row in rows),
        "range_outside_band": sum("elevation_outside_band" in row.issues for row in rows),
        "reversed_ranges": sum(row.elevation is not None and ordered_ends(row.elevation)[2] for row in rows),
        "unparsed_rebar_texts": sum(
            spec.state == "unparsed" for row in rows for spec in (row.longitudinal, row.stirrup, *row.side_bars)
        ),
    }
    for name, count in sorted(lower_names.items()):
        counts[f"lower_named:{name}"] = count
    for name, count in sorted(upper_names.items()):
        counts[f"upper_named:{name}"] = count
    return counts


__all__ = [
    "DETAIL_ROLES",
    "ISSUE_MARK_ALIAS",
    "LEVEL_TOLERANCE_M",
    "STYLE_SECTION_DETAIL",
    "STYLE_SECTION_ON_PLAN",
    "ColumnScheduleReading",
    "DetailCheck",
    "MarkContinuity",
    "ScheduleCell",
    "ScheduleRow",
    "SegmentJoint",
    "TextRef",
    "end_relation",
    "inline_rows",
    "read_column_schedule",
    "schedule_continuity",
    "schedule_counts",
]
