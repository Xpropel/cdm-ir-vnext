"""Deterministic extraction of reinforcement construction-rule facts."""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from cdm_ir.disciplines.structure.extractors.contracts import (
    make_candidate,
    make_source,
    make_subject,
)

from .binding import EXTRACTOR_ID
from .models import RebarRule, RebarRuleParseResult, RuleCondition
from .normalization import normalize_cad_rebar_text


_SENTENCE_RE = re.compile(r"[。;；\n]+")
_CONNECTION_METHODS = (
    "等强对接焊",
    "电渣压力焊",
    "闪光对焊",
    "直螺纹连接",
    "直螺纹",
    "机械连接",
    "套筒连接",
    "绑扎搭接",
    "焊接连接",
)
_SUBJECTS = (
    "框架柱纵筋",
    "柱纵向受力钢筋",
    "梁纵向受力钢筋",
    "抗震等级一、二、三级框架",
    "剪力墙水平筋",
    "剪力墙竖向筋",
    "纵向受力钢筋",
    "基础钢筋",
    "楼梯钢筋",
    "梁主筋",
    "柱纵筋",
    "板面筋",
    "板底筋",
    "框架柱",
    "框架梁",
    "剪力墙",
    "基础",
    "楼梯",
    "柱",
    "梁",
    "板",
    "墙",
    "箍筋",
)
_DIAMETER_CONDITION_RE = re.compile(
    r"(?:钢筋|纵筋|主筋)?直径\s*(?P<op>>=|<=|>|<|=|不小于|不大于|大于|小于)\s*"
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>mm|毫米)?",
    re.I,
)
_PERCENT_RE = re.compile(r"(?P<value>\d+(?:\.\d+)?)\s*[%％]")
_MM_RE = re.compile(r"(?P<value>\d+(?:\.\d+)?)\s*(?:mm|毫米)", re.I)
_D_LENGTH_RE = re.compile(r"(?P<value>\d+(?:\.\d+)?)\s*[dD]\b")
_ANCHOR_SYMBOL_RE = re.compile(
    r"(?:(?P<factor>\d+(?:\.\d+)?)\s*)?"
    r"(?P<symbol>LabE|Lab|LaE|La)(?![A-Za-z])",
    re.I,
)
_COVER_PAIR_RE = re.compile(
    r"(?P<subject>框架柱|框架梁|剪力墙|基础|楼梯|柱|梁|板|墙)"
    r"[^,，、;；。]{0,12}?保护层(?:厚度)?(?:为|取|=|:)?\s*"
    r"(?P<value>\d+(?:\.\d+)?)\s*(?:mm|毫米)",
    re.I,
)


def parse_rebar_rule(
    value: str,
    *,
    evidence_refs: Iterable[str] = (),
) -> RebarRuleParseResult:
    """Extract supported rule types and retain every unsupported sentence."""

    raw = str(value or "")
    refs = tuple(dict.fromkeys(str(item) for item in evidence_refs if str(item)))
    rules: list[RebarRule] = []
    unparsed: list[str] = []
    for segment in (part.strip() for part in _SENTENCE_RE.split(raw)):
        if not segment:
            continue
        found = _parse_rule_segment(segment, refs)
        if found:
            rules.extend(found)
        else:
            unparsed.append(segment)
    return RebarRuleParseResult(
        raw_text=raw,
        rules=tuple(rules),
        unparsed_segments=tuple(unparsed),
    )


def parse_rebar_rules(
    values: Iterable[str],
    *,
    evidence_refs: Iterable[str] = (),
) -> tuple[RebarRuleParseResult, ...]:
    return tuple(parse_rebar_rule(value, evidence_refs=evidence_refs) for value in values)


def rebar_rule_candidate(
    rule: RebarRule,
    *,
    source: Mapping[str, Any] | None = None,
    confidence: float = 1.0,
) -> dict[str, Any]:
    """Adapt a rule fact to the shared structure candidate contract."""

    if not rule.evidence_refs:
        raise ValueError("reinforcement rule candidate requires traceable evidence")
    object_class = _object_class(rule.subjects)
    operation = {
        ">=": "min",
        ">": "min",
        "<=": "max",
        "<": "max",
        "=": "eq",
        "eq": "eq",
        "in": "in",
        "required": "required",
    }.get(rule.operator, "eq")
    modality = {
        "must": "required",
        "must_not": "prohibited",
        "should": "recommended",
        "recommended": "recommended",
        "allowed": "permitted",
        "stated": "observed",
    }[rule.modality]
    source_value = dict(source or make_source(source_refs=rule.evidence_refs))
    source_value["source_refs"] = list(
        dict.fromkeys(
            (
                *(source_value.get("source_refs") or ()),
                *rule.evidence_refs,
            )
        )
    )
    return make_candidate(
        EXTRACTOR_ID,
        record_kind="rule",
        subject=make_subject(
            object_class,
            part="、".join(rule.subjects) if rule.subjects else None,
        ),
        property_name=f"reinforcement.rule.{rule.rule_type}",
        value=rule.value,
        raw_text=rule.raw_text,
        source=source_value,
        operator=operation,
        unit=rule.unit,
        conditions=[item.to_dict() for item in rule.conditions],
        modality=modality,
        confidence=confidence,
    )


