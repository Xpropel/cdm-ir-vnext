"""plan.consistency_scan：方案内部一致性候选（unittest；合成方案在内存中生成，不写 .runtime / outputs）。

覆盖：同一参数多值的配对与不配对（对象、子标题、工况、同段、条件句、无对象、相对值），
表格合计/小计/范围复算，占位名称，与工程概况不符的用语（依据取自方案自己的概况，无概况不查），
钢筋长度量级，执行器（错误、section、topic、截断与字节预算、图片提示、引文可回查），
审查反例里不该报的常见写法（条件、段内标题与引导语、表头、千分位、周边环境、多栋楼层数、
地名子串、地址栏空、拉结筋）与仍须报的写法，单条候选的取值与分项行封顶，
没写单位的限值（按所写单位或唯一单位读，读不出与标题对象之差标需复核）、单位量纲错写、
正文与表格取值、正文材料与材料表（每类应报与不应报各至少 3 例，均为合成句），
注册（目录、宪章、DSH 清单、L2 提示），以及能找到原文时两份真实方案的金样
（混凝土方案对应审查批注 22、25～30；原文按内容哈希在运行时项目收件箱与仓库所在目录里找）。

运行::
    python -m unittest tests.test_plan_consistency -v
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import unittest
from pathlib import Path
from unittest import mock

from docx import Document

from cdm_ir.capabilities import plan_consistency_tools as tools
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.plan_consistency_tools import CONSISTENCY_ID, make_plan_consistency_executor
from cdm_ir.capabilities.review_findings_tools import find_quote, plan_text_rows
from cdm_ir.plan.consistency import (
    KIND_GRADES,
    KIND_MAGNITUDE,
    KIND_MATERIAL,
    KIND_OVERVIEW,
    KIND_PLACEHOLDER,
    KIND_TOTAL,
    KIND_VALUES,
    PLACES_PER_VALUE,
    QUOTE_LIMIT,
    ROW_TEXT_MAX,
    ROWS_PER_CANDIDATE,
    VALUES_PER_CANDIDATE,
    scan_plan_consistency,
)
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox, parse_inbox_document_cached
from cdm_ir.plan.parse_docx import parse_docx_bytes

REPO_ROOT = Path(__file__).resolve().parents[1]
ENTRY_ID = "inbox:reference:c0c0c0c0c0c0c0c0"
CONCRETE_SHA256 = "793e43a0987e9adf29ff5ae2eaf31648cf00df6ddfd1ffe4433a4571303b923e"
REBAR_SHA256 = "3be08dcd019e97a406100fc057efbcba28f9056188d54a6c47a19ff5dd08ea51"

OVERVIEW = [
    ("h", 1, "一、工程概况"),
    ("t", [["工程名称", "某工程综合厂房"], ["建设地点", "江苏省南通市崇川区"], ["使用功能", "车间"]]),
    ("p", "本工程地上3层，局部4层，框架结构，建筑高度15.6m。"),
    ("h", 1, "二、编制依据"),
    ("p", "《沈阳市建筑工程冬期施工规程》"),
]
METHODS = [
    ("h", 1, "三、施工方法"),
    ("h", 2, "3.1混凝土浇筑"),
    ("p", "混凝土入模温度不应低于10°C。"),
    ("p", "入模温度不应低于8°C。"),
    ("p", "条形基础分层浇筑厚度不大于300mm。"),
    ("p", "混凝土养护时间不少于7d，掺缓凝剂的混凝土养护时间不少于14d。"),
    ("p", "受拉钢筋搭接长度不小于35d。"),
    ("p", "受拉钢筋搭接长度不小于300mm。"),
    ("p", "Φ12钢筋外露250mm，Φ12钢筋各露250cm。"),
    ("h", 2, "3.2冬期施工"),
    ("p", "混凝土出罐温度不低于10°C。"),
    ("p", "混凝土出罐温度控制在+15°C以上。"),
    ("p", "当混凝土出罐温度不低于5°C时，可直接浇筑。"),
    ("p", "混凝土入模温度不得低于5°C。"),
    ("p", "筏板分层浇筑厚度不大于500mm。"),
    ("p", "受拉钢筋搭接长度不小于1.2倍锚固长度。"),
    ("h", 2, "3.3基础施工"),
    ("p", "1、条形基础"),
    ("p", "分层浇筑厚度不大于250mm。"),
    ("p", "2、筏板"),
    ("p", "分层浇筑厚度不大于600mm。"),
]
LABOUR = [
    ("h", 1, "四、劳动力安排"),
    ("t", [["序号", "工种", "人数"], ["1", "木工", "8"], ["2", "钢筋工", "6~8"], ["3", "混凝土工", "4"],
           ["合计", "合计", "20"]]),
    ("t", [["工种", "人数"], ["木工", "3"], ["钢筋工", "4"], ["小计", "7"], ["混凝土工", "5"], ["架子工", "2"],
           ["小计", "8"], ["合计", "15"]]),
    ("t", [["工种", "人数"], ["木工", "4-6"], ["钢筋工", "4-8"], ["合计", "8~14人"]]),
    ("t", [["工种", "人数"], ["木工", "8"], ["钢筋工", "13"], ["合计", "8~14人"]]),
]
SITE = [
    ("h", 1, "五、质量与安全"),
    ("p", "每户进户门处设置标识，校内道路保持畅通，户外作业注意防暑。"),
    ("p", "本工程属高层建筑，应提高层间协调。"),
    ("p", "参照沈阳地区经验，南京供应商的材料由上海建工集团有限公司运输，经东南通道进场，加大连接部位检查。"),
    ("p", "XX路一侧设置围挡。"),
]
PLAN = [*OVERVIEW, *METHODS, *LABOUR, *SITE]
EXPECTED = {
    (KIND_VALUES, "分层厚度", "条形基础", "", ("不大于300mm", "不大于250mm")),
    (KIND_VALUES, "出罐温度", "混凝土", "冬期", ("不低于10°C", "控制在+15°C以上")),
    (KIND_TOTAL, "8", "7"),
    (KIND_TOTAL, "8~14人", "21人"),
    (KIND_PLACEHOLDER, "某工程"),
    (KIND_PLACEHOLDER, "XX"),
    (KIND_OVERVIEW, "每户"),
    (KIND_OVERVIEW, "校内"),
    (KIND_OVERVIEW, "高层"),
    (KIND_OVERVIEW, "沈阳"),
    (KIND_MAGNITUDE, "250cm"),
}
ENGLISH_CODES = re.compile(r"[A-Za-z]+_[A-Za-z]+|\b(?:lower|upper|exact|range|true|false|none|null)\b", re.I)


def build_docx(blocks: list[tuple], *, picture: bool = False) -> bytes:
    document = Document()
    document.add_heading("混凝土工程施工方案", 0)
    for block in blocks:
        if block[0] == "h":
            document.add_heading(block[2], block[1])
        elif block[0] == "p":
            document.add_paragraph(block[1])
        else:
            rows = block[1]
            # table.cell() rescans the whole grid on every call; long tables are built row by row.
            table = document.add_table(rows=0, cols=max(len(row) for row in rows))
            for row in rows:
                for cell, text in zip(table.add_row().cells, row):
                    cell.text = text
    if picture:
        from PIL import Image

        image = io.BytesIO()
        Image.new("RGB", (4, 4), "white").save(image, "PNG")
        image.seek(0)
        document.add_picture(image)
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
    )


def gold_plan(sha256: str) -> Path | None:
    """A real plan found by its content: in a runtime project's inbox, or in the folder holding
    this repository or the repository a runtime project was compiled from."""

    from cdm_ir.vnext.server import resolve_runtime_dir

    projects = resolve_runtime_dir() / "desktop-projects"
    folders = [*sorted(projects.glob("*/inbox/references")), REPO_ROOT.parent]
    for manifest in sorted(projects.glob("*/project.json")):
        try:
            outputs = json.loads(manifest.read_text(encoding="utf-8")).get("compiler_outputs_ref")
        except (OSError, ValueError):
            continue
        if isinstance(outputs, str) and len(Path(outputs).parents) > 1:
            folders.append(Path(outputs).parents[1].parent)
    for folder in dict.fromkeys(folders):
        for path in sorted(folder.glob("*.docx")):
            if hashlib.sha256(path.read_bytes()).hexdigest() == sha256:
                return path
    return None


def scan(blocks: list[tuple]):
    return scan_plan_consistency(parse_docx_bytes(build_docx(blocks), entry_id=ENTRY_ID))


def statements(blocks: list[tuple]) -> list[str]:
    return [item["statement"] for item in scan(blocks).candidates]


def signature(candidate: dict) -> tuple:
    kind = candidate["kind"]
    if kind == KIND_VALUES:
        values = tuple(item["value"] for item in candidate["values"])
        return kind, candidate["parameter"], candidate["object"], candidate.get("condition", ""), values
    if kind == KIND_TOTAL:
        return kind, candidate["written"], candidate["recomputed"]
    if kind == KIND_PLACEHOLDER:
        return kind, candidate["text"]
    if kind == KIND_OVERVIEW:
        return kind, candidate["word"]
    if kind == KIND_GRADES:
        return kind, candidate["word"], tuple(item["value"] for item in candidate["values"])
    if kind == KIND_MATERIAL or "quantity" in candidate:
        named = candidate.get("material") or candidate["quantity"]
        return kind, named, tuple(item["value"] for item in candidate["values"])
    return kind, re.search(r"中 (\S+) 合", candidate["statement"]).group(1)


def places(candidate: dict) -> list[dict]:
    found = list(candidate.get("places") or ())
    for value in candidate.get("values") or ():
        found.extend(value["places"])
    return found


class SyntheticPlanScanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.plan = parse_docx_bytes(build_docx(PLAN), entry_id=ENTRY_ID)
        cls.result = scan_plan_consistency(cls.plan)
        cls.by_signature = {signature(item): item for item in cls.result.candidates}

    def test_exactly_the_planted_candidates(self) -> None:
        self.assertEqual(set(self.by_signature), EXPECTED)
        self.assertEqual(len(self.result.candidates), len(EXPECTED))

    def test_pairs_need_same_parameter_objects_conditions_and_bound(self) -> None:
        parameters = [item["parameter"] for item in self.result.candidates if item["kind"] == KIND_VALUES]
        # 入模温度: general vs 冬期; 筏板: 冬期 vs none; 养护时间: one paragraph; 搭接长度: 35d / 1.2倍 are relative.
        self.assertEqual(sorted(parameters), ["出罐温度", "分层厚度"])
        thickness = self.by_signature[(KIND_VALUES, "分层厚度", "条形基础", "", ("不大于300mm", "不大于250mm"))]
        self.assertIn("上限", thickness["statement"])
        self.assertEqual([item["places"][0]["section"] for item in thickness["values"]], ["3.1混凝土浇筑", "3.3基础施工"])

    def test_condition_values_and_object_less_values_are_not_compared(self) -> None:
        tapping = self.by_signature[(KIND_VALUES, "出罐温度", "混凝土", "冬期", ("不低于10°C", "控制在+15°C以上"))]
        self.assertNotIn("当混凝土出罐温度", json.dumps(tapping, ensure_ascii=False))
        self.assertEqual(self.result.coverage["parameter_values"], 11)
        quotes = [place["quote"] for item in self.result.candidates for place in places(item)]
        self.assertFalse([quote for quote in quotes if "8°C" in quote])

    def test_table_totals_with_subtotals_and_ranges(self) -> None:
        subtotal = self.by_signature[(KIND_TOTAL, "8", "7")]
        self.assertIn("“小计”一行写“8”", subtotal["statement"])
        self.assertIn("与所写合计不同", subtotal["statement"])
        self.assertEqual(subtotal["rows"], ["混凝土工 5", "架子工 2"])
        ranged = self.by_signature[(KIND_TOTAL, "8~14人", "21人")]
        self.assertIn("不在 8～14人 之内", ranged["statement"])
        self.assertEqual(ranged["places"][0]["quote"], "合计 8~14人")
        writtens = {item["written"] for item in self.result.candidates if item["kind"] == KIND_TOTAL}
        self.assertNotIn("20", writtens)
        self.assertNotIn("15", writtens)

    def test_placeholders_name_the_overview_field(self) -> None:
        project = self.by_signature[(KIND_PLACEHOLDER, "某工程")]
        self.assertIn("工程概况“工程名称”一栏写的就是“某工程”", project["statement"])
        self.assertEqual(project["places"][0]["section"], "一、工程概况")
        self.assertIn("XX路一侧设置围挡", self.by_signature[(KIND_PLACEHOLDER, "XX")]["places"][0]["quote"])

    def test_overview_words_are_judged_against_the_plans_own_overview(self) -> None:
        household = self.by_signature[(KIND_OVERVIEW, "每户")]
        self.assertEqual(household["statement"], "正文用了住宅用语“每户”（1 处）；工程概况写用途为“车间”。")
        self.assertEqual(household["basis"]["section"], "一、工程概况")
        self.assertIn("车间", household["basis"]["quote"])
        self.assertIn("层数为“地上3层,局部4层”、建筑高度 15.6m", self.by_signature[(KIND_OVERVIEW, "高层")]["statement"])
        shenyang = self.by_signature[(KIND_OVERVIEW, "沈阳")]
        self.assertIn("（辽宁，1 处）", shenyang["statement"])
        self.assertIn("工程地址为“江苏省南通市崇川区”", shenyang["statement"])
        self.assertEqual([place["section"] for place in shenyang["places"]], ["五、质量与安全"])
        words = {item["word"] for item in self.result.candidates if item["kind"] == KIND_OVERVIEW}
        self.assertFalse(words & {"户外", "南京", "上海", "南通", "大连"})
        self.assertEqual(self.result.coverage["overview"]["use"], "车间")

    def test_overview_that_allows_the_words_raises_nothing(self) -> None:
        overview = [
            ("h", 1, "一、工程概况"),
            ("t", [["建设地点", "辽宁省沈阳市浑南区"], ["使用功能", "住宅"]]),
            ("p", "本工程为高层住宅，地上18层，建筑高度54m。"),
        ]
        words = {item["word"] for item in scan([*overview, *SITE]).candidates if item["kind"] == KIND_OVERVIEW}
        self.assertEqual(words, {"校内"})

    def test_without_an_overview_nothing_is_judged_against_it(self) -> None:
        result = scan([*METHODS, *SITE])
        self.assertFalse([item for item in result.candidates if item["kind"] == KIND_OVERVIEW])
        self.assertFalse(result.coverage["overview"]["found"])
        self.assertIn((KIND_PLACEHOLDER, "XX"), {signature(item) for item in result.candidates})

    def test_rebar_length_over_a_hundred_diameters(self) -> None:
        magnitude = self.by_signature[(KIND_MAGNITUDE, "250cm")]
        self.assertEqual(magnitude["statement"], "“Φ12钢筋各露250cm”中 250cm 合 2500mm，是钢筋直径 12mm 的 208 倍。")

    def test_candidates_are_chinese_sentences_with_verbatim_quotes(self) -> None:
        paragraphs = {item.paragraph_id: item for item in self.plan.paragraphs}
        rows = plan_text_rows(self.plan)
        for candidate in self.result.candidates:
            self.assertTrue(re.fullmatch(r"[\u4e00-\u9fff]+", candidate["kind"]))
            self.assertIsNone(ENGLISH_CODES.search(candidate["statement"]), candidate["statement"])
            self.assertTrue(places(candidate), candidate["statement"])
            for place in places(candidate):
                self.assertLessEqual(len(place["quote"]), QUOTE_LIMIT)
                self.assertIn(place["quote"], paragraphs[place["paragraph_id"]].text)
                found = find_quote(rows, place["quote"], place["paragraph_id"])
                self.assertEqual(found[0].paragraph_id, place["paragraph_id"])


class ExecutorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.document = inbox_document(build_docx(PLAN, picture=True))
        cls.execute = staticmethod(make_plan_consistency_executor(MemoryPlanInbox([cls.document])))

    def run_tool(self, **parameters) -> dict:
        return self.execute({"inbox_entry_id": ENTRY_ID, **parameters}, None)

    def test_full_scan_envelope(self) -> None:
        output = self.run_tool()
        self.assertEqual(output["status"], "ok")
        data = output["data"]
        total = len(EXPECTED)
        self.assertEqual(output["counts"], {"total": total, "returned": total, "truncated": False})
        self.assertEqual({signature(item) for item in data["candidates"]}, EXPECTED)
        self.assertEqual(
            output["summary"],
            f"《混凝土工程施工方案》扫出 {total} 条候选（参数多值 2、合计不符 2、占位名称 2、与概况不符 4、数值存疑 1），"
            "均需读原文确认。",
        )
        self.assertEqual([hint["tool"] for hint in output["next_hints"]], ["plan.read", "review.findings.record"])
        self.assertIn("不比较", data["coverage"]["not_compared"])
        self.assertTrue(any(re.search(r"1 处图片；图片里的表格和文字不在扫描范围内", item) for item in output["warnings"]))
        rows = plan_text_rows(parse_inbox_document_cached(self.document))
        for candidate in data["candidates"]:
            for place in places(candidate):
                found = find_quote(rows, place["quote"], place["paragraph_id"])
                self.assertEqual(found[0].paragraph_id, place["paragraph_id"])

    def test_section_keeps_candidates_touching_it(self) -> None:
        output = self.run_tool(section="3.2")
        self.assertEqual(output["data"]["scope"], {"section_path": "3.2", "section": "3.2冬期施工"})
        self.assertEqual({item["parameter"] for item in output["data"]["candidates"]}, {"出罐温度"})
        self.assertTrue(output["summary"].startswith("《混凝土工程施工方案》“3.2冬期施工”部分扫出 1 条候选"))
        chapter = self.run_tool(section="三、施工方法")
        self.assertEqual(
            {signature(item)[0] for item in chapter["data"]["candidates"]}, {KIND_VALUES, KIND_MAGNITUDE},
        )

    def test_topic_matches_the_description_not_the_quotes(self) -> None:
        temperature = self.run_tool(topic="温度")["data"]["candidates"]
        self.assertEqual([item["parameter"] for item in temperature], ["出罐温度"])
        place = self.run_tool(topic="地名")["data"]["candidates"]
        self.assertEqual([item["word"] for item in place], ["沈阳"])
        totals = self.run_tool(topic="合计")["data"]["candidates"]
        self.assertEqual({item["kind"] for item in totals}, {KIND_TOTAL})
        self.assertEqual(self.run_tool(topic="围挡")["status"], "empty")

    def test_errors(self) -> None:
        missing = make_plan_consistency_executor(None)({"inbox_entry_id": ENTRY_ID}, None)
        self.assertEqual(missing["error"]["code"], "precondition_missing")
        unknown = self.execute({"inbox_entry_id": "inbox:reference:ffffffffffffffff"}, None)
        self.assertEqual(unknown["error"]["code"], "not_found")
        section = self.run_tool(section="9.9")
        self.assertEqual(section["error"]["code"], "not_found")
        self.assertIn("plan.sections", section["error"]["recovery_hint"])
        self.assertEqual(self.run_tool(limit=5)["error"]["code"], "invalid_args")
        self.assertEqual(self.run_tool(topic="温" * 21)["error"]["code"], "invalid_args")

    def test_empty_result_does_not_claim_consistency(self) -> None:
        document = inbox_document(build_docx([("h", 1, "一、施工方法"), ("p", "混凝土入模温度不应低于10°C。")]))
        output = make_plan_consistency_executor(MemoryPlanInbox([document]))({"inbox_entry_id": ENTRY_ID}, None)
        self.assertEqual(output["status"], "empty")
        self.assertIn("不代表方案内部一致", output["summary"])
        self.assertFalse(output["data"]["coverage"]["overview"]["found"])

    def test_candidate_cap_and_byte_budget_truncate_with_a_warning(self) -> None:
        with mock.patch.object(tools, "CANDIDATE_LIMIT", 3):
            capped = self.run_tool()
        self.assertEqual(capped["status"], "truncated")
        self.assertEqual(capped["counts"], {"total": len(EXPECTED), "returned": 3, "truncated": True})
        self.assertIn(f"候选共 {len(EXPECTED)} 条，只返回前 3 条", " ".join(capped["warnings"]))
        with mock.patch.object(tools, "RESPONSE_BUDGET", 6_000):
            fitted = self.run_tool()
        returned = fitted["counts"]["returned"]
        self.assertTrue(1 <= returned < len(EXPECTED))
        self.assertLessEqual(host_rendered_bytes(fitted), 6_000)
        self.assertIn(f"只返回前 {returned} 条", " ".join(fitted["warnings"]))


FACTORY = [
    ("h", 1, "一、工程概况"),
    ("t", [["工程名称", "综合厂房"], ["建设地点", "江苏省南通市崇川区"], ["使用功能", "车间"]]),
    ("p", "本工程地上3层，框架结构，建筑高度15.6m。"),
]


class ReviewedWordingTests(unittest.TestCase):
    """Common plan wordings from the review that are not inconsistencies, next to ones that still are."""

    def assertNothing(self, blocks: list[tuple]) -> None:
        self.assertEqual(statements(blocks), [])

    def test_threshold_and_method_conditions_belong_to_the_parameter(self) -> None:
        self.assertNothing([
            ("h", 1, "一、混凝土浇筑"),
            ("p", "混凝土搅拌时间不少于90s。"),
            ("p", "混凝土搅拌时间不少于135s（冬期施工）。"),
        ])
        self.assertNothing([
            ("h", 1, "一、冬期施工"),
            ("p", "采用综合蓄热法时，混凝土入模温度不得低于10°C。"),
            ("p", "采用负温养护法时，混凝土入模温度不得低于5°C。"),
        ])
        self.assertNothing([
            ("h", 1, "一、混凝土运输"),
            ("p", "（1）当气温不高于25°C时，混凝土从搅拌机卸出到浇筑完毕的延续时间不宜超过90min。"),
            ("p", "（2）当气温高于25°C时，混凝土从搅拌机卸出到浇筑完毕的延续时间不宜超过60min。"),
        ])
        self.assertNothing([
            ("h", 1, "一、混凝土浇筑"),
            ("p", "当粗骨料粒径大于25mm时，混凝土倾落高度不宜超过3m。"),
            ("p", "当粗骨料粒径不大于25mm时，混凝土倾落高度不宜超过6m。"),
        ])
        same = scan([
            ("h", 1, "一、冬期施工"),
            ("p", "采用综合蓄热法时，混凝土入模温度不得低于10°C。"),
            ("p", "采用综合蓄热法时，混凝土入模温度不得低于5°C。"),
        ]).candidates
        self.assertEqual([(item["parameter"], item["when"]) for item in same], [("入模温度", "采用综合蓄热法时")])
        self.assertIn("条件：采用综合蓄热法时", same[0]["statement"])

    def test_run_in_titles_and_lead_ins_end_at_the_next_member(self) -> None:
        self.assertNothing([
            ("h", 1, "一、基础施工"),
            ("p", "1、条形基础：浇筑前清理基槽内杂物。"),
            ("p", "混凝土分层浇筑厚度不大于500mm。"),
            ("p", "2、筏板基础：采用斜面分层、薄层浇筑。"),
            ("p", "混凝土分层浇筑厚度不大于300mm。"),
        ])
        self.assertNothing([
            ("h", 1, "一、基础施工"),
            ("p", "条形基础施工应符合下列要求:"),
            ("p", "混凝土分层浇筑厚度不大于500mm。"),
            ("p", "筏板施工采用斜面分层。"),
            ("p", "混凝土分层浇筑厚度不大于300mm。"),
        ])

    def test_header_rows_of_months_storeys_and_years_are_not_summed(self) -> None:
        self.assertNothing([("h", 1, "一、进度"), ("t", [
            ["项目", "2024年", "2025年"], ["混凝土(m3)", "100", "200"], ["钢筋(t)", "10", "20"], ["合计", "110", "220"],
        ])])
        self.assertNothing([("h", 1, "一、劳动力计划"), ("t", [
            ["工种", "3月", "4月", "5月"], ["木工", "10", "20", "15"], ["钢筋工", "8", "12", "10"], ["合计", "18", "32", "25"],
        ])])
        self.assertNothing([("h", 1, "一、工程量"), ("t", [
            ["构件", "1层", "2层", "3层"], ["柱", "20", "20", "18"], ["梁", "30", "30", "28"], ["合计", "50", "50", "46"],
        ])])
        self.assertNothing([("h", 1, "一、进度"), ("t", [
            ["工序", "第1周", "第2周"], ["支模", "5", "3"], ["浇筑", "2", "4"], ["合计", "7", "7"],
        ])])
        wrong = scan([("h", 1, "一、劳动力计划"), ("t", [
            ["工种", "3月", "4月"], ["木工", "10", "20"], ["钢筋工", "8", "12"], ["合计", "18", "30"],
        ])]).candidates
        self.assertEqual([(item["column"], item["written"], item["recomputed"]) for item in wrong], [("4月", "30", "32")])
        wrong_total = scan([("h", 1, "一、劳动力"), ("t", [["工种", "人数"], ["木工", "10"], ["钢筋工", "20"], ["合计", "35"]])])
        self.assertEqual([signature(item) for item in wrong_total.candidates], [(KIND_TOTAL, "35", "30")])

    def test_totals_with_thousands_separators_keep_their_place(self) -> None:
        def quantities(total: str) -> list[tuple]:
            return [("h", 1, "一、工程量"), ("t", [
                ["项目", "数量"], ["C30混凝土", "1,200"], ["C35混凝土", "2,000"], ["合计", total],
            ])]

        self.assertNothing(quantities("3,200"))
        plan = parse_docx_bytes(build_docx(quantities("3,600")), entry_id=ENTRY_ID)
        (total,) = scan_plan_consistency(plan).candidates
        self.assertEqual((total["written"], total["recomputed"]), ("3,600", "3200"))
        self.assertEqual(total["places"][0]["quote"], "合计 3,600")
        found = find_quote(plan_text_rows(plan), total["places"][0]["quote"], total["places"][0]["paragraph_id"])
        self.assertEqual(found[0].paragraph_id, total["places"][0]["paragraph_id"])

    def test_surroundings_and_equipment_words_are_not_the_buildings_use(self) -> None:
        self.assertNothing([
            ("h", 1, "一、工程概况"),
            ("t", [["工程名称", "某大学3号学生宿舍楼"], ["建设地点", "江苏省南京市栖霞区"], ["使用功能", "学生宿舍"]]),
            ("p", "本工程地上6层，框架结构，建筑高度21.6m。"),
            ("h", 1, "二、文明施工"),
            ("p", "校内道路保持畅通，施工期间注意师生安全。"),
        ])
        self.assertNothing([
            ("h", 1, "一、工程概况"),
            ("t", [["建设地点", "江苏省南京市江宁区"], ["使用功能", "住宅"]]),
            ("p", "本工程地上18层，剪力墙结构，建筑高度54m，为高层住宅。"),
            ("h", 1, "二、文明施工"),
            ("p", "工地北侧紧邻小学，上下学时段注意学生通行安全。"),
        ])
        self.assertNothing([
            ("h", 1, "一、工程概况"),
            ("t", [["建设地点", "江苏省南通市崇川区"], ["使用功能", "厂房"]]),
            ("p", "本工程地上2层，钢结构，建筑高度12m。"),
            ("h", 1, "二、临时用电"),
            ("p", "配电箱采用户内型，室外给水管入户处设阀门井。"),
        ])
        site = [
            *FACTORY,
            ("h", 1, "二、文明施工"),
            ("p", "夜间施工避开周边住户休息时间。"),
            ("p", "场地东侧为已建高层住宅，基坑开挖时加强监测。"),
            ("p", "门口设专人指挥，保证过往师生安全。"),
        ]
        self.assertNothing(site)
        own = scan([*site, ("p", "3、周边道路的清洁:运输车辆出场前冲洗轮胎，以保证校内交通道路的清洁。")]).candidates
        self.assertEqual([signature(item) for item in own], [(KIND_OVERVIEW, "校内")])

    def test_storeys_are_the_tallest_building_named(self) -> None:
        result = scan([
            ("h", 1, "一、工程概况"),
            ("t", [["建设地点", "江苏省南通市崇川区"], ["使用功能", "住宅"]]),
            ("p", "本工程由1#、2#楼组成，1#楼地上6层；2#楼地上18层，剪力墙结构。"),
            ("h", 1, "二、施工部署"),
            ("p", "高层部分混凝土采用泵送。"),
        ])
        self.assertEqual(result.candidates, [])
        self.assertEqual(result.coverage["overview"]["storeys"], "地上18层")

    def test_place_names_inside_other_words_are_not_places(self) -> None:
        lines = [
            "模板支撑应遵循稳固、牢固原则。",
            "沿河北侧设置施工围挡。",
            "场地位于湖南岸，地下水位较高。",
            "沿江西侧布置临时道路。",
            "土方堆放在山东侧坡顶以外5m。",
            "基坑以西安全通道保持畅通。",
            "加固原有结构后再拆除旧楼板。",
            "沿河南侧设置排水沟。",
            "场地沿河北部设置截水沟。",
        ]
        self.assertNothing([*FACTORY, ("h", 1, "二、施工部署"), *(("p", line) for line in lines)])
        named = scan([
            *FACTORY,
            ("h", 1, "二、施工部署"),
            ("p", "参照西安地区经验组织施工。"),
            ("p", "以西安市地方标准为准。"),
            ("p", "材料由河南省运来。"),
        ]).candidates
        self.assertEqual({signature(item) for item in named}, {(KIND_OVERVIEW, "西安"), (KIND_OVERVIEW, "河南")})
        self.assertIn("（陕西，2 处）", next(item for item in named if item["word"] == "西安")["statement"])

    def test_an_empty_address_falls_back_to_where_the_plan_says_it_is(self) -> None:
        overview = [
            ("h", 1, "一、工程概况"),
            ("t", [["工程名称", "浑南产业园厂房"], ["工程地址", "/"], ["施工单位", "江苏南通建工集团有限公司"],
                   ["使用功能", "车间"]]),
            ("p", "本工程地上3层，框架结构。"),
            ("h", 1, "二、施工部署"),
            ("p", "本工程位于沈阳市浑南区，冬期较长，应提前做好冬施准备。"),
        ]
        result = scan(overview)
        self.assertEqual(result.candidates, [])
        location = "工程概况的工程地址一栏未填，“二、施工部署”写工程位于“沈阳市浑南区”"
        self.assertEqual(result.coverage["overview"]["location"], location)
        (foreign,) = scan([*overview, ("p", "参照洛阳地区经验组织施工。")]).candidates
        self.assertEqual(foreign["word"], "洛阳")
        self.assertTrue(foreign["statement"].endswith(f"；{location}。"))

    def test_tie_bars_reaching_a_metre_are_not_length_errors(self) -> None:
        self.assertNothing([
            ("h", 1, "一、砌体"),
            ("p", "填充墙与柱之间设2Φ6@500拉结筋伸出1000mm。"),
            ("p", "构造柱预留2Φ6拉结钢筋伸入长度1000mm。"),
        ])

    def test_values_that_differ_still_pair(self) -> None:
        units = scan([
            ("h", 1, "一、混凝土"),
            ("p", "混凝土分层浇筑厚度不大于500mm。"),
            ("p", "混凝土分层浇筑厚度不大于40cm。"),
            ("p", "混凝土入模温度不低于10℃。"),
            ("p", "混凝土入模温度不低于5°C。"),
        ]).candidates
        self.assertEqual(sorted(item["parameter"] for item in units), ["入模温度", "分层厚度"])
        bounds = scan([
            ("h", 1, "一、混凝土"),
            ("p", "混凝土入模温度不低于5°C。"),
            ("p", "混凝土入模温度不高于35°C。"),
            ("p", "混凝土入模温度不宜高于30°C。"),
        ]).candidates
        self.assertEqual([[value["value"] for value in item["values"]] for item in bounds], [["不高于35°C", "不宜高于30°C"]])
        joined = scan([
            ("h", 1, "一、混凝土"),
            ("p", "混凝土入模温度不低于5°C，且不高于35°C。"),
            ("p", "混凝土入模温度不高于30°C。"),
        ]).candidates
        self.assertEqual([[value["value"] for value in item["values"]] for item in joined], [["不高于35°C", "不高于30°C"]])


class FollowUpWordingTests(unittest.TestCase):
    """The review's follow-up items: qualifiers, unnumbered titles, quoted codes, table layouts,
    material origins, general remarks and 某单位工程; each next to wordings that still count."""

    def assertNothing(self, blocks: list[tuple]) -> None:
        self.assertEqual(statements(blocks), [])

    def test_qualifiers_tell_cases_of_one_parameter_apart(self) -> None:
        for heading, first, second in (
            ("一、混凝土", "三层及以下柱混凝土强度等级为C35。", "四层及以上柱混凝土强度等级为C30。"),
            ("一、混凝土", "±0.000以下混凝土强度等级为C35。", "±0.000以上混凝土强度等级为C30。"),
            ("一、混凝土", "泵送混凝土坍落度宜为180mm。", "非泵送混凝土坍落度宜为70mm。"),
            ("一、混凝土养护", "混凝土养护时间不少于7d。", "掺缓凝剂的混凝土养护时间不少于14d。"),
            ("一、钢筋绑扎", "柱加密区箍筋间距为100mm。", "柱非加密区箍筋间距为200mm。"),
            ("一、钢筋连接", "Φ12钢筋搭接长度不小于420mm。", "Φ25钢筋搭接长度不小于1000mm。"),
            ("一、混凝土养护", "混凝土养护时间不少于7d。", "掺缓凝剂时，混凝土养护时间不少于14d。"),
            ("一、混凝土养护", "不掺缓凝剂的混凝土养护时间不少于7d。", "掺缓凝剂的混凝土养护时间不少于14d。"),
            ("一、混凝土", "1~3层柱混凝土强度等级为C35。", "4~6层柱混凝土强度等级为C30。"),
            ("一、混凝土", "泵送混凝土，坍落度宜为180mm。", "非泵送混凝土，坍落度宜为70mm。"),
        ):
            with self.subTest(first=first):
                self.assertNothing([("h", 1, heading), ("p", first), ("p", second)])
        self.assertNothing([
            ("h", 1, "一、混凝土"),
            ("p", "1、±0.000以下结构"),
            ("p", "混凝土强度等级为C35。"),
            ("p", "2、±0.000以上结构"),
            ("p", "混凝土强度等级为C30。"),
        ])
        (lap,) = scan([
            ("h", 1, "一、钢筋连接"),
            ("p", "钢筋直径大于28mm时不宜采用绑扎搭接，受压钢筋搭接长度不小于300mm。"),
            ("p", "受压钢筋搭接长度不小于200mm。"),
        ]).candidates
        self.assertNotIn("qualifier", lap)
        (pumping,) = scan([
            ("h", 1, "一、冬期施工"),
            ("p", "混凝土入模温度不应低于10°C。"),
            ("p", "1、混凝土泵送"),
            ("p", "进行混凝土泵送前用热水润洗输送管，混凝土入模温度要求不低于5°C。"),
        ]).candidates
        self.assertEqual(len(pumping["values"]), 2)
        for first, second, qualifier in (
            ("泵送混凝土坍落度宜为180mm。", "泵送混凝土坍落度宜为160mm。", "泵送"),
            ("非泵送混凝土坍落度宜为70mm。", "非泵送混凝土坍落度宜为50mm。", "非泵送"),
            ("三层及以下柱混凝土强度等级为C35。", "3层及以下柱混凝土强度等级为C30。", "3层及以下"),
            ("一至三层柱混凝土强度等级为C35。", "1~3层柱混凝土强度等级为C30。", "1~3层"),
            ("柱加密区箍筋间距为100mm。", "柱加密区箍筋间距为150mm。", "加密区"),
            ("柱非加密区箍筋间距为200mm。", "柱非加密区箍筋间距为150mm。", "非加密区"),
            ("Φ12钢筋搭接长度不小于420mm。", "φ12钢筋搭接长度不小于500mm。", "Φ12"),
            ("Φ12钢筋搭接长度不小于420mm。", "直径12mm的钢筋搭接长度不小于500mm。", "Φ12"),
            ("直径大于25mm的钢筋搭接长度不小于1000mm。", "直径>25mm的钢筋搭接长度不小于900mm。", "直径>25"),
            ("掺缓凝剂的混凝土养护时间不少于14d。", "掺加缓凝剂的混凝土养护时间不少于10d。", "掺缓凝剂"),
        ):
            with self.subTest(qualifier=qualifier):
                (candidate,) = scan([("h", 1, "一、施工要求"), ("p", first), ("p", second)]).candidates
                self.assertEqual(candidate["qualifier"], qualifier)
                self.assertIn(f"限定：{qualifier}", candidate["statement"])
        mixed = scan([
            ("h", 1, "一、混凝土"),
            ("p", "泵送混凝土坍落度宜为180mm，非泵送混凝土坍落度宜为70mm。"),
            ("p", "泵送混凝土坍落度宜为160mm。"),
        ]).candidates
        self.assertEqual([[value["value"] for value in item["values"]] for item in mixed], [["宜为180mm", "宜为160mm"]])

    def test_unnumbered_title_lines_scope_the_paragraphs_below(self) -> None:
        self.assertNothing([
            ("h", 1, "一、基础施工"),
            ("p", "条形基础施工"),
            ("p", "混凝土分层浇筑厚度不大于500mm。"),
            ("p", "筏板基础施工"),
            ("p", "混凝土分层浇筑厚度不大于300mm。"),
        ])
        (strip,) = scan([
            ("h", 1, "一、基础施工"),
            ("p", "条形基础施工"),
            ("p", "混凝土分层浇筑厚度不大于500mm。"),
            ("p", "表1 筏板基础混凝土配合比"),
            ("p", "混凝土分层浇筑厚度不大于300mm。"),
        ]).candidates
        self.assertEqual(strip["object"], "条形基础、混凝土")
        (inner,) = scan([
            ("h", 1, "一、基础施工"),
            ("p", "条形基础施工"),
            ("p", "混凝土分层浇筑厚度不大于500mm。"),
            ("p", "质量要求"),
            ("p", "混凝土分层浇筑厚度不大于300mm。"),
        ]).candidates
        self.assertEqual(inner["object"], "条形基础、混凝土")
        (slump,) = scan([
            ("h", 1, "一、混凝土"),
            ("p", "混凝土坍落度宜为180mm。"),
            ("p", "柱混凝土强度等级C30"),
            ("p", "混凝土坍落度宜为160mm。"),
        ]).candidates
        self.assertEqual(slump["object"], "混凝土")

    def test_values_quoted_from_codes_are_not_this_projects(self) -> None:
        own = ("p", "本工程混凝土入模温度不低于10°C。")
        self.assertNothing([("h", 1, "一、混凝土"), ("p", "规范规定混凝土入模温度不得低于5°C。"), own])
        self.assertNothing([
            ("h", 1, "一、混凝土"), ("p", "按《混凝土结构工程施工规范》规定，混凝土入模温度不得低于5°C。"), own,
        ])
        self.assertNothing([("h", 1, "一、混凝土"), ("p", "按GB 50666-2011的规定，混凝土入模温度不得低于5°C。"), own])
        meets = scan([("h", 1, "一、混凝土"), ("p", "混凝土入模温度不低于5°C（满足规范要求）。"), own]).candidates
        self.assertEqual([item["parameter"] for item in meets], ["入模温度"])

    def test_table_totals_follow_the_tables_layout(self) -> None:
        def labour(*tables: list[list[str]], between: str = "") -> list[tuple]:
            blocks: list[tuple] = [("h", 1, "一、劳动力"), ("t", tables[0])]
            if between:
                blocks.append(("p", between))
            return [*blocks, *(("t", table) for table in tables[1:])]

        breakdown = [["工种", "人数"], ["钢筋工", "20"], ["其中：焊工", "5"], ["木工", "30"]]
        machines = [["设备名称", "数量", "单机功率(kW)"], ["塔吊", "1", "45"], ["输送泵", "2", "90"], ["振捣棒", "10", "1.5"]]
        grouped = [["工种", "人数"], ["木工", "10"], ["钢筋工", "20"], ["小计", "30"], ["混凝土工", "5"], ["架子工", "5"],
                   ["小计", "10"], ["管理人员", "3"]]
        first_page = [["工种", "人数"], ["木工", "10"], ["钢筋工", "20"]]
        second_page = [["混凝土工", "5"], ["架子工", "5"]]
        self.assertNothing(labour([*breakdown, ["合计", "50"]]))
        self.assertNothing(labour([*machines, ["合计", "", "240"]]))
        self.assertNothing(labour([*grouped, ["合计", "43"]]))
        self.assertNothing(labour(first_page, [*second_page, ["合计", "40"]]))
        self.assertNothing(labour(first_page, [*second_page, ["合计", "40"]], between="续表1"))
        self.assertNothing(labour(first_page, [*second_page, ["合计", "10"]]))

        def totals(blocks: list[tuple]) -> list[tuple]:
            return [(item["column"], item["written"], item["recomputed"], item["rows"]) for item in scan(blocks).candidates]

        self.assertEqual(totals(labour([*breakdown, ["合计", "55"]])), [("人数", "55", "50", ["钢筋工 20", "木工 30"])])
        self.assertEqual(totals(labour([*machines, ["合计", "12", "240"]])), [("数量", "12", "13", ["塔吊 1 45", "输送泵 2 90", "振捣棒 10 1.5"])])
        self.assertEqual(totals(labour([*grouped, ["合计", "44"]])), [("人数", "44", "43", ["小计 30", "小计 10", "管理人员 3"])])
        self.assertEqual(
            totals(labour(first_page, [*second_page, ["合计", "45"]])),
            [("人数", "45", "40", ["木工 10", "钢筋工 20", "混凝土工 5", "架子工 5"])],
        )
        self.assertEqual(
            totals(labour([*first_page, ["合计", "30"]], second_page, [["管理人员", "3"], ["合计", "14"]])),
            [("人数", "14", "13", ["混凝土工 5", "架子工 5", "管理人员 3"])],
        )
        self.assertEqual(
            totals(labour(first_page, [*second_page, ["合计", "40"]], between="注：以下为主体阶段人员。")),
            [("", "40", "10", ["混凝土工 5", "架子工 5"])],
        )
        self.assertEqual(
            totals(labour(first_page, [["工种", "人数"], *second_page, ["合计", "12"]])),
            [("人数", "12", "10", ["混凝土工 5", "架子工 5"])],
        )
        self.assertEqual(
            totals(labour(first_page, [["混凝土工", "5", "白班"], ["架子工", "5", "夜班"], ["合计", "12", ""]])),
            [("", "12", "10", ["混凝土工 5 白班", "架子工 5 夜班"])],
        )

    def test_material_origins_and_general_remarks_are_not_about_this_site(self) -> None:
        self.assertNothing([*FACTORY, ("h", 1, "二、材料"), ("p", "细骨料采用江西赣江中砂，含泥量不大于3%。")])
        self.assertNothing([*FACTORY, ("h", 1, "二、材料"), ("p", "钢筋采用河北产HRB400钢筋。")])
        self.assertNothing([*FACTORY, ("h", 1, "二、垂直运输"), ("p", "施工电梯适用于高层建筑，本工程采用物料提升机。")])
        named = scan([
            *FACTORY, ("h", 1, "二、施工部署"), ("p", "参照江西地区经验组织施工。"), ("p", "本工程各高层同时浇筑。"),
        ]).candidates
        self.assertEqual({signature(item) for item in named}, {(KIND_OVERVIEW, "江西"), (KIND_OVERVIEW, "高层")})

    def test_some_unit_project_is_a_general_term(self) -> None:
        self.assertNothing([
            *FACTORY, ("h", 1, "二、质量验收"),
            ("p", "如某单位工程验收不合格，应返工处理后重新验收。"),
            ("p", "某单位（子单位）工程完工后，由建设单位组织验收。"),
        ])
        named = scan([*FACTORY, ("h", 1, "二、质量验收"), ("p", "由某单位负责组织验收。")]).candidates
        self.assertEqual([signature(item) for item in named], [(KIND_PLACEHOLDER, "某单位")])


class UnitlessBoundTests(unittest.TestCase):
    """Bounds written without a unit (小于40): read in the unit the paragraph states or the
    dimension's only unit, else 需复核; a pair whose objects differ only by a heading is 需复核."""

    def test_bounds_without_a_unit_that_differ(self) -> None:
        for blocks, values, note, review in (
            (
                [("h", 1, "一、钢筋加工"), ("p", "箍筋弯折角度不大于4°。"), ("p", "1、质量要求"), ("p", "箍筋弯折角度不大于40。")],
                ("不大于4°", "不大于40"), "“不大于40”没写单位，按“°”读。", False,
            ),
            (
                [("h", 1, "一、冬期施工"), ("p", "砂浆入模温度不低于5°C。"), ("p", "砂浆入模温度不低于12。")],
                ("不低于5°C", "不低于12"), "“不低于12”没写单位，按“°C”读。", False,
            ),
            (
                [("h", 1, "一、钢筋连接"), ("p", "受拉钢筋接头面积百分率不大于25%。"), ("p", "受拉钢筋接头面积百分率不大于50。")],
                ("不大于25%", "不大于50"), "“不大于50”没写单位，按“%”读。", False,
            ),
            (
                [("h", 1, "一、混凝土"), ("p", "底板混凝土保护层厚度不小于40mm。"),
                 ("p", "尺寸单位为mm。底板混凝土保护层厚度不小于35。")],
                ("不小于40mm", "不小于35"), "“不小于35”没写单位，按“mm”读。", False,
            ),
            (
                [("h", 1, "一、钢筋绑扎"), ("p", "墙分布筋间距不大于200mm。"), ("p", "墙分布筋间距不大于250。")],
                ("不大于200mm", "不大于250"), "“不大于250”没写单位，推断不了量纲。需复核。", True,
            ),
        ):
            with self.subTest(values=values):
                (candidate,) = scan(blocks).candidates
                self.assertEqual(tuple(item["value"] for item in candidate["values"]), values)
                self.assertTrue(candidate["statement"].endswith(note), candidate["statement"])
                self.assertEqual(candidate.get("needs_review", False), review)

    def test_a_pair_across_a_member_heading_needs_review(self) -> None:
        (candidate,) = scan([
            ("h", 1, "一、钢筋焊接"),
            ("p", "电渣压力焊钢筋接头弯折角度小于40。"),
            ("h", 1, "二、质量通病防治"),
            ("h", 2, "2.1 梁筋闪光对焊接头弯折"),
            ("p", "钢筋弯折不大于4度。"),
        ]).candidates
        self.assertEqual(signature(candidate), (KIND_VALUES, "弯折角度", "钢筋", "", ("小于40", "不大于4度")))
        self.assertIn("（对象：钢筋，其中一处在写“梁”的标题下）", candidate["statement"])
        self.assertTrue(candidate["statement"].endswith("是否同一对象要读原文。需复核。"))
        self.assertTrue(candidate["needs_review"])

    def test_bounds_without_a_unit_that_agree_or_are_not_bounds(self) -> None:
        for blocks in (
            [("h", 1, "一、钢筋加工"), ("p", "箍筋弯折角度不大于4°。"), ("p", "箍筋弯折角度不大于4。")],
            [("h", 1, "一、钢筋绑扎"), ("p", "墙分布筋间距不大于200mm。"), ("p", "墙分布筋间距不大于20。")],
            [("h", 1, "一、混凝土"), ("p", "混凝土砂率不大于40%。"), ("p", "混凝土砂率不大于0.4。")],
            [("h", 1, "一、混凝土"), ("p", "混凝土振捣时间不少于20s。"), ("p", "混凝土振捣时间不少于3遍。"),
             ("p", "梁钢筋搭接长度不小于300mm。"), ("p", "梁钢筋搭接长度不小于35d。")],
            [("h", 1, "一、冬期施工"), ("p", "砂浆入模温度宜为15°C。"), ("p", "砂浆入模温度宜为20。")],
            [("h", 1, "一、冬期施工"), ("p", "砂浆入模温度不低于5°C。"), ("p", "当砂浆入模温度低于3时，应采取加热措施。")],
            [("h", 1, "一、质量通病防治"), ("p", "泵送混凝土坍落度不大于180mm。"), ("p", "3.2 泵送混凝土坍落度小于120。"),
             ("p", "原因分析：外加剂掺量不足。")],
            [("h", 1, "一、钢筋焊接"), ("p", "箍筋弯折角度不小于135。"), ("h", 1, "二、质量通病防治"),
             ("h", 2, "2.1 柱钢筋"), ("p", "钢筋弯折角度不小于90°。")],
            [("h", 1, "一、钢筋焊接"), ("p", "钢筋接头弯折角度不大于4°。"), ("h", 1, "二、质量通病防治"),
             ("h", 2, "2.1 柱钢筋"), ("p", "钢筋接头弯折角度不大于2°。")],
        ):
            with self.subTest(text=blocks[-1][-1]):
                self.assertEqual(statements(blocks), [])


