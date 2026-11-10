"""传统距离提取器：与轴线提取器同级。

阶梯（按真实产出）：

1. 原生 DIMENSION（source 层测量值 + 界线点，变换后自证）—— evidenced_direct
2. TCH_DIMENSION2 铺成逐段区间 —— evidenced_direct
3. 炸开：数字与笔直线段长度互证 —— evidenced_feature（保底）
4. 与轴网 / 构件边对账，标 axis_bay / object_size / offset
5. 对不上的数字先分流（标高 / 负筋伸出 / 图签表格），剩下才是 unmatched

不把轴距回填成读到的尺寸。``300×700`` / ``h=120`` 不进。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.facts import load_cad_facts
from cdm_ir.core.io import read_jsonl, write_json, write_jsonl
from cdm_ir.core.revision import revision_key
from cdm_ir.spatial.annotation_extractor import collect_view_text_items
from cdm_ir.spatial.annotation_kinds import is_distance_measure_text
from cdm_ir.spatial.axis_extractor import load_axis_observations
from cdm_ir.spatial.axis_geometry import apply_matrix, bbox, is_point, point_in_bbox, source_record_id
from cdm_ir.spatial.axis_dimension import persist_axis_dimension_corroboration
from cdm_ir.spatial.dimension_assembly import assemble_dimension_chains
from cdm_ir.spatial.dimension_chains import attach_chains
from cdm_ir.spatial.dimension_detail_scale import sheet_scale_denom
from cdm_ir.spatial.dimension_evidence import (
    attach_endpoint_arch_ticks,
    attach_owner_arch_ticks,
    collect_dimension_displays,
    collect_view_arch_ticks,
    ensure_dimension_evidence,
    index_arch_ticks_by_owner,
    unused_arch_ticks,
)
from cdm_ir.spatial.dimension_exploded import pair_measure_texts_to_segments
from cdm_ir.spatial.dimension_hosts import collect_host_edges, load_plan_component_hosts
from cdm_ir.spatial.dimension_native import extract_native_dimensions, load_dimension_payloads
from cdm_ir.spatial.dimension_route import (
    axis_envelope_from_detection,
    collect_rebar_extent_paths,
    route_measure_texts,
    sheet_dimension_kind,
    storey_heights_from_schedule,
)
from cdm_ir.spatial.dimension_semantics import classify_dimensions, emit_dimension_assembly_edges
from cdm_ir.spatial.dimension_tch import expand_tch_records
from cdm_ir.spatial.dimension_ticks import load_insert_payloads
from cdm_ir.spatial.extractor_io import KEEP_DIMENSION_TITLE_MARKERS, notes_skip_reason

__all__ = [
    "collect_view_straight_segments",
    "extract_sheet_dimensions",
    "load_dimension_observations",
    "pair_measure_texts_to_segments",
    "run_project_dimension_extraction",
    "sheet_skip_reason",
]


def sheet_skip_reason(context: Mapping[str, Any]) -> str | None:
    """说明/目录仍跳；题名带详图/节点/大样/剖面的混合页要吃原生尺寸。"""

    reason = notes_skip_reason(context)
    if reason is None:
        return None
    title = "".join(
        str(context.get(key) or "")
        for key in ("original_title", "normalized_title", "declared_title")
    )
    if any(marker in title for marker in KEEP_DIMENSION_TITLE_MARKERS):
        return None
    return reason


def dimension_segment_layer_ok(leaf: str) -> bool:
    """炸开保底用的线段：轴网/图签/钢筋不要。"""

    upper = str(leaf or "").upper()
    if not upper:
        return False
    if any(token in upper for token in ("AXIS", "轴网", "TITLE", "图签", "TBL", "REIN")):
        return False
    return True


def collect_view_straight_segments(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
) -> list[dict[str, Any]]:
    view_bbox = bbox(context.get("bbox"))
    if view_bbox is None:
        return []
    result: list[dict[str, Any]] = []
    for source_object in objects:
        layer_leaf = str(source_object.get("layer_name") or "").rsplit("$", 1)[-1]
        if not dimension_segment_layer_ok(layer_leaf):
            continue
        geometry = geometries.get(str(source_object.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        start, end = _straight_endpoints(source_object, data)
        if start is None or end is None:
            continue
        for occurrence in occurrences_by_object.get(str(source_object.get("source_id") or ""), ()):
            occurrence_bbox = bbox(occurrence.get("bbox"))
            if occurrence_bbox is None or not _center_in_bbox(occurrence_bbox, view_bbox):
                continue
            matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            world_start = apply_matrix(start, matrix)
            world_end = apply_matrix(end, matrix)
            a = (world_start[0], world_start[1])
            b = (world_end[0], world_end[1])
            length = math.hypot(b[0] - a[0], b[1] - a[1])
            if length < 1.0:
                continue
            handle = str(source_object.get("handle") or "")
            result.append(
                {
                    "start": a,
                    "end": b,
                    "length": length,
                    "layer_leaf": layer_leaf,
                    "handle": handle,
                    "source_record_id": source_record_id(revision_key, handle),
                    "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or ''}",
                    "cad_object_ref": source_object.get("source_id"),
                }
            )
    return result


def collect_view_open_polylines(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
) -> list[dict[str, Any]]:
    view_bbox = bbox(context.get("bbox"))
    if view_bbox is None:
        return []
    result: list[dict[str, Any]] = []
    for source_object in objects:
        if source_object.get("dxf") not in {"LWPOLYLINE", "POLYLINE"}:
            continue
        geometry = geometries.get(str(source_object.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping) or data.get("closed"):
            continue
        points = data.get("points") or data.get("vertices") or ()
        if not isinstance(points, Sequence) or not (2 <= len(points) <= 6):
            continue
        if not all(is_point(point) for point in points):
            continue
        for occurrence in occurrences_by_object.get(str(source_object.get("source_id") or ""), ()):
            occurrence_bbox = bbox(occurrence.get("bbox"))
            if occurrence_bbox is None or not _center_in_bbox(occurrence_bbox, view_bbox):
                continue
            matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            world = [apply_matrix(point, matrix) for point in points]
            handle = str(source_object.get("handle") or "")
            result.append(
                {
                    "points": [(point[0], point[1]) for point in world],
                    "closed": False,
                    "handle": handle,
                    "source_record_id": source_record_id(revision_key, handle),
                }
            )
    return result


def extract_sheet_dimensions(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
    tch_records: Sequence[Mapping[str, Any]] | None = None,
    payloads_by_handle: Mapping[str, Mapping[str, Any]] | None = None,
    insert_payloads: Mapping[str, Mapping[str, Any]] | None = None,
    axis_detection: Mapping[str, Any] | None = None,
    presenter_sheet: Any = None,
    project_root: str | Path | None = None,
    storey_heights: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    view_bbox = bbox(context.get("bbox"))
    texts = collect_view_text_items(
        context,
        revision_key=revision_key,
        objects=objects,
        occurrences_by_object=occurrences_by_object,
    )
    measures = [item for item in texts if is_distance_measure_text(item["value"])]
    if view_bbox is None:
        return _empty_observation(context, method="no_view_bbox")

    envelope = axis_envelope_from_detection(axis_detection)
    rebar_paths = collect_rebar_extent_paths(
        collect_view_open_polylines(
            context,
            revision_key=revision_key,
            objects=objects,
            occurrences_by_object=occurrences_by_object,
            geometries=geometries,
            transforms=transforms,
        )
    )
    routed = route_measure_texts(
        measures,
        view_bbox=view_bbox,
        axis_envelope=envelope,
        rebar_paths=rebar_paths,
    )

    sheet_denom = sheet_scale_denom(context)
    ticks_by_owner = index_arch_ticks_by_owner(
        objects,
        revision_key,
        geometries=geometries,
        insert_payloads=insert_payloads,
        sheet_denom=sheet_denom,
    )
    view_ticks = collect_view_arch_ticks(
        context,
        revision_key=revision_key,
        objects=objects,
        occurrences_by_object=occurrences_by_object,
        geometries=geometries,
        insert_payloads=insert_payloads,
        sheet_denom=sheet_denom,
    )
    dimensions: list[dict[str, Any]] = []
    dimensions.extend(expand_tch_records(tch_records or (), view_bbox, revision_key))
    native = extract_native_dimensions(
        context,
        revision_key=revision_key,
        objects=objects,
        occurrences_by_object=occurrences_by_object,
        transforms=transforms,
        payloads_by_handle=payloads_by_handle or {},
    )
    aligned_deferred: list[dict[str, Any]] = []
    kept_native: list[dict[str, Any]] = []
    for item in native:
        if _unmeasured_aligned_detail(item):
            aligned_deferred.append(_aligned_deferred_row(item))
        else:
            kept_native.append(item)
    dimensions.extend(kept_native)
    dimensions = attach_owner_arch_ticks(
        dimensions,
        objects=objects,
        revision_key=revision_key,
        arch_ticks_by_owner=ticks_by_owner,
        geometries=geometries,
    )
    segments = collect_view_straight_segments(
        context,
        revision_key=revision_key,
        objects=objects,
        occurrences_by_object=occurrences_by_object,
        geometries=geometries,
        transforms=transforms,
    )
    exploded, unmatched = pair_measure_texts_to_segments(
        routed["candidates"],
        segments,
        arch_ticks=view_ticks,
        revision_key=revision_key,
    )
    dimensions.extend(exploded)
    dimensions = attach_endpoint_arch_ticks(dimensions, view_ticks)
    dimensions = [ensure_dimension_evidence(item, revision_key) for item in dimensions]
    dimensions = attach_chains(dimensions)
    kind = sheet_dimension_kind(context)
    hosts = collect_host_edges(
        context=context,
        objects=objects,
        occurrences_by_object=occurrences_by_object,
        geometries=geometries,
        transforms=transforms,
        revision_key=revision_key,
        detail=kind == "detail",
    )
    if kind == "plan":
        hosts.extend(load_plan_component_hosts(project_root, str(context.get("drawing_number") or "")))
    dimensions = classify_dimensions(
        dimensions,
        axis_detection,
        hosts,
        sheet_kind=kind,
        storey_heights=storey_heights,
    )
    edges = emit_dimension_assembly_edges(
        dimensions,
        revision=revision_key,
        drawing_number=str(context.get("drawing_number") or ""),
    )

    angular_deferred: list[dict[str, Any]] = []
    if presenter_sheet is not None:
        from cdm_ir.evidence.compat import angular_deferred_from_sheet

        angular_deferred = angular_deferred_from_sheet(presenter_sheet)

    evidence_refs = [
        ref
        for item in dimensions
        for ref in item.get("evidence_refs") or []
        if ref
    ]
    usage_counts = _count_by(dimensions, "usage")
    return {
        "drawing_number": str(context.get("drawing_number") or ""),
        "view_ref": str(context.get("view_id") or ""),
        "status": "extracted" if dimensions else "empty",
        "dimensions": dimensions,
        "edges": edges,
        "angular_deferred": angular_deferred,
        "aligned_deferred": aligned_deferred,
        "unmatched_measures": unmatched,
        "deferred_elevation": routed["deferred_elevation"],
        "deferred_rebar_extent": routed["deferred_rebar_extent"],
        "deferred_margin": routed["deferred_margin"],
        "measure_text_count": len(measures),
        "tch_count": sum(1 for item in dimensions if item.get("method") == "tch_dimension2"),
        "native_count": sum(1 for item in dimensions if item.get("method") == "native_dimension"),
        "exploded_count": sum(1 for item in dimensions if item.get("method") == "exploded_length"),
        "unmatched_count": len(unmatched),
        "deferred_elevation_count": len(routed["deferred_elevation"]),
        "deferred_rebar_extent_count": len(routed["deferred_rebar_extent"]),
        "deferred_margin_count": len(routed["deferred_margin"]),
        "usage_counts": usage_counts,
        "unused_arch_ticks": unused_arch_ticks(view_ticks, dimensions),
        "tick_pair_count": sum(1 for item in dimensions if item.get("tick_pair_complete")),
        "evidence_refs": list(dict.fromkeys(evidence_refs)),
        "view_bbox": list(view_bbox),
        "recognition_basis": {
            "method": "native_then_tch_then_exploded",
            "axis_spacing_backfilled": False,
            "identity_text_excluded": True,
            "axis_tokens_excluded": True,
            "numbers_routed_before_unmatched": True,
            "detail_scale_from_nested_block": True,
            "arch_tick_from_graphics_block": True,
        },
    }


def load_dimension_observations(output_dir: str | Path) -> list[dict[str, Any]]:
    return read_jsonl(Path(output_dir).expanduser().resolve() / "observations.jsonl")


def run_project_dimension_extraction(
    *,
    documents_dir: str | Path,
    cad_ir_root: str | Path,
    output_dir: str | Path,
    facts_root: str | Path | None = None,
    axis_extraction_dir: str | Path | None = None,
) -> dict[str, Any]:
    from cdm_ir.documents.contexts import load_sheet_contexts
    from cdm_ir.documents.partition import first_existing_raw_libredwg
    from cdm_ir.source.tch_dimension import decode_dimension2_records

    documents_path = Path(documents_dir).expanduser().resolve()
    cad_ir_path = Path(cad_ir_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)

    key = revision_key(facts_root, documents_path, cad_ir_path)
    contexts = load_sheet_contexts(documents_path)
    facts = load_cad_facts(cad_ir_path)
    from cdm_ir.evidence.compat import (
        consumed_presenter_fingerprint,
        project_root_from_output_dir,
        stamp_page_contract,
        try_open_presenter,
        try_sheet,
        write_artifact_manifest,
    )

    project_root = project_root_from_output_dir(destination)
    presenter = try_open_presenter(project_root)
    source_records_path = _source_records_path(facts_root, documents_path)
    source_records = read_jsonl(source_records_path) if source_records_path else []
    payloads = load_dimension_payloads(source_records)
    inserts = load_insert_payloads(source_records)
    axis_by_drawing = _axis_by_drawing(axis_extraction_dir)
    storey_heights = _load_storey_heights(project_root)

    raw_path = first_existing_raw_libredwg(facts_root, cad_ir_path)
    tch_records = []
    if raw_path is not None:
        tch_records = [
            {
                "handle": item.handle,
                "status": item.status,
                "kind": item.kind,
                "start": item.start,
                "end": item.end,
                "rotation": item.rotation,
                "offset_mm": item.offset_mm,
                "values": list(item.values),
                "reason": item.reason,
            }
            for item in decode_dimension2_records(raw_path)
            if item.decoded
        ]

    observations: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for context in contexts:
        drawing = str(context.get("drawing_number") or "")
        reason = sheet_skip_reason(context)
        if reason is not None:
            skipped.append(
                {
                    "drawing_number": drawing,
                    "reason": reason,
                    "view_type": context.get("view_type"),
                    "original_title": context.get("original_title"),
                }
            )
            continue
        detection = extract_sheet_dimensions(
            context,
            revision_key=key,
            objects=facts.objects,
            occurrences_by_object=facts.occurrences_by_object,
            geometries=facts.geometries,
            transforms=facts.transforms,
            tch_records=tch_records,
            payloads_by_handle=payloads,
            insert_payloads=inserts,
            axis_detection=axis_by_drawing.get(drawing),
            presenter_sheet=try_sheet(presenter, drawing),
            project_root=project_root,
            storey_heights=storey_heights,
        )
        observations.append(
            stamp_page_contract(
                detection,
                drawing_number=drawing,
                revision_key=key,
                members=list(detection.get("dimensions") or ()),
                schema_id="cdm.dimension_observation/1.0.0",
            )
        )

    assembly = assemble_dimension_chains(observations)
    compact = [
        {
            "drawing_number": item.get("drawing_number"),
            "status": item.get("status"),
            "dimension_count": len(item.get("dimensions") or []),
            "tch_count": item.get("tch_count") or 0,
            "native_count": item.get("native_count") or 0,
            "exploded_count": item.get("exploded_count") or 0,
            "unmatched_count": item.get("unmatched_count") or 0,
            "deferred_elevation_count": item.get("deferred_elevation_count") or 0,
            "deferred_rebar_extent_count": item.get("deferred_rebar_extent_count") or 0,
            "deferred_margin_count": item.get("deferred_margin_count") or 0,
            "tick_pair_count": item.get("tick_pair_count") or 0,
            "usage_counts": item.get("usage_counts") or {},
        }
        for item in observations
    ]
    manifest = {
        "schema_version": "0.1.0",
        "package_kind": "cdm-ir-dimension-extractor",
        "revision_key": key,
        "summary": {
            "sheet_context_count": len(contexts),
            "observation_count": len(observations),
            "skipped_count": len(skipped),
            "dimension_count": sum(item["dimension_count"] for item in compact),
            "tch_count": sum(item["tch_count"] for item in compact),
            "native_count": sum(item["native_count"] for item in compact),
            "exploded_count": sum(item["exploded_count"] for item in compact),
            "unmatched_count": sum(item["unmatched_count"] for item in compact),
            "deferred_elevation_count": sum(item["deferred_elevation_count"] for item in compact),
            "deferred_rebar_extent_count": sum(item["deferred_rebar_extent_count"] for item in compact),
            "deferred_margin_count": sum(item["deferred_margin_count"] for item in compact),
            "tick_pair_count": sum(item["tick_pair_count"] for item in compact),
            "assembly": {
                "status": assembly.get("status"),
                "chain_count": assembly.get("chain_count"),
                "corroborated_count": assembly.get("corroborated_count"),
            },
        },
        "sheets": compact,
        "skipped": skipped,
    }
    displays = collect_dimension_displays(facts.objects, key)
    stamped_displays = [
        stamp_page_contract(
            item if isinstance(item, dict) else {"value": item},
            drawing_number=str((item or {}).get("drawing_number") or "DISPLAY"),
            revision_key=key,
            members=(item,) if isinstance(item, dict) else (),
            schema_id="cdm.dimension_display/1.0.0",
        )
        for item in displays
    ]
    write_jsonl(destination / "observations.jsonl", observations)
    write_jsonl(destination / "dimension_displays.jsonl", stamped_displays)
    angular_rows: list[dict[str, Any]] = []
    if presenter is not None:
        from cdm_ir.evidence.compat import angular_deferred_from_sheet, sheet_drawings

        for drawing_name in sheet_drawings(presenter):
            angular_rows.extend(angular_deferred_from_sheet(presenter.sheet(drawing_name)))
    if angular_rows:
        write_jsonl(destination / "angular_deferred.jsonl", angular_rows)
    aligned_rows = [
        item
        for row in observations
        for item in (row.get("aligned_deferred") or [])
        if isinstance(item, dict)
    ]
    if aligned_rows:
        write_jsonl(destination / "aligned_deferred.jsonl", aligned_rows)
    write_json(destination / "assembly.json", assembly)
    manifest["summary"]["dimension_display_count"] = len(stamped_displays)
    manifest["summary"]["dimension_display_child_count"] = sum(
        int(item.get("child_count") or 0) for item in stamped_displays
    )
    consumed = {}
    if project_root is not None:
        consumed.update(consumed_presenter_fingerprint(project_root))
    write_artifact_manifest(
        destination / "manifest.json",
        extractor_id="dimension_extractor",
        schema_ids=["cdm.dimension_observation/1.0.0"],
        artifact_path=destination / "observations.jsonl",
        consumed=consumed,
        extra=manifest,
    )
    persist_axis_dimension_corroboration(
        axis_extraction_dir,
        assembly,
        project_root=project_root,
    )
    return manifest


def _source_records_path(facts_root: str | Path | None, documents_path: Path) -> Path | None:
    candidates = []
    if facts_root:
        candidates.append(Path(facts_root) / "source_records.jsonl")
    candidates.append(documents_path.parent / "source" / "source_records.jsonl")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _load_storey_heights(project_root: Path | None) -> list[dict[str, Any]]:
    if project_root is None:
        return []
    for relative in (
        Path("components") / "storey_height" / "observations.json",
        Path("components") / "vertical_system" / "observations.json",
    ):
        path = project_root / relative
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        schedule = payload.get("storey_height") if relative.parts[1] == "vertical_system" else payload
        if not isinstance(schedule, Mapping):
            schedule = payload
        found = storey_heights_from_schedule(schedule)
        if found:
            return found
    return []


def _axis_by_drawing(axis_extraction_dir: str | Path | None) -> dict[str, dict[str, Any]]:
    if not axis_extraction_dir:
        return {}
    path = Path(axis_extraction_dir)
    if not path.is_dir():
        return {}
    result: dict[str, dict[str, Any]] = {}
    for item in load_axis_observations(path):
        drawing = str(item.get("drawing_number") or "")
        if drawing:
            result[drawing] = item
    return result


def _count_by(items: Sequence[Mapping[str, Any]], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        label = str(item.get(key) or "unclassified")
        counts[label] = counts.get(label, 0) + 1
    return counts


def _unmeasured_aligned_detail(item: Mapping[str, Any]) -> bool:
    """契约 8.3 未测 ALIGNED：只靠详图倍率自证的 ALIGNED，不进 dimensions[]。

    同一规则跑全项目。LINEAR 的 block_scale_note（结构 S01/S02）不是 ALIGNED，保留。
    """

    if not item.get("scale_basis"):
        return False
    subtype = str(item.get("subtype") or "").lower()
    dxf = str(item.get("dxf") or "").upper()
    return subtype.startswith("align") or "ALIGNED" in dxf


def _aligned_deferred_row(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema_id": "cdm.dimension_deferred/1.0.0",
        "schema_version": "1.0.0",
        "source_record_id": item.get("source_record_id"),
        "occurrence_id": item.get("occurrence_id"),
        "handle": item.get("handle"),
        "subtype": item.get("subtype") or "aligned",
        "dxf": item.get("dxf") or "DIMENSION_ALIGNED",
        "scale_basis": item.get("scale_basis"),
        "detail_scale": item.get("detail_scale"),
        "reason": "unmeasured_aligned_detail_scale",
    }


def _straight_endpoints(
    source_object: Mapping[str, Any],
    data: Mapping[str, Any],
) -> tuple[Sequence[float] | None, Sequence[float] | None]:
    if source_object.get("dxf") == "LINE":
        start, end = data.get("start"), data.get("end")
        if is_point(start) and is_point(end):
            return start, end
        return None, None
    if source_object.get("dxf") in {"LWPOLYLINE", "POLYLINE"}:
        if data.get("closed"):
            return None, None
        points = data.get("points") or data.get("vertices")
        if (
            isinstance(points, Sequence)
            and len(points) == 2
            and all(is_point(point) for point in points)
        ):
            return points[0], points[1]
    return None, None


def _center_in_bbox(
    inner: tuple[float, float, float, float],
    outer: tuple[float, float, float, float],
) -> bool:
    return point_in_bbox((inner[0] + inner[2]) / 2.0, (inner[1] + inner[3]) / 2.0, outer)


def _empty_observation(context: Mapping[str, Any], *, method: str) -> dict[str, Any]:
    return {
        "drawing_number": str(context.get("drawing_number") or ""),
        "view_ref": str(context.get("view_id") or ""),
        "status": "empty",
        "dimensions": [],
        "unmatched_measures": [],
        "deferred_elevation": [],
        "deferred_rebar_extent": [],
        "deferred_margin": [],
        "measure_text_count": 0,
        "tch_count": 0,
        "native_count": 0,
        "exploded_count": 0,
        "unmatched_count": 0,
        "deferred_elevation_count": 0,
        "deferred_rebar_extent_count": 0,
        "deferred_margin_count": 0,
        "usage_counts": {},
        "unused_arch_ticks": [],
        "tick_pair_count": 0,
        "evidence_refs": [],
        "view_bbox": list(context.get("bbox") or []),
        "angular_deferred": [],
        "aligned_deferred": [],
        "recognition_basis": {
            "method": method,
            "axis_spacing_backfilled": False,
            "identity_text_excluded": True,
            "axis_tokens_excluded": True,
        },
    }
