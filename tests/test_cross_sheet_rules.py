"""X3: gaps (``readers.gaps``) and cross-sheet rules (``readers.cross_sheet_rules``): design 2.5
R1–R4, 4.1–4.4, 5.1 and the gold samples of 7 (GX-1 … GX-12, GN-1 … GN-8, the 7.1 counts).

``FixtureIndex`` stands in for X2's evidence index: statements of the real sheets read by hand in
X2's shapes (texts and handles verbatim, checked against the sheets when the outputs are present),
scope as design 4.1 reads them. The gold samples run on the fixture index and, when
``readers/evidence_index.py`` imports, on X2's real index as well; subjects always come from the
real readers and the real skeleton. The rule tests use small made-up gaps and statements.
"""

from __future__ import annotations

import functools
import hashlib
import inspect
import json
import os
import subprocess
import sys
import unittest
from dataclasses import FrozenInstanceError, dataclass, fields, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cdm_ir.disciplines.structure.extractors.readers import cross_sheet_rules as rules
from cdm_ir.disciplines.structure.extractors.readers.cross_sheet_rules import (
    MEMBER_TYPES,
    check_statement,
    named_level,
    pointer_gaps,
    resolve_gap,
    resolve_gaps,
    rule_for,
)
from cdm_ir.disciplines.structure.extractors.readers.gaps import (
    APPLICABILITY_UNKNOWN,
    APPLIES,
    CHECK_FAILS,
    CHECK_HOLDS,
    CHECK_UNDECIDABLE,
    FIELD_CONCRETE,
    FIELD_COVER,
    FIELD_CUSHION_GRADE,
    FIELD_CUSHION_THICKNESS,
    FIELD_IMPERMEABILITY,
    FIELD_LEVEL_LOWER,
    FIELD_LEVEL_UPPER,
    FIELD_MARK,
    FIELD_REINFORCEMENT,
    FIELD_THICKNESS,
    FIELD_TOP_ELEVATION,
    GAP_BINDING_AMBIGUOUS,
    GAP_GRID_UNLABELLED,
    GAP_NAME_UNRESOLVED,
    GAP_REFERENCE_EXPLICIT,
    GAP_SCOPE_UNLOCATED,
    GAP_VALUE_ABSENT,
    GAP_VALUE_CONFLICT,
    GAP_VALUE_CROSS_CHECK,
    GAP_VALUE_DOUBTFUL,
    GAP_VALUE_KIND_MISMATCH,
    GAP_VALUE_SCOPED_ONLY,
    MEMBER_COLUMN,
    MEMBER_CUSHION,
    MEMBER_FOUNDATION,
    MEMBER_SLAB,
    REASON_AMBIGUOUS,
    REASON_LEVEL_MISMATCH,
    REASON_MEMBER_MISMATCH,
    REASON_QUALIFIER,
    RESTRICTED_ELSEWHERE,
    ROLE_CONFLICTING,
    ROLE_OVERRIDDEN_DEFAULT,
    ROLE_RELATED,
    ROLE_SOURCE,
    ROUTE_EXTERNAL,
    ROUTE_IN_SET,
    STATUS_CANDIDATES,
    STATUS_CONFLICT,
    STATUS_NOT_IN_SET,
    STATUS_NOT_STATED,
    STATUS_RESOLVED,
    STATUS_UNRESOLVED,
    EvidenceRef,
    Gap,
    GapNeed,
    GapSubject,
    LevelItem,
    LevelNeed,
    NeedEnd,
    Resolution,
    SubjectRef,
    column_gaps,
    cross_sheet_value_dict,
    gap_dict,
    gap_identity,
    merge_gaps,
    resolution_dict,
    slab_gaps,
)
from cdm_ir.disciplines.structure.extractors.readers.levels import level_name_key

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_OUTPUTS = REPO_ROOT / "outputs" / "official-structure"
HAS_REAL = (REAL_OUTPUTS / "presenter-view").is_dir()

try:
    from cdm_ir.disciplines.structure.extractors.readers import evidence_index as x2_index
except Exception:  # noqa: BLE001 - X2 is optional here: the fixture index covers the rules
    x2_index = None

try:
    from cdm_ir.disciplines.structure.extractors.readers import statement_scope as x2_scope
except Exception:  # noqa: BLE001
    x2_scope = None


# =========================================================================== fixture index (X2's shapes)


@dataclass(frozen=True)
class FxValue:
    quantity: str
    text: str
    number: float | None
    handle: str
    members: tuple[str, ...] = ()
    qualifier: str = "eq"
    range_role: str | None = None
    unit: str | None = None
    nature: str | None = None


@dataclass(frozen=True)
class FxBound:
    written: str
    value_m: float | None = None
    name: str | None = None
    inclusive: bool | None = None


@dataclass(frozen=True)
class FxLevel:
    kind: str
    text: str
    lower: FxBound | None = None
    upper: FxBound | None = None


@dataclass(frozen=True)
class FxAxis:
    kind: str
    labels: tuple[str, ...]
    orientation: str | None = None


@dataclass(frozen=True)
class FxRestriction:
    marker: str
    target: str
    parts: tuple[str, ...]


@dataclass(frozen=True)
class FxScope:
    members: tuple[str, ...] = ()
    level: FxLevel | None = None
    axes: tuple[FxAxis, ...] = ()
    parts: tuple[str, ...] = ()
    part_sources: tuple[tuple[str, str], ...] = ()
    rooms: tuple[str, ...] = ()
    marks: tuple[str, ...] = ()
    default_marker: str | None = None
    restriction: FxRestriction | None = None
    universal: str | None = None
    undetermined: tuple[str, ...] = ()
    frame_id: str | None = None


@dataclass(frozen=True)
class FxPointer:
    word: str
    target: str
    kind: str
    status: str
    drawing_ids: tuple[str, ...] = ()
    formal_numbers: tuple[str, ...] = ()


@dataclass(frozen=True)
class FxStatement:
    statement_id: str
    drawing_id: str
    formal_number: str
    text: str
    handles: tuple[str, ...]
    topics: frozenset[str]
    values: tuple[FxValue, ...] = ()
    scope: FxScope = FxScope()
    pointers: tuple[FxPointer, ...] = ()
    context_handles: tuple[str, ...] = ()
    view_key: str | None = None
    view_type: str | None = None
    source_kind: str = "note_clause"
    tier: str = "project"
    flags: tuple[str, ...] = ()
    view_kind: str | None = None

    @property
    def all_handles(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.handles + self.context_handles))

    @property
    def pointer(self) -> FxPointer | None:
        return self.pointers[0] if self.pointers else None


@dataclass(frozen=True)
class FxTarget:
    name: str
    status: str
    kind: str
    drawing_ids: tuple[str, ...] = ()
    formal_numbers: tuple[str, ...] = ()
    reason: str | None = None


class FixtureIndex:
    """The evidence-index protocol of ``cross_sheet_rules`` over a fixed list of statements."""

    def __init__(self, statements, *, skeleton: Any = None, targets=(), rooms: dict | None = None) -> None:
        self._statements = tuple(statements)
        ids = [statement.statement_id for statement in self._statements]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate statement id")
        self.skeleton = skeleton
        self._targets = {target.name: target for target in targets}
        self._rooms = dict(rooms or {})

    def statements(self, *, topic: str | None = None, drawing_id: str | None = None):
        return tuple(
            statement for statement in self._statements
            if (topic is None or topic in statement.topics) and (drawing_id is None or statement.drawing_id == drawing_id)
        )

    def targets(self, name: str) -> FxTarget:
        return self._targets.get(name, FxTarget(name, "unknown", "unknown"))

    def room_labels(self, name: str):
        return self._rooms.get(name, ())


SHEETS = {"01/33": "84944", "04/33": "84194", "05/33": "6DC25", "06/33": "6D8D4", "29/33": "25A49"}
NOTES_SHEETS = ("01/33", "04/33")
GRADE = FIELD_CONCRETE
IMPERMEABILITY = FIELD_IMPERMEABILITY
THICKNESS = FIELD_THICKNESS


def grade(text: str, handle: str, *members: str, qualifier: str = "eq") -> FxValue:
    return FxValue(GRADE, text, float(text[1:]), handle, members, qualifier)


def imp(text: str, handle: str, *members: str) -> FxValue:
    return FxValue(IMPERMEABILITY, text, float(text[1:]), handle, members)


def thick(text: str, number: float, handle: str, *members: str) -> FxValue:
    return FxValue(THICKNESS, text, number, handle, members, unit="mm")


def out(word: str, target: str, kind: str) -> FxPointer:
    return FxPointer(word, target, kind, "not_in_set")


def stated(number: str, first: str, text: str, handles: tuple[str, ...], *, suffix: str = "", values=(), topics=(),
           **extra: Any) -> FxStatement:
    """A statement of sheet ``number`` in X2's shape (id ``st:<drawing>:<first handle>[~n]``)."""

    drawing_id = SHEETS[number]
    notes = number in NOTES_SHEETS
    defaults = dict(tier="project", view_key="primary", view_type="general_notes") if notes else dict(tier="sheet")
    defaults.update(extra)
    pointer_topic = ("reference",) if defaults.get("pointers") else ()
    all_topics = frozenset((*topics, *(value.quantity for value in values), *pointer_topic))
    return FxStatement(f"st:{drawing_id}:{first}{suffix}", drawing_id, number, text, handles, all_topics, tuple(values), **defaults)


BASEMENT = ("地下室", "view_title")
BEAM_SCHEDULE = "梁配筋补充表"
BEAM_SCHEDULE_SHEETS = ("15/33", "17/33", "20/33", "22/33", "24/33", "26/33", "28/33", "29/33")
ROOF_BEAMS_29 = "楼梯、电梯机房屋面梁配筋图"
ROW1 = FxLevel("range", "基础顶面至标高7.750以下(含标高7.750)", FxBound("基础顶面", None, "基础顶面"), FxBound("标高7.750", 7.75, None, True))
ROW2 = FxLevel("above", "标高7.750以上", FxBound("7.750", 7.75))
ROW1_OPEN = ("level_name_unresolved:基础顶面",)


