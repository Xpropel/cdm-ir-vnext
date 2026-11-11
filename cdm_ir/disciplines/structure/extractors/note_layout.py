"""Drawing notes read as written: wrapped lines as one clause, notes-page tables as cells.

The geometry is :mod:`cdm_ir.spatial.text_layout` (``join_same_line``, ``read_tables``) over the reader
base (``readers.load_sheet`` / ``split_sheet``), the inputs the project evidence index reads, so the
compile-time passes read notes the way it does:

- a notes page (a view of kind ``notes``): its tables are read over the whole page, and its other texts
  are joined over the whole page;
- any other sheet: the texts around each note block (the block grown by ``REGION_MARGIN_H`` of its median
  line height, overlapping regions merged) are joined region by region, a text going to the first join
  that holds it.

A join is used only when it is certain (:func:`certain_join`): two or more parts, the first one a text of
a note block, and no ``digits_across_wrap`` or ``duplicate_handle`` note. Pairs ``join_same_line`` left
apart stay apart, which is certain too.

The table extractor publishes the tables of notes pages (:func:`text_table_payload`); the specialist
projection reads the document layer's annotation records through here (:func:`layout_records`).

Read-only and deterministic; no LLM.
"""

from __future__ import annotations

import re
import threading
from collections import Counter, OrderedDict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cdm_ir.spatial.text_layout import JoinedText, Segment, TableGrid, TextBox, join_same_line, read_tables

from .readers.entities import Entity, Sheet, SheetNotFound, load_sheet, normalize_text
from .readers.subviews import split_sheet

Box = tuple[float, float, float, float]

NOTES_KIND = "notes"
REGION_MARGIN_H = 3.0
"""Note-block regions on drawing sheets are grown by this many median line heights (the evidence index's margin)."""

CAPTION_GAP_H = 4.0
"""A note is a table's caption when its bottom is at most this many text heights above the table."""

UNCERTAIN_JOIN_NOTES = frozenset({"digits_across_wrap", "duplicate_handle"})
NOTE_CACHE_LIMIT = 64

_DEGREE_RE = re.compile(r"(?<=\d)(?:%%140|\x8c)([0oO])(?:%%141|\x8d)([CF])(?![A-Za-z])")
_ITEM_RE = re.compile(
    r"\s*(?:注\s*[:：]\s*)?(?P<item>\d{1,2}\s*[.．、](?!\d)|\d{1,2}\s*[)）]|[(（]\s*\d{1,2}\s*[)）]|[a-hA-H]\s*[.．、](?!\d))"
)
_ITEM_NUMBER_RE = re.compile(r"\s*(?:注\s*[:：]\s*)?[(（]?\s*(?:\d{1,3}|[A-Za-z])\s*[)）]?\s*")
_DIGIT_RE = re.compile(r"[0-9]")
_BLANK_RE = re.compile(r"\s+")


# =========================================================================== text helpers


def degree_restored(raw: str) -> str | None:
    """``raw`` with a degree sign drawn as a raised 0 read as one (``25%%1400%%141C`` is 25℃); None when there is none.

    TSSD fonts draw ℃ as a superscript "0" between the switches ``%%140`` / ``%%141`` (spelled as the control
    characters 0x8C / 0x8D as well) before "C"; the reader drops the switches and reads "250C". Only that form,
    after a digit and before C or F that no letter follows, is restored.
    """

    restored, count = _DEGREE_RE.subn(lambda match: "℃" if match.group(2) == "C" else "℉", str(raw or ""))
    return restored if count else None


