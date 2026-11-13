"""Pointing a plan review at the shear-wall tool.

A plan sentence on walls (wall bars, wall columns, ladder bars, a wall's cover) holds for walls
the drawings mark, so a review checks it against them: ``extract.structure_wall_band_extractor``
reads them from the project's wall sheets, picked by the wall task's own sheet rule
(``assist_tasks.shear_wall_sheet``): sheets with a plan or table titled as walls (marks,
thicknesses, the wall table) first, then plans drawing the same walls. Once the wall tool's
model reading is stored, a review gets the verified walls themselves (``wall_evidence``) and
is pointed only at the wall sheets the reading leaves out; a plan practice sized by 墙厚 in a
plan naming none of them is bound to no wall (``unbound_sizes``).
"""

from __future__ import annotations

import re
import threading
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from cdm_ir.capabilities.drawing_scope import DRAWING_IDS_FIELD, DRAWING_IDS_MAX
from cdm_ir.review.evidence_boxes import drawing_catalog

WALL_TOOL = "extract.structure_wall_band_extractor"
# The requirement reader's members that are walls or parts of one.
WALL_KINDS = frozenset({"wall", "outer_wall", "basement_wall", "pool_wall", "hidden_column", "hidden_beam", "coupling_beam"})
WALL_FACTS_MAX = 8  # walls listed with a plan check, one per drawing and mark
HANDLES_LISTED = 3
_LEVEL = re.compile(r"^(.*?\d\s*m)(?![a-zA-Z])")  # 基础顶面至标高-0.050m处… → 基础顶面至标高-0.050m
_THICKNESS_KEY = re.compile(r"厚")
# A practice sized by the wall it is used on (长度等于墙厚减2mm, 墙厚+50); not a member sized 墙厚×200 or 3/4墙厚.
_SIZED_BY_WALL = re.compile(r"(?:等于|同)\s*墙体?厚度?|墙体?厚度?\s*(?:减|加|[-−－+＋]\s*\d)")
_UNREAD_WALLS = re.compile(r"砌体|砌块|填充墙|砖")  # walls the wall tool does not read
_WALL_WORD = re.compile(r"墙|壁")
_SENTENCE = re.compile(r"[^。；;！!？?\n]+")
_COMMA = re.compile(r"[，,]")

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


def wall_hints(compiler_outputs_dir: Any, *, said: str, besides: Iterable[str] = ()) -> list[dict[str, Any]]:
    """A next hint calling the wall tool on the project's wall sheets (the titled ones, else the
    others; DRAWING_IDS_MAX at most) for a plan that ``said`` something of walls, naming the other
    wall sheets; [] without wall sheets. With ``besides`` (the drawings whose verified walls the
    caller already gives) only the titled sheets left out, [] when none is."""

    titled, drawn = wall_sheets(compiler_outputs_dir)
    covered = {str(drawing).upper() for drawing in besides}
    if covered:
        titled, drawn = tuple(drawing for drawing in titled if drawing.upper() not in covered), ()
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


def wall_facts(overlay: Any, project_ref: str, compiler_outputs_dir: Any) -> list[dict[str, Any]]:
    """The walls the wall tool's stored model reading verified (never asks for a reading), one per
    drawing and mark, WALL_FACTS_MAX at most: thickness, the level band of the view or table
    giving it, the wall table's other columns (the bars) and a few CAD handles; [] when none."""

    from cdm_ir.capabilities.member_recognition import handles_of, mark_of, task_rows
    from cdm_ir.disciplines.structure.extractors.readers.sheet_members import SHEAR_WALL_TASK_ID

    rows = [row for row in task_rows(overlay, SHEAR_WALL_TASK_ID, project_ref) if row.get("drawing_id")]
    walls: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    tables: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    views: dict[str, list[str]] = {}
    for row in rows:
        drawing, mark = str(row["drawing_id"]).upper(), mark_of(row)
        if row.get("view"):
            views.setdefault(drawing, []).append(str(row["view"]))
        if not mark:
            continue
        if row.get("category") == "wall":
            walls.setdefault((drawing, mark), []).append(row)
        elif row.get("category") == "table_row" and isinstance(row.get("values"), Mapping):
            tables.setdefault((drawing, mark), []).append(row)
    tables = {
        key: found for key, found in tables.items()
        if key in walls or any(_THICKNESS_KEY.search(str(name)) for row in found for name in row["values"])
    }
    if not walls and not tables:
        return []
    catalog = drawing_catalog(compiler_outputs_dir)

    def number(drawing: str) -> str:
        info = catalog.get(drawing)
        return info.number if info is not None and info.number else ""

    facts: list[dict[str, Any]] = []
    for drawing, mark in sorted({*walls, *tables}, key=lambda key: (_natural(number(key[0]) or f"~{key[0]}"), _natural(key[1]))):
        segments, table = walls.get((drawing, mark), []), tables.get((drawing, mark), [])
        fact: dict[str, Any] = {"mark": str((segments or table)[0].get("mark") or mark), "drawing_id": drawing}
        if number(drawing):
            fact["drawing"] = number(drawing)
        thickness = Counter(row.get("thickness_mm") or row.get("table_thickness_mm") for row in segments)
        thickness.pop(None, None)
        if thickness:
            fact["thickness_mm"] = thickness.most_common(1)[0][0]
        level = _level([str(row.get("view") or "") for row in segments] + views.get(drawing, []))
        if level:
            fact["level"] = level
        if segments:
            fact["segments"] = len(segments)
        fact["table"] = [
            {key: str(value) for key, value in row["values"].items() if value not in (None, "")} for row in table[:2]
        ]
        if not fact["table"]:
            del fact["table"]
        cited = segments or table
        fact["handles"] = sorted(handles_of(cited[0].get("evidence_refs") or (), drawing))[:HANDLES_LISTED]
        facts.append(fact)
    return facts[:WALL_FACTS_MAX]


