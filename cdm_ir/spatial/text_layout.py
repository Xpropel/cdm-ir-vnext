"""Text layout geometry shared by the tool-time evidence index and the compile pipeline.

Two pure readings of drawn text, written once (architecture WP1-3 D1/D2, cross-sheet design X1):

* :func:`join_same_line` groups text entities that are one written line, or lines read as one (a sentence or
  a paragraph wrapped over several lines), and keeps every part's handle and its character span in the
  joined string.
* :func:`read_tables` reads every ruled table in a region into row and column bands and cells (merged cells,
  slashed "not applicable" cells, split header cells, header rows and columns asserted only on evidence, the
  rules bounding each cell, the items written in each cell) and reports the grids it rejected and why;
  :func:`table_grids` and :func:`table_bands` are its short forms.

Inputs are this module's own frozen :class:`TextBox` and :class:`Segment`, so the readers and the
compiler can both call it. No I/O, no globals, no LLM; the same input gives the same output, whatever the
order of the input.

Units. Coordinates are drawing units. Every geometric tolerance below is a multiple of a text height
``h`` (the larger height of the pair being compared, the line's height, or for a table the median height
of the texts passed in), never an absolute length, because drawing units differ between projects (here 1 unit
is one paper millimetre; elsewhere it is a model millimetre at 1:100). Ratios and fractions are unitless.
Interpretation is left to callers: a cell is reported where its rules put it, a header only where geometry
or the form of its texts supports it, and nothing here reads project words.
"""

from __future__ import annotations

import bisect
import math
import re
import statistics
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace

from cdm_ir.spatial.cells import AxisSegment, axis_segment, cluster_positions, merged_intervals

Box = tuple[float, float, float, float]
Point = tuple[float, float]

# --------------------------------------------------------------------------- tolerances: shared

#: Degrees. Texts whose rotations differ by more never join. Drafted text is either aligned or
#: deliberately rotated; this set has 0°, 90° and a few strays at ±0.5°, which the tolerance absorbs.
ROTATION_TOL_DEG = 1.0
#: Text heights per glyph, for width estimates when a text comes without a bbox: full-width (CJK)
#: glyphs 1.0, others 0.6 (the readers' ``TextInfo`` uses the same advances).
WIDE_GLYPH_ADVANCE = 1.0
NARROW_GLYPH_ADVANCE = 0.6
#: Text heights between the baselines of an MTEXT's lines (AutoCAD default 5/3), for estimated boxes.
LINE_SPACING = 5.0 / 3.0

# --------------------------------------------------------------------------- tolerances: join_same_line

#: × larger height. Two texts are on one baseline when their bottoms (or vertical centres, for texts of
#: different heights) differ by at most this. The next written line is at least 1.3 h away.
BASELINE_TOL = 0.25
#: Ratio. Smaller / larger height for a same-line join. A value written into a blank is often smaller
#: (04/33 ``82D00`` P8 is 3.85 beside 4.60, ratio 0.84); below 0.6 it is a different kind of text.
HEIGHT_RATIO_MIN = 0.6
#: × larger height. Gap along the line up to which two pieces are joined. Word gaps and fill-in blanks
#: measure 0.3–1.2 h with estimated boxes (``82B88`` → ``82D00`` is 1.13 h).
SAME_LINE_GAP = 1.5
#: × larger height. Gaps between ``SAME_LINE_GAP`` and this are not joined but flagged
#: ``not_joined_wide_gap``; beyond it two texts are unrelated.
UNCERTAIN_GAP = 4.0
#: × larger height. Overlap of estimated boxes still read as touching (glyph widths are estimates);
#: more overlap is a text drawn over another, flagged ``not_joined_overlap``.
OVERLAP_TOL = 0.5
#: × smaller height. The right piece of a line starts at least this far right of the left piece's start
#: (texts starting together are stacked, not side by side).
MIN_ADVANCE = 0.3
#: × height of the right text. Its left edge is a column margin when at least ``COLUMN_MIN_PEERS``
#: other texts start within this distance of it, within ``COLUMN_REACH`` above or below.
COLUMN_ALIGN_TOL = 0.5
COLUMN_REACH = 8.0
COLUMN_MIN_PEERS = 2
#: × larger height. Two pieces of running text (two characters or more, ``_prose``) at least this far apart
#: whose left edges both recur on another line within ``COLUMN_REACH`` (that line splits at the same two
#: places) are two columns, flagged ``not_joined_column``: a two-column layout of only two lines has one peer
#: per column, too few for ``COLUMN_MIN_PEERS``. Numbers and units ("0.30" "KN/m2", 01/33) and characters
#: drawn one by one (05/33) recur the same way and are not columns.
COLUMN_PAIR_GAP = 0.5
#: Ratio. Smaller / larger height for a wrapped continuation (body text of one sentence has one size).
CONTINUATION_HEIGHT_RATIO = 0.8
#: × height. Vertical gap from a line's bottom to the next line's top for a wrap; note pitch here is
#: 1.6 h (gap 0.6 h), cell lines are tighter (01/33 ``96DAB`` → ``96E30``: 0.06 h). Overlap allowed up
#: to ``LINE_OVERLAP_MAX`` because heights are cap heights.
LINE_GAP_MAX = 1.0
LINE_OVERLAP_MAX = 0.3
#: × height. The wrapped line may start this far right of the first (hanging indent after a numeral) …
INDENT_MAX = 4.0
#: … or this far left of it: a paragraph's first line is indented two full-width characters (03/33
#: ``83D31`` starts 2.00 h left of ``83D30``; 04/33 ``82CFF`` 1.08 h left of ``82B89``).
INDENT_BACK = 2.5
#: × height. A line shorter than ``WRAP_MIN_WIDTH`` is a label, not a wrapped line; between
#: ``WRAP_SOFT_WIDTH`` and it the wrap is flagged ``possible_continuation`` instead of joined.
WRAP_MIN_WIDTH = 6.0
WRAP_SOFT_WIDTH = 3.0
#: The first line of a wrap reaches at least as far right as the next line minus the larger of
#: ``WRAP_SLACK`` heights and ``WRAP_SLACK_SHARE`` of its own width (estimated widths err; 06/33
#: ``6B8DB`` ends 2.83 h, 0.12 of its width, before ``6B8EF``); a shortfall is flagged, not joined.
WRAP_SLACK = 2.0
WRAP_SLACK_SHARE = 0.25
#: Fraction of the next line's length the first line spans. Below it the first line is a heading over a
#: longer body (01/33 ``93ECE`` "1.工程地质及水文地质概况" over ``93ECF``) and nothing is flagged, unless it
#: ends with a semicolon and the next line hangs under its item marker: one item's clauses (01/33 "a. La=ζLab
#: 一般情况下ζ取1.0;" over ``93F68`` "但当带肋钢筋…ζ取1.10;"), flagged ``possible_continuation``.
WRAP_REACH_MIN = 0.5
#: × height. Two candidate next lines whose gaps differ by at most this are a tie
#: (``ambiguous_continuation``).
CONTINUATION_TIE = 0.2
#: × height. Lines no longer than this that start with the same character are parallel items, flagged
#: rather than joined (04/33 ``82DE7``/``82DE8`` "当 D≤250时…"/"当 D>250时…", the code list ``837AF``,
#: ``8387B``); in longer prose a shared first character is chance (``82CEC`` → ``82CED`` 水…/水…).
PARALLEL_MAX_WIDTH = 12.0
#: Fraction. A segment separates two texts when it covers at least this share of the band between them
#: (the shared height for neighbours on a line, the overlapping width for a line and its continuation).
SEPARATOR_COVER = 0.5
#: × height. A separator between two pieces of a line lies after the left piece's start plus this and
#: before the right piece's start plus this.
SEPARATOR_INSET = 0.3
#: Sine of the angle to the reading direction above which a segment is transverse (crosses a line).
TRANSVERSE_SIN = 0.5
#: Characters. A text this short drawn inside another text's extent, over a blank of it, is read at that blank
#: (06/33 ``6B8EB`` "φ" over the space of "T4 18"; 12/33 ``44E49`` "86" over "第 页。"; 14/33 ``447DB`` "4φ12"
#: over "内配 的钢筋.", as on 16/33, 19/33, 21/33, 23/33, 25/33); it is an :class:`Overlay` of that text.
#: Without a blank under it, it is flagged ``overlay_unplaced``. Four and five read this set alike; at six,
#: 14/33 ``447DA`` "φ6@200", drawn over the end of the same sentence, would take that blank first.
OVERLAY_MAX_CHARS = 5
#: Characters. How far the blank may be from the character estimated under the overlay's centre. Glyph
#: widths are estimates (``NARROW_GLYPH_ADVANCE``, ``WIDE_GLYPH_ADVANCE``): the blanks of this set lie 0-6
#: characters from the estimate (32/33 "设2 8拉筋" 6, 06/33 "另加 4-150" 3), whichever widths are assumed.
OVERLAY_CHAR_TOL = 8
#: Fraction of the overlay's height that lies within the text it is drawn over (across the line).
OVERLAY_ACROSS = 0.5
#: A text of one character (a sign may lead it) right after another (gap at most ``SCRIPT_GAP`` of the
#: other's height), ``SCRIPT_RATIO_MIN``–``SCRIPT_RATIO_MAX`` of its height and raised (lowered) by at
#: least ``SCRIPT_SHIFT`` of it is its superscript (subscript): joined without a separator, ``TextPart.script``
#: set (01/33 ``KN/m`` + "2": ratio 0.57, raised 0.70 h; units and indices never exceed 0.8 of the text).
#: In this set such characters follow their text at 0.39-0.70 h (05/33 ";", 01/33 "2" after ``KN/m``); the
#: nearest that is none, 1.06 h (04/33 "A" after "图七"). Longer texts in those places are dimensions and
#: labels (29/33 "550" at 0.67 h, 04/33 "钢筋网" at 0.53 h), never scripts.
SCRIPT_RATIO_MIN = 0.4
SCRIPT_RATIO_MAX = 0.8
SCRIPT_SHIFT = 0.25
SCRIPT_GAP = 0.85

# --------------------------------------------------------------------------- tolerances: table_bands

#: Ratio |off-axis| / length up to which a segment is a horizontal or vertical rule (about 0.6°);
#: anything steeper is a diagonal. Same value as ``cells.DEFAULT_AXIS_TOL``.
AXIS_TOL = 0.01
#: × table text height. Segments shorter than this are ignored (glyph strokes, ticks).
MIN_RULE_LENGTH = 0.5
#: × table text height. Parallel rules closer than this are one rule: doubled (bold) or misaligned
#: drafting. Rules drawn twice in this set coincide (12/33: every cell drawn as its own outline) or lie
#: within 0.02 h (without any merging a 12/33 detail reads as a table); the nearest foreign parallel line
#: is 0.737 h from a table rule (12/33 dimension line ``4E9FC``, merged from 0.75 on), the closest
#: separate rules of a table 1.50 h apart (01/33 耐久性表). Results are the same for 0.02-0.7.
RULE_MERGE_TOL = 0.45
#: × table text height. Collinear pieces with gaps up to this are one continuous rule (broken lines). A cell
#: side with more of its length than this undrawn, a gap no broken rule bridges, is drawn short
#: (``partial_edge``, an outer side ``open_border``, counted by ``MAX_PARTIAL_SIDE_SHARE``): the sides of
#: this set are drawn whole but for two 0.035 h and 0.055 h short (01/33 砌体表, 0.983 and 0.992 of their
#: length), and the open borders of the column schedules leave 26-328 h undrawn.
PIECE_GAP_TOL = 0.5
#: × table text height. A rule ending within this of a rule across it touches it (one table). The rules
#: of every table in this set meet within 0.000001 h (0 itself loses a joint of 01/33 to rounding); the
#: closest foreign lines are the leader lines of section sketches in column schedules, 0.204 h short of a
#: table rule (13/33 ``5C03F``), then 0.276 h (12/33 ``4E321``) and 0.356 h (07/33). A drawing joined to
#: its cell anyway is cut off structurally (``drawing_in_cell``). Parallel pieces touch only as one rule
#: (``RULE_MERGE_TOL``, ``PIECE_GAP_TOL``).
TOUCH_TOL = 0.1
#: Fraction of a cell side covered by rules for the side to count as drawn; sides below it are open and
#: the cells on both sides are one merged cell.
EDGE_RULED_MIN = 0.5
#: Fraction of the table width (height) an internal rule covers to close the header block.
FULL_RULE_COVER = 0.9
#: Fraction of the rows (columns) the header block may take; a closing rule found deeper is not a header.
#: The deepest header block of this set takes half of its table (01/33 砌体表: three header columns of six);
#: no table has a deeper closing rule that this bound turns away.
HEADER_MAX_SHARE = 0.75
#: ``digit_contrast`` evidence for a header block: the block reads as labels (at most
#: ``HEADER_DIGIT_SHARE_MAX`` of its cells hold a digit, scripts aside) and some column's cells in it are
#: words over two or more body cells of which at least ``BODY_DIGIT_SHARE_MIN`` hold a digit, or two
#: columns of words are each over a single value with digits (one row of values or sparse columns; 15/33,
#: 28/33, 29/33: a beam table of one row under "编号 梁截面b×h 上部纵筋 下部纵筋 箍筋"). In every header
#: of this set some column reaches 0.93; in every first data row taken for a header (04/33, 01/33 T1/T8,
#: the column schedules) none exceeds 0.0. The block share keeps a data row holding one prose cell (07/33
#: 墙柱配筋表 "未画出的框架柱箍筋见柱配筋表" among φ10@100 …, 0.83 of its cells with digits) from reading
#: as a header; the header blocks of this set hold at most 0.5 (01/33 "净跨 h As1 As2 As3 过梁断面").
HEADER_DIGIT_SHARE_MAX = 0.65
BODY_DIGIT_SHARE_MIN = 0.5
#: Fraction of the body rows whose cells in the left block are words for ``digit_contrast`` evidence of
#: header columns (and at least one such row has digits in its other cells). Label columns of this set
#: are 1.0; value columns taken for labels (01/33 T3/T4/T6, 07/33 墙身表) are 0.0.
ROW_LABEL_SHARE = 0.5
#: Columns. ``key_row`` evidence: every cell of the row past the header columns is one token, and more than
#: half of them, at least this many, start a longer text of their column (11/33 柱名 row "KZ-33" under
#: "KZ-33 700x600 …"; its "LZ-36" is drawn over a section labelled "KZ-36", hence a majority, not all).
KEY_ROW_MIN = 2
#: × table text height. An outer band thinner than this holding no text is a double border, merged.
THIN_BAND = 0.8
#: × table text height, and share of the cell's shorter side (the smaller wins): how close a diagonal's
#: ends must be to two opposite corners of a cell to be that cell's slash.
CORNER_TOL = 0.5
CORNER_TOL_SHARE = 0.2
#: Fraction of a text's box inside its cell below which it is reported ``text_straddles_rule``.
STRADDLE_MIN_INSIDE = 0.75
#: × table text height. A rule piece bounds a cell side when it runs along the side for more than this.
EDGE_PIECE_MIN = 0.1
#: Fraction of the smaller height two texts in one cell overlap vertically to be on one line.
CELL_LINE_OVERLAP = 0.5
#: Fraction of a text's box inside the table extent for the text to belong to the table.
GRID_MIN_INSIDE = 0.5
#: Fraction of a text's extent along a side within one column (row) band for the text to sit in that column
#: beyond the side (``outside_handles``); such texts between rules running on past the side, in two or more
#: of its columns, make a ``truncated_outline`` note.
TRUNCATION_INSIDE = 0.8
#: Fraction of cells holding text (or a slash); a ruled grid below it is a drawing, not a table.
#: Cells outside the outline of a table that is not a rectangle do not count.
MIN_TEXT_CELL_SHARE = 0.2
#: Cells. Fewer cells with text or a slash cannot pair a label with a value; such boxes on 04/33 are
#: dimensioned details (``b``/``h`` in a frame of lines).
MIN_FILLED_CELLS = 3
#: Cells holding a text without digits. A table labels its values (every table of the set has a header
#: or row names in words); a grid whose every text holds a digit is a dimensioned section (30/33 and
#: 31/33 details read 600, 75, 150, φ8@100 …).
MIN_LABEL_CELLS = 1
#: Fraction of cell sides drawn short (more of their length than ``PIECE_GAP_TOL`` undrawn). No cell side
#: of the 28 tables of this set is short (0.0); the details that reach this check are 0.07-0.47, those above
#: it (04/33, 30/33, 31/33, 33/33: 0.23-0.47) rejected here, the others by the checks after it. This check and
#: ``MAX_LOOSE_END_SHARE`` back each other up: with either at any value 0-1 the 33 sheets give the same 28
#: grids; with both off, nine details (02/33, 04/33, 12/33, 31/33) read as tables. Above it the grid is
#: a drawing and is not returned.
MAX_PARTIAL_SIDE_SHARE = 0.2
#: Fraction of the texts in a grid that straddle a rule (``STRADDLE_MIN_INSIDE``). Real tables are at most
#: 0.04; labelled details 0.12-0.5, because their labels sit on the lines they name. Above it: a drawing.
MAX_STRADDLE_SHARE = 0.2
#: Of the two ends of each inner rule of a grid, the fraction that lie inside its outline on nothing (no
#: rule across within ``PIECE_GAP_TOL``) above which the grid is a drawing: a table's inner rules end on
#: other rules or at its outline (a gap between two spans of a rule is a broken side, ``partial_edge``; a
#: gap in the border an ``open_border``). No inner rule end of the tables of this set is loose (0 of 718);
#: the labelled details of 04/33 have 0.09-0.27 of theirs loose (one at 0.03 is rejected by the other
#: checks). See ``MAX_PARTIAL_SIDE_SHARE`` for its margin.
MAX_LOOSE_END_SHARE = 0.08
#: × table text height. A cell (or the extent of cells joined by undrawn sides) at least ``FRAME_CELL_MIN``
#: long and ``FRAME_CELL_THICK`` across is the drawing area of a sheet border with its title block, and
#: the grid is not returned. Frames of this set measure 219-517 h by 28-395 h; the longest table cell is
#: 68 h (31/33 材料表 title row, 4 h across), the largest 64 h by 51 h (07/33 section cell).
FRAME_CELL_MIN = 120.0
FRAME_CELL_THICK = 20.0
#: × table text height. Pieces of one rule further apart than this are reported ``misaligned_rule``.
MISALIGN_NOTE_TOL = 0.05
#: Minimum row and column bands of a table.
MIN_BANDS = 2

_EPS = 1e-9

_MARKER = (
    r"(?:[(（]\s*(?:\d{1,2}|[一二三四五六七八九十]{1,3}|[A-Za-z])\s*[)）]"
    r"|\d{1,2}\s*[)）]"
    r"|\d{1,2}\s*[.．、](?!\d)"
    r"|[一二三四五六七八九十]{1,3}\s*[、.．]"
    r"|[A-Za-z]\s*[.)](?![A-Za-z0-9])"
    r"|[\u2460-\u2473\u2776-\u277f])"
)
_ITEM_START_RE = re.compile(rf"^\s*{_MARKER}")
_BARE_MARKER_RE = re.compile(rf"^\s*{_MARKER}\s*[.．]?\s*$")
#: A note heading ("注:", "说明:", "附注:"); a line starting with one is never the wrap of the line above.
_NOTE_HEAD_RE = re.compile(r"^\s*(?:注|说明|附注)\s*\d{0,2}\s*[:：]")
_TERMINATOR_RE = re.compile(r"[。！!？?．.]\s*$")
_SEMICOLON_END_RE = re.compile(r"[；;]\s*$")
_DIGIT_DOT_END_RE = re.compile(r"\d\.\s*$")
_DIGIT_RE = re.compile(r"\d")
_ASCII_WORD_RE = re.compile(r"[A-Za-z]{3,}")
_SCRIPT_TEXT_RE = re.compile(r"[+\-−]?\S")
_PUNCTUATION = frozenset("，,。．.；;：:、！!？?（）()【】[]《》<>“”\"‘’'—…")
_OPENING = frozenset("(（[【《<“‘\"'")
_RUN_ON_ENDS = frozenset("-－~～")
_BLANKS = frozenset(" \u3000")


# --------------------------------------------------------------------------- inputs


def _finite(*values: float) -> bool:
    return all(math.isfinite(value) for value in values)