def sentence_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Spans of the sentences of ``text``.

    A sentence ends at "。" or at a "." / "．" that ends one: followed by something other than a Latin letter
    or digit (not a decimal point, not ``16G101-1.P58``), after something other than a blank, and not the dot
    of a leading item number ("2." / "a." at the start of the sentence).
    """

    spans: list[tuple[int, int]] = []
    start = 0
    size = len(text)
    for index, char in enumerate(text):
        if char == "。" or (char in ".．" and _ends_sentence(text, start, index)):
            if index + 1 < size and text[start:index + 1].strip():
                spans.append((start, index + 1))
                start = index + 1
    if text[start:].strip():
        spans.append((start, size))
    return tuple(spans)


def _ends_sentence(text: str, start: int, index: int) -> bool:
    after = text[index + 1] if index + 1 < len(text) else ""
    before = text[index - 1] if index > 0 else ""
    if not after or not before or before.isspace():
        return False
    if after.isascii() and after.isalnum():
        return False
    return not _ITEM_NUMBER_RE.fullmatch(text[start:index])


def item_number(text: str) -> str | None:
    """The item number a clause starts with ("2." / "1)" / "(5)" / "a.", after an optional "注:"), else None."""

    match = _ITEM_RE.match(str(text or ""))
    return re.sub(r"\s+", "", match.group("item")) if match else None


@dataclass(frozen=True, slots=True)
class Written:
    """A join spelled with the caller's texts: ``spans`` (start, end, handle) of every part and placed
    overlay; ``unplaced`` the overlays left out."""

    text: str
    spans: tuple[tuple[int, int, str], ...]
    unplaced: tuple[str, ...] = ()

    @property
    def handles(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(handle for _start, _end, handle in self.spans))


def written_text(
    joined: JoinedText,
    texts: Mapping[str, str],
    *,
    mtext: frozenset[str] | set[str] = frozenset(),
) -> Written | None:
    """``joined`` with every part spelled as ``texts`` holds it (the document layer's spelling: CAD codes
    kept, blanks not collapsed); None when a part has no text there.

    The separators :func:`join_same_line` put between the parts are kept. An overlay (a text drawn over a
    blank of a part) is put where it is read only when that blank is found in the caller's spelling of the
    host (:func:`_blank_at`); otherwise it is left out and listed in ``unplaced``, the blank kept as drawn.
    """

    pieces: list[str] = []
    spans: list[list[Any]] = []
    starts: dict[str, int] = {}
    position = 0
    cursor = 0
    for part in joined.parts:
        text = texts.get(part.handle)
        if text is None:
            return None
        separator = joined.text[cursor:part.start]
        pieces.append(separator)
        position += len(separator)
        pieces.append(text)
        spans.append([position, position + len(text), part.handle])
        starts[part.handle] = position
        position += len(text)
        cursor = part.end
    result = "".join(pieces)
    edits: list[tuple[int, int, str, str]] = []
    unplaced: list[str] = []
    for overlay in joined.overlays:
        host = next((part for part in joined.parts if part.handle == overlay.host), None)
        drawn = (texts.get(overlay.handle) or "").strip()
        place = None
        if host is not None and drawn and overlay.replaces == 1:
            place = _blank_at(
                texts[host.handle], joined.text[host.start:host.end], overlay.offset - host.start,
                mtext=host.handle in mtext,
            )
        if place is None:
            unplaced.append(overlay.handle)
            continue
        base = starts[host.handle]
        edits.append((base + place[0], base + place[1], drawn, overlay.handle))
    for start, end, drawn, handle in sorted(edits, reverse=True):
        result = result[:start] + drawn + result[end:]
        shift = len(drawn) - (end - start)
        for span in spans:
            if span[0] >= end:
                span[0] += shift
            if span[1] >= end:
                span[1] += shift
        spans.append([start, start + len(drawn), handle])
    ordered = tuple(sorted((int(a), int(b), str(h)) for a, b, h in spans))
    return Written(result, ordered, tuple(unplaced))


def _blank_at(written: str, value: str, blank: int, *, mtext: bool) -> tuple[int, int] | None:
    """Where the blank at ``blank`` of the reader's ``value`` is in ``written``, the same text as the
    document layer spells it; None unless certain.

    Certain when ``written`` is ``value``, or when it reads as ``value`` (:func:`normalize_text`: codes
    decoded, blanks collapsed) with as many runs of blanks: the blank's run is then the run of ``written``
    at the same place in the order, read whole.
    """

    if value[blank:blank + 1] != " ":
        return None
    if written == value:
        return blank, blank + 1
    if normalize_text(written, mtext=mtext).value != value:
        return None
    written_runs = [match.span() for match in _BLANK_RE.finditer(written)]
    value_runs = [match.span() for match in _BLANK_RE.finditer(value)]
    if len(written_runs) != len(value_runs) or (blank, blank + 1) not in value_runs:
        return None
    return written_runs[value_runs.index((blank, blank + 1))]


def layout_inputs(entities: Iterable[Entity]) -> tuple[list[TextBox], list[Segment]]:
    """Reader entities as X1 inputs: texts with box, insertion point, height, rotation and layer; every
    straight piece of lines and polylines."""

    texts: list[TextBox] = []
    segments: list[Segment] = []
    for entity in entities:
        if entity.text is not None:
            info = entity.text
            texts.append(TextBox(
                handle=entity.handle, text=info.value, bbox=info.box, insert=info.origin,
                height=info.height, rotation_deg=info.rotation_deg, layer=entity.layer,
            ))
        elif entity.kind in ("segment", "polyline"):
            for start, end in entity.segments():
                segments.append(Segment(entity.handle, start, end, entity.layer))
    return texts, segments


# =========================================================================== one sheet


@dataclass(frozen=True, slots=True)
class NoteSheet:
    """What the notes of one sheet read as.

    ``joins``: the joins holding a note-block text, single texts included, in X1's order; on a notes page
    the texts of its tables are in none. ``note_handles``: the texts of note blocks; ``items``: handle → the
    number of the numbered clause (``NoteItem``) holding it. ``tables`` and ``captions`` (notes pages only):
    the tables read and, for each, its title row or the note right above it (None when there is none).
    ``mtext``: the texts that are MTEXT (their codes are read as such).
    """

    drawing_id: str
    notes_page: bool
    joins: tuple[JoinedText, ...]
    note_handles: frozenset[str]
    items: Mapping[str, str] = field(default_factory=dict)
    tables: tuple[TableGrid, ...] = ()
    captions: tuple[JoinedText | None, ...] = ()
    mtext: frozenset[str] = frozenset()


def read_note_sheet(sheet: Sheet) -> NoteSheet:
    """Read the notes and notes-page tables of ``sheet``."""

    split = split_sheet(sheet)
    excluded = {item.entity.index for item in split.excluded}
    entities = [entity for entity in sheet.entities if entity.index not in excluded and not entity.nested]
    blocks = [block for view in split.views for block in view.notes]
    if split.views:
        blocks.extend(split.views[0].shared_notes)
    note_handles = frozenset(handle for block in blocks for handle in block.handles)
    items = {
        handle: item.number
        for block in blocks for item in block.items if item.number
        for handle in item.handles
    }
    mtext = frozenset(entity.handle for entity in entities if entity.text is not None and entity.dxf == "MTEXT")
    notes_page = any(view.kind == NOTES_KIND for view in split.views)
    tables: tuple[TableGrid, ...] = ()
    captions: tuple[JoinedText | None, ...] = ()
    if notes_page:
        texts, segments = layout_inputs(entities)
        tables = read_tables(texts, segments).grids
        held = set()
        for grid in tables:
            held.update(grid_handles(grid))
        joins = tuple(
            joined for joined in join_same_line(texts, segments)
            if not held.intersection(joined.all_handles) and note_handles.intersection(joined.all_handles)
        )
        captions = tuple(_caption(grid, joins) for grid in tables)
    else:
        joins = _region_joins(sheet, entities, blocks, note_handles)
    return NoteSheet(
        drawing_id=sheet.drawing_id, notes_page=notes_page, joins=joins, note_handles=note_handles,
        items=items, tables=tables, captions=captions, mtext=mtext,
    )


def _region_joins(sheet: Sheet, entities: Sequence[Entity], blocks, note_handles: frozenset[str]) -> tuple[JoinedText, ...]:
    allowed = {entity.index for entity in entities}
    regions = []
    for block in blocks:
        heights = sorted(line.bbox[3] - line.bbox[1] for line in block.lines if line.bbox[3] > line.bbox[1])
        height = heights[len(heights) // 2] if heights else 3.0
        regions.append(_grow(block.bbox, REGION_MARGIN_H * height))
    out: list[JoinedText] = []
    claimed: set[str] = set()
    for region in _merge_boxes(regions):
        members = [entity for entity in sheet.query(region) if entity.index in allowed]
        texts, segments = layout_inputs(members)
        for joined in join_same_line(texts, segments):
            if claimed.intersection(joined.all_handles):
                continue
            claimed.update(joined.all_handles)
            if note_handles.intersection(joined.all_handles):
                out.append(joined)
    return tuple(out)


def certain_join(joined: JoinedText, note_handles: frozenset[str] | set[str]) -> bool:
    """Two or more parts, the first a note-block text (the clause starts in a note), no join note that
    makes it uncertain. A later part may be outside the blocks: a value drawn in another style at the end
    of a note line ("P8", 04/33 ``82D00``) is what the line was waiting for."""

    return (
        len(joined.parts) > 1
        and joined.parts[0].handle in note_handles
        and not any(note.code in UNCERTAIN_JOIN_NOTES for note in joined.notes)
    )


def grid_handles(grid: TableGrid) -> set[str]:
    """Every text a table reads: cell contents, their items and the labels of split header cells (texts of
    another rotation, ``Cell.other_texts``, are not read into a cell)."""

    return {handle for joined in _grid_texts(grid) for handle in joined.all_handles}


def _grid_texts(grid: TableGrid) -> list[JoinedText]:
    out: list[JoinedText] = []
    for cell in grid.cells:
        for joined in (cell.content, *cell.items, cell.column_label, cell.row_label):
            if joined is not None:
                out.append(joined)
    return out


def _caption(grid: TableGrid, joins: Sequence[JoinedText]) -> JoinedText | None:
    titles = [cell.content for cell in grid.cells if "title_row" in cell.hints and cell.content is not None]
    if titles:
        return titles[0] if len(titles) == 1 else None
    best: tuple[float, JoinedText] | None = None
    for joined in joins:
        gap = joined.bbox[1] - grid.bbox[3]
        if not -grid.text_height <= gap <= CAPTION_GAP_H * max(grid.text_height, joined.height):
            continue
        if joined.bbox[0] > grid.bbox[2] or joined.bbox[2] < grid.bbox[0]:
            continue
        if best is None or gap < best[0]:
            best = (gap, joined)
    return best[1] if best is not None else None


def _grow(box: Box, margin: float) -> Box:
    return (box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin)


def _meets(a: Box, b: Box) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _merge_boxes(boxes: Sequence[Box]) -> list[Box]:
    merged: list[Box] = []
    for box in sorted(boxes):
        current = box
        changed = True
        while changed:
            changed = False
            for position, other in enumerate(merged):
                if _meets(current, other):
                    current = (
                        min(current[0], other[0]), min(current[1], other[1]),
                        max(current[2], other[2]), max(current[3], other[3]),
                    )
                    merged.pop(position)
                    changed = True
                    break
        merged.append(current)
    return sorted(merged)


def project_sheet_port(project_root: str | Path) -> Any | None:
    """The reader base's read-only port over the presenter view of a compiled project (None without one)."""

    root = Path(project_root)
    if not (root / "presenter-view").is_dir():
        return None
    from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort

    return CompilerSheetEntityPort(root)


