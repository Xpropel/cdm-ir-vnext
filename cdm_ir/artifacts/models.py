"""L0 records that identify immutable input and raw parser products."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping


SCHEMA_VERSION = "0.1.0"


def _record(object_type: str, object_id: str, values: Mapping[str, Any]) -> dict[str, Any]:
    record = {
        "schema_version": SCHEMA_VERSION,
        "object_type": object_type,
        "object_id": object_id,
        "revision": 1,
        **values,
    }
    content = {
        key: value
        for key, value in record.items()
        if key not in {"object_id", "revision", "content_hash"}
    }
    record["content_hash"] = hashlib.sha256(
        json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    return record


@dataclass(frozen=True, slots=True)
class DrawingArtifact:
    artifact_id: str
    name: str
    media_type: str
    original_path: str
    file_size_bytes: int
    artifact_revision_refs: tuple[str, ...]

    def to_record(self) -> dict[str, Any]:
        return _record(
            "DrawingArtifact",
            self.artifact_id,
            {
                "artifact_id": self.artifact_id,
                "name": self.name,
                "media_type": self.media_type,
                "original_path": self.original_path,
                "file_size_bytes": self.file_size_bytes,
                "artifact_revision_refs": list(self.artifact_revision_refs),
            },
        )


@dataclass(frozen=True, slots=True)
class ArtifactRevision:
    artifact_revision_id: str
    artifact_ref: str
    sha256: str
    dwg_version: Any
    parser_export_refs: tuple[str, ...]
    immutability_status: str = "content_addressed"

    def to_record(self) -> dict[str, Any]:
        return _record(
            "ArtifactRevision",
            self.artifact_revision_id,
            {
                "artifact_revision_id": self.artifact_revision_id,
                "artifact_ref": self.artifact_ref,
                "sha256": self.sha256,
                "dwg_version": self.dwg_version,
                "parser_export_refs": list(self.parser_export_refs),
                "immutability_status": self.immutability_status,
            },
        )


@dataclass(frozen=True, slots=True)
class RawExport:
    raw_export_id: str
    artifact_revision_ref: str
    engine: str
    result_root: str
    manifest_path: str
    referenced_files: tuple[str, ...]
    role: str = "immutable_source_export"

    def to_record(self) -> dict[str, Any]:
        return _record(
            "RawExport",
            self.raw_export_id,
            {
                "raw_export_id": self.raw_export_id,
                "artifact_revision_ref": self.artifact_revision_ref,
                "engine": self.engine,
                "result_root": self.result_root,
                "manifest_path": self.manifest_path,
                "referenced_files": list(self.referenced_files),
                "role": self.role,
            },
        )


@dataclass(frozen=True, slots=True)
class ArtifactRelation:
    relation_id: str
    relation_type: str
    source_ref: str
    target_ref: str

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "relation_id": self.relation_id,
            "relation_type": self.relation_type,
            "source_ref": self.source_ref,
            "target_ref": self.target_ref,
        }
