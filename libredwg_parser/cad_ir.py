"""Build a compact, content-addressed CAD intermediate representation.

The normalized LibreDWG export remains the authoritative fact layer.  This
module creates a rebuildable object graph inspired by Speckle's separation of
object identity, reusable value content, references, and detachable large
payloads.  It deliberately contains no cloud, UI, or transport integration.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import sqlite3
import statistics
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from . import PARSER_NAME, PARSER_VERSION, SCHEMA_VERSION
from .normalize import GEOMETRY_KEYS, normalize_handle, sha256_file
from .occurrences import OccurrenceError, materialize_occurrences
from .regions import detect_regions
from .sheets import detect_sheet_frames


CAD_IR_SCHEMA_VERSION = "0.2.0"
DEFAULT_CHUNK_BYTES = 1 << 20

_FACT_SOURCE_KEYS = {"handle", "index", "bitsize", "size"}
# Already first-class CadObject fields, IR refs, membership graphs, or property_sets.
_ATTRIBUTE_SKIP_KEYS = frozenset(
    {
        "handle",
        "ownerhandle",
        "index",
        "bitsize",
        "size",
        "type",
        "object",
        "entity",
        "_subclass",
        "is_xdic_missing",
        "has_ds_data",
        "layer",
        "ltype",
        "material",
        "style",
        "dimstyle",
        "block_header",
        "block",
        "plotstyle",
        "visualstyle",
        "xdicobjhandle",
        "xref",
        "entities",
        "reactors",
        "entries",
        "inserts",
        "sort_ents",
        "ents",
        "eed",
        "xdata",
    }
)
_POINT_KEYS = {
    "alignment_pt",
    "center",
    "clone_ins_pt",
    "corner1",
    "corner2",
    "corner3",
    "corner4",
    "def_pt",
    "end",
    "first_endpoint",
    "ins_pt",
    "position",
    "point",
    "second_endpoint",
    "start",
    "text_midpt",
    "view_target",
    "xline1_pt",
    "xline1end_pt",
    "xline1start_pt",
    "xline2_pt",
    "xline2end_pt",
    "xline2start_pt",
}
_POINT_LIST_KEYS = {
    "clip_verts",
    "control_points",
    "ctrl_pts",
    "fit_pts",
    "points",
    "seeds",
    "vertices",
}

_INSUNITS: dict[int, tuple[str, float]] = {
    1: ("inch", 0.0254),
    2: ("foot", 0.3048),
    3: ("mile", 1609.344),
    4: ("millimetre", 0.001),
    5: ("centimetre", 0.01),
    6: ("metre", 1.0),
    7: ("kilometre", 1000.0),
    8: ("microinch", 2.54e-8),
    9: ("mil", 2.54e-5),
    10: ("yard", 0.9144),
    11: ("angstrom", 1e-10),
    12: ("nanometre", 1e-9),
    13: ("micrometre", 1e-6),
    14: ("decimetre", 0.1),
    15: ("decametre", 10.0),
    16: ("hectometre", 100.0),
    17: ("gigametre", 1e9),
    18: ("astronomical_unit", 149597870700.0),
    19: ("light_year", 9.4607304725808e15),
    20: ("parsec", 3.085677581491367e16),
}


class CadIrError(ValueError):
    """The source export or CAD-IR package is incomplete or inconsistent."""


def _clean_json(value: Any) -> Any:
    """Return a deterministic, standards-compliant JSON value."""

    if isinstance(value, Mapping):
        return {
            str(key): _clean_json(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_clean_json(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    return str(value)


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        _clean_json(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _content_hash(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _normalized_fact_payload(
    normalized: Mapping[str, Any], raw: Mapping[str, Any]
) -> dict[str, Any]:
    """Return every decoded fact except source identity and byte-position data.

    The raw record supplies complete field coverage.  Normalized type identity
    is added because an unknown LibreDWG record can be resolved through the
    drawing's class table.  References remain facts and are therefore retained.
    """

    facts = {
        str(key): _clean_json(value)
        for key, value in raw.items()
        if str(key) not in _FACT_SOURCE_KEYS
    }
    return {
        "record_kind": normalized.get("record_kind"),
        "dxf": str(normalized.get("dxf") or "UNKNOWN"),
        "class": str(normalized.get("class") or ""),
        "application": str(normalized.get("application") or ""),
        "facts": facts,
    }


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _point_value(value: Any) -> tuple[float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    x = _finite_number(value[0])
    y = _finite_number(value[1])
    z = _finite_number(value[2]) if len(value) >= 3 else 0.0
    if x is None or y is None or z is None:
        return None
    return (x, y, z)


def _geometry_point_sequence(value: Any, key: str = "") -> list[tuple[float, float, float]]:
    """Collect ordered coordinate points without mistaking vectors for points."""

    if key in _POINT_KEYS:
        point = _point_value(value)
        return [point] if point is not None else []
    if key in _POINT_LIST_KEYS and isinstance(value, list):
        return [
            point
            for item in value
            if (point := _point_value(item)) is not None
        ]
    if isinstance(value, Mapping):
        points: list[tuple[float, float, float]] = []
        for child_key, child in value.items():
            points.extend(_geometry_point_sequence(child, str(child_key)))
        return points
    if isinstance(value, list):
        points = []
        for child in value:
            if isinstance(child, Mapping):
                points.extend(_geometry_point_sequence(child))
        return points
    return []


def _shape_signature_payload(geometry: Mapping[str, Any]) -> dict[str, Any] | None:
    """Build a placement-, rotation-, and uniform-scale-neutral shape sketch.

    This deliberately remains a similarity aid, never an exact-deduplication
    key.  It represents ordered point geometry as normalized segment lengths
    and turns, and uses curve invariants for circles and arcs.
    """

    kind = str(geometry.get("kind") or "unknown")
    data = geometry.get("data")
    if not isinstance(data, Mapping):
        return None
    if kind == "point":
        return {"profile": "shape-v1", "kind": "point"}
    if kind == "circle":
        return {"profile": "shape-v1", "kind": "circle"}
    if kind == "arc":
        start = _finite_number(data.get("start_angle"))
        end = _finite_number(data.get("end_angle"))
        if start is None or end is None:
            return None
        sweep = (end - start) % math.tau
        return {
            "profile": "shape-v1",
            "kind": "arc",
            "sweep_turns": round(sweep / math.tau, 12),
        }

    points = _geometry_point_sequence(data)
    if not points:
        return None
    if len(points) == 1:
        return {"profile": "shape-v1", "kind": kind, "point_count": 1}

    vectors = [
        (
            right[0] - left[0],
            right[1] - left[1],
            right[2] - left[2],
        )
        for left, right in zip(points, points[1:])
    ]
    lengths = [math.sqrt(sum(component * component for component in item)) for item in vectors]
    scale = max(lengths, default=0.0)
    if not math.isfinite(scale) or scale <= 1e-15:
        return {
            "profile": "shape-v1",
            "kind": kind,
            "point_count": len(points),
            "degenerate": True,
        }
    normalized_lengths = [round(length / scale, 12) for length in lengths]
    turns: list[list[float] | None] = []
    for left, right, left_length, right_length in zip(
        vectors, vectors[1:], lengths, lengths[1:]
    ):
        denominator = left_length * right_length
        if denominator <= 1e-15:
            turns.append(None)
            continue
        cosine = sum(a * b for a, b in zip(left, right)) / denominator
        cross_z = (left[0] * right[1] - left[1] * right[0]) / denominator
        turns.append(
            [
                round(max(-1.0, min(1.0, cosine)), 12),
                round(max(-1.0, min(1.0, cross_z)), 12),
            ]
        )
    signature: dict[str, Any] = {
        "profile": "shape-v1",
        "kind": kind,
        "point_count": len(points),
        "segment_length_ratios": normalized_lengths,
        "planar_turns": turns,
    }
    for key in ("closed", "degree"):
        if key in data:
            signature[key] = _clean_json(data[key])
    bulges = data.get("bulges")
    if isinstance(bulges, list):
        signature["bulges"] = _clean_json(bulges)
    return signature


def _positive_median(values: Iterable[Any]) -> float | None:
    numbers = [
        number
        for value in values
        if (number := _finite_number(value)) is not None and number > 0.0
    ]
    return float(statistics.median(numbers)) if numbers else None


def _content_ref(prefix: str, digest: str) -> str:
    """Return a compact package-local alias for a full content hash."""

    return f"{prefix}:{digest[:32]}"


def _put_content_record(
    registry: dict[str, dict[str, Any]],
    reference: str,
    digest: str,
    record: dict[str, Any],
) -> None:
    existing = registry.get(reference)
    if existing is not None and existing.get("content_hash") != digest:
        raise CadIrError(f"content reference collision: {reference}")
    registry.setdefault(reference, record)


def _tolerance_profile(
    raw_document: Mapping[str, Any], drawing_revision_ref: str
) -> dict[str, Any]:
    header = raw_document.get("HEADER")
    header = header if isinstance(header, Mapping) else {}
    try:
        insunits = int(header.get("INSUNITS", 0))
    except (TypeError, ValueError):
        insunits = 0
    unit = _INSUNITS.get(insunits)
    unit_status = "explicit" if unit is not None else "unknown"

    objects = raw_document.get("OBJECTS")
    objects = objects if isinstance(objects, list) else []
    text_height_values: list[Any] = []
    dimension_values: list[Any] = []
    line_lengths: list[float] = []
    for item in objects:
        if not isinstance(item, Mapping):
            continue
        dxf = str(item.get("entity") or item.get("object") or "").upper()
        if dxf in {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}:
            text_height_values.extend((item.get("height"), item.get("text_height")))
        if dxf.startswith("DIMENSION"):
            dimension_values.append(item.get("act_measurement"))
        if dxf == "LINE":
            start = _point_value(item.get("start"))
            end = _point_value(item.get("end"))
            if start is not None and end is not None:
                length = math.sqrt(
                    sum((right - left) ** 2 for left, right in zip(start, end))
                )
                if math.isfinite(length) and length > 0.0:
                    line_lengths.append(length)

    median_text_height = _positive_median(text_height_values)
    median_dimension = _positive_median(dimension_values)
    median_line_length = _positive_median(line_lengths)
    if median_text_height is not None:
        scale_basis = "median_text_height"
        characteristic_length = median_text_height
    elif median_dimension is not None:
        scale_basis = "median_dimension_measurement"
        characteristic_length = median_dimension
    elif median_line_length is not None:
        scale_basis = "median_line_length"
        characteristic_length = median_line_length
    else:
        scale_basis = "unavailable"
        characteristic_length = None

    tolerance_values = {
        "relative_numeric_epsilon": 1e-9,
        "angular_epsilon_radians": 1e-9,
        "coordinate_epsilon_drawing_units": (
            max(characteristic_length * 1e-9, 1e-12)
            if characteristic_length is not None
            else None
        ),
        "candidate_snap_distance_drawing_units": (
            characteristic_length * 0.05
            if characteristic_length is not None
            else None
        ),
    }
    payload = {
        "drawing_revision_ref": drawing_revision_ref,
        "unit_status": unit_status,
        "insunits_code": insunits,
        "unit_name": unit[0] if unit is not None else None,
        "metres_per_drawing_unit": unit[1] if unit is not None else None,
        "scale_basis": scale_basis,
        "scale_evidence": {
            "median_text_height": median_text_height,
            "median_dimension_measurement": median_dimension,
            "median_line_length": median_line_length,
        },
        "tolerances": tolerance_values,
        "policy": "scale_relative_v1",
    }
    digest = _content_hash(payload)
    return {
        "tolerance_profile_id": _content_ref("tolerance-profile", digest),
        "content_hash": digest,
        **payload,
    }


def _coordinate_frames(
    objects: Sequence[dict[str, Any]],
    raw_by_source: Mapping[str, Mapping[str, Any]],
    drawing_revision_ref: str,
    tolerance_profile_ref: str,
) -> tuple[list[dict[str, Any]], str, dict[str, str]]:
    world_payload = {
        "drawing_revision_ref": drawing_revision_ref,
        "frame_kind": "drawing_wcs",
        "origin": [0.0, 0.0, 0.0],
        "axes": {
            "x": [1.0, 0.0, 0.0],
            "y": [0.0, 1.0, 0.0],
            "z": [0.0, 0.0, 1.0],
        },
        "tolerance_profile_ref": tolerance_profile_ref,
    }
    world_digest = _content_hash(world_payload)
    world_id = _content_ref("coordinate-frame", world_digest)
    frames = [
        {
            "coordinate_frame_id": world_id,
            "content_hash": world_digest,
            **world_payload,
        }
    ]
    by_block: dict[str, str] = {}
    for record in sorted(objects, key=lambda item: str(item.get("source_id") or "")):
        if record.get("object_type") != "block":
            continue
        source_id = str(record["source_id"])
        raw = raw_by_source.get(source_id, {})
        name = str(record.get("name") or "")
        folded = name.casefold()
        if folded.startswith("*model_space"):
            frame_kind = "model_space"
            placement = "drawing_world_identity"
        elif folded.startswith("*paper_space"):
            frame_kind = "paper_space"
            placement = "layout_context"
        else:
            frame_kind = "block_definition_local"
            placement = "resolved_per_occurrence"
        payload = {
            "drawing_revision_ref": drawing_revision_ref,
            "frame_kind": frame_kind,
            "scope_ref": source_id,
            "name": name,
            "base_point": _clean_json(raw.get("base_pt", [0.0, 0.0, 0.0])),
            "placement": placement,
            "tolerance_profile_ref": tolerance_profile_ref,
        }
        digest = _content_hash(payload)
        frame_id = _content_ref("coordinate-frame", digest)
        frames.append(
            {
                "coordinate_frame_id": frame_id,
                "content_hash": digest,
                **payload,
            }
        )
        by_block[source_id] = frame_id
    return frames, world_id, by_block


def _apply_structure_hashes(
    objects: Sequence[dict[str, Any]],
    raw_by_source: Mapping[str, Mapping[str, Any]],
    by_handle: Mapping[str, str],
) -> None:
    by_source = {str(record["source_id"]): record for record in objects}
    memo: dict[str, str] = {}

    def block_hash(block_ref: str, active: frozenset[str]) -> str:
        cached = memo.get(block_ref)
        if cached is not None:
            return cached
        block = by_source.get(block_ref)
        if block is None:
            return _content_hash({"kind": "missing_block"})
        raw = raw_by_source.get(block_ref, {})
        members = raw.get("entities")
        member_records: list[dict[str, Any]] = []
        if isinstance(members, list):
            for ordinal, member in enumerate(members):
                member_ref = by_handle.get(normalize_handle(member))
                child = by_source.get(str(member_ref or ""))
                entry: dict[str, Any] = {
                    "role": "member",
                    "ordinal": ordinal,
                }
                if child is None:
                    entry["status"] = "missing_reference"
                else:
                    entry.update(
                        {
                            "dxf": child.get("dxf"),
                            "normalized_fact_hash": child.get(
                                "normalized_fact_hash"
                            ),
                            "geometry_exact_hash": child.get(
                                "geometry_exact_hash"
                            ),
                        }
                    )
                    nested_ref = child.get("block_definition_ref")
                    if nested_ref:
                        if nested_ref in active:
                            entry["nested_structure"] = "cycle"
                        else:
                            entry["nested_structure_hash"] = block_hash(
                                str(nested_ref), active | {block_ref}
                            )
                member_records.append(entry)
        payload = {
            "kind": "block_definition",
            "definition_projection_hash": block.get("projection_hash"),
            "ordered_members": member_records,
        }
        digest = _content_hash(payload)
        memo[block_ref] = digest
        return digest

    for record in objects:
        if record.get("object_type") == "block":
            record["structure_hash"] = block_hash(
                str(record["source_id"]), frozenset()
            )


def _write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(
            _clean_json(value),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )


def _write_jsonl(
    path: Path, records: Iterable[Mapping[str, Any]]
) -> list[tuple[int, int]]:
    """Write canonical JSONL and return byte offsets and lengths per record."""

    positions: list[tuple[int, int]] = []
    offset = 0
    with path.open("wb") as stream:
        for record in records:
            line = _canonical_bytes(record) + b"\n"
            stream.write(line)
            positions.append((offset, len(line)))
            offset += len(line)
    return positions


def _load_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise CadIrError(f"cannot read JSON object {path}: {error}") from error
    if not isinstance(value, dict):
        raise CadIrError(f"JSON document must be an object: {path}")
    return value


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, start=1):
                if not line.strip():
                    continue
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise CadIrError(
                        f"JSONL record must be an object: {path}:{line_number}"
                    )
                records.append(value)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise CadIrError(f"cannot read JSONL {path}: {error}") from error
    return records


def _safe_child(root: Path, relative: Any, label: str) -> Path:
    if not isinstance(relative, str) or not relative:
        raise CadIrError(f"{label} path is missing")
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as error:
        raise CadIrError(f"{label} path escapes its package: {relative}") from error
    return candidate


def _source_export(
    export_dir: Path,
) -> tuple[
    dict[str, Any],
    dict[str, Any],
    Path,
    list[dict[str, Any]],
    dict[str, Any],
]:
    manifest = _load_object(export_dir / "manifest.json")
    summary = _load_object(export_dir / "summary.json")
    state = _load_object(export_dir / "export_state.json")
    expected = ("libredwg", SCHEMA_VERSION, PARSER_NAME)
    for label, document in (
        ("manifest", manifest),
        ("summary", summary),
        ("state", state),
    ):
        identity = (
            document.get("engine"),
            document.get("schema_version"),
            document.get("parser"),
        )
        if identity != expected:
            raise CadIrError(
                f"{label} is not a compatible LibreDWG export: "
                f"expected {expected}, got {identity}"
            )
    if manifest.get("export_succeeded") is not True:
        raise CadIrError("source LibreDWG export is not marked complete")
    if (
        state.get("export_succeeded") is not True
        or state.get("status") != "complete"
        or state.get("phase") != "complete"
    ):
        raise CadIrError("source LibreDWG export state is incomplete")

    raw = manifest.get("raw")
    if not isinstance(raw, Mapping):
        raise CadIrError("source manifest has no raw fact-layer record")
    raw_path = _safe_child(export_dir, raw.get("file"), "raw fact layer")
    if not raw_path.is_file():
        raise CadIrError(f"raw LibreDWG JSON is missing: {raw_path}")
    raw_hash = sha256_file(raw_path)
    if raw.get("sha256") and raw_hash != raw.get("sha256"):
        raise CadIrError("raw LibreDWG JSON hash does not match source manifest")

    normalized_path = export_dir / "objects.jsonl"
    if not normalized_path.is_file():
        raise CadIrError(f"normalized objects are missing: {normalized_path}")
    normalized = _load_jsonl(normalized_path)
    try:
        raw_document = json.loads(raw_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise CadIrError(f"cannot read raw LibreDWG JSON {raw_path}: {error}") from error
    raw_objects = raw_document.get("OBJECTS") if isinstance(raw_document, dict) else None
    if not isinstance(raw_objects, list) or any(
        not isinstance(item, dict) for item in raw_objects
    ):
        raise CadIrError("raw LibreDWG OBJECTS must be an array of objects")
    if len(normalized) != len(raw_objects):
        raise CadIrError(
            "normalized object count does not match raw LibreDWG OBJECTS: "
            f"{len(normalized)} != {len(raw_objects)}"
        )
    return manifest, summary, raw_path, normalized, raw_document


def _object_type(record: Mapping[str, Any]) -> str:
    dxf = str(record.get("dxf") or "").upper()
    if dxf == "LAYER":
        return "layer"
    if dxf == "BLOCK_HEADER":
        return "block"
    if dxf == "MATERIAL":
        return "material"
    if dxf == "APPID":
        return "property_schema"
    if record.get("record_kind") == "entity":
        return "entity"
    return "object"


def _source_ids(
    records: Sequence[Mapping[str, Any]], namespace: str
) -> tuple[list[str], dict[str, str]]:
    namespace_kind, _, _namespace_hash = namespace.partition(":")
    prefix = "cad" if namespace_kind == "dwg" else "libredwg-raw"
    handles = [str(record.get("handle") or "") for record in records]
    counts = Counter(handle for handle in handles if handle)
    ids: list[str] = []
    by_handle: dict[str, str] = {}
    for ordinal, handle in enumerate(handles):
        if handle and counts[handle] == 1:
            source_id = f"{prefix}:{handle}"
            by_handle[handle] = source_id
        elif handle:
            source_id = f"{prefix}:{handle}@{ordinal}"
            by_handle.setdefault(handle, source_id)
        else:
            source_id = f"{prefix}:@{ordinal}"
        ids.append(source_id)
    return ids, by_handle


def _drawing_revision_id(namespace: str) -> str:
    _kind, _separator, digest = namespace.partition(":")
    return f"drawing-revision:{digest}"


def _raw_record(
    normalized: Mapping[str, Any], raw_objects: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any]:
    ordinal = normalized.get("source_ordinal")
    if isinstance(ordinal, int) and not isinstance(ordinal, bool):
        if 0 <= ordinal < len(raw_objects):
            return raw_objects[ordinal]
    return {}


def _display_name(normalized: Mapping[str, Any], raw: Mapping[str, Any]) -> str:
    for key in ("name", "layout_name", "description"):
        value = raw.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _source_attributes(
    normalized: Mapping[str, Any],
    raw: Mapping[str, Any],
    *,
    geometry_data: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Lift remaining LibreDWG object fields onto CadObject.attributes.

    Identity, handle-valued refs, membership graphs and XData stay in their
    first-class IR slots.  Entity coordinates already stored in geometries.jsonl
    are not duplicated.  Everything else — STYLE.font_file, LTYPE.dashes,
    DIMSTYLE vars, layer plot flags, entity color/linewt — is kept here so
    CAD-IR can replay a sheet without reopening raw/libredwg.json.
    """

    skip = set(_ATTRIBUTE_SKIP_KEYS)
    if isinstance(geometry_data, Mapping):
        skip.update(geometry_data)
    attributes = {
        str(key): _clean_json(value)
        for key, value in raw.items()
        if str(key) not in skip and value is not None
    }
    private_payload = normalized.get("private_payload")
    if isinstance(private_payload, Mapping) and private_payload.get("present"):
        attributes["private_payload"] = _clean_json(private_payload)
    return attributes


