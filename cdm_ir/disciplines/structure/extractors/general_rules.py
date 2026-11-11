"""Structure general-note and rule-table extractor.

The extractor is intentionally deterministic and drawing-value agnostic.  It
recognises the *families* needed by structural review (material/strength,
impermeability, cover, reinforcement connection, anchorage, lap, splice
percentage and seismic requirements) but every emitted value and qualifier is
copied from the supplied drawing text.  Ambiguous multi-value clauses stay
unresolved instead of being aligned to members by proximity.

Input may be a sequence of note/text records or a table mapping with ``cells``.
Every candidate uses the common structure extraction contract and retains the
raw clause, source refs, drawing address, bbox and a character span locator.

Records of notes-page table cells (``table_context``, from ``note_layout``) are
left to the specialist table passes: a cell read without its headers is not a
rule. With ``general_notes``, a clause of a numbered drawing note (a record
whose ``note_paragraph`` has an ``item``) no family recognises is kept as a
``note.general`` rule with no value, so the note stays addressable for review.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .contracts import (
    make_candidate,
    make_coverage,
    make_source,
    make_subject,
)
from .scope_binding import parse_structural_scope


EXTRACTOR_ID = "structure_general_rules"
MANIFEST = {
    "id": EXTRACTOR_ID,
    "title": "结构总说明与规则表提取器",
    "discipline": "structure",
    "grammar_layer": "discipline_notation",
    "depends_on": ("documents", "table_extractor"),
    "consumes": ("documents", "table_extractor"),
    "emits": "rule",
    "emits_artifact": "structure_general_rules",
    "code_paths": (
        "cdm_ir/disciplines/structure/extractors/general_rules.py",
    ),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "available",
    "entry": "extract_general_rules",
}

PROPERTY_FAMILIES = (
    "material.concrete_type",
    "material.concrete_strength_grade",
    "material.concrete_impermeability_grade",
    "material.reinforcement_grade",
    "material.structural_steel_grade",
    "durability.concrete_cover_thickness",
    "reinforcement.connection_method",
    "reinforcement.anchorage_length",
    "reinforcement.lap_length",
    "reinforcement.splice_percentage",
    "seismic.grade",
    "seismic.detailing",
)
GENERAL_NOTE_PROPERTY = "note.general"
GENERAL_NOTE_MIN_CHARS = 4
# A face (迎水面, 非迎水面, 迎土面, 内侧, ...) narrows a value to one side of the member; the structured scope
# has no field for it, so such a value is left for review rather than read as the whole member's.
FACE_QUALIFIER_RE = re.compile(r"迎水面|迎土面|背水面|背土面|内侧|外侧")
FACE_QUALIFIER_REASON = "scope.position:face_qualifier_not_structured"

_CONCRETE_GRADE_RE = re.compile(r"(?<![A-Za-z0-9])C\s*\d{2,3}(?![A-Za-z0-9])", re.IGNORECASE)
_IMPERMEABILITY_GRADE_RE = re.compile(r"(?<![A-Za-z0-9])P\s*\d{1,2}(?![A-Za-z0-9])", re.IGNORECASE)
_REBAR_GRADE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:HPB|HRB|RRB)\s*\d{3}(?:E)?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_STRUCTURAL_STEEL_RE = re.compile(r"(?<![A-Za-z0-9])Q\s*\d{3}[A-Za-z]?(?![A-Za-z0-9])", re.IGNORECASE)
_CONCRETE_TYPE_RE = re.compile(
    r"防水混凝土|微膨胀混凝土|补偿收缩混凝土|无收缩(?:细石)?混凝土|"
    r"素混凝土|轻骨料混凝土|自密实混凝土"
)
_MEASUREMENT_RE = re.compile(r"(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>mm|毫米|cm|厘米|m|米)", re.IGNORECASE)
_PERCENT_RE = re.compile(r"(?P<number>\d+(?:\.\d+)?)\s*[%％]")
_LENGTH_CODE_RE = re.compile(
    r"(?<![A-Za-z])(?:LabE|Lab|LaE|La|LleE|Lle|LlE|Ll)\s*"
    r"(?:[=＝≥≤>＜]|不小于|不大于)?\s*\d+(?:\.\d+)?\s*d?",
    re.IGNORECASE,
)
_D_MULTIPLE_RE = re.compile(r"(?<![A-Za-z0-9])\d+(?:\.\d+)?\s*d(?![A-Za-z])", re.IGNORECASE)
_CONNECTION_METHOD_RE = re.compile(
    r"直螺纹(?:机械)?连接|机械连接|套筒(?:挤压)?连接|电渣压力焊|"
    r"闪光对焊|等强对接焊|气压焊|绑扎搭接|焊接"
)
_SEISMIC_GRADE_RE = re.compile(
    r"抗震(?:等级|构造措施等级)?\s*(?:为|按|采用)?\s*"
    r"(?P<grade>[一二三四1-4](?:级)?)"
)
_DETAILING_VALUE_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:°|度|d|mm|毫米|cm|厘米|m|米)"
)

_PROPERTY_KEYWORDS: dict[str, re.Pattern[str]] = {
    "material.concrete_type": re.compile(r"混凝土"),
    "material.concrete_strength_grade": re.compile(r"混凝土.*强度|强度等级.*混凝土"),
    "material.concrete_impermeability_grade": re.compile(r"抗渗|防水混凝土"),
    "material.reinforcement_grade": re.compile(r"钢筋|纵筋|箍筋|钢筋级别|钢筋牌号"),
    "material.structural_steel_grade": re.compile(r"钢材|型钢|钢板"),
    "durability.concrete_cover_thickness": re.compile(r"保护层"),
    "reinforcement.connection_method": re.compile(r"钢筋|纵筋|接头|连接|搭接|焊"),
    "reinforcement.anchorage_length": re.compile(r"锚固|LabE|Lab|LaE|La", re.IGNORECASE),
    "reinforcement.lap_length": re.compile(r"搭接长度|搭接接头|LleE|Lle|LlE|Ll", re.IGNORECASE),
    "reinforcement.splice_percentage": re.compile(r"接头百分率|接头率|同一连接区段|搭接接头"),
    "seismic.grade": re.compile(r"抗震.*(?:等级|级)"),
    "seismic.detailing": re.compile(r"抗震.*(?:构造|箍筋|弯钩|加密|节点)|(?:箍筋|弯钩|加密|节点).*抗震"),
}

_SUBJECT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("basement_wall", re.compile(r"地下室外墙")),
    ("column", re.compile(r"框架柱|构造柱|暗柱|柱")),
    ("beam", re.compile(r"框架梁|连梁|基础梁|梁")),
    ("slab", re.compile(r"楼板|屋面板|底板|顶板|板")),
    ("wall", re.compile(r"剪力墙|挡土墙|墙")),
    ("foundation", re.compile(r"筏板基础|独立基础|联合基础|条形基础|基础")),
    ("stair", re.compile(r"楼梯|梯板|梯梁|平台板")),
    ("pile_cap", re.compile(r"承台")),
    ("pile", re.compile(r"桩")),
)

_CLAUSE_RE = re.compile(r"[^。；;\n\r]+[。；;]?", re.MULTILINE)
_EXCEPTION_RE = re.compile(
    r"(?:除|但)(?:图中|设计|本条|另有)?[^，。；;]{0,40}?(?:注明|规定)?(?:者)?(?:除外|外)"
)
_WHEN_RE = re.compile(r"(?:当|若|如)[^，。；;]{1,80}?(?:时|则)")
_DIAMETER_CONDITION_RE = re.compile(
    r"(?:钢筋|纵筋|接头)?\s*(?:直径|d)\s*"
    r"(?:≥|≤|>|<|大于|小于|不小于|不大于)\s*\d+(?:\.\d+)?\s*(?:mm|毫米)?",
    re.IGNORECASE,
)
_ONLY_RE = re.compile(r"仅(?:适用|用于|采用)|只(?:适用|用于|采用)|限用于")
_MIN_RE = re.compile(r"不(?:得|应)?低于|不小于|不得小于|≥|≧")
_MAX_RE = re.compile(r"不(?:得|应)?高于|不大于|不得大于|≤|≦")
_PROHIBIT_RE = re.compile(r"严禁|禁止|不得采用|不应采用|不得使用")
_REQUIRED_RE = re.compile(r"必须|均应|应当|应采用|均采用|均为|须")
_RECOMMENDED_RE = re.compile(r"宜|建议")
_PERMITTED_RE = re.compile(r"可采用|允许|可使用|可以")
_PREFERRED_RE = re.compile(r"优先")
_REFERENCE_RE = re.compile(r"参见|按.+(?:执行|选用|采用)|详见")
_ITEM_PREFIX_RE = re.compile(
    r"\s*(?:注\s*[:：]\s*)?(?:\d{1,2}\s*[.．、)）]|[(（]\s*\d{1,2}\s*[)）]|[a-hA-H]\s*[.．、])\s*"
)
_NOTE_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")


def extract_general_rules(
    observations: Sequence[Mapping[str, Any]] | Mapping[str, Any],
    *,
    project_zone_catalog: Sequence[Any] = (),
    general_notes: bool = False,
) -> dict[str, Any]:
    """Extract evidence-grounded general rules from notes and rule tables."""

    indexed = list(_indexed_source_records(observations))
    sources = [record for _index, record in indexed]
    candidates: list[dict[str, Any]] = []
    for source_index, record in indexed:
        if isinstance(record.get("table_context"), Mapping):
            continue
        text = _record_text(record)
        if not text:
            continue
        numbered = general_notes and _numbered_note(record)
        for clause_match in _CLAUSE_RE.finditer(text):
            raw = clause_match.group(0).strip()
            if not raw:
                continue
            char_span = (clause_match.start(), clause_match.end())
            rules = _rules_from_clause(
                raw,
                record,
                source_index=source_index,
                char_span=char_span,
                project_zone_catalog=project_zone_catalog,
            )
            if not rules and numbered and _note_body_size(raw) >= GENERAL_NOTE_MIN_CHARS:
                rules = [
                    _general_note(
                        raw,
                        record,
                        source_index=source_index,
                        char_span=char_span,
                        project_zone_catalog=project_zone_catalog,
                    )
                ]
            candidates.extend(rules)

    candidates = _deduplicate_candidates(candidates)
    unresolved = [
        {"candidate_id": item["candidate_id"], "reasons": list(item["unresolved"])}
        for item in candidates
        if item["unresolved"]
    ]
    source_refs = _unique(
        ref for item in candidates for ref in item["source"].get("source_refs") or ()
    )
    status = (
        "not_applicable"
        if sources and not candidates
        else ("unparsed" if not sources else ("partial" if unresolved else "complete"))
    )
    coverage = make_coverage(
        EXTRACTOR_ID,
        status=status,
        object_classes=_unique(item["subject"]["object_class"] for item in candidates),
        parameter_families=(*PROPERTY_FAMILIES, GENERAL_NOTE_PROPERTY) if general_notes else PROPERTY_FAMILIES,
        candidate_count=len(candidates),
        unresolved_count=len(unresolved),
        evidence_refs=source_refs,
        notes=("no_supported_rule_clause" if sources and not candidates else "",),
    )
    return {
        "schema_version": "structure-general-rules/1.0.0",
        "extractor_id": EXTRACTOR_ID,
        "status": status,
        "source_count": len(sources),
        "rule_count": len(candidates),
        "unresolved_count": len(unresolved),
        "rules": candidates,
        "unresolved": unresolved,
        "coverage": coverage,
    }


def collect_general_rules(
    observations: Sequence[Mapping[str, Any]] | Mapping[str, Any], **kwargs: Any
) -> dict[str, Any]:
    """Compatibility alias for callers that use the collector vocabulary."""

    return extract_general_rules(observations, **kwargs)


def _rules_from_clause(
    clause: str,
    source_record: Mapping[str, Any],
    *,
    source_index: int,
    char_span: tuple[int, int],
    project_zone_catalog: Sequence[Any],
) -> list[dict[str, Any]]:
    findings = _property_findings(clause)
    if not findings:
        return []

    member_kinds = _subject_kinds(clause)
    scope = parse_structural_scope(
        clause,
        member_kinds=member_kinds,
        project_zone_catalog=project_zone_catalog,
    )
    subject = _subject(clause, member_kinds)
    conditions = _conditions(clause)
    modality = _modality(clause)
    base_source = _source(
        source_record,
        source_index=source_index,
        char_span=char_span,
    )
    joined = _joined_record(source_record)
    rules: list[dict[str, Any]] = []
    for property_name, values, unit, unresolved in findings:
        reasons = list(unresolved)
        operator = _operator(clause, values, property_name=property_name)
        if joined and values and not _local_reading_agrees(
            clause, values, property_name=property_name, member_kinds=member_kinds, subject=subject, operator=operator,
        ):
            reasons.append("joined_clause_association_uncertain")
        if values and _face_qualified(clause, values):
            reasons.append(FACE_QUALIFIER_REASON)
        if not base_source["source_refs"] and not base_source.get("handle"):
            reasons.append("missing_source_reference")
        if len(values) > 1 and len(member_kinds) > 1:
            reasons.append("multiple_values_require_subject_alignment")
        elif (
            len(values) > 1
            and operator != "in"
            and property_name != "seismic.detailing"
        ):
            reasons.append("multiple_values_require_scope_alignment")
        value: Any
        if not values:
            value = None
        elif len(values) == 1:
            value = values[0]
        else:
            value = values
        confidence = _confidence(property_name, values, reasons)
        rules.append(
            make_candidate(
                EXTRACTOR_ID,
                record_kind="rule",
                subject=subject,
                property_name=property_name,
                value=value,
                raw_text=clause,
                source=base_source,
                operator=operator,
                unit=unit,
                scope=scope,
                conditions=conditions,
                modality=modality,
                confidence=confidence,
                unresolved=reasons,
            )
        )
    return rules


def _general_note(
    clause: str,
    source_record: Mapping[str, Any],
    *,
    source_index: int,
    char_span: tuple[int, int],
    project_zone_catalog: Sequence[Any],
) -> dict[str, Any]:
    member_kinds = _subject_kinds(clause)
    source = _source(source_record, source_index=source_index, char_span=char_span)
    reasons = ["note_property_not_recognised"]
    if not source["source_refs"] and not source.get("handle"):
        reasons.append("missing_source_reference")
    return make_candidate(
        EXTRACTOR_ID,
        record_kind="rule",
        subject=_subject(clause, member_kinds),
        property_name=GENERAL_NOTE_PROPERTY,
        value=None,
        raw_text=clause,
        source=source,
        scope=parse_structural_scope(
            clause,
            member_kinds=member_kinds,
            project_zone_catalog=project_zone_catalog,
        ),
        conditions=_conditions(clause),
        modality=_modality(clause),
        confidence=0.9,
        unresolved=reasons,
    )


def _joined_record(record: Mapping[str, Any]) -> bool:
    """A sentence ``note_layout`` read over several drawn texts."""

    handles = record.get("handles")
    return (
        record.get("source_kind") in {"joined_annotation", "table_footer"}
        and isinstance(handles, (list, tuple)) and len(handles) > 1
    )


def _local_reading_agrees(
    clause: str,
    values: Sequence[Any],
    *,
    property_name: str,
    member_kinds: Sequence[str],
    subject: Mapping[str, Any],
    operator: str,
) -> bool:
    """The members, subject and operator read from the comma-delimited part holding ``values`` are the ones the
    whole clause gives: in a sentence joined over lines, a cue elsewhere in the sentence (a 平板 vibrator, a
    不得大于 on aggregate size) must not become the value's subject or operator."""

    span = _values_part(clause, values)
    if span is None:
        return False
    part = clause[span[0] : span[1]]
    kinds = _subject_kinds(part)
    return (
        set(kinds) == set(member_kinds)
        and _subject(part, kinds) == dict(subject)
        and _operator(part, values, property_name=property_name) == operator
    )


