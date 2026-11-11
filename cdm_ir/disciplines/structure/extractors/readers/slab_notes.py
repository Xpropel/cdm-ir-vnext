"""Slab sheet notes: the sheet-level slab field of one slab-plan view.

``read_slab_notes(view) -> SlabField`` reads the numbered note items of a view (its own
note blocks first, then the sheet's shared blocks) and returns what the drawing states
for every unmarked panel of that view (板区格的图纸级规定):

- ``default_thickness`` — "（平面图中未特殊注明的）现浇板厚均为N", "除（特别）注明外（,）板厚均为N",
  "未注明处板厚N" (mm; outside 60–400 mm the value is kept and flagged ``implausible_thickness``);
- ``default_top_elevation`` — "（其余 / 除注明外）现浇板面（板顶）结构标高X", "结构标高:X", or a
  range for a sloped roof ("屋面采用结构找坡,屋面标高见22.500-23.000"), with ``elevation_kind``;
- ``exceptions`` — scoped clauses the rules understand: a room ("卫生间:7.700",
  "电梯机房,排烟机房板面标高22.450") or an axis range ("9-10轴…结构标高28.250"),
  each with how far its scope could be located on this view (``binding``);
- ``unparsed_clauses`` — sentences that mention 标高 / 板厚 / ``h=`` together with a number
  but that no rule consumed, the sentences (or note items) whose values were withdrawn
  because the reader cannot explain all of them, and the note items no rule read anything
  of that still drop, raise or thicken a slab or give an elevation ("2.卫生间降板50"),
  verbatim with handles (input of the clause assist; never guessed here);
- ``missing`` — why a default is absent. Nothing is filled from the title or elsewhere.

A value is kept only when the reader explains all of its sentence, and every sentence of its
note item that holds no value of its own: rules' matches, slope / no-slab statements, and
remarks that cannot change a slab value ("配筋见平面图所示"). Any other word may make the value
relative ("卫生间板面标高-0.050,即降板50"), confine it to some members ("1-2轴悬挑板厚150") or
to a condition ("跨度大于4.5m的板,板厚150"), so the reader abstains rather than state a wrong
fact. Room names must read as rooms (卫生间, 电梯机房 — not 悬挑板, 降板区); the words between
an axis range and 板 / 标高 must repeat the view title (楼梯电梯 on the stair-core roof plan);
a top elevation farther than ``VIEW_LEVEL_TOLERANCE_M`` from the view's own level (its title,
else its default top elevation) is not read as a slab top of that view.

Every value carries the CAD handles of the note lines it came from. ``raw`` is the matched
clause in normalised form (NFKC: full-width punctuation folded); ``source_raw`` is the CAD
text verbatim. Elevations are metres, thicknesses millimetres, exactly as written; they do
not depend on the drawing scale. Deterministic only: no LLM, no network.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from .entities import Box, Entity, Point, box_union
from .levels import LevelRange
from .subviews import NoteBlock, SubView

# =========================================================================== local base workarounds
# Everything in this section belongs in the WP-A base and is kept here, in one place, until it
# moves there: per-line character spans of note items (the base's ``NoteItem`` has none, so
# ``_block_items`` re-splits note lines with the base's own ``NOTE_HEADER_RE`` / ``NOTE_ITEM_RE``,
# which are not part of its exports), the top-level owner handle, a ``(drawing_id, handle)``
# reference, a picklable read-only mapping, and the geometry helpers shared by ``slab_faces``,
# ``slab_rebar`` and ``marked_slab``.

from .subviews import NOTE_HEADER_RE, NOTE_ITEM_RE  # noqa: E402  (not exported by the base)

LOOP_TOL_UNITS = 0.02


class HandleRef(NamedTuple):
    """A cited entity: the handle resolves on ``drawing_id`` (never on another sheet)."""

    drawing_id: str
    handle: str


def owner_handle(entity: Entity) -> str:
    """The handle to cite: the INSERT's for a nested block row (inner handles repeat)."""

    return entity.owner_handle if entity.nested else entity.handle


class FrozenMap(dict):
    """A read-only ``dict`` for mapping fields of records.

    Unlike ``MappingProxyType`` it pickles, deep-copies and goes through ``dataclasses.asdict``;
    every reading method of ``dict`` works, every mutating one raises ``TypeError``.
    """

    __slots__ = ()

    def _readonly(self, *args: Any, **kwargs: Any) -> Any:
        raise TypeError(f"{type(self).__name__} is read-only")

    __setitem__ = __delitem__ = __ior__ = _readonly
    clear = pop = popitem = setdefault = update = _readonly

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (dict(self),))

    def __hash__(self) -> int:  # type: ignore[override]
        return hash(frozenset(self.items()))


def to_plain(value: Any) -> Any:
    """A JSON-ready copy of a record: dataclasses become dicts (fields whose metadata has
    ``plain=False`` are left out), mappings become dicts, tuples become lists."""

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: to_plain(getattr(value, item.name))
            for item in dataclasses.fields(value)
            if item.metadata.get("plain", True)
        }
    if isinstance(value, Mapping):
        return {str(key): to_plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_plain(item) for item in value]
    return value


def angle_gap(a: float, b: float) -> float:
    """Difference of two undirected angles in degrees (0–90)."""

    gap = abs(a - b) % 180.0
    return min(gap, 180.0 - gap)


def polygon_area(points: Sequence[Point]) -> float:
    """Signed shoelace area (positive counter-clockwise)."""

    total = 0.0
    for index, (x0, y0) in enumerate(points):
        x1, y1 = points[(index + 1) % len(points)]
        total += x0 * y1 - x1 * y0
    return total / 2.0


def point_in_polygon(point: Point, polygon: Sequence[Point]) -> bool:
    """Even-odd rule; boundary points count as inside only by floating-point chance."""

    x, y = point
    inside = False
    count = len(polygon)
    for index in range(count):
        x0, y0 = polygon[index]
        x1, y1 = polygon[(index + 1) % count]
        if (y0 > y) != (y1 > y):
            cross = x0 + (y - y0) * (x1 - x0) / (y1 - y0)
            if x < cross:
                inside = not inside
    return inside


def line_loops(
    pieces: Sequence[tuple[Point, Point, str]],
    tol: float = LOOP_TOL_UNITS,
) -> list[tuple[tuple[Point, ...], tuple[str, ...]]]:
    """Closed rings formed by LINE pieces joined end to end (ends within ``tol``).

    ``pieces`` are ``(start, end, handle)``. Returns ``(vertices, handles)`` per ring; a
    vertex where more than two pieces meet stops the walk, so only simple rings come back.
    """

    canonical: dict[tuple[int, int], int] = {}

    def node(point: Point) -> int:
        base = (round(point[0] / tol), round(point[1] / tol))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                found = canonical.get((base[0] + dx, base[1] + dy))
                if found is not None:
                    return found
        canonical[base] = len(canonical)
        return canonical[base]

    piece_nodes = [(node(start), node(end)) for start, end, _ in pieces]
    ends: dict[int, list[int]] = {}
    for position, (a, b) in enumerate(piece_nodes):
        if a != b:
            ends.setdefault(a, []).append(position)
            ends.setdefault(b, []).append(position)
    used: set[int] = set()
    rings: list[tuple[tuple[Point, ...], tuple[str, ...]]] = []
    for first, (start_node, here) in enumerate(piece_nodes):
        if first in used or start_node == here:
            continue
        chain = [first]
        members = {first}
        vertices: list[Point] = [pieces[first][0]]
        current = first
        closed = False
        while True:
            incident = ends.get(here, [])
            if len(incident) != 2:
                break
            nxt = incident[0] if incident[1] == current else incident[1]
            if nxt == current:
                break
            if nxt == first:
                closed = here == start_node
                break
            if nxt in members:
                break
            a, b = piece_nodes[nxt]
            vertices.append(pieces[nxt][0] if a == here else pieces[nxt][1])
            chain.append(nxt)
            members.add(nxt)
            here = b if a == here else a
            current = nxt
        if closed and len(chain) >= 3:
            used.update(chain)
            rings.append((tuple(vertices), tuple(pieces[position][2] for position in chain)))
    return rings


