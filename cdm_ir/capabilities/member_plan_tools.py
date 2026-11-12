"""``review.member_against_plan``: each drawing parameter of one member, looked up in the plan's own words.

The member is a fact the column and slab extractors wrote to Ground: a marked slab
(``slab_instance``), a column on a plan (``column_instance``) or a column-table row
(``schedule_row``). Its drawing values (a slab's thickness, bottom and top level, concrete
grade, impermeability, the cushion under it and where it sits; a column's section, level
band and grade, the grade from the strength notes whose level band covers the column's) are
looked up in the plan: paragraphs, the text boxes of its figures and, while transcripts are
shown, the stored transcripts of its pictures. A value counts only next to words naming an
object: the member's mark, its kind (with or without its zone, axes or level band), a generic
word such as 基础, or another member. Each parameter ends as stated_same, stated_different
(the member or its kind named, never a generic word or another object), plan_scope_unbound (the
drawing's value under a generic word only), not_mentioned or needs_review. Read only: no model,
nothing written.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.column_slab_tools import COLUMN_INSTANCE_KIND, SCHEDULE_ROW_KIND, SLAB_INSTANCE_KIND
from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_FIELD,
    DRAWING_IDS_MAX,
    DrawingScope,
    DrawingScopeError,
    drawing_ids_property,
    elsewhere_hints,
    elsewhere_warning,
    prepend_hints,
    resolve_drawing_scope,
    scope_error as drawing_scope_error,
)
from cdm_ir.capabilities.envelope import (
    empty_counts,
    empty_refs,
    envelope_output_schema,
    host_rendered_bytes,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.foundation_tools import CAPABILITY_ID as FOUNDATION_EXTRACTOR_ID
from cdm_ir.capabilities.models import SCOPE_FIELDS, CapabilitySpec
from cdm_ir.capabilities.paging import INLINE_BUDGET, page_policy
from cdm_ir.capabilities.plan_tools import (
    FIGURE_TEXT_LABEL,
    IncompletePlanIndexError,
    _body_rows,
    _context_scope,
    _image_switch,
    _latest_facts,
    _member_pattern,
    _resolve_index,
    _value,
)
from cdm_ir.capabilities.review_findings_tools import image_places, schema_error, section_labels
from cdm_ir.capabilities.review_tools import (
    DRAWING_CANDIDATE_FACT_KINDS,
    _drawing_candidate,
    _latest_many,
    _publication_is_active,
)
from cdm_ir.plan.image_transcripts import TRANSCRIPT_LABEL, TRANSCRIPTS_WARNING
from cdm_ir.plan.images import ELIGIBLE, unique_images
from cdm_ir.plan.inbox import parse_inbox_document_cached
from cdm_ir.review.evidence_boxes import drawing_catalog, formal_number_label


MEMBER_AGAINST_PLAN_ID = "review.member_against_plan"
MEMBERS_MAX = 4
SAYINGS_MAX = 3  # plan statements one item lists
QUOTE_MAX = 120
NOTE_MAX = 120  # review.findings.record's evidence note
EVIDENCE_MAX = 3
HANDLES_MAX = 6
RESPONSE_BUDGET = INLINE_BUDGET - 2_000  # room for the runtime's own warnings
LEVEL_TOLERANCE_M = 0.0015
LENGTH_TOLERANCE_MM = 0.5

STATED_SAME = "stated_same"
STATED_DIFFERENT = "stated_different"
PLAN_SCOPE_UNBOUND = "plan_scope_unbound"
NOT_MENTIONED = "not_mentioned"
NEEDS_REVIEW = "needs_review"
VERDICTS = (NOT_MENTIONED, STATED_DIFFERENT, NEEDS_REVIEW, PLAN_SCOPE_UNBOUND, STATED_SAME)

# How a plan statement is tied to the member, closest first.
NAMED = "named"  # the member's mark
SCOPED = "scoped"  # its kind (or zone) with its zone, axes or a level band covering it
KIND = "kind"  # its kind only
GENERIC = "generic"  # a generic word only (基础, 地下构件, ±0.0以下)
MIXED = "mixed"  # a generic word next to another member: may or may not cover this one
OTHER = "other"  # another member, or a level band apart from this member's
BOUND = (NAMED, SCOPED, KIND)
_UNBOUND = "作用域未绑定"  # the plan's words reach the member only through a generic word

# Parameter value kinds.
LENGTH = "length_mm"
LEVEL = "level_m"
GRADE = "grade"
IMPERMEABILITY = "impermeability"
SECTION = "section_mm"
LOCATION = "location"
BAND = "level_band"
MEMBER = "member"
CUSHION = "cushion"

_JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
MEMBER_AGAINST_PLAN_INPUT: dict[str, Any] = {
    "$schema": _JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id"],
    "properties": {
        "inbox_entry_id": {
            "type": "string", "minLength": 1, "maxLength": 200, "description": "被核对方案的 inbox_entry_id",
        },
        "fact_refs": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 200},
            "minItems": 1,
            "maxItems": MEMBERS_MAX,
            "uniqueItems": True,
            "description": (
                "构件事实的 fact_ref（extract.slab_extractor 的编号板，extract.column_extractor 的柱实例或柱表行），"
                f"最多 {MEMBERS_MAX} 个；与 mark 二选一"
            ),
        },
        "mark": {
            "type": "string", "minLength": 1, "maxLength": 40,
            "description": "构件编号（如 KZ-1）：在提取器已写入的编号板、柱实例里找；与 fact_refs 二选一，给 mark 时必须给 drawing_ids",
        },
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"只配合 mark，且给 mark 时必填，1～{DRAWING_IDS_MAX} 张：只取这几张图上的同号构件（写 ui.catalog.sheets 的 drawing_id，"
            "标题栏图号如 03/12 也认）；其他图上还有同号构件时会提示在哪些图"
        ),
    },
}
MEMBER_PLAN_DATA_PROPERTIES: dict[str, Any] = {
    "inbox_entry_id": {"type": "string"},
    "members": {"type": "array"},
    "verdict_counts": {"type": "object"},
    "plan_scope": {"type": "object"},
    "missing_refs": {"type": "array"},
}
_VALIDATOR = Draft202012Validator(MEMBER_AGAINST_PLAN_INPUT)
NEXT_HINTS = [
    {
        "tool": "review.findings.record",
        "why": "not_mentioned 的每项记“方案未写”（missing_in_plan），plan_scope_unbound 记口径未声明（scope_mismatch），"
               "evidence 照抄该项的 evidence；stated_different 读 plan 原文确认后再记冲突；needs_review 先看 note",
    },
    {"tool": "plan.read", "why": "按 section_path 读方案原文核对 stated_same / stated_different 的说法"},
]

# Object words. Longest first wins where words overlap (构造柱 before 柱, 基础底板 before 基础底).
_RAFT_KIND = ("筏板基础", "筏形基础", "基础筏板", "基础底板", "筏板", "底板")
_FLOOR_SLAB_KIND = ("现浇楼板", "现浇板", "楼板", "屋面板")
_COLUMN_KIND = ("框架柱", "柱")
_CUSHION_KIND = ("垫层",)
_BELOW_GRADE = ("地下构件", "地下结构", "地下室", "地下部分", "基础")
_ABOVE_GRADE = ("上部结构", "主体结构", "竖向构件", "结构构件")
_OTHER_WORDS = (
    "非结构构件", "构造柱", "框架柱", "柱帽", "柱", "框架梁", "基础梁", "地梁", "连梁", "圈梁", "过梁", "梁",
    "剪力墙", "挡土墙", "外墙", "内墙", "导墙", "墙", "楼梯", "电梯基坑", "电梯井", "集水坑", "基坑",
    "承台", "独立基础", "条形基础", "后浇带", "垫层", "顶板", "楼板", "屋面板", "现浇板", "窗台板",
    "窗台梁", "窗台", "坡道", "板",
)
_LEVEL_NAMES = ("基础顶面", "基础顶", "基础底面", "基础底", "基础面")  # level names, not members
_FOUNDATION_SLABS = frozenset({"raft", "foundation", "foundation_slab", "raft_foundation"})
_DERIVED_BASES = frozenset({"derived_bottom_plus_thickness", "derived_top_minus_thickness"})

_MARK_ROLE, _KIND_ROLE, _ZONE_ROLE, _GENERIC_ROLE, _BAND_ROLE, _OTHER_ROLE, _LEVEL_ROLE = (
    "mark", "kind", "zone", "generic", "band", "other", "level",
)
_GROUP_GLUE = re.compile(r"[、,，/及和与\s]*")
_SENTENCE_END = re.compile(r"(?<=[。;；!！?？\n])")
_CLAUSE_END = re.compile(r"(?<=[,，])")
_MINUS = "-−－–—"
_GRADE = re.compile(r"(?<![A-Za-z0-9])[Cc]\s?(\d{2})(?![0-9])")
_IMPERMEABILITY = re.compile(r"(?<![A-Za-z0-9.])[Pp]\s?(\d{1,2})(?![0-9]|\.\d)")  # 抗渗等级P6.顶板…: a full stop
_SECTION = re.compile(r"(?<![\d.])(\d{3,4})\s*[x×X*]\s*(\d{3,4})(?![\d])")
_UNIT_MM = {"mm": 1.0, "毫米": 1.0, "cm": 10.0, "厘米": 10.0, "m": 1000.0, "米": 1000.0}
_THICKNESS = (
    re.compile(r"厚(?:度)?[^\d\n,;。，；]{0,4}?(\d+(?:\.\d+)?)\s*(mm|毫米|cm|厘米|m(?![a-z])|米)?"),
    re.compile(r"(\d+(?:\.\d+)?)\s*(mm|毫米|cm|厘米)?\s*厚"),
    re.compile(r"(?<![A-Za-z])[hH]\s*=\s*(\d+(?:\.\d+)?)\s*(mm)?"),
)
_CUSHION_THICKNESS = re.compile(r"(\d+(?:\.\d+)?)\s*(mm|毫米)\s*(?:C\d{2})?\s*(?:素)?(?:混凝土|砼)?垫层")
_LEVEL_KEYED = re.compile(
    r"(板底标高|板顶标高|板面标高|顶面标高|底面标高|基底标高|顶标高|底标高|板底|板顶|板面|底面|顶面|基底|标高)"
    rf"[^\d±+{_MINUS}\n,;。，；]{{0,6}}([±+{_MINUS}]?\s*\d+(?:\.\d+)?)\s*(mm|m|米)?"
)
_LEVEL_SIGNED = re.compile(rf"(?<![\d.])([{_MINUS}]\s*\d+\.\d{{2,3}})(?![\d])")
_PLAIN_NUMBER = re.compile(r"\s*(\d+(?:\.\d+)?)\s*(mm|毫米)?\s*")
_LEVEL_TOKEN = rf"(基础顶面|基础顶|基础底面|基础底|±0\.0+|[{_MINUS}]?\d+\.\d+)"
_BAND_RANGE = re.compile(rf"(?:标高)?{_LEVEL_TOKEN}\s*(?:m|米)?\s*(?:至|~|～|到)\s*(?:标高)?\s*{_LEVEL_TOKEN}\s*(?:m|米)?")
_BAND_BELOW = re.compile(rf"(?:标高)?{_LEVEL_TOKEN}\s*(?:m|米)?\s*以下")
_BAND_ABOVE = re.compile(rf"(?:标高)?{_LEVEL_TOKEN}\s*(?:m|米)?\s*以上")
_AXIS_RANGE = re.compile(r"(?<![A-Za-z0-9])([A-Z]|\d{1,2})\s*[~～\-—–至到]\s*([A-Z]|\d{1,2})(?![A-Za-z0-9])")


# --------------------------------------------------------------------------- the member as drawn


@dataclass(frozen=True)
class _Level:
    name: str | None = None
    value: float | None = None

    def shown(self) -> str:
        return self.name or (f"{self.value:.3f}" if self.value is not None else "?")


_Band = tuple["_Level | None", "_Level | None"]


@dataclass(frozen=True)
class _Drawn:
    """One drawing statement of a parameter's value."""

    value: Any
    shown: str
    raw: str
    drawing: str  # internal drawing id
    handles: tuple[str, ...]
    fact_ref: str


