"""``review.requirements_against_plan``: one category of drawing requirements, aligned with the plan's own clauses.

A topic is a category of what drawings require, never a sentence of some plan: concrete cover, rebar
connection and joint position, lap and anchorage lengths, opening reinforcement, the seismic grade and the
values that follow it, bar supports, rebar grades, concrete grade and impermeability, and the waterproofing grade
of each part with its exceptions (rooms such as 变电所 a level above the rest). The drawing side is the
candidate pool, general notes included, read clause by clause; the plan side is its paragraphs, figure text
boxes and, while transcripts are shown, the stored transcripts of its pictures, read the same way. A statement
is a value with the scope it applies to: member kinds, environment class, wet or dry face, zone, bar role,
joint type, bar diameter, opening size or thickness, seismic grade and level band. Each drawing requirement
is aligned with the plan's statements of the same facet and ends as stated_same, stated_different (scope
aligned and both values written), plan_scope_unbound (the plan names no member or part), plan_covers_subset
(the plan answers part of the requirement only: some of its members, or one cell of a table by environment
class), not_mentioned or needs_review (a scope or value that cannot be aligned is never called different).
A plan agreeing in one place does not hide another place that differs or adds a condition of its own, and a
sentence about some of the members (梁主筋) rules them over a general one agreeing. One value the plan writes
without the condition or exception the drawing's value holds under (a part, a face, an environment class, a
diameter or size band) and unlike it is plan_scope_unbound, the note naming what the plan left out; a plan rule
over a band of the drawing's own (d≥16 against d>22) with another value on their common part is
stated_different. A
drawing condition the extracted facts rule out (厚度>1.5m against the slabs' thickness, another seismic grade)
ends as not_applicable; a requirement written only on a template sheet of notes (危大工程专项设计说明) ends as
check_applicability with the verdict it would have if it applies. A sheet's title names the part its notes
are about (人防区底板…), and a rebar grade is judged by the sentence binding it to members, a symbol legend
alone settling nothing. Read only: no model, nothing written.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.envelope import (
    empty_counts,
    empty_refs,
    envelope_output_schema,
    host_rendered_bytes,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.column_slab_tools import SLAB_INSTANCE_KIND, SLAB_PANEL_KIND
from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_FIELD,
    DRAWING_IDS_MAX,
    DrawingScope,
    DrawingScopeError,
    catalog_with,
    drawing_ids_property,
    elsewhere_hints,
    elsewhere_warning,
    resolve_drawing_scope,
    scope_error as drawing_scope_error,
)
from cdm_ir.capabilities.member_plan_tools import (
    _FOUNDATION_SLABS,
    _GRADE,
    _IMPERMEABILITY,
    _band_equal,
    _bands,
    _candidate_place,
    _candidate_text,
    _candidates,
    _column_headers,
    _record_value,
    _relation,
    _text,
)
from cdm_ir.capabilities.models import SCOPE_FIELDS, CapabilitySpec
from cdm_ir.capabilities.paging import INLINE_BUDGET, page_policy
from cdm_ir.capabilities.plan_tools import (
    FIGURE_TEXT_LABEL,
    IncompletePlanIndexError,
    _body_rows,
    _context_scope,
    _image_switch,
    _latest_facts,
    _resolve_index,
)
from cdm_ir.capabilities.review_findings_tools import image_places, schema_error, section_labels
from cdm_ir.capabilities.wall_hints import WALL_KINDS, project_ref_of, wall_evidence
from cdm_ir.plan.image_transcripts import TRANSCRIPT_LABEL, TRANSCRIPTS_WARNING
from cdm_ir.plan.images import ELIGIBLE, unique_images
from cdm_ir.plan.inbox import parse_inbox_document_cached
from cdm_ir.review.evidence_boxes import drawing_catalog, formal_number_label

REQUIREMENTS_AGAINST_PLAN_ID = "review.requirements_against_plan"
ITEMS_MAX = 12
SAYINGS_MAX = 3  # plan statements one item lists
OTHERS_MAX = 2  # plan statements on the other member class one item lists
QUOTE_MAX = 120
NOTE_MAX = 120  # review.findings.record's evidence note
EVIDENCE_MAX = 3
HANDLES_MAX = 6
PLAN_ONLY_MAX = 8
RESPONSE_BUDGET = INLINE_BUDGET - 2_000  # room for the runtime's own warnings
TOLERANCE = 1e-6

STATED_SAME = "stated_same"
STATED_DIFFERENT = "stated_different"
PLAN_SCOPE_UNBOUND = "plan_scope_unbound"
PLAN_COVERS_SUBSET = "plan_covers_subset"
NOT_MENTIONED = "not_mentioned"
NEEDS_REVIEW = "needs_review"
CHECK_APPLICABILITY = "check_applicability"
NOT_APPLICABLE = "not_applicable"
VERDICTS = (
    STATED_DIFFERENT, PLAN_COVERS_SUBSET, PLAN_SCOPE_UNBOUND, NOT_MENTIONED, NEEDS_REVIEW, CHECK_APPLICABILITY,
    STATED_SAME, NOT_APPLICABLE,
)
RECORD_AS = {
    STATED_DIFFERENT: "drawing_conflict",
    PLAN_COVERS_SUBSET: "missing_in_plan",
    PLAN_SCOPE_UNBOUND: "scope_mismatch",
    NOT_MENTIONED: "missing_in_plan",
}

TOPICS: dict[str, str] = {
    "concrete_cover": "混凝土保护层",
    "rebar_connection": "钢筋连接方式与接头位置",
    "lap_anchorage": "搭接与锚固长度",
    "opening_reinforcement": "洞口补强",
    "seismic_values": "抗震等级及随之变化的取值",
    "bar_supports": "钢筋支撑与定位筋",
    "rebar_grade": "钢筋牌号",
    "concrete_grade": "混凝土强度与抗渗",
    "waterproof_grade": "防水等级",
}

_JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
REQUIREMENTS_AGAINST_PLAN_INPUT: dict[str, Any] = {
    "$schema": _JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id", "topic", DRAWING_IDS_FIELD],
    "properties": {
        "inbox_entry_id": {
            "type": "string", "minLength": 1, "maxLength": 200, "description": "被核对方案的 inbox_entry_id",
        },
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"取图纸要求的图，必填，1～{DRAWING_IDS_MAX} 张：写 ui.catalog.sheets 的 drawing_id，标题栏图号（如 01/33）也认。"
            "按主题从目录挑：强度、抗渗、防水、保护层、钢筋牌号、连接与锚固等通用要求先看结构设计总说明类图"
            "（含地下室、专项设计说明），构件或部位的要求再加对应的平面、配筋或详图；只核对这几张图上的要求，"
            "其余图的要求不返回，看更多图就分批调用"
        ),
        "topic": {
            "type": "string",
            "enum": list(TOPICS),
            "description": "图纸要求类别：" + "；".join(f"{key} {label}" for key, label in TOPICS.items()),
        },
        "offset": {
            "type": "integer", "minimum": 0, "maximum": 2000,
            "description": "从第几项起（上次返回的 next_offset），默认 0",
        },
        "limit": {
            "type": "integer", "minimum": 1, "maximum": ITEMS_MAX,
            "description": f"本页最多几项，默认 {ITEMS_MAX}",
        },
    },
}
REQUIREMENTS_PLAN_DATA_PROPERTIES: dict[str, Any] = {
    "inbox_entry_id": {"type": "string"},
    "topic": {"type": "string"},
    "topic_label": {"type": "string"},
    "items": {"type": "array"},
    "verdict_counts": {"type": "object"},
    "plan_scope": {"type": "object"},
    "plan_only": {"type": "array"},
    "next_offset": {"type": ["integer", "null"]},
    "drawings": {"type": "array"},
    "drawing_groups": {"type": "array"},
}
_VALIDATOR = Draft202012Validator(REQUIREMENTS_AGAINST_PLAN_INPUT)
NEXT_HINTS = [
    {
        "tool": "review.findings.record",
        "why": "按每项 record_as 记：not_mentioned 与 plan_covers_subset 记 missing_in_plan，plan_scope_unbound 记 "
               "scope_mismatch，stated_different 读原文确认后记 drawing_conflict；check_applicability 先确认本工程有此"
               "构件或工况再按 if_applicable 记，not_applicable 不记；evidence 照抄该项 evidence",
    },
    {"tool": "plan.read", "why": "按 section_path 读方案原文核对 stated_different 与 needs_review"},
]


# --------------------------------------------------------------------------- text


def _alternation(words: Iterable[str]) -> re.Pattern[str]:
    return re.compile("|".join(re.escape(word) for word in sorted(set(words), key=len, reverse=True)))


_CAD_CODES = (
    (re.compile(r"%%13\d"), "Φ"),  # bar symbols of the rebar grades
    (re.compile(r"%%14\d"), ""),  # sub- and superscript switches
    (re.compile(r"%%[pP]"), "±"),
    (re.compile(r"%%[cC]"), "Φ"),
    (re.compile(r"%%[dD]"), "°"),
    (re.compile(r"%%%"), "%"),
    (re.compile(r"\\A1;"), ""),
    (re.compile(r"\{\\W[\d.]+;([^}]*)\}"), r"\1"),
)
_FULL_WIDTH = str.maketrans({"（": "(", "）": ")", "：": ":", "～": "~", "＞": ">", "＜": "<", "＝": "=", "　": " "})


def _normalized(text: str) -> str:
    for pattern, replacement in _CAD_CODES:
        text = pattern.sub(replacement, text)
    text = re.sub(r"(?<![A-Za-z])h_([bc])(?![A-Za-z])", r"h\1", text)  # h_b, h_c as transcribed
    return re.sub(r"[ \t]+", " ", text.translate(_FULL_WIDTH)).strip()


# A full stop ends a sentence; an ASCII point does too unless it sits inside a number (0.7llE, 5.3.2).
_SENTENCE_END = re.compile(r"(?<=[。;；!！?？\n])|(?<=\D\.)|(?<=\.)(?!\d)")
_CLAUSE_CUT = re.compile(r"(?<=[,，])")
_PATH_CUT = re.compile(r"\s+\|\s+")


def _pieces(text: str, pattern: re.Pattern[str]) -> list[str]:
    return [piece for piece in pattern.split(text) if piece.strip()]


# A sentence opening with 且/并且/但/同时 goes on with the one before it: …搭接长度为1.2laE.且不得小于300mm.
_CONTINUED = re.compile(r"\s*(?:且|并且|而且|但|同时|并(?=应|须|不|且|在))")


def _sentences(text: str) -> list[str]:
    sentences: list[str] = []
    for piece in _pieces(text, _SENTENCE_END):
        if sentences and _CONTINUED.match(piece):
            sentences[-1] += piece
        else:
            sentences.append(piece)
    return sentences


def _clauses(sentence: str) -> list[str]:
    """Clauses cut at commas outside brackets: 受拉构件(如拉杆,吊柱,吊板等)不得… stays one clause."""

    pieces: list[str] = []
    depth = start = 0
    for at, char in enumerate(sentence):
        if char in "(《":
            depth += 1
        elif char in ")》" and depth:
            depth -= 1
        elif char in ",，" and not depth:
            pieces.append(sentence[start:at + 1])
            start = at + 1
    if depth:  # an unclosed bracket: cut everywhere
        return _pieces(sentence, _CLAUSE_CUT)
    pieces.append(sentence[start:])
    return [piece for piece in pieces if piece.strip()]


def _num(value: float) -> str:
    return f"{value:g}"


# --------------------------------------------------------------------------- scope words

# Longest first wins where words overlap (构造柱 before 柱, 地下室底板 before 底板). An empty tuple marks a word
# that looks like a member but is not one (formwork, steel plates, level names).
_KIND_WORDS: dict[str, tuple[str, ...]] = {
    "模板": (), "钢板": (), "钢板网": (), "跳板": (), "木板": (), "盖板": (), "垫板": (), "挡板": (), "翼缘板": (),
    "保温板": (), "挤塑板": (), "聚苯板": (), "胶合板": (), "竹胶板": (), "铁板": (),
    "基础顶面": (), "基础顶": (), "基础底面": (), "基础底": (), "基础面": (),
    "填充墙": ("masonry",), "砌体墙": ("masonry",), "砌体": ("masonry",), "砖墙": ("masonry",), "隔墙": ("masonry",),
    "保护墙": ("masonry",), "女儿墙": ("masonry",),
    "外墙板": ("precast",), "夹芯": ("precast",), "预制": ("precast",),
    "构造柱": ("tie_column",), "GZ": ("tie_column",), "芯柱": ("tie_column",), "包框柱": ("tie_column",),
    "圈梁": ("ring_beam",), "过梁": ("ring_beam",), "系梁": ("ring_beam",), "腰梁": ("ring_beam",),
    "窗台梁": ("ring_beam",), "窗台板": ("ring_beam",),
    "地下室外墙": ("basement_wall",), "基础外墙": ("basement_wall",), "侧壁": ("basement_wall",),
    "水池池壁": ("pool_wall",), "水池壁": ("pool_wall",), "池壁": ("pool_wall",), "侧板": ("pool_wall",),
    "外墙": ("outer_wall",),
    "剪力墙": ("wall",), "墙体": ("wall",), "墙身": ("wall",), "墙": ("wall",), "墙柱": ("wall", "column"),
    "暗柱": ("hidden_column",), "边缘构件": ("hidden_column",), "暗梁": ("hidden_beam",),
    "框架柱": ("column",), "框柱": ("column",), "KZ": ("column",), "柱": ("column",),
    "基础梁": ("foundation_beam",), "基础连梁": ("foundation_beam",), "地梁": ("foundation_beam",),
    "承台梁": ("foundation_beam",),
    "连梁": ("coupling_beam",), "梯梁": ("stair_beam",), "平台梁": ("stair_beam",),
    "框架梁": ("beam",), "框梁": ("beam",), "KL": ("beam",), "次梁": ("beam",), "悬挑梁": ("beam",), "梁": ("beam",),
    "楼梯板": ("stair_slab",), "梯板": ("stair_slab",), "梯段板": ("stair_slab",), "踏步板": ("stair_slab",),
    "平台板": ("stair_slab",), "梯段": ("stair",), "楼梯": ("stair",),
    "筏板基础": ("raft",), "筏形基础": ("raft",), "基础筏板": ("raft",), "基础底板": ("raft",),
    "地下室底板": ("raft",), "水池底板": ("raft",), "筏板": ("raft",), "底板": ("raft",),
    "承台": ("foundation",), "独立基础": ("foundation",), "条形基础": ("foundation",), "基础": ("foundation",),
    "顶板": ("top_slab",), "楼面板": ("floor_slab",), "屋面板": ("roof_slab",), "现浇板": ("slab",), "楼板": ("slab",),
    "板": ("slab",),
    "条形构件": ("beam", "column"), "面形构件": ("slab", "wall", "shell"), "壳": ("shell",),
    "竖向构件": ("column", "wall"), "框架": ("beam", "column"),
    "拉杆": ("tension_member",), "吊柱": ("tension_member",), "吊板": ("tension_member",),
    "受拉构件": ("tension_member",),
    "垫层": ("cushion",),
}
_KIND_PARENTS: dict[str, tuple[str, ...]] = {
    "basement_wall": ("outer_wall", "wall"), "outer_wall": ("wall",), "pool_wall": ("wall",),
    "hidden_column": ("wall",), "hidden_beam": ("wall",),
    "foundation_beam": ("beam", "foundation"), "coupling_beam": ("beam",), "stair_beam": ("beam", "stair"),
    "stair_slab": ("slab", "stair"), "raft": ("foundation",),
    "top_slab": ("slab",), "floor_slab": ("slab",), "roof_slab": ("slab",),  # 顶板 is one slab, not any slab
}
# Foundations bend the other way round (soil pressure from below): a rule for the members above them holds
# nothing for a foundation member, nor the reverse.
_FOUNDATION_KINDS = frozenset({"foundation", "raft", "foundation_beam", "cushion"})
_CLASS_NAMES = {"foundation": "基础构件", "above": "上部结构构件"}
# The shape a foundation member shares with members above (a raft is a slab, a foundation beam a beam).
_COUNTERPARTS = {"raft": ("slab",), "foundation_beam": ("beam",)}
_KIND_PATTERN = _alternation(_KIND_WORDS)
# 在基础中的锚固, 伸入墙内, 留在楼板面以上: a place the bars go, not the member a statement is about.
_PLACE_BEFORE = re.compile(r"(?:在|伸入|锚入|进入|伸进|穿过|遇|自|从)[^,，;；。]{0,3}$")
_PLACE_AFTER = re.compile(r"^(?:内|中|里|面|上|下|顶|底|处)")

_ZONE_WORDS: dict[str, str] = {
    "地下室": "地下室", "地下结构": "地下", "地下部分": "地下", "地下构件": "地下", "±0.000以下": "地下",
    "地上": "地上", "上部结构": "地上", "水池": "水池", "屋面": "屋面", "人防": "人防", "后浇带": "后浇带",
    "电梯基坑": "电梯基坑", "集水坑": "集水坑", "电梯井": "电梯井", "地下防水": "地下",
    "变电所": "变电所", "变电站": "变电所", "配电间": "配电间", "配电室": "配电间", "卫生间": "卫生间", "厕浴间": "卫生间",
    "通信机房": "机房", "计算机房": "机房", "设备机房": "机房", "控制室": "控制室", "档案室": "档案室", "档案库": "档案室",
}
_ZONE_PARENTS: dict[str, tuple[str, ...]] = {"地下室": ("地下",), "电梯基坑": ("地下",), "集水坑": ("地下",)}
_ZONE_PATTERN = _alternation(_ZONE_WORDS)
# Rooms named in a region (地下室中的变电所) are where the statement holds, not the whole region.
_ROOMS = frozenset({"变电所", "配电间", "卫生间", "机房", "控制室", "档案室"})
# Parts with requirements of their own: the plan's 地下 (a table's row group) does not name them.
_PART_ZONES = frozenset({"水池", "人防", "后浇带", "电梯基坑", "集水坑", "电梯井", *_ROOMS})
_REGIONS = frozenset({"地下", "地下室"})

_ROLE_WORDS: dict[str, str] = {
    "纵向受拉钢筋": "tension", "受拉钢筋": "tension", "钢筋受拉": "tension",
    "纵向受压钢筋": "compression", "受压钢筋": "compression", "钢筋受压": "compression",
    "纵向受力钢筋": "longitudinal", "纵向受力筋": "longitudinal", "纵向钢筋": "longitudinal", "纵筋": "longitudinal",
    "主筋": "longitudinal", "受力筋": "longitudinal", "受力钢筋": "longitudinal", "竖向受力筋": "longitudinal",
    "上部钢筋": "top_bar", "上部纵筋": "top_bar", "上部水平钢筋": "top_bar", "上部纵向钢筋": "top_bar", "上铁": "top_bar",
    "上层钢筋": "top_bar", "上层筋": "top_bar", "负筋": "top_bar", "负弯矩钢筋": "top_bar", "负弯距钢筋": "top_bar",
    "下部钢筋": "bottom_bar", "下部纵筋": "bottom_bar", "下铁": "bottom_bar", "下层钢筋": "bottom_bar",
    "下层筋": "bottom_bar", "底层钢筋": "bottom_bar",
    "箍筋": "stirrup", "拉筋": "tie", "腰筋": "side_bar", "分布筋": "distribution", "分布钢筋": "distribution",
    "水平筋": "horizontal", "水平钢筋": "horizontal", "水平分布钢筋": "horizontal", "横筋": "horizontal",
    "竖向筋": "vertical", "竖向钢筋": "vertical", "竖筋": "vertical", "立筋": "vertical",
    "钢筋网片": "mesh", "钢筋网": "mesh", "吊环": "lifting_loop", "吊钩": "lifting_loop",
}
_ROLE_PARENTS: dict[str, tuple[str, ...]] = {
    "tension": ("longitudinal",), "compression": ("longitudinal",), "top_bar": ("longitudinal",),
    "bottom_bar": ("longitudinal",),
}
_ROLE_PATTERN = _alternation(_ROLE_WORDS)
_BAR_DETAIL = re.compile(r"\s*的?\s*(?:弯钩|弯折|弯弧|平直)")  # 箍筋弯钩的平直长度: a detail, not the bars meant
_SPOT_WORDS: dict[str, str] = {"两侧": "sides", "左右": "sides", "上下": "top_bottom", "斜向钢筋": "diagonal"}
_SPOT_PATTERN = _alternation(_SPOT_WORDS)
_ROLE_NAMES = {
    "tension": "受拉钢筋", "compression": "受压钢筋", "longitudinal": "纵向钢筋", "top_bar": "上部钢筋",
    "bottom_bar": "下部钢筋", "stirrup": "箍筋", "tie": "拉筋", "side_bar": "腰筋", "distribution": "分布筋",
    "horizontal": "水平筋", "vertical": "竖向筋", "mesh": "钢筋网片", "lifting_loop": "吊环",
    "sides": "洞口两侧", "top_bottom": "洞口上下", "diagonal": "斜向钢筋",
}

_FACE_WORDS: dict[str, str] = {
    "非迎水面": "dry", "非迎土面": "dry", "背水面": "dry", "迎水面": "wet", "迎土面": "wet",
    "与土壤接触": "wet", "与水土接触": "wet", "与土接触": "wet",
}
_FACE_PATTERN = _alternation(_FACE_WORDS)
_FACE_NAMES = {"wet": "迎水（土）面", "dry": "非迎水面"}

_ROMAN = {
    "一": "I", "Ⅰ": "I", "I": "I", "二": "II", "Ⅱ": "II", "II": "II", "三": "III", "Ⅲ": "III", "III": "III",
    "四": "IV", "Ⅳ": "IV", "IV": "IV", "五": "V", "Ⅴ": "V", "V": "V",
}
_ENV_TOKEN = r"(一|二|三|四|五|Ⅰ|Ⅱ|Ⅲ|Ⅳ|Ⅴ|IV|III|II|I|V)\s*([abAB])?"
_ENV_KEYED = re.compile(r"环境(?:作用)?(?:类别|等级)\s*(?:为|是|:)?\s*" + _ENV_TOKEN + r"(?![A-Za-z])")
_ENV_CLASS = re.compile(r"(?<![A-Za-z同第场设])" + _ENV_TOKEN + r"\s*类\s*环境")
_ENV_LETTERED = re.compile(r"(?<![A-Za-z同第场设])(一|二|三|Ⅰ|Ⅱ|Ⅲ|III|II|I)\s*([abAB])\s*类")

_CMP_WORDS = (
    ("大于等于", "ge"), ("小于等于", "le"), ("不小于", "ge"), ("不大于", "le"), ("不超过", "le"), ("大于", "gt"),
    ("小于", "lt"), ("超过", "gt"), (">=", "ge"), ("<=", "le"), ("≥", "ge"), ("≤", "le"), (">", "gt"), ("<", "lt"),
)
_CMP = "|".join(re.escape(word) for word, _kind in _CMP_WORDS)
_CMP_KIND = dict(_CMP_WORDS)
_DIA_CONDITION = re.compile(
    r"(?:直径\s*(?:d\s*)?|(?<![A-Za-z])d\s*)(" + _CMP + r")?\s*(\d{1,2})\s*(?:mm|毫米)?\s*(及以上|及以下|以上|以下)?"
    r"(?=\s*(?:时|的|者|,|，|;|；|。|\.|$))"
)
_DIA_SPAN = re.compile(r"直径\s*(?:为)?\s*(\d{1,2})\s*[~\-—]\s*(\d{1,2})")
_SIZE_WORDS = re.compile(r"洞|孔|厚度|板厚|尺寸|边长|宽度|高度")
_SIZE_CONDITION = re.compile(
    r"(" + _CMP + r")\s*(?:Φ\s*)?(\d+(?:\.\d+)?)\s*(?:[x×X*]\s*\d+(?:\.\d+)?)?\s*(mm|毫米|m|米)?"
    r"|(?:Φ\s*)?(\d+(?:\.\d+)?)\s*(?:[x×X*]\s*\d+(?:\.\d+)?)?\s*(mm|毫米|m|米)?\s*(以上|以下)"
)
# 抗震等级为一,二,三级的…, 抗震等级为二~四级: (a detail's case label), 抗震等级为一级时
_SEISMIC_CONDITION = re.compile(
    r"抗震等级\s*(?:为)?\s*([特一二三四](?:\s*[~\-—至、,，及和]\s*[一二三四])*)\s*级\s*(?:的|:|时)"
)
_GRADE_ORDER = "一二三四"
_GRADE_DIGITS = {"特": "特一", "一": "一", "二": "二", "三": "三", "四": "四"}


@dataclass(frozen=True)
class _Range:
    low: float | None = None
    low_open: bool = False
    high: float | None = None
    high_open: bool = False

    def shown(self, unit: str = "") -> str:
        if self.low is not None and self.high is not None:
            return f"{_num(self.low)}~{_num(self.high)}{unit}"
        if self.low is not None:
            return f"{'>' if self.low_open else '≥'}{_num(self.low)}{unit}"
        if self.high is not None:
            return f"{'<' if self.high_open else '≤'}{_num(self.high)}{unit}"
        return ""

    def within(self, other: _Range) -> bool:
        return _low_inside(self, other) and _high_inside(self, other)

    def meets(self, other: _Range) -> bool:
        return not (_ends_before(self, other) or _ends_before(other, self))


def _low_inside(inner: _Range, outer: _Range) -> bool:
    if outer.low is None:
        return True
    if inner.low is None:
        return False
    if abs(inner.low - outer.low) <= TOLERANCE:
        return inner.low_open or not outer.low_open
    return inner.low > outer.low


def _high_inside(inner: _Range, outer: _Range) -> bool:
    if outer.high is None:
        return True
    if inner.high is None:
        return False
    if abs(inner.high - outer.high) <= TOLERANCE:
        return inner.high_open or not outer.high_open
    return inner.high < outer.high


def _ends_before(first: _Range, second: _Range) -> bool:
    if first.high is None or second.low is None:
        return False
    if abs(first.high - second.low) <= TOLERANCE:
        return first.high_open or second.low_open
    return first.high < second.low


def _bound(kind: str, number: float) -> _Range:
    return {
        "gt": _Range(low=number, low_open=True), "ge": _Range(low=number),
        "lt": _Range(high=number, high_open=True), "le": _Range(high=number),
    }[kind]


def _joined(ranges: Sequence[_Range]) -> _Range | None:
    if not ranges:
        return None
    low = next(((item.low, item.low_open) for item in ranges if item.low is not None), (None, False))
    high = next(((item.high, item.high_open) for item in ranges if item.high is not None), (None, False))
    return _Range(low[0], low[1], high[0], high[1])


@dataclass(frozen=True)
class _Scope:
    kinds: frozenset[str] = frozenset()
    words: tuple[str, ...] = ()
    env: frozenset[str] = frozenset()
    faces: frozenset[str] = frozenset()
    zones: frozenset[str] = frozenset()
    roles: frozenset[str] = frozenset()
    joint: frozenset[str] = frozenset()
    dia: _Range | None = None
    size: _Range | None = None
    seismic: frozenset[str] = frozenset()
    band: Any = None
    band_text: str = ""
    into: frozenset[str] = frozenset()  # what the bars anchor into (伸入墙内, 伸入中间节点)
    excluded: frozenset[str] = frozenset()  # parts the drawing gives another value (其它部分 besides 变电所)

    def conditioned(self) -> bool:
        return self.dia is not None or self.size is not None

    def filled_from(self, other: _Scope | None, *, kinds: bool = True, conditions: bool = True) -> _Scope:
        """This scope with the dimensions it leaves open taken from ``other``."""

        if other is None:
            return self
        take_kinds = kinds and not self.kinds
        return replace(
            self,
            kinds=other.kinds if take_kinds else self.kinds,
            words=other.words if take_kinds else self.words,
            env=self.env or other.env,
            faces=self.faces or other.faces,
            zones=self.zones or other.zones,
            roles=self.roles or other.roles,
            joint=self.joint or other.joint,
            dia=self.dia if self.dia is not None or not conditions else other.dia,
            size=self.size if self.size is not None or not conditions else other.size,
            seismic=self.seismic or other.seismic,
            band=self.band if self.band is not None else other.band,
            band_text=self.band_text or other.band_text,
            into=self.into or other.into,
        )

    def shown(self, size_label: str = "尺寸") -> str:
        parts: list[str] = []
        if self.words:
            parts.append("、".join(self.words))
        if self.zones:
            parts.append("、".join(sorted(self.zones))
                         + (f"（{'、'.join(sorted(self.excluded))}除外）" if self.excluded else ""))
        if self.band_text:
            parts.append(self.band_text)
        if self.env:
            parts.append("环境类别" + "/".join(sorted(self.env)))
        if self.faces:
            parts.append("、".join(_FACE_NAMES[face] for face in sorted(self.faces)))
        if self.roles:
            parts.append("、".join(_ROLE_NAMES.get(role, role) for role in sorted(self.roles)))
        if self.joint:
            parts.append("、".join(_METHOD_NAMES.get(token, token) for token in sorted(self.joint)) + "接头")
        if self.into:
            parts.append("锚入" + "、".join(_INTO_NAMES[token] for token in sorted(self.into)))
        if self.dia is not None:
            parts.append("直径" + self.dia.shown("mm"))
        if self.size is not None:
            parts.append(size_label + self.size.shown("mm"))
        if self.seismic:
            parts.append("抗震等级" + "、".join(sorted(self.seismic)) + "级")
        return "；".join(parts) or "未限定构件或部位"


_MODIFIER_GAP = re.compile(r"[^,，;；。]{0,8}?的\s*(?:素混凝土|钢筋混凝土|混凝土|砼)?\s*")


def _kinds(text: str) -> tuple[frozenset[str], tuple[str, ...]]:
    matches = [
        match for match in _KIND_PATTERN.finditer(text)
        if _KIND_WORDS[match.group(0)]
        and not (_PLACE_BEFORE.search(text[max(0, match.start() - 6):match.start()])
                 and _PLACE_AFTER.match(text[match.end():]))
    ]
    kinds: set[str] = set()
    words: list[str] = []
    for index, match in enumerate(matches):
        later = matches[index + 1] if index + 1 < len(matches) else None
        if later is not None and _MODIFIER_GAP.fullmatch(text[match.end():later.start()]):
            continue  # 地下室底板的混凝土垫层, 楼梯间和人流通道的填充墙: the member after 的 is the one meant
        kinds.update(_KIND_WORDS[match.group(0)])
        if match.group(0) not in words:
            words.append(match.group(0))
    return frozenset(kinds), tuple(words)


def _env(text: str) -> frozenset[str]:
    found: set[str] = set()
    patterns = [_ENV_KEYED, _ENV_LETTERED]
    if "环境" in text:
        patterns.append(_ENV_CLASS)
    for pattern in patterns:
        for match in pattern.finditer(text):
            found.add(_ROMAN[match.group(1)] + (match.group(2) or "").lower())
    return frozenset(found)


def _dia(text: str) -> _Range | None:
    span = _DIA_SPAN.search(text)
    if span:
        return _Range(low=float(span.group(1)), high=float(span.group(2)))
    ranges: list[_Range] = []
    for match in _DIA_CONDITION.finditer(text):
        word, number, tail = match.group(1), float(match.group(2)), match.group(3) or ""
        if word:
            ranges.append(_bound(_CMP_KIND[word], number))
        elif tail:
            ranges.append(_bound("ge" if "上" in tail else "le", number))
    return _joined(ranges)


def _size(text: str) -> _Range | None:
    if not _SIZE_WORDS.search(text):
        return None
    ranges: list[_Range] = []
    for match in _SIZE_CONDITION.finditer(text):
        if match.group(1):
            kind, number, unit = _CMP_KIND[match.group(1)], float(match.group(2)), match.group(3) or ""
        else:
            kind, number, unit = ("ge" if match.group(6) == "以上" else "le"), float(match.group(4)), match.group(5) or ""
        if unit in ("m", "米"):
            number *= 1000.0
        if number < 50:  # a bar diameter or a count, not an opening or a thickness
            continue
        ranges.append(_bound(kind, number))
    return _joined(ranges)


_INTO_WORDS = {"墙": "wall", "柱": "column", "梁": "beam", "节点": "joint", "支座": "support", "基础": "foundation",
               "底板": "raft", "顶板": "top_slab", "板": "slab"}
_INTO_NAMES = {"wall": "墙内", "column": "柱内", "beam": "梁内", "joint": "节点", "support": "支座", "foundation": "基础",
               "raft": "底板", "top_slab": "顶板", "slab": "板内"}
_INTO_PARENTS = {"joint": ("support",), "wall": ("support",), "column": ("support",), "beam": ("support",)}
_INTO = re.compile(
    r"(?:伸入|锚入|进入|伸进|锚固于)\s*(?:两侧|中间|端部|端)?\s*(" + "|".join(sorted(_INTO_WORDS, key=len, reverse=True)) + ")"
    r"|在\s*(" + "|".join(sorted(_INTO_WORDS, key=len, reverse=True)) + r")\s*(?:内|中|里)"
)


def _into(text: str) -> frozenset[str]:
    return frozenset(_INTO_WORDS[match.group(1) or match.group(2)] for match in _INTO.finditer(text))


def _seismic_condition(text: str) -> frozenset[str]:
    match = _SEISMIC_CONDITION.search(text)
    if not match:
        return frozenset()
    grades = {_GRADE_DIGITS[char] for char in match.group(1) if char in _GRADE_DIGITS}
    for low, high in re.findall(r"([一二三四])\s*[~\-—至]\s*([一二三四])", match.group(1)):
        grades |= set(_GRADE_ORDER[_GRADE_ORDER.index(low):_GRADE_ORDER.index(high) + 1])
    return frozenset(grades)


_TITLE = re.compile(r"<<[^>]*>>|《[^》]*》")


def _untitled(text: str) -> str:
    """The text with cited titles blanked (<<钢筋机械连接通用技术规程>> names no method and no member)."""

    return _TITLE.sub(lambda match: " " * len(match.group(0)), text)


def _depth_member(text: str) -> tuple[frozenset[str], tuple[str, ...]]:
    """A length in beam or column depths (≥1.5hb) names its member."""

    if re.search(r"(?<![A-Za-z])hb(?![A-Za-z])", text):
        return frozenset({"beam"}), ("梁",)
    if re.search(r"(?<![A-Za-z])hc(?![A-Za-z])", text):
        return frozenset({"column"}), ("柱",)
    return frozenset(), ()


def _scope(text: str, *, spots: bool = False, levels: bool = False) -> _Scope:
    text = _untitled(text)
    kinds, words = _kinds(text)
    roles = {_ROLE_WORDS[match.group(0)] for match in _ROLE_PATTERN.finditer(text)
             if not _BAR_DETAIL.match(text, match.end())}
    if not kinds:
        kinds, words = _depth_member(text)
    if spots:
        roles |= {_SPOT_WORDS[match.group(0)] for match in _SPOT_PATTERN.finditer(text)}
    faces = {_FACE_WORDS[match.group(0)] for match in _FACE_PATTERN.finditer(text)}
    if "dry" in faces:
        faces = {"dry"}
    band, band_text = None, ""
    if levels:
        found = _bands(text)
        if found:
            band, band_text = found[0][0], found[0][1]
    zones = frozenset(_ZONE_WORDS[match.group(0)] for match in _ZONE_PATTERN.finditer(text))
    if zones & _ROOMS:
        zones -= _REGIONS
    return _Scope(
        kinds=kinds, words=words, env=_env(text), faces=frozenset(faces), zones=zones,
        roles=frozenset(roles),
        joint=frozenset(_METHOD_WORDS[match.group(0)] for match in _METHOD_PATTERN.finditer(text)),
        dia=_dia(text), size=_size(text) if spots else None, seismic=_seismic_condition(text),
        band=band, band_text=band_text, into=_into(text),
    )


# --------------------------------------------------------------------------- values


@dataclass(frozen=True)
class _Value:
    kind: str
    key: Any
    shown: str
    op: str = "eq"  # eq | min | max | add


_Found = tuple[str, _Value, tuple[int, int]]  # facet, value, span in the clause

_BOUND_WORDS = tuple(sorted(
    [(word, "min") for word in ("不应小于", "不得小于", "不宜小于", "不能小于", "不小于", "不少于", "大于等于", "至少",
                                "大于", "超过", ">=", "≥", ">")]
    + [(word, "max") for word in ("不应大于", "不得大于", "不宜大于", "不能大于", "不大于", "不应超过", "不得超过",
                                  "不宜超过", "不能超过", "不超过", "小于等于", "小于", "<=", "≤", "<")],
    key=lambda item: len(item[0]), reverse=True,
))


def _op_at(text: str, start: int, end: int) -> str:
    before = re.sub(r"[\s为是:=]+$", "", text[max(0, start - 8):start])
    for word, op in _BOUND_WORDS:
        if before.endswith(word):
            return op
    after = text[end:end + 4]
    if after.startswith(("以上", "及以上")):
        return "min"
    if after.startswith(("以内", "以下", "及以下")):
        return "max"
    return "eq"


_OP_MARK = {"eq": "", "min": "≥", "max": "≤", "add": "+"}
_MM = re.compile(r"(?<![\d.A-Za-z])(\d+(?:\.\d+)?)\s*(mm|毫米|cm|厘米|m|米)(?![A-Za-z²2\d])")
_MM_KEYED = re.compile(r"\((?:mm|毫米)\)\s*:?\s*(\d+(?:\.\d+)?)(?![\d.])")
_BARE_NUMBER = re.compile(r"^\s*(\d{2,3})\s*(?:mm)?\s*$")
_UNIT_MM = {"mm": 1.0, "毫米": 1.0, "cm": 10.0, "厘米": 10.0, "m": 1000.0, "米": 1000.0}


def _mm_values(text: str, *, keyed: bool = True) -> list[tuple[_Value, tuple[int, int]]]:
    found: list[tuple[_Value, tuple[int, int]]] = []
    patterns = [(_MM_KEYED, True), (_MM, False)] if keyed else [(_MM, False)]
    for pattern, plain in patterns:
        for match in pattern.finditer(text):
            if any(start < match.end() and match.start() < end for _value, (start, end) in found):
                continue
            number = float(match.group(1)) * (1.0 if plain else _UNIT_MM[match.group(2)])
            op = _op_at(text, *match.span())
            found.append((_Value("mm", number, f"{_OP_MARK[op]}{_num(number)}mm", op), match.span()))
    return found


def _bare_number(text: str, header: str, trigger: re.Pattern[str]) -> list[tuple[_Value, tuple[int, int]]]:
    """A table cell holding only a number, under a header naming the facet (保护层厚度 | … | 50)."""

    match = _BARE_NUMBER.match(text)
    if match and trigger.search(header):
        number = float(match.group(1))
        return [(_Value("mm", number, f"{_num(number)}mm"), match.span(1))]
    return []


# ----- concrete cover

_COVER = re.compile(r"(?<!防水)保护层")
_COVER_NOISE = re.compile(r"垫块|清理|防水保护层|砂浆保护层|保护层施工|控制保护层|保证保护层")
_COVER_BARE = re.compile(r"保护层(?:厚度)?\s*c?\s*(?:为|:)?\s*(\d{2})(?![\d.]|\s*(?:mm|毫米))")
_COVER_ADD = re.compile(r"增加\s*(\d+)\s*(?:mm|毫米)")
_COVER_DIAMETER = re.compile(r"(?:不应小于|不小于|≥)[^，,。;；]{0,10}?(?:公称)?直径")
_COVER_FACET = "保护层厚度"


# A clause that is only a member and a number (…保护层厚度:板15mm,梁20mm): the sentence's 保护层 governs it,
# unless the clause names a measure of its own (…,基础垫层厚度为100mm).
_COVER_LISTED = re.compile(r"\s*[^\d,，;；。:：]{1,10}?\s*(?:为|:)?\s*(?:≥|不小于|不应小于)?\s*\d+(?:\.\d+)?\s*(?:mm|毫米)[\s.。]*")
_OWN_MEASURE = re.compile(r"厚|宽|高|长|深|间距|直径|距离|尺寸|标高")


def _read_cover(clause: str, context: str) -> list[_Found]:
    """``context`` is the sentence around the clause, or the header path of a table cell."""

    if _COVER_NOISE.search(clause):
        return []
    if not _COVER.search(clause):
        found = [(_COVER_FACET, value, span) for value, span in _bare_number(clause, context, _COVER)]
        if not found and _COVER.search(context) and _COVER_LISTED.fullmatch(clause) and not _OWN_MEASURE.search(clause) and (
            _kinds(clause)[0] or _FACE_PATTERN.search(clause)
        ):
            found = [(_COVER_FACET, value, span) for value, span in _mm_values(clause, keyed=False)]
        return found
    found = []
    for match in _COVER_ADD.finditer(clause):
        number = float(match.group(1))
        found.append((_COVER_FACET, _Value("mm", number, f"+{_num(number)}mm", "add"), match.span()))
    for value, span in _mm_values(clause):
        if not any(start < span[1] and span[0] < end for _f, _v, (start, end) in found):
            found.append((_COVER_FACET, value, span))
    for match in _COVER_BARE.finditer(clause):
        if not found:
            number = float(match.group(1))
            found.append((_COVER_FACET, _Value("mm", number, f"{_num(number)}mm"), match.span(1)))
    match = _COVER_DIAMETER.search(clause)
    if match:
        found.append((_COVER_FACET, _Value("times_d", 1.0, "≥钢筋公称直径", "min"), match.span()))
    return found


# ----- connection and joint position

_METHOD_WORDS: dict[str, str] = {
    "等强对接焊": "equal_butt", "等强度对接焊": "equal_butt", "等强焊接": "equal_butt",
    "闪光对焊": "flash_butt", "电渣压力焊": "electroslag", "气压焊": "gas_pressure",
    "单面焊": "arc_lap", "双面焊": "arc_lap", "搭接焊": "arc_lap", "帮条焊": "arc_strap", "电弧焊": "arc",
    "对焊": "butt", "焊接接头": "weld", "焊接连接": "weld", "焊接": "weld",
    "直螺纹套筒": "thread", "直螺纹": "thread", "锥螺纹": "taper_thread", "冷挤压": "extrusion", "套筒挤压": "extrusion",
    "机械连接": "mechanical", "机械接头": "mechanical",
    "绑扎搭接": "lap", "搭接接头": "lap", "搭接连接": "lap",
}
_METHOD_PARENTS: dict[str, tuple[str, ...]] = {
    "thread": ("mechanical",), "taper_thread": ("mechanical",), "extrusion": ("mechanical",),
    "equal_butt": ("butt", "weld"), "flash_butt": ("butt", "weld"), "electroslag": ("butt", "weld"),
    "gas_pressure": ("butt", "weld"), "butt": ("weld",),
    "arc_lap": ("arc", "weld"), "arc_strap": ("arc", "weld"), "arc": ("weld",),
}
_METHOD_NAMES = {
    "equal_butt": "等强对接焊", "flash_butt": "闪光对焊", "electroslag": "电渣压力焊", "gas_pressure": "气压焊",
    "arc_lap": "搭接焊", "arc_strap": "帮条焊", "arc": "电弧焊", "butt": "对焊", "weld": "焊接",
    "thread": "直螺纹", "taper_thread": "锥螺纹", "extrusion": "冷挤压", "mechanical": "机械连接", "lap": "绑扎搭接",
}
_METHOD_PATTERN = _alternation(_METHOD_WORDS)
_REBAR_CONTEXT = re.compile(r"钢筋|筋|接头|[lL]\s*[aAlL]")
_CONNECTION_NOISE = re.compile(
    r"取样|试件|验收批|试验|检验|检查|作业|防火|焊条|焊剂|焊工|焊机|梯子筋|马凳|马镫|支架|焊接而成|焊成|网片|"
    r"吊环|预埋|埋件|钢套管|错开|间距|区段|百分率|面积|外观|机械性能|焊包|弯折|偏移|长度"
)
_DEFECT = re.compile(r"偏长|过多|无法|不到位|露丝|通病|缺陷|偏包")  # a defect described, not a method required
_MODALITY_WORDS = (
    ("不得", "prohibited"), ("严禁", "prohibited"), ("禁止", "prohibited"), ("不允许", "prohibited"),
    ("不应", "prohibited"), ("不宜", "avoid"), ("优先", "preferred"), ("宜", "preferred"), ("可以", "permitted"),
    ("可", "permitted"), ("允许", "permitted"), ("必须", "required"), ("应", "required"), ("均", "required"),
    ("采用", "required"), ("用", "required"), ("改为", "required"),
)
_MODALITY_NAMES = {
    "required": "采用", "preferred": "宜（优先）", "permitted": "可", "avoid": "不宜", "prohibited": "不得",
}


def _modality(clause: str, start: int) -> str | None:
    """The modality governing the method at ``start``: the verb nearest before it, with the modal words
    right in front of that verb (应优先采用 → preferred, 不宜采用 → avoid)."""

    before = clause[:start]
    last = -1
    for word, _kind in _MODALITY_WORDS:
        at = before.rfind(word)
        if at > last:
            last = at
    if last < 0:
        return None
    window = before[max(0, last - 4):start]
    for word, kind in _MODALITY_WORDS:
        if word in window:
            return kind
    return None


_SPLICE_GRADE = re.compile(
    r"([A-C]|Ⅰ|Ⅱ|Ⅲ|III|II|I|[123一二三])\s*级\s*接头|接头(?:等级|性能)\s*(?:为|应为|:)?\s*([A-C]|Ⅰ|Ⅱ|Ⅲ|III|II|I|[123一二三])\s*级"
)
_SPLICE_NEW = {"Ⅰ": "I", "I": "I", "1": "I", "一": "I", "Ⅱ": "II", "II": "II", "2": "II", "二": "II",
               "Ⅲ": "III", "III": "III", "3": "III", "三": "III"}
# 支座负筋 names the bars over a support, not where a joint goes.
_POSITION = re.compile(r"(净跨)?跨中\s*(?:1/3)?|支座(?:处)?\s*(?:1/3)?(?!\s*(?:负筋|负弯|钢筋|筋|上部))|板端")
_POSITION_CONTEXT = re.compile(r"接头|搭接|连接|锚固")
_BANNED_PLACE = re.compile(r"不得|不应|不能|严禁|禁止|不宜|避免|避开")
# 接头位置:上铁在支座1/3范围,下铁在跨中1/3范围: the label places the bars of every clause after it.
_POSITION_LABEL = re.compile(r"接头位置\s*[:：]")
_FACE_BARS = _alternation(word for word, role in _ROLE_WORDS.items() if role in ("top_bar", "bottom_bar"))


def _under_position_label(clause: str, context: str) -> bool:
    label = _POSITION_LABEL.search(context)
    return bool(label) and context.find(clause.strip(" ,，"), label.end()) >= 0 and bool(_FACE_BARS.search(clause))


def _read_connection(clause: str, context: str) -> list[_Found]:
    if not _REBAR_CONTEXT.search(clause + context):
        return []
    found: list[_Found] = []
    methods = list(_METHOD_PATTERN.finditer(_untitled(clause)))
    if methods and not _CONNECTION_NOISE.search(clause) and not _DEFECT.search(context):
        # The methods before the first modal verb are the subject (机械连接优先采用直螺纹); 当采用搭接连接时 is a
        # condition, not a requirement.
        governed = next(
            ((index, modality) for index, match in enumerate(methods)
             for modality in [_modality(clause, match.start())] if modality),
            None,
        )
        if governed is not None:
            chosen, modality = methods[governed[0]:], governed[1]
            conditional = (re.match(r"\s*(?:连接|接头)?\s*时", clause[chosen[-1].end():])
                           or re.match(r"\s*(?:\(?\d+\s*[、.)]\s*)?(?:当|如|若)", clause))
            if not conditional:
                tokens = frozenset(_METHOD_WORDS[match.group(0)] for match in chosen)
                shown = "或".join(dict.fromkeys(match.group(0) for match in chosen))
                found.append(("连接方式", _Value("methods", tokens, shown, modality), (chosen[0].start(), chosen[-1].end())))
    for match in _SPLICE_GRADE.finditer(clause):
        grade = match.group(1) or match.group(2)
        key = ("old", grade) if grade in "ABC" else ("new", _SPLICE_NEW[grade])
        found.append(("机械连接接头等级", _Value("splice_grade", key, f"{grade}级接头"), match.span()))
    joint_word = re.search(r"接头|搭接", clause) or ("锚固" in clause and "长度" not in clause)
    if (joint_word and _POSITION_CONTEXT.search(clause)) or _under_position_label(clause, context):
        position = _POSITION.search(clause)
        if position and not re.search(r"洞|开洞", clause):
            token = "midspan" if "跨中" in position.group(0) else "support"
            shown = "跨中" if token == "midspan" else "支座"
            if _BANNED_PLACE.search(clause):
                found.append(("接头位置", _Value("position", token, f"不在{shown}", "not"), position.span()))
            else:
                found.append(("接头位置", _Value("position", token, shown), position.span()))
    return found


# ----- lap and anchorage

_LAP_KEYS: tuple[tuple[str, str], ...] = (
    ("搭接长度", "搭接长度"), ("搭接", "搭接长度"), ("锚固长度", "锚固长度"), ("锚固", "锚固长度"), ("锚入", "锚固长度"),
    ("弯锚", "锚固长度"), ("伸入", "锚固长度"), ("错开", "接头错开距离"), ("连接区段", "接头错开距离"),
    ("接头间距", "接头错开距离"), ("相邻接头", "接头错开距离"), ("百分率", "接头面积百分率"), ("接头率", "接头面积百分率"),
    ("接头面积", "接头面积百分率"), ("接头不能超过", "接头面积百分率"), ("接头不得超过", "接头面积百分率"),
)
_LAP_KEY_PATTERN = _alternation(word for word, _facet in _LAP_KEYS)
_LAP_FACET = dict(_LAP_KEYS)
_LAP_NOISE = re.compile(
    r"浇筑|初凝|冷缝|薄膜|棉被|卷材|防水层|模板|脚手架|安全网|泵管|搭接焊|单面焊|双面焊|焊缝|取样|弯钩|弯折|"
    r"弯曲|平直|箍筋间距|箍筋直径|净距"
)
# A clause that opens on a verb carries on the noun of the clause before it (锚固长度、搭接长度…,应依据22G101计算).
_CONTINUING = re.compile(r"\s*(?:\d+\s*[)）.、]\s*)?(?:应|须|必须|需|并|且|均|按|依据|根据)")
_L_BASE = re.compile(r"(?<![A-Za-z\d.ζ])(\d+(?:\.\d+)?)?\s*(?:倍\s*的?\s*)?([lL])\s*([aAlL])\s*([bB])?\s*([eE])?(?![A-Za-z])")
_TABLE_FACTOR = re.compile(r"(?:表中|该表中?|上表|下表)(?:数值|数据)?的?\s*(\d+(?:\.\d+)?)\s*倍")
_TIMES_D = re.compile(r"(?<![A-Za-z\d.])(\d+(?:\.\d+)?)\s*d(?![A-Za-z\d])")
_PERCENT = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*%")
_ATLAS = re.compile(r"(?<![A-Za-z\d])(\d{2})\s*G\s*(\d{3})(?:\s*[-—–]\s*(\d))?")
_ATLAS_PAGE = re.compile(r"^[^,，;；。]{0,8}?(?:第\s*(\d+)\s*页|[Pp]\s*(\d+))")
_CODE = re.compile(r"GB\s*/?\s*T?\s*(\d{5})(?:\s*-\s*(\d{4}))?")
_AS_TENSION = re.compile(r"按受拉(?:钢筋)?(?:接头)?处理|均按受拉")
_ASSIGN = re.compile(r"(?:≥|>=|不小于|不应小于|不得小于|为|取|:|=)\s*$")


def _base_name(letter: str, second: str, b: str | None, e: str | None) -> str:
    second = second.lower()
    base = "l" + ("a" if second == "a" else "l") + ("b" if b and second == "a" else "")
    return base + ("E" if e else "")


def _l_values(clause: str) -> list[tuple[_Value, tuple[int, int]]]:
    found: list[tuple[_Value, tuple[int, int]]] = []
    for match in _L_BASE.finditer(clause):
        factor = float(match.group(1)) if match.group(1) else None
        if factor is None and not _ASSIGN.search(clause[max(0, match.start() - 6):match.start()]):
            continue
        base = _base_name(match.group(2), match.group(3), match.group(4), match.group(5))
        op = _op_at(clause, *match.span())
        shown = f"{_OP_MARK[op]}{_num(factor) if factor not in (None, 1.0) else ''}{base}"
        found.append((_Value("ratio", (factor or 1.0, base), shown, op), match.span()))
    for match in _TABLE_FACTOR.finditer(clause):
        factor = float(match.group(1))
        found.append((_Value("ratio", (factor, "ll"), f"{_num(factor)}×表中搭接长度"), match.span()))
    return found


def _basis(clause: str) -> list[tuple[_Value, tuple[int, int]]]:
    found: list[tuple[_Value, tuple[int, int]]] = []
    for match in _ATLAS.finditer(clause):
        series = f"G{match.group(2)}" + (f"-{match.group(3)}" if match.group(3) else "")
        page_match = _ATLAS_PAGE.search(clause[match.end():])
        page = (page_match.group(1) or page_match.group(2)) if page_match else ""
        shown = f"{match.group(1)}{series}" + (f" 第{page}页" if page else "")
        found.append((_Value("atlas", (series, match.group(1), page), shown), match.span()))
    for match in _CODE.finditer(clause):
        series = f"GB{match.group(1)}"
        shown = series + (f"-{match.group(2)}" if match.group(2) else "")
        found.append((_Value("atlas", (series, match.group(2) or "", ""), shown), match.span()))
    return found


def _lap_facet(clause: str, at: int, context: str) -> str | None:
    """The facet of the key nearest before ``at``; else the clause's first key; else the last key the
    sentence (or header path) names before this clause."""

    keys = [match for match in _LAP_KEY_PATTERN.finditer(clause) if match.start() < at]
    if keys:
        return _LAP_FACET[keys[-1].group(0)]
    later = _LAP_KEY_PATTERN.search(clause)
    if later:
        return _LAP_FACET[later.group(0)]
    where = context.find(clause.strip())
    keys = list(_LAP_KEY_PATTERN.finditer(context[:where] if where >= 0 else context))
    return _LAP_FACET[keys[-1].group(0)] if keys else None


def _basis_facets(clause: str, at: int, context: str) -> list[str]:
    """The lengths an atlas number in this clause is the basis of: the clause's own key, else (for a clause
    carrying on the one before) every length key of that clause; never a key further away."""

    facet = _lap_facet(clause, at, "")
    if facet:
        return [facet] if facet in ("搭接长度", "锚固长度") else []
    if not _CONTINUING.match(clause):
        return []
    where = context.find(clause.strip())
    previous = _pieces(context[:where], _CLAUSE_CUT)[-1:] if where > 0 else []
    named = dict.fromkeys(_LAP_FACET[match.group(0)] for text in previous for match in _LAP_KEY_PATTERN.finditer(text))
    return [facet for facet in named if facet in ("搭接长度", "锚固长度")]


def _read_lap(clause: str, context: str) -> list[_Found]:
    if _LAP_NOISE.search(clause) or not _REBAR_CONTEXT.search(clause + context):
        return []
    if not _LAP_KEY_PATTERN.search(clause + " " + context):
        return []
    where = context.find(clause.strip())
    # 搭接接头中钢筋的横向净距…,且不应小于25mm: a number here measures what the clause before named, not a length.
    keyed = "" if _LAP_NOISE.search(context[:where] if where >= 0 else context) else context
    found: list[_Found] = []
    values: list[tuple[_Value, tuple[int, int]]] = [*_l_values(clause)]
    taken = [span for _value, span in values]

    def free(span: tuple[int, int]) -> bool:
        return not any(start < span[1] and span[0] < end for start, end in taken)

    # 直径的N倍 is left out: in these clauses it sizes the stirrups of a lap zone, not a length.
    for match in _TIMES_D.finditer(clause):
        if free(match.span()):
            number = float(match.group(1))
            op = _op_at(clause, *match.span())
            values.append((_Value("times_d", number, f"{_OP_MARK[op]}{_num(number)}d", op), match.span()))
            taken.append(match.span())
    taken.extend(match.span() for match in _DIA_CONDITION.finditer(clause))  # 直径大于28mm时: a condition
    for value, span in _mm_values(clause, keyed=False):
        if free(span):
            values.append((value, span))
            taken.append(span)
    for value, span in values:
        facet = _lap_facet(clause, span[0], keyed)
        if facet and facet != "接头面积百分率":
            found.append((facet, value, span))
    for match in _PERCENT.finditer(clause):
        facet = _lap_facet(clause, match.start(), keyed)
        if facet == "接头面积百分率":
            number = float(match.group(1))
            op = _op_at(clause, *match.span())
            found.append((facet, _Value("percent", number, f"{_OP_MARK[op]}{_num(number)}%", op), match.span()))
    for value, span in _basis(clause):
        found.extend((facet + "取值依据", value, span) for facet in _basis_facets(clause, span[0], context))
    match = _AS_TENSION.search(clause)
    if match:
        found.append(("搭接长度", _Value("rule", "as_tension", "按受拉接头处理"), match.span()))
    return found


# ----- opening reinforcement

_OPENING = re.compile(r"洞|孔")
_OPENING_NOISE = re.compile(
    r"复核|校核|核对|资料|安全|防护|警示|预埋钢套管|钢套管|线管|施工缝|帆布|封闭|洞口框|模板|定位|移位|风井|"
    r"后凿|敲凿|过梁"
)
_COUNT_DIA = re.compile(r"(?<![\d.])(\d{1,2})\s*(?:根\s*)?[ΦφфФ]\s*(\d{1,2})(?![\d@])")
_AT_LEAST = r"不[应宜得]?小于|大于等于|≥|>="
# 每边配置2根直径不小于12mm, 各2根≥12mm, 2根不小于Φ14, 2根直径为14mm: a count, then a diameter or a lower bound to it
_COUNT_DIA_WORDS = re.compile(
    rf"(\d{{1,2}})\s*根\s*(?:直径\s*(?:为\s*)?({_AT_LEAST})?|({_AT_LEAST})\s*(?:直径\s*)?)"
    r"\s*[ΦφфФ]?\s*(\d{1,2})(?![\d.])\s*(?:mm|毫米)?"
)
_STIRRUP_SPEC = re.compile(r"[ΦφфФ]\s*(\d{1,2})\s*@\s*(\d{2,3})")
_EDGE_DISTANCE = re.compile(r"距洞边\s*(\d+(?:\.\d+)?)\s*(?:mm|毫米)?")
_CLEAR_SPACING = re.compile(r"净距\s*(?:为)?\s*(\d+(?:\.\d+)?)\s*(?:mm|毫米)?")
_BYPASS = re.compile(r"钢筋绕过|绕过孔边|不切断|绕行")
_TIE_COLUMN = re.compile(r"构造柱|GZ")
_THRESHOLD = re.compile(r"(大于等于|不小于|≥|>=|大于|>)\s*(\d+(?:\.\d+)?)\s*(m|米|mm|毫米)")
_MIDSPAN_THIRD = re.compile(r"跨中\s*1/3")


def _read_opening(clause: str, context: str) -> list[_Found]:
    sentence, context = context, clause + " " + context
    if not _OPENING.search(context) or _OPENING_NOISE.search(clause):
        return []
    found: list[_Found] = []
    column = _TIE_COLUMN.search(clause)
    if column:
        match = _THRESHOLD.search(clause)
        span = match.span() if match else column.span()
        if match is None:  # 洞口宽度不小于2.4m时,洞口两侧设构造柱: the size in a clause of its own before
            where = sentence.find(clause.strip())
            earlier = list(_THRESHOLD.finditer(sentence[:where])) if where > 0 else []
            match = earlier[-1] if earlier else None
        if match:
            number = float(match.group(2)) * _UNIT_MM[match.group(3)]
            found.append(("洞边构造柱", _Value("mm", number, f"洞口≥{_num(number)}mm 设构造柱", "min"), span))
        return found
    # Bars count as opening reinforcement only where the sentence reinforces an opening and sizes no other member
    # (a sill beam over 洞宽, a tie column at 门窗洞边, a ring beam over a door).
    if _OPENING_REINFORCE.search(context) and not _OTHER_MEMBERS.search(context):
        found.extend(_opening_bars(clause))
    match = _BYPASS.search(clause)
    if match:
        found.append(("小洞口钢筋绕过", _Value("rule", "bypass", "钢筋绕过洞边、不切断"), match.span()))
    match = _MIDSPAN_THIRD.search(clause)
    if match and re.search(r"开洞|洞口设置", context):
        found.append(("开洞位置", _Value("position", "midspan_third", "跨中1/3区段"), match.span()))
    return found


_OPENING_REINFORCE = re.compile(r"补强|补墙|加强筋|附加筋|附加钢筋|洞边|洞口(?:两侧|上下|四周|每边|每侧|周边|边)")
_OTHER_MEMBERS = re.compile(r"构造柱|GZ|圈梁|系梁|过梁|窗台|腰梁|芯柱")


def _opening_bars(clause: str) -> list[_Found]:
    found: list[_Found] = []
    for match in _COUNT_DIA_WORDS.finditer(clause):
        count, dia, least = int(match.group(1)), int(match.group(4)), bool(match.group(2) or match.group(3))
        shown = f"{count}根{'≥' if least else ''}Φ{dia}"
        found.append(("洞口补强钢筋", _Value("count_dia", (count, dia), shown, "min" if least else "eq"), match.span()))
    for match in _COUNT_DIA.finditer(clause):
        if any(start < match.end() and match.start() < end for _f, _v, (start, end) in found):
            continue
        count, dia = int(match.group(1)), int(match.group(2))
        found.append(("洞口补强钢筋", _Value("count_dia", (count, dia), f"{count}Φ{dia}"), match.span()))
    for match in _STIRRUP_SPEC.finditer(clause):
        dia, spacing = int(match.group(1)), int(match.group(2))
        found.append(("洞口补强钢筋", _Value("stirrup", (dia, spacing), f"Φ{dia}@{spacing}"), match.span()))
    for pattern, facet in ((_EDGE_DISTANCE, "补强筋距洞边"), (_CLEAR_SPACING, "补强筋净距")):
        for match in pattern.finditer(clause):
            number = float(match.group(1))
            found.append((facet, _Value("mm", number, f"{_num(number)}mm"), match.span()))
    return found


# ----- seismic grade and the values that follow it

_SEISMIC_GRADE = re.compile(
    r"抗震(构造措施)?等级\s*(?:为|是|:)?\s*(特一|一|二|三|四)\s*级(?!\s*[的:时])|(特一|一|二|三|四)\s*级\s*抗震(?!等级)"
)
_BARE_MIN = re.compile(r"(?:≥|>=|不小于|不应小于|大于)\s*(\d{3,4})(?![\d.]|\s*(?:mm|毫米|m\b|米|%))")
_INTENSITY = re.compile(r"设防烈度\s*(?:为|是|:)?\s*(\d)\s*度|(\d)\s*度\s*(?:抗震)?设防")
_CATEGORY = re.compile(r"(?:设防类别|简称)\s*(?:为|是|:)?[^,，。;；]{0,6}?([甲乙丙丁])\s*类")
_DENSE = re.compile(r"加密区|加密范围|加密长度")
_HEIGHT_RATIO = re.compile(r"(\d+(?:\.\d+)?)\s*倍?\s*的?\s*(梁高|梁截面高度|hb|柱截面长边|柱长边|hc|截面高度|截面长边)")
_HN_SIXTH = re.compile(r"[Hh]n\s*/\s*6|1/6\s*[Hh]n|净高的?\s*1/6")
_STEEL_TESTS = (
    (re.compile(r"(?:抗拉强度实测值与屈服强度实测值的比值|强屈比)[^，,。;；]*?(?:不应小于|不小于|≥)\s*(\d\.\d+)"),
     "tensile_yield", "强屈比", "min"),
    (re.compile(r"(?:屈服强度实测值与(?:屈服)?强度标准值的比值|超强比|屈标比)[^，,。;；]*?(?:不应大于|不大于|≤)\s*(\d\.\d+)"),
     "yield_standard", "屈标比", "max"),
    (re.compile(r"(?:最大(?:拉)?力下的?总伸长率|伸长率)[^，,。;；]*?(?:不应小于|不小于|≥)\s*(\d+(?:\.\d+)?)\s*%"),
     "elongation", "最大力下总伸长率", "min"),
)
_HEIGHT_NAMES = {"梁高": "hb", "梁截面高度": "hb", "hb": "hb", "柱截面长边": "hc", "柱长边": "hc", "hc": "hc",
                 "截面高度": "h", "截面长边": "hc"}
_BEAM_DENSE = {"一": 2.0, "二": 1.5, "三": 1.5, "四": 1.5}  # GB 50011 表6.3.3：梁端加密区长度 max(k·hb, 500)


def _read_seismic(clause: str, header: str) -> list[_Found]:
    found: list[_Found] = []
    for match in _SEISMIC_GRADE.finditer(clause):
        grade = match.group(2) or match.group(3)
        facet = "抗震构造措施等级" if match.group(1) else "抗震等级"
        found.append((facet, _Value("seismic", grade, f"{grade}级"), match.span()))
    for match in _INTENSITY.finditer(clause):
        degree = match.group(1) or match.group(2)
        found.append(("抗震设防烈度", _Value("intensity", degree, f"{degree}度"), match.span()))
    if "设防类别" in clause or "简称" in clause:
        match = _CATEGORY.search(clause)
        if match:
            found.append(("抗震设防类别", _Value("category", match.group(1), f"{match.group(1)}类"), match.span()))
    where = header.find(clause.strip())
    before = header[max(0, where - 40):where] if where >= 0 else ""
    # A clause carrying on 加密区 (…,或者大于500mm), or a depth multiple under a picture titled 加密区.
    carried = _DENSE.search(before) or (_DENSE.search(header) and _HEIGHT_RATIO.search(clause))
    dense = _DENSE.search(clause) or (carried and not _LAP_KEY_PATTERN.search(clause))
    if dense and not re.search(r"避开|开洞|接头", f"{clause} {header}"):
        for match in _HEIGHT_RATIO.finditer(clause):
            factor, base = float(match.group(1)), _HEIGHT_NAMES[match.group(2)]
            found.append(("箍筋加密区长度", _Value("height_ratio", (factor, base), f"{_num(factor)}{base}"), match.span()))
        match = _HN_SIXTH.search(clause)
        if match:
            found.append(("箍筋加密区长度", _Value("height_ratio", (1 / 6, "Hn"), "Hn/6"), match.span()))
        lengths = [(value, span) for value, span in _mm_values(clause, keyed=False) if value.key >= 300]
        lengths += [  # ≥500 in a detail drawing: millimetres by drafting convention
            (_Value("mm", float(match.group(1)), f"≥{match.group(1)}mm", "min"), match.span(1))
            for match in _BARE_MIN.finditer(clause) if float(match.group(1)) >= 300
        ]
        for value, span in lengths:
            found.append(("箍筋加密区长度", replace(value, op="min", shown=f"≥{_num(value.key)}mm"), span))
        if _DENSE.search(clause):  # an atlas cited elsewhere in the sentence is no basis of this length
            found.extend(("箍筋加密区长度", value, span) for value, span in _basis(clause))
    for pattern, name, label, op in _STEEL_TESTS:
        for match in pattern.finditer(clause):
            number = float(match.group(1))
            shown = f"{label}{_OP_MARK[op]}{_num(number)}{'%' if name == 'elongation' else ''}"
            found.append(("抗震钢筋实测性能", _Value("keyed", (name, number), shown, op), match.span()))
    return found


# ----- bar supports

_SUPPORT_WORDS: dict[str, tuple[str, str]] = {
    "角钢支架": ("angle_frame", "马凳与钢筋支架"), "型钢支架": ("steel_frame", "马凳与钢筋支架"),
    "钢筋支架": ("rebar_frame", "马凳与钢筋支架"), "马凳筋": ("chair", "马凳与钢筋支架"), "马凳": ("chair", "马凳与钢筋支架"),
    "马镫": ("chair", "马凳与钢筋支架"), "铁马": ("chair", "马凳与钢筋支架"), "撑筋": ("spacer_bar", "马凳与钢筋支架"),
    "支撑筋": ("spacer_bar", "马凳与钢筋支架"), "梯子筋": ("ladder", "梯子筋"), "梯形筋": ("ladder", "梯子筋"),
    "定位筋": ("locator", "定位筋与定距框"), "定位箍": ("locator", "定位筋与定距框"), "定距框": ("locator", "定位筋与定距框"),
}
_SUPPORT_NAMES = {
    "angle_frame": "角钢支架", "steel_frame": "型钢支架", "rebar_frame": "钢筋支架", "chair": "马凳", "spacer_bar": "撑筋",
    "ladder": "梯子筋", "locator": "定位筋",
}
_SUPPORT_PATTERN = _alternation(_SUPPORT_WORDS)
_SUPPORT_NOISE = re.compile(r"泵管|模板|脚手架|火炉|后浇带|隔断|钢丝网|地基|吊具|提升|顶模棍|堆放|加工区|购买")
_BAR_SPEC = re.compile(r"[ΦφфФ]\s*(\d{1,2})(?:\s*/\s*[ΦφфФ]?\s*(\d{1,2}))?(?!\s*@)")
_SPACING = re.compile(
    r"间距(?:设置)?\s*(?:为|不大于|不应大于|不宜大于|≤)?\s*(\d+(?:\.\d+)?)\s*(mm|毫米|m|米)|按\s*(\d+(?:\.\d+)?)\s*(米|m|mm)\s*间距"
)
_CALCULATED = re.compile(r"设计计算|进行计算|计算确定|验算")


def _read_supports(clause: str, context: str) -> list[_Found]:
    if _SUPPORT_NOISE.search(clause + " " + context):  # 水平管采用铁马凳支撑,每节泵管…
        return []
    words = list(_SUPPORT_PATTERN.finditer(clause))
    if not words:  # 楼板上层钢筋下设马凳筋,间距1000mm: the support named in a clause before
        where = context.find(clause.strip())
        earlier = list(_SUPPORT_PATTERN.finditer(context[:where])) if where > 0 else []
        if not earlier or not _SUPPORT_TAIL.match(clause):
            return []
        return _support_sizes(_SUPPORT_WORDS[earlier[-1].group(0)][1], clause)
    if "支架" in "".join(match.group(0) for match in words) and not re.search(r"钢筋|马凳|马镫", clause):
        return []
    facet = _SUPPORT_WORDS[words[0].group(0)][1]
    tokens = frozenset(_SUPPORT_WORDS[match.group(0)][0] for match in words if _SUPPORT_WORDS[match.group(0)][1] == facet)
    shown = "或".join(dict.fromkeys(_SUPPORT_NAMES[token] for token in sorted(tokens)))
    found: list[_Found] = [(facet, _Value("support", tokens, shown), (words[0].start(), words[-1].end()))]
    return found + _support_sizes(facet, clause)


_SUPPORT_TAIL = re.compile(r"\s*(?:其|且|并|均)?\s*(?:间距|按\s*\d|采用\s*[ΦφфФ]|[ΦφфФ]\s*\d)")


def _support_sizes(facet: str, clause: str) -> list[_Found]:
    found: list[_Found] = []
    for match in _BAR_SPEC.finditer(clause):
        dias = frozenset(int(group) for group in match.groups() if group)
        found.append((facet, _Value("bar_dia", dias, "/".join(f"Φ{dia}" for dia in sorted(dias))), match.span()))
    for match in _SPACING.finditer(clause):
        number = float(match.group(1) or match.group(3)) * _UNIT_MM[match.group(2) or match.group(4)]
        op = "max" if re.search(r"不大于|不应大于|不宜大于|≤", match.group(0)) else "eq"
        found.append((facet, _Value("spacing", number, f"间距{_OP_MARK[op]}{_num(number)}mm", op), match.span()))
    match = _CALCULATED.search(clause)
    if match:
        found.append((facet, _Value("rule", "calculated", "需设计计算"), match.span()))
    return found


# ----- rebar grade

_STEEL = re.compile(r"(?<![A-Za-z])(HPB|HRBF|HRB|RRB|CRB)\s*(\d{3})\s*(E|H)?\s*(B)?(?![A-Za-z\d])")
_STEEL_OLD = re.compile(r"(?<![A-Za-z同第])(Ⅰ|Ⅱ|Ⅲ|III|II|I|一|二|三)\s*级\s*(?:钢筋|钢)(?!筋?的?(?:接头))")
_STEEL_OLD_NAMES = {"Ⅰ": "HPB300", "I": "HPB300", "一": "HPB300", "Ⅱ": "HRB335", "II": "HRB335", "二": "HRB335",
                    "Ⅲ": "HRB400", "III": "HRB400", "三": "HRB400"}
_MATERIAL_LIST = re.compile(r"钢筋与焊条|钢筋(?:采用|选用|使用|种类|级别|牌号|品种|规格)|材料|主要钢筋|钢材")
# 带E钢筋, 带“E”的钢筋, 区分带E抗震钢筋: the seismic suffix without a grade, answered by any grade carrying it
_E_FAMILY = re.compile(r"带\s*[“\"'‘]?\s*E(?![A-Za-z])\s*[”\"'’]?(?:\s*的)?(?:\s*抗震)?(?:\s*钢筋|\s*钢)?")
_E_SHOWN = "带E钢筋"


def _read_rebar_grade(clause: str, header: str) -> list[_Found]:
    found: list[_Found] = []
    for match in _STEEL.finditer(clause):
        token = f"{match.group(1)}{match.group(2)}{match.group(3) or ''}{match.group(4) or ''}"
        found.append(("钢筋牌号", _Value("steel", token, token), match.span()))
    for match in _STEEL_OLD.finditer(clause):
        token = _STEEL_OLD_NAMES[match.group(1)]
        found.append(("钢筋牌号", _Value("steel", token, f"{match.group(0)}（旧称，按 {token} 对）", "old"), match.span()))
    for match in _E_FAMILY.finditer(clause):
        found.append(("钢筋牌号", _Value("steel", "E", _E_SHOWN, "family"), match.span()))
    return found


# ----- concrete grade and impermeability

_RAISED_GRADE = re.compile(r"(?:高|提高)\s*一\s*(?:个)?\s*(?:强度)?等级|高一级|等级高一级")
_SAME_AS_NEIGHBOUR = re.compile(r"同相邻(?:结构)?|与相邻结构相同")


_GRADE_CONDITION = re.compile(r"(?:不大于|不小于|不低于|不高于|大于|小于|低于|高于|≤|≥|<|>)\s*$")


# Site and temporary works (钢筋存放区…C25混凝土硬化) name grades that are no part of the structure.
_SITE_WORKS = re.compile(r"硬化|场地|道路|临时|堆场|堆放|存放区|加工区|加工棚|围挡|排水沟")


def _read_concrete(clause: str, context: str) -> list[_Found]:
    if _SITE_WORKS.search(clause + context):
        return []
    found: list[_Found] = []
    for match in _GRADE.finditer(clause):
        number = int(match.group(1))
        after = clause[match.end():match.end() + 1]
        before = clause[max(0, match.start() - 4):match.start()]
        if not 15 <= number <= 80 or after == "@" or before[-1:].isdigit():
            continue
        if after == "时" or _GRADE_CONDITION.search(before):  # 强度等级不大于C25时: a condition, not a grade
            continue
        found.append(("混凝土强度等级", _Value("grade", f"C{number}", f"C{number}"), match.span()))
    for match in _IMPERMEABILITY.finditer(clause):
        number = int(match.group(1))
        after = clause[match.end():match.end() + 1]
        bar = re.search(r"[ΦφфФ]\s*$", clause[max(0, match.start() - 2):match.start()])
        if not 4 <= number <= 20 or after == "@" or bar:  # Φp4@40: a bar, not an impermeability grade
            continue
        if match.group(0)[0] == "p" and "抗渗" not in clause + context:
            continue
        found.append(("抗渗等级", _Value("grade", f"P{number}", f"P{number}"), match.span()))
    match = _RAISED_GRADE.search(clause)
    if match and re.search(r"混凝土|砼", clause + context):
        found.append(("混凝土强度等级", _Value("rule", "raised", "比原设计高一级"), match.span()))
    match = _SAME_AS_NEIGHBOUR.search(clause)
    if match and "抗渗" in clause:
        found.append(("抗渗等级", _Value("rule", "neighbour", "同相邻结构"), match.span()))
    return found


# ----- waterproofing grade

_LEVEL = r"(一|二|三|四|Ⅰ|Ⅱ|Ⅲ|Ⅳ|IV|III|II|I)\s*级"
_WATERPROOF = re.compile(
    r"防水(?:设防)?等级\s*(?:应为|为|是|按|:)?\s*" + _LEVEL
    + r"|(?<![一二三四])([一二三四])\s*级\s*防水(?!混凝土|材料|卷材|涂料|砂浆|层|做法)"
)
_WATERPROOF_NAMED = re.compile(r"防水(?:设防)?等级")
# 地下室防水等级为二级,但变电所、配电间为一级: a clause naming only the level, the grade named before it
_LEVEL_ONLY = re.compile(r"(?:为|是|按)\s*" + _LEVEL)
_OTHER_GRADES = re.compile(r"抗震|抗渗|强度|安全|耐火|耐久|等级")
_LEVEL_DIGITS = {"Ⅰ": "一", "I": "一", "Ⅱ": "二", "II": "二", "Ⅲ": "三", "III": "三", "Ⅳ": "四", "IV": "四"}


def _read_waterproof(clause: str, context: str) -> list[_Found]:
    found: list[_Found] = []
    for match in _WATERPROOF.finditer(clause):
        level = _LEVEL_DIGITS.get(match.group(1) or match.group(2), match.group(1) or match.group(2))
        found.append(("防水等级", _Value("level", level, f"{level}级"), match.span()))
    if not found and _WATERPROOF_NAMED.search(context) and not _OTHER_GRADES.search(clause):
        for match in _LEVEL_ONLY.finditer(clause):
            level = _LEVEL_DIGITS.get(match.group(1), match.group(1))
            found.append(("防水等级", _Value("level", level, f"{level}级"), match.span()))
    return found


@dataclass(frozen=True)
class _Topic:
    key: str
    label: str
    read: Callable[[str, str], list[_Found]]
    quick: re.Pattern[str]
    facets: tuple[str, ...]
    spots: bool = False
    levels: bool = False
    size_label: str = "尺寸"
    matrix: bool = False  # cells by environment class form one requirement
    scoped: bool = False  # a value naming no member or part (a detail's bare "C15混凝土") cannot be aligned
    foreign: frozenset[str] = frozenset()  # member kinds the topic's values never apply to


_TOPICS: dict[str, _Topic] = {
    topic.key: topic for topic in (
        _Topic("concrete_cover", TOPICS["concrete_cover"], _read_cover, re.compile(r"保护层"), (_COVER_FACET,),
               matrix=True),
        _Topic("rebar_connection", TOPICS["rebar_connection"], _read_connection,
               re.compile(r"焊|机械连接|机械接头|螺纹|挤压|搭接接头|绑扎搭接|搭接连接|级接头|接头等级|接头位置|跨中|支座"),
               ("连接方式", "机械连接接头等级", "接头位置")),
        _Topic("lap_anchorage", TOPICS["lap_anchorage"], _read_lap, re.compile(r"搭接|锚|错开|区段|接头"),
               ("搭接长度", "搭接长度取值依据", "锚固长度", "锚固长度取值依据", "接头错开距离", "接头面积百分率")),
        _Topic("opening_reinforcement", TOPICS["opening_reinforcement"], _read_opening, re.compile(r"洞|孔"),
               ("洞口补强钢筋", "补强筋距洞边", "补强筋净距", "小洞口钢筋绕过", "洞边构造柱", "开洞位置"),
               spots=True, size_label="洞口尺寸"),
        _Topic("seismic_values", TOPICS["seismic_values"], _read_seismic, re.compile(r"抗震|加密|设防|实测|伸长率"),
               ("抗震等级", "抗震构造措施等级", "抗震设防烈度", "抗震设防类别", "箍筋加密区长度", "抗震钢筋实测性能")),
        _Topic("bar_supports", TOPICS["bar_supports"], _read_supports, re.compile(r"马凳|马镫|铁马|支架|撑筋|梯子筋|梯形筋|定位|定距"),
               ("马凳与钢筋支架", "梯子筋", "定位筋与定距框"), spots=True, size_label="厚度"),
        _Topic("rebar_grade", TOPICS["rebar_grade"], _read_rebar_grade,
               re.compile(r"HPB|HRB|RRB|CRB|级钢|带\s*[“\"'‘]?\s*E(?![A-Za-z])"), ("钢筋牌号",)),
        _Topic("concrete_grade", TOPICS["concrete_grade"], _read_concrete,
               re.compile(r"[Cc]\s?\d{2}|[Pp]\s?\d|抗渗|强度等级|高一级"), ("混凝土强度等级", "抗渗等级"), levels=True,
               scoped=True, foreign=frozenset({"masonry"})),
        _Topic("waterproof_grade", TOPICS["waterproof_grade"], _read_waterproof, re.compile(r"防水(?:设防)?等级|级\s*防水"),
               ("防水等级",), scoped=True),
    )
}


# --------------------------------------------------------------------------- statements


@dataclass(frozen=True)
class _Stmt:
    facet: str
    value: _Value
    scope: _Scope
    modality: str
    clause: str
    fallback: bool = False  # the plan's own default (设计未注明时…): never in conflict with an explicit drawing value


_FALLBACK = re.compile(r"设计未注明|设计无要求|设计未要求|设计未说明|图纸未注明|无设计要求|未注明时")
_SOFT = re.compile(r"不宜|宜|优先")


def _value_modality(found: _Found, clause: str) -> str | None:
    facet, value, (start, _end) = found
    if value.kind == "methods":
        return value.op
    before = clause[:start]
    if re.search(r"可(?!靠|能|见|按)|允许", before[-6:]) and not re.search(r"不可", before[-6:]):
        return "permitted"
    return "preferred" if _SOFT.search(before) and not re.search(r"不宜(?:小于|大于|超过)", clause) else "required"


def _blank(text: str, span: tuple[int, int]) -> str:
    return text[:span[0]] + " " * (span[1] - span[0]) + text[span[1]:]


def _read_clauses(topic: _Topic, text: str, inherited: _Scope | None, header: str = "") -> list[_Stmt]:
    """Statements of ``text`` sentence by sentence. Inside a sentence the member a clause names is the subject of
    the clauses after it that name none (梁主筋…，相邻接头间距大于500mm); a clause stating no value scopes the
    clauses after it, filling only what the subject leaves open; a clause with a condition of its own
    (直径d>22的钢筋) does not take the subject's members."""

    statements: list[_Stmt] = []
    for sentence in _sentences(text):
        subject: _Scope | None = None
        fallback = bool(_FALLBACK.search(sentence))
        context = f"{header} {sentence}".strip()
        listed = ""  # 梁,柱钢筋接头…: members listed in clauses of their own belong to the next clause
        for clause in _clauses(sentence):
            if _only_kinds(clause):
                listed += clause
                continue
            found = topic.read(clause, context)
            own = _scope(listed + clause, spots=topic.spots, levels=topic.levels)
            if not found:
                if own != _Scope():
                    if subject is None:
                        subject = own
                    elif own.kinds:
                        subject = own.filled_from(subject, kinds=False)
                    else:  # the subject's member and bars stay; a newer condition (凡小于300的孔) replaces the older
                        subject = replace(
                            subject.filled_from(own), dia=own.dia or subject.dia, size=own.size or subject.size,
                            seismic=own.seismic or subject.seismic,
                        )
                        if own.zones & _ROOMS:  # 地下室中,如有变电所及配电间: the rooms, not the region
                            subject = replace(subject, zones=own.zones | (subject.zones - _REGIONS))
                listed = ""
                continue
            for item in found:
                facet, value, span = item
                modality = _value_modality(item, clause)
                if modality is None or modality == "permitted":
                    continue
                bare = _scope(listed + _blank(clause, span), spots=topic.spots, levels=topic.levels)
                labelled = _labelled(clause, topic)
                if not bare.kinds and not (subject and subject.kinds and not labelled):
                    kinds, words = _depth_member(clause)
                    bare = replace(bare, kinds=kinds, words=words)
                carried = None if labelled else subject  # 集水坑:抗渗等级P8 holds for the part it is labelled with
                if carried is not None and bare.kinds:  # a member of its own: the subject's bars were another's
                    carried = replace(subject, roles=frozenset(), faces=frozenset(), joint=frozenset())
                scope = bare.filled_from(carried, kinds=not bare.conditioned())
                scope = scope.filled_from(inherited, kinds=not scope.conditioned(), conditions=False)
                if value.kind == "methods":  # a joint type the plan requires is its value, not inherited scope
                    scope = replace(scope, joint=bare.joint)
                elif value.kind == "splice_grade":  # JGJ 107 grades mechanical splices only
                    scope = replace(scope, joint=frozenset({"mechanical"}))
                elif facet == "洞边构造柱":  # the opening size and the tie column are this value, not its scope
                    scope = replace(
                        scope, size=None, kinds=scope.kinds - {"tie_column"},
                        words=tuple(word for word in scope.words if set(_KIND_WORDS[word]) != {"tie_column"}),
                    )
                if scope.kinds & topic.foreign:
                    scope = replace(
                        scope, kinds=scope.kinds - topic.foreign,
                        words=tuple(word for word in scope.words if not set(_KIND_WORDS[word]) <= topic.foreign),
                    )
                statements.append(_Stmt(facet, value, scope, modality, clause.strip(" ,，"), fallback))
            if own.kinds or own.roles or own.zones or own.faces:
                labelled = _labelled(clause, topic)
                subject = own if subject is None or labelled else own.filled_from(subject, kinds=not own.kinds)
            listed = ""
    return statements


