"""``review.findings.pending``: what the read-only checks give as recordable for a plan that no open finding
records yet.

Called once after the findings are recorded and before they go on the drawings. The sources are the checks'
own conclusions, no judgment of its own: every candidate of plan.consistency_scan; the items of
review.requirements_against_plan written differently (stated_different), for part of the scope
(plan_covers_subset), bound to no member (plan_scope_unbound) or not at all (not_mentioned); what
review.plan_overview_check hands over in to_record; and, for every member an open finding cites, the
parameters review.member_against_plan finds not written, written differently or bound to no member. What the
checks leave to a reader (needs_review, check_applicability, a scan candidate marked 需复核) comes after,
not urged. Each item carries one sentence, a suggested category and severity, a plan anchor the record tool
accepts (paragraph and verbatim body quote, checked against the plan) and the evidence to cite.

An open finding of the same plan records a requirement or member item when it is about the item's object
and states the item's requirement; a handle or fact both cite only helps to place it:
1. the object: for a requirement, the groups its drawing scope names: its members (顶板、梁) or, naming none,
   its bars (吊环, 钢筋网片); the parts with requirements of their own (水池, 电梯井, 后浇带); a region
   (地下室, 地上) or level band only when it names nothing else. Conditions such as 环境类别, 直径, 抗震等级,
   迎水面 or a joint type are no object. A requirement whose scope names none (本工程…) is the object of a
   finding whose title names no member or part (beside a member its name or value holds: 构造柱 of 洞边构造柱;
   where the title states the value, by its numbers and grades if it has any, in the piece stating it: 距洞边50mm
   of 补强筋规格、距洞边50mm、梁上开洞位置), members of three kinds or more and no part where it states no value
   (梁、柱、板、墙的保护层未写: the plan's practice), or only one the plan writes it for (方案对梁纵筋写直螺纹):
   a finding on one member records that member's requirement, not the project's. The
   finding writes each group as its problem's object: every word, one of three or more may be left out, a
   class word (条形构件) standing for the members listed with it, a bar by any of its names (受力筋 for
   纵向钢筋); or each group in part (水池顶板 for 顶板、梁 of 水池) while citing the drawing text the item
   comes from. A finding whose title or label names a member or such a part writes its object there, in its
   suggestion or in the clauses of its reason about the plan (方案, 正文, 1.3 节) with what they quote
   dropped, not in the clauses only citing the drawings (06/33 写…), where other members and parts come
   along as the drawings' wording; one whose title names none (保护层厚度方案全文未写, 地下室与迎水面保护层
   数值未写) is about all its wording lists. A plan paragraph, handle or fact both have does not make it the
   same member. For a member item, the finding names the mark, is anchored at a plan paragraph where the plan
   itself writes the item (an anchor the item only borrows does not count), or its evidence (not the entries
   the record tool added itself) cites a handle on the same drawing or a fact (revision ignored) the item
   cites, a member's own fact included;
2. the requirement (attribute and value): its title or label, what the finding is about, names the item's
   attribute. That is a requirement's facet (cut at 与) or a member's parameter, a name of more than two
   characters also counting when half of its two-character pieces, and at least two, are found outside the
   topic's other facets named whole (混凝土抗渗等级 names no 混凝土强度等级); or, found
   whole, a word titles use for it (抗渗 for 抗渗等级, 牌号 or 带E for 钢筋牌号, 垫层 for 垫层厚度), the
   requirement's topic (洞口补强), or an atlas number or a word of three characters or more of its value
   (等强对接焊); not a member's value or a short value such as 三级, C35 or 50mm, which titles quote as
   background (厚600mm in a title about something else names no 板厚). Under a title naming none, a
   requirement's attribute found whole and every term of its value in one piece (cut at commas) of a clause
   stating the problem (title, label, suggestion or a reason clause about the plan), or a word titles use for
   it or its name less the measure word (防水 for 防水等级, not 抗震 of 抗震钢筋 alone) and its value in a
   piece quoting no other number or grade (三级抗震 beside 1.5hb is the background of another requirement;
   网宽300、网片保护层25mm that of the mesh). A title or label naming,
   instead of a requirement's grade, another of its kind the plan does not write either (P6 for P8) is about
   another requirement. For a requirement its wording also
   names every term of the drawing's value: each number, in mm when it has a length unit; each grade or code
   such as C35, P6, HRB400E; an atlas number, 16G101 named by 16G101-1 too; each word of the value cut at
   或、及、和、与 and the enumeration comma, found whole; page or clause numbers and modal words such as
   优先、不得 are not terms.
A finding quoting the value in its reason while its title is about something else records nothing, whatever
handles it shares; one about the same object and requirement records the item whatever handles it cites.
An overview item is recorded by a finding anchored at its paragraph or citing its handles whose title or
label names a claim of it or carries the item's own title. A scan candidate is recorded by a finding
anchored at one of its paragraphs (a wording candidate's include the overview line it contradicts), or for a
candidate with a word of its own (placeholder, place or use word, material grade) a plan-internal finding
carrying that word, whose wording names every term of two of a parameter's differing values, or for the
other kinds one of the candidate's word, quantity or values. A finding that points at the item (paragraph,
mark, handle, fact or word) or names its attribute without recording it is shown with the item
(``same_place``) for the reader to judge; a withdrawn finding records nothing. A plan-internal finding (the
plan against itself) records no overview claim checked against the drawings.

One requirement stated on several drawings (the same topic, facet, verdict and value; scopes with the same
conditions whose members, parts and regions are none on one side or the same) is listed once with every
drawing, recorded by a finding recording a part whose scope holds the others' (any part when the drawings
naming a place name the same one), stating it on a place of each drawing naming places, or, one finding
each, by every part. Every item, urged or left to a reader, has a key drawn from what it says, not where it is
listed: a session keeps an item's key across pages, filters and drawing_ids batches, and a finding recorded
by the key records the item.

A requirement whose plan value is that of some environment classes alone (方案未分环境类别，只写了20mm，只对应
IIa) is recorded only by a finding also giving that reason (see _gives_reason): one listing the drawing's
classes leaves it to record.

Called again in one session with the same request (topics, sections, offset, at most the same limit)
while the plan's open findings have not changed, it answers in a few lines that the list is as before.
``sections`` keeps the items the source places in those plan sections or their subsections (a wording
candidate the overview contradicts in the overview chapter too) and those the plan writes nowhere. When
the sections or topics leave out items still to record, one warning says how many, in which plan sections
and topics, and that asking without them lists all. The scan candidates are listed whatever the topics:
topics without plan_internal (and no sections) keep those bearing on a topic asked for (see _bears), one
warning counting the others and their sections. Read only, no model.
"""

from __future__ import annotations

import re
import hashlib
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.column_slab_tools import COLUMN_INSTANCE_KIND, SCHEDULE_ROW_KIND, SLAB_INSTANCE_KIND
from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_FIELD,
    DRAWING_IDS_MAX,
    DrawingScopeError,
    drawing_ids_property,
    elsewhere_warning,
    scope_error as drawing_scope_error,
)
from cdm_ir.capabilities.envelope import (
    empty_counts,
    empty_refs,
    envelope_output_schema,
    host_rendered_bytes,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.member_plan_tools import (
    MEMBER_AGAINST_PLAN_ID,
    MEMBERS_MAX,
    make_member_against_plan_executor,
)
from cdm_ir.capabilities.models import SCOPE_FIELDS, CapabilitySpec
from cdm_ir.capabilities.paging import INLINE_BUDGET, page_policy
from cdm_ir.capabilities.plan_consistency_tools import CONSISTENCY_ID
from cdm_ir.capabilities.plan_overview_tools import CAPABILITY_ID as OVERVIEW_ID
from cdm_ir.capabilities.plan_overview_tools import NEEDS_REVIEW as OVERVIEW_NEEDS_REVIEW
from cdm_ir.capabilities.plan_overview_tools import executors as overview_executors
from cdm_ir.capabilities.plan_tools import IncompletePlanIndexError, _context_scope, _resolve_index
from cdm_ir.capabilities.requirement_plan_tools import (
    CHECK_APPLICABILITY,
    NEEDS_REVIEW,
    NOT_MENTIONED,
    PLAN_COVERS_SUBSET,
    PLAN_SCOPE_UNBOUND,
    RECORD_AS,
    REQUIREMENTS_AGAINST_PLAN_ID,
    STATED_DIFFERENT,
    TOPICS,
    _KIND_PATTERN,
    _KIND_WORDS,
    _PART_ZONES,
    _ROLE_NAMES,
    _ROLE_WORDS,
    _TOPICS,
    _ZONE_PATTERN,
    _ZONE_WORDS,
    _env,
    topic_drawings,
    topic_items,
)
from cdm_ir.capabilities.review_findings_tools import compact_text, find_quote, plan_text_rows, schema_error
from cdm_ir.capabilities.wall_hints import WALL_TOOL, project_ref_of, unbound_sizes, wall_facts
from cdm_ir.plan.consistency import KIND_MATERIAL, KIND_OVERVIEW, KIND_PLACEHOLDER, KIND_VALUES, scan_plan_consistency
from cdm_ir.plan.inbox import parse_inbox_document_cached
from cdm_ir.plan.normalize import normalize_plan_text
from cdm_ir.review.evidence_boxes import drawing_catalog, formal_number_label, resolve_drawing_id


PENDING_ID = "review.findings.pending"
ITEMS_MAX = 20
LIMIT_MAX = 40
TEXT_MAX = 160
QUOTE_MAX = 200  # review.findings.record's plan_anchor.quote
EVIDENCE_MAX = 6  # review.findings.record takes 1-6 evidence items per finding
SAME_PLACE_MAX = 2
MEMBERS_CHECKED_MAX = 8
ANSWERED_MAX = 256  # requests remembered for "和上次相同"
RESPONSE_BUDGET = INLINE_BUDGET - 2_000  # room for the runtime's own warnings

OVERVIEW = "plan_overview"
MEMBERS = "members"
INTERNAL = "plan_internal"
GROUPS: dict[str, str] = {OVERVIEW: "工程概况", **TOPICS, MEMBERS: "问题库已引用的构件", INTERNAL: "方案内部"}

_URGED = (STATED_DIFFERENT, PLAN_COVERS_SUBSET, PLAN_SCOPE_UNBOUND, NOT_MENTIONED)
_LEFT_TO_READER = (NEEDS_REVIEW, CHECK_APPLICABILITY)
_SAID = {
    STATED_DIFFERENT: "方案写法不同",
    PLAN_COVERS_SUBSET: "方案只写了其中一部分",
    PLAN_SCOPE_UNBOUND: "方案的写法没绑定到图纸的构件、部位或条件",
    NOT_MENTIONED: "方案未写",
    NEEDS_REVIEW: "需读原文核对",
    CHECK_APPLICABILITY: "只见于通用模板说明，先确认本工程是否有此构件或工况",
}
_MEMBER_RECORD_AS = {
    STATED_DIFFERENT: "drawing_conflict",
    PLAN_SCOPE_UNBOUND: "scope_mismatch",
    NOT_MENTIONED: "missing_in_plan",
}
_SEVERITY = {STATED_DIFFERENT: "high"}  # others medium; scan placeholders and wording low
_LOW_SCAN_KINDS = frozenset({KIND_PLACEHOLDER, KIND_OVERVIEW})
_WORD_KINDS = frozenset({KIND_PLACEHOLDER, KIND_OVERVIEW, KIND_MATERIAL})
_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
_MEMBER_KINDS = frozenset({SLAB_INSTANCE_KIND, COLUMN_INSTANCE_KIND, SCHEDULE_ROW_KIND})
_UNSCOPED = "未限定构件或部位"  # review.requirements_against_plan's scope naming no member or part
_CONDITIONS = ("环境类别", "直径", "抗震等级", "锚入", "尺寸", "洞口尺寸", "厚度")  # scope parts that are no object
_FACES = frozenset({"迎水面", "非迎水面"})
_BARS = frozenset(_ROLE_NAMES.values())
_BAR_WORDS = {name: (name, *(word for word, key in _ROLE_WORDS.items() if key == role)) for role, name in _ROLE_NAMES.items()}
_ZONES = frozenset(_ZONE_WORDS.values())
_LEVEL_BAND = re.compile(r"\d|标高|以[上下]")  # a scope's level band (基础顶面至标高7.750)
_CLASS = "构件"  # 条形构件 after 梁、柱: the class the members listed before it belong to
_CLAUSES = re.compile(r"[^。；;！？!?\n]+")
_SEGMENTS = re.compile(r"[，,、：:；;（）()]")  # a title's pieces: what each says a value of
_GENERAL_KINDS = 3  # a title naming members of this many kinds is about the plan's practice, not one member's
_PIECES = re.compile(r"[，,：:]")  # a clause's pieces: in HPB300弯钩平直段不小于3d，并统一牌号叫法 none states a grade
_ON_PLAN = re.compile(r"方案|正文|\d+(?:\.\d+)*\s*节(?!点)")  # a reason's clause about the plan, not the drawings
_QUOTED = re.compile(r"“[^”]*”|「[^」]*」|『[^』]*』|\"[^\"]*\"")
HIDDEN_PLACES_MAX = 4
KEY_SIZE = 5  # characters after a pending item's "P"
_KEY_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # no I, L, O or U to misread
LISTS_MAX = 64  # (project, session, plan) lists review.findings.record records from by key
ACCEPT_SOURCE = f"{PENDING_ID}:"  # + key: the source_finding_id of a finding recorded by key
_TITLE_MAX, _LABEL_MAX, _REASON_MAX, _SUGGESTION_MAX = 60, 16, 400, 200  # review.findings.record's limits
# Where a plan that leaves a topic's requirement out would write it, after the facet's own words.
_TOPIC_PLACES: dict[str, tuple[str, ...]] = {
    "concrete_cover": ("保护层", "垫块"),
    "concrete_grade": ("强度等级", "抗渗"),
    "waterproof_grade": ("防水等级", "防水"),
    "rebar_grade": ("牌号", "钢筋种类"),
    "rebar_connection": ("钢筋连接", "接头"),
    "lap_anchorage": ("搭接", "锚固"),
    "opening_reinforcement": ("洞口", "预留洞"),
    "seismic_values": ("抗震",),
    "bar_supports": ("马凳", "支架"),
}
_TITLE_WORDS: dict[str, tuple[str, ...]] = {  # what a finding's title calls a facet or parameter besides its name
    "保护层厚度": ("保护层",),
    "连接方式": ("连接",),
    "机械连接接头等级": ("接头等级", "级接头"),
    "搭接长度": ("搭接",),
    "搭接长度取值依据": ("搭接",),
    "锚固长度": ("锚固",),
    "锚固长度取值依据": ("锚固",),
    "接头错开距离": ("错开",),
    "接头面积百分率": ("百分率",),
    "洞口补强钢筋": ("补强",),
    "补强筋距洞边": ("补强",),
    "补强筋净距": ("补强",),
    "小洞口钢筋绕过": ("绕过", "绕行"),
    "洞边构造柱": ("构造柱",),
    "开洞位置": ("开洞",),
    "抗震构造措施等级": ("构造措施", "抗震等级"),
    "抗震设防烈度": ("烈度",),
    "抗震设防类别": ("设防类别",),
    "箍筋加密区长度": ("加密区",),
    "抗震钢筋实测性能": ("实测",),
    "马凳与钢筋支架": ("支架",),
    "钢筋牌号": ("牌号", "带E", "光圆"),
    "混凝土强度等级": ("强度", "混凝土要求"),
    "抗渗等级": ("抗渗", "混凝土要求"),
    "垫层厚度": ("垫层",),
}
_TITLE_WORD_MIN = 3  # a value's word shorter than this (三级, 焊接) is too common to tell a title's subject
_STEMMED = ("等级", "厚度", "长度")  # 防水一级 names 防水等级: a facet's name less its measure word, beside its value

_JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
PENDING_INPUT: dict[str, Any] = {
    "$schema": _JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id"],
    "properties": {
        "inbox_entry_id": {
            "type": "string", "minLength": 1, "maxLength": 200, "description": "被审方案的 inbox_entry_id",
        },
        DRAWING_IDS_FIELD: drawing_ids_property(
            "上图前的这一遍不传：图纸要求类的待记项按整份方案汇总，前面没查过的图上的也列出。"
            f"只看某几张图时才传，1～{DRAWING_IDS_MAX} 张（写 ui.catalog.sheets 的 drawing_id，标题栏图号也认）。"
            "方案内部候选与问题库引用的构件不受影响"
        ),
        "topics": {
            "type": "array",
            "items": {"type": "string", "enum": list(GROUPS)},
            "minItems": 1,
            "uniqueItems": True,
            "description": (
                "只看这些来源（默认全部）：" + "；".join(f"{key} {label}" for key, label in GROUPS.items())
                + "；只审某个主题时传本主题相关的几项，不传 plan_internal（仍列与所列主题相关的方案内部候选）"
            ),
        },
        "sections": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 20, "pattern": r"^[0-9]+(\.[0-9]+)*$"},
            "minItems": 1,
            "maxItems": 20,
            "uniqueItems": True,
            "description": (
                "只列方案这些章节号（含其下小节，如 5.2、7.7）里写到的项，与工程概况不符的用语也算在概况一章；"
                "方案没写到的要求项与构件参数照常列出。只审方案某几章时传"
            ),
        },
        "offset": {
            "type": "integer", "minimum": 0, "maximum": 2000,
            "description": "从第几项起（上次返回的 next_offset），默认 0",
        },
        "limit": {
            "type": "integer", "minimum": 1, "maximum": LIMIT_MAX,
            "description": f"本页最多几项，默认 {ITEMS_MAX}",
        },
    },
}
PENDING_DATA_PROPERTIES: dict[str, Any] = {
    "inbox_entry_id": {"type": "string"},
    "unchanged": {"type": "boolean"},
    "pending": {"type": "array"},
    "review": {"type": "array"},
    "counts": {"type": "object"},
    "checked": {"type": "array"},
    "next_offset": {"type": ["integer", "null"]},
}
_VALIDATOR = Draft202012Validator(PENDING_INPUT)
NEXT_HINTS = [
    {"tool": "review.findings.record", "why": "要记的照该项 category、severity、plan_anchor 与 evidence 落库"},
    {"tool": "plan.read", "why": "方案内部候选与需复核的项先按 plan_anchor 读原文"},
    {"tool": "ui.reveal_findings", "why": "逐条决定完再上图"},
]


