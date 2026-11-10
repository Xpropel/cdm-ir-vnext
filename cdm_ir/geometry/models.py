"""Parameterized L7 records from which exchange geometry is compiled."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping


SCHEMA_VERSION = "0.1.0"


def _record(object_type: str, object_id: str, values: Mapping[str, Any]) -> dict[str, Any]:
    record = {
        "schema_version": SCHEMA_VERSION,
        "object_type": object_type,
        "object_id": object_id,
        "revision": 1,
        **values,
    }
    content = {
        key: value
        for key, value in record.items()
        if key not in {"object_id", "revision", "content_hash"}
    }
    record["content_hash"] = hashlib.sha256(
        json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    return record


@dataclass(frozen=True, slots=True)
class Profile:
    profile_id: str
    shape: str
    parameters_m: Mapping[str, float]
    source_value: Any
    unit_interpretation: str
    building_object_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "Profile",
            self.profile_id,
            {
                "profile_id": self.profile_id,
                "shape": self.shape,
                "parameters_m": dict(self.parameters_m),
                "source_value": self.source_value,
                "unit_interpretation": self.unit_interpretation,
                "building_object_refs": list(self.building_object_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "status": self.status,
            },
        )


@dataclass(frozen=True, slots=True)
class Placement:
    placement_id: str
    building_object_ref: str
    coordinate_frame_ref: str | None
    origin_m: tuple[float, float, float] | None
    rotation_radians: float
    source_value: Any
    unit_interpretation: str
    status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "Placement",
            self.placement_id,
            {
                "placement_id": self.placement_id,
                "building_object_ref": self.building_object_ref,
                "coordinate_frame_ref": self.coordinate_frame_ref,
                "origin_m": list(self.origin_m) if self.origin_m else None,
                "rotation_radians": self.rotation_radians,
                "source_value": self.source_value,
                "unit_interpretation": self.unit_interpretation,
                "status": self.status,
            },
        )


@dataclass(frozen=True, slots=True)
class ParametricGeometry:
    parametric_geometry_id: str
    building_object_ref: str
    element_class: str
    type_ref: str | None
    run_ref: str | None
    column_run_ref: str | None
    column_type_ref: str | None
    profile_ref: str | None
    placement_ref: str
    bottom_elevation_m: float | None
    top_elevation_m: float | None
    height_m: float | None
    vertical_basis: str
    operation: str
    geometry_artifact_ref: str | None
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "ParametricGeometry",
            self.parametric_geometry_id,
            {
                "parametric_geometry_id": self.parametric_geometry_id,
                "building_object_ref": self.building_object_ref,
                "element_class": self.element_class,
                "type_ref": self.type_ref,
                "run_ref": self.run_ref,
                "column_run_ref": self.column_run_ref,
                "column_type_ref": self.column_type_ref,
                "profile_ref": self.profile_ref,
                "placement_ref": self.placement_ref,
                "bottom_elevation_m": self.bottom_elevation_m,
                "top_elevation_m": self.top_elevation_m,
                "height_m": self.height_m,
                "vertical_basis": self.vertical_basis,
                "operation": self.operation,
                "geometry_artifact_ref": self.geometry_artifact_ref,
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "status": self.status,
            },
        )


@dataclass(frozen=True, slots=True)
class BuildingDSLOperation:
    operation_id: str
    op: str
    object_ref: str
    parameters: Mapping[str, Any]
    source_object_refs: tuple[str, ...]
    status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "BuildingDSLOperation",
            self.operation_id,
            {
                "operation_id": self.operation_id,
                "op": self.op,
                "object_ref": self.object_ref,
                "parameters": dict(self.parameters),
                "source_object_refs": list(self.source_object_refs),
                "status": self.status,
            },
        )


@dataclass(frozen=True, slots=True)
class GeometryArtifact:
    geometry_artifact_id: str
    format: str
    relative_path: str | None
    content_hash: str | None
    object_refs: tuple[str, ...]
    status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "GeometryArtifact",
            self.geometry_artifact_id,
            {
                "geometry_artifact_id": self.geometry_artifact_id,
                "format": self.format,
                "relative_path": self.relative_path,
                "artifact_content_hash": self.content_hash,
                "object_refs": list(self.object_refs),
                "status": self.status,
            },
        )