_LABEL = re.compile(r"^\s*(?:\d{1,2}\s*[.、)）]\s*)?([^:：,，;；。]{1,16})[:：]")


def _labelled(clause: str, topic: _Topic) -> bool:
    """Whether the clause opens with a member or part as its label (集水坑:抗渗等级P8, 地下室外墙：P8)."""

    match = _LABEL.match(clause)
    return bool(match) and _scope(match.group(1), spots=topic.spots, levels=topic.levels) != _Scope()


_LIST_GLUE = re.compile(r"以及|[\s、及和与或,，.。()\d]+")


def _only_kinds(clause: str) -> bool:
    return bool(_kinds(clause)[0]) and not _LIST_GLUE.sub("", _KIND_PATTERN.sub("", clause))


def _read_path(topic: _Topic, text: str, inherited: _Scope | None = None) -> list[_Stmt]:
    """A candidate's text: a table cell with its header path (表名 | 行 | 列: 值), a bag of cells, or a sentence."""

    segments = _pieces(text, _PATH_CUT)
    if len(segments) == 1:
        return _read_clauses(topic, text, inherited)
    leading, last = segments[:-1], segments[-1]
    if len(segments) <= 4 and not any(topic.read(segment, "") for segment in leading):
        header = " | ".join(leading)
        scope = _scope(header, spots=topic.spots, levels=topic.levels)
        return _read_clauses(topic, last, scope.filled_from(inherited), header)
    statements: list[_Stmt] = []
    for segment in segments:
        statements.extend(_read_clauses(topic, segment, inherited))
    return statements


