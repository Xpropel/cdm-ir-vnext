"""``extract.project_skeleton``: the drawing set's level system as one read-only answer.

The K1 skeleton (``readers/skeleton.py``) holds every level the set writes, the zones each one
applies to and the views that cover them. It is read here through the evidence index, which adds
the general-notes statements that state storey counts or heights; the tool's own cache is keyed by
``skeleton_cache_key``.

``section``:

- ``overview`` (default): a Chinese digest, the stated storey statements, the datum, the level table
  (one source per level), the floor chain of each axis grid with the differences between
  neighbouring levels, the column-plan tiers, the roof segments, what lies below ±0.000, what stays
  undetermined and what is unresolved.
- ``levels``: every source of each level (formal number, drawing id, handles, text), by value range
  or drawing, paged.
- ``views``: each plan view's level span and plan range, paged.

What the drawings write is labelled 图纸写明; a difference or anything else computed here is
labelled 推出. Every source carries the formal number, drawing id and handles that
``review.findings.record`` takes as evidence. Nothing is written to Ground.
"""

from __future__ import annotations

import math
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.envelope import (
    empty_counts,
    envelope_output_schema,
    host_rendered_bytes,
    wrap_empty,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.models import SCOPE_FIELDS, CapabilitySpec
from cdm_ir.capabilities.paging import INLINE_BUDGET, limit_warnings, page_policy
from cdm_ir.capabilities.review_findings_tools import schema_error
from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort
from cdm_ir.disciplines.structure.extractors.readers import skeleton as sk
from cdm_ir.disciplines.structure.extractors.readers.entities import on_cache_clear
from cdm_ir.disciplines.structure.extractors.readers.evidence_index import build_project_evidence

CAPABILITY_ID = "extract.project_skeleton"
TOOL_VERSION = "project-skeleton/1"
SECTIONS = ("overview", "levels", "views")
LEVELS_DEFAULT_LIMIT = 10
LEVELS_LIMIT_MAX = 30
VIEWS_DEFAULT_LIMIT = 20
VIEWS_LIMIT_MAX = 40
SOURCES_MAX = 12
SOURCE_STEPS = (SOURCES_MAX, 6, 3, 1)
HANDLES_MAX = 6
TEXT_MAX = 80
SHORT_TEXT_MAX = 50
STATED_MAX = 6
BOTTOM_SOURCES_MAX = 3
RESPONSE_BUDGET = INLINE_BUDGET - 2_000  # room for the runtime's own warnings
CACHE_LIMIT = 4

INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "section": {
            "type": "string",
            "enum": list(SECTIONS),
            "description": "overview（默认，整套图大局）| levels（每个标高的全部来源）| views（各平面视图的标高段与平面范围）",
        },
        "level_min": {"type": "number", "description": "只看不低于此值的标高（米，相对 ±0.000）"},
        "level_max": {"type": "number", "description": "只看不高于此值的标高（米，相对 ±0.000）"},
        "drawing_id": {
            "type": "string", "minLength": 1, "maxLength": 80,
            "description": "levels / views 只看这张图：正式图号如 03/12，或 drawing_id",
        },
        "page": {"type": "integer", "minimum": 1},
        "limit": {"type": "integer", "minimum": 1},
    },
}
DATA_PROPERTIES: dict[str, Any] = {
    "section": {"type": "string"},
    "digest": {"type": "array"},
    "stated": {"type": "array"},
    "datum": {"type": ["object", "null"]},
    "levels": {"type": "array"},
    "storeys": {"type": "array"},
    "column_tiers": {"type": "array"},
    "roofs": {"type": "array"},
    "below_zero": {"type": "object"},
    "undetermined": {"type": "array"},
    "unresolved": {"type": "array"},
    "views": {"type": "array"},
    "coverage": {"type": "object"},
    "filter": {"type": "object"},
}
PURPOSE = (
    "整套图纸的标高体系（只读，不写 Ground）。section=overview（默认）：中文要点 digest（分清图纸写明与由标高链推出）、"
    "总说明里写明的层数/高度原话、±0.000 的绝对标高、标高表（数值、名称、结构/建筑/底标高、楼面/屋面、适用范围、"
    "来源图号与 handles）、各套轴网的楼面标高链与相邻标高差、柱平面图按图名的分段、屋面各段、±0.000 以下（基础、"
    "局部地下部分）、未定项与未解项；section=levels：每个标高的全部来源；section=views：各平面视图的标高段与平面范围。"
    f"level_min/level_max（米）按标高段筛选，drawing_id 只看一张图；levels 每页默认 {LEVELS_DEFAULT_LIMIT}、"
    f"最多 {LEVELS_LIMIT_MAX}，views 每页默认 {VIEWS_DEFAULT_LIMIT}、最多 {VIEWS_LIMIT_MAX}，翻页用 page。"
    "来源的 drawing_id 与 handles 可直接写进 review.findings.record 的 evidence。"
)

_VALIDATOR = Draft202012Validator(INPUT_SCHEMA)
_NATURE = {sk.NATURE_STRUCTURAL: "结构", sk.NATURE_ARCHITECTURAL: "建筑", sk.NATURE_BOTTOM: "底标高"}
_ROLE = {sk.ROLE_FLOOR: "楼面", sk.ROLE_ROOF: "屋面", sk.ROLE_MEMBER: "构件标高", sk.ROLE_FOUNDATION: "基础"}
_LEVEL_STATUS = {sk.LEVEL_STATED: "图纸写明", sk.LEVEL_BORROWED: "同名借值", sk.LEVEL_UNRESOLVED: "未解"}
_SOURCE_STATUS = {**_LEVEL_STATUS, sk.LEVEL_CONTRADICTS_TITLE: "与图名标高不符"}
_SOURCE_KIND = {
    "view_title": "图名",
    "schedule_range": "柱表区段",
    "slab_note": "板说明",
    "foundation_note": "基础说明",
    "bottom_note": "底标高说明",
    "beam_note": "梁说明",
}
# Which source a short answer cites: a stated value before a borrowed or contradicted one, and a
# note that writes the number before a title, a member note or a schedule cell.
_STATUS_RANK = {sk.LEVEL_STATED: 0, sk.LEVEL_BORROWED: 1, sk.LEVEL_UNRESOLVED: 2, sk.LEVEL_CONTRADICTS_TITLE: 3}
_KIND_RANK = {
    "slab_note": 0, "view_title": 1, "foundation_note": 2, "bottom_note": 2, "beam_note": 3, "schedule_range": 4,
}
_VIEW_TYPE = {
    "slab_plan": "板平面",
    "beam_plan": "梁平面",
    "beam_slab_plan": "梁板平面",
    "column_plan": "柱平面",
    "foundation_plan": "基础平面",
}
_REGISTRATION = {
    sk.STATUS_REGISTERED: "已对上轴网",
    sk.STATUS_PATCHED: "分块对上轴网",
    sk.STATUS_LABEL_CONFLICT: "对上轴网，个别轴号与轴网不一致",
    sk.STATUS_OWN_FRAME: "自成一套轴网",
    sk.STATUS_UNREGISTERED: "未对上轴网",
}
_VIEW_FLAGS = {
    sk.FLAG_BREAK_LINE: "有折断线（分块）",
    sk.FLAG_LABEL_CONFLICT: "轴号与轴网不一致",
    sk.FLAG_BREAK_SYMBOL_MISSING: "折断处没有折断符号",
    sk.FLAG_BREAK_SYMBOL_IGNORED: "折断符号未采用",
    sk.FLAG_BREAK_BEYOND_LABELS: "折断在轴号范围以外",
}
_DATUM_STATUS = {sk.DATUM_STATED: "图纸写明", sk.DATUM_CONFLICT: "图纸写法不一致", sk.DATUM_NOT_STATED: "图纸说明里没有读到"}
_SOLID = (sk.LEVEL_STATED, sk.LEVEL_BORROWED)
_PLACED = (sk.ZONE_ONE, sk.ZONE_SEVERAL)
_TITLE_STATES = "view_title_states:"
_COUNT_RE = re.compile(
    r"(?:地上|地下)\s*(?:\d+|[一二三四五六七八九十两]+)\s*层|层数\s*(?:为|:|：)?\s*(?:\d+|[一二三四五六七八九十两]+)"
)
_HEIGHT_RE = re.compile(r"(?:(?:建筑|房屋|结构)物?总?高度|檐口(?:标)?高度?|层高)\s*(?:均为|为|约|:|：)?\s*\d")


