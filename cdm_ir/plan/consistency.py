"""In-plan consistency candidates for ``plan.consistency_scan``: deterministic, no model.

Every candidate carries the plan's own words and where they are; none is a verdict.

* 同一参数多个取值: the same parameter of the same objects under the same
  conditions (出罐温度 of 混凝土 in 冬期) bounded differently in two paragraphs.
  Only bounds of one kind are compared (a lower bound with a lower bound). A
  condition word anywhere in the value's clause counts (…不少于135s（冬期施工）),
  and so does a "…时" condition that gives a threshold or a method
  (当气温高于25°C时, 采用综合蓄热法时): it picks one of several cases. So
  does a qualifier (泵送/非泵送, 加密区, 三层及以下, ±0.000以上, 掺缓凝剂, Φ12)
  in the value's clause, in an earlier "…时" clause of the sentence or the clause
  giving the parameter's objects, or in the headings above. A short unnumbered
  line naming a member (条形基础施工) heads the paragraphs below it like a
  numbered sub-heading.
  Values inside 当…时 / …时 conditions, values a clause quotes from a code
  (规范规定…, 按《…》规定…), relative values (…倍, 10d), table rows and
  paragraphs naming no object are left alone.
  A bound written without a unit (小于30) is read in the unit the paragraph
  states (允许偏差(mm), 单位:mm), else in its dimension's only unit (°, °C, %);
  with neither (a length) it differs only when no unit of its dimension makes
  it equal, and the candidate says 需复核. Such a bound is also paired with one
  whose clause names the same objects and whose headings alone add a member
  (钢筋 under 柱筋…): whether the objects are one is again 需复核.
  A table cell holding one value (≥10°C, 30) under a header or beside a row label
  naming the parameter is compared with the body, never with another table, and
  not when the body already disagrees with itself on that value.
* 表格合计与分项不符: a 合计/小计/总计 row the rows above do not add up to. With
  ranges (8～14人) a written range has to hold the summed range, and a single
  written total has to lie within it. A first row of numbered labels (2024年,
  3月, 1层) is a header, and items in different units are not added. Rows
  starting 其中 detail the row above, per-item columns (单机功率, 单价) have no
  total, and a 合计 after 小计 rows also adds the rows after the last 小计. A
  table with no header row right after one with the same columns (a page break,
  or a 续表 caption between) is added up with it; its total is only reported
  when it does not add up on its own either.
* 占位名称: 某工程, XX and the like; 某单位工程 is the codes' general term.
* 与工程概况不符的用语: residential, school or hospital words, 高层 and places
  in another province, each judged against what the plan's own overview says;
  words describing the surroundings (周边…, 已建高层), remarks on where a method
  applies (适用于高层建筑) and where a material comes from (江西赣江中砂) are not
  about this building.
* 数值或单位存疑: a bar's exposed, anchorage or lap length over 100 diameters;
  tie and through bars (拉结筋, 通长筋) take their length from the wall or span.
  Also a torque, force, stress, current, voltage or power written in a unit of
  another dimension (拧紧力矩(N/m), 弯矩为1.2kN); MPa and N/mm2 are one.
* 正文材料与材料表不符: a bar grade (HPB300, or an old name: Ⅰ级钢筋), an
  electrode (E43) or an admixture the body uses (掺入膨胀剂) that the plan's
  own list of that category leaves out, or a bar use (箍筋) the body gives
  another grade than the list does. The list is a table or line in the overview
  or a 材料 section; without one nothing is judged. The 编制依据 chapter, code
  quotes and substitutions (…代换) are left alone.
* 等级或牌号新旧写法混用: one object graded both in a current standard's system
  and in the one it replaced (Ⅰ级 and A级 mechanical joints, HRB400 and Ⅲ级钢筋,
  强度等级 and 标号 of concrete, mortar or cement, P8 and S8, Q235 and A3钢).
  Bars and steels pair a grade with its own old name only (Ⅰ级钢筋 with HPB300,
  not with HRB400). A joint named welded is not graded so and is left out; one
  named neither way may be another joint, so the candidate says 需复核. Two
  writings side by side (HRB400(Ⅲ级钢), 强度等级或标号) explain each other and
  are not counted, but that the plan pairs them also makes it 需复核. The
  编制依据 chapter, book titles and code quotes are left alone. The candidate
  says where each writing is and which standards they come from, never which
  one is right.

A candidate always has a place in the plan. Long lists inside one candidate are
cut (values, places per value, table rows) and the statement says how many are
left out, so one candidate stays well inside a tool response.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from .chapter_tree import ParsedPlan, PlanParagraph, PlanTable, section_trails
from .consistency_terms import (
    ADMIXTURES,
    BAR_GRADE_PATTERN,
    CODE_COMPLIANCE_PATTERN,
    CODE_QUOTE_PATTERN,
    COMPANY_TAIL,
    CONDITIONS,
    DIMENSION_NAMES,
    ELECTRODE_PATTERN,
    GENERAL_REMARK_PATTERN,
    GRADE_OBJECT_PATTERN,
    GRADE_SYSTEMS,
    HIGH_RISE_HEIGHT_M,
    HIGH_RISE_PATTERN,
    HIGH_RISE_STOREYS,
    MATERIAL_CATEGORIES,
    MATERIAL_ORIGIN,
    MATERIALS,
    MEMBER_FAMILIES,
    MEMBERS,
    OLD_BAR_GRADES,
    OLD_BAR_PATTERN,
    PHYSICAL_QUANTITIES,
    PLACE_PROVINCE,
    QUALIFIER_PATTERN,
    QUALIFIERS,
    QUANTITIES,
    SOLE_UNITS,
    SPACING_PATTERN,
    SURROUNDINGS_PATTERN,
    UNIT_CONVENTIONS,
    UNIT_DIMENSIONS,
    UNIT_PATTERN,
    UNITS,
    USE_CATEGORIES,
    USE_WORDS,
    GradeSystems,
    is_place_mention,
    place_pattern,
)
from .headings import chinese_number, compact_text, parse_heading_number


KIND_VALUES = "同一参数多个取值"
KIND_TOTAL = "表格合计与分项不符"
KIND_PLACEHOLDER = "占位名称"
KIND_OVERVIEW = "与工程概况不符的用语"
KIND_MAGNITUDE = "数值或单位存疑"
KIND_MATERIAL = "正文材料与材料表不符"
KIND_GRADES = "等级或牌号新旧写法混用"
KINDS = (KIND_VALUES, KIND_TOTAL, KIND_PLACEHOLDER, KIND_OVERVIEW, KIND_MAGNITUDE, KIND_MATERIAL, KIND_GRADES)
QUOTE_LIMIT = 120
PLACES_PER_CANDIDATE = 6
VALUES_PER_CANDIDATE = 8
PLACES_PER_VALUE = 3
ROWS_PER_CANDIDATE = 12
ROW_TEXT_MAX = 80
LABEL_MAX = 40
FIELD_MAX = 20
REBAR_LENGTH_FACTOR = 100
SUBHEADING_MAX = 24
RUN_IN_TITLE_MAX = 12
CONNECTOR_MAX = 10

_NUMBER = r"\d+(?:\.\d+)?"
_SIGN = r"[+\-−—]?"
_UNIT = rf"(?:{UNIT_PATTERN})(?![A-Za-z0-9])"
_VALUE_RE = re.compile(
    rf"(?<![A-Za-z0-9.@/Φφф∅Ø~\-—])(?P<sign>{_SIGN})(?P<a>{_NUMBER})\s*(?P<ua>{_UNIT})?"
    rf"(?:\s*(?:~|-|—|–|至|到)\s*(?P<sign_b>{_SIGN})(?P<b>{_NUMBER})\s*(?P<ub>{_UNIT})?)?"
    r"(?P<post>\s*(?:及以上|及以下|以上|以下|以内|左右))?"
)
_GRADE_VALUE_RE = re.compile(r"(?<![A-Za-z0-9])[CP]\d{1,2}(?!\d)")
_SENTENCE_END = re.compile(r"[。;!?\n]|(?<!\d)\.|\.(?!\d)")
_CONNECTOR = re.compile(
    r"[\s:(一般通常均都也宜应须需必要求证该可不得为是控制在保持达到满足至少最多约大按取低于小超过高以上下少多等能≥≤><=≯≮]*"
)
_CONTINUATION = re.compile(r"\s*(?:并且|且|同时|并)")
_CONDITION_AFTER = re.compile(r"\s*(?:时(?![间期段刻候效])|者|的情况)")
_OPENER = re.compile(
    r"(?<![适相应恰妥得充担正每])当(?![天日班地前中即时场月年然])|若|如果|如遇|遇有|遇到|一旦|假如|倘若"
)
_CLOSER = re.compile(r"(?<!同)时(?![间期段刻候效])|则")
_CASE_END = re.compile(r"(?<!同)时(?![间期段刻候效])")
_CASE_MARK = re.compile(r"\d|法|工艺")
_EITHER_OF = re.compile(r"较大值|较小值|取大值|取小值|较大者|较小者")
_TITLE_SPAN = re.compile(r"《[^》]{0,80}》|<<[^>]{0,80}>>")
_TOTAL_WORD = re.compile(r"合\s*计|小\s*计|总\s*计|共\s*计")
_SUBTOTAL_WORD = re.compile(r"小\s*计")
_BREAKDOWN_LABEL = re.compile(r"^(?:其中|内含)")
_PER_ITEM_COLUMN = re.compile(r"单(?:机|台|件|根|套|个|价|重)|每(?:台|件|根|套|个|米|吨|延米|平方米|立方米)")
_CONTINUED_CAPTION = re.compile(r"^\s*续表")
_CAPTION = re.compile(r"^(?:续?表|附表|附图|图)\s*[\dA-Za-z一二三四五六七八九十]|图$")
_CELL_VALUE = re.compile(
    rf"^(?P<a>{_NUMBER})\s*(?:(?:~|-|—|–|至)\s*(?P<b>{_NUMBER}))?\s*"
    r"(?P<unit>(?:[A-Za-z%°\u4e00-\u9fff/]{1,6}[23]?)?)$"
)
_INDEX_CELL = re.compile(r"^\d{1,3}\.?$")
_PLACEHOLDER = re.compile(
    r"某{1,2}(?:工程|项目|小区|公司|集团|单位(?!(?:\(子单位\))?工程)|大厦|广场|学校|医院|市(?![场政])|县|镇)"
    r"|(?<![A-Za-z])(?:[Xx×]{2,}|○{2,}|□{2,})(?![A-Za-z])"
)
_REBAR_LENGTH = re.compile(
    r"(?:Φ|φ|ф|∅|Ø)\s*(?P<d>\d{1,2})(?:@\d+)?[^,;。]{0,12}?"
    r"(?P<verb>各露|外露|露出|伸出|外伸|锚固|搭接|插入|伸入)(?:长度)?(?:为|不小于|不少于|≥)?\s*"
    r"(?P<length>\d+(?:\.\d+)?)\s*(?P<unit>mm|cm|厘米|m(?![m\d])|米)"
)
_REBAR_SCALE = {"mm": 1.0, "cm": 10.0, "厘米": 10.0, "m": 1000.0, "米": 1000.0}
_TIE_BAR = re.compile(r"拉结|拉接|拉筋|通长|贯通")
_OVERVIEW_TITLE = re.compile(r"概况|概述")
_BASIS_TITLE = re.compile(r"编制依据")
_USE_CELL = re.compile(r"用途|使用功能|建筑功能|主要功能")
_USE_TEXT = re.compile(r"(?:用途|使用功能|建筑功能)(?:为|是|:)\s*([\u4e00-\u9fff]{2,10})")
_ADDRESS_CELL = re.compile(r"^(?:工程|项目|建设)?(?:地址|地点|位置)$|^地理位置$")
_ADDRESS_TEXT = re.compile(r"(?:位于|坐落于|地处|建设地点为?|工程地址为?)[:]?\s*([^,;。]{2,30})")
_PROJECT_AT = re.compile(
    r"(?:工程|项目)(?:场地)?\s*(?:位于|坐落于|地处|建于)\s*:?\s*([^,;。]{2,30})"
    r"|(?:工程|项目|建设)(?:地点|地址)\s*(?:为|是|:)\s*([^,;。]{2,30})"
)
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_EMPTY_CELL = re.compile(r"^[/\-—无]*$")
_STOREYS = re.compile(r"(\d+|[一二三四五六七八九十两]+)\s*层")
_STOREYS_ALONE = re.compile(r"(\d+|[一二三四五六七八九十两]+)\s*层(?=框架|砖混|剪力墙|框剪|钢结构|混凝土)")
_HEIGHT = re.compile(r"建筑(?:总)?高度\s*[:为]?\s*(\d+(?:\.\d+)?)\s*(?:m|米)")
# What may follow a bound written without a unit (小于30(每米…), ≤100,); a letter or a
# measure word (35d, 3遍, 2P) means a unit the scan does not read.
_BARE_END = re.compile(r"\s*(?:$|[,;。:、!?()\[\]]|且|并|或|及|和|与)")
_STATED_UNIT = re.compile(rf"\(\s*(?P<a>{UNIT_PATTERN})\s*\)|单位\s*[:为]?\s*(?P<b>{UNIT_PATTERN})(?![A-Za-z0-9])")
_UNIT_AFTER = re.compile(r"\s*值?\s*\(\s*(?P<unit>[A-Za-z][A-Za-z0-9·.*×•⋅/\-]{0,11})\s*\)")
_VALUE_AFTER = re.compile(
    r"(?P<connector>[^\d,;。]{0,10}?)(?P<number>\d+(?:\.\d+)?(?:\s*(?:~|-|—|–|至)\s*\d+(?:\.\d+)?)?)\s*"
    r"(?P<unit>[A-Za-z][A-Za-z0-9·.*×•⋅/\-]{0,11})"
)
_UNIT_TOKEN = re.compile(r"(?P<prefix>[kKMGm]?)(?P<base>kgf|[Pp][Aa]|min|N|J|W|V|A|g|t|m|s|h)(?P<power>[23]?)")
_UNIT_OPERATOR = re.compile(r"([/·.*×•⋅\-])")
_MATERIAL_TITLE = re.compile(r"材料")
_LIST_LINE = re.compile(
    r"(?P<category>钢筋|钢材|焊条|焊丝|外加剂)(?:种类|级别|牌号|等级|规格|品种)?\s*(?::|采用|选用|使用|为)"
)
_ADMIXTURE_USE = r"(?:掺(?:入|加|用)?|采用|使用|选用|添加|加入)[^,;。]{{0,6}}?(?:{0})|(?:{0})的?掺量"
_SUBSTITUTE = re.compile(r"代换|代替|替代|替换")
_USE_VERB = re.compile(r"[^,;。]{0,8}?(?:采用|选用|使用|均用|用|为)\s*")

_QUANTITY_RES = tuple(
    (canonical, dimension, re.compile(pattern)) for canonical, dimension, pattern in QUANTITIES
)
_SPACING_RE = re.compile(SPACING_PATTERN)
_OBJECT_RES = tuple(
    (canonical, re.compile(pattern)) for canonical, pattern in (*MEMBERS, *MATERIALS)
)
_MEMBER_RES = tuple((canonical, re.compile(pattern)) for canonical, pattern in MEMBERS)
_GRADE_OBJECT_RE = re.compile(GRADE_OBJECT_PATTERN)
_CONDITION_RES = tuple((canonical, re.compile(pattern)) for canonical, pattern in CONDITIONS)
_QUALIFIER_RES = tuple((canonical, re.compile(pattern)) for canonical, pattern in QUALIFIERS)
_QUALIFIER_RE = re.compile(QUALIFIER_PATTERN)
_RELATION = {
    "≥": "≥", "大于等于": "≥", "不小于": "≥", "≤": "≤", "小于等于": "≤", "不大于": "≤",
    ">": ">", "大于": ">", "<": "<", "小于": "<",
}
_CODE_QUOTE_RE = re.compile(CODE_QUOTE_PATTERN)
_CODE_COMPLIANCE_RE = re.compile(CODE_COMPLIANCE_PATTERN)
_USE_WORD_RES = tuple((category, re.compile(pattern)) for category, pattern in USE_WORDS)
_HIGH_RISE_RE = re.compile(HIGH_RISE_PATTERN)
_SURROUNDINGS_RE = re.compile(SURROUNDINGS_PATTERN)
_GENERAL_REMARK_RE = re.compile(GENERAL_REMARK_PATTERN)
_PLACE_RE = place_pattern()
_OBJECT_ORDER = {
    canonical: index for index, (canonical, _pattern) in enumerate((*MEMBERS, *MATERIALS))
}
_CONDITION_ORDER = {canonical: index for index, (canonical, _pattern) in enumerate(CONDITIONS)}
_BOUND_WORD = {"lower": "下限", "upper": "上限", "exact": "取值", "range": "范围"}
_PHYSICAL_RES = tuple(
    (name, dimension, example, re.compile(pattern)) for name, dimension, example, pattern in PHYSICAL_QUANTITIES
)
_BAR_GRADE_RE = re.compile(BAR_GRADE_PATTERN)
_OLD_BAR_RE = re.compile(OLD_BAR_PATTERN)
_ELECTRODE_RE = re.compile(ELECTRODE_PATTERN)
_ADMIXTURE_RES = tuple((canonical, re.compile(pattern)) for canonical, pattern in ADMIXTURES)
_ADMIXTURE_USE_RES = tuple(
    (canonical, re.compile(_ADMIXTURE_USE.format(pattern))) for canonical, pattern in ADMIXTURES
)
_CATEGORY_RES = tuple((category, re.compile(pattern)) for category, pattern in MATERIAL_CATEGORIES)
_BAR_KIND_RES = tuple(
    (canonical, re.compile(pattern)) for canonical, pattern in MATERIALS
    if canonical in {"受压钢筋", "受拉钢筋", "箍筋", "拉筋", "分布筋", "插筋", "马凳", "梯子筋", "主筋"}
)
_MATERIAL_NOUN = {"钢筋": "牌号", "焊条": "型号", "外加剂": "品种"}
_GRADE_FAMILIES = tuple(
    (
        family,
        tuple((re.compile(words), counted) for _kind, words, counted in family.kinds),
        tuple(
            tuple((grade_class, re.compile(pattern)) for grade_class, pattern in patterns)
            for patterns in (family.current_patterns, family.old_patterns)
        ),
    )
    for family in GRADE_SYSTEMS
)
# Between two writings side by side, words saying one is the other: HRB400(Ⅲ级钢), 强度等级或标号.
_GRADE_LINK = re.compile(r"\s*[(\[]?\s*(?:即|或|或称|原|原称|旧称|俗称|也称|又称|亦称|相当于|对应|简称)?\s*(?:为|是)?\s*")
_GRADE_LINK_MAX = 8


@dataclass(frozen=True, slots=True)
class ConsistencyScan:
    candidates: list[dict[str, Any]]
    coverage: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _Span:
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _Hit:
    start: int
    end: int
    name: str
    dimension: str = ""


@dataclass(frozen=True, slots=True)
class _Value:
    start: int
    end: int
    grade: bool
    match: re.Match[str]


@dataclass(frozen=True, slots=True)
class _Context:
    members: frozenset[str]
    conditions: frozenset[str]
    qualifiers: frozenset[str]


@dataclass(frozen=True, slots=True)
class _Mention:
    parameter: str
    objects: tuple[str, ...]
    conditions: tuple[str, ...]
    cases: tuple[str, ...]
    qualifiers: tuple[str, ...]
    bound: str
    numbers: tuple[Any, ...]
    label: str
    order: int
    paragraph: PlanParagraph
    quote: str
    quoted: bool
    dimension: str = ""
    # The unit a bound written without one is read in; "?" when nothing tells it.
    unit: str = ""
    own_objects: tuple[str, ...] = ()
    context_members: tuple[str, ...] = ()


@dataclass(slots=True)
class _MaterialList:
    keys: dict[str, str]
    places: list[dict[str, Any]]
    where: str
    usage: dict[str, set[str]]
    # 材料表 for a table row, 材料清单 for a line of the overview.
    noun: str


@dataclass(frozen=True, slots=True)
class _MaterialUse:
    category: str
    keys: tuple[str, ...]
    written: str
    usage: str
    paragraph: PlanParagraph
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _GradeUse:
    family: int
    # 0 the current standard's system, 1 the old one.
    system: int
    grade_class: str
    written: str
    # False when nothing around says which of the objects sharing the grade words it is.
    certain: bool
    paragraph: PlanParagraph
    start: int
    end: int


@dataclass(slots=True)
class _Overview:
    paths: frozenset[str]
    label: str
    text: str
    use: str = ""
    use_place: dict[str, Any] | None = None
    categories: tuple[str, ...] = ()
    storeys: int | None = None
    storeys_text: str = ""
    height: float | None = None
    address: str | None = None
    address_missing: bool = False
    address_where: str = ""
    provinces: tuple[str, ...] = ()
    places: tuple[str, ...] = ()
    places_from_names: bool = False


def scan_plan_consistency(
    plan: ParsedPlan,
    *,
    section_paths: Iterable[str] | None = None,
) -> ConsistencyScan:
    """Candidates over the whole plan; ``section_paths`` keeps those with a place inside them."""

    scope = None if section_paths is None else frozenset(section_paths)
    labels = _section_labels(plan)
    order = {paragraph.paragraph_id: index for index, paragraph in enumerate(plan.paragraphs)}
    overview = _overview(plan, labels)
    contexts = _paragraph_contexts(plan)
    mentions = _parameter_mentions(plan, contexts)
    in_tables = _table_mentions(plan, contexts)
    candidates = [
        *_value_candidates(mentions, labels),
        *_near_candidates(mentions, labels),
        *_table_candidates(mentions, in_tables, labels),
        *_total_candidates(plan, labels),
        *_placeholder_candidates(plan, labels, overview),
        *_overview_candidates(plan, labels, overview),
        *_magnitude_candidates(plan, labels),
        *_unit_candidates(plan, labels),
        *_material_candidates(plan, labels, overview),
        *_grade_candidates(plan, labels),
    ]
    candidates = [item for item in candidates if _all_places(item)]
    if scope is not None:
        candidates = [item for item in candidates if _touches(item, scope)]
    candidates.sort(key=lambda item: (KINDS.index(item["kind"]), _first_order(item, order)))
    coverage = {
        "paragraphs": sum(1 for item in plan.paragraphs if item.source == "body"),
        "tables": len(plan.tables),
        "parameter_values": len(mentions),
        "parameters": len({item.parameter for item in mentions}),
        "table_values": len(in_tables),
        "overview": _overview_card(overview),
    }
    return ConsistencyScan(candidates=candidates, coverage=coverage)


# ---------------------------------------------------------------- parameters


def _parameter_mentions(plan: ParsedPlan, contexts: dict[str, _Context]) -> list[_Mention]:
    mentions: list[_Mention] = []
    for index, paragraph in enumerate(plan.paragraphs):
        if paragraph.source == "body":
            mentions.extend(_mentions_in(paragraph, index, contexts[paragraph.paragraph_id]))
    return mentions


def _paragraph_contexts(plan: ParsedPlan) -> dict[str, _Context]:
    """Members, conditions and qualifiers a paragraph inherits from its section and in-text sub-headings.

    A short numbered line ("1、条形基础", "7.7.1冬期施工") or a numbered line led by
    a short title and a colon ("1、条形基础:浇筑前清理基槽") opens a sub-heading, and
    so does a short unnumbered line naming a member ("条形基础施工"), which counts
    as one more numbering style. Its numbering style takes a level the first time a
    sub-heading in the section uses it, and the next line numbered at that level or
    above closes it. A lead-in ending in a colon applies until the next sub-heading,
    or until a paragraph names another member of the same kind (筏板 after a lead-in
    on 条形基础).
    """

    trails = section_trails(plan)
    contexts: dict[str, _Context] = {}
    path: str | None = None
    stack: list[tuple[int, str]] = []
    levels: dict[str, int] = {}
    lead = ""
    lead_members: frozenset[str] = frozenset()
    for paragraph in plan.paragraphs:
        if paragraph.section_path != path:
            path, stack, levels, lead, lead_members = paragraph.section_path, [], {}, "", frozenset()
        if paragraph.source == "body":
            numbered = _numbered_line(paragraph.text)
            if numbered is None and _unnumbered_title(paragraph.text):
                numbered = ("unnumbered", paragraph.text.strip())
            title = numbered[1] if numbered is not None else ""
            if numbered is not None:
                level = levels.setdefault(numbered[0], len(levels)) if title else levels.get(numbered[0])
                if level is not None:
                    stack = [item for item in stack if item[0] < level]
                if title:
                    stack.append((level, title))
                    lead, lead_members = "", frozenset()
            if not title:
                if paragraph.text.rstrip().endswith(":") and len(paragraph.text) <= 200:
                    lead = paragraph.text
                    lead_members = frozenset(_terms(lead, _MEMBER_RES))
                elif lead_members and _names_another_kind(paragraph.text, lead_members):
                    lead, lead_members = "", frozenset()
        texts = [trails.get(paragraph.section_path, ""), *(text for _level, text in stack), lead]
        blob = "\n".join(text for text in texts if text)
        contexts[paragraph.paragraph_id] = _Context(
            members=frozenset(_terms(blob, _MEMBER_RES, grades=True)),
            conditions=frozenset(_terms(blob, _CONDITION_RES)),
            qualifiers=frozenset(_qualifiers(blob)),
        )
    return contexts


def _numbered_line(text: str) -> tuple[str, str] | None:
    """Numbering style and sub-heading title of a numbered line; the title is "" for a numbered sentence."""

    number = parse_heading_number(text)
    if number is None:
        return None
    rest = number.rest.rstrip(": ")
    if rest and _is_title(rest, SUBHEADING_MAX):
        return number.kind, text
    head, colon, _body = number.rest.partition(":")
    if colon and _is_title(head.strip(), RUN_IN_TITLE_MAX):
        return number.kind, head.strip()
    return number.kind, ""


def _is_title(text: str, limit: int) -> bool:
    if not text or len(text) > limit or re.search(r"[。;,!?]", text):
        return False
    return not any(value.group("ua") for value in _VALUE_RE.finditer(text))


def _unnumbered_title(text: str) -> bool:
    """A short line naming a member and no parameter (条形基础施工), not a caption (表1 …, …示意图)."""

    text = text.strip()
    if not _is_title(text, SUBHEADING_MAX) or ":" in text or _CAPTION.search(text):
        return False
    return bool(_terms(text, _MEMBER_RES)) and not _quantities(text, _Span(0, len(text)))


def _names_another_kind(text: str, members: frozenset[str]) -> bool:
    """Whether the text names a member of the same kind as, but other than, ``members`` (筏板 vs 条形基础)."""

    named = set(_terms(text, _MEMBER_RES)) - members
    return any(
        left in kinds and right in kinds
        for kinds in MEMBER_FAMILIES.values()
        for left in named
        for right in members
    )


def _mentions_in(paragraph: PlanParagraph, order: int, context: _Context) -> list[_Mention]:
    text = paragraph.text
    mentions: list[_Mention] = []
    carried: tuple[_Span, list[_Hit], _Span] | None = None
    for sentence in _sentences(text):
        previous: tuple[_Span, list[_Hit], _Span] | None = None
        for clause in _clauses(text, sentence):
            quantities = _quantities(text, clause)
            if not _EITHER_OF.search(text, clause.start, clause.end):
                values = _values(text, clause)
                for index, value in enumerate(values):
                    reach = values[index + 1].start if index + 1 < len(values) else clause.end
                    mention = _mention(
                        paragraph, order, context, sentence, clause, quantities, value, reach,
                        previous, carried,
                    )
                    if mention is not None:
                        mentions.append(mention)
            previous = (clause, quantities, sentence)
            if quantities:
                carried = previous
    return mentions


def _mention(
    paragraph: PlanParagraph,
    order: int,
    context: _Context,
    sentence: _Span,
    clause: _Span,
    quantities: list[_Hit],
    value: _Value,
    reach: int,
    previous: tuple[_Span, list[_Hit], _Span] | None,
    carried: tuple[_Span, list[_Hit], _Span] | None,
) -> _Mention | None:
    """The parameter value at ``value``; condition words count up to ``reach`` (the next value or the clause end)."""

    text = paragraph.text
    bound_to = _bind(text, clause, sentence, quantities, value, previous, carried)
    if bound_to is None:
        return None
    quantity, quantity_clause, quantity_sentence, label_start = bound_to
    if _conditional(text, sentence, value):
        return None
    connector = text[label_start:value.start]
    groups = value.match.groupdict()
    bound = "range" if groups.get("b") else _bound(connector, (groups.get("post") or "").strip())
    unit = ""
    numbers = _numbers(value, quantity.dimension)
    if numbers is None:
        bare = _bare(text, value, quantity.dimension, bound)
        if bare is None:
            return None
        numbers, unit = bare
    own = _specific(set(_objects_before(text, quantity_sentence, quantity_clause, quantity)))
    object_set = _specific(own | context.members)
    if not object_set:
        return None
    conditions = set(_terms(text[quantity_sentence.start:reach], _CONDITION_RES)) | context.conditions
    setting = _setting(text, quantity_sentence, quantity_clause, quantity, reach)
    label = text[label_start:value.end].strip()
    label = _CONTINUATION.sub("", label, count=1) if _CONTINUATION.match(label) else label
    label = label.lstrip(":,(的为 ").strip() or text[value.start:value.end].strip()
    quote = _quote(text, quantity_sentence.start, sentence.end, quantity.start, value.end)
    return _Mention(
        parameter=quantity.name,
        objects=_ordered_objects(object_set),
        conditions=tuple(sorted(conditions, key=lambda item: _CONDITION_ORDER.get(item, 99))),
        cases=_cases(text, quantity, quantity_clause, quantity_sentence),
        qualifiers=tuple(sorted(set(_qualifiers(setting)) | context.qualifiers)),
        bound=bound,
        numbers=numbers,
        label=label,
        order=order,
        paragraph=paragraph,
        quote=quote,
        quoted=_quotes_code(_lead_in(text, quantity_sentence, quantity_clause, reach)),
        dimension=quantity.dimension,
        unit=unit,
        own_objects=_ordered_objects(own),
        context_members=_ordered_objects(context.members),
    )


def _setting(text: str, sentence: _Span, clause: _Span, quantity: _Hit, reach: int) -> str:
    """Where a value's qualifiers are read: the parameter's clause up to ``reach``, the
    sentence's earlier "…时" clauses (掺缓凝剂时,), and the earlier clause giving the
    parameter's objects when its own clause names none (泵送混凝土,坍落度宜为180mm)."""

    earlier = [text[item.start:item.end].strip() for item in _clauses(text, sentence) if item.end <= clause.start]
    pieces = [piece for piece in earlier if piece.endswith("时") and not piece.endswith("同时")]
    if not _terms(text[clause.start:quantity.start], _OBJECT_RES, grades=True):
        named = [piece for piece in earlier if _terms(piece, _OBJECT_RES, grades=True)]
        if named:
            pieces.append(named[-1])
    return "\n".join([*pieces, text[clause.start:reach]])