def _source_document_tables(raw_document: Mapping[str, Any]) -> dict[str, Any]:
    """LibreDWG document tables that are not per-object records."""

    return {
        str(key): _clean_json(value)
        for key, value in raw_document.items()
        if str(key) != "OBJECTS"
    }


def _strip_geometry_references(value: Any) -> Any:
    """Remove source identity from reusable geometry while retaining shape."""

    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).casefold()
            if (
                lowered in {"handle", "handles", "raw_ref", "source_ordinal", "source_index"}
                or lowered.endswith("_handle")
                or lowered.endswith("_handles")
                or lowered in {"vertexids", "reactors"}
            ):
                continue
            result[str(key)] = _strip_geometry_references(item)
        return result
    if isinstance(value, (list, tuple)):
        return [_strip_geometry_references(item) for item in value]
    return _clean_json(value)


def _geometry_payload(
    normalized: Mapping[str, Any], raw: Mapping[str, Any]
) -> dict[str, Any] | None:
    if normalized.get("record_kind") != "entity":
        return None
    dxf = str(normalized.get("dxf") or "UNKNOWN").upper()
    if dxf == "INSERT":
        return None
    geometry = normalized.get("geometry")
    data = dict(geometry) if isinstance(geometry, Mapping) else {}

    extra_keys = tuple(GEOMETRY_KEYS) + (
        "fit_pts",
        "ctrl_pts",
        "control_points",
        "knots",
        "weights",
        "vertices",
        "faces",
        "paths",
        "seeds",
        "deflines",
        "degree",
        "closed",
        "fit_tol",
        "beg_tan_vec",
        "end_tan_vec",
        "knotparam",
        "splineflags",
        "scenario",
    )
    for key in extra_keys:
        if key in raw and key not in data:
            data[key] = raw[key]
    if dxf == "POINT" and all(key in raw for key in ("x", "y", "z")):
        data["position"] = [raw["x"], raw["y"], raw["z"]]
        for key in ("x", "y", "z"):
            data.pop(key, None)
    if dxf == "LWPOLYLINE":
        flag = raw.get("flag")
        if isinstance(flag, int) and not isinstance(flag, bool):
            data["closed"] = bool(flag & 512)
        for key in ("const_width", "widths"):
            if key in raw:
                data[key] = raw[key]
    if not data:
        return None
    return {
        "kind": dxf.casefold(),
        "data": _strip_geometry_references(data),
    }