class UnitDimensionTests(unittest.TestCase):
    """A torque, force, stress, current, voltage or power written in a unit of another dimension."""

    def test_units_of_another_dimension(self) -> None:
        for blocks, signed, wrong in (
            (
                [("h", 1, "一、钢筋连接"), ("p", "直螺纹接头用扭力扳手校核，拧紧扭矩不小于180N/m。"),
                 ("p", "锥螺纹接头拧紧力矩不小于200N·m。")],
                ("力矩", ("拧紧扭矩不小于180N/m", "拧紧力矩不小于200N·m")), "其中“N/m”不是力矩的单位。",
            ),
            (
                [("h", 1, "一、模板计算"), ("p", "经计算，次楞最大弯矩为1.2kN，满足要求。")],
                ("力矩", ("弯矩为1.2kN",)), "其中“kN”不是力矩的单位。",
            ),
            (
                [("h", 1, "一、混凝土"), ("p", "同条件试块抗压强度达到12kN后方可拆模。")],
                ("强度", ("强度达到12kN",)), "其中“kN”不是强度的单位。",
            ),
            (
                [("h", 1, "一、钢筋焊接"), ("t", [["钢筋直径(mm)", "焊接电流(V)", "焊接电压(V)"], ["20", "300", "40"]])],
                ("电流", ("电流(V)",)), "其中“V”不是电流的单位。",
            ),
        ):
            with self.subTest(quantity=signed[0], wrong=wrong):
                (candidate,) = scan(blocks).candidates
                self.assertEqual(signature(candidate), (KIND_MAGNITUDE, *signed))
                self.assertTrue(candidate["statement"].endswith(wrong), candidate["statement"])

    def test_units_of_one_dimension_and_quantities_not_checked(self) -> None:
        for blocks in (
            [("h", 1, "一、混凝土"), ("p", "混凝土抗压强度达到1.2N/mm2前不得上人。"), ("p", "受冻前混凝土强度不低于4MPa。")],
            [("h", 1, "一、钢筋连接"), ("t", [["钢筋直径(mm)", "拧紧扭矩(N·m)"], ["20", "200"]]),
             ("p", "地脚螺栓紧固力矩为0.5kN·m。")],
            [("h", 1, "一、施工机具"), ("p", "力矩扳手(N·m)每半年校验一次，拉力扳手示值误差不大于5%。")],
            [("h", 1, "一、模板计算"), ("p", "施工荷载为2.5kN/m2，集中荷载2kN，地基承载力不小于120kPa。")],
            [("h", 1, "一、施工机具"), ("p", "振动棒功率为1.1kw，混凝土强度等级C30，强度达到设计强度的75%后拆模。")],
        ):
            with self.subTest(text=blocks[-1][-1]):
                self.assertEqual(statements(blocks), [])