def wall_evidence(
    compiler_outputs_dir: Any, overlay: Any, project_ref: str, *, said: str,
) -> tuple[list[dict[str, Any]], str, list[dict[str, Any]]]:
    """For a plan check that ``said`` something of walls: the verified walls (``wall_facts``, for
    ``data.walls``), the warning that says what they are for ("" without them), and the next hint
    for the wall sheets they leave out (``wall_hints``)."""

    facts = wall_facts(overlay, project_ref, compiler_outputs_dir)
    hints = wall_hints(compiler_outputs_dir, said=said, besides={fact["drawing_id"] for fact in facts})
    if not facts:
        return [], "", hints
    note = (
        f"{said}：data.walls 是墙工具已核对的图纸墙（墙号、墙厚、标高段、墙表各列、图号与句柄），"
        "据此核对方案写的墙做法与具体墙是否相符，记问题时引用其图号与句柄，不必再调墙工具。"
    )
    return facts, note, hints


def unbound_sizes(paragraphs: Iterable[tuple[str, str]], walls: Iterable[Mapping[str, Any]]) -> list[tuple[str, str, str]]:
    """(paragraph id, sentence, clause) of the plan paragraphs (id, text) sizing a practice by the thickness of
    the wall it is used on, the clause with the one before it (what is sized), when the plan names none of the
    verified ``walls`` (``wall_facts``) by mark or thickness: the practice holds for no wall the drawings mark."""

    walls = [wall for wall in walls if wall.get("mark")]
    paragraphs = [(str(paragraph), str(text or "")) for paragraph, text in paragraphs]
    if not walls or any(_names_wall(text, walls) for _paragraph, text in paragraphs):
        return []
    found: list[tuple[str, str, str]] = []
    for paragraph, text in paragraphs:
        for sentence in _SENTENCE.findall(text):
            match = _SIZED_BY_WALL.search(sentence)
            if match is None or _UNREAD_WALLS.search(sentence):
                continue
            commas = [comma.end() for comma in _COMMA.finditer(sentence, 0, match.start())]
            after = _COMMA.search(sentence, match.end())
            clause = sentence[commas[-2] if len(commas) > 1 else 0:after.start() if after else len(sentence)]
            found.append((paragraph, sentence.strip(), clause.strip()))
            break
    return found


def _names_wall(text: str, walls: Iterable[Mapping[str, Any]]) -> bool:
    """The text names one of ``walls``: its mark (Q-1 as Q1), or its thickness by 厚 in a sentence on walls (墙, 池壁)."""

    folded = re.sub(r"(?<=[A-Za-z])[\s\-－—–_]+(?=\d)", "", text).upper()
    for wall in walls:
        mark = re.sub(r"[\s\-－—–_]|[（(].*", "", str(wall["mark"])).upper()
        if mark and re.search(rf"(?<![A-Z\d]){re.escape(mark)}(?!\d)", folded):
            return True
        try:
            thickness = float(wall.get("thickness_mm") or 0)
        except (TypeError, ValueError):
            continue
        if thickness and thickness.is_integer():
            size = int(thickness)
            said = re.compile(rf"(?<!\d){size}\s*(?:mm|毫米)?\s*厚|厚度?\s*(?:为|是|[:：=])?\s*{size}(?![\d.])")
            if any(_WALL_WORD.search(sentence) and said.search(sentence) for sentence in _SENTENCE.findall(text)):
                return True
    return False


def project_ref_of(scope: Any) -> str:
    value = scope.get("project_ref") if isinstance(scope, Mapping) else getattr(scope, "project_ref", None)
    return str(value or "").strip()


def _level(views: Iterable[str]) -> str:
    for view in views:
        match = _LEVEL.match(view)
        if match:
            return match.group(1).strip()
    return ""


def _natural(mark: str) -> tuple[Any, ...]:
    return tuple(int(part) if part.isdigit() else part for part in re.split(r"(\d+)", mark))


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


__all__ = [
    "WALL_FACTS_MAX",
    "WALL_KINDS",
    "WALL_TOOL",
    "project_ref_of",
    "unbound_sizes",
    "wall_class",
    "wall_evidence",
    "wall_facts",
    "wall_hints",
    "wall_sheets",
]
