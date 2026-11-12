"""Resolve review evidence to sheet boxes: CAD handles via presenter-view, fact refs via Ground.

Boxes are raw DWG world coordinates (y up), the frame of presenter-view entity
bboxes and of the desktop hit index. Coordinates never come from the model:
callers pass a drawing id plus handles, Ground fact refs or Ledger object refs
and get boxes back. Only presenter-view entities, drawing-side Ground facts of
the approved deterministic extractors and building-model geometry (through its
CAD handles) contribute coordinates; plan, reference and model-written records
never do.
"""

from __future__ import annotations

import json
import math
import re
import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

from cdm_ir.evidence.linetype_resolve import raw_handle_key


Box = tuple[float, float, float, float]

BOX_DECIMALS = 4
FOCUS_PADDING_RATIO = 0.25
FOCUS_MIN_SIDE_RATIO = 0.04
SHEET_CACHE_LIMIT = 40
# Real legacy candidate boxes reach 37.7 % of the frame; single entities above
# half the frame are frame borders and sheet-spanning lines.
MAX_BOX_FRAME_RATIO = 0.5
# Handle boxes of one component closer than this share of the frame's shorter
# side merge into one box.
CLUSTER_GAP_RATIO = 0.01
MAX_BOXES_PER_EVIDENCE = 36
MAX_REF_CHARS = 200
OBJECT_REVISION_CACHE_LIMIT = 8
LABEL_MARK_MAX = 16
_FORMAL_NUMBER = re.compile(r"^\s*0*(\d+)\s*/\s*0*(\d+)\s*$")
_REVISION_SUFFIX = re.compile(r"@\d+$")
_DRAWING_REF_PREFIX = "drawing:"
_CAD_ENTITY_PREFIX = "cad-entity:"

_SHEET_CACHE: OrderedDict[tuple[str, str], tuple[tuple[int, int], "SheetBoxes"]] = OrderedDict()
_CATALOG_CACHE: dict[str, tuple[tuple[int, ...], dict[str, "DrawingInfo"]]] = {}
_HANDLE_MAP_CACHE: dict[str, tuple[tuple[Any, ...], Mapping[str, tuple[str, ...]]]] = {}
_OBJECT_REVISIONS: OrderedDict[int, tuple[Any, Mapping[str, Any]]] = OrderedDict()
_CACHE_LOCK = threading.Lock()

UNKNOWN_DRAWING = "unknown_drawing"
HANDLE_NOT_ON_DRAWING = "handle_not_on_drawing"
HANDLE_AMBIGUOUS = "handle_ambiguous_on_drawing"
FACT_NOT_FOUND = "fact_not_found"
FACT_REF_WITHOUT_REVISION = "fact_ref_without_revision"
FACT_NOT_DRAWING_EVIDENCE = "fact_not_drawing_evidence"
FACT_WITHDRAWN = "fact_withdrawn"
FACT_NOT_ON_DRAWING = "fact_not_on_drawing"
NO_BOX_ON_DRAWING = "no_box_on_drawing"
BOX_TOO_LARGE = "box_too_large"
LEDGER_UNAVAILABLE = "ledger_unavailable"
OBJECT_NOT_FOUND = "object_not_found"
OBJECT_WITHOUT_GEOMETRY = "object_without_geometry"
OBJECT_NOT_ON_DRAWING = "object_not_on_drawing"
GEOMETRY_NOT_ON_SHEET = "geometry_not_sheet_coordinates"
REF_TOO_LONG = "ref_too_long"
FACT_KIND_NOT_BOXED = "fact_kind_not_boxed"
FACT_SUPERSEDED = "fact_superseded"
REF_OVER_LIST_CAP = "ref_over_list_cap"

UNRESOLVED_REASON_LABELS: Mapping[str, str] = MappingProxyType({
    UNKNOWN_DRAWING: "图纸不存在",
    HANDLE_NOT_ON_DRAWING: "handle 不在该图上",
    HANDLE_AMBIGUOUS: "handle 在该图上有多处（块内图元），位置不唯一",
    FACT_NOT_FOUND: "图纸事实里没有该事实",
    FACT_REF_WITHOUT_REVISION: "fact_ref 缺少 @修订号（应抄 preview.fact_ref）",
    FACT_NOT_DRAWING_EVIDENCE: "不是已批准的图纸提取工具写的事实（如方案、资料、推断或审查记录），不能画框",
    FACT_KIND_NOT_BOXED: "这类图纸事实不画框（如整套轴网），请改引用具体轴线、构件或它们的 handle",
    FACT_WITHDRAWN: "事实已撤回",
    FACT_SUPERSEDED: "事实已有新修订，位置变了或已不能画框，请核对后改引用 current_ref",
    FACT_NOT_ON_DRAWING: "事实不在该图上",
    NO_BOX_ON_DRAWING: "在该图上没有可画的框",
    BOX_TOO_LARGE: "框超过图框面积一半，不能指认位置",
    LEDGER_UNAVAILABLE: "Ledger 对象视图不可用",
    OBJECT_NOT_FOUND: "Ledger 中没有该对象",
    OBJECT_WITHOUT_GEOMETRY: "对象没有几何事实",
    OBJECT_NOT_ON_DRAWING: "对象不在该图上",
    GEOMETRY_NOT_ON_SHEET: "对象几何不在图面坐标且没有 CAD handle，不画框",
    REF_TOO_LONG: f"引用超过 {MAX_REF_CHARS} 字符",
    REF_OVER_LIST_CAP: "超出该列表的解析个数上限，未解析",
})

# A value the column / slab extractors took from other drawings for a member
# (docs/cross-sheet-completion-design.md §5.3). It is drawn only where its
# statements are (occurrences[]), never on the member's own drawing.
CROSS_SHEET_VALUE_KIND = "cross_sheet_value"
CROSS_SHEET_VALUE_LABEL = "跨图取值"
# Drawing-side facts with sheet coordinates (declared boxes, occurrences, a
# source handle). The two extra candidate names are accepted while extractors
# converge on structure_extraction_candidate (see
# review_tools.DRAWING_CANDIDATE_FACT_KINDS).
DRAWING_FACT_KINDS = frozenset({
    "structure_extraction_candidate",
    "structure_fact_candidate",
    "structure_review_candidate",
    "column_instance",
    "schedule_row",
    "slab_field",
    "slab_panel",
    "slab_instance",
    CROSS_SHEET_VALUE_KIND,
})
# Component facts of the column / slab extractors. One that its extractor places on several
# drawings through occurrences[] (a numbered slab on its plan and its reinforcement drawing;
# a cross-sheet value on every drawing whose statement it lists) is boxed by
# review.findings.record on each of them once it is cited on one; a fact written per drawing
# (each plan's column instance) has no other drawing. Drawing notes, schedule rows and handle
# facts are never spread.
CROSS_DRAWING_FACT_KINDS = frozenset({"column_instance", "slab_instance", "slab_panel", CROSS_SHEET_VALUE_KIND})
# ground_fact hits of ui.selection.resolve: placed only through the CAD handles
# they name on their own drawing, never through the bbox they carry (axis
# envelopes span the sheet). axis_grid is a whole-grid summary and is not boxed.
HANDLE_FACT_KINDS = frozenset({
    "axis_source",
    "axis_member",
    "annotation_group",
    "pingfa_mark",
    "index_link",
})
# Geometry in non-sheet coordinates: placed only through its CAD handles.
SHEET_GEOMETRY_FACT_KINDS = frozenset({"cad_geometry_profile"})
BOX_FACT_ORIGINS = frozenset({"deterministic", "parser"})
# Deterministic writers of drawing-side facts. A writer's facts draw only while
# it is also an approved Ground writer (catalog.APPROVED_GROUND_WRITERS).
DRAWING_SIDE_WRITERS = frozenset({
    "extract.annotation_object_end",
    "extract.axis_grid",
    "extract.column_extractor",
    "extract.column_schedule_table",
    "extract.door_window_schedule_extractor",
    "extract.pingfa_beam_mark",
    "extract.region_extractor",
    "extract.section_index_reconcile",
    "extract.sheet_census",
    "extract.slab_extractor",
    "extract.storey_elevation_system",
    "extract.structure_specialist_ground",
    "extract.title_block_extractor",
})
SHEET_GEOMETRY_WRITERS = frozenset({"building-model-importer"})

