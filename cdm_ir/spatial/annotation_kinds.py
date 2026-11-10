"""文字标注与距离标注的分流：通用骨架 + 按专业加载的词表。

总分流原则不因专业而变：文字标注提取器不收纯数字（含正负、小数、
可选 mm，走距离提取器），轴号单字由轴线提取器收。

记号词表分两层：结施词表（历史原位，即本文件的默认分类）与机电
专业词表（``cdm_ir/disciplines/<x>/rules/annotation_kinds.py``，按
sheet 的 discipline 惰性加载）。专业词表只提供语法规则与 kind 集合，
分类器接口与分流铁律在这里。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Sequence

from cdm_ir.spatial.annotation_normalize import normalize_annotation_text
from cdm_ir.spatial.axis_geometry import classify_axis_label


PURE_NUMERIC_RE = re.compile(r"^[±+\-]?\d+(?:\.\d+)?(?:\s*mm)?$", re.IGNORECASE)
SECTION_RE = re.compile(r"^\d{2,4}\s*[xX×]\s*\d{2,4}$")
MARK_RE = re.compile(
    r"^(?:WKL|KZL|KBL|TZL|JZL|JLL|KL|LL|XL|L|KZ|ZHZ|XZ|QZ|LZ|"
    r"CT|CTL|DJ[jz]|BJ[jz]|YBZ|GBZ|AZ|FBZ|DWQ|HJD|"
    r"ZSB|KZB|JD|YD|Q)\d+",
    re.IGNORECASE,
)
SLAB_MARK_RE = re.compile(r"^(?:LB|WB|XB|ALB|DLB)\d+", re.IGNORECASE)
ELEVATION_NOTE_RE = re.compile(r"^(?:梁顶标高|板顶标高|H\s*=)")
SLAB_THICKNESS_RE = re.compile(r"^h\s*=\s*\d{2,4}$", re.IGNORECASE)
REBAR_AFTER_NORM_RE = re.compile(
    r"(?:[ABCDUØ]\d{1,2}@)|(?:\d+[ABCDUØ]\d{1,2})|(?:[GN]\d+[ABCDUØ]\d)|(?:^[TB]:)|@"
)
DATE_RE = re.compile(r"^20\d{2}\.\d{1,2}$")
NOTE_PUNCT_RE = re.compile(r"[。；;，、]")
NUMBERED_NOTE_RE = re.compile(r"^\d+[\.、．]")
PAIRABLE_KINDS = frozenset(
    {"member_mark", "section", "elevation_note", "rebar_note"}
)
PROTECTED_KINDS = PAIRABLE_KINDS | {"candidate_slab_mark", "slab_note"}

# ---------------------------------------------------------------------------
# 专业词表接口。词表模块必须提供：
#   STANDARD_RULES / DIALECT_RULES: tuple[KindRule, ...]（方言组可整组停用）
#   PAIRABLE_KINDS / PROTECTED_KINDS: frozenset[str]
#   classify_annotation_kind(text) -> str
# kind 命名与结施词表不重叠，故聚合进全局配对/保护集合不影响结施行为。
# ---------------------------------------------------------------------------

VOCABULARY_DISCIPLINES = ("architecture", "electrical", "hvac", "plumbing")

#: MTEXT 对齐/下划线转义未剥净时的前缀（\A1;、%%U）。只是编码，进词表前剥掉。
_MTEXT_PREFIX_RE = re.compile(r"^(?:\\A\d;|%%[UuOo])+")


@dataclass(frozen=True)
class KindRule:
    """一条记号语法：kind + 形态正则 + 出处（国标条文或「院内方言」）。"""

    kind: str
    pattern: re.Pattern[str]
    basis: str


def strip_mtext_prefix(value: str) -> str:
    return _MTEXT_PREFIX_RE.sub("", value).strip()


def classify_with_rules(
    value: str,
    standard_rules: Sequence[KindRule],
    dialect_rules: Sequence[KindRule] = (),
    *,
    dialect_enabled: bool = True,
) -> str:
    """按规则序分类；国标语法先于方言；都不认得回 other。"""

    text = strip_mtext_prefix(value)
    if not text:
        return "other"
    for rule in standard_rules:
        if rule.pattern.match(text):
            return rule.kind
    if dialect_enabled:
        for rule in dialect_rules:
            if rule.pattern.match(text):
                return rule.kind
    return "other"


@lru_cache(maxsize=None)
def vocabulary_for_discipline(discipline: str | None):
    """按专业取词表模块；结施/未知回 None（走本文件默认词表）。

    惰性显式 import（同 registry 的写法），供 code_closure 展开指纹。
    """

    key = str(discipline or "").strip().lower()
    if key == "architecture":
        from cdm_ir.disciplines.architecture.rules import annotation_kinds as vocabulary
    elif key == "electrical":
        from cdm_ir.disciplines.electrical.rules import annotation_kinds as vocabulary
    elif key == "hvac":
        from cdm_ir.disciplines.hvac.rules import annotation_kinds as vocabulary
    elif key == "plumbing":
        from cdm_ir.disciplines.plumbing.rules import annotation_kinds as vocabulary
    else:
        return None
    return vocabulary


@lru_cache(maxsize=1)
def _vocabulary_pairable_kinds() -> frozenset[str]:
    kinds: set[str] = set()
    for discipline in VOCABULARY_DISCIPLINES:
        kinds.update(vocabulary_for_discipline(discipline).PAIRABLE_KINDS)
    return frozenset(kinds)


@lru_cache(maxsize=1)
def _vocabulary_protected_kinds() -> frozenset[str]:
    kinds: set[str] = set()
    for discipline in VOCABULARY_DISCIPLINES:
        kinds.update(vocabulary_for_discipline(discipline).PROTECTED_KINDS)
    return frozenset(kinds)


def normalize_mark_text(value: str) -> str:
    return normalize_annotation_text(value)


def strip_measure_suffix(value: str) -> str:
    text = normalize_mark_text(value)
    if text.lower().endswith("mm"):
        return text[:-2].strip()
    return text


def is_pure_numeric_text(value: str) -> bool:
    """纯数字度量字。进距离提取器，不进文字标注提取器。"""

    text = strip_measure_suffix(value)
    return bool(text) and PURE_NUMERIC_RE.match(text) is not None


def parse_measure_number(value: str) -> float | None:
    text = strip_measure_suffix(value)
    if not text or PURE_NUMERIC_RE.match(text) is None:
        return None
    text = text.replace("±", "").replace("+", "")
    try:
        return float(text)
    except ValueError:
        return None


def is_axis_token_text(value: str) -> bool:
    return classify_axis_label(normalize_mark_text(value)) is not None


def is_likely_date_text(value: str) -> bool:
    return DATE_RE.match(strip_measure_suffix(value)) is not None


def is_elevation_measure_text(value: str) -> bool:
    """标高字：带小数，且有正负号或至少两位小数。``18.5`` 桩长不收。"""

    if not is_pure_numeric_text(value):
        return False
    number = parse_measure_number(value)
    if number is None or float(number).is_integer():
        return False
    text = strip_measure_suffix(value)
    if text[:1] in {"±", "+", "-"}:
        return abs(number) < 50.0
    decimals = len(text.split(".")[-1]) if "." in text else 0
    return decimals >= 2 and abs(number) < 50.0


def is_distance_measure_text(value: str) -> bool:
    """距离提取器收的字：纯数字，但 1–2 位整数留给轴号，日期字不收。"""

    if not is_pure_numeric_text(value):
        return False
    if is_likely_date_text(value):
        return False
    number = parse_measure_number(value)
    if number is None:
        return False
    if float(number).is_integer() and abs(number) < 100:
        return False
    return True


def is_identity_annotation_text(value: str) -> bool:
    """文字标注提取器收的字：有身份信息，不是纯数字，也不是轴号单字。"""

    text = normalize_mark_text(value)
    if not text:
        return False
    if is_pure_numeric_text(text):
        return False
    if is_axis_token_text(text):
        return False
    return True


def classify_annotation_kind(value: str, discipline: str | None = None) -> str:
    """默认（discipline=None/structure）保持结施词表原行为，逐字节不漂。"""

    vocabulary = vocabulary_for_discipline(discipline) if discipline else None
    if vocabulary is not None:
        return vocabulary.classify_annotation_kind(normalize_mark_text(value))
    text = normalize_mark_text(value)
    if SLAB_MARK_RE.match(text):
        return "candidate_slab_mark"
    if MARK_RE.match(text):
        return "member_mark"
    if SECTION_RE.match(text):
        return "section"
    if ELEVATION_NOTE_RE.match(text):
        return "elevation_note"
    if SLAB_THICKNESS_RE.match(text):
        return "slab_note"
    if REBAR_AFTER_NORM_RE.search(text) or "%%13" in str(value or ""):
        return "rebar_note"
    return "other"


def is_pairable_kind(kind: str) -> bool:
    return kind in PAIRABLE_KINDS or kind in _vocabulary_pairable_kinds()


def is_region_protected_kind(kind: str) -> bool:
    """板号/截面/平法字以及机电身份字不能被表格或说明区吞掉。"""

    return kind in PROTECTED_KINDS or kind in _vocabulary_protected_kinds()


def is_note_like_text(value: str) -> bool:
    """说明段落：长句或带条款标点。身份字即使很长也不算。"""

    text = normalize_mark_text(value)
    if not text:
        return False
    kind = classify_annotation_kind(text)
    if is_pairable_kind(kind) or kind in {"candidate_slab_mark", "slab_note"}:
        return False
    if NOTE_PUNCT_RE.search(text):
        return True
    if NUMBERED_NOTE_RE.match(text) and len(text) >= 8:
        return True
    return len(text) >= 20
