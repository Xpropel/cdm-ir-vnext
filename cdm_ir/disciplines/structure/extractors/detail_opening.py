"""结构详图引用、洞口、后浇带、施工缝与预埋件提取器。

该模块同时输出关系候选（``detail_reference``）和对象属性候选。输入可以
来自 CAD 文字、OCR 单元格或文档段落；所有结论均绑定原始记录，不把
被引用详图中的值反向抄到当前对象。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from .contracts import make_coverage
from .general_rules import comma_part_bounds

from ._p1_common import (
    decimal,
    dedupe_candidates,
    fact_candidate,
    infer_conditions,
    infer_operator,
    infer_scope,
    iter_records,
    local_clause,
    local_clause_bounds,
    record_source_refs,
    record_text,
    same_local_clause,
    subject,
    value,
)

MANIFEST = {
    "id": "structure_detail_opening_extractor",
    "title": "详图引用与局部构造提取器",
    "discipline": "structure",
    "grammar_layer": "discipline_notation",
    "grammar_layers": ("gb_text", "discipline_notation", "document_claim"),
    "depends_on": ("documents", "table_extractor", "structure_scope_binding"),
    "consumes": ("documents", "table_extractor", "annotation_extractor"),
    "emits": "structure_detail_relationship_candidate",
    "emits_artifact": "detail_opening_candidates",
    "code_paths": (
        "cdm_ir/disciplines/structure/extractors/detail_opening.py",
        "cdm_ir/disciplines/structure/extractors/general_rules.py",
    ),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "available",
    "entry": "extract_detail_opening_candidates",
}

EXTRACTOR_ID = MANIFEST["id"]
PARAMETER_FAMILIES = (
    "detail.reference",
    "opening.identity",
    "opening.dimensions",
    "opening.reinforcement",
    "post_cast_strip",
    "construction_joint",
    "embedded_item",
)

_REFERENCE_RE = re.compile(
    r"(?P<verb>详见|参见|见)\s*"
    r"(?P<label>图集|图|节点|详图|大样|剖面)?\s*"
    r"(?P<target>"
    r"(?:第?\s*\d+(?:[-—~至]\d+)?\s*页)|"
    r"(?:[A-Za-z0-9]+\s*/\s*[A-Za-z0-9._-]+)|"
    r"(?:\d{2}[A-Za-z]\d{2,4}(?:[-－]\d+)?(?:\s*第?\s*\d+(?:[-—~至]\d+)?\s*页)?)|"
    r"(?:[A-Za-z0-9一二三四五六七八九十①②③④⑤⑥⑦⑧⑨⑩_-]{1,20}\s*"
    r"(?:节点|详图|大样|剖面))"
    r")"
)
_OPENING_RE = re.compile(r"洞口|孔洞|预留洞|预留孔|留洞")
_OPENING_MARK_RE = re.compile(
    r"(?:洞口|孔洞|预留洞|预留孔)(?:编号|代号)?\s*(?:为|：|:|=)?\s*"
    r"(?P<mark>[A-Za-z]{1,4}\s*[-－]?\s*\d+[A-Za-z]?)",
    re.I,
)
_OPENING_DIMENSION_RE = re.compile(
    r"(?:洞口|孔洞|预留洞|预留孔)"
    r"(?:\s*[A-Za-z]{1,4}\s*[-－]?\s*\d+[A-Za-z]?)?"
    r"(?:尺寸|大小|净尺寸)?\s*(?:为|：|:|=)?\s*"
    r"(?P<width>\d{2,5}(?:\.\d+)?)\s*[xX×*]\s*"
    r"(?P<height>\d{2,5}(?:\.\d+)?)\s*(?P<unit>mm|毫米)?"
)
_OPENING_REBAR_RE = re.compile(
    r"(?:洞口|孔洞|洞边|孔边)[^，。；;]{0,48}?"
    r"(?:(?P<position>板面|板底|面筋|底筋|上部|下部|每边|两侧)[、和及\s]*)*"
    r"(?P<each>各|每边)?\s*(?P<count>\d{1,2})\s*"
    r"(?:%%13[12]|[ΦφØ])\s*(?P<diameter>\d{1,3}(?:\.\d+)?)"
    r"(?:\s*@\s*(?P<spacing>\d{2,4}(?:\.\d+)?))?",
    re.I,
)
_OPENING_REBAR_CONTEXT_RE = re.compile(
    r"(?P<prefix>(?:每边|两侧)?\s*(?:(?:板面|板底|面筋|底筋|上部|下部)[、和及\s]*)+)"
    r"(?P<each>各|每边)?\s*(?P<count>\d{1,2})\s*"
    r"(?:%%13[12]|[ΦφØ])\s*(?P<diameter>\d{1,3}(?:\.\d+)?)"
    r"(?:\s*@\s*(?P<spacing>\d{2,4}(?:\.\d+)?))?",
    re.I,
)
_POST_CAST_RE = re.compile(r"(?P<type>沉降|温度|伸缩)?后浇带")
_POST_CAST_WIDTH_RE = re.compile(
    r"(?P<type>沉降|温度|伸缩)?后浇带\s*(?:宽度|宽)?\s*"
    r"(?:为|取|不小于|不得小于|≥|：|:|=)?\s*"
    r"(?P<value>\d{2,5}(?:\.\d+)?)\s*(?P<unit>mm|毫米|m|米)?"
)
_POST_CAST_TIME_RE = re.compile(
    r"(?P<type>沉降|温度|伸缩)?后浇带[^。；;]{0,80}?"
    r"(?P<value>\d{1,4})\s*(?P<unit>d|天|日|月)\s*(?:后|以后|方可)"
)
_POST_CAST_CONCRETE_RE = re.compile(
    r"(?P<type>沉降|温度|伸缩)?后浇带[^。；;]{0,100}?"
    r"(?:(?P<grade>C\d{2,3})|(?P<raise>提高\s*(?:一|1)\s*级))"
)
_CONSTRUCTION_JOINT_RE = re.compile(r"施工缝")
_JOINT_LOCATION_RE = re.compile(
    r"施工缝\s*(?:应|宜|可|不得)?\s*(?:留置|设置|设|留)\s*(?:在|于)\s*"
    r"(?P<location>[^，。；;]{2,50})"
)
_JOINT_TREATMENT_RE = re.compile(
    r"施工缝(?:处|面)?[^，。；;]{0,16}?"
    r"(?P<treatment>凿毛|清理|冲洗|湿润|涂刷水泥浆|设置止水钢板|设止水带|埋设止水带)"
)
_EMBEDDED_RE = re.compile(r"预埋件|预埋钢板|预埋板|预埋套管|预埋锚栓|地脚螺栓")
_EMBEDDED_MARK_RE = re.compile(
    r"(?:预埋件|预埋钢板|预埋板|预埋套管|预埋锚栓)(?:编号|代号)?\s*"
    r"(?:为|：|:|=)?\s*(?P<mark>[A-Za-z]{1,5}\s*[-－]?\s*\d+[A-Za-z]?)",
    re.I,
)
_EMBEDDED_DIMENSION_RE = re.compile(
    r"(?:预埋件|预埋钢板|预埋板)[^，。；;]{0,20}?"
    r"(?P<a>\d{2,5}(?:\.\d+)?)\s*[xX×*]\s*"
    r"(?P<b>\d{2,5}(?:\.\d+)?)"
    r"(?:\s*[xX×*]\s*(?P<c>\d{1,4}(?:\.\d+)?))?\s*(?P<unit>mm|毫米)?"
)
_EMBEDDED_ANCHOR_RE = re.compile(
    r"(?:预埋件|预埋钢板|锚筋|预埋锚栓)[^，。；;]{0,30}?"
    r"(?P<count>\d{1,3})\s*(?:%%13[12]|[ΦφØ])\s*(?P<diameter>\d{1,3}(?:\.\d+)?)"
)
_MEMBER_WORDS: tuple[tuple[str, str], ...] = (
    ("梁", "beam"),
    ("板", "slab"),
    ("柱", "column"),
    ("墙", "wall"),
    ("基础", "foundation"),
    ("楼梯", "stair"),
)
JOINED_UNCERTAIN = "joined_clause_association_uncertain"


def extract_detail_opening_facts(
    records: Iterable[Mapping[str, Any]] | Mapping[str, Any],
) -> list[dict[str, Any]]:
    """提取详图关系与洞口、后浇带、施工缝、预埋件事实。"""

    candidates: list[dict[str, Any]] = []
    for record in iter_records(records):
        text = record_text(record)
        if not text:
            continue
        scope = infer_scope(text)
        conditions = infer_conditions(text)
        candidates.extend(_reference_candidates(record, text, scope, conditions))
        candidates.extend(_opening_candidates(record, text, scope, conditions))
        candidates.extend(_post_cast_candidates(record, text, scope, conditions))
        candidates.extend(_construction_joint_candidates(record, text, scope, conditions))
        candidates.extend(_embedded_candidates(record, text, scope, conditions))
    return dedupe_candidates(candidates)


def extract(
    records: Iterable[Mapping[str, Any]] | Mapping[str, Any],
) -> list[dict[str, Any]]:
    return extract_detail_opening_facts(records)


extract_detail_opening_candidates = extract_detail_opening_facts


def extract_detail_opening_with_coverage(
    records: Iterable[Mapping[str, Any]] | Mapping[str, Any],
) -> dict[str, Any]:
    payload = list(iter_records(records))
    candidates = extract_detail_opening_facts(payload)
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
            "deterministic_detail_opening_text_and_ocr_pass",
            "referenced_values_are_not_copied_without_target_evidence",
            "partial_does_not_authorize_absence_findings",
        ),
    )
    return {"candidates": candidates, "coverage": coverage}


def _reference_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for match in _REFERENCE_RE.finditer(text):
        context = local_clause(text, match.start(), match.end())
        member_text, unresolved = _member_text(record, text, match.start(), match.end())
        subject_value = _subject_from_text(member_text)
        target = re.sub(r"\s+", "", match.group("target")).replace("－", "-")
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="relation",
                subject_value=subject_value,
                property_name="detail_reference",
                operator="reference",
                value_value=value(
                    match.group(0),
                    {"target": target, "target_kind": _reference_kind(match.group("label"), target)},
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


def _opening_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    if not _OPENING_RE.search(text):
        return []
    results: list[dict[str, Any]] = []
    mark_matches = list(_OPENING_MARK_RE.finditer(text))
    for mark_match in mark_matches:
        mark = _normalise_mark(mark_match.group("mark"))
        context = local_clause(text, mark_match.start(), mark_match.end())
        member_text, unresolved = _member_text(record, text, mark_match.start(), mark_match.end())
        object_class = _opening_class(member_text)
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="object",
                subject_value=subject(object_class, raw=mark),
                property_name="opening_mark",
                operator="exists",
                value_value=value(mark_match.group("mark"), mark),
                match=mark_match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, bool(unresolved), base=0.98),
                unresolved=unresolved,
                context=context,
            )
        )

    for match in _OPENING_DIMENSION_RE.finditer(text):
        context = local_clause(text, match.start(), match.end())
        mark, unresolved = _bound_opening_mark(
            mark_matches, text, match.start(), match.end()
        )
        member_text, member_unresolved = _member_text(record, text, match.start(), match.end())
        unresolved = [*unresolved, *member_unresolved]
        object_class = _opening_class(member_text)
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="property_fact",
                subject_value=subject(object_class, raw=mark),
                property_name="opening_dimensions",
                operator=infer_operator(context),
                value_value=value(
                    match.group(0),
                    {
                        "width_mm": decimal(match.group("width")),
                        "height_mm": decimal(match.group("height")),
                    },
                    unit="mm",
                ),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, bool(unresolved), base=0.97),
                unresolved=unresolved,
                context=context,
            )
        )

    rebar_matches = list(_OPENING_REBAR_RE.finditer(text))
    occupied = [match.span() for match in rebar_matches]
    rebar_matches.extend(
        match
        for match in _OPENING_REBAR_CONTEXT_RE.finditer(text)
        if not any(_overlaps(match.span(), span) for span in occupied)
    )
    for match in rebar_matches:
        context = local_clause(text, match.start(), match.end())
        mark, mark_unresolved = _bound_opening_mark(
            mark_matches, text, match.start(), match.end()
        )
        member_text, member_unresolved = _member_text(record, text, match.start(), match.end())
        object_class = _opening_class(member_text)
        parsed = {
            "count": int(match.group("count")),
            "diameter_mm": decimal(match.group("diameter")),
            "spacing_mm": decimal(match.group("spacing")) if match.group("spacing") else None,
            "distribution": "each_side" if match.group("each") or "每边" in match.group(0) else None,
            "layers": _opening_layers(match.group(0)),
        }
        unresolved: list[dict[str, str] | str] = [*mark_unresolved, *member_unresolved]
        if parsed["distribution"] is None:
            unresolved.append({"field": "value.distribution", "reason": "distribution_not_explicit"})
        if not parsed["layers"]:
            unresolved.append({"field": "value.layers", "reason": "reinforcement_layer_not_explicit"})
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="property_fact",
                subject_value=subject(object_class, raw=mark, part="edge"),
                property_name="opening_edge_reinforcement",
                operator=infer_operator(context),
                value_value=value(match.group(0), parsed, unit="mm"),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, bool(unresolved), base=0.96),
                unresolved=unresolved,
                context=context,
            )
        )

    if not results:
        match = _OPENING_RE.search(text)
        assert match is not None
        context = local_clause(text, match.start(), match.end())
        member_text, member_unresolved = _member_text(record, text, match.start(), match.end())
        object_class = _opening_class(member_text)
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="object",
                subject_value=subject(object_class),
                property_name="opening_presence",
                operator="exists",
                value_value=value(match.group(0), True),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, True, base=0.85),
                unresolved=[
                    {"field": "subject.object_mark", "reason": "opening_mark_not_explicit_in_source"},
                    *member_unresolved,
                ],
                context=context,
            )
        )
    return results


def _post_cast_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    first = _POST_CAST_RE.search(text)
    if first is None:
        return []
    results: list[dict[str, Any]] = []
    strip_type = _post_cast_type(first.group("type"))
    base_subject = subject("post_cast_strip", raw=first.group(0))
    first_context = local_clause(text, first.start(), first.end())
    results.append(
        fact_candidate(
            record,
            domain="detail_opening",
            fact_kind="object",
            subject_value=base_subject,
            property_name="post_cast_strip_type",
            operator="exists",
            value_value=value(first.group(0), strip_type),
            match=first,
            scope=scope,
            conditions=conditions,
            confidence=_confidence(record, strip_type == "unspecified", base=0.94),
            unresolved=(
                [{"field": "value.type", "reason": "post_cast_strip_type_not_explicit"}]
                if strip_type == "unspecified"
                else []
            ),
            context=first_context,
        )
    )
    for match in _POST_CAST_WIDTH_RE.finditer(text):
        context = local_clause(text, match.start(), match.end())
        strip_subject = subject("post_cast_strip", raw=match.group(0).split("宽", 1)[0])
        raw_unit = match.group("unit") or "mm"
        numeric = decimal(match.group("value"))
        width_mm = numeric * 1000 if raw_unit in {"m", "米"} else numeric
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="property_fact",
                subject_value=strip_subject,
                property_name="post_cast_strip_width",
                operator=infer_operator(context),
                value_value=value(match.group(0), width_mm, unit="mm"),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, False, base=0.97),
                context=context,
            )
        )
    for match in _POST_CAST_TIME_RE.finditer(text):
        context = local_clause(text, match.start(), match.end())
        strip_subject = subject(
            "post_cast_strip", raw=f"{match.group('type') or ''}后浇带"
        )
        unit = "day" if match.group("unit") in {"d", "天", "日"} else "month"
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="applicability_rule",
                subject_value=strip_subject,
                property_name="post_cast_strip_earliest_closure_time",
                operator="min",
                value_value=value(match.group(0), decimal(match.group("value")), unit=unit),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, False, base=0.95),
                context=context,
            )
        )
    for match in _POST_CAST_CONCRETE_RE.finditer(text):
        context = local_clause(text, match.start(), match.end())
        strip_subject = subject(
            "post_cast_strip", raw=f"{match.group('type') or ''}后浇带"
        )
        normalized = (
            {"strength_grade": match.group("grade").upper()}
            if match.group("grade")
            else {"relative_strength_grade_increase": 1}
        )
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="applicability_rule",
                subject_value=strip_subject,
                property_name="post_cast_strip_concrete",
                operator="required",
                value_value=value(match.group(0), normalized),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, False, base=0.95),
                context=context,
            )
        )
    return results


def _construction_joint_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    first = _CONSTRUCTION_JOINT_RE.search(text)
    if first is None:
        return []
    results: list[dict[str, Any]] = []
    for match in _JOINT_LOCATION_RE.finditer(text):
        context = local_clause(text, match.start(), match.end())
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="applicability_rule",
                subject_value=subject("construction_joint"),
                property_name="construction_joint_location",
                operator=infer_operator(context),
                value_value=value(match.group("location"), match.group("location").strip()),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, False, base=0.91),
                context=context,
            )
        )
    treatment_clauses = list(
        dict.fromkeys(
            local_clause(text, match.start(), match.end())
            for match in _CONSTRUCTION_JOINT_RE.finditer(text)
        )
    )
    for joint_text in treatment_clauses:
        treatments = [
            treatment
            for treatment in (
                "凿毛",
                "清理",
                "冲洗",
                "湿润",
                "涂刷水泥浆",
                "设置止水钢板",
                "设止水带",
                "埋设止水带",
            )
            if treatment in joint_text
        ]
        if not treatments:
            continue
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="applicability_rule",
                subject_value=subject("construction_joint"),
                property_name="construction_joint_treatment",
                operator="required",
                value_value=value("、".join(treatments), list(dict.fromkeys(treatments))),
                matched_text="、".join(treatments),
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, False, base=0.94),
                context=joint_text,
            )
        )
    if not results:
        context = local_clause(text, first.start(), first.end())
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="object",
                subject_value=subject("construction_joint"),
                property_name="construction_joint_presence",
                operator="exists",
                value_value=value(first.group(0), True),
                match=first,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, True, base=0.82),
                unresolved=[{"field": "property", "reason": "joint_rule_not_explicit"}],
                context=context,
            )
        )
    return results


def _embedded_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    first = _EMBEDDED_RE.search(text)
    if first is None:
        return []
    results: list[dict[str, Any]] = []
    mark_matches = list(_EMBEDDED_MARK_RE.finditer(text))
    first_context = local_clause(text, first.start(), first.end())
    mark, mark_unresolved = _bound_named_mark(
        mark_matches,
        text,
        first.start(),
        first.end(),
        noun="embedded_item",
    )
    embedded_type = _embedded_type(first.group(0))
    results.append(
        fact_candidate(
            record,
            domain="detail_opening",
            fact_kind="object",
            subject_value=subject(embedded_type, raw=mark),
            property_name="embedded_item_type",
            operator="exists",
            value_value=value(first.group(0), embedded_type),
            match=first,
            scope=scope,
            conditions=conditions,
            confidence=_confidence(record, False, base=0.96),
            unresolved=mark_unresolved,
            context=first_context,
        )
    )
    for mark_match in mark_matches:
        mark = _normalise_mark(mark_match.group("mark"))
        context = local_clause(text, mark_match.start(), mark_match.end())
        embedded_type = _embedded_type_from_context(context)
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="property_fact",
                subject_value=subject(embedded_type, raw=mark),
                property_name="embedded_item_mark",
                operator="eq",
                value_value=value(mark_match.group("mark"), mark),
                match=mark_match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, False, base=0.98),
                context=context,
            )
        )
    for match in _EMBEDDED_DIMENSION_RE.finditer(text):
        context = local_clause(text, match.start(), match.end())
        mark, mark_unresolved = _bound_named_mark(
            mark_matches,
            text,
            match.start(),
            match.end(),
            noun="embedded_item",
        )
        embedded_type = _embedded_type_from_context(context)
        normalized = {
            "width_mm": decimal(match.group("a")),
            "height_mm": decimal(match.group("b")),
            "thickness_mm": decimal(match.group("c")) if match.group("c") else None,
        }
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="property_fact",
                subject_value=subject(embedded_type, raw=mark),
                property_name="embedded_item_dimensions",
                operator=infer_operator(context),
                value_value=value(match.group(0), normalized, unit="mm"),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, not bool(mark), base=0.96),
                unresolved=mark_unresolved,
                context=context,
            )
        )
    for match in _EMBEDDED_ANCHOR_RE.finditer(text):
        context = local_clause(text, match.start(), match.end())
        mark, mark_unresolved = _bound_named_mark(
            mark_matches,
            text,
            match.start(),
            match.end(),
            noun="embedded_item",
        )
        embedded_type = _embedded_type_from_context(context)
        results.append(
            fact_candidate(
                record,
                domain="detail_opening",
                fact_kind="property_fact",
                subject_value=subject(embedded_type, raw=mark, part="anchor"),
                property_name="embedded_anchor_reinforcement",
                operator=infer_operator(context),
                value_value=value(
                    match.group(0),
                    {
                        "count": int(match.group("count")),
                        "diameter_mm": decimal(match.group("diameter")),
                    },
                    unit="mm",
                ),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, not bool(mark), base=0.95),
                unresolved=mark_unresolved,
                context=context,
            )
        )
    return results


def _subject_from_text(text: str) -> dict[str, Any]:
    if _OPENING_RE.search(text):
        return subject(_opening_class(text))
    if _POST_CAST_RE.search(text):
        return subject("post_cast_strip")
    if _CONSTRUCTION_JOINT_RE.search(text):
        return subject("construction_joint")
    if _EMBEDDED_RE.search(text):
        return subject(_embedded_type(_EMBEDDED_RE.search(text).group(0)))  # type: ignore[union-attr]
    for raw, normalized in _MEMBER_WORDS:
        if raw in text:
            return subject(normalized, raw=raw)
    return subject("structural_detail")


def _member_text(record: Mapping[str, Any], text: str, start: int, end: int) -> tuple[str, list[str]]:
    """The text the member of the hit ``text[start:end]`` is read from, and why that reading is uncertain.

    A sentence ``note_layout`` joined over lines can name several members, and the first by priority is not the
    hit's: there the member comes from the hit's own comma-delimited part, or from the sentence where the part
    names none and the sentence one. A part naming several, a sentence naming several around a part that names
    none, or a comma just after another member word (``墙,板上预留洞`` lists members) leave it unresolved."""

    sentence = local_clause(text, start, end)
    if not _joined_record(record):
        return sentence, []
    left, right = local_clause_bounds(text, start, end)
    clause = text[left:right]
    part_left, part_right = comma_part_bounds(clause, start - left, end - left)
    part = clause[part_left:part_right]
    part_kinds = _member_kinds(part)
    before = clause[: max(0, part_left - 1)].rstrip()
    listed = {kind for raw, kind in _MEMBER_WORDS if before.endswith(raw)}
    if len(part_kinds) == 1 and listed <= part_kinds:
        return part, []
    if not part_kinds and len(_member_kinds(clause)) <= 1:
        return sentence, []
    return (part if part_kinds else sentence), [JOINED_UNCERTAIN]


def _member_kinds(text: str) -> set[str]:
    return {kind for raw, kind in _MEMBER_WORDS if raw in text}


def _joined_record(record: Mapping[str, Any]) -> bool:
    handles = record.get("handles")
    return (
        record.get("source_kind") in {"joined_annotation", "table_footer"}
        and isinstance(handles, (list, tuple)) and len(handles) > 1
    )


def _opening_class(text: str) -> str:
    if "板" in text:
        return "slab_opening"
    if "墙" in text:
        return "wall_opening"
    if "梁" in text:
        return "beam_opening"
    if "基础" in text or "筏板" in text:
        return "foundation_opening"
    return "structural_opening"


def _opening_layers(text: str) -> list[str]:
    layers: list[str] = []
    if "板面" in text or "面筋" in text or "上部" in text:
        layers.append("top")
    if "板底" in text or "底筋" in text or "下部" in text:
        layers.append("bottom")
    return layers


def _reference_kind(label: str | None, target: str) -> str:
    if label == "图集" or re.match(r"\d{2}[A-Za-z]\d{2,4}", target):
        return "standard_atlas"
    if label in {"节点", "详图", "大样", "剖面"}:
        return "detail"
    if "/" in target:
        return "sheet_detail_index"
    if "页" in target:
        return "page"
    return "drawing_or_detail"


def _post_cast_type(raw: str | None) -> str:
    return {
        "沉降": "settlement",
        "温度": "temperature",
        "伸缩": "movement",
        None: "unspecified",
    }[raw]


def _embedded_type(raw: str) -> str:
    if "套管" in raw:
        return "embedded_sleeve"
    if "锚栓" in raw or "地脚螺栓" in raw:
        return "embedded_anchor_bolt"
    if "钢板" in raw or "预埋板" in raw:
        return "embedded_plate"
    return "embedded_item"


def _embedded_type_from_context(text: str) -> str:
    match = _EMBEDDED_RE.search(text)
    return _embedded_type(match.group(0)) if match else "embedded_item"


def _bound_opening_mark(
    marks: list[re.Match[str]],
    text: str,
    start: int,
    end: int,
) -> tuple[str | None, list[dict[str, str]]]:
    return _bound_named_mark(marks, text, start, end, noun="opening")


def _bound_named_mark(
    marks: list[re.Match[str]],
    text: str,
    start: int,
    end: int,
    *,
    noun: str,
) -> tuple[str | None, list[dict[str, str]]]:
    local = [
        match
        for match in marks
        if same_local_clause(text, match.span("mark"), (start, end))
    ]
    if not local:
        reason = f"{noun}_marks_exist_outside_local_clause" if marks else f"{noun}_mark_not_explicit"
        return None, [{"field": "subject.object_mark", "reason": reason}]
    if len(local) == 1:
        return _normalise_mark(local[0].group("mark")), []
    ranked = sorted(
        (
            _span_distance(match.span("mark"), (start, end)),
            _normalise_mark(match.group("mark")),
        )
        for match in local
    )
    if ranked[0][0] <= 80 and ranked[1][0] - ranked[0][0] >= 20:
        return ranked[0][1], []
    return None, [
        {
            "field": "subject.object_mark",
            "reason": f"multiple_{noun}_marks_require_alignment",
        }
    ]


def _normalise_mark(raw: str) -> str:
    return re.sub(r"\s+", "", raw).replace("－", "-").upper()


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
