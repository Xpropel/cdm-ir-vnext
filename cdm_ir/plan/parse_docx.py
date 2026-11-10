"""Parse .docx via python-docx. Heading* + numbered lines; tables as row candidates."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from .chapter_tree import (
    HEADING_RE,
    TABLE_LINE_SENTINEL,
    ParsedPlan,
    PlanTable,
    build_chapter_tree,
    section_stable_id,
)
from .normalize import normalize_plan_text


HEADER_HINTS = (
    ("编号", "member_mark"),
    ("强度", "concrete_grade"),
    ("截面", "section_mm"),
    ("间距", "stirrup"),
    ("标高", "top_elevation"),
    ("板厚", "slab_thickness"),
    ("层高", "storey_height"),
    ("支模", "formwork_height"),
    ("步距", "prop_step"),
    ("立杆", "prop_spacing"),
)
_HEADER_VALUE_LABELS = (
    ("层高", "层高", "m"),
    ("结构标高", "结构标高", "m"),
    ("支模", "支模高度", "m"),
    ("步距", "步距", "m"),
    ("立杆", "立杆间距", "m"),
)
_SKIP_HEADERS = ("序号", "编号")


def parse_docx_bytes(data: bytes, *, entry_id: str) -> ParsedPlan:
    try:
        from docx import Document
        from docx.oxml.table import CT_Tbl
        from docx.oxml.text.paragraph import CT_P
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as error:
        plan = build_chapter_tree("", entry_id=entry_id, parse_status="failed")
        plan.warnings.append("docx_library_missing")
        del error
        return plan
    try:
        document = Document(BytesIO(data))
    except Exception:
        plan = build_chapter_tree("", entry_id=entry_id, parse_status="failed")
        plan.warnings.append("docx_parse_failed")
        return plan
    lines: list[str] = []
    tables: list[PlanTable] = []
    current_path = ""
    table_index = 0
    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            paragraph = Paragraph(child, document)
            text = normalize_plan_text(paragraph.text or "").strip()
            if not text:
                continue
            style = str(getattr(getattr(paragraph, "style", None), "name", "") or "")
            if style.lower().startswith("heading") and not HEADING_RE.match(text):
                level = "".join(ch for ch in style if ch.isdigit()) or "1"
                emitted = f"{level} {text}"
            else:
                emitted = text
            heading = HEADING_RE.match(emitted)
            if heading:
                current_path = heading.group(1)
            lines.append(emitted)
            continue
        if not isinstance(child, CT_Tbl):
            continue
        table = Table(child, document)
        rows = [
            [normalize_plan_text(cell.text or "").strip() for cell in row.cells]
            for row in table.rows
        ]
        tables.append(PlanTable(
            table_id=section_stable_id(entry_id, f"table:{table_index}"),
            section_path=current_path,
            rows=rows,
        ))
        table_index += 1
        consumed_header = _is_header_row(rows[0]) if rows else False
        headers = rows[0] if consumed_header else []
        for row in rows[1 if consumed_header else 0:]:
            joined = _flatten_table_row(headers, row) if headers else " ".join(
                cell for cell in row if cell
            )
            if joined:
                lines.append(TABLE_LINE_SENTINEL + joined)
    body = "\n".join(lines)
    status = "ok" if body.strip() else "partial"
    return build_chapter_tree(
        body,
        entry_id=entry_id,
        tables=tables,
        parse_status=status,
    )


def parse_docx_path(path: str | Path, *, entry_id: str) -> ParsedPlan:
    return parse_docx_bytes(Path(path).read_bytes(), entry_id=entry_id)


def _is_header_row(cells: list[str]) -> bool:
    blob = "".join(cells)
    return any(token in blob for token, _kind in HEADER_HINTS)


def _flatten_table_row(headers: list[str], row: list[str]) -> str:
    storey = ""
    for header, cell in zip(headers, row):
        if "楼层" in header and cell:
            storey = cell
            break
    parts: list[str] = []
    if storey:
        parts.append(storey)
    for header, cell in zip(headers, row):
        if not cell or cell in {"—", "-", "/", "–"}:
            continue
        if "楼层" in header:
            continue
        if any(token in header for token in _SKIP_HEADERS) and cell.isdigit():
            continue
        tagged = False
        for token, label, unit in _HEADER_VALUE_LABELS:
            if token not in header:
                continue
            value = cell if cell.casefold().endswith(unit) else f"{cell}{unit}"
            parts.append(f"{label} {value}")
            tagged = True
            break
        if not tagged:
            parts.append(cell)
    return " ".join(parts)


def table_id_for(entry_id: str, index: int) -> str:
    return section_stable_id(entry_id, f"table:{index}")