@dataclass(frozen=True, slots=True)
class _Part:
    start: int
    end: int
    handle: str
    raw: str
    bbox: Box


@dataclass(frozen=True, slots=True)
class _Item:
    number: str | None
    text: str
    parts: tuple[_Part, ...]
    note_scope: str

    def handles(self, start: int, end: int) -> tuple[str, ...]:
        found = [part.handle for part in self.parts if part.start < end and part.end > start]
        if not found and self.parts:
            found = [self.parts[-1].handle]
        return tuple(dict.fromkeys(found))

    def source_raw(self, start: int, end: int) -> str:
        found = [part.raw for part in self.parts if part.start < end and part.end > start]
        return "\n".join(dict.fromkeys(found)) if found else "\n".join(part.raw for part in self.parts)

    def bbox(self, start: int, end: int) -> Box | None:
        return box_union(part.bbox for part in self.parts if part.start < end and part.end > start)


def _block_items(block: NoteBlock, note_scope: str) -> list[_Item]:
    """Note items with per-line spans, rebuilt from the block lines the way the base joins them."""

    drafts: list[tuple[str | None, list[tuple[str, str, str, Box]]]] = []
    for line in block.lines:
        value = line.text
        if line.handle == block.header_handle:
            head = NOTE_HEADER_RE.match(value)
            rest = head.group(2).strip() if head else value
            if not rest:
                continue
            match = NOTE_ITEM_RE.match(rest)
            drafts.append((match.group(1) if match else None, [(rest[match.end():] if match else rest, line.handle, line.raw, line.bbox)]))
            continue
        match = NOTE_ITEM_RE.match(value)
        if match is not None:
            drafts.append((match.group(1), [(value[match.end():], line.handle, line.raw, line.bbox)]))
        elif drafts:
            drafts[-1][1].append((value, line.handle, line.raw, line.bbox))
        else:
            drafts.append((None, [(value, line.handle, line.raw, line.bbox)]))
    items: list[_Item] = []
    for number, pieces in drafts:
        parts: list[_Part] = []
        cursor = 0
        for text, handle, raw, bbox in pieces:
            parts.append(_Part(cursor, cursor + len(text), handle, raw, bbox))
            cursor += len(text)
        items.append(_Item(number, "".join(text for text, *_ in pieces), tuple(parts), note_scope))
    return items


# =========================================================================== slab notes

QUANTITY_THICKNESS = "thickness_mm"
QUANTITY_TOP_ELEVATION = "top_elevation_m"

BASIS_SHEET_DEFAULT = "sheet_note_default"
BASIS_SHEET_EXCEPTION = "sheet_note_exception"

KIND_STRUCTURAL = "structural"
KIND_STRUCTURAL_SLOPE = "structural_slope"
KIND_SLAB_TOP = "slab_top"
KIND_ARCHITECTURAL = "architectural"
KIND_ARCHITECTURAL_SLOPE = "architectural_slope"
KIND_UNSPECIFIED = "unspecified"
# Kinds a slab panel may take as its structural top elevation. "建筑找坡标高" and bare
# "标高" without a slab/structure qualifier are recorded but never applied.
APPLICABLE_ELEVATION_KINDS = frozenset({KIND_STRUCTURAL, KIND_STRUCTURAL_SLOPE, KIND_SLAB_TOP})

SCOPE_ROOM = "room"
SCOPE_AXIS_RANGE = "axis_range"

BINDING_AXIS_LOCATED = "axis_range_located"
BINDING_AXIS_UNLOCATED = "axis_range_unlocated"
BINDING_LABELS_FOUND = "scope_labels_found"
BINDING_UNLOCATED = "scope_unlocated"

STATUS_DEFAULTS_FOUND = "defaults_found"
STATUS_PARTIAL = "partial"
STATUS_NO_SLAB_DEFINITION = "no_slab_definition"

PROVENANCE_DETERMINISTIC = "deterministic"

UNPARSED_NO_RULE = "no_rule_matched"
UNPARSED_NOT_EXPLAINED = "not_fully_explained"
UNPARSED_FAR_FROM_LEVEL = "far_from_view_level"

# Words that, right before 板, make it a member slab rather than the floor slab of a range
# ("1-2轴楼梯板", "1-2轴悬挑板", "1-2轴屋面板"); the clause assist checks the same words.
MEMBER_SLAB_STEMS = ("楼梯", "梯段", "悬挑", "挑", "雨篷", "空调", "阳台", "平台", "降", "预制", "叠合", "空心", "屋面", "楼面", "檐")

# --------------------------------------------------------------------------- records


@dataclass(frozen=True, slots=True)
class TitleRef:
    """The view title as cited: ``text`` normalised, ``raw`` verbatim, ``level`` parsed."""

    text: str
    raw: str
    handles: tuple[str, ...]
    bbox: Box
    level: LevelRange | None


@dataclass(frozen=True, slots=True)
class SlabNoteValue:
    """One value a note states for the whole view.

    ``value`` is set for a single number; ``low``/``high`` are always set (equal for a
    single number, the two ends for a range such as a sloped roof). ``rule`` names the
    pattern that matched; ``note_scope`` is ``view`` (the view's own notes) or ``shared``.
    ``flags``: ``implausible_thickness`` for a floor-slab thickness outside 60–400 mm (kept,
    not dropped).
    """

    quantity: str
    value: float | None
    low: float
    high: float
    value_raw: str
    raw: str
    source_raw: str
    handles: tuple[str, ...]
    basis: str
    rule: str
    elevation_kind: str | None = None
    kind_raw: str | None = None
    note_scope: str = "view"
    item: str | None = None
    flags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AxisRange:
    """``labels`` as written (``("9", "10")``); ``coords`` set only when both are located."""

    labels: tuple[str, str]
    orientation: str | None
    coords: tuple[float, float] | None
    handles: tuple[str, ...]
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class SlabNoteException:
    """A scoped clause: a different thickness or top elevation for a room or an axis range.

    ``binding``: ``axis_range_located`` (both axes found on this view), ``axis_range_unlocated``,
    ``scope_labels_found`` (a text naming the room lies on the plan; ``label_handles``),
    ``scope_unlocated`` (the room is not marked on this structural plan — the clause cannot be
    attached to any panel). A room label must equal the room name once a trailing ``处`` is
    dropped; texts that only contain the name (``无障碍卫生间改造见建施`` for ``卫生间``, or
    ``电梯机房上空`` — the void above the room — for ``电梯机房``) are listed in
    ``partial_label_handles`` and do not locate the scope.
    ``applies`` is False when the stated elevation is not a structural slab elevation
    (``elevation_kind`` architectural or unspecified); such clauses are kept but never
    applied to panels. ``subject`` is an axis clause's wording between the range and 板 /
    标高; it only repeats the view title (other wording leaves the clause unparsed).
    ``flags`` as on ``SlabNoteValue``.
    """

    quantity: str
    value: float | None
    low: float
    high: float
    value_raw: str
    scope_kind: str
    scope_text: str
    scope_texts: tuple[str, ...]
    subject: str | None
    axis_range: AxisRange | None
    elevation_kind: str | None
    kind_raw: str | None
    raw: str
    source_raw: str
    handles: tuple[str, ...]
    binding: str
    label_handles: tuple[str, ...]
    applies: bool
    rule: str
    note_scope: str = "view"
    item: str | None = None
    provenance: str = PROVENANCE_DETERMINISTIC
    flags: tuple[str, ...] = ()
    partial_label_handles: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class UnparsedClause:
    """A sentence mentioning 标高 / 板厚 / ``h=`` with a number that the reader does not state.

    ``text`` is the sentence (normalised; the whole note item when a sentence of its own
    qualifies the item's values), ``source_raw`` the CAD lines verbatim, ``pieces`` the comma
    pieces that were not understood. ``reason``: ``no_rule_matched`` (also a note item no rule
    read anything of that drops, raises or thickens a slab or gives an elevation without
    those words — "卫生间降板50"; its ``triggers`` are then the words found: 降板, 加厚,
    7.700); ``not_fully_explained`` (a rule read a value but other words of the sentence or
    item, or the scope's own wording, may change it); ``far_from_view_level`` (a slab top
    elevation farther than ``VIEW_LEVEL_TOLERANCE_M`` from the view's level, e.g. a drop
    written as a bare number).
    """

    text: str
    source_raw: str
    handles: tuple[str, ...]
    pieces: tuple[str, ...]
    reason: str
    triggers: tuple[str, ...]
    note_scope: str = "view"
    item: str | None = None