# --------------------------------------------------------------------------- terms a finding's wording may carry

_NUMBER = re.compile(
    r"(?<![\d.A-Za-z])(\d+(?:\.\d+)?)\s*"
    r"(mm|毫米|cm|厘米|m(?![m²³23A-Za-z])|米|°C|℃|°|度|%|‰|MPa|kN|min|h|d|s|天|小时|分钟)?"
)
_UNIT_MM = {"mm": 1.0, "毫米": 1.0, "cm": 10.0, "厘米": 10.0, "m": 1000.0, "米": 1000.0}
_CODE = re.compile(r"(?<![A-Za-z])[A-Z]{1,5}\d+(?:[A-Z](?![A-Za-z\d]))?")
_ATLAS = re.compile(r"(\d{2})\s*G\s*(\d{3})(?:\s*[-—–]\s*(\d))?")
_LOCATOR = re.compile(r"第\s*\d+\s*[页条款]")
_HAN = re.compile(r"(?:(?<![A-Za-z])(?:IV|I{1,3})(?=级))?[\u4e00-\u9fff]+(?:[A-Za-z][\u4e00-\u9fff]+)*")  # Ⅰ级钢筋 whole
_GRADE = re.compile(r"([A-Z]{1,5})\d+[A-Z]?")
_HAN_CUT = re.compile(r"[或及和与、]")
_QUALIFIERS = frozenset({"优先", "必须", "严禁", "不得", "不应", "不宜", "允许", "可以", "应当"})


def _code_terms(raw: str, *, drawn: bool) -> list[str]:
    """Atlas numbers, then numbers (lengths in mm; under 10 without a unit dropped) and grades or codes in the
    rest, so 16G101-1 does not also give 16 and G101; page and clause numbers are not terms. Read with the
    spaces kept: "IIa 20mm" is 20mm, not a code. An atlas a finding names gives both 16G101-1 and 16G101, so
    a drawing's 16G101 is named by either and its 16G101-1 by the volume only."""

    text = " ".join(normalize_plan_text(raw).split())
    found: list[str] = []
    for match in _ATLAS.finditer(text):
        family = f"{match.group(1)}G{match.group(2)}"
        volume = f"{family}-{match.group(3)}" if match.group(3) else ""
        found.extend([volume] if drawn and volume else [family, volume] if volume else [family])
    rest = _LOCATOR.sub(" ", _ATLAS.sub(" ", text))
    for match in _NUMBER.finditer(rest):
        number = float(match.group(1)) * _UNIT_MM.get(match.group(2) or "", 1.0)
        if number >= 10 or "." in match.group(1) or match.group(2):
            found.append(f"{number:g}")
    found.extend(match.group(0) for match in _CODE.finditer(rest))
    return list(dict.fromkeys(found))


