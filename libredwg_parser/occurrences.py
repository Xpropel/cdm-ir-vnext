"""Materialize LibreDWG block definitions as root-space world occurrences.

The raw LibreDWG JSON remains the source of truth.  This module adds only a
derived instance layer: block members are recursively expanded, transforms are
made explicit, and every record keeps a raw JSON back-reference.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import SCHEMA_VERSION
from .normalize import normalize_handle


Matrix = tuple[tuple[float, float, float, float], ...]
Point = tuple[float, float, float]

SUPPORTED_GEOMETRY = {
    "ARC",
    "CIRCLE",
    "ELLIPSE",
    "HATCH",
    "LINE",
    "LWPOLYLINE",
    "POINT",
    "SOLID",
    "SPLINE",
    "TEXT",
    "MTEXT",
    "ATTDEF",
    "ATTRIB",
    "VIEWPORT",
}
TEXT_TYPES = {"TEXT", "MTEXT", "ATTDEF", "ATTRIB"}


class OccurrenceError(ValueError):
    """The supplied LibreDWG document cannot be indexed safely."""


@dataclass
class OccurrencePackage:
    """Definitions, transformed instances, root spaces, and diagnostics."""

    definitions: list[dict[str, Any]]
    occurrences: list[dict[str, Any]]
    diagnostics: list[dict[str, Any]]
    root_spaces: list[dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "engine": "libredwg",
            "record_kind": "occurrence_package",
            "definitions": self.definitions,
            "occurrences": self.occurrences,
            "diagnostics": self.diagnostics,
            "root_spaces": self.root_spaces,
        }


def _identity() -> Matrix:
    return (
        (1.0, 0.0, 0.0, 0.0),
        (0.0, 1.0, 0.0, 0.0),
        (0.0, 0.0, 1.0, 0.0),
        (0.0, 0.0, 0.0, 1.0),
    )


def _matrix_list(value: Matrix) -> list[list[float]]:
    return [list(row) for row in value]


def _multiply(left: Matrix, right: Matrix) -> Matrix:
    return tuple(
        tuple(sum(left[row][item] * right[item][column] for item in range(4)) for column in range(4))
        for row in range(4)
    )


def _translation(x: float, y: float, z: float) -> Matrix:
    return (
        (1.0, 0.0, 0.0, x),
        (0.0, 1.0, 0.0, y),
        (0.0, 0.0, 1.0, z),
        (0.0, 0.0, 0.0, 1.0),
    )


def _scale(x: float, y: float, z: float) -> Matrix:
    return (
        (x, 0.0, 0.0, 0.0),
        (0.0, y, 0.0, 0.0),
        (0.0, 0.0, z, 0.0),
        (0.0, 0.0, 0.0, 1.0),
    )


def _rotation_z(angle: float) -> Matrix:
    cosine, sine = math.cos(angle), math.sin(angle)
    return (
        (cosine, -sine, 0.0, 0.0),
        (sine, cosine, 0.0, 0.0),
        (0.0, 0.0, 1.0, 0.0),
        (0.0, 0.0, 0.0, 1.0),
    )


def _transform(point: Point, matrix: Matrix) -> Point:
    x, y, z = point
    return (
        matrix[0][0] * x + matrix[0][1] * y + matrix[0][2] * z + matrix[0][3],
        matrix[1][0] * x + matrix[1][1] * y + matrix[1][2] * z + matrix[1][3],
        matrix[2][0] * x + matrix[2][1] * y + matrix[2][2] * z + matrix[2][3],
    )


def _transform_vector(vector: Point, matrix: Matrix) -> Point:
    x, y, z = vector
    return (
        matrix[0][0] * x + matrix[0][1] * y + matrix[0][2] * z,
        matrix[1][0] * x + matrix[1][1] * y + matrix[1][2] * z,
        matrix[2][0] * x + matrix[2][1] * y + matrix[2][2] * z,
    )


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _point(value: Any, *, default_z: float = 0.0) -> Point | None:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    x, y = _finite(value[0]), _finite(value[1])
    z = _finite(value[2]) if len(value) >= 3 else float(default_z)
    if x is None or y is None or z is None:
        return None
    return (x, y, z)


def _vector_length(value: Point) -> float:
    return math.sqrt(sum(component * component for component in value))


def _cross(left: Point, right: Point) -> Point:
    return (
        left[1] * right[2] - left[2] * right[1],
        left[2] * right[0] - left[0] * right[2],
        left[0] * right[1] - left[1] * right[0],
    )


def _normalize(value: Point) -> Point | None:
    length = _vector_length(value)
    if not math.isfinite(length) or length <= 1e-15:
        return None
    return tuple(component / length for component in value)  # type: ignore[return-value]


def _ocs_basis(extrusion: Any) -> Matrix | None:
    normal = _point(extrusion if extrusion is not None else [0.0, 0.0, 1.0])
    if normal is None:
        return None
    normal = _normalize(normal)
    if normal is None:
        return None
    if abs(normal[0]) < 1.0 / 64.0 and abs(normal[1]) < 1.0 / 64.0:
        axis_x = _normalize(_cross((0.0, 1.0, 0.0), normal))
    else:
        axis_x = _normalize(_cross((0.0, 0.0, 1.0), normal))
    if axis_x is None:
        return None
    axis_y = _normalize(_cross(normal, axis_x))
    if axis_y is None:
        return None
    return (
        (axis_x[0], axis_y[0], normal[0], 0.0),
        (axis_x[1], axis_y[1], normal[1], 0.0),
        (axis_x[2], axis_y[2], normal[2], 0.0),
        (0.0, 0.0, 0.0, 1.0),
    )


def _bounds(points: Sequence[Point]) -> dict[str, list[float]] | None:
    if not points:
        return None
    if any(not all(math.isfinite(component) for component in point) for point in points):
        return None
    return {
        "min": [min(point[index] for point in points) for index in range(3)],
        "max": [max(point[index] for point in points) for index in range(3)],
    }


def _union_bounds(values: Sequence[dict[str, list[float]] | None]) -> dict[str, list[float]] | None:
    valid = [value for value in values if value is not None]
    if not valid:
        return None
    return {
        "min": [min(value["min"][index] for value in valid) for index in range(3)],
        "max": [max(value["max"][index] for value in valid) for index in range(3)],
    }


def _parametric_curve(
    center: Point,
    axis_u: Point,
    axis_v: Point,
    start: float,
    sweep: float,
) -> tuple[list[Point], dict[str, Any]]:
    """Return exact affine extrema candidates for a circular/elliptic arc."""

    angles = [start, start + sweep]
    full_curve = abs(sweep) >= math.tau - 1e-12
    for coordinate in range(3):
        candidate = math.atan2(axis_v[coordinate], axis_u[coordinate])
        for angle in (candidate, candidate + math.pi):
            if full_curve or _angle_on_sweep(angle, start, sweep):
                angles.append(angle)
    points = [
        (
            center[0] + axis_u[0] * math.cos(angle) + axis_v[0] * math.sin(angle),
            center[1] + axis_u[1] * math.cos(angle) + axis_v[1] * math.sin(angle),
            center[2] + axis_u[2] * math.cos(angle) + axis_v[2] * math.sin(angle),
        )
        for angle in angles
    ]
    return points, {
        "center": list(center),
        "axis_u": list(axis_u),
        "axis_v": list(axis_v),
        "start_angle": start,
        "sweep": sweep,
    }


def _named_points(value: Any, key: str = "") -> list[Point]:
    point_keys = {
        "center",
        "def_pt",
        "end",
        "first_endpoint",
        "ins_pt",
        "position",
        "point",
        "second_endpoint",
        "start",
        "text_midpt",
        "xline1_pt",
        "xline1end_pt",
        "xline1start_pt",
        "xline2_pt",
        "xline2end_pt",
        "xline2start_pt",
    }
    point_list_keys = {
        "clip_verts",
        "control_points",
        "ctrl_pts",
        "fit_pts",
        "points",
        "seeds",
        "vertices",
    }
    if key in point_keys:
        point = _point(value)
        return [point] if point is not None else []
    if key in point_list_keys and isinstance(value, list):
        return [point for item in value if (point := _point(item)) is not None]
    if isinstance(value, Mapping):
        result: list[Point] = []
        for child_key, child in value.items():
            result.extend(_named_points(child, str(child_key)))
        return result
    if isinstance(value, list):
        result = []
        for child in value:
            if isinstance(child, Mapping):
                result.extend(_named_points(child))
        return result
    return []


def _declared_type(record: Mapping[str, Any]) -> str:
    return str(record.get("entity") or record.get("object") or "UNKNOWN").upper()


def _load_source(source: Path | Mapping[str, Any]) -> tuple[dict[str, Any], str]:
    if isinstance(source, Path):
        path = source / "raw" / "libredwg.json" if source.is_dir() else source
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise OccurrenceError(f"cannot read LibreDWG JSON: {path}: {error}") from error
        raw_file = str(path)
    elif isinstance(source, Mapping):
        value = dict(source)
        raw_file = ""
    else:
        raise OccurrenceError("source must be a LibreDWG JSON path, export directory, or mapping")
    objects = value.get("OBJECTS")
    if not isinstance(objects, list) or any(not isinstance(item, dict) for item in objects):
        raise OccurrenceError("LibreDWG JSON OBJECTS must be an array of objects")
    return value, raw_file


class _Materializer:
    def __init__(self, document: Mapping[str, Any], raw_file: str) -> None:
        self.objects: list[dict[str, Any]] = list(document["OBJECTS"])
        self.raw_file = raw_file
        self.by_handle: dict[str, dict[str, Any]] = {}
        self.ordinals: dict[int, int] = {}
        self.layers: dict[str, str] = {}
        self.blocks: dict[str, dict[str, Any]] = {}
        self.block_names: dict[str, str] = {}
        self.layouts_by_block: dict[str, list[dict[str, Any]]] = {}
        self.attributes_by_insert: dict[str, list[str]] = {}
        self.attribute_handles: set[str] = set()
        self.definitions: list[dict[str, Any]] = []
        self.occurrences: list[dict[str, Any]] = []
        self.diagnostics: list[dict[str, Any]] = []
        self.root_spaces: list[dict[str, Any]] = []
        self.members_by_owner: dict[str, list[str]] = {}
        self.unowned_entity_handles: list[str] = []
        self._index()

    def raw_ref(self, record: Mapping[str, Any]) -> dict[str, Any]:
        ordinal = self.ordinals.get(id(record))
        return {
            "file": self.raw_file,
            "object_ordinal": ordinal,
            "object_index": record.get("index"),
        }

    def diagnose(
        self,
        code: str,
        message: str,
        *,
        record: Mapping[str, Any] | None = None,
        occurrence_path: str = "",
        referenced_handle: str = "",
    ) -> None:
        self.diagnostics.append(
            {
                "schema_version": SCHEMA_VERSION,
                "engine": "libredwg",
                "record_kind": "occurrence_diagnostic",
                "severity": "error",
                "code": code,
                "message": message,
                "occurrence_path": occurrence_path,
                "referenced_handle": referenced_handle,
                "raw_ref": self.raw_ref(record) if record is not None else None,
            }
        )

    def _index(self) -> None:
        for ordinal, record in enumerate(self.objects):
            self.ordinals[id(record)] = ordinal
            handle = normalize_handle(record.get("handle"))
            if handle:
                if handle in self.by_handle:
                    self.diagnose(
                        "duplicate_handle",
                        f"handle {handle} appears more than once; the first record remains authoritative",
                        record=record,
                        referenced_handle=handle,
                    )
                else:
                    self.by_handle[handle] = record
            if _declared_type(record) == "LAYER" and handle and isinstance(record.get("name"), str):
                self.layers[handle] = str(record["name"])
            if _declared_type(record) == "BLOCK_HEADER" and handle:
                self.blocks[handle] = record
                self.block_names[handle] = str(record.get("name") or "")
            if _declared_type(record) == "ATTRIB" and handle:
                self.attribute_handles.add(handle)
            if record.get("entity") and handle:
                owner = normalize_handle(record.get("ownerhandle") or record.get("owner"))
                if owner:
                    self.members_by_owner.setdefault(owner, []).append(handle)
                else:
                    self.unowned_entity_handles.append(handle)

        for record in self.objects:
            if _declared_type(record) == "LAYOUT":
                block_handle = normalize_handle(record.get("block_header"))
                if block_handle:
                    self.layouts_by_block.setdefault(block_handle, []).append(record)
            if _declared_type(record) != "INSERT":
                continue
            insert_handle = normalize_handle(record.get("handle"))
            if not insert_handle:
                continue
            attached: list[str] = []
            raw_attributes = record.get("attribs")
            if isinstance(raw_attributes, list):
                for reference in raw_attributes:
                    attribute_handle = normalize_handle(reference)
                    if attribute_handle and attribute_handle not in attached:
                        attached.append(attribute_handle)
            self.attributes_by_insert[insert_handle] = attached

        for attribute_handle in sorted(self.attribute_handles):
            attribute = self.by_handle.get(attribute_handle)
            if attribute is None:
                continue
            owner = normalize_handle(attribute.get("ownerhandle") or attribute.get("owner"))
            if owner and _declared_type(self.by_handle.get(owner, {})) == "INSERT":
                attached = self.attributes_by_insert.setdefault(owner, [])
                if attribute_handle not in attached:
                    attached.append(attribute_handle)

    def _definition_details(self, record: Mapping[str, Any]) -> tuple[str, str, dict[str, Any]]:
        dxf = _declared_type(record)
        if dxf == "LINE":
            return "line", "libredwg_geometry", {
                "start": record.get("start"),
                "end": record.get("end"),
                "extrusion": record.get("extrusion"),
            }
        if dxf == "LWPOLYLINE":
            points = record.get("points") if isinstance(record.get("points"), list) else []
            bulges = record.get("bulges") if isinstance(record.get("bulges"), list) else []
            start_widths = record.get("start_widths") if isinstance(record.get("start_widths"), list) else []
            end_widths = record.get("end_widths") if isinstance(record.get("end_widths"), list) else []
            elevation = _finite(record.get("elevation")) or 0.0
            basis = _ocs_basis(record.get("extrusion"))
            vertices: list[dict[str, Any]] = []
            valid_points = True
            for index, value in enumerate(points):
                point_ocs = _point(value, default_z=elevation)
                if point_ocs is None or basis is None:
                    valid_points = False
                    point_wcs = None
                else:
                    point_ocs = (point_ocs[0], point_ocs[1], elevation)
                    point_wcs = list(_transform(point_ocs, basis))
                vertices.append(
                    {
                        "index": index,
                        "point_ocs": list(point_ocs) if point_ocs is not None else value,
                        "point_wcs": point_wcs,
                        "bulge": bulges[index] if index < len(bulges) else 0.0,
                        "start_width": start_widths[index] if index < len(start_widths) else None,
                        "end_width": end_widths[index] if index < len(end_widths) else None,
                    }
                )
            flag = record.get("flag")
            closed = isinstance(flag, int) and bool(flag & 512)
            has_bulges = any(abs(_finite(value) or 0.0) > 1e-15 for value in bulges)
            coverage = "libredwg_geometry" if valid_points else "invalid_geometry"
            return "lwpolyline", coverage, {
                "closed": closed,
                "vertex_count": len(vertices),
                "only_lines": not has_bulges,
                "has_bulges": has_bulges,
                "vertices": vertices,
                "elevation": elevation,
                "extrusion": record.get("extrusion"),
            }
        if dxf == "POINT":
            return "point", "libredwg_geometry", {
                "position": [record.get("x"), record.get("y"), record.get("z")],
                "thickness": record.get("thickness"),
                "extrusion": record.get("extrusion"),
            }
        if dxf in {"ARC", "CIRCLE"}:
            details = {
                "center": record.get("center"),
                "radius": record.get("radius"),
                "extrusion": record.get("extrusion"),
                "thickness": record.get("thickness"),
            }
            if dxf == "ARC":
                details["start_angle"] = record.get("start_angle")
                details["end_angle"] = record.get("end_angle")
            return dxf.lower(), "libredwg_geometry", details
        if dxf == "ELLIPSE":
            return "ellipse", "libredwg_geometry", {
                "center": record.get("center"),
                "major_axis": record.get("sm_axis") or record.get("major_axis"),
                "axis_ratio": record.get("axis_ratio"),
                "start_angle": record.get("start_angle"),
                "end_angle": record.get("end_angle"),
                "extrusion": record.get("extrusion"),
            }
        if dxf == "SPLINE":
            return "spline", "libredwg_control_geometry", {
                "degree": record.get("degree"),
                "fit_points": record.get("fit_pts"),
                "control_points": record.get("ctrl_pts")
                or record.get("control_points"),
                "knots": record.get("knots"),
                "weights": record.get("weights"),
            }
        if dxf in {"SOLID", "TRACE", "3DFACE"}:
            return dxf.lower(), "libredwg_geometry", {
                "corners": [record.get(f"corner{index}") for index in range(1, 5)],
                "elevation": record.get("elevation"),
                "extrusion": record.get("extrusion"),
            }
        if dxf == "HATCH":
            return "hatch", "libredwg_boundary_geometry", {
                "paths": record.get("paths"),
                "elevation": record.get("elevation"),
                "extrusion": record.get("extrusion"),
                "pattern_name": record.get("name"),
            }
        if dxf.startswith("DIMENSION"):
            return "dimension_constraint", "libredwg_constraint_points", {
                key: record.get(key)
                for key in (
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
                )
                if key in record
            }
        if dxf == "VIEWPORT":
            return "viewport", "libredwg_viewport_rectangle", {
                "center": record.get("center"),
                "width": record.get("width"),
                "height": record.get("height"),
                "view_target": record.get("view_target"),
                "view_direction": record.get("VIEWDIR"),
            }
        if dxf in {"TEXT", "ATTRIB"}:
            text = record.get("text_value")
            return dxf.lower(), "libredwg_text_metrics_estimated", {
                "text": text if isinstance(text, str) else "",
                "tag": record.get("tag"),
                "position": record.get("ins_pt"),
                "alignment_point": record.get("alignment_pt"),
                "height": record.get("height"),
                "rotation": record.get("rotation", 0.0),
                "width_factor": record.get("width_factor", 1.0),
                "extrusion": record.get("extrusion"),
                "invisible": bool(record.get("invisible")),
            }
        if dxf == "ATTDEF":
            text = record.get("default_value")
            if not isinstance(text, str):
                text = record.get("text_value")
            return "attdef", "libredwg_text_metrics_estimated", {
                "text": text if isinstance(text, str) else "",
                "tag": record.get("tag"),
                "prompt": record.get("prompt"),
                "position": record.get("ins_pt"),
                "alignment_point": record.get("alignment_pt"),
                "height": record.get("height"),
                "rotation": record.get("rotation", 0.0),
                "width_factor": record.get("width_factor", 1.0),
                "extrusion": record.get("extrusion"),
                "invisible": bool(record.get("invisible")),
            }
        if dxf == "MTEXT":
            text = record.get("text")
            return "mtext", "libredwg_text_box", {
                "contents": text if isinstance(text, str) else "",
                "plain_text": text if isinstance(text, str) else "",
                "position": record.get("ins_pt"),
                "text_height": record.get("text_height"),
                "extents_width": record.get("extents_width"),
                "extents_height": record.get("extents_height"),
                "rect_width": record.get("rect_width"),
                "attachment": record.get("attachment"),
                "x_axis_direction": record.get("x_axis_dir"),
                "extrusion": record.get("extrusion"),
                "invisible": bool(record.get("invisible")),
            }
        if dxf == "INSERT":
            return "block_reference", "libredwg_transform", {
                "insertion_point": record.get("ins_pt"),
                "scale": record.get("scale"),
                "rotation": record.get("rotation"),
                "normal": record.get("extrusion"),
                "referenced_block_handle": normalize_handle(record.get("block_header")),
            }
        return dxf.lower(), "identity_only", {}

    def build_definitions(self) -> None:
        for record in self.objects:
            if "entity" not in record:
                continue
            handle = normalize_handle(record.get("handle"))
            dxf = _declared_type(record)
            details_kind, details_coverage, details = self._definition_details(record)
            owner_handle = normalize_handle(record.get("ownerhandle") or record.get("owner"))
            layer_handle = normalize_handle(record.get("layer"))
            definition = {
                "schema_version": SCHEMA_VERSION,
                "engine": "libredwg",
                "record_kind": "entity_definition",
                "handle": handle,
                "entity_handle": handle,
                "class": str(record.get("_subclass") or dxf),
                "dxf": dxf,
                "owner_handle": owner_handle,
                "block_handle": owner_handle if owner_handle in self.blocks else "",
                "block_name": self.block_names.get(owner_handle, ""),
                "layer_handle": layer_handle,
                "layer": self.layers.get(layer_handle, ""),
                "is_erased": None,
                "is_effectively_erased": None,
                "state_coverage": "persistent_record_only",
                "is_visible": not bool(record.get("invisible")),
                "visibility_status": "persistent_invisible_flag_only",
                "details_kind": details_kind,
                "details_coverage": details_coverage,
                "details": details,
                "raw_ref": self.raw_ref(record),
            }
            self.definitions.append(definition)

    def _roots(self) -> list[tuple[str, dict[str, Any]]]:
        root_handles = set(self.layouts_by_block)
        for handle, block in self.blocks.items():
            name = str(block.get("name") or "").casefold()
            if name.startswith("*model_space") or name.startswith("*paper_space"):
                root_handles.add(handle)
        roots = [(handle, self.blocks[handle]) for handle in root_handles if handle in self.blocks]
        roots.sort(key=lambda item: self.ordinals[id(item[1])])
        return roots

    def _member_handles(self, block: Mapping[str, Any]) -> list[str]:
        """R2004+ dumps ``entities``; R13–R2000 often only has owner / first–next."""

        explicit: list[str] = []
        members = block.get("entities")
        if isinstance(members, list):
            for reference in members:
                handle = normalize_handle(reference)
                if handle:
                    explicit.append(handle)
        if explicit:
            return explicit
        handle = normalize_handle(block.get("handle"))
        recovered = list(
            dict.fromkeys(
                [
                    *self._linked_members(block),
                    *self.members_by_owner.get(handle, ()),
                ]
            )
        )
        name = str(block.get("name") or "").casefold()
        if name.startswith("*model_space"):
            recovered = list(dict.fromkeys([*recovered, *self.unowned_entity_handles]))
        return recovered

    def _linked_members(self, block: Mapping[str, Any]) -> list[str]:
        handles: list[str] = []
        seen: set[str] = set()

        def walk(start: Any, field: str) -> None:
            current = normalize_handle(start)
            while current and current not in seen:
                seen.add(current)
                handles.append(current)
                record = self.by_handle.get(current)
                if record is None:
                    break
                current = normalize_handle(record.get(field))

        walk(block.get("first_entity"), "next_entity")
        walk(block.get("last_entity"), "prev_entity")
        return handles

    def _insert_transform(self, record: Mapping[str, Any]) -> Matrix | None:
        insertion = _point(record.get("ins_pt"))
        scale = _point(record.get("scale") if record.get("scale") is not None else [1.0, 1.0, 1.0])
        rotation = _finite(record.get("rotation", 0.0))
        referenced_handle = normalize_handle(record.get("block_header"))
        block = self.blocks.get(referenced_handle)
        base = _point(block.get("base_pt", [0.0, 0.0, 0.0])) if block is not None else (0.0, 0.0, 0.0)
        basis = _ocs_basis(record.get("extrusion"))
        if insertion is None or scale is None or rotation is None or base is None or basis is None:
            return None
        result = basis
        for component in (
            _translation(*insertion),
            _rotation_z(rotation),
            _scale(*scale),
            _translation(-base[0], -base[1], -base[2]),
        ):
            result = _multiply(result, component)
        return result

    def _polyline_world_points(self, record: Mapping[str, Any], world: Matrix) -> tuple[list[Point], list[dict[str, Any]]] | None:
        points = record.get("points")
        if not isinstance(points, list) or len(points) < 1:
            return None
        elevation = _finite(record.get("elevation")) or 0.0
        entity_basis = _ocs_basis(record.get("extrusion"))
        if entity_basis is None:
            return None
        combined = _multiply(world, entity_basis)
        raw_bulges = record.get("bulges") if isinstance(record.get("bulges"), list) else []
        local_ocs: list[Point] = []
        transformed: list[Point] = []
        for value in points:
            point = _point(value, default_z=elevation)
            if point is None:
                return None
            point = (point[0], point[1], elevation)
            local_ocs.append(point)
            transformed.append(_transform(point, combined))
        candidates = list(transformed)
        arcs: list[dict[str, Any]] = []
        flag = record.get("flag")
        closed = isinstance(flag, int) and bool(flag & 512)
        segment_count = len(local_ocs) if closed and len(local_ocs) > 1 else len(local_ocs) - 1
        for index in range(max(segment_count, 0)):
            bulge = _finite(raw_bulges[index]) if index < len(raw_bulges) else 0.0
            if bulge is None:
                return None
            if abs(bulge) <= 1e-15:
                continue
            start = local_ocs[index]
            end = local_ocs[(index + 1) % len(local_ocs)]
            dx, dy = end[0] - start[0], end[1] - start[1]
            chord = math.hypot(dx, dy)
            if chord <= 1e-15:
                continue
            midpoint = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
            offset = chord * (1.0 - bulge * bulge) / (4.0 * bulge)
            center = (midpoint[0] - dy / chord * offset, midpoint[1] + dx / chord * offset)
            radius = chord * (1.0 + bulge * bulge) / (4.0 * abs(bulge))
            start_angle = math.atan2(start[1] - center[1], start[0] - center[0])
            sweep = 4.0 * math.atan(bulge)
            angles = [start_angle, start_angle + sweep]
            for coordinate in range(3):
                angle = math.atan2(combined[coordinate][1], combined[coordinate][0])
                for candidate in (angle, angle + math.pi):
                    if _angle_on_sweep(candidate, start_angle, sweep):
                        angles.append(candidate)
            arc_points = [
                _transform(
                    (center[0] + radius * math.cos(angle), center[1] + radius * math.sin(angle), elevation),
                    combined,
                )
                for angle in angles
            ]
            candidates.extend(arc_points)
            arcs.append(
                {
                    "segment_index": index,
                    "bulge": bulge,
                    "center_ocs": [center[0], center[1], elevation],
                    "radius": radius,
                    "start_angle": start_angle,
                    "sweep": sweep,
                }
            )
        return candidates, arcs

    def _text_box(self, record: Mapping[str, Any], world: Matrix, dxf: str) -> tuple[list[Point], str] | None:
        insertion = _point(record.get("ins_pt"))
        basis = _ocs_basis(record.get("extrusion"))
        if insertion is None or basis is None:
            return None
        if dxf == "MTEXT":
            text = record.get("text") if isinstance(record.get("text"), str) else ""
            height = _finite(record.get("extents_height"))
            if height is None or height <= 0.0:
                height = _finite(record.get("text_height"))
            width = _finite(record.get("extents_width"))
            if width is None or width <= 0.0:
                width = _finite(record.get("rect_width"))
            if height is None or height <= 0.0:
                return None
            if width is None or width <= 0.0:
                width = max(height * 0.6 * max(len(text), 1), height)
            x_axis = _point(record.get("x_axis_dir"))
            if x_axis is not None:
                angle = math.atan2(x_axis[1], x_axis[0])
            else:
                angle = 0.0
            precision = "declared_text_box" if _finite(record.get("extents_width")) and _finite(record.get("extents_height")) else "estimated_text_box"
        else:
            text_value = record.get("text_value")
            if dxf == "ATTDEF" and not isinstance(text_value, str):
                text_value = record.get("default_value")
            text = text_value if isinstance(text_value, str) else ""
            height = _finite(record.get("height"))
            angle = _finite(record.get("rotation", 0.0))
            width_factor = _finite(record.get("width_factor", 1.0))
            if height is None or height <= 0.0 or angle is None or width_factor is None:
                return None
            width = max(height * 0.6 * max(len(text), 1) * abs(width_factor), height * 0.2)
            precision = "estimated_text_box"
        local = _multiply(basis, _multiply(_translation(*insertion), _rotation_z(angle)))
        combined = _multiply(world, local)
        corners = [
            _transform((0.0, 0.0, 0.0), combined),
            _transform((width, 0.0, 0.0), combined),
            _transform((width, height, 0.0), combined),
            _transform((0.0, height, 0.0), combined),
        ]
        return corners, precision

    def _geometry(self, record: Mapping[str, Any], world: Matrix) -> tuple[dict[str, Any] | None, dict[str, list[float]] | None, str, str]:
        dxf = _declared_type(record)
        if dxf == "LINE":
            start, end = _point(record.get("start")), _point(record.get("end"))
            if start is None or end is None:
                return None, None, "invalid", "invalid_geometry"
            points = [_transform(start, world), _transform(end, world)]
            return {"kind": "line", "start": list(points[0]), "end": list(points[1])}, _bounds(points), "exact", "ok"
        if dxf == "LWPOLYLINE":
            result = self._polyline_world_points(record, world)
            if result is None:
                return None, None, "invalid", "invalid_geometry"
            points, arcs = result
            vertex_points = record.get("points") if isinstance(record.get("points"), list) else []
            elevation = _finite(record.get("elevation")) or 0.0
            basis = _ocs_basis(record.get("extrusion"))
            combined = _multiply(world, basis) if basis is not None else world
            vertices = []
            for value in vertex_points:
                point = _point(value, default_z=elevation)
                if point is None:
                    continue
                vertices.append(list(_transform((point[0], point[1], elevation), combined)))
            return {"kind": "lwpolyline", "vertices": vertices, "arcs": arcs}, _bounds(points), "exact_affine_arc", "ok"
        if dxf == "POINT":
            position = _point(
                [record.get("x"), record.get("y"), record.get("z", 0.0)]
            )
            if position is None:
                return None, None, "invalid", "invalid_geometry"
            transformed = _transform(position, world)
            return (
                {"kind": "point", "position": list(transformed)},
                _bounds([transformed]),
                "exact",
                "ok",
            )
        if dxf in {"ARC", "CIRCLE"}:
            center = _point(record.get("center"))
            radius = _finite(record.get("radius"))
            basis = _ocs_basis(record.get("extrusion"))
            if center is None or radius is None or radius < 0.0 or basis is None:
                return None, None, "invalid", "invalid_geometry"
            combined = _multiply(world, basis)
            center_world = _transform(center, combined)
            axis_u = _transform_vector((radius, 0.0, 0.0), combined)
            axis_v = _transform_vector((0.0, radius, 0.0), combined)
            if dxf == "CIRCLE":
                start, sweep = 0.0, math.tau
            else:
                start = _finite(record.get("start_angle"))
                end = _finite(record.get("end_angle"))
                if start is None or end is None:
                    return None, None, "invalid", "invalid_geometry"
                sweep = (end - start) % math.tau
            points, curve = _parametric_curve(
                center_world, axis_u, axis_v, start, sweep
            )
            curve["kind"] = "affine_circle" if dxf == "CIRCLE" else "affine_arc"
            return curve, _bounds(points), "exact_affine_curve", "ok"
        if dxf == "ELLIPSE":
            center = _point(record.get("center"))
            major = _point(record.get("sm_axis") or record.get("major_axis"))
            ratio = _finite(record.get("axis_ratio"))
            normal = _normalize(
                _point(record.get("extrusion") or [0.0, 0.0, 1.0])
                or (0.0, 0.0, 1.0)
            )
            if center is None or major is None or ratio is None or normal is None:
                return None, None, "invalid", "invalid_geometry"
            major_length = _vector_length(major)
            minor_direction = _normalize(_cross(normal, major))
            if major_length <= 1e-15 or minor_direction is None:
                return None, None, "invalid", "invalid_geometry"
            minor = tuple(
                component * major_length * ratio for component in minor_direction
            )
            center_world = _transform(center, world)
            axis_u = _transform_vector(major, world)
            axis_v = _transform_vector(minor, world)
            start = _finite(record.get("start_angle"))
            end = _finite(record.get("end_angle"))
            start = 0.0 if start is None else start
            sweep = math.tau if end is None else (end - start) % math.tau
            points, curve = _parametric_curve(
                center_world, axis_u, axis_v, start, sweep
            )
            curve["kind"] = "affine_ellipse"
            return curve, _bounds(points), "exact_affine_curve", "ok"
        if dxf in {"SOLID", "TRACE", "3DFACE"}:
            raw_points = [
                _point(record.get(f"corner{index}")) for index in range(1, 5)
            ]
            points = [point for point in raw_points if point is not None]
            if len(points) < 3:
                return None, None, "invalid", "invalid_geometry"
            basis = _ocs_basis(record.get("extrusion"))
            combined = _multiply(world, basis) if basis is not None else world
            transformed = [_transform(point, combined) for point in points]
            return (
                {"kind": dxf.casefold(), "corners": [list(item) for item in transformed]},
                _bounds(transformed),
                "exact_vertices",
                "ok",
            )
        if dxf == "SPLINE":
            raw_points = record.get("ctrl_pts") or record.get("control_points")
            precision = "control_hull"
            if not isinstance(raw_points, list) or not raw_points:
                raw_points = record.get("fit_pts")
                precision = "fit_points_extent"
            if not isinstance(raw_points, list):
                return None, None, "invalid", "invalid_geometry"
            points = [point for value in raw_points if (point := _point(value)) is not None]
            if not points:
                return None, None, "invalid", "invalid_geometry"
            transformed = [_transform(point, world) for point in points]
            return (
                {
                    "kind": "spline_control_extent",
                    "degree": record.get("degree"),
                    "points": [list(item) for item in transformed],
                },
                _bounds(transformed),
                precision,
                "ok",
            )
        if dxf == "HATCH":
            points = _named_points(record.get("paths"))
            if not points:
                return None, None, "invalid", "invalid_geometry"
            elevation = _finite(record.get("elevation")) or 0.0
            basis = _ocs_basis(record.get("extrusion"))
            if basis is None:
                return None, None, "invalid", "invalid_geometry"
            combined = _multiply(world, basis)
            transformed = [
                _transform((point[0], point[1], elevation), combined)
                for point in points
            ]
            return (
                {
                    "kind": "hatch_boundary_extent",
                    "boundary_point_count": len(transformed),
                },
                _bounds(transformed),
                "boundary_vertices_extent",
                "ok",
            )
        if dxf.startswith("DIMENSION"):
            points = _named_points(record)
            if not points:
                return None, None, "invalid", "invalid_geometry"
            transformed = [_transform(point, world) for point in points]
            return (
                {
                    "kind": "dimension_constraint",
                    "definition_points": [list(item) for item in transformed],
                    "measurement": record.get("act_measurement"),
                    "user_text": record.get("user_text"),
                },
                _bounds(transformed),
                "constraint_points_extent",
                "ok",
            )
        if dxf == "VIEWPORT":
            center = _point(record.get("center"))
            width = _finite(record.get("width"))
            height = _finite(record.get("height"))
            if center is None or width is None or height is None:
                return None, None, "invalid", "invalid_geometry"
            corners = [
                (center[0] + dx * width / 2.0, center[1] + dy * height / 2.0, center[2])
                for dx, dy in ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0))
            ]
            transformed = [_transform(point, world) for point in corners]
            return (
                {"kind": "viewport_rectangle", "corners": [list(item) for item in transformed]},
                _bounds(transformed),
                "exact_rectangle",
                "ok",
            )
        if dxf in TEXT_TYPES:
            result = self._text_box(record, world, dxf)
            if result is None:
                return None, None, "invalid", "invalid_geometry"
            corners, precision = result
            text = record.get("text") if dxf == "MTEXT" else record.get("text_value")
            if dxf == "ATTDEF" and not isinstance(text, str):
                text = record.get("default_value")
            return {"kind": "text_box", "text": text if isinstance(text, str) else "", "corners": [list(point) for point in corners]}, _bounds(corners), precision, "ok"
        return None, None, "unsupported", "not_materialized"

    def _occurrence_base(
        self,
        record: Mapping[str, Any],
        *,
        path: str,
        parent_reference_path: str,
        depth: int,
        root_handle: str,
        root_name: str,
        block_handle: str,
        world: Matrix,
    ) -> dict[str, Any]:
        handle = normalize_handle(record.get("handle"))
        dxf = _declared_type(record)
        layer_handle = normalize_handle(record.get("layer"))
        geometry, extents, precision, geometry_status = self._geometry(record, world)
        if geometry_status == "invalid_geometry":
            self.diagnose(
                "non_finite_or_invalid_geometry",
                f"{dxf} {handle or '<missing>'} has invalid or non-finite geometry",
                record=record,
                occurrence_path=path,
            )
        return {
            "schema_version": SCHEMA_VERSION,
            "engine": "libredwg",
            "record_kind": "entity_occurrence",
            "occurrence_path": path,
            "parent_reference_path": parent_reference_path,
            "depth": depth,
            "root_space_handle": root_handle,
            "root_space_name": root_name,
            "definition_block_handle": block_handle,
            "definition_block_name": self.block_names.get(block_handle, ""),
            "entity_handle": handle,
            "class": str(record.get("_subclass") or dxf),
            "dxf": dxf,
            "layer_handle": layer_handle,
            "layer": self.layers.get(layer_handle, ""),
            "effective_style": {"layer": self.layers.get(layer_handle, "")},
            "is_erased": None,
            "is_effectively_erased": None,
            "state_coverage": "persistent_record_only",
            "is_visible": not bool(record.get("invisible")),
            "visibility_status": "persistent_invisible_flag_only",
            "world_transform": _matrix_list(world),
            "world_geometry": geometry,
            "world_extents": extents,
            "spatial_precision": precision,
            "geometry_status": geometry_status,
            "transform_status": "exact_affine",
            "is_block_reference": dxf == "INSERT",
            "referenced_block_handle": normalize_handle(record.get("block_header")) if dxf == "INSERT" else "",
            "reference_local_transform": None,
            "reference_world_transform": None,
            "recursion_status": "not_a_block_reference",
            "raw_ref": self.raw_ref(record),
        }

    def _emit_attribute(
        self,
        attribute_handle: str,
        *,
        reference_path: str,
        parent_world: Matrix,
        root_handle: str,
        root_name: str,
        block_handle: str,
        insert_handle: str,
        depth: int,
    ) -> dict[str, Any] | None:
        attribute = self.by_handle.get(attribute_handle)
        path = f"{reference_path}/{attribute_handle}"
        if attribute is None:
            self.diagnose(
                "missing_attribute_reference",
                f"INSERT {insert_handle} references missing ATTRIB {attribute_handle}",
                occurrence_path=reference_path,
                referenced_handle=attribute_handle,
            )
            return None
        if _declared_type(attribute) != "ATTRIB":
            self.diagnose(
                "attribute_reference_wrong_type",
                f"INSERT {insert_handle} attribute reference {attribute_handle} is {_declared_type(attribute)}",
                record=attribute,
                occurrence_path=reference_path,
                referenced_handle=attribute_handle,
            )
            return None
        occurrence = self._occurrence_base(
            attribute,
            path=path,
            parent_reference_path=reference_path,
            depth=depth,
            root_handle=root_handle,
            root_name=root_name,
            block_handle=block_handle,
            world=parent_world,
        )
        occurrence["record_kind"] = "attribute_occurrence"
        occurrence["parent_block_reference_handle"] = insert_handle
        occurrence["recursion_status"] = "attached_attribute"
        self.occurrences.append(occurrence)
        return occurrence

    def _walk_block(
        self,
        block_handle: str,
        *,
        world: Matrix,
        root_handle: str,
        root_name: str,
        path_prefix: str,
        parent_reference_path: str,
        depth: int,
        active_blocks: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        block = self.blocks.get(block_handle)
        if block is None:
            self.diagnose(
                "missing_block_reference",
                f"referenced BLOCK_HEADER {block_handle} is missing",
                occurrence_path=path_prefix,
                referenced_handle=block_handle,
            )
            return []
        members = self._member_handles(block)
        if not members:
            self.diagnose(
                "invalid_block_members",
                f"BLOCK_HEADER {block_handle} has no valid entities array",
                record=block,
                occurrence_path=path_prefix,
                referenced_handle=block_handle,
            )
            return []
        emitted: list[dict[str, Any]] = []
        for entity_handle in members:
            path = f"{path_prefix}/{entity_handle or '<missing>'}"
            if not entity_handle:
                self.diagnose(
                    "invalid_entity_reference",
                    f"BLOCK_HEADER {block_handle} contains an invalid entity reference",
                    record=block,
                    occurrence_path=path,
                )
                continue
            entity = self.by_handle.get(entity_handle)
            if entity is None:
                self.diagnose(
                    "missing_entity_reference",
                    f"BLOCK_HEADER {block_handle} references missing entity {entity_handle}",
                    record=block,
                    occurrence_path=path,
                    referenced_handle=entity_handle,
                )
                continue
            if _declared_type(entity) == "ATTRIB" or entity_handle in self.attribute_handles:
                continue
            occurrence = self._occurrence_base(
                entity,
                path=path,
                parent_reference_path=parent_reference_path,
                depth=depth,
                root_handle=root_handle,
                root_name=root_name,
                block_handle=block_handle,
                world=world,
            )
            self.occurrences.append(occurrence)
            emitted.append(occurrence)
            if _declared_type(entity) != "INSERT":
                continue

            child_handle = normalize_handle(entity.get("block_header"))
            local_transform = self._insert_transform(entity)
            occurrence["referenced_block_handle"] = child_handle
            if local_transform is None:
                occurrence["transform_status"] = "invalid"
                occurrence["recursion_status"] = "invalid_transform"
                self.diagnose(
                    "non_finite_or_invalid_transform",
                    f"INSERT {entity_handle} has an invalid or non-finite transform",
                    record=entity,
                    occurrence_path=path,
                    referenced_handle=child_handle,
                )
                continue
            child_world = _multiply(world, local_transform)
            occurrence["reference_local_transform"] = _matrix_list(local_transform)
            occurrence["reference_world_transform"] = _matrix_list(child_world)
            child_block = self.blocks.get(child_handle)
            if not child_handle or child_block is None:
                occurrence["recursion_status"] = "missing_block_reference"
                self.diagnose(
                    "missing_block_reference",
                    f"INSERT {entity_handle} references missing BLOCK_HEADER {child_handle or '<missing>'}",
                    record=entity,
                    occurrence_path=path,
                    referenced_handle=child_handle,
                )
                continue
            attribute_occurrences = [
                item
                for attribute_handle in self.attributes_by_insert.get(entity_handle, [])
                if (
                    item := self._emit_attribute(
                        attribute_handle,
                        reference_path=path,
                        parent_world=world,
                        root_handle=root_handle,
                        root_name=root_name,
                        block_handle=block_handle,
                        insert_handle=entity_handle,
                        depth=depth + 1,
                    )
                )
                is not None
            ]
            emitted.extend(attribute_occurrences)
            if child_handle in active_blocks:
                occurrence["recursion_status"] = "cycle_detected"
                self.diagnose(
                    "block_reference_cycle",
                    f"INSERT {entity_handle} would re-enter active BLOCK_HEADER {child_handle}",
                    record=entity,
                    occurrence_path=path,
                    referenced_handle=child_handle,
                )
                occurrence["world_extents"] = _union_bounds(
                    [item.get("world_extents") for item in attribute_occurrences]
                )
                continue
            occurrence["recursion_status"] = "expanded"
            before = len(self.occurrences)
            children = self._walk_block(
                child_handle,
                world=child_world,
                root_handle=root_handle,
                root_name=root_name,
                path_prefix=path,
                parent_reference_path=path,
                depth=depth + 1,
                active_blocks=active_blocks + (child_handle,),
            )
            emitted.extend(children)
            expanded_records = self.occurrences[before:]
            occurrence["world_extents"] = _union_bounds(
                [item.get("world_extents") for item in [*attribute_occurrences, *expanded_records]]
            )
            occurrence["spatial_precision"] = "union_of_materialized_children"
            occurrence["geometry_status"] = "derived_from_children"
        return emitted

    def run(self) -> OccurrencePackage:
        self.build_definitions()
        roots = self._roots()
        if not roots:
            self.diagnose("no_root_spaces", "no Model/Paper/Layout root BLOCK_HEADER was found")
        for root_handle, block in roots:
            root_name = str(block.get("name") or "")
            layouts = self.layouts_by_block.get(root_handle, [])
            root_record = {
                "schema_version": SCHEMA_VERSION,
                "engine": "libredwg",
                "record_kind": "root_space",
                "root_space_handle": root_handle,
                "root_space_name": root_name,
                "layout_handles": [normalize_handle(layout.get("handle")) for layout in layouts],
                "layout_names": [str(layout.get("layout_name") or "") for layout in layouts],
                "raw_ref": self.raw_ref(block),
            }
            self.root_spaces.append(root_record)
            self._walk_block(
                root_handle,
                world=_identity(),
                root_handle=root_handle,
                root_name=root_name,
                path_prefix=root_handle,
                parent_reference_path="",
                depth=0,
                active_blocks=(root_handle,),
            )
        return OccurrencePackage(
            definitions=self.definitions,
            occurrences=self.occurrences,
            diagnostics=self.diagnostics,
            root_spaces=self.root_spaces,
        )


def _angle_on_sweep(angle: float, start: float, sweep: float) -> bool:
    full = math.tau
    if sweep >= 0.0:
        return (angle - start) % full <= sweep + 1e-12
    return (start - angle) % full <= -sweep + 1e-12


def materialize_occurrences(source: Path | Mapping[str, Any]) -> OccurrencePackage:
    """Build deterministic world instances from raw LibreDWG JSON.

    ``source`` may be ``raw/libredwg.json``, its export directory, or an
    already-loaded document mapping.  No ObjectARX data or fallback is used.
    """

    document, raw_file = _load_source(source)
    return _Materializer(document, raw_file).run()
