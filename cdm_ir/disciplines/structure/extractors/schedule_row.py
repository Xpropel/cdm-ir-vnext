"""结构表邻域行提取器：层高表 / 柱梯 / 柱表格子投影。

层高表与柱梯仍再导出 ``observations.storey_heights``，不改合成优先级。
柱表只读 ``table_extractor`` 已写出的 ``row`` / ``col`` 格子，不扫平面、
不就近赋号、不新写 CAD 解析。LLM 表义仍是 ``reading.schedules``。
墙身表无表头则 0 行。
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.dialects import get_dialect_pack
from cdm_ir.observations.storey_heights import (
    _harvest_column_ladder,
    _harvest_storey_table,
)

MANIFEST = {
    "id": "structure_schedule_row_extractor",
    "title": "结构表行提取器",
    "discipline": "structure",
    "grammar_layer": "discipline_notation",
    "grammar_layers": ("discipline_notation",),
    "depends_on": ("documents",),
    "consumes": ("documents",),
    "emits": "schedule_row",
    "emits_artifact": "storey_height_table_rows",
    "code_paths": ("cdm_ir/disciplines/structure/extractors/schedule_row.py",),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "harvest_storey_table",
}

# 单表硬帽来自方言包 ``schedule_row_cap``。None = 不封顶（国标空包）。boxia 是该院柱表上界（4 号 × 2 段）。多出来记 unresolved，不猜。
_HEADER_NAME = "柱名"
_WALL_HEADERS = ("墙身", "墙厚")
_MARK_RE = re.compile(
    r"^(?=.*\d)(?:[A-Za-z]{1,8}|[柱墙梁板][A-Za-z]{0,4})[A-Za-z0-9_-]*$"
)
_PROFILE_RE = re.compile(r"^\d+\s*[xX×]\s*\d+$")
_ELEVATION_RANGE_RE = re.compile(
    r"(?:基础顶|[-−]?\d+\.\d{2,3})\s*[~～]\s*[-−]?\d+\.\d{2,3}"
)


def harvest_storey_table(documents_dir: Path) -> dict[str, Any]:
    """从层高表标准块邻域收割行。"""

    return _harvest_storey_table(documents_dir)


def harvest_column_ladder(documents_dir: Path) -> dict[str, Any]:
    """从图名柱梯收割段。不新写解析。"""

    return _harvest_column_ladder(documents_dir)


def harvest_column_schedule(
    table_observation: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """从 ``table_extractor`` 格子收柱表行。不扫平面、不立构件。"""

    rows: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for table in _iter_tables(table_observation):
        harvested, extra = _harvest_one_column_table(table)
        rows.extend(harvested)
        unresolved.extend(extra)
    return {
        "status": "harvested" if rows else "missing",
        "rows": rows,
        "unresolved": unresolved,
    }


def harvest_wall_schedule(
    table_observation: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """墙身表：无「墙身」/「墙厚」表头则 0 行。本波不发明墙身行。"""

    for table in _iter_tables(table_observation):
        texts = [_compact(cell.get("text")) for cell in (table.get("cells") or ())]
        if any(any(token in text for token in _WALL_HEADERS) for text in texts):
            return {"status": "missing", "rows": []}
    return {"status": "missing", "rows": []}


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[Any]:
    """给效果展示器：只交已写出的世界坐标框。不交层高/标高数字。"""

    from cdm_ir.disciplines.structure.extractors.preview import (
        schedule_row_preview_geometry,
    )

    return schedule_row_preview_geometry(observation, sheet=sheet)


def _iter_tables(
    observation: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> Iterable[Mapping[str, Any]]:
    if isinstance(observation, Sequence) and not isinstance(
        observation, (str, bytes, Mapping)
    ):
        for item in observation:
            yield from _iter_tables(item)
        return
    if observation.get("cells") is not None and "tables" not in observation:
        yield observation
        return
    for table in observation.get("tables") or ():
        if isinstance(table, Mapping):
            yield table


def _harvest_one_column_table(
    table: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cells = [item for item in (table.get("cells") or ()) if isinstance(item, Mapping)]
    if not _is_column_schedule_table(cells):
        return [], []
    header_row = _header_row_index(cells, _HEADER_NAME)
    if header_row is None:
        return [], []

    by_row: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    for cell in cells:
        row = _int_or_none(cell.get("row"))
        if row is None or row == header_row:
            continue
        by_row[row].append(cell)

    harvested: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    last_mark = ""
    last_mark_cell: Mapping[str, Any] | None = None
    for row_index in _body_row_order(header_row, by_row):
        band = by_row[row_index]
        marks = [cell for cell in band if _is_member_mark(cell)]
        elevations = [cell for cell in band if _is_elevation_range(cell)]
        sections = [cell for cell in band if _is_section_text(cell)]
        others = [
            cell
            for cell in band
            if cell not in marks and cell not in elevations and cell not in sections
        ]
        if marks:
            last_mark = _cell_text(marks[0])
            last_mark_cell = marks[0]
        if not last_mark or not elevations:
            continue
        elevations_sorted = _stable_cells(elevations)
        sections_sorted = _stable_cells(sections)
        for index, elev_cell in enumerate(elevations_sorted):
            elev_text = _cell_text(elev_cell)
            key = (last_mark, elev_text)
            if key in seen:
                continue
            seen.add(key)
            section_cell = (
                sections_sorted[index]
                if index < len(sections_sorted)
                else (sections_sorted[0] if sections_sorted else None)
            )
            quoted = [_cell_text(cell) for cell in _stable_cells(others) if _cell_text(cell)]
            refs = _evidence_refs(
                ([last_mark_cell] if last_mark_cell is not None else [])
                + [elev_cell]
                + ([section_cell] if section_cell is not None else [])
                + others
            )
            harvested.append(
                {
                    "kind": "column_schedule_row",
                    "column_mark": last_mark,
                    "elevation_range_text": elev_text,
                    "section_text": (
                        _cell_text(section_cell) if section_cell is not None else None
                    ),
                    "quoted_text": quoted,
                    "evidence_refs": refs,
                    "derivation": {
                        "method": "column_schedule_row_from_table_cells",
                        "creates_building_object": False,
                    },
                }
            )

    row_cap = get_dialect_pack().schedule_row_cap
    if row_cap is None or len(harvested) <= row_cap:
        return harvested, []
    extra = [
        {
            "reason": "row_cap",
            "column_mark": item.get("column_mark"),
            "elevation_range_text": item.get("elevation_range_text"),
        }
        for item in harvested[row_cap:]
    ]
    return harvested[:row_cap], extra


def _is_column_schedule_table(cells: Sequence[Mapping[str, Any]]) -> bool:
    texts = [_compact(cell.get("text")) for cell in cells]
    has_name = _HEADER_NAME in texts
    has_elevation = any(text == "标高" or text.startswith("标高") for text in texts)
    has_section = any(_is_bxh_header(text) for text in texts)
    return has_name and has_elevation and has_section


def _is_bxh_header(compact: str) -> bool:
    folded = compact.replace("×", "x").replace("X", "x")
    return folded == "bxh" or folded.startswith("bxh")


def _header_row_index(
    cells: Sequence[Mapping[str, Any]], header: str
) -> int | None:
    for cell in cells:
        if _compact(cell.get("text")) == header:
            return _int_or_none(cell.get("row"))
    return None


def _body_row_order(header_row: int, by_row: Mapping[int, object]) -> list[int]:
    """从表头走进表身：表头在下则行号递减，在上则递增。"""

    rows = list(by_row)
    if rows and all(index < header_row for index in rows):
        return sorted(rows, reverse=True)
    if rows and all(index > header_row for index in rows):
        return sorted(rows)
    return sorted(rows, key=lambda index: (abs(index - header_row), index))


def _is_member_mark(cell: Mapping[str, Any]) -> bool:
    return bool(_MARK_RE.fullmatch(_compact(cell.get("text"))))


def _is_section_text(cell: Mapping[str, Any]) -> bool:
    return bool(_PROFILE_RE.fullmatch(_compact(cell.get("text"))))


def _is_elevation_range(cell: Mapping[str, Any]) -> bool:
    return bool(_ELEVATION_RANGE_RE.search(str(cell.get("text") or "")))


def _stable_cells(cells: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    def key(cell: Mapping[str, Any]) -> tuple[float, float, int, str]:
        bbox = cell.get("bbox")
        if isinstance(bbox, Sequence) and len(bbox) >= 2:
            y = float(bbox[1])
            x = float(bbox[0])
        else:
            y = 0.0
            x = 0.0
        col = _int_or_none(cell.get("col"))
        return (y, x, col if col is not None else 0, str(cell.get("handle") or ""))

    return sorted(cells, key=key)


def _evidence_refs(cells: Sequence[Mapping[str, Any] | None]) -> list[str]:
    refs: list[str] = []
    for cell in cells:
        if cell is None:
            continue
        source = cell.get("source_record_id")
        if source:
            text = str(source)
        else:
            handle = cell.get("handle")
            text = f"cad:{handle}" if handle else ""
        if text and text not in refs:
            refs.append(text)
    return refs


def _cell_text(cell: Mapping[str, Any]) -> str:
    return str(cell.get("text") or "").strip()


def _compact(value: object) -> str:
    return "".join(str(value or "").split())


def _int_or_none(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