_KIND_LABELS: Mapping[str, str] = MappingProxyType({
    "structure_extraction_candidate": "图纸说明",
    "structure_fact_candidate": "图纸说明",
    "structure_review_candidate": "图纸说明",
    "column_instance": "柱",
    "schedule_row": "柱表行",
    "slab_field": "板说明",
    "slab_panel": "板区格",
    "slab_instance": "板",
    CROSS_SHEET_VALUE_KIND: CROSS_SHEET_VALUE_LABEL,
    "cad_geometry_profile": "构件",
    "axis_source": "轴线",
    "axis_member": "轴线",
    "annotation_group": "标注",
    "pingfa_mark": "平法标注",
    "index_link": "索引符号",
})
_SCHEDULE_LABELS: Mapping[str, str] = MappingProxyType({
    "column_schedule_row": "柱表",
    "door_window_schedule_row": "门窗表",
})
# Where a kind keeps the text that tells two of its facts apart.
_MARK_FIELDS: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "axis_source": ("label",),
    "axis_member": ("label",),
    "annotation_group": ("value",),
    "pingfa_mark": ("mark", "source_text"),
    CROSS_SHEET_VALUE_KIND: ("label",),
})
# Chinese names of the candidate properties seen in drawing notes; a fact
# without a mark is labelled by its property.
_PROPERTY_LABELS: Mapping[str, str] = MappingProxyType({
    "basic_snow_pressure": "基本雪压",
    "basic_wind_pressure": "基本风压",
    "concrete_admixture": "混凝土外加剂",
    "construction_joint_presence": "施工缝",
    "design_earthquake_group": "设计地震分组",
    "detail_reference": "详图索引",
    "durability.concrete_cover": "保护层厚度",
    "durability.impermeability_grade": "抗渗等级",
    "embedded_item_type": "预埋件",
    "floor_live_load": "楼面活荷载",
    "foundation_dimensions": "基础尺寸",
    "foundation_elevation": "基础标高",
    "foundation_height": "基础高度",
    "foundation_reinforcement_count": "基础钢筋根数",
    "foundation_reinforcement_spacing": "基础钢筋间距",
    "foundation_type": "基础形式",
    "material.concrete.grade": "混凝土强度等级",
    "material.concrete_type": "混凝土类别",
    "material.reinforcement_grade": "钢筋牌号",
    "material.structural_steel_grade": "钢材牌号",
    "opening_edge_reinforcement": "洞边加筋",
    "opening_presence": "洞口",
    "plate_thickness": "板厚",
    "post_cast_strip_earliest_closure_time": "后浇带封闭时间",
    "post_cast_strip_type": "后浇带做法",
    "quantity": "数量",
    "reinforcement.anchorage": "钢筋锚固",
    "reinforcement.connection.method": "钢筋连接方式",
    "reinforcement.lap": "钢筋搭接",
    "reinforcement.longitudinal": "纵筋",
    "reinforcement.splice_percentage": "钢筋接头百分率",
    "reinforcement.stirrup": "箍筋",
    "roof_live_load": "屋面活荷载",
    "seismic.detailing": "抗震构造",
    "seismic.grade": "抗震等级",
    "seismic_fortification_category": "抗震设防类别",
    "seismic_fortification_intensity": "抗震设防烈度",
    "seismic_grade": "抗震等级",
    "site_category": "场地类别",
})
_OBJECT_TYPE_LABELS: Mapping[str, str] = MappingProxyType({
    "BeamInstance": "梁",
    "BeamDesignSegment": "梁段",
    "BeamType": "梁类型",
    "ColumnInstance": "柱",
    "SlabInstance": "板",
    "WallInstance": "墙",
})
# Reasons for a component that is on the drawing but cannot be boxed, worst first.
_ON_DRAWING_FAILURES = (BOX_TOO_LARGE, HANDLE_AMBIGUOUS, NO_BOX_ON_DRAWING)


@dataclass(frozen=True, slots=True)
class SheetBoxes:
    """Per-handle boxes of one sheet; a handle drawn in several block occurrences is ``ambiguous``.

    ``frame_bbox`` is the sheet frame, else its view box, else the extent of its entities.
    """

    drawing_id: str
    frame_bbox: Box | None
    handle_boxes: Mapping[str, Box]
    ambiguous_handles: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class HandleResolution:
    drawing_id: str
    frame_bbox: Box | None
    sheet_found: bool
    boxes: Mapping[str, Box]
    unresolved: tuple[str, ...]
    ambiguous: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FactOccurrence:
    """Where a component fact appears on one drawing (``value.occurrences[]``)."""

    drawing_id: str
    boxes: tuple[Box, ...] = ()
    handles: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FactBox:
    """What a Ground fact offers for drawing a box; ``refusal`` set when it may not draw one.

    ``handles`` are the building-model geometry's CAD handles or, for
    ``HANDLE_FACT_KINDS`` and ``schedule_row``, the handles the fact names on
    its own drawing. ``current_ref`` names the newer revision of a
    ``fact_superseded`` fact.
    """

    fact_ref: str
    drawing_id: str
    drawing_title: str
    handle: str
    box: Box | None
    display_box: Box | None = None
    occurrences: tuple[FactOccurrence, ...] = ()
    handles: tuple[str, ...] = ()
    kind: str = ""
    label: str = ""
    refusal: str = ""
    current_ref: str = ""

    @property
    def drawings(self) -> tuple[str, ...]:
        """Drawings the fact can be cited under: its own drawing first, then its occurrences."""

        seen: dict[str, str] = {}
        for drawing in (self.drawing_id, *(item.drawing_id for item in self.occurrences)):
            if drawing and drawing.upper() not in seen:
                seen[drawing.upper()] = drawing
        return tuple(seen.values())

    def occurrence_on(self, drawing_id: str) -> FactOccurrence | None:
        key = str(drawing_id or "").strip().upper()
        for item in self.occurrences:
            if item.drawing_id.upper() == key:
                return item
        return None


@dataclass(frozen=True, slots=True)
class UnresolvedRef:
    """A cited handle / fact ref / object ref that gave no box, with the reason code."""

    ref: str
    reason: str
    drawings: tuple[str, ...] = ()
    current_ref: str = ""

    def as_dict(self) -> dict[str, Any]:
        row: dict[str, Any] = {"ref": self.ref, "reason": self.reason}
        if self.drawings:
            row["drawings"] = list(self.drawings)
        if self.current_ref:
            row["current_ref"] = self.current_ref
        return row


@dataclass(frozen=True, slots=True)
class Component:
    """A cited fact or object that was boxed, with a label taken from the fact (never model text)."""

    ref: str
    label: str

    def as_dict(self) -> dict[str, str]:
        return {"ref": self.ref, "label": self.label}


@dataclass(frozen=True, slots=True)
class EvidenceBoxes:
    """One evidence item resolved on one drawing; ``boxes`` empty means drop the item.

    ``dropped_boxes`` counts boxes left out above ``MAX_BOXES_PER_EVIDENCE``.
    """

    drawing_id: str
    frame_bbox: Box | None
    handles: tuple[str, ...]
    fact_refs: tuple[str, ...]
    object_refs: tuple[str, ...]
    boxes: tuple[Box, ...]
    unresolved: tuple[UnresolvedRef, ...]
    components: tuple[Component, ...] = ()
    dropped_boxes: int = 0


@dataclass(frozen=True, slots=True)
class ObjectGeometry:
    """Ground geometry fact refs bound to a Ledger object, or why there are none."""

    object_ref: str
    fact_refs: tuple[str, ...] = ()
    reason: str = ""


@dataclass(frozen=True, slots=True)
class DrawingInfo:
    drawing_id: str
    title: str = ""
    number: str = ""
    aliases: tuple[str, ...] = field(default=())


def split_handle_ref(raw: Any) -> tuple[str, str]:
    """(drawing named by a ``cad-entity:<d>:<h>`` ref or "", canonical handle).

    A block-nested path (``1F/6CBC7``) gives its leaf handle, the one the
    presenter-view sheet lists.
    """

    if isinstance(raw, str):
        text = raw.strip()
        if text.casefold().startswith(_CAD_ENTITY_PREFIX):
            drawing, _sep, handle = text[len(_CAD_ENTITY_PREFIX):].rpartition(":")
            return drawing.strip(), raw_handle_key(handle.rsplit("/", 1)[-1])
        return "", raw_handle_key(text.rsplit("/", 1)[-1])
    return "", raw_handle_key(raw)


def normalize_handle(raw: Any) -> str:
    """Canonical CAD handle (upper hex, no leading zeros); ``cad-entity:<d>:<h>`` accepted."""

    return split_handle_ref(raw)[1]


def looks_like_fact_ref(value: Any) -> bool:
    """The Ground ref shape the tool closure checks (``cdm_ir.harness.runtime.is_fact_ref``)."""

    text = str(value or "").strip()
    if text.startswith(("ground:", "derivation:")):
        return True
    return text.startswith("ground.") and ":" in text