def _values_part(clause: str, values: Sequence[Any]) -> tuple[int, int] | None:
    """The comma-delimited part of ``clause`` holding ``values`` (``comma_part_bounds``)."""

    folded = clause.casefold()
    starts: list[int] = []
    ends: list[int] = []
    for item in values:
        raw = str(item.get("raw") or "") if isinstance(item, Mapping) else str(item)
        start = folded.find(raw.casefold()) if raw else -1
        if start < 0:
            return None
        starts.append(start)
        ends.append(start + len(raw))
    return comma_part_bounds(clause, min(starts), max(ends))


def comma_part_bounds(clause: str, start: int, end: int) -> tuple[int, int]:
    """The comma-delimited part of ``clause`` holding ``clause[start:end]``, with the bare member names listed
    just before it ("顶板,梁混凝土抗渗等级P6"). Commas inside brackets or a ``<<…>>`` title do not delimit; a
    lone ``<`` or ``>`` is a comparison ("板厚h<150mm时"), not a bracket."""

    cuts = _top_level_commas(clause)
    left = max((cut for cut in cuts if cut < start), default=-1) + 1
    right = min((cut for cut in cuts if cut >= end), default=len(clause))
    while left > 0:
        before = max((cut for cut in cuts if cut < left - 1), default=-1) + 1
        if not _only_member_names(clause[before : left - 1]):
            break
        left = before
    return left, right


