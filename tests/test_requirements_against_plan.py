"""review.requirements_against_plan (unittest, in-memory Ground and plans only).

Drawing requirements by category against the plan's clauses of the same category. For every topic at least
three cases the tool must report (written differently, written for part of the scope only, the plan's value
bound to no member, not written) and three it must not: the plan agrees while a trap sits next to it (another
quantity in the same sentence, another member's value, a fallback default, a condition, site works, a pump
pipe's chair, an old class name). Then, rule by rule with at least three of each kind: every clause keeps its
own scope and a line going on from the one before takes that one's subject; a grade bound to members is
answered by a sentence binding them, a material list or a legend settles nothing; one agreement does not hide
another place, an added condition or an unnamed part; a plan default (设计未注明时…) yields to the drawing's
value, shown for review where it differs and never as unwritten; a drawing condition is tried against the
extracted members and the seismic grade, and a template sheet's note waits for applicability. Then: the length a
seismic grade gives the beam ends and plan values for other grades; bar counts and diameters written in words;
a stored picture transcript and transcripts
switched off; drawing values that disagree; paging, the response budget and input checks; and the
registration in catalog, constitution, DSH, renderer and the review flow.

Run::
    python -m unittest tests.test_requirements_against_plan -v
"""

from __future__ import annotations

import hashlib
import io
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple
from unittest import mock

from docx import Document
from PIL import Image

from cdm_ir.capabilities import requirement_plan_tools
from cdm_ir.capabilities.catalog import _catalog_specs
from cdm_ir.capabilities.column_slab_tools import SLAB_INSTANCE_KIND, SLAB_PANEL_KIND
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.requirement_plan_tools import (
    CHECK_APPLICABILITY,
    NEEDS_REVIEW,
    NOT_APPLICABLE,
    NOT_MENTIONED,
    PLAN_COVERS_SUBSET,
    PLAN_SCOPE_UNBOUND,
    RECORD_AS,
    REQUIREMENTS_AGAINST_PLAN_ID,
    STATED_DIFFERENT,
    STATED_SAME,
    TOPICS,
    make_requirements_against_plan_executor,
    topic_items,
)
from cdm_ir.disciplines.structure.extractors.contracts import make_candidate, make_source, make_subject
from cdm_ir.kernel import RecordScope
from cdm_ir.plan.image_transcripts import TRANSCRIPT_LABEL, StoredTranscript
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox, parse_inbox_document_cached
from cdm_ir.vnext.desktop_bridge.sessions import load_l2_hint
from cdm_ir.vnext.ports import build_capability_registry

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECT_REF = "project:requirement-plan"
SCOPE = RecordScope(project_ref=PROJECT_REF)
ENTRY_ID = "inbox:reference:fedcba9876543210"
SHEETS = {"D1": "01/20", "D2": "02/20", "D3": "03/20"}
REPORTED = (STATED_DIFFERENT, PLAN_COVERS_SUBSET, PLAN_SCOPE_UNBOUND, NOT_MENTIONED)
TEMPLATE = "危险性较大的分部分项工程专项设计说明"
PART_SHEET = "人防区筏板基础平面图"


def picture_png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (360, 240), (235, 235, 235)).save(buffer, format="PNG")
    return buffer.getvalue()


PNG = picture_png()


def plan_docx(*paragraphs: str, picture: bool = False) -> bytes:
    document = Document()
    document.add_paragraph("某工程施工方案", style="Title")
    document.add_paragraph("一、施工要求", style="Heading 1")
    document.add_paragraph("1.1 一般规定", style="Heading 2")
    if picture:
        document.add_paragraph("各部位钢筋保护层厚度详见下表:")
        document.add_picture(io.BytesIO(PNG))
    for text in paragraphs:
        document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def inbox_document(data: bytes) -> InboxDocument:
    return InboxDocument(
        entry_id=ENTRY_ID, stored_name="file.docx", title="某工程施工方案",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), original_name="某工程施工方案.docx",
        suffix=".docx", data=data, received_at="2026-11-12T00:00:00+00:00",
    )


