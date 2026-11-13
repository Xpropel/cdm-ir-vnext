"""review.findings.pending (unittest, in-memory plans, drawing facts and a temporary findings store).

What the read-only checks give for a plan, less what the findings store already records: an item recorded
by an open finding drops out; one a finding records only in part (one of two differing values, one of a
member's parameters, one of two drawing notes) or only quotes as background stays, with the finding next to
it when it points at the same place; the same matter under another handle is recorded; a withdrawn finding
records nothing; items left to a reader come after the urged ones; anchors pass the record tool's quote
check; one requirement stated on several drawings is one item whose key holds across drawing batches;
topics, paging, the response budget and input checks; the same call in one session answered as before
until the findings change; the matching rule (object, then attribute and value) field by field; and the
registration in catalog, constitution, DSH, renderer and the review flow.

Run::
    python -m unittest tests.test_findings_pending -v
"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from docx import Document

from cdm_ir.capabilities import findings_pending_tools, wall_hints
from cdm_ir.capabilities.catalog import CONSTITUTION_CAPABILITY_IDS, _catalog_specs
from cdm_ir.capabilities.column_slab_tools import SLAB_INSTANCE_KIND
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.findings_pending_tools import (
    GROUPS,
    OVERVIEW_ID,
    PENDING_ID,
    _Finding,
    _finding,
    _Item,
    _objects,
    _one_place,
    _reach,
    _recorded,
    _scan_items,
    _Terms,
    _terms,
    _titled,
    make_findings_pending_executor,
)
from cdm_ir.capabilities.review_findings_tools import find_quote, plan_text_rows
from cdm_ir.plan.consistency import KIND_MAGNITUDE, KIND_MATERIAL, KIND_OVERVIEW, KIND_PLACEHOLDER, KIND_VALUES
from cdm_ir.disciplines.structure.extractors.contracts import make_candidate, make_source, make_subject
from cdm_ir.kernel import RecordScope
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox, parse_inbox_document_cached
from cdm_ir.review.findings_store import ReviewFindingsStore
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint
from tests.test_review_flow_hints import WALL_ROWS, Overlay, info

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
LADDER = ("竖向梯子筋采用φ12钢筋焊接而成。沿墙高在梯子筋上设三道顶模棍，长度等于墙厚减2mm，"
          "顶模棍端头刷防锈漆（长度为保护层厚度），梯子筋按2m间距放置。")
WALL_CATALOG = {"W2": info("W2", "07/12")}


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

    def run_tool(self, parameters: dict | None = None, *, store=None, records=None, data: bytes | None = None,
                 session: str = "s", overlay=None) -> dict:
        execute = make_findings_pending_executor(
            findings_store=self.store if store is None else store,
            plan_inbox=MemoryPlanInbox([inbox_document(data or plan_docx(*PLAN))]),
            bound_index=GroundRows(GROUND if records is None else records), image_reads=Reads(), assist_overlay=overlay,
        )
        context = SimpleNamespace(scope=SCOPE, index=None, session_ref=session, action=None)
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

    def test_one_requirement_on_several_drawings_is_one_item(self) -> None:
        notes = [note(5, "迎水面钢筋保护层厚度不应小于50mm。"), note(6, "地下室外墙迎水面钢筋保护层厚度不应小于50mm。", "D2"),
                 note(7, "底板、外墙迎水面钢筋保护层厚度不应小于50mm。", "D3")]
        every = {"drawing_ids": ["D1", "D2", "D3"]}
        [merged] = [item for ref, item in self.listed(self.run_tool(every, records=notes)).items() if ref.startswith("concrete_cover")]
        self.assertEqual(merged["ref"], "concrete_cover 第 1、2、3 项")
        self.assertIn("3 张图写同一要求", merged["what"])
        self.assertEqual([entry["drawing_id"] for entry in merged["evidence"]], ["01/20", "02/20", "03/20"])
        self.record(finding(1, "地下室外墙迎水面保护层50mm未写", "图纸要求地下室外墙迎水面钢筋保护层50mm，方案未写。",
                            category="missing_in_plan"))
        self.assertIn(merged["ref"], self.listed(self.run_tool(every, records=notes)))  # one drawing's member only
        self.record(finding(2, "迎水面钢筋保护层50mm方案未写", "图纸要求迎水面钢筋保护层不小于50mm，方案未写。",
                            category="missing_in_plan"))
        self.assertNotIn(merged["ref"], self.listed(self.run_tool(every, records=notes)))  # the requirement itself

    def test_without_drawing_ids_every_drawing_is_listed(self) -> None:
        notes = [note(5, "迎水面钢筋保护层厚度不应小于50mm。"), note(6, "地下室外墙迎水面钢筋保护层厚度不应小于50mm。", "D2"),
                 note(7, "底板、外墙迎水面钢筋保护层厚度不应小于50mm。", "D3")]
        whole = self.run_tool({"drawing_ids": None}, records=notes)
        [merged] = [item for ref, item in self.listed(whole).items() if ref.startswith("concrete_cover")]
        self.assertEqual([entry["drawing_id"] for entry in merged["evidence"]], ["01/20", "02/20", "03/20"])
        self.assertFalse([line for line in whole["warnings"] if "不在所给图纸上" in line])
        named = self.run_tool({"drawing_ids": ["D1"]}, records=notes)
        self.assertTrue([line for line in named["warnings"] if "不在所给图纸上" in line])

    def test_one_requirement_on_several_drawings_is_recorded_on_a_place_of_each(self) -> None:
        notes = [note(5, "迎水面钢筋保护层厚度不应小于50mm。"), note(6, "地下室外墙迎水面钢筋保护层厚度不应小于50mm。", "D2"),
                 note(7, "底板、外墙迎水面钢筋保护层厚度不应小于50mm。", "D3")]
        every = {"drawing_ids": ["D1", "D2", "D3"]}
        self.record(finding(1, "地下室外墙与底板迎水面保护层50mm未写", "方案未写。", category="missing_in_plan"))
        self.assertEqual([ref for ref in self.listed(self.run_tool(every, records=notes)) if ref.startswith("concrete_cover")], [])

    def test_a_key_follows_its_requirement_across_drawing_batches(self) -> None:
        notes = [note(5, "迎水面钢筋保护层厚度不应小于50mm。"), note(6, "地下室外墙迎水面钢筋保护层厚度不应小于50mm。", "D2"),
                 note(7, "底板、外墙迎水面钢筋保护层厚度不应小于50mm。", "D3")]
        keys = []
        for batch in (["D1"], ["D2", "D3"], ["D1", "D2", "D3"]):
            found = self.listed(self.run_tool({"drawing_ids": batch}, records=notes, session=self.id()))
            keys += [(item["ref"], item["key"]) for ref, item in found.items() if ref.startswith("concrete_cover")]
        self.assertEqual([ref for ref, _key in keys], ["concrete_cover 第 1 项", "concrete_cover 第 1、2 项", "concrete_cover 第 1、2、3 项"])
        self.assertEqual(len({key for _ref, key in keys}), 1, keys)
        self.record({**finding(1, "保护层厚度未写", "方案未写。", category="missing_in_plan"),
                     "source_finding_id": f"{PENDING_ID}:{keys[0][1]}"})
        for batch in (["D2"], ["D1", "D2", "D3"]):
            found = self.listed(self.run_tool({"drawing_ids": batch}, records=notes, session=self.id()))
            self.assertEqual([ref for ref in found if ref.startswith("concrete_cover")], [], batch)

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

    def walled(self, *paragraphs: str, topics=("bar_supports",), rows=WALL_ROWS, overlay: bool = True) -> list[dict]:
        """The wall items listed for the plan with ``paragraphs`` added, the wall tool's reading ``rows`` stored."""

        data = plan_docx(*PLAN, *paragraphs)
        self.parsed = parse_inbox_document_cached(inbox_document(data))
        with mock.patch.object(wall_hints, "drawing_catalog", return_value=WALL_CATALOG):
            result = self.run_tool({"topics": list(topics), "drawing_ids": None}, data=data,
                                   overlay=Overlay(rows) if overlay else None)
        self.assertEqual(result["status"], "ok", result)
        return [item for item in result["data"]["pending"] + result["data"]["review"] if item["source"] == wall_hints.WALL_TOOL]

    def test_a_practice_sized_by_the_wall_is_listed_with_the_verified_walls(self) -> None:
        (wall,) = self.walled(LADDER)
        self.assertEqual((wall["topic"], wall["verdict"], wall["category"], wall["severity"]),
                         ("bar_supports", "plan_scope_unbound", "scope_mismatch", "medium"))
        self.assertIn("长度等于墙厚减2mm", wall["plan_anchor"]["quote"])
        self.assertIn("07/12 Q-1厚300mm、Q-2厚250mm（基础顶面至标高-0.050m）", wall["what"])
        self.assertEqual([(entry["drawing_id"], entry["handles"]) for entry in wall["evidence"]], [("W2", ["A1", "A2", "B1"])])
        made = findings_pending_tools.accepted(findings_pending_tools.pending_item(PROJECT_REF, "s", ENTRY_ID, wall["key"]))
        self.assertEqual((made["title"], made["category"]), ("梯子筋按墙厚的做法未落到图纸的墙（Q-1、Q-2）", "scope_mismatch"))
        self.assertTrue("长度等于墙厚减2mm" in made["reason"] and "Q-2厚250mm" in made["reason"], made["reason"])
        self.assertEqual(made["plan_anchor"], wall["plan_anchor"])
        self.assertEqual(made["evidence"], wall["evidence"])

    def test_no_wall_item_where_the_plan_names_its_walls_or_none_is_verified(self) -> None:
        self.assertEqual(self.walled(LADDER, "地下室剪力墙Q1竖向分布筋C12@150。"), [])  # a mark
        self.assertEqual(self.walled(LADDER, "水池壁300厚，抗渗等级P6。"), [])  # a thickness
        self.assertEqual(self.walled(LADDER, overlay=False), [])
        self.assertEqual(self.walled(LADDER, rows=[]), [])
        self.assertEqual(self.walled(LADDER, topics=("concrete_cover", "rebar_connection")), [])  # its clause names 梯子筋
        self.assertEqual(self.walled("砌体填充墙拉结筋长度等于墙厚减60mm，梯子筋按2m间距放置。"), [])  # walls the tool does not read
        self.assertEqual(self.walled("构造柱尺寸为墙厚x200，梯子筋按2m间距放置。"), [])  # a member sized by the wall
        self.assertEqual(self.walled("止水螺杆长度为墙厚+200mm，两端加焊止水片。", topics=("rebar_connection",)), [])  # 焊 alone

    def test_a_finding_on_the_practice_at_those_walls_records_it(self) -> None:
        self.walled(LADDER)
        self.record(finding(1, "钢筋网片未写", "图纸要求附加钢筋网片，方案未写。", quote="长度等于墙厚减2mm",
                            category="missing_in_plan"))
        (wall,) = self.walled(LADDER)
        self.assertEqual(wall["same_place"], ["钢筋网片未写"])  # the same paragraph, another matter
        self.record(finding(2, "梯子筋未落到墙Q-1、Q-2", "顶模棍长度按墙厚减2mm，没写用于哪些墙。", quote="长度等于墙厚减2mm",
                            category="scope_mismatch"))
        self.assertEqual(self.walled(LADDER), [])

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

    def test_topics_without_plan_internal_keep_the_candidates_bearing_on_them(self) -> None:
        data = chapters_docx()
        laps, place, word = "候选 1（同一参数多个取值）", "候选 2（与工程概况不符的用语）", "候选 3（与工程概况不符的用语）"

        def candidates(parameters: dict) -> set[str]:
            return {ref for ref in self.listed(self.run_tool(parameters, data=data)) if ref.startswith("候选")}

        self.assertEqual(candidates({"topics": ["plan_overview"]}), {place, word})
        self.assertEqual(candidates({"topics": ["plan_overview", "concrete_cover"]}), {place, word})
        self.assertEqual(candidates({"topics": ["lap_anchorage"]}), {laps})  # 搭接长度 names the topic
        self.assertEqual(candidates({"topics": ["concrete_cover"]}), set())
        self.assertEqual(candidates({}), {laps, place, word})
        self.assertEqual(candidates({"topics": ["concrete_cover", "plan_internal"]}), {laps, place, word})
        self.assertEqual(candidates({"topics": ["concrete_cover"], "sections": ["3"]}), {laps})  # the part asked for
        warnings = self.run_tool({"topics": ["concrete_cover"]}, data=data)["warnings"]
        self.assertIn("方案内部另有 3 条候选与所查主题无关，未列出（在方案第 1、2.1、3.1 节）；审到这些章节时传 sections 再调。",
                      warnings)
        self.assertFalse([line for line in self.run_tool({"topics": ["plan_overview"]}, data=data)["warnings"]
                          if "所查主题无关" in line and "第 1、" in line])
        lap = finding(1, "受压搭接长度前后不一", "一处写不小于300mm，另一处写不小于200mm。", quote=LONGER, category="plan_internal")
        paragraph = find_quote(plan_text_rows(parse_inbox_document_cached(inbox_document(data))), LONGER)[0].paragraph_id
        self.store.append([{**lap, "plan_anchor": {**lap["plan_anchor"], "paragraph_id": paragraph}}])
        self.assertIn("方案内部另有 2 条候选与所查主题无关，未列出（在方案第 1、2.1 节）；审到这些章节时传 sections 再调。",
                      self.run_tool({"topics": ["concrete_cover"]}, data=data)["warnings"])

    def test_a_candidate_bears_on_the_overview_or_the_topics_its_words_name(self) -> None:
        def bears(kind: str, statement: str, *values: str) -> set[str]:
            candidate = {"kind": kind, "statement": statement, "values": [{"value": value} for value in values]}
            return set(_scan_items([candidate], [], "1")[0].bears)

        self.assertEqual(bears(KIND_PLACEHOLDER, "方案中出现占位写法“某工程”（2 处）"), {"plan_overview"})
        self.assertEqual(bears(KIND_OVERVIEW, "正文用了学校用语“校内”；工程概况写用途为“车间”"), {"plan_overview"})
        self.assertEqual(bears(KIND_VALUES, "“强度等级”在不同段落写法不一", "C30", "C35"), {"concrete_grade"})
        self.assertEqual(bears(KIND_VALUES, "“入模温度”的下限在不同段落写法不一", "不低于5°C", "不应低于10°C"), set())
        self.assertEqual(bears(KIND_MAGNITUDE, "“Φ12@300钢筋上下各露250cm”中 250cm 合 2500mm"), set())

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
        self.assertEqual(unnamed["status"], "ok")
        self.assertEqual(self.run_tool({"drawing_ids": ["D9"]})["error"]["details"]["reason"], "unknown_drawing")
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
        general = requirement("保护层厚度", "≥50mm", "迎水（土）面", cites=frozenset({"h:01/20:H3"}))
        self.assertFalse(_recorded(general, [raft]))  # the whole project's requirement, not the raft's
        self.assertFalse(_recorded(general, [recorded_by("筏板迎水面保护层50mm未写", paragraph="p2", evidence=[cited("H3")])]))
        self.assertTrue(_recorded(general, [recorded_by("迎水面保护层50mm方案未写", paragraph="p2")]))  # naming no member

    def test_the_projects_requirement_is_also_recorded_where_the_plan_covers_it_in_part(self) -> None:
        general = requirement("抗渗等级", "P8", verdict="plan_covers_subset", written=(("外墙",),))
        self.assertTrue(_recorded(general, [recorded_by("抗渗等级只写到外墙，其余部位未写", "图纸要求本工程P8。")]))
        self.assertTrue(_recorded(general, [recorded_by("抗渗等级P8只覆盖部分部位")]))
        self.assertFalse(_recorded(general, [recorded_by("顶板抗渗P8方案未写", "图纸要求P8。")]))  # one more member of it

    def test_a_value_of_some_environment_classes_alone_is_recorded_with_that_reason(self) -> None:
        slabs = requirement("保护层厚度", "I 15mm，IIa 20mm，IIb 25mm", "板、墙、壳、面形构件", verdict="plan_covers_subset",
                            only=frozenset({"IIa"}))
        table = "图纸01/20耐久性表按环境类别分档：板、墙、壳等面形构件一(Ⅰ)15mm、二a(Ⅱa)20mm、二b(Ⅱb)25mm。"
        title = "板、墙、梁、柱保护层未按环境类别分档，只写了楼梯板20mm"
        listing = recorded_by(title, table + "方案只在5.3.5写楼梯板保护层20mm，未分档。")
        self.assertTrue(_recorded(replace(slabs, only=frozenset()), [listing]))  # no reason to give: recorded
        self.assertFalse(_recorded(slabs, [listing]))
        self.assertEqual(slabs.same_place, [title])
        classes = recorded_by(title, "图纸按环境类别分档，一类环境15mm，二a类环境20mm，二b类环境25mm。方案只写了20mm。")
        self.assertFalse(_recorded(slabs, [classes]))  # the classes listed, none tied to the plan's value
        self.assertTrue(_recorded(slabs, [recorded_by(title, table + "方案楼梯板20mm仅对应二a类环境，一类、二b类的取值未写。")]))
        self.assertTrue(_recorded(slabs, [recorded_by("保护层20mm只对应环境类别IIa", table)]))

    def test_a_title_with_another_grade_of_its_kind_is_about_another_requirement(self) -> None:
        general = requirement("抗渗等级", "P8", verdict="plan_covers_subset", written=(("电梯井",),), said=frozenset({"P8"}))
        self.assertFalse(_recorded(general, [recorded_by("电梯井抗渗等级P6未写", "方案只给电梯基坑写了P8。")]))
        self.assertTrue(_recorded(general, [recorded_by("抗渗等级P8只写到电梯井", "图纸要求本工程P8。")]))
        said = requirement("抗渗等级", "P8", verdict="stated_different", said=frozenset({"P6"}))
        self.assertTrue(_recorded(said, [recorded_by("抗渗等级写成P6", "图纸要求P8。")]))  # what the plan wrote
        rest = requirement("抗渗等级", "P6", "基础、外墙", said=frozenset({"P8"}))
        self.assertTrue(_recorded(rest, [recorded_by("抗渗等级只写电梯基坑P8，其余基础、外墙未写", "图纸基础、外墙为P6。")]))
        bars = requirement("钢筋牌号", "HRB400E", "框架梁")
        self.assertTrue(_recorded(bars, [recorded_by("框架梁钢筋牌号只写HRB400", "图纸要求HRB400E。")]))

    def test_a_material_candidate_is_recorded_by_its_grade_or_old_name_not_a_grade_ending_alike(self) -> None:
        candidate = {"kind": KIND_MATERIAL, "statement": "正文写到“Ⅰ级钢筋”，方案自己的材料表只列 HRB400，没有这一牌号。",
                     "material": "HPB300", "values": [{"value": "Ⅰ级钢筋", "places": [{"paragraph_id": "p3"}]}],
                     "places": [{"paragraph_id": "p1"}]}
        scan = _scan_items([candidate], [], "")[0]
        self.assertFalse(_recorded(scan, [recorded_by("框架梁未写带E钢筋", "图例写明HRB400E级钢筋，材料表只写HRB400。")]))
        self.assertTrue(_recorded(scan, [recorded_by("材料表未列正文用到的Ⅰ级钢筋", "正文写到Ⅰ级钢筋。", category="plan_internal")]))

    def test_an_attribute_is_named_by_its_stem_or_with_its_value_in_one_clause(self) -> None:
        room = requirement("防水等级", "一级", "地下室")
        self.assertTrue(_recorded(room, [recorded_by("地下室防水一级，方案写二级", "图纸要求一级。")]))
        self.assertTrue(_recorded(room, [recorded_by("地下室未按图纸分级", suggestion="按图纸写明地下室防水等级一级。")]))
        self.assertFalse(_recorded(room, [recorded_by("地下室未按图纸分级", "图纸写了防水等级。方案另写一级钢筋。")]))
        seismic = requirement("抗震等级", "三级")
        self.assertFalse(_recorded(seismic, [recorded_by("抗震钢筋进场检验缺总伸长率", "本工程抗震等级为三级。方案只写了强屈比。")]))
        self.assertTrue(_recorded(seismic, [recorded_by("方案未写抗震三级的构造取值")]))
        beams = requirement("保护层厚度", "25mm", "梁、柱")
        self.assertFalse(_recorded(beams, [recorded_by("附加钢筋网片做法未写",
                                                       suggestion="补写梁柱边各延伸300的网宽、网片保护层25mm。")]))
        plain = requirement("钢筋牌号", "HPB300")
        self.assertFalse(_recorded(plain, [recorded_by("钢筋弯钩尺寸前后不一", suggestion="HPB300弯钩平直段统一按3d，并统一牌号叫法。")]))
        self.assertTrue(_recorded(plain, [recorded_by("钢筋材料表不全", suggestion="材料表补列HPB300牌号。")]))
        self.assertFalse(_recorded(requirement("混凝土强度等级", "C30", "地下室"), [recorded_by("地下室混凝土C30未写")]))
        strength = requirement("混凝土强度等级", "C30", "地下室", others=("抗渗等级",))
        self.assertFalse(_recorded(strength, [recorded_by("地下室混凝土抗渗等级方案未写", "方案未写地下室C30、P6的抗渗要求。")]))
        self.assertTrue(_recorded(strength, [recorded_by("地下室混凝土等级方案未写", "图纸要求C30。")]))

    def test_a_plan_internal_finding_does_not_record_what_the_drawings_are_checked_for(self) -> None:
        def area() -> _Item:
            return item(group="plan_overview", source=OVERVIEW_ID, own=frozenset({"p2"}), attribute=_terms("建筑面积", loose=True))

        internal = recorded_by("建筑面积分项之和与合计不闭合", paragraph="p2", category="plan_internal")
        listed = area()
        self.assertFalse(_recorded(listed, [internal]))
        self.assertEqual(listed.same_place, [internal.title])
        self.assertTrue(_recorded(area(), [internal, recorded_by("建筑面积无法用结构图纸核对", paragraph="p2", category="needs_confirmation")]))
        joints = requirement("机械连接接头等级", "A级接头", "机械连接接头")  # the plan's own two notations, on a requirement
        self.assertTrue(_recorded(joints, [recorded_by("机械连接接头等级A级与1级两套写法混用", "方案一处写A级接头，一处写1级接头。",
                                                       category="plan_internal")]))

    def test_the_requirements_own_words_are_not_its_object(self) -> None:
        tie = requirement("洞边构造柱", "洞口≥2100mm设构造柱")
        self.assertTrue(_recorded(tie, [recorded_by("洞边设构造柱的洞口宽度方案写2m，图纸为2.1m", label="构造柱门槛值")]))
        self.assertFalse(_recorded(tie, [recorded_by("圈梁处洞边构造柱门槛写2m", "图纸要求洞口≥2.1m设构造柱。")]))
        edge = requirement("补强筋距洞边", "50mm")
        self.assertTrue(_recorded(edge, [recorded_by("洞口补强未写：补强筋规格、距洞边50mm、梁上开洞位置")]))
        self.assertFalse(_recorded(edge, [recorded_by("梁上开洞补强筋距洞边50mm未写")]))  # the beam's, where it states it
        self.assertTrue(_recorded(tie, [recorded_by("隔墙门洞边构造柱的设置宽度写2m，图纸为2.1m",
                                                    "图纸要求洞口≥2100mm设构造柱，方案写2000mm。")]))  # its number, alone
        general = requirement("抗渗等级", "P8")
        self.assertFalse(_recorded(general, [recorded_by("筏板抗渗等级未写清，图纸P6与P8两种说法并存")]))  # compares, states none
        face = requirement("保护层厚度", "50mm", "迎水面")
        self.assertTrue(_recorded(face, [recorded_by("梁、柱、板、墙的保护层厚度均未写", "图纸迎水面50mm。")]))  # the practice
        self.assertFalse(_recorded(face, [recorded_by("顶板、梁保护层厚度未写", "图纸迎水面50mm。")]))
        self.assertFalse(_recorded(general, [recorded_by("水池底板的板厚、垫层、强度未写", "方案未写水池抗渗等级P8。")]))  # one part's
        joints = requirement("连接方式", "冷挤压或焊接接头", "直径>22mm", verdict="stated_different", written=(("梁",),))
        self.assertTrue(_recorded(joints, [recorded_by("梁纵筋直径≥16一律用直螺纹，与图纸冷挤压或焊接接头不符")]))  # where the plan writes it

    def test_drawings_naming_one_place_for_a_requirement_name_the_same(self) -> None:
        def stated(scope: str) -> _Item:
            return requirement("开洞位置", "跨中1/3区段", scope, reach=_reach(scope))

        self.assertTrue(_one_place([stated("梁"), stated("")]))
        self.assertFalse(_one_place([stated("地下室外墙；迎水（土）面"), stated("底板、外墙；迎水（土）面"), stated("迎水（土）面")]))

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
