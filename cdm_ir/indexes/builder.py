"""Build compact indexes and multi-level summaries without expanding object graphs."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


SCHEMA_VERSION = "0.1.0"
REFERENCE_CHUNK_SIZE = 512


def build_project_indexes(
    source_dir: str | Path,
    documents_dir: str | Path,
    evidence_dir: str | Path,
    spatial_observations_dir: str | Path,
    assertions_dir: str | Path,
    building_model_dir: str | Path,
    source_registry_dir: str | Path,
    artifacts_dir: str | Path,
    output_dir: str | Path,
    *,
    materialize_relation_graph: bool = False,
) -> dict[str, Any]:
    """Materialize indexes whose values remain references to canonical records.

    The unified relation graph is no longer written as a JSONL copy of every
    layer's relation files (78MB of duplication); consumers stream it via
    ``iter_relation_graph``.  ``materialize_relation_graph=True`` restores
    the legacy file (rollback / diff-acceptance switch).
    """

    roots = {
        "source": Path(source_dir).expanduser().resolve(),
        "documents": Path(documents_dir).expanduser().resolve(),
        "evidence": Path(evidence_dir).expanduser().resolve(),
        "spatial": Path(spatial_observations_dir).expanduser().resolve(),
        "assertions": Path(assertions_dir).expanduser().resolve(),
        "model": Path(building_model_dir).expanduser().resolve(),
        "source_registry": Path(source_registry_dir).expanduser().resolve(),
        "artifacts": Path(artifacts_dir).expanduser().resolve(),
    }
    destination = Path(output_dir).expanduser().resolve()
    source_records = list(_read_jsonl(roots["source"] / "source_records.jsonl"))
    documents = list(_read_jsonl(roots["documents"] / "documents.jsonl"))
    candidates = list(_read_jsonl(roots["spatial"] / "candidate_groups.jsonl"))
    spatial_objects = list(_read_jsonl(roots["spatial"] / "spatial_objects.jsonl"))
    building_objects = list(_read_jsonl(roots["model"] / "building_objects.jsonl"))

    object_summaries = [_source_object_summary(item) for item in source_records]
    chunks: list[dict[str, Any]] = []
    layer_summaries, layer_chunks = _group_summaries(
        source_records,
        group_kind="layer",
        selector=lambda item: _reference_key(item.get("layer")),
    )
    block_summaries, block_chunks = _group_summaries(
        source_records,
        group_kind="block",
        selector=lambda item: _reference_key(item.get("block")),
    )
    chunks.extend(layer_chunks)
    chunks.extend(block_chunks)
    region_summaries = [
        _region_summary(item)
        for item in documents
        if item.get("object_type") in {"Region", "Table", "Annotation", "View"}
    ]
    property_index, property_chunks = _property_index(source_records, building_objects)
    chunks.extend(property_chunks)
    spatial_index = _spatial_index(documents, candidates, spatial_objects, building_objects)

    destination.mkdir(parents=True, exist_ok=True)
    _write_jsonl(destination / "object_summaries.jsonl", object_summaries)
    _write_jsonl(destination / "layer_summaries.jsonl", layer_summaries)
    _write_jsonl(destination / "block_summaries.jsonl", block_summaries)
    _write_jsonl(destination / "region_summaries.jsonl", region_summaries)
    _write_jsonl(destination / "reference_chunks.jsonl", chunks)
    _write_jsonl(destination / "property_index.jsonl", property_index)
    _write_jsonl(destination / "spatial_index.jsonl", spatial_index)

    relation_counter: Counter[str] = Counter()
    if materialize_relation_graph:
        relation_graph = list(iter_relation_graph(roots))
        relation_counter.update(item["graph_layer"] for item in relation_graph)
        _write_jsonl(destination / "relation_graph.jsonl", relation_graph)
    else:
        stale = destination / "relation_graph.jsonl"
        if stale.exists():
            stale.unlink()
        for item in iter_relation_graph(roots):
            relation_counter[item["graph_layer"]] += 1
    relation_counts = dict(sorted(relation_counter.items()))
    relation_total = sum(relation_counter.values())

    summary = {
        "schema_version": SCHEMA_VERSION,
        "object_summaries": len(object_summaries),
        "layer_summaries": len(layer_summaries),
        "block_summaries": len(block_summaries),
        "region_summaries": len(region_summaries),
        "reference_chunks": len(chunks),
        "property_index_entries": len(property_index),
        "spatial_index_entries": len(spatial_index),
        "relation_graph": {"total": relation_total, "by_layer": relation_counts},
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-project-indexes",
        "reference_chunk_size": REFERENCE_CHUNK_SIZE,
        "inputs": {key: str(value) for key, value in roots.items()},
        "outputs": {
            "object_summaries": "object_summaries.jsonl",
            "layer_summaries": "layer_summaries.jsonl",
            "block_summaries": "block_summaries.jsonl",
            "region_summaries": "region_summaries.jsonl",
            "reference_chunks": "reference_chunks.jsonl",
            "property_index": "property_index.jsonl",
            "spatial_index": "spatial_index.jsonl",
            **(
                {"relation_graph": "relation_graph.jsonl"}
                if materialize_relation_graph
                else {}
            ),
            "summary": "summary.json",
        },
        "derived_views": {
            "relation_graph": {
                "derivation": "cdm_ir.indexes.iter_relation_graph",
                "export": "cdm_ir.indexes.export_relation_graph",
                "materialized": materialize_relation_graph,
                "canonical_sources": "per-layer relation JSONL files "
                "+ registry derived views + assertion edges",
            },
        },
        "content_summary": summary,
    }
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    return manifest


def _source_object_summary(record: Mapping[str, Any]) -> dict[str, Any]:
    payload = record.get("payload") or {}
    payload_kind = payload.get("kind") if isinstance(payload, Mapping) else None
    geometry = _geometry_summary(payload)
    result = {
        "schema_version": SCHEMA_VERSION,
        "object_type": "SourceObjectSummary",
        "source_record_ref": record.get("source_record_id"),
        "handle": record.get("handle"),
        "dxf_type": record.get("dxf_type"),
        "class": record.get("class"),
        "payload_kind": payload_kind,
        "layer_ref": _reference_id(record.get("layer")),
        "block_ref": _reference_id(record.get("block")),
        "owner_ref": _reference_id(record.get("owner")),
        "text": _payload_text(payload),
        "geometry_summary": geometry,
        "source_content_hash": record.get("content_hash"),
        "raw_ref": record.get("raw_ref"),
    }
    result["content_hash"] = _content_hash(result)
    return result


def _group_summaries(
    records: Sequence[Mapping[str, Any]],
    *,
    group_kind: str,
    selector: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        key = selector(record)
        if key:
            groups[key].append(record)
    summaries: list[dict[str, Any]] = []
    chunks: list[dict[str, Any]] = []
    for key, items in sorted(groups.items()):
        summary_id = f"{group_kind}-summary:" + _digest(key)
        refs = [str(item["source_record_id"]) for item in items]
        chunk_refs, group_chunks = _reference_chunks(
            owner_ref=summary_id,
            role=f"{group_kind}_members",
            references=refs,
        )
        chunks.extend(group_chunks)
        reference_value = _first_reference(items, group_kind)
        text_samples = [
            {
                "source_record_ref": item.get("source_record_id"),
                "text": _payload_text(item.get("payload") or {}),
            }
            for item in items
            if _payload_text(item.get("payload") or {})
        ][:8]
        summary = {
            "schema_version": SCHEMA_VERSION,
            "object_type": f"{group_kind.title()}Summary",
            "summary_id": summary_id,
            f"{group_kind}_key": key,
            f"{group_kind}_ref": _reference_id(reference_value),
            "name": reference_value.get("name") if isinstance(reference_value, Mapping) else None,
            "member_count": len(items),
            "member_chunk_refs": list(chunk_refs),
            "dxf_type_counts": dict(sorted(Counter(item.get("dxf_type") for item in items).items())),
            "payload_kind_counts": dict(
                sorted(
                    Counter(
                        (item.get("payload") or {}).get("kind")
                        for item in items
                        if isinstance(item.get("payload"), Mapping)
                    ).items()
                )
            ),
            "text_samples": text_samples,
        }
        summary["content_hash"] = _content_hash(summary)
        summaries.append(summary)
    return summaries, chunks


def _region_summary(item: Mapping[str, Any]) -> dict[str, Any]:
    object_ref = _document_id(item) or "document-object:" + _digest(_canonical(item))
    source_refs = [
        str(reference.get("source_record_id"))
        for reference in item.get("source_refs") or []
        if isinstance(reference, Mapping) and reference.get("source_record_id")
    ]
    result = {
        "schema_version": SCHEMA_VERSION,
        "object_type": "RegionSummary",
        "region_summary_id": "region-summary:" + _digest(object_ref),
        "document_object_ref": object_ref,
        "document_object_type": item.get("object_type"),
        "sheet_ref": item.get("sheet_ref"),
        "view_ref": item.get("view_ref"),
        "name": item.get("name") or item.get("title"),
        "region_type": item.get("region_type") or item.get("view_type"),
        "bbox": item.get("bbox"),
        "source_ref_count": len(source_refs),
        "source_ref_samples": source_refs[:8],
        "row_count": item.get("row_count") or 0,
        "cell_count": len(item.get("cell_refs") or []),
    }
    result["content_hash"] = _content_hash(result)
    return result


def _property_index(
    source_records: Sequence[Mapping[str, Any]],
    building_objects: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    groups: dict[str, list[str]] = defaultdict(list)
    for item in source_records:
        reference = str(item.get("source_record_id") or "")
        if not reference:
            continue
        payload = item.get("payload") or {}
        values = {
            "dxf_type": item.get("dxf_type"),
            "payload_kind": payload.get("kind") if isinstance(payload, Mapping) else None,
            "layer_ref": _reference_id(item.get("layer")),
            "block_ref": _reference_id(item.get("block")),
        }
        for name, value in values.items():
            if value not in (None, ""):
                groups[f"source.{name}={value}"].append(reference)
    for item in building_objects:
        reference = str(item.get("object_id") or _building_object_id(item) or "")
        if not reference:
            continue
        values = {
            "object_type": item.get("object_type"),
            "completeness_status": item.get("completeness_status"),
            "building_ref": item.get("building_ref"),
        }
        for name, value in values.items():
            if value not in (None, ""):
                groups[f"building.{name}={value}"].append(reference)
        for mark in item.get("member_marks") or []:
            groups[f"building.member_mark={mark}"].append(reference)

    records: list[dict[str, Any]] = []
    chunks: list[dict[str, Any]] = []
    for key, references in sorted(groups.items()):
        index_id = "property-index:" + _digest(key)
        chunk_refs, group_chunks = _reference_chunks(
            owner_ref=index_id,
            role="property_matches",
            references=references,
        )
        chunks.extend(group_chunks)
        name, value = key.split("=", 1)
        records.append(
            {
                "schema_version": SCHEMA_VERSION,
                "object_type": "PropertyIndexEntry",
                "property_index_id": index_id,
                "property_name": name,
                "property_value": value,
                "object_count": len(set(references)),
                "object_ref_chunk_refs": list(chunk_refs),
            }
        )
    return records, chunks


def _spatial_index(
    documents: Sequence[Mapping[str, Any]],
    candidates: Sequence[Mapping[str, Any]],
    spatial_objects: Sequence[Mapping[str, Any]],
    building_objects: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for item in documents:
        bbox = item.get("bbox")
        object_ref = _document_id(item)
        if object_ref and _bbox(bbox):
            entries.append(
                _spatial_entry(
                    object_ref,
                    item.get("coordinate_frame_ref"),
                    "bbox",
                    bbox=bbox,
                    unit=None,
                    source_layer="documents",
                )
            )
    for item in candidates:
        object_ref = item.get("candidate_group_id")
        bbox = item.get("bbox")
        center = item.get("center_local") or item.get("center")
        if object_ref and (_bbox(bbox) or _point(center)):
            entries.append(
                _spatial_entry(
                    str(object_ref),
                    item.get("coordinate_frame_ref"),
                    "bbox_and_point",
                    bbox=bbox if _bbox(bbox) else None,
                    point=center if _point(center) else None,
                    unit=item.get("length_unit"),
                    source_layer="observations",
                )
            )
    for item in building_objects:
        if item.get("object_type") != "ColumnRun":
            continue
        placement = item.get("placement") or {}
        origin = placement.get("origin") if isinstance(placement, Mapping) else None
        if _point(origin):
            entries.append(
                _spatial_entry(
                    str(item.get("column_run_id")),
                    item.get("coordinate_frame_ref"),
                    "point",
                    point=origin,
                    unit=_scale_unit(placement.get("unit_scale_to_meters")),
                    source_layer="building_model",
                )
            )
    for item in spatial_objects:
        if item.get("object_type") != "GridIntersection":
            continue
        point = item.get("point") or item.get("position")
        if _point(point):
            entries.append(
                _spatial_entry(
                    str(item.get("spatial_object_id")),
                    item.get("coordinate_frame_ref"),
                    "point",
                    point=point,
                    unit=item.get("length_unit"),
                    source_layer="spatial",
                )
            )
    return entries


def relation_graph_roots(project_root: str | Path) -> dict[str, Path]:
    """Standard layer directory mapping for ``iter_relation_graph``."""

    root = Path(project_root).expanduser().resolve()
    return {
        "source": root / "source",
        "documents": root / "documents",
        "evidence": root / "evidence",
        "spatial": root / "spatial-observations",
        "assertions": root / "assertion-resolution",
        "model": root / "building-model",
        "source_registry": root / "source-registry",
        "artifacts": root / "artifacts",
    }


def iter_relation_graph(
    roots: Mapping[str, Path],
) -> Iterable[dict[str, Any]]:
    """Stream the unified relation graph from its canonical sources.

    Layer relation files are the single canonical storage.  Registry fusion
    and merged source graph edges are read from their legacy files when
    materialized, otherwise re-derived from L1 via
    ``cdm_ir.source.registry.load_registry_views``.  Record content and
    order are identical to the retired ``relation_graph.jsonl``.
    """

    specifications = [
        ("artifacts", "file", roots["artifacts"] / "artifact_relations.jsonl"),
        ("source_libredwg", "file", roots["source"] / "source_relations.jsonl"),
        ("source_fusion", "registry_view", "fusion_relations"),
        ("source_registry_graph", "registry_view", "source_graph_relations"),
        ("documents", "file", roots["documents"] / "document_relations.jsonl"),
        ("sheet_evidence", "file", roots["evidence"] / "evidence_relations.jsonl"),
        ("spatial", "file", roots["spatial"] / "spatial_relations.jsonl"),
        ("grid", "file", roots["spatial"] / "grid_relations.jsonl"),
        ("building_model", "file", roots["model"] / "building_relations.jsonl"),
    ]
    registry_views: dict[str, Any] | None = None
    for graph_layer, source_kind, source in specifications:
        if source_kind == "registry_view":
            view_name = str(source)
            legacy_path = roots["source_registry"] / f"{view_name}.jsonl"
            if legacy_path.is_file():
                records: Iterable[dict[str, Any]] = _read_jsonl(legacy_path)
            else:
                if registry_views is None:
                    from cdm_ir.source.registry import load_registry_views

                    registry_views = load_registry_views(
                        roots["source_registry"]
                    )
                records = registry_views.get(view_name) or []
            origin_name = legacy_path.name
        else:
            path = Path(source)
            records = _read_jsonl(path)
            origin_name = path.name
        for ordinal, item in enumerate(records):
            source_ref, target_ref = _edge_endpoints(item)
            if not source_ref or not target_ref:
                continue
            relation_type = str(item.get("relation_type") or item.get("type") or "related_to")
            origin_ref = str(
                item.get("relation_id")
                or item.get("source_relation_id")
                or item.get("fusion_relation_id")
                or item.get("source_graph_relation_id")
                or item.get("evidence_relation_id")
                or f"{origin_name}#{ordinal}"
            )
            yield {
                "schema_version": SCHEMA_VERSION,
                "object_type": "RelationGraphEdge",
                "graph_edge_id": "graph-edge:" + _digest(graph_layer + "|" + origin_ref),
                "graph_layer": graph_layer,
                "relation_type": relation_type,
                "source_ref": source_ref,
                "target_ref": target_ref,
                "origin_relation_ref": origin_ref,
            }
    for assertion in _iter_assertion_records(roots["assertions"]):
        assertion_ref = str(assertion.get("assertion_id") or "")
        subject_ref = str(assertion.get("subject_ref") or "")
        if assertion_ref and subject_ref:
            yield {
                "schema_version": SCHEMA_VERSION,
                "object_type": "RelationGraphEdge",
                "graph_edge_id": "graph-edge:" + _digest(assertion_ref + "|asserts_about|" + subject_ref),
                "graph_layer": "assertions",
                "relation_type": "asserts_about",
                "source_ref": assertion_ref,
                "target_ref": subject_ref,
                "origin_relation_ref": assertion_ref,
            }
        for evidence_ref in assertion.get("evidence_refs") or []:
            yield {
                "schema_version": SCHEMA_VERSION,
                "object_type": "RelationGraphEdge",
                "graph_edge_id": "graph-edge:"
                + _digest(assertion_ref + "|supported_by|" + str(evidence_ref)),
                "graph_layer": "assertions",
                "relation_type": "supported_by",
                "source_ref": assertion_ref,
                "target_ref": evidence_ref,
                "origin_relation_ref": assertion_ref,
            }


def _iter_assertion_records(assertions_root: Path) -> Iterable[dict[str, Any]]:
    """Effective assertions of a resolution package (file or reference+delta)."""

    direct = assertions_root / "assertions.jsonl"
    if direct.is_file():
        yield from _read_jsonl(direct)
        return
    from cdm_ir.assertions.resolution import iter_resolved_assertions

    yield from iter_resolved_assertions(assertions_root)


def export_relation_graph(
    roots: Mapping[str, Path],
    destination_path: str | Path,
) -> int:
    """Export the derived relation graph as legacy-format JSONL (交换格式)."""

    destination = Path(destination_path).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with destination.open("w", encoding="utf-8") as stream:
        for record in iter_relation_graph(roots):
            stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
            stream.write("\n")
            count += 1
    return count


def _reference_chunks(
    *,
    owner_ref: str,
    role: str,
    references: Sequence[str],
) -> tuple[tuple[str, ...], list[dict[str, Any]]]:
    unique = sorted(set(references))
    records: list[dict[str, Any]] = []
    refs: list[str] = []
    for index in range(0, len(unique), REFERENCE_CHUNK_SIZE):
        values = unique[index : index + REFERENCE_CHUNK_SIZE]
        chunk_id = "reference-chunk:" + _digest(
            owner_ref + "|" + role + "|" + str(index // REFERENCE_CHUNK_SIZE)
        )
        refs.append(chunk_id)
        records.append(
            {
                "schema_version": SCHEMA_VERSION,
                "object_type": "ReferenceChunk",
                "reference_chunk_id": chunk_id,
                "owner_ref": owner_ref,
                "role": role,
                "chunk_index": index // REFERENCE_CHUNK_SIZE,
                "references": values,
            }
        )
    return tuple(refs), records


def _spatial_entry(
    object_ref: str,
    frame_ref: Any,
    geometry_kind: str,
    *,
    bbox: Any = None,
    point: Any = None,
    unit: Any,
    source_layer: str,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "object_type": "SpatialIndexEntry",
        "spatial_index_id": "spatial-index:" + _digest(object_ref),
        "object_ref": object_ref,
        "coordinate_frame_ref": frame_ref,
        "geometry_kind": geometry_kind,
        "bbox": list(bbox) if _bbox(bbox) else None,
        "point": list(point) if _point(point) else None,
        "length_unit": unit,
        "source_layer": source_layer,
    }


def _edge_endpoints(item: Mapping[str, Any]) -> tuple[str | None, str | None]:
    source_record_ref = item.get("source_record_ref")
    target_record_ref = item.get("target_record_ref")
    source = (
        _nested_source_record_id(source_record_ref)
        or item.get("source_ref")
        or item.get("source_record_id")
        or item.get("source_registry_object_id")
        or item.get("sheet_ref")
    )
    target = (
        _nested_source_record_id(target_record_ref)
        or item.get("target_ref")
        or item.get("target_record_id")
        or item.get("target_registry_object_id")
        or item.get("occurrence_id")
        or item.get("view_ref")
    )
    return (str(source) if source else None, str(target) if target else None)


def _nested_source_record_id(value: Any) -> str | None:
    if not isinstance(value, Mapping):
        return None
    result = value.get("source_record_id")
    return str(result) if result else None


def _geometry_summary(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    kind = payload.get("kind")
    if kind == "LinePayload":
        return {"kind": "line", "length": payload.get("length")}
    if kind == "ArcPayload":
        return {"kind": "arc", "radius": payload.get("radius"), "length": payload.get("length")}
    if kind == "CirclePayload":
        return {"kind": "circle", "radius": payload.get("radius")}
    if kind == "PolylinePayload":
        return {
            "kind": "polyline",
            "closed": payload.get("closed"),
            "vertex_count": len(payload.get("vertices") or []),
            "length": payload.get("length"),
            "area": payload.get("area"),
        }
    if kind == "HatchPayload":
        return {
            "kind": "hatch",
            "pattern_name": payload.get("pattern_name"),
            "loop_count": len(payload.get("loops") or []),
            "area": payload.get("area"),
        }
    if kind == "InsertPayload":
        return {
            "kind": "insert",
            "insertion_point": payload.get("insertion_point"),
            "scale": payload.get("scale"),
            "rotation": payload.get("rotation"),
        }
    return None


def _payload_text(payload: Mapping[str, Any]) -> str | None:
    value = (
        payload.get("value")
        or payload.get("plain_text")
        or payload.get("contents")
        or payload.get("dimension_text")
    )
    return str(value) if value not in (None, "") else None


def _first_reference(items: Sequence[Mapping[str, Any]], kind: str) -> Mapping[str, Any]:
    for item in items:
        value = item.get(kind)
        if isinstance(value, Mapping):
            return value
    return {}


def _reference_key(value: Any) -> str | None:
    if not isinstance(value, Mapping):
        return None
    return str(value.get("source_record_id") or value.get("handle") or value.get("name") or "") or None


def _reference_id(value: Any) -> str | None:
    if isinstance(value, Mapping):
        result = value.get("source_record_id") or value.get("handle") or value.get("name")
        return str(result) if result else None
    return None


def _document_id(item: Mapping[str, Any]) -> str | None:
    for key in (
        "drawing_set_id",
        "drawing_directory_id",
        "declared_sheet_id",
        "title_block_template_id",
        "title_block_id",
        "sheet_id",
        "view_id",
        "table_id",
        "annotation_id",
        "region_id",
    ):
        if item.get(key):
            return str(item[key])
    return None


def _building_object_id(item: Mapping[str, Any]) -> str | None:
    for key in ("column_type_id", "column_run_id", "column_design_segment_id"):
        if item.get(key):
            return str(item[key])
    return None


def _bbox(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) >= 4


def _point(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) >= 2


def _scale_unit(value: Any) -> str | None:
    try:
        scale = float(value)
    except (TypeError, ValueError):
        return None
    if scale == 1.0:
        return "m"
    if scale == 0.001:
        return "mm"
    if scale == 0.01:
        return "cm"
    return f"scale_to_meters:{scale}"


def _content_hash(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    iter_jsonl as _read_jsonl,
    write_json as _write_json,
    write_jsonl_compact as _write_jsonl,
)