# --------------------------------------------------------------------------- spec


def project_skeleton_spec() -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=CAPABILITY_ID,
        version="1.0.0",
        category="deterministic_extract",
        discipline="structure",
        purpose=PURPOSE,
        input_schema=INPUT_SCHEMA,
        output_schema=envelope_output_schema(DATA_PROPERTIES),
        scopes=tuple(sorted(SCOPE_FIELDS)),
        prerequisites=(),
        consumes=("catalog_source",),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("capability", "schema"),
        failure_modes=("invalid_input", "not_found", "precondition_missing"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(VIEWS_LIMIT_MAX),
    )


# --------------------------------------------------------------------------- the set, cached


@dataclass(frozen=True)
class _Stated:
    """A general-notes statement that states a storey count (``count``) or a height (``height``)."""

    kind: str
    drawing_id: str
    formal_number: str
    handles: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class _Set:
    """``titles``: (drawing id, view key) → the handles of the view's title, from the evidence index."""

    skeleton: sk.ProjectSkeleton
    stated: tuple[_Stated, ...]
    sheets: tuple[tuple[str, str, str], ...]
    titles: Mapping[tuple[str, str], tuple[str, ...]]
    statements_read: bool


_CACHE: OrderedDict[tuple[Any, ...], _Set] = OrderedDict()
_CACHE_LOCK = threading.Lock()


def _clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


on_cache_clear(_clear_cache)


def project_set(port: Any) -> _Set:
    """The skeleton and stated storey statements of ``port`` (cached by ``skeleton_cache_key``).

    The evidence index gives both; when it cannot be built the skeleton alone answers and
    ``statements_read`` is False."""

    key = (TOOL_VERSION,) + sk.skeleton_cache_key(port)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            return cached
    try:
        evidence = build_project_evidence(port)
    except Exception:  # the index only adds the storey statements; the skeleton still answers
        evidence = None
    if evidence is not None:
        found = _Set(
            skeleton=evidence.skeleton,
            stated=_stated(evidence.all_statements),
            sheets=tuple((sheet.drawing_id, sheet.formal_number, sheet.title) for sheet in evidence.sheets),
            titles={
                (entry.drawing_id, entry.view_key): tuple(entry.title_handles)
                for entry in evidence.view_entries if entry.title_handles
            },
            statements_read=True,
        )
    else:
        found = _Set(skeleton=sk.build_skeleton(port), stated=(), sheets=(), titles={}, statements_read=False)
    with _CACHE_LOCK:
        _CACHE[key] = found
        while len(_CACHE) > CACHE_LIMIT:
            _CACHE.popitem(last=False)
    return found


def _stated(statements: Sequence[Any]) -> tuple[_Stated, ...]:
    found: list[_Stated] = []
    seen: set[str] = set()
    for statement in statements:
        text = str(statement.text or "")
        kind = "count" if _COUNT_RE.search(text) else "height" if _HEIGHT_RE.search(text) else None
        if kind is None or text in seen:
            continue
        seen.add(text)
        found.append(_Stated(
            kind=kind,
            drawing_id=statement.drawing_id,
            formal_number=statement.formal_number,
            handles=tuple(statement.handles),
            text=text,
        ))
    return tuple(found)


# --------------------------------------------------------------------------- shared wording


def _m(value: float | None) -> str | None:
    if value is None:
        return None
    if abs(value) < sk.LEVEL_TOL_M:
        return "±0.000"
    return f"{value:.3f}"


def _height(lower: float, upper: float) -> str:
    return f"{round(upper - lower, 3):.3f}"


def _clip(text: str | None, limit: int) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _span(x_range: Sequence[str] | None, y_range: Sequence[str] | None) -> str | None:
    if not x_range or not y_range or None in (*x_range, *y_range):
        return None
    return f"{x_range[0]}-{x_range[1]}/{y_range[0]}-{y_range[1]}"