def _point(raw: Sequence[float], name: str) -> Point:
    if len(raw) != 2:
        raise ValueError(f"{name} needs two coordinates, got {raw!r}")
    x, y = float(raw[0]), float(raw[1])
    if not _finite(x, y):
        raise ValueError(f"{name} is not finite: {raw!r}")
    return (x, y)


@dataclass(frozen=True, slots=True)
class TextBox:
    """One text entity in drawing units.

    Give ``bbox`` (its world axis-aligned extent; for rotated text the extent of the rotated box), or
    ``insert`` (bottom-left of the text, i.e. a left-aligned baseline start) with ``height``. With a ``bbox``
    the box is used and ``insert`` is ignored; without one the extent is estimated from ``insert``,
    ``height`` and glyph advances. ``height`` is derived from ``bbox`` when absent. ``rotation_deg`` is
    counter-clockwise; reading runs along it. ``text`` is the string the joined result is built from
    (callers pass the normalised value they match against and keep their raw text by handle).
    """

    handle: str
    text: str
    bbox: Box | None = None
    insert: Point | None = None
    height: float | None = None
    rotation_deg: float = 0.0
    layer: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "handle", str(self.handle))
        object.__setattr__(self, "text", str(self.text))
        if self.bbox is not None:
            if len(self.bbox) != 4:
                raise ValueError(f"bbox needs four numbers, got {self.bbox!r}")
            x0, y0, x1, y1 = (float(value) for value in self.bbox)
            if not _finite(x0, y0, x1, y1):
                raise ValueError(f"bbox is not finite: {self.bbox!r}")
            object.__setattr__(self, "bbox", (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
        if self.insert is not None:
            object.__setattr__(self, "insert", _point(self.insert, "insert"))
        if self.height is not None:
            height = float(self.height)
            if not _finite(height) or height <= 0.0:
                raise ValueError(f"height must be a positive number, got {self.height!r}")
            object.__setattr__(self, "height", height)
        rotation = float(self.rotation_deg)
        if not _finite(rotation):
            raise ValueError(f"rotation_deg is not finite: {self.rotation_deg!r}")
        object.__setattr__(self, "rotation_deg", rotation)
        if self.bbox is None and (self.insert is None or self.height is None):
            raise ValueError(f"text {self.handle!r} needs a bbox, or an insert point and a height")


@dataclass(frozen=True, slots=True)
class Segment:
    """One straight line piece in drawing units (split polylines into pieces sharing the handle)."""

    handle: str
    start: Point
    end: Point
    layer: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "handle", str(self.handle))
        object.__setattr__(self, "start", _point(self.start, "start"))
        object.__setattr__(self, "end", _point(self.end, "end"))

    @property
    def length(self) -> float:
        return math.hypot(self.end[0] - self.start[0], self.end[1] - self.start[1])


def _text_key(item: TextBox) -> tuple:
    return (
        item.handle, item.text, item.bbox or (), item.insert or (), item.height or 0.0,
        item.rotation_deg, item.layer or "",
    )


def _segment_key(segment: Segment) -> tuple:
    return (segment.handle, segment.start, segment.end, segment.layer or "")


# --------------------------------------------------------------------------- outputs


@dataclass(frozen=True, slots=True)
class LayoutNote:
    """Something irregular or uncertain, with the handles it concerns. ``code`` is from a closed set."""

    code: str
    handles: tuple[str, ...] = ()
    detail: str = ""


def _note_key(note: LayoutNote) -> tuple:
    return (note.code, note.handles, note.detail)


def _sorted_notes(notes: Iterable[LayoutNote]) -> tuple[LayoutNote, ...]:
    return tuple(sorted(set(notes), key=_note_key))


@dataclass(frozen=True, slots=True)
class TextPart:
    """One input text inside a joined string: ``text[start:end]`` is exactly that entity's ``text``.

    ``line`` is the visual line (0 = first) the part is on. ``script`` is ``superscript`` or ``subscript``
    for a small raised or lowered text read right after the part before it (no separator), else None.
    """

    handle: str
    start: int
    end: int
    line: int
    script: str | None = None


@dataclass(frozen=True, slots=True)
class Overlay:
    """A short text drawn over a blank inside a part of the joined string (a rebar symbol, a superscript).

    It is read at ``text[offset:offset + replaces]`` (the blank it covers): :attr:`JoinedText.reading`
    substitutes it; ``text`` and the part spans are left as drawn. ``kind`` is ``symbol``, ``superscript``
    (raised) or ``subscript`` (lowered), read from where the overlay sits across the host's line only: the
    same symbol may come out either way (06/33 "φ" ``6B8EB`` subscript, ``6B8ED`` symbol, in one sentence).
    ``host`` is the handle of the part it is drawn over.
    """

    handle: str
    text: str
    offset: int
    replaces: int
    host: str
    kind: str


@dataclass(frozen=True, slots=True)
class JoinedText:
    """Texts read as one: one written line, or lines read as one (a sentence or a whole paragraph wrapped over
    several lines, a table cell), in reading order.

    Parts on one visual line are concatenated directly; a single space is inserted only between two ASCII
    letters or digits (``C30`` ``HRB400`` stay two tokens), and nothing before a script. Where a line wraps
    onto the next nothing is inserted (``大于150`` + ``mm时`` reads ``150mm``) but a space after a line of
    English (ASCII words only, no hyphen at its end); two digits meeting at a wrap are flagged
    ``digits_across_wrap``, and ``TextPart.line`` shows where the wrap is. Between separate items of a
    table cell the same-line rule applies. ``line_count`` counts visual lines. Texts drawn over a blank of
    a part are ``overlays`` (see :class:`Overlay`); ``reading`` is the text with them in place.
    """

    text: str
    parts: tuple[TextPart, ...]
    bbox: Box
    rotation_deg: float
    height: float
    line_count: int
    notes: tuple[LayoutNote, ...] = ()
    overlays: tuple[Overlay, ...] = ()

    @property
    def handles(self) -> tuple[str, ...]:
        """Handles of the parts, in reading order (overlays not included; see :attr:`all_handles`)."""

        return tuple(part.handle for part in self.parts)

    @property
    def all_handles(self) -> tuple[str, ...]:
        """Handles of the parts, then of the overlays: every input text this result holds."""

        return self.handles + tuple(overlay.handle for overlay in self.overlays)

    @property
    def reading(self) -> str:
        """``text`` with every overlay read in place of the blank it covers."""

        text = self.text
        for overlay in sorted(self.overlays, key=lambda item: (-item.offset, item.handle)):
            text = text[:overlay.offset] + overlay.text + text[overlay.offset + overlay.replaces:]
        return text

    def span(self, handle: str) -> tuple[int, int] | None:
        """Character span of the first part with this handle."""

        for part in self.parts:
            if part.handle == handle:
                return (part.start, part.end)
        return None

    def part_at(self, offset: int) -> TextPart | None:
        """The part holding character ``offset`` (separators belong to no part)."""

        for part in self.parts:
            if part.start <= offset < part.end:
                return part
        return None

    def handles_for(self, start: int, end: int) -> tuple[str, ...]:
        """Handles of the parts overlapping ``text[start:end]``, in reading order."""

        return tuple(part.handle for part in self.parts if part.start < end and start < part.end)


@dataclass(frozen=True, slots=True)
class Band:
    """A row (``low``/``high`` are y) or column (x) band between two rule positions."""

    index: int
    low: float
    high: float

    @property
    def size(self) -> float:
        return self.high - self.low


class _Hints(frozenset):
    """A frozenset of hints that iterates and prints in sorted order: the order of a set of strings changes
    with ``PYTHONHASHSEED``, and two builds must give the same bytes."""

    __slots__ = ()

    def __iter__(self) -> Iterator[str]:
        return iter(sorted(frozenset.__iter__(self)))

    def __repr__(self) -> str:
        return f"frozenset({{{', '.join(map(repr, self))}}})" if self else "frozenset()"


@dataclass(frozen=True, slots=True)
class Cell:
    """A table cell: elementary band ``row``/``col`` (0 = top / left) and its spans.

    ``content`` joins the texts inside in reading order; ``other_texts`` holds texts of another rotation.
    ``items`` are the same texts read as :func:`join_same_line` reads them, the cell's sides being the
    margins (a line wraps unless it ends a sentence, the next one starts a numbered item, or it stops short
    of the cell's widest line while the next one is neither centred under it nor opens a bracket): each
    item one :class:`JoinedText`, a footnote cell with three notes has three items, a label wrapped over
    four lines of a narrow cell one; in reading order, every text of the cell in exactly one item.
    ``diagonal`` is ``slash`` (a corner-to-corner diagonal over an empty cell: not applicable), ``cross``
    (two diagonals, empty), ``split`` (texts on both sides: a split header cell), ``slash_with_text``
    (texts on one side only; undecided) or None. For a ``split`` cell, ``column_label`` is the text on the
    side of the top-right corner (the label of the columns) and ``row_label`` the other one (the label of
    the rows). ``edge_cover`` is the drawn share of the top, bottom, left and right sides; ``edge_handles``
    the rules on them (top, bottom, left, right order).

    ``is_header`` / ``is_row_header``: the cell lies in rows / columns the grid asserts as header on evidence
    (``TableGrid.header_row_indices`` / ``header_col_indices``). A cell in the positional header block
    without evidence is not a header; it has the ``header_candidate`` (``header_col_candidate``) hint.
    ``hints`` is the evidence behind those flags and more (see ``TableGrid``), a frozenset that iterates
    and prints in sorted order.
    """

    row: int
    col: int
    row_span: int
    col_span: int
    bbox: Box
    content: JoinedText | None
    other_texts: tuple[JoinedText, ...]
    diagonal: str | None
    diagonal_handles: tuple[str, ...]
    edge_cover: tuple[float, float, float, float]
    edge_handles: tuple[str, ...]
    is_header: bool
    is_row_header: bool
    hints: frozenset[str]
    items: tuple[JoinedText, ...] = ()
    column_label: JoinedText | None = None
    row_label: JoinedText | None = None

    @property
    def text(self) -> str:
        return self.content.text if self.content is not None else ""

    @property
    def reading(self) -> str:
        """``text`` with overlays (symbols, superscripts drawn over blanks) in place."""

        return self.content.reading if self.content is not None else ""

    @property
    def handles(self) -> tuple[str, ...]:
        found = self.content.all_handles if self.content is not None else ()
        return found + tuple(handle for joined in self.other_texts for handle in joined.all_handles)

    @property
    def not_applicable(self) -> bool:
        return self.diagonal in ("slash", "cross") and self.content is None and not self.other_texts

    @property
    def last_row(self) -> int:
        return self.row + self.row_span - 1

    @property
    def last_col(self) -> int:
        return self.col + self.col_span - 1


@dataclass(frozen=True, slots=True)
class TableGrid:
    """A ruled table read by its rules.

    ``rows`` run top to bottom and ``cols`` left to right over every rule position; ``cells`` are in
    reading order, merged cells once; ``layout[r][c]`` is the index in ``cells`` of the cell covering
    elementary band (r, c).

    Positional structure, from the rules and merged cells only: ``title_rows`` leading rows that are one cell
    across the table; ``candidate_header_rows`` the rows above the first internal rule after the titles that
    spans the width and that no cell crosses (titles included; title rows + 1 when there is none, with a
    ``no_full_width_rule`` note); ``footer_rows`` trailing rows that are one cell across the table, or a
    first-column cell plus one cell across the rest (notes drawn inside the border);
    ``candidate_header_cols`` likewise the columns left of the first rule spanning the body height (column 0
    when there is none, ``no_full_height_rule``).

    Headers are asserted on evidence only; position alone asserts nothing. ``header_row_indices`` are the
    rows read as header: the title rows (evidence ``title_row``), the candidate rows below them when
    ``header_evidence`` holds more than ``title_row``, and the last body row when ``bottom_header_evidence``
    is not empty (a header drawn at the bottom, on ``key_row`` only). ``header_col_indices`` are the
    candidate columns when ``header_col_evidence`` is not empty. Evidence, from geometry and the form of the
    texts only: ``split_header`` (a cell of the block split by a diagonal), ``spanning_header`` (a cell of
    words in the block spans columns that are split below it, or rows that are split beside it when the
    rows under the block's first one hold words only), ``digit_contrast`` (words in the block over a column
    (beside a row) whose other cells mostly hold digits; where columns hold one value each, a single row of
    values or sparse columns, two such columns), ``key_row`` (each cell of the row is one token that starts
    a longer text in its column: a row of column names). ``header_rows`` counts the leading header rows
    (titles included), ``header_cols`` the leading header columns; ``body_rows`` the rows that are neither
    header nor footer. Callers holding other evidence (a keyword table, say) pass the rows or columns to
    :meth:`column_headers`, :meth:`row_headers` and :meth:`body_cells` (``rows=grid.candidate_header_rows``
    reads the positional block).

    ``rule_handles`` are the segments forming the grid, sorted and without repeats. ``outside_handles`` are
    the texts read into no grid that sit just outside it in line with it: beyond a side, within one of the
    side's columns (rows; ``TRUNCATION_INSIDE`` of the text's extent), no farther from the side than a row of
    the table (its median row) or than the two rules bounding that column run on past the side. When texts
    lie between such rules running on past a side in two or more of its columns (rows), the table goes on
    beyond its outline: a ``truncated_outline`` note.
    ``text_height`` is the height ``h`` all tolerances were scaled by.

    A table whose outline is not a rectangle (a column schedule whose columns have different numbers of
    storeys) is read on its bounding rules: an outer rule that closes any column of it is kept however
    little of the width it covers. The empty space beyond its outline, reached through an undrawn stretch
    of the bounding border, comes as cells with the ``outside`` hint, never header.

    Cell hints: ``header_row``, ``header_col``, ``header_candidate``, ``header_col_candidate``,
    ``title_row``, ``footer_row``, ``first_row``, ``first_col``, ``full_width``, ``spans_rows``,
    ``spans_cols``, ``groups_below`` (spans columns that are split below it), ``groups_right`` (spans rows
    that are split to its right), ``has_digits``, ``no_digits``, ``empty``, ``split_header``,
    ``not_applicable``, ``outside``.
    """

    bbox: Box
    rows: tuple[Band, ...]
    cols: tuple[Band, ...]
    cells: tuple[Cell, ...]
    layout: tuple[tuple[int, ...], ...]
    title_rows: int
    header_rows: int
    footer_rows: int
    header_cols: int
    header_evidence: tuple[str, ...]
    text_height: float
    rule_handles: tuple[str, ...]
    outside_handles: tuple[str, ...]
    notes: tuple[LayoutNote, ...]
    header_row_indices: tuple[int, ...] = ()
    header_col_indices: tuple[int, ...] = ()
    header_col_evidence: tuple[str, ...] = ()
    bottom_header_evidence: tuple[str, ...] = ()
    candidate_header_rows: tuple[int, ...] = ()
    candidate_header_cols: tuple[int, ...] = ()

    @property
    def n_rows(self) -> int:
        return len(self.rows)

    @property
    def n_cols(self) -> int:
        return len(self.cols)

    @property
    def body_rows(self) -> int:
        return len(self.rows) - len(self.header_row_indices) - self.footer_rows

    @property
    def truncated(self) -> bool:
        """Texts outside the outline line up with its columns or rows (see ``truncated_outline`` notes)."""

        return any(note.code == "truncated_outline" for note in self.notes)

    def cell_at(self, row: int, col: int) -> Cell | None:
        if 0 <= row < len(self.layout) and 0 <= col < len(self.layout[row]):
            return self.cells[self.layout[row][col]]
        return None

    def column_headers(self, cell: Cell, rows: Iterable[int] | None = None) -> tuple[Cell, ...]:
        """Header cells over ``cell``'s columns, top to bottom.

        Header rows are ``rows`` when given, else ``header_row_indices``. For a cell outside them: every
        header cell over its columns (a header at the top and one at the bottom both count); for a cell in
        them: the header cells above it.
        """

        chosen = set(self.header_row_indices if rows is None else rows)
        inside = _within(cell.row, cell.last_row, chosen)
        found = [
            other for other in self.cells
            if other is not cell and "outside" not in other.hints and _within(other.row, other.last_row, chosen)
            and other.col <= cell.last_col and cell.col <= other.last_col
            and (other.last_row < cell.row if inside else other.last_row < cell.row or other.row > cell.last_row)
        ]
        return tuple(sorted(found, key=lambda other: (other.row, other.col)))

    def row_headers(self, cell: Cell, cols: Iterable[int] | None = None) -> tuple[Cell, ...]:
        """Header-column cells beside ``cell``'s rows, left to right.

        Header columns are ``cols`` when given, else ``header_col_indices``; cells of title and footer rows
        are never row headers. For a cell in them: the header-column cells left of it.
        """

        chosen = set(self.header_col_indices if cols is None else cols)
        inside = _within(cell.col, cell.last_col, chosen)
        found = [
            other for other in self.cells
            if other is not cell and not other.hints & {"outside", "title_row", "footer_row"}
            and _within(other.col, other.last_col, chosen)
            and other.row <= cell.last_row and cell.row <= other.last_row
            and (other.last_col < cell.col if inside else other.last_col < cell.col or other.col > cell.last_col)
        ]
        return tuple(sorted(found, key=lambda other: (other.col, other.row)))

    def body_cells(self, rows: Iterable[int] | None = None, cols: Iterable[int] | None = None) -> tuple[Cell, ...]:
        """Cells in neither header rows nor header columns, nor footer rows, nor outside the outline.

        Header rows and columns are ``rows`` / ``cols`` when given, else the asserted ones.
        """

        chosen_rows = set(self.header_row_indices if rows is None else rows)
        chosen_cols = set(self.header_col_indices if cols is None else cols)
        return tuple(
            cell for cell in self.cells
            if not cell.hints & {"footer_row", "outside"}
            and not _within(cell.row, cell.last_row, chosen_rows)
            and not (_within(cell.col, cell.last_col, chosen_cols) and "title_row" not in cell.hints)
        )


def _within(first: int, last: int, chosen: set[int]) -> bool:
    return bool(chosen) and all(index in chosen for index in range(first, last + 1))


@dataclass(frozen=True, slots=True)
class RejectedGrid:
    """A group of touching rules with texts that was not read as a table, and why.

    ``reason`` is one of ``too_few_rules`` (fewer than ``MIN_BANDS`` rows or columns, before or after
    trimming stubs), ``drawing_loose_ends`` (``MAX_LOOSE_END_SHARE``), ``too_few_filled_cells``,
    ``sheet_frame``, ``drawing_partial_sides``, ``drawing_straddling_texts``, ``no_label_cells`` (every
    text holds a digit) or ``rotated_rules`` (a lattice of rules at an angle, with texts at that angle:
    not read). ``detail`` gives the measure; ``text_handles`` are the texts whose centres lie in ``bbox``.
    """

    bbox: Box
    reason: str
    detail: str
    rule_handles: tuple[str, ...]
    text_handles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TableReading:
    """Everything :func:`read_tables` found in one region: the grids and the rejected candidates."""

    grids: tuple[TableGrid, ...]
    rejected: tuple[RejectedGrid, ...]
    text_height: float | None


# --------------------------------------------------------------------------- small geometry


def _box_area(box: Box) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _overlap(a: Box, b: Box) -> Box | None:
    x0, y0, x1, y1 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    if x1 < x0 or y1 < y0:
        return None
    return (x0, y0, x1, y1)


def _union(boxes: Iterable[Box]) -> Box:
    items = list(boxes)
    return (
        min(box[0] for box in items), min(box[1] for box in items),
        max(box[2] for box in items), max(box[3] for box in items),
    )


def _rotation_diff(a: float, b: float) -> float:
    diff = abs(a - b) % 360.0
    return min(diff, 360.0 - diff)


def _glyph_advance(char: str) -> float:
    return WIDE_GLYPH_ADVANCE if unicodedata.east_asian_width(char) in {"W", "F"} else NARROW_GLYPH_ADVANCE


def _text_lines(text: str) -> list[str]:
    lines = text.split("\n")
    return lines if lines else [""]


class _Grid:
    """Uniform-grid index over boxes; boxes spanning many cells are scanned linearly."""

    __slots__ = ("_cell", "_boxes", "_cells", "_large")

    def __init__(self, boxes: Sequence[Box], cell: float) -> None:
        self._cell = max(float(cell), 1e-6)
        self._boxes = list(boxes)
        self._cells: dict[tuple[int, int], list[int]] = {}
        large: list[int] = []
        for position, box in enumerate(self._boxes):
            ix0, iy0, ix1, iy1 = self._span(box)
            if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > 256:
                large.append(position)
                continue
            for ix in range(ix0, ix1 + 1):
                for iy in range(iy0, iy1 + 1):
                    self._cells.setdefault((ix, iy), []).append(position)
        self._large = large

    def _span(self, box: Box) -> tuple[int, int, int, int]:
        cell = self._cell
        return (
            math.floor(box[0] / cell), math.floor(box[1] / cell),
            math.floor(box[2] / cell), math.floor(box[3] / cell),
        )

    def query(self, box: Box) -> list[int]:
        ix0, iy0, ix1, iy1 = self._span(box)
        found: set[int] = set(self._large)
        if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > 4 * len(self._cells) + 64:
            found.update(range(len(self._boxes)))
        else:
            for ix in range(ix0, ix1 + 1):
                for iy in range(iy0, iy1 + 1):
                    found.update(self._cells.get((ix, iy), ()))
        return sorted(
            position for position in found
            if _overlap(self._boxes[position], box) is not None
        )


# --------------------------------------------------------------------------- placed text


@dataclass(slots=True)
class _Placed:
    """An input text with its world box, height and rotation resolved."""

    index: int
    item: TextBox
    rotation: float
    height: float
    world: Box
    line_count: int

    @property
    def handle(self) -> str:
        return self.item.handle

    @property
    def text(self) -> str:
        return self.item.text

    @property
    def multiline(self) -> bool:
        return self.line_count > 1


@dataclass(slots=True)
class _Local:
    """A placed text in a frame rotated to its reading direction: along ``a0..a1``, across ``b0..b1``."""

    placed: _Placed
    a0: float
    a1: float
    b0: float
    b1: float

    @property
    def height(self) -> float:
        return self.placed.height

    @property
    def mid(self) -> float:
        return 0.5 * (self.b0 + self.b1)

    @property
    def width(self) -> float:
        return self.a1 - self.a0

    @property
    def box(self) -> Box:
        return (self.a0, self.b0, self.a1, self.b1)


def _axis_aligned(rotation: float) -> bool:
    nearest = round(rotation / 90.0) * 90.0
    return abs(rotation - nearest) <= ROTATION_TOL_DEG


def _estimated_width(text: str, height: float) -> float:
    widths = [sum(_glyph_advance(char) for char in line) for line in _text_lines(text)]
    return max(max(widths, default=0.0) * height, NARROW_GLYPH_ADVANCE * height)


def _box_height(height: float, lines: int) -> float:
    return height * (1.0 + LINE_SPACING * (lines - 1))


def _place(index: int, item: TextBox) -> _Placed:
    rotation = item.rotation_deg % 360.0
    lines = len(_text_lines(item.text.strip("\n"))) if item.text.strip() else 1
    if item.bbox is not None:
        world = item.bbox
        height = item.height if item.height is not None else _height_from_box(world, rotation, lines)
    else:
        height = float(item.height)
        world = _estimated_world(item.insert, height, rotation, item.text, lines)
    return _Placed(index=index, item=item, rotation=rotation, height=height, world=world, line_count=lines)


def _height_from_box(box: Box, rotation: float, lines: int) -> float:
    width, tall = box[2] - box[0], box[3] - box[1]
    angle = math.radians(rotation)
    c, s = abs(math.cos(angle)), abs(math.sin(angle))
    if _axis_aligned(rotation):
        across = tall if c >= s else width
    elif abs(c * c - s * s) > 0.2:
        across = (tall * c - width * s) / (c * c - s * s)
    else:
        across = 0.5 * min(width, tall)
    across = max(across, 1e-6)
    return across / (1.0 + LINE_SPACING * (lines - 1))


def _estimated_world(insert: Point, height: float, rotation: float, text: str, lines: int) -> Box:
    width = _estimated_width(text, height)
    tall = _box_height(height, lines)
    angle = math.radians(rotation)
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    corners = ((0.0, 0.0), (width, 0.0), (width, tall), (0.0, tall))
    xs = [insert[0] + x * cos_a - y * sin_a for x, y in corners]
    ys = [insert[1] + x * sin_a + y * cos_a for x, y in corners]
    return (min(xs), min(ys), max(xs), max(ys))


class _Frame:
    """Coordinates along a reading direction ``theta`` (degrees) and across it (towards the text's top)."""

    __slots__ = ("theta", "ux", "uy", "vx", "vy")

    def __init__(self, theta: float) -> None:
        self.theta = theta
        angle = math.radians(theta)
        self.ux, self.uy = math.cos(angle), math.sin(angle)
        self.vx, self.vy = -math.sin(angle), math.cos(angle)

    def along(self, x: float, y: float) -> float:
        return x * self.ux + y * self.uy

    def across(self, x: float, y: float) -> float:
        return x * self.vx + y * self.vy

    def local(self, placed: _Placed) -> _Local:
        item = placed.item
        height = placed.height
        tall = _box_height(height, placed.line_count)
        if item.bbox is None:
            a0 = self.along(*item.insert)
            b0 = self.across(*item.insert)
            return _Local(placed, a0, a0 + _estimated_width(item.text, height), b0, b0 + tall)
        box = item.bbox
        if _axis_aligned(placed.rotation):
            corners = ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3]))
            alongs = [self.along(x, y) for x, y in corners]
            acrosses = [self.across(x, y) for x, y in corners]
            return _Local(placed, min(alongs), max(alongs), min(acrosses), max(acrosses))
        width_world, tall_world = box[2] - box[0], box[3] - box[1]
        angle = math.radians(placed.rotation)
        c, s = abs(math.cos(angle)), abs(math.sin(angle))
        if c >= s:
            width = (width_world - tall * s) / max(c, _EPS)
        else:
            width = (tall_world - tall * c) / max(s, _EPS)
        width = max(width, NARROW_GLYPH_ADVANCE * height)
        cx, cy = 0.5 * (box[0] + box[2]), 0.5 * (box[1] + box[3])
        ca, cb = self.along(cx, cy), self.across(cx, cy)
        return _Local(placed, ca - 0.5 * width, ca + 0.5 * width, cb - 0.5 * tall, cb + 0.5 * tall)

    def segment(self, segment: Segment) -> tuple[float, float, float, float]:
        """``(a_start, b_start, a_end, b_end)`` of a segment in this frame."""

        return (
            self.along(*segment.start), self.across(*segment.start),
            self.along(*segment.end), self.across(*segment.end),
        )


