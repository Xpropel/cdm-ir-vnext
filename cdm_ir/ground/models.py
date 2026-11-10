"""Ground Fabric records. Language models have read-only access to these records."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from cdm_ir.kernel.contracts import (
    RecordOrigin,
    RecordScope,
    RecordStatus,
    common_kwargs,
    normalize_refs,
    record_dict,
)


GROUND_ORIGINS = frozenset((RecordOrigin.PARSER, RecordOrigin.DETERMINISTIC))
_LLM_PRODUCER_EXACT = frozenset((
    "llm", "model", "gpt", "claude", "chatgpt", "openai", "anthropic",
))
_LLM_PRODUCER_PREFIXES = (
    "llm-", "llm_", "gpt-", "gpt_", "claude-", "claude_",
    "openai-", "openai_", "anthropic-", "anthropic_",
)


def is_forbidden_llm_producer(producer: str) -> bool:
    """True for llm/model/gpt/claude-ish identifiers. Parser and capability ids pass."""

    lowered = str(producer).strip().casefold()
    if lowered in _LLM_PRODUCER_EXACT:
        return True
    return any(lowered.startswith(prefix) for prefix in _LLM_PRODUCER_PREFIXES)


@dataclass(frozen=True, slots=True)
class GroundFact:
    stable_key: str
    scope: RecordScope
    fact_kind: str
    value: Any
    producer: str
    producer_version: str
    source_revision_hash: str
    origin: RecordOrigin = RecordOrigin.PARSER
    status: RecordStatus = RecordStatus.OBSERVED
    revision: int = 1
    input_refs: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    coordinate_system_ref: str | None = None
    unit: str | None = None
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None
    invoked_by_action: str = ""
    session_ref: str = ""

    def __post_init__(self) -> None:
        if self.origin not in GROUND_ORIGINS:
            raise ValueError("GroundFact origin must be parser or deterministic")
        if self.status is not RecordStatus.OBSERVED:
            raise ValueError("GroundFact status must be observed")
        if not all(
            value.strip()
            for value in (self.fact_kind, self.producer, self.producer_version, self.source_revision_hash)
        ):
            raise ValueError("GroundFact identity and producer fields are required")
        if is_forbidden_llm_producer(self.producer):
            raise ValueError("GroundFact producer must not be an LLM identifier")
        object.__setattr__(self, "input_refs", normalize_refs(self.input_refs))
        object.__setattr__(self, "evidence_refs", normalize_refs(self.evidence_refs))
        object.__setattr__(self, "supersedes_refs", normalize_refs(self.supersedes_refs))
        object.__setattr__(self, "invoked_by_action", str(self.invoked_by_action or ""))
        object.__setattr__(self, "session_ref", str(self.session_ref or ""))

    def to_record(self) -> dict[str, Any]:
        return record_dict(
            record_type="GroundFact",
            stable_key=self.stable_key,
            revision=self.revision,
            origin=self.origin,
            status=self.status,
            scope=self.scope,
            supersedes_refs=self.supersedes_refs,
            record_id=self.record_id,
            fields={
                "fact_kind": self.fact_kind,
                "value": self.value,
                "producer": self.producer,
                "producer_version": self.producer_version,
                "source_revision_hash": self.source_revision_hash,
                "input_refs": list(self.input_refs),
                "evidence_refs": list(self.evidence_refs),
                "coordinate_system_ref": self.coordinate_system_ref,
                "unit": self.unit,
                "invoked_by_action": self.invoked_by_action,
                "session_ref": self.session_ref,
            },
        )

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "GroundFact":
        return cls(
            **common_kwargs(record),
            fact_kind=str(record["fact_kind"]),
            value=record.get("value"),
            producer=str(record["producer"]),
            producer_version=str(record["producer_version"]),
            source_revision_hash=str(record["source_revision_hash"]),
            input_refs=tuple(record.get("input_refs") or ()),
            evidence_refs=tuple(record.get("evidence_refs") or ()),
            coordinate_system_ref=record.get("coordinate_system_ref"),
            unit=record.get("unit"),
            invoked_by_action=str(record.get("invoked_by_action") or ""),
            session_ref=str(record.get("session_ref") or ""),
        )


@dataclass(frozen=True, slots=True)
class DeterministicDerivation:
    stable_key: str
    scope: RecordScope
    operation: str
    result: Any
    producer: str
    producer_version: str
    input_refs: tuple[str, ...]
    origin: RecordOrigin = RecordOrigin.DETERMINISTIC
    status: RecordStatus = RecordStatus.OBSERVED
    revision: int = 1
    evidence_refs: tuple[str, ...] = ()
    parameters: Mapping[str, Any] = field(default_factory=dict)
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None
    invoked_by_action: str = ""
    session_ref: str = ""

    def __post_init__(self) -> None:
        if self.origin is not RecordOrigin.DETERMINISTIC:
            raise ValueError("DeterministicDerivation origin must be deterministic")
        if self.status is not RecordStatus.OBSERVED:
            raise ValueError("DeterministicDerivation status must be observed")
        if not self.input_refs:
            raise ValueError("DeterministicDerivation requires input_refs")
        object.__setattr__(self, "input_refs", normalize_refs(self.input_refs))
        object.__setattr__(self, "evidence_refs", normalize_refs(self.evidence_refs))
        object.__setattr__(self, "supersedes_refs", normalize_refs(self.supersedes_refs))
        object.__setattr__(self, "invoked_by_action", str(self.invoked_by_action or ""))
        object.__setattr__(self, "session_ref", str(self.session_ref or ""))

    def to_record(self) -> dict[str, Any]:
        return record_dict(
            record_type="DeterministicDerivation",
            stable_key=self.stable_key,
            revision=self.revision,
            origin=self.origin,
            status=self.status,
            scope=self.scope,
            supersedes_refs=self.supersedes_refs,
            record_id=self.record_id,
            fields={
                "operation": self.operation,
                "result": self.result,
                "producer": self.producer,
                "producer_version": self.producer_version,
                "input_refs": list(self.input_refs),
                "evidence_refs": list(self.evidence_refs),
                "parameters": dict(self.parameters),
                "invoked_by_action": self.invoked_by_action,
                "session_ref": self.session_ref,
            },
        )

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "DeterministicDerivation":
        return cls(
            **common_kwargs(record),
            operation=str(record["operation"]),
            result=record.get("result"),
            producer=str(record["producer"]),
            producer_version=str(record["producer_version"]),
            input_refs=tuple(record.get("input_refs") or ()),
            evidence_refs=tuple(record.get("evidence_refs") or ()),
            parameters=dict(record.get("parameters") or {}),
            invoked_by_action=str(record.get("invoked_by_action") or ""),
            session_ref=str(record.get("session_ref") or ""),
        )


MODEL_TYPES = {
    "GroundFact": GroundFact,
    "DeterministicDerivation": DeterministicDerivation,
}
