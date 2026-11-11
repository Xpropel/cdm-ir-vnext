"""Value grammar of the verbatim checks (V5) and the axis grammar.

A value is accepted only where the text writes it as a whole, with nothing
attached that changes what it means. Every decision is made on a normalised
copy of the text that maps each character back to the original
(``Normalised``), so a match can be located in the original evidence and no
decision sees characters that normalisation fused.

Normalisation (``normalise``, also ``normalise_value``):

* invisible format characters (Cf: zero-width space, BOM, bidi marks) are
  removed; the soft hyphen, the invisible operators (U+2061–2064) and
  control, surrogate, private-use and unassigned characters become U+FFFD,
  which nothing may touch;
* every dash (all of Unicode category Pd, '−', '˗', '➖', 'ー') becomes '-',
  every tilde look-alike ('∼', '⁓', '〜', '～', '˜', '∽', '〰') '~';
* NFKC per character, except superscripts, subscripts, circled and
  parenthesised forms, fractions and other compatibility characters that
  would turn into digits ("10³", "①②", "½", "⑴" stay as written);
* AutoCAD codes, as ``cdm_ir.reading.cad_escapes`` reads them: %%c %%d %%p
  %%% become Φ ° ± %, %%u and %%o vanish; the rebar grade codes %%130–%%133
  (and the glyphs U+E530–U+E533, 0x84) become A B C D (U); %%134–%%139 become
  the glyphs U+E534–U+E539, one per code, which count as letters;
  %%140…%%141 around digits becomes superscript digits ("m%%1402%%141" is
  m²), around 0 before C or F a degree sign ("25%%1400%%141C" is 25°C); every
  other numeric code (%%141, %%142, %%146…) and a '%%' followed by fewer than
  three digits becomes U+FFFD;
* every diameter sign (Φ φ ϕ Ø ø Ф ф ⌀ ∅, and %%c) becomes Φ;
* each whitespace run becomes one space (line breaks are remembered); the
  ends are trimmed.

Each occurrence of a value gets a left and a right edge state: ``clean``,
``range`` (one end of a written range), ``ambiguous`` (a '-' after a
component or storey word: maybe a range end, never a sign), ``qualified``
(a comparison operator or qualifier is attached) or ``bad`` (a fragment of
something longer, a dropped or invented sign, an axis label). The rule for
each edge is documented on ``value_matches``.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from array import array
from dataclasses import dataclass
from re import _constants as _sre_constants
from re import _parser as _sre_parser
from types import MappingProxyType
from typing import Iterable, Iterator

from cdm_ir.reading.cad_escapes import CAD_PERCENT_CODES, GRADE_CANON, GRADE_CHAR_CANON


CLEAN = "clean"
RANGE = "range"
AMBIGUOUS = "ambiguous"
QUALIFIED = "qualified"
BAD = "bad"
MAX_EVIDENCE_CHARS = 4000  # longer texts are never searched; AssistEvidence refuses them
MAX_VALUE_CHARS = 200
MAX_PATTERN_VALUE_CHARS = 64  # longer values never match a value_pattern
MAX_PATTERN_CHARS = 300
MAX_PATTERN_PATHS = 10**5  # ways a value_pattern may split one value (validate_value_pattern)
MAX_AXIS_LABELS = 16
# value_pattern marker for "any non-empty text": no regular expression is run.
ANY_TEXT = "<any text>"
ELEVATION_PATTERN = r"[-+]?\d{1,3}\.\d{3}|±0\.000"
LENGTH_MM_PATTERN = r"\d{1,5}(?:mm)?"
CONCRETE_GRADE_PATTERN = r"C(?:1[05]|[2-7][05]|80)"
IMPERMEABILITY_GRADE_PATTERN = r"P(?:6|8|10|12)"
# One rebar spec on the normalised value: "4%%13225" is 4C25, "N4%%13910" keeps its
# U+E539 glyph, every diameter sign is Φ ("φ10@100/200").
REBAR_PATTERN = (
    r"[NG]?\d{0,2}(?:[ΦA-DU\ue534-\ue539]|HPB300|HRB335|HRB400E?|HRB500E?|RRB400)\d{1,2}"
    r"(?:@\d{2,3}(?:/\d{2,3})?)?(?:\(\d{1,2}\))?"
)
MARK_PATTERN = r"[A-Z]{1,4}-?\d{1,3}[a-z]?"
VALUE_PATTERNS = MappingProxyType(
    {
        "elevation": ELEVATION_PATTERN,
        "length_mm": LENGTH_MM_PATTERN,
        "concrete_grade": CONCRETE_GRADE_PATTERN,
        "impermeability_grade": IMPERMEABILITY_GRADE_PATTERN,
        "rebar": REBAR_PATTERN,
        "mark": MARK_PATTERN,
        "any_text": ANY_TEXT,
    }
)
QUALIFIER_KINDS = frozenset({"ge", "gt", "le", "lt", "approx", "ne"})

# Every dash punctuation (Pd) is a dash too, except the wave dashes in _TILDES.
_DASHES = frozenset("-\u02d7\u2043\u2212\u2796\u30fc\uff70")
_TILDES = frozenset("~\u02dc\u223c\u223d\u2053\u301c\u3030\uff5e")
_OPAQUE = "\ufffd"
# Invisible characters that may stand for something visible: soft hyphen, invisible operators.
_OPAQUE_FORMAT = frozenset("\u00ad\u2061\u2062\u2063\u2064\ufff9\ufffa\ufffb")
_KEEP_TAGS = frozenset({"super", "sub", "circle", "fraction"})
_DIGIT_TAGS = frozenset({"compat", "square", "font"})
_LINE_BREAKS = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")
_DIAMETER = "Φ"
_DIAMETER_SIGNS = frozenset("ΦφϕØøФф⌀∅")
_ACAD_CODES = {"%": "%", "u": "", "o": ""} | {
    code[2:].lower(): _DIAMETER if text in _DIAMETER_SIGNS else text
    for code, text in CAD_PERCENT_CODES.items()
}
# %%130–%%133 are the grade letters of cad_escapes; %%134–%%139 keep their own glyph.
_GRADE_GLYPHS = frozenset(chr(0xE530 + k) for k in range(4, 10))
_NUMERIC_CODES = {"13" + digit: letter for digit, letter in GRADE_CANON.items()} | {
    f"13{k}": chr(0xE530 + k) for k in range(4, 10)
}
_SUPERSCRIPTS = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")
_GLUE = frozenset("@±×*/#+^\\_÷⁺⁻₊₋⁼⁄∕·∙⋅" + _OPAQUE)
_REBAR_SIGNS = frozenset(_DIAMETER) | _GRADE_GLYPHS
_PAIRS = dict(zip("([{【〔〈《「『", ")]}】〕〉》」』"))
_OPEN = frozenset(_PAIRS)
_CLOSE = frozenset(_PAIRS.values())
_SIGN_INTRO = frozenset(":=,;、\"'“”‘’") | _OPEN
_RANGE_SEPARATORS = frozenset("-~至到")
_SYMBOL_UNITS = frozenset("%‰°′″")
_UNITS = ("kpa", "mpa", "gpa", "mm", "cm", "dm", "km", "kn", "kg", "pa", "m", "t")
_CJK_UNITS = ("毫米", "厘米", "千米", "米", "吨", "度", "天", "层")
_CJK_RANGES = (
    (0x3005, 0x3006),
    (0x3040, 0x30FF),
    (0x3100, 0x312F),
    (0x3130, 0x318F),
    (0x31A0, 0x31FF),
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xAC00, 0xD7AF),
    (0xF900, 0xFAFF),
    (0x20000, 0x3134F),
)
_ELEVATION_WORDS = ("标高", "高程", "高差")
# An elevation word, optionally with 均为/为/是/约 and ':', right before a sign.
_ELEVATION_TAIL_RE = re.compile(r"(?:标高|高程|高差)(?:均为|为|是|约)?:? ?$")
# "4.450标高-8.950": a number labelled with an elevation word, then a range separator.
_LABELED_TAIL_RE = re.compile(r"\d(?:[mM]|米)? ?(?:标高|高程|高差) ?$")
# "基础顶面至标高7.750": 至/到/~ before the elevation phrase makes the number a range end.
_RANGED_ELEVATION_RE = re.compile(r"[~至到][\u4e00-\u9fff]{0,4}(?:标高|高程|高差)(?:均为|为|是|约)?:? ?$")
# 至/到 after these words names a target ("可增至45%", "降水至设计高程", "截至", "伸至标高23.30m"),
# not a range end.
_TARGET_TO_RE = re.compile(
    r"(?:增|加|减|降|升|调|挖|填|浇|砌|截|直|甚|乃|以|伸|降水|增大|减小|减少|提高|放大|缩小|调整|延长|浇筑"
    r"|升高|降低|抬高|加厚|加宽|加深|放宽|延伸)$"
)
# cdm_ir.core.antiforgery.PREFIXED_ELEVATION_RE: after these words '-' separates a range.
_COMPONENT_TAIL_RE = re.compile(r"(?:基础顶|基础底|屋面|地下室|楼面|层|梁顶|柱顶|板顶|桩顶|承台顶) ?$")
_UNIT_TAIL_RE = re.compile(
    r"\d ?(?:mm|cm|dm|km|kn|kpa|mpa|gpa|pa|kg|m|n|t|%|‰|°[cf]?|米|毫米|厘米)[²³]?$", re.IGNORECASE
)
_RUN = 32  # longest digit or token run looked at around an occurrence
# "C30(P8)": a concrete grade, then a bracketed note of letters and digits (_grade_note).
_GRADE_BEFORE_NOTE_RE = re.compile(r"(?<![A-Za-z0-9])L?C\d{2}$")
_NOTE_BODY_RE = re.compile(r"[A-Za-z0-9]{1,8}\)")
_NUMERIC_RE = re.compile(r"[-+±]?\d+(?:\.\d+)?")

# Comparators and qualifiers. Kinds read "the quantity is <kind> the value".
_CMP = {
    "≥": "ge", "⩾": "ge", "≧": "ge", "≮": "ge", ">": "gt",
    "≤": "le", "⩽": "le", "≦": "le", "≯": "le", "<": "lt",
    "≈": "approx", "≒": "approx", "≃": "approx", "≅": "approx", "≠": "ne",
}
_CMP2 = {">=": "ge", "=>": "ge", "≥=": "ge", "<=": "le", "=<": "le", "≤=": "le"}
_RIGHT_CMP = {
    "<": "gt", "≤": "ge", "⩽": "ge", "≦": "ge", ">": "lt", "≥": "le", "⩾": "le", "≧": "le",
    "≈": "approx", "≒": "approx", "≠": "ne",
}
_RIGHT_CMP2 = {"<=": "ge", "=<": "ge", ">=": "le", "=>": "le"}
_FREE_SYMBOLS = frozenset("~=°") | frozenset(_CMP) | frozenset(_RIGHT_CMP)
_CMP_WORDS: dict[str, str] = {
    "小于等于": "le", "小于或等于": "le", "大于等于": "ge", "大于或等于": "ge",
    "不足": "lt", "不到": "lt", "不满": "lt",
    "至少": "ge", "至多": "le", "最少": "ge", "最多": "le", "最小": "ge", "最大": "le",
    "最低": "ge", "最高": "le",
    "约": "approx", "大约": "approx", "约为": "approx", "约等于": "approx", "接近": "approx",
    "近似": "approx",
}
# A negation or prohibition before a core word inverts it: 禁止超过 = le, 未达到 = lt.
_NEGATION_PREFIXES = (
    "不", "不应", "不得", "不宜", "不能", "不可", "不许", "未", "严禁", "禁止", "不允许", "不准",
    "不要", "切勿", "勿", "不可以", "避免", "防止", "严防", "不应该", "不应当", "不容许", "绝不",
    "决不", "没", "没有", "尚未", "并未",
)
for _core, _kind, _inverted in (
    ("小于", "lt", "ge"), ("少于", "lt", "ge"), ("低于", "lt", "ge"),
    ("大于", "gt", "le"), ("多于", "gt", "le"), ("高于", "gt", "le"),
    ("超过", "gt", "le"), ("超出", "gt", "le"), ("达到", "ge", "lt"),
):
    _CMP_WORDS[_core] = _kind
    for _prefix in _NEGATION_PREFIXES:
        _CMP_WORDS[_prefix + _core] = _inverted
# Any other negation in the clause before an operator (or before a value bounded on its
# right) makes the bound unreadable: "严禁混凝土温度低于5℃", "不得在5℃以下施工".
_NEGATION_CHARS = frozenset("不禁勿免没未莫毋弗否忌杜")
_NEGATION_WORDS = ("防止", "预防", "严防", "以防", "谨防", "并非", "绝非", "而非", "无须", "无需", "无法")
_CLAUSE_ENDS = frozenset("，。；,;:：！？!?")
_CLAUSE = 12  # characters looked at before the operator
_RIGHT_WORDS = {
    "以上": "ge", "及以上": "ge", "或以上": "ge", "之上": "ge",
    "以下": "le", "及以下": "le", "或以下": "le", "之下": "le", "以内": "le", "之内": "le",
    "以外": "gt", "之外": "gt", "开外": "gt",
    "左右": "approx", "有余": "approx", "余": "approx",
}
_CMP_WORD_LIST = tuple(sorted(_CMP_WORDS, key=len, reverse=True))
_RIGHT_WORD_LIST = tuple(sorted(_RIGHT_WORDS, key=len, reverse=True))
_OPERATOR_KINDS = {
    **{kind: kind for kind in QUALIFIER_KINDS},
    "≥": "ge", ">=": "ge", ">": "gt", "≤": "le", "<=": "le", "<": "lt", "≈": "approx",
    "约": "approx", "≠": "ne",
}

# Roles of a '-' or '+' in front of a number.
_SIGN, _SEP, _JOIN, _AMBIG, _COMPONENT = "sign", "separator", "joiner", "ambiguous", "component"

_CIRCLED: dict[str, str] = {}
for _k in range(20):
    _CIRCLED[chr(0x2460 + _k)] = str(_k + 1)
    _CIRCLED[chr(0x2474 + _k)] = str(_k + 1)
for _k in range(26):
    _CIRCLED[chr(0x24B6 + _k)] = chr(0x41 + _k)
    _CIRCLED[chr(0x24D0 + _k)] = chr(0x61 + _k)
for _k in range(10):
    _CIRCLED[chr(0x2776 + _k)] = str(_k + 1)
    _CIRCLED[chr(0x2780 + _k)] = str(_k + 1)
    _CIRCLED[chr(0x278A + _k)] = str(_k + 1)
# A numeric axis label has at most two digits ("200" in "间距200-3轴" is not an axis).
_AXIS_WORD_RE = re.compile(r"(?!\d{3})[A-Za-z0-9]{1,3}(?:/[A-Za-z0-9]{1,3})?")
_MIXED_LABEL_RE = re.compile(r"[A-Za-z]\d|\d[A-Za-z]")
_AXIS_RANGE_SEPARATORS = frozenset("-~至到")
_AXIS_LIST_SEPARATORS = frozenset("、,")


# ---------------------------------------------------------------------------
# Character classes (on normalised text)
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=8192)
def _category(ch: str) -> str:
    return unicodedata.category(ch)


def _digit(ch: str) -> bool:
    return "0" <= ch <= "9"


def _numlike(ch: str) -> bool:
    """Any other Unicode number: superscripts, circled digits, fractions, other scripts."""

    return bool(ch) and not _digit(ch) and _category(ch)[0] == "N"


def _cjk(ch: str) -> bool:
    if not ch:
        return False
    code = ord(ch)
    return any(low <= code <= high for low, high in _CJK_RANGES)


def _letter(ch: str) -> bool:
    """Any Unicode letter of a script that separates words (Latin, Greek, Cyrillic…),
    and the rebar grade glyphs of %%134–%%139."""

    return bool(ch) and ((_category(ch)[0] == "L" and not _cjk(ch)) or ch in _GRADE_GLYPHS)


def _glue(ch: str) -> bool:
    """Glue characters, combining marks and every other symbol (math, currency,
    box drawing…) except '~', '=', '°' and the comparators."""

    if ch in _GLUE:
        return True
    if not ch or ch in _FREE_SYMBOLS:
        return False
    return _category(ch)[0] in ("M", "S")


def _alnum(ch: str) -> bool:
    return _digit(ch) or _letter(ch) or _numlike(ch)


def _at(text: str, index: int) -> str:
    return text[index] if 0 <= index < len(text) else ""


# ---------------------------------------------------------------------------
# Normalisation with offsets
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, eq=False)
class Normalised:
    """Normalised text; ``starts``/``ends`` give each character's span in the original."""

    text: str
    starts: array
    ends: array
    breaks: frozenset[int]  # indices of spaces that stand for a line break

    def original_span(self, start: int, end: int) -> tuple[int, int]:
        """[start, end) in the original text of the normalised characters [start, end)."""

        return self.starts[start], self.ends[end - 1]