@dataclass(frozen=True, slots=True)
class NoteStatement:
    """A parsed statement that is neither a value nor an exception (``no_slab_on_level``,
    ``slope_method``), kept so nothing a rule read disappears."""

    kind: str
    value: str | None
    raw: str
    source_raw: str
    handles: tuple[str, ...]
    note_scope: str = "view"
    item: str | None = None


@dataclass(frozen=True, slots=True)
class MissingValue:
    """Why a default is absent: ``no_clause``, ``conflicting_defaults``,
    ``only_scoped_clauses``, ``not_structural_elevation``, ``clause_unparsed``."""

    quantity: str
    reason: str
    handles: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ValueConflict:
    quantity: str
    values: tuple[SlabNoteValue, ...]


@dataclass(frozen=True, slots=True)
class SlabField:
    """The sheet-level slab rules of one view (stable key: drawing_id + view_key).

    ``title_agreement``: ``agree`` / ``conflict`` when the title gives a numeric level and a
    default top elevation exists, otherwise ``not_comparable``. ``status``:
    ``defaults_found`` (thickness and top elevation), ``partial``, ``no_slab_definition``.
    ``confidence_class`` follows the design table mechanically: ``high`` when both defaults
    exist, the title agrees and nothing is unparsed or conflicting; ``medium`` when defaults
    exist without that corroboration; ``low`` otherwise (also when a value is flagged).
    ``warnings`` names flagged values (``implausible_thickness:<mm>:<handles>``).
    """

    drawing_id: str
    formal_number: str
    view_key: str
    view_type: str | None
    title: TitleRef | None
    default_thickness: SlabNoteValue | None
    default_top_elevation: SlabNoteValue | None
    exceptions: tuple[SlabNoteException, ...]
    unparsed_clauses: tuple[UnparsedClause, ...]
    statements: tuple[NoteStatement, ...]
    missing: tuple[MissingValue, ...]
    conflicts: tuple[ValueConflict, ...]
    title_agreement: str
    status: str
    confidence_class: str
    note_handles: tuple[str, ...]
    handles: tuple[str, ...]
    source_handle: str | None
    source_bbox: Box | None
    items_read: int = 0
    shared_notes_read: bool = False
    values: tuple[SlabNoteValue, ...] = field(default=(), repr=False)
    warnings: tuple[str, ...] = ()

    @property
    def has_defaults(self) -> bool:
        return self.default_thickness is not None and self.default_top_elevation is not None

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


# --------------------------------------------------------------------------- patterns

_NUM = r"-?\d+\.\d+"
_ELEV = r"(?P<num>" + _NUM + r")\s*(?:m|M|米)?"
_RANGE = r"(?P<lo>" + _NUM + r")\s*(?:m|M)?\s*(?:-|~|至|到)\s*(?P<hi>" + _NUM + r")\s*(?:m|M|米)?"
_THICK = r"(?:[hH]\s*=\s*)?(?P<num>\d{2,4})\s*(?:mm|MM|毫米)?"
_AXIS = r"(?:\d{1,3}[A-Za-z]?|[A-Z]{1,2})"
_ROOMS = r"(?P<rooms>[\u4e00-\u9fff]{2,12}(?:\s*[,、]\s*[\u4e00-\u9fff]{2,12})*)"
_SLAB = r"(?:的)?(?:现浇)?(?:楼)?板"
_THICK_WORD = r"(?:的)?厚(?:度)?\s*(?:均为|均|为|:)?\s*"
_TOP_WORD = r"[面顶](?P<struct>结构)?标高\s*(?:均为|为|:)?\s*"
# "未(特殊)注明(处/的)" and "除(图中)(特别)注明(者/处)外" both mean "every panel not marked otherwise".
_MARKED = r"(?:注明|标注|说明|标明)"
_UNMARKED = (
    r"(?:未(?:特殊|特别)?" + _MARKED + r"(?:处的?|的|者)?"
    r"|除(?:(?:平面)?图中)?(?:另行|特殊|特别)?" + _MARKED + r"(?:者|处)?(?:以)?外(?:的)?)"
)

