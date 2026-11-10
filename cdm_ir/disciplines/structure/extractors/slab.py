"""板提取器：22G101 板注写 + 国标封闭轮廓（制图约定，不是某张图的配方）。

一条板成立，当且仅当同时满足：

1. 先落到轴网：开间由轴号界定，不先看格子尺寸。
2. 图形是封闭四边形。四条边是板的轮廓，不是图框、不是尺寸线。
3. 类型编号在该四边形正中央。只落在格子里不够；就近文字不算。
4. 板铺在梁架上：轮廓贴着梁的边线网络，并与柱网同一套轴。
5. 没有编号就不是板。外伸、空框、与已标板同尺寸的区域，一律不继承编号。
6. 轮廓画法以本页已经成立的板为共识（虚线或实线都可以）。
   线型名、图层名、颜色只是编码，不写进规则。

禁止：按开间抄号、按图层名认板、为某张图写 LB/WB/蓝色虚线特例。
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.disciplines.structure.extractors.beam import (
    SLAB_MARK_RE,
    SLAB_THICKNESS_DEF_RE,
    ViewLine,
    derive_translation_from_perimeter,
    detail_title_centers,
    find_slab_top_default_note,
    is_beam_edge_layer,
    is_plan_member_line,
    near_off_plan_detail,
    pair_beam_runs,
    parse_slab_thickness_definitions,
)
from cdm_ir.observations.line_kind import KIND_DASHED, line_kind
from cdm_ir.spatial.grids import GRID_UNIT
from cdm_ir.spatial.cells import (
    DEFAULT_MAX_GAP,
    DEFAULT_MIN_COVERAGE,
    AxisSegment,
    RectCell,
    _edge_coverage,
    axis_segment,
)

RULE_ID = "slab_identity"

#: 轮廓最小边长，滤掉梁双线夹缝。数值随文字/梁宽自适应时可再收。
MIN_OUTLINE_SIZE = 800.0
#: 编号到几何中心的最大偏心（相对短边）。
MARK_CENTER_RATIO = 0.35
#: 编号沿边线投影的放宽。
OUTLINE_ALONG_TOL = 80.0
#: 编号与边线的最小法向距离，避免把穿过文字的线当成边。
OUTLINE_CLEARANCE = 20.0
#: 板边贴轴号的容差（轴到板边通常隔半个梁宽）。
AXIS_SNAP_TOL = 400.0
#: 至少几块已成立的板才能形成边线画法共识。
STYLE_CONSENSUS_MIN = 2


@dataclass(frozen=True)
class SlabIdentity:
    """规则命中的一块板：正中编号 + 封闭轮廓 + 轴网开间。"""

    cell: RectCell
    mark: str
    mark_item: Mapping[str, Any]
    outline_style: str
    axis_bay: Mapping[str, Any]
    basis: str = RULE_ID


def type_mark_from_text(value: str) -> str:
    """板心类型编号。原位「号 + h=厚度」的号仍是身份，不是把这条字丢掉。"""

    text = re.sub(r"\s+", " ", str(value or "").strip())
    if not text:
        return ""
    if SLAB_MARK_RE.fullmatch(text):
        return text
    match = SLAB_THICKNESS_DEF_RE.fullmatch(text)
    return str(match.group("mark")) if match else ""


def stroke_kind(*tokens: str) -> str:
    """板边只区分虚/实。点划、双点划不是板边，也不当成虚线。"""

    return "dashed" if line_kind(*tokens) == KIND_DASHED else "solid"


def outline_handles(identity: SlabIdentity | Any) -> list[str]:
    """已成立板的轮廓边 handle。无号板不会进入这里。"""

    cell = getattr(identity, "cell", identity)
    return list(
        dict.fromkeys(
            str(handle)
            for source in getattr(cell, "source_refs", ()) or ()
            for handle in source.get("handles") or ()
            if handle
        )
    )


def outline_evidence_refs(identity: SlabIdentity | Any) -> list[str]:
    """已成立板轮廓边的规范证据。只回填，不发明编号。"""

    cell = getattr(identity, "cell", identity)
    refs: list[str] = []
    for source in getattr(cell, "source_refs", ()) or ():
        for ref in source.get("evidence_refs") or ():
            if ref:
                refs.append(str(ref))
        for handle in source.get("handles") or ():
            token = str(handle or "").strip()
            if not token:
                continue
            refs.append(token)
            refs.append(f"cad:{token}")
    return list(dict.fromkeys(refs))


def outline_segments(
    lines: Sequence[Any],
    *,
    style_by_handle: Mapping[str, str] | None = None,
) -> list[AxisSegment]:
    """把轴平行边线收成轮廓段。调用方决定哪些线进入梁架，规则不认图层名。"""

    styles = style_by_handle or {}
    segments: list[AxisSegment] = []
    for line in lines:
        handle = str(getattr(line, "handle", "") or "")
        layer_leaf = str(getattr(line, "layer_leaf", "") or "")
        evidence = list(getattr(line, "evidence_refs", ()) or ())
        if handle:
            evidence.extend((handle, f"cad:{handle}"))
        segment = axis_segment(
            line.start,
            line.end,
            source_ref={
                "handles": [handle] if handle else [],
                "evidence_refs": list(dict.fromkeys(item for item in evidence if item)),
                "style": styles.get(handle) or stroke_kind(layer_leaf),
                "layer_leaf": layer_leaf,
            },
        )
        if segment is not None:
            segments.append(segment)
    return segments


def mark_is_centered(
    point: Sequence[float],
    cell: RectCell,
    *,
    ratio: float = MARK_CENTER_RATIO,
) -> bool:
    """正中：沿宽、沿深各自不超过短边比例。细长板的号常沿长边略偏，不能用斜距/短边一刀切。"""

    if cell.width <= 0.0 or cell.depth <= 0.0:
        return False
    center = cell.center
    return (
        abs(float(point[0]) - center[0]) <= ratio * cell.width
        and abs(float(point[1]) - center[1]) <= ratio * cell.depth
    )


def identify_slabs(
    marks: Sequence[Mapping[str, Any]],
    segments: Sequence[AxisSegment],
    *,
    numeric_axes: Sequence[Mapping[str, Any]] = (),
    letter_axes: Sequence[Mapping[str, Any]] = (),
    min_size: float = MIN_OUTLINE_SIZE,
    center_ratio: float = MARK_CENTER_RATIO,
) -> list[SlabIdentity]:
    """执行板身份规则。无编号、不正中、边线不闭合、画法不合页共识的，都不成立。"""

    found: list[SlabIdentity] = []
    for item in marks:
        center = item.get("center_local") or item.get("center")
        if not isinstance(center, Sequence) or len(center) < 2:
            continue
        mark = type_mark_from_text(item.get("value") or "")
        if not mark:
            continue
        cell = closed_quad_around_point(center, segments, min_size=min_size)
        if cell is None or not mark_is_centered(center, cell, ratio=center_ratio):
            continue
        found.append(
            SlabIdentity(
                cell=cell,
                mark=mark,
                mark_item=item,
                outline_style=_cell_stroke_kind(cell, segments),
                axis_bay=axis_bay(cell, numeric_axes, letter_axes),
            )
        )

    consensus = _stroke_consensus(item.outline_style for item in found)
    if consensus is not None:
        found = [item for item in found if item.outline_style == consensus]

    grouped: dict[tuple[float, float, float, float], list[SlabIdentity]] = {}
    for item in found:
        key = (
            round(item.cell.x0, 1),
            round(item.cell.y0, 1),
            round(item.cell.x1, 1),
            round(item.cell.y1, 1),
        )
        grouped.setdefault(key, []).append(item)

    result: list[SlabIdentity] = []
    for items in grouped.values():
        if len({item.mark for item in items}) != 1:
            continue
        result.append(items[0])
    result.sort(key=lambda item: (item.cell.y0, item.cell.x0, item.mark))
    return result


def extend_slabs_with_member_outlines(
    established: Sequence[SlabIdentity],
    marks: Sequence[Mapping[str, Any]],
    segments: Sequence[AxisSegment],
    *,
    numeric_axes: Sequence[Mapping[str, Any]] = (),
    letter_axes: Sequence[Mapping[str, Any]] = (),
) -> list[SlabIdentity]:
    """已认定板保持不动；未占用的编号再用平面构件边补封闭四边形。"""

    occupied = list(established)
    leftover: list[Mapping[str, Any]] = []
    for item in marks:
        center = item.get("center_local") or item.get("center")
        if not isinstance(center, Sequence) or len(center) < 2:
            continue
        if any(_point_in_cell(center, slab.cell) for slab in occupied):
            continue
        leftover.append(item)
    extra = identify_slabs(
        leftover,
        segments,
        numeric_axes=numeric_axes,
        letter_axes=letter_axes,
    )
    styles = {
        slab.outline_style
        for slab in occupied
        if slab.outline_style in {"dashed", "solid"}
    }
    if len(styles) == 1:
        required = next(iter(styles))
        extra = [slab for slab in extra if slab.outline_style == required]
    merged = list(occupied)
    for slab in extra:
        if any(_cells_overlap(slab.cell, other.cell) for other in merged):
            continue
        merged.append(slab)
    merged.sort(key=lambda item: (item.cell.y0, item.cell.x0, item.mark))
    return merged


def collect_outline_handles(
    cell: RectCell,
    lines: Sequence[Any],
    *,
    tol: float = 8.0,
) -> list[str]:
    """已认定板四边上的全部边线 handle，含共线分段。"""

    return list(
        dict.fromkeys(
            str(getattr(line, "handle", "") or "")
            for line in _outline_edge_lines(cell, lines, tol=tol)
            if getattr(line, "handle", "")
        )
    )


def collect_outline_edge_refs(
    cell: RectCell,
    lines: Sequence[Any],
    *,
    tol: float = 8.0,
) -> list[str]:
    """已认定板四边上的规范证据，含共线分段与裸 handle。"""

    refs: list[str] = []
    for line in _outline_edge_lines(cell, lines, tol=tol):
        handle = str(getattr(line, "handle", "") or "")
        refs.extend(str(item) for item in (getattr(line, "evidence_refs", ()) or ()) if item)
        source_id = str(getattr(line, "source_record_id", "") or "")
        if source_id:
            refs.append(source_id)
        if handle:
            refs.append(handle)
            refs.append(f"cad:{handle}")
    return list(dict.fromkeys(refs))


def _outline_edge_lines(
    cell: RectCell,
    lines: Sequence[Any],
    *,
    tol: float,
) -> list[Any]:
    found: list[Any] = []
    seen: set[str] = set()
    for line in lines:
        key = str(
            getattr(line, "source_record_id", "")
            or getattr(line, "handle", "")
            or id(line)
        )
        if key in seen:
            continue
        segment = axis_segment(
            getattr(line, "start", None),
            getattr(line, "end", None),
            source_ref={},
        )
        if segment is None or not _segment_touches_cell_edge(segment, cell, tol=tol):
            continue
        seen.add(key)
        found.append(line)
    return found


def _point_in_cell(
    point: Sequence[float],
    cell: RectCell,
    *,
    inset: float = 20.0,
) -> bool:
    return (
        cell.x0 + inset <= float(point[0]) <= cell.x1 - inset
        and cell.y0 + inset <= float(point[1]) <= cell.y1 - inset
    )


def _cells_overlap(
    left: RectCell,
    right: RectCell,
    *,
    min_area: float = 40000.0,
) -> bool:
    x0 = max(left.x0, right.x0)
    y0 = max(left.y0, right.y0)
    x1 = min(left.x1, right.x1)
    y1 = min(left.y1, right.y1)
    if x1 - x0 <= 0.0 or y1 - y0 <= 0.0:
        return False
    return (x1 - x0) * (y1 - y0) >= min_area


def axis_bay(
    cell: RectCell,
    numeric: Sequence[Mapping[str, Any]],
    letter: Sequence[Mapping[str, Any]],
    *,
    snap_tol: float = AXIS_SNAP_TOL,
) -> dict[str, Any]:
    """开间：板落在哪两条竖轴、哪两条横轴之间。"""

    return {
        "numeric": _axis_pair(numeric, cell.x0, cell.x1, snap_tol=snap_tol),
        "letter": _axis_pair(letter, cell.y0, cell.y1, snap_tol=snap_tol),
    }


def closed_quad_around_point(
    point: Sequence[float],
    segments: Sequence[AxisSegment],
    *,
    min_size: float = MIN_OUTLINE_SIZE,
    along_tol: float = OUTLINE_ALONG_TOL,
    clearance: float = OUTLINE_CLEARANCE,
    max_gap: float = DEFAULT_MAX_GAP,
    min_coverage: float = DEFAULT_MIN_COVERAGE,
    nearest_per_side: int = 2,
) -> RectCell | None:
    """从编号向四边取最近的轴平行边，留下覆盖合格的最小封闭四边形。"""

    x, y = float(point[0]), float(point[1])
    horizontal = [
        item
        for item in segments
        if item.orientation == "h"
        and item.start - along_tol <= x <= item.end + along_tol
    ]
    vertical = [
        item
        for item in segments
        if item.orientation == "v"
        and item.start - along_tol <= y <= item.end + along_tol
    ]
    below = _nearest_positions(
        (item.position for item in horizontal if item.position < y - clearance),
        nearest_per_side,
        reverse=True,
    )
    above = _nearest_positions(
        (item.position for item in horizontal if item.position > y + clearance),
        nearest_per_side,
        reverse=False,
    )
    left = _nearest_positions(
        (item.position for item in vertical if item.position < x - clearance),
        nearest_per_side,
        reverse=True,
    )
    right = _nearest_positions(
        (item.position for item in vertical if item.position > x + clearance),
        nearest_per_side,
        reverse=False,
    )
    if not (below and above and left and right):
        return None

    best: RectCell | None = None
    for y0 in below:
        for y1 in above:
            if y1 - y0 < min_size:
                continue
            for x0 in left:
                for x1 in right:
                    if x1 - x0 < min_size:
                        continue
                    coverage = {
                        "bottom": _edge_coverage(
                            _spans_at(horizontal, y0), x0, x1, max_gap=max_gap
                        ),
                        "top": _edge_coverage(
                            _spans_at(horizontal, y1), x0, x1, max_gap=max_gap
                        ),
                        "left": _edge_coverage(
                            _spans_at(vertical, x0), y0, y1, max_gap=max_gap
                        ),
                        "right": _edge_coverage(
                            _spans_at(vertical, x1), y0, y1, max_gap=max_gap
                        ),
                    }
                    if any(value < min_coverage for value in coverage.values()):
                        continue
                    cell = RectCell(
                        x0=x0,
                        y0=y0,
                        x1=x1,
                        y1=y1,
                        edge_coverage={
                            key: round(value, 6) for key, value in coverage.items()
                        },
                        source_refs=tuple(
                            _cell_source_refs(horizontal, vertical, x0, y0, x1, y1)
                        ),
                    )
                    if best is None or cell.area < best.area:
                        best = cell
    return best


def _stroke_consensus(styles: Iterable[str]) -> str | None:
    counts = Counter(style for style in styles if style in {"dashed", "solid"})
    if not counts:
        return None
    kind, hits = counts.most_common(1)[0]
    if hits < STYLE_CONSENSUS_MIN or hits <= sum(counts.values()) - hits:
        return None
    return kind


def _cell_stroke_kind(cell: RectCell, segments: Sequence[AxisSegment]) -> str:
    styles = [
        str(segment.source_ref.get("style") or "")
        for segment in segments
        if _segment_touches_cell_edge(segment, cell)
    ]
    unique = {item for item in styles if item in {"dashed", "solid"}}
    if unique == {"dashed"}:
        return "dashed"
    if unique == {"solid"}:
        return "solid"
    return "mixed"


def _nearest_positions(
    values: Iterable[float],
    limit: int,
    *,
    reverse: bool,
) -> list[float]:
    unique = sorted({round(float(value), 3) for value in values}, reverse=reverse)
    return unique[: max(0, limit)]


def _spans_at(
    segments: Sequence[AxisSegment],
    position: float,
    *,
    tol: float = 6.0,
) -> list[tuple[float, float]]:
    return [
        (item.start, item.end)
        for item in segments
        if abs(item.position - position) <= tol
    ]


def _segment_touches_cell_edge(
    segment: AxisSegment,
    cell: RectCell,
    *,
    tol: float = 6.0,
) -> bool:
    if segment.orientation == "h":
        if abs(segment.position - cell.y0) > tol and abs(segment.position - cell.y1) > tol:
            return False
        return not (segment.end < cell.x0 or segment.start > cell.x1)
    if abs(segment.position - cell.x0) > tol and abs(segment.position - cell.x1) > tol:
        return False
    return not (segment.end < cell.y0 or segment.start > cell.y1)


def _cell_source_refs(
    horizontal: Sequence[AxisSegment],
    vertical: Sequence[AxisSegment],
    x0: float,
    y0: float,
    x1: float,
    y1: float,
) -> list[Mapping[str, Any]]:
    refs: list[Mapping[str, Any]] = []
    seen: set[int] = set()
    for members, low, high in (
        (horizontal, x0, x1),
        (vertical, y0, y1),
    ):
        for member in members:
            if member.end < low or member.start > high:
                continue
            if members is horizontal and abs(member.position - y0) > 6.0 and abs(member.position - y1) > 6.0:
                continue
            if members is vertical and abs(member.position - x0) > 6.0 and abs(member.position - x1) > 6.0:
                continue
            marker = id(member.source_ref)
            if marker in seen:
                continue
            seen.add(marker)
            refs.append(member.source_ref)
    return refs


def _axis_pair(
    axes: Sequence[Mapping[str, Any]],
    low: float,
    high: float,
    *,
    snap_tol: float,
) -> dict[str, Any]:
    ordered = [
        item
        for item in axes
        if item.get("position") is not None and item.get("label") not in {None, ""}
    ]
    if not ordered:
        return {"from": None, "to": None, "labels": []}
    start = max(
        (item for item in ordered if float(item["position"]) <= low + snap_tol),
        key=lambda item: float(item["position"]),
        default=None,
    )
    end = min(
        (item for item in ordered if float(item["position"]) >= high - snap_tol),
        key=lambda item: float(item["position"]),
        default=None,
    )
    labels = [str(item["label"]) for item in (start, end) if item is not None]
    return {
        "from": None if start is None else str(start["label"]),
        "to": None if end is None else str(end["label"]),
        "labels": labels,
    }

MANIFEST = {
    "id": "slab_extractor",
    "title": "板身份提取器",
    "discipline": "structure",
    "grammar_layer": "discipline_notation",
    "grammar_layers": ("discipline_notation", "gb_linework"),
    "depends_on": ("axis_extractor", "annotation_extractor", "beam_extractor"),
    "consumes": ("axis_extractor", "annotation_extractor", "beam_extractor"),
    "emits": "slab",
    "emits_artifact": "candidate_kind=slab",
    "code_paths": ("cdm_ir/disciplines/structure/extractors/slab.py",),
    "overlay": "slab_overlay_items",
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "identify_slabs",
}

def _slab_candidates(
    *,
    drawing_number: str,
    context: Mapping[str, Any],
    observation: Mapping[str, Any],
    anchor_lines: Sequence[ViewLine],
    revision_key: str,
    grid_index: Mapping[str, Any],
    coordinate_frame_ref: str,
    **shared: Any,
) -> list[dict[str, Any]]:
    """板平面：执行 slab_identity 规则，不按某张图写特例。"""
    from cdm_ir.observations import candidates as _c
    _view_matrix = _c._view_matrix
    _view_lines = _c._view_lines
    _inside_grid_envelope = _c._inside_grid_envelope
    _offset_view_lines = _c._offset_view_lines
    _view_text_items = _c._view_text_items
    _apply_matrix = _c._apply_matrix
    _line_style_by_handle = _c._line_style_by_handle
    _beam_runs_around_cell = _c._beam_runs_around_cell


    matrix = _view_matrix(grid_index, drawing_number)
    view_lines = _view_lines(
        context=context,
        matrix=None,
        layer_predicate=is_beam_edge_layer,
        revision_key=revision_key,
        grid_index=grid_index,
        coordinate_frame_ref=coordinate_frame_ref,
        **shared,
    )
    translation: Mapping[str, Any] | None = None
    if matrix is not None:
        local_lines = _view_lines(
            context=context,
            matrix=matrix,
            layer_predicate=is_beam_edge_layer,
            revision_key=revision_key,
            grid_index=grid_index,
            coordinate_frame_ref=coordinate_frame_ref,
            **shared,
        )
        coordinate_basis = "detected_view_transform"
        coordinates_resolved = True
        offset = None
    else:
        translation = derive_translation_from_perimeter(
            anchor_lines,
            view_lines,
        )
        if translation is not None:
            offset = (float(translation["dx"]), float(translation["dy"]))
            local_lines = [
                ViewLine(
                    handle=line.handle,
                    layer_leaf=line.layer_leaf,
                    start=(line.start[0] - offset[0], line.start[1] - offset[1]),
                    end=(line.end[0] - offset[0], line.end[1] - offset[1]),
                    source_record_id=line.source_record_id,
                    occurrence_id=line.occurrence_id,
                    cad_object_ref=line.cad_object_ref,
                    geometry_ref=line.geometry_ref,
                )
                for line in view_lines
            ]
            coordinate_basis = str(translation["basis"])
            coordinates_resolved = True
        else:
            local_lines = view_lines
            offset = None
            coordinate_basis = "unresolved_view_transform"
            coordinates_resolved = False

    raw_member_lines = _view_lines(
        context=context,
        matrix=None,
        layer_predicate=is_plan_member_line,
        revision_key=revision_key,
        grid_index=grid_index,
        coordinate_frame_ref=coordinate_frame_ref,
        include_open_polylines=True,
        **shared,
    )
    if matrix is not None:
        member_lines = _view_lines(
            context=context,
            matrix=matrix,
            layer_predicate=is_plan_member_line,
            revision_key=revision_key,
            grid_index=grid_index,
            coordinate_frame_ref=coordinate_frame_ref,
            include_open_polylines=True,
            **shared,
        )
    elif offset is not None:
        member_lines = _offset_view_lines(raw_member_lines, offset)
    else:
        member_lines = raw_member_lines

    runs, pairing_diagnostics = pair_beam_runs(local_lines)
    if coordinates_resolved:
        runs = [
            run for run in runs if _inside_grid_envelope(run.midpoint, grid_index)
        ]

    text_items = _view_text_items(
        context,
        shared["objects"],
        shared["occurrences_by_object"],
        revision_key,
    )
    if offset is not None:
        for item in text_items:
            item["center_local"] = (
                item["center"][0] - offset[0],
                item["center"][1] - offset[1],
            )
    elif matrix is not None:
        for item in text_items:
            transformed = _apply_matrix((*item["center"], 0.0), matrix)
            item["center_local"] = (transformed[0], transformed[1])
    else:
        for item in text_items:
            item["center_local"] = tuple(item["center"])
    thickness_definitions = parse_slab_thickness_definitions(text_items)
    top_default_note = find_slab_top_default_note(text_items)
    detail_centers = detail_title_centers(text_items)
    instance_marks = [
        item
        for item in text_items
        if type_mark_from_text(item["value"])
        and (
            not coordinates_resolved
            or _inside_grid_envelope(item["center_local"], grid_index)
        )
        and not near_off_plan_detail(item["center_local"], detail_centers)
    ]
    style_by_handle = _line_style_by_handle(shared["objects"])
    segments = outline_segments(
        local_lines,
        style_by_handle=style_by_handle,
    )
    numeric_axes = list((grid_index.get("axes") or {}).get("numeric") or [])
    letter_axes = list((grid_index.get("axes") or {}).get("letter") or [])
    bindings = identify_slabs(
        instance_marks,
        segments,
        numeric_axes=numeric_axes,
        letter_axes=letter_axes,
    )
    member_segments = outline_segments(
        member_lines,
        style_by_handle=style_by_handle,
    )
    bindings = extend_slabs_with_member_outlines(
        bindings,
        instance_marks,
        member_segments,
        numeric_axes=numeric_axes,
        letter_axes=letter_axes,
    )

    result: list[dict[str, Any]] = []
    for binding in bindings:
        if coordinates_resolved and not _inside_grid_envelope(
            binding.cell.center, grid_index
        ):
            continue
        nearby_runs = _beam_runs_around_cell(binding.cell, runs)
        axis_bay = binding.axis_bay
        result.append(
            _slab_candidate_record(
                revision_key=revision_key,
                drawing_number=drawing_number,
                context=context,
                observation=observation,
                coordinate_frame_ref=coordinate_frame_ref,
                grid_index=grid_index,
                cell=binding.cell,
                mark=binding.mark,
                mark_items=[binding.mark_item],
                thickness=thickness_definitions.get(binding.mark),
                top_default_note=top_default_note,
                coordinates_resolved=coordinates_resolved,
                coordinate_basis=coordinate_basis,
                translation=translation,
                outline_lines=member_lines,
                diagnostics={
                    "pairing": pairing_diagnostics,
                    "outline_style": binding.outline_style,
                    "axis_bay": axis_bay,
                    "bounding_beam_run_count": len(nearby_runs),
                },
            )
        )
    return result


def _slab_candidate_record(
    *,
    revision_key: str,
    drawing_number: str,
    context: Mapping[str, Any],
    observation: Mapping[str, Any],
    coordinate_frame_ref: str,
    grid_index: Mapping[str, Any],
    cell: Any,
    mark: str | None,
    mark_items: Sequence[Mapping[str, Any]],
    thickness: Mapping[str, Any] | None,
    top_default_note: Mapping[str, Any] | None,
    coordinates_resolved: bool,
    coordinate_basis: str,
    translation: Mapping[str, Any] | None,
    outline_lines: Sequence[ViewLine] = (),
    diagnostics: Mapping[str, Any],
) -> dict[str, Any]:
    from cdm_ir.observations import candidates as _c
    _ordered_refs = _c._ordered_refs
    overlay_insert_source_refs = _c.overlay_insert_source_refs
    _candidate_id = _c._candidate_id
    _clean = _c._clean
    _digest = _c._digest
    _nearest_grid_location = _c._nearest_grid_location
    _candidate_completeness = _c._candidate_completeness
    _outline_handles_of = globals()["outline_handles"]

    cell_evidence = _ordered_refs(
        (
            *outline_evidence_refs(cell),
            *collect_outline_edge_refs(cell, outline_lines),
        )
    )
    outline_handle_list = list(
        dict.fromkeys(
            (
                *_outline_handles_of(cell),
                *collect_outline_handles(cell, outline_lines),
            )
        )
    )
    mark_evidence = _ordered_refs(
        ref
        for item in mark_items
        for ref in (
            str(item.get("source_record_id") or ""),
            str(item.get("occurrence_id") or ""),
            *overlay_insert_source_refs(
                str(item.get("occurrence_id") or ""),
                revision_key,
            ),
        )
        if ref
    )
    outline_handles = {str(handle).upper() for handle in outline_handle_list}
    outline_overlay_refs = _ordered_refs(
        ref
        for line in outline_lines
        if str(getattr(line, "handle", "") or "").upper() in outline_handles
        for ref in overlay_insert_source_refs(
            str(getattr(line, "occurrence_id", "") or ""),
            revision_key,
        )
    )
    member_marks = (
        [
            {
                "value": mark,
                "role": "slab_mark",
                "basis": "mark_text_centered_in_closed_outline_quad",
                "confidence": 1.0,
                "evidence_refs": list(mark_evidence),
            }
        ]
        if mark
        else []
    )
    thickness_candidate = None
    if thickness is not None:
        thickness_candidate = {
            "value_mm": float(thickness["thickness_mm"]),
            "source_text": thickness.get("source_text"),
            "basis": "sheet_slab_thickness_definition_text",
            "evidence_refs": list(thickness.get("evidence_refs") or ()),
        }
    level_scope = dict(observation.get("level_scope") or {})
    center = cell.center
    grid_location = _nearest_grid_location(
        revision_key,
        center if coordinates_resolved else None,
        grid_index,
    )
    evidence_refs = _ordered_refs(
        (
            *cell_evidence,
            *mark_evidence,
            *outline_overlay_refs,
            *(thickness_candidate or {}).get("evidence_refs", ()),
            *((top_default_note or {}).get("evidence_refs") or ()),
            *((translation or {}).get("evidence_refs") or ()),
        )
    )
    missing_parameters = [
        name
        for name, present in (
            ("thickness", thickness_candidate is not None),
            ("top_elevation", level_scope.get("status") == "resolved"),
        )
        if not present
    ]
    candidate_id = (
        f"candidate-group:{revision_key}:{drawing_number.lower()}:slab:"
        f"{_digest(json.dumps([round(value, 1) for value in (cell.x0, cell.y0, cell.x1, cell.y1)]))}"
    )
    return {
        "schema_version": "0.1.0",
        "object_type": "CandidateGroup",
        "candidate_group_id": candidate_id,
        "revision": 1,
        "candidate_kind": "slab",
        "observation_ref": observation["observation_id"],
        "sheet_ref": context["sheet_id"],
        "view_ref": context["view_id"],
        "view_placement_ref": (
            f"view-placement:{revision_key}:{drawing_number.lower()}:building"
        ),
        "source_coordinate_frame_ref": context["coordinate_frame_ref"],
        "coordinate_frame_ref": (
            coordinate_frame_ref
            if coordinates_resolved
            else context["coordinate_frame_ref"]
        ),
        "source_bbox": None,
        "bbox": [
            _clean(cell.x0),
            _clean(cell.y0),
            _clean(cell.x1),
            _clean(cell.y1),
        ],
        "center": [_clean(center[0]), _clean(center[1]), 0.0],
        "center_local": (
            [_clean(center[0]), _clean(center[1]), 0.0]
            if coordinates_resolved
            else None
        ),
        "length_unit": GRID_UNIT if coordinates_resolved else None,
        "geometry_refs": [
            {
                "source_record_id": ref,
            }
            for ref in cell_evidence
            if ref.startswith("source-record:")
        ],
        "outline_handles": outline_handle_list,
        "evidence_refs": list(evidence_refs),
        "profile_candidate": {
            "kind": "rectangle",
            "width": _clean(cell.width),
            "depth": _clean(cell.depth),
            "diameter": None,
            "unit": "mm",
            "basis": "closed_outline_quad_around_centered_mark",
            "evidence_refs": list(cell_evidence),
        },
        "boundary_candidate": {
            "shape": "rectangle",
            "bbox": [
                _clean(cell.x0),
                _clean(cell.y0),
                _clean(cell.x1),
                _clean(cell.y1),
            ],
            "edge_coverage": dict(cell.edge_coverage),
            "unit": GRID_UNIT if coordinates_resolved else None,
            "basis": "closed_outline_quad_around_centered_mark",
            "evidence_refs": list(cell_evidence),
        },
        "thickness_candidate": thickness_candidate,
        "top_elevation_default_note": dict(top_default_note or {}) or None,
        "member_mark_candidates": member_marks,
        "label_assignment_ref": None,
        "label_assignment_status": None,
        "grid_location_candidate": {
            **grid_location,
            "axis_bay": diagnostics.get("axis_bay"),
        },
        "level_scope": level_scope,
        "material_candidate": None,
        "recognition_basis": {
            "method": RULE_ID,
            "outline_style": diagnostics.get("outline_style"),
            "axis_bay": diagnostics.get("axis_bay"),
            "bounding_beam_run_count": diagnostics.get("bounding_beam_run_count"),
            "coordinate_basis": coordinate_basis,
            "translation": (
                {
                    "dx": translation["dx"],
                    "dy": translation["dy"],
                    "residual_x": translation["residual_x"],
                    "residual_y": translation["residual_y"],
                }
                if translation
                else None
            ),
            "contained_mark_text_count": len(mark_items),
            "diagnostics": dict(diagnostics),
            "fixed_handle_seed_used": False,
        },
        "confidence": {
            "score": None,
            "status": "deterministic_rule_anchored_not_calibrated",
            "geometry": 1.0,
            "coordinate": 1.0 if coordinates_resolved else None,
            "member_mark": 1.0 if member_marks else None,
        },
        "geometry_confidence": 1.0,
        "profile_confidence": 1.0,
        "grid_confidence": (
            1.0
            if grid_location.get("status") == "resolved_nearest_grid_intersection"
            else None
        ),
        "completeness": {
            "source_geometry": "complete",
            "profile": "complete",
            "plan_coordinate": "complete" if coordinates_resolved else "missing",
            "grid_location": "complete" if coordinates_resolved else "missing",
            "member_mark": "complete" if member_marks else "missing",
            "level_scope": (
                "complete" if level_scope.get("status") == "resolved" else "missing"
            ),
            "material": "missing",
            "vertical_parameters": (
                "complete" if not missing_parameters else "missing"
            ),
        },
        "parameter_requirements": {
            "required_for_true_3d": ["thickness", "top_elevation"],
            "missing": missing_parameters,
            "status": (
                "complete" if not missing_parameters else "parameters_incomplete"
            ),
        },
        "status": "evidence_anchored_candidate",
    }


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[Any]:
    """给效果展示器：每块已提取板一个世界坐标矩形。不交板号。"""

    from cdm_ir.disciplines.structure.extractors.preview import slab_preview_geometry

    return slab_preview_geometry(observation, sheet=sheet)
