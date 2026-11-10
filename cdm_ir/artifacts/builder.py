"""Build the L0 catalog without copying or transforming raw parser data."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from .models import (
    SCHEMA_VERSION,
    ArtifactRelation,
    ArtifactRevision,
    DrawingArtifact,
    RawExport,
)


def build_artifact_catalog(
    dwg_path: str | Path,
    libredwg_result_root: str | Path,
    objectarx_result_root: str | Path,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Reference one DWG revision and its two untouched raw exports."""

    drawing = Path(dwg_path).expanduser().resolve()
    libre_root = Path(libredwg_result_root).expanduser().resolve()
    objectarx_root = Path(objectarx_result_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    libre_manifest = _read_json(libre_root / "manifest.json")
    objectarx_manifest = _read_json(objectarx_root / "manifest.json")
    drawing_sha256 = _sha256(drawing)
    libre_source_sha256 = (libre_manifest.get("source") or {}).get("sha256")
    objectarx_source_sha256 = (objectarx_manifest.get("source") or {}).get("sha256")
    sha256 = drawing_sha256
    revision_key = sha256[:16]
    artifact_id = "drawing-artifact:sha256:" + sha256[:24]
    artifact_revision_id = "artifact-revision:sha256:" + sha256
    libre_export_id = f"raw-export:{revision_key}:libredwg"
    objectarx_export_id = f"raw-export:{revision_key}:objectarx"

    artifact = DrawingArtifact(
        artifact_id=artifact_id,
        name=drawing.name,
        media_type="application/acad-dwg",
        original_path=str(drawing),
        file_size_bytes=drawing.stat().st_size,
        artifact_revision_refs=(artifact_revision_id,),
    )
    revision = ArtifactRevision(
        artifact_revision_id=artifact_revision_id,
        artifact_ref=artifact_id,
        sha256=sha256,
        dwg_version=(libre_manifest.get("source") or {}).get("dwg_version")
        or (objectarx_manifest.get("source") or {}).get("dwg_version"),
        parser_export_refs=(libre_export_id, objectarx_export_id),
    )
    exports = [
        RawExport(
            raw_export_id=libre_export_id,
            artifact_revision_ref=artifact_revision_id,
            engine="libredwg",
            result_root=str(libre_root),
            manifest_path=str(libre_root / "manifest.json"),
            referenced_files=_manifest_files(libre_manifest),
        ),
        RawExport(
            raw_export_id=objectarx_export_id,
            artifact_revision_ref=artifact_revision_id,
            engine="objectarx",
            result_root=str(objectarx_root),
            manifest_path=str(objectarx_root / "manifest.json"),
            referenced_files=_manifest_files(objectarx_manifest),
        ),
    ]
    relations = [
        ArtifactRelation(
            relation_id="artifact-relation:" + _digest(artifact_id + "|has_revision|" + artifact_revision_id),
            relation_type="has_revision",
            source_ref=artifact_id,
            target_ref=artifact_revision_id,
        ),
        *(
            ArtifactRelation(
                relation_id="artifact-relation:"
                + _digest(artifact_revision_id + "|has_raw_export|" + export.raw_export_id),
                relation_type="has_raw_export",
                source_ref=artifact_revision_id,
                target_ref=export.raw_export_id,
            )
            for export in exports
        ),
    ]
    records = [artifact.to_record(), revision.to_record(), *(item.to_record() for item in exports)]
    destination.mkdir(parents=True, exist_ok=True)
    _write_jsonl(destination / "artifacts.jsonl", records)
    _write_jsonl(destination / "artifact_relations.jsonl", (item.to_record() for item in relations))
    summary = {
        "schema_version": SCHEMA_VERSION,
        "drawing_artifacts": 1,
        "artifact_revisions": 1,
        "raw_exports": 2,
        "engines": ["libredwg", "objectarx"],
        "drawing_sha256": drawing_sha256,
        "libredwg_source_sha256": libre_source_sha256 or None,
        "objectarx_source_sha256": objectarx_source_sha256 or None,
        "export_source_matches_drawing": all(
            claimed in (None, "", drawing_sha256)
            for claimed in (libre_source_sha256, objectarx_source_sha256)
        ),
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-artifact-catalog",
        "outputs": {
            "artifacts": "artifacts.jsonl",
            "artifact_relations": "artifact_relations.jsonl",
            "summary": "summary.json",
        },
        "content_summary": summary,
    }
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    return manifest


def _manifest_files(manifest: Mapping[str, Any]) -> tuple[str, ...]:
    values: set[str] = {"manifest.json"}
    excluded_names = {
        "diagnostics.jsonl",
        "errors.jsonl",
        "export_state.json",
        "validation.json",
        "validation.jsonl",
    }

    def visit(value: Any) -> None:
        if isinstance(value, Mapping):
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, str) and any(
            value.lower().endswith(suffix)
            for suffix in (".json", ".jsonl", ".sqlite", ".dxf", ".dwg")
        ):
            candidate = Path(value)
            relative_name = candidate.name if candidate.is_absolute() else value
            if candidate.name.lower() not in excluded_names:
                values.add(relative_name)

    visit(manifest.get("outputs") or manifest.get("artifacts") or {})
    return tuple(sorted(values))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    write_json as _write_json,
    write_jsonl_compact as _write_jsonl,
)