def fixture_statements() -> tuple[FxStatement, ...]:
    table = dict(source_kind="table_cell")
    loose_04 = dict(source_kind="loose_text", topics=("cushion",),
                    scope=FxScope(members=("垫层",), parts=("地下室",), part_sources=(BASEMENT,)))
    return (
        # 01/33: the concrete grade table (row headers are context, design GN-6), notes
        stated("01/33", "93EEB", "C15", ("93EEB",), values=(grade("C15", "93EEB"),), context_handles=("9413C",),
               scope=FxScope(members=("垫层",)), **table),
        stated("01/33", "94132", "C35", ("94132",), values=(grade("C35", "94132"),), context_handles=("93EEC",),
               scope=FxScope(members=("基础",), parts=("基础",), part_sources=(("基础", "row_header"),)), **table),
        stated("01/33", "96DAC", "柱、剪力墙C40", ("96DAC",), values=(grade("C40", "96DAC", "柱", "剪力墙"),),
               context_handles=("96DAB", "96E30"), flags=("member_split",),
               scope=FxScope(members=("柱", "剪力墙"), level=ROW1, undetermined=ROW1_OPEN), **table),
        stated("01/33", "96E31", "梁板C35", ("96E31",), values=(grade("C35", "96E31", "梁", "板"),),
               context_handles=("96DAB", "96E30"), flags=("member_split",),
               scope=FxScope(members=("梁", "板"), level=ROW1, undetermined=ROW1_OPEN), **table),
        stated("01/33", "96DAE", "梁板柱C35", ("96DAE",), values=(grade("C35", "96DAE", "梁", "板", "柱"),),
               context_handles=("96DAD",), scope=FxScope(members=("梁", "板", "柱"), level=ROW2), **table),
        stated("01/33", "93EE0", "C25", ("93EE0",), values=(grade("C25", "93EE0"),), context_handles=("93EE1",),
               scope=FxScope(members=("圈梁", "过梁", "构造柱")), **table),
        stated("01/33", "93EE9", "C25", ("93EE9",), values=(grade("C25", "93EE9"),), context_handles=("93EEA",),
               scope=FxScope(members=("窗台梁", "窗台板带")), **table),
        stated("01/33", "9415B", "±0.0以下P8仅用于电梯基坑处", ("9415B", "94106"), values=(imp("P8", "9415B"),),
               topics=("restriction",), context_handles=("9413C",),
               scope=FxScope(parts=("电梯基坑",), part_sources=(("电梯基坑", "text"),),
                             restriction=FxRestriction("仅用于", "电梯基坑处", ("电梯基坑",)),
                             level=FxLevel("below", "±0.0以下", None, FxBound("±0.0", 0.0))), **table),
        stated("01/33", "93F1C", "混凝土强度等级不大于C25时,表中保护层厚度数值应增加5mm", ("93F1C",),
               values=(grade("C25", "93F1C", qualifier="le"),), **table),
        stated("01/33", "93F16", "防水混凝土结构,迎水面钢筋保护层厚度不应小于 50mm", ("93F16",),
               values=(FxValue(FIELD_COVER, "50mm", 50.0, "93F16", qualifier="ge", unit="mm"),), topics=("waterproofing",)),
        stated("01/33", "93FA8", "电梯井道内设圈梁一道,尺寸为200x300,内配4φ14,φ6@200,位置详电梯资料(或结合门洞顶过梁设置),电梯井:抗渗等级P6",
               ("93FA8", "93FA3"), values=(imp("P6", "93FA3"),),
               scope=FxScope(parts=("电梯井", "电梯"), part_sources=(("电梯井", "text"), ("电梯", "text"))),
               pointers=(out("详", "电梯资料(或结合门洞顶过梁设置)", "other_discipline"),)),
        stated("01/33", "93F19", "钢筋混凝土基础均设置100mm混凝土垫层,基础中钢筋的混凝土保护层厚度自垫层顶面算起,且不小于40mm",
               ("93F19",), topics=("cushion",),
               values=(thick("100mm", 100.0, "93F19", "垫层"),
                       FxValue(FIELD_COVER, "不小于40mm", 40.0, "93F19", qualifier="ge", unit="mm")),
               scope=FxScope(members=("垫层",), parts=("基础",), part_sources=(("基础", "text"),), universal="均"), **table),
        stated("01/33", "93FA7", "防雷接地措施,应按电气图纸要求施工", ("93FA7",), pointers=(out("按", "电气图纸", "other_discipline"),)),
        # 04/33: basement notes (every statement takes 地下室 from the sheet's view title)
        stated("04/33", "82B88", "本工程防水的设计抗渗等级为P8", ("82B88", "82D00"), values=(imp("P8", "82D00"),),
               topics=("waterproofing",), scope=FxScope(parts=("地下室",), part_sources=(BASEMENT,), universal="本工程")),
        stated("04/33", "82BA7", "地下室底板的混凝土垫层强度等级为C15,厚度为100mm", ("82BA7",),
               values=(grade("C15", "82BA7", "垫层"), thick("100mm", 100.0, "82BA7", "垫层")), topics=("cushion",),
               scope=FxScope(members=("垫层",), parts=("地下室", "底板"),
                             part_sources=(("地下室", "text"), ("底板", "text"), BASEMENT))),
        stated("04/33", "82BA7", "建筑做法严于此做法时以建筑做法为准", ("82BA7",), suffix="~2",
               scope=FxScope(parts=("地下室",), part_sources=(BASEMENT,)), pointers=(out("为准", "建筑做法", "other_discipline"),)),
        stated("04/33", "82BDE", "M5砂浆保护墙或C15混凝土垫层", ("82BDE",), values=(grade("C15", "82BDE", "垫层"),),
               topics=("cushion",), scope=FxScope(members=("垫层",), parts=("地下室",), part_sources=(BASEMENT,))),
        stated("04/33", "82F2C", "C15素混凝土垫层", ("82F2C",), values=(grade("C15", "82F2C", "垫层"),), **loose_04),
        stated("04/33", "82ED0", "C15素砼垫层", ("82ED0",), values=(grade("C15", "82ED0", "垫层"),), **loose_04),
        stated("04/33", "82ED6", "C15素砼垫层", ("82ED6",), values=(grade("C15", "82ED6", "垫层"),), **loose_04),
        stated("04/33", "82ED3", "C15素砼垫层", ("82ED3",), values=(grade("C15", "82ED3", "垫层"),), **loose_04),
        stated("04/33", "82B96",
               "基坑开挖时应保留300mm~400mm厚原状土层,浇筑基础垫层前用人工挖土一次性挖到基底设计标高,施工中以不扰动持力层原状土为原则,"
               "当持力层深于基底设计标高产生超挖情况时,如超挖深度≤300mm,则采用C15素混凝土垫层回填至设计标高,"
               "如超挖部分深度<300mm,则采用砂石垫层回填至设计底标高",
               ("82B96", "82B97", "82B98", "82B99"), values=(grade("C15", "82B98", "垫层"),), topics=("cushion", "level"),
               scope=FxScope(members=("垫层",), parts=("基坑", "基础", "地下室"),
                             part_sources=(("基坑", "text"), ("基础", "text"), BASEMENT))),
        stated("04/33", "82B99",
               "砂石垫层回填要求:40%粗砂或砾砂+10%瓜子片+50%(2:4:6)级配石子,砂石料含水率在(8~12)%,级配石子粒径不得大于60,"
               "上述材料不得含有垃圾,草屑或有机物(含泥量小于3%)砂石垫层须分层夯实,每层虚铺厚度250,"
               "用平板式振动器压实6~8遍或蛙式夯压实3~4遍,压实系数0.97,基坑开挖结束后,应尽快浇筑100厚C15素混凝土垫层",
               ("82B99", "82CF3", "82CF4", "82CF5"), flags=("multi_value",), topics=("cushion",),
               values=(thick("250", 250.0, "82CF4", "垫层"), thick("100", 100.0, "82CF5"), grade("C15", "82CF5", "垫层")),
               scope=FxScope(members=("垫层",), parts=("基坑", "地下室"), part_sources=(("基坑", "text"), BASEMENT))),
        stated("04/33", "82CE1", "桩基础另详桩基础工程说明", ("82CE1",),
               scope=FxScope(members=("桩", "基础"), parts=("基础", "地下室"), part_sources=(("基础", "text"), BASEMENT)),
               pointers=(out("另详", "桩基础工程说明", "missing_document"),)),
        stated("04/33", "82BBD", "防水混凝土应连续浇筑,宜少留施工缝,当留设施工缝时应遵守下列规定", ("82BBD",),
               topics=("construction_joint", "waterproofing"), scope=FxScope(parts=("地下室",), part_sources=(BASEMENT,))),
        # 05/33: foundation plan notes
        stated("05/33", "80B54", "基础底设C15级砼垫层100厚,每边外扩100", ("80B54",),
               values=(grade("C15", "80B54", "垫层"), thick("100", 100.0, "80B54", "垫层")), topics=("cushion",),
               scope=FxScope(members=("垫层",), parts=("基础",), part_sources=(("基础", "text"),))),
        stated("05/33", "80B54", "基础平法标注见图集22G101-3", ("80B54",), suffix="~2",
               scope=FxScope(members=("基础",), parts=("基础",), part_sources=(("基础", "text"),)),
               pointers=(out("见", "图集22G101-3", "atlas"),)),
        stated("05/33", "6C525", "C15混凝土", ("6C525",), values=(grade("C15", "6C525"),), source_kind="loose_text", tier="view",
               view_key="primary", view_type="foundation_plan", view_kind="plan",
               scope=FxScope(parts=("基础",), part_sources=(("基础", "view_title"),))),
        stated("05/33", "80B61", "平面图中未画出的120墙的位置见建筑图,其基础做法见本图大样1", ("80B61",), tier="view",
               view_key="primary", view_type="foundation_plan", view_kind="plan",
               scope=FxScope(members=("墙",), parts=("基础",), part_sources=(("基础", "text"),)),
               pointers=(out("见", "建筑图", "other_discipline"),
                         FxPointer("见", "本图大样1", "same_sheet", "same_sheet", ("6DC25",), ("05/33",)))),
        # 06/33: the raft sheet's notes and detail texts
        stated("06/33", "6B8DC", "筏板混凝土等级C35,厚度为600mm,筏板配筋见平面图水池筏板基础的板底标高-3.100m",
               ("6B8DC", "6B8E5", "A8257"),
               values=(grade("C35", "6B8DC", "筏板"), thick("600mm", 600.0, "6B8DC", "筏板"),
                       FxValue("level", "-3.100", -3.1, "A8257", ("板",))),
               topics=("level",),
               scope=FxScope(members=("筏板", "板"), parts=("筏板", "水池", "基础"),
                             part_sources=(("筏板", "text"), ("水池", "text"), ("基础", "text"))),
               pointers=(FxPointer("见", "平面图水池筏板基础的板底标高-3.100m", "plan_view", "same_sheet", ("6D8D4",), ("06/33",)),)),
        stated("06/33", "6B8DE", "基础,外墙(外围柱)等与土壤接触处混凝土抗渗等级P6", ("6B8DE",),
               values=(imp("P6", "6B8DE", "基础", "外墙", "柱"),),
               scope=FxScope(members=("基础", "外墙", "柱"), parts=("基础", "外墙"), part_sources=(("基础", "text"), ("外墙", "text")))),
        stated("06/33", "6B8DE", "顶板,梁混凝土抗渗等级P6,防水等级二级,混凝土采用防水混凝土,其余防水措施与做法参见建筑图",
               ("6B8DE", "6B8F7"), suffix="~2", values=(imp("P6", "6B8DE", "顶板", "梁"),), topics=("default_rule", "waterproofing"),
               scope=FxScope(members=("顶板", "梁"), parts=("顶板",), part_sources=(("顶板", "text"),), default_marker="其余"),
               pointers=(out("参见", "建筑图", "other_discipline"),)),
        stated("06/33", "6C5AF", "混凝土:C35", ("6C5AF",), values=(grade("C35", "6C5AF"),), source_kind="loose_text", tier="view",
               view_key="电梯基坑大样", view_type="detail", view_kind="detail",
               scope=FxScope(parts=("电梯基坑",), part_sources=(("电梯基坑", "view_title"),))),
        stated("06/33", "6C5AF", "抗渗等级:P8", ("6C5AF",), suffix="~2", values=(imp("P8", "6C5AF"),), source_kind="loose_text",
               tier="view", view_key="电梯基坑大样", view_type="detail", view_kind="detail",
               scope=FxScope(parts=("电梯基坑",), part_sources=(("电梯基坑", "view_title"),))),
        stated("06/33", "6BF38", "C15", ("6BF38",), values=(grade("C15", "6BF38"),), source_kind="loose_text", tier="view",
               view_key="集水坑大样", view_type="detail", view_kind="detail",
               scope=FxScope(parts=("集水坑",), part_sources=(("集水坑", "view_title"),))),
        stated("06/33", "6B8E0", "防水混凝土应连续浇筑,宜少留施工缝,当留设施工缝时,其构造应满足规范要求,外墙墙体施工缝做法详施工总说明",
               ("6B8E0", "6B8F8"), topics=("construction_joint", "waterproofing"),
               scope=FxScope(parts=("外墙",), part_sources=(("外墙", "text"),)),
               pointers=(FxPointer("详", "施工总说明", "general_notes", "in_set", ("84944", "84194"), ("01/33", "04/33")),)),
        stated("06/33", "6B8E9", "集水坑及基坑位置详见建筑图,做法详见22G101-3-94,a=60°", ("6B8E9",),
               scope=FxScope(parts=("集水坑", "基坑"), part_sources=(("集水坑", "text"), ("基坑", "text"))),
               pointers=(out("详见", "建筑图", "other_discipline"), out("详见", "22G101-3-94", "atlas"))),
        stated("06/33", "6B8E4", "地下室的集水坑排水沟的位置标高以建筑图为准", ("6B8E4",), topics=("level",),
               scope=FxScope(parts=("地下室", "集水坑", "排水沟"), part_sources=(("地下室", "text"), ("集水坑", "text"), ("排水沟", "text"))),
               pointers=(out("为准", "建筑图", "other_discipline"),)),
        # 29/33
        stated("29/33", "406D0", "电梯井吊钩及具体位置应配合电梯井土建图要求施工", ("406D0",), tier="view", view_key="untitled",
               view_kind="untitled", pointers=(out("配合", "电梯井土建图", "other_discipline"),)),
        stated("29/33", "40527", "图中未给出配筋的梁详见“梁配筋补充表”", ("40527",), tier="view", view_key=ROOF_BEAMS_29,
               view_type="beam_plan", view_kind="plan",
               scope=FxScope(parts=("楼梯", "电梯机房", "屋面"),
                             part_sources=(("楼梯", "view_title"), ("电梯机房", "view_title"), ("屋面", "view_title"))),
               pointers=(FxPointer("详见", BEAM_SCHEDULE, "sheet_text", "same_sheet", ("25A49",), ("29/33",)),)),
    )


FIXTURE_TARGETS = (
    FxTarget("施工总说明", "in_set", "general_notes", ("84944", "84194"), ("01/33", "04/33")),
    FxTarget("建筑图", "not_in_set", "other_discipline"),
    FxTarget("建筑做法", "not_in_set", "other_discipline"),
    FxTarget("电气图纸", "not_in_set", "other_discipline"),
    FxTarget("电梯井土建图", "not_in_set", "other_discipline"),
    FxTarget("电梯资料(或结合门洞顶过梁设置)", "not_in_set", "other_discipline"),
    FxTarget("图集22G101-3", "not_in_set", "atlas"),
    FxTarget("22G101-3-94", "not_in_set", "atlas"),
    FxTarget("桩基础工程说明", "not_in_set", "missing_document"),
    FxTarget("本图大样1", "same_sheet", "same_sheet", ("6DC25",), ("05/33",)),
)


# =========================================================================== small made-up subjects


@dataclass(frozen=True)
class FakeSource:
    drawing_id: str
    formal_number: str
    handles: tuple[str, ...]
    text: str
    written: str
    name: str | None
    value_m: float | None
    status: str = "stated"


@dataclass(frozen=True)
class FakeLevel:
    level_id: str
    names: tuple[str, ...]
    value_m: float | None
    sources: tuple[FakeSource, ...]
    nature: str = "structural"
    zone_status: str | None = "one"


@dataclass(frozen=True)
class FakeFrame:
    frame_id: str
    coords: dict[tuple[str, str], float]

    def coord(self, label: str, orientation: str) -> float | None:
        return self.coords.get((label, orientation))


class FakeSkeleton:
    schedules = ()

    def __init__(self, levels=(), frames=(), views: dict[tuple[str, str], str] | None = None) -> None:
        self.levels = tuple(levels)
        self._frames = {frame.frame_id: frame for frame in frames}
        self._views = dict(views or {})

    def levels_named(self, name: str):
        key = level_name_key(name)
        return tuple(level for level in self.levels if key in {level_name_key(item) for item in level.names})

    def registration(self, drawing_id: str, view_key: str):
        if (drawing_id, view_key) not in self._views:
            raise KeyError(view_key)
        return SimpleNamespace(frame_id=self._views[(drawing_id, view_key)])

    def frame(self, frame_id: str):
        return self._frames.get(frame_id)


@dataclass(frozen=True)
class FxRoom:
    drawing_id: str
    formal_number: str
    view_key: str
    handles: tuple[str, ...]
    text: str


def level_source(formal: str, handle: str, written: str, name: str | None, value: float | None, status: str = "stated") -> FakeSource:
    return FakeSource(f"D{formal[:2]}", formal, (handle,), written, written, name, value, status)


MAIN_ROOF = FakeLevel("lv:22.500", ("主屋面",), 22.5, (level_source("10/33", "58AB2", "主屋面(标高22.50m)", "主屋面", 22.5),))
STAIR_ROOF = FakeLevel("lv:26.200", ("楼电梯屋面",), 26.2, (level_source("11/33", "58AB5", "楼电梯屋面(标高26.20m)", "楼电梯屋面", 26.2),))
SLOPE_TOP = FakeLevel("lv:26.200:a", (), 26.2, (level_source("29/33", "3B62C", "26.200", None, 26.2),), nature="architectural")


def span(low: float | None, high: float | None, low_name: str | None = None, high_name: str | None = None) -> LevelNeed:
    return LevelNeed((LevelItem(NeedEnd(low_name, low, low_name or f"{low}"), NeedEnd(high_name, high, high_name or f"{high}"),
                                raw=f"{low_name or low}~{high_name or high}"),))


def at(level: float) -> LevelNeed:
    return LevelNeed((LevelItem(NeedEnd(None, level, f"{level}"), NeedEnd(None, level, f"{level}"), raw=f"{level}", single=True),))


def make_gap(kind: str = GAP_VALUE_ABSENT, field: str = FIELD_CONCRETE, *, member_type: str | None = MEMBER_COLUMN,
             member_words: tuple[str, ...] = ("柱", "框架柱"), part_words: tuple[str, ...] = (), level: LevelNeed | None = None,
             drawing_id: str = "D08", formal: str = "08/33", view_key: str = "v1", subject_kind: str = "column_instance",
             evidence: tuple[EvidenceRef, ...] = (), reason: str = "test", **need: Any) -> Gap:
    full = GapNeed(member_type=member_type, member_words=member_words, part_words=part_words, drawings=(drawing_id,),
                   level=level, **need)
    ref = SubjectRef(subject_kind, drawing_id, view_key, "k1", "subject", ("H1",))
    subject = GapSubject(subject_kind, drawing_id, formal, view_key, "subject", (ref,))
    gap_id = gap_identity(kind, field, (subject_kind, drawing_id, view_key), full.signature())
    return Gap(gap_id, kind, field, subject, full, reason, evidence)


def say(statement_id: str, *values: FxValue, drawing_id: str = "D01", formal: str = "01/33", tier: str = "project",
        topics=(), **extra: Any) -> FxStatement:
    handles = extra.pop("handles", (statement_id.rsplit(":", 1)[-1],))
    return FxStatement(f"st:{drawing_id}:{statement_id}", drawing_id, formal, extra.pop("text", statement_id), handles,
                       frozenset((*topics, *(value.quantity for value in values))), values, tier=tier, **extra)


def index_of(*statements: FxStatement, levels=(), targets=(), rooms=None, frames=(), views=None) -> FixtureIndex:
    return FixtureIndex(statements, skeleton=FakeSkeleton(levels, frames, views), targets=targets, rooms=rooms)


def by_role(gap: Gap, role: str) -> list:
    value = gap.resolution.value
    return [use for use in (value.statements if value else ()) if use.role == role]


def ids(uses) -> set[str]:
    return {use.statement_id for use in uses}


def handles_of(uses) -> set[str]:
    return {handle for use in uses for handle in use.handles}


FRAME = FakeFrame("main", {**{(label, "x"): 6000.0 * n for n, label in enumerate("12345")}, ("A", "y"): 0.0, ("C", "y"): 12000.0})
FRAMED = dict(frames=(FRAME,), views={("D08", "v1"): "main"})
"""The made-up subjects' frame (D08, view v1): axes 1–5 at 6 m, A and C."""

ROW1_C40 = say("96DAC", grade("C40", "96DAC", "柱", "剪力墙"), scope=FxScope(members=("柱", "剪力墙"), level=ROW1, undetermined=ROW1_OPEN))
ROW1_C35 = say("96E31", grade("C35", "96E31", "梁", "板"), scope=FxScope(members=("梁", "板"), level=ROW1, undetermined=ROW1_OPEN))
ROW2_C35 = say("96DAE", grade("C35", "96DAE", "梁", "板", "柱"), scope=FxScope(members=("梁", "板", "柱"), level=ROW2))
TABLE = (ROW1_C40, ROW1_C35, ROW2_C35)


