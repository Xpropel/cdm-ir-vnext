"""review.findings.pending (unittest, in-memory plans, drawing facts and a temporary findings store).

What the read-only checks give for a plan, less what the findings store already records: an item recorded
by an open finding drops out; one a finding records only in part (one of two differing values, one of a
member's parameters, one of two drawing notes) or only quotes as background stays, with the finding next to
it when it points at the same place; the same matter under another handle is recorded; a withdrawn finding
records nothing; items left to a reader come after the urged ones; anchors pass the record tool's quote
check; topics, paging, the response budget and input checks; the same call in one session answered as
before until the findings change; the matching rule (object, then attribute and value) field by field; and
the registration in catalog, constitution, DSH, renderer and the review flow.

Run::
    python -m unittest tests.test_findings_pending -v
"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from docx import Document

from cdm_ir.capabilities import findings_pending_tools
from cdm_ir.capabilities.catalog import CONSTITUTION_CAPABILITY_IDS, _catalog_specs
from cdm_ir.capabilities.column_slab_tools import SLAB_INSTANCE_KIND
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.findings_pending_tools import (
    GROUPS,
    PENDING_ID,
    _Finding,
    _finding,
    _Item,
    _objects,
    _recorded,
    _Terms,
    _terms,
    _titled,
    make_findings_pending_executor,
)
from cdm_ir.capabilities.review_findings_tools import find_quote, plan_text_rows
from cdm_ir.disciplines.structure.extractors.contracts import make_candidate, make_source, make_subject
from cdm_ir.kernel import RecordScope
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox, parse_inbox_document_cached
from cdm_ir.review.findings_store import ReviewFindingsStore
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECT_REF = "project:findings-pending"
SCOPE = RecordScope(project_ref=PROJECT_REF)
ENTRY_ID = "inbox:reference:0123456789abcdef"
SHEETS = {"D1": "01/20", "D2": "02/20", "D3": "03/20"}
# Every sheet the notes are on: what a call read before drawing_ids was required.
NAMED = {"drawing_ids": ["D1", "D2"]}
SLAB_REF = f"ground.slab-instance:{1:032d}@1"
COVER = "梁、柱的钢筋保护层厚度按20mm控制。"
LONGER = "受压钢筋搭接长度不应小于300mm。"
SHORTER = "受压钢筋搭接长度不应小于200mm。"
PLAN = (COVER, LONGER, "框架梁纵向钢筋采用绑扎搭接。", "钢筋进场应附出厂合格证。", SHORTER)


def plan_docx(*paragraphs: str) -> bytes:
    document = Document()
    document.add_paragraph("钢筋工程施工方案", style="Title")
    document.add_paragraph("一、施工要求", style="Heading 1")
    document.add_paragraph("1.1 一般规定", style="Heading 2")
    for text in paragraphs:
        document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


USE_LINE = "工程主要功能或用途：车间，地上3层。"


def chapters_docx() -> bytes:
    """An overview in 1.1; the cover and connection clauses, one lap value and two words the overview
    contradicts (a place name, a residential word) in 2.1; the other lap value in 3.1."""

    document = Document()
    document.add_paragraph("钢筋工程施工方案", style="Title")
    for heading, level, texts in (
        ("一、工程概况", 1, ()), ("1.1 项目概况", 2, ("工程地址：江苏省南通市崇川区。", USE_LINE)),
        ("二、施工要求", 1, ()), ("2.1 一般规定", 2, (
            COVER, LONGER, "框架梁纵向钢筋采用绑扎搭接。", "混凝土运输应避开沈阳早晚高峰期的禁行时段。", "楼内加温火炉每户设置2个。",
        )),
        ("三、质量要求", 1, ()), ("3.1 允许偏差", 2, (SHORTER,)),
    ):
        document.add_paragraph(heading, style=f"Heading {level}")
        for text in texts:
            document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def inbox_document(data: bytes) -> InboxDocument:
    return InboxDocument(
        entry_id=ENTRY_ID, stored_name="file.docx", title="钢筋工程施工方案",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), original_name="钢筋工程施工方案.docx",
        suffix=".docx", data=data, received_at="2026-11-12T00:00:00+00:00",
    )


class Reads:
    def switch(self) -> str | None:
        return None

    def transcript(self, sha256: str):
        return None


class GroundRows:
    def __init__(self, records: list[dict]) -> None:
        self.records = {row["record_id"]: row for row in records}

    def get(self, record_id: str):
        row = self.records.get(record_id)
        return json.loads(json.dumps(row)) if row is not None else None

    def query(self, *, fact_kinds=(), project_ref=None, limit=100, **_ignored):
        rows = [
            self.get(key) for key, row in self.records.items()
            if row["fact_kind"] in fact_kinds and (project_ref is None or row["scope"].get("project_ref") == project_ref)
        ]
        return rows[:limit]


def fact(record_id: str, kind: str, value: dict) -> dict:
    return {
        "record_id": record_id, "stable_key": record_id.rsplit("@", 1)[0], "revision": 1, "fact_kind": kind,
        "scope": {"project_ref": PROJECT_REF}, "value": value,
    }


def note(number: int, text: str, drawing: str = "D1") -> dict:
    record_id = f"ground.structure-extraction-candidate:{number:032d}@1"
    made = make_candidate(
        "structure_general_rules", record_kind="rule", subject=make_subject("general"), property_name="note.general",
        value=None, raw_text=text,
        source=make_source(
            drawing_id=f"sheet:{drawing}", drawing_number=drawing, source_refs=[record_id], handle=f"H{number}",
            locator={"title_block_drawing_number": SHEETS[drawing], "clause_text": text},
        ),
    )
    return fact(record_id, "structure_extraction_candidate", {"candidate": made, "publication_status": "active"})


def said(value, raw: str, *handles: str, basis: str = "sheet_note_subject") -> dict:
    return {"value": value, "raw": raw, "drawing_id": "D3", "handles": list(handles), "basis": basis, "status": "found"}


def slab() -> dict:
    return fact(SLAB_REF, SLAB_INSTANCE_KIND, {
        "mark": "FB1", "mark_key": "FB1", "slab_kind": "raft", "drawing_id": "D3", "formal_number": "03/20",
        "thickness_mm": said(600.0, "FB1 h=600", "A1", basis="mark_text"),
        "bottom_elevation_m": said(-3.1, "筏板板底标高-3.100m", "A2", basis="adjacent_text"),
        "concrete": said("C35", "筏板混凝土等级C35", "A3"),
    })


GROUND = [
    note(1, "梁、柱的混凝土保护层厚度为25mm。"),
    note(2, "地下室外墙迎水面钢筋保护层厚度为50mm。"),
    note(3, "本工程抗震设防烈度为7度。", "D2"),
    note(4, "框架梁纵向钢筋宜采用机械连接。", "D2"),
    slab(),
]


def finding(number: int, title: str, reason: str, *, quote: str = COVER, evidence=(), category: str = "drawing_conflict") -> dict:
    return {
        "finding_id": f"rf-{number:012d}", "inbox_entry_id": ENTRY_ID, "severity": "medium", "category": category,
        "title": title, "reason": reason, "plan_anchor": {"paragraph_id": None, "section": "1.1一般规定", "quote": quote},
        "evidence": list(evidence),
    }


def cited(handle: str, drawing: str = "01/20", *refs: str) -> dict:
    return {"drawing_id": drawing, "handles": [handle] if handle else [], "fact_refs": list(refs)}


class FindingsPendingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = ReviewFindingsStore(Path(self.directory.name) / "review" / "findings.jsonl", project_ref=PROJECT_REF)
        self.parsed = parse_inbox_document_cached(inbox_document(plan_docx(*PLAN)))

    def record(self, *records: dict) -> None:
        """As review.findings.record stores them: the anchor's paragraph found from its quote."""

        rows = plan_text_rows(self.parsed)
        prepared = []
        for record in records:
            found = find_quote(rows, record["plan_anchor"]["quote"])
            self.assertIsNotNone(found, record["plan_anchor"]["quote"])
            prepared.append({**record, "plan_anchor": {**record["plan_anchor"], "paragraph_id": found[0].paragraph_id}})
        self.store.append(prepared)

    def run_tool(self, parameters: dict | None = None, *, store=None, records=None, data: bytes | None = None) -> dict:
        execute = make_findings_pending_executor(
            findings_store=self.store if store is None else store,
            plan_inbox=MemoryPlanInbox([inbox_document(data or plan_docx(*PLAN))]),
            bound_index=GroundRows(GROUND if records is None else records), image_reads=Reads(),
        )
        context = SimpleNamespace(scope=SCOPE, index=None, session_ref="s", action=None)
        arguments = {"inbox_entry_id": ENTRY_ID, **NAMED, **(parameters or {})}
        return execute({key: value for key, value in arguments.items() if value is not None}, context)

    def listed(self, result: dict) -> dict[str, dict]:
        self.assertIn(result["status"], ("ok", "truncated"), result)
        return {item["ref"]: item for item in result["data"]["pending"] + result["data"]["review"]}

    def test_every_source_gives_its_items_before_anything_is_recorded(self) -> None:
        result = self.run_tool()
        found = self.listed(result)
        self.assertEqual(
            {ref: (item["verdict"], item.get("category")) for ref, item in found.items()},
            {
                "concrete_cover 第 1 项": ("stated_different", "drawing_conflict"),
                "concrete_cover 第 2 项": ("not_mentioned", "missing_in_plan"),
                "seismic_values 第 1 项": ("not_mentioned", "missing_in_plan"),
                "rebar_connection 第 1 项": ("needs_review", None),
                "候选 1（同一参数多个取值）": ("candidate", "plan_internal"),
            },
        )
        self.assertEqual(result["data"]["counts"], {"pending": 4, "review": 1, "recorded": 0, "open_findings": 0})
        self.assertEqual(result["data"]["pending"][0]["severity"], "high")  # written differently comes first
        self.assertEqual(result["data"]["review"][0]["ref"], "rebar_connection 第 1 项")  # left to a reader, last
        self.assertEqual(found["concrete_cover 第 2 项"]["evidence"][0]["handles"], ["H2"])

    def test_a_recorded_item_drops_out(self) -> None:
        self.record(finding(1, "梁柱保护层厚度与图纸不符", "图纸要求梁、柱保护层25mm，方案写20mm。", evidence=[cited("H1")]))
        result = self.run_tool()
        found = self.listed(result)
        self.assertNotIn("concrete_cover 第 1 项", found)
        self.assertIn("concrete_cover 第 2 项", found)  # same paragraph, another value and another note
        self.assertEqual(found["concrete_cover 第 2 项"]["same_place"], ["梁柱保护层厚度与图纸不符"])
        self.assertEqual((result["data"]["counts"]["recorded"], result["data"]["counts"]["open_findings"]), (1, 1))

    def test_a_finding_recording_one_of_two_notes_leaves_the_other(self) -> None:
        self.record(finding(
            1, "保护层厚度与图纸不符", "图纸要求梁、柱保护层25mm，方案写20mm；地下室外墙另有要求。",
            evidence=[cited("H1"), cited("H2")],
        ))
        found = self.listed(self.run_tool())
        self.assertNotIn("concrete_cover 第 1 项", found)
        self.assertIn("concrete_cover 第 2 项", found)  # cited, but its 50mm is not named

    def test_one_of_two_differing_values_does_not_record_the_candidate(self) -> None:
        self.record(finding(
            1, "受压搭接长度取值偏大", "方案写受压钢筋搭接长度不应小于300mm。", quote=LONGER, category="plan_internal",
        ))
        found = self.listed(self.run_tool())
        self.assertEqual(found["候选 1（同一参数多个取值）"]["same_place"], ["受压搭接长度取值偏大"])
        self.record(finding(
            2, "受压搭接长度前后不一", "一处写不小于300mm，另一处写不小于200mm。", quote=LONGER, category="plan_internal",
        ))
        self.assertNotIn("候选 1（同一参数多个取值）", self.listed(self.run_tool()))

    def test_a_withdrawn_finding_records_nothing(self) -> None:
        self.record(finding(1, "梁柱保护层厚度与图纸不符", "图纸要求梁、柱保护层25mm，方案写20mm。", evidence=[cited("H1")]))
        self.assertNotIn("concrete_cover 第 1 项", self.listed(self.run_tool()))
        self.store.withdraw([f"rf-{1:012d}"])
        result = self.run_tool()
        self.assertIn("concrete_cover 第 1 项", self.listed(result))
        self.assertEqual((result["data"]["counts"]["recorded"], result["data"]["counts"]["open_findings"]), (0, 0))

    def test_members_the_findings_cite_are_checked_parameter_by_parameter(self) -> None:
        self.assertEqual([ref for ref in self.listed(self.run_tool()) if ref.startswith("FB1")], [])  # cited by none
        self.record(finding(
            1, "筏板马凳排距未写", "图纸只对厚度大于1.5m的底板要求马凳计算，本工程底板FB1厚600mm未达门槛。",
            evidence=[cited("", "03/20", SLAB_REF)], category="needs_confirmation",
        ))
        found = self.listed(self.run_tool())
        self.assertEqual(
            {ref: item["verdict"] for ref, item in found.items() if ref.startswith("FB1")},
            {"FB1·板厚": "not_mentioned", "FB1·板底标高": "not_mentioned", "FB1·混凝土强度等级": "not_mentioned"},
        )
        self.assertEqual(found["FB1·板厚"]["same_place"], ["筏板马凳排距未写"])  # 厚600mm does not name 板厚
        self.record(finding(
            2, "未写筏板FB1板厚", "03/20上编号板FB1板厚600mm，方案未写。", evidence=[cited("", "03/20", SLAB_REF)],
            category="missing_in_plan",
        ))
        found = self.listed(self.run_tool())
        self.assertNotIn("FB1·板厚", found)
        self.assertIn("FB1·混凝土强度等级", found)  # recorded only in part
        self.assertEqual(found["FB1·混凝土强度等级"]["category"], "missing_in_plan")

    def test_a_member_quoted_as_background_stays(self) -> None:
        self.record(finding(
            1, "筏板大体积混凝土判定口径与图纸不符", "FB1板厚600mm、板底标高-3.100m，图纸按大体积混凝土要求测温，方案按普通底板编写。",
            evidence=[cited("", "03/20", SLAB_REF)],
        ))
        found = self.listed(self.run_tool())
        for ref in ("FB1·板厚", "FB1·板底标高", "FB1·混凝土强度等级"):
            self.assertEqual(found[ref]["same_place"], ["筏板大体积混凝土判定口径与图纸不符"], ref)

    def test_the_matter_decides_not_the_handle(self) -> None:
        self.record(finding(
            1, "地下室外墙保护层未写", "图纸要求地下室外墙迎水面钢筋保护层50mm，方案未写。", evidence=[cited("H9", "02/20")],
            category="missing_in_plan",
        ), finding(
            2, "框架梁纵筋搭接长度未写", "图纸写框架梁纵向钢筋宜采用机械连接，搭接时长度未给。", evidence=[cited("H4", "02/20")],
            category="missing_in_plan",
        ))
        found = self.listed(self.run_tool())
        self.assertNotIn("concrete_cover 第 2 项", found)  # cited under another handle
        self.assertIn("concrete_cover 第 1 项", found)  # 25mm for 梁、柱 is named by neither
        self.assertEqual(found["rebar_connection 第 1 项"]["same_place"], ["框架梁纵筋搭接长度未写"])  # its handle, another matter

    def test_the_same_call_in_one_session_answers_as_before_until_the_findings_change(self) -> None:
        execute = make_findings_pending_executor(
            findings_store=self.store, plan_inbox=MemoryPlanInbox([inbox_document(plan_docx(*PLAN))]),
            bound_index=GroundRows(GROUND), image_reads=Reads(),
        )

        def call(parameters: dict | None = None, session: str = "s") -> dict:
            context = SimpleNamespace(scope=SCOPE, index=None, session_ref=session, action=None)
            return execute({"inbox_entry_id": ENTRY_ID, **NAMED, **(parameters or {})}, context)

        first = call()
        again = call()
        self.assertNotIn("unchanged", first["data"])
        self.assertTrue(again["data"]["unchanged"])
        self.assertEqual((again["data"]["pending"], again["data"]["review"]), ([], []))
        self.assertEqual(again["data"]["counts"], first["data"]["counts"])
        self.assertIn("和上次相同", again["summary"])
        self.assertTrue(call({"limit": 2})["data"].get("unchanged"))  # a shorter page of the same list
        others = (
            call(session="t"), call({"offset": 2}), call({"topics": ["plan_internal"]}), call({"limit": 40}),
            call({"drawing_ids": ["D1"]}),
        )
        for other in others:
            self.assertNotIn("unchanged", other["data"])
        self.record(finding(1, "梁柱保护层厚度与图纸不符", "图纸要求梁、柱保护层25mm，方案写20mm。", evidence=[cited("H1")]))
        after = call()
        self.assertNotIn("unchanged", after["data"])
        self.assertEqual(after["data"]["counts"]["recorded"], 1)
        self.assertTrue(call()["data"].get("unchanged"))
        anonymous = SimpleNamespace(scope=SCOPE, index=None, session_ref=None, action=None)
        self.assertNotIn("unchanged", execute({"inbox_entry_id": ENTRY_ID, **NAMED}, anonymous)["data"])

    def test_anchors_pass_the_record_tools_quote_check(self) -> None:
        found = self.listed(self.run_tool())
        rows = plan_text_rows(self.parsed)
        for item in found.values():
            anchor = item.get("plan_anchor")
            if anchor is None:
                self.assertTrue(item["anchor_note"], item)
                continue
            self.assertLessEqual(len(anchor["quote"]), 200)
            match = find_quote(rows, anchor["quote"], anchor["paragraph_id"])
            self.assertEqual(match[0].paragraph_id, anchor["paragraph_id"], item)
        self.assertEqual(found["concrete_cover 第 2 项"]["plan_anchor"]["quote"], COVER)  # borrowed from its facet
        self.assertIn("借用", found["concrete_cover 第 2 项"]["anchor_note"])
        self.assertNotIn("plan_anchor", found["seismic_values 第 1 项"])

    def test_topics_limit_the_sources(self) -> None:
        result = self.run_tool({"topics": ["plan_internal"]})
        self.assertEqual(list(self.listed(result)), ["候选 1（同一参数多个取值）"])
        self.assertEqual([row["tool"] for row in result["data"]["checked"]], ["plan.consistency_scan"])
        cover = self.listed(self.run_tool({"topics": ["concrete_cover"]}))
        self.assertEqual(set(cover), {"concrete_cover 第 1 项", "concrete_cover 第 2 项"})

    def test_sections_keep_what_those_chapters_write_and_what_the_plan_never_writes(self) -> None:
        topics = ["concrete_cover", "seismic_values", "rebar_connection", "plan_internal"]

        def refs(*sections: str) -> set[str]:
            return set(self.listed(self.run_tool({"topics": topics, "sections": list(sections)}, data=chapters_docx())))

        unwritten = {"concrete_cover 第 2 项", "seismic_values 第 1 项"}
        both, place, word = "候选 1（同一参数多个取值）", "候选 2（与工程概况不符的用语）", "候选 3（与工程概况不符的用语）"
        self.assertEqual(refs("2.1"), unwritten | {both, place, word, "concrete_cover 第 1 项", "rebar_connection 第 1 项"})
        self.assertEqual(refs("3"), unwritten | {both})  # the lap values span 2.1 and 3.1
        self.assertEqual(refs("1"), unwritten | {place, word})  # judged against the overview chapter
        self.assertEqual(refs("4", "2.10"), unwritten)
        self.assertIn(
            "只列方案第 3 节里写到的项（与工程概况不符的用语也算在概况一章），以及方案没写到的要求项与构件参数。",
            self.run_tool({"topics": topics, "sections": ["3"]}, data=chapters_docx())["warnings"],
        )
        self.assertEqual(self.run_tool({"sections": ["第五章"]})["error"]["code"], "invalid_args")

    def test_what_the_sections_leave_out_is_told_in_one_sentence(self) -> None:
        def told(parameters: dict, data: bytes | None = None) -> list[str]:
            return [line for line in self.run_tool(parameters, data=data)["warnings"] if line.startswith("另有")]

        topics = ["concrete_cover", "seismic_values", "rebar_connection", "plan_internal"]
        sections = told({"topics": topics, "sections": ["3"]}, chapters_docx())
        self.assertEqual(sections, [
            "另有 3 条待记项因所限章节未列出（写在方案第 1、2.1 节、不在所限章节内的 3 条），不限章节再调一次可看全部。",
        ])  # the connection item left to a reader is not counted
        both = told({"topics": ["plan_internal"], "sections": ["3"]}, chapters_docx())
        self.assertEqual(both, [
            "另有 2 条待记项因所限章节未列出（写在方案第 1、2.1 节、不在所限章节内的 2 条），不限章节再调一次可看全部。",
        ])  # the topics not asked for are not counted
        self.assertEqual(told({"topics": ["concrete_cover"], "sections": ["2.1"]}, chapters_docx()), [])
        self.assertEqual(told({}), [])
        self.assertEqual(told({"topics": list(GROUPS)}), [])
        self.record(finding(1, "梁柱保护层厚度与图纸不符", "图纸要求梁、柱保护层25mm，方案写20mm。", evidence=[cited("H1")]))
        self.assertEqual(told({"topics": ["plan_internal"]}), [])
        for line in sections + both:
            for name in ("topics", "sections", "pending", "offset", "plan_internal", "concrete_cover", "same_place"):
                self.assertNotIn(name, line)

    def test_a_wording_candidate_is_also_at_the_overview_line_it_contradicts(self) -> None:
        data = chapters_docx()
        line = find_quote(plan_text_rows(parse_inbox_document_cached(inbox_document(data))), USE_LINE)
        anchored = finding(1, "正文用了住宅用语“每户”，与概况用途车间不符", "", quote=USE_LINE, category="missing_in_plan")
        self.store.append([{**anchored, "plan_anchor": {**anchored["plan_anchor"], "paragraph_id": line[0].paragraph_id}}])
        found = self.listed(self.run_tool({"topics": ["plan_internal"]}, data=data))
        self.assertNotIn("候选 3（与工程概况不符的用语）", found)  # 每户: its basis is the use line
        self.assertIn("候选 2（与工程概况不符的用语）", found)  # 沈阳: no overview line to stand on

    def test_pages_and_the_response_budget(self) -> None:
        first = self.run_tool({"limit": 2})
        self.assertEqual((first["status"], first["data"]["next_offset"], len(first["data"]["pending"])), ("truncated", 2, 2))
        self.assertIn("还有 3 项，用 offset=2 继续。", first["warnings"])
        last = self.run_tool({"limit": 2, "offset": 4})
        self.assertEqual((last["status"], last["data"].get("next_offset"), [item["n"] for item in last["data"]["review"]]),
                         ("ok", None, [5]))
        with mock.patch.object(findings_pending_tools, "RESPONSE_BUDGET", 1_000):
            tight = self.run_tool()
        self.assertEqual(len(tight["data"]["pending"]) + len(tight["data"]["review"]), 1)
        self.assertEqual(tight["data"]["next_offset"], 1)
        self.assertLess(host_rendered_bytes(self.run_tool()), findings_pending_tools.RESPONSE_BUDGET)

    def test_inputs_and_preconditions(self) -> None:
        self.assertEqual(self.run_tool({"topics": ["walls"]})["error"]["code"], "invalid_args")
        self.assertEqual(self.run_tool({"limit": 41})["error"]["code"], "invalid_args")
        missing = make_findings_pending_executor(findings_store=self.store, plan_inbox=MemoryPlanInbox([]))
        self.assertEqual(missing({"inbox_entry_id": ENTRY_ID, **NAMED}, None)["error"]["code"], "not_found")
        no_store = make_findings_pending_executor(plan_inbox=MemoryPlanInbox([inbox_document(plan_docx(*PLAN))]))
        self.assertEqual(no_store({"inbox_entry_id": ENTRY_ID, **NAMED}, None)["error"]["code"], "precondition_missing")
        unnamed = self.run_tool({"drawing_ids": None})
        self.assertEqual((unnamed["error"]["code"], unnamed["error"]["details"]["reason"]), ("invalid_args", "drawing_ids_missing"))
        no_index = make_findings_pending_executor(
            findings_store=self.store, plan_inbox=MemoryPlanInbox([inbox_document(plan_docx(*PLAN))]),
        )({"inbox_entry_id": ENTRY_ID, **NAMED}, SimpleNamespace(scope=SCOPE, index=None))
        self.assertEqual(no_index["status"], "ok")
        self.assertIn("review.requirements_against_plan 没有运行（图纸事实索引不可用），它会给出的项不在本清单里。", no_index["warnings"])
        self.assertTrue(no_index["data"]["pending"])  # the plan's own candidates still come

    def test_registered_read_only_with_hints(self) -> None:
        (spec,) = [spec for spec, _disposition, _enabled in _catalog_specs() if spec.capability_id == PENDING_ID]
        self.assertTrue(spec.read_only and spec.deterministic and spec.concurrency_safe)
        self.assertEqual(spec.input_schema["properties"]["topics"]["items"]["enum"], list(GROUPS))
        self.assertNotIn("Ground", spec.purpose)
        self.assertIn(PENDING_ID, CONSTITUTION_CAPABILITY_IDS)
        constitution = json.loads((REPO_ROOT / "cdm_ir" / "skills" / "specs" / "constitution.grounded.json").read_text("utf-8"))
        self.assertIn(PENDING_ID, json.dumps(constitution))
        dsh = (REPO_ROOT / "desktop" / "dsh" / "plugins" / "cad-tools" / "src" / "catalog.ts").read_text("utf-8")
        self.assertIn(f"'{PENDING_ID}'", dsh)
        renderer = (REPO_ROOT / "desktop" / "renderer" / "src" / "chat-dsh" / "envelopeView.ts").read_text("utf-8")
        self.assertIn(f'"{PENDING_ID}": "待记问题清单"', renderer)
        for phrase in ("全部记完后调用一次", "不要一开始就调", "和上次相同"):
            self.assertIn(phrase, load_l2_hint(PENDING_ID))
        for flow in (PENDING_ID, "review.full_plan_against_drawings", "review.findings.record"):
            text = load_l2_hint(flow)
            for phrase in ("再调前先把上一次的待记项处理完", "待记项全部记入", "主题外的也传", "待复核项读原文能确认才记",
                           "不记的不必在答复里逐条说明，答复只讲已记的问题"):
                self.assertIn(phrase, text, flow)
            self.assertNotIn("说明理由", text, flow)
            if flow != PENDING_ID:
                self.assertLess(text.index(PENDING_ID), text.rindex("ui.reveal_findings"), flow)


