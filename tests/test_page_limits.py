"""分页上限与单次结果预算测试（unittest，全部用临时目录，不碰真实 .runtime / outputs）。

覆盖：方案/审查/问题库工具在上限内的整页如实报告，翻过末尾的页如实报 empty 与总数；
运行时按 counts.returned 与宿主显示字节数（DSH 渲染：摘要 + 缩进 2 的 JSON）核对信封，
超预算时整页返回并加 result_over_budget 警告（不截断），宿主会只显示头尾时如实说明，
建议只提对本次调用有用的参数；fail 策略与模型不读的工具仍按紧凑 JSON 计；引用镜像不计条数；
审查卡片只留声明本身、不能直接判定的原因和引用位置，空字段不返回；图纸侧工具 limit 超上限时
按上限返回，警告只在确有未返回内容时才提示翻页或换条件；ground.query / ground.expand 的
fact_refs 超上限时只查前 N 个并如实说明，截断的 title 标 title_clipped；对象浏览与图纸候选发布
只列出本次返回的引用并给出总数；limit 0 仍被拒绝。全部经真实 ToolRuntime 调用。真实项目在时，
另在其临时副本上核对每个分页工具的每一页（含覆盖明细）按宿主显示都在预算内，不能直接判定的
卡片都写明原因且与 review_routes 过滤一致。

运行::
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import io
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from docx import Document

from cdm_ir.capabilities.catalog import APPROVED_GROUND_WRITERS
from cdm_ir.capabilities.drawing_scope import DRAWING_IDS_MAX
from cdm_ir.capabilities.envelope import (
    VIEW_BROWSE_LIMIT,
    empty_counts,
    empty_refs,
    fact_card,
    from_executor_payload,
    from_runtime_denied,
    host_rendered_bytes,
    host_rendered_text,
    result_size_recovery,
    size_narrowing_advice,
    wrap_error,
    wrap_ok,
)
from cdm_ir.capabilities.ground_writer import CapabilityGroundWriter
from cdm_ir.capabilities.intake_tools import NullIntakeCatalogPort
from cdm_ir.capabilities.models import GroundedAction, ResultSizePolicy
from cdm_ir.capabilities.paging import HOST_INLINE_BYTES, INLINE_BUDGET, page_policy
from cdm_ir.capabilities.registry import CapabilityRegistry
from cdm_ir.capabilities.review_tools import (
    MAX_COVERAGE_DETAILS,
    MAX_RELATED_PLAN_CLAIMS,
    RAW_TEXT_MAX,
    _drawing_card,
    _finding_card,
)
from cdm_ir.capabilities.runtime import ToolRuntime, ToolRuntimeDenied
from cdm_ir.capabilities.structure_specialist_ground import LISTED_FACT_REFS
from cdm_ir.disciplines.structure.extractors.contracts import (
    make_candidate,
    make_source,
    make_subject,
)
from cdm_ir.ground import GroundStore
from cdm_ir.harness.admission import EMITTED_REF_LIMIT, extract_emitted_fact_refs
from cdm_ir.kernel import RecordScope
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox
from cdm_ir.review.evidence_boxes import drawing_catalog
from cdm_ir.review.findings_store import ReviewFindingsStore
from cdm_ir.review.full_audit import full_plan_review
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint
from cdm_ir.vnext.ports import build_capability_registry
from cdm_ir.vnext.runtime import ProjectRuntime

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_PROJECT = REPO_ROOT / ".runtime" / "desktop-projects" / "official-structure"
REAL_OUTPUTS = REPO_ROOT / "outputs" / "official-structure"
# Real drawings: the general notes and the foundation sheets carry most review findings; the column
# schedules most long notes holding 说明.
REAL_REVIEW_DRAWINGS = ["01/33", "03/33", "04/33", "05/33", "06/33"]
REAL_NOTE_DRAWINGS = ["12/33", "13/33", "11/33", "30/33"]
PROJECT_REF = "project:demo"
ENTRY_ID = "inbox:reference:0123456789abcdef"
DRAWING = "6D8D4"
# capability_id: (arguments asking for exactly one page at the cap, card list under data, cap)
FULL_PAGES = {
    "plan.read": ({"inbox_entry_id": ENTRY_ID, "limit": 50}, "chunks", 50),
    "plan.list": ({"limit": 20}, "documents", 20),
    "plan.search": ({"text": "C35", "limit": 20}, "hits", 20),
    "plan.locate": (
        {"inbox_entry_id": ENTRY_ID, "drawing_ids": [DRAWING], "query": "筏板 C35", "limit": 20}, "candidates", 20,
    ),
    "review.drawing_evidence_for_plan": (
        {"inbox_entry_id": ENTRY_ID, "drawing_ids": [DRAWING], "filters": {"limit": 20}}, "drawing_evidence", 20,
    ),
    "review.full_plan_against_drawings": (
        {"inbox_entry_id": ENTRY_ID, "drawing_ids": [DRAWING], "filters": {"limit": 20}}, "findings", 20,
    ),
    "review.findings.list": ({"limit": 50}, "findings", 50),
}
DRAWING_PAGE_CAPS = {
    "ground.query": 50,
    "ground.search_text": 20,
    "extract.region_extractor": 40,
    "extract.annotation_object_end": 40,
    "extract.pingfa_beam_mark": 40,
    "extract.column_schedule_table": 40,
    "extract.door_window_schedule_extractor": 40,
    "extract.section_index_reconcile": 40,
    "ui.selection.resolve": 50,
}
UNPAGED = ("ground.query", "ground.search_text", "ui.selection.resolve")
# Over the cap with a next page; the same warning without "；继续翻页…" on a last page.
NEXT_PAGE = "limit 80 超过每页上限 40，已调整为 40；继续翻页请用 page = 2。"
LAST_PAGE = "limit 80 超过每页上限 40，已调整为 40。"
PAGED_DRAWING_TOOLS = {
    "extract.region_extractor": {"drawing_id": "S1"},
    "extract.annotation_object_end": {"drawing_ids": ["S1"]},
    "extract.pingfa_beam_mark": {"drawing_ids": ["S1"]},
    "extract.door_window_schedule_extractor": {"drawing_ids": ["S1"]},
}
# capability_id: (arguments without limit, card list under data or None, the warning for limit 80)
OVER_LIMIT_CALLS = {
    "ground.query": (
        {"text": "KL", "drawing_ids": [DRAWING]}, "facts",
        "limit 80 超过上限 50，已调整为 50；还有结果未返回，请用更具体的 text 再查。",
    ),
    "ground.search_text": (
        {"text": "KL", "drawing_ids": [DRAWING]}, "facts",
        "limit 80 超过上限 20，已调整为 20；还有命中未返回，请换更具体的 text 再查。",
    ),
    **{capability_id: (arguments, "items", NEXT_PAGE) for capability_id, arguments in PAGED_DRAWING_TOOLS.items()},
    "ui.selection.resolve": ({"handle": "6B8DC"}, None, "limit 80 超过上限 50，已调整为 50。"),
}
OVER_BUDGET = re.compile(
    r"result_over_budget：本次结果(?:返回 (?P<items>\d+) 条（单次上限 (?P<max_items>\d+) 条）)?、?"
    r"(?:(?P<measure>按宿主显示共|共) (?P<bytes>\d+) 字节（单次预算 (?P<max_bytes>\d+) 字节）)?"
    r"，超出该工具的单次结果预算；(?:"
    r"(?P<whole>本次内容已全部返回，未截断。)(?:需要更小的结果时请(?P<advice>.+)。)?"
    r"|(?P<spilled>超过宿主单次 50000 字节的显示上限，宿主只显示开头和结尾各约 25 KB，中间部分不在你的上下文里。)"
    r"(?:要完整看到请(?P<spill_advice>.+)。)?)"
)
# Model-facing review cards: what a drawing fact / scheme claim states and where to cite it.
DRAWING_CARD_KEYS = {
    "fact_ref", "property", "subject", "scope", "operator", "value", "unit", "modality",
    "raw_text", "raw_text_clipped", "clause_text", "clause_text_clipped", "confidence",
    "unresolved", "decision_eligibility_reasons", "source",
}
DRAWING_SOURCE_KEYS = {"drawing_number", "formal_drawing_number", "drawing_title", "handle"}
CLAIM_CARD_KEYS = {
    "fact_ref", "property", "operator", "value", "unit", "modality", "raw_text",
    "raw_text_clipped", "paragraph_id", "section_path",
}
FINDING_CARD_KEYS = {
    "finding_id", "classification", "priority", "property", "subject", "scope", "reason_codes",
    "needs_model_review", "governance", "provisional_classification", "model_verdict_required",
    "plan_claim", "drawing_fact", "related_plan_claim_count", "related_plan_claims",
    "related_drawing_count", "related_drawing_fact_refs", "related_drawing_candidate_ids",
    "quantification",
}
COVERAGE_DETAIL_KEYS = {
    "extractor_id", "drawing_id", "region_id", "status", "candidate_count", "unresolved_count",
}
EVIDENCE_FILTERS = ("properties", "object_classes", "review_routes")
INTERNAL_MARKS = (
    '"locator"', '"source_refs"', '"bbox"', '"candidate_id"', '"extractor_id"', '"review_metadata"',
    '"drawing_id"', "sheet:", "frame:",
)


def run(
    registry,
    capability_id: str,
    parameters: dict,
    *,
    store: GroundStore | None = None,
    allowed: tuple[str, ...] = (),
    project_ref: str = PROJECT_REF,
) -> dict:
    """One call through ToolRuntime; Ground writers get a writer on ``store`` as the tool port gives them."""

    spec, _executor = registry.resolve(capability_id, "1.0.0")
    digest = hashlib.sha256(capability_id.encode("utf-8")).hexdigest()
    action = GroundedAction(
        action_id=f"test:{capability_id}",
        goal="page limit test",
        capability_id=capability_id,
        capability_version=spec.version,
        parameters=parameters,
        scope=RecordScope(project_ref=project_ref),
        allowed_fact_refs=("desktop:empty-context", *allowed),
        allowed_object_types=(),
        allowed_properties=(),
        required_validators=spec.validators,
        skill_ref="constitution.grounded",
        skill_content_hash=digest,
        context_snapshot_hash=digest,
        schema_content_hashes=(digest,),
        model_version_hash=digest,
        session_ref="desktop:s1",
    )
    context = None
    if store is not None and capability_id in APPROVED_GROUND_WRITERS:
        context = dataclasses.replace(
            ToolRuntime._context_from_action(spec, action),
            writer=CapabilityGroundWriter(store, spec),
        )
    runtime = ToolRuntime(registry, approved_ground_writers=APPROVED_GROUND_WRITERS)
    return runtime.execute(action, context).output


def record(record_id: str, fact_kind: str, value: dict, *, drawing: str | None = None) -> dict:
    scope = {"project_ref": PROJECT_REF}
    if drawing:
        scope["drawing_ref"] = drawing
    return {
        "record_id": record_id,
        "stable_key": record_id.rsplit("@", 1)[0],
        "revision": 1,
        "fact_kind": fact_kind,
        "producer": "test",
        "scope": scope,
        "value": value,
    }


def drawing_candidate(i: int) -> dict:
    """A published drawing candidate that meets the extraction contract the review tools enforce."""

    record_id = f"ground.structure-extraction-candidate:{i:032d}@1"
    candidate = make_candidate(
        "structure_test",
        record_kind="property",
        subject=make_subject("slab", object_mark=f"B{i}"),
        property_name="material.concrete.grade",
        value="C35",
        raw_text=f"{i}. 筏板B{i}混凝土等级C35",
        source=make_source(
            drawing_id=f"sheet:{DRAWING}",
            drawing_number=DRAWING,
            drawing_title="水池处筏板基础底板配筋图",
            source_refs=[record_id],
            handle=f"{0xA000 + i:X}",
            bbox=[i * 10, 0, i * 10 + 8, 5],
        ),
    )
    return record(
        record_id, "structure_extraction_candidate",
        {"candidate": candidate, "publication_status": "active"}, drawing=DRAWING,
    )


def plan_claim(i: int) -> dict:
    """A scheme claim no drawing candidate matches, so each one becomes its own finding."""

    record_id = f"ground.plan-structure-claim:{i:032d}@1"
    candidate = make_candidate(
        "plan_structure_claims",
        record_kind="claim",
        subject=make_subject("column", object_mark=f"KZ{i}"),
        property_name="material.concrete.grade",
        value="C40",
        raw_text=f"KZ{i} 混凝土强度等级C40",
        source=make_source(section="3", source_refs=[record_id]),
    )
    return record(record_id, "plan_structure_claim", {"inbox_entry_id": ENTRY_ID, "candidate": candidate})


def plan_doc(i: int) -> dict:
    return record(f"ground.plan-doc:{i:032d}@1", "plan_doc", {
        "inbox_entry_id": ENTRY_ID if i == 0 else f"inbox:reference:{i:016x}",
        "title": f"施工方案{i}",
    })


def plan_param(i: int) -> dict:
    return record(f"ground.plan-param:{i:032d}@1", "plan_param", {
        "inbox_entry_id": ENTRY_ID,
        "param_type": "concrete_grade",
        "member_id_norm": f"KZ{i}",
        "quote": f"KZ{i} 混凝土强度等级C35",
        "section_path": "3",
    })


def text_fact(i: int) -> dict:
    return record(
        f"ground.cad-text:{i:032d}@1", "cad_text",
        {"text": f"KL{i} 300x600", "bbox": [i, 0, i + 1, 1]}, drawing=DRAWING,
    )


def finding(i: int) -> dict:
    return {
        "finding_id": f"rf-{i:012x}",
        "severity": "medium",
        "category": "needs_confirmation",
        "title": f"筏板B{i}强度等级需核对",
        "inbox_entry_id": ENTRY_ID,
        "plan_anchor": {"quote": f"第{i}条：筏板B{i}混凝土强度等级C35"},
        "evidence": [{"drawing_id": DRAWING, "handles": [f"{0xA000 + i:X}"]}],
    }


def empty_members(value, path: str = "$") -> list[str]:
    """Paths of null, empty-string, empty-list and empty-object members at any depth."""

    if isinstance(value, dict):
        found = []
        for key, child in value.items():
            if child is None or child in ("", [], {}):
                found.append(f"{path}.{key}")
            found.extend(empty_members(child, f"{path}.{key}"))
        return found
    if isinstance(value, list):
        return [item for i, child in enumerate(value) for item in empty_members(child, f"{path}[{i}]")]
    return []


def plan_inbox(paragraphs: int) -> MemoryPlanInbox:
    document = Document()
    document.add_heading("混凝土工程施工方案", 0)
    document.add_heading("3 混凝土施工", 1)
    for i in range(paragraphs):
        document.add_paragraph(f"第{i}条：筏板B{i}混凝土强度等级C35，浇筑后覆盖养护不少于14天。")
    buffer = io.BytesIO()
    document.save(buffer)
    data = buffer.getvalue()
    return MemoryPlanInbox([InboxDocument(
        entry_id=ENTRY_ID,
        stored_name="file.docx",
        title="混凝土工程施工方案",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        sha256=hashlib.sha256(data).hexdigest(),
        bytes=len(data),
        original_name="混凝土工程施工方案.docx",
        suffix=".docx",
        data=data,
        received_at="2026-11-10T00:00:00+00:00",
    )])


class RecordIndex:
    """GroundIndex stand-in over fixed records: get / get_many / query / substring search."""

    def __init__(self, records: list[dict]) -> None:
        self.records = {row["record_id"]: row for row in records}

    def get(self, record_id: str):
        row = self.records.get(record_id)
        return json.loads(json.dumps(row)) if row is not None else None

    def get_many(self, record_ids):
        return [self.get(item) for item in record_ids]

    def query(self, *, fact_kinds=(), project_ref=None, limit=100, **_filters):
        rows = [
            self.get(key) for key, row in self.records.items()
            if (not fact_kinds or row["fact_kind"] in fact_kinds)
            and (project_ref is None or row["scope"].get("project_ref") == project_ref)
        ]
        return rows[:limit]

    def search(self, text, *, limit=20, **_scope):
        hits = [row for row in self.records.values() if text in str(row["value"].get("text") or "")]
        return [
            {"record_id": row["record_id"], "fact_kind": row["fact_kind"], "title": row["value"]["text"]}
            for row in hits[:limit]
        ]


class IntakePort(NullIntakeCatalogPort):
    """One sheet S1 carrying ``count`` working regions, annotations and door/window schedule rows."""

    available = True

    def __init__(self, count: int) -> None:
        self.count = count

    def list_sheets(self):
        return {"project_id": "demo", "sheets": [{"drawing_id": "S1"}]}

    def list_regions(self, drawing_id):
        regions = [{"region_id": f"R{i:02d}"} for i in range(self.count)]
        return {"project_id": "demo", "drawing_id": drawing_id, "regions": regions}

    def region_header(self, drawing_id, region_id):
        x = int(region_id[1:]) * 100.0
        return {"world_xyxy": [x, 0.0, x + 90.0, 50.0], "unit": "mm"}

    def annotation_rows(self):
        annotations = [
            {"annotation_id": f"a{i}", "kind": "text", "value": f"KL{i}"} for i in range(self.count)
        ]
        return [{"drawing_number": "S1", "annotations": annotations}]

    def door_window_schedule_rows(self):
        candidates = [
            {"mark": f"M{i:02d}", "identity": {"width_mm": 900, "height_mm": 2100}}
            for i in range(self.count)
        ]
        return [{"drawing_number": "S1", "candidates": candidates}]

    def structure_specialist_projection(self):
        candidates = [drawing_candidate(i)["value"]["candidate"] for i in range(self.count)]
        return {"revision_hash": "projection-test", "candidates": candidates, "coverages": []}


class DisplayPort:
    def get_state(self, project_id):
        return {"project_id": project_id}


class FullPageTests(unittest.TestCase):
    """Every source holds more than one page, so each call is served exactly one full page."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-pages-")
        findings = ReviewFindingsStore(
            Path(self._tmp.name) / "review" / "findings.jsonl", project_ref=PROJECT_REF,
        )
        findings.append([finding(i) for i in range(55)])
        index = RecordIndex(
            [plan_doc(i) for i in range(25)]
            + [plan_param(i) for i in range(25)]
            + [plan_claim(i) for i in range(25)]
            + [drawing_candidate(i) for i in range(60)]
        )
        self.registry = build_capability_registry(
            index, plan_inbox=plan_inbox(60), findings_store=findings,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_a_full_page_is_reported_whole(self) -> None:
        for capability_id, (parameters, key, cap) in FULL_PAGES.items():
            with self.subTest(capability_id):
                output = run(self.registry, capability_id, parameters)
                self.assertEqual(len(output["data"][key]), cap)
                self.assertEqual(output["counts"]["returned"], cap)
                self.assertTrue(output["counts"]["truncated"])
                self.assertNotIn("result_size_truncated", output["warnings"])
                self.assertFalse([item for item in output["warnings"] if "result_over_budget" in item])
                spec, _executor = self.registry.resolve(capability_id, "1.0.0")
                self.assertGreaterEqual(spec.result_size_policy.max_items, cap)

    def test_review_pages_point_on_only_while_more_remain(self) -> None:
        for capability_id, cap, counted in (
            ("review.drawing_evidence_for_plan", 20, "筛选后 {} 条"),
            ("review.full_plan_against_drawings", 20, "共 {} 条"),
        ):
            with self.subTest(capability_id):
                first = run(self.registry, capability_id, {
                    "inbox_entry_id": ENTRY_ID, "drawing_ids": [DRAWING], "filters": {"limit": 80},
                })
                total = first["counts"]["total"]
                self.assertGreater(total, cap)
                self.assertIn(
                    f"filters.limit 80 超过每页上限 {cap}，已调整为 {cap}；继续翻页请用 filters.offset = {cap}。",
                    first["warnings"],
                )
                last = run(self.registry, capability_id, {
                    "inbox_entry_id": ENTRY_ID, "drawing_ids": [DRAWING],
                    "filters": {"limit": 80, "offset": total - 1},
                })
                self.assertEqual(last["counts"]["returned"], 1)
                self.assertFalse(last["counts"]["truncated"])
                self.assertIn(f"filters.limit 80 超过每页上限 {cap}，已调整为 {cap}。", last["warnings"])
                self.assertNotIn("继续翻页", " ".join(last["warnings"]))
                beyond = run(self.registry, capability_id, {
                    "inbox_entry_id": ENTRY_ID, "drawing_ids": [DRAWING], "filters": {"offset": total + 5},
                })
                self.assertEqual(beyond["status"], "empty")
                self.assertEqual(beyond["counts"], {"returned": 0, "truncated": False, "total": total})
                self.assertIn(counted.format(total), beyond["summary"])
                self.assertTrue(
                    beyond["summary"].endswith(f"filters.offset {total + 5} 已超出末尾，本轮没有内容。"),
                    beyond["summary"],
                )

    def test_plan_read_points_on_only_while_more_remain(self) -> None:
        first = run(self.registry, "plan.read", {"inbox_entry_id": ENTRY_ID, "limit": 80})
        total = first["counts"]["total"]
        self.assertGreater(total, 50)
        self.assertIn("limit 80 超过每页上限 50，已调整为 50；继续读请用 offset = 50。", first["warnings"])
        last = run(self.registry, "plan.read", {"inbox_entry_id": ENTRY_ID, "limit": 80, "offset": 50})
        self.assertEqual(last["status"], "ok")
        self.assertEqual(last["counts"], {"returned": total - 50, "truncated": False, "total": total})
        self.assertIsNone(last["data"]["page"]["next_offset"])
        self.assertIn("limit 80 超过每页上限 50，已调整为 50。", last["warnings"])
        self.assertNotIn("继续读", " ".join(last["warnings"]))
        beyond = run(self.registry, "plan.read", {"inbox_entry_id": ENTRY_ID, "offset": total + 5})
        self.assertEqual(beyond["status"], "empty")
        self.assertEqual(beyond["counts"], {"returned": 0, "truncated": False, "total": total})
        self.assertTrue(
            beyond["summary"].endswith(f"共 {total} 个文本段，offset {total + 5} 已超出末尾，本轮没有内容。"),
            beyond["summary"],
        )

    def test_pages_carry_slim_cards_only(self) -> None:
        evidence = run(self.registry, "review.drawing_evidence_for_plan", {
            "inbox_entry_id": ENTRY_ID, "drawing_ids": [DRAWING], "filters": {"limit": 20},
        })
        review = run(self.registry, "review.full_plan_against_drawings", {
            "inbox_entry_id": ENTRY_ID, "drawing_ids": [DRAWING], "filters": {"limit": 20},
        })
        read = run(self.registry, "plan.read", {"inbox_entry_id": ENTRY_ID, "limit": 50})
        for card in evidence["data"]["drawing_evidence"]:
            self.assertLessEqual(set(card), DRAWING_CARD_KEYS)
            self.assertEqual(set(card["source"]), {"drawing_number", "drawing_title", "handle"})
        self.assertFalse({"finding_ids", "model_review_queue", "model_verdict_queue"} & set(review["data"]))
        for card in review["data"]["findings"]:
            self.assertLessEqual(set(card), FINDING_CARD_KEYS)
            self.assertLessEqual(set(card.get("plan_claim") or {}), CLAIM_CARD_KEYS)
            self.assertLessEqual(set(card.get("drawing_fact") or {}), DRAWING_CARD_KEYS)
        for cards in (evidence["data"]["drawing_evidence"], review["data"]["findings"]):
            self.assertEqual(empty_members(cards), [])
            text = json.dumps(cards, ensure_ascii=False)
            for mark in INTERNAL_MARKS:
                self.assertNotIn(mark, text)
        self.assertNotIn("items", read["data"])
        self.assertEqual(len(read["data"]["chunks"]), 50)
        self.assertFalse([chunk for chunk in read["data"]["chunks"] if "anchor_text" in chunk])


class ResultSizePolicyTests(unittest.TestCase):
    """ToolRuntime.execute against a capability's size budget, with a stub executor."""

    CAPABILITY = "review.drawing_evidence_for_plan"
    PARAMETERS = {"inbox_entry_id": ENTRY_ID, "drawing_ids": [DRAWING], "filters": {"limit": 20}}

    def setUp(self) -> None:
        self.spec, _executor = build_capability_registry(RecordIndex([])).resolve(self.CAPABILITY, "1.0.0")

    def execute(
        self, result, policy: ResultSizePolicy, *, plain: bool = False, disposition: str = "llm",
    ) -> dict:
        changes: dict = {"result_size_policy": policy}
        if plain:
            changes["output_schema"] = {"$schema": self.spec.output_schema["$schema"], "type": "object"}
        registry = CapabilityRegistry()
        registry.register(
            dataclasses.replace(self.spec, **changes),
            lambda parameters, context: copy.deepcopy(result),
            disposition=disposition,
        )
        return run(registry, self.CAPABILITY, self.PARAMETERS)

    def page(self, returned: int, *, mirrors: int = 0, text: str = "筏板混凝土等级C35") -> dict:
        refs = empty_refs()
        refs["facts"] = [f"ground.test:{i:04d}@1" for i in range(max(returned, mirrors))]
        cards = [{"fact_ref": ref, "raw_text": text} for ref in refs["facts"][:returned]]
        return wrap_ok(
            self.CAPABILITY, f"图纸证据 {returned} 条。", {"drawing_evidence": cards},
            counts=empty_counts(total=returned + 10, returned=returned, truncated=True),
            refs=refs,
        )

    def over_budget(self, output: dict) -> re.Match:
        flagged = [item for item in output["warnings"] if item.startswith("result_over_budget")]
        self.assertEqual(len(flagged), 1, output["warnings"])
        self.assertIs(flagged[0], output["warnings"][-1])
        match = OVER_BUDGET.fullmatch(flagged[0])
        self.assertIsNotNone(match, flagged[0])
        if match["bytes"] is not None:
            body = {**output, "warnings": output["warnings"][:-1]}
            self.assertEqual(match["measure"], "按宿主显示共")
            self.assertEqual(int(match["bytes"]), host_rendered_bytes(body))
        self.assertEqual(match["spilled"] is not None, host_rendered_bytes(output) > HOST_INLINE_BYTES)
        return match

    def test_a_page_within_budget_passes_untouched_whatever_its_ref_mirrors_hold(self) -> None:
        envelope = self.page(20, mirrors=60)
        self.assertGreater(len(envelope["emitted_fact_refs"]), 20)
        output = self.execute(envelope, page_policy(20, 65536))
        self.assertEqual(output, envelope)

    def test_a_page_over_its_item_budget_is_returned_whole_and_flagged(self) -> None:
        envelope = self.page(30)
        output = self.execute(envelope, page_policy(20, 65536))
        self.assertEqual(output["data"], envelope["data"])
        self.assertEqual((output["status"], output["counts"]), (envelope["status"], envelope["counts"]))
        self.assertEqual(output["refs"], envelope["refs"])
        self.assertEqual(
            output["warnings"][-1],
            "result_over_budget：本次结果返回 30 条（单次上限 20 条），超出该工具的单次结果预算；"
            "本次内容已全部返回，未截断。需要更小的结果时请用更小的 filters.limit 分页读取。",
        )

    def test_a_page_over_its_byte_budget_is_returned_whole_and_flagged(self) -> None:
        envelope = self.page(10, text="筏板混凝土等级C35" * 40)
        output = self.execute(envelope, page_policy(20, 4096))
        self.assertEqual((output["data"], output["counts"]), (envelope["data"], envelope["counts"]))
        match = self.over_budget(output)
        self.assertIsNone(match["items"])
        self.assertGreater(int(match["bytes"]), 4096)
        self.assertIsNotNone(match["whole"])
        self.assertEqual((match["max_bytes"], match["advice"]), ("4096", "用更小的 filters.limit 分页读取"))

        both = self.over_budget(self.execute(self.page(30, text="筏板混凝土等级C35" * 40), page_policy(20, 4096)))
        self.assertEqual(
            (match[0] != both[0], both["items"], both["max_items"], both["max_bytes"]), (True, "30", "20", "4096"),
        )

    def test_bytes_are_counted_as_the_host_renders_them(self) -> None:
        envelope = self.page(20)
        compact = len(json.dumps(envelope, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        rendered = host_rendered_bytes(envelope)
        self.assertGreater(rendered, compact)
        self.assertEqual(self.execute(envelope, page_policy(20, rendered)), envelope)
        match = self.over_budget(self.execute(envelope, page_policy(20, rendered - 1)))
        self.assertEqual((int(match["bytes"]), match["max_bytes"]), (rendered, str(rendered - 1)))

    def test_a_page_the_host_would_spill_is_flagged_as_shown_only_in_part(self) -> None:
        envelope = self.page(20, text="筏板混凝土等级C35" * 200)
        self.assertGreater(host_rendered_bytes(envelope), HOST_INLINE_BYTES)
        # A declared budget over the inline limit is held to INLINE_BUDGET.
        output = self.execute(envelope, page_policy(20, 262144))
        self.assertEqual((output["data"], output["counts"]), (envelope["data"], envelope["counts"]))
        match = self.over_budget(output)
        self.assertIsNotNone(match["spilled"])
        self.assertEqual(
            (match["max_bytes"], match["spill_advice"]), (str(INLINE_BUDGET), "用更小的 filters.limit 分页读取"),
        )

        shown = self.page(20, text="筏板混凝土等级C35" * 80)
        self.assertLess(host_rendered_bytes(shown), HOST_INLINE_BYTES - 1000)
        self.assertIsNotNone(self.over_budget(self.execute(shown, page_policy(20, 30000)))["whole"])

    def test_a_fail_policy_still_counts_compact_bytes(self) -> None:
        envelope = self.page(20)
        compact = len(json.dumps(envelope, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        self.assertGreater(host_rendered_bytes(envelope), compact)
        fits = ResultSizePolicy(max_items=20, max_bytes=compact, overflow="fail")
        self.assertEqual(self.execute(envelope, fits), envelope)
        with self.assertRaises(ToolRuntimeDenied) as raised:
            self.execute(envelope, ResultSizePolicy(max_items=20, max_bytes=compact - 1, overflow="fail"))
        self.assertEqual(raised.exception.code, "result_size_exceeded")

    def test_a_tool_the_model_does_not_read_counts_compact_bytes(self) -> None:
        envelope = self.page(20)
        compact = len(json.dumps(envelope, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        self.assertGreater(host_rendered_bytes(envelope), compact)
        self.assertIsNotNone(self.over_budget(self.execute(envelope, page_policy(20, compact))))
        self.assertEqual(self.execute(envelope, page_policy(20, compact), disposition="internal"), envelope)

        # Nor is it held to the host's inline budget.
        large = self.page(20, text="筏板混凝土等级C35" * 200)
        self.assertGreater(len(json.dumps(large, ensure_ascii=False).encode("utf-8")), INLINE_BUDGET)
        self.assertEqual(self.execute(large, page_policy(20, 262144), disposition="internal"), large)

    def test_a_call_with_coverage_details_is_told_to_drop_them_first(self) -> None:
        spec, _executor = build_capability_registry(RecordIndex([])).resolve(
            "review.full_plan_against_drawings", "1.0.0",
        )
        details = {"inbox_entry_id": ENTRY_ID, "drawing_ids": [DRAWING], "coverage": {"include_details": True}}
        drop = "去掉 coverage.include_details 后重查，仍超出时再用更小的 filters.limit 分页读取"
        self.assertEqual(size_narrowing_advice(spec.input_schema, details), drop)
        for arguments in (
            {"inbox_entry_id": ENTRY_ID},
            {"inbox_entry_id": ENTRY_ID, "coverage": {"include_details": False}},
        ):
            self.assertEqual(size_narrowing_advice(spec.input_schema, arguments), "用更小的 filters.limit 分页读取")
        cards = [{"finding_id": f"rf-{i}", "property": "筏板混凝土等级C35" * 1200} for i in range(3)]
        envelope = wrap_ok(
            "review.full_plan_against_drawings", "问题卡片 3 条。", {"findings": cards},
            counts=empty_counts(total=3, returned=3, truncated=False),
        )
        registry = CapabilityRegistry()
        registry.register(spec, lambda parameters, context: copy.deepcopy(envelope))
        match = self.over_budget(run(registry, "review.full_plan_against_drawings", details))
        self.assertEqual(match["spill_advice"], drop)

    def test_a_fail_policy_returns_nothing_and_names_parameters_the_tool_takes(self) -> None:
        policy = ResultSizePolicy(max_items=20, max_bytes=65536, overflow="fail")
        with self.assertRaises(ToolRuntimeDenied) as raised:
            self.execute(self.page(30), policy)
        self.assertEqual(raised.exception.code, "result_size_exceeded")
        envelope = from_runtime_denied(raised.exception, self.CAPABILITY, input_schema=self.spec.input_schema)
        self.assertEqual(
            envelope["error"]["recovery_hint"],
            "结果超出该工具的单次大小上限，本次未返回内容；请用更小的 filters.limit 分页读取。",
        )
        unscoped = from_runtime_denied(raised.exception, self.CAPABILITY)
        self.assertNotIn("limit", unscoped["error"]["recovery_hint"])

    def test_size_advice_names_only_parameters_the_tool_takes(self) -> None:
        registry = build_capability_registry(RecordIndex([]), intake_port=IntakePort(1))
        expected = {
            "extract.region_extractor": "请用更小的 limit 分页读取。",
            "ground.search_text": "请用更小的 limit 或更具体的条件重查。",
            "plan.list": "请用更小的 limit 重查。",
            "ground.expand": "请少传 fact_refs，分批查询。",
            "extract.title_block_extractor": "该工具没有可缩小范围的参数，不要原样重试。",
        }
        for capability_id, tail in expected.items():
            with self.subTest(capability_id):
                spec, _executor = registry.resolve(capability_id, "1.0.0")
                self.assertEqual(
                    result_size_recovery(spec.input_schema),
                    f"结果超出该工具的单次大小上限，本次未返回内容；{tail}",
                )
        query, _executor = registry.resolve("ground.query", "1.0.0")
        self.assertEqual(size_narrowing_advice(query.input_schema, {"text": "KL"}), "用更小的 limit 或更具体的条件重查")
        # ground.query ignores limit once fact_refs are named.
        self.assertEqual(
            size_narrowing_advice(query.input_schema, {"fact_refs": ["ground.test:0000@1"], "limit": 5}),
            "少传 fact_refs，分批查询",
        )

    def test_a_fact_refs_call_over_budget_is_told_to_send_fewer_refs(self) -> None:
        spec, _executor = build_capability_registry(RecordIndex([])).resolve("ground.query", "1.0.0")
        refs = tuple(f"ground.test:{i:04d}@1" for i in range(3))
        envelope = wrap_ok(
            "ground.query", "查到 3 条 Ground 事实。",
            {"facts": [{"fact_ref": ref, "fact_kind": "cad_text", "title": "说明" * 3000} for ref in refs]},
            counts=empty_counts(total=3, returned=3, truncated=False),
        )
        registry = CapabilityRegistry()
        registry.register(spec, lambda parameters, context: copy.deepcopy(envelope))
        output = run(registry, "ground.query", {"fact_refs": list(refs), "limit": 3}, allowed=refs)
        match = self.over_budget(output)
        self.assertEqual(match["spill_advice"], "少传 fact_refs，分批查询")

    def test_rendered_text_is_what_the_cad_tools_plugin_shows(self) -> None:
        envelope = self.page(2)
        lines = host_rendered_text(envelope).split("\n", 1)
        self.assertEqual(lines[0], envelope["summary"])
        self.assertEqual(json.loads(lines[1]), {key: value for key, value in envelope.items() if key != "page"})
        self.assertIn('\n  "status": ', lines[1])

        error = wrap_error(self.CAPABILITY, "not_found", "未知 inbox_entry_id。", recovery_hint="先 plan.list 取真 id。")
        summary, hint, body = host_rendered_text(error).split("\n", 2)
        self.assertEqual((summary, hint), (error["summary"], "先 plan.list 取真 id。"))
        self.assertNotIn("refs", json.loads(body))

        plain = {"facts": ["筏板"]}
        self.assertEqual(host_rendered_text(plain), json.dumps(plain, ensure_ascii=False, indent=2))
        self.assertEqual(host_rendered_bytes(envelope), len(host_rendered_text(envelope).encode("utf-8")))

    def test_a_plain_result_over_the_item_cap_is_cut_and_labelled(self) -> None:
        output = self.execute({"facts": list(range(30)), "warnings": []}, page_policy(20, 65536), plain=True)
        self.assertEqual(output["facts"], list(range(20)))
        self.assertEqual(output["warnings"], ["result_size_truncated"])
        self.assertEqual(output["counts"], {"returned": 20, "truncated": True, "total": 30})

    def test_a_plain_result_over_bytes_alone_is_flagged_not_cut(self) -> None:
        result = {"facts": ["筏板混凝土等级C35" * 50] * 5, "warnings": []}
        output = self.execute(result, page_policy(20, 1024), plain=True)
        self.assertEqual(output["facts"], result["facts"])
        self.assertNotIn("counts", output)
        self.assertIsNone(self.over_budget(output)[1])


class DrawingPageLimitTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-pages-")
        self.store = GroundStore(Path(self._tmp.name) / "ground.jsonl")
        self.registry = build_capability_registry(
            RecordIndex([text_fact(i) for i in range(70)]),
            intake_port=IntakePort(45),
            display_port=DisplayPort(),
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_caps_are_stated_instead_of_enforced_by_the_schema(self) -> None:
        for capability_id, cap in DRAWING_PAGE_CAPS.items():
            with self.subTest(capability_id):
                spec, _executor = self.registry.resolve(capability_id, "1.0.0")
                limit = spec.input_schema["properties"]["limit"]
                self.assertEqual(limit.get("minimum"), 1)
                self.assertNotIn("maximum", limit)
                self.assertIn(f"最多 {cap}", spec.purpose)
                self.assertIn(f"最多 {cap}", load_l2_hint(capability_id))
                self.assertGreaterEqual(spec.result_size_policy.max_items, cap)
                if capability_id in UNPAGED:
                    self.assertNotIn("page", spec.input_schema["properties"])
                    self.assertNotIn("每页", spec.purpose)
                    self.assertIn("不分页", spec.purpose)

    def test_over_limit_pages_are_served_at_the_cap_with_a_warning(self) -> None:
        for capability_id, (parameters, key, warning) in OVER_LIMIT_CALLS.items():
            cap = DRAWING_PAGE_CAPS[capability_id]
            with self.subTest(capability_id):
                output = run(self.registry, capability_id, {**parameters, "limit": 80}, store=self.store)
                self.assertIn(warning, output["warnings"])
                if key is None:
                    self.assertEqual(output["data"]["limit"], cap)
                else:
                    self.assertEqual(len(output["data"][key]), cap)
                    self.assertEqual(output["counts"]["returned"], cap)
                within = run(self.registry, capability_id, {**parameters, "limit": cap}, store=self.store)
                self.assertFalse([item for item in within["warnings"] if "已调整为" in item])

    def test_the_last_page_does_not_point_past_the_end(self) -> None:
        for capability_id, parameters in PAGED_DRAWING_TOOLS.items():
            with self.subTest(capability_id):
                last = run(self.registry, capability_id, {**parameters, "limit": 80, "page": 2}, store=self.store)
                self.assertEqual(len(last["data"]["items"]), 5)
                self.assertIn(LAST_PAGE, last["warnings"])
                self.assertNotIn(NEXT_PAGE, last["warnings"])
                self.assertNotIn("result_size_truncated", last["warnings"])
                self.assertFalse(last["counts"]["truncated"])
                beyond = run(self.registry, capability_id, {**parameters, "limit": 80, "page": 3}, store=self.store)
                self.assertEqual(beyond["data"]["items"], [])
                self.assertIn(LAST_PAGE, beyond["warnings"])

    def test_unpaged_tools_point_on_only_when_hits_were_left_out(self) -> None:
        cases = {
            "ground.query": (50, "limit 80 超过上限 50，已调整为 50"),
            "ground.search_text": (20, "limit 80 超过上限 20，已调整为 20"),
        }
        for capability_id, (cap, note) in cases.items():
            for count, more in ((cap, False), (cap + 1, True)):
                with self.subTest(capability_id, count=count):
                    registry = build_capability_registry(RecordIndex([text_fact(i) for i in range(count)]))
                    output = run(registry, capability_id, {"text": "KL", "drawing_ids": [DRAWING], "limit": 80})
                    self.assertEqual(len(output["data"]["facts"]), cap)
                    self.assertEqual(output["status"], "truncated" if more else "ok")
                    self.assertEqual(output["counts"]["truncated"], more)
                    self.assertEqual(output["counts"].get("total"), None if more else cap)
                    [warning] = [item for item in output["warnings"] if item.startswith(note)]
                    self.assertEqual(warning.endswith("再查。"), more, warning)
                    self.assertEqual(warning == f"{note}。", not more, warning)
        one = run(self.registry, "ground.search_text", {"text": "KL7 ", "drawing_ids": [DRAWING], "limit": 80})
        self.assertEqual(len(one["data"]["facts"]), 1)
        self.assertEqual(one["warnings"], ["limit 80 超过上限 20，已调整为 20。"])

    def test_fact_refs_over_the_cap_are_served_in_part_and_said_so(self) -> None:
        refs = tuple(text_fact(i)["record_id"] for i in range(55))
        query = run(self.registry, "ground.query", {"fact_refs": list(refs)}, allowed=refs)
        self.assertEqual(query["status"], "truncated")
        self.assertEqual([card["fact_ref"] for card in query["data"]["facts"]], list(refs[:50]))
        self.assertEqual(query["counts"]["returned"], 50)
        self.assertNotIn("missing_refs", query["data"])
        self.assertIn("fact_refs 共 55 个，超过单次上限 50，只查了前 50 个；其余 5 个请分批再查。", query["warnings"])
        self.assertTrue(query["summary"].endswith("另有 5 个 fact_ref 超过单次上限未查，请分批再查。"))

        expand = run(self.registry, "ground.expand", {"fact_refs": list(refs[:12])}, allowed=refs[:12])
        self.assertEqual(expand["status"], "truncated")
        self.assertEqual([card["fact_ref"] for card in expand["data"]["facts"]], list(refs[:4]))
        self.assertIn(
            "fact_refs 共 12 个，超过单次上限 4，只展开了前 4 个；其余 8 个请分批再展开。", expand["warnings"],
        )
        spec, _executor = self.registry.resolve("ground.expand", "1.0.0")
        self.assertIn("fact_refs 每次最多 4 个", spec.purpose)
        self.assertIn("fact_refs 每次最多 4 个", load_l2_hint("ground.expand"))
        self.assertEqual(spec.result_size_policy.max_items, 4)

        within = run(self.registry, "ground.query", {"fact_refs": list(refs[:50])}, allowed=refs)
        self.assertEqual((within["status"], within["counts"]["total"]), ("ok", 50))
        self.assertFalse([item for item in within["warnings"] if "fact_refs" in item])

    def test_cut_titles_are_marked_and_the_full_text_comes_from_expand(self) -> None:
        long_text = "KL9 " + "梁面纵筋锚入支座长度按图集执行，" * 20
        long_ref = f"ground.cad-text:{9:032d}@1"
        rows = [text_fact(i) for i in range(3)] + [
            record(long_ref, "cad_text", {"text": long_text, "bbox": [9, 0, 10, 1]}, drawing=DRAWING),
            record(f"ground.cad-text:{10:032d}@1", "cad_text", {"text": "KL10 " + long_text}, drawing=DRAWING),
        ]
        registry = build_capability_registry(RecordIndex(rows))
        query = run(registry, "ground.query", {"text": "KL", "drawing_ids": [DRAWING]})
        cards = {card["fact_ref"]: card for card in query["data"]["facts"]}
        clipped = [card for card in cards.values() if card.get("title_clipped")]
        self.assertEqual(len(clipped), 2)
        self.assertEqual(cards[long_ref]["title"], long_text[:199] + "…")
        self.assertIs(cards[long_ref]["title_clipped"], True)
        self.assertNotIn("title_clipped", cards[text_fact(0)["record_id"]])
        self.assertEqual([item for item in query["warnings"] if "title_clipped" in item], [
            "title_clipped：2 条事实的 title 超过 200 字，只保留前 199 字并标 title_clipped: true，"
            "不能当原文引用；原文全文请用 ground.expand 按 fact_ref 取。",
        ])
        self.assertIn("title_clipped", load_l2_hint("ground.query"))

        expand = run(registry, "ground.expand", {"fact_refs": [long_ref]}, allowed=(long_ref,))
        self.assertEqual(expand["data"]["facts"][0]["text"], long_text)
        self.assertFalse([item for item in expand["warnings"] if "title_clipped" in item])

        short = run(registry, "ground.query", {"text": "300x600", "drawing_ids": [DRAWING]})
        self.assertEqual(len(short["data"]["facts"]), 3)
        self.assertFalse([card for card in short["data"]["facts"] if "title_clipped" in card])
        self.assertFalse([item for item in short["warnings"] if "title_clipped" in item])

    def test_publishing_drawing_candidates_lists_a_bounded_set_of_refs_and_says_so(self) -> None:
        total = LISTED_FACT_REFS + 10
        registry = build_capability_registry(RecordIndex([]), intake_port=IntakePort(total))
        output = run(registry, "extract.structure_specialist_ground", {}, store=self.store)
        listed = output["refs"]["facts"]
        self.assertEqual(len(listed), LISTED_FACT_REFS)
        self.assertEqual(listed, sorted(listed))
        self.assertEqual((output["emitted_fact_refs"], output["data"]["emitted_fact_refs"]), (listed, listed))
        self.assertEqual(output["counts"], {"returned": LISTED_FACT_REFS, "truncated": True, "total": total})
        self.assertEqual(output["data"]["emitted_fact_ref_count"], total)
        self.assertTrue(output["summary"].startswith(f"已发布 {total} 条图纸事实，其中图纸候选 {total} 条"))
        self.assertTrue(
            output["summary"].endswith(
                f"fact_ref 只列出 {LISTED_FACT_REFS} 个，其余都已在图纸事实里，可用 ground.query 查询。",
            ),
            output["summary"],
        )
        # Admission reads at most EMITTED_REF_LIMIT refs from a result: these.
        self.assertEqual(EMITTED_REF_LIMIT, LISTED_FACT_REFS)
        self.assertEqual(extract_emitted_fact_refs(output), tuple(listed))
        published = [
            json.loads(line) for line in Path(self._tmp.name, "ground.jsonl").read_text("utf-8").splitlines()
        ]
        self.assertEqual(len({row["record_id"] for row in published}), total)

        registry = build_capability_registry(RecordIndex([]), intake_port=IntakePort(5))
        few = run(registry, "extract.structure_specialist_ground", {}, store=GroundStore(Path(self._tmp.name) / "few.jsonl"))
        self.assertEqual(few["counts"], {"returned": 5, "truncated": False, "total": 5})
        self.assertNotIn("只列出", few["summary"])

    def test_browsing_objects_names_only_the_objects_on_the_page(self) -> None:
        entries = [
            {
                "entry_kind": "canonical_object", "record_ref": f"canonical:beam:b{i:03d}@1",
                "name": "beam", "state": "accepted",
                "value": {"stable_key": f"canonical:beam:b{i:03d}", "revision": 1},
            }
            for i in range(VIEW_BROWSE_LIMIT + 5)
        ]
        refs = sorted(entry["record_ref"] for entry in entries)
        output = from_executor_payload("view.object.browse", {
            "capability_id": "view.object.browse", "status": "accepted", "preview": False,
            "object_revision_refs": refs, "evidence_refs": [], "artifact_refs": [], "warnings": [],
            "view_descriptor": {"descriptor_kind": "view.object.browse", "subject_refs": refs, "entries": entries},
        })
        cards = output["data"]["cards"]
        self.assertEqual(len(cards), VIEW_BROWSE_LIMIT)
        self.assertEqual(output["refs"]["objects"], [card["ref"] for card in cards])
        self.assertEqual(output["counts"], {"returned": VIEW_BROWSE_LIMIT, "truncated": True, "total": len(entries)})

    def test_review_hints_describe_the_cards_and_filters_the_tools_serve(self) -> None:
        evidence, _executor = self.registry.resolve("review.drawing_evidence_for_plan", "1.0.0")
        hint = load_l2_hint("review.drawing_evidence_for_plan")
        filters = evidence.input_schema["properties"]["filters"]["properties"]
        self.assertIn("drawing_ids", evidence.input_schema["required"])
        self.assertNotIn("drawing_numbers", filters)
        self.assertIn("drawing_ids", hint)
        for name in EVIDENCE_FILTERS:
            with self.subTest(name):
                self.assertIn(name, filters)
                self.assertIn(f"filters.{name}", hint)
        for named in (
            "decision_eligibility_reasons", "candidate_id_collision", "model_review_required",
            "deterministic_or_model", "raw_text_clipped", "clause_text_clipped", "ground.expand 按 fact_ref",
            "按属性分组翻页", "不要不加 filters 从头翻全池",
        ):
            self.assertIn(named, hint)
        self.assertNotIn("next_offset 为 null", hint)
        self.assertIn("decision_eligibility_reasons", evidence.purpose)

        review = load_l2_hint("review.full_plan_against_drawings")
        self.assertIn(f"related_plan_claims 列出与 plan_claim 冲突的其他方案声明（最多 {MAX_RELATED_PLAN_CLAIMS} 条", review)
        self.assertIn("plan.locate 按 paragraph_id", review)
        self.assertIn(f"unresolved_count（最多 {MAX_COVERAGE_DETAILS} 条）", review)
        self.assertNotIn("related_plan_claim_ids", review)
        self.assertIn("从 plan.read 返回的 chunks[].text 原样摘取，≥8 字", load_l2_hint("plan.annotate_review"))

    def test_search_text_does_not_offer_a_page_it_cannot_take(self) -> None:
        output = run(self.registry, "ground.search_text", {"text": "KL", "drawing_ids": [DRAWING]})
        self.assertEqual(output["status"], "truncated")
        self.assertIsNone(output["page"]["next"])
        self.assertNotIn("page", json.dumps(output["next_hints"], ensure_ascii=False))
        spec, _executor = self.registry.resolve("ground.search_text", "1.0.0")
        self.assertNotIn("page", spec.input_schema["properties"])

    def test_non_positive_limits_are_still_rejected(self) -> None:
        for capability_id, (parameters, _key, _warning) in OVER_LIMIT_CALLS.items():
            with self.subTest(capability_id), self.assertRaises(ToolRuntimeDenied) as raised:
                run(self.registry, capability_id, {**parameters, "limit": 0}, store=self.store)
            self.assertEqual(raised.exception.code, "schema_validation_failed")


class SlimCardTests(unittest.TestCase):
    """Review cards keep what a drawing fact or scheme claim states and where to cite it."""

    BLOCK = "；".join(f"{i}. 筏板B{i}混凝土等级C35" for i in range(30))
    CLAUSE = "7. 筏板B7混凝土等级C35"
    FACT_REF = f"ground.structure-extraction-candidate:{7:032d}@1"
    CLAIM_REF = f"ground.plan-structure-claim:{7:032d}@1"

    def drawing(self, raw_text: str, *, reasons: tuple[str, ...] = (), **locator) -> dict:
        candidate = make_candidate(
            "structure_test",
            record_kind="property",
            subject=make_subject("slab", object_mark="B7"),
            property_name="material.concrete.grade",
            value="C35",
            raw_text=raw_text,
            source=make_source(
                drawing_id=f"sheet:{DRAWING}",
                drawing_number=DRAWING,
                drawing_title="水池处筏板基础底板配筋图",
                source_refs=[f"ground.cad-text:{7:032d}@1"],
                handle="A007",
                bbox=[70, 0, 78, 5],
                locator={"sheet_id": f"sheet:{DRAWING}", "frame_id": "frame:3", "char_span": [10, 26], **locator},
            ),
            confidence=0.84,
            unresolved=["subject.object_id:not_explicit_in_source"],
        )
        return {
            **candidate,
            "ground_fact_ref": self.FACT_REF,
            "review_metadata": {
                "model_visible": True,
                "decision_eligible": not reasons,
                "decision_eligibility_reasons": list(reasons),
                "review_route": "model_review_required" if reasons else "deterministic_or_model",
            },
        }

    def claim(self, raw_text: str, value, *, property_name: str = "material.concrete.grade", **locator) -> dict:
        candidate = make_candidate(
            "plan_structure_claims",
            record_kind="claim",
            subject=make_subject("slab", object_mark="B7"),
            property_name=property_name,
            value=value,
            raw_text=raw_text,
            source=make_source(section="3", source_refs=[self.CLAIM_REF], locator=locator or None),
        )
        return {**candidate, "ground_fact_ref": self.CLAIM_REF}

    def assert_nothing_internal(self, card: dict) -> None:
        self.assertEqual(empty_members(card), [])
        text = json.dumps(card, ensure_ascii=False)
        for mark in INTERNAL_MARKS:
            self.assertNotIn(mark, text)

    def test_a_drawing_card_keeps_the_fact_and_where_to_cite_it(self) -> None:
        card = _drawing_card(self.drawing(self.BLOCK, clause_text=self.CLAUSE, title_block_drawing_number="06/33"))
        self.assertEqual(set(card), {
            "fact_ref", "property", "subject", "operator", "value", "modality", "raw_text",
            "raw_text_clipped", "clause_text", "confidence", "unresolved", "source",
        })
        self.assertEqual(card["fact_ref"], self.FACT_REF)
        self.assertEqual(card["subject"], {"object_class": "slab", "object_mark": "B7"})
        self.assertEqual((card["raw_text"], card["raw_text_clipped"]), (self.BLOCK[:240], True))
        self.assertEqual(card["clause_text"], self.CLAUSE)
        self.assertEqual(card["unresolved"], ["subject.object_id:not_explicit_in_source"])
        self.assertEqual(card["source"], {
            "drawing_number": DRAWING,
            "formal_drawing_number": "06/33",
            "drawing_title": "水池处筏板基础底板配筋图",
            "handle": "A007",
        })
        self.assert_nothing_internal(card)

        plain = _drawing_card(self.drawing(self.CLAUSE, clause_text=self.CLAUSE, title_block_drawing_number=DRAWING))
        self.assertEqual(plain["raw_text"], self.CLAUSE)
        self.assertFalse({"raw_text_clipped", "clause_text", "scope", "unit"} & set(plain))
        self.assertEqual(set(plain["source"]), {"drawing_number", "drawing_title", "handle"})
        self.assertLessEqual(set(plain), DRAWING_CARD_KEYS)
        self.assertLessEqual(set(plain["source"]), DRAWING_SOURCE_KEYS)

    def test_a_drawing_card_says_why_it_cannot_decide_a_verdict(self) -> None:
        # Resolved and confident, so only the reason tells it apart from an eligible card.
        collided = {
            **self.drawing(self.CLAUSE, reasons=("candidate_id_collision",)),
            "unresolved": [], "confidence": 0.88,
        }
        card = _drawing_card(collided)
        self.assertEqual(card["decision_eligibility_reasons"], ["candidate_id_collision"])
        self.assertNotIn("unresolved", card)
        self.assertLessEqual(set(card), DRAWING_CARD_KEYS)
        self.assertNotIn("decision_eligibility_reasons", _drawing_card(self.drawing(self.CLAUSE)))

    def test_a_long_clause_is_cut_and_marked(self) -> None:
        clause = "筏板B7混凝土等级C35，" * 30
        self.assertGreater(len(clause), RAW_TEXT_MAX)
        card = _drawing_card(self.drawing(self.BLOCK + clause, clause_text=clause))
        self.assertEqual((card["clause_text"], card["clause_text_clipped"]), (clause[:RAW_TEXT_MAX], True))
        whole = _drawing_card(self.drawing(self.BLOCK, clause_text=self.CLAUSE))
        self.assertEqual(whole["clause_text"], self.CLAUSE)
        self.assertNotIn("clause_text_clipped", whole)

    def test_a_conflict_card_points_at_the_other_claims_by_ref_and_paragraph(self) -> None:
        claims = [
            {
                **self.claim(f"筏板B7混凝土强度等级C{30 + 5 * i}", f"C{30 + 5 * i}", paragraph_id=f"p{i:04d}"),
                "ground_fact_ref": f"ground.plan-structure-claim:{i:032d}@1",
            }
            for i in range(MAX_RELATED_PLAN_CLAIMS + 3)
        ]
        [conflict] = [
            item for item in full_plan_review(claims, [])["findings"]
            if item["classification"] == "scheme_internal_conflict"
        ]
        card = _finding_card(conflict)
        self.assertLessEqual(set(card), FINDING_CARD_KEYS)
        own = card["plan_claim"]["fact_ref"]
        others = [
            {"fact_ref": claim["ground_fact_ref"], "paragraph_id": claim["source"]["locator"]["paragraph_id"]}
            for claim in claims if claim["ground_fact_ref"] != own
        ]
        self.assertEqual(len(others), len(claims) - 1)
        self.assertEqual(card["related_plan_claim_count"], len(others))
        self.assertEqual(card["related_plan_claims"], others[:MAX_RELATED_PLAN_CLAIMS])
        self.assert_nothing_internal(card)

    def test_ground_expand_reads_a_related_claim_by_its_fact_ref(self) -> None:
        row = plan_claim(3)
        ref = row["record_id"]
        registry = build_capability_registry(RecordIndex([row]))
        [card] = run(registry, "ground.expand", {"fact_refs": [ref]}, allowed=(ref,))["data"]["facts"]
        self.assertEqual((card["fact_ref"], card["text"]), (ref, "KZ3 混凝土强度等级C40"))
        rule = "开始泵送时，混凝土泵处于慢速、匀速并随时可反泵的状态。" * 8
        claim = record(ref, "plan_structure_claim", {
            "inbox_entry_id": ENTRY_ID,
            "candidate": self.claim(rule, {"text": rule}, property_name="rule.raw"),
        })
        expanded = fact_card(claim, extra=True)
        self.assertEqual(
            (expanded["text"], expanded["title"], expanded["title_clipped"]), (rule, rule[:199] + "…", True),
        )
        queried = fact_card(claim)
        self.assertEqual(queried["title"], "plan_structure_claim")
        self.assertNotIn("text", queried)

    def test_a_finding_card_cuts_the_plan_claim_to_the_claim_itself(self) -> None:
        claim = self.claim("筏板B7混凝土强度等级C40", "C40", paragraph_id="p0012", section_path="3.1", char_start=4)
        [finding] = full_plan_review([claim], [self.drawing(self.CLAUSE)])["findings"]
        card = _finding_card(finding)
        self.assertLessEqual(set(card), FINDING_CARD_KEYS)
        self.assertEqual(card["subject"], {"object_class": "slab", "object_mark": "B7"})
        self.assertEqual(card["plan_claim"], {
            "fact_ref": self.CLAIM_REF,
            "property": "material.concrete.grade",
            "operator": "eq",
            "value": "C40",
            "modality": claim["modality"],
            "raw_text": "筏板B7混凝土强度等级C40",
            "paragraph_id": "p0012",
            "section_path": "3.1",
        })
        self.assertEqual(card["drawing_fact"], _drawing_card(self.drawing(self.CLAUSE)))
        self.assertTrue(card["model_verdict_required"])
        self.assert_nothing_internal(card)

        rule = "开始泵送时，混凝土泵处于慢速、匀速并随时可反泵的状态。"
        [echo] = full_plan_review([self.claim(rule, {"text": rule}, property_name="rule.raw")], [])["findings"]
        claim_card = _finding_card(echo)["plan_claim"]
        self.assertNotIn("value", claim_card)
        self.assertEqual((claim_card["raw_text"], claim_card["section_path"]), (rule, "3"))
        self.assertNotIn("paragraph_id", claim_card)


def copy_project(source: Path, target: Path) -> None:
    """A copy-on-write clone where the filesystem has one (APFS), else a plain copy."""

    try:
        subprocess.run(["cp", "-c", "-R", str(source), str(target)], check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target)


@unittest.skipUnless((REAL_PROJECT / "project.json").is_file(), "real official-structure project is not present")
class RealProjectPageSizeTests(unittest.TestCase):
    """Read-only, on a temporary copy of the real project: every full page the tools serve
    renders under the DSH host's 50,000-byte inline limit, so the model sees it whole."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-real-pages-")
        root = Path(cls._tmp.name) / REAL_PROJECT.name
        copy_project(REAL_PROJECT, root)
        cls.runtime = ProjectRuntime.open(root)
        cls.registry = cls.runtime.capability_registry()
        cls._pages: dict[str, list[dict]] = {}

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def call(self, capability_id: str, parameters: dict, *, allowed: tuple[str, ...] = ()) -> dict:
        return run(self.registry, capability_id, parameters, allowed=allowed, project_ref=self.runtime.project_ref)

    def entry_id(self) -> str:
        documents = self.call("plan.list", {})["data"].get("documents") or []
        if not documents:
            self.skipTest("the real project has no ingested plan")
        return str(documents[0]["inbox_entry_id"])

    def assert_fits(self, output: dict) -> None:
        self.assertLessEqual(host_rendered_bytes(output), HOST_INLINE_BYTES)
        self.assertFalse([item for item in output["warnings"] if item.startswith("result_over_budget")])

    def pages(self, capability_id: str, key: str, arguments: dict) -> list[dict]:
        """Every non-empty page of one paged call, from offset 0 on (read once per class)."""

        cache_key = json.dumps([capability_id, arguments], sort_keys=True)
        if cache_key not in self._pages:
            found, offset = [], 0
            while offset is not None:
                if "filters" in arguments:
                    filters = {**arguments["filters"], "offset": offset}
                    output = self.call(capability_id, {**arguments, "filters": filters})
                else:
                    output = self.call(capability_id, {**arguments, "offset": offset})
                if not output["data"].get(key):
                    break
                found.append(output)
                offset = output["data"]["page"]["next_offset"]
            self._pages[cache_key] = found
        return self._pages[cache_key]

    def batches(self) -> list[list[str]]:
        """Every drawing of the project, at most as many a call as a call takes."""

        numbers = sorted(info.number or drawing for drawing, info in drawing_catalog(REAL_OUTPUTS).items())
        return [numbers[start:start + DRAWING_IDS_MAX] for start in range(0, len(numbers), DRAWING_IDS_MAX)]

    def evidence_batches(self, **filters) -> list[list[dict]]:
        return [
            self.pages("review.drawing_evidence_for_plan", "drawing_evidence", {
                "inbox_entry_id": self.entry_id(), "drawing_ids": drawings, "filters": {"limit": 20, **filters},
            })
            for drawings in self.batches()
        ]

    def evidence_pages(self, **filters) -> list[dict]:
        return [output for pages in self.evidence_batches(**filters) for output in pages]

    def assert_every_page_fits(self, capability_id: str, key: str, cap: int, outputs: list[dict]) -> None:
        for number, output in enumerate(outputs, 1):
            with self.subTest(capability_id, page=number):
                self.assert_fits(output)
        full_pages = sum(len(output["data"][key]) == cap for output in outputs)
        self.assertGreater(full_pages, 0, f"{capability_id} served no full page to measure")

    def test_every_full_review_page_fits(self) -> None:
        for capability_id in ("review.drawing_evidence_for_plan", "review.full_plan_against_drawings"):
            self.assertEqual(self.registry.resolve(capability_id, "1.0.0")[0].result_size_policy.max_items, 20)
        self.assert_every_page_fits(
            "review.drawing_evidence_for_plan", "drawing_evidence", 20, self.evidence_pages(),
        )
        self.assert_every_page_fits(
            "review.full_plan_against_drawings", "findings", 20,
            self.pages("review.full_plan_against_drawings", "findings", {
                "inbox_entry_id": self.entry_id(), "drawing_ids": REAL_REVIEW_DRAWINGS, "filters": {"limit": 20},
            }),
        )

    def test_every_review_page_with_coverage_details_fits(self) -> None:
        outputs = self.pages("review.full_plan_against_drawings", "findings", {
            "inbox_entry_id": self.entry_id(), "drawing_ids": REAL_REVIEW_DRAWINGS,
            "filters": {"limit": 20}, "coverage": {"include_details": True},
        })
        self.assert_every_page_fits("review.full_plan_against_drawings", "findings", 20, outputs)
        coverage = outputs[0]["data"]["coverage"]
        self.assertGreater(coverage["drawing_record_count"], 0)
        self.assertEqual(len(coverage["drawing"]), min(coverage["drawing_record_count"], MAX_COVERAGE_DETAILS))
        for row in coverage["drawing"]:
            self.assertLessEqual(set(row), COVERAGE_DETAIL_KEYS)
            self.assertIn("status", row)

    def test_every_card_that_cannot_decide_a_verdict_says_why(self) -> None:
        index = self.runtime.ground_index()
        cards = [card for output in self.evidence_pages() for card in output["data"]["drawing_evidence"]]
        self.assertEqual(len(cards), sum(pages[0]["counts"]["total"] for pages in self.evidence_batches() if pages))
        eligible, ineligible = set(), set()
        undecidable = 0
        for card in cards:
            if card.get("kind") == "cross_sheet_value":
                # Taken by rule from other drawings: always the model's, with that as the reason.
                with self.subTest(card["fact_ref"]):
                    self.assertEqual(card["decision_eligibility_reasons"], ["cross_sheet_value"])
                ineligible.add(card["fact_ref"])
                undecidable += 1
                continue
            value = (index.get(card["fact_ref"]) or {}).get("value") or {}
            reasons = list(value.get("decision_eligibility_reasons") or ())
            with self.subTest(card["fact_ref"]):
                self.assertEqual(card.get("decision_eligibility_reasons", []), reasons)
                self.assertEqual(bool(reasons), not value.get("decision_eligible"))
            (ineligible if reasons else eligible).add(card["fact_ref"])
            undecidable += bool(reasons)
        self.assertTrue(ineligible, "the real project has no candidate that cannot decide a verdict")

        # The route filter selects exactly the cards that do or do not show a reason.
        routed = {
            card["fact_ref"]
            for output in self.evidence_pages(review_routes=["deterministic_or_model"])
            for card in output["data"]["drawing_evidence"]
        }
        self.assertEqual(routed, eligible)
        reviews = [
            self.call("review.drawing_evidence_for_plan", {
                "inbox_entry_id": self.entry_id(), "drawing_ids": drawings,
                "filters": {"limit": 1, "review_routes": ["model_review_required"]},
            })
            for drawings in self.batches()
        ]
        self.assertEqual(sum(review["counts"]["total"] for review in reviews), undecidable)
        for review in reviews:
            for card in review["data"].get("drawing_evidence") or ():
                self.assertIn("decision_eligibility_reasons", card)

    def test_every_full_plan_read_page_fits(self) -> None:
        self.assert_every_page_fits("plan.read", "chunks", 50, self.pages("plan.read", "chunks", {
            "inbox_entry_id": self.entry_id(), "limit": 50,
        }))

    def test_browsing_objects_fits_and_names_only_the_objects_shown(self) -> None:
        output = self.call("view.object.browse", {})
        cards = output["data"].get("cards") or []
        if not cards:
            self.skipTest("the real project has no accepted canonical objects")
        self.assertEqual(output["refs"]["objects"], [card["ref"] for card in cards])
        self.assertGreaterEqual(output["counts"]["total"], len(cards))
        self.assert_fits(output)

    def test_publishing_drawing_candidates_fits(self) -> None:
        output = run(
            self.registry, "extract.structure_specialist_ground", {},
            store=self.runtime.ground, project_ref=self.runtime.project_ref,
        )
        self.assert_fits(output)
        total = output["counts"]["total"]
        self.assertGreater(total, LISTED_FACT_REFS)
        self.assertEqual(output["data"]["emitted_fact_ref_count"], total)
        self.assertEqual(len(output["refs"]["facts"]), LISTED_FACT_REFS)
        self.assertIn(f"fact_ref 只列出 {LISTED_FACT_REFS} 个", output["summary"])
        self.assertEqual(extract_emitted_fact_refs(output), tuple(output["refs"]["facts"]))

    def test_the_heaviest_ground_facts_fit_one_expand_call(self) -> None:
        index = self.runtime.ground_index()
        weights = sorted(
            (
                (len(json.dumps(fact_card(record, extra=True), ensure_ascii=False, indent=2).encode("utf-8")), ref)
                for ref in (str(row.get("record_id") or "") for row in index.query(limit=100000))
                if ref and (record := index.get(ref)) is not None
            ),
            reverse=True,
        )
        heaviest = tuple(ref for _size, ref in weights[:4])
        expand = self.call("ground.expand", {"fact_refs": list(heaviest)}, allowed=heaviest)
        self.assertEqual(expand["counts"]["returned"], 4)
        self.assert_fits(expand)

    def test_a_full_query_page_of_long_notes_fits_and_says_which_titles_are_cut(self) -> None:
        query = self.call("ground.query", {"text": "说明", "drawing_ids": REAL_NOTE_DRAWINGS, "limit": 50})
        self.assert_fits(query)
        facts = query["data"]["facts"]
        refs = [card["fact_ref"] for card in facts]
        full: dict[str, str] = {}
        for start in range(0, len(refs), 4):
            batch = tuple(refs[start:start + 4])
            for card in self.call("ground.expand", {"fact_refs": list(batch)}, allowed=batch)["data"]["facts"]:
                full[card["fact_ref"]] = next((card[key] for key in ("label", "text", "mark") if key in card), "")
        long = [
            card for card in facts
            if len(full[card["fact_ref"]]) > 200 and full[card["fact_ref"]].startswith(card["title"].rstrip("…"))
        ]
        if not long:
            self.skipTest("no note matching 说明 in the real project is over 200 characters")
        for card in long:
            with self.subTest(card["fact_ref"]):
                self.assertEqual(card["title"], full[card["fact_ref"]][:199] + "…")
                self.assertIs(card.get("title_clipped"), True)
        self.assertIn(
            f"title_clipped：{len(long)} 条事实的 title 超过 200 字", " ".join(query["warnings"]),
        )


@unittest.skipUnless((REAL_PROJECT / "project.json").is_file(), "real official-structure project is not present")
class RealProjectDrawingFilterTests(unittest.TestCase):
    """Read-only, on a temporary copy of the real project: drawing_ids takes the formal number a
    model reads off a sheet (06/33 or 6/33) as well as the drawing id on the cards."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-real-drawings-")
        root = Path(cls._tmp.name) / REAL_PROJECT.name
        copy_project(REAL_PROJECT, root)
        cls.runtime = ProjectRuntime.open(root)
        cls.registry = cls.runtime.capability_registry()
        documents = run(
            cls.registry, "plan.list", {}, project_ref=cls.runtime.project_ref,
        )["data"].get("documents") or []
        cls.entry_id = str(documents[0]["inbox_entry_id"]) if documents else ""

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def page(self, drawing_ids: list[str], offset: int = 0, **filters) -> dict:
        if not self.entry_id:
            self.skipTest("the real project has no ingested plan")
        return run(self.registry, "review.drawing_evidence_for_plan", {
            "inbox_entry_id": self.entry_id, "drawing_ids": drawing_ids,
            "filters": {"limit": 20, "offset": offset, **filters},
        }, project_ref=self.runtime.project_ref)

    def cards(self, drawing_ids: list[str], **filters) -> list[dict]:
        found, offset = [], 0
        while offset is not None:
            output = self.page(drawing_ids, offset, **filters)
            found.extend(output["data"]["drawing_evidence"])
            offset = output["data"]["page"]["next_offset"]
        return found

    def test_formal_numbers_and_drawing_ids_select_the_same_evidence(self) -> None:
        for formal, drawing, aliases in (
            ("06/33", "6D8D4", ("6/33", "6d8d4", "drawing:6D8D4")),
            ("04/33", "84194", ("4/33",)),
        ):
            with self.subTest(formal):
                first = self.page([formal])
                # Only the note that other drawings hold more evidence, none of it on this one.
                [elsewhere] = first["warnings"]
                self.assertTrue(elsewhere.startswith("另有 "), elsewhere)
                self.assertNotIn(formal, elsewhere)
                cards = self.cards([formal])
                self.assertTrue(cards, f"no drawing evidence selected by {formal}")
                self.assertEqual(len(cards), first["counts"]["total"])
                self.assertEqual(
                    {(card["source"]["drawing_number"], card["source"]["formal_drawing_number"]) for card in cards},
                    {(drawing, formal)},
                )
                by_id = self.cards([drawing])
                self.assertEqual([card["fact_ref"] for card in by_id], [card["fact_ref"] for card in cards])
                for alias in aliases:
                    output = self.page([alias])
                    self.assertEqual(output["counts"]["total"], len(cards), alias)
                    self.assertEqual(output["data"]["drawing_evidence"], first["data"]["drawing_evidence"], alias)

    def test_a_formal_number_narrows_a_property_filter_to_its_sheet(self) -> None:
        impermeability = self.cards(["06/33"], properties=["durability.impermeability_grade"])
        self.assertTrue(impermeability, "06/33 has no impermeability-grade evidence")
        self.assertTrue([card for card in impermeability if "P6" in json.dumps(card, ensure_ascii=False)])
        self.assertEqual({card["source"]["formal_drawing_number"] for card in impermeability}, {"06/33"})

    def test_an_unknown_drawing_is_refused_naming_the_drawings_there_are(self) -> None:
        output = self.page(["99/33"])
        self.assertEqual((output["status"], output["error"]["code"]), ("error", "invalid_args"))
        self.assertIn("不认识图号「99/33」", output["error"]["message"])
        self.assertIn("84944=01/33 结构施工图设计总说明", output["error"]["message"])


if __name__ == "__main__":
    unittest.main()