_NOTE_CACHE: OrderedDict[Hashable, NoteSheet] = OrderedDict()
_NOTE_LOCK = threading.Lock()


def note_sheet(port: Any, drawing_id: str) -> NoteSheet | None:
    """:func:`read_note_sheet` of one sheet of ``port``, cached by the port's ``cache_token``; None when the
    port cannot serve the sheet."""

    resolved = port.resolve_drawing_id(str(drawing_id or ""))
    if not resolved:
        return None
    token = port.cache_token(resolved)
    key = ("note-sheet", token) if token is not None else None
    if key is not None:
        with _NOTE_LOCK:
            cached = _NOTE_CACHE.get(key)
            if cached is not None:
                _NOTE_CACHE.move_to_end(key)
                return cached
    try:
        sheet = load_sheet(port, resolved)
    except SheetNotFound:
        return None
    note = read_note_sheet(sheet)
    if key is not None:
        with _NOTE_LOCK:
            _NOTE_CACHE[key] = note
            while len(_NOTE_CACHE) > NOTE_CACHE_LIMIT:
                _NOTE_CACHE.popitem(last=False)
    return note


def clear_note_cache() -> None:
    with _NOTE_LOCK:
        _NOTE_CACHE.clear()


# =========================================================================== tables


def table_id(drawing_id: str, grid: TableGrid) -> str:
    first = next((cell.handles[0] for cell in grid.cells if cell.handles), "")
    return f"text-table:{drawing_id}:{first}"


