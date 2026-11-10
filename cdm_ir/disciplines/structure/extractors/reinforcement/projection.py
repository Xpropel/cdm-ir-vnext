"""Project existing document semantics into evidence-gated rebar candidates.

This adapter consumes records shaped like ``documents/semantic_observations.jsonl``.
It does not search geometry, join a schedule to a nearby plan member, or create a
building instance.  The semantic observation itself is the explicit type/schedule
subject and its ``observation_id`` remains the object reference.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from cdm_ir.disciplines.structure.extractors.contracts import make_coverage, make_source

from .binding import EXTRACTOR_ID, extraction_candidates
from .models import BoundRebarExtraction
from . import extract_member_rebar


SEMANTIC_PROJECTION_ID = f"{EXTRACTOR_ID}.semantic_projection"


@dataclass(frozen=True)
class _FieldMeaning:
    role: str
    position: str = "unknown"
    direction: str = "unknown"


_OBJECT_TYPES: dict[str, str] = {
    "BeamTypeObservation": "beam",
    "BeamScheduleObservation": "beam",
    "BeamScheduleRowObservation": "beam",
    "BeamSemanticObservation": "beam",
    "BeamReinforcementObservation": "beam",
    "ColumnTypeObservation": "column",
    "ColumnScheduleObservation": "column",
    "ColumnScheduleRowObservation": "column",
    "ColumnSemanticObservation": "column",
    "ColumnReinforcementObservation": "column",
    "SlabTypeObservation": "slab",
    "SlabScheduleObservation": "slab",
    "SlabScheduleRowObservation": "slab",
    "SlabSemanticObservation": "slab",
    "SlabReinforcementObservation": "slab",
    "WallTypeObservation": "wall",
    "WallScheduleObservation": "wall",
    "WallScheduleRowObservation": "wall",
    "WallSemanticObservation": "wall",
    "WallReinforcementObservation": "wall",
    "FoundationTypeObservation": "foundation",
    "FoundationScheduleObservation": "foundation",
    "FoundationScheduleRowObservation": "foundation",
    "FoundationSemanticObservation": "foundation",
    "FoundationReinforcementObservation": "foundation",
    "StairTypeObservation": "stair",
    "StairScheduleObservation": "stair",
    "StairScheduleRowObservation": "stair",
    "StairSemanticObservation": "stair",
    "StairReinforcementObservation": "stair",
}

_COMMON_FIELDS: dict[str, _FieldMeaning] = {
    "longitudinal_raw": _FieldMeaning("longitudinal"),
    "longitudinal_text": _FieldMeaning("longitudinal"),
    "longitudinal_bars_raw": _FieldMeaning("longitudinal"),
    "stirrup_raw": _FieldMeaning("stirrup"),
    "stirrup_text": _FieldMeaning("stirrup"),
    "stirrups_raw": _FieldMeaning("stirrup"),
    "hoop_reinforcement_raw": _FieldMeaning("stirrup"),
    "tie_bars_raw": _FieldMeaning("tie"),
    "additional_bars_raw": _FieldMeaning("additional"),
}

_MEMBER_FIELDS: dict[str, dict[str, _FieldMeaning]] = {
    "beam": {
        "top_bars_raw": _FieldMeaning("longitudinal", "top"),
        "top_bars_text": _FieldMeaning("longitudinal", "top"),
        "bottom_bars_raw": _FieldMeaning("longitudinal", "bottom"),
        "bottom_bars_text": _FieldMeaning("longitudinal", "bottom"),
        "left_support_bars_raw": _FieldMeaning("negative", "left_support"),
        "right_support_bars_raw": _FieldMeaning("negative", "right_support"),
        "support_bars_raw": _FieldMeaning("negative", "support"),
        "midspan_bars_raw": _FieldMeaning("longitudinal", "midspan"),
        "erection_bars_raw": _FieldMeaning("erection", "top"),
        # G/N in the value determines construction versus torsion semantics.
        "side_bars_raw": _FieldMeaning("unknown", "side"),
    },
    "column": {
        "corner_bars_raw": _FieldMeaning("longitudinal"),
        "b_side_middle_bars_raw": _FieldMeaning("longitudinal"),
        "h_side_middle_bars_raw": _FieldMeaning("longitudinal"),
        "all_longitudinal_bars_raw": _FieldMeaning("longitudinal"),
    },
    "slab": {
        "top_x_bars_raw": _FieldMeaning("longitudinal", "top", "x"),
        "top_y_bars_raw": _FieldMeaning("longitudinal", "top", "y"),
        "bottom_x_bars_raw": _FieldMeaning("longitudinal", "bottom", "x"),
        "bottom_y_bars_raw": _FieldMeaning("longitudinal", "bottom", "y"),
        "x_top_bars_raw": _FieldMeaning("longitudinal", "top", "x"),
        "y_top_bars_raw": _FieldMeaning("longitudinal", "top", "y"),
        "x_bottom_bars_raw": _FieldMeaning("longitudinal", "bottom", "x"),
        "y_bottom_bars_raw": _FieldMeaning("longitudinal", "bottom", "y"),
        "distribution_x_bars_raw": _FieldMeaning("distribution", "unknown", "x"),
        "distribution_y_bars_raw": _FieldMeaning("distribution", "unknown", "y"),
    },
    "wall": {
        "inner_horizontal_bars_raw": _FieldMeaning("longitudinal", "inner", "horizontal"),
        "outer_horizontal_bars_raw": _FieldMeaning("longitudinal", "outer", "horizontal"),
        "inner_vertical_bars_raw": _FieldMeaning("longitudinal", "inner", "vertical"),
        "outer_vertical_bars_raw": _FieldMeaning("longitudinal", "outer", "vertical"),
        "horizontal_bars_raw": _FieldMeaning("longitudinal", "unknown", "horizontal"),
        "vertical_bars_raw": _FieldMeaning("longitudinal", "unknown", "vertical"),
    },
    "foundation": {
        "top_x_bars_raw": _FieldMeaning("longitudinal", "top", "x"),
        "top_y_bars_raw": _FieldMeaning("longitudinal", "top", "y"),
        "bottom_x_bars_raw": _FieldMeaning("longitudinal", "bottom", "x"),
        "bottom_y_bars_raw": _FieldMeaning("longitudinal", "bottom", "y"),
        "x_top_bars_raw": _FieldMeaning("longitudinal", "top", "x"),
        "y_top_bars_raw": _FieldMeaning("longitudinal", "top", "y"),
        "x_bottom_bars_raw": _FieldMeaning("longitudinal", "bottom", "x"),
        "y_bottom_bars_raw": _FieldMeaning("longitudinal", "bottom", "y"),
    },
    "stair": {
        "top_bars_raw": _FieldMeaning("longitudinal", "top"),
        "bottom_bars_raw": _FieldMeaning("longitudinal", "bottom"),
        "distribution_bars_raw": _FieldMeaning("distribution", "unknown"),
    },
}


def project_semantic_reinforcement(
    records: Mapping[str, Any] | Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Project explicit schedule/semantic reinforcement fields.

    The result always reports ``coverage.status=partial``.  These observations are
    schedule/type subjects and do not prove that every plan instance or every
    reinforcement field in a drawing has been extracted.
    """

    rows = (records,) if isinstance(records, Mapping) else tuple(records)
    candidates: list[dict[str, Any]] = []
    bindings: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    object_classes: list[str] = []
    all_evidence_refs: list[str] = []

    for record in rows:
        object_type = _text(record.get("object_type"))
        member_kind = _OBJECT_TYPES.get(object_type)
        if member_kind is None:
            # Non-reinforcement document semantics (for example ScopeRuleObservation)
            # are outside this specialist adapter, not failed reinforcement rows.
            continue
        object_classes.append(member_kind)
        observation_id = _text(record.get("observation_id"))
        member_mark = _text(record.get("member_mark"))
        evidence_refs, handles = _source_identity(record.get("source_refs"))
        all_evidence_refs.extend(evidence_refs)

        missing = [
            name
            for name, present in (
                ("observation_id", observation_id),
                ("member_mark", member_mark),
                ("source_refs", evidence_refs),
            )
            if not present
        ]
        if missing:
            unresolved.append(
                _unresolved_record(
                    record,
                    member_kind=member_kind,
                    field_name=None,
                    raw_text=None,
                    reasons=tuple(f"missing_{name}" for name in missing),
                )
            )
            continue

        reinforcement = record.get("reinforcement")
        if not isinstance(reinforcement, Mapping):
            unresolved.append(
                _unresolved_record(
                    record,
                    member_kind=member_kind,
                    field_name=None,
                    raw_text=None,
                    reasons=("missing_reinforcement_mapping",),
                )
            )
            continue

        meanings = {**_COMMON_FIELDS, **_MEMBER_FIELDS[member_kind]}
        source = _candidate_source(record, evidence_refs, handles)
        saw_value = False
        for field_name, raw_value in reinforcement.items():
            raw_text = _text(raw_value)
            if not raw_text:
                continue
            saw_value = True
            meaning = meanings.get(str(field_name))
            if meaning is None:
                unresolved.append(
                    _unresolved_record(
                        record,
                        member_kind=member_kind,
                        field_name=str(field_name),
                        raw_text=raw_text,
                        reasons=("field_semantics_unknown",),
                    )
                )
                continue

            extraction = extract_member_rebar(
                member_kind,
                raw_text,
                object_ref=observation_id,
                member_mark=member_mark,
                role_hint=meaning.role,
                position_hint=meaning.position,
                direction_hint=meaning.direction,
                scope=_semantic_scope(record),
                evidence_refs=evidence_refs,
            )
            emitted = extraction_candidates(extraction, source=source)
            candidates.extend(emitted)
            bindings.append(
                _binding_record(
                    record,
                    member_kind=member_kind,
                    field_name=str(field_name),
                    raw_text=raw_text,
                    extraction=extraction,
                    candidate_ids=tuple(item["candidate_id"] for item in emitted),
                )
            )
            if extraction.unbound_specs or extraction.unparsed_segments:
                reasons = tuple(extraction.binding_issues) or (
                    "notation_unparsed",
                )
                unresolved.append(
                    _unresolved_record(
                        record,
                        member_kind=member_kind,
                        field_name=str(field_name),
                        raw_text=raw_text,
                        reasons=reasons,
                        unparsed_segments=extraction.unparsed_segments,
                    )
                )
        if not saw_value:
            unresolved.append(
                _unresolved_record(
                    record,
                    member_kind=member_kind,
                    field_name=None,
                    raw_text=None,
                    reasons=("no_named_reinforcement_values",),
                )
            )

    total = len(candidates) + len(unresolved)
    coverage = make_coverage(
        SEMANTIC_PROJECTION_ID,
        status="partial",
        object_classes=tuple(dict.fromkeys(object_classes)),
        parameter_families=("reinforcement",),
        candidate_count=total,
        unresolved_count=len(unresolved),
        evidence_refs=tuple(dict.fromkeys(all_evidence_refs)),
        notes=(
            "schedule_semantics_do_not_establish_plan_instance_completeness",
            "no_nearest_host_inference",
        ),
    )
    return {
        "candidates": candidates,
        "coverage": coverage,
        "bindings": bindings,
        "unresolved": unresolved,
    }