class _Words:
    """Labels of one skeleton: zones by their axes, drawings in set order, levels by their sources."""

    def __init__(self, found: _Set) -> None:
        skeleton = found.skeleton
        self.skeleton = skeleton
        self.titles = found.titles
        self.order: dict[str, int] = {}
        numbers: dict[str, str] = {}
        for registration in skeleton.registrations:
            self.order.setdefault(registration.drawing_id, len(self.order))
            numbers.setdefault(registration.drawing_id, registration.formal_number)
        for drawing_id, number, _title in found.sheets:
            self.order.setdefault(drawing_id, len(self.order))
            numbers.setdefault(drawing_id, number)
        self.numbers = numbers
        sheets_per_number: dict[str, int] = {}
        for number in numbers.values():
            sheets_per_number[number] = sheets_per_number.get(number, 0) + 1
        self.unique_numbers = {number for number, count in sheets_per_number.items() if number and count == 1}
        self.zones: dict[str, str] = {zone.zone_id: self._zone(zone) for zone in skeleton.zones}
        self.frame_zone = {zone.frame_id: zone.zone_id for zone in skeleton.zones if zone.kind == "frame"}

    def cite(self, drawing_id: str, formal_number: str | None = None) -> str:
        """What ``review.findings.record`` takes as ``drawing_id``: the formal number when it names one sheet."""

        number = formal_number or self.numbers.get(drawing_id, "")
        return number if number in self.unique_numbers else drawing_id

    def title_handles(self, registration: sk.ViewRegistration) -> tuple[str, ...]:
        return registration.level.title_handles or self.titles.get((registration.drawing_id, registration.view_key), ())

    def _zone(self, zone: sk.Zone) -> str:
        span = _span(zone.x_range, zone.y_range)
        if zone.kind != "frame":
            return f"{span} 局部" if span else zone.zone_id
        if zone.frame_id == sk.MAIN_FRAME:
            return f"{span} 全范围" if span else "主轴网全范围"
        frame = self.skeleton.frame(zone.frame_id)
        drawings = sorted({self.numbers.get(drawing_id, drawing_id) for drawing_id, _view in (frame.views if frame else ())})
        return f"另一套轴网（{'、'.join(drawings)}）" if drawings else f"另一套轴网 {zone.frame_id}"

    def zone_list(self, zone_ids: Sequence[str]) -> str:
        frames = [zone_id for zone_id in zone_ids if zone_id in self.frame_zone.values()]
        others = sorted((zone_id for zone_id in zone_ids if zone_id not in frames), key=lambda item: self.zones.get(item, item))
        return "、".join(self.zones.get(zone_id, zone_id) for zone_id in [*frames, *others])

    def where(self, level: sk.Level) -> str:
        if level.zone_status == sk.ZONE_ROOM_ONLY:
            rooms = sorted({source.scope_text for source in level.sources if source.scope_kind == "room" and source.scope_text})
            return "仅房间：" + "、".join(rooms) if rooms else "仅房间"
        if not level.zone_ids:
            return "未定位"
        return self.zone_list(level.zone_ids)

    def ranked(self, level: sk.Level) -> list[sk.LevelSource]:
        return sorted(level.sources, key=lambda source: (
            _STATUS_RANK.get(source.status, 9),
            _KIND_RANK.get(source.source_kind, 9),
            self.order.get(source.drawing_id, len(self.order)),
            source.drawing_id,
            source.handles,
        ))

    def label(self, level: sk.Level) -> str:
        text = _m(level.value_m) or "（无数值）"
        if level.names:
            text += f" {level.names[0]}"
        if level.value_range_m:
            low, high = level.value_range_m
            text += f"（{_m(low)}～{_m(high)}）"
        return text


def _ref(words: _Words, drawing_id: str, formal_number: str | None, handles: Sequence[str]) -> dict[str, Any]:
    """One evidence item as ``review.findings.record`` takes it: ``drawing_id`` and ``handles``."""

    item: dict[str, Any] = {"drawing_id": words.cite(drawing_id, formal_number), "handles": list(handles[:HANDLES_MAX])}
    if len(handles) > HANDLES_MAX:
        item["handle_total"] = len(handles)
    return item


def _source(words: _Words, source: sk.LevelSource, *, text_max: int = TEXT_MAX) -> dict[str, Any]:
    item = _ref(words, source.drawing_id, source.formal_number, source.handles)
    item["kind"] = _SOURCE_KIND.get(source.source_kind, source.source_kind)
    item["text"] = _clip(source.text, text_max)
    if source.status != sk.LEVEL_STATED:
        item["status"] = _SOURCE_STATUS.get(source.status, source.status)
    if source.scope_kind == "room" and source.scope_text:
        item["scope"] = f"房间：{source.scope_text}"
    elif source.scope_kind == "axis_range" and source.scope_text:
        item["scope"] = f"轴线范围：{source.scope_text}"
    titled = [flag[len(_TITLE_STATES):] for flag in source.flags if flag.startswith(_TITLE_STATES)]
    if titled:
        item["note"] = f"所在视图的图名写的是 {'、'.join(titled)}"
    return item


def _level_row(words: _Words, level: sk.Level, *, sources: int, text_max: int = TEXT_MAX) -> dict[str, Any]:
    row: dict[str, Any] = {"level": _m(level.value_m)}
    if level.value_range_m:
        low, high = level.value_range_m
        row["range"] = f"{_m(low)}～{_m(high)}"
    if level.names:
        row["names"] = list(level.names)
    if level.frame_id != sk.MAIN_FRAME:
        row["frame"] = level.frame_id or "未定"
    row["nature"] = _NATURE.get(level.nature, level.nature)
    row["role"] = _ROLE.get(level.role or "", "未定")
    row["where"] = words.where(level)
    row["status"] = _LEVEL_STATUS.get(level.status, level.status)
    if level.support:
        row["drawings"] = level.support
    ranked = words.ranked(level)
    if sources:
        row["evidence"] = [_source(words, source, text_max=text_max) for source in ranked[:sources]]
    if len(ranked) > sources:
        row["sources_total"] = len(ranked)
    return row


def _end_text(end: sk.LevelEndRef | None) -> str | None:
    if end is None:
        return None
    if end.value_m is None:
        return f"{end.name or end.written}（未解）"
    text = _m(end.value_m) or ""
    if end.name:
        text += f" {end.name}"
    if end.status == sk.LEVEL_BORROWED:
        text += "（同名借值）"
    return text


def _ends(registration: sk.ViewRegistration) -> dict[str, sk.LevelEndRef]:
    return {end.end: end for end in registration.level.ends}


# --------------------------------------------------------------------------- the level system


def _solid(level: sk.Level) -> bool:
    """A structural level with a number that applies to a plan area (not only to a room)."""

    return (
        level.value_m is not None
        and level.nature == sk.NATURE_STRUCTURAL
        and level.status in _SOLID
        and level.zone_status in _PLACED
    )


def _value(level: sk.Level) -> float:
    return float(level.value_m if level.value_m is not None else math.inf)


@dataclass(frozen=True)
class _Chain:
    """The levels of one axis grid that apply to its whole plan: floors, then roofs, ascending."""

    frame_id: str
    zone_id: str
    floors: tuple[sk.Level, ...]
    roofs: tuple[sk.Level, ...]

    @property
    def sequence(self) -> tuple[sk.Level, ...]:
        """The floors and the lowest roof, ascending: what the storey heights are the steps of."""

        roof = self.roofs[:1]
        return tuple(sorted((*self.floors, *roof), key=_value))


def _chains(words: _Words) -> list[_Chain]:
    skeleton = words.skeleton
    chains = []
    for frame in skeleton.frames:
        zone_id = words.frame_zone.get(frame.frame_id)
        if zone_id is None:
            continue
        whole = [
            level for level in skeleton.levels
            if level.frame_id == frame.frame_id and _solid(level) and zone_id in level.zone_ids
        ]
        floors = tuple(sorted((level for level in whole if level.role == sk.ROLE_FLOOR), key=_value))
        roofs = tuple(sorted((level for level in whole if level.role == sk.ROLE_ROOF), key=_value))
        if floors or roofs:
            chains.append(_Chain(frame.frame_id, zone_id, floors, roofs))
    return chains


def _step(lower: float, upper: float) -> str:
    return f"{_m(lower)}→{_m(upper)}：{_height(lower, upper)}"


def _steps(levels: Sequence[sk.Level]) -> list[str]:
    return [
        _step(lower.value_m, upper.value_m)
        for lower, upper in zip(levels, levels[1:])
        if lower.value_m is not None and upper.value_m is not None
    ]


