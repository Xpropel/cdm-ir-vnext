"""review.member_against_plan (unittest, in-memory Ground and plans only).

A member's drawing parameters looked up in the plan: not_mentioned when no statement near the
member's words gives the value (a length without 厚 is no thickness, a value next to another
member is that member's); plan_scope_unbound (作用域未绑定) for the same value under a generic word, while
the member's kind, mark or part names it (three of each); the cushion from the
drawing notes against a stored picture transcript (labelled 图片转写·待核对) and transcripts
switched off; needs_review for a drawing stating two values, a generic phrase restricted to
another part or the member's kind said two ways; stated_different only next to the member's mark
or kind, a column's grade taken from the note whose level band covers it and a plan band apart
from the column's ignored; lookups by mark and their errors; input checks; the response budget;
and the registration in catalog, constitution, DSH, renderer and the review flow.

Run::
    python -m unittest tests.test_member_against_plan -v
"""

from __future__ import annotations

import hashlib
import io
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from docx import Document
from PIL import Image

from cdm_ir.capabilities import member_plan_tools
from cdm_ir.capabilities.catalog import _catalog_specs
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.member_plan_tools import (
    MEMBER_AGAINST_PLAN_ID,
    NEEDS_REVIEW,
    NOT_MENTIONED,
    PLAN_SCOPE_UNBOUND,
    STATED_DIFFERENT,
    STATED_SAME,
    make_member_against_plan_executor,
)
from cdm_ir.disciplines.structure.extractors.contracts import make_candidate, make_scope, make_source, make_subject
from cdm_ir.disciplines.structure.extractors.scope_binding import parse_structural_scope
from cdm_ir.kernel import RecordScope
from cdm_ir.plan.image_transcripts import TRANSCRIPT_LABEL, StoredTranscript
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint
from cdm_ir.vnext.ports import build_capability_registry

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECT_REF = "project:member-plan"
SCOPE = RecordScope(project_ref=PROJECT_REF)
ENTRY_ID = "inbox:reference:0123456789abcdef"
SLAB_REF = "ground.slab-instance:" + "a" * 32 + "@1"
COLUMN_REF = "ground.column-instance:" + "b" * 32 + "@1"
UPPER_COLUMN_REF = "ground.column-instance:" + "d" * 32 + "@1"
ROW_REF = "ground.schedule-row:" + "c" * 32 + "@1"
SHEETS = {"D1": "01/12", "D3": "03/12", "D4": "04/12", "D8": "08/12", "D9": "09/12"}
TABLE = (
    ("结构类别", "", "强度等级", "", "抗渗等级"),
    ("", "", "砼结构体系", "非结构构件", ""),
    ("地下构件", "垫层", "C15", "", "±0.0以下P8仅用于电梯基坑处"),
    ("", "基础", "C35", "", ""),
    ("上部结构", "基础顶面至标高7.750以下(含标高7.750)", "柱、剪力墙梁板C35", "", ""),
    ("", "标高7.750以上", "梁板柱C35", "C25", ""),
)


def table_png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (480, 320), (240, 240, 240)).save(buffer, format="PNG")
    return buffer.getvalue()


PNG = table_png()


def plan_docx(*paragraphs: str) -> bytes:
    """A plan without member marks: the strength table is a picture, the body names the raft and columns."""

    document = Document()
    document.add_paragraph("混凝土工程施工方案", style="Title")
    document.add_paragraph("一、工程概况", style="Heading 1")
    document.add_paragraph("1.3 混凝土概况", style="Heading 2")
    document.add_paragraph("1)混凝土结构各部位砼强度等级详见下表:")
    document.add_picture(io.BytesIO(PNG))
    document.add_paragraph("三、施工部署", style="Heading 1")
    document.add_paragraph("3.1 混凝土质量要求", style="Heading 2")
    document.add_paragraph("基础筏板属大体积混凝土,需添加粉煤灰。")
    document.add_paragraph("基础底板钢筋锚固长度不小于600mm。")
    for text in paragraphs:
        document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def inbox_document(data: bytes) -> InboxDocument:
    return InboxDocument(
        entry_id=ENTRY_ID, stored_name="file.docx", title="混凝土工程施工方案",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), original_name="混凝土工程施工方案.docx",
        suffix=".docx", data=data, received_at="2026-11-12T00:00:00+00:00",
    )