def _lead_in(text: str, sentence: _Span, clause: _Span, reach: int) -> str:
    """The parameter's clause up to ``reach`` after the sentence's earlier clauses naming no
    parameter, where a quoted code is introduced (规范规定,…; 按《…》规定,…)."""

    earlier = [
        text[item.start:item.end]
        for item in _clauses(text, sentence)
        if item.end <= clause.start and not _quantities(text, item)
    ]
    return "\n".join([*earlier, text[clause.start:reach]])


def _qualifiers(text: str) -> list[str]:
    """Qualifiers named in ``text``, each written one way (三层及以下 → 3层及以下, 直径12mm → Φ12)."""

    found = [canonical for canonical, pattern in _QUALIFIER_RES if pattern.search(text)]
    for match in _QUALIFIER_RE.finditer(text):
        name = _qualifier_name(match)
        if name not in found:
            found.append(name)
    return found


def _qualifier_name(match: re.Match[str]) -> str:
    groups = match.groupdict()
    if groups["side"]:
        return f"{_storey(groups['floor'])}层{groups['side']}"
    if groups["high"]:
        return f"{_storey(groups['low'])}~{_storey(groups['high'])}层"
    if groups["zero"]:
        return f"±0.000{groups['zero']}"
    if groups["admixture"]:
        return f"{'不' if groups['negated'] else ''}掺{groups['admixture']}"
    if groups["op"]:
        return f"直径{_RELATION[groups['op']]}{groups['bound']}"
    return f"Φ{groups['bar'] or groups['size']}"