class LevelAndMemberChecks(unittest.TestCase):
    """4.1–4.3: member words, levels (intervals, bounds, 含), the floor rule, R3 borrowing."""

    def resolve(self, gap: Gap, *statements: FxStatement, levels=()) -> Gap:
        return resolve_gap(gap, index_of(*statements, levels=levels))

    def test_member_word_identity_and_type(self) -> None:
        column = make_gap(level=span(-0.05, 4.15))
        resolved = self.resolve(column, *TABLE)
        self.assertEqual(resolved.resolution.status, STATUS_RESOLVED)
        self.assertEqual(resolved.resolution.value.value, "C40")
        self.assertEqual(ids(by_role(resolved, ROLE_SOURCE)), {"st:D01:96DAC"})
        checks = {use.statement_id: use.checks for use in resolved.resolution.value.statements}
        self.assertNotIn("st:D01:96E31", checks)  # 梁、板 against a column: fails, not listed
        verdicts = check_statement(column, ROW1_C35, index_of())
        self.assertEqual(verdicts[0].applicability, "fails")
        self.assertIn(REASON_MEMBER_MISMATCH, verdicts[0].reasons)

    def test_other_word_of_the_same_type_blocks_another_value(self) -> None:
        slab = make_gap(member_type=MEMBER_SLAB, member_words=("板", "楼板", "现浇板"), level=at(4.15), subject_kind="slab_panel")
        roof = say("R1", grade("C30", "R1", "屋面板"), scope=FxScope(members=("屋面板",)))
        resolved = self.resolve(slab, *TABLE, roof)
        self.assertEqual(resolved.resolution.status, STATUS_CANDIDATES)
        self.assertEqual(resolved.resolution.reason, "same_member_type_other_value_undecidable")
        self.assertIn("st:D01:R1", {candidate.statement_id for candidate in resolved.resolution.candidates})
        same_value = say("R2", grade("C35", "R2", "屋面板"), scope=FxScope(members=("屋面板",)))
        self.assertEqual(self.resolve(slab, *TABLE, same_value).resolution.status, STATUS_RESOLVED)

    def test_universal_and_sheet_notes_hold_without_member_words(self) -> None:
        gap = make_gap(member_type=MEMBER_FOUNDATION, member_words=("筏板",), part_words=("BPB01", "筏板"),
                       field=FIELD_IMPERMEABILITY, level=span(-3.1, -2.5), subject_kind="marked_slab")
        universal = say("U", imp("P8", "U"), scope=FxScope(universal="本工程"))
        project = say("V", imp("P8", "V"), scope=FxScope(universal="本项目"))
        sheet_note = say("S", imp("P8", "S"), drawing_id="D08", formal="08/33", tier="sheet")
        elsewhere = say("E", imp("P8", "E"), drawing_id="D05", formal="05/33", tier="sheet")
        spread = say("J", imp("P8", "J"), scope=FxScope(universal="均"))  # 均/所有: over what the sentence names
        in_detail = say("D", imp("P8", "D"), view_type="detail", view_kind="detail", scope=FxScope(universal="本工程"))
        cases = ((universal, CHECK_HOLDS), (project, CHECK_HOLDS), (sheet_note, CHECK_HOLDS), (elsewhere, CHECK_UNDECIDABLE),
                 (spread, CHECK_UNDECIDABLE), (in_detail, CHECK_UNDECIDABLE))
        for statement, outcome in cases:
            verdict = check_statement(gap, statement, index_of())[0]
            member = next(check for check in verdict.checks if check.name == rules.CHECK_MEMBER)
            self.assertEqual(member.outcome, outcome, statement.statement_id)

    def test_interval_split_at_a_bound(self) -> None:
        resolved = self.resolve(make_gap(level=span(4.15, 22.45), subject_kind="column_schedule_row"), *TABLE)
        value = resolved.resolution.value
        self.assertEqual(resolved.resolution.status, STATUS_RESOLVED)
        self.assertIsNone(value.value)
        self.assertEqual([(s.lower.value_m, s.upper.value_m, s.value) for s in value.segments],
                         [(4.15, 7.75, "C40"), (7.75, 22.45, "C35")])
        self.assertNotIn("thin_segment", value.flags)
        thin = self.resolve(make_gap(level=span(7.65, 15.15)), *TABLE).resolution.value
        self.assertEqual([s.value for s in thin.segments], ["C40", "C35"])
        self.assertIn("thin_segment", thin.flags)

    def test_point_on_a_bound_follows_what_is_written(self) -> None:
        slab = make_gap(member_type=MEMBER_SLAB, member_words=("板", "楼板", "现浇板"), level=at(7.75), subject_kind="slab_panel")
        resolved = self.resolve(slab, *TABLE)
        self.assertEqual(resolved.resolution.value.value, "C35")
        self.assertEqual(ids(by_role(resolved, ROLE_SOURCE)), {"st:D01:96E31"})  # 含标高7.750
        related = {use.statement_id: use.reason for use in by_role(resolved, ROLE_RELATED)}
        self.assertEqual(related, {"st:D01:96DAE": "level_undecidable"})  # 以上: 含 not written
        column = make_gap(level=at(7.75))
        open_row1 = replace(ROW1_C40, scope=replace(ROW1_C40.scope, level=replace(ROW1, upper=replace(ROW1.upper, inclusive=None))))
        self.assertEqual(self.resolve(column, open_row1, ROW2_C35).resolution.status, STATUS_CANDIDATES)
        closed_row1 = replace(ROW1_C40, scope=replace(ROW1_C40.scope, level=replace(ROW1, upper=replace(ROW1.upper, inclusive=False))))
        self.assertEqual(self.resolve(column, closed_row1, ROW2_C35).resolution.status, STATUS_CANDIDATES)
        closed = check_statement(column, closed_row1, index_of())[0]
        self.assertEqual((closed.applicability, closed.reasons), ("fails", (REASON_LEVEL_MISMATCH,)))

    def test_named_bound_compares_names(self) -> None:
        roof = say("N", grade("C30", "N", "柱"),
                   scope=FxScope(members=("柱",), level=FxLevel("above", "屋顶层以上", FxBound("屋顶层", None, "屋顶层"))))

        def level(gap: Gap):
            return next(c for c in check_statement(gap, roof, index_of())[0].checks if c.name == rules.CHECK_LEVEL)

        self.assertEqual(level(make_gap(level=span(9.0, 11.0))).outcome, CHECK_UNDECIDABLE)
        self.assertEqual(level(make_gap(level=span(None, 30.0, low_name="屋顶层"))).outcome, CHECK_HOLDS)

    def test_floor_rule_is_for_members_standing_on_the_foundation(self) -> None:
        column = make_gap(level=span(None, -0.05, low_name="基础顶面"))
        self.assertEqual(self.resolve(column, *TABLE).resolution.value.value, "C40")
        footing = make_gap(member_type=MEMBER_FOUNDATION, member_words=("柱",), level=span(-3.1, -2.5))
        level = next(c for c in check_statement(footing, ROW1_C40, index_of())[0].checks if c.name == rules.CHECK_LEVEL)
        self.assertEqual((level.outcome, level.reason), (CHECK_UNDECIDABLE, "floor_rule_not_applicable"))

    def test_axis_scope(self) -> None:
        gap = make_gap(level=span(9.0, 11.0), axes=(("x", ("1", "2")),))

        def column(name: str, *labels: str, orientation: str = "x") -> FxStatement:
            return say(name, grade("C30", name, "柱"), scope=FxScope(members=("柱",), axes=(FxAxis("range", labels, orientation),)))

        def axis(statement: FxStatement, subject: Gap = gap, index: FixtureIndex | None = None):
            index = index or index_of(**FRAMED)
            return next(c for c in check_statement(subject, statement, index)[0].checks if c.name == rules.CHECK_AXIS)

        inside, outside, across = column("A1", "1", "4"), column("A2", "3", "5"), column("A3", "A", "C", orientation="y")
        self.assertEqual(axis(inside).outcome, CHECK_HOLDS)
        self.assertEqual((axis(outside).outcome, axis(outside).reason), (CHECK_FAILS, "scope_axis_mismatch"))
        self.assertEqual(axis(across).outcome, CHECK_UNDECIDABLE)
        unknown = axis(inside, make_gap(level=span(9.0, 11.0)))
        self.assertEqual((unknown.outcome, unknown.reason), (CHECK_UNDECIDABLE, "subject_axes_unknown"))
        unframed = axis(outside, index=index_of())  # no frame coordinates: no guess from the order of the labels
        self.assertEqual((unframed.outcome, unframed.reason), (CHECK_UNDECIDABLE, "axis_frame_unknown"))
        annex = replace(outside, scope=replace(outside.scope, frame_id="annex:2"))
        self.assertEqual((axis(annex).outcome, axis(annex).reason), (CHECK_UNDECIDABLE, "axis_frame_differs"))
        self.assertEqual(resolve_gap(gap, index_of(ROW2_C35, outside, **FRAMED)).resolution.value.value, "C35")
        self.assertEqual(resolve_gap(gap, index_of(ROW2_C35, inside, **FRAMED)).resolution.status, STATUS_CONFLICT)
        blocked = resolve_gap(gap, index_of(ROW2_C35, across, **FRAMED))  # 柱 C30 may cover the subject: no value
        self.assertEqual((blocked.resolution.status, blocked.resolution.reason),
                         (STATUS_CANDIDATES, "same_member_other_value_undecidable"))
        same = replace(across, values=(grade("C35", "A3", "柱"),))
        self.assertEqual(resolve_gap(gap, index_of(ROW2_C35, same, **FRAMED)).resolution.status, STATUS_RESOLVED)
        self.assertEqual(resolve_gap(gap, index_of(ROW2_C35, outside)).resolution.status, STATUS_CANDIDATES)

    def test_unreadable_scope_is_undecidable(self) -> None:
        unread = replace(ROW2_C35, scope=replace(ROW2_C35.scope, undetermined=("member_phrase_unparsed",)))
        verdict = check_statement(make_gap(level=span(9.0, 11.0)), unread, index_of())[0]
        self.assertEqual(verdict.applicability, APPLICABILITY_UNKNOWN)
        self.assertIn((rules.CHECK_READABLE, CHECK_UNDECIDABLE, "member_phrase_unparsed"),
                      [(c.name, c.outcome, c.reason) for c in verdict.checks])
        self.assertEqual(resolve_gap(make_gap(level=span(9.0, 11.0)), index_of(unread)).resolution.status, STATUS_CANDIDATES)

    def test_unreadable_level_phrase_is_undecidable(self) -> None:
        unreadable = replace(ROW2_C35, scope=replace(ROW2_C35.scope, undetermined=("level_phrase_unparsed",)))
        verdict = check_statement(make_gap(level=span(9.0, 11.0)), unreadable, index_of())[0]
        level = next(c for c in verdict.checks if c.name == rules.CHECK_LEVEL)
        self.assertEqual((level.outcome, level.reason), (CHECK_UNDECIDABLE, "level_phrase_unparsed"))
        named = check_statement(make_gap(level=span(None, -0.05, low_name="基础顶面")), ROW1_C40, index_of())[0]
        self.assertEqual(named.applicability, APPLIES)  # level_name_unresolved:基础顶面 is not unreadable

    def test_named_level_borrowed_by_r3(self) -> None:
        gap = make_gap(level=span(None, 26.2, low_name="主屋面", high_name="楼电梯屋面"))
        resolved = self.resolve(gap, *TABLE, levels=(MAIN_ROOF,))
        value = resolved.resolution.value
        self.assertEqual(value.value, "C35")
        self.assertEqual(value.rules, ("R3.named_level", "R1.concrete_grade_by_level"))
        self.assertEqual([(basis.name, basis.value_m) for basis in value.level_basis], [("主屋面", 22.5)])
        self.assertEqual(value.level_basis[0].sources[0].handles, ("58AB2",))
        unnamed = self.resolve(gap, *TABLE)  # no number for 主屋面: the span may start below 7.750
        self.assertEqual((unnamed.resolution.status, unnamed.resolution.reason), (STATUS_CANDIDATES, "level_undecidable"))
        self.assertIsNone(unnamed.resolution.value)
        twice = FakeLevel("lv:30", ("主屋面",), 30.0, (level_source("13/33", "X", "主屋面(30.000)", "主屋面", 30.0),))
        several = self.resolve(gap, *TABLE, levels=(MAIN_ROOF, twice))  # two numbers: none is borrowed
        self.assertEqual((several.resolution.status, several.resolution.reason), (STATUS_CANDIDATES, "level_undecidable"))

    def test_title_level_without_a_number_is_an_unknown_level(self) -> None:
        """X2's ``title_level_unresolved:<name>``: the level is unknown, the statement is still read."""

        roof = FxBound("屋顶层", None, "屋顶层")
        titled = say("T", grade("C30", "T", "柱"), scope=FxScope(members=("柱",), level=FxLevel("at", "屋顶层", roof, roof),
                                                                  undetermined=("title_level_unresolved:屋顶层",)))
        verdict = check_statement(make_gap(level=span(9.0, 11.0)), titled, index_of())[0]
        self.assertNotIn(rules.CHECK_READABLE, {check.name for check in verdict.checks})
        level = next(check for check in verdict.checks if check.name == rules.CHECK_LEVEL)
        self.assertEqual(level.outcome, CHECK_UNDECIDABLE)
        self.assertNotIn("title_level_unresolved", verdict.reasons)
        unparsed = replace(titled, scope=replace(titled.scope, undetermined=("member_phrase_unparsed",)))
        self.assertIn(rules.CHECK_READABLE, {c.name for c in check_statement(make_gap(level=span(9.0, 11.0)), unparsed, index_of())[0].checks})
        known = replace(titled, scope=replace(titled.scope, level=None))
        self.assertEqual(check_statement(make_gap(level=span(9.0, 11.0)), known, index_of())[0].applicability, APPLIES)

    def test_unknown_level_resolves_only_when_the_rows_agree_on_every_level(self) -> None:
        slab = make_gap(member_type=MEMBER_SLAB, member_words=("板",), level=LevelNeed(unknown=True), subject_kind="slab_panel")
        resolved = self.resolve(slab, *TABLE)
        self.assertEqual(resolved.resolution.value.value, "C35")
        self.assertIn("level_cases_agree", resolved.resolution.value.flags)
        self.assertEqual(self.resolve(make_gap(level=LevelNeed(unknown=True)), *TABLE).resolution.status, STATUS_CANDIDATES)
        open_row1 = replace(ROW1_C35, scope=replace(ROW1_C35.scope, level=replace(ROW1, upper=replace(ROW1.upper, inclusive=None))))
        self.assertEqual(self.resolve(slab, open_row1, ROW2_C35).resolution.status, STATUS_CANDIDATES)
        gap_below = replace(ROW2_C35, scope=replace(ROW2_C35.scope, level=FxLevel("above", "标高8.000以上", FxBound("8.000", 8.0))))
        self.assertEqual(self.resolve(slab, ROW1_C35, gap_below).resolution.status, STATUS_CANDIDATES)
        roof_words = [replace(row, values=(replace(row.values[0], members=("屋面板",)),), scope=replace(row.scope, members=("屋面板",)))
                      for row in (ROW1_C35, ROW2_C35)]
        self.assertEqual(self.resolve(slab, *roof_words).resolution.status, STATUS_CANDIDATES)  # member undecidable too
        named_floor = replace(ROW1_C35, scope=replace(ROW1_C35.scope, level=replace(ROW1, lower=FxBound("屋顶层", None, "屋顶层"))))
        self.assertEqual(self.resolve(slab, named_floor, ROW2_C35).resolution.status, STATUS_CANDIDATES)