def _top_level_commas(clause: str) -> list[int]:
    cuts: list[int] = []
    depth = 0
    index = 0
    while index < len(clause):
        pair = clause[index : index + 2]
        if pair in ("<<", ">>"):
            depth = depth + 1 if pair == "<<" else max(0, depth - 1)
            index += 2
            continue
        char = clause[index]
        if char in "(（《":
            depth += 1
        elif char in ")）》":
            depth = max(0, depth - 1)
        elif char in ",，" and depth == 0:
            cuts.append(index)
        index += 1
    return cuts


def _face_qualified(clause: str, values: Sequence[Any]) -> bool:
    span = _values_part(clause, values)
    part = clause if span is None else clause[span[0] : span[1]]
    return bool(FACE_QUALIFIER_RE.search(part))


def _only_member_names(text: str) -> bool:
    rest = _ITEM_PREFIX_RE.sub("", text, count=1)
    for _kind, pattern in _SUBJECT_PATTERNS:
        rest = pattern.sub("", rest)
    return bool(text.strip()) and not re.sub(r"[\s、及和与]", "", rest)


def _numbered_note(record: Mapping[str, Any]) -> bool:
    paragraph = record.get("note_paragraph")
    return isinstance(paragraph, Mapping) and bool(paragraph.get("item"))