# --------------------------------------------------------------------------- the drawing side


@dataclass(frozen=True)
class _Source:
    drawing: str  # internal drawing id, upper case
    fact_ref: str
    handle: str
    raw: str
    title: str = ""  # the sheet's title


@dataclass
class _Requirement:
    facet: str
    value: _Value
    scope: _Scope
    modality: str
    clause: str
    sources: list[_Source]
    cells: dict[str, tuple[_Value, list[_Source]]] = field(default_factory=dict)  # environment class → value
    basis: str = ""  # a value derived from a drawing fact through a code table
    rivals: list[str] = field(default_factory=list)  # other values the drawings give this very scope
    grade_class: str = ""  # a rebar grade's sentence: scoped (members or bars named), whole, legend
    legends: list[_Value] = field(default_factory=list)  # symbol legends folded in (Φ为HRB400E级钢筋)


# Sheets of notes written for any project: a requirement found only there may not apply to this one.
_TEMPLATE_SHEET = re.compile(r"危险性较大|危大工程")


def _candidate_title(candidate: Mapping[str, Any]) -> str:
    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
    return _text(source.get("drawing_title") or locator.get("drawing_title") or locator.get("normalized_title")
                 or locator.get("original_title"))


def _title_zones(title: str) -> frozenset[str]:
    """The part a sheet is about (人防区底板配筋图): its notes hold there unless they name another. Only a
    part's name counts; a title's 地下室 or 屋面 names the floor drawn, not the reach of the general notes on it."""

    return frozenset(_ZONE_WORDS[match.group(0)] for match in _ZONE_PATTERN.finditer(title)) & _PART_ZONES