def _storey(text: str) -> str:
    number = chinese_number(text)
    return str(number) if number else text


def _quotes_code(text: str) -> bool:
    """Whether the words quote a code (规范规定…, 按《…》规定…), not say the value meets it (符合规范要求)."""

    for match in _CODE_QUOTE_RE.finditer(text):
        start = max(text.rfind(",", 0, match.start()), text.rfind("\n", 0, match.start())) + 1
        if _CODE_COMPLIANCE_RE.search(text, start, match.start()) is None:
            return True
    return False


def _specific(objects: set[str]) -> set[str]:
    return {item for item in objects if not any(member in objects for member in MEMBER_FAMILIES.get(item, ()))}


def _cases(text: str, quantity: _Hit, clause: _Span, sentence: _Span) -> tuple[str, ...]:
    """"…时" conditions on the parameter that give a threshold or a method.

    An earlier clause of the sentence that is only a condition (当气温高于25°C时,)
    and the start of the parameter's own clause up to its 时 both count. With a
    number or a method (…法, …工艺) the condition picks one of several cases; one
    with neither (浇筑时, 当采用搭接连接时) restates the setting and is left out.
    """

    pieces = [
        text[item.start:item.end].strip()
        for item in _clauses(text, sentence)
        if item.end <= clause.start
    ]
    pieces = [piece for piece in pieces if piece.endswith("时") and not piece.endswith("同时")]
    closers = [item for item in _CASE_END.finditer(text, clause.start) if item.end() <= quantity.start]
    if closers:
        pieces.append(text[clause.start:closers[-1].end()].strip())
    found: list[str] = []
    for piece in pieces:
        number = parse_heading_number(piece)
        piece = number.rest if number is not None else piece
        if _CASE_MARK.search(piece):
            found.append(compact_text(piece))
    return tuple(found)


def _objects_before(text: str, sentence: _Span, clause: _Span, quantity: _Hit) -> list[str]:
    """Objects named before the parameter: in its clause, else in the nearest earlier clause naming one."""

    objects = _terms(text[clause.start:quantity.start], _OBJECT_RES, grades=True)
    if objects:
        return objects
    for earlier in reversed([item for item in _clauses(text, sentence) if item.end <= clause.start]):
        objects = _terms(text[earlier.start:earlier.end], _OBJECT_RES, grades=True)
        if objects:
            return objects
    return []


def _bind(
    text: str,
    clause: _Span,
    sentence: _Span,
    quantities: list[_Hit],
    value: _Value,
    previous: tuple[_Span, list[_Hit], _Span] | None,
    carried: tuple[_Span, list[_Hit], _Span] | None,
) -> tuple[_Hit, _Span, _Span, int] | None:
    """The parameter a value belongs to: written right before it, or carried by 且 / a bare bound.

    Returns the parameter, its clause and sentence, and where the value's wording starts.
    """

    before = [item for item in quantities if item.end <= value.start]
    if before:
        quantity = before[-1]
        if _is_connector(text[quantity.end:value.start]):
            return quantity, clause, sentence, quantity.end
        return None
    prefix = text[clause.start:value.start]
    if previous is not None and previous[1] and _is_connector(prefix):
        last = previous[1][-1]
        if _is_connector(text[last.end:previous[0].end]):
            return last, previous[0], previous[2], clause.start
    if _CONTINUATION.match(prefix) and not re.search(r"\d", prefix):
        source = previous if previous is not None and previous[1] else carried
        if source is not None and source[1]:
            return source[1][-1], source[0], source[2], clause.start
    return None


def _is_connector(text: str) -> bool:
    return len(text) <= CONNECTOR_MAX and _CONNECTOR.fullmatch(text) is not None


def _conditional(text: str, sentence: _Span, value: _Value) -> bool:
    """The value states when something applies (低于5°C时, 当…超过45分钟…), not the parameter."""

    if _CONDITION_AFTER.match(text, value.end):
        return True
    openers = list(_OPENER.finditer(text, sentence.start, value.start))
    if not openers:
        return False
    return _CLOSER.search(text, openers[-1].end(), value.start) is None


def _bound(connector: str, post: str) -> str:
    if re.search(r"不[应宜得能]?(?:低于|小于|少于)|≥|≮|至少|最少|最低", connector):
        return "lower"
    if re.search(r"不[应宜得能]?(?:大于|高于|多于|超过)|≤|≯|最多|最高|以内", connector):
        return "upper"
    if re.search(r"大于|高于|多于|超过|超|>", connector):
        return "lower"
    if re.search(r"小于|低于|少于|<", connector):
        return "upper"
    if post in {"以上", "及以上"}:
        return "lower"
    if post in {"以下", "及以下", "以内"}:
        return "upper"
    return "exact"


def _numbers(value: _Value, dimension: str) -> tuple[Any, ...] | None:
    """Values in one base unit per dimension (mm, s, °C …); None when the unit does not fit."""

    if value.grade:
        token = value.match.group(0)
        return (token[0], float(token[1:])) if dimension == "grade" else None
    groups = value.match.groupdict()
    first = _signed(groups.get("sign"), groups["a"])
    second = _signed(groups.get("sign_b"), groups["b"]) if groups.get("b") else None
    unit_a, unit_b = groups.get("ua"), groups.get("ub")
    if dimension == "grade":
        return ("", first) if not unit_a and not unit_b and second is None else None
    if dimension == "ratio":
        if unit_a or unit_b:
            return None
        return (first,) if second is None else (first, second)
    table = UNITS.get(dimension, {})
    unit_first = unit_a or unit_b
    unit_second = unit_b or unit_a
    if unit_first not in table or unit_second not in table:
        return None
    scaled = round(first * table[unit_first], 6)
    if second is None:
        return (scaled,)
    return (scaled, round(second * table[unit_second], 6))


def _signed(sign: str | None, number: str) -> float:
    value = float(number)
    return -value if sign in {"-", "−", "—"} else value


def _bare(text: str, value: _Value, dimension: str, bound: str) -> tuple[tuple[Any, ...], str] | None:
    """A bound written without a unit (小于30) and the unit it is read in: one the paragraph
    states (≤100(mm), 单位:mm), else the dimension's only unit (°, °C, %, 人); ("?", n) and "?"
    when neither tells. A fraction below 1 may be a ratio, not a percentage. A numbered line
    that is only a title (2.2箍筋弯钩小于135) names an item or a defect, not a requirement."""

    groups = value.match.groupdict()
    if value.grade or groups.get("b") or groups.get("ua") or bound not in {"lower", "upper"}:
        return None
    if dimension in {"grade", "ratio"} or not _BARE_END.match(text, value.end):
        return None
    number = parse_heading_number(text)
    if number is not None and _is_title(number.rest.strip().rstrip("。.; "), SUBHEADING_MAX):
        return None
    number = _signed(groups.get("sign"), groups["a"])
    table = UNITS.get(dimension, {})
    unit = _stated_unit(text, value.start, value.end, table)
    if unit:
        return (round(number * table[unit], 6),), unit
    sole = SOLE_UNITS.get(dimension, "")
    if sole and not (dimension == "percent" and number < 1):
        return (number,), sole
    return ("?", number), "?"


def _stated_unit(text: str, start: int, end: int, table: dict[str, float]) -> str:
    """A unit written right after a value ((mm)) or as a label before it (允许偏差(mm), 单位:mm)."""

    after = _STATED_UNIT.match(text, end)
    found = [after] if after else [match for match in _STATED_UNIT.finditer(text, 0, start)][-1:]
    for match in found:
        unit = match.group("a") or match.group("b")
        if unit in table:
            return unit
    return ""


def _same(left: _Mention, right: _Mention) -> bool:
    """Equal bounds; a bound with no unit to tell equals one it matches in some unit of its dimension
    (a percentage below 1 also as a fraction: 0.4 = 40%)."""

    if left.numbers == right.numbers:
        return True
    if (left.unit == "?") == (right.unit == "?"):
        return False
    bare, other = (left, right) if left.unit == "?" else (right, left)
    if len(other.numbers) != 1:
        return False
    scales = {*UNITS.get(bare.dimension, {}).values(), *((100.0,) if bare.dimension == "percent" else ())}
    return any(round(bare.numbers[1] * scale, 6) == other.numbers[0] for scale in scales)


def _sentences(text: str) -> list[_Span]:
    spans: list[_Span] = []
    start = 0
    for match in _SENTENCE_END.finditer(text):
        if match.start() > start:
            spans.append(_Span(start, match.start()))
        start = match.end()
    if start < len(text):
        spans.append(_Span(start, len(text)))
    return spans