class ScopeAndOutcomeRules(unittest.TestCase):
    """4.1/4.4: restriction, default vs specific, qualifiers, value form, headers, links, outcome."""

    def setUp(self) -> None:
        self.raft = make_gap(GAP_VALUE_CROSS_CHECK, FIELD_IMPERMEABILITY, member_type=MEMBER_FOUNDATION, member_words=("筏板",),
                             part_words=("BPB01", "筏板", "基础"), level=span(-3.1, -2.5), drawing_id="D06", formal="06/33",
                             subject_kind="marked_slab")
        self.pit_only = say("9415B", imp("P8", "9415B"), handles=("9415B", "94106"), scope=FxScope(
            parts=("电梯基坑",), restriction=FxRestriction("仅用于", "电梯基坑处", ("电梯基坑",)),
            level=FxLevel("below", "±0.0以下", None, FxBound("±0.0", 0.0))))
        self.raft_p6 = say("6B8DE", imp("P6", "6B8DE", "基础"), drawing_id="D06", formal="06/33", tier="sheet",
                           scope=FxScope(members=("基础",)))
        self.project_p8 = say("82B88", imp("P8", "82D00"), drawing_id="D04", formal="04/33", handles=("82B88", "82D00"),
                              scope=FxScope(parts=("地下室",), part_sources=(BASEMENT,), universal="本工程"))

    def test_conflict_is_kept_and_no_value_is_picked(self) -> None:
        resolved = resolve_gap(self.raft, index_of(self.pit_only, self.raft_p6, self.project_p8))
        self.assertEqual(resolved.resolution.status, STATUS_CONFLICT)
        value = resolved.resolution.value
        self.assertIsNone(value.value)
        self.assertEqual(value.segments, ())
        conflicting = {use.statement_id: use.applicability for use in by_role(resolved, ROLE_CONFLICTING)}
        self.assertEqual(conflicting, {"st:D01:9415B": RESTRICTED_ELSEWHERE, "st:D06:6B8DE": APPLIES, "st:D04:82B88": APPLIES})

    def test_restricted_value_also_given_to_the_subject_conflicts(self) -> None:
        resolved = resolve_gap(self.raft, index_of(self.pit_only, self.project_p8))
        self.assertEqual(resolved.resolution.status, STATUS_CONFLICT)
        self.assertEqual(resolved.resolution.reason, "restricted_value_also_stated_for_subject")
        alone = resolve_gap(self.raft, index_of(self.pit_only))
        self.assertEqual((alone.resolution.status, alone.resolution.reason), (STATUS_NOT_STATED, "only_restricted_elsewhere"))
        unregistered = say("R9", imp("P8", "R9", "筏板"),
                           scope=FxScope(members=("筏板",), restriction=FxRestriction("仅用于", "设备基础处", ())))
        verdict = check_statement(self.raft, unregistered, index_of())[0]
        self.assertIn((rules.CHECK_RESTRICTION, CHECK_UNDECIDABLE), [(c.name, c.outcome) for c in verdict.checks])
        self.assertEqual(resolve_gap(self.raft, index_of(unregistered)).resolution.status, STATUS_CANDIDATES)
        pit = replace(self.raft, need=replace(self.raft.need, part_words=("电梯基坑",)))
        checks = {check.name: check.outcome for check in check_statement(pit, self.pit_only, index_of())[0].checks}
        self.assertEqual((checks[rules.CHECK_RESTRICTION], checks[rules.CHECK_PART]), (CHECK_HOLDS, CHECK_HOLDS))
        raft_checks = {check.name: check.outcome for check in check_statement(self.raft, self.pit_only, index_of())[0].checks}
        self.assertEqual(raft_checks[rules.CHECK_RESTRICTION], CHECK_FAILS)

    def test_universal_word_is_not_narrowed_by_a_title_part(self) -> None:
        """04/33 "本工程…P8" under the title 地下室 (ruling 2, review Major 2: 本工程/本项目 only, never in a detail)."""

        verdict = check_statement(self.raft, self.project_p8, index_of())[0]
        self.assertEqual(verdict.applicability, APPLIES)
        part = next(check for check in verdict.checks if check.name == rules.CHECK_PART)
        self.assertEqual(part.reason, "universal_word_over_title_part")
        own_part = replace(self.project_p8, scope=replace(self.project_p8.scope, part_sources=(("地下室", "text"),)))
        self.assertEqual(check_statement(self.raft, own_part, index_of())[0].applicability, APPLICABILITY_UNKNOWN)
        not_universal = replace(self.project_p8, scope=replace(self.project_p8.scope, universal=None))
        self.assertEqual(check_statement(self.raft, not_universal, index_of())[0].applicability, APPLICABILITY_UNKNOWN)
        spread = replace(self.project_p8, scope=replace(self.project_p8.scope, universal="均"))
        self.assertEqual(check_statement(self.raft, spread, index_of())[0].applicability, APPLICABILITY_UNKNOWN)
        in_detail = replace(self.project_p8, view_type="detail", view_kind="detail")
        self.assertEqual(check_statement(self.raft, in_detail, index_of())[0].applicability, APPLICABILITY_UNKNOWN)
        typed_detail = replace(self.project_p8, view_type="detail")  # no view_kind: the view type says detail
        self.assertEqual(check_statement(self.raft, typed_detail, index_of())[0].applicability, APPLICABILITY_UNKNOWN)

    def test_default_yields_to_a_specific_statement(self) -> None:
        default = say("D", imp("P6", "D", "筏板"), scope=FxScope(members=("筏板",), default_marker="未注明"))
        resolved = resolve_gap(self.raft, index_of(default, self.project_p8))
        self.assertEqual(resolved.resolution.status, STATUS_RESOLVED)
        self.assertEqual(resolved.resolution.value.value, "P8")
        self.assertEqual(ids(by_role(resolved, ROLE_OVERRIDDEN_DEFAULT)), {"st:D01:D"})
        spread = say("J", imp("P6", "J"), scope=FxScope(universal="均", default_marker="未注明"))  # 均 is not 本工程
        blocked = resolve_gap(self.raft, index_of(spread, self.project_p8))
        self.assertEqual((blocked.resolution.status, blocked.resolution.reason), (STATUS_CANDIDATES, "linked_other_value_undecidable"))

    def test_qualified_ranged_and_multiple_values_are_never_adopted(self) -> None:
        cushion = make_gap(field=FIELD_CUSHION_THICKNESS, member_type=MEMBER_CUSHION, member_words=("垫层",),
                           level=span(-3.1, -2.5), subject_kind="marked_slab")
        at_least = say("Q", thick("不小于100mm", 100.0, "Q", "垫层"), scope=FxScope(members=("垫层",)))
        at_least = replace(at_least, values=(replace(at_least.values[0], qualifier="ge"),))
        about = say("A", replace(thick("约100mm", 100.0, "A", "垫层"), qualifier="approx"), scope=FxScope(members=("垫层",)))
        ranged = say("G", replace(thick("100", 100.0, "G", "垫层"), range_role="low"), scope=FxScope(members=("垫层",)))
        two = say("M", thick("100", 100.0, "M", "垫层"), thick("150", 150.0, "M", "垫层"), scope=FxScope(members=("垫层",)))
        for statement, reason in ((at_least, REASON_QUALIFIER), (about, REASON_QUALIFIER), (ranged, REASON_AMBIGUOUS),
                                  (two, REASON_AMBIGUOUS)):
            resolved = resolve_gap(cushion, index_of(statement))
            self.assertEqual(resolved.resolution.status, STATUS_CANDIDATES, statement.statement_id)
            self.assertEqual({candidate.reason for candidate in resolved.resolution.candidates}, {reason}, statement.statement_id)
        flagged = replace(say("F", thick("100", 100.0, "F", "垫层"), scope=FxScope(members=("垫层",))), flags=("multi_value",))
        self.assertEqual(resolve_gap(cushion, index_of(flagged)).resolution.status, STATUS_CANDIDATES)

    def test_header_cells_never_state_a_value(self) -> None:
        """GN-6: the C25/C35/C40 of the anchorage table header."""

        header = replace(say("941FC", grade("C35", "941FC"), scope=FxScope(members=("柱",))), flags=("table_header",))
        gap = make_gap(level=span(9.0, 11.0))
        resolved = resolve_gap(gap, index_of(header))
        self.assertEqual(resolved.resolution.status, STATUS_NOT_STATED)
        self.assertEqual(check_statement(gap, header, index_of())[0].applicability, "fails")

    def test_unlinked_statements_are_not_listed(self) -> None:
        column = make_gap(level=span(9.0, 11.0))
        loose = say("6C5AF", grade("C30", "6C5AF"), drawing_id="D06", formal="06/33", tier="view", view_type="detail",
                    scope=FxScope(parts=("电梯基坑",), part_sources=(("电梯基坑", "view_title"),)))
        generic = say("93F1C", grade("C25", "93F1C", qualifier="le"))
        resolved = resolve_gap(column, index_of(ROW2_C35, loose, generic))
        self.assertEqual(resolved.resolution.value.value, "C35")
        self.assertEqual({use.statement_id for use in resolved.resolution.value.statements}, {"st:D01:96DAE"})
        self.assertNotIn("related_value_differs", resolved.resolution.value.flags)
        on_subject_sheet = replace(column, need=replace(column.need, drawings=("D06",)))
        listed = resolve_gap(on_subject_sheet, index_of(ROW2_C35, loose))
        self.assertEqual(ids(by_role(listed, ROLE_RELATED)), {"st:D06:6C5AF"})
        self.assertNotIn("related_value_differs", listed.resolution.value.flags)  # no member word ties C30 to it
        self.assertIn("label_value_differs", listed.resolution.value.flags)  # a bare label of another part
        same_value = replace(loose, values=(grade("C35", "6C5AF"),))
        alone = resolve_gap(on_subject_sheet, index_of(ROW2_C35, same_value))
        self.assertNotIn("corroborated", alone.resolution.value.flags)  # a loose detail value does not corroborate
        self.assertNotIn("label_value_differs", alone.resolution.value.flags)

    def test_reader_text_that_disagrees_keeps_the_value_open(self) -> None:
        stated_c30 = (EvidenceRef("D06", "06/33", ("X1",), "混凝土C30", "value", "C30"),)
        gap = make_gap(GAP_VALUE_CROSS_CHECK, member_type=MEMBER_FOUNDATION, member_words=("筏板",), part_words=("筏板",),
                       level=span(-3.1, -2.5), subject_kind="marked_slab", evidence=stated_c30)
        raft = say("6B8DC", grade("C35", "6B8DC", "筏板"), scope=FxScope(members=("筏板",)))
        resolved = resolve_gap(gap, index_of(raft))
        self.assertEqual((resolved.resolution.status, resolved.resolution.reason), (STATUS_CANDIDATES, "reader_value_differs"))
        self.assertIn("C30", {candidate.value for candidate in resolved.resolution.candidates})

    def test_written_forms_of_one_value_agree(self) -> None:
        stated_100 = (EvidenceRef("D06", "06/33", ("X2",), "垫层100", "value", "100"),)
        gap = make_gap(GAP_VALUE_CROSS_CHECK, FIELD_CUSHION_THICKNESS, member_type=MEMBER_CUSHION, member_words=("垫层",),
                       part_words=("筏板",), level=span(-3.1, -2.5), subject_kind="marked_slab", evidence=stated_100)
        source = say("S", thick("100mm", 100.0, "S", "垫层"), scope=FxScope(members=("垫层",), parts=("筏板",)))
        related = say("R", thick("100", 100.0, "R", "垫层"), scope=FxScope(members=("垫层",), parts=("基坑",)))
        resolved = resolve_gap(gap, index_of(source, related))
        self.assertEqual((resolved.resolution.status, resolved.resolution.value.value), (STATUS_RESOLVED, "100mm"))
        self.assertIn("st:D01:R", ids(by_role(resolved, ROLE_RELATED)))
        self.assertNotIn("related_value_differs", resolved.resolution.value.flags)

    def test_local_conflict_is_kept_with_every_text(self) -> None:
        evidence = (EvidenceRef("D11", "11/33", ("4D7FB",), "LZ-36", "plan_mark", "LZ-36"),
                    EvidenceRef("D11", "11/33", ("5A9F2",), "KZ-36", "schedule_cell_mark", "KZ-36"))
        gap = make_gap(GAP_VALUE_CONFLICT, FIELD_MARK, evidence=evidence, value="LZ-36")
        resolved = resolve_gap(gap, index_of())
        self.assertEqual((resolved.resolution.status, resolved.resolution.rule), (STATUS_CONFLICT, "R2.local_conflict"))
        self.assertEqual(handles_of(by_role(resolved, ROLE_CONFLICTING)), {"4D7FB", "5A9F2"})

    def test_kinds_without_a_lookup_and_unregistered_fields(self) -> None:
        index = index_of(*TABLE)
        for kind, reason in ((GAP_VALUE_DOUBTFUL, "model_only_kind"), (GAP_BINDING_AMBIGUOUS, "no_cross_sheet_lookup"),
                             (GAP_GRID_UNLABELLED, "lookup_not_in_first_batch")):
            resolved = resolve_gap(make_gap(kind, FIELD_MARK), index)
            self.assertEqual((resolved.resolution.status, resolved.resolution.reason), (STATUS_UNRESOLVED, reason))
        slab_impermeability = make_gap(field=FIELD_IMPERMEABILITY, member_type=MEMBER_SLAB, member_words=("板",), level=at(4.15))
        self.assertIsNone(rule_for(slab_impermeability))  # GN-3: a floor slab borrows no impermeability
        self.assertEqual(resolve_gap(slab_impermeability, index).resolution.reason, "no_registered_rule")
        settled = make_gap().with_resolution(Resolution(STATUS_RESOLVED, "existing.cross_bind", ("existing.cross_bind",)))
        self.assertIs(resolve_gap(settled, index), settled)


RAFT_PARTS = ("BPB01", "筏板", "基础", "水池", "底板")


def raft_gap(field: str, kind: str = GAP_VALUE_ABSENT, member_type: str = MEMBER_FOUNDATION,
             member_words: tuple[str, ...] = ("筏板", "基础"), evidence: tuple[EvidenceRef, ...] = ()) -> Gap:
    """BPB01 as the readers give it: drawn on 05/33, its sheet notes on 06/33."""

    need = GapNeed(member_type=member_type, member_words=member_words, part_words=RAFT_PARTS, drawings=("D05", "D06"),
                   level=span(-3.1, -2.5))
    ref = SubjectRef("marked_slab", "D05", "primary", "BPB01", "BPB01", ("6EE95",))
    subject = GapSubject("marked_slab", "D05", "05/33", "primary", "BPB01", (ref,))
    return Gap(gap_identity(kind, field, ("marked_slab", "D05", "primary", "BPB01"), need.signature()), kind, field, subject, need,
               "test", evidence)


RAFT_C35_06 = say("6B8DC", grade("C35", "6B8DC", "筏板"), drawing_id="D06", formal="06/33", tier="sheet",
                  scope=FxScope(members=("筏板",), parts=("筏板",), part_sources=(("筏板", "text"),)))
FOUNDATION_C35_01 = say("94132", grade("C35", "94132"), scope=FxScope(members=("基础",), parts=("基础",),
                                                                        part_sources=(("基础", "row_header"),)))
LOCAL_C35 = (EvidenceRef("D06", "06/33", ("6B8DC",), "筏板混凝土等级C35", "value", "C35"),)