def _note_body_size(clause: str) -> int:
    body = _ITEM_PREFIX_RE.sub("", clause, count=1)
    return len(_NOTE_CHAR_RE.findall(body))


def _property_findings(
    clause: str,
) -> list[tuple[str, list[Any], str | None, list[str]]]:
    findings: list[tuple[str, list[Any], str | None, list[str]]] = []

    concrete_grades = _grade_values(_CONCRETE_GRADE_RE, clause)
    if (
        _PROPERTY_KEYWORDS["material.concrete_strength_grade"].search(clause)
        or (concrete_grades and "混凝土" in clause)
    ):
        findings.append(
            _finding("material.concrete_strength_grade", concrete_grades, None)
        )

    impermeability = _grade_values(_IMPERMEABILITY_GRADE_RE, clause)
    if _PROPERTY_KEYWORDS["material.concrete_impermeability_grade"].search(clause):
        # A waterproof-concrete statement without a P grade is still a useful
        # unresolved rule; it must not silently become P6/P8 from prior data.
        findings.append(
            _finding("material.concrete_impermeability_grade", impermeability, None)
        )

    if _PROPERTY_KEYWORDS["material.reinforcement_grade"].search(clause):
        grades = _grade_values(_REBAR_GRADE_RE, clause)
        if grades or re.search(r"钢筋(?:级别|牌号)|带E钢筋", clause):
            findings.append(_finding("material.reinforcement_grade", grades, None))

    if _PROPERTY_KEYWORDS["material.structural_steel_grade"].search(clause):
        values = _grade_values(_STRUCTURAL_STEEL_RE, clause)
        findings.append(_finding("material.structural_steel_grade", values, None))

    concrete_types = [match.group(0) for match in _CONCRETE_TYPE_RE.finditer(clause)]
    if concrete_types:
        findings.append(_finding("material.concrete_type", _unique(concrete_types), None))

    if _PROPERTY_KEYWORDS["durability.concrete_cover_thickness"].search(clause):
        values = _measurements_near_keyword(clause, "保护层")
        findings.append(_finding("durability.concrete_cover_thickness", values, _common_unit(values)))

    if _PROPERTY_KEYWORDS["reinforcement.connection_method"].search(clause):
        methods = _unique(match.group(0) for match in _CONNECTION_METHOD_RE.finditer(clause))
        if methods or re.search(r"(?:连接方式|接头形式)", clause):
            findings.append(_finding("reinforcement.connection_method", methods, None))

    if _PROPERTY_KEYWORDS["reinforcement.anchorage_length"].search(clause):
        values = _length_values(clause, keyword="锚固")
        findings.append(_finding("reinforcement.anchorage_length", values, _common_unit(values)))

    if _PROPERTY_KEYWORDS["reinforcement.lap_length"].search(clause):
        values = _length_values(clause, keyword="搭接")
        findings.append(_finding("reinforcement.lap_length", values, _common_unit(values)))

    if _PROPERTY_KEYWORDS["reinforcement.splice_percentage"].search(clause):
        values = [
            {"raw": match.group(0), "normalized": float(match.group("number")), "unit": "%"}
            for match in _PERCENT_RE.finditer(clause)
        ]
        findings.append(_finding("reinforcement.splice_percentage", values, "%"))

    seismic = _SEISMIC_GRADE_RE.search(clause)
    if _PROPERTY_KEYWORDS["seismic.grade"].search(clause):
        values = [seismic.group("grade")] if seismic else []
        findings.append(_finding("seismic.grade", values, None))

    if _PROPERTY_KEYWORDS["seismic.detailing"].search(clause):
        values = [
            {"raw": match.group(0), "normalized": match.group(0), "unit": _unit_in(match.group(0))}
            for match in _DETAILING_VALUE_RE.finditer(clause)
        ]
        # A qualitative seismic detailing rule (e.g. hooks shall comply with
        # a cited detail) remains a rule with an explicit unresolved value.
        findings.append(_finding("seismic.detailing", values, _common_unit(values)))

    return _deduplicate_findings(findings)


