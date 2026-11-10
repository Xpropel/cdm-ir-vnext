"""分页上限与单次结果预算测试（unittest，全部用临时目录，不碰真实 .runtime / outputs）。

覆盖：方案/审查/问题库工具在上限内的整页如实报告；运行时按 counts.returned 与字节数
核对信封，超预算时整页返回并加 result_over_budget 警告（不截断），引用镜像不计条数；
图纸侧工具 limit 超上限时按上限返回，警告只在确有未返回内容时才提示翻页或换条件；
ground.query / ground.expand 的 fact_refs 超上限时只查前 N 个并如实说明；limit 0 仍被拒绝。
全部经真实 ToolRuntime 调用。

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
import tempfile
import unittest
from pathlib import Path

from docx import Document

from cdm_ir.capabilities.catalog import APPROVED_GROUND_WRITERS
from cdm_ir.capabilities.envelope import (
    empty_counts,
    empty_refs,
    from_runtime_denied,
    result_size_recovery,
    wrap_ok,
)
from cdm_ir.capabilities.ground_writer import CapabilityGroundWriter
from cdm_ir.capabilities.intake_tools import NullIntakeCatalogPort
from cdm_ir.capabilities.models import GroundedAction, ResultSizePolicy
from cdm_ir.capabilities.paging import page_policy
from cdm_ir.capabilities.registry import CapabilityRegistry
from cdm_ir.capabilities.runtime import ToolRuntime, ToolRuntimeDenied
from cdm_ir.disciplines.structure.extractors.contracts import (
    make_candidate,
    make_source,
    make_subject,
)
from cdm_ir.ground import GroundStore
from cdm_ir.kernel import RecordScope
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox
from cdm_ir.review.findings_store import ReviewFindingsStore
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint
from cdm_ir.vnext.ports import build_capability_registry

PROJECT_REF = "project:demo"
ENTRY_ID = "inbox:reference:0123456789abcdef"
DRAWING = "6D8D4"
# capability_id: (arguments asking for exactly one page at the cap, card list under data, cap)
FULL_PAGES = {
    "plan.read": ({"inbox_entry_id": ENTRY_ID, "limit": 50}, "chunks", 50),
    "plan.list": ({"limit": 20}, "documents", 20),
    "plan.search": ({"text": "C35", "limit": 20}, "hits", 20),
    "plan.locate": (
        {"inbox_entry_id": ENTRY_ID, "query": "筏板 C35", "limit": 20}, "candidates", 20,
    ),
    "review.drawing_evidence_for_plan": (
        {"inbox_entry_id": ENTRY_ID, "filters": {"limit": 50}}, "drawing_evidence", 50,
    ),
    "review.full_plan_against_drawings": (
        {"inbox_entry_id": ENTRY_ID, "filters": {"limit": 20}}, "findings", 20,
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
    "extract.annotation_object_end": {},
    "extract.pingfa_beam_mark": {},
    "extract.door_window_schedule_extractor": {},
}
# capability_id: (arguments without limit, card list under data or None, the warning for limit 80)
OVER_LIMIT_CALLS = {
    "ground.query": (
        {"text": "KL"}, "facts", "limit 80 超过上限 50，已调整为 50；还有结果未返回，请用更具体的 text 再查。",
    ),
    "ground.search_text": (
        {"text": "KL"}, "facts", "limit 80 超过上限 20，已调整为 20；还有命中未返回，请换更具体的 text 再查。",
    ),
    **{capability_id: (arguments, "items", NEXT_PAGE) for capability_id, arguments in PAGED_DRAWING_TOOLS.items()},
    "ui.selection.resolve": ({"handle": "6B8DC"}, None, "limit 80 超过上限 50，已调整为 50。"),
}
OVER_BUDGET = re.compile(
    r"result_over_budget：本次结果(?:返回 (\d+) 条（单次上限 (\d+) 条）)?、?"
    r"(?:共 (\d+) 字节（单次上限 (\d+) 字节）)?，超出该工具的单次结果预算；内容已全部返回，未截断。"
    r"(?:需要更小的结果时请(.+)。)?"
)


def run(
    registry,
    capability_id: str,
    parameters: dict,
    *,
    store: GroundStore | None = None,
    allowed: tuple[str, ...] = (),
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
        scope=RecordScope(project_ref=PROJECT_REF),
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
        for capability_id, cap in (
            ("review.drawing_evidence_for_plan", 50), ("review.full_plan_against_drawings", 20),
        ):
            with self.subTest(capability_id):
                first = run(self.registry, capability_id, {
                    "inbox_entry_id": ENTRY_ID, "filters": {"limit": 80},
                })
                self.assertIn(
                    f"filters.limit 80 超过每页上限 {cap}，已调整为 {cap}；继续翻页请用 filters.offset = {cap}。",
                    first["warnings"],
                )
                last = run(self.registry, capability_id, {
                    "inbox_entry_id": ENTRY_ID,
                    "filters": {"limit": 80, "offset": first["counts"]["total"] - 1},
                })
                self.assertEqual(last["counts"]["returned"], 1)
                self.assertFalse(last["counts"]["truncated"])
                self.assertIn(f"filters.limit 80 超过每页上限 {cap}，已调整为 {cap}。", last["warnings"])
                self.assertNotIn("继续翻页", " ".join(last["warnings"]))


class ResultSizePolicyTests(unittest.TestCase):
    """ToolRuntime.execute against a capability's size budget, with a stub executor."""

    CAPABILITY = "review.drawing_evidence_for_plan"
    PARAMETERS = {"inbox_entry_id": ENTRY_ID, "filters": {"limit": 20}}

    def setUp(self) -> None:
        self.spec, _executor = build_capability_registry(RecordIndex([])).resolve(self.CAPABILITY, "1.0.0")

    def execute(self, result, policy: ResultSizePolicy, *, plain: bool = False) -> dict:
        changes: dict = {"result_size_policy": policy}
        if plain:
            changes["output_schema"] = {"$schema": self.spec.output_schema["$schema"], "type": "object"}
        registry = CapabilityRegistry()
        registry.register(
            dataclasses.replace(self.spec, **changes),
            lambda parameters, context: copy.deepcopy(result),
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
        if match[3] is not None:
            body = {**output, "warnings": output["warnings"][:-1]}
            measured = len(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8"))
            self.assertEqual(int(match[3]), measured)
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
            "内容已全部返回，未截断。需要更小的结果时请用更小的 filters.limit 分页。",
        )

    def test_a_page_over_its_byte_budget_is_returned_whole_and_flagged(self) -> None:
        envelope = self.page(10, text="筏板混凝土等级C35" * 40)
        output = self.execute(envelope, page_policy(20, 4096))
        self.assertEqual((output["data"], output["counts"]), (envelope["data"], envelope["counts"]))
        match = self.over_budget(output)
        self.assertIsNone(match[1])
        self.assertGreater(int(match[3]), 4096)
        self.assertEqual((match[4], match[5]), ("4096", "用更小的 filters.limit 分页"))

        both = self.over_budget(self.execute(self.page(30, text="筏板混凝土等级C35" * 40), page_policy(20, 4096)))
        self.assertEqual((match[0] != both[0], both[1], both[2], both[4]), (True, "30", "20", "4096"))

    def test_a_fail_policy_returns_nothing_and_names_parameters_the_tool_takes(self) -> None:
        policy = ResultSizePolicy(max_items=20, max_bytes=65536, overflow="fail")
        with self.assertRaises(ToolRuntimeDenied) as raised:
            self.execute(self.page(30), policy)
        self.assertEqual(raised.exception.code, "result_size_exceeded")
        envelope = from_runtime_denied(raised.exception, self.CAPABILITY, input_schema=self.spec.input_schema)
        self.assertEqual(
            envelope["error"]["recovery_hint"],
            "结果超出该工具的单次大小上限，本次未返回内容；请用更小的 filters.limit 分页后再查。",
        )
        unscoped = from_runtime_denied(raised.exception, self.CAPABILITY)
        self.assertNotIn("limit", unscoped["error"]["recovery_hint"])

    def test_size_advice_names_only_parameters_the_tool_takes(self) -> None:
        registry = build_capability_registry(RecordIndex([]), intake_port=IntakePort(1))
        expected = {
            "extract.region_extractor": "请用更小的 limit 分页后再查。",
            "ground.search_text": "请用更小的 limit 或更具体的条件后再查。",
            "plan.list": "请用更小的 limit后再查。",
            "ground.expand": "请少传 fact_refs、分批查后再查。",
            "extract.title_block_extractor": "该工具没有可缩小范围的参数，不要原样重试。",
        }
        for capability_id, tail in expected.items():
            with self.subTest(capability_id):
                spec, _executor = registry.resolve(capability_id, "1.0.0")
                self.assertEqual(
                    result_size_recovery(spec.input_schema),
                    f"结果超出该工具的单次大小上限，本次未返回内容；{tail}",
                )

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
                    output = run(registry, capability_id, {"text": "KL", "limit": 80})
                    self.assertEqual(len(output["data"]["facts"]), cap)
                    self.assertEqual(output["status"], "truncated" if more else "ok")
                    self.assertEqual(output["counts"]["truncated"], more)
                    self.assertEqual(output["counts"].get("total"), None if more else cap)
                    [warning] = [item for item in output["warnings"] if item.startswith(note)]
                    self.assertEqual(warning.endswith("再查。"), more, warning)
                    self.assertEqual(warning == f"{note}。", not more, warning)
        one = run(self.registry, "ground.search_text", {"text": "KL7 ", "limit": 80})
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
        self.assertEqual([card["fact_ref"] for card in expand["data"]["facts"]], list(refs[:10]))
        self.assertIn(
            "fact_refs 共 12 个，超过单次上限 10，只展开了前 10 个；其余 2 个请分批再展开。", expand["warnings"],
        )

        within = run(self.registry, "ground.query", {"fact_refs": list(refs[:50])}, allowed=refs)
        self.assertEqual((within["status"], within["counts"]["total"]), ("ok", 50))
        self.assertFalse([item for item in within["warnings"] if "fact_refs" in item])

    def test_search_text_does_not_offer_a_page_it_cannot_take(self) -> None:
        output = run(self.registry, "ground.search_text", {"text": "KL"})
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


if __name__ == "__main__":
    unittest.main()
