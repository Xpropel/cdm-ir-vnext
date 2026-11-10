"""Compact records for the first CDM-IR spatial backbone."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


SCHEMA_VERSION = "0.1.0"


def _record(
    object_id: str,
    object_type: str,
    name: str,
    semantic_status: str,
    evidence_refs: tuple[str, ...],
    **fields: Any,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "spatial_object_id": object_id,
        "object_type": object_type,
        "revision": 1,
        "name": name,
        "semantic_status": semantic_status,
        "evidence_refs": list(evidence_refs),
        **fields,
    }


@dataclass(frozen=True, slots=True)
class Project:
    project_id: str
    name: str
    artifact_revision_ref: str
    evidence_refs: tuple[str, ...] = ()

    def to_record(self) -> dict[str, Any]:
        return _record(
            self.project_id,
            "Project",
            self.name,
            "source_anchored",
            self.evidence_refs,
            artifact_revision_ref=self.artifact_revision_ref,
        )


@dataclass(frozen=True, slots=True)
class Building:
    building_id: str
    project_ref: str
    name: str
    code: str
    aliases: tuple[str, ...]
    evidence_refs: tuple[str, ...]

    def to_record(self) -> dict[str, Any]:
        return _record(
            self.building_id,
            "Building",
            self.name,
            "identified_from_drawing_text",
            self.evidence_refs,
            project_ref=self.project_ref,
            code=self.code,
            aliases=list(self.aliases),
        )


@dataclass(frozen=True, slots=True)
class Level:
    level_id: str
    building_ref: str
    name: str
    level_kind: str
    aliases: tuple[str, ...]
    elevation_value: float | None
    elevation_unit: str | None
    datum_kind: str
    evidence_refs: tuple[str, ...]

    def to_record(self) -> dict[str, Any]:
        elevation = None
        if self.elevation_value is not None:
            elevation = {
                "value": self.elevation_value,
                "unit": self.elevation_unit,
                "datum_kind": self.datum_kind,
            }
        return _record(
            self.level_id,
            "Level",
            self.name,
            "stated_in_drawing_scope",
            self.evidence_refs,
            building_ref=self.building_ref,
            level_kind=self.level_kind,
            aliases=list(self.aliases),
            elevation=elevation,
            datum_kind=self.datum_kind,
        )


@dataclass(frozen=True, slots=True)
class Storey:
    storey_id: str
    building_ref: str
    name: str
    bottom_level_ref: str
    top_level_ref: str
    source_scope_label: str
    evidence_refs: tuple[str, ...]

    def to_record(self) -> dict[str, Any]:
        return _record(
            self.storey_id,
            "Storey",
            self.name,
            "provisional_vertical_scope",
            self.evidence_refs,
            building_ref=self.building_ref,
            storey_kind="provisional_vertical_scope",
            bottom_level_ref=self.bottom_level_ref,
            top_level_ref=self.top_level_ref,
            source_scope_label=self.source_scope_label,
            split_policy="retain_as_scope_until_individual_storeys_are_available",
        )


@dataclass(frozen=True, slots=True)
class CoordinateFrame:
    coordinate_frame_id: str
    building_ref: str
    name: str
    evidence_refs: tuple[str, ...]
    length_unit: str | None = None
    unit_scale_to_meters: float | None = None
    source_length_unit: str | None = None
    source_unit_status: str = "unresolved"
    unit_resolution_basis: str | None = None

    def to_record(self) -> dict[str, Any]:
        return _record(
            self.coordinate_frame_id,
            "CoordinateFrame",
            self.name,
            "provisional",
            self.evidence_refs,
            building_ref=self.building_ref,
            frame_kind="building_local",
            dimension=3,
            length_unit=self.length_unit,
            unit_scale_to_meters=self.unit_scale_to_meters,
            source_length_unit=self.source_length_unit,
            source_unit_status=self.source_unit_status,
            unit_resolution_basis=self.unit_resolution_basis,
            origin_status=(
                "resolved_at_shared_grid_intersection_1-A"
                if self.length_unit
                else "not_yet_resolved_from_sheet_views"
            ),
        )


@dataclass(frozen=True, slots=True)
class ViewPlacement:
    placement_id: str
    drawing_number: str
    view_ref: str
    building_ref: str
    source_frame_ref: str
    target_frame_ref: str
    evidence_refs: tuple[str, ...]
    transform: Mapping[str, Any] | None = None

    def to_record(self) -> dict[str, Any]:
        return _record(
            self.placement_id,
            "ViewPlacement",
            f"{self.drawing_number}主视图放置",
            (
                "resolved_from_shared_grid"
                if self.transform is not None
                else "reference_established_transform_pending"
            ),
            self.evidence_refs,
            view_ref=self.view_ref,
            drawing_number=self.drawing_number,
            building_ref=self.building_ref,
            source_frame_ref=self.source_frame_ref,
            target_frame_ref=self.target_frame_ref,
            transform=dict(self.transform) if self.transform is not None else None,
        )


@dataclass(frozen=True, slots=True)
class SpatialRelation:
    relation_id: str
    relation_type: str
    source_ref: str
    target_ref: str
    role: str
    evidence_refs: tuple[str, ...] = ()

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "relation_id": self.relation_id,
            "relation_type": self.relation_type,
            "source_ref": self.source_ref,
            "target_ref": self.target_ref,
            "role": self.role,
            "evidence_refs": list(self.evidence_refs),
        }
