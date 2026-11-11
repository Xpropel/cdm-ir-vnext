"""Chapter tree + paragraph offsets over NFKC plan text."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from .headings import compact_text
from .normalize import normalize_plan_text


HEADING_RE = re.compile(r"^(\d+(?:\.\d+)*)\s+(\S.*)$")
ATX_RE = re.compile(r"^(#{1,6})\s+(\S.*)$")
TABLE_LINE_SENTINEL = "\x1fTABLE\x1f"
PARAGRAPH_FACT_LIMIT = 2048
# Bump whenever the same bytes would parse to different section paths or
# paragraph offsets; plan intake re-parses documents stamped with another value.
PLAN_PARSE_VERSION = 2
SECTION_LABEL_LIMIT = 80


@dataclass
class PlanParagraph:
    paragraph_id: str
    section_path: str
    char_start: int
    char_end: int
    text: str
    source: str = "body"
    section_label: str = ""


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
    # Heading as cited ("3.1混凝土质量要求") and its ancestry
    # ("三、施工部署/3.1混凝土质量要求").
    label: str = ""
    trail: str = ""


@dataclass
class PlanTable:
    table_id: str
    section_path: str
    rows: list[list[str]]


@dataclass
class PlanMedia:
    """Embedded pictures / drawn figures, which the text parse does not transcribe."""

    section_path: str
    # Paragraph just before the graphic; "" when the graphic opens the document.
    after_paragraph_id: str
    count: int
    # The embedded pictures among them (``images.ImageRef``); drawn shapes have none.
    images: tuple[Any, ...] = ()
    # (kind, text lines) of the drawn figures among them that hold text (see PlanFigure).
    figures: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class PlanFigure:
    """A drawn figure holding text that no picture transcript covers. ``kind`` "shapes":
    Word shapes and text boxes, their text-box lines in ``texts`` (plan text, read as
    written); "chart" or "diagram" (SmartArt): their text sits in another part of the file
    and is not read (``texts`` empty). The drawing itself (lines, arrows, layout) is never read."""

    figure_id: str
    section_path: str
    # Paragraph just before the figure; "" when it opens the document.
    after_paragraph_id: str
    kind: str
    texts: tuple[str, ...] = ()


def figure_id_for(entry_id: str, ordinal: int) -> str:
    """``fig:`` and 16 hex digits, by the figure's place among the plan's figures."""

    return "fig:" + section_stable_id(entry_id, f"figure:{ordinal}")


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
    media: list[PlanMedia] = field(default_factory=list)
    # ``images.PlanImageAnchor`` per embedded body picture, in reading order (.docx only).
    image_anchors: list[Any] = field(default_factory=list)
    # The body's drawn figures that hold text, in reading order (.docx only).
    figures: list[PlanFigure] = field(default_factory=list)


@dataclass
class _Heading:
    level: int
    number: tuple[int, ...]
    title: str
    label: str
    start: int
    end: int


@dataclass
class _Block:
    start: int
    end: int
    text: str
    source: str
    owner: int


def section_stable_id(entry_id: str, path: str) -> str:
    return hashlib.sha256(f"{entry_id}{path}".encode("utf-8")).hexdigest()[:16]


def paragraph_stable_id(entry_id: str, path: str, char_start: int) -> str:
    return hashlib.sha256(
        f"{entry_id}{path}:{char_start}".encode("utf-8")
    ).hexdigest()[:16]


class PlanTreeBuilder:
    """Headings and text blocks in reading order; section paths are assigned at build()."""

    def __init__(self, entry_id: str) -> None:
        self.entry_id = entry_id
        self._parts: list[str] = []
        self._offset = 0
        self._headings: list[_Heading] = []
        self._blocks: list[_Block] = []
        self._tables: list[tuple[int, list[list[str]]]] = []
        self._media: list[tuple[int, int, int, tuple[Any, ...], tuple[tuple[str, tuple[str, ...]], ...]]] = []

    def add_heading(
        self,
        text: str,
        *,
        level: int,
        number: tuple[int, ...] = (),
        title: str = "",
        label: str = "",
    ) -> None:
        start, end = self._append(text)
        self._headings.append(_Heading(
            level=max(1, int(level)),
            number=tuple(number),
            title=(title or text)[:SECTION_LABEL_LIMIT],
            label=(label or text)[:SECTION_LABEL_LIMIT],
            start=start,
            end=end,
        ))
        self._blocks.append(_Block(start, end, text, "heading", len(self._headings) - 1))

    def add_text(self, text: str, *, source: str = "body") -> None:
        start, end = self._append(text)
        self._blocks.append(_Block(start, end, text, source, len(self._headings) - 1))

    def add_table(self, rows: list[list[str]]) -> None:
        self._tables.append((len(self._headings) - 1, rows))

    def add_media(
        self,
        count: int,
        images: tuple[Any, ...] = (),
        figures: tuple[tuple[str, tuple[str, ...]], ...] = (),
    ) -> None:
        if count > 0:
            self._media.append(
                (len(self._headings) - 1, len(self._blocks) - 1, int(count), tuple(images), tuple(figures))
            )

    @property
    def heading_count(self) -> int:
        return len(self._headings)

    def build(
        self,
        *,
        title: str = "",
        warnings: list[str] | None = None,
        parse_status: str = "ok",
    ) -> ParsedPlan:
        plan, paths = _assemble(
            "\n".join(self._parts),
            entry_id=self.entry_id,
            headings=self._headings,
            blocks=self._blocks,
            title=title,
            warnings=warnings,
            parse_status=parse_status,
        )
        plan.tables = [
            PlanTable(
                table_id=section_stable_id(self.entry_id, f"table:{index}"),
                section_path=paths[owner] if owner >= 0 else "",
                rows=rows,
            )
            for index, (owner, rows) in enumerate(self._tables)
        ]
        plan.media = [
            PlanMedia(
                section_path=paths[owner] if owner >= 0 else "",
                after_paragraph_id=plan.paragraphs[block].paragraph_id if block >= 0 else "",
                count=count,
                images=images,
                figures=figures,
            )
            for owner, block, count, images, figures in self._media
        ]
        plan.figures = [
            PlanFigure(
                figure_id=figure_id_for(self.entry_id, ordinal),
                section_path=media.section_path,
                after_paragraph_id=media.after_paragraph_id,
                kind=kind,
                texts=texts,
            )
            for ordinal, (media, (kind, texts)) in enumerate(
                (media, figure) for media in plan.media for figure in media.figures
            )
        ]
        return plan

    def _append(self, text: str) -> tuple[int, int]:
        start = self._offset
        self._parts.append(text)
        self._offset = start + len(text) + 1
        return start, start + len(text)


def build_chapter_tree(
    text: str,
    *,
    entry_id: str,
    extra_warnings: list[str] | None = None,
    tables: list[PlanTable] | None = None,
    parse_status: str = "ok",
) -> ParsedPlan:
    """Plain-text plans: "3.1 标题" and Markdown "## 标题" lines open sections."""

    normalized = normalize_plan_text(text)
    headings: list[_Heading] = []
    blocks: list[_Block] = []
    for line, start, end in _iter_lines(normalized):
        source = "body"
        if line.startswith(TABLE_LINE_SENTINEL):
            source = "table"
            start += len(TABLE_LINE_SENTINEL)
            line = line[len(TABLE_LINE_SENTINEL):]
            end = start + len(line)
        heading = None if source == "table" else _heading(line)
        if heading is None:
            if line.strip():
                blocks.append(_Block(start, end, line.strip(), source, len(headings) - 1))
            continue
        number, remainder, level, label = heading
        headings.append(_Heading(
            level=level,
            number=number,
            title=(remainder or label)[:SECTION_LABEL_LIMIT],
            label=label[:SECTION_LABEL_LIMIT],
            start=start,
            end=end,
        ))
        if remainder:
            rel_start = start + line.find(remainder)
            blocks.append(_Block(
                rel_start, rel_start + len(remainder), remainder, "heading", len(headings) - 1,
            ))
    plan, _paths = _assemble(
        normalized,
        entry_id=entry_id,
        headings=headings,
        blocks=blocks,
        title="",
        warnings=extra_warnings,
        parse_status=parse_status,
    )
    plan.tables = list(tables or [])
    return plan


def _assemble(
    normalized: str,
    *,
    entry_id: str,
    headings: list[_Heading],
    blocks: list[_Block],
    title: str,
    warnings: list[str] | None,
    parse_status: str,
) -> tuple[ParsedPlan, list[str]]:
    parents = _heading_parents(headings)
    paths = _heading_paths(headings, parents)
    sections: list[PlanSection] = []
    for index, heading in enumerate(headings):
        parent = parents[index]
        path = paths[index]
        sections.append(PlanSection(
            section_id=section_stable_id(entry_id, path),
            path=path,
            title=heading.title,
            level=path.count(".") + 1,
            parent_path=paths[parent] if parent >= 0 else "",
            char_start=heading.start,
            char_end=heading.end,
            label=heading.label,
            trail=(
                f"{sections[parent].trail}/{heading.label}" if parent >= 0 else heading.label
            ),
        ))
    paragraphs: list[PlanParagraph] = []
    for block in blocks:
        if block.owner < 0:
            paragraphs.append(_paragraph(entry_id, "", block.start, block.end, block.text, "preamble"))
            continue
        section = sections[block.owner]
        paragraph = _paragraph(
            entry_id, section.path, block.start, block.end, block.text, block.source,
            label=section.label,
        )
        paragraphs.append(paragraph)
        section.paragraph_ids.append(paragraph.paragraph_id)
        if paragraph.char_end > section.char_end:
            section.char_end = paragraph.char_end
    _close_section_spans(sections, len(normalized))
    if not title:
        first = blocks[0].text if blocks else (headings[0].label if headings else "")
        title = first.strip()[:SECTION_LABEL_LIMIT]
    plan = ParsedPlan(
        title=title or "未命名方案",
        normalized_text=normalized,
        sections=sections,
        paragraphs=paragraphs,
        tables=[],
        warnings=list(warnings or []),
        parse_status=parse_status,
        drawing_mentions=[],
    )
    return plan, paths


def _heading_parents(headings: list[_Heading]) -> list[int]:
    parents: list[int] = []
    stack: list[int] = []
    for index, heading in enumerate(headings):
        while stack and headings[stack[-1]].level >= heading.level:
            stack.pop()
        parents.append(stack[-1] if stack else -1)
        stack.append(index)
    return parents


def _heading_paths(headings: list[_Heading], parents: list[int]) -> list[str]:
    """Dotted paths: written numbers when free, else a fresh ordinal under the parent.

    "三、" is "3" and "3.1" stays "3.1"; the same number written twice with the
    same heading text shares its path. Unnumbered headings take ordinals after
    the highest number any sibling writes, so they never shadow a later one.
    """

    last_ordinal: dict[int, int] = {}
    for index, heading in enumerate(headings):
        if heading.number:
            parent = parents[index]
            last_ordinal[parent] = max(last_ordinal.get(parent, 0), heading.number[-1])
    owners: dict[str, str] = {}
    paths: list[str] = []
    for index, heading in enumerate(headings):
        parent = parents[index]
        prefix = f"{paths[parent]}." if parent >= 0 else ""
        candidates: list[str] = []
        if len(heading.number) > 1:
            candidates.append(".".join(str(item) for item in heading.number))
            candidates.append(f"{prefix}{heading.number[-1]}")
        elif heading.number:
            candidates.append(f"{prefix}{heading.number[0]}")
        key = compact_text(heading.label)
        path = next(
            (item for item in candidates if owners.get(item, key) == key),
            None,
        )
        while path is None or (path in owners and owners[path] != key):
            ordinal = last_ordinal.get(parent, 0) + 1
            last_ordinal[parent] = ordinal
            path = f"{prefix}{ordinal}"
        owners.setdefault(path, key)
        paths.append(path)
    return paths


def _paragraph(
    entry_id: str,
    path: str,
    start: int,
    end: int,
    text: str,
    source: str,
    *,
    label: str = "",
) -> PlanParagraph:
    clipped = text if len(text) <= PARAGRAPH_FACT_LIMIT else text[:PARAGRAPH_FACT_LIMIT]
    return PlanParagraph(
        paragraph_id=paragraph_stable_id(entry_id, path, start),
        section_path=path,
        char_start=start,
        char_end=end,
        text=clipped,
        source=source,
        section_label=label,
    )


def _heading(line: str) -> tuple[tuple[int, ...], str, int, str] | None:
    """(written number, title, level, label) of a plain-text heading line."""

    atx = ATX_RE.match(line)
    if atx:
        title = atx.group(2).strip()
        numbered = HEADING_RE.match(title)
        number = _number_tuple(numbered.group(1)) if numbered else ()
        return number, title, len(atx.group(1)), title
    numbered = HEADING_RE.match(line)
    if numbered:
        written = numbered.group(1)
        remainder = numbered.group(2).strip()
        number = _number_tuple(written)
        return number, remainder, len(number), f"{written}{remainder}"
    return None


def _number_tuple(written: str) -> tuple[int, ...]:
    return tuple(int(item) for item in written.split("."))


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


def section_trails(plan: ParsedPlan) -> dict[str, str]:
    """path → "三、施工部署/3.1混凝土质量要求"; the first section wins on a shared path."""

    trails: dict[str, str] = {}
    for section in plan.sections:
        trails.setdefault(section.path, section.trail or section.label or section.path)
    return trails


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