def stored_table(rows) -> StoredTranscript:
    return StoredTranscript(
        record_id="assist:plan.image_transcribe:test@1", revision=1, sha256=hashlib.sha256(PNG).hexdigest(),
        image_kind="table", rows=tuple(tuple(row) for row in rows), free_text=(), illegible=False,
        uncertain=(), prompt_version="test", model=None, call_ref=None, flags=(), transcribed_at=None,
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


def record_id(number: int) -> str:
    return f"ground.structure-extraction-candidate:{number:032d}@1"


def note(number: int, text: str, drawing: str = "D1", *, handle: str = "", title: str | None = None) -> dict:
    made = make_candidate(
        "structure_general_rules", record_kind="rule", subject=make_subject("general"), property_name="note.general",
        value=None, raw_text=text,
        source=make_source(
            drawing_id=f"sheet:{drawing}", drawing_number=drawing, drawing_title=title, source_refs=[record_id(number)],
            handle=handle or f"H{number}", locator={"title_block_drawing_number": SHEETS[drawing], "clause_text": text},
        ),
    )
    return {
        "record_id": record_id(number), "stable_key": record_id(number).rsplit("@", 1)[0], "revision": 1,
        "fact_kind": "structure_extraction_candidate", "scope": {"project_ref": PROJECT_REF},
        "value": {"candidate": made, "publication_status": "active"},
    }


def notes(*texts: str) -> list[dict]:
    return [note(number, text) for number, text in enumerate(texts, 1)]


def lines(*texts: str, step: int = 1) -> list[dict]:
    """Text lines of one sheet with consecutive handles (``step`` 1) as a drawing writes a split paragraph."""

    return [note(number, text, handle=f"{0x1A0 + (number - 1) * step:X}") for number, text in enumerate(texts, 1)]


def slab(number: int, kind: str, thickness: float, mark: str = "", *, panel: bool = False) -> dict:
    """A slab fact as the column-slab extractor writes it: an instance (raft BPB1) or a floor panel."""

    if panel:
        fact_kind, value = SLAB_PANEL_KIND, {"classification": {"value": kind}, "thickness_mm": {"value": thickness}}
    else:
        fact_kind, value = SLAB_INSTANCE_KIND, {"slab_kind": kind, "thickness_mm": thickness, "mark": mark}
    key = f"ground.{fact_kind.replace('_', '-')}:{number:032d}"
    return {"record_id": f"{key}@1", "stable_key": key, "revision": 1, "fact_kind": fact_kind,
            "scope": {"project_ref": PROJECT_REF}, "value": value}


class Case(NamedTuple):
    topic: str
    name: str
    drawing: tuple[str, ...]
    plan: tuple[str, ...]
    facet: str
    shown: str  # a piece of the item's requirement text, or "" for the facet's only item
    verdict: str


ROOMS_EXCEPTED = "地下室防水等级为二级,但变电站、配电室为一级。"

CASES = (
    # ----- concrete cover: by member kind, environment and face
    Case("concrete_cover", "梁柱取值不同", ("梁、柱的混凝土保护层厚度为25mm。",), ("梁、柱的钢筋保护层厚度按20mm控制。",),
         "保护层厚度", "", STATED_DIFFERENT),
    Case("concrete_cover", "方案只写了板", ("板、墙的混凝土保护层厚度为15mm。",), ("板的保护层厚度为15mm。",),
         "保护层厚度", "", PLAN_COVERS_SUBSET),
    Case("concrete_cover", "方案取值没绑定构件", ("楼梯的混凝土保护层厚度为20mm。",), ("钢筋的保护层厚度为20mm。",),
         "保护层厚度", "", PLAN_SCOPE_UNBOUND),
    Case("concrete_cover", "方案没写迎土面", ("基础底板迎土面钢筋保护层厚度为40mm。",), ("钢筋绑扎前应清除表面油污。",),
         "保护层厚度", "", NOT_MENTIONED),
    Case("concrete_cover", "同句垫层厚度不当保护层", ("基础的混凝土保护层厚度为40mm。",),
         ("基础的保护层厚度为40mm,基础垫层厚度为100mm。",), "保护层厚度", "", STATED_SAME),
    Case("concrete_cover", "楼梯板取值不碰外墙迎水面", ("地下室外墙迎水面钢筋保护层厚度为50mm。",),
         ("地下室外墙迎水面钢筋保护层厚度为50mm;楼梯板的保护层厚度为20mm。",), "保护层厚度", "", STATED_SAME),
    Case("concrete_cover", "设计未注明时的默认值不算", ("板的混凝土保护层厚度为15mm。",),
         ("设计未注明时,板的保护层厚度取20mm。", "板的保护层厚度为15mm。"), "保护层厚度", "", STATED_SAME),
    # ----- connection by member and diameter, joint position
    Case("rebar_connection", "柱纵筋连接方式不同", ("框架柱纵向钢筋采用机械连接。",), ("框架柱纵向钢筋采用绑扎搭接。",),
         "连接方式", "", STATED_DIFFERENT),
    Case("rebar_connection", "方案没写接头位置", ("梁上部钢筋的接头应设在跨中1/3范围内。",), ("钢筋下料前应核对配料单。",),
         "接头位置", "", NOT_MENTIONED),
    Case("rebar_connection", "连接方式没绑定构件", ("剪力墙竖向钢筋采用电渣压力焊。",), ("钢筋连接采用电渣压力焊。",),
         "连接方式", "", PLAN_SCOPE_UNBOUND),
    Case("rebar_connection", "直螺纹属于机械连接", ("框架梁纵向钢筋采用机械连接。",),
         ("框架梁纵向钢筋采用直螺纹套筒连接,接头按验收批取样送检。",), "连接方式", "", STATED_SAME),
    Case("rebar_connection", "条件句不当要求", ("轴心受拉构件的纵向钢筋不得采用绑扎搭接。",),
         ("轴心受拉构件的纵向钢筋严禁采用绑扎搭接。", "当采用绑扎搭接时,搭接长度范围内箍筋应加密。"), "连接方式", "", STATED_SAME),
    Case("rebar_connection", "接头设在支座不违反不得设在跨中", ("板下部钢筋接头不得设在跨中。",),
         ("板下部钢筋的接头设在支座处。",), "接头位置", "", STATED_SAME),
    # ----- lap and anchorage lengths and their basis
    Case("lap_anchorage", "图集版本不同", ("纵向受拉钢筋的锚固长度按22G101-1取值。",), ("纵向受拉钢筋的锚固长度按16G101-1取值。",),
         "锚固长度取值依据", "", STATED_DIFFERENT),
    Case("lap_anchorage", "搭接长度偏小", ("受压钢筋的搭接长度不应小于200mm。",), ("受压钢筋的搭接长度不应小于150mm。",),
         "搭接长度", "", STATED_DIFFERENT),
    Case("lap_anchorage", "方案没写外墙搭接", ("地下室外墙水平钢筋的搭接长度为1.2laE。",), ("钢筋进场应附出厂合格证。",),
         "搭接长度", "", NOT_MENTIONED),
    Case("lap_anchorage", "伸入支座的锚固", ("梁纵向钢筋的锚固长度不小于laE。",), ("梁纵向钢筋伸入支座的锚固长度不小于laE。",),
         "锚固长度", "", STATED_SAME),
    Case("lap_anchorage", "同句箍筋间距不当搭接长度", ("受压钢筋的搭接长度不应小于200mm。",),
         ("受压钢筋的搭接长度不应小于200mm,搭接范围内箍筋间距不大于100mm。",), "搭接长度", "", STATED_SAME),
    Case("lap_anchorage", "卷材搭接不是钢筋搭接", ("钢筋的搭接长度不应小于300mm。",),
         ("钢筋的搭接长度不应小于300mm。", "防水卷材的搭接长度不小于100mm。"), "搭接长度", "", STATED_SAME),
    # ----- opening reinforcement
    Case("opening_reinforcement", "补强筋规格不同", ("洞口两侧各设2Φ16补强钢筋。",), ("洞口两侧各设2Φ14补强钢筋。",),
         "洞口补强钢筋", "", STATED_DIFFERENT),
    Case("opening_reinforcement", "方案只写了板洞", ("墙、板洞口每边加设2Φ14补强钢筋。",), ("板洞口每边加设2Φ14补强钢筋。",),
         "洞口补强钢筋", "", PLAN_COVERS_SUBSET),
    Case("opening_reinforcement", "方案没写小洞口绕过", ("洞口尺寸不大于300mm时,钢筋绕过洞边,不得截断。",), ("洞口位置按图纸预留。",),
         "小洞口钢筋绕过", "", NOT_MENTIONED),
    Case("opening_reinforcement", "窗台梁配筋不当补强筋", ("洞口两侧各设2Φ16补强钢筋。",),
         ("洞口两侧各设2Φ16补强钢筋。", "窗台梁位于洞口下方,纵筋为2Φ12。"), "洞口补强钢筋", "", STATED_SAME),
    Case("opening_reinforcement", "洞边构造柱阈值一致", ("宽度不小于2.4m的门窗洞口两侧应设构造柱。",),
         ("门窗洞口宽度不小于2.4m时,洞口两侧设构造柱。",), "洞边构造柱", "", STATED_SAME),
    Case("opening_reinforcement", "补强筋距洞边一致", ("补强钢筋距洞边50mm设置。",), ("补强钢筋距洞边50mm设置,并伸过洞边锚固。",),
         "补强筋距洞边", "", STATED_SAME),
    # ----- seismic grade and the values that follow it
    Case("seismic_values", "抗震等级不同", ("本工程框架抗震等级为二级。",), ("本工程框架抗震等级为三级。",),
         "抗震等级", "", STATED_DIFFERENT),
    Case("seismic_values", "方案没写设防烈度", ("本工程抗震设防烈度为7度。",), ("钢筋加工在加工棚内集中进行。",),
         "抗震设防烈度", "", NOT_MENTIONED),
    Case("seismic_values", "加密区长度不是三级的取值", ("本工程框架抗震等级为三级。",), ("框架梁箍筋加密区长度为2hb。",),
         "箍筋加密区长度", "1.5hb", STATED_DIFFERENT),
    Case("seismic_values", "设防类别一致", ("本工程抗震设防类别为丙类。",), ("本工程抗震设防类别为丙类,钢筋加工按规范执行。",),
         "抗震设防类别", "", STATED_SAME),
    Case("seismic_values", "一级时的取值不当本工程等级", ("本工程框架抗震等级为三级。",),
         ("抗震等级为一级时,框架梁箍筋加密区长度取2hb且不小于500mm。", "本工程框架抗震等级为三级。"), "抗震等级", "", STATED_SAME),
    Case("seismic_values", "实测强屈比一致",
         ("抗震等级为一、二、三级的框架,纵向受力钢筋抗拉强度实测值与屈服强度实测值的比值不应小于1.25。",),
         ("纵向受力钢筋的抗拉强度实测值与屈服强度实测值的比值不小于1.25。",), "抗震钢筋实测性能", "", STATED_SAME),
    # ----- supports and locators, bound to a member
    Case("bar_supports", "厚底板支架类型不同", ("厚度大于1m的底板上层钢筋采用角钢支架。",),
         ("厚度大于1m的底板上层钢筋采用钢筋马凳支撑。",), "马凳与钢筋支架", "", STATED_DIFFERENT),
    Case("bar_supports", "马凳间距偏大", ("马凳筋间距不大于1000mm。",), ("马凳筋间距为1500mm。",),
         "马凳与钢筋支架", "间距", STATED_DIFFERENT),
    Case("bar_supports", "马凳只写间距不说构件", ("楼板上层钢筋下设马凳筋,间距1000mm。",), ("马凳筋间距1000mm。",),
         "马凳与钢筋支架", "间距", PLAN_SCOPE_UNBOUND),
    Case("bar_supports", "方案没写梯子筋", ("剪力墙竖向钢筋设置梯子筋。",), ("钢筋绑扎完成后报监理验收。",),
         "梯子筋", "", NOT_MENTIONED),
    Case("bar_supports", "梯子筋一致", ("剪力墙竖向钢筋设置梯子筋。",), ("剪力墙竖向钢筋设置梯子筋,间距1500mm。",),
         "梯子筋", "", STATED_SAME),
    Case("bar_supports", "泵管铁马凳不算", ("楼板上层钢筋采用马凳筋支撑。",),
         ("楼板上层钢筋采用马凳筋支撑。", "泵管下设铁马凳支撑。"), "马凳与钢筋支架", "", STATED_SAME),
    Case("bar_supports", "马凳直径一致", ("马凳筋采用Φ12钢筋。",), ("马凳筋采用Φ12钢筋制作。",),
         "马凳与钢筋支架", "Φ12", STATED_SAME),
    # ----- rebar grades
    Case("rebar_grade", "材料表少了E", ("框架梁纵向受力钢筋采用HRB400E钢筋。",), ("钢筋材料:HRB400、HPB300。",),
         "钢筋牌号", "HRB400E", PLAN_SCOPE_UNBOUND),
    Case("rebar_grade", "材料表缺HPB300", ("图中未注明的钢筋为HPB300。",), ("主要钢筋采用HRB400E。",),
         "钢筋牌号", "HPB300", NOT_MENTIONED),
    Case("rebar_grade", "方案没写牌号", ("吊环采用HPB300钢筋。",), ("钢筋进场后分类堆放。",),
         "钢筋牌号", "HPB300", NOT_MENTIONED),
    Case("rebar_grade", "构件绑定的牌号一致", ("框架梁纵向受力钢筋采用HRB400E钢筋。",),
         ("框架梁纵向受力钢筋采用HRB400E,箍筋采用HPB300。",), "钢筋牌号", "HRB400E", STATED_SAME),
    Case("rebar_grade", "加工规定写了默认牌号", ("图中未注明的钢筋为HPB300。",), ("HPB300钢筋末端应作180°弯钩。",),
         "钢筋牌号", "HPB300", STATED_SAME),
    Case("rebar_grade", "旧称不碍材料表", ("图中未注明的钢筋为HPB300。",), ("钢筋材料:HRB400E、HPB300。", "Ⅰ级钢筋末端作180°弯钩。"),
         "钢筋牌号", "HPB300", STATED_SAME),
    # ----- concrete strength and impermeability
    Case("concrete_grade", "柱墙强度不同", ("柱、墙混凝土强度等级为C40。",), ("柱、墙混凝土强度等级为C35。",),
         "混凝土强度等级", "", STATED_DIFFERENT),
    Case("concrete_grade", "方案没写抗渗", ("地下室外墙抗渗等级为P8。",), ("混凝土浇筑前清理模板内杂物。",),
         "抗渗等级", "", NOT_MENTIONED),
    Case("concrete_grade", "方案只写了基础", ("基础及地下室外墙混凝土强度等级为C35。",), ("基础混凝土强度等级为C35。",),
         "混凝土强度等级", "", PLAN_COVERS_SUBSET),
    Case("concrete_grade", "梁板一致", ("梁、板混凝土强度等级为C30。",), ("梁、板采用C30混凝土。",),
         "混凝土强度等级", "", STATED_SAME),
    Case("concrete_grade", "临时道路垫层不算", ("垫层混凝土强度等级为C15。",),
         ("垫层采用C15混凝土。", "临时道路垫层采用C25混凝土。"), "混凝土强度等级", "", STATED_SAME),
    Case("concrete_grade", "条件句的等级不算", ("梁、板混凝土强度等级为C30。",),
         ("梁、板混凝土强度等级为C30。", "当梁、板混凝土强度等级不大于C25时,保护层厚度增加5mm。"), "混凝土强度等级", "", STATED_SAME),
    # ----- waterproofing grade by place, some rooms given another
    Case("waterproof_grade", "例外房间方案统一写", (ROOMS_EXCEPTED,), ("地下防水等级为二级。",),
         "防水等级", "一级", PLAN_SCOPE_UNBOUND),
    Case("waterproof_grade", "其他一级房间也读出", ("地下室防水等级为二级,档案室及通信机房为一级。",),
         ("地下防水等级为二级。",), "防水等级", "一级", PLAN_SCOPE_UNBOUND),
    Case("waterproof_grade", "防水等级不同", ("屋面防水等级为一级。",), ("屋面防水等级为二级。",),
         "防水等级", "", STATED_DIFFERENT),
    Case("waterproof_grade", "方案只写了一个房间", ("变电所、配电间防水等级为一级。",), ("变电所防水等级为一级。",),
         "防水等级", "", PLAN_COVERS_SUBSET),
    Case("waterproof_grade", "方案没写防水等级", ("地下室防水等级为二级。",), ("地下室外墙采用防水混凝土。",),
         "防水等级", "", NOT_MENTIONED),
    Case("waterproof_grade", "统一值对得上其余部分", (ROOMS_EXCEPTED,), ("地下防水等级为二级。",),
         "防水等级", "二级", STATED_SAME),
    Case("waterproof_grade", "例外房间写到了", (ROOMS_EXCEPTED,), ("地下防水等级为二级,变电站、配电室防水等级为一级。",),
         "防水等级", "一级", STATED_SAME),
    Case("waterproof_grade", "一级防水的写法", ("屋面防水等级为一级。",), ("屋面按一级防水设防。",),
         "防水等级", "", STATED_SAME),
    Case("waterproof_grade", "抗渗等级不当防水等级", ("地下室防水等级为二级。",),
         ("地下室防水等级为二级,防水混凝土抗渗等级为P8,框架抗震等级为三级。",), "防水等级", "", STATED_SAME),
)


class Rule(NamedTuple):
    rule: str
    name: str
    topic: str
    records: list
    plan: tuple[str, ...]
    facet: str
    shown: str
    verdict: str
    scope: str = ""  # the item's scope, where the case is about it
    then: str = ""  # check_applicability: the verdict should the note apply


SPLIT = "基础、外墙等与土壤接触处混凝土抗渗等级P8，顶板、梁混凝土抗渗等级P6。"
LEAD, GOES_ON = "受拉钢筋绑扎搭接长度为1.2laE,", "且不应小于300mm。"
LABELLED = "楼梯间设构造柱,截面240x240,集水坑:抗渗等级P8。"
OPENING_BARS = "洞口两侧各设2Φ14补强钢筋。"
DEFAULT_BARS = "设计未注明时,洞口两侧各配置2根直径不小于12mm的补强钢筋。"
COVER_BY_ENV = ("环境类别为一类时,板的混凝土保护层厚度为15mm。", "环境类别为二a时,板的混凝土保护层厚度为20mm。")
THICK_RAFT = "厚度大于1500mm的底板上层钢筋采用角钢支架。"
BAND = "直径d>25的纵向钢筋宜采用冷挤压连接。"
THREADED_FROM_18 = "框架梁纵向钢筋直径≥18mm时采用直螺纹连接。"
WET_FACE = "地下室外墙迎水面钢筋保护层厚度为50mm。"
NOTHING = ("钢筋进场应验收。",)
HELD_BACK = (STATED_SAME, NOT_APPLICABLE)

RULES = (
    # ----- every clause keeps its own scope; a line going on from the one before takes that one's subject
    Rule("clauses", "前半句的范围不丢", "concrete_grade", notes(SPLIT), ("顶板、梁混凝土抗渗等级为P6。",),
         "抗渗等级", "P8", NOT_MENTIONED, "基础、外墙；迎水（土）面"),
    Rule("clauses", "句末句点不吞等级", "concrete_grade", notes("地下室外墙混凝土抗渗等级P8."), NOTHING,
         "抗渗等级", "P8", NOT_MENTIONED),
    Rule("clauses", "续行带上一行的范围", "lap_anchorage", lines(LEAD, GOES_ON), ("受拉钢筋绑扎搭接长度为1.2laE。",),
         "搭接长度", "300", NOT_MENTIONED, "受拉钢筋；绑扎搭接接头"),
    Rule("clauses", "标签子句不沾前句构件", "concrete_grade", notes(LABELLED), NOTHING, "抗渗等级", "P8", NOT_MENTIONED, "集水坑"),
    Rule("clauses", "两半句都写了", "concrete_grade", notes(SPLIT),
         ("基础、外墙等与土壤接触处混凝土抗渗等级为P8。", "顶板、梁混凝土抗渗等级为P6。"), "抗渗等级", "P8", STATED_SAME),
    Rule("clauses", "续行的下限写了", "lap_anchorage", lines(LEAD, GOES_ON), ("受拉钢筋绑扎搭接长度为1.2laE,且不得小于300mm。",),
         "搭接长度", "300", STATED_SAME),
    Rule("clauses", "新起一句不并入上一行", "lap_anchorage", lines(LEAD, "受压钢筋绑扎搭接长度不应小于200mm。"),
         ("受压钢筋绑扎搭接长度不应小于200mm。",), "搭接长度", "200", STATED_SAME),
    Rule("clauses", "标签部位写到了", "concrete_grade", notes(LABELLED), ("集水坑混凝土抗渗等级为P8。",), "抗渗等级", "P8", STATED_SAME),
    # ----- a grade bound to members is answered by a sentence binding them; a list or a legend settles nothing
    Rule("grades", "材料表列了牌号没绑定构件", "rebar_grade", notes("仅框架柱纵向钢筋采用HRB500E。"),
         ("钢筋材料:HRB400E、HRB500E、HPB300。",), "钢筋牌号", "HRB500E", PLAN_SCOPE_UNBOUND),
    Rule("grades", "材料表无E也没绑定构件", "rebar_grade", notes("框架梁、框架柱的纵向受力钢筋采用带E的钢筋。"),
         ("钢筋材料:HRB400、HPB300。",), "钢筋牌号", "带E", PLAN_SCOPE_UNBOUND),
    Rule("grades", "加工规定不算绑定", "rebar_grade", notes("箍筋采用HPB300钢筋。"), ("HPB300钢筋末端应作180°弯钩。",),
         "钢筋牌号", "HPB300", PLAN_SCOPE_UNBOUND),
    Rule("grades", "图纸只有符号约定", "rebar_grade", notes("Φ为HRB335级钢筋，fy=300N/mm²。"), ("钢筋材料:HRB400E。",),
         "钢筋牌号", "HRB335", NEEDS_REVIEW),
    Rule("grades", "带E对E牌号", "rebar_grade", notes("框架柱纵向钢筋采用带E的钢筋。"), ("框架柱纵向钢筋采用HRB400E。",),
         "钢筋牌号", "带E", STATED_SAME),
    Rule("grades", "全部钢筋一个牌号", "rebar_grade", notes("框架梁纵向受力钢筋采用HRB400E钢筋。"), ("本工程钢筋均采用HRB400E。",),
         "钢筋牌号", "HRB400E", STATED_SAME),
    Rule("grades", "表注并入范围句", "rebar_grade", notes("抗震框架梁纵筋采用带E钢筋。", "表中Φ为HRB400E钢筋，fy=360N/mm²。"),
         ("框架梁纵筋采用HRB400E。",), "钢筋牌号", "", STATED_SAME),
    # ----- one agreement does not hide another place, an added condition or a part the plan does not name
    Rule("agreement", "方案另一处写法不同", "rebar_connection", notes("钢筋机械连接应采用A级接头。"),
         ("钢筋机械连接应采用A级接头。", "上述接头等级为Ⅰ级。"), "机械连接接头等级", "", NEEDS_REVIEW),
    Rule("agreement", "方案另设直径条件", "rebar_connection", notes("框架梁纵向钢筋采用机械连接。"),
         ("框架梁纵向钢筋直径≥18mm时采用直螺纹套筒连接。",), "连接方式", "", NEEDS_REVIEW),
    Rule("agreement", "方案一律不分条件", "rebar_connection", notes("直径不小于25mm的框架柱纵筋采用机械连接。"),
         ("框架柱纵筋一律采用机械连接。",), "连接方式", "", NEEDS_REVIEW),
    Rule("agreement", "部位图的值方案没写到部位", "concrete_grade", [note(1, "筏板混凝土强度等级为C30。", title=PART_SHEET)],
         ("地下室基础混凝土强度等级为C30。",), "混凝土强度等级", "", PLAN_SCOPE_UNBOUND, "筏板；人防"),
    Rule("agreement", "方案自相矛盾", "concrete_cover", notes("柱的混凝土保护层厚度为30mm。", "梁的混凝土保护层厚度为25mm。"),
         ("柱的保护层厚度为30mm。", "梁、柱的保护层厚度为25mm。"), "保护层厚度", "30mm", NEEDS_REVIEW),
    Rule("agreement", "两处都一致", "rebar_connection", notes("框架梁纵向钢筋采用机械连接。"),
         ("框架梁纵向钢筋采用机械连接。", "框架梁纵向钢筋接头采用直螺纹套筒连接。"), "连接方式", "", STATED_SAME),
    Rule("agreement", "条件与图纸相同", "rebar_connection", notes("直径不小于25mm的框架柱纵筋采用机械连接。"),
         ("框架柱纵筋直径不小于25mm时采用机械连接。",), "连接方式", "", STATED_SAME),
    Rule("agreement", "一般与例外分开写", "concrete_cover", notes("屋面板的混凝土保护层厚度为20mm。", "板的混凝土保护层厚度为15mm。"),
         ("屋面板的保护层厚度为20mm,板的保护层厚度为15mm。",), "保护层厚度", "20mm", STATED_SAME),
    Rule("agreement", "图纸没条件时一律无妨", "rebar_connection", notes("框架柱纵筋采用机械连接。"),
         ("框架柱纵筋一律采用机械连接。",), "连接方式", "", STATED_SAME),
    Rule("agreement", "写到了部位", "concrete_grade", [note(1, "筏板混凝土强度等级为C30。", title=PART_SHEET)],
         ("人防区筏板混凝土强度等级为C30。",), "混凝土强度等级", "", STATED_SAME),
    Rule("agreement", "默认规定的条件不算另设", "opening_reinforcement", notes("洞口补强筋净距30mm。"),
         ("设计未注明时,边长大于300mm小于1000mm的洞口补强钢筋之间的净距为30mm。",), "补强筋净距", "", STATED_SAME),
    # ----- a drawing value held under a condition (face, environment, diameter band, rooms excepted) against one plan value
    Rule("conditions", "迎水面另有取值方案统一写", "concrete_cover", notes(WET_FACE), ("地下室外墙钢筋保护层厚度为25mm。",),
         "保护层厚度", "", PLAN_SCOPE_UNBOUND),
    Rule("conditions", "直径段上做法相反", "rebar_connection", notes(BAND), (THREADED_FROM_18,), "连接方式", "", STATED_DIFFERENT),
    Rule("conditions", "专条与图纸不同通则照写", "rebar_connection", notes(BAND), (BAND, THREADED_FROM_18),
         "连接方式", "", STATED_DIFFERENT),
    Rule("conditions", "保护层只对一个环境类别", "concrete_cover", notes(*COVER_BY_ENV), ("楼梯板的保护层厚度为20mm。",),
         "保护层厚度", "", PLAN_COVERS_SUBSET),
    Rule("conditions", "读不出的例外房间留给复核", "waterproof_grade", notes("地下室防水等级为二级,但储藏间、泵房为一级。"),
         ("地下防水等级为二级。",), "防水等级", "一级", NEEDS_REVIEW),
    Rule("conditions", "迎水面分开写了", "concrete_cover", notes(WET_FACE), (WET_FACE, "地下室外墙内侧钢筋保护层厚度为25mm。"),
         "保护层厚度", "", STATED_SAME),
    Rule("conditions", "直径段做法相同", "rebar_connection", notes(BAND), ("直径d>25的纵向钢筋采用冷挤压连接。",),
         "连接方式", "", STATED_SAME),
    Rule("conditions", "另一直径段不拿来比", "rebar_connection", notes(BAND),
         ("直径d>25的纵向钢筋采用冷挤压连接。", "直径d≤25的纵向钢筋采用直螺纹连接。"), "连接方式", "", STATED_SAME),
    Rule("conditions", "其它部分不拿例外房间比", "waterproof_grade",
         notes("地下室中如有变电所,则其防水等级为一级;", "地下室其它部分的防水等级为二级。"),
         ("地下室变电所防水等级为一级,地下室防水等级为二级。",), "防水等级", "二级", STATED_SAME, "地下室（变电所除外）"),
    # ----- a plan default (设计未注明时…) yields to the drawing's value: shown for review where it differs
    Rule("defaults", "默认补强筋与图纸注明不同", "opening_reinforcement", notes(OPENING_BARS), (DEFAULT_BARS,),
         "洞口补强钢筋", "", NEEDS_REVIEW),
    Rule("defaults", "默认保护层与图纸注明不同", "concrete_cover", notes("板的混凝土保护层厚度为15mm。"),
         ("设计未注明时,板的保护层厚度取20mm。",), "保护层厚度", "", NEEDS_REVIEW),
    Rule("defaults", "按环境类别的默认值不同", "concrete_cover", notes(*COVER_BY_ENV),
         ("设计未注明时,一类环境中板的保护层厚度取20mm。",), "保护层厚度", "", NEEDS_REVIEW),
    Rule("defaults", "默认做法没写构件", "opening_reinforcement", notes("剪力墙洞口两侧暗柱配6Φ16补强钢筋。"),
         ("设计未注明时,洞口每边配置2根直径不小于12mm的补强钢筋。",), "洞口补强钢筋", "", NOT_MENTIONED),
    Rule("defaults", "注明处写法不同默认值不掺和", "concrete_cover", notes("板的混凝土保护层厚度为15mm。"),
         ("板的保护层厚度为20mm。", "设计未注明时,板的保护层厚度取25mm。"), "保护层厚度", "", STATED_DIFFERENT),
    Rule("defaults", "默认值与图纸相同", "concrete_cover", notes("板的混凝土保护层厚度为15mm。"),
         ("设计未注明时,板的保护层厚度取15mm。",), "保护层厚度", "", STATED_SAME),
    Rule("defaults", "注明做法写了默认值不同不算", "opening_reinforcement", notes(OPENING_BARS),
         (OPENING_BARS, DEFAULT_BARS), "洞口补强钢筋", "", STATED_SAME),
    Rule("defaults", "默认补强筋与图纸相同", "opening_reinforcement", notes("洞口两侧各设2Φ12补强钢筋。"),
         ("设计未注明时,洞口两侧各配置2根直径12mm的补强钢筋。",), "洞口补强钢筋", "", STATED_SAME),
    # ----- a drawing condition against the extracted members and grade; a template sheet's note waits
    Rule("applicability", "通用说明方案未写", "rebar_connection",
         [note(1, "夹芯保温外墙板连接节点的钢筋不得采用焊接连接。", "D3", title=TEMPLATE)], NOTHING,
         "连接方式", "", CHECK_APPLICABILITY, then=NOT_MENTIONED),
    Rule("applicability", "通用说明取值不同", "concrete_cover", [note(1, "地下连续墙钢筋保护层厚度为70mm。", "D3", title=TEMPLATE)],
         ("地下连续墙钢筋保护层厚度为50mm。",), "保护层厚度", "", CHECK_APPLICABILITY, then=STATED_DIFFERENT),
    Rule("applicability", "底板够厚照常比", "bar_supports",
         [note(1, "厚度大于1000mm的底板上层钢筋采用角钢支架。"), slab(1, "raft", 1200, "BPB1")], NOTHING,
         "马凳与钢筋支架", "", NOT_MENTIONED),
    Rule("applicability", "没有构件事实照常比", "bar_supports", notes(THICK_RAFT), NOTHING, "马凳与钢筋支架", "", NOT_MENTIONED),
    Rule("applicability", "底板都不够厚", "bar_supports", [note(1, THICK_RAFT), slab(1, "raft", 600, "BPB1")], NOTHING,
         "马凳与钢筋支架", "", NOT_APPLICABLE),
    Rule("applicability", "楼板都不够厚", "bar_supports",
         [note(1, "厚度不小于300mm的楼板上层钢筋下设马凳筋。"), slab(1, "slab", 120, panel=True),
          slab(2, "slab", 250, panel=True)], NOTHING, "马凳与钢筋支架", "", NOT_APPLICABLE),
    Rule("applicability", "别的抗震等级", "seismic_values",
         notes("本工程框架抗震等级为三级。", "抗震等级为一级时,框架梁箍筋加密区长度取2hb且不小于500mm。"), NOTHING,
         "箍筋加密区长度", "2hb", NOT_APPLICABLE),
    Rule("applicability", "通用说明的条件也按事实排除", "bar_supports",
         [note(1, THICK_RAFT, "D3", title=TEMPLATE), slab(1, "raft", 600, "BPB1")], NOTHING,
         "马凳与钢筋支架", "", NOT_APPLICABLE),
)


def note_drawings(records: list[dict]) -> list[str]:
    """The drawings the notes were read from, in order (``["D1"]`` when there are none)."""

    found: list[str] = []
    for row in records:
        source = ((row.get("value") or {}).get("candidate") or {}).get("source") or {}
        if source.get("drawing_number") and source["drawing_number"] not in found:
            found.append(source["drawing_number"])
    return found or ["D1"]


def run_tool(parameters: dict, *, drawing=(), plan: bytes | None = None, reads=None, records=None, overlay=None) -> dict:
    """The tool on ``parameters``; a call naming no drawings names every drawing the notes are on."""

    rows = records if records is not None else notes(*drawing)
    execute = make_requirements_against_plan_executor(
        plan_inbox=MemoryPlanInbox([inbox_document(plan if plan is not None else plan_docx())]),
        bound_index=GroundRows(rows),
        image_reads=reads if reads is not None else Reads(),
        assist_overlay=overlay,
    )
    context = SimpleNamespace(scope=SCOPE, index=None, session_ref="s", action=None)
    return execute({"inbox_entry_id": ENTRY_ID, "drawing_ids": note_drawings(rows), **parameters}, context)


def found(result: dict, facet: str, shown: str = "") -> dict:
    matched = [item for item in result["data"]["items"] if item["facet"] == facet and shown in item["requirement"]]
    if len(matched) != 1:
        raise AssertionError(f"{len(matched)} items for {facet} {shown!r}: {listed(result)}")
    return matched[0]


def listed(result: dict) -> list[tuple]:
    return [(item["facet"], item["requirement"], item["scope"], item["verdict"], item["note"])
            for item in result.get("data", {}).get("items", ())]


class RequirementsAgainstPlanTests(unittest.TestCase):
    def test_each_topic_reports_and_holds_back(self) -> None:
        for topic in TOPICS:
            cases = [case for case in CASES if case.topic == topic]
            self.assertGreaterEqual(sum(case.verdict in REPORTED for case in cases), 3, topic)
            self.assertGreaterEqual(sum(case.verdict == STATED_SAME for case in cases), 3, topic)
        for case in CASES:
            with self.subTest(topic=case.topic, case=case.name):
                result = run_tool({"topic": case.topic}, drawing=case.drawing, plan=plan_docx(*case.plan))
                self.assertEqual(result["status"], "ok", result)
                item = found(result, case.facet, case.shown)
                self.assertEqual(item["verdict"], case.verdict, listed(result))
                self.assertEqual(item.get("record_as"), RECORD_AS.get(case.verdict))
                self.assertEqual(item["evidence"][0]["drawing_id"], "01/20")
                self.assertEqual(item["evidence"][0]["fact_refs"], [record_id(1)])
                if case.verdict not in (NOT_MENTIONED,):
                    self.assertTrue(item["plan"][0]["quote"] and item["plan"][0]["section_path"], item)

    def test_each_rule_reports_and_holds_back(self) -> None:
        for rule in dict.fromkeys(case.rule for case in RULES):
            cases = [case for case in RULES if case.rule == rule]
            self.assertGreaterEqual(sum(case.verdict not in HELD_BACK for case in cases), 3, rule)
            self.assertGreaterEqual(sum(case.verdict in HELD_BACK for case in cases), 3, rule)
        for case in RULES:
            with self.subTest(rule=case.rule, case=case.name):
                result = run_tool({"topic": case.topic}, records=case.records, plan=plan_docx(*case.plan))
                self.assertEqual(result["status"], "ok", result)
                item = found(result, case.facet, case.shown)
                self.assertEqual(item["verdict"], case.verdict, listed(result))
                self.assertEqual(item.get("record_as"), RECORD_AS.get(case.verdict))
                if case.scope:
                    self.assertEqual(item["scope"], case.scope, listed(result))
                if case.then:
                    then = {"verdict": case.then, **({"record_as": RECORD_AS[case.then]} if case.then in RECORD_AS else {})}
                    self.assertEqual(item["if_applicable"], then)
                    self.assertIn(TEMPLATE, item["note"])
                    self.assertIn("check_applicability", result["summary"])
                if case.verdict == NOT_APPLICABLE:
                    self.assertIn("按此不适用", item["note"])
                    self.assertIn("not_applicable 不记", result["summary"])

    def test_the_note_names_the_condition_the_plan_missed(self) -> None:
        rooms = found(run_tool({"topic": "waterproof_grade"}, drawing=(ROOMS_EXCEPTED,), plan=plan_docx("地下防水等级为二级。")),
                      "防水等级", "一级")
        self.assertEqual(rooms["scope"], "变电所、配电间")
        self.assertIn("方案统一写 二级，没区分图纸变电所、配电间的 一级", rooms["note"])
        band = found(run_tool({"topic": "rebar_connection"}, drawing=(BAND,), plan=plan_docx(THREADED_FROM_18)), "连接方式")
        self.assertIn("含图纸直径>25mm段", band["note"])
        specific = found(run_tool({"topic": "rebar_connection"}, drawing=(BAND,), plan=plan_docx(BAND, THREADED_FROM_18)), "连接方式")
        self.assertIn("专条与图纸不同", specific["note"])
        cover = found(run_tool({"topic": "concrete_cover"}, drawing=COVER_BY_ENV, plan=plan_docx("楼梯板的保护层厚度为20mm。")),
                      "保护层厚度")
        self.assertIn("只对应图纸环境类别 IIa 的取值", cover["note"])
        self.assertNotIn("only", cover)  # the classes go to review.findings.pending, not into this tool's reply
        stair = parse_inbox_document_cached(inbox_document(plan_docx("楼梯板的保护层厚度为20mm。")))
        listed_items = topic_items(stair, GroundRows(notes(*COVER_BY_ENV)), SCOPE, topics=["concrete_cover"],
                                   image_reads=Reads())["concrete_cover"]["items"]
        self.assertEqual([item.get("only") for item in listed_items if item["facet"] == "保护层厚度"], [["IIa"]])
        face = found(run_tool({"topic": "concrete_cover"}, drawing=(WET_FACE,), plan=plan_docx("地下室外墙钢筋保护层厚度为25mm。")),
                     "保护层厚度")
        self.assertIn("没区分图纸迎水（土）面", face["note"])

    def test_a_line_goes_on_only_from_its_neighbour(self) -> None:
        for records in (lines(LEAD, GOES_ON, step=5), [note(1, LEAD, handle="1A0"), note(2, GOES_ON, "D2", handle="1A1")]):
            result = run_tool({"topic": "lap_anchorage"}, records=records, plan=plan_docx())
            alone = [item for item in result["data"]["items"] if "300" in item["requirement"]]
            self.assertFalse(any("受拉" in item["scope"] for item in alone), listed(result))

    def test_a_label_on_a_part_sheet_names_the_part_only_by_the_title(self) -> None:
        result = run_tool({"topic": "concrete_grade"}, records=[note(1, "混凝土:C30;", title=PART_SHEET)],
                          plan=plan_docx("人防区筏板混凝土强度等级为C30。"))
        item = found(result, "混凝土强度等级")
        self.assertEqual((item["verdict"], item["scope"]), (NEEDS_REVIEW, "人防"), listed(result))
        self.assertIn("只有图名点到人防", item["note"])

    def test_plan_card_quotes_the_clause_and_the_section(self) -> None:
        result = run_tool(
            {"topic": "concrete_grade"}, drawing=("柱、墙混凝土强度等级为C40。",), plan=plan_docx("柱、墙混凝土强度等级为C35。"),
        )
        card = found(result, "混凝土强度等级")["plan"][0]
        self.assertEqual((card["said"], card["tie"], card["source"]), ("C35", "exact", "body"))
        self.assertIn("柱、墙混凝土强度等级为C35", card["quote"])
        self.assertEqual((card["section_path"], card["section"]), ("1.1", "1.1一般规定"))
        self.assertEqual(result["refs"]["facts"], [record_id(1)])

    def test_a_plan_default_says_what_it_is(self) -> None:
        result = run_tool({"topic": "opening_reinforcement"}, drawing=(OPENING_BARS,), plan=plan_docx(DEFAULT_BARS))
        item = found(result, "洞口补强钢筋")
        self.assertIn("只有“设计未注明”时的默认做法 2根≥Φ12", item["note"])
        self.assertIn("图纸注明 2Φ14", item["note"])
        self.assertNotIn("都没写", item["note"])
        card = item["plan"][0]
        self.assertEqual((card["said"], card["tie"], card.get("fallback")), ("2根≥Φ12", "exact", True))
        self.assertIn("设计未注明时", card["quote"])
        unbound = run_tool({"topic": "concrete_cover"}, drawing=("梁的混凝土保护层厚度为25mm。",),
                           plan=plan_docx("设计未注明时,钢筋的保护层厚度取20mm。"))
        item = found(unbound, "保护层厚度")
        self.assertEqual((item["verdict"], item["plan"][0]["tie"]), (NOT_MENTIONED, "unbound"), listed(unbound))
        self.assertIn("只有“设计未注明”时的默认做法 20mm，没写用于哪类构件或部位", item["note"])

    def test_seismic_grade_gives_the_beam_end_length(self) -> None:
        result = run_tool({"topic": "seismic_values"}, drawing=("本工程框架抗震等级为三级。",), plan=plan_docx())
        lengths = [item for item in result["data"]["items"] if item["facet"] == "箍筋加密区长度"]
        self.assertEqual(sorted(item["requirement"] for item in lengths), ["1.5hb", "≥500mm"])
        for item in lengths:
            self.assertEqual(item["verdict"], NOT_MENTIONED)
            self.assertIn("GB 50011", item["basis"])
            self.assertEqual(item["evidence"][0]["fact_refs"], [record_id(1)])
        self.assertTrue(any("basis" in warning for warning in result["warnings"]))
        stated = run_tool(
            {"topic": "seismic_values"}, drawing=("本工程框架抗震等级为三级。", "框架梁箍筋加密区长度为2hb。"), plan=plan_docx(),
        )
        self.assertFalse(any(item.get("basis") for item in stated["data"]["items"]), listed(stated))
        other_grades = run_tool(
            {"topic": "seismic_values"}, drawing=("本工程框架抗震等级为三级。",),
            plan=plan_docx("抗震等级为一级时,框架梁箍筋加密区长度取2hb且不小于600mm。"),
        )
        for item in other_grades["data"]["items"]:
            self.assertNotEqual(item["verdict"], STATED_DIFFERENT, listed(other_grades))
        matching = run_tool(
            {"topic": "seismic_values"}, drawing=("本工程框架抗震等级为三级。",),
            plan=plan_docx("抗震等级为二~四级时,框架梁箍筋加密区长度取1.5hb且不小于500mm。"),
        )
        self.assertEqual({found(matching, "箍筋加密区长度", shown)["verdict"] for shown in ("1.5hb", "500")}, {STATED_SAME})

    def test_bar_count_and_diameter_in_words(self) -> None:
        for words, verdict, said in (
            ("2根直径14mm", STATED_SAME, "2根Φ14"), ("2根直径为14mm", STATED_SAME, "2根Φ14"),
            ("2根直径不小于14mm", NEEDS_REVIEW, "2根≥Φ14"), ("2根≥14mm", NEEDS_REVIEW, "2根≥Φ14"),
            ("2根不宜小于Φ14", NEEDS_REVIEW, "2根≥Φ14"), ("2根直径不小于16mm", STATED_DIFFERENT, "2根≥Φ16"),
            ("3根直径不小于12mm", STATED_DIFFERENT, "3根≥Φ12"), ("2根直径与被截断钢筋相同", NOT_MENTIONED, None),
        ):
            with self.subTest(words=words):
                result = run_tool({"topic": "opening_reinforcement"}, drawing=(OPENING_BARS,),
                                  plan=plan_docx(f"洞口两侧各配置{words}的补强钢筋。"))
                item = found(result, "洞口补强钢筋")
                self.assertEqual(item["verdict"], verdict, listed(result))
                cards = item.get("plan") or []
                self.assertEqual(cards[0]["said"] if cards else None, said)

    def test_diameter_and_condition_scopes_are_not_compared_across(self) -> None:
        result = run_tool(
            {"topic": "rebar_connection"}, drawing=("直径不小于22mm的纵向钢筋采用机械连接。",),
            plan=plan_docx("直径小于22mm的纵向钢筋采用绑扎搭接。"),
        )
        self.assertNotEqual(found(result, "连接方式")["verdict"], STATED_DIFFERENT, listed(result))
        wall = run_tool(
            {"topic": "concrete_cover"}, drawing=("地下室外墙迎水面钢筋保护层厚度为50mm。",),
            plan=plan_docx("地下室外墙背水面钢筋保护层厚度为20mm。"),
        )
        self.assertNotEqual(found(wall, "保护层厚度")["verdict"], STATED_DIFFERENT, listed(wall))

    def test_drawing_values_that_disagree_need_review(self) -> None:
        records = [note(1, "梁的混凝土保护层厚度为25mm。"), note(2, "梁的混凝土保护层厚度为20mm。", "D2")]
        result = run_tool({"topic": "concrete_cover"}, records=records, plan=plan_docx("梁的保护层厚度为20mm。"))
        verdicts = {item["verdict"] for item in result["data"]["items"]}
        self.assertEqual(verdicts, {NEEDS_REVIEW}, listed(result))

    def test_picture_transcript_and_transcripts_off(self) -> None:
        table = stored_table((("构件", "保护层厚度(mm)"), ("梁", "25"), ("板", "15")))
        drawing = ("梁的混凝土保护层厚度为25mm。", "板的混凝土保护层厚度为15mm。")
        plan = plan_docx(picture=True)
        shown = run_tool({"topic": "concrete_cover"}, drawing=drawing, plan=plan, reads=Reads(table))
        for shown_value in ("25mm", "15mm"):
            item = found(shown, "保护层厚度", shown_value)
            self.assertEqual(item["verdict"], STATED_SAME, listed(shown))
            self.assertEqual((item["plan"][0]["source"], item["plan"][0]["label"]), ("image_transcript", TRANSCRIPT_LABEL))
        self.assertTrue(any(TRANSCRIPT_LABEL in warning for warning in shown["warnings"]))
        off = run_tool({"topic": "concrete_cover"}, drawing=drawing, plan=plan, reads=Reads(table, off="未开启"))
        self.assertEqual({item["verdict"] for item in off["data"]["items"]}, {NOT_MENTIONED}, listed(off))
        self.assertTrue(any("转写未开启" in warning for warning in off["warnings"]), off["warnings"])

    def test_no_drawing_requirement(self) -> None:
        result = run_tool({"topic": "opening_reinforcement"}, drawing=("梁的混凝土保护层厚度为25mm。",))
        self.assertEqual((result["status"], result["data"]["items"]), ("ok", []))
        self.assertIn("所选图纸（01/20）的已提取事实里没有这类要求", result["summary"])

    def test_paging(self) -> None:
        drawing = ("梁的混凝土保护层厚度为25mm。", "柱的混凝土保护层厚度为30mm。", "板的混凝土保护层厚度为15mm。")
        first = run_tool({"topic": "concrete_cover", "limit": 2}, drawing=drawing)
        self.assertEqual((first["status"], first["counts"]["returned"], first["data"]["next_offset"]), ("truncated", 2, 2))
        rest = run_tool({"topic": "concrete_cover", "offset": 2}, drawing=drawing)
        self.assertEqual((rest["status"], rest["counts"]["returned"], rest["data"].get("next_offset")), ("ok", 1, None))
        self.assertEqual(rest["data"]["items"][0]["item"], 3)
        seen = [item["requirement"] for item in first["data"]["items"] + rest["data"]["items"]]
        self.assertEqual(sorted(seen), ["15mm", "25mm", "30mm"])

    def test_budget_drops_sayings_then_items(self) -> None:
        drawing = ("梁的混凝土保护层厚度为25mm。", "柱的混凝土保护层厚度为30mm。", "板的混凝土保护层厚度为15mm。")
        plan = plan_docx(*(f"{member}的保护层厚度为{value}mm,第{n}遍复述。" for n in range(1, 4)
                           for member, value in (("梁", 25), ("柱", 30), ("板", 15))))
        whole = run_tool({"topic": "concrete_cover"}, drawing=drawing, plan=plan)
        self.assertEqual((whole["status"], whole["counts"]["returned"]), ("ok", 3))
        self.assertLessEqual(host_rendered_bytes(whole), requirement_plan_tools.RESPONSE_BUDGET)
        self.assertEqual({len(item["plan"]) for item in whole["data"]["items"]}, {3})
        one = run_tool({"topic": "concrete_cover", "limit": 1}, drawing=drawing, plan=plan)
        budget = host_rendered_bytes(one) + 200
        with mock.patch.object(requirement_plan_tools, "RESPONSE_BUDGET", budget):
            cut = run_tool({"topic": "concrete_cover"}, drawing=drawing, plan=plan)
        self.assertEqual(cut["status"], "truncated")
        self.assertLess(cut["counts"]["returned"], 3)
        self.assertEqual(cut["data"]["next_offset"], cut["counts"]["returned"])
        self.assertEqual({len(item["plan"]) for item in cut["data"]["items"]}, {1})
        self.assertLessEqual(host_rendered_bytes(cut), budget)

    def test_input_checks(self) -> None:
        for parameters in ({}, {"topic": "weather"}, {"topic": "concrete_cover", "mark": "KZ1"},
                           {"topic": "concrete_cover", "offset": -1}, {"topic": "concrete_cover", "limit": 0},
                           {"topic": "concrete_cover", "drawing_ids": []}):
            self.assertEqual(run_tool(parameters)["error"]["code"], "invalid_args", parameters)
        missing = run_tool({"topic": "concrete_cover", "drawing_ids": []})["error"]
        self.assertEqual(missing["details"]["reason"], "drawing_ids_missing")
        self.assertTrue(missing["message"].startswith("缺少 drawing_ids"))
        too_many = run_tool({"topic": "concrete_cover", "drawing_ids": [f"0{n}/20" for n in range(1, 7)]})["error"]
        self.assertTrue(too_many["message"].startswith("每次最多 5 张图，请分批调用"))
        unknown = make_requirements_against_plan_executor(
            plan_inbox=MemoryPlanInbox([]), bound_index=GroundRows([]), image_reads=Reads(),
        )({"inbox_entry_id": ENTRY_ID, "topic": "concrete_cover", "drawing_ids": ["D1"]}, None)
        self.assertEqual(unknown["error"]["code"], "not_found")
        no_index = make_requirements_against_plan_executor(
            plan_inbox=MemoryPlanInbox([inbox_document(plan_docx())]), image_reads=Reads(),
        )({"inbox_entry_id": ENTRY_ID, "topic": "concrete_cover", "drawing_ids": ["D1"]}, SimpleNamespace(scope=SCOPE, index=None))
        self.assertEqual(no_index["error"]["code"], "precondition_missing")

    def test_foundation_and_members_above_are_not_compared(self) -> None:
        """A foundation member bends the other way round: the drawing's rule for slabs or beams above says nothing
        of a raft or a foundation beam, nor the reverse. The plan's sentence on the other class is listed as not
        compared, never judged; within one class the values are compared as ever."""

        raft_joints = "筏板钢筋接头位置：上铁设在支座1/3范围内，下铁设在跨中1/3范围内。"
        for drawn, plan, shown, other in (
            ("楼板上部钢筋接头不应设在支座处。", raft_joints, "不在支座", "上部钢筋"),
            ("楼板下部钢筋接头不应设在跨中。", raft_joints, "不在跨中", "下部钢筋"),
            ("梁上部纵筋接头应设在跨中1/3范围内。", "基础梁上部钢筋接头设在支座处。", "跨中", "基础梁"),
            ("基础梁上部纵筋接头应设在支座1/3范围内。", "框架梁上部钢筋接头设在跨中1/3范围内。", "支座", "框架梁"),
        ):
            with self.subTest(drawn=drawn):
                item = found(run_tool({"topic": "rebar_connection"}, drawing=(drawn,), plan=plan_docx(plan)), "接头位置", shown)
                self.assertNotIn(item["verdict"], (STATED_DIFFERENT, STATED_SAME), item)
                self.assertNotIn("plan", item)
                (card,) = item["other_objects"]
                self.assertIn(other, card["scope"])
                self.assertTrue(card["note"].startswith("适用对象不同、不比对"), card)
                self.assertTrue(card["quote"] and card["section_path"], card)
                self.assertIn("适用对象不同、不比对（见 other_objects）", item["note"])
        same_class = found(run_tool({"topic": "rebar_connection"}, drawing=("筏板上部钢筋接头应设在跨中1/3范围内。",),
                                    plan=plan_docx(raft_joints)), "接头位置", "跨中")
        self.assertEqual(same_class["verdict"], STATED_DIFFERENT, same_class)
        self.assertNotIn("other_objects", same_class)
        stair = found(run_tool({"topic": "concrete_cover"}, drawing=("筏板保护层厚度为40mm。",),
                               plan=plan_docx("楼梯板的保护层厚度为20mm。")), "保护层厚度")
        self.assertNotIn("other_objects", stair)  # a stair slab is no raft's counterpart

    def test_bars_after_a_joint_position_label_are_placed(self) -> None:
        plan = plan_docx("梁钢筋接头位置：上铁在跨中1/3范围，下铁在支座1/3范围。")
        bottom = found(run_tool({"topic": "rebar_connection"}, drawing=("梁下部纵筋接头应设在支座1/3范围内。",), plan=plan),
                       "接头位置", "支座")
        self.assertEqual(bottom["verdict"], STATED_SAME, bottom)
        self.assertIn("下铁在支座", bottom["plan"][0]["quote"])
        unlabelled = found(run_tool({"topic": "rebar_connection"}, drawing=("梁下部纵筋接头应设在支座1/3范围内。",),
                                    plan=plan_docx("梁钢筋绑扎时上铁在跨中拉通，下铁在支座处弯折。")), "接头位置", "支座")
        self.assertEqual(unlabelled["verdict"], NOT_MENTIONED, unlabelled)

    def test_registered_read_only_with_hints(self) -> None:
        (spec,) = [spec for spec, _disposition, _enabled in _catalog_specs()
                   if spec.capability_id == REQUIREMENTS_AGAINST_PLAN_ID]
        self.assertTrue(spec.read_only and spec.deterministic)
        self.assertEqual(spec.input_schema["properties"]["topic"]["enum"], list(TOPICS))
        resolved, executor = build_capability_registry(None).resolve(REQUIREMENTS_AGAINST_PLAN_ID, "1.0.0")
        self.assertEqual(resolved.capability_id, REQUIREMENTS_AGAINST_PLAN_ID)
        self.assertTrue(getattr(executor, "read_only", False))
        constitution = json.loads((REPO_ROOT / "cdm_ir" / "skills" / "specs" / "constitution.grounded.json").read_text("utf-8"))
        self.assertIn(REQUIREMENTS_AGAINST_PLAN_ID, json.dumps(constitution, ensure_ascii=False))
        dsh = (REPO_ROOT / "desktop" / "dsh" / "plugins" / "cad-tools" / "src" / "catalog.ts").read_text("utf-8")
        self.assertIn(f"'{REQUIREMENTS_AGAINST_PLAN_ID}'", dsh)
        renderer = (REPO_ROOT / "desktop" / "renderer" / "src" / "chat-dsh" / "envelopeView.ts").read_text("utf-8")
        self.assertIn(f'"{REQUIREMENTS_AGAINST_PLAN_ID}": "图纸要求对方案"', renderer)
        hint = load_l2_hint(REQUIREMENTS_AGAINST_PLAN_ID)
        self.assertIn("# do_not", hint)
        for phrase in ("plan_scope_unbound", "scope_mismatch", "plan_covers_subset", "图片转写·待核对", "不直接记冲突", "basis",
                       "check_applicability", "if_applicable", "not_applicable", "符号约定"):
            self.assertIn(phrase, hint)
        flow = load_l2_hint("review.full_plan_against_drawings").split("# do_not", 1)[0]
        drawing_to_plan = flow[flow.index("\n3) "):flow.index("\n4) ")]
        self.assertIn("review.requirements_against_plan", drawing_to_plan)
        self.assertIn("plan_scope_unbound 记 scope_mismatch", drawing_to_plan)
        for topic in TOPICS:
            self.assertIn(topic, drawing_to_plan)
        self.assertIn("保护层组必翻", drawing_to_plan)
        members = flow[flow.index("\n4) "):]
        self.assertIn("编号构件", members)
        self.assertIn("必须调 review.member_against_plan", members)
        record = load_l2_hint("review.findings.record")
        self.assertIn("review.requirements_against_plan 的结论按其 record_as 记", record)
        self.assertIn("check_applicability", record)


if __name__ == "__main__":
    unittest.main()
