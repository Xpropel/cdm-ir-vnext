"""``review.plan_overview_check``: the plan's 工程概况 claims, one verdict each, and the area closure.

Parsing and closure run on plain text; verdicts on ``outputs/official-structure`` (and the two real
plans) when they are present."""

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
from docx.shared import Cm
from PIL import Image

from cdm_ir.capabilities import drawing_scope
from cdm_ir.capabilities import plan_overview_tools as po
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.review_findings_tools import find_quote, make_findings_record_executor, plan_text_rows
from cdm_ir.kernel import RecordScope
from cdm_ir.plan.image_transcripts import TRANSCRIPT_LABEL, StoredTranscript
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox, parse_inbox_document_cached
from cdm_ir.review.findings_store import ReviewFindingsStore

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_OUTPUTS = REPO_ROOT / "outputs" / "official-structure"
HAS_OUTPUTS = (REAL_OUTPUTS / "presenter-view").is_dir()
CONCRETE_SHA256 = "793e43a0987e9adf29ff5ae2eaf31648cf00df6ddfd1ffe4433a4571303b923e"
REBAR_SHA256 = "3be08dcd019e97a406100fc057efbcba28f9056188d54a6c47a19ff5dd08ea51"
ID = po.CAPABILITY_ID
ENTRY_ID = "inbox:reference:0123456789abcdef"
NOTES = ["01/33"]
# The verdicts below lean on 17 of the 33 sheets (levels on 08–11/19/23/27/29, statements on
# 01/05/06, …), more than one call may name; they are pinned against the whole set.
WHOLE_SET = [f"{number:02d}/33" for number in range(1, 34)]


def whole_set(tool, parameters: dict) -> dict:
    with mock.patch.object(drawing_scope, "DRAWING_IDS_MAX", len(WHOLE_SET)):
        return tool({**parameters, "drawing_ids": WHOLE_SET}, None)


def claims_of(text: str) -> tuple[list[po._Claim], list[str]]:
    reader = po._Reader(po._Source("p1", "1.2", "1.2 工程概况", text))
    reader.read()
    return reader.claims, reader.other


def build_docx(paragraphs: list[str], *, picture: bool = False, overview: bool = True) -> bytes:
    document = Document()
    document.add_heading("混凝土工程施工方案", 0)
    document.add_heading("1 工程概况" if overview else "1 编制依据", 1)
    document.add_heading("1.1 工程基本情况" if overview else "1.1 规范", 2)
    for text in paragraphs:
        document.add_paragraph(text)
    if picture:
        image = io.BytesIO()
        Image.new("RGB", (200, 100), "white").save(image, "PNG")
        image.seek(0)
        document.add_picture(image, width=Cm(5))
        document.add_paragraph("以上为工程概况表。")
    document.add_heading("2 施工部署", 1)
    document.add_paragraph("底板混凝土分2层浇筑，裙楼2层部分采用泵送。")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def inbox_document(data: bytes, entry_id: str = ENTRY_ID) -> InboxDocument:
    return InboxDocument(
        entry_id=entry_id, stored_name="file.docx", title="混凝土工程施工方案",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), original_name="混凝土工程施工方案.docx",
        suffix=".docx", data=data,
    )


class Transcripts:
    """Stored transcripts by picture; ``switch`` is the reason they are hidden (None: shown)."""

    def __init__(self, rows: list[list[str]], switch: str | None = None) -> None:
        self.rows = rows
        self._switch = switch

    def switch(self) -> str | None:
        return self._switch

    def transcript(self, sha256: str) -> StoredTranscript:
        return StoredTranscript(
            record_id="assist:t1", revision=1, sha256=sha256, image_kind="table",
            rows=tuple(tuple(row) for row in self.rows), free_text=(), illegible=False, uncertain=(),
            prompt_version="test", model=None, call_ref=None, flags=(), transcribed_at=None,
        )