_HEADER_RE = re.compile(r"^(?:结构标高|板面标高|标高)\s*:\s*")
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("default_thickness", re.compile(
        r"^(?:(?:平面)?图中)?(?:(?P<unmarked>" + _UNMARKED + r")|其余|其他)?" + _SLAB + _THICK_WORD + _THICK + r"$")),
    ("default_top_elevation", re.compile(
        r"^(?:(?:平面)?图中)?(?P<rest>其余|其他|" + _UNMARKED + r")?" + _SLAB + _TOP_WORD + _ELEV + r"$")),
    ("default_top_elevation_range", re.compile(
        r"^(?P<subject>屋面|楼面|板面|现浇板面)?(?P<struct>结构)?标高\s*(?:见|为|:)?\s*" + _RANGE + r"$")),
    ("room_top_elevation_colon", re.compile(r"^(?P<rooms>[\u4e00-\u9fff]{2,12})\s*:\s*" + _ELEV + r"$")),
    ("room_top_elevation", re.compile(r"^" + _ROOMS + r"(?:处)?" + _SLAB + _TOP_WORD + _ELEV + r"$")),
    ("axis_top_elevation", re.compile(
        r"^(?P<a>" + _AXIS + r")\s*-\s*(?P<b>" + _AXIS + r")\s*轴(?:处|间|范围内?)?"
        r"(?P<subject>[\u4e00-\u9fff、]*?)(?:为|的)?(?P<kind>建筑找坡|结构找坡|建筑|结构)?标高\s*(?:为|:)?\s*"
        + _ELEV + r"$")),
    ("room_thickness", re.compile(r"^" + _ROOMS + r"(?:处)?" + _SLAB + _THICK_WORD + _THICK + r"$")),
    ("axis_thickness", re.compile(
        r"^(?P<a>" + _AXIS + r")\s*-\s*(?P<b>" + _AXIS + r")\s*轴(?:处|间|范围内?)?"
        r"(?P<subject>[\u4e00-\u9fff、]*?)" + _SLAB + _THICK_WORD + _THICK + r"$")),
    ("slope_method", re.compile(r"^(?P<subject>屋面|楼面|板面)?(?:采用|为)(?P<kind>结构找坡|建筑找坡)$")),
    ("no_slab_on_level", re.compile(r"^本层(?:无|没有)(?:现浇)?(?:楼)?板$")),
)
_HEADER_VALUE_RE = re.compile(r"^" + _ELEV + r"$")
_BARE_NAME_RE = re.compile(r"^[\u4e00-\u9fff]{2,12}$")
_TRIGGER_RE = re.compile(r"标高|板厚|(?<![A-Za-z])[hH]\s*=\s*\d")
# A note item of its own may change slabs without 标高 / 板厚 / h=: dropped, raised or
# thickened, or given an elevation ("2.卫生间降板50", "3.跨度大于4.5m的板加厚至150").
# Only on slab plans: general notes, foundation plans and details use the same words for
# other members (保护层厚度, 梁顶面, 垫层100厚).
_QUALIFIER_RE = re.compile(r"降板|降低|下沉|沉箱|升高|抬高|加厚|厚度|结构面|顶面|(?<=\d)厚|\d\.\d{3}")
_QUALIFIED_VIEW_TYPES = frozenset({"slab_plan", "beam_slab_plan"})
_DIGIT_RE = re.compile(r"\d")
_SENTENCE_SPLIT_RE = re.compile(r"[;。]|\.(?!\d)")
_PIECE_SPLIT_RE = re.compile(r",")
_GENERIC_SCOPE_WORDS = frozenset({
    "其余", "其他", "现浇", "现浇板", "楼板", "板面", "结构", "屋面", "楼面", "平面图中", "图中",
    "本层", "本图", "平面图", "标高", "结构标高", "板面标高",
})
_NOT_ROOM_RE = re.compile(r"^(?:除|未)|" + _MARKED)
_UNMARKED_ONLY_RE = re.compile(r"^(?:(?:平面)?图中)?" + _UNMARKED + r"$")
_ROOM_SUFFIXES = ("处",)
# A room name ends like one (卫生间, 电梯机房, 设备平台; not a zone such as 加厚区, which is
# hatched rather than bounded by beams) and holds no word that makes it a member, a part, a drop
# or a condition ("悬挑阳台", "降板卫生间", "图示阴影", "跨度大于", "荷载较大房间", "荷载大的房间").
_ROOM_END_RE = re.compile(r"[间室房厅廊台井道库池]$")
_NOT_ROOM_WORD_RE = re.compile(
    r"板|梁|柱|墙|挑|跨|降|沉|升高|抬高|低于|高于|相对|局部|部分|范围|之间"
    r"|图示|阴影|填充|以上|以下|大于|小于|超过|仅|用于|适用|较|的"
)
# Before 标高 an axis clause may name the surface (楼面, 板面); before 板 a member word makes a
# member slab ("1-2轴楼梯板", "1-2轴屋面板"), not the floor slab of the range.
_SUBJECT_SURFACE_RE = re.compile(r"(?:现浇板面|现浇板顶|楼面|板面|板顶)$")
_MEMBER_STEM_RE = re.compile(f"(?:{'|'.join(MEMBER_SLAB_STEMS)})$")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ROOF_TITLE_RE = re.compile(r"屋面|屋顶")
_FLOOR_TITLE_RE = re.compile(r"楼面|[一二三四五六七八九十\d]+层")
# Words a piece no rule read may hold without changing a slab value: remarks and citations,
# bar specs and atlas numbers; next to view-wide values only, also the unmarked qualifier and
# the slope method (which ``_sentence_kind`` applies to them).
_LOOSE_DEFAULT_RE = re.compile(
    r"(?:(?:平面)?图中)?" + _UNMARKED + r"|(?:屋面|楼面|板面)?(?:采用|为)?(?:结构|建筑)找坡"
)
_LOOSE_REMARK_RE = re.compile(
    r"(?:详见|参见|另见|见|详)(?:本图|各层平面图|平面图|平面|图集|图纸|图示|附图|详图"
    r"|大样图|大样|节点详图|节点|剖面图|剖面|结施|建施|(?:结构|建筑|施工)?(?:设计)?总说明|说明|图)?"
    r"|所示|如图|做法|配筋|钢筋|分布筋|受力筋|附加筋|附加|双层双向|双向|锚入梁内|锚入支座|锚入"
    r"|梁顶与板顶平齐|板顶与梁顶平齐|预埋件|预留洞口|预留洞|预留|施工时|施工|注意|要求"
    r"|(?:[φΦ]|%%13[0-2])\s*\d{1,2}\s*@\s*\d{2,3}|\d{2}[A-Z]{1,3}\d{3}(?:-\d)?"
    r"|混凝土(?:强度等级)?(?:为|采用)?C\d{2}|抗渗等级(?:为)?P\d{1,2}|保护层(?:厚度)?(?:为)?\s*\d{1,2}\s*(?:mm)?"
)
_LOOSE_FILLER_RE = re.compile(r"[\s,、:()\"'“”‘’]+|现浇|楼板|板底|板顶|板面|板|的|及|和|与|并|均")
# Floor-slab thickness plausibility (mm); a value outside is kept but flagged.
SLAB_THICKNESS_RANGE_MM = (60.0, 400.0)
FLAG_IMPLAUSIBLE_THICKNESS = "implausible_thickness"
# A slab top elevation this far (m) from the view's own level is a drop or a level of another
# view written as a number ("卫生间板面标高-0.050" on the 7.750 plan), not a slab top of it.
VIEW_LEVEL_TOLERANCE_M = 1.5


# --------------------------------------------------------------------------- note items


@dataclass(frozen=True, slots=True)
class NoteClause:
    """One sentence of a note item. ``parts`` are ``(start, end, handle, raw, bbox)`` of the
    note lines it spans, offsets relative to ``text``, so a match inside the sentence can
    cite exactly its own lines (``handles_for``)."""

    text: str
    item: str | None
    note_scope: str
    parts: tuple[tuple[int, int, str, str, Box], ...]

    @property
    def handles(self) -> tuple[str, ...]:
        return self.handles_for(0, len(self.text))

    def handles_for(self, start: int, end: int) -> tuple[str, ...]:
        found = [part[2] for part in self.parts if part[0] < end and part[1] > start]
        return tuple(dict.fromkeys(found or [part[2] for part in self.parts[-1:]]))

    def source_raw_for(self, start: int, end: int) -> str:
        found = [part[3] for part in self.parts if part[0] < end and part[1] > start]
        return "\n".join(dict.fromkeys(found or [part[3] for part in self.parts]))

    def bbox_for(self, start: int, end: int) -> Box | None:
        return box_union(part[4] for part in self.parts if part[0] < end and part[1] > start)


def note_clauses(view: SubView, *, shared: bool = True) -> tuple[NoteClause, ...]:
    """Every sentence of every note item of ``view`` (own blocks first, then shared blocks)."""

    found: list[NoteClause] = []
    groups = [("view", view.notes)] + ([("shared", view.shared_notes)] if shared else [])
    for scope, blocks in groups:
        for block in blocks:
            for item in _block_items(block, scope):
                for start, end in _spans(item.text, _SENTENCE_SPLIT_RE):
                    parts = tuple(
                        (max(part.start, start) - start, min(part.end, end) - start, part.handle, part.raw, part.bbox)
                        for part in item.parts
                        if part.start < end and part.end > start
                    )
                    found.append(NoteClause(text=item.text[start:end], item=item.number, note_scope=scope, parts=parts))
    return tuple(found)


