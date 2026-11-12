"""审查问题标注后端测试（unittest，全部用临时目录，不碰真实 .runtime / outputs）。

覆盖：问题库、review.findings.record 校验、review.findings.list、ui.reveal_findings
展示指令、ui.catalog.documents、plan.locate、HTTP 新路由、UI state 1.3.0、
注册表/宪章/清单形状，以及顺带修复的 plan.read / 空页 / 入库状态 / DSH 工具名。

运行::
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import hashlib
import io
import json
import queue
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from docx import Document

from cdm_ir.capabilities.plan_documents_tools import (
    make_catalog_documents_executor,
    make_plan_locate_executor,
)
from cdm_ir.capabilities.review_findings_tools import (
    make_findings_list_executor,
    make_findings_record_executor,
)
from cdm_ir.capabilities.ui_reveal_findings import make_reveal_findings_executor
from cdm_ir.kernel import RecordScope
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox, parse_inbox_document_cached
from cdm_ir.review.evidence_boxes import drawing_catalog, resolve_drawing_id, resolve_handle_boxes
from cdm_ir.review.findings_store import RECORD_FIELDS, ReviewFindingsStore, finding_id_for
from cdm_ir.vnext.desktop_bridge.display import DisplayHub, UiStateRegistry, validate_ui_state
from cdm_ir.vnext.desktop_bridge.errors import BridgeError

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ID = "demo"
PROJECT_REF = "project:demo"
ENTRY_ID = "inbox:reference:0123456789abcdef"
SESSION_REF = "desktop:s1"
NEW_TOOL_IDS = (
    "review.findings.record",
    "review.findings.list",
    "ui.reveal_findings",
    "ui.catalog.documents",
    "plan.locate",
)
TITLES = {"6D8D4": "水池处筏板基础底板配筋图", "84944": "结构设计总说明"}
FACT_SLAB = "ground.structure-extraction-candidate:" + "1" * 32 + "@1"
FACT_SLAB_MARK = "ground.structure-fact-candidate:" + "2" * 32 + "@1"
FACT_P6 = "ground.structure-extraction-candidate:" + "3" * 32 + "@1"
FACT_COLUMN = "ground.structure-extraction-candidate:" + "4" * 32 + "@1"
FACT_WITHDRAWN = "ground.structure-extraction-candidate:" + "5" * 32 + "@1"
FACT_OUTSIDE = "ground.structure-extraction-candidate:" + "6" * 32 + "@1"
FIXTURE_DRAWINGS = ["84944", "6D8D4"]
FACT_PLAN_DOC = "ground.plan-doc:" + "7" * 32 + "@1"
SPEC_COMMAND_KEYS = {
    "action", "request_id", "session_ref", "turn_id", "call_id", "project_id",
    "drawing_id", "resolved_title", "region_id", "render_kind", "overlay_mode",
    "items", "focus_finding_id", "focus_bbox",
}
SPEC_ITEM_KEYS = {
    "finding_id", "label", "title", "severity", "category", "reason", "suggestion",
    "plan_quote", "plan_section", "plan_title", "boxes",
}
FORBIDDEN_INPUT_KEYS = {
    "path", "file", "filename", "directory", "code", "command", "cmd", "shell", "python",
}


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8",
    )


def build_outputs(root: Path) -> Path:
    """Compiler outputs with two sheets: presenter-view boxes plus title-block numbers."""

    outputs = root / "outputs" / PROJECT_ID
    (outputs / "sheet-packages").mkdir(parents=True)
    write_jsonl(outputs / "documents" / "sheet_contexts.jsonl", [
        {"drawing_number": "6D8D4", "title_block_drawing_number": "6/33", "original_title": TITLES["6D8D4"]},
        {"drawing_number": "84944", "title_block_drawing_number": "1/33", "original_title": TITLES["84944"]},
    ])
    view = outputs / "presenter-view"
    (view / "sheets").mkdir(parents=True)
    (view / "manifest.json").write_text(json.dumps({
        "sheets": [{"drawing_number": "6D8D4"}, {"drawing_number": "84944"}],
    }), encoding="utf-8")
    slab = view / "sheets" / "6D8D4"
    slab.mkdir()
    (slab / "index.json").write_text(json.dumps({"frame_bbox": [0, 0, 1000, 700]}), encoding="utf-8")
    write_jsonl(slab / "entities.jsonl", [
        {"handle": "6B8DC", "bbox": [100, 200, 180, 210]},
        {"handle": "6B8DC", "bbox": [175, 199, 190, 212]},
        {"handle": "A8257", "bbox": [120, 180, 260, 190]},
        {"handle": "7F00", "bbox": [5000, 5000, 5100, 5100]},
    ])
    notes = view / "sheets" / "84944"
    notes.mkdir()
    (notes / "index.json").write_text(json.dumps({"frame_bbox": [2000, 0, 3000, 700]}), encoding="utf-8")
    write_jsonl(notes / "entities.jsonl", [{"handle": "93FA3", "bbox": [2100, 100, 2200, 120]}])
    return outputs


def build_plan_docx(*, with_image: bool = False) -> bytes:
    document = Document()
    document.add_heading("混凝土工程施工方案", 0)
    document.add_heading("3 混凝土施工", 1)
    document.add_heading("3.1 混凝土质量要求", 2)
    document.add_paragraph("基础筏板属大体积混凝土，筏板混凝土强度等级C35，抗渗等级P6。")
    document.add_paragraph("框架柱混凝土强度等级C40，坍落度控制在180mm。")
    document.add_heading("3.2 养护", 2)
    document.add_paragraph("混凝土浇筑后12h内覆盖养护，养护时间不少于14天。")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "部位"
    table.cell(0, 1).text = "强度等级"
    table.cell(1, 0).text = "筏板"
    table.cell(1, 1).text = "C35"
    if with_image:
        from PIL import Image

        picture = io.BytesIO()
        Image.new("RGB", (4, 4), "white").save(picture, "PNG")
        picture.seek(0)
        document.add_picture(picture)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def inbox_document(data: bytes, *, entry_id: str = ENTRY_ID, name: str = "混凝土工程施工方案.docx") -> InboxDocument:
    return InboxDocument(
        entry_id=entry_id,
        stored_name="file.docx",
        title=Path(name).stem,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        sha256=hashlib.sha256(data).hexdigest(),
        bytes=len(data),
        original_name=name,
        suffix=".docx",
        data=data,
        received_at="2026-11-10T00:00:00+00:00",
    )


def candidate(
    record_id: str,
    drawing: str,
    handle: str | None,
    raw_text: str,
    prop: str,
    value,
    *,
    bbox=None,
    mark: str | None = None,
    kind: str = "structure_extraction_candidate",
    status: str = "active",
) -> dict:
    return {
        "record_id": record_id,
        "stable_key": record_id,
        "revision": 1,
        "record_type": "GroundFact",
        "origin": "deterministic",
        "producer": "extract.structure_specialist_ground",
        "fact_kind": kind,
        "scope": {"project_ref": PROJECT_REF, "drawing_ref": drawing},
        "value": {
            "candidate": {
                "property": prop,
                "value": value,
                "raw_text": raw_text,
                "subject": {"object_mark": mark, "object_class": "slab"},
                "source": {
                    "drawing_id": f"sheet:{drawing}",
                    "drawing_number": drawing,
                    "drawing_title": TITLES[drawing],
                    "handle": handle,
                    "bbox": bbox,
                },
            },
            "publication_status": status,
        },
    }


def ground_records(*, with_plan_doc: bool = True) -> list[dict]:
    rows = [
        candidate(FACT_SLAB, "6D8D4", "6B8DC", "1. 筏板混凝土等级C35,厚度为600mm,",
                  "material.concrete.grade", {"raw": "C35", "normalized": "C35"},
                  bbox=[100, 199, 190, 212]),
        candidate(FACT_SLAB_MARK, "6D8D4", "A8257", "BPB01 水池筏板基础的板底标高-3.100m",
                  "foundation_elevation", "-3.100", mark="BPB01", kind="structure_fact_candidate"),
        candidate(FACT_P6, "6D8D4", "6B8DE", "4. 基础,外墙等与土壤接触处混凝土抗渗等级P6",
                  "durability.impermeability_grade", "P6", bbox=[300, 400, 420, 410]),
        candidate(FACT_COLUMN, "84944", "93FA3", "框架柱混凝土强度等级C40",
                  "material.concrete.grade", "C40", bbox=[2100, 100, 2200, 120]),
        candidate(FACT_WITHDRAWN, "6D8D4", "6B8DC", "筏板混凝土等级C35(旧)",
                  "material.concrete.grade", "C35", status="withdrawn"),
        candidate(FACT_OUTSIDE, "6D8D4", None, "图框外的说明C35",
                  "material.concrete.grade", "C35", bbox=[8000, 8000, 8100, 8010]),
    ]
    if with_plan_doc:
        rows.append({
            "record_id": FACT_PLAN_DOC,
            "stable_key": FACT_PLAN_DOC,
            "revision": 1,
            "fact_kind": "plan_doc",
            "scope": {"project_ref": PROJECT_REF},
            "value": {
                "inbox_entry_id": ENTRY_ID,
                "title": "混凝土工程施工方案",
                "section_count": 3,
                "paragraph_count": 6,
            },
        })
    return rows


class FakeGroundIndex:
    def __init__(self, records: list[dict]) -> None:
        self.records = {row["record_id"]: row for row in records}

    def get(self, record_id: str):
        row = self.records.get(record_id)
        return json.loads(json.dumps(row)) if row is not None else None

    def get_many(self, record_ids):
        return [self.get(item) for item in record_ids]

    def query(self, *, fact_kinds=(), project_ref=None, limit=100, **_ignored):
        rows = [
            self.get(key) for key, row in self.records.items()
            if row["fact_kind"] in fact_kinds
            and (project_ref is None or row["scope"].get("project_ref") == project_ref)
        ]
        return rows[:limit]


def tool_context(index=None) -> SimpleNamespace:
    return SimpleNamespace(
        scope=RecordScope(project_ref=PROJECT_REF),
        index=index,
        session_ref=SESSION_REF,
        action=None,
    )


def slab_finding(**overrides) -> dict:
    finding = {
        "title": "方案未写明 BPB01 筏板厚度 600mm",
        "label": "筏板厚度",
        "severity": "high",
        "category": "missing_in_plan",
        "reason": "图纸 06/33 说明第 1 条写明筏板 C35、厚 600mm，方案只写大体积混凝土。",
        "suggestion": "补充 BPB01 编号、厚度和所在轴区。",
        "plan_anchor": {"section": "3.1", "quote": "基础筏板属大体积混凝土"},
        "evidence": [{"drawing_id": "06/33", "handles": ["6b8dc", "A8257", "FFFF"],
                      "note": "筏板混凝土等级C35，厚度为600mm"}],
    }
    finding.update(overrides)
    return finding


def column_finding(**overrides) -> dict:
    finding = {
        "title": "框架柱强度等级需与总说明核对",
        "severity": "low",
        "category": "needs_confirmation",
        "reason": "总说明 01/33 写框架柱 C40。",
        "plan_anchor": {"quote": "框架柱混凝土强度等级C40"},
        "evidence": [{"drawing_id": "84944", "handles": ["93FA3"]}],
    }
    finding.update(overrides)
    return finding


class ReviewFixture(unittest.TestCase):
    """Temp compiler outputs, one plan in a memory inbox, a fake Ground index and a store."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-review-")
        self.root = Path(self._tmp.name)
        self.outputs = build_outputs(self.root)
        self.plan_bytes = build_plan_docx(with_image=True)
        self.document = inbox_document(self.plan_bytes)
        self.inbox = MemoryPlanInbox([self.document])
        self.index = FakeGroundIndex(ground_records())
        self.store = ReviewFindingsStore(
            self.root / "project" / "review" / "findings.jsonl", project_ref=PROJECT_REF,
        )
        self.record = make_findings_record_executor(
            findings_store=self.store,
            plan_inbox=self.inbox,
            compiler_outputs_dir=self.outputs,
            bound_index=self.index,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def record_ok(self, *findings: dict) -> dict:
        result = self.record({"inbox_entry_id": ENTRY_ID, "findings": list(findings)}, tool_context())
        self.assertEqual(result["status"], "ok", result)
        return result


class EvidenceBoxTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-boxes-")
        self.outputs = build_outputs(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_handles_union_per_handle_and_drop_outside_frame(self) -> None:
        resolution = resolve_handle_boxes(self.outputs, "6D8D4", ["6b8dc", "7F00", "FFFF"])
        self.assertTrue(resolution.sheet_found)
        self.assertEqual(resolution.frame_bbox, (0.0, 0.0, 1000.0, 700.0))
        self.assertEqual(list(resolution.boxes), ["6B8DC"])
        self.assertEqual(list(resolution.boxes["6B8DC"]), [100.0, 199.0, 190.0, 212.0])
        self.assertEqual(sorted(resolution.unresolved), ["7F00", "FFFF"])
        missing = resolve_handle_boxes(self.outputs, "ABCDE", ["6B8DC"])
        self.assertFalse(missing.sheet_found)
        self.assertEqual(list(missing.unresolved), ["6B8DC"])

    def test_formal_numbers_resolve_to_drawing_ids(self) -> None:
        catalog = drawing_catalog(self.outputs)
        self.assertEqual(catalog["6D8D4"].number, "06/33")
        self.assertEqual(catalog["6D8D4"].title, TITLES["6D8D4"])
        for token in ("6D8D4", "6d8d4", "06/33", "6/33"):
            self.assertEqual(resolve_drawing_id(catalog, token), "6D8D4", token)
        self.assertIsNone(resolve_drawing_id(catalog, "99/33"))

    def test_focus_bbox_minimum_size_and_frame_fit(self) -> None:
        from cdm_ir.review.evidence_boxes import focus_bbox

        frame = (0.0, 0.0, 1000.0, 700.0)
        self.assertEqual(focus_bbox([[0, 0, 10, 10]], frame), [0.0, 0.0, 28.0, 28.0])
        self.assertEqual(focus_bbox([[-500, -500, 2000, 2000]], frame), [0.0, 0.0, 1000.0, 700.0])
        self.assertIsNone(focus_bbox([], frame))


class FindingsStoreTests(unittest.TestCase):
    def test_revisions_withdraw_and_query(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ReviewFindingsStore(Path(tmp) / "review" / "findings.jsonl", project_ref=PROJECT_REF)
            evidence = [{"drawing_id": "6D8D4", "handles": ["6B8DC"], "boxes": [[1, 2, 3, 4]]}]
            finding_id = finding_id_for(PROJECT_REF, ENTRY_ID, "标题", evidence, "引用")
            base = {
                "finding_id": finding_id, "inbox_entry_id": ENTRY_ID, "severity": "medium",
                "category": "drawing_conflict", "title": "标题", "reason": "理由",
                "plan_anchor": {"quote": "引用"}, "evidence": evidence,
            }
            first = store.append([base])[0]
            second = store.append([{**base, "severity": "critical"}])[0]
            self.assertEqual((first["revision"], second["revision"]), (1, 2))
            self.assertEqual(list(first), list(RECORD_FIELDS))
            self.assertEqual(first["record_type"], "ReviewFinding")
            self.assertEqual(first["origin"], "llm")
            self.assertEqual(first["label"], "标题")
            latest = store.latest()
            self.assertEqual(list(latest), [finding_id])
            self.assertEqual(latest[finding_id]["severity"], "critical")
            self.assertEqual(len(store.query(drawing_id="6D8D4")), 1)
            self.assertEqual(store.query(drawing_id="84944"), [])
            self.assertEqual(store.query(severities=["low"]), [])
            withdrawn, unknown = store.withdraw([finding_id, "rf-000000000000"], session_ref=SESSION_REF)
            self.assertEqual((withdrawn, unknown), ([finding_id], ["rf-000000000000"]))
            self.assertEqual(store.query(), [])
            self.assertEqual(store.query(status="withdrawn")[0]["revision"], 3)
            self.assertEqual(len(store.revisions()), 3)

    def test_finding_id_ignores_handle_order(self) -> None:
        one = finding_id_for("p", "e", "t", [{"drawing_id": "D", "handles": ["B", "A"]}], "q")
        two = finding_id_for("p", "e", "t", [{"drawing_id": "D", "handles": ["A", "B"]}], "q")
        self.assertEqual(one, two)
        self.assertRegex(one, r"^rf-[0-9a-f]{12}$")

    def test_readers_never_create_the_review_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "project" / "review" / "findings.jsonl"
            store = ReviewFindingsStore(path)
            self.assertEqual(store.latest(), {})
            self.assertEqual(store.query(status="all"), [])
            self.assertFalse(path.parent.exists())


class FindingsRecordTests(ReviewFixture):
    def test_records_handles_formal_number_and_section_label(self) -> None:
        result = self.record_ok(slab_finding())
        recorded = result["data"]["recorded"][0]
        self.assertEqual(recorded["drawing_ids"], ["6D8D4"])
        self.assertEqual(recorded["drawing_numbers"], {"6D8D4": "06/33"})
        self.assertEqual(recorded["resolved_handles"], ["6B8DC", "A8257"])
        self.assertEqual(recorded["unresolved_handles"], ["FFFF"])
        self.assertEqual(result["data"]["open_count"], 1)
        self.assertTrue(result["warnings"])
        stored = self.store.get(recorded["finding_id"])
        self.assertEqual(stored["plan_anchor"]["section"], "3.1混凝土质量要求")
        parsed = parse_inbox_document_cached(self.document)
        expected = next(p.paragraph_id for p in parsed.paragraphs if p.text.startswith("基础筏板"))
        self.assertEqual(stored["plan_anchor"]["paragraph_id"], expected)
        self.assertEqual(stored["plan_title"], "混凝土工程施工方案")
        evidence = stored["evidence"][0]
        self.assertEqual(evidence["drawing_title"], TITLES["6D8D4"])
        self.assertEqual(evidence["handles"], ["6B8DC", "A8257"])
        self.assertEqual(evidence["boxes"], [[100.0, 199.0, 190.0, 212.0], [120.0, 180.0, 260.0, 190.0]])

    def test_image_ids_in_the_wording_become_the_place_of_the_picture(self) -> None:
        [anchor] = parse_inbox_document_cached(self.document).image_anchors
        result = self.record_ok(slab_finding(
            title=f"养护表格图片 {anchor.image_id} 与方案正文不一致",
            reason=f"{anchor.image_id}（图片转写·待核对）写养护 7 天，另见 img:0123456789ABCDEF。",
            suggestion=f"按图纸改正 {anchor.image_id} 里的养护时间。",
        ))
        recorded = result["data"]["recorded"][0]
        stored = self.store.get(recorded["finding_id"])
        self.assertEqual(stored["title"], "养护表格图片 3.2 节第 1 张图片 与方案正文不一致")
        self.assertEqual(stored["reason"], "3.2 节第 1 张图片（图片转写·待核对）写养护 7 天，另见 方案嵌入图片。")
        self.assertEqual(stored["suggestion"], "按图纸改正 3.2 节第 1 张图片 里的养护时间。")
        self.assertEqual(stored["label"], "筏板厚度")
        self.assertEqual(stored["plan_anchor"]["quote"], "基础筏板属大体积混凝土")
        self.assertNotIn("img:", recorded["title"])
        [note] = [item for item in result["warnings"] if "图片编号" in item]
        self.assertEqual(note, (
            "findings[0].title、findings[0].reason、findings[0].suggestion里的图片编号（img: 开头）"
            "已换成图片位置“3.2 节第 1 张图片”、“方案嵌入图片”后记录；"
            "标题、理由、建议和给用户的答复里直接写图片位置，不写 img: 编号。"
        ))
        again = self.record_ok(slab_finding(title="养护表格图片 3.2 节第 1 张图片 与方案正文不一致"))
        self.assertEqual(again["data"]["recorded"][0]["finding_id"], recorded["finding_id"])
        self.assertFalse([item for item in again["warnings"] if "图片编号" in item])

    def test_quote_matching_ignores_whitespace_and_quote_marks(self) -> None:
        self.record_ok(slab_finding(plan_anchor={"quote": "基础筏板 属 大体积混凝土，筏板"}))
        self.record_ok(slab_finding(title="另一问题", plan_anchor={"quote": "框架柱混凝土强度等级 C40"}))

    def test_rejections_and_plan_internal(self) -> None:
        result = self.record({
            "inbox_entry_id": ENTRY_ID,
            "findings": [
                slab_finding(plan_anchor={"quote": "方案里没有这句话"}),
                slab_finding(title="缺证据", category="drawing_conflict", evidence=[]),
                slab_finding(title="未知图纸", evidence=[{"drawing_id": "99/33", "handles": ["6B8DC"]}]),
                slab_finding(title="句柄全无效", evidence=[{"drawing_id": "6D8D4", "handles": ["FFFF"]}]),
                {
                    "title": "方案前后矛盾", "severity": "medium", "category": "plan_internal",
                    "reason": "3.1 与 3.2 不一致。", "plan_anchor": {"quote": "养护时间不少于14天"},
                },
            ],
        }, tool_context())
        self.assertEqual(result["status"], "ok")
        reasons = {row["index"]: row["reason"] for row in result["data"]["rejected"]}
        self.assertEqual(reasons, {
            0: "quote_not_found", 1: "evidence_unresolved",
            2: "evidence_unresolved", 3: "evidence_unresolved",
        })
        unknown = result["data"]["rejected"][2]
        self.assertEqual(unknown["dropped_evidence"][0]["reason"], "unknown_drawing")
        self.assertEqual(len(result["data"]["recorded"]), 1)
        self.assertEqual(result["data"]["recorded"][0]["drawing_ids"], [])
        self.assertNotIn("drawing_numbers", result["data"]["recorded"][0])

    def test_all_rejected_is_an_error_with_reasons(self) -> None:
        result = self.record({
            "inbox_entry_id": ENTRY_ID,
            "findings": [slab_finding(plan_anchor={"quote": "不存在"})],
        }, tool_context())
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error"]["code"], "invalid_args")
        self.assertEqual(result["data"]["rejected"][0]["reason"], "quote_not_found")
        self.assertEqual(self.store.latest(), {})

    def test_fact_refs_resolve_through_ground(self) -> None:
        result = self.record_ok(slab_finding(evidence=[
            {"drawing_id": "6D8D4", "fact_refs": [FACT_SLAB, FACT_P6, FACT_COLUMN, FACT_OUTSIDE]},
        ]))
        recorded = result["data"]["recorded"][0]
        self.assertEqual(sorted(recorded["unresolved_handles"]), sorted([FACT_COLUMN, FACT_OUTSIDE]))
        evidence = self.store.get(recorded["finding_id"])["evidence"][0]
        self.assertEqual(evidence["handles"], ["6B8DC"])
        self.assertEqual(evidence["fact_refs"], [FACT_SLAB, FACT_P6])
        self.assertIn([300.0, 400.0, 420.0, 410.0], evidence["boxes"])

    def test_same_finding_updates_revision_and_withdraw(self) -> None:
        first = self.record_ok(slab_finding())["data"]["recorded"][0]
        second = self.record_ok(slab_finding(reason="更新后的理由"))["data"]["recorded"][0]
        self.assertEqual(first["finding_id"], second["finding_id"])
        self.assertEqual(second["revision"], 2)
        self.assertEqual(len(self.store.latest()), 1)
        result = self.record({
            "inbox_entry_id": ENTRY_ID,
            "withdraw_finding_ids": [first["finding_id"], "rf-ffffffffffff"],
        }, tool_context())
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["withdrawn"], [first["finding_id"]])
        self.assertEqual(result["data"]["withdraw_unknown"], ["rf-ffffffffffff"])
        self.assertEqual(result["data"]["open_count"], 0)

    def test_preconditions_and_input_errors(self) -> None:
        payload = {"inbox_entry_id": ENTRY_ID, "findings": [slab_finding()]}
        no_store = make_findings_record_executor(plan_inbox=self.inbox, compiler_outputs_dir=self.outputs)
        self.assertEqual(no_store(payload, tool_context())["error"]["code"], "precondition_missing")
        no_inbox = make_findings_record_executor(findings_store=self.store, compiler_outputs_dir=self.outputs)
        self.assertEqual(no_inbox(payload, tool_context())["error"]["code"], "precondition_missing")
        no_view = make_findings_record_executor(findings_store=self.store, plan_inbox=self.inbox)
        self.assertEqual(no_view(payload, tool_context())["error"]["code"], "precondition_missing")
        unknown = self.record({**payload, "inbox_entry_id": "inbox:reference:ffff"}, tool_context())
        self.assertEqual(unknown["error"]["code"], "not_found")
        empty = self.record({"inbox_entry_id": ENTRY_ID}, tool_context())
        self.assertEqual(empty["error"]["code"], "invalid_args")
        too_long = self.record({**payload, "findings": [slab_finding(title="长" * 61)]}, tool_context())
        self.assertEqual(too_long["error"]["code"], "invalid_args")
        coords = self.record({**payload, "findings": [slab_finding(evidence=[
            {"drawing_id": "6D8D4", "handles": ["6B8DC"], "bbox": [0, 0, 1, 1]},
        ])]}, tool_context())
        self.assertEqual(coords["error"]["code"], "invalid_args")


class FindingsListTests(ReviewFixture):
    def test_cards_counts_and_filters(self) -> None:
        slab = self.record_ok(slab_finding())["data"]["recorded"][0]["finding_id"]
        self.record_ok(column_finding())
        listing = make_findings_list_executor(findings_store=self.store, compiler_outputs_dir=self.outputs)
        result = listing({}, tool_context())
        self.assertEqual(result["status"], "ok")
        data = result["data"]
        self.assertEqual(data["counts"]["total"], 2)
        self.assertEqual(data["counts"]["by_severity"], {"critical": 0, "high": 1, "medium": 0, "low": 1})
        self.assertEqual(data["counts"]["by_drawing"], {"6D8D4": 1, "84944": 1})
        self.assertNotIn("boxes", json.dumps(data))
        first = data["findings"][0]
        self.assertEqual(first["finding_id"], slab)
        self.assertEqual(first["plan_anchor"], {"section": "3.1混凝土质量要求", "quote": "基础筏板属大体积混凝土"})
        self.assertEqual(first["evidence"][0]["drawing_number"], "06/33")
        self.assertEqual(listing({"drawing_id": "06/33"}, tool_context())["counts"]["total"], 1)
        self.assertEqual(listing({"severities": ["low"]}, tool_context())["counts"]["total"], 1)
        truncated = listing({"limit": 1}, tool_context())
        self.assertEqual(truncated["status"], "truncated")
        self.assertEqual(len(truncated["data"]["findings"]), 1)
        self.store.withdraw([slab])
        self.assertEqual(listing({"status": "withdrawn"}, tool_context())["counts"]["total"], 1)
        self.assertEqual(listing({"inbox_entry_id": "inbox:reference:none"}, tool_context())["status"], "empty")

    def test_missing_store_is_precondition_missing(self) -> None:
        listing = make_findings_list_executor()
        self.assertEqual(listing({}, tool_context())["error"]["code"], "precondition_missing")

    def test_unknown_drawing_says_so_instead_of_an_empty_list(self) -> None:
        self.record_ok(slab_finding())
        listing = make_findings_list_executor(findings_store=self.store, compiler_outputs_dir=self.outputs)
        unknown = listing({"drawing_id": "99/33"}, tool_context())
        self.assertEqual(unknown["status"], "empty")
        self.assertEqual(unknown["warnings"], [
            "drawing_id 99/33 不是本项目已知的图纸，也没有问题的证据在这个 id 上；"
            "请用正式图号（如 03/12），或用 ui.catalog.sheets 查图号。",
        ])
        self.assertEqual([hint["tool"] for hint in unknown["next_hints"]], ["ui.catalog.sheets"])
        # A known sheet without open findings is a plain empty list.
        known = listing({"drawing_id": "01/33"}, tool_context())
        self.assertEqual((known["status"], known["warnings"]), ("empty", []))
        self.assertEqual(listing({"drawing_id": "06/33", "status": "withdrawn"}, tool_context())["warnings"], [])
        # Without compiler outputs an id the recorded evidence carries is still known.
        bare = make_findings_list_executor(findings_store=self.store)
        self.assertEqual(bare({"drawing_id": "6D8D4"}, tool_context())["counts"]["total"], 1)
        self.assertEqual(bare({"drawing_id": "6D8D4", "severities": ["low"]}, tool_context())["warnings"], [])
        self.assertTrue(bare({"drawing_id": "06/33"}, tool_context())["warnings"])


class RevealFindingsTests(ReviewFixture):
    def setUp(self) -> None:
        super().setUp()
        self.hub = DisplayHub(
            outputs_dir=self.outputs.parent, cache_root=self.root / "cache", projects_root=self.root,
        )
        self.reveal = make_reveal_findings_executor(
            self.hub.port(), findings_store=self.store, compiler_outputs_dir=self.outputs,
        )

    def test_payload_matches_spec(self) -> None:
        commands = self.hub.bus.subscribe(PROJECT_ID, "client-1")
        finding_id = self.record_ok(slab_finding())["data"]["recorded"][0]["finding_id"]
        result = self.reveal({"finding_ids": [finding_id]}, tool_context())
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["data"]["display_state"], "accepted")
        self.assertEqual(result["data"]["drawing_number"], "06/33")
        self.assertEqual(result["data"]["revealed"], [
            {"finding_id": finding_id, "label": "筏板厚度", "severity": "high", "box_count": 2},
        ])
        command = commands.get_nowait()
        self.assertEqual(set(command), SPEC_COMMAND_KEYS)
        self.assertNotIn("mode", command)
        self.assertEqual(command["action"], "reveal_findings")
        self.assertEqual(command["request_id"], f"display:{SESSION_REF}:turn-1:call-1")
        self.assertEqual(command["project_id"], PROJECT_ID)
        self.assertEqual(command["drawing_id"], "6D8D4")
        self.assertEqual(command["resolved_title"], TITLES["6D8D4"])
        self.assertIsNone(command["region_id"])
        self.assertEqual(command["render_kind"], "sheet")
        self.assertEqual(command["overlay_mode"], "replace")
        self.assertEqual(command["focus_finding_id"], finding_id)
        item = command["items"][0]
        self.assertEqual(set(item), SPEC_ITEM_KEYS)
        self.assertEqual(item["boxes"], [[100.0, 199.0, 190.0, 212.0], [120.0, 180.0, 260.0, 190.0]])
        self.assertEqual(item["plan_quote"], "基础筏板属大体积混凝土")
        # Union [100, 180, 260, 212] padded by 25% on each side, centred.
        self.assertEqual(command["focus_bbox"], [60.0, 172.0, 300.0, 220.0])

    def test_drawing_only_reveals_open_findings_on_that_sheet(self) -> None:
        commands = self.hub.bus.subscribe(PROJECT_ID, "client-1")
        self.record_ok(slab_finding())
        self.record_ok(slab_finding(title="第二条", evidence=[{"drawing_id": "6D8D4", "handles": ["A8257"]}]))
        self.record_ok(column_finding())
        result = self.reveal({"drawing_id": "06/33", "overlay_mode": "append"}, tool_context())
        self.assertEqual(len(result["data"]["revealed"]), 2)
        command = commands.get_nowait()
        self.assertEqual(command["overlay_mode"], "append")
        self.assertIsNone(command["focus_finding_id"])
        self.assertEqual(len(command["items"]), 2)

    def test_other_sheets_counts_findings_left_off_this_sheet(self) -> None:
        self.hub.bus.subscribe(PROJECT_ID, "client-1")
        self.record_ok(slab_finding())
        self.record_ok(column_finding())
        self.record_ok(column_finding(title="第二条", label="柱强度"))
        result = self.reveal({"drawing_id": "06/33"}, tool_context())
        self.assertEqual(result["data"]["other_sheets"], [
            {"drawing_number": "01/33", "open_count": 2, "box_count": 2},
        ])
        self.assertIn("另有 01/33（2 条）有问题框，本次未显示。", result["summary"])

    def test_no_other_sheets_when_every_finding_box_is_on_this_sheet(self) -> None:
        self.hub.bus.subscribe(PROJECT_ID, "client-1")
        self.record_ok(slab_finding())
        self.record_ok(slab_finding(title="第二条", label="板厚"))
        result = self.reveal({"drawing_id": "06/33"}, tool_context())
        self.assertNotIn("other_sheets", result["data"])
        self.assertNotIn("另有", result["summary"])

    def test_summary_names_findings_by_label_and_chinese_severity(self) -> None:
        self.hub.bus.subscribe(PROJECT_ID, "client-1")
        for number in range(7):
            self.record_ok(slab_finding(title=f"第{number}条", label=f"问题{number}", severity="medium"))
        result = self.reveal({"drawing_id": "06/33"}, tool_context())
        names = "、".join(f"问题{number}（中）" for number in range(6))
        self.assertEqual(
            result["summary"],
            f"已在 06/33《{TITLES['6D8D4']}》 标出 7 条问题：{names}等 7 条。只改界面，不改数据。",
        )

    def test_blocked_without_frontend(self) -> None:
        finding_id = self.record_ok(slab_finding())["data"]["recorded"][0]["finding_id"]
        result = self.reveal({"finding_ids": [finding_id]}, tool_context())
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["display_state"], "blocked")
        self.assertEqual(result["data"]["reason_code"], "frontend_not_connected")
        self.assertIn("frontend_not_connected", result["warnings"])
        self.assertIsNotNone(self.store.get(finding_id))

    def test_skips_and_empty_reveal_sends_nothing(self) -> None:
        commands = self.hub.bus.subscribe(PROJECT_ID, "client-1")
        slab = self.record_ok(slab_finding())["data"]["recorded"][0]["finding_id"]
        column = self.record_ok(column_finding())["data"]["recorded"][0]["finding_id"]
        gone = self.record_ok(slab_finding(title="已撤回"))["data"]["recorded"][0]["finding_id"]
        self.store.withdraw([gone])
        result = self.reveal(
            {"finding_ids": [slab, column, gone, "rf-000000000000"], "drawing_id": "6D8D4"},
            tool_context(),
        )
        skipped = {row["finding_id"]: row["reason"] for row in result["data"]["skipped"]}
        self.assertEqual(skipped, {
            column: "no_evidence_on_drawing", gone: "withdrawn", "rf-000000000000": "not_found",
        })
        labels = {row["finding_id"]: row.get("label") for row in result["data"]["skipped"]}
        self.assertEqual(labels, {
            column: "框架柱强度等级需与总说明核对", gone: "筏板厚度", "rf-000000000000": None,
        })
        self.assertIn("标出 1 条问题（跳过 3 条）：筏板厚度（高）。", result["summary"])
        self.assertEqual(len(commands.get_nowait()["items"]), 1)
        empty = self.reveal({"finding_ids": [column], "drawing_id": "6D8D4"}, tool_context())
        self.assertEqual(empty["status"], "empty")
        with self.assertRaises(queue.Empty):
            commands.get_nowait()

    def test_input_errors_and_missing_store(self) -> None:
        self.assertEqual(self.reveal({}, tool_context())["error"]["code"], "invalid_args")
        self.assertEqual(
            self.reveal({"drawing_id": "99/33"}, tool_context())["error"]["code"], "not_found",
        )
        self.assertEqual(
            self.reveal({"finding_ids": ["x"], "boxes": [[0, 0, 1, 1]]}, tool_context())["error"]["code"],
            "invalid_args",
        )
        bare = make_reveal_findings_executor(self.hub.port())
        self.assertEqual(bare({"drawing_id": "6D8D4"}, tool_context())["error"]["code"], "precondition_missing")