class TableValueTests(unittest.TestCase):
    """A parameter the body gives differently from the plan's own table for the same objects;
    tables are not compared with each other."""

    COVER = [("p", "表1 钢筋保护层厚度"), ("t", [["构件", "保护层厚度(mm)"], ["柱", "30"], ["梁", "25"]])]

    def test_body_values_against_the_plans_tables(self) -> None:
        for blocks, signed in (
            (
                [("h", 1, "一、钢筋绑扎"), *self.COVER, ("p", "柱钢筋保护层厚度为25mm。")],
                ("保护层厚度", "柱、钢筋", "", ("表中“柱 保护层厚度(mm) 30”", "25mm")),
            ),
            (
                [("h", 1, "一、冬期施工"), ("t", [["项目", "要求"], ["混凝土入模温度", "≥10°C"], ["混凝土出机温度", "≥15°C"]]),
                 ("p", "混凝土入模温度不低于5°C。")],
                ("入模温度", "混凝土", "冬期", ("表中“混凝土入模温度 ≥10°C”", "不低于5°C")),
            ),
            (
                [("h", 1, "一、混凝土"), ("t", [["部位", "基础", "柱"], ["混凝土坍落度(mm)", "140", "180"]]),
                 ("p", "柱混凝土坍落度宜为160mm。")],
                ("坍落度", "柱、混凝土", "", ("表中“混凝土坍落度(mm) 柱 180”", "宜为160mm")),
            ),
        ):
            with self.subTest(parameter=signed[0]):
                plan = parse_docx_bytes(build_docx(blocks), entry_id=ENTRY_ID)
                (candidate,) = scan_plan_consistency(plan).candidates
                self.assertEqual(signature(candidate), (KIND_VALUES, *signed))
                self.assertIn("正文与表格写法不一", candidate["statement"])
                texts = {item.paragraph_id: item.text for item in plan.paragraphs}
                for place in places(candidate):
                    self.assertIn(place["quote"], texts[place["paragraph_id"]])
                self.assertEqual(len({place["paragraph_id"] for place in places(candidate)}), 2)

    def test_tables_that_agree_or_speak_of_other_things(self) -> None:
        for blocks in (
            [("h", 1, "一、钢筋绑扎"), *self.COVER, ("p", "柱钢筋保护层厚度为30mm。")],
            [("h", 1, "一、钢筋绑扎"), *self.COVER, ("p", "板钢筋保护层厚度为15mm。")],
            [("h", 1, "一、冬期施工"), ("t", [["项目", "要求"], ["混凝土入模温度", "≥10°C"]]),
             ("t", [["项目", "要求"], ["混凝土入模温度", "≥5°C"]])],
            [("h", 1, "一、冬期施工"), ("t", [["项目", "要求"], ["混凝土入模温度", "≥10°C"]]),
             ("p", "混凝土入模温度宜为12°C。")],
            [("h", 1, "一、钢筋绑扎"), ("t", [["项目", "要求"], ["钢筋保护层厚度", "25"]]), ("p", "钢筋保护层厚度为30mm。")],
        ):
            with self.subTest(text=blocks[-1][-1]):
                self.assertEqual(statements(blocks), [])
        (body,) = scan([
            ("h", 1, "一、钢筋绑扎"), *self.COVER, ("p", "柱钢筋保护层厚度为25mm。"), ("p", "柱钢筋保护层厚度为30mm。"),
        ]).candidates
        self.assertIn("在不同段落写法不一", body["statement"])
        self.assertEqual([item["value"] for item in body["values"]], ["25mm", "30mm"])