def cell_role(cell) -> str:
    if "title_row" in cell.hints:
        return "title"
    if "footer_row" in cell.hints:
        return "footer"
    if cell.is_header:
        return "header"
    if cell.is_row_header:
        return "row_header"
    return "body"


def text_table_payload(note: NoteSheet) -> list[dict[str, Any]]:
    """The tables of a notes page as the table extractor publishes them (``text_tables``): row and column
    bands, header rows and columns asserted on evidence, the caption, and every cell with its role, its
    reading and handles; a cell crossed out by a diagonal is ``not_applicable``."""

    out: list[dict[str, Any]] = []
    for grid, caption in zip(note.tables, note.captions):
        out.append({
            "table_id": table_id(note.drawing_id, grid),
            "kind": "notes_text_table",
            "bbox_world": [round(value, 3) for value in grid.bbox],
            "row_count": grid.n_rows,
            "col_count": grid.n_cols,
            "row_bands": [[round(band.low, 3), round(band.high, 3)] for band in grid.rows],
            "col_bands": [[round(band.low, 3), round(band.high, 3)] for band in grid.cols],
            "title_rows": grid.title_rows,
            "header_rows": list(grid.header_row_indices),
            "header_cols": list(grid.header_col_indices),
            "footer_rows": grid.footer_rows,
            "body_rows": grid.body_rows,
            "header_evidence": list(grid.header_evidence),
            "header_col_evidence": list(grid.header_col_evidence),
            "text_height": round(grid.text_height, 4),
            "caption": (
                {"text": caption.reading, "handles": list(caption.all_handles)} if caption is not None else None
            ),
            "notes": sorted({note.code for note in grid.notes}),
            "rule_handles": list(grid.rule_handles),
            "cells": [_cell_payload(cell) for cell in grid.cells if "outside" not in cell.hints],
        })
    return out