def gold_plan(sha256: str) -> Path | None:
    """A real plan in the runtime inboxes or next to the repository, by content."""

    from cdm_ir.vnext.server import resolve_runtime_dir

    folders = [*sorted((resolve_runtime_dir() / "desktop-projects").glob("*/inbox/references")), REPO_ROOT.parent]
    for folder in folders:
        for path in sorted(folder.glob("*.docx")):
            if hashlib.sha256(path.read_bytes()).hexdigest() == sha256:
                return path
    return None


def by_label(envelope: dict) -> dict[str, dict]:
    return {item["claim"]: item for item in envelope["data"]["items"]}


def findings(envelope: dict) -> list[dict]:
    return [entry["finding"] for entry in envelope["data"]["to_record"]]


def assert_recordable(test: unittest.TestCase, envelope: dict, inbox: MemoryPlanInbox) -> None:
    """Every ``to_record`` finding goes into review.findings.record as is, every evidence boxed."""

    with tempfile.TemporaryDirectory(prefix="cdm-ir-overview-") as tmp:
        store = ReviewFindingsStore(Path(tmp) / "findings.jsonl", project_ref="project:demo")
        record = make_findings_record_executor(findings_store=store, plan_inbox=inbox, compiler_outputs_dir=REAL_OUTPUTS)
        context = SimpleNamespace(scope=RecordScope(project_ref="project:demo"), index=None, session_ref="desktop:s1", action=None)
        result = record({"inbox_entry_id": envelope["data"]["inbox_entry_id"], "findings": findings(envelope)}, context)
    test.assertEqual(result["status"], "ok", result)
    test.assertEqual(result["data"]["rejected"], [])
    test.assertEqual(len(result["data"]["recorded"]), len(envelope["data"]["to_record"]))
    test.assertTrue(all(row["unresolved_count"] == 0 for row in result["data"]["recorded"]))


class ReaderTests(unittest.TestCase):
    def test_table_row_counts_and_heights(self) -> None:
        claims, _other = claims_of("层数 地上 3层 局部6层 层高 首层 7.8米 最大层高 7.8米")
        self.assertEqual([claim.label for claim in claims], ["地上 3 层", "局部 6 层", "首层层高 7.8 m", "最大层高 7.8 m"])
        self.assertEqual(claims[1].local, "")
        self.assertEqual(claims[0].quote, "层数 地上 3层 局部6层")
        self.assertEqual(claims[2].quote, "层高 首层 7.8米")

    def test_paired_storey_heights_basement_row_and_unchecked_fields(self) -> None:
        claims, other = claims_of("层数 地下 局部1层 层高 二/三层 7.5/7.2米 耐火等级 一级")
        self.assertEqual([claim.label for claim in claims], ["地下局部 1 层", "二层层高 7.5 m", "三层层高 7.2 m"])
        self.assertEqual([claim.topic for claim in claims], ["地下", "层高", "层高"])
        self.assertEqual([claim.storey for claim in claims[1:]], [2, 3])
        self.assertEqual(other, ["耐火等级"])
        claims, _other = claims_of("层数 裙楼 / 层高 地下 2.5米 耐火等级 一级")
        self.assertEqual([(claim.label, claim.topic, claim.storey) for claim in claims], [("地下层高 2.5 m", "地下", "basement")])

    def test_sentence_claims(self) -> None:
        claims, _other = claims_of("本工程地上3层，局部6层，地下1层，建筑高度23.5m，结构形式为框架结构，±0.000相当于绝对标高4.700m。")
        self.assertEqual(
            [(claim.kind, claim.label) for claim in claims],
            [("count", "地上 3 层"), ("count", "局部 6 层"), ("count", "地下 1 层"), ("building_height", "建筑高度 23.5 m"),
             ("structure", "结构形式“框架”"), ("datum", "±0.000 相当于绝对标高 4.700 m")],
        )
        self.assertEqual(claims[1].part, "地上")

    def test_layers_without_a_storey_mark_are_not_counts(self) -> None:
        claims, _other = claims_of("混凝土分2层浇筑，每层厚度不大于500mm；底板分两层施工。")
        self.assertEqual(claims, [])

    def test_areas_foundation_use_and_levels(self) -> None:
        claims, _other = claims_of("总建筑面积 17937.19m2 地下建筑面积 850.77m2 主楼建筑面积 17937.19m2 裙房建筑面积 -")
        self.assertEqual([(claim.part, claim.value) for claim in claims], [("总", 17937.19), ("地下", 850.77), ("主楼", 17937.19)])
        (foundation,), _other = claims_of("1 结构 形式 基础结构形式 条形基础(局部筏形基础)")
        self.assertEqual((foundation.words, foundation.local_words), (("条形基础",), ("筏形基础",)))
        (use,), _other = claims_of("工程主要功能或用途 车间 车间 车间 车间")
        self.assertEqual(use.text, "车间")
        (level,), _other = claims_of("屋面标高为22.500")
        self.assertEqual((level.kind, level.value), ("level", 22.5))


