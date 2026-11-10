"""Data-driven structural grid discovery and cross-view placement resolution."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.source.tch_dimension import decode_dimension2_records
from cdm_ir.source.tch_north import decode_north_thumbs
from cdm_ir.spatial.axis_consensus import geometry_for_slot
from cdm_ir.spatial.axis_geometry import affine_transform as _affine_transform, view_basis as _view_basis
from cdm_ir.spatial.axis_merge import (
    merge_local_and_consensus,
    page_has_local_grid,
    run_cross_sheet_consensus,
)
from cdm_ir.spatial.axis_geometry import (
    bbox as _bbox,
    source_record_id as _source_record_id,
)
from cdm_ir.spatial.axis_dimension import (
    corroborate_with_dimension_assembly,
    load_dimension_assembly,
    merge_dimension_corroboration,
)
from cdm_ir.spatial.axis_labels import (
    EVIDENCE_RANK,
    EVIDENCED_DIRECT as EVIDENCED_DIRECT_LABEL_STATUS,
    TCH_LABEL_MATCH_TOLERANCE_MM,
    TchLabelCache,
    collect_slot_labels,
    merge_label_upgrades as _merge_label_upgrades,
    propagate_cross_sheet_labels,
    tch_drawingindex_label_upgrades,
    verified_family_labels as _verified_family_labels,
)


SCHEMA_VERSION = "0.1.0"
GRID_UNIT = "mm"
PLAN_VIEW_TYPES = {
    "pile_plan",
    "pile_cap_plan",
    "column_plan",
    "beam_plan",
    "slab_plan",
}


def grid_system_id(revision_key: str) -> str:
    return f"grid-system:{revision_key}:primary"


def grid_axis_id(
    revision_key: str,
    label: str,
    *,
    axis_family: str | None = None,
    position: float | None = None,
) -> str:
    """Return a stable axis ID without treating a label as globally unique.

    Repeated source labels are legal (and do occur in the competition
    drawing), so graph axes include their family and resolved position in the
    identity.  The optional arguments keep the helper usable for ground facts
    that have not yet resolved geometry.
    """

    family = str(axis_family or "unresolved").strip().lower()
    normalized_label = str(label).strip().casefold()
    normalized_position = _clean(float(position)) if position is not None else None
    digest = _identity_digest(family, normalized_label, normalized_position)
    return f"grid-axis:{revision_key}:{family}:{normalized_label}:{digest}"


def grid_intersection_id(
    revision_key: str,
    numeric_label: str,
    letter_label: str,
    *,
    numeric_axis_ref: str | None = None,
    letter_axis_ref: str | None = None,
) -> str:
    """Return a stable intersection ID derived from the two axis identities."""

    numeric = str(numeric_label).strip().casefold()
    letter = str(letter_label).strip().casefold()
    digest = _identity_digest(
        str(numeric_axis_ref or numeric),
        str(letter_axis_ref or letter),
    )
    return f"grid-intersection:{revision_key}:{numeric}-{letter}:{digest}"


def build_grid_graph(
    *,
    revision_key: str,
    building_ref: str,
    building_name: str,
    coordinate_frame_ref: str,
    contexts: Sequence[Mapping[str, Any]],
    cad_ir_root: str | Path,
    raw_libredwg_path: str | Path | None = None,
    precomputed_detections: Sequence[Mapping[str, Any]] | None = None,
    dimension_extraction_dir: str | Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Discover a repeated orthogonal grid and solve each View placement.

    Fixed handles, axis positions, and View origins are deliberately excluded.
    Axis labels come from nearby text when present; otherwise stable spatial
    ordering creates explicitly provisional labels.  When a raw libredwg
    export is supplied, TCH_AXIS_LABEL private payloads are decoded and, only
    after the decoded labels and spacings cross-validate against the detected
    axis geometry, labels are upgraded to ``evidenced_direct``.
    """

    cad_ir_path = Path(cad_ir_root).expanduser().resolve()
    objects = list(_read_jsonl(cad_ir_path / "objects.jsonl"))
    occurrences = list(_read_jsonl(cad_ir_path / "occurrences.jsonl"))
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

    from cdm_ir.spatial.axis_extractor import extract_sheet_axes

    plan_contexts = [
        context
        for context in contexts
        if str(context.get("view_type") or "") in PLAN_VIEW_TYPES
        and _bbox(context.get("bbox")) is not None
    ]
    tch_cache = TchLabelCache(raw_libredwg_path)
    detections: list[dict[str, Any]] = []
    if precomputed_detections is not None:
        detections = [dict(item) for item in precomputed_detections]
    else:
        for context in plan_contexts:
            detection = extract_sheet_axes(
                context,
                revision_key=revision_key,
                objects=objects,
                objects_by_ref=objects_by_ref,
                occurrences=occurrences,
                geometries=geometries,
                transforms=transforms,
                tch_cache=tch_cache,
            )
            if detection is not None:
                detections.append(detection)

    unresolved_solutions = {
        str(context["drawing_number"]): {
            "status": "unresolved_grid_geometry",
            "transform": None,
            "evidence_refs": [],
        }
        for context in plan_contexts
    }
    if not detections:
        return [], [], {
            "grid_system_ref": None,
            "unit": None,
            "axes": {"numeric": [], "letter": []},
            "intersections": {},
            "view_solutions": unresolved_solutions,
            "status": "unresolved",
        }

    consensus = run_cross_sheet_consensus(detections)
    if consensus.get("status") == "resolved":
        reference_x = list(consensus.get("reference_x") or [])
        reference_y = list(consensus.get("reference_y") or [])
        unit_status, unit_basis = _infer_grid_unit(reference_x, reference_y, plan_contexts)
    elif any(page_has_local_grid(item) for item in detections):
        local = max(
            (item for item in detections if page_has_local_grid(item)),
            key=lambda item: (
                item.get("observed_label_count") or 0,
                len(item.get("numeric_axes") or []) + len(item.get("letter_axes") or []),
            ),
        )
        local_basis = _view_basis(local)
        if local_basis is None:
            return [], [], {
                "grid_system_ref": None,
                "unit": None,
                "axes": {"numeric": [], "letter": []},
                "intersections": {},
                "view_solutions": unresolved_solutions,
                "status": "unresolved",
            }
        reference_x = list(local_basis["x_positions"])
        reference_y = list(local_basis["y_positions"])
        unit_status, unit_basis = _infer_grid_unit(reference_x, reference_y, plan_contexts)
    else:
        return [], [], {
            "grid_system_ref": None,
            "unit": None,
            "axes": {"numeric": [], "letter": []},
            "intersections": {},
            "view_solutions": unresolved_solutions,
            "status": "unresolved",
        }

    topology = (len(reference_x), len(reference_y))
    consensus_on = consensus.get("status") == "resolved"
    assembly = merge_local_and_consensus(
        detections,
        unit_status=unit_status,
        unit_basis=unit_basis,
        grid_ref=grid_system_id(revision_key),
    )
    view_solutions = dict(unresolved_solutions)
    fitted_detections: list[dict[str, Any]] = []
    local_only: list[tuple[str, dict[str, Any]]] = []
    for key, page in (assembly.get("aligned") or {}).items():
        view = (assembly.get("views") or {}).get(key) or {}
        # view_solutions stays keyed by drawing number: that is the page key the
        # observation and candidate layers look up with.
        drawing = str(page.get("drawing_number") or key)
        status = str(view.get("status") or "")
        if status.startswith("no_"):
            continue
        if status in {"resolved", "resolved_subset", "resolved_inherited"}:
            transform = page.get("view_transform")
            if transform is None:
                continue
            view_solutions[drawing] = {
                "status": (
                    "resolved_from_inherited_grid"
                    if status in {"resolved_subset", "resolved_inherited"}
                    else "resolved_from_detected_shared_grid"
                ),
                "transform": transform,
                "evidence_refs": page.get("evidence_refs") or [],
                "numeric_axis_geometry": page["numeric_axes"],
                "letter_axis_geometry": page["letter_axes"],
                "recognition_basis": page.get("recognition_basis") or {},
            }
            fitted_detections.append(page)
            continue
        if status == "resolved_local":
            local_only.append((drawing, page))

    resolved_detections: list[dict[str, Any]] = []
    if consensus_on and fitted_detections:
        resolved_detections = fitted_detections
        for drawing, page in local_only:
            _place_local_view(
                view_solutions,
                drawing,
                page,
                unit_status=unit_status,
                unit_basis=unit_basis,
                grid_ref=grid_system_id(revision_key),
            )
    elif local_only:
        drawing, page = max(
            local_only,
            key=lambda item: (
                item[1].get("observed_label_count") or 0,
                len(item[1].get("numeric_axes") or [])
                + len(item[1].get("letter_axes") or []),
            ),
        )
        if _place_local_view(
            view_solutions,
            drawing,
            page,
            unit_status=unit_status,
            unit_basis=unit_basis,
            grid_ref=grid_system_id(revision_key),
        ):
            resolved_detections = [page]
            local_basis = _view_basis(page)
            if local_basis is not None:
                reference_x = list(local_basis["x_positions"])
                reference_y = list(local_basis["y_positions"])
                topology = (len(reference_x), len(reference_y))

    if not resolved_detections:
        return [], [], {
            "grid_system_ref": None,
            "unit": None,
            "axes": {"numeric": [], "letter": []},
            "intersections": {},
            "view_solutions": view_solutions,
            "status": "unresolved",
        }

    if consensus_on:
        donor = collect_slot_labels(
            resolved_detections,
            numeric_slots=len(reference_x),
            letter_slots=len(reference_y),
        )
        for item in resolved_detections:
            propagate_cross_sheet_labels(donor, item)

    numeric_labels, numeric_label_status = _consensus_labels(
        resolved_detections,
        "numeric_axes",
        fallback_kind="numeric",
        slot_count=len(reference_x),
    )
    letter_labels, letter_label_status = _consensus_labels(
        resolved_detections,
        "letter_axes",
        fallback_kind="letter",
        slot_count=len(reference_y),
    )
    tch_upgrades: dict[str, dict[str, Any]] = {}

    system_ref = grid_system_id(revision_key)
    numeric_axis_index = [
        {
            "label": label,
            "axis_ref": grid_axis_id(
                revision_key,
                label,
                axis_family="numeric",
                position=_clean(reference_x[index]),
            ),
            "position": _clean(reference_x[index]),
        }
        for index, label in enumerate(numeric_labels)
    ]
    letter_axis_index = [
        {
            "label": label,
            "axis_ref": grid_axis_id(
                revision_key,
                label,
                axis_family="letter",
                position=_clean(reference_y[index]),
            ),
            "position": _clean(reference_y[index]),
        }
        for index, label in enumerate(letter_labels)
    ]
    all_evidence_refs = tuple(
        dict.fromkeys(
            (
                *(
                    ref
                    for detection in resolved_detections
                    for ref in detection["evidence_refs"]
                ),
                *(
                    ref
                    for upgrade in tch_upgrades.values()
                    for ref in upgrade["evidence_refs"]
                ),
            )
        )
    )
    intersection_refs = [
        grid_intersection_id(
            revision_key,
            numeric["label"],
            letter["label"],
            numeric_axis_ref=numeric["axis_ref"],
            letter_axis_ref=letter["axis_ref"],
        )
        for letter in letter_axis_index
        for numeric in numeric_axis_index
    ]
    records: list[dict[str, Any]] = [
        {
            "schema_version": SCHEMA_VERSION,
            "object_type": "GridSystem",
            "grid_system_id": system_ref,
            "revision": 1,
            "name": f"{building_name}共享结构轴网",
            "building_ref": building_ref,
            "coordinate_frame_ref": coordinate_frame_ref,
            "axis_refs": [
                *(item["axis_ref"] for item in numeric_axis_index),
                *(item["axis_ref"] for item in letter_axis_index),
            ],
            "intersection_refs": intersection_refs,
            "length_unit": GRID_UNIT if unit_status == "resolved" else None,
            "orthogonal": True,
            "source_views": [item["drawing_number"] for item in resolved_detections],
            "status": "resolved_from_detected_repeated_grid",
            "resolution_basis": {
                "method": (
                    "cross_sheet_spacing_consensus"
                    if consensus_on
                    else "local_page_grid"
                ),
                "fixed_handle_seed_used": False,
                "fixed_coordinate_seed_used": False,
                "dominant_topology": {
                    "numeric_axis_count": topology[0],
                    "letter_axis_count": topology[1],
                },
                "resolved_view_count": len(resolved_detections),
                "numeric_label_status": numeric_label_status,
                "letter_label_status": letter_label_status,
                "unit_status": unit_status,
                "unit_basis": unit_basis,
                "axis_label_evidence": {
                    family: upgrade["basis"]
                    for family, upgrade in tch_upgrades.items()
                },
            },
            "evidence_refs": list(all_evidence_refs),
        }
    ]

    for family, axes, label_status in (
        ("numeric", numeric_axis_index, numeric_label_status),
        ("letter", letter_axis_index, letter_label_status),
    ):
        family_upgrade = tch_upgrades.get(family)
        for index, axis in enumerate(axes):
            geometry_refs = [
                axis["geometry_ref"]
                for axis in geometry_for_slot(resolved_detections, family, index)
                if axis.get("geometry_ref")
            ]
            evidence_refs = [item["source_record_id"] for item in geometry_refs]
            if family_upgrade is not None:
                evidence_refs.extend(family_upgrade["evidence_refs"])
            records.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "object_type": "GridAxis",
                    "grid_axis_id": axis["axis_ref"],
                    "revision": 1,
                    "grid_system_ref": system_ref,
                    "label": axis["label"],
                    "label_status": label_status,
                    "axis_family": family,
                    "fixed_coordinate": "x" if family == "numeric" else "y",
                    "position": axis["position"],
                    "direction": [0.0, 1.0, 0.0] if family == "numeric" else [1.0, 0.0, 0.0],
                    "unit": GRID_UNIT if unit_status == "resolved" else None,
                    "geometry_refs": geometry_refs,
                    "evidence_refs": list(dict.fromkeys(evidence_refs)),
                    "status": "resolved_geometry_with_" + label_status,
                }
            )

    intersection_index: dict[str, dict[str, Any]] = {}
    for letter in letter_axis_index:
        for numeric in numeric_axis_index:
            intersection_ref = grid_intersection_id(
                revision_key,
                numeric["label"],
                letter["label"],
                numeric_axis_ref=numeric["axis_ref"],
                letter_axis_ref=letter["axis_ref"],
            )
            intersection = {
                "intersection_ref": intersection_ref,
                "numeric_label": numeric["label"],
                "letter_label": letter["label"],
                "axis_refs": [numeric["axis_ref"], letter["axis_ref"]],
                "coordinate": [numeric["position"], letter["position"], 0.0],
            }
            intersection_index[intersection_ref] = intersection
            records.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "object_type": "GridIntersection",
                    "grid_intersection_id": intersection_ref,
                    "revision": 1,
                    "grid_system_ref": system_ref,
                    "name": f"{numeric['label']}-{letter['label']}",
                    "axis_refs": intersection["axis_refs"],
                    "coordinate": intersection["coordinate"],
                    "coordinate_frame_ref": coordinate_frame_ref,
                    "unit": GRID_UNIT if unit_status == "resolved" else None,
                    "status": "derived_from_resolved_axes",
                }
            )

    relations = _build_grid_relations(revision_key, building_ref, records)
    return records, relations, {
        "grid_system_ref": system_ref,
        "unit": GRID_UNIT if unit_status == "resolved" else None,
        "unit_status": unit_status,
        "axes": {
            "numeric": numeric_axis_index,
            "letter": letter_axis_index,
        },
        "intersections": intersection_index,
        "view_solutions": view_solutions,
        "status": "resolved",
        "dimension_corroboration": _dimension_corroboration(
            raw_libredwg_path,
            revision_key=revision_key,
            numeric_positions=reference_x,
            letter_positions=reference_y,
            dimension_assembly=load_dimension_assembly(dimension_extraction_dir),
        ),
        "north_orientation": _north_orientation(
            raw_libredwg_path, revision_key=revision_key
        ),
    }