@dataclass
class _Parameter:
    key: str
    label: str
    kind: str
    drawn: list[_Drawn]  # the drawing's statements; more than one value = the drawing disagrees with itself
    subject: str = MEMBER  # whose words tie a plan value: the member's or its cushion's
    side: str | None = None  # bottom | top, for levels


@dataclass
class _Member:
    fact_ref: str
    family: str  # slab | column
    mark: str
    label: str
    kind_words: tuple[str, ...]
    generic_words: tuple[str, ...]
    drawings: list[str]
    zones: list[str] = field(default_factory=list)
    axes: tuple[tuple[str, str], ...] = ()
    grid: str = ""
    band: _Band | None = None
    band_text: str = ""
    parameters: list[_Parameter] = field(default_factory=list)
    derived: list[str] = field(default_factory=list)
    foundation: bool = False
    numbers: dict[str, str] = field(default_factory=dict)  # drawing id → formal number the fact carries

    def where(self) -> str:
        parts = []
        if self.zones:
            parts.append("、".join(self.zones))
        if self.grid:
            parts.append(f"轴 {self.grid}")
        if self.band_text:
            parts.append(self.band_text)
        return "；".join(parts)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _number(value: Any) -> float | None:
    try:
        return None if value is None or isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        return None


def _grade_text(value: Any) -> str:
    raw = value.get("normalized") or value.get("raw") if isinstance(value, Mapping) else value
    return re.sub(r"\s+", "", _text(raw)).upper()


def _quantity_text(kind: str, value: Any) -> str:
    if kind == LENGTH:
        return f"{value:g}mm"
    if kind == LEVEL:
        return f"{value:.3f}m"
    if kind == SECTION:
        return "×".join(f"{item:g}" for item in value)
    return _text(value)


def _level_name(raw: Any) -> str | None:
    name = re.sub(r"\s+", "", _text(raw))
    if not name or name == "relative_project_datum":
        return None
    return "基础顶面" if name == "基础顶" else ("基础底面" if name == "基础底" else name)


def _level_of(raw: Any) -> _Level | None:
    if not isinstance(raw, Mapping):
        return None
    level = _Level(_level_name(raw.get("name") or raw.get("datum")), _number(raw.get("value_m")))
    return level if level.name or level.value is not None else None


def _slab_member(ref: str, value: Mapping[str, Any]) -> _Member:
    own = _text(value.get("drawing_id"))
    drawings = [own, *(
        _text(item.get("drawing_id")) for item in value.get("occurrences") or ()
        if isinstance(item, Mapping) and _text(item.get("drawing_id")) not in ("", own)
    )]
    slab_kind = _text(value.get("slab_kind"))
    foundation = slab_kind in _FOUNDATION_SLABS
    member = _Member(
        fact_ref=ref, family="slab", mark=_text(value.get("mark")),
        label="编号板（筏板）" if foundation else "编号板",
        kind_words=_RAFT_KIND if foundation else _FLOOR_SLAB_KIND,
        generic_words=_BELOW_GRADE if foundation else _ABOVE_GRADE,
        drawings=list(dict.fromkeys(drawings)), foundation=foundation, numbers=_fact_numbers(value),
    )
    for key, label, kind, side in (
        ("thickness_mm", "板厚", LENGTH, None),
        ("bottom_elevation_m", "板底标高", LEVEL, "bottom"),
        ("top_elevation_m", "板面标高", LEVEL, "top"),
        ("concrete", "混凝土强度等级", GRADE, None),
        ("impermeability", "抗渗等级", IMPERMEABILITY, None),
    ):
        quantity = value.get(key)
        if not isinstance(quantity, Mapping):
            continue
        if quantity.get("basis") in _DERIVED_BASES or quantity.get("status") == "derived":
            if quantity.get("value") is not None:
                member.derived.append(
                    f"{label} {_quantity_text(kind, _slab_value(kind, quantity.get('value')))}：图上无原文，"
                    "由其他标注推算，未逐项核对"
                )
            continue
        drawn = [
            _Drawn(_slab_value(kind, item.get("value")), "", _text(item.get("raw")), _text(item.get("drawing_id")),
                   tuple(_text(handle) for handle in item.get("handles") or ()), ref)
            for item in (quantity, *(quantity.get("corroboration") or ()), *(quantity.get("conflicts") or ()))
            if isinstance(item, Mapping) and item.get("value") is not None
        ]
        if drawn:
            member.parameters.append(_Parameter(
                key, label, kind, [_shown(kind, item) for item in drawn], side=side,
            ))
    bottom = _number((value.get("bottom_elevation_m") or {}).get("value"))
    top = _number((value.get("top_elevation_m") or {}).get("value"))
    if bottom is not None or top is not None:
        member.band = (_Level(value=bottom) if bottom is not None else None, _Level(value=top) if top is not None else None)
    grid = value.get("grid") if isinstance(value.get("grid"), Mapping) else {}
    x, y = grid.get("x") or (), grid.get("y") or ()
    if len(x) == 2 and len(y) == 2:
        member.axes = ((_text(x[0]), _text(x[1])), (_text(y[0]), _text(y[1])))
        member.grid = f"{x[0]}~{x[1]}/{y[0]}~{y[1]}"
    return member


def _fact_numbers(value: Mapping[str, Any]) -> dict[str, str]:
    """Drawing id (upper case) → formal number, as a member fact and its occurrences carry them."""

    numbers: dict[str, str] = {}
    for item in (value, *(value.get("occurrences") or ())):
        if isinstance(item, Mapping) and _text(item.get("drawing_id")) and _text(item.get("formal_number")):
            numbers.setdefault(_text(item.get("drawing_id")).upper(), formal_number_label(item.get("formal_number")))
    return numbers


def _slab_value(kind: str, raw: Any) -> Any:
    return _grade_text(raw) if kind in (GRADE, IMPERMEABILITY) else _number(raw)


def _shown(kind: str, drawn: _Drawn) -> _Drawn:
    return _Drawn(drawn.value, _quantity_text(kind, drawn.value), drawn.raw, drawn.drawing, drawn.handles, drawn.fact_ref)


