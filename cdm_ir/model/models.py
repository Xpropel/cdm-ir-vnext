"""Canonical L6 building objects separated from drawing observations."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any, Mapping


SCHEMA_VERSION = "0.1.0"


def _record(object_type: str, object_id: str, values: Mapping[str, Any]) -> dict[str, Any]:
    body = {
        "schema_version": SCHEMA_VERSION,
        "object_type": object_type,
        "object_id": object_id,
        "revision": 1,
        **values,
    }
    content = {
        key: value
        for key, value in body.items()
        if key not in {"object_id", "revision", "content_hash"}
    }
    body["content_hash"] = hashlib.sha256(
        json.dumps(
            content,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return body


@dataclass(frozen=True, slots=True)
class PropertyState:
    """Resolution state for one adopted or unresolved building property."""

    status: str
    assertion_refs: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    alternatives: tuple[Any, ...] = ()

    def to_record(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "assertion_refs": list(self.assertion_refs),
            "evidence_refs": list(self.evidence_refs),
            "alternatives": list(self.alternatives),
        }


@dataclass(frozen=True, slots=True)
class ColumnType:
    column_type_id: str
    building_ref: str
    member_marks: tuple[str, ...]
    profile: Any
    material: Any
    reinforcement: Any
    applicable_level_scopes: tuple[Mapping[str, Any], ...]
    property_states: Mapping[str, PropertyState]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    completeness_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "ColumnType",
            self.column_type_id,
            {
                "column_type_id": self.column_type_id,
                "building_ref": self.building_ref,
                "member_marks": list(self.member_marks),
                "profile": self.profile,
                "material": self.material,
                "reinforcement": self.reinforcement,
                "applicable_level_scopes": [dict(item) for item in self.applicable_level_scopes],
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class ColumnRun:
    column_run_id: str
    building_ref: str
    identity_key: str
    identity_basis: str
    member_marks: tuple[str, ...]
    grid_location: Any
    placement: Any
    coordinate_frame_ref: str | None
    segment_refs: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    completeness_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "ColumnRun",
            self.column_run_id,
            {
                "column_run_id": self.column_run_id,
                "building_ref": self.building_ref,
                "identity_key": self.identity_key,
                "identity_basis": self.identity_basis,
                "member_marks": list(self.member_marks),
                "grid_location": self.grid_location,
                "placement": self.placement,
                "coordinate_frame_ref": self.coordinate_frame_ref,
                "segment_refs": list(self.segment_refs),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class ColumnDesignSegment:
    column_design_segment_id: str
    column_run_ref: str
    column_type_ref: str
    building_ref: str
    level_scope: Mapping[str, Any]
    bottom_level_ref: str | None
    top_level_ref: str | None
    bottom_elevation_m: float | None
    top_elevation_m: float | None
    placement: Any
    property_states: Mapping[str, PropertyState]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    completeness_status: str
    z_status: str | None = None
    storey_ref: str | None = None
    z_source: str | None = None
    datum_ref: str | None = None

    def to_record(self) -> dict[str, Any]:
        return _record(
            "ColumnDesignSegment",
            self.column_design_segment_id,
            {
                "column_design_segment_id": self.column_design_segment_id,
                "column_run_ref": self.column_run_ref,
                "column_type_ref": self.column_type_ref,
                "building_ref": self.building_ref,
                "level_scope": dict(self.level_scope),
                "bottom_level_ref": self.bottom_level_ref,
                "top_level_ref": self.top_level_ref,
                "bottom_elevation_m": self.bottom_elevation_m,
                "top_elevation_m": self.top_elevation_m,
                "placement": self.placement,
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "completeness_status": self.completeness_status,
                "z_status": self.z_status,
                "storey_ref": self.storey_ref,
                "z_source": self.z_source,
                "datum_ref": self.datum_ref,
            },
        )


@dataclass(frozen=True, slots=True)
class BuildingRelation:
    relation_id: str
    relation_type: str
    source_ref: str
    target_ref: str
    role: str
    assertion_refs: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "relation_id": self.relation_id,
            "relation_type": self.relation_type,
            "source_ref": self.source_ref,
            "target_ref": self.target_ref,
            "role": self.role,
            "assertion_refs": list(self.assertion_refs),
            "evidence_refs": list(self.evidence_refs),
        }


@dataclass(frozen=True, slots=True)
class BuildingObjectBinding:
    binding_id: str
    candidate_group_ref: str
    observation_ref: str | None
    column_type_ref: str
    column_run_ref: str
    column_design_segment_ref: str
    status: str
    identity_basis: str

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "BuildingObjectBinding",
            **asdict(self),
        }


@dataclass(frozen=True, slots=True)
class PileType:
    pile_type_id: str
    building_ref: str
    pile_marks: tuple[str, ...]
    type_designations: tuple[str, ...]
    profile: Any
    material: Any
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str
    pile_length_m: float | None = None
    top_elevation_m: float | None = None

    def to_record(self) -> dict[str, Any]:
        return _record(
            "PileType",
            self.pile_type_id,
            {
                "pile_type_id": self.pile_type_id,
                "building_ref": self.building_ref,
                "pile_marks": list(self.pile_marks),
                "type_designations": list(self.type_designations),
                "profile": self.profile,
                "material": self.material,
                "pile_length_m": self.pile_length_m,
                "top_elevation_m": self.top_elevation_m,
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class PileInstance:
    pile_instance_id: str
    pile_type_ref: str
    building_ref: str
    identity_key: str
    identity_basis: str
    candidate_group_ref: str
    pile_mark: str | None
    grid_location: Any
    placement: Any
    coordinate_frame_ref: str | None
    sheet_ref: str | None
    view_ref: str | None
    source_entity_refs: tuple[str, ...]
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    confidence: Mapping[str, Any]
    completeness: Mapping[str, Any]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "PileInstance",
            self.pile_instance_id,
            {
                "pile_instance_id": self.pile_instance_id,
                "pile_type_ref": self.pile_type_ref,
                "building_ref": self.building_ref,
                "identity_key": self.identity_key,
                "identity_basis": self.identity_basis,
                "candidate_group_ref": self.candidate_group_ref,
                "pile_mark": self.pile_mark,
                "grid_location": self.grid_location,
                "placement": self.placement,
                "coordinate_frame_ref": self.coordinate_frame_ref,
                "sheet_ref": self.sheet_ref,
                "view_ref": self.view_ref,
                "source_entity_refs": list(self.source_entity_refs),
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "confidence": dict(self.confidence),
                "completeness": dict(self.completeness),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class PileCapType:
    pile_cap_type_id: str
    building_ref: str
    pile_cap_marks: tuple[str, ...]
    profile: Any
    material: Any
    vertical_thickness: Any
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "PileCapType",
            self.pile_cap_type_id,
            {
                "pile_cap_type_id": self.pile_cap_type_id,
                "building_ref": self.building_ref,
                "pile_cap_marks": list(self.pile_cap_marks),
                "profile": self.profile,
                "material": self.material,
                "vertical_thickness": self.vertical_thickness,
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class PileCapInstance:
    pile_cap_instance_id: str
    pile_cap_type_ref: str
    building_ref: str
    identity_key: str
    identity_basis: str
    candidate_group_ref: str
    pile_cap_mark: str | None
    grid_location: Any
    placement: Any
    coordinate_frame_ref: str | None
    sheet_ref: str | None
    view_ref: str | None
    source_entity_refs: tuple[str, ...]
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    confidence: Mapping[str, Any]
    completeness: Mapping[str, Any]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "PileCapInstance",
            self.pile_cap_instance_id,
            {
                "pile_cap_instance_id": self.pile_cap_instance_id,
                "pile_cap_type_ref": self.pile_cap_type_ref,
                "building_ref": self.building_ref,
                "identity_key": self.identity_key,
                "identity_basis": self.identity_basis,
                "candidate_group_ref": self.candidate_group_ref,
                "pile_cap_mark": self.pile_cap_mark,
                "grid_location": self.grid_location,
                "placement": self.placement,
                "coordinate_frame_ref": self.coordinate_frame_ref,
                "sheet_ref": self.sheet_ref,
                "view_ref": self.view_ref,
                "source_entity_refs": list(self.source_entity_refs),
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "confidence": dict(self.confidence),
                "completeness": dict(self.completeness),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class BeamType:
    """一类梁：同编号+同截面+同配筋（词汇表 L6 extension 对象）。"""

    beam_type_id: str
    building_ref: str
    member_marks: tuple[str, ...]
    profile: Any
    reinforcement: Any
    material: Any
    span_counts: tuple[int, ...]
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "BeamType",
            self.beam_type_id,
            {
                "beam_type_id": self.beam_type_id,
                "building_ref": self.building_ref,
                "member_marks": list(self.member_marks),
                "profile": self.profile,
                "reinforcement": self.reinforcement,
                "material": self.material,
                "span_counts": list(self.span_counts),
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class BeamInstance:
    """一道梁实例：平面轴线（建筑局部坐标）+ 类型引用。"""

    beam_instance_id: str
    beam_type_ref: str
    building_ref: str
    identity_key: str
    identity_basis: str
    candidate_group_ref: str
    member_mark: str | None
    axis: Mapping[str, Any] | None
    grid_location: Any
    placement: Any
    coordinate_frame_ref: str | None
    sheet_ref: str | None
    view_ref: str | None
    source_entity_refs: tuple[str, ...]
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    confidence: Mapping[str, Any]
    completeness: Mapping[str, Any]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "BeamInstance",
            self.beam_instance_id,
            {
                "beam_instance_id": self.beam_instance_id,
                "beam_type_ref": self.beam_type_ref,
                "building_ref": self.building_ref,
                "identity_key": self.identity_key,
                "identity_basis": self.identity_basis,
                "candidate_group_ref": self.candidate_group_ref,
                "member_mark": self.member_mark,
                "axis": dict(self.axis) if self.axis is not None else None,
                "grid_location": self.grid_location,
                "placement": self.placement,
                "coordinate_frame_ref": self.coordinate_frame_ref,
                "sheet_ref": self.sheet_ref,
                "view_ref": self.view_ref,
                "source_entity_refs": list(self.source_entity_refs),
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "confidence": dict(self.confidence),
                "completeness": dict(self.completeness),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class BeamDesignSegment:
    """一道梁的竖向设计段：顶标高（标注/楼层）+ 梁高推出的底标高。"""

    beam_design_segment_id: str
    beam_instance_ref: str
    beam_type_ref: str
    building_ref: str
    level_scope: Mapping[str, Any]
    top_level_ref: str | None
    top_elevation_m: float | None
    top_elevation_basis: str | None
    bottom_elevation_m: float | None
    bottom_elevation_basis: str | None
    section_depth_mm: float | None
    property_states: Mapping[str, PropertyState]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    completeness_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "BeamDesignSegment",
            self.beam_design_segment_id,
            {
                "beam_design_segment_id": self.beam_design_segment_id,
                "beam_instance_ref": self.beam_instance_ref,
                "beam_type_ref": self.beam_type_ref,
                "building_ref": self.building_ref,
                "level_scope": dict(self.level_scope),
                "top_level_ref": self.top_level_ref,
                "top_elevation_m": self.top_elevation_m,
                "top_elevation_basis": self.top_elevation_basis,
                "bottom_elevation_m": self.bottom_elevation_m,
                "bottom_elevation_basis": self.bottom_elevation_basis,
                "section_depth_mm": self.section_depth_mm,
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class SlabType:
    """一类板：同板号+同板厚。"""

    slab_type_id: str
    building_ref: str
    member_marks: tuple[str, ...]
    thickness_mm: float | None
    thickness_basis: str | None
    material: Any
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "SlabType",
            self.slab_type_id,
            {
                "slab_type_id": self.slab_type_id,
                "building_ref": self.building_ref,
                "member_marks": list(self.member_marks),
                "thickness_mm": self.thickness_mm,
                "thickness_basis": self.thickness_basis,
                "material": self.material,
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class SlabInstance:
    """一块板实例：矩形板胞边界（建筑局部坐标）+ 顶标高状态。"""

    slab_instance_id: str
    slab_type_ref: str
    building_ref: str
    identity_key: str
    identity_basis: str
    candidate_group_ref: str
    member_mark: str | None
    boundary: Mapping[str, Any] | None
    top_level_ref: str | None
    top_elevation_m: float | None
    top_elevation_basis: str | None
    grid_location: Any
    placement: Any
    coordinate_frame_ref: str | None
    sheet_ref: str | None
    view_ref: str | None
    source_entity_refs: tuple[str, ...]
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    confidence: Mapping[str, Any]
    completeness: Mapping[str, Any]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "SlabInstance",
            self.slab_instance_id,
            {
                "slab_instance_id": self.slab_instance_id,
                "slab_type_ref": self.slab_type_ref,
                "building_ref": self.building_ref,
                "identity_key": self.identity_key,
                "identity_basis": self.identity_basis,
                "candidate_group_ref": self.candidate_group_ref,
                "member_mark": self.member_mark,
                "boundary": dict(self.boundary) if self.boundary is not None else None,
                "top_level_ref": self.top_level_ref,
                "top_elevation_m": self.top_elevation_m,
                "top_elevation_basis": self.top_elevation_basis,
                "grid_location": self.grid_location,
                "placement": self.placement,
                "coordinate_frame_ref": self.coordinate_frame_ref,
                "sheet_ref": self.sheet_ref,
                "view_ref": self.view_ref,
                "source_entity_refs": list(self.source_entity_refs),
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "confidence": dict(self.confidence),
                "completeness": dict(self.completeness),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class WallType:
    """一类墙：同厚度（有证据的 mm）。"""

    wall_type_id: str
    building_ref: str
    thickness_mm: float | None
    thickness_basis: str | None
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str
    semantic_family: str | None = None
    source_nominal_thicknesses_mm: tuple[float, ...] = ()
    source_thickness_bases: tuple[str, ...] = ()

    def to_record(self) -> dict[str, Any]:
        return _record(
            "WallType",
            self.wall_type_id,
            {
                "wall_type_id": self.wall_type_id,
                "building_ref": self.building_ref,
                "thickness_mm": self.thickness_mm,
                "thickness_basis": self.thickness_basis,
                "semantic_family": self.semantic_family,
                "source_nominal_thicknesses_mm": list(
                    self.source_nominal_thicknesses_mm
                ),
                "source_thickness_bases": list(self.source_thickness_bases),
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class WallRun:
    """一道墙身：叶线（有则写）+ 厚度 + 平面位置。无层高不编造竖向段。"""

    wall_run_id: str
    wall_type_ref: str
    building_ref: str
    identity_key: str
    identity_basis: str
    candidate_group_ref: str
    axis: Mapping[str, Any] | None
    thickness_mm: float | None
    grid_location: Any
    placement: Any
    coordinate_frame_ref: str | None
    sheet_ref: str | None
    view_ref: str | None
    source_entity_refs: tuple[str, ...]
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str
    level_scope: Mapping[str, Any] | None = None
    storey_height_m: float | None = None
    bottom_elevation_m: float | None = None
    top_elevation_m: float | None = None
    vertical_basis: str | None = None
    measured_thickness_mm: float | None = None
    thickness_basis: str | None = None
    source_nominal_thickness_mm: float | None = None
    source_thickness_basis: str | None = None

    def to_record(self) -> dict[str, Any]:
        return _record(
            "WallRun",
            self.wall_run_id,
            {
                "wall_run_id": self.wall_run_id,
                "wall_type_ref": self.wall_type_ref,
                "building_ref": self.building_ref,
                "identity_key": self.identity_key,
                "identity_basis": self.identity_basis,
                "candidate_group_ref": self.candidate_group_ref,
                "axis": dict(self.axis) if self.axis is not None else None,
                "thickness_mm": self.thickness_mm,
                "measured_thickness_mm": self.measured_thickness_mm,
                "thickness_basis": self.thickness_basis,
                "source_nominal_thickness_mm": self.source_nominal_thickness_mm,
                "source_thickness_basis": self.source_thickness_basis,
                "grid_location": self.grid_location,
                "level_scope": (
                    dict(self.level_scope) if self.level_scope is not None else None
                ),
                "storey_height_m": self.storey_height_m,
                "bottom_elevation_m": self.bottom_elevation_m,
                "top_elevation_m": self.top_elevation_m,
                "vertical_basis": self.vertical_basis,
                "placement": self.placement,
                "coordinate_frame_ref": self.coordinate_frame_ref,
                "sheet_ref": self.sheet_ref,
                "view_ref": self.view_ref,
                "source_entity_refs": list(self.source_entity_refs),
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class OpeningType:
    """一类物理墙洞：不依赖门窗编号，分类和尺寸可显式缺失。"""

    opening_type_id: str
    building_ref: str
    opening_kind: str | None
    width_mm: float | None
    height_mm: float | None
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "OpeningType",
            self.opening_type_id,
            {
                "opening_type_id": self.opening_type_id,
                "building_ref": self.building_ref,
                "opening_kind": self.opening_kind,
                "width_mm": self.width_mm,
                "height_mm": self.height_mm,
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class OpeningInstance:
    """一个物理墙洞；无号可成立，门窗填充物由 fills_opening 关系表达。"""

    opening_instance_id: str
    opening_type_ref: str
    building_ref: str
    identity_key: str
    identity_basis: str
    candidate_group_ref: str
    host_wall_ref: str | None
    plan_geometry: Mapping[str, Any] | None
    placement: Any
    coordinate_frame_ref: str | None
    sheet_ref: str | None
    view_ref: str | None
    source_entity_refs: tuple[str, ...]
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str
    width_mm: float | None = None
    height_mm: float | None = None
    bottom_elevation_m: float | None = None
    top_elevation_m: float | None = None
    vertical_basis: str | None = None
    level_scope: Mapping[str, Any] | None = None

    def to_record(self) -> dict[str, Any]:
        return _record(
            "OpeningInstance",
            self.opening_instance_id,
            {
                "opening_instance_id": self.opening_instance_id,
                "opening_type_ref": self.opening_type_ref,
                "building_ref": self.building_ref,
                "identity_key": self.identity_key,
                "identity_basis": self.identity_basis,
                "candidate_group_ref": self.candidate_group_ref,
                "host_wall_ref": self.host_wall_ref,
                "width_mm": self.width_mm,
                "height_mm": self.height_mm,
                "bottom_elevation_m": self.bottom_elevation_m,
                "top_elevation_m": self.top_elevation_m,
                "vertical_basis": self.vertical_basis,
                "level_scope": (
                    dict(self.level_scope) if self.level_scope is not None else None
                ),
                "plan_geometry": (
                    dict(self.plan_geometry) if self.plan_geometry is not None else None
                ),
                "placement": self.placement,
                "coordinate_frame_ref": self.coordinate_frame_ref,
                "sheet_ref": self.sheet_ref,
                "view_ref": self.view_ref,
                "source_entity_refs": list(self.source_entity_refs),
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class Space:
    """A minimal bounded plan cell, not an inferred room classification."""

    space_id: str
    building_ref: str
    identity_key: str
    identity_basis: str
    boundary_kind: str
    boundary: tuple[Mapping[str, Any], ...]
    vertices: tuple[tuple[float, float], ...]
    holes: tuple[tuple[tuple[float, float], ...], ...]
    boundary_wall_refs: tuple[str, ...]
    boundary_opening_refs: tuple[str, ...]
    reference_area_m2: float
    space_kind: str | None
    storey_ref: str | None
    level_scope: Mapping[str, Any] | None
    coordinate_frame_ref: str
    view_ref: str
    bottom_elevation_m: float | None
    top_elevation_m: float | None
    property_states: Mapping[str, PropertyState]
    missing_parameters: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    completeness_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "Space",
            self.space_id,
            {
                "space_id": self.space_id,
                "building_ref": self.building_ref,
                "identity_key": self.identity_key,
                "identity_basis": self.identity_basis,
                "boundary_kind": self.boundary_kind,
                "boundary": [dict(item) for item in self.boundary],
                "vertices": [list(point) for point in self.vertices],
                "holes": [
                    [list(point) for point in ring]
                    for ring in self.holes
                ],
                "boundary_wall_refs": list(self.boundary_wall_refs),
                "boundary_opening_refs": list(self.boundary_opening_refs),
                "reference_area_m2": self.reference_area_m2,
                "space_kind": self.space_kind,
                "storey_ref": self.storey_ref,
                "level_scope": (
                    dict(self.level_scope) if self.level_scope is not None else None
                ),
                "coordinate_frame_ref": self.coordinate_frame_ref,
                "view_ref": self.view_ref,
                "bottom_elevation_m": self.bottom_elevation_m,
                "top_elevation_m": self.top_elevation_m,
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "missing_parameters": list(self.missing_parameters),
                "evidence_refs": list(self.evidence_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class DoorType:
    """一门类型：同编号。宽高只来自编号或门窗表，读不到标 missing。"""

    door_type_id: str
    building_ref: str
    member_marks: tuple[str, ...]
    width_mm: float | None
    height_mm: float | None
    size_basis: str | None
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str
    material: str | None = None
    fire_rating: str | None = None
    scheduled_quantity: float | None = None
    schedule_properties: Mapping[str, Any] | None = None
    size_conflict_with_mark_digits: bool = False

    def to_record(self) -> dict[str, Any]:
        return _record(
            "DoorType",
            self.door_type_id,
            {
                "door_type_id": self.door_type_id,
                "building_ref": self.building_ref,
                "member_marks": list(self.member_marks),
                "width_mm": self.width_mm,
                "height_mm": self.height_mm,
                "size_basis": self.size_basis,
                "material": self.material,
                "fire_rating": self.fire_rating,
                "scheduled_quantity": self.scheduled_quantity,
                "size_conflict_with_mark_digits": self.size_conflict_with_mark_digits,
                "schedule_properties": (
                    dict(self.schedule_properties)
                    if self.schedule_properties is not None
                    else None
                ),
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class DoorInstance:
    """一门实例：只吃 candidate_kind==door 且有类型编号。"""

    door_instance_id: str
    door_type_ref: str
    building_ref: str
    identity_key: str
    identity_basis: str
    candidate_group_ref: str
    member_mark: str | None
    hosted_by: str | None
    host_basis: str | None
    grid_location: Any
    placement: Any
    coordinate_frame_ref: str | None
    sheet_ref: str | None
    view_ref: str | None
    source_entity_refs: tuple[str, ...]
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str
    width_mm: float | None = None
    height_mm: float | None = None
    size_source: str | None = None
    bottom_elevation_m: float | None = None
    top_elevation_m: float | None = None
    vertical_basis: str | None = None
    sill_source: str | None = None

    def to_record(self) -> dict[str, Any]:
        return _record(
            "DoorInstance",
            self.door_instance_id,
            {
                "door_instance_id": self.door_instance_id,
                "door_type_ref": self.door_type_ref,
                "building_ref": self.building_ref,
                "identity_key": self.identity_key,
                "identity_basis": self.identity_basis,
                "candidate_group_ref": self.candidate_group_ref,
                "member_mark": self.member_mark,
                "hosted_by": self.hosted_by,
                "host_basis": self.host_basis,
                "width_mm": self.width_mm,
                "height_mm": self.height_mm,
                "size_source": self.size_source,
                "bottom_elevation_m": self.bottom_elevation_m,
                "top_elevation_m": self.top_elevation_m,
                "vertical_basis": self.vertical_basis,
                "sill_source": self.sill_source,
                "grid_location": self.grid_location,
                "placement": self.placement,
                "coordinate_frame_ref": self.coordinate_frame_ref,
                "sheet_ref": self.sheet_ref,
                "view_ref": self.view_ref,
                "source_entity_refs": list(self.source_entity_refs),
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class WindowType:
    """一窗类型：同编号。宽高只来自编号或门窗表。"""

    window_type_id: str
    building_ref: str
    member_marks: tuple[str, ...]
    width_mm: float | None
    height_mm: float | None
    size_basis: str | None
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str
    material: str | None = None
    fire_rating: str | None = None
    scheduled_quantity: float | None = None
    schedule_properties: Mapping[str, Any] | None = None
    size_conflict_with_mark_digits: bool = False

    def to_record(self) -> dict[str, Any]:
        return _record(
            "WindowType",
            self.window_type_id,
            {
                "window_type_id": self.window_type_id,
                "building_ref": self.building_ref,
                "member_marks": list(self.member_marks),
                "width_mm": self.width_mm,
                "height_mm": self.height_mm,
                "size_basis": self.size_basis,
                "material": self.material,
                "fire_rating": self.fire_rating,
                "scheduled_quantity": self.scheduled_quantity,
                "size_conflict_with_mark_digits": self.size_conflict_with_mark_digits,
                "schedule_properties": (
                    dict(self.schedule_properties)
                    if self.schedule_properties is not None
                    else None
                ),
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class WindowInstance:
    """一窗实例：只吃 candidate_kind==window 且有类型编号。"""

    window_instance_id: str
    window_type_ref: str
    building_ref: str
    identity_key: str
    identity_basis: str
    candidate_group_ref: str
    member_mark: str | None
    hosted_by: str | None
    host_basis: str | None
    grid_location: Any
    placement: Any
    coordinate_frame_ref: str | None
    sheet_ref: str | None
    view_ref: str | None
    source_entity_refs: tuple[str, ...]
    property_states: Mapping[str, PropertyState]
    parameter_requirements: Mapping[str, Any]
    missing_parameters: tuple[str, ...]
    observation_refs: tuple[str, ...]
    assertion_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]
    completeness_status: str
    width_mm: float | None = None
    height_mm: float | None = None
    size_source: str | None = None
    bottom_elevation_m: float | None = None
    top_elevation_m: float | None = None
    vertical_basis: str | None = None
    sill_source: str | None = None

    def to_record(self) -> dict[str, Any]:
        return _record(
            "WindowInstance",
            self.window_instance_id,
            {
                "window_instance_id": self.window_instance_id,
                "window_type_ref": self.window_type_ref,
                "building_ref": self.building_ref,
                "identity_key": self.identity_key,
                "identity_basis": self.identity_basis,
                "candidate_group_ref": self.candidate_group_ref,
                "member_mark": self.member_mark,
                "hosted_by": self.hosted_by,
                "host_basis": self.host_basis,
                "width_mm": self.width_mm,
                "height_mm": self.height_mm,
                "size_source": self.size_source,
                "bottom_elevation_m": self.bottom_elevation_m,
                "top_elevation_m": self.top_elevation_m,
                "vertical_basis": self.vertical_basis,
                "sill_source": self.sill_source,
                "grid_location": self.grid_location,
                "placement": self.placement,
                "coordinate_frame_ref": self.coordinate_frame_ref,
                "sheet_ref": self.sheet_ref,
                "view_ref": self.view_ref,
                "source_entity_refs": list(self.source_entity_refs),
                "property_states": {
                    key: state.to_record() for key, state in self.property_states.items()
                },
                "parameter_requirements": dict(self.parameter_requirements),
                "missing_parameters": list(self.missing_parameters),
                "observation_refs": list(self.observation_refs),
                "assertion_refs": list(self.assertion_refs),
                "evidence_refs": list(self.evidence_refs),
                "conflict_refs": list(self.conflict_refs),
                "completeness_status": self.completeness_status,
            },
        )


@dataclass(frozen=True, slots=True)
class FoundationObjectBinding:
    binding_id: str
    element_class: str
    candidate_group_ref: str
    observation_ref: str | None
    type_ref: str
    instance_ref: str
    status: str
    identity_basis: str
    assertion_refs: tuple[str, ...]
    conflict_refs: tuple[str, ...]

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "FoundationObjectBinding",
            **asdict(self),
            "assertion_refs": list(self.assertion_refs),
            "conflict_refs": list(self.conflict_refs),
        }
