"""Parse .docx via python-docx: TOC dropped, headings by style, TOC entry, then numbering."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Iterator

from .chapter_tree import (
    ParsedPlan,
    PlanTreeBuilder,
    build_chapter_tree,
    section_stable_id,
)
from .headings import (
    HeadingNumber,
    collapse_whitespace,
    compact_text,
    is_toc_title,
    parse_heading_number,
    toc_entry_text,
)
from .images import ImageRef, image_anchors
from .normalize import looks_like_plan_name, normalize_plan_text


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

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_GRAPHIC_TAGS = (f"{_W}drawing", f"{_W}pict", f"{_W}object")
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_V = "{urn:schemas-microsoft-com:vml}"
_WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
# Parse warnings reach plan.read as they stand, so this one is a sentence.
IMAGES_UNREADABLE_WARNING = "方案里的嵌入图片无法读取，图片的位置和内容都未列出。"
_HEADING_STYLE_RE = re.compile(r"^(?:heading|标题)\s*(\d)$")
_TOC_STYLE_DIGIT_RE = re.compile(r"(\d)\s*$")
_TOC_ENTRY_TAIL_RE = re.compile(r"(?:\t|[.…·_]{2,})\s*\d+\s*$")
# Numbering fallback: a heading line is short, not a sentence, and its title
# starts with words rather than a unit ("3.5m厚" is a value, not "3.5 节").
_FALLBACK_MAX_CHARS = 40
_STYLED_MAX_CHARS = 100
_SENTENCE_PUNCT = frozenset("。；;，,：:！!？?")
_UNIT_START_RE = re.compile(r"^(?:mm|cm|m|km|kn|kpa|mpa|t|kg|%|℃|°|d|h)(?![a-z])", re.I)
_DEFAULT_SCHEMES = {"chapter": 1, "cn": 1, "dotted2": 2, "dotted3": 3}


@dataclass
class _Para:
    text: str
    style_level: int = 0
    toc_level: int = 0
    toc: bool = False
    title_style: bool = False


@dataclass
class _Table:
    rows: list[list[str]]


@dataclass
class _Media:
    count: int
    images: tuple[ImageRef, ...] = ()
    figures: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass
class _Decision:
    level: int
    number: HeadingNumber | None


def parse_docx_bytes(data: bytes, *, entry_id: str) -> ParsedPlan:
    try:
        from docx import Document
    except ImportError:
        plan = build_chapter_tree("", entry_id=entry_id, parse_status="failed")
        plan.warnings.append("docx_library_missing")
        return plan
    try:
        document = Document(BytesIO(data))
    except Exception:
        plan = build_chapter_tree("", entry_id=entry_id, parse_status="failed")
        plan.warnings.append("docx_parse_failed")
        return plan
    items = list(_read_body(document))
    decisions = _classify_headings(items)
    builder = PlanTreeBuilder(entry_id)
    title = ""
    first_preamble = ""
    for position, item in enumerate(items):
        if isinstance(item, _Media):
            builder.add_media(item.count, item.images, item.figures)
            continue
        if isinstance(item, _Table):
            _emit_table(builder, item.rows)
            continue
        if item.toc:
            continue
        decision = decisions.get(position)
        if decision is not None:
            heading = collapse_whitespace(item.text)
            number = decision.number
            title_text, label = _heading_title_label(heading)
            builder.add_heading(
                heading,
                level=decision.level,
                number=number.number if number is not None else (),
                title=title_text,
                label=label,
            )
            continue
        if item.title_style and not title:
            title = collapse_whitespace(item.text)
        elif builder.heading_count == 0:
            candidate = collapse_whitespace(item.text)
            if not first_preamble:
                first_preamble = candidate
            if not title and looks_like_plan_name(candidate) and len(candidate) <= 60:
                title = candidate
        for piece in item.text.split("\n"):
            piece = piece.strip()
            if piece:
                builder.add_text(piece)
    has_text = bool(builder.heading_count) or any(
        isinstance(item, _Table) or (isinstance(item, _Para) and not item.toc and item.text)
        for item in items
    )
    plan = builder.build(
        title=(title or first_preamble)[:80],
        parse_status="ok" if has_text else "partial",
    )
    try:
        plan.image_anchors = image_anchors(document, plan.media)
    except Exception:  # noqa: BLE001 - a damaged image part must not fail the text parse
        plan.warnings.append(IMAGES_UNREADABLE_WARNING)
    return plan


def parse_docx_path(path: str | Path, *, entry_id: str) -> ParsedPlan:
    return parse_docx_bytes(Path(path).read_bytes(), entry_id=entry_id)


def _heading_title_label(heading: str) -> tuple[str, str]:
    """("混凝土质量要求", "3.1混凝土质量要求") for "3.1 混凝土质量要求" — labels match text plans."""

    number = parse_heading_number(heading)
    if number is None or not number.rest or not heading.endswith(number.rest):
        return heading, heading
    written = re.sub(r"\s+", "", heading[: len(heading) - len(number.rest)])
    return number.rest, f"{written}{number.rest}"


def _emit_table(builder: PlanTreeBuilder, rows: list[list[str]]) -> None:
    builder.add_table(rows)
    consumed_header = _is_header_row(rows[0]) if rows else False
    headers = rows[0] if consumed_header else []
    for row in rows[1 if consumed_header else 0:]:
        joined = _flatten_table_row(headers, row) if headers else " ".join(
            cell for cell in row if cell
        )
        joined = collapse_whitespace(joined)
        if joined:
            builder.add_text(joined, source="table")


def _read_body(document: Any) -> Iterator[_Para | _Table | _Media]:
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    styles = _paragraph_styles(document)
    field_state = _TocFieldState()

    def walk(parent: Any, *, in_toc: bool) -> Iterator[_Para | _Table | _Media]:
        for child in parent.iterchildren():
            tag = child.tag
            if tag == f"{_W}p":
                paragraph = Paragraph(child, document)
                text = normalize_plan_text(paragraph.text or "").strip()
                in_field = field_state.advance(child)
                graphics = 0 if in_toc else _graphic_count(child)
                if not text:
                    if graphics:
                        yield _media(child, graphics)
                    continue
                name, outline = _style_of(child, styles)
                toc_level = _toc_style_level(name)
                toc = in_toc or toc_level > 0 or (in_field and _looks_like_toc_entry(text))
                if toc and not toc_level:
                    number = parse_heading_number(toc_entry_text(text))
                    toc_level = _number_depth(number)
                yield _Para(
                    text=text,
                    style_level=0 if toc else _style_heading_level(name, outline),
                    toc_level=toc_level if toc else 0,
                    toc=toc,
                    title_style=name.casefold() == "title",
                )
                if graphics and not toc:
                    yield _media(child, graphics)
            elif tag == f"{_W}tbl":
                table = Table(child, document)
                rows = [
                    [normalize_plan_text(cell.text or "").strip() for cell in row.cells]
                    for row in table.rows
                ]
                yield _Table(rows)
                graphics = 0 if in_toc else _graphic_count(child)
                if graphics:
                    yield _media(child, graphics)
            elif tag == f"{_W}sdt":
                content = child.find(f"{_W}sdtContent")
                if content is not None:
                    yield from walk(content, in_toc=in_toc or _is_toc_sdt(child))
            elif tag == f"{_W}customXml":
                yield from walk(child, in_toc=in_toc)

    yield from walk(document.element.body, in_toc=False)


def _graphic_count(element: Any) -> int:
    """Outermost pictures / drawn shapes; Word's VML fallback copy of a drawing is not counted again."""

    return sum(1 for _graphic in _outermost_graphics(element))