@functools.lru_cache(maxsize=8192)
def _fold(ch: str) -> str:
    if ch in _TILDES:
        return "~"
    if ch in _DIAMETER_SIGNS:
        return _DIAMETER
    if ch in GRADE_CHAR_CANON:
        return GRADE_CHAR_CANON[ch]
    if ch in _GRADE_GLYPHS:
        return ch
    category = _category(ch)
    if ch in _DASHES or category == "Pd":
        return "-"
    if ch in _OPAQUE_FORMAT:
        return _OPAQUE
    if category == "Cf":
        return ""
    if category in ("Cc", "Cs", "Co", "Cn"):
        return _OPAQUE
    folded = unicodedata.normalize("NFKC", ch)
    if folded == ch:
        return ch
    decomposition = unicodedata.decomposition(ch)
    tag = decomposition[1 : decomposition.find(">")] if decomposition.startswith("<") else ""
    if tag in _KEEP_TAGS or (tag in _DIGIT_TAGS and any(c.isdigit() for c in folded)):
        return ch
    return "".join(
        "~" if c in _TILDES
        else "-" if c in _DASHES or _category(c) == "Pd"
        else _DIAMETER if c in _DIAMETER_SIGNS
        else c
        for c in folded
    )


def _at_list(chars: list[str], index: int) -> str:
    return chars[index] if index < len(chars) else ""


def _numeric_code(
    chars: list[str], starts: list[int], ends: list[int], index: int
) -> tuple[list[tuple[str, int, int]], int]:
    """Decoded characters (with original spans) of the %%nnn code at ``index``, and
    how many characters it used."""

    code = "".join(chars[index + 2 : index + 5])
    if len(code) < 3 or not all(_digit(c) for c in code):
        return [(_OPAQUE, starts[index], ends[index + 1])], 2
    if code in _NUMERIC_CODES:
        return [(_NUMERIC_CODES[code], starts[index], ends[index + 4])], 5
    if code == "140":
        for size in (1, 2, 3):
            close = index + 5 + size
            if "".join(chars[close : close + 5]) != "%%141":
                continue
            content = "".join(chars[index + 5 : close])
            after = _at_list(chars, close + 5)
            if content in ("0", "o", "O") and after in ("C", "F") and not _letter(_at_list(chars, close + 6)):
                return [("°", starts[index], ends[close + 4])], close + 5 - index
            if all(c in "0123456789+-" for c in content):
                return [
                    (
                        c.translate(_SUPERSCRIPTS),
                        starts[index] if k == 0 else starts[index + 5 + k],
                        ends[close + 4] if k == size - 1 else ends[index + 5 + k],
                    )
                    for k, c in enumerate(content)
                ], close + 5 - index
            break
    return [(_OPAQUE, starts[index], ends[index + 4])], 5


