"""Normalize LibreDWG JSON without changing the raw fact layer."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

from . import PARSER_NAME, PARSER_VERSION, SCHEMA_VERSION


TEXT_TYPES = {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}
GEOMETRY_KEYS = (
    "position",
    "x",
    "y",
    "z",
    "start",
    "end",
    "points",
    "vertices",
    "bulges",
    "start_widths",
    "end_widths",
    "const_width",
    "center",
    "radius",
    "start_angle",
    "end_angle",
    "sm_axis",
    "major_axis",
    "axis_ratio",
    "fit_pts",
    "ctrl_pts",
    "control_points",
    "knots",
    "weights",
    "degree",
    "closed",
    "corner1",
    "corner2",
    "corner3",
    "corner4",
    "ins_pt",
    "alignment_pt",
    "scale",
    "rotation",
    "extrusion",
    "elevation",
    "thickness",
    "height",
    "width",
    "text_height",
    "extents_height",
    "extents_width",
    "paths",
    "seeds",
    "deflines",
    "def_pt",
    "xline1_pt",
    "xline2_pt",
    "xline1start_pt",
    "xline1end_pt",
    "xline2start_pt",
    "xline2end_pt",
    "text_midpt",
    "act_measurement",
    "user_text",
    "dim_rotation",
    "text_rotation",
    "horiz_dir",
    "oblique_angle",
    "view_target",
    "VIEWCTR",
    "VIEWDIR",
    "clip_boundary_type",
    "clip_verts",
)


class NormalizationError(ValueError):
    """The raw JSON cannot satisfy the LibreDWG fact-layer contract."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_handle(value: Any) -> str:
    """Return an absolute uppercase hexadecimal handle or an empty string."""

    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, list):
        if not value:
            return ""
        return normalize_handle(value[-1])
    if isinstance(value, dict):
        for key in ("absolute", "value", "handle"):
            if key in value:
                return normalize_handle(value[key])
        return ""
    if isinstance(value, int):
        return f"{value:X}" if value > 0 else ""
    if isinstance(value, str):
        text = value.strip().upper()
        if text.startswith("0X"):
            text = text[2:]
        try:
            number = int(text, 16)
        except ValueError:
            return ""
        return f"{number:X}" if number > 0 else ""
    return ""


def _declared_type(record: dict[str, Any]) -> str:
    value = record.get("entity") or record.get("object") or "UNKNOWN"
    return str(value).upper()


