"""Beam tables drawn as text grids (梁配筋补充表…): one row per beam mark.

``read_beam_tables(sheet) -> tuple[BeamTableRow, ...]``

A header row holds a mark column (``编号`` / ``梁号`` / ``梁编号``) and at least two of the
section (``截面``), top bars (``上部``), bottom bars (``下部``), stirrup (``箍筋``) and side
bars (``腰筋`` / ``侧面``) columns, all on one line. Each text in the mark column below the
header that is a whole beam mark (``L17a``, ``KL3``) starts a row; the row's cells are the
texts on its line nearest each column (within half the gap to the next column). Rebar
cells are read through ``TextInfo.spec`` (the DWG's grade code where the drawn text lost it).
The title is a text containing ``表`` just above the header. Values stay as written.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .entities import Entity, Sheet
from .slab_notes import FrozenMap, owner_handle, to_plain

HEADER_MARK_RE = re.compile(r"^(?:编号|梁号|梁编号)$")
BEAM_MARK_RE = re.compile(r"^(?:WKL|KZL|JZL|JLL|KL|LL|XL|L)\d+[a-wyz]?$", re.IGNORECASE)
SECTION_RE = re.compile(r"(\d{2,4})\s*[xX×*]\s*(\d{2,4})")
COLUMN_WORDS = (
    ("section", ("截面",)),
    ("top", ("上部",)),
    ("bottom", ("下部",)),
    ("stirrup", ("箍筋",)),
    ("side", ("腰筋", "侧面")),
)
REBAR_COLUMNS = frozenset({"top", "bottom", "stirrup", "side"})
MAX_ROWS = 60


@dataclass(frozen=True, slots=True)
class BeamTableRow:
    """``cells``: column → ``(value, handle)`` as written; ``section_mm`` from the section cell."""

    drawing_id: str
    mark: str
    mark_handle: str
    cells: Mapping[str, tuple[str, str]]
    section_mm: tuple[int, int] | None
    header_handle: str
    title: str | None = None
    title_handle: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


def read_beam_tables(sheet: Sheet) -> tuple[BeamTableRow, ...]:
    texts = [entity for entity in sheet.texts() if abs(entity.text.rotation_deg % 360.0) <= 1.0]
    rows: list[BeamTableRow] = []
    for header in texts:
        if not HEADER_MARK_RE.match(header.text.value.strip()):
            continue
        height = header.text.height
        y = header.text.center[1]
        line = [entity for entity in texts if entity is not header and abs(entity.text.center[1] - y) <= 0.5 * height]
        columns = {
            name: entity.text.center[0]
            for name, words in COLUMN_WORDS
            for entity in line
            if any(word in entity.text.value for word in words)
        }
        if len(columns) < 2:
            continue
        xs = sorted([header.text.center[0], *columns.values()])
        pitch = min((b - a for a, b in zip(xs, xs[1:])), default=height) / 2.0
        title = next(
            (entity for entity in sorted(texts, key=lambda item: item.text.center[1])
             if "表" in entity.text.value and 0 < entity.text.center[1] - y <= 3.0 * height
             and abs(entity.text.center[0] - header.text.center[0]) <= xs[-1] - xs[0]),
            None,
        )
        marks = sorted(
            (entity for entity in texts
             if BEAM_MARK_RE.match(entity.text.value.strip()) and abs(entity.text.center[0] - header.text.center[0]) <= pitch
             and 0 < y - entity.text.center[1] <= MAX_ROWS * height),
            key=lambda entity: -entity.text.center[1],
        )
        for mark in marks:
            cells: dict[str, tuple[str, str]] = {}
            row_y = mark.text.center[1]
            for name, x in columns.items():
                cell = _cell(texts, x, row_y, pitch, 0.5 * mark.text.height)
                if cell is not None:
                    value = cell.text.spec[1] if name in REBAR_COLUMNS else cell.text.value
                    cells[name] = (value.strip(), owner_handle(cell))
            section = SECTION_RE.search(cells["section"][0]) if "section" in cells else None
            rows.append(BeamTableRow(
                drawing_id=sheet.drawing_id, mark=mark.text.value.strip(), mark_handle=owner_handle(mark),
                cells=FrozenMap(cells), section_mm=(int(section.group(1)), int(section.group(2))) if section else None,
                header_handle=owner_handle(header), title=title.text.value.strip() if title else None,
                title_handle=owner_handle(title) if title else None,
            ))
    return tuple(rows)


def _cell(texts: list[Entity], x: float, y: float, reach: float, tol: float) -> Entity | None:
    near = [
        (abs(entity.text.center[0] - x), entity.handle, entity) for entity in texts
        if abs(entity.text.center[1] - y) <= tol and abs(entity.text.center[0] - x) <= reach
    ]
    return min(near)[2] if near else None


__all__ = ["BeamTableRow", "read_beam_tables"]
