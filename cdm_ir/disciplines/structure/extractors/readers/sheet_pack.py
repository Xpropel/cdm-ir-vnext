"""Lossless data pack of one sheet for model-assisted member reading (pilot, ``structure.sheet_members``).

``build_sheet_pack(port, drawing_id)`` turns every presenter row of one sheet into the text a model reads
(``SheetPack.lines``) and the closed alias table code checks answers against (``SheetPack.aliases``).
The pack compresses form, never content (owner, 2026-11-12): every row gets exactly one treatment, kept
in ``SheetPack.ledger`` and printed as the closing account —

* ``listed``: one line per entity or merged run (rectangles as box and size, collinear pieces of one layer
  and linetype merged, dimensions as value and both extension points);
* ``summarised``: written without losing what it says (a hatch on an outline becomes that outline's
  "filled" attribute; rebar dots of a detail as their count and relative positions; hoops and ties as
  counts and ranges; block contents once per block definition);
* ``redundant``: left out only when listed content already carries all of it (dimension tick blocks and
  dimension lines next to their listed values, axis bubbles and labels next to the axis table, frame and
  title-block rules, table rules next to the cells, texts without content);
* ``not_plotted``: ``plot_visible`` false — counted, not printed.

Nothing is dropped as irrelevant and no layer list decides anything. The reader library supplies the
structure: ``load_sheet`` (frame, title-block strip, text normalisation), ``split_sheet`` (views, excluded
frame / title-block / outside entities, axes with their labels), ``project_unit_factor`` (the scale from
the view's own ``1:N`` text checked against its axis dimensions) and ``read_tables`` (ruled tables cut
into cells). The only layer knowledge is the reader's role priors (``layer_role_table``) to tell wall
lines, rebar and dimension graphics apart. Raw rows add linetypes, plot visibility, bulge arcs and the
label text of ``TEXT`` rows (presenter ``text.content`` spells rebar-grade glyphs ``φ``); the source
records add hatch pattern names and insert transforms (``SourcePayloads``). Entity colours are not in the
parsed outputs, so the pack cannot carry them.

Coordinates are real millimetres (drawing units × the plan's proven factor), rounded, with the origin at
the frame's lower-left corner; x right, y up. Aliases are stable for one pack (fixed geometric order):
``T`` text, ``O`` closed outline or circle, ``H`` hatch, ``K`` rectangle of four loose lines, ``S`` line
run, ``P`` open polyline, ``U`` arc, ``L`` leader, ``W`` merged wall line, ``M`` native dimension,
``I`` block insert, ``G<t>-<r>-<c>`` table cell. No alias is a hexadecimal word, so none spells a handle.
Rebar grades are written as letters: ``%%130``–``%%133`` and the PKPM bytes ``\\x82``–``\\x85`` become
A/B/C/D (HPB300/HRB335/HRB400/HRB500). Pure: no model, no network, no writes.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
import re
import statistics
import threading
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from cdm_ir.spatial.text_layout import Segment, TextBox, read_tables

from .entities import Entity, Sheet, layer_role, load_sheet, normalize_text
from .scale import DimensionCheck, UnitFactor, _measure, _Refs, project_unit_factor
from .subviews import split_sheet

PACK_VERSION = "sheet-pack/2"
TOKENS_PER_CHAR = 0.6  # DeepSeek prompt tokens per pack character, measured on the v1 calls (21 981 chars → 12 954)
SPLIT_TOKENS = 120_000  # above this a pack is offered per view (``SheetPack.subset``)
GRADE_LETTERS = {"%%130": "A", "%%131": "B", "%%132": "C", "%%133": "D"}
GRADE_NAMES = "A=HPB300，B=HRB335，C=HRB400，D=HRB500"
_GRADE_RE = re.compile(r"%%13[0-3]")
_OTHER_GRADE_RE = re.compile(r"%%13[4-9]")
_RAW_GRADE = {"\x82": "A", "\x83": "B", "\x84": "C", "\x85": "D"}
TABLE_INPUT_SKIP_ROLES = frozenset({"rebar", "axis"})
WALL_ROLES = frozenset({"wall"})
REBAR_ROLES = frozenset({"rebar"})
MERGE_TOL_MM = 2.0
CORNER_TOL_MM = 3.0
AXIS_PARALLEL_TOL_MM = 2.0
DOT_PAPER_MM = 2.0  # a closed shape no larger than this (paper mm) inside a detail is a rebar dot
TICK_PAPER_MM = 3.0  # a line-only block no larger than this (paper mm) is a dimension tick
LEADER_MAX_TEXT_HEIGHTS = 15.0
LEADER_TEXT_REACH = 1.0
LEADER_TIP_REACH = 0.5

LISTED, SUMMARISED, REDUNDANT, NOT_PLOTTED = "listed", "summarised", "redundant", "not_plotted"
TREATMENT_NAMES = {LISTED: "逐条列出", SUMMARISED: "汇总", REDUNDANT: "当冗余未列", NOT_PLOTTED: "不出图未列"}


def grade_letters(text: str) -> str:
    """Rebar-grade glyph tokens (and raw PKPM bytes) as A/B/C/D."""

    value = "".join(_RAW_GRADE.get(char, char) for char in str(text or ""))
    return _GRADE_RE.sub(lambda match: GRADE_LETTERS[match.group(0)], value)


def grid_letters(text: str | None) -> str:
    return grade_letters(text or "").replace("\n", " / ").strip()


def _is_dimension_role(role: str | None) -> bool:
    return bool(role) and ("dimension" in role or role == "axis_annotation")


def linetype_label(row: Mapping[str, Any]) -> str:
    """``实线``, or the kind and pattern of a broken line: ``虚线(300,-200)``, ``点划线(1200,-300,50,-300)``."""

    lt = row.get("linetype_resolved") if isinstance(row.get("linetype_resolved"), Mapping) else {}
    dashes = [float(d) for d in lt.get("dashes") or () if isinstance(d, (int, float))]
    if not dashes or all(d > 0 for d in dashes) and len(set(dashes)) <= 1 and len(dashes) <= 1:
        return "实线"
    marks = [d for d in dashes if d >= 0]
    pattern = ",".join(f"{d:g}" for d in dashes)
    longest = max(marks) if marks else 0.0
    short = [d for d in marks if d <= 0.25 * longest]
    if len(marks) >= 2 and short:
        kind = "双点划线" if len(short) >= 2 else "点划线"
    elif longest == 0.0:
        kind = "点线"
    else:
        kind = "虚线"
    return f"{kind}({pattern})"


def drawing_ltscale(port: Any) -> float | None:
    """The drawing's LTSCALE as the compiler recorded it (``presenter-view/tables.json``), if present."""

    root = getattr(port, "root", None)
    path = Path(root) / "presenter-view" / "tables.json" if root is not None else None
    if path is None or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("drawing_ltscale")
    except (OSError, ValueError, AttributeError):
        return None
    return float(value) if isinstance(value, (int, float)) and value > 0 else None


def path_length(row: Mapping[str, Any]) -> float | None:
    """Length along the entity in drawing units (polyline chords, line, circle, arc); None when unknown."""

    g = row.get("geometry") if isinstance(row.get("geometry"), Mapping) else {}
    if g.get("points"):
        pts = [tuple(p[:2]) for p in g["points"]]
        if g.get("closed"):
            pts.append(pts[0])
        return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
    if g.get("start") is not None and g.get("end") is not None:
        return math.dist(g["start"][:2], g["end"][:2])
    radius = g.get("radius")
    if isinstance(radius, (int, float)):
        a0, a1 = g.get("start_angle_deg"), g.get("end_angle_deg")
        if isinstance(a0, (int, float)) and isinstance(a1, (int, float)):
            return radius * math.radians((a1 - a0) % 360 or 360)
        return 2 * math.pi * radius
    return None


def first_dash(row: Mapping[str, Any]) -> float | None:
    lt = row.get("linetype_resolved") if isinstance(row.get("linetype_resolved"), Mapping) else {}
    dashes = [float(d) for d in lt.get("dashes") or () if isinstance(d, (int, float))]
    return dashes[0] if dashes and dashes[0] > 0 else None


# --------------------------------------------------------------------------- source payloads


class SourcePayloads:
    """Insert transforms and hatch patterns from ``source/source_records.jsonl`` (read once, cached, read-only)."""

    _cache: dict[tuple[str, int, int], dict[str, dict[str, Any]]] = {}
    _lock = threading.Lock()

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._data: dict[str, dict[str, Any]] | None = None

    @classmethod
    def for_port(cls, port: Any) -> "SourcePayloads | None":
        root = getattr(port, "root", None)
        if root is None:
            return None
        path = Path(root) / "source" / "source_records.jsonl"
        return cls(path) if path.is_file() else None

    def get(self, handle: str) -> Mapping[str, Any] | None:
        return self._load().get(str(handle).upper())

    def _load(self) -> dict[str, dict[str, Any]]:
        if self._data is not None:
            return self._data
        stat = self.path.stat()
        key = (str(self.path), stat.st_size, int(stat.st_mtime_ns))
        with self._lock:
            cached = self._cache.get(key)
            if cached is None:
                cached = {}
                with self.path.open(encoding="utf-8") as handle:
                    for line in handle:
                        if '"dxf_type":"INSERT"' not in line and '"dxf_type":"HATCH"' not in line:
                            continue
                        try:
                            record = json.loads(line)
                        except ValueError:
                            continue
                        payload = record.get("payload") if isinstance(record.get("payload"), Mapping) else {}
                        if record.get("dxf_type") == "INSERT":
                            block = payload.get("referenced_block_ref") or {}
                            cached[str(record.get("handle")).upper()] = {
                                "insertion_point": payload.get("insertion_point"),
                                "scale": payload.get("scale"),
                                "rotation": payload.get("rotation"),
                                "block": block.get("name") if isinstance(block, Mapping) else None,
                                "attribute_count": payload.get("attribute_count"),
                            }
                        else:
                            cached[str(record.get("handle")).upper()] = {
                                "pattern_name": payload.get("pattern_name"),
                                "solid_fill": payload.get("solid_fill"),
                            }
                self._cache.clear()
                self._cache[key] = cached
            self._data = cached
        return cached


# --------------------------------------------------------------------------- pack objects


@dataclass(frozen=True, slots=True)
class PackAlias:
    """One entity (or merged group) the model may cite. Geometry in real mm, pack origin."""

    alias: str
    kind: str  # text | outline | circle | hatch | frame | segment | polyline | arc | leader | wall_line | dimension | insert | cell
    handles: tuple[str, ...]
    layer: str
    view: str | None = None
    text: str | None = None
    points: tuple[tuple[int, int], ...] = ()
    box: tuple[int, int, int, int] | None = None
    height: int | None = None
    meta: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "alias": self.alias, "kind": self.kind, "handles": list(self.handles), "layer": self.layer,
            "view": self.view, "text": self.text, "points": [list(p) for p in self.points],
            "box": list(self.box) if self.box else None, "height": self.height, "meta": dict(self.meta),
        }


@dataclass(frozen=True, slots=True)
class AxisLine:
    label: str | None  # None: no label (never a reference)
    orientation: str  # "x": a vertical line at x = coord; "y": a horizontal line at y = coord
    coord: int
    view: str