class DocumentsAndLocateTests(ReviewFixture):
    def test_documents_dedupe_status_and_counts(self) -> None:
        pending = inbox_document(build_plan_docx(), entry_id="inbox:reference:pending0000000000", name="b.docx")
        failed = inbox_document(b"not a docx", entry_id="inbox:reference:failed00000000000", name="c.docx")
        inbox = MemoryPlanInbox(
            [self.document, self.document, pending, failed],
            intake_statuses={failed.entry_id: {"status": "failed", "error": "BadZipFile: c.docx"}},
        )
        documents = make_catalog_documents_executor(
            plan_inbox=inbox, compiler_outputs_dir=self.outputs, bound_index=self.index,
        )
        result = documents({}, tool_context())
        self.assertEqual(result["status"], "ok", result)
        data = result["data"]
        self.assertEqual(data["counts"], {"plans": 3, "ingested": 1})
        self.assertEqual(data["drawing_set"], {"sheet_count": 2, "hint": "图纸清单用 ui.catalog.sheets"})
        plans = {row["inbox_entry_id"]: row for row in data["plans"]}
        main = plans[ENTRY_ID]
        self.assertEqual(main["intake_status"], "ingested")
        self.assertEqual(main["fact_ref"], FACT_PLAN_DOC)
        self.assertEqual(main["original_name"], "混凝土工程施工方案.docx")
        self.assertEqual((main["table_count"], main["image_count"]), (1, 1))
        self.assertEqual(plans[pending.entry_id]["intake_status"], "pending")
        self.assertEqual(plans[failed.entry_id]["intake_status"], "failed")
        self.assertEqual(plans[failed.entry_id]["intake_error"], "BadZipFile: c.docx")
        self.assertTrue(all(row["images_transcribed"] is False for row in data["plans"]))
        self.assertIn("方案图片未转写", result["summary"])

    def test_documents_empty_and_preconditions(self) -> None:
        empty = make_catalog_documents_executor(plan_inbox=MemoryPlanInbox([]), compiler_outputs_dir=self.outputs)
        result = empty({}, tool_context())
        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["data"]["drawing_set"]["sheet_count"], 2)
        self.assertEqual(make_catalog_documents_executor()({}, tool_context())["error"]["code"], "precondition_missing")
        self.assertEqual(empty({"x": 1}, tool_context())["error"]["code"], "invalid_args")

    def test_locate_by_paragraph_returns_candidates_only(self) -> None:
        locate = make_plan_locate_executor(
            plan_inbox=self.inbox, compiler_outputs_dir=self.outputs, bound_index=self.index,
        )
        parsed = parse_inbox_document_cached(self.document)
        paragraph = next(p for p in parsed.paragraphs if p.text.startswith("基础筏板"))
        result = locate(
            {"inbox_entry_id": ENTRY_ID, "paragraph_id": paragraph.paragraph_id, "drawing_ids": FIXTURE_DRAWINGS}, tool_context(),
        )
        self.assertEqual(result["status"], "ok", result)
        plan = result["data"]["plan"]
        self.assertEqual(plan["paragraph_id"], paragraph.paragraph_id)
        self.assertEqual(plan["section"], "3.1混凝土质量要求")
        candidates = result["data"]["candidates"]
        refs = [item["fact_ref"] for item in candidates]
        self.assertIn(FACT_SLAB, refs)
        self.assertIn(FACT_P6, refs)
        self.assertNotIn(FACT_WITHDRAWN, refs)
        self.assertEqual(result["emitted_fact_refs"], refs)
        allowed = {"drawing_id", "drawing_title", "drawing_number", "fact_ref", "property",
                   "value", "raw_text", "handles", "match"}
        for item in candidates:
            self.assertLessEqual(set(item), allowed)
            self.assertIn(item["match"], {"term", "literal"})
        slab = next(item for item in candidates if item["fact_ref"] == FACT_SLAB)
        self.assertEqual((slab["drawing_number"], slab["handles"]), ("06/33", ["6B8DC"]))
        only = locate({
            "inbox_entry_id": ENTRY_ID, "paragraph_id": paragraph.paragraph_id, "drawing_ids": ["84944"],
        }, tool_context())
        self.assertTrue(all(item["drawing_id"] == "84944" for item in only["data"]["candidates"]))
        (outside,) = only["warnings"]
        self.assertTrue(outside.startswith("另有") and "06/33" in outside and "需要时把这些图传进来" in outside, outside)

    def test_locate_turns_away_drawing_ids_it_cannot_resolve(self) -> None:
        def locate(outputs, *drawing_ids: str) -> dict:
            executor = make_plan_locate_executor(
                plan_inbox=self.inbox, compiler_outputs_dir=outputs, bound_index=self.index,
            )
            return executor({"inbox_entry_id": ENTRY_ID, "query": "C35 筏板", "drawing_ids": list(drawing_ids)}, tool_context())

        for tokens in (["99/33", "06/33"], ["7A1B2"]):
            with self.subTest(tokens):
                error = locate(self.outputs, *tokens)["error"]
                self.assertEqual((error["code"], error["details"]["reason"]), ("invalid_args", "unknown_drawing"))
                self.assertIn(tokens[0], error["message"])
        for tokens in (["06/33"], ["6/33"], ["6d8d4"], ["drawing:6D8D4"]):
            with self.subTest(tokens):
                found = locate(self.outputs, *tokens)
                self.assertEqual({item["drawing_id"] for item in found["data"]["candidates"]}, {"6D8D4"})
                self.assertEqual(found["warnings"], [])
        # Without compiler outputs a candidate's own drawing id still filters; a formal number cannot,
        # and the candidates it missed are pointed to.
        self.assertEqual(locate(None, "6D8D4")["warnings"], [])
        self.assertIn("6D8D4", locate(None, "06/33")["warnings"][0])

    def test_locate_query_term_and_generic_only(self) -> None:
        locate = make_plan_locate_executor(
            plan_inbox=self.inbox, compiler_outputs_dir=self.outputs, bound_index=self.index,
        )
        marked = locate({"inbox_entry_id": ENTRY_ID, "query": "BPB01 筏板", "drawing_ids": FIXTURE_DRAWINGS}, tool_context())
        first = marked["data"]["candidates"][0]
        self.assertEqual((first["fact_ref"], first["match"]), (FACT_SLAB_MARK, "term"))
        self.assertIsNone(marked["data"]["plan"]["paragraph_id"])
        generic = locate({"inbox_entry_id": ENTRY_ID, "query": "混凝土", "drawing_ids": FIXTURE_DRAWINGS}, tool_context())
        self.assertEqual(generic["status"], "empty")

    def test_locate_prefers_handles_drops_blobs_and_merges_lines(self) -> None:
        twin = "ground.structure-extraction-candidate:" + "8" * 32 + "@1"
        blob = "ground.structure-extraction-candidate:" + "9" * 32 + "@1"
        bare = "ground.structure-extraction-candidate:" + "a" * 32 + "@1"
        rebar = "ground.structure-extraction-candidate:" + "b" * 32 + "@1"
        index = FakeGroundIndex(ground_records() + [
            candidate(twin, "6D8D4", "6B8DD", "1. 筏板混凝土等级C35,厚度为600mm,", "geometry.thickness", "600"),
            candidate(blob, "84944", None, "C35 C30 HRB400 300 2017 说明", "note.text", "C35 C30"),
            candidate(bare, "84944", "93FB0", "图纸目录 300 2017", "note.text", "300"),
            candidate(rebar, "6D8D4", "6B8E0", "20%%13225 底筋", "rebar.spec", "20%%13225"),
        ])
        locate = make_plan_locate_executor(
            plan_inbox=self.inbox, compiler_outputs_dir=self.outputs, bound_index=index,
        )
        parsed = parse_inbox_document_cached(self.document)
        paragraph = next(p for p in parsed.paragraphs if p.text.startswith("基础筏板"))
        result = locate(
            {"inbox_entry_id": ENTRY_ID, "paragraph_id": paragraph.paragraph_id, "drawing_ids": FIXTURE_DRAWINGS}, tool_context(),
        )
        candidates = result["data"]["candidates"]
        refs = [item["fact_ref"] for item in candidates]
        self.assertTrue(candidates)
        self.assertTrue(all(item["handles"] for item in candidates), candidates)
        self.assertNotIn(blob, refs)
        self.assertNotIn(FACT_OUTSIDE, refs)
        self.assertNotIn(twin, refs)
        slab = next(item for item in candidates if item["fact_ref"] == FACT_SLAB)
        self.assertEqual(slab["handles"], ["6B8DC", "6B8DD"])
        lines = [(item["drawing_id"], item["raw_text"]) for item in candidates]
        self.assertEqual(len(lines), len(set(lines)))
        self.assertEqual(candidates[0]["match"], "term")

        only_literal = locate({"inbox_entry_id": ENTRY_ID, "query": "C30", "drawing_ids": FIXTURE_DRAWINGS}, tool_context())
        self.assertEqual(
            [(item["fact_ref"], item["handles"], item["match"]) for item in only_literal["data"]["candidates"]],
            [(blob, [], "literal")],
        )
        for query in ("300 2017", "粉煤灰掺量20%"):
            self.assertEqual(locate({"inbox_entry_id": ENTRY_ID, "query": query, "drawing_ids": FIXTURE_DRAWINGS}, tool_context())["status"], "empty")

    def test_cad_control_codes_read_as_symbols(self) -> None:
        from cdm_ir.capabilities.plan_documents_tools import cad_plain_text, match_tokens

        self.assertEqual(cad_plain_text("3%%13925"), "3Φ25")
        self.assertEqual(cad_plain_text("%%c12@150 %%p0.000 90%%d 50%%%"), "Φ12@150 ±0.000 90° 50%")
        tokens = match_tokens("板厚 300，2017 年版，柱 KZ-1 标高 -3.100，C35 P6 600mm")
        self.assertEqual(tokens.codes, ("kz-1", "c35", "p6"))
        self.assertEqual(tokens.units, ("600mm",))
        self.assertEqual(tokens.numbers, ("-3.100",))

    def test_locate_errors(self) -> None:
        locate = make_plan_locate_executor(
            plan_inbox=self.inbox, compiler_outputs_dir=self.outputs, bound_index=self.index,
        )
        self.assertEqual(locate({"inbox_entry_id": ENTRY_ID}, tool_context())["error"]["code"], "invalid_args")
        self.assertEqual(
            locate({"inbox_entry_id": ENTRY_ID, "paragraph_id": "nope", "drawing_ids": FIXTURE_DRAWINGS}, tool_context())["error"]["code"],
            "not_found",
        )
        self.assertEqual(
            locate({"inbox_entry_id": "inbox:reference:none", "query": "C35", "drawing_ids": FIXTURE_DRAWINGS}, tool_context())["error"]["code"],
            "not_found",
        )
        no_index = make_plan_locate_executor(plan_inbox=self.inbox, compiler_outputs_dir=self.outputs)
        self.assertEqual(
            no_index({"inbox_entry_id": ENTRY_ID, "query": "C35", "drawing_ids": FIXTURE_DRAWINGS}, tool_context())["error"]["code"],
            "precondition_missing",
        )


