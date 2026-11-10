"""Canonical revisions written exclusively by a Commit Engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, TypeVar

from cdm_ir.kernel.contracts import (
    RecordOrigin,
    RecordScope,
    RecordStatus,
    common_kwargs,
    normalize_refs,
    record_dict,
)


_RevisionT = TypeVar("_RevisionT")


def revision_precedence(item: Any) -> tuple[int, str, str]:
    """Deterministic order for latest-accepted: revision, then receipt, then record_id."""
    record_id = str(getattr(item, "record_id", None) or "")
    if not record_id:
        to_record = getattr(item, "to_record", None)
        if callable(to_record):
            try:
                record_id = str((to_record() or {}).get("record_id") or "")
            except Exception:
                record_id = ""
    return (
        int(getattr(item, "revision", 0) or 0),
        str(getattr(item, "commit_receipt_ref", None) or ""),
        record_id,
    )


def pick_latest_revision(items: Iterable[_RevisionT]) -> _RevisionT | None:
    """Pick one latest revision. Same revision number → highest receipt/record_id."""
    chosen: _RevisionT | None = None
    chosen_key: tuple[int, str, str] | None = None
    for item in items:
        key = revision_precedence(item)
        if chosen is None or chosen_key is None or key > chosen_key:
            chosen = item
            chosen_key = key
    return chosen


def _check_commit(origin: RecordOrigin, status: RecordStatus) -> None:
    if origin is not RecordOrigin.COMMIT or status not in {
        RecordStatus.COMMITTED, RecordStatus.PROVISIONAL
    }:
        raise ValueError("Canonical Ledger records must be committed or provisional Commit output")


@dataclass(frozen=True, slots=True)
class PropertyRevision:
    stable_key: str
    scope: RecordScope
    subject_ref: str
    property_name: str
    value: Any
    value_state: str
    value_origin: str
    evidence_refs: tuple[str, ...]
    validator_refs: tuple[str, ...]
    origin: RecordOrigin = RecordOrigin.COMMIT
    status: RecordStatus = RecordStatus.COMMITTED
    revision: int = 1
    derivation_ref: str | None = None
    claim_refs: tuple[str, ...] = ()
    alternatives: tuple[Any, ...] = ()
    issue_refs: tuple[str, ...] = ()
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None
    commit_receipt_ref: str | None = None

    def __post_init__(self) -> None:
        _check_commit(self.origin, self.status)
        if not self.evidence_refs and not self.derivation_ref:
            raise ValueError("Canonical property requires evidence_refs or derivation_ref")
        for name in (
            "evidence_refs", "validator_refs", "claim_refs", "issue_refs", "supersedes_refs"
        ):
            object.__setattr__(self, name, normalize_refs(getattr(self, name)))

    def to_record(self) -> dict[str, Any]:
        return _record(self, "PropertyRevision", {
            "subject_ref": self.subject_ref,
            "property_name": self.property_name,
            "value": self.value,
            "value_state": self.value_state,
            "value_origin": self.value_origin,
            "evidence_refs": list(self.evidence_refs),
            "derivation_ref": self.derivation_ref,
            "claim_refs": list(self.claim_refs),
            "validator_refs": list(self.validator_refs),
            "alternatives": list(self.alternatives),
            "issue_refs": list(self.issue_refs),
            "commit_receipt_ref": self.commit_receipt_ref,
        })

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "PropertyRevision":
        return cls(
            **common_kwargs(record),
            subject_ref=str(record["subject_ref"]),
            property_name=str(record["property_name"]),
            value=record.get("value"),
            value_state=str(record["value_state"]),
            value_origin=str(record["value_origin"]),
            evidence_refs=tuple(record.get("evidence_refs") or ()),
            derivation_ref=record.get("derivation_ref"),
            claim_refs=tuple(record.get("claim_refs") or ()),
            validator_refs=tuple(record.get("validator_refs") or ()),
            alternatives=tuple(record.get("alternatives") or ()),
            issue_refs=tuple(record.get("issue_refs") or ()),
            commit_receipt_ref=record.get("commit_receipt_ref"),
        )


@dataclass(frozen=True, slots=True)
class GeometryBinding:
    stable_key: str
    scope: RecordScope
    subject_ref: str
    geometry_fact_refs: tuple[str, ...]
    coordinate_system_ref: str
    validator_refs: tuple[str, ...]
    origin: RecordOrigin = RecordOrigin.COMMIT
    status: RecordStatus = RecordStatus.COMMITTED
    revision: int = 1
    derivation_ref: str | None = None
    issue_refs: tuple[str, ...] = ()
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None
    commit_receipt_ref: str | None = None

    def __post_init__(self) -> None:
        _check_commit(self.origin, self.status)
        if not self.geometry_fact_refs:
            raise ValueError("GeometryBinding must reference existing Ground geometry")
        for name in ("geometry_fact_refs", "validator_refs", "issue_refs", "supersedes_refs"):
            object.__setattr__(self, name, normalize_refs(getattr(self, name)))

    def to_record(self) -> dict[str, Any]:
        return _record(self, "GeometryBinding", {
            "subject_ref": self.subject_ref,
            "geometry_fact_refs": list(self.geometry_fact_refs),
            "coordinate_system_ref": self.coordinate_system_ref,
            "derivation_ref": self.derivation_ref,
            "validator_refs": list(self.validator_refs),
            "issue_refs": list(self.issue_refs),
            "commit_receipt_ref": self.commit_receipt_ref,
        })

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "GeometryBinding":
        return cls(
            **common_kwargs(record),
            subject_ref=str(record["subject_ref"]),
            geometry_fact_refs=tuple(record.get("geometry_fact_refs") or ()),
            coordinate_system_ref=str(record["coordinate_system_ref"]),
            derivation_ref=record.get("derivation_ref"),
            validator_refs=tuple(record.get("validator_refs") or ()),
            issue_refs=tuple(record.get("issue_refs") or ()),
            commit_receipt_ref=record.get("commit_receipt_ref"),
        )


@dataclass(frozen=True, slots=True)
class DocumentBinding:
    stable_key: str
    scope: RecordScope
    subject_ref: str
    document_fact_refs: tuple[str, ...]
    role: str
    evidence_refs: tuple[str, ...]
    validator_refs: tuple[str, ...]
    origin: RecordOrigin = RecordOrigin.COMMIT
    status: RecordStatus = RecordStatus.COMMITTED
    revision: int = 1
    issue_refs: tuple[str, ...] = ()
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None
    source_draft_refs: tuple[str, ...] = ()
    decision_refs: tuple[str, ...] = ()
    derivation_ref: str | None = None
    commit_receipt_ref: str | None = None

    def __post_init__(self) -> None:
        _check_commit(self.origin, self.status)
        if not self.document_fact_refs:
            raise ValueError("DocumentBinding requires document_fact_refs")
        if not self.evidence_refs and not self.derivation_ref:
            raise ValueError("DocumentBinding requires evidence_refs or derivation_ref")
        for name in (
            "document_fact_refs", "evidence_refs", "validator_refs", "issue_refs", "supersedes_refs",
            "source_draft_refs", "decision_refs",
        ):
            object.__setattr__(self, name, normalize_refs(getattr(self, name)))

    def to_record(self) -> dict[str, Any]:
        return _record(self, "DocumentBinding", {
            "subject_ref": self.subject_ref,
            "document_fact_refs": list(self.document_fact_refs),
            "role": self.role,
            "evidence_refs": list(self.evidence_refs),
            "validator_refs": list(self.validator_refs),
            "issue_refs": list(self.issue_refs),
            "source_draft_refs": list(self.source_draft_refs),
            "decision_refs": list(self.decision_refs),
            "derivation_ref": self.derivation_ref,
            "commit_receipt_ref": self.commit_receipt_ref,
        })

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "DocumentBinding":
        return cls(
            **common_kwargs(record),
            subject_ref=str(record["subject_ref"]),
            document_fact_refs=tuple(record.get("document_fact_refs") or ()),
            role=str(record["role"]),
            evidence_refs=tuple(record.get("evidence_refs") or ()),
            validator_refs=tuple(record.get("validator_refs") or ()),
            issue_refs=tuple(record.get("issue_refs") or ()),
            source_draft_refs=tuple(record.get("source_draft_refs") or ()),
            decision_refs=tuple(record.get("decision_refs") or ()),
            derivation_ref=record.get("derivation_ref"),
            commit_receipt_ref=record.get("commit_receipt_ref"),
        )


@dataclass(frozen=True, slots=True)
class CanonicalObjectRevision:
    stable_key: str
    scope: RecordScope
    canonical_object_type: str
    properties: tuple[PropertyRevision, ...]
    source_draft_refs: tuple[str, ...]
    decision_refs: tuple[str, ...]
    validator_refs: tuple[str, ...]
    origin: RecordOrigin = RecordOrigin.COMMIT
    status: RecordStatus = RecordStatus.COMMITTED
    revision: int = 1
    geometry_binding_refs: tuple[str, ...] = ()
    document_binding_refs: tuple[str, ...] = ()
    relation_refs: tuple[str, ...] = ()
    issue_refs: tuple[str, ...] = ()
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None
    commit_receipt_ref: str | None = None

    def __post_init__(self) -> None:
        _check_commit(self.origin, self.status)
        names = [item.property_name for item in self.properties]
        if len(names) != len(set(names)):
            raise ValueError("Canonical object property names must be unique")
        for name in (
            "source_draft_refs", "decision_refs", "validator_refs", "geometry_binding_refs",
            "document_binding_refs", "relation_refs", "issue_refs", "supersedes_refs",
        ):
            object.__setattr__(self, name, normalize_refs(getattr(self, name)))

    def to_record(self) -> dict[str, Any]:
        return _record(self, "CanonicalObjectRevision", {
            "canonical_object_type": self.canonical_object_type,
            "properties": [item.to_record() for item in self.properties],
            "source_draft_refs": list(self.source_draft_refs),
            "decision_refs": list(self.decision_refs),
            "validator_refs": list(self.validator_refs),
            "geometry_binding_refs": list(self.geometry_binding_refs),
            "document_binding_refs": list(self.document_binding_refs),
            "relation_refs": list(self.relation_refs),
            "issue_refs": list(self.issue_refs),
            "commit_receipt_ref": self.commit_receipt_ref,
        })

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "CanonicalObjectRevision":
        return cls(
            **common_kwargs(record),
            canonical_object_type=str(record["canonical_object_type"]),
            properties=tuple(PropertyRevision.from_record(item) for item in record.get("properties") or ()),
            source_draft_refs=tuple(record.get("source_draft_refs") or ()),
            decision_refs=tuple(record.get("decision_refs") or ()),
            validator_refs=tuple(record.get("validator_refs") or ()),
            geometry_binding_refs=tuple(record.get("geometry_binding_refs") or ()),
            document_binding_refs=tuple(record.get("document_binding_refs") or ()),
            relation_refs=tuple(record.get("relation_refs") or ()),
            issue_refs=tuple(record.get("issue_refs") or ()),
            commit_receipt_ref=record.get("commit_receipt_ref"),
        )


@dataclass(frozen=True, slots=True)
class CanonicalRelationRevision:
    stable_key: str
    scope: RecordScope
    relation_type: str
    source_ref: str
    target_ref: str
    evidence_refs: tuple[str, ...]
    source_draft_refs: tuple[str, ...]
    decision_refs: tuple[str, ...]
    validator_refs: tuple[str, ...]
    origin: RecordOrigin = RecordOrigin.COMMIT
    status: RecordStatus = RecordStatus.COMMITTED
    revision: int = 1
    derivation_ref: str | None = None
    issue_refs: tuple[str, ...] = ()
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None
    commit_receipt_ref: str | None = None

    def __post_init__(self) -> None:
        _check_commit(self.origin, self.status)
        if not self.evidence_refs and not self.derivation_ref:
            raise ValueError("Canonical relation requires evidence or deterministic derivation")
        for name in (
            "evidence_refs", "source_draft_refs", "decision_refs", "validator_refs", "issue_refs", "supersedes_refs"
        ):
            object.__setattr__(self, name, normalize_refs(getattr(self, name)))

    def to_record(self) -> dict[str, Any]:
        return _record(self, "CanonicalRelationRevision", {
            "relation_type": self.relation_type,
            "source_ref": self.source_ref,
            "target_ref": self.target_ref,
            "evidence_refs": list(self.evidence_refs),
            "derivation_ref": self.derivation_ref,
            "source_draft_refs": list(self.source_draft_refs),
            "decision_refs": list(self.decision_refs),
            "validator_refs": list(self.validator_refs),
            "issue_refs": list(self.issue_refs),
            "commit_receipt_ref": self.commit_receipt_ref,
        })

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "CanonicalRelationRevision":
        return cls(
            **common_kwargs(record),
            relation_type=str(record["relation_type"]),
            source_ref=str(record["source_ref"]),
            target_ref=str(record["target_ref"]),
            evidence_refs=tuple(record.get("evidence_refs") or ()),
            derivation_ref=record.get("derivation_ref"),
            source_draft_refs=tuple(record.get("source_draft_refs") or ()),
            decision_refs=tuple(record.get("decision_refs") or ()),
            validator_refs=tuple(record.get("validator_refs") or ()),
            issue_refs=tuple(record.get("issue_refs") or ()),
            commit_receipt_ref=record.get("commit_receipt_ref"),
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
    "PropertyRevision": PropertyRevision,
    "GeometryBinding": GeometryBinding,
    "DocumentBinding": DocumentBinding,
    "CanonicalObjectRevision": CanonicalObjectRevision,
    "CanonicalRelationRevision": CanonicalRelationRevision,
}