def _word_found(word: str, text: str, loose: bool) -> bool:
    """A word found whole; a fixed name (``loose``: a parameter's, a claim's) also when half of its two-character
    pieces, and at least two, are (混凝土强度等级 in 混凝土等级 but not in 混凝土C35)."""

    if word in text:
        return True
    if not loose or len(word) <= 2:
        return False
    pieces = {word[at:at + 2] for at in range(len(word) - 1)}
    return sum(piece in text for piece in pieces) >= max(2, (len(pieces) + 1) // 2)


@dataclass(frozen=True)
class _Terms:
    codes: tuple[str, ...] = ()
    words: tuple[str, ...] = ()
    loose: bool = False  # a fixed name: half of its two-character pieces count
    every: bool = False  # a drawing's value: every code and every word, not one of them

    def __bool__(self) -> bool:
        return bool(self.codes or self.words)

    def named_in(self, codes: frozenset[str], text: str) -> bool:
        if self.every:
            return all(code in codes for code in self.codes) and all(word in text for word in self.words)
        return self.one_in(codes, text)

    def one_in(self, codes: frozenset[str], text: str) -> bool:
        return any(code in codes for code in self.codes) or any(_word_found(word, text, self.loose) for word in self.words)


def _terms(*texts: str, words: bool = True, loose: bool = False, every: bool = False) -> _Terms:
    joined = " ".join(text for text in texts if text)
    found: list[str] = []
    if words:
        for run in _HAN.findall(compact_text(joined)):
            found.extend(part for part in _HAN_CUT.split(run) if len(part) >= 2 and part not in _QUALIFIERS)
    return _Terms(tuple(_code_terms(joined, drawn=True)), tuple(dict.fromkeys(found)), loose, every)


def _titled(name: str, value: _Terms = _Terms(), topic: str = "") -> _Terms:
    """What a finding's title or label may carry for an item besides its name, found whole: the words titles
    use for the facet or parameter (抗渗 for 抗渗等级), the topic's name (洞口补强 for 开洞位置) and the value's
    atlas numbers and longer words (等强对接焊, 16G101-1; not 三级 or C35, which titles quote as background)."""

    words = (*_TITLE_WORDS.get(name, ()), *((compact_text(topic),) if topic else ()),
             *(word for word in value.words if len(word) >= _TITLE_WORD_MIN))
    return _Terms(tuple(code for code in value.codes if _ATLAS.match(code)), tuple(dict.fromkeys(words)))


def _objects(scope: str) -> tuple[tuple[str, ...], ...]:
    """What a requirement's drawing scope names as its object, one group each: its members (顶板、梁) or, naming
    none, its bars (吊环, 钢筋网片); the parts with requirements of their own (水池, 电梯井, 后浇带); a region
    (地下室, 地上) or level band only when it names nothing else. Conditions (环境类别, 直径, 抗震等级, a size,
    anchorage or joint, 迎水面 or 非迎水面) are no object, and what brackets hold is dropped."""

    members: list[str] = []
    bars: list[str] = []
    parts: list[str] = []
    regions: list[str] = []
    for part in str(scope or "").split("；"):
        part = re.sub(r"[（(][^）)]*[）)]", "", part).strip()
        words = [word for word in (compact_text(word) for word in part.split("、")) if word]
        if not words or part == _UNSCOPED or all(word in _FACES for word in words) or part.startswith(_CONDITIONS) \
                or part.endswith("接头"):
            continue
        if all(word in _ZONES for word in words):
            parts.extend(word for word in words if word in _PART_ZONES)
            regions.extend(word for word in words if word not in _PART_ZONES)
        elif _LEVEL_BAND.search(part):
            regions.append(compact_text(part))
        else:
            (bars if all(word in _BARS for word in words) else members).extend(words)
    groups = tuple(tuple(dict.fromkeys(group)) for group in (members or bars, parts) if group)
    return groups or ((tuple(dict.fromkeys(regions)),) if regions else ())


@dataclass(frozen=True)
class _Reach:
    """What a requirement's drawing scope holds, for telling one requirement stated on several drawings: its
    members, parts and region (地下室 counted as 地下), each a set the scope may leave empty, and its conditions
    (环境类别, 迎水面, a bar, joint, size or level band, a region with an exception) by their terms, so 洞口尺寸≤300mm
    and 洞口尺寸<300mm are one condition."""

    members: frozenset[str]
    parts: frozenset[str]
    regions: frozenset[str]
    conditions: frozenset[tuple[tuple[str, ...], tuple[str, ...]]]

    def meets(self, other: "_Reach") -> bool:
        """The same reach or one the other narrows: equal conditions; members, parts and region each equal or
        left open on one side (垫层 with 垫层；地下室, 梁 with no member named)."""

        return self.conditions == other.conditions and all(
            not mine or not theirs or mine == theirs
            for mine, theirs in ((self.members, other.members), (self.parts, other.parts), (self.regions, other.regions))
        )


def _reach(scope: str) -> _Reach:
    members: set[str] = set()
    parts: set[str] = set()
    regions: set[str] = set()
    conditions: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
    for part in str(scope or "").split("；"):
        bare = re.sub(r"[（(][^）)]*[）)]", "", part).strip()
        words = [word for word in (compact_text(word) for word in bare.split("、")) if word]
        if not words or bare == _UNSCOPED:
            continue
        if all(word in _ZONES for word in words) and "除外" not in part:
            parts.update(word for word in words if word in _PART_ZONES)
            regions.update("地下" if word == "地下室" else word for word in words if word not in _PART_ZONES)
        elif all(word in _FACES or word in _BARS for word in words) or bare.startswith((*_CONDITIONS, "锚入")) \
                or bare.endswith("接头") or _LEVEL_BAND.search(bare) or all(word in _ZONES for word in words):
            terms = _terms(part, every=True)
            conditions.add((tuple(sorted(terms.codes)), tuple(sorted(terms.words))))
        else:
            members.update(words)
    return _Reach(frozenset(members), frozenset(parts), frozenset(regions), frozenset(conditions))


def _named(group: tuple[str, ...], subject: str, *, partly: bool = False) -> bool:
    """A group of the scope written as a finding's object: every word, one of three or more may be left out
    (基础、外墙 for 基础、外墙、柱), a bar by any of its names (受力筋 for 纵向钢筋); a class word (条形构件)
    stands for the members listed with it. ``partly``: any of its words."""

    classes = [word for word in group if word.endswith(_CLASS)]
    if any(word in subject for word in classes):
        return True
    words = [word for word in group if word not in classes] or classes
    found = sum(any(name in subject for name in _BAR_WORDS.get(word, (word,))) for word in words)
    return found >= (1 if partly else len(words) if len(words) <= 2 else len(words) - 1)


def _mark_key(text: str) -> str:
    folded = re.sub(r"[\s_\-－—]", "", compact_text(text)).upper()
    return re.sub(r"(?<=[A-Z])0+(?=\d)", "", folded)


def _fact_key(ref: Any) -> str:
    return str(ref or "").strip().rsplit("@", 1)[0]


def _drawing_key(catalog: Mapping[str, Any], token: Any) -> str:
    text = str(token or "").strip()
    return (resolve_drawing_id(catalog, text) or formal_number_label(text)).upper() if text else ""


def _cites(evidence: Iterable[Any], catalog: Mapping[str, Any]) -> frozenset[str]:
    found: set[str] = set()
    for entry in evidence or ():
        if not isinstance(entry, Mapping) or entry.get("auto_added"):
            continue
        drawing = _drawing_key(catalog, entry.get("drawing_id"))
        found.update(f"h:{drawing}:{str(handle).strip().upper()}" for handle in entry.get("handles") or () if str(handle).strip())
        found.update(
            f"f:{_fact_key(ref)}" for ref in (*(entry.get("fact_refs") or ()), *(entry.get("object_refs") or ()))
            if str(ref).strip()
        )
    return frozenset(found)


# --------------------------------------------------------------------------- recorded findings and listed items


@dataclass(frozen=True)
class _Finding:
    title: str
    category: str
    claim: str  # title and label, compact: what the finding is about
    claim_codes: frozenset[str]
    subject: str  # where it writes its problem's object (see _subject), compact; all its wording if its title names none
    text: str  # title, label, reason and suggestion, compact
    codes: frozenset[str]
    marks: str  # the same with separators and leading zeros of marks dropped
    paragraph: str
    cites: frozenset[str]
    source: str = ""  # its source_finding_id: ACCEPT_SOURCE + key when recorded by a pending item's key
    says: tuple[tuple[str, frozenset[str]], ...] = ()  # the clauses stating its problem (see _said) by piece, compact, with codes
    names_member: bool = False  # its title or label names a member or a part with requirements of its own


def _said(record: Mapping[str, Any]) -> list[str]:
    """The clauses stating a finding's problem: its title, label and suggestion, and the clauses of its reason
    about the plan (方案, 正文, a section such as 1.3 节) with what they quote dropped; not the clauses only citing
    the drawings (06/33 写…), where other members, parts and values come along as the drawings' wording."""

    reason = [_QUOTED.sub(" ", clause) for clause in _CLAUSES.findall(str(record.get("reason") or "")) if _ON_PLAN.search(clause)]
    own = [clause for key in ("title", "label", "suggestion") for clause in _CLAUSES.findall(str(record.get(key) or ""))]
    return [clause for clause in (*own, *reason) if clause.strip()]


def _subject(record: Mapping[str, Any]) -> str:
    """Where a finding whose title names a member or part writes its problem's object (see _said)."""

    return compact_text(" ".join(_said(record)))


def _names_member(text: str) -> bool:
    """Whether the text names a member or a part with requirements of its own (筏板, 梁, 水池, 电梯井), not only
    an attribute or a region (地下室与迎水面保护层数值)."""

    return any(_KIND_WORDS[match.group(0)] for match in _KIND_PATTERN.finditer(text)) \
        or any(_ZONE_WORDS[match.group(0)] in _PART_ZONES for match in _ZONE_PATTERN.finditer(text))


def _finding(record: Mapping[str, Any], catalog: Mapping[str, Any]) -> _Finding:
    claim = " ".join(str(record.get(key) or "") for key in ("title", "label"))
    joined = " ".join(str(record.get(key) or "") for key in ("title", "label", "reason", "suggestion"))
    text = compact_text(joined)
    anchor = record.get("plan_anchor") if isinstance(record.get("plan_anchor"), Mapping) else {}
    names_member = _names_member(compact_text(claim))
    return _Finding(
        title=str(record.get("title") or ""),
        category=str(record.get("category") or ""),
        claim=compact_text(claim),
        claim_codes=frozenset(_code_terms(claim, drawn=False)),
        subject=_subject(record) if names_member else text,
        text=text,
        codes=frozenset(_code_terms(joined, drawn=False)),
        marks=_mark_key(text),
        paragraph=str(anchor.get("paragraph_id") or ""),
        cites=_cites(record.get("evidence") or (), catalog),
        source=str(record.get("source_finding_id") or ""),
        says=tuple((compact_text(piece), frozenset(_code_terms(piece, drawn=False)))
                   for clause in _said(record) for piece in _PIECES.split(clause) if piece.strip()),
        names_member=names_member,
    )


@dataclass
class _Item:
    group: str
    source: str
    ref: str  # where the source tool lists it
    verdict: str
    what: str
    urged: bool
    category: str | None
    severity: str | None
    anchor: dict[str, Any] | None
    anchor_note: str
    evidence: list[dict[str, Any]]
    own: frozenset[str]  # the plan paragraphs the source itself cites (an anchor it only borrows is not one)
    cites: frozenset[str]
    terms: _Terms  # a requirement's value (every term); a scan candidate's words, quantity or values
    attribute: _Terms = _Terms()  # the name a finding's title or label carries: facet, parameter, claim
    titled: _Terms = _Terms()  # what else a title may carry for it, found whole (see _titled)
    others: tuple[str, ...] = ()  # a requirement topic's other facets, neither part of its own nor holding it
    said: frozenset[str] = frozenset()  # the grades and numbers the plan writes for the requirement's attribute
    values: tuple[_Terms, ...] = ()  # one parameter's differing values: two must be named
    words: tuple[str, ...] = ()  # a plan-internal finding carrying one points at the same place
    marks: tuple[str, ...] = ()
    objects: tuple[tuple[str, ...], ...] = ()  # a requirement's members, parts or region, by group (see _objects)
    own_object: bool = False  # a requirement whose scope names no member, part or region
    written: tuple[tuple[str, ...], ...] = ()  # the same, of the plan's scope where it writes the requirement in part or otherwise
    chapters: frozenset[str] = frozenset()  # plan sections it is judged against: the overview, for its wording
    order: tuple[Any, ...] = ()
    same_place: list[str] = field(default_factory=list)
    key: str = ""  # stable for the plan: review.findings.record records a pending item by it (see _keyed)
    wording: Mapping[str, Any] = field(default_factory=dict)  # what its source says, for the finding a key records
    identity: str = ""  # what it says, not where it is listed: the key is drawn from it
    against_drawings: bool = True  # the plan against the drawings, not the plan against itself
    same: tuple[Any, ...] = ()  # a requirement's topic, facet, verdict and value: equal ones may be one requirement
    reach: _Reach | None = None  # a requirement's scope (see _Reach)
    parts: tuple["_Item", ...] = ()  # one requirement stated on several drawings: the items it was merged from
    only: frozenset[str] = frozenset()  # the environment classes alone a requirement's plan value is for (see _gives_reason)
    bears: frozenset[str] = frozenset()  # the topics a scan candidate bears on (see _bears)


def _points(finding: _Finding, item: _Item) -> bool:
    """The finding points at the item: anchored at a paragraph where the plan writes it, citing a handle or
    fact it cites, naming its member's mark or, a plan-internal finding, carrying its word."""

    if finding.paragraph and finding.paragraph in item.own:
        return True
    if finding.cites & item.cites:
        return True
    if any(re.search(rf"(?<![A-Z\d]){re.escape(mark)}(?!\d)", finding.marks) for mark in item.marks):
        return True
    return finding.category == INTERNAL and any(word in finding.text for word in item.words)


def _about(finding: _Finding, item: _Item) -> bool:
    """The item's object: for a requirement, the finding writes every group of its drawing scope as its problem's
    object, or each group in part while citing the drawing text the item comes from (水池顶板 for 顶板、梁 of
    水池); a handle, fact or paragraph they share alone does not make it the same member. A requirement whose
    scope names none (本工程…) is the object of a finding whose title names no member or part where it states
    the value, members of three kinds or more stating none, or one the plan writes it for (抗渗只写到外墙): 顶板
    P8 is another requirement than the project's P8, cited from the same drawing or not. For another item, the
    finding points at it."""

    if item.objects:
        if all(_named(group, finding.subject) for group in item.objects):
            return True
        return bool(finding.cites & item.cites) and all(_named(group, finding.subject, partly=True) for group in item.objects)
    if item.own_object:
        claim = finding.claim
        own = {match.group(0) for match in _KIND_PATTERN.finditer("|".join((*item.attribute.words, *item.terms.words)))}
        for word in sorted((word for word in own if len(word) >= 2), key=len, reverse=True):
            claim = claim.replace(word, "|")  # 构造柱 of 洞边构造柱: what is required, not where
        kinds = {found.group(1) for found in map(_GRADE.fullmatch, item.terms.codes) if found}
        valued = []
        for segment in _SEGMENTS.split(claim):
            codes = frozenset(_code_terms(segment, drawn=False))
            others = [code for code in codes.difference(item.terms.codes)
                      if (found := _GRADE.fullmatch(code)) and found.group(1) in kinds]
            stated = codes.issuperset(item.terms.codes) if item.terms.codes else item.terms.named_in(codes, segment)
            if item.terms and stated and not others:  # 图纸P6与P8两种说法 states neither
                valued.append(segment)
        members = {kind for match in _KIND_PATTERN.finditer(claim) for kind in _KIND_WORDS[match.group(0)]}
        parts = any(_ZONE_WORDS[match.group(0)] in _PART_ZONES for match in _ZONE_PATTERN.finditer(claim))
        general = not valued and not parts and len(members) >= _GENERAL_KINDS  # 梁、柱、板、墙的保护层未写
        return general or not all(_names_member(segment) for segment in valued or [claim]) \
            or any(_named(group, finding.subject) for group in item.written)
    return _points(finding, item)


def _named_attribute(item: _Item, codes: frozenset[str], text: str, *, loose: bool = True) -> bool:
    """The item's attribute in the text, its topic's other facets named whole left out first: 混凝土抗渗等级
    names 抗渗等级, whose pieces do not make it name 混凝土强度等级. Not ``loose``, only its name found whole."""

    for other in item.others:
        text = text.replace(other, "|")
    if not loose:
        return replace(item.attribute, loose=False).one_in(codes, text)
    return item.attribute.one_in(codes, text) or item.titled.one_in(codes, text)


def _claims(finding: _Finding, item: _Item) -> bool:
    """The finding's title or label names the item's attribute: its name, or what titles call it."""

    return _named_attribute(item, finding.claim_codes, finding.claim)


def _states(finding: _Finding, item: _Item) -> bool:
    """The item's requirement: its attribute named in the title or label and, for a requirement, its value in
    the wording; or attribute and value named in one clause stating the finding's problem (the suggestion
    按图纸写明地下室防水等级一级 under a title naming neither), the attribute also by its name less the measure
    word in a clause quoting no other value (地下防水未区分变电所的一级要求); a scan candidate's values or words
    in the wording."""

    if item.group == INTERNAL:
        if item.values:
            return sum(terms.named_in(finding.codes, finding.text) for terms in item.values) >= 2
        return item.terms.named_in(finding.codes, finding.text)
    if _claims(finding, item):
        return (not item.terms.every or item.terms.named_in(finding.codes, finding.text)) and not _rival(finding, item)
    stems = [word[:-len(end)] for word in item.attribute.words for end in _STEMMED
             if word.endswith(end) and len(word) - len(end) >= 2]
    mine = {*item.terms.codes, *item.said}

    def shortly(clause: str, codes: frozenset[str]) -> bool:  # 防水一级, 补列HPB300牌号: no other number beside
        return (any(stem in clause for stem in stems) or item.titled.one_in(codes, clause)) and codes <= mine

    return bool(item.terms.every and item.terms) and any(
        (_named_attribute(item, codes, clause, loose=False) or shortly(clause, codes)) and item.terms.named_in(codes, clause)
        for clause, codes in finding.says
    )


def _rival(finding: _Finding, item: _Item) -> bool:
    """A requirement's title or label names, instead of its grade, another of the same kind that the plan does
    not write for the attribute either (P6 in 电梯井道抗渗等级P6未写 for P8; not P8 in 抗渗等级只写电梯基坑P8 for
    P6): the finding is about another requirement."""

    if item.group not in TOPICS or not item.terms.every:
        return False
    mine = [code for code in item.terms.codes if _GRADE.fullmatch(code)]
    if not mine or any(code.startswith(own) or own.startswith(code) for code in finding.claim_codes for own in mine):
        return False
    kinds = {_GRADE.fullmatch(code).group(1) for code in mine}
    return any(
        code not in item.said and (found := _GRADE.fullmatch(code)) is not None and found.group(1) in kinds
        for code in finding.claim_codes
    )


def _covers(part: _Item, other: _Item) -> bool:
    """The part's scope holds the other's: its members, parts and regions each none or the same."""

    mine, theirs = part.reach, other.reach
    return mine is not None and theirs is not None and all(
        not ours or ours == them
        for ours, them in ((mine.members, theirs.members), (mine.parts, theirs.parts), (mine.regions, theirs.regions))
    )


def _records(finding: _Finding, item: _Item) -> bool:
    """The finding records the item: recorded by its key, or about its object and stating its requirement; one
    requirement stated on several drawings, a part whose scope holds the others' (本工程…), any part when the
    others name no other place, a place of each drawing naming one (see _within), or every part. A plan-internal
    finding (the plan against itself) records no overview claim checked against the drawings."""

    if item.key and finding.source == ACCEPT_SOURCE + item.key:
        return True
    if item.parts:
        held = [part for part in item.parts if _records(finding, part)]
        if held and (len(held) == len(item.parts) or _one_place(item.parts)
                     or any(all(_covers(part, other) for other in item.parts) for part in held)):
            return True
        return _within(finding, item)
    if finding.category == INTERNAL and item.group == OVERVIEW and item.against_drawings:
        return False
    return _about(finding, item) and _states(finding, item) and _gives_reason(finding, item)


_ONLY = re.compile(r"只|仅|对应|相当|符合|属于|适用")


def _gives_reason(finding: _Finding, item: _Item) -> bool:
    """A requirement whose plan value is that of some environment classes alone is recorded with that reason:
    a piece of the finding names those classes and no other beside a word tying the value to them (仅对应二a类);
    listing the drawing's classes (一类15mm、二a类20mm、二b类25mm) gives none."""

    if not item.only:
        return True
    for piece in re.split(r"[,，;；。！？!?]", finding.text):
        named = _env(piece)
        if named and named <= item.only and _ONLY.search(piece):
            return True
    return False


def _one_place(parts: Sequence[_Item]) -> bool:
    """The drawings naming a place for one requirement all name the same (梁 on one, none on the other)."""

    return len({(reach.members, reach.parts, reach.regions) for reach in (part.reach for part in parts)
                if reach is not None and (reach.members or reach.parts or reach.regions)}) <= 1


def _places(text: str) -> frozenset[str]:
    """The members (by kind) and parts or regions a text names."""

    text = compact_text(text)
    kinds = {kind for match in _KIND_PATTERN.finditer(text) for kind in _KIND_WORDS[match.group(0)]}
    zones = {"地下" if _ZONE_WORDS[match.group(0)] == "地下室" else _ZONE_WORDS[match.group(0)]
             for match in _ZONE_PATTERN.finditer(text)}
    return frozenset(kinds | zones)


def _within(finding: _Finding, item: _Item) -> bool:
    """One requirement several drawings state, written on a place of each drawing naming places for it (地下室与
    水池迎水面 for 地下室外墙；地下室 on one drawing and 底板、外墙；水池 on another; not 筏板 alone)."""

    named = _places(finding.claim)
    placed = [places for places in (_places(str(part.wording.get("scope") or "")) for part in item.parts) if places]
    return bool(named and placed) and all(named & places for places in placed) and any(_states(finding, part) for part in item.parts)


def _held(item: _Item, findings: Sequence[_Finding]) -> bool:
    """Open findings record the item: one of them, or one finding each part of a requirement merged across drawings."""

    if any(_records(finding, item) for finding in findings):
        return True
    return bool(item.parts) and all(any(_records(finding, part) for finding in findings) for part in item.parts)


def _recorded(item: _Item, findings: Sequence[_Finding]) -> bool:
    """Whether open findings record the item; the ones pointing at it or naming its attribute without
    recording it go to ``same_place``: both first, then pointing, then naming; those naming its value first."""

    if _held(item, findings):
        return True
    near = []
    for position, finding in enumerate(findings):
        for part in item.parts or (item,):
            claims = _claims(finding, part)
            points = _points(finding, part)
            rank = 3 if claims and (points or _about(finding, part)) else 2 if points else 1 if claims else 0
            if rank:
                valued = any(terms.named_in(finding.codes, finding.text) for terms in (*part.values, part.terms) if terms)
                near.append((-rank, not valued, position, finding.title))
    item.same_place = list(dict.fromkeys(title for *_key, title in sorted(near)))[:SAME_PLACE_MAX]
    return False


def _clip(text: Any, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _anchor(rows: Sequence[Any], quote: Any, paragraph_id: Any, section: Any) -> dict[str, Any] | None:
    """The anchor review.findings.record accepts: a body quote of at most QUOTE_MAX characters found in the plan."""

    text = str(quote or "").strip()[:QUOTE_MAX].strip()
    found = find_quote(rows, text, str(paragraph_id or "").strip() or None) if text else None
    if found is None:
        return None
    return {"paragraph_id": found[0].paragraph_id, "section": str(section or "") or found[2], "quote": text}


def _card_anchor(rows: Sequence[Any], card: Mapping[str, Any]) -> dict[str, Any] | None:
    if card.get("source", "body") != "body":
        return None
    return _anchor(rows, card.get("quote"), card.get("paragraph_id"), card.get("section"))


def _own(cards: Iterable[Mapping[str, Any]]) -> frozenset[str]:
    return frozenset(str(card["paragraph_id"]) for card in cards if card.get("paragraph_id"))


_ANCHOR_SHORTEST = 12  # a quote cut around a word takes in the next clause until this long


def _clause_anchor(rows: Sequence[Any], row: Any, word: str = "") -> dict[str, Any] | None:
    """The clause of a plan row holding ``word`` (its first sentence without one) as an anchor."""

    text = str(row[1])
    if not word:
        return _anchor(rows, next((part for part in re.split(r"(?<=[。；;])", text) if part.strip()), ""),
                       row[0].paragraph_id, row[2])
    parts = re.split(r"(?<=[。；;，,])", text)
    start = next((place for place, part in enumerate(parts) if word in part), 0)
    quote, end = parts[start], start + 1
    while len(quote.strip()) < _ANCHOR_SHORTEST and end < len(parts):
        quote, end = quote + parts[end], end + 1
    return _anchor(rows, quote.strip().rstrip("，,"), row[0].paragraph_id, row[2])


def _section_anchor(rows: Sequence[Any], path: str) -> dict[str, Any] | None:
    """The first sentence of plan section ``path`` after its heading: where what the plan writes in an image of
    the section (a table pasted as a picture) is anchored."""

    heading = re.compile(rf"^\s*{re.escape(path)}(?![.\d])")
    for row in rows:
        if row[0].section_path == path and not heading.match(str(row[1])):
            return _clause_anchor(rows, row)
    return None


def _word_anchor(rows: Sequence[Any], words: Iterable[str]) -> tuple[str, dict[str, Any]] | None:
    """The clause of the plan's body writing one of ``words``, tried in turn, and the word: in the paragraph
    writing the word most often, the first of those."""

    for word in dict.fromkeys(word for word in words if word):
        writing = [row for row in rows if row[0].section_path and word in str(row[1])]
        for row in sorted(writing, key=lambda row: -str(row[1]).count(word)):
            anchor = _clause_anchor(rows, row, word)
            if anchor is not None:
                return word, anchor
    return None


def _in_sections(item: _Item, wanted: Sequence[str], section_of: Mapping[str, str]) -> bool:
    """Whether the item is written in one of the wanted plan sections (a section and its subsections); one
    the plan does not write anywhere is kept."""

    if not wanted or not (item.own or item.chapters):
        return True
    paths = [*(section_of.get(paragraph, "") for paragraph in item.own), *item.chapters]
    return any(path == prefix or path.startswith(f"{prefix}.") for path in paths for prefix in wanted)


def _hidden_note(outside: Sequence[_Item], section_of: Mapping[str, str], order: Sequence[str]) -> str:
    """One sentence on the items still to record that lie ``outside`` the sections asked for: how many, where,
    and that asking without the sections lists them. ``order`` is the plan's section paths, paragraph by
    paragraph. Topics left out are not counted: they follow the plan's type, and naming their items only
    invites a call for what the plan need not cover."""

    if not outside:
        return ""
    places = _places_of(outside, section_of, order)
    more = "等" if len(places) > HIDDEN_PLACES_MAX else ""
    where = f"写在方案第 {'、'.join(places[:HIDDEN_PLACES_MAX])} 节{more}、" if places else ""
    return (
        f"另有 {len(outside)} 条待记项因所限章节未列出（{where}不在所限章节内的 {len(outside)} 条），"
        "不限章节再调一次可看全部。"
    )


def _aside_note(aside: Sequence[_Item], section_of: Mapping[str, str], order: Sequence[str]) -> str:
    """One sentence on the plan-internal candidates still to record that the topics asked for do not bear on:
    how many and where, for a review of those sections."""

    if not aside:
        return ""
    places = _places_of(aside, section_of, order)
    more = "等" if len(places) > HIDDEN_PLACES_MAX else ""
    where = f"（在方案第 {'、'.join(places[:HIDDEN_PLACES_MAX])} 节{more}）" if places else ""
    return f"方案内部另有 {len(aside)} 条候选与所查主题无关，未列出{where}；审到这些章节时传 sections 再调。"


def _places_of(items: Sequence[_Item], section_of: Mapping[str, str], order: Sequence[str]) -> list[str]:
    """The outermost plan sections the items are written in, in the plan's order."""

    first: dict[str, int] = {}
    for number, path in enumerate(order):
        first.setdefault(path, number)
    paths = {path for item in items for path in (*(section_of.get(paragraph, "") for paragraph in item.own), *item.chapters) if path}
    return sorted(
        (path for path in paths if not any(path.startswith(f"{other}.") for other in paths)),
        key=lambda path: (first.get(path, len(first)), path),
    )


def _record_evidence(entries: Iterable[Any]) -> list[dict[str, Any]]:
    shown = []
    for entry in entries or ():
        if not isinstance(entry, Mapping) or not entry.get("drawing_id"):
            continue
        item = {key: entry[key] for key in ("drawing_id", "handles", "fact_refs", "note") if entry.get(key)}
        if entry.get("text") and "note" not in item:
            item["note"] = _clip(entry["text"], 120)
        shown.append(item)
    return shown[:EVIDENCE_MAX]


# --------------------------------------------------------------------------- the sources


def _requirement_items(found: Mapping[str, Mapping[str, Any]], rows: Sequence[Any], catalog: Mapping[str, Any]) -> list[_Item]:
    items: list[_Item] = []
    for position, (topic, listed) in enumerate(found.items()):
        nearest: dict[str, dict[str, Any]] = {}  # facet → the plan's first body clause of that facet
        pictured: dict[str, str] = {}  # facet → the plan section with the first image writing it
        for entry in listed["items"]:
            for card in entry.get("plan") or ():
                if card.get("source", "body") != "body" and card.get("section_path"):
                    pictured.setdefault(entry["facet"], str(card["section_path"]))
                anchor = _card_anchor(rows, card)
                if anchor is not None:
                    nearest.setdefault(entry["facet"], anchor)
                    break
        for entry in listed["items"]:
            verdict = entry["verdict"]
            if verdict not in (*_URGED, *_LEFT_TO_READER):
                continue
            urged = verdict in _URGED
            cards = entry.get("plan") or ()
            anchor = next((found for found in (_card_anchor(rows, card) for card in cards) if found), None)
            note = ""
            image = next((str(card["section_path"]) for card in cards
                          if card.get("source", "body") != "body" and card.get("section_path")), "")
            if anchor is None and image:
                anchor = _section_anchor(rows, image)
                note = f"方案写在第 {image} 节的图片里，锚点引该节正文" if anchor else ""
            if anchor is None and entry["facet"] in nearest:
                anchor, note = nearest[entry["facet"]], f"借用方案写“{entry['facet']}”的同类条文作锚点（本项方案未写到）"
            if anchor is None and entry["facet"] in pictured:
                anchor = _section_anchor(rows, pictured[entry["facet"]])
                note = f"借用方案第 {pictured[entry['facet']]} 节（图片写“{entry['facet']}”）的正文作锚点（本项方案未写到）" if anchor else ""
            if anchor is None:
                found = _word_anchor(rows, (entry["facet"], *_TITLE_WORDS.get(entry["facet"], ()), *_TOPIC_PLACES.get(topic, ())))
                if found is not None:
                    anchor, note = found[1], f"借用方案写到“{found[0]}”的句子作锚点（本项方案未写到）"
            if anchor is None:
                note = "方案正文没有可引的同类条文：plan_anchor 引本主题相关章节的原文（先 plan.read）"
            said = _SAID[verdict]
            applicable = entry.get("if_applicable") or {}
            if applicable.get("record_as"):
                said += f"；适用时按 {applicable['verdict']} 记 {applicable['record_as']}"
            what = f"{listed['label']}·{entry['facet']}：图纸要求 {entry['requirement']}（{entry['scope']}），{said}"
            if entry.get("note"):
                what += f"；{entry['note']}"
            value, objects = _terms(entry["requirement"], every=True), _objects(entry["scope"])
            written = tuple(group for card in cards if verdict in (PLAN_COVERS_SUBSET, STATED_DIFFERENT)
                            and card.get("verdict") == verdict for group in _objects(str(card.get("scope") or "")))
            evidence = _record_evidence(entry.get("evidence"))
            items.append(_Item(
                group=topic, source=REQUIREMENTS_AGAINST_PLAN_ID, ref=f"{topic} 第 {entry['item']} 项", verdict=verdict,
                what=_clip(what, TEXT_MAX), urged=urged,
                category=RECORD_AS.get(verdict) if urged else None,
                severity=_SEVERITY.get(verdict, "medium") if urged else None,
                anchor=anchor, anchor_note=note, evidence=evidence,
                own=_own(cards), cites=_cites(entry.get("evidence") or (), catalog),
                terms=value, attribute=_terms(entry["facet"], loose=True), titled=_titled(entry["facet"], value, listed["label"]),
                others=tuple(other for other in (_TOPICS[topic].facets if topic in _TOPICS else ())
                             if other not in entry["facet"] and entry["facet"] not in other),
                objects=objects, own_object=not objects, written=written, order=(1, position, entry["item"]),
                wording={"facet": entry["facet"], "requirement": entry["requirement"], "scope": entry["scope"],
                         "said": said, "note": entry.get("note") or "",
                         "plan_said": next((str(card["said"]) for card in cards if card.get("said")), ""),
                         "drawings": [str(row["drawing_id"]) for row in evidence],
                         "if_applicable": str(applicable.get("record_as") or "")},
                identity=f"{topic}|{entry['facet']}|{entry['requirement']}|{entry['scope']}|{verdict}",
                same=(topic, entry["facet"], verdict, tuple(sorted(value.codes)), tuple(sorted(value.words))),
                reach=_reach(entry["scope"]), only=frozenset(entry.get("only") or ()),
            ))
    said: dict[tuple[str, str], set[str]] = {}
    for item in items:
        said.setdefault((item.group, item.wording["facet"]), set()).update(_code_terms(item.wording["plan_said"], drawn=False))
    return _one_each([replace(item, said=frozenset(said[(item.group, item.wording["facet"])])) for item in items])


def _meet(one: _Item, other: _Item) -> bool:
    """One requirement stated on two drawings: the same topic, facet, verdict and value, and scopes one of which
    narrows the other (see _Reach.meets)."""

    return bool(one.same) and one.same == other.same and any(
        mine.reach is not None and theirs.reach is not None and mine.reach.meets(theirs.reach)
        for mine in one.parts or (one,) for theirs in other.parts or (other,)
    )


def _one_each(items: Sequence[_Item]) -> list[_Item]:
    """A requirement several drawings state (迎水面 50mm in a general note and again for the walls of a pit) is one
    item listing the drawings; each drawing's statement stays a part of it (see _records)."""

    groups: list[list[_Item]] = []
    for item in items:
        joined = [group for group in groups if any(_meet(item, other) for other in group)]
        for group in joined[1:]:
            joined[0].extend(group)
            groups.remove(group)
        if joined:
            joined[0].append(item)
        else:
            groups.append([item])
    return [group[0] if len(group) == 1 else _merge(group) for group in groups]


def _merge(group: Sequence[_Item]) -> _Item:
    parts = tuple(part for item in group for part in (item.parts or (item,)))
    parts = tuple(sorted({part.identity: part for part in parts}.values(), key=lambda part: part.order))
    first = parts[0]
    evidence: dict[str, dict[str, Any]] = {}
    for part in parts:
        for entry in part.evidence:
            evidence.setdefault(str(entry.get("drawing_id")), entry)
    anchored = next((part for part in parts if part.anchor is not None and not part.anchor_note), None) \
        or next((part for part in parts if part.anchor is not None), first)
    places = [(str(part.wording.get("scope") or ""), [str(drawing) for drawing in part.wording.get("drawings") or ()])
              for part in parts]
    drawings = list(dict.fromkeys(drawing for _scope, sheets in places for drawing in sheets))
    shown = "；".join(f"{'、'.join(sheets) or '图纸'}：{scope}" for scope, sheets in places)
    wording = dict(first.wording)
    wording.update(places=places, drawings=drawings)
    label = first.what.split("：", 1)[0]
    what = f"{label}：图纸要求 {first.wording.get('requirement')}，{len(drawings)} 张图写同一要求（{shown}），{first.wording.get('said')}"
    numbers = [re.sub(r"^\S+ 第 | 项$", "", part.ref) for part in parts]
    return replace(
        first, ref=f"{first.group} 第 {'、'.join(numbers)} 项", what=_clip(what, TEXT_MAX),
        anchor=anchored.anchor, anchor_note=anchored.anchor_note, evidence=list(evidence.values())[:EVIDENCE_MAX],
        own=frozenset().union(*(part.own for part in parts)), cites=frozenset().union(*(part.cites for part in parts)),
        order=min(part.order for part in parts), same_place=[], wording=wording,
        identity="+".join(sorted(part.identity for part in parts)), parts=parts,
    )


def _member_refs(findings: Sequence[Mapping[str, Any]], index: Any) -> list[str]:
    """Member facts (marked slabs, columns, column-table rows) the open findings cite, first cited first."""

    refs: dict[str, str] = {}
    for record in findings:
        for entry in record.get("evidence") or ():
            for ref in (entry.get("fact_refs") or ()) if isinstance(entry, Mapping) else ():
                key = _fact_key(ref)
                if key in refs:
                    continue
                fact = index.get(str(ref)) if index is not None else None
                if isinstance(fact, Mapping) and str(fact.get("fact_kind") or "") in _MEMBER_KINDS:
                    refs[key] = str(ref)
    return list(refs.values())


def _member_items(cards: Sequence[Mapping[str, Any]], rows: Sequence[Any], catalog: Mapping[str, Any]) -> list[_Item]:
    items: list[_Item] = []
    for position, card in enumerate(cards):
        mark = str(card.get("mark") or "")
        name = mark or str(card.get("member") or "构件")
        mentions = [found for found in (_anchor(rows, item.get("quote"), item.get("paragraph_id"), item.get("section"))
                                        for item in card.get("plan_mentions") or ()) if found]
        fact = f"f:{_fact_key(card.get('fact_ref'))}"
        for number, entry in enumerate(card.get("items") or (), 1):
            verdict = entry["verdict"]
            if verdict not in (*_MEMBER_RECORD_AS, NEEDS_REVIEW):
                continue
            urged = verdict in _MEMBER_RECORD_AS
            cards_said = entry.get("plan") or ()
            anchor = next((found for found in (_card_anchor(rows, said) for said in cards_said) if found), None)
            note = ""
            if anchor is None and mentions:
                anchor, note = mentions[0], f"借用方案写到{name}或同类构件的句子作锚点"
            elif anchor is None:
                note = f"方案正文没有写到{name}的句子：plan_anchor 引相关章节的原文（先 plan.read）"
            what = f"{name}（{card.get('member') or '构件'}）{entry['parameter']}：图纸 {entry['drawing_value']}，{_SAID[verdict]}"
            if entry.get("note"):
                what += f"；{entry['note']}"
            items.append(_Item(
                group=MEMBERS, source=MEMBER_AGAINST_PLAN_ID, ref=f"{name}·{entry['parameter']}", verdict=verdict,
                what=_clip(what, TEXT_MAX), urged=urged,
                category=_MEMBER_RECORD_AS.get(verdict), severity=_SEVERITY.get(verdict, "medium") if urged else None,
                anchor=anchor, anchor_note=note, evidence=_record_evidence(entry.get("evidence")),
                own=_own(cards_said), cites=_cites(entry.get("evidence") or (), catalog) | {fact},
                terms=_Terms(), attribute=_terms(entry["parameter"], loose=True), titled=_titled(entry["parameter"]),
                marks=(_mark_key(mark),) if mark else (), order=(2, position, number),
                wording={"name": name, "member": card.get("member") or "构件", "parameter": entry["parameter"],
                         "value": entry["drawing_value"], "said": _SAID[verdict], "note": entry.get("note") or "",
                         "plan_said": next((str(said["said"]) for said in cards_said if said.get("said")), "")},
                identity=f"{name}|{card.get('fact_ref') or ''}|{entry['parameter']}|{verdict}",
            ))
    return items


def _practice_topic(*texts: str) -> tuple[str, tuple[str, ...]]:
    """The requirement topic the first of ``texts`` naming one names most, with its words; a word of two
    characters or more (焊 or 孔 alone names no practice). ("", ()) for none."""

    for text in texts:
        count, _first, topic, words = max(
            (len(words), -position, key, words) for position, (key, reader) in enumerate(_TOPICS.items())
            for words in [[match.group(0) for match in reader.quick.finditer(text) if len(match.group(0)) >= 2]]
        )
        if count:
            return topic, tuple(dict.fromkeys(words))
    return "", ()


def _wall_items(rows: Sequence[Any], walls: Sequence[Mapping[str, Any]], topics: Sequence[str],
                catalog: Mapping[str, Any]) -> list[_Item]:
    """A practice the plan sizes by 墙厚, bound to none of the walls the wall tool verified
    (``wall_hints.unbound_sizes``): one item each, citing those walls, under the topic its clause names most
    (else its sentence, else its paragraph) when that topic is one of ``topics``."""

    found = unbound_sizes([(row[0].paragraph_id, str(row[1])) for row in rows], walls)
    if not found:
        return []
    by_drawing: dict[str, list[Mapping[str, Any]]] = {}
    for wall in walls:
        if wall.get("mark"):
            by_drawing.setdefault(str(wall["drawing_id"]), []).append(wall)

    def sized(wall: Mapping[str, Any]) -> str:
        return f"{wall['mark']}厚{wall['thickness_mm']}mm" if wall.get("thickness_mm") else str(wall["mark"])

    named = "；".join(
        f"{group[0].get('drawing') or drawing} {'、'.join(map(sized, group))}"
        + (f"（{group[0]['level']}）" if group[0].get("level") else "")
        for drawing, group in by_drawing.items()
    )
    evidence = [{"drawing_id": drawing, "handles": [handle for wall in group for handle in (wall.get("handles") or ())[:2]][:6],
                 "note": _clip(f"墙工具已核对：{named}", 120)} for drawing, group in by_drawing.items()][:EVIDENCE_MAX]
    marks = tuple(dict.fromkeys(_mark_key(re.sub(r"[（(].*", "", str(wall["mark"]))) for group in by_drawing.values() for wall in group))
    texts = {row[0].paragraph_id: row for row in rows}
    items: list[_Item] = []
    for number, (paragraph, sentence, clause) in enumerate(found, 1):
        row = texts[paragraph]
        topic, words = _practice_topic(clause, sentence, str(row[1]))
        if topic not in topics:
            continue
        device = "、".join(words)
        title = _fits(f"{device}按墙厚的做法未落到图纸的墙（{'、'.join(str(wall['mark']) for group in by_drawing.values() for wall in group)}）",
                      _TITLE_MAX, f"{device}按墙厚的做法未落到图纸的墙")
        wording = {
            "title": title, "label": _clip(f"{device}未落到墙", _LABEL_MAX),
            "reason": f"方案写“{clause}”，按墙厚定尺寸，却没写用于哪些墙（墙号、墙厚、标高段）；墙工具已核对图纸的墙：{named}。",
            "suggestion": f"写明{device}做法用于哪些墙，按图纸的墙（{named}）分别给出尺寸。",
        }
        items.append(_Item(
            group=topic, source=WALL_TOOL, ref=f"墙 {number}", verdict=PLAN_SCOPE_UNBOUND,
            what=_clip(f"方案按墙厚写{device}做法（{clause}），没写用于哪些墙；墙工具已核对的图纸墙：{named}", TEXT_MAX),
            urged=True, category=_MEMBER_RECORD_AS[PLAN_SCOPE_UNBOUND], severity="medium",
            anchor=_anchor(rows, clause, paragraph, row[2]), anchor_note="", evidence=evidence,
            own=frozenset({paragraph}), cites=_cites(evidence, catalog), terms=_Terms(),
            attribute=_terms(device, loose=True), titled=_Terms(words=("墙厚",)), marks=marks,
            order=(1, len(TOPICS), number), wording=wording, identity=f"walls|{paragraph}|{clause}|{'、'.join(marks)}",
        ))
    return items


def _overview_items(data: Mapping[str, Any], rows: Sequence[Any], catalog: Mapping[str, Any]) -> list[_Item]:
    claims = {item.get("id"): item for item in data.get("items") or () if isinstance(item, Mapping)}
    items: list[_Item] = []
    for number, row in enumerate(data.get("to_record") or (), 1):
        finding = row.get("finding") or {}
        given = finding.get("plan_anchor") or {}
        named = [claims[claim] for claim in row.get("claims") or () if claim in claims]
        placed = _own([given, *(claim.get("plan") or {} for claim in named)])
        items.append(_Item(
            group=OVERVIEW, source=OVERVIEW_ID, ref=f"to_record 第 {number} 条", verdict=str(row.get("verdict") or ""),
            what=_clip(f"{finding.get('title')}：{finding.get('reason')}", TEXT_MAX), urged=True,
            category=finding.get("category"), severity=finding.get("severity"),
            anchor=_anchor(rows, given.get("quote"), given.get("paragraph_id"), given.get("section")), anchor_note="",
            evidence=_record_evidence(finding.get("evidence")), own=placed,
            cites=_cites(finding.get("evidence") or (), catalog), terms=_Terms(),
            attribute=_terms(*(str(claim.get("claim") or "") for claim in named), loose=True) if named
            else _terms(str(finding.get("title") or ""), loose=True),
            titled=_Terms(words=(compact_text(str(finding["title"])),) if finding.get("title") else ()),
            order=(0, 0, number),
            wording={key: finding[key] for key in ("title", "label", "reason", "suggestion") if finding.get(key)},
            identity=f"to_record|{row.get('verdict') or ''}|{'、'.join(map(str, row.get('claims') or ()))}|{finding.get('title') or ''}",
            against_drawings=finding.get("category") != INTERNAL,
        ))
    for number, claim in enumerate(claims.values(), 1):
        if claim.get("verdict") != OVERVIEW_NEEDS_REVIEW:
            continue
        plan = claim.get("plan") or {}
        evidence = _record_evidence(claim.get("evidence"))
        items.append(_Item(
            group=OVERVIEW, source=OVERVIEW_ID, ref=f"items {claim.get('id')}", verdict=NEEDS_REVIEW,
            what=_clip(f"{claim.get('claim')}：{claim.get('verdict_text')}；{claim.get('reason')}", TEXT_MAX), urged=False,
            category=None, severity=None,
            anchor=_anchor(rows, plan.get("quote"), plan.get("paragraph_id"), plan.get("section")), anchor_note="",
            evidence=evidence, own=_own([plan]), cites=_cites(evidence, catalog), terms=_Terms(),
            attribute=_terms(str(claim.get("claim") or ""), loose=True), order=(0, 1, number),
            wording={"claim": str(claim.get("claim") or ""), "verdict_text": str(claim.get("verdict_text") or ""),
                     "reason": str(claim.get("reason") or "")},
            identity=f"claim|{claim.get('id')}|{claim.get('claim') or ''}",
        ))
    return items


def _scan_items(candidates: Sequence[Mapping[str, Any]], rows: Sequence[Any], overview: str) -> list[_Item]:
    """``overview`` is the section path of the plan's overview chapter, which the wording candidates are judged
    against; their ``basis`` (the overview line they contradict) counts as one of their places."""

    section_of = {row[0].paragraph_id: row[0].section_path for row in rows}
    items: list[_Item] = []
    for number, candidate in enumerate(candidates, 1):
        kind = str(candidate.get("kind") or "")
        values = [value for value in candidate.get("values") or () if isinstance(value, Mapping)]
        places = [*(candidate.get("places") or ()), *(place for value in values for place in value.get("places") or ()),
                  *([candidate["basis"]] if isinstance(candidate.get("basis"), Mapping) else [])]
        anchor = next((found for found in (
            _anchor(rows, place.get("quote"), place.get("paragraph_id"), place.get("section")) for place in places
        ) if found), None)
        words = tuple(dict.fromkeys(str(candidate[key]) for key in ("text", "word", "material") if candidate.get(key)))
        if kind == KIND_VALUES:
            spread = tuple(
                _terms(str(value.get("value") or ""), words=False, every=True) or _terms(str(value.get("value") or ""), every=True)
                for value in values
            )
            terms = _Terms()
        else:
            spread = ()
            terms = _terms(*words, str(candidate.get("quantity") or ""), *(str(value.get("value") or "") for value in values))
            terms = terms or _terms(str(candidate.get("statement") or ""), words=False)
        urged = not candidate.get("needs_review")
        items.append(_Item(
            group=INTERNAL, source=CONSISTENCY_ID, ref=f"候选 {number}（{kind}）", verdict="candidate" if urged else NEEDS_REVIEW,
            what=_clip(candidate.get("statement"), TEXT_MAX), urged=urged,
            category=INTERNAL if urged else None,
            severity=("low" if kind in _LOW_SCAN_KINDS else "medium") if urged else None,
            anchor=anchor, anchor_note="" if anchor else "候选原文不在正文段落里：先 plan.read 找到正文里的那句再引",
            evidence=[], own=_own(places),
            chapters=frozenset({overview}) if kind == KIND_OVERVIEW and overview else frozenset(),
            cites=frozenset(), terms=terms, values=spread, words=words if kind in _WORD_KINDS else (),
            order=(3, 0, number),
            wording={"statement": str(candidate.get("statement") or ""), "kind": kind},
            identity=f"{kind}|{candidate.get('statement') or ''}", against_drawings=False,
            bears=_bears(candidate, [section_of.get(paragraph, "") for paragraph in _own(places)], overview),
        ))
    return items


_DESCRIBED = ("statement", "parameter", "object", "condition", "when", "column", "word", "text", "quantity", "material")


def _bears(candidate: Mapping[str, Any], paths: Sequence[str], overview: str) -> frozenset[str]:
    """The topics a scan candidate bears on: the overview, a placeholder, wording at odds with the overview or
    what the overview chapter writes; a requirement topic, its words in the candidate's own description (the
    quotes are the plan's words and are not searched)."""

    described = "\n".join([*(str(candidate.get(key) or "") for key in _DESCRIBED),
                           *(str(value.get("value") or "") for value in candidate.get("values") or () if isinstance(value, Mapping))])
    found = {key for key, topic in _TOPICS.items() if topic.quick.search(described)}
    if candidate.get("kind") in (KIND_PLACEHOLDER, KIND_OVERVIEW) or (
            overview and any(path == overview or path.startswith(f"{overview}.") for path in paths)):
        found.add(OVERVIEW)
    return frozenset(found)


# --------------------------------------------------------------------------- recording by key


_lists: OrderedDict[tuple[str, str, str], dict[str, _Item]] = OrderedDict()  # (project, session, plan) → key → item
_lists_lock = threading.Lock()


def _keyed(entry_id: str, items: Sequence[_Item], listed_for: tuple[str, str, str] | None = None) -> list[_Item]:
    """Give each item its key: "P" and KEY_SIZE characters of a hash of the plan, the item's source and what it
    says (not where the source lists it, which changes with the drawings asked for), so a key stays the same
    across pages, filters, drawings and calls; longer where two would meet. A requirement this session's list
    already holds under a key (the same one stated on drawings asked for in another call) keeps that key, and
    two requirements taking one key that way are one item."""

    with _lists_lock:
        known = list((_lists.get(listed_for) or {}).values()) if listed_for is not None else []
    taken: dict[str, str] = {}
    keyed: dict[str, _Item] = {}
    for item in items:
        earlier = next((other for other in known if other.key and _meet(item, other)), None)
        if earlier is not None:
            if earlier.key in keyed:
                keyed[earlier.key] = _merge([keyed[earlier.key], item])
            else:
                keyed[earlier.key] = item
            keyed[earlier.key].key = earlier.key
            taken[earlier.key] = item.identity
            continue
        digest = int.from_bytes(hashlib.sha256(f"{entry_id}\n{item.source}\n{item.identity or item.ref}".encode()).digest(), "big")
        code = "".join(_KEY_ALPHABET[(digest >> (5 * place)) & 31] for place in range(20))
        size = KEY_SIZE
        while f"P{code[:size]}" in taken and taken[f"P{code[:size]}"] != item.identity and size < len(code):
            size += 1
        item.key = f"P{code[:size]}"
        taken[item.key] = item.identity
        keyed[item.key] = item
    return list(keyed.values())


def _remember(place: tuple[str, str, str], items: Iterable[_Item]) -> None:
    """Keep the items listed under their keys; a requirement listed again under its key from other drawings
    is kept as one item of both."""

    with _lists_lock:
        known = _lists.pop(place, {})
        for item in items:
            if not item.key:
                continue
            earlier = known.get(item.key)
            known[item.key] = _merge([earlier, item]) if earlier is not None and earlier.same and _meet(earlier, item) \
                and earlier.identity != item.identity else item
            known[item.key].key = item.key
        _lists[place] = known
        while len(_lists) > LISTS_MAX:
            _lists.popitem(last=False)


def _fits(text: str, limit: int, *shorter: str) -> str:
    return next((option for option in (text, *shorter) if option and len(option) <= limit), _clip(text, limit))


def _plain(note: Any) -> str:
    """A source's note, unless it carries a tool's field or verdict names."""

    note = str(note or "").strip()
    return "" if re.search(r"[a-z]+_[a-z_]+", note) else note


def _requirement_wording(item: _Item) -> dict[str, str]:
    wording = item.wording
    facet, value, scope = str(wording["facet"]), str(wording["requirement"]), str(wording["scope"])
    where = "" if scope.startswith(_UNSCOPED) else scope
    first = where.split("；")[0].strip()
    plan = str(wording.get("plan_said") or "")
    if item.verdict == STATED_DIFFERENT:
        title = _fits(f"{facet}与图纸不符：图纸{value}{f'，方案{plan}' if plan else ''}（{first}）" if first
                      else f"{facet}与图纸不符：图纸{value}{f'，方案{plan}' if plan else ''}",
                      _TITLE_MAX, f"{facet}与图纸不符：图纸{value}（{first}）", f"{facet}与图纸不符：图纸{value}")
        label, suggestion = f"{facet}与图纸不符", f"按图纸把{f'{where}的' if where else ''}{facet}改为{value}"
    elif item.verdict == PLAN_COVERS_SUBSET:
        title = _fits(f"{facet}{value}方案只写了部分范围（图纸用于{first}）" if first else f"{facet}{value}方案只写了部分范围",
                      _TITLE_MAX, f"{facet}{value}方案只写了部分范围")
        label, suggestion = f"{facet}范围不全", f"按图纸补全{facet}{value}的适用范围{f'：{where}' if where else ''}"
    elif item.verdict == PLAN_SCOPE_UNBOUND:
        title = _fits(f"方案的{facet}{value}未写明用于{first.replace('、', '和') or '哪些构件或部位'}",
                      _TITLE_MAX, f"方案的{facet}{value}未写明用于哪些构件或部位")
        label, suggestion = f"{facet}部位未写明", f"写明{facet}{value}用于{where or '哪些构件或部位'}"
    elif item.verdict in _LEFT_TO_READER:
        title = _fits(f"{facet}{value}（{first}）方案写法需核对" if first else f"{facet}{value}方案写法需核对",
                      _TITLE_MAX, f"{facet}{value}方案写法需核对")
        label, suggestion = f"{facet}需核对", f"核对图纸的{facet}{value}{f'（{where}）' if where else ''}，在方案中写明"
    else:
        title = _fits(f"方案未写{facet}{value}（{first}）" if first else f"方案未写{facet}{value}",
                      _TITLE_MAX, f"方案未写{first}{facet}", f"方案未写{facet}")
        label, suggestion = f"{facet}未写", f"按图纸补写{facet}{value}{f'（{where}）' if where else ''}"
    note = _plain(wording.get("note"))
    also = "、".join(f"{'、'.join(sheets)}{f'（用于{scope}）' if not scope.startswith(_UNSCOPED) else ''}"
                    for scope, sheets in list(wording.get("places") or ())[1:])
    reason = (f"图纸要求{facet}为{value}{f'，用于{where}' if where else ''}"
              f"{f'；{also} 写同一要求' if also else ''}；{_SAID[item.verdict]}{f'（{note}）' if note else ''}。")
    return {"title": title, "label": label, "reason": reason, "suggestion": suggestion}


def _member_wording(item: _Item) -> dict[str, str]:
    wording = item.wording
    name, member, parameter, value = (str(wording[key]) for key in ("name", "member", "parameter", "value"))
    plan = str(wording.get("plan_said") or "")
    if item.verdict == STATED_DIFFERENT:
        title = _fits(f"{name}{parameter}与图纸不符：图纸{value}{f'，方案{plan}' if plan else ''}", _TITLE_MAX,
                      f"{name}{parameter}与图纸不符：图纸{value}")
        label, suggestion = f"{name}{parameter}不符", f"按图纸把{name}的{parameter}改为{value}"
    elif item.verdict == PLAN_SCOPE_UNBOUND:
        title = _fits(f"方案的{parameter}未写明用于{name}（图纸{value}）", _TITLE_MAX, f"方案的{parameter}未写明用于{name}")
        label, suggestion = f"{name}{parameter}未对应", f"写明{name}的{parameter}{value}"
    elif item.verdict in _LEFT_TO_READER:
        title = _fits(f"{name}{parameter}方案写法需核对（图纸{value}）", _TITLE_MAX, f"{name}{parameter}方案写法需核对")
        label, suggestion = f"{name}{parameter}需核对", f"核对{name}的{parameter}（图纸{value}），在方案中写明"
    else:
        title = _fits(f"方案未写{name}{parameter}（图纸{value}）", _TITLE_MAX, f"方案未写{name}{parameter}")
        label, suggestion = f"{name}{parameter}未写", f"在方案中写明{name}的{parameter}{value}"
    note = _plain(wording.get("note"))
    reason = f"图纸中{name}（{member}）的{parameter}为{value}；{_SAID[item.verdict]}{f'（{note}）' if note else ''}。"
    return {"title": title, "label": label, "reason": reason, "suggestion": suggestion}


def _scan_wording(item: _Item) -> dict[str, str]:
    """A candidate's statement as the reason; the title is the statement without its asides in brackets (the
    sections, the counts), as many whole clauses as fit."""

    statement = str(item.wording.get("statement") or item.what)
    plain = re.sub(r"\s*（[^（）]*）", "", statement).strip()
    clauses = [clause for clause in re.split(r"(?<=[：:；;。])", plain) if clause.strip()]
    title = ""
    for clause in clauses:
        if len(title + clause) > _TITLE_MAX:
            break
        title += clause
    title = (title or plain).rstrip("：:；;。")
    head = re.split(r"[：:；;，,。]", plain, maxsplit=1)[0].strip()
    return {"title": title, "label": head, "reason": statement, "suggestion": "核对两处原文后统一方案里的写法"}


def _review_category(item: _Item) -> str:
    """The category of an item left to a reader that the reader confirmed: a plan-internal candidate stays
    plan-internal; a template note confirmed to apply takes the record_as it would have; others need confirming."""

    if not item.against_drawings:
        return INTERNAL
    return str(item.wording.get("if_applicable") or "") or "needs_confirmation"


def accepted(
    item: _Item, *, title: str = "", severity: str = "", reason: str = "", unsure: bool = False,
) -> dict[str, Any]:
    """The finding review.findings.record writes for a pending item recorded by its key: the item's category,
    severity, anchor and evidence (an item left to a reader: see _review_category, medium); its title, label,
    reason and suggestion worded from what its source says, the title, severity and reason the caller gave
    instead. One the caller is ``unsure`` of, with no reading against it, is recorded as needs_confirmation
    when it cites the drawings (a plan-internal one, citing none, keeps its category)."""

    if item.source == REQUIREMENTS_AGAINST_PLAN_ID:
        wording = _requirement_wording(item)
    elif item.source == MEMBER_AGAINST_PLAN_ID:
        wording = _member_wording(item)
    elif item.source == OVERVIEW_ID and not item.urged:
        claim = str(item.wording.get("claim") or "")
        wording = {"title": f"方案“{claim}”需对照图纸核对", "label": _clip(claim, _LABEL_MAX),
                   "reason": "；".join(str(item.wording.get(key) or "") for key in ("verdict_text", "reason") if item.wording.get(key)),
                   "suggestion": "按图纸核对后写明取值与依据"}
    elif item.source in (OVERVIEW_ID, WALL_TOOL):
        wording = {key: str(item.wording.get(key) or "") for key in ("title", "label", "reason", "suggestion")}
    else:
        wording = _scan_wording(item)
    limits = {"title": _TITLE_MAX, "label": _LABEL_MAX, "reason": _REASON_MAX, "suggestion": _SUGGESTION_MAX}
    wording = {key: _clip(text, limits[key]) for key, text in wording.items() if text}
    if title:
        wording["title"], wording["label"] = title, _clip(title, _LABEL_MAX)
    if reason:
        wording["reason"] = reason
    category = "needs_confirmation" if unsure and item.evidence else item.category or _review_category(item)
    finding: dict[str, Any] = {
        **wording, "category": category, "severity": severity or item.severity or "medium",
        "evidence": [dict(entry) for entry in item.evidence], "source_finding_id": ACCEPT_SOURCE + item.key,
    }
    if item.anchor:
        finding["plan_anchor"] = dict(item.anchor)
    return finding


def list_project(findings_store: Any, context: Any) -> str:
    """The project a session's pending lists are kept under, as review.findings.record names it."""

    return str(getattr(findings_store, "project_ref", "") or getattr(_context_scope(context), "project_ref", "") or "")


def pending_item(project_ref: str, session_ref: str, entry_id: str, key: str) -> _Item | None:
    """The item listed under ``key`` for the plan in this session; KeyError when the session has no list for
    the plan (none asked for, or the bridge restarted since)."""

    with _lists_lock:
        known = _lists.get((project_ref, session_ref, entry_id))
    if known is None:
        raise KeyError(entry_id)
    return known.get(str(key or "").strip().upper())


def recorded_by(item: _Item, records: Iterable[Mapping[str, Any]], catalog: Mapping[str, Any]) -> str:
    """The title of an open finding already recording the item, or ""."""

    return next((finding.title for finding in (_finding(record, catalog) for record in records)
                 if _records(finding, item)), "")


def unrecorded_keys(
    project_ref: str, session_ref: str, entry_id: str, records: Iterable[Mapping[str, Any]], catalog: Mapping[str, Any],
) -> list[str]:
    """The keys of the items still to record that this session's lists for the plan gave and no open finding
    records yet; none when the session has no list."""

    with _lists_lock:
        known = list((_lists.get((project_ref, session_ref, entry_id)) or {}).values())
    findings = [_finding(record, catalog) for record in records]
    return [item.key for item in sorted(known, key=_order) if item.urged and not _held(item, findings)]


# --------------------------------------------------------------------------- response


def _shown(item: _Item, number: int) -> dict[str, Any]:
    shown: dict[str, Any] = {"n": number, "topic": item.group, "source": item.source, "ref": item.ref,
                             "verdict": item.verdict, "what": item.what}
    if item.key:
        shown["key"] = item.key
    if item.category:
        shown["category"] = item.category
    if item.severity:
        shown["severity"] = item.severity
    if item.anchor:
        shown["plan_anchor"] = item.anchor
    if item.anchor_note:
        shown["anchor_note"] = item.anchor_note
    if item.evidence:
        shown["evidence"] = item.evidence
    if item.same_place:
        shown["same_place"] = item.same_place
    return shown


def _order(item: _Item) -> tuple[Any, ...]:
    return (not item.urged, _SEVERITY_RANK.get(str(item.severity), 9), item.order)


def _respond(
    entry_id: str, listed: list[_Item], recorded: int, open_count: int, checked: list[dict[str, Any]],
    warnings: list[str], offset: int, limit: int,
) -> dict[str, Any]:
    urged = sum(item.urged for item in listed)
    left = len(listed) - urged

    def build(count: int) -> dict[str, Any]:
        page = listed[offset:offset + count]
        shown = [_shown(item, offset + index + 1) for index, item in enumerate(page)]
        following = offset + len(page)
        next_offset = following if following < len(listed) else None
        notes = list(warnings)
        if any(item.same_place for item in page):
            notes.append("same_place 是指向同一处或写到同一属性的已记问题，但它没写到这一项的对象、属性与取值，这一项仍按 key 记入。")
        if next_offset is not None:
            notes.append(f"还有 {len(listed) - following} 项，用 offset={following} 继续。")
        data: dict[str, Any] = {
            "inbox_entry_id": entry_id,
            "pending": [entry for entry, item in zip(shown, page) if item.urged],
            "review": [entry for entry, item in zip(shown, page) if not item.urged],
            "counts": {"pending": urged, "review": left, "recorded": recorded, "open_findings": open_count},
            "checked": checked,
            "next_offset": next_offset,
        }
        refs = empty_refs()
        refs["facts"] = list(dict.fromkeys(
            ref for item in page for entry in item.evidence for ref in entry.get("fact_refs") or ()
        ))
        summary = (
            f"待记项 {urged} 条、待复核项 {left} 条（问题库已写到的 {recorded} 条已扣除）：待记项的 key 全部一次传进 "
            "review.findings.record 的 accept_pending（之前自己记过问题也照传，主题外的也传）。"
            if listed else f"核对工具给出的可记问题都已在问题库里（已记 {recorded} 条），可以上图。"
        )
        if listed:
            notes.append(
                "列出的项问题库都还没写到（已记问题写到同一对象、属性与取值的才算记过）。待记项有锚点与证据，没读到反证就记入，"
                "拿不准的也记、带 needs_confirmation: true；只有读原文找到反证（方案别处写对了、对象或工况不同）才不传。"
                "待复核项读原文能确认的，按 key 传进 accept_pending 并带一句 reason（读原文后的判断），确认不了的不传；"
                "不记的不必在答复里逐条说明；处理完用 ui.reveal_findings 上图。"
            )
        wrap = wrap_truncated if next_offset is not None else wrap_ok
        return wrap(
            PENDING_ID, summary, data,
            counts=empty_counts(total=len(listed), returned=len(page), truncated=next_offset is not None),
            refs=refs, warnings=notes, next_hints=NEXT_HINTS,
        )

    count = min(limit, max(len(listed) - offset, 0))
    envelope = build(count)
    while count > 1 and host_rendered_bytes(envelope) > RESPONSE_BUDGET:
        count -= 1
        envelope = build(count)
    return envelope


@dataclass(frozen=True)
class _Answered:
    """What one request answered, against the plan's open findings (id and revision) it was answered for."""

    findings: tuple[tuple[str, int], ...]
    limit: int
    counts: Mapping[str, Any]
    next_offset: int | None


def _unchanged(entry_id: str, last: _Answered) -> dict[str, Any]:
    urged, left = int(last.counts.get("pending") or 0), int(last.counts.get("review") or 0)
    summary = (
        f"和上次相同：本会话上次同样调用之后问题库没有变化，清单仍是待记项 {urged} 条、待复核项 {left} 条，不再重复列出。"
        "先把上次列出的项处理完（待记项用 review.findings.record 落库）；处理完就用 ui.reveal_findings 上图。"
        if urged or left else "和上次相同：问题库没有变化，核对工具给出的可记问题都已在问题库里，可以上图。"
    )
    data = {
        "inbox_entry_id": entry_id, "unchanged": True, "pending": [], "review": [], "counts": dict(last.counts),
        "checked": [], "next_offset": last.next_offset,
    }
    notes = [f"上次这一页之后还有项，用 offset={last.next_offset} 继续。"] if last.next_offset is not None else []
    return wrap_ok(
        PENDING_ID, summary, data, counts=empty_counts(total=0, returned=0, truncated=False), refs=empty_refs(),
        warnings=notes, next_hints=NEXT_HINTS,
    )


# --------------------------------------------------------------------------- the capability


def findings_pending_spec() -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=PENDING_ID,
        version="1.0.0",
        category="deterministic_compute",
        discipline="common",
        purpose=(
            "全部问题记完、上图之前调一次：汇总只读核对工具对这份方案已给出的可记问题——plan.consistency_scan 的候选，"
            "review.requirements_against_plan 各主题里 stated_different / plan_covers_subset / plan_scope_unbound / "
            "not_mentioned 的项，review.plan_overview_check 的 to_record，问题库已引用的构件在 review.member_against_plan "
            "下未写、写法不同或作用域未绑定的参数——减去问题库里已记录（未撤回）的同一问题（问题把该项的构件或部位当作问题对象写出，"
            "只在理由里作为图纸依据列出的不算；且标题或标签写到该项的属性、正文写到其取值；同图、同句柄或同值都不算），列出尚未"
            "记录的：每项一句说明、建议 category 与 severity、可直接用的 plan_anchor 与 evidence；needs_review、"
            "check_applicability 与标“需复核”的候选另列在后、不催记；指向同一处或写到同一属性、但没写到这一项要求的已记问题列在 "
            "same_place。同一会话里问题库没变时，同样的调用只回“和上次相同”。topics 只看部分来源，sections 只列方案某几章里写到"
            "的项，被章节滤掉的待记项另用一句话提示条数和所在章节；"
            f"每页最多 {LIMIT_MAX} 项；不调用模型，不写入"
        ),
        input_schema=PENDING_INPUT,
        output_schema=envelope_output_schema(PENDING_DATA_PROPERTIES),
        scopes=tuple(sorted(SCOPE_FIELDS)),
        prerequisites=(),
        consumes=("GroundFact", "inbox_reference", "ReviewFinding"),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=120,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "inbox_reference", "review_findings"),
        failure_modes=("invalid_input", "not_found", "precondition_missing"),
        evidence_requirements=("permission_header", "scope"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(LIMIT_MAX),
    )


def make_findings_pending_executor(
    *,
    findings_store: Any | None = None,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    bound_index: Any | None = None,
    image_reads: Any | None = None,
    assist_overlay: Any | None = None,
) -> Callable[[Mapping[str, Any], Any], dict[str, Any]]:
    """``assist_overlay`` gives the walls the wall tool verified, for the practices bound to none (_wall_items)."""

    overview = overview_executors(
        plan_inbox=plan_inbox, compiler_outputs_dir=compiler_outputs_dir, image_reads=image_reads,
    )[OVERVIEW_ID]
    member = make_member_against_plan_executor(
        plan_inbox=plan_inbox, compiler_outputs_dir=compiler_outputs_dir, bound_index=bound_index, image_reads=image_reads,
    )
    answered: OrderedDict[tuple[Any, ...], _Answered] = OrderedDict()  # (session, plan, request) → its answer
    answered_lock = threading.Lock()

    def execute_findings_pending(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        invalid = schema_error(PENDING_ID, _VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        if findings_store is None:
            return wrap_error(PENDING_ID, "precondition_missing", "审查问题库不可用：工程运行目录未就绪。")
        if plan_inbox is None:
            return wrap_error(PENDING_ID, "precondition_missing", "资料收件箱不可用：工程运行目录未就绪。")
        entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        document = plan_inbox.get_document(entry_id)
        if document is None:
            return wrap_error(
                PENDING_ID, "not_found", f"未知 inbox_entry_id：{entry_id}。",
                recovery_hint="先用 ui.catalog.documents 或 plan.list 取得 inbox_entry_id。",
            )
        records = findings_store.query(inbox_entry_id=entry_id, status="open")
        offset = int(parameters.get("offset") or 0)
        limit = int(parameters.get("limit") or ITEMS_MAX)
        session = str(getattr(context, "session_ref", "") or "").strip()
        request = (session, entry_id, getattr(document, "sha256", ""), tuple(sorted(parameters.get("topics") or ())),
                   tuple(sorted(parameters.get("sections") or ())), tuple(parameters.get(DRAWING_IDS_FIELD) or ()),
                   offset) if session else None
        state = tuple(sorted((str(record.get("finding_id") or ""), int(record.get("revision") or 0)) for record in records))
        if request is not None:
            with answered_lock:
                last = answered.get(request)
            if last is not None and last.findings == state and limit <= last.limit:
                return _unchanged(entry_id, last)
        try:
            parsed = parse_inbox_document_cached(document)
        except Exception as error:  # noqa: BLE001 - an unreadable plan is a precondition, not a crash
            return wrap_error(PENDING_ID, "precondition_missing", "方案原文无法解析。", details={"reason": type(error).__name__})
        wanted = set(parameters.get("topics") or GROUPS)
        rows = plan_text_rows(parsed)
        catalog = drawing_catalog(compiler_outputs_dir)
        findings = [_finding(record, catalog) for record in records]
        index = _resolve_index(context, bound_index)
        drawings = None
        if index is not None and parameters.get(DRAWING_IDS_FIELD):
            try:
                drawings = topic_drawings(index, _context_scope(context), parameters.get(DRAWING_IDS_FIELD), compiler_outputs_dir)
            except DrawingScopeError as error:
                return drawing_scope_error(PENDING_ID, error)
            except IncompletePlanIndexError:
                drawings = None
        checked: list[dict[str, Any]] = []
        warnings: list[str] = []

        def collect(groups: set[str], checked: list[dict[str, Any]], warnings: list[str]) -> list[_Item]:
            items: list[_Item] = []

            def not_run(tool: str, reason: str) -> None:
                checked.append({"tool": tool, "status": "not_run", "reason": reason})
                warnings.append(f"{tool} 没有运行（{reason}），它会给出的项不在本清单里。")

            if OVERVIEW in groups:
                answer = overview({"inbox_entry_id": entry_id}, context)
                if answer.get("status") == "error":
                    not_run(OVERVIEW_ID, str((answer.get("error") or {}).get("message") or "调用失败"))
                else:
                    found = _overview_items(answer.get("data") or {}, rows, catalog)
                    items.extend(found)
                    checked.append({"tool": OVERVIEW_ID, "status": "ok", "items": len(found)})
            topics = [key for key in TOPICS if key in groups]
            if topics and index is None:
                not_run(REQUIREMENTS_AGAINST_PLAN_ID, "图纸事实索引不可用")
            elif topics:
                try:
                    by_topic = topic_items(
                        parsed, index, _context_scope(context), topics=topics, image_reads=image_reads,
                        compiler_outputs_dir=compiler_outputs_dir, drawings=drawings,
                    )
                except IncompletePlanIndexError:
                    not_run(REQUIREMENTS_AGAINST_PLAN_ID, "图纸事实索引不支持完整扫描")
                else:
                    found = _requirement_items(by_topic, rows, catalog)
                    items.extend(found)
                    checked.append({
                        "tool": REQUIREMENTS_AGAINST_PLAN_ID, "status": "ok", "topics": topics, "items": len(found),
                        **({DRAWING_IDS_FIELD: list(drawings.ids)} if drawings is not None else {}),
                    })
                    elsewhere: dict[str, int] = {}
                    for listed in by_topic.values():
                        for drawing, count in (listed.get("elsewhere") or {}).items():
                            elsewhere[drawing] = elsewhere.get(drawing, 0) + count
                    outside_drawings = elsewhere_warning(
                        elsewhere, drawings.catalog if drawings is not None else catalog, what="所查主题的图纸要求（可能有待记项）",
                    )
                    if outside_drawings:
                        warnings.append(outside_drawings)
                    unchecked = max(listed["unchecked"] for listed in by_topic.values())
                    if unchecked:
                        reason = "转写未开启" if not any(listed["transcripts_shown"] for listed in by_topic.values()) else "未转写"
                        warnings.append(
                            f"方案有 {unchecked} 张图片{reason}：not_mentioned 只说明正文和已转写的图片里没写，"
                            "相关章节有这些图片的照 review.findings.record 的图片规则记 needs_confirmation。"
                        )
            if topics and assist_overlay is not None:
                walls = wall_facts(assist_overlay, project_ref_of(_context_scope(context)), compiler_outputs_dir)
                if drawings is not None:
                    asked = {str(drawing).upper() for drawing in drawings.ids}
                    walls = [wall for wall in walls if str(wall["drawing_id"]).upper() in asked]
                found = _wall_items(rows, walls, topics, catalog)
                items.extend(found)
                if walls:
                    checked.append({"tool": WALL_TOOL, "status": "ok", "walls": len(walls), "items": len(found)})
            if MEMBERS in groups:
                refs = _member_refs(records, index)
                cards: list[Mapping[str, Any]] = []
                for start in range(0, min(len(refs), MEMBERS_CHECKED_MAX), MEMBERS_MAX):
                    answer = member({"inbox_entry_id": entry_id, "fact_refs": refs[start:start + MEMBERS_MAX]}, context)
                    if answer.get("status") == "error":
                        not_run(MEMBER_AGAINST_PLAN_ID, str((answer.get("error") or {}).get("message") or "调用失败"))
                        break
                    cards.extend((answer.get("data") or {}).get("members") or ())
                if len(refs) > MEMBERS_CHECKED_MAX:
                    warnings.append(f"问题库引用了 {len(refs)} 个构件，只核对了前 {MEMBERS_CHECKED_MAX} 个；其余用 review.member_against_plan 核对。")
                found = _member_items(cards, rows, catalog)
                items.extend(found)
                checked.append({"tool": MEMBER_AGAINST_PLAN_ID, "status": "ok", "members": len(cards), "items": len(found)})
            scan = scan_plan_consistency(parsed)
            label = (scan.coverage.get("overview") or {}).get("section")
            chapter = next((row[0].section_path for row in rows if label and row[2] == label), "")
            found = _scan_items(scan.candidates, rows, chapter)
            items.extend(found)
            checked.append({"tool": CONSISTENCY_ID, "status": "ok", "items": len(found)})
            return items

        items = collect(wanted, checked, warnings)
        listed_for = (list_project(findings_store, context), session, entry_id)
        items = _keyed(entry_id, items, listed_for)
        sections = list(parameters.get("sections") or ())
        section_of = {row[0].paragraph_id: row[0].section_path for row in rows}
        order = [row[0].section_path for row in rows]
        outside: list[_Item] = []
        aside: list[_Item] = []
        if sections:
            outside = [item for item in items if not _in_sections(item, sections, section_of)]
            items = [item for item in items if _in_sections(item, sections, section_of)]
            warnings.append(
                f"只列方案第 {'、'.join(sections)} 节里写到的项（与工程概况不符的用语也算在概况一章），"
                "以及方案没写到的要求项与构件参数。"
            )
        elif INTERNAL not in wanted:
            aside = [item for item in items if item.group == INTERNAL and not item.bears & wanted]
            items = [item for item in items if item.group != INTERNAL or item.bears & wanted]
        listed = sorted((item for item in items if not _recorded(item, findings)), key=_order)
        _remember(listed_for, listed)
        recorded = len(items) - len(listed)
        if any(item.group == INTERNAL and item.urged for item in listed):
            warnings.append("plan_internal 的候选先用 plan.read 读两处原文，确认同一对象、同一工况再记；对象或工况不同的不记。")
        hidden = _hidden_note([item for item in outside if item.urged and not _recorded(item, findings)], section_of, order)
        if hidden:
            warnings.append(hidden)
        aside_note = _aside_note([item for item in aside if item.urged and not _recorded(item, findings)], section_of, order)
        if aside_note:
            warnings.append(aside_note)
        envelope = _respond(entry_id, listed, recorded, len(records), checked, warnings, offset, limit)
        if request is not None:
            data = envelope.get("data") or {}
            with answered_lock:
                answered[request] = _Answered(state, limit, dict(data.get("counts") or {}), data.get("next_offset"))
                answered.move_to_end(request)
                while len(answered) > ANSWERED_MAX:
                    answered.popitem(last=False)
        return envelope

    execute_findings_pending.capability_id = PENDING_ID  # type: ignore[attr-defined]
    execute_findings_pending.enabled = True  # type: ignore[attr-defined]
    execute_findings_pending.read_only = True  # type: ignore[attr-defined]
    execute_findings_pending.deterministic = True  # type: ignore[attr-defined]
    return execute_findings_pending


def executors(
    *,
    findings_store: Any | None = None,
    plan_inbox: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    index: Any | None = None,
    image_reads: Any | None = None,
    assist_overlay: Any | None = None,
) -> dict[str, Callable[..., dict[str, Any]]]:
    return {PENDING_ID: make_findings_pending_executor(
        findings_store=findings_store, plan_inbox=plan_inbox, compiler_outputs_dir=compiler_outputs_dir,
        bound_index=index, image_reads=image_reads, assist_overlay=assist_overlay,
    )}


__all__ = [
    "GROUPS",
    "ITEMS_MAX",
    "LIMIT_MAX",
    "PENDING_ID",
    "PENDING_INPUT",
    "executors",
    "findings_pending_spec",
    "make_findings_pending_executor",
    "unrecorded_keys",
]