@functools.lru_cache(maxsize=1024)
def normalise(raw: str) -> Normalised:
    """The normalised form of ``raw`` with a map back to its characters."""

    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for index, ch in enumerate(str(raw)):
        if ch.isspace():
            out = "\n" if ch in _LINE_BREAKS else " "
        else:
            out = _fold(ch)
            if len(out) == 1 and chars and _category(out)[0] == "M":
                merged = unicodedata.normalize("NFC", chars[-1] + out)
                if len(merged) == 1:
                    chars[-1] = merged
                    ends[-1] = index + 1
                    continue
        for c in out:
            chars.append(c)
            starts.append(index)
            ends.append(index + 1)
    coded: list[tuple[str, int, int]] = []
    index = 0
    while index < len(chars):
        if chars[index] == "%" and _at_list(chars, index + 1) == "%":
            code = _at_list(chars, index + 2)
            if code.lower() in _ACAD_CODES:
                replacement = _ACAD_CODES[code.lower()]
                if replacement:
                    coded.append((replacement, starts[index], ends[index + 2]))
                index += 3
                continue
            if _digit(code):
                decoded, used = _numeric_code(chars, starts, ends, index)
                coded.extend(decoded)
                index += used
                continue
        coded.append((chars[index], starts[index], ends[index]))
        index += 1
    text: list[str] = []
    out_starts: list[int] = []
    out_ends: list[int] = []
    breaks: set[int] = set()
    pending: list = []
    for ch, start, end in coded:
        if ch in (" ", "\n"):
            if pending:
                pending[1] = end
                pending[2] = pending[2] or ch == "\n"
            else:
                pending = [start, end, ch == "\n"]
            continue
        if pending and text:
            if pending[2]:
                breaks.add(len(text))
            text.append(" ")
            out_starts.append(pending[0])
            out_ends.append(pending[1])
        pending = []
        text.append(ch)
        out_starts.append(start)
        out_ends.append(end)
    return Normalised("".join(text), array("l", out_starts), array("l", out_ends), frozenset(breaks))


def normalise_value(value: object) -> str:
    """Text as the value checks compare it (see the module docstring)."""

    return normalise(str(value)).text


def is_numeric_literal(value: object) -> bool:
    """A plain decimal with an optional sign: "120", "-0.050", "±0.000", "26.200"."""

    return isinstance(value, str) and bool(_NUMERIC_RE.fullmatch(normalise_value(value)))


# ---------------------------------------------------------------------------
# Qualifiers, units, signs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Qualifier:
    """A comparison operator or qualifier attached to a value ("≥", "不小于", "约", "以上")."""

    text: str
    kind: str  # ge | gt | le | lt | approx | ne: "the quantity is <kind> the value"
    side: str  # left | right


STACKED = "stacked"  # Qualifier.kind of two qualifiers in a row ("约≥25"): never a bound


def _left_qualifier(t: str, s: int, outer: bool = True) -> Qualifier | None:
    k = s - 1 if _at(t, s - 1) == " " else s
    if k <= 0:
        return None
    found: Qualifier | None = None
    two = t[k - 2 : k] if k >= 2 else ""
    if two in _CMP2:
        found = Qualifier(two, _CMP2[two], "left")
    elif t[k - 1] in _CMP:
        found = Qualifier(t[k - 1], _CMP[t[k - 1]], "left")
    elif _cjk(t[k - 1]):
        for word in _CMP_WORD_LIST:
            if t.endswith(word, 0, k):
                found = Qualifier(word, _CMP_WORDS[word], "left")
                break
    if found is not None and outer and _left_qualifier(t, k - len(found.text), False) is not None:
        return Qualifier(found.text, STACKED, "left")
    return found


def _negated_before(t: str, anchor: int) -> bool:
    """A negation in the clause (up to ``_CLAUSE`` characters, back to ，。；,;:：！？!?)
    that ends at ``anchor``."""

    k = anchor
    while k > 0 and anchor - k < _CLAUSE and t[k - 1] not in _CLAUSE_ENDS:
        k -= 1
    clause = t[k:anchor]
    return any(ch in _NEGATION_CHARS for ch in clause) or any(word in clause for word in _NEGATION_WORDS)


def _unnegated(t: str, start: int, qualifier: Qualifier | None) -> Qualifier | None:
    """``qualifier`` of the value starting at ``start``, ``STACKED`` when a negation the
    operator word did not take in comes before it."""

    if qualifier is None or qualifier.kind == STACKED:
        return qualifier
    anchor = start
    if qualifier.side == "left":
        anchor = (start - 1 if _at(t, start - 1) == " " else start) - len(qualifier.text)
    if _negated_before(t, anchor):
        return Qualifier(qualifier.text, STACKED, qualifier.side)
    return qualifier


def _right_qualifier(t: str, a: int, outer: bool = True) -> Qualifier | None:
    k = a + 1 if _at(t, a) == " " else a
    if k >= len(t):
        return None
    found: Qualifier | None = None
    two = t[k : k + 2]
    if two in _RIGHT_CMP2:
        found = Qualifier(two, _RIGHT_CMP2[two], "right")
    elif t[k] in _RIGHT_CMP:
        found = Qualifier(t[k], _RIGHT_CMP[t[k]], "right")
    elif _cjk(t[k]):
        for word in _RIGHT_WORD_LIST:
            if t.startswith(word, k):
                found = Qualifier(word, _RIGHT_WORDS[word], "right")
                break
    if found is not None and outer and _right_qualifier(t, k + len(found.text), False) is not None:
        return Qualifier(found.text, STACKED, "right")
    return found


def _unit_at(t: str, i: int) -> int:
    """End of the unit starting at ``i`` (any case, not followed by a letter), or -1."""

    low = t[i : i + 3].lower()
    for unit in _UNITS:
        if low.startswith(unit):
            end = i + len(unit)
            if not _letter(_at(t, end)):
                return end
    if t.startswith("N", i) and not _letter(_at(t, i + 1)):
        return i + 1
    return -1


def _exponent_end(t: str, a: int) -> int:
    ch = _at(t, a)
    if ch in ("²", "³"):
        return a + 1
    if ch in ("2", "3") and not _digit(_at(t, a + 1)) and _at(t, a + 1) != ".":
        return a + 1
    return a


def _unit_tail(t: str, a: int) -> int:
    """Skip an exponent and a compound tail after a unit: m², m3, kN/m, kN·m, kg/m³."""

    a = _exponent_end(t, a)
    if _at(t, a) in ("/", "·") and _letter(_at(t, a + 1)):
        a += 1
        while _letter(_at(t, a)):
            a += 1
        a = _exponent_end(t, a)
    return a


def _cjk_unit_end(t: str, i: int) -> int:
    for unit in _CJK_UNITS:
        if t.startswith(unit, i):
            return i + len(unit)
    return -1


def _standalone_h(t: str, j: int) -> bool:
    return _at(t, j) in ("H", "h") and not (_alnum(_at(t, j - 1)) or _at(t, j - 1) in (".", "_", "-"))


def _unit_before(t: str, i: int) -> bool:
    return bool(_UNIT_TAIL_RE.search(t, max(0, i - 6), i))


def _spaced_unit_end(t: str, i: int) -> int:
    """End of a unit written at ``i``, after one space ("4.150 m", "60 °C", "15 %"), or -1
    (also for a letter unit followed by a digit: "N4" is a mark)."""

    ch = _at(t, i)
    if _letter(ch):
        unit = _unit_at(t, i)
        end = _unit_tail(t, unit) if unit > 0 else -1
        return -1 if end < 0 or _digit(_at(t, end)) else end
    if ch in _SYMBOL_UNITS:
        end = i + 1
        if ch == "°" and _at(t, end) in ("C", "F") and not _letter(_at(t, end + 1)):
            end += 1
        return end
    return _cjk_unit_end(t, i)


def _sign_role(t: str, i: int) -> str:
    """Role of the '-' or '+' at ``t[i]``: sign, range separator, name joiner or ambiguous.

    A sign only at the start, after a sign introducer, a comparator or a range
    separator, after a standalone H/h, or after 标高/高程/高差 (optionally with
    均为/为/是/约/':'). After a number (or a number with its unit) it separates a
    range; so it does after an elevation word that labels a number ("4.450标高-8.950").
    After a letter it joins a name ("KZ-1"). After any other CJK character it is
    ambiguous; after a component or storey word ("基础顶-8.400") a range is possible.
    """

    if i == 0:
        return _SIGN
    before = t[max(0, i - 12) : i]
    p = t[i - 1]
    if _LABELED_TAIL_RE.search(before):
        return _SEP
    if _ELEVATION_TAIL_RE.search(before):
        return _SIGN
    if p == " ":
        q = _at(t, i - 2)
        if _at(t, i + 1) == " ":
            if _digit(q) or q in _CLOSE or q in _SYMBOL_UNITS or _unit_before(t, i - 1):
                return _SEP
            if _cjk(q):
                return _COMPONENT if _COMPONENT_TAIL_RE.search(before) else _AMBIG
            return _AMBIG
        if _standalone_h(t, i - 2):
            return _SIGN
        if q in _SIGN_INTRO or q in _CMP or q in ("~", "至", "到"):
            return _SIGN
        if _cjk(q):
            return _COMPONENT if _COMPONENT_TAIL_RE.search(before) else _AMBIG
        return _AMBIG
    if p in _SIGN_INTRO or p in _CMP or p in ("~", "至", "到"):
        return _SIGN
    if _standalone_h(t, i - 1):
        return _SIGN
    if _digit(p) or p in _CLOSE or p in _SYMBOL_UNITS:
        return _SEP
    if _letter(p):
        return _SEP if _unit_before(t, i) else _JOIN
    if _cjk(p):
        return _COMPONENT if _COMPONENT_TAIL_RE.search(before) else _AMBIG
    return _AMBIG


