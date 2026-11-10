"""L0 artifact catalog builder.

The L0 layer answers one question: *what exactly did we receive?*  It records
the immutable identity of the source DWG (content-addressed id + full sha256)
and the two untouched parser exports that L1 will later interpret.  Nothing in
this module interprets drawing semantics, and no raw file is copied: the
parser result roots stay the single source of truth and only their content
hashes and file inventories are referenced here.

Outputs (inside ``output_dir``)::

    drawing_artifacts.jsonl
    artifact_revisions.jsonl
    raw_exports.jsonl
    artifact_relations.jsonl
    summary.json
    manifest.json

``manifest.json`` follows the same artifact-manifest convention as the other
layer builders: ``artifact_fingerprint`` covers the JSONL payload,
``consumed_fingerprints`` stays empty (L0 consumes no upstream stage), and
``outputs`` maps logical stream names to local file names so the reference
SQLite layer can index this directory without a special case.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

SCHEMA_VERSION = "0.3.0"
PACKAGE_KIND = "cdm-ir-l0-artifacts"
LAYER_ID = "L0"
LAYER_NAME = "L0 原始制品"
MANIFEST_SCHEMA = "cdm.artifact_manifest/1.0.0"
PROVENANCE_POLICY = "immutable_artifact"
TZ_SHANGHAI = timezone(timedelta(hours=8))

DRAWING_ARTIFACTS_FILENAME = "drawing_artifacts.jsonl"
ARTIFACT_REVISIONS_FILENAME = "artifact_revisions.jsonl"
RAW_EXPORTS_FILENAME = "raw_exports.jsonl"
ARTIFACT_RELATIONS_FILENAME = "artifact_relations.jsonl"
SUMMARY_FILENAME = "summary.json"
MANIFEST_FILENAME = "manifest.json"

# Both raw exports are expected to describe the same source DWG revision.  The
# parser rules decide which files exist; the catalog only references what the
# parser actually wrote.
ENGINES = ("libredwg", "objectarx")


def build_artifact_catalog(
    dwg_path: str | Path,
    libredwg_result_root: str | Path,
    objectarx_result_root: str | Path,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Register the DWG and both parser exports as the immutable L0 layer.

    Returns the written ``manifest.json`` payload.  Raises ``FileNotFoundError``
    when the drawing or a parser result manifest is absent: L0 must never
    invent an artifact that was not actually received.
    """

    drawing = Path(dwg_path).expanduser().resolve()
    roots = {
        "libredwg": Path(libredwg_result_root).expanduser().resolve(),
        "objectarx": Path(objectarx_result_root).expanduser().resolve(),
    }
    destination = Path(output_dir).expanduser().resolve()

    if not drawing.is_file():
        raise FileNotFoundError(
            f"L0 缺少源 DWG，无法登记原始制品：{drawing}"
        )
    for engine, root in roots.items():
        if not (root / MANIFEST_FILENAME).is_file():
            raise FileNotFoundError(
                f"L0 缺少 {engine} 解析结果清单：{root / MANIFEST_FILENAME}；"
                "请先运行对应解析器导出，再重跑 L0_artifacts"
            )

    dwg_sha256 = _sha256_file(drawing)
    drawing_size = drawing.stat().st_size
    artifact_id = "drawing-artifact:sha256:" + dwg_sha256[:24]
    artifact_revision_id = "artifact-revision:sha256:" + dwg_sha256

    # One RawExport record per parser engine, content-addressed by the full
    # inventory (relative path + size + sha256) of everything the parser wrote.
    raw_exports = [
        _raw_export_record(engine, roots[engine], artifact_revision_id)
        for engine in ENGINES
    ]

    drawing_artifact = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": PACKAGE_KIND,
        "layer_id": LAYER_ID,
        "object_type": "DrawingArtifact",
        "artifact_id": artifact_id,
        "artifact_kind": "drawing",
        "file_name": drawing.name,
        "path": str(drawing),
        "sha256": dwg_sha256,
        "size_bytes": drawing_size,
        "revision": 1,
        "artifact_revision_refs": [artifact_revision_id],
        "state": {"immutability_status": "content_addressed"},
        "provenance_requirement": PROVENANCE_POLICY,
        "content_hash": dwg_sha256,
    }

    artifact_revision = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": PACKAGE_KIND,
        "layer_id": LAYER_ID,
        "object_type": "ArtifactRevision",
        "artifact_revision_id": artifact_revision_id,
        "artifact_ref": artifact_id,
        "revision": 1,
        "content_sha256": dwg_sha256,
        "size_bytes": drawing_size,
        "parser_export_refs": [item["raw_export_id"] for item in raw_exports],
        "state": {"immutability_status": "content_addressed"},
        "provenance_requirement": PROVENANCE_POLICY,
        "content_hash": dwg_sha256,
    }

    artifact_relations = _artifact_relations(
        artifact_id,
        artifact_revision_id,
        [item["raw_export_id"] for item in raw_exports],
    )

    destination.mkdir(parents=True, exist_ok=True)
    payloads = (
        (DRAWING_ARTIFACTS_FILENAME, [drawing_artifact]),
        (ARTIFACT_REVISIONS_FILENAME, [artifact_revision]),
        (RAW_EXPORTS_FILENAME, raw_exports),
        (ARTIFACT_RELATIONS_FILENAME, artifact_relations),
    )
    output_paths: dict[str, Path] = {}
    for file_name, records in payloads:
        path = destination / file_name
        _write_jsonl(path, records)
        output_paths[file_name] = path

    fingerprint = _payload_fingerprint(
        [output_paths[file_name] for file_name, _ in payloads]
    )
    summary = _content_summary(
        drawing=drawing,
        artifact_id=artifact_id,
        artifact_revision_id=artifact_revision_id,
        dwg_sha256=dwg_sha256,
        drawing_size=drawing_size,
        raw_exports=raw_exports,
        artifact_relation_count=len(artifact_relations),
    )
    _write_json(destination / SUMMARY_FILENAME, summary)

    manifest = {
        "schema_id": MANIFEST_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "package_kind": PACKAGE_KIND,
        "layer_id": LAYER_ID,
        "layer_name": LAYER_NAME,
        "produced_at": _timestamp(),
        "artifact_fingerprint": fingerprint,
        "consumed_fingerprints": {},
        "provenance": {
            "requirement": PROVENANCE_POLICY,
            "raw_exports_are_referenced_not_copied": True,
            "revision_rule": (
                "an ArtifactRevision is identified by immutable source content"
            ),
        },
        "source": {
            "dwg_path": str(drawing),
            "dwg_name": drawing.name,
            "dwg_sha256": dwg_sha256,
            "dwg_size_bytes": drawing_size,
            "drawing_artifact_id": artifact_id,
            "artifact_revision_id": artifact_revision_id,
        },
        "outputs": {
            "drawing_artifacts": DRAWING_ARTIFACTS_FILENAME,
            "artifact_revisions": ARTIFACT_REVISIONS_FILENAME,
            "raw_exports": RAW_EXPORTS_FILENAME,
            "artifact_relations": ARTIFACT_RELATIONS_FILENAME,
            "summary": SUMMARY_FILENAME,
        },
        "content_summary": summary,
    }
    _write_json(destination / MANIFEST_FILENAME, manifest)
    return manifest