def stored_table(rows=TABLE, *, uncertain=("r3c5",)) -> StoredTranscript:
    return StoredTranscript(
        record_id="assist:plan.image_transcribe:test@1", revision=1, sha256=hashlib.sha256(PNG).hexdigest(),
        image_kind="table", rows=tuple(tuple(row) for row in rows), free_text=(), illegible=False,
        uncertain=tuple(uncertain), prompt_version="test", model=None, call_ref=None, flags=(), transcribed_at=None,
    )


class Reads:
    """The stored-transcript reader: shown while ``off`` is None."""

    def __init__(self, *stored: StoredTranscript, off: str | None = None) -> None:
        self.stored = {item.sha256: item for item in stored}
        self.off = off

    def switch(self) -> str | None:
        return self.off

    def transcript(self, sha256: str) -> StoredTranscript | None:
        return self.stored.get(sha256)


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


def said(value, raw: str, drawing: str, *handles: str, basis: str = "sheet_note_subject") -> dict:
    return {"value": value, "raw": raw, "drawing_id": drawing, "handles": list(handles), "basis": basis}


def slab(mark: str = "FB1", **changes) -> dict:
    value = {
        "mark": mark, "mark_key": mark, "slab_kind": "raft", "drawing_id": "D3", "formal_number": "03/12",
        "thickness_mm": {
            **said(600.0, f"{mark} h=600", "D3", "A1", basis="mark_text"), "status": "corroborated",
            "corroboration": [said(600.0, "厚度为600mm", "D4", "B1")], "conflicts": [],
        },
        "bottom_elevation_m": {**said(-3.1, "筏板板底标高-3.100m", "D3", "A2", basis="adjacent_text"), "status": "found"},
        "top_elevation_m": {
            "value": -2.5, "raw": None, "handles": ["A1", "A2"], "drawing_id": "D3",
            "basis": "derived_bottom_plus_thickness", "status": "derived",
        },
        "concrete": {**said("C35", "筏板混凝土等级C35", "D4", "B1"), "status": "found"},
        "impermeability": {
            "value": None, "raw": None, "handles": ["B2", "B3"], "drawing_id": "D4", "status": "conflict",
            "conflicts": [
                said("P6", "与土壤接触处混凝土抗渗等级P6", "D4", "B2"),
                said("P8", "混凝土:C35;抗渗等级:P8", "D4", "B3", basis="detail_text"),
            ],
        },
        "grid": {"x": ["3", "8"], "y": ["C", "E"]},
        "occurrences": [{"drawing_id": "D4", "formal_number": "04/12"}],
    }
    value.update(changes)
    return value


def column(drawing: str = "D8", *, lower=("基础顶面", None), upper=(None, 7.75), raw="基础顶面至标高7.750m") -> dict:
    return {
        "drawing_id": drawing, "formal_number": SHEETS[drawing], "mark": {"value": "KZ-1", "mark_key": "KZ1"},
        "section_mm": {"status": "measured", "b": 700.0, "h": 700.0}, "source": {"handle": "S1"},
        "grid": {"label": "1/A"},
        "elevation_range": {
            "raw": raw, "handles": ["E1"],
            "lower": {"name": lower[0], "value_m": lower[1]}, "upper": {"name": upper[0], "value_m": upper[1]},
        },
    }


def schedule_row() -> dict:
    return {
        "kind": "column_schedule_row", "mark": "KZ-2", "section": "500x600", "section_mm": [500.0, 600.0],
        "section_detail": {"handle": "T2"}, "drawing_id": "D9", "formal_number": "09/12",
        "elevation": {
            "raw": "基础顶面 - (-0.050)", "handles": ["T3"],
            "lower": {"name": "基础顶面", "value_m": None}, "upper": {"name": None, "value_m": -0.05},
        },
    }


