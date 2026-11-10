"""Read-only product contracts backed by Canonical Ledger revisions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


FACT_STATES = frozenset(
    ("observed", "deterministic", "llm_inference", "conflict", "unknown")
)
READINESS_STATES = frozenset(("ready", "ghost", "blocked"))


@dataclass(frozen=True, slots=True)
class PropertyView:
    property_ref: str
    property_name: str
    value: Any
    fact_state: str
    value_state: str
    value_origin: str
    evidence_refs: tuple[str, ...] = ()
    derivation_ref: str | None = None
    validator_refs: tuple[str, ...] = ()
    alternatives: tuple[Any, ...] = ()
    issue_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.fact_state not in FACT_STATES:
            raise ValueError(f"unsupported fact state: {self.fact_state!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "property_ref": self.property_ref,
            "property_name": self.property_name,
            "value": self.value,
            "fact_state": self.fact_state,
            "value_state": self.value_state,
            "value_origin": self.value_origin,
            "evidence_refs": list(self.evidence_refs),
            "derivation_ref": self.derivation_ref,
            "validator_refs": list(self.validator_refs),
            "alternatives": list(self.alternatives),
            "issue_refs": list(self.issue_refs),
        }


@dataclass(frozen=True, slots=True)
class GovernanceView:
    record_ref: str
    record_type: str
    state: str
    reason_code: str
    description: str
    evidence_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_ref": self.record_ref,
            "record_type": self.record_type,
            "state": self.state,
            "reason_code": self.reason_code,
            "description": self.description,
            "evidence_refs": list(self.evidence_refs),
        }


@dataclass(frozen=True, slots=True)
class RelationView:
    relation_revision_ref: str
    relation_type: str
    source_ref: str
    target_ref: str
    value_origin: str
    evidence_refs: tuple[str, ...] = ()
    derivation_ref: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "relation_revision_ref": self.relation_revision_ref,
            "relation_type": self.relation_type,
            "source_ref": self.source_ref,
            "target_ref": self.target_ref,
            "value_origin": self.value_origin,
            "evidence_refs": list(self.evidence_refs),
            "derivation_ref": self.derivation_ref,
        }


@dataclass(frozen=True, slots=True)
class DocumentView:
    document_binding_ref: str
    role: str
    document_fact_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    issue_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "document_binding_ref": self.document_binding_ref,
            "role": self.role,
            "document_fact_refs": list(self.document_fact_refs),
            "evidence_refs": list(self.evidence_refs),
            "issue_refs": list(self.issue_refs),
        }


@dataclass(frozen=True, slots=True)
class CanonicalObjectView:
    object_revision_ref: str
    stable_key: str
    revision: int
    object_type: str
    properties: tuple[PropertyView, ...]
    geometry_binding_refs: tuple[str, ...]
    documents: tuple[DocumentView, ...]
    relations: tuple[RelationView, ...]
    issues: tuple[GovernanceView, ...]
    decisions: tuple[GovernanceView, ...]
    current: bool = True
    canonical: bool = True
    publication_state: str = "accepted"

    @property
    def document_binding_refs(self) -> tuple[str, ...]:
        return tuple(item.document_binding_ref for item in self.documents)

    def to_dict(self) -> dict[str, Any]:
        return {
            "object_revision_ref": self.object_revision_ref,
            "stable_key": self.stable_key,
            "revision": self.revision,
            "object_type": self.object_type,
            "properties": [item.to_dict() for item in self.properties],
            "geometry_binding_refs": list(self.geometry_binding_refs),
            "document_binding_refs": list(self.document_binding_refs),
            "documents": [item.to_dict() for item in self.documents],
            "relations": [item.to_dict() for item in self.relations],
            "issues": [item.to_dict() for item in self.issues],
            "decisions": [item.to_dict() for item in self.decisions],
            "current": self.current,
            "canonical": self.canonical,
            "publication_state": self.publication_state,
        }


@dataclass(frozen=True, slots=True)
class DraftPreviewView:
    draft_ref: str
    provisional_revision_ref: str | None
    stable_key: str
    object_type: str
    properties: tuple[PropertyView, ...]
    geometry_fact_refs: tuple[str, ...]
    unresolved_slots: tuple[Mapping[str, Any], ...]
    issues: tuple[GovernanceView, ...]
    decisions: tuple[GovernanceView, ...]
    canonical: bool = False
    publication_state: str = "provisional_preview"

    def to_dict(self) -> dict[str, Any]:
        return {
            "draft_ref": self.draft_ref,
            "provisional_revision_ref": self.provisional_revision_ref,
            "stable_key": self.stable_key,
            "object_type": self.object_type,
            "properties": [item.to_dict() for item in self.properties],
            "geometry_fact_refs": list(self.geometry_fact_refs),
            "unresolved_slots": [dict(item) for item in self.unresolved_slots],
            "issues": [item.to_dict() for item in self.issues],
            "decisions": [item.to_dict() for item in self.decisions],
            "canonical": self.canonical,
            "publication_state": self.publication_state,
        }


@dataclass(frozen=True, slots=True)
class ViewDescriptor:
    dimension: str
    readiness: str
    object_revision_ref: str
    geometry_binding_refs: tuple[str, ...]
    ground_geometry_refs: tuple[str, ...]
    reason_codes: tuple[str, ...] = ()
    readiness_evidence: tuple[Mapping[str, Any], ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.dimension not in {"2d", "3d"}:
            raise ValueError("ViewDescriptor dimension must be 2d or 3d")
        if self.readiness not in READINESS_STATES:
            raise ValueError(f"unsupported readiness: {self.readiness!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "dimension": self.dimension,
            "readiness": self.readiness,
            "object_revision_ref": self.object_revision_ref,
            "geometry_binding_refs": list(self.geometry_binding_refs),
            "ground_geometry_refs": list(self.ground_geometry_refs),
            "reason_codes": list(self.reason_codes),
            "readiness_evidence": [dict(item) for item in self.readiness_evidence],
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True, slots=True)
class AnswerFact:
    text: str
    state: str
    subject_ref: str | None = None
    predicate: str | None = None
    value: Any = None
    object_revision_ref: str | None = None
    evidence_refs: tuple[str, ...] = ()
    derivation_refs: tuple[str, ...] = ()
    property_ref: str | None = None
    relation_revision_ref: str | None = None
    issue_ref: str | None = None

    def __post_init__(self) -> None:
        if self.state not in FACT_STATES:
            raise ValueError(f"unsupported fact state: {self.state!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "state": self.state,
            "subject_ref": self.subject_ref,
            "predicate": self.predicate,
            "value": self.value,
            "object_revision_ref": self.object_revision_ref,
            "evidence_refs": list(self.evidence_refs),
            "derivation_refs": list(self.derivation_refs),
            "property_ref": self.property_ref,
            "relation_revision_ref": self.relation_revision_ref,
            "issue_ref": self.issue_ref,
        }


@dataclass(frozen=True, slots=True)
class GroundedAnswer:
    question: str
    facts: tuple[AnswerFact, ...]
    publication_state: str = "publishable"

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "publication_state": self.publication_state,
            "facts": [item.to_dict() for item in self.facts],
        }
