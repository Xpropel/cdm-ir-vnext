"""Data-driven structural CandidateGroups from View-scoped CAD-IR facts."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.bindings.span_supports import parse_mark_span_text
from cdm_ir.documents.channels import view_channels_from_context
from cdm_ir.primitives import view_collect
from cdm_ir.spatial.axis_geometry import (
    collect_column_section_overlay_refs,
    overlay_insert_source_refs,
)
from cdm_ir.spatial.grids import GRID_UNIT, grid_intersection_id

from . import annotation_ownership, frames, slab_rule, wall_rule
from .models import LabelAssignmentObservation
from .symbol_variants import (
    assign_hosts,
    build_legend_catalog,
    build_legend_catalog_from_sheet,
    collect_host_neighborhood,
    corner_fill_hit,
    host_key,
    legend_mark_indices,
    legend_max_distance,
    split_legend_and_plan_marks,
)


COLUMN_MARK_RE = re.compile(r"^(?:KZ|XZ|GZ|AZ|Z)\d+[A-Z]?$", re.IGNORECASE)
PILE_MARK_RE = re.compile(r"^(?:ZH|PHC|PRC|PC)[A-Z0-9-]*\d[A-Z0-9-]*$", re.IGNORECASE)
PILE_TYPE_RE = re.compile(r"(?:KFZ|PHC|PRC|AB\d|\u6869)", re.IGNORECASE)
PILE_CAP_MARK_RE = re.compile(r"^(?:CT|\u627f\u53f0)\s*[A-Z0-9-]+$", re.IGNORECASE)
TEXT_DXF_TYPES = {"TEXT", "MTEXT", "ATTRIB"}
# 图框/图签闭合框常到 10m 级；真实承台平面边长不超过此上限（mm）。
PILE_CAP_MAX_PLAN_SIZE = 8000.0
# 图例方桩一角实心填充约占边长一半（350 方桩上常见 175 填角）。
PILE_CORNER_FILL_RATIO = (0.25, 0.75)
# 图例搜索距离上限（字高倍数的封顶，不是默认门槛）。
LEGEND_SYMBOL_MAX_DISTANCE = 8000.0
# 引线锚点落到承台边线/内部的容差（mm）。
LEADER_HOST_TOL = 80.0
LEADER_POLYLINE_MAX_EXTENT = 40000.0
LEADER_POLYLINE_MAX_POINTS = 6


def build_candidate_groups(
    *,
    cad_ir_root: str | Path,
    revision_key: str,
    contexts: Sequence[Mapping[str, Any]],
    observations: Sequence[Mapping[str, Any]],
    coordinate_frame_ref: str,
    grid_index: Mapping[str, Any],
    knowledge_dir: str | Path | None = None,
    annotation_extraction_dir: str | Path | None = None,
    dimension_extraction_dir: str | Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cad_ir_path = Path(cad_ir_root).expanduser().resolve()
    objects = list(_read_jsonl(cad_ir_path / "objects.jsonl"))
    occurrences = _occurrences_with_raw_bboxes(cad_ir_path)
    geometries = {
        str(item["geometry_id"]): item
        for item in _read_jsonl(cad_ir_path / "geometries.jsonl")
        if item.get("geometry_id")
    }
    transforms = {
        str(item["transform_id"]): item.get("matrix")
        for item in _read_jsonl(cad_ir_path / "transforms.jsonl")
        if item.get("transform_id")
    }
    objects_by_ref = {
        str(item["source_id"]): item
        for item in objects
        if item.get("source_id")
    }
    occurrences_by_object: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for occurrence in occurrences:
        occurrences_by_object[str(occurrence.get("object") or "")].append(occurrence)
    contexts_by_number = {
        str(context["drawing_number"]): context
        for context in contexts
    }
    observations_by_number = {
        str(observation["document_context"]["drawing_number"]): observation
        for observation in observations
    }

    shared_inputs = {
        "revision_key": revision_key,
        "objects": objects,
        "objects_by_ref": objects_by_ref,
        "occurrences_by_object": occurrences_by_object,
        "geometries": geometries,
        "transforms": transforms,
        "coordinate_frame_ref": coordinate_frame_ref,
        "grid_index": grid_index,
    }
    # 板平面无视图变换时的确定性回退锚：任一已解出变换的梁平面的
    # 梁边线（建筑局部坐标），供跨页周边梁对齐推导平移。
    beam_plan_anchor_lines: list[frames.ViewLine] = []
    for drawing_number, context in contexts_by_number.items():
        if "beam_plan" not in view_channels_from_context(context):
            continue
        matrix = _view_matrix(grid_index, drawing_number)
        if matrix is None:
            continue
        beam_plan_anchor_lines = _view_lines(
            context=context,
            matrix=matrix,
            layer_predicate=frames.is_beam_edge_layer,
            **shared_inputs,
        )
        if beam_plan_anchor_lines:
            break

    candidates: list[dict[str, Any]] = []
    label_assignments: list[dict[str, Any]] = []
    for drawing_number, context in contexts_by_number.items():
        observation = observations_by_number.get(drawing_number)
        if observation is None:
            continue
        channels = view_channels_from_context(context)
        if "column_plan" in channels:
            column_candidates, column_assignments = _column_candidates(
                revision_key=revision_key,
                drawing_number=drawing_number,
                context=context,
                observation=observation,
                objects=objects,
                objects_by_ref=objects_by_ref,
                occurrences_by_object=occurrences_by_object,
                geometries=geometries,
                transforms=transforms,
                coordinate_frame_ref=coordinate_frame_ref,
                grid_index=grid_index,
            )
            candidates.extend(column_candidates)
            label_assignments.extend(column_assignments)
        if "pile_plan" in channels:
            pile_candidates, pile_assignments = _pile_candidates(
                revision_key=revision_key,
                drawing_number=drawing_number,
                context=context,
                observation=observation,
                objects=objects,
                objects_by_ref=objects_by_ref,
                occurrences_by_object=occurrences_by_object,
                geometries=geometries,
                transforms=transforms,
                coordinate_frame_ref=coordinate_frame_ref,
                grid_index=grid_index,
            )
            candidates.extend(pile_candidates)
            label_assignments.extend(pile_assignments)
        if "pile_cap_plan" in channels:
            candidates.extend(
                _pile_cap_candidates(
                    revision_key=revision_key,
                    drawing_number=drawing_number,
                    context=context,
                    observation=observation,
                    objects=objects,
                    objects_by_ref=objects_by_ref,
                    occurrences_by_object=occurrences_by_object,
                    geometries=geometries,
                    transforms=transforms,
                    coordinate_frame_ref=coordinate_frame_ref,
                    grid_index=grid_index,
                )
            )
        if "beam_plan" in channels:
            candidates.extend(
                _beam_candidates(
                    drawing_number=drawing_number,
                    context=context,
                    observation=observation,
                    knowledge_dir=knowledge_dir,
                    annotation_extraction_dir=annotation_extraction_dir,
                    dimension_extraction_dir=dimension_extraction_dir,
                    **shared_inputs,
                )
            )
        if channels & wall_rule.PLAN_VIEW_TYPES:
            candidates.extend(
                _wall_candidates(
                    drawing_number=drawing_number,
                    context=context,
                    observation=observation,
                    **shared_inputs,
                )
            )
        if "slab_plan" in channels:
            candidates.extend(
                _slab_candidates(
                    drawing_number=drawing_number,
                    context=context,
                    observation=observation,
                    anchor_lines=beam_plan_anchor_lines,
                    **shared_inputs,
                )
            )
    return candidates, label_assignments


def _legend_column_indices(marks: Sequence[Mapping[str, Any]]) -> set[int]:
    """竖列或横行、多值并存的编号是图例/表，不是平面逐对象标记。"""

    return legend_mark_indices(marks)


def _plan_pile_marks(marks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """丢掉成列/成行的多值编号——那是图例/表，不是平面逐桩标记。"""

    drop = _legend_column_indices(marks)
    return [dict(item) for index, item in enumerate(marks) if index not in drop]


def _legend_pile_marks(marks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    drop = _legend_column_indices(marks)
    return [dict(item) for index, item in enumerate(marks) if index in drop]


def _pile_candidates(
    **inputs: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    raw = _closed_profile_candidates(
        layer_tokens=("PILE", "桩", "LP1"),
        excluded_layer_tokens=("BASE", "PILECAP", "承台"),
        minimum_size=100.0,
        maximum_size=2000.0,
        require_grid_envelope=False,
        accept_circles=True,
        **inputs,
    )
    text_items = _view_text_items(
        inputs["context"],
        inputs["objects"],
        inputs["occurrences_by_object"],
        inputs["revision_key"],
    )
    all_pile_mark_texts = [
        item for item in text_items if PILE_MARK_RE.fullmatch(item["value"])
    ]
    type_designations = [
        item
        for item in text_items
        if PILE_TYPE_RE.search(item["value"])
        and any(character.isdigit() for character in item["value"])
        and "布置图" not in item["value"]
    ]
    hatch_by_parent = _solid_hatches_by_parent(
        inputs["objects"],
        inputs["occurrences_by_object"],
        inputs["revision_key"],
    )
    legend_squares = _closed_profile_candidates(
        layer_tokens=("PILE", "桩", "LP1"),
        excluded_layer_tokens=("BASE", "PILECAP", "承台"),
        minimum_size=100.0,
        maximum_size=2000.0,
        require_grid_envelope=False,
        **inputs,
    )
    view_bbox = _bbox(inputs["context"].get("bbox"))
    legend_marks, pile_marks = split_legend_and_plan_marks(
        all_pile_mark_texts,
        view_bbox=view_bbox,
        hosts=legend_squares,
        all_texts=text_items,
    )
    distinct_mark_values = {str(item["value"]).upper() for item in pile_marks}
    companion_entities = [
        *_hatch_entities_from_parent_map(hatch_by_parent),
        *_variant_companion_entities(
            inputs["objects"],
            inputs["occurrences_by_object"],
            inputs["revision_key"],
            inputs.get("geometries") or {},
            inputs.get("transforms") or {},
            view_bbox,
        ),
    ]
    symbol_neighborhoods = _host_neighborhoods(
        (*legend_squares, *raw),
        companion_entities,
    )
    symbol_catalog = (
        build_legend_catalog_from_sheet(
            view_bbox,
            all_pile_mark_texts,
            (*legend_squares, *raw),
            symbol_neighborhoods,
            all_texts=text_items,
            max_distance=legend_max_distance(
                all_pile_mark_texts,
                maximum=LEGEND_SYMBOL_MAX_DISTANCE,
            ),
        )
        if view_bbox is not None
        else None
    )
    if symbol_catalog is None:
        symbol_catalog = build_legend_catalog(
            legend_marks,
            legend_squares,
            symbol_neighborhoods,
            max_distance=legend_max_distance(
                legend_marks,
                maximum=LEGEND_SYMBOL_MAX_DISTANCE,
            ),
        )
    # 全页只有一种桩型标记时按页共享（标记可能只出现在图例/说明处，
    # 距离窗口内不一定有）；多种标记时必须逐桩就近指派，避免
    # "同页桩表行都能配上"的全量冲突。
    single_mark_sheet = len(distinct_mark_values) == 1
    shared_marks = (
        [_text_candidate(pile_marks[0], role="pile_mark", basis="unique_sheet_pile_mark")]
        if single_mark_sheet
        else []
    )
    if len(type_designations) == 1:
        shared_marks.append(
            _text_candidate(
                type_designations[0],
                role="pile_type_designation",
                basis="unique_sheet_pile_type_designation",
            )
        )
    annotation_basis = {
        "pile_mark": (
            "unique_sheet_pile_mark"
            if single_mark_sheet
            else (
                "per_pile_label_assignment"
                if pile_marks
                else (
                    "legend_symbol_variant"
                    if symbol_catalog
                    else "unresolved_or_ambiguous"
                )
            )
        ),
        "type_designation": (
            "unique_sheet_pile_type_designation"
            if len(type_designations) == 1
            else "unresolved_or_ambiguous"
        ),
    }
    result: list[dict[str, Any]] = []
    assignments: list[dict[str, Any]] = []
    catalog_assigned = (
        assign_hosts(raw, symbol_catalog, symbol_neighborhoods)
        if symbol_catalog is not None and not single_mark_sheet and not pile_marks
        else {}
    )
    for item in raw:
        member_marks = list(shared_marks)
        assignment_ref = None
        assignment_status = None
        if (
            not single_mark_sheet
            and not pile_marks
            and symbol_catalog is not None
        ):
            legend = catalog_assigned.get(host_key(item))
            if legend is not None:
                member_marks.insert(
                    0,
                    {
                        "value": legend["value"],
                        "role": "pile_mark",
                        "basis": legend["basis"],
                        "confidence": legend.get("confidence", 1.0),
                        "evidence_refs": list(legend.get("evidence_refs") or []),
                    },
                )
        elif not single_mark_sheet and pile_marks:
            profile = item["profile"]
            threshold = max(
                2000.0, 4.0 * max(profile["width"], profile["depth"])
            )
            assignment = _scored_label_assignment(
                raw=item,
                marks=pile_marks,
                maximum_distance=threshold,
                revision_key=inputs["revision_key"],
                drawing_number=inputs["drawing_number"],
                context=inputs["context"],
                candidate_kind="pile",
                label_role="pile_mark",
            )
            assignments.append(assignment)
            assignment_ref = assignment["assignment_id"]
            assignment_status = assignment["status"]
            chosen = assignment.get("chosen")
            if assignment["status"] == "chosen" and chosen:
                member_marks.insert(
                    0,
                    {
                        "value": chosen["value"],
                        "role": "pile_mark",
                        "basis": "explicit_label_assignment",
                        "confidence": chosen["score"],
                        "assignment_ref": assignment["assignment_id"],
                        "evidence_refs": list(chosen["evidence_refs"]),
                    },
                )
        extra: dict[str, Any] = {}
        if assignment_ref is not None:
            extra = {
                "label_assignment_ref": assignment_ref,
                "label_assignment_status": assignment_status,
            }
        result.append(
            _candidate_record(
                candidate_kind="pile",
                raw=item,
                member_mark_candidates=member_marks,
                recognition_basis={
                    "method": "pile_plan_layer_closed_profile_inside_detected_grid",
                    "layer_tokens": ["PILE", "桩"],
                    "annotation_assignment": annotation_basis,
                    "fixed_handle_seed_used": False,
                },
                **extra,
                **inputs,
            )
        )
    return result, assignments


def _pile_cap_candidates(
    **inputs: Any,
) -> list[dict[str, Any]]:
    raw = _closed_profile_candidates(
        layer_tokens=("BASE-LINE", "BASE-CT", "PILECAP", "PILE-CAP", "承台"),
        minimum_size=300.0,
        maximum_size=PILE_CAP_MAX_PLAN_SIZE,
        require_grid_envelope=True,
        **inputs,
    )
    by_parent: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in raw:
        by_parent[str(item["occurrence"].get("parent_occurrence") or "root")].append(item)
    if by_parent:
        dominant_parent, dominant = max(by_parent.items(), key=lambda item: len(item[1]))
        if len(dominant) >= 2:
            raw = dominant
            parent_basis = {
                "status": "dominant_repeated_plan_group",
                "parent_occurrence_ref": dominant_parent,
                "group_size": len(dominant),
            }
        else:
            parent_basis = {"status": "single_profile_group_unresolved"}
    else:
        parent_basis = {"status": "no_profile_group"}
    text_items = _view_text_items(
        inputs["context"],
        inputs["objects"],
        inputs["occurrences_by_object"],
        inputs["revision_key"],
    )
    cap_marks = [item for item in text_items if PILE_CAP_MARK_RE.fullmatch(item["value"])]
    matrix = _view_matrix(inputs["grid_index"], inputs["drawing_number"])
    leaders = _view_lines(
        context=inputs["context"],
        revision_key=inputs["revision_key"],
        objects=inputs["objects"],
        occurrences_by_object=inputs["occurrences_by_object"],
        geometries=inputs["geometries"],
        transforms=inputs["transforms"],
        layer_predicate=_annotation_indicator_layer,
        matrix=matrix,
        include_open_polylines=True,
    )
    host_assignments = _bind_annotations_to_polygon_hosts(
        marks=cap_marks,
        leaders=leaders,
        hosts=raw,
        matrix=matrix,
    )
    result: list[dict[str, Any]] = []
    for item in raw:
        hosted = host_assignments.get(id(item))
        if hosted is not None and hosted[1] is not None:
            mark, leader = hosted
            member_marks = [
                {
                    "value": mark["value"],
                    "role": "pile_cap_mark",
                    "basis": "annotation_indicator_path",
                    "confidence": 1.0,
                    "evidence_refs": list(
                        dict.fromkeys(
                            [
                                mark["source_record_id"],
                                mark["occurrence_id"],
                                *leader.evidence_refs,
                            ]
                        )
                    ),
                }
            ]
            assignment = "annotation_indicator_path"
        elif hosted is not None:
            mark, _path = hosted
            member_marks = [
                _text_candidate(mark, role="pile_cap_mark", basis="annotation_contains")
            ]
            assignment = "annotation_contains"
        else:
            member_marks = []
            assignment = "unresolved_or_ambiguous"
        result.append(
            _candidate_record(
                candidate_kind="pile_cap_foundation",
                raw=item,
                member_mark_candidates=member_marks,
                recognition_basis={
                    "method": "pile_cap_plan_layer_closed_profile_and_dominant_parent_group",
                    "layer_tokens": ["BASE-LINE", "BASE-CT", "PILECAP", "PILE-CAP", "承台"],
                    "parent_group_basis": parent_basis,
                    "mark_assignment": assignment,
                    "fixed_handle_seed_used": False,
                },
                **inputs,
            )
        )
    return result


def _layer_leaf(layer_name: str) -> str:
    name = str(layer_name or "")
    return name.rsplit("$", 1)[-1] if name else ""


def _solid_hatches_by_parent(
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    revision_key: str,
) -> dict[str, list[dict[str, Any]]]:
    """SOLID 填充按父实例分组；图层名不是门槛。

    认 HATCH name==SOLID。层名只作证据，不是「必须含桩」的门槛。
    """

    by_parent: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for source_object in objects:
        if source_object.get("dxf") != "HATCH":
            continue
        pattern = str(source_object.get("name") or "").upper()
        if pattern != "SOLID":
            continue
        handle = str(source_object.get("handle") or "")
        for occurrence in occurrences_by_object.get(
            str(source_object.get("source_id") or ""), ()
        ):
            bbox = _bbox(occurrence.get("bbox"))
            path = str(occurrence.get("occurrence_path") or "")
            if bbox is None:
                continue
            parent = path.rsplit("/", 1)[0] if "/" in path else path or "root"
            by_parent[parent].append(
                {
                    "dxf": "HATCH",
                    "name": "SOLID",
                    "bbox": bbox,
                    "center": (
                        (bbox[0] + bbox[2]) / 2.0,
                        (bbox[1] + bbox[3]) / 2.0,
                    ),
                    "parent": parent,
                    "occurrence_path": path,
                    "layer_name": source_object.get("layer_name"),
                    "evidence_refs": [
                        _source_record_id(revision_key, handle),
                        f"occurrence:{path}",
                    ],
                }
            )
    return by_parent


def _hatch_entities_from_parent_map(
    hatches_by_parent: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    entities: list[dict[str, Any]] = []
    seen: set[int] = set()
    for parent, hatches in hatches_by_parent.items():
        for hatch in hatches:
            if id(hatch) in seen:
                continue
            seen.add(id(hatch))
            entity = dict(hatch)
            entity.setdefault("dxf", "HATCH")
            entity.setdefault("name", "SOLID")
            entity.setdefault("parent", parent)
            entities.append(entity)
    return entities


def _variant_companion_entities(
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    revision_key: str,
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
    view_bbox: tuple[float, float, float, float] | None,
) -> list[dict[str, Any]]:
    """CIRCLE / LINE 同伴；层名不是门槛。SOLID 由 _solid_hatches_by_parent 收集。"""

    if view_bbox is None:
        return []
    entities: list[dict[str, Any]] = []
    for source_object in objects:
        dxf = str(source_object.get("dxf") or "").upper()
        if dxf not in {"CIRCLE", "LINE"}:
            continue
        geometry = geometries.get(str(source_object.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        handle = str(source_object.get("handle") or "")
        for occurrence in occurrences_by_object.get(
            str(source_object.get("source_id") or ""), ()
        ):
            bbox = _bbox(occurrence.get("bbox"))
            path = str(occurrence.get("occurrence_path") or "")
            if bbox is None or not _center_in_bbox(bbox, view_bbox):
                continue
            parent = path.rsplit("/", 1)[0] if "/" in path else path or "root"
            occurrence_matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            entity: dict[str, Any] = {
                "dxf": dxf,
                "bbox": bbox,
                "center": (
                    (bbox[0] + bbox[2]) / 2.0,
                    (bbox[1] + bbox[3]) / 2.0,
                ),
                "parent": parent,
                "occurrence_path": path,
                "layer_name": source_object.get("layer_name"),
                "evidence_refs": [
                    _source_record_id(revision_key, handle),
                    f"occurrence:{path}",
                ],
            }
            if dxf == "CIRCLE" and isinstance(data, Mapping):
                center = data.get("center")
                if _point_like(center):
                    world = _apply_matrix(center, occurrence_matrix)
                    entity["center"] = (world[0], world[1])
                if data.get("radius") is not None:
                    entity["radius"] = float(data["radius"])
            elif dxf == "LINE" and isinstance(data, Mapping):
                start = data.get("start")
                end = data.get("end")
                if _point_like(start) and _point_like(end):
                    world_start = _apply_matrix(start, occurrence_matrix)
                    world_end = _apply_matrix(end, occurrence_matrix)
                    entity["start"] = (world_start[0], world_start[1])
                    entity["end"] = (world_end[0], world_end[1])
                    entity["center"] = (
                        (world_start[0] + world_end[0]) / 2.0,
                        (world_start[1] + world_end[1]) / 2.0,
                    )
            entities.append(entity)
    return entities


def _host_neighborhoods(
    hosts: Sequence[Mapping[str, Any]],
    entities: Sequence[Mapping[str, Any]],
) -> dict[Any, list[dict[str, Any]]]:
    return {
        host_key(host): collect_host_neighborhood(host, entities) for host in hosts
    }


def _pile_corner_fill(
    raw: Mapping[str, Any],
    hatches_by_parent: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any] | None:
    neighborhood = collect_host_neighborhood(
        raw,
        _hatch_entities_from_parent_map(hatches_by_parent),
    )
    return corner_fill_hit(raw, neighborhood)


def _legend_symbol_mark_map(
    legend_marks: Sequence[Mapping[str, Any]],
    squares: Sequence[Mapping[str, Any]],
    hatches_by_parent: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[Any, dict[str, Any]] | None:
    """薄包装：目录双射成功时附带 empty/filled 别名，供旧测试。"""

    neighborhoods = _host_neighborhoods(
        squares,
        _hatch_entities_from_parent_map(hatches_by_parent),
    )
    catalog = build_legend_catalog(
        legend_marks,
        squares,
        neighborhoods,
        max_distance=legend_max_distance(
            legend_marks,
            maximum=LEGEND_SYMBOL_MAX_DISTANCE,
        ),
    )
    if catalog is None:
        return None
    mapping: dict[Any, dict[str, Any]] = {
        signature: dict(candidate) for signature, candidate in catalog.items()
    }
    for signature, candidate in catalog.items():
        if "fill:none" in signature:
            mapping["empty"] = dict(candidate)
        if "fill:corner" in signature:
            mapping["filled"] = dict(candidate)
    return mapping


def _host_vertices(raw: Mapping[str, Any]) -> list[tuple[float, float]]:
    points = raw.get("local_points") or []
    vertices = [
        (float(point[0]), float(point[1]))
        for point in points
        if _point_like(point)
    ]
    return vertices if len(vertices) >= 3 else []


def _mark_bbox_local(
    mark: Mapping[str, Any],
    matrix: Any,
) -> tuple[float, float, float, float]:
    bbox = _bbox(mark.get("bbox"))
    if bbox is None:
        center = mark["center"]
        bbox = (center[0] - 1.0, center[1] - 1.0, center[0] + 1.0, center[1] + 1.0)
    corners = [
        _apply_matrix((bbox[0], bbox[1], 0.0), matrix),
        _apply_matrix((bbox[2], bbox[1], 0.0), matrix),
        _apply_matrix((bbox[2], bbox[3], 0.0), matrix),
        _apply_matrix((bbox[0], bbox[3], 0.0), matrix),
    ]
    return (
        min(point[0] for point in corners),
        min(point[1] for point in corners),
        max(point[0] for point in corners),
        max(point[1] for point in corners),
    )


def _annotation_indicator_layer(leaf: str) -> bool:
    """指示路径按几何认，不按层名白名单。

    只排除轴网、图框、尺寸链、钢筋示意——这些线不会承担「这个字属于谁」。
    """

    upper = str(leaf or "").upper()
    if not upper:
        return False
    if any(token in upper for token in ("AXIS", "轴", "GRID", "图签", "TITLE", "TBL", "VIEWPORT", "REIN")):
        return False
    if upper in {"0", "DEFPOINTS"}:
        return False
    if any(
        token in upper
        for token in ("WALL", "COL", "WIND", "STRS", "STAIR", "GRND", "WARE", "RAIL", "LINE-S")
    ) and not any(
        token in upper
        for token in ("TEXT", "号", "LEADER", "LEAD", "引", "ANNO", "PUB_DIM")
    ):
        return False
    if any(token in upper for token in ("DIM", "尺寸")) and not any(
        token in upper
        for token in ("TEXT", "号", "LEADER", "LEAD", "引", "ANNO", "PUB_DIM")
    ):
        return False
    return True


def _annotation_member_mark_pairs(
    annotation_dir: str | Path | None,
    *,
    sheet: str,
    matrix: Any,
) -> list[tuple[frames.PingfaGroup, frames.ViewLine | None]]:
    if annotation_dir is None:
        return []
    path = Path(annotation_dir).expanduser().resolve()
    observations_path = path / "observations.jsonl"
    if not observations_path.is_file():
        return []
    pairs: list[tuple[frames.PingfaGroup, frames.ViewLine | None]] = []
    for record in _read_jsonl(observations_path):
        if str(record.get("drawing_number") or "") != sheet:
            continue
        for item in record.get("annotations") or []:
            if str(item.get("kind") or "") != "member_mark":
                continue
            recovered = _beam_mark_from_annotation_value(item)
            if recovered is None:
                continue
            bbox = _mark_bbox_local(item, matrix)
            height = item.get("height") or item.get("text_height")
            try:
                text_height = float(height) if height is not None else None
            except (TypeError, ValueError):
                text_height = None
            group = frames.PingfaGroup(
                candidate_id=str(item.get("annotation_id") or ""),
                role=str(item.get("role") or recovered.get("annotation_role") or "mark_only"),
                mark=str(recovered["mark"]),
                parse=recovered,
                bbox=bbox,
                evidence_refs=tuple(
                    str(ref)
                    for ref in (
                        item.get("source_record_id"),
                        item.get("occurrence_id"),
                    )
                    if ref
                ),
                text_height=text_height if text_height and text_height > 1.0 else None,
            )
            companion = item.get("companion")
            view_line = (
                _view_line_from_companion(companion, matrix)
                if isinstance(companion, Mapping)
                else None
            )
            pairs.append((group, view_line))
    return pairs


def _beam_mark_from_annotation_value(item: Mapping[str, Any]) -> dict[str, Any] | None:
    texts = [str(item.get("value") or "")]
    texts.extend(
        str(line.get("value") or line.get("raw_value") or line.get("display_text") or "")
        for line in item.get("lines") or []
        if isinstance(line, Mapping)
    )
    for text in texts:
        recovered = parse_mark_span_text(text, require_only=False)
        if recovered is not None:
            return recovered
    return None


def _view_line_from_companion(
    companion: Mapping[str, Any],
    matrix: Any,
) -> frames.ViewLine | None:
    start = companion.get("start")
    end = companion.get("end")
    if not _point_like(start) or not _point_like(end):
        return None
    raw_points = companion.get("points") or (start, end)
    points = tuple(
        _apply_matrix(point, matrix)[:2]
        for point in raw_points
        if _point_like(point)
    )
    if len(points) < 2:
        return None
    return frames.ViewLine(
        handle=str(companion.get("handle") or ""),
        layer_leaf=str(companion.get("layer_leaf") or ""),
        start=_apply_matrix(start, matrix)[:2],
        end=_apply_matrix(end, matrix)[:2],
        source_record_id=str(companion.get("source_record_id") or ""),
        occurrence_id=str(companion.get("occurrence_id") or ""),
        points=points,
    )


def _merge_pingfa_groups(
    package_groups: Sequence[frames.PingfaGroup],
    knowledge_groups: Sequence[frames.PingfaGroup],
) -> list[frames.PingfaGroup]:
    """标注包优先；知识层里证据未覆盖的组保留。"""

    covered_ids = {group.candidate_id for group in package_groups if group.candidate_id}
    covered_refs = {
        ref
        for group in package_groups
        for ref in group.evidence_refs
    }
    merged = list(package_groups)
    for group in knowledge_groups:
        if group.candidate_id and group.candidate_id in covered_ids:
            continue
        if covered_refs and set(group.evidence_refs) & covered_refs:
            continue
        if any(_same_pingfa_site(group, other) for other in package_groups):
            continue
        merged.append(group)
    return merged


def _same_pingfa_site(
    left: frames.PingfaGroup,
    right: frames.PingfaGroup,
    *,
    tol: float = 400.0,
) -> bool:
    if left.mark != right.mark:
        return False
    left_c = (
        0.5 * (left.bbox[0] + left.bbox[2]),
        0.5 * (left.bbox[1] + left.bbox[3]),
    )
    right_c = (
        0.5 * (right.bbox[0] + right.bbox[2]),
        0.5 * (right.bbox[1] + right.bbox[3]),
    )
    return math.hypot(left_c[0] - right_c[0], left_c[1] - right_c[1]) <= tol


def _merge_leader_diagnostics(
    package: Mapping[str, Any],
    leftover: Mapping[str, Any],
) -> dict[str, Any]:
    hits: dict[str, int] = {}
    for key in (
        "none",
        "multi",
        "member_edge",
        "unique",
        "approach_resolved",
        "honest_multi_unbound",
    ):
        hits[key] = int((package.get("object_end_hits") or {}).get(key) or 0) + int(
            (leftover.get("object_end_hits") or {}).get(key) or 0
        )
    styles: dict[str, int] = {}
    for blob in (package.get("styles") or {}, leftover.get("styles") or {}):
        for style, count in blob.items():
            styles[str(style)] = styles.get(str(style), 0) + int(count)
    examples = list(package.get("approach_examples") or [])
    examples.extend(leftover.get("approach_examples") or [])
    return {
        "leader_count": int(package.get("leader_count") or 0)
        + int(leftover.get("leader_count") or 0),
        "paired": int(package.get("paired") or 0) + int(leftover.get("paired") or 0),
        "candidate_total": int(package.get("candidate_total") or 0)
        + int(leftover.get("candidate_total") or 0),
        "marks_with_unique": int(package.get("marks_with_unique") or 0)
        + int(leftover.get("marks_with_unique") or 0),
        "object_end_hits": hits,
        "approach_examples": examples[:8],
        "styles": styles,
        "bound": int(package.get("bound") or 0) + int(leftover.get("bound") or 0),
        "unbound_leader_handles": list(package.get("unbound_leader_handles") or [])
        + list(leftover.get("unbound_leader_handles") or []),
        "unbound_groups": list(package.get("unbound_groups") or [])
        + list(leftover.get("unbound_groups") or []),
    }


def _dimension_chain_context(
    dimension_dir: str | Path | None,
    sheet: str,
    matrix: Any,
    objects: Sequence[Mapping[str, Any]] = (),
) -> tuple[set[str], list[tuple[tuple[float, float], tuple[float, float]]]]:
    handles: set[str] = set()
    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    if dimension_dir is None:
        return handles, segments
    root = Path(dimension_dir).expanduser().resolve()
    displays = root / "dimension_displays.jsonl"
    if displays.is_file():
        for record in _read_jsonl(displays):
            handle = str(record.get("handle") or "")
            if handle:
                handles.add(handle.upper())
            for ref in record.get("evidence_refs") or ():
                token = str(ref).rsplit(":", 1)[-1].upper()
                if token:
                    handles.add(token)
    handles.update(frames.exploded_dimension_cluster_handles(objects))
    observations = root / "observations.jsonl"
    if observations.is_file():
        for record in _read_jsonl(observations):
            if str(record.get("drawing_number") or "") != sheet:
                continue
            for item in record.get("dimensions") or ():
                handle = str(item.get("handle") or "")
                if handle:
                    handles.add(handle.upper())
                for ref in item.get("evidence_refs") or ():
                    token = str(ref).rsplit(":", 1)[-1].upper()
                    if token:
                        handles.add(token)
                start = item.get("start")
                end = item.get("end")
                if _point_like(start) and _point_like(end):
                    segments.append(
                        (
                            _apply_matrix(start, matrix)[:2],
                            _apply_matrix(end, matrix)[:2],
                        )
                    )
    return handles, segments


def _point_on_host(
    point: Sequence[float],
    vertices: Sequence[tuple[float, float]],
    *,
    host_tol: float = LEADER_HOST_TOL,
) -> tuple[bool, float]:
    if frames.point_in_ring(point, vertices):
        return True, 0.0
    distance = frames.point_ring_distance(point, vertices)
    return distance <= host_tol, distance


def _assemble_view_annotations(
    marks: Sequence[Mapping[str, Any]],
    leaders: Sequence[frames.ViewLine],
    matrix: Any,
) -> list[annotation_ownership.Annotation]:
    return annotation_ownership.assemble_annotations(
        marks,
        leaders,
        text_bbox_fn=lambda mark: _mark_bbox_local(mark, matrix),
        layer_fn=lambda mark: _layer_leaf(str(mark.get("layer_name") or "")),
        text_center_fn=lambda mark: _apply_matrix(mark["center"], matrix)[:2],
        text_height_fn=lambda mark: mark.get("height") or mark.get("text_height"),
    )


def _bind_annotations_to_polygon_hosts(
    *,
    marks: Sequence[Mapping[str, Any]],
    leaders: Sequence[frames.ViewLine],
    hosts: Sequence[Mapping[str, Any]],
    matrix: Any,
) -> dict[int, tuple[Mapping[str, Any], frames.ViewLine | None]]:
    """承台/柱共用：拼标注再指向唯一多边形宿主。"""

    if not marks or not hosts:
        return {}
    return annotation_ownership.bind_annotations_to_polygon_hosts(
        _assemble_view_annotations(marks, leaders, matrix),
        hosts,
        vertices_fn=_host_vertices,
    )


def _bind_marks_contained_by_hosts(
    *,
    marks: Sequence[Mapping[str, Any]],
    hosts: Sequence[Mapping[str, Any]],
    matrix: Any,
) -> dict[int, Mapping[str, Any]]:
    """文字落在唯一对象内部时，对象本身就是归属，不需要再找指示线。"""

    bound = _bind_annotations_to_polygon_hosts(
        marks=marks,
        leaders=(),
        hosts=hosts,
        matrix=matrix,
    )
    return {
        host_id: mark
        for host_id, (mark, path) in bound.items()
        if path is None
    }


def _bind_mark_leaders_to_hosts(
    *,
    marks: Sequence[Mapping[str, Any]],
    leaders: Sequence[frames.ViewLine],
    hosts: Sequence[Mapping[str, Any]],
    matrix: Any,
) -> dict[int, tuple[Mapping[str, Any], frames.ViewLine]]:
    """标注归属：先拼出「字+伴生段」，再让伴生段指向唯一对象。"""

    if not marks or not leaders or not hosts:
        return {}
    bound = _bind_annotations_to_polygon_hosts(
        marks=marks,
        leaders=leaders,
        hosts=hosts,
        matrix=matrix,
    )
    return {
        host_id: (mark, path)
        for host_id, (mark, path) in bound.items()
        if path is not None
    }


def _view_matrix(
    grid_index: Mapping[str, Any],
    drawing_number: str,
) -> Any:
    solution = (grid_index.get("view_solutions") or {}).get(drawing_number, {})
    view_transform = (solution or {}).get("transform")
    if isinstance(view_transform, Mapping):
        return view_transform.get("matrix_4x4")
    return None


def _view_lines(
    *,
    context: Mapping[str, Any],
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
    layer_predicate: Any,
    matrix: Any = None,
    include_open_polylines: bool = False,
    **unused: Any,
) -> list[frames.ViewLine]:
    """收集视图内短开口路径；唯一实现见 primitives.view_collect。"""

    del unused
    return view_collect.collect_view_lines(
        context=context,
        revision_key=revision_key,
        objects=objects,
        occurrences_by_object=occurrences_by_object,
        geometries=geometries,
        transforms=transforms,
        layer_predicate=layer_predicate,
        matrix=matrix,
        include_open_polylines=include_open_polylines,
    )


def _point_like(value: Any) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and len(value) >= 2
    )


def _line_geometry_refs(
    lines: Sequence[frames.ViewLine],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in lines:
        if line.source_record_id in seen:
            continue
        seen.add(line.source_record_id)
        result.append(
            {
                "source_record_id": line.source_record_id,
                "occurrence_id": line.occurrence_id,
                "cad_object_ref": line.cad_object_ref,
                "geometry_ref": line.geometry_ref,
                "handle": line.handle,
            }
        )
    return result


def _ordered_refs(refs: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(ref) for ref in refs if ref))


def _closed_profile_candidates(
    *,
    revision_key: str,
    drawing_number: str,
    context: Mapping[str, Any],
    objects_by_ref: Mapping[str, Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
    grid_index: Mapping[str, Any],
    layer_tokens: Sequence[str],
    minimum_size: float,
    maximum_size: float,
    require_grid_envelope: bool,
    excluded_layer_tokens: Sequence[str] = (),
    accept_circles: bool = False,
    **unused: Any,
) -> list[dict[str, Any]]:
    del unused
    view_bbox = _bbox(context.get("bbox"))
    if view_bbox is None:
        return []
    solution = (grid_index.get("view_solutions") or {}).get(drawing_number, {})
    view_transform = (solution or {}).get("transform")
    matrix = view_transform.get("matrix_4x4") if isinstance(view_transform, Mapping) else None
    result: list[dict[str, Any]] = []
    for object_ref, source_object in objects_by_ref.items():
        dxf = str(source_object.get("dxf") or "")
        layer_name = str(source_object.get("layer_name") or "")
        upper_layer = layer_name.upper()
        if any(token.upper() in upper_layer for token in excluded_layer_tokens):
            continue
        if any(token in upper_layer for token in ("AXIS", "轴网", "TITLE", "图签", "REIN", "钢筋")):
            continue
        geometry = geometries.get(str(source_object.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        circle_profile = None
        points: Sequence[Any] | None = None
        if dxf == "CIRCLE" and accept_circles:
            if layer_tokens and not any(
                token.upper() in upper_layer for token in layer_tokens
            ):
                continue
            try:
                radius = float(data.get("radius") or 0.0)
            except (TypeError, ValueError):
                continue
            diameter = 2.0 * radius
            if diameter < minimum_size or diameter > maximum_size:
                continue
            circle_profile = {
                "kind": "circle",
                "width": diameter,
                "depth": diameter,
                "diameter": diameter,
            }
        elif dxf == "LWPOLYLINE":
            if not any(token.upper() in upper_layer for token in layer_tokens):
                continue
            if not data.get("closed"):
                continue
            points = data.get("points")
            if not isinstance(points, Sequence) or len(points) < 4:
                continue
        else:
            continue
        for occurrence in occurrences_by_object.get(object_ref, ()):
            source_bbox = _bbox(occurrence.get("bbox"))
            if source_bbox is None:
                from cdm_ir.primitives.view_collect import geometry_world_bbox

                source_bbox = geometry_world_bbox(
                    source_object, occurrence, geometries, transforms
                )
            if source_bbox is None or not _center_in_bbox(source_bbox, view_bbox):
                continue
            occurrence_matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            if circle_profile is not None:
                profile = dict(circle_profile)
                local_points = []
            else:
                world_points = [_apply_matrix(point, occurrence_matrix) for point in points or ()]
                local_points = [
                    _apply_matrix(point, matrix)
                    for point in world_points
                ] if matrix else []
                profile_points = local_points or world_points
                profile = _rectangular_profile(profile_points)
                if profile is None:
                    profile = _polygon_profile(profile_points)
                if profile is None:
                    continue
                if min(profile["width"], profile["depth"]) < minimum_size:
                    continue
                if max(profile["width"], profile["depth"]) > maximum_size:
                    continue
            profile["unit"] = grid_index.get("unit")
            center_source = (
                (source_bbox[0] + source_bbox[2]) / 2.0,
                (source_bbox[1] + source_bbox[3]) / 2.0,
            )
            center_local = _apply_matrix((*center_source, 0.0), matrix) if matrix else None
            if require_grid_envelope and center_local and not _inside_grid_envelope(center_local, grid_index):
                continue
            handle = str(source_object.get("handle") or "")
            geometry_ref = {
                "source_record_id": _source_record_id(revision_key, handle),
                "occurrence_id": f"occurrence:{occurrence['occurrence_path']}",
                "cad_object_ref": source_object.get("source_id"),
                "geometry_ref": source_object.get("geometry_ref"),
            }
            profile["evidence_refs"] = [
                geometry_ref["source_record_id"],
                geometry_ref["occurrence_id"],
            ]
            result.append(
                {
                    "source_object": source_object,
                    "occurrence": occurrence,
                    "source_bbox": source_bbox,
                    "center_source": center_source,
                    "center_local": center_local,
                    "local_points": local_points,
                    "profile": profile,
                    "geometry_ref": geometry_ref,
                    "coordinate_status": (
                        "resolved_building_local"
                        if center_local is not None
                        else "unresolved_view_transform"
                    ),
                }
            )
    result.sort(
        key=lambda item: (
            _clean(item["center_local"][1]) if item["center_local"] else item["center_source"][1],
            _clean(item["center_local"][0]) if item["center_local"] else item["center_source"][0],
            str(item["occurrence"].get("occurrence_path") or ""),
        )
    )
    return result


def _candidate_id(
    revision_key: str,
    drawing_number: str,
    candidate_kind: str,
    occurrence_path: str,
) -> str:
    kind = candidate_kind.replace("_foundation", "").replace("_", "-")
    return (
        f"candidate-group:{revision_key}:{drawing_number.lower()}:"
        f"{kind}:{_digest(occurrence_path)}"
    )


def _candidate_record(
    *,
    candidate_kind: str,
    raw: Mapping[str, Any],
    member_mark_candidates: Sequence[Mapping[str, Any]],
    recognition_basis: Mapping[str, Any],
    revision_key: str,
    drawing_number: str,
    context: Mapping[str, Any],
    observation: Mapping[str, Any],
    coordinate_frame_ref: str,
    grid_index: Mapping[str, Any],
    label_assignment_ref: str | None = None,
    label_assignment_status: str | None = None,
    edge_lines: Sequence[frames.ViewLine] = (),
    **unused: Any,
) -> dict[str, Any]:
    del unused
    occurrence = raw["occurrence"]
    occurrence_path = str(occurrence["occurrence_path"])
    candidate_id = _candidate_id(
        revision_key,
        drawing_number,
        candidate_kind,
        occurrence_path,
    )
    center_local = raw.get("center_local")
    source_bbox = raw["source_bbox"]
    local_bbox = _points_bbox(raw.get("local_points") or [])
    geometry_ref = dict(raw["geometry_ref"])
    annotation_evidence = [
        ref
        for item in member_mark_candidates
        for ref in item.get("evidence_refs") or []
    ]
    level_scope = dict(observation.get("level_scope") or {})
    completeness = _candidate_completeness(
        candidate_kind,
        member_mark_candidates,
        center_local,
        level_scope,
    )
    parameter_requirements = _parameter_requirements(candidate_kind, level_scope)
    grid_location = _nearest_grid_location(revision_key, center_local, grid_index)
    edge_geom = _line_geometry_refs(edge_lines)
    edge_refs = [
        token
        for line in edge_lines
        for token in frames.line_ref_tokens(line)
    ]
    overlay_refs = overlay_insert_source_refs(
        str(geometry_ref.get("occurrence_id") or ""),
        revision_key,
    )
    evidence_refs = list(
        dict.fromkeys(
            (
                geometry_ref["source_record_id"],
                geometry_ref["occurrence_id"],
                *overlay_refs,
                *edge_refs,
                *annotation_evidence,
            )
        )
    )
    return {
        "schema_version": "0.1.0",
        "object_type": "CandidateGroup",
        "candidate_group_id": candidate_id,
        "revision": 1,
        "candidate_kind": candidate_kind,
        "observation_ref": observation["observation_id"],
        "sheet_ref": context["sheet_id"],
        "view_ref": context["view_id"],
        "view_placement_ref": (
            f"view-placement:{revision_key}:{drawing_number.lower()}:building"
        ),
        "source_coordinate_frame_ref": context["coordinate_frame_ref"],
        "coordinate_frame_ref": (
            coordinate_frame_ref
            if center_local is not None
            else context["coordinate_frame_ref"]
        ),
        "source_bbox": list(source_bbox),
        "bbox": list(local_bbox) if local_bbox else None,
        "center": (
            [_clean(center_local[0]), _clean(center_local[1]), 0.0]
            if center_local is not None
            else [
                _clean(raw["center_source"][0]),
                _clean(raw["center_source"][1]),
                0.0,
            ]
        ),
        "center_local": (
            [_clean(center_local[0]), _clean(center_local[1]), 0.0]
            if center_local is not None
            else None
        ),
        "length_unit": GRID_UNIT if center_local is not None and grid_index.get("unit") == GRID_UNIT else None,
        "geometry_refs": [geometry_ref, *edge_geom],
        "evidence_refs": evidence_refs,
        "profile_candidate": dict(raw["profile"]),
        "member_mark_candidates": [dict(item) for item in member_mark_candidates],
        "label_assignment_ref": label_assignment_ref,
        "label_assignment_status": label_assignment_status,
        "grid_location_candidate": grid_location,
        "level_scope": level_scope,
        "material_candidate": None,
        "recognition_basis": dict(recognition_basis),
        "confidence": {
            "score": None,
            "status": "deterministic_rule_anchored_not_calibrated",
            "geometry": 1.0,
            "coordinate": 1.0 if center_local is not None else None,
            "member_mark": 1.0 if member_mark_candidates else None,
        },
        "geometry_confidence": 1.0,
        "profile_confidence": 1.0,
        "grid_confidence": 1.0 if grid_location.get("status") == "resolved_nearest_grid_intersection" else None,
        "completeness": completeness,
        "parameter_requirements": parameter_requirements,
        "status": "evidence_anchored_candidate",
    }


def _nearest_grid_location(
    revision_key: str,
    center_local: Sequence[float] | None,
    grid_index: Mapping[str, Any],
) -> dict[str, Any]:
    axes = grid_index.get("axes") or {}
    numeric = list(axes.get("numeric") or [])
    letter = list(axes.get("letter") or [])
    if center_local is None or not numeric or not letter or not grid_index.get("grid_system_ref"):
        return {
            "status": "unresolved",
            "grid_system_ref": grid_index.get("grid_system_ref"),
            "axis_refs": [],
            "intersection_ref": None,
            "offset": None,
            "unit": grid_index.get("unit"),
        }
    x, y = float(center_local[0]), float(center_local[1])
    numeric_axis = min(numeric, key=lambda item: abs(x - float(item["position"])))
    letter_axis = min(letter, key=lambda item: abs(y - float(item["position"])))
    return {
        "status": "resolved_nearest_grid_intersection",
        "grid_system_ref": grid_index["grid_system_ref"],
        "axis_refs": [numeric_axis["axis_ref"], letter_axis["axis_ref"]],
        "intersection_ref": grid_intersection_id(
            revision_key,
            str(numeric_axis["label"]),
            str(letter_axis["label"]),
            numeric_axis_ref=str(numeric_axis["axis_ref"]),
            letter_axis_ref=str(letter_axis["axis_ref"]),
        ),
        "offset": {
            "x": _clean(x - float(numeric_axis["position"])),
            "y": _clean(y - float(letter_axis["position"])),
            "z": 0.0,
        },
        "unit": grid_index.get("unit"),
    }


def _view_text_items(
    context: Mapping[str, Any],
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    revision_key: str,
) -> list[dict[str, Any]]:
    """视图内文字基础记录；唯一实现见 primitives.view_collect。"""

    return view_collect.collect_view_text_items(
        context, objects, occurrences_by_object, revision_key
    )


def _scored_label_assignment(
    *,
    raw: Mapping[str, Any],
    marks: Sequence[Mapping[str, Any]],
    maximum_distance: float,
    revision_key: str,
    drawing_number: str,
    context: Mapping[str, Any],
    candidate_kind: str = "column",
    label_role: str = "column_mark",
) -> dict[str, Any]:
    """逐对象最近标签指派（同视图评分制），柱/桩等角色通用。"""

    occurrence_path = str(raw["occurrence"].get("occurrence_path") or "")
    candidate_ref = _candidate_id(
        revision_key,
        drawing_number,
        candidate_kind,
        occurrence_path,
    )
    assignment_id = f"label-assignment:{revision_key}:{drawing_number.lower()}:{_digest(occurrence_path)}"
    geometry_bbox = tuple(raw["source_bbox"])
    geometry_layer = str(raw["source_object"].get("layer_name") or "")
    geometry_parent = str(raw["occurrence"].get("parent_occurrence") or "")
    alternatives = [
        _score_column_label(
            raw=raw,
            mark=mark,
            maximum_distance=maximum_distance,
            geometry_bbox=geometry_bbox,
            geometry_layer=geometry_layer,
            geometry_parent=geometry_parent,
        )
        for mark in marks
        if _distance(raw["center_source"], mark["center"]) <= maximum_distance
    ]
    alternatives.sort(
        key=lambda item: (
            -float(item["score"]),
            float(item["distance"]),
            str(item["occurrence_ref"]),
        )
    )
    chosen: Mapping[str, Any] | None = None
    if alternatives:
        top_score = float(alternatives[0]["score"])
        next_score = float(alternatives[1]["score"]) if len(alternatives) > 1 else None
        if top_score >= 0.45 and (next_score is None or top_score - next_score >= 0.10):
            chosen = alternatives[0]
    status = "chosen" if chosen is not None else "ambiguous"
    if chosen is not None:
        reason_code = "unique_top_score_above_margin"
    elif alternatives:
        reason_code = "multiple_viable_labels_without_unique_score_margin"
    else:
        reason_code = f"no_eligible_{label_role}_in_same_view_distance_window"
    geometry_refs = (
        str(raw["geometry_ref"]["source_record_id"]),
        str(raw["geometry_ref"]["occurrence_id"]),
    )
    evidence_refs = tuple(
        dict.fromkeys(
            (
                *geometry_refs,
                *(
                    ref
                    for alternative in alternatives
                    for ref in alternative["evidence_refs"]
                ),
            )
        )
    )
    return LabelAssignmentObservation(
        assignment_id=assignment_id,
        candidate_group_ref=candidate_ref,
        sheet_ref=str(context["sheet_id"]),
        view_ref=str(context["view_id"]),
        label_role=label_role,
        status=status,
        chosen=chosen,
        alternatives=tuple(alternatives),
        scoring_policy={
            "same_view_required": True,
            "maximum_distance": maximum_distance,
            "weights": {
                "same_view": 0.15,
                "distance": 0.35,
                "containment_or_adjacency": 0.25,
                "block_relation": 0.15,
                "layer_relation": 0.10,
            },
            "minimum_chosen_score": 0.45,
            "minimum_top_margin": 0.10,
        },
        reason_code=reason_code,
        evidence_refs=evidence_refs,
    ).to_record()


def _score_column_label(
    *,
    raw: Mapping[str, Any],
    mark: Mapping[str, Any],
    maximum_distance: float,
    geometry_bbox: tuple[float, float, float, float],
    geometry_layer: str,
    geometry_parent: str,
) -> dict[str, Any]:
    distance = _distance(raw["center_source"], mark["center"])
    distance_score = max(0.0, 1.0 - distance / maximum_distance)
    mark_bbox = tuple(mark["bbox"])
    bbox_gap = _bbox_distance(geometry_bbox, mark_bbox)
    adjacency_distance = max(
        1000.0,
        2.0 * max(float(raw["profile"]["width"]), float(raw["profile"]["depth"])),
    )
    if _inside(mark_bbox, geometry_bbox):
        spatial_relation = "contained"
        spatial_score = 1.0
    elif bbox_gap <= adjacency_distance:
        spatial_relation = "adjacent"
        spatial_score = max(0.5, 1.0 - bbox_gap / (2.0 * adjacency_distance))
    else:
        spatial_relation = "nearby"
        spatial_score = 0.0
    mark_parent = str(mark.get("parent_occurrence_ref") or "")
    if geometry_parent and mark_parent and geometry_parent == mark_parent:
        block_relation = "same_parent_occurrence"
        block_score = 1.0
    else:
        shared_depth = _shared_path_depth(
            str(raw["occurrence"].get("occurrence_path") or ""),
            str(mark.get("occurrence_path") or ""),
        )
        block_relation = "shared_block_path" if shared_depth else "unrelated_block_path"
        block_score = min(0.75, 0.25 * shared_depth)
    mark_layer = str(mark.get("layer_name") or "")
    if geometry_layer and mark_layer and geometry_layer.casefold() == mark_layer.casefold():
        layer_relation = "same_layer"
        layer_score = 1.0
    elif _layer_family(geometry_layer) and _layer_family(geometry_layer) == _layer_family(mark_layer):
        layer_relation = "shared_layer_family"
        layer_score = 0.5
    else:
        layer_relation = "different_layer"
        layer_score = 0.0
    score = round(
        0.15
        + 0.35 * distance_score
        + 0.25 * spatial_score
        + 0.15 * block_score
        + 0.10 * layer_score,
        6,
    )
    return {
        "label_ref": f"label-candidate:{_digest(str(mark['occurrence_id']))}",
        "value": mark["value"],
        "source_record_ref": mark["source_record_id"],
        "occurrence_ref": mark["occurrence_id"],
        "cad_object_ref": mark.get("cad_object_ref"),
        "view_ref": mark.get("view_ref"),
        "bbox": list(mark_bbox),
        "center": [_clean(mark["center"][0]), _clean(mark["center"][1])],
        "layer_name": mark_layer or None,
        "parent_occurrence_ref": mark.get("parent_occurrence_ref"),
        "distance": round(distance, 3),
        "spatial_relation": spatial_relation,
        "block_relation": block_relation,
        "layer_relation": layer_relation,
        "score": score,
        "score_components": {
            "same_view": 1.0,
            "distance": round(distance_score, 6),
            "containment_or_adjacency": round(spatial_score, 6),
            "block_relation": round(block_score, 6),
            "layer_relation": round(layer_score, 6),
        },
        "evidence_refs": [mark["source_record_id"], mark["occurrence_id"]],
    }


def _text_candidate(
    item: Mapping[str, Any],
    *,
    role: str,
    basis: str,
) -> dict[str, Any]:
    return {
        "value": item["value"],
        "role": role,
        "basis": basis,
        "confidence": 1.0,
        "evidence_refs": [item["source_record_id"], item["occurrence_id"]],
    }


def _nearest_text(
    point: Sequence[float],
    items: Sequence[Mapping[str, Any]],
    maximum_distance: float,
) -> Mapping[str, Any] | None:
    if not items:
        return None
    selected = min(items, key=lambda item: _distance(point, item["center"]))
    return selected if _distance(point, selected["center"]) <= maximum_distance else None


def _collapse_collinear_ring(
    points: Sequence[Sequence[float]],
    *,
    turn_tol: float = 0.02,
) -> list[tuple[float, float]]:
    """Drop closing duplicates and intermediate vertices that do not turn.

    A 5-vertex closed rectangle with one extra collinear edge vertex becomes
    4 corners. A true L-cap (six non-collinear corners) is unchanged.
    """

    cleaned = [(float(point[0]), float(point[1])) for point in points]
    if len(cleaned) > 1 and _distance(cleaned[0], cleaned[-1]) <= 1e-6:
        cleaned.pop()
    distinct: list[tuple[float, float]] = []
    for point in cleaned:
        if distinct and _distance(distinct[-1], point) <= 1e-6:
            continue
        distinct.append(point)
    if len(distinct) >= 2 and _distance(distinct[0], distinct[-1]) <= 1e-6:
        distinct.pop()
    if len(distinct) < 3:
        return distinct
    while True:
        kept: list[tuple[float, float]] = []
        count = len(distinct)
        for index in range(count):
            prev = distinct[(index - 1) % count]
            current = distinct[index]
            nxt = distinct[(index + 1) % count]
            first = (current[0] - prev[0], current[1] - prev[1])
            second = (nxt[0] - current[0], nxt[1] - current[1])
            length_first = math.hypot(first[0], first[1])
            length_second = math.hypot(second[0], second[1])
            if length_first <= 1e-6 or length_second <= 1e-6:
                continue
            sine = abs(first[0] * second[1] - first[1] * second[0]) / (
                length_first * length_second
            )
            if sine <= turn_tol:
                continue
            kept.append(current)
        if len(kept) == len(distinct):
            return distinct
        distinct = kept
        if len(distinct) < 3:
            return distinct


def _rectangular_profile(points: Sequence[Sequence[float]]) -> dict[str, Any] | None:
    cleaned = _collapse_collinear_ring(points)
    if len(cleaned) != 4:
        return None
    edges = [
        (cleaned[(index + 1) % 4][0] - cleaned[index][0], cleaned[(index + 1) % 4][1] - cleaned[index][1])
        for index in range(4)
    ]
    lengths = [math.hypot(edge[0], edge[1]) for edge in edges]
    if min(lengths) <= 1e-6:
        return None
    for index in range(4):
        first = edges[index]
        second = edges[(index + 1) % 4]
        cosine = abs((first[0] * second[0] + first[1] * second[1]) / (lengths[index] * lengths[(index + 1) % 4]))
        if cosine > 0.02:
            return None
    bounds = _points_bbox(cleaned)
    if bounds is None:
        return None
    width = bounds[2] - bounds[0]
    depth = bounds[3] - bounds[1]
    if width <= 1e-6 or depth <= 1e-6:
        width = (lengths[0] + lengths[2]) / 2.0
        depth = (lengths[1] + lengths[3]) / 2.0
    width = _clean(width)
    depth = _clean(depth)
    return {
        "kind": "square" if abs(width - depth) <= max(width, depth) * 0.01 else "rectangle",
        "width": width,
        "depth": depth,
        "diameter": None,
        "unit": GRID_UNIT,
        "basis": "closed_polyline_geometry_transformed_to_detected_building_grid",
    }


def _polygon_profile(points: Sequence[Sequence[float]]) -> dict[str, Any] | None:
    """Closed non-rectangular ring → honest polygon profile (L-cap typically 6 verts)."""

    distinct = _collapse_collinear_ring(points)
    if len(distinct) < 6:
        return None
    if _polygon_self_intersects(distinct):
        return None
    bounds = _points_bbox(distinct)
    if bounds is None:
        return None
    width = _clean(bounds[2] - bounds[0])
    depth = _clean(bounds[3] - bounds[1])
    if width <= 1e-6 or depth <= 1e-6:
        return None
    return {
        "kind": "polygon",
        "width": width,
        "depth": depth,
        "diameter": None,
        "vertices": [[_clean(point[0]), _clean(point[1])] for point in distinct],
        "unit": GRID_UNIT,
        "basis": "closed_polyline_geometry_transformed_to_detected_building_grid",
    }


def _polygon_self_intersects(points: Sequence[tuple[float, float]]) -> bool:
    """Easy proper-crossing test; leftover degeneracy is left to L7 meshing."""

    count = len(points)

    def orient(
        origin: tuple[float, float],
        first: tuple[float, float],
        second: tuple[float, float],
    ) -> float:
        return (first[0] - origin[0]) * (second[1] - origin[1]) - (
            first[1] - origin[1]
        ) * (second[0] - origin[0])

    for index in range(count):
        start_a = points[index]
        end_a = points[(index + 1) % count]
        for other in range(index + 2, count):
            if index == 0 and other == count - 1:
                continue
            start_b = points[other]
            end_b = points[(other + 1) % count]
            first = orient(start_a, end_a, start_b)
            second = orient(start_a, end_a, end_b)
            third = orient(start_b, end_b, start_a)
            fourth = orient(start_b, end_b, end_a)
            if (first > 0.0 and second < 0.0 or first < 0.0 and second > 0.0) and (
                third > 0.0 and fourth < 0.0 or third < 0.0 and fourth > 0.0
            ):
                return True
    return False


def _line_style_by_handle(objects: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """实体线型优先，否则看图层默认线型。只给规则提供画法分类，不按图层认板。"""

    layers = {
        str(item.get("source_id") or ""): item
        for item in objects
        if item.get("dxf") == "LAYER" and item.get("source_id")
    }
    ltypes = {
        str(item.get("source_id") or ""): item
        for item in objects
        if item.get("dxf") == "LTYPE" and item.get("source_id")
    }
    styles: dict[str, str] = {}
    for item in objects:
        handle = str(item.get("handle") or "")
        if not handle or item.get("dxf") not in {"LINE", "LWPOLYLINE", "POLYLINE"}:
            continue
        layer = layers.get(str(item.get("layer_ref") or ""), {})
        ltype = ltypes.get(
            str(item.get("linetype_ref") or layer.get("linetype_ref") or ""),
            {},
        )
        styles[handle] = (
            "dashed"
            if slab_rule.stroke_kind(
                ltype.get("name"),
                (ltype.get("attributes") or {}).get("description"),
                item.get("layer_name"),
                layer.get("name"),
            )
            else "solid"
        )
    return styles


def _beam_runs_around_cell(
    cell: Any,
    runs: Sequence[frames.BeamRun],
    *,
    tol: float = 400.0,
) -> list[frames.BeamRun]:
    """板铺在梁上：与四边贴近的梁中线，只作证据，不用来发明无号板。"""

    nearby: list[frames.BeamRun] = []
    for run in runs:
        if run.orientation == "h":
            if min(abs(run.center - cell.y0), abs(run.center - cell.y1)) > tol:
                continue
            if run.extent[1] < cell.x0 - tol or run.extent[0] > cell.x1 + tol:
                continue
        else:
            if min(abs(run.center - cell.x0), abs(run.center - cell.x1)) > tol:
                continue
            if run.extent[1] < cell.y0 - tol or run.extent[0] > cell.y1 + tol:
                continue
        nearby.append(run)
    return nearby


def _offset_view_lines(
    lines: Sequence[frames.ViewLine],
    offset: Sequence[float],
) -> list[frames.ViewLine]:
    dx, dy = float(offset[0]), float(offset[1])
    return [
        frames.ViewLine(
            handle=line.handle,
            layer_leaf=line.layer_leaf,
            start=(line.start[0] - dx, line.start[1] - dy),
            end=(line.end[0] - dx, line.end[1] - dy),
            source_record_id=line.source_record_id,
            occurrence_id=line.occurrence_id,
            cad_object_ref=line.cad_object_ref,
            geometry_ref=line.geometry_ref,
            points=tuple((point[0] - dx, point[1] - dy) for point in line.points),
        )
        for line in lines
    ]


def _localize_text_items(
    text_items: Sequence[dict[str, Any]],
    matrix: Any,
) -> None:
    for item in text_items:
        if matrix is not None:
            transformed = _apply_matrix((*item["center"], 0.0), matrix)
            item["center_local"] = (transformed[0], transformed[1])
        else:
            item["center_local"] = tuple(item["center"])


def _filter_plan_pingfa(
    groups: Sequence[frames.PingfaGroup],
    declarations: Mapping[str, Mapping[str, Any]],
    grid_index: Mapping[str, Any],
    detail_centers: Sequence[Sequence[float]],
) -> tuple[list[frames.PingfaGroup], dict[str, Mapping[str, Any]]]:
    kept: list[frames.PingfaGroup] = []
    for group in groups:
        center = (
            0.5 * (group.bbox[0] + group.bbox[2]),
            0.5 * (group.bbox[1] + group.bbox[3]),
        )
        if not frames.annotation_in_plan_envelope(center, grid_index):
            continue
        if frames.near_off_plan_detail(center, detail_centers):
            continue
        kept.append(group)
    usable = {group.mark for group in kept if group.role == "concentrated"}
    return kept, {
        mark: declaration
        for mark, declaration in declarations.items()
        if mark in usable
    }


def _inside_grid_envelope(
    center_local: Sequence[float],
    grid_index: Mapping[str, Any],
) -> bool:
    axes = grid_index.get("axes") or {}
    numeric = list(axes.get("numeric") or [])
    letter = list(axes.get("letter") or [])
    if not numeric or not letter:
        return True
    x_positions = [float(item["position"]) for item in numeric]
    y_positions = [float(item["position"]) for item in letter]
    span = max(max(x_positions) - min(x_positions), max(y_positions) - min(y_positions))
    margin = max(1000.0, 0.08 * span)
    return (
        min(x_positions) - margin <= float(center_local[0]) <= max(x_positions) + margin
        and min(y_positions) - margin <= float(center_local[1]) <= max(y_positions) + margin
    )


def _candidate_completeness(
    candidate_kind: str,
    marks: Sequence[Mapping[str, Any]],
    center_local: Sequence[float] | None,
    level_scope: Mapping[str, Any],
) -> dict[str, str]:
    mark_status = "complete" if marks else "missing"
    vertical = "complete" if level_scope.get("status") == "resolved" and candidate_kind == "column" else "missing"
    return {
        "source_geometry": "complete",
        "profile": "complete",
        "plan_coordinate": "complete" if center_local is not None else "missing",
        "grid_location": "complete" if center_local is not None else "missing",
        "member_mark": mark_status,
        "level_scope": "complete" if level_scope.get("status") == "resolved" else "missing",
        "material": "missing",
        "vertical_parameters": vertical,
    }


def _parameter_requirements(
    candidate_kind: str,
    level_scope: Mapping[str, Any],
) -> dict[str, Any]:
    if candidate_kind == "pile":
        required = ["head_elevation", "toe_elevation_or_length"]
    elif candidate_kind == "pile_cap_foundation":
        required = ["elevation", "vertical_thickness"]
    else:
        required = ["bottom_elevation", "top_elevation"]
    return {
        "required_for_true_3d": required,
        "missing": required if level_scope.get("status") != "resolved" or candidate_kind != "column" else [],
        "status": "parameters_incomplete" if candidate_kind in {"pile", "pile_cap_foundation"} else "scope_dependent",
    }


def _apply_matrix(point: Sequence[float], matrix: Any) -> tuple[float, float, float]:
    values = [float(point[0]), float(point[1]), float(point[2]) if len(point) > 2 else 0.0, 1.0]
    if not isinstance(matrix, Sequence) or len(matrix) < 4:
        return values[0], values[1], values[2]
    result = [sum(float(matrix[row][column]) * values[column] for column in range(4)) for row in range(3)]
    return result[0], result[1], result[2]


def _points_bbox(points: Sequence[Sequence[float]]) -> tuple[float, float, float, float] | None:
    if not points:
        return None
    return (
        _clean(min(float(point[0]) for point in points)),
        _clean(min(float(point[1]) for point in points)),
        _clean(max(float(point[0]) for point in points)),
        _clean(max(float(point[1]) for point in points)),
    )


def _bbox(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 4:
        return None
    try:
        return tuple(float(item) for item in value)  # type: ignore[return-value]
    except (TypeError, ValueError):
        return None


def _center_in_bbox(
    inner: tuple[float, float, float, float],
    outer: tuple[float, float, float, float],
) -> bool:
    center_x = (inner[0] + inner[2]) / 2.0
    center_y = (inner[1] + inner[3]) / 2.0
    return outer[0] <= center_x <= outer[2] and outer[1] <= center_y <= outer[3]


def _inside(
    inner: tuple[float, float, float, float],
    outer: tuple[float, float, float, float],
) -> bool:
    return inner[0] >= outer[0] and inner[1] >= outer[1] and inner[2] <= outer[2] and inner[3] <= outer[3]


def _occurrences_with_raw_bboxes(cad_ir_path: Path) -> list[dict[str, Any]]:
    from cdm_ir.disciplines.common.cad_ir_view import supplement_occurrence_bboxes

    from cdm_ir.primitives.view_collect import (
        CURVE_BBOX_DXF,
        fill_missing_occurrence_bboxes,
    )

    objects = [dict(item) for item in _read_jsonl(cad_ir_path / "objects.jsonl")]
    geometries = {
        str(item["geometry_id"]): item
        for item in _read_jsonl(cad_ir_path / "geometries.jsonl")
        if item.get("geometry_id")
    }
    transforms = {
        str(item["transform_id"]): item.get("matrix")
        for item in _read_jsonl(cad_ir_path / "transforms.jsonl")
        if item.get("transform_id")
    }
    occurrences = [dict(item) for item in _read_jsonl(cad_ir_path / "occurrences.jsonl")]
    filled = supplement_occurrence_bboxes(
        occurrences,
        cad_ir_root=cad_ir_path,
        use_raw=True,
    )
    return fill_missing_occurrence_bboxes(
        filled,
        objects=objects,
        geometries=geometries,
        transforms=transforms,
        dxf_allow=CURVE_BBOX_DXF,
    )


def _distance(first: Sequence[float], second: Sequence[float]) -> float:
    return math.hypot(float(first[0]) - float(second[0]), float(first[1]) - float(second[1]))


def _bbox_distance(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> float:
    gap_x = max(first[0] - second[2], second[0] - first[2], 0.0)
    gap_y = max(first[1] - second[3], second[1] - first[3], 0.0)
    return math.hypot(gap_x, gap_y)


def _shared_path_depth(first: str, second: str) -> int:
    depth = 0
    for left, right in zip(first.split("/"), second.split("/")):
        if left != right:
            break
        depth += 1
    return depth


def _layer_family(layer_name: str) -> str:
    name = str(layer_name or "")
    if "$" in name:
        name = name.rsplit("$", 1)[-1]
    parts = [part for part in name.split("-") if part]
    return "-".join(parts[:2]).casefold() if parts else ""


def _clean(value: float) -> float:
    nearest_integer = round(value)
    if abs(value - nearest_integer) <= 0.02:
        return float(nearest_integer)
    return round(value, 3)


def _source_record_id(revision_key: str, handle: str) -> str:
    return f"source-record:libredwg:{revision_key}:{handle}"


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    iter_jsonl_strict as _read_jsonl,
    write_jsonl as _write_jsonl,
)

from cdm_ir.disciplines.structure.extractors.beam import (  # noqa: E402
    _beam_candidate_record,
    _beam_candidates,
)
from cdm_ir.disciplines.structure.extractors.column import (  # noqa: E402
    _attach_column_section_overlays,
    _column_candidates,
)
from cdm_ir.disciplines.structure.extractors.slab import (  # noqa: E402
    _slab_candidate_record,
    _slab_candidates,
)
from cdm_ir.disciplines.structure.extractors.wall_band import (  # noqa: E402
    _wall_candidates,
)
