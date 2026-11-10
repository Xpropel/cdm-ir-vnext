"""Engine-neutral title-block region detection over materialized occurrences."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from .sheets import (
    DEFAULT_ROOT_SPACE_NAME,
    FrameDetectionResult,
    Point,
    RectangleCandidate,
    detect_sheet_frames,
    occurrence_bounds,
    transform_point,
)


DEFAULT_MAX_CANDIDATES = 5
DEFAULT_MIN_ROLE_FAMILIES = 3


class RegionAnalysisError(ValueError):
    """The supplied frame, geometry, or region input is invalid."""


@dataclass(frozen=True)
class FrameBasis:
    sheet_id: str
    root_space_handle: str
    root_space_name: str
    polygon_world: tuple[Point, Point, Point, Point]
    x_axis: Point
    y_axis: Point
    min_u: float
    min_v: float
    width: float
    height: float
    frame_source: Mapping[str, Any]

    @classmethod
    def from_candidate(cls, candidate: RectangleCandidate) -> "FrameBasis":
        return cls.from_frame_record(candidate.as_frame_record())

    @classmethod
    def from_frame_record(cls, value: Mapping[str, Any]) -> "FrameBasis":
        sheet_id = value.get("sheet_id")
        polygon_value = value.get("polygon_world")
        if not isinstance(sheet_id, str) or not sheet_id:
            raise RegionAnalysisError("sheet frame has no sheet_id")
        if not isinstance(polygon_value, list) or len(polygon_value) != 4:
            raise RegionAnalysisError(f"{sheet_id}: frame polygon must have four points")
        polygon: list[Point] = []
        for raw_point in polygon_value:
            point = _point(raw_point)
            if point is None:
                raise RegionAnalysisError(f"{sheet_id}: invalid frame polygon point")
            polygon.append(point)

        edges: list[Point] = []
        for index, start in enumerate(polygon):
            end = polygon[(index + 1) % 4]
            dx, dy = end[0] - start[0], end[1] - start[1]
            length = math.hypot(dx, dy)
            if length > 0:
                edges.append((dx / length, dy / length))
        if len(edges) != 4:
            raise RegionAnalysisError(f"{sheet_id}: degenerate frame polygon")

        x_axis = max(edges, key=lambda item: abs(item[0]))
        if x_axis[0] < 0 or (abs(x_axis[0]) <= 1e-12 and x_axis[1] < 0):
            x_axis = (-x_axis[0], -x_axis[1])
        y_axis = (-x_axis[1], x_axis[0])
        projections_u = [_dot(point, x_axis) for point in polygon]
        projections_v = [_dot(point, y_axis) for point in polygon]
        min_u, max_u = min(projections_u), max(projections_u)
        min_v, max_v = min(projections_v), max(projections_v)
        width, height = max_u - min_u, max_v - min_v
        if width <= 0 or height <= 0:
            raise RegionAnalysisError(f"{sheet_id}: frame has non-positive size")
        return cls(
            sheet_id=sheet_id,
            root_space_handle=str(value.get("root_space_handle") or ""),
            root_space_name=str(value.get("root_space_name") or ""),
            polygon_world=(polygon[0], polygon[1], polygon[2], polygon[3]),
            x_axis=x_axis,
            y_axis=y_axis,
            min_u=min_u,
            min_v=min_v,
            width=width,
            height=height,
            frame_source=dict(value),
        )

    def world_to_local(self, point: Point) -> Point:
        return (
            _dot(point, self.x_axis) - self.min_u,
            _dot(point, self.y_axis) - self.min_v,
        )

    def local_to_world(self, point: Point) -> Point:
        projected_u = self.min_u + point[0]
        projected_v = self.min_v + point[1]
        return (
            self.x_axis[0] * projected_u + self.y_axis[0] * projected_v,
            self.x_axis[1] * projected_u + self.y_axis[1] * projected_v,
        )

    def world_to_uv(self, point: Point) -> Point:
        local = self.world_to_local(point)
        return (local[0] / self.width, local[1] / self.height)

    def contains_world_point(self, point: Point, tolerance: float = 1e-7) -> bool:
        u, v = self.world_to_uv(point)
        return -tolerance <= u <= 1.0 + tolerance and -tolerance <= v <= 1.0 + tolerance

    def uv_bbox_to_world(self, bbox: Sequence[float]) -> list[float]:
        x1, y1, x2, y2 = bbox
        corners = [
            self.local_to_world((x1 * self.width, y1 * self.height)),
            self.local_to_world((x2 * self.width, y1 * self.height)),
            self.local_to_world((x2 * self.width, y2 * self.height)),
            self.local_to_world((x1 * self.width, y2 * self.height)),
        ]
        xs = [point[0] for point in corners]
        ys = [point[1] for point in corners]
        return [min(xs), min(ys), max(xs), max(ys)]


@dataclass(frozen=True)
class PrimitiveDefinition:
    dxf: str
    segments: tuple[tuple[Point, Point], ...] = ()
    text: str | None = None
    invisible: bool = False
    anchor: Point | None = None


@dataclass(frozen=True)
class AxisSegment:
    orientation: str
    coordinate: float
    start: float
    end: float
    source_refs: tuple[str, ...]

    @property
    def length(self) -> float:
        return self.end - self.start


@dataclass(frozen=True)
class TextItem:
    occurrence_path: str
    raw_text: str
    normalized_text: str
    roles: tuple[str, ...]
    bbox_uv: tuple[float, float, float, float]

    @property
    def center(self) -> Point:
        x1, y1, x2, y2 = self.bbox_uv
        return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)


@dataclass
class SheetPrimitives:
    frame: FrameBasis
    horizontal: list[AxisSegment] = field(default_factory=list)
    vertical: list[AxisSegment] = field(default_factory=list)
    texts: list[TextItem] = field(default_factory=list)


@dataclass(frozen=True)
class RegionDetectionResult:
    frame_detection: FrameDetectionResult
    summary: Mapping[str, Any]
    records: tuple[dict[str, Any], ...]


ROLE_LABELS: Mapping[str, tuple[str, ...]] = {
    "sheet_identity": (
        "图纸名称", "图名", "图号", "drawingtitle", "drawingname",
        "drawingno", "drawingnumber", "sheettitle", "sheetno",
    ),
    "project": (
        "建设单位", "业主", "工程名称", "项目名称", "子项名称", "工程编号",
        "client", "owner", "projectname", "subproject", "projectno",
    ),
    "classification": (
        "专业", "设计专业", "阶段", "设计阶段", "discipline", "stage",
    ),
    "issue": (
        "比例", "日期", "版次", "版本", "scale", "date", "revision", "version",
    ),
    "responsibility": (
        "设计", "制图", "校对", "审核", "审定", "项目负责人", "专业负责人",
        "designer", "drawnby", "checkedby", "verifiedby", "approvedby",
    ),
    "administrative": (
        "设计单位", "证书", "资质证书", "注册执业专用章", "出图专用章",
        "designinstitute", "certificate", "registeredseal",
    ),
}


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _point(value: Any) -> Point | None:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    x, y = _finite(value[0]), _finite(value[1])
    return (x, y) if x is not None and y is not None else None


def _matrix(value: Any) -> tuple[tuple[float, float, float, float], ...] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 4:
        return None
    rows: list[tuple[float, float, float, float]] = []
    for row in value[:4]:
        if not isinstance(row, (list, tuple)) or len(row) < 4:
            return None
        numbers = [_finite(item) for item in row[:4]]
        if any(item is None for item in numbers):
            return None
        rows.append(tuple(float(item) for item in numbers if item is not None))
    return tuple(rows)


def _dot(first: Point, second: Point) -> float:
    return first[0] * second[0] + first[1] * second[1]


def _detail_mapping(definition: Mapping[str, Any]) -> Mapping[str, Any]:
    details = definition.get("details")
    if isinstance(details, Mapping):
        return details
    geometry = definition.get("geometry")
    return geometry if isinstance(geometry, Mapping) else {}


def _vertex_point(vertex: Mapping[str, Any]) -> Point | None:
    for name in ("point_wcs", "point_api_3d", "point_ocs", "point"):
        point = _point(vertex.get(name))
        if point is not None:
            return point
    return None


def _definition_from_record(definition: Mapping[str, Any]) -> PrimitiveDefinition | None:
    dxf = definition.get("dxf")
    if not isinstance(dxf, str):
        return None
    if definition.get("is_erased") is True or definition.get("is_effectively_erased") is True:
        return None
    details = _detail_mapping(definition)

    if dxf == "LINE":
        start, end = _point(details.get("start")), _point(details.get("end"))
        if start is not None and end is not None:
            return PrimitiveDefinition(dxf=dxf, segments=((start, end),))
        return None

    if dxf == "LWPOLYLINE":
        points: list[Point] = []
        bulges: list[float] = []
        vertices = details.get("vertices")
        if isinstance(vertices, list):
            for vertex in vertices:
                if not isinstance(vertex, Mapping):
                    return None
                point = _vertex_point(vertex)
                if point is None:
                    return None
                points.append(point)
                bulge = _finite(vertex.get("bulge"))
                bulges.append(float(bulge or 0.0))
        else:
            raw_points = details.get("points")
            if not isinstance(raw_points, list):
                return None
            for raw_point in raw_points:
                point = _point(raw_point)
                if point is None:
                    return None
                points.append(point)
            raw_bulges = details.get("bulges")
            if isinstance(raw_bulges, list):
                for value in raw_bulges:
                    bulge = _finite(value)
                    if bulge is None:
                        return None
                    bulges.append(bulge)
        if len(points) < 2:
            return None
        closed_value = details.get("closed", definition.get("closed"))
        if isinstance(closed_value, bool):
            closed = closed_value
        else:
            flag = details.get("flag", definition.get("flag"))
            closed = isinstance(flag, int) and not isinstance(flag, bool) and bool(flag & 512)
        count = len(points) if closed else len(points) - 1
        segments = []
        for index in range(count):
            bulge = bulges[index] if index < len(bulges) else 0.0
            if abs(bulge) <= 1e-12:
                segments.append((points[index], points[(index + 1) % len(points)]))
        return PrimitiveDefinition(dxf=dxf, segments=tuple(segments))

    if dxf in {"TEXT", "MTEXT", "ATTDEF", "ATTRIB"}:
        candidates = (
            details.get("plain_text"),
            details.get("text"),
            details.get("contents"),
            definition.get("text"),
        )
        text = next((value for value in candidates if isinstance(value, str)), None)
        anchor = next(
            (
                point
                for name in (
                    "position", "insertion_point", "ins_pt", "alignment_point",
                )
                if (point := _point(details.get(name))) is not None
            ),
            None,
        )
        return PrimitiveDefinition(
            dxf=dxf,
            text=text,
            invisible=bool(details.get("invisible", definition.get("invisible", False))),
            anchor=anchor,
        )
    return None


def normalize_definitions(
    definitions: Iterable[Mapping[str, Any]],
) -> dict[str, PrimitiveDefinition]:
    result: dict[str, PrimitiveDefinition] = {}
    for record in definitions:
        definition = _definition_from_record(record)
        handle = record.get("handle")
        if definition is not None and isinstance(handle, str) and handle:
            result[handle] = definition
    return result


def _world_bbox(occurrence: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    bounds = occurrence_bounds(occurrence)
    if bounds is None:
        return None
    return (bounds.min_x, bounds.min_y, bounds.max_x, bounds.max_y)


def _assign_frame(
    frames_by_space: Mapping[str, Sequence[FrameBasis]],
    occurrence: Mapping[str, Any],
    fallback_point: Point | None = None,
) -> FrameBasis | None:
    frames = frames_by_space.get(str(occurrence.get("root_space_handle") or ""), ())
    bounds = _world_bbox(occurrence)
    point = (
        ((bounds[0] + bounds[2]) / 2.0, (bounds[1] + bounds[3]) / 2.0)
        if bounds is not None
        else fallback_point
    )
    if point is None:
        return None
    matches = [frame for frame in frames if frame.contains_world_point(point)]
    return matches[0] if len(matches) == 1 else None


def _project_bbox(frame: FrameBasis, bounds: Sequence[float]) -> tuple[float, float, float, float]:
    min_x, min_y, max_x, max_y = bounds
    points = [
        frame.world_to_uv(point)
        for point in (
            (min_x, min_y), (max_x, min_y), (max_x, max_y), (min_x, max_y),
        )
    ]
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _clean_text(value: str) -> str:
    text = re.sub(r"\\[A-Za-z][^;{}]*;", "", value)
    text = text.replace("{", "").replace("}", "")
    text = re.sub(r"[\s\u3000:：_\-—()（）\[\]【】./\\]+", "", text)
    return text.casefold()


def _roles_for_text(normalized: str) -> tuple[str, ...]:
    return tuple(
        role for role, labels in ROLE_LABELS.items() if normalized in labels
    )


def collect_primitives(
    definitions: Mapping[str, PrimitiveDefinition],
    occurrences: Iterable[Mapping[str, Any]],
    frames: Sequence[FrameBasis],
) -> dict[str, SheetPrimitives]:
    """Collect only the linework and text needed by title-block detection."""

    sheets = {frame.sheet_id: SheetPrimitives(frame=frame) for frame in frames}
    frames_by_space: dict[str, list[FrameBasis]] = {}
    for frame in frames:
        frames_by_space.setdefault(frame.root_space_handle, []).append(frame)

    for occurrence in occurrences:
        if occurrence.get("is_erased") is True or occurrence.get("is_effectively_erased") is True:
            continue
        dxf = occurrence.get("dxf")
        if dxf not in {"LINE", "LWPOLYLINE", "TEXT", "MTEXT", "ATTDEF", "ATTRIB"}:
            continue
        path = occurrence.get("occurrence_path")
        handle = occurrence.get("entity_handle")
        if not isinstance(path, str) or not path:
            continue
        definition = definitions.get(str(handle)) if handle is not None else None

        if dxf in {"LINE", "LWPOLYLINE"}:
            if definition is None or not definition.segments:
                continue
            matrix = _matrix(occurrence.get("world_transform"))
            if matrix is None:
                continue
            world_segments = [
                (transform_point(start, matrix), transform_point(end, matrix))
                for start, end in definition.segments
            ]
            frame = _assign_frame(frames_by_space, occurrence, world_segments[0][0])
            if frame is None:
                continue
            target = sheets[frame.sheet_id]
            for start_world, end_world in world_segments:
                start, end = frame.world_to_uv(start_world), frame.world_to_uv(end_world)
                dx, dy = end[0] - start[0], end[1] - start[1]
                length = math.hypot(dx, dy)
                if length < 0.002:
                    continue
                axis_error = max(1e-7, length * 1e-5)
                if abs(dy) <= axis_error:
                    target.horizontal.append(
                        AxisSegment(
                            "h", (start[1] + end[1]) / 2.0,
                            min(start[0], end[0]), max(start[0], end[0]), (path,),
                        )
                    )
                elif abs(dx) <= axis_error:
                    target.vertical.append(
                        AxisSegment(
                            "v", (start[0] + end[0]) / 2.0,
                            min(start[1], end[1]), max(start[1], end[1]), (path,),
                        )
                    )
            continue

        details = occurrence.get("details")
        text: str | None = None
        invisible = False
        if occurrence.get("record_kind") == "attribute_occurrence" and isinstance(details, Mapping):
            value = details.get("text")
            text = value if isinstance(value, str) else None
            invisible = bool(details.get("invisible"))
        elif definition is not None:
            text, invisible = definition.text, definition.invisible
        if invisible or not isinstance(text, str) or not text.strip():
            continue

        bounds = _world_bbox(occurrence)
        fallback_point: Point | None = None
        if bounds is None:
            fallback_point = _point(occurrence.get("world_anchor"))
            if fallback_point is None and definition is not None and definition.anchor is not None:
                matrix = _matrix(occurrence.get("world_transform"))
                if matrix is not None:
                    fallback_point = transform_point(definition.anchor, matrix)
            if fallback_point is not None:
                bounds = (*fallback_point, *fallback_point)
        frame = _assign_frame(frames_by_space, occurrence, fallback_point)
        if bounds is None or frame is None:
            continue
        normalized = _clean_text(text)
        sheets[frame.sheet_id].texts.append(
            TextItem(
                occurrence_path=path,
                raw_text=text,
                normalized_text=normalized,
                roles=_roles_for_text(normalized),
                bbox_uv=_project_bbox(frame, bounds),
            )
        )
    return sheets


def _quantize(value: float, quantum: float) -> int:
    return int(round(value / quantum))


def _merge_axis_segments(
    segments: Sequence[AxisSegment], epsilon: float
) -> list[AxisSegment]:
    by_track: dict[int, list[AxisSegment]] = {}
    for segment in segments:
        by_track.setdefault(_quantize(segment.coordinate, epsilon), []).append(segment)
    result = list(segments)
    for items in by_track.values():
        items = sorted(items, key=lambda item: (item.start, item.end, item.source_refs))
        current_start, current_end = items[0].start, items[0].end
        refs = set(items[0].source_refs)
        coordinates = [items[0].coordinate]
        for item in items[1:]:
            if item.start <= current_end + epsilon:
                current_end = max(current_end, item.end)
                refs.update(item.source_refs)
                coordinates.append(item.coordinate)
            else:
                result.append(
                    AxisSegment(
                        items[0].orientation,
                        sum(coordinates) / len(coordinates),
                        current_start,
                        current_end,
                        tuple(sorted(refs)),
                    )
                )
                current_start, current_end = item.start, item.end
                refs, coordinates = set(item.source_refs), [item.coordinate]
        result.append(
            AxisSegment(
                items[0].orientation,
                sum(coordinates) / len(coordinates),
                current_start,
                current_end,
                tuple(sorted(refs)),
            )
        )
    unique: dict[tuple[Any, ...], AxisSegment] = {}
    for item in result:
        key = (
            item.orientation,
            _quantize(item.coordinate, epsilon),
            _quantize(item.start, epsilon),
            _quantize(item.end, epsilon),
        )
        previous = unique.get(key)
        if previous is None:
            unique[key] = item
        else:
            unique[key] = AxisSegment(
                item.orientation,
                (previous.coordinate + item.coordinate) / 2.0,
                min(previous.start, item.start),
                max(previous.end, item.end),
                tuple(sorted(set(previous.source_refs + item.source_refs))),
            )
    return list(unique.values())


def _coverage(
    segments: Sequence[AxisSegment],
    coordinate: float,
    start: float,
    end: float,
    epsilon: float,
) -> tuple[float, tuple[str, ...]]:
    intervals = [
        (max(start, item.start), min(end, item.end), item.source_refs)
        for item in segments
        if abs(item.coordinate - coordinate) <= epsilon
        and min(end, item.end) > max(start, item.start) + epsilon
    ]
    if not intervals or end <= start:
        return 0.0, ()
    intervals.sort()
    covered = 0.0
    current_start, current_end = intervals[0][0], intervals[0][1]
    refs = set(intervals[0][2])
    for left, right, source_refs in intervals[1:]:
        if left <= current_end + epsilon:
            current_end = max(current_end, right)
            refs.update(source_refs)
        else:
            covered += current_end - current_start
            current_start, current_end = left, right
            refs.update(source_refs)
    covered += current_end - current_start
    return min(covered / (end - start), 1.0), tuple(sorted(refs))


def _inside(point: Point, bbox: Sequence[float], epsilon: float = 1e-9) -> bool:
    x1, y1, x2, y2 = bbox
    return x1 - epsilon <= point[0] <= x2 + epsilon and y1 - epsilon <= point[1] <= y2 + epsilon


def _bbox_similarity(first: Sequence[float], second: Sequence[float]) -> float:
    x1, y1 = max(first[0], second[0]), max(first[1], second[1])
    x2, y2 = min(first[2], second[2]), min(first[3], second[3])
    intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    first_area = max(0.0, first[2] - first[0]) * max(0.0, first[3] - first[1])
    second_area = max(0.0, second[2] - second[0]) * max(0.0, second[3] - second[1])
    union = first_area + second_area - intersection
    return intersection / union if union > 0 else 0.0


def detect_titleblock_candidates(
    sheet: SheetPrimitives,
    *,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
    min_role_families: int = DEFAULT_MIN_ROLE_FAMILIES,
) -> list[dict[str, Any]]:
    """Rank closed grid envelopes containing diverse title-block labels."""

    if max_candidates < 1 or min_role_families < 1:
        raise RegionAnalysisError("candidate limits must be positive")
    epsilon = 1e-6
    horizontal = _merge_axis_segments(sheet.horizontal, epsilon)
    vertical = _merge_axis_segments(sheet.vertical, epsilon)
    anchors = [text for text in sheet.texts if text.roles]
    if not anchors:
        return []

    horizontal_groups: dict[tuple[int, int], list[AxisSegment]] = {}
    for segment in horizontal:
        if segment.length >= 0.015:
            key = (_quantize(segment.start, epsilon), _quantize(segment.end, epsilon))
            horizontal_groups.setdefault(key, []).append(segment)

    raw_candidates: dict[tuple[int, int, int, int], dict[str, Any]] = {}
    for rows in horizontal_groups.values():
        rows = sorted(rows, key=lambda item: item.coordinate)
        for lower_index, bottom in enumerate(rows):
            for top in rows[lower_index + 1 :]:
                x1, x2 = max(bottom.start, top.start), min(bottom.end, top.end)
                y1, y2 = bottom.coordinate, top.coordinate
                if x2 - x1 < 0.015 or y2 - y1 < 0.015:
                    continue
                if x1 < -0.02 or y1 < -0.02 or x2 > 1.02 or y2 > 1.02:
                    continue
                bbox = (x1, y1, x2, y2)
                contained = [item for item in anchors if _inside(item.center, bbox)]
                roles = sorted({role for item in contained for role in item.roles})
                if len(roles) < min_role_families or "sheet_identity" not in roles:
                    continue
                left_coverage, left_refs = _coverage(vertical, x1, y1, y2, epsilon)
                right_coverage, right_refs = _coverage(vertical, x2, y1, y2, epsilon)
                minimum_coverage = min(left_coverage, right_coverage)
                if minimum_coverage < 0.98:
                    continue

                labels = sorted({item.normalized_text for item in contained})
                uniqueness = len(labels) / len(contained)
                area = (x2 - x1) * (y2 - y1)
                all_texts = [item for item in sheet.texts if _inside(item.center, bbox)]
                core_x = [coordinate for item in contained for coordinate in (item.bbox_uv[0], item.bbox_uv[2])]
                core_y = [coordinate for item in contained for coordinate in (item.bbox_uv[1], item.bbox_uv[3])]
                core_bbox = [min(core_x), min(core_y), max(core_x), max(core_y)]
                side_distances = (
                    ("left", x1), ("right", 1.0 - x2),
                    ("bottom", y1), ("top", 1.0 - y2),
                )
                attachment_sides = [side for side, value in side_distances if value <= 0.08]
                distances = [max(value, 0.0) for _, value in side_distances if value <= 0.08]
                attachment_sum = sum(sorted(distances)[:2])
                frame_like = area >= 0.80
                score = (
                    len(roles),
                    int("project" in roles) + int("responsibility" in roles),
                    uniqueness,
                    len(labels),
                    -int(frame_like),
                    min(len(attachment_sides), 2),
                    -attachment_sum,
                    -area,
                )
                key = tuple(_quantize(value, epsilon) for value in bbox)
                candidate = {
                    "bbox_sheet_uv": list(bbox),
                    "bbox_world": sheet.frame.uv_bbox_to_world(bbox),
                    "regions": {
                        "core_region": {"bbox_sheet_uv": core_bbox},
                        "full_envelope": {"bbox_sheet_uv": list(bbox)},
                        "context_region": {
                            "bbox_sheet_uv": [
                                max(0.0, x1 - 0.01), max(0.0, y1 - 0.01),
                                min(1.0, x2 + 0.01), min(1.0, y2 + 0.01),
                            ]
                        },
                    },
                    "region_role": "primary_title_block",
                    "method": "semantic_anchors+axis_grid+closed_envelope",
                    "anchor_role_families": roles,
                    "anchor_labels": labels,
                    "anchor_refs": [
                        {
                            "occurrence_path": item.occurrence_path,
                            "text": item.raw_text,
                            "roles": list(item.roles),
                        }
                        for item in sorted(contained, key=lambda value: value.occurrence_path)
                    ],
                    "text_count": len(all_texts),
                    "boundary": {
                        "left": list(left_refs), "right": list(right_refs),
                        "bottom": list(bottom.source_refs), "top": list(top.source_refs),
                        "minimum_side_coverage": minimum_coverage,
                    },
                    "boundary_attachment": {
                        "reference": "sheet_frame_proximity",
                        "near_sides": attachment_sides,
                    },
                    "score_components": {
                        "role_family_count": len(roles),
                        "unique_anchor_label_count": len(labels),
                        "anchor_count": len(contained),
                        "anchor_uniqueness_ratio": uniqueness,
                        "normalized_area": area,
                        "frame_like": frame_like,
                        "near_sheet_side_count": len(attachment_sides),
                        "near_sheet_side_distance_sum": attachment_sum,
                    },
                    "_score": score,
                }
                previous = raw_candidates.get(key)
                if previous is None or candidate["_score"] > previous["_score"]:
                    raw_candidates[key] = candidate

    ranked = sorted(raw_candidates.values(), key=lambda item: item["_score"], reverse=True)
    selected: list[dict[str, Any]] = []
    for candidate in ranked:
        if any(
            _bbox_similarity(candidate["bbox_sheet_uv"], item["bbox_sheet_uv"]) >= 0.98
            for item in selected
        ):
            continue
        selected.append(candidate)
        if len(selected) >= max_candidates:
            break
    for rank, candidate in enumerate(selected, start=1):
        candidate.pop("_score", None)
        candidate["candidate_id"] = f"{sheet.frame.sheet_id}-TB{rank:03d}"
        candidate["rank"] = rank
    return selected


def _template_signature(candidate: Mapping[str, Any]) -> str:
    bbox = candidate.get("bbox_sheet_uv", [0, 0, 0, 0])
    width = float(bbox[2]) - float(bbox[0])
    height = float(bbox[3]) - float(bbox[1])
    return json.dumps(
        {
            "width": round(width, 3),
            "height": round(height, 3),
            "roles": candidate.get("anchor_role_families", []),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def detect_regions(
    definitions: Sequence[Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
    *,
    frame_detection: FrameDetectionResult | None = None,
    root_space_name: str = DEFAULT_ROOT_SPACE_NAME,
    root_space_handle: str | None = None,
    min_area_gap: float = 5.0,
    material_overlap_ratio: float = 1e-5,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
    min_role_families: int = DEFAULT_MIN_ROLE_FAMILIES,
) -> RegionDetectionResult:
    """Detect frames and title-block candidates from one AnalysisPackage."""

    detection = frame_detection or detect_sheet_frames(
        definitions,
        occurrences,
        root_space_name=root_space_name,
        root_space_handle=root_space_handle,
        min_area_gap=min_area_gap,
        material_overlap_ratio=material_overlap_ratio,
    )
    frames = [FrameBasis.from_candidate(candidate) for candidate in detection.frames]
    normalized = normalize_definitions(definitions)
    sheets = collect_primitives(normalized, occurrences, frames)
    records: list[dict[str, Any]] = []
    template_counts: dict[str, int] = {}
    for frame in sorted(frames, key=lambda item: item.sheet_id):
        primitives = sheets[frame.sheet_id]
        candidates = detect_titleblock_candidates(
            primitives,
            max_candidates=max_candidates,
            min_role_families=min_role_families,
        )
        selected_id = candidates[0]["candidate_id"] if candidates else None
        signature = _template_signature(candidates[0]) if candidates else None
        if signature is not None:
            template_counts[signature] = template_counts.get(signature, 0) + 1
        records.append(
            {
                "record_kind": "sheet_region",
                "sheet_id": frame.sheet_id,
                "frame": dict(frame.frame_source),
                "primitive_counts": {
                    "horizontal_segments": len(primitives.horizontal),
                    "vertical_segments": len(primitives.vertical),
                    "texts": len(primitives.texts),
                    "semantic_anchors": sum(bool(item.roles) for item in primitives.texts),
                },
                "titleblock_detection": {
                    "status": "selected" if selected_id is not None else "no_candidate",
                    "selected_candidate_id": selected_id,
                    "candidate_count": len(candidates),
                    "selected_template_signature": signature,
                    "candidates": candidates,
                },
            }
        )
    summary = {
        "record_kind": "drawing_region_summary",
        "frame_source": "provided_detection" if frame_detection is not None else "geometry_detection",
        "sheet_count": len(frames),
        "processed_sheet_count": len(records),
        "selected_titleblock_count": sum(
            item["titleblock_detection"]["status"] == "selected" for item in records
        ),
        "sheets_without_titleblock_candidate": [
            item["sheet_id"]
            for item in records
            if item["titleblock_detection"]["status"] != "selected"
        ],
        "selected_template_clusters": sorted(template_counts.values(), reverse=True),
        "rules": {
            "max_candidates_per_sheet": max_candidates,
            "minimum_role_families": min_role_families,
            "absolute_coordinates_hardcoded": False,
            "expected_sheet_count_hardcoded": False,
            "fixed_titleblock_corner": False,
        },
    }
    return RegionDetectionResult(detection, summary, tuple(records))