def _finding(
    property_name: str, values: Sequence[Any], unit: str | None
) -> tuple[str, list[Any], str | None, list[str]]:
    items = list(values)
    unresolved = [] if items else ["explicit_value_not_found_in_source_clause"]
    return property_name, items, unit, unresolved


def _grade_values(pattern: re.Pattern[str], text: str) -> list[str]:
    return _unique(re.sub(r"\s+", "", match.group(0)).upper() for match in pattern.finditer(text))


def _measurements_near_keyword(text: str, keyword: str) -> list[dict[str, Any]]:
    keyword_positions = [match.span() for match in re.finditer(re.escape(keyword), text)]
    values: list[dict[str, Any]] = []
    for match in _MEASUREMENT_RE.finditer(text):
        if keyword_positions and min(
            _span_distance(match.span(), span) for span in keyword_positions
        ) > 80:
            continue
        unit = _normalise_unit(match.group("unit"))
        values.append(
            {
                "raw": match.group(0),
                "normalized": float(match.group("number")),
                "unit": unit,
            }
        )
    return _deduplicate_values(values)


def _length_values(text: str, *, keyword: str) -> list[Any]:
    matches: list[tuple[int, int, str]] = []
    occupied: list[tuple[int, int]] = []
    for pattern in (_LENGTH_CODE_RE, _D_MULTIPLE_RE, _MEASUREMENT_RE):
        for match in pattern.finditer(text):
            window = text[max(0, match.start() - 45) : min(len(text), match.end() + 20)]
            if keyword not in window:
                continue
            if _inside_any(match.span(), occupied):
                continue
            matches.append((match.start(), match.end(), match.group(0)))
            occupied.append(match.span())
    result: list[Any] = []
    for _start, _end, raw in sorted(matches):
        unit = _unit_in(raw)
        number_match = re.search(r"\d+(?:\.\d+)?", raw)
        result.append(
            {
                "raw": raw,
                "normalized": float(number_match.group(0)) if number_match else raw,
                "unit": unit,
            }
        )
    return _deduplicate_values(result)


