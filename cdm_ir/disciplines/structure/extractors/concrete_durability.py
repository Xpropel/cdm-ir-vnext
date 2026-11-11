"""混凝土与耐久性事实候选提取器。

覆盖混凝土强度、抗渗等级、环境类别、保护层、外加剂和防水混凝土。
本模块只解析输入文本中明确出现的声明；没有构件或范围时以
``unresolved`` 显式保留，不用当前测试图纸补值。

说明页表格的单元格记录（带 ``table_context``，由 ``note_layout`` 按表格线
归行归列）走表格通道：强度、抗渗、保护层只从本格文字取值，表名与列头
只作为判断依据，表头里的等级从不当作取值；主体先看本格文字，再看行头，
行头认不出构件时保留原文并标为未解出。一格里同一属性有两个以上的值、
而本格没有逐值点名不同构件时，这些值都标为未解出。

值带面别（迎水面、迎土面、内侧……；表格看表名、行头、列头与本格，正文看
值所在的逗号分句）时只属于构件的那一面；结构化范围还没有面别，标为未解出。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from .contracts import make_coverage
from .general_rules import FACE_QUALIFIER_RE, FACE_QUALIFIER_REASON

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
    subject,
    value,
)

MANIFEST = {
    "id": "structure_concrete_durability_extractor",
    "title": "混凝土与耐久性事实提取器",
    "discipline": "structure",
    "grammar_layer": "discipline_notation",
    "grammar_layers": ("gb_text", "discipline_notation", "document_claim"),
    "depends_on": ("documents", "table_extractor", "structure_scope_binding"),
    "consumes": ("documents", "table_extractor", "annotation_extractor"),
    "emits": "structure_parameter_candidate",
    "emits_artifact": "concrete_durability_candidates",
    "code_paths": (
        "cdm_ir/disciplines/structure/extractors/concrete_durability.py",
        "cdm_ir/disciplines/structure/extractors/general_rules.py",
    ),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "available",
    "entry": "extract_concrete_durability_candidates",
}

EXTRACTOR_ID = MANIFEST["id"]
PARAMETER_FAMILIES = (
    "material.concrete_strength",
    "material.concrete_impermeability",
    "durability.environment_class",
    "durability.concrete_cover",
    "material.concrete_admixture",
    "material.waterproof_concrete",
)

_CONCRETE_STRENGTH_RE = re.compile(r"(?<![A-Za-z0-9])C(?P<grade>\d{2,3})(?![A-Za-z0-9])", re.I)
_IMPERMEABILITY_RE = re.compile(r"(?<![A-Za-z0-9])P(?P<grade>\d{1,2})(?![A-Za-z0-9])", re.I)
_ENVIRONMENT_RE = re.compile(
    r"(?:环境类别|环境作用类别|所处环境)\s*(?:为|按|采用|：|:|=)?\s*"
    r"(?P<grade>[ⅠⅡⅢⅣⅤIVX一二三四五六1-6]+\s*[a-cA-C]?\s*类?)"
)
_COVER_VALUE_RE = re.compile(
    r"(?:保护层(?:厚度)?|净保护层)\s*(?:为|取|采用|不小于|不应小于|不得小于|≥|：|:|=)?\s*"
    r"(?P<value>\d{1,3}(?:\.\d+)?)\s*(?P<unit>mm|毫米)?"
)
_MEMBER_COVER_RE = re.compile(
    r"(?P<member>基础底板|筏板|承台|基础梁|地下室外墙|剪力墙|楼梯板|梁|柱|板|墙|基础)"
    r"(?:纵向受力钢筋|钢筋)?(?:的)?(?:保护层(?:厚度)?|净保护层)?\s*"
    r"(?:为|取|采用|不小于|不应小于|不得小于|≥|：|:|=)?\s*"
    r"(?P<value>\d{1,3}(?:\.\d+)?)\s*(?P<unit>mm|毫米)"
)
_TABLE_COVER_RE = re.compile(
    r"(?P<member>基础底板|筏板|承台|基础梁|地下室外墙|剪力墙|楼梯板|梁|柱|板|墙|基础)"
    r"\s*(?P<value>\d{1,3}(?:\.\d+)?)\s*(?P<unit>mm|毫米)?"
)
_ADMIXTURE_RE = re.compile(
    r"(?:掺入|掺加|掺|添加)\s*"
    r"(?:(?P<dosage>\d+(?:\.\d+)?\s*%)\s*(?:的)?)?"
    r"(?P<name>[\u4e00-\u9fffA-Za-z0-9-]{0,20}?(?:膨胀剂|减水剂|防水剂|抗裂剂|早强剂|"
    r"缓凝剂|引气剂|防冻剂|阻锈剂|外加剂))"
)
_ADMIXTURE_NAMED_RE = re.compile(
    r"外加剂\s*(?:采用|选用|为|：|:|=)\s*"
    r"(?P<name>[^，。；;]{1,32}?)(?=$|，|。|；|;)"
)
_WATERPROOF_CONCRETE_RE = re.compile(r"(?:采用|使用|应为|均为|为)?\s*防水混凝土")
_TABLE_STRENGTH_CUE_RE = re.compile(r"强度等级|混凝土|砼")
_TABLE_NOT_CONCRETE_RE = re.compile(r"砌体|砂浆|砖|砌块|钢筋|焊")
_TABLE_COVER_VALUE_RE = re.compile(r"(?P<value>\d{1,3}(?:\.\d+)?)\s*(?P<unit>mm|毫米)?")
# 保护层表格的裸数按毫米读（与正文保护层同一约定）；超出此范围的数不当保护层。
TABLE_COVER_RANGE_MM = (10.0, 100.0)
_ROW_ITEM_SPLIT_RE = re.compile(r"[,，、/;；]|及|和|与")
# ``%%P0``、``%%C12`` 是 CAD 的 ±、直径转义，不是等级；按原长遮住后再匹配，位置不变。
_CAD_ESCAPE_RE = re.compile(r"%%[A-Za-z]")

_SUBJECT_TERMS: tuple[tuple[str, str], ...] = (
    ("地下室外墙", "basement_wall"),
    ("基础垫层", "foundation_blinding"),
    ("电梯基坑", "elevator_pit"),
    ("消防水池", "fire_water_tank"),
    ("剪力墙", "shear_wall"),
    ("框架柱", "frame_column"),
    ("基础底板", "foundation_slab"),
    ("基础梁", "foundation_beam"),
    ("楼梯板", "stair_slab"),
    ("筏板", "raft_foundation"),
    ("承台", "pile_cap"),
    ("水池", "water_tank"),
    ("梁板", "beam_and_slab"),
    ("柱", "column"),
    ("梁", "beam"),
    ("板", "slab"),
    ("墙", "wall"),
    ("基础", "foundation"),
)


def extract_concrete_durability_facts(
    records: Iterable[Mapping[str, Any]] | Mapping[str, Any],
) -> list[dict[str, Any]]:
    """从文本记录提取混凝土与耐久性事实候选。"""

    candidates: list[dict[str, Any]] = []
    for record in iter_records(records):
        text = record_text(record)
        if not text:
            continue
        scope = infer_scope(text)
        conditions = infer_conditions(text)
        table = record.get("table_context")
        found: list[dict[str, Any]] = []
        if isinstance(table, Mapping):
            found.extend(_table_cell_candidates(record, text, table))
        else:
            found.extend(_strength_candidates(record, text, scope, conditions))
            found.extend(_impermeability_candidates(record, text, scope, conditions))
        found.extend(_environment_candidates(record, text, scope, conditions))
        if not isinstance(table, Mapping):
            found.extend(_cover_candidates(record, text, scope, conditions))
        found.extend(_admixture_candidates(record, text, scope, conditions))
        found.extend(_waterproof_candidates(record, text, scope, conditions))
        if isinstance(table, Mapping):
            if _table_face_qualified(table, text):
                for candidate in found:
                    _add_reason(candidate, FACE_QUALIFIER_REASON)
        else:
            _flag_face_qualifiers(text, found)
        if _joined_record(record):
            _flag_joined_operators(text, found)
        candidates.extend(found)
    return dedupe_candidates(candidates)


def _flag_face_qualifiers(text: str, candidates: list[dict[str, Any]]) -> None:
    for candidate in candidates:
        span = (candidate.get("source") or {}).get("locator", {}).get("span")
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            continue
        if FACE_QUALIFIER_RE.search(_clause_at(text, int(span[0]), int(span[1]))):
            _add_reason(candidate, FACE_QUALIFIER_REASON)


def _table_face_qualified(table: Mapping[str, Any], text: str) -> bool:
    labels = [
        str(item)
        for pair in table.get("row_labels") or ()
        if isinstance(pair, (list, tuple))
        for item in pair
    ]
    parts = [
        str(table.get("caption") or ""),
        *(str(item) for item in table.get("row_headers") or ()),
        *(str(item) for item in table.get("column_headers") or ()),
        *labels,
        text,
    ]
    return any(FACE_QUALIFIER_RE.search(part) for part in parts)


def _add_reason(candidate: dict[str, Any], reason: str) -> None:
    if reason not in candidate["unresolved"]:
        candidate["unresolved"].append(reason)


def _joined_record(record: Mapping[str, Any]) -> bool:
    """A sentence ``note_layout`` read over several drawn texts."""

    handles = record.get("handles")
    return (
        record.get("source_kind") in {"joined_annotation", "table_footer"}
        and isinstance(handles, (list, tuple)) and len(handles) > 1
    )


def _flag_joined_operators(text: str, candidates: list[dict[str, Any]]) -> None:
    """In a sentence joined over lines, an operator read from the whole sentence must be the one the value's own
    comma-delimited part gives (a 不应低于 on cement grade is not the admixture's), else it is left unresolved."""

    for candidate in candidates:
        span = (candidate.get("source") or {}).get("locator", {}).get("span")
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            continue
        start, end = int(span[0]), int(span[1])
        if infer_operator(_clause_at(text, start, end)) != infer_operator(local_clause(text, start, end)):
            _add_reason(candidate, "joined_clause_association_uncertain")


def extract(
    records: Iterable[Mapping[str, Any]] | Mapping[str, Any],
) -> list[dict[str, Any]]:
    """供轻量注册器调用的统一别名。"""

    return extract_concrete_durability_facts(records)


extract_concrete_durability_candidates = extract_concrete_durability_facts


def extract_concrete_durability_with_coverage(
    records: Iterable[Mapping[str, Any]] | Mapping[str, Any],
) -> dict[str, Any]:
    payload = list(iter_records(records))
    candidates = extract_concrete_durability_facts(payload)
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
            "deterministic_text_and_ocr_pass",
            "partial_does_not_authorize_absence_findings",
        ),
    )
    return {"candidates": candidates, "coverage": coverage}


