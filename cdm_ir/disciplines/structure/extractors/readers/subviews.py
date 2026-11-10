"""Sub-view splitting: view titles, per-view membership, axis tables and note blocks.

A view title is an upright single-line text that ends like a title (``…图``,
``…表3``, ``…大样``) and is confirmed by an adjacent ``1:N`` text, a free-standing
underline, or a clearly large height (never for lines of a note block). Leader
shelves and table borders are not free-standing (another line meets their ends), so
labels on leaders never become titles. Fragments of the same height and layer
stacked within 1.5 heights merge into one title (the two-line title on 11/33).

Drawing content is grouped into connected blobs. A table title heads the ruled grid
under it (whatever only nearly touches the grid is cut off as a blob of its own); any
other blob goes to the largest title in its lower half or below it within reach (4 %
of the sheet's long side), the nearest among equals (PKPM puts titles under their
view; stray lines can link small details into a plan's blob, and their titles are
smaller). A blob without such a title continues the titled drawing it nearly touches
(two text heights), else takes a title beside it; the rest join the nearest drawing
at least their size or stay untitled. Nothing is placed across a sheet partition
line, and nothing joins a schedule from outside its frame (its title and the table it
heads or sits on, once found).
A note block is a stack of text led by a header (``说明``, ``注``) or a section heading
(``(二)…``, ``三、…``), or numbered; a section heading never continues the block above
it. Note blocks go to the title they sit beside or under; notes owned by no title are
the sheet's ``shared_notes``. A sheet with one title, or none, is one view covering the
drawing area.
"""

from __future__ import annotations

import math
import re
import statistics
import threading
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace

from .entities import Box, Entity, GridIndex, Sheet, TextInfo, box_center, box_gap, box_union
from .levels import LevelRange, parse_level_range
from .scale import ScaleText, parse_scale_text

AXIS_LABEL_RE = re.compile(
    r"^(?:\d{1,2}[A-Za-z']?|[A-Z]{1,2}[0-9']{0,2}|\d{1,2}/[A-Z0-9]{1,4}|[A-Z]{1,2}/[A-Z0-9]{1,4})$"
)
NOTE_HEADER_RE = re.compile(r"^(说明|注|附注|备注|注意)\s*[:：]?\s*(.*)$")
NOTE_ITEM_RE = re.compile(r"^\(?(\d{1,2})\s*[.、:)．）]\s*")
_SECTION_HEAD_RE = re.compile(r"^\s*(?:[(（]\s*[一二三四五六七八九十]+\s*[)）]|[一二三四五六七八九十]+\s*[、.．])")
TITLE_SUFFIX_RE = re.compile(
    r"(?:图|表\s*[0-9A-Za-z一二三四五六七八九十]*|大样|详图|节点|剖面|构造|做法)\s*(?:\([^)]*\))?$"
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# (pattern on the title with its level expression removed, view_type, kind)
VIEW_TYPE_RULES: tuple[tuple[re.Pattern[str], str | None, str], ...] = (
    (re.compile(r"墙柱.*表"), "wall_column_schedule", "schedule"),
    (re.compile(r"柱.*表"), "column_schedule", "schedule"),
    (re.compile(r"表\s*[0-9A-Za-z一二三四五六七八九十]*$"), "table", "schedule"),
    (re.compile(r"模板图"), "formwork", "detail"),
    (re.compile(r"大样|详图|示意图|节点|剖面"), "detail", "detail"),
    (re.compile(r"(?:构造|做法)\s*(?:\([^)]*\))?$"), "detail", "detail"),
    (re.compile(r"柱.*(?:平面|定位)"), "column_plan", "plan"),
    (re.compile(r"梁板.*(?:配筋|平面|布置)"), "beam_slab_plan", "plan"),
    (re.compile(r"梁.*(?:配筋|平面|布置)"), "beam_plan", "plan"),
    (re.compile(r"基础.*平面|筏板|承台|底板"), "foundation_plan", "plan"),
    (re.compile(r"板.*配筋|现浇板|楼板"), "slab_plan", "plan"),
    (re.compile(r"说明"), "general_notes", "notes"),
    (re.compile(r"平面|布置图|结构图|配筋图"), None, "plan"),
)

TITLE_MIN_HEIGHT = 1.5
TITLE_LARGE_HEIGHT = 2.0
TITLE_MAX_CHARS = 40
FRAGMENT_GAP = 1.5
BLOB_LINK = 1.0
TOUCH_LINK = 2.0
GRID_LINK = 0.05
AXIS_STUB_PAPER_MM = 15.0

_SPLIT_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class ViewTitle:
    """A view title. ``text`` joins fragments top to bottom; ``raw`` keeps each verbatim, one per line."""

    text: str
    raw: str
    handles: tuple[str, ...]
    bbox: Box
    text_height: float
    cue: str
    underline_handles: tuple[str, ...]
    scale: ScaleText | None
    level_range: LevelRange | None


@dataclass(frozen=True, slots=True)
class Axis:
    """One axis of a view. ``vertical`` axes are lines ``x = coord`` (usually numbered)."""

    label: str | None
    orientation: str
    coord: float
    extent: tuple[float, float]
    line_handles: tuple[str, ...]
    label_handles: tuple[str, ...]
    bubble_handles: tuple[str, ...]
    flags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class NoteLine:
    text: str
    raw: str
    handle: str
    bbox: Box
    item: str | None


@dataclass(frozen=True, slots=True)
class NoteItem:
    """A numbered clause with its continuation lines joined (``number`` None for unnumbered text)."""

    number: str | None
    text: str
    handles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class NoteBlock:
    header: str | None
    header_handle: str | None
    lines: tuple[NoteLine, ...]
    items: tuple[NoteItem, ...]
    bbox: Box
    handles: tuple[str, ...]

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)


@dataclass(frozen=True, slots=True, eq=False, weakref_slot=True)
class SubView:
    """One view of a sheet: its title, member entities, axes and notes."""

    key: str
    index: int
    kind: str
    view_type: str | None
    title: ViewTitle | None
    bbox: Box
    entities: tuple[Entity, ...]
    axes: tuple[Axis, ...]
    notes: tuple[NoteBlock, ...]
    shared_notes: tuple[NoteBlock, ...]
    basis: tuple[str, ...]
    sheet: Sheet = field(repr=False)
    members: frozenset[int] = field(repr=False, default=frozenset())
    _derived: dict = field(default_factory=dict, init=False, repr=False, compare=False)

    @property
    def drawing_id(self) -> str:
        return self.sheet.drawing_id

    @property
    def level_range(self) -> LevelRange | None:
        return self.title.level_range if self.title is not None else None

    def contains(self, entity: Entity) -> bool:
        return entity.index in self.members

    def axis(self, label: str, orientation: str | None = None) -> Axis | None:
        """The unique axis with this label (``None`` when absent or duplicated)."""

        matches = [
            axis
            for axis in self.axes
            if axis.label == label and (orientation is None or axis.orientation == orientation)
        ]
        return matches[0] if len(matches) == 1 else None

    def axis_table(self, orientation: str) -> dict[str, float]:
        """Label → coordinate for uniquely labelled axes of one orientation."""

        coords: dict[str, list[float]] = {}
        for axis in self.axes:
            if axis.orientation == orientation and axis.label:
                coords.setdefault(axis.label, []).append(axis.coord)
        return {label: values[0] for label, values in coords.items() if len(values) == 1}

    def texts(self) -> tuple[Entity, ...]:
        return tuple(entity for entity in self.entities if entity.text is not None)


@dataclass(frozen=True, slots=True)
class OffView:
    """An entity of the sheet that is in no view, and why."""

    entity: Entity
    reason: str


@dataclass(frozen=True, slots=True, eq=False)
class SheetSplit:
    """A sheet's views and every entity outside them: views, ``shared``, ``unassigned`` and ``excluded``
    partition ``sheet.entities``.

    ``shared`` belongs to the whole sheet: ``shared_note`` (a note block no title owns, also on every
    view's ``shared_notes``) or ``separator`` (a divider line). ``unassigned`` is drawing content the split
    could not place (``loose_note_text``, ``unplaced``). ``excluded`` is not drawing content: ``frame``,
    ``title_block`` (more than half of the box inside it, and more than inside the drawing area) or
    ``outside_drawing_area`` (half or less inside). Nested rows follow their owner.
    """

    sheet: Sheet = field(repr=False)
    views: tuple[SubView, ...]
    shared: tuple[OffView, ...]
    unassigned: tuple[OffView, ...]
    excluded: tuple[OffView, ...]

    def view_of(self, entity: Entity) -> SubView | None:
        return next((view for view in self.views if view.contains(entity)), None)