def _column_member(ref: str, value: Mapping[str, Any], fact_kind: str) -> _Member:
    instance = fact_kind == COLUMN_INSTANCE_KIND
    mark = value.get("mark")
    drawing = _text(value.get("drawing_id"))
    member = _Member(
        fact_ref=ref, family="column", mark=_text(mark.get("value") if isinstance(mark, Mapping) else mark),
        label="柱实例" if instance else "柱表行", kind_words=_COLUMN_KIND, generic_words=_ABOVE_GRADE,
        drawings=[drawing] if drawing else [], numbers=_fact_numbers(value),
    )
    source = value.get("source") if isinstance(value.get("source"), Mapping) else {}
    if instance:
        section = value.get("section_mm") if isinstance(value.get("section_mm"), Mapping) else {}
        sides = (_number(section.get("b")), _number(section.get("h")))
        section_handles = (_text(source.get("handle")),)
        level = value.get("elevation_range") if isinstance(value.get("elevation_range"), Mapping) else {}
        grid = value.get("grid") if isinstance(value.get("grid"), Mapping) else {}
        member.grid = _text(grid.get("label"))
    else:
        raw_sides = value.get("section_mm") or ()
        sides = tuple(_number(item) for item in raw_sides) if len(raw_sides) == 2 else (None, None)
        detail = value.get("section_detail") if isinstance(value.get("section_detail"), Mapping) else {}
        section_handles = (_text(detail.get("handle")) or _text(source.get("handle")),)
        level = value.get("elevation") if isinstance(value.get("elevation"), Mapping) else {}
    if all(item is not None for item in sides):
        pair = tuple(sorted(sides))
        member.parameters.append(_Parameter("section", "截面", SECTION, [_Drawn(
            pair, "×".join(f"{item:g}" for item in sides), _text(value.get("section")) or "×".join(f"{item:g}" for item in sides),
            drawing, tuple(handle for handle in section_handles if handle), ref,
        )]))
    lower, upper = _level_of(level.get("lower")), _level_of(level.get("upper"))
    if lower is not None or upper is not None:
        member.band = (lower, upper)
        member.band_text = _text(level.get("raw"))
        member.parameters.append(_Parameter("level_band", "标高段", BAND, [_Drawn(
            member.band, member.band_text, member.band_text, drawing,
            tuple(_text(handle) for handle in level.get("handles") or ()), ref,
        )]))
    return member


# --------------------------------------------------------------------------- drawing notes


def _candidate_text(candidate: Mapping[str, Any]) -> str:
    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
    raw, clause = _text(candidate.get("raw_text")), _text(locator.get("clause_text"))
    return clause if len(clause) > len(raw) else raw


def _candidate_place(candidate: Mapping[str, Any]) -> tuple[str, str]:
    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    return _text(source.get("drawing_number")).upper(), _text(source.get("handle"))


def _zones_of(member: _Member, candidates: Sequence[Mapping[str, Any]]) -> list[str]:
    """Zones the drawing's own statements of this member's values name (scope.project_zones)."""

    places = {
        (drawn.drawing.upper(), handle)
        for parameter in member.parameters for drawn in parameter.drawn for handle in drawn.handles
    }
    zones: list[str] = []
    for candidate in candidates:
        if _candidate_place(candidate) not in places:
            continue
        scope = candidate.get("scope") if isinstance(candidate.get("scope"), Mapping) else {}
        names = [_text(item.get("name") or item.get("raw")) for item in scope.get("project_zones") or () if isinstance(item, Mapping)]
        for name in [*names, _text(scope.get("project_zone"))]:
            if name and name not in zones and name not in member.kind_words:
                zones.append(name)
    return zones


def _cushion_parameters(member: _Member, candidates: Sequence[Mapping[str, Any]]) -> list[_Parameter]:
    """Cushion grade and thickness from the notes on the member's drawings (else notes naming its kind)."""

    def found(statements: Iterable[Mapping[str, Any]], *, named: bool) -> tuple[list[_Drawn], list[_Drawn]]:
        grades: list[_Drawn] = []
        lengths: list[_Drawn] = []
        seen: set[tuple[str, str]] = set()
        for candidate in statements:
            drawing, handle = _candidate_place(candidate)
            if not handle or (drawing, handle) in seen:
                continue
            text = _candidate_text(candidate)
            if "垫层" not in text:
                continue
            words = _cushion_words(text)
            if not words or (named and not any(word in words for word in member.kind_words)):
                continue
            seen.add((drawing, handle))
            ref = _text(candidate.get("ground_fact_ref"))
            for match in _GRADE.finditer(words):
                grades.append(_Drawn(f"C{match.group(1)}", f"C{match.group(1)}", words, drawing, (handle,), ref))
                break
            length = _length_in(words, cushion=True)
            if length is not None:
                lengths.append(_Drawn(length, _quantity_text(LENGTH, length), words, drawing, (handle,), ref))
        return grades, lengths

    own = [candidate for candidate in candidates if _candidate_place(candidate)[0] in {item.upper() for item in member.drawings}]
    grades, lengths = found(own, named=False)
    if not grades and not lengths:
        grades, lengths = found(candidates, named=True)
    parameters = []
    if grades:
        parameters.append(_Parameter("cushion_grade", "垫层强度等级", GRADE, grades, subject=CUSHION))
    if lengths:
        parameters.append(_Parameter("cushion_thickness", "垫层厚度", LENGTH, lengths, subject=CUSHION))
    return parameters


def _cushion_words(text: str) -> str:
    """The clauses of a note about the cushion: the clause naming it and the clauses after it in
    the same sentence that name no other member."""

    kept: list[str] = []
    for sentence in _pieces(text, _SENTENCE_END):
        on = False
        for clause in _pieces(sentence, _CLAUSE_END):
            if "垫层" in clause:
                on = True
            elif on and _OTHER_PATTERN.search(clause):
                on = False
            if on:
                kept.append(clause)
    return "".join(kept)


def _column_grade(member: _Member, candidates: Sequence[Mapping[str, Any]]) -> _Parameter | None:
    """The concrete grade of the strength notes naming columns whose level band covers the member's."""

    drawn: list[_Drawn] = []
    for candidate in candidates:
        if candidate.get("property") != "material.concrete.grade":
            continue
        subject = candidate.get("subject") if isinstance(candidate.get("subject"), Mapping) else {}
        classes = {_text(subject.get("object_class"))} | {
            _text(item.get("object_class")) for item in subject.get("members") or () if isinstance(item, Mapping)
        }
        value = _grade_text(candidate.get("value"))
        if "column" not in classes or not _GRADE.fullmatch(value):
            continue
        scope = candidate.get("scope") if isinstance(candidate.get("scope"), Mapping) else {}
        bands = [
            (_level_of(item.get("lower")), _level_of(item.get("upper")))
            for item in scope.get("elevation_ranges") or () if isinstance(item, Mapping)
        ]
        if bands and not any(_relation(band, member.band) == "covers" for band in bands):
            continue
        drawing, handle = _candidate_place(candidate)
        drawn.append(_Drawn(value, value, _candidate_text(candidate), drawing, (handle,) if handle else (),
                            _text(candidate.get("ground_fact_ref"))))
    if not drawn:
        return None
    unique: dict[tuple[str, str, Any], _Drawn] = {}
    for item in drawn:
        unique.setdefault((item.drawing, item.handles[0] if item.handles else "", item.value), item)
    return _Parameter("concrete", "混凝土强度等级", GRADE, list(unique.values()))


# --------------------------------------------------------------------------- the plan's words


@dataclass(frozen=True)
class _Unit:
    """Where values are read: a clause, a table cell or a line; ``context`` the wider text, nearest first."""

    text: str
    context: tuple[str, ...]
    source: str  # body | figure_text | image_transcript
    section_path: str
    section: str
    quote: str
    header: str = ""
    paragraph_id: str | None = None
    place: str | None = None
    uncertain: bool = False


@dataclass
class _PlanText:
    units: list[_Unit]
    paragraphs: int
    figures: int
    pictures: int  # pictures that can be transcribed
    transcribed: int
    shown: bool  # stored transcripts are shown (the switch is on)

    @property
    def unchecked(self) -> int:
        return self.pictures - self.transcribed

    def scope(self) -> dict[str, Any]:
        found = {"paragraphs": self.paragraphs, "figures": self.figures, "pictures": self.pictures,
                 "pictures_transcribed": self.transcribed}
        if not self.shown and self.pictures:
            found["transcripts"] = "off"
        return found


def _pieces(text: str, pattern: re.Pattern[str]) -> list[str]:
    return [piece for piece in pattern.split(text) if piece.strip()]


def _plan_text(parsed: Any, image_reads: Any | None) -> _PlanText:
    labels = section_labels(parsed)
    units: list[_Unit] = []
    paragraphs = 0
    for paragraph, body, label in _body_rows(parsed):
        paragraphs += 1
        path = _text(paragraph.section_path)
        section = labels.get(path) or label
        for sentence in _pieces(body, _SENTENCE_END):
            for clause in _pieces(sentence, _CLAUSE_END):
                units.append(_Unit(
                    clause.strip(), (sentence.strip(), section), "body", path, section, sentence.strip(),
                    paragraph_id=_text(paragraph.paragraph_id) or None,
                ))
    figures = 0
    for figure in getattr(parsed, "figures", None) or ():
        figures += 1
        if figure.kind != "shapes":
            continue
        path = _text(figure.section_path)
        section = labels.get(path, path)
        for number, line in enumerate(figure.texts, start=1):
            if line.strip():
                units.append(_Unit(line.strip(), (section,), "figure_text", path, section, line.strip(), place=f"t{number}"))
    shown = image_reads is not None and _image_switch(image_reads) is None
    places = image_places(parsed)
    pictures = transcribed = 0
    for anchor in unique_images(getattr(parsed, "image_anchors", None) or ()):
        if anchor.status != ELIGIBLE:
            continue
        pictures += 1
        stored = image_reads.transcript(anchor.sha256) if shown else None
        if stored is None:
            continue
        transcribed += 1
        path = _text(anchor.section_path)
        units.extend(_transcript_units(stored, path, labels.get(path, path), places.get(anchor.image_id) or "方案嵌入图片"))
    return _PlanText(units, paragraphs, figures, pictures, transcribed, shown)


