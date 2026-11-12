"""Pointing a plan review at the shear-wall tool.

A plan sentence on walls (wall bars, wall columns, ladder bars, a wall's cover) holds for walls
the drawings mark, so a review checks it against them: ``extract.structure_wall_band_extractor``
reads them from the project's wall sheets, picked by the wall task's own sheet rule
(``assist_tasks.shear_wall_sheet``): sheets with a plan or table titled as walls (marks,
thicknesses, the wall table) first, then plans drawing the same walls.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from cdm_ir.capabilities.drawing_scope import DRAWING_IDS_FIELD, DRAWING_IDS_MAX
from cdm_ir.review.evidence_boxes import drawing_catalog

WALL_TOOL = "extract.structure_wall_band_extractor"
# The requirement reader's members that are walls or parts of one.
WALL_KINDS = frozenset({"wall", "outer_wall", "basement_wall", "pool_wall", "hidden_column", "hidden_beam", "coupling_beam"})

_PORTS: dict[str, Any] = {}
_LOCK = threading.Lock()


def wall_class(object_class: Any) -> bool:
    """A drawing candidate's object class naming a wall or a part of one (wall, basement_wall, wall_opening)."""

    return "wall" in str(object_class or "").casefold()


def wall_sheets(compiler_outputs_dir: Any) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(sheets titled as walls, the other sheets the wall task reads) as drawing ids in catalog order."""

    port = _port(compiler_outputs_dir)
    if port is None:
        return (), ()
    from cdm_ir.disciplines.structure.recognition.assist_tasks import shear_wall_sheet, sheet_views, wall_sheet

    try:
        drawings = port.drawing_ids()
        titled = tuple(drawing for drawing in drawings if wall_sheet(sheet_views(port, drawing)))
        drawn = tuple(drawing for drawing in drawings if drawing not in titled and shear_wall_sheet(port, drawing))
    except Exception:  # noqa: BLE001 - sheets that cannot be read point at no wall sheet
        return (), ()
    return titled, drawn


def wall_hints(compiler_outputs_dir: Any, *, said: str) -> list[dict[str, Any]]:
    """A next hint calling the wall tool on the project's wall sheets (the titled ones, else the
    others; DRAWING_IDS_MAX at most) for a plan that ``said`` something of walls, naming the other
    wall sheets; [] without wall sheets."""

    titled, drawn = wall_sheets(compiler_outputs_dir)
    sheets = (*titled, *drawn)
    if not sheets:
        return []
    first = list((titled or drawn)[:DRAWING_IDS_MAX])
    catalog = drawing_catalog(compiler_outputs_dir)

    def label(drawing: str) -> str:
        info = catalog.get(drawing)
        return info.number if info is not None and info.number else drawing

    rest = [label(drawing) for drawing in sheets if drawing not in first]
    why = (
        f"{said}：{'、'.join(label(drawing) for drawing in first)} 画有本工程的剪力墙，调墙工具取已核对的墙"
        "（墙号、墙厚、所在标高段与起止轴线）作图纸墙对象，核对方案有没有写到具体墙"
    )
    if rest:
        why += f"；其余画墙的图 {'、'.join(rest)} 需要时再分批调"
    return [{"tool": WALL_TOOL, "why": why, "args": {DRAWING_IDS_FIELD: first}}]


def _port(compiler_outputs_dir: Any) -> Any | None:
    if not compiler_outputs_dir:
        return None
    from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort

    key = str(Path(compiler_outputs_dir).expanduser().resolve())
    with _LOCK:
        port = _PORTS.get(key)
        if port is None:
            port = _PORTS[key] = CompilerSheetEntityPort(key)
    return port if port.available else None


__all__ = ["WALL_KINDS", "WALL_TOOL", "wall_class", "wall_hints", "wall_sheets"]