# ---------------------------------------------------------------------------
# Range partners
# ---------------------------------------------------------------------------


def _number_start(t: str, end: int) -> int:
    start = end
    while (
        start > max(0, end - _RUN)
        and (_digit(t[start - 1]) or (t[start - 1] == "." and _digit(_at(t, start - 2))))
    ):
        start -= 1
    return start


def _number_end(t: str, start: int) -> int:
    end = start
    while (
        end < min(len(t), start + _RUN)
        and (_digit(t[end]) or (t[end] == "." and _digit(_at(t, end + 1))))
    ):
        end += 1
    return end


def _partner_start_ok(t: str, start: int) -> bool:
    """The number starting at ``start`` stands alone on its left (not a code, date or chain)."""

    p = _at(t, start - 1)
    if not p:
        return True
    if p in ("-", "+"):
        if _sign_role(t, start - 1) != _SIGN:
            return False
        q = start - 2
        if _at(t, q) == " ":
            q -= 1
        return _at(t, q) not in _RANGE_SEPARATORS or _target_to(t, q)
    if p == "±":
        return not _alnum(_at(t, start - 2))
    if _alnum(p) or _glue(p) or p in (".", ",", "%", ":"):
        return False
    if p == " ":
        q = _at(t, start - 2)
        return not (
            _alnum(q) or _glue(q) or q in (".", ",", "%")
            or (q in _RANGE_SEPARATORS and not _target_to(t, start - 2))
        )
    return p not in _RANGE_SEPARATORS or _target_to(t, start - 1)


def _partner_qualified_left(t: str, start: int) -> bool:
    """The number starting at ``start``, the lower end of a range, has a comparator or
    qualifier on its left ("约15~20mm", "约为15%-20%"): it bounds the whole range."""

    if _at(t, start - 1) in ("-", "+", "±"):
        start -= 1
    return _left_qualifier(t, start) is not None


def _partner_qualified_right(t: str, end: int) -> bool:
    """The number ending at ``end``, the upper end of a range, has a comparator or
    qualifier after it and its unit ("15~20mm左右"): it bounds the whole range."""

    ch = _at(t, end)
    after = end
    if _letter(ch):
        unit = _unit_at(t, end)
        after = _unit_tail(t, unit) if unit > 0 else end
    elif ch in _SYMBOL_UNITS:
        after = end + 1
        if ch == "°" and _at(t, after) in ("C", "F") and not _letter(_at(t, after + 1)):
            after += 1
    elif _cjk_unit_end(t, end) > 0:
        after = _cjk_unit_end(t, end)
    elif ch == " " and _spaced_unit_end(t, end + 1) > 0:
        after = _spaced_unit_end(t, end + 1)
    return _right_qualifier(t, after) is not None


def _partner_end_ok(t: str, end: int) -> bool:
    """The number ending at ``end`` stands alone on its right (unit allowed, no chain or axis)."""

    ch = _at(t, end)
    if not ch:
        return True
    if _digit(ch) or _numlike(ch) or _glue(ch):
        return False
    if ch in (".", ",", ":") and _digit(_at(t, end + 1)):
        return False
    if ch == "%" and _at(t, end + 1) == "%":
        return False
    after = end
    if _letter(ch):
        unit = _unit_at(t, end)
        if unit < 0:
            return False
        after = _unit_tail(t, unit)
    elif ch in _SYMBOL_UNITS:
        after = end + 1
    elif _cjk_unit_end(t, end) > 0:
        after = _cjk_unit_end(t, end)
    elif ch == " " and _spaced_unit_end(t, end + 1) > 0:
        after = _spaced_unit_end(t, end + 1)
    spaced = _at(t, after) == " "
    nxt = _at(t, after + 1) if spaced else _at(t, after)
    if nxt in _RANGE_SEPARATORS or nxt == "轴" or (nxt == "号" and "轴" in t[after : after + 3]):
        return False
    if spaced and _digit(nxt):
        return False
    return not (after > end and _alnum(_at(t, after)))


def _target_to(t: str, i: int) -> bool:
    """``t[i]`` is a 至/到 that names a target: it follows a verb of change (``_TARGET_TO_RE``)."""

    return _at(t, i) in ("至", "到") and bool(_TARGET_TO_RE.search(t, max(0, i - 2), i))


def _to_left(t: str, i: int) -> str:
    """Edge of a value written after the '~'/至/到 at ``t[i]``: ``bad`` after a target 至."""

    return BAD if _target_to(t, i) else _separator_left(t, i)


def _ranged_elevation(t: str, s: int, back: int) -> str | None:
    """``range`` after 至标高 ("基础顶面至标高7.750"), ``bad`` when that 至 is a target
    ("降水至设计高程"), None without the phrase."""

    match = _RANGED_ELEVATION_RE.search(t, max(0, s - back), s)
    if match is None:
        return None
    return BAD if _target_to(t, match.start()) else RANGE


def _separator_left(t: str, i: int) -> str:
    """Edge of a value written after the range separator at ``t[i]``."""

    j = i - 1
    if _at(t, j) == " ":
        j -= 1
    ch = _at(t, j)
    if not ch:
        return BAD
    if ch in _CLOSE or _cjk(ch):
        return RANGE
    end = j + 1
    if _letter(ch) or ch in _SYMBOL_UNITS:
        match = _UNIT_TAIL_RE.search(t, max(0, j - 5), j + 1)
        if match is None:
            return BAD
        end = match.start() + 1
    elif not _digit(ch):
        return BAD
    start = _number_start(t, end)
    if not _partner_start_ok(t, start):
        return BAD
    return QUALIFIED if _partner_qualified_left(t, start) else RANGE


def _separator_right(t: str, i: int) -> str:
    """Edge of a value written before the range separator at ``t[i]``."""

    j = i + 1
    if _at(t, j) == " ":
        j += 1
    if _at(t, j) in _OPEN:
        j += 1
    if _at(t, j) in ("-", "+", "±"):
        j += 1
    ch = _at(t, j)
    if _digit(ch):
        end = _number_end(t, j)
        if not _partner_end_ok(t, end):
            return BAD
        return QUALIFIED if _partner_qualified_right(t, end) else RANGE
    return RANGE if _cjk(ch) else BAD


def _bracket_left(t: str, i: int) -> str:
    """Edge of a value written right after the opening bracket at ``t[i]``."""

    p = _at(t, i - 1)
    if _alnum(p) or _glue(p) or p in (".", "%"):
        return BAD
    j = i - 1
    if _at(t, j) == " ":
        j -= 1
    if _at(t, j) in _RANGE_SEPARATORS:
        k = j - 1
        if _at(t, k) == " ":
            k -= 1
        return RANGE if k >= 0 and not _target_to(t, j) else BAD
    return CLEAN


def _same_partner(t: str, start: int, end: int) -> bool:
    """"4-4", "1~1": the other end of the range is the same number (a section mark)."""

    digits = t[start:end].lstrip("-+±")
    j = end
    if _at(t, j) == " ":
        j += 1
    if _at(t, j) in _RANGE_SEPARATORS:
        j += 1
        if _at(t, j) == " ":
            j += 1
        if t[j : _number_end(t, j)] == digits:
            return True
    j = start
    if _at(t, j - 1) == " ":
        j -= 1
    if _at(t, j - 1) in _RANGE_SEPARATORS:
        j -= 1
        if _at(t, j - 1) == " ":
            j -= 1
        if t[_number_start(t, j) : j] == digits:
            return True
    return False


def _before_cjk_word(t: str, s: int) -> str | None:
    """"第3层~第5层": the edge when a short CJK word (1–3 characters, not 至 到 轴)
    before the value follows '~', 至 or 到; None otherwise."""

    k = s
    while k > s - 3 and _cjk(_at(t, k - 1)) and t[k - 1] not in ("至", "到", "轴"):
        k -= 1
    if k == s or _at(t, k - 1) not in ("~", "至", "到"):
        return None
    return _to_left(t, k - 1)


def _after_cjk_word(t: str, i: int) -> str | None:
    """"120厚~150厚": the edge when a short CJK word (1–3 characters, not 至 到 轴)
    after the value is followed by '~', 至, 到 or '-' and a digit; None otherwise."""

    k = i
    while k < i + 3 and _cjk(_at(t, k)) and t[k] not in ("至", "到", "轴"):
        k += 1
    if k == i:
        return None
    ch = _at(t, k)
    if _target_to(t, k):
        return BAD
    if ch in ("~", "至", "到") or (ch == "-" and _digit(_at(t, k + 1))):
        return _separator_right(t, k)
    return None


def _after_dash(t: str, i: int) -> str:
    role = _sign_role(t, i)
    if role == _SEP:
        return _separator_left(t, i)
    return AMBIGUOUS if role == _COMPONENT else BAD


# ---------------------------------------------------------------------------
# Edges
# ---------------------------------------------------------------------------


def _mark_ends_at(t: str, end: int) -> bool:
    """The token ending at ``end`` mixes letters and digits ("GDL1", "KZ-1")."""

    start = end
    while start > max(0, end - _RUN) and (_alnum(t[start - 1]) or t[start - 1] == "-"):
        start -= 1
    token = t[start:end]
    return any(_letter(ch) for ch in token) and any(_digit(ch) for ch in token)


