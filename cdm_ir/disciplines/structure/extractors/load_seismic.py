"""P2 extractor for structural loads, seismic grades, and applicability rules.

This module is deliberately project-neutral.  It recognizes common Chinese
structural notation and publishes source-addressable candidates through the
shared structure extraction contract.  It never promotes a candidate to a
Ground fact and never invents a numeric load when a note delegates the value
to equipment/vendor information.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.disciplines.structure.extractors._p2_common import (
    SourceFragment,
    conditions_from_text,
    iter_local_fragments,
    iter_source_fragments,
    make_p2_candidate,
    modality_from_text,
    normalized_number,
    normalized_unit,
    operator_from_token,
    scope_from_text,
    split_statements,
)
from cdm_ir.disciplines.structure.extractors.contracts import make_coverage


EXTRACTOR_ID = "structure_load_seismic_extractor"

MANIFEST = {
    "id": EXTRACTOR_ID,
    "title": "结构荷载与抗震规则提取器",
    "discipline": "structure",
    "grammar_layer": "discipline_notation",
    "grammar_layers": ("discipline_notation", "document_rule"),
    "depends_on": ("documents",),
    "consumes": ("documents",),
    "emits": "structure_parameter_rule_candidate",
    "emits_artifact": "load_seismic_candidates",
    "code_paths": ("cdm_ir/disciplines/structure/extractors/load_seismic.py",),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "available",
    "entry": "extract_load_seismic_candidates",
}


_LOAD_LABEL = (
    r"不上人屋面活(?:荷)?载|上人屋面活(?:荷)?载|屋面恒(?:荷)?载|屋面活(?:荷)?载|"
    r"楼面恒(?:荷)?载|楼面活(?:荷)?载|设备荷载|施工荷载|检修荷载|"
    r"吊车荷载|起重机荷载|基本雪压|雪荷载|基本风压|风荷载|"
    r"永久荷载|恒荷载|恒载|可变荷载|活荷载|活载"
)
_LOAD_UNIT = r"kN\s*/\s*(?:m(?:²|2)|㎡)|kPa|kN|N\s*/\s*mm(?:²|2)"
_OPERATOR = r"不得超过|不应超过|不大于|不得小于|不应小于|不小于|至少|至多|≤|≥|≦|≧|为|取|按|[:：=]"

LOAD_VALUE_RE = re.compile(
    rf"(?P<label>{_LOAD_LABEL})\s*"
    rf"(?:(?:的)?(?:标准值|设计值|代表值|取值)?\s*(?P<op>{_OPERATOR})?\s*|"
    rf"[；;]\s*(?:标准值|设计值|数值|取值)\s*[:：=]\s*)"
    rf"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>{_LOAD_UNIT})?",
    re.IGNORECASE,
)

COEFFICIENT_RE = re.compile(
    rf"(?P<label>{_LOAD_LABEL})(?:的)?\s*"
    r"(?P<coefficient>分项系数|组合值系数|频遇值系数|准永久值系数)\s*"
    rf"(?P<op>{_OPERATOR})?\s*(?P<value>\d+(?:\.\d+)?)",
    re.IGNORECASE,
)

DELEGATED_LOAD_RE = re.compile(
    r"(?P<label>设备荷载|施工荷载|检修荷载)\s*(?:标准值|设计值|取值)?\s*"
    r"(?P<op>应按|按|根据)\s*(?P<value>[^；;。\n]{2,100})",
)

SEISMIC_INTENSITY_RE = re.compile(
    r"抗震设防烈度\s*(?:为|按|取|[:：=])?\s*"
    r"(?P<value>[六七八九6-9])\s*度"
)
SEISMIC_ACCELERATION_RE = re.compile(
    r"(?:设计)?基本地震加速度(?:值)?\s*(?:为|取|[:：=])?\s*"
    r"(?P<value>\d+(?:\.\d+)?)\s*g\b",
    re.IGNORECASE,
)
SEISMIC_GROUP_RE = re.compile(
    r"设计地震分组\s*(?:为|按|取|[:：=])?\s*(?P<value>第?[一二三四1234]+组)"
)
SEISMIC_CATEGORY_RE = re.compile(
    r"抗震设防类别\s*(?:为|按|取|[:：=])?\s*"
    r"(?P<value>甲类|乙类|丙类|丁类|特殊设防类|重点设防类|标准设防类|适度设防类)"
)
SITE_CATEGORY_RE = re.compile(
    r"(?:建筑)?场地类别\s*(?:为|按|取|[:：=])?\s*"
    r"(?P<value>[ⅠⅡⅢⅣIVX一二三四1-4]+类)"
)
SEISMIC_GRADE_RE = re.compile(
    r"(?P<subject>钢框架|框架柱|框架梁|框架|剪力墙|抗震墙|钢支撑|支撑|柱|梁|墙|结构)?"
    r"(?:的)?\s*(?P<property>抗震构造措施等级|构造措施的抗震等级|抗震等级)\s*"
    r"(?:为|按|取|采用|[:：=])?\s*(?P<value>[特一二三四1234]+级)"
)
SEISMIC_MEASURE_RE = re.compile(
    r"(?P<property>抗震构造措施|抗震构造要求)\s*"
    r"(?P<op>应按|按|采用|提高|降低)\s*"
    r"(?P<value>[^；;。\n]{2,80})"
)

_LOAD_PROPERTY = {
    "不上人屋面活荷载": "roof_live_load",
    "不上人屋面活载": "roof_live_load",
    "上人屋面活荷载": "roof_live_load",
    "上人屋面活载": "roof_live_load",
    "屋面活荷载": "roof_live_load",
    "屋面活载": "roof_live_load",
    "屋面恒载": "roof_dead_load",
    "屋面恒荷载": "roof_dead_load",
    "楼面活荷载": "floor_live_load",
    "楼面活载": "floor_live_load",
    "楼面恒载": "floor_dead_load",
    "楼面恒荷载": "floor_dead_load",
    "设备荷载": "equipment_load",
    "施工荷载": "construction_load",
    "检修荷载": "maintenance_load",
    "吊车荷载": "crane_load",
    "起重机荷载": "crane_load",
    "基本雪压": "basic_snow_pressure",
    "雪荷载": "snow_load",
    "基本风压": "basic_wind_pressure",
    "风荷载": "wind_load",
    "永久荷载": "dead_load",
    "恒荷载": "dead_load",
    "恒载": "dead_load",
    "可变荷载": "live_load",
    "活荷载": "live_load",
    "活载": "live_load",
}
_COEFFICIENT_PROPERTY = {
    "分项系数": "partial_factor",
    "组合值系数": "combination_factor",
    "频遇值系数": "frequent_value_factor",
    "准永久值系数": "quasi_permanent_factor",
}
_GRADE_PROPERTY = {
    "抗震等级": "seismic_grade",
    "抗震构造措施等级": "seismic_construction_grade",
    "构造措施的抗震等级": "seismic_construction_grade",
}
_COMPONENT_TOKENS = (
    "钢框架",
    "框架柱",
    "框架梁",
    "框架",
    "剪力墙",
    "抗震墙",
    "钢支撑",
    "支撑",
    "柱",
    "梁",
    "墙",
    "板",
    "基础",
)
_CHINESE_DIGIT = {"六": 6, "七": 7, "八": 8, "九": 9}
_GRADE_NUMBER = {"一": 1, "二": 2, "三": 3, "四": 4, "特一": 0}


def extract_load_seismic_candidates(payload: Any) -> list[dict[str, Any]]:
    """Extract load/seismic candidates from text items or recovered tables."""

    candidates: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for fragment in iter_source_fragments(payload):
        for local_fragment in iter_local_fragments(fragment):
            for candidate in _extract_fragment(local_fragment):
                semantic_key = (
                    candidate["subject"].get("object_class"),
                    candidate["subject"].get("object_mark"),
                    candidate["property"],
                    candidate["operator"],
                    repr(candidate["value"]),
                    tuple(candidate["source"].get("source_refs") or ()),
                    tuple((candidate["source"].get("locator") or {}).get("local_char_span") or ()),
                )
                if semantic_key in seen:
                    continue
                seen.add(semantic_key)
                candidates.append(candidate)
    return candidates


def extract_load_seismic_with_coverage(payload: Any) -> dict[str, Any]:
    """Return candidates plus conservative extraction coverage."""

    fragments = list(iter_source_fragments(payload))
    candidates = extract_load_seismic_candidates(payload)
    refs = [
        ref
        for item in candidates
        for ref in (item.get("source") or {}).get("source_refs") or ()
    ]
    status = "partial" if fragments else "unparsed"
    notes = [
        "deterministic_text_and_recovered_table_pass",
        "partial_does_not_authorize_absence_findings",
    ]
    coverage = make_coverage(
        EXTRACTOR_ID,
        status=status,
        object_classes=("load_case", "structure", *_COMPONENT_TOKENS),
        parameter_families=("load", "load_combination", "seismic"),
        candidate_count=len(candidates),
        unresolved_count=sum(bool(item.get("unresolved")) for item in candidates),
        evidence_refs=refs,
        notes=notes,
    )
    return {"candidates": candidates, "coverage": coverage}


def _extract_fragment(fragment: SourceFragment) -> Iterable[dict[str, Any]]:
    text = fragment.text
    conditions = conditions_from_text(text)
    modality = modality_from_text(text)

    for match in LOAD_VALUE_RE.finditer(text):
        label = _clean_label(match.group("label"))
        unit = normalized_unit(match.group("unit") or _nearby_table_unit(text, match.end()))
        unresolved = [] if unit else ["unit:not_explicit"]
        yield make_p2_candidate(
            family="load_seismic",
            fragment=fragment,
            subject_kind="load_case",
            subject_label=label,
            subject_identifier=label,
            property_name=_LOAD_PROPERTY[label],
            operator=operator_from_token(match.group("op")),
            value=normalized_number(match.group("value")),
            unit=unit,
            scope=scope_from_text(text),
            conditions=conditions,
            modality=modality,
            confidence=0.96 if unit else 0.82,
            unresolved=unresolved,
            raw_text=text,
            rule_id="load.numeric_value",
        )

    for match in COEFFICIENT_RE.finditer(text):
        label = _clean_label(match.group("label"))
        coefficient = match.group("coefficient")
        yield make_p2_candidate(
            family="load_seismic",
            fragment=fragment,
            subject_kind="load_case",
            subject_label=label,
            subject_identifier=label,
            property_name=_COEFFICIENT_PROPERTY[coefficient],
            operator=operator_from_token(match.group("op")),
            value=normalized_number(match.group("value")),
            unit=None,
            scope=scope_from_text(text),
            conditions=conditions,
            modality=modality,
            confidence=0.96,
            raw_text=text,
            rule_id="load.coefficient",
        )

    numeric_spans = [match.span() for match in LOAD_VALUE_RE.finditer(text)]
    for match in DELEGATED_LOAD_RE.finditer(text):
        if any(_spans_overlap(match.span(), span) for span in numeric_spans):
            continue
        label = _clean_label(match.group("label"))
        yield make_p2_candidate(
            family="load_seismic",
            fragment=fragment,
            subject_kind="load_case",
            subject_label=label,
            subject_identifier=label,
            property_name=_LOAD_PROPERTY[label],
            operator="reference",
            value=match.group("value").strip(" ，,"),
            unit=None,
            scope=scope_from_text(text),
            conditions=conditions,
            modality=modality,
            confidence=0.88,
            unresolved=("numeric_value:delegated_to_external_information",),
            raw_text=text,
            rule_id="load.delegated_value",
        )

    for statement in split_statements(text):
        if "组合" not in statement or not re.search(r"恒|永久|活|可变|风|雪|地震", statement):
            continue
        if not re.search(r"\d|系数|同时|不同时|控制", statement):
            continue
        yield make_p2_candidate(
            family="load_seismic",
            fragment=fragment,
            subject_kind="load_combination",
            subject_label=_combination_label(statement),
            subject_identifier=None,
            property_name="load_combination_expression",
            operator="eq",
            value=statement,
            unit=None,
            scope=scope_from_text(text),
            conditions=conditions_from_text(statement) or conditions,
            modality=modality_from_text(statement),
            confidence=0.78,
            unresolved=("combination_terms:requires_expression_normalization",),
            raw_text=statement,
            rule_id="load.combination_expression",
        )

    yield from _seismic_candidates(fragment, text, conditions, modality)


def _seismic_candidates(
    fragment: SourceFragment,
    text: str,
    conditions: Sequence[str],
    modality: str,
) -> Iterable[dict[str, Any]]:
    simple_patterns = (
        (
            SEISMIC_INTENSITY_RE,
            "structure",
            "抗震设防",
            "seismic_fortification_intensity",
            lambda raw: _CHINESE_DIGIT.get(raw, int(raw) if raw.isdigit() else raw),
            "degree",
            "seismic.fortification_intensity",
        ),
        (
            SEISMIC_ACCELERATION_RE,
            "structure",
            "抗震设防",
            "design_basic_ground_acceleration",
            normalized_number,
            "g",
            "seismic.basic_acceleration",
        ),
        (
            SEISMIC_GROUP_RE,
            "structure",
            "抗震设防",
            "design_earthquake_group",
            lambda raw: raw,
            None,
            "seismic.design_group",
        ),
        (
            SEISMIC_CATEGORY_RE,
            "structure",
            "抗震设防",
            "seismic_fortification_category",
            lambda raw: raw,
            None,
            "seismic.fortification_category",
        ),
        (
            SITE_CATEGORY_RE,
            "site",
            "建筑场地",
            "site_category",
            lambda raw: raw,
            None,
            "seismic.site_category",
        ),
    )
    for regex, subject_kind, label, property_name, convert, unit, rule_id in simple_patterns:
        for match in regex.finditer(text):
            yield make_p2_candidate(
                family="load_seismic",
                fragment=fragment,
                subject_kind=subject_kind,
                subject_label=label,
                subject_identifier=None,
                property_name=property_name,
                operator="eq",
                value=convert(match.group("value")),
                unit=unit,
                scope=scope_from_text(text),
                conditions=conditions,
                modality=modality,
                confidence=0.97,
                raw_text=text,
                rule_id=rule_id,
            )

    for match in SEISMIC_GRADE_RE.finditer(text):
        component = (match.group("subject") or "结构").strip()
        raw_grade = match.group("value")
        grade_token = raw_grade[:-1]
        grade = _GRADE_NUMBER.get(grade_token)
        if grade is None and grade_token.isdigit():
            grade = int(grade_token)
        value: Any = {"raw": raw_grade, "grade": grade}
        unresolved = () if grade is not None else ("grade:unrecognized_notation",)
        yield make_p2_candidate(
            family="load_seismic",
            fragment=fragment,
            subject_kind=_component_object_class(component),
            subject_label=component,
            subject_identifier=None,
            property_name=_GRADE_PROPERTY[match.group("property")],
            operator="eq",
            value=value,
            unit=None,
            scope=scope_from_text(text, component_types=(component,)),
            conditions=conditions,
            modality=modality,
            confidence=0.97 if grade is not None else 0.80,
            unresolved=unresolved,
            raw_text=text,
            rule_id="seismic.component_grade",
        )

    for match in SEISMIC_MEASURE_RE.finditer(text):
        yield make_p2_candidate(
            family="load_seismic",
            fragment=fragment,
            subject_kind="structure",
            subject_label="抗震构造措施",
            subject_identifier=None,
            property_name="seismic_construction_measure_adjustment",
            operator="reference" if match.group("op") in {"应按", "按"} else "eq",
            value=match.group("value").strip(" ，,"),
            unit=None,
            scope=scope_from_text(text),
            conditions=conditions,
            modality=modality,
            confidence=0.84,
            unresolved=("normalized_grade:requires_rule_resolution",),
            raw_text=text,
            rule_id="seismic.measure_adjustment",
        )


def _nearby_table_unit(text: str, position: int) -> str | None:
    tail = text[position : position + 50]
    match = re.search(rf"(?:单位\s*[:：=]\s*)?(?P<unit>{_LOAD_UNIT})", tail, re.IGNORECASE)
    return match.group("unit") if match else None


def _clean_label(label: str) -> str:
    return re.sub(r"\s+", "", label)


def _combination_label(text: str) -> str:
    for token in ("基本组合", "标准组合", "频遇组合", "准永久组合", "偶然组合", "地震组合"):
        if token in text:
            return token
    return "荷载组合"


def _component_object_class(label: str) -> str:
    mapping = {
        "框架柱": "column",
        "柱": "column",
        "框架梁": "beam",
        "梁": "beam",
        "剪力墙": "shear_wall",
        "抗震墙": "shear_wall",
        "墙": "wall",
        "钢支撑": "steel_brace",
        "支撑": "brace",
        "钢框架": "steel_frame",
        "框架": "frame",
        "结构": "structure",
    }
    return mapping.get(label, "structure")


def _spans_overlap(left: tuple[int, int], right: tuple[int, int]) -> bool:
    return left[0] < right[1] and right[0] < left[1]


__all__ = [
    "EXTRACTOR_ID",
    "MANIFEST",
    "extract_load_seismic_candidates",
    "extract_load_seismic_with_coverage",
]
