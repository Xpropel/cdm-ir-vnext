"""Four-layer plan parameter patterns. National / pingfa on; ISO / dialect off."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import Any

from cdm_ir.bindings.span_supports import parse_mark_span_text
from cdm_ir.disciplines.structure.extractors.beam import PINGFA_SECTION_RE

from cdm_ir.plan.normalize import KNOWN_FAMILIES, MARK_IN_TEXT_RE, normalize_member_id


PARAM_TYPES = (
    "member_mark",
    "concrete_grade",
    "section_mm",
    "slab_thickness",
    "stirrup",
    "bar_grade",
    "top_elevation",
    "span",
    "axis_ref",
    "storey_height",
    "formwork_height",
    "prop_spacing",
    "prop_step",
    "design_load",
    "monitor_threshold",
)
GLOBAL_PARAM_TYPES = frozenset({
    "storey_height",
    "formwork_height",
    "prop_spacing",
    "prop_step",
    "top_elevation",
    "design_load",
    "monitor_threshold",
})
STOREY_ALIASES = {
    "首层": "一层",
    "一层": "一层",
    "二层": "二层",
    "三层": "三层",
    "四层": "四层",
    "屋面": "屋面",
    "地下一层": "地下一层",
}
PARAM_TYPE_ALIASES = {
    "concrete_strength": "concrete_grade",
    "concrete_strength_grade": "concrete_grade",
    "material.concrete_grade": "concrete_grade",
    "material.concrete_strength_grade": "concrete_grade",
    "混凝土强度": "concrete_grade",
    "混凝土强度等级": "concrete_grade",
    "强度等级": "concrete_grade",
    "section": "section_mm",
    "section_size": "section_mm",
    "thickness": "slab_thickness",
    "elevation": "top_elevation",
    "axis": "axis_ref",
    "storey": "storey_height",
    "formwork": "formwork_height",
    "prop": "prop_spacing",
    "step_spacing": "prop_step",
    "load": "design_load",
    "层高": "storey_height",
    "支模高度": "formwork_height",
    "立杆间距": "prop_spacing",
    "步距": "prop_step",
    "设计荷载": "design_load",
    "监测预警": "monitor_threshold",
    "settlement_limit": "monitor_threshold",
}
ENABLED_LAYERS = frozenset({"national", "pingfa"})
CONFIDENCE_FLOOR = 0.75
QUOTE_LIMIT = 200


def canonicalize_param_type(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text in PARAM_TYPES:
        return text
    folded = text.casefold().replace(" ", "_").replace("-", "_")
    return PARAM_TYPE_ALIASES.get(folded) or PARAM_TYPE_ALIASES.get(text) or text

CONCRETE_RE = re.compile(r"\bC(15|20|25|30|35|40|45|50|55|60)\b")
STIRRUP_RE = re.compile(
    r"[φΦɸ]\s*(\d{1,2})\s*@\s*(\d{2,3})(?:/(\d{2,3}))?",
    re.IGNORECASE,
)
BAR_GRADE_RE = re.compile(r"\b(HRB400|HPB300|HRB500|HRB335|HPB235)\b")
TOP_ELEVATION_RE = re.compile(
    r"梁顶标高\s*([-−-]?)\s*(\d+(?:\.\d+)?)\s*(mm|m)?",
    re.IGNORECASE,
)
SPAN_MM_RE = re.compile(r"跨度\s*(\d{3,5})\s*mm", re.IGNORECASE)
SPAN_M_RE = re.compile(r"跨度\s*(\d+(?:\.\d+)?)\s*m(?!m)", re.IGNORECASE)
SLAB_H_RE = re.compile(r"h\s*=\s*(\d{2,4})", re.IGNORECASE)
AXIS_PAIR_RE = re.compile(
    r"轴线?\s*([A-Z0-9]+)\s*[-–—]\s*([A-Z0-9]+)",
    re.IGNORECASE,
)
AXIS_PAIR_BARE_RE = re.compile(r"([A-Z0-9]+)\s*[-–—]\s*([A-Z0-9]+)")
STOREY_HEIGHT_RE = re.compile(
    r"(?:(?P<storey>地下一层|首层|一层|二层|三层|四层|屋面)\s*)?"
    r"层高\s*(?P<meters>\d+(?:\.\d+)?)\s*m(?!m)",
    re.IGNORECASE,
)
FORMWORK_HEIGHT_RE = re.compile(r"支模高(?:度)?\s*(\d+(?:\.\d+)?)\s*m(?!m)", re.IGNORECASE)
PROP_SPACING_RE = re.compile(
    r"(?:立杆(?:间距)?|纵横间距)\s*[≤<]?\s*(\d+(?:\.\d+)?)\s*m?\s*[×xX]\s*[≤<]?(\d+(?:\.\d+)?)\s*m(?!m)",
    re.IGNORECASE,
)
PROP_ALONG_RE = re.compile(
    r"(?:梁底)?立杆(?:沿跨度)?\s*@\s*[≤<]?\s*(\d{2,4})",
    re.IGNORECASE,
)
PROP_STEP_RE = re.compile(
    r"步距\s*[≤<]?\s*(\d+(?:\.\d+)?)\s*m(?!m)",
    re.IGNORECASE,
)
MONITOR_THRESHOLD_RE = re.compile(
    r"(?:沉降|位移)\s*超过\s*(\d+(?:\.\d+)?)\s*mm",
    re.IGNORECASE,
)
DESIGN_LOAD_RE = re.compile(
    r"(?:(?:设计)?(?:总)?荷载\s*(?:约)?|约)\s*(\d+(?:\.\d+)?)\s*kN(?:/m[²2]|/m)?",
    re.IGNORECASE,
)
ROOF_ELEVATION_RE = re.compile(
    r"(?:结构标高|屋面(?:结构)?标高)\s*(\d+(?:\.\d+)?)\s*m?",
    re.IGNORECASE,
)
_FAMILY_ALT = "|".join(KNOWN_FAMILIES)
MEMBER_RANGE_RE = re.compile(
    rf"({_FAMILY_ALT})[-\s_]*(\d+)\s*[~～\-至到]\s*(?:({_FAMILY_ALT})[-\s_]*)?(\d+)",
    re.IGNORECASE,
)
SLASH_DUAL_SECTION_RE = re.compile(
    r"\d{2,4}\s*[xX×]\s*\d{2,4}\s*/\s*\d{2,4}\s*[xX×]\s*\d{2,4}",
)
SLAB_FAMILY = frozenset({"LB", "WB", "KB", "ATB"})


def _member_hits(text: str) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    occupied: list[tuple[int, int]] = []
    for match in MEMBER_RANGE_RE.finditer(text):
        left_family = match.group(1).upper()
        right_family = (match.group(3) or match.group(1)).upper()
        if left_family != right_family:
            continue
        start_no = int(match.group(2))
        end_no = int(match.group(4))
        if end_no < start_no or end_no - start_no > 20:
            continue
        occupied.append((match.start(), match.end()))
        for number in range(start_no, end_no + 1):
            mark = f"{left_family}{number}"
            hits.append({
                "param_type": "member_mark",
                "grammar_layer": "pingfa",
                "rule_id": "pingfa.mark_range",
                "confidence": 0.80,
                "value_raw": match.group(0).strip(),
                "value_norm": mark,
                "member_raw": mark,
                "member_id_norm": mark,
                "member_family": left_family,
                "span": (match.start(), match.end()),
                "unit": None,
            })
    for match in re.finditer(
        r"(?:框架梁|次梁|楼板|连梁|框支梁|柱)?\s*[A-Z]{1,4}\d+[A-Za-z]?\s*[\(（]\d+[AB]?[\)）]",
        text,
        re.IGNORECASE,
    ):
        span = (match.start(), match.end())
        if any(not (span[1] <= left or span[0] >= right) for left, right in occupied):
            continue
        parsed = parse_mark_span_text(match.group(0), require_only=False)
        normalized = normalize_member_id(match.group(0))
        if not parsed or not normalized:
            continue
        hits.append({
            "param_type": "member_mark",
            "grammar_layer": "pingfa",
            "rule_id": "pingfa.mark_span",
            "confidence": 0.90,
            "value_raw": match.group(0).strip(),
            "value_norm": normalized["member_id_norm"],
            "member_raw": match.group(0).strip(),
            "member_id_norm": normalized["member_id_norm"],
            "member_family": normalized["member_family"],
            "span": span,
            "unit": None,
        })
        occupied.append(span)
    for match in MARK_IN_TEXT_RE.finditer(text):
        span = (match.start(), match.end())
        if any(not (span[1] <= left or span[0] >= right) for left, right in occupied):
            continue
        if text[span[1]:span[1] + 1] == ".":
            continue
        raw = match.group(0).strip()
        normalized = normalize_member_id(raw)
        if normalized is None:
            continue
        hits.append({
            "param_type": "member_mark",
            "grammar_layer": "pingfa",
            "rule_id": "pingfa.mark_plain",
            "confidence": 0.80,
            "value_raw": raw,
            "value_norm": normalized["member_id_norm"],
            "member_raw": raw,
            "member_id_norm": normalized["member_id_norm"],
            "member_family": normalized["member_family"],
            "span": span,
            "unit": None,
        })
        occupied.append(span)
    return hits


def _concrete_hits(text: str) -> list[dict[str, Any]]:
    rows = []
    for match in CONCRETE_RE.finditer(text):
        grade = f"C{match.group(1)}"
        rows.append({
            "param_type": "concrete_grade",
            "grammar_layer": "national",
            "rule_id": "gb.concrete_grade",
            "confidence": 0.95,
            "value_raw": match.group(0),
            "value_norm": grade,
            "span": (match.start(), match.end()),
            "unit": None,
        })
    return rows


def _section_hits(text: str) -> list[dict[str, Any]]:
    rows = []
    for match in PINGFA_SECTION_RE.finditer(text):
        prefix = text[max(0, match.start() - 8):match.start()]
        suffix = text[match.end():min(len(text), match.end() + 6)]
        if "@" in prefix[-3:] or "＠" in prefix[-3:]:
            continue
        if re.search(r"[φΦɸØ]\s*\d*$", prefix):
            continue
        if re.search(r"^(?:mm)?木方", suffix) or prefix.endswith("木方"):
            continue
        width = int(match.group("width"))
        depth = int(match.group("depth"))
        rows.append({
            "param_type": "section_mm",
            "grammar_layer": "pingfa",
            "rule_id": "pingfa.section",
            "confidence": 0.90,
            "value_raw": match.group(0),
            "value_norm": [width, depth],
            "span": (match.start(), match.end()),
            "unit": "mm",
        })
    return rows


def _slab_hits(text: str, *, section_has_slab: bool) -> list[dict[str, Any]]:
    if not section_has_slab:
        return []
    rows = []
    for match in SLAB_H_RE.finditer(text):
        rows.append({
            "param_type": "slab_thickness",
            "grammar_layer": "pingfa",
            "rule_id": "pingfa.slab_thickness",
            "confidence": 0.90,
            "value_raw": match.group(0),
            "value_norm": int(match.group(1)),
            "span": (match.start(), match.end()),
            "unit": "mm",
        })
    return rows


def _stirrup_hits(text: str) -> list[dict[str, Any]]:
    rows = []
    for match in STIRRUP_RE.finditer(text):
        dia = int(match.group(1))
        dense = int(match.group(2))
        loose = int(match.group(3) or match.group(2))
        rows.append({
            "param_type": "stirrup",
            "grammar_layer": "pingfa",
            "rule_id": "pingfa.stirrup",
            "confidence": 0.85,
            "value_raw": match.group(0),
            "value_norm": {
                "dia_mm": dia,
                "spacing_dense_mm": dense,
                "spacing_loose_mm": loose,
            },
            "span": (match.start(), match.end()),
            "unit": "mm",
        })
    return rows


def _bar_hits(text: str) -> list[dict[str, Any]]:
    rows = []
    for match in BAR_GRADE_RE.finditer(text):
        rows.append({
            "param_type": "bar_grade",
            "grammar_layer": "pingfa",
            "rule_id": "pingfa.bar_grade",
            "confidence": 0.90,
            "value_raw": match.group(0),
            "value_norm": match.group(1).upper(),
            "span": (match.start(), match.end()),
            "unit": None,
        })
    return rows


def _elevation_hits(text: str) -> list[dict[str, Any]]:
    rows = []
    occupied: list[tuple[int, int]] = []
    for match in TOP_ELEVATION_RE.finditer(text):
        sign = -1.0 if match.group(1) in {"-", "−"} else 1.0
        magnitude = float(match.group(2))
        unit = (match.group(3) or "m").casefold()
        meters = (sign * magnitude / 1000.0) if unit == "mm" else sign * magnitude
        span = (match.start(), match.end())
        occupied.append(span)
        rows.append({
            "param_type": "top_elevation",
            "grammar_layer": "national",
            "rule_id": "gb.top_elevation",
            "confidence": 0.85,
            "value_raw": match.group(0),
            "value_norm": meters,
            "span": span,
            "unit": "m",
        })
    for match in ROOF_ELEVATION_RE.finditer(text):
        span = (match.start(), match.end())
        if any(not (span[1] <= left or span[0] >= right) for left, right in occupied):
            continue
        rows.append({
            "param_type": "top_elevation",
            "grammar_layer": "national",
            "rule_id": "gb.structure_elevation",
            "confidence": 0.85,
            "value_raw": match.group(0),
            "value_norm": float(match.group(1)),
            "span": span,
            "unit": "m",
            "storey_id": "屋面" if "屋面" in text else None,
        })
    return rows


def _span_hits(text: str) -> list[dict[str, Any]]:
    rows = []
    for match in SPAN_MM_RE.finditer(text):
        rows.append({
            "param_type": "span",
            "grammar_layer": "national",
            "rule_id": "gb.span_mm",
            "confidence": 0.80,
            "value_raw": match.group(0),
            "value_norm": int(match.group(1)),
            "span": (match.start(), match.end()),
            "unit": "mm",
        })
    occupied = [item["span"] for item in rows]
    for match in SPAN_M_RE.finditer(text):
        span = (match.start(), match.end())
        if any(not (span[1] <= left or span[0] >= right) for left, right in occupied):
            continue
        meters = float(match.group(1))
        rows.append({
            "param_type": "span",
            "grammar_layer": "national",
            "rule_id": "gb.span_m",
            "confidence": 0.80,
            "value_raw": match.group(0),
            "value_norm": int(round(meters * 1000)),
            "span": span,
            "unit": "mm",
        })
    return rows


def _axis_hits(text: str) -> list[dict[str, Any]]:
    pairs: list[tuple[str, str, tuple[int, int]]] = []
    for match in AXIS_PAIR_RE.finditer(text):
        pairs.append((match.group(1).upper(), match.group(2).upper(), (match.start(), match.end())))
    if pairs:
        tail_start = pairs[-1][2][1]
        extra = AXIS_PAIR_BARE_RE.search(text[tail_start:])
        if extra:
            left, right = extra.group(1).upper(), extra.group(2).upper()
            if (left, right) != (pairs[-1][0], pairs[-1][1]):
                abs_span = (tail_start + extra.start(), tail_start + extra.end())
                pairs.append((left, right, abs_span))
    if not pairs:
        return []
    letters: list[str] = []
    numbers: list[str] = []
    start = pairs[0][2][0]
    end = pairs[-1][2][1]
    for left, right, _span in pairs:
        bucket = numbers if left.isdigit() or right.isdigit() else letters
        for token in (left, right):
            if token not in bucket:
                bucket.append(token)
    value: dict[str, list[str]] = {}
    if letters:
        value["u"] = letters
    if numbers:
        value["v"] = numbers
    if not value:
        value["u"] = [pairs[0][0], pairs[0][1]]
    raw = text[start:end]
    return [{
        "param_type": "axis_ref",
        "grammar_layer": "national",
        "rule_id": "gb.axis_ref",
        "confidence": 0.75,
        "value_raw": raw,
        "value_norm": value,
        "span": (start, end),
        "unit": None,
    }]


def _storey_height_hits(text: str) -> list[dict[str, Any]]:
    rows = []
    for match in STOREY_HEIGHT_RE.finditer(text):
        storey = STOREY_ALIASES.get((match.group("storey") or "").strip(), "")
        rows.append({
            "param_type": "storey_height",
            "grammar_layer": "national",
            "rule_id": "gb.storey_height",
            "confidence": 0.85,
            "value_raw": match.group(0),
            "value_norm": float(match.group("meters")),
            "span": (match.start(), match.end()),
            "unit": "m",
            "storey_id": storey or None,
        })
    return rows


def _formwork_height_hits(text: str) -> list[dict[str, Any]]:
    rows = []
    for match in FORMWORK_HEIGHT_RE.finditer(text):
        rows.append({
            "param_type": "formwork_height",
            "grammar_layer": "national",
            "rule_id": "gb.formwork_height",
            "confidence": 0.85,
            "value_raw": match.group(0),
            "value_norm": float(match.group(1)),
            "span": (match.start(), match.end()),
            "unit": "m",
        })
    return rows


def _prop_spacing_hits(text: str) -> list[dict[str, Any]]:
    rows = []
    occupied: list[tuple[int, int]] = []
    for match in PROP_SPACING_RE.finditer(text):
        along = int(round(float(match.group(1)) * 1000))
        across = int(round(float(match.group(2)) * 1000))
        span = (match.start(), match.end())
        occupied.append(span)
        rows.append({
            "param_type": "prop_spacing",
            "grammar_layer": "national",
            "rule_id": "gb.prop_spacing",
            "confidence": 0.85,
            "value_raw": match.group(0),
            "value_norm": [along, across],
            "span": span,
            "unit": "mm",
        })
    for match in PROP_ALONG_RE.finditer(text):
        span = (match.start(), match.end())
        if any(not (span[1] <= left or span[0] >= right) for left, right in occupied):
            continue
        along = int(match.group(1))
        if along < 50:
            continue
        rows.append({
            "param_type": "prop_spacing",
            "grammar_layer": "national",
            "rule_id": "gb.prop_spacing_along",
            "confidence": 0.80,
            "value_raw": match.group(0),
            "value_norm": [along],
            "span": span,
            "unit": "mm",
        })
    return rows


def _prop_step_hits(text: str) -> list[dict[str, Any]]:
    rows = []
    for match in PROP_STEP_RE.finditer(text):
        rows.append({
            "param_type": "prop_step",
            "grammar_layer": "national",
            "rule_id": "gb.prop_step",
            "confidence": 0.85,
            "value_raw": match.group(0),
            "value_norm": float(match.group(1)),
            "span": (match.start(), match.end()),
            "unit": "m",
        })
    return rows


def _monitor_threshold_hits(text: str) -> list[dict[str, Any]]:
    rows = []
    for match in MONITOR_THRESHOLD_RE.finditer(text):
        rows.append({
            "param_type": "monitor_threshold",
            "grammar_layer": "national",
            "rule_id": "gb.monitor_threshold",
            "confidence": 0.85,
            "value_raw": match.group(0),
            "value_norm": float(match.group(1)),
            "span": (match.start(), match.end()),
            "unit": "mm",
        })
    return rows


def _design_load_hits(text: str) -> list[dict[str, Any]]:
    rows = []
    for match in DESIGN_LOAD_RE.finditer(text):
        rows.append({
            "param_type": "design_load",
            "grammar_layer": "national",
            "rule_id": "gb.design_load",
            "confidence": 0.80,
            "value_raw": match.group(0),
            "value_norm": float(match.group(1)),
            "span": (match.start(), match.end()),
            "unit": "kN/m2",
        })
    return rows


RuleFn = Callable[..., list[dict[str, Any]]]


def iter_enabled_rules() -> Iterator[tuple[str, str, RuleFn]]:
    """Yield (layer, name, fn) for enabled grammar layers only."""

    if "pingfa" in ENABLED_LAYERS:
        yield "pingfa", "member_mark", lambda text, **_: _member_hits(text)
        yield "pingfa", "section_mm", lambda text, **_: _section_hits(text)
        yield "pingfa", "slab_thickness", lambda text, **kw: _slab_hits(text, **kw)
        yield "pingfa", "stirrup", lambda text, **_: _stirrup_hits(text)
        yield "pingfa", "bar_grade", lambda text, **_: _bar_hits(text)
    if "national" in ENABLED_LAYERS:
        yield "national", "concrete_grade", lambda text, **_: _concrete_hits(text)
        yield "national", "top_elevation", lambda text, **_: _elevation_hits(text)
        yield "national", "span", lambda text, **_: _span_hits(text)
        yield "national", "axis_ref", lambda text, **_: _axis_hits(text)
        yield "national", "storey_height", lambda text, **_: _storey_height_hits(text)
        yield "national", "formwork_height", lambda text, **_: _formwork_height_hits(text)
        yield "national", "prop_spacing", lambda text, **_: _prop_spacing_hits(text)
        yield "national", "prop_step", lambda text, **_: _prop_step_hits(text)
        yield "national", "monitor_threshold", lambda text, **_: _monitor_threshold_hits(text)
        yield "national", "design_load", lambda text, **_: _design_load_hits(text)
    # iso / dialect stay closed for CN 结施 fixtures.


def section_has_slab_mark(texts: list[str]) -> bool:
    for text in texts:
        for hit in _member_hits(text):
            if hit.get("member_family") in SLAB_FAMILY:
                return True
    return False