@dataclass(frozen=True, slots=True)
class PackView:
    key: str
    kind: str
    view_type: str | None
    title: str | None
    scale_text: str | None
    box: tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class PackCell:
    alias: str
    table: int
    row: int  # 1-based, top-left elementary band
    col: int
    row_span: int
    col_span: int
    text: str
    box: tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class PackDimension:
    """A drawn dimension of a detail sketch: its value and span along ``axis`` in the detail's own mm."""

    value: float
    axis: str  # "x" | "y"
    lo: int
    hi: int


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    treatment: str
    category: str
    reason: str
    count: int
    layers: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class SheetPack:
    drawing_id: str
    sheet_number: str
    title: str
    view_type: str | None
    scale_text: str | None
    scale_basis: tuple[str, ...]
    mm_per_unit: float | None
    paper_mm_per_unit: float
    origin: tuple[float, float]
    head: tuple[str, ...]  # header, conventions, index, axes
    sections: tuple[tuple[str, tuple[str, ...]], ...]  # (view key or "_shared"/"_frame"/"_blocks"/"_ledger", lines)
    aliases: Mapping[str, PackAlias]
    axes: tuple[AxisLine, ...]
    views: tuple[PackView, ...]
    cells: tuple[PackCell, ...]
    ledger: tuple[LedgerEntry, ...]
    totals: Mapping[str, int]
    excluded: Mapping[str, int]
    flags: tuple[str, ...] = ()
    source_revision: str = ""
    # cell alias -> dimensions of the detail sketch in it, when its scale is proven (not in the text)
    detail_dimensions: Mapping[str, tuple[PackDimension, ...]] = field(default_factory=dict)

    @property
    def lines(self) -> tuple[str, ...]:
        out = list(self.head)
        for _, lines in self.sections:
            out.extend(lines)
        return tuple(out)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def pack_hash(self) -> str:
        return "sha256:" + hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    @property
    def estimated_tokens(self) -> int:
        return int(len(self.text) * TOKENS_PER_CHAR)

    @property
    def needs_split(self) -> bool:
        return self.estimated_tokens > SPLIT_TOKENS

    def subset(self, view_keys: Iterable[str]) -> tuple[str, ...]:
        """Head, the sections of these views and the shared sections (frame texts, blocks, ledger)."""

        keys = set(view_keys)
        out = list(self.head)
        for key, lines in self.sections:
            if key in keys or key.startswith("_"):
                out.extend(lines)
        return tuple(out)

    @property
    def text_height(self) -> int:
        heights = [item.height for item in self.aliases.values() if item.kind == "text" and item.height]
        return int(statistics.median(heights)) if heights else 300

    def view_of(self, point: tuple[float, float]) -> str | None:
        plans = [view for view in self.views if view.kind == "plan"]
        for view in plans:
            x0, y0, x1, y1 = view.box
            if x0 <= point[0] <= x1 and y0 <= point[1] <= y1:
                return view.key
        return plans[0].key if len(plans) == 1 else None

    def labelled_axes(self, view: str | None, orientation: str) -> list[AxisLine]:
        return [a for a in self.axes if a.label and a.orientation == orientation and (view is None or a.view == view)]

    def account(self) -> dict[str, Any]:
        """The per-sheet account: rows by treatment, category and layer; unclassified must be 0."""

        return {
            "drawing_id": self.drawing_id,
            "pack_version": PACK_VERSION,
            "totals": dict(self.totals),
            "chars": len(self.text),
            "estimated_tokens": self.estimated_tokens,
            "needs_split": self.needs_split,
            "entries": [{"treatment": e.treatment, "category": e.category, "reason": e.reason, "count": e.count,
                         "layers": dict(e.layers)} for e in self.ledger],
        }

    def mapping(self) -> dict[str, Any]:
        """Alias → handles and geometry, for the record kept next to the pack."""

        return {
            "pack_version": PACK_VERSION,
            "drawing_id": self.drawing_id,
            "pack_hash": self.pack_hash,
            "source_revision": self.source_revision,
            "origin_drawing_units": list(self.origin),
            "mm_per_unit": self.mm_per_unit,
            "scale_text": self.scale_text,
            "scale_basis": list(self.scale_basis),
            "aliases": {key: item.to_dict() for key, item in self.aliases.items()},
            "axes": [{"label": a.label, "orientation": a.orientation, "coord": a.coord, "view": a.view} for a in self.axes],
            "views": [{"key": v.key, "kind": v.kind, "view_type": v.view_type, "title": v.title, "scale_text": v.scale_text,
                       "box": list(v.box)} for v in self.views],
            "account": self.account(),
            "flags": list(self.flags),
        }


# --------------------------------------------------------------------------- geometry helpers


class _Frame:
    """Drawing units → real mm in the pack's frame."""

    def __init__(self, origin: tuple[float, float], mm_per_unit: float) -> None:
        self.ox, self.oy = origin
        self.k = mm_per_unit

    def x(self, value: float) -> int:
        return int(round((value - self.ox) * self.k))

    def y(self, value: float) -> int:
        return int(round((value - self.oy) * self.k))

    def pt(self, point: Sequence[float]) -> tuple[int, int]:
        return self.x(point[0]), self.y(point[1])

    def box(self, box: Sequence[float]) -> tuple[int, int, int, int]:
        return self.x(box[0]), self.y(box[1]), self.x(box[2]), self.y(box[3])

    def length(self, value: float) -> int:
        return int(round(value * self.k))


def _simplify(points: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    pts: list[tuple[int, int]] = []
    for p in points:
        if not pts or p != pts[-1]:
            pts.append(p)
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    changed = True
    while changed and len(pts) > 3:
        changed = False
        for i in range(len(pts)):
            a, b, c = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
            if abs(cross) <= 1.0 * max(1.0, math.dist(a, c)):
                pts.pop(i)
                changed = True
                break
    return pts


def _bbox(points: Sequence[tuple[int, int]]) -> tuple[int, int, int, int]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _poly_desc(points: Sequence[tuple[int, int]]) -> str:
    x0, y0, x1, y1 = _bbox(points)
    if len(points) == 4 and all(p[0] in (x0, x1) and p[1] in (y0, y1) for p in points):
        return f"R {x0},{y0},{x1},{y1} ({x1 - x0}×{y1 - y0})"
    verts = " ".join(f"{p[0]},{p[1]}" for p in points)
    return f"POLY {len(points)}点 外框 {x0},{y0},{x1},{y1} ({x1 - x0}×{y1 - y0}) 顶点 {verts}"


def _rot(deg: float) -> str:
    value = round(deg % 360.0, 1)
    return "" if abs(value) < 0.05 or abs(value - 360.0) < 0.05 else f" r={value:g}"


def _inside(box: Sequence[float], point: Sequence[float], tol: float = 0.0) -> bool:
    return box[0] - tol <= point[0] <= box[2] + tol and box[1] - tol <= point[1] <= box[3] + tol


def _gap(a: Sequence[float], b: Sequence[float]) -> float:
    dx = max(0.0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0.0, max(a[1], b[1]) - min(a[3], b[3]))
    return math.hypot(dx, dy)


def point_segment_distance(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.dist(p, a)
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / (dx * dx + dy * dy)))
    return math.dist(p, (ax + t * dx, ay + t * dy))


def point_in_polygon(p: tuple[float, float], poly: Sequence[tuple[float, float]]) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % n]
        if (y1 > p[1]) != (y2 > p[1]):
            if p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
                inside = not inside
    return inside


def polygon_distance(p: tuple[float, float], poly: Sequence[tuple[float, float]]) -> float:
    """0 inside or on the polygon, else the distance to its boundary."""

    if len(poly) >= 3 and point_in_polygon(p, poly):
        return 0.0
    if len(poly) == 1:
        return math.dist(p, poly[0])
    return min(point_segment_distance(p, poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly)))


def merge_collinear(segments: Iterable[tuple[str, int, int, int, str, str]], tol: float = MERGE_TOL_MM) -> list[tuple[str, int, int, int, str, tuple[str, ...]]]:
    """(orientation, coord, a, b, group, handle) pieces → merged runs with every handle."""

    groups: dict[tuple[str, int, str], list[tuple[int, int, str]]] = defaultdict(list)
    for orient, coord, a, b, group, handle in segments:
        groups[(orient, coord, group)].append((min(a, b), max(a, b), handle))
    out = []
    for (orient, coord, group), spans in groups.items():
        spans.sort()
        lo, hi, handles = spans[0][0], spans[0][1], [spans[0][2]]
        for a, b, handle in spans[1:]:
            if a <= hi + tol:
                hi = max(hi, b)
                handles.append(handle)
            else:
                out.append((orient, coord, lo, hi, group, tuple(dict.fromkeys(handles))))
                lo, hi, handles = a, b, [handle]
        out.append((orient, coord, lo, hi, group, tuple(dict.fromkeys(handles))))
    return sorted(out, key=lambda r: (r[0], r[1], r[2], r[4]))