class WrongUseIsBlocked(unittest.TestCase):
    """Review X3 (fedcd499) A1–A11 and the precise rule: once a level piece has one adoptable value,
    a statement tied to the subject that may apply and gives another single adoptable value (or a
    limit the value breaks) keeps it open; only a bare value in a title's context is exempt."""

    def raft(self, *extra: FxStatement) -> Gap:
        gap = raft_gap(FIELD_CONCRETE, GAP_VALUE_CROSS_CHECK, evidence=LOCAL_C35)
        return resolve_gap(gap, index_of(RAFT_C35_06, FOUNDATION_C35_01, *extra))

    def assert_open(self, gap: Gap, reason: str | None = None) -> None:
        resolution = gap.resolution
        self.assertNotEqual(resolution.status, STATUS_RESOLVED, (resolution.status, resolution.value and resolution.value.flags))
        self.assertIsNone(resolution.value.value if resolution.value else None)
        if reason is not None:
            self.assertEqual(resolution.reason, reason)

    def test_baseline_resolves(self) -> None:
        resolved = self.raft()
        self.assertEqual((resolved.resolution.status, resolved.resolution.value.value), (STATUS_RESOLVED, "C35"))

    def test_a1_the_subjects_mark(self) -> None:
        named = say("X1", grade("C30", "X1"), drawing_id="D06", formal="06/33", tier="sheet", text="BPB01混凝土强度等级C30",
                    scope=FxScope(marks=("BPB01",)))
        self.assert_open(self.raft(named), "linked_other_value_undecidable")

    def test_a2_the_subjects_part_written_in_the_text(self) -> None:
        pool = say("X2", grade("C30", "X2"), drawing_id="D06", formal="06/33", tier="sheet", text="水池混凝土强度等级C30",
                   scope=FxScope(parts=("水池",), part_sources=(("水池", "text"),)))
        self.assert_open(self.raft(pool), "linked_other_value_undecidable")

    def test_a3_loose_value_in_a_detail_of_the_subject(self) -> None:
        detail = say("X3", grade("C30", "X3"), drawing_id="D06", formal="06/33", tier="view", view_key="筏板大样",
                     view_type="detail", view_kind="detail", source_kind="loose_text", text="C30",
                     scope=FxScope(parts=("筏板",), part_sources=(("筏板", "view_title"),)))
        self.assert_open(self.raft(detail), "linked_other_value_undecidable")

    def test_a4_project_clause_without_member_or_part_words(self) -> None:
        column = make_gap(level=span(None, -0.05, low_name="基础顶面"))
        general = say("X4", grade("C30", "X4"), text="混凝土强度等级C30", scope=FxScope())
        out_ = resolve_gap(column, index_of(*TABLE, general))
        self.assert_open(out_, "linked_other_value_undecidable")
        self.assertIn("st:D01:X4", {candidate.statement_id for candidate in out_.resolution.candidates})
        limit = say("X4b", grade("C25", "X4b", qualifier="le"), text="混凝土强度等级不大于C25时…", scope=FxScope())
        self.assertEqual(resolve_gap(column, index_of(*TABLE, limit)).resolution.value.value, "C40")  # 01/33 93F1C: no value

    def test_a5_project_clause_naming_a_part_only(self) -> None:
        column = make_gap(level=span(None, -0.05, low_name="基础顶面"))
        basement = say("X5", grade("C45", "X5"), drawing_id="D04", formal="04/33", text="地下室混凝土强度等级C45",
                       scope=FxScope(parts=("地下室",), part_sources=(("地下室", "text"),)))
        self.assert_open(resolve_gap(column, index_of(*TABLE, basement)), "linked_other_value_undecidable")
        tied_by_the_part_alone = (replace(basement, source_kind="loose_text"),                    # not a clause
                                  replace(basement, values=(grade("C45", "X5", qualifier="ge"),)))  # no single value
        for statement in tied_by_the_part_alone:
            self.assert_open(resolve_gap(column, index_of(*TABLE, statement)), "linked_other_value_undecidable")

    def test_a6_jun_in_a_detail_does_not_override_its_title_part(self) -> None:
        gap = raft_gap(FIELD_CUSHION_GRADE, member_type=MEMBER_CUSHION, member_words=("垫层",))
        pit = say("X6", grade("C20", "X6", "垫层"), drawing_id="D06", formal="06/33", tier="view", view_key="集水坑大样",
                  view_type="detail", view_kind="detail", text="垫层均为C20",
                  scope=FxScope(members=("垫层",), parts=("集水坑",), part_sources=(("集水坑", "view_title"),), universal="均"))
        self.assert_open(resolve_gap(gap, index_of(pit)))
        project = replace(pit, scope=replace(pit.scope, universal="本工程"))  # 本工程 in a detail: not project-wide either
        self.assert_open(resolve_gap(gap, index_of(project)))
        footing = say("80B54", grade("C15", "80B54", "垫层"), drawing_id="D05", formal="05/33", tier="sheet", topics=("cushion",),
                      scope=FxScope(members=("垫层",)))
        self.assert_open(resolve_gap(gap, index_of(footing, pit)), "same_member_other_value_undecidable")
        self.assertEqual(resolve_gap(gap, index_of(footing)).resolution.value.value, "C15")

    def test_a7_a_limit_the_value_breaks(self) -> None:
        column = make_gap(level=span(None, -0.05, low_name="基础顶面"))
        at_least = say("X7", grade("C45", "X7", "柱", qualifier="ge"), text="柱混凝土强度等级不低于C45", scope=FxScope(members=("柱",)))
        self.assert_open(resolve_gap(column, index_of(*TABLE, at_least)), "applying_limit_not_met")
        met = say("X7b", grade("C30", "X7b", "柱", qualifier="ge"), text="柱混凝土强度等级不低于C30", scope=FxScope(members=("柱",)))
        self.assertEqual(resolve_gap(column, index_of(*TABLE, met)).resolution.value.value, "C40")

    def test_a8_level_cases_go_through_the_same_block(self) -> None:
        words = ("板", "楼板", "现浇板")
        slab = make_gap(member_type=MEMBER_SLAB, member_words=words, level=LevelNeed(unknown=True), subject_kind="slab_panel")
        cantilever = say("X8", grade("C30", "X8", "挑板"), text="挑板C30", scope=FxScope(members=("挑板",)))
        known = make_gap(member_type=MEMBER_SLAB, member_words=words, level=span(9.0, 9.0), subject_kind="slab_panel")
        self.assert_open(resolve_gap(known, index_of(*TABLE, cantilever)), "same_member_type_other_value_undecidable")
        self.assert_open(resolve_gap(slab, index_of(*TABLE, cantilever)), "same_member_type_other_value_undecidable")
        self.assertIn("level_cases_agree", resolve_gap(slab, index_of(*TABLE)).resolution.value.flags)

    def test_a9_thickness_in_metres_is_not_a_millimetre_value(self) -> None:
        gap = raft_gap(FIELD_CUSHION_THICKNESS, member_type=MEMBER_CUSHION, member_words=("垫层",))

        def written(unit: str | None) -> FxStatement:
            return say("X9", FxValue(FIELD_THICKNESS, "0.1m", 0.1, "X9", ("垫层",), unit=unit), drawing_id="D06", formal="06/33",
                       tier="sheet", text="垫层厚度0.1m", scope=FxScope(members=("垫层",), parts=("筏板",), part_sources=(("筏板", "text"),)))

        self.assert_open(resolve_gap(gap, index_of(written("m"))))
        for unit, adoptable in (("m", False), ("cm", False), ("M", False), ("mm", True), ("MM", True), ("毫米", True), ("", True),
                                (None, True)):
            self.assertEqual(check_statement(gap, written(unit), index_of())[0].adoptable, adoptable, unit)
        source = say("S", thick("100mm", 100.0, "S", "垫层"), drawing_id="D05", formal="05/33", tier="sheet", scope=FxScope(members=("垫层",)))
        self.assert_open(resolve_gap(gap, index_of(source, written("m"))), "applying_unit_not_comparable")
        same_digits = replace(written("cm"), values=(FxValue(FIELD_THICKNESS, "100", 100.0, "X9", ("垫层",), unit="cm"),))
        self.assert_open(resolve_gap(gap, index_of(source, same_digits)), "applying_unit_not_comparable")

    def test_a10_a_level_of_another_nature_is_never_adoptable(self) -> None:
        evidence = (EvidenceRef("D29", "29/33", ("3B62C",), "26.200", "value", "26.200"),)
        gap = make_gap(GAP_VALUE_KIND_MISMATCH, FIELD_TOP_ELEVATION, member_type=MEMBER_SLAB, member_words=("板",),
                       subject_kind="slab_panel", drawing_id="D29", formal="29/33", value="26.200", number=26.2,
                       nature="architectural_slope", evidence=evidence)
        slope = say("3B62C", FxValue("level", "26.200", 26.2, "3B62C"), drawing_id="D29", formal="29/33", tier="sheet",
                    text="板面为建筑找坡标高26.200", scope=FxScope())
        for nature in (None, "architectural", "unknown"):
            statement = replace(slope, values=(replace(slope.values[0], nature=nature),))
            verdicts = check_statement(gap, statement, index_of())
            self.assertTrue(verdicts, nature)
            self.assertFalse(any(verdict.adoptable for verdict in verdicts), nature)
            self.assertIn(rules.REASON_KIND_MISMATCH, verdicts[0].reasons, nature)
        structural = replace(slope, values=(replace(slope.values[0], nature="structural"),))
        self.assertTrue(check_statement(gap, structural, index_of())[0].adoptable)
        both = say("V", grade("C35", "V", "筏板"), thick("600mm", 600.0, "V", "筏板"), scope=FxScope(members=("筏板",)))
        self.assertEqual([verdict.value for verdict in check_statement(raft_gap(FIELD_CONCRETE), both, index_of())], ["C35"])
        self.assertEqual(check_statement(gap, both, index_of()), ())  # a grade is no level

    def test_a11_scoped_only_top_elevation_is_not_read_from_the_title_name(self) -> None:
        gap = make_gap(GAP_VALUE_SCOPED_ONLY, FIELD_TOP_ELEVATION, member_type=MEMBER_SLAB, member_words=("板",),
                       subject_kind="slab_panel", name="主屋面", end="at")
        self.assertIsNone(rule_for(gap))
        self.assertNotEqual(resolve_gap(gap, index_of(levels=(MAIN_ROOF,))).resolution.status, STATUS_RESOLVED)

    # ------------------------------------------------------------------ the one exemption

    def test_bare_labels_in_a_title_context_are_exempt(self) -> None:
        """05/33 6C525 "C15混凝土" loose in the subject's plan labels what is drawn there: listed and
        flagged, never blocking. 06/33 6BF38 "C15" in 集水坑大样 (a detail of another part on the
        subject's sheet) is that detail's own: not listed for the subject at all."""

        pit = say("6BF38", grade("C15", "6BF38"), drawing_id="D06", formal="06/33", tier="view", view_key="集水坑大样",
                  view_type="detail", view_kind="detail", source_kind="loose_text", text="C15",
                  scope=FxScope(parts=("集水坑",), part_sources=(("集水坑", "view_title"),)))
        plan = say("6C525", grade("C15", "6C525"), drawing_id="D05", formal="05/33", tier="view", view_key="primary",
                   view_type="foundation_plan", view_kind="plan", source_kind="loose_text", text="C15混凝土",
                   scope=FxScope(parts=("基础",), part_sources=(("基础", "view_title"),)))
        resolved = self.raft(plan)
        self.assertEqual((resolved.resolution.status, resolved.resolution.value.value), (STATUS_RESOLVED, "C35"))
        self.assertIn(plan.statement_id, ids(by_role(resolved, ROLE_RELATED)))
        self.assertIn("label_value_differs", resolved.resolution.value.flags)
        self.assertNotIn("related_value_differs", resolved.resolution.value.flags)
        self.assertNotIn("label_value_differs", self.raft(replace(plan, values=(grade("C35", "6C525"),))).resolution.value.flags)
        resolved = self.raft(pit)
        self.assertEqual((resolved.resolution.status, resolved.resolution.value.value), (STATUS_RESOLVED, "C35"))
        self.assertNotIn(pit.statement_id, {use.statement_id for use in resolved.resolution.value.statements})
        self.assertNotIn("label_value_differs", resolved.resolution.value.flags)
        # with the subject drawn in that detail the detail is the subject's own: listed again
        gap = raft_gap(FIELD_CONCRETE, GAP_VALUE_CROSS_CHECK, evidence=LOCAL_C35)
        there = replace(gap.subject.refs[0], drawing_id="D06", view_key="集水坑大样")
        gap = replace(gap, subject=replace(gap.subject, refs=(*gap.subject.refs, there)))
        resolved = resolve_gap(gap, index_of(RAFT_C35_06, FOUNDATION_C35_01, pit))
        self.assertIn(pit.statement_id, ids(by_role(resolved, ROLE_RELATED)))
        not_a_label = (
            replace(plan, source_kind="note_clause"),                                       # a note of the plan
            replace(plan, view_kind="detail", view_type="detail"),                          # a detail of the subject's part
            replace(pit, scope=replace(pit.scope, part_sources=(("集水坑", "text"),))),      # its own part
            replace(pit, scope=replace(pit.scope, marks=("JSK1",))),                        # its own mark
            replace(pit, values=(grade("C15", "6BF38", "基础"),), scope=replace(pit.scope, members=("基础",))),  # a member word
        )
        for statement in not_a_label:
            gap = raft_gap(FIELD_CONCRETE, GAP_VALUE_CROSS_CHECK, evidence=LOCAL_C35)
            self.assert_open(resolve_gap(gap, index_of(RAFT_C35_06, FOUNDATION_C35_01, statement)))

    # ------------------------------------------------------------------ limits, ranges, approximate values

    def test_limits_ranges_and_approximate_values_against_the_value(self) -> None:
        cushion = raft_gap(FIELD_CUSHION_THICKNESS, member_type=MEMBER_CUSHION, member_words=("垫层",))
        source = say("S", thick("100mm", 100.0, "S", "垫层"), drawing_id="D05", formal="05/33", tier="sheet",
                     scope=FxScope(members=("垫层",)))

        def bound(name: str, *values: tuple[float, str | None, str | None], applies: bool = True) -> FxStatement:
            written = tuple(replace(thick(f"{number:g}", number, name, "垫层"), qualifier=qualifier or "eq", range_role=role)
                            for number, qualifier, role in values)
            parts = {} if applies else dict(parts=("集水坑",), part_sources=(("集水坑", "text"),))
            return say(name, *written, drawing_id="D06", formal="06/33", tier="sheet", scope=FxScope(members=("垫层",), **parts))

        cases = (
            (((100.0, "ge", None),), True), (((150.0, "ge", None),), False), (((120.0, "le", None),), True),
            (((80.0, "le", None),), False), (((100.0, "gt", None),), False), (((100.0, "lt", None),), False),
            (((100.0, "approx", None),), True), (((120.0, "approx", None),), False),
            (((80.0, None, "low"), (120.0, None, "high")), True), (((150.0, None, "low"), (200.0, None, "high")), False),
        )
        for values, allowed in cases:
            for applies, reason in ((True, "applying_limit_not_met"), (False, "same_member_other_value_undecidable")):
                resolved = resolve_gap(cushion, index_of(source, bound("B", *values, applies=applies)))
                if allowed:
                    self.assertEqual(resolved.resolution.value.value, "100mm", (values, applies))
                else:
                    self.assert_open(resolved, reason)
        several = replace(bound("M", (150.0, None, None), (200.0, None, None)), flags=("multi_value",))
        self.assertEqual(resolve_gap(cushion, index_of(source, several)).resolution.value.value, "100mm")  # ruling 5: hint only

    # ------------------------------------------------------------------ final confirmation (fedcd499): X3-1, X3-2

    def unparsed(self, statement_id: str, drawing_id: str, formal: str) -> FxStatement:
        return say(statement_id, grade("C30", statement_id, "柱"), drawing_id=drawing_id, formal=formal,
                   text="基础顶面-3.550至7.750柱混凝土强度等级为C30", scope=FxScope(members=("柱",), undetermined=("level_phrase_unparsed",)))

    def test_two_unparsed_level_rows_are_not_level_cases(self) -> None:
        """A level phrase X2 could not read bounds nothing: it is no level case, alone or doubled."""

        index = index_of(self.unparsed("U1", "D01", "01/33"), self.unparsed("U2", "D04", "04/33"))
        self.assert_open(resolve_gap(make_gap(level=span(8.35, 12.0)), index))

    def test_an_unparsed_level_row_and_a_level_row_are_not_level_cases(self) -> None:
        above = say("R1", grade("C30", "R1", "柱"), drawing_id="D04", formal="04/33", text="7.750以上柱混凝土强度等级为C30",
                    scope=FxScope(members=("柱",), level=FxLevel("above", "7.750以上", lower=FxBound("7.750", 7.75, inclusive=True))))
        index = index_of(self.unparsed("U1", "D01", "01/33"), above)
        self.assert_open(resolve_gap(make_gap(level=LevelNeed(unknown=True)), index))

    def test_an_exclusion_with_the_same_value_is_no_corroboration(self) -> None:
        """04/33 "除地下室外,柱…均为C40" said of a basement column (X2: exclusion:地下室) may not apply."""

        column = make_gap(part_words=("地下室",))
        source = say("S40", grade("C40", "S40", "柱"), text="柱混凝土强度等级为C40", scope=FxScope(members=("柱",)))
        plain = say("E1", grade("C40", "E1", "柱"), drawing_id="D04", formal="04/33", text="柱混凝土强度等级均为C40",
                    scope=FxScope(members=("柱",), universal="均"))
        self.assertIn("corroborated", resolve_gap(column, index_of(source, plain)).resolution.value.flags)
        excluding = replace(plain, text="除地下室外,柱混凝土强度等级均为C40", scope=replace(plain.scope, undetermined=("exclusion:地下室",)))
        resolved = resolve_gap(column, index_of(source, excluding))
        self.assertEqual((resolved.resolution.status, resolved.resolution.value.value), (STATUS_RESOLVED, "C40"))
        self.assertNotIn("corroborated", resolved.resolution.value.flags)