def coerce_box(raw: Any) -> Box | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    if any(isinstance(item, bool) for item in raw):
        return None
    try:
        x0, y0, x1, y1 = (float(item) for item in raw)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (x0, y0, x1, y1)):
        return None
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def union_boxes(boxes: Iterable[Any]) -> Box | None:
    found: Box | None = None
    for raw in boxes:
        box = coerce_box(raw)
        if box is None:
            continue
        if found is None:
            found = box
        else:
            found = (
                min(found[0], box[0]), min(found[1], box[1]),
                max(found[2], box[2]), max(found[3], box[3]),
            )
    return found


def clamp_box(box: Box, frame: Box | None) -> Box | None:
    """Intersect with the sheet frame; None outside it, touching only its edge, or without a frame.

    A line or point (zero width or height) inside the frame is kept: the
    renderer pads such marks to a visible size.
    """

    if frame is None:
        return None
    x0, y0 = max(box[0], frame[0]), max(box[1], frame[1])
    x1, y1 = min(box[2], frame[2]), min(box[3], frame[3])
    if x0 > x1 or y0 > y1:
        return None
    if (x0 == x1 and box[0] < box[2]) or (y0 == y1 and box[1] < box[3]):
        return None
    return (x0, y0, x1, y1)


def box_too_large(box: Box, frame: Box | None) -> bool:
    """More than ``MAX_BOX_FRAME_RATIO`` of the frame area; never true without a frame."""

    if frame is None:
        return False
    frame_area = (frame[2] - frame[0]) * (frame[3] - frame[1])
    if frame_area <= 0:
        return False
    return (box[2] - box[0]) * (box[3] - box[1]) > MAX_BOX_FRAME_RATIO * frame_area


def cluster_boxes(boxes: Iterable[Box], gap: float = 0.0) -> list[Box]:
    """Merge boxes that overlap or lie within ``gap`` of each other, in first-seen order."""

    clusters = [list(box) for box in boxes]
    merged = True
    while merged and len(clusters) > 1:
        merged = False
        out: list[list[float]] = []
        for box in clusters:
            for other in out:
                if (
                    box[0] <= other[2] + gap and other[0] <= box[2] + gap
                    and box[1] <= other[3] + gap and other[1] <= box[3] + gap
                ):
                    other[0], other[1] = min(other[0], box[0]), min(other[1], box[1])
                    other[2], other[3] = max(other[2], box[2]), max(other[3], box[3])
                    merged = True
                    break
            else:
                out.append(box)
        clusters = out
    return [(box[0], box[1], box[2], box[3]) for box in clusters]


def box_list(box: Box) -> list[float]:
    return [round(float(value), BOX_DECIMALS) for value in box]


def focus_bbox(
    boxes: Iterable[Any],
    frame: Box | None,
    *,
    padding: float = FOCUS_PADDING_RATIO,
    min_side_ratio: float = FOCUS_MIN_SIDE_RATIO,
) -> list[float] | None:
    """Union of ``boxes`` padded on every side, at least a minimum size, kept inside the frame."""

    union = union_boxes(boxes)
    if union is None:
        return None
    x0, y0, x1, y1 = union
    width = (x1 - x0) * (1.0 + 2.0 * padding)
    height = (y1 - y0) * (1.0 + 2.0 * padding)
    if frame is not None:
        min_side = min(frame[2] - frame[0], frame[3] - frame[1]) * min_side_ratio
    else:
        min_side = max(x1 - x0, y1 - y0, 1.0) * min_side_ratio
    width = max(width, min_side)
    height = max(height, min_side)
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    left, right = cx - width / 2.0, cx + width / 2.0
    bottom, top = cy - height / 2.0, cy + height / 2.0
    if frame is not None:
        left, right = _fit_span(left, right, frame[0], frame[2])
        bottom, top = _fit_span(bottom, top, frame[1], frame[3])
    return box_list((left, bottom, right, top))


def _fit_span(low: float, high: float, lower: float, upper: float) -> tuple[float, float]:
    """Shift [low, high] inside [lower, upper]; cap it to the frame when it is wider."""

    if high - low >= upper - lower:
        return lower, upper
    if low < lower:
        return lower, lower + (high - low)
    if high > upper:
        return upper - (high - low), upper
    return low, high


def presenter_root(outputs_root: str | Path | None) -> Path | None:
    if outputs_root is None or not str(outputs_root).strip():
        return None
    base = Path(outputs_root).expanduser()
    for candidate in (base / "presenter-view", base):
        if (candidate / "manifest.json").is_file() and (candidate / "sheets").is_dir():
            return candidate
    return None


def sheet_boxes(outputs_root: str | Path | None, drawing_id: str) -> SheetBoxes | None:
    """Per-handle boxes of one presenter-view sheet (clamped to the frame), cached per sheet."""

    root = presenter_root(outputs_root)
    token = str(drawing_id or "").strip().upper()
    if root is None or not _safe_segment(token):
        return None
    sheet_dir = root / "sheets" / token
    entities_path = sheet_dir / "entities.jsonl"
    index_path = sheet_dir / "index.json"
    if not entities_path.is_file():
        return None
    stamp = (_mtime_ns(entities_path), _mtime_ns(index_path))
    key = (str(root.resolve()), token)
    with _CACHE_LOCK:
        cached = _SHEET_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            _SHEET_CACHE.move_to_end(key)
            return cached[1]
    loaded = _load_sheet_boxes(token, entities_path, index_path)
    with _CACHE_LOCK:
        _SHEET_CACHE[key] = (stamp, loaded)
        _SHEET_CACHE.move_to_end(key)
        while len(_SHEET_CACHE) > SHEET_CACHE_LIMIT:
            _SHEET_CACHE.popitem(last=False)
    return loaded


def sheet_frame(outputs_root: str | Path | None, drawing_id: str) -> Box | None:
    sheet = sheet_boxes(outputs_root, drawing_id)
    return sheet.frame_bbox if sheet is not None else None


def handle_drawings(outputs_root: str | Path | None) -> Mapping[str, tuple[str, ...]]:
    """CAD handle → the catalogued presenter-view sheets holding it, from each sheet's ``index.json``."""

    root = presenter_root(outputs_root)
    if root is None:
        return MappingProxyType({})
    sheets_dir = root / "sheets"
    names = sorted({
        drawing.upper() for drawing in drawing_catalog(outputs_root)
        if _safe_segment(drawing.upper()) and (sheets_dir / drawing.upper()).is_dir()
    })
    stamp = tuple(
        (name, _mtime_ns(sheets_dir / name / "index.json"), _mtime_ns(sheets_dir / name / "entities.jsonl"))
        for name in names
    )
    key = str(root.resolve())
    with _CACHE_LOCK:
        cached = _HANDLE_MAP_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            return cached[1]
    found: dict[str, list[str]] = {}
    for name in names:
        for handle in _sheet_handles(outputs_root, sheets_dir / name, name):
            found.setdefault(handle, []).append(name)
    mapping = MappingProxyType({handle: tuple(drawings) for handle, drawings in found.items()})
    with _CACHE_LOCK:
        _HANDLE_MAP_CACHE[key] = (stamp, mapping)
    return mapping


def resolve_handle_boxes(
    outputs_root: str | Path | None,
    drawing_id: str,
    handles: Iterable[Any],
) -> HandleResolution:
    """Boxes of the cited handles on one sheet.

    Unresolved: not on the sheet, a ``cad-entity:`` ref naming another drawing,
    or a handle drawn in several block occurrences there (also in ``ambiguous``).
    """

    sheet = sheet_boxes(outputs_root, drawing_id)
    key_drawing = str(drawing_id or "").strip().upper()
    boxes: dict[str, Box] = {}
    unresolved: list[str] = []
    ambiguous: list[str] = []
    for raw in handles:
        named, key = split_handle_ref(raw)
        elsewhere = bool(named) and named.upper() != key_drawing
        box = (
            sheet.handle_boxes.get(key)
            if (sheet is not None and key and not elsewhere and key not in sheet.ambiguous_handles)
            else None
        )
        if box is not None:
            boxes.setdefault(key, box)
            continue
        token = key or str(raw or "").strip()
        if sheet is not None and key in sheet.ambiguous_handles and not elsewhere and key not in ambiguous:
            ambiguous.append(key)
        if token and token not in unresolved:
            unresolved.append(token)
    return HandleResolution(
        drawing_id=str(drawing_id or "").strip(),
        frame_bbox=sheet.frame_bbox if sheet is not None else None,
        sheet_found=sheet is not None,
        boxes=boxes,
        unresolved=tuple(unresolved),
        ambiguous=tuple(ambiguous),
    )