def item(**changes) -> _Item:
    fields = dict(
        group="concrete_cover", source="review.requirements_against_plan", ref="x", verdict="not_mentioned", what="",
        urged=True, category="missing_in_plan", severity="medium", anchor=None, anchor_note="", evidence=[],
        own=frozenset({"p1"}), cites=frozenset(), terms=_Terms(),
    )
    fields.update(changes)
    return _Item(**fields)


def requirement(facet: str, value: str, scope: str = "", *, topic: str = "", **changes) -> _Item:
    """As a review.requirements_against_plan entry is listed; no plan paragraph of its own unless given."""

    terms, objects = _terms(value, every=True), _objects(scope)
    return item(**{
        "own": frozenset(), "terms": terms, "attribute": _terms(facet, loose=True), "titled": _titled(facet, terms, topic),
        "objects": objects, "own_object": not objects, **changes,
    })


def member(parameter: str, mark: str) -> _Item:
    """As a review.member_against_plan parameter is listed: the mark's key, the parameter, no value."""

    return item(group="members", own=frozenset(), attribute=_terms(parameter, loose=True), titled=_titled(parameter),
                marks=(mark,))


def recorded_by(title: str, reason: str = "", *, label: str = "", suggestion: str = "", paragraph: str = "p1", evidence=(),
                category: str = "missing_in_plan") -> _Finding:
    return _finding({"title": title, "label": label, "reason": reason, "suggestion": suggestion, "category": category,
                     "plan_anchor": {"paragraph_id": paragraph}, "evidence": list(evidence)}, {})