def _property_payload(group: Mapping[str, Any]) -> dict[str, Any]:
    properties: list[dict[str, Any]] = []
    items = group.get("items")
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, Mapping):
                continue
            code = item.get("code")
            value = item.get("value")
            # XData code 5 is a source handle.  The relation is represented in
            # the graph, while the reusable property value keeps only its kind.
            if code == 5:
                clean_value: Any = {"kind": "source_reference"}
            else:
                clean_value = _clean_json(value)
            properties.append({"code": code, "value": clean_value})
    return {
        "kind": "xdata",
        "application": str(group.get("app_name") or ""),
        "properties": properties,
    }


def _matrix(value: Any) -> list[list[float]] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    result: list[list[float]] = []
    for row in value:
        if not isinstance(row, (list, tuple)) or len(row) != 4:
            return None
        clean_row: list[float] = []
        for item in row:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                return None
            number = float(item)
            if not math.isfinite(number):
                return None
            clean_row.append(number)
        result.append(clean_row)
    return result


def _bbox(value: Any) -> tuple[list[float], list[float]] | None:
    if not isinstance(value, Mapping):
        return None
    minimum, maximum = value.get("min"), value.get("max")
    if not isinstance(minimum, (list, tuple)) or not isinstance(
        maximum, (list, tuple)
    ):
        return None
    if len(minimum) < 2 or len(maximum) < 2:
        return None
    numbers: list[float] = []
    for item in (minimum[0], minimum[1], maximum[0], maximum[1]):
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        number = float(item)
        if not math.isfinite(number):
            return None
        numbers.append(number)
    z_values: list[float] = []
    if len(minimum) >= 3 and len(maximum) >= 3:
        for item in (minimum[2], maximum[2]):
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                z_values = []
                break
            number = float(item)
            if not math.isfinite(number):
                z_values = []
                break
            z_values.append(number)
    return numbers, z_values


def _chunks_for_list(values: list[Any], chunk_bytes: int) -> list[list[Any]]:
    chunks: list[list[Any]] = []
    current: list[Any] = []
    for value in values:
        candidate = [*current, value]
        if current and len(_canonical_bytes(candidate)) > chunk_bytes:
            chunks.append(current)
            current = [value]
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def _externalize_geometry(
    value: Any,
    *,
    chunk_bytes: int,
    chunk_records: dict[str, dict[str, Any]],
    chunks_dir: Path,
) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _externalize_geometry(
                item,
                chunk_bytes=chunk_bytes,
                chunk_records=chunk_records,
                chunks_dir=chunks_dir,
            )
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, list):
        prepared = [
            _externalize_geometry(
                item,
                chunk_bytes=chunk_bytes,
                chunk_records=chunk_records,
                chunks_dir=chunks_dir,
            )
            for item in value
        ]
        if len(_canonical_bytes(prepared)) <= chunk_bytes:
            return prepared
        references: list[str] = []
        for items in _chunks_for_list(prepared, chunk_bytes):
            payload = {"items": items}
            digest = _content_hash(payload)
            chunk_id = _content_ref("geometry-chunk", digest)
            relative = f"geometry/chunks/{digest}.json"
            encoded = _canonical_bytes(payload) + b"\n"
            record = {
                "chunk_id": chunk_id,
                "content_hash": digest,
                "file": relative,
                "item_count": len(items),
                "byte_length": len(encoded),
            }
            is_new = chunk_id not in chunk_records
            _put_content_record(chunk_records, chunk_id, digest, record)
            if is_new:
                (chunks_dir / f"{digest}.json").write_bytes(encoded)
            references.append(chunk_id)
        return {
            "storage": "chunked_json_array",
            "item_count": len(prepared),
            "chunk_refs": references,
        }
    return value


