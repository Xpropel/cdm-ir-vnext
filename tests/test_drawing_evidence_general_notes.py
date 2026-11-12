"""review.drawing_evidence_for_plan and general notes (``note.general``): a property group's pages
bring the notes of its topics, a drawing's pages all of its notes, at most five a page after the
decidable cards; filters.properties naming note.general serves only notes."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from cdm_ir.capabilities.catalog import DRAWING_EVIDENCE_FOR_PLAN_INPUT
from cdm_ir.capabilities.review_tools import (
    ALL_NOTE_TOPICS,
    PROPERTY_NOTE_TOPICS,
    RELATED_NOTES_PER_PAGE,
    review_executors,
)
from cdm_ir.disciplines.structure.extractors.contracts import make_candidate, make_source, make_subject
from cdm_ir.disciplines.structure.extractors.general_rules import GENERAL_NOTE_PROPERTY
from cdm_ir.kernel import RecordScope
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint
from cdm_ir.vnext.ports import build_capability_registry

PROJECT_REF = "project:general-notes"
ENTRY_ID = "inbox:reference:feedfacefeedface"
GRADE = "material.concrete.grade"
SHEETS = {"84944": "01/33", "6D8D4": "06/33"}
BOTH = ("84944", "6D8D4")
REVIEW_FLOW_PROPERTIES = (
    GRADE, "durability.impermeability_grade", "waterproof_concrete_required", "material.concrete_type",
    "durability.concrete_cover", "post_cast_strip_type", "post_cast_strip_earliest_closure_time",
    "construction_joint_presence", "detail_reference", "concrete_admixture",
)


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


def published(i: int, property_name: str, drawing: str, text: str = "") -> dict:
    record_id = f"ground.structure-extraction-candidate:{i:032d}@1"
    note = property_name == GENERAL_NOTE_PROPERTY
    candidate = make_candidate(
        "structure_general_rules", record_kind="rule", subject=make_subject("beam"),
        property_name=property_name, value=None if note else "C35",
        raw_text=text or (f"{i}.梁的说明条文" if note else f"{i}.梁混凝土强度等级C35"),
        source=make_source(
            drawing_id=f"sheet:{drawing}", drawing_number=drawing, source_refs=[record_id],
            handle=f"{0xB000 + i:X}", locator={"title_block_drawing_number": SHEETS[drawing]},
        ),
        unresolved=["note_property_not_recognised"] if note else (),
    )
    return {
        "record_id": record_id, "stable_key": record_id.rsplit("@", 1)[0], "revision": 1,
        "fact_kind": "structure_extraction_candidate",
        "scope": {"project_ref": PROJECT_REF, "drawing_ref": drawing},
        "value": {"candidate": candidate, "publication_status": "active"},
    }


def note(i: int, drawing: str, text: str = "") -> dict:
    return published(i, GENERAL_NOTE_PROPERTY, drawing, text)


PLAN = {
    "record_id": "ground.plan-doc:general-notes@1", "stable_key": "ground.plan-doc:general-notes",
    "revision": 1, "fact_kind": "plan_doc", "scope": {"project_ref": PROJECT_REF},
    "value": {"inbox_entry_id": ENTRY_ID, "title": "方案", "section_count": 1, "paragraph_count": 1},
}
# Handle B000 + i. 01/33 (84944) comes before 06/33 (6D8D4) although its id sorts after.
NOTES = [
    note(3, "84944"),
    note(4, "84944", "1.本工程地下室中,如有变电所及配电间,则其防水等级为一级;"),
    note(5, "84944", "12.大体积混凝土的判定,当地下室底板厚度大于1000mm时"),
    note(6, "6D8D4", "(3)水灰比按试配确定."),
    note(7, "6D8D4", "(2)砂率宜为35%~40%,泵送时可增至45%."),
    note(8, "84944", "(4)水灰比不得大于0.5."),
    note(9, "84944", "(5)坍落度控制在180mm以内."),
]


class GeneralNotesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.use([PLAN, published(1, GRADE, "84944"), published(2, GRADE, "6D8D4"), *NOTES])

    def use(self, records: list[dict]) -> None:
        self.index = GroundRows(records)
        self.evidence = review_executors(self.index)["review.drawing_evidence_for_plan"]

    def call(self, drawing_ids=BOTH, **filters) -> dict:
        context = SimpleNamespace(
            scope=RecordScope(project_ref=PROJECT_REF), index=self.index, session_ref="session:notes", action=None,
        )
        return self.evidence({"inbox_entry_id": ENTRY_ID, "drawing_ids": list(drawing_ids), "filters": filters}, context)

    @staticmethod
    def handles(output: dict) -> list[str]:
        return [card["source"]["handle"] for card in output["data"]["drawing_evidence"]]

    def test_without_properties_the_named_drawings_bring_all_their_notes_after_the_cards(self) -> None:
        output = self.call()
        self.assertEqual(self.handles(output), ["B001", "B002", "B004", "B008", "B005", "B009", "B003", "B007", "B006"])
        self.assertEqual(output["counts"]["total"], 9)
        counts = output["data"]["source_counts"]
        self.assertEqual(
            (counts["general_notes_total"], counts["general_notes_related"], counts["general_notes_withheld"]),
            (7, 7, 0),
        )
        self.assertEqual(output["data"]["related_general_notes"]["selected_by"], "drawing_ids")
        self.assertNotIn("另有通则", output["summary"])
        self.assertEqual(output["warnings"], [])

    def test_a_property_group_brings_the_notes_of_its_topics(self) -> None:
        grades = self.call(properties=[GRADE])
        self.assertEqual(sorted(self.handles(grades)[:2]), ["B001", "B002"])
        self.assertEqual(self.handles(grades)[2:], ["B005"])
        self.assertEqual(grades["data"]["related_general_notes"], {
            "selected_by": "property_topics", "topics": ["大体积与温控"],
            "per_page_max": RELATED_NOTES_PER_PAGE, "on_this_page": 1, "on_later_pages": 0,
        })
        counts = grades["data"]["source_counts"]
        self.assertEqual((counts["general_notes_related"], counts["general_notes_withheld"]), (1, 6))
        self.assertIn("本轮返回 3 条（含相关通则 1 条）", grades["summary"])
        self.assertIn("另有通则 6 条与所选属性的主题无关，未返回：去掉 filters.properties 时带上所给图的全部通则", " ".join(grades["warnings"]))

        waterproof = self.call(properties=["waterproof_concrete_required"])
        self.assertEqual(self.handles(waterproof), ["B004", "B008", "B009", "B007", "B006"])
        self.assertEqual(self.handles(self.call(drawing_ids=["84944"], properties=["waterproof_concrete_required"])), ["B004", "B008", "B009"])
        self.assertEqual(waterproof["data"]["related_general_notes"]["topics"], ["防水等级与抗渗", "配合比与坍落度"])
        self.assertEqual(self.handles(self.call(properties=["durability.impermeability_grade"])), ["B004"])

        unrelated = self.call(properties=["foundation_dimensions"])
        self.assertEqual(unrelated["status"], "empty")
        self.assertEqual(unrelated["data"]["source_counts"]["general_notes_withheld"], 7)

    def test_a_drawing_brings_all_of_its_notes_after_its_cards(self) -> None:
        output = self.call(drawing_ids=["84944"])
        self.assertEqual(self.handles(output), ["B001", "B004", "B008", "B005", "B009", "B003"])
        self.assertEqual(output["data"]["related_general_notes"]["selected_by"], "drawing_ids")
        self.assertNotIn("topics", output["data"]["related_general_notes"])
        self.assertEqual(output["data"]["source_counts"]["general_notes_withheld"], 0)
        self.assertEqual(output["warnings"], ["另有 1 条图纸证据因不在所给图纸上未列出（在 06/33），需要时把这些图传进来再查（每次最多 5 张）。"])

    def test_named_notes_come_by_topic_word_then_sheet_and_handle(self) -> None:
        notes = self.call(properties=[GENERAL_NOTE_PROPERTY])
        # Topics take turns (waterproofing, mix, mass concrete), then the mix words do (water-cement
        # ratio, sand ratio, slump, the second water-cement note); notes of no topic come last. Two
        # named drawings keep that order within each, 01/33 first.
        self.assertEqual(self.handles(notes), ["B004", "B008", "B005", "B009", "B003", "B007", "B006"])
        self.assertEqual(self.handles(self.call(drawing_ids=["84944"], properties=[GENERAL_NOTE_PROPERTY])), ["B004", "B008", "B005", "B009", "B003"])
        self.assertEqual(notes["data"]["source_counts"]["general_notes_withheld"], 0)
        self.assertNotIn("related_general_notes", notes["data"])
        self.assertNotIn("另有通则", notes["summary"])
        both = self.call(properties=[GENERAL_NOTE_PROPERTY, GRADE])
        self.assertEqual(self.handles(both), ["B001", "B004", "B008", "B005", "B009", "B003", "B002", "B007", "B006"])

    def test_related_notes_take_at_most_five_places_a_page_after_the_cards(self) -> None:
        cards = [published(100 + i, GRADE, "84944") for i in range(32)]
        notes = [note(200 + i, "6D8D4", f"{i}.大体积混凝土温差不大于25度") for i in range(12)]
        self.use([PLAN, *cards, *notes])
        pages, offset = [], 0
        while offset is not None:
            output = self.call(properties=[GRADE], offset=offset)
            pages.append(output)
            offset = output["data"]["page"]["next_offset"]
        kinds = [[card["property"] for card in page["data"]["drawing_evidence"]] for page in pages]
        self.assertEqual([len(page) for page in kinds], [20, 20, 4])
        for page in kinds:
            self.assertLessEqual(page.count(GENERAL_NOTE_PROPERTY), RELATED_NOTES_PER_PAGE)
            self.assertEqual(page, sorted(page, key=lambda item: item == GENERAL_NOTE_PROPERTY))
        self.assertEqual([page.count(GENERAL_NOTE_PROPERTY) for page in kinds], [5, 5, 2])
        self.assertEqual(pages[0]["counts"]["total"], 44)
        self.assertIn("另有相关通则 7 条在后续页，按 data.page.next_offset 翻页取。", pages[0]["summary"])
        self.assertEqual(pages[-1]["data"]["related_general_notes"]["on_later_pages"], 0)

        # Fewer notes than a page's share: the page takes more cards and still ends with its notes.
        self.use([PLAN, *cards[:20], *notes[:3]])
        first = self.call(properties=[GRADE])
        kinds = [card["property"] for card in first["data"]["drawing_evidence"]]
        self.assertEqual(kinds, [GRADE] * 17 + [GENERAL_NOTE_PROPERTY] * 3)
        rest = self.call(properties=[GRADE], offset=first["data"]["page"]["next_offset"])
        self.assertEqual([card["property"] for card in rest["data"]["drawing_evidence"]], [GRADE] * 3)

    def test_every_property_group_of_the_review_flow_has_note_topics(self) -> None:
        flow = load_l2_hint("review.full_plan_against_drawings")
        groups = flow[flow.index("\n3) "):flow.index("\n4) ")]
        for name in REVIEW_FLOW_PROPERTIES:
            with self.subTest(name):
                self.assertIn(name, groups)
                self.assertTrue(PROPERTY_NOTE_TOPICS.get(name))
        for topics in PROPERTY_NOTE_TOPICS.values():
            self.assertLessEqual(set(topics), set(ALL_NOTE_TOPICS))

    def test_the_tool_says_how_notes_come_along(self) -> None:
        spec, _executor = build_capability_registry(None).resolve("review.drawing_evidence_for_plan", "1.0.0")
        self.assertIn("按属性组筛时随页带上主题相关的通则", spec.purpose)
        self.assertIn(f"可判卡片翻完前每页至多 {RELATED_NOTES_PER_PAGE} 条、排在可判卡片之后", spec.purpose)
        self.assertIn("filters.properties 写 note.general 只看通则", spec.purpose)
        self.assertIn("ground.search_text", spec.purpose)
        filters = DRAWING_EVIDENCE_FOR_PLAN_INPUT["properties"]["filters"]["properties"]
        self.assertIn(GENERAL_NOTE_PROPERTY, filters["properties"]["description"])
        self.assertIn("主题相关的通则", filters["properties"]["description"])
        hint = load_l2_hint("review.drawing_evidence_for_plan")
        for named in ("data.related_general_notes", "general_notes_withheld", "不传 filters.properties 时带上所给图上的全部通则"):
            self.assertIn(named, hint)


if __name__ == "__main__":
    unittest.main()