def _graphic_images(element: Any) -> tuple[ImageRef, ...]:
    """The embedded pictures of the outermost graphics, in document order."""

    found: list[ImageRef] = []
    for graphic in _outermost_graphics(element):
        rel_ids = [
            rel_id
            for node in graphic.iter(f"{_A}blip", f"{_V}imagedata")
            if not _below_fallback(node, graphic)
            and (rel_id := node.get(f"{_R}embed" if node.tag == f"{_A}blip" else f"{_R}id"))
        ]
        # A group's extent is the whole group's, not one picture's.
        long_edge = _display_long_edge(graphic) if len(rel_ids) == 1 else None
        found.extend(ImageRef(rel_id, long_edge) for rel_id in rel_ids)
    return tuple(found)


def _media(element: Any, count: int) -> _Media:
    return _Media(count, _graphic_images(element), _graphic_figures(element))


def _graphic_figures(element: Any) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """(kind, text lines) of the outermost graphics holding text no picture transcript
    covers: Word shapes and text boxes ("shapes", their lines), charts and SmartArt
    diagrams ("chart", "diagram": their text is in another part and not read)."""

    found: list[tuple[str, tuple[str, ...]]] = []
    for graphic in _outermost_graphics(element):
        uri = next((
            str(node.get("uri") or "") for node in graphic.iter(f"{_A}graphicData")
            if not _below_fallback(node, graphic)
        ), "")
        tail = uri.rsplit("/", 1)[-1].casefold()
        if tail.startswith("chart") or tail == "diagram":
            found.append(("chart" if tail.startswith("chart") else "diagram", ()))
            continue
        lines = _figure_lines(graphic)
        if lines:
            found.append(("shapes", lines))
    return tuple(found)


