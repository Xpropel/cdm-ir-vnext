"""Compact LLM-facing cards that reference, rather than expand, project data."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, ClassVar, Mapping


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
class CompactCard:
    object_type: ClassVar[str] = "CompactCard"
    card_id: str
    subject_ref: str
    title: str
    summary: str
    facts: Mapping[str, Any]
    relation_refs: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    information_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            self.object_type,
            self.card_id,
            {
                "card_id": self.card_id,
                "subject_ref": self.subject_ref,
                "title": self.title,
                "summary": self.summary,
                "facts": dict(self.facts),
                "relation_refs": list(self.relation_refs),
                "evidence_refs": list(self.evidence_refs),
                "information_status": self.information_status,
            },
        )


@dataclass(frozen=True, slots=True)
class ProjectCard(CompactCard):
    object_type: ClassVar[str] = "ProjectCard"


@dataclass(frozen=True, slots=True)
class SheetCard(CompactCard):
    object_type: ClassVar[str] = "SheetCard"


@dataclass(frozen=True, slots=True)
class ViewCard(CompactCard):
    object_type: ClassVar[str] = "ViewCard"


@dataclass(frozen=True, slots=True)
class RegionCard(CompactCard):
    object_type: ClassVar[str] = "RegionCard"


@dataclass(frozen=True, slots=True)
class TableCard(CompactCard):
    object_type: ClassVar[str] = "TableCard"


@dataclass(frozen=True, slots=True)
class ColumnObjectCard(CompactCard):
    object_type: ClassVar[str] = "ColumnObjectCard"


@dataclass(frozen=True, slots=True)
class BeamObjectCard(CompactCard):
    object_type: ClassVar[str] = "BeamObjectCard"


@dataclass(frozen=True, slots=True)
class SlabObjectCard(CompactCard):
    object_type: ClassVar[str] = "SlabObjectCard"


@dataclass(frozen=True, slots=True)
class PileObjectCard(CompactCard):
    object_type: ClassVar[str] = "PileObjectCard"


@dataclass(frozen=True, slots=True)
class PileCapObjectCard(CompactCard):
    object_type: ClassVar[str] = "PileCapObjectCard"


@dataclass(frozen=True, slots=True)
class WallObjectCard(CompactCard):
    object_type: ClassVar[str] = "WallObjectCard"


@dataclass(frozen=True, slots=True)
class DoorObjectCard(CompactCard):
    object_type: ClassVar[str] = "DoorObjectCard"


@dataclass(frozen=True, slots=True)
class WindowObjectCard(CompactCard):
    object_type: ClassVar[str] = "WindowObjectCard"


@dataclass(frozen=True, slots=True)
class QueryPlan:
    query_plan_id: str
    question: str
    query_type: str
    filters: Mapping[str, Any]
    selected_card_refs: tuple[str, ...]
    include_evidence: bool
    max_evidence: int

    def to_record(self) -> dict[str, Any]:
        return _record(
            "QueryPlan",
            self.query_plan_id,
            {
                "query_plan_id": self.query_plan_id,
                "question": self.question,
                "query_type": self.query_type,
                "filters": dict(self.filters),
                "selected_card_refs": list(self.selected_card_refs),
                "include_evidence": self.include_evidence,
                "max_evidence": self.max_evidence,
            },
        )


@dataclass(frozen=True, slots=True)
class ContextPack:
    context_pack_id: str
    question: str
    query_plan: Mapping[str, Any]
    cards: tuple[Mapping[str, Any], ...]
    evidence: tuple[Mapping[str, Any], ...]
    omitted: Mapping[str, int]
    information_status: str

    def to_record(self) -> dict[str, Any]:
        return _record(
            "ContextPack",
            self.context_pack_id,
            {
                "context_pack_id": self.context_pack_id,
                "question": self.question,
                "query_plan": dict(self.query_plan),
                "cards": [dict(item) for item in self.cards],
                "evidence": [dict(item) for item in self.evidence],
                "omitted": dict(self.omitted),
                "information_status": self.information_status,
            },
        )