def _parse_rule_segment(
    raw: str,
    evidence_refs: tuple[str, ...],
) -> list[RebarRule]:
    text = normalize_cad_rebar_text(raw, keep_spaces=True)
    subjects = _subjects(text)
    modality = _modality(text)
    conditions = _conditions(text)
    result: list[RebarRule] = []

    methods = _connection_methods(text)
    if methods and "搭接长度" not in text:
        result.append(
            RebarRule(
                rule_type="connection_method",
                raw_text=raw,
                normalized_text=text,
                subjects=subjects,
                operator="eq" if len(methods) == 1 else "in",
                value=methods[0] if len(methods) == 1 else list(methods),
                conditions=conditions,
                modality=modality,
                scope_text=raw,
                evidence_refs=evidence_refs,
            )
        )

    if "锚固" in text and ("长度" in text or _ANCHOR_SYMBOL_RE.search(text)):
        parsed = _length_rule(
            "anchorage_length", raw, text, subjects, conditions, modality, evidence_refs
        )
        if parsed is not None:
            result.append(parsed)

    if "搭接长度" in text:
        parsed = _length_rule(
            "lap_length", raw, text, subjects, conditions, modality, evidence_refs
        )
        if parsed is not None:
            result.append(parsed)

    if ("接头百分率" in text or "接头面积百分率" in text) and _PERCENT_RE.search(text):
        match = _PERCENT_RE.search(text)
        assert match is not None
        result.append(
            RebarRule(
                rule_type="joint_ratio",
                raw_text=raw,
                normalized_text=text,
                subjects=subjects,
                operator=_comparison_operator(text),
                value=_number(match.group("value")),
                unit="%",
                conditions=conditions,
                modality=modality,
                scope_text=raw,
                evidence_refs=evidence_refs,
            )
        )

    if "保护层" in text:
        pairs = list(_COVER_PAIR_RE.finditer(text))
        if pairs:
            for match in pairs:
                result.append(
                    RebarRule(
                        rule_type="cover_thickness",
                        raw_text=raw,
                        normalized_text=text,
                        subjects=(match.group("subject"),),
                        operator=_comparison_operator(text),
                        value=_number(match.group("value")),
                        unit="mm",
                        conditions=conditions,
                        modality=modality,
                        scope_text=raw,
                        evidence_refs=evidence_refs,
                    )
                )
        else:
            match = _MM_RE.search(text)
            if match is not None:
                result.append(
                    RebarRule(
                        rule_type="cover_thickness",
                        raw_text=raw,
                        normalized_text=text,
                        subjects=subjects,
                        operator=_comparison_operator(text),
                        value=_number(match.group("value")),
                        unit="mm",
                        conditions=conditions,
                        modality=modality,
                        scope_text=raw,
                        evidence_refs=evidence_refs,
                    )
                )

    if "带E钢筋" in text or "带E的钢筋" in text or "抗震钢筋" in text:
        result.append(
            RebarRule(
                rule_type="seismic_rebar_e",
                raw_text=raw,
                normalized_text=text,
                subjects=subjects,
                operator="required",
                value=True,
                conditions=conditions,
                modality=modality if modality != "stated" else "must",
                scope_text=raw,
                evidence_refs=evidence_refs,
            )
        )

    if "加密区" in text:
        confinement = _confinement_rule(
            raw, text, subjects, conditions, modality, evidence_refs
        )
        if confinement is not None:
            result.append(confinement)

    return _deduplicate_rules(result)


def _length_rule(
    rule_type: str,
    raw: str,
    text: str,
    subjects: tuple[str, ...],
    conditions: tuple[RuleCondition, ...],
    modality: str,
    evidence_refs: tuple[str, ...],
) -> RebarRule | None:
    d_match = _D_LENGTH_RE.search(text)
    mm_match = _MM_RE.search(text)
    symbol = _ANCHOR_SYMBOL_RE.search(text)
    if d_match is not None:
        value: Any = {"expression": f"{d_match.group('value')}d", "factor": _number(d_match.group("value"))}
        unit = "d"
    elif mm_match is not None:
        value = _number(mm_match.group("value"))
        unit = "mm"
    elif symbol is not None:
        factor = symbol.group("factor")
        reference = symbol.group("symbol")
        value = (
            {
                "expression": symbol.group(0),
                "factor": _number(factor),
                "reference": reference,
            }
            if factor is not None
            else reference
        )
        unit = None
    else:
        return None
    return RebarRule(
        rule_type=rule_type,  # type: ignore[arg-type]
        raw_text=raw,
        normalized_text=text,
        subjects=subjects,
        operator=_comparison_operator(text),
        value=value,
        unit=unit,
        conditions=conditions,
        modality=modality,
        scope_text=raw,
        evidence_refs=evidence_refs,
    )


