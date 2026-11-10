"""Core L5 records separating evidence from adopted building properties."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


SCHEMA_VERSION = "0.1.0"


@dataclass(frozen=True, slots=True)
class Evidence:
    evidence_id: str
    evidence_kind: str
    source_ref: str
    role: str
    sheet_ref: str | None = None
    view_ref: str | None = None
    observation_ref: str | None = None

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "Evidence",
            **asdict(self),
        }


@dataclass(frozen=True, slots=True)
class Assertion:
    assertion_id: str
    subject_ref: str
    predicate: str
    value: Any
    status: str
    basis: str
    evidence_refs: tuple[str, ...]
    observation_refs: tuple[str, ...]
    derivation_run_ref: str
    confidence: float | None = None

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "Assertion",
            **asdict(self),
            "evidence_refs": list(self.evidence_refs),
            "observation_refs": list(self.observation_refs),
        }


@dataclass(frozen=True, slots=True)
class Conflict:
    conflict_id: str
    subject_ref: str
    predicate: str
    assertion_refs: tuple[str, ...]
    status: str = "unresolved"
    evidence_refs: tuple[str, ...] = ()
    observation_refs: tuple[str, ...] = ()
    reason_code: str | None = None

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "Conflict",
            **asdict(self),
            "assertion_refs": list(self.assertion_refs),
            "evidence_refs": list(self.evidence_refs),
            "observation_refs": list(self.observation_refs),
        }


@dataclass(frozen=True, slots=True)
class ResolutionCandidate:
    resolution_candidate_id: str
    subject_ref: str
    predicate: str
    candidate_assertion_refs: tuple[str, ...]
    selected_assertion_ref: str | None
    status: str

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "ResolutionCandidate",
            **asdict(self),
            "candidate_assertion_refs": list(self.candidate_assertion_refs),
        }


@dataclass(frozen=True, slots=True)
class DerivationRun:
    derivation_run_id: str
    method: str
    input_refs: tuple[str, ...]
    output_kinds: tuple[str, ...]

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "DerivationRun",
            **asdict(self),
            "input_refs": list(self.input_refs),
            "output_kinds": list(self.output_kinds),
        }
