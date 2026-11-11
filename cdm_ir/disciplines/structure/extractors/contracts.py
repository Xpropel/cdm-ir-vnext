"""Shared contracts for structure-domain extraction candidates.

The legacy structure extractors emit several package-specific shapes.  Full
plan review needs a small, source-addressable envelope that every specialist
extractor can publish without pretending that an unresolved value is known.

This module deliberately contains no drawing-specific vocabulary.  A
specialist extractor may put a scalar, range, matrix, reinforcement set, or
rule payload in ``value`` while the comparison layer can still rely on the
same subject, scope, operator, source, confidence, and unresolved fields.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any


CANDIDATE_SCHEMA_VERSION = "structure-extraction-candidate/1.0.0"
COVERAGE_SCHEMA_VERSION = "structure-extraction-coverage/1.0.0"
DETERMINISTIC_CONFIDENCE_THRESHOLD = 0.8

RECORD_KINDS = frozenset({"object", "property", "rule", "relationship", "claim"})
OPERATORS = frozenset({
    "eq",
    "neq",
    "min",
    "max",
    "range",
    "in",
    "not_in",
    "only",
    "except",
    "required",
    "prohibited",
    "reference",
    "exists",
})
MODALITIES = frozenset({
    "observed",
    "required",
    "prohibited",
    "recommended",
    "permitted",
    "preferred",
    "referenced",
    "unclear",
})
COVERAGE_STATUSES = frozenset({
    "complete",
    "partial",
    "unparsed",
    "not_applicable",
    "unsupported",
})
SOURCE_ROLES = frozenset({"drawing", "scheme", "reference", "unknown"})

CANONICAL_PROPERTY_ALIASES = {
    "concrete_strength_grade": "material.concrete.grade",
    "material.concrete_strength": "material.concrete.grade",
    "material.concrete_strength_grade": "material.concrete.grade",
    "impermeability_grade": "durability.impermeability_grade",
    "material.concrete_impermeability": "durability.impermeability_grade",
    "material.concrete_impermeability_grade": "durability.impermeability_grade",
    "nominal_concrete_cover": "durability.concrete_cover",
    "durability.concrete_cover_thickness": "durability.concrete_cover",
    "reinforcement.connection_method": "reinforcement.connection.method",
    "reinforcement.rule.connection_method": "reinforcement.connection.method",
    "reinforcement.anchorage_length": "reinforcement.anchorage",
    "reinforcement.rule.anchorage_length": "reinforcement.anchorage",
    "reinforcement.lap_length": "reinforcement.lap",
    "reinforcement.rule.lap_length": "reinforcement.lap",
}


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def canonical_property(value: Any) -> str:
    """Return the shared comparison key while extractors retain source spelling."""

    token = _clean_text(value)
    return CANONICAL_PROPERTY_ALIASES.get(token, token)


def _unique_text(values: Sequence[Any] | None) -> list[str]:
    return list(dict.fromkeys(_clean_text(value) for value in (values or ()) if _clean_text(value)))


def _jsonable(value: Any) -> Any:
    """Return a stable JSON-compatible value without silently stringifying it."""

    json.dumps(value, ensure_ascii=False, sort_keys=True, default=_reject_non_json)
    return value


def _reject_non_json(value: Any) -> Any:
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def stable_candidate_id(
    extractor_id: str,
    *,
    record_kind: str,
    subject: Mapping[str, Any],
    property_name: str,
    raw_text: str,
    source: Mapping[str, Any],
    statement: Mapping[str, Any] | None = None,
) -> str:
    payload = {
        "extractor_id": _clean_text(extractor_id),
        "record_kind": _clean_text(record_kind),
        "subject": dict(subject),
        "property": _clean_text(property_name),
        "raw_text": _clean_text(raw_text),
        "source": dict(source),
    }
    if statement is not None:
        payload["statement"] = dict(statement)
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    return f"structure-candidate:{_clean_text(extractor_id)}:{digest}"


_STATEMENT_FIELDS = ("operator", "value", "unit", "scope", "conditions", "modality")


def separate_colliding_candidate_ids(candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Re-key only the candidates whose shared id stands for different statements.

    The id hashes where a candidate was read, not what it says, so one table
    row read twice for the same subject and property gives two values one id.
    Members of such a group get an id that also hashes their statement; every
    other id is returned unchanged.
    """

    statements = [{key: item.get(key) for key in _STATEMENT_FIELDS} for item in candidates]
    variants: dict[str, set[str]] = {}
    for item, statement in zip(candidates, statements):
        variants.setdefault(_clean_text(item.get("candidate_id")), set()).add(
            json.dumps(statement, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
    result: list[dict[str, Any]] = []
    for item, statement in zip(candidates, statements):
        record = dict(item)
        candidate_id = _clean_text(record.get("candidate_id"))
        if candidate_id and len(variants[candidate_id]) > 1:
            record["candidate_id"] = stable_candidate_id(
                _clean_text(record.get("extractor_id")),
                record_kind=_clean_text(record.get("record_kind")),
                subject=record.get("subject") or {},
                property_name=_clean_text(record.get("property")),
                raw_text=_clean_text(record.get("raw_text")),
                source=record.get("source") or {},
                statement=statement,
            )
        result.append(record)
    return result


def make_subject(
    object_class: str,
    *,
    object_id: str | None = None,
    object_mark: str | None = None,
    part: str | None = None,
) -> dict[str, Any]:
    subject = {
        "object_class": _clean_text(object_class),
        "object_id": _clean_text(object_id) or None,
        "object_mark": _clean_text(object_mark) or None,
        "part": _clean_text(part) or None,
    }
    if not subject["object_class"]:
        raise ValueError("subject.object_class is required")
    return subject


def make_scope(
    *,
    project_zone: str | None = None,
    storey: str | None = None,
    level: str | None = None,
    elevation: Mapping[str, Any] | None = None,
    axis_refs: Sequence[str] | None = None,
    member_part: str | None = None,
    direction: str | None = None,
    position: str | None = None,
    environment: str | None = None,
    stage: str | None = None,
) -> dict[str, Any]:
    return {
        "project_zone": _clean_text(project_zone) or None,
        "storey": _clean_text(storey) or None,
        "level": _clean_text(level) or None,
        "elevation": dict(elevation or {}) or None,
        "axis_refs": _unique_text(axis_refs),
        "member_part": _clean_text(member_part) or None,
        "direction": _clean_text(direction) or None,
        "position": _clean_text(position) or None,
        "environment": _clean_text(environment) or None,
        "stage": _clean_text(stage) or None,
    }


def make_source(
    *,
    drawing_id: str | None = None,
    drawing_number: str | None = None,
    drawing_title: str | None = None,
    section: str | None = None,
    source_refs: Sequence[str] | None = None,
    bbox: Sequence[float] | None = None,
    handle: str | None = None,
    locator: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    box = None if bbox is None else [float(value) for value in bbox]
    if box is not None and len(box) not in {4, 6}:
        raise ValueError("source.bbox must contain four or six numbers")
    return {
        "drawing_id": _clean_text(drawing_id) or None,
        "drawing_number": _clean_text(drawing_number) or None,
        "drawing_title": _clean_text(drawing_title) or None,
        "section": _clean_text(section) or None,
        "source_refs": _unique_text(source_refs),
        "bbox": box,
        "handle": _clean_text(handle) or None,
        "locator": dict(locator or {}) or None,
    }


def make_candidate(
    extractor_id: str,
    *,
    record_kind: str,
    subject: Mapping[str, Any],
    property_name: str,
    value: Any,
    raw_text: str,
    source: Mapping[str, Any],
    operator: str = "eq",
    unit: str | None = None,
    scope: Mapping[str, Any] | None = None,
    conditions: Sequence[Mapping[str, Any] | str] | None = None,
    modality: str = "observed",
    confidence: float = 1.0,
    unresolved: Sequence[str] | None = None,
    candidate_id: str | None = None,
    source_role: str | None = None,
) -> dict[str, Any]:
    kind = _clean_text(record_kind)
    if kind not in RECORD_KINDS:
        raise ValueError(f"unsupported record_kind: {kind}")
    operation = _clean_text(operator)
    if operation not in OPERATORS:
        raise ValueError(f"unsupported operator: {operation}")
    mode = _clean_text(modality)
    if mode not in MODALITIES:
        raise ValueError(f"unsupported modality: {mode}")
    score = float(confidence)
    if not 0.0 <= score <= 1.0:
        raise ValueError("confidence must be between zero and one")
    subject_payload = dict(subject)
    source_payload = dict(source)
    role = _clean_text(source_role) or (
        "scheme"
        if kind == "claim" or _clean_text(extractor_id).startswith("plan_")
        else "drawing"
    )
    if role not in SOURCE_ROLES:
        raise ValueError(f"unsupported source_role: {role}")
    property_token = _clean_text(property_name)
    if not _clean_text(extractor_id) or not property_token or not _clean_text(raw_text):
        raise ValueError("extractor_id, property_name, and raw_text are required")
    unresolved_items = _unique_text(unresolved)
    if value is None:
        unresolved_items = _unique_text((*unresolved_items, "value:not_extracted"))
    source_refs = source_payload.get("source_refs")
    if not isinstance(source_refs, Sequence) or isinstance(source_refs, (str, bytes)) or not any(
        _clean_text(item) for item in source_refs
    ):
        unresolved_items = _unique_text((*unresolved_items, "source:not_addressable"))
    if score < DETERMINISTIC_CONFIDENCE_THRESHOLD:
        unresolved_items = _unique_text(
            (*unresolved_items, "confidence:below_deterministic_threshold")
        )
    record = {
        "schema_version": CANDIDATE_SCHEMA_VERSION,
        "candidate_id": candidate_id
        or stable_candidate_id(
            extractor_id,
            record_kind=kind,
            subject=subject_payload,
            property_name=property_token,
            raw_text=raw_text,
            source=source_payload,
        ),
        "discipline": "structure",
        "source_role": role,
        "extractor_id": _clean_text(extractor_id),
        "record_kind": kind,
        "subject": subject_payload,
        "property": property_token,
        "operator": operation,
        "value": _jsonable(value),
        "unit": _clean_text(unit) or None,
        "scope": dict(scope or make_scope()),
        "conditions": [dict(item) if isinstance(item, Mapping) else _clean_text(item) for item in (conditions or ())],
        "modality": mode,
        "raw_text": _clean_text(raw_text),
        "source": source_payload,
        "confidence": score,
        "unresolved": unresolved_items,
    }
    validate_candidate(record)
    return record


def validate_candidate(record: Mapping[str, Any]) -> None:
    required = {
        "schema_version",
        "candidate_id",
        "discipline",
        "extractor_id",
        "record_kind",
        "subject",
        "property",
        "operator",
        "value",
        "unit",
        "scope",
        "conditions",
        "modality",
        "raw_text",
        "source",
        "confidence",
        "unresolved",
    }
    missing = sorted(required - set(record))
    if missing:
        raise ValueError(f"candidate missing fields: {missing}")
    if record.get("schema_version") != CANDIDATE_SCHEMA_VERSION:
        raise ValueError("candidate schema_version mismatch")
    if record.get("record_kind") not in RECORD_KINDS:
        raise ValueError("candidate record_kind is not closed")
    if record.get("operator") not in OPERATORS:
        raise ValueError("candidate operator is not closed")
    if record.get("modality") not in MODALITIES:
        raise ValueError("candidate modality is not closed")
    subject = record.get("subject")
    if not isinstance(subject, Mapping) or not _clean_text(subject.get("object_class")):
        raise ValueError("candidate subject.object_class is required")
    source = record.get("source")
    if not isinstance(source, Mapping):
        raise ValueError("candidate source must be an object")
    role = _clean_text(record.get("source_role"))
    if role and role not in SOURCE_ROLES:
        raise ValueError("candidate source_role is not closed")
    unresolved = record.get("unresolved")
    if not isinstance(unresolved, Sequence) or isinstance(unresolved, (str, bytes)):
        raise ValueError("candidate unresolved must be an array")
    try:
        confidence = float(record.get("confidence"))
    except (TypeError, ValueError) as error:
        raise ValueError("candidate confidence must be numeric") from error
    if not 0.0 <= confidence <= 1.0:
        raise ValueError("candidate confidence must be between zero and one")
    if record.get("value") is None and not unresolved:
        raise ValueError("candidate without a value must be unresolved")
    source_refs = source.get("source_refs")
    if (
        not isinstance(source_refs, Sequence)
        or isinstance(source_refs, (str, bytes))
        or not any(_clean_text(item) for item in source_refs)
    ) and not unresolved:
        raise ValueError("candidate without source refs must be unresolved")
    if confidence < DETERMINISTIC_CONFIDENCE_THRESHOLD and not unresolved:
        raise ValueError("low-confidence candidate must be unresolved")
    _jsonable(dict(record))


def make_coverage(
    extractor_id: str,
    *,
    status: str,
    drawing_id: str | None = None,
    region_id: str | None = None,
    object_classes: Sequence[str] | None = None,
    parameter_families: Sequence[str] | None = None,
    candidate_count: int = 0,
    unresolved_count: int = 0,
    evidence_refs: Sequence[str] | None = None,
    notes: Sequence[str] | None = None,
    source_role: str = "drawing",
) -> dict[str, Any]:
    state = _clean_text(status)
    if state not in COVERAGE_STATUSES:
        raise ValueError(f"unsupported coverage status: {state}")
    total = int(candidate_count)
    unresolved_total = int(unresolved_count)
    if total < 0 or unresolved_total < 0 or unresolved_total > total:
        raise ValueError("coverage counts are inconsistent")
    classes = _unique_text(object_classes)
    families = _unique_text(parameter_families)
    refs = _unique_text(evidence_refs)
    note_items = _unique_text(notes)
    role = _clean_text(source_role)
    if role not in SOURCE_ROLES:
        raise ValueError(f"unsupported coverage source_role: {role}")
    missing_complete_requirements: list[str] = []
    if state == "complete":
        if total <= 0:
            missing_complete_requirements.append("candidate_count")
        if unresolved_total:
            missing_complete_requirements.append("unresolved_count")
        if not classes:
            missing_complete_requirements.append("object_classes")
        if not families:
            missing_complete_requirements.append("parameter_families")
        if not refs:
            missing_complete_requirements.append("evidence_refs")
        if not (_clean_text(drawing_id) or _clean_text(region_id)):
            missing_complete_requirements.append("drawing_or_region")
    if missing_complete_requirements:
        state = "partial"
        note_items = _unique_text(
            (
                *note_items,
                "complete_requirements_not_met:"
                + ",".join(missing_complete_requirements),
            )
        )
    record = {
        "schema_version": COVERAGE_SCHEMA_VERSION,
        "extractor_id": _clean_text(extractor_id),
        "discipline": "structure",
        "source_role": role,
        "drawing_id": _clean_text(drawing_id) or None,
        "region_id": _clean_text(region_id) or None,
        "object_classes": classes,
        "parameter_families": families,
        "status": state,
        "candidate_count": total,
        "unresolved_count": unresolved_total,
        "evidence_refs": refs,
        "notes": note_items,
    }
    validate_coverage(record)
    return record


def validate_coverage(record: Mapping[str, Any]) -> None:
    """Validate coverage and fail closed for unsupported ``complete`` claims."""

    if record.get("schema_version") != COVERAGE_SCHEMA_VERSION:
        raise ValueError("coverage schema_version mismatch")
    if record.get("status") not in COVERAGE_STATUSES:
        raise ValueError("coverage status is not closed")
    role = _clean_text(record.get("source_role")) or "drawing"
    if role not in SOURCE_ROLES:
        raise ValueError("coverage source_role is not closed")
    extractor_id = _clean_text(record.get("extractor_id"))
    if not extractor_id:
        raise ValueError("coverage extractor_id is required")
    try:
        total = int(record.get("candidate_count"))
        unresolved_total = int(record.get("unresolved_count"))
    except (TypeError, ValueError) as error:
        raise ValueError("coverage counts must be integers") from error
    if total < 0 or unresolved_total < 0 or unresolved_total > total:
        raise ValueError("coverage counts are inconsistent")
    for key in ("object_classes", "parameter_families", "evidence_refs", "notes"):
        value = record.get(key)
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
            raise ValueError(f"coverage {key} must be an array")
    if record.get("status") == "complete":
        if role != "drawing":
            raise ValueError("complete drawing coverage requires drawing authority")
        if total <= 0:
            raise ValueError("complete coverage requires non-empty candidates")
        if unresolved_total:
            raise ValueError("complete coverage requires zero unresolved candidates")
        if not _unique_text(record.get("object_classes")):
            raise ValueError("complete coverage requires object classes")
        if not _unique_text(record.get("parameter_families")):
            raise ValueError("complete coverage requires parameter families")
        if not _unique_text(record.get("evidence_refs")):
            raise ValueError("complete coverage requires source evidence")
        if not (_clean_text(record.get("drawing_id")) or _clean_text(record.get("region_id"))):
            raise ValueError("complete coverage requires drawing or region scope")
    _jsonable(dict(record))


__all__ = [
    "CANDIDATE_SCHEMA_VERSION",
    "CANONICAL_PROPERTY_ALIASES",
    "COVERAGE_SCHEMA_VERSION",
    "COVERAGE_STATUSES",
    "DETERMINISTIC_CONFIDENCE_THRESHOLD",
    "MODALITIES",
    "OPERATORS",
    "RECORD_KINDS",
    "SOURCE_ROLES",
    "canonical_property",
    "make_candidate",
    "make_coverage",
    "make_scope",
    "make_source",
    "make_subject",
    "separate_colliding_candidate_ids",
    "stable_candidate_id",
    "validate_candidate",
    "validate_coverage",
]