def _place_local_view(
    view_solutions: dict[str, Any],
    drawing: str,
    page: Mapping[str, Any],
    *,
    unit_status: str,
    unit_basis: str,
    grid_ref: str,
) -> bool:
    basis = _view_basis(page)
    if basis is None:
        return False
    view_solutions[drawing] = {
        "status": "resolved_from_detected_local_grid",
        "transform": _affine_transform(
            basis["origin"],
            basis["x_unit"],
            basis["y_unit"],
            1.0,
            unit_status=unit_status,
            unit_basis=unit_basis,
            grid_ref=grid_ref,
        ),
        "evidence_refs": page.get("evidence_refs") or [],
        "numeric_axis_geometry": page["numeric_axes"],
        "letter_axis_geometry": page["letter_axes"],
        "recognition_basis": page.get("recognition_basis") or {},
    }
    return True


def _detect_view_grid(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    objects_by_ref: Mapping[str, Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
) -> dict[str, Any] | None:
    from cdm_ir.spatial.axis_extractor import extract_sheet_axes

    detection = extract_sheet_axes(
        context,
        revision_key=revision_key,
        objects=objects,
        objects_by_ref=objects_by_ref,
        occurrences=occurrences,
        geometries=geometries,
        transforms=transforms,
        tch_cache=TchLabelCache(None),
    )
    if detection is None:
        return None
    if len(detection.get("numeric_axes") or []) < 2 or len(detection.get("letter_axes") or []) < 2:
        return None
    return detection


def _dimension_corroboration(
    raw_libredwg_path: str | Path | None,
    *,
    revision_key: str,
    numeric_positions: Sequence[float],
    letter_positions: Sequence[float],
    dimension_assembly: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """尺寸包开间链优先，TCH_DIMENSION2 只作保底。"""

    assembly_report = corroborate_with_dimension_assembly(
        numeric_positions,
        letter_positions,
        dimension_assembly,
    )
    tch_report = _tch_dimension_corroboration(
        raw_libredwg_path,
        revision_key=revision_key,
        numeric_positions=numeric_positions,
        letter_positions=letter_positions,
    )
    if dimension_assembly:
        return merge_dimension_corroboration(assembly_report, tch_report)
    return tch_report


def _tch_dimension_corroboration(
    raw_libredwg_path: str | Path | None,
    *,
    revision_key: str,
    numeric_positions: Sequence[float],
    letter_positions: Sequence[float],
) -> dict[str, Any]:
    """TCH_DIMENSION2 尺寸值与轴距互证（分尺寸求和、值集命中轴距）。"""

    empty = {
        "status": "not_available",
        "decoded_linear_count": 0,
        "matched_count": 0,
        "evidence_refs": [],
    }
    if raw_libredwg_path is None:
        return empty
    measured = sorted(
        {
            round(value, 3)
            for series in (numeric_positions, letter_positions)
            for value in (
                series[index + 1] - series[index]
                for index in range(len(series) - 1)
            )
        }
    )
    span = {
        round(series[-1] - series[0], 3)
        for series in (numeric_positions, letter_positions)
        if len(series) >= 2
    }
    matched: list[str] = []
    decoded_linear = 0
    for item in decode_dimension2_records(raw_libredwg_path):
        if item.kind != "linear" or not item.decoded or not item.values:
            continue
        decoded_linear += 1
        values = [round(value, 3) for value in item.values]
        total = round(sum(item.values), 3)
        value_hits = all(
            any(abs(value - axis) <= TCH_LABEL_MATCH_TOLERANCE_MM for axis in measured)
            for value in values
        )
        span_hit = any(
            abs(total - length) <= TCH_LABEL_MATCH_TOLERANCE_MM for length in span
        )
        if value_hits or span_hit:
            matched.append(item.handle)
    status = (
        "corroborated"
        if matched and decoded_linear and len(matched) >= max(1, decoded_linear // 2)
        else ("partial" if matched else "unmatched")
    )
    return {
        "status": status,
        "decoded_linear_count": decoded_linear,
        "matched_count": len(matched),
        "measured_spacings_mm": measured,
        "evidence_refs": [
            _source_record_id(revision_key, handle) for handle in matched
        ],
        "basis": {
            "method": "tch_dimension2_bitstream_decode",
            "cross_validation": "dimension_values_match_axis_spacings_or_span",
        },
    }


def _north_orientation(
    raw_libredwg_path: str | Path | None, revision_key: str
) -> dict[str, Any] | None:
    if raw_libredwg_path is None:
        return None
    thumbs = [
        item
        for item in decode_north_thumbs(raw_libredwg_path)
        if item.north_angle is not None and item.status != "undecodable"
    ]
    if len(thumbs) != 1:
        return None
    thumb = thumbs[0]
    return {
        "status": thumb.status or "provisional",
        "north_angle_rad": thumb.north_angle,
        "north_angle_deg": round(math.degrees(thumb.north_angle or 0.0), 4),
        "center": list(thumb.center) if thumb.center else None,
        "radius_mm": thumb.radius_mm,
        "evidence_refs": [_source_record_id(revision_key, thumb.handle)],
        "basis": {
            "method": "tch_norththumb_bitstream_decode",
            "evidence_state": "provisional_decode",
            "reason": thumb.reason,
        },
    }


def _consensus_labels(
    detections: Sequence[Mapping[str, Any]],
    key: str,
    *,
    fallback_kind: str,
    slot_count: int | None = None,
) -> tuple[list[str], str]:
    count = slot_count if slot_count is not None else len(detections[0][key])
    label_key = "numeric_labels" if fallback_kind == "numeric" else "letter_labels"
    state_key = (
        "numeric_label_states" if fallback_kind == "numeric" else "letter_label_states"
    )
    index_key = "numeric_ref_indices" if fallback_kind == "numeric" else "letter_ref_indices"
    labels: list[str] = []
    observed_count = 0
    states: list[str] = []
    for slot in range(count):
        values: list[str] = []
        for item in detections:
            item_labels = item.get(label_key) or []
            mapping = (item.get("alignment") or {}).get(index_key)
            locals_for_slot = (
                [local for local, ref in enumerate(mapping) if ref == slot]
                if mapping is not None
                else ([slot] if slot < len(item_labels) else [])
            )
            for local in locals_for_slot:
                if local < len(item_labels) and item_labels[local]:
                    values.append(str(item_labels[local]).upper())
        if values:
            label = Counter(values).most_common(1)[0][0]
            observed_count += 1
            for item in detections:
                item_labels = item.get(label_key) or []
                item_states = item.get(state_key) or []
                mapping = (item.get("alignment") or {}).get(index_key)
                locals_for_slot = (
                    [local for local, ref in enumerate(mapping) if ref == slot]
                    if mapping is not None
                    else ([slot] if slot < len(item_labels) else [])
                )
                for local in locals_for_slot:
                    if (
                        local < len(item_labels)
                        and item_labels[local]
                        and str(item_labels[local]).upper() == label
                        and local < len(item_states)
                        and item_states[local]
                    ):
                        states.append(str(item_states[local]))
        elif fallback_kind == "numeric":
            label = str(slot + 1)
        else:
            label = _letter_label(slot)
        labels.append(label)
    if observed_count == count and states:
        status = max(states, key=lambda item: EVIDENCE_RANK.get(item, 0))
    elif observed_count == count:
        status = "observed_axis_text"
    else:
        status = "provisional_spatial_order"
    return labels, status


def _tch_drawingindex_label_upgrades(
    raw_libredwg_path: str | Path | None,
    *,
    revision_key: str,
    resolved_detections: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    return tch_drawingindex_label_upgrades(
        TchLabelCache(raw_libredwg_path),
        revision_key=revision_key,
        resolved_detections=resolved_detections,
    )


def _infer_grid_unit(
    x_positions: Sequence[float],
    y_positions: Sequence[float],
    contexts: Sequence[Mapping[str, Any]],
) -> tuple[str, str]:
    spans = [abs(x_positions[-1] - x_positions[0]), abs(y_positions[-1] - y_positions[0])]
    structural_scales = [
        str(item.get("scale") or "")
        for item in contexts
        if str(item.get("scale") or "").startswith("1:")
    ]
    if min(spans) >= 1000.0 and structural_scales:
        return "resolved", "structural_grid_range_and_declared_plan_scale_indicate_millimeters"
    return "unresolved", "no_explicit_dwg_length_unit_or_dimension_unit"


def _build_grid_relations(
    revision_key: str,
    building_ref: str,
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    system_ref = grid_system_id(revision_key)
    relations = [
        _relation(
            revision_key,
            "building_uses_primary_grid",
            building_ref,
            system_ref,
            "uses_grid_system",
        )
    ]
    for record in records:
        if record["object_type"] == "GridAxis":
            relations.append(
                _relation(
                    revision_key,
                    f"grid_contains_axis_{str(record['label']).lower()}",
                    system_ref,
                    str(record["grid_axis_id"]),
                    "contains_axis",
                    tuple(record["evidence_refs"]),
                )
            )
        elif record["object_type"] == "GridIntersection":
            intersection_ref = str(record["grid_intersection_id"])
            relations.append(
                _relation(
                    revision_key,
                    f"grid_defines_intersection_{str(record['name']).lower()}",
                    system_ref,
                    intersection_ref,
                    "defines_intersection",
                )
            )
            for axis_ref in record["axis_refs"]:
                relations.append(
                    _relation(
                        revision_key,
                        f"{str(record['name']).lower()}_on_{str(axis_ref).rsplit(':', 1)[-1]}",
                        intersection_ref,
                        str(axis_ref),
                        "lies_on_axis",
                    )
                )
    return relations


def _relation(
    revision_key: str,
    name: str,
    source_ref: str,
    target_ref: str,
    relation_type: str,
    evidence_refs: tuple[str, ...] = (),
) -> dict[str, Any]:
    identity = _identity_digest(relation_type, source_ref, target_ref)
    return {
        "schema_version": SCHEMA_VERSION,
        "relation_id": f"grid-relation:{revision_key}:{name}:{identity}",
        "relation_type": relation_type,
        "source_ref": source_ref,
        "target_ref": target_ref,
        "evidence_refs": list(evidence_refs),
    }


def _identity_digest(*parts: Any) -> str:
    payload = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _letter_label(index: int) -> str:
    result = ""
    value = index + 1
    while value:
        value, remainder = divmod(value - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _clean(value: float) -> float:
    nearest_integer = round(value)
    if abs(value - nearest_integer) <= 0.02:
        return float(nearest_integer)
    return round(value, 3)


from cdm_ir.core.io import iter_jsonl_strict as _read_jsonl  # noqa: E402（IO 收敛到 core）