def _strength_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for match in _CONCRETE_STRENGTH_RE.finditer(text):
        clause = _grade_context(text, match, _CONCRETE_STRENGTH_RE)
        audit_clause = local_clause(text, match.start(), match.end())
        if not _has_concrete_context(clause, audit_clause):
            continue
        subject_value, unresolved = _subject_from_context(clause)
        results.append(
            fact_candidate(
                record,
                domain="concrete_durability",
                fact_kind="property_fact",
                subject_value=subject_value,
                property_name="concrete_strength_grade",
                operator=infer_operator(audit_clause),
                value_value=value(match.group(0).upper(), f"C{int(match.group('grade'))}"),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, unresolved, base=0.96),
                unresolved=unresolved,
                context=audit_clause,
            )
        )
    return results


def _impermeability_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for match in _IMPERMEABILITY_RE.finditer(text):
        clause = _grade_context(text, match, _IMPERMEABILITY_RE)
        audit_clause = local_clause(text, match.start(), match.end())
        if not re.search(r"抗渗|防水混凝土|防水砼", clause + audit_clause):
            continue
        subject_value, unresolved = _subject_from_context(clause)
        if unresolved:
            subject_value, unresolved = _subject_from_context(audit_clause)
        results.append(
            fact_candidate(
                record,
                domain="concrete_durability",
                fact_kind="property_fact",
                subject_value=subject_value,
                property_name="impermeability_grade",
                operator=infer_operator(audit_clause),
                value_value=value(match.group(0).upper(), f"P{int(match.group('grade'))}"),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, unresolved, base=0.97),
                unresolved=unresolved,
                context=audit_clause,
            )
        )
    return results