class NamesPointersRooms(unittest.TestCase):
    """R3 (names, level nature), R4 (pointers, room extents)."""

    def test_named_level(self) -> None:
        index = index_of(levels=(MAIN_ROOF, STAIR_ROOF, SLOPE_TOP))
        self.assertEqual((named_level(index, "主屋面").status, named_level(index, "主屋面").value_m), ("numbered", 22.5))
        self.assertEqual(named_level(index, "基础顶面").status, "unnumbered")
        stair = named_level(index, "楼梯屋面")
        self.assertEqual(stair.status, "unnumbered")
        self.assertEqual([value for _, value, _ in stair.candidates], [22.5, 26.2])
        twice = FakeLevel("lv:30", ("主屋面",), 30.0, (level_source("13/33", "X", "主屋面(30.000)", "主屋面", 30.0),))
        self.assertEqual(named_level(index_of(levels=(MAIN_ROOF, twice)), "主屋面").status, "several")
        room_only = replace(MAIN_ROOF, zone_status="room_only")
        self.assertEqual(named_level(index_of(levels=(room_only,)), "主屋面").status, "unnumbered")
        architectural = replace(MAIN_ROOF, nature="architectural")
        self.assertEqual(named_level(index_of(levels=(architectural,)), "主屋面").status, "unnumbered")

    def test_name_gaps(self) -> None:
        index = index_of(levels=(MAIN_ROOF, STAIR_ROOF))
        evidence = (EvidenceRef("D12", "12/33", ("5AE17",), "基础顶面", "level"),)
        floor = resolve_gap(make_gap(GAP_NAME_UNRESOLVED, FIELD_LEVEL_LOWER, name="基础顶面", evidence=evidence), index)
        self.assertEqual((floor.resolution.status, floor.resolution.value), (STATUS_NOT_STATED, None))  # GN-5
        main = resolve_gap(make_gap(GAP_NAME_UNRESOLVED, FIELD_LEVEL_LOWER, name="主屋面"), index)
        self.assertEqual((main.resolution.status, main.resolution.value.value, main.resolution.value.number),
                         (STATUS_RESOLVED, "22.500", 22.5))
        stair = resolve_gap(make_gap(GAP_NAME_UNRESOLVED, FIELD_LEVEL_LOWER, name="楼梯屋面"), index)
        self.assertEqual(stair.resolution.status, STATUS_CANDIDATES)
        twice = FakeLevel("lv:30", ("主屋面",), 30.0, (level_source("13/33", "X", "主屋面(30.000)", "主屋面", 30.0),))
        several = resolve_gap(make_gap(GAP_NAME_UNRESOLVED, FIELD_LEVEL_UPPER, name="主屋面"), index_of(levels=(MAIN_ROOF, twice)))
        self.assertEqual((several.resolution.status, several.resolution.reason, several.resolution.value),
                         (STATUS_CANDIDATES, "name_has_several_numbers", None))
        self.assertEqual(sorted(candidate.value for candidate in several.resolution.candidates), ["22.500", "30.000"])

    def test_architectural_level_is_never_a_slab_top(self) -> None:
        evidence = (EvidenceRef("D29", "29/33", ("3B62C",), "26.200", "value", "26.200"),)
        gap = make_gap(GAP_VALUE_KIND_MISMATCH, FIELD_TOP_ELEVATION, member_type=MEMBER_SLAB, subject_kind="slab_panel",
                       value="26.200", number=26.2, nature="architectural_slope", evidence=evidence)
        resolved = resolve_gap(gap, index_of(levels=(STAIR_ROOF, SLOPE_TOP)))
        self.assertEqual(resolved.resolution.status, STATUS_CANDIDATES)
        self.assertIsNone(resolved.resolution.value)
        self.assertEqual([candidate.handles for candidate in resolved.resolution.candidates], [("3B62C",), ("58AB5",)])
        ranged = replace(gap, need=replace(gap.need, nature="range"))
        self.assertEqual(resolve_gap(ranged, index_of()).resolution.reason, "range_value_kept")

    def test_pointer_targets(self) -> None:
        in_set = FxPointer("详", "施工总说明", "general_notes", "in_set", ("A", "B"), ("01/33", "04/33"))
        source = say("P1", drawing_id="D06", formal="06/33", tier="sheet", topics=("reference", "construction_joint"), pointers=(in_set,))
        clause = say("C1", drawing_id="A", formal="01/33", topics=("construction_joint",))
        other = say("C2", drawing_id="B", formal="04/33", topics=("load",))
        context = say("P2", drawing_id="D06", formal="06/33", topics=("reference",),
                      pointers=(FxPointer("见", "本图", "same_sheet", "same_sheet"),))
        ambiguous = say("P3", topics=("reference",), pointers=(FxPointer("参见", "平面图", "plan_view", "ambiguous"),))
        missing = say("P4", topics=("reference",), pointers=(out("另详", "桩基础工程说明", "missing_document"),))
        unnumbered = say("P6", topics=("reference",), pointers=(FxPointer("见", "柱配筋表", "column_schedule", "in_set"),))
        index = index_of(source, clause, other, context, ambiguous, missing, unnumbered)
        found = resolve_gaps(pointer_gaps(index), index)
        by_target = {gap.need.target: gap for gap in found}
        self.assertEqual(set(by_target), {"施工总说明", "平面图", "桩基础工程说明", "柱配筋表"})
        schedule = by_target["柱配筋表"]  # in the set by name, but no drawing to open
        self.assertEqual((schedule.where.route, schedule.resolution.status, schedule.resolution.reason),
                         ("no_pointer", STATUS_UNRESOLVED, "target_unresolved"))
        notes = by_target["施工总说明"]
        self.assertEqual((notes.where.route, notes.where.targets), (ROUTE_IN_SET, ("01/33", "04/33")))
        self.assertEqual([target.formal_number for target in notes.resolution.targets], ["01/33", "04/33"])
        self.assertEqual({candidate.statement_id for candidate in notes.resolution.candidates}, {"st:A:C1"})
        self.assertEqual(by_target["平面图"].resolution.reason, "target_ambiguous")
        pile = by_target["桩基础工程说明"]
        self.assertEqual((pile.where.route, pile.resolution.status, pile.resolution.reason),
                         (ROUTE_EXTERNAL, STATUS_NOT_IN_SET, "named_document_not_in_set"))
        self.assertEqual(pile.resolution.external[0].target, "桩基础工程说明")

    def test_pointer_of_the_plain_5_2_shape(self) -> None:
        plain = SimpleNamespace(word="详见", target="建筑图", kind="other_discipline")
        statement = say("P5", topics=("reference",))
        shaped = SimpleNamespace(**{f.name: getattr(statement, f.name) for f in fields(statement) if f.name != "pointers"},
                                 pointer=plain)
        index = FixtureIndex((shaped,))
        found = resolve_gaps(pointer_gaps(index), index)
        self.assertEqual([(gap.need.target, gap.resolution.status) for gap in found], [("建筑图", STATUS_NOT_IN_SET)])

    def test_plain_pointer_is_looked_up_from_its_sheet(self) -> None:
        """X2's ``targets(name, from_drawing=, from_view=)``: a table title on the pointing sheet is
        that sheet's (the 梁配筋补充表 of 15/33 … 29/33); an index without them leaves it unknown."""

        asked = []

        class SheetAwareIndex(FixtureIndex):
            def targets(self, name: str, *, from_drawing: str | None = None, from_view: str | None = None) -> FxTarget:
                asked.append((name, from_drawing, from_view))
                if name == BEAM_SCHEDULE and from_drawing == "D29":
                    return FxTarget(name, "same_sheet", "sheet_text", ("D29",), ("29/33",))
                return FxTarget(name, "unknown", "unknown")

        plain = SimpleNamespace(word="详见", target=BEAM_SCHEDULE, kind=None)
        statement = say("40527", drawing_id="D29", formal="29/33", tier="view", topics=("reference",), view_key=ROOF_BEAMS_29)
        shaped = SimpleNamespace(**{f.name: getattr(statement, f.name) for f in fields(statement) if f.name != "pointers"},
                                 pointer=plain)
        self.assertEqual(pointer_gaps(SheetAwareIndex((shaped,))), ())
        self.assertEqual(asked, [(BEAM_SCHEDULE, "D29", ROOF_BEAMS_29)])
        by_name = FixtureIndex((shaped,))
        found = resolve_gaps(pointer_gaps(by_name), by_name)
        self.assertEqual([(gap.resolution.status, gap.resolution.reason) for gap in found], [(STATUS_UNRESOLVED, "target_unknown")])

    def test_a_stale_pointer_gap_keeps_x2_unknown(self) -> None:
        """A pointer gap whose statement this index no longer has is looked up by name (fedcd499 final
        X3-3): X2's unknown with a reason (本层… floor_named) stays unknown, whatever kind the gap recorded."""

        floor = FxPointer("详见", "本层梁配筋图", "unknown", "unknown")
        statement = say("P9", drawing_id="D29", formal="29/33", tier="sheet", topics=("reference",), pointers=(floor,))
        gap = pointer_gaps(index_of(statement))[0]
        stale = replace(gap, subject=replace(gap.subject, refs=(replace(gap.subject.refs[0], key="st:D29:stale"),)),
                        need=replace(gap.need, target_kind="missing_document"))
        unknown = FxTarget("本层梁配筋图", "unknown", "unknown", reason="floor_named")
        resolved = resolve_gap(stale, index_of(targets=(unknown,)))
        self.assertEqual((resolved.resolution.status, resolved.resolution.reason, resolved.resolution.external),
                         (STATUS_UNRESOLVED, "target_unknown", ()))

    def test_precedence_clauses(self) -> None:
        """以…为准 (design 7.3): outside the set it is a gap, unless a result carries it as a note
        (04/33 82BA7~2 beside the cushion clause; 06/33 6B8E4 stands alone)."""

        cushion = say("82BA7", grade("C15", "82BA7", "垫层"), drawing_id="D04", formal="04/33", topics=("cushion",),
                      scope=FxScope(members=("垫层",)))
        noted = say("82BA7~2", drawing_id="D04", formal="04/33", handles=("82BA7",), topics=("reference",),
                    pointers=(out("为准", "建筑做法", "other_discipline"),))
        alone = say("6B8E4", drawing_id="D06", formal="06/33", tier="sheet", topics=("reference", "level"),
                    pointers=(out("为准", "建筑图", "other_discipline"),))
        inside = say("P7", topics=("reference",), pointers=(FxPointer("为准", "施工总说明", "general_notes", "in_set", ("A",), ("01/33",)),))
        twice = say("P8", topics=("reference",), pointers=(out("详见", "建筑图", "other_discipline"), out("为准", "建筑图", "other_discipline")))
        index = index_of(cushion, noted, alone, inside, twice)
        raw = pointer_gaps(index)
        self.assertEqual(sorted((gap.subject.refs[0].key, gap.reason) for gap in raw),
                         [("st:D01:P8", "pointer:详见"), ("st:D04:82BA7~2", "pointer:为准"), ("st:D06:6B8E4", "pointer:为准")])
        grade_gap = raft_gap(FIELD_CUSHION_GRADE, member_type=MEMBER_CUSHION, member_words=("垫层",))
        found = resolve_gaps((*raw, grade_gap), index)
        pointers = sorted((gap.subject.refs[0].key, gap.resolution.status) for gap in found if gap.kind == GAP_REFERENCE_EXPLICIT)
        self.assertEqual(pointers, [("st:D01:P8", STATUS_NOT_IN_SET), ("st:D06:6B8E4", STATUS_NOT_IN_SET)])
        carried = next(gap for gap in found if gap.field == FIELD_CUSHION_GRADE)
        self.assertEqual(carried.resolution.value.value, "C15")
        self.assertIn(("precedence", "建筑做法", ("82BA7",)), [(n.kind, n.target, n.handles) for n in carried.resolution.value.notes])
        on_its_own = resolve_gap(next(gap for gap in raw if gap.subject.refs[0].key == "st:D04:82BA7~2"), index)
        self.assertEqual((on_its_own.resolution.status, on_its_own.resolution.external[0].target), (STATUS_NOT_IN_SET, "建筑做法"))
        level = next(gap for gap in found if gap.subject.refs[0].key == "st:D06:6B8E4")
        self.assertEqual(level.resolution.external[0].target, "建筑图")

    def test_room_extent(self) -> None:
        clause = (EvidenceRef("D19", "19/33", ("247C1",), "卫生间:7.700", "clause", "7.700"),)
        gap = make_gap(GAP_SCOPE_UNLOCATED, FIELD_TOP_ELEVATION, member_type=MEMBER_SLAB, subject_kind="slab_panel",
                       scope_texts=("卫生间",), evidence=clause, reason="scope_unlocated")
        none = resolve_gap(gap, index_of(rooms={"卫生间": ()}))
        self.assertEqual((none.resolution.status, none.resolution.external[0].target), (STATUS_NOT_IN_SET, "建筑图"))
        label = FxRoom("D16", "16/33", "primary", ("L1",), "卫生间")
        found = resolve_gap(gap, index_of(rooms={"卫生间": (label,)}))
        self.assertEqual((found.resolution.status, found.resolution.candidates[0].handles), (STATUS_CANDIDATES, ("L1",)))
        own = FxRoom("D08", "08/33", "v1", ("L2",), "卫生间")
        self.assertEqual(resolve_gap(gap, index_of(rooms={"卫生间": (own,)})).resolution.status, STATUS_NOT_IN_SET)
        without = SimpleNamespace(skeleton=None, statements=lambda **_: (), targets=lambda name: None)
        self.assertEqual(resolve_gap(gap, without).resolution.reason, "index_without_room_labels")
        axis = replace(gap, reason="axis_range_unlocated")
        self.assertEqual(resolve_gap(axis, index_of()).resolution.reason, "not_a_room_scope")

    def test_room_extent_when_room_labels_is_none(self) -> None:
        """X2's ``room_labels`` is None (not known) for an index built without the sheets' texts."""

        clause = (EvidenceRef("D19", "19/33", ("247C1",), "卫生间:7.700", "clause", "7.700"),)
        gap = make_gap(GAP_SCOPE_UNLOCATED, FIELD_TOP_ELEVATION, member_type=MEMBER_SLAB, subject_kind="slab_panel",
                       scope_texts=("卫生间",), evidence=clause, reason="scope_unlocated")
        unknown = SimpleNamespace(skeleton=None, statements=lambda **_: (), targets=lambda name: None, room_labels=lambda name: None)
        resolved = resolve_gap(gap, unknown)
        self.assertEqual((resolved.resolution.status, resolved.resolution.reason), (STATUS_UNRESOLVED, "index_without_room_labels"))
        self.assertEqual((resolved.resolution.external, resolved.resolution.candidates), ((), ()))


class PurityAndForms(unittest.TestCase):
    def test_deterministic_pure_and_serializable(self) -> None:
        gaps = (make_gap(level=span(4.15, 22.45)), make_gap(level=at(7.75), member_type=MEMBER_SLAB, member_words=("板",)))
        first = resolve_gaps(gaps, index_of(*TABLE))
        second = resolve_gaps(tuple(reversed(gaps)), index_of(*reversed(TABLE)))
        dump = lambda found: json.dumps([gap_dict(gap) for gap in found], ensure_ascii=False, sort_keys=True)  # noqa: E731
        self.assertEqual(dump(first), dump(second))
        self.assertTrue(all(gap.resolution is None for gap in gaps))
        with self.assertRaises(FrozenInstanceError):
            first[0].kind = "x"  # type: ignore[misc]
        for gap in first:
            json.dumps(resolution_dict(gap.resolution), ensure_ascii=False)
            if gap.resolution.value is not None:
                form = cross_sheet_value_dict(gap.resolution.value)
                self.assertEqual(form["provenance"], "cross_sheet")
                json.dumps(form, ensure_ascii=False)

    def test_gap_identity_is_stable(self) -> None:
        self.assertEqual(make_gap(level=at(4.15)).gap_id, make_gap(level=at(4.15)).gap_id)
        self.assertNotEqual(make_gap(level=at(4.15)).gap_id, make_gap(level=at(4.2)).gap_id)
        self.assertTrue(make_gap().gap_id.startswith("gap:"))

    @unittest.skipIf(x2_scope is None, "readers/statement_scope.py is not importable")
    def test_protocol_matches_x2_shapes(self) -> None:
        self.assertEqual(dict(MEMBER_TYPES), dict(x2_scope.MEMBER_TYPES))
        self.assertLessEqual({GRADE, IMPERMEABILITY, THICKNESS, FIELD_COVER, rules.QUANTITY_LEVEL}, set(x2_scope.QUANTITIES))
        wanted = {
            x2_scope.ParsedValue: {"quantity", "text", "number", "handle", "range_role", "qualifier", "members", "unit", "nature"},
            x2_scope.LevelBound: {"written", "value_m", "name", "inclusive"},
            x2_scope.LevelScope: {"kind", "lower", "upper", "text"},
            x2_scope.AxisScope: {"kind", "labels", "orientation"},
            x2_scope.Restriction: {"marker", "target", "parts"},
            x2_scope.StatementScope: {"members", "level", "axes", "parts", "part_sources", "rooms", "marks", "default_marker",
                                      "restriction", "universal", "undetermined", "frame_id"},
        }
        universal = getattr(x2_scope, "UNIVERSAL_RE", None)
        if universal is not None:  # X2 writes 本工程/本项目 into ``universal`` as they are
            self.assertTrue(all(universal.fullmatch(word) for word in rules.PROJECT_WIDE_WORDS))
        if x2_index is not None:
            wanted[x2_index.Statement] = {"statement_id", "drawing_id", "formal_number", "view_key", "view_type", "view_kind",
                                          "source_kind", "tier", "text", "handles", "topics", "values", "scope", "pointers", "flags"}
            wanted[x2_index.Pointer] = {"word", "target", "kind", "status", "drawing_ids", "formal_numbers"}
            wanted[x2_index.TargetMatch] = {"status", "kind", "drawing_ids", "formal_numbers"}
            wanted[x2_index.RoomLabel] = {"drawing_id", "formal_number", "view_key", "handles", "text"}
            for method in ("statements", "targets", "room_labels"):
                self.assertTrue(callable(getattr(x2_index.ProjectEvidence, method)), method)
            targets = inspect.signature(x2_index.ProjectEvidence.targets).parameters
            self.assertLessEqual({"from_drawing", "from_view"}, set(targets))
            self.assertEqual(set(x2_index.TARGET_STATUSES) - set(rules._X2_STATUS) - {"not_in_set"}, set())
        for shape, names in wanted.items():
            self.assertLessEqual(names, {item.name for item in fields(shape)}, shape.__name__)