def _view_items(view: SubView) -> tuple[list[_Item], list[str], bool]:
    items: list[_Item] = []
    handles: list[str] = []
    for block in view.notes:
        items.extend(_block_items(block, "view"))
        handles.extend(block.handles)
    shared = False
    qualified = view.view_type in _QUALIFIED_VIEW_TYPES
    for block in view.shared_notes:
        found = _block_items(block, "shared")
        if any(_TRIGGER_RE.search(item.text) or (qualified and _QUALIFIER_RE.search(item.text)) for item in found):
            items.extend(found)
            handles.extend(block.handles)
            shared = True
    return items, list(dict.fromkeys(handles)), shared


# --------------------------------------------------------------------------- clause parsing


@dataclass(slots=True)
class _Parsed:
    rule: str
    match: re.Match[str]
    start: int
    end: int
    header: int = 0


def _spans(text: str, splitter: re.Pattern[str], start: int = 0, end: int | None = None) -> list[tuple[int, int]]:
    stop = len(text) if end is None else end
    spans: list[tuple[int, int]] = []
    cursor = start
    for match in splitter.finditer(text, start, stop):
        spans.append((cursor, match.start()))
        cursor = match.end()
    spans.append((cursor, stop))
    trimmed: list[tuple[int, int]] = []
    for a, b in spans:
        while a < b and text[a] in " \t":
            a += 1
        while b > a and text[b - 1] in " \t":
            b -= 1
        if b > a:
            trimmed.append((a, b))
    return trimmed


def _match_piece(text: str) -> tuple[str, re.Match[str], int] | None:
    """(rule, match, header length) for a whole piece; the header is a leading ``结构标高:``."""

    header = _HEADER_RE.match(text)
    body = text[header.end():] if header else text
    skip = header.end() if header else 0
    for rule, pattern in _RULES:
        match = pattern.match(body)
        if match is not None and _rule_ok(rule, match):
            return rule, match, skip
    if header is not None:
        match = _HEADER_VALUE_RE.match(body)
        if match is not None:
            return "header_top_elevation", match, skip
    return None


def _rule_ok(rule: str, match: re.Match[str]) -> bool:
    if rule.startswith("room_"):
        rooms = _split_names(match.group("rooms"))
        return bool(rooms) and all(_is_room(name) for name in rooms)
    return True


def _is_room(name: str) -> bool:
    room = _room_name(name)
    return (
        name not in _GENERIC_SCOPE_WORDS
        and not name.startswith(("其余", "其他", "现浇", "平面", "图中", "本层"))
        and _NOT_ROOM_RE.search(name) is None
        and "标高" not in name
        and "板厚" not in name
        and not name.endswith(("标高", "结构"))
        and _ROOM_END_RE.search(room) is not None
        and _NOT_ROOM_WORD_RE.search(room) is None
    )


def _room_name(text: str) -> str:
    """A room name for exact comparison: no blanks, no trailing ``处``. ``上空`` (the space
    above a room) is kept: ``电梯机房上空`` is not the room ``电梯机房``."""

    value = re.sub(r"\s+", "", text)
    changed = True
    while changed:
        changed = False
        for suffix in _ROOM_SUFFIXES:
            if value.endswith(suffix) and len(value) > len(suffix):
                value = value[: -len(suffix)]
                changed = True
    return value


def _thickness_flags(value: float) -> tuple[str, ...]:
    low, high = SLAB_THICKNESS_RANGE_MM
    return () if low <= value <= high else (FLAG_IMPLAUSIBLE_THICKNESS,)


def _split_names(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in re.split(r"[,、]", text) if part.strip())


def _sentence_kind(sentence: str) -> tuple[str | None, str | None]:
    if "结构找坡" in sentence:
        return KIND_STRUCTURAL_SLOPE, "结构找坡"
    if "建筑找坡" in sentence:
        return KIND_ARCHITECTURAL_SLOPE, "建筑找坡"
    return None, None


def _axis_kind(word: str | None) -> tuple[str, str | None]:
    return {
        "建筑找坡": (KIND_ARCHITECTURAL_SLOPE, "建筑找坡"),
        "结构找坡": (KIND_STRUCTURAL_SLOPE, "结构找坡"),
        "建筑": (KIND_ARCHITECTURAL, "建筑"),
        "结构": (KIND_STRUCTURAL, "结构"),
    }.get(word or "", (KIND_UNSPECIFIED, None))


def _number(text: str) -> float:
    return float(text)


def read_slab_notes(view: SubView) -> SlabField:
    """The slab field of ``view``: defaults, exceptions and unparsed clauses from its notes."""

    items, note_handles, shared_read = _view_items(view)
    title = view.title.text if view.title is not None else ""
    outcomes = [outcome for item in items for outcome in _read_item(view, item, title)]
    values: list[SlabNoteValue] = []
    exceptions: list[SlabNoteException] = []
    unparsed: list[UnparsedClause] = []
    statements: list[NoteStatement] = []
    for outcome in _drop_far_levels(view, outcomes):
        if isinstance(outcome, UnparsedClause):
            unparsed.append(outcome)
            continue
        for _, found_values, found_exceptions, found_statements in outcome.entries:
            values.extend(found_values)
            exceptions.extend(found_exceptions)
            statements.extend(found_statements)
    return _assemble(view, items, note_handles, shared_read, values, exceptions, unparsed, statements)


_Entry = tuple[_Parsed, tuple[SlabNoteValue, ...], tuple[SlabNoteException, ...], tuple[NoteStatement, ...]]


@dataclass(slots=True)
class _Sentence:
    """A sentence of a note item as read: each parsed piece with what it records; ``failed``
    pieces mention 标高 / 板厚 / ``h=`` with a number but no rule read them; ``doubtful`` pieces
    matched a rule but their scope's wording confines the value further; ``loose`` the rest."""

    item: _Item
    start: int
    end: int
    entries: list[_Entry]
    failed: list[tuple[int, int]]
    doubtful: list[tuple[int, int]]
    loose: list[tuple[int, int]]

    @property
    def defaults_only(self) -> bool:
        return not any(found_exceptions for _, _, found_exceptions, _ in self.entries)

    def unexplained(self, defaults_only: bool) -> list[tuple[int, int]]:
        return [(a, b) for a, b in self.loose if _loose_left(self.item.text[a:b], defaults_only)]


def _read_item(view: SubView, item: _Item, title: str) -> list[_Sentence | UnparsedClause]:
    """The item's sentences that are fully explained, the others as unparsed clauses."""

    sentences = [_read_sentence(view, item, start, end, title) for start, end in _spans(item.text, _SENTENCE_SPLIT_RE)]
    defaults_only = all(sentence.defaults_only for sentence in sentences)
    context = [
        piece
        for sentence in sentences
        if not (sentence.entries or sentence.failed or sentence.doubtful)
        for piece in sentence.unexplained(defaults_only)
    ]
    if context and any(sentence.entries or sentence.doubtful for sentence in sentences):
        # "卫生间板面标高-0.050;即降板50": a sentence of its own may qualify the item's values.
        unclear = [
            piece
            for sentence in sentences
            for piece in (*sentence.failed, *sentence.doubtful, *sentence.unexplained(sentence.defaults_only))
        ]
        return [_unparsed(item, sentences[0].start, sentences[-1].end, [*unclear, *context], UNPARSED_NOT_EXPLAINED)]
    found: list[_Sentence | UnparsedClause] = []
    for sentence in sentences:
        unclear = [*sentence.failed, *sentence.doubtful, *sentence.unexplained(sentence.defaults_only)]
        if sentence.entries and not unclear:
            found.append(sentence)
        elif sentence.entries or sentence.doubtful:
            found.append(_unparsed(item, sentence.start, sentence.end, unclear, UNPARSED_NOT_EXPLAINED))
        elif sentence.failed:
            found.append(_unparsed(item, sentence.start, sentence.end, sentence.failed, UNPARSED_NO_RULE))
    if not found and view.view_type in _QUALIFIED_VIEW_TYPES:
        # "2.卫生间降板50": an item of its own may qualify the slabs the other items set.
        qualifying = [
            (a, b)
            for sentence in sentences
            for a, b in _spans(item.text, _PIECE_SPLIT_RE, sentence.start, sentence.end)
            if _QUALIFIER_RE.search(item.text[a:b])
        ]
        if qualifying:
            text = item.text[sentences[0].start:sentences[-1].end]
            triggers = tuple(dict.fromkeys(match.group(0) for match in _QUALIFIER_RE.finditer(text)))
            found.append(_unparsed(item, sentences[0].start, sentences[-1].end, qualifying, UNPARSED_NO_RULE, triggers))
    return found


