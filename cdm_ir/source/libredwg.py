"""LibreDWG adapter for the complete CDM-IR typed source fact interface."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Union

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


ENGINE = "libredwg"
DIMENSION_DXF_TYPES = frozenset(
    {"DIMENSION", "DIMENSION_LINEAR", "DIMENSION_ALIGNED", "DIMENSION_ANG2LN"}
)
TYPED_DXF_TYPES = frozenset(
    {
        "LINE",
        "ARC",
        "CIRCLE",
        "LWPOLYLINE",
        "HATCH",
        "TEXT",
        "MTEXT",
        "ATTRIB",
        "ATTDEF",
        "BLOCK",
        "BLOCK_HEADER",
        "INSERT",
        "LAYOUT",
        "VIEWPORT",
        "XRECORD",
        *DIMENSION_DXF_TYPES,
    }
)


def build_source_facts(
    source_root: Union[str, Path],
    output_dir: Union[str, Path],
    source_dwg: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Compile a LibreDWG result package into the common L1 fact package."""

    source_path = Path(source_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    upstream_manifest = _read_json(source_path / "manifest.json")
    raw_export = _read_json(source_path / upstream_manifest["raw"]["file"])
    envelopes = list(_read_jsonl(source_path / "objects.jsonl"))
    raw_objects = raw_export["OBJECTS"]

    source_sha256 = _resolve_source_sha256(source_dwg, upstream_manifest)
    artifact_id = "drawing-artifact:sha256:" + source_sha256[:24]
    artifact_revision_id = "artifact-revision:sha256:" + source_sha256
    header = raw_export.get("HEADER") or {}
    coordinate_frame = make_coordinate_frame(
        source_sha256=source_sha256,
        artifact_revision_id=artifact_revision_id,
        unit_code=int(header.get("INSUNITS") or 0),
        measurement_system=_integer(header.get("MEASUREMENT")),
    )
    record_ids = {
        _normalise_handle(envelope.get("handle")): _record_id(
            source_sha256, _normalise_handle(envelope.get("handle"))
        )
        for envelope in envelopes
        if _normalise_handle(envelope.get("handle"))
    }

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
        for envelope in envelopes:
            raw_ref = _raw_reference(envelope)
            raw_object = raw_objects[raw_ref.object_ordinal]
            record = _build_record(
                envelope=envelope,
                raw_object=raw_object,
                raw_ref=raw_ref,
                source_sha256=source_sha256,
                artifact_revision_id=artifact_revision_id,
                coordinate_frame_id=coordinate_frame.coordinate_frame_id,
                record_ids=record_ids,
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
                envelope=envelope,
                raw_object=raw_object,
                record_ids=record_ids,
            ):
                _write_json_line(relation_file, relation.to_dict())
                relation_counts[relation.relation_type] += 1

    _write_json_line_file(frame_path, coordinate_frame.to_dict())
    typed_records = len(envelopes) - payload_counts.get("OpaquePayload", 0)
    summary = {
        "schema_version": SCHEMA_VERSION,
        "artifact_revision_id": artifact_revision_id,
        "records": {
            "total": len(envelopes),
            "typed": typed_records,
            "opaque": payload_counts.get("OpaquePayload", 0),
            "by_payload": dict(sorted(payload_counts.items())),
            "by_dxf_type": dict(sorted(dxf_counts.items())),
            "opaque_by_dxf_type": dict(sorted(opaque_dxf_counts.items())),
        },
        "xdata": {"groups": xdata_group_count},
        "hashes": {
            "content": len(envelopes),
            "semantic_content": len(envelopes),
            "geometry": geometry_hash_count,
        },
        "relations": {
            "total": sum(relation_counts.values()),
            "by_type": dict(sorted(relation_counts.items())),
        },
    }
    source_capabilities = {
        "native_binary_decode": True,
        "persistent_object_identity": True,
        "typed_payloads": sorted(TYPED_DXF_TYPES),
        "typed_xdata": True,
        "lossless_xrecord_entries": True,
        "raw_record_reference": "raw/libredwg.json object ordinal",
        "dynamic_block_runtime_values": False,
        "erased_object_state": False,
        "fusion_hashes": ["semantic_content_hash", "geometry_hash"],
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
            "dwg_path": upstream_manifest["source"]["path"],
            "dwg_sha256": source_sha256,
            "dwg_version": upstream_manifest["source"].get("dwg_version"),
            "parser_result_root": str(source_path),
            "consumed_inputs": ["manifest.json", "objects.jsonl", upstream_manifest["raw"]["file"]],
        },
        "source_capabilities": source_capabilities,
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
    envelope: Mapping[str, Any],
    raw_object: Mapping[str, Any],
    raw_ref: RawReference,
    source_sha256: str,
    artifact_revision_id: str,
    coordinate_frame_id: str,
    record_ids: Mapping[str, str],
) -> SourceRecord:
    handle = _normalise_handle(envelope.get("handle"))
    dxf_type = str(envelope.get("dxf") or envelope.get("source_type") or "UNKNOWN")
    payload = _build_payload(dxf_type, envelope, raw_object, record_ids)
    xdata = _build_xdata(envelope, record_ids)
    owner = _source_reference(
        envelope.get("owner_handle"), envelope.get("owner_name"), record_ids
    )
    layer = _source_reference(
        envelope.get("layer_handle"), envelope.get("layer"), record_ids
    )
    if dxf_type == "INSERT":
        block = _source_reference(
            envelope.get("owner_handle"), envelope.get("owner_name"), record_ids
        )
    else:
        block = _source_reference(
            envelope.get("block_handle"), envelope.get("block"), record_ids
        )
    record_kind = str(envelope["record_kind"])
    class_name = str(envelope.get("class") or "")
    capabilities = ["typed_payload"] if payload.kind != "OpaquePayload" else []
    if xdata:
        capabilities.append("typed_xdata")
    private_payload = envelope.get("private_payload") or {}
    engine_payload: Dict[str, Any] = {"type_code": envelope.get("type_code")}
    if envelope.get("is_unknown"):
        engine_payload["is_unknown"] = True
    if private_payload.get("present"):
        engine_payload["private_payload"] = private_payload
        capabilities.append("opaque_private_payload_reference")
    return SourceRecord(
        source_record_id=_record_id(source_sha256, handle),
        artifact_revision_id=artifact_revision_id,
        engine=ENGINE,
        source_ordinal=int(envelope["source_ordinal"]),
        source_index=int(envelope["source_index"]),
        record_kind=record_kind,
        handle=handle,
        content_hash=compute_content_hash(
            record_kind=record_kind,
            dxf_type=("DIMENSION" if dxf_type in DIMENSION_DXF_TYPES else dxf_type),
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
        source_type=str(envelope.get("source_type") or dxf_type),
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
    dxf_type: str,
    envelope: Mapping[str, Any],
    raw: Mapping[str, Any],
    record_ids: Mapping[str, str],
) -> Payload:
    style_value = _reference_dict(_handle_from_raw(raw.get("style")), None, record_ids)
    if dxf_type == "TEXT":
        return TextPayload(
            value=str(raw.get("text_value") or envelope.get("text") or ""),
            insertion_point=_number_list(raw.get("ins_pt")),
            alignment_point=_number_list(raw.get("alignment_pt")),
            height=_number(raw.get("height")),
            rotation=_number(raw.get("rotation")),
            width_factor=_number(raw.get("width_factor")),
            oblique_angle=_number(raw.get("oblique_angle")),
            horizontal_alignment=_integer(raw.get("horiz_alignment")),
            vertical_alignment=_integer(raw.get("vert_alignment")),
            normal=_number_list(raw.get("extrusion")),
            style_ref=style_value,
        )
    if dxf_type == "MTEXT":
        contents = str(raw.get("text") or envelope.get("text") or "")
        return MTextPayload(
            contents=contents,
            plain_text=contents,
            insertion_point=_number_list(raw.get("ins_pt")),
            x_axis_direction=_number_list(raw.get("x_axis_dir")),
            normal=_number_list(raw.get("extrusion")),
            rotation=_number(raw.get("rotation")),
            text_height=_number(raw.get("text_height")),
            rectangle_width=_number(raw.get("rect_width")),
            rectangle_height=_number(raw.get("rect_height")),
            extents_width=_number(raw.get("extents_width")),
            extents_height=_number(raw.get("extents_height")),
            attachment=_integer(raw.get("attachment")),
            flow_direction=_integer(raw.get("flow_dir")),
            line_spacing_style=_integer(raw.get("linespace_style")),
            line_spacing_factor=_number(raw.get("linespace_factor")),
            background_fill_flag=_integer(raw.get("bg_fill_flag")),
            style_ref=style_value,
        )
    if dxf_type in {"ATTRIB", "ATTDEF"}:
        common = {
            "tag": str(raw.get("tag") or ""),
            "insertion_point": _number_list(raw.get("ins_pt")),
            "alignment_point": _number_list(raw.get("alignment_pt")),
            "height": _number(raw.get("height")),
            "rotation": _number(raw.get("rotation")),
            "width_factor": _number(raw.get("width_factor")),
            "horizontal_alignment": _integer(raw.get("horiz_alignment")),
            "vertical_alignment": _integer(raw.get("vert_alignment")),
            "invisible": bool(int(raw.get("flags") or 0) & 1),
            "constant": bool(int(raw.get("flags") or 0) & 2),
            "verifiable": bool(int(raw.get("flags") or 0) & 4),
            "preset": bool(int(raw.get("flags") or 0) & 8),
            "locked_in_block": _boolean(raw.get("is_locked_in_block")),
            "position_locked": _boolean(raw.get("lock_position_flag")),
            "normal": _number_list(raw.get("extrusion")),
            "style_ref": style_value,
        }
        if dxf_type == "ATTRIB":
            return AttributePayload(
                value=str(raw.get("text_value") or envelope.get("text") or ""),
                **common,
            )
        return AttributeDefinitionPayload(
            prompt=str(raw.get("prompt") or ""),
            default_value=str(raw.get("default_value") or ""),
            **common,
        )
    if dxf_type == "LINE":
        start = _number_list(raw.get("start"))
        end = _number_list(raw.get("end"))
        return LinePayload(
            start=start,
            end=end,
            length=_distance(start, end),
            thickness=_number(raw.get("thickness")),
            normal=_number_list(raw.get("extrusion")),
        )
    if dxf_type == "ARC":
        radius = _number(raw.get("radius"))
        start_angle = _number(raw.get("start_angle"))
        end_angle = _number(raw.get("end_angle"))
        total_angle = _positive_angle(start_angle, end_angle)
        return ArcPayload(
            center=_number_list(raw.get("center")),
            radius=radius,
            start_angle=start_angle,
            end_angle=end_angle,
            total_angle=total_angle,
            length=(radius * total_angle if radius is not None and total_angle is not None else None),
            thickness=_number(raw.get("thickness")),
            normal=_number_list(raw.get("extrusion")),
        )
    if dxf_type == "CIRCLE":
        radius = _number(raw.get("radius"))
        return CirclePayload(
            center=_number_list(raw.get("center")),
            radius=radius,
            diameter=(radius * 2 if radius is not None else None),
            circumference=(radius * 2 * math.pi if radius is not None else None),
            thickness=_number(raw.get("thickness")),
            normal=_number_list(raw.get("extrusion")),
        )
    if dxf_type == "LWPOLYLINE":
        return PolylinePayload(
            closed=bool(int(raw.get("flag") or 0) & 1),
            elevation=_number(raw.get("elevation")),
            thickness=_number(raw.get("thickness")),
            normal=_number_list(raw.get("extrusion")),
            constant_width=_number(raw.get("const_width")),
            vertices=_libredwg_polyline_vertices(raw),
        )
    if dxf_type == "HATCH":
        return HatchPayload(
            elevation=_first_number(raw.get("elevation")),
            normal=_number_list(raw.get("extrusion")),
            associative=_boolean(raw.get("is_associative")),
            solid_fill=_boolean(raw.get("is_solid_fill")),
            gradient=_boolean(raw.get("is_gradient_fill")),
            pattern_type=_integer(raw.get("pattern_type")),
            pattern_name=str(raw.get("name") or ""),
            pattern_angle=_number(raw.get("angle") if raw.get("angle") is not None else raw.get("pattern_angle")),
            hatch_style=_integer(raw.get("style")),
            loops=_libredwg_hatch_loops(raw.get("paths") or []),
        )
    if dxf_type in DIMENSION_DXF_TYPES:
        return DimensionPayload(
            subtype=canonical_dimension_subtype(dxf_type=dxf_type),
            dimension_text=str(raw.get("user_text") or ""),
            measurement=_number(raw.get("act_measurement")),
            text_position=_number_list(raw.get("text_midpt")),
            text_rotation=_number(raw.get("text_rotation")),
            normal=_number_list(raw.get("extrusion")),
            elevation=_number(raw.get("elevation")),
            style_ref=_reference_dict(_handle_from_raw(raw.get("dimstyle")), None, record_ids),
            dimension_block_ref=_reference_dict(_handle_from_raw(raw.get("block")), None, record_ids),
            definition_points=_definition_points(raw),
        )
    if dxf_type in {"BLOCK", "BLOCK_HEADER"}:
        members = raw.get("entities") or []
        return BlockPayload(
            name=str(raw.get("name") or ""),
            base_point=_number_list(raw.get("base_pt")),
            is_anonymous=_boolean(raw.get("anonymous")),
            is_layout=_boolean(raw.get("layout")),
            is_xref=_boolean(raw.get("blkisxref")),
            is_overlay=_boolean(raw.get("xrefoverlaid")),
            is_unloaded=(not bool(raw.get("xref_loaded"))) if raw.get("blkisxref") else None,
            member_count=len(members) if members else None,
        )
    if dxf_type == "INSERT":
        attributes = raw.get("attribs") or []
        return InsertPayload(
            insertion_point=_number_list(raw.get("ins_pt")),
            scale=_number_list(raw.get("scale")),
            rotation=_number(raw.get("rotation")),
            normal=_number_list(raw.get("extrusion")),
            referenced_block_ref=_reference_dict(
                _handle_from_raw(raw.get("block_header")), envelope.get("block"), record_ids
            ),
            has_attributes=bool(raw.get("has_attribs")),
            attribute_count=len(attributes),
        )
    if dxf_type == "LAYOUT":
        viewport_handles = [_handle_from_raw(raw.get("active_viewport"))]
        return LayoutPayload(
            name=str(raw.get("layout_name") or ""),
            block_ref=_reference_dict(_handle_from_raw(raw.get("block_header")), None, record_ids),
            tab_order=_integer(raw.get("tab_order")),
            viewport_refs=_reference_dict_list(viewport_handles, record_ids),
            limits_min=_number_list(raw.get("LIMMIN")),
            limits_max=_number_list(raw.get("LIMMAX")),
            extents_min=_number_list(raw.get("EXTMIN")),
            extents_max=_number_list(raw.get("EXTMAX")),
            paper_size=_layout_paper_size(raw),
            paper_units=_integer(_plotsetting(raw, "paper_units")),
            plot_rotation=_integer(_plotsetting(raw, "plot_rotation_mode")),
            plot_scale=_number(_plotsetting(raw, "std_scale_factor")),
        )
    if dxf_type == "VIEWPORT":
        return ViewportPayload(
            center=_number_list(raw.get("center")),
            width=_number(raw.get("width")),
            height=_number(raw.get("height")),
            view_target=_number_list(raw.get("view_target")),
            view_direction=_number_list(raw.get("VIEWDIR")),
            view_height=_number(raw.get("VIEWSIZE")),
            view_center=_number_list(raw.get("VIEWCTR")),
            twist_angle=_number(raw.get("VIEWTWIST")),
            lens_length=_number(raw.get("LENSLENGTH")),
        )
    if dxf_type == "XRECORD":
        return XRecordPayload(
            entries=_xrecord_entries(raw.get("xdata")),
            declared_size=_integer(raw.get("xdata_size")),
            cloning_flag=_integer(raw.get("cloning")),
        )
    return OpaquePayload()


def _build_xdata(
    envelope: Mapping[str, Any], record_ids: Mapping[str, str]
) -> List[XDataPayload]:
    groups: List[XDataPayload] = []
    for group in envelope.get("xdata") or []:
        app_handle = _normalise_handle(group.get("app_handle"))
        app_name = str(group.get("app_name") or "")
        app_ref = _source_reference(app_handle, app_name, record_ids)
        items = [
            {"group_code": item.get("code"), "value": item.get("value")}
            for item in group.get("items") or []
        ]
        groups.append(
            XDataPayload(
                application_name=app_name,
                application_ref=app_ref,
                declared_size=_integer(group.get("declared_size")),
                items=items,
            )
        )
    return groups


def _build_relations(
    *,
    record: SourceRecord,
    envelope: Mapping[str, Any],
    raw_object: Mapping[str, Any],
    record_ids: Mapping[str, str],
) -> Iterable[SourceRelation]:
    candidates: List[Tuple[str, str, Optional[str]]] = []
    _append_relation(candidates, "owned_by", envelope.get("owner_handle"), envelope.get("owner_name"))
    _append_relation(candidates, "on_layer", envelope.get("layer_handle"), envelope.get("layer"))
    _append_relation(
        candidates,
        "defined_in_block",
        envelope.get("owner_handle"),
        envelope.get("owner_name"),
    )
    if record.dxf_type == "INSERT":
        _append_relation(
            candidates,
            "references_block",
            _handle_from_raw(raw_object.get("block_header")),
            envelope.get("block"),
        )
    _append_relation(candidates, "has_extension_dictionary", envelope.get("extension_dictionary_handle"), None)
    for group in envelope.get("xdata") or []:
        _append_relation(candidates, "has_xdata_application", group.get("app_handle"), group.get("app_name"))
    if record.dxf_type in {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}:
        _append_relation(candidates, "uses_style", _handle_from_raw(raw_object.get("style")), None)
    if record.dxf_type == "INSERT":
        for attribute_ref in raw_object.get("attribs") or []:
            _append_relation(candidates, "has_attribute", _handle_from_raw(attribute_ref), None)
    if record.dxf_type in DIMENSION_DXF_TYPES:
        _append_relation(candidates, "uses_dimension_style", _handle_from_raw(raw_object.get("dimstyle")), None)
        _append_relation(candidates, "uses_dimension_block", _handle_from_raw(raw_object.get("block")), None)
    if record.dxf_type == "HATCH":
        for path in raw_object.get("paths") or []:
            for boundary_ref in path.get("boundary_handles") or []:
                _append_relation(candidates, "has_hatch_boundary", _handle_from_raw(boundary_ref), None)
    if record.dxf_type == "LAYOUT":
        _append_relation(candidates, "uses_block", _handle_from_raw(raw_object.get("block_header")), None)
        _append_relation(candidates, "has_viewport", _handle_from_raw(raw_object.get("active_viewport")), None)
    if record.dxf_type == "BLOCK_HEADER":
        for member_ref in raw_object.get("entities") or []:
            _append_relation(candidates, "contains_entity", _handle_from_raw(member_ref), None)
    if record.dxf_type == "XRECORD":
        for reactor_ref in raw_object.get("reactors") or []:
            _append_relation(candidates, "has_reactor", _handle_from_raw(reactor_ref), None)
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
        relation_seed = "|".join(
            [record.artifact_revision_id, ENGINE, record.handle, relation_type, target_handle]
        )
        digest = hashlib.sha256(relation_seed.encode("utf-8")).hexdigest()[:24]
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


def _libredwg_polyline_vertices(raw: Mapping[str, Any]) -> List[Dict[str, Any]]:
    points = raw.get("points") or []
    bulges = raw.get("bulges") or []
    widths = raw.get("widths") or []
    vertex_ids = raw.get("vertexids") or []
    vertices: List[Dict[str, Any]] = []
    for index, point in enumerate(points):
        vertex: Dict[str, Any] = {"index": index, "point": _number_list(point)}
        if index < len(bulges):
            vertex["bulge"] = bulges[index]
        if index < len(widths):
            start_width, end_width = _polyline_width_pair(widths[index])
            vertex["start_width"] = start_width
            vertex["end_width"] = end_width
        if index < len(vertex_ids):
            vertex["vertex_id"] = vertex_ids[index]
        vertices.append(vertex)
    return vertices


def _libredwg_hatch_loops(paths: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    loops: List[Dict[str, Any]] = []
    for index, path in enumerate(paths):
        edges: List[Dict[str, Any]] = []
        vertices: List[Dict[str, Any]] = []
        for segment in path.get("segs") or []:
            curve_type = int(segment.get("curve_type") or 0)
            if curve_type == 1:
                edges.append(
                    {
                        "kind": "line",
                        "start": _number_list(segment.get("first_endpoint")),
                        "end": _number_list(segment.get("second_endpoint")),
                    }
                )
            else:
                edges.append(
                    {
                        "kind": "curve_type_{}".format(curve_type),
                        "parameters": {
                            key: value for key, value in segment.items() if key != "curve_type"
                        },
                    }
                )
        for point_index, point in enumerate(path.get("points") or []):
            vertices.append({"index": point_index, "point": _number_list(point)})
        for point_index, node in enumerate(path.get("polyline_paths") or []):
            if not isinstance(node, Mapping):
                continue
            vertices.append(
                {
                    "index": point_index,
                    "point": _number_list(node.get("point")),
                }
            )
        representation = "vertices" if vertices and not edges else "edges"
        loop: Dict[str, Any] = {
            "index": index,
            "flags": path.get("flag"),
            "representation": representation,
            "edges": edges,
            "associated_handles": [
                _handle_from_raw(value) for value in path.get("boundary_handles") or []
            ],
        }
        if vertices:
            loop["vertices"] = vertices
        loops.append(loop)
    return loops


def _definition_points(raw: Mapping[str, Any]) -> Dict[str, List[float]]:
    keys = (
        "def_pt",
        "xline1_pt",
        "xline2_pt",
        "first_arc_pt",
        "leader1_pt",
        "leader2_pt",
        "arc_pt",
    )
    return {
        key: value
        for key in keys
        if (value := _number_list(raw.get(key))) is not None
    }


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
    references = [
        _reference_dict(handle, None, record_ids)
        for handle in handles
        if _normalise_handle(handle)
    ]
    return [reference for reference in references if reference is not None]


def _raw_reference(envelope: Mapping[str, Any]) -> RawReference:
    raw_ref = envelope["raw_ref"]
    return RawReference(
        file=str(raw_ref["file"]),
        object_ordinal=int(raw_ref["object_ordinal"]),
        object_index=int(raw_ref["object_index"]),
    )


def _record_id(source_sha256: str, handle: str) -> str:
    return "source-record:{}:{}:{}".format(ENGINE, source_sha256[:16], handle)


def _handle_from_raw(value: Any) -> str:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and value:
        candidate = value[-1]
        if isinstance(candidate, int) and candidate > 0:
            return format(candidate, "X")
    return ""


def _normalise_handle(value: Any) -> str:
    if value in (None, "", 0):
        return ""
    if isinstance(value, int):
        return format(value, "X") if value > 0 else ""
    return str(value).strip().upper().removeprefix("0X")


def _xrecord_entries(value: Any) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    for item in value or []:
        if isinstance(item, list) and len(item) >= 2:
            entry_value: Any = item[1] if len(item) == 2 else item[1:]
            entries.append({"group_code": item[0], "value": entry_value})
        else:
            entries.append({"value": item})
    return entries


def _distance(start: Optional[List[float]], end: Optional[List[float]]) -> Optional[float]:
    if start is None or end is None or len(start) != len(end):
        return None
    return math.sqrt(sum((right - left) ** 2 for left, right in zip(start, end)))


def _positive_angle(start: Optional[float], end: Optional[float]) -> Optional[float]:
    if start is None or end is None:
        return None
    value = end - start
    return value if value >= 0 else value + 2 * math.pi


def _first_number(value: Any) -> Optional[float]:
    if isinstance(value, list) and value:
        return _number(value[0])
    return _number(value)


def _plotsetting(raw: Mapping[str, Any], key: str) -> Any:
    nested = raw.get("plotsettings")
    if isinstance(nested, Mapping) and key in nested:
        return nested.get(key)
    return raw.get(f"plotsettings.{key}")


def _layout_paper_size(raw: Mapping[str, Any]) -> Optional[List[float]]:
    width = _number(_plotsetting(raw, "paper_width"))
    height = _number(_plotsetting(raw, "paper_height"))
    if width is not None and height is not None:
        return [width, height]
    return _number_list(_plotsetting(raw, "paper_size"))


def _resolve_source_sha256(
    source_dwg: Optional[Union[str, Path]],
    upstream_manifest: Mapping[str, Any],
) -> str:
    candidates: list[Path] = []
    if source_dwg:
        candidates.append(Path(source_dwg).expanduser())
    source_meta = upstream_manifest.get("source") or {}
    for key in ("dwg_path", "path", "file"):
        value = source_meta.get(key)
        if value:
            candidates.append(Path(value).expanduser())
    for path in candidates:
        if path.is_file():
            return _sha256_file(path)
    return str(source_meta.get("sha256") or "")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source_file:
        while True:
            chunk = source_file.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _polyline_width_pair(width: Any) -> tuple[Any, Any]:
    if isinstance(width, Mapping):
        return (
            width.get("start") or width.get("start_width"),
            width.get("end") or width.get("end_width"),
        )
    if isinstance(width, (list, tuple)) and len(width) >= 2:
        return width[0], width[1]
    return width, width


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
