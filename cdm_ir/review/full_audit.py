"""Model-agnostic full construction-plan review over extracted candidates.

The function in this module does not read CAD or Office files.  It consumes
source-addressable drawing candidates, scheme claims, and honest extraction
coverage records.  Deterministic conflicts are emitted immediately; scope or
semantic uncertainty is queued for a configured model instead of being
misreported as agreement.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from cdm_ir.disciplines.structure.extractors.contracts import (
    CANDIDATE_SCHEMA_VERSION,
    COVERAGE_SCHEMA_VERSION,
    DETERMINISTIC_CONFIDENCE_THRESHOLD,
    canonical_property,
    validate_candidate,
    validate_coverage,
)


FINDING_CLASSES = frozenset({
    "consistent",
    "direct_conflict",
    "missing_in_plan",
    "missing_in_drawing",
    "scope_mismatch",
    "scheme_internal_conflict",
    "unresolved",
})

SAFETY_PROPERTY_PREFIXES = (
    "material.concrete.grade",
    "durability.impermeability_grade",
    "durability.concrete_cover",
    "geometry.section",
    "geometry.thickness",
    "geometry.span",
    "reinforcement.",
    "seismic.",
    "load.",
    "foundation.",
    "temporary.formwork_height",
    "temporary.prop_spacing",
)


def _freeze(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _finding_id(classification: str, *tokens: Any) -> str:
    digest = hashlib.sha256("\x1f".join(_freeze(token) for token in tokens).encode("utf-8")).hexdigest()[:24]
    return f"review-finding:{classification}:{digest}"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _subject_compatible(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    left_class = _text(left.get("object_class"))
    right_class = _text(right.get("object_class"))
    if left_class and right_class and left_class != right_class:
        broad = {left_class, right_class}
        if not (
            broad <= {"structural_member", "beam", "column", "slab", "wall", "foundation"}
            and "structural_member" in broad
        ):
            return False
    for key in ("object_id", "object_mark", "part"):
        left_value = _text(left.get(key))
        right_value = _text(right.get(key))
        if left_value and right_value and left_value.casefold() != right_value.casefold():
            return False
    return True


def _scope_relation(plan: Mapping[str, Any], drawing: Mapping[str, Any]) -> tuple[str, list[str]]:
    warnings: list[str] = []
    declared = 0
    for key in (
        "project_zone",
        "storey",
        "level",
        "member_part",
        "direction",
        "position",
        "environment",
        "stage",
    ):
        left = _text(plan.get(key))
        right = _text(drawing.get(key))
        if left or right:
            declared += 1
        if left and right and left.casefold() != right.casefold():
            return "disjoint", [f"scope_{key}_mismatch"]
        if bool(left) != bool(right):
            warnings.append(f"scope_{key}_one_sided")

    left_axes = {_text(item).upper() for item in (plan.get("axis_refs") or ()) if _text(item)}
    right_axes = {_text(item).upper() for item in (drawing.get("axis_refs") or ()) if _text(item)}
    if left_axes or right_axes:
        declared += 1
        if left_axes and right_axes and left_axes.isdisjoint(right_axes):
            return "disjoint", ["scope_axis_mismatch"]
        if left_axes != right_axes:
            warnings.append("scope_axis_incomplete_or_overlapping")

    elevation_relation = _elevation_relation(plan.get("elevation"), drawing.get("elevation"))
    if elevation_relation != "absent":
        declared += 1
    if elevation_relation == "disjoint":
        return "disjoint", ["scope_elevation_mismatch"]
    if elevation_relation in {"overlap", "unknown"}:
        warnings.append(f"scope_elevation_{elevation_relation}")

    if warnings:
        return "overlap_or_incomplete", warnings
    if declared == 0:
        return "unspecified", ["scope_unspecified"]
    return "aligned", []


def _elevation_relation(left: Any, right: Any) -> str:
    if not isinstance(left, Mapping) and not isinstance(right, Mapping):
        return "absent"
    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        return "unknown"
    left_interval = _interval(left)
    right_interval = _interval(right)
    if left_interval is None or right_interval is None:
        return "unknown"
    l0, l1 = left_interval
    r0, r1 = right_interval
    if l1 < r0 or r1 < l0:
        return "disjoint"
    if l0 == r0 and l1 == r1:
        return "aligned"
    return "overlap"


def _interval(value: Mapping[str, Any]) -> tuple[float, float] | None:
    if value.get("value") is not None:
        try:
            point = float(value["value"])
        except (TypeError, ValueError):
            return None
        return point, point
    try:
        start = float(value["start"]) if value.get("start") is not None else float("-inf")
        end = float(value["end"]) if value.get("end") is not None else float("inf")
    except (TypeError, ValueError):
        return None
    return min(start, end), max(start, end)


def _grade_number(value: Any) -> float | None:
    text = _text(value).upper()
    if len(text) > 1 and text[0] in {"C", "P"}:
        try:
            return float(text[1:])
        except ValueError:
            return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_set(value: Any) -> set[str] | None:
    value = _normalized_payload(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        return {_freeze(item) for item in value}
    if isinstance(value, Mapping):
        for key in ("values", "methods", "grades", "allowed"):
            if isinstance(value.get(key), (list, tuple, set, frozenset)):
                return {_freeze(item) for item in value[key]}
    if value is None:
        return None
    return {_freeze(value)}


_UNIT_SCALE: dict[str, tuple[str, float]] = {
    "mm": ("length", 1.0),
    "cm": ("length", 10.0),
    "m": ("length", 1000.0),
    "n": ("force", 1.0),
    "kn": ("force", 1000.0),
    "kg": ("mass", 1.0),
    "pa": ("pressure", 1.0),
    "kpa": ("pressure", 1000.0),
    "mpa": ("pressure", 1_000_000.0),
    "n/mm²": ("pressure", 1_000_000.0),
    "kn/m²": ("pressure", 1000.0),
    "%": ("ratio_percent", 1.0),
    "count": ("count", 1.0),
    "degree": ("angle_degree", 1.0),
    "g": ("acceleration_g", 1.0),
    "d": ("bar_diameter_multiple", 1.0),
    "day": ("time_day", 1.0),
}


def _normalized_payload(value: Any) -> Any:
    if isinstance(value, Mapping) and "normalized" in value:
        extra = set(value) - {"raw", "normalized", "unit"}
        if not extra:
            return value.get("normalized")
    return value


def _unit_token(value: Any) -> str:
    token = _text(value).lower().replace(" ", "")
    return (
        token.replace("㎡", "m²")
        .replace("m2", "m²")
        .replace("mm2", "mm²")
        .replace("毫米", "mm")
        .replace("厘米", "cm")
        .replace("米", "m")
    )


def _unit_relation(left: Any, right: Any) -> tuple[str, float, float]:
    left_token = _unit_token(left)
    right_token = _unit_token(right)
    if not left_token and not right_token:
        return "aligned", 1.0, 1.0
    if not left_token or not right_token:
        return "unknown", 1.0, 1.0
    if left_token == right_token:
        scale = _UNIT_SCALE.get(left_token, (left_token, 1.0))[1]
        return "aligned", scale, scale
    left_info = _UNIT_SCALE.get(left_token)
    right_info = _UNIT_SCALE.get(right_token)
    if left_info is None or right_info is None:
        return "unknown", 1.0, 1.0
    if left_info[0] != right_info[0]:
        return "incompatible", 1.0, 1.0
    return "convertible", left_info[1], right_info[1]


def _values_relation(
    plan: Mapping[str, Any], drawing: Mapping[str, Any]
) -> tuple[str, list[str]]:
    plan_value = _normalized_payload(plan.get("value"))
    drawing_value = _normalized_payload(drawing.get("value"))
    plan_op = _text(plan.get("operator")) or "eq"
    drawing_op = _text(drawing.get("operator")) or "eq"
    unit_relation, plan_scale, drawing_scale = _unit_relation(
        plan.get("unit"), drawing.get("unit")
    )
    if unit_relation == "incompatible":
        return "unknown", ["unit_incompatible"]
    if unit_relation == "unknown":
        return "unknown", ["unit_unknown_or_one_sided"]
    raw_values_are_comparable = unit_relation == "aligned" and plan_scale == drawing_scale
    if (
        raw_values_are_comparable
        and _freeze(plan_value) == _freeze(drawing_value)
        and plan_op == drawing_op
    ):
        return "compatible", []
    if plan_op in {"in", "only"} or drawing_op in {"in", "only"}:
        left = _as_set(plan_value)
        right = _as_set(drawing_value)
        if left is None or right is None:
            return "unknown", ["set_value_not_comparable"]
        relation = "compatible" if left == right or (plan_op == "in" and left <= right) else "conflict"
        return relation, []
    if plan_op == "prohibited" or drawing_op == "prohibited":
        if (
            raw_values_are_comparable
            and plan_op == drawing_op
            and _freeze(plan_value) == _freeze(drawing_value)
        ):
            return "compatible", []
        relation = (
            "conflict"
            if raw_values_are_comparable and _freeze(plan_value) == _freeze(drawing_value)
            else "unknown"
        )
        return relation, [] if relation == "conflict" else ["prohibition_not_comparable"]
    left_num = _grade_number(plan_value)
    right_num = _grade_number(drawing_value)
    if left_num is not None and right_num is not None:
        left_num *= plan_scale
        right_num *= drawing_scale
        if plan_op == "min":
            return ("compatible" if left_num >= right_num else "conflict"), []
        if plan_op == "max":
            return ("compatible" if left_num <= right_num else "conflict"), []
        if drawing_op == "min":
            return ("compatible" if left_num >= right_num else "conflict"), []
        if drawing_op == "max":
            return ("compatible" if left_num <= right_num else "conflict"), []
        return ("compatible" if left_num == right_num else "conflict"), []
    if plan_op == "eq" and drawing_op == "eq":
        return "conflict", []
    return "unknown", ["operator_or_value_not_comparable"]


def _priority(classification: str, property_name: str) -> str:
    safety = any(property_name.startswith(prefix) for prefix in SAFETY_PROPERTY_PREFIXES)
    if classification == "direct_conflict" and safety:
        return "P0"
    if classification == "missing_in_plan" and safety:
        return "P0"
    if classification in {"direct_conflict", "missing_in_plan", "scope_mismatch", "scheme_internal_conflict"}:
        return "P1"
    return "insufficient"


def _finding(
    classification: str,
    *,
    property_name: str,
    plan: Mapping[str, Any] | None,
    drawing: Mapping[str, Any] | None,
    reason_codes: Sequence[str],
    needs_model_review: bool,
) -> dict[str, Any]:
    subject = (plan or drawing or {}).get("subject") or {}
    scope = (plan or drawing or {}).get("scope") or {}
    return {
        "finding_id": _finding_id(
            classification,
            (plan or {}).get("candidate_id"),
            (drawing or {}).get("candidate_id"),
            property_name,
        ),
        "classification": classification,
        "priority": _priority(classification, property_name),
        "property": property_name,
        "subject": subject,
        "scope": scope,
        "plan_claim": dict(plan) if plan is not None else None,
        "drawing_fact": dict(drawing) if drawing is not None else None,
        "reason_codes": list(dict.fromkeys(_text(item) for item in reason_codes if _text(item))),
        "needs_model_review": bool(needs_model_review),
        "governance": "drawing_ground_truth_governs",
    }


def _coverage_complete(
    coverage: Sequence[Mapping[str, Any]],
    *,
    extractor_id: str | None = None,
    object_class: str | None = None,
    property_name: str | None = None,
    scope: Mapping[str, Any] | None = None,
    drawing_ids: Sequence[str] = (),
    region_ids: Sequence[str] = (),
    minimum_candidate_count: int = 1,
) -> bool:
    property_token = _text(property_name)
    target_drawings = {
        _text(value)
        for value in (
            *drawing_ids,
            *((scope or {}).get(key) for key in ("drawing_id", "drawing_ref", "sheet_ref")),
        )
        if _text(value)
    }
    target_regions = {
        _text(value)
        for value in (
            *region_ids,
            *((scope or {}).get(key) for key in ("region_id", "region_ref")),
        )
        if _text(value)
    }
    if not target_drawings and not target_regions:
        return False

    eligible: list[Mapping[str, Any]] = []
    for item in coverage:
        if item.get("schema_version") != COVERAGE_SCHEMA_VERSION:
            continue
        if item.get("status") != "complete":
            continue
        if extractor_id and _text(item.get("extractor_id")) not in {"", extractor_id}:
            continue
        classes = {_text(value) for value in (item.get("object_classes") or ())}
        families = {_text(value) for value in (item.get("parameter_families") or ())}
        if object_class and object_class not in classes:
            continue
        if property_token and not any(
            property_token == family
            or property_token.startswith(f"{family}.")
            or family.startswith(f"{property_token}.")
            for family in families
        ):
            continue
        eligible.append(item)
    if target_drawings and not all(
        any(_text(item.get("drawing_id")) == target for item in eligible)
        for target in target_drawings
    ):
        return False
    if target_regions and not all(
        any(_text(item.get("region_id")) == target for item in eligible)
        for target in target_regions
    ):
        return False
    return bool(eligible) and sum(int(item.get("candidate_count") or 0) for item in eligible) >= max(
        1, int(minimum_candidate_count)
    )


def _source_role(candidate: Mapping[str, Any]) -> str:
    explicit = _text(candidate.get("source_role"))
    if explicit:
        return explicit
    if candidate.get("record_kind") == "claim" or _text(candidate.get("extractor_id")).startswith("plan_"):
        return "scheme"
    return "drawing"


def _candidate_deterministic_issues(
    candidate: Mapping[str, Any], *, side: str
) -> list[str]:
    issues: list[str] = []
    if candidate.get("value") is None:
        issues.append(f"{side}_value_missing")
    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    refs = source.get("source_refs") if isinstance(source, Mapping) else ()
    if not isinstance(refs, Sequence) or isinstance(refs, (str, bytes)) or not any(
        _text(item) for item in refs
    ):
        issues.append(f"{side}_source_not_addressable")
    try:
        confidence = float(candidate.get("confidence"))
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence < DETERMINISTIC_CONFIDENCE_THRESHOLD:
        issues.append(f"{side}_confidence_below_threshold")
    if candidate.get("unresolved"):
        issues.append(f"{side}_candidate_has_unresolved_fields")
    return issues


def _is_broad_subject(subject: Mapping[str, Any]) -> bool:
    return not _text(subject.get("object_id")) and not _text(subject.get("object_mark"))


def _candidate_drawing_id(candidate: Mapping[str, Any]) -> str:
    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    return _text(source.get("drawing_id"))


def _scheme_internal_conflicts(claims: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for claim in claims:
        key = _freeze({
            "subject": claim.get("subject"),
            "property": claim.get("property"),
            "scope": claim.get("scope"),
        })
        groups.setdefault(key, []).append(claim)
    findings: list[dict[str, Any]] = []
    for rows in groups.values():
        values = {_freeze({"operator": row.get("operator"), "value": row.get("value")}) for row in rows}
        if len(rows) < 2 or len(values) < 2:
            continue
        first = rows[0]
        findings.append({
            **_finding(
                "scheme_internal_conflict",
                property_name=_text(first.get("property")),
                plan=first,
                drawing=None,
                reason_codes=["same_subject_scope_property_multiple_values"],
                needs_model_review=True,
            ),
            "related_plan_claims": [dict(row) for row in rows],
        })
    return findings


def full_plan_review(
    plan_claims: Sequence[Mapping[str, Any]],
    drawing_candidates: Sequence[Mapping[str, Any]],
    *,
    drawing_coverage: Sequence[Mapping[str, Any]] = (),
    plan_coverage_status: str = "partial",
    strict_authority: bool = True,
) -> dict[str, Any]:
    """Review all extracted plan claims against drawing-ground candidates."""

    for item in (*plan_claims, *drawing_candidates):
        if item.get("schema_version") != CANDIDATE_SCHEMA_VERSION:
            raise ValueError("full review requires the common candidate schema")
        validate_candidate(item)
    for item in drawing_coverage:
        validate_coverage(item)
    if strict_authority:
        invalid_plan = [item for item in plan_claims if _source_role(item) != "scheme"]
        invalid_drawing = [item for item in drawing_candidates if _source_role(item) != "drawing"]
        if invalid_plan:
            raise ValueError("plan review input contains a non-scheme claim")
        if invalid_drawing:
            raise ValueError("drawing review input contains a non-drawing candidate")
        invalid_coverage = [
            item for item in drawing_coverage
            if _text(item.get("source_role") or "drawing") != "drawing"
        ]
        if invalid_coverage:
            raise ValueError("drawing review input contains non-drawing coverage")
    findings: list[dict[str, Any]] = []
    used_drawing: set[str] = set()
    for claim in plan_claims:
        property_name = canonical_property(claim.get("property"))
        subject = claim.get("subject") if isinstance(claim.get("subject"), Mapping) else {}
        claim_scope = claim.get("scope") if isinstance(claim.get("scope"), Mapping) else {}
        claim_issues = _candidate_deterministic_issues(claim, side="plan")
        matches = [
            row for row in drawing_candidates
            if canonical_property(row.get("property")) == property_name
            and _subject_compatible(
                subject,
                row.get("subject") if isinstance(row.get("subject"), Mapping) else {},
            )
        ]
        if not matches:
            complete = not claim_issues and _coverage_complete(
                drawing_coverage,
                object_class=_text(subject.get("object_class")),
                property_name=property_name,
                scope=claim_scope,
            )
            findings.append(_finding(
                "missing_in_drawing" if complete else "unresolved",
                property_name=property_name,
                plan=claim,
                drawing=None,
                reason_codes=[
                    "no_same_object_property_drawing_fact",
                    "drawing_coverage_complete" if complete else "drawing_coverage_incomplete",
                    *claim_issues,
                ],
                needs_model_review=not complete,
            ))
            continue

        evaluations: list[dict[str, Any]] = []
        for drawing in matches:
            relation, scope_warnings = _scope_relation(
                claim_scope,
                drawing.get("scope") if isinstance(drawing.get("scope"), Mapping) else {},
            )
            value_relation, value_warnings = _values_relation(claim, drawing)
            issues = [
                *claim_issues,
                *_candidate_deterministic_issues(drawing, side="drawing"),
            ]
            evaluations.append({
                "drawing": drawing,
                "relation": relation,
                "scope_warnings": scope_warnings,
                "value_relation": value_relation,
                "value_warnings": value_warnings,
                "issues": list(dict.fromkeys(issues)),
            })

        applicable = [item for item in evaluations if item["relation"] != "disjoint"]
        for item in applicable:
            used_drawing.add(_text(item["drawing"].get("candidate_id")))
        deterministic_conflicts = [
            item
            for item in applicable
            if item["relation"] == "aligned"
            and item["value_relation"] == "conflict"
            and not item["issues"]
        ]
        deterministic_compatible = [
            item
            for item in applicable
            if item["relation"] == "aligned"
            and item["value_relation"] == "compatible"
            and not item["issues"]
        ]
        ambiguous = [
            item
            for item in applicable
            if item not in deterministic_conflicts and item not in deterministic_compatible
        ]

        if deterministic_conflicts:
            selected = deterministic_conflicts[0]
            classification = "direct_conflict"
            model_review = False
            reasons = ["same_subject_property_scope_mutually_incompatible_value"]
        elif _is_broad_subject(subject):
            selected = (applicable or evaluations)[0]
            drawing_ids = list(dict.fromkeys(
                value
                for item in applicable
                if (value := _candidate_drawing_id(item["drawing"]))
            ))
            candidates_are_drawing_scoped = all(
                _candidate_drawing_id(item["drawing"]) for item in applicable
            )
            complete_collection = candidates_are_drawing_scoped and _coverage_complete(
                drawing_coverage,
                object_class=_text(subject.get("object_class")),
                property_name=property_name,
                scope=claim_scope,
                drawing_ids=drawing_ids,
                minimum_candidate_count=len(applicable),
            )
            if (
                applicable
                and len(deterministic_compatible) == len(applicable)
                and not ambiguous
                and complete_collection
            ):
                classification = "consistent"
                model_review = False
                reasons = ["all_applicable_drawing_objects_have_compatible_values"]
            else:
                classification = "unresolved" if applicable else "scope_mismatch"
                model_review = True
                reasons = [
                    "broad_subject_requires_complete_collection_quantification",
                    *([] if complete_collection else ["drawing_collection_coverage_incomplete"]),
                    *(code for item in ambiguous for code in (
                        *item["scope_warnings"], *item["value_warnings"], *item["issues"]
                    )),
                ]
        elif ambiguous:
            selected = ambiguous[0]
            classification = "unresolved"
            model_review = True
            reasons = [
                "candidate_not_deterministically_comparable",
                *selected["scope_warnings"],
                *selected["value_warnings"],
                *selected["issues"],
            ]
        elif deterministic_compatible:
            selected = deterministic_compatible[0]
            classification = "consistent"
            model_review = False
            reasons = ["same_subject_property_scope_value"]
        else:
            selected = evaluations[0]
            classification = "scope_mismatch"
            model_review = True
            reasons = [
                f"scope_{selected['relation']}",
                *selected["scope_warnings"],
            ]

        finding = _finding(
            classification,
            property_name=property_name,
            plan=claim,
            drawing=selected["drawing"],
            reason_codes=reasons,
            needs_model_review=model_review,
        )
        if len(matches) > 1 or _is_broad_subject(subject):
            finding["related_drawing_facts"] = [dict(item["drawing"]) for item in evaluations]
            finding["quantification"] = {
                "matched": len(evaluations),
                "applicable": len(applicable),
                "compatible": len(deterministic_compatible),
                "conflicting": len(deterministic_conflicts),
                "unresolved": len(ambiguous),
            }
        findings.append(finding)

    if plan_coverage_status == "complete":
        for drawing in drawing_candidates:
            candidate_id = _text(drawing.get("candidate_id"))
            if candidate_id in used_drawing:
                continue
            if drawing.get("modality") not in {"required", "prohibited"} and drawing.get("record_kind") != "rule":
                continue
            issues = _candidate_deterministic_issues(drawing, side="drawing")
            if issues:
                findings.append(_finding(
                    "unresolved",
                    property_name=_text(drawing.get("property")),
                    plan=None,
                    drawing=drawing,
                    reason_codes=["drawing_rule_not_deterministically_publishable", *issues],
                    needs_model_review=True,
                ))
                continue
            findings.append(_finding(
                "missing_in_plan",
                property_name=_text(drawing.get("property")),
                plan=None,
                drawing=drawing,
                reason_codes=["required_drawing_rule_has_no_plan_claim", "plan_coverage_complete"],
                needs_model_review=False,
            ))
    findings.extend(_scheme_internal_conflicts(plan_claims))

    by_id: dict[str, dict[str, Any]] = {}
    for finding in findings:
        by_id.setdefault(_text(finding.get("finding_id")), finding)
    deduped = list(by_id.values())
    counts = Counter(_text(item.get("classification")) for item in deduped)
    priority = Counter(_text(item.get("priority")) for item in deduped)
    return {
        "schema_version": "full-plan-review/1.0.0",
        "governance": "drawing_ground_truth_to_scheme_claim_to_verdict",
        "summary": {
            "finding_count": len(deduped),
            "classification_counts": dict(counts),
            "priority_counts": dict(priority),
            "model_review_count": sum(1 for item in deduped if item.get("needs_model_review")),
            "plan_coverage_status": plan_coverage_status,
            "drawing_coverage_complete_records": sum(
                1 for item in drawing_coverage if item.get("status") == "complete"
            ),
        },
        "findings": deduped,
        "model_review_queue": [
            item["finding_id"] for item in deduped if item.get("needs_model_review")
        ],
        "coverage": {
            "drawing": [dict(item) for item in drawing_coverage],
            "plan_status": plan_coverage_status,
        },
    }


__all__ = ["FINDING_CLASSES", "full_plan_review"]