def _read_sentence(view: SubView, item: _Item, start: int, end: int, title: str) -> _Sentence:
    pieces = _spans(item.text, _PIECE_SPLIT_RE, start, end)
    parsed, failed = _parse_sentence(item.text, pieces)
    kind, kind_raw = _sentence_kind(item.text[start:end])
    sentence = _Sentence(item, start, end, [], failed, [], [])
    for entry in parsed:
        if not _scope_wording_ok(entry, title):
            sentence.doubtful.append((entry.start, entry.end))
            continue
        values: list[SlabNoteValue] = []
        exceptions: list[SlabNoteException] = []
        statements: list[NoteStatement] = []
        _record(view, item, entry, kind, kind_raw, values, exceptions, statements)
        sentence.entries.append((entry, tuple(values), tuple(exceptions), tuple(statements)))
    sentence.loose = [
        (a, b) for a, b in pieces
        if (a, b) not in failed and not any(entry.start <= a and b <= entry.end for entry in parsed)
    ]
    return sentence


def _loose_left(text: str, defaults_only: bool) -> str:
    """What a piece no rule read says beyond remarks ("" when nothing)."""

    if defaults_only:
        text = _LOOSE_DEFAULT_RE.sub(" ", text)
    text = _LOOSE_REMARK_RE.sub(" ", text)
    return _LOOSE_FILLER_RE.sub("", text)


def _scope_wording_ok(entry: _Parsed, title: str) -> bool:
    if entry.rule.startswith("axis_"):
        return _axis_subject_ok(entry.rule, entry.match.group("subject"), title)
    if entry.rule == "default_top_elevation_range":
        return _surface_word_ok(entry.match.group("subject"), title)
    return True


def _axis_subject_ok(rule: str, subject: str | None, title: str) -> bool:
    """The words between the axes and 板 / 标高 may only repeat the view title ("9-10轴楼梯电梯
    屋面…" on 楼梯、电梯机房屋面现浇板配筋图): "1-2轴悬挑板厚150" is the cantilever slab only."""

    words = (subject or "").replace("、", "")
    if rule == "axis_top_elevation":
        words = _SUBJECT_SURFACE_RE.sub("", words)
    elif _MEMBER_STEM_RE.search(words):
        return False
    runs = _CJK_RUN_RE.findall(title)
    index = 0
    while index < len(words):
        size = next((n for n in range(len(words) - index, 1, -1) if any(words[index:index + n] in run for run in runs)), 0)
        if not size:
            return False
        index += size
    return True


def _surface_word_ok(word: str | None, title: str) -> bool:
    """屋面 / 楼面 before a view-wide value names the whole view unless the title names the other."""

    if word == "屋面":
        return _FLOOR_TITLE_RE.search(title) is None
    if word == "楼面":
        return _ROOF_TITLE_RE.search(title) is None
    return True


def _drop_far_levels(view: SubView, outcomes: list[_Sentence | UnparsedClause]) -> list[_Sentence | UnparsedClause]:
    """Sentences stating a slab top elevation far from the view's level become unparsed.

    The level is the title's; without one, the view's default top elevations stand in for
    it (and only scoped clauses are checked against them)."""

    level = _title_level(view)
    if level is not None:
        references = [(level, level)]
    else:
        references = [
            (value.low, value.high)
            for outcome in outcomes if isinstance(outcome, _Sentence)
            for _, found_values, _, _ in outcome.entries
            for value in found_values
            if value.quantity == QUANTITY_TOP_ELEVATION and value.elevation_kind in APPLICABLE_ELEVATION_KINDS
        ]
    if not references:
        return outcomes
    kept: list[_Sentence | UnparsedClause] = []
    for outcome in outcomes:
        if isinstance(outcome, _Sentence):
            far = [
                (entry.start, entry.end)
                for entry, found_values, found_exceptions, _ in outcome.entries
                if any(_far(value.low, value.high, references) for value in found_values
                       if level is not None and value.quantity == QUANTITY_TOP_ELEVATION
                       and value.elevation_kind in APPLICABLE_ELEVATION_KINDS)
                or any(_far(exception.low, exception.high, references) for exception in found_exceptions
                       if exception.quantity == QUANTITY_TOP_ELEVATION and exception.applies)
            ]
            if far:
                outcome = _unparsed(outcome.item, outcome.start, outcome.end, far, UNPARSED_FAR_FROM_LEVEL)
        kept.append(outcome)
    return kept


def _title_level(view: SubView) -> float | None:
    level = view.title.level_range if view.title is not None else None
    if level is None or level.kind != "at":
        return None
    return level.lower.value_m


def _far(low: float, high: float, references: Sequence[tuple[float, float]]) -> bool:
    return all(max(ref_low - high, low - ref_high, 0.0) > VIEW_LEVEL_TOLERANCE_M + 1e-9 for ref_low, ref_high in references)


def _unparsed(
    item: _Item, start: int, end: int, pieces: Iterable[tuple[int, int]], reason: str, triggers: tuple[str, ...] | None = None
) -> UnparsedClause:
    text = item.text[start:end]
    if triggers is None:
        triggers = tuple(dict.fromkeys(m.group(0).rstrip("0123456789 ") for m in _TRIGGER_RE.finditer(text)))
    return UnparsedClause(
        text=text,
        source_raw=item.source_raw(start, end),
        handles=item.handles(start, end),
        pieces=tuple(item.text[a:b] for a, b in sorted(set(pieces))),
        reason=reason,
        triggers=triggers,
        note_scope=item.note_scope,
        item=item.number,
    )


def _parse_sentence(text: str, pieces: Sequence[tuple[int, int]]) -> tuple[list[_Parsed], list[tuple[int, int]]]:
    parsed: list[_Parsed] = []
    failed: list[tuple[int, int]] = []
    index = 0
    while index < len(pieces):
        start, end = pieces[index]
        piece = text[start:end]
        found = _match_piece(piece)
        if found is None and index + 1 < len(pieces) and _UNMARKED_ONLY_RE.match(piece):
            # "除特别注明外,板厚均为120": the qualifier piece leads the default after it.
            next_start, next_end = pieces[index + 1]
            candidate = _match_piece(piece + text[next_start:next_end])
            if candidate is not None and candidate[0].startswith("default_") and candidate[2] == 0:
                parsed.append(_Parsed(candidate[0], candidate[1], start, next_end, 0))
                index += 2
                continue
        if found is None and _BARE_NAME_RE.match(piece) and _is_room(piece):
            # "电梯机房,排烟机房板面标高22.450": bare room names lead a scoped piece.
            stop = index + 1
            while stop < len(pieces) and _BARE_NAME_RE.match(text[pieces[stop][0]:pieces[stop][1]]):
                stop += 1
            if stop < len(pieces):
                merged = text[start:pieces[stop][1]]
                candidate = _match_piece(merged)
                if candidate is not None and candidate[0].startswith("room_"):
                    parsed.append(_Parsed(candidate[0], candidate[1], start, pieces[stop][1], candidate[2]))
                    index = stop + 1
                    continue
        if found is not None:
            parsed.append(_Parsed(found[0], found[1], start, end, found[2]))
        elif _TRIGGER_RE.search(piece) and _DIGIT_RE.search(piece):
            failed.append((start, end))
        index += 1
    return parsed, failed