# =========================================================================== the 33 sheets


@functools.lru_cache(maxsize=1)
def real_project() -> SimpleNamespace:
    from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort
    from cdm_ir.disciplines.structure.extractors.readers import load_sheet, project_unit_factor, split_subviews
    from cdm_ir.disciplines.structure.extractors.readers.column_bind import cross_bind
    from cdm_ir.disciplines.structure.extractors.readers.column_plan import read_column_plan
    from cdm_ir.disciplines.structure.extractors.readers.column_schedule import inline_rows, read_column_schedule
    from cdm_ir.disciplines.structure.extractors.readers.skeleton import build_skeleton
    from cdm_ir.disciplines.structure.extractors.readers.slab_rebar import read_slab_sheet

    port = CompilerSheetEntityPort(REAL_OUTPUTS)
    drawing_ids = port.drawing_ids()
    sheets = {drawing_id: load_sheet(port, drawing_id) for drawing_id in drawing_ids}
    views = {drawing_id: tuple(split_subviews(sheets[drawing_id])) for drawing_id in drawing_ids}
    column_ids = [d for d in drawing_ids if any(v.view_type in ("column_plan", "column_schedule") for v in views[d])]
    plans = [read_column_plan(v, port=port) for d in column_ids for v in views[d] if v.kind in ("plan", "untitled")]
    schedules = [read_column_schedule(v) for d in column_ids for v in views[d] if v.view_type == "column_schedule"]
    instances = [instance for reading in plans for instance in reading.instances]
    rows = [row for schedule in schedules for row in schedule.rows] + [row for reading in plans for row in inline_rows(reading)]
    binding = cross_bind(instances, rows)
    foundation = [d for d in drawing_ids if any(v.view_type == "foundation_plan" for v in views[d])]
    slab_ids = [d for d in drawing_ids if any(v.view_type == "slab_plan" for v in views[d]) or d in foundation]
    units = {(d, v.key): project_unit_factor(port, v) for d in slab_ids for v in views[d] if v.kind == "plan"}
    slabs = [
        read_slab_sheet(sheets[d], units=units, related=[sheets[o] for o in foundation if o != d] if d in foundation else [])
        for d in slab_ids
    ]
    reader_gaps = merge_gaps(column_gaps(plans, schedules, binding), slab_gaps(slabs))
    return SimpleNamespace(
        port=port, sheets=sheets, views=tuple(v for d in drawing_ids for v in views[d]), plans=plans, schedules=schedules,
        binding=binding, slabs=slabs, skeleton=build_skeleton(port), reader_gaps=reader_gaps,
        numbers={d: port.drawing_info(d).get("number") for d in drawing_ids},
    )


FIXTURE_ROOMS = {name: () for name in ("卫生间", "电梯机房", "排烟机房")}
"""No plan of the set labels the rooms of the room clauses (X2's ``room_labels`` on the sheets)."""


def fixture_index(project: SimpleNamespace) -> FixtureIndex:
    return FixtureIndex(fixture_statements(), skeleton=project.skeleton, targets=FIXTURE_TARGETS, rooms=FIXTURE_ROOMS)


def x2_evidence_index(project: SimpleNamespace) -> Any:
    return x2_index.build_project_evidence(project.port)


@functools.lru_cache(maxsize=1)
def real_x2_index() -> Any:
    return x2_evidence_index(real_project())