def _handles(candidate: Mapping[str, Any]) -> list[int]:
    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
    numbers: list[int] = []
    for handle in locator.get("handles") or locator.get("paragraph_handles") or [source.get("handle")]:
        try:
            numbers.append(int(_text(handle), 16))
        except ValueError:
            return []
    return numbers


def _follows(before: Sequence[int], first: int) -> bool:
    """Whether a text whose first line has handle ``first`` is the next line after ``before``'s last."""

    if len(before) > 1:
        return first == before[-1] + (-1 if before[0] > before[-1] else 1)
    return abs(first - before[-1]) == 1


def _leads(candidates: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str], str]:
    """(drawing, handle) of a text that goes on from the line before it (且不得小于300mm) → that line's
    last sentence. A paragraph the drawing split there would otherwise lose its subject."""

    lines: dict[str, list[tuple[list[int], str]]] = {}
    for candidate in candidates:
        raw, handles = _candidate_text(candidate), _handles(candidate)
        if raw and handles:
            lines.setdefault(_candidate_place(candidate)[0], []).append((handles, _normalized(raw)))
    leads: dict[tuple[str, str], str] = {}
    for candidate in candidates:
        text, handles = _normalized(_candidate_text(candidate)), _handles(candidate)
        if not handles or not _CONTINUED.match(text):
            continue
        drawing, handle = _candidate_place(candidate)
        before = {line for numbers, line in lines.get(drawing, ()) if line != text and _follows(numbers, handles[0])}
        if len(before) == 1:
            leads[(drawing, handle)] = _sentences(next(iter(before)))[-1]
    return leads


_STRENGTH_LEGEND = re.compile(r"f\s*y\s*v?\s*'?\s*=|强度设计值|N/mm|本表|表中|该表")
_DEFAULT_BARS = re.compile(r"未(?:特别)?(?:注明|说明|标注|注)|其余|其它|其他")