def project_semantic_observation(record: Mapping[str, Any]) -> dict[str, Any]:
    """Single-record convenience wrapper for specialist projection registries."""

    return project_semantic_reinforcement(record)


def _candidate_source(
    record: Mapping[str, Any],
    evidence_refs: tuple[str, ...],
    handles: tuple[str, ...],
) -> dict[str, Any]:
    context = record.get("document_context")
    context = context if isinstance(context, Mapping) else {}
    return make_source(
        drawing_id=_text(context.get("sheet_ref")),
        drawing_number=_text(context.get("drawing_number")),
        section=_text(context.get("region_ref")),
        source_refs=evidence_refs,
        handle=handles[0] if handles else None,
        locator={
            "observation_id": _text(record.get("observation_id")),
            "row_index": context.get("row_index"),
            "table_ref": _text(record.get("table_ref")) or None,
        },
    )


def _semantic_scope(record: Mapping[str, Any]) -> dict[str, Any]:
    context = record.get("document_context")
    context = context if isinstance(context, Mapping) else {}
    return {
        "level": _text(record.get("scope_raw")) or None,
        "region_ref": _text(context.get("region_ref")) or None,
        "view_ref": _text(context.get("view_ref")) or None,
    }


def _source_identity(value: Any) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if isinstance(value, Mapping):
        values = (value,)
    elif isinstance(value, (str, bytes)):
        values = (value,)
    elif not isinstance(value, Iterable):
        values = ()
    else:
        values = tuple(value)
    refs: list[str] = []
    handles: list[str] = []
    for item in values:
        if isinstance(item, Mapping):
            source_id = _text(item.get("source_record_id"))
            handle = _text(item.get("handle"))
            if source_id:
                refs.append(source_id)
            elif handle:
                refs.append(f"cad-handle:{handle}")
            if handle:
                handles.append(handle)
        else:
            text = _text(item)
            if text:
                refs.append(text)
    return tuple(dict.fromkeys(refs)), tuple(dict.fromkeys(handles))