def _environment_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for match in _ENVIRONMENT_RE.finditer(text):
        clause = _clause_at(text, match.start(), match.end())
        audit_clause = local_clause(text, match.start(), match.end())
        subject_value, unresolved = _subject_from_context(clause, fallback="structural_member")
        grade = _normalise_environment_grade(match.group("grade"))
        results.append(
            fact_candidate(
                record,
                domain="concrete_durability",
                fact_kind="property_fact",
                subject_value=subject_value,
                property_name="exposure_environment_class",
                operator=infer_operator(audit_clause),
                value_value=value(match.group("grade"), grade),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, unresolved, base=0.94),
                unresolved=unresolved,
                context=audit_clause,
            )
        )
    return results


def _cover_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    covered_spans: list[tuple[int, int]] = []
    for match in _MEMBER_COVER_RE.finditer(text):
        clause = _clause_at(text, match.start(), match.end())
        if "保护层" not in match.group(0) and "保护层" not in clause:
            continue
        covered_spans.append(match.span())
        member = match.group("member")
        subject_value = _subject_for_terms([(member, _subject_type(member))])
        results.append(
            _cover_fact(record, text, match, subject_value, scope, conditions, unresolved=[])
        )

    # 表格 OCR 常把表头「保护层厚度」与多组“梁25、柱30”收在同一记录。
    if "保护层" in text:
        for match in _TABLE_COVER_RE.finditer(text):
            if any(_overlaps(match.span(), span) for span in covered_spans):
                continue
            member = match.group("member")
            subject_value = _subject_for_terms([(member, _subject_type(member))])
            results.append(
                _cover_fact(record, text, match, subject_value, scope, conditions, unresolved=[])
            )
            covered_spans.append(match.span())

    for match in _COVER_VALUE_RE.finditer(text):
        if any(_overlaps(match.span(), span) for span in covered_spans):
            continue
        clause = _clause_at(text, match.start(), match.end())
        subject_value, unresolved = _subject_from_context(clause, fallback="reinforcement")
        results.append(
            _cover_fact(record, text, match, subject_value, scope, conditions, unresolved=unresolved)
        )
    return results


