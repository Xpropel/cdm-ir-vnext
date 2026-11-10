"""Build reference-only evidence indexes for every detected Sheet and View."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple, Union

from cdm_ir.documents.partition import (
    SheetFrame,
    assign_bbox,
    first_existing_raw_libredwg,
    load_instances,
)

from .models import (
    SCHEMA_VERSION,
    EvidenceRelation,
    KeyTextReference,
    SheetViewEvidence,
)


KEY_TEXT_LIMIT = 32
TEXT_DXF_TYPES = frozenset({"TEXT", "MTEXT", "ATTRIB", "ATTDEF"})


def build_sheet_evidence(
    source_dir: Union[str, Path],
    documents_dir: Union[str, Path],
    cad_ir_root: Union[str, Path],
    output_dir: Union[str, Path],
    raw_export_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Index source records and CAD occurrences under all document View bboxes."""

    source_root = Path(source_dir).expanduser().resolve()
    document_root = Path(documents_dir).expanduser().resolve()
    cad_root = Path(cad_ir_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    resolved_raw = (
        Path(raw_export_path).expanduser().resolve()
        if raw_export_path
        else first_existing_raw_libredwg(cad_root, source_root)
    )

    source_manifest = _read_json(source_root / "manifest.json")
    document_manifest = _read_json(document_root / "manifest.json")
    source_records = _source_record_index(source_root / "source_records.jsonl")
    cad_objects = _cad_object_index(cad_root / "objects.jsonl")
    scopes = _document_scopes(document_root / "documents.jsonl")
    frames = [
        SheetFrame(
            sheet_id=str(scope["sheet_id"]),
            drawing_number=str(scope.get("drawing_number") or ""),
            title=str(scope.get("title") or ""),
            bbox=scope.get("assignment_bbox") or scope["bbox"],
        )
        for scope in scopes
        if scope.get("assignment_bbox") or scope.get("bbox")
    ]
    scopes_by_sheet: Dict[str, Dict[str, Any]] = {}
    for scope in scopes:
        scopes_by_sheet.setdefault(str(scope["sheet_id"]), scope)
    instances, _ = load_instances(cad_root, raw_export_path=resolved_raw)
    bbox_by_path = {
        str(instance.get("instance_id") or ""): instance.get("bbox")
        for instance in instances
        if instance.get("bbox")
    }

    destination.mkdir(parents=True, exist_ok=True)
    relation_path = destination / "evidence_relations.jsonl"
    with relation_path.open("w", encoding="utf-8") as relation_file:
        for occurrence in _read_jsonl(cad_root / "occurrences.jsonl"):
            bbox = _bbox(occurrence.get("bbox")) or _bbox(
                bbox_by_path.get(str(occurrence.get("occurrence_path") or ""))
            )
            if bbox is None:
                continue
            cad_object_ref = str(occurrence.get("object") or "")
            cad_object = cad_objects.get(cad_object_ref)
            if cad_object is None:
                continue
            handle = str(cad_object.get("handle") or "").upper()
            source_record = source_records.get(handle)
            if source_record is None:
                continue

            occurrence_id = "occurrence:" + str(occurrence["occurrence_path"])
            dxf_type = str(cad_object.get("dxf") or source_record.get("dxf_type") or "UNKNOWN")
            object_type = str(cad_object.get("object_type") or source_record.get("record_kind") or "object")
            text = str(cad_object.get("text") or "").strip()

            verdict = assign_bbox(bbox, frames) if frames else {"kind": "unassigned"}
            if verdict.get("kind") != "assigned":
                continue
            winner = verdict["frame"]
            scope = scopes_by_sheet.get(winner.sheet_id)
            if scope is None:
                continue
            relation = _evidence_relation(
                sheet_ref=scope["sheet_id"],
                view_ref=scope["view_id"],
                source_record_id=source_record["source_record_id"],
                occurrence_id=occurrence_id,
                cad_object_ref=cad_object_ref,
                object_type=object_type,
                dxf_type=dxf_type,
            )
            _write_json_line(relation_file, relation.to_dict())
            _accumulate_scope(
                scope=scope,
                relation=relation,
                text=text,
                document_source_refs=scope["document_source_refs"],
            )

    evidence_path = destination / "sheet_evidence.jsonl"
    sheet_summaries: List[Dict[str, Any]] = []
    with evidence_path.open("w", encoding="utf-8") as evidence_file:
        for scope in scopes:
            evidence = _sheet_evidence(scope)
            record = evidence.to_dict()
            _write_json_line(evidence_file, record)
            sheet_summaries.append(
                {
                    "drawing_number": evidence.drawing_number,
                    "sheet_ref": evidence.sheet_ref,
                    "view_ref": evidence.view_ref,
                    "occurrences": evidence.occurrence_count,
                    "unique_source_records": evidence.unique_source_record_count,
                    "key_text_refs": len(evidence.key_text_refs),
                }
            )

    relation_total = sum(int(scope["occurrence_count"]) for scope in scopes)
    summary = {
        "schema_version": SCHEMA_VERSION,
        "sheets": {
            "total": len(scopes),
            "drawing_numbers": [scope["drawing_number"] for scope in scopes],
            "items": sheet_summaries,
        },
        "views": {"total": len(scopes)},
        "evidence_relations": relation_total,
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-sheet-evidence-index",
        "artifact_revision_id": source_manifest["artifact_revision_id"],
        "coordinate_frame_id": source_manifest["coordinate_frame_id"],
        "scope_rule": {
            "bbox_source": "Document Graph Sheet.bbox with raw occurrence supplement",
            "inclusion": "occurrence center in deepest sheet frame",
            "geometry_materialized": False,
        },
        "inputs": {
            "source_dir": str(source_root),
            "documents_dir": str(document_root),
            "cad_ir_root": str(cad_root),
            "document_package_kind": document_manifest.get("package_kind"),
        },
        "outputs": {
            "sheet_evidence": evidence_path.name,
            "evidence_relations": relation_path.name,
            "summary": "summary.json",
        },
        "content_summary": summary,
    }
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    return manifest


def _document_scopes(path: Path) -> List[Dict[str, Any]]:
    documents = list(_read_jsonl(path))
    sheets = {
        item["sheet_id"]: item for item in documents if item.get("object_type") == "Sheet"
    }
    views = [item for item in documents if item.get("object_type") == "View"]
    scopes: List[Dict[str, Any]] = []
    for view in views:
        sheet = sheets.get(view.get("sheet_ref"))
        if sheet is None:
            continue
        assignment_bbox = _bbox(sheet.get("bbox"))
        bbox = _bbox(view.get("bbox")) or assignment_bbox
        if bbox is None and assignment_bbox is None:
            continue
        document_source_refs = {
            reference["source_record_id"]
            for reference in list(sheet.get("source_refs") or [])
            + list(view.get("source_refs") or [])
            if reference.get("source_record_id")
        }
        scopes.append(
            {
                "sheet_id": sheet["sheet_id"],
                "view_id": view["view_id"],
                "drawing_number": str(sheet.get("drawing_number") or ""),
                "title": str(sheet.get("title") or view.get("name") or ""),
                "view_type": str(view.get("view_type") or "unknown"),
                "coordinate_frame_ref": str(
                    view.get("coordinate_frame_ref")
                    or sheet.get("coordinate_frame_ref")
                    or ""
                ),
                "bbox": bbox,
                "assignment_bbox": assignment_bbox or bbox,
                "document_source_refs": document_source_refs,
                "occurrence_count": 0,
                "source_record_ids": set(),
                "object_type_counts": Counter(),
                "dxf_type_counts": Counter(),
                "text_candidates": [],
                "text_candidate_keys": set(),
            }
        )
    return scopes


def _accumulate_scope(
    *,
    scope: Dict[str, Any],
    relation: EvidenceRelation,
    text: str,
    document_source_refs: Set[str],
) -> None:
    scope["occurrence_count"] += 1
    scope["source_record_ids"].add(relation.source_record_id)
    scope["object_type_counts"][relation.object_type] += 1
    scope["dxf_type_counts"][relation.dxf_type] += 1
    if not text or relation.dxf_type not in TEXT_DXF_TYPES:
        return

    candidate_key = (relation.source_record_id, relation.occurrence_id)
    if candidate_key in scope["text_candidate_keys"]:
        return
    scope["text_candidate_keys"].add(candidate_key)
    role, rank = _text_role(
        text=text,
        drawing_number=scope["drawing_number"],
        title=scope["title"],
        is_document_source=relation.source_record_id in document_source_refs,
        dxf_type=relation.dxf_type,
    )
    scope["text_candidates"].append(
        (
            rank,
            -len(_normalise_text(text)),
            relation.occurrence_id,
            KeyTextReference(
                role=role,
                source_record_id=relation.source_record_id,
                occurrence_id=relation.occurrence_id,
                dxf_type=relation.dxf_type,
            ),
        )
    )


def _text_role(
    *,
    text: str,
    drawing_number: str,
    title: str,
    is_document_source: bool,
    dxf_type: str,
) -> Tuple[str, int]:
    normalised = _normalise_text(text)
    if normalised and normalised == _normalise_text(drawing_number):
        return "drawing_number", 0
    title_value = _normalise_text(title)
    if normalised and title_value and (normalised in title_value or title_value in normalised):
        return "drawing_title", 0
    if is_document_source:
        return "document_metadata", 1
    if dxf_type == "ATTRIB":
        return "block_attribute", 2
    if len(normalised) >= 8:
        return "annotation", 3
    return "label", 4


def _sheet_evidence(scope: Mapping[str, Any]) -> SheetViewEvidence:
    candidates = sorted(scope["text_candidates"], key=lambda item: item[:3])
    key_text_refs = [item[3] for item in candidates[:KEY_TEXT_LIMIT]]
    digest = hashlib.sha256(
        (str(scope["sheet_id"]) + "|" + str(scope["view_id"])).encode("utf-8")
    ).hexdigest()[:24]
    return SheetViewEvidence(
        sheet_evidence_id="sheet-evidence:" + digest,
        sheet_ref=str(scope["sheet_id"]),
        view_ref=str(scope["view_id"]),
        drawing_number=str(scope["drawing_number"]),
        title=str(scope["title"]),
        view_type=str(scope["view_type"]),
        coordinate_frame_ref=str(scope["coordinate_frame_ref"]),
        scope_bbox_ref=str(scope["view_id"]) + "#bbox",
        occurrence_count=int(scope["occurrence_count"]),
        unique_source_record_count=len(scope["source_record_ids"]),
        object_type_counts=dict(sorted(scope["object_type_counts"].items())),
        dxf_type_counts=dict(sorted(scope["dxf_type_counts"].items())),
        key_text_refs=key_text_refs,
    )


def _evidence_relation(
    *,
    sheet_ref: str,
    view_ref: str,
    source_record_id: str,
    occurrence_id: str,
    cad_object_ref: str,
    object_type: str,
    dxf_type: str,
) -> EvidenceRelation:
    digest = hashlib.sha256(
        (view_ref + "|" + occurrence_id).encode("utf-8")
    ).hexdigest()[:24]
    return EvidenceRelation(
        evidence_relation_id="evidence-relation:" + digest,
        sheet_ref=sheet_ref,
        view_ref=view_ref,
        source_record_id=source_record_id,
        occurrence_id=occurrence_id,
        cad_object_ref=cad_object_ref,
        object_type=object_type,
        dxf_type=dxf_type,
    )


def _source_record_index(path: Path) -> Dict[str, Dict[str, Any]]:
    return {
        str(record["handle"]).upper(): record for record in _read_jsonl(path)
    }


def _cad_object_index(path: Path) -> Dict[str, Dict[str, Any]]:
    return {str(record["source_id"]): record for record in _read_jsonl(path)}


def _bbox(value: Any) -> Optional[Tuple[float, float, float, float]]:
    if not isinstance(value, list) or len(value) < 4:
        return None
    return (float(value[0]), float(value[1]), float(value[2]), float(value[3]))


def _intersects(
    left: Tuple[float, float, float, float],
    right: Tuple[float, float, float, float],
) -> bool:
    return not (
        left[2] < right[0]
        or left[0] > right[2]
        or left[3] < right[1]
        or left[1] > right[3]
    )


def _normalise_text(value: str) -> str:
    return "".join(character for character in value.strip().lower() if not character.isspace())


def _read_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as source_file:
        return json.load(source_file)


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    iter_jsonl_strict as _read_jsonl,
    write_json as _write_json,
)


def _write_json_line(destination: Any, value: Mapping[str, Any]) -> None:
    destination.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    destination.write("\n")
