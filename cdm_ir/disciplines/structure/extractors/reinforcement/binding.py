"""Object-first projection and shared-candidate adapters for reinforcement specs."""

from __future__ import annotations

from typing import Any, Mapping

from cdm_ir.disciplines.structure.extractors.contracts import (
    make_candidate,
    make_source,
    make_subject,
)

from .grammar import parse_rebar_texts
from .models import (
    BoundRebarExtraction,
    RebarBindingInput,
    RebarSpec,
    projection_issues,
)


EXTRACTOR_ID = "structure_reinforcement_extractor"


def bind_rebar_specs(
    value: RebarBindingInput | Mapping[str, Any],
) -> BoundRebarExtraction:
    """Parse and project reinforcement only when an explicit owner is supplied."""

    binding = (
        value if isinstance(value, RebarBindingInput) else RebarBindingInput.from_mapping(value)
    )
    results = parse_rebar_texts(
        binding.raw_texts,
        role_hint=binding.role_hint,
        position_hint=binding.position_hint,
        direction_hint=binding.direction_hint,
    )
    parsed = tuple(spec for result in results for spec in result.specs)
    unparsed = tuple(
        segment for result in results for segment in result.unparsed_segments
    )
    refs = tuple(
        dict.fromkeys(
            (
                *binding.evidence_refs,
                *((binding.annotation_ref,) if binding.annotation_ref else ()),
            )
        )
    )
    binding_with_refs = RebarBindingInput(
        member_kind=binding.member_kind,
        raw_texts=binding.raw_texts,
        object_ref=binding.object_ref,
        member_mark=binding.member_mark,
        role_hint=binding.role_hint,
        position_hint=binding.position_hint,
        direction_hint=binding.direction_hint,
        annotation_ref=binding.annotation_ref,
        scope=binding.scope,
        evidence_refs=refs,
    )
    parsed = tuple(item.bound_to(binding_with_refs) for item in parsed)

    binding_issues: list[str] = []
    if not binding.object_ref:
        binding_issues.append("missing_object_ref")
    if not refs:
        binding_issues.append("missing_evidence_ref")
    if binding_issues:
        return BoundRebarExtraction(
            status="unbound" if parsed else "unparsed",
            unbound_specs=parsed,
            unparsed_segments=unparsed,
            binding_issues=tuple(binding_issues),
        )

    specs: list[RebarSpec] = []
    unresolved_specs: list[RebarSpec] = []
    semantic_issues: list[str] = []
    issues_by_index: dict[int, tuple[str, ...]] = {}
    unresolved_groups: set[str] = set()
    for index, item in enumerate(parsed):
        issues = projection_issues(item)
        if issues:
            issues_by_index[index] = issues
            if item.group_id:
                unresolved_groups.add(item.group_id)
            semantic_issues.extend(f"spec:{index}:{issue}" for issue in issues)
    for index, item in enumerate(parsed):
        if index in issues_by_index or item.group_id in unresolved_groups:
            unresolved_specs.append(item)
            if index not in issues_by_index:
                semantic_issues.append(
                    f"spec:{index}:group_contains_unresolved_semantics"
                )
        else:
            specs.append(item)
    if not specs and not unresolved_specs:
        status = "unparsed"
    elif unresolved_specs or unparsed:
        status = "partial"
    else:
        status = "bound"
    return BoundRebarExtraction(
        status=status,
        specs=tuple(specs),
        unbound_specs=tuple(unresolved_specs),
        unparsed_segments=unparsed,
        binding_issues=tuple(dict.fromkeys(semantic_issues)),
    )


def rebar_spec_candidate(
    spec: RebarSpec,
    *,
    source: Mapping[str, Any] | None = None,
    confidence: float = 1.0,
) -> dict[str, Any]:
    """Adapt a bound spec to the common structure candidate contract."""

    issues = projection_issues(spec)
    if issues:
        raise ValueError(
            "reinforcement candidate is unresolved: " + ", ".join(issues)
        )
    source_value = dict(source or make_source(source_refs=spec.evidence_refs))
    source_value["source_refs"] = list(
        dict.fromkeys(
            (
                *(source_value.get("source_refs") or ()),
                *spec.evidence_refs,
            )
        )
    )
    value = {
        "grade": spec.grade,
        "count": spec.count,
        "diameter_mm": spec.diameter_mm,
        "spacing_mm": spec.spacing_mm,
        "spacing_dense_mm": spec.spacing_dense_mm,
        "spacing_normal_mm": spec.spacing_normal_mm,
        "legs": spec.legs,
        "layers": list(spec.layers),
        "rank": spec.rank,
        "role": spec.role,
        "position": spec.position,
        "direction": spec.direction,
        "group_id": spec.group_id,
    }
    property_name = (
        "reinforcement.stirrup" if spec.is_stirrup else f"reinforcement.{spec.role}"
    )
    return make_candidate(
        EXTRACTOR_ID,
        record_kind="property",
        subject=make_subject(
            str(spec.member_kind),
            object_id=spec.object_ref,
            object_mark=spec.member_mark,
            part=spec.position if spec.position != "unknown" else None,
        ),
        property_name=property_name,
        value=value,
        raw_text=spec.raw_text,
        source=source_value,
        scope=dict(spec.scope),
        modality="observed",
        confidence=confidence,
    )


def extraction_candidates(
    extraction: BoundRebarExtraction,
    *,
    source: Mapping[str, Any] | None = None,
    confidence: float = 1.0,
) -> tuple[dict[str, Any], ...]:
    """Publish only the projectable side of a binding result."""

    return tuple(
        rebar_spec_candidate(item, source=source, confidence=confidence)
        for item in extraction.specs
    )


__all__ = [
    "EXTRACTOR_ID",
    "bind_rebar_specs",
    "extraction_candidates",
    "rebar_spec_candidate",
]
