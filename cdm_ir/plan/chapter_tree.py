"""Chapter tree + paragraph offsets over NFKC plan text."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from .normalize import normalize_plan_text


HEADING_RE = re.compile(r"^(\d+(?:\.\d+)*)\s+(\S.*)$")
ATX_RE = re.compile(r"^(#{1,6})\s+(\S.*)$")
TABLE_LINE_SENTINEL = "\x1fTABLE\x1f"
PARAGRAPH_FACT_LIMIT = 2048


@dataclass
class PlanParagraph:
    paragraph_id: str
    section_path: str
    char_start: int
    char_end: int
    text: str
    source: str = "body"


@dataclass
class PlanSection:
    section_id: str
    path: str
    title: str
    level: int
    parent_path: str
    char_start: int
    char_end: int
    paragraph_ids: list[str] = field(default_factory=list)


@dataclass
class PlanTable:
    table_id: str
    section_path: str
    rows: list[list[str]]


@dataclass
class ParsedPlan:
    title: str
    normalized_text: str
    sections: list[PlanSection]
    paragraphs: list[PlanParagraph]
    tables: list[PlanTable]
    warnings: list[str]
    parse_status: str
    drawing_mentions: list[str]


def section_stable_id(entry_id: str, path: str) -> str:
    return hashlib.sha256(f"{entry_id}{path}".encode("utf-8")).hexdigest()[:16]


def paragraph_stable_id(entry_id: str, path: str, char_start: int) -> str:
    return hashlib.sha256(
        f"{entry_id}{path}:{char_start}".encode("utf-8")
    ).hexdigest()[:16]


def build_chapter_tree(
    text: str,
    *,
    entry_id: str,
    extra_warnings: list[str] | None = None,
    tables: list[PlanTable] | None = None,
    parse_status: str = "ok",
) -> ParsedPlan:
    normalized = normalize_plan_text(text)
    sections: list[PlanSection] = []
    paragraphs: list[PlanParagraph] = []
    by_path: dict[str, PlanSection] = {}
    title = ""
    current_path = ""
    for line, start, end in _iter_lines(normalized):
        source = "body"
        if line.startswith(TABLE_LINE_SENTINEL):
            source = "table"
            start += len(TABLE_LINE_SENTINEL)
            line = line[len(TABLE_LINE_SENTINEL):]
            end = start + len(line)
        heading = None if source == "table" else _heading(line)
        if heading is None:
            if not line.strip():
                continue
            if not title:
                title = line.strip()[:80]
            if not current_path and not sections:
                paragraphs.append(_paragraph(entry_id, "", start, end, line.strip(), "preamble"))
                continue
            paragraphs.append(
                _paragraph(entry_id, current_path or "", start, end, line.strip(), source)
            )
            continue
        path, remainder, level = heading
        parent = _parent_path(path)
        section = PlanSection(
            section_id=section_stable_id(entry_id, path),
            path=path,
            title=(remainder or path)[:80],
            level=level,
            parent_path=parent,
            char_start=start,
            char_end=end,
        )
        sections.append(section)
        by_path[path] = section
        current_path = path
        if not title:
            title = remainder[:80] if remainder else path
        if remainder:
            rel_start = start + line.find(remainder)
            paragraphs.append(
                _paragraph(entry_id, path, rel_start, rel_start + len(remainder), remainder, "heading")
            )
    _attach_paragraphs(sections, paragraphs)
    _close_section_spans(sections, len(normalized))
    warnings = list(extra_warnings or [])
    return ParsedPlan(
        title=title or "未命名方案",
        normalized_text=normalized,
        sections=sections,
        paragraphs=paragraphs,
        tables=list(tables or []),
        warnings=warnings,
        parse_status=parse_status,
        drawing_mentions=[],
    )


def _paragraph(
    entry_id: str,
    path: str,
    start: int,
    end: int,
    text: str,
    source: str,
) -> PlanParagraph:
    clipped = text if len(text) <= PARAGRAPH_FACT_LIMIT else text[:PARAGRAPH_FACT_LIMIT]
    return PlanParagraph(
        paragraph_id=paragraph_stable_id(entry_id, path, start),
        section_path=path,
        char_start=start,
        char_end=end,
        text=clipped,
        source=source,
    )


def _heading(line: str) -> tuple[str, str, int] | None:
    atx = ATX_RE.match(line)
    if atx:
        level = len(atx.group(1))
        title = atx.group(2).strip()
        path = ".".join(str(index) for index in range(1, level + 1))
        return path, title, level
    numbered = HEADING_RE.match(line)
    if numbered:
        path = numbered.group(1)
        remainder = numbered.group(2).strip()
        return path, remainder, path.count(".") + 1
    return None


def _parent_path(path: str) -> str:
    if "." not in path:
        return ""
    return path.rsplit(".", 1)[0]


def _iter_lines(text: str) -> list[tuple[str, int, int]]:
    rows: list[tuple[str, int, int]] = []
    pos = 0
    length = len(text)
    while pos <= length:
        newline = text.find("\n", pos)
        if newline < 0:
            rows.append((text[pos:], pos, length))
            break
        rows.append((text[pos:newline], pos, newline))
        pos = newline + 1
        if pos == length:
            break
    return rows


def _attach_paragraphs(sections: list[PlanSection], paragraphs: list[PlanParagraph]) -> None:
    by_path = {item.path: item for item in sections}
    for paragraph in paragraphs:
        section = by_path.get(paragraph.section_path)
        if section is None:
            continue
        section.paragraph_ids.append(paragraph.paragraph_id)
        if paragraph.char_end > section.char_end:
            section.char_end = paragraph.char_end


def _close_section_spans(sections: list[PlanSection], text_len: int) -> None:
    ordered = sorted(sections, key=lambda item: (item.char_start, item.level))
    for index, section in enumerate(ordered):
        nxt = next(
            (
                other.char_start
                for other in ordered[index + 1:]
                if other.level <= section.level
            ),
            text_len,
        )
        if section.char_end < nxt:
            section.char_end = nxt


def parsed_to_dict(plan: ParsedPlan) -> dict[str, Any]:
    return {
        "title": plan.title,
        "normalized_text": plan.normalized_text,
        "sections": [item.__dict__ for item in plan.sections],
        "paragraphs": [item.__dict__ for item in plan.paragraphs],
        "tables": [item.__dict__ for item in plan.tables],
        "warnings": list(plan.warnings),
        "parse_status": plan.parse_status,
        "drawing_mentions": list(plan.drawing_mentions),
    }
