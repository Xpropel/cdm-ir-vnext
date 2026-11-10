"""Compile the first functional CDM-IR package for one LibreDWG drawing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cdm_ir.documents import build_document_graph
from cdm_ir.evidence import build_sheet_evidence
from cdm_ir.observations import build_spatial_observations
from cdm_ir.pipeline.defaults import (
    DEFAULT_LIBREDWG_CAD_IR_ROOT,
    DEFAULT_LIBREDWG_ROOT,
    DEFAULT_OUTPUT_ROOT,
    require_env_path,
)
from cdm_ir.reading import run_reading_stages
from cdm_ir.source import build_source_facts


def _sample_source_dwg(libredwg_root: Path) -> Path | None:
    manifest_path = libredwg_root / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    source = manifest.get("source") or {}
    for key in ("dwg_path", "path", "file"):
        value = source.get(key)
        if value:
            return Path(value).expanduser()
    return None


DEFAULT_CAD_IR_ROOT = DEFAULT_LIBREDWG_CAD_IR_ROOT


def build_sample(
    libredwg_root: str | Path | None = None,
    cad_ir_root: str | Path | None = None,
    output_root: str | Path | None = None,
    *,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Build L1-L4 results for every Sheet in one LibreDWG drawing.

    The combined manifest references each layer's files instead of copying
    their records into another expanded representation.
    """

    source_input = Path(
        libredwg_root if libredwg_root is not None else require_env_path("CDM_IR_LIBREDWG_ROOT")
    ).expanduser().resolve()
    cad_ir_input = Path(
        cad_ir_root if cad_ir_root is not None else require_env_path("CDM_IR_CAD_IR_ROOT")
    ).expanduser().resolve()
    destination = Path(
        output_root if output_root is not None else require_env_path("CDM_IR_OUTPUT_ROOT")
    ).expanduser().resolve()
    source_output = destination / "source"
    documents_output = destination / "documents"
    evidence_output = destination / "evidence"
    knowledge_output = destination / "knowledge"
    spatial_output = destination / "spatial-observations"

    source_manifest = build_source_facts(
        source_input,
        source_output,
        source_dwg=_sample_source_dwg(source_input),
    )
    document_manifest = build_document_graph(
        source_output,
        documents_output,
        cad_ir_root=cad_ir_input,
    )
    evidence_manifest = build_sheet_evidence(
        source_dir=source_output,
        documents_dir=documents_output,
        cad_ir_root=cad_ir_input,
        output_dir=evidence_output,
    )
    reading_manifest = run_reading_stages(
        documents_dir=documents_output,
        knowledge_dir=knowledge_output,
        use_llm=use_llm,
    )
    spatial_manifest = build_spatial_observations(
        facts_root=source_input,
        cad_ir_root=cad_ir_input,
        source_facts_dir=source_output,
        documents_dir=documents_output,
        evidence_dir=evidence_output,
        output_dir=spatial_output,
        use_llm=use_llm,
        knowledge_dir=knowledge_output,
    )

    source_summary = source_manifest["content_summary"]
    document_summary = document_manifest["content_summary"]
    evidence_summary = evidence_manifest["content_summary"]
    spatial_summary = spatial_manifest["summary"]
    package = {
        "schema_version": "0.1.0",
        "package_kind": "cdm-ir-functional-sample",
        "source": {
            "dwg_path": source_manifest["source"]["dwg_path"],
            "dwg_sha256": source_manifest["source"]["dwg_sha256"],
            "libredwg_result_root": str(source_input),
            "cad_ir_root": str(cad_ir_input),
        },
        "pipeline": [
            "typed_source_facts",
            "document_graph",
            "sheet_evidence_index",
            "reading_knowledge",
            "all_sheet_spatial_backbone_and_observations",
        ],
        "layers": {
            "typed_source_facts": {
                "directory": "source",
                "manifest": "source/manifest.json",
                "records": source_summary["records"],
                "relations": source_summary["relations"],
            },
            "document_graph": {
                "directory": "documents",
                "manifest": "documents/manifest.json",
                "documents": document_summary["documents"],
                "relations": document_summary["relations"],
                "sheets": document_summary["sheets"],
                "sheet_contexts": document_summary["sheet_contexts"],
            },
            "sheet_evidence_index": {
                "directory": "evidence",
                "manifest": "evidence/manifest.json",
                "sheets": evidence_summary["sheets"],
                "views": evidence_summary["views"],
                "evidence_relations": evidence_summary["evidence_relations"],
            },
            "reading_knowledge": {
                "directory": "knowledge",
                "manifest": "knowledge/reading_trace.json",
                "status": (reading_manifest.get("summary") or {}).get(
                    "llm_call_total"
                ),
                "artifacts": reading_manifest.get("artifacts"),
            },
            "spatial_observations": {
                "directory": "spatial-observations",
                "manifest": "spatial-observations/manifest.json",
                "spatial_objects": {
                    "total": spatial_summary["spatial_object_count"],
                    "by_type": spatial_summary["spatial_object_type_counts"],
                },
                "observations": {
                    "total": spatial_summary["observation_count"],
                    "by_type": spatial_summary["observation_type_counts"],
                },
                "spatial_relations": spatial_summary["spatial_relation_count"],
                "llm_semantic_task": spatial_summary["llm_semantic_task"],
            },
        },
        "sheet_coverage": {
            "mode": "all_sheets",
            "total": spatial_summary["sheet_count"],
            "drawing_numbers": spatial_summary["drawing_numbers"],
            "observation_type_counts": spatial_summary[
                "observation_type_counts"
            ],
            "resolved_scope_drawings": spatial_summary[
                "resolved_scope_drawings"
            ],
            "building_ref": spatial_summary["building_ref"],
            "building_name": spatial_summary["building_name"],
        },
    }
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "manifest.json").write_text(
        json.dumps(package, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return package