def _clauses(text: str, sentence: _Span) -> list[_Span]:
    spans: list[_Span] = []
    start = sentence.start
    for index in range(sentence.start, sentence.end):
        if text[index] == ",":
            if index > start:
                spans.append(_Span(start, index))
            start = index + 1
    if start < sentence.end:
        spans.append(_Span(start, sentence.end))
    return spans


def _quantities(text: str, clause: _Span) -> list[_Hit]:
    hits = [
        _Hit(match.start(), match.end(), canonical, dimension)
        for canonical, dimension, pattern in _QUANTITY_RES
        for match in pattern.finditer(text, clause.start, clause.end)
    ]
    hits.extend(
        _Hit(match.start(), match.end(), f"{match.group('subject').replace('马镫', '马凳')}间距", "length")
        for match in _SPACING_RE.finditer(text, clause.start, clause.end)
    )
    return _leftmost_longest(hits)


def _values(text: str, clause: _Span) -> list[_Value]:
    values = [
        _Value(match.start(), match.end(), False, match)
        for match in _VALUE_RE.finditer(text, clause.start, clause.end)
    ]
    values.extend(
        _Value(match.start(), match.end(), True, match)
        for match in _GRADE_VALUE_RE.finditer(text, clause.start, clause.end)
    )
    return sorted(values, key=lambda item: item.start)


def _terms(
    text: str,
    table: Sequence[tuple[str, re.Pattern[str]]],
    *,
    grades: bool = False,
) -> list[str]:
    hits = [
        _Hit(match.start(), match.end(), canonical)
        for canonical, pattern in table
        for match in pattern.finditer(text)
    ]
    if grades:
        hits.extend(
            _Hit(match.start(), match.end(), match.group(0).upper())
            for match in _GRADE_OBJECT_RE.finditer(text)
        )
    found: list[str] = []
    for hit in _leftmost_longest(hits):
        if hit.name not in found:
            found.append(hit.name)
    return found


def _leftmost_longest(hits: list[_Hit]) -> list[_Hit]:
    chosen: list[_Hit] = []
    end = -1
    for hit in sorted(hits, key=lambda item: (item.start, item.start - item.end, item.name)):
        if hit.start >= end:
            chosen.append(hit)
            end = hit.end
    return chosen


def _ordered_objects(objects: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(objects, key=lambda item: (_OBJECT_ORDER.get(item, len(_OBJECT_ORDER)), item)))


def _quote(text: str, start: int, end: int, focus_start: int, focus_end: int) -> str:
    """A verbatim piece of the paragraph holding the parameter and its value."""

    if end - start > QUOTE_LIMIT:
        start = max(start, min(focus_start, focus_end - QUOTE_LIMIT))
        end = min(end, start + QUOTE_LIMIT)
    return text[start:end].strip(" ,")


_Key = tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]
_BOUNDS = ("lower", "upper", "exact", "range")


def _key(mention: _Mention) -> _Key:
    return mention.parameter, mention.objects, mention.conditions, mention.cases, mention.qualifiers


def _value_candidates(mentions: list[_Mention], labels: dict[str, str]) -> list[dict[str, Any]]:
    groups: dict[_Key, list[_Mention]] = {}
    for mention in mentions:
        if mention.quoted:
            continue
        groups.setdefault(_key(mention), []).append(mention)
    candidates: list[dict[str, Any]] = []
    for key, rows in groups.items():
        for bound in _BOUNDS:
            same = [item for item in rows if item.bound == bound]
            if not any(
                not _same(left, right) and left.paragraph.paragraph_id != right.paragraph.paragraph_id
                for left in same for right in same
            ):
                continue
            candidates.append(_values_candidate(key, bound, same, labels))
    return candidates


def _near_candidates(mentions: list[_Mention], labels: dict[str, str]) -> list[dict[str, Any]]:
    """A bound written without a unit next to the same parameter's bound where the text names the
    same objects and only one of the two sits under a heading naming a member (小于30 in 质量要求,
    不大于3度 under 柱筋电渣压力焊接头…). Whether the objects are one is left to the reader: 需复核."""

    loose: dict[_Key, dict[tuple[str, ...], list[_Mention]]] = {}
    for mention in mentions:
        if mention.quoted or not mention.own_objects:
            continue
        key = (mention.parameter, mention.own_objects, mention.conditions, mention.cases, mention.qualifiers)
        loose.setdefault(key, {}).setdefault(mention.context_members, []).append(mention)
    candidates: list[dict[str, Any]] = []
    for key, parts in loose.items():
        general = parts.get(())
        if not general:
            continue
        for members, headed in parts.items():
            if not members:
                continue
            for bound in _BOUNDS:
                rows = [item for item in (*general, *headed) if item.bound == bound]
                if not any(
                    (left.unit or right.unit) and not _same(left, right)
                    and left.paragraph.paragraph_id != right.paragraph.paragraph_id
                    for left in general if left.bound == bound
                    for right in headed if right.bound == bound
                ):
                    continue
                named = "、".join(members)
                candidates.append(_values_candidate(
                    key, bound, rows, labels,
                    scope_note=f"，其中一处在写“{named}”的标题下",
                    note=f"两处正文写的对象相同，只有一处在写“{named}”的标题下，是否同一对象要读原文。",
                ))
    return candidates


def _values_candidate(
    key: _Key,
    bound: str,
    rows: list[_Mention],
    labels: dict[str, str],
    *,
    where: str = "在不同段落",
    scope_note: str = "",
    note: str = "",
) -> dict[str, Any]:
    """One 同一参数多个取值 candidate; a bound written without a unit says how it was read, and one
    whose unit or object cannot be told is marked 需复核."""

    parameter, objects, conditions, cases, qualifiers = key
    values: dict[tuple[Any, ...], list[_Mention]] = {}
    for item in sorted(rows, key=lambda row: row.order):
        values.setdefault(item.numbers, []).append(item)
    when = _clip("、".join(cases), LABEL_MAX)
    qualifier = _clip("、".join(qualifiers), LABEL_MAX)
    scope = f"对象：{'、'.join(objects)}{scope_note}"
    if conditions:
        scope += f"；工况：{'、'.join(conditions)}"
    if qualifier:
        scope += f"；限定：{qualifier}"
    if when:
        scope += f"；条件：{when}"
    shown = [_value_entry(group, labels) for group in list(values.values())[:VALUES_PER_CANDIDATE]]
    listed = "；".join(f"{item['value']}（{_where(item['places'])}）" for item in shown)
    hidden = len(values) - len(shown)
    if hidden:
        listed += f"；另有 {hidden} 个取值未列出"
    statement = f"“{parameter}”（{scope}）的{_BOUND_WORD[bound]}{where}写法不一：{listed}。"
    bare = [group[0] for group in values.values() if group[0].unit]
    notes = [
        f"“{_clip(item.label, LABEL_MAX)}”没写单位，"
        + ("推断不了量纲" if item.unit == "?" else f"按“{item.unit}”读")
        for item in bare
    ]
    review = bool(note) or any(item.unit == "?" for item in bare)
    if notes:
        statement += f"{'；'.join(notes)}。"
    statement += note
    if review:
        statement += "需复核。"
    candidate: dict[str, Any] = {
        "kind": KIND_VALUES,
        "statement": statement,
        "parameter": parameter,
        "object": "、".join(objects),
    }
    if conditions:
        candidate["condition"] = "、".join(conditions)
    if qualifier:
        candidate["qualifier"] = qualifier
    if when:
        candidate["when"] = when
    candidate["values"] = shown
    if hidden:
        candidate["values_not_listed"] = hidden
    if notes:
        candidate["unit_note"] = "；".join(notes)
    if review:
        candidate["needs_review"] = True
    return candidate


def _value_entry(group: list[_Mention], labels: dict[str, str]) -> dict[str, Any]:
    distinct = _distinct(group)
    entry: dict[str, Any] = {
        "value": _clip(group[0].label, LABEL_MAX),
        "places": [_place(item.paragraph, labels, item.quote) for item in distinct[:PLACES_PER_VALUE]],
    }
    if len(distinct) > PLACES_PER_VALUE:
        entry["more_places"] = f"另有 {len(distinct) - PLACES_PER_VALUE} 处未列出"
    return entry


def _distinct(mentions: list[_Mention]) -> list[_Mention]:
    seen: set[str] = set()
    rows: list[_Mention] = []
    for item in mentions:
        if item.paragraph.paragraph_id not in seen:
            seen.add(item.paragraph.paragraph_id)
            rows.append(item)
    return rows


# ---------------------------------------------------------------- table values against the body


def _table_mentions(plan: ParsedPlan, contexts: dict[str, _Context]) -> list[_Mention]:
    """Parameter values in the plan's own tables, keyed like the body's.

    A column whose header names one parameter (坍落度(mm)) gives a value per row, the row's
    label cells naming the objects. A row whose label names one (混凝土入模温度 | ≥10°C) gives
    the value beside it; with several values, each column's header has to name what tells
    them apart (基础 | 柱, 冬期 | 常温). A cell is a value only when nothing but a bound word
    stands beside the number. A bare number takes the unit its header or label states, else
    the dimension's only unit (°C, %); the caption line above the table names objects too.
    """

    order = {paragraph.paragraph_id: index for index, paragraph in enumerate(plan.paragraphs)}
    row_paragraphs = [paragraph for paragraph in plan.paragraphs if paragraph.source == "table"]
    mentions: list[_Mention] = []
    for table in plan.tables:
        shown = [[_cell(cell) for cell in row] for row in table.rows]
        if not shown:
            continue
        header = _header([[_plain(cell) for cell in row] for row in shown])
        heads = [_named_parameter(cell) for cell in shown[0]] if header == 0 else []
        caption = _table_caption(plan, table, row_paragraphs, order)
        for at in range(header + 1, len(shown)):
            row = shown[at]
            labels_ = [
                cell for cell in dict.fromkeys(row)
                if cell and not _INDEX_CELL.match(cell) and _table_value(cell) is None and _named_parameter(cell) is None
            ]
            found: list[tuple[_Hit, str, str, str, str]] = []
            for column, hit in enumerate(heads):
                if hit is not None and column < len(row) and _table_value(row[column]) is not None:
                    head = shown[0][column]
                    found.append((hit, row[column], head, " ".join([*labels_, head[:hit.start]]), head))
            for column, cell in enumerate(row):
                hit = _named_parameter(cell)
                if hit is None or (column < len(heads) and heads[column] is not None):
                    continue
                beside = [(index, row[index]) for index in range(column + 1, len(row)) if _table_value(row[index])]
                written = list(dict.fromkeys(text for _index, text in beside))
                rest = " ".join(item for item in labels_ if item != cell)
                if len(written) == 1:
                    found.append((hit, written[0], cell, f"{cell[:hit.start]} {rest}", cell))
                elif written and header == 0:
                    for index, text in beside:
                        head = shown[0][index] if index < len(shown[0]) else ""
                        if _terms(head, _OBJECT_RES, grades=True) or _terms(head, _CONDITION_RES) or _qualifiers(head):
                            found.append((hit, text, f"{cell} {head}", f"{cell[:hit.start]} {rest} {head}", cell))
            if not found:
                continue
            paragraph = _row_paragraph(row_paragraphs, table.section_path, row)
            if paragraph is None:
                continue
            for hit, cell, label, named, unit_from in found:
                mention = _table_mention(
                    hit, cell, f"表中“{_clip(' '.join(dict.fromkeys([*labels_, label, cell])), LABEL_MAX)}”",
                    f"{named} {caption}", unit_from, contexts[paragraph.paragraph_id],
                    paragraph, order[paragraph.paragraph_id],
                )
                if mention is not None:
                    mentions.append(mention)
    return mentions


def _named_parameter(cell: str) -> _Hit | None:
    """The one parameter a short label cell names (坍落度(mm), 混凝土入模温度)."""

    if len(cell) > 20 or re.search(r"[。;,!?]", cell):
        return None
    hits = _quantities(cell, _Span(0, len(cell)))
    return hits[0] if len(hits) == 1 else None


def _table_value(cell: str) -> tuple[str, re.Match[str]] | None:
    """A cell that is one value with at most a bound word before it (≥10°C, 不大于200mm, 160~200)."""

    text = _plain(cell.strip())
    matches = list(_VALUE_RE.finditer(text))
    if len(matches) != 1 or text[matches[0].end():].strip():
        return None
    prefix = text[:matches[0].start()]
    return (prefix, matches[0]) if _is_connector(prefix) else None


def _table_mention(
    hit: _Hit,
    cell: str,
    label: str,
    named: str,
    unit_from: str,
    context: _Context,
    paragraph: PlanParagraph,
    order: int,
) -> _Mention | None:
    prefix, match = _table_value(cell) or ("", None)
    if match is None:
        return None
    groups = match.groupdict()
    bound = "range" if groups.get("b") else _bound(prefix, (groups.get("post") or "").strip())
    numbers = _numbers(_Value(match.start(), match.end(), False, match), hit.dimension)
    inferred = ""
    if numbers is None:
        if groups.get("ua") or groups.get("ub") or hit.dimension in {"grade", "ratio"}:
            return None
        table = UNITS.get(hit.dimension, {})
        stated = _stated_unit(unit_from, len(unit_from), len(unit_from), table)
        inferred = "" if stated else SOLE_UNITS.get(hit.dimension, "")
        unit = stated or inferred
        first = _signed(groups.get("sign"), groups["a"])
        if unit not in table or (hit.dimension == "percent" and first < 1):
            return None
        second = _signed(groups.get("sign_b"), groups["b"]) if groups.get("b") else None
        numbers = tuple(round(number * table[unit], 6) for number in (first, second) if number is not None)
    own = _specific(set(_terms(named, _OBJECT_RES, grades=True)))
    objects = _specific(own | context.members)
    if not objects:
        return None
    conditions = set(_terms(named, _CONDITION_RES)) | context.conditions
    at = max(paragraph.text.find(cell), 0)
    return _Mention(
        parameter=hit.name,
        objects=_ordered_objects(objects),
        conditions=tuple(sorted(conditions, key=lambda item: _CONDITION_ORDER.get(item, 99))),
        cases=(),
        qualifiers=tuple(sorted(set(_qualifiers(named)) | context.qualifiers)),
        bound=bound,
        numbers=numbers,
        label=label,
        order=order,
        paragraph=paragraph,
        quote=_quote(paragraph.text, 0, len(paragraph.text), at, at + len(cell)),
        quoted=False,
        dimension=hit.dimension,
        unit=inferred,
        own_objects=_ordered_objects(own),
        context_members=_ordered_objects(context.members),
    )


