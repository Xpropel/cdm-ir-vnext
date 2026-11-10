"""Level and elevation-range text: view titles and schedule range cells.

Accepted forms (separators 至 / ``-`` / ``~``, full-width variants folded first):

- ``基础顶面至标高7.750m``, ``标高7.750m至标高15.250m``
- ``标高15.250m至主屋面（标高22.50m）``, ``楼电梯屋面（标高26.20m）至楼电梯屋面（标高31.60m）``
- ``(-0.050) - 7.750``, ``基础顶面 - (-0.050)``, ``22.450-楼梯屋面``, ``30.400~33.700``,
  ``15.250 - 主屋面（22.500）``
- single levels: ``标高4.150m处…``, ``主屋面现浇板配筋图``, ``9-10轴楼梯、电梯机房屋面…``,
  or a whole text that is one end (``主屋面（22.500）``, ``7.750``)

Named ends stay symbolic: the name is kept verbatim and ``value_m`` is None unless
the same text gives the number (``主屋面（22.500）``). Names are never resolved
against each other or against notes here; that is the level-alias assist's job.
Bare integers are not elevations (``9-10轴`` is an axis range), so a number needs
a decimal point, a ``标高`` prefix or an ``m`` suffix. ``±0.000`` (also ``%%p0.000``)
is 0.0. A name needs a qualifier before its suffix (``基础顶面``, ``主屋面``; bare
``屋面`` is the one exception), so ``楼面``, member faces such as ``板顶面`` and
anything containing ``标高`` are not level names.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .entities import handle_key

LEVEL_NAME_SUFFIXES = ("屋面", "顶面", "底面", "地面", "楼面", "地坪")
VIEW_KIND_WORDS = (
    "现浇板", "楼面梁", "屋面梁", "梁板", "梁配筋", "板配筋", "柱平面", "柱定位", "墙柱",
    "结构平面", "配筋图", "平面图", "定位图", "模板图", "布置图",
)
_NAME_STOP_CHARS = "图表处至为及和的在间同"
_BARE_NAMES = frozenset({"屋面"})
_MEMBER_FACE_RE = re.compile(r"^[板梁柱墙][顶底]面$")
_ROUNDING = 1e-9  # metres; a difference of exactly ``tol`` counts as within it whatever the float rounding
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"), "-")
_TILDES = dict.fromkeys(map(ord, "\u301c\u223c\u02dc\uff5e"), "~")

_NUM = r"[-+±]?\d+(?:\.\d+)?"
_SUFFIX = "(?:" + "|".join(LEVEL_NAME_SUFFIXES) + ")"
_NAME = r"(?:[\u4e00-\u9fff][\u4e00-\u9fff、]*?)?" + _SUFFIX
_VALUE_END = (
    r"(?P<{p}valued>(?P<{p}vpre>标高\s*)?"
    r"(?:\(\s*(?P<{p}pnum>" + _NUM + r")\s*\)|(?P<{p}num>" + _NUM + r"))"
    r"(?P<{p}unit>\s*(?:m|M|米)(?![A-Za-z]))?)"
)
_NAMED_END = (
    r"(?P<{p}named>(?P<{p}name>" + _NAME + r")"
    r"(?:\s*\(\s*(?:标高\s*)?(?P<{p}nval>" + _NUM + r")\s*(?:m|M|米)?\s*\))?)"
)


def _end_pattern(prefix: str) -> str:
    return "(?:" + _NAMED_END.format(p=prefix) + "|" + _VALUE_END.format(p=prefix) + ")"


_RANGE_RE = re.compile(
    _end_pattern("a_") + r"\s*(?P<sep>至|~|-)\s*" + _end_pattern("b_")
)
_AT_VALUE_RE = re.compile(
    r"(?P<vpre>标高\s*)?(?P<num>" + _NUM + r")\s*(?:m|M|米)?\s*处"
)
_AT_NAME_RE = re.compile(
    r"(?P<name>" + _NAME + r")"
    r"(?:\s*\(\s*(?:标高\s*)?(?P<nval>" + _NUM + r")\s*(?:m|M|米)?\s*\))?"
    r"\s*(?=" + "|".join(VIEW_KIND_WORDS) + ")"
)
_WHOLE_END_RE = re.compile(r"^\s*" + _end_pattern("e_") + r"\s*$")
_AXIS_TOKEN = r"[0-9A-Za-z]{1,3}'?(?:/[0-9A-Za-z]{1,3}'?)?"
_SCOPE_RE = re.compile(r"(?P<scope>" + _AXIS_TOKEN + r"\s*-\s*" + _AXIS_TOKEN + r"\s*轴)")


@dataclass(frozen=True, slots=True)
class LevelEnd:
    """One end of a range. ``raw`` is the end as written in the source text."""

    raw: str
    name: str | None
    value_m: float | None
    value_raw: str | None

    @property
    def is_symbolic(self) -> bool:
        return self.value_m is None


@dataclass(frozen=True, slots=True)
class LevelRange:
    """A parsed level range or single level (``kind == "at"``: lower is upper).

    ``raw`` is the matched span of the source text, so a title gives
    ``基础顶面至标高7.750m`` rather than the whole title. ``scope`` keeps a leading
    axis qualifier such as ``9-10轴``.
    """

    raw: str
    kind: str
    lower: LevelEnd
    upper: LevelEnd
    separator: str | None = None
    scope: str | None = None
    handles: tuple[str, ...] = ()
    basis: str = "level_text_rule"

    def contains(self, value_m: float, tol: float = 0.0005) -> bool | None:
        """True/False when decidable from numeric ends; None when a symbolic end decides it."""

        low, high = self.lower.value_m, self.upper.value_m
        if low is not None and high is not None and low > high:
            low, high = high, low
        if low is not None and value_m < low - tol - _ROUNDING:
            return False
        if high is not None and value_m > high + tol + _ROUNDING:
            return False
        if low is None or high is None:
            return None
        return True

    def overlaps(self, other: "LevelRange", tol: float = 0.0005, *, touching: bool = False) -> bool | None:
        """Whether two ranges share elevation: True, False, or None when the text cannot decide.

        Each range runs from its lower to its upper end. Numeric ends written in
        reverse are swapped, as in :meth:`contains`; a range with a symbolic end is
        taken in written order, first end strictly lower. Ends compare by value
        within ``tol``; two ends with the same :func:`level_name_key` are one level
        when at least one of them has no value; order then follows transitively.

        By default the ranges overlap when they share an interior point: a positive
        length for two ranges, strictly inside for a single level against a range,
        equality for two single levels. Meeting only at an end is not an overlap
        (``4.150~7.750`` and ``7.750~11.500``; see :meth:`touches`). With
        ``touching=True`` any shared point counts (closed intervals). The result is
        None only when the facts above leave it open (``22.450-楼梯屋面`` against
        ``30.400~33.700``) or contradict each other.
        """

        order = _EndOrder((self, other), tol)
        if order.contradictory:
            return None
        if touching:
            return _all((order.le(0, 3), order.le(2, 1)))
        interior = _all((order.lt(0, 3), order.lt(2, 1)))
        point_a, point_b = order.eq(0, 1), order.eq(2, 3)
        if point_a is False or point_b is False:
            return interior
        points = order.eq(0, 2)
        if point_a is True and point_b is True:
            return points
        return interior if interior == points else None

    def touches(self, other: "LevelRange", tol: float = 0.0005) -> bool | None:
        """True when the ranges meet only at an end (closed intervals share a point, interiors do not)."""

        inner = self.overlaps(other, tol)
        return _all((self.overlaps(other, tol, touching=True), None if inner is None else not inner))


class _EndOrder:
    """Proven order between the ends of some ranges: ``lt``/``le``/``eq`` answer True, False or None."""

    __slots__ = ("_le", "_lt", "contradictory")

    def __init__(self, ranges: Sequence[LevelRange], tol: float) -> None:
        ends: list[LevelEnd] = []
        for item in ranges:
            low, high = item.lower, item.upper
            if low.value_m is not None and high.value_m is not None and low.value_m > high.value_m:
                low, high = high, low
            ends.extend((low, high))
        size = len(ends)
        le = [[row == column for column in range(size)] for row in range(size)]
        lt = [[False] * size for _ in range(size)]
        for first in range(size):
            for second in range(first + 1, size):
                a, b = ends[first], ends[second]
                if a.value_m is not None and b.value_m is not None:
                    if abs(a.value_m - b.value_m) <= tol + _ROUNDING:
                        le[first][second] = le[second][first] = True
                    elif a.value_m < b.value_m:
                        lt[first][second] = le[first][second] = True
                    else:
                        lt[second][first] = le[second][first] = True
                elif a.name and b.name and level_name_key(a.name) == level_name_key(b.name):
                    le[first][second] = le[second][first] = True
        for position, item in enumerate(ranges):
            low, high = 2 * position, 2 * position + 1
            if item.kind == "at":
                le[low][high] = le[high][low] = True
            elif ends[low].value_m is None or ends[high].value_m is None:
                lt[low][high] = le[low][high] = True
        for middle in range(size):
            for row in range(size):
                for column in range(size):
                    if le[row][middle] and le[middle][column]:
                        le[row][column] = True
                        if lt[row][middle] or lt[middle][column]:
                            lt[row][column] = True
        self._le, self._lt = le, lt
        self.contradictory = any(lt[index][index] for index in range(size))

    def lt(self, a: int, b: int) -> bool | None:
        return True if self._lt[a][b] else (False if self._le[b][a] else None)

    def le(self, a: int, b: int) -> bool | None:
        return True if self._le[a][b] else (False if self._lt[b][a] else None)

    def eq(self, a: int, b: int) -> bool | None:
        if self._le[a][b] and self._le[b][a]:
            return True
        return False if self._lt[a][b] or self._lt[b][a] else None


def _all(values: Iterable[bool | None]) -> bool | None:
    """Three-valued AND: False if any is False, True if all are True, else None."""

    items = list(values)
    if any(item is False for item in items):
        return False
    return True if all(item is True for item in items) else None


def _fold_with_map(text: str) -> tuple[str, list[int]]:
    """Per-character NFKC/dash/tilde folding with whitespace collapsed; keeps source offsets."""

    source = str(text or "")
    out: list[str] = []
    offsets: list[int] = []
    index = 0
    while index < len(source):
        if source.startswith(("%%p", "%%P"), index):
            out.append("±")
            offsets.append(index)
            index += 3
            continue
        folded = unicodedata.normalize("NFKC", source[index]).translate(_DASHES).translate(_TILDES)
        for piece in folded:
            if piece.isspace():
                if out and out[-1] != " ":
                    out.append(" ")
                    offsets.append(index)
                continue
            out.append(piece)
            offsets.append(index)
        index += 1
    return "".join(out), offsets


def _source_span(source: str, offsets: list[int], start: int, end: int) -> str:
    if not offsets or start >= end:
        return ""
    return source[offsets[start]:offsets[end - 1] + 1].strip()


def _trim_name(name: str) -> tuple[str, int]:
    """Drop text before the last stop character; returns the name and the dropped length."""

    cut = max((name.rfind(ch) for ch in _NAME_STOP_CHARS), default=-1)
    return (name[cut + 1:], cut + 1) if cut >= 0 else (name, 0)


def _name_ok(name: str) -> bool:
    if not name or not name.endswith(LEVEL_NAME_SUFFIXES) or "标高" in name:
        return False
    if name in LEVEL_NAME_SUFFIXES:
        return name in _BARE_NAMES
    return _MEMBER_FACE_RE.match(name) is None


def _number_ok(number: str, prefix: str | None, unit: str | None, parenthesised: bool) -> bool:
    return "." in number or bool(prefix) or bool(unit and unit.strip()) or parenthesised


def _value(number: str | None) -> float | None:
    if number is None:
        return None
    try:
        if number.startswith("±"):
            return 0.0 if float(number[1:]) == 0.0 else None
        return float(number)
    except ValueError:
        return None


def _end_from_match(match: re.Match[str], prefix: str, source: str, offsets: list[int]) -> tuple[LevelEnd, int] | None:
    """LevelEnd for the ``prefix`` group set, plus how many leading characters were trimmed."""

    name = match.group(prefix + "name")
    if name is not None:
        trimmed, cut = _trim_name(name)
        if not _name_ok(trimmed):
            return None
        number = match.group(prefix + "nval")
        return LevelEnd(
            raw=_source_span(source, offsets, match.start(prefix + "named") + cut, match.end(prefix + "named")),
            name=trimmed,
            value_m=_value(number),
            value_raw=number,
        ), cut
    parenthesised = match.group(prefix + "pnum") is not None
    number = match.group(prefix + "pnum") if parenthesised else match.group(prefix + "num")
    if number is None or not _number_ok(number, match.group(prefix + "vpre"), match.group(prefix + "unit"), parenthesised):
        return None
    if _value(number) is None:
        return None
    return LevelEnd(
        raw=_source_span(source, offsets, match.start(prefix + "valued"), match.end(prefix + "valued")),
        name=None,
        value_m=_value(number),
        value_raw=number,
    ), 0


def _scope_before(folded: str, start: int) -> str | None:
    best: str | None = None
    for match in _SCOPE_RE.finditer(folded[:start]):
        if folded[match.end():start].strip(" 、,") == "" or match.end() >= start - 1:
            best = match.group("scope").replace(" ", "")
    return best


def parse_level(text: str) -> LevelEnd | None:
    """One end on its own: ``主屋面（22.500）``, ``(-0.050)``, ``标高7.750m``, ``基础顶面``."""

    source = str(text or "")
    folded, offsets = _fold_with_map(source)
    match = _WHOLE_END_RE.match(folded)
    if match is None:
        return None
    found = _end_from_match(match, "e_", source, offsets)
    if found is None or found[1]:
        return None
    return found[0]


def parse_level_range(text: str, *, handles: Iterable[str] = ()) -> LevelRange | None:
    """First level range in ``text``, else a single level; None when there is neither.

    ``handles`` are the CAD handles the text came from; they are carried unchanged.
    """

    source = str(text or "")
    folded, offsets = _fold_with_map(source)
    keys = tuple(dict.fromkeys(key for key in (handle_key(h) for h in handles) if key))
    for match in _RANGE_RE.finditer(folded):
        lower = _end_from_match(match, "a_", source, offsets)
        upper = _end_from_match(match, "b_", source, offsets)
        if lower is None or upper is None:
            continue
        start = match.start() + lower[1]
        return LevelRange(
            raw=_source_span(source, offsets, start, match.end()),
            kind="range",
            lower=lower[0],
            upper=upper[0],
            separator=match.group("sep"),
            scope=_scope_before(folded, start),
            handles=keys,
        )
    match = _AT_VALUE_RE.search(folded)
    if match is not None and _number_ok(match.group("num"), match.group("vpre"), None, False) and _value(
        match.group("num")
    ) is not None:
        end = LevelEnd(
            raw=_source_span(source, offsets, match.start(), match.end()),
            name=None,
            value_m=_value(match.group("num")),
            value_raw=match.group("num"),
        )
        return LevelRange(raw=end.raw, kind="at", lower=end, upper=end, handles=keys,
                          scope=_scope_before(folded, match.start()))
    whole = _WHOLE_END_RE.match(folded)
    if whole is not None:
        found = _end_from_match(whole, "e_", source, offsets)
        if found is not None and not found[1]:
            return LevelRange(raw=found[0].raw, kind="at", lower=found[0], upper=found[0], handles=keys)
    for match in _AT_NAME_RE.finditer(_strip_scope(folded)):
        name, cut = _trim_name(match.group("name"))
        if not _name_ok(name):
            continue
        start = match.start("name") + cut
        stop = match.end()
        end = LevelEnd(
            raw=_source_span(source, offsets, start, stop),
            name=name,
            value_m=_value(match.group("nval")),
            value_raw=match.group("nval"),
        )
        return LevelRange(raw=end.raw, kind="at", lower=end, upper=end, handles=keys,
                          scope=_scope_before(folded, start))
    return None


def _strip_scope(folded: str) -> str:
    """Blank out axis qualifiers (same length) so ``9-10轴`` never joins a level name."""

    return _SCOPE_RE.sub(lambda match: " " * len(match.group(0)), folded)


def level_name_key(name: str | None) -> str:
    """Exact-comparison key for a level name: folded, no spaces or 、. Not an alias resolver."""

    if not name:
        return ""
    folded, _ = _fold_with_map(name)
    return folded.replace(" ", "").replace("、", "")


__all__ = [
    "LEVEL_NAME_SUFFIXES",
    "LevelEnd",
    "LevelRange",
    "level_name_key",
    "parse_level",
    "parse_level_range",
]
