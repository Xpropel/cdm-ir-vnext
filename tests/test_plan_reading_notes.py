"""plan.read reading notes (unittest, in-memory plan).

A page whose paragraphs are about winter concrete curing carries the winter note in
data.reading_notes, once per session; rebar welded or cold-drawn in winter, plain text, code
titles and concrete temperatures outside winter carry none, and such a page reads exactly as it
does with no topics at all.
"""

from __future__ import annotations

import hashlib
import io
import unittest
from types import SimpleNamespace
from unittest import mock

from docx import Document
from jsonschema import Draft202012Validator

from cdm_ir.capabilities.catalog import _catalog_specs
from cdm_ir.capabilities.models import GroundedAction
from cdm_ir.capabilities.plan_tools import make_plan_read_executor
from cdm_ir.capabilities.runtime import ToolRuntime
from cdm_ir.kernel import RecordScope
from cdm_ir.plan import reading_notes as notes_module
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox, parse_inbox_document_cached
from cdm_ir.plan.reading_notes import READING_TOPICS, NotedTopics
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint
from cdm_ir.vnext.ports import build_capability_registry

ENTRY_ID = "inbox:reference:7e1d7e1d7e1d7e1d"
WINTER = READING_TOPICS[0]
WINTER_NOTES = [{"topic": "winter_concrete", "note": WINTER.note}]


def winter_plan() -> bytes:
    document = Document()
    document.add_paragraph("一、工程概况", style="Heading 1")
    document.add_paragraph("本工程为五层框架结构办公楼，主体施工跨越冬季。")
    document.add_paragraph("二、编制依据", style="Heading 1")
    document.add_paragraph("《建筑工程冬期施工规程》JGJ/T 104-2011")
    document.add_paragraph("《混凝土防冻剂》JC 475-2004")
    document.add_paragraph("三、钢筋工程", style="Heading 1")
    document.add_paragraph("3.1 钢筋冬期焊接", style="Heading 2")
    document.add_paragraph("冬期焊接时施焊环境温度不宜低于-20℃，风力超过四级时设挡风棚。")
    document.add_paragraph("负温条件下闪光对焊采用预热闪光焊，焊后未冷却的接头不得接触冰雪。")
    document.add_paragraph("冬期冷拉钢筋时环境温度不宜低于-15℃。")
    document.add_paragraph("四、混凝土工程", style="Heading 1")
    document.add_paragraph("4.1 大体积混凝土温控", style="Heading 2")
    document.add_paragraph("控制混凝土出机温度与入模温度，减小里表温差，防止温度裂缝。")
    document.add_paragraph("五、冬期施工", style="Heading 1")
    document.add_paragraph("5.1 混凝土养护", style="Heading 2")
    document.add_paragraph("楼板混凝土采用综合蓄热法养护，并掺早强型防冻剂。")
    document.add_paragraph("养护期间室外最低气温低于-12℃时增设一层保温被。")
    document.add_paragraph("棚内温度保持8℃以上。")
    document.add_paragraph("混凝土拌合物出机温度不低于12℃，入模温度不低于6℃。")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def plan_inbox() -> MemoryPlanInbox:
    data = winter_plan()
    return MemoryPlanInbox([InboxDocument(
        entry_id=ENTRY_ID,
        stored_name="file.docx",
        title="主体结构施工方案",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        sha256=hashlib.sha256(data).hexdigest(),
        bytes=len(data),
        original_name="主体结构施工方案.docx",
        suffix=".docx",
        data=data,
    )])


def session(ref: str) -> SimpleNamespace:
    return SimpleNamespace(session_ref=ref)


class PlanReadReadingNotesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.inbox = plan_inbox()
        self.read = make_plan_read_executor(self.inbox)

    def section(self, path: str, context=None) -> dict:
        return self.read({"inbox_entry_id": ENTRY_ID, "section": path}, context)

    def test_winter_concrete_page_carries_the_note_once_per_session(self) -> None:
        first = self.section("5", session("s1"))
        self.assertEqual(first["status"], "ok", first)
        self.assertEqual(first["data"]["reading_notes"], WINTER_NOTES)
        self.assertNotIn("reading_notes", self.section("5", session("s1"))["data"])
        self.assertNotIn("reading_notes", self.read({"inbox_entry_id": ENTRY_ID}, session("s1"))["data"])
        self.assertEqual(self.section("5.1", session("s2"))["data"]["reading_notes"], WINTER_NOTES)
        self.assertEqual(self.read({"inbox_entry_id": ENTRY_ID}, session("s3"))["data"]["reading_notes"], WINTER_NOTES)

    def test_without_a_session_every_read_carries_the_note(self) -> None:
        for _ in range(2):
            self.assertEqual(self.section("5")["data"]["reading_notes"], WINTER_NOTES)

    def test_welding_plain_text_code_titles_and_other_temperatures_carry_no_note(self) -> None:
        for path in ("1", "2", "3", "3.1", "4"):
            with self.subTest(path):
                page = self.section(path, session(f"fresh:{path}"))
                self.assertEqual(page["status"], "ok", page)
                self.assertNotIn("reading_notes", page["data"])

    def test_a_page_without_a_hit_reads_as_with_no_topics(self) -> None:
        paragraphs = parse_inbox_document_cached(self.inbox.get_document(ENTRY_ID)).paragraphs
        before_winter = next(index for index, item in enumerate(paragraphs) if item.section_path.startswith("5"))
        calls = [{"inbox_entry_id": ENTRY_ID, "section": path} for path in ("1", "2", "3", "4")]
        calls.append({"inbox_entry_id": ENTRY_ID, "limit": before_winter})
        with mock.patch.object(notes_module, "READING_TOPICS", ()):
            plain = make_plan_read_executor(self.inbox)
            expected = [plain(call, session("s1")) for call in calls]
            winter_plain = plain({"inbox_entry_id": ENTRY_ID, "section": "5"}, session("s1"))
        self.assertEqual([self.read(call, session("s1")) for call in calls], expected)
        winter = self.section("5", session("s1"))
        self.assertEqual(winter["data"].pop("reading_notes"), WINTER_NOTES)
        self.assertEqual(winter, winter_plain)

    def test_through_the_runtime_the_note_meets_the_output_schema_once_per_session(self) -> None:
        registry = build_capability_registry(None, plan_inbox=self.inbox)
        runtime = ToolRuntime(registry)
        spec, _executor = registry.resolve("plan.read", "1.0.0")
        digest = hashlib.sha256(b"plan.read").hexdigest()

        def call(session_ref: str) -> dict:
            action = GroundedAction(
                action_id=f"test:{session_ref}",
                goal="read the winter chapter",
                capability_id="plan.read",
                capability_version=spec.version,
                parameters={"inbox_entry_id": ENTRY_ID, "section": "5"},
                scope=RecordScope(project_ref="project:winter"),
                allowed_fact_refs=("desktop:empty-context",),
                allowed_object_types=(),
                allowed_properties=(),
                required_validators=spec.validators,
                skill_ref="constitution.grounded",
                skill_content_hash=digest,
                context_snapshot_hash=digest,
                schema_content_hashes=(digest,),
                model_version_hash=digest,
                session_ref=session_ref,
            )
            return runtime.execute(action).output

        self.assertEqual(call("desktop:s1")["data"]["reading_notes"], WINTER_NOTES)
        self.assertNotIn("reading_notes", call("desktop:s1")["data"])
        self.assertIn("reading_notes", spec.output_schema["properties"]["data"]["properties"])
        self.assertFalse(Draft202012Validator(spec.output_schema).is_valid(
            {**call("desktop:s2"), "data": {"reading_notes": [{"topic": "winter_concrete"}]}},
        ))

    def test_only_plan_read_lists_reading_notes_and_its_hint_says_how_to_use_them(self) -> None:
        for spec, _disposition, _enabled in _catalog_specs():
            data = (spec.output_schema.get("properties") or {}).get("data") or {}
            with self.subTest(spec.capability_id):
                self.assertEqual("reading_notes" in (data.get("properties") or {}), spec.capability_id == "plan.read")
        self.assertIn("结果带 reading_notes 时按其口径判断", load_l2_hint("plan.read"))


class WinterTopicTests(unittest.TestCase):
    def test_the_note_gives_the_code_values(self) -> None:
        self.assertEqual(WINTER.topic, "winter_concrete")
        for part in ("JGJ/T 104", "不低于-15℃", "4.0MPa", "-30℃", "5.0MPa", "30%", "40%", "50%", "70%", "记需复核"):
            self.assertIn(part, WINTER.note)

    def test_words_that_put_a_paragraph_in_the_topic(self) -> None:
        cases = [
            ("采用暖棚法养护，受冻临界强度取设计强度等级值的30%。", "", ["暖棚", "受冻临界"]),
            ("混凝土中掺入复合抗冻早强剂。", "", ["抗冻早强剂"]),
            ("混凝土入模温度不得低于5℃。", "八、冬期施工措施", ["入模温度"]),
            ("混凝土养护环境温度不得低于—15°C。", "", ["养护环境温度"]),
            ("混凝土出机温度与入模温度按热工计算确定。", "4.1大体积混凝土温控", []),
            ("混凝土出罐温度控制在10-15°C。", "", []),
            ("冬期焊接时施焊环境温度不宜低于-20℃。", "3.1钢筋冬期焊接", []),
            ("冬期冷拉钢筋时环境温度不宜低于-15℃。", "", []),
            ("当气温低于0°C时，丝头加工用的润滑液掺入防冻成分。", "5.2钢筋连接", []),
            ("《混凝土防冻剂》JC 475-2004", "二、编制依据", []),
        ]
        for text, heading, words in cases:
            with self.subTest(text):
                self.assertEqual(WINTER.words(text, heading), words)

    def test_sessions_are_remembered_up_to_the_limit(self) -> None:
        noted = NotedTopics(sessions=2)
        self.assertEqual(noted.first_time("a", ["winter_concrete"]), ["winter_concrete"])
        self.assertEqual(noted.first_time("a", ["winter_concrete"]), [])
        self.assertEqual(noted.first_time("b", ["winter_concrete"]), ["winter_concrete"])
        self.assertEqual(noted.first_time("c", ["winter_concrete"]), ["winter_concrete"])
        self.assertEqual(noted.first_time("a", ["winter_concrete"]), ["winter_concrete"])
        self.assertEqual(noted.first_time("", ["winter_concrete"]), ["winter_concrete"])


if __name__ == "__main__":
    unittest.main()