def _thousands_left(t: str, s: int) -> bool:
    """"1 200": 1–3 digits, one space, exactly three digits."""

    end = s - 1
    start = _digit_run_start(t, end)
    if not 1 <= end - start <= 3 or _at(t, start - 1) in (".", ",") or _alnum(_at(t, start - 1)):
        return False
    return _digit_run_end(t, s) - s == 3


def _thousands_right(t: str, e: int, c: int) -> bool:
    if _digit_run_end(t, c) - c != 3:
        return False
    start = _digit_run_start(t, e)
    return 1 <= e - start <= 3 and not (_at(t, start - 1) in (".", ",") or _alnum(_at(t, start - 1)))


def _digit_run_start(t: str, end: int) -> int:
    start = end
    while start > max(0, end - _RUN) and _digit(t[start - 1]):
        start -= 1
    return start


def _digit_run_end(t: str, start: int) -> int:
    end = start
    while end < min(len(t), start + _RUN) and _digit(t[end]):
        end += 1
    return end


def _spaced_slash_list(t: str, slash: int) -> bool:
    """A " / " at ``slash`` between two words that start with a letter ("C30 / P8"):
    a list separator, not glue ("100 / 200" stays glue)."""

    if _at(t, slash) != "/" or _at(t, slash - 1) != " " or _at(t, slash + 1) != " ":
        return False
    start = slash - 1
    while start > 0 and t[start - 1] != " ":
        start -= 1
    return start < slash - 1 and _letter(t[start]) and _letter(_at(t, slash + 2))


def _listed_after(t: str, s: int) -> bool:
    return _letter(_at(t, s)) and _spaced_slash_list(t, s - 2)


def _signed_left(t: str, s: int) -> tuple[str, Qualifier | None]:
    if _sign_role(t, s) != _SIGN:
        return BAD, None
    if s == 0:
        return CLEAN, None
    qualifier = _left_qualifier(t, s)
    if qualifier is not None:
        return QUALIFIED, qualifier
    j = s - 1
    if t[j] == " ":
        j -= 1
    p = _at(t, j)
    if p in ("~", "至", "到"):
        return _to_left(t, j), None
    if p in _OPEN:
        return _bracket_left(t, j), None
    return _ranged_elevation(t, s, 13) or CLEAN, None


def _plusminus_left(t: str, s: int) -> tuple[str, Qualifier | None]:
    qualifier = _left_qualifier(t, s)
    if qualifier is not None:
        return QUALIFIED, qualifier
    j = s - 1
    p = t[j]
    if p == " ":
        j -= 1
        p = _at(t, j)
    elif (_alnum(p) and not _standalone_h(t, j)) or _glue(p) or p in (".", ",", "%"):
        return BAD, None
    if p in _RANGE_SEPARATORS:
        return _to_left(t, j), None
    if p in _OPEN:
        return _bracket_left(t, j), None
    return CLEAN, None


def _number_left(t: str, s: int, breaks: frozenset[int]) -> tuple[str, Qualifier | None]:
    qualifier = _left_qualifier(t, s)
    if qualifier is not None:
        return QUALIFIED, qualifier
    p = t[s - 1]
    if p == " ":
        return _spaced_number_left(t, s, breaks), None
    if _alnum(p) or _glue(p) or p in (".", "%"):
        return BAD, None
    if p == ",":
        return (BAD if _alnum(_at(t, s - 2)) else CLEAN), None
    if p == "、":
        return (BAD if _mark_ends_at(t, s - 1) else CLEAN), None
    if p == ":" and _digit(_at(t, s - 2)):
        return BAD, None
    if p == "-":
        return _after_dash(t, s - 1), None
    if p in ("~", "至", "到"):
        return _to_left(t, s - 1), None
    if p in _OPEN:
        return _bracket_left(t, s - 1), None
    return _ranged_elevation(t, s, 12) or _before_cjk_word(t, s) or CLEAN, None


def _spaced_number_left(t: str, s: int, breaks: frozenset[int]) -> str:
    q = _at(t, s - 2)
    line_break = (s - 1) in breaks
    if _digit(q):
        return BAD if line_break or _thousands_left(t, s) else CLEAN
    if q == ".":
        return BAD if _digit(_at(t, s - 3)) else CLEAN
    if q in (",", "、"):
        if q == "," and line_break and _digit(_at(t, s - 3)):
            return BAD
        return BAD if _mark_ends_at(t, s - 2) else CLEAN
    if _letter(q) or _glue(q) or _numlike(q) or q == "%":
        return BAD
    if q == "-":
        return _after_dash(t, s - 2)
    if q in ("~", "至", "到"):
        return _to_left(t, s - 2)
    if q in _OPEN:
        return _bracket_left(t, s - 2)
    return _ranged_elevation(t, s, 13) or CLEAN


def _grade_note(t: str, s: int) -> bool:
    """The word at ``s`` is a bracketed note right after a concrete grade ("P8" in
    "C30(P8)"): the grade before the '(' is a whole word (C or LC and two digits, nothing
    alphanumeric before it) and only letters and digits stand between ``s`` and the ')'.
    A note glued to anything else stays a fragment ("P50" in "2019(P50)")."""

    return (
        _at(t, s - 1) == "("
        and bool(_GRADE_BEFORE_NOTE_RE.search(t, 0, s - 1))
        and bool(_NOTE_BODY_RE.match(t, s))
    )


def _word_left(t: str, s: int) -> tuple[str, Qualifier | None]:
    qualifier = _left_qualifier(t, s)
    if qualifier is not None:
        return QUALIFIED, qualifier
    p = t[s - 1]
    if _alnum(p) or _glue(p) or p in (".", "%"):
        return BAD, None
    if p in _OPEN and (_alnum(_at(t, s - 2)) or _glue(_at(t, s - 2))) and not _grade_note(t, s):
        return BAD, None
    if p == "-":
        return (RANGE if _sign_role(t, s - 1) == _SEP else BAD), None
    if p in ("~", "至", "到"):
        return (BAD if _target_to(t, s - 1) else RANGE), None
    if p == " ":
        q = _at(t, s - 2)
        if q == "/" and _listed_after(t, s):
            return CLEAN, None
        if _glue(q) or q == "%" or (_digit(q) and (t[s] in _REBAR_SIGNS or _spaced_unit_end(t, s) > 0)):
            return BAD, None
        if q in _RANGE_SEPARATORS:
            return (BAD if _target_to(t, s - 2) else RANGE), None
    return _before_cjk_word(t, s) or CLEAN, None


def _other_left(t: str, s: int) -> tuple[str, Qualifier | None]:
    """Left edge of a value that starts with CJK or punctuation."""

    qualifier = _left_qualifier(t, s)
    if qualifier is not None:
        return QUALIFIED, qualifier
    p = t[s - 1]
    if p in ("%", _OPAQUE):
        return BAD, None
    if p == " ":
        p = _at(t, s - 2)
    elif not _cjk(t[s]) and (_alnum(p) or _glue(p)):
        return BAD, None
    if p in _RANGE_SEPARATORS:
        return RANGE, None
    return _before_cjk_word(t, s) or CLEAN, None


def _left_edge(t: str, s: int, first: str, breaks: frozenset[int]) -> tuple[str, Qualifier | None]:
    if first in ("-", "+"):
        return _signed_left(t, s)
    if s == 0:
        return CLEAN, None
    if first == "±":
        return _plusminus_left(t, s)
    if _digit(first) or first == ".":
        return _number_left(t, s, breaks)
    if _letter(first) or _glue(first) or _numlike(first):
        return _word_left(t, s)
    return _other_left(t, s)


def _qualified_letters(t: str, c: int) -> bool:
    """The letters starting at ``c`` are followed by a qualifier ("d以上" in "35 d以上"): they
    belong to the number before them as a unit the grammar does not know (35d is 35 bar
    diameters), and the qualifier bounds that quantity, not the bare number."""

    k = c
    while k < min(len(t), c + _RUN) and _letter(t[k]):
        k += 1
    return _right_qualifier(t, k) is not None


def _after_number(t: str, e: int, a: int, breaks: frozenset[int]) -> tuple[str, Qualifier | None]:
    if a > e and _alnum(_at(t, a)):
        return BAD, None
    qualifier = _right_qualifier(t, a)
    if qualifier is not None:
        return QUALIFIED, qualifier
    b = a
    for word in _ELEVATION_WORDS:
        if t.startswith(word, b):
            b += len(word)
            break
    spaced = _at(t, b) == " "
    c = b + 1 if spaced else b
    ch = _at(t, c)
    if not ch:
        return CLEAN, None
    if spaced and _spaced_slash_list(t, c):
        return CLEAN, None
    if _glue(ch) or (spaced and (ch in (".", ",") or ch in _REBAR_SIGNS)):
        return BAD, None
    if spaced and _letter(ch) and _qualified_letters(t, c):
        return BAD, None
    if ch == "-":
        if spaced and _at(t, c + 1) != " ":
            return BAD, None
        return _separator_right(t, c), None
    if ch in ("~", "至", "到"):
        return _separator_right(t, c), None
    if ch in _CLOSE:
        d = c + 1
        if _at(t, d) == " ":
            d += 1
        if _at(t, d) in _RANGE_SEPARATORS:
            return _separator_right(t, d), None
        return CLEAN, None
    if ch in _OPEN and not spaced:
        close = next((k for k in range(c + 1, min(len(t), c + 12)) if t[k] in _CLOSE), -1)
        after = _at(t, close + 1) if close > 0 else ""
        if _alnum(after) or _glue(after):
            return BAD, None
    if ch == "轴" or (ch == "号" and _at(t, c + 1) == "轴"):
        return BAD, None
    if spaced and _digit(ch):
        return (BAD if b in breaks or _thousands_right(t, e, c) else CLEAN), None
    return _after_cjk_word(t, c) or CLEAN, None