def _grade_class(statement: _Stmt, raw: str) -> str:
    """scoped: the grade bound to members or bars; whole: the project's grades or its default (图中未说明的钢筋为…);
    legend: a symbol or a table note (Φ为HRB400E级钢筋，fy=360N/mm2) saying nothing of where the grade is used."""

    if statement.scope.kinds or statement.scope.roles:
        return "scoped"
    if _DEFAULT_BARS.search(statement.clause):
        return "whole"
    if _STRENGTH_LEGEND.search(raw) or re.match(r"\s*(?:\d+\s*[.、)]\s*)?Φ\s*(?:为|表示|代表)", statement.clause):
        return "legend"
    return "whole"


def _legend_of(legend: _Value, host: _Value) -> bool:
    if host.op == "family":
        return _seismic_suffix(legend.key)
    return legend.key == host.key


def _fold_legends(requirements: list[_Requirement]) -> list[_Requirement]:
    """A legend goes with the sentences stating its grade (仅框架梁…采用带E钢筋 takes Φ为HRB400E级钢筋); a legend
    no sentence states stays an item of its own."""

    hosts = [item for item in requirements if item.grade_class != "legend"]
    kept: list[_Requirement] = []
    for item in requirements:
        if item.grade_class != "legend":
            kept.append(item)
            continue
        matched = [host for host in hosts if _legend_of(item.value, host.value)]
        for host in matched:
            if item.value not in host.legends:
                host.legends.append(item.value)
            host.sources.extend(source for source in item.sources if source not in host.sources)
        if not matched:
            kept.append(item)
    return kept


def _scope_key(scope: _Scope, *, env: bool = True) -> tuple[Any, ...]:
    return (
        scope.kinds, scope.env if env else frozenset(), scope.faces, scope.zones, scope.roles, scope.joint,
        scope.dia, scope.size, scope.seismic, scope.band_text, scope.into,
    )


def _value_key(value: _Value) -> tuple[Any, ...]:
    return (value.kind, value.key, value.op)


def _requirements(topic: _Topic, candidates: Sequence[Mapping[str, Any]]) -> list[_Requirement]:
    merged: dict[tuple[Any, ...], _Requirement] = {}
    seen: set[tuple[str, str, str]] = set()
    leads = _leads(candidates)
    for candidate in candidates:
        raw = _candidate_text(candidate)
        drawing, handle = _candidate_place(candidate)
        if not raw or (drawing, handle, raw) in seen:
            continue
        seen.add((drawing, handle, raw))
        text, lead = _normalized(raw), leads.get((drawing, handle), "")
        if not topic.quick.search(lead + text):
            continue
        scope = candidate.get("scope") if isinstance(candidate.get("scope"), Mapping) else {}
        env = _text(scope.get("environment"))
        title = _candidate_title(candidate)
        inherited = _Scope(
            env=frozenset({env}) if re.fullmatch(r"I{1,3}[ab]?|IV|V", env) else frozenset(), zones=_title_zones(title),
        )
        source = _Source(drawing, _text(candidate.get("ground_fact_ref")), handle, raw, title)
        statements = _read_path(topic, text, inherited)
        if lead:  # what the line before states is its own; only what this line adds to it is kept
            before = {(item.facet, _value_key(item.value)) for item in _read_path(topic, lead, inherited)}
            statements = [item for item in _read_path(topic, lead + text, inherited)
                          if (item.facet, _value_key(item.value)) not in before]
        for statement in statements:
            if statement.modality == "permitted":
                continue
            grade_class = _grade_class(statement, raw) if statement.value.kind == "steel" else ""
            key = (statement.facet, _scope_key(statement.scope), _value_key(statement.value), statement.modality,
                   grade_class)
            requirement = merged.get(key)
            if requirement is None:
                merged[key] = _Requirement(
                    statement.facet, statement.value, statement.scope, statement.modality, statement.clause, [source],
                    grade_class=grade_class,
                )
            elif source not in requirement.sources:
                requirement.sources.append(source)
    requirements = list(merged.values())
    if topic.key == "rebar_grade":
        requirements = _fold_legends(requirements)
    if topic.matrix:
        requirements = _matrices(requirements)
    if topic.key == "seismic_values":
        requirements.extend(_derived_dense(requirements))
    _mark_rivals(requirements)
    _mark_exceptions(requirements)
    return requirements


def _matrices(requirements: list[_Requirement]) -> list[_Requirement]:
    """Cells that differ only by environment class become one requirement (a cover table's row)."""

    groups: dict[tuple[Any, ...], list[_Requirement]] = {}
    rest: list[_Requirement] = []
    for requirement in requirements:
        if len(requirement.scope.env) == 1 and requirement.value.op in ("eq", "min"):
            key = (requirement.facet, _scope_key(requirement.scope, env=False), requirement.modality)
            groups.setdefault(key, []).append(requirement)
        else:
            rest.append(requirement)
    for cells in groups.values():
        envs = {next(iter(cell.scope.env)) for cell in cells}
        if len(envs) < 2:
            rest.extend(cells)
            continue
        first = cells[0]
        table = _Requirement(
            first.facet, first.value, replace(first.scope, env=frozenset(envs)), first.modality, first.clause, [],
        )
        for cell in sorted(cells, key=lambda item: sorted(item.scope.env)):
            env = next(iter(cell.scope.env))
            if env in table.cells:
                table.rivals.append(f"环境类别{env} 另写 {cell.value.shown}")
                continue
            table.cells[env] = (cell.value, cell.sources)
            table.sources.extend(source for source in cell.sources if source not in table.sources)
        rest.append(table)
    return rest


def _grade_items(requirements: Sequence[_Requirement]) -> list[_Requirement]:
    """The drawings' seismic grade of the structure (not of a masonry or ancillary part)."""

    return [
        item for item in requirements
        if item.facet == "抗震等级" and (not item.scope.kinds or item.scope.kinds & {"beam", "column"})
    ]


def _project_grade(candidates: Sequence[Mapping[str, Any]]) -> frozenset[str]:
    values = {item.value.key for item in _grade_items(_requirements(_TOPICS["seismic_values"], candidates))}
    return frozenset(values) if len(values) == 1 else frozenset()


def _derived_dense(requirements: Sequence[_Requirement]) -> list[_Requirement]:
    """The beam-end confinement length the drawing's seismic grade gives (GB 50011 表6.3.3), unless a drawing
    states that length itself."""

    if any(item.facet == "箍筋加密区长度" and item.scope.kinds & {"beam"} for item in requirements):
        return []
    grades = _grade_items(requirements)
    values = {item.value.key for item in grades}
    if len(values) != 1:
        return []
    grade = next(iter(values))
    factor = _BEAM_DENSE.get(grade)
    if factor is None:
        return []
    sources = [source for item in grades for source in item.sources]
    scope = _Scope(kinds=frozenset({"beam"}), words=("框架梁",), roles=frozenset({"stirrup"}),
                   seismic=frozenset({grade}))
    basis = f"图纸写抗震等级{grade}级，GB 50011 表6.3.3 {grade}级框架梁梁端加密区长度取 max({_num(factor)}hb, 500mm)"
    return [
        _Requirement("箍筋加密区长度", _Value("height_ratio", (factor, "hb"), f"{_num(factor)}hb"), scope, "required",
                     basis, list(sources), basis=basis),
        _Requirement("箍筋加密区长度", _Value("mm", 500.0, "≥500mm", "min"), scope, "required", basis, list(sources),
                     basis=basis),
    ]


def _slot(value: _Value) -> Any:
    """What one value fills: two different values in one slot for one scope disagree. Grades, methods, positions,
    support types and rules sit side by side (a drawing lists HPB300 and HRB400E), so they have no slot."""

    if value.kind in ("steel", "methods", "position", "support", "rule"):
        return None
    if value.kind == "keyed":
        return value.kind, value.key[0]
    if value.kind == "atlas":
        return value.kind, value.key[0].split("-")[0]
    return value.kind


def _mark_rivals(requirements: Sequence[_Requirement]) -> None:
    by_scope: dict[tuple[Any, ...], list[_Requirement]] = {}
    for requirement in requirements:
        slot = _slot(requirement.value)
        if not requirement.cells and slot is not None:
            by_scope.setdefault((requirement.facet, _scope_key(requirement.scope), slot), []).append(requirement)
    for group in by_scope.values():
        if len(group) < 2:
            continue
        for requirement in group:
            for other in group:
                if other is not requirement and other.value.key != requirement.value.key:
                    requirement.rivals.append(f"另处写 {other.value.shown}")


_OTHERS = re.compile(r"其[它他余](?:部分|部位|区域|房间)?|除[^,，;；。]{1,16}外")


def _mark_exceptions(requirements: Sequence[_Requirement]) -> None:
    """地下室其它部分为二级 beside 变电所及配电间为一级 on one sheet: the rest holds outside the parts given
    another value there, so a plan sentence about those parts does not answer it."""

    for requirement in requirements:
        if not _OTHERS.search(requirement.clause):
            continue
        sheets = {source.drawing for source in requirement.sources}
        parts = {
            zone for other in requirements
            if other is not requirement and other.facet == requirement.facet
            and other.value.key != requirement.value.key and sheets & {source.drawing for source in other.sources}
            for zone in other.scope.zones & _PART_ZONES if zone not in requirement.scope.zones
        }
        if parts:
            requirement.scope = replace(requirement.scope, excluded=frozenset(parts))


# --------------------------------------------------------------------------- the plan side


@dataclass(frozen=True)
class _Place:
    quote: str
    section_path: str
    section: str
    source: str  # body | figure_text | image_transcript
    paragraph_id: str | None = None
    place: str | None = None
    header: str = ""
    uncertain: bool = False
    heading: str = ""


@dataclass
class _PlanSide:
    statements: list[tuple[_Stmt, _Place]]
    paragraphs: int
    figures: int
    pictures: int
    transcribed: int
    shown: bool

    @property
    def unchecked(self) -> int:
        return self.pictures - self.transcribed

    def scope(self) -> dict[str, Any]:
        found = {"paragraphs": self.paragraphs, "figures": self.figures, "pictures": self.pictures,
                 "pictures_transcribed": self.transcribed}
        if not self.shown and self.pictures:
            found["transcripts"] = "off"
        return found


_HEADING = re.compile(r"\s*(\d+(?:\.\d+){1,3})\s*[^\s,，;；。:：]{2,24}\s*")


def _heading_of(body: str, path: str) -> str | None:
    """A numbered line that continues its own section's number (5.3 → 5.3.2剪力墙钢筋绑扎) heads the paragraphs
    after it even when the document did not style it as a heading."""

    match = _HEADING.fullmatch(body)
    if not match or not path:
        return None
    number = match.group(1)
    return body.strip() if number.startswith(path + ".") else None


def _plan_side(topic: _Topic, parsed: Any, image_reads: Any | None) -> _PlanSide:
    labels = section_labels(parsed)
    statements: list[tuple[_Stmt, _Place]] = []
    paragraphs = 0
    heading, heading_path = "", None
    for paragraph, body, label in _body_rows(parsed):
        paragraphs += 1
        path = _text(paragraph.section_path)
        section = labels.get(path) or label
        if path != heading_path:
            heading, heading_path = "", path
        text = _normalized(body)
        found = _heading_of(text, path)
        if found:  # a numbered line can scope what follows and state a requirement itself (5.2.3.1本工程…均采用…)
            heading = found
        if not topic.quick.search(text):
            continue
        inherited = _scope(f"{section} {heading}", spots=topic.spots, levels=topic.levels)
        earlier: list[str] = []
        for sentence in _sentences(text):
            stripped = sentence.strip()
            if len(stripped) >= 8 and any(seen.endswith(stripped) for seen in earlier):
                continue  # a merged table cell repeated without its row label
            earlier.append(stripped)
            place = _Place(stripped, path, section, "body", _text(paragraph.paragraph_id) or None, heading=heading)
            statements.extend((statement, place) for statement in _read_clauses(topic, sentence, inherited))
    figures = 0
    for figure in getattr(parsed, "figures", None) or ():
        figures += 1
        if figure.kind != "shapes":
            continue
        path = _text(figure.section_path)
        section = labels.get(path, path)
        for number, line in enumerate(figure.texts, start=1):
            text = _normalized(_text(line))
            if text and topic.quick.search(text):
                place = _Place(text, path, section, "figure_text", place=f"t{number}")
                statements.extend((statement, place) for statement in _read_clauses(topic, text, _scope(section)))
    shown = image_reads is not None and _image_switch(image_reads) is None
    places = image_places(parsed)
    pictures = transcribed = 0
    for anchor in unique_images(getattr(parsed, "image_anchors", None) or ()):
        if anchor.status != ELIGIBLE:
            continue
        pictures += 1
        stored = image_reads.transcript(anchor.sha256) if shown else None
        if stored is None:
            continue
        transcribed += 1
        path = _text(anchor.section_path)
        statements.extend(_transcript_statements(
            topic, stored, path, labels.get(path, path), places.get(anchor.image_id) or "方案嵌入图片",
        ))
    return _PlanSide(statements, paragraphs, figures, pictures, transcribed, shown)


_AXIS_CELL = re.compile(r"C\s*[≥>]?\s*\d{2}|P\s*\d{1,2}|[一二三四]级|[ⅠⅡⅢ]级")


def _transcript_statements(topic: _Topic, stored: Any, path: str, section: str, picture: str) -> list[tuple[_Stmt, _Place]]:
    """A table cell is read under its column header, the label cells of its row and the picture's title lines;
    a free-text line is read as a sentence."""

    rows = [[_normalized(_text(cell)) for cell in row] for row in stored.rows]
    unsure = set(stored.uncertain)
    titles = [_normalized(_text(line)) for line in stored.free_text if _text(line)]
    title = " ".join(line for line in titles if topic.quick.search(line))[:80]
    head = 0
    while head < min(3, len(rows)) and not any(re.search(r"\d", cell) for cell in rows[head]):
        head += 1
    if head == len(rows):
        head = 0
    headers = _column_headers(rows[:head])
    found: list[tuple[_Stmt, _Place]] = []
    group = ""
    for number, row in enumerate(rows[head:], start=head + 1):
        if not any(row):
            continue
        quote = " | ".join(cell for cell in row if cell)
        if sum(bool(_AXIS_CELL.fullmatch(cell)) for cell in row) >= 3:
            continue  # C20 | C25 | C30 …: the axis of a table (锚固长度表), not grades the plan uses
        if row[0]:
            group = row[0]
        elif group:
            row = [group, *row[1:]]
        stating = [bool(cell) and bool(topic.read(cell, "")) for cell in row]
        labels = [cell for cell, states in zip(row, stating) if cell and not states]
        for column, cell in enumerate(row, start=1):
            if not cell:
                continue
            header = headers[column - 1] if column <= len(headers) else ""
            context = " | ".join(part for part in (title, section, header, *labels) if part and part != cell)
            inherited = _scope(context, spots=topic.spots, levels=topic.levels)
            statements = _read_clauses(topic, cell, inherited, context)
            if not statements:
                continue
            place = f"r{number}c{column}"
            where = _Place(quote, path, section, "image_transcript", place=f"{picture} {place}", header=header,
                           uncertain=place in unsure)
            found.extend((statement, where) for statement in statements)
    for number, line in enumerate(titles, start=1):
        if topic.quick.search(line):
            where = _Place(line, path, section, "image_transcript", place=f"{picture} t{number}",
                           uncertain=f"t{number}" in unsure)
            found.extend((statement, where) for statement in _read_clauses(topic, line, _scope(section), title))
    return found


# --------------------------------------------------------------------------- alignment


def _under(item: str, group: frozenset[str], parents: Mapping[str, tuple[str, ...]]) -> bool:
    return item in group or any(parent in group for parent in parents.get(item, ()))


def _set_relation(drawn: frozenset[str], said: frozenset[str], parents: Mapping[str, tuple[str, ...]]) -> str:
    if not drawn and not said:
        return "eq"
    if not said:
        return "unstated"
    if not drawn:
        return "narrower"
    inside = all(_under(item, drawn, parents) for item in said)
    around = all(_under(item, said, parents) for item in drawn)
    if inside and around:
        return "eq"
    if inside:
        return "narrower"
    if around:
        return "wider"
    if any(_under(item, drawn, parents) for item in said) or any(_under(item, said, parents) for item in drawn):
        return "overlap"
    return "disjoint"


def _zone_relation(drawn: frozenset[str], said: frozenset[str]) -> str:
    # A drawing naming no zone holds everywhere; the plan's 地上/地下 (often a table's row group) narrows nothing.
    if not drawn:
        return "eq"
    relation = _set_relation(drawn, said, _ZONE_PARENTS)
    if relation == "disjoint" and drawn & _PART_ZONES and said <= {"地下", "地下室"}:
        return "unstated"  # 水池 against the plan's 地下: the plan names no part
    return relation


def _range_relation(drawn: _Range | None, said: _Range | None) -> str:
    if drawn is None and said is None:
        return "eq"
    if said is None:
        return "unstated"
    if drawn is None:
        return "narrower"
    inside, around = said.within(drawn), drawn.within(said)
    if inside and around:
        return "eq"
    if inside:
        return "narrower"
    if around:
        return "wider"
    return "overlap" if said.meets(drawn) else "disjoint"


def _band_relation(drawn: _Scope, said: _Scope) -> str:
    if drawn.band is None and said.band is None:
        return "eq"
    if said.band is None:
        return "unstated"
    if drawn.band is None:
        return "narrower"
    if _band_equal(drawn.band, said.band):
        return "eq"
    if _relation(drawn.band, said.band) == "covers":
        return "narrower"
    if _relation(said.band, drawn.band) == "covers":
        return "wider"
    return "disjoint" if _relation(drawn.band, said.band) == "apart" else "overlap"


_DIM_NAMES = {
    "env": "环境类别", "faces": "迎水或非迎水面", "zones": "部位", "roles": "钢筋类别或位置", "joint": "接头类型",
    "dia": "直径条件", "size": "尺寸或厚度条件", "seismic": "抗震等级条件", "band": "标高段", "into": "锚入部位",
}
# Where the plan names less than the drawing on one of these, it answers part of the requirement only; a
# narrower condition (a joint type, a diameter range, an opening size, a level band) still answers it where it
# applies.
_PARTS = ("kinds", "faces", "zones", "roles", "env")
_TIES = ("exact", "subset", "unbound", "overlap")


def _member_class(kinds: frozenset[str]) -> str:
    """foundation | above | "" (no member named, or members of both)."""

    if not kinds:
        return ""
    if kinds <= _FOUNDATION_KINDS:
        return "foundation"
    return "" if kinds & _FOUNDATION_KINDS else "above"


def _classes_apart(drawn: frozenset[str], said: frozenset[str]) -> bool:
    classes = _member_class(drawn), _member_class(said)
    return all(classes) and classes[0] != classes[1]


def _counterparts(drawn: frozenset[str], said: frozenset[str]) -> bool:
    """Whether members of the two classes share a shape (a raft and a floor slab; not a stair slab)."""

    lower, upper = (drawn, said) if _member_class(drawn) == "foundation" else (said, drawn)
    shapes = frozenset(shape for kind in lower for shape in _COUNTERPARTS.get(kind, ()))
    return bool(shapes) and _set_relation(shapes, upper, _KIND_PARENTS) not in ("disjoint", "narrower")


def _tie(
    drawn: _Scope, said: _Scope, *, matrix: bool, blanket: bool = False,
) -> tuple[str, tuple[str, ...], tuple[str, ...]] | None:
    """exact | subset | unbound | overlap, the qualifiers the plan leaves open and the dimensions where it is
    narrower; None when the two scopes are apart. ``blanket``: the plan naming no member demands it of all."""

    if said.zones & drawn.excluded or _classes_apart(drawn.kinds, said.kinds):
        return None
    relations = {
        "kinds": "eq" if blanket and not said.kinds else _set_relation(drawn.kinds, said.kinds, _KIND_PARENTS),
        "faces": _set_relation(drawn.faces, said.faces, {}),
        "zones": _zone_relation(drawn.zones, said.zones),
        "roles": _set_relation(drawn.roles, said.roles, _ROLE_PARENTS),
        "joint": _set_relation(drawn.joint, said.joint, _METHOD_PARENTS),
        "dia": _range_relation(drawn.dia, said.dia),
        "size": _range_relation(drawn.size, said.size),
        # A plan sentence naming no grade holds at the project's grade, whatever the drawing's condition.
        "seismic": _set_relation(drawn.seismic, said.seismic, {}) if said.seismic else "eq",
        "band": _band_relation(drawn, said),
        # Only a different anchoring target on both sides parts them; one side naming none says nothing.
        "into": _set_relation(drawn.into, said.into, _INTO_PARENTS) if drawn.into and said.into else "eq",
    }
    if not matrix:
        relations["env"] = _set_relation(drawn.env, said.env, {})
    if "disjoint" in relations.values():
        return None
    narrower = tuple(dim for dim, relation in relations.items() if relation == "narrower")
    if "overlap" in relations.values():
        return "overlap", (), narrower
    if relations["kinds"] == "unstated":
        return "unbound", (), narrower
    unstated = tuple(dim for dim, relation in relations.items() if relation == "unstated")
    return ("subset" if any(dim in _PARTS for dim in narrower) else "exact"), unstated, narrower


# --------------------------------------------------------------------------- values compared


def _ancestors(token: str) -> tuple[str, ...]:
    return _METHOD_PARENTS.get(token, ())


def _method_relation(drawn: str, said: str) -> str:
    """same (the plan's method is the drawing's or a kind of it) | general | sibling | other."""

    if said == drawn or drawn in _ancestors(said):
        return "same"
    if said in _ancestors(drawn):
        return "general"
    shared = set(_ancestors(drawn)) & set(_ancestors(said))
    # A coupler is a product of its own (直螺纹 is no 冷挤压 sleeve); two butt or arc welds may be one joint
    # under two names (等强对接焊 is what a flash or electroslag butt weld is meant to be).
    return "sibling" if shared - {"weld", "mechanical"} else "other"


def _compare_methods(drawn: _Value, said: _Value, drawn_modality: str, said_modality: str) -> tuple[str, str] | None:
    required = drawn.key
    relations = [max((_method_relation(item, token) for item in required),
                     key=("other", "sibling", "general", "same").index) for token in said.key]
    hits = [relation in ("same", "general") for relation in relations]
    if drawn_modality in ("prohibited", "avoid"):
        if not any(hits):
            return None
        if said_modality in ("prohibited", "avoid"):
            return "same", ""
        return "different", f"图纸{_MODALITY_NAMES[drawn_modality]}{drawn.shown}，方案{_MODALITY_NAMES[said_modality]}{said.shown}"
    if said_modality in ("prohibited", "avoid"):
        if any(hits):
            return "different", f"方案{_MODALITY_NAMES[said_modality]}{said.shown}，图纸要求{drawn.shown}"
        return None
    if all(relation == "same" for relation in relations):
        return "same", ""
    if all(hits):  # 焊接接头 for 等强对接焊: a lap weld would satisfy the plan and not the drawing
        return "unclear", f"方案写法更笼统（图纸 {drawn.shown}，方案 {said.shown}）"
    if "sibling" in relations:
        return "unclear", f"同属一类做法但具体工艺不同（图纸 {drawn.shown}，方案 {said.shown}）"
    return "different", ""