class RegistryAndRuntimeTests(ReviewFixture):
    @staticmethod
    def _walk_keys(schema) -> set[str]:
        found: set[str] = set()
        if isinstance(schema, dict):
            for key, value in (schema.get("properties") or {}).items():
                found.add(key)
                found |= RegistryAndRuntimeTests._walk_keys(value)
            found |= RegistryAndRuntimeTests._walk_keys(schema.get("items"))
        return found

    def _run(self, registry, capability_id: str, parameters: dict, *, fact_refs=()) -> dict:
        from cdm_ir.capabilities.models import GroundedAction
        from cdm_ir.capabilities.runtime import ToolRuntime

        spec, _executor = registry.resolve(capability_id, "1.0.0")
        digest = hashlib.sha256(capability_id.encode("utf-8")).hexdigest()
        action = GroundedAction(
            action_id=f"test:{capability_id}",
            goal="review findings test",
            capability_id=capability_id,
            capability_version=spec.version,
            parameters=parameters,
            scope=RecordScope(project_ref=PROJECT_REF),
            allowed_fact_refs=("desktop:empty-context", *fact_refs),
            allowed_object_types=(),
            allowed_properties=(),
            required_validators=spec.validators,
            skill_ref="constitution.grounded",
            skill_content_hash=digest,
            context_snapshot_hash=digest,
            schema_content_hashes=(digest,),
            model_version_hash=digest,
            session_ref=SESSION_REF,
        )
        return ToolRuntime(registry).execute(action).output

    def test_specs_constitution_and_concurrency(self) -> None:
        from cdm_ir.capabilities.catalog import CONSTITUTION_CAPABILITY_IDS
        from cdm_ir.capabilities.concurrency import suggested_concurrency
        from cdm_ir.capabilities.ui_tools import UI_CAPABILITY_IDS
        from cdm_ir.vnext.desktop_bridge.sessions import capability_disposition, load_l2_hint
        from cdm_ir.vnext.ports import build_capability_registry

        registry = build_capability_registry(None)
        specs = {spec.capability_id: spec for spec in registry.specs()}
        expected = {
            "review.findings.record": "exclusive", "review.findings.list": "parallel",
            "ui.reveal_findings": "exclusive", "ui.catalog.documents": "parallel",
            "plan.locate": "parallel",
        }
        for capability_id, mode in expected.items():
            spec = specs[capability_id]
            self.assertTrue(registry.is_enabled(capability_id), capability_id)
            self.assertEqual(capability_disposition(registry, capability_id), "llm")
            self.assertEqual(suggested_concurrency(spec), mode, capability_id)
            self.assertFalse(spec.input_schema.get("additionalProperties", True), capability_id)
            self.assertNotIn("command", spec.purpose.casefold())
            self.assertFalse(any("ground" in item.casefold() for item in spec.emits), capability_id)
            keys = self._walk_keys(spec.input_schema)
            self.assertFalse(keys & FORBIDDEN_INPUT_KEYS, capability_id)
            self.assertFalse([key for key in keys if key.endswith("_path")], capability_id)
            hint = load_l2_hint(capability_id)
            self.assertIn("# when_to_use", hint)
            self.assertIn("# do_not", hint)
        self.assertEqual(specs["review.findings.record"].emits, ("ReviewFinding",))
        self.assertIn("ui.reveal_findings", UI_CAPABILITY_IDS)
        tail = CONSTITUTION_CAPABILITY_IDS[CONSTITUTION_CAPABILITY_IDS.index("plan.annotate_review"):]
        self.assertEqual(tail, ("plan.annotate_review", *NEW_TOOL_IDS, "assist.resolve", "plan.read_images"))
        constitution = json.loads(
            (REPO_ROOT / "cdm_ir" / "skills" / "specs" / "constitution.grounded.json").read_text(encoding="utf-8")
        )["allowed_capabilities"]
        self.assertEqual(list(CONSTITUTION_CAPABILITY_IDS), constitution)

    def test_hints_name_findings_by_label_not_id(self) -> None:
        from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint

        for capability_id in ("review.findings.record", "review.findings.list", "ui.reveal_findings"):
            do_not = load_l2_hint(capability_id).split("# do_not", 1)[1]
            self.assertIn("答复用户时不列 finding_id（rf-…）", do_not, capability_id)
            self.assertIn("严重度写严重/高/中/低", do_not, capability_id)
        record = load_l2_hint("review.findings.record")
        self.assertIn("不得记为“方案缺项”（category 不用 missing_in_plan，改用 needs_confirmation）", record)
        self.assertIn("问题描述写“方案文字未写，图片内容未核对”", record)

    def test_review_flow_and_judgement_rules_live_in_l2_hints(self) -> None:
        from cdm_ir.review.findings_store import FINDING_CATEGORIES
        from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint

        flow = load_l2_hint("review.full_plan_against_drawings").split("# do_not", 1)[0]
        steps = [flow.index(f"\n{n}) ") for n in range(1, 8)]
        self.assertEqual(sorted(steps), steps)
        for phrase in (
            "【审查流程】", "按属性分组翻页（filters.properties）", "next_offset 为空再换下一组",
            "drawing_ids 给总说明类图纸翻它们的通则", "不要改用 ground_*",
            "每条先确认两处说的是同一对象、同一适用小节", "某类构件或某种基础形式小节下的条款只管该小节的对象",
            "方案没写的图纸要求记为缺项", "点名构件", "extract.slab_extractor / extract.column_extractor",
            "drawing_ids 先给它的配筋图或详图", "写明“方案未写”", "上图时每张都要框到", "含 4) 的点名构件核对",
            "有 plan.consistency_scan 时先用它取候选", "没有这个工具或它没覆盖的，照样逐类查",
            "每张图各写一项", "同一参数（温度、时间、厚度、比例、人数）在各节取值不同", "表格分项与合计复算",
            "占位名称", "模板残留", "“全面审查”", "按主题逐个核对", "已翻过的页不要重翻",
            "先 review.findings.record 落库；全部记完、上图之前调一次 review.findings.pending", "再 ui.reveal_findings 上图",
        ):
            self.assertIn(phrase, flow)
        head = flow.split("\n1) ", 1)[0]
        for phrase in ("含“全面审查”", "不要用本工具代替", "只在用户明确要导出全量比对表或覆盖概览时调用", "不等于审查完成"):
            self.assertIn(phrase, head)
        from cdm_ir.vnext.desktop_bridge.capabilities_dump import catalog_dump_rows

        (purpose,) = [row["purpose"] for row in catalog_dump_rows()
                      if row["capability_id"] == "review.full_plan_against_drawings"]
        for phrase in ("覆盖概览", "不等于审查完成", "翻页用 filters.offset"):
            self.assertIn(phrase, purpose)
        self.assertNotIn("complete", purpose)
        group_properties = (
            "material.concrete.grade", "durability.impermeability_grade", "waterproof_concrete_required",
            "material.concrete_type", "durability.concrete_cover", "post_cast_strip_type",
            "post_cast_strip_earliest_closure_time", "construction_joint_presence", "detail_reference",
            "concrete_admixture",
        )
        sources = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (REPO_ROOT / "cdm_ir" / "disciplines" / "structure").rglob("*.py")
        )
        for name in group_properties:
            self.assertIn(name, flow)
            self.assertIn(f'"{name}"', sources, f"{name} is not a property any structure extractor writes")
        evidence = load_l2_hint("review.drawing_evidence_for_plan")
        self.assertIn("审查时按属性分组翻页", evidence)
        self.assertIn("review.full_plan_against_drawings 的审查流程", evidence)

        record = load_l2_hint("review.findings.record")
        for category in FINDING_CATEGORIES:
            self.assertIn(category, record.split("上限：", 1)[0])
        for phrase in (
            "同一对象、同一适用小节", "某种基础形式或某类构件小节下的条款不套用到别的基础、底板或构件",
            "温度限值先分对象（室外气温、围挡内、入模、混凝土表面或内部、温差）",
            "带“不能满足即增设覆盖或加热”的是环境条件，对象不同不记矛盾", "“口径未声明”（scope_mismatch）",
            "“依据不足、需复核”（needs_confirmation）", "critical 只给结构安全、强度或抗渗等级低于设计要求的问题",
        ):
            self.assertIn(phrase, record)
        do_not = record.split("# do_not", 1)[1]
        self.assertIn("critical=严重、high=高、medium=中、low=低", do_not)
        self.assertIn("答复里提到的每个问题都要先在这里落库、再上图", do_not)
        self.assertIn("critical=严重、high=高、medium=中、low=低", load_l2_hint("review.findings.list"))
        hints = load_l2_hint("review.full_plan_against_drawings") + record
        for word in ("某工程", "条形基础", "筏板属大体积", "高层", "校内", "1.3 强度等级表"):
            self.assertNotIn(word, hints, word)
        self.assertIn("审查以图纸事实为准，方案里的说法逐条核对", hints)
        for word in ("Ground 为事实源", "待核声明", "Ground 事实", "Ground 里", "不是 Ground"):
            self.assertNotIn(word, hints, word)

    def test_review_flow_sends_possible_picture_content_to_needs_confirmation(self) -> None:
        from cdm_ir.plan.image_transcripts import TRANSCRIPT_LABEL
        from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint

        flow = load_l2_hint("review.full_plan_against_drawings").split("# do_not", 1)[0]
        drawing_side = flow[flow.index("\n3) "):flow.index("\n4) ")]
        members = flow[flow.index("\n4) "):flow.index("\n5) ")]
        self.assertLess(drawing_side.index("方案没写的图纸要求记为缺项"), drawing_side.index("可能在未转写图片里"))
        self.assertIn("按 review.findings.record 的图片规则记 needs_confirmation", drawing_side)
        self.assertIn("写“方案文字未写，图片内容未核对”，不记缺项", drawing_side)
        self.assertIn(f"图片已有转写（标“{TRANSCRIPT_LABEL}”）的按转写内容判断", drawing_side)
        self.assertIn("可能在未转写图片里的照 3) 的图片例外记", members)
        record = load_l2_hint("review.findings.record")
        self.assertIn("不得记为“方案缺项”（category 不用 missing_in_plan，改用 needs_confirmation）", record)

    def test_transcripts_go_into_reason_while_quotes_stay_plan_text(self) -> None:
        from cdm_ir.capabilities.review_findings_tools import _RECORD_INPUT_WITH_LIMITS
        from cdm_ir.plan.image_transcripts import TRANSCRIPT_LABEL
        from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint

        anchor = _RECORD_INPUT_WITH_LIMITS["properties"]["findings"]["items"]["properties"]["plan_anchor"]
        self.assertEqual(sorted(anchor["properties"]), ["paragraph_id", "quote", "section"])
        self.assertIs(anchor["additionalProperties"], False)
        rule = load_l2_hint("review.findings.record").split("# do_not", 1)[1]
        self.assertIn("plan_anchor.quote 仍逐字抄 plan.read 的正文（如图片前那句“详见下表”）", rule)
        self.assertIn(f"转写的文字写进 reason 并标“{TRANSCRIPT_LABEL}”和图片位置，不放进 quote", rule)
        self.assertIn("title、reason、suggestion 和给用户的答复里都不写 img: 开头的 image_id", rule)
        self.assertIn("转写文字会被判 quote_not_found", rule)
        self.assertIn("未转写的图片不能当已读内容引用", rule)
        self.assertIn("问题描述写“方案文字未写，图片内容未核对”", rule)
        flow = load_l2_hint("review.full_plan_against_drawings").split("# do_not", 1)[0]
        drawing_side = flow[flow.index("\n3) "):flow.index("\n4) ")]
        self.assertIn(f"注明“{TRANSCRIPT_LABEL}”和图片位置，如“1.3 节的表格图片”，不写 img: 开头的编号", drawing_side)
        self.assertIn("quote 仍抄图片前的正文", drawing_side)
        for capability_id in (
            "plan.read", "plan.read_images", "plan.search", "review.findings.record", "review.full_plan_against_drawings",
        ):
            with self.subTest(capability_id):
                self.assertNotIn(f"{TRANSCRIPT_LABEL}”和 image_id", load_l2_hint(capability_id))

    def test_unbound_tools_fail_at_call_time(self) -> None:
        from cdm_ir.vnext.ports import build_capability_registry

        registry = build_capability_registry(None)
        calls = {
            "review.findings.record": {"inbox_entry_id": ENTRY_ID, "withdraw_finding_ids": ["rf-1"]},
            "review.findings.list": {},
            "ui.reveal_findings": {"drawing_id": "6D8D4"},
            "ui.catalog.documents": {},
            "plan.locate": {"inbox_entry_id": ENTRY_ID, "query": "C35", "drawing_ids": FIXTURE_DRAWINGS},
        }
        for capability_id, parameters in calls.items():
            output = self._run(registry, capability_id, parameters)
            self.assertEqual(output["error"]["code"], "precondition_missing", capability_id)

    def test_record_list_reveal_through_tool_runtime(self) -> None:
        from cdm_ir.vnext.ports import build_capability_registry

        hub = DisplayHub(outputs_dir=self.outputs.parent, cache_root=self.root / "cache")
        commands = hub.bus.subscribe(PROJECT_ID, "client-1")
        registry = build_capability_registry(
            self.index,
            display_port=hub.port(),
            plan_inbox=self.inbox,
            compiler_outputs_dir=self.outputs,
            findings_store=self.store,
        )
        recorded = self._run(registry, "review.findings.record", {
            "inbox_entry_id": ENTRY_ID,
            "findings": [slab_finding(evidence=[{"drawing_id": "6D8D4", "fact_refs": [FACT_SLAB]}])],
        }, fact_refs=(FACT_SLAB,))
        self.assertEqual(recorded["status"], "ok", recorded)
        finding_id = recorded["data"]["recorded"][0]["finding_id"]
        listed = self._run(registry, "review.findings.list", {"drawing_id": "6D8D4"})
        self.assertEqual(listed["data"]["findings"][0]["finding_id"], finding_id)
        revealed = self._run(registry, "ui.reveal_findings", {"finding_ids": [finding_id]})
        self.assertEqual(revealed["data"]["display_state"], "accepted")
        self.assertEqual(commands.get_nowait()["items"][0]["finding_id"], finding_id)
        located = self._run(registry, "plan.locate", {"inbox_entry_id": ENTRY_ID, "query": "C35 筏板", "drawing_ids": ["6D8D4"]})
        self.assertIn(located["status"], {"ok", "truncated"})
        documents = self._run(registry, "ui.catalog.documents", {})
        self.assertEqual(documents["data"]["counts"]["plans"], 1)

    def test_over_limit_pages_are_clamped_with_a_warning(self) -> None:
        from cdm_ir.capabilities.runtime import ToolRuntimeDenied
        from cdm_ir.vnext.ports import build_capability_registry

        registry = build_capability_registry(
            self.index,
            plan_inbox=self.inbox,
            compiler_outputs_dir=self.outputs,
            findings_store=self.store,
        )
        # The review.* tools hold drawing candidates to the full extraction
        # contract, which these fixture candidates do not meet: page them from
        # an index that holds only the plan.
        plan_only = build_capability_registry(
            FakeGroundIndex([row for row in ground_records() if row["fact_kind"] == "plan_doc"]),
        )
        self.record_ok(slab_finding())
        # capability_id: (registry, arguments, field, cap, takes a page / offset)
        calls = {
            "review.drawing_evidence_for_plan": (
                plan_only, {"inbox_entry_id": ENTRY_ID, "drawing_ids": FIXTURE_DRAWINGS, "filters": {"limit": 60}},
                "filters.limit", 20, True,
            ),
            "review.full_plan_against_drawings": (
                plan_only, {"inbox_entry_id": ENTRY_ID, "drawing_ids": FIXTURE_DRAWINGS, "filters": {"limit": 60}},
                "filters.limit", 20, True,
            ),
            "review.findings.list": (registry, {"limit": 60}, "limit", 50, False),
            "plan.locate": (
                registry, {"inbox_entry_id": ENTRY_ID, "query": "C35 筏板", "drawing_ids": FIXTURE_DRAWINGS, "limit": 60},
                "limit", 20, False,
            ),
            "plan.search": (registry, {"text": "C35", "limit": 60}, "limit", 20, False),
            "plan.list": (registry, {"limit": 60}, "limit", 20, False),
        }
        for capability_id, (target, parameters, field, cap, paged) in calls.items():
            output = self._run(target, capability_id, parameters)
            self.assertIn(output["status"], {"ok", "truncated", "empty"}, (capability_id, output))
            ceiling = "每页上限" if paged else "上限"
            # Every source here fits one page, so no warning may point at more.
            self.assertIn(f"{field} 60 超过{ceiling} {cap}，已调整为 {cap}。", output["warnings"], capability_id)
            if output["data"].get("page"):
                self.assertEqual(output["data"]["page"]["limit"], cap, capability_id)
            spec, _executor = target.resolve(capability_id, "1.0.0")
            self.assertIn(f"最多 {cap}", spec.purpose, capability_id)
        within = self._run(plan_only, "review.drawing_evidence_for_plan", {
            "inbox_entry_id": ENTRY_ID, "drawing_ids": FIXTURE_DRAWINGS, "filters": {"limit": 20},
        })
        self.assertFalse([item for item in within["warnings"] if "已调整为" in item])
        with self.assertRaises(ToolRuntimeDenied):
            self._run(plan_only, "review.drawing_evidence_for_plan", {
                "inbox_entry_id": ENTRY_ID, "drawing_ids": FIXTURE_DRAWINGS, "filters": {"limit": 0},
            })

    def test_record_size_errors_name_field_length_and_limit(self) -> None:
        from cdm_ir.capabilities import review_findings_tools as tools
        from cdm_ir.vnext.ports import build_capability_registry

        registry = build_capability_registry(
            self.index,
            plan_inbox=self.inbox,
            compiler_outputs_dir=self.outputs,
            findings_store=self.store,
        )
        evidence = slab_finding()["evidence"][0]
        output = self._run(registry, "review.findings.record", {
            "inbox_entry_id": ENTRY_ID,
            "findings": [
                slab_finding(reason="理" * 523, title=""),
                slab_finding(label="另一条", evidence=[evidence] * 7),
            ],
        })
        error = output["error"]
        self.assertEqual(error["code"], "invalid_args")
        self.assertEqual(error["message"], (
            "findings[0].reason 523 字，超过上限 400 字；findings[0].title 为空，至少 1 字；"
            "findings[1].evidence 7 项，超过上限 6 项。"
        ))
        self.assertTrue(output["summary"].startswith(
            "review.findings.record 失败：findings[0].reason 523 字，超过上限 400 字；",
        ), output["summary"])
        self.assertIn("为空或过短的补足", error["recovery_hint"])
        details = error["details"]
        self.assertEqual(
            (details["field"], details["constraint"], details["actual"], details["limit"]),
            ("findings[0].reason", "maxLength", 523, 400),
        )
        self.assertEqual([item["field"] for item in details["size_violations"]], [
            "findings[0].reason", "findings[0].title", "findings[1].evidence",
        ])
        self.assertEqual(self.store.latest(), {})
        many = self._run(registry, "review.findings.record", {
            "inbox_entry_id": ENTRY_ID,
            "findings": [slab_finding(title=f"问题{i}") for i in range(21)],
        })
        self.assertEqual(many["error"]["message"], "findings 21 项，超过上限 20 项。")
        ordered = self._run(registry, "review.findings.record", {
            "inbox_entry_id": ENTRY_ID,
            "findings": [slab_finding(title=f"问题{i}", reason="理" * (401 if i in (2, 10) else 1)) for i in range(11)],
        })
        self.assertEqual(
            [item["field"] for item in ordered["error"]["details"]["size_violations"]],
            ["findings[2].reason", "findings[10].reason"],
        )
        published = json.dumps(tools.REVIEW_FINDINGS_RECORD_INPUT, ensure_ascii=False)
        for keyword in ("minLength", "maxLength", "minItems", "maxItems"):
            self.assertNotIn(keyword, published)
        self.assertEqual(
            self._walk_keys(tools.REVIEW_FINDINGS_RECORD_INPUT),
            self._walk_keys(tools._RECORD_INPUT_WITH_LIMITS),
        )

    def test_dsh_wire_names_map_back_to_dotted_ids(self) -> None:
        from cdm_ir.vnext.desktop_bridge.sessions import _dsh_tool_name, capability_id_from_tool_name

        for capability_id in (*NEW_TOOL_IDS, "plan.read", "review.drawing_evidence_for_plan"):
            wire = capability_id.replace(".", "_")
            self.assertEqual(capability_id_from_tool_name(wire), capability_id)
        self.assertEqual(capability_id_from_tool_name("ui__show_sheet"), "ui.show_sheet")
        self.assertEqual(capability_id_from_tool_name("bash"), "bash")
        self.assertEqual(_dsh_tool_name({"name": "ui_reveal_findings"}), "ui.reveal_findings")