@dataclass(slots=True)
class _Title:
    parts: list[Entity]
    height: float
    underlines: list[str]
    underline_box: Box | None
    cue: str
    scale: ScaleText | None = None
    scale_entity: Entity | None = None

    @property
    def box(self) -> Box:
        return box_union([part.text.box for part in self.parts] + [self.underline_box])


def split_sheet(sheet: Sheet) -> SheetSplit:
    """The sheet's views plus every entity in none of them, with the reason. Cached on the sheet."""

    with _SPLIT_LOCK:
        cached = sheet._derived.get("split")
    if cached is not None:
        return cached
    split = _split(sheet)
    with _SPLIT_LOCK:
        split = sheet._derived.setdefault("split", split)
    return split


def split_subviews(sheet: Sheet) -> tuple[SubView, ...]:
    """Views of a sheet in reading order (rows top to bottom, then left to right). Cached on the sheet."""

    return split_sheet(sheet).views


def _split(sheet: Sheet) -> SheetSplit:
    reasons = {entity.index: _pool_reason(entity, sheet) for entity in sheet.entities}
    pool = [entity for entity in sheet.entities if reasons[entity.index] is None]
    top = [entity for entity in pool if not entity.nested]
    heights = [entity.text.height for entity in top if entity.text is not None]
    unit = statistics.median(heights) if heights else 2.5 * sheet.paper_scale
    titles = _find_titles(top, unit, sheet.paper_scale)
    title_members = [_title_handles(title) for title in titles]
    if len(titles) <= 1:
        title = _view_title(titles[0]) if titles else _sheet_title(sheet)
        cue = titles[0].cue if titles else ("sheet_title" if title else "untitled")
        notes = _note_blocks([entity for entity in top if entity.text is not None], unit, title_members)
        view = _make_view(sheet, 0, title, pool, notes, (), ("single_view_sheet", f"title:{cue}"), unit)
        return _sheet_split(sheet, (replace(view, key="primary"),), reasons, {}, {})

    owner = _owner_index(pool)
    title_of: dict[int, int] = {}
    for position, handles in enumerate(title_members):
        for entity in top:
            if entity.handle in handles:
                title_of[entity.index] = position
    rest = [entity for entity in top if entity.index not in title_of]
    shared: dict[int, str] = {}
    if sheet.drawing_area is not None:
        shared.update((entity.index, "separator") for entity in rest if _is_divider(entity, sheet.drawing_area, sheet.paper_scale))
        rest = [entity for entity in rest if entity.index not in shared]
    blobs = _blobs(rest, BLOB_LINK * unit)
    blob_boxes = [box_union(entity.bbox for entity in blob) for blob in blobs]
    kinds = [_classify(_view_title(title)) for title in titles]
    tables = [position for position, (_, view_type) in enumerate(kinds) if view_type == "table"]
    heads = [_headed_by(box, titles, tables) if box is not None else None for box in blob_boxes]
    blobs, blob_boxes, heads = _cut_to_grids(blobs, blob_boxes, heads, titles, unit)
    heading = {position for position in heads if position is not None}
    extent = sheet.drawing_area or sheet.frame_bbox or box_union(entity.bbox for entity in top) or (0, 0, 1, 1)
    long_side = max(extent[2] - extent[0], extent[3] - extent[1])
    reach = 0.04 * long_side
    note_texts: list[Entity] = []
    groups: list[list[int]] = [[] for _ in titles]
    orphans: list[list[Entity]] = []
    pending: list[tuple[list[Entity], Box | None]] = []
    drawn: list[tuple[list[Entity], Box | None, int | None]] = []
    for blob, box, head in zip(blobs, blob_boxes, heads):
        if _is_note_blob(blob):
            note_texts.extend(blob)
        elif _is_separator(blob, extent):
            shared.update((entity.index, "separator") for entity in blob)
        else:
            drawn.append((blob, box, head))
    walls = [sheet.entities[index].bbox for index, reason in shared.items() if reason == "separator"]
    for blob, box, head in drawn:
        target = head
        if target is None and box is not None:
            target = _title_below(box, titles, heading, reach=reach, walls=walls)
        if target is None:
            pending.append((blob, box))
            continue
        groups[target].extend(entity.index for entity in blob)
    frames: list[Box | None] = [
        box_union([titles[position].box, *(sheet.entities[index].bbox for index in groups[position])])
        if kind == "schedule" and groups[position] else None
        for position, (kind, _) in enumerate(kinds)
    ]
    touched = _touching_groups(sheet, pending, groups, link=TOUCH_LINK * unit, frames=frames, tol=unit, walls=walls)
    for (blob, box), target in zip(pending, touched):
        if target is None and box is not None:
            target = _title_beside(box, titles, reach=reach, frames=frames, tol=unit, walls=walls)
        if target is None:
            orphans.append(blob)
            continue
        groups[target].extend(entity.index for entity in blob)
    for entity_index, position in title_of.items():
        groups[position].append(entity_index)
    notes = _note_blocks(note_texts, unit, title_members)
    shared_notes: list[NoteBlock] = []
    claimed_notes: set[int] = set()
    owned_blocks: list[tuple[NoteBlock, int | None]] = []
    by_handle = {entity.handle: entity.index for entity in note_texts}
    for block in notes:
        target = _note_owner(block, titles)
        block_indices = [by_handle[handle] for handle in block.handles if handle in by_handle]
        if target is None:
            shared_notes.append(block)
            shared.update((index, "shared_note") for index in block_indices)
        else:
            groups[target].extend(block_indices)
        owned_blocks.append((block, target))
        claimed_notes.update(block_indices)
    loose: list[Entity] = []
    for entity in note_texts:
        if entity.index in claimed_notes:
            continue
        under = _overlaid_block(entity, owned_blocks)
        if under is not None:
            if under[1] is None:
                shared[entity.index] = "shared_note"
            else:
                groups[under[1]].append(entity.index)
            continue
        target = _title_beside(entity.bbox, titles, reach=reach, frames=frames, tol=unit, walls=walls)
        if target is None:
            loose.append(entity)
        else:
            groups[target].append(entity.index)
    boxes = [box_union(sheet.entities[index].bbox for index in members) for members in groups]
    sizes = [len(members) for members in groups]
    member_boxes = [[sheet.entities[index].bbox for index in members] for members in groups]
    untitled: list[list[int]] = []
    for blob in orphans:
        box = box_union(entity.bbox for entity in blob)
        nearest = _nearest_group(
            box, boxes, reach=reach, size=len(blob), sizes=sizes, frames=frames, tol=unit, members=member_boxes,
            walls=walls,
        )
        if nearest is None:
            untitled.append([entity.index for entity in blob])
        else:
            groups[nearest].extend(entity.index for entity in blob)
    clusters = _cluster_untitled(sheet, untitled, link=6.0 * unit)
    candidates = boxes + [box_union(sheet.entities[index].bbox for index in cluster) for cluster in clusters]
    member_boxes += [[sheet.entities[index].bbox for index in cluster] for cluster in clusters]
    unassigned: dict[int, str] = {}
    for entity in loose:
        nearest = _nearest_group(
            entity.bbox, candidates, reach=reach, frames=frames, tol=unit, members=member_boxes, walls=walls
        )
        if nearest is None:
            unassigned[entity.index] = "loose_note_text"
        elif nearest < len(groups):
            groups[nearest].append(entity.index)
        else:
            clusters[nearest - len(groups)].append(entity.index)
    drafts: list[tuple[ViewTitle | None, list[int], tuple[NoteBlock, ...], tuple[str, ...]]] = []
    for position, title in enumerate(titles):
        drafts.append((_view_title(title), groups[position], (), (f"title:{title.cue}",)))
    for cluster in clusters:
        drafts.append((None, cluster, (), ("untitled_cluster",)))
    ordered = _reading_order(sheet, drafts)
    views: list[SubView] = []
    shared_tuple = tuple(shared_notes)
    shared_handles = {handle for block in shared_notes for handle in block.handles}
    for position, (title, members, _, basis) in enumerate(ordered):
        entities = _with_nested(sheet, members, owner)
        own_texts = [entity for entity in entities if entity.text is not None and entity.handle not in shared_handles]
        own_notes = _note_blocks(own_texts, unit, title_members)
        views.append(_make_view(sheet, position, title, entities, own_notes, shared_tuple, basis, unit))
    return _sheet_split(sheet, tuple(_assign_keys(views)), reasons, shared, unassigned)


