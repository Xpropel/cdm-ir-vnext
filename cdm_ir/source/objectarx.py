"""ObjectARX adapter for the engine-neutral CDM-IR typed fact interface."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, DefaultDict, Dict, Iterable, List, Mapping, Optional, Set, Tuple, Union

from .models import (
    SCHEMA_VERSION,
    ArcPayload,
    AttributeDefinitionPayload,
    AttributePayload,
    BlockPayload,
    CirclePayload,
    DimensionPayload,
    HatchPayload,
    InsertPayload,
    LayoutPayload,
    LinePayload,
    MTextPayload,
    OpaquePayload,
    Payload,
    PolylinePayload,
    RawReference,
    SourceRecord,
    SourceReference,
    SourceRelation,
    TextPayload,
    ViewportPayload,
    XDataPayload,
    XRecordPayload,
    canonical_dimension_subtype,
    compute_content_hash,
    compute_geometry_hash,
    compute_semantic_content_hash,
)
from .units import make_coordinate_frame


ENGINE = "objectarx"
FORMAL_DETAIL_FILES = (
    "entities.jsonl",
    "block_records.jsonl",
    "symbol_records.jsonl",
    "layouts.jsonl",
    "dictionary_entries.jsonl",
)
TYPED_DXF_TYPES = frozenset(
    {
        "LINE",
        "ARC",
        "CIRCLE",
        "LWPOLYLINE",
        "HATCH",
        "DIMENSION",
        "TEXT",
        "MTEXT",
        "ATTRIB",
        "ATTDEF",
        "BLOCK",
        "BLOCK_RECORD",
        "INSERT",
        "LAYOUT",
        "VIEWPORT",
        "XRECORD",
    }
)


def build_objectarx_facts(
    source_root: Union[str, Path],
    output_dir: Union[str, Path],
    source_dwg: Union[str, Path],
) -> Dict[str, Any]:
    """Compile formal ObjectARX exports into the common L1 fact package."""

    source_path = Path(source_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    dwg_path = Path(source_dwg).expanduser().resolve()
    upstream_manifest = _read_json(source_path / "manifest.json")
    source_sha256 = _sha256_file(dwg_path)
    artifact_id = "drawing-artifact:sha256:" + source_sha256[:24]
    artifact_revision_id = "artifact-revision:sha256:" + source_sha256
    source_header = upstream_manifest.get("source") or {}
    coordinate_frame = make_coordinate_frame(
        source_sha256=source_sha256,
        artifact_revision_id=artifact_revision_id,
        unit_code=int(source_header.get("insunits") or 0),
        measurement_system=_integer(source_header.get("measurement_system")),
    )

    database_records = list(_read_jsonl(source_path / "database_objects.jsonl"))
    record_ids = {
        _normalise_handle(record.get("handle")): _record_id(
            source_sha256, _normalise_handle(record.get("handle"))
        )
        for record in database_records
        if _normalise_handle(record.get("handle"))
    }
    detail_indexes = {
        file_name: _indexed_records(source_path / file_name)
        for file_name in FORMAL_DETAIL_FILES
    }
    entities = detail_indexes["entities.jsonl"]
    blocks = detail_indexes["block_records.jsonl"]
    symbols = detail_indexes["symbol_records.jsonl"]
    layouts = detail_indexes["layouts.jsonl"]
    dictionary_entries = detail_indexes["dictionary_entries.jsonl"]
    names_by_handle = _names_by_handle(blocks, symbols, layouts)
    app_handles = _application_handles(symbols)
    attributes_by_parent = _attributes_by_parent(entities)

    destination.mkdir(parents=True, exist_ok=True)
    record_path = destination / "source_records.jsonl"
    relation_path = destination / "source_relations.jsonl"
    frame_path = destination / "coordinate_frames.jsonl"
    payload_counts: Counter = Counter()
    dxf_counts: Counter = Counter()
    opaque_dxf_counts: Counter = Counter()
    relation_counts: Counter = Counter()
    xdata_group_count = 0
    geometry_hash_count = 0

    with record_path.open("w", encoding="utf-8") as record_file, relation_path.open(
        "w", encoding="utf-8"
    ) as relation_file:
        for source_ordinal, database_record in enumerate(database_records):
            handle = _normalise_handle(database_record.get("handle"))
            detail = _detail_bundle(
                handle=handle,
                entities=entities,
                blocks=blocks,
                symbols=symbols,
                layouts=layouts,
                dictionary_entries=dictionary_entries,
            )
            raw_ref = RawReference(
                file="database_objects.jsonl",
                object_ordinal=source_ordinal,
                object_index=source_ordinal,
            )
            record = _build_record(
                database_record=database_record,
                detail=detail,
                raw_ref=raw_ref,
                source_ordinal=source_ordinal,
                source_sha256=source_sha256,
                artifact_revision_id=artifact_revision_id,
                coordinate_frame_id=coordinate_frame.coordinate_frame_id,
                record_ids=record_ids,
                names_by_handle=names_by_handle,
                app_handles=app_handles,
                attributes_by_parent=attributes_by_parent,
            )
            _write_json_line(record_file, record.to_dict())
            payload_counts[record.payload.kind] += 1
            dxf_counts[record.dxf_type] += 1
            xdata_group_count += len(record.xdata)
            geometry_hash_count += int(record.geometry_hash is not None)
            if record.payload.kind == "OpaquePayload":
                opaque_dxf_counts[record.dxf_type] += 1

            for relation in _build_relations(
                record=record,
                database_record=database_record,
                detail=detail,
                record_ids=record_ids,
                names_by_handle=names_by_handle,
                attributes_by_parent=attributes_by_parent,
            ):
                _write_json_line(relation_file, relation.to_dict())
                relation_counts[relation.relation_type] += 1

    _write_json_line_file(frame_path, coordinate_frame.to_dict())
    typed_records = len(database_records) - payload_counts.get("OpaquePayload", 0)
    summary = {
        "schema_version": SCHEMA_VERSION,
        "artifact_revision_id": artifact_revision_id,
        "records": {
            "total": len(database_records),
            "typed": typed_records,
            "opaque": payload_counts.get("OpaquePayload", 0),
            "by_payload": dict(sorted(payload_counts.items())),
            "by_dxf_type": dict(sorted(dxf_counts.items())),
            "opaque_by_dxf_type": dict(sorted(opaque_dxf_counts.items())),
        },
        "xdata": {"groups": xdata_group_count},
        "hashes": {
            "content": len(database_records),
            "semantic_content": len(database_records),
            "geometry": geometry_hash_count,
        },
        "relations": {
            "total": sum(relation_counts.values()),
            "by_type": dict(sorted(relation_counts.items())),
        },
    }
    source_capabilities = {
        "native_runtime": "ObjectARX {}".format(upstream_manifest.get("objectarx_version", "")),
        "persistent_object_identity": True,
        "typed_payloads": sorted(TYPED_DXF_TYPES),
        "typed_xdata": True,
        "lossless_xrecord_entries": True,
        "raw_record_reference": "database_objects.jsonl line ordinal",
        "dynamic_block_runtime_values": True,
        "erased_object_state": True,
        "raw_dxf_pairs": True,
        "fusion_hashes": ["semantic_content_hash", "geometry_hash"],
        "upstream": upstream_manifest.get("capabilities") or {},
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-typed-source-facts",
        "adapter": ENGINE,
        "artifact_id": artifact_id,
        "artifact_revision_id": artifact_revision_id,
        "coordinate_frame_id": coordinate_frame.coordinate_frame_id,
        "units": {
            "code": coordinate_frame.unit_code,
            "name": coordinate_frame.unit_name,
            "status": coordinate_frame.unit_status,
            "scale_to_meters": coordinate_frame.unit_scale_to_meters,
        },
        "source": {
            "dwg_path": str(dwg_path),
            "dwg_sha256": source_sha256,
            "dwg_version": source_header.get("original_dwg_version"),
            "parser_result_root": str(source_path),
            "consumed_inputs": [
                "manifest.json",
                "database_objects.jsonl",
                *FORMAL_DETAIL_FILES,
            ],
        },
        "source_capabilities": source_capabilities,
        "source_limitations": upstream_manifest.get("limitations") or {},
        "outputs": {
            "coordinate_frames": frame_path.name,
            "source_records": record_path.name,
            "source_relations": relation_path.name,
            "summary": "summary.json",
        },
        "content_summary": summary,
    }
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    return manifest


def _build_record(
    *,
    database_record: Mapping[str, Any],
    detail: Mapping[str, Any],
    raw_ref: RawReference,
    source_ordinal: int,
    source_sha256: str,
    artifact_revision_id: str,
    coordinate_frame_id: str,
    record_ids: Mapping[str, str],
    names_by_handle: Mapping[str, str],
    app_handles: Mapping[str, str],
    attributes_by_parent: Mapping[str, List[str]],
) -> SourceRecord:
    handle = _normalise_handle(database_record.get("handle"))
    dxf_type = str(database_record.get("dxf") or "UNKNOWN")
    entity = detail.get("entity")
    layout = detail.get("layout")
    block_record = detail.get("block_record")
    dictionary_entry = detail.get("dictionary_entry")
    normalized = database_record.get("normalized") or {}
    owner_handle = (
        (entity or {}).get("owner_handle")
        or normalized.get("owner_handle")
        or (dictionary_entry or {}).get("owner_handle")
    )
    layer_handle = (entity or {}).get("layer_handle")
    layer_name = (entity or {}).get("layer")
    associated_block_handle = _associated_block_handle(dxf_type, entity, layout)
    owner = _source_reference(owner_handle, names_by_handle.get(_normalise_handle(owner_handle)), record_ids)
    layer = _source_reference(layer_handle, layer_name, record_ids)
    block = _source_reference(
        associated_block_handle,
        names_by_handle.get(_normalise_handle(associated_block_handle)),
        record_ids,
    )
    xdata = _build_xdata(database_record, record_ids, app_handles)
    payload = _build_payload(
        dxf_type=dxf_type,
        database_record=database_record,
        entity=entity,
        layout=layout,
        block_record=block_record,
        record_ids=record_ids,
        names_by_handle=names_by_handle,
        attributes_by_parent=attributes_by_parent,
    )
    record_kind = "entity" if entity is not None or normalized.get("is_entity") else "object"
    class_name = str(database_record.get("class") or "")
    capabilities = ["native_runtime_class", "erased_state"]
    raw_dxf = ((database_record.get("raw") or {}).get("dxf") or {})
    if raw_dxf.get("available"):
        capabilities.append("raw_dxf_pairs")
    if payload.kind != "OpaquePayload":
        capabilities.append("typed_payload")
    if xdata:
        capabilities.append("typed_xdata")
    if dxf_type == "INSERT" and ((entity or {}).get("details") or {}).get("is_dynamic_block"):
        capabilities.append("dynamic_block_state")
    engine_payload = _engine_payload(database_record, detail)
    return SourceRecord(
        source_record_id=_record_id(source_sha256, handle),
        artifact_revision_id=artifact_revision_id,
        engine=ENGINE,
        source_ordinal=source_ordinal,
        source_index=source_ordinal,
        record_kind=record_kind,
        handle=handle,
        content_hash=compute_content_hash(
            record_kind=record_kind,
            dxf_type=dxf_type,
            class_name=class_name,
            owner=owner,
            layer=layer,
            block=block,
            payload=payload,
            xdata=xdata,
        ),
        semantic_content_hash=compute_semantic_content_hash(
            dxf_type=dxf_type,
            payload=payload,
        ),
        geometry_hash=compute_geometry_hash(
            dxf_type=dxf_type,
            payload=payload,
        ),
        source_type=str((database_record.get("runtime_class") or {}).get("name") or class_name),
        dxf_type=dxf_type,
        class_name=class_name,
        coordinate_frame_id=coordinate_frame_id,
        owner=owner,
        layer=layer,
        block=block,
        payload=payload,
        xdata=xdata,
        capabilities=capabilities,
        engine_payload=engine_payload,
        raw_ref=raw_ref,
    )


def _build_payload(
    *,
    dxf_type: str,
    database_record: Mapping[str, Any],
    entity: Optional[Mapping[str, Any]],
    layout: Optional[Mapping[str, Any]],
    block_record: Optional[Mapping[str, Any]],
    record_ids: Mapping[str, str],
    names_by_handle: Mapping[str, str],
    attributes_by_parent: Mapping[str, List[str]],
) -> Payload:
    details = (entity or {}).get("details") or {}
    style_value = _reference_dict(details.get("text_style_handle"), None, record_ids)
    if dxf_type == "TEXT":
        return TextPayload(
            value=str(details.get("text") or ""),
            insertion_point=_number_list(details.get("position")),
            alignment_point=_number_list(details.get("alignment_point")),
            height=_number(details.get("height")),
            rotation=_number(details.get("rotation")),
            width_factor=_number(details.get("width_factor")),
            oblique_angle=_number(details.get("oblique")),
            horizontal_alignment=_integer(details.get("horizontal_mode")),
            vertical_alignment=_integer(details.get("vertical_mode")),
            normal=_number_list(details.get("normal")),
            style_ref=style_value,
        )
    if dxf_type == "MTEXT":
        return MTextPayload(
            contents=str(details.get("contents") or ""),
            plain_text=str(details.get("plain_text") or details.get("contents") or ""),
            insertion_point=_number_list(details.get("location")),
            x_axis_direction=_number_list(details.get("direction")),
            normal=_number_list(details.get("normal")),
            rotation=_number(details.get("rotation")),
            text_height=_number(details.get("text_height")),
            rectangle_width=_number(details.get("width")),
            extents_width=_number(details.get("actual_width")),
            extents_height=_number(details.get("actual_height")),
            attachment=_integer(details.get("attachment")),
            flow_direction=_integer(details.get("flow_direction")),
            style_ref=style_value,
        )
    if dxf_type in {"ATTRIB", "ATTDEF"}:
        common = {
            "tag": str(details.get("tag") or ""),
            "insertion_point": _number_list(details.get("position")),
            "alignment_point": _number_list(details.get("alignment_point")),
            "height": _number(details.get("height")),
            "rotation": _number(details.get("rotation")),
            "width_factor": _number(details.get("width_factor")),
            "horizontal_alignment": _integer(details.get("horizontal_mode")),
            "vertical_alignment": _integer(details.get("vertical_mode")),
            "invisible": _boolean(details.get("invisible")),
            "constant": _boolean(details.get("constant")),
            "verifiable": _boolean(details.get("verifiable")),
            "preset": _boolean(details.get("preset")),
            "position_locked": _boolean(details.get("lock_position")),
            "normal": _number_list(details.get("normal")),
            "style_ref": style_value,
        }
        if dxf_type == "ATTRIB":
            return AttributePayload(value=str(details.get("text") or ""), **common)
        return AttributeDefinitionPayload(
            prompt=str(details.get("prompt") or ""),
            default_value=str(details.get("text") or ""),
            **common,
        )
    if dxf_type == "LINE":
        curve = details.get("curve") or {}
        return LinePayload(
            start=_number_list(details.get("start")),
            end=_number_list(details.get("end")),
            length=_number(curve.get("length")),
            thickness=_number(details.get("thickness")),
            normal=_number_list(details.get("normal")),
        )
    if dxf_type == "ARC":
        return ArcPayload(
            center=_number_list(details.get("center")),
            radius=_number(details.get("radius")),
            start_angle=_number(details.get("start_angle")),
            end_angle=_number(details.get("end_angle")),
            total_angle=_number(details.get("total_angle")),
            length=_number(details.get("length")),
            thickness=_number(details.get("thickness")),
            normal=_number_list(details.get("normal")),
        )
    if dxf_type == "CIRCLE":
        return CirclePayload(
            center=_number_list(details.get("center")),
            radius=_number(details.get("radius")),
            diameter=_number(details.get("diameter")),
            circumference=_number(details.get("circumference")),
            thickness=_number(details.get("thickness")),
            normal=_number_list(details.get("normal")),
        )
    if dxf_type == "LWPOLYLINE":
        curve = details.get("curve") or {}
        return PolylinePayload(
            closed=bool(details.get("closed")),
            elevation=_number(details.get("elevation")),
            thickness=_number(details.get("thickness")),
            normal=_number_list(details.get("normal")),
            constant_width=_number(details.get("constant_width")),
            length=_number(curve.get("length")),
            area=_number(details.get("area")),
            vertices=_objectarx_polyline_vertices(details.get("vertices") or []),
        )
    if dxf_type == "HATCH":
        return HatchPayload(
            elevation=_number(details.get("elevation")),
            normal=_number_list(details.get("normal")),
            associative=_boolean(details.get("associative")),
            solid_fill=_boolean(details.get("solid_fill")),
            gradient=_boolean(details.get("is_gradient")),
            pattern_type=_integer(details.get("pattern_type")),
            pattern_name=str(details.get("pattern_name") or ""),
            pattern_angle=_number(details.get("pattern_angle")),
            pattern_scale=_number(details.get("pattern_scale")),
            pattern_double=_boolean(details.get("pattern_double")),
            hatch_style=_integer(details.get("hatch_style")),
            area=_number(details.get("area")),
            loops=_objectarx_hatch_loops(details.get("loops") or []),
        )
    if dxf_type == "DIMENSION":
        return DimensionPayload(
            subtype=canonical_dimension_subtype(details.get("dimension_subtype")),
            dimension_text=str(details.get("dimension_text") or ""),
            measurement=_number(details.get("measurement")),
            text_position=_number_list(details.get("text_position")),
            text_rotation=_number(details.get("text_rotation")),
            normal=_number_list(details.get("normal")),
            elevation=_number(details.get("elevation")),
            style_ref=_reference_dict(details.get("dimension_style_handle"), None, record_ids),
            dimension_block_ref=_reference_dict(details.get("dimension_block_handle"), None, record_ids),
            definition_points=_objectarx_definition_points(details),
        )
    if dxf_type == "BLOCK":
        flag = _integer(_first_dxf_value(database_record, 70)) or 0
        return BlockPayload(
            name=str(_first_dxf_value(database_record, 2) or ""),
            base_point=_number_list(_first_dxf_value(database_record, 10)),
            is_anonymous=bool(flag & 1),
            is_xref=bool(flag & 4),
            is_overlay=bool(flag & 8),
            is_layout=_boolean(_first_dxf_value(database_record, 67)),
        )
    if dxf_type == "BLOCK_RECORD" and block_record is not None:
        return BlockPayload(
            name=str(block_record.get("name") or ""),
            is_anonymous=_boolean(block_record.get("is_anonymous")),
            is_layout=_boolean(block_record.get("is_layout")),
            is_xref=_boolean(block_record.get("is_xref")),
            is_overlay=_boolean(block_record.get("is_overlay")),
            is_unloaded=_boolean(block_record.get("is_unloaded")),
            is_dynamic=_boolean(block_record.get("is_dynamic_block")),
            reference_count=len(block_record.get("reference_handles") or []),
        )
    if dxf_type == "INSERT":
        handle = _normalise_handle((entity or {}).get("handle"))
        referenced_handle = _normalise_handle(details.get("referenced_block_handle"))
        return InsertPayload(
            insertion_point=_number_list(details.get("insertion_point")),
            scale=_number_list(details.get("scale")),
            rotation=_number(details.get("rotation")),
            normal=_number_list(details.get("normal")),
            referenced_block_ref=_reference_dict(
                referenced_handle, names_by_handle.get(referenced_handle), record_ids
            ),
            has_attributes=bool(attributes_by_parent.get(handle)),
            attribute_count=len(attributes_by_parent.get(handle) or []),
            is_dynamic=_boolean(details.get("is_dynamic_block")),
            dynamic_definition_ref=_reference_dict(
                details.get("dynamic_definition_handle"), None, record_ids
            ),
            anonymous_block_ref=_reference_dict(
                details.get("anonymous_block_handle"), None, record_ids
            ),
            dynamic_properties=_normalise_dynamic_properties(
                details.get("dynamic_properties") or []
            ),
        )
    if dxf_type == "LAYOUT" and layout is not None:
        values = layout.get("details") or {}
        block_handle = _normalise_handle(layout.get("block_handle"))
        return LayoutPayload(
            name=str(layout.get("name") or values.get("name") or ""),
            block_ref=_reference_dict(
                block_handle, names_by_handle.get(block_handle), record_ids
            ),
            tab_order=_integer(layout.get("tab_order")),
            tab_selected=_boolean(layout.get("tab_selected")),
            viewport_refs=_reference_dict_list(layout.get("viewport_handles") or [], record_ids),
            limits_min=_number_list(values.get("limits_min")),
            limits_max=_number_list(values.get("limits_max")),
            extents_min=_number_list(values.get("extents_min")),
            extents_max=_number_list(values.get("extents_max")),
            paper_size=_number_list(values.get("paper_size")),
            paper_units=_integer(values.get("paper_units")),
            plot_window=_number_mapping(values.get("plot_window")),
            plot_rotation=_integer(values.get("plot_rotation")),
            plot_scale=_number(values.get("standard_scale")),
        )
    if dxf_type == "VIEWPORT":
        return ViewportPayload(
            number=_integer(details.get("number")),
            on=_boolean(details.get("on")),
            locked=_boolean(details.get("locked")),
            center=_number_list(details.get("center")),
            width=_number(details.get("width")),
            height=_number(details.get("height")),
            view_target=_number_list(details.get("view_target")),
            view_direction=_number_list(details.get("view_direction")),
            view_height=_number(details.get("view_height")),
            view_center=_number_list(details.get("view_center")),
            twist_angle=_number(details.get("twist_angle")),
            lens_length=_number(details.get("lens_length")),
            perspective=_boolean(details.get("perspective")),
            custom_scale=_number(details.get("custom_scale")),
            standard_scale=_integer(details.get("standard_scale")),
            frozen_layer_refs=_reference_dict_list(
                details.get("frozen_layer_handles") or [], record_ids
            ),
        )
    normalized = database_record.get("normalized") or {}
    if dxf_type == "XRECORD":
        xrecord = normalized.get("details") or {}
        return XRecordPayload(
            entries=_resbuf_entries(xrecord.get("rb_chain") or []),
            translate_references=_boolean(xrecord.get("translate_references")),
        )
    return OpaquePayload()


def _build_xdata(
    database_record: Mapping[str, Any],
    record_ids: Mapping[str, str],
    app_handles: Mapping[str, str],
) -> List[XDataPayload]:
    raw_xdata = ((database_record.get("raw") or {}).get("xdata") or {})
    groups: List[XDataPayload] = []
    current_name = ""
    current_items: List[Dict[str, Any]] = []

    def append_group() -> None:
        if not current_name and not current_items:
            return
        app_handle = app_handles.get(current_name) or app_handles.get(current_name.upper()) or ""
        groups.append(
            XDataPayload(
                application_name=current_name,
                application_ref=_source_reference(
                    app_handle, current_name, record_ids
                ),
                items=list(current_items),
            )
        )

    for pair in raw_xdata.get("pairs") or []:
        code = pair.get("group_code")
        if code == 1001:
            append_group()
            current_name = str(pair.get("value") or "")
            current_items = []
            continue
        current_items.append(
            {
                "group_code": code,
                "dwg_type": pair.get("dwg_type"),
                "value": pair.get("value"),
            }
        )
    append_group()
    return groups


def _build_relations(
    *,
    record: SourceRecord,
    database_record: Mapping[str, Any],
    detail: Mapping[str, Any],
    record_ids: Mapping[str, str],
    names_by_handle: Mapping[str, str],
    attributes_by_parent: Mapping[str, List[str]],
) -> Iterable[SourceRelation]:
    entity = detail.get("entity") or {}
    layout = detail.get("layout") or {}
    block_record = detail.get("block_record") or {}
    dictionary_entry = detail.get("dictionary_entry") or {}
    normalized = database_record.get("normalized") or {}
    details = entity.get("details") or {}
    candidates: List[Tuple[str, str, Optional[str]]] = []
    owner_handle = entity.get("owner_handle") or normalized.get("owner_handle") or dictionary_entry.get("owner_handle")
    _append_relation(candidates, "owned_by", owner_handle, names_by_handle.get(_normalise_handle(owner_handle)))
    _append_relation(candidates, "on_layer", entity.get("layer_handle"), entity.get("layer"))
    _append_relation(candidates, "defined_in_block", entity.get("block_handle"), entity.get("block_name"))
    if record.dxf_type == "INSERT":
        referenced_handle = details.get("referenced_block_handle")
        _append_relation(candidates, "references_block", referenced_handle, names_by_handle.get(_normalise_handle(referenced_handle)))
        for attribute_handle in attributes_by_parent.get(record.handle) or []:
            _append_relation(candidates, "has_attribute", attribute_handle, None)
        _append_relation(candidates, "uses_dynamic_definition", details.get("dynamic_definition_handle"), None)
        _append_relation(candidates, "uses_anonymous_block", details.get("anonymous_block_handle"), None)
    extension_handle = entity.get("extension_dictionary_handle") or normalized.get("extension_dictionary_handle")
    _append_relation(candidates, "has_extension_dictionary", extension_handle, None)
    if record.dxf_type in {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}:
        _append_relation(candidates, "uses_style", details.get("text_style_handle"), None)
    if record.dxf_type == "DIMENSION":
        _append_relation(candidates, "uses_dimension_style", details.get("dimension_style_handle"), None)
        _append_relation(candidates, "uses_dimension_block", details.get("dimension_block_handle"), None)
        _append_relation(candidates, "has_dimension_association", details.get("dimension_association_handle"), None)
    if record.dxf_type == "HATCH":
        for handle in details.get("associated_handles") or []:
            _append_relation(candidates, "has_hatch_boundary", handle, None)
    if record.dxf_type == "LAYOUT":
        _append_relation(candidates, "uses_block", layout.get("block_handle"), names_by_handle.get(_normalise_handle(layout.get("block_handle"))))
        for handle in layout.get("viewport_handles") or []:
            _append_relation(candidates, "has_viewport", handle, None)
    if record.dxf_type == "VIEWPORT":
        for handle in details.get("frozen_layer_handles") or []:
            _append_relation(candidates, "freezes_layer", handle, None)
    if record.dxf_type == "BLOCK_RECORD":
        for handle in block_record.get("reference_handles") or []:
            _append_relation(candidates, "has_block_reference", handle, None)
        for handle in block_record.get("anonymous_block_handles") or []:
            _append_relation(candidates, "has_anonymous_block", handle, None)
    for group in record.xdata:
        if group.application_ref:
            _append_relation(
                candidates,
                "has_xdata_application",
                group.application_ref.handle,
                group.application_name,
            )
    yield from _relations_from_candidates(record, candidates, record_ids)


def _relations_from_candidates(
    record: SourceRecord,
    candidates: Iterable[Tuple[str, str, Optional[str]]],
    record_ids: Mapping[str, str],
) -> Iterable[SourceRelation]:
    emitted: Set[Tuple[str, str]] = set()
    for relation_type, target_handle, target_name in candidates:
        key = (relation_type, target_handle)
        if key in emitted:
            continue
        emitted.add(key)
        seed = "|".join(
            [record.artifact_revision_id, ENGINE, record.handle, relation_type, target_handle]
        )
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
        yield SourceRelation(
            source_relation_id="source-relation:" + digest,
            artifact_revision_id=record.artifact_revision_id,
            relation_type=relation_type,
            source_record_id=record.source_record_id,
            source_handle=record.handle,
            target_record_id=record_ids.get(target_handle),
            target_handle=target_handle,
            target_name=target_name,
            raw_ref=record.raw_ref,
        )


def _detail_bundle(
    *,
    handle: str,
    entities: Mapping[str, Tuple[Mapping[str, Any], int]],
    blocks: Mapping[str, Tuple[Mapping[str, Any], int]],
    symbols: Mapping[str, Tuple[Mapping[str, Any], int]],
    layouts: Mapping[str, Tuple[Mapping[str, Any], int]],
    dictionary_entries: Mapping[str, Tuple[Mapping[str, Any], int]],
) -> Dict[str, Any]:
    bundle: Dict[str, Any] = {}
    for key, index, file_name in (
        ("entity", entities, "entities.jsonl"),
        ("block_record", blocks, "block_records.jsonl"),
        ("symbol_record", symbols, "symbol_records.jsonl"),
        ("layout", layouts, "layouts.jsonl"),
        ("dictionary_entry", dictionary_entries, "dictionary_entries.jsonl"),
    ):
        item = index.get(handle)
        if item is not None:
            bundle[key] = item[0]
            bundle.setdefault("detail_refs", []).append(
                RawReference(file=file_name, object_ordinal=item[1], object_index=item[1]).to_dict()
            )
    return bundle


def _engine_payload(
    database_record: Mapping[str, Any], detail: Mapping[str, Any]
) -> Dict[str, Any]:
    runtime = database_record.get("runtime_class") or {}
    normalized = database_record.get("normalized") or {}
    entity = detail.get("entity") or {}
    result: Dict[str, Any] = {
        "runtime_class": {
            "name": runtime.get("name"),
            "application_name": runtime.get("application_name"),
            "parent_class": runtime.get("parent_class"),
            "proxy_flags": runtime.get("proxy_flags"),
        },
        "is_erased": bool(database_record.get("is_erased")),
        "is_effectively_erased": bool(database_record.get("is_effectively_erased")),
        "details_kind": entity.get("details_kind") or normalized.get("details_kind"),
        "details_coverage": entity.get("details_coverage") or normalized.get("details_coverage"),
        "detail_refs": detail.get("detail_refs") or [],
    }
    if entity.get("is_proxy") or normalized.get("is_proxy"):
        result["is_proxy"] = True
    dictionary_entry = detail.get("dictionary_entry") or {}
    if dictionary_entry:
        result["dictionary_path"] = dictionary_entry.get("path")
        result["dictionary_key"] = dictionary_entry.get("key")
    return result


def _objectarx_polyline_vertices(
    values: Iterable[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    vertices: List[Dict[str, Any]] = []
    for value in values:
        point = value.get("point_wcs") or value.get("point_api_3d") or value.get("point_ocs")
        vertices.append(
            {
                "index": value.get("index"),
                "point": _number_list(point),
                "bulge": _number(value.get("bulge")),
                "start_width": _number(value.get("start_width")),
                "end_width": _number(value.get("end_width")),
                "vertex_id": value.get("vertex_identifier"),
            }
        )
    return vertices


def _objectarx_hatch_loops(
    values: Iterable[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    loops: List[Dict[str, Any]] = []
    for value in values:
        loops.append(
            {
                "index": value.get("index"),
                "flags": value.get("loop_type"),
                "representation": value.get("representation"),
                "vertices": value.get("vertices") or [],
                "edges": [
                    {
                        key: item
                        for key, item in edge.items()
                        if not key.endswith("_status") and key != "status"
                    }
                    for edge in value.get("edges") or []
                ],
                "associated_handles": value.get("associated_handles") or [],
            }
        )
    return loops


def _objectarx_definition_points(
    details: Mapping[str, Any],
) -> Dict[str, List[float]]:
    keys = (
        "extension_line_1_point",
        "extension_line_2_point",
        "dimension_line_point",
        "arc_point",
        "center_point",
        "chord_point",
        "far_chord_point",
        "jog_symbol_position",
    )
    return {
        key: value
        for key in keys
        if (value := _number_list(details.get(key))) is not None
    }


def _normalise_dynamic_properties(
    values: Iterable[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    return [
        {
            "name": value.get("name"),
            "description": value.get("description"),
            "units_type": value.get("units_type"),
            "read_only": value.get("read_only"),
            "visible": value.get("visible_in_current_state"),
            "value": (value.get("value") or {}).get("value"),
            "allowed_values": [
                (item.get("value") if isinstance(item, Mapping) else item)
                for item in value.get("allowed_values") or []
            ],
        }
        for value in values
    ]


def _resbuf_entries(values: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "group_code": value.get("group_code"),
            "dwg_type": value.get("dwg_type"),
            "value": value.get("value"),
        }
        for value in values
    ]


def _first_dxf_value(database_record: Mapping[str, Any], group_code: int) -> Any:
    pairs = (((database_record.get("raw") or {}).get("dxf") or {}).get("pairs") or [])
    for pair in pairs:
        if pair.get("group_code") == group_code:
            return pair.get("value")
    return None


def _associated_block_handle(
    dxf_type: str,
    entity: Optional[Mapping[str, Any]],
    layout: Optional[Mapping[str, Any]],
) -> str:
    if dxf_type == "INSERT":
        return _normalise_handle((entity or {}).get("block_handle"))
    if entity is not None:
        return _normalise_handle(entity.get("block_handle"))
    if layout is not None:
        return _normalise_handle(layout.get("block_handle"))
    return ""


def _names_by_handle(
    blocks: Mapping[str, Tuple[Mapping[str, Any], int]],
    symbols: Mapping[str, Tuple[Mapping[str, Any], int]],
    layouts: Mapping[str, Tuple[Mapping[str, Any], int]],
) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for index in (blocks, symbols, layouts):
        for handle, (record, _) in index.items():
            if record.get("name") not in (None, ""):
                result[handle] = str(record["name"])
    return result


def _application_handles(
    symbols: Mapping[str, Tuple[Mapping[str, Any], int]]
) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for handle, (record, _) in symbols.items():
        if record.get("table") != "reg_app":
            continue
        name = str(record.get("name") or "")
        result[name] = handle
        result[name.upper()] = handle
    return result


def _attributes_by_parent(
    entities: Mapping[str, Tuple[Mapping[str, Any], int]]
) -> Mapping[str, List[str]]:
    result: DefaultDict[str, List[str]] = defaultdict(list)
    for handle, (record, _) in entities.items():
        if record.get("composite_role") == "attribute":
            parent = _normalise_handle(record.get("parent_handle"))
            if parent:
                result[parent].append(handle)
    return result


def _indexed_records(path: Path) -> Dict[str, Tuple[Mapping[str, Any], int]]:
    result: Dict[str, Tuple[Mapping[str, Any], int]] = {}
    for ordinal, record in enumerate(_read_jsonl(path)):
        handle = _normalise_handle(record.get("handle"))
        if handle:
            result[handle] = (record, ordinal)
    return result


def _append_relation(
    candidates: List[Tuple[str, str, Optional[str]]],
    relation_type: str,
    handle: Any,
    name: Any,
) -> None:
    target_handle = _normalise_handle(handle)
    if target_handle:
        candidates.append(
            (relation_type, target_handle, str(name) if name not in (None, "") else None)
        )


def _source_reference(
    handle: Any, name: Any, record_ids: Mapping[str, str]
) -> Optional[SourceReference]:
    normalised = _normalise_handle(handle)
    if not normalised:
        return None
    return SourceReference(
        handle=normalised,
        source_record_id=record_ids.get(normalised),
        name=str(name) if name not in (None, "") else None,
    )


def _reference_dict(
    handle: Any, name: Any, record_ids: Mapping[str, str]
) -> Optional[Dict[str, Any]]:
    reference = _source_reference(handle, name, record_ids)
    return reference.to_dict() if reference else None


def _reference_dict_list(
    handles: Iterable[Any], record_ids: Mapping[str, str]
) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    for handle in handles:
        reference = _reference_dict(handle, None, record_ids)
        if reference:
            result.append(reference)
    return result


def _record_id(source_sha256: str, handle: str) -> str:
    return "source-record:{}:{}:{}".format(ENGINE, source_sha256[:16], handle)


def _normalise_handle(value: Any) -> str:
    if value in (None, "", 0):
        return ""
    if isinstance(value, int):
        return format(value, "X") if value > 0 else ""
    return str(value).strip().upper().removeprefix("0X")


def _number_mapping(value: Any) -> Optional[Dict[str, float]]:
    if not isinstance(value, Mapping):
        return None
    return {
        str(key): float(item)
        for key, item in value.items()
        if isinstance(item, (int, float)) and not isinstance(item, bool)
    }


def _number(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _integer(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _boolean(value: Any) -> Optional[bool]:
    if value is None:
        return None
    return bool(value)


def _number_list(value: Any) -> Optional[List[float]]:
    if not isinstance(value, list):
        return None
    return [float(item) for item in value]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source_file:
        while True:
            chunk = source_file.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as source_file:
        return json.load(source_file)


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    iter_jsonl_strict as _read_jsonl,
    write_json as _write_json,
)


def _write_json_line_file(path: Path, value: Mapping[str, Any]) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def _write_json_line(destination: Any, value: Mapping[str, Any]) -> None:
    destination.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    destination.write("\n")
