"""Deterministic plan-vs-drawing pairing. Recalculate; do not write Ground."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping


TOLERANCE_PATH = Path(__file__).resolve().parent / "rules" / "tolerances.json"
FINDING_STATUSES = (
    "consistent",
    "deviation",
    "missing_in_drawing",
    "missing_in_plan",
)
TYPED_FACT_KINDS = frozenset({
    "drawing_param",
    "beam",
    "slab",
    "column",
    "beam_member",
    "slab_member",
    "column_member",
})
IMPLICIT_FIELDS = {
    "concrete_grade": "concrete_grade",
    "section_mm": "section_mm",
    "slab_thickness": "slab_thickness",
    "stirrup": "stirrup",
    "bar_grade": "bar_grade",
    "top_elevation": "top_elevation",
    "span": "span",
    "axis_ref": "axis_ref",
    "member_mark": "member_mark",
    "storey_height": "storey_height",
    "formwork_height": "formwork_height",
    "prop_spacing": "prop_spacing",
    "design_load": "design_load",
}
SAFETY_PARAM_TYPES = frozenset({
    "section_mm",
    "slab_thickness",
    "concrete_grade",
    "span",
    "prop_spacing",
    "design_load",
    "formwork_height",
    "storey_height",
})
SEVERITIES = ("P0", "P1", "P2", "insufficient")
WEAKER_SIDES = ("plan", "drawing", "none")
VERDICTS = (
    "plan_issue",
    "drawing_stronger",
    "aligned",
    "insufficient",
    "unaligned_summary",
)
LARGER_IS_WEAKER = frozenset({"prop_spacing"})


@dataclass
class CheckFinding:
    finding_id: str
    status: str
    member_id_norm: str
    param_type: str
    plan_value: dict[str, Any] | None
    drawing_value: dict[str, Any] | None
    tolerance_ref: str
    plan_ref: dict[str, Any] | None
    ground_ref: dict[str, Any] | None
    locate: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    severity: str | None = None
    weaker_side: str | None = None
    verdict: str | None = None
    align: dict[str, Any] = field(default_factory=dict)

    def to_card(self, *, quote_limit: int = 80) -> dict[str, Any]:
        plan_ref = dict(self.plan_ref or {})
        if plan_ref.get("quote"):
            plan_ref["quote"] = str(plan_ref["quote"])[:quote_limit]
        return {
            "finding_id": self.finding_id,
            "status": self.status,
            "member_id_norm": self.member_id_norm,
            "param_type": self.param_type,
            "plan_value": self.plan_value,
            "drawing_value": self.drawing_value,
            "tolerance_ref": self.tolerance_ref,
            "plan_ref": plan_ref or None,
            "ground_ref": self.ground_ref,
            "locate": dict(self.locate),
            "warnings": list(self.warnings),
            "severity": self.severity,
            "weaker_side": self.weaker_side,
            "verdict": self.verdict,
            "align": dict(self.align),
        }

    def to_compact_card(self) -> dict[str, Any]:
        align = dict(self.align or {})
        return {
            "finding_id": self.finding_id,
            "status": self.status,
            "severity": self.severity,
            "verdict": self.verdict,
            "weaker_side": self.weaker_side,
            "member_id_norm": self.member_id_norm,
            "param_type": self.param_type,
            "plan_value": _compact_value(self.plan_value),
            "drawing_value": _compact_value(self.drawing_value),
            "align": {
                "complete": bool(align.get("complete")),
                "storey_id": align.get("storey_id") or None,
                "axis_ref": align.get("axis_ref") or None,
                "member_id_norm": self.member_id_norm,
                "param_type": self.param_type,
            },
        }


def load_tolerances() -> dict[str, Any]:
    payload = json.loads(TOLERANCE_PATH.read_text(encoding="utf-8"))
    return dict(payload.get("defaults") or {})


def extract_typed_drawing_params(records: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for record in records:
        value = _value(record)
        member = _drawing_member(value, record)
        kind = str(record.get("fact_kind") or "")
        if value.get("param_type") and member:
            rows.append(_typed_row(record, member, str(value["param_type"]), value))
            continue
        if kind in TYPED_FACT_KINDS or any(key in value for key in IMPLICIT_FIELDS):
            for field, param_type in IMPLICIT_FIELDS.items():
                if field in value and member:
                    rows.append(_typed_row(record, member, param_type, {
                        "value_norm": value.get(field),
                        "value_raw": value.get(f"{field}_raw") or value.get(field),
                        "unit": value.get("unit") or record.get("unit"),
                    }))
    return rows


def cross_check_params(
    plan_params: list[Mapping[str, Any]],
    drawing_records: list[Mapping[str, Any]],
    *,
    tolerances: Mapping[str, Any] | None = None,
) -> list[CheckFinding]:
    table = dict(tolerances or load_tolerances())
    typed = extract_typed_drawing_params(drawing_records)
    locate_by_member = _locate_map(drawing_records)
    drawing_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in typed:
        key = (row["member_id_norm"], row["param_type"])
        drawing_groups.setdefault(key, []).append(row)
    plan_keys: set[tuple[str, str]] = set()
    findings: list[CheckFinding] = []
    for param in plan_params:
        member = str(param.get("member_id_norm") or "")
        param_type = str(param.get("param_type") or "")
        if not member or not param_type:
            continue
        key = (member, param_type)
        plan_keys.add(key)
        spec = dict(table.get(param_type) or {"mode": "exact"})
        tolerance_ref = _tolerance_ref(param_type, spec)
        plan_value = {
            "raw": param.get("value_raw"),
            "norm": param.get("value_norm"),
            "unit": param.get("unit"),
        }
        plan_ref = {
            "fact_ref": param.get("fact_ref") or "",
            "section_path": param.get("section_path"),
            "char_start": param.get("char_start"),
            "char_end": param.get("char_end"),
            "quote": param.get("quote"),
        }
        matches = drawing_groups.get(key) or []
        locate = dict(locate_by_member.get(member) or {"highlight_query": member})
        finding_id = _finding_id(plan_ref.get("fact_ref") or "", param_type, member)
        if not matches:
            findings.append(_finish_finding(CheckFinding(
                finding_id=finding_id,
                status="missing_in_drawing",
                member_id_norm=member,
                param_type=param_type,
                plan_value=plan_value,
                drawing_value=None,
                tolerance_ref=tolerance_ref,
                plan_ref=plan_ref,
                ground_ref=_any_ground_ref(drawing_records, member),
                locate=locate,
            ), param, None))
            continue
        norms = [item.get("value_norm") for item in matches]
        unique = {_freeze(item) for item in norms}
        warnings: list[str] = []
        if len(unique) > 1:
            warnings.append("multiple_drawing_values")
        comparable = [_compare_one(param.get("value_norm"), item, param_type, spec) for item in matches]
        if all(item is None for item in comparable):
            findings.append(_finish_finding(CheckFinding(
                finding_id=finding_id,
                status="missing_in_drawing",
                member_id_norm=member,
                param_type=param_type,
                plan_value=plan_value,
                drawing_value=None,
                tolerance_ref=tolerance_ref,
                plan_ref=plan_ref,
                ground_ref=_ground_ref(matches[0]),
                locate=locate,
                warnings=warnings + ["unit_unresolved"],
            ), param, matches[0]))
            continue
        ok = any(item is True for item in comparable)
        pick = next((item for item, flag in zip(matches, comparable) if flag is True), matches[0])
        status = "consistent" if ok else "deviation"
        findings.append(_finish_finding(CheckFinding(
            finding_id=finding_id,
            status=status,
            member_id_norm=member,
            param_type=param_type,
            plan_value=plan_value,
            drawing_value={
                "raw": pick.get("value_raw"),
                "norm": pick.get("value_norm"),
                "unit": pick.get("unit"),
            },
            tolerance_ref=tolerance_ref,
            plan_ref=plan_ref,
            ground_ref=_ground_ref(pick),
            locate=locate,
            warnings=warnings,
        ), param, pick))
    for key, rows in drawing_groups.items():
        if key in plan_keys:
            continue
        member, param_type = key
        spec = dict(table.get(param_type) or {"mode": "exact"})
        pick = rows[0]
        findings.append(_finish_finding(CheckFinding(
            finding_id=_finding_id(str(pick.get("fact_ref") or ""), param_type, member),
            status="missing_in_plan",
            member_id_norm=member,
            param_type=param_type,
            plan_value=None,
            drawing_value={
                "raw": pick.get("value_raw"),
                "norm": pick.get("value_norm"),
                "unit": pick.get("unit"),
            },
            tolerance_ref=_tolerance_ref(param_type, spec),
            plan_ref=None,
            ground_ref=_ground_ref(pick),
            locate=dict(_locate_map(drawing_records).get(member) or {"highlight_query": member}),
        ), None, pick))
    order = {name: index for index, name in enumerate(FINDING_STATUSES)}
    findings.sort(key=lambda item: (item.member_id_norm, item.param_type, order.get(item.status, 9)))
    return findings


def summary_counts(findings: list[CheckFinding]) -> dict[str, int]:
    counts = {name: 0 for name in FINDING_STATUSES}
    counts.update({"p0": 0, "p1": 0, "p2": 0, "insufficient": 0})
    for item in findings:
        counts[item.status] = counts.get(item.status, 0) + 1
        key = {
            "P0": "p0",
            "P1": "p1",
            "P2": "p2",
            "insufficient": "insufficient",
        }.get(item.severity or "")
        if key:
            counts[key] = counts.get(key, 0) + 1
    return counts


def status_severity_matrix(findings: list[CheckFinding]) -> dict[str, dict[str, int]]:
    severities = ("p0", "p1", "p2", "insufficient")
    matrix = {status: {name: 0 for name in severities} for status in FINDING_STATUSES}
    for item in findings:
        status = item.status if item.status in matrix else None
        key = {
            "P0": "p0",
            "P1": "p1",
            "P2": "p2",
            "insufficient": "insufficient",
        }.get(item.severity or "")
        if status and key:
            matrix[status][key] += 1
    return matrix


def _compact_value(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    compact = {
        key: value.get(key)
        for key in ("norm", "unit")
        if value.get(key) is not None
    }
    return compact or None


def _compare_one(plan_norm: Any, drawing: Mapping[str, Any], param_type: str, spec: Mapping[str, Any]) -> bool | None:
    left = _to_compare(plan_norm, param_type, spec)
    right = _to_compare(drawing.get("value_norm"), param_type, spec)
    if left is None or right is None:
        return None
    mode = str(spec.get("mode") or "exact")
    if mode == "exact":
        return left == right
    if mode == "set_equal":
        return _as_set(left) == _as_set(right)
    if mode == "abs_mm":
        plus = float(spec.get("plus") or 5)
        minus = float(spec.get("minus") or 5)
        return _abs_pair(left, right, plus, minus)
    if mode == "abs_m":
        plus = float(spec.get("plus") or 0.005)
        minus = float(spec.get("minus") or 0.005)
        return _abs_pair(left, right, plus, minus)
    if mode == "stirrup":
        return _stirrup_ok(left, right, spec)
    if mode == "abs_kN_m2":
        plus = float(spec.get("plus") or 0.1)
        minus = float(spec.get("minus") or 0.1)
        return _abs_pair(left, right, plus, minus)
    return left == right


def _to_compare(value: Any, param_type: str, spec: Mapping[str, Any]) -> Any:
    del spec
    if value is None:
        return None
    if param_type in {"concrete_grade", "bar_grade", "member_mark"}:
        return str(value).strip().upper()
    if param_type == "axis_ref":
        return value
    if param_type in {"slab_thickness", "span", "top_elevation", "storey_height", "formwork_height", "design_load"}:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    if param_type in {"section_mm", "prop_spacing"}:
        if isinstance(value, (list, tuple)) and len(value) >= 2:
            try:
                return [float(value[0]), float(value[1])]
            except (TypeError, ValueError):
                return None
        return None
    if param_type == "stirrup":
        return value if isinstance(value, Mapping) else None
    return value


def _abs_pair(left: Any, right: Any, plus: float, minus: float) -> bool:
    if isinstance(left, list) and isinstance(right, list) and len(left) == len(right):
        return all(_within(a, b, plus, minus) for a, b in zip(left, right))
    try:
        return _within(float(left), float(right), plus, minus)
    except (TypeError, ValueError):
        return False


def _within(left: float, right: float, plus: float, minus: float) -> bool:
    delta = right - left
    return -minus <= delta <= plus


def _stirrup_ok(left: Mapping[str, Any], right: Mapping[str, Any], spec: Mapping[str, Any]) -> bool:
    try:
        dia_ok = _within(
            float(left.get("dia_mm")), float(right.get("dia_mm")),
            float(spec.get("dia_plus") or 1), float(spec.get("dia_minus") or 1),
        )
        dense_ok = _within(
            float(left.get("spacing_dense_mm")), float(right.get("spacing_dense_mm")),
            float(spec.get("spacing_plus") or 5), float(spec.get("spacing_minus") or 5),
        )
        loose_ok = _within(
            float(left.get("spacing_loose_mm")), float(right.get("spacing_loose_mm")),
            float(spec.get("spacing_plus") or 5), float(spec.get("spacing_minus") or 5),
        )
    except (TypeError, ValueError):
        return False
    return dia_ok and dense_ok and loose_ok


def _as_set(value: Any) -> frozenset[str]:
    if isinstance(value, Mapping):
        tokens: list[str] = []
        for item in value.values():
            if isinstance(item, (list, tuple)):
                tokens.extend(str(part).upper() for part in item)
            else:
                tokens.append(str(item).upper())
        return frozenset(tokens)
    if isinstance(value, (list, tuple)):
        return frozenset(str(item).upper() for item in value)
    return frozenset({str(value).upper()})


def _value(record: Mapping[str, Any]) -> dict[str, Any]:
    raw = record.get("value")
    if not isinstance(raw, Mapping):
        return {}
    payload = raw.get("payload")
    return dict(payload) if isinstance(payload, Mapping) else dict(raw)


def _drawing_member(value: Mapping[str, Any], record: Mapping[str, Any]) -> str:
    from .normalize import normalize_member_id

    for key in ("member_id_norm", "mark", "label", "text", "raw_text"):
        found = value.get(key)
        if found:
            normalized = normalize_member_id(str(found))
            if normalized:
                return normalized["member_id_norm"]
            text = str(found).strip().upper().replace("-", "").replace("_", "")
            if text:
                return text
    title = record.get("title")
    if title:
        normalized = normalize_member_id(str(title))
        if normalized:
            return normalized["member_id_norm"]
    return ""


def _typed_row(
    record: Mapping[str, Any], member: str, param_type: str, value: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "fact_ref": str(record.get("record_id") or record.get("fact_ref") or ""),
        "fact_kind": record.get("fact_kind"),
        "member_id_norm": member,
        "param_type": param_type,
        "value_raw": value.get("value_raw", value.get("value_norm")),
        "value_norm": value.get("value_norm", value.get(param_type)),
        "unit": value.get("unit") or record.get("unit"),
        "drawing_id": _drawing_id(record, value),
        "sheet_ref": (record.get("scope") or {}).get("sheet_ref") if isinstance(record.get("scope"), Mapping) else None,
        "region_id": value.get("region_id"),
        "bbox": value.get("bbox"),
        "storey_id": value.get("storey_id") or record.get("storey_id"),
        "axis_ref": value.get("axis_ref"),
    }


def _drawing_id(record: Mapping[str, Any], value: Mapping[str, Any]) -> str | None:
    scope = record.get("scope") if isinstance(record.get("scope"), Mapping) else {}
    raw = value.get("drawing_id") or scope.get("drawing_ref")
    text = str(raw or "").strip()
    if text.startswith("drawing:"):
        return text.split(":", 1)[1]
    return text or None


def _locate_map(records: list[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for record in records:
        value = _value(record)
        member = _drawing_member(value, record)
        if not member:
            continue
        card = {
            "drawing_id": _drawing_id(record, value),
            "region_id": value.get("region_id"),
            "highlight_query": member,
        }
        found.setdefault(member, {key: item for key, item in card.items() if item})
        found[member].setdefault("highlight_query", member)
    return found


def _any_ground_ref(records: list[Mapping[str, Any]], member: str) -> dict[str, Any] | None:
    for record in records:
        value = _value(record)
        if _drawing_member(value, record) != member:
            continue
        return _ground_ref({
            "fact_ref": record.get("record_id"),
            "fact_kind": record.get("fact_kind"),
            "drawing_id": _drawing_id(record, value),
            "sheet_ref": (record.get("scope") or {}).get("sheet_ref") if isinstance(record.get("scope"), Mapping) else None,
            "region_id": value.get("region_id"),
            "bbox": value.get("bbox"),
        })
    return None


def _ground_ref(row: Mapping[str, Any]) -> dict[str, Any] | None:
    ref = str(row.get("fact_ref") or "").strip()
    if not ref:
        return None
    card = {
        "fact_ref": ref,
        "fact_kind": row.get("fact_kind"),
        "drawing_id": row.get("drawing_id"),
        "sheet_ref": row.get("sheet_ref"),
        "region_id": row.get("region_id"),
        "bbox": row.get("bbox"),
    }
    return {key: value for key, value in card.items() if value not in (None, "", [])}


def _finding_id(plan_ref: str, param_type: str, member: str) -> str:
    return hashlib.sha256(f"{plan_ref}{param_type}{member}".encode("utf-8")).hexdigest()[:16]


def _tolerance_ref(param_type: str, spec: Mapping[str, Any]) -> str:
    mode = str(spec.get("mode") or "exact")
    if mode == "abs_mm":
        plus = spec.get("plus", 5)
        return f"{param_type}.abs_mm±{plus}"
    if mode == "abs_m":
        plus = spec.get("plus", 0.005)
        return f"{param_type}.abs_m±{plus}"
    if mode == "stirrup":
        return f"{param_type}.abs_mm dia±{spec.get('dia_plus', 1)}/spacing±{spec.get('spacing_plus', 5)}"
    if mode == "abs_kN_m2":
        plus = spec.get("plus", 0.1)
        return f"{param_type}.abs_kN_m2±{plus}"
    return f"{param_type}.{mode}"


def _finish_finding(
    finding: CheckFinding,
    plan: Mapping[str, Any] | None,
    drawing: Mapping[str, Any] | None,
) -> CheckFinding:
    align, extra = _align_of(finding.member_id_norm, finding.param_type, plan, drawing)
    finding.align = align
    finding.warnings = list(dict.fromkeys([*finding.warnings, *extra]))
    finding.weaker_side = _weaker_side(finding)
    finding.verdict = _verdict_of(finding)
    finding.severity = _severity_of(finding)
    return finding


def _align_of(
    member: str,
    param_type: str,
    plan: Mapping[str, Any] | None,
    drawing: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[str]]:
    plan_storey = _text((plan or {}).get("storey_id"))
    draw_storey = _text((drawing or {}).get("storey_id"))
    plan_axis = (plan or {}).get("axis_ref")
    draw_axis = (drawing or {}).get("axis_ref")
    warnings: list[str] = []
    storey_ok = bool(plan_storey) and plan_storey == draw_storey
    if plan_storey and draw_storey and plan_storey != draw_storey:
        storey_ok = False
    elif bool(plan_storey) != bool(draw_storey):
        storey_ok = False
    elif not plan_storey and not draw_storey:
        warnings.append("storey_unspecified")
        storey_ok = False
    axis_ok = False
    if plan_axis not in (None, "", []) and draw_axis not in (None, "", []):
        axis_ok = _as_set(plan_axis) == _as_set(draw_axis)
    elif plan_axis not in (None, "", []) or draw_axis not in (None, "", []):
        axis_ok = False
    else:
        warnings.append("axis_unspecified")
        axis_ok = False
    return (
        {
            "complete": storey_ok and axis_ok,
            "storey_id": plan_storey or draw_storey or None,
            "axis_ref": plan_axis if plan_axis not in (None, "", []) else draw_axis,
            "member_id_norm": member,
            "param_type": param_type,
        },
        warnings,
    )


def _weaker_side(finding: CheckFinding) -> str | None:
    if finding.status == "missing_in_plan":
        return "plan"
    if finding.status not in {"deviation", "consistent"}:
        return None
    if finding.status == "consistent":
        return "none"
    plan_norm = (finding.plan_value or {}).get("norm")
    draw_norm = (finding.drawing_value or {}).get("norm")
    spec = {"mode": "exact"}
    left = _to_compare(plan_norm, finding.param_type, spec)
    right = _to_compare(draw_norm, finding.param_type, spec)
    if left is None or right is None:
        return None
    direction = _weaker_direction(finding.param_type, left, right)
    if direction is None:
        return "none"
    return direction


def _weaker_direction(param_type: str, plan: Any, drawing: Any) -> str | None:
    larger_weaker = param_type in LARGER_IS_WEAKER
    if param_type == "concrete_grade":
        left = _grade_number(plan)
        right = _grade_number(drawing)
        if left is None or right is None or left == right:
            return None
        return "plan" if left < right else "drawing"
    if isinstance(plan, list) and isinstance(drawing, list):
        plan_smaller = any(_num(a) < _num(b) for a, b in zip(plan, drawing) if _num(a) is not None and _num(b) is not None)
        plan_larger = any(_num(a) > _num(b) for a, b in zip(plan, drawing) if _num(a) is not None and _num(b) is not None)
        if larger_weaker:
            if plan_larger:
                return "plan"
            if plan_smaller:
                return "drawing"
            return None
        if plan_smaller:
            return "plan"
        if plan_larger:
            return "drawing"
        return None
    left = _num(plan)
    right = _num(drawing)
    if left is None or right is None or left == right:
        return None
    if larger_weaker:
        return "plan" if left > right else "drawing"
    return "plan" if left < right else "drawing"


def _verdict_of(finding: CheckFinding) -> str:
    safety = finding.param_type in SAFETY_PARAM_TYPES
    complete = bool((finding.align or {}).get("complete"))
    unit_unresolved = "unit_unresolved" in finding.warnings
    if unit_unresolved:
        return "insufficient"
    if finding.status == "missing_in_drawing":
        return "insufficient"
    if finding.status == "missing_in_plan":
        return "plan_issue"
    if not complete and safety:
        return "insufficient"
    if finding.status == "deviation":
        if not complete:
            return "unaligned_summary"
        if finding.weaker_side == "plan":
            return "plan_issue"
        if finding.weaker_side == "drawing":
            return "drawing_stronger"
        return "unaligned_summary"
    if finding.status == "consistent":
        if complete:
            return "aligned"
        return "unaligned_summary"
    return "insufficient"


def _severity_of(finding: CheckFinding) -> str | None:
    safety = finding.param_type in SAFETY_PARAM_TYPES
    if finding.verdict == "insufficient":
        return "insufficient"
    if finding.status == "missing_in_plan" and safety:
        return "P0"
    if finding.verdict == "plan_issue" and finding.weaker_side == "plan" and safety:
        return "P0"
    if finding.param_type == "member_mark" and finding.status == "deviation":
        return "P2"
    if finding.status == "deviation" or finding.verdict == "drawing_stronger":
        return "P1"
    if finding.status == "missing_in_plan":
        return "P1"
    return None


def _grade_number(value: Any) -> float | None:
    text = str(value or "").strip().upper()
    if text.startswith("C") and text[1:].isdigit():
        return float(text[1:])
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str:
    return str(value or "").strip()


def _freeze(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