def _sheet_split(
    sheet: Sheet,
    views: tuple[SubView, ...],
    reasons: dict[int, str | None],
    shared: dict[int, str],
    unassigned: dict[int, str],
) -> SheetSplit:
    placed = set().union(*(view.members for view in views))
    top_index = {entity.handle: entity.index for entity in sheet.entities if not entity.nested}
    found: dict[str, list[OffView]] = {"shared": [], "unassigned": [], "excluded": []}
    for entity in sheet.entities:
        if entity.index in placed:
            continue
        key = top_index.get(entity.owner_handle, entity.index) if entity.nested else entity.index
        reason = reasons[entity.index] or reasons.get(key)
        if reason is not None:
            found["excluded"].append(OffView(entity, reason))
        elif key in shared:
            found["shared"].append(OffView(entity, shared[key]))
        else:
            found["unassigned"].append(OffView(entity, unassigned.get(key, "unplaced")))
    return SheetSplit(
        sheet=sheet,
        views=views,
        shared=tuple(found["shared"]),
        unassigned=tuple(found["unassigned"]),
        excluded=tuple(found["excluded"]),
    )


def _overlaid_block(entity: Entity, blocks: Sequence[tuple[NoteBlock, int | None]]) -> tuple[NoteBlock, int | None] | None:
    """The note block whose line a short text (a rebar glyph drawn over the line) sits on."""

    if entity.text is None or len(entity.text.value.strip()) > 2:
        return None
    best: tuple[float, NoteBlock, int | None] | None = None
    for block, target in blocks:
        for line in block.lines:
            gap = box_gap(entity.bbox, line.bbox)
            if gap <= 0.5 * (line.bbox[3] - line.bbox[1]) and (best is None or gap < best[0]):
                best = (gap, block, target)
    return (best[1], best[2]) if best is not None else None


def _in_pool(entity: Entity, sheet: Sheet) -> bool:
    return _pool_reason(entity, sheet) is None


def _pool_reason(entity: Entity, sheet: Sheet) -> str | None:
    """Why an entity is not drawing content, None when it is. Straddlers go by majority overlap."""

    if entity.role == "frame":
        return "frame"
    tol = 0.5 * sheet.paper_scale
    in_area = _share_inside(entity.bbox, sheet.drawing_area, tol) if sheet.drawing_area is not None else 1.0
    in_block = _share_inside(entity.bbox, sheet.title_block, tol) if sheet.title_block is not None else 0.0
    if in_block > 0.5 and in_block >= in_area:
        return "title_block"
    if in_area <= 0.5:
        return "outside_drawing_area"
    return None


def _share_inside(box: Box, region: Box, tol: float) -> float:
    """Fraction of ``box`` inside ``region`` grown by ``tol``: by area, by length for a line, 0 or 1 for a point."""

    x0, y0, x1, y1 = region[0] - tol, region[1] - tol, region[2] + tol, region[3] + tol
    width, height = box[2] - box[0], box[3] - box[1]
    along_x = max(0.0, min(box[2], x1) - max(box[0], x0)) / width if width > 1e-9 else float(x0 <= box[0] <= x1)
    along_y = max(0.0, min(box[3], y1) - max(box[1], y0)) / height if height > 1e-9 else float(y0 <= box[1] <= y1)
    return along_x * along_y


def _inside(inner: Box, outer: Box, tol: float) -> bool:
    return (
        inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol
        and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol
    )


def _upright(entity: Entity) -> bool:
    rotation = entity.text.rotation_deg % 360.0 if entity.text is not None else 0.0
    return rotation <= 1.0 or rotation >= 359.0


# --------------------------------------------------------------------------- titles


def _find_titles(top: Sequence[Entity], unit: float, paper_scale: float) -> list[_Title]:
    texts = [entity for entity in top if entity.text is not None and _upright(entity)]
    scales = [(entity, parse_scale_text(entity)) for entity in texts]
    scale_texts = [(entity, scale) for entity, scale in scales if scale is not None]
    scale_handles = {entity.handle for entity, _ in scale_texts}
    straight = _straight_pieces(top)
    piece_index = GridIndex([piece[0] for piece in straight], cell=max(10.0 * unit, 1.0))
    in_notes = {handle for block in _note_blocks(texts, unit, ()) for handle in block.handles}
    titles: list[_Title] = []
    used: set[str] = set()
    candidates = sorted(
        (entity for entity in texts if entity.handle not in scale_handles and _title_like(entity, unit)),
        key=lambda entity: (-entity.text.height, entity.index),
    )
    for entity in candidates:
        if entity.handle in used:
            continue
        height = entity.text.height
        underline = _underline(entity, straight, piece_index)
        scale_entity, scale = _nearest_scale(
            entity.text.box, underline[1] if underline else None, height, scale_texts, used
        )
        if scale is not None:
            cue = "scale_text"
        elif underline is not None:
            cue = "underline"
        elif height >= TITLE_LARGE_HEIGHT * unit and entity.handle not in in_notes:
            cue = "large_text"
        elif entity.role is None and entity.handle not in in_notes and not _rests_on_line(entity, straight, piece_index):
            cue = "standalone_text"
        else:
            continue
        title = _Title(
            parts=[entity],
            height=height,
            underlines=list(underline[0]) if underline else [],
            underline_box=underline[1] if underline else None,
            cue=cue,
            scale=scale,
            scale_entity=scale_entity,
        )
        used.add(entity.handle)
        if scale_entity is not None:
            used.add(scale_entity.handle)
        titles.append(title)
    for title in titles:
        _merge_fragments(title, texts, used, scale_handles | in_notes)
    return titles


def _title_like(entity: Entity, unit: float) -> bool:
    """Single-line, title-sized text ending like a title; notes and cross-references (``…见…图``) excluded."""

    value = entity.text.value
    return (
        entity.text.height >= TITLE_MIN_HEIGHT * unit
        and "\n" not in value
        and len(value) <= TITLE_MAX_CHARS
        and "见" not in value
        and NOTE_HEADER_RE.match(value) is None
        and _CJK_RE.search(value) is not None
        and TITLE_SUFFIX_RE.search(value) is not None
    )


def _rests_on_line(entity: Entity, pieces: Sequence[tuple[Box, Entity, bool]], index: GridIndex) -> bool:
    """A horizontal line under at least half the text: a leader shelf, an underline or a cell border.

    The top edge of a table (two or more lines end on it between its ends) does not count, so a table's
    title may sit on it, unless a line also runs over the text, which makes the text a cell."""

    x0, y0, x1, y1 = entity.text.box
    height = entity.text.height

    def across(low: float, high: float) -> list[tuple[Box, Entity]]:
        found = []
        for position in index.query((x0, low, x1, high)):
            box, owner, _ = pieces[position]
            if owner.handle == entity.handle or box[3] - box[1] > 1e-6 * max(box[2] - box[0], 1.0):
                continue
            if low <= box[1] <= high and min(box[2], x1) - max(box[0], x0) >= 0.5 * (x1 - x0):
                found.append((box, owner))
        return found

    below = across(y0 - 1.3 * height, y0 + 0.4 * height)
    if not below:
        return False
    if any(not _table_edge(box, owner, pieces, index, 0.3 * height) for box, owner in below):
        return True
    return bool(across(y1 - 0.4 * height, y1 + 1.3 * height))


def _table_edge(box: Box, owner: Entity, pieces: Sequence[tuple[Box, Entity, bool]], index: GridIndex, tol: float) -> bool:
    y = box[1]
    meeting: set[int] = set()
    for position in index.query((box[0] + tol, y - tol, box[2] - tol, y + tol)):
        other, other_owner, _ = pieces[position]
        if other_owner.handle == owner.handle or other[3] - other[1] <= 1e-6 * max(other[2] - other[0], 1.0):
            continue
        for px, py in ((other[0], other[1]), (other[2], other[3]), (other[0], other[3]), (other[2], other[1])):
            if box[0] + tol < px < box[2] - tol and abs(py - y) <= tol:
                meeting.add(position)
                break
    return len(meeting) >= 2