def _number_right(t: str, e: int, breaks: frozenset[int]) -> tuple[str, Qualifier | None]:
    n = _at(t, e)
    if not n:
        return CLEAN, None
    if _digit(n) or _numlike(n):
        return BAD, None
    if n in (".", ","):
        nxt = _at(t, e + 1)
        if _digit(nxt) or _numlike(nxt):
            return BAD, None
        if nxt == " " and _digit(_at(t, e + 2)) and (n == "." or (e + 1) in breaks):
            return BAD, None
        return CLEAN, None
    if n == ":" and _digit(_at(t, e + 1)):
        return BAD, None
    if n == "%" and _at(t, e + 1) == "%":
        return BAD, None
    if _glue(n):
        return BAD, None
    a = e
    if _letter(n):
        unit = _unit_at(t, e)
        if unit < 0:
            return BAD, None
        a = _unit_tail(t, unit)
    elif n in _SYMBOL_UNITS:
        a = e + 1
        if n == "°" and _at(t, a) in ("C", "F") and not _letter(_at(t, a + 1)):
            a += 1
    elif _cjk_unit_end(t, e) > 0:
        a = _cjk_unit_end(t, e)
    elif n == " " and _spaced_unit_end(t, e + 1) > 0:
        a = _spaced_unit_end(t, e + 1)
    return _after_number(t, e, a, breaks)


def _word_right(t: str, e: int) -> tuple[str, Qualifier | None]:
    n = _at(t, e)
    if not n:
        return CLEAN, None
    if _alnum(n) or _glue(n) or n == "-" or n in _SYMBOL_UNITS:
        return BAD, None
    if n in ("~", "至", "到"):
        return RANGE, None
    if n == "." and _alnum(_at(t, e + 1)):
        return BAD, None
    if n in _CLOSE:
        d = e + 2 if _at(t, e + 1) == " " else e + 1
        if _at(t, d) in _RANGE_SEPARATORS:
            return RANGE, None
    qualifier = _right_qualifier(t, e)
    if qualifier is not None:
        return QUALIFIED, qualifier
    if n == " ":
        n2 = _at(t, e + 1)
        if _spaced_slash_list(t, e + 1):
            return CLEAN, None
        if _glue(n2):
            return BAD, None
        if n2 in _RANGE_SEPARATORS:
            return RANGE, None
    return _after_cjk_word(t, e) or CLEAN, None


def _other_right(t: str, e: int) -> tuple[str, Qualifier | None]:
    """Right edge of a value that ends with CJK or punctuation."""

    n = _at(t, e)
    if not n:
        return CLEAN, None
    if n in ("%", _OPAQUE) or (not _cjk(t[e - 1]) and (_alnum(n) or _glue(n))):
        return BAD, None
    qualifier = _right_qualifier(t, e)
    if qualifier is not None:
        return QUALIFIED, qualifier
    if n == " ":
        n = _at(t, e + 1)
    if n in _RANGE_SEPARATORS:
        return RANGE, None
    return _after_cjk_word(t, e) or CLEAN, None


def _right_edge(t: str, e: int, last: str, breaks: frozenset[int]) -> tuple[str, Qualifier | None]:
    if _digit(last):
        return _number_right(t, e, breaks)
    if last == ".":
        n = _at(t, e)
        return (BAD if _digit(n) or _numlike(n) else CLEAN), None
    if _letter(last) or _glue(last) or _numlike(last):
        return _word_right(t, e)
    return _other_right(t, e)


# ---------------------------------------------------------------------------
# Matches
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ValueMatch:
    """One occurrence of a value: which text, where in the original text, its edges."""

    text_index: int
    start: int  # offsets into the original (not normalised) text
    end: int
    left: str
    right: str
    qualifier: Qualifier | None = None

    @property
    def edges(self) -> tuple[str, str]:
        return self.left, self.right


def as_texts(texts: str | Iterable[str]) -> tuple[str, ...]:
    """One string or an iterable of strings as a tuple of strings (others are skipped)."""

    if isinstance(texts, str):
        return (texts,)
    return tuple(text for text in texts if isinstance(text, str))


def too_long(texts: str | Iterable[str]) -> bool:
    """Some text is longer than ``MAX_EVIDENCE_CHARS`` (the value checks refuse to search it)."""

    return any(len(text) > MAX_EVIDENCE_CHARS for text in as_texts(texts))


def _searchable(texts: str | Iterable[str]) -> tuple[str, ...]:
    found = as_texts(texts)
    for text in found:
        if len(text) > MAX_EVIDENCE_CHARS:
            raise ValueError(
                f"a text of {len(text)} characters is longer than MAX_EVIDENCE_CHARS "
                f"({MAX_EVIDENCE_CHARS}); split it into evidence items"
            )
    return found


def _balanced(text: str) -> bool:
    expected: list[str] = []
    for ch in text:
        if ch in _OPEN:
            expected.append(_PAIRS[ch])
        elif ch in _CLOSE and (not expected or expected.pop() != ch):
            return False
    return not expected


def _needle(value: object, single_char: bool) -> str | None:
    """The normalised value, or None for a value that is never matched: empty, too
    long, a lone non-digit (unless ``single_char``), U+FFFD inside, unbalanced
    brackets ("WKL12(2"), or glue at either end ("/4", "Φ8@", "+d"; a '+' or '±'
    before a digit is a sign)."""

    if not isinstance(value, str):
        return None
    needle = normalise_value(value)
    if not needle or len(needle) > MAX_VALUE_CHARS:
        return None
    if len(needle) == 1 and not single_char and not _digit(needle):
        return None
    if _OPAQUE in needle or not _balanced(needle):
        return None
    signed = needle[0] in ("+", "±") and (_digit(_at(needle, 1)) or _at(needle, 1) == ".")
    if (_glue(needle[0]) and not signed) or _glue(needle[-1]):
        return None
    return needle


def _occurrences(needle: str, text: str) -> Iterator[int]:
    start = text.find(needle)
    while start != -1:
        yield start
        start = text.find(needle, start + 1)


def value_matches(
    value: object, texts: str | Iterable[str], *, single_char: bool = False
) -> list[ValueMatch]:
    """Every occurrence of ``normalise_value(value)`` in the normalised texts, with its edges.

    p = character before the occurrence, n = character after; "letter" is any
    Unicode letter except CJK, kana and hangul (the %%134–%%139 glyphs count);
    glue = ``@ ± × * / # + ^ \\ _ ÷ ·``, U+FFFD, combining marks and every
    other symbol (math, currency, box drawing: "∓", "¥", "│") except '~', '=',
    '°' and the comparators, but a " / " between two words that start with a
    letter is a list separator ("C30 / P8"); range separator = '-', '~', 至,
    到 (all dash and tilde look-alikes are '-' and '~' after normalisation),
    except a 至/到 after a verb of change (增至, 降至, 降水至, 截至 …): there
    the edge is ``bad``.

    Left edge, by the value's first character:

    * a digit or '.': ``bad`` when p is a digit, any other number, a letter,
      glue, '.', '%' (AutoCAD numeric code), ',' after a letter or digit
      ("1,200", "GDL1，2"), '、' after a mark, ':' after a digit (ratio), or a
      single space after a digit across a line break or in "1 200", after
      '.'/a split decimal ("26.\\n200"), after a letter or glue ("C 30",
      "Φ8@ 200"); ``qualified`` when a comparator or qualifier is attached
      (≥ ≤ > < ≮ ≯ >= <= 不小于 不大于 不少于 不超过 不低于 大于 小于 超过 至少
      最大 约 …, one space allowed); after a '-' that is a sign: ``bad``; after a
      '-' that separates a range, or after '~', 至, 到: ``range`` when the other
      end is a number that stands alone (not "GB50010-2010", "JGJ 3-2010",
      "2026-11-10", "02-20\\n19") or CJK text, else ``bad``; after a '-' that follows a
      component or storey word (基础顶, 屋面, 层 …): ``ambiguous``; after any
      other ambiguous '-' ("详图-1", "降板-0.100"): ``bad``; after '(' next to a
      range separator ("基础顶面 - (-0.050)"): ``range``; after '(' glued to a
      word ("C8@200(2)"): ``bad``; after an elevation phrase preceded by 至/到/~
      ("基础顶面至标高7.750") or a CJK word of up to three characters preceded
      by 至/到/~ ("第3层~第5层"): ``range``; otherwise ``clean``.
    * '-' or '+': the character must be a sign in the text (see
      ``_sign_role``), else ``bad``; a sign after a range separator, after
      至标高, or inside a bracket next to a range separator is ``range``; a
      comparator or qualifier before it makes it ``qualified``.
    * '±': ``bad`` after a letter, digit, glue, '.', ',' or '%'.
    * a letter, glue or other number: ``bad`` after a letter, digit, glue, '.'
      or '%', after an opening bracket glued to a word ("P50" in "2019(P50)"),
      or when it is the unit of a number one space before ("KN" in "1.0 KN");
      ``range`` after a range separator; ``qualified`` after a comparator ("≥C30").
    * a CJK character or punctuation: see the last item below.

    Right edge, by the value's last character:

    * a digit: ``bad`` before a digit or other number, before '.'/',' followed
      by a digit (also across one space for '.', across a line break for ','),
      before ':' and a digit, before "%%", glue, or a letter that does not
      start a unit (mm cm dm km m t kN N kPa MPa GPa Pa kg, any case except N,
      not followed by a letter; m², m3, kN/m and °C continue the unit; a unit
      after one space counts too: "4.150 m至…", "60 ℃~70 ℃"). After
      the number and its unit: ``qualified`` before a comparator or 以上 以下 以内
      左右 …; ``range`` before a range separator (also after 标高/高程/高差, a
      closing bracket, one space or a CJK word of up to three characters:
      "120厚~150厚") when the other end stands alone, ``bad``
      when it does not ("1-A", "2026-11-10", "1-2轴") or when a space separates
      the number from a '-' attached to the next one ("22.500 -23.000");
      ``bad`` before 轴 or 号轴, before glue (also after the unit: "200mm+50mm"),
      before a bracket whose closing bracket is followed by a letter, digit or
      glue ("2(-2)/3"), before one space and three digits ("1 200"), a '.',
      ',', glue or Φ after one space, or a digit on the next line; otherwise
      ``clean``.
    * '.': ``bad`` before a digit.
    * a letter, glue or other number: ``bad`` before a letter, digit, glue, '-'
      ("KZ" in "KZ-1") or a symbol unit ('%', '°'); ``range`` before '~', 至, 到,
      or a closing bracket and a range separator ("(-0.050mm) - 7.750mm");
      ``qualified`` before 以上…

    A first or last character that is CJK or punctuation: ``qualified`` next
    to a qualifier; ``bad`` next to '%' or U+FFFD; punctuation is ``bad`` next
    to a letter, digit or glue ("(2)" in "C8@200(2)"); a value with digits
    ("120米") is ``range`` next to a range separator; otherwise ``clean``. CJK
    words have no boundaries, so a CJK value can be part of a longer word
    ("顶面" in "基础顶面").

    Both edges ``range`` (a middle term of "a~b~c") is ``bad``; so is a range
    whose other end is the same number ("4-4", a section mark). A numeric
    value inside an axis expression ("1、2号轴", "9-10轴") is ``bad``.

    A qualifier is ``stacked`` (never a bound) when the clause before the
    operator (before the value, for an operator on the right) holds a negation
    the operator word did not take in: "严禁混凝土温度低于5℃", "不得在5℃以下".

    Never matched (``_needle``): an empty value, a lone non-digit, a value
    with U+FFFD (an unreadable AutoCAD code), unbalanced brackets ("WKL12(2")
    or glue at either end ("/4"). ValueError for a text longer than
    ``MAX_EVIDENCE_CHARS``.
    """

    texts = _searchable(texts)
    needle = _needle(value, single_char)
    found: list[ValueMatch] = []
    if needle is None:
        return found
    numeric = bool(_NUMERIC_RE.fullmatch(needle))
    worded = not any(_digit(ch) for ch in needle)
    for index, raw in enumerate(texts):
        view = normalise(raw)
        spans = _axis_spans(view.text) if numeric else ()
        for start in _occurrences(needle, view.text):
            end = start + len(needle)
            left, left_qualifier = _left_edge(view.text, start, needle[0], view.breaks)
            right, right_qualifier = _right_edge(view.text, end, needle[-1], view.breaks)
            if worded:
                left = CLEAN if left == RANGE and _cjk(needle[0]) else left
                right = CLEAN if right == RANGE and _cjk(needle[-1]) else right
            if left in (RANGE, AMBIGUOUS) and right == RANGE:
                left = right = BAD
            if RANGE in (left, right) and numeric and _same_partner(view.text, start, end):
                left = right = BAD
            if any(start < span_end and span_start < end for span_start, span_end in spans):
                left = right = BAD
            original_start, original_end = view.original_span(start, end)
            found.append(
                ValueMatch(
                    index,
                    original_start,
                    original_end,
                    left,
                    right,
                    _unnegated(view.text, start, left_qualifier or right_qualifier),
                )
            )
    return found