class MatchingRuleTests(unittest.TestCase):
    """The rule field by field: the same object (the members and parts a requirement's scope names, written as
    the finding's object; a member's mark or fact; a plan paragraph for the plan's own wording) and the same
    requirement (attribute in the title or label, value in the wording); a handle or fact only helps to place it."""

    def test_the_object_is_a_member_or_part_of_the_scope_not_a_condition(self) -> None:
        self.assertEqual(_objects("地下室外墙；迎水（土）面"), (("地下室外墙",),))
        self.assertEqual(_objects("连梁；纵向钢筋；锚入墙内"), (("连梁",),))
        self.assertEqual(_objects("迎水（土）面；钢筋网片"), (("钢筋网片",),))  # bars when no member or part is named
        self.assertEqual(_objects("机械连接接头；直径>22mm"), ())
        self.assertEqual(_objects("顶板、梁；水池"), (("顶板", "梁"), ("水池",)))
        self.assertEqual(_objects("梁、柱；地下室"), (("梁", "柱"),))  # a region only when nothing else is named
        self.assertEqual(_objects("柱、剪力墙；地上；基础顶面至标高7.750"), (("柱", "剪力墙"),))
        self.assertEqual(_objects("后浇带、地下"), (("后浇带",),))
        self.assertEqual(_objects("地下室；迎水（土）面"), (("地下室",),))
        wall = requirement("保护层厚度", "50mm", "地下室外墙；迎水（土）面")
        raft = recorded_by("筏板迎水面保护层50mm未写", paragraph="p2")
        self.assertFalse(_recorded(wall, [raft]))
        self.assertEqual(wall.same_place, [raft.title])
        self.assertTrue(_recorded(wall, [raft, recorded_by("地下室外墙迎水面保护层50mm未写", paragraph="p2")]))
        self.assertTrue(_recorded(requirement("保护层厚度", "≥50mm", "迎水（土）面"), [raft]))  # its own object

    def test_the_paragraph_where_the_plan_writes_a_requirement_does_not_name_its_member(self) -> None:
        written = recorded_by("外墙保护层50mm与图纸不符", paragraph="p1")
        listed = requirement("保护层厚度", "50mm", "地下室外墙", own=frozenset({"p1"}))
        self.assertFalse(_recorded(listed, [written]))
        self.assertEqual(listed.same_place, [written.title])
        self.assertTrue(_recorded(listed, [recorded_by("地下室外墙保护层写成40mm，与图纸50mm不符", paragraph="p4")]))

    def test_naming_the_attribute_without_the_value_or_the_object_is_only_shown(self) -> None:
        def opening() -> _Item:
            return requirement("洞口补强钢筋", "2Φ14", "墙", cites=frozenset({"h:01/20:H7"}))

        general, other = recorded_by("未写洞口补强配筋", paragraph="p7"), recorded_by("梁上开洞位置未写", "图纸要求4Φ18", paragraph="p7")
        named = recorded_by("洞口补强配筋未按图纸写", "图纸要求洞口两侧2Φ14", paragraph="p7")
        listed = opening()
        self.assertFalse(_recorded(listed, [general, other, named]))
        self.assertEqual(listed.same_place, ["洞口补强配筋未按图纸写", "未写洞口补强配筋"])
        cited_too = recorded_by("洞口补强配筋未按图纸写", "图纸要求洞口两侧2Φ14", paragraph="p7", evidence=[cited("H7")])
        listed = opening()
        self.assertFalse(_recorded(listed, [named, cited_too]))  # the handle places it, the wall is not written
        self.assertEqual(listed.same_place, ["洞口补强配筋未按图纸写"])
        self.assertTrue(_recorded(opening(), [recorded_by("墙洞补强配筋未按图纸写", "图纸要求洞口两侧2Φ14", paragraph="p7")]))

    def test_a_title_names_the_attribute_by_name_usual_word_topic_or_a_long_value_word(self) -> None:
        loop = requirement("钢筋牌号", "HPB300", "吊环")
        self.assertTrue(_recorded(loop, [recorded_by("吊环采用光圆钢筋的要求未写", "图纸要求吊环用HPB300，不得冷加工。")]))
        pit = requirement("抗渗等级", "P8", "集水坑")
        self.assertTrue(_recorded(pit, [recorded_by("集水坑与设备坑抗渗要求未写", "图纸要求集水坑P8、设备坑P6。")]))
        joint = requirement("连接方式", "宜（优先）冷挤压或焊接接头", "直径>22mm")
        self.assertTrue(_recorded(joint, [recorded_by("直径>22mm宜用冷挤压或焊接接头，方案写直螺纹")]))
        opening = requirement("开洞位置", "跨中1/3区段", "梁", topic="洞口补强")
        self.assertTrue(_recorded(opening, [recorded_by("洞口补强只写默认做法", "图纸还要求梁上开洞设在跨中1/3区段，方案未写。")]))
        grade = requirement("抗震等级", "三级")
        background = recorded_by("框架梁加密区取2hb，与三级抗震的1.5hb不符", "本工程三级抗震，加密区应取1.5hb。")
        self.assertFalse(_recorded(grade, [background]))  # a short value in a title is background
        self.assertTrue(_recorded(grade, [background, recorded_by("方案未写本工程抗震等级", "图纸为三级。")]))

    def test_a_shared_handle_does_not_record_another_matter(self) -> None:
        grade = requirement("机械连接接头等级", "A级接头", "机械连接接头", topic="钢筋连接方式与接头位置",
                            cites=frozenset({"h:02/20:H9"}))
        welding = recorded_by("柱纵筋改用电渣压力焊，与图纸等强对接焊不符", "图纸写柱纵筋宜用机械连接（A级接头）或等强对接焊。",
                              label="柱纵筋连接工艺", evidence=[cited("H9", "02/20")])
        self.assertFalse(_recorded(grade, [welding]))
        self.assertEqual(grade.same_place, [welding.title])
        self.assertTrue(_recorded(grade, [welding, recorded_by("机械连接接头等级写成1级，与图纸A级接头不符", paragraph="p5")]))

    def test_a_member_quoted_as_background_is_not_recorded(self) -> None:
        background = recorded_by("筏板大体积混凝土判定口径与图纸不符", "FB1板厚600mm、板底标高-3.100m，按图纸属大体积混凝土。",
                                 label="大体积判定口径", paragraph="")
        written = recorded_by("未写筏板FB1板厚与板底标高", "FB1板厚600mm、板底标高-3.100m，方案未写。", paragraph="")
        for parameter in ("板厚", "板底标高"):
            listed = member(parameter, "FB1")
            self.assertFalse(_recorded(listed, [background]), parameter)
            self.assertEqual(listed.same_place, [background.title], parameter)
            self.assertTrue(_recorded(listed, [background, written]), parameter)

    def test_the_same_matter_under_another_handle_is_recorded(self) -> None:
        pit = requirement("抗渗等级", "P8", "集水坑", cites=frozenset({"h:03/20:H5"}))
        written = recorded_by("抗渗等级只写了外墙，集水坑与设备坑未写", "图纸要求集水坑P8、设备坑P6，方案只写了外墙P6。",
                              paragraph="p3", evidence=[cited("H1", "01/20")])
        self.assertTrue(_recorded(pit, [written]))

    def test_a_cited_handle_or_fact_only_helps_to_place_it(self) -> None:
        def wall() -> _Item:
            return requirement("保护层厚度", "50mm", "地下室外墙", cites=frozenset({"h:01/20:H2", "f:ground.x:1"}))

        unplaced = recorded_by("保护层50mm未写", paragraph="")
        for evidence in ([cited("h2")], [cited("", "02/20", "ground.x:1@3")]):
            listed = wall()
            placed = recorded_by("外墙保护层50mm未写", "方案未写。", paragraph="", evidence=evidence)
            self.assertFalse(_recorded(listed, [unplaced, placed]), evidence)
            self.assertEqual(listed.same_place, [placed.title, unplaced.title], evidence)  # pointing at it comes first
        for evidence in ([{**cited("H2"), "auto_added": True}], [cited("H2", "02/20")]):
            listed = wall()
            self.assertFalse(_recorded(listed, [unplaced, recorded_by("保护层50mm未写", "方案未写。", paragraph="", evidence=evidence)]))
            self.assertEqual(listed.same_place, ["保护层50mm未写"], evidence)
        pouring = recorded_by("混凝土浇筑顺序未写", "外墙保护层50mm见图。", paragraph="", evidence=[cited("H2")])
        self.assertFalse(_recorded(wall(), [pouring]))
        self.assertTrue(_recorded(wall(), [recorded_by("地下室外墙保护层50mm未写", paragraph="")]))

    def test_members_the_reason_cites_from_the_drawings_are_not_the_problems_object(self) -> None:
        roof = requirement("抗渗等级", "P6", "顶板、梁；水池", cites=frozenset({"h:03/20:K1"}))
        raft = recorded_by(
            "水池底板与土接触面抗渗等级方案未写",
            "03/20 说明写顶板、梁抗渗P6，底板与土接触面P6。方案只写了“地下室P8”，未对水池底板写明抗渗等级。",
            evidence=[cited("K1", "03/20")],
        )
        self.assertFalse(_recorded(roof, [raft]))  # same drawing, handle and value, another member
        self.assertEqual(roof.same_place, [raft.title])
        self.assertFalse(_recorded(roof, [recorded_by("水池顶板抗渗P6方案未写")]))  # one of two parallel members
        self.assertTrue(_recorded(roof, [recorded_by("水池顶板抗渗P6方案未写", evidence=[cited("K1", "03/20")])]))  # citing it
        self.assertTrue(_recorded(roof, [recorded_by("水池顶板与梁抗渗P6方案未写")]))
        drawn = "图纸要求水池顶板、梁P6，电梯井P6。方案只写了垫层一行。"
        self.assertTrue(_recorded(roof, [recorded_by("抗渗等级方案全文未写", drawn)]))  # naming no member: all it lists
        self.assertFalse(_recorded(roof, [recorded_by("筏板抗渗等级方案未写", drawn)]))
        self.assertTrue(_recorded(roof, [recorded_by("筏板抗渗等级方案未写", drawn, suggestion="补写筏板与水池顶板、梁的P6。")]))

        beams = requirement("保护层厚度", "25mm", "梁、柱；地下室")
        floor = recorded_by(
            "底板顶面保护层方案未写",
            "02/20 要求底板顶面25mm，网片按梁、柱边外延300；地下室底板非迎水面20mm。方案只写了垫块，没有底板保护层数值。",
        )
        self.assertFalse(_recorded(beams, [floor]))
        self.assertTrue(_recorded(beams, [recorded_by("地下室梁、柱保护层25mm未写")]))
        self.assertTrue(_recorded(beams, [recorded_by("保护层厚度未写", "图纸要求25mm。方案没写梁、柱的保护层厚度。")]))

        shaft = requirement("抗渗等级", "P6", "电梯井")
        undecided = recorded_by("筏板抗渗等级未定", "02/20 写筏板P8，01/20 写电梯井P6。方案正文没写筏板抗渗等级，需设计确认。")
        self.assertFalse(_recorded(shaft, [undecided]))
        quoted = recorded_by("底板抗渗等级未写", "01/20 要求电梯井P6。方案只写“电梯井、集水坑底板按图施工”，没写底板抗渗等级。")
        self.assertFalse(_recorded(shaft, [quoted]))  # the plan's own words, quoted
        self.assertTrue(_recorded(shaft, [undecided, recorded_by("电梯井抗渗等级P6方案未写")]))

    def test_a_list_of_members_is_written_whole_but_for_one_of_three(self) -> None:
        sides = requirement("抗渗等级", "P6", "基础、外墙、柱；水池；迎水（土）面")
        self.assertTrue(_recorded(sides, [recorded_by("水池基础与外墙迎土面抗渗P6未写")]))
        self.assertFalse(_recorded(sides, [recorded_by("水池基础迎土面抗渗P6未写")]))
        self.assertFalse(_recorded(sides, [recorded_by("基础与外墙迎土面抗渗P6未写")]))  # the part is not written
        by_class = requirement("保护层厚度", "I 20mm，IIa 25mm，IIb 35mm", "梁、柱、条形构件；环境类别I/IIa/IIb")
        values = "方案未写：一类20mm、二a 25mm、二b 35mm。"
        self.assertTrue(_recorded(by_class, [recorded_by("梁柱保护层未按环境类别写", values)]))
        self.assertTrue(_recorded(by_class, [recorded_by("条形构件保护层未按环境类别写", values)]))
        self.assertFalse(_recorded(by_class, [recorded_by("梁保护层未按环境类别写", values)]))

    def test_a_title_naming_only_a_region_is_about_all_its_wording_lists(self) -> None:
        pool = requirement("保护层厚度", "50mm", "底板、外墙；水池；迎水（土）面")
        drawn = "图纸要求水池底板与外墙迎水面50mm。方案没有数值。"
        self.assertTrue(_recorded(pool, [recorded_by("地下室与迎水面保护层数值方案未写", drawn)]))
        self.assertFalse(_recorded(pool, [recorded_by("电梯井保护层数值方案未写", drawn)]))  # a part of its own
        bars = requirement("保护层厚度", "≥钢筋公称直径", "纵向钢筋")
        self.assertTrue(_recorded(bars, [recorded_by("保护层数值方案未写", "图纸要求受力筋保护层不小于钢筋公称直径。")]))
        self.assertFalse(_recorded(bars, [recorded_by("保护层数值方案未写", "图纸要求箍筋保护层不小于钢筋公称直径。")]))

    def test_lengths_are_compared_in_millimetres(self) -> None:
        for facet, drawn, written in (("净高", "≥2100mm", "支架净高图纸要求2.1m"), ("底标高", "-3.100m", "底标高写成-3100mm"),
                                      ("外露长度", "250cm", "插筋外露长度2500mm")):
            self.assertTrue(_recorded(requirement(facet, drawn), [recorded_by(written)]), drawn)
        self.assertFalse(_recorded(requirement("净高", "≥200mm"), [recorded_by("支架净高图纸要求2000mm")]))
        self.assertEqual(_terms("第3排", every=True), _Terms(every=True))  # small bare numbers are no terms
        self.assertTrue(_recorded(requirement("入模温度", "≥5°C"), [recorded_by("入模温度5°C未写")]))

    def test_a_drawing_value_is_named_term_by_term(self) -> None:
        by_class = requirement("保护层厚度", "I 15mm，IIa 20mm，IIb 25mm")
        self.assertEqual(by_class.terms.codes, ("15", "20", "25"))  # IIa is a class, not a code
        self.assertFalse(_recorded(by_class, [recorded_by("保护层未写", "基础底板迎水面50mm、非迎水面20mm、梁柱25mm")]))
        self.assertTrue(_recorded(by_class, [recorded_by("保护层未按环境类别分档", "一类 15mm、二a 20mm、二b 25mm")]))
        self.assertFalse(_recorded(requirement("保护层厚度", "I 15mm"), [recorded_by("板保护层与板厚不符", "板厚 115mm")]))
        joint = requirement("连接方式", "宜（优先）冷挤压或焊接接头")
        self.assertEqual(joint.terms.words, ("冷挤压", "焊接接头"))  # a modal word names nothing
        self.assertFalse(_recorded(joint, [recorded_by("梁柱连接应优先采用机械连接或等强对接焊，方案写电渣压力焊")]))
        lap = requirement("搭接长度", "按受拉接头处理", "地下室")
        self.assertTrue(_recorded(lap, [recorded_by("地下室搭接均按受拉接头处理未写")]))

    def test_atlas_numbers(self) -> None:
        volume = requirement("搭接长度取值依据", "16G101-1 第55页")  # the page is a locator, not a term
        self.assertTrue(_recorded(volume, [recorded_by("搭接长度应按16G101-1取值，方案写22G101-1")]))
        self.assertFalse(_recorded(volume, [recorded_by("搭接长度应按16G101取值")]))
        self.assertFalse(_recorded(volume, [recorded_by("搭接应按22G101-1取值")]))
        self.assertTrue(_recorded(requirement("搭接长度取值依据", "16G101 第61页"), [recorded_by("搭接应按16G101-1取值")]))

    def test_a_member_is_named_by_its_mark_and_parameter(self) -> None:
        grade = member("混凝土强度等级", "FB1")
        self.assertTrue(_recorded(grade, [recorded_by("未写筏板FB01的混凝土等级C35", paragraph="")]))
        self.assertFalse(_recorded(grade, [recorded_by("未写筏板FB01的混凝土C35", paragraph="")]))
        self.assertFalse(_recorded(grade, [recorded_by("未写筏板FB10的混凝土等级C35", paragraph="")]))
        self.assertFalse(_recorded(member("板厚", "FB1"), [recorded_by("底板FB-01厚600mm，马凳排距未写", paragraph="")]))

    def test_a_plan_word_is_the_same_place_only_for_a_plan_internal_finding(self) -> None:
        word = item(group="plan_internal", own=frozenset({"p9"}), terms=_terms("某工程"), words=("某工程",))
        self.assertTrue(_recorded(word, [recorded_by("工程名称仍写某工程", category="plan_internal")]))
        self.assertFalse(_recorded(word, [recorded_by("工程名称仍写某工程", category="scope_mismatch")]))


if __name__ == "__main__":
    unittest.main()
