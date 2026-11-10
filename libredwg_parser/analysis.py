"""Build and query a read-only derived analysis package from LibreDWG facts."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import PARSER_NAME, PARSER_VERSION, SCHEMA_VERSION
from .normalize import normalize_handle, sha256_file
from .occurrences import OccurrenceError, materialize_occurrences
from .regions import RegionAnalysisError, detect_regions
from .sheets import (
    DEFAULT_ROOT_SPACE_NAME,
    SheetAnalysisError,
    detect_sheet_frames,
    partition_occurrences,
)


ANALYSIS_SCHEMA_VERSION = "0.1.0"


class AnalysisError(ValueError):
    """The source export or derived analysis package is inconsistent."""


def _json_line(value: Mapping[str, Any]) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ) + "\n"


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.write_text(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )


def _write_jsonl(path: Path, values: Iterable[Mapping[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as stream:
        for value in values:
            stream.write(_json_line(value))


def _load_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise AnalysisError(f"cannot read JSON object {path}: {error}") from error
    if not isinstance(value, dict):
        raise AnalysisError(f"expected a JSON object: {path}")
    return value


def _safe_child(root: Path, relative: Any, label: str) -> Path:
    if not isinstance(relative, str) or not relative:
        raise AnalysisError(f"{label} path is missing")
    root = root.resolve()
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as error:
        raise AnalysisError(f"{label} path escapes its package: {relative}") from error
    return candidate


def _source_manifest(export_dir: Path) -> dict[str, Any]:
    manifest = _load_object(export_dir / "manifest.json")
    identity = (
        manifest.get("engine"),
        manifest.get("schema_version"),
        manifest.get("parser"),
    )
    expected = ("libredwg", SCHEMA_VERSION, PARSER_NAME)
    if identity != expected or manifest.get("export_succeeded") is not True:
        raise AnalysisError(
            f"source is not a complete compatible LibreDWG export: "
            f"expected {expected}, got {identity}"
        )
    return manifest


def _frame_records(detection: Any) -> list[dict[str, Any]]:
    return [frame.as_frame_record() for frame in detection.frames]


def build_analysis_package(
    export_dir: Path,
    output_dir: Path,
    *,
    root_space_name: str = DEFAULT_ROOT_SPACE_NAME,
    root_space_handle: str | None = None,
) -> dict[str, Any]:
    """Materialize occurrences, sheets, memberships, and title-block regions.

    The normalized LibreDWG export and its raw JSON are read-only inputs.  The
    complete derived package is published atomically into a new directory.
    """

    export_dir = export_dir.expanduser().resolve()
    output_dir = output_dir.expanduser().resolve()
    if output_dir.exists():
        raise AnalysisError(f"analysis output already exists: {output_dir}")
    source_manifest = _source_manifest(export_dir)
    raw = source_manifest.get("raw")
    if not isinstance(raw, Mapping):
        raise AnalysisError("source manifest has no raw fact-layer record")
    raw_path = _safe_child(export_dir, raw.get("file"), "raw fact layer")
    if not raw_path.is_file():
        raise AnalysisError(f"raw LibreDWG JSON is missing: {raw_path}")
    raw_hash_before = sha256_file(raw_path)
    declared_raw_hash = str(raw.get("sha256") or "")
    if declared_raw_hash and raw_hash_before != declared_raw_hash:
        raise AnalysisError("raw LibreDWG JSON hash does not match source manifest")

    package = materialize_occurrences(raw_path)
    detection = detect_sheet_frames(
        package.definitions,
        package.occurrences,
        root_space_name=root_space_name,
        root_space_handle=root_space_handle,
    )
    region_result = detect_regions(
        package.definitions,
        package.occurrences,
        frame_detection=detection,
    )
    membership = partition_occurrences(package.occurrences, detection)
    if sha256_file(raw_path) != raw_hash_before:
        raise AnalysisError("raw LibreDWG JSON changed while analysis was running")

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(
        tempfile.mkdtemp(prefix=f".{output_dir.name}.", dir=str(output_dir.parent))
    )
    sheet_streams: dict[str, Any] = {}
    category_streams: dict[str, Any] = {}
    try:
        _write_jsonl(temporary / "definitions.jsonl", package.definitions)
        _write_jsonl(temporary / "occurrences.jsonl", package.occurrences)
        _write_jsonl(temporary / "diagnostics.jsonl", package.diagnostics)
        _write_jsonl(temporary / "root_spaces.jsonl", package.root_spaces)

        frames = _frame_records(detection)
        _write_jsonl(temporary / "sheet_frames.jsonl", frames)
        _write_jsonl(temporary / "sheet_membership.jsonl", membership.records)
        _write_jsonl(
            temporary / "drawing_regions.jsonl",
            [region_result.summary, *region_result.records],
        )

        sheets_dir = temporary / "sheets"
        sheets_dir.mkdir()
        frame_by_sheet = {str(item["sheet_id"]): item for item in frames}
        for sheet_id in sorted(frame_by_sheet):
            stream = (sheets_dir / f"{sheet_id}.jsonl").open("w", encoding="utf-8")
            stream.write(
                _json_line(
                    {
                        "record_kind": "sheet_header",
                        "sheet_id": sheet_id,
                        "frame": frame_by_sheet[sheet_id],
                        "facts": "../occurrences.jsonl",
                        "join_key": "occurrence_path",
                        "member_records": "following_jsonl_records",
                    }
                )
            )
            sheet_streams[sheet_id] = stream
        for filename in ("shared.jsonl", "drawing_context.jsonl", "unresolved.jsonl"):
            category_streams[filename] = (temporary / filename).open("w", encoding="utf-8")

        for record in membership.records:
            assignment = str(record["assignment"])
            if assignment in {"inside", "crossing", "frame_member"}:
                sheet_streams[str(record["sheet_ids"][0])].write(_json_line(record))
            elif assignment == "shared":
                category_streams["shared.jsonl"].write(_json_line(record))
                for sheet_id in record["sheet_ids"]:
                    sheet_streams[str(sheet_id)].write(_json_line(record))
            elif assignment == "drawing_context":
                category_streams["drawing_context.jsonl"].write(_json_line(record))
            elif assignment == "unresolved":
                category_streams["unresolved.jsonl"].write(_json_line(record))

        for stream in sheet_streams.values():
            stream.close()
        for stream in category_streams.values():
            stream.close()

        summary = {
            "analysis_schema_version": ANALYSIS_SCHEMA_VERSION,
            "engine": "libredwg",
            "parser": PARSER_NAME,
            "parser_version": PARSER_VERSION,
            "definitions": len(package.definitions),
            "occurrences": len(package.occurrences),
            "attribute_occurrences": sum(
                item.get("record_kind") == "attribute_occurrence"
                for item in package.occurrences
            ),
            "root_spaces": len(package.root_spaces),
            "diagnostics": len(package.diagnostics),
            "sheet_count": len(detection.frames),
            "root_rectangle_candidates": len(detection.root_candidates),
            "drawing_context_root_rectangles": len(detection.context_candidates),
            "selected_titleblock_count": region_result.summary[
                "selected_titleblock_count"
            ],
            "selected_template_clusters": region_result.summary[
                "selected_template_clusters"
            ],
            "membership_counts": dict(membership.counts),
            "per_sheet_counts": {
                key: dict(value) for key, value in membership.per_sheet_counts.items()
            },
        }
        manifest = {
            "analysis_schema_version": ANALYSIS_SCHEMA_VERSION,
            "engine": "libredwg",
            "parser": PARSER_NAME,
            "parser_version": PARSER_VERSION,
            "status": "complete",
            "derived_access_layer": True,
            "authoritative_fact_layer_unchanged": True,
            "identity": "occurrence_path",
            "source_export": str(export_dir),
            "source_schema_version": source_manifest.get("schema_version"),
            "source_dwg": source_manifest.get("source", {}),
            "source_raw": {
                "file": str(raw_path),
                "sha256": raw_hash_before,
            },
            "root_scope": {
                "name": root_space_name,
                "handle": root_space_handle,
            },
            "capabilities": {
                "world_occurrences": True,
                "nested_insert_expansion": True,
                "occurrence_path_identity": True,
                "sheet_partition": True,
                "sheet_membership": True,
                "titleblock_candidates": True,
                "global_and_sheet_query": True,
            },
            "limitations": {
                "erased_and_effectively_erased": "unavailable_in_persistent_libredwg_facts",
                "dynamic_block_runtime_state": "not_evaluated",
                "private_object_semantics": "class_and_opaque_payload_only",
                "text_extents": "derived_or_estimated_from_persistent_metrics",
                "partition_authority": "rebuildable_geometry_derived_index_not_ground_truth",
            },
            "files": {
                "definitions": "definitions.jsonl",
                "occurrences": "occurrences.jsonl",
                "diagnostics": "diagnostics.jsonl",
                "root_spaces": "root_spaces.jsonl",
                "sheet_frames": "sheet_frames.jsonl",
                "sheet_membership": "sheet_membership.jsonl",
                "drawing_regions": "drawing_regions.jsonl",
                "shared": "shared.jsonl",
                "drawing_context": "drawing_context.jsonl",
                "unresolved": "unresolved.jsonl",
                "sheets": "sheets/<sheet_id>.jsonl",
                "summary": "summary.json",
                "state": "analysis_state.json",
            },
            "sheets": [
                {
                    "sheet_id": item["sheet_id"],
                    "frame_occurrence_path": item["frame_occurrence_path"],
                    "bbox_world": item["bbox_world"],
                    "file": f"sheets/{item['sheet_id']}.jsonl",
                }
                for item in frames
            ],
        }
        state = {
            "analysis_schema_version": ANALYSIS_SCHEMA_VERSION,
            "engine": "libredwg",
            "parser": PARSER_NAME,
            "parser_version": PARSER_VERSION,
            "status": "complete",
            "phase": "complete",
            "analysis_succeeded": True,
        }
        _write_json(temporary / "summary.json", summary)
        _write_json(temporary / "manifest.json", manifest)
        _write_json(temporary / "analysis_state.json", state)
        if sha256_file(raw_path) != raw_hash_before:
            raise AnalysisError("raw LibreDWG JSON changed before analysis was published")
        if output_dir.exists():
            raise AnalysisError(f"analysis output appeared during build: {output_dir}")
        os.replace(temporary, output_dir)
        return {"manifest": manifest, "summary": summary}
    except Exception:
        for stream in sheet_streams.values():
            if not stream.closed:
                stream.close()
        for stream in category_streams.values():
            if not stream.closed:
                stream.close()
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def validate_analysis_dir(analysis_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    analysis_dir = analysis_dir.expanduser().resolve()
    manifest = _load_object(analysis_dir / "manifest.json")
    summary = _load_object(analysis_dir / "summary.json")
    state = _load_object(analysis_dir / "analysis_state.json")
    for name, value in (("manifest", manifest), ("summary", summary), ("state", state)):
        identity = (value.get("engine"), value.get("analysis_schema_version"))
        if identity != ("libredwg", ANALYSIS_SCHEMA_VERSION):
            raise AnalysisError(f"{name} is not a compatible analysis package: {identity}")
    if manifest.get("status") != "complete" or state.get("analysis_succeeded") is not True:
        raise AnalysisError("analysis package is not marked complete")
    files = manifest.get("files")
    if not isinstance(files, Mapping):
        raise AnalysisError("analysis manifest has no files map")
    for key in (
        "definitions",
        "occurrences",
        "diagnostics",
        "root_spaces",
        "sheet_frames",
        "sheet_membership",
        "drawing_regions",
        "shared",
        "drawing_context",
        "unresolved",
    ):
        path = _safe_child(analysis_dir, files.get(key), key)
        if not path.is_file():
            raise AnalysisError(f"analysis file is missing: {path}")

    sheets = manifest.get("sheets")
    if not isinstance(sheets, list):
        raise AnalysisError("analysis manifest has no sheets list")
    sheet_ids: set[str] = set()
    for index, sheet in enumerate(sheets):
        if not isinstance(sheet, Mapping):
            raise AnalysisError(f"analysis sheet {index} is not an object")
        sheet_id = sheet.get("sheet_id")
        if not isinstance(sheet_id, str) or not sheet_id:
            raise AnalysisError(f"analysis sheet {index} has no valid sheet_id")
        if sheet_id in sheet_ids:
            raise AnalysisError(f"duplicate analysis sheet_id: {sheet_id}")
        sheet_ids.add(sheet_id)
        sheet_path = _safe_child(
            analysis_dir,
            sheet.get("file"),
            f"sheet {sheet_id}",
        )
        if not sheet_path.is_file():
            raise AnalysisError(f"analysis sheet file is missing: {sheet_path}")

    declared_sheet_count = summary.get("sheet_count")
    if (
        not isinstance(declared_sheet_count, int)
        or isinstance(declared_sheet_count, bool)
        or declared_sheet_count != len(sheet_ids)
    ):
        raise AnalysisError(
            "analysis sheet count does not match manifest: "
            f"summary={declared_sheet_count}, manifest={len(sheet_ids)}"
        )
    return manifest, summary


def _definition_text(record: Mapping[str, Any]) -> str | None:
    details = record.get("details")
    if not isinstance(details, Mapping):
        return None
    for key in ("plain_text", "text", "contents"):
        value = details.get(key)
        if isinstance(value, str):
            return value
    return None


def _occurrence_text(
    occurrence: Mapping[str, Any], definition_text: Mapping[str, str]
) -> str:
    details = occurrence.get("details")
    if isinstance(details, Mapping) and isinstance(details.get("text"), str):
        return str(details["text"])
    geometry = occurrence.get("world_geometry")
    if isinstance(geometry, Mapping) and isinstance(geometry.get("text"), str):
        return str(geometry["text"])
    return definition_text.get(str(occurrence.get("entity_handle") or ""), "")


def _sheet_membership(
    analysis_dir: Path, manifest: Mapping[str, Any], sheet_id: str
) -> dict[str, dict[str, Any]]:
    sheet = next(
        (
            item
            for item in manifest.get("sheets", [])
            if isinstance(item, Mapping) and item.get("sheet_id") == sheet_id
        ),
        None,
    )
    if sheet is None:
        raise AnalysisError(f"unknown sheet_id: {sheet_id}")
    path = _safe_child(analysis_dir, sheet.get("file"), f"sheet {sheet_id}")
    if not path.is_file():
        raise AnalysisError(f"sheet membership file is missing: {path}")
    result: dict[str, dict[str, Any]] = {}
    with path.open("r", encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            value = json.loads(line)
            if not isinstance(value, dict):
                raise AnalysisError(f"{path}:{line_number}: expected object")
            occurrence_path = value.get("occurrence_path")
            if isinstance(occurrence_path, str):
                if occurrence_path in result:
                    raise AnalysisError(
                        f"{path}:{line_number}: duplicate occurrence_path {occurrence_path}"
                    )
                result[occurrence_path] = value
    return result


def query_analysis_records(
    analysis_dir: Path,
    *,
    sheet_id: str | None,
    occurrence_path: str | None,
    handle: str | None,
    dxf: str | None,
    layer: str | None,
    text_value: str | None,
    limit: int,
) -> dict[str, Any]:
    """Query compact world occurrences globally or within one detected sheet."""

    if limit < 1 or limit > 1000:
        raise AnalysisError("limit must be between 1 and 1000")
    analysis_dir = analysis_dir.expanduser().resolve()
    manifest, _summary = validate_analysis_dir(analysis_dir)
    files = manifest["files"]
    membership = (
        _sheet_membership(analysis_dir, manifest, sheet_id) if sheet_id else None
    )
    expected_handle = normalize_handle(handle) if handle else None
    if handle and not expected_handle:
        raise AnalysisError(f"invalid hexadecimal handle: {handle}")
    expected_dxf = dxf.upper() if dxf else None
    layer_fold = layer.casefold() if layer else None
    text_fold = text_value.casefold() if text_value else None

    definition_text: dict[str, str] = {}
    definitions_path = _safe_child(analysis_dir, files["definitions"], "definitions")
    with definitions_path.open("r", encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            if not isinstance(record, dict):
                continue
            value = _definition_text(record)
            record_handle = record.get("handle")
            if isinstance(record_handle, str) and isinstance(value, str):
                definition_text[record_handle] = value

    matched = 0
    records: list[dict[str, Any]] = []
    occurrences_path = _safe_child(analysis_dir, files["occurrences"], "occurrences")
    with occurrences_path.open("r", encoding="utf-8") as stream:
        for line in stream:
            occurrence = json.loads(line)
            path_value = occurrence.get("occurrence_path")
            if not isinstance(path_value, str):
                continue
            if membership is not None and path_value not in membership:
                continue
            if occurrence_path and path_value != occurrence_path:
                continue
            if expected_handle and occurrence.get("entity_handle") != expected_handle:
                continue
            if expected_dxf and str(occurrence.get("dxf") or "").upper() != expected_dxf:
                continue
            if layer_fold and layer_fold not in str(occurrence.get("layer") or "").casefold():
                continue
            text = _occurrence_text(occurrence, definition_text)
            if text_fold and text_fold not in text.casefold():
                continue
            matched += 1
            if len(records) < limit:
                compact = {
                    key: occurrence.get(key)
                    for key in (
                        "occurrence_path",
                        "record_kind",
                        "entity_handle",
                        "dxf",
                        "class",
                        "layer",
                        "root_space_handle",
                        "root_space_name",
                        "definition_block_handle",
                        "definition_block_name",
                        "parent_reference_path",
                        "world_extents",
                        "spatial_precision",
                        "transform_status",
                        "state_coverage",
                        "raw_ref",
                    )
                }
                compact["text"] = text or None
                if membership is not None:
                    compact["sheet_membership"] = membership[path_value]
                records.append(compact)
    return {
        "engine": "libredwg",
        "analysis_schema_version": ANALYSIS_SCHEMA_VERSION,
        "search_scope": (
            {"mode": "sheet", "sheet_id": sheet_id}
            if sheet_id
            else {"mode": "global"}
        ),
        "matched": matched,
        "returned": len(records),
        "truncated": matched > len(records),
        "records": records,
    }


__all__ = [
    "ANALYSIS_SCHEMA_VERSION",
    "AnalysisError",
    "build_analysis_package",
    "query_analysis_records",
    "validate_analysis_dir",
    "OccurrenceError",
    "RegionAnalysisError",
    "SheetAnalysisError",
]