def _conditions(text: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    occupied: list[tuple[int, int, str]] = []
    for kind, pattern in (
        ("condition", _WHEN_RE),
        ("condition", _DIAMETER_CONDITION_RE),
        ("exception", _EXCEPTION_RE),
    ):
        for match in pattern.finditer(text):
            raw = match.group(0)
            if any(
                kind == existing_kind
                and match.start() >= start
                and match.end() <= end
                for start, end, existing_kind in occupied
            ):
                continue
            occupied.append((match.start(), match.end(), kind))
            items.append({"kind": kind, "raw": raw})
    return items


def _operator(
    text: str, values: Sequence[Any], *, property_name: str
) -> str:
    if property_name in {
        "material.concrete_type",
        "reinforcement.connection_method",
    }:
        if _ONLY_RE.search(text):
            return "only"
        if _PROHIBIT_RE.search(text):
            return "prohibited"
        if len(values) > 1 and re.search(r"或|、|以及|及", text):
            return "in"
        return "eq"
    if _ONLY_RE.search(text):
        return "only"
    if _MIN_RE.search(text):
        return "min"
    if _MAX_RE.search(text):
        return "max"
    if _PROHIBIT_RE.search(text):
        return "prohibited"
    if _REFERENCE_RE.search(text) and not values:
        return "reference"
    if len(values) > 1 and re.search(r"或|、|以及|及", text):
        return "in"
    if not values and _REQUIRED_RE.search(text):
        return "required"
    return "eq"


def _modality(text: str) -> str:
    if _MIN_RE.search(text) or _MAX_RE.search(text):
        return "required"
    if _PROHIBIT_RE.search(text):
        return "prohibited"
    if _PREFERRED_RE.search(text):
        return "preferred"
    if _RECOMMENDED_RE.search(text):
        return "recommended"
    if _PERMITTED_RE.search(text):
        return "permitted"
    if _REQUIRED_RE.search(text) or _ONLY_RE.search(text):
        return "required"
    if _REFERENCE_RE.search(text):
        return "referenced"
    return "observed"


def _subject(text: str, kinds: Sequence[str]) -> dict[str, Any]:
    part = next(
        (
            token
            for token in ("纵筋", "箍筋", "受力钢筋", "分布筋", "构造钢筋", "接头")
            if token in text
        ),
        None,
    )
    if len(kinds) == 1:
        return make_subject(kinds[0], part=part)
    if kinds:
        return make_subject("structural_members", part=part)
    if "钢筋" in text or any(token in text for token in ("纵筋", "箍筋", "接头")):
        return make_subject("reinforcement", part=part)
    if "混凝土" in text:
        return make_subject("concrete")
    return make_subject("structural_rule")


def _subject_kinds(text: str) -> list[str]:
    kinds: list[str] = []
    occupied: list[tuple[int, int]] = []
    for kind, pattern in _SUBJECT_PATTERNS:
        matches = list(pattern.finditer(text))
        if kind in {"foundation", "slab"}:
            matches = [
                match
                for match in matches
                if not _member_match_is_datum(text, match.span())
            ]
        if kind == "wall":
            matches = [match for match in matches if not _inside_any(match.span(), occupied)]
        if matches:
            kinds.append(kind)
            if kind in {"basement_wall", "foundation"}:
                occupied.extend(match.span() for match in matches)
    return _unique(kinds)


def _source(
    record: Mapping[str, Any], *, source_index: int, char_span: tuple[int, int]
) -> dict[str, Any]:
    existing = record.get("source")
    if isinstance(existing, Mapping):
        result = dict(existing)
        locator = dict(result.get("locator") or {})
        locator["char_span"] = list(char_span)
        locator.setdefault("source_index", source_index)
        result["locator"] = locator
        return result

    context = _document_context(record)
    refs: list[str] = []
    for key in ("source_refs", "evidence_refs"):
        value = record.get(key)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            refs.extend(str(item) for item in value if str(item or "").strip())
    for key in (
        "source_record_id",
        "observation_id",
        "annotation_id",
        "cell_ref",
        "occurrence_id",
    ):
        value = record.get(key)
        if value not in (None, ""):
            refs.append(str(value))
    locator = {key: value for key, value in context.items() if value not in (None, "")}
    locator.update({"char_span": list(char_span), "source_index": source_index})
    return make_source(
        drawing_id=context.get("drawing_id") or context.get("drawing_ref"),
        drawing_number=context.get("drawing_number") or record.get("drawing_number"),
        drawing_title=context.get("drawing_title") or record.get("drawing_title"),
        section=context.get("section") or record.get("section"),
        source_refs=_unique(refs),
        bbox=record.get("bbox") if _valid_bbox(record.get("bbox")) else None,
        handle=record.get("handle"),
        locator=locator,
    )


def _indexed_source_records(
    value: Sequence[Mapping[str, Any]] | Mapping[str, Any],
) -> Iterable[tuple[int, Mapping[str, Any]]]:
    """Source records with their ``source_index``: their position in the flattened input, or, for a top-level
    record stamped with an integer ``source_index`` (its position before ``note_layout`` joined or dropped
    records), the position it had then: the stamp plus the rows every stamped table before it added."""

    if isinstance(value, Mapping):
        yield from enumerate(_iter_source_records(value))
        return
    position = 0
    added = 0
    for item in value:
        if not isinstance(item, Mapping):
            continue
        rows = list(_iter_source_records(item))
        stamp = item.get("source_index")
        stamped = isinstance(stamp, int) and not isinstance(stamp, bool)
        for offset, row in enumerate(rows):
            yield (stamp + added + offset if stamped else position), row
            position += 1
        if stamped:
            added += len(rows) - 1


def _iter_source_records(
    value: Sequence[Mapping[str, Any]] | Mapping[str, Any],
) -> Iterable[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        cells = value.get("cells")
        if isinstance(cells, Sequence) and not isinstance(cells, (str, bytes)):
            yield from _table_row_records(value, cells)
            return
        if _record_text(value):
            yield value
            return
        for key in ("tables", "rows", "items", "records", "notes"):
            nested = value.get(key)
            if isinstance(nested, Sequence) and not isinstance(nested, (str, bytes)):
                for item in nested:
                    if isinstance(item, Mapping):
                        yield from _iter_source_records(item)
        return
    for item in value:
        if isinstance(item, Mapping):
            yield from _iter_source_records(item)


def _table_row_records(
    table: Mapping[str, Any], cells: Sequence[Any]
) -> Iterable[Mapping[str, Any]]:
    by_row: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    for item in cells:
        if not isinstance(item, Mapping):
            continue
        try:
            row = int(item.get("row"))
        except (TypeError, ValueError):
            continue
        by_row[row].append(item)
    table_context = _document_context(table)
    table_ref = table.get("table_id") or table.get("table_ref")
    header_row = _rule_table_header_row(by_row)
    header_by_col = {
        _sort_number(item.get("col"))[0]: _record_text(item)
        for item in (by_row.get(header_row) or ())
        if _record_text(item)
    } if header_row is not None else {}
    header_refs = _cell_refs(by_row.get(header_row) or ())
    for row, row_cells in sorted(by_row.items()):
        if row == header_row:
            continue
        ordered = sorted(row_cells, key=lambda item: _sort_number(item.get("col")))
        texts = [_record_text(item) for item in ordered]
        paired: list[str] = []
        for item, text in zip(ordered, texts):
            if not text:
                continue
            header = header_by_col.get(_sort_number(item.get("col"))[0], "")
            paired.append(f"{header}:{text}" if header else text)
        raw = " | ".join(paired)
        title = str(table.get("title") or "").strip()
        if title and not any(keyword in raw for keyword in ("强度", "抗渗", "保护层", "连接", "锚固", "搭接", "抗震")):
            raw = f"{title} | {raw}"
        if not raw:
            continue
        refs = [*header_refs, *_cell_refs(ordered)]
        context = dict(table_context)
        if table_ref not in (None, ""):
            context["table_ref"] = table_ref
        context["row_ref"] = f"{table_ref or 'table'}:row:{row}"
        yield {
            "raw_text": raw,
            "bbox": _bbox_union(
                item.get("bbox") for item in ordered if _valid_bbox(item.get("bbox"))
            ),
            "source_refs": _unique(refs),
            "document_context": context,
        }


def _rule_table_header_row(
    by_row: Mapping[int, Sequence[Mapping[str, Any]]]
) -> int | None:
    header_tokens = (
        "强度等级",
        "抗渗等级",
        "保护层",
        "连接方式",
        "接头形式",
        "锚固",
        "搭接",
        "抗震等级",
    )
    ranked: list[tuple[int, int]] = []
    for row, cells in by_row.items():
        texts = [_record_text(item) for item in cells]
        score = sum(1 for text in texts if any(token in text for token in header_tokens))
        if score:
            ranked.append((-score, row))
    return min(ranked)[1] if ranked else None


def _cell_refs(cells: Sequence[Mapping[str, Any]]) -> list[str]:
    refs: list[str] = []
    for cell in cells:
        for key in ("source_refs", "evidence_refs"):
            value = cell.get(key)
            if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
                refs.extend(str(item) for item in value if str(item or "").strip())
        for key in ("cell_id", "cell_ref", "source_record_id"):
            if cell.get(key) not in (None, ""):
                refs.append(str(cell[key]))
    return _unique(refs)


def _record_text(record: Mapping[str, Any]) -> str:
    for key in ("raw_text", "source_text", "original_text", "text", "content", "value"):
        value = record.get(key)
        if isinstance(value, Mapping):
            value = value.get("content") or value.get("text")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _document_context(record: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key in ("document_context", "context", "locator"):
        value = record.get(key)
        if isinstance(value, Mapping):
            result.update(value)
    for key in (
        "drawing_id",
        "drawing_ref",
        "drawing_number",
        "drawing_title",
        "sheet_ref",
        "section",
        "section_ref",
        "table_ref",
        "row_ref",
        "region_ref",
    ):
        if record.get(key) not in (None, ""):
            result.setdefault(key, record[key])
    return result


def _deduplicate_candidates(values: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in values:
        candidate_id = item["candidate_id"]
        if candidate_id in seen:
            continue
        seen.add(candidate_id)
        result.append(item)
    return result


def _deduplicate_findings(
    values: Sequence[tuple[str, list[Any], str | None, list[str]]]
) -> list[tuple[str, list[Any], str | None, list[str]]]:
    by_property: dict[str, tuple[str, list[Any], str | None, list[str]]] = {}
    for item in values:
        previous = by_property.get(item[0])
        if previous is None or (not previous[1] and item[1]):
            by_property[item[0]] = item
    return list(by_property.values())


def _deduplicate_values(values: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for item in values:
        key = (
            str(item.get("raw") or ""),
            str(item.get("normalized") or ""),
            str(item.get("unit") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _confidence(property_name: str, values: Sequence[Any], unresolved: Sequence[str]) -> float:
    base = 0.98 if property_name.startswith("material.") else 0.94
    if property_name in {"reinforcement.connection_method", "seismic.detailing"}:
        base = 0.9
    if len(values) > 1:
        base -= 0.08
    if unresolved:
        base -= 0.22
    return max(0.35, round(base, 3))


def _common_unit(values: Sequence[Any]) -> str | None:
    units = {
        str(item.get("unit"))
        for item in values
        if isinstance(item, Mapping) and item.get("unit") not in (None, "")
    }
    return next(iter(units)) if len(units) == 1 else None


def _unit_in(raw: str) -> str | None:
    match = re.search(r"mm|毫米|cm|厘米|m|米|d|°|度", raw, re.IGNORECASE)
    return _normalise_unit(match.group(0)) if match else None


def _normalise_unit(raw: str) -> str:
    return {
        "毫米": "mm",
        "厘米": "cm",
        "米": "m",
        "度": "°",
    }.get(raw, raw.lower() if raw.lower() in {"mm", "cm", "m", "d"} else raw)


def _span_distance(left: tuple[int, int], right: tuple[int, int]) -> int:
    if left[1] < right[0]:
        return right[0] - left[1]
    if right[1] < left[0]:
        return left[0] - right[1]
    return 0


def _inside_any(span: tuple[int, int], occupied: Sequence[tuple[int, int]]) -> bool:
    return any(span[0] >= left and span[1] <= right for left, right in occupied)


def _member_match_is_datum(text: str, span: tuple[int, int]) -> bool:
    window = text[max(0, span[0] - 4) : min(len(text), span[1] + 5)]
    return bool(re.search(r"(?:基础|筏板|底板)(?:顶面?|底面?)", window))


def _valid_bbox(value: Any) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and len(value) in {4, 6}
        and all(isinstance(item, (int, float)) for item in value)
    )


def _bbox_union(values: Iterable[Any]) -> list[float] | None:
    boxes = [list(value) for value in values if _valid_bbox(value) and len(value) == 4]
    if not boxes:
        return None
    return [
        min(item[0] for item in boxes),
        min(item[1] for item in boxes),
        max(item[2] for item in boxes),
        max(item[3] for item in boxes),
    ]


def _sort_number(value: Any) -> tuple[int, str]:
    try:
        return int(value), ""
    except (TypeError, ValueError):
        return 10**9, str(value or "")


def _unique(values: Iterable[Any]) -> list[str]:
    return list(
        dict.fromkeys(str(value).strip() for value in values if str(value or "").strip())
    )


__all__ = [
    "EXTRACTOR_ID",
    "GENERAL_NOTE_PROPERTY",
    "MANIFEST",
    "PROPERTY_FAMILIES",
    "collect_general_rules",
    "extract_general_rules",
]
