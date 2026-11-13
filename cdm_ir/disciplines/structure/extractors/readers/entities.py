"""One presenter-view sheet as frozen records: entities, normalised text, frame, spatial index.

Geometry stays in DWG world coordinates (drawing units), exactly as presenter-view
stores it, so boxes can go straight to picking and evidence. Nothing here converts
to millimetres; see ``scale.py``.

Text normalisation keeps CAD rebar-grade codes as ``%%NNN`` tokens and never
translates them to steel grades. The same glyph reaches us in three spellings and
all become one token: ``%%132``, the C1 control character ``\\x84`` (SHX fonts index
glyphs by code point, so ``\\x82`` is ``%%130``), and the private-use characters
U+E530–U+E539 (``%%130``–``%%139``). Presenter-view's content of a TEXT draws
``%%132`` as a plain ``φ``; the DWG's own string is kept as ``TextInfo.written`` and
rebar specs are read through ``TextInfo.spec``. Only ``rebar_grade`` / ``grade_fields``
name a grade: 130–133 are HPB300, HRB335, HRB400, HRB500; 134–139 stay unnamed.
"""

from __future__ import annotations

import math
import re
import threading
import unicodedata
import weakref
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Protocol

from cdm_ir.reading.cad_escapes import GRADE_CANON, GRADE_ESCAPE_RE

Box = tuple[float, float, float, float]
Point = tuple[float, float]

READER_VERSION = "readers/5"
"""Version of everything the readers return. Any change to reader output (sheets, views, notes, unit factors,
levels, marks) must bump it: it keys the sheet cache and goes into the revision hash of every fact built on it."""
REBAR_SYMBOL_CODES = frozenset(range(130, 140))
REBAR_GRADES = MappingProxyType({130: "HPB300", 131: "HRB335", 132: "HRB400", 133: "HRB500"})
"""Steel grade of a rebar glyph code (22G101 letters A B C D). 134–139 are rebar glyphs of no fixed grade."""
SHEET_CACHE_LIMIT = 40  # a member tool's survey reads every sheet; below a project's sheet count each survey evicts what the next one needs


def rebar_grade(code: int | None) -> str | None:
    """The steel grade of glyph ``code``; None for 134–139 and anything else (never guessed)."""

    return REBAR_GRADES.get(code) if code is not None else None


def grade_fields(code: int | None) -> dict[str, Any]:
    """``grade`` and ``grade_status``: ``named`` (130–133), ``unknown`` (another glyph code, kept as
    written), None when the text has no glyph code (a literal ``φ``)."""

    if code is None:
        return {"grade": None, "grade_status": None}
    grade = REBAR_GRADES.get(code)
    return {"grade": grade, "grade_status": "named" if grade else "unknown"}


def grade_letters(value: str) -> str:
    """``%%13218@100`` → ``C18@100``: grade codes 130–133 as their letters; ``%%139`` and others stay verbatim."""

    return GRADE_ESCAPE_RE.sub(lambda match: GRADE_CANON[match.group(1)], str(value or ""))

# --------------------------------------------------------------------------- handles


def handle_key(raw: Any) -> str:
    """Canonical CAD handle: upper hex, no leading zeros. Accepts ``cad:``/``cad-entity:`` forms."""

    if raw is None or isinstance(raw, bool):
        return ""
    if isinstance(raw, int):
        return f"{raw:X}" if raw > 0 else ""
    if isinstance(raw, (list, tuple)):
        return handle_key(raw[-1]) if raw else ""
    text = str(raw).strip()
    if text.casefold().startswith("cad-entity:"):
        text = text.rsplit(":", 1)[-1]
    text = text.upper()
    if text.startswith("CAD:"):
        text = text[4:]
    if text.startswith("0X"):
        text = text[2:]
    try:
        number = int(text, 16)
    except ValueError:
        return ""
    return f"{number:X}" if number > 0 else ""


# --------------------------------------------------------------------------- text


@dataclass(frozen=True, slots=True)
class TextSymbol:
    """A glyph the normaliser could not express as plain text.

    ``token`` is what stands in ``NormalizedText.value``; ``raw`` what the source had.
    ``code`` is the SHX glyph code (130–139 are rebar-grade glyphs) or None.
    """

    token: str
    code: int | None
    source: str  # percent_code | control_char | private_use | diameter_code | unrecognised
    raw: str

    @property
    def is_rebar_grade(self) -> bool:
        return self.code in REBAR_SYMBOL_CODES


@dataclass(frozen=True, slots=True)
class NormalizedText:
    raw: str
    value: str
    symbols: tuple[TextSymbol, ...] = ()
    flags: tuple[str, ...] = ()


_MTEXT_PARAM_CODES = frozenset("ACcFfHQTWp")
_MTEXT_TOGGLES = frozenset("LlOoKk")
_MTEXT_CODEPAGES = {"1": "cp932", "2": "cp950", "3": "cp949", "5": "gbk"}
_PERCENT_RE = re.compile(r"%%(\d{3}|[cCdDpP%uUoO])")
_GRADE_CODE_RE = re.compile(r"%%13\d")
_SCRIPT_CODES = frozenset({140, 141, 142, 143})
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"), "-")
_TILDES = dict.fromkeys(map(ord, "\u301c\u223c\u02dc\uff5e"), "~")
_DIGIT_TIMES_RE = re.compile(r"(?<=\d)\s*[xX×*]\s*(?=\d)")
_SPACES_RE = re.compile(r"[ \t\u3000\xa0]+")