def candidate(number: int, prop: str, drawing: str, handle: str, text: str, *, subject: str = "slab",
              value=None, scope: dict | None = None) -> dict:
    record_id = f"ground.structure-extraction-candidate:{number:032d}@1"
    made = make_candidate(
        "structure_general_rules", record_kind="rule", subject=make_subject(subject), property_name=prop,
        value=value, raw_text=text, scope=scope,
        source=make_source(
            drawing_id=f"sheet:{drawing}", drawing_number=drawing, source_refs=[record_id], handle=handle,
            locator={"title_block_drawing_number": SHEETS[drawing], "clause_text": text},
        ),
    )
    return fact(record_id, "structure_extraction_candidate", {"candidate": made, "publication_status": "active"})


def ground(*extra: dict) -> list[dict]:
    zone = {**make_scope(), "project_zones": [{"raw": "泵房", "name": "泵房"}]}
    return [
        fact(SLAB_REF, "slab_instance", slab()),
        fact(COLUMN_REF, "column_instance", column()),
        fact(UPPER_COLUMN_REF, "column_instance", column(
            "D9", lower=(None, 7.75), upper=(None, 15.25), raw="标高7.750m至标高15.250m")),
        fact(ROW_REF, "schedule_row", schedule_row()),
        candidate(1, "material.concrete.grade", "D4", "B1", "1.筏板混凝土等级C35,厚度为600mm,", value="C35", scope=zone),
        candidate(2, "note.general", "D3", "C1", "3.基础底设C15级砼垫层100厚,每边外扩100;", subject="foundation"),
        candidate(
            3, "material.concrete.grade", "D1", "K1", "上部结构/基础顶面至标高7.750以下(含标高7.750): 柱、剪力墙C40,梁板C35",
            subject="column", value="C40", scope=parse_structural_scope("基础顶面至标高7.750以下(含标高7.750)"),
        ),
        candidate(
            4, "material.concrete.grade", "D1", "K2", "标高7.750以上: 梁板柱C35",
            subject="column", value="C35", scope=parse_structural_scope("标高7.750以上"),
        ),
        *extra,
    ]


def items(result: dict, member: int = 0) -> dict[str, dict]:
    return {item["parameter"]: item for item in result["data"]["members"][member]["items"]}