def _row_paragraph(row_paragraphs: list[PlanParagraph], section_path: str, row: list[str]) -> PlanParagraph | None:
    cells = _compact_cells(row)
    for paragraph in row_paragraphs:
        if paragraph.section_path == section_path and _holds(_plain(compact_text(paragraph.text)), cells):
            return paragraph
    return None


def _table_caption(
    plan: ParsedPlan, table: PlanTable, row_paragraphs: list[PlanParagraph], order: dict[str, int],
) -> str:
    """The short line right above a table (表1 柱混凝土技术要求), or ""."""

    first = _row_paragraph(row_paragraphs, table.section_path, [_cell(cell) for cell in table.rows[0]])
    if first is None or order[first.paragraph_id] == 0:
        return ""
    above = plan.paragraphs[order[first.paragraph_id] - 1]
    text = above.text.strip()
    if above.source != "body" or len(text) > 2 * SUBHEADING_MAX or re.search(r"[。;!?]", text):
        return ""
    return text


def _table_candidates(body: list[_Mention], cells: list[_Mention], labels: dict[str, str]) -> list[dict[str, Any]]:
    """A parameter the body and the plan's own table give for the same objects and case, differently.

    Values within the body are compared by _value_candidates and values within tables are not;
    when the body already disagrees with itself and the table only repeats one of its values,
    nothing more is said."""

    keyed: dict[_Key, tuple[list[_Mention], list[_Mention]]] = {}
    for mention in body:
        if not mention.quoted:
            keyed.setdefault(_key(mention), ([], []))[0].append(mention)
    for mention in cells:
        if _key(mention) in keyed:
            keyed[_key(mention)][1].append(mention)
    candidates: list[dict[str, Any]] = []
    for key, (texts, rows) in keyed.items():
        for bound in _BOUNDS:
            left = [item for item in texts if item.bound == bound]
            right = [item for item in rows if item.bound == bound]
            if not any(not _same(text, row) for text in left for row in right):
                continue
            itself = any(
                not _same(one, other) and one.paragraph.paragraph_id != other.paragraph.paragraph_id
                for one in left for other in left
            )
            if itself and all(any(_same(text, row) for text in left) for row in right):
                continue
            candidates.append(_values_candidate(key, bound, [*left, *right], labels, where="正文与表格"))
    return candidates


# ---------------------------------------------------------------- table totals


def _total_candidates(plan: ParsedPlan, labels: dict[str, str]) -> list[dict[str, Any]]:
    """Totals table by table; a table going on from the one before it is added up with it,
    and its total is reported only when it does not add up on its own either."""

    row_texts: dict[str, dict[int, str]] = {}
    for index, paragraph in enumerate(plan.paragraphs):
        if paragraph.source == "table":
            row_texts.setdefault(paragraph.section_path, {})[index] = _plain(compact_text(paragraph.text))
    candidates: list[dict[str, Any]] = []
    whole: PlanTable | None = None
    for at, table in enumerate(plan.tables):
        if whole is not None and _continues(plan, plan.tables[at - 1], table, row_texts.get(table.section_path, {})):
            shift = len(whole.rows)
            whole = replace(table, rows=[*whole.rows, *table.rows])
            alone = _table_totals(plan, table, labels, minimum=1)
            joined = _table_totals(plan, whole, labels) if alone else {}
            found = {
                (row, column): joined[(row + shift, column)]
                for row, column in alone if (row + shift, column) in joined
            }
        else:
            whole = table
            found = _table_totals(plan, table, labels)
        whole = _since_last_total(whole)
        candidates.extend(found.values())
    return candidates


def _since_last_total(table: PlanTable) -> PlanTable:
    """The header and the rows after the last 合计 row: all a later total can still cover."""

    rows = [[_plain(_cell(cell)) for cell in row] for row in table.rows]
    header = _header(rows)
    closing = [
        index for index in range(header + 1, len(rows))
        if any(_TOTAL_WORD.search(cell) and not _SUBTOTAL_WORD.search(cell) for cell in rows[index])
    ]
    if not closing:
        return table
    return replace(table, rows=[*table.rows[:header + 1], *table.rows[closing[-1] + 1:]])


def _table_totals(
    plan: ParsedPlan, table: PlanTable, labels: dict[str, str], *, minimum: int = 2,
) -> dict[tuple[int, int], dict[str, Any]]:
    """Candidates by (row, column) of the total cell, for totals over at least ``minimum`` rows.

    A 小计 row sums the rows since the previous total; a 合计 row after 小计 rows sums
    them and the rows after the last one. Rows starting 其中 are not items, and a
    per-item column (单机功率, 单价) is not summed.
    """

    shown = [[_cell(cell) for cell in row] for row in table.rows]
    rows = [[_plain(cell) for cell in row] for row in shown]
    header = _header(rows)
    candidates: dict[tuple[int, int], dict[str, Any]] = {}
    start = header + 1
    partials: list[int] = []
    for index in range(header + 1, len(rows)):
        row = rows[index]
        label_at = next((at for at, cell in enumerate(row) if _TOTAL_WORD.search(cell)), None)
        if label_at is None:
            continue
        subtotal = bool(_SUBTOTAL_WORD.search(row[label_at]))
        items = [item for item in range(start, index) if not _breaks_down(rows[item])]
        if partials and not subtotal:
            items = [*partials, *items]
        columns = range(label_at + 1, len(row)) if len(items) >= minimum else ()
        for column in columns:
            if header >= 0 and column < len(rows[header]) and _PER_ITEM_COLUMN.search(rows[header][column]):
                continue
            candidate = _column_total(plan, table, labels, shown, header, index, label_at, column, items)
            if candidate is not None:
                candidates[(index, column)] = candidate
        partials = [*partials, index] if subtotal else []
        start = index + 1
    return candidates


def _header(rows: list[list[str]]) -> int:
    """0 when the first row labels the columns (工种 | 人数, or 3月 | 4月), else -1."""

    first = rows[0] if rows else []
    labelled = not any(_cell_value(cell) or _TOTAL_WORD.search(cell) for cell in first)
    return 0 if first and (labelled or _numbered_labels(rows)) else -1


def _breaks_down(row: list[str]) -> bool:
    """A row like 其中:焊工 | 5 details the row above it."""

    label = next((cell for cell in row if cell and not _INDEX_CELL.match(cell)), "")
    return bool(_BREAKDOWN_LABEL.match(label))


def _continues(plan: ParsedPlan, before: PlanTable, table: PlanTable, row_texts: dict[int, str]) -> bool:
    """Whether ``table`` goes on from ``before`` past a page break: same section and columns,
    no header row of its own, and nothing but a 续表 caption between the two.

    ``row_texts`` holds the section's table-row paragraphs by index, compacted.
    """

    if before.section_path != table.section_path or not before.rows or not table.rows:
        return False
    if len(table.rows[0]) != len(before.rows[-1]):
        return False
    if _header([[_plain(_cell(cell)) for cell in row] for row in table.rows]) == 0:
        return False
    first, last = _compact_cells(table.rows[0]), _compact_cells(before.rows[-1])
    for at, text in row_texts.items():
        if not _holds(text, first):
            continue
        back = at - 1
        if back >= 0 and back not in row_texts and _CONTINUED_CAPTION.match(plan.paragraphs[back].text):
            back -= 1
        if back in row_texts and _holds(row_texts[back], last):
            return True
    return False


def _compact_cells(row: Sequence[str]) -> list[str]:
    return [cell for cell in (_plain(compact_text(item)) for item in row) if cell]


def _holds(text: str, cells: list[str]) -> bool:
    return bool(cells) and all(cell in text for cell in cells)


def _numbered_labels(rows: list[list[str]]) -> bool:
    """A first row like 项目 | 3月 | 4月 (or 2024年, 1层) is a header: no cell below carries its units."""

    if len(rows) < 3 or any(_TOTAL_WORD.search(cell) for cell in rows[0]):
        return False
    units = {item[2] for item in map(_cell_value, rows[0][1:]) if item is not None}
    below = {item[2] for row in rows[1:] for item in map(_cell_value, row[1:]) if item is not None}
    return bool(units) and "" not in units and units.isdisjoint(below)


def _column_total(
    plan: ParsedPlan,
    table: PlanTable,
    labels: dict[str, str],
    shown: list[list[str]],
    header: int,
    index: int,
    label_at: int,
    column: int,
    items: list[int],
) -> dict[str, Any] | None:
    """The candidate for one total cell; ``shown`` holds the cells as written, ``items`` the rows it covers."""

    row = shown[index]
    written = row[column]
    total = _cell_value(_plain(written))
    if total is None or written == row[label_at]:
        return None
    parsed = [_cell_value(_plain(shown[item][column])) if column < len(shown[item]) else None for item in items]
    if any(item is None for item in parsed):
        return None
    units = {item[2] for item in parsed}
    if len(units) > 1:
        return None
    unit = units.pop()
    if total[2] and unit and total[2] != unit:
        return None
    unit = unit or total[2]
    low = sum(item[0] for item in parsed)
    high = sum(item[1] for item in parsed)
    tolerance = 0.5 * 10 ** -_decimals(_plain(written))
    if total[0] == total[1]:
        if low - tolerance <= total[0] <= high + tolerance:
            return None
        relation = "与所写合计不同" if low == high else "所写合计不在这个范围内"
    else:
        if total[0] - tolerance <= low and high <= total[1] + tolerance:
            return None
        relation = f"不在 {_number_text(total[0])}～{_number_text(total[1])}{unit} 之内"
    recomputed = (
        f"{_number_text(low)}{unit}" if low == high
        else f"{_number_text(low)}～{_number_text(high)}{unit}"
    )
    label = row[label_at]
    place = _table_row_place(plan, table, labels, label, written)
    if place is None:
        return None
    column_name = _clip(shown[header][column], FIELD_MAX) if 0 <= header and column < len(shown[header]) else ""
    section = labels.get(table.section_path, table.section_path)
    named = f"“{column_name}”" if column_name else ""
    listed = items[:ROWS_PER_CANDIDATE]
    statement = (
        f"{section}的表格中“{_clip(label, FIELD_MAX)}”一行写“{written}”；上方 {len(items)} 行{named}"
        f"逐项相加为 {recomputed}，{relation}。"
    )
    hidden = len(items) - len(listed)
    if hidden:
        statement += f"分项只列出前 {len(listed)} 行，另有 {hidden} 行未列出。"
    candidate: dict[str, Any] = {
        "kind": KIND_TOTAL,
        "statement": statement,
        "column": column_name,
        "written": written,
        "recomputed": recomputed,
        "rows": [_clip(_row_text(shown[item]), ROW_TEXT_MAX) for item in listed],
        "places": [place],
    }
    if hidden:
        candidate["rows_not_listed"] = hidden
    return candidate


def _cell(text: str) -> str:
    return " ".join(str(text or "").split())


def _plain(text: str) -> str:
    """Text as compared and summed: thousands separators dropped (3,600 → 3600)."""

    return _THOUSANDS.sub("", text)


def _cell_value(text: str) -> tuple[float, float, str] | None:
    match = _CELL_VALUE.match(text)
    if match is None:
        return None
    low = float(match.group("a"))
    high = float(match.group("b")) if match.group("b") else low
    return low, high, match.group("unit") or ""


def _decimals(text: str) -> int:
    match = re.search(r"\d+\.(\d+)", text)
    return len(match.group(1)) if match else 0


