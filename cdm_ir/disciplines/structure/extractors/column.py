"""柱提取器：闭合轮廓 + 柱号对象端绑定（图例变体仍走 symbol_variants）。

无对象端则无号段；跨页 KZ 走裁决，不在本器就近打分。
"""

from __future__ import annotations

from typing import Any, Mapping

from cdm_ir.disciplines.structure.extractors.beam import (
    is_plan_member_line,
    lines_on_rect_boundary,
)
from cdm_ir.spatial.axis_geometry import collect_column_section_overlay_refs

MANIFEST = {
    "id": "column_extractor",
    "title": "柱身份提取器",
    "discipline": "structure",
    "grammar_layer": "gb_linework",
    "grammar_layers": ("gb_linework", "discipline_notation"),
    "depends_on": ("annotation_extractor", "axis_extractor"),
    "consumes": ("annotation_extractor", "axis_extractor"),
    "emits": "column",
    "emits_artifact": "candidate_kind=column",
    "code_paths": (
        "cdm_ir/disciplines/structure/extractors/column.py",
        "cdm_ir/disciplines/structure/extractors/column_projection.py",
    ),
    "overlay": "column_overlay_items",
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "_column_candidates",
}


def project_candidate(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Project one detected column into the review/indexing object contract."""

    from cdm_ir.disciplines.structure.extractors.column_projection import (
        project_column_candidate,
    )

    return project_column_candidate(candidate)


def _column_candidates(
    **inputs: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    from cdm_ir.observations import candidates as _c
    _closed_profile_candidates = _c._closed_profile_candidates
    _view_text_items = _c._view_text_items
    COLUMN_MARK_RE = _c.COLUMN_MARK_RE
    _view_matrix = _c._view_matrix
    _view_lines = _c._view_lines
    _annotation_indicator_layer = _c._annotation_indicator_layer
    _bind_annotations_to_polygon_hosts = _c._bind_annotations_to_polygon_hosts
    _points_bbox = _c._points_bbox
    _candidate_record = _c._candidate_record
    _text_candidate = _c._text_candidate

    raw = _closed_profile_candidates(
        layer_tokens=("COLU", "COLUMN", "柱", "BRIK"),
        minimum_size=150.0,
        maximum_size=2500.0,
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
    marks = [item for item in text_items if COLUMN_MARK_RE.fullmatch(item["value"])]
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
        marks=marks,
        leaders=leaders,
        hosts=raw,
        matrix=matrix,
    )
    member_lines = _view_lines(
        context=inputs["context"],
        revision_key=inputs["revision_key"],
        objects=inputs["objects"],
        occurrences_by_object=inputs["occurrences_by_object"],
        geometries=inputs["geometries"],
        transforms=inputs["transforms"],
        layer_predicate=is_plan_member_line,
        matrix=matrix,
        include_open_polylines=True,
    )
    result: list[dict[str, Any]] = []
    assignments: list[dict[str, Any]] = []
    for item in raw:
        edge_lines = lines_on_rect_boundary(
            _points_bbox(item.get("local_points") or []) or (),
            member_lines,
        )
        hosted = host_assignments.get(id(item))
        if hosted is not None and hosted[1] is not None:
            mark, leader = hosted
            result.append(
                _candidate_record(
                    candidate_kind="column",
                    raw=item,
                    member_mark_candidates=[
                        {
                            "value": mark["value"],
                            "role": "column_mark",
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
                    ],
                    recognition_basis={
                        "method": "view_layer_closed_profile_and_annotation_indicator",
                        "layer_tokens": ["COLU", "COLUMN", "柱"],
                        "member_mark_basis": "annotation_indicator_path",
                        "fixed_handle_seed_used": False,
                    },
                    edge_lines=edge_lines,
                    **inputs,
                )
            )
            continue
        inside = hosted[0] if hosted is not None and hosted[1] is None else None
        if inside is not None:
            result.append(
                _candidate_record(
                    candidate_kind="column",
                    raw=item,
                    member_mark_candidates=[
                        _text_candidate(
                            inside,
                            role="column_mark",
                            basis="annotation_contains",
                        )
                    ],
                    recognition_basis={
                        "method": "view_layer_closed_profile_and_annotation_contains",
                        "layer_tokens": ["COLU", "COLUMN", "柱"],
                        "member_mark_basis": "annotation_contains",
                        "fixed_handle_seed_used": False,
                    },
                    edge_lines=edge_lines,
                    **inputs,
                )
            )
            continue
        result.append(
            _candidate_record(
                candidate_kind="column",
                raw=item,
                member_mark_candidates=[],
                label_assignment_ref=None,
                label_assignment_status=None,
                recognition_basis={
                    "method": "view_layer_closed_profile_unlabeled_no_object_end",
                    "layer_tokens": ["COLU", "COLUMN", "柱"],
                    "member_mark_basis": "unlabeled_no_object_end",
                    "fixed_handle_seed_used": False,
                },
                edge_lines=edge_lines,
                **inputs,
            )
        )
    _attach_column_section_overlays(result, inputs)
    return result, assignments


def _attach_column_section_overlays(
    candidates: list[dict[str, Any]],
    inputs: Mapping[str, Any],
) -> None:
    """把同截面柱阵列包装 INSERT 挂到已有柱候选。不新开组。"""

    if not candidates:
        return
    sizes: list[tuple[float, float]] = []
    for record in candidates:
        profile = record.get("profile_candidate") or {}
        width = profile.get("width")
        depth = profile.get("depth")
        if width is None or depth is None:
            continue
        sizes.append((float(width), float(depth)))
    refs = collect_column_section_overlay_refs(
        inputs.get("objects") or (),
        inputs.get("geometries") or {},
        revision_key=str(inputs.get("revision_key") or ""),
        matching_sizes=sizes,
    )
    if not refs:
        return
    for record in candidates:
        record["evidence_refs"] = list(
            dict.fromkeys((*(record.get("evidence_refs") or ()), *refs))
        )


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[Any]:
    """给效果展示器：每根已提取柱一个世界坐标矩形。不交柱号。"""

    from cdm_ir.disciplines.structure.extractors.preview import column_preview_geometry

    return column_preview_geometry(observation, sheet=sheet)