def _inside(inner: sk.Zone, outer: sk.Zone) -> bool:
    """``inner`` lies within ``outer``; a zone lies within itself, an unplaced zone within no other."""

    if inner.zone_id == outer.zone_id:
        return True
    if inner.bbox_mm is None or outer.bbox_mm is None:
        return False
    x0, y0, x1, y1 = inner.bbox_mm
    return outer.contains(x0, y0) and outer.contains(x1, y1)


def _locals(words: _Words, chain: _Chain) -> list[dict[str, Any]]:
    """Floors and roofs that apply only to part of the grid, stepped from the whole-grid level below them.

    A level placed on a zone applies on every zone within it, so a zone's steps take those levels
    too; a zone within a larger one gets no row of its own unless it adds a level."""

    skeleton = words.skeleton
    zones = [zone for zone in skeleton.zones if zone.frame_id == chain.frame_id and zone.zone_id != chain.zone_id]
    partial = [
        level for level in skeleton.levels
        if level.frame_id == chain.frame_id and _solid(level) and level.role in (sk.ROLE_FLOOR, sk.ROLE_ROOF)
        and chain.zone_id not in level.zone_ids
    ]
    applying: dict[str, list[sk.Level]] = {}
    for zone in zones:
        around = {other.zone_id for other in zones if _inside(zone, other)}
        applying[zone.zone_id] = sorted((level for level in partial if around.intersection(level.zone_ids)), key=_value)
    rows = []
    for zone in zones:
        own = applying[zone.zone_id]
        if not own:
            continue
        if any(
            other.zone_id != zone.zone_id and _inside(zone, other) and not _inside(other, zone)
            and applying[other.zone_id] == own
            for other in zones
        ):
            continue
        below = [level for level in (*chain.floors, *chain.roofs) if _value(level) < _value(own[0]) - sk.LEVEL_TOL_M]
        base = max(below, key=_value) if below else None
        sequence = [base, *own] if base is not None else own
        row: dict[str, Any] = {
            "where": words.zones.get(zone.zone_id, zone.zone_id),
            "levels": [f"{words.label(level)}（{_ROLE.get(level.role or '', '未定')}）" for level in own],
        }
        if base is not None:
            row["from"] = words.label(base)
        row["heights"] = _steps(sequence)
        rows.append(row)
    return rows


def _storeys(words: _Words, chains: Sequence[_Chain]) -> list[dict[str, Any]]:
    rows = []
    for chain in chains:
        row: dict[str, Any] = {"where": words.zones.get(chain.zone_id, chain.zone_id)}
        if chain.frame_id != sk.MAIN_FRAME:
            row["frame"] = chain.frame_id
        row["floors"] = [_m(level.value_m) for level in chain.floors]
        if chain.roofs:
            row["roofs"] = [words.label(level) for level in chain.roofs]
        row["heights"] = _steps(chain.sequence)
        row["basis"] = "楼面、屋面标高图纸写明；heights 是相邻两个标高之差（推出），不是图纸写的层高"
        local = _locals(words, chain)
        if local:
            row["local"] = local
        rows.append(row)
    return rows


def _tiers(words: _Words) -> list[dict[str, Any]]:
    """Column plans whose titles give a level range: the tiers the set builds its columns in."""

    rows = []
    for registration in words.skeleton.registrations:
        if registration.view_type != "column_plan" or registration.level.kind != "range":
            continue
        ends = _ends(registration)
        lower, upper = ends.get("lower"), ends.get("upper")
        row: dict[str, Any] = {
            **_ref(words, registration.drawing_id, registration.formal_number, words.title_handles(registration)),
            "title": _clip(registration.title, TEXT_MAX),
            "from": _end_text(lower),
            "to": _end_text(upper),
        }
        if lower is not None and upper is not None and lower.value_m is not None and upper.value_m is not None:
            row["height"] = _height(lower.value_m, upper.value_m)
        if registration.zone_ids:
            row["where"] = words.zone_list(registration.zone_ids)
        row["status"] = _LEVEL_STATUS.get(registration.level.status, registration.level.status)
        rows.append(row)
    return rows


def _roofs(words: _Words, chains: Sequence[_Chain]) -> list[str]:
    """Every level above the top whole-grid floor, and the roof names without a number, one line each."""

    skeleton = words.skeleton
    tops = {chain.frame_id: chain.floors[-1].value_m for chain in chains if chain.floors}
    rows = []
    for level in skeleton.levels:
        top = tops.get(level.frame_id or "")
        if level.value_m is None:
            if level.role != sk.ROLE_ROOF:
                continue
        elif top is not None and level.value_m <= top + sk.LEVEL_TOL_M:
            continue
        elif top is None and level.role != sk.ROLE_ROOF:
            continue
        name = words.label(level) if level.value_m is not None else f"{'、'.join(level.names)}（未解）"
        kind = f"{_NATURE.get(level.nature, level.nature)}，{_ROLE.get(level.role or '', '用途未定')}"
        best = words.ranked(level)[:1]
        said = f"；原文“{_clip(best[0].text, SHORT_TEXT_MAX)}”（{best[0].formal_number}）" if best else ""
        rows.append(f"{name}；{kind}；{words.where(level)}{said}")
    return rows


def _grounds(chains: Sequence[_Chain]) -> dict[str, sk.Level]:
    """Each axis grid's ground floor: its whole-grid floor nearest ±0.000."""

    return {chain.frame_id: min(chain.floors, key=lambda level: abs(_value(level))) for chain in chains if chain.floors}


def _underground_views(words: _Words) -> list[sk.ViewRegistration]:
    """Foundation plans and plans whose title says 地下."""

    return [
        registration for registration in words.skeleton.registrations
        if registration.kind == sk.PLAN_KIND
        and (registration.view_type == "foundation_plan" or "地下" in (registration.title or ""))
    ]


def _below_zero(words: _Words, chains: Sequence[_Chain], found: _Set) -> dict[str, Any]:
    skeleton = words.skeleton
    grounds = _grounds(chains)
    block: dict[str, Any] = {}
    main = grounds.get(sk.MAIN_FRAME)
    if main is not None:
        block["ground_floor"] = words.label(main)
        block["floors_below_ground"] = [
            words.label(level) for chain in chains if chain.frame_id == sk.MAIN_FRAME
            for level in chain.floors if _value(level) < _value(main) - sk.LEVEL_TOL_M
        ]
    ground_ids = {level.level_id for level in grounds.values()}
    below = []
    for level in skeleton.levels:
        if level.value_m is None or level.value_m >= -sk.LEVEL_TOL_M or level.level_id in ground_ids:
            continue
        row = _level_row(words, level, sources=BOTTOM_SOURCES_MAX)
        row.pop("drawings", None)
        below.append(row)
    block["levels"] = below
    names = [
        f"{level.names[0] if level.names else level.level_id}（{words.where(level)}，未解）"
        for level in skeleton.levels if level.status == sk.LEVEL_UNRESOLVED and level.role == sk.ROLE_FOUNDATION
    ]
    if names:
        block["foundation_names"] = names
    views = []
    for registration in _underground_views(words):
        row = {
            **_ref(words, registration.drawing_id, registration.formal_number, words.title_handles(registration)),
            "title": _clip(registration.title, TEXT_MAX),
        }
        if registration.zone_ids:
            row["where"] = words.zone_list(registration.zone_ids)
        views.append(row)
    if views:
        block["views"] = views
    sheets = [f"{number}《{title}》" for _drawing_id, number, title in found.sheets if "地下" in (title or "")]
    if sheets:
        block["sheets_named_underground"] = sheets
    return block


