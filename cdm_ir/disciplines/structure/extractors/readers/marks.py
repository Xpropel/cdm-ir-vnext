"""Member marks: verbatim text, normalised key, family. Matching is by key equality only.

``KZ-1``, ``kz1``, ``ＫＺ－１`` and ``KZ 1`` share the key ``KZ1``; ``KZ-10`` is
``KZ10`` and never matches. Leading zeros are kept (``BPB01`` is not ``BPB1``),
because drawings use them as part of the mark.

Only member families count. ``MARK_FAMILIES`` (columns, wall columns, slabs) is
what :func:`parse_mark` and :func:`find_marks` look for; ``MEMBER_FAMILIES`` adds
beams, walls, stairs, foundations and the like for :func:`mark_key`. Material and
grade designations (``C35``, ``HRB400``, ``Q235``, ``MU15``) and bar counts (``T4``,
``B4``) are not marks.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from .entities import fold_text, handle_key

MARK_FAMILIES: Mapping[str, str] = MappingProxyType({
    "KZZ": "column",
    "KZ": "column",
    "XZ": "column",
    "GZ": "column",
    "LZ": "column",
    "QZ": "column",
    "YBZ": "wall_column",
    "GBZ": "wall_column",
    "YYZ": "wall_column",
    "YJZ": "wall_column",
    "AZ": "wall_column",
    "YXB": "slab",
    "PTB": "slab",
    "BPB": "slab",
    "LPB": "slab",
    "LB": "slab",
    "WB": "slab",
    "XB": "slab",
})

MEMBER_FAMILIES: Mapping[str, str] = MappingProxyType({
    **MARK_FAMILIES,
    "WKL": "beam",
    "KL": "beam",
    "KZL": "beam",
    "BKL": "beam",
    "JZL": "beam",
    "JKL": "beam",
    "JAL": "beam",
    "JL": "beam",
    "XL": "beam",
    "LL": "beam",
    "AL": "beam",
    "DL": "beam",
    "QL": "beam",
    "GL": "beam",
    "GDL": "beam",
    "L": "beam",
    "Q": "wall",
    "TB": "stair",
    "TL": "stair",
    "TZ": "stair",
    "PTL": "stair",
    "DJP": "foundation",
    "DJJ": "foundation",
    "BJP": "foundation",
    "BJJ": "foundation",
    "CT": "foundation",
    "YP": "canopy",
    "WYP": "canopy",
    "GCD": "crane_stop",
})

MAX_SERIAL_DIGITS = 3
_SHORT_SERIAL_FAMILIES = frozenset({"Q"})
_SHAPE_RE = re.compile(r"^(?P<family>[A-Z]{1,4})(?:-|\s)?(?P<number>\d+)(?P<suffix>[A-Z]?)$")


def _family_alternation(families: Iterable[str]) -> str:
    return "|".join(sorted(set(families), key=lambda item: (-len(item), item)))


_FIND_RE = re.compile(
    r"(?<![A-Za-z0-9])(?P<family>" + _family_alternation(MARK_FAMILIES) + r")"
    r"-?(?P<number>\d+)(?P<suffix>[A-Za-z]?)(?![A-Za-z0-9])",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Mark:
    """``raw`` as found; ``key`` for matching; ``serial`` is number plus letter suffix."""

    raw: str
    key: str
    family: str
    category: str
    serial: str
    handles: tuple[str, ...] = ()


def _fold(text: str) -> str:
    return fold_text(str(text or "")).replace("\n", " ").strip().upper()


def _serial_ok(family: str, number: str) -> bool:
    return len(number) <= (2 if family in _SHORT_SERIAL_FAMILIES else MAX_SERIAL_DIGITS)


def mark_key(text: str) -> str | None:
    """Normalised key when the whole text is one member mark (``MEMBER_FAMILIES``), else None."""

    match = _SHAPE_RE.match(_fold(text))
    if match is None or match.group("family") not in MEMBER_FAMILIES:
        return None
    if not _serial_ok(match.group("family"), match.group("number")):
        return None
    return f"{match.group('family')}{match.group('number')}{match.group('suffix')}"


def same_mark(left: str, right: str) -> bool:
    key = mark_key(left)
    return key is not None and key == mark_key(right)


def _keys(handles: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(key for key in (handle_key(h) for h in handles) if key))


def parse_mark(
    text: str,
    *,
    categories: Iterable[str] | None = None,
    handles: Iterable[str] = (),
) -> Mark | None:
    """The whole text as one mark of a known family (``categories`` filters, e.g. ``{"column"}``)."""

    folded = _fold(text)
    match = _SHAPE_RE.match(folded)
    if match is None or match.group("family") not in MARK_FAMILIES:
        return None
    if not _serial_ok(match.group("family"), match.group("number")):
        return None
    category = MARK_FAMILIES[match.group("family")]
    if categories is not None and category not in set(categories):
        return None
    return Mark(
        raw=str(text or "").strip(),
        key=f"{match.group('family')}{match.group('number')}{match.group('suffix')}",
        family=match.group("family"),
        category=category,
        serial=f"{match.group('number')}{match.group('suffix')}",
        handles=_keys(handles),
    )


def find_marks(
    text: str,
    *,
    categories: Iterable[str] | None = None,
    handles: Iterable[str] = (),
) -> tuple[Mark, ...]:
    """Known-family marks inside a longer text (``BPB01 h=600``), in reading order, any letter case."""

    wanted = set(categories) if categories is not None else None
    keys = _keys(handles)
    found: list[Mark] = []
    for match in _FIND_RE.finditer(fold_text(str(text or "")).replace("\n", " ")):
        family = match.group("family").upper()
        category = MARK_FAMILIES.get(family)
        if category is None or (wanted is not None and category not in wanted):
            continue
        if not _serial_ok(family, match.group("number")):
            continue
        suffix = match.group("suffix").upper()
        found.append(Mark(
            raw=match.group(0),
            key=f"{family}{match.group('number')}{suffix}",
            family=family,
            category=category,
            serial=f"{match.group('number')}{suffix}",
            handles=keys,
        ))
    return tuple(found)


__all__ = [
    "MARK_FAMILIES",
    "MAX_SERIAL_DIGITS",
    "MEMBER_FAMILIES",
    "Mark",
    "find_marks",
    "mark_key",
    "parse_mark",
    "same_mark",
]