def _record(
    view: SubView,
    item: _Item,
    entry: _Parsed,
    sentence_kind: str | None,
    sentence_kind_raw: str | None,
    values: list[SlabNoteValue],
    exceptions: list[SlabNoteException],
    statements: list[NoteStatement],
) -> None:
    match, rule = entry.match, entry.rule
    raw_start = entry.start if rule == "header_top_elevation" else entry.start + entry.header
    raw = item.text[raw_start:entry.end]
    handles = item.handles(entry.start, entry.end)
    source_raw = item.source_raw(entry.start, entry.end)
    common = {"raw": raw, "source_raw": source_raw, "handles": handles, "note_scope": item.note_scope, "item": item.number}
    if rule in {"slope_method", "no_slab_on_level"}:
        statements.append(NoteStatement(
            kind=rule,
            value=match.groupdict().get("kind"),
            raw=raw,
            source_raw=source_raw,
            handles=handles,
            note_scope=item.note_scope,
            item=item.number,
        ))
        return
    if rule == "default_thickness":
        number = int(match.group("num"))
        values.append(SlabNoteValue(
            quantity=QUANTITY_THICKNESS, value=float(number), low=float(number), high=float(number),
            value_raw=match.group("num"), basis=BASIS_SHEET_DEFAULT,
            rule="unmarked_default_thickness" if match.group("unmarked") else "blanket_default_thickness",
            flags=_thickness_flags(float(number)),
            **common,
        ))
        return
    if rule in {"default_top_elevation", "header_top_elevation"}:
        number = _number(match.group("num"))
        structural = rule == "header_top_elevation" or bool(match.groupdict().get("struct")) or entry.header
        kind = sentence_kind or (KIND_STRUCTURAL if structural else KIND_SLAB_TOP)
        values.append(SlabNoteValue(
            quantity=QUANTITY_TOP_ELEVATION, value=number, low=number, high=number,
            value_raw=match.group("num"), basis=BASIS_SHEET_DEFAULT, rule=rule,
            elevation_kind=kind, kind_raw=sentence_kind_raw or ("结构标高" if structural else "板面标高"),
            **common,
        ))
        return
    if rule == "default_top_elevation_range":
        low, high = sorted((_number(match.group("lo")), _number(match.group("hi"))))
        kind = sentence_kind or (KIND_STRUCTURAL if match.group("struct") else KIND_UNSPECIFIED)
        values.append(SlabNoteValue(
            quantity=QUANTITY_TOP_ELEVATION, value=None, low=low, high=high,
            value_raw=f"{match.group('lo')}-{match.group('hi')}", basis=BASIS_SHEET_DEFAULT, rule=rule,
            elevation_kind=kind, kind_raw=sentence_kind_raw, **common,
        ))
        return
    quantity = QUANTITY_THICKNESS if rule.endswith("thickness") else QUANTITY_TOP_ELEVATION
    number = _number(match.group("num")) if quantity == QUANTITY_TOP_ELEVATION else float(int(match.group("num")))
    if quantity == QUANTITY_TOP_ELEVATION:
        if rule == "axis_top_elevation":
            kind, kind_raw = _axis_kind(match.group("kind"))
        else:
            kind = KIND_STRUCTURAL if match.groupdict().get("struct") or entry.header else KIND_SLAB_TOP
            kind_raw = "结构标高" if kind == KIND_STRUCTURAL else "板面标高"
    else:
        kind, kind_raw = None, None
    if rule.startswith("axis_"):
        labels = (match.group("a"), match.group("b"))
        axis_range = _locate_axis_range(view, labels)
        scope_text = f"{labels[0]}-{labels[1]}轴"
        scope_texts: tuple[str, ...] = (scope_text,)
        binding = BINDING_AXIS_LOCATED if axis_range.coords is not None else BINDING_AXIS_UNLOCATED
        label_handles: tuple[str, ...] = axis_range.handles
        partial_handles: tuple[str, ...] = ()
        scope_kind = SCOPE_AXIS_RANGE
        subject = match.group("subject") or None
    else:
        axis_range = None
        scope_texts = _split_names(match.group("rooms"))
        scope_text = ",".join(scope_texts)
        label_handles, partial_handles = _room_labels(view, scope_texts, set(item.handles(0, len(item.text))))
        binding = BINDING_LABELS_FOUND if label_handles else BINDING_UNLOCATED
        scope_kind = SCOPE_ROOM
        subject = None
    exceptions.append(SlabNoteException(
        quantity=quantity,
        value=number,
        low=number,
        high=number,
        value_raw=match.group("num"),
        scope_kind=scope_kind,
        scope_text=scope_text,
        scope_texts=scope_texts,
        subject=subject,
        axis_range=axis_range,
        elevation_kind=kind,
        kind_raw=kind_raw,
        raw=raw,
        source_raw=source_raw,
        handles=handles,
        binding=binding,
        label_handles=label_handles,
        applies=quantity == QUANTITY_THICKNESS or kind in APPLICABLE_ELEVATION_KINDS,
        rule=rule,
        note_scope=item.note_scope,
        item=item.number,
        flags=_thickness_flags(number) if quantity == QUANTITY_THICKNESS else (),
        partial_label_handles=partial_handles,
    ))


def _locate_axis_range(view: SubView, labels: tuple[str, str]) -> AxisRange:
    axes = [view.axis(label) for label in labels]
    if any(axis is None for axis in axes):
        missing = [label for label, axis in zip(labels, axes) if axis is None]
        duplicated = [label for label in missing if any(a.label == label for a in view.axes)]
        reason = "axis_label_duplicated" if duplicated else "axis_label_missing"
        return AxisRange(labels=labels, orientation=None, coords=None, handles=(), reason=reason)
    first, second = axes
    if first.orientation != second.orientation:
        return AxisRange(labels=labels, orientation=None, coords=None, handles=(), reason="axis_orientation_mixed")
    low, high = sorted((first.coord, second.coord))
    handles = tuple(dict.fromkeys((*first.label_handles, *first.bubble_handles, *second.label_handles, *second.bubble_handles)))
    return AxisRange(labels=labels, orientation=first.orientation, coords=(low, high), handles=handles)


