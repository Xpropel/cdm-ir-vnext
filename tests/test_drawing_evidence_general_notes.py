"""review.drawing_evidence_for_plan serves general notes (``note.general``) only when filters.properties names them."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from cdm_ir.capabilities.catalog import DRAWING_EVIDENCE_FOR_PLAN_INPUT
from cdm_ir.capabilities.review_tools import review_executors
from cdm_ir.disciplines.structure.extractors.contracts import make_candidate, make_source, make_subject
from cdm_ir.disciplines.structure.extractors.general_rules import GENERAL_NOTE_PROPERTY
from cdm_ir.kernel import RecordScope
from cdm_ir.vnext.ports import build_capability_registry

PROJECT_REF = "project:general-notes"
ENTRY_ID = "inbox:reference:feedfacefeedface"
GRADE = "material.concrete.grade"


class GroundRows:
    def __init__(self, records: list[dict]) -> None:
        self.records = {row["record_id"]: row for row in records}

    def get(self, record_id: str):
        row = self.records.get(record_id)
        return json.loads(json.dumps(row)) if row is not None else None

    def get_many(self, record_ids):
        return [self.get(item) for item in record_ids]

    def query(self, *, fact_kinds=(), project_ref=None, limit=100, **_ignored):
        rows = [
            self.get(key) for key, row in self.records.items()
            if row["fact_kind"] in fact_kinds
            and (project_ref is None or row["scope"].get("project_ref") == project_ref)
        ]
        return rows[:limit]


def published(i: int, property_name: str, drawing: str) -> dict:
    record_id = f"ground.structure-extraction-candidate:{i:032d}@1"
    note = property_name == GENERAL_NOTE_PROPERTY
    candidate = make_candidate(
        "structure_general_rules", record_kind="rule", subject=make_subject("beam"),
        property_name=property_name, value=None if note else "C35",
        raw_text=f"{i}.梁的说明条文" if note else f"{i}.梁混凝土强度等级C35",
        source=make_source(
            drawing_id=f"sheet:{drawing}", drawing_number=drawing, source_refs=[record_id],
            handle=f"{0xB000 + i:X}",
        ),
        unresolved=["note_property_not_recognised"] if note else (),
    )
    return {
        "record_id": record_id, "stable_key": record_id.rsplit("@", 1)[0], "revision": 1,
        "fact_kind": "structure_extraction_candidate",
        "scope": {"project_ref": PROJECT_REF, "drawing_ref": drawing},
        "value": {"candidate": candidate, "publication_status": "active"},
    }


class GeneralNotesTests(unittest.TestCase):
    def setUp(self) -> None:
        plan = {
            "record_id": "ground.plan-doc:general-notes@1", "stable_key": "ground.plan-doc:general-notes",
            "revision": 1, "fact_kind": "plan_doc", "scope": {"project_ref": PROJECT_REF},
            "value": {"inbox_entry_id": ENTRY_ID, "title": "方案", "section_count": 1, "paragraph_count": 1},
        }
        self.index = GroundRows([
            plan,
            published(1, GRADE, "84944"), published(2, GRADE, "6D8D4"),
            published(3, GENERAL_NOTE_PROPERTY, "84944"), published(4, GENERAL_NOTE_PROPERTY, "84944"),
            published(5, GENERAL_NOTE_PROPERTY, "6D8D4"),
        ])
        self.evidence = review_executors(self.index)["review.drawing_evidence_for_plan"]

    def call(self, **filters) -> dict:
        context = SimpleNamespace(
            scope=RecordScope(project_ref=PROJECT_REF), index=self.index, session_ref="session:notes", action=None,
        )
        return self.evidence({"inbox_entry_id": ENTRY_ID, "filters": filters}, context)

    def properties(self, output: dict) -> list[str]:
        return sorted(card["property"] for card in output["data"]["drawing_evidence"])

    def test_general_notes_are_held_back_by_default(self) -> None:
        output = self.call()
        self.assertEqual(self.properties(output), [GRADE, GRADE])
        self.assertEqual(output["counts"]["total"], 2)
        counts = output["data"]["source_counts"]
        self.assertEqual((counts["general_notes_total"], counts["general_notes_withheld"]), (3, 3))
        self.assertIn(f"另有通则 3 条未返回（filters.properties 写 {GENERAL_NOTE_PROPERTY} 才返回）。", output["summary"])

    def test_withheld_count_follows_the_other_filters(self) -> None:
        output = self.call(drawing_numbers=["84944"])
        self.assertEqual(self.properties(output), [GRADE])
        self.assertEqual(output["data"]["source_counts"]["general_notes_withheld"], 2)

    def test_named_general_notes_are_served(self) -> None:
        notes = self.call(properties=[GENERAL_NOTE_PROPERTY])
        self.assertEqual(self.properties(notes), [GENERAL_NOTE_PROPERTY] * 3)
        self.assertEqual(notes["data"]["source_counts"]["general_notes_withheld"], 0)
        self.assertNotIn("另有通则", notes["summary"])
        both = self.call(properties=[GENERAL_NOTE_PROPERTY, GRADE])
        self.assertEqual(len(both["data"]["drawing_evidence"]), 5)
        grades = self.call(properties=[GRADE])
        self.assertEqual(self.properties(grades), [GRADE, GRADE])
        self.assertEqual(grades["data"]["source_counts"]["general_notes_withheld"], 0)

    def test_the_tool_says_how_to_ask_for_them(self) -> None:
        spec, _executor = build_capability_registry(None).resolve("review.drawing_evidence_for_plan", "1.0.0")
        self.assertIn("filters.properties 写 note.general 才返回", spec.purpose)
        self.assertIn("ground.search_text", spec.purpose)
        filters = DRAWING_EVIDENCE_FOR_PLAN_INPUT["properties"]["filters"]["properties"]
        self.assertIn(GENERAL_NOTE_PROPERTY, filters["properties"]["description"])


if __name__ == "__main__":
    unittest.main()