def _compare_numbers(drawn: _Value, said: _Value) -> str | None:
    a, b = float(drawn.key), float(said.key)
    if drawn.op == "add" or said.op == "add":  # an increment answers an increment only
        if drawn.op != said.op:
            return None
        return "same" if abs(a - b) <= TOLERANCE else "different"
    if drawn.op == "min":
        if said.op == "max":
            return "unclear"
        return "same" if b >= a - TOLERANCE else "different"
    if drawn.op == "max":
        if said.op == "min":
            return "unclear"
        return "same" if b <= a + TOLERANCE else "different"
    if said.op in ("min", "max") or abs(a - b) <= TOLERANCE:
        return "same" if abs(a - b) <= TOLERANCE else "different"
    return "different"


def _ratio_family(base: str) -> str:
    return "lap" if base.startswith("ll") else "anchor"


def _compare(drawn: _Value, said: _Value, drawn_modality: str, said_modality: str) -> tuple[str, str] | None:
    """same | different | unclear with a reason; None when the plan's value does not answer this one."""

    if drawn.kind == "methods" and said.kind == "methods":
        return _compare_methods(drawn, said, drawn_modality, said_modality)
    if drawn.kind != said.kind:  # another part of the same requirement (0.7ll and ≥300mm), not an answer to it
        return None
    kind = drawn.kind
    if kind in ("mm", "times_d", "percent", "spacing"):
        outcome = _compare_numbers(drawn, said)
        return None if outcome is None else (outcome, "")
    if kind == "ratio":
        (factor, base), (other_factor, other_base) = drawn.key, said.key
        if _ratio_family(base) != _ratio_family(other_base):
            return "unclear", f"基准不同（图纸 {drawn.shown}，方案 {said.shown}）"
        if abs(factor - other_factor) > TOLERANCE:
            return "different", ""
        return "same", "" if base == other_base else f"基准写法不同（{base}／{other_base}）"
    if kind == "atlas":
        (series, year, _page), (other_series, other_year, _other_page) = drawn.key, said.key
        if series.split("-")[0] != other_series.split("-")[0]:
            return None
        if "-" in series and "-" in other_series and series != other_series:
            return None
        if year and other_year and year != other_year:
            return "different", f"图集版本不同（{drawn.shown}／{said.shown}）"
        return "same", ""
    if kind == "height_ratio":
        (factor, base), (other_factor, other_base) = drawn.key, said.key
        if base != other_base:
            return "unclear", f"基准不同（图纸 {drawn.shown}，方案 {said.shown}）"
        return ("same" if abs(factor - other_factor) <= TOLERANCE else "different"), ""
    if kind == "keyed":
        if drawn.key[0] != said.key[0]:
            return None
        outcome = _compare_numbers(replace(drawn, key=drawn.key[1]), replace(said, key=said.key[1]))
        return None if outcome is None else (outcome, "")
    if kind == "splice_grade":
        if drawn.key[0] != said.key[0]:
            return "unclear", f"接头等级分级体系不同（图纸 {drawn.shown}，方案 {said.shown}）"
        return ("same" if drawn.key == said.key else "different"), ""
    if kind == "count_dia":
        (count, dia), (other_count, other_dia) = drawn.key, said.key
        if said.op == "min" and other_count == count and dia >= other_dia:
            return "unclear", f"方案只写下限（{said.shown}），图纸为 {drawn.shown}"
        return ("same" if (count, dia) == (other_count, other_dia) else "different"), ""
    if kind == "support":
        if said.key <= drawn.key:
            return "same", ""
        return ("unclear", f"支撑形式不同（图纸 {drawn.shown}，方案 {said.shown}）") if said.key & drawn.key else ("different", "")
    if kind == "bar_dia":
        return ("same" if said.key <= drawn.key or drawn.key <= said.key else "different"), ""
    if kind == "steel":
        return _compare_steel(drawn, said)
    if kind == "position":
        return _compare_positions(drawn, said)
    return ("same" if drawn.key == said.key else "different"), ""


def _compare_positions(drawn: _Value, said: _Value) -> tuple[str, str] | None:
    """Joint positions are midspan or support: 不在跨中 and 在支座 say the same thing."""

    if drawn.op == said.op:
        if drawn.key == said.key:
            return "same", ""
        return ("different", "") if drawn.op == "eq" else None
    banned, placed = (drawn, said) if drawn.op == "not" else (said, drawn)
    if banned.key == placed.key:
        return "different", ""
    return ("same", "") if {banned.key, placed.key} <= {"midspan", "support"} else None


def _steel_base(token: str) -> str:
    return re.sub(r"[EH]?B?$", "", token)


_STEEL_OLD_ALSO = {"HPB300": ("HPB235",), "HRB400": ("RRB400",)}  # what else an old class name (I级, III级) covered


def _seismic_suffix(token: str) -> bool:
    return bool(re.search(r"\d{3}E", token))


def _compare_family(drawn: _Value, said: _Value) -> tuple[str, str] | None:
    """带E names the suffix only: any grade carrying it answers it, a grade without it does not."""

    if drawn.op == said.op:
        return "same", ""
    if drawn.op == "family":
        if said.op == "old":
            return "unclear", f"方案用旧称 {said.shown}，看不出是否带E"
        return ("same", "") if _seismic_suffix(said.key) else ("different", "不带E")
    return ("same", "方案只写“带E”，没写牌号") if _seismic_suffix(drawn.key) else None


def _compare_steel(drawn: _Value, said: _Value) -> tuple[str, str] | None:
    if "family" in (drawn.op, said.op):
        return _compare_family(drawn, said)
    if drawn.key == said.key:
        return "same", "方案用旧称" if said.op == "old" else ""
    if said.op == "old":
        base = _steel_base(drawn.key)
        if base == said.key or base in _STEEL_OLD_ALSO.get(said.key, ()):
            return "unclear", f"方案用旧称 {said.shown}，对不出具体牌号"
        return None
    if _steel_base(drawn.key) == _steel_base(said.key):
        return "different", f"牌号后缀不同（图纸 {drawn.key}，方案 {said.key}）"
    return None


# --------------------------------------------------------------------------- verdicts


@dataclass
class _Pair:
    said: _Stmt
    place: _Place
    tie: str
    verdict: str
    note: str
    narrower: tuple[str, ...]
    rank: int = 0  # how loosely the plan sentence is put (qualifiers left open, 宜/优先); the firmest leads
    open: int = 0  # the drawing's qualifiers this plan sentence leaves unstated
    default: bool = False  # a plan default unlike the drawing's value: heard only where nothing else answers
    band: str = ""  # stated_different on the band both sides write (直径>22mm)
    only: tuple[str, ...] = ()  # plan_covers_subset by environment class: the classes whose value the plan's is


@dataclass
class _Judged:
    requirement: _Requirement
    verdict: str
    note: str
    pairs: list[_Pair]
    if_applicable: str = ""  # check_applicability: the verdict should the requirement apply
    others: list[tuple[_Stmt, _Place]] = field(default_factory=list)  # the other member class's, not compared


# Properties a plan may demand of all at once: of every bar (实测性能) or of a whole region (防水等级, set for the
# underground and raised for some rooms), covering the members and the parts given that same value.
_BLANKET_FACETS = frozenset({"抗震钢筋实测性能", "防水等级"})
# 本工程钢筋均采用HRB400E names one grade for every bar; 本工程钢筋采用HRB400E、HPB300 lists grades, binding none.
_BLANKET_SAID = re.compile(r"本工程|本项目|全部|所有|一律|均(?:采用|使用|为)")


def _one_grade(clause: str) -> bool:
    return len(_read_rebar_grade(clause, "")) == 1


def _pair(requirement: _Requirement, said: _Stmt, place: _Place) -> _Pair | None:
    blanket = requirement.facet in _BLANKET_FACETS or (
        requirement.value.kind == "steel" and bool(_BLANKET_SAID.search(said.clause)) and _one_grade(said.clause)
    )
    tied = _tie(requirement.scope, said.scope, matrix=bool(requirement.cells), blanket=blanket)
    if tied is None:
        return None
    if (requirement.value.kind == "steel" and not blanket and tied[0] == "exact" and requirement.scope.roles
            and not said.scope.roles and not said.scope.kinds):  # 箍筋采用HPB300 against HPB300钢筋末端作弯钩
        tied = ("unbound", (), tied[2])
    pair = _paired(requirement, said, place, *tied)
    if pair is not None:
        pair.open = len(tied[1])
        pair.rank = pair.open + (said.modality == "preferred")
    return pair


def _paired(
    requirement: _Requirement, said: _Stmt, place: _Place, tie: str, unstated: tuple[str, ...],
    narrower: tuple[str, ...],
) -> _Pair | None:
    if requirement.cells:
        return _matrix_pair(requirement, said, place, tie, unstated, narrower)
    compared = _compare(requirement.value, said.value, requirement.modality, said.modality)
    if compared is None:
        return None
    outcome, why = compared
    if said.fallback and outcome != "same":
        return _default_pair(said, place, tie, outcome, why, unstated, narrower)
    if outcome == "same" and tie == "exact":
        # A default (设计未注明时…) yields to the drawing; its own conditions neither narrow nor widen what is drawn.
        added = [dim for dim in narrower if dim in _CONDITIONS and not said.fallback]
        if added:  # 纵筋直径≥18时采用直螺纹 against 纵筋采用机械连接: what the plan does outside it is open
            shown = _conditions_shown(said.scope, added)
            return _Pair(said, place, tie, NEEDS_REVIEW, f"方案另设条件（{shown}），图纸此条没有这个条件", narrower)
        blanket = None if said.fallback else _BLANKET_WORDS.search(said.clause)
        widened = [dim for dim in unstated if dim in _CONDITIONS]
        if blanket and widened:
            shown = _conditions_shown(requirement.scope, widened)
            return _Pair(said, place, tie, NEEDS_REVIEW, f"方案“{blanket.group(0)}”不分条件，图纸此条只对{shown}", narrower)
        parts = "、".join(sorted(requirement.scope.zones & _PART_ZONES))
        if "zones" in unstated and parts and requirement.facet not in _BLANKET_FACETS:
            note = f"方案写了 {said.value.shown}，但没写到{parts}（方案写的是“{said.scope.shown()}”）"
            return _Pair(said, place, tie, PLAN_SCOPE_UNBOUND, note, narrower)
        if narrower:
            why = _join(why, "方案只对" + "、".join(_DIM_NAMES.get(dim, dim) for dim in narrower) + "的一部分写了")
    band = _band_against(requirement, said, tie, unstated) if outcome == "different" else None
    if band:  # 梁主筋d≥16采用直螺纹 against d>22宜冷挤压或焊接: the plan's rule decides the drawing's band too
        note = f"方案对{said.scope.shown()}写 {_said_shown(said)}，含图纸{band}段，两边不同"
        return _Pair(said, place, tie, STATED_DIFFERENT, note, narrower, band=band)
    soft = requirement.modality in ("preferred", "avoid") or said.modality == "preferred"
    if tie == "overlap":
        return _Pair(said, place, tie, NEEDS_REVIEW, "适用范围只部分重叠", narrower)
    if tie == "unbound":  # a general rule with another value does not answer this member; kept as context only
        if outcome == "same":
            return _Pair(said, place, tie, PLAN_SCOPE_UNBOUND, _join(_UNBOUND_NOTE, why), narrower)
        if outcome == "different" and requirement.value.kind == "steel":  # HRB400 in a material list for HRB400E
            note = f"方案只泛写 {said.value.shown}，没写{requirement.scope.shown()}用 {requirement.value.shown}"
            return _Pair(said, place, tie, PLAN_SCOPE_UNBOUND, note, narrower)
        return _Pair(said, place, tie, NOT_MENTIONED, _GENERAL_ONLY, narrower)
    if outcome == "same":
        verdict = STATED_SAME if tie == "exact" else PLAN_COVERS_SUBSET
        return _Pair(said, place, tie, verdict, why, narrower)
    if outcome == "different" and not soft and not unstated:
        return _Pair(said, place, tie, STATED_DIFFERENT, why, narrower)
    if outcome == "different" and unstated and "kinds" in narrower:
        return None  # a narrower member without the drawing's qualifier (楼梯板 vs 迎水面): another context
    if outcome == "different" and unstated and not requirement.rivals and all(dim in _HELD_UNDER for dim in unstated):
        # with rivals the condition is likely misread (an exception room outside the vocabulary): left for review
        note = (f"方案统一写 {_said_shown(said)}，没区分图纸{_missed(requirement.scope, unstated)}的"
                f" {_shown_requirement(requirement)}")
        return _Pair(said, place, tie, PLAN_SCOPE_UNBOUND, note, narrower)
    if outcome == "different" and unstated:
        open_dims = "、".join(_DIM_NAMES.get(dim, dim) for dim in unstated)
        return _Pair(said, place, tie, NEEDS_REVIEW, f"方案未写{open_dims}，取值不同", narrower)
    if outcome == "different":
        return _Pair(said, place, tie, NEEDS_REVIEW, why or "图纸或方案为“宜/优先”，做法不同", narrower)
    return _Pair(said, place, tie, NEEDS_REVIEW, why, narrower)


def _default_pair(
    said: _Stmt, place: _Place, tie: str, outcome: str, why: str, unstated: tuple[str, ...], narrower: tuple[str, ...],
) -> _Pair | None:
    """A plan default (设计未注明时…) unlike the drawing's value: the drawing's value overrides it, so no conflict;
    but the plan is not silent either."""

    if outcome == "different" and unstated and "kinds" in narrower:
        return None  # another member's default
    if tie == "unbound":
        return _Pair(said, place, tie, NOT_MENTIONED, _GENERAL_ONLY, narrower, default=True)
    if outcome == "different" and unstated:
        why = _join(why, f"方案未写{'、'.join(_DIM_NAMES.get(dim, dim) for dim in unstated)}")
    return _Pair(said, place, tie, NEEDS_REVIEW, why, narrower, default=True)


_GENERAL_ONLY = "方案只有泛写（没写用于哪类构件或部位）且取值不同"
_UNBOUND_NOTE = "方案没写用于哪类构件或部位"
# Conditions a value holds under; the seismic grade is left out, plan sentences for other grades being dropped.
_CONDITIONS = ("dia", "size", "band")
_BLANKET_WORDS = re.compile(r"一律|全部|所有|均(?=采用|使用|为|按|应|须|设|用)")


# What a drawing value may hold under that one plan value for all leaves out: a part or room, a face, an
# environment class, a diameter or size band, a level band.
_HELD_UNDER = ("zones", "faces", "env", "dia", "size", "band")


def _missed(scope: _Scope, dims: Sequence[str]) -> str:
    shown = {
        "zones": "、".join(sorted(scope.zones & _PART_ZONES) or sorted(scope.zones)),
        "faces": "、".join(_FACE_NAMES[face] for face in sorted(scope.faces)),
        "env": "环境类别" + "/".join(sorted(scope.env)) if scope.env else "",
        "dia": "直径" + scope.dia.shown("mm") if scope.dia else "",
        "size": "尺寸" + scope.size.shown("mm") if scope.size else "",
        "band": scope.band_text,
    }
    return "、".join(shown[dim] for dim in dims if shown.get(dim))


def _said_shown(said: _Stmt) -> str:
    if said.value.kind == "methods" and said.modality != "required":
        return f"{_MODALITY_NAMES[said.modality]}{said.value.shown}"
    return said.value.shown


def _common(first: _Range, second: _Range) -> _Range:
    lows = [(item.low, item.low_open) for item in (first, second) if item.low is not None]
    highs = [(item.high, item.high_open) for item in (first, second) if item.high is not None]
    low = max(lows, default=(None, False))
    high = min(highs, key=lambda item: (item[0], not item[1]), default=(None, False))
    return _Range(low[0], low[1], high[0], high[1])


def _band_against(requirement: _Requirement, said: _Stmt, tie: str, unstated: tuple[str, ...]) -> str:
    """The band (直径>22mm) where a firm plan rule over a band of its own meets the drawing's band with another
    value, the scopes otherwise aligned; empty when there is none."""

    if said.modality != "required" or said.fallback or requirement.cells:
        return ""
    for dim, label in (("dia", "直径"), ("size", "尺寸")):
        drawn, plan = getattr(requirement.scope, dim), getattr(said.scope, dim)
        if drawn is None or plan is None or not drawn.meets(plan):
            continue
        if tie == "overlap":
            again = _tie(replace(requirement.scope, **{dim: None}), replace(said.scope, **{dim: None}), matrix=False)
            tie, unstated = (again[0], again[1]) if again else ("", ())
        if tie in ("exact", "subset") and not unstated:
            return label + _common(drawn, plan).shown("mm")
    return ""


def _conditions_shown(scope: _Scope, dims: Sequence[str]) -> str:
    shown = {"dia": "直径" + scope.dia.shown("mm") if scope.dia else "",
             "size": "尺寸" + scope.size.shown("mm") if scope.size else "", "band": scope.band_text}
    return "、".join(shown[dim] for dim in dims if shown[dim]) or "、".join(_DIM_NAMES[dim] for dim in dims)


def _matrix_pair(
    requirement: _Requirement, said: _Stmt, place: _Place, tie: str, unstated: tuple[str, ...],
    narrower: tuple[str, ...],
) -> _Pair | None:
    if tie in ("overlap", "unbound"):
        verdict = NEEDS_REVIEW if tie == "overlap" else PLAN_SCOPE_UNBOUND
        matches = [env for env, (value, _sources) in requirement.cells.items()
                   if (_compare(value, said.value, requirement.modality, said.modality) or ("",))[0] == "same"]
        if tie == "unbound" and not matches:
            return _Pair(said, place, tie, NOT_MENTIONED, _GENERAL_ONLY, narrower)
        note = "适用范围只部分重叠" if tie == "overlap" else _UNBOUND_NOTE
        return _Pair(said, place, tie, verdict, note, narrower)
    envs = said.scope.env
    if envs:
        cells = {env: cell for env, cell in requirement.cells.items() if env in envs}
        if not cells:
            return None
        outcomes = {env: (_compare(value, said.value, requirement.modality, said.modality) or ("unclear", ""))[0]
                    for env, (value, _sources) in cells.items()}
        if all(outcome == "same" for outcome in outcomes.values()):
            whole = tie == "exact" and len(cells) == len(requirement.cells)
            label = "、".join(sorted(cells))
            return _Pair(said, place, tie, STATED_SAME if whole else PLAN_COVERS_SUBSET,
                         "" if whole else f"方案只写了环境类别 {label}", narrower, only=() if whole else tuple(sorted(cells)))
        if any(outcome == "different" for outcome in outcomes.values()):
            if said.fallback:
                return _Pair(said, place, tie, NEEDS_REVIEW, "取值不同", narrower, default=True)
            if unstated:
                open_dims = "、".join(_DIM_NAMES.get(dim, dim) for dim in unstated)
                return _Pair(said, place, tie, NEEDS_REVIEW, f"方案未写{open_dims}，取值不同", narrower)
            return _Pair(said, place, tie, STATED_DIFFERENT, "", narrower)
        return _Pair(said, place, tie, NEEDS_REVIEW, "写法不同", narrower)
    matches = [env for env, (value, _sources) in requirement.cells.items()
               if (_compare(value, said.value, requirement.modality, said.modality) or ("",))[0] == "same"]
    if not matches:
        return _Pair(said, place, tie, NEEDS_REVIEW, f"方案未分环境类别，写 {said.value.shown}，与各类别取值都不同", narrower)
    if len(matches) == len(requirement.cells):
        return _Pair(said, place, tie, STATED_SAME if tie == "exact" else PLAN_COVERS_SUBSET, "", narrower)
    table = "，".join(f"{env} {value.shown}" for env, (value, _sources) in sorted(requirement.cells.items()))
    return _Pair(
        said, place, tie, PLAN_COVERS_SUBSET,
        f"方案未分环境类别，只写了 {said.value.shown}，只对应图纸环境类别 {'、'.join(sorted(matches))} 的取值"
        f"（图纸按环境类别为 {table}），须按所处环境类别确认", narrower, only=tuple(sorted(matches)),
    )


def _covered(requirement: _Requirement, pairs: Sequence[_Pair]) -> bool:
    """Whether plan statements each naming part of the requirement's members together name all of them."""

    if not requirement.scope.kinds or requirement.cells:
        return False
    named: set[str] = set()
    for pair in pairs:
        if pair.verdict == PLAN_COVERS_SUBSET and pair.narrower == ("kinds",):
            named |= pair.said.scope.kinds
    return all(kind in named for kind in requirement.scope.kinds)


_WHOLE_PROJECT = re.compile(r"本工程|本项目|全部|所有")
_NAMES = {
    STATED_DIFFERENT: "写法不同", PLAN_COVERS_SUBSET: "只覆盖部分", PLAN_SCOPE_UNBOUND: "作用域未绑定",
    NOT_MENTIONED: "方案未写", NEEDS_REVIEW: "需复核", CHECK_APPLICABILITY: "需确认是否适用", STATED_SAME: "一致",
    NOT_APPLICABLE: "按工程事实不适用",
}


@dataclass(frozen=True)
class _Facts:
    """What the extractors wrote of the project, to test a drawing condition against: slab thickness by group
    (raft: foundation slabs, slab: floor slabs) as (thinnest, thickest, count, thickest's mark), and the seismic
    grade the drawings give."""

    thickness: Mapping[str, tuple[float, float, int, str]] = field(default_factory=dict)
    grade: frozenset[str] = frozenset()


_SLAB_GROUPS = {"raft": frozenset({"raft", "foundation"}),
                "slab": frozenset({"slab", "top_slab", "floor_slab", "roof_slab"})}
_GROUP_NAMES = {"raft": "底板", "slab": "楼板"}


def _thickness_mm(value: Any) -> float | None:
    if isinstance(value, Mapping):
        value = value.get("value") if value.get("value") is not None else value.get("high")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return float(value)


def _slab_thickness(index: Any, scope: Any) -> dict[str, tuple[float, float, int, str]]:
    found: dict[str, list[tuple[float, str]]] = {}
    for fact_kind in (SLAB_INSTANCE_KIND, SLAB_PANEL_KIND):
        for record in _latest_facts(index, fact_kind, scope):
            value = _record_value(record)
            thickness = _thickness_mm(value.get("thickness_mm"))
            kind = value.get("slab_kind") or value.get("classification")
            kind = _text(kind.get("value") if isinstance(kind, Mapping) else kind)
            if value.get("retired") or thickness is None:
                continue
            if kind in _FOUNDATION_SLABS:
                group = "raft"
            elif fact_kind == SLAB_INSTANCE_KIND or kind == "slab":
                group = "slab"
            else:  # a void or an unresolved panel
                continue
            mark = value.get("mark")
            found.setdefault(group, []).append((thickness, _text(mark.get("value") if isinstance(mark, Mapping) else mark)))
    return {
        group: (min(item[0] for item in items), max(item[0] for item in items), len(items),
                max(items, key=lambda item: (item[0], bool(item[1])))[1])
        for group, items in found.items()
    }


