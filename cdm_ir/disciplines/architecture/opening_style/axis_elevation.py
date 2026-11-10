"""轴立面 Path A：外框底相对层高三角尖得 sill。

R1 图名拼字拆视口；R2 层高 Y = LINE 等腰直角三角尖端（按页量符号几何）；
R3 极大矩形对非冲突表尺寸；R4 框底对唯一下层高线；R5 只走 Path A；
R6 构件标高不反推；R7 冲突号永不赋 sill。禁止就近，禁止剖面广播，禁止 900。
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from cdm_ir.evidence.compat import texts_from_sheet
from cdm_ir.spatial.axis_geometry import bbox as coerce_bbox

ELEVATION_SHEETS = ("E01", "E02")
SIZE_TOL_MM = 8.0
TIP_MERGE_MM = 1.0
RIGHT_ANGLE_COS = 0.08
PAPER_TITLE_BELOW_MM = 5.0
PAPER_TITLE_GAP_MM = 20.0
PAPER_AXIS_SQUARE_MM = (7.5, 10.5)
VALUE_ABS_MAX_M = 30.0
SILL_ORIGIN = "axis_elevation_object_end"
SILL_STATUS_EVIDENCED = "evidenced"
SILL_STATUS_UNRESOLVED = "unresolved"

# 层名由注写值闭集，不是图层名。
STOREY_BY_VALUE_M = {
    0.0: "一层",
    4.5: "二层",
    8.4: "屋顶",
    9.0: "女儿墙",
    -6.5: "地下一层",
}

ELEV_PREFIX_RE = re.compile(r"^(?:%%P|±)\s*([-+−]?\d+(?:\.\d+)?)$", re.IGNORECASE)
ELEV_PLAIN_RE = re.compile(r"^([-+−]?\d+\.\d{2,3})$")
AXIS_TOKEN_RE = re.compile(r"^(?:[A-Z]|[1-9]\d{0,2})$", re.IGNORECASE)
SECTION_CUT_RE = re.compile(r"^([1-9]\d{0,2})-([1-9]\d{0,2})$")
TILDE_MARKS = frozenset({"～", "~", "˜"})


@dataclass(frozen=True)
class Viewport:
    drawing_number: str
    kind: str
    title: str
    title_y: float
    y_min: float
    y_max: float
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class Triangle:
    tip: tuple[float, float]
    base_y: float
    height_mm: float
    tip_up: bool
    x0: float
    x1: float
    legs: tuple[str, str]


@dataclass
class StoreyLine:
    storey: str
    value_m: float
    y: float
    outdoor: bool
    evidence: list[str] = field(default_factory=list)


@dataclass
class OuterFrame:
    source: str
    handle: str
    bbox: tuple[float, float, float, float]
    width_mm: float
    height_mm: float
    bottom_y: float
    size_mark: str
    evidence: list[str] = field(default_factory=list)


def collect_axis_elevation_sills(
    presenter: Any,
    schedules: Sequence[Mapping[str, Any]],
    *,
    conflict_marks: Sequence[str] = (),
) -> dict[str, Any]:
    """从 E01/E02 产出 Path A ``(mark, storey, sill_mm, evidence)``。"""

    blocked = {str(item) for item in conflict_marks if item}
    unique_sizes = _unique_schedule_sizes(schedules, blocked)
    bindings: list[dict[str, Any]] = []
    symbol_geometry: dict[str, dict[str, float]] = {}
    viewports_out: list[dict[str, Any]] = []
    if presenter is None:
        return _empty_payload(unique_sizes, blocked)
    for drawing in ELEVATION_SHEETS:
        try:
            sheet = presenter.sheet(drawing)
        except (OSError, FileNotFoundError, json.JSONDecodeError, ValueError, KeyError):
            continue
        texts = texts_from_sheet(sheet)
        scale = float(sheet.scale_denom or 100.0)
        viewports = _assemble_viewports(texts, sheet.view_bbox, scale, drawing)
        lines = _segment_lines(sheet)
        triangles = _isosceles_right_triangles(lines)
        page_tip, page_hbar = _measure_symbol_geometry(triangles, texts)
        if page_tip is not None:
            symbol_geometry[drawing] = {
                "tip_height_mm": page_tip,
                "hbar_offset_mm": page_hbar if page_hbar is not None else 0.0,
            }
        elev_texts = _elevation_texts(texts)
        for viewport in viewports:
            viewports_out.append(
                {
                    "drawing_number": drawing,
                    "kind": viewport.kind,
                    "title": viewport.title,
                    "y_min": viewport.y_min,
                    "y_max": viewport.y_max,
                    "evidence_refs": list(viewport.evidence),
                }
            )
            storeys = _storey_lines(
                viewport,
                elev_texts,
                triangles,
                page_tip,
                page_hbar,
            )
            frames = _outer_frames(sheet, viewport, unique_sizes, scale, lines)
            if viewport.kind != "axis_elevation":
                continue
            bindings.extend(_path_a_bindings(viewport, storeys, frames, blocked))
    bindings.sort(key=lambda item: (item.get("mark") or "", item.get("storey") or ""))
    return {
        "bindings": bindings,
        "viewports": viewports_out,
        "symbol_geometry": symbol_geometry,
        "conflict_marks": sorted(blocked),
        "unique_size_marks": sorted({mark for mark, _ in unique_sizes.values()}),
        "sill_origin": SILL_ORIGIN,
        "path": "A",
    }


def binding_lookup(payload: Mapping[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for item in payload.get("bindings") or ():
        if str(item.get("status") or "") != "bound":
            continue
        mark = str(item.get("mark") or "")
        storey = str(item.get("storey") or "")
        if mark and storey and item.get("sill_mm") is not None:
            found[(mark, storey)] = dict(item)
    return found


def parse_elevation_value(value: Any) -> float | None:
    text = unicodedata.normalize("NFKC", str(value or "")).strip().replace("−", "-")
    if not text:
        return None
    match = ELEV_PREFIX_RE.fullmatch(text) or ELEV_PLAIN_RE.fullmatch(text)
    if match is None:
        return None
    raw = match.group(1)
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    if abs(number) > VALUE_ABS_MAX_M:
        return None
    return number


def storey_label_for_value(value_m: float) -> str | None:
    for key, label in STOREY_BY_VALUE_M.items():
        if abs(value_m - key) <= 1e-3:
            return label
    return None


def _empty_payload(
    unique_sizes: Mapping[tuple[int, int], tuple[str, tuple[float, float]]],
    blocked: set[str],
) -> dict[str, Any]:
    return {
        "bindings": [],
        "viewports": [],
        "symbol_geometry": {},
        "conflict_marks": sorted(blocked),
        "unique_size_marks": sorted({mark for mark, _ in unique_sizes.values()}),
        "sill_origin": SILL_ORIGIN,
        "path": "A",
    }


def _unique_schedule_sizes(
    schedules: Sequence[Mapping[str, Any]],
    blocked: set[str],
) -> dict[tuple[int, int], tuple[str, tuple[float, float]]]:
    grouped: dict[tuple[int, int], list[tuple[str, float, float]]] = defaultdict(list)
    for row in schedules:
        mark = str(row.get("mark") or "")
        if not mark or mark in blocked:
            continue
        width = _float_or_none(row.get("width_mm"))
        height = _float_or_none(row.get("height_mm"))
        if width is None or height is None:
            continue
        grouped[(int(round(width)), int(round(height)))].append((mark, width, height))
    unique: dict[tuple[int, int], tuple[str, tuple[float, float]]] = {}
    for key, rows in grouped.items():
        marks = {item[0] for item in rows}
        if len(marks) != 1:
            continue
        mark, width, height = rows[0]
        unique[key] = (mark, (width, height))
    return unique


def _assemble_viewports(
    texts: Sequence[Mapping[str, Any]],
    view_bbox: Sequence[float] | None,
    scale: float,
    drawing: str,
) -> list[Viewport]:
    view = coerce_bbox(view_bbox)
    pad = PAPER_TITLE_BELOW_MM * scale
    gap = PAPER_TITLE_GAP_MM * scale
    found: list[Viewport] = []
    for item in texts:
        value = str(item.get("value") or "").strip()
        if value.count("轴立面图") > 1 or ("轴立面图" in value and "剖面图" in value):
            continue
        if value != "轴立面图":
            continue
        handle = str(item.get("handle") or "")
        xy = _xy(item.get("center"))
        if xy is None:
            continue
        tildes = [
            other
            for other in texts
            if str(other.get("value") or "").strip() in TILDE_MARKS
            and _xy(other.get("center")) is not None
            and abs(_xy(other.get("center"))[1] - xy[1]) <= 2.0
            and _xy(other.get("center"))[0] < xy[0]
            and xy[0] - _xy(other.get("center"))[0] <= 2500.0
        ]
        if len(tildes) != 1:
            continue
        tilde = tildes[0]
        txy = _xy(tilde.get("center"))
        left = _unique_axis_token(texts, txy, side="left")
        right = _unique_axis_token(texts, txy, side="right", x_max=xy[0])
        if left is None or right is None:
            continue
        title_y = txy[1]
        evidence = _text_evidence(left, tilde, right, item)
        found.append(
            Viewport(
                drawing_number=drawing,
                kind="axis_elevation",
                title=f"{left['value']}～{right['value']}轴立面图",
                title_y=title_y,
                y_min=title_y - pad,
                y_max=title_y,
                evidence=evidence,
            )
        )
    for item in texts:
        value = str(item.get("value") or "").strip()
        if value != "剖面图":
            continue
        xy = _xy(item.get("center"))
        if xy is None:
            continue
        cuts = [
            other
            for other in texts
            if SECTION_CUT_RE.fullmatch(str(other.get("value") or "").strip())
            and _xy(other.get("center")) is not None
            and abs(_xy(other.get("center"))[1] - xy[1]) <= 2.0
            and _xy(other.get("center"))[0] < xy[0]
            and xy[0] - _xy(other.get("center"))[0] <= 2500.0
        ]
        if len(cuts) != 1:
            continue
        cut = cuts[0]
        cxy = _xy(cut.get("center"))
        found.append(
            Viewport(
                drawing_number=drawing,
                kind="section",
                title=f"{cut['value']}剖面图",
                title_y=cxy[1],
                y_min=cxy[1] - pad,
                y_max=cxy[1],
                evidence=_text_evidence(cut, item),
            )
        )
    found.sort(key=lambda item: item.title_y, reverse=True)
    sheet_top = view[3] if view is not None else found[0].title_y + 20000.0 if found else 0.0
    resolved: list[Viewport] = []
    previous_title_y: float | None = None
    for item in found:
        y_max = sheet_top if previous_title_y is None else previous_title_y - gap
        resolved.append(
            Viewport(
                drawing_number=item.drawing_number,
                kind=item.kind,
                title=item.title,
                title_y=item.title_y,
                y_min=item.y_min,
                y_max=y_max,
                evidence=item.evidence,
            )
        )
        previous_title_y = item.title_y
    return resolved


def _unique_axis_token(
    texts: Sequence[Mapping[str, Any]],
    tilde_xy: tuple[float, float],
    *,
    side: str,
    x_max: float | None = None,
) -> Mapping[str, Any] | None:
    hits: list[tuple[float, Mapping[str, Any]]] = []
    for item in texts:
        value = str(item.get("value") or "").strip()
        if not AXIS_TOKEN_RE.fullmatch(value):
            continue
        xy = _xy(item.get("center"))
        if xy is None or abs(xy[1] - tilde_xy[1]) > 150.0:
            continue
        if side == "left":
            if xy[0] >= tilde_xy[0] or tilde_xy[0] - xy[0] > 1200.0:
                continue
        else:
            if xy[0] <= tilde_xy[0]:
                continue
            if x_max is not None and xy[0] >= x_max:
                continue
            if xy[0] - tilde_xy[0] > 1200.0:
                continue
        hits.append((abs(xy[0] - tilde_xy[0]), item))
    hits.sort(key=lambda item: item[0])
    if not hits:
        return None
    nearest = hits[0][0]
    close = [item for dist, item in hits if abs(dist - nearest) <= 2.0]
    if len(close) != 1:
        return None
    return close[0]


def _segment_lines(sheet: Any) -> list[tuple[str, float, float, float, float]]:
    found: list[tuple[str, float, float, float, float]] = []
    for record in sheet.paths():
        geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
        if geometry.get("type") != "Segment":
            continue
        start = _xy(geometry.get("start"))
        end = _xy(geometry.get("end"))
        if start is None or end is None:
            continue
        found.append(
            (
                str(record.get("handle") or ""),
                start[0],
                start[1],
                end[0],
                end[1],
            )
        )
    return found


def _isosceles_right_triangles(
    lines: Sequence[tuple[str, float, float, float, float]],
) -> list[Triangle]:
    short: list[tuple[str, float, float, float, float, float]] = []
    for handle, x0, y0, x1, y1 in lines:
        length = math.hypot(x1 - x0, y1 - y0)
        if 200.0 < length < 800.0:
            short.append((handle, x0, y0, x1, y1, length))
    found: list[Triangle] = []
    seen: set[tuple[str, str]] = set()
    for i, (h1, ax, ay, bx, by, len1) in enumerate(short):
        pts1 = ((ax, ay), (bx, by))
        for h2, cx, cy, dx, dy, len2 in short[i + 1 :]:
            if abs(len1 - len2) > 2.0:
                continue
            pts2 = ((cx, cy), (dx, dy))
            shared = None
            other1 = other2 = None
            for p in pts1:
                for q in pts2:
                    if abs(p[0] - q[0]) <= 1.0 and abs(p[1] - q[1]) <= 1.0:
                        shared = p
            if shared is None:
                continue
            other1 = pts1[1] if abs(pts1[0][0] - shared[0]) <= 1.0 and abs(pts1[0][1] - shared[1]) <= 1.0 else pts1[0]
            other2 = pts2[1] if abs(pts2[0][0] - shared[0]) <= 1.0 and abs(pts2[0][1] - shared[1]) <= 1.0 else pts2[0]
            if abs(other1[1] - other2[1]) > 2.0:
                continue
            v1 = (other1[0] - shared[0], other1[1] - shared[1])
            v2 = (other2[0] - shared[0], other2[1] - shared[1])
            n1 = math.hypot(*v1)
            n2 = math.hypot(*v2)
            if n1 < 1.0 or n2 < 1.0:
                continue
            cos = (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)
            if abs(cos) > RIGHT_ANGLE_COS:
                continue
            base_y = (other1[1] + other2[1]) / 2.0
            height = abs(shared[1] - base_y)
            if height < 50.0:
                continue
            base_w = abs(other1[0] - other2[0])
            if abs(base_w - 2.0 * height) > SIZE_TOL_MM:
                continue
            if abs(n1 - height * math.sqrt(2.0)) > SIZE_TOL_MM:
                continue
            key = tuple(sorted((h1, h2)))
            if key in seen:
                continue
            seen.add(key)
            found.append(
                Triangle(
                    tip=(shared[0], shared[1]),
                    base_y=base_y,
                    height_mm=height,
                    tip_up=shared[1] > base_y,
                    x0=min(other1[0], other2[0]),
                    x1=max(other1[0], other2[0]),
                    legs=key,
                )
            )
    return found


def _measure_symbol_geometry(
    triangles: Sequence[Triangle],
    texts: Sequence[Mapping[str, Any]],
) -> tuple[float | None, float | None]:
    if not triangles:
        return None, None
    tip_mode = _mode_mm([item.height_mm for item in triangles])
    page_triangles = [item for item in triangles if abs(item.height_mm - tip_mode) <= 2.0]
    offsets: list[float] = []
    for text in _elevation_texts(texts):
        xy = _xy(text.get("center"))
        if xy is None:
            continue
        near = [
            tri
            for tri in page_triangles
            if abs(tri.tip[0] - xy[0]) <= 2500.0 and 40.0 <= abs(xy[1] - tri.base_y) <= 250.0
        ]
        if len({round(item.base_y, 1) for item in near}) != 1:
            continue
        offsets.append(xy[1] - near[0].base_y)
    hbar_mode = _mode_mm(offsets) if offsets else None
    return tip_mode, hbar_mode


def _elevation_texts(texts: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for item in texts:
        value = parse_elevation_value(item.get("value"))
        if value is None:
            continue
        xy = _xy(item.get("center"))
        if xy is None:
            continue
        found.append({**dict(item), "elev_m": value, "center": xy})
    return found


def _storey_lines(
    viewport: Viewport,
    elev_texts: Sequence[Mapping[str, Any]],
    triangles: Sequence[Triangle],
    page_tip: float | None,
    page_hbar: float | None,
) -> list[StoreyLine]:
    if page_tip is None:
        return []
    page_triangles = [item for item in triangles if abs(item.height_mm - page_tip) <= 2.0]
    bound: list[tuple[float, Triangle, Mapping[str, Any]]] = []
    for text in elev_texts:
        xy = text["center"]
        if not viewport.y_min - 50.0 <= xy[1] <= viewport.y_max + 50.0:
            continue
        hits: list[Triangle] = []
        for tri in page_triangles:
            if abs(tri.tip[0] - xy[0]) > 2500.0:
                continue
            offset = xy[1] - tri.base_y
            if page_hbar is not None:
                if abs(offset - page_hbar) > 2.0:
                    continue
            elif not (40.0 <= abs(offset) <= 250.0):
                continue
            hits.append(tri)
        tip_ys = {round(item.tip[1], 1) for item in hits}
        if len(tip_ys) != 1:
            continue
        bound.append((text["elev_m"], hits[0], text))
    zeros = [
        (value, tri, text)
        for value, tri, text in bound
        if abs(value) <= 1e-6 and not tri.tip_up
    ]
    zero_tip_y = _mode_mm([tri.tip[1] for _, tri, _ in zeros]) if zeros else None
    lines: list[StoreyLine] = []
    for value, tri, text in bound:
        outdoor = False
        if tri.tip_up and zero_tip_y is not None:
            delta = abs(tri.tip[1] - zero_tip_y)
            if abs(delta - abs(value) * 1000.0) <= 2.0:
                outdoor = True
        label = storey_label_for_value(value)
        if outdoor or label is None:
            continue
        lines.append(
            StoreyLine(
                storey=label,
                value_m=value,
                y=tri.tip[1],
                outdoor=False,
                evidence=list(_text_evidence(text)) + [f"cad:{leg}" for leg in tri.legs if leg],
            )
        )
    merged: dict[tuple[str, int], StoreyLine] = {}
    for item in lines:
        key = (item.storey, int(round(item.y)))
        current = merged.get(key)
        if current is None:
            merged[key] = item
            continue
        current.evidence.extend(item.evidence)
    found = list(merged.values())
    found.sort(key=lambda item: item.y)
    compact: list[StoreyLine] = []
    for item in found:
        if compact and compact[-1].storey == item.storey and abs(compact[-1].y - item.y) <= TIP_MERGE_MM:
            compact[-1].evidence.extend(item.evidence)
            continue
        compact.append(item)
    compact.sort(key=lambda item: item.y)
    return compact


def _outer_frames(
    sheet: Any,
    viewport: Viewport,
    unique_sizes: Mapping[tuple[int, int], tuple[str, tuple[float, float]]],
    scale: float,
    lines: Sequence[tuple[str, float, float, float, float]],
) -> list[OuterFrame]:
    frames: list[OuterFrame] = []
    for record in sheet.inserts():
        box = coerce_bbox(record.get("bbox"))
        frame = _frame_from_box(
            box,
            viewport,
            unique_sizes,
            scale,
            source="insert",
            handle=str(record.get("handle") or ""),
            evidence=_record_evidence(record),
        )
        if frame is not None:
            frames.append(frame)
    for record in sheet.polylines():
        box = coerce_bbox(record.get("bbox"))
        geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
        source = "polyline_open" if not geometry.get("closed") else "polyline_closed"
        frame = _frame_from_box(
            box,
            viewport,
            unique_sizes,
            scale,
            source=source,
            handle=str(record.get("handle") or ""),
            evidence=_record_evidence(record),
        )
        if frame is not None:
            frames.append(frame)
    frames.extend(_line_rectangles(lines, viewport, unique_sizes, scale))
    return _prefer_insert_frames(frames)


def _frame_from_box(
    box: tuple[float, float, float, float] | None,
    viewport: Viewport,
    unique_sizes: Mapping[tuple[int, int], tuple[str, tuple[float, float]]],
    scale: float,
    *,
    source: str,
    handle: str,
    evidence: Sequence[str],
) -> OuterFrame | None:
    if box is None:
        return None
    width = box[2] - box[0]
    height = box[3] - box[1]
    if width <= SIZE_TOL_MM or height <= SIZE_TOL_MM:
        return None
    mid_y = (box[1] + box[3]) / 2.0
    if not viewport.y_min <= mid_y <= viewport.y_max:
        return None
    if _paper_axis_square(width, height, scale):
        return None
    hit = _match_unique_size(width, height, unique_sizes)
    if hit is None:
        return None
    mark, _size = hit
    return OuterFrame(
        source=source,
        handle=handle,
        bbox=(box[0], box[1], box[2], box[3]),
        width_mm=width,
        height_mm=height,
        bottom_y=box[1],
        size_mark=mark,
        evidence=list(evidence),
    )


def _line_rectangles(
    lines: Sequence[tuple[str, float, float, float, float]],
    viewport: Viewport,
    unique_sizes: Mapping[tuple[int, int], tuple[str, tuple[float, float]]],
    scale: float,
) -> list[OuterFrame]:
    found: list[OuterFrame] = []
    local = [
        item
        for item in lines
        if viewport.y_min - 50.0 <= min(item[2], item[4]) and max(item[2], item[4]) <= viewport.y_max + 50.0
    ]
    for (_key, (mark, (width, height))) in unique_sizes.items():
        horiz = [
            (handle, min(x0, x1), max(x0, x1), (y0 + y1) / 2.0)
            for handle, x0, y0, x1, y1 in local
            if abs(y1 - y0) <= 1.0 and abs(abs(x1 - x0) - width) <= SIZE_TOL_MM
        ]
        if not horiz or len(horiz) > 80:
            continue
        for i, a in enumerate(horiz):
            for b in horiz[i + 1 :]:
                if abs(abs(a[3] - b[3]) - height) > SIZE_TOL_MM:
                    continue
                x0 = max(a[1], b[1])
                x1 = min(a[2], b[2])
                if abs((x1 - x0) - width) > SIZE_TOL_MM * 2:
                    continue
                y0, y1 = sorted((a[3], b[3]))
                box = (x0, y0, x1, y1)
                frame = _frame_from_box(
                    box,
                    viewport,
                    unique_sizes,
                    scale,
                    source="line_quad",
                    handle=f"{a[0]}+{b[0]}",
                    evidence=[f"cad:{a[0]}", f"cad:{b[0]}"],
                )
                if frame is not None and frame.size_mark == mark:
                    found.append(frame)
    return found


def _prefer_insert_frames(frames: Sequence[OuterFrame]) -> list[OuterFrame]:
    inserts = [item for item in frames if item.source == "insert"]
    kept: list[OuterFrame] = list(inserts)
    for item in frames:
        if item.source == "insert":
            continue
        if any(_same_place(item, other) for other in inserts):
            continue
        if any(_same_place(item, other) for other in kept):
            continue
        kept.append(item)
    return kept


def _same_place(left: OuterFrame, right: OuterFrame) -> bool:
    lcx = (left.bbox[0] + left.bbox[2]) / 2.0
    lcy = (left.bbox[1] + left.bbox[3]) / 2.0
    rcx = (right.bbox[0] + right.bbox[2]) / 2.0
    rcy = (right.bbox[1] + right.bbox[3]) / 2.0
    return (
        abs(lcx - rcx) <= SIZE_TOL_MM
        and abs(lcy - rcy) <= SIZE_TOL_MM
        and abs(left.width_mm - right.width_mm) <= SIZE_TOL_MM
        and abs(left.height_mm - right.height_mm) <= SIZE_TOL_MM
    )


def _match_unique_size(
    width: float,
    height: float,
    unique_sizes: Mapping[tuple[int, int], tuple[str, tuple[float, float]]],
) -> tuple[str, tuple[float, float]] | None:
    hits: list[tuple[str, tuple[float, float]]] = []
    for mark, size in unique_sizes.values():
        if abs(width - size[0]) <= SIZE_TOL_MM and abs(height - size[1]) <= SIZE_TOL_MM:
            hits.append((mark, size))
    if len(hits) != 1:
        return None
    return hits[0]


def _paper_axis_square(width: float, height: float, scale: float) -> bool:
    if scale <= 0:
        return False
    paper_w = width / scale
    paper_h = height / scale
    if paper_h <= 0 or abs(paper_w / paper_h - 1.0) > 0.05:
        return False
    low, high = PAPER_AXIS_SQUARE_MM
    return low <= paper_w <= high and low <= paper_h <= high


def _path_a_bindings(
    viewport: Viewport,
    storeys: Sequence[StoreyLine],
    frames: Sequence[OuterFrame],
    blocked: set[str],
) -> list[dict[str, Any]]:
    indoor = [item for item in storeys if not item.outdoor]
    indoor.sort(key=lambda item: item.y)
    grouped: dict[tuple[str, str], list[tuple[OuterFrame, StoreyLine, float]]] = defaultdict(list)
    for frame in frames:
        if frame.size_mark in blocked:
            continue
        placed = _sill_against_storeys(frame.bottom_y, indoor)
        if placed is None:
            continue
        storey, sill = placed
        grouped[(frame.size_mark, storey.storey)].append((frame, storey, sill))
    found: list[dict[str, Any]] = []
    for (mark, storey_name), rows in grouped.items():
        sills = {round(item[2], 0) for item in rows}
        if len(sills) != 1:
            continue
        sill_mm = float(next(iter(sills)))
        if abs(sill_mm) < 1.0:
            sill_mm = 0.0
        heights = {round(item[0].height_mm, 0) for item in rows}
        height_mm = float(next(iter(heights))) if len(heights) == 1 else None
        evidence: list[str] = list(viewport.evidence)
        for frame, storey, _sill in rows:
            evidence.extend(frame.evidence)
            evidence.extend(storey.evidence)
        found.append(
            {
                "mark": mark,
                "storey": storey_name,
                "sill_mm": sill_mm,
                "height_mm": height_mm,
                "status": "bound",
                "sill_origin": SILL_ORIGIN,
                "sill_status": SILL_STATUS_EVIDENCED,
                "viewport": viewport.title,
                "drawing_number": viewport.drawing_number,
                "frame_handles": [frame.handle for frame, _, _ in rows],
                "evidence_refs": _uniq(evidence),
                "path": "A",
            }
        )
    return found


def _sill_against_storeys(
    bottom_y: float,
    storeys: Sequence[StoreyLine],
) -> tuple[StoreyLine, float] | None:
    if not storeys:
        return None
    # 框底与尖端同高时允许 2 mm 符号重合；禁止就近跳层。
    below = [item for item in storeys if item.y <= bottom_y + 2.0]
    if not below:
        return None
    lower = max(below, key=lambda item: item.y)
    above = [item for item in storeys if item.y > lower.y + 1e-6]
    if above:
        upper = min(above, key=lambda item: item.y)
        if bottom_y >= upper.y:
            return None
    return lower, bottom_y - lower.y


def _mode_mm(values: Sequence[float], bin_mm: float = 1.0) -> float | None:
    if not values:
        return None
    buckets = Counter(int(round(item / bin_mm)) for item in values)
    key = buckets.most_common(1)[0][0]
    return float(key) * bin_mm


def _xy(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    try:
        return (float(value[0]), float(value[1]))
    except (TypeError, ValueError):
        return None


def _float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _text_evidence(*items: Mapping[str, Any]) -> tuple[str, ...]:
    refs: list[str] = []
    for item in items:
        for key in ("source_record_id", "occurrence_id", "cad_object_ref"):
            text = str(item.get(key) or "").strip()
            if text and text not in refs:
                refs.append(text)
        handle = str(item.get("handle") or "").strip()
        if handle:
            token = f"cad:{handle}"
            if token not in refs:
                refs.append(token)
    return tuple(refs)


def _record_evidence(record: Mapping[str, Any]) -> list[str]:
    refs: list[str] = []
    for key in ("source_record_id", "occurrence_id", "cad_object_ref"):
        text = str(record.get(key) or "").strip()
        if text:
            refs.append(text)
    handle = str(record.get("handle") or "").strip()
    if handle:
        refs.append(f"cad:{handle}")
    return refs


def _uniq(values: Sequence[str]) -> list[str]:
    found: list[str] = []
    for item in values:
        text = str(item or "").strip()
        if text and text not in found:
            found.append(text)
    return found


__all__ = [
    "ELEVATION_SHEETS",
    "SILL_ORIGIN",
    "SILL_STATUS_EVIDENCED",
    "SILL_STATUS_UNRESOLVED",
    "STOREY_BY_VALUE_M",
    "binding_lookup",
    "collect_axis_elevation_sills",
    "parse_elevation_value",
    "storey_label_for_value",
]
