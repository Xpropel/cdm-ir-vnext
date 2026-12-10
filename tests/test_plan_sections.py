"""Plan section attribution (unittest, temp dirs only).

Covers the docx chapter parser (TOC blocks and TOC fields never become
headings; headings by style, then TOC entry, then numbering), the shared parse
behind plan.read / find_quote / plan.intake facts / plan.sections /
plan.search, the plan.read page clamp, parse-version generations, and — when
the file is on this machine — the real concrete plan.

Run::
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from docx import Document
from docx.oxml import parse_xml
from jsonschema import Draft202012Validator

from cdm_ir.capabilities.catalog import _catalog_specs
from cdm_ir.capabilities.ground_writer import CapabilityGroundWriter
from cdm_ir.capabilities.paging import clamp_page_limit
from cdm_ir.capabilities.plan_tools import (
    STALE_PARSE_WARNING,
    make_plan_intake_executor,
    make_plan_list_executor,
    make_plan_read_executor,
    make_plan_search_executor,
    make_plan_sections_executor,
)
from cdm_ir.capabilities.review_findings_tools import find_quote, plan_text_rows
from cdm_ir.ground import GroundStore
from cdm_ir.ground.index import GroundIndex, update_ground_index
from cdm_ir.kernel import RecordScope
from cdm_ir.plan.chapter_tree import PLAN_PARSE_VERSION, build_chapter_tree, section_trails
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox, parse_inbox_document_cached
from cdm_ir.plan.parse_docx import parse_docx_bytes, parse_docx_path

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECT_REF = "project:sections"
SCOPE = RecordScope(project_ref=PROJECT_REF)
ENTRY_ID = "inbox:reference:5ec710115ec71011"
W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
ADMIXTURE = "6) 掺合料。基础筏板属大体积混凝土,需添加粉煤灰的掺量约为15%-20%。"
# 真实施工方案不进仓库：把路径放进 CDM_IR_TEST_REAL_PLAN 才会执行这些用例。
REAL_PLANS = (
    Path(os.environ["CDM_IR_TEST_REAL_PLAN"]) if os.environ.get("CDM_IR_TEST_REAL_PLAN") else Path("/nonexistent"),
    REPO_ROOT / ".runtime" / "desktop-projects" / "official-structure" / "inbox" / "references" / "file.docx",
)
TOC_ENTRIES = (
    ("一、工程概况", "1"),
    ("1.1项目概况", "1"),
    ("三、施工部署", "3"),
    ("3.1混凝土质量要求", "3"),
    ("3.2混凝土浇筑", "4"),
)


def _run(text: str) -> str:
    return f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'


def _toc_line(title: str, page: str, *, before: str = "", after: str = "") -> str:
    return f"<w:p {W_NS}>{before}{_run(title)}<w:r><w:tab/></w:r>{_run(page)}{after}</w:p>"


def toc_block(document: Document, *, field: bool) -> None:
    """Insert a TOC after the last paragraph: an SDT block, or a bare TOC field."""

    anchor = document.paragraphs[-1]._p
    if not field:
        lines = "".join(_toc_line(title, page) for title, page in TOC_ENTRIES)
        anchor.addnext(parse_xml(
            f"<w:sdt {W_NS}><w:sdtPr><w:docPartObj>"
            '<w:docPartGallery w:val="Table of Contents"/><w:docPartUnique/>'
            f"</w:docPartObj></w:sdtPr><w:sdtContent><w:p>{_run('目录')}</w:p>{lines}"
            "</w:sdtContent></w:sdt>"
        ))
        return
    begin = (
        '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        '<w:r><w:instrText xml:space="preserve"> TOC \\o "1-3" \\h \\z \\u </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
    )
    end = '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
    last = len(TOC_ENTRIES) - 1
    for position, (title, page) in enumerate(TOC_ENTRIES):
        element = parse_xml(_toc_line(
            title, page,
            before=begin if position == 0 else "",
            after=end if position == last else "",
        ))
        anchor.addnext(element)
        anchor = element


def plan_docx(*, field_toc: bool = False) -> bytes:
    """Cover, TOC, then headings in every form the parser must handle."""

    document = Document()
    document.add_paragraph("混凝土工程施工方案", style="Title")
    document.add_paragraph("水池筏板专项方案", style="Heading 1")
    document.add_paragraph("某建设集团有限公司")
    toc_block(document, field=field_toc)
    document.add_paragraph("一、工程概况")
    document.add_paragraph("1.1项目概况", style="Heading 2")
    document.add_paragraph("本工程为水池及附属用房，地下一层。")
    document.add_paragraph("二、编制依据")
    document.add_paragraph("《混凝土结构工程施工规范》GB50666-2011。")
    document.add_paragraph("三、施工部署", style="Heading 1")
    document.add_paragraph("3.1 混凝土质量要求", style="Heading 2")
    document.add_paragraph("基础筏板混凝土强度等级C35，抗渗等级P6。")
    document.add_paragraph("KZ1柱混凝土强度等级C35，坍落度180mm。")
    document.add_paragraph(ADMIXTURE)
    document.add_paragraph("3.5m厚垫层采用C15混凝土。")
    document.add_paragraph("3.2混凝土浇筑")
    document.add_paragraph("混凝土浇筑后12h内覆盖养护，养护时间不少于14天。")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def inbox_document(data: bytes, *, entry_id: str = ENTRY_ID) -> InboxDocument:
    return InboxDocument(
        entry_id=entry_id,
        stored_name="file.docx",
        title="混凝土工程施工方案",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        sha256=hashlib.sha256(data).hexdigest(),
        bytes=len(data),
        original_name="混凝土工程施工方案.docx",
        suffix=".docx",
        data=data,
        received_at="2026-11-10T00:00:00+00:00",
    )


def paragraph_of(plan, prefix: str):
    return next(item for item in plan.paragraphs if item.text.startswith(prefix))


class DocxSectionParseTests(unittest.TestCase):
    EXPECTED = {
        "1": ("一、工程概况", "一、工程概况"),
        "1.1": ("1.1项目概况", "一、工程概况/1.1项目概况"),
        "2": ("二、编制依据", "二、编制依据"),
        "3": ("三、施工部署", "三、施工部署"),
        "3.1": ("3.1混凝土质量要求", "三、施工部署/3.1混凝土质量要求"),
        "3.2": ("3.2混凝土浇筑", "三、施工部署/3.2混凝土浇筑"),
    }

    def assert_sections(self, plan) -> None:
        self.assertEqual(
            {section.path: (section.label, section.trail) for section in plan.sections},
            self.EXPECTED,
        )
        self.assertEqual(plan.title, "混凝土工程施工方案")
        texts = [item.text for item in plan.paragraphs]
        self.assertFalse([text for text in texts if "\t" in text or text == "目录"], texts)
        admixture = paragraph_of(plan, "6) 掺合料")
        self.assertEqual(
            (admixture.section_path, admixture.section_label), ("3.1", "3.1混凝土质量要求"),
        )
        self.assertEqual(paragraph_of(plan, "3.5m厚垫层").section_path, "3.1")
        self.assertEqual(paragraph_of(plan, "《混凝土结构").section_path, "2")
        self.assertEqual(section_trails(plan)["3.1"], "三、施工部署/3.1混凝土质量要求")

    def test_toc_block_is_dropped_and_headings_get_paths(self) -> None:
        plan = parse_docx_bytes(plan_docx(), entry_id=ENTRY_ID)
        self.assert_sections(plan)
        cover = [item for item in plan.paragraphs if item.section_path == ""]
        self.assertEqual(
            [item.text for item in cover], ["混凝土工程施工方案", "水池筏板专项方案", "某建设集团有限公司"],
        )
        self.assertTrue(all(item.source == "preamble" for item in cover))

    def test_toc_field_without_block_is_dropped_too(self) -> None:
        self.assert_sections(parse_docx_bytes(plan_docx(field_toc=True), entry_id=ENTRY_ID))

    def test_trailing_toc_keeps_the_headings_above_it(self) -> None:
        document = Document()
        document.add_paragraph("一、工程概况", style="Heading 1")
        document.add_paragraph("本工程地下一层。")
        document.add_paragraph("三、施工部署", style="Heading 1")
        document.add_paragraph("先浇筑筏板，再浇筑侧墙。")
        toc_block(document, field=False)
        buffer = io.BytesIO()
        document.save(buffer)
        plan = parse_docx_bytes(buffer.getvalue(), entry_id=ENTRY_ID)
        self.assertEqual([section.path for section in plan.sections], ["1", "3"])
        self.assertFalse([item.text for item in plan.paragraphs if "\t" in item.text])

    def test_headings_without_styles_or_toc_use_chapter_numbering(self) -> None:
        document = Document()
        for text in (
            "一、工程概况", "本工程地下一层。", "1、混凝土应连续浇筑，不得留施工缝。",
            "二、施工部署", "2.1浇筑顺序", "先浇筑筏板，再浇筑侧墙。",
        ):
            document.add_paragraph(text)
        buffer = io.BytesIO()
        document.save(buffer)
        plan = parse_docx_bytes(buffer.getvalue(), entry_id=ENTRY_ID)
        self.assertEqual(
            [(section.path, section.label) for section in plan.sections],
            [("1", "一、工程概况"), ("2", "二、施工部署"), ("2.1", "2.1浇筑顺序")],
        )
        self.assertEqual(paragraph_of(plan, "1、混凝土应连续浇筑").section_path, "1")

    def test_text_plans_keep_compact_labels_and_distinct_paths(self) -> None:
        plan = build_chapter_tree(
            "# 概述\n正文一\n# 编制依据\n正文二\n3.1 混凝土质量要求\n筏板C35。\n",
            entry_id=ENTRY_ID,
        )
        paths = [section.path for section in plan.sections]
        self.assertEqual(len(paths), len(set(paths)), paths)
        labels = {section.path: section.label for section in plan.sections}
        self.assertEqual(labels["3.1"], "3.1混凝土质量要求")
        self.assertEqual(paragraph_of(plan, "筏板C35").section_label, "3.1混凝土质量要求")


class PlanToolAgreementTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-plan-sections-")
        self.root = Path(self._tmp.name)
        self.document = inbox_document(plan_docx())
        self.inbox = MemoryPlanInbox([self.document])
        self.ground = self.root / "facts.jsonl"
        self.database = self.root / "index.sqlite"
        self.store = GroundStore(self.ground)
        self.spec = next(
            spec for spec, _disposition, _enabled in _catalog_specs()
            if spec.capability_id == "plan.intake"
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def intake(self) -> dict:
        context = SimpleNamespace(
            writer=CapabilityGroundWriter(self.store, self.spec), scope=SCOPE,
            session_ref="session:test", action=SimpleNamespace(action_id="action:test"),
        )
        result = make_plan_intake_executor(self.inbox)({"inbox_entry_id": ENTRY_ID}, context)
        self.assertEqual(result["status"], "ok", result)
        update_ground_index(self.ground, self.database)
        return result

    def tool_context(self) -> SimpleNamespace:
        return SimpleNamespace(scope=SCOPE, index=GroundIndex(self.database), session_ref="s", action=None)

    def test_read_quote_intake_sections_and_search_agree(self) -> None:
        parsed = parse_inbox_document_cached(self.document)
        admixture = paragraph_of(parsed, "6) 掺合料")
        read = make_plan_read_executor(self.inbox)
        page = read({"inbox_entry_id": ENTRY_ID}, None)
        chunk = next(item for item in page["data"]["chunks"] if item["paragraph_id"] == admixture.paragraph_id)
        self.assertEqual((chunk["section_path"], chunk["section"]), ("3.1", "3.1混凝土质量要求"))
        self.assertIn({"path": "3.1", "trail": "三、施工部署/3.1混凝土质量要求"}, page["data"]["sections"])
        chapter = read({"inbox_entry_id": ENTRY_ID, "section": "3"}, None)["data"]["chunks"]
        self.assertEqual({item["section_path"] for item in chapter}, {"3", "3.1", "3.2"})
        by_title = read({"inbox_entry_id": ENTRY_ID, "section": "3.1混凝土质量要求"}, None)["data"]["chunks"]
        self.assertEqual({item["section_path"] for item in by_title}, {"3.1"})

        row = find_quote(plan_text_rows(parsed), "需添加粉煤灰的掺量")
        self.assertEqual((row[0].paragraph_id, row[2]), (admixture.paragraph_id, "3.1混凝土质量要求"))

        self.intake()
        records = [json.loads(line) for line in self.ground.read_text(encoding="utf-8").splitlines()]
        sections = {
            record["value"]["path"]: record["value"]
            for record in records if record["fact_kind"] == "plan_section"
        }
        self.assertEqual(
            {path: (value["label"], value["trail"]) for path, value in sections.items()},
            DocxSectionParseTests.EXPECTED,
        )
        doc = next(record for record in records if record["fact_kind"] == "plan_doc")
        self.assertEqual(doc["value"]["parse_version"], PLAN_PARSE_VERSION)

        listed = make_plan_sections_executor()({"inbox_entry_id": ENTRY_ID}, self.tool_context())
        self.assertNotIn(STALE_PARSE_WARNING, listed.get("warnings") or [])
        cards = {card["path"]: card for card in listed["data"]["sections"]}
        self.assertEqual(cards["3.1"]["trail"], "三、施工部署/3.1混凝土质量要求")
        searched = make_plan_search_executor()({"member_id": "KZ1"}, self.tool_context())
        self.assertEqual(searched["status"], "ok", searched)
        self.assertEqual({hit["section_path"] for hit in searched["data"]["hits"]}, {"3.1"})

    def test_stale_parse_generation_is_flagged_then_replaced(self) -> None:
        with mock.patch("cdm_ir.capabilities.plan_tools.PLAN_PARSE_VERSION", PLAN_PARSE_VERSION - 1):
            self.intake()
        stale = make_plan_sections_executor()({"inbox_entry_id": ENTRY_ID}, self.tool_context())
        self.assertIn(STALE_PARSE_WARNING, stale.get("warnings") or [])
        reparsed = self.intake()
        self.assertGreater(reparsed["data"]["written_count"], 0)
        current = make_plan_sections_executor()({"inbox_entry_id": ENTRY_ID}, self.tool_context())
        self.assertNotIn(STALE_PARSE_WARNING, current.get("warnings") or [])
        self.assertEqual(
            sorted(card["path"] for card in current["data"]["sections"]),
            sorted(DocxSectionParseTests.EXPECTED),
        )
        again = self.intake()
        self.assertEqual(again["data"]["written_count"], 0)

    def test_plan_read_clamps_large_limits(self) -> None:
        spec = next(spec for spec, _d, _e in _catalog_specs() if spec.capability_id == "plan.read")
        self.assertIn("每页 limit 最多 50", spec.purpose)
        validator = Draft202012Validator(spec.input_schema)
        self.assertTrue(validator.is_valid({"inbox_entry_id": ENTRY_ID, "limit": 120}))
        self.assertFalse(validator.is_valid({"inbox_entry_id": ENTRY_ID, "limit": 0}))
        read = make_plan_read_executor(self.inbox)
        result = read({"inbox_entry_id": ENTRY_ID, "limit": 120}, None)
        self.assertIn(result["status"], {"ok", "truncated"}, result)
        self.assertEqual(result["data"]["page"]["limit"], 50)
        self.assertTrue(any("超过每页上限 50" in item for item in result["warnings"]))
        self.assertEqual(read({"inbox_entry_id": ENTRY_ID, "limit": -1}, None)["error"]["code"], "invalid_args")

    def test_plan_list_and_search_clamp_large_limits(self) -> None:
        self.assertEqual(clamp_page_limit(20, 20), (20, []))
        self.assertEqual(clamp_page_limit(60, 20), (20, ["limit 60 超过每页上限 20，已调整为 20。"]))
        self.assertEqual(
            clamp_page_limit(60, 50, field="filters.limit", more="继续翻页。")[1],
            ["filters.limit 60 超过每页上限 50，已调整为 50；继续翻页。"],
        )
        self.intake()
        specs = {spec.capability_id: spec for spec, _d, _e in _catalog_specs()}
        calls = {
            "plan.list": (make_plan_list_executor, {"limit": 60}),
            "plan.search": (make_plan_search_executor, {"member_id": "KZ1", "limit": 60}),
        }
        for capability_id, (make, parameters) in calls.items():
            spec = specs[capability_id]
            self.assertIn("limit 最多 20，超出按 20 返回，不分页", spec.purpose)
            self.assertNotIn("每页", spec.purpose)
            self.assertTrue(Draft202012Validator(spec.input_schema).is_valid(parameters), capability_id)
            result = make()(parameters, self.tool_context())
            self.assertEqual(result["status"], "ok", result)
            self.assertIn("limit 60 超过上限 20，已调整为 20。", result["warnings"], capability_id)
        within = make_plan_search_executor()({"member_id": "KZ1", "limit": 20}, self.tool_context())
        self.assertEqual(within["warnings"], [])


@unittest.skipUnless(any(path.is_file() for path in REAL_PLANS), "real concrete plan not on this machine")
class RealConcretePlanTests(unittest.TestCase):
    def test_admixture_paragraph_sits_under_3_1(self) -> None:
        source = next(path for path in REAL_PLANS if path.is_file())
        plan = parse_docx_path(source, entry_id="inbox:reference:793e43a0987e9adf")
        admixture = paragraph_of(plan, "6) 掺合料")
        self.assertEqual(admixture.section_path, "3.1")
        self.assertEqual(admixture.section_label, "3.1混凝土质量要求")
        self.assertEqual(section_trails(plan)["3.1"], "三、施工部署/3.1混凝土质量要求")
        paths = [section.path for section in plan.sections]
        self.assertEqual(len(paths), len(set(paths)))
        top = [section.label for section in plan.sections if "." not in section.path]
        self.assertEqual([label[:2] for label in top], ["一、", "二、", "三、", "四、", "五、", "六、", "七、", "八、"])
        self.assertFalse([item.text for item in plan.paragraphs if "\t" in item.text])


if __name__ == "__main__":
    unittest.main()