class MaterialListTests(unittest.TestCase):
    """Bar grades, electrodes and admixtures the body uses against the plan's own material list."""

    LISTED = [*FACTORY, ("p", "钢筋采用HRB400。")]
    BASIS = [
        *FACTORY,
        ("p", "外加剂采用聚羧酸减水剂。"),
        ("h", 1, "二、编制依据"),
        ("p", "《钢筋混凝土用钢 第1部分：热轧光圆钢筋》GB1499.1-2017（HPB300）"),
        ("h", 1, "三、混凝土"),
    ]

    def test_materials_the_list_leaves_out_or_gives_otherwise(self) -> None:
        for blocks, signed, phrase in (
            (
                [*FACTORY, ("t", [["材料", "规格"], ["钢筋", "HRB400"], ["混凝土", "C30"]]),
                 ("h", 1, "二、钢筋加工"), ("p", "箍筋采用HPB300级钢筋，弯钩平直段长度不小于10d。")],
                ("HPB300", ("HPB300",)), "方案自己的材料表（一、工程概况“钢筋”一行）只列 HRB400，没有这一牌号。",
            ),
            (
                [*FACTORY, ("p", "钢筋采用HRB400、HRB500。"), ("h", 1, "二、钢筋加工"), ("p", "构造柱纵筋采用二级钢筋。")],
                ("HRB335", ("二级钢筋",)), "“二级钢筋”是 HRB335 的旧称），方案自己的材料清单（一、工程概况）只列 HRB400、HRB500",
            ),
            (
                [("h", 1, "一、工程概况"), ("t", [["项目", "内容"], ["使用功能", "车间"], ["焊条", "E5015"]]),
                 ("h", 1, "二、钢筋焊接"), ("p", "帮条焊采用E4303焊条。")],
                ("E43", ("E4303",)), "只列 E5015，没有这一型号。",
            ),
            (
                [("h", 1, "一、材料要求"), ("p", "外加剂采用聚羧酸高性能减水剂。"),
                 ("h", 1, "二、混凝土浇筑"), ("p", "后浇带混凝土掺入膨胀剂，强度等级提高一级。")],
                ("膨胀剂", ("膨胀剂",)), "只列 减水剂，没有这一品种。",
            ),
            (
                [("h", 1, "一、材料"), ("t", [["类别", "部位", "牌号"], ["钢筋", "箍筋", "HPB300"], ["钢筋", "主筋", "HRB400"]]),
                 ("h", 1, "二、钢筋加工"), ("p", "框架梁箍筋采用HRB400钢筋。")],
                ("HRB400", ("HRB400",)), "写箍筋用 HPB300，正文写箍筋用“HRB400”（1 处）。",
            ),
        ):
            with self.subTest(material=signed[0]):
                (candidate,) = scan(blocks).candidates
                self.assertEqual(signature(candidate), (KIND_MATERIAL, *signed))
                self.assertIn(phrase, candidate["statement"])
                self.assertTrue(candidate["places"])

    def test_materials_the_list_covers_or_the_body_does_not_use(self) -> None:
        for blocks in (
            [*FACTORY, ("h", 1, "二、钢筋加工"), ("p", "箍筋采用HPB300级钢筋。")],
            [*self.LISTED, ("h", 1, "二、钢筋加工"), ("p", "梁纵筋均为三级钢，抗震构件采用HRB400E钢筋。")],
            [*self.LISTED, ("h", 1, "二、钢筋连接"), ("p", "直螺纹接头应满足I级接头性能要求，A级接头不得用于其他部位，焊工持一级证上岗。")],
            [*self.LISTED, ("h", 1, "二、钢筋加工"), ("p", "规范规定HPB300钢筋末端应作180°弯钩。"),
             ("p", "如需以HRB400钢筋代换HPB300钢筋，应办理设计变更。")],
            [*self.BASIS, ("p", "缓凝剂、膨胀剂的选择应经试验确定并符合规范要求。")],
            [("h", 1, "一、钢筋加工"), ("t", [["钢筋级别", "弯弧内径"], ["HRB400", "4d"]]), ("p", "箍筋采用HPB300钢筋。")],
        ):
            with self.subTest(text=blocks[-1][-1]):
                self.assertEqual([item["statement"] for item in scan(blocks).candidates if item["kind"] != KIND_GRADES], [])
        for blocks, signed in (
            ([*self.LISTED, ("h", 1, "二、钢筋加工"), ("p", "箍筋采用HPB300级钢筋。")], (KIND_MATERIAL, "HPB300", ("HPB300",))),
            ([*self.BASIS, ("p", "底板混凝土掺入膨胀剂。")], (KIND_MATERIAL, "膨胀剂", ("膨胀剂",))),
        ):
            with self.subTest(control=signed[1]):
                self.assertEqual([signature(item) for item in scan(blocks).candidates], [signed])