def _cover_fact(
    record: Mapping[str, Any],
    text: str,
    match: re.Match[str],
    subject_value: Mapping[str, Any],
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
    unresolved: list[dict[str, str]],
) -> dict[str, Any]:
    clause = _clause_at(text, match.start(), match.end())
    audit_clause = local_clause(text, match.start(), match.end())
    return fact_candidate(
        record,
        domain="concrete_durability",
        fact_kind="property_fact",
        subject_value=subject_value,
        property_name="nominal_concrete_cover",
        operator=infer_operator(audit_clause),
        value_value=value(match.group("value"), decimal(match.group("value")), unit="mm"),
        match=match,
        scope=scope,
        conditions=conditions,
        confidence=_confidence(record, unresolved, base=0.95),
        unresolved=unresolved,
        context=audit_clause,
    )


def _admixture_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    matches = list(_ADMIXTURE_RE.finditer(text))
    if not matches:
        matches = list(_ADMIXTURE_NAMED_RE.finditer(text))
    for match in matches:
        clause = _clause_at(text, match.start(), match.end())
        audit_clause = local_clause(text, match.start(), match.end())
        subject_value, unresolved = _subject_from_context(clause, fallback="concrete")
        dosage = match.groupdict().get("dosage")
        normalized: dict[str, Any] = {"name": match.group("name").strip()}
        if dosage:
            normalized["dosage_percent"] = decimal(dosage.replace("%", "").strip())
        results.append(
            fact_candidate(
                record,
                domain="concrete_durability",
                fact_kind="property_fact",
                subject_value=subject_value,
                property_name="concrete_admixture",
                operator=infer_operator(audit_clause),
                value_value=value(match.group(0), normalized),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, unresolved, base=0.91),
                unresolved=unresolved,
                context=audit_clause,
            )
        )
    return results


