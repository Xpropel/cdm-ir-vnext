"""Unmarked wall segments checked against the verified walls of the project's other sheets
(docs/llm-assisted-tools-architecture.md §4.2).

A wall clue of one sheet (code checked its two wall lines, but no mark names it) is
跨图已核对 when a verified wall of another sheet, carried over by the labelled axes the two
sheets share, runs the same way on the same centre line (±``CENTRE_TOL_MM``), is as thick
(±``THICKNESS_TOL_MM``) and covers the clue's whole run (±``RUN_TOL_MM``). The sheets are
laid over each other only when their grids agree: at least ``MIN_SHARED_AXES`` labelled axes
of each direction on both, every one of them at the same place after one shift per direction
(±``GRID_TOL_MM``), and no label at two places. Only axis labels and coordinates count, never
layer names. A clue verified walls of different marks would cover, or whose own mark differs,
stays a clue.

Reads the stored runs only (each run's ``sheet:account`` keeps the plan views and labelled axes
its positions are measured on); never asks for a reading.
"""

from __future__ import annotations

import statistics
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from cdm_ir.disciplines.structure.extractors.readers.sheet_members import (
    ACCOUNT_CATEGORY,
    MODEL_UNCERTAIN,
    UNLABELLED_MEMBER,
    norm_mark,
)

GRID_TOL_MM = 5
CENTRE_TOL_MM = 10
THICKNESS_TOL_MM = 2
RUN_TOL_MM = 10
MIN_SHARED_AXES = 2
CHECKABLE_REASONS = frozenset({UNLABELLED_MEMBER, MODEL_UNCERTAIN})


_Line = tuple[str, float, float, float, float]  # orientation, thickness, centre line, run from, run to


@dataclass
class _Sheet:
    drawing_id: str
    number: str
    plans: list[tuple[str, tuple[float, ...]]]
    axes: list[tuple[str, str, float, str | None]]
    walls: list[tuple[Mapping[str, Any], _Line]] = field(default_factory=list)
    rows: list[Mapping[str, Any]] = field(default_factory=list)
    clues: list[tuple[Mapping[str, Any], _Line]] = field(default_factory=list)

    def view_of(self, point: tuple[float, float]) -> str | None:
        for key, (x0, y0, x1, y1) in self.plans:
            if x0 <= point[0] <= x1 and y0 <= point[1] <= y1:
                return key
        return self.plans[0][0] if len(self.plans) == 1 else None

    def labelled(self, view: str | None, orientation: str) -> dict[str, float] | None:
        """Label → coordinate of the view's axes of one direction (the sheet's when the view has
        none); None when a label sits at two places."""

        axes = [axis for axis in self.axes if axis[1] == orientation and axis[3] == view] if view is not None else []
        axes = axes or [axis for axis in self.axes if axis[1] == orientation]
        coords: dict[str, float] = {}
        for label, _orientation, coord, _view in axes:
            if label in coords and abs(coords[label] - coord) > GRID_TOL_MM:
                return None
            coords.setdefault(label, coord)
        return coords


