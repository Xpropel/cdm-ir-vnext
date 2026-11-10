"""Column candidate -> traceable object projection.

The geometry detector deliberately keeps incomplete column candidates.  This
module turns those candidates into a stable, consumer-friendly shape without
inventing a mark, section or vertical scope.  Missing values are represented
by an explicit status and reason so that projection coverage is not confused
with extraction success.

The functions are pure and independent of a particular drawing package.  File
and manifest writing remains the responsibility of the extractor registry.
"""

from __future__ import annotations

import copy
import re
from collections import Counter
from typing import Any, Iterable, Mapping, Sequence


_SOURCE_RECORD_RE = re.compile(r"^source-record:[^:]+:[^:]+:[^:]+$")
_OCCURRENCE_RE = re.compile(r"^occurrence:")
_RECTANGULAR_SECTION_SYNTAX_RE = re.compile(
    r"(?<!\d)\d{2,5}(?:\.\d+)?\s*[xX×]\s*\d{2,5}(?:\.\d+)?(?!\d)"
)
_CIRCULAR_SECTION_SYNTAX_RE = re.compile(
    r"(?:Φ|φ|%%132)\s*\d{2,5}(?:\.\d+)?",
    re.IGNORECASE,
)
_UNIT_FACTORS_TO_MM = {
    "mm": 1.0,
    "毫米": 1.0,
    "cm": 10.0,
    "厘米": 10.0,
    "m": 1000.0,
    "米": 1000.0,
}