def _not_applicable(requirement: _Requirement, topic: _Topic, facts: _Facts | None) -> str:
    """Why the drawing's condition does not hold by the extracted facts (厚度大于1.5m的底板 where every extracted
    raft is thinner, a detail for 一级 where the drawings give another grade); empty when it may hold or cannot
    be told."""

    if facts is None:
        return ""
    scope = requirement.scope
    if facts.grade and scope.seismic and not facts.grade & scope.seismic:
        return (f"图纸此条只对抗震等级{'、'.join(sorted(scope.seismic))}级；图纸写本工程抗震等级"
                f"{'、'.join(sorted(facts.grade))}级，按此不适用")
    if scope.size is None or topic.size_label != "厚度" or not scope.kinds:
        return ""
    group = next((name for name, kinds in _SLAB_GROUPS.items() if scope.kinds <= kinds), "")
    known = facts.thickness.get(group)
    if not known or _Range(known[0], False, known[1], False).meets(scope.size):
        return ""
    thinnest, thickest, count, mark = known
    name = _GROUP_NAMES[group]
    extent = f"{_num(thinnest)}~{_num(thickest)}mm" if thinnest != thickest else f"{_num(thickest)}mm"
    return (f"图纸此条只对厚度{scope.size.shown('mm')}的{'、'.join(scope.words) or name}；已提取的{name} {count} 块厚 {extent}"
            f"{f'（最厚为 {mark}）' if mark else ''}，按此不适用；另有超出的{name}时再核")


def _template_only(requirement: _Requirement) -> str:
    """The template sheet's title when every source of the requirement is on one (危大工程专项设计说明)."""

    titles = sorted({source.title for source in requirement.sources})
    return titles[0] if titles and all(_TEMPLATE_SHEET.search(title) for title in titles) else ""


def _pairs_of(requirement: _Requirement, plan: _PlanSide, grade: frozenset[str] = frozenset()) -> list[_Pair]:
    """The plan statements answering the requirement. ``grade``: the project's seismic grade from the drawings;
    plan sentences for other grades (a detail's 一级 case) do not apply. A grade bound to members is answered by
    a material list, a rule naming the grade or a statement naming members, never by a reference table row."""

    if requirement.value.kind == "steel" and requirement.grade_class != "scoped":
        return []
    pairs = [
        pair for statement, place in plan.statements
        if statement.facet == requirement.facet
        and not (grade and statement.scope.seismic and not grade & statement.scope.seismic)
        and (requirement.value.kind != "steel" or statement.scope.kinds or statement.scope.roles
             or _steel_tier(statement, place) in ("list", "use"))
        for pair in [_pair(requirement, statement, place)] if pair is not None
    ]
    pairs.sort(key=lambda pair: (VERDICTS.index(pair.verdict), pair.rank, _TIES.index(pair.tie)))
    return pairs


def _others(requirement: _Requirement, plan: _PlanSide, grade: frozenset[str] = frozenset()) -> list[tuple[_Stmt, _Place]]:
    """Plan statements of the requirement's facet that would answer it but for their members being of the other
    class (a raft's joints against a floor slab's): shown as not compared, never judged against it."""

    drawn = replace(requirement.scope, kinds=frozenset())
    found: list[tuple[_Stmt, _Place]] = []
    for statement, place in plan.statements:
        if (statement.facet == requirement.facet and _classes_apart(requirement.scope.kinds, statement.scope.kinds)
                and _counterparts(requirement.scope.kinds, statement.scope.kinds)
                and not (grade and statement.scope.seismic and not grade & statement.scope.seismic)
                and _tie(drawn, replace(statement.scope, kinds=frozenset()), matrix=bool(requirement.cells)) is not None
                and all(statement.clause != other.clause for other, _place in found)):
            found.append((statement, place))
    return found[:OTHERS_MAX]


def _echoes(requirements: Sequence[_Requirement], paired: Sequence[Sequence[_Pair]]) -> list[frozenset[int]]:
    """For each requirement, the plan statements (by id) answering another requirement of another scope word for
    word. One of the same scope is a rival: the drawings disagree and the plan sentence bears on both."""

    owners: dict[int, set[int]] = {}
    for number, pairs in enumerate(paired):
        for pair in pairs:
            if (pair.verdict == STATED_SAME and pair.tie == "exact" and not pair.narrower
                    and pair.said.scope.kinds == requirements[number].scope.kinds):
                owners.setdefault(id(pair.said), set()).add(number)
    slots = [(requirement.facet, _scope_key(requirement.scope)) for requirement in requirements]
    return [
        frozenset(key for key, numbers in owners.items() if any(slots[other] != slots[number] for other in numbers))
        for number in range(len(paired))
    ]


def _judge(
    requirement: _Requirement, plan: _PlanSide, topic: _Topic, pairs: list[_Pair],
    echoes: frozenset[int] = frozenset(), facts: _Facts | None = None,
) -> _Judged:
    blocked = _not_applicable(requirement, topic, facts)
    if blocked:
        return _Judged(requirement, NOT_APPLICABLE, blocked, [])
    judged = _judged(requirement, plan, topic, pairs, echoes)
    template = _template_only(requirement)
    if template:
        note = f"通用说明（《{template}》），需确认本工程是否有此构件或工况；适用时为“{_NAMES[judged.verdict]}”"
        return _Judged(requirement, CHECK_APPLICABILITY, _join(note, judged.note), judged.pairs, judged.verdict)
    return judged


def _judged(
    requirement: _Requirement, plan: _PlanSide, topic: _Topic, pairs: list[_Pair], echoes: frozenset[int],
) -> _Judged:
    titled = frozenset.intersection(*(_title_zones(source.title) for source in requirement.sources)) \
        if requirement.sources else frozenset()
    if (topic.scoped and replace(requirement.scope, zones=requirement.scope.zones - titled) == _Scope()
            and not any(_WHOLE_PROJECT.search(source.raw) for source in requirement.sources)):
        where = "、".join(sorted(requirement.scope.zones & titled))
        said = f"图纸此条只有图名点到{where}，没写用于哪类构件" if where else "图纸此条没写用于哪类构件或部位"
        return _Judged(requirement, NEEDS_REVIEW, f"{said}（多为详图标注），无法与方案对齐；按图号看原图", [])
    if requirement.value.kind == "steel" and requirement.grade_class == "legend":
        note = (f"图纸只在符号约定或表注里写了 {requirement.value.shown}（{requirement.clause[:40]}），没写用于哪些构件"
                "或部位；按原图核对配筋图用没用到、用在哪里，不与方案材料表直接比")
        return _Judged(requirement, NEEDS_REVIEW, note, [])
    if requirement.value.kind == "steel" and requirement.grade_class != "scoped":
        return _judge_steel(requirement, plan)
    judged = _verdict(requirement, plan, pairs, echoes)
    pairs.sort(key=lambda pair: (pair.verdict != judged.verdict, VERDICTS.index(pair.verdict), pair.rank,
                                 _TIES.index(pair.tie)))
    return judged


# Where a grade is named decides what it says: a material list is the plan's answer to which bars are used, a
# processing or acceptance rule only shows the plan expects that grade, a reference table row (锚固长度表) neither.
_STEEL_USE = re.compile(r"弯钩|弯折|弯弧|弯曲|冷拉|调直|加工|下料|末端|采用|选用|使用|进场|复试|复验|焊接|连接|区分")


def _steel_tier(statement: _Stmt, place: _Place) -> str:
    if _MATERIAL_LIST.search(place.quote) and len(place.quote) <= 80:
        return "list"
    if _STEEL_USE.search(statement.clause):
        return "use"
    if place.source == "image_transcript" and "|" in place.quote:
        return "table"
    return "other"


def _judge_steel(requirement: _Requirement, plan: _PlanSide) -> _Judged:
    listed: list[tuple[_Stmt, _Place]] = []
    named: list[tuple[_Stmt, _Place, str, tuple[str, str]]] = []
    for statement, place in plan.statements:
        if statement.facet != requirement.facet:
            continue
        tier = _steel_tier(statement, place)
        if tier == "list":
            listed.append((statement, place))
        compared = _compare_steel(requirement.value, statement.value)
        if compared is not None and tier != "other":
            named.append((statement, place, tier, compared))

    def pairs(tiers: tuple[str, ...], outcome: str, verdict: str) -> list[_Pair]:
        return [_Pair(statement, place, "exact", verdict, why, ()) for statement, place, tier, (found, why) in named
                if tier in tiers and found == outcome]

    if listed:
        same = pairs(("list",), "same", STATED_SAME)
        if same:
            return _Judged(requirement, STATED_SAME, _join("方案材料表列了此牌号", same[0].note), same)
        different = pairs(("list",), "different", STATED_DIFFERENT)
        if different:
            note = f"图纸 {requirement.value.shown}；方案材料表写 {different[0].said.value.shown}；{different[0].note}"
            return _Judged(requirement, STATED_DIFFERENT, note, different)
        names = "、".join(dict.fromkeys(statement.value.key for statement, _place in listed))
        note = f"方案材料表只列 {names}，没有 {requirement.value.shown}"
        aside = [_Pair(statement, place, "exact", NOT_MENTIONED, why, ()) for statement, place, tier, (_f, why) in named
                 if tier != "list"]
        aside.sort(key=lambda pair: pair.said.value.op == "old")
        if aside:
            where = "加工或验收规定" if any(tier == "use" for *_rest, tier, _c in named) else "参考表"
            note += f"；{where}里提到 {aside[0].said.value.shown}"
        return _Judged(requirement, NOT_MENTIONED, note, aside[:4])
    used = pairs(("use",), "same", STATED_SAME)
    if used:
        return _Judged(requirement, STATED_SAME, _join("方案没有材料表，在加工或验收规定里写了此牌号", used[0].note), used)
    unclear = [*pairs(("use",), "different", NEEDS_REVIEW), *pairs(("use",), "unclear", NEEDS_REVIEW)]
    if unclear:
        return _Judged(requirement, NEEDS_REVIEW, _join("方案没有材料表", unclear[0].note), unclear)
    tables = [_Pair(statement, place, "exact", NOT_MENTIONED, why, ()) for statement, place, tier, (_f, why) in named
              if tier == "table"]
    note = "方案只在参考表里出现此牌号，没写用于本工程" if tables else "正文和已转写图片里都没写"
    return _Judged(requirement, NOT_MENTIONED, note, tables[:4])


def _about_some(pair: _Pair) -> bool:
    """A plan sentence about some of the requirement's members or bars (梁主筋 of 梁、柱钢筋): it rules them."""

    return any(dim in ("kinds", "roles") for dim in pair.narrower)


def _answers(pair: _Pair) -> bool:
    return pair.verdict in (STATED_SAME, STATED_DIFFERENT, PLAN_COVERS_SUBSET, NEEDS_REVIEW) and pair.tie in (
        "exact", "subset")


def _verdict(
    requirement: _Requirement, plan: _PlanSide, pairs: list[_Pair], echoes: frozenset[int] = frozenset(),
) -> _Judged:
    """``echoes``: plan statements (by id) answering another drawing requirement word for word (板15mm beside
    屋面板20mm). Such a statement answers that one, not this one, where it reaches only part of this requirement
    or the plan answers this one word for word too; otherwise it still disagrees with this one. A plan default
    unlike the drawing's value (设计未注明时…) answers only where nothing else does."""

    defaults = [pair for pair in pairs if pair.default]
    pairs[:] = [pair for pair in pairs if not pair.default]  # in place: the caller sorts the judged pairs afterwards
    own = any(pair.verdict == STATED_SAME and pair.tie == "exact" and not pair.narrower for pair in pairs)
    counted = [pair for pair in pairs if not (
        id(pair.said) in echoes and pair.verdict in (STATED_DIFFERENT, NEEDS_REVIEW, NOT_MENTIONED)
        and (own or pair.tie != "exact" or pair.narrower))]
    # A plan sentence stating the drawing's qualifiers (直径d>22的钢筋…) answers before one leaving them open.
    tightest = min((pair.open for pair in counted if _answers(pair)), default=0)
    by_verdict: dict[str, list[_Pair]] = {}
    for pair in counted:
        if not (_answers(pair) and pair.open > tightest):
            by_verdict.setdefault(pair.verdict, []).append(pair)
    rivals = f"；图纸{'，'.join(requirement.rivals[:2])}" if requirement.rivals else ""
    if requirement.rivals and (by_verdict.get(STATED_DIFFERENT) or by_verdict.get(STATED_SAME)):
        return _Judged(requirement, NEEDS_REVIEW, f"图纸各处取值不一{rivals}，先核对图纸", pairs)
    if by_verdict.get(STATED_DIFFERENT) and by_verdict.get(STATED_SAME):
        read = {verdict: [pair for pair in by_verdict[verdict] if pair.place.source != "image_transcript"]
                for verdict in (STATED_DIFFERENT, STATED_SAME)}
        specific = [pair for pair in read[STATED_DIFFERENT] if _about_some(pair)]
        if specific and read[STATED_SAME] and not any(_about_some(pair) for pair in read[STATED_SAME]):
            pair, same = specific[0], read[STATED_SAME][0]
            note = (f"图纸 {_shown_requirement(requirement)}；方案 {pair.place.section_path} 节对{pair.said.scope.shown()}"
                    f"写 {_said_shown(pair.said)}{f'，含图纸{pair.band}段' if pair.band else ''}，专条与图纸不同；"
                    f"{same.place.section_path} 节的通则照写了图纸")
            return _Judged(requirement, STATED_DIFFERENT, _join(note, rivals), pairs)
        if bool(read[STATED_DIFFERENT]) == bool(read[STATED_SAME]):
            return _Judged(requirement, NEEDS_REVIEW, "方案两处写法不一：有的与图纸相同，有的不同", pairs)
        kept, dropped = (STATED_DIFFERENT, STATED_SAME) if read[STATED_DIFFERENT] else (STATED_SAME, STATED_DIFFERENT)
        aside = f"图片转写里另有 {by_verdict[dropped][0].said.value.shown}（转写未核对，以正文为准）"
        by_verdict = {**by_verdict, dropped: []}
        by_verdict.setdefault(kept, [])
        rivals = _join(rivals, aside)
    if by_verdict.get(STATED_DIFFERENT):
        pair = by_verdict[STATED_DIFFERENT][0]
        note = (f"图纸 {_shown_requirement(requirement)}" if pair.band
                else f"图纸 {_shown_requirement(requirement)}；方案写 {pair.said.value.shown}，适用范围对得上")
        return _Judged(requirement, STATED_DIFFERENT, _join(note, pair.note, rivals), pairs)
    if by_verdict.get(STATED_SAME):
        same = by_verdict[STATED_SAME][0]
        # Agreement in one place does not hide another that differs or adds a condition (A级接头 and 1级).
        doubts = [pair for pair in by_verdict.get(NEEDS_REVIEW, []) if pair.tie in ("exact", "subset")]
        read = [pair for pair in doubts if pair.place.source != "image_transcript"]
        if read or (doubts and all(pair.place.source == "image_transcript" for pair in by_verdict[STATED_SAME])):
            doubt = (read or doubts)[0]
            note = (f"方案几处写法不一：一处与图纸一致（{same.said.value.shown}）；"
                    f"另处写 {doubt.said.value.shown}，{doubt.note}")
            return _Judged(requirement, NEEDS_REVIEW, _join(note, rivals), pairs)
        if doubts:
            rivals = _join(rivals, f"图片转写里另有 {doubts[0].said.value.shown}（转写未核对，以正文为准）")
        return _Judged(requirement, STATED_SAME, _join("方案写法与图纸一致", same.note, rivals), pairs)
    whole = [pair for pair in by_verdict.get(NEEDS_REVIEW, []) if pair.tie == "exact"]
    if whole:  # a sentence over the drawing's whole scope that cannot be settled outweighs partial agreement
        return _Judged(requirement, NEEDS_REVIEW, _join(whole[0].note, rivals), pairs)
    if by_verdict.get(PLAN_COVERS_SUBSET):
        if _covered(requirement, pairs):
            return _Judged(requirement, STATED_SAME, "方案按构件分别写全，与图纸一致", pairs)
        pair = by_verdict[PLAN_COVERS_SUBSET][0]
        note = pair.note or f"方案只对“{pair.said.scope.shown()}”写了，图纸要求的其余部分没写"
        if pair.note and "kinds" in pair.narrower:
            note = _join(note, f"且只对“{pair.said.scope.shown()}”写了")
        return _Judged(requirement, PLAN_COVERS_SUBSET, _join(note, rivals), pairs)
    if by_verdict.get(PLAN_SCOPE_UNBOUND):
        pair = by_verdict[PLAN_SCOPE_UNBOUND][0]
        note = pair.note
        if note.startswith(_UNBOUND_NOTE):
            note = _join(f"方案写了 {pair.said.value.shown}，但没绑定到图纸要求的构件或部位", note[len(_UNBOUND_NOTE):])
        return _Judged(requirement, PLAN_SCOPE_UNBOUND, _join(note, rivals), pairs)
    if by_verdict.get(NEEDS_REVIEW):
        return _Judged(requirement, NEEDS_REVIEW, _join(by_verdict[NEEDS_REVIEW][0].note, rivals), pairs)
    review = [pair for pair in defaults if pair.verdict == NEEDS_REVIEW]
    if review or (defaults and not by_verdict):
        return _default_only(requirement, plan, review or defaults, rivals)
    note = "正文和已转写图片里都没写"
    if by_verdict.get(NOT_MENTIONED):
        shown = "、".join(dict.fromkeys(pair.said.value.shown for pair in by_verdict[NOT_MENTIONED][:3]))
        note = f"方案没有针对图纸要求范围的写法，只有泛写的 {shown}（没写用于哪类构件或部位），读原文确认"
    if plan.unchecked:
        note += f"；另有 {plan.unchecked} 张图片{'转写未开启' if not plan.shown else '未转写'}"
    return _Judged(requirement, NOT_MENTIONED, _join(note, rivals), pairs)


def _default_only(requirement: _Requirement, plan: _PlanSide, defaults: Sequence[_Pair], rivals: str) -> _Judged:
    """Only the plan's default (设计未注明时…) speaks to the requirement, with another value: not 都没写, and not
    写法不同 either, the drawing's value overriding it; for a default bound to no member, as for a general rule."""

    pair = defaults[0]
    found = _FALLBACK.search(pair.place.quote) or _FALLBACK.search(pair.said.clause)
    word = found.group(0).removesuffix("时") if found else "设计未注明"
    said = "、".join(dict.fromkeys(item.said.value.shown for item in defaults[:3]))
    where = pair.said.scope.shown()
    lead = f"只有“{word}”时的默认做法 {said}" + (f"（{where}）" if where and where != _Scope().shown() else "")
    if pair.verdict == NEEDS_REVIEW:
        extra = pair.note if pair.said.value.shown not in pair.note else ""
        note = _join(f"方案{lead}，图纸注明 {_shown_requirement(requirement)}", extra,
                     "图纸注明处不按默认做法，读原文确认方案是否写了图纸注明的做法")
        return _Judged(requirement, NEEDS_REVIEW, _join(note, rivals), list(defaults))
    note = f"方案没有针对图纸要求范围的写法，{lead}，没写用于哪类构件或部位，读原文确认"
    if plan.unchecked:
        note += f"；另有 {plan.unchecked} 张图片{'转写未开启' if not plan.shown else '未转写'}"
    return _Judged(requirement, NOT_MENTIONED, _join(note, rivals), list(defaults))


def _join(*parts: str) -> str:
    return "；".join(part.strip("；") for part in parts if part and part.strip("；"))


def _shown_requirement(requirement: _Requirement) -> str:
    if requirement.cells:
        return "，".join(f"{env} {value.shown}" for env, (value, _sources) in sorted(requirement.cells.items()))
    if requirement.value.kind == "methods" and requirement.modality != "required":
        return f"{_MODALITY_NAMES[requirement.modality]}{requirement.value.shown}"
    return requirement.value.shown


# --------------------------------------------------------------------------- the response


def _evidence(sources: Sequence[_Source], numbers: Mapping[str, str]) -> list[dict[str, Any]]:
    """review.findings.record evidence: one entry a drawing."""

    entries: dict[str, dict[str, Any]] = {}
    for source in sources:
        entry = entries.get(source.drawing)
        if entry is None:
            if len(entries) >= EVIDENCE_MAX:
                continue
            entry = entries[source.drawing] = {
                "drawing_id": numbers.get(source.drawing) or source.drawing, "fact_refs": [], "handles": [],
                "note": _text(source.raw)[:NOTE_MAX],
            }
        if source.fact_ref and source.fact_ref not in entry["fact_refs"] and len(entry["fact_refs"]) < HANDLES_MAX:
            entry["fact_refs"].append(source.fact_ref)
        if source.handle and source.handle not in entry["handles"] and len(entry["handles"]) < HANDLES_MAX:
            entry["handles"].append(source.handle)
    return [{key: value for key, value in entry.items() if value} for entry in entries.values()]


