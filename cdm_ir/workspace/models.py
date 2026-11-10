"""Proof-carrying semantic drafts; none of these records are canonical objects."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from cdm_ir.kernel.contracts import (
    RecordOrigin,
    RecordScope,
    RecordStatus,
    common_kwargs,
    normalize_refs,
    record_dict,
)


WORKSPACE_ORIGINS = frozenset((RecordOrigin.CODE, RecordOrigin.LLM, RecordOrigin.HUMAN))


def _check_workspace(origin: RecordOrigin, evidence_refs: tuple[str, ...]) -> None:
    if origin not in WORKSPACE_ORIGINS:
        raise ValueError("Workspace origin must be code, llm, or human")
    if origin is RecordOrigin.LLM and not evidence_refs:
        raise ValueError("LLM workspace records require closed evidence_refs")


def _check_status(status: RecordStatus, expected: RecordStatus) -> None:
    if status is not expected:
        raise ValueError(f"Workspace record status must be {expected.value}")


@dataclass(frozen=True, slots=True)
class PropertyHypothesis:
    stable_key: str
    scope: RecordScope
    subject_ref: str
    property_name: str
    value: Any
    value_state: str
    evidence_refs: tuple[str, ...]
    origin: RecordOrigin
    derivation_ref: str | None = None
    validator_refs: tuple[str, ...] = ()
    alternatives: tuple[Any, ...] = ()
    issue_refs: tuple[str, ...] = ()
    status: RecordStatus = RecordStatus.PROPOSED
    revision: int = 1
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None

    def __post_init__(self) -> None:
        evidence = normalize_refs(self.evidence_refs)
        _check_workspace(self.origin, evidence)
        _check_status(self.status, RecordStatus.PROPOSED)
        object.__setattr__(self, "evidence_refs", evidence)
        object.__setattr__(self, "validator_refs", normalize_refs(self.validator_refs))
        object.__setattr__(self, "issue_refs", normalize_refs(self.issue_refs))
        object.__setattr__(self, "supersedes_refs", normalize_refs(self.supersedes_refs))

    def to_record(self) -> dict[str, Any]:
        return _record(
            self,
            "PropertyHypothesis",
            {
                "subject_ref": self.subject_ref,
                "property_name": self.property_name,
                "value": self.value,
                "value_state": self.value_state,
                "evidence_refs": list(self.evidence_refs),
                "derivation_ref": self.derivation_ref,
                "validator_refs": list(self.validator_refs),
                "alternatives": list(self.alternatives),
                "issue_refs": list(self.issue_refs),
            },
        )

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "PropertyHypothesis":
        return cls(
            **common_kwargs(record),
            subject_ref=str(record["subject_ref"]),
            property_name=str(record["property_name"]),
            value=record.get("value"),
            value_state=str(record["value_state"]),
            evidence_refs=tuple(record.get("evidence_refs") or ()),
            derivation_ref=record.get("derivation_ref"),
            validator_refs=tuple(record.get("validator_refs") or ()),
            alternatives=tuple(record.get("alternatives") or ()),
            issue_refs=tuple(record.get("issue_refs") or ()),
        )


@dataclass(frozen=True, slots=True)
class Claim:
    stable_key: str
    scope: RecordScope
    subject_ref: str
    predicate: str
    value: Any
    basis: str
    evidence_refs: tuple[str, ...]
    origin: RecordOrigin
    derivation_ref: str | None = None
    confidence: float | None = None
    validator_refs: tuple[str, ...] = ()
    issue_refs: tuple[str, ...] = ()
    status: RecordStatus = RecordStatus.PROPOSED
    revision: int = 1
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None

    def __post_init__(self) -> None:
        evidence = normalize_refs(self.evidence_refs)
        _check_workspace(self.origin, evidence)
        _check_status(self.status, RecordStatus.PROPOSED)
        object.__setattr__(self, "evidence_refs", evidence)
        object.__setattr__(self, "validator_refs", normalize_refs(self.validator_refs))
        object.__setattr__(self, "issue_refs", normalize_refs(self.issue_refs))
        object.__setattr__(self, "supersedes_refs", normalize_refs(self.supersedes_refs))

    def to_record(self) -> dict[str, Any]:
        return _record(
            self,
            "Claim",
            {
                "subject_ref": self.subject_ref,
                "predicate": self.predicate,
                "value": self.value,
                "basis": self.basis,
                "evidence_refs": list(self.evidence_refs),
                "derivation_ref": self.derivation_ref,
                "confidence": self.confidence,
                "validator_refs": list(self.validator_refs),
                "issue_refs": list(self.issue_refs),
            },
        )

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "Claim":
        return cls(
            **common_kwargs(record),
            subject_ref=str(record["subject_ref"]),
            predicate=str(record["predicate"]),
            value=record.get("value"),
            basis=str(record["basis"]),
            evidence_refs=tuple(record.get("evidence_refs") or ()),
            derivation_ref=record.get("derivation_ref"),
            confidence=record.get("confidence"),
            validator_refs=tuple(record.get("validator_refs") or ()),
            issue_refs=tuple(record.get("issue_refs") or ()),
        )


@dataclass(frozen=True, slots=True)
class ObjectDraft:
    stable_key: str
    scope: RecordScope
    proposed_object_type: str
    property_hypothesis_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    origin: RecordOrigin
    geometry_fact_refs: tuple[str, ...] = ()
    document_fact_refs: tuple[str, ...] = ()
    relation_draft_refs: tuple[str, ...] = ()
    unresolved_slot_refs: tuple[str, ...] = ()
    assembly_rationale: str = ""
    status: RecordStatus = RecordStatus.PROPOSED
    revision: int = 1
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None

    def __post_init__(self) -> None:
        evidence = normalize_refs(self.evidence_refs)
        _check_workspace(self.origin, evidence)
        _check_status(self.status, RecordStatus.PROPOSED)
        for name in (
            "property_hypothesis_refs",
            "geometry_fact_refs",
            "document_fact_refs",
            "relation_draft_refs",
            "unresolved_slot_refs",
            "supersedes_refs",
        ):
            object.__setattr__(self, name, normalize_refs(getattr(self, name)))
        object.__setattr__(self, "evidence_refs", evidence)

    def to_record(self) -> dict[str, Any]:
        return _record(
            self,
            "ObjectDraft",
            {
                "proposed_object_type": self.proposed_object_type,
                "property_hypothesis_refs": list(self.property_hypothesis_refs),
                "evidence_refs": list(self.evidence_refs),
                "geometry_fact_refs": list(self.geometry_fact_refs),
                "document_fact_refs": list(self.document_fact_refs),
                "relation_draft_refs": list(self.relation_draft_refs),
                "unresolved_slot_refs": list(self.unresolved_slot_refs),
                "assembly_rationale": self.assembly_rationale,
            },
        )

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "ObjectDraft":
        return cls(
            **common_kwargs(record),
            proposed_object_type=str(record["proposed_object_type"]),
            property_hypothesis_refs=tuple(record.get("property_hypothesis_refs") or ()),
            evidence_refs=tuple(record.get("evidence_refs") or ()),
            geometry_fact_refs=tuple(record.get("geometry_fact_refs") or ()),
            document_fact_refs=tuple(record.get("document_fact_refs") or ()),
            relation_draft_refs=tuple(record.get("relation_draft_refs") or ()),
            unresolved_slot_refs=tuple(record.get("unresolved_slot_refs") or ()),
            assembly_rationale=str(record.get("assembly_rationale") or ""),
        )


@dataclass(frozen=True, slots=True)
class RelationDraft:
    stable_key: str
    scope: RecordScope
    relation_type: str
    source_ref: str
    target_ref: str
    evidence_refs: tuple[str, ...]
    origin: RecordOrigin
    rationale: str = ""
    source_role: str = "subject"
    target_role: str = "object"
    derivation_ref: str | None = None
    document_fact_refs: tuple[str, ...] = ()
    validator_refs: tuple[str, ...] = ()
    issue_refs: tuple[str, ...] = ()
    status: RecordStatus = RecordStatus.PROPOSED
    revision: int = 1
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None

    def __post_init__(self) -> None:
        evidence = normalize_refs(self.evidence_refs)
        _check_workspace(self.origin, evidence)
        _check_status(self.status, RecordStatus.PROPOSED)
        if not evidence and not self.derivation_ref:
            raise ValueError("RelationDraft requires evidence_refs or derivation_ref")
        if not self.source_role.strip() or not self.target_role.strip():
            raise ValueError("RelationDraft source_role and target_role are required")
        object.__setattr__(self, "evidence_refs", evidence)
        object.__setattr__(self, "document_fact_refs", normalize_refs(self.document_fact_refs))
        object.__setattr__(self, "validator_refs", normalize_refs(self.validator_refs))
        object.__setattr__(self, "issue_refs", normalize_refs(self.issue_refs))
        object.__setattr__(self, "supersedes_refs", normalize_refs(self.supersedes_refs))

    def to_record(self) -> dict[str, Any]:
        return _record(self, "RelationDraft", {
            "relation_type": self.relation_type,
            "source_ref": self.source_ref,
            "target_ref": self.target_ref,
            "evidence_refs": list(self.evidence_refs),
            "rationale": self.rationale,
            "source_role": self.source_role,
            "target_role": self.target_role,
            "derivation_ref": self.derivation_ref,
            "document_fact_refs": list(self.document_fact_refs),
            "validator_refs": list(self.validator_refs),
            "issue_refs": list(self.issue_refs),
        })

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "RelationDraft":
        return cls(
            **common_kwargs(record),
            relation_type=str(record["relation_type"]),
            source_ref=str(record["source_ref"]),
            target_ref=str(record["target_ref"]),
            evidence_refs=tuple(record.get("evidence_refs") or ()),
            rationale=str(record.get("rationale") or ""),
            source_role=str(record["source_role"]),
            target_role=str(record["target_role"]),
            derivation_ref=record.get("derivation_ref"),
            document_fact_refs=tuple(record.get("document_fact_refs") or ()),
            validator_refs=tuple(record.get("validator_refs") or ()),
            issue_refs=tuple(record.get("issue_refs") or ()),
        )


@dataclass(frozen=True, slots=True)
class UnresolvedSlot:
    stable_key: str
    scope: RecordScope
    subject_ref: str
    slot_name: str
    reason_code: str
    evidence_refs: tuple[str, ...]
    origin: RecordOrigin
    required_for_commit: bool = False
    status: RecordStatus = RecordStatus.UNRESOLVED
    revision: int = 1
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None

    def __post_init__(self) -> None:
        evidence = normalize_refs(self.evidence_refs)
        _check_workspace(self.origin, evidence)
        _check_status(self.status, RecordStatus.UNRESOLVED)
        object.__setattr__(self, "evidence_refs", evidence)
        object.__setattr__(self, "supersedes_refs", normalize_refs(self.supersedes_refs))

    def to_record(self) -> dict[str, Any]:
        return _record(self, "UnresolvedSlot", {
            "subject_ref": self.subject_ref,
            "slot_name": self.slot_name,
            "reason_code": self.reason_code,
            "evidence_refs": list(self.evidence_refs),
            "required_for_commit": self.required_for_commit,
        })

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "UnresolvedSlot":
        return cls(
            **common_kwargs(record),
            subject_ref=str(record["subject_ref"]),
            slot_name=str(record["slot_name"]),
            reason_code=str(record["reason_code"]),
            evidence_refs=tuple(record.get("evidence_refs") or ()),
            required_for_commit=bool(record.get("required_for_commit")),
        )


def _record(value: Any, record_type: str, fields: Mapping[str, Any]) -> dict[str, Any]:
    return record_dict(
        record_type=record_type,
        stable_key=value.stable_key,
        revision=value.revision,
        origin=value.origin,
        status=value.status,
        scope=value.scope,
        supersedes_refs=value.supersedes_refs,
        record_id=value.record_id,
        fields=fields,
    )


MODEL_TYPES = {
    "Claim": Claim,
    "ObjectDraft": ObjectDraft,
    "RelationDraft": RelationDraft,
    "PropertyHypothesis": PropertyHypothesis,
    "UnresolvedSlot": UnresolvedSlot,
}