def _number_text(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _row_text(row: list[str]) -> str:
    cells: list[str] = []
    for index, cell in enumerate(row):
        if not cell or (index == 0 and _INDEX_CELL.match(cell)) or (cells and cells[-1] == cell):
            continue
        cells.append(cell)
    return " ".join(cells)


def _table_row_place(
    plan: ParsedPlan, table: PlanTable, labels: dict[str, str], label: str, written: str,
) -> dict[str, Any] | None:
    wanted = (_plain(compact_text(label)), _plain(compact_text(written)))
    for paragraph in plan.paragraphs:
        if paragraph.section_path != table.section_path or paragraph.source != "table":
            continue
        compact = _plain(compact_text(paragraph.text))
        if all(item in compact for item in wanted):
            at = max(paragraph.text.find(label), 0)
            return _place(paragraph, labels, _quote(paragraph.text, 0, len(paragraph.text), at, at + len(label)))
    return None


# ---------------------------------------------------------------- placeholders and overview


def _placeholder_candidates(
    plan: ParsedPlan, labels: dict[str, str], overview: _Overview | None,
) -> list[dict[str, Any]]:
    found: dict[str, list[tuple[PlanParagraph, int, int]]] = {}
    for paragraph in plan.paragraphs:
        for match in _PLACEHOLDER.finditer(paragraph.text):
            found.setdefault(match.group(0), []).append((paragraph, match.start(), match.end()))
    candidates: list[dict[str, Any]] = []
    for text, hits in found.items():
        field = _overview_field_holding(plan, overview, text)
        statement = f"方案中出现占位写法“{text}”（{len(hits)} 处），没有写出具体名称"
        if field:
            statement += f"；工程概况“{field}”一栏写的就是“{text}”"
        candidate: dict[str, Any] = {"kind": KIND_PLACEHOLDER, "statement": statement + "。", "text": text}
        candidates.append(_with_places(candidate, hits, labels))
    return candidates


def _overview_field_holding(plan: ParsedPlan, overview: _Overview | None, text: str) -> str:
    if overview is None:
        return ""
    for table in plan.tables:
        if table.section_path not in overview.paths:
            continue
        for row in table.rows:
            cells = [_cell(cell) for cell in row]
            for index, cell in enumerate(cells[1:], start=1):
                if text in cell and cells[index - 1] and text not in cells[index - 1]:
                    return _clip(cells[index - 1], FIELD_MAX)
    return ""


def _overview(plan: ParsedPlan, labels: dict[str, str]) -> _Overview | None:
    """What the plan's own overview chapter says about use, storeys, height and place."""

    tops = [
        section for section in plan.sections
        if section.level == min((item.level for item in plan.sections), default=1)
        and _OVERVIEW_TITLE.search(section.title)
    ]
    if not tops:
        return None
    roots = {section.path for section in tops}
    paths = {
        section.path for section in plan.sections
        if section.path in roots or any(section.path.startswith(f"{root}.") for root in roots)
    }
    paragraphs = [item for item in plan.paragraphs if item.section_path in paths]
    tables = [item for item in plan.tables if item.section_path in paths]
    overview = _Overview(
        paths=frozenset(paths),
        label=labels.get(tops[0].path, tops[0].title),
        text="\n".join(item.text for item in paragraphs),
    )
    _read_use(overview, paragraphs, tables, labels)
    _read_storeys(overview, paragraphs)
    height = _HEIGHT.search(overview.text)
    overview.height = float(height.group(1)) if height else None
    _read_location(overview, plan, paragraphs, tables)
    return overview


def _read_use(
    overview: _Overview,
    paragraphs: list[PlanParagraph],
    tables: list[PlanTable],
    labels: dict[str, str],
) -> None:
    use = ""
    for table in tables:
        for row in table.rows:
            cells = [_cell(cell) for cell in row]
            for index, cell in enumerate(cells):
                if not use and _USE_CELL.search(cell) and len(cell) <= 12:
                    use = next((item for item in cells[index + 1:] if item and item != cell), "")
    if not use:
        match = _USE_TEXT.search(overview.text)
        use = match.group(1) if match else ""
    if not use or _EMPTY_CELL.match(use):
        return
    overview.use = _clip(use, FIELD_MAX)
    overview.categories = tuple(
        category for category, words in USE_CATEGORIES if any(word in use for word in words)
    )
    holder = next(
        (item for item in paragraphs if use in item.text and _USE_CELL.search(item.text)),
        next((item for item in paragraphs if use in item.text), None),
    )
    if holder is not None:
        overview.use_place = _place(holder, labels, _window(holder.text, holder.text.find(use), len(use)))


def _read_storeys(overview: _Overview, paragraphs: list[PlanParagraph]) -> None:
    """The most storeys any "地上…层" in the overview states (1#楼地上6层;2#楼地上18层 → 18)."""

    best: tuple[int, str] | None = None
    for paragraph in paragraphs:
        for at in (match.start() for match in re.finditer("地上", paragraph.text)):
            tail = _storey_span(paragraph.text[at:])
            numbers = [_storey_number(match.group(1)) for match in _STOREYS.finditer(tail)]
            numbers = [item for item in numbers if item]
            if numbers and (best is None or max(numbers) > best[0]):
                best = (max(numbers), _clip(" ".join(tail.split()), LABEL_MAX))
    if best is None:
        match = _STOREYS_ALONE.search(overview.text)
        number = _storey_number(match.group(1)) if match else None
        if match and number:
            best = (number, match.group(0))
    if best is not None:
        overview.storeys, overview.storeys_text = best


def _storey_span(text: str) -> str:
    """The leading pieces that state storeys: "地上3层,局部4层,框架结构" -> "地上3层,局部4层"."""

    tail = re.split(r"地下|层高|裙楼|[。;]", text)[0]
    end = 0
    for piece in re.finditer(r"[^,、]+", tail):
        if not _STOREYS.search(piece.group(0)):
            break
        end = piece.end()
    return tail[:end]


def _storey_number(raw: str) -> int | None:
    return int(raw) if raw.isdigit() else chinese_number(raw)


def _read_location(
    overview: _Overview,
    plan: ParsedPlan,
    paragraphs: list[PlanParagraph],
    tables: list[PlanTable],
) -> None:
    address: str | None = None
    for table in tables:
        for row in table.rows:
            cells = [_cell(cell) for cell in row]
            for index, cell in enumerate(cells):
                if address is None and _ADDRESS_CELL.match(compact_text(cell)):
                    address = next((item for item in cells[index + 1:] if item != cell), "")
    if address is None:
        match = _ADDRESS_TEXT.search(overview.text)
        address = match.group(1).strip() if match else None
    if address is not None and not _EMPTY_CELL.match(address):
        overview.address = address
        overview.places = tuple(dict.fromkeys(_place_names(address, companies=True)))
    else:
        overview.address_missing = address is not None
        stated = _stated_location(plan)
        if stated is not None:
            overview.address, overview.address_where, overview.places = stated
        else:
            named = "\n".join(
                item.text for item in plan.paragraphs
                if item.section_path in overview.paths or item.source == "preamble"
            )
            overview.places = tuple(dict.fromkeys(_place_names(named, companies=True)))
            overview.places_from_names = bool(overview.places)
    overview.provinces = tuple(dict.fromkeys(PLACE_PROVINCE[name] for name in overview.places))


def _stated_location(plan: ParsedPlan) -> tuple[str, str, tuple[str, ...]] | None:
    """Where the plan says the project is (本工程位于沈阳市浑南区), outside 编制依据 and book titles."""

    labels = _section_labels(plan)
    basis = _basis_paths(plan)
    for paragraph in plan.paragraphs:
        if paragraph.section_path in basis:
            continue
        for match in _PROJECT_AT.finditer(_mask_titles(paragraph.text)):
            phrase = (match.group(1) or match.group(2) or "").strip()
            names = tuple(dict.fromkeys(_place_names(phrase, companies=False)))
            if names:
                return phrase, labels.get(paragraph.section_path, paragraph.section_path), names
    return None


def _place_names(text: str, *, companies: bool) -> list[str]:
    names: list[str] = []
    for match in _PLACE_RE.finditer(text):
        name = match.group(0)
        if not is_place_mention(text, match.start(), name):
            continue
        if not companies and COMPANY_TAIL.match(text, match.end()):
            continue
        names.append(name)
    return names


def _overview_candidates(
    plan: ParsedPlan, labels: dict[str, str], overview: _Overview | None,
) -> list[dict[str, Any]]:
    if overview is None:
        return []
    excluded = set(overview.paths) | _basis_paths(plan)
    body = [
        item for item in plan.paragraphs
        if item.section_path not in excluded and item.source != "preamble" and item.section_path
    ]
    candidates: list[dict[str, Any]] = []
    if overview.categories:
        for category, pattern in _USE_WORD_RES:
            if category in overview.categories:
                continue
            for word, hits in _word_hits(body, pattern, about_site=True).items():
                candidates.append(_overview_candidate(
                    word, hits, labels,
                    f"正文用了{category}用语“{word}”（{len(hits)} 处）；"
                    f"工程概况写用途为“{overview.use}”。",
                    overview.use_place,
                ))
    if _low_rise(overview):
        for word, hits in _word_hits(body, _HIGH_RISE_RE, about_site=True).items():
            height = f"、建筑高度 {_number_text(overview.height)}m" if overview.height is not None else ""
            candidates.append(_overview_candidate(
                word, hits, labels,
                f"正文写“{word}”（{len(hits)} 处）；工程概况写层数为“{overview.storeys_text}”"
                f"{height}，概况中没有“高层”。",
                None,
            ))
    if overview.provinces:
        for name, hits in _foreign_places(body, overview).items():
            province = PLACE_PROVINCE[name]
            where = f"{province}，" if province != name else ""
            candidates.append(_overview_candidate(
                name, hits, labels,
                f"正文提到地名“{name}”（{where}{len(hits)} 处）；{_location_basis(overview)}。",
                None,
            ))
    return candidates


def _overview_candidate(
    word: str,
    hits: list[tuple[PlanParagraph, int, int]],
    labels: dict[str, str],
    statement: str,
    basis: dict[str, Any] | None,
) -> dict[str, Any]:
    candidate: dict[str, Any] = {"kind": KIND_OVERVIEW, "statement": statement, "word": word}
    if basis:
        candidate["basis"] = basis
    return _with_places(candidate, hits, labels)


def _low_rise(overview: _Overview) -> bool:
    if "高层" in overview.text:
        return False
    if overview.height is not None:
        return overview.height <= HIGH_RISE_HEIGHT_M
    return overview.storeys is not None and overview.storeys < HIGH_RISE_STOREYS


def _location_basis(overview: _Overview) -> str:
    where = "、".join(
        name if PLACE_PROVINCE[name] == name else f"{name}（{PLACE_PROVINCE[name]}）"
        for name in overview.places[:PLACES_PER_CANDIDATE]
    ) + ("等" if len(overview.places) > PLACES_PER_CANDIDATE else "")
    address = _clip(overview.address or "", LABEL_MAX)
    if address and not overview.address_where:
        return f"工程概况写工程地址为“{address}”"
    lead = "工程概况的工程地址一栏未填" if overview.address_missing else "工程概况未写工程地址"
    if address:
        return f"{lead}，“{overview.address_where}”写工程位于“{address}”"
    return f"{lead}，概况和封面中的单位名称所在地为{where}"


def _foreign_places(
    body: list[PlanParagraph], overview: _Overview,
) -> dict[str, list[tuple[PlanParagraph, int, int]]]:
    found: dict[str, list[tuple[PlanParagraph, int, int]]] = {}
    for paragraph in body:
        text = _mask_titles(paragraph.text)
        for match in _PLACE_RE.finditer(text):
            name = match.group(0)
            if PLACE_PROVINCE[name] in overview.provinces or not is_place_mention(text, match.start(), name):
                continue
            if COMPANY_TAIL.match(text, match.end()) or MATERIAL_ORIGIN.match(text, match.end()):
                continue
            found.setdefault(name, []).append((paragraph, match.start(), match.end()))
    return found


def _word_hits(
    paragraphs: list[PlanParagraph], pattern: re.Pattern[str], *, about_site: bool = False,
) -> dict[str, list[tuple[PlanParagraph, int, int]]]:
    """Hits of ``pattern``; with ``about_site``, not those put around the site or in a general remark."""

    found: dict[str, list[tuple[PlanParagraph, int, int]]] = {}
    for paragraph in paragraphs:
        text = _mask_titles(paragraph.text)
        for match in pattern.finditer(text):
            if about_site and _around_site(text, match.start()):
                continue
            found.setdefault(match.group(0), []).append((paragraph, match.start(), match.end()))
    return found


def _around_site(text: str, at: int) -> bool:
    """Whether the clause before ``at`` puts the hit around the site (周边住户, 已建高层, 东侧为…)
    or in a remark on where a method applies (施工电梯适用于高层建筑)."""

    start = 0
    for sentence in _sentences(text):
        for clause in _clauses(text, sentence):
            if clause.start <= at < clause.end:
                start = clause.start
    if _SURROUNDINGS_RE.search(text, start, at) is not None:
        return True
    return _GENERAL_REMARK_RE.search(text, start, at) is not None


def _mask_titles(text: str) -> str:
    """Book titles (《…》) name other documents; blank them, keeping offsets."""

    return _TITLE_SPAN.sub(lambda match: " " * len(match.group(0)), text)


def _basis_paths(plan: ParsedPlan) -> set[str]:
    roots = {section.path for section in plan.sections if _BASIS_TITLE.search(section.title)}
    return {
        section.path for section in plan.sections
        if section.path in roots or any(section.path.startswith(f"{root}.") for root in roots)
    }


def _overview_card(overview: _Overview | None) -> dict[str, Any]:
    if overview is None:
        return {"found": False, "note": "方案中没有工程概况章节，未做与概况相符的检查。"}
    card: dict[str, Any] = {"found": True, "section": overview.label}
    if overview.use:
        card["use"] = overview.use
    if overview.storeys_text:
        card["storeys"] = overview.storeys_text
    if overview.height is not None:
        card["height_m"] = overview.height
    if overview.provinces:
        card["location"] = _location_basis(overview)
    elif overview.address:
        card["location"] = f"工程地址“{_clip(overview.address, LABEL_MAX)}”中没有可识别的省市名，未做外地地名检查"
    else:
        card["location"] = "概况中没有工程地址或可识别的地名，未做外地地名检查"
    return card


# ---------------------------------------------------------------- magnitudes


def _magnitude_candidates(plan: ParsedPlan, labels: dict[str, str]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for paragraph in plan.paragraphs:
        if paragraph.source != "body":
            continue
        for match in _REBAR_LENGTH.finditer(paragraph.text):
            diameter = int(match.group("d"))
            length = float(match.group("length"))
            millimetres = length * _REBAR_SCALE[match.group("unit")]
            if not diameter or millimetres <= REBAR_LENGTH_FACTOR * diameter:
                continue
            sentence = next(span for span in _sentences(paragraph.text) if span.start <= match.start() < span.end)
            if _TIE_BAR.search(paragraph.text, sentence.start, match.end()):
                continue
            written = f"{match.group('length')}{match.group('unit')}"
            candidates.append({
                "kind": KIND_MAGNITUDE,
                "statement": (
                    f"“{match.group(0)}”中 {written} 合 {_number_text(millimetres)}mm，"
                    f"是钢筋直径 {diameter}mm 的 {_number_text(round(millimetres / diameter))} 倍。"
                ),
                "places": _places([(paragraph, match.start(), match.end())], labels),
            })
    return candidates


def _unit_candidates(plan: ParsedPlan, labels: dict[str, str]) -> list[dict[str, Any]]:
    """A quantity written in a unit of another dimension (拧紧力矩值(N/m) for a torque), listed
    with the plan's other units for it; units of one dimension (MPa, N/mm2) agree."""

    found: dict[str, list[tuple[PlanParagraph, int, int, str, tuple[int, ...]]]] = {}
    for paragraph in plan.paragraphs:
        if paragraph.source not in {"body", "table"}:
            continue
        text = _mask_titles(paragraph.text)
        for name, _dimension, _example, pattern in _PHYSICAL_RES:
            for match in pattern.finditer(text):
                written = _written_unit(text, match.end())
                if written is None:
                    continue
                unit, end = written
                vector = _unit_dimension(unit)
                if vector is not None:
                    found.setdefault(name, []).append((paragraph, match.start(), end, unit, vector))
    candidates: list[dict[str, Any]] = []
    for name, expected, example, _pattern in _PHYSICAL_RES:
        hits = found.get(name, [])
        if all(hit[4] == expected for hit in hits):
            continue
        groups: dict[tuple[tuple[int, ...], str], list[tuple[PlanParagraph, int, int, str, tuple[int, ...]]]] = {}
        for hit in hits:
            groups.setdefault((hit[4], hit[3]), []).append(hit)
        # Wrong units are listed first when there are too many to list, then shown in the plan's order.
        ordered = list(enumerate(groups.items()))
        kept = sorted(ordered, key=lambda item: item[1][0][0] == expected)[:VALUES_PER_CANDIDATE]
        shown = [entry for _index, entry in sorted(kept, key=lambda item: item[0])]
        values = []
        for (_vector, _unit), group in shown:
            paragraph, start, end = group[0][0], group[0][1], group[0][2]
            places = _places([(item[0], item[1], item[2]) for item in group], labels)
            value: dict[str, Any] = {
                "value": _clip(paragraph.text[start:end].strip(), LABEL_MAX),
                "places": places[:PLACES_PER_VALUE],
            }
            if len(places) > PLACES_PER_VALUE:
                value["more_places"] = f"另有 {len(places) - PLACES_PER_VALUE} 处未列出"
            values.append(value)
        listed = "；".join(
            f"“{unit}”（{DIMENSION_NAMES.get(vector, '其他量纲')}，{_where(value['places'])}）"
            for ((vector, unit), _group), value in zip(shown, values)
        )
        wrong = "、".join(f"“{unit}”" for (vector, unit), _group in shown if vector != expected)
        hidden = len(groups) - len(shown)
        statement = (
            f"{name}的单位应是{DIMENSION_NAMES[expected]}（如 {example}）；方案里写了：{listed}"
            + (f"；另有 {hidden} 种写法未列出" if hidden else "")
            + f"。其中{wrong}不是{name}的单位。"
        )
        candidate: dict[str, Any] = {"kind": KIND_MAGNITUDE, "statement": statement, "quantity": name, "values": values}
        if hidden:
            candidate["values_not_listed"] = hidden
        candidates.append(candidate)
    return candidates


def _written_unit(text: str, at: int) -> tuple[str, int] | None:
    """The unit written right after a quantity's name: in brackets (拧紧扭矩(N·m)) or after its value (为100N·m)."""

    match = _UNIT_AFTER.match(text, at)
    if match is None:
        match = _VALUE_AFTER.match(text, at)
        if match is None or not _is_connector(match.group("connector")):
            return None
    unit = match.group("unit").rstrip("/·.*×•⋅-")
    return (unit, match.end()) if unit else None


def _unit_dimension(unit: str) -> tuple[int, ...] | None:
    """Exponents of kg, m, s and A for a written unit (N·m, kN/m2, MPa); None when a piece is unknown."""

    if unit in UNIT_CONVENTIONS:
        return UNIT_CONVENTIONS[unit]
    vector = [0, 0, 0, 0]
    sign = 1
    for piece in _UNIT_OPERATOR.split(unit):
        if piece == "/":
            sign = -1
        elif piece and not _UNIT_OPERATOR.fullmatch(piece):
            token = _UNIT_TOKEN.fullmatch(piece)
            if token is None:
                return None
            base = "Pa" if token.group("base").lower() == "pa" else token.group("base")
            power = int(token.group("power") or 1)
            vector = [total + sign * power * part for total, part in zip(vector, UNIT_DIMENSIONS[base])]
    return tuple(vector)


# ---------------------------------------------------------------- material lists


def _material_candidates(
    plan: ParsedPlan, labels: dict[str, str], overview: _Overview | None,
) -> list[dict[str, Any]]:
    """Bar grades, electrodes and admixtures the body uses that the plan's own material list
    leaves out (I级钢筋 is HPB300), and a use the list gives another grade for (箍筋 HPB300 in
    the list, 箍筋采用HRB400 in the body). Without a list nothing is judged."""

    lists, listed_at = _material_lists(plan, labels, overview)
    if not lists:
        return []
    basis = _basis_paths(plan)
    uses = [
        use for use in _material_uses(plan)
        if use.paragraph.paragraph_id not in listed_at and use.paragraph.section_path not in basis
    ]
    candidates: list[dict[str, Any]] = []
    for category, listing in lists.items():
        missing: dict[str, list[_MaterialUse]] = {}
        clashes: dict[tuple[str, str], list[_MaterialUse]] = {}
        for use in uses:
            if use.category != category:
                continue
            if not set(use.keys) & set(listing.keys):
                missing.setdefault(use.keys[0], []).append(use)
            elif use.usage and listing.usage.get(use.usage) and not set(use.keys) & listing.usage[use.usage]:
                clashes.setdefault((use.usage, use.keys[0]), []).append(use)
        listed = "、".join(dict.fromkeys(listing.keys.values()))
        for key, hits in missing.items():
            old = [hit.written for hit in hits if key not in hit.written]
            alias = f"；“{old[0]}”是 {key} 的旧称" if old else ""
            candidates.append(_material_candidate(
                hits, listing, labels, key,
                f"正文写到{_written_list(hits)}（{len(_distinct_uses(hits))} 处{alias}），方案自己的{listing.noun}"
                f"（{listing.where}）只列 {listed}，没有这一{_MATERIAL_NOUN[category]}。",
            ))
        for (usage, key), hits in clashes.items():
            allowed = "、".join(sorted(listing.usage[usage]))
            candidates.append(_material_candidate(
                hits, listing, labels, key,
                f"方案自己的{listing.noun}（{listing.where}）写{usage}用 {allowed}，"
                f"正文写{usage}用{_written_list(hits)}（{len(_distinct_uses(hits))} 处）。",
            ))
    return candidates


def _material_candidate(
    hits: list[_MaterialUse], listing: _MaterialList, labels: dict[str, str], key: str, statement: str,
) -> dict[str, Any]:
    written: dict[str, list[_MaterialUse]] = {}
    for hit in hits:
        written.setdefault(hit.written, []).append(hit)
    values = []
    for text, group in list(written.items())[:VALUES_PER_CANDIDATE]:
        places = _places([(hit.paragraph, hit.start, hit.end) for hit in group], labels)
        value: dict[str, Any] = {"value": _clip(text, LABEL_MAX), "places": places[:PLACES_PER_VALUE]}
        if len(places) > PLACES_PER_VALUE:
            value["more_places"] = f"另有 {len(places) - PLACES_PER_VALUE} 处未列出"
        values.append(value)
    candidate: dict[str, Any] = {
        "kind": KIND_MATERIAL,
        "statement": statement,
        "material": key,
        "listed": "、".join(dict.fromkeys(listing.keys.values())),
        "values": values,
        "places": listing.places[:PLACES_PER_CANDIDATE],
    }
    if len(written) > VALUES_PER_CANDIDATE:
        candidate["values_not_listed"] = len(written) - VALUES_PER_CANDIDATE
    if len(listing.places) > PLACES_PER_CANDIDATE:
        candidate["more_places"] = f"另有 {len(listing.places) - PLACES_PER_CANDIDATE} 处未列出"
    return candidate


def _written_list(hits: list[_MaterialUse]) -> str:
    forms = list(dict.fromkeys(hit.written for hit in hits))
    shown = "".join(f"“{_clip(text, LABEL_MAX)}”" for text in forms[:VALUES_PER_CANDIDATE])
    return shown + ("等" if len(forms) > VALUES_PER_CANDIDATE else "")


def _distinct_uses(hits: list[_MaterialUse]) -> set[tuple[str, int]]:
    return {(hit.paragraph.paragraph_id, hit.start) for hit in hits}


def _material_lists(
    plan: ParsedPlan, labels: dict[str, str], overview: _Overview | None,
) -> tuple[dict[str, _MaterialList], set[str]]:
    """The plan's own material lists by category, and the paragraphs holding them.

    A list is a table in the overview chapter or a 材料 section (or one whose header says
    材料) with rows labelled by a short cell naming the category (钢筋与焊条 | HRB400、HRB500),
    or an overview line like 钢筋采用HRB400、HPB300. A category counts as listed only when
    the list names at least one grade or kind of it. A row label naming a bar use (箍筋)
    ties its grades to that use.
    """

    paths = set(overview.paths) if overview is not None else set()
    paths |= {section.path for section in plan.sections if _MATERIAL_TITLE.search(section.title or "")}
    row_paragraphs = [paragraph for paragraph in plan.paragraphs if paragraph.source == "table"]
    lists: dict[str, _MaterialList] = {}
    listed_at: set[str] = set()

    def add(
        category: str, keys: dict[str, str], paragraph: PlanParagraph, quote: str, where: str, usage: list[str], noun: str,
    ) -> None:
        if not keys:
            return
        listing = lists.setdefault(category, _MaterialList({}, [], where, {}, noun))
        listing.keys.update({key: text for key, text in keys.items() if key not in listing.keys})
        if paragraph.paragraph_id not in {place["paragraph_id"] for place in listing.places}:
            listing.places.append(_place(paragraph, labels, quote))
        for kind in usage:
            listing.usage.setdefault(kind, set()).update(keys)
        listed_at.add(paragraph.paragraph_id)

    for table in plan.tables:
        shown = [[_cell(cell) for cell in row] for row in table.rows]
        if not shown or (table.section_path not in paths and not _MATERIAL_TITLE.search(" ".join(shown[0]))):
            continue
        for row in shown:
            cells = [cell for cell in dict.fromkeys(row) if cell and not _INDEX_CELL.match(cell)]
            short = [cell for cell in cells if len(cell) <= 12 and not re.search(r"[。;,!?]", cell)]
            named = [category for category, pattern in _CATEGORY_RES if any(pattern.search(cell) for cell in short)]
            admixtures = [cell for cell in short if _material_keys("外加剂", cell)]
            if admixtures:
                named.append("外加剂")
            if not named:
                continue
            paragraph = _row_paragraph(row_paragraphs, table.section_path, row)
            if paragraph is None:
                continue
            label = next((cell for cell in short if any(pattern.search(cell) for _c, pattern in _CATEGORY_RES)), short[0])
            where = f"{labels.get(table.section_path, table.section_path)}“{_clip(label, FIELD_MAX)}”一行"
            usage = [kind for cell in short for kind in _terms(cell, _BAR_KIND_RES)]
            text = " ".join(cells)
            at = max(paragraph.text.find(label), 0)
            quote = _quote(paragraph.text, 0, len(paragraph.text), at, at + len(label))
            for category in dict.fromkeys(named):
                add(category, _material_keys(category, text), paragraph, quote, where,
                    usage if category == "钢筋" else [], "材料表")
    for paragraph in plan.paragraphs:
        if paragraph.source != "body" or paragraph.section_path not in paths:
            continue
        text = _mask_titles(paragraph.text)
        for sentence in _sentences(text):
            for clause in _clauses(text, sentence):
                line = _LIST_LINE.search(text, clause.start, clause.end)
                if line is None:
                    continue
                category = {"钢材": "钢筋", "焊丝": "焊条"}.get(line.group("category"), line.group("category"))
                keys = _material_keys(category, text[line.end():clause.end])
                where = labels.get(paragraph.section_path, paragraph.section_path)
                add(category, keys, paragraph, _window(paragraph.text, line.start(), clause.end - line.start()), where, [],
                    "材料清单")
    return lists, listed_at


def _material_keys(category: str, text: str) -> dict[str, str]:
    """Grades or kinds of one category named in ``text``, by key (HRB400E → HRB400, I级钢 → HPB300)."""

    keys: dict[str, str] = {}
    if category == "钢筋":
        for match in _BAR_GRADE_RE.finditer(text):
            keys.setdefault(f"{match.group('series')}{match.group('strength')}", match.group(0))
        for match in _OLD_BAR_RE.finditer(text):
            for key in OLD_BAR_GRADES[match.group("old")]:
                keys.setdefault(key, match.group(0))
    elif category == "焊条":
        for match in _ELECTRODE_RE.finditer(text):
            keys.setdefault(f"E{match.group('grade')}", match.group(0))
    else:
        for canonical, pattern in _ADMIXTURE_RES:
            match = pattern.search(text)
            if match is not None:
                keys.setdefault(canonical, match.group(0))
    return keys


def _material_uses(plan: ParsedPlan) -> list[_MaterialUse]:
    """Grades and kinds the body names: any bar grade or electrode, an admixture only where it
    is added (掺入膨胀剂, 减水剂掺量). Sentences quoting a code or about substituting bars are skipped."""

    uses: list[_MaterialUse] = []
    for paragraph in plan.paragraphs:
        if paragraph.source != "body":
            continue
        text = _mask_titles(paragraph.text)
        for sentence in _sentences(text):
            piece = text[sentence.start:sentence.end]
            if _quotes_code(piece):
                continue
            for clause in _clauses(text, sentence):
                found: list[tuple[str, tuple[str, ...], re.Match[str], str]] = []
                if not _SUBSTITUTE.search(piece):
                    found += [
                        ("钢筋", (f"{match.group('series')}{match.group('strength')}",), match, match.group(0))
                        for match in _BAR_GRADE_RE.finditer(text, clause.start, clause.end)
                    ]
                    found += [
                        ("钢筋", OLD_BAR_GRADES[match.group("old")], match, match.group(0))
                        for match in _OLD_BAR_RE.finditer(text, clause.start, clause.end)
                    ]
                found += [
                    ("焊条", (f"E{match.group('grade')}",), match, match.group(0))
                    for match in _ELECTRODE_RE.finditer(text, clause.start, clause.end)
                ]
                for (canonical, use), (_canonical, name) in zip(_ADMIXTURE_USE_RES, _ADMIXTURE_RES):
                    for match in use.finditer(text, clause.start, clause.end):
                        written = name.search(match.group(0))
                        found.append(("外加剂", (canonical,), match, written.group(0) if written else canonical))
                for category, keys, match, written in found:
                    usage = _bar_use(text[clause.start:match.start()]) if category == "钢筋" else ""
                    uses.append(_MaterialUse(category, keys, written, usage, paragraph, match.start(), match.end()))
    return uses


def _bar_use(before: str) -> str:
    """The bar use a grade is given for (箍筋采用 | HPB300), when the clause names one right before a use verb."""

    hits = [match for _canonical, pattern in _BAR_KIND_RES for match in pattern.finditer(before)]
    if not hits:
        return ""
    last = max(hits, key=lambda match: (match.end(), match.end() - match.start()))
    if not _USE_VERB.fullmatch(before, last.end()):
        return ""
    return next(canonical for canonical, pattern in _BAR_KIND_RES if pattern.fullmatch(last.group(0)))


# ---------------------------------------------------------------- grades in two systems


def _grade_candidates(plan: ParsedPlan, labels: dict[str, str]) -> list[dict[str, Any]]:
    """One object graded in a current standard's system and in the one it replaced (Ⅰ级 and
    A级 joints, HRB400 and Ⅲ级钢筋, 强度等级 and 标号). Writings side by side explain each
    other and are left out of the comparison."""

    uses = _grade_uses(plan)
    candidates: list[dict[str, Any]] = []
    for index, (family, _kinds, _systems) in enumerate(_GRADE_FAMILIES):
        mine = [use for use in uses if use.family == index]
        paired = _paired(mine)
        sides: dict[str, tuple[list[_GradeUse], list[_GradeUse]]] = {}
        for number, use in enumerate(mine):
            if number not in paired:
                sides.setdefault(use.grade_class, ([], []))[use.system].append(use)
        mixed = [(grade_class, current, old) for grade_class, (current, old) in sides.items() if current and old]
        if not mixed:
            continue
        classes = {grade_class for grade_class, _current, _old in mixed}
        side_by_side = [use for number, use in enumerate(mine) if number in paired and use.grade_class in classes]
        candidates.append(_grade_candidate(family, mixed, side_by_side, labels))
    return candidates


def _grade_uses(plan: ParsedPlan) -> list[_GradeUse]:
    """Grades the body and tables write, family by family. The 编制依据 chapter, book titles and
    sentences quoting a code are left alone, and so is an object of a kind not graded so (a
    welded joint)."""

    basis = _basis_paths(plan)
    trails = section_trails(plan)
    uses: list[_GradeUse] = []
    for paragraph in plan.paragraphs:
        if paragraph.source not in {"body", "table"} or paragraph.section_path in basis:
            continue
        text = _mask_titles(paragraph.text)
        for sentence in _sentences(text):
            if _quotes_code(text[sentence.start:sentence.end]):
                continue
            for index, (_family, kinds, systems) in enumerate(_GRADE_FAMILIES):
                for system, patterns in enumerate(systems):
                    matches = sorted(
                        ((match, grade_class) for grade_class, pattern in patterns
                         for match in pattern.finditer(text, sentence.start, sentence.end)),
                        key=lambda found: (found[0].start(), found[0].start() - found[0].end()),
                    )
                    end = -1
                    for match, grade_class in matches:
                        if match.start() < end:
                            continue
                        end = match.end()
                        counted = _graded_kind(kinds, paragraph.text, text, sentence, match.start(),
                                               trails.get(paragraph.section_path, ""))
                        if counted is False:
                            continue
                        grade = "g" if "g" in match.re.groupindex else 0
                        written = paragraph.text[match.start(grade):match.end(grade)].strip()
                        uses.append(_GradeUse(index, system, grade_class, written, counted is True, paragraph,
                                              match.start(), match.end()))
    return uses


def _graded_kind(
    kinds: tuple[tuple[re.Pattern[str], bool], ...], raw: str, text: str, sentence: _Span, at: int, trail: str,
) -> bool | None:
    """Whether the object at ``at`` is of a kind graded so, read from the nearest of its clause,
    sentence, paragraph and headings that names a kind; None when none does or two do."""

    if not kinds:
        return True
    clause = next((span for span in _clauses(text, sentence) if span.start <= at < span.end), sentence)
    for piece in (raw[clause.start:clause.end], raw[sentence.start:sentence.end], raw, trail):
        named = {counted for words, counted in kinds if words.search(piece)}
        if named:
            return named.pop() if len(named) == 1 else None
    return None


def _paired(uses: list[_GradeUse]) -> set[int]:
    """Uses written right beside the other system's name of the same class (HRB400(Ⅲ级钢))."""

    paired: set[int] = set()
    for first_number, first in enumerate(uses):
        for number in range(first_number + 1, len(uses)):
            other = uses[number]
            if (
                other.paragraph.paragraph_id != first.paragraph.paragraph_id
                or other.system == first.system
                or other.grade_class != first.grade_class
            ):
                continue
            left, right = sorted((first, other), key=lambda use: use.start)
            gap = left.paragraph.text[left.end:right.start]
            if right.start < left.end or (len(gap) <= _GRADE_LINK_MAX and _GRADE_LINK.fullmatch(gap)):
                paired.update({first_number, number})
    return paired


def _grade_candidate(
    family: GradeSystems,
    mixed: list[tuple[str, list[_GradeUse], list[_GradeUse]]],
    side_by_side: list[_GradeUse],
    labels: dict[str, str],
) -> dict[str, Any]:
    names = (family.current, family.old)
    share = max(1, VALUES_PER_CANDIDATE // (2 * len(mixed)))
    values: list[dict[str, Any]] = []
    not_listed = 0
    parts: list[str] = []
    for grade_class, *by_system in mixed:
        said: list[str] = []
        for system, used in enumerate(by_system):
            forms: dict[str, list[_GradeUse]] = {}
            for use in used:
                forms.setdefault(use.written, []).append(use)
            shown = list(forms)[:share]
            not_listed += len(forms) - len(shown)
            for written in shown:
                places = _grade_places(forms[written], labels)
                value: dict[str, Any] = {
                    "value": _clip(written, LABEL_MAX), "system": names[system], "places": places[:PLACES_PER_VALUE],
                }
                if len(places) > PLACES_PER_VALUE:
                    value["more_places"] = f"另有 {len(places) - PLACES_PER_VALUE} 处未列出"
                values.append(value)
            places = _grade_places(used, labels)
            quoted = "".join(f"“{_clip(written, LABEL_MAX)}”" for written in shown) + ("等" if len(forms) > len(shown) else "")
            said.append(f"{names[system]}{quoted}（{_where(places)}，{len(places)} 处）")
        parts.append(f"{grade_class} 写作{'，'.join(said)}" if grade_class else "，".join(said))
    notes: list[str] = []
    unsure = list(dict.fromkeys(
        use.written for _grade_class, *by_system in mixed for used in by_system for use in used if not use.certain
    ))
    if unsure:
        kind = next(kind for kind, _words, counted in family.kinds if counted)
        forms_text = "".join(f"“{_clip(written, LABEL_MAX)}”" for written in unsure[:3]) + ("等" if len(unsure) > 3 else "")
        notes.append(f"{forms_text}所在处没写明是{kind}，是否同一对象要读原文")
    paired_places = _grade_places(side_by_side, labels)
    if side_by_side:
        first = side_by_side[0]
        beside = [use for use in side_by_side if use.paragraph.paragraph_id == first.paragraph.paragraph_id]
        start, end = min(use.start for use in beside), max(use.end for use in beside)
        if "(" in first.paragraph.text[start:end] and first.paragraph.text[end:end + 1] == ")":
            end += 1
        pair = first.paragraph.text[start:end]
        notes.append(
            f"方案在{_where(paired_places)}把两种写法并列写过（“{_clip(pair, LABEL_MAX)}”），是否有意沿用旧称要读原文"
        )
    statement = (
        f"{family.object}的{family.attribute}用了新旧两套写法：{'；'.join(parts)}。"
        f"{family.why}，可能是新旧标准混用；候选不判断哪种对。"
        + "".join(f"{note}。" for note in notes)
        + ("需复核。" if notes else "")
    )
    candidate: dict[str, Any] = {
        "kind": KIND_GRADES,
        "statement": statement,
        "object": family.object,
        "word": family.word,
        "values": values,
    }
    if not_listed:
        candidate["values_not_listed"] = not_listed
    if paired_places:
        candidate["places"] = paired_places[:PLACES_PER_CANDIDATE]
        if len(paired_places) > PLACES_PER_CANDIDATE:
            candidate["more_places"] = f"另有 {len(paired_places) - PLACES_PER_CANDIDATE} 处未列出"
    if notes:
        candidate["needs_review"] = True
    return candidate


def _grade_places(uses: list[_GradeUse], labels: dict[str, str]) -> list[dict[str, Any]]:
    """One place per paragraph; a merged table cell repeated on every row it spans is one place too."""

    places: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for use in uses:
        place = _place(use.paragraph, labels, _window(use.paragraph.text, use.start, use.end - use.start))
        key = (str(place["section_path"]), str(place["quote"]))
        if key in seen or any(item["paragraph_id"] == place["paragraph_id"] for item in places):
            continue
        seen.add(key)
        places.append(place)
    return places


# ---------------------------------------------------------------- places


def _section_labels(plan: ParsedPlan) -> dict[str, str]:
    labels: dict[str, str] = {"": "正文开头"}
    for section in plan.sections:
        labels.setdefault(section.path, _clip(section.label or section.title or section.path, LABEL_MAX))
    return labels


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _place(paragraph: PlanParagraph, labels: dict[str, str], quote: str) -> dict[str, Any]:
    return {
        "section_path": paragraph.section_path,
        "section": labels.get(paragraph.section_path, paragraph.section_path),
        "paragraph_id": paragraph.paragraph_id,
        "quote": quote,
    }


def _places(hits: list[tuple[PlanParagraph, int, int]], labels: dict[str, str]) -> list[dict[str, Any]]:
    places: list[dict[str, Any]] = []
    seen: set[str] = set()
    for paragraph, start, end in hits:
        if paragraph.paragraph_id in seen:
            continue
        seen.add(paragraph.paragraph_id)
        places.append(_place(paragraph, labels, _window(paragraph.text, start, end - start)))
    return places


def _with_places(
    candidate: dict[str, Any], hits: list[tuple[PlanParagraph, int, int]], labels: dict[str, str],
) -> dict[str, Any]:
    places = _places(hits, labels)
    candidate["places"] = places[:PLACES_PER_CANDIDATE]
    if len(places) > PLACES_PER_CANDIDATE:
        candidate["more_places"] = f"另有 {len(places) - PLACES_PER_CANDIDATE} 处未列出"
    return candidate


def abridged(candidate: dict[str, Any]) -> bool:
    """Whether the candidate lists only part of its values, places or table rows."""

    return bool(
        candidate.get("values_not_listed")
        or candidate.get("rows_not_listed")
        or candidate.get("more_places")
        or any(value.get("more_places") for value in candidate.get("values") or ())
    )


def _window(text: str, start: int, length: int) -> str:
    """The sentence around a hit, verbatim and at most QUOTE_LIMIT characters."""

    sentence = next(
        (span for span in _sentences(text) if span.start <= start < span.end),
        _Span(0, len(text)),
    )
    return _quote(text, sentence.start, sentence.end, start, start + length)


def _where(places: list[dict[str, Any]]) -> str:
    sections = list(dict.fromkeys(str(item["section"]) for item in places))
    text = "、".join(sections[:2])
    return f"{text}等" if len(sections) > 2 else text


def _touches(candidate: dict[str, Any], scope: frozenset[str]) -> bool:
    return any(str(place.get("section_path")) in scope for place in _all_places(candidate))


def _all_places(candidate: dict[str, Any]) -> list[dict[str, Any]]:
    places = list(candidate.get("places") or ())
    for value in candidate.get("values") or ():
        places.extend(value.get("places") or ())
    return places


def _first_order(candidate: dict[str, Any], order: dict[str, int]) -> int:
    return min(
        (order.get(str(place.get("paragraph_id")), len(order)) for place in _all_places(candidate)),
        default=len(order),
    )


__all__ = [
    "KINDS",
    "KIND_GRADES",
    "KIND_MAGNITUDE",
    "KIND_MATERIAL",
    "KIND_OVERVIEW",
    "KIND_PLACEHOLDER",
    "KIND_TOTAL",
    "KIND_VALUES",
    "PLACES_PER_VALUE",
    "QUOTE_LIMIT",
    "ROWS_PER_CANDIDATE",
    "VALUES_PER_CANDIDATE",
    "ConsistencyScan",
    "abridged",
    "scan_plan_consistency",
]