def resolved_digest() -> str:
    project = real_project()
    found = []
    for index in (fixture_index(project), *((x2_evidence_index(project),) if x2_index is not None else ())):
        found.extend(resolve_gaps(merge_gaps(project.reader_gaps, pointer_gaps(index)), index))
    text = json.dumps([gap_dict(gap) for gap in found], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normal(text: str) -> str:
    return "".join(text.split()).replace("，", ",").replace("；", ";").replace("：", ":")


FOUR_PHI_12 = {"447D9", "447DB", "236B9", "247CC", "39806", "3980B", "2484A"}


@unittest.skipUnless(HAS_REAL, "outputs/official-structure is not present")
class RealSheetGaps(unittest.TestCase):
    """The gaps the readers leave on the 33 sheets, and the fixture's texts against the sheets."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.project = real_project()

    def test_fixture_texts_are_the_sheets_texts(self) -> None:
        for statement in fixture_statements():
            sheet = self.project.sheets[statement.drawing_id]
            texts = []
            for handle in (*statement.handles, *statement.context_handles):
                entity = sheet.entity(handle)
                self.assertIsNotNone(entity, f"{statement.statement_id} {handle}")
                if handle in statement.handles:
                    texts.append(entity.text.value)
            joined = _normal("".join(texts))
            self.assertIn(_normal(statement.text), joined, statement.statement_id)
            for value in statement.values:
                self.assertIn(value.handle, statement.handles, statement.statement_id)
                written = _normal(sheet.entity(value.handle).text.value)
                self.assertIn(_normal(value.text).replace("不小于", ""), written, f"{statement.statement_id} {value.text}")

    def test_reader_gaps(self) -> None:
        gaps = self.project.reader_gaps
        self.assertEqual(len(gaps), len({gap.gap_id for gap in gaps}))
        self.assertEqual(sum(gap.subject.count for gap in gaps if gap.kind == GAP_VALUE_ABSENT and gap.field == FIELD_CONCRETE
                             and gap.subject.kind == "column_schedule_row"), 211)
        concrete_views = {(gap.subject.drawing_id, gap.subject.view_key) for gap in gaps
                          if gap.field == FIELD_CONCRETE and gap.subject.kind == "column_instance"}
        self.assertEqual(len(concrete_views), 8)
        slab_fields = [gap for gap in gaps if gap.field == FIELD_CONCRETE and gap.subject.kind.startswith("slab")]
        self.assertEqual(len(slab_fields), 11)
        again = merge_gaps(column_gaps(self.project.plans, self.project.schedules, self.project.binding), slab_gaps(self.project.slabs))
        self.assertEqual([gap_dict(gap) for gap in again], [gap_dict(gap) for gap in gaps])

    def test_column_subjects(self) -> None:
        plan = next(reading for reading in self.project.plans if reading.instances)
        instance = plan.instances[0]
        constructional = replace(instance, mark=replace(instance.mark, family="GZ", raw="GZ1", key="GZ1"))
        self.assertEqual(column_gaps([replace(plan, instances=(constructional,))]), ())
        schedule = next(reading for reading in self.project.schedules if reading.rows)
        row = replace(schedule.rows[0], mark="GZ1", mark_key="GZ1", mark_family="GZ", header_mark=None)
        self.assertEqual([gap for gap in column_gaps([], [replace(schedule, rows=(row,))]) if gap.field == FIELD_CONCRETE], [])
        level = instance.elevation_range
        on_level = replace(level, kind="at", raw="标高7.750", lower=replace(level.lower, name=None, value_m=7.75),
                           upper=replace(level.upper, name=None, value_m=7.75))
        found = [gap for gap in column_gaps([replace(plan, instances=(replace(instance, elevation_range=on_level),))])
                 if gap.field == FIELD_CONCRETE]
        self.assertEqual([item.single for gap in found for item in gap.need.level.items], [True])

    def test_slab_subjects(self) -> None:
        slabs = [gap for gap in self.project.reader_gaps if gap.field == FIELD_CONCRETE and gap.subject.kind.startswith("slab")]
        for gap in slabs:
            self.assertEqual("屋面板" in gap.need.member_words, "屋面" in gap.subject.label, gap.subject.label)
            written = {end.value_m for item in gap.need.level.items for end in (item.lower, item.upper)}
            self.assertFalse(written & {26.2, 31.6}, gap.subject.formal_number)  # 建筑找坡标高 is no slab level
        roofs = [gap for gap in slabs if gap.subject.formal_number in ("29/33", "30/33")]
        self.assertTrue(roofs and all(gap.need.level.unknown for gap in roofs))
        reading = next(r for r in self.project.slabs if any(v.field.default_top_elevation is not None for v in r.views))
        view = next(v for v in reading.views if v.field.default_top_elevation is not None)
        default = view.field.default_top_elevation
        slope = replace(view, field=replace(view.field, default_top_elevation=replace(default, elevation_kind="architectural_slope")))
        found = [gap for gap in slab_gaps([replace(reading, views=(slope,))]) if gap.field == FIELD_CONCRETE]
        self.assertTrue(found)
        for gap in found:
            self.assertTrue(gap.need.level.unknown)
            self.assertNotIn(tuple(default.handles), [tuple(item.handles) for item in gap.need.level.items])

    def test_four_phi_12_is_not_a_gap(self) -> None:
        """confirm_x1: the constructional-column bars "4φ12" of six slab sheets exist."""

        for gap in self.project.reader_gaps:
            cited = {h for ref in gap.subject.refs for h in ref.handles} | {h for item in gap.local_evidence for h in item.handles}
            self.assertFalse(cited & FOUR_PHI_12, gap.gap_id)
            if gap.field == FIELD_REINFORCEMENT and gap.subject.kind.startswith("slab"):
                self.assertEqual((gap.kind, gap.reason), (GAP_BINDING_AMBIGUOUS, "rebar_text_unbound"), gap.gap_id)

    @unittest.skipIf(x2_index is None, "readers/evidence_index.py is not importable")
    def test_no_plan_labels_the_rooms_of_the_room_clauses(self) -> None:
        index = real_x2_index()
        if not callable(getattr(index, "room_labels", None)):
            self.skipTest("X2's index has no room_labels")
        for name in FIXTURE_ROOMS:
            self.assertEqual(tuple(index.room_labels(name)), (), name)

    @unittest.skipIf(x2_index is None, "readers/evidence_index.py is not importable")
    def test_room_clauses_on_an_index_built_without_the_sheets_texts(self) -> None:
        built = real_x2_index()
        bare = x2_index.ProjectEvidence(fingerprint=built.fingerprint, skeleton=built.skeleton, all_statements=built.all_statements,
                                        view_entries=built.view_entries, sheets=built.sheets)
        self.assertIsNone(bare.room_labels("卫生间"))
        clauses = [gap for gap in self.project.reader_gaps if gap.kind == GAP_SCOPE_UNLOCATED and gap.need.scope_texts]
        self.assertEqual(sorted(gap.subject.formal_number for gap in clauses), ["19/33", "23/33", "27/33"])
        for gap in resolve_gaps(clauses, bare):
            self.assertEqual((gap.resolution.status, gap.resolution.reason), (STATUS_UNRESOLVED, "index_without_room_labels"))

    def test_digest_is_the_same_under_other_hash_seeds(self) -> None:
        digests = set()
        for seed in ("0", "4242"):
            env = dict(os.environ, PYTHONHASHSEED=seed)
            code = "from tests.test_cross_sheet_rules import resolved_digest; print(resolved_digest())"
            done = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=600)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            digests.add(done.stdout.strip().splitlines()[-1])
        digests.add(resolved_digest())
        self.assertEqual(len(digests), 1)


class GoldSamples:
    """Design 7.1 and 7.2 on one index (subclasses pick it)."""

    project: SimpleNamespace
    index: Any
    resolved: tuple[Gap, ...]
    beam_schedule_sheets: tuple[str, ...] = ()

    @classmethod
    def make_index(cls, project: SimpleNamespace) -> Any:
        raise NotImplementedError

    @classmethod
    def setUpClass(cls) -> None:
        cls.project = real_project()
        cls.index = cls.make_index(cls.project)
        cls.resolved = resolve_gaps(merge_gaps(cls.project.reader_gaps, pointer_gaps(cls.index)), cls.index)

    # ------------------------------------------------------------------ helpers

    def find(self, field: str, formal: str, subject_kind: str | None = None, kind: str | None = None, test=None) -> list[Gap]:
        return [
            gap for gap in self.resolved
            if gap.field == field and gap.subject.formal_number == formal
            and (subject_kind is None or gap.subject.kind == subject_kind) and (kind is None or gap.kind == kind)
            and (test is None or test(gap))
        ]

    def one(self, *args, **kwargs) -> Gap:
        found = self.find(*args, **kwargs)
        self.assertEqual(len(found), 1, [gap_dict(gap)["subject"] for gap in found])
        return found[0]

    @staticmethod
    def ends(gap: Gap) -> list[tuple]:
        level = gap.need.level
        return [(i.lower.name, i.lower.value_m, i.upper.name, i.upper.value_m) for i in (level.items if level else ())]

    @staticmethod
    def cited(gap: Gap) -> set[str]:
        return {h for ref in gap.subject.refs for h in ref.handles} | {h for item in gap.local_evidence for h in item.handles}

    def raft(self, field: str) -> Gap:
        found = [gap for gap in self.resolved if gap.subject.kind == "marked_slab" and gap.subject.label == "BPB01" and gap.field == field]
        self.assertEqual(len(found), 1)
        return found[0]

    def assert_value(self, gap: Gap, value: str, sources: set[str]) -> None:
        self.assertEqual(gap.resolution.status, STATUS_RESOLVED, gap_dict(gap))
        self.assertEqual(gap.resolution.value.value, value)
        self.assertLessEqual(sources, handles_of(by_role(gap, ROLE_SOURCE)))

    # ------------------------------------------------------------------ 7.1 counts

    def test_7_1_concrete_counts(self) -> None:
        rows = {}
        for gap in self.resolved:
            if gap.field != FIELD_CONCRETE or gap.kind != GAP_VALUE_ABSENT or gap.subject.kind != "column_schedule_row":
                continue
            value = gap.resolution.value
            key = value.value if value.value else ("split" if len(value.segments) == 2 else "other")
            rows[key] = rows.get(key, 0) + gap.subject.count
        self.assertEqual(rows, {"C40": 82, "C35": 120, "split": 9})
        views = {}
        for gap in self.resolved:
            if gap.field == FIELD_CONCRETE and gap.subject.kind == "column_instance":
                value = gap.resolution.value
                views.setdefault((gap.subject.formal_number, gap.subject.view_key), set()).add(value.value or "split")
        self.assertEqual(sorted((formal, values.pop()) for (formal, _), values in views.items()), [
            ("08/33", "C40"), ("09/33", "C35"), ("10/33", "C35"), ("11/33", "C35"), ("11/33", "C35"),
            ("33/33", "C40"), ("33/33", "C40"), ("33/33", "split"),
        ])
        slabs = [gap for gap in self.resolved if gap.field == FIELD_CONCRETE and gap.subject.kind.startswith("slab")]
        self.assertEqual(len(slabs), 11)
        self.assertTrue(all(gap.resolution.value.value == "C35" for gap in slabs))

    # ------------------------------------------------------------------ GX

    def test_gx_1(self) -> None:
        gap = self.one(FIELD_CONCRETE, "12/33", "column_schedule_row", test=lambda g: self.ends(g) == [("基础顶面", None, None, -0.05)])
        self.assertIn("5AE17", self.cited(gap))
        self.assert_value(gap, "C40", {"96DAB", "96E30", "96DAC"})
        self.assertNotIn("corroborated", gap.resolution.value.flags)  # one drawing says it
        self.assertEqual(cross_sheet_value_dict(gap.resolution.value)["provenance"], "cross_sheet")

    def test_gx_2(self) -> None:
        gap = self.one(FIELD_CONCRETE, "11/33", "column_schedule_row", test=lambda g: "5C406" in self.cited(g))
        self.assertEqual(self.ends(gap), [(None, 18.85, "主屋面", 22.5)])
        self.assert_value(gap, "C35", {"96DAD", "96DAE"})

    def test_gx_3(self) -> None:
        gap = self.one(FIELD_CONCRETE, "11/33", "column_schedule_row", test=lambda g: "5C411" in self.cited(g))
        value = gap.resolution.value
        self.assertEqual(gap.resolution.status, STATUS_RESOLVED)
        self.assertIsNone(value.value)
        self.assertEqual([(s.lower.value_m, s.upper.value_m, s.value) for s in value.segments],
                         [(4.15, 7.75, "C40"), (7.75, 22.45, "C35")])

    def test_gx_4(self) -> None:
        gap = self.one(FIELD_CONCRETE, "12/33", "column_schedule_row", test=lambda g: "58AED" in self.cited(g))
        self.assertEqual(self.ends(gap)[0][1], 22.45)
        self.assert_value(gap, "C35", {"96DAD", "96DAE"})

    def test_gx_5(self) -> None:
        gap = self.one(FIELD_CONCRETE, "08/33", "column_instance", test=lambda g: any(ref.key == "4B496" for ref in g.subject.refs))
        self.assert_value(gap, "C40", {"96DAB", "96E30", "96DAC"})

    def test_gx_6(self) -> None:
        gap = self.one(FIELD_CONCRETE, "11/33", "column_instance", test=lambda g: any(ref.key == "4D4FE" for ref in g.subject.refs))
        self.assert_value(gap, "C35", {"96DAD", "96DAE"})
        value = gap.resolution.value
        self.assertEqual(value.rules, ("R3.named_level", "R1.concrete_grade_by_level"))
        basis = value.level_basis[0]
        self.assertEqual((basis.name, basis.value_m), ("主屋面", 22.5))
        self.assertIn(("10/33", ("58AB2",)), [(ref.formal_number, ref.handles) for ref in basis.sources])
        self.assertEqual(gap.need.member_words, ("柱",))  # 梁上柱 or 框架柱: only the word both readings share
        rows = self.find(FIELD_MARK, "11/33", "column_schedule_row", kind=GAP_VALUE_CONFLICT,
                         test=lambda g: {"5A9F2", "5AA19"} <= self.cited(g))
        self.assertEqual([g.resolution.status for g in rows], [STATUS_CONFLICT])
        mark = self.one(FIELD_MARK, "11/33", "column_instance", test=lambda g: any(ref.key == "4D4FE" for ref in g.subject.refs))
        self.assertEqual(mark.resolution.status, STATUS_CONFLICT)
        marks = {(use.formal_number, use.value) for use in by_role(mark, ROLE_CONFLICTING)}
        self.assertLessEqual({("11/33", "LZ-36"), ("11/33", "KZ-36")}, marks)
        self.assertIn("5A9F2", handles_of(by_role(mark, ROLE_CONFLICTING)))

    def test_gx_7(self) -> None:
        gap = self.one(FIELD_CONCRETE, "19/33", test=lambda g: g.subject.kind.startswith("slab"))
        self.assertIn("247C1", self.cited(gap))
        self.assert_value(gap, "C35", {"96DAB", "96E30", "96E31"})
        self.assertEqual({tuple(s.statement_ids) for s in gap.resolution.value.segments}, {("st:84944:96E31",)})

    def test_gx_8(self) -> None:
        gap = self.one(FIELD_CONCRETE, "21/33", test=lambda g: g.subject.kind.startswith("slab"))
        self.assertIn("247EB", self.cited(gap))
        self.assert_value(gap, "C35", {"96DAD", "96DAE"})

    def test_gx_9(self) -> None:
        gap = self.raft(FIELD_CONCRETE)
        self.assertEqual(gap.kind, GAP_VALUE_CROSS_CHECK)
        self.assert_value(gap, "C35", {"6B8DC", "93EEC", "94132"})
        self.assertIn("corroborated", gap.resolution.value.flags)
        self.assertEqual({use.formal_number for use in by_role(gap, ROLE_SOURCE)}, {"01/33", "06/33"})
        labels = {use.value_handle: use.value for use in by_role(gap, ROLE_RELATED)}
        # 05/33's bare C15 label: listed, not blocking; 06/33's C15 in 集水坑大样 is that detail's own
        self.assertEqual({handle: labels.get(handle) for handle in ("6C525", "6BF38")}, {"6C525": "C15", "6BF38": None})
        self.assertIn("label_value_differs", gap.resolution.value.flags)

    def test_gx_10(self) -> None:
        gap = self.raft(FIELD_IMPERMEABILITY)
        self.assertEqual(gap.resolution.status, STATUS_CONFLICT)
        value = gap.resolution.value
        self.assertIsNone(value.value)
        self.assertEqual(len(value.statements), 4)
        self.assertEqual({use.formal_number for use in value.statements}, {"01/33", "04/33", "06/33"})
        # 06/33's 抗渗等级:P8 in 电梯基坑大样 is that detail's own, not the raft's; 04/33's project P8 stays
        self.assertFalse(any("6C5AF" in use.handles for use in value.statements))
        conflicting = by_role(gap, ROLE_CONFLICTING)
        self.assertEqual({frozenset(set(use.handles) & {"6B8DE", "82B88", "82D00", "9415B", "94106"}) for use in conflicting},
                         {frozenset({"6B8DE"}), frozenset({"82B88", "82D00"}), frozenset({"9415B", "94106"})})
        self.assertEqual({use.value for use in conflicting}, {"P6", "P8"})
        self.assertEqual([use.applicability for use in conflicting if "9415B" in use.handles], [RESTRICTED_ELSEWHERE])
        self.assertEqual({h for use in by_role(gap, ROLE_RELATED) for h in use.handles} & {"6C5AF", "93FA3"}, {"93FA3"})

    def test_gx_11(self) -> None:
        grade_gap = self.raft(FIELD_CUSHION_GRADE)
        self.assert_value(grade_gap, "C15", {"80B54", "9413C", "93EEB", "82BA7"})
        thickness = self.raft(FIELD_CUSHION_THICKNESS)
        self.assertEqual(thickness.resolution.status, STATUS_RESOLVED)
        self.assertEqual(thickness.resolution.value.number, 100.0)
        self.assertLessEqual({"80B54", "82BA7"}, handles_of(by_role(thickness, ROLE_SOURCE)))
        sand = [use for use in thickness.resolution.value.statements if use.statement_id == "st:84194:82B99"]
        self.assertEqual({(use.role, use.value) for use in sand}, {(ROLE_RELATED, "250"), (ROLE_RELATED, "100")})  # multi_value
        self.assertIn("related_value_differs", thickness.resolution.value.flags)
        for gap in (grade_gap, thickness):
            self.assertIn("corroborated", gap.resolution.value.flags)
            notes = [(note.kind, note.target, note.handles) for note in gap.resolution.value.notes]
            self.assertIn(("precedence", "建筑做法", ("82BA7",)), notes)

    def test_gx_12(self) -> None:
        pointers = [gap for gap in self.resolved if gap.kind == GAP_REFERENCE_EXPLICIT]
        construction = [gap for gap in pointers if "6B8F8" in self.cited(gap)]
        self.assertEqual(len(construction), 1)
        self.assertEqual(construction[0].resolution.status, STATUS_RESOLVED)
        self.assertEqual([t.formal_number for t in construction[0].resolution.targets], ["01/33", "04/33"])
        self.assertTrue(construction[0].resolution.candidates)
        self.assertTrue(all(c.formal_number in ("01/33", "04/33") for c in construction[0].resolution.candidates))
        pits = {gap.need.target: gap.resolution for gap in pointers if "6B8E9" in self.cited(gap)}
        self.assertEqual(pits["建筑图"].status, STATUS_NOT_IN_SET)
        self.assertEqual(pits["建筑图"].external[0].target, "建筑图")
        piles = [gap for gap in pointers if "82CE1" in self.cited(gap)]
        self.assertEqual([(gap.resolution.status, gap.resolution.external[0].target) for gap in piles],
                         [(STATUS_NOT_IN_SET, "桩基础工程说明")])
        self.assertFalse([gap for gap in pointers if gap.need.target and gap.need.target.startswith("平面图水池")])
        drains = [gap for gap in pointers if gap.subject.refs[0].key == f"st:{SHEETS['06/33']}:6B8E4"]  # 7.3: carried by no result
        self.assertEqual([(gap.reason, gap.resolution.status, gap.resolution.external[0].target) for gap in drains],
                         [("pointer:为准", STATUS_NOT_IN_SET, "建筑图")])
        self.assertFalse([gap for gap in pointers if gap.need.target == "建筑做法"])  # a note of the cushion results (GX-11)

    def test_beam_schedule_pointers_never_leave_the_set(self) -> None:
        """Review X3 Major 3: "图中未给出配筋的梁详见“梁配筋补充表”" names a table on its own sheet;
        as X2 resolved it, and looked up by name from that sheet, it is never outside the set."""

        found = [statement for statement in self.index.statements(topic="reference")
                 if any(pointer.target == BEAM_SCHEDULE for pointer in rules._pointers(statement))]
        self.assertEqual(sorted(statement.formal_number for statement in found), list(self.beam_schedule_sheets))
        for statement in found:
            for pointer in rules._pointers(statement):
                plain = SimpleNamespace(word=pointer.word, target=pointer.target, kind=None)
                for shape in (pointer, plain):
                    status = rules._pointer_match(self.index, shape, statement).status
                    self.assertNotIn(status, ("external", "missing"), statement.statement_id)
        for gap in self.resolved:
            if gap.need.target == BEAM_SCHEDULE:
                self.assertNotEqual(gap.resolution.status, STATUS_NOT_IN_SET, gap.gap_id)

    # ------------------------------------------------------------------ GN

    def test_gn_1(self) -> None:
        gap = self.one(FIELD_CONCRETE, "33/33", "column_instance", test=lambda g: "标高7.650m至标高15.150m" in (g.subject.view_key or ""))
        value = gap.resolution.value
        self.assertIsNone(value.value)
        self.assertEqual([(s.lower.value_m, s.upper.value_m, s.value) for s in value.segments],
                         [(7.65, 7.75, "C40"), (7.75, 15.15, "C35")])
        self.assertIn("thin_segment", value.flags)
        self.assertIn("general_notes_not_per_building", value.flags)

    def test_gn_2(self) -> None:
        for gap in self.resolved:
            if gap.subject.formal_number != "21/33" or gap.resolution is None:
                continue
            shown = json.dumps(resolution_dict(gap.resolution), ensure_ascii=False)
            for forbidden in ("7.700", "15.200", "247C1", "24815"):
                self.assertNotIn(forbidden, shown, gap.gap_id)

    def test_gn_3(self) -> None:
        for gap in self.resolved:
            if gap.subject.formal_number == "16/33":
                self.assertNotIn(gap.field, (FIELD_IMPERMEABILITY, FIELD_COVER))
                shown = json.dumps(resolution_dict(gap.resolution), ensure_ascii=False)
                for forbidden in ("6B8DE", "82B88", "9415B", "93F16", "P6", "P8"):
                    self.assertNotIn(forbidden, shown, gap.gap_id)

    def test_gn_4(self) -> None:
        for gap in self.find(FIELD_TOP_ELEVATION, "29/33"):
            self.assertNotEqual(gap.resolution.status, STATUS_RESOLVED)
            self.assertIsNone(gap.resolution.value)
        mismatch = self.one(FIELD_TOP_ELEVATION, "29/33", kind=GAP_VALUE_KIND_MISMATCH)
        self.assertEqual(mismatch.resolution.status, STATUS_CANDIDATES)
        self.assertLessEqual({("29/33", ("3B62C",)), ("11/33", ("58AB5",))},
                             {(c.formal_number, c.handles) for c in mismatch.resolution.candidates})

    def test_gn_5(self) -> None:
        floors = [gap for gap in self.resolved if gap.kind == GAP_NAME_UNRESOLVED and gap.need.name == "基础顶面"]
        self.assertTrue(floors)
        self.assertTrue(all(gap.resolution.status == STATUS_NOT_STATED for gap in floors))
        for gap in self.resolved:
            value = gap.resolution.value if gap.resolution else None
            for basis in (value.level_basis if value else ()):
                self.assertNotEqual(basis.name, "基础顶面")
            for segment in (value.segments if value else ()):
                for end in (segment.lower, segment.upper):
                    if end.name == "基础顶面":
                        self.assertIsNone(end.value_m)

    def test_gn_6(self) -> None:
        headers = {"94200", "941FC", "941FA"}
        for statement in self.index.statements(topic=GRADE, drawing_id=SHEETS["01/33"]):
            self.assertFalse({value.handle for value in statement.values if value.quantity == GRADE} & headers, statement.statement_id)
        for gap in self.resolved:
            value = gap.resolution.value if gap.resolution else None
            for use in (value.statements if value else ()):
                self.assertNotIn(use.value_handle, headers, gap.gap_id)

    def test_gn_7(self) -> None:
        for field in (FIELD_CUSHION_GRADE, FIELD_CUSHION_THICKNESS):
            gap = self.raft(field)
            self.assertNotIn("9415B", handles_of(gap.resolution.value.statements))
            self.assertNotIn("P8", {use.value for use in gap.resolution.value.statements})

    def test_gn_8(self) -> None:
        clauses = [gap for gap in self.resolved if gap.kind == GAP_SCOPE_UNLOCATED and gap.need.scope_texts]
        self.assertEqual(sorted(gap.subject.formal_number for gap in clauses), ["19/33", "23/33", "27/33"])
        self.assertEqual(sum(gap.subject.count for gap in clauses), 816)
        for gap in clauses:
            self.assertEqual(gap.resolution.status, STATUS_NOT_IN_SET)
            self.assertEqual({item.target for item in gap.resolution.external}, {"建筑图"})
            self.assertIsNone(gap.resolution.value)  # the panels stay pending
            self.assertEqual(gap.resolution.candidates, ())

    # ------------------------------------------------------------------ wrong use: zero

    def test_no_value_from_a_statement_that_does_not_apply(self) -> None:
        resolved = [gap for gap in self.resolved if gap.resolution and gap.resolution.status == STATUS_RESOLVED and gap.resolution.value]
        self.assertTrue(resolved)
        for gap in resolved:
            value = gap.resolution.value
            cases = any(segment.basis == "level_cases_agree" for segment in value.segments)
            for use in by_role(gap, ROLE_SOURCE):
                failing = [check for check in use.checks if check.outcome == CHECK_FAILS]
                self.assertEqual(failing, [], gap.gap_id)
                if not cases:
                    self.assertEqual(use.applicability, APPLIES, gap.gap_id)
                else:
                    undecided = {check.name for check in use.checks if check.outcome == CHECK_UNDECIDABLE}
                    self.assertLessEqual(undecided, {rules.CHECK_LEVEL}, gap.gap_id)
        self.assertEqual([gap.gap_id for gap in resolved if gap.field == FIELD_TOP_ELEVATION], [])  # decision 4

    def test_statuses_by_kind(self) -> None:
        allowed = {
            GAP_VALUE_ABSENT: {STATUS_RESOLVED},
            GAP_VALUE_CROSS_CHECK: {STATUS_RESOLVED},
            GAP_VALUE_CONFLICT: {STATUS_CONFLICT},
            GAP_NAME_UNRESOLVED: {STATUS_RESOLVED, STATUS_NOT_STATED, STATUS_CANDIDATES},
            GAP_SCOPE_UNLOCATED: {STATUS_NOT_IN_SET},
            GAP_VALUE_KIND_MISMATCH: {STATUS_CANDIDATES, STATUS_UNRESOLVED},
            GAP_REFERENCE_EXPLICIT: {STATUS_RESOLVED, STATUS_NOT_IN_SET, STATUS_UNRESOLVED},
        }
        for gap in self.resolved:
            if gap.kind == GAP_VALUE_CROSS_CHECK and gap.resolution.status == STATUS_CONFLICT:
                # BPB01 states P6 on 06/33 while 04/33 sets the project's design grade P8
                found = gap_dict(gap)
                self.assertEqual((found["field"], found["subject"]["label"]), ("durability.impermeability_grade", "BPB01"), found)
                continue
            if gap.kind in allowed:
                self.assertIn(gap.resolution.status, allowed[gap.kind], gap_dict(gap))
        main = [gap for gap in self.resolved if gap.kind == GAP_NAME_UNRESOLVED and gap.need.name == "主屋面"]
        self.assertTrue(main and all(gap.resolution.value.number == 22.5 for gap in main))
        roof_range = self.one(FIELD_TOP_ELEVATION, "27/33", kind=GAP_VALUE_KIND_MISMATCH)
        self.assertEqual(roof_range.resolution.reason, "range_value_kept")


@unittest.skipUnless(HAS_REAL, "outputs/official-structure is not present")
class FixtureIndexGold(GoldSamples, unittest.TestCase):
    beam_schedule_sheets = ("29/33",)

    @classmethod
    def make_index(cls, project: SimpleNamespace) -> Any:
        return fixture_index(project)


@unittest.skipUnless(HAS_REAL and x2_index is not None, "outputs/official-structure or readers/evidence_index.py is missing")
class X2IndexGold(GoldSamples, unittest.TestCase):
    beam_schedule_sheets = BEAM_SCHEDULE_SHEETS

    @classmethod
    def make_index(cls, project: SimpleNamespace) -> Any:
        return real_x2_index()


if __name__ == "__main__":
    unittest.main()