def _straight_pieces(entities: Sequence[Entity]) -> list[tuple[Box, Entity, bool]]:
    """Straight pieces as (box, entity, is_open_two_point) for underline and leader tests."""

    pieces: list[tuple[Box, Entity, bool]] = []
    for entity in entities:
        if entity.kind not in {"segment", "polyline"}:
            continue
        simple = entity.kind == "segment" or (len(entity.points) == 2 and not entity.closed)
        for start, end in entity.segments():
            box = (min(start[0], end[0]), min(start[1], end[1]), max(start[0], end[0]), max(start[1], end[1]))
            pieces.append((box, entity, simple))
    return pieces


def _underline(
    entity: Entity,
    pieces: Sequence[tuple[Box, Entity, bool]],
    index: GridIndex,
) -> tuple[tuple[str, ...], Box] | None:
    """Free-standing horizontal two-point line(s) just under the text; ``None`` for leaders and borders."""

    info = entity.text
    height = info.height
    x0, y0, x1, y1 = info.box
    width = x1 - x0
    probe = (x0 - 2.0 * height, y0 - 1.3 * height, x1 + 2.0 * height, y0 + 0.4 * height)
    found: list[tuple[float, Box, Entity]] = []
    for position in index.query(probe):
        box, owner, simple = pieces[position]
        if not simple or owner.handle == entity.handle or box[3] - box[1] > 1e-6 * max(box[2] - box[0], 1.0):
            continue
        y = box[1]
        if not (y0 - 1.3 * height <= y <= y0 + 0.4 * height):
            continue
        if owner.role == "title_underline":
            if box[0] > x1 or box[2] < x0 + 0.5 * width or box[0] < x0 - 4.0 * height:
                continue
        elif box[0] > x0 + 0.5 * height or box[0] < x0 - 4.0 * height or min(box[2], x1) - max(box[0], x0) < 0.8 * width:
            continue
        if not _free_standing(box, owner, pieces, index, 0.3 * height):
            continue
        found.append((y0 - y, box, owner))
    if not found:
        return None
    found.sort(key=lambda item: item[0])
    first = found[0]
    handles = [first[2].handle]
    box = first[1]
    for gap, other, owner in found[1:]:
        if gap - first[0] <= 0.5 * height and owner.handle not in handles:
            handles.append(owner.handle)
            box = box_union([box, other])
    return tuple(handles), box


def _free_standing(
    box: Box,
    owner: Entity,
    pieces: Sequence[tuple[Box, Entity, bool]],
    index: GridIndex,
    tol: float,
) -> bool:
    y = box[1]
    for end_x in (box[0], box[2]):
        probe = (end_x - tol, y - tol, end_x + tol, y + tol)
        for position in index.query(probe):
            other, other_owner, _ = pieces[position]
            if other_owner.handle == owner.handle:
                continue
            if other[3] - other[1] <= 1e-6 * max(other[2] - other[0], 1.0):
                continue
            for px, py in ((other[0], other[1]), (other[2], other[3]), (other[0], other[3]), (other[2], other[1])):
                if abs(px - end_x) <= tol and abs(py - y) <= tol:
                    return False
    return True


def _nearest_scale(
    text_box: Box,
    underline: Box | None,
    height: float,
    scale_texts: Sequence[tuple[Entity, ScaleText]],
    used: set[str],
) -> tuple[Entity | None, ScaleText | None]:
    """A ``1:N`` on the title's line to its right, or hugging the right half of its underline."""

    best: tuple[float, Entity, ScaleText] | None = None
    text_cy = (text_box[1] + text_box[3]) / 2.0
    for entity, scale in scale_texts:
        if entity.handle in used or entity.text.height < 0.5 * height:
            continue
        sbox = entity.text.box
        scy = (sbox[1] + sbox[3]) / 2.0
        gap: float | None = None
        if abs(scy - text_cy) <= height and sbox[0] >= text_box[2] - 0.5 * height:
            gap = box_gap(text_box, sbox) if box_gap(text_box, sbox) <= 6.0 * height else None
        if gap is None and underline is not None:
            line_y = underline[1]
            if (
                abs(scy - line_y) <= 2.0 * height
                and sbox[0] >= (underline[0] + underline[2]) / 2.0
                and box_gap(underline, sbox) <= 2.0 * height
            ):
                gap = box_gap(underline, sbox)
        if gap is None:
            continue
        if best is None or gap < best[0]:
            best = (gap, entity, scale)
    return (best[1], best[2]) if best else (None, None)


def _merge_fragments(title: _Title, texts: Sequence[Entity], used: set[str], excluded: set[str]) -> None:
    """Pull in same-height, same-layer text directly above or on the same line (two-line titles)."""

    changed = True
    while changed:
        changed = False
        box = title.box
        for entity in texts:
            if entity.handle in used or entity.handle in excluded:
                continue
            info = entity.text
            if (
                abs(info.height - title.height) > 0.05 * title.height
                or entity.layer != title.parts[0].layer
                or "\n" in info.value
                or not _CJK_RE.search(info.value)
            ):
                continue
            tbox = info.box
            overlap = min(tbox[2], box[2]) - max(tbox[0], box[0])
            above = 0.0 <= tbox[1] - box[3] + 0.3 * title.height <= FRAGMENT_GAP * title.height + 0.3 * title.height
            same_line = abs(box_center(tbox)[1] - box_center(title.parts[0].text.box)[1]) <= 0.3 * title.height and (
                0.0 <= tbox[0] - box[2] <= FRAGMENT_GAP * title.height
                or 0.0 <= box[0] - tbox[2] <= FRAGMENT_GAP * title.height
            )
            if (above and overlap > 0.0) or same_line:
                title.parts.append(entity)
                used.add(entity.handle)
                changed = True
    title.parts.sort(key=lambda part: (-round(part.text.box[3] / max(title.height, 1e-9)), part.text.box[0]))


def _title_handles(title: _Title) -> set[str]:
    handles = {part.handle for part in title.parts}
    handles.update(title.underlines)
    if title.scale_entity is not None:
        handles.add(title.scale_entity.handle)
    return handles


def _view_title(title: _Title) -> ViewTitle:
    text = "".join(part.text.value.replace("\n", "") for part in title.parts)
    handles = tuple(part.handle for part in title.parts)
    return ViewTitle(
        text=text,
        raw="\n".join(part.text.raw for part in title.parts),
        handles=handles,
        bbox=box_union([part.bbox for part in title.parts]),
        text_height=title.height,
        cue=title.cue,
        underline_handles=tuple(title.underlines),
        scale=title.scale,
        level_range=parse_level_range(text, handles=handles),
    )


def _sheet_title(sheet: Sheet) -> ViewTitle | None:
    """The catalogue title, cited by the title-block text that spells it when there is one."""

    wanted = re.sub(r"\s+", "", sheet.title or "")
    if not wanted:
        return None
    matches: list[Entity] = []
    if sheet.title_block is not None:
        for entity in sheet.query(sheet.title_block, predicate=lambda item: item.text is not None):
            if re.sub(r"\s+", "", entity.text.value) == wanted:
                matches.append(entity)
    handles = tuple(dict.fromkeys(entity.handle for entity in matches))
    bbox = box_union(entity.bbox for entity in matches) or sheet.title_block or sheet.frame_bbox or (0, 0, 0, 0)
    return ViewTitle(
        text=wanted,
        raw=matches[0].text.raw if matches else sheet.title,
        handles=handles,
        bbox=bbox,
        text_height=max((entity.text.height for entity in matches), default=0.0),
        cue="sheet_title",
        underline_handles=(),
        scale=None,
        level_range=parse_level_range(wanted, handles=handles),
    )


# --------------------------------------------------------------------------- membership


def _owner_index(pool: Sequence[Entity]) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for entity in pool:
        if entity.nested:
            found.setdefault(entity.owner_handle, []).append(entity.index)
    return found