def utf16_span(text: str, start: int, end: int) -> tuple[int, int]:
    """[start, end) given in Python code points (``ValueMatch``, ``value_span``) as UTF-16
    code-unit offsets, what a JavaScript overlay indexes: a character outside the BMP
    ("😀", "𠀀") counts twice."""

    before = sum(2 if ord(ch) > 0xFFFF else 1 for ch in text[:start])
    return before, before + sum(2 if ord(ch) > 0xFFFF else 1 for ch in text[start:end])


def find_verbatim(
    value: object, texts: str | Iterable[str], *, single_char: bool = False
) -> ValueMatch | None:
    """The first occurrence with two ``clean`` edges, or None."""

    for match in value_matches(value, texts, single_char=single_char):
        if match.edges == (CLEAN, CLEAN):
            return match
    return None


def find_number(value: object, texts: str | Iterable[str]) -> ValueMatch | None:
    """``find_verbatim`` for a numeric literal (``is_numeric_literal``)."""

    return find_verbatim(value, texts) if is_numeric_literal(value) else None


def find_range_endpoint(value: object, texts: str | Iterable[str]) -> ValueMatch | None:
    """A numeric literal written as one end of a range: one edge ``range`` (or ``ambiguous``
    on the left of an unsigned value), the other ``clean``."""

    if not is_numeric_literal(value):
        return None
    for match in value_matches(value, texts):
        if match.edges in ((RANGE, CLEAN), (CLEAN, RANGE), (AMBIGUOUS, CLEAN)):
            return match
    return None


def operator_kind(operator: str) -> str:
    """Canonical qualifier kind of ``operator`` ("≥", ">=", "ge" → "ge"); ValueError if unknown."""

    kind = _OPERATOR_KINDS.get(str(operator).strip())
    if kind is None:
        raise ValueError(f"unknown comparison operator {operator!r}; use one of {sorted(QUALIFIER_KINDS)}")
    return kind


def _bounded(match: ValueMatch) -> bool:
    return (
        match.qualifier is not None
        and match.qualifier.kind != STACKED
        and sorted(match.edges) == [CLEAN, QUALIFIED]
    )


def find_bounded(value: object, operator: str, texts: str | Iterable[str]) -> ValueMatch | None:
    """An occurrence qualified by exactly one operator of ``operator``'s kind, the other edge clean."""

    kind = operator_kind(operator)
    for match in value_matches(value, texts):
        if _bounded(match) and match.qualifier.kind == kind:  # type: ignore[union-attr]
            return match
    return None


def value_qualifier(value: object, texts: str | Iterable[str]) -> Qualifier | None:
    """The operator or qualifier that bounds ``value`` in the text ("La≥1000" → ≥, ge), or None.

    Only an occurrence whose other edge is clean counts, so "1000" in
    "La≥1000" has one but "25" in "≥25~30" does not.
    """

    for match in value_matches(value, texts):
        if _bounded(match):
            return match.qualifier
    return None


def token_present(value: object, texts: str | Iterable[str]) -> bool:
    """Lexical whole-token presence: no letter, digit or '.' continues the value's ends.
    ValueError for a text longer than ``MAX_EVIDENCE_CHARS``."""

    texts = _searchable(texts)
    needle = _needle(value, True)
    if needle is None:
        return False
    for raw in texts:
        text = normalise(raw).text
        for start in _occurrences(needle, text):
            end = start + len(needle)
            left_ok = not ((_alnum(needle[0]) or needle[0] == ".") and (_alnum(_at(text, start - 1)) or _at(text, start - 1) == "."))
            right_ok = not ((_alnum(needle[-1]) or needle[-1] == ".") and (_alnum(_at(text, end)) or _at(text, end) == "."))
            if left_ok and right_ok:
                return True
    return False


# ---------------------------------------------------------------------------
# value_pattern safety
# ---------------------------------------------------------------------------

_REPEATS = (_sre_constants.MAX_REPEAT, _sre_constants.MIN_REPEAT, _sre_constants.POSSESSIVE_REPEAT)


def _pattern_paths(items: object, cap: int) -> int:
    """How many ways ``items`` can split one value (at most ``cap + 1``): the product over
    the sequence, the sum over alternatives, and for a quantifier the sum over every
    count it may take (an unbounded one up to ``MAX_PATTERN_VALUE_CHARS``)."""

    total = 1
    for op, av in items:  # type: ignore[attr-defined]
        if op in _REPEATS:
            low, high, sub = av
            ways = _pattern_paths(sub, cap)
            count, power = 0, 1
            for repeat in range(min(high, MAX_PATTERN_VALUE_CHARS) + 1):
                if repeat >= low:
                    count = min(count + power, cap + 1)
                power = min(power * ways, cap + 1)
        elif op is _sre_constants.SUBPATTERN:
            count = _pattern_paths(av[3], cap)
        elif op is _sre_constants.BRANCH:
            count = min(sum(_pattern_paths(branch, cap) for branch in av[1]), cap + 1)
        elif op in (_sre_constants.ASSERT, _sre_constants.ASSERT_NOT):
            count = _pattern_paths(av[1], cap)
        elif op is _sre_constants.ATOMIC_GROUP:
            count = _pattern_paths(av, cap)
        else:
            count = 1
        total = min(total * max(count, 1), cap + 1)
    return total


def _pattern_risk(tree: object) -> str | None:
    unbounded = 0
    stack: list[tuple[object, bool]] = [(tree, False)]
    while stack:
        items, inside = stack.pop()
        for op, av in items:  # type: ignore[attr-defined]
            if op in _REPEATS:
                low, high, sub = av
                many = high > 1
                if many and inside:
                    return "nests quantifiers"
                if high == _sre_constants.MAXREPEAT:
                    unbounded += 1
                stack.append((sub, inside or many))
            elif op is _sre_constants.SUBPATTERN:
                stack.append((av[3], inside))
            elif op is _sre_constants.BRANCH:
                if inside:
                    return "repeats an alternation"
                stack.extend((branch, inside) for branch in av[1])
            elif op in (_sre_constants.ASSERT, _sre_constants.ASSERT_NOT):
                stack.append((av[1], inside))
            elif op is _sre_constants.ATOMIC_GROUP:
                stack.append((av, inside))
            elif op in (_sre_constants.GROUPREF, _sre_constants.GROUPREF_EXISTS):
                return "uses a backreference"
    if unbounded > 3:
        return "has more than three unbounded quantifiers"
    if _pattern_paths(tree, MAX_PATTERN_PATHS) > MAX_PATTERN_PATHS:
        return f"can split a value in more than {MAX_PATTERN_PATHS} ways"
    return None