def _room_labels(view: SubView, names: Iterable[str], exclude: set[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(labels equal to a room name, texts that merely contain one)."""

    note_handles = {handle for block in (*view.notes, *view.shared_notes) for handle in block.handles}
    title_handles = set(view.title.handles) if view.title is not None else set()
    found: list[str] = []
    partial: list[str] = []
    wanted = {_room_name(name) for name in names if name}
    wanted.discard("")
    for entity in view.texts():
        handle = owner_handle(entity)
        if handle in exclude or handle in note_handles or handle in title_handles:
            continue
        value = _room_name(entity.text.value)
        if value in wanted:
            found.append(handle)
        elif any(name in value for name in wanted):
            partial.append(handle)
    return tuple(dict.fromkeys(found)), tuple(dict.fromkeys(partial))


# --------------------------------------------------------------------------- assembly


def _pick_default(
    quantity: str,
    values: Sequence[SlabNoteValue],
    missing: list[MissingValue],
    conflicts: list[ValueConflict],
    exceptions: Sequence[SlabNoteException],
    unparsed: Sequence[UnparsedClause],
) -> SlabNoteValue | None:
    found = [value for value in values if value.quantity == quantity]
    usable = [
        value for value in found
        if quantity != QUANTITY_TOP_ELEVATION or value.elevation_kind in APPLICABLE_ELEVATION_KINDS
    ]
    for scope in ("view", "shared"):
        scoped = [value for value in usable if value.note_scope == scope]
        if not scoped:
            continue
        distinct = {(value.low, value.high) for value in scoped}
        if len(distinct) == 1:
            chosen = scoped[0]
            if len(scoped) > 1:
                merged = tuple(dict.fromkeys(handle for value in scoped for handle in value.handles))
                chosen = _replace_handles(chosen, merged)
            others = [value for value in usable if value.note_scope != scope and (value.low, value.high) != (chosen.low, chosen.high)]
            if others:
                conflicts.append(ValueConflict(quantity=quantity, values=(chosen, *others)))
            return chosen
        conflicts.append(ValueConflict(quantity=quantity, values=tuple(scoped)))
        missing.append(MissingValue(quantity, "conflicting_defaults", _unique(h for v in scoped for h in v.handles)))
        return None
    if found:
        missing.append(MissingValue(quantity, "not_structural_elevation", _unique(h for v in found for h in v.handles)))
    elif any(exc.quantity == quantity for exc in exceptions):
        missing.append(MissingValue(quantity, "only_scoped_clauses", _unique(h for e in exceptions if e.quantity == quantity for h in e.handles)))
    elif any(_mentions(quantity, clause.text) for clause in unparsed):
        missing.append(MissingValue(quantity, "clause_unparsed", _unique(h for c in unparsed if _mentions(quantity, c.text) for h in c.handles)))
    else:
        missing.append(MissingValue(quantity, "no_clause"))
    return None


def _unique(handles: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(handles))


def _mentions(quantity: str, text: str) -> bool:
    if quantity == QUANTITY_THICKNESS:
        return "板厚" in text or re.search(r"(?<![A-Za-z])[hH]\s*=", text) is not None
    return "标高" in text


def _replace_handles(value: SlabNoteValue, handles: tuple[str, ...]) -> SlabNoteValue:
    return replace(value, handles=handles)


def _title_ref(view: SubView) -> TitleRef | None:
    title = view.title
    if title is None:
        return None
    return TitleRef(text=title.text, raw=title.raw, handles=title.handles, bbox=title.bbox, level=title.level_range)


def _title_agreement(title: TitleRef | None, top: SlabNoteValue | None) -> str:
    if title is None or title.level is None or top is None:
        return "not_comparable"
    level = title.level
    if level.kind != "at" or level.lower.value_m is None:
        return "not_comparable"
    number = level.lower.value_m
    return "agree" if top.low - 0.0005 <= number <= top.high + 0.0005 else "conflict"


def _assemble(
    view: SubView,
    items: Sequence[_Item],
    note_handles: Sequence[str],
    shared_read: bool,
    values: Sequence[SlabNoteValue],
    exceptions: Sequence[SlabNoteException],
    unparsed: Sequence[UnparsedClause],
    statements: Sequence[NoteStatement],
) -> SlabField:
    missing: list[MissingValue] = []
    conflicts: list[ValueConflict] = []
    thickness = _pick_default(QUANTITY_THICKNESS, values, missing, conflicts, exceptions, unparsed)
    top = _pick_default(QUANTITY_TOP_ELEVATION, values, missing, conflicts, exceptions, unparsed)
    title = _title_ref(view)
    agreement = _title_agreement(title, top)
    if thickness is not None and top is not None:
        status = STATUS_DEFAULTS_FOUND
    elif thickness is not None or top is not None or exceptions:
        status = STATUS_PARTIAL
    else:
        status = STATUS_NO_SLAB_DEFINITION
    warnings = tuple(dict.fromkeys(
        f"{FLAG_IMPLAUSIBLE_THICKNESS}:{value.low:g}:{','.join(value.handles)}"
        for value in (*values, *exceptions)
        if FLAG_IMPLAUSIBLE_THICKNESS in value.flags
    ))
    if status == STATUS_DEFAULTS_FOUND and agreement == "agree" and not unparsed and not conflicts and not warnings:
        confidence = "high"
    elif status == STATUS_DEFAULTS_FOUND and agreement != "conflict" and not conflicts and not warnings:
        confidence = "medium"
    else:
        confidence = "low"
    cited: list[str] = []
    for value in (thickness, top):
        if value is not None:
            cited.extend(value.handles)
    for exception in exceptions:
        cited.extend(exception.handles)
    for clause in unparsed:
        cited.extend(clause.handles)
    if title is not None:
        cited.extend(title.handles)
    source_value = thickness or top
    source_handle = source_value.handles[0] if source_value is not None and source_value.handles else None
    source_bbox = None
    if source_handle is not None:
        entity = view.sheet.entity(source_handle)
        source_bbox = entity.bbox if entity is not None else None
    return SlabField(
        drawing_id=view.sheet.drawing_id,
        formal_number=view.sheet.formal_number,
        view_key=view.key,
        view_type=view.view_type,
        title=title,
        default_thickness=thickness,
        default_top_elevation=top,
        exceptions=tuple(exceptions),
        unparsed_clauses=tuple(unparsed),
        statements=tuple(statements),
        missing=tuple(missing),
        conflicts=tuple(conflicts),
        title_agreement=agreement,
        status=status,
        confidence_class=confidence,
        note_handles=tuple(note_handles),
        handles=tuple(dict.fromkeys(cited)),
        source_handle=source_handle,
        source_bbox=source_bbox,
        items_read=len(items),
        shared_notes_read=shared_read,
        values=tuple(values),
        warnings=warnings,
    )


__all__ = [
    "APPLICABLE_ELEVATION_KINDS",
    "BASIS_SHEET_DEFAULT",
    "BASIS_SHEET_EXCEPTION",
    "BINDING_AXIS_LOCATED",
    "BINDING_AXIS_UNLOCATED",
    "BINDING_LABELS_FOUND",
    "BINDING_UNLOCATED",
    "KIND_ARCHITECTURAL",
    "KIND_ARCHITECTURAL_SLOPE",
    "KIND_SLAB_TOP",
    "KIND_STRUCTURAL",
    "KIND_STRUCTURAL_SLOPE",
    "KIND_UNSPECIFIED",
    "FLAG_IMPLAUSIBLE_THICKNESS",
    "MEMBER_SLAB_STEMS",
    "QUANTITY_THICKNESS",
    "QUANTITY_TOP_ELEVATION",
    "SCOPE_AXIS_RANGE",
    "SCOPE_ROOM",
    "SLAB_THICKNESS_RANGE_MM",
    "STATUS_DEFAULTS_FOUND",
    "STATUS_NO_SLAB_DEFINITION",
    "STATUS_PARTIAL",
    "UNPARSED_FAR_FROM_LEVEL",
    "UNPARSED_NO_RULE",
    "UNPARSED_NOT_EXPLAINED",
    "VIEW_LEVEL_TOLERANCE_M",
    "AxisRange",
    "FrozenMap",
    "HandleRef",
    "MissingValue",
    "NoteStatement",
    "SlabField",
    "SlabNoteException",
    "SlabNoteValue",
    "TitleRef",
    "UnparsedClause",
    "NoteClause",
    "ValueConflict",
    "angle_gap",
    "line_loops",
    "note_clauses",
    "owner_handle",
    "point_in_polygon",
    "polygon_area",
    "read_slab_notes",
    "to_plain",
]
