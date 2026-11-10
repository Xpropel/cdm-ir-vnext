"""Per-unit build functions used by the selective runner.

The frozen ``build_project`` loop stays in ``project.py`` so existing
full-build fingerprints do not change.  These functions are the same
builders, callable one unit at a time.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from cdm_ir.artifacts import build_artifact_catalog
from cdm_ir.assertions import apply_human_decisions, build_assertion_graph
from cdm_ir.context import build_context_layer
from cdm_ir.contracts import build_semantic_contract
from cdm_ir.documents import build_document_graph
from cdm_ir.documents.partition import (
    first_existing_raw_libredwg,
    partition_sheet_contents,
)
from cdm_ir.documents.title_block_ladder import apply_ladder_to_documents
from cdm_ir.evidence import build_sheet_evidence
from cdm_ir.evidence.coverage import run_coverage_report
from cdm_ir.geometry import build_parametric_geometry
from cdm_ir.indexes import build_project_indexes
from cdm_ir.model import build_building_model
from cdm_ir.observations import build_spatial_semantic_layer
from cdm_ir.observations.block_identity import run_project_block_census
from cdm_ir.spatial.line_buckets import run_project_line_buckets
from cdm_ir.spatial.sheet_regions import run_project_sheet_regions
from cdm_ir.reading import run_reading_stages
from cdm_ir.reading.datums import extract_project_datums
from cdm_ir.reading.notes import NOTES_RULES_FILENAME, extract_notes_rules
from cdm_ir.reading.rebar_notation import parse_pingfa_annotations
from cdm_ir.reading.orchestrator import REBAR_NOTATION_DIRNAME
from cdm_ir.reading.schedules import build_structured_tables
from cdm_ir.reading.scope_binding import bind_scope_to_objects
from cdm_ir.source import build_objectarx_facts, build_source_facts
from cdm_ir.source.registry import build_source_registry
from cdm_ir.spatial.annotation_extractor import run_project_annotation_extraction
from cdm_ir.spatial.axis_extractor import run_project_axis_extraction
from cdm_ir.spatial.dimension_extractor import run_project_dimension_extraction
from cdm_ir.spatial.table_extractor import run_project_table_extraction
from cdm_ir.spatial.network_extractor import run_project_pipe_network_extraction
from cdm_ir.spatial.device_block_extractor import run_project_device_block_extraction
from cdm_ir.storage import build_reference_database

from .context import RunContext, write_json
from .defaults import SCHEMA_VERSION


def build_semantic_contract_unit(ctx: RunContext) -> dict[str, Any]:
    return build_semantic_contract(ctx.layer_dirs["contracts"])


def build_l0_artifacts(ctx: RunContext) -> dict[str, Any]:
    return build_artifact_catalog(
        ctx.drawing,
        ctx.libre_input,
        ctx.objectarx_input,
        ctx.layer_dirs["artifacts"],
    )


def build_l1_libredwg(ctx: RunContext) -> dict[str, Any]:
    return build_source_facts(
        ctx.libre_input,
        ctx.layer_dirs["source_libredwg"],
        source_dwg=ctx.drawing,
    )


def build_l1_objectarx(ctx: RunContext) -> dict[str, Any]:
    return build_objectarx_facts(
        ctx.objectarx_input,
        ctx.layer_dirs["source_objectarx"],
        ctx.drawing,
    )


def build_l1_registry(ctx: RunContext) -> dict[str, Any]:
    return build_source_registry(
        ctx.layer_dirs["source_libredwg"],
        ctx.layer_dirs["source_objectarx"],
        ctx.layer_dirs["source_registry"],
    )


def build_l2_documents(ctx: RunContext) -> dict[str, Any]:
    return build_document_graph(
        ctx.layer_dirs["source_libredwg"],
        ctx.layer_dirs["documents"],
        cad_ir_root=ctx.cad_ir_input,
    )


def build_l2_sheet_packages(ctx: RunContext) -> dict[str, Any]:
    partition_result = partition_sheet_contents(
        documents_dir=ctx.layer_dirs["documents"],
        cad_ir_root=ctx.cad_ir_input,
        raw_export_path=first_existing_raw_libredwg(
            ctx.libre_input, ctx.cad_ir_input
        ),
        output_dir=ctx.layer_dirs["sheet_packages"],
    )
    partition_manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-sheet-content-packages",
        "summary": {
            "frame_count": partition_result.get("frame_count"),
            "gate": partition_result.get("gate"),
            "straddler_count": (partition_result.get("straddlers") or {}).get(
                "count"
            ),
            "unassigned_count": (partition_result.get("unassigned") or {}).get(
                "count"
            ),
        },
    }
    write_json(
        ctx.layer_dirs["sheet_packages"] / "manifest.json", partition_manifest
    )
    return partition_manifest


def build_l2_evidence(ctx: RunContext) -> dict[str, Any]:
    return build_sheet_evidence(
        source_dir=ctx.layer_dirs["source_libredwg"],
        documents_dir=ctx.layer_dirs["documents"],
        cad_ir_root=ctx.cad_ir_input,
        output_dir=ctx.layer_dirs["evidence_index"],
        raw_export_path=first_existing_raw_libredwg(
            ctx.libre_input, ctx.cad_ir_input
        ),
    )


def build_reading_knowledge(ctx: RunContext) -> dict[str, Any]:
    return run_reading_stages(
        documents_dir=ctx.layer_dirs["documents"],
        knowledge_dir=ctx.layer_dirs["knowledge"],
        use_llm=ctx.use_llm,
        annotation_dir=ctx.layer_dirs["annotation_extractor"],
    )


def build_spatial_observations(ctx: RunContext) -> dict[str, Any]:
    return build_spatial_semantic_layer(
        facts_root=ctx.libre_input,
        cad_ir_root=ctx.cad_ir_input,
        documents_dir=ctx.layer_dirs["documents"],
        source_facts_dir=ctx.layer_dirs["source_libredwg"],
        evidence_dir=ctx.layer_dirs["evidence_index"],
        output_dir=ctx.layer_dirs["spatial_observations"],
        building_name=ctx.building_name,
        use_llm=ctx.use_llm,
        knowledge_dir=ctx.layer_dirs["knowledge"],
        axis_extraction_dir=ctx.layer_dirs["axis_extractor"],
        dimension_extraction_dir=ctx.layer_dirs.get("dimension_extractor"),
        annotation_extraction_dir=ctx.layer_dirs.get("annotation_extractor"),
        table_extraction_dir=ctx.layer_dirs.get("table_extractor"),
        disciplines=ctx.disciplines,
    )


def build_llm_adjudication(ctx: RunContext) -> dict[str, Any]:
    from cdm_ir.adjudication import run_llm_adjudication

    return run_llm_adjudication(
        ctx.destination,
        use_llm=ctx.use_llm,
        disciplines=ctx.disciplines,
    )


def build_l5_assertions(ctx: RunContext) -> dict[str, Any]:
    assertion_manifest = build_assertion_graph(
        observations_dir=ctx.layer_dirs["spatial_observations"],
        documents_dir=ctx.layer_dirs["documents"],
        output_dir=ctx.layer_dirs["assertions"],
        knowledge_dir=ctx.layer_dirs["knowledge"],
    )
    scope_binding_result: dict[str, Any] | None = None
    notes_rules_path = ctx.layer_dirs["knowledge"] / NOTES_RULES_FILENAME
    if notes_rules_path.is_file():
        print("[scope_binding] start", flush=True)
        scope_binding_result = bind_scope_to_objects(
            notes_rules_path=notes_rules_path,
            assertions_dir=ctx.layer_dirs["assertions"],
            output_dir=ctx.layer_dirs["knowledge"],
            use_llm=ctx.use_llm,
        )
        assertion_manifest = build_assertion_graph(
            observations_dir=ctx.layer_dirs["spatial_observations"],
            documents_dir=ctx.layer_dirs["documents"],
            output_dir=ctx.layer_dirs["assertions"],
            knowledge_dir=ctx.layer_dirs["knowledge"],
        )
    return {
        "assertion_manifest": assertion_manifest,
        "scope_binding_result": scope_binding_result,
    }


def build_l5_resolution(ctx: RunContext) -> dict[str, Any]:
    return apply_human_decisions(
        assertions_dir=ctx.layer_dirs["assertions"],
        output_dir=ctx.layer_dirs["assertion_resolution"],
    )


def build_l6_model(ctx: RunContext) -> dict[str, Any]:
    return build_building_model(
        spatial_observations_dir=ctx.layer_dirs["spatial_observations"],
        assertions_dir=ctx.layer_dirs["assertion_resolution"],
        output_dir=ctx.layer_dirs["building_model"],
        knowledge_dir=ctx.layer_dirs["knowledge"],
    )


def build_l7_geometry(ctx: RunContext) -> dict[str, Any]:
    return build_parametric_geometry(
        building_model_dir=ctx.layer_dirs["building_model"],
        output_dir=ctx.layer_dirs["geometry"],
        knowledge_dir=ctx.layer_dirs["knowledge"],
        assertion_resolution_dir=ctx.layer_dirs["assertion_resolution"],
    )


def build_l8_context(ctx: RunContext) -> dict[str, Any]:
    return build_context_layer(
        source_dir=ctx.layer_dirs["source_libredwg"],
        documents_dir=ctx.layer_dirs["documents"],
        spatial_observations_dir=ctx.layer_dirs["spatial_observations"],
        assertions_dir=ctx.layer_dirs["assertion_resolution"],
        building_model_dir=ctx.layer_dirs["building_model"],
        geometry_dir=ctx.layer_dirs["geometry"],
        output_dir=ctx.layer_dirs["context"],
    )


def build_indexes(ctx: RunContext) -> dict[str, Any]:
    return build_project_indexes(
        source_dir=ctx.layer_dirs["source_libredwg"],
        documents_dir=ctx.layer_dirs["documents"],
        evidence_dir=ctx.layer_dirs["evidence_index"],
        spatial_observations_dir=ctx.layer_dirs["spatial_observations"],
        assertions_dir=ctx.layer_dirs["assertion_resolution"],
        building_model_dir=ctx.layer_dirs["building_model"],
        source_registry_dir=ctx.layer_dirs["source_registry"],
        artifacts_dir=ctx.layer_dirs["artifacts"],
        output_dir=ctx.layer_dirs["indexes"],
    )


def build_store(ctx: RunContext) -> dict[str, Any]:
    return build_reference_database(
        project_root=ctx.destination,
        output_dir=ctx.layer_dirs["store"],
    )


def build_title_block_ladder(ctx: RunContext) -> dict[str, Any]:
    from cdm_ir.core.io import write_jsonl
    from cdm_ir.core.revision import revision_key as _revision_key
    from cdm_ir.evidence.compat import (
        consumed_presenter_fingerprint,
        stamp_page_contract,
        write_artifact_manifest,
    )
    from cdm_ir.primitives.view_collect import source_record_id as _source_record_id

    dest = ctx.layer_dirs["title_block_ladder"]
    dest.mkdir(parents=True, exist_ok=True)
    summary = apply_ladder_to_documents(
        documents_dir=ctx.layer_dirs["documents"],
        sheet_packages_dir=ctx.layer_dirs["sheet_packages"],
        texts_source=ctx.layer_dirs["source_libredwg"] / "source_records.jsonl",
        use_llm=ctx.use_llm,
    )
    key = _revision_key(
        ctx.layer_dirs["source_libredwg"],
        ctx.layer_dirs["documents"],
        ctx.layer_dirs["sheet_packages"],
    )
    stamped = []
    for item in summary.get("recovered_fields") or ():
        if not isinstance(item, dict):
            continue
        handle = str(item.get("handle") or "TITLE").upper()
        stamped.append(
            stamp_page_contract(
                dict(item),
                drawing_number=handle,
                revision_key=key,
                members=(
                    {
                        "source_record_id": _source_record_id(key, handle),
                        "occurrence_id": f"occurrence:title/{handle}",
                    },
                ),
                schema_id="cdm.title_block_field/1.0.0",
            )
        )
    write_jsonl(dest / "recovered_fields.jsonl", stamped)
    write_artifact_manifest(
        dest / "manifest.json",
        extractor_id="title_block_ladder",
        schema_ids=["cdm.title_block_field/1.0.0"],
        artifact_path=dest / "recovered_fields.jsonl",
        consumed=consumed_presenter_fingerprint(ctx.destination),
        extra=summary,
    )
    print(
        "[title_block_ladder] status=%s recovered=%s"
        % (
            summary.get("status"),
            summary.get("recovered_field_count")
            or len(summary.get("recovered_fields") or []),
        ),
        flush=True,
    )
    return summary


def build_presenter_view(ctx: RunContext) -> dict[str, Any]:
    from cdm_ir.evidence.presenter_view import build_project_view
    from cdm_ir.preview.cli import _libredwg_raw_path

    raw_path = None
    try:
        raw_path = _libredwg_raw_path(ctx.cad_ir_input)
    except FileNotFoundError:
        raw_path = None
    return build_project_view(
        ctx.destination,
        cad_ir_root=ctx.cad_ir_input,
        raw_path=raw_path,
        documents_dir=ctx.layer_dirs["documents"],
        source_dir=ctx.layer_dirs["source_libredwg"],
        sheet_packages_dir=ctx.layer_dirs["sheet_packages"],
    )


def build_axis_extractor(ctx: RunContext) -> dict[str, Any]:
    return run_project_axis_extraction(
        documents_dir=ctx.layer_dirs["documents"],
        cad_ir_root=ctx.cad_ir_input,
        output_dir=ctx.layer_dirs["axis_extractor"],
        facts_root=ctx.layer_dirs["source_libredwg"],
        dimension_extraction_dir=ctx.layer_dirs.get("dimension_extractor"),
        project_root=ctx.destination,
    )


def build_table_extractor(ctx: RunContext) -> dict[str, Any]:
    return run_project_table_extraction(
        documents_dir=ctx.layer_dirs["documents"],
        sheet_packages_dir=ctx.layer_dirs["sheet_packages"],
        source_facts_dir=ctx.layer_dirs["source_libredwg"],
        output_dir=ctx.layer_dirs["table_extractor"],
        axis_extraction_dir=ctx.layer_dirs.get("axis_extractor"),
        project_root=ctx.destination,
    )


def build_annotation_extractor(ctx: RunContext) -> dict[str, Any]:
    return run_project_annotation_extraction(
        documents_dir=ctx.layer_dirs["documents"],
        cad_ir_root=ctx.cad_ir_input,
        output_dir=ctx.layer_dirs["annotation_extractor"],
        facts_root=ctx.layer_dirs["source_libredwg"],
        sheet_regions_dir=ctx.layer_dirs.get("sheet_regions"),
        table_extraction_dir=ctx.layer_dirs.get("table_extractor"),
        project_root=ctx.destination,
    )


def build_dimension_extractor(ctx: RunContext) -> dict[str, Any]:
    return run_project_dimension_extraction(
        documents_dir=ctx.layer_dirs["documents"],
        cad_ir_root=ctx.cad_ir_input,
        output_dir=ctx.layer_dirs["dimension_extractor"],
        facts_root=ctx.layer_dirs["source_libredwg"],
        axis_extraction_dir=ctx.layer_dirs.get("axis_extractor"),
    )


def build_reading_datums(ctx: RunContext) -> dict[str, Any]:
    return extract_project_datums(
        documents_dir=ctx.layer_dirs["documents"],
        knowledge_dir=ctx.layer_dirs["knowledge"],
        use_llm=ctx.use_llm,
    )


def build_reading_schedules(ctx: RunContext) -> dict[str, Any]:
    return build_structured_tables(
        documents_dir=ctx.layer_dirs["documents"],
        knowledge_dir=ctx.layer_dirs["knowledge"],
        use_llm=ctx.use_llm,
    )


def build_reading_notes(ctx: RunContext) -> dict[str, Any]:
    return extract_notes_rules(
        documents_dir=ctx.layer_dirs["documents"],
        knowledge_dir=ctx.layer_dirs["knowledge"],
        use_llm=ctx.use_llm,
    )


def build_coverage_report(ctx: RunContext) -> dict[str, Any]:
    return run_coverage_report(
        output_root=ctx.destination,
        cad_ir_root=ctx.cad_ir_input,
        report_dir=ctx.layer_dirs["coverage_report"],
    )


def build_sheet_regions(ctx: RunContext) -> dict[str, Any]:
    return run_project_sheet_regions(
        documents_dir=ctx.layer_dirs["documents"],
        sheet_packages_dir=ctx.layer_dirs["sheet_packages"],
        source_facts_dir=ctx.layer_dirs["source_libredwg"],
        output_dir=ctx.layer_dirs["sheet_regions"],
        underlay_dir=ctx.layer_dirs.get("underlay_previews"),
        presenter_view_dir=ctx.layer_dirs.get("presenter_view"),
        project_root=ctx.destination,
    )


def build_line_buckets(ctx: RunContext) -> dict[str, Any]:
    return run_project_line_buckets(
        documents_dir=ctx.layer_dirs["documents"],
        cad_ir_root=ctx.cad_ir_input,
        sheet_regions_dir=ctx.layer_dirs["sheet_regions"],
        output_dir=ctx.layer_dirs["line_buckets"],
        facts_root=ctx.layer_dirs["source_libredwg"],
    )


def build_pipe_network(ctx: RunContext) -> dict[str, Any]:
    return run_project_pipe_network_extraction(
        documents_dir=ctx.layer_dirs["documents"],
        cad_ir_root=ctx.cad_ir_input,
        output_dir=ctx.layer_dirs["pipe_network"],
        facts_root=ctx.layer_dirs["source_libredwg"],
        sheet_regions_dir=ctx.layer_dirs.get("sheet_regions"),
        disciplines=ctx.disciplines,
    )


def build_device_blocks(ctx: RunContext) -> dict[str, Any]:
    return run_project_device_block_extraction(
        documents_dir=ctx.layer_dirs["documents"],
        cad_ir_root=ctx.cad_ir_input,
        output_dir=ctx.layer_dirs["device_blocks"],
        facts_root=ctx.layer_dirs["source_libredwg"],
        disciplines=ctx.disciplines,
    )


def build_block_census(ctx: RunContext) -> dict[str, Any]:
    return run_project_block_census(
        documents_dir=ctx.layer_dirs["documents"],
        cad_ir_root=ctx.cad_ir_input,
        sheet_regions_dir=ctx.layer_dirs["sheet_regions"],
        output_dir=ctx.layer_dirs["block_census"],
        dispositions_path=ctx.layer_dirs["coverage_report"] / "dispositions.jsonl",
        facts_root=ctx.layer_dirs["source_libredwg"],
        output_root=ctx.destination,
    )


def build_underlay_previews(ctx: RunContext) -> dict[str, Any]:
    from cdm_ir.preview.cli import run_project_underlay_previews
    from cdm_ir.preview.frame import DEFAULT_SHEET_DPI

    return run_project_underlay_previews(ctx.destination, dpi=DEFAULT_SHEET_DPI)


def build_audit_plot_coverage(ctx: RunContext) -> dict[str, Any]:
    from cdm_ir.audit.plot_coverage import run_plot_coverage
    from cdm_ir.documents.partition import first_existing_raw_libredwg

    raw_path = first_existing_raw_libredwg(ctx.libre_input, ctx.cad_ir_input)
    if raw_path is None:
        raise FileNotFoundError(
            f"缺少 LibreDWG raw: libre={ctx.libre_input} cad_ir={ctx.cad_ir_input}"
        )
    return run_plot_coverage(
        ctx.destination,
        raw_path=raw_path,
        packages_dir=ctx.layer_dirs["sheet_packages"],
        report_dir=ctx.layer_dirs["audit_plot_coverage"],
    )


def build_reading_rebar(ctx: RunContext) -> dict[str, Any]:
    knowledge = ctx.layer_dirs["knowledge"]
    return parse_pingfa_annotations(
        documents_dir=ctx.layer_dirs["documents"],
        knowledge_dir=knowledge,
        output_dir=knowledge / REBAR_NOTATION_DIRNAME,
        use_llm=ctx.use_llm,
        annotation_dir=ctx.layer_dirs["annotation_extractor"],
    )


def build_assembly_index(ctx: RunContext) -> dict[str, Any]:
    from cdm_ir.assembly.harvest import run_project_assembly_index

    return run_project_assembly_index(ctx.destination)


def build_solid_objects(ctx: RunContext) -> dict[str, Any]:
    from cdm_ir.solids.project import run_project_solid_objects

    return run_project_solid_objects(ctx.destination) or {}


def build_opening_height(ctx: RunContext) -> dict[str, Any]:
    from cdm_ir.disciplines.architecture.extractors.opening_height import (
        run_project_opening_height,
    )

    return run_project_opening_height(ctx.destination)


STAGE_BUILDERS: dict[str, Callable[[RunContext], dict[str, Any]]] = {
    "semantic_contract": build_semantic_contract_unit,
    "L0_artifacts": build_l0_artifacts,
    "L1_libredwg_facts": build_l1_libredwg,
    "L1_objectarx_facts": build_l1_objectarx,
    "L1_source_registry": build_l1_registry,
    "L2_document_graph": build_l2_documents,
    "L2_sheet_packages": build_l2_sheet_packages,
    "L2_evidence_index": build_l2_evidence,
    "reading_knowledge": build_reading_knowledge,
    "L3_L4_spatial_observations": build_spatial_observations,
    "llm_adjudication": build_llm_adjudication,
    "L5_assertions": build_l5_assertions,
    "L5_assertion_resolution": build_l5_resolution,
    "L6_building_model": build_l6_model,
    "L7_geometry": build_l7_geometry,
    "L8_context": build_l8_context,
    "project_indexes": build_indexes,
    "project_store": build_store,
    "title_block_extractor": build_title_block_ladder,
    "presenter_view": build_presenter_view,
    "axis_extractor": build_axis_extractor,
    "table_extractor": build_table_extractor,
    "annotation_extractor": build_annotation_extractor,
    "dimension_extractor": build_dimension_extractor,
    "reading.datums": build_reading_datums,
    "reading.schedules": build_reading_schedules,
    "reading.notes": build_reading_notes,
    "reading.rebar": build_reading_rebar,
    "region_extractor": build_sheet_regions,
    "coverage_report": build_coverage_report,
    "line_bucket_extractor": build_line_buckets,
    "block_census_extractor": build_block_census,
    "pipe_network": build_pipe_network,
    "device_blocks": build_device_blocks,
    "underlay_previews": build_underlay_previews,
    "audit_plot_coverage": build_audit_plot_coverage,
    "assembly_index": build_assembly_index,
    "solid_objects": build_solid_objects,
    "opening_height": build_opening_height,
}


def _build_embedded_extractor_projection(extractor_id: str):
    def build(ctx: RunContext) -> dict[str, Any]:
        from cdm_ir.extractors.registry import write_extractor_projection

        return write_extractor_projection(ctx.destination, extractor_id)

    return build


def _register_embedded_extractor_builders() -> None:
    from cdm_ir.extractors.manifests import EMBEDDED_PIPELINE_IDS

    for extractor_id in EMBEDDED_PIPELINE_IDS:
        STAGE_BUILDERS.setdefault(
            extractor_id, _build_embedded_extractor_projection(extractor_id)
        )


_register_embedded_extractor_builders()


def _register_structure_specialist_builders() -> None:
    from cdm_ir.extractors.manifests import STRUCTURE_SPECIALIST_EXTRACTOR_IDS

    for extractor_id in STRUCTURE_SPECIALIST_EXTRACTOR_IDS:
        STAGE_BUILDERS.setdefault(
            extractor_id, _build_embedded_extractor_projection(extractor_id)
        )


_register_structure_specialist_builders()


def builder_for(unit_id: str) -> Callable[[RunContext], dict[str, Any]]:
    try:
        return STAGE_BUILDERS[unit_id]
    except KeyError as error:
        raise KeyError(f"no builder registered for {unit_id}") from error


def params_for(ctx: RunContext, keys: tuple[str, ...]) -> dict[str, Any]:
    values = {
        "use_llm": ctx.use_llm,
        "building_name": ctx.building_name,
        "disciplines": list(ctx.disciplines),
    }
    return {key: values[key] for key in keys}


def code_paths_for(ctx: RunContext, relative: tuple[str, ...]) -> tuple[Path, ...]:
    """手列清单 ∪ import 闭包：改到传递依赖的文件同样触发重跑。"""

    from .code_closure import expand_code_paths

    listed = tuple(ctx.code_root / item for item in relative)
    return expand_code_paths(ctx.code_root, listed)
