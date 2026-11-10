"""Build compact document and structural cards for bounded LLM retrieval."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .models import (
    SCHEMA_VERSION,
    BeamObjectCard,
    ColumnObjectCard,
    DoorObjectCard,
    PileCapObjectCard,
    PileObjectCard,
    ProjectCard,
    RegionCard,
    SheetCard,
    SlabObjectCard,
    TableCard,
    ViewCard,
    WallObjectCard,
    WindowObjectCard,
)


MAX_CARD_EVIDENCE_REFS = 32
MAX_CARD_RELATION_REFS = 96


def build_context_layer(
    source_dir: str | Path,
    documents_dir: str | Path,
    spatial_observations_dir: str | Path,
    assertions_dir: str | Path,
    building_model_dir: str | Path,
    geometry_dir: str | Path,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Compile reference-oriented cards without embedding raw geometry arrays."""

    source_root = Path(source_dir).expanduser().resolve()
    document_root = Path(documents_dir).expanduser().resolve()
    spatial_root = Path(spatial_observations_dir).expanduser().resolve()
    assertion_root = Path(assertions_dir).expanduser().resolve()
    model_root = Path(building_model_dir).expanduser().resolve()
    geometry_root = Path(geometry_dir).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()

    documents = list(_read_jsonl(document_root / "documents.jsonl"))
    documents.extend(_read_jsonl(document_root / "note_sections.jsonl"))
    documents.extend(_read_jsonl(document_root / "note_items.jsonl"))
    documents.extend(
        _read_jsonl(document_root / "specification_rule_candidates.jsonl")
    )
    document_relations = list(_read_jsonl(document_root / "document_relations.jsonl"))
    sheet_contexts = list(_read_jsonl(document_root / "sheet_contexts.jsonl"))
    table_observations = list(_read_jsonl(document_root / "table_observations.jsonl"))
    field_observations = list(_read_jsonl(document_root / "field_observations.jsonl"))
    spatial_objects = list(_read_jsonl(spatial_root / "spatial_objects.jsonl"))
    observations = list(_read_jsonl(spatial_root / "observations.jsonl"))
    building_objects = list(_read_jsonl(model_root / "building_objects.jsonl"))
    bindings = list(_read_jsonl(model_root / "object_bindings.jsonl"))
    # conflicts/evidence 在 resolution 包里是"引用 + content_hash"，不再是复制件；
    # resolution_source_path 对旧复制件包与新引用包都返回正确路径。
    from cdm_ir.assertions.resolution import resolution_source_path

    conflicts = list(
        _read_jsonl(resolution_source_path(assertion_root, "conflicts.jsonl"))
    )
    evidence = list(
        _read_jsonl(resolution_source_path(assertion_root, "evidence.jsonl"))
    )
    property_selections = list(
        _read_jsonl(assertion_root / "property_selections.jsonl")
    )
    decision_applications = list(
        _read_jsonl(assertion_root / "decision_applications.jsonl")
    )
    selections_by_subject: dict[str, list[dict[str, Any]]] = defaultdict(list)
    applications_by_subject: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in property_selections:
        if item.get("subject_ref"):
            selections_by_subject[str(item["subject_ref"])].append(item)
    for item in decision_applications:
        if item.get("subject_ref"):
            applications_by_subject[str(item["subject_ref"])].append(item)
    evidence_id_by_source = {
        str(item.get("source_ref") or ""): str(item.get("evidence_id") or "")
        for item in evidence
        if item.get("source_ref") and item.get("evidence_id")
    }
    source_records = list(_read_jsonl(source_root / "source_records.jsonl"))
    geometries = list(_read_jsonl(geometry_root / "parametric_geometries.jsonl"))

    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in documents:
        by_type[str(item.get("object_type") or "Unknown")].append(item)
    sheets = {str(item["sheet_id"]): item for item in by_type.get("Sheet", [])}
    views = {str(item["view_id"]): item for item in by_type.get("View", [])}
    regions = {str(item["region_id"]): item for item in by_type.get("Region", [])}
    tables = {str(item["table_id"]): item for item in by_type.get("Table", [])}
    contexts_by_sheet = {str(item["sheet_id"]): item for item in sheet_contexts}
    table_observation_by_table = {
        str(item["table_ref"]): item
        for item in table_observations
        if item.get("table_ref")
    }
    field_observations_by_table: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in field_observations:
        if item.get("table_ref"):
            field_observations_by_table[str(item["table_ref"])].append(item)
    observation_by_id = {
        str(item["observation_id"]): item
        for item in observations
        if item.get("observation_id")
    }
    observations_by_sheet: dict[str, list[dict[str, Any]]] = defaultdict(list)
    observations_by_view: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in observations:
        context = item.get("document_context") or {}
        if context.get("sheet_ref"):
            observations_by_sheet[str(context["sheet_ref"])].append(item)
        if context.get("view_ref"):
            observations_by_view[str(context["view_ref"])].append(item)

    run_ref_by_observation: dict[str, set[str]] = defaultdict(set)
    candidate_to_run: dict[str, str] = {}
    foundation_binding_by_instance: dict[str, dict[str, Any]] = {}
    for item in bindings:
        run_ref = str(item.get("column_run_ref") or "")
        candidate_ref = str(item.get("candidate_group_ref") or "")
        observation_ref = str(item.get("observation_ref") or "")
        instance_ref = str(item.get("instance_ref") or "")
        if run_ref and candidate_ref:
            candidate_to_run[candidate_ref] = run_ref
        if run_ref and observation_ref:
            run_ref_by_observation[observation_ref].add(run_ref)
        if instance_ref:
            foundation_binding_by_instance[instance_ref] = item

    types = {
        str(item["column_type_id"]): item
        for item in building_objects
        if item.get("object_type") == "ColumnType"
    }
    runs = {
        str(item["column_run_id"]): item
        for item in building_objects
        if item.get("object_type") == "ColumnRun"
    }
    pile_types = {
        str(item["pile_type_id"]): item
        for item in building_objects
        if item.get("object_type") == "PileType" and item.get("pile_type_id")
    }
    pile_instances = {
        str(item["pile_instance_id"]): item
        for item in building_objects
        if item.get("object_type") == "PileInstance" and item.get("pile_instance_id")
    }
    pile_cap_types = {
        str(item["pile_cap_type_id"]): item
        for item in building_objects
        if item.get("object_type") == "PileCapType" and item.get("pile_cap_type_id")
    }
    pile_cap_instances = {
        str(item["pile_cap_instance_id"]): item
        for item in building_objects
        if item.get("object_type") == "PileCapInstance" and item.get("pile_cap_instance_id")
    }
    wall_types = {
        str(item["wall_type_id"]): item
        for item in building_objects
        if item.get("object_type") == "WallType" and item.get("wall_type_id")
    }
    wall_runs = {
        str(item["wall_run_id"]): item
        for item in building_objects
        if item.get("object_type") == "WallRun" and item.get("wall_run_id")
    }
    door_types = {
        str(item["door_type_id"]): item
        for item in building_objects
        if item.get("object_type") == "DoorType" and item.get("door_type_id")
    }
    door_instances = {
        str(item["door_instance_id"]): item
        for item in building_objects
        if item.get("object_type") == "DoorInstance" and item.get("door_instance_id")
    }
    window_types = {
        str(item["window_type_id"]): item
        for item in building_objects
        if item.get("object_type") == "WindowType" and item.get("window_type_id")
    }
    window_instances = {
        str(item["window_instance_id"]): item
        for item in building_objects
        if item.get("object_type") == "WindowInstance" and item.get("window_instance_id")
    }
    beam_types = {
        str(item["beam_type_id"]): item
        for item in building_objects
        if item.get("object_type") == "BeamType" and item.get("beam_type_id")
    }
    beam_instances = {
        str(item["beam_instance_id"]): item
        for item in building_objects
        if item.get("object_type") == "BeamInstance" and item.get("beam_instance_id")
    }
    beam_segments_by_instance = {
        str(item["beam_instance_ref"]): item
        for item in building_objects
        if item.get("object_type") == "BeamDesignSegment"
        and item.get("beam_instance_ref")
    }
    slab_types = {
        str(item["slab_type_id"]): item
        for item in building_objects
        if item.get("object_type") == "SlabType" and item.get("slab_type_id")
    }
    slab_instances = {
        str(item["slab_instance_id"]): item
        for item in building_objects
        if item.get("object_type") == "SlabInstance" and item.get("slab_instance_id")
    }
    segments_by_run: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in building_objects:
        if item.get("object_type") == "ColumnDesignSegment":
            segments_by_run[str(item.get("column_run_ref") or "")].append(item)
    geometry_by_object = {
        str(item.get("building_object_ref") or ""): item for item in geometries
    }
    conflicts_by_subject: dict[str, list[str]] = defaultdict(list)
    conflicts_by_run: dict[str, list[str]] = defaultdict(list)
    for conflict in conflicts:
        subject_ref = str(conflict.get("subject_ref") or "")
        if subject_ref and conflict.get("conflict_id"):
            conflicts_by_subject[subject_ref].append(str(conflict["conflict_id"]))
        run_ref = candidate_to_run.get(subject_ref)
        if run_ref and conflict.get("conflict_id"):
            conflicts_by_run[run_ref].append(str(conflict["conflict_id"]))

    spatial_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in spatial_objects:
        spatial_by_type[str(item.get("object_type") or "Unknown")].append(item)
    project = next(iter(spatial_by_type.get("Project", [])), {})
    buildings = spatial_by_type.get("Building", [])
    levels = spatial_by_type.get("Level", [])
    storeys = spatial_by_type.get("Storey", [])
    placements_by_view = {
        str(item["view_ref"]): item
        for item in spatial_by_type.get("ViewPlacement", [])
        if item.get("view_ref")
    }

    cards: list[dict[str, Any]] = []
    drawing_set = next(iter(by_type.get("DrawingSet", [])), {})
    project_ref = str(project.get("spatial_object_id") or project.get("project_id") or "project:unknown")
    project_card = ProjectCard(
        card_id="project-card:" + _digest(project_ref),
        subject_ref=project_ref,
        title=str(project.get("name") or "未命名项目"),
        summary=(
            f"项目包含{len(sheets)}张图纸、{len(buildings)}个建筑单体和"
            f"{len(runs)}条已物化柱线、{len(pile_instances)}个桩对象、"
            f"{len(pile_cap_instances)}个承台对象、"
            f"{len(wall_runs)}道墙、{len(door_instances)}樘门、"
            f"{len(window_instances)}樘窗。"
        ),
        facts={
            "drawing_set_ref": drawing_set.get("drawing_set_id"),
            "drawing_count": len(sheets),
            "drawing_numbers": [
                item.get("drawing_number")
                for item in sorted(sheets.values(), key=lambda value: str(value.get("drawing_number") or ""))
            ],
            "buildings": [
                {
                    "building_ref": item.get("spatial_object_id"),
                    "name": item.get("name"),
                    "code": item.get("code"),
                }
                for item in buildings
            ],
            "levels": [
                {
                    "level_ref": item.get("spatial_object_id"),
                    "name": item.get("name"),
                    "elevation": item.get("elevation"),
                }
                for item in levels
            ],
            "storeys": [
                {
                    "storey_ref": item.get("spatial_object_id"),
                    "name": item.get("name"),
                    "bottom_level_ref": item.get("bottom_level_ref"),
                    "top_level_ref": item.get("top_level_ref"),
                }
                for item in storeys
            ],
            "building_object_counts": dict(
                sorted(Counter(item.get("object_type") for item in building_objects).items())
            ),
            "building_object_statuses": dict(
                sorted(Counter(item.get("completeness_status") for item in building_objects).items())
            ),
        },
        relation_refs=_strings(
            [
                *(item.get("building_ref") or item.get("spatial_object_id") for item in buildings),
                *(item.get("sheet_id") for item in sheets.values()),
                *pile_instances,
                *pile_cap_instances,
            ]
        ),
        evidence_refs=_evidence_refs(
            (ref for item in buildings for ref in item.get("evidence_refs") or []),
            evidence_id_by_source,
        ),
        information_status="partial" if any(
            item.get("completeness_status") != "complete" for item in building_objects
        ) else "complete",
    )
    cards.append(project_card.to_record())

    related_documents: dict[str, list[str]] = defaultdict(list)
    for relation in document_relations:
        source = str(relation.get("source_ref") or "")
        target = str(relation.get("target_ref") or "")
        if source and target:
            related_documents[source].append(target)
            related_documents[target].append(source)

    documents_by_region: dict[str, list[str]] = defaultdict(list)
    for item in documents:
        object_ref = _document_ref(item)
        document_context = item.get("document_context") or {}
        region_ref = str(
            item.get("region_ref")
            or item.get("parent_region_ref")
            or document_context.get("region_ref")
            or ""
        )
        if object_ref and region_ref and object_ref != region_ref:
            documents_by_region[region_ref].append(object_ref)

    for sheet_id, sheet in sorted(sheets.items(), key=lambda item: str(item[1].get("drawing_number") or "")):
        context = contexts_by_sheet.get(sheet_id, {})
        sheet_observations = observations_by_sheet.get(sheet_id, [])
        object_refs = _strings(
            run_ref
            for observation in sheet_observations
            for run_ref in run_ref_by_observation.get(str(observation.get("observation_id") or ""), set())
        )
        document_refs = _strings(related_documents.get(sheet_id, ()))
        cards.append(
            SheetCard(
                card_id="sheet-card:" + _digest(sheet_id),
                subject_ref=sheet_id,
                title=f"{sheet.get('drawing_number', '')} {sheet.get('title', '')}".strip(),
                summary=(
                    f"{sheet.get('drawing_number', '')}，{sheet.get('title', '')}；"
                    f"分类为{context.get('sheet_category') or 'unknown'}。"
                ),
                facts={
                    "drawing_number": sheet.get("drawing_number"),
                    "title": sheet.get("title"),
                    "discipline": sheet.get("discipline"),
                    "scale": sheet.get("scale"),
                    "sheet_category": context.get("sheet_category"),
                    "level_scope_raw": context.get("level_scope_raw"),
                    "view_refs": sheet.get("view_refs") or [],
                    "related_document_refs": list(document_refs),
                    "observation_refs": [
                        item.get("observation_id") for item in sheet_observations
                    ],
                    "recognized_building_object_refs": list(object_refs),
                },
                relation_refs=_strings([*document_refs, *object_refs]),
                evidence_refs=_evidence_refs(
                    (
                        ref
                        for item in sheet_observations
                        for ref in item.get("evidence_refs") or []
                    ),
                    evidence_id_by_source,
                ),
                information_status="partial" if not sheet_observations else "described",
            ).to_record()
        )

    for view_id, view in sorted(views.items()):
        view_observations = observations_by_view.get(view_id, [])
        run_refs = _strings(
            run_ref
            for observation in view_observations
            for run_ref in run_ref_by_observation.get(str(observation.get("observation_id") or ""), set())
        )
        placement = placements_by_view.get(view_id)
        cards.append(
            ViewCard(
                card_id="view-card:" + _digest(view_id),
                subject_ref=view_id,
                title=str(view.get("name") or view_id),
                summary=(
                    f"{view.get('view_type') or 'unknown'}视图，属于"
                    f"{sheets.get(str(view.get('sheet_ref') or ''), {}).get('drawing_number') or '未知图号'}。"
                ),
                facts={
                    "sheet_ref": view.get("sheet_ref"),
                    "view_type": view.get("view_type"),
                    "extent_basis": view.get("extent_basis"),
                    "coordinate_frame_ref": view.get("coordinate_frame_ref"),
                    "bbox": _compact_bbox(view.get("bbox")),
                    "view_placement_ref": placement.get("spatial_object_id") if placement else None,
                    "placement_status": placement.get("semantic_status") if placement else "missing",
                    "observation_refs": [item.get("observation_id") for item in view_observations],
                    "recognized_building_object_refs": list(run_refs),
                },
                relation_refs=_strings([view.get("sheet_ref"), *run_refs]),
                evidence_refs=_evidence_refs(
                    (
                        ref
                        for item in view_observations
                        for ref in item.get("evidence_refs") or []
                    ),
                    evidence_id_by_source,
                ),
                information_status="partial" if not view_observations else "described",
            ).to_record()
        )

    for region_id, region in sorted(regions.items()):
        sheet_ref = str(region.get("sheet_ref") or "")
        sheet = sheets.get(sheet_ref, {})
        contained_refs = _strings(
            [
                *documents_by_region.get(region_id, ()),
                *related_documents.get(region_id, ()),
            ]
        )
        contained_types = Counter(
            _document_type_from_ref(reference) for reference in contained_refs
        )
        source_refs = _source_record_refs(region)
        cards.append(
            RegionCard(
                card_id="region-card:" + _digest(region_id),
                subject_ref=region_id,
                title=str(region.get("name") or region.get("region_type") or region_id),
                summary=(
                    f"{sheet.get('drawing_number') or '未知图号'}中的"
                    f"{region.get('region_type') or 'unknown'}区域，"
                    f"关联{len(contained_refs)}个文档对象。"
                ),
                facts={
                    "sheet_ref": sheet_ref or None,
                    "drawing_number": sheet.get("drawing_number"),
                    "view_ref": region.get("view_ref"),
                    "parent_region_ref": region.get("parent_region_ref"),
                    "region_type": region.get("region_type"),
                    "bbox": _compact_bbox(region.get("bbox")),
                    "bbox_basis": region.get("bbox_basis"),
                    "contained_object_count": len(contained_refs),
                    "contained_object_counts": dict(sorted(contained_types.items())),
                    "source_record_count": len(source_refs),
                },
                relation_refs=_limit_relation_refs(
                    [
                        sheet_ref,
                        region.get("view_ref"),
                        region.get("parent_region_ref"),
                        *contained_refs,
                        *source_refs,
                    ]
                ),
                evidence_refs=_evidence_refs(source_refs, evidence_id_by_source),
                information_status=(
                    "described"
                    if region.get("region_type") and region.get("bbox")
                    else "partial"
                ),
            ).to_record()
        )

    for table_id, table in sorted(tables.items()):
        sheet_ref = str(table.get("sheet_ref") or "")
        sheet = sheets.get(sheet_ref, {})
        observation = table_observation_by_table.get(table_id, {})
        field_items = field_observations_by_table.get(table_id, [])
        observation_ref = str(observation.get("observation_id") or "")
        field_refs = _strings(
            item.get("observation_id") for item in field_items
        )
        source_refs = _source_record_refs(table, observation)
        row_count = int(table.get("row_count") or 0)
        column_count = int(table.get("column_count") or 0)
        cards.append(
            TableCard(
                card_id="table-card:" + _digest(table_id),
                subject_ref=table_id,
                title=str(table.get("title") or table.get("table_type") or table_id),
                summary=(
                    f"{sheet.get('drawing_number') or '未知图号'}中的"
                    f"{table.get('title') or '未命名表格'}，"
                    f"{row_count}行×{column_count}列，"
                    f"结构状态为{table.get('structure_status') or 'unknown'}。"
                ),
                facts={
                    "sheet_ref": sheet_ref or None,
                    "drawing_number": sheet.get("drawing_number"),
                    "view_ref": table.get("view_ref"),
                    "region_ref": table.get("region_ref"),
                    "table_type": table.get("table_type"),
                    "row_count": row_count,
                    "column_count": column_count,
                    "structure_status": table.get("structure_status"),
                    "table_observation_ref": observation_ref or None,
                    "table_observation_status": observation.get("status"),
                    "field_observation_count": len(field_refs),
                    "source_record_count": len(source_refs),
                },
                relation_refs=_limit_relation_refs(
                    [
                        sheet_ref,
                        table.get("view_ref"),
                        table.get("region_ref"),
                        observation_ref,
                        *field_refs,
                        *source_refs,
                    ]
                ),
                evidence_refs=_evidence_refs(source_refs, evidence_id_by_source),
                information_status=_normalize_information_status(
                    table.get("structure_status") or observation.get("status")
                ),
            ).to_record()
        )

    for run_id, run in sorted(runs.items()):
        segment_summaries: list[dict[str, Any]] = []
        source_sheet_refs: set[str] = set()
        source_view_refs: set[str] = set()
        evidence_refs: set[str] = set(run.get("evidence_refs") or [])
        for observation_ref in run.get("observation_refs") or []:
            observation = observation_by_id.get(str(observation_ref), {})
            context = observation.get("document_context") or {}
            if context.get("sheet_ref"):
                source_sheet_refs.add(str(context["sheet_ref"]))
            if context.get("view_ref"):
                source_view_refs.add(str(context["view_ref"]))
        for segment in segments_by_run.get(run_id, []):
            type_ref = str(segment.get("column_type_ref") or "")
            column_type = types.get(type_ref, {})
            geometry = geometry_by_object.get(str(segment.get("column_design_segment_id") or ""), {})
            evidence_refs.update(str(ref) for ref in segment.get("evidence_refs") or [])
            segment_summaries.append(
                {
                    "column_design_segment_ref": segment.get("column_design_segment_id"),
                    "column_type_ref": type_ref,
                    "level_scope": segment.get("level_scope"),
                    "bottom_elevation_m": segment.get("bottom_elevation_m"),
                    "top_elevation_m": segment.get("top_elevation_m"),
                    "profile": column_type.get("profile"),
                    "material": column_type.get("material"),
                    "reinforcement": column_type.get("reinforcement"),
                    "completeness_status": segment.get("completeness_status"),
                    "parametric_geometry_ref": geometry.get("parametric_geometry_id"),
                    "geometry_status": geometry.get("status"),
                }
            )
        selection_context = _selection_context(
            [
                run_id,
                *run.get("observation_refs", []),
                *(item.get("column_design_segment_ref") for item in segment_summaries),
                *(item.get("column_type_ref") for item in segment_summaries),
            ],
            selections_by_subject=selections_by_subject,
            applications_by_subject=applications_by_subject,
        )
        evidence_refs.update(selection_context["selected_evidence_refs"])
        marks = run.get("member_marks") or []
        title = "柱 " + ("/".join(str(item) for item in marks) if marks else run_id.rsplit(":", 1)[-1])
        cards.append(
            ColumnObjectCard(
                card_id="column-object-card:" + _digest(run_id),
                subject_ref=run_id,
                title=title,
                summary=(
                    f"柱线{title.removeprefix('柱 ')}，共{len(segment_summaries)}个设计区段，"
                    f"信息状态为{run.get('completeness_status') or 'unknown'}。"
                ),
                facts={
                    "building_ref": run.get("building_ref"),
                    "member_marks": marks,
                    "identity_basis": run.get("identity_basis"),
                    "grid_location": run.get("grid_location"),
                    "placement": _compact_placement(run.get("placement")),
                    "segments": segment_summaries,
                    "source_sheet_refs": sorted(source_sheet_refs),
                    "source_view_refs": sorted(source_view_refs),
                    "source_sheets": [
                        {
                            "sheet_ref": sheet_ref,
                            "drawing_number": sheets.get(sheet_ref, {}).get("drawing_number"),
                            "title": sheets.get(sheet_ref, {}).get("title"),
                        }
                        for sheet_ref in sorted(source_sheet_refs)
                    ],
                    "conflict_refs": sorted(conflicts_by_run.get(run_id, [])),
                    "completeness_status": run.get("completeness_status"),
                    "property_selections": selection_context["property_selections"],
                    "decision_applications": selection_context["decision_applications"],
                },
                relation_refs=_strings(
                    [
                        run.get("building_ref"),
                        *run.get("segment_refs", []),
                        *source_sheet_refs,
                        *source_view_refs,
                        *conflicts_by_run.get(run_id, []),
                        *selection_context["relation_refs"],
                    ]
                ),
                evidence_refs=_limit_refs(evidence_refs),
                information_status=_normalize_information_status(
                    run.get("completeness_status"),
                    has_conflict=bool(conflicts_by_run.get(run_id)),
                ),
            ).to_record()
        )

    for instance_id, instance in sorted(beam_instances.items()):
        type_ref = str(instance.get("beam_type_ref") or "")
        segment = beam_segments_by_instance.get(instance_id, {})
        segment_ref = str(segment.get("beam_design_segment_id") or "")
        cards.append(
            _frame_object_card(
                card_class=BeamObjectCard,
                card_prefix="beam-object-card",
                title_prefix="梁",
                element_family="beam",
                instance_id=instance_id,
                instance=instance,
                type_record=beam_types.get(type_ref, {}),
                type_ref=type_ref,
                design_segment=segment,
                binding=foundation_binding_by_instance.get(instance_id, {}),
                sheets=sheets,
                geometry=geometry_by_object.get(segment_ref, {}),
                conflicts_by_subject=conflicts_by_subject,
                evidence_id_by_source=evidence_id_by_source,
                selections_by_subject=selections_by_subject,
                applications_by_subject=applications_by_subject,
            )
        )

    for instance_id, instance in sorted(slab_instances.items()):
        type_ref = str(instance.get("slab_type_ref") or "")
        cards.append(
            _frame_object_card(
                card_class=SlabObjectCard,
                card_prefix="slab-object-card",
                title_prefix="板",
                element_family="slab",
                instance_id=instance_id,
                instance=instance,
                type_record=slab_types.get(type_ref, {}),
                type_ref=type_ref,
                design_segment={},
                binding=foundation_binding_by_instance.get(instance_id, {}),
                sheets=sheets,
                geometry=geometry_by_object.get(instance_id, {}),
                conflicts_by_subject=conflicts_by_subject,
                evidence_id_by_source=evidence_id_by_source,
                selections_by_subject=selections_by_subject,
                applications_by_subject=applications_by_subject,
            )
        )

    for instance_id, instance in sorted(pile_instances.items()):
        type_ref = str(
            instance.get("type_ref") or instance.get("pile_type_ref") or ""
        )
        cards.append(
            _foundation_object_card(
                card_class=PileObjectCard,
                card_prefix="pile-object-card",
                title_prefix="桩",
                element_family="pile",
                instance_id=instance_id,
                instance=instance,
                type_record=pile_types.get(type_ref, {}),
                type_ref=type_ref,
                binding=foundation_binding_by_instance.get(instance_id, {}),
                sheets=sheets,
                geometry=geometry_by_object.get(instance_id, {}),
                conflicts_by_subject=conflicts_by_subject,
                evidence_id_by_source=evidence_id_by_source,
                selections_by_subject=selections_by_subject,
                applications_by_subject=applications_by_subject,
            )
        )

    for instance_id, instance in sorted(pile_cap_instances.items()):
        type_ref = str(
            instance.get("type_ref") or instance.get("pile_cap_type_ref") or ""
        )
        cards.append(
            _foundation_object_card(
                card_class=PileCapObjectCard,
                card_prefix="pile-cap-object-card",
                title_prefix="承台",
                element_family="pile_cap",
                instance_id=instance_id,
                instance=instance,
                type_record=pile_cap_types.get(type_ref, {}),
                type_ref=type_ref,
                binding=foundation_binding_by_instance.get(instance_id, {}),
                sheets=sheets,
                geometry=geometry_by_object.get(instance_id, {}),
                conflicts_by_subject=conflicts_by_subject,
                evidence_id_by_source=evidence_id_by_source,
                selections_by_subject=selections_by_subject,
                applications_by_subject=applications_by_subject,
            )
        )

    for instance_id, instance in sorted(wall_runs.items()):
        type_ref = str(instance.get("wall_type_ref") or "")
        cards.append(
            _foundation_object_card(
                card_class=WallObjectCard,
                card_prefix="wall-object-card",
                title_prefix="墙",
                element_family="wall",
                instance_id=instance_id,
                instance=instance,
                type_record=wall_types.get(type_ref, {}),
                type_ref=type_ref,
                binding=foundation_binding_by_instance.get(instance_id, {}),
                sheets=sheets,
                geometry=geometry_by_object.get(instance_id, {}),
                conflicts_by_subject=conflicts_by_subject,
                evidence_id_by_source=evidence_id_by_source,
                selections_by_subject=selections_by_subject,
                applications_by_subject=applications_by_subject,
            )
        )
    for instance_id, instance in sorted(door_instances.items()):
        type_ref = str(instance.get("door_type_ref") or "")
        cards.append(
            _foundation_object_card(
                card_class=DoorObjectCard,
                card_prefix="door-object-card",
                title_prefix="门",
                element_family="door",
                instance_id=instance_id,
                instance=instance,
                type_record=door_types.get(type_ref, {}),
                type_ref=type_ref,
                binding=foundation_binding_by_instance.get(instance_id, {}),
                sheets=sheets,
                geometry=geometry_by_object.get(instance_id, {}),
                conflicts_by_subject=conflicts_by_subject,
                evidence_id_by_source=evidence_id_by_source,
                selections_by_subject=selections_by_subject,
                applications_by_subject=applications_by_subject,
            )
        )
    for instance_id, instance in sorted(window_instances.items()):
        type_ref = str(instance.get("window_type_ref") or "")
        cards.append(
            _foundation_object_card(
                card_class=WindowObjectCard,
                card_prefix="window-object-card",
                title_prefix="窗",
                element_family="window",
                instance_id=instance_id,
                instance=instance,
                type_record=window_types.get(type_ref, {}),
                type_ref=type_ref,
                binding=foundation_binding_by_instance.get(instance_id, {}),
                sheets=sheets,
                geometry=geometry_by_object.get(instance_id, {}),
                conflicts_by_subject=conflicts_by_subject,
                evidence_id_by_source=evidence_id_by_source,
                selections_by_subject=selections_by_subject,
                applications_by_subject=applications_by_subject,
            )
        )

    source_by_id = {
        str(item["source_record_id"]): item
        for item in source_records
        if item.get("source_record_id")
    }
    evidence_cards = [
        _evidence_card(item, source_by_id.get(str(item.get("source_ref") or "")))
        for item in evidence
    ]
    term_records = [_term_record(card) for card in cards]
    query_catalog = {
        "schema_version": SCHEMA_VERSION,
        "object_type": "QueryCatalog",
        "questions": [
            "项目中有多少张结构图？",
            "某个图号对应什么图名？",
            "哪些图纸是柱平面图？",
            "某栋建筑包含哪些楼层？",
            "某根柱位于哪个轴线？",
            "某根柱贯穿哪些楼层？",
            "某根柱各区段截面是多少？",
            "某根柱使用什么混凝土？",
            "某根柱的信息来自哪些图纸？",
            "某根柱是否存在冲突？",
            "某楼层有多少根已识别柱？",
            "哪些柱的信息不完整？",
            "某张图中有哪些表格？",
            "某张图中有哪些区域？",
            "某根桩的编号或类型是什么？",
            "某根桩的位置和平面轮廓是什么？",
            "某个承台关联哪些桩？",
            "某个承台的平面轮廓是什么？",
            "哪些桩缺少必要参数？",
            "哪些承台缺少必要参数？",
            "某根桩的证据来自哪张图？",
            "某个承台是否存在冲突？",
            "某樘门的类型编号是什么？",
            "某樘窗的类型编号是什么？",
            "某道墙的厚度是多少？",
            "哪些门窗缺少宿主墙？",
        ],
        "query_entrypoint": "cdm_ir.context.answer_question",
        "card_access_entrypoint": "cdm_ir.context.ContextAccess",
        "query_cli": "tools/query_context.py",
    }

    known_card_refs = {
        str(card.get("card_id") or "")
        for card in cards
        if card.get("card_id")
    }
    known_card_refs.update(
        str(card.get("subject_ref") or "")
        for card in cards
        if card.get("subject_ref")
    )
    known_card_refs.discard("")
    for card in cards:
        card["relation_refs"] = [
            ref
            for ref in card.get("relation_refs") or []
            if ref in known_card_refs
        ]

    destination.mkdir(parents=True, exist_ok=True)
    _write_jsonl(destination / "cards.jsonl", cards)
    _write_jsonl(destination / "card_terms.jsonl", term_records)
    _write_jsonl(destination / "evidence_cards.jsonl", evidence_cards)
    _write_json(destination / "query_catalog.json", query_catalog)

    card_counts = dict(sorted(Counter(card["object_type"] for card in cards).items()))
    summary = {
        "schema_version": SCHEMA_VERSION,
        "cards": {"total": len(cards), "by_type": card_counts},
        "evidence_cards": len(evidence_cards),
        "query_types": len(query_catalog["questions"]),
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-context-layer",
        "inputs": {
            "source_dir": str(source_root),
            "documents_dir": str(document_root),
            "spatial_observations_dir": str(spatial_root),
            "assertions_dir": str(assertion_root),
            "building_model_dir": str(model_root),
            "geometry_dir": str(geometry_root),
        },
        "outputs": {
            "cards": "cards.jsonl",
            "card_terms": "card_terms.jsonl",
            "evidence_cards": "evidence_cards.jsonl",
            "query_catalog": "query_catalog.json",
            "summary": "summary.json",
        },
        "content_summary": summary,
    }
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    return manifest