def resolve_fact_boxes(index: Any, fact_refs: Iterable[Any]) -> dict[str, FactBox]:
    """Drawing, handle, source boxes and occurrences of Ground drawing facts, keyed by fact ref.

    Only drawing evidence placed on at least one drawing is returned: a fact of
    ``DRAWING_FACT_KINDS`` or ``HANDLE_FACT_KINDS`` from an approved drawing-side
    writer (origin deterministic or parser), neither withdrawn nor superseded,
    with its own drawing and/or ``occurrences[].drawing_id``.
    """

    found = _load_fact_boxes(index, _unique_tokens(fact_refs))
    return {
        ref: fact for ref, fact in found.items()
        if fact.drawings and not fact.refusal and fact.kind not in SHEET_GEOMETRY_FACT_KINDS
    }


def object_geometry_refs(view_service: Any, object_refs: Iterable[Any]) -> dict[str, ObjectGeometry]:
    """Ledger stable key → Ground geometry fact refs bound to the object's current revision.

    ``view_service`` is the project ``ViewService``. Its memoised accepted
    revisions give each object's current revision, the same one ``get_object``
    picks; without them each unique ref goes through ``get_object`` once
    (``LookupError`` when there is none). ``ledger_store`` holds the
    GeometryBinding records the revision points at.
    """

    refs = _unique_tokens(object_refs)
    latest = _latest_object_revisions(view_service)
    getter = getattr(view_service, "get_object", None)
    if latest is None and not callable(getter):
        return {ref: ObjectGeometry(ref, reason=LEDGER_UNAVAILABLE) for ref in refs}
    found: dict[str, ObjectGeometry] = {}
    bound: dict[str, tuple[str, ...]] = {}
    for ref in refs:
        if latest is not None:
            revision = latest.get(ref)
            if revision is None:
                found[ref] = ObjectGeometry(ref, reason=OBJECT_NOT_FOUND)
                continue
        else:
            try:
                revision = getter(ref)
            except LookupError:
                found[ref] = ObjectGeometry(ref, reason=OBJECT_NOT_FOUND)
                continue
            except Exception:
                found[ref] = ObjectGeometry(ref, reason=LEDGER_UNAVAILABLE)
                continue
        binding_refs = _unique_tokens(getattr(revision, "geometry_binding_refs", None) or ())
        if binding_refs:
            bound[ref] = binding_refs
        else:
            found[ref] = ObjectGeometry(ref, reason=OBJECT_WITHOUT_GEOMETRY)
    bindings = _geometry_bindings(
        getattr(view_service, "ledger_store", None),
        {binding for rows in bound.values() for binding in rows},
    )
    for ref, binding_refs in bound.items():
        if bindings is None:
            found[ref] = ObjectGeometry(ref, reason=LEDGER_UNAVAILABLE)
            continue
        facts: list[str] = []
        for binding in binding_refs:
            subject, fact_refs = bindings.get(binding, ("", ()))
            if subject == ref:
                facts.extend(fact for fact in fact_refs if fact not in facts)
        found[ref] = (
            ObjectGeometry(ref, fact_refs=tuple(facts))
            if facts
            else ObjectGeometry(ref, reason=OBJECT_WITHOUT_GEOMETRY)
        )
    return {ref: found[ref] for ref in refs}


def resolve_evidence_boxes(
    outputs_root: str | Path | None,
    drawing_id: str,
    *,
    handles: Iterable[Any] = (),
    fact_refs: Iterable[Any] = (),
    object_refs: Iterable[Any] = (),
    index: Any = None,
    view_service: Any = None,
) -> EvidenceBoxes:
    """Boxes of one evidence item on ``drawing_id`` (already resolved against the catalog).

    One-off form of ``EvidenceResolver(...).resolve(...)``; see that class for the rules.
    """

    resolver = EvidenceResolver(outputs_root, index=index, view_service=view_service)
    return resolver.resolve(drawing_id, handles=handles, fact_refs=fact_refs, object_refs=object_refs)


class EvidenceResolver:
    """Resolves the evidence items of one call; each fact, object and sheet is read once.

    Per evidence item on drawing D:

    - A handle gives its box on D. Unresolved when it is not on D, when it is a
      ``cad-entity:`` ref naming another drawing, when it is drawn in several
      block occurrences on D (``handle_ambiguous_on_drawing``), or when its box
      covers more than half of D's frame (``box_too_large``).
    - A fact ref must be drawing evidence: a GroundFact of origin deterministic
      or parser whose producer is an approved drawing-side writer
      (``approved_drawing_writers``); other kinds of those writers give
      ``fact_kind_not_boxed``. The latest revision of its stable key decides:
      withdrawn gives ``fact_withdrawn``, placed differently gives
      ``fact_superseded`` with ``current_ref``.
    - ``DRAWING_FACT_KINDS`` give boxes on D, first usable of:
      ``source.display_bbox`` (own drawing only), the D occurrence's
      ``display_bbox`` then ``bbox``, the clustered boxes of the D occurrence's
      ``outline_handles``/``handles``, and, on its own drawing only, the
      ``source.handle`` box, the clustered handles a ``schedule_row`` names,
      or ``source.bbox``. Declared boxes are clamped to the frame; outside
      it, touching only its edge, or over half its area they are skipped.
    - ``HANDLE_FACT_KINDS`` (ground_fact hits of ui.selection.resolve) give
      the clustered boxes of the handles they name, on their own drawing only;
      the bbox they carry is never drawn.
    - Building-model geometry (``SHEET_GEOMETRY_FACT_KINDS``, cited directly or
      through an object ref) never draws its own bbox. Its CAD handles found
      on exactly one sheet place it: D must hold the most of them, otherwise
      the ref is dropped with ``drawings`` = the sheet(s) that do. Boxes are
      its D handles' boxes, clustered.
    - An object ref resolves through the Ledger GeometryBindings of its current
      revision to Ground geometry facts and is boxed through them.

    Boxes of handles come first, then the other refs' boxes taken one per ref
    in turn, at most ``MAX_BOXES_PER_EVIDENCE`` in all.
    """

    def __init__(
        self,
        outputs_root: str | Path | None,
        *,
        index: Any = None,
        view_service: Any = None,
    ) -> None:
        self.outputs_root = outputs_root
        self.index = index
        self.view_service = view_service
        self._facts: dict[str, FactBox | None] = {}
        self._objects: dict[str, ObjectGeometry] = {}
        self._handle_map: Mapping[str, tuple[str, ...]] | None = None

    def prefetch(self, *, fact_refs: Iterable[Any] = (), object_refs: Iterable[Any] = ()) -> None:
        """Look up the facts and objects of many evidence items in one go."""

        objects = [
            ref for ref in _unique_tokens(object_refs)
            if ref not in self._objects and len(ref) <= MAX_REF_CHARS
        ]
        if objects:
            self._objects.update(object_geometry_refs(self.view_service, objects))
        self._load_facts([
            *_unique_tokens(fact_refs),
            *(fact for ref in objects for fact in self._objects[ref].fact_refs),
        ])

    def resolve(
        self,
        drawing_id: str,
        *,
        handles: Iterable[Any] = (),
        fact_refs: Iterable[Any] = (),
        object_refs: Iterable[Any] = (),
    ) -> EvidenceBoxes:
        handle_tokens = _unique_tokens(handles)
        fact_tokens = _unique_tokens(fact_refs)
        object_tokens = _unique_tokens(object_refs)
        self.prefetch(fact_refs=fact_tokens, object_refs=object_tokens)
        item = _EvidenceItem(self, drawing_id)
        for token in handle_tokens:
            item.cite_handle(token)
        for ref in fact_tokens:
            item.cite_fact(ref)
        for ref in object_tokens:
            item.cite_object(ref)
        return item.result()

    def fact(self, ref: str) -> FactBox | None:
        if ref not in self._facts:
            self._load_facts([ref])
        return self._facts.get(ref)

    def object(self, ref: str) -> ObjectGeometry:
        if ref not in self._objects:
            self.prefetch(object_refs=[ref])
        return self._objects.get(ref) or ObjectGeometry(ref, reason=LEDGER_UNAVAILABLE)

    def handle_map(self) -> Mapping[str, tuple[str, ...]]:
        if self._handle_map is None:
            self._handle_map = handle_drawings(self.outputs_root)
        return self._handle_map

    def _load_facts(self, refs: Iterable[str]) -> None:
        wanted = [
            ref for ref in dict.fromkeys(refs)
            if ref not in self._facts and len(ref) <= MAX_REF_CHARS
        ]
        if not wanted:
            return
        found = _load_fact_boxes(self.index, wanted)
        for ref in wanted:
            self._facts[ref] = found.get(ref)