def _with_nested(sheet: Sheet, members: Iterable[int], owner: dict[str, list[int]]) -> list[Entity]:
    chosen: set[int] = set()
    for index in members:
        chosen.add(index)
        entity = sheet.entities[index]
        if not entity.nested:
            chosen.update(owner.get(entity.handle, ()))
    return [sheet.entities[index] for index in sorted(chosen)]


def _blobs(entities: Sequence[Entity], link: float) -> list[list[Entity]]:
    """Single-linkage groups of entities whose boxes come within ``link``."""

    if not entities:
        return []
    index = GridIndex([entity.bbox for entity in entities], cell=max(8.0 * link, 1e-6))
    parent = list(range(len(entities)))

    def find(item: int) -> int:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    for position, entity in enumerate(entities):
        for other in index.query(entity.bbox, link):
            if other <= position:
                continue
            a, b = find(position), find(other)
            if a != b:
                parent[b] = a
    groups: dict[int, list[Entity]] = {}
    for position, entity in enumerate(entities):
        groups.setdefault(find(position), []).append(entity)
    return list(groups.values())


def _is_note_blob(blob: Sequence[Entity]) -> bool:
    texts = [entity for entity in blob if entity.text is not None]
    if not texts or len(texts) < 0.8 * len(blob):
        return False
    return any(
        NOTE_HEADER_RE.match(entity.text.value) or NOTE_ITEM_RE.match(entity.text.value) for entity in texts
    )


def _is_divider(entity: Entity, area: Box, paper_scale: float) -> bool:
    """A straight line leaving the drawing-area border and crossing at least 30% of it: a sheet partition."""

    if entity.kind not in {"segment", "polyline"} or len(entity.points) != 2:
        return False
    x0, y0, x1, y1 = entity.bbox
    width, height = x1 - x0, y1 - y0
    reach = 2.0 * paper_scale
    if height <= 1e-6 * max(width, 1.0):
        return width >= 0.3 * (area[2] - area[0]) and (x0 <= area[0] + reach or x1 >= area[2] - reach)
    if width <= 1e-6 * max(height, 1.0):
        return height >= 0.3 * (area[3] - area[1]) and (y0 <= area[1] + reach or y1 >= area[3] - reach)
    return False


def _is_separator(blob: Sequence[Entity], extent: Box) -> bool:
    if len(blob) > 4 or any(entity.kind not in {"segment", "polyline"} for entity in blob):
        return False
    box = box_union(entity.bbox for entity in blob)
    return box is not None and (
        box[3] - box[1] >= 0.6 * (extent[3] - extent[1]) or box[2] - box[0] >= 0.6 * (extent[2] - extent[0])
    ) and min(box[2] - box[0], box[3] - box[1]) <= 1e-3 * max(box[2] - box[0], box[3] - box[1], 1.0)


def _headed_by(box: Box, titles: Sequence[_Title], tables: Collection[int]) -> int | None:
    """The table title (one of ``tables``) heading ``box``: at its top edge, inside it or just above."""

    best: tuple[float, int] | None = None
    for position in tables:
        title = titles[position]
        tbox = title.box
        if not box[0] <= (tbox[0] + tbox[2]) / 2.0 <= box[2]:
            continue
        if not box[3] - 2.0 * title.height <= tbox[1] <= box[3] + 1.5 * title.height:
            continue
        gap = abs(tbox[1] - box[3])
        if best is None or gap < best[0]:
            best = (gap, position)
    return best[1] if best else None


def _cut_to_grids(
    blobs: Sequence[list[Entity]],
    boxes: Sequence[Box | None],
    heads: Sequence[int | None],
    titles: Sequence[_Title],
    unit: float,
) -> tuple[list[list[Entity]], list[Box | None], list[int | None]]:
    """Blobs with each table-headed blob cut to its ruled grid; what lies outside the grid
    becomes headless blobs of its own (a section whose label nearly touches the table's last rule)."""

    out_blobs: list[list[Entity]] = []
    out_boxes: list[Box | None] = []
    out_heads: list[int | None] = []
    for blob, box, head in zip(blobs, boxes, heads):
        grid = _table_grid(blob, titles[head], unit) if head is not None else None
        inside = [entity for entity in blob if grid is None or _inside(entity.bbox, grid, unit)]
        if grid is None or len(inside) == len(blob) or not inside:
            out_blobs.append(blob)
            out_boxes.append(box)
            out_heads.append(head)
            continue
        out_blobs.append(inside)
        out_boxes.append(box_union(entity.bbox for entity in inside))
        out_heads.append(head)
        for part in _blobs([entity for entity in blob if not _inside(entity.bbox, grid, unit)], BLOB_LINK * unit):
            out_blobs.append(part)
            out_boxes.append(box_union(entity.bbox for entity in part))
            out_heads.append(None)
    return out_blobs, out_boxes, out_heads


def _table_grid(blob: Sequence[Entity], title: _Title, unit: float) -> Box | None:
    """The ruled grid of a table blob: the touching line work nearest the table's title, largest first."""

    best: tuple[float, int, Box] | None = None
    for part in _blobs([entity for entity in blob if entity.text is None], GRID_LINK * unit):
        box = box_union(entity.bbox for entity in part)
        if box is None:
            continue
        key = (box_gap(box, title.box), -len(part))
        if best is None or key < best[:2]:
            best = (key[0], key[1], box)
    return best[2] if best else None


def _title_below(
    box: Box,
    titles: Sequence[_Title],
    skip: Collection[int] = (),
    *,
    reach: float | None = None,
    walls: Sequence[Box] = (),
) -> int | None:
    """The title owning ``box``: in its lower half or under it (at most ``reach`` below), overlapping it
    horizontally, with no sheet partition line (``walls``) between them.

    The largest title wins (a plan title is larger than the detail titles that
    stray lines may link into the plan's blob), then the nearest one. Titles in ``skip``
    (tables heading the content under them) own nothing above them.
    """

    best: tuple[float, float, float, int] | None = None
    middle = (box[1] + box[3]) / 2.0
    for position, title in enumerate(titles):
        if position in skip:
            continue
        tbox = title.box
        if tbox[3] > max(middle, box[1] + 0.5 * title.height):
            continue
        if min(tbox[2], box[2]) - max(tbox[0], box[0]) <= 0.0:
            continue
        gap = max(box[1] - tbox[3], 0.0)
        if (reach is not None and gap > reach) or _separated(box, tbox, walls):
            continue
        offset = abs(box_center(tbox)[0] - box_center(box)[0])
        score = (-round(title.height, 1), gap, offset)
        if best is None or score < best[:3]:
            best = (*score, position)
    return best[3] if best else None


def _title_beside(
    box: Box,
    titles: Sequence[_Title],
    *,
    reach: float,
    frames: Sequence[Box | None] | None = None,
    tol: float = 0.0,
    walls: Sequence[Box] = (),
) -> int | None:
    """The nearest title within ``reach`` and not behind a partition line; a title with a frame (a table)
    only for a box inside the frame."""

    best: tuple[float, int] | None = None
    for position, title in enumerate(titles):
        if not _may_join(box, frames, position, tol) or _separated(box, title.box, walls):
            continue
        gap = box_gap(box, title.box)
        if gap <= reach and (best is None or gap < best[0]):
            best = (gap, position)
    return best[1] if best else None


def _may_join(box: Box, frames: Sequence[Box | None] | None, position: int, tol: float) -> bool:
    frame = frames[position] if frames is not None and position < len(frames) else None
    return frame is None or _inside(box, frame, tol)


def _separated(a: Box, b: Box, walls: Sequence[Box]) -> bool:
    """Whether a sheet partition line (a wall: a horizontal or vertical separator) runs between ``a`` and ``b``:
    the boxes lie on opposite sides of it and it spans the band where they face each other."""

    for wall in walls:
        vertical = wall[2] - wall[0] <= wall[3] - wall[1]
        across, along = (0, 1) if vertical else (1, 0)
        line = (wall[across] + wall[across + 2]) / 2.0
        if not (a[across + 2] <= line <= b[across] or b[across + 2] <= line <= a[across]):
            continue
        low, high = sorted((max(a[along], b[along]), min(a[along + 2], b[along + 2])))
        if wall[along] <= high and wall[along + 2] >= low:
            return True
    return False


