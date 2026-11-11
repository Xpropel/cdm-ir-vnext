"""Compile all Document Graph Sheet contexts into L3/L4 CDM-IR records."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.llm import LLMProvider, LLMProviderError
from cdm_ir.llm.proposals import (
    SEMANTIC_PROPOSAL_OUTPUT_SCHEMA,
    decode_semantic_proposal,
)
from cdm_ir.spatial import (
    Building,
    CoordinateFrame,
    Level,
    Project,
    SpatialRelation,
    Storey,
    ViewPlacement,
)
from cdm_ir.disciplines import collect_candidates
from cdm_ir.extractors.registry import identity_runs_for, project_candidates_by_extractor
from cdm_ir.pipeline.defaults import require_env_path
from cdm_ir.source.units import normalise_unit_context
from cdm_ir.spatial.grids import (
    build_grid_graph,
)

from cdm_ir.disciplines.structure.candidates import collect_candidate_groups
from .labels import disambiguate_label_assignments
from .levels import (
    apply_level_resolutions,
    ensure_pile_top_levels,
    resolve_level_elevations,
)
from .storey_heights import (
    collect_storey_height_schedule,
    ensure_schedule_levels,
)
from .models import SheetObservation


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FACTS_ROOT = None
DEFAULT_CAD_IR_ROOT = None
# 误调用防护（审查 Q8）：默认输出指向草稿目录，避免默认参数直跑污染正式产物 outputs/测试图。
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "outputs" / "scratch" / "spatial-observations"
DEFAULT_SOURCE_FACTS_DIR = PROJECT_ROOT / "outputs" / "scratch" / "source"
DEFAULT_DOCUMENTS_DIR = PROJECT_ROOT / "outputs" / "scratch" / "documents"
DEFAULT_EVIDENCE_DIR = PROJECT_ROOT / "outputs" / "scratch" / "evidence"


OBSERVATION_DEFINITIONS: dict[str, tuple[str, str, str]] = {
    "general_notes": (
        "NoteSheetObservation",
        "notes_or_directory",
        "drawing_notes",
    ),
    "schedule_or_list": (
        "RiskListObservation",
        "risk_schedule",
        "construction_risk_item",
    ),
    "pile_plan": (
        "PilePlanObservation",
        "pile_layout",
        "prestressed_concrete_pile",
    ),
    "pile_cap_plan": (
        "FoundationPlanObservation",
        "foundation_layout",
        "pile_cap_foundation",
    ),
    "column_plan": (
        "ColumnPlanObservation",
        "column_layout",
        "structural_column",
    ),
    "beam_plan": (
        "BeamPlanObservation",
        "beam_reinforcement_layout",
        "structural_beam",
    ),
    "slab_plan": (
        "SlabPlanObservation",
        "slab_reinforcement_layout",
        "structural_slab",
    ),
    "structural_plan": (
        "StructuralPlanObservation",
        "structural_layout",
        "structural_member",
    ),
    "architecture_plan": (
        "ArchitecturePlanObservation",
        "architecture_layout",
        "architectural_opening",
    ),
    "lighting_plan": (
        "LightingPlanObservation",
        "lighting_layout",
        "electrical_device",
    ),
    "power_plan": (
        "PowerPlanObservation",
        "power_layout",
        "electrical_device",
    ),
    "weak_current_plan": (
        "WeakCurrentPlanObservation",
        "weak_current_layout",
        "electrical_device",
    ),
    "lightning_plan": (
        "LightningPlanObservation",
        "lightning_layout",
        "electrical_device",
    ),
    "duct_plan": (
        "DuctPlanObservation",
        "duct_layout",
        "hvac_duct",
    ),
    "water_plan": (
        "WaterPlanObservation",
        "water_supply_layout",
        "plumbing_run",
    ),
    "drainage_plan": (
        "DrainagePlanObservation",
        "drainage_layout",
        "plumbing_run",
    ),
    "fire_hydrant_plan": (
        "FireHydrantPlanObservation",
        "fire_hydrant_layout",
        "plumbing_run",
    ),
    "sprinkler_plan": (
        "SprinklerPlanObservation",
        "sprinkler_layout",
        "plumbing_run",
    ),
    "water_drainage_plan": (
        "WaterDrainagePlanObservation",
        "water_drainage_layout",
        "plumbing_run",
    ),
}

PLAN_SCOPE_VIEW_TYPES = {
    "column_plan",
    "beam_plan",
    "slab_plan",
    "pile_plan",
    "pile_cap_plan",
    "structural_plan",
    "architecture_plan",
    "lighting_plan",
    "power_plan",
    "weak_current_plan",
    "lightning_plan",
    "duct_plan",
    "water_plan",
    "drainage_plan",
    "fire_hydrant_plan",
    "sprinkler_plan",
    "water_drainage_plan",
}
PLAN_TITLE_SUFFIX_RE = re.compile(
    r"(?:柱(?:子)?(?:平面)?布置图|柱平面图|柱(?:平面)?配筋图|(?:墙)?柱(?:平面)?定位图|"
    r"梁(?:平面)?配筋图|"
    r"板(?:平面)?配筋图|结构平面布置图|结构平面图|基础平面布置图|"
    r"承台平面布置图|桩平面布置图|桩布置图|平面布置图|配筋图|布置图|平面图)$"
)
# Plan views whose title elevation is a structural one ("标高4.150m处现浇板配筋图": its slab
# notes say 现浇板面结构标高4.150); only these read "标高X处<subject>" as the elevation X.
STRUCTURE_SCOPE_VIEW_TYPES = frozenset(
    {"column_plan", "beam_plan", "slab_plan", "pile_plan", "pile_cap_plan", "structural_plan"}
)
_STATED_ELEVATION_AT_RE = re.compile(
    r"(?P<level>标高[▽▼]?[+＋\-−±]?\d+(?:\.\d+)?(?:m|米)?"
    r"|[▽▼]?[+＋\-−±]?\d+\.\d+(?:m|米)?(?:标高)?)处(?P<subject>.*)"
)
# What follows 处 names the members drawn there (楼面, 现浇, 吊车梁、车档); a number, a range,
# an open bound or a relative word means the title says more than one elevation.
_NOT_A_SUBJECT_RE = re.compile(r"\d|~|-|至|到|以上|以下|以内|之间|范围|降|升|抬|高差|相对|低于|高于|标高")
# Words of a drawing name: a token still holding one after the suffix is cut is a piece of a
# title ("地下水池墙柱平面定位及"), not the name of a level.
_TITLE_FRAGMENT_RE = re.compile(r"平面|定位|配筋|布置|模板|大样|详图|示意|施工图|[及和与、]$")
_NAMED_STOREY_IN_TITLE_RE = re.compile(
    r"(地下[一二三四五六七八九十百零〇两\d]+层|"
    r"地上[一二三四五六七八九十百零〇两\d]+层|"
    r"[一二三四五六七八九十百零〇两\d]+层|屋面)"
)
EXPLICIT_ELEVATION_RE = re.compile(
    r"^(?:标高)?[▽▼]?(?P<sign>[+＋\-−±]?)(?P<value>\d+(?:\.\d+)?)"
    r"(?:m|米)?(?:标高)?$",
    re.IGNORECASE,
)
SEMANTIC_LEVEL_TOKEN_RE = re.compile(
    r"^(?:(?:B|F)\d+|RF|R|[一二三四五六七八九十百零〇两]+)(?:层)?$",
    re.IGNORECASE,
)


def build_spatial_observations(
    facts_root: str | Path | None = None,
    cad_ir_root: str | Path | None = None,
    documents_dir: str | Path | None = DEFAULT_DOCUMENTS_DIR,
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    *,
    source_facts_dir: str | Path | None = None,
    evidence_dir: str | Path | None = DEFAULT_EVIDENCE_DIR,
    drawing_numbers: Iterable[str] | None = None,
    building_name: str = "未命名建筑",
    use_llm: bool = True,
    knowledge_dir: str | Path | None = None,
    axis_extraction_dir: str | Path | None = None,
    dimension_extraction_dir: str | Path | None = None,
    annotation_extraction_dir: str | Path | None = None,
    table_extraction_dir: str | Path | None = None,
    disciplines: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Build one primary Observation for every selected Document Graph Sheet.

    The default selection is the complete Sheet set. ``drawing_numbers`` may
    restrict the build without changing the default all-Sheet behavior.
    """

    requested_facts_path = Path(
        facts_root if facts_root is not None else require_env_path("CDM_IR_LIBREDWG_ROOT")
    ).resolve()
    cad_ir_path = Path(
        cad_ir_root if cad_ir_root is not None else require_env_path("CDM_IR_CAD_IR_ROOT")
    ).resolve()
    output_path = Path(output_dir).resolve()
    document_path = (
        Path(documents_dir).resolve() if documents_dir else DEFAULT_DOCUMENTS_DIR.resolve()
    )
    evidence_path = Path(evidence_dir).resolve() if evidence_dir else None
    typed_facts_path = _resolve_typed_facts_path(
        requested_facts_path,
        source_facts_dir,
    )
    coordinate_units = _typed_coordinate_units(typed_facts_path)
    facts_path = _resolve_parser_facts_path(requested_facts_path)

    source_manifest = _read_json(facts_path / "manifest.json")
    cad_ir_manifest = _read_json(cad_ir_path / "manifest.json")
    source_hash = source_manifest["source"]["sha256"]
    revision_key = source_hash[:16]
    artifact_revision_ref = f"artifact-revision:sha256:{source_hash}"

    contexts = _load_sheet_contexts(document_path)
    if drawing_numbers is not None:
        selected_numbers = {number.upper() for number in drawing_numbers}
        contexts = [
            context
            for context in contexts
            if str(context.get("drawing_number", "")).upper() in selected_numbers
        ]

    fact_records_path = (
        typed_facts_path / "source_records.jsonl"
        if typed_facts_path is not None
        else facts_path / "objects.jsonl"
    )
    spatial_facts = _select_spatial_facts(
        fact_records_path,
        revision_key=revision_key,
        building_name=building_name,
    )

    building_identity = _building_identity(building_name)
    building_key = str(building_identity["key"])
    building_display_name = str(building_identity["name"])
    project_id = f"project:{revision_key}"
    building_id = f"building:{revision_key}:{building_key}"
    frame_id = f"coordinate-frame:{revision_key}:{building_key}:building-local"
    semantic_proposal_ref = f"semantic-proposal:{revision_key}:all-sheets"

    context_evidence = {
        str(context["drawing_number"]): _source_record_refs(context)
        for context in contexts
    }
    document_scope_sources = _load_document_scope_sources(document_path)
    storey_schedule = collect_storey_height_schedule(document_path)
    all_context_evidence = _unique_refs(
        ref
        for refs in context_evidence.values()
        for ref in refs
    )
    building_evidence = _fact_refs(spatial_facts, "building_name")
    precomputed_axes = None
    if axis_extraction_dir is not None:
        from cdm_ir.spatial.axis_extractor import load_axis_observations

        loaded = load_axis_observations(axis_extraction_dir)
        if loaded:
            precomputed_axes = loaded
    grid_records, grid_relations, grid_index = build_grid_graph(
        revision_key=revision_key,
        building_ref=building_id,
        building_name=building_display_name,
        coordinate_frame_ref=frame_id,
        contexts=contexts,
        cad_ir_root=cad_ir_path,
        raw_libredwg_path=_raw_libredwg_payload_path(facts_path, cad_ir_path),
        precomputed_detections=precomputed_axes,
        dimension_extraction_dir=dimension_extraction_dir,
    )
    grid_evidence = (
        tuple(grid_records[0]["evidence_refs"])
        if grid_records
        else ()
    )
    north = grid_index.get("north_orientation") or {}
    north_refs = tuple(north.get("evidence_refs") or ())
    frame_record = CoordinateFrame(
        coordinate_frame_id=frame_id,
        building_ref=building_id,
        name=f"{building_display_name}局部坐标系",
        evidence_refs=_unique_refs((*building_evidence, *grid_evidence, *north_refs)),
        length_unit=(
            coordinate_units.get("name")
            if coordinate_units.get("scale_to_meters") is not None
            else None
        ),
        unit_scale_to_meters=coordinate_units.get("scale_to_meters"),
        source_length_unit=coordinate_units.get("name"),
        source_unit_status=str(coordinate_units.get("status") or "unresolved"),
        unit_resolution_basis=coordinate_units.get("basis"),
    ).to_record()
    if north:
        frame_record["north_orientation"] = dict(north)

    spatial_objects: list[dict[str, Any]] = [
        Project(
            project_id=project_id,
            name=Path(source_manifest["source"]["path"]).stem,
            artifact_revision_ref=artifact_revision_ref,
        ).to_record(),
        Building(
            building_id=building_id,
            project_ref=project_id,
            name=building_display_name,
            code=str(building_identity["code"]),
            aliases=tuple(building_identity["aliases"]),
            evidence_refs=building_evidence,
        ).to_record(),
        frame_record,
    ]

    placement_ids: dict[str, str] = {}
    for context in contexts:
        number = str(context["drawing_number"])
        placement_id = f"view-placement:{revision_key}:{number.lower()}:building"
        placement_ids[number] = placement_id
        grid_solution = (grid_index.get("view_solutions") or {}).get(number, {})
        transform = grid_solution.get("transform")
        spatial_objects.append(
            ViewPlacement(
                placement_id=placement_id,
                drawing_number=number,
                view_ref=str(context["view_id"]),
                building_ref=building_id,
                source_frame_ref=str(context["coordinate_frame_ref"]),
                target_frame_ref=frame_id,
                evidence_refs=_unique_refs(
                    (
                        *context_evidence[number],
                        *(grid_solution.get("evidence_refs") or ()),
                    )
                ),
                transform=transform,
            ).to_record()
        )

    scope_objects, scope_index = _build_scope_objects(
        contexts=contexts,
        revision_key=revision_key,
        building_id=building_id,
        building_key=building_key,
        context_evidence=context_evidence,
        document_scope_sources=document_scope_sources,
        sheet_ranges=storey_schedule.get("sheet_ranges") or (),
        named_storeys=_named_storeys_from_schedule(storey_schedule),
    )
    spatial_objects.extend(scope_objects)

    observations: list[dict[str, Any]] = []
    for context in contexts:
        number = str(context["drawing_number"])
        view_type = str(context.get("view_type") or "unknown")
        observation_type, semantic_role, observed_subject = OBSERVATION_DEFINITIONS.get(
            view_type,
            ("SheetObservation", "unknown", "unknown"),
        )
        observation_id = (
            f"observation:{revision_key}:{number.lower()}:{semantic_role}"
        )
        observations.append(
            SheetObservation(
                observation_id=observation_id,
                observation_type=observation_type,
                semantic_role=semantic_role,
                observed_subject=observed_subject,
                drawing_number=number,
                sheet_context_ref=str(context["sheet_context_id"]),
                drawing_set_ref=_drawing_set_ref(context["sheet_id"]),
                sheet_ref=str(context["sheet_id"]),
                view_ref=str(context["view_id"]),
                view_type=view_type,
                coordinate_frame_ref=str(context["coordinate_frame_ref"]),
                sheet_category=str(context.get("sheet_category") or "unknown"),
                scale=context.get("scale"),
                view_bbox=tuple(context.get("bbox") or ()),
                building_ref=building_id,
                title_raw=str(context.get("original_title") or ""),
                title_normalized=str(
                    context.get("normalized_title")
                    or context.get("original_title")
                    or ""
                ),
                level_scope=_observation_scope(number, context, scope_index),
                evidence_refs=context_evidence[number],
                semantic_proposal_ref=semantic_proposal_ref,
            ).to_record()
        )

    selected_runs = identity_runs_for(disciplines)
    candidate_groups, label_assignments = [], []
    for run in selected_runs:
        if run.mode == "structure_groups":
            groups, labels = collect_candidate_groups(
                cad_ir_root=cad_ir_path,
                revision_key=revision_key,
                contexts=contexts,
                observations=observations,
                coordinate_frame_ref=frame_id,
                grid_index=grid_index,
                knowledge_dir=knowledge_dir,
                annotation_extraction_dir=annotation_extraction_dir,
                dimension_extraction_dir=dimension_extraction_dir,
            )
            candidate_groups.extend(groups)
            label_assignments.extend(labels)
            continue
        candidate_groups.extend(
            collect_candidates(
                run.discipline,
                cad_ir_root=cad_ir_path,
                revision_key=revision_key,
                contexts=contexts,
                observations=observations,
                coordinate_frame_ref=frame_id,
                grid_index=grid_index,
                knowledge_dir=knowledge_dir,
                axis_extraction_dir=axis_extraction_dir,
                dimension_extraction_dir=dimension_extraction_dir,
                annotation_extraction_dir=annotation_extraction_dir,
                table_extraction_dir=table_extraction_dir,
                coordinate_units=coordinate_units,
                destination=(
                    output_path.parent
                    if output_path.name == "spatial-observations"
                    else output_path
                ),
            )
        )
    candidate_refs_by_observation: dict[str, list[str]] = {}
    for candidate in candidate_groups:
        observation_ref = candidate.get("observation_ref")
        if not observation_ref:
            continue
        candidate_refs_by_observation.setdefault(
            str(observation_ref),
            [],
        ).append(str(candidate["candidate_group_id"]))
    for observation in observations:
        candidate_refs = candidate_refs_by_observation.get(
            str(observation["observation_id"]),
            [],
        )
        observation["candidate_groups"] = candidate_refs
        observation["candidate_group_status"] = (
            "materialized"
            if candidate_refs
            else "no_evidence_anchored_candidates"
        )

    label_llm_call = disambiguate_label_assignments(
        label_assignments=label_assignments,
        candidate_groups=candidate_groups,
        use_llm=use_llm,
    )

    ensure_pile_top_levels(spatial_objects, knowledge_dir)
    ensure_schedule_levels(spatial_objects, storey_schedule)
    unresolved_levels = [
        item
        for item in spatial_objects
        if item.get("object_type") == "Level" and not item.get("elevation")
    ]
    level_resolution, level_llm_call = resolve_level_elevations(
        levels=unresolved_levels,
        documents_dir=document_path,
        use_llm=use_llm,
        knowledge_dir=knowledge_dir,
    )
    resolved_level_count = apply_level_resolutions(
        spatial_objects,
        level_resolution,
    )

    relations = _build_spatial_relations(
        revision_key=revision_key,
        project_id=project_id,
        building_id=building_id,
        frame_id=frame_id,
        placement_ids=placement_ids,
        observations=observations,
        scope_index=scope_index,
        context_evidence=context_evidence,
    )

    deterministic_proposal = _deterministic_semantic_proposal(observations)
    semantic_proposal, llm_call = _semantic_proposal(
        observations=observations,
        deterministic_proposal=deterministic_proposal,
        use_llm=use_llm,
    )
    resolved_view_transforms = [
        item
        for item in spatial_objects
        if item["object_type"] == "ViewPlacement"
        and item["transform"] is not None
    ]

    output_path.mkdir(parents=True, exist_ok=True)
    _write_json(output_path / "storey_height_schedule.json", storey_schedule)
    _write_jsonl(output_path / "spatial_objects.jsonl", spatial_objects)
    _write_jsonl(output_path / "grids.jsonl", grid_records)
    _write_jsonl(output_path / "view_transforms.jsonl", resolved_view_transforms)
    _write_jsonl(output_path / "grid_relations.jsonl", grid_relations)
    _write_jsonl(output_path / "observations.jsonl", observations)
    _write_jsonl(output_path / "candidate_groups.jsonl", candidate_groups)
    _write_jsonl(output_path / "label_assignments.jsonl", label_assignments)
    _write_jsonl(output_path / "spatial_relations.jsonl", relations)
    _write_json(output_path / "semantic_proposal.json", semantic_proposal)
    _write_json(
        output_path / "level_elevation_resolution.json",
        level_resolution,
    )
    if output_path.name == "spatial-observations":
        project_candidates_by_extractor(
            output_path.parent,
            candidate_groups,
            storey_schedule=storey_schedule,
            level_resolution=level_resolution,
        )

    observation_counts = dict(
        sorted(Counter(item["observation_type"] for item in observations).items())
    )
    spatial_counts = dict(
        sorted(Counter(item["object_type"] for item in spatial_objects).items())
    )
    grid_counts = dict(
        sorted(Counter(item["object_type"] for item in grid_records).items())
    )
    candidate_counts = dict(
        sorted(Counter(item["candidate_kind"] for item in candidate_groups).items())
    )
    summary = {
        "schema_version": "0.1.0",
        "drawing_numbers": [item["document_context"]["drawing_number"] for item in observations],
        "sheet_count": len(contexts),
        "observation_count": len(observations),
        "observation_type_counts": observation_counts,
        "spatial_object_count": len(spatial_objects),
        "spatial_object_type_counts": spatial_counts,
        "spatial_relation_count": len(relations),
        "grid_object_count": len(grid_records),
        "grid_object_type_counts": grid_counts,
        "grid_relation_count": len(grid_relations),
        "candidate_group_count": len(candidate_groups),
        "candidate_kind_counts": candidate_counts,
        "label_assignment_count": len(label_assignments),
        "label_assignment_status_counts": dict(
            sorted(
                Counter(
                    str(item.get("status") or "unknown")
                    for item in label_assignments
                ).items()
            )
        ),
        "candidate_drawings": [
            item["document_context"]["drawing_number"]
            for item in observations
            if item["candidate_groups"]
        ],
        "resolved_view_placements": [
            item["drawing_number"]
            for item in resolved_view_transforms
        ],
        "project_ref": project_id,
        "building_ref": building_id,
        "building_name": building_name,
        "resolved_scope_drawings": [
            item["document_context"]["drawing_number"]
            for item in observations
            if item["level_scope"]["status"] == "resolved"
        ],
        "llm_semantic_task": llm_call,
        "llm_semantic_tasks": {
            "classify_sheet_observation_set": llm_call,
            "resolve_level_elevation": level_llm_call,
            "propose_label_assignment": label_llm_call,
        },
        "level_elevation_resolution_status": level_resolution["status"],
        "level_elevation_resolved_count": resolved_level_count,
        "unresolved_semantic_level_count": (
            len(unresolved_levels) - resolved_level_count
        ),
        "grid_axis_label_status_counts": dict(
            sorted(
                Counter(
                    str(item.get("label_status") or "unknown")
                    for item in grid_records
                    if item.get("object_type") == "GridAxis"
                ).items()
            )
        ),
        "dimension_corroboration_status": (
            (grid_index.get("dimension_corroboration") or {}).get("status")
        ),
        "north_orientation_status": (
            (grid_index.get("north_orientation") or {}).get("status")
        ),
    }
    print(
        "[tch] dimension=%s north=%s axis_labels=%s"
        % (
            summary["dimension_corroboration_status"],
            summary["north_orientation_status"],
            summary["grid_axis_label_status_counts"],
        ),
        flush=True,
    )
    _write_json(output_path / "summary.json", summary)

    spatial_semantic_manifest = {
        "schema_version": "0.1.0",
        "package_type": "cdm_ir_spatial_semantic_layer",
        "entrypoint": "cdm_ir.observations.build_spatial_semantic_layer",
        "artifacts": {
            "grid_objects": {
                "path": "grids.jsonl",
                "record_count": len(grid_records),
            },
            "view_transforms": {
                "path": "view_transforms.jsonl",
                "record_count": len(resolved_view_transforms),
            },
            "candidate_groups": {
                "path": "candidate_groups.jsonl",
                "record_count": len(candidate_groups),
            },
            "label_assignments": {
                "path": "label_assignments.jsonl",
                "record_count": len(label_assignments),
            },
            "grid_relations": {
                "path": "grid_relations.jsonl",
                "record_count": len(grid_relations),
            },
            "spatial_relations": {
                "path": "spatial_relations.jsonl",
                "record_count": len(relations),
            },
        },
    }
    _write_json(
        output_path / "spatial_semantic_manifest.json",
        spatial_semantic_manifest,
    )

    manifest = {
        "schema_version": "0.1.0",
        "package_type": "cdm_ir_spatial_observations",
        "source": {
            "facts_root": str(facts_path),
            "source_facts_dir": str(typed_facts_path) if typed_facts_path else None,
            "fact_input_kind": "typed_source_facts" if typed_facts_path else "libredwg_objects",
            "cad_ir_root": str(cad_ir_path),
            "documents_dir": str(document_path),
            "sheet_contexts": str(document_path / "sheet_contexts.jsonl"),
            "evidence_dir": str(evidence_path) if evidence_path else None,
            "knowledge_dir": str(knowledge_dir) if knowledge_dir else None,
            "annotation_extraction_dir": (
                str(annotation_extraction_dir) if annotation_extraction_dir else None
            ),
            "dimension_extraction_dir": (
                str(dimension_extraction_dir) if dimension_extraction_dir else None
            ),
            "sheet_evidence_index": (
                str(evidence_path / "sheet_evidence.jsonl") if evidence_path else None
            ),
            "dwg_path": source_manifest["source"]["path"],
            "dwg_sha256": source_hash,
            "cad_ir_namespace": cad_ir_manifest["identity"]["source_namespace"],
        },
        "selection": {
            "mode": "all_sheets" if drawing_numbers is None else "drawing_number_filter",
            "drawing_numbers": summary["drawing_numbers"],
        },
        "entrypoint": "cdm_ir.observations.build_spatial_semantic_layer",
        "artifacts": {
            "spatial_objects": "spatial_objects.jsonl",
            "grids": "grids.jsonl",
            "view_transforms": "view_transforms.jsonl",
            "grid_relations": "grid_relations.jsonl",
            "observations": "observations.jsonl",
            "candidate_groups": "candidate_groups.jsonl",
            "label_assignments": "label_assignments.jsonl",
            "spatial_relations": "spatial_relations.jsonl",
            "semantic_proposal": "semantic_proposal.json",
            "level_elevation_resolution": "level_elevation_resolution.json",
            "summary": "summary.json",
            "spatial_semantic_manifest": "spatial_semantic_manifest.json",
        },
        "evidence_refs": list(all_context_evidence),
        "summary": summary,
    }
    _write_json(output_path / "manifest.json", manifest)
    return manifest