def _confinement_rule(
    raw: str,
    text: str,
    subjects: tuple[str, ...],
    conditions: tuple[RuleCondition, ...],
    modality: str,
    evidence_refs: tuple[str, ...],
) -> RebarRule | None:
    if "长度" in text:
        operands: list[dict[str, Any]] = []
        multiple = re.search(r"(\d+(?:\.\d+)?)\s*倍\s*(梁高|柱截面高度|截面高度)", text)
        if multiple is not None:
            operands.append(
                {
                    "factor": _number(multiple.group(1)),
                    "reference": {
                        "梁高": "beam_depth",
                        "柱截面高度": "column_section_depth",
                        "截面高度": "section_depth",
                    }[multiple.group(2)],
                }
            )
        operands.extend(
            {"value": _number(match.group("value")), "unit": "mm"}
            for match in _MM_RE.finditer(text)
        )
        if not operands:
            return None
        value: Any = {
            "formula": "max" if "较大" in text else ("min" if "较小" in text else "stated"),
            "operands": operands,
        }
        unit = None
    elif "间距" in text:
        match = _MM_RE.search(text)
        if match is None:
            return None
        value = {"spacing_mm": _number(match.group("value"))}
        unit = "mm"
    else:
        return None
    return RebarRule(
        rule_type="confinement_zone",
        raw_text=raw,
        normalized_text=text,
        subjects=subjects,
        operator="eq",
        value=value,
        unit=unit,
        conditions=conditions,
        modality=modality,
        scope_text=raw,
        evidence_refs=evidence_refs,
    )


def _conditions(text: str) -> tuple[RuleCondition, ...]:
    result: list[RuleCondition] = []
    for match in _DIAMETER_CONDITION_RE.finditer(text):
        result.append(
            RuleCondition(
                field="bar_diameter",
                operator=_operator(match.group("op")),
                value=_number(match.group("value")),
                unit="mm",
                raw_text=match.group(0),
            )
        )
    return tuple(result)


def _connection_methods(text: str) -> tuple[str, ...]:
    """Prefer a specific method over its substring alias."""

    found: list[str] = []
    for method in _CONNECTION_METHODS:
        if method not in text:
            continue
        if any(method in existing for existing in found):
            continue
        found.append(method)
    return tuple(found)


def _subjects(text: str) -> tuple[str, ...]:
    found: list[str] = []
    for subject in _SUBJECTS:
        if subject not in text:
            continue
        if any(subject in existing for existing in found):
            continue
        found.append(subject)
    return tuple(found) or ("结构钢筋",)


def _object_class(subjects: tuple[str, ...]) -> str:
    joined = "".join(subjects)
    for token, value in (
        ("柱", "column"),
        ("梁", "beam"),
        ("板", "slab"),
        ("墙", "wall"),
        ("基础", "foundation"),
        ("楼梯", "stair"),
    ):
        if token in joined:
            return value
    return "structural_reinforcement"


def _modality(text: str) -> str:
    if any(token in text for token in ("不应小于", "不得小于", "不应大于", "不得大于")):
        return "must"
    if "严禁" in text or "不得" in text or "不应" in text:
        return "must_not"
    if "必须" in text or "应" in text:
        return "must"
    if "宜" in text:
        return "recommended"
    if "可" in text:
        return "allowed"
    return "stated"


def _comparison_operator(text: str) -> str:
    if (
        "不小于" in text
        or "不应小于" in text
        or "不得小于" in text
        or ">=" in text
        or "至少" in text
    ):
        return ">="
    if (
        "不大于" in text
        or "不应大于" in text
        or "不得大于" in text
        or "<=" in text
        or "至多" in text
    ):
        return "<="
    if "大于" in text or ">" in text:
        return ">"
    if "小于" in text or "<" in text:
        return "<"
    return "eq"


def _operator(value: str) -> str:
    return {
        "不小于": ">=",
        ">=": ">=",
        "大于": ">",
        ">": ">",
        "不大于": "<=",
        "<=": "<=",
        "小于": "<",
        "<": "<",
        "=": "=",
    }[value]


def _number(value: str) -> int | float:
    number = float(value)
    return int(number) if number.is_integer() else number


def _deduplicate_rules(values: list[RebarRule]) -> list[RebarRule]:
    result: list[RebarRule] = []
    seen: set[tuple[str, str]] = set()
    for value in values:
        key = (value.rule_type, repr(value.value))
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


__all__ = [
    "parse_rebar_rule",
    "parse_rebar_rules",
    "rebar_rule_candidate",
]
