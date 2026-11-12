"""review.findings.record 的图纸否定断言核对：“图纸没有某物”先用图纸文字查，查到就不落库。

图纸事实、方案和问题措辞都是为本测试编写的；索引用真实的 GroundIndex 在临时目录里建。

运行::
    python -m unittest tests.test_review_absence_check -v
"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from docx import Document

from cdm_ir.capabilities.review_findings_tools import RECOVERY_HINT, make_findings_record_executor
from cdm_ir.ground.index import GroundIndex, build_ground_index
from cdm_ir.kernel import RecordScope
from cdm_ir.kernel.contracts import canonical_hash
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox
from cdm_ir.review.drawing_absence import (
    ABSENCE_CONTRADICTED,
    ABSENCE_HINT,
    EXCERPT_CHARS,
    HITS_SHOWN,
    absence_claims,
    drawing_text_fact,
    search_terms,
)
from cdm_ir.review.evidence_boxes import drawing_catalog
from cdm_ir.review.findings_store import ReviewFindingsStore

PROJECT_REF = "project:absence-demo"
ENTRY_ID = "inbox:reference:00000000000000a1"
NOTES, FOUNDATION, WALLS = "A1001", "A1004", "A1005"
SHEETS = {
    NOTES: ("1/9", "结构设计总说明"),
    FOUNDATION: ("4/9", "基础平面布置图"),
    WALLS: ("5/9", "地下室外墙配筋图"),
}
LONG_NOTE = "十二、砌体工程：填充墙长度超过层高两倍时在墙中部加设构造柱，构造柱截面同墙厚，纵筋四根直径十二"


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def build_outputs(root: Path) -> Path:
    outputs = root / "outputs" / "absence-demo"
    write_jsonl(outputs / "documents" / "sheet_contexts.jsonl", [
        {"drawing_number": drawing, "title_block_drawing_number": number, "original_title": title}
        for drawing, (number, title) in SHEETS.items()
    ])
    view = outputs / "presenter-view"
    (view / "sheets").mkdir(parents=True)
    (view / "manifest.json").write_text(json.dumps({
        "sheets": [{"drawing_number": drawing} for drawing in SHEETS],
    }), encoding="utf-8")
    for drawing in SHEETS:
        sheet = view / "sheets" / drawing
        sheet.mkdir()
        (sheet / "index.json").write_text(json.dumps({"frame_bbox": [0, 0, 1000, 700]}), encoding="utf-8")
        write_jsonl(sheet / "entities.jsonl", [{"handle": "D0001", "bbox": [100, 100, 160, 110]}])
    return outputs


def fact(
    key: str,
    drawing: str | None,
    text: str,
    *,
    handle: str = "D0001",
    producer: str = "extract.structure_specialist_ground",
    role: str = "drawing",
    origin: str = "deterministic",
    status: str = "active",
) -> dict:
    scope = {"project_ref": PROJECT_REF, **({"drawing_ref": drawing} if drawing else {})}
    body = {
        "schema_version": "1.0.0",
        "record_type": "GroundFact",
        "origin": origin,
        "status": "observed",
        "scope": scope,
        "record_id": f"ground.test:{key}@1",
        "stable_key": f"ground.test:{key}",
        "revision": 1,
        "fact_kind": "structure_extraction_candidate",
        "producer": producer,
        "value": {
            "publication_status": status,
            "candidate": {
                "source_role": role,
                "raw_text": text,
                "source": {"drawing_number": drawing, "handle": handle},
            },
            "text": text,
        },
    }
    body["content_hash"] = canonical_hash(body)
    return body


def ground_facts() -> list[dict]:
    return [
        fact("notes-1", NOTES, "砌体填充墙内构造柱混凝土强度等级C25", handle="D1001"),
        fact("notes-2", NOTES, LONG_NOTE, handle="D1002"),
        fact("notes-3", NOTES, "女儿墙每隔四米设构造柱一道", handle="D1003"),
        fact("notes-4", NOTES, "楼梯间四角设构造柱", handle="D1004"),
        fact("walls-1", WALLS, "地下室外墙竖向分布筋直径十二间距一百五十", handle="D5001"),
        fact("plan-1", None, "止水钢板设在底板以上三百毫米处", producer="plan.intake", role="scheme"),
        fact("model-1", WALLS, "止水钢板（模型推断）", origin="llm"),
        fact("old-1", WALLS, "沉降观测点按建筑四角布置", status="withdrawn"),
        fact("other-1", WALLS, "沉降观测点详见总图", producer="assist.proposal"),
    ]


def build_plan_docx() -> bytes:
    document = Document()
    document.add_heading("砌体与地下室施工方案", 0)
    document.add_heading("2 主要做法", 1)
    document.add_paragraph("砌体填充墙中的构造柱与圈梁同步浇筑，混凝土强度等级C20。")
    document.add_paragraph("地下室外墙采用单侧支模，止水钢板设在底板以上三百毫米处。")
    document.add_paragraph("施工期间按规范设置沉降观测点并定期观测。")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def inbox_document(data: bytes) -> InboxDocument:
    return InboxDocument(
        entry_id=ENTRY_ID,
        stored_name="file.docx",
        title="砌体与地下室施工方案",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        sha256=hashlib.sha256(data).hexdigest(),
        bytes=len(data),
        original_name="砌体与地下室施工方案.docx",
        suffix=".docx",
        data=data,
        received_at="2026-11-10T00:00:00+00:00",
    )


def tool_context() -> SimpleNamespace:
    return SimpleNamespace(scope=RecordScope(project_ref=PROJECT_REF), index=None, session_ref="desktop:s1", action=None)


def finding(reason: str, **overrides) -> dict:
    item = {
        "title": "构造柱浇筑安排需核对",
        "severity": "medium",
        "category": "plan_internal",
        "reason": reason,
        "plan_anchor": {"quote": "构造柱与圈梁同步浇筑"},
    }
    item.update(overrides)
    return item


class AbsenceCheckFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-absence-")
        root = Path(self._tmp.name)
        self.outputs = build_outputs(root)
        self.catalog = drawing_catalog(self.outputs)
        ground = root / "ground" / "facts.jsonl"
        write_jsonl(ground, ground_facts())
        build_ground_index(ground, root / "ground" / "index.sqlite")
        self.index = GroundIndex(root / "ground" / "index.sqlite")
        self.store = ReviewFindingsStore(root / "review" / "findings.jsonl", project_ref=PROJECT_REF)
        self.inbox = MemoryPlanInbox([inbox_document(build_plan_docx())])
        self.record = self.executor(self.index)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def executor(self, index):
        return make_findings_record_executor(
            findings_store=self.store, plan_inbox=self.inbox, compiler_outputs_dir=self.outputs, bound_index=index,
        )

    def call(self, *findings: dict, record=None) -> dict:
        return (record or self.record)({"inbox_entry_id": ENTRY_ID, "findings": list(findings)}, tool_context())

    def assert_recorded(self, *findings: dict) -> None:
        result = self.call(*findings)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["data"]["rejected"], [])
        self.assertEqual(len(result["data"]["recorded"]), len(findings))


class AbsenceClaimTests(AbsenceCheckFixture):
    def test_subjects_verbs_and_object_phrases(self) -> None:
        cases = {
            "全套图纸未见任何构造柱。": ("构造柱", ()),
            "经查图中并未出现止水钢板与钢板网": ("止水钢板", ()),
            "图纸上没有标注沉降观测点等监测内容": ("沉降观测点", ()),
            "5/9 未注明地下室外墙的拉结筋": ("地下室外墙", (WALLS,)),
            "04/09《基础平面布置图》、5/9 均无构造柱": ("构造柱", (FOUNDATION, WALLS)),
            "各图均未见过梁": ("过梁", ()),
            "图纸没有“抗渗等级”": ("抗渗等级", ()),
            "图纸未注明钢筋牌号HPB300": ("钢筋牌号HPB300", ()),
        }
        for text, (thing, drawings) in cases.items():
            with self.subTest(text):
                [claim] = absence_claims(text, self.catalog)
                self.assertEqual((claim.object, claim.drawings), (thing, drawings))
                self.assertIn(claim.text, text)

    def test_wording_that_is_not_a_checkable_drawing_claim(self) -> None:
        for text in (
            "方案未写构造柱做法", "方案没有构造柱", "方案全文无止水钢板",
            "图纸没有相关要求", "图纸无对应依据", "图纸未见HRB600", "图纸没有该牌号", "图中无法确定",
            "凡图中未注明者均按图集", "总说明写明图中未注明钢筋为一级", "注明“图中未注明的过梁按图集”",
            "方案与图纸没有冲突", "建筑图纸没有防火分区", "图纸在地下一层以下没有楼面标高", "88/99 未见构造柱",
            "牌号按总说明采用（图中未注明钢筋）", "图纸没有混凝土", "各图未注明标高",
        ):
            with self.subTest(text):
                self.assertEqual(absence_claims(text, self.catalog), [])

    def test_layout_wording_is_trimmed_but_detail_drawings_are_not(self) -> None:
        self.assertEqual(search_terms("构造柱平面布置"), ["构造柱平面布置", "构造柱平面", "构造柱"])
        self.assertEqual(search_terms("圈梁布置内容"), ["圈梁布置内容", "圈梁布置", "圈梁"])
        self.assertEqual(search_terms("圈梁大样"), ["圈梁大样"])
        self.assertEqual(search_terms("构造柱配筋图"), ["构造柱配筋图"])
        self.assertEqual(search_terms("构造图"), ["构造图"])

    def test_only_drawing_text_of_approved_extractors_counts(self) -> None:
        verdicts = {row["stable_key"].split(":")[1]: drawing_text_fact(row) for row in ground_facts()}
        self.assertEqual(verdicts, {
            "notes-1": True, "notes-2": True, "notes-3": True, "notes-4": True, "walls-1": True,
            "plan-1": False, "model-1": False, "old-1": False, "other-1": False,
        })


class AbsenceRecordTests(AbsenceCheckFixture):
    def test_drawing_claim_contradicted_by_drawing_text_is_rejected(self) -> None:
        result = self.call(finding("全套图纸未见构造柱平面布置或圈梁内容，方案却按构造柱安排浇筑。"))
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error"]["recovery_hint"], ABSENCE_HINT)
        [row] = result["data"]["rejected"]
        self.assertEqual(row["reason"], ABSENCE_CONTRADICTED)
        self.assertEqual(row["claim"], "全套图纸未见构造柱平面布置或圈梁内容")
        self.assertEqual(row["object"], "构造柱")
        self.assertEqual(len(row["hits"]), HITS_SHOWN)
        self.assertEqual({hit["drawing_number"] for hit in row["hits"]}, {"01/09"})
        self.assertEqual(len({hit["handle"] for hit in row["hits"]}), HITS_SHOWN)
        for hit in row["hits"]:
            self.assertIn("构造柱", hit["text"])
            self.assertLessEqual(len(hit["text"]), EXCERPT_CHARS)
        self.assertIn("01/09 上有“构造柱”", row["detail"])
        self.assertIn("写明构件和图号再记", row["detail"])
        self.assertEqual(self.store.latest(), {})

    def test_object_absent_from_drawing_text_is_recorded(self) -> None:
        self.assert_recorded(
            finding("图纸未见止水钢板，方案位置无图纸依据。"),
            finding("图纸中没有沉降观测点，按规范另定。", title="沉降观测点无图纸要求"),
            finding("各图均未见后浇带。", title="后浇带安排需核对"),
            finding("图纸未见构造柱详图，节点做法无依据。", title="构造柱节点无详图"),
        )

    def test_plan_side_absence_is_not_checked(self) -> None:
        self.assert_recorded(
            finding("方案未写构造柱的设置位置，方案没有构造柱配筋。", title="构造柱位置方案未写"),
        )

    def test_named_drawing_is_searched_alone(self) -> None:
        self.assert_recorded(finding("4/9 未注明构造柱，基础图不涉及砌体。"))
        result = self.call(finding("5/9 上没有地下室外墙，墙体做法无依据。", title="外墙做法依据"))
        [row] = result["data"]["rejected"]
        self.assertEqual(row["reason"], ABSENCE_CONTRADICTED)
        self.assertEqual([(hit["drawing_number"], hit["handle"]) for hit in row["hits"]], [("05/09", "D5001")])

    def test_claim_without_specific_object_is_not_checked(self) -> None:
        self.assert_recorded(
            finding("图纸没有相关要求，图中无对应规定。"),
            finding("图纸未见HRB600，凡图中未注明者均按图集。", title="钢筋牌号需核对"),
        )

    def test_other_findings_in_the_call_are_recorded(self) -> None:
        result = self.call(
            finding("方案构造柱混凝土C20，低于总说明C25。", category="drawing_conflict",
                    evidence=[{"drawing_id": "1/9", "handles": ["D0001"]}]),
            finding("图纸集无构造柱，该段属套用其他工程。", title="构造柱属模板残留"),
            finding("图纸未见止水钢板。", title="止水钢板位置无图纸依据",
                    plan_anchor={"quote": "止水钢板设在底板以上三百毫米处"}),
        )
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual([row["index"] for row in result["data"]["rejected"]], [1])
        self.assertEqual(result["data"]["rejected"][0]["reason"], ABSENCE_CONTRADICTED)
        self.assertEqual(len(result["data"]["recorded"]), 2)
        self.assertIn("#1 absence_contradicted", " ".join(result["warnings"]))
        self.assertEqual(len(self.store.latest()), 2)

    def test_mixed_rejections_keep_the_quote_hint(self) -> None:
        result = self.call(
            finding("图纸集无构造柱。"),
            finding("图纸未见止水钢板。", plan_anchor={"quote": "方案里没有这句"}),
        )
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error"]["recovery_hint"], RECOVERY_HINT + ABSENCE_HINT)

    def test_index_that_cannot_search_lets_the_finding_through(self) -> None:
        unsearchable = SimpleNamespace(get_many=lambda refs: [None for _ in refs])
        result = self.call(finding("图纸集无构造柱。"), record=self.executor(unsearchable))
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(len(result["data"]["recorded"]), 1)


if __name__ == "__main__":
    unittest.main()