def _touching_groups(
    sheet: Sheet,
    pending: Sequence[tuple[Sequence[Entity], Box | None]],
    groups: Sequence[Sequence[int]],
    *,
    link: float,
    frames: Sequence[Box | None],
    tol: float,
    walls: Sequence[Box] = (),
) -> list[int | None]:
    """Per pending blob, the titled group whose drawn members it comes within ``link`` of: the nearest member,
    then the larger group. A table group counts only for a blob inside its frame."""

    members = [(position, sheet.entities[index].bbox) for position, group in enumerate(groups) for index in group]
    if not members:
        return [None] * len(pending)
    index = GridIndex([bbox for _, bbox in members], cell=max(8.0 * link, 1e-6))
    found: list[int | None] = []
    for blob, box in pending:
        best: tuple[float, int, int] | None = None
        for entity in blob:
            for hit in index.query(entity.bbox, link):
                position, bbox = members[hit]
                gap = box_gap(entity.bbox, bbox)
                if gap > link or box is None or not _may_join(box, frames, position, tol):
                    continue
                if _separated(entity.bbox, bbox, walls):
                    continue
                score = (gap, -len(groups[position]), position)
                if best is None or score < best:
                    best = score
        found.append(best[2] if best is not None else None)
    return found


def _note_owner(block: NoteBlock, titles: Sequence[_Title]) -> int | None:
    """The title a note block hangs under or beside (within six title heights)."""

    best: tuple[float, int] | None = None
    for position, title in enumerate(titles):
        tbox = title.box
        if block.bbox[3] > tbox[3] + 2.0 * title.height:
            continue
        gap = box_gap(block.bbox, tbox)
        if gap <= 6.0 * title.height and (best is None or gap < best[0]):
            best = (gap, position)
    return best[1] if best else None


def _nearest_group(
    box: Box | None,
    boxes: Sequence[Box | None],
    *,
    reach: float,
    size: int = 1,
    sizes: Sequence[int] | None = None,
    frames: Sequence[Box | None] | None = None,
    tol: float = 0.0,
    members: Sequence[Sequence[Box]] | None = None,
    walls: Sequence[Box] = (),
) -> int | None:
    """The nearest group within ``reach`` and not behind a partition line; with ``sizes``, only groups of at
    least ``size`` members; with ``frames``, a framed group (a table) only for a box inside its frame.

    Groups at the same distance (a box inside several groups' extents) go by the nearest of their
    ``members``, then by the larger group.
    """

    if box is None:
        return None
    near: list[tuple[float, int]] = []
    for position, other in enumerate(boxes):
        if other is None or (sizes is not None and sizes[position] < size) or not _may_join(box, frames, position, tol):
            continue
        if _separated(box, other, walls):
            continue
        gap = box_gap(box, other)
        if gap <= reach:
            near.append((gap, position))
    if not near:
        return None
    closest = min(gap for gap, _ in near)
    tied = [position for gap, position in near if gap <= closest + 1e-9]
    if len(tied) == 1:
        return tied[0]

    def rank(position: int) -> tuple[float, int, int]:
        parts = members[position] if members is not None and position < len(members) else ()
        nearest = min((box_gap(box, part) for part in parts), default=math.inf)
        count = sizes[position] if sizes is not None else len(parts)
        return (nearest, -count, position)

    return min(tied, key=rank)


def _cluster_untitled(sheet: Sheet, groups: Sequence[list[int]], *, link: float) -> list[list[int]]:
    if not groups:
        return []
    boxes = [box_union(sheet.entities[index].bbox for index in group) for group in groups]
    parent = list(range(len(groups)))

    def find(item: int) -> int:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    for a in range(len(groups)):
        for b in range(a + 1, len(groups)):
            if boxes[a] is not None and boxes[b] is not None and box_gap(boxes[a], boxes[b]) <= link:
                parent[find(b)] = find(a)
    merged: dict[int, list[int]] = {}
    for position, group in enumerate(groups):
        merged.setdefault(find(position), []).extend(group)
    return list(merged.values())


def _reading_order(
    sheet: Sheet,
    drafts: Sequence[tuple[ViewTitle | None, list[int], tuple[NoteBlock, ...], tuple[str, ...]]],
) -> list[tuple[ViewTitle | None, list[int], tuple[NoteBlock, ...], tuple[str, ...]]]:
    boxes: list[Box] = []
    for title, members, _, _ in drafts:
        parts = [sheet.entities[index].bbox for index in members] + ([title.bbox] if title is not None else [])
        boxes.append(box_union(parts) or (0.0, 0.0, 0.0, 0.0))
    order = sorted(range(len(drafts)), key=lambda position: (-boxes[position][3], boxes[position][0]))
    rows: list[tuple[float, float, list[int]]] = []
    for position in order:
        low, high = boxes[position][1], boxes[position][3]
        for row_index, (row_low, row_high, members) in enumerate(rows):
            overlap = min(high, row_high) - max(low, row_low)
            if overlap >= 0.3 * min(high - low, row_high - row_low):
                members.append(position)
                rows[row_index] = (min(low, row_low), max(high, row_high), members)
                break
        else:
            rows.append((low, high, [position]))
    result = []
    for _, _, members in rows:
        for position in sorted(members, key=lambda item: boxes[item][0]):
            result.append(drafts[position])
    return result


def _assign_keys(views: Sequence[SubView]) -> list[SubView]:
    main = [view for view in views if view.kind in {"plan", "schedule"}]
    if any(view.view_type != "table" for view in main):
        main = [view for view in main if view.view_type != "table"]
    keyed: list[SubView] = []
    seen: dict[str, int] = {}
    for view in views:
        if len(main) == 1 and view is main[0]:
            key = "primary"
        elif view.title is not None:
            key = re.sub(r"\s+", "", view.title.text) or f"view{view.index}"
        else:
            key = "untitled"
        count = seen.get(key, 0) + 1
        seen[key] = count
        keyed.append(replace(view, key=key if count == 1 else f"{key}#{count}"))
    return keyed


def _classify(title: ViewTitle | None) -> tuple[str, str | None]:
    if title is None:
        return "untitled", None
    text = title.text
    if title.level_range is not None and title.level_range.raw:
        folded_raw = title.level_range.raw.replace("（", "(").replace("）", ")")
        text = text.replace(folded_raw, "")
    for pattern, view_type, kind in VIEW_TYPE_RULES:
        if pattern.search(text):
            return kind, view_type
    return "detail", None


def _make_view(
    sheet: Sheet,
    position: int,
    title: ViewTitle | None,
    entities: Sequence[Entity],
    notes: Sequence[NoteBlock],
    shared_notes: tuple[NoteBlock, ...],
    basis: tuple[str, ...],
    unit: float,
) -> SubView:
    kind, view_type = _classify(title)
    ordered = tuple(sorted(entities, key=lambda entity: entity.index))
    box = box_union(entity.bbox for entity in ordered) or (title.bbox if title else (0.0, 0.0, 0.0, 0.0))
    return SubView(
        key=f"view{position}",
        index=position,
        kind=kind,
        view_type=view_type,
        title=title,
        bbox=box,
        entities=ordered,
        axes=_view_axes(ordered, sheet.paper_scale),
        notes=tuple(notes),
        shared_notes=shared_notes,
        basis=basis,
        sheet=sheet,
        members=frozenset(entity.index for entity in ordered),
    )


# --------------------------------------------------------------------------- axes