def _transcript_units(stored: Any, path: str, section: str, picture: str) -> list[_Unit]:
    """A unit per table cell holding a value (its row's label cells as context, the first column
    carried down into rows that leave it empty) and per free-text line."""

    rows = [[_text(cell) for cell in row] for row in stored.rows]
    unsure = set(stored.uncertain)
    head = 0
    while head < min(3, len(rows)) and not any(_holds_value(cell) for cell in rows[head]):
        head += 1
    if head == len(rows):
        head = 0
    headers = _column_headers(rows[:head])
    units: list[_Unit] = []
    group = ""
    for number, row in enumerate(rows[head:], start=head + 1):
        if not any(row):
            continue
        quote = " | ".join(row)
        if row[0]:
            group = row[0]
        elif group:
            row = [group, *row[1:]]
        labels = [cell for cell in row if cell and not _holds_value(cell)]
        for column, cell in enumerate(row, start=1):
            if not cell or not _holds_value(cell):
                continue
            place = f"r{number}c{column}"
            header = headers[column - 1] if column <= len(headers) else ""
            units.append(_Unit(
                cell, tuple(text for text in (header, *reversed(labels)) if text), "image_transcript", path,
                section, quote, header=header, place=f"{picture} {place}", uncertain=place in unsure,
            ))
    for number, line in enumerate(stored.free_text, start=1):
        if _text(line):
            units.append(_Unit(
                _text(line), (), "image_transcript", path, section, _text(line),
                place=f"{picture} t{number}", uncertain=f"t{number}" in unsure,
            ))
    return units


def _column_headers(rows: Sequence[Sequence[str]]) -> list[str]:
    """Each column's header: the first header row carried right over merged cells, then the rows below."""

    width = max((len(row) for row in rows), default=0)
    columns: list[list[str]] = [[] for _ in range(width)]
    for at, row in enumerate(rows):
        last = ""
        for column in range(width):
            cell = row[column] if column < len(row) else ""
            if not cell and at == 0:
                cell = last
            last = cell or last
            if cell and cell not in columns[column]:
                columns[column].append(cell)
    return ["/".join(parts) for parts in columns]


def _holds_value(cell: str) -> bool:
    """A cell stating a value; a cell naming only a level band (基础顶面至标高7.750以下) is a label."""

    bare = _without_bands(cell)
    if _GRADE.search(bare) or _IMPERMEABILITY.search(bare) or _SECTION.search(bare):
        return True
    if any(pattern.search(bare) for pattern in _THICKNESS) or _PLAIN_NUMBER.fullmatch(bare):
        return True
    return any(match.group(1) != "标高" for match in _LEVEL_KEYED.finditer(bare))


def _scoping_bands(unit: _Unit, number: int, text: str) -> list[tuple[_Band, str, tuple[int, int]]]:
    """The level bands in one of the unit's texts (0: its own, then its context) that scope its value.

    A header or row label scopes every cell of its row. In the sentence around a body clause a band
    scopes the clause only from a clause stating no value of its own (标高7.750以上的柱，混凝土C35);
    a band beside a value (柱C40，7.750以上为C35) is that value's alone.
    """

    found = _bands(text)
    if number == 0 or unit.source != "body" or not found:
        return found
    cuts = [0, *(match.start() for match in _CLAUSE_END.finditer(text)), len(text)]
    stated = [(start, end) for start, end in zip(cuts, cuts[1:]) if _holds_value(text[start:end])]
    return [band for band in found if not any(start <= band[2][0] < end for start, end in stated)]


def _without_bands(text: str) -> str:
    kept, at = [], 0
    for _band, _phrase, (start, end) in _bands(text):
        kept.append(text[at:start])
        at = end
    return "".join(kept) + text[at:]


def _value_at(text: str) -> tuple[int, int]:
    """Where the unit's own value sits (a grade, impermeability, section or length), else its end."""

    for pattern in (_GRADE, _IMPERMEABILITY, _SECTION, *_THICKNESS):
        match = pattern.search(text)
        if match:
            return match.span()
    return len(text), len(text)


# --------------------------------------------------------------------------- values and objects


def _length_in(text: str, *, cushion: bool = False) -> float | None:
    found = _lengths(text, cushion=cushion)
    return found[0][0] if found else None


def _lengths(text: str, *, cushion: bool = False) -> list[tuple[float, tuple[int, int]]]:
    found: list[tuple[float, tuple[int, int]]] = []
    patterns = (*_THICKNESS, _CUSHION_THICKNESS) if cushion else _THICKNESS
    for pattern in patterns:
        for match in pattern.finditer(text):
            if any(start < match.end() and match.start() < end for _value, (start, end) in found):
                continue
            unit = (match.group(2) or "mm") if match.lastindex and match.lastindex >= 2 else "mm"
            found.append((float(match.group(1)) * _UNIT_MM.get(unit, 1.0), match.span()))
    return found


def _levels(text: str) -> list[tuple[float, str | None, tuple[int, int]]]:
    """(value in m, bottom | top | None, span) of the levels written in ``text``; a ± tolerance and the
    edges of a level band (基础顶面至标高7.750) are no member's level."""

    found: list[tuple[float, str | None, tuple[int, int]]] = [
        (0.0, "band", span) for _band, _phrase, span in _bands(text)
    ]
    for match in _LEVEL_KEYED.finditer(text):
        value = _signed(match.group(2))
        if value is None or any(start < match.end() and match.start() < end for _v, _s, (start, end) in found):
            continue
        if match.group(3) == "mm":
            value /= 1000.0
        word = match.group(1)
        side = "bottom" if "底" in word else ("top" if ("顶" in word or "面" in word) else None)
        found.append((value, side, match.span()))
    for match in _LEVEL_SIGNED.finditer(text):
        if any(start <= match.start() < end for _value, _side, (start, end) in found):
            continue
        value = _signed(match.group(1))
        if value is not None:
            found.append((value, None, match.span()))
    return [item for item in found if item[1] != "band"]


def _signed(raw: str) -> float | None:
    text = re.sub(r"\s+", "", raw)
    if text.startswith("±"):
        number = _number(text[1:])
        return 0.0 if number == 0 else None
    text = re.sub(f"^[{_MINUS}]", "-", text)
    number = _number(text)
    return number if number is not None and abs(number) < 1000 else None


def _bands(text: str) -> list[tuple[_Band, str, tuple[int, int]]]:
    found: list[tuple[_Band, str, tuple[int, int]]] = []
    for pattern, shape in ((_BAND_RANGE, "range"), (_BAND_BELOW, "below"), (_BAND_ABOVE, "above")):
        for match in pattern.finditer(text):
            if any(start < match.end() and match.start() < end for _band, _phrase, (start, end) in found):
                continue
            first = _band_level(match.group(1))
            if shape == "range":
                band = (first, _band_level(match.group(2)))
            else:
                band = (None, first) if shape == "below" else (first, None)
            found.append((band, match.group(0).strip(), match.span()))
    found.sort(key=lambda item: item[2])
    return found


def _band_level(raw: str) -> _Level:
    name = _level_name(raw) if raw.startswith("基础") else None
    return _Level(name=name) if name else _Level(value=_signed(raw))


def _at_most(a: _Level, b: _Level) -> bool | None:
    """a ≤ b, None when it cannot be told (a name against a value)."""

    if a.name and b.name:
        return True if a.name == b.name else None
    if a.value is not None and b.value is not None:
        return a.value <= b.value + LEVEL_TOLERANCE_M
    return None


def _relation(band: _Band, member: _Band | None) -> str | None:
    """covers | apart | None: whether ``band`` holds the member's level band."""

    if member is None:
        return None
    low, high = band
    member_low, member_high = member
    if high is not None and member_low is not None and _at_most(high, member_low) and not _same_level(high, member_low, band=member):
        return "apart"
    if low is not None and member_high is not None and _at_most(member_high, low) and not _same_level(low, member_high, band=member):
        return "apart"
    low_ok = low is None or (member_low is not None and _at_most(low, member_low) is True)
    high_ok = high is None or (member_high is not None and _at_most(member_high, high) is True)
    return "covers" if low_ok and high_ok else None


def _same_level(a: _Level, b: _Level, *, band: _Band) -> bool:
    """Whether a band edge touching the member is the member's own single level (a point band)."""

    low, high = band
    point = low is not None and high is not None and _at_most(low, high) and _at_most(high, low)
    return bool(point and _at_most(a, b) and _at_most(b, a))


def _band_equal(band: _Band, member: _Band | None) -> bool:
    if member is None:
        return False
    return all(
        (one is None and two is None)
        or (one is not None and two is not None and _at_most(one, two) is True and _at_most(two, one) is True)
        for one, two in zip(band, member)
    )


