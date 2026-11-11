"""Project deterministic structure specialists from the document layer.

This is a deliberately read-only projection bridge.  It consumes document
annotations, recovered table fields, and (for reinforcement only) explicitly
bound semantic observations.  It writes candidates and coverage receipts below
``components/<extractor_id>/``; it never writes Ground or assertion layers.

When the project has a presenter view, the annotations of drawing notes are
read as written first (:func:`note_layout.layout_records`): wrapped lines of a
clause as one record per sentence, the tables of notes pages as one record per
body cell with its headers.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from cdm_ir.disciplines.structure.extractors.contracts import (
    CANDIDATE_SCHEMA_VERSION,
    COVERAGE_SCHEMA_VERSION,
    separate_colliding_candidate_ids,
)
from cdm_ir.disciplines.structure.extractors.note_layout import layout_records, project_sheet_port
from cdm_ir.evidence.compat import consumed_presenter_fingerprint, sha256_file, write_artifact_manifest
from cdm_ir.extractors.manifests import STRUCTURE_SPECIALIST_EXTRACTOR_IDS


PROJECTION_SCHEMA_VERSION = "structure-specialist-projection/1.0.0"


def run_project_specialist_projection(
    project_root: str | Path,
    extractor_id: str,
) -> dict[str, Any]:
    """Run one registered specialist against existing document artifacts."""

    if extractor_id not in STRUCTURE_SPECIALIST_EXTRACTOR_IDS:
        raise KeyError(f"not a structure specialist extractor: {extractor_id}")

    root = Path(project_root)
    documents = root / "documents"
    records, input_stats, source_paths = load_document_text_records(documents)
    sheet_port = project_sheet_port(root)
    records, layout_stats = layout_records(records, sheet_port)
    semantic_records = _read_jsonl_optional(documents / "semantic_observations.jsonl")
    input_stats["semantic_observation_count"] = len(semantic_records)
    input_stats["source_record_count"] = (
        input_stats["raw_record_count"] + len(semantic_records)
    )
    observations, coverage, details = _dispatch(
        extractor_id,
        records,
        semantic_records=semantic_records,
    )
    observations = separate_colliding_candidate_ids(observations)
    details = {**details, "note_layout": {"presenter_view": sheet_port is not None, **layout_stats}}
    if not observations:
        observations = [
            _projection_receipt(
                extractor_id,
                reasons=details.get("unresolved")
                or ("no_supported_candidate_in_document_projection",),
                input_stats=input_stats,
            )
        ]
    # A bounded document projection cannot prove whole-project recall, even when
    # every supplied clause parses.  Keep that limitation machine-readable.
    coverage = _project_coverage(
        extractor_id,
        coverage,
        observations=observations,
        input_stats=input_stats,
        details=details,
    )

    folder = root / "components" / extractor_id
    observations_path = folder / "observations.jsonl"
    coverage_path = folder / "coverage.json"
    _write_jsonl(observations_path, observations)
    _write_json(coverage_path, coverage)

    consumed = {
        f"documents_{path.stem}": sha256_file(path)
        for path in source_paths
        if path.is_file()
    }
    if sheet_port is not None:
        consumed.update(consumed_presenter_fingerprint(root))
    combined_hash = _combined_source_hash(source_paths)
    summary = {
        "id": extractor_id,
        "status": "projected_partial",
        "projection_status": "partial",
        "record_count": len(observations),
        "candidate_count": int(details.get("candidate_count") or 0),
        "unresolved_count": int(details.get("unresolved_count") or 0),
        "input_record_count": int(input_stats["source_record_count"]),
        "coverage_path": str(coverage_path),
        "writes_ground": False,
    }
    manifest = write_artifact_manifest(
        folder / "manifest.json",
        extractor_id=extractor_id,
        schema_ids=(
            CANDIDATE_SCHEMA_VERSION,
            COVERAGE_SCHEMA_VERSION,
            PROJECTION_SCHEMA_VERSION,
        ),
        artifact_path=observations_path,
        consumed=consumed,
        extra={
            **summary,
            "coverage_fingerprint": sha256_file(coverage_path),
            "source_files": [str(path) for path in source_paths if path.is_file()],
        },
        role="projection",
        projects_from=str(documents / "annotations.jsonl"),
        source_content_hash=combined_hash,
    )
    return {**summary, "manifest": manifest}


def load_document_text_records(
    documents_dir: str | Path,
) -> tuple[list[dict[str, Any]], dict[str, int], tuple[Path, ...]]:
    """Normalize annotations and optional recovered table cells.

    Table fields are grouped back into table payloads so the specialist table
    adapters can recover row/header relationships without losing cell evidence.
    """

    root = Path(documents_dir)
    annotations_path = root / "annotations.jsonl"
    fields_path = root / "field_observations.jsonl"
    contexts_path = root / "sheet_contexts.jsonl"
    semantics_path = root / "semantic_observations.jsonl"
    sheet_contexts = _sheet_context_index(_read_jsonl_optional(contexts_path))
    annotations = _read_jsonl_optional(annotations_path)
    fields = _read_jsonl_optional(fields_path)

    records = [
        item
        for raw in annotations
        if (item := _normalize_annotation(raw, sheet_contexts)) is not None
    ]
    table_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    table_meta: dict[str, dict[str, Any]] = {}
    for raw in fields:
        cell = _normalize_field_cell(raw, sheet_contexts)
        if cell is None:
            continue
        table_ref = str(raw.get("table_ref") or raw.get("table_observation_ref") or "")
        if not table_ref:
            table_ref = f"unscoped-table:{cell.get('sheet_id') or 'unknown'}"
        table_groups[table_ref].append(cell)
        table_meta.setdefault(table_ref, _table_metadata(raw, cell))
    for table_ref in sorted(table_groups):
        meta = table_meta[table_ref]
        cells = sorted(
            table_groups[table_ref],
            key=lambda item: (_number(item.get("row")), _number(item.get("col"))),
        )
        refs = _unique(ref for cell in cells for ref in cell.get("source_refs") or ())
        records.append({**meta, "table_id": table_ref, "cells": cells, "source_refs": refs})

    stats = {
        "annotation_count": len(annotations),
        "field_observation_count": len(fields),
        "normalized_record_count": len(records),
        "raw_record_count": len(annotations) + len(fields),
    }
    return records, stats, (
        annotations_path,
        fields_path,
        contexts_path,
        semantics_path,
    )


def _dispatch(
    extractor_id: str,
    records: Sequence[Mapping[str, Any]],
    *,
    semantic_records: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    if extractor_id == "structure_general_rules":
        from .general_rules import extract_general_rules

        result = extract_general_rules(records, general_notes=True)
        rows = list(result.get("rules") or ())
        return rows, dict(result["coverage"]), _details(rows, result.get("unresolved"))

    if extractor_id == "structure_scope_binding":
        from .general_rules import extract_general_rules
        from .scope_binding import bind_structural_scopes

        rules = list(extract_general_rules(records).get("rules") or ())
        result = bind_structural_scopes(rules)
        rows = list(result.get("bindings") or ())
        unresolved = [item for item in rows if item.get("unresolved")]
        details = _details(rows, unresolved)
        if not rules:
            details["unresolved"] = ("no_general_rule_candidates_for_scope_binding",)
        return rows, dict(result["coverage"]), details

    if extractor_id == "structure_reinforcement_extractor":
        from .reinforcement.projection import project_semantic_reinforcement

        result = project_semantic_reinforcement(semantic_records)
        candidates = list(result.get("candidates") or ())
        unresolved = list(result.get("unresolved") or ())
        rows: list[dict[str, Any]] = [*candidates]
        by_id = {
            str(item.get("observation_id") or ""): item for item in semantic_records
        }
        rows.extend(
            _reinforcement_receipt(extractor_id, item, by_id) for item in unresolved
        )
        if not rows:
            rows.append(
                _projection_receipt(
                    extractor_id,
                    reasons=("no_explicit_semantic_reinforcement_binding",),
                    input_stats={"semantic_observation_count": len(semantic_records)},
                )
            )
        coverage = dict(result["coverage"])
        coverage["extractor_id"] = extractor_id
        details = {
            "candidate_count": len(candidates),
            "unresolved_count": len(unresolved),
            "binding_count": len(result.get("bindings") or ()),
            "semantic_observation_count": len(semantic_records),
            "unresolved": (
                "no_explicit_semantic_reinforcement_binding",
            ) if not candidates else (),
        }
        return rows, coverage, details

    dispatch = {
        "structure_concrete_durability_extractor": (
            ".concrete_durability",
            "extract_concrete_durability_with_coverage",
        ),
        "structure_foundation_extractor": (
            ".foundation",
            "extract_foundation_with_coverage",
        ),
        "structure_detail_opening_extractor": (
            ".detail_opening",
            "extract_detail_opening_with_coverage",
        ),
        "structure_load_seismic_extractor": (
            ".load_seismic",
            "extract_load_seismic_with_coverage",
        ),
        "structure_steel_industrial_extractor": (
            ".steel_industrial",
            "extract_steel_industrial_with_coverage",
        ),
    }
    module_name, function_name = dispatch[extractor_id]
    import importlib

    module = importlib.import_module(module_name, package=__package__)
    result = getattr(module, function_name)(records)
    rows = list(result.get("candidates") or ())
    unresolved = [item for item in rows if item.get("unresolved")]
    return rows, dict(result["coverage"]), _details(rows, unresolved)


def _project_coverage(
    extractor_id: str,
    source: Mapping[str, Any],
    *,
    observations: Sequence[Mapping[str, Any]],
    input_stats: Mapping[str, int],
    details: Mapping[str, Any],
) -> dict[str, Any]:
    payload = dict(source)
    payload["extractor_id"] = extractor_id
    payload["status"] = "partial"
    notes = list(payload.get("notes") or ())
    for note in (
        "document_projection_does_not_prove_full_drawing_recall",
        "projection_is_candidate_only_and_does_not_write_ground",
    ):
        if note not in notes:
            notes.append(note)
    payload["notes"] = notes
    payload["projection_record_count"] = len(observations)
    payload["input_stats"] = dict(input_stats)
    payload["projection_details"] = {
        key: value
        for key, value in details.items()
        if key not in {"unresolved"}
    }
    return payload


def _details(
    rows: Sequence[Mapping[str, Any]], unresolved: Any
) -> dict[str, Any]:
    unresolved_rows = list(unresolved or ())
    return {
        "candidate_count": len(rows),
        "unresolved_count": len(unresolved_rows),
        "unresolved": (),
    }


def _normalize_annotation(
    raw: Mapping[str, Any], sheet_contexts: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any] | None:
    text = str(raw.get("text") or raw.get("raw_text") or "").strip()
    if not text:
        return None
    sheet_ref = str(raw.get("sheet_ref") or "")
    context = dict(sheet_contexts.get(sheet_ref) or {})
    context.update(
        {
            key: raw[key]
            for key in ("sheet_ref", "view_ref", "region_ref")
            if raw.get(key) not in (None, "")
        }
    )
    refs, source_record_id, handle = _source_identity(raw)
    locator = {
        "annotation_id": raw.get("annotation_id"),
        "sheet_ref": sheet_ref or None,
        "view_ref": raw.get("view_ref"),
        "region_ref": raw.get("region_ref"),
    }
    return {
        "raw_text": text,
        "text": text,
        "source_kind": "annotation",
        "annotation_id": raw.get("annotation_id"),
        "annotation_ref": raw.get("annotation_id"),
        "drawing_id": sheet_ref or None,
        "drawing_number": context.get("drawing_number") or _drawing_from_refs(raw),
        "drawing_title": context.get("drawing_title") or context.get("normalized_title"),
        "sheet_id": sheet_ref or None,
        "sheet_ref": sheet_ref or None,
        "region_id": raw.get("region_ref"),
        "region_ref": raw.get("region_ref"),
        "bbox": raw.get("bbox"),
        "source_record_id": source_record_id,
        "handle": handle,
        "source_refs": refs,
        "locator": locator,
        "document_context": context,
    }


def _normalize_field_cell(
    raw: Mapping[str, Any], sheet_contexts: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any] | None:
    field = raw.get("field") if isinstance(raw.get("field"), Mapping) else {}
    text = str(field.get("raw_text") or field.get("normalized_text") or "").strip()
    if not text:
        return None
    context = dict(raw.get("document_context") or {})
    sheet_ref = str(context.get("sheet_ref") or raw.get("sheet_ref") or "")
    context = {**dict(sheet_contexts.get(sheet_ref) or {}), **context}
    refs, source_record_id, handle = _source_identity(raw)
    return {
        "raw_text": text,
        "text": text,
        "value": text,
        "source_kind": "field_observation",
        "field_observation_id": raw.get("observation_id"),
        "cell_id": raw.get("table_cell_ref"),
        "cell_ref": raw.get("table_cell_ref"),
        "row": field.get("row_index"),
        "row_index": field.get("row_index"),
        "col": field.get("column_index"),
        "column_index": field.get("column_index"),
        "column_name": field.get("column_name"),
        "drawing_id": sheet_ref or None,
        "drawing_number": context.get("drawing_number") or _drawing_from_refs(raw),
        "drawing_title": context.get("drawing_title") or context.get("normalized_title"),
        "sheet_id": sheet_ref or None,
        "sheet_ref": sheet_ref or None,
        "region_id": context.get("region_ref"),
        "region_ref": context.get("region_ref"),
        "bbox": field.get("bbox"),
        "source_record_id": source_record_id,
        "handle": handle,
        "source_refs": refs,
        "locator": {
            "field_observation_id": raw.get("observation_id"),
            "table_ref": raw.get("table_ref"),
            "table_cell_ref": raw.get("table_cell_ref"),
            "sheet_ref": sheet_ref or None,
            "region_ref": context.get("region_ref"),
            "row": field.get("row_index"),
            "col": field.get("column_index"),
        },
        "document_context": context,
    }


def _table_metadata(raw: Mapping[str, Any], cell: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: cell.get(key)
        for key in (
            "drawing_id",
            "drawing_number",
            "drawing_title",
            "sheet_id",
            "sheet_ref",
            "region_id",
            "region_ref",
            "document_context",
            "locator",
        )
    } | {"table_ref": raw.get("table_ref")}


def _reinforcement_receipt(
    extractor_id: str,
    unresolved: Mapping[str, Any],
    semantic_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    observation_id = str(unresolved.get("observation_id") or "")
    source_raw = semantic_by_id.get(observation_id) or {}
    refs, source_record_id, handle = _source_identity(source_raw)
    context = source_raw.get("document_context")
    context = context if isinstance(context, Mapping) else {}
    return {
        "schema_version": PROJECTION_SCHEMA_VERSION,
        "record_kind": "projection_receipt",
        "extractor_id": extractor_id,
        "status": "unresolved",
        "object_ref": observation_id or None,
        "member_mark": unresolved.get("member_mark"),
        "field": unresolved.get("field"),
        "raw_text": unresolved.get("raw_text"),
        "unresolved": list(unresolved.get("reasons") or ("semantic_binding_unresolved",)),
        "source": {
            "drawing_id": context.get("sheet_ref"),
            "drawing_number": context.get("drawing_number"),
            "region_ref": context.get("region_ref"),
            "source_refs": refs,
            "source_record_id": source_record_id,
            "handle": handle,
            "locator": {"observation_id": observation_id or None},
        },
    }


def _projection_receipt(
    extractor_id: str,
    *,
    reasons: Iterable[Any],
    input_stats: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "schema_version": PROJECTION_SCHEMA_VERSION,
        "record_kind": "projection_receipt",
        "extractor_id": extractor_id,
        "status": "partial",
        "unresolved": _unique(str(item) for item in reasons if str(item)),
        "input_stats": dict(input_stats),
        "source": {"source_refs": [], "locator": {"scope": "project_documents"}},
    }


def _sheet_context_index(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    return {
        str(item.get("sheet_id") or item.get("sheet_ref")): item
        for item in rows
        if item.get("sheet_id") or item.get("sheet_ref")
    }


def _source_identity(raw: Mapping[str, Any]) -> tuple[list[str], str | None, str | None]:
    refs: list[str] = []
    source_record_id: str | None = None
    handle: str | None = None
    values: list[Any] = []
    for key in ("source_refs", "evidence_refs"):
        value = raw.get(key)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            values.extend(value)
        elif value not in (None, ""):
            values.append(value)
    occurrence = raw.get("source_occurrence_ref")
    if isinstance(occurrence, Mapping):
        values.insert(0, occurrence)
    for item in values:
        if isinstance(item, Mapping):
            current_source = str(item.get("source_record_id") or "").strip()
            current_handle = str(item.get("handle") or "").strip()
            if current_source:
                refs.append(current_source)
                source_record_id = source_record_id or current_source
            elif current_handle:
                refs.append(f"cad-handle:{current_handle}")
            handle = handle or current_handle or None
        else:
            text = str(item or "").strip()
            if text:
                refs.append(text)
                if text.startswith("source-record:"):
                    source_record_id = source_record_id or text
    for key in ("annotation_id", "observation_id", "table_cell_ref"):
        if raw.get(key) not in (None, ""):
            refs.append(str(raw[key]))
    return _unique(refs), source_record_id, handle


def _drawing_from_refs(raw: Mapping[str, Any]) -> str | None:
    for key in ("region_ref", "sheet_ref"):
        text = str(raw.get(key) or "")
        match = re.search(r":([A-Za-z0-9]+)(?::|$)", text.rsplit("frame-", 1)[-1])
        if match:
            return match.group(1).upper()
    return None


def _read_jsonl_optional(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            text = line.strip()
            if text:
                value = json.loads(text)
                if isinstance(value, Mapping):
                    rows.append(dict(value))
    return rows


def _combined_source_hash(paths: Sequence[Path]) -> str:
    digest = hashlib.sha256()
    found = False
    for path in paths:
        if not path.is_file():
            continue
        found = True
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return "sha256:" + digest.hexdigest() if found else ""


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(dict(row), ensure_ascii=False, separators=(",", ":")) + "\n")


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(str(item) for item in values if str(item)))


__all__ = ["load_document_text_records", "run_project_specialist_projection"]