class GradeSystemTests(unittest.TestCase):
    """One object graded both in a current standard's system and in the one it replaced."""

    def test_one_object_graded_in_two_systems(self) -> None:
        for blocks, values, phrase in (
            (
                [*FACTORY, ("h", 1, "二、钢筋连接"), ("p", "直螺纹套筒接头的性能等级应为Ⅰ级。"),
                 ("h", 1, "三、质量验收"), ("p", "机械连接接头抽检应达到A级接头标准。")],
                ("接头等级", ("I级", "A级")),
                "Ⅰ、Ⅱ、Ⅲ级“I级”（二、钢筋连接，1 处），A、B、C级“A级”（三、质量验收，1 处）。"
                "JGJ 107-2010 起接头分Ⅰ、Ⅱ、Ⅲ级，此前的 2003 版分 A、B、C 级",
            ),
            (
                [*FACTORY, ("h", 1, "二、钢筋加工"), ("p", "梁纵筋采用Ⅲ级钢筋，弯折内直径为4d。"), ("p", "柱纵筋采用HRB400E钢筋。")],
                ("钢筋牌号", ("HRB400E", "III级钢筋")),
                "HRB400 写作牌号“HRB400E”（二、钢筋加工，1 处），旧称“III级钢筋”（二、钢筋加工，1 处）",
            ),
            (
                [*FACTORY, ("h", 1, "二、混凝土"), ("p", "垫层采用200号混凝土。"), ("p", "基础混凝土强度等级为C30。")],
                ("混凝土强度", ("混凝土强度等级", "C30", "200号混凝土")),
                "标号“200号混凝土”（二、混凝土，1 处）",
            ),
            (
                [*FACTORY, ("h", 1, "二、砌体"), ("p", "填充墙采用M7.5混合砂浆砌筑。"), ("p", "砌筑砂浆标号不低于50号。")],
                ("砂浆强度", ("M7.5混合砂浆", "砂浆标号不低于50号")),
                "砂浆的强度用了新旧两套写法",
            ),
            (
                [*FACTORY, ("h", 1, "二、材料"), ("p", "基础混凝土选用425号普通硅酸盐水泥。"), ("p", "水泥的强度等级不应低于42.5。")],
                ("水泥强度", ("水泥的强度等级不应低于42.5", "425号普通硅酸盐水泥")),
                "现行 GB 175 水泥按强度等级",
            ),
            (
                [*FACTORY, ("h", 1, "二、地下室"), ("p", "地下室外墙混凝土为C35P8。"), ("p", "底板混凝土抗渗标号S8。")],
                ("抗渗等级", ("P8", "抗渗标号S8")),
                "混凝土的抗渗等级用了新旧两套写法",
            ),
            (
                [*FACTORY, ("h", 1, "二、预埋件"), ("p", "预埋件锚板采用Q235B钢板。"), ("p", "吊环采用A3钢制作。")],
                ("钢材牌号", ("Q235B", "A3钢")),
                "Q235 写作牌号“Q235B”",
            ),
        ):
            with self.subTest(word=values[0]):
                (candidate,) = scan(blocks).candidates
                self.assertEqual(signature(candidate), (KIND_GRADES, *values))
                self.assertIn(phrase, candidate["statement"])
                self.assertTrue(candidate["statement"].endswith("可能是新旧标准混用；候选不判断哪种对。"))
                self.assertNotIn("needs_review", candidate)
                for value in candidate["values"]:
                    self.assertTrue(value["places"])

    def test_an_uncertain_object_or_writings_side_by_side_need_review(self) -> None:
        for blocks, values, phrase in (
            (
                [*FACTORY, ("h", 1, "二、钢筋连接"), ("p", "钢筋接头等级为Ⅱ级。"), ("p", "直螺纹套筒接头应达到B级接头要求。")],
                ("接头等级", ("II级", "B级")),
                "“II级”所在处没写明是机械连接，是否同一对象要读原文。",
            ),
            (
                [*FACTORY, ("h", 1, "二、钢筋连接"), ("p", "直螺纹接头应满足I级接头性能要求，A级接头不得用于其他部位，焊工持一级证上岗。")],
                ("接头等级", ("I级", "A级")),
                "“A级”所在处没写明是机械连接",
            ),
            (
                [*FACTORY, ("h", 1, "二、钢筋加工"), ("p", "钢筋采用HRB400(原Ⅲ级钢)。"), ("p", "柱纵筋采用Ⅲ级钢筋。"),
                 ("p", "梁纵筋采用HRB400钢筋。")],
                ("钢筋牌号", ("HRB400", "III级钢筋")),
                "方案在二、钢筋加工把两种写法并列写过（“HRB400(原III级钢)”），是否有意沿用旧称要读原文。",
            ),
        ):
            with self.subTest(text=blocks[-1][-1]):
                (candidate,) = scan(blocks).candidates
                self.assertEqual(signature(candidate), (KIND_GRADES, *values))
                self.assertIn(phrase, candidate["statement"])
                self.assertTrue(candidate["needs_review"])
                self.assertTrue(candidate["statement"].endswith("需复核。"))

    def test_old_names_that_do_not_grade_or_grade_another_object(self) -> None:
        for blocks in (
            [*FACTORY, ("h", 1, "二、钢筋连接"), ("p", "《钢筋机械连接通用技术规程》JGJ 107-2003已废止，本工程直螺纹接头等级为Ⅰ级。"),
             ("p", "原《混凝土强度检验评定标准》GBJ107-87中的标号已改为强度等级，基础混凝土强度等级为C30。")],
            [*FACTORY, ("h", 1, "二、编制依据"), ("p", "钢筋机械连接通用技术规程 JGJ 107-2003（A级接头）"),
             ("h", 1, "三、钢筋连接"), ("p", "直螺纹接头等级为Ⅰ级。")],
            [*FACTORY, ("h", 1, "二、钢筋连接"), ("p", "直螺纹接头等级为Ⅰ级。"), ("h", 1, "三、防火"), ("p", "保温材料燃烧性能为A级，防火门为甲级。")],
            [*FACTORY, ("h", 1, "二、钢筋加工"), ("p", "箍筋采用Ⅰ级钢筋。"), ("p", "主筋采用HRB400钢筋。")],
            [*FACTORY, ("h", 1, "二、钢筋连接"), ("p", "直螺纹套筒接头等级为Ⅰ级。"), ("p", "电渣压力焊A级接头按批检验。")],
            [*FACTORY, ("h", 1, "二、钢筋加工"), ("p", "钢筋采用HRB400(原Ⅲ级钢)，梁纵筋采用HRB400。"),
             ("p", "混凝土强度等级(原标号)见下表，基础混凝土强度等级为C30。")],
            [*FACTORY, ("h", 1, "二、钢筋连接"), ("p", "规范规定A级接头抗拉强度不小于钢筋抗拉强度标准值。"), ("p", "直螺纹接头等级为Ⅰ级。")],
            [*FACTORY, ("h", 1, "二、钢筋加工"), ("p", "一级钢筋工持证上岗，抗震等级一级钢筋锚固长度取laE。"), ("p", "箍筋采用HPB300钢筋。")],
            [*FACTORY, ("h", 1, "二、结构概况"), ("p", "本工程为二级钢筋混凝土框架结构。"), ("p", "柱纵筋采用HRB335钢筋。")],
            [*FACTORY, ("h", 1, "二、安全"), ("p", "执行国务院令第393号，基础混凝土强度等级为C30。"), ("p", "预埋M10螺栓，砌筑砂浆标号见设计。")],
        ):
            with self.subTest(text=blocks[-2][-1]):
                self.assertEqual(statements(blocks), [])

    def test_the_tool_counts_them_as_their_own_kind(self) -> None:
        blocks = [*FACTORY, ("h", 1, "二、钢筋加工"), ("p", "梁纵筋采用Ⅲ级钢筋。"), ("p", "柱纵筋采用HRB400E钢筋。")]
        output = make_plan_consistency_executor(MemoryPlanInbox([inbox_document(build_docx(blocks))]))(
            {"inbox_entry_id": ENTRY_ID, "topic": "牌号"}, None,
        )
        self.assertIn("（新旧写法 1）", output["summary"])
        self.assertEqual([item["kind"] for item in output["data"]["candidates"]], [KIND_GRADES])