_OTHER_PATTERN = re.compile("|".join(re.escape(word) for word in sorted(_OTHER_WORDS, key=len, reverse=True)))


class _Words:
    """The object words for one member and subject, and how a statement is tied to the member."""

    def __init__(self, member: _Member, subject: str) -> None:
        self.member = member
        roles: dict[str, str] = {word: _OTHER_ROLE for word in _OTHER_WORDS}
        if subject == CUSHION:
            roles.update({word: _OTHER_ROLE for word in (*_BELOW_GRADE, *_ABOVE_GRADE)})
            roles.update({word: _ZONE_ROLE for word in member.kind_words})
            roles.update({word: _KIND_ROLE for word in _CUSHION_KIND})
        else:
            roles.update({word: _GENERIC_ROLE for word in member.generic_words})
            roles.update({word: _KIND_ROLE for word in member.kind_words})
        roles.update({word: _ZONE_ROLE for word in member.zones})
        roles.update({word: _LEVEL_ROLE for word in _LEVEL_NAMES})
        self.subject = subject
        self.roles = roles
        self.pattern = re.compile("|".join(re.escape(word) for word in sorted(roles, key=len, reverse=True)))
        norm = re.sub(r"[\s_]", "", member.mark)
        self.mark = _member_pattern(norm) if norm else None

    def scan(
        self, text: str, bands: Sequence[tuple[_Band, str, tuple[int, int]]] | None = None,
    ) -> list[tuple[str, str, tuple[int, int]]]:
        found: list[tuple[str, str, tuple[int, int]]] = []
        if self.mark is not None:
            found.extend((_MARK_ROLE, match.group(0), match.span()) for match in self.mark.finditer(text))
        for match in self.pattern.finditer(text):
            role = self.roles[match.group(0)]
            if role != _LEVEL_ROLE and not any(start <= match.start() < end for _r, _w, (start, end) in found):
                found.append((role, match.group(0), match.span()))
        if self.member.axes and "轴" in text:
            pairs = {tuple(sorted(pair)) for pair in self.member.axes}
            for match in _AXIS_RANGE.finditer(text):
                if tuple(sorted((match.group(1), match.group(2)))) in pairs:
                    found.append((_ZONE_ROLE, match.group(0), match.span()))
        for band, phrase, span in _bands(text) if bands is None else bands:
            relation = _relation(band, self.member.band)
            if relation == "covers":
                found.append((_BAND_ROLE, phrase, span))
            elif relation == "apart":
                found.append((_OTHER_ROLE, phrase, span))
        found.sort(key=lambda item: item[2])
        return found

    def tie(self, unit: _Unit, at: tuple[int, int] | None = None) -> tuple[str, str]:
        """(how the value at ``at`` in ``unit.text`` is tied to the member, the word that ties it).

        Words in the value's own text: the run of object words nearest the value decides, a
        generic run turning mixed when another member is named in the same text. Words only in
        the wider text (sentence, row labels, section): all of them, any other member next to
        the member's kind or a generic word making it mixed. A level band apart from the
        member's in the nearest text scoping the value by one rules the statement out.
        """

        texts = (unit.text, *unit.context)
        banded = [_scoping_bands(unit, number, text) for number, text in enumerate(texts)]
        bands = next((found for found in banded if found), [])
        if bands and _relation(bands[0][0], self.member.band) == "apart":
            return OTHER, bands[0][1]
        scans = [self.scan(text, found) for text, found in zip(texts, banded)]
        scoped = any(role in (_ZONE_ROLE, _BAND_ROLE) for found in scans for role, _word, _span in found)
        for number, found in enumerate(scans):
            if not found:
                continue
            if number == 0 and at is not None:
                group = _nearest_group(found, at, texts[0])
                others = [word for role, word, span in found if role == _OTHER_ROLE and (role, word, span) not in group]
                roles = _first_words(group)
                if set(roles) == {_BAND_ROLE} and not others:
                    # 柱混凝土C40，标高7.750以上为C35: a band alone scopes the kind named around it.
                    around = _first_words([item for wider in scans[1:] for item in wider])
                    if _KIND_ROLE in around and _OTHER_ROLE not in around:
                        return SCOPED, f"{around[_KIND_ROLE]}（{roles[_BAND_ROLE]}）"
                return self._decide(roles, scoped, others, strict=False)
            others = [word for role, word, _span in found if role == _OTHER_ROLE]
            return self._decide(_first_words(found), scoped, others, strict=True)
        return OTHER, ""

    def _decide(self, roles: Mapping[str, str], scoped: bool, others: Sequence[str], *, strict: bool) -> tuple[str, str]:
        if _MARK_ROLE in roles:
            return NAMED, roles[_MARK_ROLE]
        own = roles.get(_KIND_ROLE) or (roles.get(_ZONE_ROLE) if self.subject == MEMBER else None)
        if own:
            if strict and others:
                return MIXED, f"{own}／{others[0]}"
            return (SCOPED if scoped or _KIND_ROLE not in roles else KIND), own
        generic = roles.get(_GENERIC_ROLE) or roles.get(_BAND_ROLE)
        if generic:
            return (MIXED, f"{generic}／{others[0]}") if others else (GENERIC, generic)
        return OTHER, roles.get(_OTHER_ROLE) or roles.get(_ZONE_ROLE, "")


def _first_words(found: Sequence[tuple[str, str, tuple[int, int]]]) -> dict[str, str]:
    roles: dict[str, str] = {}
    for role, word, _span in found:
        roles.setdefault(role, word)
    return roles


def _nearest_group(
    found: Sequence[tuple[str, str, tuple[int, int]]], at: tuple[int, int], text: str,
) -> list[tuple[str, str, tuple[int, int]]]:
    """The run of object words joined by 、 or nothing that lies nearest the value at ``at``."""

    groups: list[list[tuple[str, str, tuple[int, int]]]] = []
    for item in found:
        if groups and _GROUP_GLUE.fullmatch(text[groups[-1][-1][2][1]:item[2][0]]):
            groups[-1].append(item)
        else:
            groups.append([item])

    def distance(group: list[tuple[str, str, tuple[int, int]]]) -> int:
        start, end = group[0][2][0], group[-1][2][1]
        return max(0, start - at[1], at[0] - end)

    return min(groups, key=distance)


def _values(unit: _Unit, parameter: _Parameter, words: _Words) -> list[tuple[Any, str, tuple[int, int], bool]]:
    """(value, as written, span in unit.text, side unknown) of the parameter's values in the unit."""

    text = unit.text
    kind = parameter.kind
    if kind == GRADE:
        return [(f"C{match.group(1)}", match.group(0), match.span(), False) for match in _GRADE.finditer(text)]
    if kind == IMPERMEABILITY:
        return [(f"P{match.group(1)}", match.group(0), match.span(), False) for match in _IMPERMEABILITY.finditer(text)]
    if kind == LENGTH:
        found = [(value, text[start:end], (start, end), False)
                 for value, (start, end) in _lengths(text, cushion=parameter.subject == CUSHION)]
        plain = _PLAIN_NUMBER.fullmatch(text)
        if not found and plain and "厚" in unit.header:
            found.append((float(plain.group(1)), text, (0, len(text)), False))
        return found
    if kind == LEVEL:
        return [
            (value, text[start:end], (start, end), side is None)
            for value, side, (start, end) in _levels(text) if side in (None, parameter.side)
        ]
    if kind == SECTION:
        return [
            (tuple(sorted((float(match.group(1)), float(match.group(2))))), match.group(0), match.span(), False)
            for match in _SECTION.finditer(text)
        ]
    if kind == LOCATION:
        return [(True, word, span, False) for role, word, span in words.scan(text) if role == _ZONE_ROLE]
    if kind == BAND:
        # The band a statement is made for (in the clause, else its sentence or row labels); only the
        # member's own band or one holding it counts, so a band never reads as stated differently.
        member = words.member.band
        for number, source in enumerate((text, *unit.context)):
            found = [
                (band, phrase, _value_at(text), False) for band, phrase, _span in _scoping_bands(unit, number, source)
                if _band_equal(band, member) or _relation(band, member) == "covers"
            ]
            if found:
                return found
        return []
    return []


def _same(parameter: _Parameter, plan_value: Any, drawn_value: Any, member: _Member) -> bool:
    if parameter.kind == LENGTH:
        return abs(plan_value - drawn_value) <= LENGTH_TOLERANCE_MM
    if parameter.kind == LEVEL:
        return abs(plan_value - drawn_value) <= LEVEL_TOLERANCE_M
    if parameter.kind == LOCATION:
        return True
    if parameter.kind == BAND:
        return _band_equal(plan_value, member.band) or _relation(plan_value, member.band) == "covers"
    return plan_value == drawn_value


# --------------------------------------------------------------------------- verdicts


@dataclass(frozen=True)
class _Said:
    unit: _Unit
    shown: str
    tie: str
    word: str
    same: bool
    loose: bool  # a level the plan does not say is the top or the bottom