def _datum(words: _Words) -> dict[str, Any] | None:
    datum = words.skeleton.datum
    if datum is None:
        return None
    block: dict[str, Any] = {"status": _DATUM_STATUS.get(datum.status, datum.status)}
    if datum.absolute_m is not None:
        block["absolute"] = f"±0.000 相当于{datum.system or ''} {datum.absolute_m:.3f} m"
    block["evidence"] = [
        {**_ref(words, drawing_id, number, handles), "text": _clip(text, TEXT_MAX)}
        for drawing_id, number, handles, text in datum.sources[:3]
    ]
    checks = [
        {
            **_ref(words, check.drawing_id, check.formal_number, check.handles),
            "text": _clip(check.text, SHORT_TEXT_MAX),
            "agrees": "一致" if check.agrees else "不一致" if check.agrees is False else "未比较",
        }
        for check in datum.checks
    ]
    if checks:
        block["checks"] = checks
    absolute = []
    for statement in datum.absolute_statements:
        row = {
            **_ref(words, statement.drawing_id, statement.formal_number, statement.handles),
            "text": _clip(statement.text, SHORT_TEXT_MAX),
        }
        if statement.relative_m is not None:
            row["relative"] = f"{_m(statement.relative_m)}（推出：绝对标高减去 ±0.000 的绝对标高）"
        absolute.append(row)
    if absolute:
        block["absolute_statements"] = absolute
    return block


def _unresolved(words: _Words) -> list[dict[str, Any]]:
    skeleton = words.skeleton
    rows: list[dict[str, Any]] = []
    for level in skeleton.levels:
        if level.status != sk.LEVEL_UNRESOLVED:
            continue
        rows.append({
            "kind": "只有名称",
            "names": list(level.names),
            "where": words.where(level),
            "note": "图上只写了名称，整套图没有读到同名标高的数值",
            "evidence": [_source(words, source, text_max=SHORT_TEXT_MAX) for source in words.ranked(level)[:1]],
        })
    for level in skeleton.levels:
        for source in level.sources:
            if source.status == sk.LEVEL_CONTRADICTS_TITLE:
                cited = _source(words, source, text_max=SHORT_TEXT_MAX)
                cited["source"] = cited.pop("kind")
                rows.append({"kind": "说明与图名标高不符", "level": _m(level.value_m), **cited})
    for level in skeleton.levels:
        if level.value_m is None or level.zone_status != sk.ZONE_NONE or level.status == sk.LEVEL_UNRESOLVED:
            continue
        only_schedules = all(source.source_kind == "schedule_range" for source in level.sources)
        rows.append({
            "kind": "未定位",
            "level": _m(level.value_m),
            "note": "只见于柱表区段，平面位置未知" if only_schedules else "平面位置未知",
            "evidence": [_source(words, source, text_max=SHORT_TEXT_MAX) for source in words.ranked(level)[:1]],
        })
    for registration in skeleton.registrations:
        if registration.kind != sk.PLAN_KIND or registration.status != sk.STATUS_UNREGISTERED:
            continue
        reason = str(registration.reason or "")
        rows.append({
            "kind": "平面未对上轴网",
            **_ref(words, registration.drawing_id, registration.formal_number, words.title_handles(registration)),
            "title": _clip(registration.title, TEXT_MAX),
            "note": "比例或单位没读出，平面范围和标高未知" if reason.startswith("unit_unresolved") else "没能对上轴网，平面范围未知",
        })
    for drawing_id, reason in skeleton.missing_sheets:
        rows.append({"kind": "图纸读不出", "drawing_id": words.cite(drawing_id), "note": reason})
    return rows


def _undetermined(words: _Words, found: _Set, chains: Sequence[_Chain]) -> list[dict[str, Any]]:
    skeleton = words.skeleton
    items: list[dict[str, Any]] = []
    counts = [statement for statement in found.stated if statement.kind == "count"]
    main = next((chain for chain in chains if chain.frame_id == sk.MAIN_FRAME), chains[0] if chains else None)
    whole_tiers = [
        registration for registration in skeleton.registrations
        if registration.view_type == "column_plan" and registration.level.kind == "range"
        and main is not None and main.zone_id in registration.zone_ids
    ]
    if counts:
        where = words.zones.get(main.zone_id, "") if main is not None else ""
        floors = len(main.floors) if main is not None else 0
        items.append({
            "what": "层数计数口径",
            "note": (
                f"图纸写明“{_clip(counts[0].text, SHORT_TEXT_MAX)}”，没有写哪些标高计为一层；"
                f"{where}有 {floors} 个楼面标高，柱平面图按图名分 {len(whole_tiers)} 段"
            ),
        })
    elif found.statements_read:
        items.append({"what": "层数", "note": "图纸说明里没有读到层数的写法"})
    if found.statements_read and not any(statement.kind == "height" for statement in found.stated):
        items.append({"what": "层高", "note": "图纸说明里没有读到写明的层高或建筑高度；层高只能由相邻标高之差推出"})
    for chain in chains:
        if not chain.floors or not chain.roofs:
            continue
        top, roof = chain.floors[-1], chain.roofs[0]
        between = [
            level for level in skeleton.levels
            if level.frame_id == chain.frame_id and level.value_m is not None and level.nature == sk.NATURE_STRUCTURAL
            and level.status in _SOLID and _value(top) + sk.LEVEL_TOL_M < level.value_m < _value(roof) - sk.LEVEL_TOL_M
        ]
        if not between:
            continue
        bases = {top.level_id: top}
        for registration in skeleton.registrations:
            ends = _ends(registration)
            lower, upper = ends.get("lower"), ends.get("upper")
            if (
                registration.view_type == "column_plan" and lower is not None and upper is not None
                and upper.level_id == roof.level_id and lower.level_id is not None
            ):
                base = skeleton.level(lower.level_id)
                if base is not None and base.value_m is not None:
                    bases.setdefault(base.level_id, base)
        candidates = [*between, roof]
        steps = [
            _step(base.value_m, level.value_m)
            for base in sorted(bases.values(), key=_value) for level in candidates
        ]
        items.append({
            "what": "顶部算到哪个标高",
            "note": (
                f"{words.zones.get(chain.zone_id, chain.zone_id)}的顶部可取 "
                f"{' 或 '.join(f'{words.label(level)}（{words.where(level)}）' for level in candidates)}，"
                f"图纸没有说明顶层（或顶段柱）算到哪一个；按两者推出的高度 {'、'.join(steps)}"
            ),
        })
    if main is not None and main.floors:
        ground = min(main.floors, key=lambda level: abs(_value(level)))
        basement = [level for level in main.floors if _value(level) < _value(ground) - sk.LEVEL_TOL_M]
        if not basement:
            bottoms = sorted({
                _m(level.value_m) for level in skeleton.levels
                if level.value_m is not None and level.value_m < -sk.LEVEL_TOL_M and level.nature == sk.NATURE_BOTTOM
            }, key=lambda text: -float(text))
            note = f"{_m(ground.value_m)} 以下没有读到楼面标高，地下层高无法由标高链推出"
            if bottoms:
                note += f"；以下只有底标高 {'、'.join(bottoms)}"
            local = [
                f"{_clip(registration.title, SHORT_TEXT_MAX)}（{registration.formal_number}，{words.zone_list(registration.zone_ids)}）"
                for registration in _underground_views(words)
                if registration.zone_ids and main.zone_id not in registration.zone_ids
            ]
            if local:
                note += f"；只在局部范围的地下平面：{'、'.join(local)}"
            items.append({"what": "地下层高", "note": note + "（见 below_zero）"})
    return items


