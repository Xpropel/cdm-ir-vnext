"""Engine-neutral sheet-frame detection and occurrence partitioning.

The functions in this module consume already-normalized entity definitions and
world occurrences.  They do not read DWG files, know which parser produced the
records, or mutate the source fact layer.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence


DEFAULT_ROOT_SPACE_NAME = "*Model_Space"
DEFAULT_MIN_AREA_GAP = 5.0
DEFAULT_MATERIAL_OVERLAP_RATIO = 1e-5

Point = tuple[float, float]
Matrix = tuple[tuple[float, float, float, float], ...]


class SheetAnalysisError(ValueError):
    """The supplied analysis records cannot be partitioned safely."""


@dataclass(frozen=True)
class Bounds:
    min_x: float
    min_y: float
    max_x: float
    max_y: float

    @property
    def width(self) -> float:
        return self.max_x - self.min_x

    @property
    def height(self) -> float:
        return self.max_y - self.min_y

    @property
    def center(self) -> Point:
        return (
            (self.min_x + self.max_x) / 2.0,
            (self.min_y + self.max_y) / 2.0,
        )

    def as_list(self) -> list[float]:
        return [self.min_x, self.min_y, self.max_x, self.max_y]

    def corners(self) -> tuple[Point, Point, Point, Point]:
        return (
            (self.min_x, self.min_y),
            (self.max_x, self.min_y),
            (self.max_x, self.max_y),
            (self.min_x, self.max_y),
        )


@dataclass
class RectangleCandidate:
    occurrence_path: str
    entity_handle: str
    root_space_handle: str
    root_space_name: str
    polygon: tuple[Point, Point, Point, Point]
    bounds: Bounds
    area: float
    aliases: list[str] = field(default_factory=list)
    sheet_id: str | None = None

    def all_paths(self) -> tuple[str, ...]:
        return (self.occurrence_path, *self.aliases)

    def as_frame_record(self) -> dict[str, Any]:
        return {
            "record_kind": "sheet_frame",
            "sheet_id": self.sheet_id,
            "frame_occurrence_path": self.occurrence_path,
            "frame_occurrence_aliases": list(self.aliases),
            "entity_handle": self.entity_handle,
            "root_space_handle": self.root_space_handle,
            "root_space_name": self.root_space_name,
            "polygon_world": [[x, y] for x, y in self.polygon],
            "bbox_world": self.bounds.as_list(),
            "raw_coordinate_area": self.area,
        }


@dataclass(frozen=True)
class FrameDetectionResult:
    frames: tuple[RectangleCandidate, ...]
    root_candidates: tuple[RectangleCandidate, ...]
    context_candidates: tuple[RectangleCandidate, ...]
    rectangle_occurrence_count: int
    unique_rectangle_count: int
    selection_method: str
    area_gap_ratio: float | None


@dataclass(frozen=True)
class MembershipResult:
    records: tuple[dict[str, Any], ...]
    counts: Mapping[str, int]
    per_sheet_counts: Mapping[str, Mapping[str, int]]


@dataclass(frozen=True)
class SheetAnalysisResult:
    detection: FrameDetectionResult
    membership: MembershipResult


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _point(value: Any) -> Point | None:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    x, y = _finite(value[0]), _finite(value[1])
    if x is None or y is None:
        return None
    return (x, y)


def _vertex_point(vertex: Mapping[str, Any]) -> Point | None:
    for field_name in ("point_wcs", "point_api_3d", "point_ocs", "point"):
        point = _point(vertex.get(field_name))
        if point is not None:
            return point
    return None


def _closed(details: Mapping[str, Any], definition: Mapping[str, Any]) -> bool:
    value = details.get("closed", definition.get("closed"))
    if isinstance(value, bool):
        return value
    flag = details.get("flag", definition.get("flag"))
    return isinstance(flag, int) and not isinstance(flag, bool) and bool(flag & 512)


def _rectangle_definition(definition: Mapping[str, Any]) -> tuple[Point, ...] | None:
    if definition.get("dxf") != "LWPOLYLINE":
        return None
    if definition.get("is_erased") is True or definition.get("is_effectively_erased") is True:
        return None

    details = definition.get("details")
    if not isinstance(details, Mapping):
        details = definition.get("geometry")
    if not isinstance(details, Mapping) or not _closed(details, definition):
        return None

    vertices = details.get("vertices")
    points: list[Point] = []
    bulges: list[float] = []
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

    if len(points) != 4:
        return None
    vertex_count = details.get("vertex_count")
    if vertex_count is not None and vertex_count != 4:
        return None
    if details.get("only_lines") is False or details.get("has_bulges") is True:
        return None
    if any(abs(value) > 1e-12 for value in bulges):
        return None
    return tuple(points)


def _matrix(value: Any) -> Matrix | None:
    if not isinstance(value, (list, tuple)) or len(value) < 4:
        return None
    rows: list[tuple[float, float, float, float]] = []
    for row in value[:4]:
        if not isinstance(row, (list, tuple)) or len(row) < 4:
            return None
        values = [_finite(item) for item in row[:4]]
        if any(item is None for item in values):
            return None
        rows.append(tuple(float(item) for item in values if item is not None))
    return tuple(rows)


def transform_point(point: Point, matrix: Matrix) -> Point:
    x, y = point
    return (
        matrix[0][0] * x + matrix[0][1] * y + matrix[0][3],
        matrix[1][0] * x + matrix[1][1] * y + matrix[1][3],
    )


def _signed_area(points: Sequence[Point]) -> float:
    return 0.5 * sum(
        points[index][0] * points[(index + 1) % len(points)][1]
        - points[(index + 1) % len(points)][0] * points[index][1]
        for index in range(len(points))
    )


def _counterclockwise(points: Sequence[Point]) -> tuple[Point, ...]:
    result = tuple(points)
    return result if _signed_area(result) >= 0 else tuple(reversed(result))


def _is_rectangle(points: Sequence[Point]) -> bool:
    if len(points) != 4:
        return False
    edges = [
        (
            points[(index + 1) % 4][0] - points[index][0],
            points[(index + 1) % 4][1] - points[index][1],
        )
        for index in range(4)
    ]
    squared_lengths = [x * x + y * y for x, y in edges]
    if min(squared_lengths, default=0.0) <= 0.0:
        return False
    scale = max(squared_lengths)
    perpendicular = all(
        abs(
            edges[index][0] * edges[(index + 1) % 4][0]
            + edges[index][1] * edges[(index + 1) % 4][1]
        )
        <= scale * 1e-7
        for index in range(4)
    )
    parallel = (
        abs(edges[0][0] * edges[2][1] - edges[0][1] * edges[2][0])
        <= scale * 1e-7
        and abs(edges[1][0] * edges[3][1] - edges[1][1] * edges[3][0])
        <= scale * 1e-7
    )
    return perpendicular and parallel


def _bounds(points: Sequence[Point]) -> Bounds:
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return Bounds(min(xs), min(ys), max(xs), max(ys))


def _point_in_convex(point: Point, polygon: Sequence[Point], tolerance: float) -> bool:
    for index, start in enumerate(polygon):
        end = polygon[(index + 1) % len(polygon)]
        cross = (end[0] - start[0]) * (point[1] - start[1]) - (
            end[1] - start[1]
        ) * (point[0] - start[0])
        if cross < -tolerance:
            return False
    return True


def _contains(parent: RectangleCandidate, child: RectangleCandidate) -> bool:
    if parent.root_space_handle != child.root_space_handle:
        return False
    tolerance = max(parent.bounds.width, parent.bounds.height) * 1e-8 + 1e-9
    if (
        parent.bounds.min_x > child.bounds.min_x + tolerance
        or parent.bounds.min_y > child.bounds.min_y + tolerance
        or parent.bounds.max_x < child.bounds.max_x - tolerance
        or parent.bounds.max_y < child.bounds.max_y - tolerance
    ):
        return False
    return all(_point_in_convex(point, parent.polygon, tolerance) for point in child.polygon)


def _canonical_polygon(
    points: Sequence[Point], quantum: float
) -> tuple[tuple[int, int], ...]:
    encoded = [(round(x / quantum), round(y / quantum)) for x, y in points]
    variants: list[tuple[tuple[int, int], ...]] = []
    for oriented in (encoded, list(reversed(encoded))):
        for offset in range(4):
            variants.append(tuple(oriented[offset:] + oriented[:offset]))
    return min(variants)


def _deduplicate(candidates: Sequence[RectangleCandidate]) -> list[RectangleCandidate]:
    if not candidates:
        return []
    short_sides = sorted(
        min(candidate.bounds.width, candidate.bounds.height)
        for candidate in candidates
        if min(candidate.bounds.width, candidate.bounds.height) > 0
    )
    median = short_sides[len(short_sides) // 2] if short_sides else 1.0
    quantum = max(median * 1e-7, 1e-9)
    unique: dict[tuple[str, tuple[tuple[int, int], ...]], RectangleCandidate] = {}
    for candidate in candidates:
        key = (
            candidate.root_space_handle,
            _canonical_polygon(candidate.polygon, quantum),
        )
        previous = unique.get(key)
        if previous is None:
            unique[key] = candidate
        else:
            previous.aliases.extend(candidate.all_paths())
    for candidate in unique.values():
        candidate.aliases = sorted(set(candidate.aliases))
    return list(unique.values())


def _intersection_area(first: RectangleCandidate, second: RectangleCandidate) -> float:
    subject: list[Point] = list(first.polygon)
    tolerance = max(
        first.bounds.width,
        first.bounds.height,
        second.bounds.width,
        second.bounds.height,
    ) * 1e-10
    for index, edge_start in enumerate(second.polygon):
        edge_end = second.polygon[(index + 1) % 4]
        if not subject:
            return 0.0
        output: list[Point] = []

        def side(point: Point) -> float:
            return (edge_end[0] - edge_start[0]) * (point[1] - edge_start[1]) - (
                edge_end[1] - edge_start[1]
            ) * (point[0] - edge_start[0])

        def intersection(start: Point, end: Point) -> Point:
            sx, sy = start
            dx, dy = end[0] - sx, end[1] - sy
            ex, ey = edge_end[0] - edge_start[0], edge_end[1] - edge_start[1]
            denominator = dx * ey - dy * ex
            if abs(denominator) <= 1e-30:
                return end
            amount = (
                (edge_start[0] - sx) * ey - (edge_start[1] - sy) * ex
            ) / denominator
            return (sx + amount * dx, sy + amount * dy)

        previous = subject[-1]
        previous_inside = side(previous) >= -tolerance
        for current in subject:
            current_inside = side(current) >= -tolerance
            if current_inside:
                if not previous_inside:
                    output.append(intersection(previous, current))
                output.append(current)
            elif previous_inside:
                output.append(intersection(previous, current))
            previous, previous_inside = current, current_inside
        subject = output
    return abs(_signed_area(subject)) if len(subject) >= 3 else 0.0


def _spatial_key(candidate: RectangleCandidate) -> tuple[float, float, str]:
    center_x, center_y = candidate.bounds.center
    return (-center_y, center_x, candidate.occurrence_path)


def detect_sheet_frames(
    definitions: Iterable[Mapping[str, Any]],
    occurrences: Iterable[Mapping[str, Any]],
    *,
    root_space_name: str = DEFAULT_ROOT_SPACE_NAME,
    root_space_handle: str | None = None,
    frame_ids: Mapping[str, str | None] | None = None,
    min_area_gap: float = DEFAULT_MIN_AREA_GAP,
    material_overlap_ratio: float = DEFAULT_MATERIAL_OVERLAP_RATIO,
) -> FrameDetectionResult:
    """Detect non-overlapping sheet frames from normalized records."""

    if not math.isfinite(min_area_gap) or min_area_gap <= 0:
        raise SheetAnalysisError("min_area_gap must be finite and positive")
    if not math.isfinite(material_overlap_ratio) or material_overlap_ratio <= 0:
        raise SheetAnalysisError("material_overlap_ratio must be finite and positive")

    rectangle_definitions: dict[str, tuple[Point, ...]] = {}
    for definition in definitions:
        points = _rectangle_definition(definition)
        handle = definition.get("handle")
        if points is not None and isinstance(handle, str) and handle:
            rectangle_definitions[handle] = points

    rectangle_occurrences: list[RectangleCandidate] = []
    for occurrence in occurrences:
        if occurrence.get("is_erased") is True or occurrence.get("is_effectively_erased") is True:
            continue
        if root_space_handle is not None:
            if str(occurrence.get("root_space_handle") or "") != root_space_handle:
                continue
        elif occurrence.get("root_space_name") != root_space_name:
            continue
        handle = occurrence.get("entity_handle")
        path = occurrence.get("occurrence_path")
        if not isinstance(handle, str) or handle not in rectangle_definitions:
            continue
        if not isinstance(path, str) or not path:
            continue
        matrix = _matrix(occurrence.get("world_transform"))
        if matrix is None:
            continue
        transformed = tuple(
            transform_point(point, matrix) for point in rectangle_definitions[handle]
        )
        if not _is_rectangle(transformed):
            continue
        polygon = _counterclockwise(transformed)
        area = abs(_signed_area(polygon))
        if area <= 0:
            continue
        rectangle_occurrences.append(
            RectangleCandidate(
                occurrence_path=path,
                entity_handle=handle,
                root_space_handle=str(occurrence.get("root_space_handle") or ""),
                root_space_name=str(occurrence.get("root_space_name") or ""),
                polygon=(polygon[0], polygon[1], polygon[2], polygon[3]),
                bounds=_bounds(polygon),
                area=area,
            )
        )

    unique = _deduplicate(rectangle_occurrences)
    by_area_desc = sorted(unique, key=lambda item: (-item.area, item.occurrence_path))
    roots: list[RectangleCandidate] = []
    for child in by_area_desc:
        if not any(
            parent.area > child.area * (1.0 + 1e-10) and _contains(parent, child)
            for parent in by_area_desc
        ):
            roots.append(child)

    requested = dict(frame_ids or {})
    gap_ratio: float | None = None
    if frame_ids is not None:
        aliases = {
            path: candidate
            for candidate in unique
            for path in candidate.all_paths()
        }
        missing = sorted(set(requested).difference(aliases))
        if missing:
            raise SheetAnalysisError(
                "explicit frame path(s) are not rectangle occurrences: "
                + ", ".join(missing)
            )
        selected: list[RectangleCandidate] = []
        seen: set[int] = set()
        for path in requested:
            candidate = aliases[path]
            if id(candidate) not in seen:
                selected.append(candidate)
                seen.add(id(candidate))
        selection_method = "explicit_frame_ids"
    else:
        if len(roots) < 2:
            raise SheetAnalysisError(
                "automatic detection needs at least two uncontained rectangles"
            )
        ascending = sorted(roots, key=lambda item: (item.area, item.occurrence_path))
        gaps = [
            ascending[index + 1].area / ascending[index].area
            for index in range(len(ascending) - 1)
        ]
        split_index = max(range(len(gaps)), key=lambda index: (gaps[index], index))
        gap_ratio = gaps[split_index]
        if gap_ratio < min_area_gap:
            raise SheetAnalysisError(
                "no trustworthy root-rectangle area gap: "
                f"largest ratio={gap_ratio:.6g}, required={min_area_gap:.6g}"
            )
        selected = ascending[split_index + 1 :]
        selection_method = "uncontained_rectangles_largest_area_gap"

    kept: list[RectangleCandidate] = []
    overlap_rejected: list[RectangleCandidate] = []
    for candidate in sorted(selected, key=lambda item: (-item.area, item.occurrence_path)):
        conflicts = any(
            _intersection_area(candidate, accepted)
            / min(candidate.area, accepted.area)
            > material_overlap_ratio
            for accepted in kept
        )
        if conflicts:
            overlap_rejected.append(candidate)
        else:
            kept.append(candidate)
    if not kept:
        raise SheetAnalysisError("frame selection produced no non-overlapping frames")

    frames = sorted(kept, key=_spatial_key)
    used_ids: set[str] = set()
    for index, candidate in enumerate(frames, start=1):
        requested_id = next(
            (
                requested[path]
                for path in candidate.all_paths()
                if path in requested and requested[path] is not None
            ),
            None,
        )
        sheet_id = requested_id or f"S{index:03d}"
        if sheet_id in used_ids:
            raise SheetAnalysisError(f"duplicate sheet_id: {sheet_id}")
        candidate.sheet_id = sheet_id
        used_ids.add(sheet_id)

    kept_ids = {id(candidate) for candidate in kept}
    context = [candidate for candidate in roots if id(candidate) not in kept_ids]
    context_ids = {id(candidate) for candidate in context}
    for candidate in overlap_rejected:
        if id(candidate) not in context_ids:
            context.append(candidate)
            context_ids.add(id(candidate))

    return FrameDetectionResult(
        frames=tuple(frames),
        root_candidates=tuple(sorted(roots, key=_spatial_key)),
        context_candidates=tuple(sorted(context, key=_spatial_key)),
        rectangle_occurrence_count=len(rectangle_occurrences),
        unique_rectangle_count=len(unique),
        selection_method=selection_method,
        area_gap_ratio=gap_ratio,
    )


def occurrence_bounds(occurrence: Mapping[str, Any]) -> Bounds | None:
    value = occurrence.get("world_extents")
    if not isinstance(value, Mapping):
        return None
    minimum, maximum = _point(value.get("min")), _point(value.get("max"))
    if minimum is None or maximum is None:
        return None
    if minimum[0] > maximum[0] or minimum[1] > maximum[1]:
        return None
    return Bounds(minimum[0], minimum[1], maximum[0], maximum[1])


def _bbox_relation(bounds: Bounds, frame: RectangleCandidate) -> str | None:
    tolerance = max(frame.bounds.width, frame.bounds.height) * 1e-8 + 1e-9
    if (
        bounds.max_x < frame.bounds.min_x - tolerance
        or bounds.min_x > frame.bounds.max_x + tolerance
        or bounds.max_y < frame.bounds.min_y - tolerance
        or bounds.min_y > frame.bounds.max_y + tolerance
    ):
        return None
    if all(_point_in_convex(point, frame.polygon, tolerance) for point in bounds.corners()):
        return "inside"
    if bounds.width == 0.0 or bounds.height == 0.0:
        return (
            "crossing"
            if any(_point_in_convex(point, frame.polygon, tolerance) for point in bounds.corners())
            else None
        )
    box = _counterclockwise(bounds.corners())
    temporary = RectangleCandidate(
        occurrence_path="",
        entity_handle="",
        root_space_handle=frame.root_space_handle,
        root_space_name=frame.root_space_name,
        polygon=(box[0], box[1], box[2], box[3]),
        bounds=bounds,
        area=bounds.width * bounds.height,
    )
    return "crossing" if _intersection_area(temporary, frame) > tolerance * tolerance else None


def partition_occurrences(
    occurrences: Iterable[Mapping[str, Any]],
    detection: FrameDetectionResult,
) -> MembershipResult:
    """Assign every supplied occurrence exactly once to the sheet ledger."""

    frame_by_path = {
        path: frame for frame in detection.frames for path in frame.all_paths()
    }
    context_paths = {
        path
        for candidate in detection.context_candidates
        for path in candidate.all_paths()
    }
    frame_spaces = {frame.root_space_handle for frame in detection.frames}
    counts = {
        "source_occurrences": 0,
        "inside": 0,
        "crossing": 0,
        "shared": 0,
        "drawing_context": 0,
        "unresolved": 0,
        "frame_member": 0,
    }
    per_sheet: dict[str, dict[str, int]] = {
        str(frame.sheet_id): {
            "inside": 0,
            "crossing": 0,
            "shared_refs": 0,
            "frame_member": 0,
        }
        for frame in detection.frames
    }
    records: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    for occurrence in occurrences:
        path = occurrence.get("occurrence_path")
        if not isinstance(path, str) or not path:
            raise SheetAnalysisError("occurrence has no non-empty occurrence_path")
        if path in seen_paths:
            raise SheetAnalysisError(f"duplicate occurrence_path: {path}")
        seen_paths.add(path)
        counts["source_occurrences"] += 1
        bounds = occurrence_bounds(occurrence)
        relations: list[dict[str, str]] = []
        sheet_ids: list[str] = []

        if path in frame_by_path:
            assignment = "frame_member"
            sheet_ids = [str(frame_by_path[path].sheet_id)]
            relations = [{"sheet_id": sheet_ids[0], "relation": "frame_member"}]
        elif path in context_paths:
            assignment = "drawing_context"
        elif str(occurrence.get("root_space_handle") or "") not in frame_spaces:
            assignment = "unresolved"
        elif bounds is None:
            assignment = "unresolved"
        else:
            matches = [
                (frame, relation)
                for frame in detection.frames
                if (relation := _bbox_relation(bounds, frame)) is not None
            ]
            sheet_ids = [str(frame.sheet_id) for frame, _ in matches]
            relations = [
                {"sheet_id": str(frame.sheet_id), "relation": relation}
                for frame, relation in matches
            ]
            if len(matches) > 1:
                assignment = "shared"
            elif len(matches) == 1:
                assignment = matches[0][1]
            else:
                assignment = "unresolved"

        counts[assignment] += 1
        if assignment in {"inside", "crossing", "frame_member"}:
            per_sheet[sheet_ids[0]][assignment] += 1
        elif assignment == "shared":
            for sheet_id in sheet_ids:
                per_sheet[sheet_id]["shared_refs"] += 1
        records.append(
            {
                "occurrence_path": path,
                "assignment": assignment,
                "sheet_ids": sheet_ids,
                "sheet_relations": relations,
                "source_collection": (
                    "attributes"
                    if occurrence.get("record_kind") == "attribute_occurrence"
                    else "occurrences"
                ),
                "spatial_precision": (
                    occurrence.get("spatial_precision")
                    if bounds is not None
                    else "unavailable"
                )
                or "bbox_candidate",
            }
        )

    classified = sum(
        counts[key]
        for key in (
            "inside",
            "crossing",
            "shared",
            "drawing_context",
            "unresolved",
            "frame_member",
        )
    )
    if classified != counts["source_occurrences"]:
        raise SheetAnalysisError(
            f"membership ledger does not close: {classified} != {counts['source_occurrences']}"
        )
    return MembershipResult(tuple(records), counts, per_sheet)


def analyze_sheets(
    definitions: Sequence[Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
    **options: Any,
) -> SheetAnalysisResult:
    """Run frame detection and the complete occurrence-membership ledger."""

    detection = detect_sheet_frames(definitions, occurrences, **options)
    return SheetAnalysisResult(detection, partition_occurrences(occurrences, detection))

