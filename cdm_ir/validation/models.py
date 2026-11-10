"""Structured validation evidence consumed by Commit Engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from cdm_ir.kernel.contracts import canonical_hash, normalize_refs, stable_id


@dataclass(frozen=True, slots=True)
class ValidationResult:
    validator_id: str
    validator_version: str
    passed: bool
    required: bool
    reason_code: str
    message: str
    subject_ref: str
    evidence_refs: tuple[str, ...] = ()
    issue_ref: str | None = None
    details: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence_refs", normalize_refs(self.evidence_refs))
        object.__setattr__(self, "details", dict(self.details or {}))

    @property
    def validator_ref(self) -> str:
        return stable_id(
            "validation",
            self.validator_id,
            self.validator_version,
            self.subject_ref,
            self.passed,
            self.reason_code,
            self.details,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "validator_ref": self.validator_ref,
            "validator_id": self.validator_id,
            "validator_version": self.validator_version,
            "passed": self.passed,
            "required": self.required,
            "reason_code": self.reason_code,
            "message": self.message,
            "subject_ref": self.subject_ref,
            "evidence_refs": list(self.evidence_refs),
            "issue_ref": self.issue_ref,
            "details": dict(self.details or {}),
        }


@dataclass(frozen=True, slots=True)
class ValidationReport:
    subject_ref: str
    context_snapshot_hash: str
    action_hash: str
    capability_content_hash: str
    skill_content_hash: str
    schema_content_hashes: tuple[str, ...]
    model_version_hash: str
    ground_content_hashes: tuple[tuple[str, str], ...]
    validation_input_hash: str
    required_validator_ids: tuple[str, ...]
    results: tuple[ValidationResult, ...]
    execution_receipt: Any | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema_content_hashes", normalize_refs(self.schema_content_hashes))
        object.__setattr__(self, "required_validator_ids", normalize_refs(self.required_validator_ids))
        object.__setattr__(self, "ground_content_hashes", tuple(sorted(
            (str(ref), str(content_hash)) for ref, content_hash in self.ground_content_hashes
        )))

    @property
    def passed(self) -> bool:
        return all(item.passed for item in self.results if item.required)

    @property
    def validator_refs(self) -> tuple[str, ...]:
        return normalize_refs(item.validator_ref for item in self.results)

    @property
    def validator_proofs(self) -> dict[str, str]:
        return {item.validator_id: item.validator_ref for item in self.results}

    @property
    def issue_refs(self) -> tuple[str, ...]:
        return normalize_refs(item.issue_ref for item in self.results if item.issue_ref)

    @property
    def report_id(self) -> str:
        return stable_id(
            "validation-report",
            self.subject_ref,
            self.context_snapshot_hash,
            self.action_hash,
            self.capability_content_hash,
            self.skill_content_hash,
            self.schema_content_hashes,
            self.model_version_hash,
            self.ground_content_hashes,
            self.validation_input_hash,
            self.required_validator_ids,
            [item.to_dict() for item in self.results],
        )

    @property
    def content_hash(self) -> str:
        return self.to_dict()["content_hash"]

    def to_dict(self) -> dict[str, Any]:
        body = {
            "report_id": self.report_id,
            "subject_ref": self.subject_ref,
            "context_snapshot_hash": self.context_snapshot_hash,
            "action_hash": self.action_hash,
            "capability_content_hash": self.capability_content_hash,
            "skill_content_hash": self.skill_content_hash,
            "schema_content_hashes": list(self.schema_content_hashes),
            "model_version_hash": self.model_version_hash,
            "ground_content_hashes": [list(item) for item in self.ground_content_hashes],
            "validation_input_hash": self.validation_input_hash,
            "required_validator_ids": list(self.required_validator_ids),
            "passed": self.passed,
            "validator_refs": list(self.validator_refs),
            "validator_proofs": dict(self.validator_proofs),
            "issue_refs": list(self.issue_refs),
            "results": [item.to_dict() for item in self.results],
        }
        body["content_hash"] = canonical_hash(body)
        return body


def ground_content_bindings(ground_records: tuple[Any, ...]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(
        (str(item.to_record()["record_id"]), str(item.to_record()["content_hash"]))
        for item in ground_records
    ))


def compute_validation_input_hash(
    action: Any,
    capability: Any,
    assembly: Any,
    draft: Any,
    hypotheses: tuple[Any, ...],
    ground_records: tuple[Any, ...],
    relation_drafts: tuple[Any, ...] = (),
    claims: tuple[Any, ...] = (),
) -> str:
    """Bind a report to the exact action, assembly, and Workspace content it validated."""

    return canonical_hash({
        "action": action.to_dict(),
        "action_hash": canonical_hash(action.to_dict()),
        "capability_content_hash": capability.content_hash,
        "context_snapshot_hash": action.context_snapshot_hash,
        "skill_ref": action.skill_ref,
        "skill_content_hash": action.skill_content_hash,
        "schema_content_hashes": list(action.schema_content_hashes),
        "model_version_hash": action.model_version_hash,
        "assembly": assembly.to_dict(),
        "draft_content_hash": draft.to_record()["content_hash"],
        "hypothesis_content_hashes": sorted(
            item.to_record()["content_hash"] for item in hypotheses
        ),
        "relation_draft_content_hashes": sorted(
            item.to_record()["content_hash"] for item in relation_drafts
        ),
        "claim_content_hashes": sorted(
            item.to_record()["content_hash"] for item in claims
        ),
        "ground_content_hashes": [list(item) for item in ground_content_bindings(ground_records)],
    })


def compute_permission_header_hash(action: Any) -> str:
    """Hash the complete deterministic permission/scope boundary for validation."""

    return canonical_hash({
        "action_id": action.action_id,
        "capability_id": action.capability_id,
        "capability_version": action.capability_version,
        "scope": action.scope.to_record(),
        "allowed_fact_refs": list(action.allowed_fact_refs),
        "allowed_object_types": list(action.allowed_object_types),
        "allowed_properties": [item.to_dict() for item in action.allowed_properties],
        "required_validators": list(action.required_validators),
        "skill_ref": action.skill_ref,
        "skill_content_hash": action.skill_content_hash,
        "context_snapshot_hash": action.context_snapshot_hash,
    })