class CandidateVolumeTests(unittest.TestCase):
    FILLER = "，浇筑前应对模板、钢筋、预埋件进行检查，清除模板内杂物并浇水湿润，确保混凝土浇筑质量符合设计及规范要求"

    def run_tool(self, blocks: list[tuple]) -> dict:
        document = inbox_document(build_docx(blocks))
        return make_plan_consistency_executor(MemoryPlanInbox([document]))({"inbox_entry_id": ENTRY_ID}, None)

    def test_a_parameter_with_many_values_lists_a_few_and_counts_the_rest(self) -> None:
        heading = "一、冬期施工及混凝土浇筑养护测温保温覆盖与拆模的各项要求和相关的质量控制措施"
        blocks = [("h", 1, heading)]
        blocks += [("p", f"第{index}段混凝土入模温度不低于{index}°C{self.FILLER}。") for index in range(1, 121)]
        blocks += [("p", f"混凝土入模温度不低于1°C{self.FILLER}。") for _ in range(5)]
        output = self.run_tool(blocks)
        self.assertEqual(output["status"], "ok")
        self.assertLessEqual(host_rendered_bytes(output), tools.RESPONSE_BUDGET)
        (candidate,) = output["data"]["candidates"]
        hidden = 120 - VALUES_PER_CANDIDATE
        self.assertEqual(len(candidate["values"]), VALUES_PER_CANDIDATE)
        self.assertEqual(candidate["values_not_listed"], hidden)
        self.assertIn(f"；另有 {hidden} 个取值未列出。", candidate["statement"])
        first = candidate["values"][0]
        self.assertEqual(first["value"], "不低于1°C")
        self.assertEqual(len(first["places"]), PLACES_PER_VALUE)
        self.assertEqual(first["more_places"], f"另有 {6 - PLACES_PER_VALUE} 处未列出")
        self.assertIn("有 1 条候选的取值、位置或表格分项较多，只列出一部分", " ".join(output["warnings"]))

    def test_a_long_table_lists_the_first_rows_and_counts_the_rest(self) -> None:
        rows = [["名称", "规格型号说明", "一层", "二层"]]
        rows += [[f"构件{index}号钢筋混凝土预制构件" * 3, f"规格KZ-{index}-600×600-C30" * 3, "10", "11"]
                 for index in range(1, 301)]
        rows.append(["合计", "", "1", "2"])
        output = self.run_tool([("h", 1, "一、工程量"), ("t", rows)])
        self.assertEqual(output["status"], "ok")
        self.assertLessEqual(host_rendered_bytes(output), tools.RESPONSE_BUDGET)
        hidden = 300 - ROWS_PER_CANDIDATE
        for candidate in output["data"]["candidates"]:
            self.assertEqual(len(candidate["rows"]), ROWS_PER_CANDIDATE)
            self.assertEqual(candidate["rows_not_listed"], hidden)
            self.assertIn(f"分项只列出前 {ROWS_PER_CANDIDATE} 行，另有 {hidden} 行未列出。", candidate["statement"])
            self.assertLessEqual(max(len(row) for row in candidate["rows"]), ROW_TEXT_MAX)
        self.assertEqual(len(output["data"]["candidates"]), 2)

    def test_unit_and_material_candidates_list_a_few_places_and_count_the_rest(self) -> None:
        blocks = [*FACTORY, ("p", "钢筋采用HRB400。"), ("h", 1, "二、钢筋工程")]
        blocks += [
            ("p", f"第{index}段箍筋采用HPB300级钢筋，直螺纹接头拧紧扭矩为{index}0N/m{self.FILLER}。")
            for index in range(1, 61)
        ]
        output = self.run_tool(blocks)
        self.assertEqual(output["status"], "ok")
        self.assertLessEqual(host_rendered_bytes(output), tools.RESPONSE_BUDGET)
        self.assertIn("（数值存疑 1、材料表不符 1）", output["summary"])
        for candidate in output["data"]["candidates"]:
            (value,) = candidate["values"]
            self.assertEqual(len(value["places"]), PLACES_PER_VALUE)
            self.assertEqual(value["more_places"], f"另有 {60 - PLACES_PER_VALUE} 处未列出")
        self.assertIn("有 2 条候选的取值、位置或表格分项较多，只列出一部分", " ".join(output["warnings"]))

    def test_short_lists_carry_no_abridgement(self) -> None:
        output = self.run_tool(PLAN)
        for candidate in output["data"]["candidates"]:
            self.assertFalse({"values_not_listed", "rows_not_listed", "more_places"} & set(candidate))
            for value in candidate.get("values") or ():
                self.assertNotIn("more_places", value)
        self.assertNotIn("只列出一部分", " ".join(output["warnings"]))