def _view_axes(entities: Sequence[Entity], paper_scale: float) -> tuple[Axis, ...]:
    tol = 0.05 * paper_scale
    lines: dict[str, list[tuple[float, float, float, str]]] = {"vertical": [], "horizontal": []}
    leaders: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for entity in entities:
        if entity.kind not in {"segment", "polyline"}:
            continue
        for start, end in entity.segments():
            dx, dy = end[0] - start[0], end[1] - start[1]
            length = math.hypot(dx, dy)
            if length <= 1e-9:
                continue
            if entity.role in {"axis", "axis_annotation"} or entity.layer.upper().startswith("AXIS"):
                leaders.append((start, end))
            if entity.role != "axis":
                continue
            if abs(dx) <= 1e-6 * length:
                lines["vertical"].append(((start[0] + end[0]) / 2.0, min(start[1], end[1]), max(start[1], end[1]), entity.handle))
            elif abs(dy) <= 1e-6 * length:
                lines["horizontal"].append(((start[1] + end[1]) / 2.0, min(start[0], end[0]), max(start[0], end[0]), entity.handle))
    merged = {orientation: _merge_lines(items, tol) for orientation, items in lines.items()}
    bubbles = _bubbles(entities)
    labelled: dict[tuple[str, str], list[tuple[float, tuple[str, ...], tuple[str, ...], tuple[float, float]]]] = {}
    for cx, cy, radius, label, label_handles, circle_handle in bubbles:
        orientation = _bubble_orientation(cx, cy, radius, label, merged, leaders)
        coord = cx if orientation == "vertical" else cy
        along = cy if orientation == "vertical" else cx
        labelled.setdefault((orientation, label), []).append((coord, label_handles, (circle_handle,), (along, along)))
    axes: list[Axis] = []
    claimed: dict[str, set[int]] = {"vertical": set(), "horizontal": set()}
    for (orientation, label), hits in labelled.items():
        hits.sort(key=lambda item: item[0])
        clusters: list[list[tuple[float, tuple[str, ...], tuple[str, ...], tuple[float, float]]]] = []
        for hit in hits:
            if clusters and abs(hit[0] - clusters[-1][-1][0]) <= max(tol, 0.25 * paper_scale):
                clusters[-1].append(hit)
            else:
                clusters.append([hit])
        for cluster in clusters:
            coord = statistics.fmean(item[0] for item in cluster)
            line_handles: list[str] = []
            low = min(item[3][0] for item in cluster)
            high = max(item[3][1] for item in cluster)
            for position, (line_coord, start, end, handles) in enumerate(merged[orientation]):
                if abs(line_coord - coord) <= max(tol, 0.25 * paper_scale):
                    claimed[orientation].add(position)
                    line_handles.extend(handles)
                    low, high = min(low, start), max(high, end)
            axes.append(Axis(
                label=label,
                orientation=orientation,
                coord=coord,
                extent=(low, high),
                line_handles=tuple(dict.fromkeys(line_handles)),
                label_handles=tuple(dict.fromkeys(h for item in cluster for h in item[1])),
                bubble_handles=tuple(dict.fromkeys(h for item in cluster for h in item[2])),
            ))
    lined = {(axis.orientation, axis.label) for axis in axes if axis.line_handles}
    axes = [axis for axis in axes if axis.line_handles or (axis.orientation, axis.label) not in lined]
    for orientation, items in merged.items():
        for position, (coord, start, end, handles) in enumerate(items):
            if position in claimed[orientation]:
                continue
            axes.append(Axis(
                label=None,
                orientation=orientation,
                coord=coord,
                extent=(start, end),
                line_handles=tuple(handles),
                label_handles=(),
                bubble_handles=(),
                flags=("unlabeled", "stub") if end - start < AXIS_STUB_PAPER_MM * paper_scale else ("unlabeled",),
            ))
    counts: dict[tuple[str, str], int] = {}
    for axis in axes:
        if axis.label:
            counts[(axis.orientation, axis.label)] = counts.get((axis.orientation, axis.label), 0) + 1
    result = [
        replace(axis, flags=(*axis.flags, "duplicate_label"))
        if axis.label and counts[(axis.orientation, axis.label)] > 1
        else axis
        for axis in axes
    ]
    result.sort(key=lambda axis: (axis.orientation != "vertical", axis.coord))
    return tuple(result)


def _merge_lines(
    items: Sequence[tuple[float, float, float, str]],
    tol: float,
) -> list[tuple[float, float, float, tuple[str, ...]]]:
    merged: list[tuple[float, float, float, tuple[str, ...]]] = []
    for coord, start, end, handle in sorted(items):
        if merged and abs(coord - merged[-1][0]) <= tol:
            last = merged[-1]
            merged[-1] = (last[0], min(last[1], start), max(last[2], end), (*last[3], handle))
        else:
            merged.append((coord, start, end, (handle,)))
    return [(coord, start, end, tuple(dict.fromkeys(handles))) for coord, start, end, handles in merged]


def _bubbles(entities: Sequence[Entity]) -> list[tuple[float, float, float, str, tuple[str, ...], str]]:
    """Axis bubbles: a circle with a short axis label centred inside it."""

    circles = [entity for entity in entities if entity.kind == "circle" and entity.radius and entity.points]
    texts = [entity for entity in entities if entity.text is not None and AXIS_LABEL_RE.match(entity.text.value)]
    if not circles or not texts:
        return []
    index = GridIndex([entity.text.center + entity.text.center for entity in texts])
    found: list[tuple[float, float, float, str, tuple[str, ...], str]] = []
    for circle in circles:
        (cx, cy), radius = circle.points[0], float(circle.radius)
        best: tuple[float, Entity] | None = None
        for position in index.query((cx, cy, cx, cy), 0.6 * radius):
            text = texts[position]
            distance = math.hypot(text.text.center[0] - cx, text.text.center[1] - cy)
            if distance <= 0.6 * radius and text.text.height <= 1.6 * radius:
                if best is None or distance < best[0]:
                    best = (distance, text)
        if best is not None:
            text = best[1]
            found.append((cx, cy, radius, text.text.value, (text.owner_handle if text.nested else text.handle,),
                          circle.owner_handle if circle.nested else circle.handle))
    return found


def _bubble_orientation(
    cx: float,
    cy: float,
    radius: float,
    label: str,
    merged: dict[str, list[tuple[float, float, float, tuple[str, ...]]]],
    leaders: Sequence[tuple[tuple[float, float], tuple[float, float]]],
) -> str:
    """From a leader leaving the bubble radially, else a collinear axis line, else the label convention."""

    votes = {"vertical": 0.0, "horizontal": 0.0}
    for start, end in leaders:
        for near, far in ((start, end), (end, start)):
            distance = math.hypot(near[0] - cx, near[1] - cy)
            if abs(distance - radius) > 0.3 * radius:
                continue
            if abs(near[0] - cx) <= 0.1 * radius and abs(far[0] - cx) <= 0.1 * radius:
                votes["vertical"] += 1.0
            elif abs(near[1] - cy) <= 0.1 * radius and abs(far[1] - cy) <= 0.1 * radius:
                votes["horizontal"] += 1.0
    if votes["vertical"] != votes["horizontal"]:
        return "vertical" if votes["vertical"] > votes["horizontal"] else "horizontal"
    for orientation, coord, along in (("vertical", cx, cy), ("horizontal", cy, cx)):
        for line_coord, start, end, _ in merged[orientation]:
            if abs(line_coord - coord) <= 0.1 * radius and start - 30.0 * radius <= along <= end + 30.0 * radius:
                votes[orientation] += 1.0
    if votes["vertical"] != votes["horizontal"]:
        return "vertical" if votes["vertical"] > votes["horizontal"] else "horizontal"
    return "vertical" if label[:1].isdigit() else "horizontal"


# --------------------------------------------------------------------------- notes


def _note_blocks(texts: Sequence[Entity], unit: float, title_members: Sequence[set[str]]) -> tuple[NoteBlock, ...]:
    """Header-led (``注:``), section-led (``(二)设计依据``, ``八.``) or numbered text stacks, lines in reading order,
    continuation lines joined. A section heading always starts a block of its own; a heading line with nothing
    under it is no block, like a lone numbered line."""

    excluded = set().union(*title_members) if title_members else set()
    lines = [
        entity for entity in texts
        if entity.text is not None and not entity.nested and entity.handle not in excluded and _upright(entity)
        and 0.7 * unit <= entity.text.height <= 3.0 * unit
    ]
    if not lines:
        return ()
    index = GridIndex([entity.text.box for entity in lines])
    parent = list(range(len(lines)))

    def find(item: int) -> int:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    for position, entity in enumerate(lines):
        info = entity.text
        for other in index.query(info.box, 1.8 * info.height):
            if other <= position:
                continue
            peer = lines[other].text
            if abs(peer.height - info.height) > 0.25 * max(peer.height, info.height):
                continue
            vertical_gap = max(peer.box[1] - info.box[3], info.box[1] - peer.box[3], 0.0)
            left_offset = abs(peer.box[0] - info.box[0])
            if vertical_gap <= 1.2 * info.height and left_offset <= 4.0 * info.height:
                parent[find(other)] = find(position)
    groups: dict[int, list[Entity]] = {}
    for position, entity in enumerate(lines):
        groups.setdefault(find(position), []).append(entity)
    sections = [part for members in groups.values() for part in _section_parts(members)]
    stacks = [(members, _note_block(members)) for members in _join_numbered_runs(sections)]
    kept = [list(members) for members, block in stacks if block is not None]
    for members, block in stacks:
        if block is not None:
            continue
        for entity in members:
            target = _row_continuation(entity, kept)
            if target is not None:
                kept[target].append(entity)
    blocks = [block for block in map(_note_block, kept) if block is not None]
    blocks.sort(key=lambda block: (-block.bbox[3], block.bbox[0]))
    return tuple(blocks)


