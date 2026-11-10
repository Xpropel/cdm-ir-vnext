"""Resolve L4/L5 column candidates into canonical L6 building objects."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.bindings.candidate_edges import build_beam_edges
from cdm_ir.bindings.solver import match_min_cost
from cdm_ir.disciplines.architecture.rules.mark_syntax import class_hint, match_type_mark
from cdm_ir.disciplines.architecture.space_topology import derive_space_cells
from cdm_ir.disciplines.architecture.topology import (
    cluster_opening_geometries,
    group_logical_walls,
    normalise_opening_candidate,
    resolve_opening_host,
)
from cdm_ir.observations.frames import load_pingfa_groups
from cdm_ir.reading.common import to_number
from cdm_ir.reading.notes import NOTES_RULES_FILENAME
from cdm_ir.reading.schedules import load_structured_tables
from cdm_ir.vertical.view import MemberZ, VerticalSystemView

from .models import (
    SCHEMA_VERSION,
    BeamDesignSegment,
    BeamInstance,
    BeamType,
    BuildingObjectBinding,
    BuildingRelation,
    ColumnDesignSegment,
    ColumnRun,
    ColumnType,
    DoorInstance,
    DoorType,
    FoundationObjectBinding,
    OpeningInstance,
    OpeningType,
    PileCapInstance,
    PileCapType,
    PileInstance,
    PileType,
    PropertyState,
    SlabInstance,
    SlabType,
    Space,
    WallRun,
    WallType,
    WindowInstance,
    WindowType,
)


PILE_CAP_MAX_PLAN_MM = 8000.0
CONCRETE_GRADE_RE = re.compile(r"C\s*(\d{2,3})", re.IGNORECASE)
DOUBLE_LINE_AXIS_BASIS = "double_line_pairing_centerline"
PROJECT_WALL_THICKNESS_BASIS = "project_complete_link_wall_thickness_consensus"
PROJECT_WALL_THICKNESS_ABSOLUTE_TOLERANCE_MM = 5.0
PROJECT_WALL_THICKNESS_RELATIVE_TOLERANCE = 0.01
# 门扇半径可能只表达双扇门的一半；测量略短于半宽时 2.0 会误杀。
# 使用比值而非固定毫米值，保持图纸比例与单位无关。
OPENING_FILL_WIDTH_CONFLICT_RATIO = 2.5
ASSUMED_WINDOW_SILL_MM = 900.0
ASSUMED_WINDOW_SILL_SOURCE = "assumed_900mm"
WALL_SEMANTIC_FAMILY_FIELDS = (
    "semantic_wall_family",
    "wall_family",
    "construction_family",
)


def build_building_model(
    spatial_observations_dir: str | Path,
    assertions_dir: str | Path,
    output_dir: str | Path,
    knowledge_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Materialize adopted column objects without erasing unresolved alternatives."""

    spatial_root = Path(spatial_observations_dir).expanduser().resolve()
    assertion_root = Path(assertions_dir).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    knowledge_root = (
        Path(knowledge_dir).expanduser().resolve()
        if knowledge_dir is not None
        else spatial_root.parent / "knowledge"
    )
    material_catalog = concrete_grade_bindings(knowledge_root)
    pile_schedule_rows = pile_schedule_catalog(knowledge_root)

    observations = list(_read_jsonl(spatial_root / "observations.jsonl"))
    candidates = list(_read_jsonl(spatial_root / "candidate_groups.jsonl"))
    spatial_objects = list(_read_jsonl(spatial_root / "spatial_objects.jsonl"))
    storey_height_schedule: Mapping[str, Any] = {}
    storey_schedule_path = spatial_root / "storey_height_schedule.json"
    if storey_schedule_path.is_file():
        try:
            loaded_schedule = json.loads(storey_schedule_path.read_text(encoding="utf-8"))
            if isinstance(loaded_schedule, Mapping):
                storey_height_schedule = loaded_schedule
        except (OSError, ValueError):
            storey_height_schedule = {}
    # resolution 包默认只存差量：assertions/conflicts 经引用接口取回，
    # 对旧的复制件包保持兼容（本地文件存在时直接读本地）。
    from cdm_ir.assertions.resolution import (
        iter_resolved_assertions,
        resolution_source_path,
    )

    assertions = list(iter_resolved_assertions(assertion_root))
    resolutions = list(_read_jsonl(assertion_root / "resolution_candidates.jsonl"))
    property_selection_path = assertion_root / "property_selections.jsonl"
    property_selections_are_authoritative = property_selection_path.is_file()
    property_selections = list(_read_jsonl(property_selection_path))
    conflicts = list(
        _read_jsonl(resolution_source_path(assertion_root, "conflicts.jsonl"))
    )

    observations_by_id = {
        str(item["observation_id"]): item
        for item in observations
        if item.get("observation_id")
    }
    assertions_by_subject: dict[str, list[dict[str, Any]]] = defaultdict(list)
    assertions_by_id: dict[str, dict[str, Any]] = {}
    for assertion in assertions:
        subject = str(assertion.get("subject_ref") or "")
        assertion_id = str(assertion.get("assertion_id") or "")
        if subject:
            assertions_by_subject[subject].append(assertion)
        if assertion_id:
            assertions_by_id[assertion_id] = assertion
    resolution_by_key = {
        (str(item.get("subject_ref") or ""), str(item.get("predicate") or "")): item
        for item in resolutions
    }
    property_selection_by_key = {
        (str(item.get("subject_ref") or ""), str(item.get("predicate") or "")): item
        for item in property_selections
        if item.get("subject_ref") and item.get("predicate")
    }
    conflict_refs_by_subject: dict[str, tuple[str, ...]] = defaultdict(tuple)
    conflict_groups: dict[str, list[str]] = defaultdict(list)
    for conflict in conflicts:
        if conflict.get("subject_ref") and conflict.get("conflict_id"):
            conflict_groups[str(conflict["subject_ref"])].append(str(conflict["conflict_id"]))
    conflict_refs_by_subject = {
        subject_ref: tuple(sorted(refs))
        for subject_ref, refs in conflict_groups.items()
    }
    level_elevations = _level_elevations(spatial_objects)
    placements_by_view = _view_placements(spatial_objects)
    vertical_view = VerticalSystemView.try_open(spatial_root.parent)

    resolved: list[dict[str, Any]] = []
    for candidate in candidates:
        candidate_id = str(
            candidate.get("candidate_group_id")
            or candidate.get("candidate_id")
            or ""
        )
        if not candidate_id or not _is_column_candidate(candidate):
            continue
        observation_ref = str(candidate.get("observation_ref") or "")
        observation = observations_by_id.get(observation_ref, {})
        properties: dict[str, tuple[Any, PropertyState]] = {}
        for predicate in (
            "member_mark",
            "profile",
            "material",
            "reinforcement",
            "grid_location",
            "level_scope",
            "plan_center",
        ):
            properties[predicate] = _resolved_property(
                candidate_id,
                predicate,
                assertions_by_subject,
                assertions_by_id,
                resolution_by_key,
                property_selection_by_key,
                property_selections_are_authoritative,
            )

        level_scope = properties["level_scope"][0]
        if not property_selections_are_authoritative and not isinstance(level_scope, Mapping):
            level_scope = candidate.get("level_scope")
        if not property_selections_are_authoritative and not isinstance(level_scope, Mapping):
            level_scope = observation.get("level_scope")
        if not isinstance(level_scope, Mapping):
            level_scope = {}

        local_center = properties["plan_center"][0]
        if not _point(local_center) and _candidate_geometry_fallback_ok(
            properties["plan_center"][1],
            property_selections_are_authoritative,
        ):
            local_center = candidate.get("center_building") or candidate.get("center_local")
        profile = properties["profile"][0]
        if profile is None and _candidate_geometry_fallback_ok(
            properties["profile"][1],
            property_selections_are_authoritative,
        ):
            profile = candidate.get("profile_candidate") or candidate.get("profile")
        member_mark = properties["member_mark"][0]
        if member_mark is None and not property_selections_are_authoritative:
            mark_values = {
                str(mark["value"])
                for mark in candidate.get("member_mark_candidates") or []
                if isinstance(mark, Mapping) and mark.get("value")
            }
            if len(mark_values) == 1:
                member_mark = mark_values.pop()
        view_ref = str(
            candidate.get("view_ref")
            or (observation.get("document_context") or {}).get("view_ref")
            or ""
        )
        placement, coordinate_frame_ref, placement_basis = _building_placement(
            local_center,
            candidate,
            view_ref,
            placements_by_view,
        )
        building_ref = str(
            candidate.get("building_ref")
            or observation.get("building_ref")
            or "building:unresolved"
        )
        assertion_refs = tuple(
            sorted(
                str(item["assertion_id"])
                for item in assertions_by_subject.get(candidate_id, [])
                if item.get("assertion_id")
            )
        )
        evidence_refs = tuple(
            sorted(
                {
                    str(ref)
                    for item in assertions_by_subject.get(candidate_id, [])
                    for ref in item.get("evidence_refs") or []
                    if ref
                }
                | {
                    str(ref)
                    for ref in candidate.get("evidence_refs") or []
                    if ref
                }
                | {
                    str(ref)
                    for ref in (
                        profile.get("evidence_refs") or []
                        if isinstance(profile, Mapping)
                        else []
                    )
                    if ref
                }
            )
        )
        drawing_number = _item_drawing_number(
            {
                "view_ref": view_ref,
                "observation_ref": observation_ref,
                "candidate": candidate,
            },
            observations_by_id,
            placements_by_view,
        )
        resolved.append(
            {
                "candidate": candidate,
                "candidate_id": candidate_id,
                "observation_ref": observation_ref or None,
                "building_ref": building_ref,
                "view_ref": view_ref or None,
                "drawing_number": drawing_number,
                "member_mark": member_mark,
                "profile": profile,
                "material": properties["material"][0],
                "reinforcement": properties["reinforcement"][0],
                "grid_location": properties["grid_location"][0],
                "level_scope": dict(level_scope),
                "placement": placement,
                "coordinate_frame_ref": coordinate_frame_ref,
                "placement_basis": placement_basis,
                "property_states": {key: value[1] for key, value in properties.items()},
                "assertion_refs": assertion_refs,
                "evidence_refs": evidence_refs,
            }
        )

    type_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    run_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in resolved:
        type_groups[_type_key(item)].append(item)
        run_groups[_run_key(item)].append(item)

    type_records: list[ColumnType] = []
    type_ref_by_candidate: dict[str, str] = {}
    for key, items in sorted(type_groups.items()):
        column_type_id = "column-type:" + _digest(key)
        for item in items:
            type_ref_by_candidate[item["candidate_id"]] = column_type_id
        states = _merge_property_states(items, ("profile", "material", "reinforcement"))
        profile = _shared_profile(items)
        material = _bound_material(
            _shared_value(items, "material"), "column", material_catalog
        )
        reinforcement = _shared_value(items, "reinforcement")
        type_records.append(
            ColumnType(
                column_type_id=column_type_id,
                building_ref=str(items[0]["building_ref"]),
                member_marks=_strings(item.get("member_mark") for item in items),
                profile=profile,
                material=material,
                reinforcement=reinforcement,
                applicable_level_scopes=_unique_mappings(
                    item["level_scope"] for item in items if item.get("level_scope")
                ),
                property_states=states,
                observation_refs=_strings(item.get("observation_ref") for item in items),
                assertion_refs=_merge_refs(items, "assertion_refs"),
                evidence_refs=_merge_refs(items, "evidence_refs"),
                completeness_status=_completeness(
                    states,
                    required=("profile",),
                ),
            )
        )

    run_id_by_candidate: dict[str, str] = {}
    segment_records: list[ColumnDesignSegment] = []
    segment_ref_by_candidate: dict[str, str] = {}
    segment_support_by_ref: dict[str, dict[str, tuple[str, ...]]] = {}
    run_payloads: list[tuple[str, str, list[dict[str, Any]]]] = []
    for key, items in sorted(run_groups.items()):
        column_run_id = "column-run:" + _digest(key)
        items = sorted(items, key=lambda item: str(item["candidate_id"]))
        identity_basis = _run_identity_basis(items[0])
        segment_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for item in items:
            run_id_by_candidate[item["candidate_id"]] = column_run_id
            type_ref = type_ref_by_candidate[item["candidate_id"]]
            scope_key = _segment_scope_key(
                item.get("level_scope"),
                candidate_id=str(item["candidate_id"]),
            )
            segment_groups[(type_ref, scope_key)].append(item)

        for (type_ref, scope_key), segment_items in sorted(segment_groups.items()):
            segment_id = "column-design-segment:" + _digest(
                column_run_id + "|" + type_ref + "|" + scope_key
            )
            for item in segment_items:
                segment_ref_by_candidate[item["candidate_id"]] = segment_id
            representative = segment_items[0]
            level_scope = representative["level_scope"]
            bottom_ref, top_ref = _scope_levels(level_scope)
            column_z = _structure_column_z(
                vertical_view, representative.get("drawing_number")
            )
            if column_z is not None:
                bottom_elevation_m = column_z.z_bottom
                top_elevation_m = column_z.z_top
                z_status = column_z.z_status
                storey_ref = column_z.storey_ref
                z_source = column_z.z_source
                datum_ref = column_z.datum_ref
            else:
                bottom_elevation_m = level_elevations.get(bottom_ref)
                top_elevation_m = level_elevations.get(top_ref)
                z_status = None
                storey_ref = None
                z_source = None
                datum_ref = None
            states = _merge_property_states(
                segment_items,
                ("profile", "material", "reinforcement", "level_scope"),
            )
            completeness_statuses = {
                _segment_completeness(
                    item,
                    bottom_ref,
                    top_ref,
                    bottom_elevation_m,
                    top_elevation_m,
                )
                for item in segment_items
            }
            completeness_status = next(
                status
                for status in ("conflict", "unresolved", "partial", "complete")
                if status in completeness_statuses
            )
            assertion_refs = _merge_refs(segment_items, "assertion_refs")
            evidence_refs = _merge_refs(segment_items, "evidence_refs")
            if column_z is not None:
                evidence_refs = _strings(
                    list(evidence_refs) + list(column_z.evidence_refs)
                )
            segment_records.append(
                ColumnDesignSegment(
                    column_design_segment_id=segment_id,
                    column_run_ref=column_run_id,
                    column_type_ref=type_ref,
                    building_ref=str(representative["building_ref"]),
                    level_scope=level_scope,
                    bottom_level_ref=bottom_ref,
                    top_level_ref=top_ref,
                    bottom_elevation_m=bottom_elevation_m,
                    top_elevation_m=top_elevation_m,
                    placement=representative["placement"],
                    property_states=states,
                    observation_refs=_strings(
                        item.get("observation_ref") for item in segment_items
                    ),
                    assertion_refs=assertion_refs,
                    evidence_refs=evidence_refs,
                    completeness_status=completeness_status,
                    z_status=z_status,
                    storey_ref=storey_ref,
                    z_source=z_source,
                    datum_ref=datum_ref,
                )
            )
            segment_support_by_ref[segment_id] = {
                "assertion_refs": assertion_refs,
                "evidence_refs": evidence_refs,
            }
        run_payloads.append((column_run_id, identity_basis, items))

    run_records: list[ColumnRun] = []
    segments_by_run: dict[str, list[ColumnDesignSegment]] = defaultdict(list)
    for segment in segment_records:
        segments_by_run[segment.column_run_ref].append(segment)
    for column_run_id, identity_basis, items in run_payloads:
        grid_location = _normalized_grid_identity(items[0].get("grid_location"))
        placement = _shared_value(items, "placement")
        coordinate_frames = _strings(item.get("coordinate_frame_ref") for item in items)
        run_records.append(
            ColumnRun(
                column_run_id=column_run_id,
                building_ref=str(items[0]["building_ref"]),
                identity_key=_run_key(items[0]),
                identity_basis=identity_basis,
                member_marks=_strings(item.get("member_mark") for item in items),
                grid_location=grid_location,
                placement=placement,
                coordinate_frame_ref=coordinate_frames[0] if len(coordinate_frames) == 1 else None,
                segment_refs=tuple(
                    sorted(segment.column_design_segment_id for segment in segments_by_run[column_run_id])
                ),
                observation_refs=_strings(item.get("observation_ref") for item in items),
                assertion_refs=_merge_refs(items, "assertion_refs"),
                evidence_refs=_merge_refs(items, "evidence_refs"),
                completeness_status=_run_completeness(items, segments_by_run[column_run_id]),
            )
        )

    bindings: list[BuildingObjectBinding | FoundationObjectBinding] = []
    relations: list[BuildingRelation] = []
    for segment in segment_records:
        support = segment_support_by_ref[segment.column_design_segment_id]
        relations.extend(
            [
                _relation(
                    segment.column_run_ref,
                    segment.column_design_segment_id,
                    "has_design_segment",
                    support,
                ),
                _relation(
                    segment.column_design_segment_id,
                    segment.column_type_ref,
                    "uses_column_type",
                    support,
                ),
            ]
        )
    run_observation_relations: set[tuple[str, str]] = set()
    for item in resolved:
        candidate_id = item["candidate_id"]
        type_ref = type_ref_by_candidate[candidate_id]
        run_ref = run_id_by_candidate[candidate_id]
        segment_ref = segment_ref_by_candidate[candidate_id]
        bindings.append(
            BuildingObjectBinding(
                binding_id="building-object-binding:" + _digest(candidate_id),
                candidate_group_ref=candidate_id,
                observation_ref=item.get("observation_ref"),
                column_type_ref=type_ref,
                column_run_ref=run_ref,
                column_design_segment_ref=segment_ref,
                status="materialized_with_explicit_property_states",
                identity_basis=str(item["placement_basis"]),
            )
        )
        relations.append(
            _relation(run_ref, candidate_id, "resolved_from_candidate", item)
        )
        if item.get("observation_ref"):
            observation_ref = str(item["observation_ref"])
            relation_key = (run_ref, observation_ref)
            if relation_key not in run_observation_relations:
                relations.append(
                    _relation(run_ref, observation_ref, "observed_by", item)
                )
                run_observation_relations.add(relation_key)

    objects = [
        *(item.to_record() for item in type_records),
        *(item.to_record() for item in run_records),
        *(item.to_record() for item in segment_records),
    ]
    (
        foundation_objects,
        foundation_bindings,
        foundation_relations,
        foundation_candidates_consumed,
    ) = _build_foundation_objects(
        candidates=candidates,
        observations_by_id=observations_by_id,
        assertions_by_subject=assertions_by_subject,
        assertions_by_id=assertions_by_id,
        resolution_by_key=resolution_by_key,
        property_selection_by_key=property_selection_by_key,
        property_selections_are_authoritative=property_selections_are_authoritative,
        conflict_refs_by_subject=conflict_refs_by_subject,
        placements_by_view=placements_by_view,
        material_catalog=material_catalog,
        pile_schedule_rows=pile_schedule_rows,
        spatial_objects=spatial_objects,
    )
    objects.extend(foundation_objects)
    bindings.extend(foundation_bindings)
    relations.extend(foundation_relations)
    (
        frame_objects,
        frame_bindings,
        frame_relations,
        frame_candidates_consumed,
    ) = _build_frame_objects(
        candidates=candidates,
        observations_by_id=observations_by_id,
        assertions_by_subject=assertions_by_subject,
        assertions_by_id=assertions_by_id,
        resolution_by_key=resolution_by_key,
        property_selection_by_key=property_selection_by_key,
        property_selections_are_authoritative=property_selections_are_authoritative,
        conflict_refs_by_subject=conflict_refs_by_subject,
        placements_by_view=placements_by_view,
        level_elevations=level_elevations,
        material_catalog=material_catalog,
        knowledge_dir=knowledge_root,
        vertical_view=vertical_view,
    )
    objects.extend(frame_objects)
    bindings.extend(frame_bindings)
    relations.extend(frame_relations)
    (
        architecture_objects,
        architecture_bindings,
        architecture_relations,
        architecture_stats,
    ) = _build_architecture_objects(
        candidates=candidates,
        observations_by_id=observations_by_id,
        assertions_by_subject=assertions_by_subject,
        assertions_by_id=assertions_by_id,
        resolution_by_key=resolution_by_key,
        property_selection_by_key=property_selection_by_key,
        property_selections_are_authoritative=property_selections_are_authoritative,
        conflict_refs_by_subject=conflict_refs_by_subject,
        placements_by_view=placements_by_view,
        spatial_objects=spatial_objects,
        level_elevations=level_elevations,
        storey_height_schedule=storey_height_schedule,
    )
    objects.extend(architecture_objects)
    bindings.extend(architecture_bindings)
    relations.extend(architecture_relations)
    _sort_model_outputs(objects, bindings, relations)
    destination.mkdir(parents=True, exist_ok=True)
    _write_jsonl(destination / "building_objects.jsonl", objects)
    _write_jsonl(destination / "building_relations.jsonl", (item.to_record() for item in relations))
    _write_jsonl(destination / "object_bindings.jsonl", (item.to_record() for item in bindings))

    object_counts = dict(sorted(Counter(item["object_type"] for item in objects).items()))
    status_counts = dict(
        sorted(Counter(item["completeness_status"] for item in objects).items())
    )
    summary = {
        "schema_version": SCHEMA_VERSION,
        "candidate_groups_consumed": (
            len(resolved)
            + foundation_candidates_consumed
            + frame_candidates_consumed
            + int(architecture_stats.get("candidates_consumed") or 0)
        ),
        "column_candidate_groups_consumed": len(resolved),
        "foundation_candidate_groups_consumed": foundation_candidates_consumed,
        "frame_candidate_groups_consumed": frame_candidates_consumed,
        "architecture_candidate_groups_consumed": architecture_stats.get(
            "candidates_consumed", 0
        ),
        "architecture_promotion": architecture_stats,
        "building_objects": {"total": len(objects), "by_type": object_counts},
        "building_relations": len(relations),
        "object_bindings": len(bindings),
        "completeness_statuses": status_counts,
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-building-model",
        "inputs": {
            "spatial_observations_dir": str(spatial_root),
            "assertions_dir": str(assertion_root),
            "knowledge_dir": str(knowledge_root),
        },
        "outputs": {
            "building_objects": "building_objects.jsonl",
            "building_relations": "building_relations.jsonl",
            "object_bindings": "object_bindings.jsonl",
            "summary": "summary.json",
        },
        "content_summary": summary,
    }
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    return manifest


