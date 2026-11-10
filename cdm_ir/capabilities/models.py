"""Strict data contracts crossing the Harness-to-tool trust boundary."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from math import isfinite
from typing import Any, Mapping

from cdm_ir.kernel.contracts import RecordScope, canonical_hash, normalize_refs, stable_id


RISK_LEVELS = frozenset(("low", "medium", "high", "critical"))
CAPABILITY_CATEGORIES = frozenset((
    "ground_query", "deterministic_extract", "deterministic_compute",
    "workspace", "governance", "view",
))
_LEGACY_CATEGORIES = frozenset(("ground", "extractor", "computation"))
OVERFLOW_MODES = frozenset(("truncate_with_warning", "fail"))
VALUE_KINDS = frozenset(("string", "number", "integer", "boolean", "enumeration"))
SEMANTIC_ROLES = frozenset(("identity", "numeric", "text", "enumeration"))
PROVENANCE_REQUIREMENTS = frozenset(("evidence", "derivation", "either"))
CONTROLLED_NORMALIZER_OPERATIONS = frozenset((
    "identity.normalize", "text.normalize", "enum.normalize", "numeric.normalize"
))
SCOPE_FIELDS = frozenset(
    ("project_ref", "drawing_ref", "sheet_ref", "region_ref", "building_ref", "storey_ref", "discipline")
)


@dataclass(frozen=True, slots=True)
class ResultSizePolicy:
    max_items: int = 50
    max_bytes: int = 65536
    overflow: str = "fail"

    def __post_init__(self) -> None:
        if self.max_items <= 0 or self.max_bytes <= 0:
            raise ValueError("result_size_policy max_items and max_bytes must be positive")
        if self.overflow not in OVERFLOW_MODES:
            raise ValueError(f"unsupported result_size_policy overflow: {self.overflow!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_items": self.max_items,
            "max_bytes": self.max_bytes,
            "overflow": self.overflow,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any] | None) -> "ResultSizePolicy":
        if value is None:
            return cls()
        raw = _closed(dict(value), {"max_items", "max_bytes", "overflow"}, "ResultSizePolicy")
        return cls(**raw)


def _closed(value: Mapping[str, Any], expected: set[str], name: str) -> dict[str, Any]:
    raw = dict(value)
    missing = expected - set(raw)
    extra = set(raw) - expected
    if missing or extra:
        raise ValueError(f"{name} has missing={sorted(missing)} extra={sorted(extra)}")
    return raw


def _schema(value: Mapping[str, Any], name: str) -> dict[str, Any]:
    result = dict(value)
    if not result or "$schema" not in result or "type" not in result:
        raise ValueError(f"{name} must be an explicit JSON Schema")
    return result


def _sha256(value: str, name: str) -> str:
    text = str(value)
    if len(text) != 64 or any(char not in "0123456789abcdef" for char in text):
        raise ValueError(f"{name} must be a lowercase SHA-256 hash")
    return text


def _property_scalar(value: Any) -> bool:
    if not isinstance(value, (str, int, float, bool)):
        return False
    if isinstance(value, float) and not isfinite(value):
        return False
    if isinstance(value, str) and value.strip().casefold().startswith(
        ("data:image/", "data:audio/", "data:video/")
    ):
        return False
    return True


@dataclass(frozen=True, slots=True)
class PropertySpec:
    """Positive field authority granted to one grounded action."""

    name: str
    value_kind: str
    semantic_role: str
    provenance: str
    unit: str | None = None
    allowed_values: tuple[Any, ...] = ()
    normalizer_operations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("PropertySpec.name is required")
        if self.value_kind not in VALUE_KINDS:
            raise ValueError(f"unsupported property value_kind: {self.value_kind!r}")
        if self.semantic_role not in SEMANTIC_ROLES:
            raise ValueError(f"unsupported property semantic_role: {self.semantic_role!r}")
        if self.provenance not in PROVENANCE_REQUIREMENTS:
            raise ValueError(f"unsupported property provenance: {self.provenance!r}")
        if self.value_kind == "enumeration" and not self.allowed_values:
            raise ValueError("enumeration PropertySpec requires allowed_values")
        if any(not _property_scalar(item) for item in self.allowed_values):
            raise ValueError("PropertySpec allowed_values must be finite non-media scalars")
        if self.semantic_role == "enumeration" and self.value_kind != "enumeration":
            raise ValueError("enumeration semantic_role requires enumeration value_kind")
        object.__setattr__(
            self, "normalizer_operations", normalize_refs(self.normalizer_operations)
        )
        unknown_normalizers = set(self.normalizer_operations) - CONTROLLED_NORMALIZER_OPERATIONS
        if unknown_normalizers:
            raise ValueError(f"unregistered normalizer operations: {sorted(unknown_normalizers)}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value_kind": self.value_kind,
            "semantic_role": self.semantic_role,
            "provenance": self.provenance,
            "unit": self.unit,
            "allowed_values": list(self.allowed_values),
            "normalizer_operations": list(self.normalizer_operations),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "PropertySpec":
        raw = _closed(dict(value), {
            "name", "value_kind", "semantic_role", "provenance", "unit",
            "allowed_values", "normalizer_operations",
        }, "PropertySpec")
        raw["allowed_values"] = tuple(raw["allowed_values"])
        raw["normalizer_operations"] = tuple(raw["normalizer_operations"])
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class CapabilitySpec:
    capability_id: str
    version: str
    category: str
    discipline: str
    purpose: str
    input_schema: Mapping[str, Any]
    output_schema: Mapping[str, Any]
    scopes: tuple[str, ...]
    prerequisites: tuple[str, ...]
    consumes: tuple[str, ...]
    emits: tuple[str, ...]
    read_only: bool
    deterministic: bool
    idempotent: bool
    concurrency_safe: bool
    risk: str
    timeout_seconds: float
    validators: tuple[str, ...]
    invalidation: tuple[str, ...]
    failure_modes: tuple[str, ...]
    evidence_requirements: tuple[str, ...]
    derivation_outputs: tuple[str, ...]
    result_size_policy: ResultSizePolicy = field(default_factory=ResultSizePolicy)

    def __post_init__(self) -> None:
        if not all(str(value).strip() for value in (
            self.capability_id, self.version, self.discipline, self.purpose
        )):
            raise ValueError("capability id, version, discipline, and purpose are required")
        if self.risk not in RISK_LEVELS:
            raise ValueError(f"unsupported capability risk: {self.risk!r}")
        if self.category in _LEGACY_CATEGORIES or self.category not in CAPABILITY_CATEGORIES:
            raise ValueError(f"unsupported capability category: {self.category!r}")
        policy = self.result_size_policy
        if isinstance(policy, Mapping):
            policy = ResultSizePolicy.from_dict(policy)
        elif not isinstance(policy, ResultSizePolicy):
            policy = ResultSizePolicy()
        object.__setattr__(self, "result_size_policy", policy)
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        unknown_scopes = set(self.scopes) - SCOPE_FIELDS
        if unknown_scopes:
            raise ValueError(f"unknown capability scopes: {sorted(unknown_scopes)}")
        object.__setattr__(self, "input_schema", _schema(self.input_schema, "input_schema"))
        object.__setattr__(self, "output_schema", _schema(self.output_schema, "output_schema"))
        for name in (
            "scopes", "prerequisites", "consumes", "emits", "validators",
            "invalidation", "failure_modes", "evidence_requirements",
            "derivation_outputs",
        ):
            object.__setattr__(self, name, normalize_refs(getattr(self, name)))
        if not self.evidence_requirements:
            raise ValueError("capability evidence requirements must be explicit")
        if not self.derivation_outputs:
            raise ValueError("capability derivation outputs must be explicit")

    @property
    def ref(self) -> str:
        return f"capability:{self.capability_id}@{self.version}"

    @property
    def content_hash(self) -> str:
        return canonical_hash(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.capability_id,
            "version": self.version,
            "category": self.category,
            "discipline": self.discipline,
            "purpose": self.purpose,
            "input_schema": dict(self.input_schema),
            "output_schema": dict(self.output_schema),
            "scopes": list(self.scopes),
            "prerequisites": list(self.prerequisites),
            "consumes": list(self.consumes),
            "emits": list(self.emits),
            "read_only": self.read_only,
            "deterministic": self.deterministic,
            "idempotent": self.idempotent,
            "concurrency_safe": self.concurrency_safe,
            "risk": self.risk,
            "timeout_seconds": self.timeout_seconds,
            "validators": list(self.validators),
            "invalidation": list(self.invalidation),
            "failure_modes": list(self.failure_modes),
            "evidence_requirements": list(self.evidence_requirements),
            "derivation_outputs": list(self.derivation_outputs),
            "result_size_policy": self.result_size_policy.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class GroundedAction:
    action_id: str
    goal: str
    capability_id: str
    capability_version: str
    parameters: Mapping[str, Any]
    scope: RecordScope
    allowed_fact_refs: tuple[str, ...]
    allowed_object_types: tuple[str, ...]
    allowed_properties: tuple[PropertySpec, ...]
    required_validators: tuple[str, ...]
    skill_ref: str
    skill_content_hash: str
    context_snapshot_hash: str
    schema_content_hashes: tuple[str, ...]
    model_version_hash: str
    permission_header_hash: str = ""
    session_ref: str = ""

    def __post_init__(self) -> None:
        if not all(str(value).strip() for value in (
            self.action_id, self.goal, self.capability_id, self.capability_version,
            self.skill_ref, self.skill_content_hash, self.context_snapshot_hash,
            self.model_version_hash,
        )):
            raise ValueError("GroundedAction identity, goal, skill, context, and model are required")
        object.__setattr__(self, "parameters", dict(self.parameters))
        object.__setattr__(self, "allowed_fact_refs", normalize_refs(self.allowed_fact_refs))
        object.__setattr__(self, "allowed_object_types", normalize_refs(self.allowed_object_types))
        names = [item.name for item in self.allowed_properties]
        if len(names) != len(set(names)):
            raise ValueError("GroundedAction property definitions must have unique names")
        object.__setattr__(self, "required_validators", normalize_refs(self.required_validators))
        schema_hashes = normalize_refs(self.schema_content_hashes)
        if not schema_hashes:
            raise ValueError("GroundedAction requires schema content hashes")
        object.__setattr__(self, "schema_content_hashes", tuple(
            _sha256(item, "schema_content_hash") for item in schema_hashes
        ))
        _sha256(self.skill_content_hash, "skill_content_hash")
        _sha256(self.context_snapshot_hash, "context_snapshot_hash")
        _sha256(self.model_version_hash, "model_version_hash")
        if self.permission_header_hash:
            _sha256(self.permission_header_hash, "permission_header_hash")

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "goal": self.goal,
            "capability_id": self.capability_id,
            "capability_version": self.capability_version,
            "parameters": dict(self.parameters),
            "scope": self.scope.to_record(),
            "allowed_fact_refs": list(self.allowed_fact_refs),
            "allowed_object_types": list(self.allowed_object_types),
            "allowed_properties": [item.to_dict() for item in self.allowed_properties],
            "required_validators": list(self.required_validators),
            "skill_ref": self.skill_ref,
            "skill_content_hash": self.skill_content_hash,
            "context_snapshot_hash": self.context_snapshot_hash,
            "schema_content_hashes": list(self.schema_content_hashes),
            "model_version_hash": self.model_version_hash,
            "permission_header_hash": self.permission_header_hash,
            "session_ref": self.session_ref,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "GroundedAction":
        incoming = dict(value)
        incoming.setdefault("permission_header_hash", "")
        incoming.setdefault("session_ref", "")
        raw = _closed(incoming, {
            "action_id", "goal", "capability_id", "capability_version", "parameters",
            "scope", "allowed_fact_refs", "allowed_object_types", "skill_ref",
            "allowed_properties", "required_validators", "skill_content_hash",
            "context_snapshot_hash", "schema_content_hashes", "model_version_hash",
            "permission_header_hash", "session_ref",
        }, "GroundedAction")
        raw["scope"] = RecordScope.from_record(raw["scope"])
        raw["allowed_fact_refs"] = tuple(raw["allowed_fact_refs"])
        raw["allowed_object_types"] = tuple(raw["allowed_object_types"])
        raw["allowed_properties"] = tuple(
            PropertySpec.from_dict(item) for item in raw["allowed_properties"]
        )
        raw["required_validators"] = tuple(raw["required_validators"])
        raw["schema_content_hashes"] = tuple(raw["schema_content_hashes"])
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class ToolCallRequest:
    """Server-assembled envelope; the model supplies only capability_id + arguments."""

    action_id: str
    capability_id: str
    capability_version: str
    goal_ref: str
    skill_ref: str
    scope_refs: tuple[str, ...]
    allowed_fact_refs: tuple[str, ...]
    context_snapshot_hash: str
    arguments: Mapping[str, Any]
    permission_header_hash: str

    def __post_init__(self) -> None:
        if not all(str(value).strip() for value in (
            self.action_id, self.capability_id, self.capability_version,
            self.goal_ref, self.skill_ref, self.context_snapshot_hash,
        )):
            raise ValueError("ToolCallRequest identity, goal, skill, and context hash are required")
        object.__setattr__(self, "arguments", dict(self.arguments))
        object.__setattr__(self, "scope_refs", normalize_refs(self.scope_refs))
        object.__setattr__(self, "allowed_fact_refs", normalize_refs(self.allowed_fact_refs))
        _sha256(self.context_snapshot_hash, "context_snapshot_hash")
        if self.permission_header_hash:
            _sha256(self.permission_header_hash, "permission_header_hash")

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "capability_id": self.capability_id,
            "capability_version": self.capability_version,
            "goal_ref": self.goal_ref,
            "skill_ref": self.skill_ref,
            "scope_refs": list(self.scope_refs),
            "allowed_fact_refs": list(self.allowed_fact_refs),
            "context_snapshot_hash": self.context_snapshot_hash,
            "arguments": dict(self.arguments),
            "permission_header_hash": self.permission_header_hash,
        }


@dataclass(frozen=True, slots=True)
class PropertyAssertion:
    property_name: str
    value: Any
    evidence_refs: tuple[str, ...]
    derivation_ref: str | None = None
    value_state: str = "proposed"
    alternatives: tuple[Any, ...] = ()

    def __post_init__(self) -> None:
        if not self.property_name.strip():
            raise ValueError("property_name is required")
        if not _property_scalar(self.value):
            raise ValueError("assembly property values must be finite non-media scalars")
        if any(not _property_scalar(item) for item in self.alternatives):
            raise ValueError("assembly property alternatives must be finite non-media scalars")
        evidence = normalize_refs(self.evidence_refs)
        if not evidence and not self.derivation_ref:
            raise ValueError("property assertions require evidence or deterministic derivation")
        object.__setattr__(self, "evidence_refs", evidence)

    def to_dict(self) -> dict[str, Any]:
        return {
            "property_name": self.property_name,
            "value": self.value,
            "value_state": self.value_state,
            "evidence_refs": list(self.evidence_refs),
            "derivation_ref": self.derivation_ref,
            "alternatives": list(self.alternatives),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "PropertyAssertion":
        raw = _closed(dict(value), {
            "property_name", "value", "value_state", "evidence_refs", "derivation_ref",
            "alternatives",
        }, "PropertyAssertion")
        raw["evidence_refs"] = tuple(raw["evidence_refs"])
        raw["alternatives"] = tuple(raw["alternatives"])
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class ObjectAssemblySpec:
    object_type: str
    geometry_fact_refs: tuple[str, ...]
    document_fact_refs: tuple[str, ...]
    properties: tuple[PropertyAssertion, ...]
    relation_candidates: tuple[Mapping[str, Any], ...]
    unresolved_slots: tuple[Mapping[str, Any], ...]
    assembly_rationale: str

    def __post_init__(self) -> None:
        if not self.object_type.strip() or not self.assembly_rationale.strip():
            raise ValueError("object_type and assembly_rationale are required")
        object.__setattr__(self, "geometry_fact_refs", normalize_refs(self.geometry_fact_refs))
        object.__setattr__(self, "document_fact_refs", normalize_refs(self.document_fact_refs))
        object.__setattr__(
            self, "relation_candidates", tuple(dict(item) for item in self.relation_candidates)
        )
        object.__setattr__(
            self, "unresolved_slots", tuple(dict(item) for item in self.unresolved_slots)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "object_type": self.object_type,
            "geometry_fact_refs": list(self.geometry_fact_refs),
            "document_fact_refs": list(self.document_fact_refs),
            "properties": [item.to_dict() for item in self.properties],
            "relation_candidates": [dict(item) for item in self.relation_candidates],
            "unresolved_slots": [dict(item) for item in self.unresolved_slots],
            "assembly_rationale": self.assembly_rationale,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ObjectAssemblySpec":
        raw = _closed(dict(value), {
            "object_type", "geometry_fact_refs", "document_fact_refs", "properties",
            "relation_candidates", "unresolved_slots", "assembly_rationale",
        }, "ObjectAssemblySpec")
        raw["geometry_fact_refs"] = tuple(raw["geometry_fact_refs"])
        raw["document_fact_refs"] = tuple(raw["document_fact_refs"])
        raw["properties"] = tuple(PropertyAssertion.from_dict(item) for item in raw["properties"])
        raw["relation_candidates"] = tuple(
            _closed(dict(item), {
                "relation_type", "source_ref", "target_ref", "evidence_refs", "rationale",
                "source_role", "target_role", "derivation_ref", "document_fact_refs",
            }, "RelationCandidate")
            for item in raw["relation_candidates"]
        )
        raw["unresolved_slots"] = tuple(
            _closed(dict(item), {
                "slot_name", "reason_code", "evidence_refs", "required_for_commit"
            }, "UnresolvedSlotSpec")
            for item in raw["unresolved_slots"]
        )
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    action_id: str
    capability_ref: str
    scope: Mapping[str, Any]
    started_at: str
    finished_at: str
    outcome: str
    input_hash: str
    output_hash: str | None
    allowed_fact_refs: tuple[str, ...]
    context_snapshot_hash: str
    error_code: str | None = None
    error_message: str | None = None
    output: Any = None
    record_id: str = field(default="")

    def __post_init__(self) -> None:
        object.__setattr__(self, "allowed_fact_refs", normalize_refs(self.allowed_fact_refs))
        if not self.record_id:
            object.__setattr__(self, "record_id", stable_id(
                "tool-call", self.action_id, self.capability_ref, self.started_at, self.input_hash
            ))

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "action_id": self.action_id,
            "capability_ref": self.capability_ref,
            "scope": dict(self.scope),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "outcome": self.outcome,
            "input_hash": self.input_hash,
            "output_hash": self.output_hash,
            "allowed_fact_refs": list(self.allowed_fact_refs),
            "context_snapshot_hash": self.context_snapshot_hash,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "output": self.output,
        }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def payload_hash(value: Any) -> str:
    return canonical_hash(value)