class _EvidenceItem:
    """Accumulates the boxes of one evidence item; handle boxes keep their handle key."""

    def __init__(self, resolver: EvidenceResolver, drawing_id: str) -> None:
        self.resolver = resolver
        self.drawing_id = str(drawing_id or "").strip()
        self.key = self.drawing_id.upper()
        self.sheet = sheet_boxes(resolver.outputs_root, self.drawing_id)
        self.frame = self.sheet.frame_bbox if self.sheet is not None else None
        self.handle_boxes: dict[str, Box] = {}
        self.unit_handles: list[str] = []
        self.groups: list[list[Box]] = []
        self.fact_refs: list[str] = []
        self.object_refs: list[str] = []
        self.components: list[Component] = []
        self.unresolved: list[UnresolvedRef] = []

    def cite_handle(self, token: str) -> None:
        if len(token) > MAX_REF_CHARS:
            self.miss(token, REF_TOO_LONG)
            return
        named, key = split_handle_ref(token)
        if named and named.upper() != self.key:
            self.miss(key or token, HANDLE_NOT_ON_DRAWING, (named,))
            return
        if not key:
            self.miss(token, HANDLE_NOT_ON_DRAWING)
            return
        if key in self.handle_boxes:
            return
        box, reason = self.handle_box(key)
        if box is None:
            self.miss(key, reason)
            return
        self.handle_boxes[key] = box

    def cite_fact(self, ref: str) -> None:
        if len(ref) > MAX_REF_CHARS:
            self.miss(ref, REF_TOO_LONG)
            return
        fact = self.resolver.fact(ref)
        if fact is None:
            lacks_revision = looks_like_fact_ref(ref) and _REVISION_SUFFIX.search(ref) is None
            self.miss(ref, FACT_REF_WITHOUT_REVISION if lacks_revision else FACT_NOT_FOUND)
            return
        if fact.refusal:
            self.miss(ref, fact.refusal, current_ref=fact.current_ref)
            return
        reason, drawings = self.place(fact)
        if reason:
            self.miss(ref, reason, drawings)
            return
        self.keep_fact(ref)
        self.components.append(Component(ref, fact.label))

    def cite_object(self, ref: str) -> None:
        if len(ref) > MAX_REF_CHARS:
            self.miss(ref, REF_TOO_LONG)
            return
        geometry = self.resolver.object(ref)
        if geometry.reason:
            self.miss(ref, geometry.reason)
            return
        known = [fact for fact in map(self.resolver.fact, geometry.fact_refs) if fact is not None]
        if not known:
            self.miss(ref, OBJECT_WITHOUT_GEOMETRY)
            return
        usable = [fact for fact in known if not fact.refusal]
        if not usable:
            self.miss(ref, known[0].refusal, current_ref=known[0].current_ref)
            return
        placed: list[FactBox] = []
        reasons: list[str] = []
        drawings: dict[str, None] = {}
        unit: list[Box] = []
        for fact in usable:
            reason, where = self.place(fact, unit)
            if reason:
                reasons.append(reason)
                drawings.update(dict.fromkeys(where))
            else:
                placed.append(fact)
        if placed:
            self.add_group(unit)
            for fact in placed:
                self.keep_fact(fact.fact_ref)
            if ref not in self.object_refs:
                self.object_refs.append(ref)
                self.components.append(Component(ref, placed[0].label))
            return
        failures = [reason for reason in reasons if reason in _ON_DRAWING_FAILURES]
        if failures:
            self.miss(ref, _worst(failures))
        elif set(reasons) == {GEOMETRY_NOT_ON_SHEET}:
            self.miss(ref, GEOMETRY_NOT_ON_SHEET)
        else:
            self.miss(ref, OBJECT_NOT_ON_DRAWING, drawings)

    def place(self, fact: FactBox, unit: list[Box] | None = None) -> tuple[str, tuple[str, ...]]:
        """Add ``fact``'s boxes on this drawing: ``("", ())``, or (reason, drawings) when there are none.

        With ``unit`` the boxes are collected there (one object ref = one unit
        of the box cap) instead of becoming their own group.
        """

        if fact.kind in SHEET_GEOMETRY_FACT_KINDS:
            return self.place_geometry(fact, unit)
        if fact.kind in HANDLE_FACT_KINDS:
            return self.place_handles(fact, unit)
        own = bool(fact.drawing_id) and fact.drawing_id.upper() == self.key
        occurrence = fact.occurrence_on(self.drawing_id)
        if not own and occurrence is None:
            return FACT_NOT_ON_DRAWING, fact.drawings
        failures: list[str] = []
        declared: list[Box] = []
        if own and fact.display_box is not None:
            declared.append(fact.display_box)
        if occurrence is not None:
            declared.extend(occurrence.boxes)
        for box in declared:
            inside, reason = self.declared_box(box)
            if inside is not None:
                self.put([inside], unit)
                return "", ()
            failures.append(reason)
        if occurrence is not None and occurrence.handles:
            boxes, reason = self.handle_clusters(occurrence.handles)
            if boxes:
                self.put(boxes, unit)
                return "", ()
            failures.append(reason)
        if not own:
            return _worst(failures), ()
        handle = fact.handle
        if handle:
            if handle in self.handle_boxes or handle in self.unit_handles:
                return "", ()
            box, reason = self.handle_box(handle)
            if box is not None:
                if unit is None:
                    self.handle_boxes[handle] = box
                else:
                    unit.append(box)
                    self.unit_handles.append(handle)
                return "", ()
            failures.append(reason)
        if fact.kind == "schedule_row" and fact.handles:
            boxes, reason = self.handle_clusters(fact.handles)
            if boxes:
                self.put(boxes, unit)
                return "", ()
            failures.append(reason)
        if fact.box is not None:
            inside, reason = self.declared_box(fact.box)
            if inside is not None:
                self.put([inside], unit)
                return "", ()
            failures.append(reason)
        return _worst(failures), ()

    def place_handles(self, fact: FactBox, unit: list[Box] | None = None) -> tuple[str, tuple[str, ...]]:
        """``HANDLE_FACT_KINDS``: the handles the fact names, on its own drawing only."""

        if not fact.drawing_id or fact.drawing_id.upper() != self.key:
            return FACT_NOT_ON_DRAWING, fact.drawings
        boxes, reason = self.handle_clusters(fact.handles)
        if not boxes:
            return reason, ()
        self.put(boxes, unit)
        return "", ()

    def put(self, boxes: list[Box], unit: list[Box] | None) -> None:
        if unit is None:
            self.add_group(boxes)
        else:
            unit.extend(boxes)

    def place_geometry(self, fact: FactBox, unit: list[Box] | None = None) -> tuple[str, tuple[str, ...]]:
        """Building-model geometry: only through handles that exist on exactly one sheet."""

        if not fact.handles:
            return GEOMETRY_NOT_ON_SHEET, ()
        where = self.resolver.handle_map()
        counts: dict[str, int] = {}
        seen = False
        for handle in fact.handles:
            sheets = where.get(handle, ())
            seen = seen or bool(sheets)
            if len(sheets) == 1:
                counts[sheets[0]] = counts.get(sheets[0], 0) + 1
        if not counts:
            return (HANDLE_AMBIGUOUS if seen else FACT_NOT_ON_DRAWING), ()
        most = max(counts.values())
        homes = tuple(sheet for sheet, count in counts.items() if count == most)
        if self.key not in {sheet.upper() for sheet in homes}:
            return FACT_NOT_ON_DRAWING, homes
        mine = [
            handle for handle in fact.handles
            if len(where.get(handle, ())) == 1 and where[handle][0].upper() == self.key
        ]
        boxes, reason = self.handle_clusters(mine)
        if not boxes:
            return reason, ()
        self.put(boxes, unit)
        return "", ()

    def handle_box(self, handle: str) -> tuple[Box | None, str]:
        if self.sheet is None:
            return None, HANDLE_NOT_ON_DRAWING
        if handle in self.sheet.ambiguous_handles:
            return None, HANDLE_AMBIGUOUS
        box = self.sheet.handle_boxes.get(handle)
        if box is None:
            return None, HANDLE_NOT_ON_DRAWING
        if box_too_large(box, self.frame):
            return None, BOX_TOO_LARGE
        return box, ""

    def handle_clusters(self, handles: Iterable[str]) -> tuple[list[Box], str]:
        """Boxes of ``handles`` on this sheet, nearby ones merged; or the reason there are none."""

        found: list[Box] = []
        failures: list[str] = []
        for handle in dict.fromkeys(handles):
            box, reason = self.handle_box(handle)
            if box is not None:
                found.append(box)
            elif reason != HANDLE_NOT_ON_DRAWING:
                failures.append(reason)
        gap = 0.0
        if self.frame is not None:
            gap = CLUSTER_GAP_RATIO * min(self.frame[2] - self.frame[0], self.frame[3] - self.frame[1])
        kept: list[Box] = []
        for box in cluster_boxes(found, gap):
            if box_too_large(box, self.frame):
                failures.append(BOX_TOO_LARGE)
            else:
                kept.append(box)
        return kept, ("" if kept else _worst(failures))

    def declared_box(self, box: Box) -> tuple[Box | None, str]:
        """A fact's own box inside the frame, or the reason it cannot be drawn."""

        inside = clamp_box(box, self.frame)
        if inside is None:
            return None, NO_BOX_ON_DRAWING
        if box_too_large(inside, self.frame):
            return None, BOX_TOO_LARGE
        return inside, ""

    def add_group(self, boxes: Iterable[Box]) -> None:
        rows = [box_list(item) for item in self.handle_boxes.values()]
        rows.extend(box_list(item) for group in self.groups for item in group)
        group: list[Box] = []
        for box in boxes:
            row = box_list(box)
            if row not in rows:
                rows.append(row)
                group.append(box)
        self.groups.append(group)

    def keep_fact(self, ref: str) -> None:
        if ref not in self.fact_refs:
            self.fact_refs.append(ref)

    def miss(self, ref: str, reason: str, drawings: Iterable[str] = (), *, current_ref: str = "") -> None:
        if all(item.ref != ref for item in self.unresolved):
            self.unresolved.append(UnresolvedRef(
                ref=ref, reason=reason, drawings=tuple(drawings), current_ref=current_ref,
            ))

    def result(self) -> EvidenceBoxes:
        """Handle boxes first, then one box per group in turn up to the cap.

        A group is one fact ref or one object ref, so with at most 12 refs per
        list every resolved ref keeps at least one box under the cap of 36.
        """

        handles = list(self.handle_boxes)[:MAX_BOXES_PER_EVIDENCE]
        boxes = [self.handle_boxes[handle] for handle in handles]
        room = MAX_BOXES_PER_EVIDENCE - len(boxes)
        extra: list[Box] = []
        depth = 0
        while len(extra) < room and any(depth < len(group) for group in self.groups):
            for group in self.groups:
                if depth < len(group) and len(extra) < room:
                    extra.append(group[depth])
            depth += 1
        handles.extend(handle for handle in self.unit_handles if handle not in handles)
        drawn = len(boxes) + len(extra)
        total = len(self.handle_boxes) + sum(len(group) for group in self.groups)
        return EvidenceBoxes(
            drawing_id=self.drawing_id,
            frame_bbox=self.frame,
            handles=tuple(handles),
            fact_refs=tuple(self.fact_refs),
            object_refs=tuple(self.object_refs),
            boxes=(*boxes, *extra),
            unresolved=tuple(self.unresolved),
            components=tuple(self.components),
            dropped_boxes=total - drawn,
        )