def build_spatial_semantic_layer(
    facts_root: str | Path | None = None,
    cad_ir_root: str | Path | None = None,
    documents_dir: str | Path | None = DEFAULT_DOCUMENTS_DIR,
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    *,
    source_facts_dir: str | Path | None = None,
    evidence_dir: str | Path | None = DEFAULT_EVIDENCE_DIR,
    drawing_numbers: Iterable[str] | None = None,
    building_name: str = "未命名建筑",
    use_llm: bool = True,
    knowledge_dir: str | Path | None = None,
    axis_extraction_dir: str | Path | None = None,
    dimension_extraction_dir: str | Path | None = None,
    annotation_extraction_dir: str | Path | None = None,
    table_extraction_dir: str | Path | None = None,
    disciplines: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Stable integration entrypoint for the spatial semantic layer."""

    return build_spatial_observations(
        facts_root=facts_root,
        cad_ir_root=cad_ir_root,
        documents_dir=documents_dir,
        output_dir=output_dir,
        source_facts_dir=source_facts_dir,
        evidence_dir=evidence_dir,
        drawing_numbers=drawing_numbers,
        building_name=building_name,
        use_llm=use_llm,
        knowledge_dir=knowledge_dir,
        axis_extraction_dir=axis_extraction_dir,
        dimension_extraction_dir=dimension_extraction_dir,
        annotation_extraction_dir=annotation_extraction_dir,
        table_extraction_dir=table_extraction_dir,
        disciplines=disciplines,
    )


def _building_identity(building_name: str) -> dict[str, Any]:
    display_name = unicodedata.normalize("NFKC", str(building_name)).strip()
    if not display_name:
        display_name = "未命名建筑"
    normalized_name = _normalise_identity_text(display_name)
    code = re.sub(
        r"(?:[#＃]?楼|号楼|栋)$",
        "",
        normalized_name,
        flags=re.IGNORECASE,
    ) or normalized_name
    aliases = tuple(
        dict.fromkeys(
            item
            for item in (display_name, normalized_name, code)
            if item
        )
    )
    return {
        "key": "b-" + _content_digest(normalized_name.casefold()),
        "name": display_name,
        "code": code,
        "aliases": aliases,
    }


def _normalise_identity_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip()
    return re.sub(r"\s+", "", normalized)


def _content_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _build_scope_objects(
    *,
    contexts: Sequence[Mapping[str, Any]],
    revision_key: str,
    building_id: str,
    building_key: str,
    context_evidence: Mapping[str, tuple[str, ...]],
    document_scope_sources: Mapping[str, Sequence[Mapping[str, Any]]],
    sheet_ranges: Sequence[Mapping[str, Any]] = (),
    named_storeys: Sequence[str] = (),
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    objects: list[dict[str, Any]] = []
    index: dict[str, dict[str, Any]] = {}

    level_groups: dict[str, dict[str, Any]] = {}
    parsed_scopes: list[dict[str, Any]] = []
    for context in contexts:
        drawing_number = str(context["drawing_number"])
        parsed_candidates: list[dict[str, Any]] = []
        title = str(
            context.get("normalized_title") or context.get("original_title") or ""
        )
        preferred_storey = _preferred_storey_from_title(title, named_storeys)
        structural_view = str(context.get("view_type") or "") in STRUCTURE_SCOPE_VIEW_TYPES
        for source in _context_scope_sources(
            context,
            document_scope_sources.get(drawing_number, ()),
            context_evidence.get(drawing_number, ()),
            [
                item
                for item in sheet_ranges
                if str(item.get("drawing_number") or "") == drawing_number
            ],
            preferred_storey=preferred_storey,
        ):
            parsed = _parse_scope_expression(str(source["source_expression"]))
            if parsed is None:
                continue
            if structural_view and source["source_kind"] == "sheet_context_title":
                parsed["level_tokens"] = tuple(
                    _stated_elevation_token(str(token))
                    for token in parsed["level_tokens"]
                )
            level_keys = tuple(
                str(_level_descriptor(str(token))["key"])
                for token in parsed["level_tokens"]
            )
            parsed_candidates.append(
                {
                    **parsed,
                    **source,
                    "level_keys": level_keys,
                    "scope_signature": (parsed["scope_kind"], level_keys),
                }
            )
        if not parsed_candidates:
            continue
        primary = _select_primary_scope(parsed_candidates, preferred_storey)
        matching_candidates = [
            item
            for item in parsed_candidates
            if item["scope_signature"] == primary["scope_signature"]
        ]
        # 图面 h= 标高优先于图名「飘架层」；二者签名不同时取最先的来源，
        # 不再因为冲突把整张图的作用域丢掉。
        scope_evidence = _unique_refs(
            ref
            for item in matching_candidates
            for ref in item.get("evidence_refs") or ()
        )
        alias_keys: list[tuple[str, str]] = []
        for candidate in matching_candidates:
            candidate_evidence = tuple(candidate.get("evidence_refs") or ())
            for token, level_key in zip(
                candidate["level_tokens"],
                candidate["level_keys"],
            ):
                descriptor = _level_descriptor(str(token))
                group = level_groups.setdefault(
                    level_key,
                    {
                        "descriptor": descriptor,
                        "aliases": {},
                        "evidence_refs": [],
                        "drawing_numbers": [],
                    },
                )
                alias_key = _normalise_identity_text(str(token)).casefold()
                alias_keys.append((level_key, alias_key))
                alias = group["aliases"].setdefault(
                    alias_key,
                    {
                        "text": _clean_level_token(str(token)),
                        "evidence_refs": [],
                        "drawing_numbers": [],
                    },
                )
                alias["evidence_refs"].extend(candidate_evidence)
                alias["drawing_numbers"].append(drawing_number)
                group["evidence_refs"].extend(candidate_evidence)
                group["drawing_numbers"].append(drawing_number)
        parsed_scopes.append(
            {
                "scope_kind": primary["scope_kind"],
                "level_tokens": primary["level_tokens"],
                "drawing_number": drawing_number,
                "source_expression": primary["source_expression"],
                "source_expressions": tuple(
                    dict.fromkeys(
                        str(item["source_expression"])
                        for item in matching_candidates
                    )
                ),
                "scope_source": primary["source_kind"],
                "scope_sources": tuple(
                    {
                        "source_kind": item["source_kind"],
                        "source_ref": item.get("source_ref"),
                        "source_expression": item["source_expression"],
                    }
                    for item in matching_candidates
                ),
                "source_semantic_refs": _unique_refs(
                    str(item["source_ref"])
                    for item in matching_candidates
                    if item["source_kind"] == "document_semantic_scope"
                    and item.get("source_ref")
                ),
                "level_keys": tuple(primary["level_keys"]),
                "alias_keys": tuple(dict.fromkeys(alias_keys)),
                "evidence_refs": scope_evidence,
            }
        )

    level_ids: dict[str, str] = {}
    level_alias_ids: dict[tuple[str, str], str] = {}
    for level_key, group in sorted(level_groups.items()):
        descriptor = group["descriptor"]
        level_id = (
            f"level:{revision_key}:{building_key}:"
            f"{_content_digest(level_key)}"
        )
        level_ids[level_key] = level_id
        aliases = tuple(
            item["text"]
            for _, item in sorted(group["aliases"].items())
        )
        evidence_refs = _unique_refs(group["evidence_refs"])
        objects.append(
            Level(
                level_id=level_id,
                building_ref=building_id,
                name=str(descriptor["name"]),
                level_kind=str(descriptor["level_kind"]),
                aliases=aliases,
                elevation_value=descriptor["elevation_value"],
                elevation_unit=descriptor["elevation_unit"],
                datum_kind=str(descriptor["datum_kind"]),
                evidence_refs=evidence_refs,
            ).to_record()
        )
        for alias_key, alias in sorted(group["aliases"].items()):
            alias_id = (
                f"level-alias:{revision_key}:{building_key}:"
                f"{_content_digest(level_key + '|' + alias_key)}"
            )
            level_alias_ids[(level_key, alias_key)] = alias_id
            objects.append(
                {
                    "schema_version": "0.1.0",
                    "spatial_object_id": alias_id,
                    "object_type": "LevelAlias",
                    "revision": 1,
                    "name": alias["text"],
                    "semantic_status": "stated_in_drawing_scope",
                    "building_ref": building_id,
                    "level_ref": level_id,
                    "alias": alias["text"],
                    "normalized_alias": alias_key,
                    "source_drawing_numbers": sorted(
                        set(alias["drawing_numbers"])
                    ),
                    "evidence_refs": list(
                        _unique_refs(alias["evidence_refs"])
                    ),
                }
            )

    interval_groups: dict[tuple[str, str], dict[str, Any]] = {}
    for scope in parsed_scopes:
        if scope["scope_kind"] != "closed_vertical_interval":
            continue
        bottom_key, top_key = scope["level_keys"]
        interval = interval_groups.setdefault(
            (bottom_key, top_key),
            {
                "source_expressions": [],
                "evidence_refs": [],
                "drawing_numbers": [],
            },
        )
        interval["source_expressions"].append(scope["source_expression"])
        interval["evidence_refs"].extend(scope["evidence_refs"])
        interval["drawing_numbers"].append(scope["drawing_number"])

    storey_ids: dict[tuple[str, str], str] = {}
    for interval_key, group in sorted(interval_groups.items()):
        bottom_key, top_key = interval_key
        storey_id = (
            f"storey:{revision_key}:{building_key}:"
            f"{_content_digest(bottom_key + '|' + top_key)}"
        )
        storey_ids[interval_key] = storey_id
        source_label = str(group["source_expressions"][0])
        objects.append(
            Storey(
                storey_id=storey_id,
                building_ref=building_id,
                name=f"{source_label}竖向适用范围",
                bottom_level_ref=level_ids[bottom_key],
                top_level_ref=level_ids[top_key],
                source_scope_label=source_label,
                evidence_refs=_unique_refs(group["evidence_refs"]),
            ).to_record()
        )

    for scope in parsed_scopes:
        drawing_number = str(scope["drawing_number"])
        level_keys = tuple(scope["level_keys"])
        common = {
            "source_expression": scope["source_expression"],
            "source_expressions": list(scope["source_expressions"]),
            "scope_source": scope["scope_source"],
            "scope_sources": list(scope["scope_sources"]),
            "source_semantic_refs": list(scope["source_semantic_refs"]),
            "level_refs": [level_ids[key] for key in level_keys],
            "level_alias_refs": [
                level_alias_ids[key]
                for key in scope["alias_keys"]
            ],
            "alias_bindings": [
                {
                    "alias_ref": level_alias_ids[(level_key, alias_key)],
                    "level_ref": level_ids[level_key],
                }
                for level_key, alias_key in scope["alias_keys"]
            ],
            "evidence_refs": list(scope["evidence_refs"]),
        }
        if scope["scope_kind"] == "closed_vertical_interval":
            bottom_key, top_key = level_keys
            index[drawing_number] = {
                **common,
                "scope_kind": "closed_vertical_interval",
                "bottom_level_ref": level_ids[bottom_key],
                "top_level_ref": level_ids[top_key],
                "storey_scope_ref": storey_ids[(bottom_key, top_key)],
            }
        else:
            descriptor = level_groups[level_keys[0]]["descriptor"]
            index[drawing_number] = {
                **common,
                "scope_kind": (
                    "single_elevation_level"
                    if descriptor["elevation_value"] is not None
                    else "single_semantic_level"
                ),
                "level_ref": level_ids[level_keys[0]],
            }

    return objects, index


def _named_storeys_from_schedule(schedule: Mapping[str, Any]) -> tuple[str, ...]:
    names: list[str] = []
    for value in schedule.get("named_storeys") or ():
        text = str(value or "").strip()
        if text:
            names.append(text)
    for row in schedule.get("rows") or ():
        if not isinstance(row, Mapping):
            continue
        text = str(
            row.get("level_name") or row.get("label") or row.get("storey_name") or ""
        ).strip()
        if text:
            names.append(text)
    for item in schedule.get("derived_elevations") or ():
        if not isinstance(item, Mapping):
            continue
        text = str(item.get("level_name") or "").strip()
        if text:
            names.append(text)
    unique: list[str] = []
    seen: set[str] = set()
    for name in names:
        key = re.sub(r"\s+", "", name)
        if key in seen:
            continue
        seen.add(key)
        unique.append(name)
    return tuple(unique)


def _storey_tokens_in_title(title: str) -> tuple[str, ...]:
    compact = unicodedata.normalize("NFKC", title or "")
    compact = re.sub(r"\s+", "", compact)
    compact = PLAN_TITLE_SUFFIX_RE.sub("", compact)
    found: list[str] = []
    for match in _NAMED_STOREY_IN_TITLE_RE.finditer(compact):
        token = match.group(1)
        if token.startswith("地上"):
            token = token[2:]
        found.append(token)
    return tuple(found)


def _preferred_storey_from_title(
    title: str,
    named_storeys: Sequence[str] = (),
) -> str | None:
    """图名里的楼层词对已解析层高表取最长命中；禁止用较短真子串顶替。"""

    tokens = _storey_tokens_in_title(title)
    if not tokens:
        return None
    named = {re.sub(r"\s+", "", str(name or "")) for name in named_storeys if name}
    scheduled = [token for token in tokens if token in named] if named else []
    pool = scheduled or list(tokens)
    return max(pool, key=len)


def _is_truncated_storey_token(short: str, long: str) -> bool:
    if not short or not long or short == long:
        return False
    if not long.endswith(short) or len(long) <= len(short):
        return False
    prefix = long[: -len(short)]
    return prefix in {"地下", "地上", "第"}


def _select_primary_scope(
    parsed_candidates: Sequence[Mapping[str, Any]],
    preferred_storey: str | None,
) -> Mapping[str, Any]:
    if preferred_storey:
        for item in parsed_candidates:
            if str(item.get("source_expression") or "") == preferred_storey:
                return item
    return parsed_candidates[0]


def _context_scope_sources(
    context: Mapping[str, Any],
    document_sources: Sequence[Mapping[str, Any]],
    context_evidence: Sequence[str],
    sheet_ranges: Sequence[Mapping[str, Any]] = (),
    preferred_storey: str | None = None,
) -> tuple[dict[str, Any], ...]:
    sources: list[dict[str, Any]] = []
    for item in sheet_ranges:
        expression = str(item.get("scope_expression") or "")
        candidate = _scope_candidate(expression)
        if not candidate:
            continue
        sources.append(
            {
                "source_kind": "sheet_height_annotation",
                "source_ref": item.get("drawing_number"),
                "source_expression": candidate,
                "evidence_refs": tuple(item.get("evidence_refs") or ()),
            }
        )
    if preferred_storey:
        sources.append(
            {
                "source_kind": "sheet_title_named_storey",
                "source_ref": context.get("sheet_context_id"),
                "source_expression": preferred_storey,
                "evidence_refs": tuple(context_evidence),
            }
        )
    raw = context.get("level_scope_raw")
    if raw not in (None, ""):
        candidate = _scope_candidate(str(raw))
        if candidate and not (
            preferred_storey
            and _is_truncated_storey_token(candidate, preferred_storey)
        ):
            sources.append(
                {
                    "source_kind": "sheet_context_level_scope_raw",
                    "source_ref": context.get("sheet_context_id"),
                    "source_expression": candidate,
                    "evidence_refs": tuple(context_evidence),
                }
            )
    for source in document_sources:
        candidate = _scope_candidate(str(source.get("source_expression") or ""))
        if not candidate:
            continue
        sources.append(
            {
                "source_kind": "document_semantic_scope",
                "source_ref": source.get("source_ref"),
                "source_expression": candidate,
                "evidence_refs": tuple(source.get("evidence_refs") or ()),
            }
        )
    if str(context.get("view_type") or "") in PLAN_SCOPE_VIEW_TYPES:
        title = (
            context.get("normalized_title")
            or context.get("original_title")
            or ""
        )
        candidate = _scope_candidate(str(title))
        if candidate:
            sources.append(
                {
                    "source_kind": "sheet_context_title",
                    "source_ref": context.get("sheet_context_id"),
                    "source_expression": candidate,
                    "evidence_refs": tuple(context_evidence),
                }
            )
    unique: dict[tuple[str, str, str], dict[str, Any]] = {}
    for source in sources:
        key = (
            str(source["source_kind"]),
            str(source.get("source_ref") or ""),
            str(source["source_expression"]),
        )
        unique.setdefault(key, source)
    return tuple(unique.values())


def _scope_candidate(value: str) -> str | None:
    text = unicodedata.normalize("NFKC", value).strip()
    text = re.sub(r"\s+", "", text)
    text = text.replace("～", "~").replace("—", "-").replace("–", "-")
    text = text.replace("至", "~").replace("到", "~")
    text = PLAN_TITLE_SUFFIX_RE.sub("", text)
    text = text.strip("()（）[]【】,，;；:：")
    return text or None


def _parse_scope_expression(expression: str) -> dict[str, Any] | None:
    interval = _split_scope_interval(expression)
    if interval is not None:
        bottom, top = _inherit_storey_suffix(*interval)
        if _looks_like_level_token(bottom) and _looks_like_level_token(top):
            return {
                "scope_kind": "closed_vertical_interval",
                "level_tokens": (bottom, top),
            }
    if _looks_like_level_token(expression):
        return {
            "scope_kind": "single_level",
            "level_tokens": (_clean_level_token(expression),),
        }
    return None


def _minus_sign_at(expression: str, index: int) -> bool:
    """Whether the ``-`` at ``index`` is the sign of the number after it (``标高-0.050m``).

    Titles arrive with ``~`` already turned into ``-``: after a named level (``基础顶标高-4.150``,
    ``基础顶标高--0.050``) the first ``-`` separates a range. Only a bare 标高 / ▽ / ▼ (nothing,
    a separator or a qualifier such as 结构 before it) or a bracket signs the number."""

    if not expression[index + 1 : index + 2].isdigit():
        return False
    prefix = expression[:index]
    if prefix.endswith(("(", "（")):
        return True
    for marker in ("标高", "▽", "▼"):
        if prefix.endswith(marker):
            head = prefix[: -len(marker)]
            return not head or head.endswith(
                ("-", "~", "(", "（", "、", "，", ",", "结构", "建筑", "相对", "绝对")
            )
    return False


def _split_scope_interval(expression: str) -> tuple[str, str] | None:
    if "~" in expression:
        bottom, top = expression.split("~", 1)
        if bottom and top:
            return _clean_level_token(bottom), _clean_level_token(top)
    for index, character in enumerate(expression):
        if character != "-" or index == 0 or _minus_sign_at(expression, index):
            continue
        bottom = _clean_level_token(expression[:index])
        top = _clean_level_token(expression[index + 1 :])
        if _looks_like_level_token(bottom) and _looks_like_level_token(top):
            return bottom, top
    return None


def _inherit_storey_suffix(bottom: str, top: str) -> tuple[str, str]:
    if "层" not in bottom and "层" not in top:
        return bottom, top
    return _with_storey_suffix(bottom), _with_storey_suffix(top)


def _with_storey_suffix(value: str) -> str:
    token = _clean_level_token(value)
    if "层" in token or not SEMANTIC_LEVEL_TOKEN_RE.fullmatch(token):
        return token
    return token + "层"


def _looks_like_level_token(value: str) -> bool:
    token = _clean_level_token(value)
    if not token:
        return False
    if _explicit_elevation(token) is not None:
        return True
    if SEMANTIC_LEVEL_TOKEN_RE.fullmatch(token):
        return True
    if _TITLE_FRAGMENT_RE.search(token):
        return False
    return any(
        marker in token
        for marker in (
            "层",
            "屋面",
            "基础顶",
            "嵌固",
            "标高",
            "夹层",
            "机房",
            "转换",
            "首层",
            "地下",
        )
    )


def _stated_elevation_token(value: str) -> str:
    """``标高4.150m处楼面`` → ``标高4.150m``: a structural plan titled at an elevation is that
    elevation; anything else is returned unchanged (and stays a level without a number)."""

    token = _clean_level_token(value)
    match = _STATED_ELEVATION_AT_RE.fullmatch(token)
    if match is None or _NOT_A_SUBJECT_RE.search(match.group("subject")):
        return value
    level = match.group("level")
    return level if _explicit_elevation(level) is not None else value


def _level_descriptor(value: str) -> dict[str, Any]:
    token = _clean_level_token(value)
    elevation = _explicit_elevation(token)
    if elevation is not None:
        return {
            "key": f"elevation-m:{format(elevation, '.12g')}",
            "name": token,
            "level_kind": "structural_elevation",
            "elevation_value": elevation,
            "elevation_unit": "m",
            "datum_kind": "drawing_relative_elevation",
        }
    canonical = _canonical_semantic_level(token)
    return {
        "key": "semantic:" + _normalise_identity_text(canonical).casefold(),
        "name": canonical,
        "level_kind": _semantic_level_kind(canonical),
        "elevation_value": None,
        "elevation_unit": None,
        "datum_kind": "semantic_level_without_numeric_elevation",
    }


def _explicit_elevation(value: str) -> float | None:
    match = EXPLICIT_ELEVATION_RE.fullmatch(_clean_level_token(value))
    if match is None:
        return None
    number = float(match.group("value"))
    sign = match.group("sign")
    if sign in {"-", "−"}:
        return -number
    if sign == "±" and number != 0.0:
        return None
    return number


def _canonical_semantic_level(value: str) -> str:
    token = _clean_level_token(value)
    if token in {"屋面层", "屋面结构层"}:
        return "屋面"
    if token.startswith("第") and token.endswith("层"):
        return token[1:]
    return token


def _semantic_level_kind(value: str) -> str:
    if "屋面" in value:
        return "semantic_roof_level"
    if "基础" in value or "嵌固" in value:
        return "structural_datum"
    if "层" in value:
        return "semantic_storey_level"
    return "semantic_level"


def _clean_level_token(value: str) -> str:
    token = unicodedata.normalize("NFKC", value).strip()
    token = re.sub(r"\s+", "", token)
    return token.strip("()（）[]【】,，;；:：")


def _observation_scope(
    drawing_number: str,
    context: Mapping[str, Any],
    scope_index: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    if drawing_number not in scope_index:
        return {
            "status": "unknown",
            "scope_kind": "unknown",
            "source_expression": context.get("level_scope_raw"),
            "level_refs": [],
        }
    return {
        "status": "resolved",
        **scope_index[drawing_number],
    }


def _build_spatial_relations(
    *,
    revision_key: str,
    project_id: str,
    building_id: str,
    frame_id: str,
    placement_ids: Mapping[str, str],
    observations: Sequence[Mapping[str, Any]],
    scope_index: Mapping[str, Mapping[str, Any]],
    context_evidence: Mapping[str, tuple[str, ...]],
) -> list[dict[str, Any]]:
    relations: list[dict[str, Any]] = []

    def add(
        name: str,
        source_ref: str,
        target_ref: str,
        role: str,
        evidence_refs: tuple[str, ...] = (),
    ) -> None:
        relations.append(
            SpatialRelation(
                relation_id=f"relation:{revision_key}:{name}",
                relation_type=role,
                source_ref=source_ref,
                target_ref=target_ref,
                role=role,
                evidence_refs=evidence_refs,
            ).to_record()
        )

    add("project_contains_building", project_id, building_id, "contains")
    add("building_uses_frame", building_id, frame_id, "uses_coordinate_frame")

    for number, placement_id in placement_ids.items():
        add(
            f"view_placement_{number.lower()}_targets_building",
            placement_id,
            building_id,
            "places_view_in",
            context_evidence[number],
        )

    for number, scope in sorted(scope_index.items()):
        evidence_refs = _unique_refs(
            (
                *context_evidence.get(number, ()),
                *(scope.get("evidence_refs") or ()),
            )
        )
        for role, key in (
            ("level", "level_ref"),
            ("bottom_level", "bottom_level_ref"),
            ("top_level", "top_level_ref"),
        ):
            level_ref = scope.get(key)
            if level_ref:
                add(
                    f"building_defines_{number.lower()}_{role}",
                    building_id,
                    str(level_ref),
                    "defines_level",
                    evidence_refs,
                )
        storey_ref = scope.get("storey_scope_ref")
        if storey_ref:
            add(
                f"building_contains_{number.lower()}_storey_scope",
                building_id,
                str(storey_ref),
                "contains",
                evidence_refs,
            )
            add(
                f"{number.lower()}_storey_bottom_bound",
                str(storey_ref),
                str(scope["bottom_level_ref"]),
                "bottom_bound",
                evidence_refs,
            )
            add(
                f"{number.lower()}_storey_top_bound",
                str(storey_ref),
                str(scope["top_level_ref"]),
                "top_bound",
                evidence_refs,
            )
        for binding in scope.get("alias_bindings") or ():
            alias_ref = str(binding["alias_ref"])
            level_ref = str(binding["level_ref"])
            add(
                f"{number.lower()}_alias_{_content_digest(alias_ref + '|' + level_ref)}",
                alias_ref,
                level_ref,
                "aliases_level",
                evidence_refs,
            )
        target_scope_ref = scope.get("storey_scope_ref") or scope.get("level_ref")
        for semantic_ref in scope.get("source_semantic_refs") or ():
            if target_scope_ref:
                add(
                    f"{number.lower()}_semantic_scope_{_content_digest(str(semantic_ref))}",
                    str(semantic_ref),
                    str(target_scope_ref),
                    "supports_scope",
                    evidence_refs,
                )

    for observation in observations:
        number = str(observation["document_context"]["drawing_number"])
        observation_id = str(observation["observation_id"])
        add(
            f"observation_{number.lower()}_describes_building",
            observation_id,
            building_id,
            "describes",
            context_evidence[number],
        )
        scope = scope_index.get(number)
        if not scope:
            continue
        target_ref = scope.get("storey_scope_ref") or scope.get("level_ref")
        if target_ref:
            add(
                f"observation_{number.lower()}_applies_to_scope",
                observation_id,
                str(target_ref),
                "applies_to",
                context_evidence[number],
            )

    return relations


def _semantic_proposal(
    *,
    observations: Sequence[Mapping[str, Any]],
    deterministic_proposal: dict[str, Any],
    use_llm: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    task = "classify_sheet_observation_set"
    if not use_llm:
        return deterministic_proposal, {
            "task": task,
            "status": "not_requested",
            "proposal_origin": "deterministic",
        }

    facts = [
        {
            "drawing_number": item["document_context"]["drawing_number"],
            "title": item["title"]["normalized"],
            "view_type": item["document_context"]["view_type"],
            "proposed_observation_type": item["observation_type"],
            "level_scope": item["level_scope"],
            "evidence_refs": item["evidence_refs"],
        }
        for item in observations
    ]
    prompt_input = {
        "task": task,
        "instructions": [
            "只使用提供的图纸上下文，不读取其他文件，不补充缺失设计信息。",
            "为每张Sheet确认主要Observation类型；无法确认时返回unknown。",
            "只有输入level_scope.status为resolved时才保留标高或楼层范围。",
            "结果必须引用输入中的source_record evidence_refs。",
            "每个 proposal 的 value_json 为 JSON 编码字符串，"
            "内容为该 field 的结论值。",
        ],
        "facts": facts,
        "allowed_observation_types": sorted(
            {definition[0] for definition in OBSERVATION_DEFINITIONS.values()}
        ),
        "unknown_policy": "证据不足时返回unknown，不推测未提供的楼层、标高或构件。",
    }
    prompt = (
        "请执行下面的全图纸受控语义任务，并严格按输出Schema返回JSON：\n"
        + json.dumps(prompt_input, ensure_ascii=False, indent=2)
    )
    try:
        response = LLMProvider(workspace=PROJECT_ROOT).complete(
            prompt,
            output_schema=SEMANTIC_PROPOSAL_OUTPUT_SCHEMA,
        )
    except LLMProviderError:
        return deterministic_proposal, {
            "task": task,
            "status": "provider_unavailable",
            "proposal_origin": "deterministic_fallback",
        }
    return decode_semantic_proposal(response.data) or deterministic_proposal, {
        "task": task,
        "status": "completed",
        "proposal_origin": "llm",
        "model": response.model,
        "reasoning_effort": response.reasoning_effort,
    }


def _deterministic_semantic_proposal(
    observations: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    classifications = [
        {
            "drawing_number": item["document_context"]["drawing_number"],
            "sheet_ref": item["document_context"]["sheet_ref"],
            "view_ref": item["document_context"]["view_ref"],
            "observation_type": item["observation_type"],
            "level_scope": item["level_scope"],
        }
        for item in observations
    ]
    evidence_refs = _unique_refs(
        ref
        for item in observations
        for ref in item["evidence_refs"]
    )
    resolved_scope_refs = _unique_refs(
        ref
        for item in observations
        if item["level_scope"]["status"] == "resolved"
        for ref in item["evidence_refs"]
    )
    return {
        "task": "classify_sheet_observation_set",
        "status": "resolved",
        "proposals": [
            {
                "field": "sheet_observation_types",
                "value": classifications,
                "evidence_refs": list(evidence_refs),
            },
            {
                "field": "resolved_level_scopes",
                "value": [
                    {
                        "drawing_number": item["document_context"]["drawing_number"],
                        "level_scope": item["level_scope"],
                    }
                    for item in observations
                    if item["level_scope"]["status"] == "resolved"
                ],
                "evidence_refs": list(resolved_scope_refs),
            },
        ],
    }


def _load_sheet_contexts(documents_dir: Path) -> list[dict[str, Any]]:
    from cdm_ir.documents.contexts import load_sheet_contexts

    return load_sheet_contexts(documents_dir)


def _load_document_scope_sources(
    documents_dir: Path,
) -> dict[str, tuple[dict[str, Any], ...]]:
    path = documents_dir / "semantic_observations.jsonl"
    if not path.is_file():
        return {}
    records = _read_jsonl(path)
    drawing_by_observation = {
        str(item["observation_id"]): str(
            (item.get("document_context") or {}).get("drawing_number") or ""
        )
        for item in records
        if item.get("observation_id")
        and (item.get("document_context") or {}).get("drawing_number")
    }
    sources: dict[str, list[dict[str, Any]]] = {}
    for item in records:
        if item.get("object_type") != "ScopeRuleObservation":
            continue
        expression = item.get("scope_raw")
        if expression in (None, ""):
            continue
        drawing_number = str(
            (item.get("document_context") or {}).get("drawing_number") or ""
        )
        if not drawing_number:
            drawing_number = next(
                (
                    drawing_by_observation.get(str(ref), "")
                    for ref in item.get("applies_to_observation_refs") or ()
                    if drawing_by_observation.get(str(ref))
                ),
                "",
            )
        if not drawing_number:
            continue
        evidence_refs = _unique_refs(
            str(source["source_record_id"])
            for source in item.get("source_refs") or ()
            if source.get("source_record_id")
        )
        sources.setdefault(drawing_number, []).append(
            {
                "source_ref": item.get("observation_id"),
                "source_expression": str(expression),
                "evidence_refs": evidence_refs,
            }
        )
    return {
        drawing_number: tuple(items)
        for drawing_number, items in sources.items()
    }


# _sheet_contexts_from_documents 已升格为 cdm_ir.documents.contexts 公开 API。


def _select_spatial_facts(
    records_path: Path,
    *,
    revision_key: str,
    building_name: str,
) -> dict[str, dict[str, Any]]:
    selected: dict[str, dict[str, Any]] = {}
    building_aliases = {
        _normalise_identity_text(str(alias)).casefold()
        for alias in _building_identity(building_name)["aliases"]
    }
    with records_path.open(encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            payload = record.get("payload") or {}
            text = record.get("text") or payload.get("value")
            normalized_text = (
                _normalise_identity_text(str(text)).casefold()
                if text not in (None, "")
                else ""
            )
            role = (
                "building_name"
                if normalized_text in building_aliases
                else None
            )
            if role is None or role in selected:
                continue
            evidence_id = record.get("source_record_id") or (
                f"source-record:libredwg:{revision_key}:{record['handle']}"
            )
            selected[role] = {
                "evidence_id": evidence_id,
                "source_handle": record["handle"],
                "text": text,
            }
    return selected


def _resolve_typed_facts_path(
    requested_facts_path: Path,
    source_facts_dir: str | Path | None,
) -> Path | None:
    if source_facts_dir is not None:
        return Path(source_facts_dir).resolve()
    if (requested_facts_path / "source_records.jsonl").is_file():
        return requested_facts_path
    return None


def _typed_coordinate_units(typed_facts_path: Path | None) -> dict[str, Any]:
    """Read the sole authoritative DWG unit declaration for L3 geometry."""

    if typed_facts_path is None:
        return normalise_unit_context(
            {
                "status": "unresolved",
                "basis": "typed_source_manifest_unavailable",
            }
        )
    manifest_path = typed_facts_path / "manifest.json"
    if not manifest_path.is_file():
        return normalise_unit_context(
            {
                "status": "unresolved",
                "basis": "typed_source_manifest_missing",
            }
        )
    manifest = _read_json(manifest_path)
    units = manifest.get("units") if isinstance(manifest.get("units"), Mapping) else {}
    return normalise_unit_context(
        {
            **dict(units),
            "basis": "typed_source_manifest",
        }
    )


def _resolve_parser_facts_path(requested_facts_path: Path) -> Path:
    if not (requested_facts_path / "source_records.jsonl").is_file():
        return requested_facts_path
    typed_manifest = _read_json(requested_facts_path / "manifest.json")
    return Path(typed_manifest["source"]["parser_result_root"]).resolve()


def _raw_libredwg_payload_path(
    facts_path: Path,
    cad_ir_path: Path | None = None,
) -> Path | None:
    from cdm_ir.documents.partition import first_existing_raw_libredwg

    return first_existing_raw_libredwg(facts_path, cad_ir_path)


def _source_record_refs(context: Mapping[str, Any]) -> tuple[str, ...]:
    return _unique_refs(
        item["source_record_id"]
        for item in context.get("source_refs") or []
        if item.get("source_record_id")
    )


def _fact_refs(
    facts: Mapping[str, Mapping[str, Any]],
    *roles: str,
) -> tuple[str, ...]:
    return tuple(
        str(facts[role]["evidence_id"])
        for role in roles
        if role in facts
    )


def _unique_refs(refs: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(refs))


def _drawing_set_ref(sheet_id: str) -> str:
    namespace = str(sheet_id).split(":")[1]
    return f"drawing-set:{namespace}"


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    read_jsonl_lenient as _read_jsonl,
    write_json as _write_json,
    write_jsonl_compact as _write_jsonl,
)