def _cautions(words: _Words) -> list[str]:
    skeleton = words.skeleton
    lines = []
    rooms = [
        f"{_m(level.value_m)}（{words.where(level)}）" for level in skeleton.levels
        if level.value_m is not None and level.zone_status == sk.ZONE_ROOM_ONLY
    ]
    if rooms:
        lines.append(f"【注意】{'、'.join(rooms)} 只用于所注房间，不能当整层楼面，也不能用来算整层层高")
    members = [_m(level.value_m) for level in skeleton.levels if level.value_m is not None and level.role == sk.ROLE_MEMBER]
    if members:
        lines.append(f"【注意】{'、'.join(members)} 是构件标高（如吊车梁），不是楼面")
    local = [
        f"{_m(level.value_m)}（{words.where(level)}）" for level in skeleton.levels
        if _solid(level) and level.role in (sk.ROLE_FLOOR, sk.ROLE_ROOF)
        and not any(zone_id in words.frame_zone.values() for zone_id in level.zone_ids)
    ]
    if local:
        lines.append(f"【注意】{'、'.join(local)} 只用于局部轴线范围，不是整层")
    return lines


def _digest(words: _Words, found: _Set, chains: Sequence[_Chain], tiers: Sequence[Mapping[str, Any]],
            undetermined: Sequence[Mapping[str, Any]]) -> list[str]:
    lines = [f"【图纸写明】{statement.formal_number}：{_clip(statement.text, SHORT_TEXT_MAX)}" for statement in found.stated[:2]]
    datum = words.skeleton.datum
    if datum is not None and datum.absolute_m is not None and datum.sources:
        lines.append(f"【图纸写明】±0.000 相当于{datum.system or ''} {datum.absolute_m:.3f} m（{datum.sources[0][1]}）")
    for chain in chains:
        where = words.zones.get(chain.zone_id, chain.zone_id)
        floors = "、".join(_m(level.value_m) or "" for level in chain.floors) or "无"
        roof = words.label(chain.roofs[0]) if chain.roofs else "未读到"
        lines.append(f"【图纸写明】{where}：楼面标高 {floors}；最低屋面 {roof}")
        steps = _steps(chain.sequence)
        if steps:
            lines.append(f"【标高链推出】{where}相邻标高差（m，不是图纸写的层高）{'、'.join(steps)}")
        for row in _locals(words, chain):
            lines.append(f"【图纸写明】{row['where']}：{'、'.join(row['levels'])}")
    spans = [f"{tier['from']}→{tier['to']}（{tier['drawing_id']}）" for tier in tiers]
    if spans:
        lines.append(f"【图纸写明】柱平面图按图名分段：{'；'.join(spans)}")
        heights = [f"{tier['height']}（{tier['drawing_id']}）" for tier in tiers if tier.get("height")]
        if heights:
            lines.append(f"【标高链推出】各段两端标高之差（m）{'、'.join(heights)}")
    lines.extend(f"【未定】{item['what']}：{item['note']}" for item in undetermined)
    lines.extend(_cautions(words))
    return lines


# --------------------------------------------------------------------------- views


def _view_row(words: _Words, registration: sk.ViewRegistration) -> dict[str, Any]:
    row: dict[str, Any] = {
        **_ref(words, registration.drawing_id, registration.formal_number, words.title_handles(registration)),
        "title": _clip(registration.title, TEXT_MAX),
    }
    row["type"] = _VIEW_TYPE.get(registration.view_type or "", "平面")
    ends = _ends(registration)
    if registration.level.kind == "single":
        row["level"] = _end_text(ends.get("at"))
    elif registration.level.kind == "range":
        lower, upper = ends.get("lower"), ends.get("upper")
        row["from"], row["to"] = _end_text(lower), _end_text(upper)
        if lower is not None and upper is not None and lower.value_m is not None and upper.value_m is not None:
            row["height"] = _height(lower.value_m, upper.value_m)
    else:
        row["level"] = "图名没有标高"
    if registration.level.scope:
        row["level_scope"] = registration.level.scope
    extent = registration.extent
    if extent is not None:
        row["plan_range"] = _span(extent.x_range, extent.y_range) or "自有轴网（无轴号）"
        if len(extent.boxes_mm) > 1:
            row["pieces"] = len(extent.boxes_mm)
    if registration.zone_ids:
        row["where"] = words.zone_list(registration.zone_ids)
    row["registration"] = _REGISTRATION.get(registration.status, registration.status)
    if registration.status == sk.STATUS_UNREGISTERED:
        reason = str(registration.reason or "")
        row["note"] = "比例或单位没读出" if reason.startswith("unit_unresolved") else "没能对上轴网"
    flags = [_VIEW_FLAGS.get(flag, flag) for flag in registration.flags]
    if flags:
        row["flags"] = flags
    return row


def _view_span(registration: sk.ViewRegistration) -> tuple[float, float] | None:
    ends = _ends(registration)
    if registration.level.kind == "single":
        at = ends.get("at")
        return (at.value_m, at.value_m) if at is not None and at.value_m is not None else None
    if registration.level.kind != "range":
        return None
    lower, upper = ends.get("lower"), ends.get("upper")
    low = lower.value_m if lower is not None and lower.value_m is not None else -math.inf
    high = upper.value_m if upper is not None and upper.value_m is not None else math.inf
    return None if math.isinf(low) and math.isinf(high) else (low, high)


# --------------------------------------------------------------------------- query and envelopes


