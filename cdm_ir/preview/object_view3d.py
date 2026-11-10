"""Exact-ID single-object 3D view. Payload is SceneObject plus required dimensions.

Lookup is stable-ID equality only.  This module never prefixes, substrings,
nearest-neighbour matches, or invents geometry.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.preview.shower3d_adapters import adapt_inputs, default_registry
from cdm_ir.preview.shower3d_project import (
    ProjectLoadError,
    load_project_scene_inputs,
)
from cdm_ir.preview.shower3d_scene import (
    OBJECT_NAMESPACES,
    OmissionRecord,
    SceneObject,
    SceneRequest,
    build_scene,
)


WALL_REQUIRED_KINDS = (
    "length",
    "thickness",
    "height",
    "bottom_elevation",
    "top_elevation",
)
OPENING_REQUIRED_KINDS = (
    "width",
    "height",
    "sill_height",
    "bottom_elevation",
    "top_elevation",
    "host_wall_thickness",
)
BEAM_REQUIRED_KINDS = (
    "axis_length",
    "section_width",
    "section_depth",
    "bottom_elevation",
    "top_elevation",
)
COLUMN_RECT_REQUIRED_KINDS = (
    "section_width",
    "section_depth",
    "segment_height",
    "bottom_elevation",
    "top_elevation",
)
COLUMN_CIRCLE_REQUIRED_KINDS = (
    "diameter",
    "segment_height",
    "bottom_elevation",
    "top_elevation",
)
SLAB_REQUIRED_KINDS = (
    "overall_span_x",
    "overall_span_y",
    "thickness",
    "bottom_elevation",
    "top_elevation",
)

REQUIRED_DIMENSION_KINDS = {
    "wall_leaf": WALL_REQUIRED_KINDS,
    "door_void": OPENING_REQUIRED_KINDS,
    "window_void": OPENING_REQUIRED_KINDS,
    "beam": BEAM_REQUIRED_KINDS,
    "slab": SLAB_REQUIRED_KINDS,
}


class ObjectViewError(ValueError):
    """Exact object ref is missing, malformed, or otherwise unusable."""


@dataclass(frozen=True, slots=True)
class ObjectView3D:
    """Thin wrapper: SceneObject.to_dict() plus query and required kinds."""

    scene_object: SceneObject
    namespace: str
    value: str
    storey_range: Mapping[str, str] | None = None

    @property
    def required_dimension_kinds(self) -> tuple[str, ...]:
        return required_dimension_kinds_for(self.scene_object)

    @property
    def geometry_hash(self) -> str:
        return hash_geometry(self.scene_object.geometry)

    def to_dict(self) -> dict[str, Any]:
        payload = self.scene_object.to_dict()
        payload["required_dimension_kinds"] = list(self.required_dimension_kinds)
        payload["query"] = {
            "namespace": self.namespace,
            "value": self.value,
            "storey_range": (
                dict(self.storey_range) if self.storey_range is not None else None
            ),
        }
        payload["geometry_hash"] = self.geometry_hash
        payload["dimension_closure"] = {
            kind: _dimension_closure(self.scene_object, kind)
            for kind in self.required_dimension_kinds
        }
        return payload


def required_dimension_kinds_for(item: SceneObject) -> tuple[str, ...]:
    if item.solid_type == "column":
        profile = item.geometry.get("profile") or {}
        shape = str(profile.get("shape") or "")
        if shape == "circle" or any(row.kind == "diameter" for row in item.dimensions):
            return COLUMN_CIRCLE_REQUIRED_KINDS
        return COLUMN_RECT_REQUIRED_KINDS
    kinds = REQUIRED_DIMENSION_KINDS.get(item.solid_type)
    if kinds is None:
        return ()
    return kinds


def hash_geometry(geometry: Mapping[str, Any]) -> str:
    payload = _jsonable(geometry)
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_object_view_3d(
    project_roots: Sequence[str | Path],
    ref: Mapping[str, Any],
    storey_range: Mapping[str, Any] | None = None,
) -> ObjectView3D | OmissionRecord:
    """Load one object by exact solid / candidate / building-object id."""

    namespace, value = parse_object_ref(ref)
    from_ref, to_ref = parse_storey_range(storey_range)
    roots = tuple(Path(item).expanduser().resolve() for item in project_roots)
    if not roots:
        raise ObjectViewError("at least one project root is required")
    refs = tuple(root.name for root in roots)
    if len(set(refs)) != len(refs):
        raise ObjectViewError("project root basenames must be unique")

    request_kwargs: dict[str, Any] = {
        "project_refs": refs,
        "scope": "objects",
        "storey_from_ref": from_ref,
        "storey_to_ref": to_ref,
    }
    if namespace == "solid_id":
        request_kwargs["solid_ids"] = (value,)
    elif namespace == "candidate_group_id":
        request_kwargs["candidate_group_ids"] = (value,)
    else:
        request_kwargs["building_object_ids"] = (value,)

    try:
        request = SceneRequest(**request_kwargs)
    except ValueError as error:
        raise ObjectViewError(str(error)) from error

    try:
        projects = tuple(
            load_project_scene_inputs(root, project_ref=root.name, request=request)
            for root in roots
        )
    except ProjectLoadError as error:
        raise ObjectViewError(str(error)) from error

    adaptation = adapt_inputs(
        tuple(item for project in projects for item in project.adapter_inputs),
        registry=default_registry(),
    )
    inherited = tuple(item for project in projects for item in project.omissions)
    bundle = build_scene(
        request,
        adaptation.objects,
        storey_orders={project.project_ref: project.storey_order for project in projects},
        inherited_omissions=inherited + adaptation.omissions,
    )
    if len(bundle.objects) == 1:
        return ObjectView3D(
            scene_object=bundle.objects[0],
            namespace=namespace,
            value=value,
            storey_range=(
                {
                    "from_ref": from_ref,
                    "to_ref": to_ref,
                    "match": "overlap",
                }
                if from_ref and to_ref
                else None
            ),
        )
    if len(bundle.objects) > 1:
        # One bound building object may span several per-storey segments; the
        # single-object view has no segment to pick without guessing.
        raise ObjectViewError(
            f"exact {namespace}={value!r} resolved to {len(bundle.objects)} "
            "scene objects; the single-object view requires a unique segment"
        )
    matching = [
        item
        for item in bundle.omissions
        if item.namespace == namespace and item.object_ref == value
    ]
    if any(item.reason == "object_not_found" for item in matching):
        raise ObjectViewError(f"unknown exact {namespace}={value!r}")
    if matching:
        return matching[0]
    if bundle.omissions:
        return bundle.omissions[0]
    raise ObjectViewError(f"unknown exact {namespace}={value!r}")


def parse_object_ref(ref: Mapping[str, Any]) -> tuple[str, str]:
    if not isinstance(ref, Mapping):
        raise ObjectViewError("ref must be a mapping with one exact stable id")
    if "namespace" in ref or "value" in ref:
        namespace = str(ref.get("namespace") or "").strip()
        value = str(ref.get("value") or "").strip()
        if namespace not in OBJECT_NAMESPACES or not value:
            raise ObjectViewError(
                "ref.namespace must be solid_id, candidate_group_id, or "
                "building_object_id and ref.value must be a non-empty exact id"
            )
        return namespace, value
    present = [
        (name, str(ref.get(name) or "").strip())
        for name in OBJECT_NAMESPACES
        if str(ref.get(name) or "").strip()
    ]
    if len(present) != 1:
        raise ObjectViewError(
            "ref must contain exactly one of solid_id, candidate_group_id, "
            "or building_object_id"
        )
    return present[0]


def parse_storey_range(
    storey_range: Mapping[str, Any] | None,
) -> tuple[str | None, str | None]:
    if storey_range is None:
        return None, None
    if not isinstance(storey_range, Mapping):
        raise ObjectViewError("storey_range must be a mapping")
    from_ref = str(storey_range.get("from_ref") or "").strip() or None
    to_ref = str(storey_range.get("to_ref") or "").strip() or None
    match = str(storey_range.get("match") or "overlap").strip() or "overlap"
    if match != "overlap":
        raise ObjectViewError("only exact storey-ref overlap matching is supported")
    if bool(from_ref) != bool(to_ref):
        raise ObjectViewError("storey_range.from_ref and to_ref must be supplied together")
    return from_ref, to_ref


def _dimension_closure(item: SceneObject, kind: str) -> str:
    for row in item.dimensions:
        if row.kind == kind:
            return "unresolved" if row.value is None else "present"
    return "absent"


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


__all__ = [
    "BEAM_REQUIRED_KINDS",
    "COLUMN_CIRCLE_REQUIRED_KINDS",
    "COLUMN_RECT_REQUIRED_KINDS",
    "OPENING_REQUIRED_KINDS",
    "ObjectView3D",
    "ObjectViewError",
    "REQUIRED_DIMENSION_KINDS",
    "SLAB_REQUIRED_KINDS",
    "WALL_REQUIRED_KINDS",
    "hash_geometry",
    "load_object_view_3d",
    "parse_object_ref",
    "required_dimension_kinds_for",
]