def _sayings(parameter: _Parameter, member: _Member, plan: _PlanText) -> list[_Said]:
    words = _Words(member, parameter.subject)
    values = {drawn.value for drawn in parameter.drawn}
    found: list[_Said] = []
    seen: set[tuple[str, str, str]] = set()
    for unit in plan.units:
        for value, shown, span, loose in _values(unit, parameter, words):
            tie, word = words.tie(unit, span)
            if tie == OTHER:
                continue
            key = (unit.quote, unit.place or "", shown)
            if key in seen:
                continue
            seen.add(key)
            same = any(_same(parameter, value, drawn, member) for drawn in values)
            found.append(_Said(unit, shown, tie, word, same, loose and not same))
    order = {name: rank for rank, name in enumerate((NAMED, SCOPED, KIND, GENERIC, MIXED))}
    return sorted(found, key=lambda said: (order[said.tie], not said.same))


def _verdict(
    parameter: _Parameter, member: _Member, sayings: Sequence[_Said], plan: _PlanText, numbers: Mapping[str, str],
) -> tuple[str, str, list[_Said]]:
    distinct = list(dict.fromkeys(drawn.shown for drawn in parameter.drawn))
    bound = [said for said in sayings if said.tie in BOUND and not said.loose]
    general: list[_Said] = []
    if any(said.tie != KIND for said in bound):
        # A statement naming the member or scoping it to its zone or level band overrides one
        # about its kind in general (柱C40，标高7.750以上为C35).
        general = [said for said in bound if said.tie == KIND]
        bound = [said for said in bound if said.tie != KIND]
    bound_same = [said for said in bound if said.same]
    bound_other = [said for said in bound if not said.same]
    loose = [said for said in sayings if said.tie in BOUND and said.loose]
    generic_same = [said for said in sayings if said.tie == GENERIC and said.same]
    unsure = [said for said in sayings if said.tie == MIXED or (said.tie == GENERIC and not said.same)] + loose
    where = member.where()
    if len(distinct) > 1:
        sides = "／".join(
            f"{drawn.shown}（{_number_of(drawn.drawing, numbers)} {drawn.handles[0] if drawn.handles else ''}）".replace(" ）", "）")
            for drawn in _first_per_value(parameter.drawn)
        )
        said = "；方案的说法见 plan" if sayings else "；方案没写"
        return NEEDS_REVIEW, f"图纸本身有不同说法：{sides}{said}", list(sayings)
    if bound_same and bound_other:
        return NEEDS_REVIEW, "方案对本构件有不同写法，读原文核对", [*bound_same[:1], *bound_other]
    if bound_same:
        said = bound_same[0]
        note = "" if said.tie != KIND else f"方案写的是“{said.word}”，没写是哪一处" + (f"（本构件在{where}）" if where else "")
        aside = [other for other in general if not other.same]
        return STATED_SAME, _with_overridden(note, aside), [*bound_same, *aside]
    if bound_other:
        said = bound_other[0]
        if said.tie == KIND:
            note = f"方案写的是“{said.word}”（同类构件，没写是哪一处），取值与图纸不同"
        elif said.tie == SCOPED:
            note = f"方案写的是本构件所在部位或标高段的“{said.word}”，取值与图纸不同"
        else:
            note = f"方案点名写到本构件（“{said.word}”），取值与图纸不同"
        aside = [other for other in general if other.same]
        return STATED_DIFFERENT, _with_overridden(note, aside), [*bound_other, *aside]
    if generic_same and not unsure:
        said = generic_same[0]
        scope = f"{member.mark}（{where}）" if where else member.mark
        return PLAN_SCOPE_UNBOUND, f"方案只写泛称“{said.word}”，{_UNBOUND}到 {scope}", generic_same
    if unsure:
        said = unsure[0]
        if said.tie == MIXED:
            other = said.word.split("／")[-1]
            note = f"这句写的是“{other}”，又带泛称“{said.word.split('／')[0]}”，是否涵盖本构件需核对，不判冲突"
        elif said.loose:
            note = "方案写了标高，没说是板顶还是板底，取值与图纸不同，需核对"
        else:
            note = f"方案只写泛称“{said.word}”，取值与图纸不同；{_UNBOUND}，是否指本构件需核对"
        return NEEDS_REVIEW, note, [*generic_same, *unsure]
    if plan.unchecked:
        reason = "转写未开启" if not plan.shown else "未转写"
        return NOT_MENTIONED, f"正文里没写；方案另有 {plan.unchecked} 张图片{reason}，图片内容未核对", []
    return NOT_MENTIONED, "", []


def _with_overridden(note: str, aside: Sequence[_Said]) -> str:
    if not aside:
        return note
    said = aside[0]
    told = f"另有不分部位的“{said.word}”写 {said.shown}，以写明本构件或其部位的为准"
    return f"{note}；{told}" if note else told


def _first_per_value(drawn: Sequence[_Drawn]) -> list[_Drawn]:
    found: dict[str, _Drawn] = {}
    for item in drawn:
        found.setdefault(item.shown, item)
    return list(found.values())


def _number_of(drawing: str, numbers: Mapping[str, str]) -> str:
    return numbers.get(drawing.upper()) or drawing


# --------------------------------------------------------------------------- the response


def _evidence(parameter: _Parameter, numbers: Mapping[str, str]) -> list[dict[str, Any]]:
    """review.findings.record evidence: one entry a drawing (a value apart where the drawing disagrees)."""

    split = len({drawn.value for drawn in parameter.drawn}) > 1
    entries: dict[tuple[str, Any], dict[str, Any]] = {}
    for drawn in parameter.drawn:
        key = (drawn.drawing.upper(), drawn.value if split else None)
        entry = entries.get(key)
        if entry is None:
            if len(entries) >= EVIDENCE_MAX:
                continue
            entry = entries[key] = {"drawing_id": _number_of(drawn.drawing, numbers), "fact_refs": [], "handles": []}
            if drawn.raw:
                entry["note"] = drawn.raw[:NOTE_MAX]
        if drawn.fact_ref and drawn.fact_ref not in entry["fact_refs"]:
            entry["fact_refs"].append(drawn.fact_ref)
        for handle in drawn.handles:
            if handle and handle not in entry["handles"] and len(entry["handles"]) < HANDLES_MAX:
                entry["handles"].append(handle)
    return [{key: value for key, value in entry.items() if value} for entry in entries.values()]


def _said_card(said: _Said) -> dict[str, Any]:
    unit = said.unit
    quote = unit.quote if len(unit.quote) <= QUOTE_MAX else _window(unit.quote, said.shown)
    card: dict[str, Any] = {"said": said.shown, "object": said.word, "tie": said.tie, "quote": quote}
    card.update(section_path=unit.section_path, section=unit.section, source=unit.source)
    if unit.paragraph_id:
        card["paragraph_id"] = unit.paragraph_id
    if unit.source == "image_transcript":
        card["label"] = TRANSCRIPT_LABEL
    elif unit.source == "figure_text":
        card["label"] = FIGURE_TEXT_LABEL
    if unit.place:
        card["place"] = unit.place
    if unit.header:
        card["header"] = unit.header[:40]
    if unit.uncertain:
        card["uncertain"] = True
    return card