def _worst(reasons: Iterable[str]) -> str:
    found = set(reasons)
    return next((reason for reason in _ON_DRAWING_FAILURES if reason in found), NO_BOX_ON_DRAWING)


def component_label(kind: str, payload: Mapping[str, Any]) -> str:
    """Short Chinese name of a component from its own fact: kind or object type, then its mark.

    Without a mark a drawing note is named by its property ("图纸说明 抗渗等级").
    """

    base = _KIND_LABELS.get(kind, "图纸事实")
    if kind in SHEET_GEOMETRY_FACT_KINDS:
        base = _OBJECT_TYPE_LABELS.get(str(payload.get("compiler_object_type") or ""), base)
    elif kind == "slab_instance" and str(payload.get("slab_kind") or "") == "raft":
        base = "筏板"
    mark = _mark_text(kind, payload)
    if kind == "schedule_row":
        table = _SCHEDULE_LABELS.get(str(payload.get("kind") or ""), "柱表")
        return f"{table} {mark}" if mark else f"{table}行"
    if not mark:
        prop = str(payload.get("property") or "").strip()
        mark = _clip_label(_PROPERTY_LABELS.get(prop, prop))
    return f"{base} {mark}" if mark else base


def _mark_text(kind: str, payload: Mapping[str, Any]) -> str:
    for name in _MARK_FIELDS.get(kind, ("mark",)):
        raw = payload.get(name)
        if isinstance(raw, Mapping):
            raw = raw.get("value")
        if _clip_label(raw):
            return _clip_label(raw)
    if kind in SHEET_GEOMETRY_FACT_KINDS:
        marks = payload.get("marks")
        return _clip_label(marks[0]) if isinstance(marks, (list, tuple)) and marks else ""
    subject = payload.get("subject")
    return _clip_label(subject.get("object_mark")) if isinstance(subject, Mapping) else ""


def _clip_label(raw: Any) -> str:
    """Whitespace-collapsed scalar text cut to ``LABEL_MARK_MAX``; "" for anything else."""

    if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
        return ""
    text = " ".join(str(raw).split())
    if len(text) > LABEL_MARK_MAX:
        text = text[:LABEL_MARK_MAX - 1] + "…"
    return text


def approved_drawing_writers() -> frozenset[str]:
    """``DRAWING_SIDE_WRITERS`` that the catalog currently approves as Ground writers."""

    from cdm_ir.capabilities.catalog import APPROVED_GROUND_WRITERS

    return DRAWING_SIDE_WRITERS & frozenset(APPROVED_GROUND_WRITERS)


def _fact_refusal(record: Mapping[str, Any], kind: str, payload: Mapping[str, Any]) -> str:
    """Why ``record`` may not contribute coordinates; "" when it may.

    The envelope must carry ``record_type`` GroundFact, a deterministic or
    parser ``origin`` and a ``producer``: building-model-importer for
    sheet-free geometry, otherwise an approved drawing-side writer. Other
    kinds of those writers are drawing facts that are not boxed.
    """

    if str(record.get("record_type") or "") != "GroundFact":
        return FACT_NOT_DRAWING_EVIDENCE
    origin = record.get("origin")
    if str(getattr(origin, "value", origin) or "") not in BOX_FACT_ORIGINS:
        return FACT_NOT_DRAWING_EVIDENCE
    writer = str(record.get("producer") or "").strip()
    if kind in SHEET_GEOMETRY_FACT_KINDS:
        if writer not in SHEET_GEOMETRY_WRITERS:
            return FACT_NOT_DRAWING_EVIDENCE
    elif writer not in approved_drawing_writers():
        return FACT_NOT_DRAWING_EVIDENCE
    elif kind not in DRAWING_FACT_KINDS and kind not in HANDLE_FACT_KINDS:
        return FACT_KIND_NOT_BOXED
    role = payload.get("source_role")
    if role is not None and str(role) != "drawing":
        return FACT_NOT_DRAWING_EVIDENCE
    if _withdrawn(record):
        return FACT_WITHDRAWN
    return ""


def _withdrawn(record: Mapping[str, Any]) -> bool:
    value = record.get("value")
    return isinstance(value, Mapping) and str(value.get("publication_status") or "") == "withdrawn"


def _load_fact_boxes(index: Any, refs: Sequence[str]) -> dict[str, FactBox]:
    records = _load_records(index, refs)
    found = {ref: _fact_box(ref, record) for ref, record in records.items()}
    _refuse_stale_revisions(index, records, found)
    return found


def _load_records(index: Any, refs: Sequence[str]) -> dict[str, Mapping[str, Any]]:
    if index is None or not refs:
        return {}
    loader = getattr(index, "get_many", None)
    try:
        records = loader(list(refs)) if callable(loader) else [index.get(ref) for ref in refs]
    except Exception:
        return {}
    return {ref: record for ref, record in zip(refs, records) if isinstance(record, Mapping)}


def _refuse_stale_revisions(
    index: Any,
    records: Mapping[str, Mapping[str, Any]],
    found: dict[str, FactBox],
) -> None:
    """Judge each fact by the latest revision of its stable key.

    Latest withdrawn: ``fact_withdrawn``. Latest placed differently or not
    drawable itself: ``fact_superseded`` naming it, because the finding was
    judged on the cited revision and is never re-pointed to content the
    model has not read. Same placement: the cited revision draws.
    """

    lookup = getattr(index, "latest_record_ids", None)
    keys = {
        ref: str(record.get("stable_key") or "")
        for ref, record in records.items()
        if not found[ref].refusal and str(record.get("stable_key") or "")
    }
    if not callable(lookup) or not keys:
        return
    try:
        latest = lookup(list(dict.fromkeys(keys.values())))
    except Exception:
        return
    newer = {ref: latest[key] for ref, key in keys.items() if latest.get(key, ref) != ref}
    current = _load_records(index, list(dict.fromkeys(newer.values())))
    for ref, current_ref in newer.items():
        record = current.get(current_ref)
        if record is None or _revision(record) <= _revision(records[ref]):
            continue
        now = _fact_box(current_ref, record)
        if now.refusal == FACT_WITHDRAWN:
            found[ref] = replace(found[ref], refusal=FACT_WITHDRAWN)
        elif now.refusal or _placement(now) != _placement(found[ref]):
            found[ref] = replace(found[ref], refusal=FACT_SUPERSEDED, current_ref=current_ref)


