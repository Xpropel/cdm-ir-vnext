"""基础对象及属性事实候选提取器。

从基础说明、基础平面标注和基础表格 OCR 记录中提取基础类型、编号、
尺寸、标高、混凝土等级与配筋。仅在同一来源记录具有基础语境时解析
紧凑数值，避免把普通梁截面或钢筋数字误作基础参数。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from .contracts import make_coverage

from ._p1_common import (
    decimal,
    dedupe_candidates,
    fact_candidate,
    infer_conditions,
    infer_operator,
    infer_scope,
    iter_records,
    local_clause,
    record_source_refs,
    record_text,
    same_local_clause,
    subject,
    value,
)

MANIFEST = {
    "id": "structure_foundation_extractor",
    "title": "基础对象与参数提取器",
    "discipline": "structure",
    "grammar_layer": "discipline_notation",
    "grammar_layers": ("gb_text", "discipline_notation", "schedule"),
    "depends_on": ("documents", "table_extractor", "structure_scope_binding"),
    "consumes": (
        "documents",
        "table_extractor",
        "annotation_extractor",
        "structure_schedule_row_extractor",
    ),
    "emits": "structure_object_parameter_candidate",
    "emits_artifact": "foundation_candidates",
    "code_paths": ("cdm_ir/disciplines/structure/extractors/foundation.py",),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "available",
    "entry": "extract_foundation_candidates",
}

EXTRACTOR_ID = MANIFEST["id"]
PARAMETER_FAMILIES = (
    "foundation.identity",
    "foundation.type",
    "foundation.dimensions",
    "foundation.elevation",
    "foundation.concrete",
    "foundation.reinforcement",
)

_FOUNDATION_TYPES: tuple[tuple[str, str], ...] = (
    ("柱下独立基础", "column_isolated_foundation"),
    ("墙下条形基础", "wall_strip_foundation"),
    ("独立基础", "isolated_foundation"),
    ("联合基础", "combined_foundation"),
    ("条形基础", "strip_foundation"),
    ("筏板基础", "raft_foundation"),
    ("筏形基础", "raft_foundation"),
    ("桩筏基础", "piled_raft_foundation"),
    ("桩基础", "pile_foundation"),
    ("承台", "pile_cap"),
    ("基础梁", "foundation_beam"),
    ("基础底板", "foundation_slab"),
)
_FOUNDATION_CONTEXT_RE = re.compile(
    r"基础|筏板|承台|基底|基础底|柱墩|桩基|地梁|基础梁|基础底板"
)
_MARK_RE = re.compile(
    r"(?<![A-Za-z0-9])(?P<mark>(?:DJ|DJC|LJ|JH|JCT|JC|CT|FB|FJ|JL|DL|J)"
    r"\s*[-－]?\s*\d+[A-Za-z]?)(?![A-Za-z0-9])",
    re.I,
)
_MARK_LABELED_RE = re.compile(
    r"(?:基础|承台|筏板|基础梁)?(?:编号|代号)\s*(?:为|：|:|=)?\s*"
    r"(?P<mark>[A-Za-z]{1,5}\s*[-－]?\s*\d+[A-Za-z]?)",
    re.I,
)
_PLAN_DIMENSION_RE = re.compile(
    r"(?<![Φφ@\d])(?P<a>\d{3,5}(?:\.\d+)?)\s*[xX×*]\s*"
    r"(?P<b>\d{3,5}(?:\.\d+)?)"
    r"(?:\s*[xX×*]\s*(?P<c>\d{2,5}(?:\.\d+)?))?\s*(?P<unit>mm|毫米)?"
)
_NAMED_PLAN_DIMENSION_RE = re.compile(
    r"(?:B|b|宽)\s*(?:=|：|:)?\s*(?P<width>\d{3,5}(?:\.\d+)?)\s*(?:mm|毫米)?"
    r"[^，。；;]{0,24}?"
    r"(?:L|l|长)\s*(?:=|：|:)?\s*(?P<length>\d{3,5}(?:\.\d+)?)\s*(?P<unit>mm|毫米)?"
)
_HEIGHT_RE = re.compile(
    r"(?<![A-Za-z0-9])(?P<label>H|h|h\d+|厚度|板厚|高度)\s*(?:=|：|:)?\s*"
    r"(?P<value>\d{2,5}(?:\.\d+)?)\s*(?P<unit>mm|毫米)?",
    re.I,
)
_ELEVATION_RE = re.compile(
    r"(?P<part>基础底|基底|基础顶|承台底|承台顶|筏板底|筏板顶|底|顶)?"
    r"(?:标高|高程)\s*(?:为|不得低于|不应低于|不低于|不小于|"
    r"不得高于|不应高于|不高于|不大于|=|：|:)?\s*"
    r"(?P<value>[-−+]?\d+(?:\.\d+)?)\s*(?P<unit>m|米)?"
)
_CONCRETE_RE = re.compile(r"(?<![A-Za-z0-9])C(?P<grade>\d{2,3})(?![A-Za-z0-9])", re.I)
_REBAR_SPACING_RE = re.compile(
    r"(?:(?P<position>底部|底筋|下部|面部|面筋|上部|顶部)[钢筋]*)?\s*"
    r"(?:(?P<direction>X\s*(?:&|和|、)\s*Y|X向|Y向|双向|纵向|横向)\s*)?"
    r"(?:(?P<grade>HPB300|HRB400E?|HRB500E?)\s*)?"
    r"(?:%%13[12]|[ΦφØ])\s*(?P<diameter>\d{1,3}(?:\.\d+)?)\s*"
    r"@\s*(?P<spacing>\d{2,4}(?:\.\d+)?)",
    re.I,
)
_REBAR_COUNT_RE = re.compile(
    r"(?:(?P<position>底部|底筋|下部|面部|面筋|上部|顶部)[钢筋]*)?\s*"
    r"(?:(?P<direction>X向|Y向|纵向|横向)\s*)?"
    r"(?:(?P<grade>HPB300|HRB400E?|HRB500E?)\s*)?"
    r"(?P<count>\d{1,3})\s*(?:%%13[12]|[ΦφØ])\s*(?P<diameter>\d{1,3}(?:\.\d+)?)",
    re.I,
)


def extract_foundation_facts(
    records: Iterable[Mapping[str, Any]] | Mapping[str, Any],
) -> list[dict[str, Any]]:
    """提取基础对象与参数，返回统一结构专业候选合同。"""

    candidates: list[dict[str, Any]] = []
    for record in iter_records(records):
        text = record_text(record)
        if not text or not _FOUNDATION_CONTEXT_RE.search(text):
            continue
        scope = infer_scope(text)
        conditions = infer_conditions(text)
        marks = _marks(text)
        foundation_types = _types(text)
        candidates.extend(_type_candidates(record, text, scope, conditions, marks, foundation_types))
        candidates.extend(_mark_candidates(record, text, scope, conditions, marks, foundation_types))
        candidates.extend(_dimension_candidates(record, text, scope, conditions, marks, foundation_types))
        candidates.extend(_elevation_candidates(record, text, scope, conditions, marks, foundation_types))
        candidates.extend(_concrete_candidates(record, text, scope, conditions, marks, foundation_types))
        candidates.extend(_reinforcement_candidates(record, text, scope, conditions, marks, foundation_types))
    return dedupe_candidates(candidates)


def extract(
    records: Iterable[Mapping[str, Any]] | Mapping[str, Any],
) -> list[dict[str, Any]]:
    return extract_foundation_facts(records)


extract_foundation_candidates = extract_foundation_facts


def extract_foundation_with_coverage(
    records: Iterable[Mapping[str, Any]] | Mapping[str, Any],
) -> dict[str, Any]:
    payload = list(iter_records(records))
    candidates = extract_foundation_facts(payload)
    refs = [
        ref
        for item in candidates
        for ref in (item.get("source") or {}).get("source_refs") or ()
    ]
    coverage = make_coverage(
        EXTRACTOR_ID,
        status="partial",
        object_classes=tuple(
            dict.fromkeys(item["subject"]["object_class"] for item in candidates)
        ),
        parameter_families=PARAMETER_FAMILIES,
        candidate_count=len(candidates),
        unresolved_count=sum(bool(item["unresolved"]) for item in candidates),
        evidence_refs=refs,
        notes=(
            "deterministic_foundation_text_and_schedule_pass",
            "partial_does_not_authorize_absence_findings",
        ),
    )
    return {"candidates": candidates, "coverage": coverage}


def _type_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
    marks: list[tuple[str, re.Match[str]]],
    foundation_types: list[tuple[str, str, int, int]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for raw, normalized, start, end in foundation_types:
        mark, mark_unresolved = _bound_mark(marks, text, start, end)
        context = local_clause(text, start, end)
        subject_value = subject(normalized, raw=mark or raw)
        subject_value["object_mark"] = mark
        results.append(
            fact_candidate(
                record,
                domain="foundation",
                fact_kind="object",
                subject_value=subject_value,
                property_name="foundation_type",
                operator="exists",
                value_value=value(raw, normalized),
                matched_text=raw,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, unresolved=bool(mark_unresolved), base=0.98),
                unresolved=mark_unresolved,
                context=context,
            )
        )
    return results


def _mark_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
    marks: list[tuple[str, re.Match[str]]],
    foundation_types: list[tuple[str, str, int, int]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for mark, match in marks:
        kind, type_unresolved = _bound_type(
            foundation_types, text, match.start(), match.end()
        )
        context = local_clause(text, match.start(), match.end())
        results.append(
            fact_candidate(
                record,
                domain="foundation",
                fact_kind="property_fact",
                subject_value=subject(kind, raw=mark),
                property_name="foundation_mark",
                operator="eq",
                value_value=value(match.group(0), mark),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, unresolved=bool(type_unresolved), base=0.98),
                unresolved=type_unresolved,
                context=context,
            )
        )
    return results


def _dimension_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
    marks: list[tuple[str, re.Match[str]]],
    foundation_types: list[tuple[str, str, int, int]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    covered: list[tuple[int, int]] = []
    for regex in (_PLAN_DIMENSION_RE, _NAMED_PLAN_DIMENSION_RE):
        for match in regex.finditer(text):
            if any(_overlaps(match.span(), span) for span in covered):
                continue
            groups = match.groupdict()
            width = groups.get("a") or groups.get("width")
            length = groups.get("b") or groups.get("length")
            if width is None or length is None:
                continue
            context = local_clause(text, match.start(), match.end())
            mark, mark_unresolved = _bound_mark(marks, text, match.start(), match.end())
            kind, type_unresolved = _bound_type(
                foundation_types, text, match.start(), match.end()
            )
            unresolved = [*mark_unresolved, *type_unresolved]
            normalized: dict[str, Any] = {
                "width_mm": decimal(width),
                "length_mm": decimal(length),
            }
            if groups.get("c"):
                normalized["height_mm"] = decimal(groups["c"])
            results.append(
                fact_candidate(
                    record,
                    domain="foundation",
                    fact_kind="property_fact",
                    subject_value=subject(kind, raw=mark),
                    property_name="foundation_dimensions",
                    operator=infer_operator(context),
                    value_value=value(match.group(0), normalized, unit="mm"),
                    match=match,
                    scope=scope,
                    conditions=conditions,
                    confidence=_confidence(record, bool(unresolved), base=0.96),
                    unresolved=unresolved,
                    context=context,
                )
            )
            covered.append(match.span())

    for match in _HEIGHT_RE.finditer(text):
        if any(_overlaps(match.span(), span) for span in covered):
            continue
        context = local_clause(text, match.start(), match.end())
        mark, mark_unresolved = _bound_mark(marks, text, match.start(), match.end())
        kind, type_unresolved = _bound_type(
            foundation_types, text, match.start(), match.end()
        )
        unresolved = [*mark_unresolved, *type_unresolved]
        results.append(
            fact_candidate(
                record,
                domain="foundation",
                fact_kind="property_fact",
                subject_value=subject(kind, raw=mark),
                property_name="foundation_height",
                operator=infer_operator(context),
                value_value=value(
                    match.group(0),
                    {"label": match.group("label"), "height_mm": decimal(match.group("value"))},
                    unit="mm",
                ),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, bool(unresolved), base=0.94),
                unresolved=unresolved,
                context=context,
            )
        )
    return results


def _elevation_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
    marks: list[tuple[str, re.Match[str]]],
    foundation_types: list[tuple[str, str, int, int]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for match in _ELEVATION_RE.finditer(text):
        context = local_clause(text, match.start(), match.end())
        mark, mark_unresolved = _bound_mark(marks, text, match.start(), match.end())
        kind, type_unresolved = _bound_type(
            foundation_types, text, match.start(), match.end()
        )
        part = match.group("part") or "unspecified"
        unresolved = [*mark_unresolved, *type_unresolved]
        if part == "unspecified":
            unresolved.append(
                {"field": "subject.part", "reason": "elevation_reference_part_not_explicit"}
            )
        results.append(
            fact_candidate(
                record,
                domain="foundation",
                fact_kind="property_fact",
                subject_value=subject(kind, raw=mark, part=part),
                property_name="foundation_elevation",
                operator=infer_operator(context),
                value_value=value(
                    match.group("value"), decimal(match.group("value")), unit="m"
                ),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, bool(unresolved), base=0.96),
                unresolved=unresolved,
                context=context,
            )
        )
    return results


def _concrete_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
    marks: list[tuple[str, re.Match[str]]],
    foundation_types: list[tuple[str, str, int, int]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for match in _CONCRETE_RE.finditer(text):
        context = local_clause(text, match.start(), match.end())
        mark, mark_unresolved = _bound_mark(marks, text, match.start(), match.end())
        kind, type_unresolved = _bound_type(
            foundation_types, text, match.start(), match.end()
        )
        unresolved = [*mark_unresolved, *type_unresolved]
        results.append(
            fact_candidate(
                record,
                domain="foundation",
                fact_kind="property_fact",
                subject_value=subject(kind, raw=mark),
                property_name="concrete_strength_grade",
                operator=infer_operator(context),
                value_value=value(match.group(0), f"C{int(match.group('grade'))}"),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, bool(unresolved), base=0.96),
                unresolved=unresolved,
                context=context,
            )
        )
    return results


def _reinforcement_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
    marks: list[tuple[str, re.Match[str]]],
    foundation_types: list[tuple[str, str, int, int]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    covered: list[tuple[int, int]] = []
    for property_name, regex in (
        ("foundation_reinforcement_spacing", _REBAR_SPACING_RE),
        ("foundation_reinforcement_count", _REBAR_COUNT_RE),
    ):
        for match in regex.finditer(text):
            if any(_overlaps(match.span(), span) for span in covered):
                continue
            context = local_clause(text, match.start(), match.end())
            mark, mark_unresolved = _bound_mark(marks, text, match.start(), match.end())
            kind, type_unresolved = _bound_type(
                foundation_types, text, match.start(), match.end()
            )
            parsed = {
                "grade": (match.groupdict().get("grade") or "").upper() or None,
                "diameter_mm": decimal(match.group("diameter")),
                "position": _normalise_position(match.groupdict().get("position")),
                "direction": _normalise_direction(match.groupdict().get("direction")),
            }
            if match.groupdict().get("spacing"):
                parsed["spacing_mm"] = decimal(match.group("spacing"))
            if match.groupdict().get("count"):
                parsed["count"] = int(match.group("count"))
            unresolved: list[dict[str, str]] = [*mark_unresolved, *type_unresolved]
            if parsed["direction"] is None:
                unresolved.append(
                    {"field": "scope.direction", "reason": "reinforcement_direction_not_explicit"}
                )
            results.append(
                fact_candidate(
                    record,
                    domain="foundation",
                    fact_kind="property_fact",
                    subject_value=subject(kind, raw=mark, part=parsed["position"]),
                    property_name=property_name,
                    operator=infer_operator(context),
                    value_value=value(match.group(0), parsed, unit="mm"),
                    match=match,
                    scope={**scope, "direction": parsed["direction"], "position": parsed["position"]},
                    conditions=conditions,
                    confidence=_confidence(record, bool(unresolved), base=0.95),
                    unresolved=unresolved,
                    context=context,
                )
            )
            covered.append(match.span())
    return results


def _marks(text: str) -> list[tuple[str, re.Match[str]]]:
    found: list[tuple[str, re.Match[str]]] = []
    occupied: list[tuple[int, int]] = []
    for regex in (_MARK_LABELED_RE, _MARK_RE):
        for match in regex.finditer(text):
            if any(_overlaps(match.span("mark"), span) for span in occupied):
                continue
            mark = re.sub(r"\s+", "", match.group("mark")).replace("－", "-").upper()
            found.append((mark, match))
            occupied.append(match.span("mark"))
    return found


def _types(text: str) -> list[tuple[str, str, int, int]]:
    found: list[tuple[str, str, int, int]] = []
    occupied: list[tuple[int, int]] = []
    for raw, normalized in _FOUNDATION_TYPES:
        for match in re.finditer(re.escape(raw), text):
            if any(_overlaps(match.span(), span) for span in occupied):
                continue
            found.append((raw, normalized, match.start(), match.end()))
            occupied.append(match.span())
    return sorted(found, key=lambda item: item[2])


def _bound_mark(
    marks: list[tuple[str, re.Match[str]]],
    text: str,
    start: int,
    end: int,
) -> tuple[str | None, list[dict[str, str]]]:
    local = [
        item
        for item in marks
        if same_local_clause(text, item[1].span("mark"), (start, end))
    ]
    if not local:
        reason = (
            "foundation_marks_exist_outside_local_clause"
            if marks
            else "foundation_mark_not_explicit_in_source"
        )
        return None, [{"field": "subject.object_mark", "reason": reason}]
    if len(local) == 1:
        return local[0][0], []
    ranked = sorted(
        (
            _span_distance(item[1].span("mark"), (start, end)),
            item[0],
        )
        for item in local
    )
    if ranked[0][0] <= 80 and ranked[1][0] - ranked[0][0] >= 20:
        return ranked[0][1], []
    return None, [
        {
            "field": "subject.object_mark",
            "reason": "multiple_foundation_marks_require_alignment",
        }
    ]


def _bound_type(
    types: list[tuple[str, str, int, int]],
    text: str,
    start: int,
    end: int,
) -> tuple[str, list[dict[str, str]]]:
    local = [
        item
        for item in types
        if same_local_clause(text, (item[2], item[3]), (start, end))
    ]
    if not local:
        reason = (
            "foundation_types_exist_outside_local_clause"
            if types
            else "foundation_type_not_explicit_in_source"
        )
        return "foundation", [{"field": "subject.object_class", "reason": reason}]
    if len(local) == 1:
        return local[0][1], []
    ranked = sorted(
        (_span_distance((item[2], item[3]), (start, end)), item[1])
        for item in local
    )
    if ranked[0][0] <= 80 and ranked[1][0] - ranked[0][0] >= 20:
        return ranked[0][1], []
    return "foundation", [
        {
            "field": "subject.object_class",
            "reason": "multiple_foundation_types_require_alignment",
        }
    ]


def _normalise_position(raw: str | None) -> str | None:
    if not raw:
        return None
    if raw in {"底部", "底筋", "下部"}:
        return "bottom"
    return "top"


def _normalise_direction(raw: str | None) -> str | None:
    if not raw:
        return None
    token = re.sub(r"\s+", "", raw).upper()
    if token in {"X&Y", "X和Y", "X、Y", "双向"}:
        return "both"
    if token in {"X向", "纵向"}:
        return "x_or_longitudinal"
    if token in {"Y向", "横向"}:
        return "y_or_transverse"
    return token


def _span_distance(first: tuple[int, int], second: tuple[int, int]) -> int:
    if _overlaps(first, second):
        return 0
    return min(abs(first[1] - second[0]), abs(second[1] - first[0]))


def _overlaps(first: tuple[int, int], second: tuple[int, int]) -> bool:
    return first[0] < second[1] and second[0] < first[1]


def _confidence(record: Mapping[str, Any], unresolved: bool, *, base: float) -> float:
    score = base - (0.12 if unresolved else 0.0)
    if not record_source_refs(record):
        score -= 0.04
    return score