def _raw_export_record(
    engine: str,
    root: Path,
    artifact_revision_id: str,
) -> dict[str, Any]:
    """Content-address one parser result root without copying it."""

    manifest_path = root / MANIFEST_FILENAME
    parser_manifest = _read_json(manifest_path)
    source = parser_manifest.get("source")
    source = source if isinstance(source, Mapping) else {}
    source_sha256 = str(source.get("sha256") or "")
    if source_sha256 and source_sha256 != artifact_revision_id.removeprefix(
        "artifact-revision:sha256:"
    ):
        raise ValueError(
            f"L0 {engine} 解析结果的 source.sha256 与源 DWG 不一致："
            f"{source_sha256} != {artifact_revision_id}; 拒绝登记错误的制品链"
        )

    files = _file_inventory(root)
    raw_export_id = (
        "raw-export:" + engine + ":sha256:" + _canonical_hash(files)
    )
    record_count = _record_count(root, parser_manifest)
    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": PACKAGE_KIND,
        "layer_id": LAYER_ID,
        "object_type": "RawExport",
        "raw_export_id": raw_export_id,
        "engine": engine,
        "artifact_revision_ref": artifact_revision_id,
        "root": str(root),
        "manifest_file": MANIFEST_FILENAME,
        "manifest_sha256": _sha256_file(manifest_path),
        "file_count": len(files),
        "files": files,
        "referenced_not_copied": True,
        "provenance_requirement": PROVENANCE_POLICY,
        "content_hash": _canonical_hash(files),
    }
    for key in ("parser", "parser_version", "export_succeeded"):
        value = parser_manifest.get(key)
        if value is not None:
            record[key] = value
    if source_sha256:
        record["source_sha256"] = source_sha256
    if record_count is not None:
        record["record_count"] = record_count
    return record