class ClosureTests(unittest.TestCase):
    @staticmethod
    def closure(text: str) -> list[dict]:
        return po._closure(claims_of(text)[0])

    def test_a_part_equal_to_the_total_beside_another_part_does_not_close(self) -> None:
        (row,) = self.closure("总建筑面积 17937.19m2 地下建筑面积 850.77m2 主楼建筑面积 17937.19m2")
        self.assertEqual((row["verdict"], row["category"], row["sum"], row["difference"]), ("not_closed", "plan_internal", "18787.96", "850.77"))
        self.assertIn("已等于总建筑面积", row["statement"])
        self.assertEqual([part["part"] for part in row["parts"]], ["主楼", "地下"])

    def test_above_and_below_ground_against_the_total(self) -> None:
        (row,) = self.closure("总建筑面积 1000m2，地上建筑面积 800m2，地下建筑面积 200m2")
        self.assertEqual(row["verdict"], "closed")
        (row,) = self.closure("总建筑面积 1000m2，地上建筑面积 800m2，地下建筑面积 150m2")
        self.assertEqual((row["verdict"], row["difference"]), ("not_closed", "-50.00"))
        self.assertEqual(self.closure("总建筑面积 1000m2，地下建筑面积 200m2"), [])


class SpecAndRegistrationTests(unittest.TestCase):
    def test_spec(self) -> None:
        spec = po.plan_overview_check_spec()
        self.assertEqual((spec.capability_id, spec.category), (ID, "deterministic_compute"))
        self.assertTrue(spec.read_only and spec.deterministic and spec.idempotent and spec.concurrency_safe)
        self.assertIs(spec.input_schema["additionalProperties"], False)
        self.assertEqual(spec.input_schema["required"], ["inbox_entry_id", "drawing_ids"])

    def test_registered_everywhere(self) -> None:
        from cdm_ir.capabilities.catalog import CONSTITUTION_CAPABILITY_IDS
        from cdm_ir.capabilities.concurrency import suggested_concurrency
        from cdm_ir.vnext.desktop_bridge.sessions import capability_disposition, load_l2_hint
        from cdm_ir.vnext.ports import build_capability_registry

        ids = list(CONSTITUTION_CAPABILITY_IDS)
        self.assertEqual(ids[ids.index("plan.consistency_scan") + 1], ID)
        constitution = json.loads((REPO_ROOT / "cdm_ir" / "skills" / "specs" / "constitution.grounded.json").read_text(encoding="utf-8"))
        self.assertIn(ID, constitution["allowed_capabilities"])
        registry = build_capability_registry(None)
        spec = next(item for item in registry.specs() if item.capability_id == ID)
        self.assertTrue(registry.is_enabled(ID))
        self.assertEqual(capability_disposition(registry, ID), "llm")
        self.assertEqual(suggested_concurrency(spec), "parallel")
        self.assertIn(f"'{ID}'", (REPO_ROOT / "desktop" / "dsh" / "plugins" / "cad-tools" / "src" / "catalog.ts").read_text(encoding="utf-8"))
        self.assertIn(f'"{ID}": "工程概况核对"', (REPO_ROOT / "desktop" / "renderer" / "src" / "chat-dsh" / "envelopeView.ts").read_text(encoding="utf-8"))
        hint = load_l2_hint(ID)
        when_to_use, do_not = hint.split("# do_not", 1)
        for phrase in ("先调本能力", "scope_mismatch", "drawing_conflict", "plan_internal", "to_record", "needs_confirmation"):
            self.assertIn(phrase, when_to_use)
        for phrase in ("不要把 basis_undeclared", "相邻楼面标高之差", TRANSCRIPT_LABEL):
            self.assertIn(phrase, do_not)
        self.assertIn(ID, load_l2_hint("extract.project_skeleton").split("# do_not", 1)[0])
        self.assertIn(ID, load_l2_hint("review.findings.record").split("# do_not", 1)[1])


class ErrorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.document = inbox_document(build_docx(["本工程地上3层。"]))
        self.inbox = MemoryPlanInbox([self.document])
        self.tool = po.executors(plan_inbox=self.inbox, compiler_outputs_dir=REAL_OUTPUTS if HAS_OUTPUTS else None)[ID]

    def code(self, envelope: dict) -> str:
        self.assertEqual(envelope["status"], "error", envelope)
        return envelope["error"]["code"]

    def test_errors(self) -> None:
        named = {"drawing_ids": NOTES}
        self.assertEqual(self.code(self.tool({}, None)), "invalid_args")
        self.assertEqual(self.code(self.tool({"inbox_entry_id": ENTRY_ID}, None)), "invalid_args")
        self.assertEqual(self.code(self.tool({"inbox_entry_id": ENTRY_ID, "page": 2, **named}, None)), "invalid_args")
        self.assertEqual(self.code(po.executors()[ID]({"inbox_entry_id": ENTRY_ID, **named}, None)), "precondition_missing")
        self.assertEqual(self.code(self.tool({"inbox_entry_id": "inbox:reference:missing", **named}, None)), "not_found")
        self.assertEqual(self.code(self.tool({"inbox_entry_id": ENTRY_ID, "section": "9.9", **named}, None)), "not_found")
        no_drawings = po.executors(plan_inbox=self.inbox)[ID]
        self.assertEqual(self.code(no_drawings({"inbox_entry_id": ENTRY_ID, **named}, None)), "precondition_missing")

    def test_a_plan_without_an_overview_chapter_is_empty(self) -> None:
        document = inbox_document(build_docx(["地上3层"], overview=False))
        tool = po.executors(plan_inbox=MemoryPlanInbox([document]))[ID]
        envelope = tool({"inbox_entry_id": ENTRY_ID, "drawing_ids": NOTES}, None)
        self.assertEqual(envelope["status"], "empty")
        self.assertEqual(envelope["next_hints"][0]["tool"], "plan.sections")