def _revision(record: Mapping[str, Any]) -> int:
    try:
        return int(record.get("revision") or 0)
    except (TypeError, ValueError):
        return 0


def _placement(fact: FactBox) -> tuple[Any, ...]:
    """What ``_EvidenceItem.place`` draws ``fact`` from."""

    drawn_handles = fact.kind in HANDLE_FACT_KINDS or fact.kind in SHEET_GEOMETRY_FACT_KINDS or fact.kind == "schedule_row"
    return (
        fact.drawing_id.upper(), fact.handle, fact.box, fact.display_box,
        fact.occurrences, fact.handles if drawn_handles else (),
    )


def _fact_box(ref: str, record: Mapping[str, Any]) -> FactBox:
    candidate = _candidate_payload(record)
    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    scope = record.get("scope") if isinstance(record.get("scope"), Mapping) else {}
    kind = str(record.get("fact_kind") or "").strip()
    drawing = _strip_drawing_ref(scope.get("drawing_ref")) or str(
        source.get("drawing_number") or ""
    ).strip()
    label = component_label(kind, candidate)
    refusal = _fact_refusal(record, kind, candidate)
    if kind in HANDLE_FACT_KINDS or kind == "schedule_row":
        # scope.drawing_ref names the sheet the extractor ran on; the entity's
        # own spelling says where it is drawn.
        drawing = _entity_drawing(candidate) or drawing
    if kind in HANDLE_FACT_KINDS:
        return FactBox(
            fact_ref=ref, drawing_id=drawing, drawing_title="", handle="", box=None,
            handles=_named_handles(candidate, drawing), kind=kind, label=label, refusal=refusal,
        )
    if kind == CROSS_SHEET_VALUE_KIND:
        # The scope drawing is the member's; source names it too. One box there would mark
        # one member of a group the value applies to, so only the statements are drawn.
        occurrences = _fact_occurrences(candidate.get("occurrences"))
        return FactBox(
            fact_ref=ref, drawing_id=occurrences[0].drawing_id if occurrences else drawing, drawing_title="",
            handle="", box=None, occurrences=occurrences, kind=kind, label=label, refusal=refusal,
        )
    return FactBox(
        fact_ref=ref,
        drawing_id=drawing,
        drawing_title=str(source.get("drawing_title") or "").strip(),
        handle=normalize_handle(source.get("handle")),
        box=coerce_box(source.get("bbox")),
        display_box=coerce_box(source.get("display_bbox")),
        occurrences=_fact_occurrences(candidate.get("occurrences")),
        handles=(
            _named_handles(candidate, drawing) if kind == "schedule_row"
            else _unique_handles(candidate.get("handles"))
        ),
        kind=kind,
        label=label,
        refusal=refusal,
    )


def _entity_drawing(payload: Mapping[str, Any]) -> str:
    """The drawing a pick-answering fact's entity is on, as ui.selection.resolve reads it."""

    for name in ("drawing_id", "source_drawing", "source_sheet_ref"):
        drawing = _strip_drawing_ref(payload.get(name))
        if drawing:
            return drawing
    entities = payload.get("cad_entities")
    for raw in (payload.get("cad_entity"), *(entities if isinstance(entities, (list, tuple)) else ())):
        if isinstance(raw, str) and raw.strip().casefold().startswith(_CAD_ENTITY_PREFIX):
            named = split_handle_ref(raw)[0]
            if named:
                return named
    return ""


def _named_handles(payload: Mapping[str, Any], drawing: str) -> tuple[str, ...]:
    """Handles a fact names on ``drawing``: the fields ui.selection.resolve matches a pick against.

    ``handle(s)``, ``cad_entity`` / ``cad_entities`` and ``evidence_refs``; a
    ``cad-entity:`` ref naming another drawing is skipped and any other ref
    gives its leaf handle (after the last ``:``, then the last ``/``).
    """

    raws: list[Any] = [payload.get("handle"), payload.get("cad_entity")]
    for name in ("handles", "cad_entities", "evidence_refs"):
        items = payload.get(name)
        if isinstance(items, (list, tuple)):
            raws.extend(items)
    key = drawing.upper()
    found: dict[str, None] = {}
    for raw in raws:
        if not isinstance(raw, str):
            continue
        text = raw.strip()
        if text.casefold().startswith(_CAD_ENTITY_PREFIX):
            named, handle = split_handle_ref(text)
            if named and named.upper() != key:
                continue
        else:
            handle = normalize_handle(text.rsplit(":", 1)[-1])
        if handle:
            found.setdefault(handle, None)
    return tuple(found)