class PlanReadAndEvidenceFixTests(ReviewFixture):
    def test_plan_read_section_filter_and_empty_page(self) -> None:
        from cdm_ir.capabilities.catalog import PLAN_READ_INPUT
        from cdm_ir.capabilities.plan_tools import make_plan_read_executor

        self.assertIn("section", PLAN_READ_INPUT["properties"])
        self.assertNotIn("section_path", PLAN_READ_INPUT["properties"])
        read = make_plan_read_executor(self.inbox)
        result = read({"inbox_entry_id": ENTRY_ID, "section": "3.1"}, None)
        self.assertEqual(result["status"], "ok", result)
        self.assertTrue(result["data"]["chunks"])
        self.assertEqual({chunk["section_path"] for chunk in result["data"]["chunks"]}, {"3.1"})
        beyond = read({"inbox_entry_id": ENTRY_ID, "section": "3.1", "offset": 100}, None)
        self.assertEqual(beyond["status"], "empty")

    def test_drawing_evidence_empty_page_is_not_an_error(self) -> None:
        from cdm_ir.capabilities.review_tools import review_executors

        index = FakeGroundIndex([row for row in ground_records() if row["fact_kind"] == "plan_doc"])
        evidence = review_executors(index)["review.drawing_evidence_for_plan"]
        result = evidence({"inbox_entry_id": ENTRY_ID, "drawing_ids": FIXTURE_DRAWINGS}, tool_context(index))
        self.assertEqual(result["status"], "empty", result)

    def test_drawing_evidence_filters_by_formal_number_or_drawing_id(self) -> None:
        from cdm_ir.capabilities.review_tools import review_executors
        from cdm_ir.disciplines.structure.extractors.contracts import make_candidate, make_source, make_subject

        def published(i: int, drawing: str, title_block: str | None = None) -> dict:
            record_id = f"ground.structure-extraction-candidate:{i:032d}@1"
            value = make_candidate(
                "structure_test", record_kind="property", subject=make_subject("slab", object_mark=f"B{i}"),
                property_name="material.concrete.grade", value="C35", raw_text=f"筏板B{i}混凝土等级C35",
                source=make_source(
                    drawing_id=f"sheet:{drawing}", drawing_number=drawing, source_refs=[record_id],
                    handle=f"{0xA000 + i:X}",
                    locator={"title_block_drawing_number": title_block} if title_block else None,
                ),
            )
            return {
                "record_id": record_id, "stable_key": record_id.rsplit("@", 1)[0], "revision": 1,
                "fact_kind": "structure_extraction_candidate",
                "scope": {"project_ref": PROJECT_REF, "drawing_ref": drawing},
                "value": {"candidate": value, "publication_status": "active"},
            }

        # 7A1B2 is not in the drawing catalog; one of its candidates carries the title-block number.
        # 08/33 is not either, and is named by its formal number already.
        index = FakeGroundIndex([row for row in ground_records() if row["fact_kind"] == "plan_doc"] + [
            published(1, "6D8D4"), published(2, "6D8D4"), published(3, "84944"),
            published(4, "7A1B2", "7/33"), published(5, "7A1B2"), published(6, "08/33"),
        ])

        def sheets(outputs, *tokens: str) -> tuple[dict, list[tuple[str, str]]]:
            evidence = review_executors(index, compiler_outputs_dir=outputs)["review.drawing_evidence_for_plan"]
            result = evidence(
                {"inbox_entry_id": ENTRY_ID, "drawing_ids": list(tokens)}, tool_context(index),
            )
            return result, sorted(
                (card["source"]["drawing_number"], card["source"].get("formal_drawing_number", ""))
                for card in (result["data"] or {}).get("drawing_evidence", ())
            )

        for tokens in (["06/33"], ["6/33"], ["6D8D4"], ["6d8d4"], ["drawing:6D8D4"]):
            with self.subTest(tokens):
                result, found = sheets(self.outputs, *tokens)
                self.assertEqual(found, [("6D8D4", "06/33"), ("6D8D4", "06/33")])
                self.assertEqual(result["warnings"], [
                    "另有 4 条图纸证据因不在所给图纸上未列出（在 01/33《结构设计总说明》、07/33、08/33），"
                    "需要时把这些图传进来再查（每次最多 5 张）。",
                ])
        self.assertEqual(sheets(self.outputs, "01/33", "07/33")[1], [
            ("7A1B2", ""), ("7A1B2", "07/33"), ("84944", "01/33"),
        ])
        # Without compiler outputs only ids and title-block numbers on the candidates are known.
        self.assertEqual(sheets(None, "7/33")[1], [("7A1B2", ""), ("7A1B2", "07/33")])
        self.assertEqual(sheets(None, "08/33")[1], [("08/33", "")])
        self.assertEqual(sheets(None, "6D8D4")[1], [("6D8D4", ""), ("6D8D4", "")])
        for token in ("06/33", "8/33"):
            with self.subTest(token):
                error = sheets(None, token)[0]["error"]
                self.assertEqual((error["code"], error["details"]["reason"]), ("invalid_args", "unknown_drawing"))
                self.assertIn("本项目图纸：7A1B2=07/33；08/33；6D8D4；84944。", error["message"])

    def test_full_review_drawing_fact_takes_the_catalog_number(self) -> None:
        from cdm_ir.capabilities.review_tools import review_executors
        from cdm_ir.disciplines.structure.extractors.contracts import make_candidate, make_source, make_subject

        def published(record_id: str, kind: str, value: dict, drawing: str | None = None) -> dict:
            scope = {"project_ref": PROJECT_REF, **({"drawing_ref": drawing} if drawing else {})}
            return {
                "record_id": record_id, "stable_key": record_id.rsplit("@", 1)[0], "revision": 1,
                "fact_kind": kind, "scope": scope, "value": value,
            }

        def drawing_fact(i: int, drawing: str, title_block: str | None = None) -> dict:
            record_id = f"ground.structure-extraction-candidate:{i:032d}@1"
            value = make_candidate(
                "structure_test", record_kind="property", subject=make_subject("slab", object_mark=f"B{i}"),
                property_name="material.concrete.grade", value="C35", raw_text=f"筏板B{i}混凝土等级C35",
                source=make_source(
                    drawing_id=f"sheet:{drawing}", drawing_number=drawing, source_refs=[record_id],
                    handle=f"{0xA000 + i:X}",
                    locator={"title_block_drawing_number": title_block} if title_block else None,
                ),
            )
            return published(record_id, "structure_extraction_candidate",
                             {"candidate": value, "publication_status": "active"}, drawing)

        def plan_claim(i: int) -> dict:
            record_id = f"ground.plan-structure-claim:{i:032d}@1"
            value = make_candidate(
                "plan_structure_claims", record_kind="claim", subject=make_subject("slab", object_mark=f"B{i}"),
                property_name="material.concrete.grade", value="C40", raw_text=f"筏板B{i}混凝土强度等级C40",
                source=make_source(section="3", source_refs=[record_id]),
            )
            return published(record_id, "plan_structure_claim", {"inbox_entry_id": ENTRY_ID, "candidate": value})

        # B1 sits on a catalogued sheet whose title block gave no number, B2 on one the catalog lacks.
        index = FakeGroundIndex([row for row in ground_records() if row["fact_kind"] == "plan_doc"] + [
            drawing_fact(1, "6D8D4"), plan_claim(1), drawing_fact(2, "7A1B2", "7/33"), plan_claim(2),
        ])

        def numbers(outputs) -> dict[str, str]:
            review = review_executors(index, compiler_outputs_dir=outputs)["review.full_plan_against_drawings"]
            result = review({"inbox_entry_id": ENTRY_ID, "drawing_ids": ["6D8D4", "7/33"]}, tool_context(index))
            self.assertEqual(result["status"], "ok", result)
            sources = [card["drawing_fact"]["source"] for card in result["data"]["findings"] if card.get("drawing_fact")]
            return {source["drawing_number"]: source.get("formal_drawing_number", "") for source in sources}

        self.assertEqual(numbers(self.outputs), {"6D8D4": "06/33", "7A1B2": "07/33"})
        self.assertEqual(numbers(None), {"6D8D4": "", "7A1B2": "07/33"})

    def test_drawing_evidence_lists_cross_sheet_values_by_property_and_drawing(self) -> None:
        from cdm_ir.capabilities.review_tools import review_executors

        def cross(i: int, subject: dict, prop: str, value, statements, *, rule: str | None = None) -> dict:
            record_id = f"ground.cross-sheet-value:{i:032d}@1"
            said = [
                {"drawing_id": drawing, "formal_number": formal, "text": text, "handles": [handle], "value": stated,
                 "applicability": "applies", "role": "source" if value is not None else "conflicting"}
                for drawing, formal, handle, text, stated in statements
            ]
            return {
                "record_id": record_id, "stable_key": record_id.rsplit("@", 1)[0], "revision": 1,
                "record_type": "GroundFact", "origin": "deterministic", "producer": "extract.column_extractor",
                "fact_kind": "cross_sheet_value", "scope": {"project_ref": PROJECT_REF, "drawing_ref": subject["drawing_id"]},
                "value": {
                    "property": prop, "status": "resolved" if value is not None else "conflict", "value": value,
                    "segments": [], "statements": said, "provenance": "cross_sheet", "subject": subject,
                    "rule": rule or ("R1.concrete_grade_by_level" if value is not None else "R2.same_attribute"),
                },
            }

        def columns(drawing: str, formal: str, members: list[str], count: int) -> dict:
            return {"kind": "column_instance", "drawing_id": drawing, "formal_number": formal, "members": members, "count": count}

        grade = [("84944", "01/33", "93FA3", "框架柱混凝土强度等级C40", "C40")]
        slab = {"kind": "marked_slab", "drawing_id": "6D8D4", "formal_number": "06/33", "members": ["BPB01"], "count": 1}
        withdrawn = cross(5, columns("57C41", "08/33", ["KZ-9"], 1), "material.concrete.grade", "C35", grade)
        withdrawn["value"] = {"publication_status": "withdrawn", "retired": True}
        index = FakeGroundIndex([row for row in ground_records() if row["fact_kind"] == "plan_doc"] + [
            cross(1, columns("57C41", "08/33", ["KZ-1", "KZ-2"], 12), "material.concrete.grade", "C40", grade),
            cross(2, columns("5A0B1", "09/33", ["KZ-3"], 4), "material.concrete.grade", "C40", grade),
            cross(3, slab, "durability.impermeability_grade", None, [
                ("84944", "01/33", "93FA4", "基础底板抗渗等级P6", "P6"), ("6D8D4", "06/33", "6B8DE", "底板抗渗等级P8", "P8"),
            ]),
            cross(4, slab, "mark", None, [("6D8D4", "06/33", "A8257", "BPB01", "BPB01")], rule="R2.local_conflict"),
            withdrawn,
        ])
        # The members' sheets 57C41 and 5A0B1 are not in the fixture's two-sheet catalog.
        evidence = review_executors(index)["review.drawing_evidence_for_plan"]

        def cross_cards(drawing_ids=("57C41", "5A0B1", "6D8D4"), **filters) -> tuple[dict, list[dict]]:
            result = evidence(
                {"inbox_entry_id": ENTRY_ID, "drawing_ids": list(drawing_ids), "filters": filters}, tool_context(index),
            )
            return result, [card for card in result["data"]["drawing_evidence"] if card.get("kind") == "cross_sheet_value"]

        result, (card,) = cross_cards(properties=["material.concrete.grade"])
        self.assertEqual(
            (card["value"], card["status"], card["source_formal_number"], card["provenance"], card["text"]),
            ("C40", "resolved", "01/33", "cross_sheet", "混凝土 C40（01/33）"),
        )
        self.assertEqual(card["subjects"], ["08/33 柱 KZ-1、KZ-2（共 12 根）", "09/33 柱 KZ-3（共 4 根）"])
        self.assertEqual(card["decision_eligibility_reasons"], ["cross_sheet_value"])
        self.assertEqual((card["fact_ref"], card["fact_count"]), (f"ground.cross-sheet-value:{1:032d}@1", 2))
        self.assertIn(card["fact_ref"], result["refs"]["facts"])
        self.assertEqual(
            (result["data"]["source_counts"]["cross_sheet_values_total"], result["data"]["source_counts"]["cross_sheet_values_filtered"]),
            (2, 1),
        )
        self.assertIn("跨图取值 1 条", result["summary"])
        self.assertTrue(any(note.startswith("contains_cross_sheet_items：kind 为 cross_sheet_value") for note in result["warnings"]))

        _, (conflict,) = cross_cards(properties=["durability.impermeability_grade"])
        self.assertEqual((conflict["status"], conflict["value"]), ("conflict", None))
        self.assertEqual([(item["drawing"], item["value"]) for item in conflict["statements"]], [("01/33", "P6"), ("06/33", "P8")])
        self.assertEqual(conflict["subjects"], ["06/33 编号板 BPB01"])
        # A value is listed with the drawing of its members, not with the drawing it was taken from.
        self.assertEqual(cross_cards(drawing_ids=["84944"])[1], [])
        self.assertEqual({tuple(card["subjects"]) for card in cross_cards(drawing_ids=["6D8D4"])[1]}, {("06/33 编号板 BPB01",)})
        self.assertEqual([item["value"] for item in cross_cards(object_classes=["column"])[1]], ["C40"])
        self.assertEqual(cross_cards(review_routes=["deterministic_match"])[1], [])


