"""Deterministic identity, hashing, scope, and record serialization."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Mapping


SCHEMA_VERSION = "1.0.0"
_RESERVED_RECORD_FIELDS = frozenset(
    {
        "schema_version",
        "record_type",
        "record_id",
        "stable_key",
        "revision",
        "origin",
        "status",
        "scope",
        "supersedes_refs",
        "content_hash",
    }
)


class RecordOrigin(str, Enum):
    PARSER = "parser"
    DETERMINISTIC = "deterministic"
    CODE = "code"
    LLM = "llm"
    HUMAN = "human"
    COMMIT = "commit"
    MIGRATION = "migration"


class RecordStatus(str, Enum):
    OBSERVED = "observed"
    PROPOSED = "proposed"
    PROVISIONAL = "provisional"
    VALIDATED = "validated"
    COMMITTED = "committed"
    UNRESOLVED = "unresolved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


@dataclass(frozen=True, slots=True)
class RevisionContract:
    """Common immutable identity carried by every vNext record revision."""

    stable_key: str
    revision: int = 1
    supersedes_refs: tuple[str, ...] = ()
    record_id: str | None = None

    def __post_init__(self) -> None:
        if not self.stable_key.strip() or self.revision < 1:
            raise ValueError("stable_key and a positive revision are required")
        object.__setattr__(self, "supersedes_refs", normalize_refs(self.supersedes_refs))

    def to_record(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id or revision_id(self.stable_key, self.revision),
            "stable_key": self.stable_key,
            "revision": self.revision,
            "supersedes_refs": list(self.supersedes_refs),
        }


@dataclass(frozen=True, slots=True)
class RecordScope:
    project_ref: str
    drawing_ref: str | None = None
    sheet_ref: str | None = None
    region_ref: str | None = None
    building_ref: str | None = None
    storey_ref: str | None = None
    discipline: str | None = None

    def __post_init__(self) -> None:
        if not self.project_ref.strip():
            raise ValueError("scope.project_ref is required")

    def to_record(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in {
                "project_ref": self.project_ref,
                "drawing_ref": self.drawing_ref,
                "sheet_ref": self.sheet_ref,
                "region_ref": self.region_ref,
                "building_ref": self.building_ref,
                "storey_ref": self.storey_ref,
                "discipline": self.discipline,
            }.items()
            if value is not None
        }

    @classmethod
    def from_record(cls, value: Mapping[str, Any]) -> "RecordScope":
        return cls(**dict(value))


def normalize_refs(values: Iterable[str]) -> tuple[str, ...]:
    """Return trimmed, de-duplicated references in deterministic order."""

    normalized = {str(value).strip() for value in values if str(value).strip()}
    return tuple(sorted(normalized))


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def stable_id(namespace: str, *identity_parts: Any) -> str:
    clean_namespace = namespace.strip().lower().replace(" ", "-")
    if not clean_namespace or not identity_parts:
        raise ValueError("namespace and at least one identity part are required")
    return f"{clean_namespace}:{canonical_hash(list(identity_parts))[:32]}"


def revision_id(stable_key: str, revision: int) -> str:
    if not stable_key.strip() or revision < 1:
        raise ValueError("stable_key and a positive revision are required")
    return f"{stable_key}@{revision}"


def record_dict(
    *,
    record_type: str,
    stable_key: str,
    revision: int,
    origin: RecordOrigin,
    status: RecordStatus,
    scope: RecordScope,
    fields: Mapping[str, Any],
    supersedes_refs: Iterable[str] = (),
    record_id: str | None = None,
) -> dict[str, Any]:
    collisions = _RESERVED_RECORD_FIELDS.intersection(fields)
    if collisions:
        raise ValueError(f"record fields may not override contract keys: {sorted(collisions)}")
    identity = RevisionContract(
        stable_key=stable_key,
        revision=revision,
        supersedes_refs=tuple(supersedes_refs),
        record_id=record_id,
    )
    body = {
        "schema_version": SCHEMA_VERSION,
        "record_type": record_type,
        "origin": origin.value,
        "status": status.value,
        "scope": scope.to_record(),
        **identity.to_record(),
        **dict(fields),
    }
    body["content_hash"] = canonical_hash(body)
    return body


def common_kwargs(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "stable_key": str(record["stable_key"]),
        "revision": int(record["revision"]),
        "origin": RecordOrigin(str(record["origin"])),
        "status": RecordStatus(str(record["status"])),
        "scope": RecordScope.from_record(record["scope"]),
        "supersedes_refs": tuple(record.get("supersedes_refs") or ()),
        "record_id": str(record["record_id"]),
    }


def verify_content_hash(record: Mapping[str, Any]) -> None:
    body = {key: value for key, value in record.items() if key != "content_hash"}
    if record.get("content_hash") != canonical_hash(body):
        raise ValueError("record content_hash does not match canonical content")


def record_ref(value: Any) -> str:
    """Return the immutable record reference for a concrete vNext model."""

    if not hasattr(value, "to_record"):
        raise TypeError("record_ref requires a concrete vNext model")
    return str(value.to_record()["record_id"])


def deserialize_record(record: Mapping[str, Any]) -> Any:
    """Deserialize a vNext record through the registered concrete model."""

    verify_content_hash(record)
    from cdm_ir.governance.models import MODEL_TYPES as GOVERNANCE_TYPES
    from cdm_ir.ground.models import MODEL_TYPES as GROUND_TYPES
    from cdm_ir.ledger.models import MODEL_TYPES as LEDGER_TYPES
    from cdm_ir.workspace.models import MODEL_TYPES as WORKSPACE_TYPES

    registry = {
        **GROUND_TYPES,
        **WORKSPACE_TYPES,
        **LEDGER_TYPES,
        **GOVERNANCE_TYPES,
    }
    record_type = str(record.get("record_type") or "")
    model = registry.get(record_type)
    if model is None:
        raise ValueError(f"unsupported vNext record_type: {record_type!r}")
    return model.from_record(record)