def _fact_occurrences(raw: Any) -> tuple[FactOccurrence, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    found: list[FactOccurrence] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        drawing = _strip_drawing_ref(item.get("drawing_id") or item.get("drawing_ref"))
        if not drawing:
            continue
        boxes = (coerce_box(item.get("display_bbox")), coerce_box(item.get("bbox")))
        found.append(FactOccurrence(
            drawing_id=drawing,
            boxes=tuple(box for box in boxes if box is not None),
            handles=_unique_handles(item.get("outline_handles"), item.get("handles")),
        ))
    return tuple(found)


def _unique_handles(*groups: Any) -> tuple[str, ...]:
    found: dict[str, None] = {}
    for group in groups:
        if not isinstance(group, (list, tuple)):
            continue
        for raw in group:
            key = normalize_handle(raw)
            if key:
                found.setdefault(key, None)
    return tuple(found)


def _latest_object_revisions(view_service: Any) -> Mapping[str, Any] | None:
    """stable_key → current accepted revision, grouped once per accepted-set snapshot.

    Reads ``ViewService._accepted_objects`` (memoised on the Ledger and
    governance versions) because ``get_object`` rebuilds a full object view,
    about 8 ms per object. None when the service has no such method.
    """

    accepted = getattr(view_service, "_accepted_objects", None)
    if not callable(accepted):
        return None
    try:
        revisions = accepted()
    except Exception:
        return None
    key = id(view_service)
    with _CACHE_LOCK:
        cached = _OBJECT_REVISIONS.get(key)
        if cached is not None and cached[0] is revisions:
            _OBJECT_REVISIONS.move_to_end(key)
            return cached[1]
    from cdm_ir.ledger.models import pick_latest_revision

    grouped: dict[str, list[Any]] = {}
    for item in revisions:
        grouped.setdefault(str(getattr(item, "stable_key", "") or ""), []).append(item)
    latest = MappingProxyType({
        stable_key: pick_latest_revision(items) for stable_key, items in grouped.items() if stable_key
    })
    with _CACHE_LOCK:
        _OBJECT_REVISIONS[key] = (revisions, latest)
        _OBJECT_REVISIONS.move_to_end(key)
        while len(_OBJECT_REVISIONS) > OBJECT_REVISION_CACHE_LIMIT:
            _OBJECT_REVISIONS.popitem(last=False)
    return latest


def _geometry_bindings(ledger: Any, wanted: set[str]) -> dict[str, tuple[str, tuple[str, ...]]] | None:
    """GeometryBinding record id → (subject stable key, geometry fact refs); None if unreadable."""

    if not wanted:
        return {}
    reader = getattr(ledger, "iter_records", None)
    if not callable(reader):
        return None
    from cdm_ir.ledger.models import GeometryBinding

    found: dict[str, tuple[str, tuple[str, ...]]] = {}
    try:
        for item in reader():
            if not isinstance(item, GeometryBinding):
                continue
            record_id = str(getattr(item, "record_id", "") or item.to_record()["record_id"])
            if record_id in wanted:
                found[record_id] = (
                    str(item.subject_ref),
                    tuple(str(ref) for ref in item.geometry_fact_refs if str(ref).strip()),
                )
    except Exception:
        return None
    return found


def _unique_tokens(values: Iterable[Any] | None) -> tuple[str, ...]:
    if values is None or isinstance(values, (str, bytes)):
        return ()
    return tuple(dict.fromkeys(str(item).strip() for item in values if str(item or "").strip()))


def drawing_catalog(outputs_root: str | Path | None) -> dict[str, DrawingInfo]:
    """Known drawings of a compiler-outputs root: id → title and formal title-block number."""

    if outputs_root is None or not str(outputs_root).strip():
        return {}
    root = Path(outputs_root).expanduser()
    contexts = root / "documents" / "sheet_contexts.jsonl"
    view = presenter_root(root)
    manifest = view / "manifest.json" if view is not None else None
    packages = root / "sheet-packages"
    stamp = (
        _mtime_ns(contexts),
        _mtime_ns(manifest) if manifest is not None else 0,
        _mtime_ns(packages),
    )
    key = str(root.resolve()) if root.exists() else str(root)
    with _CACHE_LOCK:
        cached = _CATALOG_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            return dict(cached[1])
    catalog = _build_catalog(root, contexts, manifest, packages)
    with _CACHE_LOCK:
        _CATALOG_CACHE[key] = (stamp, catalog)
    return dict(catalog)


def resolve_drawing_id(catalog: Mapping[str, DrawingInfo], token: Any) -> str | None:
    """Accept a drawing id (any case, optionally ``drawing:``-prefixed) or a formal number such as ``06/33``."""

    text = _strip_drawing_ref(token)
    if not text:
        return None
    if text in catalog:
        return text
    upper = text.upper()
    if upper in catalog:
        return upper
    formal = formal_number_key(text)
    for info in catalog.values():
        if text in info.aliases or (formal and formal in info.aliases):
            return info.drawing_id
    return None


def formal_number_key(text: Any) -> str:
    match = _FORMAL_NUMBER.match(str(text or ""))
    if match is None:
        return ""
    return f"{int(match.group(1))}/{int(match.group(2))}"


def formal_number_label(text: Any) -> str:
    """``6/33`` → ``06/33`` (the way sheets are cited); other values unchanged."""

    key = formal_number_key(text)
    if not key:
        return str(text or "").strip()
    current, total = key.split("/", 1)
    width = max(2, len(total))
    return f"{int(current):0{width}d}/{int(total):0{width}d}"


def _build_catalog(
    root: Path,
    contexts: Path,
    manifest: Path | None,
    packages: Path,
) -> dict[str, DrawingInfo]:
    rows: dict[str, dict[str, str]] = {}

    def _add(drawing: Any, *, title: Any = "", number: Any = "") -> None:
        drawing_id = str(drawing or "").strip()
        if not drawing_id or not _safe_segment(drawing_id):
            return
        row = rows.setdefault(drawing_id, {"title": "", "number": ""})
        if not row["title"] and str(title or "").strip():
            row["title"] = str(title).strip()
        if not row["number"] and str(number or "").strip():
            row["number"] = str(number).strip()

    for item in _iter_jsonl(contexts):
        _add(
            item.get("drawing_number"),
            title=item.get("original_title") or item.get("normalized_title") or item.get("declared_title"),
            number=item.get("title_block_drawing_number"),
        )
    if manifest is not None:
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {}
        sheets = payload.get("sheets") if isinstance(payload, Mapping) else None
        for item in sheets or ():
            if isinstance(item, Mapping):
                _add(item.get("drawing_number"))
    if not rows and packages.is_dir():
        from cdm_ir.vnext.desktop_bridge.catalog import (
            load_sheet_header,
            sheet_drawing_id,
            sheet_package_paths,
        )

        for path in sheet_package_paths(root):
            try:
                header = load_sheet_header(path)
            except (OSError, ValueError):
                continue
            _add(sheet_drawing_id(path, header), title=header.get("title"))
    catalog: dict[str, DrawingInfo] = {}
    for drawing_id, row in rows.items():
        aliases = [drawing_id.upper()]
        formal = formal_number_key(row["number"])
        if formal:
            aliases.append(formal)
        catalog[drawing_id] = DrawingInfo(
            drawing_id=drawing_id,
            title=row["title"],
            number=formal_number_label(row["number"]) if row["number"] else "",
            aliases=tuple(dict.fromkeys(aliases)),
        )
    return catalog


def _load_sheet_boxes(token: str, entities_path: Path, index_path: Path) -> SheetBoxes:
    declared = _sheet_index_frame(_read_json(index_path))
    grouped: dict[str, Box] = {}
    occurrences: dict[str, set[Any]] = {}
    for row in _iter_jsonl(entities_path):
        handle = raw_handle_key(row.get("handle"))
        box = coerce_box(row.get("bbox"))
        if not handle or box is None:
            continue
        occurrences.setdefault(handle, set()).add(row.get("occurrence_id") or None)
        current = grouped.get(handle)
        grouped[handle] = box if current is None else (
            min(current[0], box[0]), min(current[1], box[1]),
            max(current[2], box[2]), max(current[3], box[3]),
        )
    ambiguous = frozenset(handle for handle, seen in occurrences.items() if len(seen) > 1)
    # Without a frame or view box the extent of the sheet's entities is the
    # frame, so handle and declared boxes are clamped and capped alike.
    frame = declared or union_boxes(grouped.values())
    boxes: dict[str, Box] = {}
    for handle, box in grouped.items():
        if handle in ambiguous:
            continue
        inside = clamp_box(box, frame)
        if inside is not None:
            boxes[handle] = inside
    return SheetBoxes(
        drawing_id=token,
        frame_bbox=frame,
        handle_boxes=MappingProxyType(boxes),
        ambiguous_handles=ambiguous,
    )


def _sheet_handles(outputs_root: str | Path | None, sheet_dir: Path, name: str) -> Iterable[str]:
    index = _read_json(sheet_dir / "index.json")
    by_handle = index.get("by_handle") if isinstance(index, Mapping) else None
    if isinstance(by_handle, Mapping):
        return {key for key in map(raw_handle_key, by_handle) if key}
    sheet = sheet_boxes(outputs_root, name)
    if sheet is None:
        return ()
    return {*sheet.handle_boxes, *sheet.ambiguous_handles}


def _sheet_index_frame(index: Any) -> Box | None:
    if not isinstance(index, Mapping):
        return None
    return coerce_box(index.get("frame_bbox")) or coerce_box(index.get("view_bbox"))


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _candidate_payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    value = record.get("value")
    if not isinstance(value, Mapping):
        return {}
    payload = value.get("payload")
    if isinstance(payload, Mapping):
        value = payload
    candidate = value.get("candidate")
    return candidate if isinstance(candidate, Mapping) else value


def _strip_drawing_ref(raw: Any) -> str:
    text = str(raw or "").strip()
    if text.startswith(_DRAWING_REF_PREFIX):
        text = text[len(_DRAWING_REF_PREFIX):]
    return text.strip()


def _iter_jsonl(path: Path) -> Iterable[Mapping[str, Any]]:
    if not path.is_file():
        return
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, Mapping):
                yield row


def _safe_segment(token: str) -> bool:
    return bool(token) and "/" not in token and "\\" not in token and ".." not in token


def _mtime_ns(path: Path | None) -> int:
    if path is None:
        return 0
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


__all__ = [
    "BOX_DECIMALS",
    "BOX_FACT_ORIGINS",
    "BOX_TOO_LARGE",
    "Box",
    "CLUSTER_GAP_RATIO",
    "CROSS_DRAWING_FACT_KINDS",
    "CROSS_SHEET_VALUE_KIND",
    "CROSS_SHEET_VALUE_LABEL",
    "Component",
    "DRAWING_FACT_KINDS",
    "DRAWING_SIDE_WRITERS",
    "DrawingInfo",
    "EvidenceBoxes",
    "EvidenceResolver",
    "FACT_KIND_NOT_BOXED",
    "FACT_NOT_DRAWING_EVIDENCE",
    "FACT_NOT_FOUND",
    "FACT_NOT_ON_DRAWING",
    "FACT_REF_WITHOUT_REVISION",
    "FACT_SUPERSEDED",
    "FACT_WITHDRAWN",
    "FactBox",
    "FactOccurrence",
    "GEOMETRY_NOT_ON_SHEET",
    "HANDLE_AMBIGUOUS",
    "HANDLE_FACT_KINDS",
    "HANDLE_NOT_ON_DRAWING",
    "HandleResolution",
    "LEDGER_UNAVAILABLE",
    "MAX_BOXES_PER_EVIDENCE",
    "MAX_BOX_FRAME_RATIO",
    "MAX_REF_CHARS",
    "NO_BOX_ON_DRAWING",
    "OBJECT_NOT_FOUND",
    "OBJECT_NOT_ON_DRAWING",
    "OBJECT_WITHOUT_GEOMETRY",
    "ObjectGeometry",
    "REF_OVER_LIST_CAP",
    "REF_TOO_LONG",
    "SHEET_GEOMETRY_FACT_KINDS",
    "SheetBoxes",
    "UNKNOWN_DRAWING",
    "UNRESOLVED_REASON_LABELS",
    "UnresolvedRef",
    "approved_drawing_writers",
    "box_list",
    "box_too_large",
    "clamp_box",
    "cluster_boxes",
    "coerce_box",
    "component_label",
    "drawing_catalog",
    "focus_bbox",
    "formal_number_key",
    "formal_number_label",
    "handle_drawings",
    "looks_like_fact_ref",
    "normalize_handle",
    "object_geometry_refs",
    "presenter_root",
    "resolve_drawing_id",
    "resolve_evidence_boxes",
    "resolve_fact_boxes",
    "resolve_handle_boxes",
    "sheet_boxes",
    "sheet_frame",
    "split_handle_ref",
    "union_boxes",
]