def _window(text: str, needle: str) -> str:
    if len(text) <= QUOTE_MAX:
        return text
    at = max(0, text.find(needle))
    start = max(0, min(at - QUOTE_MAX // 3, len(text) - QUOTE_MAX))
    return text[start:start + QUOTE_MAX]


def _said_card(pair: _Pair, topic: _Topic) -> dict[str, Any]:
    place, said = pair.place, pair.said
    card: dict[str, Any] = {
        "said": said.value.shown if said.value.kind != "methods" or said.modality == "required"
        else f"{_MODALITY_NAMES[said.modality]}{said.value.shown}",
        "scope": said.scope.shown(topic.size_label),
        "tie": pair.tie,
        "verdict": pair.verdict,
        "quote": _window(place.quote, said.clause[:12]),
        "section_path": place.section_path,
        "section": place.section,
        "source": place.source,
    }
    if place.heading:
        card["heading"] = place.heading
    if place.paragraph_id:
        card["paragraph_id"] = place.paragraph_id
    if place.source == "image_transcript":
        card["label"] = TRANSCRIPT_LABEL
    elif place.source == "figure_text":
        card["label"] = FIGURE_TEXT_LABEL
    if place.place:
        card["place"] = place.place
    if place.uncertain:
        card["uncertain"] = True
    if said.fallback:
        card["fallback"] = True
    return card


def _item(judged: _Judged, number: int, topic: _Topic, sayings_max: int, numbers: Mapping[str, str]) -> dict[str, Any]:
    requirement = judged.requirement
    item: dict[str, Any] = {
        "item": number,
        "facet": requirement.facet,
        "requirement": _shown_requirement(requirement),
        "scope": requirement.scope.shown(topic.size_label),
        "verdict": judged.verdict,
    }
    if judged.verdict in RECORD_AS:
        item["record_as"] = RECORD_AS[judged.verdict]
    if judged.if_applicable:
        item["if_applicable"] = {"verdict": judged.if_applicable}
        if judged.if_applicable in RECORD_AS:
            item["if_applicable"]["record_as"] = RECORD_AS[judged.if_applicable]
    item["note"] = judged.note
    if judged.others:
        other = _CLASS_NAMES[_member_class(judged.others[0][0].scope.kinds)]
        item["note"] = _join(judged.note, f"方案另有{other}的同项写法，适用对象不同、不比对（见 other_objects）")
    if requirement.basis:
        item["basis"] = requirement.basis
    item["evidence"] = _evidence(requirement.sources, numbers)
    if requirement.cells:
        item["cells"] = [{"env": env, "value": value.shown} for env, (value, _sources) in sorted(requirement.cells.items())]
    if judged.pairs:
        item["plan"] = [_said_card(pair, topic) for pair in judged.pairs[:sayings_max]]
        if len(judged.pairs) > sayings_max:
            item["plan_more"] = len(judged.pairs) - sayings_max
    if judged.others:
        item["other_objects"] = [_other_card(statement, place, requirement, topic) for statement, place in judged.others]
    return item


def _other_card(statement: _Stmt, place: _Place, requirement: _Requirement, topic: _Topic) -> dict[str, Any]:
    card = {key: value for key, value in _said_card(_Pair(statement, place, "", "", "", ()), topic).items()
            if key not in ("tie", "verdict")}
    card["note"] = (f"适用对象不同、不比对：方案此句是{_CLASS_NAMES[_member_class(statement.scope.kinds)]}，"
                    f"图纸此条是{_CLASS_NAMES[_member_class(requirement.scope.kinds)]}")
    return card


def _order(judged: _Judged, topic: _Topic, numbers: Mapping[str, str]) -> tuple[Any, ...]:
    first = judged.requirement.sources[0] if judged.requirement.sources else _Source("", "", "", "")
    facet = topic.facets.index(judged.requirement.facet) if judged.requirement.facet in topic.facets else len(topic.facets)
    return VERDICTS.index(judged.verdict), facet, numbers.get(first.drawing, first.drawing), first.handle


def _plan_only(topic: _Topic, requirements: Sequence[_Requirement], plan: _PlanSide) -> list[dict[str, Any]]:
    """Rebar grades the plan writes that no extracted drawing statement gives (not a claim the drawings lack them)."""

    if topic.key != "rebar_grade":
        return []
    drawn = {value.key for requirement in requirements for value in (requirement.value, *requirement.legends)}
    bases = {_steel_base(token) for token in drawn}
    found: dict[str, dict[str, Any]] = {}
    for statement, place in plan.statements:
        token = statement.value.key
        if token in drawn or _steel_base(token) in bases:  # an answer to a drawing grade, judged in the items
            continue
        if statement.value.op == "old" and any(item[:3] == token[:3] for item in bases):
            continue
        if token not in found and len(found) < PLAN_ONLY_MAX:
            found[token] = {
                "said": statement.value.shown, "quote": _window(place.quote, statement.clause[:12]),
                "section_path": place.section_path, "section": place.section, "source": place.source,
                "listed": bool(_MATERIAL_LIST.search(place.quote)),
            }
    return list(found.values())


def _wall_said(plan: _PlanSide, requirements: Sequence[_Requirement]) -> str:
    """What the plan writes of walls on this topic (its sections, wall words and facets), else the
    walls the drawings' requirements name; "" when neither names a wall."""

    def wall_words(scope: _Scope) -> list[str]:
        return [word for word in scope.words if set(_KIND_WORDS.get(word, ())) & WALL_KINDS]

    said = [(statement, place) for statement, place in plan.statements if statement.scope.kinds & WALL_KINDS]
    if said:
        sections = list(dict.fromkeys(place.section for _statement, place in said if place.section))[:3]
        words = list(dict.fromkeys(word for statement, _place in said for word in wall_words(statement.scope)))[:3]
        facets = list(dict.fromkeys(statement.facet for statement, _place in said))[:3]
        where = f"「{'」「'.join(sections)}」" if sections else ""
        return f"方案{where}写了{'、'.join(words) or '墙'}的{'、'.join(facets)}"
    named = list(dict.fromkeys(
        word for requirement in requirements if requirement.scope.kinds & WALL_KINDS for word in wall_words(requirement.scope)
    ))[:3]
    return f"图纸对{'、'.join(named)}有本主题要求" if named else ""


def _summary(
    topic: _Topic, tally: Mapping[str, int], total: int, offset: int, count: int, drawings: DrawingScope | None = None,
) -> str:
    counted = "，".join(f"{_NAMES[verdict]} {tally[verdict]}" for verdict in VERDICTS if tally.get(verdict))
    where = f"（{drawings.labels()}）" if drawings is not None else ""
    if not total:
        if drawings is not None:
            return (
                f"「{topic.label}」：所选图纸{where}的已提取事实里没有这类要求，无可对齐项"
                "（不是图纸没有；换总说明类或相关构件的图再查，或换主题）。"
            )
        return f"「{topic.label}」：已提取的图纸事实里没有这类要求，无可对齐项（不是图纸没有，可换主题或用 review.drawing_evidence_for_plan 翻页）。"
    shown = f"本页第 {offset + 1}–{offset + count} 项" if count < total else "全部"
    asks = [  # the summary is cut at 120 characters: what only some items need goes first
        *(["check_applicability 先确认适用再按 if_applicable 记"] if tally.get(CHECK_APPLICABILITY) else []),
        *(["not_applicable 不记"] if tally.get(NOT_APPLICABLE) else []),
        "按每项 record_as 记问题，stated_different 先读原文确认；needs_review 按 note 读原文再定",
    ]
    return f"「{topic.label}」{where}图纸要求 {total} 项（{shown}）：{counted}。{'；'.join(asks)}。"


def _first_drawing(judged: _Judged) -> str:
    return judged.requirement.sources[0].drawing if judged.requirement.sources else ""


def _respond(
    entry_id: str, topic: _Topic, judged: list[_Judged], plan: _PlanSide, plan_only: list[dict[str, Any]],
    numbers: Mapping[str, str], offset: int, limit: int, *, drawings: DrawingScope | None = None, elsewhere: str = "",
    hints: Sequence[Mapping[str, Any]] = (), walls: Sequence[Mapping[str, Any]] = (), walls_note: str = "",
) -> dict[str, Any]:
    """Items grouped by the drawing of their first source in the order the drawings were named
    (``data.drawing_groups`` counts each group), then in the tool's order; ``hints`` go before the
    standing next hints; ``walls`` (``wall_hints.wall_evidence``) become ``data.walls``."""

    grouped = drawings is not None and len(drawings.ids) > 1
    judged = sorted(judged, key=lambda item: (
        (drawings.order(_first_drawing(item)),) if grouped else ()
    ) + _order(item, topic, numbers))
    tally = {verdict: 0 for verdict in VERDICTS}
    for item in judged:
        tally[item.verdict] += 1
    page = judged[offset:offset + limit]

    def build(count: int, sayings_max: int) -> dict[str, Any]:
        items = [_item(entry, offset + index + 1, topic, sayings_max, numbers) for index, entry in enumerate(page[:count])]
        transcribed = any(card.get("source") == "image_transcript" for item in items for card in item.get("plan", ()))
        warnings: list[str] = []
        if transcribed:
            warnings.append(TRANSCRIPTS_WARNING)
        if plan.unchecked:
            reason = "转写未开启" if not plan.shown else "未转写"
            warnings.append(
                f"方案有 {plan.unchecked} 张图片{reason}，not_mentioned 只说明正文和已转写的图片里没写；"
                "这些项按 review.findings.record 的图片规则处理。"
            )
        if any(item.get("basis") for item in items):
            warnings.append("带 basis 的项是由图纸抗震等级按规范表推出的取值，图纸未直接写该数值；记问题时引用图纸的抗震等级原文。")
        if plan_only:
            warnings.append("data.plan_only 是方案写了而已提取的图纸事实里未见的牌号，不等于图纸没有，需人工核对图纸材料表。")
        following = offset + count
        next_offset = following if following < len(judged) else None
        if next_offset is not None:
            warnings.append(f"还有 {len(judged) - following} 项，用 offset={following} 继续。")
        if elsewhere:
            warnings.append(elsewhere)
        if walls_note:
            warnings.append(walls_note)
        data: dict[str, Any] = {
            "inbox_entry_id": entry_id,
            "topic": topic.key,
            "topic_label": topic.label,
            "items": items,
            "verdict_counts": {verdict: value for verdict, value in tally.items() if value},
            "plan_scope": plan.scope(),
            "next_offset": next_offset,
        }
        if plan_only:
            data["plan_only"] = plan_only
        if walls:
            data["walls"] = list(walls)
        if drawings is not None:
            data["drawings"] = drawings.rows()
            if grouped:
                data["drawing_groups"] = [
                    {**row, "items": sum(1 for item in judged if drawings.resolve(_first_drawing(item)) == drawing)}
                    for drawing, row in zip(drawings.ids, drawings.rows())
                ]
        refs = empty_refs()
        refs["facts"] = list(dict.fromkeys(
            ref for item in items for entry in item.get("evidence", ()) for ref in entry.get("fact_refs", ())
        ))
        wrap = wrap_truncated if next_offset is not None else wrap_ok
        return wrap(
            REQUIREMENTS_AGAINST_PLAN_ID, _summary(topic, tally, len(judged), offset, count, drawings), data,
            counts=empty_counts(total=len(judged), returned=count, truncated=next_offset is not None),
            refs=refs, warnings=warnings, next_hints=[*hints, *NEXT_HINTS],
        )

    count, sayings_max = len(page), SAYINGS_MAX
    envelope = build(count, sayings_max)
    while host_rendered_bytes(envelope) > RESPONSE_BUDGET and (sayings_max > 1 or count > 1):
        if sayings_max > 1:
            sayings_max -= 1
        else:
            count -= 1
        envelope = build(count, sayings_max)
    return envelope


# --------------------------------------------------------------------------- the capability


def requirements_against_plan_spec() -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=REQUIREMENTS_AGAINST_PLAN_ID,
        version="1.0.0",
        category="deterministic_compute",
        discipline="structure",
        purpose=(
            "按图纸要求类别逐项核对方案：topic 取保护层、钢筋连接与接头位置、搭接锚固、洞口补强、抗震等级及随之变化的取值、"
            "钢筋支撑与定位筋、钢筋牌号、混凝土强度与抗渗之一；图纸侧取候选池（含总说明）里该类要求及其适用范围"
            "（构件类型、环境类别、迎水面、部位、钢筋类别、直径、尺寸或厚度、抗震等级、标高段），方案侧取正文、"
            "图形文本框和已存图片转写里同类条文，按适用范围对齐后每项给 stated_same / stated_different / "
            "plan_scope_unbound / plan_covers_subset / not_mentioned / needs_review 与 record_as；范围对不上一律 "
            "needs_review，不判不同；一处一致而另处不同或另设条件的不判一致；图纸条件按已提取的构件事实不成立的给 "
            "not_applicable，只见于通用模板说明（危大工程专项设计说明）的给 check_applicability 与 if_applicable；"
            "图纸侧给图号、fact_ref 与 handle 可直接作 evidence；不调用模型"
        ),
        input_schema=REQUIREMENTS_AGAINST_PLAN_INPUT,
        output_schema=envelope_output_schema(REQUIREMENTS_PLAN_DATA_PROPERTIES),
        scopes=tuple(sorted(SCOPE_FIELDS)),
        prerequisites=(),
        consumes=("GroundFact", "inbox_reference"),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=60,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "inbox_reference"),
        failure_modes=("invalid_input", "not_found", "precondition_missing"),
        evidence_requirements=("permission_header", "scope"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(ITEMS_MAX),
    )


def make_requirements_against_plan_executor(
    *,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    bound_index: Any | None = None,
    image_reads: Any | None = None,
    assist_overlay: Any | None = None,
) -> Callable[[Mapping[str, Any], Any], dict[str, Any]]:
    """``image_reads`` is the stored-transcript reader plan.read and plan.search use (``PlanImageReads``);
    ``assist_overlay`` gives the wall tool's stored reading (the verified walls of ``data.walls``)."""

    def execute_requirements_against_plan(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        invalid = schema_error(REQUIREMENTS_AGAINST_PLAN_ID, _VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        if plan_inbox is None:
            return wrap_error(REQUIREMENTS_AGAINST_PLAN_ID, "precondition_missing", "资料收件箱不可用：工程运行目录未就绪。")
        index = _resolve_index(context, bound_index)
        if index is None:
            return wrap_error(REQUIREMENTS_AGAINST_PLAN_ID, "precondition_missing", "Ground 索引不存在，读不到图纸事实。")
        entry_id = _text(parameters.get("inbox_entry_id"))
        document = plan_inbox.get_document(entry_id)
        if document is None:
            return wrap_error(
                REQUIREMENTS_AGAINST_PLAN_ID, "not_found", f"未知 inbox_entry_id：{entry_id}。",
                recovery_hint="先用 ui.catalog.documents 或 plan.list 取得 inbox_entry_id。",
            )
        try:
            parsed = parse_inbox_document_cached(document)
        except Exception as error:  # noqa: BLE001 - an unreadable plan is a precondition, not a crash
            return wrap_error(
                REQUIREMENTS_AGAINST_PLAN_ID, "precondition_missing", "方案原文无法解析。",
                details={"reason": type(error).__name__},
            )
        topic = _TOPICS[_text(parameters.get("topic"))]
        scope = _context_scope(context)
        try:
            candidates = _candidates(index, scope)
        except IncompletePlanIndexError as error:
            return wrap_error(
                REQUIREMENTS_AGAINST_PLAN_ID, "precondition_missing", "Ground 索引不支持完整扫描，拒绝返回可能不全的结果。",
                details={"reason": str(error)},
            )
        catalog = drawing_catalog(compiler_outputs_dir)
        try:
            drawings = resolve_drawing_scope(
                parameters.get(DRAWING_IDS_FIELD), catalog_with(catalog, _candidate_drawings(candidates)),
            )
        except DrawingScopeError as error:
            return drawing_scope_error(REQUIREMENTS_AGAINST_PLAN_ID, error)
        scoped = _on_drawings(candidates, drawings)
        requirements, plan, judged = _judge_topic(topic, parsed, scoped, index, scope, image_reads, pool=candidates)
        numbers = _drawing_numbers(catalog, candidates)
        offset = int(parameters.get("offset") or 0)
        limit = int(parameters.get("limit") or ITEMS_MAX)
        found = requirements_elsewhere(topic, candidates, drawings)
        elsewhere = elsewhere_warning(found, drawings.catalog, what="本主题的图纸要求")
        hints = elsewhere_hints(
            found, drawings.catalog, tool=REQUIREMENTS_AGAINST_PLAN_ID, args=parameters, what="本主题的图纸要求",
        )
        said = _wall_said(plan, requirements)
        walls: list[dict[str, Any]] = []
        walls_note = ""
        if said:
            walls, walls_note, wall_next = wall_evidence(compiler_outputs_dir, assist_overlay, project_ref_of(scope), said=said)
            hints.extend(wall_next)
        return _respond(
            entry_id, topic, judged, plan, _plan_only(topic, requirements, plan), numbers, offset, limit, drawings=drawings,
            elsewhere=elsewhere, hints=hints, walls=walls, walls_note=walls_note,
        )

    execute_requirements_against_plan.capability_id = REQUIREMENTS_AGAINST_PLAN_ID  # type: ignore[attr-defined]
    execute_requirements_against_plan.enabled = True  # type: ignore[attr-defined]
    execute_requirements_against_plan.read_only = True  # type: ignore[attr-defined]
    execute_requirements_against_plan.deterministic = True  # type: ignore[attr-defined]
    return execute_requirements_against_plan


def _judge_topic(
    topic: _Topic, parsed: Any, candidates: Sequence[Mapping[str, Any]], index: Any, scope: Any, image_reads: Any | None,
    *, pool: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[_Requirement], _PlanSide, list[_Judged]]:
    """Judge the requirements ``candidates`` state; the project's seismic grade, which settles
    conditions, is read from the whole ``pool`` (default: the candidates)."""

    requirements = _requirements(topic, candidates)
    plan = _plan_side(topic, parsed, image_reads)
    grade = _project_grade(candidates if pool is None else pool)
    thickness: dict[str, tuple[float, float, int, str]] = {}
    if any(item.scope.size is not None for item in requirements) and topic.size_label == "厚度":
        try:
            thickness = _slab_thickness(index, scope)
        except IncompletePlanIndexError:  # facts that cannot be read whole settle no condition
            thickness = {}
    facts = _Facts(thickness, grade)
    paired = [_pairs_of(requirement, plan, grade) for requirement in requirements]
    judged = [_judge(requirement, plan, topic, pairs, echoes, facts)
              for requirement, pairs, echoes in zip(requirements, paired, _echoes(requirements, paired))]
    for requirement, entry in zip(requirements, judged):
        if entry.verdict != NOT_APPLICABLE and requirement.value.kind != "steel":
            entry.others = _others(requirement, plan, grade)
    return requirements, plan, judged


def topic_drawings(index: Any, scope: Any, raw: Any, compiler_outputs_dir: Any | None = None) -> DrawingScope:
    """``raw`` drawing_ids resolved against the catalog and the drawings the candidates were read from.

    Raises DrawingScopeError (and IncompletePlanIndexError when the index cannot be read whole)."""

    candidates = _candidates(index, scope)
    return resolve_drawing_scope(raw, catalog_with(drawing_catalog(compiler_outputs_dir), _candidate_drawings(candidates)))


def topic_items(
    parsed: Any, index: Any, scope: Any, *, topics: Sequence[str], image_reads: Any | None = None,
    compiler_outputs_dir: Any | None = None, drawings: DrawingScope | None = None,
) -> dict[str, dict[str, Any]]:
    """Topic → every item as this tool lists it (same order and numbers, no paging), with the plan's pictures
    left unread (``unchecked``) and whether transcripts are shown; the candidate pool is read once. With
    ``drawings`` only the requirements stated on them are listed, as a call naming them would. An item the
    plan covers for some environment classes alone also carries them (``only``).

    Raises IncompletePlanIndexError when the index cannot be read whole."""

    candidates = _candidates(index, scope)
    numbers = _drawing_numbers(drawing_catalog(compiler_outputs_dir), candidates)
    scoped = candidates if drawings is None else _on_drawings(candidates, drawings)
    found: dict[str, dict[str, Any]] = {}
    for key in topics:
        topic = _TOPICS[key]
        _requirements_found, plan, judged = _judge_topic(topic, parsed, scoped, index, scope, image_reads, pool=candidates)
        judged = sorted(judged, key=lambda item: _order(item, topic, numbers))
        items = []
        for number, entry in enumerate(judged, 1):
            item = _item(entry, number, topic, SAYINGS_MAX, numbers)
            only = sorted({env for pair in entry.pairs if pair.verdict == PLAN_COVERS_SUBSET for env in pair.only})
            if entry.verdict == PLAN_COVERS_SUBSET and only:
                item["only"] = only
            items.append(item)
        found[key] = {
            "label": topic.label,
            "items": items,
            "unchecked": plan.unchecked,
            "transcripts_shown": bool(plan.shown),
            "elsewhere": requirements_elsewhere(topic, candidates, drawings) if drawings is not None else {},
        }
    return found


def _candidate_source(candidate: Mapping[str, Any]) -> tuple[str, str]:
    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
    return _text(source.get("drawing_number")), _text(locator.get("title_block_drawing_number"))


def _candidate_drawings(candidates: Sequence[Mapping[str, Any]]) -> list[tuple[str, str, str]]:
    """``(drawing, title-block number, "")`` of the drawings the candidates were read from."""

    found: dict[str, tuple[str, str, str]] = {}
    for candidate in candidates:
        drawing, number = _candidate_source(candidate)
        if drawing and drawing.upper() not in found:
            found[drawing.upper()] = (drawing, number, "")
    return list(found.values())


def requirements_elsewhere(
    topic: _Topic | str, candidates: Sequence[Mapping[str, Any]], drawings: DrawingScope,
) -> dict[str, int]:
    """Drawing → how many of the topic's requirements are stated only on it and other drawings
    the call did not name (a requirement also stated on a named drawing is listed already)."""

    topic = _TOPICS[topic] if isinstance(topic, str) else topic
    wanted = drawings.upper()
    found: dict[str, int] = {}
    for requirement in _requirements(topic, candidates):
        sheets = {source.drawing for source in requirement.sources if source.drawing}
        if not sheets or any(sheet.upper() in wanted for sheet in sheets):
            continue
        first = requirement.sources[0].drawing or sorted(sheets)[0]
        found[first] = found.get(first, 0) + 1
    return found


def _on_drawings(candidates: Sequence[Mapping[str, Any]], drawings: DrawingScope) -> list[Mapping[str, Any]]:
    wanted = drawings.upper()
    return [candidate for candidate in candidates if _candidate_source(candidate)[0].upper() in wanted]


def _drawing_numbers(catalog: Mapping[str, Any], candidates: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Internal drawing id (upper case) → formal number (03/12): the catalog, else the title blocks the notes cite."""

    numbers: dict[str, str] = {}
    for drawing, info in catalog.items():
        number = _text(getattr(info, "number", ""))
        if number:
            numbers[drawing.upper()] = formal_number_label(number)
    for candidate in candidates:
        source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
        locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
        number = _text(locator.get("title_block_drawing_number"))
        drawing = _text(source.get("drawing_number")).upper()
        if number and drawing and drawing not in numbers:
            numbers[drawing] = formal_number_label(number)
    return numbers


def executors(
    *,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    index: Any | None = None,
    image_reads: Any | None = None,
    assist_overlay: Any | None = None,
) -> dict[str, Callable[..., dict[str, Any]]]:
    return {REQUIREMENTS_AGAINST_PLAN_ID: make_requirements_against_plan_executor(
        plan_inbox=plan_inbox, compiler_outputs_dir=compiler_outputs_dir, bound_index=index, image_reads=image_reads,
        assist_overlay=assist_overlay,
    )}


__all__ = [
    "CHECK_APPLICABILITY",
    "ITEMS_MAX",
    "NEEDS_REVIEW",
    "NOT_APPLICABLE",
    "NOT_MENTIONED",
    "PLAN_COVERS_SUBSET",
    "PLAN_SCOPE_UNBOUND",
    "RECORD_AS",
    "REQUIREMENTS_AGAINST_PLAN_ID",
    "REQUIREMENTS_AGAINST_PLAN_INPUT",
    "STATED_DIFFERENT",
    "STATED_SAME",
    "TOPICS",
    "executors",
    "requirements_elsewhere",
    "topic_drawings",
    "make_requirements_against_plan_executor",
    "requirements_against_plan_spec",
    "topic_items",
]