def _rotation_groups(placed: Sequence[_Placed]) -> list[tuple[float, list[_Placed]]]:
    """Texts clustered by rotation on the circle (gaps up to ``ROTATION_TOL_DEG``), with each group's angle."""

    if not placed:
        return []
    ordered = sorted(placed, key=lambda item: (item.rotation, item.index))
    groups: list[list[_Placed]] = [[ordered[0]]]
    for item in ordered[1:]:
        if item.rotation - groups[-1][-1].rotation <= ROTATION_TOL_DEG:
            groups[-1].append(item)
        else:
            groups.append([item])
    if len(groups) > 1 and groups[0][0].rotation + 360.0 - groups[-1][-1].rotation <= ROTATION_TOL_DEG:
        groups[0] = groups.pop() + groups[0]
    result: list[tuple[float, list[_Placed]]] = []
    for members in groups:
        sx = sum(math.cos(math.radians(item.rotation)) for item in members)
        sy = sum(math.sin(math.radians(item.rotation)) for item in members)
        theta = math.degrees(math.atan2(sy, sx)) % 360.0 if abs(sx) + abs(sy) > _EPS else members[0].rotation
        snapped = round(theta / 90.0) * 90.0
        if abs(theta - snapped) <= ROTATION_TOL_DEG:
            theta = snapped % 360.0
        result.append((theta, members))
    return result


# --------------------------------------------------------------------------- assembling strings


def _ascii_alnum(char: str) -> bool:
    return char.isascii() and char.isalnum()


def _separator(left: str, right: str) -> str:
    if not left or not right or left[-1].isspace() or right[0].isspace():
        return ""
    return " " if _ascii_alnum(left[-1]) and _ascii_alnum(right[0]) else ""


def _english(text: str) -> bool:
    """A line of English: two ASCII words of three letters or more and no CJK letter."""

    return len(_ASCII_WORD_RE.findall(text)) >= 2 and not any(_wide_letter(char) for char in text)


def _assemble(
    pieces: Sequence[tuple[_Placed, int, int, str | None]],
) -> tuple[str, tuple[TextPart, ...], list[LayoutNote]]:
    """``(text, line, item, script)`` in reading order → joined string, part spans and wrap notes.

    On one line: ``_separator``, nothing before a script. At a line change within one item (a wrap): a space
    after a line of English (ASCII words only) not ending in a hyphen, else nothing (CJK lines break inside
    words: "150" | "mm"), and ``digits_across_wrap`` when two digits meet. At a change of item: ``_separator``.
    """

    lines: dict[int, list[str]] = {}
    for placed, line, _, _ in pieces:
        lines.setdefault(line, []).append(placed.text)
    english = {line: _english(" ".join(texts)) for line, texts in lines.items()}
    chunks: list[str] = []
    parts: list[TextPart] = []
    notes: list[LayoutNote] = []
    position = 0
    previous: tuple[_Placed, int, int] | None = None
    for placed, line, item, script in pieces:
        text = placed.text
        if chunks and previous is not None and text:
            before, before_line, before_item = previous
            if line != before_line and item == before_item:
                left, right = before.text.rstrip(), text.lstrip()
                spaced = before.text[-1].isspace() or text[0].isspace()
                gap = " " if english[before_line] and left and right and left[-1] != "-" and not spaced else ""
                if left and right and left[-1].isdigit() and right[0].isdigit():
                    notes.append(LayoutNote(
                        "digits_across_wrap", (before.handle, placed.handle), "joined without a separator",
                    ))
            elif line == before_line and script is not None:
                gap = ""
            else:
                gap = _separator(before.text, text)
            if gap:
                chunks.append(gap)
                position += len(gap)
        chunks.append(text)
        parts.append(TextPart(handle=placed.handle, start=position, end=position + len(text), line=line, script=script))
        position += len(text)
        if text:
            previous = (placed, line, item)
    return "".join(chunks), tuple(parts), notes


@dataclass(slots=True)
class _Marks:
    """What the line reading found besides lines: scripts (index → kind, and → the text they follow),
    overlays (index → host index, blank index, kind), and the item of each text in a cell."""

    scripts: dict[int, str]
    script_hosts: dict[int, int]
    overlays: dict[int, tuple[int, int, str]]
    item_of: dict[int, int]