def _figure_lines(graphic: Any) -> tuple[str, ...]:
    """The text-box paragraphs (and VML WordArt strings) of one graphic, in document order;
    a nested text box's paragraphs are its own lines."""

    paragraphs: dict[Any, list[str]] = {}
    for node in graphic.iter(f"{_W}t"):
        if _below_fallback(node, graphic):
            continue
        holder = node.getparent()
        while holder is not None and holder is not graphic and holder.tag != f"{_W}p":
            holder = holder.getparent()
        if holder is not None and holder is not graphic:
            paragraphs.setdefault(holder, []).append(node.text or "")
    texts = ["".join(parts) for parts in paragraphs.values()]
    texts.extend(
        str(node.get("string") or "") for node in graphic.iter(f"{_V}textpath")
        if not _below_fallback(node, graphic)
    )
    lines = (collapse_whitespace(normalize_plan_text(text)) for text in texts)
    return tuple(line for line in lines if line)


def _outermost_graphics(element: Any) -> Iterator[Any]:
    for node in element.iter(*_GRAPHIC_TAGS):
        ancestor = node.getparent()
        while ancestor is not None and ancestor is not element:
            if ancestor.tag == _MC_FALLBACK or ancestor.tag in _GRAPHIC_TAGS:
                break
            ancestor = ancestor.getparent()
        else:
            yield node


def _below_fallback(node: Any, graphic: Any) -> bool:
    ancestor = node.getparent()
    while ancestor is not None and ancestor is not graphic:
        if ancestor.tag == _MC_FALLBACK:
            return True
        ancestor = ancestor.getparent()
    return False


def _display_long_edge(graphic: Any) -> int | None:
    """Long edge (EMU) a DrawingML picture is drawn at; None for VML or a missing extent."""

    for holder in (f"{_WP}inline", f"{_WP}anchor"):
        extent = graphic.find(f"{holder}/{_WP}extent")
        if extent is None:
            continue
        try:
            return max(int(extent.get("cx") or 0), int(extent.get("cy") or 0)) or None
        except ValueError:
            return None
    return None