def strip_mtext(raw: str) -> str:
    r"""Drop MTEXT inline formatting: ``\A1;``, ``{\W0.7;…}``, ``\S^P;`` stacks, ``\P`` breaks.

    Stacks keep both parts as ``a/b``; a ``^`` stack with one empty part is a super- or
    subscript and joins (``DJ{\S^P;}07`` → ``DJP07``). Unknown escapes keep their
    character so nothing visible disappears silently.
    """

    text = str(raw or "")
    out: list[str] = []
    index = 0
    size = len(text)
    while index < size:
        char = text[index]
        if char in "{}":
            index += 1
            continue
        if char != "\\" or index + 1 >= size:
            out.append(char)
            index += 1
            continue
        code = text[index + 1]
        if code in "\\{}":
            out.append(code)
            index += 2
        elif code in "PpNnX" and not (code == "p" and _has_param(text, index + 2)):
            out.append("\n")
            index += 2
        elif code == "~":
            out.append(" ")
            index += 2
        elif code in _MTEXT_TOGGLES:
            index += 2
        elif code in _MTEXT_PARAM_CODES:
            end = text.find(";", index + 2)
            index = size if end < 0 else end + 1
        elif code == "S":
            end = text.find(";", index + 2)
            body = text[index + 2:] if end < 0 else text[index + 2:end]
            index = size if end < 0 else end + 1
            out.append(_stack_text(body))
        elif code in "Uu" and text[index + 2:index + 3] == "+":
            digits = text[index + 3:index + 7]
            try:
                out.append(chr(int(digits, 16)))
                index += 7
            except ValueError:
                out.append(code)
                index += 2
        elif code in "Mm" and text[index + 2:index + 3] == "+":
            decoded = _mtext_multibyte(text[index + 3:index + 8])
            if decoded is None:
                out.append(code)
                index += 2
            else:
                out.append(decoded)
                index += 8
        else:
            out.append(code)
            index += 2
    return "".join(out)


def _has_param(text: str, start: int) -> bool:
    end = text.find(";", start)
    return end > start and all(ch not in "\\{}" for ch in text[start:end]) and end - start <= 40


def _stack_text(body: str) -> str:
    for separator in ("^", "/", "#"):
        if separator in body:
            top, bottom = (part.strip() for part in body.split(separator, 1))
            if separator == "^" and not (top and bottom):
                return top + bottom
            return f"{top}/{bottom}"
    return body


def _mtext_multibyte(token: str) -> str | None:
    if len(token) != 5 or token[0] not in _MTEXT_CODEPAGES:
        return None
    try:
        return bytes.fromhex(token[1:]).decode(_MTEXT_CODEPAGES[token[0]])
    except (ValueError, UnicodeDecodeError):
        return None


def fold_text(text: str) -> str:
    """NFKC, dash and tilde variants to ASCII, digit×digit to ``x``, spaces collapsed per line."""

    value = unicodedata.normalize("NFKC", str(text or "")).translate(_DASHES).translate(_TILDES)
    value = _DIGIT_TIMES_RE.sub("x", value)
    lines = [_SPACES_RE.sub(" ", line).strip() for line in value.split("\n")]
    return "\n".join(line for line in lines if line)


def normalize_text(raw: str, *, mtext: bool = False) -> NormalizedText:
    """Text for matching, with every non-plain glyph recorded in ``symbols``.

    Order: MTEXT codes (only when ``mtext``), then glyph codes, then :func:`fold_text`.
    Rebar-grade glyphs end up as ``%%13N`` in ``value``; ``%%c`` becomes ``Φ``;
    ``%%d``/``%%p``/``%%%`` become ``°``/``±``/``%``; super/subscript switches
    (``%%140``–``%%143``) are dropped; other ``%%NNN`` codes stay verbatim and are
    flagged ``unrecognised_symbol``.
    """

    source = str(raw or "")
    flags: set[str] = set()
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    if mtext:
        stripped = strip_mtext(text)
        if stripped != text:
            flags.add("mtext_codes_stripped")
        text = stripped
    symbols: list[TextSymbol] = []
    out: list[str] = []
    index = 0
    size = len(text)
    while index < size:
        char = text[index]
        if char == "%" and text.startswith("%%", index):
            match = _PERCENT_RE.match(text, index)
            if match is not None:
                out.append(_percent_token(match.group(1), match.group(0), symbols, flags))
                index = match.end()
                continue
        point = ord(char)
        if 0x80 <= point <= 0x9F:
            out.append(_code_token(point, char, "control_char", symbols, flags))
        elif 0xE530 <= point <= 0xE539:
            out.append(_code_token(130 + point - 0xE530, char, "private_use", symbols, flags))
        elif 0xE000 <= point <= 0xF8FF or point == 0xFFFD:
            symbols.append(TextSymbol(token=char, code=None, source="unrecognised", raw=char))
            flags.add("unrecognised_symbol")
            out.append(char)
        elif point < 0x20 and char not in "\t\n":
            flags.add("control_chars_removed")
        else:
            out.append(char)
        index += 1
    return NormalizedText(
        raw=source,
        value=fold_text("".join(out)),
        symbols=tuple(symbols),
        flags=tuple(sorted(flags)),
    )


def _percent_token(body: str, raw: str, symbols: list[TextSymbol], flags: set[str]) -> str:
    lowered = body.lower()
    if lowered == "c":
        symbols.append(TextSymbol(token="Φ", code=None, source="diameter_code", raw=raw))
        return "Φ"
    if lowered == "d":
        return "°"
    if lowered == "p":
        return "±"
    if body == "%":
        return "%"
    if lowered in "uo":
        flags.add("script_codes_removed")
        return ""
    code = int(body)
    if code < 128:
        return chr(code) if code >= 32 else ""
    return _code_token(code, raw, "percent_code", symbols, flags)


def _code_token(code: int, raw: str, source: str, symbols: list[TextSymbol], flags: set[str]) -> str:
    if source == "control_char":
        flags.add("control_char_symbol")
    elif source == "private_use":
        flags.add("private_use_symbol")
    if code in _SCRIPT_CODES:
        flags.add("script_codes_removed")
        return ""
    token = f"%%{code}"
    symbols.append(TextSymbol(token=token, code=code, source=source, raw=raw))
    if code not in REBAR_SYMBOL_CODES:
        flags.add("unrecognised_symbol")
    return token


# --------------------------------------------------------------------------- boxes