def _window(text: str, needle: str) -> str:
    at = max(0, text.find(needle))
    start = max(0, min(at - QUOTE_MAX // 3, len(text) - QUOTE_MAX))
    return text[start:start + QUOTE_MAX]


_Judged = list[tuple[_Parameter, str, str, list[_Said]]]


def _judge(member: _Member, plan: _PlanText, numbers: Mapping[str, str]) -> _Judged:
    return [
        (parameter, *_verdict(parameter, member, _sayings(parameter, member, plan), plan, numbers))
        for parameter in member.parameters
    ]


def _member_card(
    member: _Member, judged: _Judged, plan: _PlanText, sayings_max: int, numbers: Mapping[str, str],
) -> tuple[dict[str, Any], dict[str, int], bool]:
    items: list[dict[str, Any]] = []
    tally = {verdict: 0 for verdict in VERDICTS}
    transcribed = False
    for parameter, verdict, note, listed in judged:
        tally[verdict] += 1
        values = list(dict.fromkeys(drawn.shown for drawn in parameter.drawn))
        item: dict[str, Any] = {
            "parameter": parameter.label,
            "verdict": verdict,
            "drawing_value": "／".join(values) if len(values) > 1 else values[0],
            "evidence": _evidence(parameter, numbers),
        }
        if listed:
            item["plan"] = [_said_card(said) for said in listed[:sayings_max]]
            transcribed = transcribed or any(said.unit.source == "image_transcript" for said in listed[:sayings_max])
        if note:
            item["note"] = note
        items.append(item)
    card: dict[str, Any] = {
        "fact_ref": member.fact_ref,
        "mark": member.mark,
        "member": member.label,
        "drawings": [_number_of(drawing, numbers) for drawing in member.drawings],
    }
    if member.where():
        card["where"] = member.where()
    card["items"] = items
    if member.derived:
        card["derived"] = member.derived
    mentions = _mentions(member, plan)
    if mentions:
        card["plan_mentions"] = mentions
    card["verdicts"] = {verdict: count for verdict, count in tally.items() if count}
    return card, tally, transcribed


def _mentions(member: _Member, plan: _PlanText) -> list[dict[str, Any]]:
    """Plan sentences naming the member or its kind, as plan_anchor candidates (body text only)."""

    words = _Words(member, MEMBER)
    found: list[tuple[int, dict[str, Any]]] = []
    seen: set[str] = set()
    for unit in plan.units:
        if unit.source != "body" or unit.quote in seen:
            continue
        tie, word = words.tie(_Unit(unit.text, (), unit.source, unit.section_path, unit.section, unit.quote))
        if tie not in BOUND:
            continue
        seen.add(unit.quote)
        card = {"quote": unit.quote[:QUOTE_MAX], "object": word, "section_path": unit.section_path, "section": unit.section}
        if unit.paragraph_id:
            card["paragraph_id"] = unit.paragraph_id
        found.append((BOUND.index(tie), card))
    return [card for _rank, card in sorted(found, key=lambda item: item[0])[:2]]


def _summary(cards: Sequence[Mapping[str, Any]], tally: Mapping[str, int]) -> str:
    marks = "、".join(dict.fromkeys(_text(card.get("mark")) or "构件" for card in cards))
    total = sum(tally.values())
    parts = [
        f"{label} {tally[verdict]}"
        for verdict, label in ((NOT_MENTIONED, "方案未写"), (STATED_DIFFERENT, "写法不同"), (NEEDS_REVIEW, "需核对"),
                               (PLAN_SCOPE_UNBOUND, _UNBOUND), (STATED_SAME, "写法相同"))
        if tally.get(verdict)
    ]
    asks = [said for said, wanted in (("未写的每项记“方案未写”", tally.get(NOT_MENTIONED)),
                                      (f"{_UNBOUND}的记口径未声明（scope_mismatch）", tally.get(PLAN_SCOPE_UNBOUND)))
            if wanted]
    text = f"{marks}：{total} 项参数，{'、'.join(parts)}" + (f"；{'，'.join(asks)}" if asks else "")
    return text if len(text) <= 120 else f"{len(cards)} 个构件：{total} 项参数，{'、'.join(parts)}"[:120]


# --------------------------------------------------------------------------- reading members from Ground


def _record_value(record: Mapping[str, Any]) -> dict[str, Any]:
    value = _value(record)
    if "candidate" in value and isinstance(value.get("candidate"), Mapping):
        return dict(value["candidate"])
    return value


def _member_from(record: Mapping[str, Any], ref: str) -> _Member | str:
    kind = _text(record.get("fact_kind"))
    value = _record_value(record)
    if value.get("retired") or value.get("publication_status") == "withdrawn":
        return "这条事实已被提取器撤回（retired），请重新调提取器取当前的 fact_ref"
    if kind == SLAB_INSTANCE_KIND:
        return _slab_member(ref, value)
    if kind in (COLUMN_INSTANCE_KIND, SCHEDULE_ROW_KIND):
        return _column_member(ref, value, kind)
    return f"不是编号板、柱实例或柱表行事实（{kind or '未知类型'}）"


def _norm_mark(text: str) -> str:
    folded = re.sub(r"[\s_\-]", "", _text(text)).upper()
    return re.sub(r"(?<=[A-Z])0+(?=\d)", "", folded)


def _by_mark(
    index: Any, scope: Any, mark: str, drawing: str | Sequence[str] | None,
) -> tuple[list[tuple[Mapping[str, Any], str]], int]:
    """(record, ref) of the latest facts with the mark on ``drawing`` (one or several; None: any),
    a marked slab before columns; how many matched in all."""

    wanted = _norm_mark(mark)
    found: list[tuple[Mapping[str, Any], str]] = []
    for kind in (SLAB_INSTANCE_KIND, COLUMN_INSTANCE_KIND):
        for record in _latest_facts(index, kind, scope):
            value = _record_value(record)
            if value.get("retired"):
                continue
            raw = value.get("mark")
            text = raw.get("value") if isinstance(raw, Mapping) else raw
            if _norm_mark(text) != wanted:
                continue
            drawings = {_text(value.get("drawing_id")).upper()} | {
                _text(item.get("drawing_id")).upper() for item in value.get("occurrences") or () if isinstance(item, Mapping)
            } | set(_fact_numbers(value).values())
            named = (drawing,) if isinstance(drawing, str) else tuple(drawing or ())
            if named and not {key for item in named for key in (item.upper(), formal_number_label(item))} & drawings:
                continue
            found.append((record, _text(record.get("record_id"))))
        if found:
            break
    total = len(found)
    if found and _text(found[0][0].get("fact_kind")) == COLUMN_INSTANCE_KIND:
        per_drawing: dict[str, tuple[Mapping[str, Any], str]] = {}
        for record, ref in sorted(found, key=lambda item: item[1]):
            per_drawing.setdefault(_text(_record_value(record).get("drawing_id")), (record, ref))
        found = list(per_drawing.values())
    return found, total


def _marked_elsewhere(index: Any, scope: Any, mark: str, drawings: DrawingScope) -> dict[str, int]:
    """Drawing → how many facts with the mark it has, for the drawings the call did not name."""

    found, _total = _by_mark(index, scope, mark, None)
    wanted = drawings.upper()
    counts: dict[str, int] = {}
    for record, _ref in found:
        drawing = _text(_record_value(record).get("drawing_id"))
        if drawing and drawing.upper() not in wanted:
            counts[drawing] = counts.get(drawing, 0) + 1
    return counts


# --------------------------------------------------------------------------- the capability


def member_against_plan_spec() -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=MEMBER_AGAINST_PLAN_ID,
        version="1.0.0",
        category="deterministic_compute",
        discipline="structure",
        purpose=(
            "逐项核对图纸上一个构件的参数方案写没写：取柱、板提取器写入的构件事实（编号板：板厚、板底与板面标高、"
            "强度、抗渗、垫层强度与厚度、所在区域与轴范围；柱：截面、标高段、强度），在方案正文、图形文本框和已存的"
            "图片转写里找同一对象附近的取值，每项给 stated_same / stated_different / plan_scope_unbound（只有泛称写到）/ "
            "not_mentioned / needs_review；"
            "图纸侧给图号、fact_ref 与 handle，可直接作 evidence；转写里的说法标“图片转写·待核对”；"
            f"对象对不上不判不同；一次最多 {MEMBERS_MAX} 个构件，不调用模型"
        ),
        input_schema=MEMBER_AGAINST_PLAN_INPUT,
        output_schema=envelope_output_schema(MEMBER_PLAN_DATA_PROPERTIES),
        scopes=tuple(sorted(SCOPE_FIELDS)),
        prerequisites=(),
        consumes=("GroundFact", "inbox_reference"),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=60,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "inbox_reference"),
        failure_modes=("invalid_input", "not_found", "precondition_missing"),
        evidence_requirements=("permission_header", "scope"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(MEMBERS_MAX),
    )


def make_member_against_plan_executor(
    *,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    bound_index: Any | None = None,
    image_reads: Any | None = None,
) -> Callable[[Mapping[str, Any], Any], dict[str, Any]]:
    """``image_reads`` is the stored-transcript reader plan.read and plan.search use (``PlanImageReads``)."""

    def execute_member_against_plan(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        invalid = schema_error(MEMBER_AGAINST_PLAN_ID, _VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        refs = [_text(item) for item in parameters.get("fact_refs") or ()]
        mark = _text(parameters.get("mark"))
        drawing_args = parameters.get(DRAWING_IDS_FIELD)
        if bool(refs) == bool(mark):
            return wrap_error(MEMBER_AGAINST_PLAN_ID, "invalid_args", "fact_refs 与 mark 二选一，且必须给一个。")
        if drawing_args is not None and not mark:
            return wrap_error(MEMBER_AGAINST_PLAN_ID, "invalid_args", "drawing_ids 只配合 mark 使用；fact_refs 已经指明了构件所在的图。")
        if plan_inbox is None:
            return wrap_error(MEMBER_AGAINST_PLAN_ID, "precondition_missing", "资料收件箱不可用：工程运行目录未就绪。")
        index = _resolve_index(context, bound_index)
        if index is None:
            return wrap_error(MEMBER_AGAINST_PLAN_ID, "precondition_missing", "Ground 索引不存在，读不到构件事实。")
        entry_id = _text(parameters.get("inbox_entry_id"))
        document = plan_inbox.get_document(entry_id)
        if document is None:
            return wrap_error(
                MEMBER_AGAINST_PLAN_ID, "not_found", f"未知 inbox_entry_id：{entry_id}。",
                recovery_hint="先用 ui.catalog.documents 或 plan.list 取得 inbox_entry_id。",
            )
        try:
            parsed = parse_inbox_document_cached(document)
        except Exception as error:  # noqa: BLE001 - an unreadable plan is a precondition, not a crash
            return wrap_error(
                MEMBER_AGAINST_PLAN_ID, "precondition_missing", "方案原文无法解析。",
                details={"reason": type(error).__name__},
            )
        catalog = drawing_catalog(compiler_outputs_dir)
        scope = _context_scope(context)
        missing: list[dict[str, str]] = []
        found: list[tuple[Mapping[str, Any], str]] = []
        notes: list[str] = []
        more_hints: list[dict[str, Any]] = []
        try:
            if refs:
                for ref in refs:
                    record = index.get(ref)
                    if isinstance(record, Mapping):
                        found.append((record, ref))
                    else:
                        missing.append({"fact_ref": ref, "reason": "Ground 里没有这条事实"})
            else:
                try:
                    drawings = resolve_drawing_scope(drawing_args, catalog)
                except DrawingScopeError as error:
                    return drawing_scope_error(MEMBER_AGAINST_PLAN_ID, error)
                found, total = _by_mark(index, scope, mark, drawings.ids)
                elsewhere = _marked_elsewhere(index, scope, mark, drawings)
                outside = elsewhere_warning(elsewhere, catalog, what=f"编号 {mark} 的构件")
                more_hints = elsewhere_hints(
                    elsewhere, catalog, tool=MEMBER_AGAINST_PLAN_ID, args=parameters, what=f"编号 {mark} 的构件",
                )
                if outside:
                    notes.append(outside)
                if not found:
                    where = f"（{drawings.labels()}）"
                    if outside:
                        where += f"；{outside}"
                    return prepend_hints(wrap_error(
                        MEMBER_AGAINST_PLAN_ID, "precondition_missing",
                        f"Ground 里还没有编号 {mark}{where} 的编号板或柱实例事实。",
                        recovery_hint=(
                            f"先调 extract.slab_extractor（result_kind: instances, mark: {mark}）或 "
                            f"extract.column_extractor（mark: {mark}），drawing_ids 同本次，再用返回的 fact_ref 调本工具。"
                        ),
                    ), more_hints)
                if total > len(found):
                    notes.append(f"编号 {mark} 共 {total} 根柱实例，每张图只取第一根核对（同图同号的柱参数相同）。")
                if len(found) > MEMBERS_MAX:
                    notes.append(f"编号 {mark} 出现在 {len(found)} 张图上，只核对了前 {MEMBERS_MAX} 张；其余换 drawing_ids 再查。")
                    unchecked: dict[str, int] = {}
                    for record, _ref in found[MEMBERS_MAX:]:
                        drawing = _text(_record_value(record).get("drawing_id"))
                        unchecked[drawing] = unchecked.get(drawing, 0) + 1
                    more_hints = elsewhere_hints(
                        unchecked, catalog, tool=MEMBER_AGAINST_PLAN_ID, args=parameters, what=f"编号 {mark} 未核对的构件",
                    ) + more_hints
                    found = found[:MEMBERS_MAX]
            candidates = _candidates(index, scope)
        except IncompletePlanIndexError as error:
            return wrap_error(
                MEMBER_AGAINST_PLAN_ID, "precondition_missing", "Ground 索引不支持完整扫描，拒绝返回可能不全的结果。",
                details={"reason": str(error)},
            )
        members: list[_Member] = []
        for record, ref in found:
            member = _member_from(record, ref)
            if isinstance(member, str):
                missing.append({"fact_ref": ref, "reason": member})
                continue
            _complete(member, candidates)
            members.append(member)
        if not members:
            return wrap_error(
                MEMBER_AGAINST_PLAN_ID, "not_found", "给的 fact_ref 都不是可核对的构件事实。",
                details={"missing_refs": missing},
                recovery_hint="用 extract.slab_extractor（result_kind: instances）或 extract.column_extractor 返回的 fact_ref。",
            )
        plan = _plan_text(parsed, image_reads)
        return _respond(
            entry_id, members, plan, missing, notes, _drawing_numbers(catalog, members, candidates),
            hints=more_hints, last_hints=_foundation_hint(members),
        )

    execute_member_against_plan.capability_id = MEMBER_AGAINST_PLAN_ID  # type: ignore[attr-defined]
    execute_member_against_plan.enabled = True  # type: ignore[attr-defined]
    execute_member_against_plan.read_only = True  # type: ignore[attr-defined]
    execute_member_against_plan.deterministic = True  # type: ignore[attr-defined]
    return execute_member_against_plan


def _candidates(index: Any, scope: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for row in _latest_many(index, DRAWING_CANDIDATE_FACT_KINDS, scope):
        if not _publication_is_active(row):
            continue
        try:
            found.append(_drawing_candidate(row))
        except (TypeError, ValueError):
            continue
    return found


def _complete(member: _Member, candidates: Sequence[Mapping[str, Any]]) -> None:
    """Drawing values the member fact does not carry: zones, a foundation slab's cushion, a column's grade."""

    if member.family == "slab":
        member.zones = _zones_of(member, candidates)
        if member.foundation:
            member.parameters.extend(_cushion_parameters(member, candidates))
        if member.zones or member.axes:
            member.parameters.append(_location_parameter(member))
    else:
        grade = _column_grade(member, candidates)
        if grade is not None:
            member.parameters.append(grade)


def _foundation_hint(members: Sequence[_Member]) -> list[dict[str, Any]]:
    """Where to read what this tool does not check on a foundation slab: the pits, foundation beams and
    footings drawn with it and the foundation top under each column."""

    drawings = list(dict.fromkeys(drawing for member in members if member.foundation for drawing in member.drawings))
    if not drawings:
        return []
    return [{
        "tool": FOUNDATION_EXTRACTOR_ID,
        "why": "筏板上的集水坑、基础梁、独立基础和柱下基础顶面本工具不核；要对方案时用它取图纸值（尺寸、深度、截面、标高）",
        "args": {DRAWING_IDS_FIELD: drawings[:DRAWING_IDS_MAX]},
    }]


def _location_parameter(member: _Member) -> _Parameter:
    shown = member.where()
    return _Parameter("location", "所在区域与轴范围", LOCATION, [
        _Drawn(shown, shown, "", drawing, (), member.fact_ref) for drawing in member.drawings
    ])


def _drawing_numbers(
    catalog: Mapping[str, Any], members: Sequence[_Member], candidates: Sequence[Mapping[str, Any]],
) -> dict[str, str]:
    """Internal drawing id (upper case) → formal number (03/12): the catalog, else what the member facts
    carry, else the title blocks the notes cite."""

    numbers: dict[str, str] = {}
    for drawing, info in catalog.items():
        number = _text(getattr(info, "number", ""))
        if number:
            numbers[drawing.upper()] = formal_number_label(number)
    for member in members:
        for drawing, number in member.numbers.items():
            numbers.setdefault(drawing, number)
    for candidate in candidates:
        source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
        locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
        number = _text(locator.get("title_block_drawing_number"))
        drawing = _text(source.get("drawing_number")).upper()
        if number and drawing and drawing not in numbers:
            numbers[drawing] = formal_number_label(number)
    return numbers


def _respond(
    entry_id: str, members: Sequence[_Member], plan: _PlanText, missing: Sequence[Mapping[str, str]], notes: list[str],
    numbers: Mapping[str, str], *, hints: Sequence[Mapping[str, Any]] = (), last_hints: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """``last_hints`` come after the standing hints and are the first dropped when hints are capped."""

    judged = [_judge(member, plan, numbers) for member in members]

    def build(count: int, sayings_max: int) -> dict[str, Any]:
        tally = {verdict: 0 for verdict in VERDICTS}
        cards = []
        transcribed = False
        for member, verdicts in zip(members[:count], judged):
            card, counted, used = _member_card(member, verdicts, plan, sayings_max, numbers)
            cards.append(card)
            transcribed = transcribed or used
            for verdict, value in counted.items():
                tally[verdict] += value
        warnings = list(notes)
        if transcribed:
            warnings.append(TRANSCRIPTS_WARNING)
        if plan.unchecked:
            reason = "转写未开启" if not plan.shown else "未转写"
            warnings.append(
                f"方案有 {plan.unchecked} 张图片{reason}，not_mentioned 只说明正文和已转写的图片里没写；"
                "这些项按 review.findings.record 的图片规则处理。"
            )
        if count < len(members):
            warnings.append(f"结果超过返回上限，只给了前 {count} 个构件；其余分批再调。")
        if missing:
            warnings.append(f"{len(missing)} 个 fact_ref 没有核对，原因见 data.missing_refs。")
        data: dict[str, Any] = {
            "inbox_entry_id": entry_id,
            "members": cards,
            "verdict_counts": {verdict: value for verdict, value in tally.items() if value},
            "plan_scope": plan.scope(),
        }
        if missing:
            data["missing_refs"] = list(missing)
        refs = empty_refs()
        refs["facts"] = [member.fact_ref for member in members[:count]]
        wrap = wrap_truncated if count < len(members) else wrap_ok
        return wrap(
            MEMBER_AGAINST_PLAN_ID, _summary(cards, tally), data,
            counts=empty_counts(total=len(members), returned=count, truncated=count < len(members)),
            refs=refs, warnings=warnings, next_hints=[*hints, *NEXT_HINTS, *last_hints],
        )

    count, sayings_max = len(members), SAYINGS_MAX
    envelope = build(count, sayings_max)
    while host_rendered_bytes(envelope) > RESPONSE_BUDGET and (sayings_max > 1 or count > 1):
        if sayings_max > 1:
            sayings_max -= 1
        else:
            count -= 1
        envelope = build(count, sayings_max)
    return envelope


def executors(
    *,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    index: Any | None = None,
    image_reads: Any | None = None,
) -> dict[str, Callable[..., dict[str, Any]]]:
    return {MEMBER_AGAINST_PLAN_ID: make_member_against_plan_executor(
        plan_inbox=plan_inbox, compiler_outputs_dir=compiler_outputs_dir, bound_index=index, image_reads=image_reads,
    )}


__all__ = [
    "MEMBERS_MAX",
    "MEMBER_AGAINST_PLAN_ID",
    "MEMBER_AGAINST_PLAN_INPUT",
    "NEEDS_REVIEW",
    "NOT_MENTIONED",
    "PLAN_SCOPE_UNBOUND",
    "STATED_DIFFERENT",
    "STATED_SAME",
    "executors",
    "make_member_against_plan_executor",
    "member_against_plan_spec",
]