class _Buckets:
    """Boxes in a coarse grid for neighbourhood queries."""

    def __init__(self, cell: float) -> None:
        self.cell = max(cell, 1.0)
        self.items: dict[tuple[int, int], list[Any]] = defaultdict(list)

    def add(self, box: Sequence[float], item: Any) -> None:
        c = self.cell
        for i in range(int(box[0] // c), int(box[2] // c) + 1):
            for j in range(int(box[1] // c), int(box[3] // c) + 1):
                self.items[(i, j)].append(item)

    def near(self, point: Sequence[float], reach: float) -> list[Any]:
        c = self.cell
        seen: dict[int, Any] = {}
        for i in range(int((point[0] - reach) // c), int((point[0] + reach) // c) + 1):
            for j in range(int((point[1] - reach) // c), int((point[1] + reach) // c) + 1):
                for item in self.items.get((i, j), ()):
                    seen[id(item)] = item
        return list(seen.values())


def _rectangles(lines: Sequence[tuple[Any, tuple[int, int], tuple[int, int]]]) -> list[tuple[tuple[int, int, int, int], tuple[Any, ...]]]:
    """Rectangles closed by four axis-parallel loose lines of one group (corners within CORNER_TOL_MM)."""

    found = []
    by_group: dict[str, list[tuple[Any, tuple[int, int], tuple[int, int]]]] = defaultdict(list)
    for item in lines:
        by_group[item[0].group].append(item)
    tol = CORNER_TOL_MM
    for items in by_group.values():
        hs = [(it, min(a[0], b[0]), max(a[0], b[0]), (a[1] + b[1]) / 2) for it, a, b in items
              if abs(a[1] - b[1]) <= AXIS_PARALLEL_TOL_MM and abs(a[0] - b[0]) > AXIS_PARALLEL_TOL_MM]
        vs = [(it, min(a[1], b[1]), max(a[1], b[1]), (a[0] + b[0]) / 2) for it, a, b in items
              if abs(a[0] - b[0]) <= AXIS_PARALLEL_TOL_MM and abs(a[1] - b[1]) > AXIS_PARALLEL_TOL_MM]
        by_span: dict[tuple[int, int], list[tuple]] = defaultdict(list)
        for h in hs:
            by_span[(round(h[1] / tol), round(h[2] / tol))].append(h)
        vert: dict[tuple[int, int, int], list[tuple]] = defaultdict(list)
        for v in vs:
            vert[(round(v[3] / tol), round(v[1] / tol), round(v[2] / tol))].append(v)

        def find_vertical(x: float, y0: float, y1: float, used: set[int]) -> tuple | None:
            for dx in (-1, 0, 1):
                for dy0 in (-1, 0, 1):
                    for dy1 in (-1, 0, 1):
                        for v in vert.get((round(x / tol) + dx, round(y0 / tol) + dy0, round(y1 / tol) + dy1), ()):
                            if id(v[0]) not in used and abs(v[3] - x) <= tol and abs(v[1] - y0) <= tol and abs(v[2] - y1) <= tol:
                                return v
            return None

        used: set[int] = set()
        for group in by_span.values():
            group.sort(key=lambda h: h[3])
            for i, low in enumerate(group):
                if id(low[0]) in used:
                    continue
                for high in group[i + 1:]:
                    if id(high[0]) in used or high[3] - low[3] <= tol:
                        continue
                    if abs(low[1] - high[1]) > tol or abs(low[2] - high[2]) > tol:
                        continue
                    left = find_vertical(low[1], low[3], high[3], used)
                    right = find_vertical(low[2], low[3], high[3], used) if left else None
                    if left and right:
                        members = (low[0], high[0], left[0], right[0])
                        used.update(id(m) for m in members)
                        found.append(((int(round(low[1])), int(round(low[3])), int(round(low[2])), int(round(high[3]))), members))
                        break
    return found


# --------------------------------------------------------------------------- per-row records


@dataclass(eq=False)
class _Row:
    row: Mapping[str, Any]
    occ: str
    handle: str
    dxf: str
    kind: str
    layer: str
    nested: bool
    visible: bool
    lt: str
    entity: Entity | None = None
    role: str | None = None
    view: str | None = None
    excluded: str | None = None
    done: bool = False

    @property
    def group(self) -> str:
        return f"{self.layer}|{self.lt}"


class _Ledger:
    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], tuple[str, Counter]] = {}
        self.rows: list[_Row] = []

    def put(self, row: _Row, treatment: str, category: str, reason: str = "") -> None:
        if row.done:
            return
        row.done = True
        key = (treatment, category)
        if key not in self.entries:
            self.entries[key] = (reason, Counter())
        self.entries[key][1][row.layer or "(无图层)"] += 1

    def finish(self, rows: Sequence[_Row]) -> tuple[tuple[LedgerEntry, ...], dict[str, int]]:
        left = [r for r in rows if not r.done]
        for r in left:
            self.put(r, "unclassified", f"{r.dxf}", "未归类（缺陷）")
        entries = tuple(
            LedgerEntry(treatment, category, reason, sum(layers.values()), MappingProxyType(dict(layers.most_common())))
            for (treatment, category), (reason, layers) in self.entries.items()
        )
        totals: dict[str, int] = Counter()
        for e in entries:
            totals[e.treatment] += e.count
        totals["total"] = len(rows)
        totals.setdefault("unclassified", 0)
        return entries, dict(totals)


def _row_order(r: _Row) -> tuple:
    """Geometric order, so aliases and the ledger do not depend on the order rows arrive in."""

    box = r.row.get("bbox") or (0.0, 0.0, 0.0, 0.0)
    return (r.nested, r.layer, -round(float(box[3]), 3), round(float(box[0]), 3), r.dxf, r.handle, r.occ)


def _raw_label(row: Mapping[str, Any]) -> str | None:
    for op in row.get("draw_ops") or ():
        if isinstance(op, Mapping) and op.get("op") == "label" and isinstance(op.get("label"), Mapping):
            text = op["label"].get("text")
            if isinstance(text, str):
                return text
    return None


def _fill_loops(row: Mapping[str, Any]) -> list[list[tuple[float, float]]]:
    loops = []
    for op in row.get("draw_ops") or ():
        if isinstance(op, Mapping) and op.get("op") == "fill":
            pts = [(float(p[0]), float(p[1])) for p in op.get("points") or () if isinstance(p, (list, tuple)) and len(p) >= 2]
            if len(pts) >= 3:
                loops.append(pts)
    return loops


def turning_deg(points: Sequence[tuple[float, float]], bulges: Sequence[float], closed: bool) -> float:
    """Signed total turning along a polyline, bulge arcs included (a wrapped hoop turns ≥ 300°)."""

    n = len(points)
    if n < 2:
        return 0.0
    total = 0.0
    prev_out: float | None = None
    for i in range(n if closed else n - 1):
        a, b = points[i], points[(i + 1) % n]
        if a == b:
            continue
        chord = math.atan2(b[1] - a[1], b[0] - a[0])
        theta = 4.0 * math.atan(bulges[i]) if i < len(bulges) else 0.0
        t_in = chord - theta / 2.0
        if prev_out is not None:
            total += (t_in - prev_out + math.pi) % (2.0 * math.pi) - math.pi
        total += theta
        prev_out = chord + theta / 2.0
    return math.degrees(total)


def _overlap_share(a: Sequence[float], b: Sequence[float]) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return (w * h) / smaller if smaller > 0 else 0.0


def _text_value(r: _Row) -> str:
    raw = _raw_label(r.row)
    if raw:
        value = normalize_text(raw, mtext=r.dxf == "MTEXT").value if r.dxf == "MTEXT" else normalize_text(raw).value
    elif r.entity is not None and r.entity.text is not None:
        value = r.entity.text.value
    else:
        value = str((r.row.get("text") or {}).get("content") or "")
    return grade_letters(value).replace("\n", " / ").strip()


# --------------------------------------------------------------------------- building


_VALUE_RE = re.compile(r"^\d{2,6}$")


def _beside_dimensions(rows: Sequence[_Row], measured: Mapping[str, DimensionCheck], plan_keys: set[str], mm_per_unit: float) -> dict[str, DimensionCheck]:
    """Short dimensions whose text sits beside the line (it does not fit over it).

    A plan's numeric text not measured over a line is paired with the nearest parallel dimension-graphics
    line within 2 text heights across and 4 along whose length at the plan's proven factor is the value.
    """

    lines: dict[str, list[tuple[float, float, float, str]]] = {"horizontal": [], "vertical": []}
    for r in rows:
        if r.nested or not r.visible or r.entity is None or r.view not in plan_keys or not _is_dimension_role(r.role) or r.kind != "segment" \
                or not r.entity.points:
            continue
        (ax, ay), (bx, by) = r.entity.points[0], r.entity.points[-1]
        if abs(ay - by) <= 1e-6 * max(1.0, abs(ax - bx)) and ax != bx:
            lines["horizontal"].append((min(ax, bx), max(ax, bx), (ay + by) / 2.0, r.handle))
        elif abs(ax - bx) <= 1e-6 * max(1.0, abs(ay - by)) and ay != by:
            lines["vertical"].append((min(ay, by), max(ay, by), (ax + bx) / 2.0, r.handle))
    for pieces in lines.values():
        pieces.sort(key=lambda piece: piece[2])
    coords = {key: [piece[2] for piece in pieces] for key, pieces in lines.items()}
    used = {h for c in measured.values() for h in c.handles[1:2]}
    found: dict[str, DimensionCheck] = {}
    for r in rows:
        e = r.entity
        if r.nested or not r.visible or e is None or e.text is None or r.view not in plan_keys or r.handle in measured:
            continue
        if not _VALUE_RE.match(e.text.value) or e.text.height <= 0:
            continue
        rot = e.text.rotation_deg % 180.0
        if min(rot, 180.0 - rot) <= 1.0:
            orientation = "horizontal"
        elif abs(rot - 90.0) <= 1.0:
            orientation = "vertical"
        else:
            continue
        value = float(e.text.value)
        h = e.text.height
        tu, tv = (e.text.center[0], e.text.center[1]) if orientation == "horizontal" else (e.text.center[1], e.text.center[0])
        best: tuple[float, tuple[float, float, float, str]] | None = None
        low = bisect.bisect_left(coords[orientation], tv - 2.0 * h)
        high = bisect.bisect_right(coords[orientation], tv + 2.0 * h)
        for u0, u1, v, handle in lines[orientation][low:high]:
            if handle in used:
                continue
            along = max(0.0, u0 - tu, tu - u1)
            if along > 4.0 * h or abs((u1 - u0) * mm_per_unit - value) > max(2.0, 0.01 * value):
                continue
            score = along + abs(v - tv)
            if best is None or score < best[0]:
                best = (score, (u0, u1, v, handle))
        if best is None:
            continue
        u0, u1, v, handle = best[1]
        used.add(handle)
        found[r.handle] = DimensionCheck(
            text_handle=r.handle, value_text=e.text.value, value=value, orientation=orientation, start=u0, end=u1, span=u1 - u0,
            ratio=value / (u1 - u0), start_ref=None, end_ref=None, status="beside", source="exploded", handles=(r.handle, handle),
        )
    return found


def _scale(port: Any, views: Sequence[Any]) -> tuple[UnitFactor | None, Any]:
    plans = sorted((v for v in views if v.kind == "plan"), key=lambda v: -len(v.entities))
    best: tuple[UnitFactor | None, Any] = (None, plans[0] if plans else None)
    for view in plans:
        factor = project_unit_factor(port, view)
        if factor.proven:
            return factor, view
        if best[0] is None:
            best = (factor, view)
    return best


def _broken_line_plotting(rows: Sequence["_Row"], ltscale: float | None, mm_per_unit: float | None) -> str | None:
    """Which broken line types come out continuous on paper: an entity no longer than the first dash of its
    pattern (times LTSCALE) is drawn as one dash. The line type itself stays on every group label."""

    scale = ltscale or 1.0
    stats: dict[str, list[float]] = defaultdict(list)
    dash_of: dict[str, float] = {}
    for r in rows:
        if not r.visible or r.nested or r.lt == "实线":
            continue
        dash, length = first_dash(r.row), path_length(r.row)
        if dash is None or length is None:
            continue
        dash_of[r.lt] = dash * scale
        stats[r.lt].append(length)
    parts = []
    for lt in sorted(stats):
        lengths, dash = stats[lt], dash_of[lt]
        short = sum(1 for v in lengths if v <= dash)
        real = f"（实际约 {dash * mm_per_unit:g} mm）" if mm_per_unit else ""
        if short == len(lengths):
            parts.append(f"{lt} 的 {len(lengths)} 个图元都不长于一段划线 {dash:g} 图面单位{real}（图元最长 {max(lengths):.0f}），出图呈连续线")
        elif short:
            parts.append(f"{lt} 的 {len(lengths)} 个图元中 {short} 个不长于一段划线 {dash:g} 图面单位{real}，这些出图呈连续线")
    if not parts:
        return None
    source = f"LTSCALE={scale:g}" if ltscale else "LTSCALE 未给出，按 1"
    return (f"## 线型出图（本图 {source}；图元自身的线型比例解析数据未给出，按 1）：" + "；".join(parts)
            + "。数据里写的是线型定义，看图时这些线是连续的。")


def build_sheet_pack(port: Any, drawing_id: str, *, sheet: Sheet | None = None, source: SourcePayloads | None = None) -> SheetPack:
    """The pack of one sheet (see the module docstring)."""

    sheet = sheet if sheet is not None else load_sheet(port, drawing_id)
    source = source if source is not None else SourcePayloads.for_port(port)
    split = split_sheet(sheet)
    excluded_reason = {item.entity.index: item.reason for item in split.excluded}
    factor, scale_view = _scale(port, split.views)
    flags: list[str] = list(sheet.flags)
    mm_per_unit = factor.mm_per_unit if factor is not None and factor.proven else None
    scale_basis: tuple[str, ...] = tuple(factor.basis) if factor is not None and factor.proven else ()
    if mm_per_unit is None:
        flags.append("scale_unresolved")
    scale_text = scale_view.title.scale.raw if scale_view is not None and scale_view.title and scale_view.title.scale else None
    origin_box = sheet.frame_bbox or sheet.drawing_area
    if origin_box is None:
        xs = [e.bbox[0] for e in sheet.entities] or [0.0]
        ys = [e.bbox[1] for e in sheet.entities] or [0.0]
        origin_box = (min(xs), min(ys), 0.0, 0.0)
        flags.append("origin_from_content")
    fr = _Frame((origin_box[0], origin_box[1]), mm_per_unit or 1.0)
    paper_mm_per_unit = 1.0 / sheet.paper_scale if sheet.paper_scale else 1.0

    # every row of the sheet, matched to its reader entity
    by_occ = {e.occurrence_id: e for e in sheet.entities}
    view_of_index: dict[int, str] = {}
    for view in split.views:
        for e in view.entities:
            view_of_index[e.index] = view.key
    rows: list[_Row] = []
    for raw in port.iter_entity_rows(sheet.drawing_id):
        occ = str(raw.get("occurrence_id") or "")
        entity = by_occ.get(occ)
        r = _Row(
            row=raw, occ=occ, handle=str(raw.get("handle") or "").upper().lstrip("0") or "0", dxf=str(raw.get("dxf") or "").upper(),
            kind=str(raw.get("graphic_kind") or "").lower() or "other", layer=str(raw.get("layer_name") or ""),
            nested=bool(raw.get("nested")), visible=raw.get("plot_visible") is not False, lt=linetype_label(raw), entity=entity,
            role=entity.role if entity is not None else layer_role(str(raw.get("layer_name") or ""), sheet.layer_roles),
        )
        if entity is not None:
            r.view = view_of_index.get(entity.index)
            r.excluded = excluded_reason.get(entity.index)
        rows.append(r)
    rows.sort(key=_row_order)
    ledger = _Ledger()
    aliases: dict[str, PackAlias] = {}
    counters: dict[str, int] = defaultdict(int)

    def new_alias(prefix: str) -> str:
        counters[prefix] += 1
        return f"{prefix}{counters[prefix]}"

    for r in rows:
        if not r.visible:
            ledger.put(r, NOT_PLOTTED, "不出图的图元", "plot_visible 为假（如不打印图层），图上看不到")

    # drawn dimensions (text + dimension line + stops), measured as the scale reader measures them
    row_of_handle = {r.handle: r for r in rows if not r.nested}
    measurable = [r.entity for r in rows if r.visible and not r.nested and r.entity is not None and r.excluded is None]
    no_refs = {"horizontal": _Refs(()), "vertical": _Refs(())}
    dim_of_text: dict[str, DimensionCheck] = {
        c.text_handle: c for c in _measure(measurable, no_refs, ref_kind="axis", same_group=False) if c.source == "exploded"
    }
    plan_keys = {view.key for view in split.views if view.kind == "plan"}
    if mm_per_unit is not None:
        dim_of_text.update(_beside_dimensions(rows, dim_of_text, plan_keys, mm_per_unit))
    dim_parts: set[str] = set()
    for c in dim_of_text.values():
        dim_parts.update(c.handles[1:4])
    dim_lines = [row_of_handle[h] for h in dim_parts
                 if h in row_of_handle and row_of_handle[h].entity is not None and len(row_of_handle[h].entity.points) >= 2]
    unit_heights = [r.entity.text.height for r in rows if r.entity is not None and r.entity.text is not None and r.entity.text.height > 0]
    reach_units = 0.6 * (statistics.median(unit_heights) if unit_heights else 1.0)
    dim_line_grid = _Buckets(reach_units * 20)
    for r in dim_lines:
        dim_line_grid.add(r.entity.bbox, r)

    def is_extension_line(r: _Row) -> bool:
        """A dimension-graphics line touching a measured dimension's line (an extension line or stop)."""

        if r.entity is None or len(r.entity.points) < 2:
            return False
        own = r.entity.points
        for p in (own[0], own[-1]):
            for other in dim_line_grid.near(p, reach_units):
                pts = other.entity.points
                if any(point_segment_distance(p, pts[i], pts[i + 1]) <= reach_units for i in range(len(pts) - 1)):
                    return True
        x0, y0, x1, y1 = r.entity.bbox
        for other in dim_line_grid.near(((x0 + x1) / 2, (y0 + y1) / 2), max(x1 - x0, y1 - y0) / 2 + reach_units):
            for q in (other.entity.points[0], other.entity.points[-1]):
                if any(point_segment_distance(q, own[i], own[i + 1]) <= reach_units for i in range(len(own) - 1)):
                    return True
        return False

    def dimension_note(handle: str, frame: "_Frame") -> str:
        c = dim_of_text.get(handle)
        if c is None:
            return ""
        if c.orientation == "horizontal":
            return f" 尺寸 x {frame.x(c.start)}~{frame.x(c.end)}"
        return f" 尺寸 y {frame.y(c.start)}~{frame.y(c.end)}"

    # views and axes
    views: list[PackView] = []
    axis_line_handles: set[str] = set()
    axis_label_handles: set[str] = set()
    axes: list[AxisLine] = []
    for view in split.views:
        views.append(PackView(view.key, view.kind, view.view_type, view.title.text if view.title else None,
                              view.title.scale.raw if view.title and view.title.scale else None, fr.box(view.bbox)))
        for axis in view.axes:
            axis_line_handles.update(axis.line_handles)
            axis_label_handles.update(axis.label_handles)
            axis_label_handles.update(axis.bubble_handles)
            orient = "x" if axis.orientation == "vertical" else "y"
            coord = fr.x(axis.coord) if orient == "x" else fr.y(axis.coord)
            axes.append(AxisLine(axis.label, orient, coord, view.key))
    view_title = {v.key: (v.title or v.key) for v in views}
    for r in rows:
        if r.visible and not r.done and not r.nested and r.handle in axis_line_handles:
            ledger.put(r, LISTED, "轴线")

    # blocks: inserts, their nested content, tick-like blocks
    inserts = {r.handle: r for r in rows if r.dxf == "INSERT" and not r.nested}
    nested_by_insert: dict[str, list[_Row]] = defaultdict(list)
    for r in rows:
        if r.nested:
            parts = r.occ.split("/")
            if len(parts) >= 3:
                nested_by_insert[parts[1].upper().lstrip("0")].append(r)
    block_inserts: dict[str, list[_Row]] = defaultdict(list)
    for r in inserts.values():
        block_inserts[str(r.row.get("block_name") or "?")].append(r)
    tick_blocks: set[str] = set()
    for name, items in block_inserts.items():
        comp = Counter()
        for r in items[:1]:
            comp.update(str(k) for k in (r.row.get("composition") or {}))
        line_only = bool(comp) and set(comp) <= {"LWPOLYLINE", "LINE", "POLYLINE"}
        small = all(max(r.row["bbox"][2] - r.row["bbox"][0], r.row["bbox"][3] - r.row["bbox"][1]) * paper_mm_per_unit <= TICK_PAPER_MM
                    for r in items if r.row.get("bbox"))
        if line_only and small:
            tick_blocks.add(name)
    for name in sorted(tick_blocks):
        for r in block_inserts[name]:
            if r.visible:
                ledger.put(r, REDUNDANT, f"尺寸起止符图块 {name}", "线状小图块（斜短线），位置就是尺寸线端点；尺寸数值和位置已作为尺寸文字列出")
            for n in nested_by_insert.get(r.handle, ()):
                if n.visible:
                    ledger.put(n, REDUNDANT, f"尺寸起止符图块 {name} 的块内线", "同上：起止符图块的组成线")

    # texts
    text_rows = [r for r in rows if r.kind == "text" and r.visible and not r.done]
    for r in text_rows:
        if r.nested:
            continue
        if r.handle in axis_label_handles:
            ledger.put(r, REDUNDANT, "轴号文字", "轴号和轴线坐标已在“轴网”表逐条列出")
        elif not _text_value(r):
            ledger.put(r, REDUNDANT, f"空文字（{r.dxf}）", "内容为空（如空属性定义），不承载信息")
    for r in rows:
        if r.visible and not r.done and not r.nested and r.handle in axis_label_handles:
            ledger.put(r, REDUNDANT, "轴号圈", "轴号和轴线坐标已在“轴网”表逐条列出")

    # tables
    table_texts = [r for r in rows if r.visible and not r.done and not r.nested and r.kind == "text" and r.entity is not None and r.entity.text is not None
                   and r.excluded is None]
    text_value = {id(r): _text_value(r) for r in rows if r.kind == "text" and r.visible and not r.nested}
    boxes = [TextBox(handle=r.handle, text=text_value[id(r)] or r.entity.text.value, bbox=r.entity.text.box, insert=r.entity.text.origin,
                     height=r.entity.text.height, rotation_deg=r.entity.text.rotation_deg, layer=r.layer) for r in table_texts]
    segs = [Segment(r.handle, a, b, r.layer) for r in rows
            if r.visible and not r.nested and r.entity is not None and r.excluded is None and r.entity.kind in ("segment", "polyline")
            and r.role not in TABLE_INPUT_SKIP_ROLES and r.handle not in axis_line_handles for a, b in r.entity.segments()]
    grids = read_tables(boxes, segs).grids
    table_boxes = [g.bbox for g in grids]

    def table_of(box: Sequence[float]) -> int | None:
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        for ti, tb in enumerate(table_boxes, start=1):
            if _inside(tb, (cx, cy)):
                return ti
        return None

    cells: list[PackCell] = []
    cell_of_handle: dict[str, str] = {}
    rule_handles: set[str] = set()
    cell_boxes: dict[int, list[tuple[Sequence[float], str]]] = defaultdict(list)
    for ti, grid in enumerate(grids, start=1):
        for cell in grid.cells:
            rule_handles.update(cell.edge_handles)
            rule_handles.update(cell.diagonal_handles)
            parts = [cell.content.text] if cell.content is not None else []
            parts.extend(other.text for other in cell.other_texts)
            text = grade_letters(" ".join(parts)).replace("\n", " / ").strip()
            alias = f"G{ti}-{cell.row + 1}-{cell.col + 1}"
            handles = tuple(cell.content.all_handles) if cell.content is not None else ()
            handles += tuple(h for other in cell.other_texts for h in other.all_handles)
            for h in handles:
                cell_of_handle[h] = alias
            cbox = fr.box(cell.bbox)
            cell_boxes[ti].append((cell.bbox, alias))
            cells.append(PackCell(alias, ti, cell.row + 1, cell.col + 1, cell.row_span, cell.col_span, text, cbox))
            aliases[alias] = PackAlias(alias, "cell", handles, "", None, text=text, box=cbox,
                                       meta={"table": ti, "row": cell.row + 1, "col": cell.col + 1, "row_span": cell.row_span, "col_span": cell.col_span})

    def cell_at(ti: int, box: Sequence[float]) -> str | None:
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        for cb, alias in cell_boxes.get(ti, ()):
            if _inside(cb, (cx, cy)):
                return alias
        return None

    for r in rows:
        if r.visible and not r.done and not r.nested and r.handle in cell_of_handle:
            ledger.put(r, LISTED, "表格单元格文字", "")

    # a drawn dimension keeps its span only when value ÷ length agrees with its scope's scale: the plan's
    # proven factor, or the common ratio of at least two dimensions of the same table cell or view
    def scope_of(handle: str) -> tuple[str, str | None]:
        if handle in cell_of_handle:
            return ("cell", cell_of_handle[handle])
        owner = row_of_handle.get(handle)
        return ("view", owner.view if owner is not None else None)

    ratios_by_scope: dict[tuple[str, str | None], list[float]] = defaultdict(list)
    for handle, check in dim_of_text.items():
        ratios_by_scope[scope_of(handle)].append(check.ratio)
    scope_factor: dict[tuple[str, str | None], float] = {}
    for scope, ratios in ratios_by_scope.items():
        if scope[0] == "view" and scope[1] in plan_keys and mm_per_unit is not None:
            scope_factor[scope] = mm_per_unit
            continue
        middle = statistics.median(ratios)
        agree = [x for x in ratios if abs(x - middle) <= 0.02 * middle]
        if len(agree) >= 2:
            scope_factor[scope] = statistics.median(agree)
    dim_of_text = {
        handle: check for handle, check in dim_of_text.items()
        if scope_of(handle) in scope_factor and abs(check.ratio - scope_factor[scope_of(handle)]) <= 0.02 * scope_factor[scope_of(handle)]
    }
    dim_parts = set()
    for c in dim_of_text.values():
        dim_parts.update(c.handles[1:4])
    dim_lines = [row_of_handle[h] for h in dim_parts
                 if h in row_of_handle and row_of_handle[h].entity is not None and len(row_of_handle[h].entity.points) >= 2]
    dim_line_grid = _Buckets(reach_units * 20)
    for r in dim_lines:
        dim_line_grid.add(r.entity.bbox, r)

    # frame / title block / outside
    for r in rows:
        if not r.visible or r.done or r.nested or r.excluded is None:
            continue
        if r.excluded in ("frame", "title_block"):
            if r.kind in ("segment", "polyline") and not (r.entity is not None and r.entity.text is not None):
                ledger.put(r, REDUNDANT, "图框线、标题栏格线", "只划分图幅和标题栏格子；图框范围已在索引写明，格中文字逐条列出")

    # leaders need texts and bodies; collect the body-like geometry first
    outline_rows: dict[str, list[tuple[_Row, list[tuple[int, int]]]]] = defaultdict(list)
    circles: list[tuple[_Row, tuple[int, int], int]] = []
    sketch: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))  # cell alias -> part -> items

    def place(r: _Row) -> str:
        """Section key of a row: its view, ``_frame`` for frame/title-block/outside, ``_unassigned``."""

        if r.excluded is not None:
            return "_frame"
        return r.view or "_unassigned"

    for r in rows:
        if not r.visible or r.done or r.nested or r.entity is None:
            continue
        e = r.entity
        ti = table_of(e.bbox) if r.excluded is None else None
        if ti is not None:
            alias = cell_at(ti, e.bbox) or f"G{ti}"
            if r.handle in rule_handles:
                ledger.put(r, REDUNDANT, "表格线", "单元格已按表号-行-列逐个列出，表格线只承载这种划分")
                continue
            if r.kind == "text":
                sketch[alias]["text"].append(r)
                continue
            if r.dxf == "INSERT":
                continue  # handled with inserts below (listed with the cell named)
            size = max(e.bbox[2] - e.bbox[0], e.bbox[3] - e.bbox[1]) * paper_mm_per_unit
            closed = (e.kind == "polyline" and e.closed) or e.kind == "circle"
            if closed and size <= DOT_PAPER_MM:
                sketch[alias]["dot"].append(r)
            elif r.role in REBAR_ROLES and e.kind == "polyline" and (e.closed or abs(turning_deg(e.points, e.bulges, e.closed)) >= 300.0):
                sketch[alias]["hoop"].append(r)
            elif r.role in REBAR_ROLES:
                sketch[alias]["bar"].append(r)
            elif _is_dimension_role(r.role) and r.kind in ("segment", "polyline") and (r.handle in dim_parts or is_extension_line(r)):
                sketch[alias]["dimline"].append(r)
            else:
                sketch[alias]["line"].append(r)
            continue
        if r.excluded is None and _is_dimension_role(r.role) and r.kind in ("segment", "polyline") and r.handle not in axis_line_handles:
            if r.handle in dim_parts:
                ledger.put(r, REDUNDANT, "尺寸线及起止线", "尺寸数值连同起止坐标已写在尺寸文字行（“尺寸 x a~b”）")
                continue
            if is_extension_line(r):
                ledger.put(r, REDUNDANT, "尺寸界线", "端点落在已列尺寸的尺寸线上，位置就是该尺寸的起止点")
                continue
        if e.kind == "polyline" and e.closed and len(e.points) >= 3:
            pts = _simplify([fr.pt(p) for p in e.points])
            if len(pts) >= 3:
                outline_rows[place(r)].append((r, pts))
                continue
        if e.kind == "circle":
            if e.points and e.radius:
                c, d = fr.pt(e.points[0]), fr.length(2 * e.radius)
            else:
                c = fr.pt(((e.bbox[0] + e.bbox[2]) / 2, (e.bbox[1] + e.bbox[3]) / 2))
                d = fr.length(max(e.bbox[2] - e.bbox[0], e.bbox[3] - e.bbox[1]))
            circles.append((r, c, d))

    sections: dict[str, list[str]] = defaultdict(list)
    section_counts: dict[str, Counter] = defaultdict(Counter)
    bodies: list[PackAlias] = []

    # closed outlines and circles
    for key in sorted(outline_rows, key=str):
        items = sorted(outline_rows[key], key=lambda it: (it[0].layer, it[0].lt, -_bbox(it[1])[3], _bbox(it[1])[0]))
        grouped: dict[tuple[str, str], list[tuple[_Row, list]]] = defaultdict(list)
        for r, pts in items:
            grouped[(r.layer, r.lt)].append((r, pts))
        for (layer, lt), group in grouped.items():
            block: list[str] = []
            same_shape: dict[frozenset, list[tuple[_Row, list]]] = {}
            for r, pts in group:
                same_shape.setdefault(frozenset(pts), []).append((r, pts))
            for copies in same_shape.values():
                r, pts = copies[0]
                alias = new_alias("O")
                box = _bbox(pts)
                arcs = len(r.row.get("bulge_arcs") or ())
                aliases[alias] = PackAlias(alias, "outline", tuple(c[0].handle for c in copies), layer, key if not key.startswith("_") else None,
                                           points=tuple(pts), box=box, meta={"vertices": len(pts), "arcs": arcs, "linetype": lt, "copies": len(copies)})
                bodies.append(aliases[alias])
                ledger.put(r, LISTED, "闭合轮廓")
                for dup, _ in copies[1:]:
                    ledger.put(dup, SUMMARISED, "重叠重复的闭合轮廓", "同图层同线型、顶点完全相同的复本，合并到一行并写“×n”")
                block.append((alias, f"{_poly_desc(pts)}{f' 含弧段{arcs}段' if arcs else ''}{f' ×{len(copies)}' if len(copies) > 1 else ''}"))
            sections[key].append(("outline", layer, lt, block))
            section_counts[key]["闭合轮廓"] += len(block)
    circle_groups: dict[tuple[str, str, str], list] = defaultdict(list)
    for r, c, d in sorted(circles, key=lambda it: (it[0].layer, -it[1][1], it[1][0])):
        circle_groups[(place(r), r.layer, r.lt)].append((r, c, d))
    for (key, layer, lt), group in circle_groups.items():
        block = []
        for r, (cx, cy), d in group:
            alias = new_alias("O")
            rr = d // 2
            aliases[alias] = PackAlias(alias, "circle", (r.handle,), layer, key if not key.startswith("_") else None, points=((cx, cy),),
                                       box=(cx - rr, cy - rr, cx + rr, cy + rr), meta={"diameter": d, "linetype": lt})
            bodies.append(aliases[alias])
            ledger.put(r, LISTED, "圆")
            block.append((alias, f"圆 圆心 {cx},{cy} 直径 {d}"))
        sections[key].append(("outline", layer, lt, block))
        section_counts[key]["圆"] += len(block)

    # hatches: same boundary as an outline → that outline's attribute
    poly_index: dict[tuple, PackAlias] = {}
    for b in bodies:
        if b.kind == "outline":
            poly_index[(b.box, frozenset(b.points))] = b
    hatch_rows_out: dict[tuple[str, str], list[str]] = defaultdict(list)
    for r in sorted((r for r in rows if r.visible and not r.done and not r.nested and r.kind == "hatch"), key=lambda r: (r.layer, -r.row["bbox"][3], r.row["bbox"][0])):
        loops = [_simplify([fr.pt(p) for p in loop]) for loop in _fill_loops(r.row)]
        loops = [lp for lp in loops if len(lp) >= 3]
        pattern = None
        if source is not None:
            info = source.get(r.handle) or {}
            pattern = info.get("pattern_name")
        ti = table_of(r.row["bbox"]) if r.excluded is None else None
        key = place(r)
        if ti is not None:
            sketch[cell_at(ti, r.row["bbox"]) or f"G{ti}"]["hatch"].append(r)
            continue
        same = poly_index.get((_bbox(loops[0]), frozenset(loops[0]))) if len(loops) == 1 else None
        alias = new_alias("H")
        box = _bbox([p for lp in loops for p in lp]) if loops else fr.box(r.row["bbox"])
        aliases[alias] = PackAlias(alias, "hatch", (r.handle,), r.layer, key if not key.startswith("_") else None,
                                   points=tuple(loops[0]) if loops else (), box=box,
                                   meta={"same_as": same.alias if same else None, "pattern": pattern, "loops": len(loops)})
        if same is not None:
            meta = dict(same.meta)
            meta["filled_by"] = alias
            meta["fill_pattern"] = pattern or "?"
            aliases[same.alias] = PackAlias(same.alias, same.kind, same.handles, same.layer, same.view, same.text, same.points, same.box, same.height, meta)
            ledger.put(r, SUMMARISED, "填充（边界与闭合轮廓重合）", "作为该轮廓的“已填充(图案)”属性写在轮廓行上，不重复几何")
        else:
            desc = " | ".join(_poly_desc(lp) for lp in loops) if loops else f"外框 {box[0]},{box[1]},{box[2]},{box[3]}"
            hatch_rows_out[(key, r.layer)].append(f"  {alias} 图案={pattern or '?'} {desc}")
            ledger.put(r, LISTED, "填充")
    bodies = [aliases[b.alias] for b in bodies]

    # lines and open polylines: walls, loose-line rectangles, leaders, runs
    loose: list[tuple[_Row, tuple[int, int], tuple[int, int]]] = []
    wall_pieces: list[tuple[str, int, int, int, str, str]] = []
    wall_rows: dict[str, _Row] = {}
    oblique: list[tuple[_Row, tuple[int, int], tuple[int, int]]] = []
    open_polys: list[tuple[_Row, list[tuple[int, int]]]] = []
    for r in rows:
        if not r.visible or r.done or r.nested or r.entity is None or r.kind not in ("segment", "polyline"):
            continue
        if r.handle in axis_line_handles:
            continue
        pts = [fr.pt(p) for p in r.entity.points]
        if len(pts) < 2:
            continue
        if r.role in WALL_ROLES and r.kind == "segment":
            a, b = pts[0], pts[-1]
            wall_rows[r.handle] = r
            if abs(a[1] - b[1]) <= AXIS_PARALLEL_TOL_MM:
                wall_pieces.append(("H", round((a[1] + b[1]) / 2), a[0], b[0], f"{place(r)}|{r.group}", r.handle))
            elif abs(a[0] - b[0]) <= AXIS_PARALLEL_TOL_MM:
                wall_pieces.append(("V", round((a[0] + b[0]) / 2), a[1], b[1], f"{place(r)}|{r.group}", r.handle))
            else:
                oblique.append((r, a, b))
            continue
        if r.kind == "segment":
            loose.append((r, pts[0], pts[-1]))
        else:
            open_polys.append((r, pts))
    loose.sort(key=lambda it: (it[0].layer, it[0].lt, -max(it[1][1], it[2][1]), min(it[1][0], it[2][0]), it[0].handle))
    open_polys.sort(key=lambda it: (it[0].layer, it[0].lt, -max(p[1] for p in it[1]), min(p[0] for p in it[1]), it[0].handle))
    oblique.sort(key=lambda it: (it[0].layer, -max(it[1][1], it[2][1]), min(it[1][0], it[2][0]), it[0].handle))

    rects_out: dict[tuple[str, str, str], list[tuple[str, str]]] = defaultdict(list)
    for box, members in sorted(_rectangles(loose), key=lambda it: (it[1][0].layer, -it[0][3], it[0][0])):
        r0 = members[0]
        alias = new_alias("K")
        corners = ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3]))
        key = place(r0)
        aliases[alias] = PackAlias(alias, "frame", tuple(sorted(m.handle for m in members)), r0.layer, key if not key.startswith("_") else None,
                                   points=corners, box=box, meta={"vertices": 4, "linetype": r0.lt})
        bodies.append(aliases[alias])
        for m in members:
            ledger.put(m, LISTED, "四条散线围成的矩形")
        rects_out[(key, r0.layer, r0.lt)].append((alias, f"R {box[0]},{box[1]},{box[2]},{box[3]} ({box[2] - box[0]}×{box[3] - box[1]})"))

    walls: list[PackAlias] = []
    walls_out: dict[str, list[str]] = defaultdict(list)
    for orient, coord, lo, hi, group, handles in merge_collinear(wall_pieces):
        key, layer, lt = group.split("|", 2)
        alias = new_alias("W")
        a, b = ((lo, coord), (hi, coord)) if orient == "H" else ((coord, lo), (coord, hi))
        item = PackAlias(alias, "wall_line", handles, layer, key if not key.startswith("_") else None, points=(a, b), box=_bbox([a, b]),
                         meta={"orientation": orient, "coord": coord, "from": lo, "to": hi, "linetype": lt})
        aliases[alias] = item
        walls.append(item)
        for h in handles:
            ledger.put(wall_rows[h], LISTED, "墙线（共线合并）")
        walls_out[key].append(f"  {alias} [{layer}{'' if lt == '实线' else ' ' + lt}] {orient} {'y' if orient == 'H' else 'x'}={coord} 从 {lo} 到 {hi}")
    for r, a, b in oblique:
        alias = new_alias("W")
        key = place(r)
        item = PackAlias(alias, "wall_line", (r.handle,), r.layer, key if not key.startswith("_") else None, points=(a, b), box=_bbox([a, b]),
                         meta={"orientation": "oblique", "linetype": r.lt})
        aliases[alias] = item
        walls.append(item)
        ledger.put(r, LISTED, "墙线（斜）")
        walls_out[key].append(f"  {alias} [{r.layer}] 斜线 {a[0]},{a[1]}→{b[0]},{b[1]}")

    # leaders
    text_items = []
    for r in rows:
        if r.kind == "text" and r.visible and not r.nested and r.entity is not None and r.entity.text is not None and text_value.get(id(r)):
            tb = fr.box(r.entity.text.box)
            text_items.append((r, tb, max(1, fr.length(r.entity.text.height))))
    heights = sorted(h for _, _, h in text_items)
    median_h = heights[len(heights) // 2] if heights else 300
    text_grid = _Buckets(median_h * 4)
    for item in text_items:
        if table_of(item[0].entity.bbox) is None:
            text_grid.add(item[1], item)
    body_grid = _Buckets(median_h * 4)
    for b in bodies:
        if b.box is not None:
            body_grid.add(b.box, b)
    wall_grid = _Buckets(median_h * 4)
    for w in walls:
        wall_grid.add(w.box, w)

    def near_text(p: tuple[int, int]) -> bool:
        return any(_gap(tb, (p[0], p[1], p[0], p[1])) <= LEADER_TEXT_REACH * h for _, tb, h in text_grid.near(p, LEADER_TEXT_REACH * median_h * 3))

    def on_body(p: tuple[int, int]) -> bool:
        reach = LEADER_TIP_REACH * median_h
        for b in body_grid.near(p, reach):
            if b.box is None or not _inside(b.box, p, reach):
                continue
            if b.kind == "circle" or polygon_distance(p, b.points) <= reach:
                return True
        return any(point_segment_distance(p, w.points[0], w.points[1]) <= reach for w in wall_grid.near(p, reach))

    leaders_out: dict[str, list[str]] = defaultdict(list)
    candidates = [(r, [a, b]) for r, a, b in loose if not r.done] + [(r, pts) for r, pts in open_polys]
    for r, pts in sorted(candidates, key=lambda it: (-it[1][0][1], it[1][0][0], it[0].handle)):
        if r.done or table_of(r.entity.bbox) is not None or r.excluded is not None:
            continue
        length = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
        if length <= 0 or length > LEADER_MAX_TEXT_HEIGHTS * median_h:
            continue
        a, b = pts[0], pts[-1]
        if not ((near_text(a) and on_body(b)) or (near_text(b) and on_body(a))):
            continue
        alias = new_alias("L")
        key = place(r)
        aliases[alias] = PackAlias(alias, "leader", (r.handle,), r.layer, key if not key.startswith("_") else None, points=(a, b), box=_bbox(pts),
                                   meta={"pieces": len(pts) - 1, "linetype": r.lt})
        ledger.put(r, LISTED, "引线")
        leaders_out[key].append(f"{alias}[{r.layer}] {a[0]},{a[1]}→{b[0]},{b[1]}")

    # remaining loose lines: merged runs per layer and linetype; remaining open polylines one by one
    runs_out: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    pieces: list[tuple[str, int, int, int, str, str]] = []
    run_rows: dict[str, _Row] = {}
    for r, a, b in loose:
        if r.done or (table_of(r.entity.bbox) is not None and r.excluded is None):
            continue
        run_rows[r.handle] = r
        key = place(r)
        if abs(a[1] - b[1]) <= AXIS_PARALLEL_TOL_MM:
            pieces.append(("H", round((a[1] + b[1]) / 2), a[0], b[0], f"{key}|{r.group}", r.handle))
        elif abs(a[0] - b[0]) <= AXIS_PARALLEL_TOL_MM:
            pieces.append(("V", round((a[0] + b[0]) / 2), a[1], b[1], f"{key}|{r.group}", r.handle))
        else:
            alias = new_alias("S")
            aliases[alias] = PackAlias(alias, "segment", (r.handle,), r.layer, key if not key.startswith("_") else None, points=(a, b), box=_bbox([a, b]),
                                       meta={"linetype": r.lt})
            ledger.put(r, LISTED, "斜线段")
            runs_out[(key, r.layer, r.lt)].append(f"{alias} {a[0]},{a[1]}→{b[0]},{b[1]}")
    for orient, coord, lo, hi, group, handles in merge_collinear(pieces):
        key, layer, lt = group.split("|", 2)
        alias = new_alias("S")
        a, b = ((lo, coord), (hi, coord)) if orient == "H" else ((coord, lo), (coord, hi))
        aliases[alias] = PackAlias(alias, "segment", handles, layer, key if not key.startswith("_") else None, points=(a, b), box=_bbox([a, b]),
                                   meta={"orientation": orient, "linetype": lt, "merged": len(handles)})
        for h in handles:
            ledger.put(run_rows[h], LISTED, "线段（共线合并）")
        runs_out[(key, layer, lt)].append(f"{alias} {orient} {'y' if orient == 'H' else 'x'}={coord} {lo}~{hi}{f'(合{len(handles)})' if len(handles) > 1 else ''}")
    polys_out: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for r, pts in open_polys:
        if r.done or (table_of(r.entity.bbox) is not None and r.excluded is None):
            continue
        alias = new_alias("P")
        key = place(r)
        arcs = len(r.row.get("bulge_arcs") or ())
        aliases[alias] = PackAlias(alias, "polyline", (r.handle,), r.layer, key if not key.startswith("_") else None, points=tuple(pts), box=_bbox(pts),
                                   meta={"arcs": arcs, "linetype": r.lt})
        ledger.put(r, LISTED, "未闭合多段线")
        polys_out[(key, r.layer, r.lt)].append(f"{alias} {len(pts)}点 " + " ".join(f"{p[0]},{p[1]}" for p in pts) + (f" 含弧段{arcs}段" if arcs else ""))

    # arcs, points and other drawables
    others_out: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        if not r.visible or r.done or r.nested:
            continue
        geo = r.row.get("geometry") if isinstance(r.row.get("geometry"), Mapping) else {}
        key = place(r)
        ti = table_of(r.row["bbox"]) if r.row.get("bbox") and r.excluded is None else None
        if r.kind == "arc" and geo.get("center") is not None:
            if ti is not None:
                sketch[cell_at(ti, r.row["bbox"]) or f"G{ti}"]["line"].append(r)
                continue
            c = fr.pt(geo["center"])
            rad = fr.length(float(geo.get("radius") or 0.0))
            alias = new_alias("U")
            aliases[alias] = PackAlias(alias, "arc", (r.handle,), r.layer, key if not key.startswith("_") else None, points=(c,),
                                       box=(c[0] - rad, c[1] - rad, c[0] + rad, c[1] + rad),
                                       meta={"radius": rad, "start": geo.get("start_angle_deg"), "end": geo.get("end_angle_deg"), "linetype": r.lt})
            ledger.put(r, LISTED, "圆弧")
            others_out[key].append(f"  {alias} [{r.layer}{'' if r.lt == '实线' else ' ' + r.lt}] 圆弧 圆心 {c[0]},{c[1]} 半径 {rad} "
                                   f"{float(geo.get('start_angle_deg') or 0):.0f}°→{float(geo.get('end_angle_deg') or 0):.0f}°")
    # native dimensions
    dims_out: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        if not r.visible or r.done or r.nested or not r.dxf.startswith("DIMENSION"):
            continue
        dim = r.row.get("dimension") if isinstance(r.row.get("dimension"), Mapping) else {}
        points = dim.get("definition_points") if isinstance(dim.get("definition_points"), Mapping) else {}
        p1, p2 = points.get("xline1_pt"), points.get("xline2_pt")
        value = dim.get("measurement")
        override = str(dim.get("dimension_text") or "").strip()
        shown = f"{float(value):g}" if isinstance(value, (int, float)) else "?"
        if override and override != "<>":
            shown += f" 改写为「{grade_letters(normalize_text(override, mtext=True).value)}」"
        alias = new_alias("M")
        key = place(r)
        q1 = fr.pt(p1) if p1 else None
        q2 = fr.pt(p2) if p2 else None
        aliases[alias] = PackAlias(alias, "dimension", (r.handle,), r.layer, key if not key.startswith("_") else None, text=shown,
                                   points=tuple(p for p in (q1, q2) if p), box=_bbox([p for p in (q1, q2) if p]) if (q1 or q2) else None,
                                   meta={"subtype": dim.get("subtype")})
        ledger.put(r, LISTED, "尺寸标注实体")
        dims_out[key].append(f"  {alias} [{r.layer}] {dim.get('subtype') or ''} {shown} " + (f"{q1[0]},{q1[1]}~{q2[0]},{q2[1]}" if q1 and q2 else ""))

    # inserts (block references) other than ticks
    inserts_out: dict[str, list[str]] = defaultdict(list)
    attribs: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        if r.dxf == "ATTRIB" and r.visible:
            owner = str(((r.row.get("attrib") or {}).get("owner_handle")) or "").upper().lstrip("0")
            value = _text_value(r)
            attribs[owner].append(value)
    used_blocks: dict[str, str] = {}
    insert_groups: dict[tuple, list[_Row]] = {}
    for r in sorted(inserts.values(), key=lambda r: (str(r.row.get("block_name")), -r.row["bbox"][3], r.row["bbox"][0], r.handle)):
        if not r.visible or r.done:
            continue
        info = source.get(r.handle) if source is not None else None
        ins = info.get("insertion_point") if info else None
        p = fr.pt(ins) if ins else fr.pt(((r.row["bbox"][0] + r.row["bbox"][2]) / 2, (r.row["bbox"][1] + r.row["bbox"][3]) / 2))
        rot = round(math.degrees(float(info.get("rotation") or 0.0)) % 360.0, 1) if info else None
        scl = tuple(round(float(s), 4) for s in (info.get("scale") or ())[:2]) if info and isinstance(info.get("scale"), (list, tuple)) else ()
        key = (place(r), str(r.row.get("block_name") or "?"), p, rot, scl, tuple(attribs.get(r.handle, [])), bool(ins))
        insert_groups.setdefault(key, []).append(r)
    for (key, name, p, rot, scl, values, has_ins), group in insert_groups.items():
        r = group[0]
        alias = new_alias("I")
        ti = table_of(r.row["bbox"]) if r.excluded is None else None
        where = f" 位于{cell_at(ti, r.row['bbox']) or f'G{ti}'}" if ti else ""
        aliases[alias] = PackAlias(alias, "insert", tuple(x.handle for x in group), r.layer, key if not key.startswith("_") else None, text=name,
                                   points=(p,), box=fr.box(r.row["bbox"]), meta={"block": name, "attributes": list(values), "copies": len(group)})
        ledger.put(r, LISTED, "图块插入")
        for dup in group[1:]:
            ledger.put(dup, SUMMARISED, "重叠重复的图块插入", "同图块同插入点同旋转缩放的复本，合并到一行并写“×n”")
        used_blocks.setdefault(name, r.handle)
        scale_txt = f" 比例 {scl[0]:g}×{scl[1]:g}" if len(scl) == 2 and any(abs(s - 1.0) > 1e-6 for s in scl) else ""
        inserts_out[key].append(f"  {alias} [{r.layer}] 图块「{name}」插入点 {p[0]},{p[1]}"
                                f"{f' 旋转{rot:g}°' if rot else ''}{scale_txt}{where}"
                                + (f" 属性：{' | '.join(values)}" if values else "") + ("" if has_ins else "（插入点取外框中心）")
                                + (f" ×{len(group)}" if len(group) > 1 else ""))
        for x in group:
            for n in nested_by_insert.get(x.handle, ()):
                if n.visible:
                    ledger.put(n, SUMMARISED, "图块内图元", "每种图块定义的内容在“图块定义”描述一次，各插入实例见“图块插入”")
    for r in rows:
        if r.dxf == "ATTRIB" and r.visible:
            ledger.put(r, SUMMARISED, "图块属性值", "写在所属图块插入行的“属性”里")

    # nested rows of inserts we did not see (e.g. insert row missing) → summarised with block content
    for r in rows:
        if r.nested and r.visible and not r.done:
            ledger.put(r, SUMMARISED, "图块内图元", "每种图块定义的内容在“图块定义”描述一次，各插入实例见“图块插入”")

    # texts outside tables (all of them, frame and title block included)
    texts_out: dict[str, dict[tuple[str, int], list[str]]] = defaultdict(lambda: defaultdict(list))
    clusters: dict[tuple, list[list[_Row]]] = defaultdict(list)
    for r in sorted((r for r in rows if r.kind == "text" and r.visible and not r.done and not r.nested and r.entity is not None and r.entity.text is not None),
                    key=lambda r: (r.layer, -r.entity.text.box[3], r.entity.text.box[0], r.handle)):
        if r.excluded is None and table_of(r.entity.bbox) is not None:
            continue  # texts inside a table outside every cell are written with the table
        value = text_value.get(id(r)) or _text_value(r)
        key = (place(r), r.layer, value, round(r.entity.text.height, 3), round(r.entity.text.rotation_deg % 360.0))
        for cluster in clusters[key]:
            if _overlap_share(cluster[0].entity.text.box, r.entity.text.box) >= 0.5:
                cluster.append(r)
                break
        else:
            clusters[key].append([r])
    for (key, layer, value, _, _), group in sorted(clusters.items(), key=lambda kv: (kv[0][0], kv[0][1], -kv[1][0][0].entity.text.box[3])):
        for cluster in group:
            r = cluster[0]
            c = fr.pt(r.entity.text.center)
            h = max(1, fr.length(r.entity.text.height))
            alias = new_alias("T")
            aliases[alias] = PackAlias(alias, "text", tuple(x.handle for x in cluster), r.layer, key if not key.startswith("_") else None, text=value,
                                       points=(c,), box=fr.box(r.entity.text.box), height=h,
                                       meta={"rotation": round(r.entity.text.rotation_deg % 360.0, 1), "role": r.role, "dxf": r.dxf, "copies": len(cluster)})
            ledger.put(r, LISTED, "文字")
            for dup in cluster[1:]:
                ledger.put(dup, SUMMARISED, "重叠重复的文字", "同图层同内容同字高、位置重叠的复本，合并到一行并写“×n”")
            texts_out[key][(r.layer, h)].append(
                f"{alias}「{value}」@{c[0]},{c[1]}{_rot(r.entity.text.rotation_deg)}{dimension_note(r.handle, fr)}{f' ×{len(cluster)}' if len(cluster) > 1 else ''}")

    # detail sketches inside table cells
    sketch_out: dict[int, list[str]] = defaultdict(list)
    sketch_count = 0
    detail_dimensions: dict[str, tuple[PackDimension, ...]] = {}
    for alias in sorted(sketch, key=lambda a: [int(x) if x.isdigit() else x for x in re.split(r"[G-]", a) if x]):
        parts = sketch[alias]
        ti = int(alias[1:].split("-")[0])
        geom = [r for kind in ("dot", "hoop", "bar", "line", "dimline", "hatch") for r in parts.get(kind, ())]
        loose_texts = [r for r in parts.get("text", ()) if not r.done]
        if not geom and not loose_texts:
            continue
        lines_here: list[str] = []
        if geom:
            sketch_count += 1
            xs = [r.row["bbox"][0] for r in geom] + [r.row["bbox"][2] for r in geom]
            ys = [r.row["bbox"][1] for r in geom] + [r.row["bbox"][3] for r in geom]
            ox, oy = min(xs), min(ys)
            cell_texts = [row_of_handle[hd] for hd in (aliases[alias].handles if alias in aliases else ()) if hd in row_of_handle]
            ratios = sorted(dim_of_text[t.handle].ratio for t in cell_texts if t.handle in dim_of_text)
            agree = [x for x in ratios if abs(x - statistics.median(ratios)) <= 0.03 * statistics.median(ratios)] if ratios else []
            if len(agree) >= 2:
                k_detail = statistics.median(agree)
                local = _Frame((ox, oy), k_detail)
                unit_note = f"本大样实际毫米（由 {len(agree)} 处尺寸文字推得，约 1:{k_detail / paper_mm_per_unit:.0f}）"
                detail_dimensions[alias] = tuple(
                    PackDimension(c.value, "x", local.x(c.start), local.x(c.end)) if c.orientation == "horizontal"
                    else PackDimension(c.value, "y", local.y(c.start), local.y(c.end))
                    for c in (dim_of_text[t.handle] for t in cell_texts if t.handle in dim_of_text)
                )
            else:
                local = _Frame((ox, oy), paper_mm_per_unit)
                unit_note = "纸面毫米（大样比例未能由尺寸文字证实）"
            w, h = local.length(max(xs) - ox), local.length(max(ys) - oy)
            lines_here.append(f"  大样@{alias} 外框左下角 {fr.x(ox)},{fr.y(oy)}，宽×高 {w}×{h}；以下坐标相对外框左下角，单位为{unit_note}")
            if cell_texts:
                items = []
                for t in sorted(cell_texts, key=lambda t: (-t.entity.text.center[1], t.entity.text.center[0])):
                    c = local.pt(t.entity.text.center)
                    items.append(f"「{text_value.get(id(t)) or _text_value(t)}」@{c[0]},{c[1]}{_rot(t.entity.text.rotation_deg)}{dimension_note(t.handle, local)}")
                lines_here.append("    文字位置：" + "; ".join(items))
            dots = parts.get("dot", [])
            if dots:
                pos = sorted(local.pt(((d.row["bbox"][0] + d.row["bbox"][2]) / 2, (d.row["bbox"][1] + d.row["bbox"][3]) / 2)) for d in dots)
                layers = Counter(d.layer for d in dots)
                lines_here.append(f"    钢筋点 {len(dots)} 个 [{', '.join(f'{k} {v}' for k, v in layers.items())}]：" + " ".join(f"{p[0]},{p[1]}" for p in pos))
                for d in dots:
                    ledger.put(d, SUMMARISED, "大样钢筋点", "按大样写根数和每个点的相对位置")
            hoops = parts.get("hoop", [])
            if hoops:
                descs = []
                for hp in hoops:
                    pts = _simplify([local.pt(p) for p in hp.entity.points])
                    b = _bbox(pts) if pts else (0, 0, 0, 0)
                    descs.append(f"{b[0]},{b[1]}~{b[2]},{b[3]}({b[2] - b[0]}×{b[3] - b[1]})")
                    ledger.put(hp, SUMMARISED, "大样闭合箍筋", "按大样写道数和每道箍的相对外框")
                lines_here.append(f"    闭合箍 {len(hoops)} 道 [{', '.join(f'{k} {v}' for k, v in Counter(x.layer for x in hoops).items())}]：" + " ".join(descs))
            bars = parts.get("bar", [])
            if bars:
                bx = [local.pt(p) for b in bars for p in b.entity.points] or [(0, 0)]
                rng = _bbox(bx)
                spans = []
                for b in bars:
                    pts = [local.pt(p) for p in b.entity.points]
                    if pts:
                        spans.append(f"{pts[0][0]},{pts[0][1]}→{pts[-1][0]},{pts[-1][1]}")
                    ledger.put(b, SUMMARISED, "大样拉筋/钢筋线（未闭合）", "按大样写根数、范围和每根的两端点")
                lines_here.append(f"    拉筋/钢筋线 {len(bars)} 根 [{', '.join(f'{k} {v}' for k, v in Counter(x.layer for x in bars).items())}] 范围 {rng[0]},{rng[1]}~{rng[2]},{rng[3]}："
                                  + " ".join(spans))
            outline = parts.get("line", [])
            if outline:
                pieces_l = []
                other_desc = []
                for o in outline:
                    if o.entity is not None and o.kind == "segment" and o.entity.points:
                        a, b = local.pt(o.entity.points[0]), local.pt(o.entity.points[-1])
                        if abs(a[1] - b[1]) <= AXIS_PARALLEL_TOL_MM:
                            pieces_l.append(("H", round((a[1] + b[1]) / 2), a[0], b[0], o.group, o.handle))
                            continue
                        if abs(a[0] - b[0]) <= AXIS_PARALLEL_TOL_MM:
                            pieces_l.append(("V", round((a[0] + b[0]) / 2), a[1], b[1], o.group, o.handle))
                            continue
                        other_desc.append(f"[{o.layer}] {a[0]},{a[1]}→{b[0]},{b[1]}")
                    elif o.entity is not None and o.entity.points:
                        pts = [local.pt(p) for p in o.entity.points]
                        tag = "闭合" if o.entity.closed else "折线"
                        if o.kind == "circle":
                            tag = "圆"
                        other_desc.append(f"[{o.layer}{'' if o.lt == '实线' else ' ' + o.lt}] {tag} " + " ".join(f"{p[0]},{p[1]}" for p in pts))
                    else:
                        geo = o.row.get("geometry") or {}
                        if geo.get("center") is not None:
                            c = local.pt(geo["center"])
                            other_desc.append(f"[{o.layer}] 圆弧 圆心 {c[0]},{c[1]} 半径 {local.length(float(geo.get('radius') or 0))}")
                        else:
                            b = local.box(o.row["bbox"])
                            other_desc.append(f"[{o.layer}] {o.dxf} 外框 {b[0]},{b[1]}~{b[2]},{b[3]}")
                    ledger.put(o, LISTED, "大样轮廓线")
                merged = merge_collinear(pieces_l)
                by_group: dict[str, list[str]] = defaultdict(list)
                for orient, coord, lo, hi, group, handles in merged:
                    layer, lt = group.split("|", 1)
                    by_group[f"{layer}{'' if lt == '实线' else ' ' + lt}"].append(f"{orient}{'y' if orient == 'H' else 'x'}={coord} {lo}~{hi}")
                    for hd in handles:
                        row = next((x for x in outline if x.handle == hd), None)
                        if row is not None:
                            ledger.put(row, LISTED, "大样轮廓线")
                for g, items in by_group.items():
                    lines_here.append(f"    轮廓线 [{g}] {len(items)} 条：" + "; ".join(items))
                if other_desc:
                    lines_here.append("    其它线：" + "; ".join(other_desc))
            dimlines = parts.get("dimline", [])
            for d in dimlines:
                ledger.put(d, REDUNDANT, "大样尺寸线及界线", "尺寸数值连同起止坐标已写在该大样的“文字位置”行（“尺寸 x a~b”）")
            hatches = parts.get("hatch", [])
            for hr in hatches:
                loops = [_simplify([local.pt(p) for p in loop]) for loop in _fill_loops(hr.row)]
                pattern = (source.get(hr.handle) or {}).get("pattern_name") if source is not None else None
                lines_here.append(f"    填充 [{hr.layer}] 图案={pattern or '?'} " + " | ".join(" ".join(f"{p[0]},{p[1]}" for p in lp) for lp in loops if lp))
                ledger.put(hr, LISTED, "大样填充")
        if loose_texts:
            items = []
            for r in loose_texts:
                c = fr.pt(r.entity.text.center)
                alias_t = new_alias("T")
                value = text_value.get(id(r)) or _text_value(r)
                h = max(1, fr.length(r.entity.text.height))
                aliases[alias_t] = PackAlias(alias_t, "text", (r.handle,), r.layer, None, text=value, points=(c,), box=fr.box(r.entity.text.box),
                                             height=h, meta={"rotation": round(r.entity.text.rotation_deg % 360.0, 1), "role": r.role, "dxf": r.dxf})
                ledger.put(r, LISTED, "表格内单元格外文字")
                items.append(f"{alias_t}「{value}」@{c[0]},{c[1]} h{h}{_rot(r.entity.text.rotation_deg)}")
            lines_here.append(f"  表内其它文字（不在单元格内）@{alias}：" + "; ".join(items))
        sketch_out[ti].extend(lines_here)

    # points, rows the reader skipped, anything else drawable: listed with type and extent
    for r in rows:
        if not r.visible or r.done or r.nested:
            continue
        if r.kind == "text" and (r.entity is None or not _text_value(r)):
            ledger.put(r, REDUNDANT, f"空文字（{r.dxf}）", "内容为空（如空属性定义），不承载信息")
            continue
        box = r.row.get("bbox")
        key = place(r)
        if r.dxf == "POINT":
            geo = r.row.get("geometry") or {}
            loc = geo.get("location") or geo.get("point") or (box or [0.0, 0.0])[:2]
            alias = new_alias("V")
            p = fr.pt(loc)
            aliases[alias] = PackAlias(alias, "point", (r.handle,), r.layer, key if not key.startswith("_") else None, points=(p,),
                                       box=(p[0], p[1], p[0], p[1]))
            ledger.put(r, LISTED, "点")
            others_out[key].append(f"  {alias} [{r.layer}] 点 {p[0]},{p[1]}")
        elif box:
            alias = new_alias("V")
            b = fr.box(box)
            aliases[alias] = PackAlias(alias, "other", (r.handle,), r.layer, key if not key.startswith("_") else None, box=b,
                                       meta={"dxf": r.dxf, "linetype": r.lt})
            ledger.put(r, LISTED, f"其它图元（{r.dxf}）")
            others_out[key].append(f"  {alias} [{r.layer}{'' if r.lt == '实线' else ' ' + r.lt}] {r.dxf} 外框 {b[0]},{b[1]},{b[2]},{b[3]}")
        else:
            ledger.put(r, REDUNDANT, f"无几何的图元（{r.dxf}）", "解析数据里没有位置和形状，图上画不出")

    # ---------------------------------------------------------------- write
    head: list[str] = []
    sheet_number = str(sheet.context.get("title_block_drawing_number") or sheet.formal_number or "")
    title = str(sheet.context.get("original_title") or sheet.title or "")
    view_type = sheet.context.get("view_type") or (scale_view.view_type if scale_view is not None else None)
    if mm_per_unit is not None:
        scale_note = f"比例 {scale_text or '未写'}（由图面得到：{'、'.join(scale_basis)}；图面 1 单位 = 实际 {mm_per_unit:g} mm）"
        unit_note = "单位：毫米（实际尺寸），坐标取整"
    else:
        scale_note = "比例未能由图面证实"
        unit_note = "单位：图面绘图单位（比例未证实，数值不是实际毫米）"
    head.append(f"# 本图解析数据（{PACK_VERSION}，只压缩形式、不删内容）drawing_id={sheet.drawing_id}；标题栏图号={sheet_number}；图名={title}")
    head.append(f"## 约定：{unit_note}；原点 = 图框左下角，x 向右为正，y 向上为正；{scale_note}。")
    head.append(f"## 钢筋级别符号已转写：{GRADE_NAMES}；例 C12@100 = HRB400 直径12 间距100。MTEXT 格式码已解码（段落换行写作 / ）。")
    grade_line = len(head)
    head.append("## 属性：[图层 线型] 写在每组开头；线型不写即实线，“虚线”常表示下层、被遮挡或另一层的构件，“点划线”常是轴线/中心线；"
                "字高 h 为实际毫米（区分图名、说明和普通标注），r=旋转角；解析数据不含实体颜色。")
    plotting = _broken_line_plotting(rows, drawing_ltscale(port), mm_per_unit)
    if plotting:
        head.append(plotting)
    head.append("## 别名：T 文字 O 闭合轮廓/圆 H 填充 K 四条散线围成的矩形 S 线段(共线合并) P 未闭合多段线 U 圆弧 L 引线 W 墙线 M 尺寸标注实体 I 图块插入 V 点 "
                "G表-行-列 表格单元格；回答只能引用这些别名。格式：R=矩形 x0,y0,x1,y1 (宽x×高y)；POLY=多边形；H/V=水平/竖直线 y=/x= 常数 起~止。")

    # index
    def count_line(key: str) -> str:
        n = Counter()
        for a in aliases.values():
            if a.view == key:
                n[a.kind] += 1
        names = {"outline": "轮廓", "circle": "圆", "hatch": "填充", "frame": "散线矩形", "segment": "线段", "polyline": "多段线", "arc": "圆弧",
                 "leader": "引线", "wall_line": "墙线", "dimension": "尺寸实体", "insert": "图块", "text": "文字", "point": "点"}
        return "、".join(f"{names.get(k, k)} {v}" for k, v in n.most_common())

    head.append("\n## 本图索引")
    for v in views:
        tables_here = [ti for ti, g in enumerate(grids, start=1) if _inside(fr.box(split.views[[x.key for x in views].index(v.key)].bbox), fr.pt(((g.bbox[0] + g.bbox[2]) / 2, (g.bbox[1] + g.bbox[3]) / 2)))]
        head.append(f"- 视图「{v.title or v.key}」（{v.kind}{'，' + v.scale_text if v.scale_text else ''}）范围 {v.box[0]},{v.box[1]},{v.box[2]},{v.box[3]}："
                    f"{count_line(v.key) or '无'}" + (f"；表格 {', '.join('G' + str(t) for t in tables_here)}" if tables_here else ""))
    for ti, grid in enumerate(grids, start=1):
        gbox = fr.box(grid.bbox)
        title_cell = next((c.content.text for c in grid.cells if "title_row" in c.hints and c.content is not None), None)
        n_sketch = sum(1 for a in sketch if a.startswith(f"G{ti}-") and any(sketch[a].get(k) for k in ("dot", "hoop", "bar", "line")))
        head.append(f"- 表格 G{ti}{'「' + grid_letters(title_cell) + '」' if title_cell else ''} 范围 {gbox[0]},{gbox[1]},{gbox[2]},{gbox[3]}：{len(grid.rows)} 行 × {len(grid.cols)} 列"
                    + (f"，大样 {n_sketch} 个" if n_sketch else ""))
    notes = [(n, view_title.get(v.key)) for v in split.views for n in v.notes]
    for block, owner in notes:
        head.append(f"- 说明块「{grid_letters(block.header) or '无标题'}」（{owner}）{len(block.items)} 条")
    head.append("- 图框、标题栏与图框外内容：见同名一节")

    # axes
    for v in views:
        labelled_x = sorted((a for a in axes if a.view == v.key and a.label and a.orientation == "x"), key=lambda a: a.coord)
        labelled_y = sorted((a for a in axes if a.view == v.key and a.label and a.orientation == "y"), key=lambda a: a.coord)
        bare = sorted((a for a in axes if a.view == v.key and not a.label), key=lambda a: (a.orientation, a.coord))
        if not (labelled_x or labelled_y or bare):
            continue
        head.append(f"\n## 轴网（{v.title}；轴号=坐标；定位只用有轴号的轴线，分轴号如 1/A 也算有轴号）")
        head.append("竖向轴线（x）：" + "  ".join(f"{a.label}={a.coord}" for a in labelled_x))
        head.append("横向轴线（y）：" + "  ".join(f"{a.label}={a.coord}" for a in labelled_y))
        if bare:
            head.append("无轴号辅助线（不作定位基准）：" + "  ".join(f"{a.orientation}={a.coord}" for a in bare))

    def emit(key: str, out: list[str]) -> None:
        groups_outline = [g for g in sections.get(key, ()) if g[0] == "outline"]
        if groups_outline:
            out.append("### 闭合轮廓与圆（按图层、线型；有填充的写“已填充”）")
            for _, layer, lt, block in groups_outline:
                out.append(f"[{layer}{'' if lt == '实线' else ' ' + lt}] {len(block)} 个")
                for alias, desc in block:
                    meta = aliases[alias].meta
                    filled = f" 已填充({meta.get('fill_pattern')}，{meta.get('filled_by')})" if meta.get("filled_by") else ""
                    out.append(f"  {alias} {desc}{filled}")
        rects = [(k, v) for k, v in rects_out.items() if k[0] == key]
        if rects:
            out.append("### 四条散线围成的矩形")
            for (k, layer, lt), items in rects:
                out.append(f"[{layer}{'' if lt == '实线' else ' ' + lt}] {len(items)} 个：" + "; ".join(f"{a} {d}" for a, d in items))
        hatches = [(k, v) for k, v in hatch_rows_out.items() if k[0] == key]
        if hatches:
            out.append("### 填充（边界不与闭合轮廓重合的）")
            for (k, layer), items in hatches:
                out.append(f"[{layer}] {len(items)} 个")
                out.extend(items)
        if walls_out.get(key):
            out.append(f"### 墙线（同层同线型共线合并后 {len(walls_out[key])} 条；H=水平线 y=常数，V=竖直线 x=常数）")
            out.extend(walls_out[key])
        runs = [(k, v) for k, v in runs_out.items() if k[0] == key]
        if runs:
            out.append("### 其它线段（按图层、线型，共线合并；合n=由n条合成）")
            for (k, layer, lt), items in sorted(runs, key=lambda kv: (kv[0][1], kv[0][2])):
                out.append(f"[{layer}{'' if lt == '实线' else ' ' + lt}] {len(items)} 条：" + "; ".join(items))
        polys = [(k, v) for k, v in polys_out.items() if k[0] == key]
        if polys:
            out.append("### 未闭合多段线")
            for (k, layer, lt), items in sorted(polys, key=lambda kv: (kv[0][1], kv[0][2])):
                out.append(f"[{layer}{'' if lt == '实线' else ' ' + lt}] {len(items)} 条：" + "; ".join(items))
        if others_out.get(key):
            out.append("### 圆弧、点")
            out.extend(others_out[key])
        if leaders_out.get(key):
            out.append(f"### 引线（{len(leaders_out[key])} 条，两端点；一端靠近文字，另一端落在构件或墙线上）")
            out.append("  " + "; ".join(leaders_out[key]))
        if dims_out.get(key):
            out.append("### 尺寸标注实体（数值 两界线点）")
            out.extend(dims_out[key])
        if inserts_out.get(key):
            out.append("### 图块插入")
            out.extend(inserts_out[key])
        if texts_out.get(key):
            out.append("### 文字（按图层、字高）")
            for (layer, h), items in sorted(texts_out[key].items()):
                numeric = sum(1 for row in items if re.search(r"「[\d.+\-]+」", row))
                kind = "尺寸数字" if numeric > len(items) * 0.8 else "文字"
                out.append(f"[{layer}] 字高{h} {kind} {len(items)}：" + "; ".join(items))

    sections_out: list[tuple[str, tuple[str, ...]]] = []
    for v in views:
        out = [f"\n## 视图「{v.title or v.key}」（{v.kind}）"]
        emit(v.key, out)
        tables_here = [ti for ti, g in enumerate(grids, start=1) if _inside(v.box, fr.pt(((g.bbox[0] + g.bbox[2]) / 2, (g.bbox[1] + g.bbox[3]) / 2)))]
        for ti in tables_here:
            grid = grids[ti - 1]
            gbox = fr.box(grid.bbox)
            out.append(f"### 表格 G{ti} 范围 x={gbox[0]}..{gbox[2]} y={gbox[1]}..{gbox[3]}，{len(grid.rows)} 行 × {len(grid.cols)} 列（单元格别名 G表号-行-列，合并格用左上角）")
            by_row: dict[int, list[str]] = defaultdict(list)
            for c in cells:
                if c.table != ti:
                    continue
                span = f"(跨{c.row_span}行{c.col_span}列)" if c.row_span > 1 or c.col_span > 1 else ""
                by_row[c.row].append(f"{c.alias}{span}: {c.text or '∅'}")
            for rr in sorted(by_row):
                out.append(f"  r{rr} | " + " | ".join(by_row[rr]))
            if sketch_out.get(ti):
                out.append(f"### 表格 G{ti} 内的大样（按单元格）")
                out.extend(sketch_out[ti])
        sections_out.append((v.key, tuple(out)))
    tables_in_views = {ti for v in views for ti, g in enumerate(grids, start=1)
                       if _inside(v.box, fr.pt(((g.bbox[0] + g.bbox[2]) / 2, (g.bbox[1] + g.bbox[3]) / 2)))}
    rest = ["\n## 未归入任何视图的内容"]
    emit("_unassigned", rest)
    for ti, grid in enumerate(grids, start=1):
        if ti in tables_in_views:
            continue
        rest.append(f"### 表格 G{ti}")
        for c in cells:
            if c.table == ti:
                rest.append(f"  {c.alias}: {c.text or '∅'}")
        rest.extend(sketch_out.get(ti, ()))
    if len(rest) > 1:
        sections_out.append(("_unassigned", tuple(rest)))
    frame_out = ["\n## 图框、标题栏与图框外内容（图框线和标题栏格线当冗余未列）"]
    emit("_frame", frame_out)
    sections_out.append(("_frame", tuple(frame_out)))

    # block definitions, once each
    blocks_out = ["\n## 图块定义（每种描述一次；坐标相对第一个插入实例的插入点，未旋转缩放前的形状以实例为准）"]
    for name, first in sorted(used_blocks.items()):
        ins_row = inserts.get(first)
        info = source.get(first) if source is not None else None
        base = info.get("insertion_point") if info and info.get("insertion_point") else None
        nested = nested_by_insert.get(first, [])
        comp = dict(ins_row.row.get("composition") or {}) if ins_row is not None else {}
        n_ins = len(block_inserts.get(name, ()))
        desc: list[str] = []
        local = _Frame((base[0], base[1]) if base else (ins_row.row["bbox"][0], ins_row.row["bbox"][1]), mm_per_unit or 1.0)
        for n in nested:
            geo = n.row.get("geometry") if isinstance(n.row.get("geometry"), Mapping) else {}
            if n.kind == "text":
                desc.append(f"文字「{_text_value(n)}」")
            elif n.dxf == "HATCH":
                loops = _fill_loops(n.row)
                desc.append("填充 " + " | ".join(" ".join(f"{p[0]},{p[1]}" for p in (local.pt(q) for q in lp)) for lp in loops))
            elif geo.get("points"):
                desc.append(("闭合 " if geo.get("closed") else "折线 ") + " ".join(f"{p[0]},{p[1]}" for p in (local.pt(q) for q in geo["points"])))
            elif geo.get("start") is not None and geo.get("end") is not None:
                a, b = local.pt(geo["start"]), local.pt(geo["end"])
                desc.append(f"线 {a[0]},{a[1]}→{b[0]},{b[1]}")
            elif geo.get("center") is not None:
                c = local.pt(geo["center"])
                desc.append(f"圆/弧 圆心 {c[0]},{c[1]} 半径 {local.length(float(geo.get('radius') or 0))}")
            else:
                desc.append(f"{n.dxf}")
        blocks_out.append(f"- 图块「{name}」插入 {n_ins} 次；组成 {', '.join(f'{k}×{v}' for k, v in comp.items()) or '?'}；内容：" + ("; ".join(desc) or "（无可见内容）"))
    if len(blocks_out) > 1:
        sections_out.append(("_blocks", tuple(blocks_out)))

    if _OTHER_GRADE_RE.search("\n".join(line for _, lines in sections_out for line in lines)):
        head.insert(grade_line, "## 字体码 %%134–%%139 原样保留：是图面字体里的另一种钢筋符号，解析数据不能确定其级别；"
                                "例 12%%13918 = 12 根、直径 18、符号码 139。")
    entries, totals = ledger.finish(rows)
    ledger_out = ["\n## 未逐条列出的内容（账）",
                  f"本图共 {totals['total']} 个图元：逐条列出 {totals.get(LISTED, 0)}；汇总 {totals.get(SUMMARISED, 0)}；当冗余未列 {totals.get(REDUNDANT, 0)}；"
                  f"不出图未列 {totals.get(NOT_PLOTTED, 0)}；未归类 {totals.get('unclassified', 0)}。"]
    for treatment in (SUMMARISED, REDUNDANT, NOT_PLOTTED, "unclassified"):
        group = [e for e in entries if e.treatment == treatment]
        if not group:
            continue
        ledger_out.append(f"{TREATMENT_NAMES.get(treatment, '未归类')}：")
        for e in sorted(group, key=lambda e: -e.count):
            layers = "，".join(f"{k} {v}" for k, v in list(e.layers.items())[:8])
            ledger_out.append(f"- {e.category} {e.count} 个 [{layers}]：{e.reason}")
    sections_out.append(("_ledger", tuple(ledger_out)))

    return SheetPack(
        drawing_id=sheet.drawing_id,
        sheet_number=sheet_number,
        title=title,
        view_type=str(view_type) if view_type else None,
        scale_text=scale_text,
        scale_basis=scale_basis,
        mm_per_unit=mm_per_unit,
        paper_mm_per_unit=paper_mm_per_unit,
        origin=(float(origin_box[0]), float(origin_box[1])),
        head=tuple(head),
        sections=tuple(sections_out),
        aliases=MappingProxyType(aliases),
        axes=tuple(axes),
        views=tuple(views),
        cells=tuple(cells),
        ledger=entries,
        totals=MappingProxyType(totals),
        excluded=MappingProxyType(dict(Counter(item.reason for item in split.excluded if not item.entity.nested))),
        flags=tuple(dict.fromkeys(flags)),
        source_revision=sheet.source_revision,
        detail_dimensions=MappingProxyType(detail_dimensions),
    )


__all__ = [
    "AxisLine",
    "GRADE_LETTERS",
    "LedgerEntry",
    "PACK_VERSION",
    "PackAlias",
    "PackCell",
    "PackDimension",
    "PackView",
    "SPLIT_TOKENS",
    "SheetPack",
    "SourcePayloads",
    "build_sheet_pack",
    "grade_letters",
    "linetype_label",
    "merge_collinear",
    "point_in_polygon",
    "point_segment_distance",
    "polygon_distance",
]