def _label(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip().upper()


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _wall_line(row: Mapping[str, Any]) -> _Line | None:
    """Orientation, thickness, centre line and run of a wall row, when it has them all."""

    orientation, thickness, centre = row.get("orientation"), _number(row.get("thickness_mm")), _number(row.get("centre_line_mm"))
    run = row.get("run_mm")
    if orientation not in ("H", "V") or thickness is None or centre is None or not isinstance(run, Sequence) or len(run) != 2:
        return None
    lo, hi = (_number(value) for value in run)
    if lo is None or hi is None:
        return None
    return str(orientation), thickness, centre, min(lo, hi), max(lo, hi)


def _middle(line: _Line) -> tuple[float, float]:
    orientation, _thickness, centre, lo, hi = line
    return ((lo + hi) / 2, centre) if orientation == "H" else (centre, (lo + hi) / 2)


def _shift(source: Mapping[str, float] | None, target: Mapping[str, float] | None) -> float | None:
    """The one shift that takes every axis label both grids show onto its place on the target."""

    if not source or not target:
        return None
    shared = sorted(set(source) & set(target))
    if len(shared) < MIN_SHARED_AXES:
        return None
    moves = [target[label] - source[label] for label in shared]
    move = statistics.median(moves)
    if any(abs(value - move) > GRID_TOL_MM for value in moves):
        return None
    return move


def clue_key(row: Mapping[str, Any]) -> Any:
    """A clue's identity within its sheet's run: its item id, else the refs it cites."""

    return row.get("item_id") or tuple(sorted(str(ref) for ref in row.get("evidence_refs") or ()))


def _sheets(rows: Iterable[Mapping[str, Any]]) -> dict[str, _Sheet]:
    accounts: dict[str, Mapping[str, Any]] = {}
    members: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        drawing = str(row.get("drawing_id") or "").upper()
        if not drawing:
            continue
        if row.get("category") == ACCOUNT_CATEGORY:
            accounts[drawing] = row
        else:
            members.setdefault(drawing, []).append(row)
    sheets: dict[str, _Sheet] = {}
    for drawing, account in accounts.items():
        grid = account.get("grid")
        if not isinstance(grid, Mapping):
            continue
        plans = [(str(view[0]), tuple(float(v) for v in view[1:5])) for view in grid.get("plan_views") or ()
                 if isinstance(view, Sequence) and len(view) == 5]
        axes = [(_label(axis[0]), str(axis[1]), float(axis[2]), None if axis[3] is None else str(axis[3]))
                for axis in grid.get("axes") or ()
                if isinstance(axis, Sequence) and len(axis) == 4 and _label(axis[0]) and _number(axis[2]) is not None]
        sheet = _Sheet(drawing, str(account.get("sheet_number") or drawing), plans, axes)
        for row in members.get(drawing, ()):
            line = _wall_line(row) if row.get("category") == "wall" and norm_mark(row.get("mark")) else None
            if line is not None:
                sheet.walls.append((row, line))
            elif row.get("category") == "table_row":
                sheet.rows.append(row)
        for hint in account.get("hints") or ():
            if isinstance(hint, Mapping) and hint.get("category") == "wall" and hint.get("reason") in CHECKABLE_REASONS:
                line = _wall_line(hint)
                if line is not None:
                    sheet.clues.append((hint, line))
        sheets[drawing] = sheet
    return sheets


def cross_checks(rows: Iterable[Mapping[str, Any]], drawing_id: str) -> dict[Any, dict[str, Any]]:
    """``clue_key`` → the verified wall of another sheet that checks the clue of ``drawing_id``:
    ``drawing_id``, ``drawing`` (its number), ``mark``, ``thickness_mm``, ``table_thickness_mm``,
    ``assist_ref`` and ``evidence_refs`` (the wall's refs, then its table rows'). ``rows`` are the
    stored rows of every sheet of the task (``AssistOverlay.read`` without a drawing)."""

    sheets = _sheets(rows)
    target = sheets.get(str(drawing_id or "").upper())
    if target is None or not target.clues:
        return {}
    sources = sorted((sheet for sheet in sheets.values() if sheet is not target and sheet.walls), key=lambda sheet: sheet.number)
    shifts: dict[tuple[str, str | None, str | None], tuple[float | None, float | None]] = {}
    found: dict[Any, dict[str, Any]] = {}
    for clue, line in target.clues:
        orientation, thickness, centre, lo, hi = line
        view = target.view_of(_middle(line))
        matches: list[tuple[_Sheet, Mapping[str, Any]]] = []
        for source in sources:
            for wall, other in source.walls:
                if other[0] != orientation or abs(other[1] - thickness) > THICKNESS_TOL_MM:
                    continue
                key = (source.drawing_id, source.view_of(_middle(other)), view)
                if key not in shifts:
                    shifts[key] = (_shift(source.labelled(key[1], "x"), target.labelled(view, "x")),
                                   _shift(source.labelled(key[1], "y"), target.labelled(view, "y")))
                dx, dy = shifts[key]
                if dx is None or dy is None:
                    continue
                across, along = (dy, dx) if orientation == "H" else (dx, dy)
                if abs(other[2] + across - centre) > CENTRE_TOL_MM:
                    continue
                if lo < other[3] + along - RUN_TOL_MM or hi > other[4] + along + RUN_TOL_MM:
                    continue
                matches.append((source, wall))
        marks = {norm_mark(wall.get("mark")) for _source, wall in matches}
        own = norm_mark(clue.get("mark"))
        if len(marks) != 1 or (own and own not in marks):
            continue
        source, wall = matches[0]
        mark = norm_mark(wall.get("mark"))
        refs = list(wall.get("evidence_refs") or ())
        for row in source.rows:
            if norm_mark(row.get("mark")) == mark:
                refs.extend(row.get("evidence_refs") or ())
        found[clue_key(clue)] = {
            "drawing_id": source.drawing_id,
            "drawing": source.number,
            "mark": wall.get("mark"),
            "thickness_mm": wall.get("thickness_mm"),
            "table_thickness_mm": wall.get("table_thickness_mm"),
            "assist_ref": wall.get("assist_ref"),
            "evidence_refs": list(dict.fromkeys(str(ref) for ref in refs)),
        }
    return found


__all__ = [
    "CENTRE_TOL_MM",
    "GRID_TOL_MM",
    "MIN_SHARED_AXES",
    "RUN_TOL_MM",
    "THICKNESS_TOL_MM",
    "clue_key",
    "cross_checks",
]