def _compact_regions(
    definitions: Sequence[Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    try:
        detection = detect_sheet_frames(definitions, occurrences)
        result = detect_regions(
            definitions,
            occurrences,
            frame_detection=detection,
        )
        records: list[dict[str, Any]] = []
        for source in result.records:
            titleblock = source.get("titleblock_detection")
            if not isinstance(titleblock, Mapping):
                titleblock = {}
            selected = None
            candidates = titleblock.get("candidates")
            if isinstance(candidates, list) and candidates:
                candidate = candidates[0]
                if isinstance(candidate, Mapping):
                    selected = {
                        key: _clean_json(candidate.get(key))
                        for key in (
                            "candidate_id",
                            "bbox_sheet_uv",
                            "core_region",
                            "full_envelope",
                            "context_region",
                            "anchor_role_families",
                            "text_anchors",
                        )
                        if candidate.get(key) is not None
                    }
            sheet_id = str(source.get("sheet_id") or "")
            compact = {
                "ir_schema_version": CAD_IR_SCHEMA_VERSION,
                "record_kind": "region_summary",
                "region_id": f"region:{sheet_id}",
                "sheet_id": sheet_id,
                "frame": _clean_json(source.get("frame")),
                "primitive_counts": _clean_json(source.get("primitive_counts")),
                "titleblock": {
                    "status": titleblock.get("status", "no_candidate"),
                    "candidate_count": titleblock.get("candidate_count", 0),
                    "selected": selected,
                },
                "summary": {
                    "level_0": f"sheet {sheet_id}",
                    "level_1": (
                        f"{titleblock.get('candidate_count', 0)} title-block candidates"
                    ),
                },
            }
            records.append(compact)
        return records, {
            "status": "complete",
            "sheet_count": len(records),
            "selected_titleblock_count": result.summary.get(
                "selected_titleblock_count", 0
            ),
        }
    except Exception as error:
        # Region inference is an optional, rebuildable summary layer.  A source
        # object graph and its indexes remain useful when inference is outside
        # the current geometry coverage.
        by_root: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
        for occurrence in occurrences:
            key = (
                str(occurrence.get("root_space_handle") or ""),
                str(occurrence.get("root_space_name") or ""),
            )
            by_root[key].append(occurrence)
        fallback: list[dict[str, Any]] = []
        for (handle, name), values in sorted(by_root.items()):
            boxes: list[list[float]] = []
            for occurrence in values:
                bounds = _bbox(occurrence.get("world_extents"))
                if bounds:
                    boxes.append(bounds[0])
            fallback.append(
                {
                    "region_id": f"root-space:{handle or name}",
                    "region_type": "root_space_fallback",
                    "root_space_handle": handle,
                    "root_space_name": name,
                    "bbox": _bbox_union(boxes),
                    "occurrences": len(values),
                    "summary": {
                        "level_0": name or handle or "unnamed root space",
                        "level_1": f"{len(values)} occurrences",
                    },
                }
            )
        return fallback, {
            "status": "fallback_root_spaces",
            "sheet_count": 0,
            "region_count": len(fallback),
            "selected_titleblock_count": 0,
            "reason": type(error).__name__,
        }


def _relation(
    relation_type: str,
    from_ref: str,
    to_ref: str,
    *,
    role: str = "",
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "type": relation_type,
        "from": from_ref,
        "to": to_ref,
    }
    if role:
        record["role"] = role
    return record


def _add_relation(
    registry: dict[tuple[str, str, str, str], dict[str, Any]],
    relation_type: str,
    from_ref: str | None,
    to_ref: str | None,
    *,
    role: str = "",
) -> None:
    if not from_ref or not to_ref or from_ref == to_ref:
        return
    record = _relation(relation_type, from_ref, to_ref, role=role)
    key = (relation_type, from_ref, to_ref, role)
    registry.setdefault(key, record)


def _bbox_union(values: Iterable[Sequence[float]]) -> list[float] | None:
    valid = [value for value in values if len(value) == 4]
    if not valid:
        return None
    return [
        min(float(value[0]) for value in valid),
        min(float(value[1]) for value in valid),
        max(float(value[2]) for value in valid),
        max(float(value[3]) for value in valid),
    ]


def _object_summaries(
    objects: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for record in objects:
        dxf = str(record.get("dxf") or "UNKNOWN")
        object_type = str(record.get("object_type") or "object")
        summary_worthy = (
            object_type in {"block", "layer", "material", "property_schema"}
            or dxf
            in {
                "ATTDEF",
                "ATTRIB",
                "HATCH",
                "INSERT",
                "MTEXT",
                "TEXT",
                "VIEWPORT",
            }
            or dxf.startswith("DIMENSION")
            or bool(record.get("is_unknown"))
        )
        if not summary_worthy:
            continue
        name = str(record.get("name") or "")
        text = str(record.get("text") or "")
        layer = str(record.get("layer_name") or "")
        label = name or text[:80] or dxf
        context = " | ".join(
            value
            for value in (
                dxf,
                str(record.get("class") or ""),
                layer,
            )
            if value
        )
        summaries.append(
            {
                "object": record["source_id"],
                "summary_scope": "semantic_candidate_view",
                "levels": {
                    "level_0": label,
                    "level_1": context,
                    "level_2": {
                        "object_type": object_type,
                        "has_geometry": bool(record.get("geometry_ref")),
                        "property_sets": len(record.get("property_refs", [])),
                        "is_unknown": bool(record.get("is_unknown")),
                    },
                },
            }
        )
    return summaries


def _aggregate_summaries(
    objects: Sequence[Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
    relations: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_id = {str(record["source_id"]): record for record in objects}
    members: dict[str, list[str]] = defaultdict(list)
    instances: Counter[str] = Counter()
    for relation in relations:
        relation_type = relation.get("type")
        if relation_type == "CONTAINS":
            members[str(relation["from"])].append(str(relation["to"]))
        elif relation_type == "INSTANCE_OF":
            instances[str(relation["to"])] += 1

    occurrence_counts: Counter[str] = Counter()
    occurrence_boxes: dict[str, list[list[float]]] = defaultdict(list)
    for occurrence in occurrences:
        object_ref = str(occurrence.get("object") or "")
        occurrence_counts[object_ref] += 1
        box = occurrence.get("bbox")
        if isinstance(box, list) and len(box) == 4:
            occurrence_boxes[object_ref].append(box)

    blocks: list[dict[str, Any]] = []
    for block in sorted(
        (record for record in objects if record.get("object_type") == "block"),
        key=lambda record: str(record.get("source_id")),
    ):
        source_id = str(block["source_id"])
        children = [by_id[item] for item in members.get(source_id, []) if item in by_id]
        by_dxf = Counter(str(child.get("dxf") or "UNKNOWN") for child in children)
        by_layer = Counter(
            str(child.get("layer_name") or "")
            for child in children
            if child.get("layer_name")
        )
        child_boxes = [
            box
            for child in children
            for box in occurrence_boxes.get(str(child["source_id"]), [])
        ]
        blocks.append(
            {
                "ir_schema_version": CAD_IR_SCHEMA_VERSION,
                "record_kind": "block_summary",
                "block": source_id,
                "handle": block.get("handle", ""),
                "name": block.get("name", ""),
                "levels": {
                    "overview": {
                        "direct_members": len(children),
                        "definition_instances": instances[source_id],
                    },
                    "composition": {
                        "by_dxf": dict(sorted(by_dxf.items())),
                        "by_layer": dict(sorted(by_layer.items())),
                    },
                    "spatial": {"occurrence_bbox": _bbox_union(child_boxes)},
                },
            }
        )

    layers: list[dict[str, Any]] = []
    for layer in sorted(
        (record for record in objects if record.get("object_type") == "layer"),
        key=lambda record: str(record.get("source_id")),
    ):
        source_id = str(layer["source_id"])
        layer_objects = [record for record in objects if record.get("layer_ref") == source_id]
        by_dxf = Counter(str(record.get("dxf") or "UNKNOWN") for record in layer_objects)
        boxes = [
            box
            for record in layer_objects
            for box in occurrence_boxes.get(str(record["source_id"]), [])
        ]
        layers.append(
            {
                "ir_schema_version": CAD_IR_SCHEMA_VERSION,
                "record_kind": "layer_summary",
                "layer": source_id,
                "handle": layer.get("handle", ""),
                "name": layer.get("name", ""),
                "levels": {
                    "overview": {
                        "objects": len(layer_objects),
                        "occurrences": sum(
                            occurrence_counts[str(record["source_id"])]
                            for record in layer_objects
                        ),
                    },
                    "composition": {"by_dxf": dict(sorted(by_dxf.items()))},
                    "spatial": {"occurrence_bbox": _bbox_union(boxes)},
                },
            }
        )
    return blocks, layers


def _search_text(
    record: Mapping[str, Any],
    properties: Mapping[str, Mapping[str, Any]],
) -> str:
    values = [
        record.get("handle"),
        record.get("dxf"),
        record.get("class"),
        record.get("name"),
        record.get("text"),
        record.get("layer_name"),
    ]
    for reference in record.get("property_refs", []):
        property_set = properties.get(str(reference))
        if not property_set:
            continue
        values.append(property_set.get("application"))
        for item in property_set.get("properties", []):
            if isinstance(item, Mapping):
                values.append(item.get("value"))
    return " ".join(
        str(value)
        for value in values
        if value is not None and str(value).strip()
    ).casefold()


def _build_index(
    path: Path,
    *,
    objects: Sequence[Mapping[str, Any]],
    object_positions: Sequence[tuple[int, int]],
    occurrences: Sequence[Mapping[str, Any]],
    occurrence_positions: Sequence[tuple[int, int]],
    properties: Sequence[Mapping[str, Any]],
    relations: Sequence[Mapping[str, Any]],
) -> str:
    connection = sqlite3.connect(str(path))
    tokenizer = "trigram"
    try:
        connection.execute("PRAGMA journal_mode=OFF")
        connection.execute("PRAGMA synchronous=OFF")
        connection.execute("PRAGMA temp_store=MEMORY")
        connection.executescript(
            """
            CREATE TABLE metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE objects (
                id INTEGER PRIMARY KEY,
                source_id TEXT NOT NULL UNIQUE,
                handle TEXT NOT NULL,
                object_type TEXT NOT NULL,
                dxf TEXT NOT NULL,
                class_name TEXT NOT NULL,
                name TEXT,
                text_value TEXT,
                owner_ref TEXT,
                layer_ref TEXT,
                layer_name TEXT,
                normalized_fact_hash TEXT NOT NULL,
                geometry_exact_hash TEXT,
                shape_signature_hash TEXT,
                structure_hash TEXT,
                geometry_ref TEXT,
                transform_ref TEXT,
                json_file TEXT NOT NULL,
                json_offset INTEGER NOT NULL,
                json_length INTEGER NOT NULL
            );
            CREATE INDEX objects_handle_idx ON objects(handle);
            CREATE INDEX objects_dxf_idx ON objects(dxf);
            CREATE INDEX objects_layer_idx ON objects(layer_ref);
            CREATE INDEX objects_normalized_fact_idx
                ON objects(normalized_fact_hash);
            CREATE INDEX objects_geometry_exact_idx ON objects(geometry_exact_hash);
            CREATE INDEX objects_shape_signature_idx
                ON objects(shape_signature_hash);
            CREATE INDEX objects_structure_idx ON objects(structure_hash);
            CREATE TABLE occurrences (
                id INTEGER PRIMARY KEY,
                occurrence_path TEXT NOT NULL UNIQUE,
                object_ref TEXT NOT NULL,
                root_space_ref TEXT,
                parent_occurrence_ref TEXT,
                transform_ref TEXT,
                instance_transform_ref TEXT,
                json_file TEXT NOT NULL,
                json_offset INTEGER NOT NULL,
                json_length INTEGER NOT NULL
            );
            CREATE INDEX occurrences_object_idx ON occurrences(object_ref);
            CREATE INDEX occurrences_root_idx ON occurrences(root_space_ref);
            CREATE VIRTUAL TABLE occurrence_rtree USING rtree(
                id, min_x, max_x, min_y, max_y
            );
            CREATE TABLE property_values (
                property_set_ref TEXT NOT NULL,
                application TEXT,
                code TEXT,
                value_text TEXT
            );
            CREATE INDEX property_values_ref_idx
                ON property_values(property_set_ref);
            CREATE INDEX property_values_lookup_idx
                ON property_values(application, code, value_text);
            CREATE TABLE relations (
                id INTEGER PRIMARY KEY,
                type TEXT NOT NULL,
                from_ref TEXT NOT NULL,
                to_ref TEXT NOT NULL,
                role TEXT
            );
            CREATE INDEX relations_from_idx ON relations(from_ref, type);
            CREATE INDEX relations_to_idx ON relations(to_ref, type);
            CREATE INDEX relations_type_idx ON relations(type);
            CREATE VIEW relation_graph AS
                SELECT type, from_ref, to_ref, role FROM relations
                UNION ALL
                SELECT 'OWNED_BY', source_id, owner_ref, NULL FROM objects
                       WHERE owner_ref IS NOT NULL
                UNION ALL
                SELECT 'LOCATED_ON_LAYER', source_id, layer_ref, NULL FROM objects
                       WHERE layer_ref IS NOT NULL
                UNION ALL
                SELECT 'HAS_GEOMETRY', source_id, geometry_ref, NULL FROM objects
                       WHERE geometry_ref IS NOT NULL
                UNION ALL
                SELECT 'HAS_TRANSFORM', source_id, transform_ref, NULL FROM objects
                       WHERE transform_ref IS NOT NULL
                UNION ALL
                SELECT 'OCCURRENCE_OF', 'occurrence:' || occurrence_path,
                       object_ref, NULL FROM occurrences
                UNION ALL
                SELECT 'PLACED_IN', 'occurrence:' || occurrence_path,
                       root_space_ref, NULL FROM occurrences
                       WHERE root_space_ref IS NOT NULL
                UNION ALL
                SELECT 'PARENT_OF', parent_occurrence_ref,
                       'occurrence:' || occurrence_path, NULL FROM occurrences
                       WHERE parent_occurrence_ref IS NOT NULL;
            """
        )
        try:
            connection.execute(
                "CREATE VIRTUAL TABLE object_fts USING "
                "fts5(search_text, tokenize='trigram')"
            )
        except sqlite3.OperationalError:
            tokenizer = "unicode61"
            connection.execute(
                "CREATE VIRTUAL TABLE object_fts USING "
                "fts5(search_text, tokenize='unicode61 remove_diacritics 2')"
            )

        property_by_id = {
            str(record["property_set_id"]): record for record in properties
        }
        for row_id, (record, position) in enumerate(
            zip(objects, object_positions), start=1
        ):
            connection.execute(
                """
                INSERT INTO objects(
                    id, source_id, handle, object_type, dxf, class_name,
                    name, text_value, owner_ref, layer_ref, layer_name,
                    normalized_fact_hash, geometry_exact_hash,
                    shape_signature_hash, structure_hash, geometry_ref,
                    transform_ref, json_file, json_offset, json_length
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row_id,
                    record["source_id"],
                    record.get("handle", ""),
                    record.get("object_type", "object"),
                    record.get("dxf", "UNKNOWN"),
                    record.get("class", ""),
                    record.get("name"),
                    record.get("text"),
                    record.get("owner_ref"),
                    record.get("layer_ref"),
                    record.get("layer_name"),
                    record["normalized_fact_hash"],
                    record.get("geometry_exact_hash"),
                    record.get("shape_signature_hash"),
                    record.get("structure_hash"),
                    record.get("geometry_ref"),
                    record.get("transform_ref"),
                    "objects.jsonl",
                    position[0],
                    position[1],
                ),
            )
            connection.execute(
                "INSERT INTO object_fts(rowid, search_text) VALUES (?, ?)",
                (row_id, _search_text(record, property_by_id)),
            )

        for row_id, (record, position) in enumerate(
            zip(occurrences, occurrence_positions), start=1
        ):
            connection.execute(
                """
                INSERT INTO occurrences(
                    id, occurrence_path, object_ref,
                    root_space_ref, parent_occurrence_ref, transform_ref,
                    instance_transform_ref, json_file, json_offset, json_length
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row_id,
                    record["occurrence_path"],
                    record["object"],
                    record.get("root_space"),
                    record.get("parent_occurrence"),
                    record.get("transform_ref"),
                    record.get("instance_transform_ref"),
                    "occurrences.jsonl",
                    position[0],
                    position[1],
                ),
            )
            box = record.get("bbox")
            if isinstance(box, list) and len(box) == 4:
                connection.execute(
                    "INSERT INTO occurrence_rtree VALUES (?, ?, ?, ?, ?)",
                    (row_id, box[0], box[2], box[1], box[3]),
                )

        for property_set in properties:
            for item in property_set.get("properties", []):
                if not isinstance(item, Mapping):
                    continue
                value = item.get("value")
                value_text = (
                    value
                    if isinstance(value, str)
                    else _canonical_bytes(value).decode("utf-8")
                )
                connection.execute(
                    "INSERT INTO property_values VALUES (?, ?, ?, ?)",
                    (
                        property_set["property_set_id"],
                        property_set.get("application"),
                        str(item.get("code") if item.get("code") is not None else ""),
                        value_text,
                    ),
                )

        connection.executemany(
            "INSERT INTO relations(type, from_ref, to_ref, role) VALUES (?, ?, ?, ?)",
            [
                (
                    record["type"],
                    record["from"],
                    record["to"],
                    record.get("role"),
                )
                for record in relations
            ],
        )
        connection.executemany(
            "INSERT INTO metadata VALUES (?, ?)",
            [
                ("ir_schema_version", CAD_IR_SCHEMA_VERSION),
                ("object_fts_tokenizer", tokenizer),
            ],
        )
        connection.commit()
        check = connection.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise CadIrError(f"SQLite index quick_check failed: {check}")
    finally:
        connection.close()
    return tokenizer


def build_ir_package(
    export_dir: Path,
    output_dir: Path,
    *,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
) -> dict[str, Any]:
    """Build and atomically publish a compact CAD-IR package."""

    export_dir = export_dir.expanduser().resolve()
    output_dir = output_dir.expanduser().resolve()
    if isinstance(chunk_bytes, bool) or not isinstance(chunk_bytes, int):
        raise CadIrError("chunk_bytes must be a positive integer")
    if chunk_bytes <= 0:
        raise CadIrError("chunk_bytes must be a positive integer")
    if output_dir.exists():
        raise CadIrError(f"CAD-IR output already exists: {output_dir}")

    source_manifest, source_summary, raw_path, normalized, raw_document = (
        _source_export(export_dir)
    )
    raw_hash_before = sha256_file(raw_path)
    raw_objects = raw_document["OBJECTS"]
    source = source_manifest.get("source")
    source = source if isinstance(source, Mapping) else {}
    source_dwg_hash = str(source.get("sha256") or "")
    namespace = (
        f"dwg:{source_dwg_hash}"
        if source_dwg_hash
        else f"libredwg-raw:{raw_hash_before}"
    )
    drawing_revision_ref = _drawing_revision_id(namespace)
    tolerance_profile = _tolerance_profile(raw_document, drawing_revision_ref)
    source_ids, by_handle = _source_ids(normalized, namespace)

    try:
        materialized = materialize_occurrences(raw_path)
    except OccurrenceError as error:
        raise CadIrError(f"cannot materialize source object graph: {error}") from error
    region_records, region_status = _compact_regions(
        materialized.definitions, materialized.occurrences
    )
    if sha256_file(raw_path) != raw_hash_before:
        raise CadIrError("raw LibreDWG JSON changed while CAD-IR was being built")

    transforms: dict[str, dict[str, Any]] = {}

    def register_transform(value: Any) -> str | None:
        matrix = _matrix(value)
        if matrix is None:
            return None
        digest = _content_hash({"matrix": matrix})
        transform_id = _content_ref("transform", digest)
        _put_content_record(
            transforms,
            transform_id,
            digest,
            {
                "transform_id": transform_id,
                "content_hash": digest,
                "matrix": matrix,
            },
        )
        return transform_id

    local_transform_by_handle: dict[str, str] = {}
    for occurrence in materialized.occurrences:
        handle = str(occurrence.get("entity_handle") or "")
        reference = register_transform(occurrence.get("reference_local_transform"))
        if handle and reference:
            local_transform_by_handle.setdefault(handle, reference)

    property_sets: dict[str, dict[str, Any]] = {}
    geometry_payloads: dict[str, dict[str, Any]] = {}
    object_records: list[dict[str, Any]] = []
    raw_by_source: dict[str, Mapping[str, Any]] = {}
    xdata_reference_edges: list[tuple[str, str, str]] = []

    for ordinal, (normalized_record, source_id) in enumerate(
        zip(normalized, source_ids)
    ):
        raw = _raw_record(normalized_record, raw_objects)
        raw_by_source[source_id] = raw
        object_type = _object_type(normalized_record)
        dxf = str(normalized_record.get("dxf") or "UNKNOWN").upper()
        name = _display_name(normalized_record, raw)
        text = normalized_record.get("text")
        text = text if isinstance(text, str) else None

        property_refs: list[str] = []
        xdata = normalized_record.get("xdata")
        if isinstance(xdata, list):
            for group_index, group in enumerate(xdata):
                if not isinstance(group, Mapping):
                    continue
                payload = _property_payload(group)
                digest = _content_hash(payload)
                property_id = _content_ref("property-set", digest)
                _put_content_record(
                    property_sets,
                    property_id,
                    digest,
                    {
                        "property_set_id": property_id,
                        "content_hash": digest,
                        "kind": payload["kind"],
                        "application": payload["application"],
                        "properties": payload["properties"],
                    },
                )
                property_refs.append(property_id)
                items = group.get("items")
                if isinstance(items, list):
                    for item_index, item in enumerate(items):
                        if not isinstance(item, Mapping) or item.get("code") != 5:
                            continue
                        target_handle = normalize_handle(item.get("value"))
                        target = by_handle.get(target_handle)
                        if target:
                            xdata_reference_edges.append(
                                (
                                    source_id,
                                    target,
                                    f"xdata:{group_index}:{item_index}",
                                )
                            )

        geometry = _geometry_payload(normalized_record, raw)
        geometry_exact_hash = (
            _content_hash(geometry) if geometry is not None else ""
        )
        geometry_ref = (
            _content_ref("geometry", geometry_exact_hash)
            if geometry_exact_hash
            else ""
        )
        shape_signature = (
            _shape_signature_payload(geometry)
            if isinstance(geometry, Mapping)
            else None
        )
        shape_signature_hash = (
            _content_hash(shape_signature) if shape_signature is not None else ""
        )
        if geometry is not None:
            geometry_payloads.setdefault(
                geometry_exact_hash,
                {
                    **geometry,
                    "shape_signature_hash": shape_signature_hash,
                    "shape_signature_profile": (
                        str(shape_signature.get("profile") or "")
                        if shape_signature is not None
                        else ""
                    ),
                },
            )

        handle = str(normalized_record.get("handle") or "")
        owner_ref = by_handle.get(str(normalized_record.get("owner_handle") or ""))
        layer_ref = by_handle.get(str(normalized_record.get("layer_handle") or ""))
        block_definition_handle = str(
            normalized_record.get("block_definition_handle")
            or (
                normalize_handle(raw.get("block_header"))
                if dxf == "INSERT"
                else ""
            )
            or ""
        )
        dimension_graphics_block_handle = str(
            normalized_record.get("dimension_graphics_block_handle")
            or (
                normalize_handle(raw.get("block"))
                if dxf.startswith("DIMENSION")
                else ""
            )
            or ""
        )
        layout_block_handle = str(
            normalized_record.get("layout_block_handle")
            or (
                normalize_handle(raw.get("block_header"))
                if dxf == "LAYOUT"
                else ""
            )
            or ""
        )
        block_definition_ref = by_handle.get(block_definition_handle)
        dimension_graphics_block_ref = by_handle.get(
            dimension_graphics_block_handle
        )
        layout_block_ref = by_handle.get(layout_block_handle)
        attribute_owner_ref = owner_ref if dxf == "ATTRIB" else None
        dimension_style_ref = by_handle.get(
            normalize_handle(raw.get("dimstyle"))
        )
        text_style_ref = by_handle.get(normalize_handle(raw.get("style")))
        linetype_ref = by_handle.get(normalize_handle(raw.get("ltype")))
        material_ref = by_handle.get(normalize_handle(raw.get("material")))
        local_transform_ref = local_transform_by_handle.get(handle)
        geometry_data = geometry.get("data") if isinstance(geometry, Mapping) else None
        attributes = _source_attributes(
            normalized_record,
            raw,
            geometry_data=geometry_data if isinstance(geometry_data, Mapping) else None,
        )
        property_hashes = sorted(
            property_sets[reference]["content_hash"] for reference in property_refs
        )
        transform_hash = (
            transforms[local_transform_ref]["content_hash"]
            if local_transform_ref
            else ""
        )
        semantic = {
            "object_type": object_type,
            "record_kind": normalized_record.get("record_kind"),
            "dxf": dxf,
            "class": str(normalized_record.get("class") or ""),
            "application": str(normalized_record.get("application") or ""),
            "name": name,
            "text": text,
            "is_unknown": bool(normalized_record.get("is_unknown")),
            "attributes": attributes,
            "geometry_exact_hash": geometry_exact_hash,
            "property_hashes": property_hashes,
            "transform_hash": transform_hash,
        }
        raw_record_hash = _content_hash(raw)
        normalized_fact_hash = _content_hash(
            _normalized_fact_payload(normalized_record, raw)
        )
        projection_hash = _content_hash(semantic)
        record: dict[str, Any] = {
            "source_id": source_id,
            "handle": handle,
            "object_type": object_type,
            "dxf": dxf,
            "class": str(normalized_record.get("class") or ""),
            "raw_record_hash": raw_record_hash,
            "normalized_fact_hash": normalized_fact_hash,
            "projection_hash": projection_hash,
            "is_unknown": bool(normalized_record.get("is_unknown")),
            "source_ordinal": ordinal,
        }
        if normalized_record.get("application"):
            record["application"] = normalized_record["application"]
        if name:
            record["name"] = name
        if text is not None:
            record["text"] = text
        if attributes:
            record["attributes"] = attributes
        if property_refs:
            record["property_refs"] = sorted(set(property_refs))
        if geometry_ref:
            record["geometry_ref"] = geometry_ref
            record["geometry_exact_hash"] = geometry_exact_hash
            if shape_signature_hash:
                record["shape_signature_hash"] = shape_signature_hash
        if owner_ref:
            record["owner_ref"] = owner_ref
        if layer_ref:
            record["layer_ref"] = layer_ref
            record["layer_name"] = str(normalized_record.get("layer") or "")
        if block_definition_ref:
            record["block_definition_ref"] = block_definition_ref
        if dimension_graphics_block_ref:
            record["dimension_graphics_block_ref"] = (
                dimension_graphics_block_ref
            )
        if layout_block_ref:
            record["layout_block_ref"] = layout_block_ref
        if attribute_owner_ref:
            record["attribute_owner_ref"] = attribute_owner_ref
        if dimension_style_ref:
            record["dimension_style_ref"] = dimension_style_ref
        if text_style_ref:
            record["text_style_ref"] = text_style_ref
        if linetype_ref:
            record["linetype_ref"] = linetype_ref
        if material_ref:
            record["material_ref"] = material_ref
        if local_transform_ref:
            record["transform_ref"] = local_transform_ref
        object_records.append(record)

    _apply_structure_hashes(object_records, raw_by_source, by_handle)
    coordinate_frame_records, world_frame_ref, frames_by_block = _coordinate_frames(
        object_records,
        raw_by_source,
        drawing_revision_ref,
        str(tolerance_profile["tolerance_profile_id"]),
    )
    object_by_id = {
        str(record["source_id"]): record for record in object_records
    }
    for record in object_records:
        if record.get("object_type") == "block":
            record["coordinate_frame_ref"] = frames_by_block.get(
                str(record["source_id"]), world_frame_ref
            )

    relation_registry: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for record in object_records:
        source_id = str(record["source_id"])
        owner = object_by_id.get(str(record.get("owner_ref") or ""))
        if owner is None or owner.get("object_type") != "block":
            _add_relation(
                relation_registry, "CONTAINS", record.get("owner_ref"), source_id
            )
        if record.get("dxf") == "INSERT":
            _add_relation(
                relation_registry,
                "INSTANCE_OF",
                source_id,
                record.get("block_definition_ref"),
            )
        _add_relation(
            relation_registry,
            "GENERATED_GRAPHICS_OF",
            record.get("dimension_graphics_block_ref"),
            source_id,
        )
        _add_relation(
            relation_registry,
            "ATTRIBUTE_OF_INSERT",
            source_id if record.get("dxf") == "ATTRIB" else None,
            record.get("attribute_owner_ref"),
        )
        _add_relation(
            relation_registry,
            "LAYOUT_USES_BLOCK",
            source_id if record.get("dxf") == "LAYOUT" else None,
            record.get("layout_block_ref"),
        )
        for property_ref in record.get("property_refs", []):
            _add_relation(
                relation_registry, "HAS_PROPERTY_SET", source_id, property_ref
            )
        _add_relation(
            relation_registry,
            "USES_MATERIAL",
            source_id,
            record.get("material_ref"),
        )
        _add_relation(
            relation_registry,
            "USES_DIMSTYLE",
            source_id,
            record.get("dimension_style_ref"),
        )
        _add_relation(
            relation_registry,
            "USES_TEXTSTYLE",
            source_id,
            record.get("text_style_ref"),
        )
        _add_relation(
            relation_registry,
            "USES_LINETYPE",
            source_id,
            record.get("linetype_ref"),
        )
        raw = raw_by_source[source_id]
        if record.get("object_type") == "block":
            members = raw.get("entities")
            if isinstance(members, list):
                for member_index, member in enumerate(members):
                    _add_relation(
                        relation_registry,
                        "CONTAINS",
                        source_id,
                        by_handle.get(normalize_handle(member)),
                        role=f"member:{member_index}",
                    )
        if record.get("dxf") == "HATCH":
            paths = raw.get("paths")
            if isinstance(paths, list):
                for path_index, path in enumerate(paths):
                    if not isinstance(path, Mapping):
                        continue
                    references = path.get("boundary_handles")
                    if not isinstance(references, list):
                        continue
                    for reference in references:
                        _add_relation(
                            relation_registry,
                            "GEOMETRY_BOUNDARY",
                            source_id,
                            by_handle.get(normalize_handle(reference)),
                            role=f"path:{path_index}",
                        )

    for record in object_records:
        if record.get("dxf") != "ATTRIB":
            continue
        insert = object_by_id.get(str(record.get("attribute_owner_ref") or ""))
        if insert is None or insert.get("dxf") != "INSERT":
            continue
        block = object_by_id.get(str(insert.get("block_definition_ref") or ""))
        if block is None:
            continue
        attrib_tag = str(raw_by_source[str(record["source_id"])].get("tag") or "")
        if not attrib_tag:
            continue
        members = raw_by_source[str(block["source_id"])].get("entities")
        if not isinstance(members, list):
            continue
        matches: list[str] = []
        for member in members:
            candidate_ref = by_handle.get(normalize_handle(member))
            candidate = object_by_id.get(str(candidate_ref or ""))
            if candidate is None or candidate.get("dxf") != "ATTDEF":
                continue
            raw_candidate = raw_by_source[str(candidate["source_id"])]
            if str(raw_candidate.get("tag") or "").casefold() == attrib_tag.casefold():
                matches.append(str(candidate["source_id"]))
        if len(matches) == 1:
            record["attribute_definition_ref"] = matches[0]
            _add_relation(
                relation_registry,
                "ATTRIBUTE_INSTANCE_OF_ATTDEF",
                str(record["source_id"]),
                matches[0],
            )
    for source_id, target, role in xdata_reference_edges:
        _add_relation(
            relation_registry,
            "XDATA_REFERENCE",
            source_id,
            target,
            role=role,
        )

    occurrence_path_to_id: dict[str, str] = {}
    for source_occurrence in materialized.occurrences:
        occurrence_path = str(source_occurrence.get("occurrence_path") or "")
        occurrence_path_to_id[occurrence_path] = f"occurrence:{occurrence_path}"

    occurrence_records: list[dict[str, Any]] = []
    for source_occurrence in materialized.occurrences:
        occurrence_path = str(source_occurrence.get("occurrence_path") or "")
        handle = str(source_occurrence.get("entity_handle") or "")
        object_ref = by_handle.get(handle)
        if not occurrence_path or not object_ref:
            continue
        transform_ref = register_transform(source_occurrence.get("world_transform"))
        instance_transform_ref = register_transform(
            source_occurrence.get("reference_world_transform")
        )
        root_ref = by_handle.get(
            str(source_occurrence.get("root_space_handle") or "")
        )
        parent_ref = occurrence_path_to_id.get(
            str(source_occurrence.get("parent_reference_path") or "")
        )
        bbox_value = _bbox(source_occurrence.get("world_extents"))
        record = {
            "occurrence_path": occurrence_path,
            "object": object_ref,
        }
        if root_ref:
            record["root_space"] = root_ref
        if parent_ref:
            record["parent_occurrence"] = parent_ref
        if transform_ref:
            record["transform_ref"] = transform_ref
        if instance_transform_ref:
            record["instance_transform_ref"] = instance_transform_ref
        if bbox_value:
            record["bbox"] = bbox_value[0]
        geometry_status = str(source_occurrence.get("geometry_status") or "")
        if geometry_status:
            record["geometry_status"] = geometry_status
        spatial_precision = str(source_occurrence.get("spatial_precision") or "")
        if spatial_precision:
            record["spatial_precision"] = spatial_precision
        if source_occurrence.get("is_visible") is False:
            record["visible"] = False
        recursion_status = str(source_occurrence.get("recursion_status") or "")
        if recursion_status not in {"", "not_a_block_reference"}:
            record["recursion_status"] = recursion_status
        occurrence_records.append(record)

    occurrences_by_object: dict[str, list[dict[str, Any]]] = defaultdict(list)
    spatial_profiles: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for occurrence in occurrence_records:
        object_ref = str(occurrence["object"])
        occurrences_by_object[object_ref].append(occurrence)
        spatial_profiles[object_ref].add(
            (
                str(occurrence.get("geometry_status") or ""),
                str(occurrence.get("spatial_precision") or ""),
            )
        )
    for object_ref, profiles in spatial_profiles.items():
        if len(profiles) != 1:
            continue
        status, precision = next(iter(profiles))
        source_object = object_by_id.get(object_ref)
        if source_object is not None:
            source_object["spatial_profile"] = {
                "status": status,
                "precision": precision,
            }
        for occurrence in occurrences_by_object[object_ref]:
            occurrence.pop("geometry_status", None)
            occurrence.pop("spatial_precision", None)

    derivation_payload = {
        "activity": "cad_ir_build",
        "algorithm": "libredwg_parser.cad_ir.build_ir_package",
        "algorithm_version": CAD_IR_SCHEMA_VERSION,
        "drawing_revision_ref": drawing_revision_ref,
        "tolerance_profile_ref": tolerance_profile["tolerance_profile_id"],
        "parameters": {"geometry_chunk_bytes": chunk_bytes},
        "deterministic": True,
    }
    derivation_digest = _content_hash(derivation_payload)
    derivation_run_ref = _content_ref("derivation-run", derivation_digest)
    derivation_run_records = [
        {
            "derivation_run_id": derivation_run_ref,
            "content_hash": derivation_digest,
            **derivation_payload,
        }
    ]
    fileheader = raw_document.get("FILEHEADER")
    fileheader = fileheader if isinstance(fileheader, Mapping) else {}
    drawing_revision_records = [
        {
            "drawing_revision_id": drawing_revision_ref,
            "record_kind": "drawing_revision",
            "source_namespace": namespace,
            "source_dwg": _clean_json(source),
            "raw_fact_file": str(raw_path.relative_to(export_dir)),
            "raw_fact_sha256": raw_hash_before,
            "dwg_version": source.get("dwg_version") or fileheader.get("version"),
            "parser": PARSER_NAME,
            "parser_version": PARSER_VERSION,
            "source_schema_version": SCHEMA_VERSION,
            "world_coordinate_frame_ref": world_frame_ref,
            "tolerance_profile_ref": tolerance_profile["tolerance_profile_id"],
            "derivation_run_ref": derivation_run_ref,
        }
    ]
    for region in region_records:
        region["drawing_revision_ref"] = drawing_revision_ref
        region["coordinate_frame_ref"] = world_frame_ref
        region["tolerance_profile_ref"] = tolerance_profile[
            "tolerance_profile_id"
        ]
        region["derivation_run_ref"] = derivation_run_ref

    occurrence_records.sort(key=lambda item: str(item["occurrence_path"]))
    relation_records = sorted(
        relation_registry.values(),
        key=lambda item: (
            str(item.get("from")),
            str(item.get("type")),
            str(item.get("to")),
            str(item.get("role", "")),
        ),
    )
    block_summaries, layer_summaries = _aggregate_summaries(
        object_records, occurrence_records, relation_records
    )
    object_summaries = _object_summaries(object_records)

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(
        tempfile.mkdtemp(prefix=f".{output_dir.name}.", dir=str(output_dir.parent))
    )
    try:
        chunks_dir = temporary / "geometry" / "chunks"
        chunks_dir.mkdir(parents=True)
        summaries_dir = temporary / "summaries"
        summaries_dir.mkdir()

        chunk_records: dict[str, dict[str, Any]] = {}
        geometry_registry: dict[str, dict[str, Any]] = {}
        for digest in sorted(geometry_payloads):
            payload = geometry_payloads[digest]
            geometry_id = _content_ref("geometry", digest)
            _put_content_record(
                geometry_registry,
                geometry_id,
                digest,
                {
                    "geometry_id": geometry_id,
                    "geometry_exact_hash": digest,
                    "content_hash": digest,
                    "kind": payload["kind"],
                    "coordinate_space": "source_entity_local",
                    "shape_signature_hash": payload.get(
                        "shape_signature_hash", ""
                    ),
                    "shape_signature_profile": payload.get(
                        "shape_signature_profile", ""
                    ),
                    "data": _externalize_geometry(
                        payload["data"],
                        chunk_bytes=chunk_bytes,
                        chunk_records=chunk_records,
                        chunks_dir=chunks_dir,
                    ),
                },
            )
        geometry_records = sorted(
            geometry_registry.values(), key=lambda item: str(item["geometry_id"])
        )
        geometry_chunk_records = sorted(
            chunk_records.values(), key=lambda item: str(item["chunk_id"])
        )
        property_records = sorted(
            property_sets.values(), key=lambda item: str(item["property_set_id"])
        )
        transform_records = sorted(
            transforms.values(), key=lambda item: str(item["transform_id"])
        )

        object_positions = _write_jsonl(temporary / "objects.jsonl", object_records)
        _write_jsonl(temporary / "geometries.jsonl", geometry_records)
        _write_jsonl(
            temporary / "geometry_chunks.jsonl", geometry_chunk_records
        )
        _write_jsonl(temporary / "property_sets.jsonl", property_records)
        _write_jsonl(temporary / "relations.jsonl", relation_records)
        _write_jsonl(temporary / "transforms.jsonl", transform_records)
        _write_jsonl(
            temporary / "drawing_revisions.jsonl", drawing_revision_records
        )
        _write_jsonl(
            temporary / "coordinate_frames.jsonl", coordinate_frame_records
        )
        _write_jsonl(
            temporary / "tolerance_profiles.jsonl", [tolerance_profile]
        )
        _write_jsonl(
            temporary / "derivation_runs.jsonl", derivation_run_records
        )
        occurrence_positions = _write_jsonl(
            temporary / "occurrences.jsonl", occurrence_records
        )
        _write_jsonl(summaries_dir / "objects.jsonl", object_summaries)
        _write_jsonl(summaries_dir / "blocks.jsonl", block_summaries)
        _write_jsonl(summaries_dir / "layers.jsonl", layer_summaries)
        _write_jsonl(summaries_dir / "regions.jsonl", region_records)
        _write_json(
            temporary / "source_document.json",
            _source_document_tables(raw_document),
        )

        tokenizer = _build_index(
            temporary / "index.sqlite",
            objects=object_records,
            object_positions=object_positions,
            occurrences=occurrence_records,
            occurrence_positions=occurrence_positions,
            properties=property_records,
            relations=relation_records,
        )

        by_object_type = Counter(
            str(record.get("object_type") or "object") for record in object_records
        )
        by_dxf = Counter(str(record.get("dxf") or "UNKNOWN") for record in object_records)
        occurrence_counts_by_dxf: Counter[str] = Counter()
        occurrence_bbox_by_dxf: Counter[str] = Counter()
        for occurrence in occurrence_records:
            source_object = object_by_id.get(str(occurrence.get("object") or ""), {})
            dxf = str(source_object.get("dxf") or "UNKNOWN")
            occurrence_counts_by_dxf[dxf] += 1
            if occurrence.get("bbox"):
                occurrence_bbox_by_dxf[dxf] += 1
        collection_files = (
            "objects.jsonl",
            "geometries.jsonl",
            "geometry_chunks.jsonl",
            "property_sets.jsonl",
            "relations.jsonl",
            "transforms.jsonl",
            "drawing_revisions.jsonl",
            "coordinate_frames.jsonl",
            "tolerance_profiles.jsonl",
            "derivation_runs.jsonl",
            "occurrences.jsonl",
            "summaries/objects.jsonl",
            "summaries/blocks.jsonl",
            "summaries/layers.jsonl",
            "summaries/regions.jsonl",
        )
        collection_bytes = {
            relative: (temporary / relative).stat().st_size
            for relative in collection_files
        }
        summary = {
            "ir_schema_version": CAD_IR_SCHEMA_VERSION,
            "package_type": "cad_ir",
            "record_kind": "cad_ir_summary",
            "source_objects": len(object_records),
            "unique_raw_record_hashes": len(
                {str(record["raw_record_hash"]) for record in object_records}
            ),
            "unique_normalized_fact_hashes": len(
                {
                    str(record["normalized_fact_hash"])
                    for record in object_records
                }
            ),
            "duplicate_normalized_fact_objects": len(object_records)
            - len(
                {
                    str(record["normalized_fact_hash"])
                    for record in object_records
                }
            ),
            "unique_projection_hashes": len(
                {str(record["projection_hash"]) for record in object_records}
            ),
            "unique_shape_signature_hashes": len(
                {
                    str(record["shape_signature_hash"])
                    for record in object_records
                    if record.get("shape_signature_hash")
                }
            ),
            "unique_structure_hashes": len(
                {
                    str(record["structure_hash"])
                    for record in object_records
                    if record.get("structure_hash")
                }
            ),
            "geometries": len(geometry_records),
            "geometry_references": sum(
                bool(record.get("geometry_ref")) for record in object_records
            ),
            "geometry_chunks": len(geometry_chunk_records),
            "property_sets": len(property_records),
            "property_references": sum(
                len(record.get("property_refs", [])) for record in object_records
            ),
            "transforms": len(transform_records),
            "drawing_revisions": len(drawing_revision_records),
            "coordinate_frames": len(coordinate_frame_records),
            "tolerance_profiles": 1,
            "derivation_runs": len(derivation_run_records),
            "relations": len(relation_records),
            "derived_object_relations": sum(
                bool(record.get(key))
                for record in object_records
                for key in (
                    "owner_ref",
                    "layer_ref",
                    "geometry_ref",
                    "transform_ref",
                )
            ),
            "derived_occurrence_relations": sum(
                1
                + bool(record.get("root_space"))
                + bool(record.get("parent_occurrence"))
                for record in occurrence_records
            ),
            "occurrences": len(occurrence_records),
            "object_summaries": len(object_summaries),
            "blocks": len(block_summaries),
            "layers": len(layer_summaries),
            "regions": len(region_records),
            "by_object_type": dict(sorted(by_object_type.items())),
            "by_dxf": dict(sorted(by_dxf.items())),
            "world_bbox_coverage_by_dxf": {
                dxf: {
                    "occurrences": occurrence_counts_by_dxf[dxf],
                    "with_bbox": occurrence_bbox_by_dxf[dxf],
                }
                for dxf in sorted(occurrence_counts_by_dxf)
            },
            "region_detection": region_status,
            "index": {
                "format": "sqlite",
                "json_payload_policy": "file_offset_only",
                "text_tokenizer": tokenizer,
                "spatial_index": "rtree",
                "relation_index": True,
                "property_index": True,
            },
            "storage": {
                "chunk_threshold_bytes": chunk_bytes,
                "collection_bytes": collection_bytes,
            },
            "drawing_summary": {
                "level_0": {
                    "objects": len(object_records),
                    "occurrences": len(occurrence_records),
                },
                "level_1": {
                    "blocks": len(block_summaries),
                    "layers": len(layer_summaries),
                    "regions": len(region_records),
                    "object_types": dict(sorted(by_object_type.items())),
                },
                "level_2": {
                    "normalized_fact_deduplication_ratio": (
                        0.0
                        if not object_records
                        else round(
                            1.0
                            - len(
                                {
                                    str(record["normalized_fact_hash"])
                                    for record in object_records
                                }
                            )
                            / len(object_records),
                            6,
                        )
                    ),
                    "geometry_reference_ratio": (
                        0.0
                        if not object_records
                        else round(
                            sum(
                                bool(record.get("geometry_ref"))
                                for record in object_records
                            )
                            / len(object_records),
                            6,
                        )
                    ),
                },
            },
        }
        _write_json(temporary / "summary.json", summary)
        state = {
            "ir_schema_version": CAD_IR_SCHEMA_VERSION,
            "package_type": "cad_ir",
            "status": "complete",
            "phase": "complete",
            "build_succeeded": True,
        }
        _write_json(temporary / "ir_state.json", state)

        artifacts: list[dict[str, Any]] = []
        for path in sorted(item for item in temporary.rglob("*") if item.is_file()):
            relative = str(path.relative_to(temporary))
            artifacts.append(
                {
                    "file": relative,
                    "sha256": sha256_file(path),
                    "size": path.stat().st_size,
                }
            )
        manifest = {
            "ir_schema_version": CAD_IR_SCHEMA_VERSION,
            "package_type": "cad_ir",
            "status": "complete",
            "engine_neutral_model": True,
            "authoritative_fact_layer_unchanged": True,
            "builder": {
                "parser": PARSER_NAME,
                "parser_version": PARSER_VERSION,
                "source_schema_version": SCHEMA_VERSION,
            },
            "source": {
                "export": str(export_dir),
                "engine": "libredwg",
                "raw_file": str(raw_path.relative_to(export_dir)),
                "raw_sha256": raw_hash_before,
                "dwg": _clean_json(source),
                "source_object_count": source_summary.get("objects"),
            },
            "identity": {
                "source_namespace": namespace,
                "drawing_revision_id": drawing_revision_ref,
                "source_id_scope": "package_local_alias",
                "source_id": "engine_alias_plus_handle_or_ordinal",
                "qualified_source_id": "drawing_revision_id_plus_source_id",
                "raw_record_hash": "sha256_of_complete_canonical_raw_record",
                "normalized_fact_hash": (
                    "sha256_of_complete_decoded_facts_without_own_identity_or_position"
                ),
                "projection_hash": "sha256_of_object_projection_including_lifted_raw_attributes",
                "geometry_exact_hash": "sha256_of_complete_reusable_local_geometry",
                "shape_signature_hash": (
                    "sha256_of_rotation_and_uniform_scale_neutral_shape_v1"
                ),
                "structure_hash": (
                    "merkle_sha256_of_ordered_block_members_and_nested_definitions"
                ),
                "qualified_occurrence_id": (
                    "drawing_revision_id_plus_occurrence_path"
                ),
            },
            "defaults": {
                "drawing_revision_ref": drawing_revision_ref,
                "world_coordinate_frame_ref": world_frame_ref,
                "tolerance_profile_ref": tolerance_profile[
                    "tolerance_profile_id"
                ],
                "derivation_run_ref": derivation_run_ref,
            },
            "collection_provenance": {
                "geometries.jsonl": derivation_run_ref,
                "relations.jsonl": derivation_run_ref,
                "occurrences.jsonl": derivation_run_ref,
                "summaries/blocks.jsonl": derivation_run_ref,
                "summaries/layers.jsonl": derivation_run_ref,
                "summaries/regions.jsonl": derivation_run_ref,
            },
            "files": {
                "objects": "objects.jsonl",
                "geometries": "geometries.jsonl",
                "geometry_chunks": "geometry_chunks.jsonl",
                "property_sets": "property_sets.jsonl",
                "relations": "relations.jsonl",
                "transforms": "transforms.jsonl",
                "drawing_revisions": "drawing_revisions.jsonl",
                "coordinate_frames": "coordinate_frames.jsonl",
                "tolerance_profiles": "tolerance_profiles.jsonl",
                "derivation_runs": "derivation_runs.jsonl",
                "occurrences": "occurrences.jsonl",
                "index": "index.sqlite",
                "object_summaries": "summaries/objects.jsonl",
                "block_summaries": "summaries/blocks.jsonl",
                "layer_summaries": "summaries/layers.jsonl",
                "region_summaries": "summaries/regions.jsonl",
                "source_document": "source_document.json",
                "summary": "summary.json",
                "state": "ir_state.json",
            },
            "artifacts": artifacts,
            "capabilities": {
                "full_raw_object_attributes": True,
                "source_document_tables": True,
                "content_addressed_geometry": True,
                "separated_fact_geometry_shape_and_structure_hashes": True,
                "chunked_large_arrays": True,
                "reference_object_graph": True,
                "role_specific_native_references": True,
                "drawing_revision_model": True,
                "coordinate_frame_model": True,
                "adaptive_tolerance_profile": True,
                "derivation_provenance": True,
                "property_index": True,
                "text_index": True,
                "spatial_index": True,
                "relation_index": True,
                "multi_level_summaries": True,
            },
            "limitations": {
                "source_semantics": "limited_to_persistent_libredwg_facts",
                "dynamic_block_runtime_state": "not_evaluated",
                "private_object_semantics": "class_and_raw_reference_only",
                "regions": "rebuildable_inference_not_ground_truth",
                "world_geometry": "rehydrate_local_geometry_through_transform_references",
                "shape_signature": (
                    "shape_v1_is_a_similarity_key_not_an_exact_or_semantic_identity"
                ),
            },
        }
        _write_json(temporary / "manifest.json", manifest)

        if sha256_file(raw_path) != raw_hash_before:
            raise CadIrError("raw LibreDWG JSON changed before CAD-IR publication")
        if output_dir.exists():
            raise CadIrError(f"CAD-IR output appeared during build: {output_dir}")
        os.replace(temporary, output_dir)
        return {"manifest": manifest, "summary": summary}
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def _artifact_map(manifest: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list):
        raise CadIrError("CAD-IR manifest has no artifact list")
    result: dict[str, Mapping[str, Any]] = {}
    for index, artifact in enumerate(artifacts):
        if not isinstance(artifact, Mapping):
            raise CadIrError(f"CAD-IR artifact {index} is not an object")
        relative = artifact.get("file")
        if not isinstance(relative, str) or not relative:
            raise CadIrError(f"CAD-IR artifact {index} has no file path")
        if relative in result:
            raise CadIrError(f"duplicate CAD-IR artifact path: {relative}")
        result[relative] = artifact
    return result


def _validate_ir_header(
    ir_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Path]]:
    """Validate package identity and resolve declared files without scanning data."""

    manifest = _load_object(ir_dir / "manifest.json")
    summary = _load_object(ir_dir / "summary.json")
    state = _load_object(ir_dir / "ir_state.json")
    expected = ("cad_ir", CAD_IR_SCHEMA_VERSION)
    for label, document in (
        ("manifest", manifest),
        ("summary", summary),
        ("state", state),
    ):
        identity = (
            document.get("package_type"),
            document.get("ir_schema_version"),
        )
        if identity != expected:
            raise CadIrError(
                f"{label} is not a compatible CAD-IR package: {identity}"
            )
    if manifest.get("status") != "complete" or state.get("build_succeeded") is not True:
        raise CadIrError("CAD-IR package is not marked complete")

    files = manifest.get("files")
    if not isinstance(files, Mapping):
        raise CadIrError("CAD-IR manifest has no files map")
    required = (
        "objects",
        "geometries",
        "geometry_chunks",
        "property_sets",
        "relations",
        "transforms",
        "drawing_revisions",
        "coordinate_frames",
        "tolerance_profiles",
        "derivation_runs",
        "occurrences",
        "index",
        "object_summaries",
        "block_summaries",
        "layer_summaries",
        "region_summaries",
        "summary",
        "state",
    )
    resolved: dict[str, Path] = {}
    for key in required:
        path = _safe_child(ir_dir, files.get(key), key)
        if not path.is_file():
            raise CadIrError(f"CAD-IR file is missing: {path}")
        resolved[key] = path
    return manifest, summary, resolved


def validate_ir_dir(
    ir_dir: Path, *, verify_hashes: bool = False
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate package identity, reference closure, index, and optional hashes."""

    ir_dir = ir_dir.expanduser().resolve()
    manifest, summary, resolved = _validate_ir_header(ir_dir)

    artifacts = _artifact_map(manifest)
    for relative, artifact in artifacts.items():
        path = _safe_child(ir_dir, relative, "artifact")
        if not path.is_file():
            raise CadIrError(f"CAD-IR artifact is missing: {path}")
        declared_size = artifact.get("size")
        if declared_size != path.stat().st_size:
            raise CadIrError(f"CAD-IR artifact size mismatch: {relative}")
        if verify_hashes:
            declared_hash = artifact.get("sha256")
            if declared_hash != sha256_file(path):
                raise CadIrError(f"CAD-IR artifact hash mismatch: {relative}")

    objects = _load_jsonl(resolved["objects"])
    geometries = _load_jsonl(resolved["geometries"])
    chunks = _load_jsonl(resolved["geometry_chunks"])
    properties = _load_jsonl(resolved["property_sets"])
    transforms = _load_jsonl(resolved["transforms"])
    drawing_revisions = _load_jsonl(resolved["drawing_revisions"])
    coordinate_frames = _load_jsonl(resolved["coordinate_frames"])
    tolerance_profiles = _load_jsonl(resolved["tolerance_profiles"])
    derivation_runs = _load_jsonl(resolved["derivation_runs"])
    occurrences = _load_jsonl(resolved["occurrences"])
    relations = _load_jsonl(resolved["relations"])
    object_summaries = _load_jsonl(resolved["object_summaries"])

    def unique_ids(records: Sequence[Mapping[str, Any]], key: str) -> set[str]:
        values = [str(record.get(key) or "") for record in records]
        if any(not value for value in values):
            raise CadIrError(f"CAD-IR {key} contains an empty identity")
        if len(values) != len(set(values)):
            raise CadIrError(f"CAD-IR {key} identities are not unique")
        return set(values)

    object_ids = unique_ids(objects, "source_id")
    geometry_ids = unique_ids(geometries, "geometry_id")
    chunk_ids = unique_ids(chunks, "chunk_id")
    property_ids = unique_ids(properties, "property_set_id")
    transform_ids = unique_ids(transforms, "transform_id")
    drawing_revision_ids = unique_ids(
        drawing_revisions, "drawing_revision_id"
    )
    coordinate_frame_ids = unique_ids(
        coordinate_frames, "coordinate_frame_id"
    )
    tolerance_profile_ids = unique_ids(
        tolerance_profiles, "tolerance_profile_id"
    )
    derivation_run_ids = unique_ids(derivation_runs, "derivation_run_id")
    occurrence_paths = unique_ids(occurrences, "occurrence_path")
    occurrence_ids = {f"occurrence:{path}" for path in occurrence_paths}
    defaults = manifest.get("defaults")
    defaults = defaults if isinstance(defaults, Mapping) else {}
    for key, known in (
        ("drawing_revision_ref", drawing_revision_ids),
        ("world_coordinate_frame_ref", coordinate_frame_ids),
        ("tolerance_profile_ref", tolerance_profile_ids),
        ("derivation_run_ref", derivation_run_ids),
    ):
        if defaults.get(key) not in known:
            raise CadIrError(f"CAD-IR default reference is missing: {key}")
    relation_keys = [
        (
            str(record.get("type") or ""),
            str(record.get("from") or ""),
            str(record.get("to") or ""),
            str(record.get("role") or ""),
        )
        for record in relations
    ]
    if any(not key[0] or not key[1] or not key[2] for key in relation_keys):
        raise CadIrError("CAD-IR relation contains an empty type or endpoint")
    if len(relation_keys) != len(set(relation_keys)):
        raise CadIrError("CAD-IR relations are not unique")
    summarized_objects = [
        str(record.get("object") or "") for record in object_summaries
    ]
    if len(summarized_objects) != len(set(summarized_objects)):
        raise CadIrError("CAD-IR object summaries are not unique")
    if not set(summarized_objects).issubset(object_ids):
        raise CadIrError("CAD-IR object summary references an unknown object")

    for record in objects:
        for key in ("raw_record_hash", "normalized_fact_hash", "projection_hash"):
            if not record.get(key):
                raise CadIrError(
                    f"object {key} is missing: {record['source_id']}"
                )
        if record.get("geometry_ref") and record["geometry_ref"] not in geometry_ids:
            raise CadIrError(f"object geometry reference is missing: {record['source_id']}")
        if record.get("transform_ref") and record["transform_ref"] not in transform_ids:
            raise CadIrError(f"object transform reference is missing: {record['source_id']}")
        for reference in record.get("property_refs", []):
            if reference not in property_ids:
                raise CadIrError(
                    f"object property-set reference is missing: {record['source_id']}"
                )
        drawing_revision_ref = record.get("drawing_revision_ref")
        if drawing_revision_ref and drawing_revision_ref not in drawing_revision_ids:
            raise CadIrError(
                f"object drawing revision is missing: {record['source_id']}"
            )
        coordinate_frame_ref = record.get("coordinate_frame_ref")
        if coordinate_frame_ref and coordinate_frame_ref not in coordinate_frame_ids:
            raise CadIrError(
                f"object coordinate frame is missing: {record['source_id']}"
            )
    for geometry in geometries:
        stack = [geometry.get("data")]
        while stack:
            value = stack.pop()
            if isinstance(value, Mapping):
                references = value.get("chunk_refs")
                if isinstance(references, list):
                    for reference in references:
                        if reference not in chunk_ids:
                            raise CadIrError(
                                f"geometry chunk reference is missing: {reference}"
                            )
                stack.extend(value.values())
            elif isinstance(value, list):
                stack.extend(value)
    for chunk in chunks:
        chunk_path = _safe_child(ir_dir, chunk.get("file"), "geometry chunk")
        if not chunk_path.is_file():
            raise CadIrError(f"geometry chunk file is missing: {chunk_path}")
        if chunk.get("content_hash") != sha256_file(chunk_path):
            # Chunk content_hash is over the canonical object without its
            # trailing JSONL newline; verify that semantic form as well.
            payload = _load_object(chunk_path)
            if chunk.get("content_hash") != _content_hash(payload):
                raise CadIrError(f"geometry chunk content mismatch: {chunk_path}")

    all_ids = (
        object_ids
        | geometry_ids
        | property_ids
        | transform_ids
        | drawing_revision_ids
        | coordinate_frame_ids
        | tolerance_profile_ids
        | derivation_run_ids
        | occurrence_ids
    )
    for occurrence in occurrences:
        if occurrence.get("object") not in object_ids:
            raise CadIrError(
                f"occurrence object reference is missing: {occurrence['occurrence_path']}"
            )
        for key in ("transform_ref", "instance_transform_ref"):
            reference = occurrence.get(key)
            if reference and reference not in transform_ids:
                raise CadIrError(
                    f"occurrence {key} is missing: {occurrence['occurrence_path']}"
                )
        parent = occurrence.get("parent_occurrence")
        if parent and parent not in occurrence_ids:
                raise CadIrError(
                    f"occurrence parent is missing: {occurrence['occurrence_path']}"
                )
        drawing_revision_ref = occurrence.get("drawing_revision_ref")
        if drawing_revision_ref and drawing_revision_ref not in drawing_revision_ids:
            raise CadIrError(
                "occurrence drawing revision is missing: "
                f"{occurrence['occurrence_path']}"
            )
        coordinate_frame_ref = occurrence.get("coordinate_frame_ref")
        if coordinate_frame_ref and coordinate_frame_ref not in coordinate_frame_ids:
            raise CadIrError(
                "occurrence coordinate frame is missing: "
                f"{occurrence['occurrence_path']}"
            )
    for relation in relations:
        if relation.get("from") not in all_ids or relation.get("to") not in all_ids:
            raise CadIrError(
                "relation endpoint is missing: "
                f"{relation.get('type')} {relation.get('from')} -> {relation.get('to')}"
            )

    connection = sqlite3.connect(str(resolved["index"]))
    try:
        check = connection.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise CadIrError(f"CAD-IR SQLite quick_check failed: {check}")
        indexed_objects = connection.execute("SELECT COUNT(*) FROM objects").fetchone()[0]
        indexed_occurrences = connection.execute(
            "SELECT COUNT(*) FROM occurrences"
        ).fetchone()[0]
    finally:
        connection.close()
    if indexed_objects != len(objects) or indexed_occurrences != len(occurrences):
        raise CadIrError("CAD-IR SQLite row counts do not match JSONL collections")
    return manifest, summary


def _fts_query(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _read_indexed_records(
    ir_dir: Path, rows: Sequence[Sequence[Any]]
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    streams: dict[str, Any] = {}
    try:
        for relative, offset, length in rows:
            relative = str(relative)
            if relative not in streams:
                path = _safe_child(ir_dir, relative, "indexed JSONL")
                streams[relative] = path.open("rb")
            stream = streams[relative]
            stream.seek(int(offset))
            raw = stream.read(int(length))
            value = json.loads(raw.decode("utf-8"))
            if not isinstance(value, dict):
                raise CadIrError(f"indexed JSONL record is not an object: {relative}")
            records.append(value)
    finally:
        for stream in streams.values():
            stream.close()
    return records


def query_ir_records(
    ir_dir: Path,
    *,
    scope: str = "objects",
    handle: str | None = None,
    dxf: str | None = None,
    layer: str | None = None,
    text_value: str | None = None,
    bbox: Sequence[float] | None = None,
    relation_type: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Query compact JSONL records through rebuildable SQLite indexes."""

    ir_dir = ir_dir.expanduser().resolve()
    _manifest, _summary, resolved = _validate_ir_header(ir_dir)
    if scope not in {"objects", "occurrences"}:
        raise CadIrError("scope must be 'objects' or 'occurrences'")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise CadIrError("limit must be a positive integer")
    expected_handle = normalize_handle(handle) if handle else None
    if handle and not expected_handle:
        raise CadIrError(f"invalid hexadecimal handle: {handle}")
    expected_dxf = dxf.upper() if dxf else None
    layer_fold = layer.casefold() if layer else None

    box: tuple[float, float, float, float] | None = None
    if bbox is not None:
        if scope != "occurrences":
            raise CadIrError("bbox queries require scope='occurrences'")
        if len(bbox) != 4:
            raise CadIrError("bbox must contain min_x, min_y, max_x, max_y")
        values: list[float] = []
        for value in bbox:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise CadIrError("bbox coordinates must be finite numbers")
            number = float(value)
            if not math.isfinite(number):
                raise CadIrError("bbox coordinates must be finite numbers")
            values.append(number)
        if values[0] > values[2] or values[1] > values[3]:
            raise CadIrError("bbox minimums must not exceed maximums")
        box = (values[0], values[1], values[2], values[3])

    connection = sqlite3.connect(str(resolved["index"]))
    try:
        parameters: list[Any] = []
        clauses: list[str] = []
        joins: list[str] = []
        if scope == "objects":
            base = "objects o"
            json_columns = "o.json_file, o.json_offset, o.json_length"
            order = "o.id"
        else:
            base = "occurrences q JOIN objects o ON o.source_id = q.object_ref"
            json_columns = "q.json_file, q.json_offset, q.json_length"
            order = "q.id"
        if expected_handle:
            clauses.append("o.handle = ?")
            parameters.append(expected_handle)
        if expected_dxf:
            clauses.append("o.dxf = ?")
            parameters.append(expected_dxf)
        if layer_fold:
            clauses.append("lower(o.layer_name) LIKE ?")
            parameters.append(f"%{layer_fold}%")
        if text_value:
            tokenizer = connection.execute(
                "SELECT value FROM metadata WHERE key='object_fts_tokenizer'"
            ).fetchone()
            tokenizer_name = str(tokenizer[0]) if tokenizer else ""
            if tokenizer_name == "trigram" and len(text_value) < 3:
                clauses.append(
                    "lower(coalesce(o.text_value, '') || ' ' || "
                    "coalesce(o.name, '') || ' ' || coalesce(o.layer_name, '')) LIKE ?"
                )
                parameters.append(f"%{text_value.casefold()}%")
            else:
                joins.append("JOIN object_fts f ON f.rowid = o.id")
                clauses.append("object_fts MATCH ?")
                parameters.append(_fts_query(text_value.casefold()))
        if relation_type:
            clauses.append(
                "EXISTS (SELECT 1 FROM relation_graph rel "
                "WHERE rel.from_ref = o.source_id AND rel.type = ?)"
            )
            parameters.append(relation_type.upper())
        if box:
            joins.append("JOIN occurrence_rtree r ON r.id = q.id")
            clauses.extend(
                ("r.max_x >= ?", "r.min_x <= ?", "r.max_y >= ?", "r.min_y <= ?")
            )
            parameters.extend((box[0], box[2], box[1], box[3]))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        from_sql = " ".join((base, *joins))
        matched = connection.execute(
            f"SELECT COUNT(*) FROM {from_sql}{where}", parameters
        ).fetchone()[0]
        rows = connection.execute(
            f"SELECT {json_columns} FROM {from_sql}{where} "
            f"ORDER BY {order} LIMIT ?",
            [*parameters, limit],
        ).fetchall()
    except sqlite3.Error as error:
        raise CadIrError(f"CAD-IR query failed: {error}") from error
    finally:
        connection.close()
    records = _read_indexed_records(ir_dir, rows)
    return {
        "ir_schema_version": CAD_IR_SCHEMA_VERSION,
        "scope": scope,
        "matched": int(matched),
        "returned": len(records),
        "truncated": int(matched) > len(records),
        "records": records,
    }