def _waterproof_candidates(
    record: Mapping[str, Any],
    text: str,
    scope: Mapping[str, Any],
    conditions: list[dict[str, str]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for match in _WATERPROOF_CONCRETE_RE.finditer(text):
        clause = _clause_at(text, match.start(), match.end())
        audit_clause = local_clause(text, match.start(), match.end())
        subject_value, unresolved = _subject_from_context(clause, fallback="concrete")
        results.append(
            fact_candidate(
                record,
                domain="concrete_durability",
                fact_kind="property_fact",
                subject_value=subject_value,
                property_name="waterproof_concrete_required",
                operator=infer_operator(audit_clause),
                value_value=value(match.group(0), True),
                match=match,
                scope=scope,
                conditions=conditions,
                confidence=_confidence(record, unresolved, base=0.92),
                unresolved=unresolved,
                context=audit_clause,
            )
        )
    return results


def _table_cell_candidates(
    record: Mapping[str, Any],
    text: str,
    table: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """说明页表格的一个单元格：值只取本格文字，表名与列头只作依据。

    候选的原文是整行上下文（表名 | 行头 | 列头: 本格），命中位置落在末尾的本格文字上。
    """

    context = str(table.get("context") or "")
    if not text or not context.endswith(text):
        return []
    offset = len(context) - len(text)
    shown = {**record, "raw_text": context, "text": context}
    column_headers = [str(item) for item in table.get("column_headers") or ()]
    cue = _compact(" ".join([str(table.get("caption") or ""), *column_headers]))
    header_cue = _compact(" ".join(column_headers))
    row_headers = [str(item) for item in table.get("row_headers") or () if str(item).strip()]
    environment = _row_environment(table.get("row_labels"))
    scope = {"environment": environment} if environment else None
    results: list[dict[str, Any]] = []

    masked = _CAD_ESCAPE_RE.sub(lambda item: "%%" + "_" * (len(item.group(0)) - 2), text)
    concrete_table = bool(_TABLE_STRENGTH_CUE_RE.search(cue)) and not _TABLE_NOT_CONCRETE_RE.search(cue)
    named: list[tuple[dict[str, Any], bool]] = []
    for match in _CONCRETE_STRENGTH_RE.finditer(masked):
        clause = _grade_context(masked, match, _CONCRETE_STRENGTH_RE)
        if not (concrete_table or re.search(r"混凝土|砼", clause)):
            continue
        shifted = _shifted(_CONCRETE_STRENGTH_RE, context, offset, match)
        if shifted is None:
            continue
        subject_value, unresolved = _table_subject(clause, row_headers)
        results.append(
            fact_candidate(
                shown,
                domain="concrete_durability",
                fact_kind="property_fact",
                subject_value=subject_value,
                property_name="concrete_strength_grade",
                operator=_table_operator(local_clause(masked, match.start(), match.end()), header_cue),
                value_value=value(match.group(0).upper(), f"C{int(match.group('grade'))}"),
                match=shifted,
                scope=scope,
                confidence=_confidence(record, unresolved, base=0.96),
                unresolved=unresolved,
                context=context,
            )
        )
        named.append((results[-1], _names_member(clause)))

    impermeability_table = "抗渗" in cue
    for match in _IMPERMEABILITY_RE.finditer(masked):
        clause = _grade_context(masked, match, _IMPERMEABILITY_RE)
        if not (impermeability_table or re.search(r"抗渗|防水混凝土|防水砼", clause)):
            continue
        shifted = _shifted(_IMPERMEABILITY_RE, context, offset, match)
        if shifted is None:
            continue
        subject_value, unresolved = _table_subject(clause, row_headers)
        results.append(
            fact_candidate(
                shown,
                domain="concrete_durability",
                fact_kind="property_fact",
                subject_value=subject_value,
                property_name="impermeability_grade",
                operator=_table_operator(local_clause(masked, match.start(), match.end()), header_cue),
                value_value=value(match.group(0).upper(), f"P{int(match.group('grade'))}"),
                match=shifted,
                scope=scope,
                confidence=_confidence(record, unresolved, base=0.97),
                unresolved=unresolved,
                context=context,
            )
        )
        named.append((results[-1], _names_member(clause)))
    _flag_unaligned_grades(named)

    cover = _TABLE_COVER_VALUE_RE.fullmatch(text)
    if (
        cover is not None and "保护层" in cue
        and TABLE_COVER_RANGE_MM[0] <= float(cover.group("value")) <= TABLE_COVER_RANGE_MM[1]
    ):
        shifted = _shifted(_TABLE_COVER_VALUE_RE, context, offset, cover)
        if shifted is not None:
            subject_value, unresolved = _row_subject(row_headers)
            results.append(
                fact_candidate(
                    shown,
                    domain="concrete_durability",
                    fact_kind="property_fact",
                    subject_value=subject_value,
                    property_name="nominal_concrete_cover",
                    operator=_table_operator(text, header_cue),
                    value_value=value(cover.group("value"), decimal(cover.group("value")), unit="mm"),
                    match=shifted,
                    scope=scope,
                    confidence=_confidence(record, unresolved, base=0.95),
                    unresolved=unresolved,
                    context=context,
                )
            )
    return results


def _shifted(
    regex: re.Pattern[str], context: str, offset: int, match: re.Match[str],
) -> re.Match[str] | None:
    shifted = regex.match(context, offset + match.start())
    if shifted is None or shifted.end() != offset + match.end():
        return None
    return shifted


def _table_operator(clause: str, header_cue: str) -> str:
    operator = infer_operator(clause)
    if operator != "eq":
        return operator
    if re.search(r"最低|最小", header_cue):
        return "min"
    if re.search(r"最高|最大", header_cue):
        return "max"
    return operator


def _table_subject(
    clause: str, row_headers: list[str],
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    if _names_member(clause):
        return _subject_from_context(clause)
    return _row_subject(row_headers)


def _names_member(clause: str) -> bool:
    return any(raw in clause for raw, _kind in _SUBJECT_TERMS)


def _flag_unaligned_grades(named: list[tuple[dict[str, Any], bool]]) -> None:
    """一格里同一属性的两个以上等级（``C30/C35``、``C30(C25)``、``C25~C30``）只有在本格逐个点名
    不同构件时（``柱、剪力墙C40,梁板C35``）才各归其主；否则哪个都不归。"""

    by_property: dict[str, list[tuple[dict[str, Any], bool]]] = {}
    for candidate, member_named in named:
        by_property.setdefault(str(candidate["property"]), []).append((candidate, member_named))
    for items in by_property.values():
        if len(items) < 2:
            continue
        subjects = [
            (item["subject"].get("object_class"), item["subject"].get("object_mark")) for item, _named in items
        ]
        if all(member_named for _item, member_named in items) and len(set(subjects)) == len(subjects):
            continue
        for item, _named in items:
            _add_reason(item, "multiple_values_require_subject_alignment")


def _row_subject(row_headers: list[str]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """最内层行头逐项读构件：每项须以构件名开头且余下部分不再含构件名，否则保留原文、不猜类别。"""

    if not row_headers:
        return (
            subject("structural_member"),
            [{"field": "subject.scope", "reason": "member_not_explicit_in_source"}],
        )
    header = row_headers[-1].strip()
    items = [item.strip() for item in _ROW_ITEM_SPLIT_RE.split(header) if item.strip()]
    terms: list[tuple[str, str]] = []
    partial = False
    for item in items:
        term = next((pair for pair in _SUBJECT_TERMS if item.startswith(pair[0])), None)
        rest = item[len(term[0]) :] if term else ""
        if term is None or any(raw in rest for raw, _kind in _SUBJECT_TERMS):
            return (
                subject("structural_member", raw=header),
                [{"field": "subject.object_class", "reason": "row_header_member_not_recognised"}],
            )
        terms.append(term)
        partial = partial or "等" in rest
    unresolved = (
        [{"field": "subject.scope", "reason": "row_header_lists_more_members"}] if partial else []
    )
    return _subject_for_terms(terms), unresolved


def _row_environment(row_labels: Any) -> str | None:
    if not isinstance(row_labels, (list, tuple)):
        return None
    grades = {
        _normalise_environment_grade(str(pair[1]))
        for pair in row_labels
        if isinstance(pair, (list, tuple)) and len(pair) == 2
        and "环境" in _compact(str(pair[0])) and str(pair[1]).strip()
    }
    return grades.pop() if len(grades) == 1 else None


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _subject_from_context(
    context: str,
    *,
    fallback: str = "concrete",
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    terms = [(raw, kind) for raw, kind in _SUBJECT_TERMS if raw in context]
    if re.search(r"基础顶(?:面)?|基础底(?:面)?", context):
        terms = [pair for pair in terms if pair[0] != "基础"]
    if terms:
        return _subject_for_terms(terms), []
    return (
        subject(fallback),
        [{"field": "subject.scope", "reason": "member_not_explicit_in_source"}],
    )


def _subject_for_terms(terms: list[tuple[str, str]]) -> dict[str, Any]:
    unique: list[tuple[str, str]] = []
    for pair in terms:
        # “地下室外墙”已命中时不再重复输出内部的“墙”。
        if any(pair[0] != other[0] and pair[0] in other[0] for other in terms):
            continue
        if pair not in unique:
            unique.append(pair)
    if len(unique) == 1:
        raw, kind = unique[0]
        return subject(kind, raw=raw)
    grouped = subject("member_group", raw="、".join(raw for raw, _kind in unique))
    grouped["members"] = [
        {"object_class": kind, "raw": raw} for raw, kind in unique
    ]
    return grouped


def _subject_type(raw: str) -> str:
    for term, kind in _SUBJECT_TERMS:
        if raw == term:
            return kind
    return "structural_member"


def _has_concrete_context(clause: str, text: str) -> bool:
    return bool(
        re.search(r"混凝土|砼|强度等级", clause)
        or any(raw in clause for raw, _kind in _SUBJECT_TERMS)
        or (len(_CONCRETE_STRENGTH_RE.findall(text)) == 1 and re.search(r"混凝土|砼", text))
    )


def _normalise_environment_grade(raw: str) -> str:
    clean = raw.replace(" ", "").removesuffix("类").lower()
    table = {"一": "I", "二": "II", "三": "III", "四": "IV", "五": "V", "六": "VI"}
    romans = {"Ⅰ": "I", "Ⅱ": "II", "Ⅲ": "III", "Ⅳ": "IV", "Ⅴ": "V"}
    for source, target in {**table, **romans}.items():
        if clean.startswith(source):
            return target + clean[len(source) :]
    return clean.upper()


def _clause_at(text: str, start: int, end: int) -> str:
    delimiters = ("。", "；", ";", "\n", "\r", "|", "，", ",")
    left = max(text.rfind(token, 0, start) for token in delimiters)
    rights = [position for token in delimiters if (position := text.find(token, end)) >= 0]
    right = min(rights) if rights else len(text)
    return text[left + 1 : right].strip()


def _section_at(text: str, start: int, end: int) -> str:
    delimiters = ("。", "；", ";", "\n", "\r", "|")
    left = max(text.rfind(token, 0, start) for token in delimiters)
    rights = [position for token in delimiters if (position := text.find(token, end)) >= 0]
    right = min(rights) if rights else len(text)
    return text[left + 1 : right].strip()


def _grade_context(text: str, match: re.Match[str], regex: re.Pattern[str]) -> str:
    """多等级同句时按等级间边界取局部对象；单等级保留并列对象组。"""

    delimiters = ("。", "；", ";", "\n", "\r", "|", "，", ",")
    section_left = max(text.rfind(token, 0, match.start()) for token in delimiters) + 1
    right_positions = [
        position
        for token in delimiters
        if (position := text.find(token, match.end())) >= 0
    ]
    section_right = min(right_positions) if right_positions else len(text)
    grade_matches = list(regex.finditer(text, section_left, section_right))
    if len(grade_matches) <= 1:
        return text[section_left:section_right].strip()
    index = next(
        index
        for index, item in enumerate(grade_matches)
        if item.start() == match.start() and item.end() == match.end()
    )
    local_left = section_left if index == 0 else grade_matches[index - 1].end()
    return text[local_left : match.end()].strip(" 、和及")


def _confidence(
    record: Mapping[str, Any],
    unresolved: list[dict[str, str]],
    *,
    base: float,
) -> float:
    score = base
    if unresolved:
        score -= 0.12
    if not record_source_refs(record):
        score -= 0.04
    return score


def _overlaps(first: tuple[int, int], second: tuple[int, int]) -> bool:
    return first[0] < second[1] and second[0] < first[1]
