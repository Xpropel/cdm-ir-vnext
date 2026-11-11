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
    CODE_COMPLIANCE_PATTERN,
    CODE_QUOTE_PATTERN,
    COMPANY_TAIL,
    CONDITIONS,
    GENERAL_REMARK_PATTERN,
    GRADE_OBJECT_PATTERN,
    HIGH_RISE_HEIGHT_M,
    HIGH_RISE_PATTERN,
    HIGH_RISE_STOREYS,
    MATERIAL_ORIGIN,
    MATERIALS,
    MEMBER_FAMILIES,
    MEMBERS,
    PLACE_PROVINCE,
    QUALIFIER_PATTERN,
    QUALIFIERS,
    QUANTITIES,
    SPACING_PATTERN,
    SURROUNDINGS_PATTERN,
    UNIT_PATTERN,
    UNITS,
    USE_CATEGORIES,
    USE_WORDS,
    is_place_mention,
    place_pattern,
)
from .headings import chinese_number, compact_text, parse_heading_number


KIND_VALUES = "同一参数多个取值"
KIND_TOTAL = "表格合计与分项不符"
KIND_PLACEHOLDER = "占位名称"
KIND_OVERVIEW = "与工程概况不符的用语"
KIND_MAGNITUDE = "数值或单位存疑"
KINDS = (KIND_VALUES, KIND_TOTAL, KIND_PLACEHOLDER, KIND_OVERVIEW, KIND_MAGNITUDE)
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
    mentions = _parameter_mentions(plan)
    candidates = [
        *_value_candidates(mentions, labels),
        *_total_candidates(plan, labels),
        *_placeholder_candidates(plan, labels, overview),
        *_overview_candidates(plan, labels, overview),
        *_magnitude_candidates(plan, labels),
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
        "overview": _overview_card(overview),
    }
    return ConsistencyScan(candidates=candidates, coverage=coverage)


# ---------------------------------------------------------------- parameters


def _parameter_mentions(plan: ParsedPlan) -> list[_Mention]:
    contexts = _paragraph_contexts(plan)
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
    numbers = _numbers(value, quantity.dimension)
    if numbers is None:
        return None
    object_set = _specific(set(_objects_before(text, quantity_sentence, quantity_clause, quantity)) | context.members)
    if not object_set:
        return None
    conditions = set(_terms(text[quantity_sentence.start:reach], _CONDITION_RES)) | context.conditions
    setting = _setting(text, quantity_sentence, quantity_clause, quantity, reach)
    connector = text[label_start:value.start]
    groups = value.match.groupdict()
    bound = "range" if groups.get("b") else _bound(connector, (groups.get("post") or "").strip())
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


def _value_candidates(mentions: list[_Mention], labels: dict[str, str]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]], list[_Mention]] = {}
    for mention in mentions:
        if mention.quoted:
            continue
        key = (mention.parameter, mention.objects, mention.conditions, mention.cases, mention.qualifiers)
        groups.setdefault(key, []).append(mention)
    candidates: list[dict[str, Any]] = []
    for (parameter, objects, conditions, cases, qualifiers), rows in groups.items():
        for bound in ("lower", "upper", "exact", "range"):
            same = [item for item in rows if item.bound == bound]
            if not any(
                left.numbers != right.numbers
                and left.paragraph.paragraph_id != right.paragraph.paragraph_id
                for left in same for right in same
            ):
                continue
            values: dict[tuple[Any, ...], list[_Mention]] = {}
            for item in sorted(same, key=lambda row: row.order):
                values.setdefault(item.numbers, []).append(item)
            when = _clip("、".join(cases), LABEL_MAX)
            qualifier = _clip("、".join(qualifiers), LABEL_MAX)
            scope = f"对象：{'、'.join(objects)}"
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
            candidate: dict[str, Any] = {
                "kind": KIND_VALUES,
                "statement": f"“{parameter}”（{scope}）的{_BOUND_WORD[bound]}在不同段落写法不一：{listed}。",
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
            candidates.append(candidate)
    return candidates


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
    "KIND_MAGNITUDE",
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
