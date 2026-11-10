"""A1：类型号题写在唯一封闭外框正下。一框一号；0 或 >1 → unresolved。

禁止就近文字 / 就近对象。图层名、块名、号段数字不是规则。
座位是框底−题写顶 200–1800 mm，且题写 x 与框 x 重叠。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.architecture.rules.mark_syntax import normalize_type_mark
from cdm_ir.spatial.axis_geometry import bbox as coerce_bbox, inside

SEAT_GAP_MIN_MM = 200.0
SEAT_GAP_MAX_MM = 1800.0
MIN_OUTER_EDGE_MM = 400.0
SKIP_DRAWINGS = frozenset({"D01", "M02"})
ELEVATION_SHEET = "M01"


@dataclass(frozen=True)
class TypeMarkTitle:
    mark: str
    handle: str
    source_record_id: str | None
    occurrence_id: str | None
    cad_object_ref: str | None
    center: tuple[float, float]
    bbox: tuple[float, float, float, float]
    height_mm: float | None


@dataclass(frozen=True)
class ClosedFrame:
    handle: str
    source_record_id: str | None
    occurrence_id: str | None
    cad_object_ref: str | None
    bbox: tuple[float, float, float, float]
    width_mm: float
    height_mm: float
    point_count: int


@dataclass(frozen=True)
class Binding:
    mark: str
    title: TypeMarkTitle
    frame: ClosedFrame | None
    status: str
    seat_gap_mm: float | None
    candidate_count: int


def type_mark_titles(texts: Sequence[Mapping[str, Any]]) -> list[TypeMarkTitle]:
    found: list[TypeMarkTitle] = []
    for item in texts:
        mark = normalize_type_mark(item.get("value"))
        if mark is None:
            continue
        box = _title_bbox(item)
        center = _xy(item.get("center") or item.get("center_local"))
        if box is None or center is None:
            continue
        handle = str(item.get("handle") or "")
        found.append(
            TypeMarkTitle(
                mark=mark,
                handle=handle,
                source_record_id=_text_or_none(item.get("source_record_id")),
                occurrence_id=_text_or_none(item.get("occurrence_id")),
                cad_object_ref=_text_or_none(item.get("cad_object_ref"))
                or (f"cad:{handle}" if handle else None),
                center=center,
                bbox=box,
                height_mm=_float_or_none(item.get("height")),
            )
        )
    return found


def closed_frames_from_polylines(
    records: Sequence[Mapping[str, Any]],
    *,
    min_edge_mm: float = MIN_OUTER_EDGE_MM,
) -> list[ClosedFrame]:
    found: list[ClosedFrame] = []
    for item in records:
        geometry = item.get("geometry") if isinstance(item.get("geometry"), Mapping) else {}
        if not geometry.get("closed"):
            continue
        box = _record_bbox(item, geometry)
        if box is None:
            continue
        width = box[2] - box[0]
        height = box[3] - box[1]
        if width < min_edge_mm or height < min_edge_mm:
            continue
        handle = str(item.get("handle") or "")
        found.append(
            ClosedFrame(
                handle=handle,
                source_record_id=_text_or_none(item.get("source_record_id")),
                occurrence_id=_text_or_none(item.get("occurrence_id")),
                cad_object_ref=_text_or_none(item.get("cad_object_ref"))
                or (f"cad:{handle}" if handle else None),
                bbox=box,
                width_mm=width,
                height_mm=height,
                point_count=len(geometry.get("points") or ()),
            )
        )
    return found


def bind_titles_to_frames(
    titles: Sequence[TypeMarkTitle],
    frames: Sequence[ClosedFrame],
    *,
    gap_min: float = SEAT_GAP_MIN_MM,
    gap_max: float = SEAT_GAP_MAX_MM,
) -> list[Binding]:
    """一框一号。每个题写只认座位上、不被另一座位框包含的外框。"""

    sole: dict[str, list[tuple[TypeMarkTitle, ClosedFrame, float]]] = {}
    for title in titles:
        seated = _seat_outers(title, frames, gap_min=gap_min, gap_max=gap_max)
        if len(seated) == 1:
            frame, gap = seated[0]
            sole.setdefault(frame.handle, []).append((title, frame, gap))
    found: list[Binding] = []
    for title in titles:
        seated = _seat_outers(title, frames, gap_min=gap_min, gap_max=gap_max)
        if len(seated) != 1:
            found.append(
                Binding(
                    mark=title.mark,
                    title=title,
                    frame=None,
                    status="unresolved",
                    seat_gap_mm=None,
                    candidate_count=len(seated),
                )
            )
            continue
        frame, gap = seated[0]
        claimers = sole.get(frame.handle) or ()
        if len(claimers) != 1:
            found.append(
                Binding(
                    mark=title.mark,
                    title=title,
                    frame=None,
                    status="unresolved",
                    seat_gap_mm=gap,
                    candidate_count=len(seated),
                )
            )
            continue
        found.append(
            Binding(
                mark=title.mark,
                title=title,
                frame=frame,
                status="bound",
                seat_gap_mm=gap,
                candidate_count=len(seated),
            )
        )
    return found


def _seat_outers(
    title: TypeMarkTitle,
    frames: Sequence[ClosedFrame],
    *,
    gap_min: float,
    gap_max: float,
) -> list[tuple[ClosedFrame, float]]:
    seated: list[tuple[ClosedFrame, float]] = []
    for frame in frames:
        gap = frame.bbox[1] - title.bbox[3]
        if gap < gap_min or gap > gap_max:
            continue
        if _x_overlap(title.bbox, frame.bbox) <= 0.0:
            continue
        seated.append((frame, gap))
    outers: list[tuple[ClosedFrame, float]] = []
    for frame, gap in seated:
        contained = any(
            other.handle != frame.handle and inside(frame.bbox, other.bbox)
            for other, _gap in seated
        )
        if not contained:
            outers.append((frame, gap))
    return outers


def _title_bbox(item: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    box = coerce_bbox(item.get("bbox"))
    if box is not None:
        return box
    center = _xy(item.get("center") or item.get("center_local"))
    if center is None:
        return None
    height = _float_or_none(item.get("height")) or 350.0
    width = height * max(2.0, len(str(item.get("value") or "")) * 0.6)
    return (
        center[0] - width / 2.0,
        center[1] - height / 2.0,
        center[0] + width / 2.0,
        center[1] + height / 2.0,
    )


def _record_bbox(
    item: Mapping[str, Any],
    geometry: Mapping[str, Any],
) -> tuple[float, float, float, float] | None:
    box = coerce_bbox(item.get("bbox"))
    if box is not None:
        return box
    points = geometry.get("points") or ()
    xs: list[float] = []
    ys: list[float] = []
    for point in points:
        xy = _xy(point)
        if xy is None:
            continue
        xs.append(xy[0])
        ys.append(xy[1])
    if len(xs) < 3:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _x_overlap(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> float:
    return min(left[2], right[2]) - max(left[0], right[0])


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


def _text_or_none(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None

