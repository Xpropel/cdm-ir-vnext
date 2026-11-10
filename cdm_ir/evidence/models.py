"""Lightweight references connecting document scopes to CAD occurrences."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Mapping


SCHEMA_VERSION = "0.1.0"


@dataclass(frozen=True)
class KeyTextReference:
    """A ranked text reference; text remains in the source fact package."""

    role: str
    source_record_id: str
    occurrence_id: str
    dxf_type: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SheetViewEvidence:
    """Compact content index for one Sheet and its primary View."""

    sheet_evidence_id: str
    sheet_ref: str
    view_ref: str
    drawing_number: str
    title: str
    view_type: str
    coordinate_frame_ref: str
    scope_bbox_ref: str
    occurrence_count: int
    unique_source_record_count: int
    object_type_counts: Mapping[str, int]
    dxf_type_counts: Mapping[str, int]
    key_text_refs: List[KeyTextReference]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "SheetViewEvidence",
            "sheet_evidence_id": self.sheet_evidence_id,
            "sheet_ref": self.sheet_ref,
            "view_ref": self.view_ref,
            "drawing_number": self.drawing_number,
            "title": self.title,
            "view_type": self.view_type,
            "coordinate_frame_ref": self.coordinate_frame_ref,
            "scope_bbox_ref": self.scope_bbox_ref,
            "occurrence_count": self.occurrence_count,
            "unique_source_record_count": self.unique_source_record_count,
            "object_type_counts": dict(self.object_type_counts),
            "dxf_type_counts": dict(self.dxf_type_counts),
            "key_text_refs": [reference.to_dict() for reference in self.key_text_refs],
        }


@dataclass(frozen=True)
class EvidenceRelation:
    """Reference-only membership edge for one occurrence inside one View bbox."""

    evidence_relation_id: str
    sheet_ref: str
    view_ref: str
    source_record_id: str
    occurrence_id: str
    cad_object_ref: str
    object_type: str
    dxf_type: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "relation_type": "occurrence_within_view_bbox",
            **asdict(self),
        }
