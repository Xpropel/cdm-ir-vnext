"""review.findings.pending (unittest, in-memory plans, drawing facts and a temporary findings store).

What the read-only checks give for a plan, less what the findings store already records: an item recorded
by an open finding drops out; one a finding records only in part (one of two differing values, one of a
member's parameters, one of two drawing notes) stays, with the finding next to it when it points at the same
place; a withdrawn finding records nothing; items left to a reader come after the urged ones; anchors pass
the record tool's quote check; topics, paging, the response budget and input checks; the matching rule
field by field; and the registration in catalog, constitution, DSH, renderer and the review flow.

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
    _recorded,
    _terms,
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
        return execute({"inbox_entry_id": ENTRY_ID, **(parameters or {})}, context)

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
        self.assertEqual(missing({"inbox_entry_id": ENTRY_ID}, None)["error"]["code"], "not_found")
        no_store = make_findings_pending_executor(plan_inbox=MemoryPlanInbox([inbox_document(plan_docx(*PLAN))]))
        self.assertEqual(no_store({"inbox_entry_id": ENTRY_ID}, None)["error"]["code"], "precondition_missing")
        no_index = make_findings_pending_executor(
            findings_store=self.store, plan_inbox=MemoryPlanInbox([inbox_document(plan_docx(*PLAN))]),
        )({"inbox_entry_id": ENTRY_ID}, SimpleNamespace(scope=SCOPE, index=None))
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
        self.assertIn("逐条决定记或不记", load_l2_hint(PENDING_ID))
        for flow in (PENDING_ID, "review.full_plan_against_drawings", "review.findings.record"):
            text = load_l2_hint(flow)
            self.assertIn("要读原文判断：能确认的照记，确认不了的不记，并在答复里一句话说明", text, flow)
            if flow != PENDING_ID:
                self.assertLess(text.index(PENDING_ID), text.rindex("ui.reveal_findings"), flow)


def item(**changes) -> _Item:
    fields = dict(
        group="concrete_cover", source="review.requirements_against_plan", ref="x", verdict="not_mentioned", what="",
        urged=True, category="missing_in_plan", severity="medium", anchor=None, anchor_note="", evidence=[],
        paragraphs=frozenset({"p1"}), cites=frozenset(), terms=_terms("50mm"),
    )
    fields.update(changes)
    return _Item(**fields)


def recorded_by(text: str, *, paragraph: str = "p1", evidence=(), category: str = "missing_in_plan") -> _Finding:
    return _finding({"title": text, "reason": "", "category": category,
                     "plan_anchor": {"paragraph_id": paragraph}, "evidence": list(evidence)}, {})


class MatchingRuleTests(unittest.TestCase):
    """The rule field by field: the same place (paragraph, handle, fact, mark, word) and the same matter."""

    def test_the_same_place_without_the_same_matter_is_only_shown(self) -> None:
        listed = item()
        self.assertFalse(_recorded(listed, [recorded_by("楼梯板保护层只写了20mm")]))
        self.assertEqual(listed.same_place, ["楼梯板保护层只写了20mm"])
        self.assertTrue(_recorded(item(), [recorded_by("外墙迎水面保护层50mm未写")]))
        self.assertFalse(_recorded(item(), [recorded_by("外墙迎水面保护层50mm未写", paragraph="p2")]))

    def test_lengths_are_compared_in_millimetres(self) -> None:
        for drawn, written in (("≥2100mm", "图纸要求2.1m"), ("-3.100m", "写成-3100mm"), ("250cm", "露出2500mm")):
            self.assertTrue(_recorded(item(terms=_terms(drawn)), [recorded_by(written)]), drawn)
        self.assertFalse(_recorded(item(terms=_terms("≥200mm")), [recorded_by("图纸要求2000mm")]))
        self.assertFalse(_recorded(item(terms=_terms("第3排")), [recorded_by("见第3页")]))  # small bare numbers
        self.assertTrue(_recorded(item(terms=_terms("不应低于5°C")), [recorded_by("入模温度5°C未写")]))

    def test_numbers_are_read_with_their_spaces(self) -> None:
        by_class = item(terms=_terms("I 15mm，IIa 20mm，IIb 25mm"))
        self.assertTrue(_recorded(by_class, [recorded_by("按环境类别给保护层：一类 15mm、二a 20mm")]))
        self.assertFalse(_recorded(item(terms=_terms("I 15mm")), [recorded_by("板厚 115mm")]))

    def test_naming_only_the_facet_is_shown_but_records_nothing(self) -> None:
        opening = dict(paragraphs=frozenset(), cites=frozenset({"h:01/20:H7"}), terms=_terms("2Φ14", every=True),
                       facet="洞口补强钢筋")
        general, other = recorded_by("未写洞口补强配筋", paragraph="p7"), recorded_by("梁上开洞位置未写4Φ18", paragraph="p7")
        named = recorded_by("未写洞口补强配筋：图纸要求洞口两侧2Φ14", paragraph="p7")
        listed = item(**opening)
        self.assertFalse(_recorded(listed, [general, other, named]))
        self.assertEqual(listed.same_place, ["未写洞口补强配筋：图纸要求洞口两侧2Φ14", "未写洞口补强配筋"])
        cited_too = recorded_by("未写洞口补强配筋：图纸要求洞口两侧2Φ14", paragraph="p7", evidence=[cited("H7")])
        self.assertTrue(_recorded(item(**opening), [cited_too]))

    def test_a_drawing_value_is_named_term_by_term(self) -> None:
        by_class = item(terms=_terms("I 15mm，IIa 20mm，IIb 25mm", every=True))
        self.assertFalse(_recorded(by_class, [recorded_by("基础底板迎水面50mm、非迎水面20mm、梁柱25mm未写")]))
        self.assertTrue(_recorded(item(terms=by_class.terms), [recorded_by("一类15mm、二a 20mm、二b 25mm未分档")]))
        joint = item(terms=_terms("宜（优先）冷挤压或焊接接头", every=True))
        self.assertEqual(joint.terms.words, ("冷挤压", "焊接接头"))  # a modal word names nothing
        self.assertFalse(_recorded(joint, [recorded_by("梁柱接头应优先采用机械连接或等强对接焊，方案写电渣压力焊")]))
        self.assertTrue(_recorded(item(terms=joint.terms), [recorded_by("直径>22mm宜用冷挤压或焊接接头，方案写直螺纹")]))
        atlas = item(terms=_terms("16G101-1 第55页", every=True))  # the page is a locator, not a term
        self.assertTrue(_recorded(atlas, [recorded_by("搭接长度应按16G101-1取值，方案写22G101-1")]))
        self.assertFalse(_recorded(item(terms=atlas.terms), [recorded_by("搭接长度应按16G101取值")]))

    def test_codes_atlases_and_value_words(self) -> None:
        self.assertTrue(_recorded(item(terms=_terms("16G101 第61页")), [recorded_by("应按16G101-1取值")]))
        self.assertFalse(_recorded(item(terms=_terms("16G101-1 第55页")), [recorded_by("应按22G101-1取值")]))
        self.assertTrue(_recorded(item(terms=_terms("C30P6")), [recorded_by("抗渗等级P6未写")]))
        self.assertTrue(_recorded(item(terms=_terms("按受拉接头处理")), [recorded_by("地下室搭接均按受拉接头处理未写")]))
        self.assertFalse(_recorded(item(terms=_terms("宜（优先）冷挤压或焊接接头")), [recorded_by("柱纵筋焊接与图纸接头做法不符")]))

    def test_a_cited_handle_or_fact_is_the_same_place(self) -> None:
        listed = item(paragraphs=frozenset(), cites=frozenset({"h:01/20:H2", "f:ground.x:1"}))
        self.assertTrue(_recorded(listed, [recorded_by("50mm未写", paragraph="", evidence=[cited("h2")])]))
        self.assertTrue(_recorded(listed, [recorded_by("50mm未写", paragraph="", evidence=[cited("", "02/20", "ground.x:1@3")])]))
        spread = {**cited("H2"), "auto_added": True}
        self.assertFalse(_recorded(listed, [recorded_by("50mm未写", paragraph="", evidence=[spread])]))
        self.assertFalse(_recorded(listed, [recorded_by("50mm未写", paragraph="", evidence=[cited("H2", "02/20")])]))

    def test_a_member_is_named_by_its_mark_and_parameter(self) -> None:
        member = item(group="members", paragraphs=frozenset(), marks=("BPB1",), terms=_terms("混凝土强度等级", loose=True))
        self.assertTrue(_recorded(member, [recorded_by("未写筏板BPB01的混凝土等级C35", paragraph="")]))
        self.assertFalse(_recorded(member, [recorded_by("未写筏板BPB01的混凝土C35", paragraph="")]))
        self.assertFalse(_recorded(member, [recorded_by("未写筏板BPB10的混凝土等级C35", paragraph="")]))
        thickness = item(group="members", paragraphs=frozenset(), marks=("BPB1",), terms=_terms("板厚", loose=True))
        self.assertFalse(_recorded(thickness, [recorded_by("底板BPB-01厚600mm，马凳排距未写", paragraph="")]))

    def test_a_plan_word_is_the_same_place_only_for_a_plan_internal_finding(self) -> None:
        word = item(group="plan_internal", paragraphs=frozenset({"p9"}), terms=_terms("某工程"), words=("某工程",))
        self.assertTrue(_recorded(word, [recorded_by("工程名称仍写某工程", paragraph="p1", category="plan_internal")]))
        self.assertFalse(_recorded(word, [recorded_by("工程名称仍写某工程", paragraph="p1", category="scope_mismatch")]))


if __name__ == "__main__":
    unittest.main()