class MemberAgainstPlanTests(unittest.TestCase):
    def run_tool(self, parameters: dict, *, plan: bytes | None = None, reads=None, records=None) -> dict:
        inbox = MemoryPlanInbox([inbox_document(plan or plan_docx())])
        execute = make_member_against_plan_executor(
            plan_inbox=inbox, bound_index=GroundRows(records or ground()),
            image_reads=Reads(stored_table()) if reads is None else reads,
        )
        context = SimpleNamespace(scope=SCOPE, index=None, session_ref="s", action=None)
        return execute({"inbox_entry_id": ENTRY_ID, **parameters}, context)

    def test_slab_parameters_against_body_and_transcript(self) -> None:
        result = self.run_tool({"fact_refs": [SLAB_REF]})
        self.assertEqual(result["status"], "ok", result)
        found = items(result)
        verdicts = {name: item["verdict"] for name, item in found.items()}
        self.assertEqual(verdicts, {
            "板厚": NOT_MENTIONED, "板底标高": NOT_MENTIONED, "混凝土强度等级": PLAN_SCOPE_UNBOUND,
            "抗渗等级": NEEDS_REVIEW, "垫层强度等级": STATED_SAME, "垫层厚度": NOT_MENTIONED,
            "所在区域与轴范围": NOT_MENTIONED,
        })
        member = result["data"]["members"][0]
        self.assertEqual((member["mark"], member["drawings"], member["where"]), ("FB1", ["03/12", "04/12"], "泵房；轴 3~8/C~E"))
        self.assertEqual(found["板厚"]["evidence"], [
            {"drawing_id": "03/12", "fact_refs": [SLAB_REF], "handles": ["A1"], "note": "FB1 h=600"},
            {"drawing_id": "04/12", "fact_refs": [SLAB_REF], "handles": ["B1"], "note": "厚度为600mm"},
        ])
        self.assertNotIn("plan", found["板厚"])
        self.assertIn("板面标高 -2.500m", member["derived"][0])

        grade = found["混凝土强度等级"]
        (plan,) = grade["plan"]
        self.assertEqual((plan["said"], plan["object"], plan["tie"]), ("C35", "基础", "generic"))
        self.assertEqual((plan["source"], plan["label"]), ("image_transcript", TRANSCRIPT_LABEL))
        self.assertEqual((plan["section_path"], plan["place"]), ("1.3", "1.3 节第 1 张图片 r4c3"))
        self.assertEqual(grade["note"], "方案只写泛称“基础”，作用域未绑定到 FB1（泵房；轴 3~8/C~E）")

        cushion = found["垫层强度等级"]
        self.assertEqual(cushion["evidence"][0]["fact_refs"], ["ground.structure-extraction-candidate:" + "0" * 31 + "2@1"])
        self.assertEqual((cushion["plan"][0]["said"], cushion["plan"][0]["place"]), ("C15", "1.3 节第 1 张图片 r3c3"))
        self.assertEqual(found["垫层厚度"]["drawing_value"], "100mm")

        impermeability = found["抗渗等级"]
        self.assertEqual(impermeability["drawing_value"], "P6／P8")
        self.assertEqual([entry["handles"] for entry in impermeability["evidence"]], [["B2"], ["B3"]])
        self.assertTrue(impermeability["note"].startswith("图纸本身有不同说法：P6（04/12 B2）／P8（04/12 B3）"))
        (mixed,) = impermeability["plan"]
        self.assertEqual((mixed["tie"], mixed["uncertain"]), ("mixed", True))
        self.assertEqual(result["data"]["verdict_counts"],
                         {NOT_MENTIONED: 4, NEEDS_REVIEW: 1, PLAN_SCOPE_UNBOUND: 1, STATED_SAME: 1})
        self.assertEqual(
            result["summary"],
            "FB1：7 项参数，方案未写 4、需核对 1、作用域未绑定 1、写法相同 1；"
            "未写的每项记“方案未写”，作用域未绑定的记口径未声明（scope_mismatch）",
        )
        self.assertIn("基础筏板属大体积混凝土", member["plan_mentions"][0]["quote"])
        self.assertTrue(member["plan_mentions"][0]["paragraph_id"])

    def test_transcripts_off_leave_picture_values_unread(self) -> None:
        result = self.run_tool({"fact_refs": [SLAB_REF]}, reads=Reads(stored_table(), off="assist_off"))
        found = items(result)
        self.assertEqual(found["混凝土强度等级"]["verdict"], NOT_MENTIONED)
        self.assertIn("1 张图片转写未开启", found["混凝土强度等级"]["note"])
        self.assertEqual(result["data"]["plan_scope"]["transcripts"], "off")
        self.assertTrue(any("not_mentioned 只说明正文和已转写的图片里没写" in item for item in result["warnings"]))
        self.assertFalse(any(TRANSCRIPT_LABEL in item for item in result["warnings"]))

    def test_value_next_to_another_member_is_not_this_members(self) -> None:
        found = items(self.run_tool({"fact_refs": [SLAB_REF]}, plan=plan_docx("底板下设100厚垫层。")))
        self.assertEqual(found["板厚"]["verdict"], NOT_MENTIONED)
        self.assertEqual(found["垫层厚度"]["verdict"], STATED_SAME)
        self.assertEqual(found["垫层厚度"]["plan"][0]["tie"], "scoped")

    def test_named_and_kind_statements_can_differ(self) -> None:
        named = items(self.run_tool({"fact_refs": [SLAB_REF]}, plan=plan_docx("FB1筏板厚度为650mm。")))["板厚"]
        self.assertEqual((named["verdict"], named["plan"][0]["tie"]), (STATED_DIFFERENT, "named"))
        self.assertIn("方案点名写到本构件", named["note"])
        kind = items(self.run_tool({"fact_refs": [SLAB_REF]}, plan=plan_docx("筏板混凝土强度等级C30。")))["混凝土强度等级"]
        self.assertEqual((kind["verdict"], kind["plan"][0]["tie"]), (STATED_DIFFERENT, "kind"))
        self.assertIn("同类构件", kind["note"])
        both = items(self.run_tool({"fact_refs": [SLAB_REF]}, plan=plan_docx("筏板厚度600mm。", "筏板厚度为650mm。")))["板厚"]
        self.assertEqual(both["verdict"], NEEDS_REVIEW)
        named_first = items(self.run_tool({"fact_refs": [SLAB_REF]}, plan=plan_docx("筏板厚度600mm。", "FB1厚度为650mm。")))["板厚"]
        self.assertEqual((named_first["verdict"], named_first["plan"][0]["tie"]), (STATED_DIFFERENT, "named"))
        self.assertEqual(named_first["plan"][1]["tie"], "kind")
        self.assertIn("另有不分部位的“筏板”写 厚度600mm", named_first["note"])

    def test_same_value_under_a_generic_word_is_unbound(self) -> None:
        off = Reads(off="assist_off")
        for sentence, verdict, tie in (
            ("基础混凝土强度等级C35。", PLAN_SCOPE_UNBOUND, "generic"),
            ("地下构件混凝土强度等级C35。", PLAN_SCOPE_UNBOUND, "generic"),
            ("±0.000以下混凝土强度等级为C35。", PLAN_SCOPE_UNBOUND, "generic"),
            ("筏板混凝土强度等级C35。", STATED_SAME, "kind"),
            ("FB1混凝土强度等级C35。", STATED_SAME, "named"),
            ("泵房筏板混凝土强度等级C35。", STATED_SAME, "scoped"),
        ):
            with self.subTest(sentence=sentence):
                result = self.run_tool({"fact_refs": [SLAB_REF]}, plan=plan_docx(sentence), reads=off)
                grade = items(result)["混凝土强度等级"]
                self.assertEqual((grade["verdict"], grade["plan"][0]["tie"]), (verdict, tie))
                if verdict == PLAN_SCOPE_UNBOUND:
                    self.assertIn("作用域未绑定到 FB1", grade["note"])
                    self.assertIn("作用域未绑定 1", result["summary"])
                    self.assertNotIn("写法相同", result["summary"])

    def test_generic_or_mixed_statements_never_differ(self) -> None:
        off = Reads(off="assist_off")
        generic = items(self.run_tool({"fact_refs": [SLAB_REF]}, plan=plan_docx("基础混凝土C30。"), reads=off))
        self.assertEqual(generic["混凝土强度等级"]["verdict"], NEEDS_REVIEW)
        self.assertIn("作用域未绑定", generic["混凝土强度等级"]["note"])
        mixed = items(self.run_tool({"fact_refs": [SLAB_REF]}, plan=plan_docx("±0.000以下C40仅用于电梯基坑。"), reads=off))
        self.assertEqual(mixed["混凝土强度等级"]["verdict"], NEEDS_REVIEW)
        self.assertEqual(mixed["混凝土强度等级"]["plan"][0]["tie"], "mixed")

    def test_column_grade_follows_the_level_band(self) -> None:
        result = self.run_tool({"fact_refs": [COLUMN_REF, UPPER_COLUMN_REF]})
        lower, upper = items(result, 0), items(result, 1)
        self.assertEqual(lower["截面"]["verdict"], NOT_MENTIONED)
        self.assertEqual(lower["截面"]["evidence"], [
            {"drawing_id": "08/12", "fact_refs": [COLUMN_REF], "handles": ["S1"], "note": "700×700"},
        ])
        grade = lower["混凝土强度等级"]
        self.assertEqual((grade["verdict"], grade["drawing_value"]), (STATED_DIFFERENT, "C40"))
        self.assertEqual((grade["plan"][0]["tie"], grade["plan"][0]["place"]), ("scoped", "1.3 节第 1 张图片 r5c3"))
        self.assertEqual(grade["evidence"][0]["drawing_id"], "01/12")
        self.assertEqual(lower["标高段"]["verdict"], STATED_SAME)
        self.assertEqual((upper["混凝土强度等级"]["verdict"], upper["混凝土强度等级"]["drawing_value"]), (STATED_SAME, "C35"))
        self.assertEqual(upper["混凝土强度等级"]["plan"][0]["place"], "1.3 节第 1 张图片 r6c3")

        off = Reads(off="assist_off")
        apart = items(self.run_tool({"fact_refs": [COLUMN_REF]}, plan=plan_docx("标高7.750以上柱C35。"), reads=off))
        self.assertEqual(apart["混凝土强度等级"]["verdict"], NOT_MENTIONED)
        both = items(self.run_tool({"fact_refs": [COLUMN_REF]}, plan=plan_docx("柱混凝土强度等级C40。")))["混凝土强度等级"]
        self.assertEqual((both["verdict"], both["plan"][0]["place"]), (STATED_DIFFERENT, "1.3 节第 1 张图片 r5c3"))
        self.assertIn("另有不分部位的“柱”写 C40", both["note"])

        pair = {"fact_refs": [COLUMN_REF, UPPER_COLUMN_REF]}
        split = self.run_tool(pair, plan=plan_docx("柱混凝土强度等级C40，标高7.750以上为C35。"), reads=off)
        low, high = items(split, 0)["混凝土强度等级"], items(split, 1)["混凝土强度等级"]
        self.assertEqual((low["verdict"], low["plan"][0]["tie"]), (STATED_SAME, "kind"))
        self.assertEqual((high["verdict"], high["plan"][0]["tie"], high["plan"][0]["said"]), (STATED_SAME, "scoped", "C35"))
        self.assertIn("另有不分部位的“柱”写 C40", high["note"])
        qualified = self.run_tool(pair, plan=plan_docx("标高7.750以上的柱，混凝土强度等级C35。"), reads=off)
        self.assertEqual(items(qualified, 0)["混凝土强度等级"]["verdict"], NOT_MENTIONED)
        self.assertEqual(items(qualified, 1)["混凝土强度等级"]["plan"][0]["tie"], "scoped")

    def test_schedule_row_section(self) -> None:
        found = items(self.run_tool({"fact_refs": [ROW_REF]}, plan=plan_docx("KZ-2截面500×600。")))
        self.assertEqual((found["截面"]["verdict"], found["截面"]["drawing_value"]), (STATED_SAME, "500×600"))
        self.assertEqual(found["截面"]["plan"][0]["tie"], "named")
        self.assertEqual(found["截面"]["evidence"][0]["handles"], ["T2"])

    def test_lookup_by_mark(self) -> None:
        by_mark = self.run_tool({"mark": "fb01", "drawing_ids": ["03/12"]})
        self.assertEqual(by_mark["data"]["members"][0]["fact_ref"], SLAB_REF)
        column_on = self.run_tool({"mark": "KZ1", "drawing_ids": ["08/12"]})
        self.assertEqual([item["fact_ref"] for item in column_on["data"]["members"]], [COLUMN_REF])
        missing = self.run_tool({"mark": "QB7", "drawing_ids": ["03/12"]})
        self.assertEqual(missing["error"]["code"], "precondition_missing")
        self.assertIn("extract.slab_extractor（result_kind: instances, mark: QB7）", missing["error"]["recovery_hint"])
        retired = self.run_tool(
            {"fact_refs": [SLAB_REF]}, records=[fact(SLAB_REF, "slab_instance", slab(retired=True))],
        )
        self.assertEqual(retired["error"]["code"], "not_found")
        self.assertIn("撤回", retired["error"]["details"]["missing_refs"][0]["reason"])

    def test_a_foundation_slab_points_to_the_foundation_tool_after_the_standing_hints(self) -> None:
        tools = [hint["tool"] for hint in self.run_tool({"fact_refs": [SLAB_REF]})["next_hints"]]
        self.assertEqual(tools, ["review.findings.record", "plan.read", "extract.foundation_extractor"])
        column = [hint["tool"] for hint in self.run_tool({"fact_refs": [COLUMN_REF]})["next_hints"]]
        self.assertNotIn("extract.foundation_extractor", column)

    def test_input_checks(self) -> None:
        for parameters in ({}, {"fact_refs": [SLAB_REF], "mark": "FB1"}, {"fact_refs": [SLAB_REF], "drawing_id": "03/12"},
                           {"fact_refs": [SLAB_REF], "verdict": "x"}, {"fact_refs": []}):
            self.assertEqual(self.run_tool(parameters)["error"]["code"], "invalid_args", parameters)
        unknown = make_member_against_plan_executor(
            plan_inbox=MemoryPlanInbox([]), bound_index=GroundRows(ground()), image_reads=Reads(),
        )({"inbox_entry_id": ENTRY_ID, "fact_refs": [SLAB_REF]}, None)
        self.assertEqual(unknown["error"]["code"], "not_found")

    def test_budget_drops_members_before_overflowing(self) -> None:
        refs = [SLAB_REF, COLUMN_REF, UPPER_COLUMN_REF, ROW_REF]
        whole = self.run_tool({"fact_refs": refs})
        self.assertEqual((whole["status"], whole["counts"]["returned"]), ("ok", 4))
        self.assertLessEqual(host_rendered_bytes(whole), member_plan_tools.RESPONSE_BUDGET)
        budget = host_rendered_bytes(self.run_tool({"fact_refs": refs[:1]})) + 1_000
        with mock.patch.object(member_plan_tools, "RESPONSE_BUDGET", budget):
            cut = self.run_tool({"fact_refs": refs})
        self.assertEqual(cut["status"], "truncated")
        self.assertLess(cut["counts"]["returned"], 4)
        self.assertEqual(cut["data"]["members"][0]["fact_ref"], SLAB_REF)
        self.assertLessEqual(host_rendered_bytes(cut), budget)
        self.assertTrue(any("只给了前" in item for item in cut["warnings"]))

    def test_registered_read_only_with_hints(self) -> None:
        (spec,) = [spec for spec, _disposition, _enabled in _catalog_specs() if spec.capability_id == MEMBER_AGAINST_PLAN_ID]
        self.assertTrue(spec.read_only and spec.deterministic)
        resolved, executor = build_capability_registry(None).resolve(MEMBER_AGAINST_PLAN_ID, "1.0.0")
        self.assertEqual(resolved.capability_id, MEMBER_AGAINST_PLAN_ID)
        self.assertTrue(getattr(executor, "read_only", False))
        constitution = json.loads((REPO_ROOT / "cdm_ir" / "skills" / "specs" / "constitution.grounded.json").read_text("utf-8"))
        self.assertIn(MEMBER_AGAINST_PLAN_ID, json.dumps(constitution, ensure_ascii=False))
        dsh = (REPO_ROOT / "desktop" / "dsh" / "plugins" / "cad-tools" / "src" / "catalog.ts").read_text("utf-8")
        self.assertIn(f"'{MEMBER_AGAINST_PLAN_ID}'", dsh)
        renderer = (REPO_ROOT / "desktop" / "renderer" / "src" / "chat-dsh" / "envelopeView.ts").read_text("utf-8")
        self.assertIn(f'"{MEMBER_AGAINST_PLAN_ID}": "构件参数对方案"', renderer)
        hint = load_l2_hint(MEMBER_AGAINST_PLAN_ID)
        self.assertIn("# do_not", hint)
        for phrase in ("missing_in_plan", "作用域未绑定", "图片转写·待核对", "不直接记冲突"):
            self.assertIn(phrase, hint)
        flow = load_l2_hint("review.full_plan_against_drawings").split("# do_not", 1)[0]
        members = flow[flow.index("\n4) "):flow.index("\n5) ")]
        self.assertIn("review.member_against_plan", members)
        self.assertIn("not_mentioned 的每一项都记方案缺项（missing_in_plan）", members)


if __name__ == "__main__":
    unittest.main()
