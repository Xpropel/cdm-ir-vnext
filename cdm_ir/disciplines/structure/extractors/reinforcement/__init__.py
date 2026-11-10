"""Deterministic, object-first structural reinforcement extractor.

This package is intentionally independent of the legacy LLM-backed
``reading.rebar_notation`` route.  Syntax may be parsed before object ownership is
known, but only explicitly bound specs can be published as structure candidates.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from cdm_ir.disciplines.structure.extractors.contracts import make_coverage

from .binding import (
    EXTRACTOR_ID,
    bind_rebar_specs,
    extraction_candidates,
    rebar_spec_candidate,
)
from .grammar import parse_rebar_text, parse_rebar_texts
from .models import (
    BoundRebarExtraction,
    RebarBindingInput,
    RebarParseResult,
    RebarRule,
    RebarRuleParseResult,
    RebarSpec,
    RuleCondition,
    projection_issues,
)
from .normalization import grade_name, normalize_cad_rebar_text
from .rules import parse_rebar_rule, parse_rebar_rules, rebar_rule_candidate


MANIFEST = {
    "id": EXTRACTOR_ID,
    "title": "结构钢筋确定性提取器",
    "discipline": "structure",
    "grammar_layer": "discipline_notation",
    "grammar_layers": ("discipline_notation", "construction_rules"),
    "depends_on": ("beam_extractor", "column_extractor", "slab_extractor"),
    "consumes": (
        "building_model",
        "annotation_extractor",
        "structure_schedule_row_extractor",
        "structure_general_rules",
    ),
    "emits": "structure_extraction_candidate",
    "emits_artifact": "reinforcement_specs_and_rules",
    "code_paths": (
        "cdm_ir/disciplines/structure/extractors/reinforcement/__init__.py",
    ),
    "in_default_pipeline": False,
    "status": "available",
    "entry": "extract_member_rebar",
}


def extract_member_rebar(
    member_kind: str,
    raw_texts: str | Iterable[str],
    *,
    object_ref: str | None = None,
    member_mark: str | None = None,
    role_hint: str = "unknown",
    position_hint: str = "unknown",
    direction_hint: str = "unknown",
    annotation_ref: str | None = None,
    scope: Mapping[str, Any] | None = None,
    evidence_refs: Iterable[str] = (),
) -> BoundRebarExtraction:
    """Convenience entry point shared by beam/column/slab/wall/foundation/stair."""

    values = (raw_texts,) if isinstance(raw_texts, str) else tuple(raw_texts)
    binding = RebarBindingInput(
        member_kind=member_kind,  # type: ignore[arg-type]
        raw_texts=values,
        object_ref=object_ref,
        member_mark=member_mark,
        role_hint=role_hint,  # type: ignore[arg-type]
        position_hint=position_hint,  # type: ignore[arg-type]
        direction_hint=direction_hint,  # type: ignore[arg-type]
        annotation_ref=annotation_ref,
        scope=dict(scope or {}),
        evidence_refs=tuple(evidence_refs),
    )
    return bind_rebar_specs(binding)


def reinforcement_coverage(
    extraction: BoundRebarExtraction,
    *,
    drawing_id: str | None = None,
    region_id: str | None = None,
    evidence_refs: Iterable[str] = (),
) -> dict[str, Any]:
    """Publish parse/projectability coverage under the shared coverage contract."""

    total = (
        len(extraction.specs)
        + len(extraction.unbound_specs)
        + len(extraction.unparsed_segments)
    )
    unresolved = len(extraction.unbound_specs) + len(extraction.unparsed_segments)
    # This function measures only the supplied binding set; it does not prove
    # that every reinforcing-steel annotation on a drawing was enumerated.
    # Therefore even a fully parsed batch remains partial project coverage.
    status = "unparsed" if total == 0 or extraction.status == "unparsed" else "partial"
    classes = tuple(
        dict.fromkeys(
            str(spec.member_kind)
            for spec in (*extraction.specs, *extraction.unbound_specs)
            if spec.member_kind
        )
    )
    return make_coverage(
        EXTRACTOR_ID,
        status=status,
        drawing_id=drawing_id,
        region_id=region_id,
        object_classes=classes,
        parameter_families=("reinforcement", "reinforcement_rule"),
        candidate_count=total,
        unresolved_count=unresolved,
        evidence_refs=tuple(evidence_refs),
        notes=(
            *extraction.binding_issues,
            "candidate_batch_only_does_not_prove_full_drawing_recall",
        ),
    )


__all__ = [
    "BoundRebarExtraction",
    "EXTRACTOR_ID",
    "MANIFEST",
    "RebarBindingInput",
    "RebarParseResult",
    "RebarRule",
    "RebarRuleParseResult",
    "RebarSpec",
    "RuleCondition",
    "bind_rebar_specs",
    "extract_member_rebar",
    "extraction_candidates",
    "grade_name",
    "normalize_cad_rebar_text",
    "parse_rebar_rule",
    "parse_rebar_rules",
    "parse_rebar_text",
    "parse_rebar_texts",
    "projection_issues",
    "project_semantic_observation",
    "project_semantic_reinforcement",
    "rebar_rule_candidate",
    "rebar_spec_candidate",
    "reinforcement_coverage",
]


def __getattr__(name: str) -> Any:
    if name in {"project_semantic_observation", "project_semantic_reinforcement"}:
        from .projection import (
            project_semantic_observation,
            project_semantic_reinforcement,
        )

        return {
            "project_semantic_observation": project_semantic_observation,
            "project_semantic_reinforcement": project_semantic_reinforcement,
        }[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