def _classify_headings(items: list[_Para | _Table | _Media]) -> dict[int, _Decision]:
    """Position → heading decision for body paragraphs.

    Style (Heading N / outline level) wins, then an exact match against a TOC
    entry, then a numbering pattern the document already uses for headings —
    or, with neither styles nor TOC, the common Chinese chapter schemes.
    Headings above a leading TOC that the TOC does not list are cover lines.
    """

    toc_levels: dict[str, int] = {}
    toc_end = -1
    for position, item in enumerate(items):
        if isinstance(item, _Para) and item.toc:
            toc_end = position
            entry = toc_entry_text(item.text)
            if item.toc_level and entry and not is_toc_title(entry):
                toc_levels.setdefault(compact_text(entry), item.toc_level)
    found: dict[int, tuple[_Decision, bool]] = {}
    for position, item in enumerate(items):
        if not isinstance(item, _Para) or item.toc or item.title_style:
            continue
        key = compact_text(item.text)
        if is_toc_title(item.text) or len(key) > _STYLED_MAX_CHARS:
            continue
        level = item.style_level or toc_levels.get(key, 0)
        if level:
            found[position] = (_Decision(level, parse_heading_number(item.text)), key in toc_levels)
    # A TOC with no headings after it closes the document; nothing above it is cover.
    cover_end = toc_end if any(position > toc_end for position in found) else -1
    candidates: dict[int, _Decision] = {
        position: decision
        for position, (decision, listed) in found.items()
        if position > cover_end or listed
    }
    schemes: dict[str, Counter[int]] = {}
    for decision in candidates.values():
        if decision.number is not None:
            schemes.setdefault(decision.number.kind, Counter())[decision.level] += 1
    for entry_key, level in toc_levels.items():
        number = parse_heading_number(entry_key)
        if number is not None:
            schemes.setdefault(number.kind, Counter())[level] += 1
    scheme_levels = (
        {kind: counts.most_common(1)[0][0] for kind, counts in schemes.items()}
        if candidates or toc_levels
        else dict(_DEFAULT_SCHEMES)
    )
    decisions: dict[int, _Decision] = {}
    open_numbers: dict[int, int | None] = {}
    for position, item in enumerate(items):
        if not isinstance(item, _Para) or item.toc:
            continue
        decision = candidates.get(position)
        if decision is None and position > cover_end:
            decision = _numbered_fallback(item, scheme_levels, open_numbers)
        if decision is None:
            continue
        decisions[position] = decision
        for deeper in [level for level in open_numbers if level >= decision.level]:
            del open_numbers[deeper]
        number = decision.number
        open_numbers[decision.level] = number.number[-1] if number is not None else None
    return decisions


def _numbered_fallback(
    item: _Para,
    scheme_levels: dict[str, int],
    open_numbers: dict[int, int | None],
) -> _Decision | None:
    if item.style_level or item.title_style:
        return None
    number = parse_heading_number(item.text)
    if number is None or number.kind not in scheme_levels:
        return None
    rest = number.rest
    if (
        not rest
        or len(compact_text(item.text)) > _FALLBACK_MAX_CHARS
        or "\n" in item.text
        or rest[-1] in _SENTENCE_PUNCT
        or "。" in rest
        or _UNIT_START_RE.match(rest)
        or not (rest[0].isalpha() or "\u4e00" <= rest[0] <= "\u9fff")
    ):
        return None
    level = scheme_levels[number.kind]
    depth = len(number.number)
    if depth > 1:
        ancestors = tuple(open_numbers.get(level - depth + offset) for offset in range(1, depth))
        if ancestors != number.number[:-1]:
            return None
    else:
        previous = open_numbers.get(level)
        if level > 1 and level - 1 not in open_numbers:
            return None
        if previous is not None and number.number[0] <= previous:
            return None
    return _Decision(level, number)


