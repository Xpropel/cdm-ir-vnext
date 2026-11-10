"""Drawing observations shared by notes, schedules, and plan sheets."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True, slots=True)
class SheetObservation:
    """One primary L4 expression anchored to an L2 Sheet and View."""

    observation_id: str
    observation_type: str
    semantic_role: str
    observed_subject: str
    drawing_number: str
    sheet_context_ref: str
    drawing_set_ref: str
    sheet_ref: str
    view_ref: str
    view_type: str
    coordinate_frame_ref: str
    sheet_category: str
    scale: str | None
    view_bbox: tuple[float, ...]
    building_ref: str
    title_raw: str
    title_normalized: str
    level_scope: Mapping[str, Any]
    evidence_refs: tuple[str, ...]
    semantic_proposal_ref: str

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": "0.1.0",
            "observation_id": self.observation_id,
            "observation_type": self.observation_type,
            "revision": 1,
            "status": "preliminary",
            "document_context": {
                "drawing_number": self.drawing_number,
                "sheet_context_ref": self.sheet_context_ref,
                "drawing_set_ref": self.drawing_set_ref,
                "sheet_ref": self.sheet_ref,
                "view_ref": self.view_ref,
                "view_type": self.view_type,
                "coordinate_frame_ref": self.coordinate_frame_ref,
                "sheet_category": self.sheet_category,
                "scale": self.scale,
                "view_bbox": list(self.view_bbox),
            },
            "building_ref": self.building_ref,
            "discipline": _discipline_for_view(self.view_type),
            "semantic_role": self.semantic_role,
            "observed_subject": self.observed_subject,
            "title": {
                "raw": self.title_raw,
                "normalized": self.title_normalized,
            },
            "level_scope": dict(self.level_scope),
            "candidate_groups": [],
            "candidate_group_status": "not_materialized_in_initial_observation_pass",
            "evidence_refs": list(self.evidence_refs),
            "semantic_proposal_ref": self.semantic_proposal_ref,
            "derivation": {
                "method": "document_graph_primary_view_mapping",
                "creates_building_object": False,
            },
        }


def _discipline_for_view(view_type: str) -> str:
    """图种决定观察所属专业。图层名、某张图的图号不是专业。"""

    if view_type in {
        "column_plan",
        "beam_plan",
        "slab_plan",
        "pile_plan",
        "pile_cap_plan",
        "structural_plan",
    }:
        return "structure"
    if view_type in {"architecture_plan", "elevation", "section", "wall_section"}:
        return "architecture"
    if view_type in {
        "lighting_plan",
        "power_plan",
        "weak_current_plan",
        "lightning_plan",
    }:
        return "electrical"
    if view_type == "duct_plan":
        return "hvac"
    if view_type in {
        "water_plan",
        "drainage_plan",
        "water_drainage_plan",
        "fire_hydrant_plan",
        "sprinkler_plan",
    }:
        return "plumbing"
    return "common"


@dataclass(frozen=True, slots=True)
class LabelAssignmentObservation:
    """Explicit scored assignment between one plan candidate and label text."""

    assignment_id: str
    candidate_group_ref: str
    sheet_ref: str
    view_ref: str
    label_role: str
    status: str
    chosen: Mapping[str, Any] | None
    alternatives: tuple[Mapping[str, Any], ...]
    scoring_policy: Mapping[str, Any]
    reason_code: str
    evidence_refs: tuple[str, ...]

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": "0.1.0",
            "object_type": "LabelAssignmentObservation",
            "observation_id": self.assignment_id,
            "assignment_id": self.assignment_id,
            "revision": 1,
            "candidate_group_ref": self.candidate_group_ref,
            "sheet_ref": self.sheet_ref,
            "view_ref": self.view_ref,
            "label_role": self.label_role,
            "status": self.status,
            "chosen": dict(self.chosen) if self.chosen is not None else None,
            "alternatives": [dict(item) for item in self.alternatives],
            "scoring_policy": dict(self.scoring_policy),
            "reason_code": self.reason_code,
            "evidence_refs": list(self.evidence_refs),
            "derivation": {
                "method": "same_view_scored_label_assignment",
                "creates_building_object": False,
            },
        }


NoteSheetObservation = SheetObservation
RiskListObservation = SheetObservation
PilePlanObservation = SheetObservation
FoundationPlanObservation = SheetObservation
ColumnPlanObservation = SheetObservation
BeamPlanObservation = SheetObservation
SlabPlanObservation = SheetObservation