def _joined(
    lines: Sequence[Sequence[_Placed]],
    theta: float,
    marks: _Marks,
    notes: Iterable[LayoutNote] = (),
    placed_by_index: dict[int, _Placed] | None = None,
) -> JoinedText:
    pieces = [
        (placed, number, marks.item_of.get(placed.index, 0), marks.scripts.get(placed.index))
        for number, line in enumerate(lines)
        for placed in line
    ]
    text, parts, wrap_notes = _assemble(pieces)
    members = [placed for line in lines for placed in line]
    hosts = {placed.index: part for placed, part in zip(members, parts)}
    overlays: list[Overlay] = []
    extra: list[_Placed] = []
    if placed_by_index:
        for index, (host, blank, kind) in marks.overlays.items():
            part = hosts.get(host)
            if part is None:
                continue
            symbol = placed_by_index[index]
            extra.append(symbol)
            overlays.append(Overlay(
                handle=symbol.handle, text=symbol.text, offset=part.start + blank, replaces=1,
                host=part.handle, kind=kind,
            ))
    overlays.sort(key=lambda item: (item.offset, item.handle))
    heights = sorted(item.height for item in members)
    return JoinedText(
        text=text,
        parts=parts,
        bbox=_union(item.world for item in members + extra),
        rotation_deg=round(theta, 6),
        height=heights[len(heights) // 2],
        line_count=len(lines),
        notes=_sorted_notes(list(notes) + wrap_notes),
        overlays=tuple(overlays),
    )


# --------------------------------------------------------------------------- separators


class _Rules:
    """Segments indexed for the separator tests of :func:`join_same_line`."""

    def __init__(self, segments: Sequence[Segment], cell: float) -> None:
        self.segments = [segment for segment in segments if segment.length > _EPS]
        boxes = [
            (
                min(segment.start[0], segment.end[0]), min(segment.start[1], segment.end[1]),
                max(segment.start[0], segment.end[0]), max(segment.start[1], segment.end[1]),
            )
            for segment in self.segments
        ]
        self.grid = _Grid(boxes, cell=max(cell, 1e-3))

    def near(self, frame: _Frame, region: tuple[float, float, float, float]) -> list[tuple[float, float, float, float]]:
        """Segments (in frame coordinates) whose world box meets the world box of a local ``region``."""

        if not self.segments:
            return []
        a0, b0, a1, b1 = region
        corners = ((a0, b0), (a1, b0), (a1, b1), (a0, b1))
        xs = [a * frame.ux + b * frame.vx for a, b in corners]
        ys = [a * frame.uy + b * frame.vy for a, b in corners]
        hits = self.grid.query((min(xs), min(ys), max(xs), max(ys)))
        return [frame.segment(self.segments[position]) for position in hits]


_NO_RULES = _Rules((), 1.0)


def _clip(seg: tuple[float, float, float, float], axis: int, low: float, high: float) -> tuple[float, float] | None:
    """The other coordinate's range of a frame segment clipped to ``low <= coord[axis] <= high``."""

    p = (seg[0], seg[1])
    q = (seg[2], seg[3])
    d = q[axis] - p[axis]
    if abs(d) <= _EPS:
        if not (low <= p[axis] <= high):
            return None
        other = 1 - axis
        return (min(p[other], q[other]), max(p[other], q[other]))
    t0, t1 = (low - p[axis]) / d, (high - p[axis]) / d
    t_low, t_high = max(0.0, min(t0, t1)), min(1.0, max(t0, t1))
    if t_high < t_low:
        return None
    other = 1 - axis
    v0 = p[other] + (q[other] - p[other]) * t_low
    v1 = p[other] + (q[other] - p[other]) * t_high
    return (min(v0, v1), max(v0, v1))


def _sine(seg: tuple[float, float, float, float]) -> float:
    da, db = seg[2] - seg[0], seg[3] - seg[1]
    length = math.hypot(da, db)
    return abs(db) / length if length > _EPS else 0.0


def _blocked_along(rules: _Rules, frame: _Frame, left: _Local, right: _Local) -> bool:
    """A transverse rule between two pieces of a line, covering most of their shared height."""

    h = max(left.height, right.height)
    a_low = left.a0 + SEPARATOR_INSET * h
    a_high = right.a0 + SEPARATOR_INSET * h
    b_low, b_high = min(left.b0, right.b0), max(left.b1, right.b1)
    band = b_high - b_low
    if a_high <= a_low or band <= _EPS:
        return False
    for seg in rules.near(frame, (a_low, b_low, a_high, b_high)):
        if _sine(seg) < TRANSVERSE_SIN:
            continue
        span = _clip(seg, 0, a_low, a_high)
        if span is None:
            continue
        covered = min(span[1], b_high) - max(span[0], b_low)
        if covered >= SEPARATOR_COVER * band:
            return True
    return False


def _blocked_across(rules: _Rules, frame: _Frame, upper: "_Line", lower: "_Line") -> bool:
    """A rule along the lines between a line and the line under it, covering most of their extent."""

    h = max(upper.height, lower.height)
    a_low, a_high = min(upper.a0, lower.a0), max(upper.a1, lower.a1)
    b_low = lower.b1 - LINE_OVERLAP_MAX * h
    b_high = upper.b0 + LINE_OVERLAP_MAX * h
    if b_high <= b_low:
        return False
    for seg in rules.near(frame, (a_low, b_low, a_high, b_high)):
        if _sine(seg) >= TRANSVERSE_SIN:
            continue
        span = _clip(seg, 1, b_low, b_high)
        if span is None:
            continue
        covered = min(span[1], a_high) - max(span[0], a_low)
        if covered >= SEPARATOR_COVER * (a_high - a_low):
            return True
    return False


# --------------------------------------------------------------------------- join_same_line


@dataclass(slots=True)
class _Line:
    members: list[_Local]

    @property
    def a0(self) -> float:
        return self.members[0].a0

    @property
    def a1(self) -> float:
        return max(member.a1 for member in self.members)

    @property
    def b0(self) -> float:
        return min(member.b0 for member in self.members)

    @property
    def b1(self) -> float:
        return max(member.b1 for member in self.members)

    @property
    def height(self) -> float:
        return max(member.height for member in self.members)

    @property
    def width(self) -> float:
        return self.a1 - self.a0

    @property
    def first_text(self) -> str:
        return self.members[0].placed.text

    @property
    def last_text(self) -> str:
        return self.members[-1].placed.text

    @property
    def text(self) -> str:
        return "".join(member.placed.text for member in self.members)

    @property
    def multiline(self) -> bool:
        return any(member.placed.multiline for member in self.members)

    @property
    def handles(self) -> tuple[str, ...]:
        return tuple(member.placed.handle for member in self.members)


def _starts_item(text: str) -> bool:
    return _ITEM_START_RE.match(text) is not None


def _bare_marker(text: str) -> bool:
    return _BARE_MARKER_RE.match(text) is not None


def _terminated(text: str) -> bool:
    return _TERMINATOR_RE.search(text) is not None


def _wide_letter(char: str) -> bool:
    return char.isalpha() and unicodedata.east_asian_width(char) in {"W", "F"}


def _prose(text: str) -> bool:
    """Running text rather than a stack of codes: a CJK letter, or two ASCII words of three letters."""

    return any(_wide_letter(char) for char in text) or len(_ASCII_WORD_RE.findall(text)) >= 2


def _title_like(text: str) -> bool:
    """A line of words without any punctuation (after its item marker) that does not end in a hyphen reads
    like a title; a line of ASCII words only when each word of three letters or more is capitalised
    (lower-case words run on)."""

    body = _ITEM_START_RE.sub("", text, count=1)
    if not body.strip() or any(char in _PUNCTUATION for char in body) or body.rstrip()[-1] in _RUN_ON_ENDS:
        return False
    return any(_wide_letter(char) for char in body) or all(word[0].isupper() for word in _ASCII_WORD_RE.findall(body))


def _marker_end(line: _Line) -> float | None:
    """Estimated position where the text after the item marker of ``line`` starts; a line below starting
    there hangs under the item (a heading's body starts under the heading). A marker drawn as a text of its
    own (01/33 ``93F69`` "a." before ``93F6A`` "La=ζLab") ends where the next text on the line starts."""

    first = line.members[0]
    text = first.placed.text
    match = _ITEM_START_RE.match(text)
    if match is None:
        return None
    end = match.end()
    while end < len(text) and text[end].isspace():
        end += 1
    if end >= len(text):
        return line.members[1].a0 if len(line.members) > 1 else None
    advances = [_glyph_advance(char) for char in text]
    total = sum(advances)
    if total <= _EPS:
        return None
    return first.a0 + (first.a1 - first.a0) * sum(advances[:end]) / total


def join_same_line(texts: Sequence[TextBox], segments: Sequence[Segment] = ()) -> list[JoinedText]:
    """Group texts that form one written line, or lines read as one (a sentence or a paragraph wrapped over
    several lines).

    Returns a partition of ``texts`` (every input text in exactly one result, as a part or as an overlay;
    singletons included) in reading order (top to bottom, then left to right). The order of the input does
    not matter. Pass the rules of the region as ``segments``: without them a table row reads as one line.

    Same line: same rotation (``ROTATION_TOL_DEG``), baselines or centres within ``BASELINE_TOL``,
    heights within ``HEIGHT_RATIO_MIN``, gap at most ``SAME_LINE_GAP`` (overlap at most ``OVERLAP_TOL``),
    no transverse rule between them, the right text not starting a numbered item, and the right text not
    on a column margin (``COLUMN_ALIGN_TOL``/``COLUMN_REACH``/``COLUMN_MIN_PEERS``, or ``COLUMN_PAIR_GAP``
    between two pieces of running text with the same split on another line) unless the left text is a bare
    item numeral (``1).`` beside its sentence). Each text joins its nearest candidate. A small raised or lowered text right after another is
    its script (``SCRIPT_*``); a short text drawn over a blank of another is its overlay (``OVERLAY_*``).

    Lines read as one: a line continues on the line below when the first line holds prose (a CJK letter or
    two ASCII words; stacked codes such as beam annotations never wrap), does not end a sentence (。．.！!？?
    — a full stop after a digit only counts as open when the next line starts with a digit, as in a split
    decimal), the next line does not start a numbered item or a note heading (注/说明/附注) and is not
    inside a row (no unseparated text within ``SAME_LINE_GAP`` left of it on its baseline), both have one
    height (``CONTINUATION_HEIGHT_RATIO``), the gap is at most ``LINE_GAP_MAX``, the next line starts
    between ``INDENT_BACK`` left and ``INDENT_MAX`` right of the first, the first line spans
    ``WRAP_REACH_MIN`` of the next line, is at least ``WRAP_MIN_WIDTH`` long and reaches its right end
    (``WRAP_SLACK``), two short lines (``PARALLEL_MAX_WIDTH``) do not start with the same character
    (parallel items), and no rule lies between them.

    Uncertain pairs are left apart and reported on both results' ``notes``: ``not_joined_wide_gap``,
    ``not_joined_overlap``, ``not_joined_height``, ``not_joined_column``, ``possible_continuation``
    (the detail says which wrap condition failed: a short first line, an early end, a number then a full
    stop, short lines starting alike, a semicolon at the end, a first line without punctuation that reads
    like a title — CJK, or English words all capitalised — unless the next line hangs under its item marker
    or the line itself continues the one above; a first line ending with a semicolon is flagged even when
    it spans less than ``WRAP_REACH_MIN`` of the next line, if that line hangs under its item marker),
    ``ambiguous_continuation`` (two equally good next lines), ``overlay_unplaced`` (a short text drawn over
    another where no blank is). ``duplicate_handle`` marks results holding a handle given more than once.
    Multi-line texts (containing a newline) and blank texts stay on their own.
    """

    ordered = sorted(texts, key=_text_key)
    placed = [_place(index, item) for index, item in enumerate(ordered)]
    if not placed:
        return []
    heights = sorted(item.height for item in placed)
    median = heights[len(heights) // 2]
    rules = _Rules(segments, 4.0 * median)
    results = _join_placed(placed, rules)
    counts: dict[str, int] = {}
    for item in ordered:
        counts[item.handle] = counts.get(item.handle, 0) + 1
    if any(count > 1 for count in counts.values()):
        results = [
            (
                replace(joined, notes=_sorted_notes(joined.notes + tuple(
                    LayoutNote("duplicate_handle", (handle,), f"{counts[handle]} inputs share this handle")
                    for handle in sorted(set(joined.all_handles)) if counts[handle] > 1
                ))),
                first,
            )
            for joined, first in results
        ]
    quantum = max(0.5 * median, 1e-6)
    results.sort(key=lambda pair: (-round(pair[0].bbox[3] / quantum), pair[0].bbox[0], pair[1]))
    return [joined for joined, _ in results]


def _join_placed(placed: Sequence[_Placed], rules: _Rules) -> list[tuple[JoinedText, int]]:
    """The joins of placed texts, with the first input index of each (unsorted)."""

    return [(joined, first) for joined, first, _, _ in _join_groups(placed, rules)]


def _join_groups(
    placed: Sequence[_Placed],
    rules: _Rules,
    bounded: bool = False,
) -> list[tuple[JoinedText, int, _Marks, tuple[int, ...]]]:
    """Per rotation group: overlays, same-line chains, then wrapped lines (``bounded``: the texts of one
    cell, see ``_continuations``); one result per chain, with the first input index, the marks and the
    input indices of its parts and overlays."""

    by_index = {item.index: item for item in placed}
    results: list[tuple[JoinedText, int, _Marks, tuple[int, ...]]] = []
    for theta, members in _rotation_groups(placed):
        frame = _Frame(theta)
        locals_ = [frame.local(item) for item in members]
        notes: list[LayoutNote] = []
        overlays = _overlays(locals_, notes)
        free = [local for local in locals_ if local.placed.index not in overlays]
        lines, mid_row, scripts, script_hosts = _lines_of(free, rules, frame, notes)
        chains = _continuations(lines, rules, frame, notes, mid_row, bounded)
        for chain in chains:
            chain_members = [member.placed for line in chain for member in line.members]
            indices = {item.index for item in chain_members}
            own_overlays = {
                index: value for index, value in overlays.items() if value[0] in indices
            }
            handles = {item.handle for item in chain_members} | {by_index[i].handle for i in own_overlays}
            own = [
                note for note in notes
                if handles.intersection(note.handles) and not handles.issuperset(note.handles)
            ]
            marks = _Marks(scripts=scripts, script_hosts=script_hosts, overlays=own_overlays, item_of={})
            joined = _joined(
                [[member.placed for member in line.members] for line in chain], theta, marks, own, by_index,
            )
            first = min(indices | set(own_overlays))
            order = tuple(item.index for item in chain_members) + tuple(sorted(own_overlays))
            results.append((joined, first, marks, order))
    return results


def _overlays(locals_: Sequence[_Local], notes: list[LayoutNote]) -> dict[int, tuple[int, int, str]]:
    """Short texts drawn over a blank inside a longer text: overlay index → (host index, blank index, kind)."""

    found: dict[int, tuple[int, int, str]] = {}
    if len(locals_) < 2:
        return found
    heights = sorted(local.height for local in locals_)
    grid = _Grid([local.box for local in locals_], cell=4.0 * heights[len(heights) // 2])
    taken: set[tuple[int, int]] = set()
    order = sorted(range(len(locals_)), key=lambda k: locals_[k].placed.index)
    for k in order:
        symbol = locals_[k]
        text = symbol.placed.text.strip()
        if not text or len(text) > OVERLAY_MAX_CHARS or symbol.placed.multiline:
            continue
        centre = 0.5 * (symbol.a0 + symbol.a1)
        best: tuple[tuple[float, int], int] | None = None
        for j in grid.query(symbol.box):
            host = locals_[j]
            if j == k or host.placed.multiline or host.height < symbol.height:
                continue
            if len(host.placed.text.strip()) <= len(text) or not (host.a0 < centre < host.a1):
                continue
            overlap = min(host.b1, symbol.b1) - max(host.b0, symbol.b0)
            if overlap < OVERLAY_ACROSS * symbol.height:
                continue
            key = (-overlap, host.placed.index)
            if best is None or key < best[0]:
                best = (key, j)
        if best is None:
            continue
        host = locals_[best[1]]
        blank = _blank_under(host, centre, {index for position, index in taken if position == host.placed.index})
        if blank is None:
            notes.append(LayoutNote(
                "overlay_unplaced", (symbol.placed.handle, host.placed.handle), "drawn over the text, no blank under it",
            ))
            continue
        taken.add((host.placed.index, blank))
        if symbol.b0 >= host.b0 + SCRIPT_SHIFT * host.height:
            kind = "superscript"
        elif symbol.b1 <= host.b1 - SCRIPT_SHIFT * host.height:
            kind = "subscript"
        else:
            kind = "symbol"
        found[symbol.placed.index] = (host.placed.index, blank, kind)
    return found


def _blank_under(host: _Local, centre: float, taken: set[int]) -> int | None:
    """Index of the blank of ``host``'s text nearest the character estimated under ``centre``."""

    text = host.placed.text
    advances = [_glyph_advance(char) for char in text]
    total = sum(advances)
    if total <= _EPS:
        return None
    scale = (host.a1 - host.a0) / total
    cursor = host.a0
    under = len(text) - 1
    for index, advance in enumerate(advances):
        if cursor + advance * scale >= centre:
            under = index
            break
        cursor += advance * scale
    blanks = [
        index for index in range(max(0, under - OVERLAY_CHAR_TOL), min(len(text), under + OVERLAY_CHAR_TOL + 1))
        if text[index] in _BLANKS and index not in taken
    ]
    if not blanks:
        return None
    return min(blanks, key=lambda index: (abs(index - under), index))


def _lines_of(
    locals_: Sequence[_Local],
    rules: _Rules,
    frame: _Frame,
    notes: list[LayoutNote],
) -> tuple[list[_Line], set[int], dict[int, str], dict[int, int]]:
    """Same-line chains within one rotation group (each text has at most one left and one right piece).

    Also returns the input indices of texts with an unseparated neighbour on their left on the same
    baseline (such a text is inside a row, so it cannot be the start of a wrapped line), the texts read
    as scripts of the text before them, and that text.
    """

    if not locals_:
        return [], set(), {}, {}
    heights = sorted(local.height for local in locals_)
    grid = _Grid([local.box for local in locals_], cell=4.0 * heights[len(heights) // 2])
    joinable = [
        bool(local.placed.text.strip()) and not local.placed.multiline for local in locals_
    ]
    column_cache: dict[int, bool] = {}

    def on_column_margin(position: int) -> bool:
        if position not in column_cache:
            column_cache[position] = _column_margin(position, locals_, grid)
        return column_cache[position]

    edges: list[tuple[float, float, int, int, int, int]] = []
    mid_row: set[int] = set()
    script_of: dict[tuple[int, int], str] = {}
    for i, left in enumerate(locals_):
        if not joinable[i]:
            continue
        reach = left.height / HEIGHT_RATIO_MIN
        probe = (
            left.a0,
            left.b0 - BASELINE_TOL * reach - reach,
            left.a1 + UNCERTAIN_GAP * reach,
            left.b1 + BASELINE_TOL * reach + reach,
        )
        options: list[tuple[float, int, str | None]] = []
        for j in grid.query(probe):
            right = locals_[j]
            if j == i or not joinable[j]:
                continue
            if _rotation_diff(left.placed.rotation, right.placed.rotation) > ROTATION_TOL_DEG:
                continue
            h_max = max(left.height, right.height)
            h_min = min(left.height, right.height)
            if right.a0 <= left.a0 + MIN_ADVANCE * h_min:
                continue
            gap = right.a0 - left.a1
            if gap > UNCERTAIN_GAP * h_max:
                continue
            script = _script_kind(left, right, gap)
            drift = min(abs(left.b0 - right.b0), abs(left.mid - right.mid))
            if script is None and drift > BASELINE_TOL * h_max:
                continue
            options.append((gap, j, script))
        options.sort(key=lambda option: (option[0], locals_[option[1]].placed.index))
        for rank, (gap, j, script) in enumerate(options):
            right = locals_[j]
            h_max = max(left.height, right.height)
            if script is not None:
                verdict = "" if _blocked_along(rules, frame, left, right) else None
            else:
                verdict = _same_line_verdict(left, right, gap, rules, frame, on_column_margin, j, locals_, grid, i)
            if verdict != "" and gap <= SAME_LINE_GAP * h_max and script is None:
                mid_row.add(right.placed.index)
            if verdict is None:
                drift = min(abs(left.b0 - right.b0), abs(left.mid - right.mid))
                edges.append((gap / h_max, drift / h_max, left.placed.index, right.placed.index, i, j))
                if script is not None:
                    script_of[(i, j)] = script
            elif rank == 0 and verdict:
                notes.append(LayoutNote(
                    verdict, (left.placed.handle, right.placed.handle), f"gap={gap / h_max:.2f}h",
                ))
    edges.sort()
    successor: dict[int, int] = {}
    predecessor: dict[int, int] = {}
    scripts: dict[int, str] = {}
    script_hosts: dict[int, int] = {}
    for _, _, _, _, i, j in edges:
        if i in successor or j in predecessor:
            continue
        if _reaches(successor, j, i):
            continue
        successor[i] = j
        predecessor[j] = i
        if (i, j) in script_of:
            scripts[locals_[j].placed.index] = script_of[(i, j)]
            script_hosts[locals_[j].placed.index] = locals_[i].placed.index
    lines: list[_Line] = []
    for start in sorted(range(len(locals_)), key=lambda k: locals_[k].placed.index):
        if start in predecessor:
            continue
        chain = [locals_[start]]
        cursor = start
        while cursor in successor:
            cursor = successor[cursor]
            chain.append(locals_[cursor])
        lines.append(_Line(chain))
    return lines, mid_row, scripts, script_hosts


def _script_kind(left: _Local, right: _Local, gap: float) -> str | None:
    """``superscript`` / ``subscript`` when ``right`` is a small raised / lowered text right after ``left``."""

    if not _SCRIPT_TEXT_RE.fullmatch(right.placed.text.strip()):
        return None
    ratio = right.height / left.height
    if not (SCRIPT_RATIO_MIN <= ratio <= SCRIPT_RATIO_MAX):
        return None
    if not (-OVERLAP_TOL * left.height <= gap <= SCRIPT_GAP * left.height):
        return None
    shift = SCRIPT_SHIFT * left.height
    if right.b0 >= left.b0 + shift and right.b1 <= left.b1 + right.height:
        return "superscript"
    if right.b1 <= left.b1 - shift and right.b0 >= left.b0 - right.height:
        return "subscript"
    return None


def _reaches(successor: dict[int, int], start: int, target: int) -> bool:
    cursor = start
    while cursor in successor:
        cursor = successor[cursor]
        if cursor == target:
            return True
    return cursor == target


def _same_line_verdict(
    left: _Local,
    right: _Local,
    gap: float,
    rules: _Rules,
    frame: _Frame,
    on_column_margin,
    right_position: int,
    locals_: Sequence[_Local],
    grid: _Grid,
    left_position: int,
) -> str | None:
    """None to join; "" for a certain non-join; a note code for an uncertain one."""

    h_max = max(left.height, right.height)
    h_min = min(left.height, right.height)
    marker = _bare_marker(left.placed.text)
    if _starts_item(right.placed.text) and not marker:
        return ""
    if _blocked_along(rules, frame, left, right):
        return ""
    if h_min / h_max < HEIGHT_RATIO_MIN:
        return "not_joined_height" if gap <= SAME_LINE_GAP * h_max else ""
    if gap < -OVERLAP_TOL * h_max:
        return "not_joined_overlap"
    if gap > SAME_LINE_GAP * h_max:
        return "not_joined_wide_gap"
    if not marker and on_column_margin(right_position):
        return "not_joined_column"
    if (
        not marker and gap >= COLUMN_PAIR_GAP * h_max and _running(left.placed.text) and _running(right.placed.text)
        and _column_pair(left_position, right_position, locals_, grid)
    ):
        return "not_joined_column"
    return None


def _running(text: str) -> bool:
    """Running text of two characters or more (a number, a unit or one letter is not a column of text)."""

    return len(text.strip()) >= 2 and _prose(text)


def _column_margin(position: int, locals_: Sequence[_Local], grid: _Grid) -> bool:
    """At least ``COLUMN_MIN_PEERS`` other texts above or below start where this one starts."""

    target = locals_[position]
    h = target.height
    tol = COLUMN_ALIGN_TOL * h
    reach = COLUMN_REACH * h
    peers = 0
    for other in grid.query((target.a0 - tol, target.mid - reach, target.a0 + tol, target.mid + reach)):
        if other == position:
            continue
        local = locals_[other]
        if abs(local.a0 - target.a0) > tol:
            continue
        if min(local.height, h) / max(local.height, h) < CONTINUATION_HEIGHT_RATIO:
            continue
        if abs(local.b0 - target.b0) <= BASELINE_TOL * max(local.height, h):
            continue
        peers += 1
        if peers >= COLUMN_MIN_PEERS:
            return True
    return False


def _column_pair(left_position: int, right_position: int, locals_: Sequence[_Local], grid: _Grid) -> bool:
    """Another line within ``COLUMN_REACH`` has a text starting where ``left`` starts and, after a gap, one
    starting where ``right`` starts: the two are in two columns."""

    left, right = locals_[left_position], locals_[right_position]
    h = max(left.height, right.height)
    tol = COLUMN_ALIGN_TOL * h
    reach = COLUMN_REACH * h
    for other in grid.query((right.a0 - tol, right.mid - reach, right.a0 + tol, right.mid + reach)):
        if other in (left_position, right_position):
            continue
        peer = locals_[other]
        if abs(peer.a0 - right.a0) > tol or abs(peer.b0 - right.b0) <= BASELINE_TOL * h:
            continue
        if min(peer.height, h) / max(peer.height, h) < CONTINUATION_HEIGHT_RATIO:
            continue
        for k in grid.query((left.a0 - tol, peer.b0, peer.a0, peer.b1)):
            if k in (left_position, right_position, other):
                continue
            mate = locals_[k]
            if abs(mate.a0 - left.a0) > tol or abs(mate.b0 - peer.b0) > BASELINE_TOL * h:
                continue
            if peer.a0 - mate.a1 >= COLUMN_PAIR_GAP * h:
                return True
    return False


def _continuations(
    lines: Sequence[_Line],
    rules: _Rules,
    frame: _Frame,
    notes: list[LayoutNote],
    mid_row: set[int],
    bounded: bool = False,
) -> list[list[_Line]]:
    """Chains of lines where each line wraps onto the next one.

    ``bounded`` lines share one cell, whose sides are their margins: there a line wraps unless it ends a
    sentence, the next one starts an item, or it stops short of the cell's widest line while the next one
    neither is centred under it nor opens a bracket; how short a line is, how far it is indented or
    whether it reads like a title raises no doubt, the two lines need only overlap by ``WRAP_REACH_MIN``
    of the shorter one, and a line of codes wraps onto a line of words (``-0.060`` over ``以上``), not
    onto more codes (the fields of a section label)."""

    if not lines:
        return []
    start, margin = min(line.a0 for line in lines), max(line.a1 for line in lines)
    heights = sorted(line.height for line in lines)
    grid = _Grid([(line.a0, line.b0, line.a1, line.b1) for line in lines], cell=4.0 * heights[len(heights) // 2])
    candidates: dict[int, list[tuple[float, float, int, int]]] = {}
    titled: list[tuple[float, float, float, int, int, LayoutNote]] = []
    for i, upper in enumerate(lines):
        last = upper.last_text
        digit_stop = _DIGIT_DOT_END_RE.search(last) is not None
        if upper.multiline or not last.strip() or (_terminated(last) and not digit_stop):
            continue
        whole = upper.text
        prose = _prose(whole)
        if not prose and not bounded:
            continue
        semicolon = _SEMICOLON_END_RE.search(last) is not None
        title = _title_like(whole)
        hang = _marker_end(upper)
        reach = upper.height / CONTINUATION_HEIGHT_RATIO
        probe = (
            start if bounded else upper.a0 - INDENT_BACK * reach,
            upper.b0 - LINE_GAP_MAX * reach,
            margin if bounded else upper.a0 + INDENT_MAX * reach,
            upper.b0 + LINE_OVERLAP_MAX * reach,
        )
        for j in grid.query(probe):
            lower = lines[j]
            if j == i or lower.multiline or not lower.first_text.strip() or not (prose or _prose(lower.text)):
                continue
            h_max = max(upper.height, lower.height)
            if min(upper.height, lower.height) / h_max < CONTINUATION_HEIGHT_RATIO:
                continue
            gap = upper.b0 - lower.b1
            if not (-LINE_OVERLAP_MAX * h_max <= gap <= LINE_GAP_MAX * h_max):
                continue
            indent = lower.a0 - upper.a0
            if not bounded and not (-INDENT_BACK * h_max <= indent <= INDENT_MAX * h_max):
                continue
            head = lower.first_text.lstrip()
            if _starts_item(head) or _NOTE_HEAD_RE.match(head) or lower.members[0].placed.index in mid_row:
                continue
            if digit_stop and not head[:1].isdigit():
                continue
            if not bounded and upper.width < WRAP_SOFT_WIDTH * h_max:
                continue
            hanging = hang is not None and abs(lower.a0 - hang) <= COLUMN_ALIGN_TOL * h_max
            spanned = min(upper.a1, lower.a1) - max(upper.a0, lower.a0)
            if spanned < WRAP_REACH_MIN * (min(upper.width, lower.width) if bounded else lower.width):
                if semicolon and hanging and not _blocked_across(rules, frame, upper, lower):
                    notes.append(LayoutNote(
                        "possible_continuation",
                        (upper.handles[-1], lower.handles[0]),
                        f"ends with a semicolon, next line hangs under its item; gap={gap / h_max:.2f}h "
                        f"width={upper.width / h_max:.1f}h",
                    ))
                continue
            if _blocked_across(rules, frame, upper, lower):
                continue
            slack = max(WRAP_SLACK * h_max, WRAP_SLACK_SHARE * upper.width)
            alike = (
                upper.first_text.lstrip()[:1] == head[:1]
                and max(upper.width, lower.width) <= PARALLEL_MAX_WIDTH * h_max
            )
            early = upper.a1 < (margin if bounded else lower.a1) - slack
            if bounded and (head[:1] in _OPENING or abs(lower.a0 + lower.a1 - upper.a0 - upper.a1) < 2.0 * abs(indent)):
                early = False
            doubt = (
                "first line short" if not bounded and upper.width < WRAP_MIN_WIDTH * h_max
                else "first line ends early" if early
                else "number then full stop" if digit_stop
                else "short lines start alike" if alike
                else "ends with a semicolon" if semicolon
                else "first line reads like a title" if (
                    title and not bounded and not hanging and head[:1] not in _OPENING
                )
                else ""
            )
            option = (gap / h_max, abs(indent) / h_max, lower.members[0].placed.index, j)
            if doubt:
                note = LayoutNote(
                    "possible_continuation",
                    (upper.handles[-1], lower.handles[0]),
                    f"{doubt}; gap={gap / h_max:.2f}h width={upper.width / h_max:.1f}h",
                )
                if doubt.startswith("first line reads like a title"):
                    titled.append((-upper.b1, upper.a0, *option[:2], i, j, note))
                else:
                    notes.append(note)
                continue
            candidates.setdefault(i, []).append(option)
    choices: list[tuple[float, float, int, int, int]] = []
    for i, options in candidates.items():
        options.sort()
        if len(options) > 1 and options[1][0] - options[0][0] <= CONTINUATION_TIE:
            handles = (lines[i].handles[-1], lines[options[0][3]].handles[0], lines[options[1][3]].handles[0])
            notes.append(LayoutNote("ambiguous_continuation", handles, "two next lines at the same distance"))
            continue
        choices.append((options[0][0], options[0][1], lines[i].members[0].placed.index, i, options[0][3]))
    choices.sort()
    below: dict[int, int] = {}
    above: dict[int, int] = {}
    for _, _, _, i, j in choices:
        if i in below or j in above or _reaches(below, j, i):
            continue
        below[i] = j
        above[j] = i
    for *_, i, j, note in sorted(titled, key=lambda item: item[:4] + (item[5],)):
        if i in below:
            continue
        if i in above and j not in above and not _reaches(below, j, i):
            below[i] = j
            above[j] = i
        else:
            notes.append(note)
    chains: list[list[_Line]] = []
    for start in range(len(lines)):
        if start in above:
            continue
        chain = [lines[start]]
        cursor = start
        while cursor in below:
            cursor = below[cursor]
            chain.append(lines[cursor])
        chains.append(chain)
    return chains


# --------------------------------------------------------------------------- tables


@dataclass(slots=True)
class _Rule:
    """One rule position: its coordinate, the axis pieces at it, and their merged spans."""

    position: float
    pieces: list[AxisSegment]
    spans: list[tuple[float, float]]

    def cover(self, low: float, high: float) -> float:
        return _cover(self.spans, low, high)

    def handles_over(self, segments: Sequence[Segment], low: float, high: float, tol: float) -> list[str]:
        return [
            segments[piece.source_ref["k"]].handle
            for piece in self.pieces
            if min(piece.end, high) - max(piece.start, low) > tol
        ]

    def run_past(self, at: float, toward: int, tol: float) -> float:
        """How far the drawn span through ``at`` runs on past it (``toward`` +1: up / right, -1: down / left)."""

        for start, end in self.spans:
            if start - tol <= at <= end + tol:
                return max(0.0, end - at) if toward > 0 else max(0.0, at - start)
        return 0.0


def _cover(spans: Sequence[tuple[float, float]], low: float, high: float) -> float:
    if high - low <= _EPS:
        return 0.0
    covered = 0.0
    for start, end in spans:
        if start >= high:
            break
        if end > low:
            covered += min(end, high) - max(start, low)
    return min(1.0, covered / (high - low))


def _axis_box(piece: AxisSegment) -> Box:
    if piece.orientation == "h":
        return (piece.start, piece.position, piece.end, piece.position)
    return (piece.position, piece.start, piece.position, piece.end)


def _touch(a: AxisSegment, b: AxisSegment, h: float) -> bool:
    """Rules across each other touch within ``TOUCH_TOL``; parallel pieces touch only as one rule."""

    if a.orientation != b.orientation:
        box_a, box_b = _axis_box(a), _axis_box(b)
        dx = max(0.0, max(box_a[0], box_b[0]) - min(box_a[2], box_b[2]))
        dy = max(0.0, max(box_a[1], box_b[1]) - min(box_a[3], box_b[3]))
        return max(dx, dy) <= TOUCH_TOL * h
    if abs(a.position - b.position) > RULE_MERGE_TOL * h:
        return False
    return max(a.start, b.start) - min(a.end, b.end) <= PIECE_GAP_TOL * h


class _TableInput:
    """Texts and segments of one call, placed and classified once, in a canonical order."""

    def __init__(self, texts: Sequence[TextBox], segments: Sequence[Segment]) -> None:
        self.segments = sorted(segments, key=_segment_key)
        self.placed = [_place(index, item) for index, item in enumerate(sorted(texts, key=_text_key))]
        heights = sorted(item.height for item in self.placed if item.text.strip())
        self.height = statistics.median(heights) if heights else None
        self.text_grid = _Grid([item.world for item in self.placed], cell=4.0 * (self.height or 1.0))
        self.axis: list[AxisSegment] = []
        self.diagonals: list[int] = []
        self.tiny: list[int] = []
        self.segment_grid = _Grid([], cell=1.0)
        if self.height is None:
            self.diagonal_set: frozenset[int] = frozenset()
            return
        for k, segment in enumerate(self.segments):
            if segment.length < MIN_RULE_LENGTH * self.height:
                self.tiny.append(k)
                continue
            piece = axis_segment(segment.start, segment.end, source_ref={"k": k}, axis_tol=AXIS_TOL)
            if piece is None:
                self.diagonals.append(k)
            else:
                self.axis.append(piece)
        self.diagonal_set = frozenset(self.diagonals)
        self.segment_grid = _Grid([self.seg_box(k) for k in range(len(self.segments))], cell=8.0 * self.height)

    def seg_box(self, k: int) -> Box:
        segment = self.segments[k]
        return (
            min(segment.start[0], segment.end[0]), min(segment.start[1], segment.end[1]),
            max(segment.start[0], segment.end[0]), max(segment.start[1], segment.end[1]),
        )

    def centre(self, i: int) -> Point:
        world = self.placed[i].world
        return (0.5 * (world[0] + world[2]), 0.5 * (world[1] + world[3]))

    def components(self) -> list[list[AxisSegment]]:
        """Groups of axis rules that touch each other (see ``_touch``)."""

        h = float(self.height)
        pad = 0.5 * max(TOUCH_TOL, RULE_MERGE_TOL, PIECE_GAP_TOL) * h
        boxes = [
            (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)
            for box in (_axis_box(piece) for piece in self.axis)
        ]
        grid = _Grid(boxes, cell=8.0 * h)
        parent = list(range(len(boxes)))

        def find(item: int) -> int:
            while parent[item] != item:
                parent[item] = parent[parent[item]]
                item = parent[item]
            return item

        for i, box in enumerate(boxes):
            for j in grid.query(box):
                if j > i and _touch(self.axis[i], self.axis[j], h):
                    a, b = find(i), find(j)
                    if a != b:
                        parent[max(a, b)] = min(a, b)
        groups: dict[int, list[AxisSegment]] = {}
        for i, piece in enumerate(self.axis):
            groups.setdefault(find(i), []).append(piece)
        return [groups[key] for key in sorted(groups)]


def read_tables(texts: Sequence[TextBox], segments: Sequence[Segment]) -> TableReading:
    """Every ruled table in a region (read as :func:`table_bands` describes), and the candidates rejected.

    Grids come top to bottom then left to right. They are read smallest first, and a text read into one
    grid is not read again by a grid around it, which reports the inner grid as ``nested_grid``. A group
    of touching rules with at least ``MIN_BANDS`` + 1 pieces one way and 2 the other and a text inside it
    that is not read as a table is a :class:`RejectedGrid`, with the reason; so is a lattice of rules at an
    angle holding texts at that angle (not read). Candidates inside a grid that was read (a section sketch
    drawn in a cell, whose texts that cell holds) are not reported. The order of the input does not matter.
    """

    data = _TableInput(texts, segments)
    if data.height is None:
        return TableReading((), (), None)
    components = data.components()
    order = sorted(range(len(components)), key=lambda i: (_box_area(_component_box(components[i])), i))
    built_grids: list[tuple[TableGrid, _Layout]] = []
    rejected: list[RejectedGrid] = []
    claimed: set[int] = set()
    inner: list[tuple[Box, set[int]]] = []
    for i in order:
        built = _build_grid(data, components[i], claimed, inner)
        if isinstance(built, _Rejection):
            record = _rejected(data, components[i], built, claimed)
            if record is not None:
                rejected.append(record)
            continue
        grid, members, lay = built
        built_grids.append((grid, lay))
        claimed |= members
        inner.append((grid.bbox, {piece.source_ref["k"] for piece in components[i]}))
    grids: list[TableGrid] = []
    for grid, lay in built_grids:
        notes = list(grid.notes)
        outside = _outside_texts(data, lay, claimed, float(data.height), notes)
        grids.append(replace(grid, outside_handles=outside, notes=_sorted_notes(notes)))
    rejected.extend(_rotated_lattices(data))
    rejected = [item for item in rejected if not any(_contains(grid.bbox, item.bbox) for grid in grids)]
    grids.sort(key=lambda grid: (-grid.bbox[3], grid.bbox[0], grid.bbox[2], grid.bbox[1]))
    rejected.sort(key=lambda item: (-item.bbox[3], item.bbox[0], item.bbox[2], item.bbox[1], item.reason))
    return TableReading(tuple(grids), tuple(rejected), float(data.height))


def table_grids(texts: Sequence[TextBox], segments: Sequence[Segment]) -> list[TableGrid]:
    """Every ruled table in a region, top to bottom then left to right: ``read_tables(...).grids``."""

    return list(read_tables(texts, segments).grids)


def _component_box(component: Sequence[AxisSegment]) -> Box:
    xs: list[float] = []
    ys: list[float] = []
    for piece in component:
        if piece.orientation == "h":
            xs += [piece.start, piece.end]
            ys.append(piece.position)
        else:
            ys += [piece.start, piece.end]
            xs.append(piece.position)
    return (min(xs), min(ys), max(xs), max(ys))


def table_bands(
    texts: Sequence[TextBox],
    segments: Sequence[Segment],
    *,
    grids: Sequence[TableGrid] | None = None,
) -> TableGrid | None:
    """Read a ruled table from its rules; None when the input holds no ruled table.

    Pass ``grids`` (``table_grids`` or ``read_tables(...).grids`` of the same input) to pick from them
    instead of reading the input again.

    Segments may be broken (pieces up to ``PIECE_GAP_TOL`` apart are one rule), doubled or slightly
    misaligned (parallel pieces within ``RULE_MERGE_TOL`` are one rule), or run past the table. Rules touch
    (``TOUCH_TOL``) to form one table. The outermost rule positions bound it, except stubs: an outermost
    position is dropped (``stray_rule``) when the band between it and the next position holds nothing of the
    table — no stretch walled by two rules across the band (each covering ``EDGE_RULED_MIN`` of it) that the
    outer rule closes or that holds a text, and no text under a drawn part of the outer rule. So the
    rows of a staircase outline (a column schedule whose columns have different heights) are kept, the
    space beyond their outline coming as ``outside`` cells. An inner position that bounds no cell side, or
    that starts no cell once cells are merged (a sketch line inside a merged cell), is dropped too, and so
    is a lattice of rules that one region surrounds on every side and that holds no text (a drawing inside
    a cell joined to its border by a leader line: ``drawing_in_cell``). A cell
    side counts as drawn when rules cover ``EDGE_RULED_MIN`` of it; cells across undrawn sides merge. A text
    belongs to the cell holding most of its box. A table needs ``MIN_BANDS`` rows and columns, texts (or
    slashes) in ``MIN_FILLED_CELLS`` and ``MIN_TEXT_CELL_SHARE`` of its cells, and ``MIN_LABEL_CELLS``
    cells of words. Not returned (see :func:`read_tables` for the reasons): a grid with more than
    ``MAX_PARTIAL_SIDE_SHARE`` of its cell sides drawn short (``_drawn_short``) or more than
    ``MAX_STRADDLE_SHARE`` of its texts on a rule (a drawing), and a grid with a cell of ``FRAME_CELL_MIN``
    by ``FRAME_CELL_THICK`` text heights (a sheet border with its title block). When the input holds
    several ruled grids the largest is returned and the others are noted ``other_grid``.

    Note codes: ``doubled_rule``, ``broken_rule``, ``misaligned_rule``, ``rule_beyond_border``,
    ``open_border``, ``partial_edge``, ``stray_rule``, ``stray_segment``, ``stray_diagonal``,
    ``double_border``, ``text_straddles_rule``, ``slash_with_text``, ``crossed_cell`` (a cross over an
    empty cell, read as not applicable), ``irregular_merge``, ``mixed_rotation_in_cell``,
    ``possible_continuation`` (a cell's open sentence may run on into the cell below),
    ``no_full_width_rule``, ``no_full_height_rule``, ``truncated_outline``, ``drawing_in_cell``,
    ``nested_grid``, ``other_grid``.
    """

    found = list(grids) if grids is not None else table_grids(texts, segments)
    if not found:
        return None
    best = max(found, key=lambda grid: (_box_area(grid.bbox), len(grid.cells), -grid.bbox[1], grid.bbox[0]))
    others = [grid for grid in found if grid is not best]
    if not others:
        return best
    extra = tuple(
        LayoutNote("other_grid", grid.rule_handles, f"bbox={_fmt_box(grid.bbox)}") for grid in others
    )
    return replace(best, notes=_sorted_notes(best.notes + extra))


def _fmt_box(box: Box) -> str:
    return "(" + ", ".join(f"{value:.2f}" for value in box) + ")"


def _contains(outer: Box, inner: Box) -> bool:
    return outer[0] <= inner[0] and outer[1] <= inner[1] and inner[2] <= outer[2] and inner[3] <= outer[3]


@dataclass(frozen=True, slots=True)
class _Rejection:
    reason: str
    detail: str


def _rejected(
    data: _TableInput,
    component: Sequence[AxisSegment],
    rejection: _Rejection,
    claimed: set[int],
) -> RejectedGrid | None:
    """The rejection as a record, for groups of rules that could be a table (enough rules, texts inside)."""

    horizontal = sum(piece.orientation == "h" for piece in component)
    vertical = len(component) - horizontal
    if max(horizontal, vertical) < MIN_BANDS + 1 or min(horizontal, vertical) < 2:
        return None
    box = _component_box(component)
    inside = []
    for i in _texts_in(data, box):
        cx, cy = data.centre(i)
        if i not in claimed and box[0] <= cx <= box[2] and box[1] <= cy <= box[3]:
            inside.append(i)
    if not inside:
        return None
    return RejectedGrid(
        bbox=box,
        reason=rejection.reason,
        detail=rejection.detail,
        rule_handles=tuple(sorted({data.segments[piece.source_ref["k"]].handle for piece in component})),
        text_handles=tuple(sorted({data.placed[i].handle for i in inside})),
    )


def _direction(segment: Segment) -> float:
    return math.degrees(math.atan2(segment.end[1] - segment.start[1], segment.end[0] - segment.start[0])) % 180.0


def _rotated_lattices(data: _TableInput) -> list[RejectedGrid]:
    """Rules at an angle in two directions square to each other, holding texts at that angle."""

    by_angle: dict[int, list[int]] = {}
    for k in data.diagonals:
        angle = _direction(data.segments[k]) % 90.0
        if angle < ROTATION_TOL_DEG or angle > 90.0 - ROTATION_TOL_DEG:
            continue
        by_angle.setdefault(int(round(angle / ROTATION_TOL_DEG)), []).append(k)
    found = []
    for key in sorted(by_angle):
        keys = by_angle[key]
        base = key * ROTATION_TOL_DEG
        one = sum(abs(_direction(data.segments[k]) - base) <= ROTATION_TOL_DEG for k in keys)
        if one < MIN_BANDS + 1 or len(keys) - one < MIN_BANDS + 1:
            continue
        box = _union(data.seg_box(k) for k in keys)
        texts = []
        for i in _texts_in(data, box):
            cx, cy = data.centre(i)
            turn = abs((data.placed[i].rotation - base + 45.0) % 90.0 - 45.0)
            if turn <= ROTATION_TOL_DEG and box[0] <= cx <= box[2] and box[1] <= cy <= box[3]:
                texts.append(i)
        if not texts:
            continue
        found.append(RejectedGrid(
            bbox=box,
            reason="rotated_rules",
            detail=f"rules at {base:.0f} and {base + 90.0:.0f} degrees with texts at that angle; not read",
            rule_handles=tuple(sorted({data.segments[k].handle for k in keys})),
            text_handles=tuple(sorted({data.placed[i].handle for i in texts})),
        ))
    return found


def _rules_at(pieces: Sequence[AxisSegment], h: float) -> list[_Rule]:
    rules = []
    for position, members in cluster_positions(pieces, tol=RULE_MERGE_TOL * h):
        members = sorted(members, key=lambda piece: (piece.start, piece.end, piece.source_ref["k"]))
        rules.append(_Rule(position, members, merged_intervals(members, join_tol=PIECE_GAP_TOL * h)))
    return rules


def _trim_rules(
    data: _TableInput,
    hs: list[_Rule],
    vs: list[_Rule],
    stray: list[_Rule],
    claimed: set[int],
) -> tuple[list[_Rule], list[_Rule]]:
    """Drop outermost positions whose outer band holds nothing of the table (``_outer_band_held``), and
    inner positions whose rules bound no cell side (``EDGE_RULED_MIN`` of no band): stubs, ``stray_rule``."""

    changed = True
    while changed and len(hs) >= 2 and len(vs) >= 2:
        changed = False
        for rules, across, horizontal in ((hs, vs, True), (vs, hs, False)):
            for end in (0, -1):
                if len(rules) >= 2 and not _outer_band_held(data, rules, end, across, horizontal, claimed):
                    stray.append(rules.pop(end))
                    changed = True
                    break
            if changed:
                break
        if changed:
            continue
        for rules, across in ((hs, vs), (vs, hs)):
            bands = [(across[k].position, across[k + 1].position) for k in range(len(across) - 1)]
            for index in range(1, len(rules) - 1):
                if all(rules[index].cover(low, high) < EDGE_RULED_MIN for low, high in bands):
                    stray.append(rules.pop(index))
                    changed = True
                    break
            if changed:
                break
    return hs, vs


def _outer_band_held(
    data: _TableInput,
    rules: Sequence[_Rule],
    end: int,
    across: Sequence[_Rule],
    horizontal: bool,
    claimed: set[int],
) -> bool:
    """Whether the band between the outermost position ``rules[end]`` and the next one is part of the table:
    a stretch of it between two walls (rules across it covering ``EDGE_RULED_MIN`` of the band) is closed by
    the outer rule or holds a text, or a text lies under a drawn span of the outer rule."""

    outer = rules[end]
    nearer = rules[1] if end == 0 else rules[-2]
    low, high = sorted((outer.position, nearer.position))
    first, last = across[0].position, across[-1].position
    box = (first, low, last, high) if horizontal else (low, first, high, last)
    centres = []
    for i in _texts_in(data, box):
        if i in claimed:
            continue
        cx, cy = data.centre(i)
        along, side = (cx, cy) if horizontal else (cy, cx)
        if low <= side <= high and first <= along <= last:
            centres.append(along)
    centres.sort()

    def text_between(a0: float, a1: float) -> bool:
        index = bisect.bisect_left(centres, a0)
        return index < len(centres) and centres[index] <= a1

    walls = [rule.position for rule in across if rule.cover(low, high) >= EDGE_RULED_MIN]
    for left, right in zip(walls, walls[1:]):
        if outer.cover(left, right) >= EDGE_RULED_MIN or text_between(left, right):
            return True
    for start, stop in outer.spans:
        a0, a1 = max(start, first), min(stop, last)
        if a1 > a0 and text_between(a0, a1):
            return True
    return False


@dataclass(slots=True)
class _Layout:
    """Rule positions of a grid with its bands, side covers and merged cells."""

    hs: list[_Rule]
    vs: list[_Rule]
    rows_desc: list[_Rule]
    rows: tuple[Band, ...]
    cols: tuple[Band, ...]
    h_cover: list[list[float]]  # [k][c]: drawn share of rule k (top to bottom) over column c
    v_cover: list[list[float]]  # [k][r]: drawn share of rule k (left to right) over row r
    groups: list[tuple[int, int, int, int]]
    region_of: list[int]
    regions: list["_Region"]
    layout: list[list[int]]
    row_lows: list[float]  # negated, ascending
    row_highs: list[float]  # negated, ascending
    col_lows: list[float]
    col_highs: list[float]

    @property
    def n_rows(self) -> int:
        return len(self.rows)

    @property
    def n_cols(self) -> int:
        return len(self.cols)

    @property
    def extent(self) -> Box:
        return (self.vs[0].position, self.hs[0].position, self.vs[-1].position, self.hs[-1].position)

    def rows_over(self, low: float, high: float) -> range:
        return range(bisect.bisect_right(self.row_lows, -high), bisect.bisect_left(self.row_highs, -low))

    def cols_over(self, low: float, high: float) -> range:
        return range(bisect.bisect_right(self.col_highs, low), bisect.bisect_left(self.col_lows, high))


def _lay_out(hs: list[_Rule], vs: list[_Rule]) -> _Layout:
    rows_desc = list(reversed(hs))
    n_rows, n_cols = len(rows_desc) - 1, len(vs) - 1
    rows = tuple(Band(index=r, low=rows_desc[r + 1].position, high=rows_desc[r].position) for r in range(n_rows))
    cols = tuple(Band(index=c, low=vs[c].position, high=vs[c + 1].position) for c in range(n_cols))
    h_cover = [[rule.cover(band.low, band.high) for band in cols] for rule in rows_desc]
    v_cover = [[rule.cover(band.low, band.high) for band in rows] for rule in vs]
    groups, region_of, regions = _merge_cells(n_rows, n_cols, h_cover, v_cover)
    layout = [[0] * n_cols for _ in range(n_rows)]
    for position, (r0, c0, r1, c1) in enumerate(groups):
        for r in range(r0, r1 + 1):
            for c in range(c0, c1 + 1):
                layout[r][c] = position
    return _Layout(
        hs, vs, rows_desc, rows, cols, h_cover, v_cover, groups, region_of, regions, layout,
        row_lows=[-band.low for band in rows], row_highs=[-band.high for band in rows],
        col_lows=[band.low for band in cols], col_highs=[band.high for band in cols],
    )


def _too_few(hs: Sequence[_Rule], vs: Sequence[_Rule]) -> bool:
    return len(hs) < MIN_BANDS + 1 or len(vs) < MIN_BANDS + 1


def _lay_out_component(
    data: _TableInput,
    pieces: Sequence[AxisSegment],
    claimed: set[int],
    h: float,
) -> tuple[_Layout, list[_Rule], list[_Rule], list[LayoutNote]] | _Rejection:
    """Rule positions of a group of rules, without stubs and with double borders merged, laid out; with the
    dropped stubs, the merged border rules and their notes."""

    hs_pieces = [piece for piece in pieces if piece.orientation == "h"]
    vs_pieces = [piece for piece in pieces if piece.orientation == "v"]
    if len(hs_pieces) < MIN_BANDS + 1 or len(vs_pieces) < MIN_BANDS + 1:
        return _Rejection("too_few_rules", f"{len(hs_pieces)} horizontal and {len(vs_pieces)} vertical pieces")
    hs, vs = _rules_at(hs_pieces, h), _rules_at(vs_pieces, h)
    if _too_few(hs, vs):
        return _Rejection("too_few_rules", f"{len(hs)} horizontal and {len(vs)} vertical rule positions")
    stray: list[_Rule] = []
    hs, vs = _trim_rules(data, hs, vs, stray, claimed)
    if _too_few(hs, vs):
        return _Rejection("too_few_rules", f"{len(hs)} horizontal and {len(vs)} vertical positions without stubs")
    notes: list[LayoutNote] = []
    doubled: list[_Rule] = []
    hs, vs = _merge_double_borders(data, hs, vs, h, notes, doubled)
    while True:
        lay = _lay_out(hs, vs)
        starts_row = {group[0] for group in lay.groups}
        starts_col = {group[1] for group in lay.groups}
        phantom_h = {len(hs) - 1 - k for k in range(1, lay.n_rows) if k not in starts_row}
        phantom_v = {k for k in range(1, lay.n_cols) if k not in starts_col}
        if not phantom_h and not phantom_v:
            return lay, stray, doubled, notes
        stray.extend(hs[k] for k in sorted(phantom_h))
        stray.extend(vs[k] for k in sorted(phantom_v))
        hs = [rule for k, rule in enumerate(hs) if k not in phantom_h]
        vs = [rule for k, rule in enumerate(vs) if k not in phantom_v]
        if _too_few(hs, vs):
            return _Rejection("too_few_rules", "too few positions once rules inside merged cells are dropped")


def _drawings_in_cells(data: _TableInput, lay: _Layout, claimed: set[int], h: float) -> list[tuple[Box, set[int]]]:
    """Lattices of rules that one region surrounds on every side, holding no text: a drawing inside a cell
    (a column section whose leader line runs to the cell border), not cells of the table. Returns each
    region's box with the keys of the pieces inside it, not on its border."""

    n_rows, n_cols = lay.n_rows, lay.n_cols
    region_at = [[lay.region_of[lay.layout[r][c]] for c in range(n_cols)] for r in range(n_rows)]
    found = []
    for index, region in enumerate(lay.regions):
        if not region.irregular:
            continue
        r0, c0, r1, c1 = region.bounds
        enclosed = [(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1) if region_at[r][c] != index]
        if not enclosed or any(r in (r0, r1) or c in (c0, c1) for r, c in enclosed):
            continue
        cells = set(enclosed)
        rows = [r for r, _ in enclosed]
        cols = [c for _, c in enclosed]
        inner = (lay.cols[min(cols)].low, lay.rows[max(rows)].low, lay.cols[max(cols)].high, lay.rows[min(rows)].high)
        texts = False
        for i in _texts_in(data, inner):
            if i in claimed:
                continue
            cx, cy = data.centre(i)
            r, c = _locate(cy, lay.rows), _locate(cx, lay.cols)
            if (r, c) in cells:
                texts = True
                break
        if texts:
            continue
        box = (lay.cols[c0].low, lay.rows[r1].low, lay.cols[c1].high, lay.rows[r0].high)
        tol = PIECE_GAP_TOL * h
        keys = set()
        for rules, horizontal in ((lay.hs, True), (lay.vs, False)):
            low, high = (box[1], box[3]) if horizontal else (box[0], box[2])
            start, end = (box[0], box[2]) if horizontal else (box[1], box[3])
            for rule in rules:
                if not (low + tol < rule.position < high - tol):
                    continue
                for piece in rule.pieces:
                    if start - tol <= piece.start and piece.end <= end + tol:
                        keys.add(piece.source_ref["k"])
        if keys:
            found.append((box, keys))
    return found


def _loose_ends(lay: _Layout, h: float) -> tuple[int, int]:
    """Of the two ends of every inner rule, those inside the outline that end on no rule across, and how
    many ends there are. A gap between two spans of one rule is a break in it (``partial_edge``), and a gap
    in the border an ``open_border``, not a loose end."""

    x0, y0, x1, y1 = lay.extent
    tol = PIECE_GAP_TOL * h
    loose = ends = 0
    for rules, across, (low, high) in ((lay.hs, lay.vs, (x0, x1)), (lay.vs, lay.hs, (y0, y1))):
        positions = [rule.position for rule in across]
        for rule in rules[1:-1]:
            if not rule.spans:
                continue
            for end in (min(start for start, _ in rule.spans), max(stop for _, stop in rule.spans)):
                ends += 1
                if not low + tol < end < high - tol:
                    continue
                k0, k1 = bisect.bisect_left(positions, end - tol), bisect.bisect_right(positions, end + tol)
                if not any(start - tol <= rule.position <= stop + tol for k in range(k0, k1) for start, stop in across[k].spans):
                    loose += 1
    return loose, ends


def _build_grid(
    data: _TableInput,
    component: Sequence[AxisSegment],
    claimed: set[int],
    inner: Sequence[tuple[Box, set[int]]],
) -> tuple[TableGrid, set[int], _Layout] | _Rejection:
    """The grid of one group of touching rules (``outside_handles`` still to come) with the indices of the
    texts read into it and its layout, or why not."""

    h = float(data.height)
    dropped: set[int] = set()
    drawings: list[tuple[Box, set[int]]] = []
    while True:
        laid = _lay_out_component(data, [piece for piece in component if piece.source_ref["k"] not in dropped], claimed, h)
        if isinstance(laid, _Rejection):
            return laid
        lay, stray, doubled, notes = laid
        found = _drawings_in_cells(data, lay, claimed, h)
        if not found:
            break
        for box, keys in found:
            dropped |= keys
            drawings.append((box, keys))
    hs, vs = lay.hs, lay.vs
    loose, ends = _loose_ends(lay, h)
    if loose > MAX_LOOSE_END_SHARE * ends:
        return _Rejection("drawing_loose_ends", f"{loose} of {ends} ends of inner rules end inside the outline on no rule")
    for box, keys in drawings:
        r = _locate(0.5 * (box[1] + box[3]), lay.rows)
        c = _locate(0.5 * (box[0] + box[2]), lay.cols)
        where = f"cell ({lay.groups[lay.layout[r][c]][0]}, {lay.groups[lay.layout[r][c]][1]})" if r is not None and c is not None else "a cell"
        handles = tuple(sorted({data.segments[k].handle for k in keys}))
        notes.append(LayoutNote("drawing_in_cell", handles, f"{where}: {len(keys)} rule pieces of a drawing inside it"))
    extent = lay.extent
    assigned = _assign_texts(data, lay, extent, claimed, notes)
    filled = {position for position, members in assigned.items() if members}
    diagonals = _assign_diagonals(data, lay, extent, h, notes)
    occupied = filled | set(diagonals)
    used = {lay.region_of[position] for position in occupied}
    exterior = frozenset(
        position for position, region in enumerate(lay.region_of)
        if lay.regions[region].reaches_border and region not in used
    )
    for region, item in enumerate(lay.regions):
        if item.irregular and (region in used or not item.reaches_border):
            r0, c0, r1, c1 = item.bounds
            notes.append(LayoutNote(
                "irregular_merge", (), f"rows {r0}-{r1} cols {c0}-{c1}: undrawn sides do not enclose a rectangle",
            ))
    cells_inside = len(lay.groups) - len(exterior)
    if not filled or len(occupied) < max(MIN_FILLED_CELLS, MIN_TEXT_CELL_SHARE * cells_inside):
        return _Rejection("too_few_filled_cells", f"{len(occupied)} of {cells_inside} cells hold a text or a slash")
    if _frame_like(lay, used, h):
        return _Rejection("sheet_frame", f"a cell of at least {FRAME_CELL_MIN:.0f} by {FRAME_CELL_THICK:.0f} text heights")
    records = [
        _cell_record(data, lay, position, assigned.get(position, ()), diagonals.get(position, ()), exterior, h, notes)
        for position in range(len(lay.groups))
    ]
    partial, straddling = _drawing_measures(records, notes, h)
    if partial > MAX_PARTIAL_SIDE_SHARE:
        return _Rejection("drawing_partial_sides", f"{partial:.3f} of cell sides drawn short")
    if straddling > MAX_STRADDLE_SHARE:
        return _Rejection("drawing_straddling_texts", f"{straddling:.3f} of texts on a rule")
    if sum(not record.exterior and _no_digits(record.text) for record in records) < MIN_LABEL_CELLS:
        return _Rejection("no_label_cells", "every text holds a digit")
    heads = _headers(lay, records, notes)
    cells = _make_cells(data, lay, records, heads, h, notes)
    _run_on_notes(data, cells, lay.layout, assigned, h, notes)
    rule_keys = {piece.source_ref["k"] for rule in hs + vs + doubled for piece in rule.pieces}
    _rule_notes(data, lay, extent, h, stray, notes)
    component_keys = {piece.source_ref["k"] for piece in component}
    for box, keys in inner:
        if _contains(extent, box):
            component_keys |= keys
            notes.append(LayoutNote("nested_grid", (), f"bbox={_fmt_box(box)}"))
    _stray_notes(data, extent, component_keys, diagonals, h, notes)
    members = {i for indices in assigned.values() for i in indices}
    grid = TableGrid(
        bbox=extent,
        rows=lay.rows,
        cols=lay.cols,
        cells=cells,
        layout=tuple(tuple(row) for row in lay.layout),
        title_rows=heads.title,
        header_rows=heads.leading_rows,
        footer_rows=heads.footer,
        header_cols=heads.leading_cols,
        header_evidence=heads.top_evidence,
        text_height=h,
        rule_handles=tuple(sorted({data.segments[k].handle for k in rule_keys})),
        outside_handles=(),
        notes=_sorted_notes(notes),
        header_row_indices=heads.rows,
        header_col_indices=heads.cols,
        header_col_evidence=heads.col_evidence,
        bottom_header_evidence=heads.bottom_evidence,
        candidate_header_rows=tuple(range(heads.top)),
        candidate_header_cols=tuple(range(heads.left)),
    )
    return grid, members, lay


def _frame_like(lay: _Layout, used: set[int], h: float) -> bool:
    """A region inside the outline that is huge in text heights: a sheet border, not a table."""

    for index, region in enumerate(lay.regions):
        if region.reaches_border and index not in used:
            continue
        r0, c0, r1, c1 = region.bounds
        width = lay.cols[c1].high - lay.cols[c0].low
        tall = lay.rows[r0].high - lay.rows[r1].low
        if max(width, tall) >= FRAME_CELL_MIN * h and min(width, tall) >= FRAME_CELL_THICK * h:
            return True
    return False


def _texts_in(data: _TableInput, box: Box) -> list[int]:
    return [i for i in data.text_grid.query(box) if data.placed[i].text.strip()]


def _merge_double_borders(
    data: _TableInput,
    hs: list[_Rule],
    vs: list[_Rule],
    h: float,
    notes: list[LayoutNote],
    doubled: list[_Rule],
) -> tuple[list[_Rule], list[_Rule]]:
    """An outer band thinner than ``THIN_BAND`` with no text in it is a doubled border."""

    def empty(box: Box) -> bool:
        for i in _texts_in(data, box):
            cx, cy = data.centre(i)
            if box[0] <= cx <= box[2] and box[1] <= cy <= box[3]:
                return False
        return True

    def merge(rules: list[_Rule], outer: int, inner: int, side: str) -> None:
        handles = tuple(sorted(set(_rule_handles(data, rules[outer]) + _rule_handles(data, rules[inner]))))
        notes.append(LayoutNote("double_border", handles, side))
        doubled.append(rules.pop(outer))

    changed = True
    while changed and len(hs) > MIN_BANDS + 1 and len(vs) > MIN_BANDS + 1:
        changed = False
        x_low, x_high, y_low, y_high = vs[0].position, vs[-1].position, hs[0].position, hs[-1].position
        if hs[1].position - hs[0].position < THIN_BAND * h and empty((x_low, hs[0].position, x_high, hs[1].position)):
            merge(hs, 0, 1, "bottom")
            changed = True
        elif hs[-1].position - hs[-2].position < THIN_BAND * h and empty((x_low, hs[-2].position, x_high, hs[-1].position)):
            merge(hs, -1, -2, "top")
            changed = True
        elif vs[1].position - vs[0].position < THIN_BAND * h and empty((vs[0].position, y_low, vs[1].position, y_high)):
            merge(vs, 0, 1, "left")
            changed = True
        elif vs[-1].position - vs[-2].position < THIN_BAND * h and empty((vs[-2].position, y_low, vs[-1].position, y_high)):
            merge(vs, -1, -2, "right")
            changed = True
    return hs, vs


def _rule_handles(data: _TableInput, rule: _Rule) -> tuple[str, ...]:
    return tuple(sorted({data.segments[piece.source_ref["k"]].handle for piece in rule.pieces}))


@dataclass(frozen=True, slots=True)
class _Region:
    bounds: tuple[int, int, int, int]
    reaches_border: bool  # through an undrawn stretch of the outer border
    irregular: bool


def _merge_cells(
    n_rows: int,
    n_cols: int,
    h_cover: Sequence[Sequence[float]],
    v_cover: Sequence[Sequence[float]],
) -> tuple[list[tuple[int, int, int, int]], list[int], list[_Region]]:
    """Merged cells as ``(row, col, last_row, last_col)``, read across undrawn sides; reading order.

    Also returns, per cell, the index of its region (the elementary cells joined by undrawn sides) and
    the regions. A region that is not a rectangle is returned as its elementary cells.
    """

    parent = list(range(n_rows * n_cols))

    def find(item: int) -> int:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def join(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for r in range(n_rows):
        for c in range(n_cols):
            if c + 1 < n_cols and v_cover[c + 1][r] < EDGE_RULED_MIN:
                join(r * n_cols + c, r * n_cols + c + 1)
            if r + 1 < n_rows and h_cover[r + 1][c] < EDGE_RULED_MIN:
                join(r * n_cols + c, (r + 1) * n_cols + c)
    members: dict[int, list[tuple[int, int]]] = {}
    for r in range(n_rows):
        for c in range(n_cols):
            members.setdefault(find(r * n_cols + c), []).append((r, c))
    regions: list[_Region] = []
    found: list[tuple[tuple[int, int, int, int], int]] = []
    for key in sorted(members):
        cells = members[key]
        r0, r1 = min(r for r, _ in cells), max(r for r, _ in cells)
        c0, c1 = min(c for _, c in cells), max(c for _, c in cells)
        reaches_border = any(
            (r == 0 and h_cover[0][c] < EDGE_RULED_MIN)
            or (r == n_rows - 1 and h_cover[n_rows][c] < EDGE_RULED_MIN)
            or (c == 0 and v_cover[0][r] < EDGE_RULED_MIN)
            or (c == n_cols - 1 and v_cover[n_cols][r] < EDGE_RULED_MIN)
            for r, c in cells
        )
        regular = len(cells) == (r1 - r0 + 1) * (c1 - c0 + 1)
        region = len(regions)
        regions.append(_Region((r0, c0, r1, c1), reaches_border, not regular))
        if regular:
            found.append(((r0, c0, r1, c1), region))
        else:
            found.extend(((r, c, r, c), region) for r, c in cells)
    found.sort()
    return [group for group, _ in found], [region for _, region in found], regions


def _group_box(group: tuple[int, int, int, int], rows: Sequence[Band], cols: Sequence[Band]) -> Box:
    r0, c0, r1, c1 = group
    return (cols[c0].low, rows[r1].low, cols[c1].high, rows[r0].high)


def _locate(value: float, bands: Sequence[Band]) -> int | None:
    for band in bands:
        if band.low - _EPS <= value <= band.high + _EPS:
            return band.index
    return None


def _assign_texts(
    data: _TableInput,
    lay: _Layout,
    extent: Box,
    claimed: set[int],
    notes: list[LayoutNote],
) -> dict[int, list[int]]:
    """Texts per merged cell, by largest overlap (a box without area: the cell holding its centre)."""

    rows, cols = lay.rows, lay.cols
    assigned: dict[int, list[int]] = {}
    for i in _texts_in(data, extent):
        if i in claimed:
            continue
        item = data.placed[i]
        world = item.world
        area = _box_area(world)
        cx, cy = data.centre(i)
        hit = _overlap(world, extent)
        if area > _EPS:
            share = _box_area(hit) / area if hit is not None else 0.0
        else:
            share = 1.0 if extent[0] <= cx <= extent[2] and extent[1] <= cy <= extent[3] else 0.0
        if share < GRID_MIN_INSIDE:
            continue
        scores: dict[int, float] = {}
        for r in lay.rows_over(world[1], world[3]):
            for c in lay.cols_over(world[0], world[2]):
                piece = _overlap(world, (cols[c].low, rows[r].low, cols[c].high, rows[r].high))
                if piece is not None:
                    group = lay.layout[r][c]
                    scores[group] = scores.get(group, 0.0) + _box_area(piece)
        if area > _EPS and scores and max(scores.values()) > _EPS:
            best = min(scores, key=lambda group: (-scores[group], group))
            inside = scores[best] / area
        else:
            r, c = _locate(cy, rows), _locate(cx, cols)
            if r is None or c is None:
                continue
            best, inside = lay.layout[r][c], 1.0
        assigned.setdefault(best, []).append(i)
        if inside < STRADDLE_MIN_INSIDE:
            notes.append(LayoutNote(
                "text_straddles_rule", (item.handle,), f"{inside:.0%} of the text box inside its cell",
            ))
    return assigned


def _assign_diagonals(
    data: _TableInput,
    lay: _Layout,
    extent: Box,
    h: float,
    notes: list[LayoutNote],
) -> dict[int, list[int]]:
    """Diagonal segments per merged cell, matched corner to corner; others are ``stray_diagonal``."""

    found: dict[int, list[int]] = {}
    stray: dict[int, set[str]] = {}
    pad = TOUCH_TOL * h
    for k in data.segment_grid.query((extent[0] - pad, extent[1] - pad, extent[2] + pad, extent[3] + pad)):
        if k not in data.diagonal_set:
            continue
        segment = data.segments[k]
        mx = 0.5 * (segment.start[0] + segment.end[0])
        my = 0.5 * (segment.start[1] + segment.end[1])
        if not (extent[0] - pad <= mx <= extent[2] + pad and extent[1] - pad <= my <= extent[3] + pad):
            continue
        r = _locate(min(max(my, extent[1]), extent[3]), lay.rows)
        c = _locate(min(max(mx, extent[0]), extent[2]), lay.cols)
        where = -1
        if r is not None and c is not None:
            position = lay.layout[r][c]
            box = _group_box(lay.groups[position], lay.rows, lay.cols)
            tol = min(CORNER_TOL * h, CORNER_TOL_SHARE * min(box[2] - box[0], box[3] - box[1]))
            if _corner_to_corner(segment, box, tol):
                found.setdefault(position, []).append(k)
                continue
            if box[0] <= mx <= box[2] and box[1] <= my <= box[3]:
                where = position
        stray.setdefault(where, set()).add(segment.handle)
    for where in sorted(stray):
        handles = tuple(sorted(stray[where]))
        place = f"cell ({lay.groups[where][0]}, {lay.groups[where][1]})" if where >= 0 else "on the border"
        notes.append(LayoutNote("stray_diagonal", handles, f"{place}: {len(handles)} not corner to corner"))
    return found


def _corner_to_corner(segment: Segment, box: Box, tol: float) -> bool:
    pairs = (
        ((box[0], box[1]), (box[2], box[3])),
        ((box[0], box[3]), (box[2], box[1])),
    )
    a, b = segment.start, segment.end
    for p, q in pairs:
        for u, w in ((a, b), (b, a)):
            if math.hypot(u[0] - p[0], u[1] - p[1]) <= tol and math.hypot(w[0] - q[0], w[1] - q[1]) <= tol:
                return True
    return False


# --------------------------------------------------------------------------- cells


@dataclass(slots=True)
class _CellRecord:
    """A merged cell before the header verdict: its texts, diagonal and sides."""

    group: tuple[int, int, int, int]
    box: Box
    exterior: bool
    content: JoinedText | None = None
    others: tuple[JoinedText, ...] = ()
    items: tuple[JoinedText, ...] = ()
    diagonal: str | None = None
    diagonal_handles: tuple[str, ...] = ()
    cover: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    edges: tuple[str, ...] = ()
    column_label: JoinedText | None = None
    row_label: JoinedText | None = None

    @property
    def text(self) -> str:
        """Every text of the cell with overlays in place."""

        main = self.content.reading if self.content is not None else ""
        return main + "".join(joined.reading for joined in self.others)

    @property
    def label(self) -> str:
        """The cell's texts without scripts and overlays (``As`` of ``As`` + ``1``, ``(N/mm )`` of ``mm²``):
        what the header evidence reads, since indices and units are not values."""

        joined = ([self.content] if self.content is not None else []) + list(self.others)
        return "".join(
            item.text[part.start:part.end] for item in joined for part in item.parts if part.script is None
        )

    @property
    def slashed(self) -> bool:
        return self.diagonal in ("slash", "cross") and not self.text.strip()


def _no_digits(text: str) -> bool:
    return bool(text.strip()) and _DIGIT_RE.search(text) is None


def _words(text: str) -> bool:
    """A label: letters and no digit."""

    return _no_digits(text) and any(char.isalpha() for char in text)


def _cell_record(
    data: _TableInput,
    lay: _Layout,
    position: int,
    member_indices: Sequence[int],
    diagonal_keys: Sequence[int],
    exterior: frozenset[int],
    h: float,
    notes: list[LayoutNote],
) -> _CellRecord:
    group = lay.groups[position]
    r0, c0, r1, c1 = group
    box = _group_box(group, lay.rows, lay.cols)
    if position in exterior:
        return _CellRecord(group=group, box=box, exterior=True)
    members = [data.placed[i] for i in sorted(member_indices)]
    content, others, items = _cell_texts(members)
    if others:
        notes.append(LayoutNote(
            "mixed_rotation_in_cell", tuple(sorted({item.handle for item in members})), f"cell ({r0}, {c0})",
        ))
    diagonal, diagonal_handles = _diagonal_kind(data, diagonal_keys, members)
    column_label = row_label = None
    if diagonal == "slash_with_text":
        handles = tuple(sorted(set(diagonal_handles) | {item.handle for item in members}))
        notes.append(LayoutNote("slash_with_text", handles, f"cell ({r0}, {c0})"))
    elif diagonal == "split":
        column_label, row_label = _split_labels(data, diagonal_keys[0], members, box)
    elif diagonal == "cross":
        notes.append(LayoutNote(
            "crossed_cell", diagonal_handles, f"cell ({r0}, {c0}): a cross over an empty cell, read as not applicable",
        ))
    width = range(c0, c1 + 1)
    height = range(r0, r1 + 1)
    cover = (
        _mean(lay.h_cover[r0][c] for c in width),
        _mean(lay.h_cover[r1 + 1][c] for c in width),
        _mean(lay.v_cover[c0][r] for r in height),
        _mean(lay.v_cover[c1 + 1][r] for r in height),
    )
    tol = EDGE_PIECE_MIN * h
    edge = (
        lay.rows_desc[r0].handles_over(data.segments, box[0], box[2], tol)
        + lay.rows_desc[r1 + 1].handles_over(data.segments, box[0], box[2], tol)
        + lay.vs[c0].handles_over(data.segments, box[1], box[3], tol)
        + lay.vs[c1 + 1].handles_over(data.segments, box[1], box[3], tol)
    )
    return _CellRecord(
        group=group, box=box, exterior=False, content=content, others=others, items=items,
        diagonal=diagonal, diagonal_handles=diagonal_handles,
        cover=tuple(round(value, 4) for value in cover), edges=tuple(dict.fromkeys(edge)),
        column_label=column_label, row_label=row_label,
    )


def _side_lengths(box: Box) -> tuple[float, float, float, float]:
    """Lengths of the top, bottom, left and right sides of ``box`` (the order of ``edge_cover``)."""

    width, height = box[2] - box[0], box[3] - box[1]
    return (width, width, height, height)


def _drawn_short(cover: float, length: float, h: float) -> bool:
    """A side left undrawn over more than a broken rule bridges (``PIECE_GAP_TOL``): partial or open."""

    return (1.0 - cover) * length > PIECE_GAP_TOL * h


def _drawing_measures(records: Sequence[_CellRecord], notes: Sequence[LayoutNote], h: float) -> tuple[float, float]:
    """``(partial side share, straddling text share)`` over the cells inside the outline."""

    inside = [record for record in records if not record.exterior]
    sides = [
        (value, length) for record in inside
        for value, length in zip(record.cover, _side_lengths(record.box))
    ]
    partial = sum(_drawn_short(value, length, h) for value, length in sides) / len(sides) if sides else 0.0
    texts = sum(
        (len(record.content.all_handles) if record.content is not None else 0)
        + sum(len(joined.all_handles) for joined in record.others)
        for record in inside
    )
    straddling = sum(len(note.handles) for note in notes if note.code == "text_straddles_rule")
    return partial, (straddling / texts if texts else 0.0)


def _mean(values: Iterable[float]) -> float:
    items = list(values)
    return sum(items) / len(items) if items else 0.0


def _cell_texts(
    members: Sequence[_Placed],
) -> tuple[JoinedText | None, tuple[JoinedText, ...], tuple[JoinedText, ...]]:
    """The cell's texts joined line by line in reading order (the main rotation group, then any others),
    and the same texts as items, read as :func:`join_same_line` reads them with no rules inside a cell and
    the cell's sides as margins (``_continuations`` ``bounded``).

    In the joined text, an item wrapping onto the next line gets no separator; two items get the
    same-line separator. Scripts sit on the line of the text they follow; overlays are kept as overlays.
    """

    if not members:
        return None, (), ()
    by_index = {item.index: item for item in members}
    groups = _join_groups(members, _NO_RULES, bounded=True)
    scripts: dict[int, str] = {}
    hosts: dict[int, int] = {}
    overlays: dict[int, tuple[int, int, str]] = {}
    item_of: dict[int, int] = {}
    for number, (_, _, marks, indices) in enumerate(groups):
        scripts.update(marks.scripts)
        hosts.update(marks.script_hosts)
        overlays.update(marks.overlays)
        for index in indices:
            item_of[index] = number
    readings: list[tuple[tuple[int, float, int], JoinedText, dict[int, _Local]]] = []
    for theta, group in _rotation_groups([item for item in members if item.index not in overlays]):
        frame = _Frame(theta)
        locals_ = {item.index: frame.local(item) for item in group}
        root: dict[int, int] = {}
        for index in locals_:
            cursor = index
            while cursor in hosts and hosts[cursor] in locals_:
                cursor = hosts[cursor]
            root[index] = cursor
        lines: list[list[_Local]] = []
        line_of: dict[int, list[_Local]] = {}
        free = [local for index, local in locals_.items() if root[index] == index]
        for local in sorted(free, key=lambda item: (-item.mid, item.a0, item.placed.index)):
            for line in lines:
                ref = line[0]
                overlap = min(ref.b1, local.b1) - max(ref.b0, local.b0)
                if overlap >= CELL_LINE_OVERLAP * min(ref.height, local.height) or (
                    min(abs(ref.b0 - local.b0), abs(ref.mid - local.mid)) <= BASELINE_TOL * max(ref.height, local.height)
                ):
                    break
            else:
                line = []
                lines.append(line)
            line.append(local)
            line_of[local.placed.index] = line
        for index in sorted(locals_):
            if root[index] != index:
                line_of[root[index]].append(locals_[index])
        for line in lines:
            line.sort(key=lambda item: (item.a0, item.placed.index))
        marks = _Marks(
            scripts=scripts,
            script_hosts=hosts,
            overlays={index: value for index, value in overlays.items() if value[0] in locals_},
            item_of=item_of,
        )
        joined = _joined([[local.placed for local in line] for line in lines], theta, marks, (), by_index)
        key = (-len(group), min(_rotation_diff(theta, 0.0), 360.0), min(locals_))
        readings.append((key, joined, locals_))
    readings.sort(key=lambda item: item[0])
    rank_of: dict[int, tuple[int, _Local]] = {}
    for rank, (_, _, locals_) in enumerate(readings):
        for index, local in locals_.items():
            rank_of[index] = (rank, local)
    quantum = max(0.5 * statistics.median(item.height for item in members), 1e-6)

    def item_key(entry: tuple[JoinedText, int, _Marks, tuple[int, ...]]) -> tuple:
        start = entry[3][0]
        rank, local = rank_of[start]
        return (rank, -round(local.b1 / quantum), local.a0, start)

    items = tuple(entry[0] for entry in sorted(groups, key=item_key))
    return readings[0][1], tuple(item[1] for item in readings[1:]), items


def _split_labels(
    data: _TableInput,
    key: int,
    members: Sequence[_Placed],
    box: Box,
) -> tuple[JoinedText | None, JoinedText | None]:
    """The texts on each side of a split cell's diagonal: the side holding the top-right corner labels the
    columns, the other side the rows. (A diagonal through the top-right corner: the side of the top-left.)"""

    segment = data.segments[key]
    px, py = segment.start
    dx, dy = segment.end[0] - px, segment.end[1] - py

    def side(x: float, y: float) -> float:
        return dx * (y - py) - dy * (x - px)

    reference = side(box[2], box[3])
    if abs(reference) <= 1e-6 * (abs(dx) + abs(dy)) * max(box[2] - box[0], box[3] - box[1], 1.0):
        reference = side(box[0], box[3])
    columns, rows = [], []
    for item in members:
        world = item.world
        cx, cy = 0.5 * (world[0] + world[2]), 0.5 * (world[1] + world[3])
        (columns if side(cx, cy) * reference > 0 else rows).append(item)
    return (_cell_texts(columns)[0] if columns else None), (_cell_texts(rows)[0] if rows else None)


def _diagonal_kind(
    data: _TableInput,
    keys: Sequence[int],
    members: Sequence[_Placed],
) -> tuple[str | None, tuple[str, ...]]:
    if not keys:
        return None, ()
    handles = tuple(sorted({data.segments[k].handle for k in keys}))
    if not members:
        directions = {
            (data.segments[k].end[0] - data.segments[k].start[0]) * (data.segments[k].end[1] - data.segments[k].start[1]) > 0
            for k in keys
        }
        return ("cross" if len(directions) > 1 else "slash"), handles
    segment = data.segments[keys[0]]
    px, py = segment.start
    dx, dy = segment.end[0] - px, segment.end[1] - py
    sides = set()
    for item in members:
        world = item.world
        cx, cy = 0.5 * (world[0] + world[2]), 0.5 * (world[1] + world[3])
        cross = dx * (cy - py) - dy * (cx - px)
        if abs(cross) > _EPS:
            sides.add(cross > 0)
    if len(sides) == 2:
        return "split", handles
    return "slash_with_text", handles


# --------------------------------------------------------------------------- headers


@dataclass(slots=True)
class _Heads:
    title: int
    footer: int
    top: int  # rows [0, top): the positional header block, titles included
    left: int  # columns [0, left): the positional header columns
    rows: tuple[int, ...]
    cols: tuple[int, ...]
    top_evidence: tuple[str, ...]
    bottom_evidence: tuple[str, ...]
    col_evidence: tuple[str, ...]

    @property
    def leading_rows(self) -> int:
        count = 0
        while count in self.rows:
            count += 1
        return count

    @property
    def leading_cols(self) -> int:
        count = 0
        while count in self.cols:
            count += 1
        return count


def _headers(lay: _Layout, records: Sequence[_CellRecord], notes: list[LayoutNote]) -> _Heads:
    """Positional header blocks from the rules and merged cells, then the evidence for each.

    Title rows: leading rows that are one cell across the table. Footer rows: trailing rows that are one
    cell across, or a first-column cell and one cell across the rest. The top block ends at the first
    internal rule after the titles that spans the width (``FULL_RULE_COVER``) and that no cell crosses,
    within ``HEADER_MAX_SHARE`` of the rows; the left block likewise over the rows between titles and
    footers. A bottom header is the last row above the footers, under a full rule no cell crosses, with two
    body rows or more above it, and its evidence can only be ``key_row``: a last row of words over values
    reads as data just as well ("梁板 | 同上 | 同上", "其余 | 按构造 | 不限"). Rules are measured where
    they have a cell on either side (cells outside the outline do not count).
    """

    n_rows, n_cols = lay.n_rows, lay.n_cols
    groups = lay.groups
    exterior = {position for position, record in enumerate(records) if record.exterior}
    per_row = [[position for position in dict.fromkeys(row) if position not in exterior] for row in lay.layout]
    inside = [position for position in range(len(groups)) if position not in exterior]

    def across(r: int) -> bool:
        return len(per_row[r]) == 1 and groups[per_row[r][0]][1] == 0 and groups[per_row[r][0]][3] == n_cols - 1

    def note_row(r: int) -> bool:
        if across(r):
            return True
        if n_cols < 3 or len(per_row[r]) != 2:
            return False
        first, rest = groups[per_row[r][0]], groups[per_row[r][1]]
        return first[1] == first[3] == 0 and rest[1] == 1 and rest[3] == n_cols - 1

    def row_rule_cover(k: int) -> float:
        bands = [
            lay.cols[c] for c in range(n_cols)
            if lay.layout[k - 1][c] not in exterior or lay.layout[k][c] not in exterior
        ]
        total = sum(band.size for band in bands)
        return sum(lay.rows_desc[k].cover(band.low, band.high) * band.size for band in bands) / total if total else 0.0

    def col_rule_cover(k: int, first: int, last: int) -> float:
        bands = [
            lay.rows[r] for r in range(first, last)
            if lay.layout[r][k - 1] not in exterior or lay.layout[r][k] not in exterior
        ]
        total = sum(band.size for band in bands)
        return sum(lay.vs[k].cover(band.low, band.high) * band.size for band in bands) / total if total else 0.0

    def uncrossed_row(k: int) -> bool:
        return not any(groups[p][0] < k <= groups[p][2] for p in inside)

    title = 0
    while title < n_rows - 1 and across(title):
        title += 1
    footer = 0
    while footer < n_rows - title - 1 and note_row(n_rows - 1 - footer):
        footer += 1
    last = n_rows - footer
    top = 0
    for k in range(title + 1, last):
        if k - title > HEADER_MAX_SHARE * (last - title):
            break
        if row_rule_cover(k) >= FULL_RULE_COVER and uncrossed_row(k):
            top = k
            break
    if not top:
        top = title + 1 if last - title >= 2 else title
        notes.append(LayoutNote("no_full_width_rule", (), f"header candidate rows fall back to {top}"))
    left = 0
    for k in range(1, n_cols):
        if k > HEADER_MAX_SHARE * n_cols:
            break
        if col_rule_cover(k, title, last) < FULL_RULE_COVER:
            continue
        if not any(groups[p][1] < k <= groups[p][3] and groups[p][0] < last and groups[p][2] >= title for p in inside):
            left = k
            break
    if not left:
        left = 1
        notes.append(LayoutNote("no_full_height_rule", (), "header candidate columns fall back to 1"))

    cells = [records[p] for p in inside]

    def block(first: int, stop: int) -> list[_CellRecord]:
        return [record for record in cells if first <= record.group[0] and record.group[2] < stop]

    top_found = _row_block_evidence(block(title, top), block(top, last), lay, records, left) if top > title else []
    rows = list(range(title))
    if top_found:
        rows += range(title, top)
    body_start = top if top_found else title
    bottom_found: list[str] = []
    if (
        last - 1 >= body_start + 2 and uncrossed_row(last - 1) and row_rule_cover(last - 1) >= FULL_RULE_COVER
        and _key_row(block(last - 1, last), block(body_start, last - 1), left)
    ):
        bottom_found = ["key_row"]
        rows.append(last - 1)
    body_stop = last - 1 if bottom_found else last
    col_found = _col_block_evidence(cells, left, body_start, body_stop, lay, records)
    return _Heads(
        title=title,
        footer=footer,
        top=top,
        left=left,
        rows=tuple(sorted(set(rows))),
        cols=tuple(range(left)) if col_found else (),
        top_evidence=tuple((["title_row"] if title else []) + top_found),
        bottom_evidence=tuple(bottom_found),
        col_evidence=tuple(col_found),
    )


def _row_block_evidence(
    heads: Sequence[_CellRecord],
    body: Sequence[_CellRecord],
    lay: _Layout,
    records: Sequence[_CellRecord],
    left: int,
) -> list[str]:
    """Evidence that the rows of ``heads`` label the columns of ``body``, which lies below them. Spanning
    cells and digit contrast count only when the block reads as labels: at most ``HEADER_DIGIT_SHARE_MAX`` of
    its cells hold a digit (scripts aside). A cell straddling the edge of the header columns (``left``) gives
    no evidence: it is a row label stretched over a value."""

    found = []
    if any(record.diagonal == "split" for record in heads):
        found.append("split_header")
    labels = _labels(heads)
    plain = [record for record in heads if not record.group[1] < left <= record.group[3]]
    if labels and any(_words(record.label) and _spans_split(record, heads, lay, records) for record in plain):
        found.append("spanning_header")
    if labels and _column_contrast(plain, body, lay.n_cols):
        found.append("digit_contrast")
    if _key_row(heads, body, left):
        found.append("key_row")
    return found


def _labels(heads: Sequence[_CellRecord]) -> bool:
    filled = [record for record in heads if record.label.strip()]
    return bool(filled) and sum(not _no_digits(record.label) for record in filled) <= HEADER_DIGIT_SHARE_MAX * len(filled)


def _spans_split(
    record: _CellRecord,
    heads: Sequence[_CellRecord],
    lay: _Layout,
    records: Sequence[_CellRecord],
) -> bool:
    """A cell spanning more rows of its block than another cell of it, every cell starting below the block's
    first row being words, or spanning columns that are split in the next row below. A lower header level is
    words; a rule under the header drawn short of a column instead leaves a body row in the block, and the
    header cell over that column then spans it ("备注" over "无" beside "基础 | C30")."""

    r0, c0, r1, c1 = record.group
    if r1 > r0 and any(other.group[2] - other.group[0] < r1 - r0 for other in heads):
        first = min(other.group[0] for other in heads)
        if all(_words(other.label) for other in heads if other.group[0] > first and other.label.strip()):
            return True
    if c1 > c0 and r1 + 1 < lay.n_rows:
        nearby = {lay.layout[r1 + 1][c] for c in range(c0, c1 + 1)}
        if len({position for position in nearby if not records[position].exterior}) >= 2:
            return True
    return False


def _column_contrast(heads: Sequence[_CellRecord], body: Sequence[_CellRecord], n_cols: int) -> bool:
    """Some column whose cells in the block are words over two or more filled body cells that mostly hold
    digits, or two columns of words each over one filled body cell only, two different cells with digits: a
    header over one row of values, or over sparse columns ("迎水面 | 背水面" over a 50 and a 40 on two rows)."""

    singles: set[tuple[int, int, int, int]] = set()
    for c in range(n_cols):
        over = [record for record in heads if record.group[1] <= c <= record.group[3] and record.label.strip()]
        if not over or not all(_words(record.label) for record in over):
            continue
        values = [
            record for record in body
            if record.group[1] <= c <= record.group[3] and record.text.strip() and not record.slashed
        ]
        if len(values) >= 2 and sum(not _no_digits(record.text) for record in values) >= BODY_DIGIT_SHARE_MIN * len(values):
            return True
        if len(values) == 1 and not _no_digits(values[0].text):
            singles.add(values[0].group)
    return len(singles) >= 2


def _key_row(heads: Sequence[_CellRecord], body: Sequence[_CellRecord], left: int) -> bool:
    """A row of column names: every cell past the header columns is one token, and more than half of them
    (at least ``KEY_ROW_MIN``) start a longer text of a body cell in their column."""

    keys = [record for record in heads if record.group[1] >= left and record.text.strip()]
    if len(keys) < KEY_ROW_MIN or len({record.group[0] for record in keys}) != 1:
        return False
    if any(char.isspace() for record in keys for char in record.text.strip()):
        return False
    leading = sum(
        any(
            other.group[1] <= record.group[3] and record.group[1] <= other.group[3]
            and _leads_with(other.text, record.text.strip())
            for other in body
        )
        for record in keys
    )
    return leading >= KEY_ROW_MIN and 2 * leading > len(keys)


def _leads_with(text: str, key: str) -> bool:
    body = text.lstrip()
    return body.startswith(key) and len(body) > len(key) and not body[len(key)].isalnum()


def _col_block_evidence(
    cells: Sequence[_CellRecord],
    left: int,
    first: int,
    stop: int,
    lay: _Layout,
    records: Sequence[_CellRecord],
) -> list[str]:
    """Evidence that the columns ``[0, left)`` label the rows ``[first, stop)``."""

    found = []
    block = [record for record in cells if record.group[3] < left]
    if any(record.diagonal == "split" for record in block):
        found.append("split_header")
    rows_of = [record for record in block if record.group[2] >= first and record.group[0] < stop]
    for record in rows_of:
        r0, c0, r1, c1 = record.group
        if not _words(record.label):
            continue
        right = {lay.layout[r][c1 + 1] for r in range(r0, r1 + 1)} if c1 + 1 < lay.n_cols else set()
        split_right = len({position for position in right if not records[position].exterior}) >= 2
        if (r1 > r0 and split_right) or (c1 > c0 and any(other.group[3] - other.group[1] < c1 - c0 for other in rows_of)):
            found.append("spanning_header")
            break
    labelled = contrast = with_label = 0
    for r in range(first, stop):
        lefts = [record for record in rows_of if record.group[0] <= r <= record.group[2] and record.text.strip()]
        if not lefts:
            continue
        values = [
            record for record in cells
            if record.group[0] <= r <= record.group[2] and record.group[1] >= left
            and record.text.strip() and not record.slashed
        ]
        with_label += 1
        if all(_words(record.label) for record in lefts):
            labelled += 1
            if values and sum(not _no_digits(record.text) for record in values) >= BODY_DIGIT_SHARE_MIN * len(values):
                contrast += 1
    if contrast and labelled >= ROW_LABEL_SHARE * with_label:
        found.append("digit_contrast")
    return found


def _make_cells(
    data: _TableInput,
    lay: _Layout,
    records: Sequence[_CellRecord],
    heads: _Heads,
    h: float,
    notes: list[LayoutNote],
) -> tuple[Cell, ...]:
    n_rows = lay.n_rows
    header_rows = set(heads.rows)
    header_cols = set(heads.cols)
    exterior = frozenset(position for position, record in enumerate(records) if record.exterior)
    cells: list[Cell] = []
    for record in records:
        r0, c0, r1, c1 = record.group
        if record.exterior:
            cells.append(Cell(
                row=r0, col=c0, row_span=r1 - r0 + 1, col_span=c1 - c0 + 1, bbox=record.box, content=None,
                other_texts=(), diagonal=None, diagonal_handles=(), edge_cover=(0.0, 0.0, 0.0, 0.0),
                edge_handles=(), is_header=False, is_row_header=False, hints=_Hints({"outside", "empty"}),
            ))
            continue
        footer = r0 >= n_rows - heads.footer
        is_header = _within(r0, r1, header_rows)
        is_row_header = _within(c0, c1, header_cols) and r0 >= heads.title and not footer
        hints = _hints(record, lay, exterior, is_header, is_row_header)
        if r1 < heads.title:
            hints.add("title_row")
        if footer:
            hints.add("footer_row")
        if not is_header and heads.title <= r0 and r1 < heads.top:
            hints.add("header_candidate")
        if not is_row_header and c1 < heads.left and r0 >= heads.title and not footer:
            hints.add("header_col_candidate")
        cells.append(Cell(
            row=r0,
            col=c0,
            row_span=r1 - r0 + 1,
            col_span=c1 - c0 + 1,
            bbox=record.box,
            content=record.content,
            other_texts=record.others,
            diagonal=record.diagonal,
            diagonal_handles=record.diagonal_handles,
            edge_cover=record.cover,
            edge_handles=record.edges,
            is_header=is_header,
            is_row_header=is_row_header,
            hints=_Hints(hints),
            items=record.items,
            column_label=record.column_label,
            row_label=record.row_label,
        ))
        for r in range(r0, r1 + 1):
            for c in range(c0, c1 + 1):
                if 0 < r and r == r0 and EDGE_RULED_MIN <= lay.h_cover[r][c] and _drawn_short(lay.h_cover[r][c], lay.cols[c].size, h):
                    handles = lay.rows_desc[r].handles_over(data.segments, lay.cols[c].low, lay.cols[c].high, 0.0)
                    notes.append(LayoutNote(
                        "partial_edge", tuple(sorted(set(handles))), f"rule above row {r} col {c} drawn {lay.h_cover[r][c]:.0%}",
                    ))
                if 0 < c and c == c0 and EDGE_RULED_MIN <= lay.v_cover[c][r] and _drawn_short(lay.v_cover[c][r], lay.rows[r].size, h):
                    handles = lay.vs[c].handles_over(data.segments, lay.rows[r].low, lay.rows[r].high, 0.0)
                    notes.append(LayoutNote(
                        "partial_edge", tuple(sorted(set(handles))), f"rule left of row {r} col {c} drawn {lay.v_cover[c][r]:.0%}",
                    ))
    return tuple(cells)


def _hints(
    record: _CellRecord,
    lay: _Layout,
    exterior: frozenset[int],
    is_header: bool,
    is_row_header: bool,
) -> set[str]:
    r0, c0, r1, c1 = record.group
    found = set()
    if is_header:
        found.add("header_row")
    if is_row_header:
        found.add("header_col")
    if r0 == 0:
        found.add("first_row")
    if c0 == 0:
        found.add("first_col")
    if r1 > r0:
        found.add("spans_rows")
    if c1 > c0:
        found.add("spans_cols")
    if c0 == 0 and c1 == lay.n_cols - 1:
        found.add("full_width")
    if c1 > c0 and r1 + 1 < lay.n_rows:
        if len({lay.layout[r1 + 1][c] for c in range(c0, c1 + 1)} - exterior) >= 2:
            found.add("groups_below")
    if r1 > r0 and c1 + 1 < lay.n_cols:
        if len({lay.layout[r][c1 + 1] for r in range(r0, r1 + 1)} - exterior) >= 2:
            found.add("groups_right")
    text = record.text
    if not text.strip():
        found.add("empty")
    elif _DIGIT_RE.search(text):
        found.add("has_digits")
    else:
        found.add("no_digits")
    if record.diagonal == "split":
        found.add("split_header")
    if record.diagonal in ("slash", "cross") and not text.strip():
        found.add("not_applicable")
    return found


def _run_on_notes(
    data: _TableInput,
    cells: Sequence[Cell],
    layout: Sequence[Sequence[int]],
    assigned: dict[int, list[int]],
    h: float,
    notes: list[LayoutNote],
) -> None:
    """``possible_continuation`` where an open sentence fills its cell and the next row holds only more text
    under it.

    Cells are never joined across a rule; this only tells the caller where a sentence may run on into
    the next ruled row (01/33 ``93F21`` → ``93F1F``, whose marker cell is empty).
    """

    n_rows = len(layout)
    for position, cell in enumerate(cells):
        if cell.content is None or cell.content.rotation_deg != 0.0 or cell.last_row + 1 >= n_rows:
            continue
        below = cells[layout[cell.last_row + 1][cell.col]]
        if below.col != cell.col or below.col_span != cell.col_span or below.content is None:
            continue
        if any(other.content is not None for other in cells if other.row == below.row and other is not below):
            continue
        last = cell.content.parts[-1]
        tail = cell.content.text[last.start:last.end]
        head = below.content.text.lstrip()
        if not head or _starts_item(head) or _NOTE_HEAD_RE.match(head):
            continue
        if _terminated(tail) and not (_DIGIT_DOT_END_RE.search(tail) and head[:1].isdigit()):
            continue
        on_last_line = {part.handle for part in cell.content.parts if part.line == last.line}
        boxes = [data.placed[i].world for i in assigned.get(position, ()) if data.placed[i].handle in on_last_line]
        if not boxes:
            continue
        left, right = min(box[0] for box in boxes), max(box[2] for box in boxes)
        width = cell.bbox[2] - cell.bbox[0]
        if right - left < WRAP_MIN_WIDTH * h or right < cell.bbox[2] - max(WRAP_SLACK * h, WRAP_SLACK_SHARE * width):
            continue
        notes.append(LayoutNote(
            "possible_continuation", (last.handle, below.content.parts[0].handle),
            f"cell ({cell.row}, {cell.col}) runs on into row {below.row}",
        ))


def _rule_notes(
    data: _TableInput,
    lay: _Layout,
    extent: Box,
    h: float,
    stray: Sequence[_Rule],
    notes: list[LayoutNote],
) -> None:
    """Doubled, broken, misaligned and over-long rules; open outer sides; trimmed stubs."""

    for rule in list(lay.hs) + list(lay.vs):
        handles = _rule_handles(data, rule)
        lengths = sum(piece.length for piece in rule.pieces)
        spanned = sum(end - start for start, end in merged_intervals(rule.pieces, join_tol=_EPS))
        if lengths - spanned > PIECE_GAP_TOL * h:
            notes.append(LayoutNote("doubled_rule", handles, f"at {rule.position:.2f}"))
        exact = merged_intervals(rule.pieces, join_tol=1e-6 * h)
        if len(exact) > len(rule.spans):
            notes.append(LayoutNote("broken_rule", handles, f"at {rule.position:.2f}: {len(exact)} pieces"))
        positions = [piece.position for piece in rule.pieces]
        if max(positions) - min(positions) > MISALIGN_NOTE_TOL * h:
            notes.append(LayoutNote(
                "misaligned_rule", handles, f"pieces {min(positions):.2f}..{max(positions):.2f}",
            ))
    pad = TOUCH_TOL * h
    for rule, low, high in [(rule, extent[0], extent[2]) for rule in lay.hs] + [(rule, extent[1], extent[3]) for rule in lay.vs]:
        beyond = sorted({
            data.segments[piece.source_ref["k"]].handle
            for piece in rule.pieces
            if piece.start < low - pad or piece.end > high + pad
        })
        if beyond:
            notes.append(LayoutNote("rule_beyond_border", tuple(beyond), f"at {rule.position:.2f}"))
    sides = (
        ("top", lay.rows_desc[0], extent[0], extent[2]),
        ("bottom", lay.rows_desc[-1], extent[0], extent[2]),
        ("left", lay.vs[0], extent[1], extent[3]),
        ("right", lay.vs[-1], extent[1], extent[3]),
    )
    for name, rule, low, high in sides:
        cover = rule.cover(low, high)
        if _drawn_short(cover, high - low, h):
            notes.append(LayoutNote("open_border", _rule_handles(data, rule), f"{name} drawn {cover:.0%}"))
    for rule in stray:
        notes.append(LayoutNote("stray_rule", _rule_handles(data, rule), f"stub at {rule.position:.2f}"))


def _stray_notes(
    data: _TableInput,
    extent: Box,
    component_keys: set[int],
    diagonals: dict[int, list[int]],
    h: float,
    notes: list[LayoutNote],
) -> None:
    """Segments inside the table that are neither its rules nor its cell diagonals."""

    used = set(component_keys)
    used.update(k for keys in diagonals.values() for k in keys)
    used.update(data.tiny)
    pad = TOUCH_TOL * h
    inner = (extent[0] + pad, extent[1] + pad, extent[2] - pad, extent[3] - pad)
    if inner[2] <= inner[0] or inner[3] <= inner[1]:
        return
    flagged = {handle for note in notes if note.code == "stray_diagonal" for handle in note.handles}
    stray = sorted({
        data.segments[k].handle for k in data.segment_grid.query(inner)
        if k not in used and data.segments[k].handle not in flagged
    })
    if stray:
        notes.append(LayoutNote("stray_segment", tuple(stray), f"{len(stray)} inside the table"))


def _outside_texts(
    data: _TableInput,
    lay: _Layout,
    read: set[int],
    h: float,
    notes: list[LayoutNote],
) -> tuple[str, ...]:
    """Texts read into no grid beyond a side, within one of its columns (rows), no farther from the side
    than a row of the table (the median row) or than the two rules bounding the column run on past it; a
    ``truncated_outline`` note where such texts lie between rules running on past a side in two or more of
    its columns (rows)."""

    x0, y0, x1, y1 = lay.extent
    tol = PIECE_GAP_TOL * h
    pitch = statistics.median(band.size for band in lay.rows)
    found: set[int] = set()
    for name, rules, at, toward, horizontal in (
        ("top", lay.vs, y1, 1, True), ("bottom", lay.vs, y0, -1, True),
        ("left", lay.hs, x0, -1, False), ("right", lay.hs, x1, 1, False),
    ):
        runs = [rule.run_past(at, toward, tol) for rule in rules]
        cut: dict[int, list[int]] = {}
        for k in range(len(rules) - 1):
            run = min(runs[k], runs[k + 1])
            depth = max(run, pitch)
            low, high = rules[k].position, rules[k + 1].position
            if horizontal:
                box = (low, at, high, at + depth) if toward > 0 else (low, at - depth, high, at)
            else:
                box = (at, low, at + depth, high) if toward > 0 else (at - depth, low, at, high)
            for i in _texts_in(data, box):
                if i in read:
                    continue
                world = data.placed[i].world
                if horizontal:
                    clear = world[1] >= y1 - _EPS if toward > 0 else world[3] <= y0 + _EPS
                    away = world[3] - y1 if toward > 0 else y0 - world[1]
                    size, inside = world[2] - world[0], min(world[2], high) - max(world[0], low)
                else:
                    clear = world[0] >= x1 - _EPS if toward > 0 else world[2] <= x0 + _EPS
                    away = world[2] - x1 if toward > 0 else x0 - world[0]
                    size, inside = world[3] - world[1], min(world[3], high) - max(world[1], low)
                if not clear or away > depth + _EPS or size <= _EPS or inside < TRUNCATION_INSIDE * size:
                    continue
                found.add(i)
                if run > tol and away <= run + tol:
                    cut.setdefault(k, []).append(i)
        if len(cut) >= 2:
            handles = tuple(sorted({data.placed[i].handle for indices in cut.values() for i in indices}))
            notes.append(LayoutNote(
                "truncated_outline", handles,
                f"{name}: texts between rules running on past the border in {len(cut)} of its "
                f"{'columns' if horizontal else 'rows'}",
            ))
    ordered = sorted(found, key=lambda i: (-data.placed[i].world[3], data.placed[i].world[0], i))
    return tuple(dict.fromkeys(data.placed[i].handle for i in ordered))


__all__ = [
    "AXIS_TOL",
    "BASELINE_TOL",
    "BODY_DIGIT_SHARE_MIN",
    "CELL_LINE_OVERLAP",
    "COLUMN_ALIGN_TOL",
    "COLUMN_MIN_PEERS",
    "COLUMN_PAIR_GAP",
    "COLUMN_REACH",
    "CONTINUATION_HEIGHT_RATIO",
    "CONTINUATION_TIE",
    "CORNER_TOL",
    "CORNER_TOL_SHARE",
    "EDGE_PIECE_MIN",
    "EDGE_RULED_MIN",
    "FRAME_CELL_MIN",
    "FRAME_CELL_THICK",
    "FULL_RULE_COVER",
    "GRID_MIN_INSIDE",
    "HEADER_DIGIT_SHARE_MAX",
    "HEADER_MAX_SHARE",
    "HEIGHT_RATIO_MIN",
    "INDENT_BACK",
    "INDENT_MAX",
    "KEY_ROW_MIN",
    "LINE_GAP_MAX",
    "LINE_OVERLAP_MAX",
    "LINE_SPACING",
    "MAX_PARTIAL_SIDE_SHARE",
    "MAX_STRADDLE_SHARE",
    "MAX_LOOSE_END_SHARE",
    "MIN_ADVANCE",
    "MIN_BANDS",
    "MIN_FILLED_CELLS",
    "MIN_LABEL_CELLS",
    "MIN_RULE_LENGTH",
    "MIN_TEXT_CELL_SHARE",
    "MISALIGN_NOTE_TOL",
    "NARROW_GLYPH_ADVANCE",
    "OVERLAP_TOL",
    "OVERLAY_ACROSS",
    "OVERLAY_CHAR_TOL",
    "OVERLAY_MAX_CHARS",
    "PARALLEL_MAX_WIDTH",
    "PIECE_GAP_TOL",
    "ROTATION_TOL_DEG",
    "ROW_LABEL_SHARE",
    "RULE_MERGE_TOL",
    "SAME_LINE_GAP",
    "SCRIPT_GAP",
    "SCRIPT_RATIO_MAX",
    "SCRIPT_RATIO_MIN",
    "SCRIPT_SHIFT",
    "SEPARATOR_COVER",
    "SEPARATOR_INSET",
    "STRADDLE_MIN_INSIDE",
    "THIN_BAND",
    "TOUCH_TOL",
    "TRANSVERSE_SIN",
    "TRUNCATION_INSIDE",
    "UNCERTAIN_GAP",
    "WIDE_GLYPH_ADVANCE",
    "WRAP_MIN_WIDTH",
    "WRAP_REACH_MIN",
    "WRAP_SLACK",
    "WRAP_SLACK_SHARE",
    "WRAP_SOFT_WIDTH",
    "Band",
    "Box",
    "Cell",
    "JoinedText",
    "LayoutNote",
    "Overlay",
    "Point",
    "RejectedGrid",
    "Segment",
    "TableGrid",
    "TableReading",
    "TextBox",
    "TextPart",
    "join_same_line",
    "read_tables",
    "table_bands",
    "table_grids",
]
