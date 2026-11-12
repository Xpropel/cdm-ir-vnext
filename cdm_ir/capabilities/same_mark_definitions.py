"""Same mark, separate definitions: one normalised mark defined by two or more sources that disagree.

Columns. A source is one drawing's schedule rows (``section_detail``; the plan instances bound
to them and agreeing with them are listed with it) or one drawing's in-place section
annotations (``section_on_plan``; ``cross_bind`` never binds them to a table). Sources are
keyed by (source, drawing): one sheet's in-place annotations spread over several views stay
one source. Two sources disagree when a row of each covers the same level segment (equal
segment keys with both ends written, or numeric ranges overlapping by more than
``JOINT_TOLERANCE_M``) and their sections differ (b x h regardless of orientation, or the
diameter, within ``SECTION_TOLERANCE_MM``). Rows whose ranges cannot be compared are not
compared, so a schedule continued on a second sheet is not reported; one source's segments
are never compared with each other, so a section changing with height is not reported.
Reinforcement is shown, never compared: in-place annotations write corner bars where tables
write totals.

Marked slabs. A source is one drawing's own reading of the mark (its mark text, outline and
adjacent texts). Two readings disagree when neither lists the other's drawing among its
occurrences (the same outline found there) and a value both state differs.

These are not drawing conflicts and nothing here changes the conflicts the readers keep.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from cdm_ir.disciplines.structure.extractors.readers.column_plan import JOINT_TOLERANCE_M, SECTION_TOLERANCE_MM

SOURCE_TABLE = "table"
SOURCE_IN_PLACE = "in_place"
SLAB_VALUE_TOLERANCE = {"thickness_mm": 0.5, "bottom_elevation_m": 0.0005, "top_elevation_m": 0.0005}


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _section(row: Mapping[str, Any]) -> tuple[str, tuple[float, ...]] | None:
    size = row.get("section_mm")
    if size and len(size) == 2 and all(_number(item) is not None for item in size):
        return ("rect", tuple(sorted(float(item) for item in size)))
    diameter = _number(row.get("diameter_mm"))
    return ("circle", (diameter,)) if diameter is not None else None


def _same_section(first: tuple[str, tuple[float, ...]], second: tuple[str, tuple[float, ...]]) -> bool:
    return first[0] == second[0] and all(abs(a - b) <= SECTION_TOLERANCE_MM for a, b in zip(first[1], second[1]))


def _range(row: Mapping[str, Any]) -> tuple[float, float] | None:
    lower, upper = _number(row.get("lower_m")), _number(row.get("upper_m"))
    if lower is None or upper is None:
        return None
    return (min(lower, upper), max(lower, upper))


def _same_segment(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    segment = tuple(first.get("segment") or ())
    if len(segment) == 2 and all(segment) and segment == tuple(second.get("segment") or ()):
        return True
    a, b = _range(first), _range(second)
    return a is not None and b is not None and min(a[1], b[1]) - max(a[0], b[0]) > JOINT_TOLERANCE_M


def _segment_order(row: Mapping[str, Any]) -> float:
    lower, upper = _number(row.get("lower_m")), _number(row.get("upper_m"))
    if lower is not None:
        return lower
    return upper - 1e-6 if upper is not None else -1e9


def _first_difference(
    first: list[Mapping[str, Any]], second: list[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], Mapping[str, Any]] | None:
    for a in first:
        a_section = _section(a)
        if a_section is None:
            continue
        for b in second:
            b_section = _section(b)
            if b_section is not None and _same_segment(a, b) and not _same_section(a_section, b_section):
                return a, b
    return None


def _segments(rows: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    found: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        entry = {name: row.get(name) for name in ("elevation", "section", "longitudinal", "stirrup")}
        found.setdefault(tuple(entry.values()), entry)
    return list(found.values())


def _elevation_range(rows: list[Mapping[str, Any]]) -> str | None:
    """From the lowest segment's lower end to the highest segment's upper end, as written."""

    lowest = next((row.get("lower_text") for row in rows if row.get("lower_text")), None)
    highest = next((row.get("upper_text") for row in reversed(rows) if row.get("upper_text")), None)
    return f"{lowest} 至 {highest}" if lowest and highest else None


def _ordered_keys(rows: Iterable[Mapping[str, Any]], name: str) -> list[str]:
    return list(dict.fromkeys(str(item) for row in rows for item in row.get(name) or () if item))


def column_definitions(
    rows: Iterable[Mapping[str, Any]], order: Mapping[str, int] | None = None,
) -> dict[str, dict[str, Any]]:
    """Mark key → its sources, for every mark with two or more sources of which two disagree.

    ``rows``: one per schedule row or in-place annotation row with ``mark_key``, ``mark``,
    ``source`` (table / in_place), ``drawing_id``, ``segment`` (the two end keys),
    ``lower_m`` / ``upper_m``, ``section_mm`` or ``diameter_mm``, the texts ``elevation``,
    ``lower_text``, ``upper_text``, ``section``, ``longitudinal``, ``stirrup``, and
    ``ref_keys`` / ``plans`` (fact keys and agreeing plan drawings to show). ``order``:
    drawing id → position (catalogue order).
    """

    position = order or {}
    by_mark: dict[str, dict[tuple[str, str], list[Mapping[str, Any]]]] = {}
    for row in rows:
        if row.get("mark_key") and row.get("drawing_id") and row.get("source") in (SOURCE_TABLE, SOURCE_IN_PLACE):
            by_mark.setdefault(str(row["mark_key"]), {}).setdefault((str(row["source"]), str(row["drawing_id"])), []).append(row)
    found: dict[str, dict[str, Any]] = {}
    for key, sources in by_mark.items():
        if len(sources) < 2:
            continue
        ordered = sorted(sources, key=lambda item: (item[0] != SOURCE_TABLE, position.get(item[1], len(position)), item[1]))
        members = {item: sorted(sources[item], key=_segment_order) for item in ordered}
        difference = next(
            (
                (first, second, pair)
                for index, first in enumerate(ordered) for second in ordered[index + 1:]
                for pair in (_first_difference(members[first], members[second]),) if pair
            ),
            None,
        )
        if difference is None:
            continue
        first, second, (row_a, row_b) = difference
        found[key] = {
            "mark": next(str(row["mark"]) for item in ordered for row in members[item] if row.get("mark")),
            "mark_key": key,
            "groups": [
                {
                    "source": source,
                    "drawing_id": drawing,
                    "elevation_range": _elevation_range(members[(source, drawing)]),
                    "segments": _segments(members[(source, drawing)]),
                    "ref_keys": _ordered_keys(members[(source, drawing)], "ref_keys"),
                    "plans": [item for item in _ordered_keys(members[(source, drawing)], "plans") if item != drawing],
                }
                for source, drawing in ordered
            ],
            "differs": {
                "drawings": [first[1], second[1]],
                "elevations": [row_a.get("elevation"), row_b.get("elevation")],
                "sections": [row_a.get("section"), row_b.get("section")],
            },
        }
    return found


def _values_differ(first: Mapping[str, Any], second: Mapping[str, Any]) -> list[str]:
    differing = []
    for name, value in first.items():
        other = second.get(name)
        if value is None or other is None:
            continue
        a, b = _number(value), _number(other)
        if a is not None and b is not None:
            if abs(a - b) > SLAB_VALUE_TOLERANCE.get(name, 0.0):
                differing.append(name)
        elif str(value) != str(other):
            differing.append(name)
    return differing


def slab_definitions(
    readings: Iterable[Mapping[str, Any]], order: Mapping[str, int] | None = None,
) -> dict[str, dict[str, Any]]:
    """Mark key → the drawings that each read the mark, for marks two of whose unlinked readings disagree.

    ``readings``: one per drawing's own reading of a marked slab with ``mark_key``, ``mark``,
    ``drawing_id``, ``values`` (quantity → value, None when missing or in conflict),
    ``linked`` (the drawings among its occurrences) and ``ref_key`` / ``mark_handle``.
    """

    position = order or {}
    by_mark: dict[str, dict[str, Mapping[str, Any]]] = {}
    for reading in readings:
        if reading.get("mark_key") and reading.get("drawing_id"):
            by_mark.setdefault(str(reading["mark_key"]), {}).setdefault(str(reading["drawing_id"]), reading)
    found: dict[str, dict[str, Any]] = {}
    for key, per_drawing in by_mark.items():
        if len(per_drawing) < 2:
            continue
        ordered = sorted(per_drawing.values(), key=lambda item: (position.get(item["drawing_id"], len(position)), item["drawing_id"]))
        difference = None
        for index, first in enumerate(ordered):
            for second in ordered[index + 1:]:
                linked = second["drawing_id"] in set(first.get("linked") or ()) or first["drawing_id"] in set(second.get("linked") or ())
                names = [] if linked else _values_differ(first["values"], second["values"])
                if names and difference is None:
                    difference = {"drawings": [first["drawing_id"], second["drawing_id"]], "quantities": names}
        if difference is None:
            continue
        found[key] = {
            "mark": str(ordered[0].get("mark") or key),
            "mark_key": key,
            "groups": [
                {
                    "drawing_id": item["drawing_id"],
                    "values": {name: value for name, value in item["values"].items() if value is not None},
                    "ref_key": item.get("ref_key"),
                    "mark_handle": item.get("mark_handle"),
                }
                for item in ordered
            ],
            "differs": difference,
        }
    return found


__all__ = ["SOURCE_IN_PLACE", "SOURCE_TABLE", "column_definitions", "slab_definitions"]