def _class_map(classes: Iterable[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    result: dict[int, dict[str, Any]] = {}
    for record in classes:
        try:
            number = int(record["number"])
        except (KeyError, TypeError, ValueError):
            continue
        result[number] = record
    return result


def _handle_names(objects: Iterable[dict[str, Any]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for record in objects:
        handle = normalize_handle(record.get("handle"))
        name = record.get("name") or record.get("layout_name")
        if handle and isinstance(name, str):
            result[handle] = name
    return result


def _appid_names(objects: Iterable[dict[str, Any]]) -> dict[str, str]:
    return {
        normalize_handle(record.get("handle")): str(record["name"])
        for record in objects
        if _declared_type(record) == "APPID"
        and normalize_handle(record.get("handle"))
        and isinstance(record.get("name"), str)
    }


def _xdata_groups(
    record: dict[str, Any], appids: dict[str, str]
) -> list[dict[str, Any]]:
    raw_items = record.get("eed")
    if not isinstance(raw_items, list):
        return []
    groups: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        app_handle = normalize_handle(item.get("handle"))
        if app_handle or current is None:
            current = {
                "app_handle": app_handle,
                "app_name": appids.get(app_handle, ""),
                "declared_size": item.get("size"),
                "items": [],
            }
            groups.append(current)
        current["items"].append(
            {
                "code": item.get("code"),
                "value": item.get("value"),
            }
        )
    return groups


def _type_identity(
    record: dict[str, Any], classes: dict[int, dict[str, Any]]
) -> tuple[str, str, str, str, bool]:
    source_type = _declared_type(record)
    try:
        type_code = int(record.get("type"))
    except (TypeError, ValueError):
        type_code = -1
    class_record = classes.get(type_code, {})
    is_unknown = source_type.startswith("UNKNOWN")
    dxf = source_type
    class_name = str(record.get("_subclass") or source_type)
    application = ""
    if class_record:
        application = str(class_record.get("appname") or "")
        if is_unknown:
            dxf = str(class_record.get("dxfname") or source_type)
            class_name = str(class_record.get("cppname") or class_name)
    return source_type, dxf, class_name, application, is_unknown


def _reference(record: dict[str, Any], *keys: str) -> str:
    for key in keys:
        if key in record:
            handle = normalize_handle(record.get(key))
            if handle:
                return handle
    return ""


def _text_value(record: dict[str, Any], dxf: str) -> str | None:
    if dxf not in TEXT_TYPES:
        return None
    for key in ("text_value", "text"):
        value = record.get(key)
        if isinstance(value, str):
            return value
    return ""


def _geometry(record: dict[str, Any]) -> dict[str, Any]:
    geometry = {key: record[key] for key in GEOMETRY_KEYS if key in record}
    if _declared_type(record) == "POINT" and all(
        key in record for key in ("x", "y", "z")
    ):
        geometry["position"] = [record["x"], record["y"], record["z"]]
    return geometry


def normalize_record(
    record: dict[str, Any],
    source_ordinal: int,
    classes: dict[int, dict[str, Any]],
    names: dict[str, str],
    appids: dict[str, str],
    raw_file: str,
) -> dict[str, Any]:
    source_type, dxf, class_name, application, is_unknown = _type_identity(
        record, classes
    )
    layer_handle = _reference(record, "layer")
    owner_handle = _reference(record, "ownerhandle", "owner")
    block_definition_handle = (
        _reference(record, "block_header") if dxf == "INSERT" else ""
    )
    dimension_graphics_block_handle = (
        _reference(record, "block") if dxf.startswith("DIMENSION") else ""
    )
    layout_block_handle = (
        _reference(record, "block_header") if dxf == "LAYOUT" else ""
    )
    legacy_block_handle = (
        block_definition_handle
        or dimension_graphics_block_handle
        or layout_block_handle
    )
    attribute_owner_handle = owner_handle if dxf == "ATTRIB" else ""
    dimension_style_handle = _reference(record, "dimstyle")
    text_style_handle = _reference(record, "style")
    linetype_handle = _reference(record, "ltype")
    material_handle = _reference(record, "material")
    extension_dictionary_handle = _reference(record, "xdicobjhandle")
    text = _text_value(record, dxf)
    private_bits = record.get("num_unknown_bits")
    if not isinstance(private_bits, int):
        private_bits = 0
    normalized: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "engine": "libredwg",
        "source_ordinal": source_ordinal,
        "source_index": record.get("index"),
        "record_kind": "entity" if "entity" in record else "object",
        "handle": normalize_handle(record.get("handle")),
        "type_code": record.get("type"),
        "source_type": source_type,
        "dxf": dxf,
        "class": class_name,
        "application": application,
        "is_unknown": is_unknown,
        "owner_handle": owner_handle,
        "owner_name": names.get(owner_handle, ""),
        "layer_handle": layer_handle,
        "layer": names.get(layer_handle, ""),
        "block_definition_handle": block_definition_handle,
        "block_definition": names.get(block_definition_handle, ""),
        "dimension_graphics_block_handle": dimension_graphics_block_handle,
        "dimension_graphics_block": names.get(
            dimension_graphics_block_handle, ""
        ),
        "layout_block_handle": layout_block_handle,
        "layout_block": names.get(layout_block_handle, ""),
        "block_handle": legacy_block_handle,
        "block": names.get(legacy_block_handle, ""),
        "attribute_owner_handle": attribute_owner_handle,
        "dimension_style_handle": dimension_style_handle,
        "text_style_handle": text_style_handle,
        "linetype_handle": linetype_handle,
        "material_handle": material_handle,
        "extension_dictionary_handle": extension_dictionary_handle,
        "text": text,
        "geometry": _geometry(record),
        "xdata": _xdata_groups(record, appids),
        "private_payload": {
            "opaque_bits": private_bits,
            "present": private_bits > 0 or bool(record.get("unknown_bits")),
        },
        "raw_ref": {
            "file": raw_file,
            "object_ordinal": source_ordinal,
            "object_index": record.get("index"),
        },
    }
    return normalized


def _write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _write_jsonl(path: Path, records: Iterable[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
            stream.write("\n")


def load_raw_document(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise NormalizationError(f"cannot read LibreDWG JSON: {path}: {error}") from error
    if not isinstance(value, dict):
        raise NormalizationError("LibreDWG root must be a JSON object")
    if not isinstance(value.get("OBJECTS"), list):
        raise NormalizationError("LibreDWG JSON is missing the OBJECTS array")
    if not isinstance(value.get("CLASSES", []), list):
        raise NormalizationError("LibreDWG CLASSES must be an array")
    invalid_objects = [
        index for index, item in enumerate(value["OBJECTS"]) if not isinstance(item, dict)
    ]
    if invalid_objects:
        raise NormalizationError(
            f"LibreDWG OBJECTS contains non-object records at ordinals {invalid_objects[:10]}"
        )
    invalid_classes = [
        index
        for index, item in enumerate(value.get("CLASSES", []))
        if not isinstance(item, dict)
    ]
    if invalid_classes:
        raise NormalizationError(
            f"LibreDWG CLASSES contains non-object records at ordinals {invalid_classes[:10]}"
        )
    return value


def normalize_export(
    raw_path: Path,
    output_dir: Path,
    *,
    source_dwg: Path | None,
    upstream_lock: dict[str, Any],
    source_relation: str = "declared_unverified",
) -> dict[str, Any]:
    document = load_raw_document(raw_path)
    objects = document["OBJECTS"]
    raw_classes = document.get("CLASSES", [])
    classes = _class_map(raw_classes)
    names = _handle_names(objects)
    appids = _appid_names(objects)
    raw_relative = str(raw_path.relative_to(output_dir))
    normalized = [
        normalize_record(record, ordinal, classes, names, appids, raw_relative)
        for ordinal, record in enumerate(objects)
    ]

    handles = [record["handle"] for record in normalized if record["handle"]]
    by_dxf = Counter(record["dxf"] for record in normalized)
    by_class = Counter(record["class"] for record in normalized)
    text_records = [record for record in normalized if record["dxf"] in TEXT_TYPES]
    xdata_records = [record for record in normalized if record["xdata"]]
    unknown_records = [record for record in normalized if record["is_unknown"]]
    xdata_groups = sum(len(record["xdata"]) for record in xdata_records)
    xdata_items = sum(
        len(group["items"])
        for record in xdata_records
        for group in record["xdata"]
    )
    opaque_bits = sum(
        int(record["private_payload"]["opaque_bits"]) for record in normalized
    )

    summary = {
        "schema_version": SCHEMA_VERSION,
        "parser": PARSER_NAME,
        "parser_version": PARSER_VERSION,
        "engine": "libredwg",
        "objects": len(normalized),
        "entities": sum(record["record_kind"] == "entity" for record in normalized),
        "non_entities": sum(
            record["record_kind"] == "object" for record in normalized
        ),
        "unique_handles": len(set(handles)),
        "duplicate_handles": len(handles) - len(set(handles)),
        "classes": len(raw_classes),
        "text_objects": len(text_records),
        "nonempty_text_objects": sum(bool(record["text"]) for record in text_records),
        "xdata_objects": len(xdata_records),
        "xdata_groups": xdata_groups,
        "xdata_items": xdata_items,
        "unknown_objects": len(unknown_records),
        "opaque_private_bits": opaque_bits,
        "by_dxf": dict(sorted(by_dxf.items())),
        "by_class": dict(sorted(by_class.items())),
    }

    fileheader = document.get("FILEHEADER")
    if not isinstance(fileheader, dict):
        fileheader = {}
    source_record: dict[str, Any] = {
        "path": str(source_dwg) if source_dwg else "",
        "sha256": sha256_file(source_dwg) if source_dwg else "",
        "size": source_dwg.stat().st_size if source_dwg else None,
        "dwg_version": fileheader.get("version"),
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "parser": PARSER_NAME,
        "parser_version": PARSER_VERSION,
        "engine": "libredwg",
        "engine_created_by": document.get("created_by", ""),
        "upstream": upstream_lock,
        "export_succeeded": True,
        "coverage_complete": False,
        "source": source_record,
        "source_relation": source_relation,
        "raw": {
            "file": raw_relative,
            "sha256": sha256_file(raw_path),
            "size": raw_path.stat().st_size,
        },
        "outputs": {
            "objects": "objects.jsonl",
            "classes": "classes.jsonl",
            "summary": "summary.json",
            "errors": "errors.jsonl",
            "export_state": "export_state.json",
        },
        "capabilities": {
            "native_dwg_binary_decode": True,
            "persistent_objects": True,
            "standard_geometry_and_text": True,
            "class_table": True,
            "eed_xdata_appid_resolution": True,
            "opaque_private_payload_preserved_in_raw": True,
            "autocad_runtime_required": False,
        },
        "limitations": {
            "private_object_semantics": "class_and_opaque_payload_only_without_a_dedicated_interpreter",
            "dynamic_block_current_instance_values": "not_normalized",
            "world_occurrences": "not_yet_materialized",
            "semantic_completeness": "successful_decode_is_not_independent_ground_truth",
        },
    }
    class_records = [
        {
            "schema_version": SCHEMA_VERSION,
            "engine": "libredwg",
            "record_kind": "class",
            "number": record.get("number"),
            "dxf": record.get("dxfname", ""),
            "class": record.get("cppname", ""),
            "application": record.get("appname", ""),
            "proxy_flags": record.get("proxyflag"),
            "instances": record.get("num_instances"),
            "is_zombie": bool(record.get("is_zombie")),
            "dwg_version": record.get("dwg_version"),
            "maintenance_version": record.get("maint_version"),
        }
        for record in raw_classes
    ]

    _write_jsonl(output_dir / "objects.jsonl", normalized)
    _write_jsonl(output_dir / "classes.jsonl", class_records)
    _write_json(output_dir / "summary.json", summary)
    _write_json(output_dir / "manifest.json", manifest)
    (output_dir / "errors.jsonl").write_text("", encoding="utf-8")
    _write_json(
        output_dir / "export_state.json",
        {
            "schema_version": SCHEMA_VERSION,
            "parser": PARSER_NAME,
            "parser_version": PARSER_VERSION,
            "engine": "libredwg",
            "status": "complete",
            "phase": "complete",
            "export_succeeded": True,
        },
    )
    return {"manifest": manifest, "summary": summary}