def _row_continuation(entity: Entity, stacks: Sequence[Sequence[Entity]]) -> int | None:
    """The stack whose line a leftover phrase continues on the same row (``…厚度为600mm,`` then
    ``筏板配筋见平面图``): same layer and height, a gap under three heights, inside the stack's width."""

    info = entity.text
    value = info.value.replace("\n", " ")
    if _CJK_RE.search(value) is None or NOTE_ITEM_RE.match(value) or NOTE_HEADER_RE.match(value):
        return None
    if _SECTION_HEAD_RE.match(value):
        return None
    for position, members in enumerate(stacks):
        right_edge = max(member.bbox[2] for member in members)
        for line in members:
            height = line.text.height
            if line.layer != entity.layer or abs(height - info.height) > 0.1 * height:
                continue
            overlap = min(line.bbox[3], entity.bbox[3]) - max(line.bbox[1], entity.bbox[1])
            gap = entity.bbox[0] - line.bbox[2]
            if overlap >= 0.6 * height and -0.5 * height <= gap <= 3.0 * height and entity.bbox[2] <= right_edge + height:
                return position
    return None


def _numbering(members: Sequence[Entity]) -> tuple[int, int, float, float, float, float] | None:
    """(first number, last number, left edge of the first numbered line, height, top, bottom) of a stack."""

    numbered: list[tuple[int, Entity]] = []
    for entity in sorted(members, key=lambda item: -item.text.box[3]):
        value = entity.text.value.replace("\n", " ")
        head = NOTE_HEADER_RE.match(value)
        body = head.group(2) if head is not None else value
        match = NOTE_ITEM_RE.match(body)
        if match is not None:
            numbered.append((int(match.group(1)), entity))
    if not numbered:
        return None
    first = numbered[0][1].text
    return (
        numbered[0][0], numbered[-1][0], first.box[0], first.height,
        max(entity.text.box[3] for entity in members), min(entity.text.box[1] for entity in members),
    )


def _section_parts(members: Sequence[Entity]) -> list[list[Entity]]:
    """A stack cut before each section heading (``(二)设计依据``, ``三、``): a heading starts a block."""

    parts: list[list[Entity]] = []
    for entity in _reading_lines(members):
        if not parts or _SECTION_HEAD_RE.match(entity.text.value):
            parts.append([])
        parts[-1].append(entity)
    return parts


def _until_restart(members: Sequence[Entity], first: int) -> tuple[list[Entity], list[Entity]]:
    """The lines of a stack up to where its numbering (from ``first``) stops counting on, and the rest."""

    ordered = _reading_lines(members)
    expected = first
    for position, entity in enumerate(ordered):
        value = entity.text.value.replace("\n", " ")
        head = NOTE_HEADER_RE.match(value)
        item = NOTE_ITEM_RE.match(head.group(2) if head is not None else value)
        if item is None:
            continue
        if int(item.group(1)) != expected:
            return ordered[:position], ordered[position:]
        expected += 1
    return ordered, []


def _join_numbered_runs(groups: list[list[Entity]]) -> list[list[Entity]]:
    """Join stacks that continue one numbering (items 1-10, then 11 after a gap): numbers aligned, same height,
    the next stack starting within six text heights below. Only a stack that is a note block on its own starts
    a run, a stack led by a section heading never continues one, and a joining stack is cut where its own
    numbering restarts (the rest is a stack of its own). A numeral may be a text of its own (``3).`` beside its
    sentence), so the items need not be phrases."""

    queue = sorted(
        ((stats, group) for group in groups if (stats := _numbering(group)) is not None), key=lambda item: -item[0][4]
    )
    runs: list[list] = []
    joined: set[int] = set()
    tails: list[list[Entity]] = []
    while queue:
        (first, last, left, height, top, bottom), members = queue.pop(0)
        starts = _note_block(members) is not None
        led = _SECTION_HEAD_RE.match(_reading_lines(members)[0].text.value) is not None
        for run in runs:
            run_last, run_left, run_height, run_bottom = run[0], run[1], run[2], run[3]
            if (
                not led
                and run_last + 1 == first
                and abs(run_height - height) <= 0.25 * max(run_height, height)
                and abs(run_left - left) <= height
                and 0.0 <= run_bottom - top <= 6.0 * height
            ):
                head, tail = _until_restart(members, first)
                counted = _numbering(head)
                if counted is None:
                    continue
                if tail:
                    tails.append(tail)
                    if (stats := _numbering(tail)) is not None:
                        queue.append((stats, tail))
                        queue.sort(key=lambda item: -item[0][4])
                run[0], run[3] = counted[1], min(run_bottom, counted[5])
                run[4].extend(head)
                joined.add(id(members))
                break
        else:
            if starts:
                runs.append([last, left, height, bottom, list(members)])
                joined.add(id(members))
    return [run[4] for run in runs] + [group for group in [*groups, *tails] if id(group) not in joined]


def _reading_lines(members: Sequence[Entity]) -> list[Entity]:
    """Top to bottom; lines whose tops lie within half a text height of a row's first line share it, left to right."""

    height = statistics.median(member.text.height for member in members)
    rows: list[list[Entity]] = []
    for entity in sorted(members, key=lambda item: -item.text.box[3]):
        if rows and rows[-1][0].text.box[3] - entity.text.box[3] <= 0.5 * height:
            rows[-1].append(entity)
        else:
            rows.append([entity])
    return [entity for row in rows for entity in sorted(row, key=lambda item: item.text.box[0])]


def _note_block(members: Sequence[Entity]) -> NoteBlock | None:
    ordered = _reading_lines(members)
    sectioned = bool(ordered) and _SECTION_HEAD_RE.match(ordered[0].text.value) is not None
    header: str | None = None
    header_handle: str | None = None
    numbered = 0
    note_lines: list[NoteLine] = []
    items: list[tuple[str | None, list[str], list[str]]] = []
    for entity in ordered:
        value = entity.text.value.replace("\n", " ")
        head = NOTE_HEADER_RE.match(value)
        item = NOTE_ITEM_RE.match(value)
        number: str | None = None
        if head is not None and header is None and not item:
            header, header_handle = head.group(1), entity.handle
            rest = head.group(2).strip()
            item = NOTE_ITEM_RE.match(rest) if rest else None
            if rest:
                number = item.group(1) if item else None
                items.append((number, [rest[item.end():] if item else rest], [entity.handle]))
                numbered += 1 if item else 0
        elif item is not None:
            number = item.group(1)
            numbered += 1
            items.append((number, [value[item.end():]], [entity.handle]))
        elif items:
            items[-1][1].append(value)
            items[-1][2].append(entity.handle)
            number = items[-1][0]
        else:
            items.append((None, [value], [entity.handle]))
        note_lines.append(NoteLine(text=value, raw=entity.text.raw, handle=entity.handle, bbox=entity.bbox, item=number))
    if header is None and numbered < 2 and not (sectioned and len(ordered) > 1):
        return None
    return NoteBlock(
        header=header,
        header_handle=header_handle,
        lines=tuple(note_lines),
        items=tuple(NoteItem(number=number, text="".join(parts), handles=tuple(handles)) for number, parts, handles in items),
        bbox=box_union(entity.bbox for entity in ordered),
        handles=tuple(entity.handle for entity in ordered),
    )


__all__ = [
    "AXIS_LABEL_RE",
    "AXIS_STUB_PAPER_MM",
    "Axis",
    "NOTE_HEADER_RE",
    "NOTE_ITEM_RE",
    "NoteBlock",
    "NoteItem",
    "NoteLine",
    "OffView",
    "SheetSplit",
    "SubView",
    "VIEW_TYPE_RULES",
    "ViewTitle",
    "split_sheet",
    "split_subviews",
]