@unittest.skipUnless(HAS_OUTPUTS, "outputs/official-structure is not present")
class DrawingSetTests(unittest.TestCase):
    """Synthetic plans against the official drawing set (地上3层,局部楼电梯处5层, framed, ±0.000 = 4.700)."""

    AGREES = [
        "本工程地上3层，局部6层，结构形式为框架结构，工程用途：车间。",
        "层高：首层7.8m，二层7.5m，三层7.2m。",
        "±0.000相当于绝对标高4.700m。",
        "总建筑面积1000m2，地上建筑面积800m2，地下建筑面积150m2。",
    ]
    DIFFERS = [
        "本工程地上4层，结构形式为剪力墙结构，基础形式为条形基础。",
        "±0.000相当于绝对标高4.500m。",
        "层高：首层4.5m，二层3.6m。建筑高度22.5m。",
    ]

    def run_plan(self, paragraphs: list[str], *, picture: bool = False, reads=None) -> tuple[dict, MemoryPlanInbox]:
        inbox = MemoryPlanInbox([inbox_document(build_docx(paragraphs, picture=picture))])
        tool = po.executors(plan_inbox=inbox, compiler_outputs_dir=REAL_OUTPUTS, image_reads=reads)[ID]
        return whole_set(tool, {"inbox_entry_id": ENTRY_ID}), inbox

    def test_claims_the_drawings_state_or_explain(self) -> None:
        envelope, inbox = self.run_plan(self.AGREES)
        self.assertEqual(envelope["status"], "ok", envelope)
        verdicts = {label: item["verdict"] for label, item in by_label(envelope).items()}
        self.assertEqual(verdicts, {
            "地上 3 层": po.CONSISTENT,
            "局部 6 层": po.BASIS_UNDECLARED,
            "结构形式“框架”": po.CONSISTENT,
            "工程用途“车间”": po.NOT_CHECKABLE,
            "首层层高 7.8 m": po.CONSISTENT,
            "二层层高 7.5 m": po.CONSISTENT,
            "三层层高 7.2 m": po.BASIS_UNDECLARED,
            "±0.000 相当于绝对标高 4.700 m": po.CONSISTENT,
            "总建筑面积 1000.00 m²": po.NOT_CHECKABLE,
            "地上建筑面积 800.00 m²": po.NOT_CHECKABLE,
            "地下建筑面积 150.00 m²": po.NOT_CHECKABLE,
        })
        items = by_label(envelope)
        self.assertIn("22.450", items["三层层高 7.2 m"]["reason"])
        self.assertIn("不判冲突", items["局部 6 层"]["reason"])
        records = findings(envelope)
        self.assertEqual(
            [(record["category"], record["severity"]) for record in records],
            [("scope_mismatch", "medium"), ("scope_mismatch", "medium"), ("scope_mismatch", "medium"),
             ("scope_mismatch", "low"), ("plan_internal", "medium")],
        )
        self.assertNotIn("evidence", records[-1])
        rows = plan_text_rows(parse_inbox_document_cached(inbox.get_document(ENTRY_ID)))
        for record in records:
            anchor = record["plan_anchor"]
            self.assertIsNotNone(find_quote(rows, anchor["quote"], anchor["paragraph_id"]), anchor)
        assert_recordable(self, envelope, inbox)

    def test_named_drawings_only_with_the_rest_pointed_to(self) -> None:
        inbox = MemoryPlanInbox([inbox_document(build_docx(self.AGREES))])
        tool = po.executors(plan_inbox=inbox, compiler_outputs_dir=REAL_OUTPUTS)[ID]
        items = by_label(envelope := tool({"inbox_entry_id": ENTRY_ID, "drawing_ids": NOTES}, None))
        self.assertEqual(items["结构形式“框架”"]["verdict"], po.CONSISTENT)
        self.assertEqual(items["±0.000 相当于绝对标高 4.700 m"]["verdict"], po.CONSISTENT)
        self.assertEqual(items["首层层高 7.8 m"]["verdict"], po.NEEDS_REVIEW)
        self.assertEqual({ref["drawing_id"] for item in items.values() for ref in item.get("evidence", [])}, set(NOTES))
        (outside,) = [warning for warning in envelope["warnings"] if warning.startswith("另有")]
        self.assertIn("08/33《基础顶面至标高7.750m柱平面定位图》", outside)
        self.assertIn("需要时把这些图传进来", outside)

    def test_conflicts_need_a_differing_drawing_statement(self) -> None:
        envelope, inbox = self.run_plan(self.DIFFERS)
        items = by_label(envelope)
        verdicts = {label: item["verdict"] for label, item in items.items()}
        self.assertEqual(verdicts, {
            "地上 4 层": po.CONFLICT,
            "结构形式“剪力墙”": po.CONFLICT,
            "基础形式“条形基础”": po.CONFLICT,
            "±0.000 相当于绝对标高 4.500 m": po.CONFLICT,
            "首层层高 4.5 m": po.NEEDS_REVIEW,
            "二层层高 3.6 m": po.BASIS_UNDECLARED,
            "建筑高度 22.5 m": po.BASIS_UNDECLARED,
        })
        for label, item in items.items():
            if item["verdict"] == po.CONFLICT:
                self.assertTrue(item["evidence"] and all(ref["handles"] for ref in item["evidence"]), label)
                self.assertTrue(item["evidence"][0]["text"], label)
        self.assertIn("相邻楼面标高差", items["二层层高 3.6 m"]["reason"])
        records = findings(envelope)
        conflicts = [record for record in records if record["category"] == "drawing_conflict"]
        self.assertEqual(len(conflicts), 4)
        self.assertTrue(all(record["severity"] == "high" for record in conflicts))
        self.assertTrue(all(record["severity"] != "high" for record in records if record["category"] != "drawing_conflict"))
        assert_recordable(self, envelope, inbox)

    def test_transcribed_claims_are_labelled_and_never_conflict(self) -> None:
        reads = Transcripts([["层数", "地上4层"], ["总建筑面积", "1200m2"]])
        envelope, inbox = self.run_plan(["工程概况见下表："], picture=True, reads=reads)
        items = by_label(envelope)
        self.assertEqual(items["地上 4 层"]["verdict"], po.NEEDS_REVIEW)
        self.assertIn("plan.read_images", items["地上 4 层"]["reason"])
        plan = items["总建筑面积 1200.00 m²"]["plan"]
        self.assertEqual(plan["source"], TRANSCRIPT_LABEL)
        self.assertNotIn("quote", plan)
        self.assertEqual(envelope["data"]["closure"], [])
        (record,) = findings(envelope)
        self.assertTrue(record["plan_anchor"]["quote"].startswith("工程概况见下表"), record["plan_anchor"])
        self.assertTrue(record["reason"].startswith(f"（{TRANSCRIPT_LABEL}："))
        self.assertNotIn("img:", record["reason"])
        assert_recordable(self, envelope, inbox)
        hidden, _inbox = self.run_plan(["工程概况见下表："], picture=True, reads=Transcripts([], switch="disabled"))
        self.assertEqual(hidden["status"], "empty")
        self.assertIs(hidden["data"]["coverage"]["images"]["transcripts_shown"], False)
        self.assertIn("图片转写当前不可用", "".join(hidden["warnings"]))

    def test_section_scope_determinism_and_size(self) -> None:
        envelope, inbox = self.run_plan(self.AGREES)
        again, _inbox = self.run_plan(self.AGREES)
        self.assertEqual(json.dumps(envelope, ensure_ascii=False, sort_keys=True), json.dumps(again, ensure_ascii=False, sort_keys=True))
        self.assertLessEqual(host_rendered_bytes(envelope), po.RESPONSE_BUDGET)
        self.assertNotIn("裙楼 2 层", by_label(envelope))
        tool = po.executors(plan_inbox=inbox, compiler_outputs_dir=REAL_OUTPUTS)[ID]
        scoped = whole_set(tool, {"inbox_entry_id": ENTRY_ID, "section": "2"})
        self.assertEqual(scoped["data"]["scope"]["section_path"], "2")
        self.assertEqual({label: item["verdict"] for label, item in by_label(scoped).items()}, {"裙楼 2 层": po.NEEDS_REVIEW})


