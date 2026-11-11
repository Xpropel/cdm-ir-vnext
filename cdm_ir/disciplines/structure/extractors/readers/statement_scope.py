"""What one statement says and where it applies, read by code (cross-sheet design 4.1).

Pure text functions over one statement: no sheets, no skeleton, no I/O. The evidence index
(:mod:`.evidence_index`) passes a statement's text with the handle spans it came from and the
context it sits in (table row and column headers, the view title); it checks what comes back
against the project skeleton (axis labels, levels, main building or annex).

Every function here that takes text folds it first as the reader folds entity text (:func:`fold`:
NFKC, ``−`` ``－`` ``–`` to ``-``), so ``标高−3.100以下`` reads as ``-3.100``; spans index the folded
text, which for reader text is the text itself.

Values (:class:`ParsedValue`), registered patterns only: concrete grade ``C15``–``C80``,
impermeability ``P4``–``P12`` (also ``C35P6``), concrete cover (``保护层…50mm``, ``保护层厚度自垫层
顶面算起,且不小于40mm``), thickness (``板厚…120``, ``板厚h=120mm``, ``100厚``, ``100mm混凝土垫层``),
elevations written with ``标高`` (``建筑找坡标高26.200``, ``卫生间:7.700``, ``22.500-23.000``),
absolute elevations (``85高程约1.600m``, ``绝对标高4.700``), and in a table the number of a cell
whose column header names the quantity (``保护层厚度c(mm)`` → 15 mm, ``锚固`` → ``34d``). A value
keeps its verbatim text, comparator (``qualifier``), range end and the member words it is said of.
A written cover or thickness range is never read as one of its ends: said of a member it is its two
ends (``板厚100-120mm``, ``100~120厚现浇板``), else it is not read (``保留300mm~400mm厚原状土层``).
Numbers that bound a level scope (``7.750以下``) are scope, not values; numbers of a condition
(``…不大于C25时``, ``当板厚≥120时``) and of a lookup key (``板厚h=90:φ6@200``) are not read.

Scope (:class:`StatementScope`), each item of 4.1 read on its own. An item the text does not state
stays empty and takes no part in a check; one the text states but the code cannot read is named
in ``undetermined``:

- ``members``: registered member words (``梁板柱`` → 梁、板、柱; ``构造柱`` is its own word, never 柱),
  from the member named right after a value (``C15级砼垫层``, ``100厚C15素混凝土垫层``), else the
  value's subject (after a ``label:`` only: ``电梯井:抗渗等级P6`` names none; ``基础中钢筋的混凝土保护层``
  names 基础), else the table row, else the clause subject; look-alikes are no members (``幕墙``,
  ``连墙件``, ``平板式``, ``基础设施``, ``基础顶``); a member word right before ``垫层`` names whose
  cushion it is (``基础垫层`` → 垫层);
- ``level``: ``X至Y``, ``X~Y``, ``X-Y`` after a number (``标高3.550—7.750之间``), ``X以下``,
  ``X以上``, an ``X以上`` and a ``Y以下`` next to each other (``标高-3.550以上,22.500以下``),
  ``(含X)``, a point in its plainest form only (``at``: ``标高8.350处的梁``: ``标高`` right before
  the number, opening its clause, no range, bound or place word after it, no drawing word in the
  rest of its clause); else the row header's; else
  the view title's (a range is a level range only when both ends read as levels: ``30m~40m`` is a
  spacing; ``标高见22.500-23.000`` is a value). A point naming a drawing is no level phrase: a
  statement that is a drawing's name (the title ``标高4.150m处现浇板配筋图``), a pointer's target
  that names a document (``详见标高8.350m处板配筋图中所示``). A level phrase
  that cannot be placed is ``level_phrase_unparsed``, and the statement takes no level from its row
  or view title: two level words joined by ``至`` / ``~`` that do not read as a range; a level name
  before ``-`` and a number (``基础顶面-3.550``, ``主屋面-22.500以上``: a minus sign or a dash); a
  level name with ``以上`` / ``以下`` (``室外地面以下``, ``嵌固端以上``); a floor (``四层及以上``,
  ``1~3层``, ``第三层``, ``二层楼面``, ``顶层``: the skeleton has no floor numbers); any other
  point (``伸至标高23.30m处``, ``按标高8.350m处板配筋图施工``, ``标高8.350处以外``,
  ``主屋面-22.500处``, ``楼面-0.050处``, ``8.350m标高处``, ``4.150处``: :func:`_level_points`); a
  second level phrase besides the one read
  (``标高-3.550以上,7.750以上``, ``标高4.150以上,四层以下``); in a table cell, also one in its row
  header;
- ``axes``: ``1-2轴``, ``C、E轴``, ``D轴`` (the index checks the labels against the skeleton);
- ``parts`` / ``rooms``: registered nouns, longest first (``电梯基坑`` is one part, not 电梯 + 基坑),
  from the text, the table row and the view title; ``marks`` (``BPB01``); ``detail`` (the detail
  view the statement sits in);
- ``exclusions``: the object of ``除电梯基坑外`` / ``(电梯基坑除外)``, registered words or not
  (``除顶层外``, ``除1~3轴外``, ``除标高7.750以上外``): it is blanked before levels, axes, marks
  and values are read, its words are not the statement's parts or members, and
  ``exclusion:<object>`` is in ``undetermined`` (the subject must be checked against it);
  ``除满足…外,尚应`` (besides), ``注明者除外`` and an object with a value of its own are none
  (``除电梯基坑处为P8外``; an elevation placing the object, ``除标高-0.050处外``, is no value of it);
- markers: default (``未注明``, ``未特殊注明``, ``除注明外``, ``注明者除外``, ``其余``), restriction
  (``仅用于``, ``只用于``, ``仅限`` and its object), universal (``本工程``, ``本项目``, ``所有``,
  ``全部``, ``一律``, ``均`` but not 均匀 / 均布 / 均衡 / 平均). A default or universal word governs the
  values of its own comma clause and the later ones, none before it (``本工程`` / ``本项目`` the
  whole statement); a statement without values takes the first one it has;
- ``tier`` and ``frame_id`` are set by the index.

A table cell with its own scope words (a level phrase, read or not, a restriction, a part noun) is
read by them alone, not by its row (01/33 ``9415B`` "±0.0以下P8仅用于电梯基坑处" sits in the 垫层 row):
``row_binding`` is ``overridden`` then, ``used`` when the row's words fill in.

Pointers (:class:`PointerMention`): ``详见``, ``参见``, ``另详``, ``详``, ``见``, ``参照``, ``以…为准``
(not ``以现场…为准``); ``按`` / ``按照`` / ``根据`` / ``配合`` count only when the target is on a list.
The target name is verbatim; :func:`classify_target` sorts it by the lists (drawing numbers, in-set
view types, other disciplines, atlases, standards, external documents) or as a document name
(说明/图/表) on no list; the index decides whether the set has it.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from types import MappingProxyType

from .levels import LevelRange, level_name_key, parse_level_range
from .marks import find_marks


SCOPE_VERSION = "statement-scope/8"
"""Version of everything this module reads; bump on any change to values, scope or pointers."""

# --------------------------------------------------------------------------- folding

_FOLD_TABLE = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"), "-")
_FOLD_TABLE.update(dict.fromkeys(map(ord, "\u301c\u223c\u02dc\uff5e"), "~"))


@lru_cache(maxsize=4096)
def _fold_char(char: str) -> str:
    folded = unicodedata.normalize("NFKC", char)
    return folded if len(folded) == 1 else char


def fold(text: str | None) -> str:
    """``text`` folded as ``entities.fold_text`` folds entity text (NFKC; dash and tilde variants to
    ``-`` and ``~``) one character for one character, so offsets stay put: a character whose NFKC
    form is longer (``㎜``) stays as written, and blanks are not collapsed. Reader text comes back
    unchanged."""

    value = text or ""
    if not unicodedata.is_normalized("NFKC", value):
        value = "".join(_fold_char(char) for char in value)
    return value.translate(_FOLD_TABLE)

# --------------------------------------------------------------------------- quantities and topics

QUANTITY_GRADE = "material.concrete.grade"
QUANTITY_IMPERMEABILITY = "durability.impermeability_grade"
QUANTITY_COVER = "durability.concrete_cover"
QUANTITY_THICKNESS = "thickness_mm"
QUANTITY_LEVEL = "level"
QUANTITY_ABSOLUTE = "absolute_elevation"
QUANTITY_ANCHORAGE = "reinforcement.anchorage"
QUANTITY_LAP = "reinforcement.lap"
QUANTITIES = (
    QUANTITY_GRADE, QUANTITY_IMPERMEABILITY, QUANTITY_COVER, QUANTITY_THICKNESS, QUANTITY_LEVEL,
    QUANTITY_ABSOLUTE, QUANTITY_ANCHORAGE, QUANTITY_LAP,
)

QUALIFIER_EQ = "eq"
QUALIFIER_GE = "ge"
QUALIFIER_LE = "le"
QUALIFIER_GT = "gt"
QUALIFIER_LT = "lt"
QUALIFIER_APPROX = "approx"
QUALIFIERS = (QUALIFIER_EQ, QUALIFIER_GE, QUALIFIER_LE, QUALIFIER_GT, QUALIFIER_LT, QUALIFIER_APPROX)

NATURE_STRUCTURAL = "structural"
NATURE_ARCHITECTURAL = "architectural"
NATURE_SLOPE = "architectural_slope"
NATURE_BOTTOM = "bottom"
NATURE_ABSOLUTE = "absolute"

TOPIC_LEVEL = "level"
TOPIC_TOP_ELEVATION = "top_elevation_m"
TOPIC_REFERENCE = "reference"
TOPIC_DEFAULT = "default_rule"
TOPIC_RESTRICTION = "restriction"
TOPIC_WORDS: tuple[tuple[str, str], ...] = (
    (QUANTITY_GRADE, r"强度等级|混凝土等级|砼等级"),
    (QUANTITY_IMPERMEABILITY, r"抗渗"),
    (QUANTITY_COVER, r"保护层"),
    (QUANTITY_THICKNESS, r"板厚|(?<!保护层)厚度|\d\s*厚(?!度)"),
    (TOPIC_TOP_ELEVATION, r"(?:板面|板顶|楼面|屋面)(?:结构)?标高"),
    (TOPIC_LEVEL, r"标高"),
    (QUANTITY_ANCHORAGE, r"锚固"),
    (QUANTITY_LAP, r"搭接"),
    ("reinforcement.connection.method", r"机械连接|焊接|绑扎|接头"),
    ("construction_joint", r"施工缝"),
    ("post_pour_strip", r"后浇带|后浇缝"),
    ("cushion", r"垫层"),
    ("waterproofing", r"防水"),
    ("load", r"荷载"),
    ("constructional_column", r"构造柱"),
)
"""Topic keywords (closed list). A statement's topics are these plus its values' quantities,
``reference`` (a pointer), ``default_rule`` and ``restriction`` (the markers)."""

_TOPIC_RES = tuple((topic, re.compile(pattern)) for topic, pattern in TOPIC_WORDS)

# --------------------------------------------------------------------------- registered words

MEMBER_TYPES: Mapping[str, str] = MappingProxyType({
    "柱": "column", "框架柱": "column", "梁上柱": "column", "平台柱": "column", "小柱": "column",
    "构造柱": "constructional_column",
    "墙": "wall", "墙体": "wall", "外墙": "wall", "内墙": "wall", "混凝土墙": "wall", "池壁": "wall", "水池壁": "wall",
    "剪力墙": "shear_wall",
    "填充墙": "infill_wall", "砌体填充墙": "infill_wall", "隔墙": "infill_wall", "内隔墙": "infill_wall",
    "女儿墙": "parapet",
    "梁": "beam", "框架梁": "beam", "次梁": "beam", "主梁": "beam", "非框架梁": "beam", "悬挑梁": "beam", "平台梁": "beam",
    "连梁": "coupling_beam", "暗梁": "concealed_beam", "基础梁": "foundation_beam", "圈梁": "ring_beam",
    "过梁": "lintel", "窗台梁": "sill_beam", "系梁": "tie_beam", "水平系梁": "tie_beam", "梯梁": "stair_beam",
    "吊车梁": "crane_beam",
    "板": "slab", "楼板": "slab", "现浇板": "slab", "屋面板": "slab", "顶板": "slab", "挑板": "slab",
    "斜板": "stair_slab", "梯板": "stair_slab",
    "底板": "base_slab", "筏板": "raft_slab", "窗台板带": "sill_band",
    "基础": "foundation", "独立基础": "foundation", "独基": "foundation", "柱基": "foundation",
    "承台": "pile_cap", "桩": "pile",
    "垫层": "cushion",
    "梯段": "stair",
    "牛腿": "corbel",
})
"""Member words → member type. Compounds are their own words: 构造柱 is not 柱, 圈梁 is not 梁.
楼梯 is a part, not a member word (``楼梯电梯屋面`` names a roof)."""

NOT_MEMBER_WORDS = (
    "模板", "钢板", "盖板", "面板", "垫板", "埋板", "石膏板", "木板", "钢筋网", "柱下", "楼梯间", "梯间", "桩基工程",
    "基础顶面", "基础顶", "基础底面", "平板式", "幕墙", "连墙件", "附墙", "无梁", "基础设施", "水泥土墙",
)
"""Words that contain a member character but name no member (level names among them); matched
first and skipped."""

NOT_PART_WORDS = ("基础顶面", "基础顶", "基础底面", "基础设施")
"""Level names that contain a part noun; matched first and skipped."""

CARRIER_WORDS = frozenset({"垫层"})
"""Members that belong to another: a member word right before one names whose it is (``基础垫层``,
``承台垫层`` → 垫层 only)."""

PART_WORDS = (
    "电梯基坑", "电梯井", "电梯机房", "排烟机房", "电梯间", "楼梯间", "集水坑", "排水沟", "基坑",
    "地下水池", "水池", "池壁", "池底", "地下室", "外墙", "内墙", "底板", "顶板", "筏板", "基础",
    "屋面", "楼面", "女儿墙", "雨蓬", "雨篷", "后浇带", "卫生间", "走道", "风井", "楼梯", "电梯", "吊车", "牛腿",
)
"""Registered part nouns (design 4.3 "登记名词"), compared verbatim; no synonyms."""

ROOM_WORDS = ("卫生间", "电梯机房", "排烟机房", "机房", "楼梯间", "电梯间", "厨房", "设备间", "配电间", "淋浴间", "风井")
"""Room nouns: a statement scoped to a room needs the architectural plan to place it."""

LEVEL_NAME_WORDS = ("基础顶面", "基础底面", "室外地面", "室内地面", "主屋面", "楼电梯屋面", "楼梯屋面", "屋面", "地面")


def _alternation(words: Iterable[str]) -> str:
    return "|".join(re.escape(word) for word in sorted(set(words), key=lambda item: (-len(item), item)))


_MEMBER_SCAN_RE = re.compile(f"(?P<skip>{_alternation(NOT_MEMBER_WORDS)})|(?P<word>{_alternation(MEMBER_TYPES)})")
_PART_SCAN_RE = re.compile(f"(?P<skip>{_alternation(NOT_PART_WORDS)})|(?P<word>{_alternation(PART_WORDS)})")
_ROOM_SCAN_RE = re.compile(_alternation(ROOM_WORDS))
_VALUE_OBJECT_RE = re.compile(
    r"\s*级?\s*(?:C\d{2}\s*)?(?:素|细石)?\s*(?:砼|混凝土)?\s*(?P<word>" + _alternation(MEMBER_TYPES) + r")"
)

# --------------------------------------------------------------------------- markers

DEFAULT_RE = re.compile(
    r"未(?:特殊|特别|另行)?(?:注明|标注|说明|标明|编号|标定)"
    r"|除(?:图中|特殊|另行|特别)?(?:注明|标注|说明|标明)(?:者|处)?外"
    r"|(?:注明|标注|标明)(?:者|处)除外"
    r"|其余"
)
RESTRICT_RE = re.compile(r"(?P<marker>仅适用于|只适用于|仅用于|只用于|仅限于|只限于|仅限|只限)(?P<object>[^,，;；。:：]{1,24})")
UNIVERSAL_RE = re.compile(r"本工程|本项目|所有|全部|一律|(?<!平)均(?![匀布衡质值分])")
STATEMENT_WIDE_WORDS = frozenset({"本工程", "本项目"})
"""Universal words that govern the whole statement; the others their own comma clause and later ones."""
_RESTRICT_TAIL_RE = re.compile(r"(?:处|时|部位|位置|范围内?)$")
_EXCLUSION_RE = re.compile(
    r"除(?P<a>[^,，;；。:：除]{1,16}?)(?:以)?外"
    r"(?=[,，;；。:：\s]|其余|其他|其它|均|都|一律|所有|全部|的|$)(?![,，]?\s*(?:尚|还|也|亦|并|另|同时))"
    r"|(?P<b>[^,，;；。:：(（)）除]{1,16})除外"
)
_NOTED_OBJECT_RE = re.compile(r"注明|标注|标明|说明|另有规定")
_CLAUSE_MARKS = ",，;；。:："

# --------------------------------------------------------------------------- value patterns

_ELEV = r"(?:±\s*0(?:\.0+)?|[-+]?\d+\.\d{2,3})"
_ELEV_RE = re.compile(_ELEV)
GRADE_RE = re.compile(r"(?<![A-Za-z0-9])C(?P<n>\d{2})(?![0-9])")
VALID_GRADES = frozenset(range(15, 85, 5))
IMPERMEABILITY_RE = re.compile(r"(?:(?<![A-Za-z0-9])|(?<=C\d\d))P(?P<n>\d{1,2})(?![0-9])")
VALID_IMPERMEABILITY = frozenset({4, 6, 8, 10, 12})
_GE_PHRASE = r"不应小于|不宜小于|不得小于|不小于|≥"
_RANGE_TO = r"\s*(?:mm|毫米)?\s*[-~～至到]\s*"
_RANGE_ON = r"(?!\s*(?:mm|毫米)?\s*[-~～至到]\s*\d)"
COVER_RE = re.compile(
    r"保护层(?:最小)?(?:厚度)?\s*c?\s*(?:均为|均|为|:|：|取)?\s*"
    r"(?:[^\d;；。:：]{1,16}?(?=" + _GE_PHRASE + r"))?"
    r"(?P<q>" + _GE_PHRASE + r")?\s*(?P<n>\d+(?:\.\d+)?)(?:" + _RANGE_TO + r"(?P<m>\d+(?:\.\d+)?))?\s*(?P<u>mm|毫米)"
    + _RANGE_ON
)
"""``保护层…50mm``, ``保护层厚度自垫层顶面算起,且不小于40mm``, the range ``保护层20mm~25mm``
(``n`` … ``m``); a number with a range going on (``20mm-25``) is not read."""
THICKNESS_RE = re.compile(
    r"(?:板厚|(?<!保护层)厚度)\s*(?:均为|均|为|:|：)?\s*(?:[hH]\s*=\s*)?(?P<q>不应小于|不小于|≥)?\s*"
    r"(?P<n>\d+(?:\.\d+)?)(?![\d.])(?:" + _RANGE_TO + r"(?P<m>\d+(?:\.\d+)?)(?![\d.]))?\s*(?P<u>mm|毫米)?"
    r"(?!\s*(?:mm|毫米)?\s*(?:[:：~～]|[-至到]\s*\d))"
    r"|(?<![\d.A-Za-z~～])(?P<n2>\d+(?:\.\d+)?)(?:" + _RANGE_TO + r"(?P<m2>\d+(?:\.\d+)?))?\s*(?P<u2>mm)?\s*厚(?!度)"
    r"|(?<![\d.A-Za-z~～\-])(?P<n3>\d+(?:\.\d+)?)(?:" + _RANGE_TO + r"(?P<m3>\d+(?:\.\d+)?))?\s*(?P<u3>mm|毫米)"
    r"(?=\s*(?:C\d{2}\s*)?(?:素|细石)?\s*(?:砼|混凝土)?\s*垫层)"
)
"""``板厚120``, ``板厚h=120mm`` (not the key of ``板厚h=90:φ6@200``), ``100厚``, ``100mm混凝土垫层``;
ranges ``板厚100-120mm``, ``100至120厚`` (``n`` … ``m``)."""
_THICKNESS_GROUPS = {"n": ("m", "u"), "n2": ("m2", "u2"), "n3": ("m3", "u3")}
"""Thickness number group → (its range's high end group, its unit group)."""
LEVEL_VALUE_RE = re.compile(
    r"(?P<kind>建筑找坡|建筑|结构|基础底|基底|底板底|承台底|板底|梁顶)?标高\s*(?:均为|均|为|见|:|：)?\s*"
    r"(?:(?P<room>[\u4e00-\u9fff][\u4e00-\u9fff、,，]{0,11})\s*[:：]\s*)?"
    r"(?P<a>" + _ELEV + r")\s*(?:m(?![A-Za-z])|M(?![A-Za-z])|米)?"
    r"(?:\s*[-~～]\s*(?P<b>" + _ELEV + r")\s*(?:m(?![A-Za-z])|M(?![A-Za-z])|米)?)?"
)
ABSOLUTE_RE = re.compile(
    r"(?P<system>(?:\d{2,4})?[\u4e00-\u9fff]{0,6}?高程)\s*(?P<approx>约)?\s*(?P<n>\d+(?:\.\d+)?)\s*(?:m|M|米)(?![mM])"
    r"|(?P<system2>绝对标高)\s*(?:为|:|：)?\s*(?P<approx2>约)?\s*(?P<n2>[-+]?\d+(?:\.\d+)?)"
)
_CONDITION_RE = re.compile(
    r"当[^,，;；。]{1,40}?时"
    r"|(?<![^,，;；。:：])[^,，;；。:：]{1,40}?时(?=\s*[,，;；。]|\s*$)"
)
"""A condition (``当…时``, a comma clause ending in ``时``): its numbers are no values."""
_VALUE_PATTERNS = (GRADE_RE, IMPERMEABILITY_RE, COVER_RE, THICKNESS_RE, LEVEL_VALUE_RE, ABSOLUTE_RE)
_CELL_NUMBER_RE = re.compile(r"^\s*(?P<n>\d+(?:\.\d+)?)\s*(?P<u>mm|d)?\s*$")
_NATURE_OF_KIND = {
    "建筑找坡": NATURE_SLOPE, "建筑": NATURE_ARCHITECTURAL, "结构": NATURE_STRUCTURAL, "梁顶": NATURE_STRUCTURAL,
    "基础底": NATURE_BOTTOM, "基底": NATURE_BOTTOM, "底板底": NATURE_BOTTOM, "承台底": NATURE_BOTTOM, "板底": NATURE_BOTTOM,
}
_HEADER_QUANTITIES = (
    (QUANTITY_COVER, re.compile(r"保护层"), "mm"),
    (QUANTITY_ANCHORAGE, re.compile(r"锚固"), "d"),
    (QUANTITY_LAP, re.compile(r"搭接"), "d"),
    (QUANTITY_THICKNESS, re.compile(r"板厚|厚度"), "mm"),
)
_GE_WORDS = ("不应小于", "不宜小于", "不得小于", "不小于", "不应低于", "不低于", "大于等于", "大于或等于", "至少", "最小", "最低", "≥", ">=")
_LE_WORDS = ("不应大于", "不宜大于", "不得大于", "不大于", "不应超过", "不超过", "小于等于", "小于或等于", "最大", "最高", "≤", "<=")
_GT_WORDS = ("大于", "超过", "高于", ">")
_LT_WORDS = ("小于", "低于", "<")
_AFTER_GE_RE = re.compile(r"\s*(?:及以上|以上)")
_AFTER_LE_RE = re.compile(r"\s*(?:及以下|以下|以内)")
_DELIMITERS = ",，;；:：。、"

# --------------------------------------------------------------------------- level scope patterns

_BOUND_RE = re.compile(
    r"(?:标高\s*)?(?<![\d.\-+])(?P<x>" + _ELEV + r")\s*(?:m(?![A-Za-z])|米)?\s*(?P<dir>及以下|以下|及以上|以上)"
)
_INCLUDE_RE = re.compile(r"[(（]\s*(?P<neg>不)?含\s*(?:标高\s*)?(?P<x>" + _ELEV + r")\s*(?:m|米)?\s*[)）]")
_LEVEL_NAME = r"(?:基础顶面?|基础底面?|室外地面|室内地面|楼电梯屋面|主屋面|屋面|地面)"
_LEVEL_WORD = r"(?:" + _LEVEL_NAME + r"|标高\s*[-+]?\d+(?:\.\d+)?|±\s*0(?:\.0+)?|[-+]?\d+\.\d{3})"
_NAME_DASH_RE = re.compile(_LEVEL_NAME + r"\s*-\s*$")
"""A level name and ``-`` right before a number (``基础顶面-3.550``, ``主屋面-22.500``): the sign of
the number is not known, so no bound is read from it."""
_NAMED_LEVEL = r"(?:" + _LEVEL_NAME + r"|地坪|嵌固端|嵌固部位|地下室顶板)"
_FLOOR_NUMBER = r"(?:\d{1,3}|[一二三四五六七八九十]{1,3})"
_NOT_A_FLOOR_AFTER = r"(?!\s*(?:[土岩砂砾粉黏粘淤卵]|钢筋|筋|网))"
_FLOOR_SCOPE = (
    r"(?:地下|第)?\s*" + _FLOOR_NUMBER + r"\s*层\s*(?:及\s*)?(?:以上|以下)"
    r"|" + _FLOOR_NUMBER + r"\s*[~至-]\s*" + _FLOOR_NUMBER + r"\s*层" + _NOT_A_FLOOR_AFTER
    + r"|(?:地下|第)\s*" + _FLOOR_NUMBER + r"\s*层" + _NOT_A_FLOOR_AFTER
    + r"|" + _FLOOR_NUMBER + r"\s*层(?=\s*(?:柱|梁|板|墙|楼面|楼板|屋面|顶|底|框架|结构|构件|楼梯))"
    r"|(?:顶|首|底|标准|屋面|机房|夹|转换)层" + _NOT_A_FLOOR_AFTER
)
"""A floor as scope (``四层及以上``, ``1~3层``, ``第三层``, ``地下一层``, ``二层楼面``, ``顶层``): the
skeleton has no floor numbers, so no level is read from it. A count (``地上3层``, ``每浇筑二层``),
a soil or bar layer (``2-1层土``, ``底层钢筋``) and 本层 / 各层 / 上层 / 下层 are no floor scope."""
_LEVEL_HINT_RE = re.compile(
    r"标高[^,，;；。]{0,12}(?:以下|以上|至)|(?:以下|以上)[^,，;；。]{0,4}标高"
    r"|" + _LEVEL_WORD + r"\s*(?:m|米)?\s*[至~～]\s*" + _LEVEL_WORD
    + r"|" + _LEVEL_NAME + r"\s*-\s*[-+]?\d+\.\d{2,3}"
    + r"|" + _NAMED_LEVEL + r"\s*(?:及\s*)?(?:以上|以下)"
    + r"|" + _FLOOR_SCOPE
)
_VALUE_RANGE_RE = re.compile(r"标高\s*(?:均为|均|为|见|:|：)\s*" + _ELEV + r"\s*(?:m|米)?\s*[-~～]\s*" + _ELEV)
"""A pair of level values (``屋面标高见22.500-23.000``), read by ``LEVEL_VALUE_RE``: no level scope."""
_POINT_RE = re.compile(
    r"(?P<lead>标高\s*)?(?<![A-Za-z\d.\-+±~])(?P<x>" + _ELEV + r")"
    r"(?P<more>(?:\s*(?:m|米)?\s*[、和及]\s*(?:标高\s*)?" + _ELEV + r")*)"
    r"\s*(?:m|米)?\s*(?P<word>标高\s*)?处"
)
"""A level written as a place: ``标高8.350处``, ``8.350m标高处``, ``-0.050处``, ``4.150处``; ``lead``
is ``标高`` right before the number; ``more`` holds the others of a list (``标高4.150、8.350处``)."""
_POINT_NAME_RE = re.compile(r"[^\d,，;；。:：见]*图\s*$")
"""The words after a point when they are a drawing's name to the end (``标高4.150m处现浇板配筋图``):
no number (a value), no clause mark, no 见 (``标高8.350处的梁见图``)."""
_POINT_AFTER_RE = re.compile(r"\s*(?:的\s*)?[至到~\-起向往上下以之外附左周及与和或、]")
"""Right after a point that is no place of its own: a range or a bound (``标高4.150处起``,
``标高8.350处及以上``, ``处向上``, ``处的上方``), outside it (``标高8.350处以外的梁``, ``处之外``),
about it (``处附近``, ``处左右``, ``处周边``), one of a list or compared (``标高4.150处、屋面``,
``处与``); ``标高8.350处除外`` is an exclusion."""
_POINT_DRAWING_RE = re.compile(r"[^,，;；。:：]*图")
"""A drawing word after a point in its clause (``标高8.350m处板配筋图中``, ``标高8.350处的梁见图``):
the point may be the name of a drawing the statement cites."""

# --------------------------------------------------------------------------- axes

_AXIS_LABEL = r"(?:[0-9]{1,2}|[A-Za-z]{1,2})(?:'|′)?"
AXIS_RANGE_RE = re.compile(r"(?P<a>" + _AXIS_LABEL + r")\s*[-~～—至]\s*(?P<b>" + _AXIS_LABEL + r")\s*轴")
AXIS_LIST_RE = re.compile(r"(?P<list>" + _AXIS_LABEL + r"(?:\s*[、,，]\s*" + _AXIS_LABEL + r")+)\s*(?:轴|交)")
AXIS_SINGLE_RE = re.compile(r"(?<![0-9A-Za-z'′\-~～—、,，])(?P<a>" + _AXIS_LABEL + r")\s*(?:轴|交)")

# --------------------------------------------------------------------------- pointers

ATLAS_PATTERN = r"\d{2}[GJ]\d{3}(?:-\d+)*|[苏浙沪京鲁皖]?[GJ]\d{2}-\d{4}|[苏浙沪京鲁皖]\d{2}-\d{4}"
DRAWING_NUMBER_RE = re.compile(r"^(?:结施|结构施工图|结构图)\s*-?\s*(?P<n>\d{1,3})(?!\d)|^(?P<a>\d{1,3})\s*/\s*(?P<b>\d{1,3})$")
"""A drawing of this set by number: ``结施-06`` (the 6th sheet), ``06/33``."""
TARGET_LISTS: tuple[tuple[str, str, str], ...] = (
    ("drawing_number", "图号", DRAWING_NUMBER_RE.pattern),
    ("same_sheet", "本图", r"^(?:本图|本页|本模板图|本大样|本详图|图中|图示|图[一二三四五六七八九十\d]+|[上下附本左右]表|表中|[上下左右]图|如下"
                           r"|(?:大样|详图)[一二三四五六七八九十\d]*$)"),
    ("same_level_slab_plan", "本层现浇板配筋图", r"^本层.*板.*图"),
    ("general_notes", "总说明", r"总说明"),
    ("column_schedule", "柱配筋表", r"柱配筋表|柱表|柱配筋图"),
    ("column_plan", "柱平面图", r"^(?:柱平面(?:定位)?图|柱定位图)"),
    ("plan_view", "平面图", r"^平面(?:布置)?图"),
    ("atlas", "图集", ATLAS_PATTERN + r"|图集"),
    ("standard", "规范", r"GB/?T?\s*\d{4,5}|JGJ/?T?\s*\d+|CECS|规范|规程|标准(?!楼?层)"),
    ("other_discipline", "其他专业", r"建筑图|建筑施工图|建施|建筑做法|建筑专业|电气|设备图|设备专业|给排水|暖通|幕墙|电梯资料|电梯厂家|电梯井土建图|工艺"),
    ("external_document", "套外文件", r"报告|勘察|论证|施工方案|专项方案|合同|厂家|单体设计|产品说明"),
)
"""Pointer target lists, first match wins: (kind, list entry, pattern)."""

IN_SET_KINDS = frozenset({"drawing_number", "general_notes", "column_schedule", "column_plan", "same_level_slab_plan"})
CONTEXT_KINDS = frozenset({"same_sheet", "plan_view"})
NOT_IN_SET_KINDS = frozenset({"atlas", "standard", "other_discipline", "external_document", "missing_document"})
KIND_DRAWING_NUMBER = "drawing_number"
KIND_MISSING = "missing_document"
KIND_UNKNOWN = "unknown"

_TARGET_RES = tuple((kind, rule, re.compile(pattern)) for kind, rule, pattern in TARGET_LISTS)
_MISSING_RE = re.compile(r"(?:说明|图|表|详图)$")
_STRONG_POINTER_RE = re.compile(
    r"(?P<word>详见|参见|另详|参照|(?<![未可])详(?!细|图(?!集))|(?<![可常意预罕显])见(?!证))"
    r"\s*[,，]?\s*(?P<target>[^,，;；。:：]{1,40})"
)
_DEFER_RE = re.compile(r"以(?P<target>[^,，;；。:：以]{1,20}?)为准")
_WEAK_POINTER_RE = re.compile(r"(?P<word>按照|按|根据|配合)(?P<target>[^,，;；。:：]{1,30})")
_WEAK_KINDS = frozenset({"general_notes", "other_discipline", "atlas", "column_schedule", "column_plan"})
_TARGET_HEAD_RE = re.compile(r"^(?:相应(?!的?楼?层)的?|有关的?|下列|各(?!楼?层)|该(?!图集|楼?层))")
"""Leading words dropped from a target name; one before 层 / 楼层 stays (``各层梁配筋图`` names floors)."""
_TARGET_WORD_RE = re.compile(r"^(?:详见|参见|另详|参照|按照|根据|见)\s*[,，]?\s*")
_NUMERIC_TARGET_RE = re.compile(r"^[-+±(（]?\s*\d")
_NOT_TARGET_RE = re.compile(r"^(?:现场|实际|实物|计算)")
_TARGET_TAIL_RE = re.compile(
    r"(?:所示|中所示|中|的规定|规定|有关内容进行|有关内容|有关要求|要求施工|要求|施工|执行|进行|处理|采用|配合"
    r"|设置|布设|预留|预埋|留设|埋设|安装|实施)+$"
)
_QUOTES = "“”\"'‘’「」『』"


# =========================================================================== records


@dataclass(frozen=True)
class ParsedValue:
    """One value as written. ``text`` is verbatim (``C35``, ``P8``, ``-3.100``, ``120``); ``handle``
    the entity holding its first character; ``span`` its characters in the statement text.
    ``range_role``: ``low`` | ``high`` for the ends of a written range, else None. ``qualifier``:
    ``eq`` | ``ge`` | ``le`` | ``gt`` | ``lt`` | ``approx`` (a comparator in the text or in the
    table column header: 不小于, ≥, 最低…). ``members``: the member words it is said of.
    ``nature`` (levels): ``structural`` | ``architectural`` | ``architectural_slope`` | ``bottom``
    | ``absolute`` | None (not written). ``basis``: ``text`` (a registered pattern in the text) or
    ``column_header`` (a bare number whose column header names the quantity). ``level_ids``: the
    skeleton levels with this elevation (filled by the index)."""

    quantity: str
    text: str
    number: float | None
    unit: str | None
    handle: str
    range_role: str | None = None
    qualifier: str = QUALIFIER_EQ
    members: tuple[str, ...] = ()
    nature: str | None = None
    span: tuple[int, int] = (0, 0)
    basis: str = "text"
    room: str | None = None
    level_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class LevelBound:
    """One end of a level scope. ``inclusive`` True only where ``含…`` is written, False for ``不含…``,
    None when the text does not say. ``level_ids`` / ``status`` are the index's check against the
    skeleton: ``stated`` (a level with this number), ``borrowed_exact_name``, ``unresolved`` (a name
    without a number), ``not_in_skeleton``; None before the check."""

    written: str
    value_m: float | None
    name: str | None
    inclusive: bool | None = None
    level_ids: tuple[str, ...] = ()
    status: str | None = None


@dataclass(frozen=True)
class LevelScope:
    """``kind``: ``range`` (both ends), ``below`` (upper only), ``above`` (lower only), ``at`` (a single
    level, view titles). ``source``: ``text`` | ``row_header`` | ``view_title``."""

    kind: str
    lower: LevelBound | None
    upper: LevelBound | None
    text: str
    source: str = "text"


@dataclass(frozen=True)
class AxisScope:
    """``kind``: ``range`` (``1-2轴``) | ``list`` (``C、E轴``) | ``single`` (``D轴``). ``status`` (the
    index's check): ``known`` (every label is an axis of one labelled frame), ``unknown_labels``,
    ``unchecked``. ``orientation``: ``x`` (labels of the frame's vertical axes) | ``y`` | ``mixed``."""

    kind: str
    labels: tuple[str, ...]
    text: str
    status: str = "unchecked"
    frame_ids: tuple[str, ...] = ()
    orientation: str | None = None
    zone_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Restriction:
    """``仅用于电梯基坑处``: ``marker`` 仅用于, ``target`` 电梯基坑处 (verbatim), ``parts`` 电梯基坑."""

    marker: str
    target: str
    parts: tuple[str, ...]


@dataclass(frozen=True)
class Exclusion:
    """``除电梯基坑外`` / ``(电梯基坑除外)``: ``text`` the excluded object as written (电梯基坑), the
    registered words in it (none for ``顶层`` or ``1~3轴``), and its characters in the statement text."""

    text: str
    parts: tuple[str, ...]
    members: tuple[str, ...]
    rooms: tuple[str, ...]
    span: tuple[int, int]


@dataclass(frozen=True)
class StatementScope:
    """Where a statement applies (design 4.1). Empty items are not stated. ``member_source``:
    ``value`` | ``row_header`` | ``subject`` | None. ``part_sources``: (part, ``text`` |
    ``row_header`` | ``view_title`` | ``restriction``). ``frame_basis`` (set by the index): ``view``
    (the statement's view is registered in that frame), ``sheet`` (the sheet's registered views share
    one frame), ``project`` (a general-notes sheet: every frame), ``none``. ``row_binding``: ``used``
    | ``overridden`` | None (not a table cell). ``exclusions``: objects the text excepts; their words
    are in no other item. ``undetermined``: items stated but not readable or to be checked against
    the subject: ``level_phrase_unparsed``, ``level_name_unresolved:<name>`` (a level name in the
    text), ``title_level_unresolved:<name>`` (the view title's), ``axis_labels_unknown:<a-b>``,
    ``restriction_target_unregistered:<object>``, ``exclusion:<object>``."""

    members: tuple[str, ...] = ()
    member_types: tuple[str, ...] = ()
    member_source: str | None = None
    level: LevelScope | None = None
    axes: tuple[AxisScope, ...] = ()
    parts: tuple[str, ...] = ()
    part_sources: tuple[tuple[str, str], ...] = ()
    rooms: tuple[str, ...] = ()
    marks: tuple[str, ...] = ()
    detail: str | None = None
    tier: str | None = None
    default_marker: str | None = None
    restriction: Restriction | None = None
    universal: str | None = None
    frame_id: str | None = None
    frame_basis: str | None = None
    row_binding: str | None = None
    undetermined: tuple[str, ...] = ()
    exclusions: tuple[Exclusion, ...] = ()

    @property
    def stated_items(self) -> tuple[str, ...]:
        """The 4.1 items this statement states (each takes part in a check)."""

        items = []
        for name, present in (
            ("members", self.members), ("level", self.level), ("axes", self.axes), ("parts", self.parts),
            ("rooms", self.rooms), ("marks", self.marks), ("detail", self.detail),
            ("default", self.default_marker), ("restriction", self.restriction), ("exclusions", self.exclusions),
        ):
            if present:
                items.append(name)
        return tuple(items)


@dataclass(frozen=True)
class PointerMention:
    """A pointer in the text: ``word`` (详见, 以…为准 is ``为准``), ``target`` verbatim after trimming,
    ``kind`` by :func:`classify_target`, ``rule`` the list entry, ``span`` of the target."""

    word: str
    target: str
    kind: str
    rule: str | None
    span: tuple[int, int]


@dataclass(frozen=True)
class ScopeContext:
    """What surrounds a statement. ``row_headers`` / ``column_headers``: texts of a table cell's
    header cells; ``title_level``: the view title's level (from the skeleton)."""

    row_headers: tuple[str, ...] = ()
    column_headers: tuple[str, ...] = ()
    view_title: str | None = None
    view_kind: str | None = None
    title_level: LevelScope | None = None
    table_cell: bool = False


# =========================================================================== words


def find_members(text: str) -> tuple[tuple[str, int, int], ...]:
    """Member words in ``text`` (word, start, end), longest first at each place, skipping
    ``NOT_MEMBER_WORDS`` and a word right before a ``CARRIER_WORDS`` one (``基础垫层`` → 垫层)."""

    found = [
        (match.group("word"), match.start(), match.end())
        for match in _MEMBER_SCAN_RE.finditer(fold(text))
        if match.group("word")
    ]
    return tuple(
        item for position, item in enumerate(found)
        if not (position + 1 < len(found) and found[position + 1][1] == item[2] and found[position + 1][0] in CARRIER_WORDS)
    )


def member_types(words: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(MEMBER_TYPES[word] for word in words if word in MEMBER_TYPES))


def find_parts(text: str) -> tuple[str, ...]:
    """Registered part nouns in ``text``, in order, once each."""

    return tuple(dict.fromkeys(match.group("word") for match in _PART_SCAN_RE.finditer(fold(text)) if match.group("word")))


def find_rooms(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(match.group(0) for match in _ROOM_SCAN_RE.finditer(fold(text))))


def read_exclusions(text: str) -> tuple[Exclusion, ...]:
    """``除X外`` / ``X除外``, X with or without registered words (``除电梯基坑外``, ``除顶层外``,
    ``除1~3轴外``, ``除标高7.750以上外``). ``除满足…外,尚应…`` (besides), ``注明者除外`` (a default)
    and an X with a value of its own (``除电梯基坑处为P8外,其余均为P6``: a statement about 电梯基坑,
    cut off by the default; a level phrase is no value) are no exclusions."""

    source = fold(text)
    found = []
    for match in _EXCLUSION_RE.finditer(source):
        group = "a" if match.group("a") else "b"
        written = match.group(group)
        start = match.start(group) + len(written) - len(written.lstrip())
        written = written.strip()
        if not written or _NOTED_OBJECT_RE.search(written) or _holds_value(written):
            continue
        found.append(Exclusion(
            written, find_parts(written), _member_words(written), find_rooms(written), (start, start + len(written)),
        ))
    return tuple(found)


def _holds_value(text: str) -> bool:
    """Whether an excepted object states a value of its own (``电梯基坑处为P8``, ``垫层顶为标高-0.100``);
    an elevation that only places it (``标高-0.050处``: no 为/均/见/: before the number, or 处 after
    it) is none."""

    _, taken = _read_level(text)
    words = _masked(text, taken)
    for pattern in _VALUE_PATTERNS:
        for match in pattern.finditer(words):
            if pattern is not LEVEL_VALUE_RE or not _places_only(words, match):
                return True
    return False


_LEVEL_SAID_RE = re.compile(r"均为|均|为|见|:|：")
_PLACE_AFTER_RE = re.compile(r"\s*(?:处|部位|位置|范围|区域)")


def _places_only(text: str, match: re.Match[str]) -> bool:
    said = _LEVEL_SAID_RE.search(text, 0, match.start("a"))
    return said is None or _PLACE_AFTER_RE.match(text, match.end()) is not None


def _masked(text: str, spans: Iterable[tuple[int, int]]) -> str:
    """``text`` with the characters of ``spans`` blanked (same length), so no word is read there."""

    chars = list(text)
    for start, end in spans:
        chars[start:end] = "□" * (end - start)
    return "".join(chars)


def topics_of(text: str, values: Sequence[ParsedValue] = (), *, pointers: bool = False,
              default: bool = False, restricted: bool = False) -> frozenset[str]:
    text = fold(text)
    found = {topic for topic, pattern in _TOPIC_RES if pattern.search(text)}
    found.update(value.quantity for value in values)
    if any(value.quantity == QUANTITY_LEVEL for value in values):
        found.add(TOPIC_LEVEL)
    if pointers:
        found.add(TOPIC_REFERENCE)
    if default:
        found.add(TOPIC_DEFAULT)
    if restricted:
        found.add(TOPIC_RESTRICTION)
    return frozenset(found)


# =========================================================================== values


def _handle_at(spans: Sequence[tuple[int, int, str]], offset: int) -> str:
    for start, end, handle in spans:
        if start <= offset < end:
            return handle
    before = [item for item in spans if item[0] <= offset]
    if before:
        return before[-1][2]
    return spans[0][2] if spans else ""


def _elevation(written: str) -> float:
    cleaned = written.replace(" ", "")
    if cleaned.startswith("±"):
        return 0.0
    return float(cleaned)


def _qualifier_before(text: str, start: int) -> str:
    window = text[max(0, start - 8):start]
    for char in _DELIMITERS:
        if char in window:
            window = window[window.rindex(char) + 1:]
    window = window.replace(" ", "").rstrip("为:：")
    for words, qualifier in ((_GE_WORDS, QUALIFIER_GE), (_LE_WORDS, QUALIFIER_LE)):
        if any(window.endswith(word) or window.endswith(word + "于") for word in words):
            return qualifier
    for words, qualifier in ((_GT_WORDS, QUALIFIER_GT), (_LT_WORDS, QUALIFIER_LT)):
        if any(window.endswith(word) for word in words):
            return qualifier
    if window.endswith("约"):
        return QUALIFIER_APPROX
    return QUALIFIER_EQ


def _qualifier_after(text: str, end: int) -> str | None:
    if _AFTER_GE_RE.match(text, end):
        return QUALIFIER_GE
    if _AFTER_LE_RE.match(text, end):
        return QUALIFIER_LE
    return None


def header_qualifier(headers: Iterable[str]) -> str | None:
    """A comparator stated by a column header (``最低强度等级``, ``最大水胶比``)."""

    joined = fold("".join(headers))
    if any(word in joined for word in ("最低", "最小", "不小于", "不应小于", "≥")):
        return QUALIFIER_GE
    if any(word in joined for word in ("最大", "最高", "不大于", "不应大于", "≤")):
        return QUALIFIER_LE
    return None


def header_quantity(headers: Iterable[str]) -> tuple[str, str] | None:
    """(quantity, default unit) a column header (or a table caption) names, for bare-number cells."""

    joined = fold("".join(headers))
    for quantity, pattern, unit in _HEADER_QUANTITIES:
        if pattern.search(joined):
            return quantity, unit
    return None


def _overlaps(span: tuple[int, int], taken: Sequence[tuple[int, int]]) -> bool:
    return any(span[0] < end and start < span[1] for start, end in taken)


def parse_values(
    text: str,
    spans: Sequence[tuple[int, int, str]],
    *,
    exclude: Sequence[tuple[int, int]] = (),
    column_headers: Sequence[str] = (),
    caption: str | None = None,
) -> tuple[ParsedValue, ...]:
    """Registered values in ``text`` in reading order. ``spans`` (start, end, handle) map characters
    to entities; ``exclude`` are spans already read as scope (level bounds); numbers of a condition
    (``…时``) and of an exclusion (``除标高7.750以上外``) are skipped, and so is a cover or thickness
    range said of no member. ``column_headers`` / ``caption`` (table cells) give the quantity and
    comparator of a bare-number cell."""

    text = fold(text)
    exclusions = read_exclusions(text)
    found: list[ParsedValue] = []
    taken: list[tuple[int, int]] = list(exclude)
    taken.extend(match.span() for match in _CONDITION_RE.finditer(text))
    taken.extend(item.span for item in exclusions)
    header_q = header_qualifier(column_headers)

    def add(value: ParsedValue) -> None:
        found.append(value)
        taken.append(value.span)

    for match in ABSOLUTE_RE.finditer(text):
        group = "n" if match.group("n") else "n2"
        span = match.span(group)
        if _overlaps(span, taken):
            continue
        approx = match.group("approx") or match.group("approx2")
        add(ParsedValue(
            QUANTITY_ABSOLUTE, match.group(group), float(match.group(group)), "m", _handle_at(spans, span[0]),
            qualifier=QUALIFIER_APPROX if approx else QUALIFIER_EQ, nature=NATURE_ABSOLUTE, span=span,
        ))
    for match in LEVEL_VALUE_RE.finditer(text):
        nature = _NATURE_OF_KIND.get(match.group("kind") or "")
        room = (match.group("room") or "").strip(" ,，、") or None
        ends = [("a", "low" if match.group("b") else None), ("b", "high")]
        for group, role in ends:
            if not match.group(group):
                continue
            span = match.span(group)
            if _overlaps(span, taken):
                continue
            written = match.group(group).replace(" ", "")
            add(ParsedValue(
                QUANTITY_LEVEL, written, _elevation(written), "m", _handle_at(spans, span[0]),
                range_role=role, qualifier=_qualifier_before(text, match.start()) if role is None else QUALIFIER_EQ,
                nature=nature, span=span, room=room,
            ))
    for match in GRADE_RE.finditer(text):
        number = int(match.group("n"))
        span = match.span()
        if number not in VALID_GRADES or _overlaps(span, taken):
            continue
        qualifier = _qualifier_after(text, span[1]) or _qualifier_before(text, span[0])
        if qualifier == QUALIFIER_EQ and header_q:
            qualifier = header_q
        add(ParsedValue(QUANTITY_GRADE, match.group(0), float(number), None, _handle_at(spans, span[0]),
                        qualifier=qualifier, span=span))
    for match in IMPERMEABILITY_RE.finditer(text):
        number = int(match.group("n"))
        span = match.span()
        if number not in VALID_IMPERMEABILITY or _overlaps(span, taken):
            continue
        qualifier = _qualifier_after(text, span[1]) or _qualifier_before(text, span[0])
        add(ParsedValue(QUANTITY_IMPERMEABILITY, match.group(0), float(number), None, _handle_at(spans, span[0]),
                        qualifier=qualifier, span=span))
    measured = [(QUANTITY_COVER, match, "n", "m", "u") for match in COVER_RE.finditer(text)]
    for match in THICKNESS_RE.finditer(text):
        group = next(name for name in _THICKNESS_GROUPS if match.group(name))
        measured.append((QUANTITY_THICKNESS, match, group, *_THICKNESS_GROUPS[group]))
    for quantity, match, group, high, unit in measured:
        written = _measure(text, spans, quantity, match, group, high, unit)
        if not _overlaps((written[0].span[0], written[-1].span[1]), taken):
            for value in written:
                add(value)
    if not found and (column_headers or caption):
        named = header_quantity(column_headers) or (header_quantity([caption]) if caption else None)
        bare = _CELL_NUMBER_RE.match(text)
        if named is not None and bare is not None:
            quantity, unit = named
            written_unit = bare.group("u")
            if quantity in (QUANTITY_ANCHORAGE, QUANTITY_LAP) and written_unit != "d":
                pass
            elif written_unit == "d" and quantity not in (QUANTITY_ANCHORAGE, QUANTITY_LAP):
                pass
            else:
                span = (bare.start("n"), bare.end("u") if written_unit else bare.end("n"))
                add(ParsedValue(
                    quantity, text[span[0]:span[1]], float(bare.group("n")), written_unit or unit,
                    _handle_at(spans, span[0]), qualifier=header_q or QUALIFIER_EQ, span=span, basis="column_header",
                ))
    found.sort(key=lambda value: (value.span, value.quantity))
    values = _with_members(_masked(text, (item.span for item in exclusions)), tuple(found))
    return tuple(
        value for value in values
        if value.members or value.range_role is None or value.quantity not in (QUANTITY_COVER, QUANTITY_THICKNESS)
    )


def _measure(
    text: str, spans: Sequence[tuple[int, int, str]], quantity: str, match: re.Match[str], group: str, high: str, unit: str,
) -> tuple[ParsedValue, ...]:
    """A cover or thickness in mm as written: one value, or the ``low`` and ``high`` ends of a range."""

    start = match.start(group)
    end = match.end(unit) if match.group(unit) else match.end(high if match.group(high) else group)
    if match.group(high) is None:
        qualifier = QUALIFIER_GE if match.group("q") else _qualifier_before(text, start)
        return (ParsedValue(quantity, text[start:end], float(match.group(group)), "mm", _handle_at(spans, start),
                            qualifier=qualifier, span=(start, end)),)
    top = match.start(high)
    return (
        ParsedValue(quantity, match.group(group), float(match.group(group)), "mm", _handle_at(spans, start),
                    range_role="low", span=match.span(group)),
        ParsedValue(quantity, text[top:end], float(match.group(high)), "mm", _handle_at(spans, top),
                    range_role="high", span=(top, end)),
    )


_COVER_SUBJECT_RE = re.compile(r"(?P<subject>[^,，;；。:：]{1,12}?)(?:中|内)?(?:受力)?(?:钢筋|纵筋)的?(?:混凝土|砼)?保护层")
_THICK_WORD_RE = re.compile(r"\s*厚(?!度)")


def _subject_members(text: str, start: int, end: int, quantity: str | None = None) -> tuple[str, ...]:
    """Member words of the subject before a value: for a cover, the member whose bars it covers
    (``基础中钢筋的混凝土保护层``); else after the last 的; with a colon, the words after it
    (``结构标高:现浇板面结构标高``), else the label before it (``…过梁设置),电梯井:抗渗等级P6``
    has none)."""

    span = text[start:end]
    if quantity == QUANTITY_COVER:
        cover = _COVER_SUBJECT_RE.search(span)
        if cover is not None and _member_words(cover.group("subject")):
            return _member_words(cover.group("subject"))
    if "的" in span:
        span = span[span.rindex("的") + 1:]
    colon = max(span.rfind(":"), span.rfind("："))
    if colon >= 0:
        after = _member_words(span[colon + 1:])
        if after:
            return after
        label = span[:colon]
        cut = max(label.rfind(mark) for mark in ",，;；。)）")
        return _member_words(label[cut + 1:])
    return _member_words(span)


def _member_words(span: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(word for word, _, _ in find_members(span)))


def _with_members(text: str, values: tuple[ParsedValue, ...]) -> tuple[ParsedValue, ...]:
    """Each value's member words: the member right after it (``C15级砼垫层``), else the words
    between the previous value (and its member) and it (after the last 的); a value of another
    quantity without its own words takes the previous value's (``筏板混凝土等级C35,厚度为600mm``)."""

    out: list[ParsedValue] = []
    previous_end = 0
    previous: ParsedValue | None = None
    for position, value in enumerate(values):
        if value.range_role == "high" and previous is not None and previous.range_role == "low":
            out.append(_replace_members(value, previous.members))
            previous_end, previous = max(previous_end, value.span[1]), out[-1]
            continue
        words, previous_end = _own_members(text, _whole(values, position), previous_end)
        if not words and previous is not None and previous.quantity != value.quantity:
            words = previous.members
        out.append(_replace_members(value, words))
        previous = out[-1]
    return tuple(out)


def _whole(values: Sequence[ParsedValue], position: int) -> ParsedValue:
    """The value at ``position``; a range's low end spans its high end too, so the member after the
    range (``100-120厚现浇板``) is said of both ends."""

    value = values[position]
    if value.range_role == "low" and position + 1 < len(values) and values[position + 1].range_role == "high":
        return replace(value, span=(value.span[0], values[position + 1].span[1]))
    return value


def whole_ranges(values: Sequence[ParsedValue]) -> tuple[ParsedValue, ...]:
    """``values`` with each written range as one value (its low end spanning the high end) and no
    high ends."""

    return tuple(_whole(values, position) for position, value in enumerate(values) if value.range_role != "high")


def _own_members(text: str, value: ParsedValue, previous_end: int) -> tuple[tuple[str, ...], int]:
    """(the value's own member words, where the next value's subject starts)."""

    found = _object_match(text, value)
    if found is not None:
        return (found.group("word"),), found.end()
    return _subject_members(text, previous_end, value.span[0], value.quantity), value.span[1]


def _replace_members(value: ParsedValue, members: tuple[str, ...]) -> ParsedValue:
    if value.members == members:
        return value
    return ParsedValue(
        value.quantity, value.text, value.number, value.unit, value.handle, value.range_role, value.qualifier,
        members, value.nature, value.span, value.basis, value.room, value.level_ids,
    )


def own_members_by_value(text: str, values: Sequence[ParsedValue]) -> tuple[tuple[str, ...], ...]:
    """Each value's own member words, without inheritance (used to decide a member split)."""

    source = fold(text)
    source = _masked(source, (item.span for item in read_exclusions(source)))
    out = []
    previous_end = 0
    for value in values:
        words, previous_end = _own_members(source, value, previous_end)
        out.append(words)
    return tuple(out)


def _object_match(text: str, value: ParsedValue) -> re.Match[str] | None:
    """The member named right after a grade or an impermeability grade (``C15级砼垫层``,
    ``C15素混凝土垫层``), after a ``100厚`` (``100厚C15素混凝土垫层``), or the cushion after a
    ``100mm`` (``100mm混凝土垫层``)."""

    position = value.span[1]
    if value.quantity == QUANTITY_THICKNESS:
        thick = _THICK_WORD_RE.match(text, position)
        if thick is None:
            match = _VALUE_OBJECT_RE.match(text, position)
            return match if match is not None and match.group("word") in CARRIER_WORDS else None
        position = thick.end()
    elif value.quantity not in (QUANTITY_GRADE, QUANTITY_IMPERMEABILITY):
        return None
    return _VALUE_OBJECT_RE.match(text, position)


# =========================================================================== level scope


def _bound_from_end(end, inclusive: bool | None = None) -> LevelBound:
    return LevelBound(written=end.raw, value_m=end.value_m, name=end.name, inclusive=inclusive)


def _level_like(end) -> bool:
    """A range end that is a level: a name, or a number written as an elevation (``7.750``,
    ``±0.000``); ``10m~15m`` spacings are not levels."""

    if end is None:
        return False
    if end.name and re.search(r"[\u4e00-\u9fff]", end.name):
        return True
    raw = (end.value_raw or "").strip().rstrip("mM米").strip()
    return bool(re.fullmatch(_ELEV, raw))


def read_level_scope(text: str) -> tuple[LevelScope | None, tuple[tuple[int, int], ...]]:
    """The level phrase of ``text`` and the spans it takes (so its numbers are not read as values).

    ``A至B`` / ``A~B`` (names or numbers, ``levels.parse_level_range``), ``A-B`` when A is a number
    (``标高3.550—7.750之间``; ``基础顶面-3.550`` may be a minus sign), with an optional ``以下``;
    not a value pair (``屋面标高见22.500-23.000``, ``标高为22.500~23.000``); ``X以下`` /
    ``X以上`` (X an elevation: ``±0.0``, ``7.750``, ``-3.100``; none when one comes after a level
    name and ``-``, ``主屋面-22.500以上``); an ``X以上`` and a ``Y以下`` next to each other, X below Y,
    are one range (``标高-3.550以上,22.500以下``, ``-3.550以上至22.500以下``); ``(含X)`` / ``(不含X)``
    set ``inclusive`` on the end equal to X; else one point, ``at`` X (``标高8.350处``,
    :func:`_level_points`). None when any other level phrase is left besides the one read (another
    bound, range or point, a floor, a level name with 以上 / 以下) or the only point is no place of
    the statement's own: the bounds' and points' spans are taken all the same. An exclusion
    (``除标高7.750以上外``) is no level phrase."""

    source = fold(text)
    return _read_level(_masked(source, (item.span for item in read_exclusions(source))))


def _read_level(source: str) -> tuple[LevelScope | None, tuple[tuple[int, int], ...]]:
    scope: LevelScope | None = None
    taken: list[tuple[int, int]] = []
    ranged = _level_range(source)
    if ranged is not None:
        start, end, found = ranged
        scope = LevelScope("range", _bound_from_end(found.lower), _bound_from_end(found.upper), source[start:end])
        taken.append((start, end))
    if scope is None:
        bounds = list(_BOUND_RE.finditer(source))
        points = _level_points(source)
        if not any(_after_name_dash(source, match) for match in bounds):
            if len(bounds) == 1:
                scope = _bound_scope(bounds[0])
            elif len(bounds) == 2:
                scope = _one_range(source, *bounds)
            elif not bounds and len(points) == 1:
                scope = points[0][2]
        if scope is None:
            return None, (*(match.span() for match in bounds), *(point[:2] for point in points))
        taken.append((bounds[0].start(), bounds[-1].end()) if bounds else points[0][:2])
    for match in _INCLUDE_RE.finditer(source):
        value = _elevation(match.group("x"))
        inclusive = not match.group("neg")
        lower, upper = scope.lower, scope.upper
        if upper is not None and upper.value_m is not None and abs(upper.value_m - value) < 0.0005:
            upper = _with_inclusive(upper, inclusive)
        elif lower is not None and lower.value_m is not None and abs(lower.value_m - value) < 0.0005:
            lower = _with_inclusive(lower, inclusive)
        else:
            continue
        scope = LevelScope(scope.kind, lower, upper, scope.text + match.group(0), scope.source)
        taken.append(match.span())
    rest = _masked(source, [*taken, *(match.span() for match in _VALUE_RANGE_RE.finditer(source))])
    more = [match.span() for match in _BOUND_RE.finditer(rest)]
    again = _level_range(rest)
    places = [point[:2] for point in _level_points(rest)]
    if more or again is not None or places or _LEVEL_HINT_RE.search(rest):
        return None, tuple([*taken, *more, *([again[:2]] if again is not None else []), *places])
    return scope, tuple(taken)


def _level_range(source: str) -> tuple[int, int, LevelRange] | None:
    """The first range of ``source`` (``levels.parse_level_range``) when it is a level range: both
    ends levels, ``-`` only after a number, not a value pair; its span takes a ``以下`` after it."""

    found: LevelRange | None = parse_level_range(source)
    if (
        found is not None and found.kind == "range"
        and (found.separator in ("至", "~", "～") or (found.separator == "-" and found.lower.value_m is not None))
        and _level_like(found.lower) and _level_like(found.upper)
    ):
        start = source.find(found.raw)
        if start >= 0 and not any(match.start() <= start < match.end() for match in _VALUE_RANGE_RE.finditer(source)):
            end = start + len(found.raw)
            tail = re.match(r"\s*(?:m|米)?\s*(?:及以下|以下)", source[end:])
            if tail is not None:
                end += tail.end()
            return start, end, found
    return None


def _after_name_dash(source: str, match: re.Match[str]) -> bool:
    minus = match.group("x").startswith("-")
    return _NAME_DASH_RE.search(source, 0, match.start("x") + minus) is not None


def _bound_of(match: re.Match[str]) -> LevelBound:
    written = match.group("x").replace(" ", "")
    return LevelBound(written=written, value_m=_elevation(written), name=None)


def _bound_scope(match: re.Match[str]) -> LevelScope:
    bound = _bound_of(match)
    below = "以下" in match.group("dir")
    return LevelScope("below" if below else "above", None if below else bound, bound if below else None, match.group(0))


_ENDS_JOINED_RE = re.compile(r"\s*[,，]?\s*(?:至|~|到)?\s*")


def _one_range(source: str, first: re.Match[str], second: re.Match[str]) -> LevelScope | None:
    """Two bounds that are the ends of one range: an ``以上`` and an ``以下`` next to each other (only a
    comma, 至, ~ or 到 between them), the ``以上`` one lower (``标高-3.550以上,22.500以下``)."""

    if not _ENDS_JOINED_RE.fullmatch(source, first.end(), second.start()):
        return None
    first_below, second_below = ("以下" in match.group("dir") for match in (first, second))
    if first_below == second_below:
        return None
    lower, upper = (_bound_of(second), _bound_of(first)) if first_below else (_bound_of(first), _bound_of(second))
    if lower.value_m >= upper.value_m:
        return None
    return LevelScope("range", lower, upper, source[first.start():second.end()])


def _level_points(source: str) -> list[tuple[int, int, LevelScope | None]]:
    """The points of ``source`` (``_POINT_RE``): span and ``at`` scope, None when the point is no
    place of the statement's own. Only the plainest is: one ``标高X处`` (``lead``, no list) opening
    its clause, no ``_POINT_AFTER_RE`` word after it, no drawing word in the rest of its clause
    (``_POINT_DRAWING_RE``). Any other is unsure: cited (``按标高8.350m处板配筋图施工``,
    ``板C30(标高8.350m处板配筋图)``), a range's end (``伸至标高23.30m处``), compared
    (``同标高8.350处``), after a name and ``-`` (``主屋面-22.500处``: a minus sign or a dash), a sink
    below the floor (``楼面-0.050处``), a bare number (``4.150处``: maybe a distance), in a pointer
    target not naming a document. A drawing's name is no point: a statement that is one
    (``_POINT_NAME_RE``, the title ``标高4.150m处现浇板配筋图``), a pointer target naming a document
    (说明/图/表, ``详见标高8.350m处板配筋图中所示``)."""

    found: list[tuple[int, int, LevelScope | None]] = []
    targets: list[tuple[tuple[int, int], bool]] | None = None
    for match in _POINT_RE.finditer(source):
        start, end = match.span()
        if not source[:start].strip() and _POINT_NAME_RE.match(source, end):
            continue
        if targets is None:
            targets = [(pointer.span, bool(_MISSING_RE.search(pointer.target))) for pointer in find_pointers(source)]
        document = next((named for (low, high), named in targets if low <= start < high), None)
        if document:
            continue
        own = (
            document is None and match.group("lead") is not None and not match.group("more")
            and not source[_clause_start(source, start):start].strip()
            and _POINT_AFTER_RE.match(source, end) is None and _POINT_DRAWING_RE.match(source, end) is None
        )
        found.append((start, end, _point_scope(match) if own else None))
    return found


def _point_scope(match: re.Match[str]) -> LevelScope:
    bound = _bound_of(match)
    return LevelScope("at", bound, bound, match.group(0))


def _level_unread(words: str) -> bool:
    """Whether ``words`` (folded), from which :func:`read_level_scope` read no level, write a level
    phrase all the same (``level_phrase_unparsed``): a hint of ``_LEVEL_HINT_RE``, or a bound, range
    or point left unread for another level phrase next to it or as no place of the statement's own.
    A value pair is none. A statement's exclusions are blanked by the caller; a row header's are not
    (the cell does not take them as its own)."""

    masked = _masked(words, (match.span() for match in _VALUE_RANGE_RE.finditer(words)))
    return bool(
        _LEVEL_HINT_RE.search(masked) or _BOUND_RE.search(masked) or _level_range(masked) or _level_points(masked)
    )


def _with_inclusive(bound: LevelBound, inclusive: bool) -> LevelBound:
    return LevelBound(bound.written, bound.value_m, bound.name, inclusive, bound.level_ids, bound.status)


def level_scope_from_range(level: LevelRange | None, source: str) -> LevelScope | None:
    """A view title's ``LevelRange`` as a scope (``at`` for a single level)."""

    if level is None:
        return None
    if level.kind == "at":
        bound = _bound_from_end(level.lower)
        return LevelScope("at", bound, bound, level.raw, source)
    return LevelScope("range", _bound_from_end(level.lower), _bound_from_end(level.upper), level.raw, source)


# =========================================================================== axes, markers, pointers


def read_axes(text: str) -> tuple[AxisScope, ...]:
    """Axis mentions: ranges ``1-2轴``, lists ``C、E轴`` / ``G、A交``, single ``D交`` / ``D轴``."""

    source = fold(text)
    found: list[tuple[int, AxisScope]] = []
    taken: list[tuple[int, int]] = []
    for match in AXIS_RANGE_RE.finditer(source):
        labels = (_axis_label(match.group("a")), _axis_label(match.group("b")))
        found.append((match.start(), AxisScope("range", labels, match.group(0))))
        taken.append(match.span())
    for match in AXIS_LIST_RE.finditer(source):
        if _overlaps(match.span(), taken):
            continue
        labels = tuple(_axis_label(item) for item in re.split(r"\s*[、,，]\s*", match.group("list")))
        found.append((match.start(), AxisScope("list", labels, match.group(0))))
        taken.append(match.span())
    for match in AXIS_SINGLE_RE.finditer(source):
        if _overlaps(match.span(), taken):
            continue
        found.append((match.start(), AxisScope("single", (_axis_label(match.group("a")),), match.group(0))))
        taken.append(match.span())
    found.sort(key=lambda item: item[0])
    return tuple(item for _, item in found)


def _axis_label(raw: str) -> str:
    return raw.replace("′", "'").strip().upper()


def read_restriction(text: str) -> Restriction | None:
    match = RESTRICT_RE.search(fold(text))
    if match is None:
        return None
    target = match.group("object").strip()
    core = _RESTRICT_TAIL_RE.sub("", target)
    return Restriction(match.group("marker"), target, find_parts(core))


def read_default_marker(text: str) -> str | None:
    """The first default word of ``text`` (:func:`read_scope` keeps it only where it governs a value)."""

    match = DEFAULT_RE.search(fold(text))
    return match.group(0) if match else None


def read_universal(text: str) -> str | None:
    """The first universal word of ``text`` (:func:`read_scope` keeps it only where it governs a value)."""

    match = UNIVERSAL_RE.search(fold(text))
    return match.group(0) if match else None


def _clause_start(text: str, position: int) -> int:
    return max(text.rfind(mark, 0, position) for mark in _CLAUSE_MARKS) + 1


def _governing(pattern: re.Pattern[str], text: str, values: Sequence[ParsedValue], wide: frozenset[str] = frozenset()) -> str | None:
    """The first word of ``pattern`` that governs a value of the statement: one whose comma clause
    holds the value or comes before it (``凡地下室外墙,水池池壁均在迎水面的,…保护层厚度为25mm``);
    ``其余防水措施…`` after the last value governs none. ``wide`` words govern the whole statement;
    any word governs a statement without values."""

    for match in pattern.finditer(text):
        word = match.group(0)
        start = _clause_start(text, match.start())
        if word in wide or not values or any(value.span[0] >= start for value in values):
            return word
    return None


def default_clause_start(text: str, values: Sequence[ParsedValue]) -> int | None:
    """Where the clause of the default word starts when values stand before it (``屋面标高见
    22.500-23.000,图中未注明的现浇板厚均为120``): the index cuts the statement there, so the
    default governs only what follows it. None when there is nothing to cut."""

    source = fold(text)
    match = DEFAULT_RE.search(source)
    if match is None:
        return None
    start = _clause_start(source, match.start())
    if start <= 0 or not any(value.span[1] <= start for value in values):
        return None
    return start


def classify_target(name: str) -> tuple[str, str | None]:
    """(kind, list entry) of a pointer target: a ``TARGET_LISTS`` kind, ``missing_document`` (a
    document name, 说明/图/表, on no list) or ``unknown``."""

    cleaned = clean_target(name)
    for kind, rule, pattern in _TARGET_RES:
        if pattern.search(cleaned):
            return kind, rule
    if cleaned and _MISSING_RE.search(cleaned):
        return KIND_MISSING, None
    return KIND_UNKNOWN, None


def clean_target(name: str) -> str:
    """The target name without quotes, a leading pointer word (``详见结施-01``), leading 相应的/有关…
    (not before 层: ``各层…``, ``相应楼层…`` stay), trailing 所示/中/要求施工… and the verb of a ``按``
    (``电梯工艺图要求设置`` → 电梯工艺图); a tail that would leave less than two characters stays (``图中``)."""

    text = "".join(char for char in fold(name) if char not in _QUOTES).strip()
    text = _TARGET_WORD_RE.sub("", text).strip()
    text = _TARGET_HEAD_RE.sub("", text).strip()
    previous = None
    while previous != text:
        previous = text
        stripped = _TARGET_TAIL_RE.sub("", text).strip()
        if len(stripped) < 2 <= len(text):
            break
        text = stripped
    return text


def find_pointers(text: str) -> tuple[PointerMention, ...]:
    """Pointer phrases in ``text``, in order; weak words only with a listed target."""

    source = fold(text)
    found: list[PointerMention] = []
    taken: list[tuple[int, int]] = []
    for match in _DEFER_RE.finditer(source):
        target = clean_target(match.group("target"))
        if not target or _NOT_TARGET_RE.match(target):
            continue
        kind, rule = classify_target(target)
        found.append(PointerMention("为准", target, kind, rule, match.span("target")))
        taken.append(match.span())
    for match in _STRONG_POINTER_RE.finditer(source):
        if _overlaps(match.span(), taken):
            continue
        target = clean_target(match.group("target"))
        if not target or _NOT_TARGET_RE.match(target) or (
            _NUMERIC_TARGET_RE.match(target) and not re.match(ATLAS_PATTERN, target) and not DRAWING_NUMBER_RE.match(target)
        ):
            continue
        kind, rule = classify_target(target)
        found.append(PointerMention(match.group("word"), target, kind, rule, match.span("target")))
        taken.append(match.span())
    for match in _WEAK_POINTER_RE.finditer(source):
        if _overlaps(match.span(), taken):
            continue
        target = clean_target(match.group("target"))
        kind, rule = classify_target(target)
        if kind not in _WEAK_KINDS:
            continue
        found.append(PointerMention(match.group("word"), target, kind, rule, match.span("target")))
        taken.append(match.span())
    found.sort(key=lambda item: item.span)
    return tuple(found)


# =========================================================================== scope


def _subject_span_end(text: str) -> int:
    match = re.search(r"为|采用|按|详|见|参见|应|须|均|设|用|不得|严禁|宜|可|:|：", text)
    return match.start() if match else len(text)


def read_scope(text: str, values: Sequence[ParsedValue], context: ScopeContext = ScopeContext(),
               *, level: LevelScope | None = None) -> StatementScope:
    """The 4.1 items of one statement (tier and frame are left to the index). ``level``: the level
    phrase already read from ``text`` by :func:`read_level_scope` (read again when None)."""

    source = fold(text)
    if level is None:
        level, _ = read_level_scope(source)
    exclusions = read_exclusions(source)
    words = _masked(source, (item.span for item in exclusions))
    restriction = read_restriction(words)
    own_parts = find_parts(words)
    undetermined: list[str] = []
    members: tuple[str, ...] = tuple(dict.fromkeys(word for value in values for word in value.members))
    member_source = "value" if members else None
    if not members and not values:
        subject_end = _subject_span_end(words)
        members = tuple(dict.fromkeys(word for word, start, _ in find_members(words) if start < subject_end))
        member_source = "subject" if members else None
    part_sources = [(part, "text") for part in own_parts]
    row_binding = None
    unread = level is None and _level_unread(words)
    if context.table_cell:
        own_scope_words = level is not None or unread or restriction is not None or bool(own_parts)
        row_text = "，".join(context.row_headers)
        if own_scope_words:
            row_binding = "overridden"
        elif context.row_headers:
            row_binding = "used"
            if not members:
                members = tuple(dict.fromkeys(word for word, _, _ in find_members(row_text)))
                member_source = "row_header" if members else None
            if level is None:
                for header in context.row_headers:
                    found, _ = read_level_scope(header)
                    if found is None:
                        unread = unread or _level_unread(fold(header))
                    elif level is None:
                        level = LevelScope(found.kind, found.lower, found.upper, found.text, "row_header")
                if unread:
                    level = None
            part_sources.extend((part, "row_header") for part in find_parts(row_text))
    if unread:
        undetermined.append("level_phrase_unparsed")
    elif level is None and context.title_level is not None and not context.table_cell:
        level = context.title_level
    if restriction is not None:
        part_sources.extend((part, "restriction") for part in restriction.parts if part not in own_parts)
        if not restriction.parts:
            undetermined.append(f"restriction_target_unregistered:{restriction.target}")
    detail = None
    if context.view_title and not (context.table_cell and row_binding == "overridden"):
        part_sources.extend((part, "view_title") for part in find_parts(context.view_title))
        if context.view_kind == "detail":
            detail = context.view_title
    excluded_parts = {part for item in exclusions for part in item.parts}
    excluded_members = {word for item in exclusions for word in item.members}
    excluded_rooms = {room for item in exclusions for room in item.rooms}
    part_sources = [(part, source_name) for part, source_name in part_sources if part not in excluded_parts]
    members = tuple(word for word in members if word not in excluded_members)
    member_source = member_source if members else None
    undetermined.extend(f"exclusion:{item.text}" for item in exclusions)
    parts = tuple(dict.fromkeys(part for part, _ in part_sources))
    rooms = find_rooms(words)
    if context.table_cell and row_binding == "used":
        rooms = tuple(dict.fromkeys(rooms + find_rooms("，".join(context.row_headers))))
    rooms = tuple(room for room in rooms if room not in excluded_rooms)
    marks = tuple(dict.fromkeys(mark.raw for mark in find_marks(words)))
    return StatementScope(
        members=members,
        member_types=member_types(members),
        member_source=member_source,
        level=level,
        axes=read_axes(words),
        parts=parts,
        part_sources=tuple(dict.fromkeys(part_sources)),
        rooms=rooms,
        marks=marks,
        detail=detail,
        default_marker=_governing(DEFAULT_RE, source, values),
        restriction=restriction,
        universal=_governing(UNIVERSAL_RE, source, values, STATEMENT_WIDE_WORDS),
        row_binding=row_binding,
        undetermined=tuple(dict.fromkeys(undetermined)),
        exclusions=exclusions,
    )


def level_name_of(bound: LevelBound | None) -> str:
    return level_name_key(bound.name) if bound is not None and bound.name else ""


__all__ = [
    "ABSOLUTE_RE",
    "ATLAS_PATTERN",
    "AXIS_LIST_RE",
    "AXIS_RANGE_RE",
    "AXIS_SINGLE_RE",
    "CARRIER_WORDS",
    "COVER_RE",
    "DEFAULT_RE",
    "DRAWING_NUMBER_RE",
    "GRADE_RE",
    "IMPERMEABILITY_RE",
    "IN_SET_KINDS",
    "KIND_DRAWING_NUMBER",
    "KIND_MISSING",
    "KIND_UNKNOWN",
    "LEVEL_NAME_WORDS",
    "LEVEL_VALUE_RE",
    "MEMBER_TYPES",
    "NATURE_ABSOLUTE",
    "NATURE_ARCHITECTURAL",
    "NATURE_BOTTOM",
    "NATURE_SLOPE",
    "NATURE_STRUCTURAL",
    "NOT_IN_SET_KINDS",
    "NOT_MEMBER_WORDS",
    "PART_WORDS",
    "QUALIFIERS",
    "QUALIFIER_APPROX",
    "QUALIFIER_EQ",
    "QUALIFIER_GE",
    "QUALIFIER_GT",
    "QUALIFIER_LE",
    "QUALIFIER_LT",
    "QUANTITIES",
    "QUANTITY_ABSOLUTE",
    "QUANTITY_ANCHORAGE",
    "QUANTITY_COVER",
    "QUANTITY_GRADE",
    "QUANTITY_IMPERMEABILITY",
    "QUANTITY_LAP",
    "QUANTITY_LEVEL",
    "QUANTITY_THICKNESS",
    "RESTRICT_RE",
    "ROOM_WORDS",
    "SCOPE_VERSION",
    "STATEMENT_WIDE_WORDS",
    "TARGET_LISTS",
    "THICKNESS_RE",
    "TOPIC_DEFAULT",
    "TOPIC_LEVEL",
    "TOPIC_REFERENCE",
    "TOPIC_RESTRICTION",
    "TOPIC_TOP_ELEVATION",
    "TOPIC_WORDS",
    "UNIVERSAL_RE",
    "VALID_GRADES",
    "VALID_IMPERMEABILITY",
    "AxisScope",
    "Exclusion",
    "LevelBound",
    "LevelScope",
    "ParsedValue",
    "PointerMention",
    "Restriction",
    "ScopeContext",
    "StatementScope",
    "classify_target",
    "clean_target",
    "default_clause_start",
    "find_members",
    "find_parts",
    "find_pointers",
    "find_rooms",
    "fold",
    "header_quantity",
    "header_qualifier",
    "level_name_of",
    "level_scope_from_range",
    "member_types",
    "own_members_by_value",
    "parse_values",
    "read_axes",
    "read_default_marker",
    "read_exclusions",
    "read_level_scope",
    "read_restriction",
    "read_scope",
    "read_universal",
    "topics_of",
    "whole_ranges",
]