@dataclass(frozen=True)
class _Query:
    section: str
    level_min: float | None
    level_max: float | None
    drawing: str | None
    page: int
    limit: int
    requested_limit: int | None
    limit_cap: int

    @property
    def ranged(self) -> bool:
        return self.level_min is not None or self.level_max is not None

    def holds(self, value: float | None) -> bool:
        if value is None:
            return not self.ranged
        low = -math.inf if self.level_min is None else self.level_min - sk.LEVEL_TOL_M
        high = math.inf if self.level_max is None else self.level_max + sk.LEVEL_TOL_M
        return low <= value <= high

    def overlaps(self, span: tuple[float, float] | None) -> bool:
        if not self.ranged:
            return True
        if span is None:
            return False
        low = -math.inf if self.level_min is None else self.level_min - sk.LEVEL_TOL_M
        high = math.inf if self.level_max is None else self.level_max + sk.LEVEL_TOL_M
        return span[0] <= high and span[1] >= low

    def args(self) -> dict[str, Any]:
        found: dict[str, Any] = {"section": self.section}
        if self.level_min is not None:
            found["level_min"] = self.level_min
        if self.level_max is not None:
            found["level_max"] = self.level_max
        if self.drawing:
            found["drawing_id"] = self.drawing
        if self.section != "overview":
            found["limit"] = self.limit
        return found

    def filter_block(self, drawing_number: str | None) -> dict[str, Any]:
        block: dict[str, Any] = {}
        if self.level_min is not None:
            block["level_min"] = _m(self.level_min)
        if self.level_max is not None:
            block["level_max"] = _m(self.level_max)
        if self.drawing:
            block["drawing_id"] = drawing_number or self.drawing
        return block


def _query(parameters: Mapping[str, Any]) -> _Query | dict[str, Any]:
    section = str(parameters.get("section") or "overview")
    level_min = parameters.get("level_min")
    level_max = parameters.get("level_max")
    if level_min is not None and level_max is not None and float(level_min) > float(level_max):
        return wrap_error(
            CAPABILITY_ID, "invalid_args", f"level_min {level_min} 大于 level_max {level_max}。",
            recovery_hint="level_min 写较低的标高、level_max 写较高的标高（米）。",
            details={"field": "level_min"},
        )
    default, cap = {
        "levels": (LEVELS_DEFAULT_LIMIT, LEVELS_LIMIT_MAX),
        "views": (VIEWS_DEFAULT_LIMIT, VIEWS_LIMIT_MAX),
    }.get(section, (0, 0))
    requested = parameters.get("limit")
    limit = min(int(requested), cap) if requested is not None and cap else default
    drawing = str(parameters.get("drawing_id") or "").strip() or None
    return _Query(
        section=section,
        level_min=None if level_min is None else float(level_min),
        level_max=None if level_max is None else float(level_max),
        drawing=drawing,
        page=int(parameters.get("page") or 1),
        limit=limit,
        requested_limit=None if requested is None else int(requested),
        limit_cap=cap,
    )


def _paged(summary: str, data: dict[str, Any], *, query: _Query, total: int, shown: int,
           warnings: list[str], hints: list[dict[str, Any]]) -> dict[str, Any]:
    more = query.page * query.limit < total
    if query.requested_limit is not None:
        warnings[:0] = limit_warnings(
            query.requested_limit, query.limit_cap, more=f"继续翻页请用 page = {query.page + 1}。" if more else "",
        )
    if more:
        hints.insert(0, {
            "tool": CAPABILITY_ID,
            "why": f"还有 {total - (query.page - 1) * query.limit - shown} 条未显示，翻到第 {query.page + 1} 页",
            "args": {**query.args(), "page": query.page + 1},
        })
    page = {"page": query.page, "limit": query.limit, "next": query.page + 1 if more else None}
    if not shown:
        if total:
            warnings.append(f"page {query.page} 超出范围：共 {total} 条、{-(-total // query.limit)} 页。")
        return wrap_empty(CAPABILITY_ID, summary, data, total=total, page=page, warnings=warnings, next_hints=hints[:3])
    counts = empty_counts(total=total, returned=shown, truncated=more)
    wrap = wrap_truncated if more else wrap_ok
    return wrap(CAPABILITY_ID, summary, data, counts=counts, page=page, warnings=warnings, next_hints=hints[:3])


def _range_text(query: _Query) -> str:
    if query.level_min is not None and query.level_max is not None:
        return f"{_m(query.level_min)}～{_m(query.level_max)} 之间"
    if query.level_min is not None:
        return f"不低于 {_m(query.level_min)} "
    if query.level_max is not None:
        return f"不高于 {_m(query.level_max)} "
    return ""


def _coverage(found: _Set) -> dict[str, Any]:
    skeleton = found.skeleton
    block: dict[str, Any] = {
        "sheets": len({registration.drawing_id for registration in skeleton.registrations}),
        "plan_views": sum(1 for registration in skeleton.registrations if registration.kind == sk.PLAN_KIND),
        "levels": len(skeleton.levels),
        "frames": [frame.frame_id for frame in skeleton.frames],
        "skeleton": f"{skeleton.skeleton_version} {skeleton.fingerprint[:19]}",
        "read_from": "图名、柱表区段、板/梁/基础说明里的标高；立面、剖面和详图里的标高符号不在其中",
    }
    if not found.statements_read:
        block["statements"] = "图纸说明索引没有建成，层数、高度的原话未列出"
    if skeleton.missing_sheets:
        block["missing_sheets"] = [drawing_id for drawing_id, _reason in skeleton.missing_sheets]
    return block


def _overview(found: _Set, query: _Query) -> dict[str, Any]:
    words = _Words(found)
    skeleton = found.skeleton
    chains = _chains(words)
    tiers = _tiers(words)
    undetermined = _undetermined(words, found, chains)
    warnings: list[str] = []
    if query.drawing or query.requested_limit is not None or query.page != 1:
        warnings.append("overview 不分页、不按图筛选，page、limit、drawing_id 已忽略；按图看请用 section=levels 或 views。")
    levels = [level for level in skeleton.levels if query.holds(level.value_m)]
    data: dict[str, Any] = {
        "section": "overview",
        "digest": _digest(words, found, chains, tiers, undetermined),
        "stated": [
            {
                **_ref(words, statement.drawing_id, statement.formal_number, statement.handles),
                "text": _clip(statement.text, TEXT_MAX),
            }
            for statement in found.stated[:STATED_MAX]
        ],
        "datum": _datum(words),
        "levels": [_level_row(words, level, sources=1, text_max=SHORT_TEXT_MAX) for level in levels],
        "storeys": _storeys(words, chains),
        "column_tiers": tiers,
        "roofs": _roofs(words, chains),
        "below_zero": _below_zero(words, chains, found),
        "undetermined": undetermined,
        "unresolved": _unresolved(words),
        "coverage": _coverage(found),
    }
    if query.ranged:
        data["filter"] = query.filter_block(None)
        warnings.append(f"标高表只列 {_range_text(query)}的标高；其余各块是整套图。")
    if host_rendered_bytes(data) > RESPONSE_BUDGET:
        for row in data["levels"]:
            row.pop("evidence", None)
        warnings.append("结果过长，标高表未附来源；各标高的来源用 section=levels 按标高段查看。")
    main = next((chain for chain in chains if chain.frame_id == sk.MAIN_FRAME), chains[0] if chains else None)
    if main is not None and main.floors:
        roof = f"最低屋面 {_m(main.roofs[0].value_m)}" if main.roofs else "未读到屋面"
        span = f"楼面 {_m(main.floors[0].value_m)}～{_m(main.floors[-1].value_m)} 共 {len(main.floors)} 个，{roof}"
    else:
        span = "没有读到整层楼面标高"
    unresolved = sum(1 for level in skeleton.levels if level.status == sk.LEVEL_UNRESOLVED)
    summary = (
        f"整套图标高体系：{len(skeleton.levels)} 个标高，{span}；未定 {len(undetermined)} 项、"
        f"只有名称的标高 {unresolved} 个。写明与推出见 digest。"
    )
    hints = [
        {"tool": CAPABILITY_ID, "why": "看各标高的全部来源，可加 level_min/level_max 只看一段", "args": {"section": "levels"}},
        {"tool": CAPABILITY_ID, "why": "看各平面视图覆盖的标高段与平面范围", "args": {"section": "views"}},
        {"tool": "review.findings.record", "why": "evidence 写这里给的 drawing_id 与 handles"},
    ]
    if not levels:
        return wrap_empty(CAPABILITY_ID, summary, data, total=0, warnings=warnings, next_hints=hints)
    return wrap_ok(
        CAPABILITY_ID, summary, data,
        counts=empty_counts(total=len(levels), returned=len(levels)),
        warnings=warnings, next_hints=hints,
    )