class UiStateTests(unittest.TestCase):
    @staticmethod
    def snapshot(version: str = "1.3.0", updated_at: str = "2026-11-10T00:00:00Z", **extra) -> dict:
        body = {
            "schema_version": version, "client_id": "client-1", "project_id": PROJECT_ID,
            "connected": True, "view_mode": "2d", "drawing_id": "6D8D4", "updated_at": updated_at,
        }
        body.update(extra)
        return body

    def overlay(self, **extra) -> dict:
        value = {
            "drawing_id": "6D8D4", "visible": True, "shown_finding_ids": ["rf-aaaaaaaaaaaa"],
            "active_finding_id": "rf-aaaaaaaaaaaa", "revealed_request_id": "display:s:turn-1:call-1",
        }
        value.update(extra)
        return value

    def test_versions_and_finding_overlay(self) -> None:
        cleaned = validate_ui_state(self.snapshot(finding_overlay=self.overlay()))
        self.assertEqual(cleaned["finding_overlay"], self.overlay())
        for version in ("1.0.0", "1.1.0", "1.2.0"):
            validate_ui_state(self.snapshot(version=version))
        self.assertIsNone(validate_ui_state(self.snapshot(finding_overlay=None))["finding_overlay"])
        with self.assertRaises(BridgeError):
            validate_ui_state(self.snapshot(version="1.4.0"))

    def test_finding_overlay_rejects_content_and_oversize(self) -> None:
        bad = (
            self.overlay(findings=[{"title": "x"}]),
            self.overlay(items=[]),
            self.overlay(extra=1),
            self.overlay(visible="yes"),
            self.overlay(shown_finding_ids=[f"rf-{index:012d}" for index in range(51)]),
            self.overlay(shown_finding_ids=[""]),
        )
        for overlay in bad:
            with self.assertRaises(BridgeError):
                validate_ui_state(self.snapshot(finding_overlay=overlay))

    def test_finding_overlay_carries_forward(self) -> None:
        registry = UiStateRegistry()
        registry.put(self.snapshot(finding_overlay=self.overlay()))
        registry.put(self.snapshot(version="1.2.0", updated_at="2026-11-10T00:00:01Z"))
        self.assertEqual(registry.get(PROJECT_ID)["finding_overlay"], self.overlay())
        registry.put(self.snapshot(updated_at="2026-11-10T00:00:02Z", finding_overlay=None))
        self.assertIsNone(registry.get(PROJECT_ID)["finding_overlay"])

    def test_reveal_findings_is_a_display_action(self) -> None:
        from cdm_ir.vnext.desktop_bridge.display import DISPLAY_ACTIONS

        self.assertIn("reveal_findings", DISPLAY_ACTIONS)


class HttpRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from cdm_ir.vnext.inbox import record_plan_intake_status, register_inbox_bytes
        from cdm_ir.vnext.runtime import ProjectLayout
        from cdm_ir.vnext.server import BridgeApp

        cls._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-review-http-")
        root = Path(cls._tmp.name)
        cls.outputs = build_outputs(root)
        cls.app = BridgeApp(outputs_dir=root / "outputs", runtime_dir=root / "runtime")
        cls.layout = ProjectLayout.at(cls.app.projects_root / PROJECT_ID)
        cls.layout.ensure_space()
        cls.layout.manifest.write_text(json.dumps({
            "project_ref": PROJECT_REF, "compiler_outputs_ref": str(cls.outputs),
        }), encoding="utf-8")
        plan = build_plan_docx()
        record = register_inbox_bytes(cls.layout, plan, filename="混凝土工程施工方案.docx", kind="reference")
        register_inbox_bytes(cls.layout, plan, filename="混凝土工程施工方案.docx", kind="reference")
        cls.entry_id = record["entry_id"]
        record_plan_intake_status(
            cls.layout, cls.entry_id, "failed", error="ValueError: /Users/someone/secret/plan.docx broken",
        )
        store = ReviewFindingsStore(cls.layout.review_findings, project_ref=PROJECT_REF)
        both = [
            {"drawing_id": "6D8D4", "drawing_title": TITLES["6D8D4"], "handles": ["6B8DC"],
             "boxes": [[100, 199, 190, 212]], "note": "筏板"},
            {"drawing_id": "84944", "drawing_title": TITLES["84944"], "handles": ["93FA3"],
             "boxes": [[2100, 100, 2200, 120]]},
        ]
        cls.cross_id = finding_id_for(PROJECT_REF, cls.entry_id, "跨图问题", both, "基础筏板")
        cls.notes_id = finding_id_for(PROJECT_REF, cls.entry_id, "总说明问题", both[1:], "框架柱")
        store.append([
            {"finding_id": cls.cross_id, "inbox_entry_id": cls.entry_id, "severity": "high",
             "category": "drawing_conflict", "title": "跨图问题", "label": "跨图",
             "plan_anchor": {"quote": "基础筏板", "section": "3.1混凝土质量要求"},
             "plan_title": "混凝土工程施工方案", "evidence": both},
            {"finding_id": cls.notes_id, "inbox_entry_id": cls.entry_id, "severity": "low",
             "category": "needs_confirmation", "title": "总说明问题",
             "plan_anchor": {"quote": "框架柱"}, "evidence": both[1:]},
        ])
        store.withdraw([cls.notes_id])

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def get(self, path: str, query: dict | None = None) -> dict:
        status, payload, content_type = self.app.dispatch(
            "GET", path, {key: [value] for key, value in (query or {}).items()}, None,
        )
        self.assertEqual((status, content_type), (200, "application/json"))
        self.assertTrue(payload["ok"])
        return payload["result"]

    def test_findings_route_filters_boxes_by_drawing(self) -> None:
        result = self.get(f"/api/v1/projects/{PROJECT_ID}/review/findings", {"drawing_id": "6D8D4"})
        self.assertEqual((result["project_id"], result["drawing_id"]), (PROJECT_ID, "6D8D4"))
        self.assertEqual([row["finding_id"] for row in result["findings"]], [self.cross_id])
        row = result["findings"][0]
        self.assertLessEqual(SPEC_ITEM_KEYS | {"inbox_entry_id", "recorded_at", "status", "evidence"}, set(row))
        self.assertEqual(row["boxes"], [[100.0, 199.0, 190.0, 212.0]])
        self.assertEqual([item["drawing_id"] for item in row["evidence"]], ["6D8D4"])
        self.assertEqual(
            set(row["evidence"][0]),
            {
                "drawing_id", "drawing_number", "drawing_title", "handles", "fact_refs",
                "object_refs", "components", "note", "boxes",
            },
        )
        self.assertEqual(row["evidence"][0]["drawing_number"], "06/33")

    def test_findings_route_accepts_formal_drawing_number(self) -> None:
        result = self.get(f"/api/v1/projects/{PROJECT_ID}/review/findings", {"drawing_id": "01/33"})
        self.assertEqual(result["drawing_id"], "84944")
        self.assertEqual(result["findings"][0]["boxes"], [[2100.0, 100.0, 2200.0, 120.0]])

    def test_findings_route_status_and_all_drawings(self) -> None:
        everything = self.get(f"/api/v1/projects/{PROJECT_ID}/review/findings")
        self.assertIsNone(everything["drawing_id"])
        self.assertEqual(len(everything["findings"][0]["evidence"]), 2)
        withdrawn = self.get(f"/api/v1/projects/{PROJECT_ID}/review/findings", {"status": "withdrawn"})
        self.assertEqual([row["finding_id"] for row in withdrawn["findings"]], [self.notes_id])
        both = self.get(f"/api/v1/projects/{PROJECT_ID}/review/findings", {"status": "all"})
        self.assertEqual(len(both["findings"]), 2)
        with self.assertRaises(BridgeError):
            self.app.dispatch("GET", f"/api/v1/projects/{PROJECT_ID}/review/findings", {"status": ["bad"]}, None)

    def test_unknown_project_is_empty_and_untouched(self) -> None:
        result = self.get("/api/v1/projects/ghost/review/findings")
        self.assertEqual(result["findings"], [])
        self.assertFalse((self.app.projects_root / "ghost").exists())

    def test_documents_route_matches_tool_data(self) -> None:
        result = self.get(f"/api/v1/projects/{PROJECT_ID}/documents")
        self.assertEqual(set(result), {"plans", "drawing_set", "counts"})
        self.assertEqual(result["counts"], {"plans": 1, "ingested": 0})
        plan = result["plans"][0]
        self.assertEqual(plan["inbox_entry_id"], self.entry_id)
        self.assertEqual(plan["intake_status"], "failed")
        self.assertEqual(plan["intake_error"], "ValueError: plan.docx broken")
        self.assertFalse(plan["images_transcribed"])
        self.assertEqual(result["drawing_set"]["sheet_count"], 2)

    def test_plan_search_route_reads_the_plan_text(self) -> None:
        from cdm_ir.capabilities.plan_tools import LayoutPlanInbox
        from cdm_ir.ground.index import GroundIndex, update_ground_index

        with tempfile.TemporaryDirectory(prefix="cdm-ir-plan-search-route-") as tmp:
            ground, database = Path(tmp) / "facts.jsonl", Path(tmp) / "index.sqlite"
            ground.write_text("", encoding="utf-8")
            update_ground_index(ground, database)
            runtime = SimpleNamespace(
                layout=SimpleNamespace(ground_index=database),
                project_ref=PROJECT_REF,
                ground_index=lambda: GroundIndex(database),
                plan_inbox=lambda: LayoutPlanInbox(self.layout),
            )
            original = self.app.hub.runtime
            self.app.hub.runtime = lambda project_id, **_kwargs: runtime
            try:
                status, payload, _content_type = self.app.dispatch(
                    "POST", f"/api/v1/projects/{PROJECT_ID}/plans/search", {},
                    {"text": "抗渗等级", "inbox_entry_id": self.entry_id},
                )
            finally:
                self.app.hub.runtime = original
        self.assertEqual(status, 200)
        result = payload["result"]
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["data"]["match_counts"], {"param": 0, "body": 1})
        hit = result["data"]["hits"][0]
        self.assertEqual((hit["match"], hit["section_path"]), ("body", "3.1"))
        self.assertIn("抗渗等级P6", hit["quote"])

    def test_capabilities_without_project_id(self) -> None:
        rows = self.get("/api/v1/capabilities")
        by_id = {row["id"]: row for row in rows}
        for capability_id in NEW_TOOL_IDS:
            self.assertEqual(by_id[capability_id]["disposition"], "llm")
        self.assertEqual(by_id["review.findings.record"]["concurrency"], "exclusive")
        self.assertEqual(by_id["plan.locate"]["concurrency"], "parallel")

    def test_background_plan_intake_records_outcomes(self) -> None:
        from cdm_ir.harness.contracts import StopReason
        from cdm_ir.vnext.inbox import read_plan_intake_statuses

        outcomes = iter([
            RuntimeError("boom"),
            SimpleNamespace(stop_reason=StopReason.TOOL_FAILED, answer="解析失败"),
            SimpleNamespace(stop_reason=StopReason.COMPLETED, answer=""),
        ])

        def run_plan_intake(**_kwargs):
            outcome = next(outcomes)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        runtime = SimpleNamespace(layout=self.layout, run_plan_intake=run_plan_intake)
        original = self.app.hub.runtime
        self.app.hub.runtime = lambda project_id, **_kwargs: runtime
        entry = "inbox:reference:intake0000000000"
        try:
            with self.assertLogs("cdm_ir.vnext.server", level="ERROR"):
                self.app._run_plan_intake_safe(PROJECT_ID, entry)
            row = read_plan_intake_statuses(self.layout)[entry]
            self.assertEqual(row["status"], "failed")
            self.assertIn("RuntimeError: boom", row["error"])
            with self.assertLogs("cdm_ir.vnext.server", level="WARNING"):
                self.app._run_plan_intake_safe(PROJECT_ID, entry)
            row = read_plan_intake_statuses(self.layout)[entry]
            self.assertEqual((row["status"], row["error"]), ("failed", "stop_reason=tool_failed: 解析失败"))
            self.app._run_plan_intake_safe(PROJECT_ID, entry)
            self.assertEqual(read_plan_intake_statuses(self.layout)[entry]["status"], "completed")
        finally:
            self.app.hub.runtime = original