def _file_inventory(root: Path) -> list[dict[str, Any]]:
    """Sorted relative path / size / sha256 inventory of one result root."""

    files: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        files.append(
            {
                "file": path.relative_to(root).as_posix(),
                "size_bytes": path.stat().st_size,
                "sha256": _sha256_file(path),
            }
        )
    return files


def _record_count(root: Path, parser_manifest: Mapping[str, Any]) -> int | None:
    """Best-effort record count from the parser's own summary, never invented."""

    summary_path = root / SUMMARY_FILENAME
    if summary_path.is_file():
        try:
            summary = _read_json(summary_path)
        except (OSError, ValueError):
            summary = {}
    else:
        summary = {}
    for container in (summary, parser_manifest.get("content_summary")):
        if not isinstance(container, Mapping):
            continue
        for key in ("objects", "record_count", "records"):
            value = container.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
    return None


def _artifact_relations(
    artifact_id: str,
    artifact_revision_id: str,
    raw_export_ids: list[str],
) -> list[dict[str, Any]]:
    edge_specs = [
        ("has_revision", artifact_id, artifact_revision_id),
        *[
            ("has_raw_export", artifact_revision_id, raw_export_id)
            for raw_export_id in raw_export_ids
        ],
    ]
    relations: list[dict[str, Any]] = []
    for relation_type, source_ref, target_ref in edge_specs:
        content_hash = _canonical_hash(
            {
                "relation_type": relation_type,
                "source_ref": source_ref,
                "target_ref": target_ref,
            }
        )
        relations.append(
            {
                "schema_version": SCHEMA_VERSION,
                "package_kind": PACKAGE_KIND,
                "layer_id": LAYER_ID,
                "object_type": "ArtifactRelation",
                "relation_id": "artifact-relation:sha256:" + content_hash[:32],
                "relation_type": relation_type,
                "source_ref": source_ref,
                "target_ref": target_ref,
                "provenance_requirement": PROVENANCE_POLICY,
                "content_hash": content_hash,
            }
        )
    return relations


def _content_summary(
    *,
    drawing: Path,
    artifact_id: str,
    artifact_revision_id: str,
    dwg_sha256: str,
    drawing_size: int,
    raw_exports: list[dict[str, Any]],
    artifact_relation_count: int,
) -> dict[str, Any]:
    """Compact project-manifest summary; keys are consumed by pipeline/manifest.py."""

    return {
        "schema_version": SCHEMA_VERSION,
        "layer_id": LAYER_ID,
        "drawing_artifacts": 1,
        "artifact_revisions": 1,
        "raw_exports": len(raw_exports),
        "artifact_relations": artifact_relation_count,
        "engines": [str(item["engine"]) for item in raw_exports],
        "drawing_artifact_id": artifact_id,
        "artifact_revision_id": artifact_revision_id,
        "dwg_sha256": dwg_sha256,
        "dwg_size_bytes": drawing_size,
        "dwg_name": drawing.name,
        "immutability_status": "content_addressed",
        "raw_exports_by_engine": {
            str(item["engine"]): str(item["raw_export_id"]) for item in raw_exports
        },
        "raw_exports_are_referenced_not_copied": True,
    }


def _payload_fingerprint(paths: Iterable[Path]) -> str:
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def _canonical_hash(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"L0 期望 JSON 对象：{path}")
    return value


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _write_jsonl(path: Path, records: Iterable[Mapping[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as stream:
        for record in records:
            stream.write(
                json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            )
            stream.write("\n")


def _timestamp() -> str:
    return datetime.now(TZ_SHANGHAI).replace(microsecond=0).isoformat()