class _TocFieldState:
    """Tracks whether paragraphs sit inside a Word TOC field (begin … end)."""

    def __init__(self) -> None:
        self._stack: list[bool | None] = []

    def advance(self, paragraph: Any) -> bool:
        inside = any(self._stack)
        for element in paragraph.iter(f"{_W}fldChar", f"{_W}instrText", f"{_W}fldSimple"):
            tag = element.tag
            if tag == f"{_W}fldSimple":
                if str(element.get(f"{_W}instr") or "").strip().upper().startswith("TOC"):
                    inside = True
            elif tag == f"{_W}instrText":
                if self._stack and self._stack[-1] is None:
                    self._stack[-1] = (element.text or "").strip().upper().startswith("TOC")
                    inside = inside or bool(self._stack[-1])
            else:
                kind = element.get(f"{_W}fldCharType")
                if kind == "begin":
                    self._stack.append(None)
                elif kind == "end" and self._stack:
                    self._stack.pop()
        return inside or any(self._stack)


def _looks_like_toc_entry(text: str) -> bool:
    return bool(_TOC_ENTRY_TAIL_RE.search(text))


def _is_toc_sdt(sdt: Any) -> bool:
    gallery = sdt.find(f"{_W}sdtPr/{_W}docPartObj/{_W}docPartGallery")
    value = str(gallery.get(f"{_W}val") or "") if gallery is not None else ""
    return "table of contents" in value.casefold() or "目录" in value


def _paragraph_styles(document: Any) -> dict[str, tuple[str, int | None]]:
    """styleId → (name, outline level through basedOn), plus "" → default paragraph style."""

    raw: dict[str, tuple[str, str | None, int | None]] = {}
    default_id = ""
    try:
        root = document.styles.element
    except Exception:
        return {}
    for style in root.findall(f"{_W}style"):
        if style.get(f"{_W}type") != "paragraph":
            continue
        style_id = str(style.get(f"{_W}styleId") or "")
        name_el = style.find(f"{_W}name")
        name = str(name_el.get(f"{_W}val") or style_id) if name_el is not None else style_id
        based_el = style.find(f"{_W}basedOn")
        based = str(based_el.get(f"{_W}val") or "") if based_el is not None else None
        raw[style_id] = (name, based, _outline_of(style.find(f"{_W}pPr")))
        if style.get(f"{_W}default") in {"1", "true"}:
            default_id = style_id
    resolved: dict[str, tuple[str, int | None]] = {}
    for style_id, (name, _based, _outline) in raw.items():
        outline = None
        seen: set[str] = set()
        current: str | None = style_id
        while current and current in raw and current not in seen:
            seen.add(current)
            _name, based, own = raw[current]
            if own is not None:
                outline = own
                break
            current = based
        resolved[style_id] = (name, outline)
    if default_id in resolved:
        resolved[""] = resolved[default_id]
    return resolved


def _style_of(paragraph: Any, styles: dict[str, tuple[str, int | None]]) -> tuple[str, int | None]:
    style_el = paragraph.find(f"{_W}pPr/{_W}pStyle")
    style_id = str(style_el.get(f"{_W}val") or "") if style_el is not None else ""
    name, outline = styles.get(style_id, (style_id, None))
    own = _outline_of(paragraph.find(f"{_W}pPr"))
    return name, own if own is not None else outline


def _outline_of(ppr: Any) -> int | None:
    if ppr is None:
        return None
    element = ppr.find(f"{_W}outlineLvl")
    if element is None:
        return None
    try:
        return int(element.get(f"{_W}val"))
    except (TypeError, ValueError):
        return None


def _toc_style_level(name: str) -> int:
    folded = name.casefold().strip()
    if not (folded.startswith("toc") or "目录" in folded):
        return 0
    match = _TOC_STYLE_DIGIT_RE.search(folded)
    return int(match.group(1)) if match else 1


def _style_heading_level(name: str, outline: int | None) -> int:
    folded = name.casefold().strip()
    if folded in {"title", "subtitle"}:
        return 0
    match = _HEADING_STYLE_RE.match(folded)
    if match:
        return max(1, int(match.group(1)))
    if outline is not None and 0 <= outline <= 8:
        return outline + 1
    return 0


def _number_depth(number: HeadingNumber | None) -> int:
    if number is None:
        return 1
    return len(number.number) if number.kind.startswith("dotted") else 1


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
