"""plan.search over the plan text (unittest, temp dirs only; the real plan is only read).

Covers body hits when no parameter was extracted (verbatim quote, section path and
label, a paragraph_id plan.read shows and review.findings.record accepts), through the
registered executor too; "方案中没有" only after both the parameters and the whole text
were searched ("方案文字中没有" plus picture hints when pictures were not transcribed),
with unread, partly read or missing plans never called absent and an unknown
inbox_entry_id an error; parameter hits first with body hits skipping their paragraphs;
member marks in running text, member_id with text counted apart (matched_by); words
split at spaces, commas or 顿号 sharing a paragraph, with words the quote cannot hold
named in outside_quote; query folding; the quote window; the 48,000-byte budget; picture
anchors in the parse, plan.read and plan.search; plan.cross_check and ui.show_plan_check
without parameters never reading as consistent; and, when the file is on this machine,
the real concrete plan.

Run::
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import hashlib
import io
import os
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from docx import Document
from docx.document import Document as WordDocument
from docx.oxml.ns import qn
from lxml import etree

from cdm_ir.capabilities.catalog import _catalog_specs
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.ground_writer import CapabilityGroundWriter
from cdm_ir.capabilities.paging import INLINE_BUDGET
from cdm_ir.capabilities.plan_tools import (
    BODY_QUOTE_LIMIT,
    PICTURES_UNCHECKED_ANSWER,
    invoke_plan_tool,
    make_plan_cross_check_executor,
    make_plan_intake_executor,
    make_plan_read_executor,
    make_plan_search_executor,
    plan_executors,
)
from cdm_ir.capabilities.review_findings_tools import QUOTE_MAX, find_quote, plan_text_rows
from cdm_ir.capabilities.ui_plan_check import make_show_plan_check_executor
from cdm_ir.ground import GroundStore
from cdm_ir.ground.index import GroundIndex, update_ground_index
from cdm_ir.kernel import RecordScope
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox, parse_inbox_document_cached
from cdm_ir.plan.normalize import normalize_plan_text
from cdm_ir.plan.parse_docx import parse_docx_bytes

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECT_REF = "project:plan-search"
SCOPE = RecordScope(project_ref=PROJECT_REF)
ENTRY_ID = "inbox:reference:5ea7c0de5ea7c0de"
REAL_ENTRY_ID = "inbox:reference:793e43a0987e9adf"
# 真实施工方案不进仓库：把路径放进 CDM_IR_TEST_REAL_PLAN 才会执行这些用例。
REAL_PLANS = (
    Path(os.environ["CDM_IR_TEST_REAL_PLAN"]) if os.environ.get("CDM_IR_TEST_REAL_PLAN") else Path("/nonexistent"),
    REPO_ROOT / ".runtime" / "desktop-projects" / "official-structure" / "inbox" / "references" / "file.docx",
)
ADMIXTURE = "6) 掺合料。基础筏板属大体积混凝土,需添加粉煤灰的掺量约为15%-20%。"
TABLE_INTRO = "1)混凝土结构各部位砼强度等级详见下表:"
LONG_PARAGRAPH = (
    "大体积混凝土浇筑完成后应及时覆盖保温保湿养护，养护期间应派专人负责，"
    + "并做好养护记录，内外温差不宜大于25℃，" * 9
    + "浇筑体里表温差由专人测温并每日报送项目技术负责人。"
)
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"


def tiny_png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff")) + chunk(b"IEND", b"")
    )


def plan_docx(*, picture: bool = True, extra: tuple[str, ...] = ()) -> bytes:
    """A plan written like the real one: no member marks, the strength table as a picture."""

    document = Document()
    document.add_paragraph("混凝土工程施工方案", style="Title")
    document.add_paragraph("一、工程概况", style="Heading 1")
    document.add_paragraph("1.3 混凝土概况", style="Heading 2")
    document.add_paragraph(TABLE_INTRO)
    if picture:
        document.add_picture(io.BytesIO(tiny_png()))
    document.add_paragraph("2)本工程地下室底板、外墙有抗渗要求。")
    document.add_paragraph("三、施工部署", style="Heading 1")
    document.add_paragraph("3.1 混凝土质量要求", style="Heading 2")
    document.add_paragraph(ADMIXTURE)
    document.add_paragraph("底板砼施工不设施工缝，必须确保一次性连续浇筑。")
    document.add_paragraph(LONG_PARAGRAPH)
    document.add_paragraph("3.2 混凝土浇筑", style="Heading 2")
    for text in extra:
        document.add_paragraph(text)
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "项目"
    table.cell(0, 1).text = "要求"
    table.cell(1, 0).text = "浇水养护"
    table.cell(1, 1).text = "不少于14d"
    return docx_bytes(document)


def one_section_docx(*paragraphs: str) -> bytes:
    document = section_document()
    for text in paragraphs:
        document.add_paragraph(text)
    return docx_bytes(document)


def section_document() -> WordDocument:
    document = Document()
    document.add_paragraph("混凝土工程施工方案", style="Title")
    document.add_paragraph("三、施工部署", style="Heading 1")
    document.add_paragraph("3.1 混凝土质量要求", style="Heading 2")
    return document


def docx_bytes(document: WordDocument) -> bytes:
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
        received_at="2026-11-11T00:00:00+00:00",
    )


class PlanFixture(unittest.TestCase):
    """One plan ingested into a temporary Ground; tools run against its index."""

    data: bytes = b""
    entry_id = ENTRY_ID

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-plan-search-")
        root = Path(self._tmp.name)
        self.document = inbox_document(self.data or plan_docx(), entry_id=self.entry_id)
        self.inbox = MemoryPlanInbox([self.document])
        self.ground = root / "facts.jsonl"
        self.database = root / "index.sqlite"
        spec = next(
            spec for spec, _disposition, _enabled in _catalog_specs()
            if spec.capability_id == "plan.intake"
        )
        context = SimpleNamespace(
            writer=CapabilityGroundWriter(GroundStore(self.ground), spec), scope=SCOPE,
            session_ref="session:test", action=SimpleNamespace(action_id="action:test"),
        )
        result = make_plan_intake_executor(self.inbox)({"inbox_entry_id": self.entry_id}, context)
        self.assertEqual(result["status"], "ok", result)
        update_ground_index(self.ground, self.database)
        self.index = GroundIndex(self.database)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def context(self) -> SimpleNamespace:
        return SimpleNamespace(scope=SCOPE, index=self.index, session_ref="s", action=None)

    def search(self, inbox: MemoryPlanInbox | None = None, **parameters) -> dict:
        execute = make_plan_search_executor(plan_inbox=self.inbox if inbox is None else inbox)
        return execute({"inbox_entry_id": self.entry_id, **parameters}, self.context())

    def use_plan_text(self, data: bytes) -> None:
        """Serve other plan text under the same entry; the Ground written in setUp stays."""

        self.document = inbox_document(data, entry_id=self.entry_id)
        self.inbox = MemoryPlanInbox([self.document])

    def param_count(self) -> int:
        listed = invoke_plan_tool("plan.list", {}, index=self.index, scope=SCOPE)
        return listed["data"]["counts"]["params"]


class BodySearchTests(PlanFixture):
    def test_body_hits_when_no_parameter_was_extracted(self) -> None:
        self.assertEqual(self.param_count(), 0)
        result = self.search(text="粉煤灰")
        self.assertEqual(result["status"], "ok", result)
        self.assertNotIn("方案中没有", result["summary"])
        self.assertIn("正文命中 1 段", result["summary"])
        self.assertEqual(result["data"]["match_counts"], {"param": 0, "body": 1})
        self.assertEqual(result["data"]["hits"], result["data"]["items"])
        hit = result["data"]["hits"][0]
        self.assertEqual(hit["match"], "body")
        self.assertEqual((hit["section_path"], hit["section"]), ("3.1", "3.1混凝土质量要求"))
        self.assertEqual(hit["quote"], ADMIXTURE)
        self.assertEqual(hit["inbox_entry_id"], ENTRY_ID)
        self.assertNotIn("fact_ref", hit)

        read = make_plan_read_executor(self.inbox)({"inbox_entry_id": ENTRY_ID, "section": "3.1"}, None)
        chunk = next(item for item in read["data"]["chunks"] if item["paragraph_id"] == hit["paragraph_id"])
        self.assertIn(hit["quote"], chunk["text"])
        rows = plan_text_rows(parse_inbox_document_cached(self.document))
        self.assertEqual(find_quote(rows, hit["quote"], hit["paragraph_id"])[0].paragraph_id, hit["paragraph_id"])

    def test_tables_and_headings_are_searched_too(self) -> None:
        sources = {hit["source"] for hit in self.search(text="养护")["data"]["hits"]}
        self.assertEqual(sources, {"body", "table"})
        heading = self.search(text="混凝土浇筑")["data"]["hits"]
        self.assertIn(("heading", "3.2"), {(hit["source"], hit["section_path"]) for hit in heading})

    def test_absent_word_says_not_in_the_text_and_names_the_pictures(self) -> None:
        result = self.search(text="钢筋笼")
        self.assertEqual(result["status"], "empty", result)
        self.assertEqual(result["summary"], (
            "施工方案侧：查过参数和正文，方案文字中没有「钢筋笼」；另有 1 张嵌入图片未转写，"
            "图片内容未核对（位置见 reading_coverage.images）。"
        ))
        coverage = result["data"]["reading_coverage"]
        self.assertEqual(coverage["body_text"], "searched")
        self.assertEqual(coverage["embedded_images"], "not_transcribed")
        self.assertEqual(coverage["images"], [{
            "section_path": "1.3", "section": "1.3混凝土概况", "preceding_text": TABLE_INTRO,
        }])
        hints = result["next_hints"]
        self.assertEqual([hint["tool"] for hint in hints], ["plan.read", "plan.search"])
        self.assertIn("reading_coverage.images", hints[0]["why"])
        self.assertIn(PICTURES_UNCHECKED_ANSWER, hints[0]["why"])
        self.assertFalse(any("方案中未找到" in hint["why"] for hint in hints))

    def test_a_cover_picture_alone_is_counted_but_not_located(self) -> None:
        document = Document()
        document.add_picture(io.BytesIO(tiny_png()))
        document.add_paragraph("三、施工部署", style="Heading 1")
        document.add_paragraph(ADMIXTURE)
        self.use_plan_text(docx_bytes(document))
        result = self.search(text="钢筋笼")
        self.assertEqual(result["summary"], (
            "施工方案侧：查过参数和正文，方案文字中没有「钢筋笼」；另有 1 张嵌入图片未转写（含封面），"
            "图片内容未核对。"
        ))
        self.assertNotIn("images", result["data"]["reading_coverage"])
        self.assertNotIn("reading_coverage.images", result["next_hints"][0]["why"])
        self.assertIn(PICTURES_UNCHECKED_ANSWER, result["next_hints"][0]["why"])

    def test_absent_word_in_a_plan_without_pictures(self) -> None:
        self.use_plan_text(plan_docx(picture=False))
        result = self.search(text="钢筋笼")
        self.assertEqual(result["summary"], "施工方案侧：查过参数和正文，方案中没有「钢筋笼」。")
        self.assertNotIn("images", result["data"]["reading_coverage"])
        self.assertEqual(result["next_hints"][0]["tool"], "plan.list")

    def test_a_partly_read_plan_is_never_called_absent(self) -> None:
        broken = inbox_document(b"PK\x03\x04 not a docx" * 8)
        result = self.search(MemoryPlanInbox([broken]), text="粉煤灰")
        self.assertEqual(result["status"], "empty", result)
        self.assertEqual(result["summary"], (
            "施工方案侧：参数和已读正文里没有「粉煤灰」；有方案原文未读全（见 reading_coverage），"
            "不能据此说方案未写。"
        ))
        coverage = result["data"]["reading_coverage"]
        self.assertEqual((coverage["body_text"], coverage["incomplete_entries"]), ("partial", [ENTRY_ID]))
        self.assertEqual(result["next_hints"][0]["tool"], "plan.read")

    def test_a_reader_failure_is_logged_and_never_called_absent(self) -> None:
        class FailingInbox(MemoryPlanInbox):
            def get_document(self, entry_id: str) -> InboxDocument | None:
                raise OSError("plan store unavailable")

        with self.assertLogs("cdm_ir.capabilities.plan_tools", level="WARNING") as logs:
            result = self.search(FailingInbox([]), text="粉煤灰")
        self.assertIn(ENTRY_ID, logs.output[0])
        self.assertIn("正文未检索，不能据此说方案未写", result["summary"])

    def test_text_not_read_is_never_called_absent(self) -> None:
        for inbox in (MemoryPlanInbox([]), None):
            with self.subTest(inbox=inbox):
                if inbox is None:
                    result = invoke_plan_tool(
                        "plan.search", {"text": "粉煤灰"}, index=self.index, scope=SCOPE,
                    )
                else:
                    result = self.search(inbox, text="粉煤灰")
                self.assertEqual(result["status"], "empty", result)
                self.assertNotIn("方案中没有", result["summary"])
                self.assertIn("正文未检索", result["summary"])
                coverage = result["data"]["reading_coverage"]
                self.assertEqual(coverage["body_text"], "not_searched")
                self.assertEqual(coverage["unsearched_entries"], [ENTRY_ID])
                self.assertEqual(result["next_hints"][0]["tool"], "plan.read")
        served = invoke_plan_tool(
            "plan.search", {"text": "粉煤灰"}, index=self.index, scope=SCOPE, plan_inbox=self.inbox,
        )
        self.assertEqual(served["data"]["match_counts"]["body"], 1)

    def test_the_registered_executor_reads_the_plan_text(self) -> None:
        execute = plan_executors(self.index, plan_inbox=self.inbox)["plan.search"]
        result = execute({"inbox_entry_id": ENTRY_ID, "text": "粉煤灰"}, self.context())
        self.assertEqual([(hit["match"], hit["quote"]) for hit in result["data"]["hits"]], [("body", ADMIXTURE)])

    def test_unknown_inbox_entry_id_is_an_error(self) -> None:
        result = self.search(text="粉煤灰", inbox_entry_id="inbox:reference:ffffffffffffffff")
        self.assertEqual(result["error"]["code"], "not_found")

    def test_the_query_is_folded_like_the_text(self) -> None:
        spaced = self.search(text="粉 煤灰")
        self.assertEqual(spaced["data"]["match_counts"]["body"], 1)
        self.assertNotIn("body_match", spaced["data"])
        for text in ("15%-20%", "１５％－２０％"):
            with self.subTest(text):
                self.assertEqual([hit["quote"] for hit in self.search(text=text)["data"]["hits"]], [ADMIXTURE])
        [row] = self.search(text="14D")["data"]["hits"]
        self.assertEqual((row["source"], row["quote"]), ("table", "浇水养护 不少于14d"))

    def test_all_terms_fallback_keeps_both_words_in_the_quote(self) -> None:
        result = self.search(text="筏板 粉煤灰")
        self.assertEqual(result["data"]["body_match"], "all_terms")
        self.assertIn("整句未命中", result["summary"])
        quote = result["data"]["hits"][0]["quote"]
        self.assertIn("筏板", quote)
        self.assertIn("粉煤灰", quote)
        self.assertNotIn("body_match", self.search(text="粉煤灰")["data"])

    def test_words_joined_by_commas_or_dun_hao_share_a_paragraph(self) -> None:
        for text, quote in (
            ("底板，外墙", "2)本工程地下室底板、外墙有抗渗要求。"),
            ("底板,外墙", "2)本工程地下室底板、外墙有抗渗要求。"),
            ("筏板、粉煤灰", ADMIXTURE),
            ("筏板；粉煤灰", ADMIXTURE),
            ("筏板/粉煤灰", ADMIXTURE),
        ):
            with self.subTest(text):
                result = self.search(text=text)
                self.assertNotIn("没有", result["summary"])
                self.assertEqual(result["data"]["body_match"], "all_terms")
                self.assertEqual([hit["quote"] for hit in result["data"]["hits"]], [quote])
        exact = self.search(text="底板、外墙")
        self.assertNotIn("body_match", exact["data"])
        self.assertEqual(exact["data"]["match_counts"]["body"], 1)

    def test_every_word_must_be_in_the_same_paragraph(self) -> None:
        for text in ("筏板 钢筋笼", "筏板，钢筋笼"):
            with self.subTest(text):
                result = self.search(text=text)
                self.assertEqual(result["status"], "empty", result)
                self.assertIn(f"方案文字中没有「{text}」", result["summary"])

    def test_member_id_and_text_are_counted_apart(self) -> None:
        result = self.search(member_id="BPB01", text="筏板")
        self.assertNotIn("「BPB01」正文命中", result["summary"])
        self.assertTrue(result["summary"].startswith("施工方案侧：构件号「BPB01」未命中，原文「筏板」命中 1 条；正文 1 段"))
        self.assertEqual(
            [(hit["quote"], hit["matched_by"]) for hit in result["data"]["hits"]], [(ADMIXTURE, ["text"])],
        )
        self.assertNotIn("matched_by", self.search(text="筏板")["data"]["hits"][0])
        absent = self.search(member_id="BPB09", text="钢筋笼")
        self.assertIn("方案文字中没有「BPB09」或「钢筋笼」", absent["summary"])

    def test_quote_window_is_verbatim_capped_and_holds_the_word(self) -> None:
        self.assertLessEqual(BODY_QUOTE_LIMIT, QUOTE_MAX)
        hit = self.search(text="测温")["data"]["hits"][0]
        self.assertGreater(len(LONG_PARAGRAPH), BODY_QUOTE_LIMIT)
        self.assertLessEqual(len(hit["quote"]), BODY_QUOTE_LIMIT)
        self.assertTrue(hit["quote_clipped"])
        self.assertIn("测温", hit["quote"])
        self.assertIn(hit["quote"], normalize_plan_text(LONG_PARAGRAPH))
        self.assertNotIn("quote_clipped", self.search(text="粉煤灰")["data"]["hits"][0])

    def test_picture_after_a_paragraph_is_flagged(self) -> None:
        result = self.search(text="强度等级")
        hit = result["data"]["hits"][0]
        self.assertEqual((hit["section_path"], hit["quote"]), ("1.3", TABLE_INTRO))
        self.assertTrue(hit["images_after"])
        self.assertIn("1 段后接未转写图片", result["summary"])
        self.assertNotIn("images_after", self.search(text="粉煤灰")["data"]["hits"][0])
        read = make_plan_read_executor(self.inbox)({"inbox_entry_id": ENTRY_ID, "section": "1.3"}, None)
        flagged = {item["text"] for item in read["data"]["chunks"] if item.get("images_after")}
        self.assertEqual(flagged, {TABLE_INTRO})

    def test_parse_records_pictures_without_moving_paragraphs(self) -> None:
        with_picture = parse_docx_bytes(plan_docx(), entry_id=ENTRY_ID)
        without = parse_docx_bytes(plan_docx(picture=False), entry_id=ENTRY_ID)
        self.assertEqual(with_picture.paragraphs, without.paragraphs)
        self.assertEqual(with_picture.sections, without.sections)
        self.assertEqual(with_picture.normalized_text, without.normalized_text)
        self.assertEqual(without.media, [])
        [media] = with_picture.media
        intro = next(item for item in with_picture.paragraphs if item.text == TABLE_INTRO)
        self.assertEqual((media.section_path, media.after_paragraph_id, media.count), ("1.3", intro.paragraph_id, 1))

    def test_result_is_held_within_the_byte_budget(self) -> None:
        many = tuple(f"第{i}条：" + "浇筑后覆盖保湿养护，" * 18 for i in range(30))
        self.document = inbox_document(plan_docx(extra=many))
        self.inbox = MemoryPlanInbox([self.document])
        full = self.search(text="养护", limit=20)
        self.assertEqual(full["counts"]["returned"], 20)
        self.assertLessEqual(host_rendered_bytes(full), INLINE_BUDGET)
        budget = host_rendered_bytes(full) // 2
        with mock.patch("cdm_ir.capabilities.plan_tools.INLINE_BUDGET", budget):
            held = self.search(text="养护", limit=20)
        self.assertEqual(held["status"], "truncated")
        self.assertLess(held["counts"]["returned"], 20)
        self.assertLessEqual(host_rendered_bytes(held), budget)
        self.assertIn(f"只返回前 {held['counts']['returned']} 条", held["summary"])
        self.assertEqual(len(held["data"]["hits"]), held["counts"]["returned"])


class QuoteWindowTests(PlanFixture):
    def only_hit(self, paragraph: str, text: str) -> dict:
        self.use_plan_text(one_section_docx(paragraph))
        [hit] = self.search(text=text)["data"]["hits"]
        self.assertLessEqual(len(hit["quote"]), BODY_QUOTE_LIMIT)
        self.assertIn(hit["quote"], normalize_plan_text(paragraph))
        return hit

    def test_the_quote_starts_at_the_sentence_holding_the_word(self) -> None:
        sentence = "混凝土测温每天四次并记录。"
        hit = self.only_hit("模板支撑" * 30 + "。" + sentence + "养护" * 120, "测温")
        self.assertTrue(hit["quote"].startswith(sentence), hit["quote"])
        self.assertEqual(len(hit["quote"]), BODY_QUOTE_LIMIT)

    def test_a_word_ending_one_past_the_window_moves_the_window(self) -> None:
        # 测温 ends 201 characters after its sentence start.
        hit = self.only_hit("开头说明。" + "浇" * 199 + "测温" + "养护记录" * 15, "测温")
        self.assertIn("测温", hit["quote"])

    def test_a_query_longer_than_a_quote_is_quoted_from_its_start(self) -> None:
        paragraph = "".join(f"第{floor}层混凝土分层浇筑振捣密实" for floor in range(30))
        query = paragraph[40:260]
        hit = self.only_hit(paragraph, query)
        self.assertEqual(hit["quote"], query[:BODY_QUOTE_LIMIT])
        self.assertNotIn("outside_quote", hit)

    def test_words_past_the_paragraph_text_limit_are_found_and_anchorable(self) -> None:
        hit = self.only_hit("混凝土" * 800 + "钢筋笼吊装完成。", "钢筋笼")
        self.assertIn("钢筋笼", hit["quote"])
        rows = plan_text_rows(parse_inbox_document_cached(self.document))
        self.assertEqual(find_quote(rows, hit["quote"], hit["paragraph_id"])[0].paragraph_id, hit["paragraph_id"])

    def test_words_that_fit_one_window_are_quoted_together(self) -> None:
        paragraph = "大体积混凝土浇筑前应做好准备，" * 10 + "基础筏板" + "分层浇筑，" * 22 + "掺粉煤灰。"
        hit = self.only_hit(paragraph, "筏板 粉煤灰")
        self.assertIn("筏板", hit["quote"])
        self.assertIn("粉煤灰", hit["quote"])
        self.assertNotIn("outside_quote", hit)

    def test_a_word_too_far_away_is_named_outside_the_quote(self) -> None:
        paragraph = "基础筏板属大体积混凝土，" + "浇筑时应分层连续进行并加强振捣，" * 25 + "需添加粉煤灰。"
        hit = self.only_hit(paragraph, "筏板，粉煤灰")
        self.assertIn("筏板", hit["quote"])
        self.assertNotIn("粉煤灰", hit["quote"])
        self.assertEqual(hit["outside_quote"], ["粉煤灰"])


class PictureParseTests(unittest.TestCase):
    def media_rows(self, document: WordDocument) -> list[tuple[str, str, int]]:
        parsed = parse_docx_bytes(docx_bytes(document), entry_id=ENTRY_ID)
        text_of = {item.paragraph_id: item.text for item in parsed.paragraphs}
        return [(media.section_path, text_of[media.after_paragraph_id], media.count) for media in parsed.media]

    def test_a_picture_inside_a_text_paragraph_follows_it_and_a_vml_fallback_counts_once(self) -> None:
        document = section_document()
        figure = document.add_paragraph("见下图:")
        figure.add_run().add_picture(io.BytesIO(tiny_png()))
        drawing = figure._p.find(".//" + qn("w:drawing"))
        alternate = etree.SubElement(drawing.getparent(), f"{{{MC_NS}}}AlternateContent")
        etree.SubElement(alternate, f"{{{MC_NS}}}Choice", Requires="wps").append(drawing)
        etree.SubElement(etree.SubElement(alternate, f"{{{MC_NS}}}Fallback"), qn("w:pict"))
        legacy = document.add_paragraph("旧版绘图:")
        etree.SubElement(legacy.add_run()._r, qn("w:pict"))
        self.assertEqual(self.media_rows(document), [("3.1", "见下图:", 1), ("3.1", "旧版绘图:", 1)])

    def test_a_picture_inside_a_table_follows_the_table(self) -> None:
        document = section_document()
        document.add_paragraph("混凝土强度等级见下表:")
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "部位"
        table.cell(0, 1).text = "等级"
        table.cell(1, 0).text = "筏板"
        table.cell(1, 1).paragraphs[0].add_run().add_picture(io.BytesIO(tiny_png()))
        document.add_paragraph("表后说明。")
        self.assertEqual(self.media_rows(document), [("3.1", "筏板", 1)])


class NoPlanInProjectTests(unittest.TestCase):
    def test_a_project_without_plans_is_not_called_absent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cdm-ir-plan-search-") as tmp:
            ground = Path(tmp) / "facts.jsonl"
            ground.write_text("", encoding="utf-8")
            update_ground_index(ground, Path(tmp) / "index.sqlite")
            context = SimpleNamespace(
                scope=SCOPE, index=GroundIndex(Path(tmp) / "index.sqlite"), session_ref="s", action=None,
            )
            result = make_plan_search_executor(plan_inbox=MemoryPlanInbox([]))({"text": "粉煤灰"}, context)
        self.assertEqual(result["status"], "empty", result)
        self.assertEqual(result["summary"], "施工方案侧：项目内还没有入库的方案，无从检索「粉煤灰」。")
        self.assertEqual(result["next_hints"][0]["tool"], "plan.list")


class MemberMarkTests(PlanFixture):
    data = plan_docx(extra=(
        "BPB-1筏板厚度800mm。",
        "XBPB1为另一构件。",
        "BPB010不在本次范围。",
        "BPB01板顶标高-3.100m。",
        "bpb01施工缝留置在后浇带处。",
    ))
    marks = ["BPB-1筏板厚度800mm。", "BPB01板顶标高-3.100m。", "bpb01施工缝留置在后浇带处。"]

    def test_member_id_matches_marks_as_written_but_not_longer_marks(self) -> None:
        for member_id in ("BPB01", "bpb01", "ＢＰＢ０１", "BPB 01"):
            with self.subTest(member_id):
                result = self.search(member_id=member_id)
                self.assertEqual([hit["quote"] for hit in result["data"]["hits"]], self.marks)
                self.assertIn("「BPB01」正文命中 3 段", result["summary"])

    def test_member_id_with_text_matches_either_and_says_which(self) -> None:
        result = self.search(member_id="BPB01", text="筏板")
        self.assertEqual(
            [(hit["quote"], hit["matched_by"]) for hit in result["data"]["hits"]],
            [
                (ADMIXTURE, ["text"]),
                ("BPB-1筏板厚度800mm。", ["member_id", "text"]),
                ("BPB01板顶标高-3.100m。", ["member_id"]),
                ("bpb01施工缝留置在后浇带处。", ["member_id"]),
            ],
        )
        self.assertIn("构件号「BPB01」命中 3 条，原文「筏板」命中 2 条；正文 4 段", result["summary"])

    def test_words_of_the_text_still_pair_up_when_the_member_matched_elsewhere(self) -> None:
        result = self.search(member_id="BPB01", text="筏板，厚度")
        self.assertEqual(result["data"]["body_match"], "all_terms")
        self.assertEqual(
            [(hit["quote"], hit["matched_by"]) for hit in result["data"]["hits"]],
            [
                ("BPB-1筏板厚度800mm。", ["member_id", "text"]),
                ("BPB01板顶标高-3.100m。", ["member_id"]),
                ("bpb01施工缝留置在后浇带处。", ["member_id"]),
            ],
        )
        self.assertIn("构件号「BPB01」命中 3 条，原文「筏板，厚度」各词同段命中 1 条", result["summary"])


class ParamThenBodyTests(PlanFixture):
    data = plan_docx(extra=(
        "KZ1柱混凝土强度等级C35，坍落度180mm。",
        "垫层以上基础混凝土强度等级C35。",
    ))

    def test_param_hits_come_first_and_body_hits_skip_their_paragraphs(self) -> None:
        self.assertGreater(self.param_count(), 0)
        result = self.search(text="C35")
        hits = result["data"]["hits"]
        matches = [hit["match"] for hit in hits]
        self.assertIn("param", matches)
        self.assertEqual(matches, sorted(matches, key=lambda match: match != "param"))
        param_paragraphs = {hit["paragraph_id"] for hit in hits if hit["match"] == "param"}
        body = [hit for hit in hits if hit["match"] == "body"]
        self.assertEqual([hit["quote"] for hit in body], ["垫层以上基础混凝土强度等级C35。"])
        self.assertFalse(param_paragraphs & {hit["paragraph_id"] for hit in body})
        counts = result["data"]["match_counts"]
        self.assertEqual(counts["param"] + counts["body"], result["counts"]["total"])
        self.assertIn("条抽出参数", result["summary"])
        self.assertTrue(all(hit.get("fact_ref") for hit in hits if hit["match"] == "param"))
        self.assertEqual(result["refs"]["facts"], [hit["fact_ref"] for hit in hits if hit["match"] == "param"])

    def test_param_hits_say_which_input_matched_them(self) -> None:
        result = self.search(member_id="KZ1", text="垫层")
        hits = result["data"]["hits"]
        params = [hit["matched_by"] for hit in hits if hit["match"] == "param"]
        self.assertTrue(params)
        self.assertEqual(set(map(tuple, params)), {("member_id",)})
        self.assertEqual(
            [(hit["quote"], hit["matched_by"]) for hit in hits if hit["match"] == "body"],
            [("垫层以上基础混凝土强度等级C35。", ["text"])],
        )
        self.assertIn(f"构件号「KZ1」命中 {len(params)} 条，原文「垫层」命中 1 条；", result["summary"])


class NoParamsReconcileTests(PlanFixture):
    def test_cross_check_without_params_does_not_read_as_consistent(self) -> None:
        execute = make_plan_cross_check_executor()
        result = execute({"inbox_entry_id": ENTRY_ID, "drawing_ids": ["S1"]}, self.context())
        self.assertEqual(result["status"], "empty", result)
        self.assertIn("没有抽出可对账的参数，未做对账", result["summary"])
        self.assertIn("请改用审查流程", result["summary"])
        self.assertEqual(result["data"]["param_count"], 0)
        self.assertEqual([hint["tool"] for hint in result["next_hints"]], ["plan.read", "plan.search", "plan.locate"])
        self.assertIn("review.findings.record", result["recovery_hint"])

    def test_show_plan_check_without_params_opens_nothing(self) -> None:
        commands: list[dict] = []
        display = SimpleNamespace(enqueue_show=lambda command: commands.append(command) or {"status": "queued"})
        execute = make_show_plan_check_executor(display, self.index)
        for parameters in ({"plan_filename": "file.docx"}, {"plan_filename": "file.docx", "findings": []}):
            with self.subTest(parameters=parameters):
                result = execute(parameters, self.context())
                self.assertEqual(result["status"], "empty", result)
                self.assertTrue(result["summary"].startswith("未做对账"))
                self.assertNotIn("对上了", result["summary"])
        self.assertEqual(commands, [])


class FilteredCrossCheckTests(PlanFixture):
    data = plan_docx(extra=("KZ1柱混凝土强度等级C35，坍落度180mm。",))

    def test_filter_that_excludes_every_param_says_so(self) -> None:
        result = make_plan_cross_check_executor()(
            {"inbox_entry_id": ENTRY_ID, "drawing_ids": ["S1"], "member_id": "KZ9"}, self.context(),
        )
        self.assertEqual(result["status"], "empty", result)
        self.assertIn("按所给构件/参数类型没有可对账的方案参数", result["summary"])
        self.assertIn("不代表一致", result["summary"])
        self.assertGreater(result["data"]["param_count"], 0)


@unittest.skipUnless(any(path.is_file() for path in REAL_PLANS), "real concrete plan not on this machine")
class RealConcretePlanSearchTests(PlanFixture):
    """The real plan read into a temporary Ground: no parameter is extracted from it."""

    entry_id = REAL_ENTRY_ID

    def setUp(self) -> None:
        self.data = next(path for path in REAL_PLANS if path.is_file()).read_bytes()
        super().setUp()

    def test_plan_words_are_found_in_the_text(self) -> None:
        self.assertEqual(self.param_count(), 0)
        for word, section in (("粉煤灰", "3.1"), ("筏板", "3.1"), ("底板", "3.2"), ("施工缝", "3.2")):
            with self.subTest(word):
                result = self.search(text=word)
                self.assertIn(result["status"], {"ok", "truncated"}, result)
                self.assertNotIn("方案中没有", result["summary"])
                self.assertIn(section, {hit["section_path"] for hit in result["data"]["hits"]})
                self.assertLessEqual(host_rendered_bytes(result), INLINE_BUDGET)

    def test_grades_in_the_picture_table_are_not_called_unwritten_without_caveat(self) -> None:
        for word in ("C35", "P8"):
            with self.subTest(word):
                result = self.search(text=word)
                self.assertEqual(result["status"], "empty", result)
                self.assertIn(f"方案文字中没有「{word}」", result["summary"])
                self.assertIn("嵌入图片未转写（含封面）", result["summary"])
                images = result["data"]["reading_coverage"]["images"]
                self.assertIn(
                    {"section_path": "1.3", "section": "1.3混凝土概况", "preceding_text": TABLE_INTRO},
                    images,
                )
                self.assertIn(PICTURES_UNCHECKED_ANSWER, result["next_hints"][0]["why"])
        hit = self.search(text="强度等级")["data"]["hits"][0]
        self.assertEqual((hit["section_path"], hit["quote"], hit["images_after"]), ("1.3", TABLE_INTRO, True))

    def test_the_raft_questions_of_the_demo(self) -> None:
        both = self.search(member_id="BPB01", text="筏板")
        self.assertNotIn("「BPB01」正文命中", both["summary"])
        self.assertIn("构件号「BPB01」未命中，原文「筏板」命中 1 条", both["summary"])
        self.assertEqual([(hit["section_path"], hit["matched_by"]) for hit in both["data"]["hits"]], [("3.1", ["text"])])
        for text, section in (("筏板，粉煤灰", "3.1"), ("筏板、粉煤灰", "3.1"), ("底板，外墙", "3.3")):
            with self.subTest(text):
                result = self.search(text=text)
                self.assertNotIn("没有", result["summary"])
                self.assertEqual(result["data"]["body_match"], "all_terms")
                self.assertIn(section, {hit["section_path"] for hit in result["data"]["hits"]})

    def test_cross_check_on_the_real_plan_is_honest(self) -> None:
        result = make_plan_cross_check_executor()(
            {"inbox_entry_id": REAL_ENTRY_ID, "drawing_ids": ["01/33"]}, self.context(),
        )
        self.assertIn("未做对账", result["summary"])


if __name__ == "__main__":
    unittest.main()
