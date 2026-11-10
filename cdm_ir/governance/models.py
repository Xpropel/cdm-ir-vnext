"""Append-only governance records kept outside canonical object properties."""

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


DECISION_OUTCOMES = frozenset(("accepted", "provisional", "rejected", "human_review"))


@dataclass(frozen=True, slots=True)
class Issue:
    stable_key: str
    scope: RecordScope
    issue_kind: str
    subject_refs: tuple[str, ...]
    reason_code: str
    description: str
    origin: RecordOrigin
    evidence_refs: tuple[str, ...] = ()
    validator_refs: tuple[str, ...] = ()
    competing_refs: tuple[str, ...] = ()
    payload: Mapping[str, Any] | None = None
    status: RecordStatus = RecordStatus.UNRESOLVED
    revision: int = 1
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None

    def __post_init__(self) -> None:
        if self.origin not in {
            RecordOrigin.CODE, RecordOrigin.LLM, RecordOrigin.HUMAN, RecordOrigin.COMMIT
        }:
            raise ValueError("Issue origin must be code, llm, human, or commit")
        if self.status not in {
            RecordStatus.UNRESOLVED, RecordStatus.REJECTED, RecordStatus.SUPERSEDED
        }:
            raise ValueError("Issue status must be unresolved, rejected, or superseded")
        for name in (
            "subject_refs", "evidence_refs", "validator_refs", "competing_refs", "supersedes_refs"
        ):
            object.__setattr__(self, name, normalize_refs(getattr(self, name)))
        raw_payload = self.payload or {}
        if not isinstance(raw_payload, Mapping):
            raise ValueError("Issue payload must be a mapping")
        object.__setattr__(self, "payload", dict(raw_payload))

    def to_record(self) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "issue_kind": self.issue_kind,
            "subject_refs": list(self.subject_refs),
            "reason_code": self.reason_code,
            "description": self.description,
            "evidence_refs": list(self.evidence_refs),
            "validator_refs": list(self.validator_refs),
            "competing_refs": list(self.competing_refs),
        }
        if self.payload:
            fields["payload"] = dict(self.payload)
        return _record(self, "Issue", fields)

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "Issue":
        return cls(
            **common_kwargs(record),
            issue_kind=str(record["issue_kind"]),
            subject_refs=tuple(record.get("subject_refs") or ()),
            reason_code=str(record["reason_code"]),
            description=str(record["description"]),
            evidence_refs=tuple(record.get("evidence_refs") or ()),
            validator_refs=tuple(record.get("validator_refs") or ()),
            competing_refs=tuple(record.get("competing_refs") or ()),
            payload=record.get("payload") or {},
        )


@dataclass(frozen=True, slots=True)
class Decision:
    stable_key: str
    scope: RecordScope
    target_refs: tuple[str, ...]
    action: str
    outcome: str
    rationale: str
    policy_ref: str
    actor_ref: str
    validator_refs: tuple[str, ...]
    origin: RecordOrigin
    validation_report_hash: str | None = None
    input_ground_hashes: tuple[str, ...] = ()
    commit_receipt_ref: str | None = None
    evidence_refs: tuple[str, ...] = ()
    issue_refs: tuple[str, ...] = ()
    status: RecordStatus = RecordStatus.VALIDATED
    revision: int = 1
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None

    def __post_init__(self) -> None:
        if self.origin not in {RecordOrigin.HUMAN, RecordOrigin.COMMIT}:
            raise ValueError("Decision authority is human or Commit Engine, never LLM")
        if self.status is not RecordStatus.VALIDATED:
            raise ValueError("Decision status must be validated")
        if self.outcome not in DECISION_OUTCOMES:
            raise ValueError(f"unsupported Decision outcome: {self.outcome!r}")
        if self.origin is RecordOrigin.COMMIT:
            if not self.validation_report_hash or not self.input_ground_hashes or not self.commit_receipt_ref:
                raise ValueError(
                    "Commit Engine Decision requires validation, Ground hashes, and receipt"
                )
        for name in (
            "target_refs", "validator_refs", "evidence_refs", "issue_refs", "supersedes_refs",
            "input_ground_hashes",
        ):
            object.__setattr__(self, name, normalize_refs(getattr(self, name)))

    def to_record(self) -> dict[str, Any]:
        return _record(self, "Decision", {
            "target_refs": list(self.target_refs),
            "action": self.action,
            "outcome": self.outcome,
            "rationale": self.rationale,
            "policy_ref": self.policy_ref,
            "actor_ref": self.actor_ref,
            "validator_refs": list(self.validator_refs),
            "evidence_refs": list(self.evidence_refs),
            "issue_refs": list(self.issue_refs),
            "validation_report_hash": self.validation_report_hash,
            "input_ground_hashes": list(self.input_ground_hashes),
            "commit_receipt_ref": self.commit_receipt_ref,
        })

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "Decision":
        return cls(
            **common_kwargs(record),
            target_refs=tuple(record.get("target_refs") or ()),
            action=str(record["action"]),
            outcome=str(record["outcome"]),
            rationale=str(record["rationale"]),
            policy_ref=str(record["policy_ref"]),
            actor_ref=str(record["actor_ref"]),
            validator_refs=tuple(record.get("validator_refs") or ()),
            evidence_refs=tuple(record.get("evidence_refs") or ()),
            issue_refs=tuple(record.get("issue_refs") or ()),
            validation_report_hash=record.get("validation_report_hash"),
            input_ground_hashes=tuple(record.get("input_ground_hashes") or ()),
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


MODEL_TYPES = {"Issue": Issue, "Decision": Decision}