def _build_foundation_objects(
    *,
    candidates: Sequence[Mapping[str, Any]],
    observations_by_id: Mapping[str, Mapping[str, Any]],
    assertions_by_subject: Mapping[str, Sequence[Mapping[str, Any]]],
    assertions_by_id: Mapping[str, Mapping[str, Any]],
    resolution_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
    property_selection_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
    property_selections_are_authoritative: bool,
    conflict_refs_by_subject: Mapping[str, tuple[str, ...]],
    placements_by_view: Mapping[str, Mapping[str, Any]],
    material_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    pile_schedule_rows: Sequence[Mapping[str, Any]] = (),
    spatial_objects: Sequence[Mapping[str, Any]] = (),
) -> tuple[
    list[dict[str, Any]],
    list[FoundationObjectBinding],
    list[BuildingRelation],
    int,
]:
    resolved: list[dict[str, Any]] = []
    for candidate in candidates:
        element_class = _foundation_element_class(candidate)
        if element_class is None:
            continue
        candidate_id = str(
            candidate.get("candidate_group_id") or candidate.get("candidate_id") or ""
        )
        if not candidate_id:
            continue
        observation_ref = str(candidate.get("observation_ref") or "")
        observation = observations_by_id.get(observation_ref, {})
        if element_class == "pile_cap" and is_oversized_pile_cap_profile(
            candidate.get("profile_candidate")
        ):
            continue
        predicates = (
            (
                "pile_mark",
                "pile_type_designation",
                "profile",
                "material",
                "grid_location",
                "plan_center",
                "parameter_requirements",
                "head_elevation",
                "toe_elevation_or_length",
            )
            if element_class == "pile"
            else (
                "pile_cap_mark",
                "profile",
                "material",
                "grid_location",
                "plan_center",
                "parameter_requirements",
                "elevation",
                "vertical_thickness",
            )
        )
        properties = {
            predicate: _resolved_property(
                candidate_id,
                predicate,
                assertions_by_subject,
                assertions_by_id,
                resolution_by_key,
                property_selection_by_key,
                property_selections_are_authoritative,
            )
            for predicate in predicates
        }
        profile = properties["profile"][0]
        if profile is None and _candidate_geometry_fallback_ok(
            properties["profile"][1],
            property_selections_are_authoritative,
        ):
            profile = candidate.get("profile_candidate")
        center = properties["plan_center"][0]
        if not _point(center) and _candidate_geometry_fallback_ok(
            properties["plan_center"][1],
            property_selections_are_authoritative,
        ):
            center = candidate.get("center_building") or candidate.get("center_local")
        view_ref = str(
            candidate.get("view_ref")
            or (observation.get("document_context") or {}).get("view_ref")
            or ""
        )
        placement, coordinate_frame_ref, placement_basis = _building_placement(
            center,
            candidate,
            view_ref,
            placements_by_view,
        )
        building_ref = str(
            candidate.get("building_ref")
            or observation.get("building_ref")
            or "building:unresolved"
        )
        subject_assertions = assertions_by_subject.get(candidate_id, ())
        assertion_refs = _strings(
            item.get("assertion_id") for item in subject_assertions
        )
        evidence_refs = _strings(
            ref for item in subject_assertions for ref in item.get("evidence_refs") or []
        )
        parameter_requirements = properties["parameter_requirements"][0]
        if (
            not property_selections_are_authoritative
            and not isinstance(parameter_requirements, Mapping)
        ):
            parameter_requirements = candidate.get("parameter_requirements") or {}
        if not isinstance(parameter_requirements, Mapping):
            parameter_requirements = {}
        missing_parameters = _strings(parameter_requirements.get("missing") or ())
        source_entity_refs = _candidate_source_refs(candidate)
        resolved.append(
            {
                "candidate": candidate,
                "candidate_id": candidate_id,
                "element_class": element_class,
                "observation_ref": observation_ref or None,
                "building_ref": building_ref,
                "sheet_ref": str(candidate.get("sheet_ref") or "") or None,
                "view_ref": view_ref or None,
                "profile": profile,
                "material": properties["material"][0],
                "grid_location": properties["grid_location"][0],
                "placement": placement,
                "coordinate_frame_ref": coordinate_frame_ref,
                "placement_basis": placement_basis,
                "parameter_requirements": dict(parameter_requirements),
                "missing_parameters": missing_parameters,
                "property_states": {
                    key: value[1] for key, value in properties.items()
                },
                "pile_mark": (
                    properties.get("pile_mark", (None,))[0]
                    if element_class == "pile"
                    else None
                ),
                "pile_type_designation": (
                    properties.get("pile_type_designation", (None,))[0]
                    if element_class == "pile"
                    else None
                ),
                "pile_cap_mark": (
                    properties.get("pile_cap_mark", (None,))[0]
                    if element_class == "pile_cap"
                    else None
                ),
                "vertical_thickness": (
                    properties.get("vertical_thickness", (None,))[0]
                    if element_class == "pile_cap"
                    else None
                ),
                "source_entity_refs": source_entity_refs,
                "assertion_refs": assertion_refs,
                "evidence_refs": evidence_refs,
                "conflict_refs": tuple(
                    conflict_refs_by_subject.get(candidate_id, ())
                ),
                "confidence": dict(candidate.get("confidence") or {}),
                "completeness": dict(candidate.get("completeness") or {}),
            }
        )

    type_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in resolved:
        type_groups[_foundation_type_key(item)].append(item)

    type_ref_by_candidate: dict[str, str] = {}
    type_objects: list[PileType | PileCapType] = []
    for key, items in sorted(type_groups.items()):
        element_class = str(items[0]["element_class"])
        type_ref = (
            "pile-type:" + _digest(key)
            if element_class == "pile"
            else "pile-cap-type:" + _digest(key)
        )
        for item in items:
            type_ref_by_candidate[item["candidate_id"]] = type_ref
        common_states = _merge_property_states(
            items,
            (
                ("profile", "material", "pile_type_designation")
                if element_class == "pile"
                else ("profile", "material", "vertical_thickness")
            ),
        )
        missing_parameters = _strings(
            value for item in items for value in item["missing_parameters"]
        )
        common = {
            "building_ref": str(items[0]["building_ref"]),
            "profile": _shared_profile(items),
            "material": _bound_material(
                _shared_value(items, "material"),
                element_class,
                material_catalog,
            ),
            "property_states": common_states,
            "parameter_requirements": _shared_mapping(items, "parameter_requirements"),
            "missing_parameters": missing_parameters,
            "observation_refs": _strings(item.get("observation_ref") for item in items),
            "assertion_refs": _merge_refs(items, "assertion_refs"),
            "evidence_refs": _merge_refs(items, "evidence_refs"),
            "conflict_refs": _merge_refs(items, "conflict_refs"),
            "completeness_status": _foundation_type_completeness(
                items,
                common_states,
                missing_parameters,
            ),
        }
        if element_class == "pile":
            marks = _strings(item.get("pile_mark") for item in items)
            designations = _strings(
                item.get("pile_type_designation") for item in items
            )
            length_m, top_m, extra_desigs, extra_evidence = _pile_schedule_for_marks(
                marks, pile_schedule_rows
            )
            type_objects.append(
                PileType(
                    pile_type_id=type_ref,
                    pile_marks=marks,
                    type_designations=_strings([*designations, *extra_desigs]),
                    pile_length_m=length_m,
                    top_elevation_m=top_m,
                    **{
                        **common,
                        "evidence_refs": _strings(
                            [*common["evidence_refs"], *extra_evidence]
                        ),
                    },
                )
            )
        else:
            type_objects.append(
                PileCapType(
                    pile_cap_type_id=type_ref,
                    pile_cap_marks=_strings(
                        item.get("pile_cap_mark") for item in items
                    ),
                    vertical_thickness=_shared_value(items, "vertical_thickness"),
                    **common,
                )
            )

    instance_objects: list[PileInstance | PileCapInstance] = []
    bindings: list[FoundationObjectBinding] = []
    relations: list[BuildingRelation] = []
    for item in resolved:
        candidate_id = str(item["candidate_id"])
        type_ref = type_ref_by_candidate[candidate_id]
        identity_key = _foundation_instance_key(item)
        element_class = str(item["element_class"])
        instance_ref = (
            "pile-instance:" + _digest(identity_key)
            if element_class == "pile"
            else "pile-cap-instance:" + _digest(identity_key)
        )
        completeness_status = _foundation_instance_completeness(item)
        shared = {
            "building_ref": str(item["building_ref"]),
            "identity_key": identity_key,
            "identity_basis": str(item["placement_basis"]),
            "candidate_group_ref": candidate_id,
            "grid_location": item.get("grid_location"),
            "placement": item.get("placement"),
            "coordinate_frame_ref": item.get("coordinate_frame_ref"),
            "sheet_ref": item.get("sheet_ref"),
            "view_ref": item.get("view_ref"),
            "source_entity_refs": item["source_entity_refs"],
            "property_states": item["property_states"],
            "parameter_requirements": item["parameter_requirements"],
            "missing_parameters": item["missing_parameters"],
            "confidence": item["confidence"],
            "completeness": item["completeness"],
            "observation_refs": _strings([item.get("observation_ref")]),
            "assertion_refs": item["assertion_refs"],
            "evidence_refs": item["evidence_refs"],
            "conflict_refs": item["conflict_refs"],
            "completeness_status": completeness_status,
        }
        if element_class == "pile":
            instance_objects.append(
                PileInstance(
                    pile_instance_id=instance_ref,
                    pile_type_ref=type_ref,
                    pile_mark=(
                        str(item["pile_mark"]) if item.get("pile_mark") else None
                    ),
                    **shared,
                )
            )
        else:
            instance_objects.append(
                PileCapInstance(
                    pile_cap_instance_id=instance_ref,
                    pile_cap_type_ref=type_ref,
                    pile_cap_mark=(
                        str(item["pile_cap_mark"])
                        if item.get("pile_cap_mark")
                        else None
                    ),
                    **shared,
                )
            )
        bindings.append(
            FoundationObjectBinding(
                binding_id="foundation-object-binding:" + _digest(candidate_id),
                element_class=element_class,
                candidate_group_ref=candidate_id,
                observation_ref=item.get("observation_ref"),
                type_ref=type_ref,
                instance_ref=instance_ref,
                status="materialized_provisional_with_missing_parameter_state",
                identity_basis=str(item["placement_basis"]),
                assertion_refs=item["assertion_refs"],
                conflict_refs=item["conflict_refs"],
            )
        )
        relations.extend(
            [
                _relation(instance_ref, type_ref, f"uses_{element_class}_type", item),
                _relation(instance_ref, candidate_id, "resolved_from_candidate", item),
                _relation(
                    instance_ref,
                    str(item["building_ref"]),
                    "belongs_to_building",
                    item,
                ),
            ]
        )
        if item.get("observation_ref"):
            relations.append(
                _relation(
                    instance_ref,
                    str(item["observation_ref"]),
                    "observed_by",
                    item,
                )
            )
        if item.get("sheet_ref"):
            relations.append(
                _relation(
                    instance_ref,
                    str(item["sheet_ref"]),
                    "documented_on_sheet",
                    item,
                )
            )
        if item.get("view_ref"):
            relations.append(
                _relation(
                    instance_ref,
                    str(item["view_ref"]),
                    "observed_in_view",
                    item,
                )
            )
        grid_location = item.get("grid_location")
        if isinstance(grid_location, Mapping):
            if grid_location.get("intersection_ref"):
                relations.append(
                    _relation(
                        instance_ref,
                        str(grid_location["intersection_ref"]),
                        "located_at_grid_intersection_with_offset",
                        item,
                    )
                )
            for axis_ref in grid_location.get("axis_refs") or []:
                relations.append(
                    _relation(instance_ref, str(axis_ref), "located_by_grid_axis", item)
                )

    type_objects.extend(
        _catalog_pile_types_from_schedule(
            pile_schedule_rows,
            type_objects,
            spatial_objects,
            material_catalog,
        )
    )
    objects = [
        *(item.to_record() for item in type_objects),
        *(item.to_record() for item in instance_objects),
    ]
    return objects, bindings, relations, len(resolved)


PAGE_MATCH_MARK_BASIS = "page_min_cost_unused_pingfa"
PAGE_MATCH_PROFILE_BASIS = "page_min_cost_unused_pingfa_section"
PEER_WIDTH_MARK_BASIS = "nearest_same_drawn_width_peer"
PEER_WIDTH_PROFILE_BASIS = "nearest_same_drawn_width_peer_section"
PEER_WIDTH_TOL_MM = 30.0
PEER_MARK_LENGTH_RATIO = 0.65
PINGFA_NEAR_BEAM_MM = 5000.0


def _apply_unlabeled_beam_page_matching(
    resolved: Sequence[dict[str, Any]],
    *,
    knowledge_dir: str | Path | None,
    observations_by_id: Mapping[str, Mapping[str, Any]],
    placements_by_view: Mapping[str, Mapping[str, Any]],
) -> None:
    """Fill unlabeled beams from unused same-sheet pingfa via global min-cost.

    Does not invent marks, does not override an L5/leader mark, and does not
    cross ``view_ref``. An annotation instance already bound to a beam is not
    reused; the same mark may label several beams of that type.
    """

    if knowledge_dir is None:
        return
    knowledge_root = Path(knowledge_dir)
    if not knowledge_root.is_dir():
        return

    by_view: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in resolved:
        if item.get("element_class") != "beam":
            continue
        view_ref = str(item.get("view_ref") or "")
        drawing = _item_drawing_number(item, observations_by_id, placements_by_view)
        if not view_ref or not drawing:
            continue
        by_view[(drawing, view_ref)].append(item)

    for (drawing, view_ref), items in by_view.items():
        unlabeled = [item for item in items if not item.get("member_mark")]
        if not unlabeled:
            continue
        matrix = _placement_matrix(placements_by_view.get(view_ref))
        if matrix is None:
            continue
        groups, declarations = load_pingfa_groups(
            knowledge_root,
            sheet=drawing,
            matrix=matrix,
        )
        # First consume marks that no beam on this view has yet (JLL12→7).
        # Then allow extra instances of already-used marks (JLL3（2）→8).
        _match_unused_pingfa(
            items,
            groups,
            declarations,
            view_ref=view_ref,
            allow_used_marks=False,
        )
        _match_unused_pingfa(
            items,
            groups,
            declarations,
            view_ref=view_ref,
            allow_used_marks=True,
        )
        _apply_nearest_same_width_fallback(items)


def _match_unused_pingfa(
    items: Sequence[dict[str, Any]],
    groups: Sequence[Any],
    declarations: Mapping[str, Mapping[str, Any]],
    *,
    view_ref: str,
    allow_used_marks: bool,
) -> None:
    unlabeled = [item for item in items if not item.get("member_mark")]
    if not unlabeled:
        return
    used_marks = {
        _beam_mark_key(item.get("member_mark"))
        for item in items
        if item.get("member_mark")
    }
    unused = []
    for group in groups:
        if not group.mark:
            continue
        mark_used = _beam_mark_key(group.mark) in used_marks
        if mark_used != allow_used_marks:
            continue
        if _pingfa_already_bound(group, items):
            continue
        if not _pingfa_near_beams(group, items):
            continue
        unused.append(group)
    if not unused:
        return
    beams = [_beam_match_record(item) for item in unlabeled]
    peers = [_beam_match_record(item) for item in items if item.get("member_mark")]
    annotations = [
        _pingfa_match_record(
            group,
            view_ref=view_ref,
            declaration=declarations.get(str(group.mark or "")),
        )
        for group in unused
    ]
    edges = build_beam_edges(
        beams,
        annotations,
        other_context={"other_beams": peers},
    )
    if not edges:
        return
    result = match_min_cost(
        edges,
        left_ids=[beam["id"] for beam in beams],
        right_ids=[annotation["id"] for annotation in annotations],
    )
    annotations_by_id = {annotation["id"]: annotation for annotation in annotations}
    items_by_id = {item["candidate_id"]: item for item in unlabeled}
    for match in result.get("matches") or ():
        item = items_by_id.get(str(match.get("left_ref") or ""))
        annotation = annotations_by_id.get(str(match.get("right_ref") or ""))
        if item is None or annotation is None or item.get("member_mark"):
            continue
        _adopt_page_matched_pingfa(
            item,
            annotation,
            declarations.get(str(annotation.get("mark") or "")),
        )


def _apply_nearest_same_width_fallback(items: Sequence[dict[str, Any]]) -> None:
    """Fill leftover unlabeled beams from the nearest same-drawn-width peer.

    A missing mark is not a missing beam. Same-sheet, same-orientation neighbors
    with the same double-line width already carry a section; copy that section
    so the model stays closed. Copy the mark only when lengths are comparable,
    so a 2.6 m stair beam does not inherit a 14 m through-beam number.
    """

    labeled = [
        item
        for item in items
        if item.get("element_class") == "beam"
        and item.get("member_mark")
        and (item.get("profile") or _drawn_width(item) is not None)
    ]
    if not labeled:
        return
    for item in items:
        if item.get("element_class") != "beam" or item.get("member_mark"):
            continue
        width = _drawn_width(item)
        if width is None:
            continue
        orientation = _beam_orientation(item)
        length = _beam_length(item)
        peers = [
            peer
            for peer in labeled
            if _drawn_width(peer) is not None
            and abs(float(_drawn_width(peer)) - width) <= PEER_WIDTH_TOL_MM
            and _beam_orientation(peer) == orientation
        ]
        if not peers:
            peers = [
                peer
                for peer in labeled
                if _drawn_width(peer) is not None
                and abs(float(_drawn_width(peer)) - width) <= PEER_WIDTH_TOL_MM
            ]
        if not peers:
            continue
        peer = min(peers, key=lambda other: _beam_midpoint_distance(item, other))
        evidence = _strings(
            [*(item.get("evidence_refs") or ()), *(peer.get("evidence_refs") or ())]
        )
        if item.get("profile") is None and isinstance(peer.get("profile"), Mapping):
            profile = dict(peer["profile"])
            profile["basis"] = PEER_WIDTH_PROFILE_BASIS
            profile["evidence_refs"] = list(evidence)
            item["profile"] = profile
        peer_length = _beam_length(peer)
        copy_mark = (
            length is not None
            and peer_length is not None
            and min(length, peer_length) / max(length, peer_length)
            >= PEER_MARK_LENGTH_RATIO
        )
        if copy_mark:
            item["member_mark"] = peer.get("member_mark")
            item["member_mark_basis"] = PEER_WIDTH_MARK_BASIS
            if item.get("reinforcement") is None and isinstance(
                peer.get("reinforcement"), Mapping
            ):
                reinforcement = dict(peer["reinforcement"])
                reinforcement["basis"] = PEER_WIDTH_MARK_BASIS
                reinforcement["evidence_refs"] = list(evidence)
                item["reinforcement"] = reinforcement
            labeled.append(item)
        item["evidence_refs"] = evidence
        missing = [
            name
            for name in item.get("missing_parameters") or ()
            if name != "section" or item.get("profile") is None
        ]
        item["missing_parameters"] = missing
        requirements = dict(item.get("parameter_requirements") or {})
        requirements["missing"] = [
            name
            for name in requirements.get("missing") or ()
            if name != "section" or item.get("profile") is None
        ]
        item["parameter_requirements"] = requirements
        completeness = dict(item.get("completeness") or {})
        if item.get("member_mark"):
            completeness["member_mark"] = "complete"
        if item.get("profile"):
            completeness["profile"] = "complete"
        item["completeness"] = completeness
        states = dict(item.get("property_states") or {})
        if item.get("member_mark"):
            states["member_mark"] = PropertyState(
                status="adopted",
                evidence_refs=tuple(evidence),
            )
        if item.get("profile"):
            states["profile"] = PropertyState(
                status="adopted",
                evidence_refs=tuple(evidence),
            )
        item["property_states"] = states


def _drawn_width(item: Mapping[str, Any]) -> float | None:
    axis = (item.get("candidate") or {}).get("beam_axis_candidate") or item.get("axis") or {}
    if not isinstance(axis, Mapping):
        axis = {}
    try:
        width = float(axis.get("double_line_width"))
    except (TypeError, ValueError):
        return None
    return width if width > 0 else None


def _beam_orientation(item: Mapping[str, Any]) -> str:
    axis = (item.get("candidate") or {}).get("beam_axis_candidate") or item.get("axis") or {}
    if isinstance(axis, Mapping) and axis.get("orientation"):
        return str(axis.get("orientation"))
    start, end = _beam_ends_xy(item)
    if start is None or end is None:
        return ""
    return "x" if abs(end[0] - start[0]) >= abs(end[1] - start[1]) else "y"