def project_column_candidate(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Return one lossless column projection with explicit field statuses.

    The original candidate fields are retained for existing consumers.  The
    normalized ``column_object_projection`` block is additive and is the
    contract intended for review/indexing code.
    """

    kind = str(candidate.get("candidate_kind") or "").strip().lower()
    if kind != "column":
        raise ValueError(f"expected candidate_kind=column, got {kind or 'missing'}")

    record = copy.deepcopy(dict(candidate))
    marks = _mark_projection(record.get("member_mark_candidates"))
    section = _section_projection(
        record.get("profile_candidate"),
        source_unit=record.get("length_unit"),
    )
    sources, occurrences = _trace_refs(record)
    source = _reference_projection(
        sources,
        missing_reason="no_source_record_reference",
    )
    occurrence = _reference_projection(
        occurrences,
        missing_reason="no_occurrence_reference",
    )
    traceability = _traceability_projection(sources, occurrences)
    scope = _scope_projection(record)

    record["column_object_projection"] = {
        "schema_id": "cdm.column_object_projection/1.0.0",
        "object_ref": str(
            record.get("candidate_group_id")
            or record.get("candidate_id")
            or ""
        )
        or None,
        "mark": marks,
        "section": section,
        "source_refs": sources,
        "occurrence_refs": occurrences,
        "source": source,
        "occurrence": occurrence,
        "traceability": traceability,
        "scope": scope,
        "status": _object_status(marks, section, source, occurrence, scope),
    }
    return record


def project_column_candidates(
    candidates: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Project all column candidates, preserving input order and cardinality."""

    return [
        project_column_candidate(candidate)
        for candidate in candidates
        if str(candidate.get("candidate_kind") or "").strip().lower() == "column"
    ]


def summarize_column_projection(
    projected: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Return coverage counters suitable for a component manifest/report."""

    status_counts: Counter[str] = Counter()
    field_counts: dict[str, Counter[str]] = {
        "mark": Counter(),
        "section": Counter(),
        "source": Counter(),
        "occurrence": Counter(),
        "traceability": Counter(),
        "scope": Counter(),
    }
    drawing_refs: set[str] = set()
    for record in projected:
        projection = record.get("column_object_projection")
        if not isinstance(projection, Mapping):
            status_counts["unresolved"] += 1
            continue
        status_counts[str(projection.get("status") or "unresolved")] += 1
        for field in field_counts:
            value = projection.get(field)
            if isinstance(value, Mapping):
                field_counts[field][str(value.get("status") or "unresolved")] += 1
            else:
                field_counts[field]["unresolved"] += 1
        drawing = _drawing_number(record)
        if drawing:
            drawing_refs.add(drawing)
    return {
        "record_count": len(projected),
        "drawing_count": len(drawing_refs),
        "status_counts": dict(sorted(status_counts.items())),
        "field_status_counts": {
            field: dict(sorted(counts.items()))
            for field, counts in field_counts.items()
        },
    }


def _mark_projection(value: Any) -> dict[str, Any]:
    items = value if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) else ()
    alternatives: list[dict[str, Any]] = []
    seen: set[tuple[str, tuple[str, ...]]] = set()
    for item in items:
        if not isinstance(item, Mapping):
            continue
        raw = str(item.get("value") or "").strip()
        if not raw:
            continue
        refs = _field_evidence_refs(item)
        source_refs = _field_source_refs(item)
        key = (raw.casefold(), tuple(refs))
        if key in seen:
            continue
        seen.add(key)
        alternative = {
            "value": raw,
            "role": str(item.get("role") or "column_mark"),
            "basis": str(item.get("basis") or "unspecified"),
            "confidence": item.get("confidence"),
            "evidence_refs": refs,
            "source_refs": source_refs,
        }
        alternatives.append(alternative)

    unique_values: list[str] = []
    for item in alternatives:
        if item["value"].casefold() not in {value.casefold() for value in unique_values}:
            unique_values.append(item["value"])
    source_refs = list(
        dict.fromkeys(
            ref
            for item in alternatives
            for ref in item.get("source_refs") or ()
        )
    )
    evidence_refs = list(
        dict.fromkeys(
            ref
            for item in alternatives
            for ref in item.get("evidence_refs") or ()
        )
    )
    if len(unique_values) == 1:
        if not source_refs:
            return {
                "status": "unresolved",
                "value": None,
                "unverified_value": unique_values[0],
                "alternatives": alternatives,
                "evidence_refs": evidence_refs,
                "source_refs": [],
                "reason": "member_mark_missing_direct_source_evidence",
            }
        return {
            "status": "resolved",
            "value": unique_values[0],
            "alternatives": alternatives,
            "evidence_refs": evidence_refs,
            "source_refs": source_refs,
            "reason": None,
        }
    if unique_values:
        return {
            "status": "ambiguous",
            "value": None,
            "alternatives": alternatives,
            "evidence_refs": evidence_refs,
            "source_refs": source_refs,
            "reason": "multiple_distinct_member_marks",
        }
    return {
        "status": "unresolved",
        "value": None,
        "alternatives": [],
        "evidence_refs": [],
        "source_refs": [],
        "reason": "no_member_mark_bound_to_column_geometry",
    }


def _section_projection(
    value: Any,
    *,
    source_unit: Any = None,
) -> dict[str, Any]:
    profile = value if isinstance(value, Mapping) else {}
    kind = str(profile.get("kind") or "").strip().lower()
    raw_width = _positive_number(profile.get("width"))
    raw_depth = _positive_number(profile.get("depth"))
    raw_diameter = _positive_number(profile.get("diameter"))
    evidence_refs = _field_evidence_refs(profile)
    direct_source_refs = _field_source_refs(profile)
    unit_factor, unit_basis, verified_source_unit, unit_reason = _section_unit(
        profile,
        source_unit=source_unit,
    )
    width = raw_width * unit_factor if raw_width is not None and unit_factor else None
    depth = raw_depth * unit_factor if raw_depth is not None and unit_factor else None
    diameter = (
        raw_diameter * unit_factor
        if raw_diameter is not None and unit_factor
        else None
    )
    dimensions_complete = (
        diameter is not None
        if kind == "circle"
        else width is not None and depth is not None
    )
    any_dimension = any(
        item is not None for item in (raw_width, raw_depth, raw_diameter)
    )
    if not profile:
        status = "unresolved"
        reason = "no_profile_candidate"
    elif not direct_source_refs:
        status = "unresolved"
        reason = "section_missing_direct_source_evidence"
    elif unit_factor is None:
        status = "unresolved"
        reason = unit_reason or "unverified_section_unit"
    elif not kind:
        status = "partial"
        reason = "profile_shape_missing"
    elif dimensions_complete:
        status = "resolved"
        reason = None
    elif any_dimension or kind:
        status = "partial"
        reason = "profile_missing_required_dimension"
    else:
        status = "unresolved"
        reason = "no_profile_candidate"
    return {
        "status": status,
        "shape": kind or None,
        "width": width,
        "depth": depth,
        "diameter": diameter,
        "unit": "mm" if unit_factor is not None else None,
        "source_unit": verified_source_unit,
        "unit_basis": unit_basis,
        "raw_dimensions": {
            "width": raw_width,
            "depth": raw_depth,
            "diameter": raw_diameter,
        },
        "basis": profile.get("basis"),
        "evidence_refs": evidence_refs,
        "source_refs": direct_source_refs,
        "reason": reason,
    }


def _section_unit(
    profile: Mapping[str, Any],
    *,
    source_unit: Any,
) -> tuple[float | None, str | None, str | None, str | None]:
    profile_unit = _normalise_unit(profile.get("unit"))
    record_unit = _normalise_unit(source_unit)
    if profile_unit and record_unit and profile_unit != record_unit:
        return None, None, None, "conflicting_section_units"
    verified = profile_unit or record_unit
    if verified:
        factor = _UNIT_FACTORS_TO_MM.get(verified)
        if factor is None:
            return None, None, verified, "unsupported_section_unit"
        basis = "profile_unit" if profile_unit else "candidate_source_length_unit"
        return factor, basis, verified, None

    raw_text = " ".join(
        str(profile.get(key) or "")
        for key in ("raw_text", "source_text", "section_text", "notation")
    )
    if _RECTANGULAR_SECTION_SYNTAX_RE.search(raw_text) or _CIRCULAR_SECTION_SYNTAX_RE.search(raw_text):
        return 1.0, "structural_section_dimension_syntax", None, None
    return None, None, None, "unverified_section_unit"


def _scope_projection(record: Mapping[str, Any]) -> dict[str, Any]:
    vertical_raw = record.get("level_scope")
    vertical = copy.deepcopy(dict(vertical_raw)) if isinstance(vertical_raw, Mapping) else {}
    vertical_source_status = str(vertical.get("status") or "unresolved")
    vertical_refs = _field_source_refs(vertical)
    vertical_status = (
        "resolved"
        if vertical_source_status == "resolved" and vertical_refs
        else "unresolved"
    )
    vertical["source_status"] = vertical_source_status
    vertical["source_refs"] = vertical_refs
    vertical["status"] = vertical_status
    vertical.setdefault("status", "unresolved")
    if vertical_status != "resolved":
        vertical["reason"] = vertical.get("reason") or (
            "level_scope_missing_direct_source_evidence"
            if vertical_source_status == "resolved"
            else "no_resolved_level_scope"
        )

    plan_raw = record.get("grid_location_candidate")
    plan = copy.deepcopy(dict(plan_raw)) if isinstance(plan_raw, Mapping) else {}
    plan_source_status = str(plan.get("status") or "unresolved")
    plan_refs = _plan_field_refs(plan)
    plan_status = (
        "resolved"
        if plan_source_status.startswith("resolved") and plan_refs
        else "unresolved"
    )
    plan["source_status"] = plan_source_status
    plan["source_refs"] = plan_refs
    plan["status"] = plan_status
    plan.setdefault("status", "unresolved")
    if plan_status == "unresolved":
        plan["reason"] = plan.get("reason") or (
            "grid_location_missing_direct_axis_or_source_reference"
            if plan_source_status.startswith("resolved")
            else "no_resolved_grid_location"
        )

    vertical_resolved = vertical_status == "resolved"
    plan_resolved = plan_status.startswith("resolved")
    if vertical_resolved and plan_resolved:
        status = "resolved"
    elif vertical_resolved or plan_resolved:
        status = "partial"
    else:
        status = "unresolved"
    return {
        "status": status,
        "drawing_number": _drawing_number(record) or None,
        "sheet_ref": record.get("sheet_ref"),
        "view_ref": record.get("view_ref"),
        "vertical": vertical,
        "plan": plan,
    }


def _traceability_projection(
    sources: Sequence[str], occurrences: Sequence[str]
) -> dict[str, Any]:
    if sources and occurrences:
        status = "resolved"
        reason = None
    elif sources or occurrences:
        status = "partial"
        reason = "source_record_or_occurrence_missing"
    else:
        status = "unresolved"
        reason = "no_source_or_occurrence_reference"
    return {
        "status": status,
        "source_record_ids": list(sources),
        "occurrence_ids": list(occurrences),
        "reason": reason,
    }


def _reference_projection(
    refs: Sequence[str],
    *,
    missing_reason: str,
) -> dict[str, Any]:
    return {
        "status": "resolved" if refs else "unresolved",
        "refs": list(refs),
        "reason": None if refs else missing_reason,
    }


def _trace_refs(record: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    sources: list[str] = []
    occurrences: list[str] = []

    def collect(value: Any) -> None:
        if isinstance(value, Mapping):
            for key in (
                "source_record_id",
                "occurrence_id",
                "source_record_ref",
                "occurrence_ref",
            ):
                collect(value.get(key))
            collect(value.get("evidence_refs"))
            return
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            for item in value:
                collect(item)
            return
        text = str(value or "").strip()
        if _SOURCE_RECORD_RE.match(text):
            sources.append(text)
        elif _OCCURRENCE_RE.match(text):
            occurrences.append(text)

    collect(record.get("source_record_id"))
    collect(record.get("occurrence_id"))
    collect(record.get("geometry_refs"))
    collect(record.get("evidence_refs"))
    collect(record.get("member_mark_candidates"))
    collect(record.get("level_scope"))
    return list(dict.fromkeys(sources)), list(dict.fromkeys(occurrences))


def _object_status(
    mark: Mapping[str, Any],
    section: Mapping[str, Any],
    source: Mapping[str, Any],
    occurrence: Mapping[str, Any],
    scope: Mapping[str, Any],
) -> str:
    states = {
        str(mark.get("status") or "unresolved"),
        str(section.get("status") or "unresolved"),
        str(source.get("status") or "unresolved"),
        str(occurrence.get("status") or "unresolved"),
        str(scope.get("status") or "unresolved"),
    }
    if states == {"resolved"}:
        return "resolved"
    if "ambiguous" in states:
        return "ambiguous"
    if states == {"unresolved"}:
        return "unresolved"
    return "partial"


def _drawing_number(record: Mapping[str, Any]) -> str:
    explicit = str(record.get("drawing_number") or "").strip()
    if explicit:
        return explicit.upper()
    placement = str(record.get("view_placement_ref") or "")
    match = re.search(r":([A-Za-z0-9_-]+):building(?:$|:)", placement)
    if match:
        return match.group(1).upper()
    sheet = str(record.get("sheet_ref") or "")
    if sheet:
        tail = sheet.rsplit("-", 1)[-1]
        if tail and re.fullmatch(r"[A-Za-z0-9_-]+", tail):
            return tail.upper()
    return ""


def _positive_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0.0 else None


def _normalise_unit(value: Any) -> str | None:
    token = str(value or "").strip().lower().replace(" ", "")
    return token or None


def _field_evidence_refs(record: Mapping[str, Any]) -> list[str]:
    refs: list[str] = []
    for key in ("source_record_id", "source_record_ref"):
        ref = str(record.get(key) or "").strip()
        if ref:
            refs.append(ref)
    refs.extend(_ordered_refs(record.get("evidence_refs"), prefix=None))
    return list(dict.fromkeys(refs))


def _field_source_refs(record: Mapping[str, Any]) -> list[str]:
    return [
        ref
        for ref in _field_evidence_refs(record)
        if _SOURCE_RECORD_RE.match(ref)
    ]


def _plan_field_refs(plan: Mapping[str, Any]) -> list[str]:
    refs = _field_source_refs(plan)
    for key in ("intersection_ref", "grid_system_ref"):
        ref = str(plan.get(key) or "").strip()
        if ref:
            refs.append(ref)
    axis_refs = plan.get("axis_refs")
    if isinstance(axis_refs, Sequence) and not isinstance(axis_refs, (str, bytes)):
        refs.extend(str(ref).strip() for ref in axis_refs if str(ref).strip())
    return list(dict.fromkeys(refs))


def _ordered_refs(value: Any, *, prefix: str | None) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    result: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and (prefix is None or text.startswith(prefix)):
            result.append(text)
    return list(dict.fromkeys(result))


__all__ = [
    "project_column_candidate",
    "project_column_candidates",
    "summarize_column_projection",
]