@unittest.skipUnless(HAS_OUTPUTS, "outputs/official-structure is not present")
class RealPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.plans = {}
        for name, sha256 in (("concrete", CONCRETE_SHA256), ("rebar", REBAR_SHA256)):
            path = gold_plan(sha256)
            if path is not None:
                document = inbox_document(path.read_bytes(), entry_id=f"inbox:reference:{sha256[:16]}")
                inbox = MemoryPlanInbox([document])
                tool = po.executors(plan_inbox=inbox, compiler_outputs_dir=REAL_OUTPUTS)[ID]
                cls.plans[name] = (whole_set(tool, {"inbox_entry_id": document.entry_id}), inbox)

    def plan(self, name: str) -> tuple[dict, MemoryPlanInbox]:
        if name not in self.plans:
            self.skipTest(f"the real {name} plan is not in the runtime inboxes or next to the repository")
        return self.plans[name]

    def test_concrete_plan_overview_comments(self) -> None:
        envelope, inbox = self.plan("concrete")
        verdicts = {label: item["verdict"] for label, item in by_label(envelope).items()}
        self.assertEqual(verdicts, {
            "总占地面积 5052.47 m²": po.NOT_CHECKABLE,
            "总建筑面积 17937.19 m²": po.NOT_CHECKABLE,
            "工程主要功能或用途“车间”": po.NOT_CHECKABLE,
            "地下建筑面积 850.77 m²": po.NOT_CHECKABLE,
            "主楼建筑面积 17937.19 m²": po.NOT_CHECKABLE,
            "地上 3 层": po.CONSISTENT,
            "局部 6 层": po.BASIS_UNDECLARED,
            "首层层高 7.8 m": po.CONSISTENT,
            "最大层高 7.8 m": po.CONSISTENT,
            "地下局部 1 层": po.BASIS_UNDECLARED,
            "二层层高 7.5 m": po.CONSISTENT,
            "三层层高 7.2 m": po.BASIS_UNDECLARED,
            "地下层高 2.5 m": po.BASIS_UNDECLARED,
        })
        entries = envelope["data"]["to_record"]
        by_claims = {tuple(by_id["claim"] for by_id in envelope["data"]["items"] if by_id["id"] in entry["claims"]): entry["finding"] for entry in entries}
        self.assertEqual([entry["finding"]["category"] for entry in entries], ["scope_mismatch"] * 5 + ["plan_internal"])
        self.assertFalse([entry for entry in entries if entry["finding"]["severity"] in ("critical", "high")])
        self.assertIn(("局部 6 层",), by_claims)
        self.assertIn("22.450", by_claims[("三层层高 7.2 m",)]["reason"])
        self.assertIn(("地下局部 1 层", "地下层高 2.5 m"), by_claims)
        areas = by_claims[("总占地面积 5052.47 m²", "总建筑面积 17937.19 m²", "地下建筑面积 850.77 m²", "主楼建筑面积 17937.19 m²")]
        self.assertEqual(areas["plan_anchor"]["quote"], "总建筑面积 17937.19m2")
        use = by_claims[("工程主要功能或用途“车间”",)]
        self.assertEqual(use["severity"], "low")
        self.assertGreaterEqual(len(use["evidence"]), 2)
        self.assertIn("已等于总建筑面积", entries[-1]["finding"]["reason"])
        self.assertLessEqual(host_rendered_bytes(envelope), po.RESPONSE_BUDGET)
        assert_recordable(self, envelope, inbox)

    def test_rebar_plan_has_no_conflict_but_the_stated_foundation(self) -> None:
        envelope, inbox = self.plan("rebar")
        items = envelope["data"]["items"]
        conflicts = [item for item in items if item["verdict"] == po.CONFLICT]
        self.assertEqual([item["topic"] for item in conflicts], ["基础形式"])
        self.assertIn("独立基础", conflicts[0]["evidence"][0]["text"])
        self.assertIn("局部筏形基础", conflicts[0]["reason"])
        self.assertEqual({item["claim"]: item["verdict"] for item in items if item["topic"] == "结构形式"}, {"主体结构形式“框架”": po.CONSISTENT})
        self.assertLessEqual(host_rendered_bytes(envelope), po.RESPONSE_BUDGET)
        assert_recordable(self, envelope, inbox)


if __name__ == "__main__":
    unittest.main()
