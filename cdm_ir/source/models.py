"""Engine-neutral L1 objects for typed CAD source facts."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from dataclasses import asdict, dataclass
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Union


SCHEMA_VERSION = "0.3.0"


_CANONICAL_DXF_TYPES = {
    "ACAD_EVALUATION_GRAPH": "EVALUATION_GRAPH",
    "ACDBASSOCNETWORK": "ASSOCNETWORK",
    "ACDBASSOCVARIABLE": "ASSOCVARIABLE",
    "ACDBDETAILVIEWSTYLE": "DETAILVIEWSTYLE",
    "ACDBDICTIONARYWDFLT": "DICTIONARYWDFLT",
    "ACDBPLACEHOLDER": "PLACEHOLDER",
    "ACDBSECTIONVIEWSTYLE": "SECTIONVIEWSTYLE",
    "ACDB_BLOCKREPRESENTATION_DATA": "BLOCKREPRESENTATION",
    "ACDB_DYNAMICBLOCKPURGEPREVENTER_VERSION": "DYNAMICBLOCKPURGEPREVENTER",
    "BLOCK_HEADER": "BLOCK_DEFINITION",
    "BLOCK_RECORD": "BLOCK_DEFINITION",
    "DIMENSION_ALIGNED": "DIMENSION",
    "DIMENSION_ANG2LN": "DIMENSION",
    "DIMENSION_LINEAR": "DIMENSION",
}


def canonical_dxf_type(dxf_type: str) -> str:
    """Return the narrow engine-neutral CAD type used only for fusion."""

    value = str(dxf_type or "UNKNOWN").strip().upper()
    return _CANONICAL_DXF_TYPES.get(value, value)


_DIMENSION_SUBTYPE_ALIASES = {
    "rotated": "linear",
    "rot": "linear",
    "linear": "linear",
    "aligned": "aligned",
    "angular_2_line": "angular_2_line",
    "angular2ln": "angular_2_line",
    "ang2ln": "angular_2_line",
}


def canonical_dimension_subtype(
    value: Any = None,
    *,
    dxf_type: str = "",
) -> str:
    """Normalize engine-specific dimension subtype names (rotated → linear)."""

    raw = str(value or "").strip().lower()
    if raw in _DIMENSION_SUBTYPE_ALIASES:
        return _DIMENSION_SUBTYPE_ALIASES[raw]
    dxf = str(dxf_type or "").strip().upper()
    if dxf in {"DIMENSION_LINEAR", "DIMENSION_ROTATED"}:
        return "linear"
    if dxf == "DIMENSION_ALIGNED":
        return "aligned"
    if dxf in {"DIMENSION_ANG2LN", "DIMENSION_ANGULAR"}:
        return "angular_2_line"
    return raw or "unknown"


def normalise_handle(value: Any) -> str:
    """Uppercase handle without a leading 0x, matching source access."""

    return str(value or "").strip().upper().removeprefix("0X")


def _without_none(values: Mapping[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def compute_content_hash(
    *,
    record_kind: str,
    dxf_type: str,
    class_name: str,
    owner: Optional["SourceReference"],
    layer: Optional["SourceReference"],
    block: Optional["SourceReference"],
    payload: "TypedPayload",
    xdata: List["XDataPayload"],
) -> str:
    """Hash stable normalized content while excluding identity and raw location."""

    canonical = {
        "record_kind": record_kind,
        "dxf_type": dxf_type,
        "class": class_name,
        "owner": owner.to_dict() if owner else None,
        "layer": layer.to_dict() if layer else None,
        "block": block.to_dict() if block else None,
        "payload": payload.to_dict(),
        "xdata": [group.to_dict() for group in xdata],
    }
    encoded = json.dumps(
        _content_value(canonical),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_semantic_content_hash(
    *,
    dxf_type: str,
    payload: Union["TypedPayload", Mapping[str, Any]],
) -> str:
    """Hash the stable semantic projection shared by different DWG engines.

    This intentionally excludes engine-only runtime state, source identity,
    coordinates, styles and XData.  Those remain represented by content_hash.
    """

    values = _payload_mapping(payload)
    kind = str(values.get("kind") or "OpaquePayload")
    projection: Dict[str, Any] = {
        "canonical_dxf_type": canonical_dxf_type(dxf_type),
        "payload_kind": kind,
    }
    if kind == "TextPayload":
        projection["text"] = _semantic_text(values.get("value"))
    elif kind == "MTextPayload":
        projection["text"] = _semantic_text(
            values.get("contents") or values.get("plain_text")
        )
    elif kind == "AttributePayload":
        projection.update(
            {
                "tag": _semantic_tag(values.get("tag")),
                "value": _semantic_text(values.get("value")),
            }
        )
    elif kind == "AttributeDefinitionPayload":
        projection.update(
            {
                "tag": _semantic_tag(values.get("tag")),
                "prompt": _semantic_text(values.get("prompt")),
                "default_value": _semantic_text(values.get("default_value")),
            }
        )
    elif kind == "DimensionPayload":
        projection.update(
            {
                "subtype": _semantic_text(values.get("subtype")),
                "dimension_text": _semantic_text(values.get("dimension_text")),
                "measurement": _normalise_number(values.get("measurement")),
            }
        )
    elif kind == "BlockPayload":
        projection["name"] = _normalise_block_name(values.get("name"))
    elif kind == "InsertPayload":
        projection.update(
            {
                "referenced_block_handle": _reference_handle(
                    values.get("referenced_block_ref")
                ),
                "has_attributes": bool(values.get("has_attributes")),
                "attribute_count": int(values.get("attribute_count") or 0),
            }
        )
    elif kind == "LayoutPayload":
        projection.update(
            {
                "name": _semantic_text(values.get("name")),
                "block_handle": _reference_handle(values.get("block_ref")),
            }
        )
    elif kind == "ViewportPayload":
        projection["number"] = values.get("number")
    elif kind == "XRecordPayload":
        projection["entries"] = [
            {
                "group_code": item.get("group_code"),
                "value": _projection_value(item.get("value")),
            }
            for item in values.get("entries") or []
            if isinstance(item, Mapping)
        ]
    elif kind == "HatchPayload":
        projection.update(
            {
                "pattern_name": _semantic_text(values.get("pattern_name")),
                "solid_fill": values.get("solid_fill"),
                "gradient": values.get("gradient"),
                "pattern_angle": _normalise_number(values.get("pattern_angle")),
            }
        )
    elif kind == "PolylinePayload":
        projection["closed"] = bool(values.get("closed"))
    return _projection_hash("semantic-v1", projection)


def compute_geometry_hash(
    *,
    dxf_type: str,
    payload: Union["TypedPayload", Mapping[str, Any]],
) -> Optional[str]:
    """Hash only normalized geometry and placement; return None when absent."""

    values = _payload_mapping(payload)
    kind = str(values.get("kind") or "OpaquePayload")
    geometry: Optional[Dict[str, Any]] = None
    if kind == "LinePayload":
        points = [_point(values.get("start")), _point(values.get("end"))]
        if all(point is not None for point in points):
            geometry = {"points": sorted(points)}
    elif kind == "ArcPayload":
        geometry = _present_mapping(
            center=_point(values.get("center")),
            radius=_normalise_number(values.get("radius")),
            start_angle=_normalise_number(values.get("start_angle")),
            end_angle=_normalise_number(values.get("end_angle")),
            normal=_vector(values.get("normal")),
        )
    elif kind == "CirclePayload":
        geometry = _present_mapping(
            center=_point(values.get("center")),
            radius=_normalise_number(values.get("radius")),
            normal=_vector(values.get("normal")),
        )
    elif kind == "PolylinePayload":
        vertices = []
        for value in values.get("vertices") or []:
            if not isinstance(value, Mapping):
                continue
            point = _point(value.get("point"))
            if point is None:
                continue
            vertices.append(
                {
                    "point": point,
                    "bulge": _normalise_number(value.get("bulge") or 0.0),
                    "start_width": _normalise_number(
                        value.get("start_width") or 0.0
                    ),
                    "end_width": _normalise_number(value.get("end_width") or 0.0),
                }
            )
        if vertices:
            geometry = {
                "closed": bool(values.get("closed")),
                "elevation": _normalise_number(values.get("elevation") or 0.0),
                "vertices": vertices,
            }
    elif kind == "HatchPayload":
        loops = _hatch_geometry(values.get("loops") or [])
        if loops:
            geometry = {
                "elevation": _normalise_number(values.get("elevation") or 0.0),
                "loops": loops,
            }
    elif kind in {"TextPayload", "AttributePayload", "AttributeDefinitionPayload"}:
        anchor = _point(values.get("alignment_point")) or _point(
            values.get("insertion_point")
        )
        if anchor is not None:
            geometry = _present_mapping(
                anchor=anchor,
                height=_normalise_number(values.get("height")),
                rotation=_normalise_number(values.get("rotation") or 0.0),
            )
    elif kind == "MTextPayload":
        anchor = _point(values.get("insertion_point"))
        if anchor is not None:
            geometry = _present_mapping(
                anchor=anchor,
                text_height=_normalise_number(values.get("text_height")),
                rotation=_normalise_number(values.get("rotation") or 0.0),
            )
    elif kind == "DimensionPayload":
        definition_points = _dimension_points(values.get("definition_points") or {})
        geometry = _present_mapping(
            definition_points=definition_points or None,
            text_position=_point(values.get("text_position")),
            measurement=_normalise_number(values.get("measurement")),
        )
    elif kind == "BlockPayload":
        point = _point(values.get("base_point"))
        if point is not None:
            geometry = {"base_point": point}
    elif kind == "InsertPayload":
        point = _point(values.get("insertion_point"))
        if point is not None:
            geometry = _present_mapping(
                insertion_point=point,
                scale=_vector(values.get("scale")),
                rotation=_normalise_number(values.get("rotation") or 0.0),
                referenced_block_handle=_reference_handle(
                    values.get("referenced_block_ref")
                ),
            )
    elif kind == "LayoutPayload":
        geometry = _present_mapping(
            limits_min=_point(values.get("limits_min")),
            limits_max=_point(values.get("limits_max")),
            extents_min=_point(values.get("extents_min")),
            extents_max=_point(values.get("extents_max")),
            paper_size=_vector(values.get("paper_size")),
        )
    elif kind == "ViewportPayload":
        geometry = _present_mapping(
            center=_point(values.get("center")),
            width=_normalise_number(values.get("width")),
            height=_normalise_number(values.get("height")),
            view_target=_point(values.get("view_target")),
            view_direction=_vector(values.get("view_direction")),
            twist_angle=_normalise_number(values.get("twist_angle") or 0.0),
        )
    if not geometry:
        return None
    return _projection_hash(
        "geometry-v1",
        {
            "canonical_dxf_type": canonical_dxf_type(dxf_type),
            "payload_kind": kind,
            "geometry": geometry,
        },
    )


def _payload_mapping(
    payload: Union["TypedPayload", Mapping[str, Any]],
) -> Mapping[str, Any]:
    return payload.to_dict() if isinstance(payload, TypedPayload) else payload


def _projection_hash(namespace: str, value: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        _projection_value(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(namespace.encode("ascii") + b"\0" + encoded).hexdigest()


def _projection_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _projection_value(item)
            for key, item in value.items()
            if item is not None and key != "source_record_id"
        }
    if isinstance(value, (list, tuple)):
        return [_projection_value(item) for item in value]
    if isinstance(value, float):
        return _normalise_number(value)
    if isinstance(value, str):
        return unicodedata.normalize("NFKC", value).replace("\r\n", "\n")
    return value


def _normalise_number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    number = round(number, 9)
    return 0.0 if number == 0 else number


def _point(value: Any) -> Optional[List[float]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    result = [number for item in value if (number := _normalise_number(item)) is not None]
    if not result:
        return None
    while len(result) > 2 and result[-1] == 0.0:
        result.pop()
    return result


def _vector(value: Any) -> Optional[List[float]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    result = [number for item in value if (number := _normalise_number(item)) is not None]
    return result or None


def _present_mapping(**values: Any) -> Optional[Dict[str, Any]]:
    result = {key: value for key, value in values.items() if value is not None}
    return result or None


def _reference_handle(value: Any) -> Optional[str]:
    if not isinstance(value, Mapping):
        return None
    handle = str(value.get("handle") or "").strip().upper().removeprefix("0X")
    return handle or None


def _semantic_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\\A\d+;", "", text)
    text = text.replace("\\P", "\n")
    return "\n".join(part.strip() for part in text.split("\n")).strip()


def _semantic_tag(value: Any) -> str:
    return _semantic_text(value).upper()


def _normalise_block_name(value: Any) -> str:
    name = _semantic_text(value)
    if re.fullmatch(r"\*[ADU]\d*", name, flags=re.IGNORECASE):
        return name[:2].upper()
    return name


def _dimension_points(value: Any) -> Dict[str, List[float]]:
    if not isinstance(value, Mapping):
        return {}
    aliases = {
        "def_pt": "dimension_line_point",
        "dimension_line_point": "dimension_line_point",
        "xline1_pt": "extension_line_1_point",
        "extension_line_1_point": "extension_line_1_point",
        "xline2_pt": "extension_line_2_point",
        "extension_line_2_point": "extension_line_2_point",
        "arc_point": "arc_point",
        "center_point": "center_point",
        "chord_point": "chord_point",
        "far_chord_point": "far_chord_point",
    }
    result: Dict[str, List[float]] = {}
    for key, canonical in aliases.items():
        point = _point(value.get(key))
        if point is not None:
            result[canonical] = point
    return result


def _hatch_geometry(values: Any) -> List[Dict[str, Any]]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        return []
    loops: List[Dict[str, Any]] = []
    for loop in values:
        if not isinstance(loop, Mapping):
            continue
        points: List[List[float]] = []
        for vertex in loop.get("vertices") or []:
            if not isinstance(vertex, Mapping):
                continue
            point = _point(
                vertex.get("point")
                or vertex.get("point_ocs")
                or vertex.get("point_wcs")
            )
            if point is not None:
                points.append(point)
        if not points:
            for edge in loop.get("edges") or []:
                if not isinstance(edge, Mapping):
                    continue
                start = _point(edge.get("start"))
                end = _point(edge.get("end"))
                if start is not None:
                    points.append(start)
                if end is not None:
                    points.append(end)
        if points:
            loops.append({"points": points})
    return loops


def _content_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            key: _content_value(item)
            for key, item in value.items()
            if key != "source_record_id"
        }
    if isinstance(value, list):
        return [_content_value(item) for item in value]
    return value


@dataclass(frozen=True)
class RawReference:
    """Pointer to one line or object in an immutable parser export."""

    file: str
    object_ordinal: int
    object_index: int

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SourceReference:
    """Lightweight reference to another source object without expansion."""

    handle: str
    source_record_id: Optional[str]
    name: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return _without_none(asdict(self))


@dataclass(frozen=True)
class CoordinateFrame:
    """The native DWG coordinate frame and its declared drawing units."""

    coordinate_frame_id: str
    artifact_revision_id: str
    frame_kind: str
    origin: List[float]
    x_axis: List[float]
    y_axis: List[float]
    z_axis: List[float]
    unit_code: int
    unit_name: str
    unit_status: str
    unit_scale_to_meters: Optional[float]
    measurement_system: Optional[str]

    def to_dict(self) -> Dict[str, Any]:
        return _without_none(
            {
                "schema_version": SCHEMA_VERSION,
                "object_type": "CoordinateFrame",
                **asdict(self),
            }
        )


@dataclass(frozen=True)
class XDataPayload:
    """One application-scoped XData chain attached to a source object."""

    application_name: str
    application_ref: Optional[SourceReference]
    items: List[Dict[str, Any]]
    declared_size: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return _without_none(
            {
                "kind": "XDataPayload",
                "application_name": self.application_name,
                "application_ref": (
                    self.application_ref.to_dict() if self.application_ref else None
                ),
                "declared_size": self.declared_size,
                "items": self.items,
            }
        )


class TypedPayload:
    """Base interface implemented by CAD-type-specific payloads."""

    kind: ClassVar[str] = "TypedPayload"

    def to_dict(self) -> Dict[str, Any]:
        values = _without_none(asdict(self))
        return {"kind": self.kind, **values}


@dataclass(frozen=True)
class TextPayload(TypedPayload):
    kind: ClassVar[str] = "TextPayload"
    value: str = ""
    insertion_point: Optional[List[float]] = None
    alignment_point: Optional[List[float]] = None
    height: Optional[float] = None
    rotation: Optional[float] = None
    width_factor: Optional[float] = None
    oblique_angle: Optional[float] = None
    horizontal_alignment: Optional[int] = None
    vertical_alignment: Optional[int] = None
    normal: Optional[List[float]] = None
    style_ref: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class MTextPayload(TypedPayload):
    kind: ClassVar[str] = "MTextPayload"
    contents: str = ""
    plain_text: Optional[str] = None
    insertion_point: Optional[List[float]] = None
    x_axis_direction: Optional[List[float]] = None
    normal: Optional[List[float]] = None
    rotation: Optional[float] = None
    text_height: Optional[float] = None
    rectangle_width: Optional[float] = None
    rectangle_height: Optional[float] = None
    extents_width: Optional[float] = None
    extents_height: Optional[float] = None
    attachment: Optional[int] = None
    flow_direction: Optional[int] = None
    line_spacing_style: Optional[int] = None
    line_spacing_factor: Optional[float] = None
    background_fill_flag: Optional[int] = None
    style_ref: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class AttributePayload(TypedPayload):
    kind: ClassVar[str] = "AttributePayload"
    tag: str = ""
    value: str = ""
    insertion_point: Optional[List[float]] = None
    alignment_point: Optional[List[float]] = None
    height: Optional[float] = None
    rotation: Optional[float] = None
    width_factor: Optional[float] = None
    horizontal_alignment: Optional[int] = None
    vertical_alignment: Optional[int] = None
    invisible: Optional[bool] = None
    constant: Optional[bool] = None
    verifiable: Optional[bool] = None
    preset: Optional[bool] = None
    locked_in_block: Optional[bool] = None
    position_locked: Optional[bool] = None
    normal: Optional[List[float]] = None
    style_ref: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class AttributeDefinitionPayload(TypedPayload):
    kind: ClassVar[str] = "AttributeDefinitionPayload"
    tag: str = ""
    prompt: str = ""
    default_value: str = ""
    insertion_point: Optional[List[float]] = None
    alignment_point: Optional[List[float]] = None
    height: Optional[float] = None
    rotation: Optional[float] = None
    width_factor: Optional[float] = None
    horizontal_alignment: Optional[int] = None
    vertical_alignment: Optional[int] = None
    invisible: Optional[bool] = None
    constant: Optional[bool] = None
    verifiable: Optional[bool] = None
    preset: Optional[bool] = None
    locked_in_block: Optional[bool] = None
    position_locked: Optional[bool] = None
    normal: Optional[List[float]] = None
    style_ref: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class LinePayload(TypedPayload):
    kind: ClassVar[str] = "LinePayload"
    start: Optional[List[float]] = None
    end: Optional[List[float]] = None
    length: Optional[float] = None
    thickness: Optional[float] = None
    normal: Optional[List[float]] = None


@dataclass(frozen=True)
class ArcPayload(TypedPayload):
    kind: ClassVar[str] = "ArcPayload"
    center: Optional[List[float]] = None
    radius: Optional[float] = None
    start_angle: Optional[float] = None
    end_angle: Optional[float] = None
    total_angle: Optional[float] = None
    length: Optional[float] = None
    thickness: Optional[float] = None
    normal: Optional[List[float]] = None


@dataclass(frozen=True)
class CirclePayload(TypedPayload):
    kind: ClassVar[str] = "CirclePayload"
    center: Optional[List[float]] = None
    radius: Optional[float] = None
    diameter: Optional[float] = None
    circumference: Optional[float] = None
    thickness: Optional[float] = None
    normal: Optional[List[float]] = None


@dataclass(frozen=True)
class PolylinePayload(TypedPayload):
    kind: ClassVar[str] = "PolylinePayload"
    closed: bool = False
    elevation: Optional[float] = None
    thickness: Optional[float] = None
    normal: Optional[List[float]] = None
    constant_width: Optional[float] = None
    length: Optional[float] = None
    area: Optional[float] = None
    vertices: Optional[List[Dict[str, Any]]] = None


@dataclass(frozen=True)
class HatchPayload(TypedPayload):
    kind: ClassVar[str] = "HatchPayload"
    elevation: Optional[float] = None
    normal: Optional[List[float]] = None
    associative: Optional[bool] = None
    solid_fill: Optional[bool] = None
    gradient: Optional[bool] = None
    pattern_type: Optional[int] = None
    pattern_name: Optional[str] = None
    pattern_angle: Optional[float] = None
    pattern_scale: Optional[float] = None
    pattern_double: Optional[bool] = None
    hatch_style: Optional[int] = None
    area: Optional[float] = None
    loops: Optional[List[Dict[str, Any]]] = None


@dataclass(frozen=True)
class DimensionPayload(TypedPayload):
    kind: ClassVar[str] = "DimensionPayload"
    subtype: str = "unknown"
    dimension_text: str = ""
    measurement: Optional[float] = None
    text_position: Optional[List[float]] = None
    text_rotation: Optional[float] = None
    normal: Optional[List[float]] = None
    elevation: Optional[float] = None
    style_ref: Optional[Dict[str, Any]] = None
    dimension_block_ref: Optional[Dict[str, Any]] = None
    definition_points: Optional[Dict[str, List[float]]] = None


@dataclass(frozen=True)
class BlockPayload(TypedPayload):
    kind: ClassVar[str] = "BlockPayload"
    name: str = ""
    base_point: Optional[List[float]] = None
    is_anonymous: Optional[bool] = None
    is_layout: Optional[bool] = None
    is_xref: Optional[bool] = None
    is_overlay: Optional[bool] = None
    is_unloaded: Optional[bool] = None
    is_dynamic: Optional[bool] = None
    reference_count: Optional[int] = None
    member_count: Optional[int] = None


@dataclass(frozen=True)
class InsertPayload(TypedPayload):
    kind: ClassVar[str] = "InsertPayload"
    insertion_point: Optional[List[float]] = None
    scale: Optional[List[float]] = None
    rotation: Optional[float] = None
    normal: Optional[List[float]] = None
    referenced_block_ref: Optional[Dict[str, Any]] = None
    has_attributes: bool = False
    attribute_count: int = 0
    is_dynamic: Optional[bool] = None
    dynamic_definition_ref: Optional[Dict[str, Any]] = None
    anonymous_block_ref: Optional[Dict[str, Any]] = None
    dynamic_properties: Optional[List[Dict[str, Any]]] = None


@dataclass(frozen=True)
class LayoutPayload(TypedPayload):
    kind: ClassVar[str] = "LayoutPayload"
    name: str = ""
    block_ref: Optional[Dict[str, Any]] = None
    tab_order: Optional[int] = None
    tab_selected: Optional[bool] = None
    viewport_refs: Optional[List[Dict[str, Any]]] = None
    limits_min: Optional[List[float]] = None
    limits_max: Optional[List[float]] = None
    extents_min: Optional[List[float]] = None
    extents_max: Optional[List[float]] = None
    paper_size: Optional[List[float]] = None
    paper_units: Optional[int] = None
    plot_window: Optional[Dict[str, float]] = None
    plot_rotation: Optional[int] = None
    plot_scale: Optional[float] = None


@dataclass(frozen=True)
class ViewportPayload(TypedPayload):
    kind: ClassVar[str] = "ViewportPayload"
    number: Optional[int] = None
    on: Optional[bool] = None
    locked: Optional[bool] = None
    center: Optional[List[float]] = None
    width: Optional[float] = None
    height: Optional[float] = None
    view_target: Optional[List[float]] = None
    view_direction: Optional[List[float]] = None
    view_height: Optional[float] = None
    view_center: Optional[List[float]] = None
    twist_angle: Optional[float] = None
    lens_length: Optional[float] = None
    perspective: Optional[bool] = None
    custom_scale: Optional[float] = None
    standard_scale: Optional[int] = None
    frozen_layer_refs: Optional[List[Dict[str, Any]]] = None


@dataclass(frozen=True)
class XRecordPayload(TypedPayload):
    kind: ClassVar[str] = "XRecordPayload"
    entries: Optional[List[Dict[str, Any]]] = None
    declared_size: Optional[int] = None
    cloning_flag: Optional[int] = None
    translate_references: Optional[bool] = None


@dataclass(frozen=True)
class OpaquePayload(TypedPayload):
    """Small placeholder; unsupported detail remains reachable through raw_ref."""

    kind: ClassVar[str] = "OpaquePayload"


Payload = Union[
    TextPayload,
    MTextPayload,
    AttributePayload,
    AttributeDefinitionPayload,
    LinePayload,
    ArcPayload,
    CirclePayload,
    PolylinePayload,
    HatchPayload,
    DimensionPayload,
    BlockPayload,
    InsertPayload,
    LayoutPayload,
    ViewportPayload,
    XRecordPayload,
    OpaquePayload,
]


@dataclass(frozen=True)
class SourceRecord:
    """Uniform identity and provenance envelope for one parser object."""

    source_record_id: str
    artifact_revision_id: str
    engine: str
    source_ordinal: int
    source_index: int
    record_kind: str
    handle: str
    content_hash: str
    semantic_content_hash: str
    geometry_hash: Optional[str]
    source_type: str
    dxf_type: str
    class_name: str
    coordinate_frame_id: str
    owner: Optional[SourceReference]
    layer: Optional[SourceReference]
    block: Optional[SourceReference]
    payload: Payload
    xdata: List[XDataPayload]
    capabilities: List[str]
    engine_payload: Mapping[str, Any]
    raw_ref: RawReference

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "source_record_id": self.source_record_id,
            "artifact_revision_id": self.artifact_revision_id,
            "engine": self.engine,
            "source_ordinal": self.source_ordinal,
            "source_index": self.source_index,
            "record_kind": self.record_kind,
            "handle": self.handle,
            "content_hash": self.content_hash,
            "semantic_content_hash": self.semantic_content_hash,
            "geometry_hash": self.geometry_hash,
            "source_type": self.source_type,
            "dxf_type": self.dxf_type,
            "class": self.class_name,
            "coordinate_frame_id": self.coordinate_frame_id,
            "owner": self.owner.to_dict() if self.owner else None,
            "layer": self.layer.to_dict() if self.layer else None,
            "block": self.block.to_dict() if self.block else None,
            "payload": self.payload.to_dict(),
            "xdata": [group.to_dict() for group in self.xdata],
            "capabilities": self.capabilities,
            "engine_payload": dict(self.engine_payload),
            "raw_ref": self.raw_ref.to_dict(),
        }


@dataclass(frozen=True)
class SourceRelation:
    """One directed reference edge between source objects."""

    source_relation_id: str
    artifact_revision_id: str
    relation_type: str
    source_record_id: str
    source_handle: str
    target_record_id: Optional[str]
    target_handle: str
    target_name: Optional[str]
    raw_ref: RawReference

    def to_dict(self) -> Dict[str, Any]:
        return _without_none(
            {
                "schema_version": SCHEMA_VERSION,
                "source_relation_id": self.source_relation_id,
                "artifact_revision_id": self.artifact_revision_id,
                "relation_type": self.relation_type,
                "source_record_id": self.source_record_id,
                "source_handle": self.source_handle,
                "target_record_id": self.target_record_id,
                "target_handle": self.target_handle,
                "target_name": self.target_name,
                "raw_ref": self.raw_ref.to_dict(),
            }
        )