def _binding_record(
    record: Mapping[str, Any],
    *,
    member_kind: str,
    field_name: str,
    raw_text: str,
    extraction: BoundRebarExtraction,
    candidate_ids: tuple[str, ...],
) -> dict[str, Any]:
    return {
        "observation_id": _text(record.get("observation_id")),
        "object_ref": _text(record.get("observation_id")),
        "object_type": _text(record.get("object_type")),
        "member_kind": member_kind,
        "member_mark": _text(record.get("member_mark")),
        "field": field_name,
        "raw_text": raw_text,
        "status": extraction.status,
        "candidate_ids": list(candidate_ids),
        "unresolved_count": len(extraction.unbound_specs)
        + len(extraction.unparsed_segments),
        "issues": list(extraction.binding_issues),
    }


def _unresolved_record(
    record: Mapping[str, Any],
    *,
    member_kind: str,
    field_name: str | None,
    raw_text: str | None,
    reasons: tuple[str, ...],
    unparsed_segments: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "observation_id": _text(record.get("observation_id")) or None,
        "object_type": _text(record.get("object_type")) or None,
        "member_kind": member_kind,
        "member_mark": _text(record.get("member_mark")) or None,
        "field": field_name,
        "raw_text": raw_text,
        "reasons": list(dict.fromkeys(reasons)),
        "unparsed_segments": list(unparsed_segments),
    }


def _text(value: Any) -> str:
    return str(value or "").strip()


__all__ = [
    "SEMANTIC_PROJECTION_ID",
    "project_semantic_observation",
    "project_semantic_reinforcement",
]