def box_of(raw: Any) -> Box | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(item) for item in raw)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (x0, y0, x1, y1)):
        return None
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def box_union(boxes: Iterable[Box | None]) -> Box | None:
    found: Box | None = None
    for box in boxes:
        if box is None:
            continue
        found = box if found is None else (
            min(found[0], box[0]), min(found[1], box[1]),
            max(found[2], box[2]), max(found[3], box[3]),
        )
    return found


def box_center(box: Box) -> Point:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def box_size(box: Box) -> tuple[float, float]:
    return (box[2] - box[0], box[3] - box[1])


def pad_box(box: Box, pad: float) -> Box:
    return (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)


def box_gap(a: Box, b: Box) -> float:
    """Euclidean gap between two boxes; 0 when they touch or overlap."""

    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def boxes_intersect(a: Box, b: Box, tol: float = 0.0) -> bool:
    return a[0] <= b[2] + tol and b[0] <= a[2] + tol and a[1] <= b[3] + tol and b[1] <= a[3] + tol


def box_contains(outer: Box, inner: Box, tol: float = 0.0) -> bool:
    return (
        inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol
        and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol
    )


def point_in_box(point: Point, box: Box, tol: float = 0.0) -> bool:
    return box[0] - tol <= point[0] <= box[2] + tol and box[1] - tol <= point[1] <= box[3] + tol


# --------------------------------------------------------------------------- spatial index


