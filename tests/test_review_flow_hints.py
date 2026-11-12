"""Next hints review tools give for what they leave out: the same call again on the drawings their warning
names (paging dropped, DRAWING_IDS_MAX drawings a call, the drawings with the most first), and the wall tool on
the project's wall sheets where the plan or the drawings speak of walls.

Run::
    python -m unittest tests.test_review_flow_hints -v
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from cdm_ir.capabilities import requirement_plan_tools, review_tools, wall_hints
from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_MAX,
    ELSEWHERE_HINTS,
    HINTED_PAGE_BUDGET,
    elsewhere_hints,
    prepend_hints,
)
from cdm_ir.capabilities.envelope import HINT_LIMIT, host_rendered_bytes
from cdm_ir.capabilities.requirement_plan_tools import REQUIREMENTS_AGAINST_PLAN_ID
from cdm_ir.disciplines.structure.extractors.contracts import make_candidate, make_source, make_subject
from cdm_ir.kernel import RecordScope
from cdm_ir.review.evidence_boxes import DrawingInfo, formal_number_key
from tests.test_drawing_evidence_general_notes import PLAN, PROJECT_REF, SHEETS, GroundRows
from tests.test_drawing_evidence_general_notes import ENTRY_ID as EVIDENCE_ENTRY
from tests.test_requirements_against_plan import ENTRY_ID, note, plan_docx, run_tool


def info(drawing: str, number: str, title: str = "") -> DrawingInfo:
    return DrawingInfo(drawing, title or f"图{number}", number, (number, formal_number_key(number)))


CATALOG = {drawing: info(drawing, f"{n:02d}/12") for n, drawing in enumerate((f"S{n}" for n in range(1, 13)), 1)}
WALL_HINT = {"tool": wall_hints.WALL_TOOL, "why": "墙", "args": {"drawing_ids": ["W1"]}}


class ElsewhereHintTests(unittest.TestCase):
    def test_the_same_call_on_the_drawings_named_with_the_most_first(self) -> None:
        args = {"inbox_entry_id": "e", "topic": "t", "drawing_ids": ["S9"], "offset": 12,
                "filters": {"properties": ["p"], "offset": 3}}
        (hint,) = elsewhere_hints({"S3": 2, "S1": 5, "S2": 2}, CATALOG, tool="review.x", args=args, what="本主题的图纸要求")
        self.assertEqual(hint["tool"], "review.x")
        self.assertEqual(hint["args"], {"inbox_entry_id": "e", "topic": "t", "filters": {"properties": ["p"]},
                                        "drawing_ids": ["S1", "S2", "S3"]})
        self.assertIn("本主题的图纸要求还在01/12（5 条）、02/12（2 条）、03/12（2 条）", hint["why"])
        self.assertIn("同样参数、drawing_ids 换这几张再调一次", hint["why"])
        self.assertEqual(args["drawing_ids"], ["S9"])  # the call's own arguments are left as they were

    def test_drawings_by_their_catalog_id_five_a_call_at_most_two_calls(self) -> None:
        found = {f"{n:02d}/12": 1 for n in range(1, 13)}
        hints = elsewhere_hints(found, CATALOG, tool="ground.query", args={"text": "C35"}, what="命中")
        self.assertEqual(len(hints), ELSEWHERE_HINTS)
        self.assertEqual([hint["args"]["drawing_ids"] for hint in hints],
                         [[f"S{n}" for n in range(1, 6)], [f"S{n}" for n in range(6, 11)]])
        self.assertTrue(all(len(hint["args"]["drawing_ids"]) <= DRAWING_IDS_MAX for hint in hints))
        self.assertEqual({hint["args"]["text"] for hint in hints}, {"C35"})

    def test_nothing_elsewhere_gives_no_hint(self) -> None:
        for found in ({}, {"S1": 0}, {"": 3}):
            self.assertEqual(elsewhere_hints(found, CATALOG, tool="t", args={}, what="w"), [])

    def test_hints_go_first_within_the_limit(self) -> None:
        envelope = {"next_hints": [{"tool": "own.a"}, {"tool": "own.b"}]}
        prepend_hints(envelope, [{"tool": "more.1"}, {"tool": "more.2"}])
        self.assertEqual([hint["tool"] for hint in envelope["next_hints"]], ["more.1", "more.2", "own.a"][:HINT_LIMIT])
        self.assertEqual(prepend_hints({"next_hints": []}, []), {"next_hints": []})

    def test_hints_that_would_take_the_page_over_its_budget_are_left_out(self) -> None:
        hint = {"tool": "more", "why": "x" * 300}
        page = {"data": {"text": ""}, "next_hints": [{"tool": "own"}]}
        page["data"]["text"] = "y" * (HINTED_PAGE_BUDGET - host_rendered_bytes(page) - host_rendered_bytes(hint) - 100)
        prepend_hints(page, [hint, {**hint, "tool": "more.2"}])
        self.assertEqual([item["tool"] for item in page["next_hints"]], ["more", "own"])
        self.assertLessEqual(host_rendered_bytes(page), HINTED_PAGE_BUDGET)
        page["data"]["text"] += "y" * 400
        page["next_hints"] = [{"tool": "own"}]
        self.assertEqual(prepend_hints(page, [hint])["next_hints"], [{"tool": "own"}])


class RequirementHintTests(unittest.TestCase):
    def test_requirements_on_other_drawings_come_with_the_same_topic_call(self) -> None:
        records = [note(1, "柱混凝土强度等级为C40。"), note(2, "梁混凝土强度等级为C35。", "D2")]
        result = run_tool({"topic": "concrete_grade", "drawing_ids": ["D1"]}, records=records,
                          plan=plan_docx("柱混凝土强度等级为C40。"))
        self.assertTrue(any("02/20" in warning for warning in result["warnings"]), result["warnings"])
        hint = result["next_hints"][0]
        self.assertEqual((hint["tool"], hint["args"]),
                         (REQUIREMENTS_AGAINST_PLAN_ID, {"inbox_entry_id": ENTRY_ID, "topic": "concrete_grade", "drawing_ids": ["D2"]}))
        alone = run_tool({"topic": "concrete_grade", "drawing_ids": ["D1"]}, records=records[:1], plan=plan_docx())
        self.assertNotIn(REQUIREMENTS_AGAINST_PLAN_ID, [hint["tool"] for hint in alone["next_hints"]])

    def test_walls_in_the_plan_or_the_requirements_point_at_the_wall_tool(self) -> None:
        with mock.patch.object(requirement_plan_tools, "wall_hints", return_value=[WALL_HINT]) as hinted:
            result = run_tool({"topic": "concrete_cover"}, drawing=("墙保护层厚度为15mm。",),
                              plan=plan_docx("剪力墙钢筋保护层厚度为15mm。"))
        self.assertIn(WALL_HINT, result["next_hints"])
        said = hinted.call_args.kwargs["said"]
        self.assertTrue(said.startswith("方案「") and "剪力墙的保护层厚度" in said, said)
        with mock.patch.object(requirement_plan_tools, "wall_hints", return_value=[WALL_HINT]) as hinted:
            result = run_tool({"topic": "concrete_cover"}, drawing=("剪力墙保护层厚度为15mm。",), plan=plan_docx())
        self.assertEqual(hinted.call_args.kwargs["said"], "图纸对剪力墙有本主题要求")
        with mock.patch.object(requirement_plan_tools, "wall_hints", return_value=[WALL_HINT]) as hinted:
            result = run_tool({"topic": "concrete_cover"}, drawing=("梁保护层厚度为25mm。",),
                              plan=plan_docx("梁钢筋保护层厚度为25mm。"))
        hinted.assert_not_called()
        self.assertNotIn(WALL_HINT, result["next_hints"])


class WallHintTests(unittest.TestCase):
    CATALOG = {"W1": info("W1", "05/12"), "W2": info("W2", "07/12"), "W3": info("W3", "08/12")}

    def hints(self, titled: tuple[str, ...], drawn: tuple[str, ...]) -> list[dict]:
        with mock.patch.object(wall_hints, "wall_sheets", return_value=(titled, drawn)), \
                mock.patch.object(wall_hints, "drawing_catalog", return_value=self.CATALOG):
            return wall_hints.wall_hints("/outputs", said="方案写了墙")

    def test_sheets_titled_as_walls_first_and_the_others_named(self) -> None:
        (hint,) = self.hints(("W2",), ("W1", "W3"))
        self.assertEqual((hint["tool"], hint["args"]), (wall_hints.WALL_TOOL, {"drawing_ids": ["W2"]}))
        self.assertTrue(hint["why"].startswith("方案写了墙：07/12 画有本工程的剪力墙"), hint["why"])
        self.assertIn("其余画墙的图 05/12、08/12 需要时再分批调", hint["why"])

    def test_without_titled_sheets_the_drawn_ones_and_without_any_none(self) -> None:
        (hint,) = self.hints((), ("W1", "W3"))
        self.assertEqual(hint["args"], {"drawing_ids": ["W1", "W3"]})
        self.assertNotIn("其余", hint["why"])
        self.assertEqual(self.hints((), ()), [])
        self.assertEqual(wall_hints.wall_hints(None, said="x"), [])

    def test_wall_classes(self) -> None:
        self.assertTrue(all(map(wall_hints.wall_class, ("wall", "basement_wall", "wall_opening"))))
        self.assertFalse(any(map(wall_hints.wall_class, ("beam", "slab", None, ""))))


def wall_card(i: int, drawing: str) -> dict:
    record_id = f"ground.structure-extraction-candidate:{i:032d}@1"
    candidate = make_candidate(
        "structure_general_rules", record_kind="rule", subject=make_subject("basement_wall"),
        property_name="durability.concrete_cover", value="50mm", raw_text="地下室外墙迎水面保护层厚度50mm",
        source=make_source(
            drawing_id=f"sheet:{drawing}", drawing_number=drawing, source_refs=[record_id],
            handle=f"{0xC000 + i:X}", locator={"title_block_drawing_number": SHEETS[drawing]},
        ),
    )
    return {
        "record_id": record_id, "stable_key": record_id.rsplit("@", 1)[0], "revision": 1,
        "fact_kind": "structure_extraction_candidate", "scope": {"project_ref": PROJECT_REF, "drawing_ref": drawing},
        "value": {"candidate": candidate, "publication_status": "active"},
    }


class EvidenceHintTests(unittest.TestCase):
    def call(self, records: list[dict], drawing_ids: list[str], **filters) -> dict:
        index = GroundRows([PLAN, *records])
        execute = review_tools.review_executors(index)["review.drawing_evidence_for_plan"]
        context = SimpleNamespace(scope=RecordScope(project_ref=PROJECT_REF), index=index, session_ref="s", action=None)
        return execute({"inbox_entry_id": EVIDENCE_ENTRY, "drawing_ids": drawing_ids, "filters": filters}, context)

    def test_cards_on_other_drawings_and_walls_on_the_page(self) -> None:
        records = [wall_card(1, "84944"), wall_card(2, "6D8D4")]
        with mock.patch.object(review_tools, "wall_hints", return_value=[WALL_HINT]) as hinted:
            output = self.call(records, ["84944"], properties=["durability.concrete_cover"], offset=0)
        same, wall = output["next_hints"][:2]
        self.assertEqual(same["tool"], "review.drawing_evidence_for_plan")
        self.assertEqual(same["args"], {"inbox_entry_id": EVIDENCE_ENTRY, "drawing_ids": ["6D8D4"],
                                        "filters": {"properties": ["durability.concrete_cover"]}})
        self.assertEqual(wall, WALL_HINT)
        self.assertIn("basement_wall", hinted.call_args.kwargs["said"])
        with mock.patch.object(review_tools, "wall_hints", return_value=[WALL_HINT]) as hinted:
            output = self.call(records[:1], ["84944"], properties=["durability.concrete_cover"])
        self.assertEqual(output["next_hints"][0], WALL_HINT)


if __name__ == "__main__":
    unittest.main()