def _selection_context(
    subject_refs: Iterable[Any],
    *,
    selections_by_subject: Mapping[str, Sequence[Mapping[str, Any]]],
    applications_by_subject: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    selections = []
    applications = []
    relation_refs: list[Any] = []
    selected_evidence_refs: list[Any] = []
    for subject_ref in _strings(subject_refs):
        for item in selections_by_subject.get(subject_ref, ()):
            selection_ref = item.get("property_selection_id")
            selections.append(
                {
                    "property_selection_ref": selection_ref,
                    "subject_ref": subject_ref,
                    "predicate": item.get("predicate"),
                    "selection_status": item.get("selection_status"),
                    "selection_basis": item.get("selection_basis"),
                    "selected_assertion_ref": item.get("selected_assertion_ref"),
                    "decision_ref": item.get("decision_ref"),
                }
            )
            relation_refs.extend(
                [
                    selection_ref,
                    item.get("selected_assertion_ref"),
                    item.get("decision_ref"),
                    *(item.get("alternative_assertion_refs") or []),
                    *(item.get("conflict_refs") or []),
                ]
            )
            selected_evidence_refs.extend(item.get("selected_evidence_refs") or [])
        for item in applications_by_subject.get(subject_ref, ()):
            application_ref = item.get("decision_application_id")
            applications.append(
                {
                    "decision_application_ref": application_ref,
                    "subject_ref": subject_ref,
                    "predicate": item.get("predicate"),
                    "application_status": item.get("application_status"),
                    "reason_code": item.get("reason_code"),
                    "decision_ref": item.get("decision_ref"),
                    "property_selection_ref": item.get("property_selection_ref"),
                }
            )
            relation_refs.extend(
                [
                    application_ref,
                    item.get("decision_ref"),
                    item.get("property_selection_ref"),
                    item.get("selected_assertion_ref"),
                ]
            )
    return {
        "property_selections": sorted(
            selections,
            key=lambda item: (
                str(item.get("predicate") or ""),
                str(item.get("property_selection_ref") or ""),
            ),
        ),
        "decision_applications": sorted(
            applications,
            key=lambda item: str(item.get("decision_application_ref") or ""),
        ),
        "relation_refs": _strings(relation_refs),
        "selected_evidence_refs": _strings(selected_evidence_refs),
    }


def _foundation_object_card(
    *,
    card_class: Any,
    card_prefix: str,
    title_prefix: str,
    element_family: str,
    instance_id: str,
    instance: Mapping[str, Any],
    type_record: Mapping[str, Any],
    type_ref: str,
    binding: Mapping[str, Any],
    sheets: Mapping[str, Mapping[str, Any]],
    geometry: Mapping[str, Any],
    conflicts_by_subject: Mapping[str, Sequence[str]],
    evidence_id_by_source: Mapping[str, str],
    selections_by_subject: Mapping[str, Sequence[Mapping[str, Any]]],
    applications_by_subject: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    member_marks = _strings(
        [
            *_as_values(instance.get("member_marks")),
            *_as_values(instance.get("marks")),
            *_as_values(instance.get("mark")),
            *_as_values(instance.get("pile_mark")),
            *_as_values(instance.get("pile_cap_mark")),
            *_as_values(instance.get("member_mark")),
            *_as_values(type_record.get("member_marks")),
            *_as_values(type_record.get("marks")),
            *_as_values(type_record.get("mark")),
            *_as_values(type_record.get("pile_marks")),
            *_as_values(type_record.get("pile_cap_marks")),
        ]
    )
    designations = _strings(
        [
            *_as_values(instance.get("designations")),
            *_as_values(instance.get("designation")),
            *_as_values(instance.get("type_designations")),
            *_as_values(type_record.get("designations")),
            *_as_values(type_record.get("designation")),
            *_as_values(type_record.get("type_designations")),
        ]
    )
    identifiers = _strings([*member_marks, *designations])
    candidate_ref = str(
        instance.get("candidate_group_ref")
        or binding.get("candidate_group_ref")
        or ""
    )
    observation_refs = _strings(
        [
            *_as_values(instance.get("observation_refs")),
            binding.get("observation_ref"),
        ]
    )
    assertion_refs = _strings(
        [
            *_as_values(instance.get("assertion_refs")),
            *_as_values(type_record.get("assertion_refs")),
            *_as_values(binding.get("assertion_refs")),
        ]
    )
    conflict_refs = _strings(
        [
            *_as_values(instance.get("conflict_refs")),
            *_as_values(type_record.get("conflict_refs")),
            *_as_values(binding.get("conflict_refs")),
            *conflicts_by_subject.get(instance_id, ()),
            *conflicts_by_subject.get(candidate_ref, ()),
        ]
    )
    source_entity_refs = _strings(_as_values(instance.get("source_entity_refs")))
    related_object_refs = _strings(
        [
            *_as_values(instance.get("pile_refs")),
            *_as_values(instance.get("pile_instance_refs")),
            *_as_values(instance.get("contained_pile_refs")),
            *_as_values(instance.get("supporting_pile_refs")),
            *_as_values(instance.get("pile_cap_ref")),
        ]
    )
    raw_evidence_refs = _strings(
        [
            *_as_values(instance.get("evidence_refs")),
            *_as_values(type_record.get("evidence_refs")),
            *_as_values(geometry.get("evidence_refs")),
            *source_entity_refs,
        ]
    )
    sheet_ref = str(instance.get("sheet_ref") or "")
    sheet = sheets.get(sheet_ref, {})
    missing_parameters = _strings(instance.get("missing_parameters") or ())
    if not missing_parameters:
        missing_parameters = _strings(type_record.get("missing_parameters") or ())
    completeness_status = str(
        instance.get("completeness_status")
        or type_record.get("completeness_status")
        or "partial"
    )
    selection_context = _selection_context(
        [instance_id, type_ref, candidate_ref, *observation_refs],
        selections_by_subject=selections_by_subject,
        applications_by_subject=applications_by_subject,
    )
    raw_evidence_refs = _strings(
        [*raw_evidence_refs, *selection_context["selected_evidence_refs"]]
    )
    information_status = _normalize_information_status(
        completeness_status,
        has_conflict=bool(conflict_refs),
        has_missing=bool(missing_parameters),
    )
    label = "/".join(identifiers) if identifiers else instance_id.rsplit(":", 1)[-1]
    geometry_ref = geometry.get("parametric_geometry_id")
    return card_class(
        card_id=card_prefix + ":" + _digest(instance_id),
        subject_ref=instance_id,
        title=f"{title_prefix} {label}",
        summary=(
            f"{title_prefix}{label}，信息状态为{information_status}，"
            f"缺少{len(missing_parameters)}项必要参数，"
            f"关联{len(observation_refs)}条观察。"
        ),
        facts={
            "element_family": element_family,
            "type_ref": type_ref or None,
            "building_ref": instance.get("building_ref"),
            "candidate_group_ref": candidate_ref or None,
            "member_marks": list(member_marks),
            "designations": list(designations),
            "grid_location": instance.get("grid_location"),
            "placement": _compact_placement(instance.get("placement")),
            "coordinate_frame_ref": instance.get("coordinate_frame_ref"),
            "sheet_ref": sheet_ref or None,
            "drawing_number": sheet.get("drawing_number"),
            "view_ref": instance.get("view_ref"),
            "profile": _compact_profile(type_record.get("profile")),
            "material": _compact_property(type_record.get("material")),
            **(
                {
                    "nominal_thickness_mm": (
                        instance.get("thickness_mm")
                        if instance.get("thickness_mm") is not None
                        else type_record.get("thickness_mm")
                    ),
                    "measured_thickness_mm": instance.get("measured_thickness_mm"),
                    "axis": _compact_axis(instance.get("axis")),
                }
                if element_family == "wall"
                else {}
            ),
            "vertical_thickness": _compact_property(
                type_record.get("vertical_thickness")
            ),
            "property_statuses": _property_statuses(type_record.get("property_states")),
            "parameter_requirements": _compact_requirements(
                instance.get("parameter_requirements")
                or type_record.get("parameter_requirements")
            ),
            "missing_parameters": list(missing_parameters),
            "completeness": _compact_status(instance.get("completeness")),
            "completeness_status": completeness_status,
            "observation_refs": list(observation_refs),
            "assertion_refs": list(assertion_refs),
            "conflict_refs": list(conflict_refs),
            "property_selections": selection_context["property_selections"],
            "decision_applications": selection_context["decision_applications"],
            "source_entity_count": len(source_entity_refs),
            "related_object_refs": list(related_object_refs),
            "parametric_geometry_ref": geometry_ref,
            "geometry_status": geometry.get("status") or "missing",
        },
        relation_refs=_limit_relation_refs(
            [
                type_ref,
                instance.get("building_ref"),
                candidate_ref,
                sheet_ref,
                instance.get("view_ref"),
                *observation_refs,
                *assertion_refs,
                *conflict_refs,
                *selection_context["relation_refs"],
                *related_object_refs,
                geometry_ref,
                *source_entity_refs,
            ]
        ),
        evidence_refs=_evidence_refs(raw_evidence_refs, evidence_id_by_source),
        information_status=information_status,
    ).to_record()


def _frame_object_card(
    *,
    card_class: Any,
    card_prefix: str,
    title_prefix: str,
    element_family: str,
    instance_id: str,
    instance: Mapping[str, Any],
    type_record: Mapping[str, Any],
    type_ref: str,
    design_segment: Mapping[str, Any],
    binding: Mapping[str, Any],
    sheets: Mapping[str, Mapping[str, Any]],
    geometry: Mapping[str, Any],
    conflicts_by_subject: Mapping[str, Sequence[str]],
    evidence_id_by_source: Mapping[str, str],
    selections_by_subject: Mapping[str, Sequence[Mapping[str, Any]]],
    applications_by_subject: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    """Build one traceable L8 card for a beam or slab instance."""

    candidate_ref = str(
        instance.get("candidate_group_ref")
        or binding.get("candidate_group_ref")
        or ""
    )
    segment_ref = str(design_segment.get("beam_design_segment_id") or "")
    geometry_ref = str(geometry.get("parametric_geometry_id") or "")
    member_marks = _strings(
        [
            instance.get("member_mark"),
            *_as_values(instance.get("member_marks")),
            *_as_values(type_record.get("member_marks")),
        ]
    )
    observation_refs = _strings(
        [
            *_as_values(instance.get("observation_refs")),
            *_as_values(design_segment.get("observation_refs")),
            binding.get("observation_ref"),
        ]
    )
    assertion_refs = _strings(
        [
            *_as_values(instance.get("assertion_refs")),
            *_as_values(type_record.get("assertion_refs")),
            *_as_values(design_segment.get("assertion_refs")),
            *_as_values(binding.get("assertion_refs")),
        ]
    )
    conflict_refs = _strings(
        [
            *_as_values(instance.get("conflict_refs")),
            *_as_values(type_record.get("conflict_refs")),
            *_as_values(design_segment.get("conflict_refs")),
            *_as_values(binding.get("conflict_refs")),
            *conflicts_by_subject.get(instance_id, ()),
            *conflicts_by_subject.get(candidate_ref, ()),
            *conflicts_by_subject.get(segment_ref, ()),
        ]
    )
    source_entity_refs = _strings(_as_values(instance.get("source_entity_refs")))
    object_missing = _strings(
        [
            *_as_values(instance.get("missing_parameters")),
            *_as_values(type_record.get("missing_parameters")),
            *_as_values(design_segment.get("missing_parameters")),
        ]
    )
    geometry_missing = _strings(_as_values(geometry.get("missing_parameters")))
    missing_parameters = _strings([*object_missing, *geometry_missing])
    selection_context = _selection_context(
        [
            instance_id,
            type_ref,
            candidate_ref,
            segment_ref,
            *observation_refs,
        ],
        selections_by_subject=selections_by_subject,
        applications_by_subject=applications_by_subject,
    )
    raw_evidence_refs = _strings(
        [
            *_as_values(instance.get("evidence_refs")),
            *_as_values(type_record.get("evidence_refs")),
            *_as_values(design_segment.get("evidence_refs")),
            *_as_values(geometry.get("evidence_refs")),
            *_as_values((instance.get("axis") or {}).get("evidence_refs")),
            *source_entity_refs,
            *selection_context["selected_evidence_refs"],
        ]
    )
    completeness_status = str(instance.get("completeness_status") or "partial")
    information_status = _normalize_information_status(
        completeness_status,
        has_conflict=bool(conflict_refs),
        has_missing=bool(missing_parameters),
    )
    sheet_ref = str(instance.get("sheet_ref") or "")
    sheet = sheets.get(sheet_ref, {})
    label = "/".join(member_marks) if member_marks else instance_id.rsplit(":", 1)[-1]
    requirements = {
        key: value
        for key, value in (
            ("object", _compact_parameter_state(instance.get("parameter_requirements"))),
            ("type", _compact_parameter_state(type_record.get("parameter_requirements"))),
            (
                "design_segment",
                _compact_parameter_state(design_segment.get("parameter_requirements")),
            ),
            ("geometry", _compact_parameter_state(geometry.get("parameter_requirements"))),
        )
        if value is not None
    }
    facts: dict[str, Any] = {
        "element_family": element_family,
        "type_ref": type_ref or None,
        "candidate_group_ref": candidate_ref or None,
        "design_segment_ref": segment_ref or None,
        "parametric_geometry_ref": geometry_ref or None,
        "geometry_object_ref": geometry.get("building_object_ref"),
        "building_ref": instance.get("building_ref"),
        "member_marks": list(member_marks),
        "grid_location": instance.get("grid_location"),
        "placement": _compact_placement(instance.get("placement")),
        "coordinate_frame_ref": instance.get("coordinate_frame_ref"),
        "sheet_ref": sheet_ref or None,
        "drawing_number": sheet.get("drawing_number"),
        "view_ref": instance.get("view_ref"),
        "profile": _compact_profile(type_record.get("profile")),
        "material": _compact_property(type_record.get("material")),
        "property_statuses": _property_statuses(instance.get("property_states")),
        "type_property_statuses": _property_statuses(type_record.get("property_states")),
        "parameter_requirements": requirements,
        "object_missing_parameters": list(object_missing),
        "geometry_missing_parameters": list(geometry_missing),
        "missing_parameters": list(missing_parameters),
        "completeness": _compact_status(instance.get("completeness")),
        "completeness_status": completeness_status,
        "geometry_status": geometry.get("status") or "missing",
        "geometry_artifact_ref": geometry.get("geometry_artifact_ref"),
        "observation_refs": list(observation_refs),
        "assertion_refs": list(assertion_refs),
        "conflict_refs": list(conflict_refs),
        "property_selections": selection_context["property_selections"],
        "decision_applications": selection_context["decision_applications"],
        "source_entity_count": len(source_entity_refs),
    }
    if element_family == "beam":
        facts.update(
            {
                "axis": _compact_axis(instance.get("axis")),
                "level_scope": _compact_level_scope(design_segment.get("level_scope")),
                "top_level_ref": design_segment.get("top_level_ref"),
                "top_elevation_m": design_segment.get("top_elevation_m"),
                "bottom_elevation_m": design_segment.get("bottom_elevation_m"),
                "section_depth_mm": design_segment.get("section_depth_mm"),
                "design_segment_completeness_status": design_segment.get(
                    "completeness_status"
                ),
            }
        )
    else:
        facts.update(
            {
                "boundary": _compact_boundary(instance.get("boundary")),
                "thickness_mm": type_record.get("thickness_mm"),
                "thickness_basis": type_record.get("thickness_basis"),
                "top_level_ref": instance.get("top_level_ref"),
                "top_elevation_m": instance.get("top_elevation_m"),
                "top_elevation_basis": instance.get("top_elevation_basis"),
            }
        )
    return card_class(
        card_id=card_prefix + ":" + _digest(instance_id),
        subject_ref=instance_id,
        title=f"{title_prefix} {label}",
        summary=(
            f"{title_prefix}{label}，信息状态为{information_status}，"
            f"缺少{len(missing_parameters)}项必要参数，"
            f"几何状态为{geometry.get('status') or 'missing'}。"
        ),
        facts=facts,
        relation_refs=_limit_relation_refs(
            [
                type_ref,
                candidate_ref,
                segment_ref,
                geometry_ref,
                instance.get("building_ref"),
                sheet_ref,
                instance.get("view_ref"),
                *observation_refs,
                *assertion_refs,
                *conflict_refs,
                *selection_context["relation_refs"],
                *source_entity_refs,
            ]
        ),
        evidence_refs=_evidence_refs(raw_evidence_refs, evidence_id_by_source),
        information_status=information_status,
    ).to_record()


def _evidence_card(evidence: Mapping[str, Any], source: Mapping[str, Any] | None) -> dict[str, Any]:
    payload = source.get("payload") if source else None
    display_text = None
    if isinstance(payload, Mapping):
        display_text = (
            payload.get("value")
            or payload.get("plain_text")
            or payload.get("contents")
            or payload.get("dimension_text")
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "object_type": "EvidenceCard",
        "evidence_id": evidence.get("evidence_id"),
        "evidence_kind": evidence.get("evidence_kind"),
        "role": evidence.get("role"),
        "source_ref": evidence.get("source_ref"),
        "sheet_ref": evidence.get("sheet_ref"),
        "view_ref": evidence.get("view_ref"),
        "display_text": display_text,
        "source_summary": (
            {
                "handle": source.get("handle"),
                "dxf_type": source.get("dxf_type"),
                "payload_kind": payload.get("kind") if isinstance(payload, Mapping) else None,
                "content_hash": source.get("content_hash"),
            }
            if source
            else None
        ),
    }


def _term_record(card: Mapping[str, Any]) -> dict[str, Any]:
    text = " ".join(
        [
            str(card.get("title") or ""),
            str(card.get("summary") or ""),
            json.dumps(card.get("facts") or {}, ensure_ascii=False, separators=(",", ":")),
        ]
    )
    terms = sorted(
        {
            token.lower()
            for token in re.findall(r"[A-Za-z]+\d*|\d+(?:\.\d+)?|[\u4e00-\u9fff]{2,}", text)
            if len(token) >= 2
        }
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "card_ref": card.get("card_id"),
        "subject_ref": card.get("subject_ref"),
        "card_type": card.get("object_type"),
        "terms": terms,
    }


def _document_ref(record: Mapping[str, Any]) -> str | None:
    for key in (
        "object_id",
        "drawing_set_id",
        "drawing_directory_id",
        "declared_sheet_id",
        "title_block_template_id",
        "title_block_id",
        "sheet_id",
        "view_id",
        "region_id",
        "table_id",
        "table_cell_id",
        "annotation_id",
        "drawing_reference_id",
        "observation_id",
        "rule_candidate_id",
    ):
        if record.get(key):
            return str(record[key])
    return None


def _document_type_from_ref(reference: str) -> str:
    prefixes = {
        "region:": "Region",
        "table:": "Table",
        "table-cell:": "TableCell",
        "annotation:": "Annotation",
        "drawing-reference:": "DrawingReference",
        "note-section:": "NoteSectionObservation",
        "note-item:": "NoteItemObservation",
        "specification-rule-candidate:": "SpecificationRuleCandidate",
        "view:": "View",
        "sheet:": "Sheet",
    }
    for prefix, object_type in prefixes.items():
        if reference.startswith(prefix):
            return object_type
    return "DocumentObject"


def _source_record_refs(*records: Mapping[str, Any]) -> tuple[str, ...]:
    references: list[Any] = []
    for record in records:
        for field in ("source_refs", "source_occurrence_refs"):
            for value in record.get(field) or []:
                if isinstance(value, Mapping):
                    references.append(
                        value.get("source_record_id") or value.get("source_ref")
                    )
                else:
                    references.append(value)
    return _strings(references)


def _as_values(value: Any) -> tuple[Any, ...]:
    if value in (None, ""):
        return ()
    if isinstance(value, Mapping):
        for key in (
            "source_record_id",
            "evidence_id",
            "object_id",
            "reference",
            "ref",
            "id",
            "value",
        ):
            if value.get(key) not in (None, ""):
                return (value[key],)
        return ()
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return tuple(item for entry in value for item in _as_values(entry))
    return (value,)


def _compact_profile(value: Any) -> Any:
    if not isinstance(value, Mapping):
        return value if isinstance(value, (str, int, float, bool)) else None
    result = {
        key: value.get(key)
        for key in (
            "kind",
            "shape",
            "profile_type",
            "width",
            "width_mm",
            "depth",
            "depth_mm",
            "height",
            "diameter",
            "unit",
            "status",
        )
        if value.get(key) is not None
    }
    dimensions = value.get("dimensions")
    if isinstance(dimensions, Mapping):
        result["dimensions"] = {
            key: item
            for key, item in dimensions.items()
            if isinstance(item, (str, int, float, bool)) or item is None
        }
    return result or None


def _compact_property(value: Any) -> Any:
    if not isinstance(value, Mapping):
        return value if isinstance(value, (str, int, float, bool)) else None
    result = {
        key: value.get(key)
        for key in ("name", "code", "grade", "kind", "type", "status")
        if value.get(key) is not None
    }
    return result or None


def _property_statuses(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    result = {}
    for key, state in value.items():
        if isinstance(state, Mapping):
            result[str(key)] = state.get("status") or "described"
        elif isinstance(state, (str, int, float, bool)) or state is None:
            result[str(key)] = state
    return dict(sorted(result.items()))


def _compact_requirements(value: Any) -> Any:
    if isinstance(value, Mapping):
        result = {}
        for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))[:32]:
            if isinstance(item, Mapping):
                result[str(key)] = {
                    field: item.get(field)
                    for field in ("status", "required", "reason")
                    if item.get(field) is not None
                }
            elif isinstance(item, (str, int, float, bool)) or item is None:
                result[str(key)] = item
        return result
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        result = []
        for item in value[:32]:
            if isinstance(item, Mapping):
                result.append(
                    {
                        key: item.get(key)
                        for key in ("parameter", "name", "status", "required", "reason")
                        if item.get(key) is not None
                    }
                )
            elif isinstance(item, (str, int, float, bool)) or item is None:
                result.append(item)
        return result
    return value if isinstance(value, (str, int, float, bool)) else None


def _compact_parameter_state(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    result: dict[str, Any] = {}
    for key in ("required_for_true_3d", "required", "missing"):
        item = value.get(key)
        if isinstance(item, Sequence) and not isinstance(item, (str, bytes)):
            result[key] = list(_strings(item))
    for key in ("status", "reason"):
        item = value.get(key)
        if isinstance(item, (str, int, float, bool)) or item is None:
            if item is not None:
                result[key] = item
    return result or None


def _compact_status(value: Any) -> Any:
    if not isinstance(value, Mapping):
        return value if isinstance(value, (str, int, float, bool)) else None
    return {
        str(key): (
            item.get("status")
            if isinstance(item, Mapping)
            else item
            if isinstance(item, (str, int, float, bool)) or item is None
            else None
        )
        for key, item in value.items()
    }


def _normalize_information_status(
    value: Any,
    *,
    has_conflict: bool = False,
    has_missing: bool = False,
) -> str:
    if has_conflict:
        return "conflict"
    status = str(value or "unknown").lower()
    if has_missing and status in {"complete", "resolved", "described"}:
        return "partial"
    if status in {"complete", "resolved"}:
        return "complete"
    if status in {"described", "observed", "structured"}:
        return "described"
    if status in {"conflict", "conflicting"}:
        return "conflict"
    if status in {"unresolved", "unresolved_profile", "unresolved_placement"}:
        return "unresolved"
    if status in {"unsupported", "not_supported"}:
        return "unsupported"
    if status in {"unknown", "missing"}:
        return "unknown"
    if (
        status.startswith("candidate")
        or status.startswith("provisional")
        or status in {"partial", "incomplete", "parameters_incomplete"}
    ):
        return "partial"
    return "unknown"


def _compact_bbox(value: Any) -> Any:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [round(float(item), 3) for item in value]
    return None


def _compact_placement(value: Any) -> Any:
    if not isinstance(value, Mapping):
        return None
    result = {"rotation_radians": value.get("rotation_radians")}
    origin = value.get("origin")
    if isinstance(origin, Sequence) and not isinstance(origin, (str, bytes)):
        result["origin"] = [round(float(item), 4) for item in origin]
    return result


def _compact_axis(value: Any) -> Any:
    if not isinstance(value, Mapping):
        return None
    return {
        key: value.get(key)
        for key in ("start", "end", "length", "unit", "basis")
        if value.get(key) is not None
    } or None


def _compact_level_scope(value: Any) -> Any:
    if not isinstance(value, Mapping):
        return None
    return {
        key: value.get(key)
        for key in (
            "status",
            "scope_kind",
            "source_expression",
            "level_ref",
            "level_refs",
            "bottom_level_ref",
            "top_level_ref",
            "storey_scope_ref",
        )
        if value.get(key) is not None
    } or None


def _compact_boundary(value: Any) -> Any:
    if not isinstance(value, Mapping):
        return None
    result = {
        key: value.get(key)
        for key in ("shape", "unit", "basis")
        if value.get(key) is not None
    }
    bbox = _compact_bbox(value.get("bbox"))
    if bbox is not None:
        result["bbox"] = bbox
    return result or None


def _limit_refs(values: Iterable[Any]) -> tuple[str, ...]:
    return _strings(values)[:MAX_CARD_EVIDENCE_REFS]


def _limit_relation_refs(values: Iterable[Any]) -> tuple[str, ...]:
    return _strings(values)[:MAX_CARD_RELATION_REFS]


def _evidence_refs(
    values: Iterable[Any],
    evidence_id_by_source: Mapping[str, str],
) -> tuple[str, ...]:
    references = []
    for value in values:
        reference = str(value)
        if reference.startswith("evidence:"):
            references.append(reference)
        elif reference in evidence_id_by_source:
            references.append(evidence_id_by_source[reference])
    return _limit_refs(references)


def _strings(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple(sorted({str(value) for value in values if value not in (None, "")}))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    iter_jsonl as _read_jsonl,
    write_json as _write_json,
    write_jsonl_compact as _write_jsonl,
)
