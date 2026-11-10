"""First-wave playbook: search → extract → optional measure → compose axis."""

from __future__ import annotations

from typing import Any, Mapping

from cdm_ir.capabilities.models import ObjectAssemblySpec, PropertyAssertion
from cdm_ir.harness.contracts import StopReason

from ..playbook import Playbook, PlaybookState, PlaybookStep, PlaybookStop


ASSEMBLY_RATIONALE = (
    "deterministic axis member label is copied from extract.axis_grid GroundFact"
)


def assemble_axis_from_extract(state: PlaybookState) -> ObjectAssemblySpec:
    extract = state.steps.get("extract")
    result = dict(extract.result) if extract is not None else {}
    labels = [str(item) for item in (result.get("labels") or ()) if str(item).strip()]
    count = int(result.get("count") or 0)
    warnings = [str(item) for item in (result.get("warnings") or ())]
    if (
        result.get("status") == "empty"
        or not labels
        or count == 0
        or "no_axis_source_facts" in warnings
    ):
        raise PlaybookStop(
            StopReason.EVIDENCE_INSUFFICIENT,
            "extract.axis_grid produced no axis member labels",
        )
    label = labels[0]
    member_ref = _member_ref_for_label(
        extract.emitted_fact_refs if extract is not None else (),
        label,
        state.resolve_record,
    )
    if member_ref is None:
        raise PlaybookStop(
            StopReason.EVIDENCE_INSUFFICIENT,
            f"no axis_member GroundFact for label {label!r}",
        )
    return ObjectAssemblySpec(
        object_type="axis",
        geometry_fact_refs=(),
        document_fact_refs=(),
        properties=(
            PropertyAssertion(
                property_name="axis_label",
                value=label,
                evidence_refs=(member_ref,),
            ),
        ),
        relation_candidates=(),
        unresolved_slots=(),
        assembly_rationale=ASSEMBLY_RATIONALE,
    )


def _member_ref_for_label(
    emitted: tuple[str, ...],
    label: str,
    resolve_record: Any,
) -> str | None:
    for ref in emitted:
        record = resolve_record(ref)
        if not isinstance(record, Mapping):
            continue
        if str(record.get("fact_kind") or "") != "axis_member":
            continue
        if _record_label(record) == label:
            return ref
    return None


def _record_label(record: Mapping[str, Any]) -> str:
    value = record.get("value")
    if not isinstance(value, Mapping):
        return ""
    payload = value.get("payload") if isinstance(value.get("payload"), Mapping) else value
    found = payload.get("label")
    return str(found).strip() if found is not None else ""


AXIS_GRID_PIPELINE = Playbook(
    playbook_id="axis_grid_pipeline",
    version="1.0.0",
    title="Axis grid to canonical axis",
    default_skill_ids=(
        "constitution.grounded",
        "task.deterministic_axis_grid",
    ),
    allowed_object_types=("axis",),
    steps=(
        PlaybookStep(
            step_id="search",
            kind="capability",
            capability_id="ground.search_text",
            arguments={"text": "$playbook.search_text", "limit": 20},
            on_error="stop",
            admit_emitted=True,
        ),
        PlaybookStep(
            step_id="extract",
            kind="capability",
            capability_id="extract.axis_grid",
            arguments={},
            on_error="stop",
            admit_emitted=True,
        ),
        PlaybookStep(
            step_id="measure",
            kind="capability",
            capability_id="compute.measure_distance",
            arguments={
                "a": "$steps.extract.emitted_fact_refs[0]",
                "b": "$steps.extract.emitted_fact_refs[1]",
            },
            when="$steps.extract.result.count>=2",
            on_error="continue",
            admit_emitted=True,
        ),
        PlaybookStep(
            step_id="compose",
            kind="capability",
            capability_id="workspace.compose",
            arguments="$assemble",
            when="$steps.extract.result.labels",
            on_error="stop",
            admit_emitted=False,
        ),
        PlaybookStep(
            step_id="card",
            kind="capability",
            capability_id="view.object.card",
            arguments={"object_revision_ref": "$commit.canonical_ref"},
            when="$commit.canonical_ref",
            on_error="stop",
            admit_emitted=False,
        ),
    ),
    commit_after="compose",
    assemble=assemble_axis_from_extract,
    default_search_text="1",
    on_empty_extract="stop",
)