class CapabilitiesDumpTests(unittest.TestCase):
    def test_dump_lists_new_tools_with_concurrency(self) -> None:
        dump = json.loads(
            (REPO_ROOT / "desktop" / "dsh" / "fixtures" / "capabilities.dump.json").read_text(encoding="utf-8")
        )["result"]
        rows = {row["capability_id"]: row for row in dump}
        for capability_id in NEW_TOOL_IDS:
            self.assertEqual(rows[capability_id]["disposition"], "llm", capability_id)
            self.assertTrue(rows[capability_id]["l2_hint"], capability_id)
        self.assertEqual(rows["ui.reveal_findings"]["concurrency"], "exclusive")
        self.assertEqual(rows["ui.catalog.documents"]["concurrency"], "parallel")


REAL_OUTPUTS = REPO_ROOT / "outputs" / "official-structure"


@unittest.skipUnless(
    (REAL_OUTPUTS / "presenter-view" / "sheets" / "6D8D4" / "entities.jsonl").is_file(),
    "real official-structure outputs are not present",
)
class RealOutputsReadOnlyTests(unittest.TestCase):
    def test_6b8dc_box_and_formal_number(self) -> None:
        resolution = resolve_handle_boxes(REAL_OUTPUTS, "6D8D4", ["6B8DC"])
        box = resolution.boxes["6B8DC"]
        for got, want in zip(box, (45277.4695, 149649.8138, 45348.2283, 149656.8335)):
            self.assertAlmostEqual(got, want, places=3)
        self.assertEqual(resolve_drawing_id(drawing_catalog(REAL_OUTPUTS), "06/33"), "6D8D4")


if __name__ == "__main__":
    unittest.main()