class RegistrationTests(unittest.TestCase):
    def test_registered_as_a_read_only_plan_tool(self) -> None:
        from cdm_ir.capabilities.catalog import CONSTITUTION_CAPABILITY_IDS, _catalog_specs
        from cdm_ir.capabilities.concurrency import suggested_concurrency
        from cdm_ir.vnext.desktop_bridge.sessions import capability_disposition, load_l2_hint
        from cdm_ir.vnext.ports import build_capability_registry

        rows = {spec.capability_id: (spec, disposition, enabled) for spec, disposition, enabled in _catalog_specs()}
        spec, disposition, enabled = rows[CONSISTENCY_ID]
        self.assertEqual((disposition, enabled), ("llm", True))
        self.assertTrue(spec.read_only and spec.deterministic and spec.idempotent)
        self.assertEqual(suggested_concurrency(spec), "parallel")
        self.assertEqual(spec.result_size_policy.max_items, tools.CANDIDATE_LIMIT)
        registry = build_capability_registry(None, plan_inbox=MemoryPlanInbox([]))
        self.assertTrue(registry.is_enabled(CONSISTENCY_ID))
        self.assertEqual(capability_disposition(registry, CONSISTENCY_ID), "llm")
        self.assertIn(CONSISTENCY_ID, CONSTITUTION_CAPABILITY_IDS)
        constitution = json.loads(
            (REPO_ROOT / "cdm_ir" / "skills" / "specs" / "constitution.grounded.json").read_text(encoding="utf-8")
        )["allowed_capabilities"]
        self.assertIn(CONSISTENCY_ID, constitution)
        dsh = (REPO_ROOT / "desktop" / "dsh" / "plugins" / "cad-tools" / "src" / "catalog.ts").read_text(
            encoding="utf-8"
        )
        self.assertIn(f"'{CONSISTENCY_ID}',", dsh)
        hint = load_l2_hint(CONSISTENCY_ID)
        when_to_use, do_not = hint.split("# do_not", 1)
        self.assertIn("# when_to_use", when_to_use)
        self.assertIn(f"最多 {tools.CANDIDATE_LIMIT} 条", when_to_use)
        for phrase in ("候选不是结论", "plan.read", "不代表方案内部一致", "review.findings.record"):
            self.assertIn(phrase, do_not)


class RealConcretePlanGoldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source = gold_plan(CONCRETE_SHA256)
        if cls.source is None:
            raise unittest.SkipTest("real concrete plan is not in the runtime inboxes or next to the repository")

    def test_review_comments_22_and_25_to_30_and_nothing_else(self) -> None:
        result = scan_plan_consistency(parse_docx_bytes(self.source.read_bytes(), entry_id="inbox:reference:793e43a0987e9adf"))
        self.assertEqual({signature(item) for item in result.candidates}, {
            (KIND_VALUES, "出罐温度", "混凝土", "冬期", ("不低于10°C", "控制在+15°C以上")),
            (KIND_VALUES, "入模温度", "混凝土", "冬期", ("不低于5°C", "不应低于10°C")),
            (KIND_VALUES, "搅拌时间", "混凝土", "冬期", ("不得少于135s", "不少于180s")),
            (KIND_TOTAL, "8-14人", "21人"),
            (KIND_PLACEHOLDER, "某工程"),
            (KIND_OVERVIEW, "沈阳"),
            (KIND_OVERVIEW, "高层"),
            (KIND_OVERVIEW, "每户"),
            (KIND_OVERVIEW, "校内"),
            (KIND_MAGNITUDE, "250cm"),
            (KIND_GRADES, "混凝土强度", ("砼强度等级", "混凝土强度等级", "混凝土的强度等级", "砼标号", "混凝土标号")),
        })
        self.assertEqual(len(result.candidates), 11)
        grades = result.candidates[-1]
        self.assertTrue(grades["needs_review"])
        self.assertIn("把两种写法并列写过（“混凝土强度等级或标号”）", grades["statement"])
        self.assertEqual(result.coverage["overview"]["use"], "车间")
        self.assertEqual(result.coverage["overview"]["storeys"], "地上 3层 局部6层")


class RealRebarPlanGoldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source = gold_plan(REBAR_SHA256)
        if cls.source is None:
            raise unittest.SkipTest("real rebar plan is not in the runtime inboxes or next to the repository")

    def test_lap_length_placeholder_foreign_city_bend_torque_unit_and_plain_bars(self) -> None:
        result = scan_plan_consistency(parse_docx_bytes(self.source.read_bytes(), entry_id="inbox:reference:rebarannotated01"))
        self.assertEqual({signature(item) for item in result.candidates}, {
            (KIND_VALUES, "搭接长度", "受压钢筋", "", ("不小于300mm", "在任何情况下不得小于200mm")),
            (KIND_VALUES, "弯折角度", "钢筋", "", ("小于30", "不大于3度")),
            (KIND_PLACEHOLDER, "某工程"),
            (KIND_OVERVIEW, "洛阳"),
            (KIND_MAGNITUDE, "力矩", ("拧紧扭矩(N·m)", "拧紧力矩值(N/m)")),
            (KIND_MATERIAL, "HPB300", ("I级钢筋", "HPB300")),
            (KIND_GRADES, "钢筋牌号", ("HRB400", "III级钢筋", "三级钢", "HPB300", "I级钢筋")),
            (KIND_GRADES, "接头等级", ("1级", "A级")),
        })
        self.assertEqual(len(result.candidates), 8)
        self.assertFalse([item for item in result.candidates if item.get("needs_review") and item["kind"] == KIND_GRADES])
        bend = next(item for item in result.candidates if item.get("parameter") == "弯折角度")
        self.assertTrue(bend["needs_review"])
        self.assertIn("“小于30”没写单位，按“°”读", bend["statement"])


if __name__ == "__main__":
    unittest.main()
