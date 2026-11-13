"""review.findings.record's accept_pending (unittest, an in-memory plan, drawing notes and compiled sheets).

A pending item of review.findings.pending is recorded by its key: the finding carries the item's category,
severity, anchor and evidence, a title and reason worded from the item without field names, and passes the
record tool's checks; the list then leaves it out. Keys hold across pages and filters. An item left to a
reader is recorded by its key with the caller's reason; without one, unknown keys, an item without an
anchor, one recorded already and a session without a list are turned away in Chinese; keys mix with
written findings in one call; after written findings the record tool names the keys still to record; the
caller's title, severity and reason replace the generated ones.

Run::
    python -m unittest tests.test_accept_pending -v
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from cdm_ir.capabilities import findings_pending_tools
from cdm_ir.capabilities.findings_pending_tools import (
    ACCEPT_SOURCE,
    MEMBER_AGAINST_PLAN_ID,
    OVERVIEW_ID,
    _Item,
    _Terms,
    accepted,
    make_findings_pending_executor,
)
from cdm_ir.capabilities.review_findings_tools import (
    REVIEW_FINDINGS_RECORD_INPUT,
    make_findings_record_executor,
)
from cdm_ir.plan.inbox import MemoryPlanInbox
from cdm_ir.review.findings_store import ReviewFindingsStore
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint
from tests.test_findings_pending import (
    ENTRY_ID,
    GROUND,
    LONGER,
    PLAN,
    PROJECT_REF,
    SCOPE,
    SHEETS,
    GroundRows,
    Reads,
    inbox_document,
    plan_docx,
)

KEY = re.compile(r"P[0-9A-HJKMNP-TV-Z]{5,}")
FIELD_NAME = re.compile(r"[a-z]+_[a-z_]+|verdict|record_as")
# The drawing notes under CAD handles (hexadecimal), as compiled sheets have them.
NOTES = json.loads(re.sub(r'"H([1-4])"', r'"1A\1"', json.dumps(GROUND)))
HANDLES = {"D1": ("1A1", "1A2"), "D2": ("1A3", "1A4"), "D3": ("A1", "A2", "A3")}


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def build_outputs(root: Path) -> Path:
    """Compiler outputs for the three sheets the drawing notes sit on: title-block numbers and a box for
    every handle the notes and the slab cite."""

    outputs = root / "outputs" / "accept-pending"
    (outputs / "sheet-packages").mkdir(parents=True)
    write_jsonl(outputs / "documents" / "sheet_contexts.jsonl", [
        {"drawing_number": drawing, "title_block_drawing_number": number, "original_title": f"结构设计总说明（{number}）"}
        for drawing, number in SHEETS.items()
    ])
    view = outputs / "presenter-view"
    (view / "sheets").mkdir(parents=True)
    (view / "manifest.json").write_text(json.dumps({"sheets": [{"drawing_number": drawing} for drawing in SHEETS]}))
    for place, (drawing, handles) in enumerate(HANDLES.items()):
        sheet = view / "sheets" / drawing
        sheet.mkdir()
        left = place * 2000
        (sheet / "index.json").write_text(json.dumps({"frame_bbox": [left, 0, left + 1000, 700]}))
        write_jsonl(sheet / "entities.jsonl", [
            {"handle": handle, "bbox": [left + 100 + 50 * slot, 200, left + 140 + 50 * slot, 210]}
            for slot, handle in enumerate(handles)
        ])
    return outputs


class AcceptPendingTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = ReviewFindingsStore(self.root / "review" / "findings.jsonl", project_ref=PROJECT_REF)
        self.outputs = build_outputs(self.root)
        self.inbox = MemoryPlanInbox([inbox_document(plan_docx(*PLAN))])
        self.session = f"accept-{self.id()}"

    def context(self, session: str | None = None) -> SimpleNamespace:
        return SimpleNamespace(scope=SCOPE, index=None, session_ref=session or self.session, action=None)

    def pending(self, **parameters) -> dict:
        execute = make_findings_pending_executor(
            findings_store=self.store, plan_inbox=self.inbox, compiler_outputs_dir=self.outputs,
            bound_index=GroundRows(NOTES), image_reads=Reads(),
        )
        result = execute({"inbox_entry_id": ENTRY_ID, "drawing_ids": list(SHEETS), **parameters}, self.context())
        self.assertIn(result["status"], ("ok", "truncated"), result)
        return result

    def record(self, session: str | None = None, **parameters) -> dict:
        execute = make_findings_record_executor(
            findings_store=self.store, plan_inbox=self.inbox, compiler_outputs_dir=self.outputs,
            bound_index=GroundRows(NOTES),
        )
        return execute({"inbox_entry_id": ENTRY_ID, **parameters}, self.context(session))

    def keys(self, result: dict) -> dict[str, str]:
        return {item["ref"]: item["key"] for item in result["data"]["pending"]}

    def stored(self) -> list[dict]:
        return self.store.query(inbox_entry_id=ENTRY_ID, status="open")

    def test_an_item_recorded_by_its_key_is_the_item_as_listed(self) -> None:
        listed = {item["ref"]: item for item in self.pending()["data"]["pending"]}
        item = listed["concrete_cover 第 2 项"]  # the outer wall's 50mm the plan never writes
        self.assertRegex(item["key"], KEY)
        result = self.record(accept_pending=[{"key": item["key"]}])
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["data"]["recorded"][0]["pending_key"], item["key"])
        self.assertIn("按待记项 key 记入 1 条", result["summary"])
        [record] = self.stored()
        self.assertEqual((record["category"], record["severity"]), (item["category"], item["severity"]))
        self.assertEqual(record["plan_anchor"]["quote"], item["plan_anchor"]["quote"])
        self.assertEqual(record["evidence"][0]["handles"], item["evidence"][0]["handles"])
        self.assertEqual(record["source_finding_id"], ACCEPT_SOURCE + item["key"])
        self.assertIn("保护层厚度", record["title"])
        self.assertIn("50mm", record["title"] + record["reason"])
        self.assertLessEqual(len(record["title"]), 60)
        self.assertLessEqual(len(record["label"]), 16)
        for text in (record["title"], record["label"], record["reason"], record.get("suggestion") or ""):
            self.assertIsNone(FIELD_NAME.search(text), text)

    def test_recorded_by_key_the_items_drop_out_of_the_list(self) -> None:
        before = self.pending()
        keys = self.keys(before)
        self.assertEqual(len(keys), 4)
        result = self.record(accept_pending=[{"key": key} for key in keys.values()])
        self.assertEqual(len(result["data"]["recorded"]), 3, result)
        [turned] = result["data"]["rejected"]  # the plan writes nothing on seismic values to anchor at
        self.assertEqual((turned["pending_key"], turned["reason"]), (keys["seismic_values 第 1 项"], "pending_no_anchor"))
        self.assertIn("plan.read", turned["detail"])
        after = self.pending()
        self.assertEqual([item["ref"] for item in after["data"]["pending"]], ["seismic_values 第 1 项"])
        self.assertEqual([item["ref"] for item in after["data"]["review"]], ["rebar_connection 第 1 项"])
        self.assertEqual(after["data"]["counts"]["recorded"], 3)
        again = self.record(accept_pending=[{"key": keys["concrete_cover 第 2 项"]}])
        self.assertEqual(again["status"], "error")
        self.assertIn("已由问题", again["error"]["message"])

    def test_keys_hold_across_pages_filters_and_calls(self) -> None:
        keys = self.keys(self.pending())
        paged, offset = {}, 0
        while offset is not None:
            page = self.pending(limit=1, offset=offset)
            paged.update(self.keys(page))
            offset = page["data"].get("next_offset")
        self.assertEqual(paged, keys)
        narrow = self.keys(self.pending(topics=["concrete_cover"], sections=["1.1"]))  # and the candidates written there
        self.assertEqual(narrow, {ref: key for ref, key in keys.items() if ref.startswith(("concrete_cover", "候选"))})
        self.assertEqual(len(set(keys.values())), len(keys))

    def test_items_left_to_a_reader_unknown_keys_and_a_session_without_a_list_are_turned_away(self) -> None:
        self.pending()
        known = findings_pending_tools._lists[(PROJECT_REF, self.session, ENTRY_ID)]  # noqa: SLF001
        review = next(key for key, item in known.items() if item.ref == "rebar_connection 第 1 项")
        turned = self.record(accept_pending=[{"key": review}])
        self.assertEqual(turned["status"], "error")
        self.assertEqual(turned["data"]["rejected"][0]["reason"], "pending_needs_review")
        self.assertIn("待复核项", turned["error"]["message"])
        unknown = self.record(accept_pending=[{"key": "PZZZZZ"}])
        self.assertEqual(unknown["data"]["rejected"][0]["reason"], "pending_key_unknown")
        self.assertIn("没有这个 key", unknown["error"]["message"])
        nothing = self.record(session="restarted", accept_pending=[{"key": review}])
        self.assertEqual(nothing["error"]["code"], "precondition_missing")
        self.assertIn("先调 review.findings.pending", nothing["error"]["message"])
        self.assertEqual(self.stored(), [])

    def test_an_item_left_to_a_reader_is_recorded_by_its_key_with_a_reason(self) -> None:
        [review] = self.pending()["data"]["review"]
        self.assertRegex(review["key"], KEY)
        bare = self.record(accept_pending=[{"key": review["key"]}])
        self.assertEqual(bare["data"]["rejected"][0]["reason"], "pending_needs_review")
        self.assertIn("reason", bare["data"]["rejected"][0]["detail"])
        read = "读过两处原文：图纸写框架梁纵筋宜采用机械连接，方案写绑扎搭接。"
        result = self.record(accept_pending=[{"key": review["key"], "reason": read}])
        self.assertEqual(result["status"], "ok", result)
        [record] = self.stored()
        self.assertEqual((record["source_finding_id"], record["reason"]), (ACCEPT_SOURCE + review["key"], read))
        self.assertEqual(self.pending()["data"]["review"], [])

    def test_after_written_findings_the_record_tool_names_the_keys_still_to_record(self) -> None:
        keys = self.keys(self.pending())
        written = {
            "title": "地下室外墙迎水面保护层50mm未写", "severity": "medium", "category": "missing_in_plan",
            "reason": "图纸要求地下室外墙迎水面钢筋保护层50mm，方案未写。", "plan_anchor": {"quote": PLAN[0]},
            "evidence": [{"drawing_id": "D1", "handles": ["1A2"]}],
        }
        result = self.record(findings=[written])
        self.assertEqual(result["status"], "ok", result)
        [reminder] = [warning for warning in result["warnings"] if "accept_pending" in warning]
        self.assertNotIn(keys["concrete_cover 第 2 项"], reminder)  # the written finding records it
        self.assertIn(keys["concrete_cover 第 1 项"], reminder)
        later = self.record(session="restarted", findings=[{**written, "title": "地下室外墙保护层50mm方案未写"}])
        self.assertEqual([warning for warning in later["warnings"] if "accept_pending" in warning], [])  # no list there

    def test_keys_and_written_findings_in_one_call(self) -> None:
        keys = self.keys(self.pending())
        written = {
            "title": "受压搭接长度两处写法不一", "severity": "medium", "category": "plan_internal",
            "reason": "方案一处写受压钢筋搭接长度不应小于300mm，另一处写200mm。",
            "plan_anchor": {"quote": LONGER},
        }
        result = self.record(findings=[written], accept_pending=[{"key": keys["concrete_cover 第 2 项"]}, {"key": "PZZZZZ"}])
        self.assertEqual(result["status"], "ok", result)
        rows = result["data"]["recorded"]
        self.assertEqual([row.get("pending_key") for row in rows], [None, keys["concrete_cover 第 2 项"]])
        self.assertEqual([row["reason"] for row in result["data"]["rejected"]], ["pending_key_unknown"])
        self.assertTrue(any("key PZZZZZ" in warning for warning in result["warnings"]))
        mixed = self.record(session="restarted", findings=[{**written, "title": "受压搭接长度取值不一"}],
                            accept_pending=[{"key": keys["concrete_cover 第 1 项"]}])
        self.assertEqual(len(mixed["data"]["recorded"]), 1, mixed)
        self.assertEqual(mixed["data"]["rejected"][0]["reason"], "pending_list_missing")

    def test_the_callers_title_severity_and_reason_replace_the_generated_ones(self) -> None:
        keys = self.keys(self.pending())
        key = keys["concrete_cover 第 2 项"]
        result = self.record(accept_pending=[{
            "key": key, "title": "外墙迎水面保护层没写", "severity": "high", "reason": "图纸要求外墙迎水面保护层50mm，方案只字未提。",
        }])
        self.assertEqual(result["status"], "ok", result)
        [record] = self.stored()
        self.assertEqual((record["title"], record["severity"], record["reason"]),
                         ("外墙迎水面保护层没写", "high", "图纸要求外墙迎水面保护层50mm，方案只字未提。"))
        self.assertNotIn("concrete_cover 第 2 项", self.keys(self.pending(topics=["concrete_cover"])))

    def test_an_item_the_caller_is_unsure_of_is_recorded_for_confirmation(self) -> None:
        keys = self.keys(self.pending())
        result = self.record(accept_pending=[{"key": keys["concrete_cover 第 2 项"], "needs_confirmation": True}])
        self.assertEqual(result["status"], "ok", result)
        [record] = self.stored()
        self.assertEqual(record["category"], "needs_confirmation")
        self.assertEqual(record["evidence"][0]["handles"], ["1A2"])
        self.assertNotIn("concrete_cover 第 2 项", self.keys(self.pending()))

    def test_published_schema_and_l2(self) -> None:
        entry = REVIEW_FINDINGS_RECORD_INPUT["properties"]["accept_pending"]
        self.assertEqual(entry["items"]["required"], ["key"])
        self.assertEqual(entry["items"]["properties"]["needs_confirmation"]["type"], "boolean")
        self.assertNotIn("maxItems", entry)
        for flow in ("review.findings.pending", "review.findings.record", "review.full_plan_against_drawings"):
            text = load_l2_hint(flow)
            self.assertIn("accept_pending", text, flow)
            self.assertIn("不必逐条重写", text, flow)
            self.assertIn("主题外的", text, flow)
            self.assertIn("没读到反证就记", text, flow)
            self.assertIn("needs_confirmation: true", text, flow)
            self.assertNotIn("说明理由", text, flow)


def item(source: str, verdict: str, wording: dict, **changes) -> _Item:
    fields = dict(
        group="members", source=source, ref="x", verdict=verdict, what="", urged=True, category="missing_in_plan",
        severity="medium", anchor={"paragraph_id": "p1", "section": "1.1", "quote": "q"}, anchor_note="",
        evidence=[{"drawing_id": "D3", "handles": ["A1"]}], own=frozenset(), cites=frozenset(), terms=_Terms(),
        key="PABCDE", wording=wording,
    )
    fields.update(changes)
    return _Item(**fields)


class WordingTests(unittest.TestCase):
    def test_a_member_parameter(self) -> None:
        member = {"name": "FB1", "member": "编号板（筏板）", "parameter": "板厚", "value": "600mm", "note": "", "plan_said": ""}
        made = accepted(item(MEMBER_AGAINST_PLAN_ID, "not_mentioned", member))
        self.assertEqual(made["title"], "方案未写FB1板厚（图纸600mm）")
        self.assertIn("编号板（筏板）", made["reason"])
        differs = accepted(item(MEMBER_AGAINST_PLAN_ID, "stated_different", {**member, "plan_said": "500mm"}))
        self.assertEqual(differs["title"], "FB1板厚与图纸不符：图纸600mm，方案500mm")

    def test_an_overview_finding_keeps_its_own_words(self) -> None:
        given = {"title": "层高取值口径图纸未声明", "reason": "方案写三层层高7.2m，图纸标高差为7.25m。", "suggestion": "写明层高口径"}
        made = accepted(item(OVERVIEW_ID, "to_record", given, category="scope_mismatch"))
        self.assertEqual({key: made[key] for key in given}, given)

    def test_a_scan_candidate_titles_its_statement_without_asides(self) -> None:
        statement = "“出罐温度”（对象：混凝土；工况：冬期）的下限在不同段落写法不一：不低于10°C（7.7冬期施工）；控制在+15°C以上（7.7冬期施工）。"
        made = accepted(item("plan.consistency_scan", "candidate", {"statement": statement, "kind": "同一参数多个取值"},
                             category="plan_internal", evidence=[]))
        self.assertEqual(made["title"], "“出罐温度”的下限在不同段落写法不一：不低于10°C；控制在+15°C以上")
        self.assertEqual(made["reason"], statement)
        self.assertNotIn("evidence", [key for key, value in made.items() if value])
        unsure = accepted(item("plan.consistency_scan", "candidate", {"statement": statement, "kind": "同一参数多个取值"},
                               category="plan_internal", evidence=[]), unsure=True)
        self.assertEqual(unsure["category"], "plan_internal")  # citing no drawing, it keeps its category

    def test_an_unsure_item_citing_the_drawings_needs_confirmation(self) -> None:
        member = {"name": "FB1", "member": "编号板（筏板）", "parameter": "板厚", "value": "600mm", "note": "", "plan_said": ""}
        self.assertEqual(accepted(item(MEMBER_AGAINST_PLAN_ID, "not_mentioned", member), unsure=True)["category"],
                         "needs_confirmation")
        self.assertEqual(accepted(item(MEMBER_AGAINST_PLAN_ID, "not_mentioned", member))["category"], "missing_in_plan")

    def test_a_long_scope_keeps_the_title_within_its_limit(self) -> None:
        scope = "基础外墙、地下室底板、顶板、水池壁、电梯基坑侧壁、集水坑侧壁、后浇带两侧梁板；地下室、水池；非迎水面"
        requirement = {"facet": "保护层厚度", "requirement": "I 20mm，IIa 25mm，IIb 35mm，IIIa 40mm", "scope": scope,
                       "said": "方案未写", "note": "", "plan_said": ""}
        made = accepted(item("review.requirements_against_plan", "not_mentioned", requirement, group="concrete_cover"))
        self.assertLessEqual(len(made["title"]), 60)
        self.assertIn("保护层厚度", made["title"])
        self.assertIn("水池壁", made["suggestion"])


if __name__ == "__main__":
    unittest.main()
