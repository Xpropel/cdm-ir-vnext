"""Project-level manifest assembly.  Does not run modules."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from .defaults import SCHEMA_VERSION
from .units import UNITS, default_pipeline_ids


def stage_directory_map() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for unit in UNITS:
        if unit.in_default_pipeline and unit.output_keys:
            mapping[unit.id] = unit.output_keys[0]
    return mapping


def project_manifest(
    *,
    drawing: Path,
    libre_input: Path,
    cad_ir_input: Path,
    objectarx_input: Path,
    destination: Path,
    layer_dirs: Mapping[str, Path],
    stage_manifests: Mapping[str, Mapping[str, Any]],
    building_name: str,
    use_llm: bool,
    incremental: bool = False,
    reused_fingerprints: Mapping[str, str] | None = None,
    disciplines: Sequence[str] = ("structure",),
) -> dict[str, Any]:
    reused_fingerprints = reused_fingerprints or {}
    artifact_summary = summary_of(stage_manifests.get("L0_artifacts") or {})
    libre_summary = summary_of(stage_manifests.get("L1_libredwg_facts") or {})
    objectarx_summary = summary_of(stage_manifests.get("L1_objectarx_facts") or {})
    document_summary = summary_of(stage_manifests.get("L2_document_graph") or {})
    spatial_summary = summary_of(
        stage_manifests.get("L3_L4_spatial_observations") or {}
    )
    assertion_summary = summary_of(stage_manifests.get("L5_assertions") or {})
    assertion_resolution_summary = summary_of(
        stage_manifests.get("L5_assertion_resolution") or {}
    )
    model_summary = summary_of(stage_manifests.get("L6_building_model") or {})
    geometry_summary = summary_of(stage_manifests.get("L7_geometry") or {})
    context_summary = summary_of(stage_manifests.get("L8_context") or {})
    store_summary = summary_of(stage_manifests.get("project_store") or {})
    reading_summary = summary_of(stage_manifests.get("reading_knowledge") or {})

    layers = {}
    for stage, directory in stage_directory_map().items():
        if directory not in layer_dirs or stage not in stage_manifests:
            continue
        dest = layer_dirs[directory]
        manifest_path = dest / "manifest.json"
        layers[stage] = {
            "directory": str(dest.relative_to(destination)),
            "manifest": (
                str(manifest_path.relative_to(destination))
                if dest.exists()
                else str(Path(directory) / "manifest.json")
            ),
            "summary": summary_of(stage_manifests[stage]),
            **(
                {"reused_from_fingerprint": reused_fingerprints[stage]}
                if stage in reused_fingerprints
                else {}
            ),
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-project",
        "project_scope": {
            "discipline": (
                "structural"
                if not disciplines or disciplines[0] == "structure"
                else disciplines[0]
            ),
            "disciplines": list(disciplines) or ["structure"],
            "building_name": building_name,
            "input_drawing": str(drawing),
            "raw_inputs": {
                "libredwg": str(libre_input),
                "libredwg_cad_ir": str(cad_ir_input),
                "objectarx": str(objectarx_input),
            },
            "llm_semantic_proposals_enabled": use_llm,
            "incremental_build_enabled": incremental,
            "execution": "modular_composition",
        },
        "pipeline": list(default_pipeline_ids()),
        "storage_policy": {
            "canonical_records_live_in_layer_packages": True,
            "project_manifest_expands_records": False,
            "large_lists_use_reference_chunks": True,
            "raw_exports_are_referenced_not_copied": True,
        },
        "entrypoints": {
            "run": "python -m cdm_ir run",
            "list": "python -m cdm_ir list",
            "build_project": "tools/build_project.py",
            "query_source": "tools/query_source.py",
            "query_documents": "tools/query_documents.py",
            "query_store": "tools/query_store.py",
            "query_semantic_context": "tools/query_project.py",
            "record_human_decision": "tools/record_human_decision.py",
            "apply_human_decisions": "tools/apply_human_decisions.py",
        },
        "layers": layers,
        "project_summary": {
            "drawing_artifacts": artifact_summary.get("drawing_artifacts", 0),
            "raw_exports": artifact_summary.get("raw_exports", 0),
            "source_records": {
                "libredwg": nested(libre_summary, "records", "total"),
                "objectarx": nested(objectarx_summary, "records", "total"),
            },
            "sheets": nested(document_summary, "sheets", "total"),
            "document_objects": nested(document_summary, "documents", "total"),
            "reading_knowledge": {
                "llm_call_total": reading_summary.get("llm_call_total", 0),
                "project_datums_resolved": reading_summary.get(
                    "project_datums_resolved", []
                ),
                "structured_table_kinds": reading_summary.get(
                    "structured_table_kinds", []
                ),
            },
            "spatial_objects": spatial_summary.get("spatial_object_count", 0),
            "candidate_groups": spatial_summary.get("candidate_group_count", 0),
            "assertions": assertion_summary.get("assertions", 0),
            "conflicts": assertion_summary.get("conflicts", 0),
            "property_selections": sum(
                assertion_resolution_summary.get(
                    "property_selections_by_status", {}
                ).values()
            ),
            "building_objects": nested(model_summary, "building_objects", "total"),
            "parametric_geometries": geometry_summary.get(
                "parametric_geometries", 0
            ),
            "cards": nested(context_summary, "cards", "total"),
            "reference_database": {
                "object_locators": store_summary.get("object_locators", 0),
                "relations": store_summary.get("relations", 0),
                "size_bytes": store_summary.get("database_size_bytes", 0),
            },
        },
        "outputs": {
            "capability_catalog": "capability_catalog.json",
        },
    }


def capability_catalog(
    manifests: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    spatial = summary_of(manifests.get("L3_L4_spatial_observations") or {})
    model = summary_of(manifests.get("L6_building_model") or {})
    cards = summary_of(manifests.get("L8_context") or {})
    candidate_kinds = spatial.get("candidate_kind_counts") or {}
    object_types = (model.get("building_objects") or {}).get("by_type") or {}
    card_types = (cards.get("cards") or {}).get("by_type") or {}
    document = summary_of(manifests.get("L2_document_graph") or {})
    assertion = summary_of(manifests.get("L5_assertions") or {})
    geometry = summary_of(manifests.get("L7_geometry") or {})
    axis_label_counts = spatial.get("grid_axis_label_status_counts") or {}
    evidenced_label_states = {"evidenced_direct", "observed_axis_text"}
    if axis_label_counts and set(axis_label_counts) <= evidenced_label_states:
        wp07_status = "implemented"
    elif set(axis_label_counts) & evidenced_label_states:
        wp07_status = "implemented_with_partially_evidenced_axis_labels"
    else:
        wp07_status = "implemented_with_provisional_axis_labels"
    wp07_result = f"{spatial.get('grid_object_count', 0)} grid objects"
    if axis_label_counts:
        wp07_result += "; axis label status " + ", ".join(
            f"{status}×{count}"
            for status, count in sorted(axis_label_counts.items())
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "object_type": "ProjectCapabilityCatalog",
        "principle": "Only materialized facts are counted; absent evidence remains absent.",
        "implemented_layers": [
            "L0 Artifact",
            "L1 Typed Source Fact and dual-engine registry",
            "L2 Document Graph",
            "L3 Spatial Backbone",
            "L4 Observation",
            "L5 Evidence Assertion Conflict Resolution",
            "L6 Building Object",
            "L7 Parametric Geometry",
            "L8 Cards ContextPack Query",
        ],
        "observed_candidate_kinds": dict(sorted(candidate_kinds.items())),
        "materialized_building_object_types": dict(sorted(object_types.items())),
        "materialized_card_types": dict(sorted(card_types.items())),
        "work_package_execution": [
            {"work_package": "WP00", "status": "implemented", "result": "semantic contract and project manifest"},
            {"work_package": "WP01", "status": "intentionally_deferred", "result": "ground-truth and evaluation work excluded by current scope"},
            {"work_package": "WP02", "status": "implemented", "result": "dual-engine typed facts and source registry"},
            {"work_package": "WP03", "status": "implemented", "result": f"{nested(document, 'drawing_directory', 'declared_sheet_count')} declared sheets"},
            {"work_package": "WP04", "status": "implemented", "result": f"{nested(document, 'sheets', 'total')} materialized sheets"},
            {"work_package": "WP05", "status": "implemented", "result": "views, regions, tables, annotations, and references"},
            {
                "work_package": "WP06",
                "status": (
                    "implemented"
                    if not spatial.get("unresolved_semantic_level_count")
                    else "implemented_with_unresolved_levels"
                ),
                "result": (
                    "project, building, levels, storeys, and scopes; "
                    f"{spatial.get('level_elevation_resolved_count', 0)} semantic "
                    "level(s) resolved from document evidence, "
                    f"{spatial.get('unresolved_semantic_level_count', 0)} left "
                    "unresolved"
                ),
            },
            {"work_package": "WP07", "status": wp07_status, "result": wp07_result},
            {"work_package": "WP08", "status": "implemented", "result": "shared layered semantic contract"},
            {"work_package": "WP09", "status": "implemented", "result": "text, table, field, scope, and binding observations"},
            {"work_package": "WP10", "status": "implemented", "result": f"{candidate_kinds.get('column', 0)} column candidates"},
            {"work_package": "WP11", "status": "implemented_with_alternatives", "result": "column schedule observations, scope, material, and ambiguous reinforcement candidates"},
            {"work_package": "WP12", "status": "implemented", "result": "column types, runs, and design segments"},
            {"work_package": "WP13", "status": "implemented_for_supported_parameters", "result": f"{geometry.get('parametric_geometries', 0)} parametric geometries"},
            {"work_package": "WP14", "status": "implemented", "result": f"{assertion.get('assertions', 0)} assertions and {assertion.get('conflicts', 0)} conflicts"},
            {"work_package": "WP15", "status": "implemented", "result": f"{nested(cards, 'cards', 'total')} compact cards"},
            {"work_package": "WP16", "status": "integration_implemented_regression_deferred", "result": "modular composition of L0-L8 units and project store"},
            {"work_package": "WP17", "status": "evidence_driven_partial", "result": "beam and slab observations; pile and pile-cap vertical chain where evidence permits"},
        ],
        "known_data_flow_bypasses": [
            {
                "id": "observation-layer-reads-raw-libredwg",
                "statement": (
                    "L3/L4 观察层当前直读原始 libredwg 结果目录（facts_root），"
                    "绕过 L1 类型化来源事实；按架构审查 P1-5 短期措施先如实声明，"
                    "数据流暂不改动。"
                ),
            }
        ],
        "unsupported_or_unresolved_policy": {
            "missing_material": "unknown_not_defaulted",
            "missing_elevation": "unresolved_no_geometry_height_fabrication",
            "ambiguous_table_binding": "alternatives_retained",
            "insufficient_component_evidence": "candidate_or_empty_result",
        },
        "intentionally_not_executed": [
            "validation",
            "regression_testing",
            "diagnostics",
            "performance_benchmarking",
            "commercial_ui",
        ],
    }


def summary_of(manifest: Mapping[str, Any]) -> dict[str, Any]:
    value = manifest.get("content_summary") or manifest.get("summary") or {}
    return dict(value) if isinstance(value, Mapping) else {}


def nested(value: Mapping[str, Any], first: str, second: str) -> Any:
    inner = value.get(first)
    return inner.get(second, 0) if isinstance(inner, Mapping) else 0


# Backward-compatible aliases used by older imports.
_project_manifest = project_manifest
_capability_catalog = capability_catalog
_summary = summary_of
_nested = nested