def _levels_page(found: _Set, query: _Query, drawing: str | None) -> dict[str, Any]:
    words = _Words(found)
    picked = [
        level for level in found.skeleton.levels
        if query.holds(level.value_m) and (drawing is None or any(source.drawing_id == drawing for source in level.sources))
    ]
    start = (query.page - 1) * query.limit
    shown = picked[start:start + query.limit]
    number = words.numbers.get(drawing or "", drawing)
    warnings: list[str] = []

    def listed(level: sk.Level) -> list[sk.LevelSource]:
        ranked = words.ranked(level)
        return ranked if drawing is None else [source for source in ranked if source.drawing_id == drawing]

    def rows(sources: int) -> list[dict[str, Any]]:
        built = []
        for level in shown:
            row = _level_row(words, level, sources=0)
            own = listed(level)
            row["evidence"] = [_source(words, source) for source in own[:sources]]
            row["sources_total"] = len(level.sources)
            if drawing is not None:
                row["sources_on_drawing"] = len(own)
            built.append(row)
        return built

    data: dict[str, Any] = {"section": "levels", "levels": []}
    cap = SOURCE_STEPS[0]
    for cap in SOURCE_STEPS:
        data["levels"] = rows(cap)
        if host_rendered_bytes(data) <= RESPONSE_BUDGET:
            break
    if any(len(listed(level)) > cap for level in shown):
        warnings.append(
            f"有的标高来源较多，每个只列前 {cap} 条（写明数值的说明在前、柱表区段在后）；sources_total 是全部来源数，"
            "用 drawing_id 可只看一张图上的来源。"
        )
    block = query.filter_block(number)
    if block:
        data["filter"] = block
    scope = f"{number} 上写到的" if drawing else ""
    summary = f"{scope}{_range_text(query)}标高共 {len(picked)} 个，本页 {len(shown)} 个。"
    hints: list[dict[str, Any]] = [{"tool": "review.findings.record", "why": "evidence 写这里给的 drawing_id 与 handles"}]
    return _paged(summary, data, query=query, total=len(picked), shown=len(shown), warnings=warnings, hints=hints)


def _views_page(found: _Set, query: _Query, drawing: str | None) -> dict[str, Any]:
    words = _Words(found)
    picked = [
        registration for registration in found.skeleton.registrations
        if registration.kind == sk.PLAN_KIND
        and (drawing is None or registration.drawing_id == drawing)
        and query.overlaps(_view_span(registration))
    ]
    start = (query.page - 1) * query.limit
    shown = picked[start:start + query.limit]
    number = words.numbers.get(drawing or "", drawing)
    data: dict[str, Any] = {"section": "views", "views": [_view_row(words, registration) for registration in shown]}
    block = query.filter_block(number)
    if block:
        data["filter"] = block
    warnings: list[str] = []
    if query.ranged:
        unvalued = sum(
            1 for registration in found.skeleton.registrations
            if registration.kind == sk.PLAN_KIND and (drawing is None or registration.drawing_id == drawing)
            and _view_span(registration) is None
        )
        if unvalued:
            warnings.append(f"另有 {unvalued} 个平面视图的图名没有标高数值（没写或只写了名称），按标高段筛选时不列出；不带 level_min/level_max 可看到全部。")
    scope = f"{number} 上" if drawing else ""
    summary = f"{scope}{_range_text(query)}平面视图共 {len(picked)} 个，本页 {len(shown)} 个。"
    hints: list[dict[str, Any]] = [{"tool": "review.findings.record", "why": "图名的 drawing_id 与 handles 可作证据"}]
    return _paged(summary, data, query=query, total=len(picked), shown=len(shown), warnings=warnings, hints=hints)


# --------------------------------------------------------------------------- executor


def make_project_skeleton_executor(port: Any | None) -> Callable[..., dict[str, Any]]:
    """``extract.project_skeleton`` on ``port`` (a sheet port; None answers ``precondition_missing``)."""

    def execute_project_skeleton(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        del context
        invalid = schema_error(CAPABILITY_ID, _VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        query = _query(parameters)
        if not isinstance(query, _Query):
            return query
        if port is None or not port.drawing_ids():
            return wrap_error(
                CAPABILITY_ID, "precondition_missing", "没有可读的图纸编译产物：工程还没有编译图纸，或运行目录未就绪。",
            )
        drawing = None
        if query.drawing:
            drawing = port.resolve_drawing_id(query.drawing)
            if drawing is None:
                return wrap_error(
                    CAPABILITY_ID, "not_found", f"图集中没有这张图：{query.drawing}。",
                    recovery_hint="drawing_id 写正式图号（如 03/12）或图纸的 drawing_id；不确定时不传，先看 overview。",
                )
        try:
            found = project_set(port)
        except Exception as error:  # an unreadable set answers as an envelope, not a crash of the turn
            return wrap_error(
                CAPABILITY_ID, "internal", "整套图的标高骨架没有建成。",
                details={"reason": type(error).__name__},
            )
        if query.section == "levels":
            return _levels_page(found, query, drawing)
        if query.section == "views":
            return _views_page(found, query, drawing)
        return _overview(found, query)

    execute_project_skeleton.capability_id = CAPABILITY_ID  # type: ignore[attr-defined]
    execute_project_skeleton.enabled = True  # type: ignore[attr-defined]
    execute_project_skeleton.read_only = True  # type: ignore[attr-defined]
    execute_project_skeleton.deterministic = True  # type: ignore[attr-defined]
    return execute_project_skeleton


def executors(*, compiler_outputs_dir: Any | None = None) -> dict[str, Callable[..., dict[str, Any]]]:
    port = CompilerSheetEntityPort(compiler_outputs_dir) if compiler_outputs_dir else None
    return {CAPABILITY_ID: make_project_skeleton_executor(port)}


__all__ = [
    "CAPABILITY_ID",
    "INPUT_SCHEMA",
    "LEVELS_LIMIT_MAX",
    "VIEWS_LIMIT_MAX",
    "executors",
    "make_project_skeleton_executor",
    "project_set",
    "project_skeleton_spec",
]