def _beam_length(item: Mapping[str, Any]) -> float | None:
    axis = (item.get("candidate") or {}).get("beam_axis_candidate") or item.get("axis") or {}
    if isinstance(axis, Mapping):
        try:
            length = float(axis.get("length"))
        except (TypeError, ValueError):
            length = None
        if length is not None and length > 0:
            return length
    start, end = _beam_ends_xy(item)
    if start is None or end is None:
        return None
    return ((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2) ** 0.5


def _beam_ends_xy(
    item: Mapping[str, Any],
) -> tuple[tuple[float, float] | None, tuple[float, float] | None]:
    axis = (item.get("candidate") or {}).get("beam_axis_candidate") or item.get("axis") or {}
    if not isinstance(axis, Mapping):
        return None, None
    start = axis.get("start")
    end = axis.get("end")
    if (
        isinstance(start, Sequence)
        and isinstance(end, Sequence)
        and len(start) >= 2
        and len(end) >= 2
    ):
        return (float(start[0]), float(start[1])), (float(end[0]), float(end[1]))
    return None, None


def _beam_midpoint_distance(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    a0, a1 = _beam_ends_xy(left)
    b0, b1 = _beam_ends_xy(right)
    if a0 is None or a1 is None or b0 is None or b1 is None:
        return 1e12
    ax, ay = (a0[0] + a1[0]) / 2.0, (a0[1] + a1[1]) / 2.0
    bx, by = (b0[0] + b1[0]) / 2.0, (b0[1] + b1[1]) / 2.0
    return ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5


def _pingfa_already_bound(group: Any, items: Sequence[Mapping[str, Any]]) -> bool:
    """True when this annotation instance already sits on a labeled beam."""

    group_refs = {str(ref) for ref in getattr(group, "evidence_refs", ()) if ref}
    if not group_refs:
        return False
    mark = _beam_mark_key(getattr(group, "mark", None))
    for item in items:
        if _beam_mark_key(item.get("member_mark")) != mark:
            continue
        if group_refs & _item_pingfa_evidence(item):
            return True
    return False


def _item_pingfa_evidence(item: Mapping[str, Any]) -> set[str]:
    refs = {str(ref) for ref in item.get("evidence_refs") or () if ref}
    candidate = item.get("candidate") or {}
    if isinstance(candidate, Mapping):
        refs.update(str(ref) for ref in candidate.get("evidence_refs") or () if ref)
        for mark in candidate.get("member_mark_candidates") or ():
            if isinstance(mark, Mapping):
                refs.update(str(ref) for ref in mark.get("evidence_refs") or () if ref)
    return refs


def _pingfa_near_beams(group: Any, items: Sequence[Mapping[str, Any]]) -> bool:
    """Drop schedule/legend pingfa that sits far outside every beam on the sheet."""

    bbox = getattr(group, "bbox", None)
    if not isinstance(bbox, Sequence) or len(bbox) < 4:
        return True
    try:
        point = (
            (float(bbox[0]) + float(bbox[2])) / 2.0,
            (float(bbox[1]) + float(bbox[3])) / 2.0,
        )
    except (TypeError, ValueError):
        return True
    best: float | None = None
    for item in items:
        start, end = _beam_ends_xy(item)
        if start is None or end is None:
            continue
        distance = _point_to_segment(point, start, end)
        if best is None or distance < best:
            best = distance
    return best is None or best <= PINGFA_NEAR_BEAM_MM


def _point_to_segment(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length2 = dx * dx + dy * dy
    if length2 <= 1e-12:
        return ((point[0] - start[0]) ** 2 + (point[1] - start[1]) ** 2) ** 0.5
    t = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length2
    t = max(0.0, min(1.0, t))
    closest = (start[0] + t * dx, start[1] + t * dy)
    return ((point[0] - closest[0]) ** 2 + (point[1] - closest[1]) ** 2) ** 0.5


def _item_drawing_number(
    item: Mapping[str, Any],
    observations_by_id: Mapping[str, Mapping[str, Any]],
    placements_by_view: Mapping[str, Mapping[str, Any]],
) -> str:
    view_ref = str(item.get("view_ref") or "")
    placement = placements_by_view.get(view_ref) or {}
    drawing = str(placement.get("drawing_number") or "").strip()
    if drawing:
        return drawing
    observation = observations_by_id.get(str(item.get("observation_ref") or ""), {})
    context = observation.get("document_context") or {}
    drawing = str(context.get("drawing_number") or "").strip()
    if drawing:
        return drawing
    candidate = item.get("candidate") or {}
    parts = str(candidate.get("view_placement_ref") or "").split(":")
    if len(parts) >= 3 and parts[2]:
        return parts[2].upper()
    return ""


def _placement_matrix(placement: Mapping[str, Any] | None) -> Any:
    if not isinstance(placement, Mapping):
        return None
    transform = placement.get("transform") or {}
    if not isinstance(transform, Mapping):
        return None
    matrix = transform.get("matrix_4x4")
    if isinstance(matrix, Sequence) and len(matrix) >= 3:
        return matrix
    return None


def _beam_match_record(item: Mapping[str, Any]) -> dict[str, Any]:
    candidate = item.get("candidate") or {}
    axis = candidate.get("beam_axis_candidate") or item.get("axis") or {}
    if not isinstance(axis, Mapping):
        axis = {}
    return {
        "id": item["candidate_id"],
        "view_ref": item.get("view_ref"),
        "start": axis.get("start"),
        "end": axis.get("end"),
        "bbox": candidate.get("bbox"),
        "width": axis.get("double_line_width"),
        "span_count": axis.get("span_count_from_lines"),
        "mark": item.get("member_mark"),
        "level_scope": item.get("level_scope"),
        "evidence_refs": list(item.get("evidence_refs") or ()),
    }


def _pingfa_match_record(
    group: Any,
    *,
    view_ref: str,
    declaration: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    parse = dict(group.parse or {})
    if isinstance(declaration, Mapping):
        declared = declaration.get("parse") or {}
        if parse.get("section_mm") is None and declared.get("section_mm"):
            parse["section_mm"] = declared.get("section_mm")
        if parse.get("span_count") is None and declared.get("span_count") is not None:
            parse["span_count"] = declared.get("span_count")
    annotation_id = str(group.candidate_id or "") or (
        f"pingfa:{view_ref}:{group.mark}:{group.bbox}"
    )
    return {
        "id": annotation_id,
        "view_ref": view_ref,
        "mark": group.mark,
        "text": str(parse.get("source_text") or group.mark),
        "bbox": list(group.bbox),
        "kind": "single",
        "section": parse.get("section_mm"),
        "span_count": parse.get("span_count"),
        "cantilever": parse.get("cantilever"),
        "parse": parse,
        "evidence_refs": list(group.evidence_refs),
    }


def _adopt_page_matched_pingfa(
    item: dict[str, Any],
    annotation: Mapping[str, Any],
    declaration: Mapping[str, Any] | None,
) -> None:
    mark = str(annotation.get("mark") or "").strip()
    if not mark:
        return
    parse = dict(annotation.get("parse") or {})
    if isinstance(declaration, Mapping):
        parse = {**parse, **(declaration.get("parse") or {})}
    evidence = _strings(
        [
            *(item.get("evidence_refs") or ()),
            *(annotation.get("evidence_refs") or ()),
            *((declaration or {}).get("evidence_refs") or ()),
        ]
    )
    item["member_mark"] = mark
    item["member_mark_basis"] = PAGE_MATCH_MARK_BASIS
    item["evidence_refs"] = evidence
    if item.get("profile") is None:
        profile = _profile_from_pingfa_parse(parse, evidence)
        if profile is not None:
            item["profile"] = profile
    if item.get("reinforcement") is None:
        reinforcement = _reinforcement_from_pingfa_parse(parse, evidence)
        if reinforcement is not None:
            item["reinforcement"] = reinforcement
    missing = [
        name
        for name in item.get("missing_parameters") or ()
        if name != "section" or item.get("profile") is None
    ]
    item["missing_parameters"] = missing
    requirements = dict(item.get("parameter_requirements") or {})
    requirements["missing"] = [
        name
        for name in requirements.get("missing") or ()
        if name != "section" or item.get("profile") is None
    ]
    item["parameter_requirements"] = requirements
    completeness = dict(item.get("completeness") or {})
    completeness["member_mark"] = "complete"
    if item.get("profile"):
        completeness["profile"] = "complete"
    item["completeness"] = completeness
    states = dict(item.get("property_states") or {})
    states["member_mark"] = PropertyState(
        status="adopted",
        evidence_refs=tuple(evidence),
    )
    if item.get("profile"):
        states["profile"] = PropertyState(
            status="adopted",
            evidence_refs=tuple(evidence),
        )
    item["property_states"] = states


def _profile_from_pingfa_parse(
    parse: Mapping[str, Any],
    evidence: Sequence[str],
) -> dict[str, Any] | None:
    section = parse.get("section_mm")
    if not isinstance(section, Sequence) or len(section) != 2:
        return None
    try:
        width = float(section[0])
        depth = float(section[1])
    except (TypeError, ValueError):
        return None
    return {
        "kind": "rectangle",
        "width": width,
        "depth": depth,
        "diameter": None,
        "unit": "mm",
        "depth_axis": "vertical_section_height",
        "basis": PAGE_MATCH_PROFILE_BASIS,
        "evidence_refs": list(evidence),
    }


def _reinforcement_from_pingfa_parse(
    parse: Mapping[str, Any],
    evidence: Sequence[str],
) -> dict[str, Any] | None:
    fields = {
        key: parse.get(key)
        for key in (
            "stirrup",
            "top_bars",
            "bottom_bars",
            "side_bars",
            "erection_bars",
        )
        if parse.get(key) is not None
    }
    if not fields:
        return None
    return {
        **fields,
        "basis": PAGE_MATCH_MARK_BASIS,
        "evidence_refs": list(evidence),
    }


def _beam_mark_key(value: Any) -> str:
    return str(value or "").strip().upper().replace(" ", "").replace("-", "")


def _build_frame_objects(
    *,
    candidates: Sequence[Mapping[str, Any]],
    observations_by_id: Mapping[str, Mapping[str, Any]],
    assertions_by_subject: Mapping[str, Sequence[Mapping[str, Any]]],
    assertions_by_id: Mapping[str, Mapping[str, Any]],
    resolution_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
    property_selection_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
    property_selections_are_authoritative: bool,
    conflict_refs_by_subject: Mapping[str, tuple[str, ...]],
    placements_by_view: Mapping[str, Mapping[str, Any]],
    level_elevations: Mapping[str, float],
    material_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    knowledge_dir: str | Path | None = None,
    vertical_view: VerticalSystemView | None = None,
) -> tuple[
    list[dict[str, Any]],
    list[FoundationObjectBinding],
    list[BuildingRelation],
    int,
]:
    """梁/板候选升格：BeamType/BeamInstance/BeamDesignSegment、SlabType/SlabInstance。

    通用属性（member_mark/profile/level_scope/plan_center/grid_location）走
    L5 断言裁决；梁轴线、板厚、顶标高标注等确定性单源字段直接取自候选记录
    （其证据引用随候选透传）。顶标高优先级：显式"梁顶标高x.xxx"标注 >
    楼层标高；梁底标高 = 顶标高 − 梁高（证据数值的确定性算术）。缺证据的
    字段保持 None 并压低 completeness_status，不编造。
    """

    resolved: list[dict[str, Any]] = []
    for candidate in candidates:
        kind = str(candidate.get("candidate_kind") or candidate.get("kind") or "").lower()
        if kind not in {"beam", "slab"}:
            continue
        candidate_id = str(
            candidate.get("candidate_group_id") or candidate.get("candidate_id") or ""
        )
        if not candidate_id:
            continue
        observation_ref = str(candidate.get("observation_ref") or "")
        observation = observations_by_id.get(observation_ref, {})
        properties = {
            predicate: _resolved_property(
                candidate_id,
                predicate,
                assertions_by_subject,
                assertions_by_id,
                resolution_by_key,
                property_selection_by_key,
                property_selections_are_authoritative,
            )
            for predicate in (
                "member_mark",
                "profile",
                "material",
                "reinforcement",
                "grid_location",
                "level_scope",
                "plan_center",
                "parameter_requirements",
            )
        }
        level_scope = properties["level_scope"][0]
        if not isinstance(level_scope, Mapping) and _candidate_geometry_fallback_ok(
            properties["level_scope"][1],
            property_selections_are_authoritative,
        ):
            level_scope = candidate.get("level_scope")
        if not isinstance(level_scope, Mapping) and _candidate_geometry_fallback_ok(
            properties["level_scope"][1],
            property_selections_are_authoritative,
        ):
            level_scope = observation.get("level_scope")
        if not isinstance(level_scope, Mapping):
            level_scope = {}
        center = properties["plan_center"][0]
        if not _point(center) and _candidate_geometry_fallback_ok(
            properties["plan_center"][1],
            property_selections_are_authoritative,
        ):
            center = candidate.get("center_building") or candidate.get("center_local")
        # L5 没选不等于否决。同条已绑定平法编号/截面从候选带回；
        # 无号、无截面的候选保持 unresolved，不就近、不抄表。
        member_mark = properties["member_mark"][0]
        if member_mark is None and _candidate_geometry_fallback_ok(
            properties["member_mark"][1],
            property_selections_are_authoritative,
        ):
            mark_values = {
                str(mark["value"])
                for mark in candidate.get("member_mark_candidates") or []
                if isinstance(mark, Mapping) and mark.get("value")
            }
            if len(mark_values) == 1:
                member_mark = mark_values.pop()
        profile = properties["profile"][0]
        if profile is None and _candidate_geometry_fallback_ok(
            properties["profile"][1],
            property_selections_are_authoritative,
        ):
            profile = candidate.get("profile_candidate")
        view_ref = str(
            candidate.get("view_ref")
            or (observation.get("document_context") or {}).get("view_ref")
            or ""
        )
        placement, coordinate_frame_ref, placement_basis = _building_placement(
            center,
            candidate,
            view_ref,
            placements_by_view,
        )
        building_ref = str(
            candidate.get("building_ref")
            or observation.get("building_ref")
            or "building:unresolved"
        )
        subject_assertions = assertions_by_subject.get(candidate_id, ())
        parameter_requirements = properties["parameter_requirements"][0]
        if not isinstance(parameter_requirements, Mapping):
            parameter_requirements = candidate.get("parameter_requirements") or {}
        resolved.append(
            {
                "candidate": candidate,
                "candidate_id": candidate_id,
                "element_class": kind,
                "observation_ref": observation_ref or None,
                "building_ref": building_ref,
                "sheet_ref": str(candidate.get("sheet_ref") or "") or None,
                "view_ref": view_ref or None,
                "drawing_number": _item_drawing_number(
                    {
                        "view_ref": view_ref,
                        "observation_ref": observation_ref,
                        "candidate": candidate,
                    },
                    observations_by_id,
                    placements_by_view,
                ),
                "member_mark": member_mark,
                "profile": profile,
                "material": properties["material"][0],
                "reinforcement": properties["reinforcement"][0],
                "grid_location": properties["grid_location"][0],
                "level_scope": dict(level_scope),
                "placement": placement,
                "coordinate_frame_ref": coordinate_frame_ref,
                "placement_basis": placement_basis,
                "parameter_requirements": dict(parameter_requirements),
                "missing_parameters": _strings(
                    parameter_requirements.get("missing") or ()
                ),
                "property_states": {
                    key: value[1] for key, value in properties.items()
                },
                "source_entity_refs": _candidate_source_refs(candidate),
                "assertion_refs": _strings(
                    item.get("assertion_id") for item in subject_assertions
                ),
                "evidence_refs": _strings(
                    [
                        *(
                            ref
                            for item in subject_assertions
                            for ref in item.get("evidence_refs") or []
                        ),
                        *(candidate.get("evidence_refs") or []),
                        *(
                            (candidate.get("thickness_candidate") or {}).get(
                                "evidence_refs"
                            )
                            or []
                            if isinstance(candidate.get("thickness_candidate"), Mapping)
                            else []
                        ),
                        *(
                            (candidate.get("beam_axis_candidate") or {}).get(
                                "evidence_refs"
                            )
                            or []
                            if isinstance(candidate.get("beam_axis_candidate"), Mapping)
                            else []
                        ),
                    ]
                ),
                "conflict_refs": tuple(conflict_refs_by_subject.get(candidate_id, ())),
                "confidence": dict(candidate.get("confidence") or {}),
                "completeness": dict(candidate.get("completeness") or {}),
                # 确定性单源字段：直接取自候选（证据引用在字段内部）。
                "axis": _normalise_beam_axis(candidate),
                "top_note": candidate.get("top_elevation_note_candidate"),
                "boundary": candidate.get("boundary_candidate"),
                "thickness": candidate.get("thickness_candidate"),
                "top_default_note": candidate.get("top_elevation_default_note"),
            }
        )

    _apply_unlabeled_beam_page_matching(
        resolved,
        knowledge_dir=knowledge_dir,
        observations_by_id=observations_by_id,
        placements_by_view=placements_by_view,
    )

    type_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in resolved:
        type_groups[_frame_type_key(item)].append(item)

    type_ref_by_candidate: dict[str, str] = {}
    type_objects: list[BeamType | SlabType] = []
    for key, items in sorted(type_groups.items()):
        element_class = str(items[0]["element_class"])
        type_ref = (
            "beam-type:" + _digest(key)
            if element_class == "beam"
            else "slab-type:" + _digest(key)
        )
        for item in items:
            type_ref_by_candidate[item["candidate_id"]] = type_ref
        missing_parameters = _strings(
            value for item in items for value in item["missing_parameters"]
        )
        common = {
            "building_ref": str(items[0]["building_ref"]),
            "member_marks": _strings(item.get("member_mark") for item in items),
            "material": _bound_material(
                _shared_value(items, "material"),
                element_class,
                material_catalog,
            ),
            "parameter_requirements": _shared_mapping(items, "parameter_requirements"),
            "missing_parameters": missing_parameters,
            "observation_refs": _strings(item.get("observation_ref") for item in items),
            "assertion_refs": _merge_refs(items, "assertion_refs"),
            "evidence_refs": _merge_refs(items, "evidence_refs"),
            "conflict_refs": _merge_refs(items, "conflict_refs"),
        }
        if element_class == "beam":
            states = _merge_property_states(
                items, ("profile", "material", "reinforcement")
            )
            profile = _shared_profile(items)
            type_objects.append(
                BeamType(
                    beam_type_id=type_ref,
                    profile=profile,
                    reinforcement=_shared_value(items, "reinforcement"),
                    span_counts=tuple(
                        sorted(
                            {
                                int(span)
                                for item in items
                                for span in [
                                    (item.get("axis") or {}).get(
                                        "span_count_from_lines"
                                    )
                                ]
                                if span is not None
                            }
                        )
                    ),
                    property_states=states,
                    completeness_status=(
                        "conflict"
                        if any(state.status == "conflict" for state in states.values())
                        else "unresolved_profile"
                        if not profile
                        else "provisional_parameters_incomplete"
                        if missing_parameters
                        else "partial"
                        if not common["material"]
                        else "complete"
                    ),
                    **common,
                )
            )
        else:
            thickness_values = {
                round(float(item["thickness"]["value_mm"]), 3)
                for item in items
                if isinstance(item.get("thickness"), Mapping)
                and item["thickness"].get("value_mm") is not None
            }
            thickness_mm = (
                thickness_values.pop() if len(thickness_values) == 1 else None
            )
            if thickness_mm is not None and thickness_mm <= 0:
                thickness_mm = None
            states = _merge_property_states(items, ("profile", "material"))
            type_objects.append(
                SlabType(
                    slab_type_id=type_ref,
                    thickness_mm=thickness_mm,
                    thickness_basis=(
                        "sheet_slab_thickness_definition_text"
                        if thickness_mm is not None
                        else None
                    ),
                    property_states=states,
                    completeness_status=(
                        "conflict"
                        if any(state.status == "conflict" for state in states.values())
                        else "unresolved_thickness"
                        if thickness_mm is None
                        else "provisional_parameters_incomplete"
                        if missing_parameters
                        else "complete"
                    ),
                    **common,
                )
            )

    objects: list[dict[str, Any]] = [item.to_record() for item in type_objects]
    bindings: list[FoundationObjectBinding] = []
    relations: list[BuildingRelation] = []
    for item in resolved:
        candidate_id = str(item["candidate_id"])
        element_class = str(item["element_class"])
        type_ref = type_ref_by_candidate[candidate_id]
        identity_key = _frame_instance_key(item)
        instance_ref = (
            "beam-instance:" + _digest(identity_key)
            if element_class == "beam"
            else "slab-instance:" + _digest(identity_key)
        )
        top_level_ref = _scope_levels(item["level_scope"])[1]
        plan_z = (
            vertical_view.resolve_plan_top(str(item.get("drawing_number") or ""))
            if vertical_view is not None
            else None
        )
        if plan_z is not None and plan_z.z_top is not None:
            level_top_elevation = plan_z.z_top
        elif plan_z is not None:
            level_top_elevation = None
        else:
            level_top_elevation = (
                level_elevations.get(top_level_ref) if top_level_ref else None
            )
        member_mark = (
            str(item["member_mark"]) if item.get("member_mark") else None
        )
        shared = {
            "building_ref": str(item["building_ref"]),
            "identity_key": identity_key,
            "identity_basis": str(item["placement_basis"]),
            "candidate_group_ref": candidate_id,
            "member_mark": member_mark,
            "grid_location": item.get("grid_location"),
            "placement": item.get("placement"),
            "coordinate_frame_ref": item.get("coordinate_frame_ref"),
            "sheet_ref": item.get("sheet_ref"),
            "view_ref": item.get("view_ref"),
            "source_entity_refs": item["source_entity_refs"],
            "property_states": item["property_states"],
            "parameter_requirements": item["parameter_requirements"],
            "missing_parameters": item["missing_parameters"],
            "confidence": item["confidence"],
            "completeness": item["completeness"],
            "observation_refs": _strings([item.get("observation_ref")]),
            "assertion_refs": item["assertion_refs"],
            "evidence_refs": item["evidence_refs"],
            "conflict_refs": item["conflict_refs"],
        }
        if element_class == "beam":
            instance = BeamInstance(
                beam_instance_id=instance_ref,
                beam_type_ref=type_ref,
                axis=item.get("axis"),
                completeness_status=_frame_instance_completeness(item),
                **shared,
            )
            objects.append(instance.to_record())
            segment = _beam_design_segment(
                item,
                instance_ref=instance_ref,
                type_ref=type_ref,
                top_level_ref=top_level_ref,
                level_top_elevation=level_top_elevation,
                storey_top=plan_z,
            )
            objects.append(segment.to_record())
            relations.append(
                _relation(
                    instance_ref,
                    segment.beam_design_segment_id,
                    "has_design_segment",
                    item,
                )
            )
        else:
            top_elevation_m = level_top_elevation
            top_basis = None
            if (
                plan_z is not None
                and plan_z.z_top is not None
                and top_elevation_m is not None
            ):
                top_basis = plan_z.z_status
                item["evidence_refs"] = _strings(
                    list(item.get("evidence_refs") or ())
                    + list(plan_z.evidence_refs)
                )
                shared["evidence_refs"] = item["evidence_refs"]
            elif top_elevation_m is not None:
                top_basis = (
                    "level_scope_elevation_with_sheet_default_note"
                    if item.get("top_default_note")
                    else "level_scope_elevation"
                )
            instance = SlabInstance(
                slab_instance_id=instance_ref,
                slab_type_ref=type_ref,
                boundary=item.get("boundary"),
                top_level_ref=top_level_ref,
                top_elevation_m=top_elevation_m,
                top_elevation_basis=top_basis,
                completeness_status=(
                    "partial"
                    if top_elevation_m is None
                    else _frame_instance_completeness(item)
                ),
                **shared,
            )
            objects.append(instance.to_record())
        bindings.append(
            FoundationObjectBinding(
                binding_id="frame-object-binding:" + _digest(candidate_id),
                element_class=element_class,
                candidate_group_ref=candidate_id,
                observation_ref=item.get("observation_ref"),
                type_ref=type_ref,
                instance_ref=instance_ref,
                status="materialized_provisional_with_missing_parameter_state",
                identity_basis=str(item["placement_basis"]),
                assertion_refs=item["assertion_refs"],
                conflict_refs=item["conflict_refs"],
            )
        )
        relations.extend(
            [
                _relation(instance_ref, type_ref, f"uses_{element_class}_type", item),
                _relation(instance_ref, candidate_id, "resolved_from_candidate", item),
                _relation(
                    instance_ref,
                    str(item["building_ref"]),
                    "belongs_to_building",
                    item,
                ),
            ]
        )
        if item.get("observation_ref"):
            relations.append(
                _relation(
                    instance_ref, str(item["observation_ref"]), "observed_by", item
                )
            )
        if item.get("sheet_ref"):
            relations.append(
                _relation(
                    instance_ref, str(item["sheet_ref"]), "documented_on_sheet", item
                )
            )
        if item.get("view_ref"):
            relations.append(
                _relation(
                    instance_ref, str(item["view_ref"]), "observed_in_view", item
                )
            )
        grid_location = item.get("grid_location")
        if isinstance(grid_location, Mapping):
            if grid_location.get("intersection_ref"):
                relations.append(
                    _relation(
                        instance_ref,
                        str(grid_location["intersection_ref"]),
                        "located_at_grid_intersection_with_offset",
                        item,
                    )
                )
            for axis_ref in grid_location.get("axis_refs") or []:
                relations.append(
                    _relation(instance_ref, str(axis_ref), "located_by_grid_axis", item)
                )
    return objects, bindings, relations, len(resolved)


OPENING_SYMBOL_KINDS = frozenset({"quarter_swing", "window_sash"})
ARCHITECTURE_CANDIDATE_KINDS = frozenset(
    {
        "wall_leaf",
        "door",
        "window",
        "quarter_swing",
        "window_sash",
        "index_bubble",
        "area_note",
        "schedule_row",
    }
)
MARK_SIZE_DIALECT_MIN_SUPPORT = 2

_OPENING_SCOPE_ALIASES = {
    "building_ref": ("building_ref", "building_id"),
    "sheet_ref": ("sheet_ref", "sheet_id", "source_sheet_ref"),
    "view_ref": ("view_ref", "view_id", "source_view_ref"),
    "coordinate_frame_ref": (
        "coordinate_frame_ref",
        "frame_ref",
    ),
}


def _prepare_architecture_candidates(
    candidates: Sequence[Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any]], dict[str, int]]:
    """同一 candidate ID 只允许同一 payload 的重复证据。"""

    anonymous: list[Mapping[str, Any]] = []
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for candidate in candidates:
        kind = str(
            candidate.get("candidate_kind") or candidate.get("kind") or ""
        ).lower()
        if kind not in ARCHITECTURE_CANDIDATE_KINDS:
            continue
        candidate_id = str(
            candidate.get("candidate_group_id") or candidate.get("candidate_id") or ""
        ).strip()
        if candidate_id:
            grouped[candidate_id].append(candidate)
        else:
            anonymous.append(candidate)

    accepted = list(anonymous)
    conflicts = 0
    collapsed = 0
    for candidate_id in sorted(grouped):
        items = grouped[candidate_id]
        payloads = {_canonical(item) for item in items}
        if len(payloads) != 1:
            conflicts += 1
            continue
        accepted.append(items[0])
        collapsed += len(items) - 1
    accepted.sort(
        key=lambda item: (
            str(item.get("candidate_kind") or item.get("kind") or "").lower(),
            str(item.get("candidate_group_id") or item.get("candidate_id") or ""),
            _canonical(item),
        )
    )
    return accepted, {
        "candidate_id_conflicts": conflicts,
        "candidate_duplicates_collapsed": collapsed,
    }


def _opening_candidate_with_observation_scope(
    candidate: Mapping[str, Any],
    observation: Mapping[str, Any],
) -> dict[str, Any] | None:
    """在几何归一化之前收敛候选与 observation 的物理作用域。"""

    result = dict(candidate)
    identity = (
        candidate.get("identity")
        if isinstance(candidate.get("identity"), Mapping)
        else {}
    )
    geometry = (
        identity.get("opening_geometry")
        if isinstance(identity.get("opening_geometry"), Mapping)
        else {}
    )
    document_context = (
        observation.get("document_context")
        if isinstance(observation.get("document_context"), Mapping)
        else {}
    )
    candidate_sources = (candidate, identity, geometry)
    observation_sources = (observation, document_context)
    for canonical, aliases in _OPENING_SCOPE_ALIASES.items():
        values = {
            text
            for source in (*candidate_sources, *observation_sources)
            for alias in aliases
            if (text := str(source.get(alias) or "").strip())
        }
        if len(values) > 1:
            return None
        if values:
            result[canonical] = next(iter(values))

    level_scopes: dict[str, Mapping[str, Any]] = {}
    for source in (*candidate_sources, *observation_sources):
        raw_scope = source.get("level_scope")
        if isinstance(raw_scope, Mapping):
            canonical_scope = _opening_storey_scope(raw_scope)
            if canonical_scope:
                level_scopes[_canonical(canonical_scope)] = dict(raw_scope)
        direct_scope = _opening_storey_scope(source)
        if direct_scope:
            level_scopes[_canonical(direct_scope)] = direct_scope
    if len(level_scopes) > 1:
        return None
    if level_scopes:
        result["level_scope"] = dict(next(iter(level_scopes.values())))
    return result


def _build_architecture_objects(
    *,
    candidates: Sequence[Mapping[str, Any]],
    observations_by_id: Mapping[str, Mapping[str, Any]],
    assertions_by_subject: Mapping[str, Sequence[Mapping[str, Any]]],
    assertions_by_id: Mapping[str, Mapping[str, Any]],
    resolution_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
    property_selection_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
    property_selections_are_authoritative: bool,
    conflict_refs_by_subject: Mapping[str, tuple[str, ...]],
    placements_by_view: Mapping[str, Mapping[str, Any]],
    spatial_objects: Sequence[Mapping[str, Any]] = (),
    level_elevations: Mapping[str, float] | None = None,
    storey_height_schedule: Mapping[str, Any] | None = None,
) -> tuple[
    list[dict[str, Any]],
    list[FoundationObjectBinding],
    list[BuildingRelation],
    dict[str, Any],
]:
    """墙、物理洞口与门窗填充物升格。无号符号不会变成门窗。"""

    storey_height_schedule = storey_height_schedule or {}
    candidates, candidate_input_stats = _prepare_architecture_candidates(candidates)
    default_building = _spatial_building_ref(spatial_objects)
    architecture_levels = {
        str(item.get("spatial_object_id") or item.get("level_id")): item
        for item in spatial_objects
        if item.get("object_type") == "Level"
        and (item.get("spatial_object_id") or item.get("level_id"))
    }
    schedule_by_scope_mark = _schedule_size_catalog(
        candidates,
        observations_by_id=observations_by_id,
        default_building=default_building,
    )
    mark_size_families = _validated_mark_size_families(schedule_by_scope_mark)
    schedule_marks_used: set[tuple[str, str]] = set()
    stats = {
        "candidates_consumed": 0,
        "wall_runs": 0,
        "door_instances": 0,
        "window_instances": 0,
        "door_skipped_no_mark": 0,
        "window_skipped_no_mark": 0,
        "wall_skipped_no_thickness": 0,
        "wall_candidates_rejected": 0,
        "wall_candidates_ambiguous": 0,
        "wall_candidates_unresolved": 0,
        "opening_symbols_not_promoted": 0,
        "unhosted_opening_symbols_not_promoted": 0,
        "opening_instances": 0,
        "unclassified_opening_instances": 0,
        "opening_geometry_rejected": 0,
        "opening_hosts_resolved": 0,
        "opening_hosts_ambiguous": 0,
        "opening_hosts_missing": 0,
        "space_cells_derived": 0,
        "space_cells_rejected_sliver": 0,
        "spaces_promoted": 0,
        "space_scopes_unresolved": 0,
        "opening_space_connections": 0,
        "index_bubble_not_promoted": 0,
        "area_note_not_promoted": 0,
        "schedule_row_not_promoted": 0,
        "schedule_rows_used_as_type_evidence": 0,
        "schedule_fields_adopted": 0,
        "schedule_fields_conflicted": 0,
        "mark_size_dialect_families": sum(
            len(families) for families in mark_size_families.values()
        ),
        "doors_unhosted": 0,
        "windows_unhosted": 0,
        "openings_unhosted_missing_wall_leaf": 0,
        "candidate_id_conflicts": candidate_input_stats["candidate_id_conflicts"],
        "candidate_duplicates_collapsed": candidate_input_stats[
            "candidate_duplicates_collapsed"
        ],
        "opening_scope_conflicts": 0,
        "opening_identity_conflicts": 0,
        "opening_fill_width_conflicts": 0,
        "fill_candidates_without_resolved_opening": 0,
    }
    walls: list[dict[str, Any]] = []
    openings: list[dict[str, Any]] = []
    resolved_opening_marks: dict[str, str] = {}
    opening_geometry_candidates: list[dict[str, Any]] = []
    opening_scope_conflict_ids: set[str] = set()
    for candidate in candidates:
        candidate_kind = str(
            candidate.get("candidate_kind") or candidate.get("kind") or ""
        ).lower()
        if candidate_kind not in {"door", "window", *OPENING_SYMBOL_KINDS}:
            continue
        candidate_id = str(
            candidate.get("candidate_group_id") or candidate.get("candidate_id") or ""
        )
        observation_ref = str(candidate.get("observation_ref") or "")
        observation = observations_by_id.get(observation_ref, {})
        scoped_candidate = _opening_candidate_with_observation_scope(
            candidate,
            observation,
        )
        if scoped_candidate is None:
            stats["opening_scope_conflicts"] += 1
            if candidate_id:
                opening_scope_conflict_ids.add(candidate_id)
            continue
        view_ref = str(scoped_candidate.get("view_ref") or "")
        placement_record = placements_by_view.get(view_ref) or {}
        source_frame = str(scoped_candidate.get("coordinate_frame_ref") or "")
        target_frame = str(placement_record.get("target_frame_ref") or "")
        transform = (
            placement_record.get("transform")
            if placement_record and (not source_frame or source_frame != target_frame)
            else None
        )
        opening_geometry_candidates.append(
            normalise_opening_candidate(scoped_candidate, transform=transform)
        )

    for candidate in candidates:
        kind = str(candidate.get("candidate_kind") or candidate.get("kind") or "").lower()
        if kind in OPENING_SYMBOL_KINDS:
            stats["opening_symbols_not_promoted"] += 1
            continue
        if kind == "index_bubble":
            stats["index_bubble_not_promoted"] += 1
            continue
        if kind == "area_note":
            stats["area_note_not_promoted"] += 1
            continue
        if kind == "schedule_row":
            stats["schedule_row_not_promoted"] += 1
            continue
        if kind not in {"wall_leaf", "door", "window"}:
            continue
        candidate_id = str(
            candidate.get("candidate_group_id") or candidate.get("candidate_id") or ""
        )
        if not candidate_id:
            continue
        if candidate_id in opening_scope_conflict_ids:
            continue
        observation_ref = str(candidate.get("observation_ref") or "")
        observation = observations_by_id.get(observation_ref, {})
        properties = {
            predicate: _resolved_property(
                candidate_id,
                predicate,
                assertions_by_subject,
                assertions_by_id,
                resolution_by_key,
                property_selection_by_key,
                property_selections_are_authoritative,
            )
            for predicate in ("member_mark", "plan_center", "level_scope")
        }
        member_mark = properties["member_mark"][0]
        if member_mark is None:
            raw_mark = candidate.get("mark") or (candidate.get("identity") or {}).get("mark")
            if raw_mark:
                member_mark = str(raw_mark)
            elif not property_selections_are_authoritative:
                mark_values = {
                    str(mark["value"])
                    for mark in candidate.get("member_mark_candidates") or []
                    if isinstance(mark, Mapping) and mark.get("value")
                }
                if len(mark_values) == 1:
                    member_mark = mark_values.pop()
        if kind in {"door", "window"} and not member_mark:
            stats[f"{kind}_skipped_no_mark"] += 1
            continue
        identity = candidate.get("identity") if isinstance(candidate.get("identity"), Mapping) else {}
        wall_resolution = (
            identity.get("wall_resolution")
            if isinstance(identity.get("wall_resolution"), Mapping)
            else candidate.get("wall_resolution")
            if isinstance(candidate.get("wall_resolution"), Mapping)
            else {}
        )
        if kind == "wall_leaf":
            wall_status = str(wall_resolution.get("status") or "")
            if wall_status == "rejected":
                stats["wall_candidates_rejected"] += 1
                continue
            if wall_status == "ambiguous":
                stats["wall_candidates_ambiguous"] += 1
                continue
            if wall_status != "selected":
                stats["wall_candidates_unresolved"] += 1
                continue
        thickness_mm = _wall_thickness_mm(candidate, identity)
        if kind == "wall_leaf" and thickness_mm is None:
            stats["wall_skipped_no_thickness"] += 1
            continue
        center = properties["plan_center"][0]
        if not _point(center) and _candidate_geometry_fallback_ok(
            properties["plan_center"][1],
            property_selections_are_authoritative,
        ):
            center = (
                candidate.get("center_building")
                or candidate.get("center_local")
                or candidate.get("center")
                or identity.get("center")
            )
        view_ref = str(
            candidate.get("view_ref")
            or (observation.get("document_context") or {}).get("view_ref")
            or ""
        )
        placement, coordinate_frame_ref, placement_basis = _building_placement(
            center,
            candidate,
            view_ref,
            placements_by_view,
        )
        building_ref = str(
            candidate.get("building_ref")
            or observation.get("building_ref")
            or default_building
        )
        level_scope = properties["level_scope"][0]
        if not isinstance(level_scope, Mapping) and _candidate_geometry_fallback_ok(
            properties["level_scope"][1], property_selections_are_authoritative
        ):
            level_scope = candidate.get("level_scope")
        if not isinstance(level_scope, Mapping) and _candidate_geometry_fallback_ok(
            properties["level_scope"][1], property_selections_are_authoritative
        ):
            level_scope = observation.get("level_scope")
        if not isinstance(level_scope, Mapping):
            level_scope = {}
        storey_height_m, height_basis, height_evidence = _architecture_storey_height(
            level_scope,
            storey_height_schedule,
            spatial_objects,
        )
        bottom_level_ref, top_level_ref = _scope_levels(level_scope)
        (
            bottom_elevation_m,
            bottom_elevation_basis,
            bottom_elevation_evidence,
        ) = _architecture_level_elevation(
            bottom_level_ref,
            level_scope,
            architecture_levels,
        )
        (
            top_elevation_m,
            top_elevation_basis,
            top_elevation_evidence,
        ) = _architecture_level_elevation(
            top_level_ref,
            level_scope,
            architecture_levels,
        )
        if bottom_level_ref and bottom_level_ref == top_level_ref:
            top_elevation_m = None
            top_elevation_basis = None
            top_elevation_evidence = ()
        if (
            top_elevation_m is None
            and bottom_elevation_m is not None
            and storey_height_m is not None
        ):
            top_elevation_m = round(bottom_elevation_m + storey_height_m, 6)
            height_basis = (
                f"{height_basis}+bottom_level_elevation" if height_basis else None
            )
        elevation_bases = _strings(
            [bottom_elevation_basis, top_elevation_basis]
        )
        if elevation_bases:
            height_basis = "+".join(_strings([height_basis, *elevation_bases]))
        subject_assertions = assertions_by_subject.get(candidate_id, ())
        evidence_refs = _strings(
            [
                *(ref for item in subject_assertions for ref in item.get("evidence_refs") or []),
                *(candidate.get("evidence_refs") or []),
                *(identity.get("evidence_refs") or []),
                identity.get("source_record_id"),
                *height_evidence,
                *bottom_elevation_evidence,
                *top_elevation_evidence,
            ]
        )
        item = {
            "candidate": candidate,
            "candidate_id": candidate_id,
            "element_class": "wall" if kind == "wall_leaf" else kind,
            "observation_ref": observation_ref or None,
            "building_ref": building_ref,
            "sheet_ref": str(candidate.get("sheet_ref") or "") or None,
            "view_ref": view_ref or None,
            "member_mark": str(member_mark) if member_mark else None,
            "thickness_mm": thickness_mm,
            "measured_thickness_mm": _wall_measured_thickness_mm(candidate, identity),
            "thickness_basis": (
                str(wall_resolution.get("basis"))
                if wall_resolution.get("basis")
                else "wall_leaf_parallel_pair"
            ),
            "axis": _wall_axis_from_identity(
                identity,
                candidate,
                transform=(
                    (placements_by_view.get(view_ref) or {}).get("transform")
                    if placement_basis == "view_to_building_transform"
                    else None
                ),
            ),
            "placement": placement,
            "coordinate_frame_ref": coordinate_frame_ref,
            "placement_basis": placement_basis,
            "level_scope": dict(level_scope),
            "storey_height_m": storey_height_m,
            "bottom_elevation_m": bottom_elevation_m,
            "top_elevation_m": top_elevation_m,
            "vertical_basis": height_basis,
            "property_states": {key: value[1] for key, value in properties.items()},
            "source_entity_refs": _architecture_source_refs(candidate),
            "assertion_refs": _strings(item.get("assertion_id") for item in subject_assertions),
            "evidence_refs": evidence_refs,
            "conflict_refs": tuple(conflict_refs_by_subject.get(candidate_id, ())),
        }
        if kind == "wall_leaf":
            walls.append(item)
        else:
            mark_key = _opening_mark_key(item["member_mark"])
            schedule_key = (building_ref, mark_key)
            schedule = schedule_by_scope_mark.get(schedule_key, {})
            size = _resolved_opening_size(
                item["member_mark"],
                schedule,
                mark_size_families.get(building_ref, frozenset()),
            )
            explicit_fields = tuple(schedule.get("explicit_fields") or ())
            conflicted_fields = tuple(schedule.get("conflicted_fields") or ())
            size_conflict = _size_conflict_with_mark_digits(
                item["member_mark"], schedule
            )
            if (explicit_fields or conflicted_fields) and schedule.get("evidence_refs"):
                item["evidence_refs"] = _strings(
                    [*item["evidence_refs"], *schedule["evidence_refs"]]
                )
                schedule_marks_used.add(schedule_key)
                stats["schedule_fields_adopted"] += sum(
                    1
                    for field in explicit_fields
                    if size is not None and size.get(field) is not None
                )
                stats["schedule_fields_conflicted"] += len(conflicted_fields)
            item["width_mm"] = None if size is None else size.get("width_mm")
            item["height_mm"] = None if size is None else size.get("height_mm")
            item["size_basis"] = None if size is None else size.get("basis")
            item["size_conflict_with_mark_digits"] = size_conflict
            item["schedule_properties"] = (
                {
                    "basis": "explicit_schedule_row_properties",
                    "row_count": schedule.get("row_count"),
                    "quantity": schedule.get("quantity"),
                    "quantity_status": schedule.get("quantity_status"),
                    "material": schedule.get("material"),
                    "material_status": schedule.get("material_status"),
                    "fire_rating": schedule.get("fire_rating"),
                    "fire_rating_status": schedule.get("fire_rating_status"),
                    "conflicted_fields": list(conflicted_fields),
                    "size_conflict_with_mark_digits": size_conflict,
                    "evidence_refs": list(schedule.get("evidence_refs") or ()),
                }
                if explicit_fields or conflicted_fields
                else None
            )
            openings.append(item)
            resolved_opening_marks[candidate_id] = str(item["member_mark"])

    for geometry_candidate in opening_geometry_candidates:
        geometry_candidate["mark"] = resolved_opening_marks.get(
            str(geometry_candidate.get("candidate_ref") or "")
        )
    opening_clusters = cluster_opening_geometries(opening_geometry_candidates)
    stats["opening_geometry_rejected"] = sum(
        1 for item in opening_clusters if item.get("geometry_status") != "resolved"
    )
    opening_clusters = [
        item for item in opening_clusters if item.get("geometry_status") == "resolved"
    ]
    axis_units_by_candidate = {
        str(item["candidate_id"]): (
            str(item["axis"].get("unit") or "") or None,
            str(item["axis"].get("unit_basis") or "") or None,
        )
        for item in walls
        if isinstance(item.get("axis"), Mapping)
    }
    unresolved_axis_walls = [item for item in walls if not isinstance(item.get("axis"), Mapping)]
    walls = [
        *group_logical_walls(
            [item for item in walls if isinstance(item.get("axis"), Mapping)],
            opening_clusters,
        ),
        *unresolved_axis_walls,
    ]
    walls = _restore_logical_wall_axis_units(walls, axis_units_by_candidate)
    walls = _consolidate_project_wall_thicknesses(walls)
    marked_openings_by_candidate = {
        str(item["candidate_id"]): item for item in openings
    }
    clusters_by_identity: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for cluster in opening_clusters:
        candidate_marked_items = [
            marked_openings_by_candidate[ref]
            for ref in cluster.get("candidate_refs") or ()
            if ref in marked_openings_by_candidate
        ]
        width_conflict_refs = {
            str(item.get("candidate_id") or "")
            for item in candidate_marked_items
            if _opening_fill_width_conflicts(item, cluster)
        }
        cluster["fill_width_conflict_candidate_refs"] = sorted(
            ref for ref in width_conflict_refs if ref
        )
        cluster["marked_items"] = [
            item
            for item in candidate_marked_items
            if str(item.get("candidate_id") or "") not in width_conflict_refs
        ]
        marked_items = list(cluster["marked_items"])
        representative = marked_items[0] if marked_items else None
        building_ref = str(
            (representative or {}).get("building_ref")
            or cluster.get("building_ref")
            or default_building
        )
        identity_key = _opening_instance_key(cluster, building_ref)
        cluster["resolved_building_ref"] = building_ref
        cluster["opening_identity_key"] = identity_key
        clusters_by_identity[identity_key].append(cluster)
    conflicted_identity_keys = {
        key for key, items in clusters_by_identity.items() if len(items) > 1
    }
    stats["opening_identity_conflicts"] = len(conflicted_identity_keys)
    conflicted_fill_candidates = {
        str(ref)
        for cluster in opening_clusters
        if cluster.get("mark_status") == "conflict"
        for ref in cluster.get("candidate_refs") or ()
        if ref in marked_openings_by_candidate
    }
    conflicted_identity_fill_candidates = {
        str(ref)
        for key in conflicted_identity_keys
        for cluster in clusters_by_identity[key]
        for ref in cluster.get("candidate_refs") or ()
        if ref in marked_openings_by_candidate
    }
    width_conflicted_fill_candidates = {
        str(ref)
        for cluster in opening_clusters
        for ref in cluster.get("fill_width_conflict_candidate_refs") or ()
    }
    resolved_fill_candidates = {
        str(ref)
        for key, clusters in clusters_by_identity.items()
        if key not in conflicted_identity_keys
        for cluster in clusters
        for ref in cluster.get("candidate_refs") or ()
        if ref in marked_openings_by_candidate
    }
    stats["opening_fill_width_conflicts"] = len(
        width_conflicted_fill_candidates
    )
    promotable_openings = [
        item
        for item in openings
        if (
            str(item.get("candidate_id") or "") in resolved_fill_candidates
            and str(item.get("candidate_id") or "")
            not in (
                conflicted_fill_candidates
                | conflicted_identity_fill_candidates
                | width_conflicted_fill_candidates
            )
        )
    ]
    stats["fill_candidates_without_resolved_opening"] = sum(
        str(item.get("candidate_id") or "") not in resolved_fill_candidates
        for item in openings
    )
    stats["opening_mark_conflicts"] = sum(
        cluster.get("mark_status") == "conflict" for cluster in opening_clusters
    )

    type_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in (*walls, *promotable_openings):
        type_groups[_architecture_type_key(item)].append(item)

    type_ref_by_candidate: dict[str, str] = {}
    type_objects: list[WallType | DoorType | WindowType] = []
    for key, items in sorted(type_groups.items()):
        element_class = str(items[0]["element_class"])
        prefix = {"wall": "wall-type:", "door": "door-type:", "window": "window-type:"}[
            element_class
        ]
        type_ref = prefix + _digest(key)
        for item in items:
            type_ref_by_candidate[item["candidate_id"]] = type_ref
        common = {
            "building_ref": str(items[0]["building_ref"]),
            "observation_refs": _strings(item.get("observation_ref") for item in items),
            "assertion_refs": _merge_refs(items, "assertion_refs"),
            "evidence_refs": _merge_refs(items, "evidence_refs"),
            "conflict_refs": _merge_refs(items, "conflict_refs"),
        }
        if element_class == "wall":
            thickness_values = {
                round(float(item["thickness_mm"]), 3)
                for item in items
                if item.get("thickness_mm") is not None
            }
            thickness_mm = thickness_values.pop() if len(thickness_values) == 1 else None
            missing = () if thickness_mm is not None else ("thickness_mm",)
            type_objects.append(
                WallType(
                    wall_type_id=type_ref,
                    thickness_mm=thickness_mm,
                    thickness_basis=(
                        str(items[0].get("thickness_basis") or "wall_leaf_parallel_pair")
                        if thickness_mm is not None
                        else None
                    ),
                    property_states=_merge_property_states(items, ("plan_center",)),
                    parameter_requirements={
                        "required": ["thickness_mm"],
                        "missing": list(missing),
                    },
                    missing_parameters=missing,
                    completeness_status="complete" if thickness_mm is not None else "unresolved_thickness",
                    semantic_family=(
                        str(items[0].get("wall_semantic_family"))
                        if items[0].get("wall_semantic_family")
                        else None
                    ),
                    source_nominal_thicknesses_mm=tuple(
                        sorted(
                            {
                                round(float(value), 3)
                                for item in items
                                if (
                                    value := _number(
                                        item.get("source_nominal_thickness_mm")
                                    )
                                )
                                is not None
                            }
                        )
                    ),
                    source_thickness_bases=tuple(
                        sorted(
                            {
                                str(value)
                                for item in items
                                if (value := item.get("source_thickness_basis"))
                            }
                        )
                    ),
                    **common,
                )
            )
        else:
            marks = _strings(item.get("member_mark") for item in items)
            width_values = {
                round(float(item["width_mm"]), 3)
                for item in items
                if item.get("width_mm") is not None
            }
            height_values = {
                round(float(item["height_mm"]), 3)
                for item in items
                if item.get("height_mm") is not None
            }
            width_mm = width_values.pop() if len(width_values) == 1 else None
            height_mm = height_values.pop() if len(height_values) == 1 else None
            size_bases = _strings(item.get("size_basis") for item in items)
            missing = _strings(
                name
                for name, value in (("width_mm", width_mm), ("height_mm", height_mm))
                if value is None
            )
            payload = {
                "member_marks": marks,
                "width_mm": width_mm,
                "height_mm": height_mm,
                "size_basis": size_bases[0] if len(size_bases) == 1 else None,
                "material": (
                    (items[0].get("schedule_properties") or {}).get("material")
                    if isinstance(items[0].get("schedule_properties"), Mapping)
                    and (items[0].get("schedule_properties") or {}).get(
                        "material_status"
                    )
                    == "resolved"
                    else None
                ),
                "fire_rating": (
                    (items[0].get("schedule_properties") or {}).get("fire_rating")
                    if isinstance(items[0].get("schedule_properties"), Mapping)
                    and (items[0].get("schedule_properties") or {}).get(
                        "fire_rating_status"
                    )
                    == "resolved"
                    else None
                ),
                "scheduled_quantity": (
                    (items[0].get("schedule_properties") or {}).get("quantity")
                    if isinstance(items[0].get("schedule_properties"), Mapping)
                    and (items[0].get("schedule_properties") or {}).get(
                        "quantity_status"
                    )
                    == "resolved"
                    else None
                ),
                "size_conflict_with_mark_digits": any(
                    item.get("size_conflict_with_mark_digits") for item in items
                ),
                "schedule_properties": items[0].get("schedule_properties"),
                "property_states": _merge_property_states(items, ("member_mark", "plan_center")),
                "parameter_requirements": {
                    "required": ["member_mark"],
                    "optional_from_schedule_or_validated_project_mark_dialect": [
                        "width_mm",
                        "height_mm",
                    ],
                    "missing": list(missing),
                },
                "missing_parameters": missing,
                "completeness_status": (
                    "complete" if width_mm is not None and height_mm is not None else "partial"
                ),
                **common,
            }
            if element_class == "door":
                type_objects.append(DoorType(door_type_id=type_ref, **payload))
            else:
                type_objects.append(WindowType(window_type_id=type_ref, **payload))

    objects: list[dict[str, Any]] = [item.to_record() for item in type_objects]
    bindings: list[FoundationObjectBinding] = []
    relations: list[BuildingRelation] = []
    wall_runs: list[dict[str, Any]] = []
    for item in walls:
        type_ref = type_ref_by_candidate[item["candidate_id"]]
        identity_key = _logical_wall_instance_key(item)
        run_ref = "wall-run:" + _digest(identity_key)
        candidate_ids = tuple(item.get("candidate_ids") or (item["candidate_id"],))
        placement = _wall_axis_placement(item.get("axis"), item.get("placement"))
        missing = _strings(
            name
            for name, value in (
                ("thickness_mm", item.get("thickness_mm")),
                ("axis", item.get("axis")),
                ("storey_height_m", item.get("storey_height_m")),
                ("bottom_elevation_m", item.get("bottom_elevation_m")),
            )
            if value is None
        )
        bottom_elevation_m = item.get("bottom_elevation_m")
        top_elevation_m = item.get("top_elevation_m")
        storey_height_m = item.get("storey_height_m")
        zero_height = (
            isinstance(bottom_elevation_m, (int, float))
            and isinstance(top_elevation_m, (int, float))
            and bottom_elevation_m == top_elevation_m
        ) or (
            isinstance(storey_height_m, (int, float)) and storey_height_m <= 0
        )
        run = WallRun(
            wall_run_id=run_ref,
            wall_type_ref=type_ref,
            building_ref=str(item["building_ref"]),
            identity_key=identity_key,
            identity_basis=str(item.get("logical_wall_basis") or item["placement_basis"]),
            candidate_group_ref=item["candidate_id"],
            axis=item.get("axis"),
            thickness_mm=item.get("thickness_mm"),
            measured_thickness_mm=item.get("measured_thickness_mm"),
            grid_location=None,
            placement=placement,
            coordinate_frame_ref=item.get("coordinate_frame_ref"),
            sheet_ref=item.get("sheet_ref"),
            view_ref=item.get("view_ref"),
            source_entity_refs=item["source_entity_refs"],
            property_states=item["property_states"],
            parameter_requirements={
                "required_for_true_3d": [
                    "thickness_mm",
                    "axis",
                    "storey_height_m",
                    "bottom_elevation_m",
                ],
                "missing": list(missing),
            },
            missing_parameters=missing,
            observation_refs=_strings([item.get("observation_ref")]),
            assertion_refs=item["assertion_refs"],
            evidence_refs=item["evidence_refs"],
            conflict_refs=item["conflict_refs"],
            completeness_status=(
                "unresolved_thickness"
                if item.get("thickness_mm") is None
                else "unresolved_placement" if not placement
                else "partial" if missing or zero_height
                else "complete"
            ),
            level_scope=item.get("level_scope"),
            storey_height_m=item.get("storey_height_m"),
            bottom_elevation_m=item.get("bottom_elevation_m"),
            top_elevation_m=item.get("top_elevation_m"),
            vertical_basis=item.get("vertical_basis"),
            thickness_basis=item.get("thickness_basis"),
            source_nominal_thickness_mm=item.get("source_nominal_thickness_mm"),
            source_thickness_basis=item.get("source_thickness_basis"),
        )
        objects.append(run.to_record())
        wall_runs.append(
            {**item, "run_ref": run_ref, "axis": item.get("axis"), "placement": placement}
        )
        stats["wall_runs"] += 1
        stats["candidates_consumed"] += len(candidate_ids)
        for candidate_id in candidate_ids:
            bindings.append(
                FoundationObjectBinding(
                    binding_id="architecture-object-binding:" + _digest(candidate_id),
                    element_class="wall",
                    candidate_group_ref=candidate_id,
                    observation_ref=item.get("observation_ref"),
                    type_ref=type_ref,
                    instance_ref=run_ref,
                    status="materialized_with_explicit_property_states",
                    identity_basis=str(
                        item.get("logical_wall_basis") or item["placement_basis"]
                    ),
                    assertion_refs=item["assertion_refs"],
                    conflict_refs=item["conflict_refs"],
                )
            )
            relations.append(
                _relation(run_ref, candidate_id, "resolved_from_candidate", item)
            )
        relations.extend(
            [
                _relation(run_ref, type_ref, "uses_wall_type", item),
                _relation(run_ref, str(item["building_ref"]), "belongs_to_building", item),
            ]
        )
        if item.get("observation_ref"):
            relations.append(
                _relation(run_ref, str(item["observation_ref"]), "observed_by", item)
            )

    opening_ref_by_candidate: dict[str, str] = {}
    opening_resolution_by_candidate: dict[str, Mapping[str, Any]] = {}
    opening_type_refs: dict[str, str] = {}
    wall_by_ref = {str(item["run_ref"]): item for item in wall_runs}
    for cluster in opening_clusters:
        opening_identity_key = str(cluster.get("opening_identity_key") or "")
        if opening_identity_key in conflicted_identity_keys:
            continue
        marked_items = list(cluster.get("marked_items") or ())
        representative = marked_items[0] if marked_items else None
        building_ref = str(cluster["resolved_building_ref"])
        opening_kind = str(cluster.get("kind_hint") or "unknown")
        width_mm = _number(cluster.get("width_mm"))
        height_values = {
            round(float(item["height_mm"]), 3)
            for item in marked_items
            if item.get("height_mm") is not None
        }
        height_mm = height_values.pop() if len(height_values) == 1 else None
        host_resolution = resolve_opening_host(cluster, wall_runs)
        host_ref = str(host_resolution.get("host_wall_ref") or "") or None
        if host_resolution["status"] == "resolved_unique":
            stats["opening_hosts_resolved"] += 1
        elif host_resolution["status"] == "unresolved_host_ambiguous":
            stats["opening_hosts_ambiguous"] += 1
        elif host_resolution["status"] == "unresolved_host_missing":
            stats["opening_hosts_missing"] += 1
        if not marked_items and host_resolution["status"] != "resolved_unique":
            stats["unhosted_opening_symbols_not_promoted"] += 1
            continue
        type_key = _canonical(
            {
                "building_ref": building_ref,
                "opening_kind": opening_kind,
                "width_mm": _rounded(width_mm),
                "height_mm": _rounded(height_mm),
            }
        )
        opening_type_ref = opening_type_refs.get(type_key)
        if opening_type_ref is None:
            opening_type_ref = "opening-type:" + _digest(type_key)
            opening_type_refs[type_key] = opening_type_ref
            type_missing = _strings(
                name
                for name, value in (
                    ("width_mm", width_mm),
                    ("height_mm", height_mm),
                )
                if value is None
            )
            opening_type = OpeningType(
                opening_type_id=opening_type_ref,
                building_ref=building_ref,
                opening_kind=opening_kind if opening_kind != "unknown" else None,
                width_mm=width_mm,
                height_mm=height_mm,
                property_states={
                    "opening_kind": PropertyState(
                        status="adopted" if opening_kind != "unknown" else "missing",
                        evidence_refs=_strings(cluster.get("evidence_refs") or ()),
                    ),
                    "width_mm": PropertyState(
                        status="adopted" if width_mm is not None else "missing",
                        evidence_refs=_strings(cluster.get("evidence_refs") or ()),
                    ),
                    "height_mm": PropertyState(
                        status="adopted" if height_mm is not None else "missing",
                        evidence_refs=_strings(
                            ref for item in marked_items for ref in item.get("evidence_refs") or ()
                        ),
                    ),
                },
                parameter_requirements={
                    "required_for_2d": ["width_mm"],
                    "required_for_true_3d": ["height_mm"],
                    "missing": list(type_missing),
                },
                missing_parameters=type_missing,
                observation_refs=_strings(
                    item.get("observation_ref") for item in marked_items
                ),
                assertion_refs=_strings(
                    ref for item in marked_items for ref in item.get("assertion_refs") or ()
                ),
                evidence_refs=_strings(cluster.get("evidence_refs") or ()),
                conflict_refs=_strings(
                    ref for item in marked_items for ref in item.get("conflict_refs") or ()
                ),
                completeness_status="complete" if not type_missing else "partial",
            )
            objects.append(opening_type.to_record())

        host_wall = wall_by_ref.get(host_ref or "", {})
        bottom_elevation_m = None
        top_elevation_m = None
        opening_vertical_basis = None
        if (
            opening_kind == "door_swing"
            and host_wall.get("bottom_elevation_m") is not None
        ):
            bottom_elevation_m = float(host_wall["bottom_elevation_m"])
            opening_vertical_basis = "door_opening_starts_at_host_storey_floor"
            if height_mm is not None:
                top_elevation_m = round(bottom_elevation_m + height_mm / 1000.0, 6)
        plan_geometry = {
            "kind": opening_kind,
            "start": cluster.get("start"),
            "end": cluster.get("end"),
            "hinge": cluster.get("hinge"),
            "swing_end": cluster.get("swing_end"),
            "width_mm": width_mm,
            "unit": "mm",
            "basis": cluster.get("geometry_basis"),
            "host_resolution": host_resolution,
        }
        opening_ref = "opening-instance:" + _digest(opening_identity_key)
        opening_missing = _strings(
            name
            for name, value in (
                ("plan_geometry", cluster.get("start") and cluster.get("end")),
                ("host_wall_ref", host_ref),
                ("width_mm", width_mm),
                ("height_mm", height_mm),
                ("bottom_elevation_m", bottom_elevation_m),
            )
            if value is None
        )
        placement = _opening_geometry_placement(cluster, representative)
        level_scope = (
            dict(representative.get("level_scope") or {}) if representative else None
        )
        opening_item = {
            "assertion_refs": _strings(
                ref for item in marked_items for ref in item.get("assertion_refs") or ()
            ),
            "evidence_refs": _strings(cluster.get("evidence_refs") or ()),
        }
        opening = OpeningInstance(
            opening_instance_id=opening_ref,
            opening_type_ref=opening_type_ref,
            building_ref=building_ref,
            identity_key=opening_identity_key,
            identity_basis=(
                "unique_wall_cut_interval"
                if host_ref
                else "opening_symbol_geometry_pending_host_resolution"
            ),
            candidate_group_ref=str((cluster.get("candidate_refs") or [""])[0]),
            host_wall_ref=host_ref,
            plan_geometry=plan_geometry,
            placement=placement,
            coordinate_frame_ref=(representative or {}).get("coordinate_frame_ref")
            or cluster.get("coordinate_frame_ref"),
            sheet_ref=(representative or {}).get("sheet_ref") or cluster.get("sheet_ref"),
            view_ref=(representative or {}).get("view_ref") or cluster.get("view_ref"),
            source_entity_refs=_strings(cluster.get("source_entity_refs") or ()),
            property_states={
                "host_wall_ref": PropertyState(
                    status=(
                        "adopted"
                        if host_ref
                        else "conflict"
                        if host_resolution["status"] == "unresolved_host_ambiguous"
                        else "missing"
                    ),
                    evidence_refs=_strings(
                        [
                            *(cluster.get("evidence_refs") or ()),
                            *(
                                ref
                                for candidate in host_resolution.get("candidates") or ()
                                for ref in candidate.get("evidence_refs") or ()
                            ),
                        ]
                    ),
                    alternatives=tuple(
                        candidate.get("wall_ref")
                        for candidate in host_resolution.get("candidates") or ()
                        if candidate.get("wall_ref")
                    ),
                ),
                "fill_classification": PropertyState(
                    status=(
                        "conflict"
                        if cluster.get("mark_status") == "conflict"
                        or cluster.get("fill_width_conflict_candidate_refs")
                        else "adopted"
                        if marked_items
                        else "missing"
                    ),
                    evidence_refs=_strings(cluster.get("evidence_refs") or ()),
                    alternatives=tuple(cluster.get("marks") or ()),
                ),
            },
            parameter_requirements={
                "required_for_2d": ["plan_geometry", "host_wall_ref", "width_mm"],
                "required_for_true_3d": ["height_mm", "bottom_elevation_m"],
                "missing": list(opening_missing),
            },
            missing_parameters=opening_missing,
            observation_refs=_strings(
                [
                    cluster.get("observation_ref"),
                    *(item.get("observation_ref") for item in marked_items),
                ]
            ),
            assertion_refs=opening_item["assertion_refs"],
            evidence_refs=opening_item["evidence_refs"],
            conflict_refs=_strings(
                ref for item in marked_items for ref in item.get("conflict_refs") or ()
            ),
            completeness_status=(
                "rejected_geometry"
                if cluster.get("geometry_status") != "resolved"
                else host_resolution["status"]
                if not host_ref
                else "complete" if not opening_missing else "partial"
            ),
            width_mm=width_mm,
            height_mm=height_mm,
            bottom_elevation_m=bottom_elevation_m,
            top_elevation_m=top_elevation_m,
            vertical_basis=opening_vertical_basis,
            level_scope=level_scope,
        )
        objects.append(opening.to_record())
        stats["opening_instances"] += 1
        if not marked_items:
            stats["unclassified_opening_instances"] += 1
        for candidate_ref in cluster.get("candidate_refs") or ():
            opening_ref_by_candidate[str(candidate_ref)] = opening_ref
            opening_resolution_by_candidate[str(candidate_ref)] = host_resolution
            bindings.append(
                FoundationObjectBinding(
                    binding_id="architecture-opening-binding:" + _digest(str(candidate_ref)),
                    element_class="opening",
                    candidate_group_ref=str(candidate_ref),
                    observation_ref=cluster.get("observation_ref"),
                    type_ref=opening_type_ref,
                    instance_ref=opening_ref,
                    status="materialized_with_host_resolution_state",
                    identity_basis=str(opening.identity_basis),
                    assertion_refs=opening_item["assertion_refs"],
                    conflict_refs=(),
                )
            )
        stats["candidates_consumed"] += sum(
            1
            for ref in cluster.get("candidate_refs") or ()
            if ref not in marked_openings_by_candidate
            or ref in conflicted_fill_candidates
            or ref in width_conflicted_fill_candidates
        )
        relations.extend(
            [
                _relation(opening_ref, opening_type_ref, "instance_of", opening_item),
                _relation(opening_ref, building_ref, "belongs_to_building", opening_item),
            ]
        )
        for candidate_ref in cluster.get("candidate_refs") or ():
            relations.append(
                _relation(opening_ref, str(candidate_ref), "resolved_from_candidate", opening_item)
            )
        if host_ref:
            relations.append(_relation(opening_ref, host_ref, "voids_wall", opening_item))

    fill_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in promotable_openings:
        candidate_id = str(item["candidate_id"])
        opening_ref = opening_ref_by_candidate.get(candidate_id)
        if not opening_ref:
            stats["fill_candidates_without_resolved_opening"] += 1
            continue
        fill_groups[opening_ref].append(item)

    for fill_key in sorted(fill_groups):
        fill_items = sorted(
            fill_groups[fill_key],
            key=lambda candidate: str(candidate.get("candidate_id") or ""),
        )
        item = fill_items[0]
        element_class = str(item["element_class"])
        candidate_ids = tuple(str(candidate["candidate_id"]) for candidate in fill_items)
        type_refs = {
            type_ref_by_candidate[candidate_id]
            for candidate_id in candidate_ids
            if candidate_id in type_ref_by_candidate
        }
        if len(type_refs) != 1:
            continue
        type_ref = next(iter(type_refs))
        opening_ref = opening_ref_by_candidate.get(str(item["candidate_id"]))
        identity_key = _architecture_instance_key(item, opening_ref=opening_ref)
        instance_ref = f"{element_class}-instance:" + _digest(identity_key)
        host_resolution = opening_resolution_by_candidate.get(
            str(item["candidate_id"]), {}
        )
        host_ref = str(host_resolution.get("host_wall_ref") or "") or None
        host_basis = str(host_resolution.get("basis") or "") or None
        if host_ref is None:
            stats[f"{element_class}s_unhosted"] += 1
            if not any(wall.get("axis") for wall in wall_runs if wall.get("view_ref") == item.get("view_ref")):
                stats["openings_unhosted_missing_wall_leaf"] += 1
        missing = _strings(
            name
            for name, value in (
                ("width_mm", item.get("width_mm")),
                ("height_mm", item.get("height_mm")),
                ("hosted_by", host_ref),
                ("opening_ref", opening_ref),
                ("storey_height_m", item.get("storey_height_m")),
            )
            if value is None
        )
        host_wall = wall_by_ref.get(host_ref or "", {})
        width_mm = _number(item.get("width_mm"))
        height_mm = _number(item.get("height_mm"))
        size_source = _opening_size_source(item.get("size_basis"))
        bottom_elevation_m, top_elevation_m, vertical_basis, sill_source = (
            _fill_instance_vertical_range(
                element_class,
                host_wall,
                height_mm,
            )
        )
        shared = {
            "building_ref": str(item["building_ref"]),
            "identity_key": identity_key,
            "identity_basis": str(item["placement_basis"]),
            "candidate_group_ref": item["candidate_id"],
            "member_mark": item.get("member_mark"),
            "hosted_by": host_ref,
            "host_basis": host_basis,
            "width_mm": width_mm,
            "height_mm": height_mm,
            "size_source": size_source,
            "bottom_elevation_m": bottom_elevation_m,
            "top_elevation_m": top_elevation_m,
            "vertical_basis": vertical_basis,
            "sill_source": sill_source,
            "grid_location": None,
            "placement": item.get("placement"),
            "coordinate_frame_ref": item.get("coordinate_frame_ref"),
            "sheet_ref": item.get("sheet_ref"),
            "view_ref": item.get("view_ref"),
            "source_entity_refs": _strings(
                ref
                for candidate in fill_items
                for ref in candidate.get("source_entity_refs") or ()
            ),
            "property_states": _merge_property_states(
                fill_items,
                ("member_mark", "plan_center", "level_scope"),
            ),
            "parameter_requirements": {
                "required": ["member_mark"],
                "optional_from_mark_or_schedule": ["width_mm", "height_mm"],
                "required_for_true_3d": ["opening_ref", "storey_height_m"],
                "missing": list(missing),
            },
            "missing_parameters": missing,
            "observation_refs": _strings(
                candidate.get("observation_ref") for candidate in fill_items
            ),
            "assertion_refs": _merge_refs(fill_items, "assertion_refs"),
            "evidence_refs": _merge_refs(fill_items, "evidence_refs"),
            "conflict_refs": _merge_refs(fill_items, "conflict_refs"),
            "completeness_status": (
                "unresolved_placement"
                if not item.get("placement")
                else "partial"
            ),
        }
        if element_class == "door":
            instance = DoorInstance(door_instance_id=instance_ref, door_type_ref=type_ref, **shared)
        else:
            instance = WindowInstance(
                window_instance_id=instance_ref, window_type_ref=type_ref, **shared
            )
        objects.append(instance.to_record())
        stats[f"{element_class}_instances"] += 1
        stats["candidates_consumed"] += len(fill_items)
        for candidate in fill_items:
            candidate_id = str(candidate["candidate_id"])
            bindings.append(
                FoundationObjectBinding(
                    binding_id="architecture-object-binding:" + _digest(candidate_id),
                    element_class=element_class,
                    candidate_group_ref=candidate_id,
                    observation_ref=candidate.get("observation_ref"),
                    type_ref=type_ref,
                    instance_ref=instance_ref,
                    status="materialized_with_explicit_property_states",
                    identity_basis=str(candidate["placement_basis"]),
                    assertion_refs=candidate["assertion_refs"],
                    conflict_refs=candidate["conflict_refs"],
                )
            )
            relations.append(
                _relation(instance_ref, candidate_id, "resolved_from_candidate", candidate)
            )
        relations.extend(
            [
                _relation(instance_ref, type_ref, f"uses_{element_class}_type", item),
                _relation(instance_ref, str(item["building_ref"]), "belongs_to_building", item),
            ]
        )
        if host_ref:
            relations.append(_relation(instance_ref, host_ref, "hosted_by", item))
        if opening_ref:
            relations.append(
                _relation(instance_ref, opening_ref, "fills_opening", item)
            )
        for observation_ref in _strings(
            candidate.get("observation_ref") for candidate in fill_items
        ):
            relations.append(
                _relation(instance_ref, observation_ref, "observed_by", item)
            )

    space_topology = derive_space_cells(
        [item for item in objects if item.get("object_type") == "WallRun"],
        [item for item in objects if item.get("object_type") == "OpeningInstance"],
    )
    stats["space_cells_derived"] = len(space_topology.cells)
    stats["space_cells_rejected_sliver"] = sum(
        (cell.get("space_scale_admission") or {}).get("status")
        == "rejected_sliver"
        for cell in space_topology.cells
    )
    stats["space_scopes_unresolved"] = sum(
        not bool(report.get("scope_complete"))
        for report in space_topology.scope_reports
    )
    space_ref_by_cell: dict[str, str] = {}
    for cell in space_topology.cells:
        if not cell.get("topology_admissible"):
            continue
        space_ref = "space:" + _digest(str(cell["identity_key"]))
        space_ref_by_cell[str(cell["space_cell_id"])] = space_ref
        evidence_refs = _strings(cell.get("evidence_refs") or ())
        storey_ref = str(cell.get("storey_ref") or "") or None
        space = Space(
            space_id=space_ref,
            building_ref=str(cell["building_ref"]),
            identity_key=str(cell["identity_key"]),
            identity_basis=str(cell["identity_basis"]),
            boundary_kind="wall_centerline_reference_boundary",
            boundary=tuple(dict(item) for item in cell.get("boundary") or ()),
            vertices=tuple(
                (float(point[0]), float(point[1]))
                for point in cell.get("vertices") or ()
            ),
            holes=tuple(
                tuple((float(point[0]), float(point[1])) for point in ring)
                for ring in cell.get("holes") or ()
            ),
            boundary_wall_refs=_strings(cell.get("boundary_wall_refs") or ()),
            boundary_opening_refs=_strings(
                cell.get("boundary_opening_refs") or ()
            ),
            reference_area_m2=float(cell["reference_area_m2"]),
            space_kind=None,
            storey_ref=storey_ref,
            level_scope=(
                dict(cell["level_scope"])
                if isinstance(cell.get("level_scope"), Mapping)
                else None
            ),
            coordinate_frame_ref=str(cell["coordinate_frame_ref"]),
            view_ref=str(cell["view_ref"]),
            bottom_elevation_m=_number(cell.get("bottom_elevation_m")),
            top_elevation_m=_number(cell.get("top_elevation_m")),
            property_states={
                "boundary": PropertyState(
                    status="adopted",
                    evidence_refs=evidence_refs,
                ),
                "reference_area_m2": PropertyState(
                    status="adopted",
                    evidence_refs=evidence_refs,
                ),
                "space_kind": PropertyState(
                    status="missing",
                    evidence_refs=(),
                ),
                "storey_ref": PropertyState(
                    status="adopted" if storey_ref else "missing",
                    evidence_refs=evidence_refs,
                ),
                "vertical_range": PropertyState(
                    status=(
                        "adopted"
                        if cell.get("bottom_elevation_m") is not None
                        and cell.get("top_elevation_m") is not None
                        else "missing"
                    ),
                    evidence_refs=evidence_refs,
                ),
            },
            missing_parameters=_strings(cell.get("missing_parameters") or ()),
            evidence_refs=evidence_refs,
            completeness_status=str(cell["completeness_status"]),
        )
        objects.append(space.to_record())
        stats["spaces_promoted"] += 1
        relations.append(
            _relation(space_ref, str(cell["building_ref"]), "belongs_to_building", cell)
        )
        if storey_ref:
            relations.append(
                _relation(space_ref, storey_ref, "belongs_to_storey", cell)
            )
        for wall_ref in space.boundary_wall_refs:
            relations.append(
                _relation(space_ref, wall_ref, "bounded_by_wall", cell)
            )
        for opening_ref in space.boundary_opening_refs:
            relations.append(
                _relation(space_ref, opening_ref, "has_boundary_opening", cell)
            )

    for opening_ref, cell_refs in space_topology.opening_incidence.items():
        space_refs = tuple(
            space_ref_by_cell[cell_ref]
            for cell_ref in cell_refs
            if cell_ref in space_ref_by_cell
        )
        if len(space_refs) != 2:
            continue
        opening_record = next(
            (
                item
                for item in objects
                if item.get("opening_instance_id") == opening_ref
            ),
            {},
        )
        for space_ref in space_refs:
            relations.append(
                _relation(opening_ref, space_ref, "opening_connects_space", opening_record)
            )
        stats["opening_space_connections"] += 1

    stats["schedule_rows_used_as_type_evidence"] = sum(
        int(schedule_by_scope_mark[key].get("row_count") or 0)
        for key in schedule_marks_used
    )
    _sort_model_outputs(objects, bindings, relations)
    return objects, bindings, relations, stats


def _sort_model_outputs(
    objects: list[dict[str, Any]],
    bindings: list[FoundationObjectBinding],
    relations: list[BuildingRelation],
) -> None:
    """正式 JSONL 序列只由稳定 ID 决定，不继承候选输入顺序。"""

    objects.sort(
        key=lambda item: (
            str(item.get("object_type") or ""),
            str(item.get("object_id") or ""),
            _canonical(item),
        )
    )
    bindings.sort(
        key=lambda item: (str(item.binding_id), _canonical(item.to_record()))
    )
    relations.sort(
        key=lambda item: (str(item.relation_id), _canonical(item.to_record()))
    )


def _spatial_building_ref(spatial_objects: Sequence[Mapping[str, Any]]) -> str:
    refs = {
        str(item["spatial_object_id"])
        for item in spatial_objects
        if item.get("object_type") == "Building" and item.get("spatial_object_id")
    }
    return next(iter(refs)) if len(refs) == 1 else "building:unresolved"


def _architecture_level_elevation(
    level_ref: str | None,
    level_scope: Mapping[str, Any],
    levels_by_ref: Mapping[str, Mapping[str, Any]],
) -> tuple[float | None, str | None, tuple[str, ...]]:
    """只消费可证明属于建筑语义或当前平面作用域的 Level 标高。"""

    if not level_ref:
        return None, None, ()
    level = levels_by_ref.get(str(level_ref))
    if not isinstance(level, Mapping):
        return None, None, ()
    elevation = level.get("elevation")
    if not isinstance(elevation, Mapping):
        return None, None, ()
    value = _number(elevation.get("value"))
    if value is None:
        return None, None, ()

    resolution = (
        level.get("elevation_resolution")
        if isinstance(level.get("elevation_resolution"), Mapping)
        else {}
    )
    semantics = str(
        resolution.get("elevation_semantics")
        or elevation.get("semantics")
        or ""
    ).lower()
    schedule_origin = str(resolution.get("schedule_origin") or "").lower()
    resolution_origin = str(resolution.get("origin") or "").lower()
    elevation_basis = str(level.get("elevation_basis") or "").lower()
    evidence_refs = _strings(
        [
            *(resolution.get("evidence_refs") or ()),
            *(level.get("evidence_refs") or ()),
        ]
    )

    components = [
        item
        for item in (resolution.get("elevation_components") or ())
        if isinstance(item, Mapping)
        and _number(item.get("elevation_m")) is not None
    ]
    if components:
        architectural = [
            item
            for item in components
            if str(item.get("elevation_semantics") or "").lower()
            == "architectural_finished_floor_elevation"
        ]
        structural = [
            item
            for item in components
            if "structural"
            in str(item.get("elevation_semantics") or "").lower()
        ]
        component_refs = _strings(
            ref
            for item in components
            for ref in (item.get("evidence_refs") or ())
        )
        architectural_values = {
            round(float(item["elevation_m"]), 6) for item in architectural
        }
        structural_values = {
            round(float(item["elevation_m"]), 6) for item in structural
        }
        if architectural:
            if (
                len(architectural_values) != 1
                or abs(next(iter(architectural_values)) - value) > 1e-6
            ):
                return (
                    None,
                    "rejected_architectural_level_elevation_conflict",
                    component_refs,
                )
            if structural_values and any(
                abs(item - value) > 1e-6 for item in structural_values
            ):
                return (
                    None,
                    "rejected_cross_discipline_level_elevation_conflict",
                    component_refs,
                )
            basis = "architectural_finished_floor_elevation"
            if structural_values:
                basis += "+cross_discipline_corroborated_same_value"
            return value, basis, component_refs
        if structural:
            return None, "rejected_structural_level_elevation", component_refs

    if "structural" in semantics:
        return None, "rejected_structural_level_elevation", evidence_refs
    if semantics == "corroborated_cross_semantics":
        return None, "rejected_unpartitioned_cross_semantics", evidence_refs
    if semantics.startswith("architectural_") or schedule_origin.startswith(
        "architectural_"
    ):
        return value, (
            semantics
            or schedule_origin
            or "architectural_level_elevation"
        ), evidence_refs

    explicitly_non_architectural = (
        schedule_origin
        in {
            "storey_table",
            "storey_table_embedment",
            "sheet_height_annotation",
        }
        or resolution_origin == "schedule_structured_value"
        or elevation_basis == "schedule_structured_value"
        or (
            resolution_origin == "storey_height_schedule"
            and not schedule_origin
        )
    )
    if explicitly_non_architectural:
        return None, "rejected_non_architectural_level_elevation", evidence_refs

    scope_evidence = set(_strings(level_scope.get("evidence_refs") or ()))
    shared_evidence = tuple(ref for ref in evidence_refs if ref in scope_evidence)
    return (
        None,
        (
            "rejected_untyped_level_elevation_with_scope_evidence"
            if shared_evidence
            else "rejected_unscoped_level_elevation"
        ),
        evidence_refs,
    )


def _architecture_storey_height(
    level_scope: Mapping[str, Any],
    schedule: Mapping[str, Any],
    spatial_objects: Sequence[Mapping[str, Any]],
) -> tuple[float | None, str | None, tuple[str, ...]]:
    """按严格楼层名匹配建筑层高；地下一层不得退化成一层。"""

    names: list[str] = []
    for value in (
        level_scope.get("source_expression"),
        *(level_scope.get("source_expressions") or ()),
    ):
        if value:
            names.append(str(value))
    level_refs = {
        str(value)
        for value in (
            level_scope.get("level_ref"),
            *(level_scope.get("level_refs") or ()),
        )
        if value
    }
    for item in spatial_objects:
        item_ref = str(item.get("spatial_object_id") or item.get("level_id") or "")
        if item_ref not in level_refs:
            continue
        names.append(str(item.get("name") or ""))
        names.extend(str(alias) for alias in item.get("aliases") or ())
    keys = {_architecture_storey_key(name) for name in names}
    keys.discard("")
    if not keys:
        return None, None, ()

    rows: list[tuple[str, float, tuple[str, ...], str]] = []
    structural_rows: list[tuple[str, float, tuple[str, ...], str]] = []
    note_refs = _strings((schedule.get("notes") or {}).get("evidence_refs") or ())
    sources = [
        (schedule.get("rows") or (), "architectural_storey_height_schedule"),
        ((schedule.get("notes") or {}).get("heights") or (), "architectural_general_note"),
    ]
    for source_rows, basis in sources:
        for row in source_rows:
            if not isinstance(row, Mapping):
                continue
            semantics = str(
                row.get("height_semantics") or row.get("semantic_kind") or ""
            ).lower()
            label = str(
                row.get("level_name")
                or row.get("label")
                or row.get("storey_name")
                or row.get("storey_label")
                or ""
            )
            value = _number(
                row.get("architectural_storey_height_m")
                if row.get("architectural_storey_height_m") is not None
                else row.get("height_m")
                if row.get("height_m") is not None
                else row.get("storey_height_m")
            )
            key = _architecture_storey_key(label)
            if not key or value is None or value <= 0:
                continue
            refs = _strings(row.get("evidence_refs") or note_refs)
            explicitly_architectural = (
                row.get("architectural_storey_height_m") is not None
                or semantics == "architectural_storey_height"
            )
            if explicitly_architectural:
                rows.append((key, value, refs, basis))
            elif "structural" in semantics:
                structural_rows.append((key, value, refs, basis))
    matches = [row for row in rows if row[0] in keys]
    structural_matches = [row for row in structural_rows if row[0] in keys]
    values = {round(row[1], 6) for row in matches}
    if len(values) != 1:
        if matches:
            return None, "architectural_storey_height_conflict", _strings(
                ref for row in [*matches, *structural_matches] for ref in row[2]
            )
        if structural_matches:
            return None, "rejected_structural_storey_height", _strings(
                ref for row in structural_matches for ref in row[2]
            )
        return None, None, ()
    value = values.pop()
    bases = _strings(row[3] for row in matches)
    structural_values = {round(row[1], 6) for row in structural_matches}
    basis = (
        bases[0]
        if len(bases) == 1
        else "corroborated_architectural_storey_height"
    )
    if structural_values:
        basis += (
            "+cross_discipline_corroborated_same_value"
            if structural_values == {round(value, 6)}
            else "+cross_discipline_storey_height_conflict"
        )
    return value, basis, _strings(
        ref for row in [*matches, *structural_matches] for ref in row[2]
    )


def _architecture_storey_key(value: Any) -> str:
    text = re.sub(r"\s+", "", str(value or "")).upper()
    if not text:
        return ""
    basement = "地下" in text or bool(re.search(r"(?:^|[^A-Z])B\d+", text))
    match = re.search(r"([一二三四五六七八九十\d]+)层", text)
    if match is None:
        match = re.search(r"B(\d+)", text)
    if match is None:
        return text
    number = match.group(1)
    return ("地下" if basement else "地上") + number + "层"


def _consolidate_project_wall_thicknesses(
    walls: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """将同建筑、同显式墙族的页内名义厚度收敛为工程名义厚度。

    候选在此前已经通过墙带 resolver 的 ``selected`` 门禁；这里只处理
    跨视图的小量测量漂移，不会把 rejected/ambiguous 候选重新升格。
    聚类使用 complete-link，因此相邻值均兼容也不会导致链式跨距离合并。
    """

    buckets: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in walls:
        nominal = _positive_wall_thickness(item.get("thickness_mm"))
        if nominal is None:
            continue
        family = _wall_semantic_family(item)
        buckets[
            _canonical(
                {
                    "building_ref": str(item.get("building_ref") or ""),
                    "semantic_family": family,
                }
            )
        ].append(item)

    replacements: dict[int, dict[str, Any]] = {}
    for bucket_key in sorted(buckets):
        for cluster in _complete_link_wall_thickness_clusters(buckets[bucket_key]):
            project_nominal = _weighted_wall_thickness_median(cluster)
            for item in cluster:
                updated = dict(item)
                updated["source_nominal_thickness_mm"] = _positive_wall_thickness(
                    item.get("thickness_mm")
                )
                updated["source_thickness_basis"] = (
                    str(item["thickness_basis"])
                    if item.get("thickness_basis")
                    else None
                )
                updated["thickness_mm"] = project_nominal
                updated["thickness_basis"] = PROJECT_WALL_THICKNESS_BASIS
                updated["wall_semantic_family"] = _wall_semantic_family(item)
                replacements[id(item)] = updated

    return [replacements.get(id(item), dict(item)) for item in walls]


def _complete_link_wall_thickness_clusters(
    walls: Sequence[Mapping[str, Any]],
) -> list[list[Mapping[str, Any]]]:
    ordered = sorted(
        [
            (nominal, item)
            for item in walls
            if (
                nominal := _positive_wall_thickness(item.get("thickness_mm"))
            )
            is not None
        ],
        key=lambda sample: (
            sample[0],
            str(sample[1].get("candidate_id") or ""),
            str(sample[1].get("view_ref") or ""),
        ),
    )
    clusters: list[list[Mapping[str, Any]]] = []
    current: list[Mapping[str, Any]] = []
    minimum = 0.0
    for nominal, item in ordered:
        if current and not _wall_thicknesses_compatible(minimum, nominal):
            clusters.append(current)
            current = []
        if not current:
            minimum = nominal
        current.append(item)
    if current:
        clusters.append(current)
    return clusters


def _wall_thicknesses_compatible(left: float, right: float) -> bool:
    difference = abs(left - right)
    tolerance = max(
        PROJECT_WALL_THICKNESS_ABSOLUTE_TOLERANCE_MM,
        PROJECT_WALL_THICKNESS_RELATIVE_TOLERANCE * max(abs(left), abs(right)),
    )
    return difference <= tolerance + 1e-9


def _weighted_wall_thickness_median(
    walls: Sequence[Mapping[str, Any]],
) -> float:
    weights_by_nominal: dict[float, list[float]] = defaultdict(list)
    for item in walls:
        nominal = _positive_wall_thickness(item.get("thickness_mm"))
        if nominal is not None:
            weights_by_nominal[nominal].append(_wall_thickness_sample_weight(item))
    samples = [
        (nominal, math.fsum(weights))
        for nominal, weights in sorted(weights_by_nominal.items())
    ]
    if not samples:
        raise ValueError("wall thickness cluster has no positive nominal thickness")
    total = math.fsum(weight for _, weight in samples)
    midpoint = total / 2.0
    cumulative = 0.0
    for index, (nominal, weight) in enumerate(samples):
        cumulative = math.fsum((cumulative, weight))
        if cumulative > midpoint and not math.isclose(cumulative, midpoint):
            return round(nominal, 3)
        if math.isclose(cumulative, midpoint):
            next_nominal = samples[index + 1][0] if index + 1 < len(samples) else nominal
            return round((nominal + next_nominal) / 2.0, 3)
    return round(samples[-1][0], 3)


def _wall_thickness_sample_weight(item: Mapping[str, Any]) -> float:
    axis = item.get("axis") if isinstance(item.get("axis"), Mapping) else {}
    length = _number(axis.get("length"))
    if length is None or not math.isfinite(length) or length <= 0.0:
        start, end = axis.get("start"), axis.get("end")
        if _point(start) and _point(end):
            length = _segment_length(start, end)
    return (
        float(length)
        if length is not None and math.isfinite(length) and length > 0.0
        else 1.0
    )


def _positive_wall_thickness(value: Any) -> float | None:
    number = _number(value)
    if number is None or not math.isfinite(number) or number <= 0.0:
        return None
    return float(number)


def _wall_semantic_family(item: Mapping[str, Any]) -> str | None:
    candidate = (
        item.get("candidate") if isinstance(item.get("candidate"), Mapping) else {}
    )
    identity = (
        candidate.get("identity")
        if isinstance(candidate.get("identity"), Mapping)
        else {}
    )
    for source in (item, candidate, identity):
        for field in WALL_SEMANTIC_FAMILY_FIELDS:
            value = source.get(field)
            if value is None:
                continue
            if isinstance(value, str):
                normalized = re.sub(r"\s+", " ", value).strip().casefold()
                if normalized:
                    return normalized
            elif isinstance(value, (Mapping, Sequence)) and not isinstance(
                value, (str, bytes)
            ):
                return _canonical(value)
    return None


def _logical_wall_instance_key(item: Mapping[str, Any]) -> str:
    axis = item.get("axis") if isinstance(item.get("axis"), Mapping) else {}
    return _canonical(
        {
            "element_class": "wall",
            "building_ref": item.get("building_ref"),
            "view_ref": item.get("view_ref"),
            "axis_start": _rounded(axis.get("start")),
            "axis_end": _rounded(axis.get("end")),
            "thickness_mm": item.get("thickness_mm"),
            "candidate_refs": sorted(
                item.get("candidate_ids") or (item.get("candidate_id"),)
            ),
        }
    )


def _restore_logical_wall_axis_units(
    walls: Sequence[Mapping[str, Any]],
    units_by_candidate: Mapping[str, tuple[str | None, str | None]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in walls:
        updated = dict(item)
        axis = item.get("axis")
        if not isinstance(axis, Mapping):
            result.append(updated)
            continue
        candidate_ids = _strings(
            item.get("candidate_ids") or (item.get("candidate_id"),)
        )
        contracts = [
            units_by_candidate.get(candidate_id, (None, None))
            for candidate_id in candidate_ids
        ]
        units = {unit for unit, _basis in contracts if unit}
        resolved_unit = (
            next(iter(units))
            if contracts
            and all(unit for unit, _basis in contracts)
            and len(units) == 1
            else None
        )
        unit_bases = _strings(
            basis for unit, basis in contracts if unit == resolved_unit and basis
        )
        updated["axis"] = {
            **dict(axis),
            "unit": resolved_unit,
            "unit_basis": "+".join(unit_bases) if resolved_unit and unit_bases else None,
        }
        result.append(updated)
    return result


def _wall_axis_placement(axis: Any, placement: Any) -> Any:
    if not isinstance(axis, Mapping):
        return placement
    start, end = axis.get("start"), axis.get("end")
    if not _point(start) or not _point(end):
        return placement
    record = dict(placement) if isinstance(placement, Mapping) else {}
    # 平面中心只有 x/y 事实。不能把补齐用的 z=0 当成建筑完成面标高；
    # 真正的竖向范围由 WallRun.bottom/top_elevation_m 单独携带。
    record["origin"] = [
        (float(start[0]) + float(end[0])) / 2.0,
        (float(start[1]) + float(end[1])) / 2.0,
    ]
    record["rotation_radians"] = math.atan2(
        float(end[1]) - float(start[1]), float(end[0]) - float(start[0])
    )
    record.setdefault("unit_scale_to_meters", 0.001)
    return record


def _opening_geometry_placement(
    cluster: Mapping[str, Any], representative: Mapping[str, Any] | None
) -> Mapping[str, Any] | None:
    center = cluster.get("center")
    if not _point(center):
        return None
    start, end = cluster.get("start"), cluster.get("end")
    rotation = 0.0
    if _point(start) and _point(end):
        rotation = math.atan2(
            float(end[1]) - float(start[1]), float(end[0]) - float(start[0])
        )
    candidate = (representative or {}).get("candidate") or {}
    return {
        "origin": _point3(center),
        "rotation_radians": rotation,
        "unit_scale_to_meters": _candidate_unit_scale(candidate) or 0.001,
    }


def _architecture_source_refs(candidate: Mapping[str, Any]) -> tuple[str, ...]:
    identity = candidate.get("identity") if isinstance(candidate.get("identity"), Mapping) else {}
    return _strings(
        [
            *(_candidate_source_refs(candidate)),
            *(identity.get("evidence_refs") or []),
            identity.get("source_record_id"),
            identity.get("occurrence_id"),
        ]
    )


def _wall_thickness_mm(candidate: Mapping[str, Any], identity: Mapping[str, Any]) -> float | None:
    for source in (identity, candidate):
        resolution = source.get("wall_resolution") if isinstance(source, Mapping) else None
        if not isinstance(resolution, Mapping):
            continue
        value = _number(resolution.get("nominal"))
        if value is not None and value > 0:
            return float(round(value, 3))
    for source in (identity, candidate):
        value = _number(source.get("thickness") if isinstance(source, Mapping) else None)
        if value is not None and value > 0:
            return float(round(value))
    return None


def _wall_measured_thickness_mm(
    candidate: Mapping[str, Any], identity: Mapping[str, Any]
) -> float | None:
    for source in (identity, candidate):
        resolution = source.get("wall_resolution") if isinstance(source, Mapping) else None
        if isinstance(resolution, Mapping):
            value = _number(resolution.get("measured"))
            if value is not None and value > 0:
                return float(round(value, 3))
    for source in (identity, candidate):
        value = _number(source.get("thickness") if isinstance(source, Mapping) else None)
        if value is not None and value > 0:
            return float(round(value, 3))
    return None


def _wall_axis_from_identity(
    identity: Mapping[str, Any],
    candidate: Mapping[str, Any],
    transform: Mapping[str, Any] | None = None,
) -> Mapping[str, Any] | None:
    """只写候选/身份里已有的叶线。块内 LINE 不能当建筑坐标叶线。"""

    for source in (identity, candidate):
        if not isinstance(source, Mapping):
            continue
        for key in ("centerline", "axis", "leaf"):
            value = source.get(key)
            parsed = _axis_pair(value)
            if parsed is not None:
                return _axis_record(
                    parsed[0],
                    parsed[1],
                    candidate,
                    source,
                    transform,
                )
        parsed = _axis_pair((source.get("start"), source.get("end")))
        if parsed is not None:
            return _axis_record(
                parsed[0],
                parsed[1],
                candidate,
                source,
                transform,
            )
    return None


def _axis_record(
    start: Sequence[float],
    end: Sequence[float],
    candidate: Mapping[str, Any],
    source: Mapping[str, Any],
    transform: Mapping[str, Any] | None,
) -> Mapping[str, Any]:
    if transform is not None:
        moved_start = _apply_transform(start, transform)
        moved_end = _apply_transform(end, transform)
        if moved_start is not None and moved_end is not None:
            start, end = moved_start, moved_end
    unit, unit_basis = _wall_axis_unit(candidate, source)
    return {
        "start": list(start),
        "end": list(end),
        "length": _segment_length(start, end),
        "unit": unit,
        "unit_basis": unit_basis,
        "basis": "candidate_wall_leaf_centerline",
    }


def _wall_axis_unit(
    candidate: Mapping[str, Any], source: Mapping[str, Any]
) -> tuple[str | None, str | None]:
    explicit = str(
        candidate.get("length_unit") or source.get("length_unit") or ""
    ).strip()
    if explicit:
        return explicit, "candidate_explicit_length_unit"
    kind = str(
        candidate.get("candidate_kind")
        or candidate.get("kind")
        or source.get("kind")
        or ""
    ).lower()
    if kind != "wall_leaf":
        return None, None
    resolution = source.get("wall_resolution")
    if not isinstance(resolution, Mapping):
        resolution = candidate.get("wall_resolution")
    if not isinstance(resolution, Mapping):
        identity = candidate.get("identity")
        resolution = (
            identity.get("wall_resolution")
            if isinstance(identity, Mapping)
            and isinstance(identity.get("wall_resolution"), Mapping)
            else {}
        )
    measured = _number(resolution.get("measured"))
    nominal = _number(resolution.get("nominal"))
    if resolution.get("status") == "selected" and any(
        value is not None and math.isfinite(value) and value > 0.0
        for value in (measured, nominal)
    ):
        return "mm", "wall_leaf_measured_thickness_mm_contract"
    return None, None


def _axis_pair(value: Any) -> tuple[list[float], list[float]] | None:
    if isinstance(value, Mapping):
        start, end = value.get("start"), value.get("end")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) == 2:
        start, end = value[0], value[1]
    else:
        return None
    if not _point(start) or not _point(end):
        return None
    start3, end3 = _point3(start), _point3(end)
    if start3[:2] == end3[:2]:
        return None
    return start3, end3


def _segment_length(start: Sequence[float], end: Sequence[float]) -> float:
    return (
        (float(end[0]) - float(start[0])) ** 2 + (float(end[1]) - float(start[1])) ** 2
    ) ** 0.5


def _opening_size_from_mark(mark: Any) -> dict[str, Any] | None:
    """解码“末四位=分米制宽高”的候选方言。

    返回值不是工程事实；只有同项目同编号族被多条显式门窗表
    尺寸一致验证后，L6 才能使用这个候选解码。
    """

    text = str(mark or "").strip().upper().replace(" ", "")
    match = match_type_mark(text)
    if match is None:
        return None
    body = match.group("body")
    if len(body) != 4:
        return None
    width_mm = int(body[:2]) * 100
    height_mm = int(body[2:]) * 100
    if width_mm <= 0 or height_mm <= 0:
        return None
    return {
        "width_mm": float(width_mm),
        "height_mm": float(height_mm),
        "basis": "type_mark_width_height_digits",
    }


def _opening_mark_key(mark: Any) -> str:
    return str(mark or "").strip().upper().replace(" ", "")


def _schedule_size_catalog(
    candidates: Sequence[Mapping[str, Any]],
    *,
    observations_by_id: Mapping[str, Mapping[str, Any]],
    default_building: str,
) -> dict[tuple[str, str], dict[str, Any]]:
    rows: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for candidate in candidates:
        kind = str(candidate.get("candidate_kind") or "").lower()
        if kind != "schedule_row":
            continue
        identity = (
            candidate.get("identity")
            if isinstance(candidate.get("identity"), Mapping)
            else {}
        )
        mark = _opening_mark_key(
            candidate.get("mark") or identity.get("mark")
        )
        if not mark:
            continue
        building_ref = _candidate_building_scope(
            candidate,
            identity,
            observations_by_id,
            default_building,
        )
        if building_ref == "building:unresolved":
            continue
        evidence = _strings(
            [
                *(candidate.get("evidence_refs") or []),
                *(identity.get("evidence_refs") or []),
                identity.get("source_record_id"),
            ]
        )
        rows[(building_ref, mark)].append(
            {
                "width_mm": _positive_schedule_number(
                    identity.get("width_mm")
                    if identity.get("width_mm") is not None
                    else candidate.get("width_mm")
                ),
                "height_mm": _positive_schedule_number(
                    identity.get("height_mm")
                    if identity.get("height_mm") is not None
                    else candidate.get("height_mm")
                ),
                "quantity": _positive_schedule_number(
                    identity.get("quantity")
                    if identity.get("quantity") is not None
                    else candidate.get("quantity")
                ),
                "material": _schedule_text_value(
                    identity.get("material")
                    if identity.get("material") is not None
                    else candidate.get("material")
                ),
                "fire_rating": _schedule_text_value(
                    identity.get("fire_rating")
                    if identity.get("fire_rating") is not None
                    else candidate.get("fire_rating")
                ),
                "evidence_refs": evidence,
            }
        )

    catalog: dict[tuple[str, str], dict[str, Any]] = {}
    for scope_mark, mark_rows in rows.items():
        entry: dict[str, Any] = {
            "row_count": len(mark_rows),
            "evidence_refs": _strings(
                ref for row in mark_rows for ref in row.get("evidence_refs") or ()
            ),
        }
        explicit_fields: list[str] = []
        conflicted_fields: list[str] = []
        for field in ("width_mm", "height_mm", "quantity", "material", "fire_rating"):
            values = [row[field] for row in mark_rows if row.get(field) is not None]
            value, status = _resolve_schedule_values(values)
            entry[field] = value
            entry[f"{field}_status"] = status
            if status == "resolved":
                explicit_fields.append(field)
            elif status == "conflict":
                conflicted_fields.append(field)
        entry["explicit_fields"] = explicit_fields
        entry["conflicted_fields"] = conflicted_fields
        catalog[scope_mark] = entry
    return catalog


def _validated_mark_size_families(
    schedule_by_scope_mark: Mapping[tuple[str, str], Mapping[str, Any]],
) -> dict[str, frozenset[str]]:
    """仅用同建筑内的多条显式表尺寸验证编号族方言。"""

    matches: dict[tuple[str, str], set[str]] = defaultdict(set)
    conflicts: dict[tuple[str, str], set[str]] = defaultdict(set)
    buildings: set[str] = set()
    for (building_ref, mark), schedule in schedule_by_scope_mark.items():
        buildings.add(building_ref)
        if schedule.get("width_mm_status") != "resolved" or schedule.get(
            "height_mm_status"
        ) != "resolved":
            continue
        decoded = _opening_size_from_mark(mark)
        family = _opening_mark_family(mark)
        if decoded is None or family is None:
            continue
        agrees = _same_dimension(decoded.get("width_mm"), schedule.get("width_mm")) and _same_dimension(
            decoded.get("height_mm"), schedule.get("height_mm")
        )
        key = (building_ref, family)
        (matches if agrees else conflicts)[key].add(mark)
    return {
        building_ref: frozenset(
            family
            for scoped_building, family in matches
            if scoped_building == building_ref
            and len(matches[(scoped_building, family)])
            >= MARK_SIZE_DIALECT_MIN_SUPPORT
            and not conflicts.get((scoped_building, family))
        )
        for building_ref in sorted(buildings)
    }


def _candidate_building_scope(
    candidate: Mapping[str, Any],
    identity: Mapping[str, Any],
    observations_by_id: Mapping[str, Mapping[str, Any]],
    default_building: str,
) -> str:
    observation = observations_by_id.get(str(candidate.get("observation_ref") or ""), {})
    return str(
        candidate.get("building_ref")
        or identity.get("building_ref")
        or observation.get("building_ref")
        or default_building
    )


def _opening_size_source(size_basis: Any) -> str | None:
    text = str(size_basis or "").strip()
    if not text:
        return None
    if "schedule" in text:
        return "schedule"
    return text


def _fill_instance_vertical_range(
    element_class: str,
    host_wall: Mapping[str, Any],
    height_mm: float | None,
) -> tuple[float | None, float | None, str | None, str | None]:
    floor = _number(host_wall.get("bottom_elevation_m"))
    if floor is None or height_mm is None or height_mm <= 0:
        return None, None, None, None
    height_m = height_mm / 1000.0
    if element_class == "door":
        bottom = floor
        top = round(floor + height_m, 6)
        return bottom, top, "door_opening_starts_at_host_storey_floor", None
    if element_class == "window":
        sill_m = ASSUMED_WINDOW_SILL_MM / 1000.0
        bottom = round(floor + sill_m, 6)
        top = round(bottom + height_m, 6)
        return (
            bottom,
            top,
            "window_sill_assumed_900mm_above_host_storey_floor",
            ASSUMED_WINDOW_SILL_SOURCE,
        )
    return None, None, None, None


def _resolved_opening_size(
    mark: Any,
    schedule: Mapping[str, Any],
    validated_families: frozenset[str],
) -> dict[str, Any] | None:
    decoded = _opening_size_from_mark(mark)
    family = _opening_mark_family(mark)
    inferred = decoded if decoded is not None and family in validated_families else {}
    values: dict[str, float | None] = {}
    bases: list[str] = []
    for field in ("width_mm", "height_mm"):
        status = str(schedule.get(f"{field}_status") or "missing")
        if status == "resolved":
            values[field] = _number(schedule.get(field))
            bases.append(f"schedule_explicit_{field}")
        elif status == "conflict":
            values[field] = None
            bases.append(f"schedule_conflict_{field}")
        else:
            values[field] = _number(inferred.get(field))
            if values[field] is not None:
                bases.append(f"project_validated_mark_dialect_{field}")
    if values["width_mm"] is None and values["height_mm"] is None:
        return None
    return {
        **values,
        "basis": "+".join(bases) if bases else None,
    }


def _opening_fill_width_conflicts(
    item: Mapping[str, Any],
    cluster: Mapping[str, Any],
) -> bool:
    """只用权威表宽拦截数量级冲突，不从型号数字猜尺寸。"""

    if class_hint(item.get("member_mark") or cluster.get("mark")) == "combined":
        # 门连窗表宽是整樘，开启弧/单扇只覆盖其中一扇。
        return False
    if "schedule_explicit_width_mm" not in str(item.get("size_basis") or ""):
        return False
    explicit_width = _number(item.get("width_mm"))
    physical_width = _number(cluster.get("width_mm"))
    if (
        explicit_width is None
        or physical_width is None
        or explicit_width <= 0.0
        or physical_width <= 0.0
    ):
        return False
    ratio = max(explicit_width, physical_width) / min(
        explicit_width, physical_width
    )
    return ratio > OPENING_FILL_WIDTH_CONFLICT_RATIO


def _size_conflict_with_mark_digits(
    mark: Any,
    schedule: Mapping[str, Any],
) -> bool:
    """表上显式宽高与编号末四位分米制解码不一致时，仍保留表值并记账。"""

    decoded = _opening_size_from_mark(mark)
    if decoded is None:
        return False
    for field in ("width_mm", "height_mm"):
        if str(schedule.get(f"{field}_status") or "") != "resolved":
            continue
        if not _same_dimension(decoded.get(field), schedule.get(field)):
            return True
    return False


def _opening_mark_family(mark: Any) -> str | None:
    match = match_type_mark(_opening_mark_key(mark))
    return str(match.group("family")).upper() if match is not None else None


def _same_dimension(left: Any, right: Any) -> bool:
    first, second = _number(left), _number(right)
    if first is None or second is None:
        return False
    return abs(first - second) <= max(1.0, 0.001 * max(abs(first), abs(second)))


def _positive_schedule_number(value: Any) -> float | None:
    number = _number(value)
    if number is None or not math.isfinite(number) or number <= 0.0:
        return None
    rounded = round(number)
    return float(rounded) if abs(number - rounded) <= 0.01 else round(number, 3)


def _schedule_text_value(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _resolve_schedule_values(values: Sequence[Any]) -> tuple[Any, str]:
    if not values:
        return None, "missing"
    if all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in values):
        numbers = [float(value) for value in values]
        first = numbers[0]
        if all(_same_dimension(first, value) for value in numbers[1:]):
            return first, "resolved"
        return None, "conflict"
    strings = [str(value).strip() for value in values]
    return (strings[0], "resolved") if all(
        value == strings[0] for value in strings[1:]
    ) else (None, "conflict")


def _architecture_type_key(item: Mapping[str, Any]) -> str:
    element_class = item.get("element_class")
    if element_class == "wall":
        values = {
            "element_class": "wall",
            "building_ref": item.get("building_ref"),
            "semantic_family": item.get("wall_semantic_family"),
            "thickness_mm": item.get("thickness_mm"),
        }
    else:
        values = {
            "element_class": element_class,
            "building_ref": item.get("building_ref"),
            "member_mark": item.get("member_mark"),
            "width_mm": item.get("width_mm"),
            "height_mm": item.get("height_mm"),
        }
    return _canonical(values)


def _architecture_instance_key(
    item: Mapping[str, Any],
    *,
    opening_ref: str | None,
) -> str:
    location = (
        {"opening_ref": opening_ref}
        if opening_ref
        else {
            "candidate_group_ref": item.get("candidate_id"),
            "placement": _rounded((item.get("placement") or {}).get("origin"))
            if isinstance(item.get("placement"), Mapping)
            else None,
        }
    )
    return _canonical(
        {
            "element_class": item.get("element_class"),
            "building_ref": item.get("building_ref"),
            "member_mark": item.get("member_mark"),
            "location": location,
        }
    )


def _opening_instance_key(cluster: Mapping[str, Any], building_ref: str) -> str:
    segments: dict[str, dict[str, Any]] = {}
    for segment in cluster.get("cut_segments") or ():
        if not isinstance(segment, Mapping):
            continue
        start = _opening_identity_point(segment.get("start"))
        end = _opening_identity_point(segment.get("end"))
        if start is None or end is None or start == end:
            continue
        endpoints = sorted((start, end), key=_canonical)
        normalized = {
            "role": str(segment.get("role") or ""),
            "endpoints": endpoints,
        }
        segments[_canonical(normalized)] = normalized
    if not segments:
        start = _opening_identity_point(cluster.get("start"))
        end = _opening_identity_point(cluster.get("end"))
        if start is not None and end is not None and start != end:
            normalized = {
                "role": str(cluster.get("kind_hint") or ""),
                "endpoints": sorted((start, end), key=_canonical),
            }
            segments[_canonical(normalized)] = normalized
    return _canonical(
        {
            "building_ref": building_ref,
            "sheet_ref": str(cluster.get("sheet_ref") or "") or None,
            "view_ref": str(cluster.get("view_ref") or "") or None,
            "coordinate_frame_ref": str(
                cluster.get("coordinate_frame_ref") or ""
            )
            or None,
            "storey_scope": _opening_storey_scope(cluster.get("level_scope")),
            "opening_kind": str(cluster.get("kind_hint") or "unknown"),
            "cut_segments": [segments[key] for key in sorted(segments)],
        }
    )


def _opening_identity_point(value: Any) -> list[float] | None:
    if not _point(value):
        return None
    try:
        point = [round(float(value[0]), 6), round(float(value[1]), 6)]
    except (TypeError, ValueError):
        return None
    return point if all(math.isfinite(number) for number in point) else None


def _opening_storey_scope(value: Any) -> Mapping[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    result: dict[str, Any] = {}
    for key in (
        "storey_scope_ref",
        "level_ref",
        "level_refs",
        "bottom_level_ref",
        "top_level_ref",
        "start_level_ref",
        "end_level_ref",
    ):
        raw = value.get(key)
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            refs = _strings(raw)
            if refs:
                result[key] = list(refs)
        elif raw not in (None, ""):
            result[key] = str(raw)
    return result or None


def _beam_design_segment(
    item: Mapping[str, Any],
    *,
    instance_ref: str,
    type_ref: str,
    top_level_ref: str | None,
    level_top_elevation: float | None,
    storey_top: MemberZ | None = None,
) -> BeamDesignSegment:
    """梁竖向设计段：顶标高（显式标注优先）+ 梁高推底标高。"""

    top_note = item.get("top_note")
    top_elevation_m: float | None = None
    top_basis: str | None = None
    segment_evidence: list[str] = list(item["evidence_refs"])
    if isinstance(top_note, Mapping) and top_note.get("value_m") is not None:
        top_elevation_m = float(top_note["value_m"])
        top_basis = "explicit_top_elevation_note"
        for ref in top_note.get("evidence_refs") or []:
            if ref not in segment_evidence:
                segment_evidence.append(str(ref))
    elif storey_top is not None and storey_top.z_top is not None:
        top_elevation_m = float(storey_top.z_top)
        top_basis = storey_top.z_status
        for ref in storey_top.evidence_refs:
            if ref not in segment_evidence:
                segment_evidence.append(str(ref))
    elif level_top_elevation is not None:
        top_elevation_m = float(level_top_elevation)
        top_basis = "level_scope_elevation"

    profile = item.get("profile")
    section_depth_mm: float | None = None
    if isinstance(profile, Mapping):
        depth = profile.get("depth")
        if isinstance(depth, (int, float)) and float(depth) > 0:
            section_depth_mm = float(depth)
    bottom_elevation_m: float | None = None
    bottom_basis: str | None = None
    if top_elevation_m is not None and section_depth_mm is not None:
        bottom_elevation_m = round(top_elevation_m - section_depth_mm / 1000.0, 6)
        bottom_basis = "top_elevation_minus_section_depth"

    if top_elevation_m is None or bottom_elevation_m is None:
        completeness = "partial"
    elif top_elevation_m == bottom_elevation_m:
        completeness = "partial"
    elif not item.get("placement") or not item.get("profile"):
        completeness = "unresolved"
    else:
        completeness = "complete"
    states = {
        key: value
        for key, value in item["property_states"].items()
        if key in {"profile", "level_scope", "material"}
    }
    return BeamDesignSegment(
        beam_design_segment_id="beam-design-segment:"
        + _digest(instance_ref + "|" + type_ref),
        beam_instance_ref=instance_ref,
        beam_type_ref=type_ref,
        building_ref=str(item["building_ref"]),
        level_scope=dict(item["level_scope"]),
        top_level_ref=top_level_ref,
        top_elevation_m=top_elevation_m,
        top_elevation_basis=top_basis,
        bottom_elevation_m=bottom_elevation_m,
        bottom_elevation_basis=bottom_basis,
        section_depth_mm=section_depth_mm,
        property_states=states,
        observation_refs=_strings([item.get("observation_ref")]),
        assertion_refs=item["assertion_refs"],
        evidence_refs=_strings(segment_evidence),
        completeness_status=completeness,
    )


def _frame_type_key(item: Mapping[str, Any]) -> str:
    if item.get("element_class") == "beam":
        values: dict[str, Any] = {
            "element_class": "beam",
            "building_ref": item.get("building_ref"),
            "member_mark": item.get("member_mark"),
            "profile": _profile_identity(item.get("profile")),
            "reinforcement": item.get("reinforcement"),
        }
    else:
        thickness = item.get("thickness")
        values = {
            "element_class": "slab",
            "building_ref": item.get("building_ref"),
            "member_mark": item.get("member_mark"),
            "thickness_mm": (
                thickness.get("value_mm") if isinstance(thickness, Mapping) else None
            ),
        }
    return _canonical(values)


def _frame_instance_key(item: Mapping[str, Any]) -> str:
    if item.get("element_class") == "beam":
        axis = item.get("axis") or {}
        location: Any = {
            "orientation": axis.get("orientation"),
            "start": _rounded(axis.get("start")),
            "end": _rounded(axis.get("end")),
            "member_mark": item.get("member_mark"),
        }
    else:
        boundary = item.get("boundary") or {}
        location = {"bbox": _rounded(boundary.get("bbox"))}
    return _canonical(
        {
            "element_class": item.get("element_class"),
            "building_ref": item.get("building_ref"),
            "location": location,
            "candidate_group_ref": item.get("candidate_id"),
        }
    )


def _frame_instance_completeness(item: Mapping[str, Any]) -> str:
    states = item.get("property_states") or {}
    if any(
        isinstance(state, PropertyState) and state.status == "conflict"
        for state in states.values()
    ):
        return "conflict"
    if item.get("element_class") == "beam" and not item.get("profile"):
        return "unresolved_profile"
    if item.get("element_class") == "slab" and not (
        isinstance(item.get("thickness"), Mapping)
        and isinstance(item["thickness"].get("value_mm"), (int, float))
        and float(item["thickness"]["value_mm"]) > 0
    ):
        return "unresolved_thickness"
    if not item.get("placement"):
        return "unresolved_placement"
    if item.get("missing_parameters"):
        return "provisional_parameters_incomplete"
    return "complete"


def _candidate_geometry_fallback_ok(
    state: PropertyState | None,
    property_selections_are_authoritative: bool,
) -> bool:
    """L5 未裁决时，候选上的几何/截面仍可用；已否决或冲突则不用。"""

    if not property_selections_are_authoritative:
        return True
    status = str(getattr(state, "status", "") or "")
    return status in {"missing", "unresolved"}


def _resolved_property(
    subject_ref: str,
    predicate: str,
    assertions_by_subject: Mapping[str, Sequence[Mapping[str, Any]]],
    assertions_by_id: Mapping[str, Mapping[str, Any]],
    resolution_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
    property_selection_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
    property_selections_are_authoritative: bool,
) -> tuple[Any, PropertyState]:
    items = [
        item
        for item in assertions_by_subject.get(subject_ref, ())
        if item.get("predicate") == predicate
    ]
    property_key = (subject_ref, predicate)
    selection = property_selection_by_key.get(property_key)
    selection_assertion_refs = tuple(
        str(ref)
        for ref in ((selection or {}).get("candidate_assertion_refs") or ())
        if ref
    )
    assertion_refs = _strings(
        [
            *(item.get("assertion_id") for item in items),
            *selection_assertion_refs,
            (selection or {}).get("selected_assertion_ref"),
        ]
    )
    evidence_refs = tuple(
        sorted({str(ref) for item in items for ref in item.get("evidence_refs") or []})
    )
    values = _unique_values(item.get("value") for item in items)

    if property_selections_are_authoritative:
        if selection is None:
            return (
                None,
                PropertyState(
                    status="unresolved" if items else "missing",
                    assertion_refs=assertion_refs,
                    evidence_refs=evidence_refs,
                    alternatives=tuple(values),
                ),
            )
        selection_status = str(selection.get("selection_status") or "unresolved")
        if selection_status not in {"adopted_by_human", "adopted_automatic"}:
            return (
                None,
                PropertyState(
                    status=selection_status,
                    assertion_refs=assertion_refs,
                    evidence_refs=evidence_refs,
                    alternatives=tuple(values),
                ),
            )
        selected_ref = str(selection.get("selected_assertion_ref") or "")
        selected = assertions_by_id.get(selected_ref)
        if (
            selected is None
            or str(selected.get("subject_ref") or "") != subject_ref
            or str(selected.get("predicate") or "") != predicate
        ):
            return (
                None,
                PropertyState(
                    status="requires_human_reconfirmation",
                    assertion_refs=assertion_refs,
                    evidence_refs=evidence_refs,
                    alternatives=tuple(values),
                ),
            )
        selected_evidence_refs = _strings(
            [*evidence_refs, *(selected.get("evidence_refs") or ())]
        )
        return (
            selected.get("value"),
            PropertyState(
                status=selection_status,
                assertion_refs=assertion_refs,
                evidence_refs=selected_evidence_refs,
                alternatives=tuple(values),
            ),
        )

    if not items:
        return None, PropertyState(status="missing")
    resolution = resolution_by_key.get(property_key, {})
    selected_ref = resolution.get("selected_assertion_ref")
    if selected_ref and selected_ref in assertions_by_id:
        return (
            assertions_by_id[str(selected_ref)].get("value"),
            PropertyState(
                status="adopted",
                assertion_refs=assertion_refs,
                evidence_refs=evidence_refs,
                alternatives=tuple(values),
            ),
        )
    if len(values) == 1:
        return (
            values[0],
            PropertyState(
                status="adopted",
                assertion_refs=assertion_refs,
                evidence_refs=evidence_refs,
                alternatives=tuple(values),
            ),
        )
    return (
        None,
        PropertyState(
            status="conflict",
            assertion_refs=assertion_refs,
            evidence_refs=evidence_refs,
            alternatives=tuple(values),
        ),
    )


def _is_column_candidate(candidate: Mapping[str, Any]) -> bool:
    kind = str(candidate.get("candidate_kind") or candidate.get("kind") or "").lower()
    return "column" in kind or "柱" in kind


def _foundation_element_class(candidate: Mapping[str, Any]) -> str | None:
    kind = str(candidate.get("candidate_kind") or candidate.get("kind") or "").lower()
    if kind == "pile":
        return "pile"
    if kind in {"pile_cap", "pile_cap_foundation", "pile-cap", "pile-cap-foundation"}:
        return "pile_cap"
    return None


def _candidate_source_refs(candidate: Mapping[str, Any]) -> tuple[str, ...]:
    references: list[str] = [
        str(ref) for ref in candidate.get("evidence_refs") or [] if ref
    ]
    for item in candidate.get("geometry_refs") or []:
        if isinstance(item, Mapping):
            references.extend(
                str(item[key])
                for key in ("source_record_id", "occurrence_id", "cad_object_ref", "geometry_ref")
                if item.get(key)
            )
    return _strings(references)


def _foundation_type_key(item: Mapping[str, Any]) -> str:
    if item.get("element_class") == "pile":
        values = {
            "element_class": "pile",
            "building_ref": item.get("building_ref"),
            "pile_mark": item.get("pile_mark"),
            "pile_type_designation": item.get("pile_type_designation"),
            "profile": _profile_identity(item.get("profile")),
            "material": item.get("material"),
        }
    else:
        values = {
            "element_class": "pile_cap",
            "building_ref": item.get("building_ref"),
            "pile_cap_mark": item.get("pile_cap_mark"),
            "profile": _profile_identity(item.get("profile")),
            "material": item.get("material"),
            "vertical_thickness": item.get("vertical_thickness"),
        }
    return _canonical(values)


def _foundation_instance_key(item: Mapping[str, Any]) -> str:
    location = item.get("grid_location")
    if not location:
        location = item.get("placement") or {"candidate_group_ref": item.get("candidate_id")}
    return _canonical(
        {
            "element_class": item.get("element_class"),
            "building_ref": item.get("building_ref"),
            "location": _rounded(location),
            "candidate_group_ref": item.get("candidate_id"),
        }
    )


def _foundation_type_completeness(
    items: Sequence[Mapping[str, Any]],
    states: Mapping[str, PropertyState],
    missing_parameters: Sequence[str],
) -> str:
    if any(state.status == "conflict" for state in states.values()):
        return "conflict"
    if not _shared_profile(items):
        return "unresolved_profile"
    if missing_parameters:
        return "provisional_parameters_incomplete"
    if not _shared_value(items, "material"):
        return "partial"
    return "complete"


def _foundation_instance_completeness(item: Mapping[str, Any]) -> str:
    states = item.get("property_states") or {}
    if any(
        isinstance(state, PropertyState) and state.status == "conflict"
        for state in states.values()
    ):
        return "conflict"
    if not item.get("profile"):
        return "unresolved_profile"
    if not item.get("placement"):
        return "unresolved_placement"
    if item.get("missing_parameters"):
        return "provisional_parameters_incomplete"
    if not item.get("material"):
        return "partial"
    return "complete"


def _level_elevations(objects: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    result: dict[str, float] = {}
    for item in objects:
        if item.get("object_type") != "Level":
            continue
        elevation = item.get("elevation")
        if not isinstance(elevation, Mapping):
            continue
        value = _number(elevation.get("value"))
        if value is not None:
            result[str(item.get("spatial_object_id") or item.get("level_id"))] = value
    return result


def _view_placements(objects: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {
        str(item["view_ref"]): item
        for item in objects
        if item.get("object_type") == "ViewPlacement" and item.get("view_ref")
    }


def _building_placement(
    center: Any,
    candidate: Mapping[str, Any],
    view_ref: str,
    placements_by_view: Mapping[str, Mapping[str, Any]],
) -> tuple[Any, str | None, str]:
    direct = candidate.get("center_building") or candidate.get("center_global")
    if _point(direct):
        frame_ref = str(candidate.get("building_coordinate_frame_ref") or "") or None
        return {
            "origin": _point3(direct),
            "rotation_radians": 0.0,
            "unit_scale_to_meters": _candidate_unit_scale(candidate),
        }, frame_ref, "building_coordinate"
    if not _point(center):
        return None, None, "unresolved_no_plan_position"
    placement_record = placements_by_view.get(view_ref)
    candidate_frame = str(candidate.get("coordinate_frame_ref") or "")
    target_frame = str((placement_record or {}).get("target_frame_ref") or "")
    if candidate_frame and target_frame and candidate_frame == target_frame:
        return (
            {
                "origin": _point3(center),
                "rotation_radians": 0.0,
                "unit_scale_to_meters": _candidate_unit_scale(candidate),
            },
            target_frame,
            "candidate_building_local_coordinate",
        )
    if placement_record:
        transformed = _apply_transform(center, placement_record.get("transform"))
        if transformed is not None:
            return (
                {
                    "origin": transformed,
                    "rotation_radians": 0.0,
                    "unit_scale_to_meters": (
                        _unit_scale(
                            (placement_record.get("transform") or {}).get(
                                "length_unit"
                            )
                        )
                        or _candidate_unit_scale(candidate)
                    ),
                },
                str(placement_record.get("target_frame_ref") or "") or None,
                "view_to_building_transform",
            )
    frame_ref = str(candidate.get("coordinate_frame_ref") or "") or None
    return (
        {
            "origin": _point3(center),
            "rotation_radians": 0.0,
            "unit_scale_to_meters": _candidate_unit_scale(candidate),
        },
        frame_ref,
        "view_local_coordinate_unaligned",
    )


def _apply_transform(point: Sequence[Any], transform: Any) -> list[float] | None:
    if not isinstance(transform, Mapping):
        return None
    matrix = transform.get("matrix") or transform.get("matrix4x4") or transform.get("matrix_4x4")
    point3 = _point3(point)
    if isinstance(matrix, Sequence) and len(matrix) == 4 and all(
        isinstance(row, Sequence) and len(row) == 4 for row in matrix
    ):
        matrix = [value for row in matrix for value in row]
    if isinstance(matrix, Sequence) and len(matrix) == 16:
        x, y, z = point3
        return [
            float(matrix[0]) * x + float(matrix[1]) * y + float(matrix[2]) * z + float(matrix[3]),
            float(matrix[4]) * x + float(matrix[5]) * y + float(matrix[6]) * z + float(matrix[7]),
            float(matrix[8]) * x + float(matrix[9]) * y + float(matrix[10]) * z + float(matrix[11]),
        ]
    scale = _number(transform.get("scale")) or 1.0
    rotation = _number(transform.get("rotation_radians"))
    if rotation is None:
        rotation_degrees = _number(transform.get("rotation_degrees")) or 0.0
        import math

        rotation = math.radians(rotation_degrees)
    translation = transform.get("translation") or transform.get("origin") or [0.0, 0.0, 0.0]
    if not _point(translation):
        return None
    import math

    x = (_number(point[0]) or 0.0) * scale
    y = (_number(point[1]) or 0.0) * scale
    z = (_number(point[2]) or 0.0) * scale if len(point) > 2 else 0.0
    cos_value = math.cos(rotation)
    sin_value = math.sin(rotation)
    return [
        x * cos_value - y * sin_value + float(translation[0]),
        x * sin_value + y * cos_value + float(translation[1]),
        z + (float(translation[2]) if len(translation) > 2 else 0.0),
    ]


def _point3(value: Sequence[Any]) -> list[float]:
    numbers = [_number(item) or 0.0 for item in list(value[:3])]
    while len(numbers) < 3:
        numbers.append(0.0)
    return numbers


def _unit_scale(value: Any) -> float | None:
    unit = str(value or "").strip().lower()
    return {
        "m": 1.0,
        "meter": 1.0,
        "metre": 1.0,
        "mm": 0.001,
        "millimeter": 0.001,
        "millimetre": 0.001,
        "cm": 0.01,
        "centimeter": 0.01,
        "centimetre": 0.01,
    }.get(unit)


def _candidate_unit_scale(candidate: Mapping[str, Any]) -> float | None:
    scale = _unit_scale(candidate.get("length_unit"))
    if scale is not None:
        return scale
    axis = candidate.get("beam_axis_candidate")
    if isinstance(axis, Mapping):
        scale = _unit_scale(axis.get("unit"))
        if scale is not None:
            return scale
        if axis.get("basis") == DOUBLE_LINE_AXIS_BASIS and axis.get("length") is not None:
            return 0.001
    center = candidate.get("center_building") or candidate.get("center_local") or candidate.get("center")
    if _point(center):
        magnitude = max(abs(_number(center[0]) or 0.0), abs(_number(center[1]) or 0.0))
        if magnitude > 100.0:
            return 0.001
    return None


def _normalise_beam_axis(candidate: Mapping[str, Any]) -> Any:
    axis = candidate.get("beam_axis_candidate")
    if not isinstance(axis, Mapping):
        return axis
    axis = dict(axis)
    if not axis.get("unit") and axis.get("length") is not None:
        axis["unit"] = candidate.get("length_unit") or "mm"
    return axis


def is_oversized_pile_cap_profile(profile: Any) -> bool:
    """图框级闭合框（约 10m）不是承台。"""

    if not isinstance(profile, Mapping):
        return False
    width = _number(profile.get("width"))
    depth = _number(profile.get("depth"))
    if width is None or depth is None:
        return False
    unit = str(profile.get("unit") or "mm").strip().lower()
    max_dim = max(width, depth)
    if unit in {"m", "meter", "metre"}:
        return max_dim > PILE_CAP_MAX_PLAN_MM * 0.001
    return max_dim > PILE_CAP_MAX_PLAN_MM


def _bound_material(
    existing: Any,
    element_class: str,
    catalog: Mapping[str, Mapping[str, Any]] | None,
) -> Any:
    if existing:
        return existing
    if not catalog:
        return existing
    return catalog.get(element_class)


def element_classes_from_member_text(text: str) -> set[str]:
    """只认表里写明的构件类别；砌体圈梁/构造柱/过梁不绑到框架柱梁。"""

    compact = re.sub(r"\s+", "", str(text or ""))
    if not compact or "砌体" in compact:
        return set()
    stripped = compact
    for noise in ("构造柱", "圈梁", "过梁", "垫层", "楼梯", "剪力墙", "壁板"):
        stripped = stripped.replace(noise, "")
    classes: set[str] = set()
    if "承台" in stripped:
        classes.add("pile_cap")
    if "桩" in stripped:
        classes.add("pile")
    if any(token in stripped for token in ("基础筏", "筏板", "顶板", "楼板")) or (
        "板" in stripped
    ):
        classes.add("slab")
    if "梁" in stripped:
        classes.add("beam")
    if "柱" in stripped:
        classes.add("column")
    return classes


def _concrete_grade(text: Any) -> str | None:
    match = CONCRETE_GRADE_RE.search(str(text or ""))
    if not match:
        return None
    return f"C{match.group(1)}"


def concrete_grade_bindings(
    knowledge_dir: str | Path | None,
) -> dict[str, dict[str, Any]]:
    """砼等级表/说明 → 构件类别到材料。同类多等级则不绑。"""

    by_class: dict[str, list[dict[str, Any]]] = defaultdict(list)
    structured = load_structured_tables(knowledge_dir)
    if structured:
        for table in structured.get("tables") or []:
            section = (table.get("sections") or {}).get("concrete_grade_table") or {}
            for row in section.get("rows") or []:
                if row.get("state") != "validated":
                    continue
                values = row.get("values") or {}
                grade = _concrete_grade(values.get("grade_text"))
                if grade is None:
                    continue
                for element_class in element_classes_from_member_text(
                    str(values.get("member_text") or "")
                ):
                    by_class[element_class].append(
                        {
                            "material": "concrete",
                            "strength_grade": grade,
                            "member_text": values.get("member_text"),
                            "location_text": values.get("location_text"),
                            "basis": "concrete_grade_table",
                            "evidence_refs": list(row.get("evidence_refs") or []),
                        }
                    )
    notes_path = (
        Path(knowledge_dir).expanduser() / NOTES_RULES_FILENAME
        if knowledge_dir is not None
        else None
    )
    if notes_path is not None and notes_path.is_file():
        try:
            payload = json.loads(notes_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        for item in payload.get("rules") or payload.get("items") or []:
            if not isinstance(item, Mapping):
                continue
            if str(item.get("state") or "") not in {"", "validated"}:
                continue
            text = " ".join(
                str(item.get(key) or "")
                for key in (
                    "subject",
                    "requirement",
                    "value_text",
                    "source_text",
                    "applicability",
                )
            )
            grade = _concrete_grade(item.get("value_text") or text)
            if grade is None:
                continue
            for element_class in element_classes_from_member_text(text):
                by_class[element_class].append(
                    {
                        "material": "concrete",
                        "strength_grade": grade,
                        "member_text": item.get("subject") or item.get("requirement"),
                        "location_text": item.get("scope_text")
                        or item.get("applicability"),
                        "basis": "notes_concrete_grade",
                        "evidence_refs": list(item.get("evidence_refs") or []),
                    }
                )
    result: dict[str, dict[str, Any]] = {}
    for element_class, items in by_class.items():
        grades = {item["strength_grade"] for item in items}
        if len(grades) != 1:
            continue
        result[element_class] = items[0]
    return result


def pile_schedule_catalog(
    knowledge_dir: str | Path | None,
) -> list[dict[str, Any]]:
    structured = load_structured_tables(knowledge_dir)
    if not structured:
        return []
    rows: list[dict[str, Any]] = []
    for table in structured.get("tables") or []:
        section = (table.get("sections") or {}).get("pile_schedule") or {}
        for row in section.get("rows") or []:
            if row.get("state") != "validated":
                continue
            values = row.get("values") or {}
            mark = str(values.get("pile_mark") or "").strip()
            if not mark:
                continue
            rows.append(
                {
                    "pile_mark": mark,
                    "pile_length_m": to_number(values.get("pile_length_m")),
                    "top_elevation_m": to_number(
                        values.get("top_elevation_relative_m")
                    ),
                    "type_designation": values.get("pile_type_text"),
                    "evidence_refs": list(row.get("evidence_refs") or []),
                    "table_id": table.get("table_id"),
                }
            )
    return rows


def _pile_schedule_for_marks(
    marks: Sequence[str],
    schedule: Sequence[Mapping[str, Any]],
) -> tuple[float | None, float | None, tuple[str, ...], tuple[str, ...]]:
    if not marks:
        return None, None, (), ()
    rows = [row for row in schedule if row.get("pile_mark") in set(marks)]
    if not rows:
        return None, None, (), ()
    lengths = {
        row["pile_length_m"]
        for row in rows
        if row.get("pile_length_m") is not None
    }
    tops = {
        row["top_elevation_m"]
        for row in rows
        if row.get("top_elevation_m") is not None
    }
    designations = _strings(row.get("type_designation") for row in rows)
    evidence = _strings(
        ref for row in rows for ref in row.get("evidence_refs") or []
    )
    return (
        next(iter(lengths)) if len(lengths) == 1 else None,
        next(iter(tops)) if len(tops) == 1 else None,
        designations,
        evidence,
    )


def _catalog_pile_types_from_schedule(
    schedule: Sequence[Mapping[str, Any]],
    existing_types: Sequence[PileType],
    spatial_objects: Sequence[Mapping[str, Any]],
    material_catalog: Mapping[str, Mapping[str, Any]] | None,
) -> list[PileType]:
    claimed = {
        mark
        for item in existing_types
        if isinstance(item, PileType)
        for mark in item.pile_marks
    }
    building_ref = None
    for item in existing_types:
        if isinstance(item, PileType):
            building_ref = item.building_ref
            break
    if not building_ref:
        for record in spatial_objects:
            if record.get("object_type") == "Building":
                building_ref = record.get("spatial_object_id")
                break
            building_ref = building_ref or record.get("building_ref")
    if not building_ref:
        return []
    catalog: list[PileType] = []
    for row in schedule:
        mark = str(row.get("pile_mark") or "").strip()
        if not mark or mark in claimed:
            continue
        claimed.add(mark)
        designations = _strings([row.get("type_designation")])
        catalog.append(
            PileType(
                pile_type_id="pile-type:" + _digest(
                    _canonical(
                        {
                            "source": "pile_schedule_catalog",
                            "building_ref": building_ref,
                            "pile_mark": mark,
                        }
                    )
                ),
                building_ref=str(building_ref),
                pile_marks=(mark,),
                type_designations=designations,
                profile=None,
                material=_bound_material(None, "pile", material_catalog),
                property_states={},
                parameter_requirements={
                    "source": "pile_schedule",
                    "status": "catalog_only_no_plan_mark",
                },
                missing_parameters=(),
                observation_refs=(),
                assertion_refs=(),
                evidence_refs=_strings(row.get("evidence_refs") or ()),
                conflict_refs=(),
                completeness_status="catalog_from_schedule",
                pile_length_m=row.get("pile_length_m"),
                top_elevation_m=row.get("top_elevation_m"),
            )
        )
    return catalog


def _type_key(item: Mapping[str, Any]) -> str:
    return _canonical(
        {
            "building_ref": item.get("building_ref"),
            "member_mark": item.get("member_mark"),
            "profile": _profile_identity(item.get("profile")),
            "material": item.get("material"),
            "reinforcement": item.get("reinforcement"),
        }
    )


def _run_key(item: Mapping[str, Any]) -> str:
    grid_identity = _normalized_grid_identity(item.get("grid_location"))
    if grid_identity is not None:
        location = {"grid_location": grid_identity}
    else:
        location = {"candidate_group_ref": item.get("candidate_id")}
    return _canonical({"building_ref": item.get("building_ref"), **location})


def _run_identity_basis(item: Mapping[str, Any]) -> str:
    grid_location = item.get("grid_location")
    if isinstance(grid_location, Mapping) and grid_location.get("intersection_ref"):
        return "building_grid_intersection_and_normalized_offset"
    if isinstance(grid_location, Mapping) and grid_location.get("axis_refs"):
        return "building_grid_axes_and_normalized_offset"
    return "candidate_group_unresolved_canonical_location"


def _normalized_grid_identity(value: Any) -> Mapping[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    intersection_ref = str(value.get("intersection_ref") or "")
    axis_refs = _strings(value.get("axis_refs") or ())
    if not intersection_ref and not axis_refs:
        return None
    result: dict[str, Any] = {}
    if value.get("grid_system_ref"):
        result["grid_system_ref"] = str(value["grid_system_ref"])
    if intersection_ref:
        result["intersection_ref"] = intersection_ref
    else:
        result["axis_refs"] = list(axis_refs)
    offset = value.get("offset")
    if isinstance(offset, Mapping):
        x = _number(offset.get("x"))
        y = _number(offset.get("y"))
        z = _number(offset.get("z"))
        if x is not None or y is not None or z is not None:
            unit = str(value.get("unit") or "").strip().lower()
            scale = _unit_scale(unit)
            coordinates = {
                "x": x or 0.0,
                "y": y or 0.0,
                "z": z or 0.0,
            }
            if scale is not None:
                result["offset"] = {
                    key: _normalized_zero(round(coordinate * scale, 3))
                    for key, coordinate in coordinates.items()
                }
                result["unit"] = "m"
            else:
                result["offset"] = {
                    key: _normalized_zero(round(coordinate, 3))
                    for key, coordinate in coordinates.items()
                }
                if unit:
                    result["unit"] = unit
    return result


def _segment_scope_key(scope: Any, *, candidate_id: str) -> str:
    if isinstance(scope, Mapping):
        bottom_ref, top_ref = _scope_levels(scope)
        if bottom_ref and top_ref:
            return _canonical(
                {
                    "bottom_level_ref": bottom_ref,
                    "top_level_ref": top_ref,
                }
            )
        level_refs = _strings(scope.get("level_refs") or ())
        if level_refs:
            return _canonical({"level_refs": list(level_refs)})
    return _canonical(
        {
            "candidate_group_ref": candidate_id,
            "scope_status": "unresolved",
        }
    )


def _normalized_zero(value: float) -> float:
    return 0.0 if value == 0 else value


def _scope_levels(scope: Mapping[str, Any]) -> tuple[str | None, str | None]:
    bottom = scope.get("bottom_level_ref") or scope.get("start_level_ref")
    top = scope.get("top_level_ref") or scope.get("end_level_ref")
    if not bottom and scope.get("level_ref"):
        bottom = scope.get("level_ref")
    if not top and scope.get("level_ref"):
        top = scope.get("level_ref")
    return (str(bottom) if bottom else None, str(top) if top else None)


def _structure_column_z(
    vertical_view: VerticalSystemView | None, drawing_number: Any
) -> MemberZ | None:
    if vertical_view is None:
        return None
    return vertical_view.resolve_column_span(str(drawing_number or ""))


def _segment_completeness(
    item: Mapping[str, Any],
    bottom_ref: str | None,
    top_ref: str | None,
    bottom_elevation_m: float | None,
    top_elevation_m: float | None,
) -> str:
    states = item["property_states"]
    if any(states[key].status == "conflict" for key in ("profile", "material", "level_scope")):
        return "conflict"
    if not item.get("placement") or not item.get("profile"):
        return "unresolved"
    if bottom_elevation_m is None or top_elevation_m is None:
        return "partial"
    if bottom_elevation_m == top_elevation_m:
        return "partial"
    return "complete"


def _run_completeness(
    items: Sequence[Mapping[str, Any]],
    segments: Sequence[ColumnDesignSegment],
) -> str:
    if not items or all(not item.get("placement") for item in items):
        return "unresolved"
    statuses = {segment.completeness_status for segment in segments}
    if "conflict" in statuses:
        return "conflict"
    if statuses == {"complete"}:
        return "complete"
    return "partial"


def _completeness(
    states: Mapping[str, PropertyState],
    *,
    required: Sequence[str],
) -> str:
    if any(state.status == "conflict" for state in states.values()):
        return "conflict"
    if any(states[key].status == "missing" for key in required):
        return "unresolved"
    return "complete"


def _merge_property_states(
    items: Sequence[Mapping[str, Any]],
    keys: Sequence[str],
) -> dict[str, PropertyState]:
    result: dict[str, PropertyState] = {}
    for key in keys:
        states = [item["property_states"][key] for item in items]
        status = "adopted"
        if any(item.status == "conflict" for item in states):
            status = "conflict"
        elif all(item.status == "missing" for item in states):
            status = "missing"
        elif any(item.status == "missing" for item in states):
            status = "partial"
        result[key] = PropertyState(
            status=status,
            assertion_refs=_strings(ref for item in states for ref in item.assertion_refs),
            evidence_refs=_strings(ref for item in states for ref in item.evidence_refs),
            alternatives=tuple(
                _unique_values(value for item in states for value in item.alternatives)
            ),
        )
    return result


def _shared_value(items: Sequence[Mapping[str, Any]], key: str) -> Any:
    values = _unique_values(item.get(key) for item in items if item.get(key) is not None)
    return values[0] if len(values) == 1 else None


def _shared_profile(items: Sequence[Mapping[str, Any]]) -> Any:
    values = _unique_values(
        _profile_identity(item.get("profile"))
        for item in items
        if item.get("profile") is not None
    )
    return values[0] if len(values) == 1 else None


def _profile_identity(value: Any) -> Any:
    if not isinstance(value, Mapping):
        return value
    identity = {
        key: value.get(key)
        for key in ("kind", "shape", "width", "width_mm", "depth", "depth_mm", "diameter", "unit")
        if value.get(key) is not None
    }
    vertices = value.get("vertices")
    if vertices is not None:
        identity["vertices"] = vertices
    return identity


def _shared_mapping(items: Sequence[Mapping[str, Any]], key: str) -> Mapping[str, Any]:
    value = _shared_value(items, key)
    return dict(value) if isinstance(value, Mapping) else {}


def _relation(
    source_ref: str,
    target_ref: str,
    relation_type: str,
    item: Mapping[str, Any],
) -> BuildingRelation:
    return BuildingRelation(
        relation_id="building-relation:" + _digest(source_ref + "|" + relation_type + "|" + target_ref),
        relation_type=relation_type,
        source_ref=source_ref,
        target_ref=target_ref,
        role=relation_type,
        assertion_refs=tuple(item.get("assertion_refs") or ()),
        evidence_refs=tuple(item.get("evidence_refs") or ()),
    )


def _merge_refs(items: Sequence[Mapping[str, Any]], key: str) -> tuple[str, ...]:
    return _strings(ref for item in items for ref in item.get(key) or ())


def _strings(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple(sorted({str(value) for value in values if value not in (None, "")}))


def _unique_mappings(values: Iterable[Mapping[str, Any]]) -> tuple[Mapping[str, Any], ...]:
    result: dict[str, Mapping[str, Any]] = {}
    for value in values:
        result.setdefault(_canonical(value), value)
    return tuple(result[key] for key in sorted(result))


def _unique_values(values: Iterable[Any]) -> list[Any]:
    result: dict[str, Any] = {}
    for value in values:
        if value is None:
            continue
        result.setdefault(_canonical(value), value)
    return [result[key] for key in sorted(result)]


def _rounded(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _rounded(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_rounded(item) for item in value]
    if isinstance(value, float):
        return round(value, 6)
    return value


def _point(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) >= 2


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    iter_jsonl as _read_jsonl,
    write_json as _write_json,
    write_jsonl_compact as _write_jsonl,
)