def validate_value_pattern(pattern: object) -> None:
    """ValueError unless ``pattern`` is ``ANY_TEXT`` or a regular expression with a
    bounded matching time: no nested quantifiers, no repeated alternation, no
    backreferences, at most three unbounded quantifiers, and at most
    ``MAX_PATTERN_PATHS`` ways to split a value (``_pattern_paths``: the product
    of the count ranges of all quantifiers, lookarounds included, times the
    alternatives; an unbounded quantifier counts up to ``MAX_PATTERN_VALUE_CHARS``).
    Values are matched only up to ``MAX_PATTERN_VALUE_CHARS``, so one match tries
    at most that many splits (measured: under 1 ms at the bound)."""

    if pattern == ANY_TEXT:
        return
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("value_pattern must be a non-empty regular expression or ANY_TEXT")
    if len(pattern) > MAX_PATTERN_CHARS:
        raise ValueError(f"value_pattern is longer than {MAX_PATTERN_CHARS} characters")
    try:
        tree = _sre_parser.parse(pattern)
    except (re.error, RecursionError, OverflowError) as error:
        raise ValueError(f"invalid value_pattern {pattern!r}: {error}") from error
    risk = _pattern_risk(tree)
    if risk is not None:
        raise ValueError(
            f"value_pattern {pattern!r} {risk}; use one of VALUE_PATTERNS or ANY_TEXT"
        )


@functools.lru_cache(maxsize=256)
def _compiled(pattern: str) -> re.Pattern[str]:
    validate_value_pattern(pattern)
    return re.compile(pattern)


def pattern_matches(value: object, pattern: str) -> bool:
    """The normalised value matches ``pattern`` as a whole (``ANY_TEXT``: any non-empty
    value); values longer than ``MAX_PATTERN_VALUE_CHARS`` never match a regex."""

    if not isinstance(value, str):
        return False
    text = normalise_value(value)
    if pattern == ANY_TEXT:
        return 0 < len(text) <= MAX_VALUE_CHARS
    if len(text) > MAX_PATTERN_VALUE_CHARS:
        return False
    return _compiled(pattern).fullmatch(text) is not None


# ---------------------------------------------------------------------------
# Axes
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AxisExpression:
    """Axis labels written before one 轴 ("A-C轴", "1、2号轴", "①~③轴")."""

    labels: tuple[str, ...]
    ranges: tuple[tuple[str, str], ...]
    start: int  # normalised offsets, 轴 included
    end: int
    continues_range: bool = False  # starts with "~3轴" right after an earlier "1轴"


def _ascii_alnum(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


def _label_before(t: str, k: int) -> tuple[str, int] | None:
    """The axis label ending at ``k``: (label, start); ("", start) for a glued or
    over-long token; None when no label ends there."""

    ch = _at(t, k - 1)
    if not ch:
        return None
    if ch in _CIRCLED:
        return _CIRCLED[ch], k - 1
    if ch == ")":
        start = k - 2
        while start >= 0 and _ascii_alnum(t[start]) and k - 2 - start < 3:
            start -= 1
        if _at(t, start) == "(" and start < k - 2:
            return t[start + 1 : k - 1], start
        return None
    start = k
    while start > 0 and (_ascii_alnum(t[start - 1]) or t[start - 1] == "/") and k - start < 8:
        start -= 1
    if start == k:
        return None
    word = t[start:k]
    glued = _alnum(_at(t, start - 1)) or _at(t, start - 1) in (".", "/")
    if glued or not _AXIS_WORD_RE.fullmatch(word):
        return "", start
    return word, start


def _kind(label: str) -> str:
    if "/" in label:
        return "compound"
    return "digit" if label[0].isdigit() else "letter"


def _parse_axis(t: str, axis: int) -> AxisExpression | None:
    k = axis
    for skip in (" ", "号", " "):
        if _at(t, k - 1) == skip:
            k -= 1
    labels: list[tuple[str, int]] = []
    separators: list[str] = []
    lead: tuple[str, int | None] | None = None
    while True:
        if len(labels) == MAX_AXIS_LABELS:
            return None  # a longer list is not read at all
        got = _label_before(t, k)
        if got is None or not got[0]:
            break
        label, start = got
        labels.append((label, start))
        m = start
        if _at(t, m - 1) == " ":
            m -= 1
        separator = _at(t, m - 1)
        if separator in _AXIS_RANGE_SEPARATORS or separator in _AXIS_LIST_SEPARATORS:
            m -= 1
            if _at(t, m - 1) == " ":
                m -= 1
            before = _label_before(t, m)
            if before is None:
                lead = (separator, None)
                break
            if not before[0]:
                lead = (separator, m)
                break
            separators.append(separator)
            k = m
            continue
        if _at(t, start - 1) in _CIRCLED and t[start] in _CIRCLED:
            separators.append("、")
            k = start
            continue
        break
    if not labels:
        return None
    labels.reverse()
    separators.reverse()
    continues = False
    if lead is not None:
        separator, token_end = lead
        if separator in _AXIS_RANGE_SEPARATORS:
            m = labels[0][1]
            while _at(t, m - 1) in (" ", separator):
                m -= 1
            if _at(t, m - 1) == "号":
                m -= 1
            if _at(t, m - 1) != "轴":
                return None
            continues = True
        elif token_end is not None and _mark_ends_at(t, token_end):
            labels = labels[1:]
            separators = separators[1:]
            if not labels:
                return None
    names = [label for label, _ in labels]
    if any("/" not in name and _MIXED_LABEL_RE.search(name) for name in names):
        return None  # "KZ1、2轴": a member mark with shorthand, not axes
    ranges = []
    for (first, second), separator in zip(zip(names, names[1:]), separators):
        if separator in _AXIS_RANGE_SEPARATORS:
            if _kind(first) != _kind(second):
                return None
            ranges.append((first, second))
    return AxisExpression(tuple(names), tuple(ranges), labels[0][1], axis + 1, continues)


@functools.lru_cache(maxsize=2048)
def _axis_parse(text: str) -> tuple[AxisExpression, ...]:
    found: list[AxisExpression] = []
    start = text.find("轴")
    while start != -1:
        expression = _parse_axis(text, start)
        if expression is not None:
            found.append(expression)
        start = text.find("轴", start + 1)
    return tuple(found)


def _axis_spans(text: str) -> tuple[tuple[int, int], ...]:
    return tuple((item.start, item.end) for item in _axis_parse(text))


def axis_expressions(text: str) -> tuple[AxisExpression, ...]:
    """Axis expressions of a text (normalised offsets). A label is 1–3 ASCII
    letters/digits (at most two digits alone), "label/label", "(1)" or a
    circled character (①→1, Ⓐ→A);
    labels join with '-' '~' 至 到 (ranges, both ends of the same kind) or '、' ','
    (lists) and the expression ends in 轴 or 号轴. A label glued to a longer
    token ("3.9轴", "GDL1，2、D轴" drops the mark shorthand 2) or after a
    dangling range separator ("2.500-3轴") is not an axis; a list with a label
    that mixes letters and digits ("KZ1、2轴", "KZ1~3轴") is member marks, not
    axes. ValueError for a text longer than ``MAX_EVIDENCE_CHARS``."""

    if not isinstance(text, str):
        return ()
    _searchable(text)
    return _axis_parse(normalise(text).text)


def axis_labels(text: str) -> tuple[str, ...]:
    """Axis labels written as axes in ``text``, in order, without repeats."""

    labels: dict[str, None] = {}
    for expression in axis_expressions(text):
        for label in expression.labels:
            labels.setdefault(label, None)
    return tuple(labels)


def axis_ranges(text: str) -> frozenset[frozenset[str]]:
    """Axis ranges written in ``text`` ("1-2轴", "A~C轴", "1轴~3轴"), as unordered pairs."""

    expressions = axis_expressions(text)
    pairs: set[frozenset[str]] = set()
    for previous, expression in zip((None, *expressions), expressions):
        pairs.update(frozenset(pair) for pair in expression.ranges)
        if expression.continues_range and previous is not None:
            first, second = previous.labels[-1], expression.labels[0]
            if _kind(first) == _kind(second):
                pairs.add(frozenset((first, second)))
    return frozenset(pairs)


__all__ = [
    "AMBIGUOUS",
    "ANY_TEXT",
    "AxisExpression",
    "BAD",
    "CLEAN",
    "CONCRETE_GRADE_PATTERN",
    "ELEVATION_PATTERN",
    "IMPERMEABILITY_GRADE_PATTERN",
    "LENGTH_MM_PATTERN",
    "MARK_PATTERN",
    "MAX_EVIDENCE_CHARS",
    "MAX_PATTERN_PATHS",
    "MAX_PATTERN_VALUE_CHARS",
    "MAX_VALUE_CHARS",
    "Normalised",
    "QUALIFIED",
    "QUALIFIER_KINDS",
    "Qualifier",
    "RANGE",
    "REBAR_PATTERN",
    "VALUE_PATTERNS",
    "ValueMatch",
    "as_texts",
    "axis_expressions",
    "axis_labels",
    "axis_ranges",
    "find_bounded",
    "find_number",
    "find_range_endpoint",
    "find_verbatim",
    "is_numeric_literal",
    "normalise",
    "normalise_value",
    "operator_kind",
    "pattern_matches",
    "token_present",
    "too_long",
    "utf16_span",
    "validate_value_pattern",
    "value_matches",
    "value_qualifier",
]