class GridIndex:
    """Uniform-grid index over boxes; very large boxes are scanned linearly."""

    __slots__ = ("cell", "_boxes", "_cells", "_large")

    def __init__(self, boxes: Sequence[Box], cell: float | None = None) -> None:
        self._boxes = tuple(boxes)
        if cell is None:
            spans = sorted(max(b[2] - b[0], b[3] - b[1]) for b in self._boxes) if self._boxes else [1.0]
            cell = max(spans[len(spans) // 2] * 4.0, 1.0)
        self.cell = float(cell)
        self._cells: dict[tuple[int, int], list[int]] = {}
        large: list[int] = []
        for position, box in enumerate(self._boxes):
            ix0, iy0, ix1, iy1 = self._span(box)
            if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > 64:
                large.append(position)
                continue
            for ix in range(ix0, ix1 + 1):
                for iy in range(iy0, iy1 + 1):
                    self._cells.setdefault((ix, iy), []).append(position)
        self._large = tuple(large)

    def __len__(self) -> int:
        return len(self._boxes)

    def _span(self, box: Box) -> tuple[int, int, int, int]:
        cell = self.cell
        return (
            math.floor(box[0] / cell), math.floor(box[1] / cell),
            math.floor(box[2] / cell), math.floor(box[3] / cell),
        )

    def query(self, box: Box, tol: float = 0.0) -> list[int]:
        """Positions of boxes intersecting ``box`` (grown by ``tol``), ascending."""

        probe = pad_box(box, tol) if tol else box
        ix0, iy0, ix1, iy1 = self._span(probe)
        found: set[int] = set()
        if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > 4 * len(self._cells) + 64:
            candidates: Iterable[int] = range(len(self._boxes))
        else:
            seen: set[int] = set()
            for ix in range(ix0, ix1 + 1):
                for iy in range(iy0, iy1 + 1):
                    seen.update(self._cells.get((ix, iy), ()))
            seen.update(self._large)
            candidates = seen
        for position in candidates:
            if boxes_intersect(self._boxes[position], probe):
                found.add(position)
        return sorted(found)

    def nearest(self, point: Point, radius: float, limit: int | None = None) -> list[tuple[float, int]]:
        """``(gap, position)`` pairs within ``radius`` of ``point``, nearest first."""

        probe = (point[0], point[1], point[0], point[1])
        pairs = sorted(
            (box_gap(self._boxes[position], probe), position)
            for position in self.query(probe, radius)
        )
        pairs = [pair for pair in pairs if pair[0] <= radius]
        return pairs if limit is None else pairs[:limit]


# --------------------------------------------------------------------------- layer roles

# PKPM layer names as role priors. Every reader re-checks geometry; a project with
# other names supplies ``layer_roles`` on its dialect pack instead of editing this.
DEFAULT_LAYER_ROLES: Mapping[str, str] = MappingProxyType({
    "AXIS": "axis",
    "S_AXIS": "axis",
    "AXIS-DIM": "axis_annotation",
    "AXIS-NUM": "axis_annotation",
    "AXIS-TEXT": "axis_annotation",
    "AXIS_TEXT": "axis_annotation",
    "轴线__尺寸数字": "axis_annotation",
    "结-轴线-尺寸": "axis_annotation",
    "COLU": "column",
    "COLUMN": "column",
    "COLU-TEXT": "column_text",
    "COLU-DIM": "column_dimension",
    "COLU-HATCH": "column_hatch",
    "COLU-DE": "column_detail",
    "COLU-DE-DIM": "column_detail_dimension",
    "COLU-YW": "column_side_bar",
    "WCOL": "wall_column",
    "WCOL-TEXT": "wall_column_text",
    "WCOL-DASH": "wall_column",
    "WCOL-HATCH": "wall_column",
    "WCOL-DE-DIM": "wall_column_detail_dimension",
    "BEAM": "beam",
    "BEAM-DASH": "beam_hidden",
    "S_BEAMDASH": "beam_hidden",
    "梁虚线": "beam_hidden",
    "WALL": "wall",
    "WALL-TEXT": "wall_text",
    "HOLE": "hole",
    "STAIR": "stair",
    "S_STAIR": "stair",
    "E_STAIR": "stair",
    "S_E_STAIR": "stair",
    "楼板正筋钢筋": "slab_bottom_bar",
    "楼板正筋文字": "slab_bottom_bar_text",
    "楼板负筋钢筋": "slab_top_bar",
    "楼板负筋文字": "slab_top_bar_text",
    "楼板负筋标注": "slab_top_bar_dimension",
    "板底钢筋标注": "slab_bottom_bar_text",
    "TAB": "table",
    "S_PCOLUMTABLE": "table",
    "TAB-TEXT": "table_text",
    "表格文字": "table_text",
    "SM": "note",
    "设计说明": "note",
    "设计说明正文": "note",
    "正文": "note",
    "说明修改": "note",
    "图名底线": "title_underline",
    "图框": "frame",
    "图签": "frame",
    "PUB_TITLE": "frame",
    "_TSZ_PLOT_MARK": "frame",
    "图框外框__细线": "frame",
    "DIM": "dimension",
    "PUB_DIM": "dimension",
    "尺寸标注": "dimension",
    "尺寸线": "dimension",
    "水平标注": "dimension",
    "DIM_ELEV": "elevation_mark",
    "标高字符": "elevation_mark",
    "立面标高": "elevation_mark",
    "BASE-FB": "raft",
    "BASE-FB-JZ": "raft_text",
    "BASE-*": "foundation",
    "BEAM-*": "beam_annotation",
    "REIN*": "rebar",
})


LAYER_ROLES_DIALECT = "dialect_pack"
LAYER_ROLES_DEFAULT = "pkpm_default"
LAYER_ROLES_DEFAULT_AFTER_ERROR = "pkpm_default_after_error"


def layer_role_source() -> tuple[Mapping[str, str], str]:
    """The active role priors and where they came from.

    The source is ``dialect_pack`` when the pack defines ``layer_roles``,
    ``pkpm_default`` when it does not, and ``pkpm_default_after_error`` when reading
    the pack raised. :func:`load_sheet` records the last two as sheet flags
    ``layer_roles_<source>``.
    """

    try:
        from cdm_ir.dialects import get_dialect_pack

        table = getattr(get_dialect_pack(), "layer_roles", None)
    except Exception:
        return DEFAULT_LAYER_ROLES, LAYER_ROLES_DEFAULT_AFTER_ERROR
    if isinstance(table, Mapping) and table:
        return MappingProxyType({str(k).upper(): str(v) for k, v in table.items()}), LAYER_ROLES_DIALECT
    return DEFAULT_LAYER_ROLES, LAYER_ROLES_DEFAULT


def layer_role_table() -> Mapping[str, str]:
    """Active role priors: the dialect pack's ``layer_roles`` when it has one, else the PKPM table."""

    return layer_role_source()[0]


def layer_role(layer: str, table: Mapping[str, str] | None = None) -> str | None:
    """Exact (case-insensitive) match first, then the longest ``PREFIX*`` entry."""

    roles = DEFAULT_LAYER_ROLES if table is None else table
    name = str(layer or "").strip().upper()
    if not name:
        return None
    exact = roles.get(name)
    if exact is not None:
        return exact
    best: tuple[int, str] | None = None
    for key, role in roles.items():
        if key.endswith("*") and name.startswith(key[:-1]):
            if best is None or len(key) > best[0]:
                best = (len(key), role)
    return best[1] if best else None


# --------------------------------------------------------------------------- entities


@dataclass(frozen=True, slots=True)
class TextInfo:
    """A text entity's content and placement.

    ``raw`` is presenter-view's content verbatim (cite this). ``value`` is the
    normalised text (match this). ``center``/``box`` come from the insertion anchor
    with alignment and rotation applied and an estimated width, so they are better
    for geometry than the entity ``bbox`` (which presenter-view anchors at the
    insertion point regardless of alignment).
    """

    raw: str
    value: str
    symbols: tuple[TextSymbol, ...]
    flags: tuple[str, ...]
    height: float
    rotation_deg: float
    origin: Point
    horiz: int
    vert: int
    width_factor: float
    center: Point
    box: Box
    markup: str | None = None
    written: str | None = None

    @property
    def spec(self) -> tuple[str, str]:
        """``(raw, value)`` to read a rebar spec from: the DWG's own string (``written``) where
        presenter-view's content drew its grade code as a plain ``φ``, else ``raw`` / ``value``."""

        if self.written is None:
            return self.raw, self.value
        return self.written, normalize_text(self.written).value

    @property
    def direction(self) -> Point:
        angle = math.radians(self.rotation_deg)
        return (math.cos(angle), math.sin(angle))


@dataclass(frozen=True, slots=True)
class DimensionInfo:
    subtype: str
    measurement: float | None
    text: str
    def_point: Point | None
    ext_point1: Point | None
    ext_point2: Point | None


@dataclass(frozen=True, slots=True)
class Entity:
    """One presenter-view row. ``owner_handle`` is the top-level handle to cite."""

    index: int
    handle: str
    occurrence_id: str
    dxf: str
    kind: str
    layer: str
    role: str | None
    bbox: Box
    nested: bool
    owner_handle: str
    points: tuple[Point, ...] = ()
    closed: bool = False
    bulges: tuple[float, ...] = ()
    radius: float | None = None
    text: TextInfo | None = None
    block_name: str | None = None
    line_kind: str | None = None
    dimension: DimensionInfo | None = None

    @property
    def center(self) -> Point:
        if self.text is not None:
            return self.text.center
        if self.kind in {"circle", "arc"} and self.points:
            return self.points[0]
        return box_center(self.bbox)

    @property
    def is_text(self) -> bool:
        return self.text is not None

    @property
    def width(self) -> float:
        return self.bbox[2] - self.bbox[0]

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]

    def segments(self, *, include_bulged: bool = False) -> list[tuple[Point, Point]]:
        """Straight pieces of a LINE or polyline (closing edge included when closed)."""

        if self.kind == "segment" and len(self.points) == 2:
            return [(self.points[0], self.points[1])]
        if self.kind != "polyline" or len(self.points) < 2:
            return []
        pts = list(self.points)
        if self.closed and pts[0] != pts[-1]:
            pts.append(pts[0])
        found: list[tuple[Point, Point]] = []
        for position, (start, end) in enumerate(zip(pts, pts[1:])):
            bulge = self.bulges[position] if position < len(self.bulges) else 0.0
            if abs(bulge) > 1e-9 and not include_bulged:
                continue
            if start != end:
                found.append((start, end))
        return found


def _point(raw: Any) -> Point | None:
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return None
    try:
        x, y = float(raw[0]), float(raw[1])
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    return (x, y)


def _label(row: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for op in row.get("draw_ops") or ():
        if isinstance(op, Mapping) and op.get("op") == "label" and isinstance(op.get("label"), Mapping):
            return op["label"]
    return None


def _owner_handle(row: Mapping[str, Any], handle: str) -> str:
    attrib = row.get("attrib")
    if isinstance(attrib, Mapping) and attrib.get("owner_handle"):
        owner = handle_key(attrib.get("owner_handle"))
        if owner:
            return owner
    occurrence = str(row.get("occurrence_id") or "")
    parts = occurrence.split(":", 1)[-1].split("/")
    if row.get("nested") and len(parts) >= 3:
        return handle_key(parts[1]) or handle
    return handle


def _glyph_advance(char: str) -> float:
    return 1.0 if unicodedata.east_asian_width(char) in {"W", "F"} else 0.6


def _text_info(row: Mapping[str, Any], dxf: str) -> TextInfo | None:
    text = row.get("text") if isinstance(row.get("text"), Mapping) else {}
    raw = str(text.get("content") or "")
    label = _label(row) or {}
    markup = str(label.get("text") or "") if dxf == "MTEXT" else ""
    source = markup if markup and markup != raw else raw
    written = str(label.get("text") or "").strip() if dxf != "MTEXT" else ""
    norm = normalize_text(source, mtext=dxf == "MTEXT")
    if not norm.value.strip():
        return None
    try:
        height = float(label.get("height") or text.get("height") or 0.0)
    except (TypeError, ValueError):
        height = 0.0
    if height <= 1e-6:
        return None
    origin = _point(label.get("origin")) or _point(text.get("insertion"))
    if origin is None:
        bbox = box_of(row.get("bbox"))
        if bbox is None:
            return None
        origin = (bbox[0], bbox[1])
    flags = norm.flags
    from_text = label.get("rotation") is None
    try:
        rotation = float((text.get("rotation_deg") if from_text else label.get("rotation")) or 0.0)
    except (TypeError, ValueError):
        rotation = 0.0
    if not math.isfinite(rotation):
        rotation = 0.0
    # presenter-view's text.rotation_deg holds radians (it is radians(label.rotation) wherever both exist)
    if from_text and rotation and abs(rotation) <= 2.0 * math.pi + 1e-9:
        rotation = math.degrees(rotation)
        flags = tuple(sorted({*flags, "rotation_in_radians"}))
    rotation_deg = rotation % 360.0
    horiz = int(label.get("horiz") or 0)
    vert = int(label.get("vert") or 0)
    try:
        width_factor = float(label.get("width_factor") or 1.0) or 1.0
    except (TypeError, ValueError):
        width_factor = 1.0
    lines = norm.value.split("\n")
    width = max(sum(_glyph_advance(ch) for ch in line) for line in lines) * height * width_factor
    spacing = float(label.get("line_spacing") or height * 5.0 / 3.0)
    box_h = height + spacing * (len(lines) - 1)
    width = max(width, height * 0.6)
    x0 = -width / 2.0 if horiz == 1 else (-width if horiz == 2 else 0.0)
    if vert == 3:
        y0 = -box_h
    elif vert == 2:
        y0 = -box_h / 2.0
    else:
        y0 = 0.0
    corners = ((x0, y0), (x0 + width, y0), (x0 + width, y0 + box_h), (x0, y0 + box_h))
    angle = math.radians(rotation_deg)
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    xs = [origin[0] + x * cos_a - y * sin_a for x, y in corners]
    ys = [origin[1] + x * sin_a + y * cos_a for x, y in corners]
    cx, cy = x0 + width / 2.0, y0 + box_h / 2.0
    center = (origin[0] + cx * cos_a - cy * sin_a, origin[1] + cx * sin_a + cy * cos_a)
    return TextInfo(
        raw=raw,
        value=norm.value,
        symbols=norm.symbols,
        flags=flags,
        height=height,
        rotation_deg=rotation_deg,
        origin=origin,
        horiz=horiz,
        vert=vert,
        width_factor=width_factor,
        center=center,
        box=(min(xs), min(ys), max(xs), max(ys)),
        markup=markup if markup and markup != raw else None,
        written=written if written != raw.strip() and _GRADE_CODE_RE.search(written) else None,
    )


def _dimension_info(raw: Any) -> DimensionInfo | None:
    if not isinstance(raw, Mapping):
        return None
    points = raw.get("definition_points") if isinstance(raw.get("definition_points"), Mapping) else {}
    try:
        measurement = float(raw["measurement"]) if raw.get("measurement") is not None else None
    except (TypeError, ValueError):
        measurement = None
    return DimensionInfo(
        subtype=str(raw.get("subtype") or ""),
        measurement=measurement,
        text=str(raw.get("dimension_text") or ""),
        def_point=_point(points.get("def_pt")),
        ext_point1=_point(points.get("xline1_pt")),
        ext_point2=_point(points.get("xline2_pt")),
    )


def entity_from_row(
    row: Mapping[str, Any],
    index: int,
    roles: Mapping[str, str] | None = None,
) -> Entity | None:
    """Build one :class:`Entity`; None for rows without a box or with empty text."""

    bbox = box_of(row.get("bbox"))
    handle = handle_key(row.get("handle"))
    if bbox is None or not handle:
        return None
    dxf = str(row.get("dxf") or "").upper()
    kind = str(row.get("graphic_kind") or "").lower() or "other"
    if dxf.startswith("DIMENSION"):
        kind = "dimension"
    layer = str(row.get("layer_name") or "")
    geometry = row.get("geometry") if isinstance(row.get("geometry"), Mapping) else {}
    points: tuple[Point, ...] = ()
    closed = False
    bulges: tuple[float, ...] = ()
    radius: float | None = None
    text: TextInfo | None = None
    if kind == "text":
        text = _text_info(row, dxf)
        if text is None:
            return None
    elif dxf == "LINE":
        start, end = _point(geometry.get("start")), _point(geometry.get("end"))
        if start is not None and end is not None:
            points = (start, end)
    elif kind == "polyline":
        points = tuple(p for p in (_point(item) for item in geometry.get("points") or ()) if p is not None)
        closed = bool(geometry.get("closed"))
        try:
            bulges = tuple(float(item or 0.0) for item in geometry.get("bulges") or ())
        except (TypeError, ValueError):
            bulges = ()
    elif kind in {"circle", "arc"}:
        center = _point(geometry.get("center"))
        if center is not None:
            points = (center,)
        try:
            radius = float(geometry.get("radius")) if geometry.get("radius") is not None else None
        except (TypeError, ValueError):
            radius = None
    linetype = row.get("linetype_resolved") if isinstance(row.get("linetype_resolved"), Mapping) else {}
    return Entity(
        index=index,
        handle=handle,
        occurrence_id=str(row.get("occurrence_id") or ""),
        dxf=dxf,
        kind=kind,
        layer=layer,
        role=layer_role(layer, roles),
        bbox=bbox,
        nested=bool(row.get("nested")),
        owner_handle=_owner_handle(row, handle),
        points=points,
        closed=closed,
        bulges=bulges,
        radius=radius,
        text=text,
        block_name=str(row["block_name"]) if row.get("block_name") else None,
        line_kind=str(linetype.get("line_kind")) if linetype.get("line_kind") else None,
        dimension=_dimension_info(row.get("dimension")) if kind == "dimension" else None,
    )


# --------------------------------------------------------------------------- sheet


@dataclass(frozen=True, slots=True, eq=False, weakref_slot=True)
class Sheet:
    """All entities of one sheet plus its frame analysis.

    ``drawing_area`` is the frame interior without the title-block strip and the
    binding margin; ``title_block`` is that strip. ``paper_scale`` is drawing units
    per paper millimetre (1.0 when the frame is drawn at paper size in mm) and only
    scales geometric tolerances; it is not the drawing scale. ``flags`` records how
    the sheet was read (e.g. ``layer_roles_pkpm_default``).

    Results derived from a sheet (its split, the views' unit factors) are cached on
    the sheet itself, so they live exactly as long as it does.
    """

    drawing_id: str
    formal_number: str
    title: str
    frame_bbox: Box | None
    drawing_area: Box | None
    title_block: Box | None
    paper_scale: float
    entities: tuple[Entity, ...]
    source_revision: str
    layer_roles: Mapping[str, str]
    skipped: Mapping[str, int]
    handle_index: Mapping[str, tuple[int, ...]] = field(repr=False)
    grid: GridIndex = field(repr=False, compare=False)
    context: Mapping[str, Any] = field(repr=False, default_factory=lambda: MappingProxyType({}))
    flags: tuple[str, ...] = ()
    _derived: dict[Hashable, Any] = field(default_factory=dict, init=False, repr=False, compare=False)

    def find(self, handle: Any) -> tuple[Entity, ...]:
        """Every row with this handle, or nested in an INSERT with this handle."""

        key = handle_key(handle)
        return tuple(self.entities[i] for i in self.handle_index.get(key, ()))

    def entity(self, handle: Any) -> Entity | None:
        """The top-level row with this handle (nested definition rows are skipped)."""

        for item in self.find(handle):
            if item.handle == handle_key(handle) and not item.nested:
                return item
        return None

    def query(
        self,
        box: Box,
        *,
        tol: float = 0.0,
        predicate: Callable[[Entity], bool] | None = None,
    ) -> list[Entity]:
        found = (self.entities[i] for i in self.grid.query(box, tol))
        return [item for item in found if predicate is None or predicate(item)]

    def texts(self) -> Iterator[Entity]:
        return (item for item in self.entities if item.text is not None)

    def in_drawing_area(self, entity: Entity, tol: float = 0.0) -> bool:
        if self.drawing_area is None:
            return True
        return box_contains(self.drawing_area, entity.bbox, tol + 1e-6)


def build_sheet(
    drawing_id: str,
    rows: Iterable[Mapping[str, Any]],
    *,
    index: Mapping[str, Any] | None = None,
    formal_number: str = "",
    title: str = "",
    layer_roles: Mapping[str, str] | None = None,
    context: Mapping[str, Any] | None = None,
    flags: Iterable[str] = (),
) -> Sheet:
    """Pure constructor from presenter-view rows (``index`` is the sheet's ``index.json``)."""

    roles = layer_roles if layer_roles is not None else layer_role_table()
    entities: list[Entity] = []
    skipped: dict[str, int] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        item = entity_from_row(row, len(entities), roles)
        if item is None:
            reason = "empty_text" if row.get("graphic_kind") == "text" else "no_geometry"
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        entities.append(item)
    meta = index if isinstance(index, Mapping) else {}
    frame = box_of(meta.get("frame_bbox")) or box_of(meta.get("view_bbox"))
    handles: dict[str, list[int]] = {}
    for item in entities:
        handles.setdefault(item.handle, []).append(item.index)
        if item.owner_handle != item.handle:
            handles.setdefault(item.owner_handle, []).append(item.index)
    paper_scale = _paper_scale(frame)
    drawing_area, title_block = _frame_layout(entities, frame, paper_scale)
    return Sheet(
        drawing_id=str(drawing_id or meta.get("drawing_number") or "").strip(),
        formal_number=str(formal_number or ""),
        title=str(title or ""),
        frame_bbox=frame,
        drawing_area=drawing_area,
        title_block=title_block,
        paper_scale=paper_scale,
        entities=tuple(entities),
        source_revision=str(meta.get("artifact_fingerprint") or ""),
        layer_roles=MappingProxyType(dict(roles)),
        skipped=MappingProxyType(skipped),
        handle_index=MappingProxyType({key: tuple(value) for key, value in handles.items()}),
        grid=GridIndex([item.bbox for item in entities], cell=max(25.0 * paper_scale, 1e-6)),
        context=MappingProxyType(dict(context or {})),
        flags=tuple(dict.fromkeys(str(flag) for flag in flags)),
    )


_PAPER_SHORT_SIDES_MM = (841.0, 594.0, 420.0, 297.0, 210.0)


def _paper_scale(frame: Box | None) -> float:
    """Drawing units per paper mm, from the frame matching an ISO short side; 1.0 otherwise."""

    if frame is None:
        return 1.0
    short = min(frame[2] - frame[0], frame[3] - frame[1])
    if short <= 0:
        return 1.0
    for side in _PAPER_SHORT_SIDES_MM:
        ratio = short / side
        for nice in (1.0, 10.0, 20.0, 25.0, 50.0, 100.0, 200.0, 500.0, 1000.0):
            if abs(ratio - nice) <= 0.01 * nice:
                return nice
    return 1.0


def _frame_layout(
    entities: Sequence[Entity],
    frame: Box | None,
    paper_scale: float,
) -> tuple[Box | None, Box | None]:
    """Drawing area and title-block strip from full-length frame lines near the edges.

    A frame border or title-block divider covers (almost) the whole frame height or
    width, often as a stack of rectangles sharing one edge. Plan content can do the
    same along an axis row (axis + dimension + beam lines), so only frame-role
    layers are considered when the sheet has any.
    """

    if frame is None:
        return None, None
    width, height = frame[2] - frame[0], frame[3] - frame[1]
    if width <= 0 or height <= 0:
        return frame, None
    tol = 0.5 * paper_scale
    band_x, band_y = 0.2 * width, 0.2 * height
    frame_roles = any(item.role == "frame" for item in entities)
    vertical_pieces: list[tuple[float, float, float]] = []
    horizontal_pieces: list[tuple[float, float, float]] = []
    for item in entities:
        if item.nested or item.kind not in {"segment", "polyline"}:
            continue
        if frame_roles and item.role != "frame":
            continue
        b = item.bbox
        near_x = b[0] <= frame[0] + band_x or b[2] >= frame[2] - band_x
        near_y = b[1] <= frame[1] + band_y or b[3] >= frame[3] - band_y
        if not (near_x or near_y):
            continue
        for start, end in item.segments():
            if abs(start[0] - end[0]) <= tol and abs(start[1] - end[1]) > tol:
                vertical_pieces.append(
                    ((start[0] + end[0]) / 2.0, min(start[1], end[1]), max(start[1], end[1]))
                )
            elif abs(start[1] - end[1]) <= tol and abs(start[0] - end[0]) > tol:
                horizontal_pieces.append(
                    ((start[1] + end[1]) / 2.0, min(start[0], end[0]), max(start[0], end[0]))
                )
    verticals = _covered_lines(vertical_pieces, 0.85 * height, tol)
    horizontals = _covered_lines(horizontal_pieces, 0.85 * width, tol)
    left = [x for x in verticals if x <= frame[0] + band_x]
    right = [x for x in verticals if x >= frame[2] - band_x]
    bottom = [y for y in horizontals if y <= frame[1] + band_y]
    top = [y for y in horizontals if y >= frame[3] - band_y]
    area = (
        max(left) if left else frame[0],
        max(bottom) if bottom else frame[1],
        min(right) if right else frame[2],
        min(top) if top else frame[3],
    )
    strips: list[tuple[float, Box]] = []
    if len(right) >= 2 and max(right) - min(right) > tol:
        strips.append((max(right) - min(right), (min(right), area[1], max(right), area[3])))
    if len(left) >= 2 and max(left) - min(left) > tol:
        strips.append((max(left) - min(left), (min(left), area[1], max(left), area[3])))
    if len(bottom) >= 2 and max(bottom) - min(bottom) > tol:
        strips.append((max(bottom) - min(bottom), (area[0], min(bottom), area[2], max(bottom))))
    if len(top) >= 2 and max(top) - min(top) > tol:
        strips.append((max(top) - min(top), (area[0], min(top), area[2], max(top))))
    title_block = max(strips)[1] if strips else None
    return area, title_block


def _covered_lines(
    pieces: Sequence[tuple[float, float, float]],
    min_cover: float,
    tol: float,
) -> list[float]:
    """Coordinates whose collinear pieces together cover at least ``min_cover``.

    ``pieces`` are ``(coordinate, start, end)``; pieces within ``tol`` of each other
    across the coordinate count as one line, and overlaps are counted once.
    """

    found: list[float] = []
    ordered = sorted(pieces)
    group: list[tuple[float, float, float]] = []
    for piece in [*ordered, None]:
        if piece is not None and (not group or piece[0] - group[-1][0] <= tol):
            group.append(piece)
            continue
        if group:
            spans = sorted(group, key=lambda item: item[1])
            covered = 0.0
            low, high = spans[0][1], spans[0][2]
            for _, start, end in spans[1:]:
                if start <= high:
                    high = max(high, end)
                else:
                    covered += high - low
                    low, high = start, end
            covered += high - low
            if covered >= min_cover:
                found.append(sum(item[0] for item in group) / len(group))
        group = [piece] if piece is not None else []
    return found


# --------------------------------------------------------------------------- loading


class SheetSource(Protocol):
    """What :func:`load_sheet` needs from a port; ``cdm_ir.capabilities.sheet_entities`` provides it.

    ``drawing_ids`` is only needed by ``scale.project_unit_factor``.
    """

    def drawing_ids(self) -> tuple[str, ...]: ...

    def resolve_drawing_id(self, token: str) -> str | None: ...

    def drawing_info(self, drawing_id: str) -> Mapping[str, Any] | None: ...

    def sheet_index(self, drawing_id: str) -> Mapping[str, Any] | None: ...

    def iter_entity_rows(self, drawing_id: str) -> Iterator[Mapping[str, Any]]: ...

    def sheet_context(self, drawing_id: str) -> Mapping[str, Any] | None: ...

    def cache_token(self, drawing_id: str) -> Hashable | None: ...


class SheetNotFound(LookupError):
    """The port does not know the drawing, or its presenter-view files are missing."""


class SheetCorrupt(SheetNotFound):
    """The port found the sheet but could not read all of it (truncated or malformed rows, an unreadable index)."""


_SHEET_CACHE: OrderedDict[Hashable, Sheet] = OrderedDict()
_LIVE_SHEETS: "weakref.WeakValueDictionary[Hashable, Sheet]" = weakref.WeakValueDictionary()
_CACHE_LOCK = threading.Lock()
_CLEAR_HOOKS: list[Callable[[], None]] = []


def load_sheet(port: SheetSource, drawing_id: str) -> Sheet:
    """Load one sheet through ``port``, cached by the port's ``cache_token`` (file identity and stamp).

    ``drawing_id`` may be an internal id (``57C41``) or a formal number (``08/33``).
    Raises :class:`SheetNotFound` when the port cannot resolve or read the sheet, and
    :class:`SheetCorrupt` (a ``SheetNotFound``) when the port reports unreadable or
    missing rows or an ``index.json`` that exists but cannot be read (a missing index
    is allowed); a partial sheet is never returned or cached. At most
    ``SHEET_CACHE_LIMIT`` sheets are kept alive by the cache; a sheet someone else
    still holds is returned again for the same token instead of being rebuilt.
    """

    resolved = port.resolve_drawing_id(str(drawing_id or ""))
    if not resolved:
        raise SheetNotFound(f"unknown drawing {drawing_id!r}")
    token = port.cache_token(resolved)
    if token is None:
        raise SheetNotFound(f"presenter-view sheet {resolved!r} is missing")
    roles, role_source = layer_role_source()
    key = (token, READER_VERSION, tuple(sorted(roles.items())))
    with _CACHE_LOCK:
        cached = _SHEET_CACHE.get(key) or _LIVE_SHEETS.get(key)
        if cached is not None:
            _remember_sheet(key, cached)
            return cached
    info = port.drawing_info(resolved) or {}
    try:
        index = port.sheet_index(resolved)
    except (OSError, ValueError) as exc:
        raise SheetCorrupt(f"presenter-view sheet {resolved!r} has an unreadable index: {exc}") from exc
    sheet = build_sheet(
        resolved,
        _port_rows(port, resolved),
        index=index or {},
        formal_number=str(info.get("number") or ""),
        title=str(info.get("title") or ""),
        layer_roles=roles,
        context=port.sheet_context(resolved) or {},
        flags=() if role_source == LAYER_ROLES_DIALECT else (f"layer_roles_{role_source}",),
    )
    if not sheet.entities:
        raise SheetNotFound(f"presenter-view sheet {resolved!r} has no readable entities")
    with _CACHE_LOCK:
        sheet = _SHEET_CACHE.get(key) or _LIVE_SHEETS.get(key) or sheet
        _remember_sheet(key, sheet)
    return sheet


def _remember_sheet(key: Hashable, sheet: Sheet) -> None:
    _SHEET_CACHE[key] = sheet
    _SHEET_CACHE.move_to_end(key)
    _LIVE_SHEETS[key] = sheet
    while len(_SHEET_CACHE) > SHEET_CACHE_LIMIT:
        _SHEET_CACHE.popitem(last=False)


def _port_rows(port: SheetSource, drawing_id: str) -> Iterator[Mapping[str, Any]]:
    """The port's rows; a read or decode failure part-way through becomes :class:`SheetCorrupt`."""

    try:
        rows = iter(port.iter_entity_rows(drawing_id))
    except (OSError, ValueError) as exc:
        raise SheetCorrupt(f"presenter-view sheet {drawing_id!r} is unreadable: {exc}") from exc
    while True:
        try:
            row = next(rows)
        except StopIteration:
            return
        except (OSError, ValueError) as exc:
            raise SheetCorrupt(f"presenter-view sheet {drawing_id!r} is unreadable: {exc}") from exc
        yield row


def on_cache_clear(hook: Callable[[], None]) -> Callable[[], None]:
    """Register a reset for a cache derived from sheets; :func:`clear_sheet_cache` runs it."""

    with _CACHE_LOCK:
        if hook not in _CLEAR_HOOKS:
            _CLEAR_HOOKS.append(hook)
    return hook


def clear_sheet_cache() -> None:
    """Forget every cached sheet and everything derived from them (splits, unit factors, project scale), also on
    sheets someone still holds."""

    with _CACHE_LOCK:
        sheets = {id(sheet): sheet for sheet in (*_SHEET_CACHE.values(), *_LIVE_SHEETS.values())}
        _SHEET_CACHE.clear()
        _LIVE_SHEETS.clear()
        hooks = list(_CLEAR_HOOKS)
    for sheet in sheets.values():
        sheet._derived.clear()
    for hook in hooks:
        hook()


__all__ = [
    "DEFAULT_LAYER_ROLES",
    "LAYER_ROLES_DEFAULT",
    "LAYER_ROLES_DEFAULT_AFTER_ERROR",
    "LAYER_ROLES_DIALECT",
    "READER_VERSION",
    "REBAR_GRADES",
    "REBAR_SYMBOL_CODES",
    "Box",
    "DimensionInfo",
    "Entity",
    "GridIndex",
    "NormalizedText",
    "Point",
    "Sheet",
    "SheetCorrupt",
    "SheetNotFound",
    "SheetSource",
    "TextInfo",
    "TextSymbol",
    "box_center",
    "box_contains",
    "box_gap",
    "box_of",
    "box_size",
    "box_union",
    "boxes_intersect",
    "build_sheet",
    "clear_sheet_cache",
    "entity_from_row",
    "fold_text",
    "grade_fields",
    "grade_letters",
    "handle_key",
    "layer_role",
    "layer_role_source",
    "layer_role_table",
    "load_sheet",
    "normalize_text",
    "on_cache_clear",
    "pad_box",
    "point_in_box",
    "rebar_grade",
    "strip_mtext",
]