def _cell_payload(cell) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "row": cell.row,
        "col": cell.col,
        "row_span": cell.row_span,
        "col_span": cell.col_span,
        "role": cell_role(cell),
        "text": cell.reading,
        "handles": list(cell.handles),
        "bbox_world": [round(value, 3) for value in cell.bbox],
    }
    if cell.not_applicable:
        payload["not_applicable"] = True
    if cell.diagonal:
        payload["diagonal"] = cell.diagonal
    if len(cell.items) > 1:
        payload["items"] = [item.reading for item in cell.items]
    for name, label in (("column_label", cell.column_label), ("row_label", cell.row_label)):
        if label is not None:
            payload[name] = label.reading
    return payload


# =========================================================================== annotation records


def layout_records(
    records: Sequence[Mapping[str, Any]],
    port: Any,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Document-layer records with the annotations of notes read as written.

    Every annotation with a degree sign drawn as a raised 0 is read with it (:func:`degree_restored`, flag
    ``degree_sign_restored``). For every sheet ``port`` serves (None: none): each body cell of a notes-page
    table becomes one ``table_cell`` record (its text, and in ``table_context`` the caption, row and column
    headers it is read under), each item of a footer cell one ``table_footer`` record per sentence, and the
    texts of header and title cells are read only as context; a certain join of note texts becomes one
    ``joined_annotation`` record per sentence. The annotation records these hold are dropped; a table or
    join with a text no annotation record holds is left as it is. Note texts are marked with
    ``note_paragraph`` (``item``: the number of the numbered clause holding them, else None).

    Text is the annotations' own (the document layer's spelling), with the separators and overlays
    ``join_same_line`` read. Every record keeps ``source_index``, its position in ``records`` (a new record:
    that of the first annotation it holds), so the records nothing changed are addressed as before.
    """

    stats: Counter = Counter()
    texts: dict[int, str] = {}
    restored: set[int] = set()
    by_drawing: dict[str, dict[str, int]] = {}
    repeated: set[tuple[str, str]] = set()
    resolved_ids: dict[str, str | None] = {}
    for index, record in enumerate(records):
        if record.get("source_kind") != "annotation":
            continue
        text = str(record.get("raw_text") or record.get("text") or "").strip()
        fixed = degree_restored(text)
        if fixed is not None:
            text = fixed
            restored.add(index)
        texts[index] = text
        handle = str(record.get("handle") or "")
        drawing = _record_drawing(record, port, resolved_ids) if port is not None else None
        if not handle or drawing is None:
            continue
        handles = by_drawing.setdefault(drawing, {})
        if handle in handles:
            repeated.add((drawing, handle))
        handles[handle] = index
    for drawing, handle in sorted(repeated):
        by_drawing[drawing].pop(handle, None)
        stats["annotation_handle_repeated"] += 1
    stats["degree_sign_restored"] = len(restored)

    inserted: dict[int, list[dict[str, Any]]] = {}
    dropped: set[int] = set()
    marked: dict[int, dict[str, Any]] = {}
    for drawing in sorted(by_drawing):
        note = note_sheet(port, drawing)
        if note is None:
            stats["sheet_unreadable"] += 1
            continue
        reader = _SheetRecords(note, records, by_drawing[drawing], texts, restored, stats)
        reader.read()
        for index, rows in reader.inserted.items():
            inserted.setdefault(index, []).extend(rows)
        dropped.update(reader.dropped)
        marked.update(reader.marked)

    out: list[dict[str, Any]] = []
    for index, record in enumerate(records):
        out.extend(inserted.get(index, ()))
        if index in dropped:
            continue
        row = marked.get(index)
        if row is None:
            row = _restored_row(record, texts[index]) if index in restored else dict(record)
        row.setdefault("source_index", index)
        out.append(row)
    stats["record_count_before"] = len(records)
    stats["record_count_after"] = len(out)
    return out, dict(sorted(stats.items()))


def _restored_row(record: Mapping[str, Any], text: str) -> dict[str, Any]:
    row = dict(record)
    row["raw_text"] = row["text"] = text
    row["layout_flags"] = ["degree_sign_restored"]
    return row


def _record_drawing(record: Mapping[str, Any], port: Any, cache: dict[str, str | None]) -> str | None:
    sheet_ref = str(record.get("sheet_ref") or record.get("sheet_id") or "")
    token = sheet_ref.rsplit("-", 1)[-1] if sheet_ref else str(record.get("drawing_number") or "")
    if token not in cache:
        cache[token] = port.resolve_drawing_id(token) if token else None
    return cache[token]


class _SheetRecords:
    """The records of one sheet's notes, built from its annotation records."""

    def __init__(
        self,
        note: NoteSheet,
        records: Sequence[Mapping[str, Any]],
        index_of: Mapping[str, int],
        texts: Mapping[int, str],
        restored: set[int],
        stats: Counter,
    ) -> None:
        self.note = note
        self.records = records
        self.index_of = index_of
        self.restored = restored
        self.stats = stats
        self.inserted: dict[int, list[dict[str, Any]]] = {}
        self.dropped: set[int] = set()
        self.marked: dict[int, dict[str, Any]] = {}
        self.texts = {handle: texts[index] for handle, index in index_of.items()}

    def read(self) -> None:
        for grid, caption in zip(self.note.tables, self.note.captions):
            self._table(grid, caption)
        for joined in self.note.joins:
            self._join(joined)
        for handle, index in self.index_of.items():
            if index in self.dropped or handle not in self.note.note_handles:
                continue
            record = self.records[index]
            row = _restored_row(record, self.texts[handle]) if index in self.restored else dict(record)
            row["note_paragraph"] = {
                "id": f"note:{self.note.drawing_id}:{handle}",
                "item": self._item((handle,), self.texts[handle]),
            }
            self.marked[index] = row

    def _write(self, joined: JoinedText) -> Written | None:
        return written_text(joined, self.texts, mtext=self.note.mtext)

    def _free(self, handles: Iterable[str]) -> bool:
        """Every text has an annotation record nothing has read yet."""

        return all(handle in self.index_of and self.index_of[handle] not in self.dropped for handle in handles)

    def _drop(self, handles: Iterable[str]) -> None:
        for handle in handles:
            self.dropped.add(self.index_of[handle])

    # ------------------------------------------------------------------ tables

    def _table(self, grid: TableGrid, caption: JoinedText | None) -> None:
        parts = {handle for joined in _grid_texts(grid) for handle in joined.handles}
        if not self._free(parts):
            self.stats["table_text_without_annotation"] += 1
            return
        tid = table_id(self.note.drawing_id, grid)
        caption_text = self._reading(caption) if caption is not None else None
        body = {id(cell) for cell in grid.body_cells()}
        consumed: set[str] = set()
        for cell in grid.cells:
            if "outside" in cell.hints or cell.content is None:
                continue
            if "footer_row" in cell.hints:
                for item in tuple(cell.items) or (cell.content,):
                    consumed.update(self._paragraph(item, f"{tid}:footer:{cell.row}:{item.handles[0]}", footer=True))
                continue
            if id(cell) not in body:
                for joined in (cell.content, cell.column_label, cell.row_label):
                    written = self._write(joined) if joined is not None else None
                    if written is not None:
                        consumed.update(written.handles)
                continue
            if cell.not_applicable:
                continue
            made = self._cell_record(grid, cell, tid, caption_text)
            if made is None:
                continue
            record, handles = made
            self._insert(handles, [record])
            consumed.update(handles)
            self.stats["table_cell_records"] += 1
        self._drop(consumed)
        self.stats["tables_read"] += 1

    def _cell_record(
        self, grid: TableGrid, cell, tid: str, caption: str | None,
    ) -> tuple[dict[str, Any], tuple[str, ...]] | None:
        written = self._write(cell.content)
        if written is None:
            self.stats["table_cell_not_rebuilt"] += 1
            return None
        text = written.text.strip()
        if not text:
            return None
        row_cells = [item for item in grid.row_headers(cell) if item.content is not None]
        column_cells = [
            item for item in grid.column_headers(cell) if item.content is not None and "title_row" not in item.hints
        ]
        row_headers = [self._reading(item.content) for item in row_cells]
        column_headers = [self._reading(item.content) for item in column_cells]
        body = [other for other in grid.body_cells() if other.content is not None]
        value_cols = [
            col for other in body if _DIGIT_RE.search(other.reading) for col in range(other.col, other.last_col + 1)
        ]
        label_end = min(value_cols, default=cell.col)
        row_labels = []
        label_cells = []
        for other in body:
            if (
                other is not cell and other.row <= cell.last_row and cell.row <= other.last_row
                and other.last_col < min(cell.col, label_end)
            ):
                header = "/".join(
                    self._reading(item.content) for item in grid.column_headers(other)
                    if item.content is not None and "title_row" not in item.hints
                )
                row_labels.append([header, self._reading(other.content)])
                label_cells.append(other)
        handles = written.handles
        context_handles = list(dict.fromkeys(
            handle for item in (*row_cells, *label_cells, *column_cells) for handle in item.content.handles
            if handle in self.index_of and handle not in handles
        ))
        context_parts = [part for part in (
            caption,
            "/".join([*row_headers, *(f"{header}:{label}" if header else label for header, label in row_labels)]),
        ) if part]
        column = "/".join(column_headers)
        context_parts.append(f"{column}: {text}" if column else text)
        record = self._base(handles, text, source_kind="table_cell")
        # The headers name the member and the property the value is for, so they are evidence of it too.
        record["source_refs"] = list(dict.fromkeys([
            *record["source_refs"],
            *(str(ref) for handle in context_handles
              for ref in self.records[self.index_of[handle]].get("source_refs") or () if str(ref)),
        ]))
        record["locator"].update({
            "table_id": tid,
            "table_row": cell.row,
            "table_col": cell.col,
            "row_span": cell.row_span,
            "col_span": cell.col_span,
            "row_headers": row_headers,
            "column_headers": column_headers,
            "context_handles": context_handles,
        })
        record["table_context"] = {
            "table_id": tid,
            "caption": caption,
            "row_headers": row_headers,
            "column_headers": column_headers,
            "row_labels": row_labels,
            "context": " | ".join(context_parts),
        }
        return record, handles

    # ------------------------------------------------------------------ joined notes

    def _join(self, joined: JoinedText) -> None:
        if len(joined.parts) < 2:
            return
        if not certain_join(joined, self.note.note_handles):
            self.stats["join_uncertain"] += 1
            return
        if not self._free(joined.handles):
            self.stats["join_text_without_annotation"] += 1
            return
        consumed = self._paragraph(joined, f"note:{self.note.drawing_id}:{joined.handles[0]}")
        if consumed:
            self._drop(consumed)
            self.stats["joins_read"] += 1
            self.stats["joined_texts"] += len(consumed)

    def _paragraph(self, joined: JoinedText, paragraph_id: str, *, footer: bool = False) -> tuple[str, ...]:
        """One record per sentence of ``joined``; the texts they hold (none when it cannot be rebuilt)."""

        written = self._write(joined)
        if written is None or not self._free(written.handles):
            self.stats["paragraph_not_rebuilt"] += 1
            return ()
        if written.unplaced:
            self.stats["overlay_not_placed"] += len(written.unplaced)
        text = written.text
        item = self._item(written.handles, text)
        sentences = [(start, end) for start, end in sentence_spans(text) if text[start:end].strip()]
        rows = []
        for position, (start, end) in enumerate(sentences):
            handles = list(dict.fromkeys(handle for a, b, handle in written.spans if a < end and start < b))
            if not handles:
                continue
            record = self._base(handles, text[start:end].strip(), source_kind="table_footer" if footer else "joined_annotation")
            record["locator"].update({
                "paragraph_handles": list(written.handles),
                "line_count": joined.line_count,
                "sentence": position + 1,
                "sentence_count": len(sentences),
            })
            record["note_paragraph"] = {"id": paragraph_id, "item": item}
            rows.append(record)
            self.stats["footer_records" if footer else "sentence_records"] += 1
        if not rows:
            return ()
        self._insert(written.handles, rows)
        return written.handles

    # ------------------------------------------------------------------ shared

    def _item(self, handles: Sequence[str], text: str) -> str | None:
        for handle in handles:
            number = self.note.items.get(handle)
            if number:
                return number
        return item_number(text)

    def _reading(self, joined: JoinedText | None) -> str:
        if joined is None:
            return ""
        written = self._write(joined)
        return (written.text if written is not None else joined.reading).strip()

    def _base(self, handles: Sequence[str], text: str, *, source_kind: str) -> dict[str, Any]:
        first = self.records[self.index_of[handles[0]]]
        indexes = [self.index_of[handle] for handle in handles]
        refs: list[str] = []
        boxes = []
        for index in indexes:
            source = self.records[index]
            refs.extend(str(ref) for ref in source.get("source_refs") or () if str(ref))
            box = source.get("bbox")
            if isinstance(box, Sequence) and len(box) >= 4:
                boxes.append([float(value) for value in box[:4]])
        record = {
            key: first[key]
            for key in (
                "drawing_id", "drawing_number", "drawing_title", "sheet_id", "sheet_ref",
                "region_id", "region_ref", "document_context", "annotation_id", "annotation_ref",
                "source_record_id",
            )
            if key in first
        }
        locator = dict(first.get("locator") or {})
        locator.update({
            "annotation_ids": [self.records[index].get("annotation_id") for index in indexes],
            "handles": list(handles),
        })
        record.update({
            "raw_text": text,
            "text": text,
            "source_kind": source_kind,
            "handle": handles[0],
            "handles": list(handles),
            "source_refs": list(dict.fromkeys(refs)),
            "bbox": [
                min(box[0] for box in boxes), min(box[1] for box in boxes),
                max(box[2] for box in boxes), max(box[3] for box in boxes),
            ] if boxes else first.get("bbox"),
            "locator": locator,
            "source_index": min(indexes),
        })
        if any(index in self.restored for index in indexes):
            record["layout_flags"] = ["degree_sign_restored"]
        return record

    def _insert(self, handles: Iterable[str], rows: list[dict[str, Any]]) -> None:
        first = min(self.index_of[handle] for handle in handles)
        self.inserted.setdefault(first, []).extend(rows)


__all__ = [
    "NoteSheet",
    "certain_join",
    "clear_note_cache",
    "degree_restored",
    "item_number",
    "layout_inputs",
    "layout_records",
    "note_sheet",
    "project_sheet_port",
    "read_note_sheet",
    "sentence_spans",
    "text_table_payload",
    "written_text",
]
