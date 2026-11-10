"""视图内文字与短开口路径的收集原语（唯一实现）。

原先 observations.candidates 与 spatial.annotation_extractor 各持一份
近乎相同的收集循环；收敛到这里。LINE / 开口折线 / ARC 采样只是
路径的编码，规则层只认「路径」。
"""

from __future__ import annotations

import math
from typing import Any, Callable, Mapping, Sequence

from .leaders import ViewLine

TEXT_DXF_TYPES = {"TEXT", "MTEXT", "ATTRIB"}
NATIVE_LEADER_DXF = frozenset({"LEADER", "MLEADER", "MULTILEADER"})
LEADER_POLYLINE_MAX_EXTENT = 40000.0
LEADER_POLYLINE_MAX_POINTS = 6


def source_record_id(revision_key: str, handle: str) -> str:
    return f"source-record:libredwg:{revision_key}:{handle}"


def bbox4(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 4:
        return None
    try:
        return tuple(float(item) for item in value)  # type: ignore[return-value]
    except (TypeError, ValueError):
        return None


def center_in_bbox(
    inner: tuple[float, float, float, float],
    outer: tuple[float, float, float, float],
) -> bool:
    center_x = (inner[0] + inner[2]) / 2.0
    center_y = (inner[1] + inner[3]) / 2.0
    return outer[0] <= center_x <= outer[2] and outer[1] <= center_y <= outer[3]


def apply_matrix(point: Sequence[float], matrix: Any) -> tuple[float, float, float]:
    values = [float(point[0]), float(point[1]), float(point[2]) if len(point) > 2 else 0.0, 1.0]
    if not isinstance(matrix, Sequence) or len(matrix) < 4:
        return values[0], values[1], values[2]
    result = [
        sum(float(matrix[row][column]) * values[column] for column in range(4))
        for row in range(3)
    ]
    return result[0], result[1], result[2]


def point_like(value: Any) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and len(value) >= 2
    )


def _polyline_points(value: Any) -> list[Sequence[float]] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    points = [item for item in value if point_like(item)]
    if len(points) < 2:
        return None
    return points


def native_leader_polylines(data: Mapping[str, Any]) -> list[list[Sequence[float]]]:
    """LEADER / MLEADER 顶点：箭头端在实体点列里，不按距离另找。"""

    blobs: list[Mapping[str, Any]] = [data]
    context = data.get("context") or data.get("context_data")
    if isinstance(context, Mapping):
        blobs.append(context)
    found: list[list[Sequence[float]]] = []
    for blob in blobs:
        direct = _polyline_points(blob.get("points") or blob.get("vertices"))
        if direct is not None:
            found.append(direct)
        for leader in blob.get("leaders") or ():
            if not isinstance(leader, Mapping):
                continue
            line = _polyline_points(leader.get("points") or leader.get("vertices"))
            if line is not None:
                found.append(line)
            for nested in leader.get("lines") or leader.get("leader_lines") or ():
                if not isinstance(nested, Mapping):
                    continue
                nested_line = _polyline_points(
                    nested.get("points") or nested.get("vertices")
                )
                if nested_line is not None:
                    found.append(nested_line)
    return found


def _points_bbox(points: Sequence[Sequence[float]]) -> tuple[float, float, float, float] | None:
    if len(points) < 2:
        return None
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    return (min(xs), min(ys), max(xs), max(ys))


def geometry_world_bbox(
    source: Mapping[str, Any],
    occurrence: Mapping[str, Any],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
) -> tuple[float, float, float, float] | None:
    """用对象几何估世界盒。occurrence 没 bbox 时，圆/弧/样条才进得了视图。"""

    geometry = geometries.get(str(source.get("geometry_ref") or ""), {})
    data = geometry.get("data") if isinstance(geometry, Mapping) else None
    if not isinstance(data, Mapping):
        data = {}
    matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
    dxf = str(source.get("dxf") or "")
    points: list[tuple[float, float]] = []

    def _world(value: Any) -> tuple[float, float] | None:
        if not point_like(value):
            return None
        world = apply_matrix(value, matrix)
        return (world[0], world[1])

    if dxf == "LINE":
        for key in ("start", "end"):
            world = _world(data.get(key))
            if world is not None:
                points.append(world)
    elif dxf == "CIRCLE":
        try:
            radius = float(data.get("radius") or 0.0)
        except (TypeError, ValueError):
            radius = 0.0
        world = _world(data.get("center"))
        if world is not None and radius > 0:
            points.extend(
                (
                    (world[0] - radius, world[1] - radius),
                    (world[0] + radius, world[1] + radius),
                )
            )
    elif dxf in {"LWPOLYLINE", "POLYLINE", "POLYLINE_2D"}:
        for item in data.get("points") or data.get("vertices") or ():
            world = _world(item)
            if world is not None:
                points.append(world)
    elif dxf in NATIVE_LEADER_DXF:
        for polyline in native_leader_polylines(data):
            for item in polyline:
                world = _world(item)
                if world is not None:
                    points.append(world)
    elif dxf == "ARC":
        sampled = arc_path_points(data)
        if sampled:
            for item in sampled:
                world = _world(item)
                if world is not None:
                    points.append(world)
        else:
            world = _world(data.get("center"))
            if world is not None:
                try:
                    radius = float(data.get("radius") or 0.0)
                except (TypeError, ValueError):
                    radius = 0.0
                if radius > 0:
                    points.extend(
                        (
                            (world[0] - radius, world[1] - radius),
                            (world[0] + radius, world[1] + radius),
                        )
                    )
    elif dxf == "ELLIPSE":
        center = _world(data.get("center"))
        major = data.get("major_axis") or data.get("major") or data.get("sm_axis")
        if center is not None and point_like(major):
            try:
                ratio = float(
                    data.get("radius_ratio")
                    or data.get("minor_ratio")
                    or data.get("axis_ratio")
                    or 1.0
                )
            except (TypeError, ValueError):
                ratio = 1.0
            local_center = data.get("center")
            tip = (
                _world(
                    (
                        float(local_center[0]) + float(major[0]),
                        float(local_center[1]) + float(major[1]),
                    )
                )
                if point_like(local_center)
                else None
            )
            if tip is not None:
                major_len = math.hypot(tip[0] - center[0], tip[1] - center[1])
                minor_len = major_len * abs(ratio) if abs(ratio) <= 1.0 else major_len / abs(ratio)
                pad = max(major_len, minor_len)
                points.extend(
                    (
                        (center[0] - pad, center[1] - pad),
                        (center[0] + pad, center[1] + pad),
                    )
                )
    elif dxf == "SPLINE":
        for key in (
            "control_points",
            "fit_points",
            "fit_pts",
            "control_pts",
            "points",
            "vertices",
        ):
            for item in data.get(key) or ():
                world = _world(item)
                if world is not None:
                    points.append(world)
    elif dxf in TEXT_DXF_TYPES:
        world = _world(data.get("point") or source.get("point"))
        if world is not None:
            try:
                height = float(
                    source.get("height")
                    or source.get("text_height")
                    or data.get("height")
                    or 0.0
                )
            except (TypeError, ValueError):
                height = 0.0
            pad = height if height > 0 else 1.0
            points.extend(
                (
                    (world[0] - pad, world[1] - pad),
                    (world[0] + pad, world[1] + pad),
                )
            )
    return _points_bbox(points)


def occurrence_world_bbox(
    source: Mapping[str, Any],
    occurrence: Mapping[str, Any],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
) -> tuple[float, float, float, float] | None:
    """已有 bbox 优先；缺了再从几何估。"""

    box = bbox4(occurrence.get("bbox"))
    if box is not None:
        return box
    return geometry_world_bbox(source, occurrence, geometries, transforms)


CURVE_BBOX_DXF = frozenset({"CIRCLE", "ARC", "SPLINE", "ELLIPSE"})


def fill_missing_occurrence_bboxes(
    occurrences: Sequence[Mapping[str, Any]],
    *,
    objects: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
    dxf_allow: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """就地补缺 bbox。圆/弧/样条的 CAD-IR occurrence 经常没有盒子。"""

    objects_by_ref = {
        str(item.get("source_id")): item for item in objects if item.get("source_id")
    }
    filled: list[dict[str, Any]] = []
    for item in occurrences:
        occurrence = item if isinstance(item, dict) else dict(item)
        filled.append(occurrence)
        if bbox4(occurrence.get("bbox")) is not None:
            continue
        source = objects_by_ref.get(str(occurrence.get("object") or ""))
        if source is None:
            continue
        if dxf_allow is not None and str(source.get("dxf") or "") not in dxf_allow:
            continue
        box = geometry_world_bbox(source, occurrence, geometries, transforms)
        if box is None:
            continue
        occurrence["bbox"] = list(box)
        occurrence["bbox_source"] = "geometry"
    return filled


def arc_path_points(data: Mapping[str, Any]) -> list[Sequence[float]] | None:
    """圆弧先收成起点-中点-终点，和折线走同一套拓扑签名。"""

    center = data.get("center")
    radius = data.get("radius")
    start_angle = data.get("start_angle")
    end_angle = data.get("end_angle")
    if not point_like(center) or radius is None or start_angle is None or end_angle is None:
        return None
    try:
        radius_value = float(radius)
        start = float(start_angle)
        end = float(end_angle)
    except (TypeError, ValueError):
        return None
    if radius_value <= 1.0:
        return None
    span = (end - start) % (2.0 * math.pi)
    if span <= 1e-6:
        span = 2.0 * math.pi
    cx, cy = float(center[0]), float(center[1])
    return [
        (cx + radius_value * math.cos(start), cy + radius_value * math.sin(start)),
        (
            cx + radius_value * math.cos(start + span / 2.0),
            cy + radius_value * math.sin(start + span / 2.0),
        ),
        (cx + radius_value * math.cos(start + span), cy + radius_value * math.sin(start + span)),
    ]


def collect_view_text_items(
    context: Mapping[str, Any],
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    revision_key: str,
) -> list[dict[str, Any]]:
    """视图内文字的基础记录；调用方按需增强（归一化、分类、行栈）。"""

    view_bbox = bbox4(context.get("bbox"))
    if view_bbox is None:
        return []
    result: list[dict[str, Any]] = []
    for source_object in objects:
        if source_object.get("dxf") not in TEXT_DXF_TYPES:
            continue
        value = str(
            source_object.get("text") or source_object.get("text_value") or ""
        ).strip()
        if not value:
            continue
        for occurrence in occurrences_by_object.get(str(source_object.get("source_id") or ""), ()):
            occurrence_bbox = bbox4(occurrence.get("bbox"))
            if occurrence_bbox is None or not center_in_bbox(occurrence_bbox, view_bbox):
                continue
            handle = str(source_object.get("handle") or "")
            result.append(
                {
                    "value": value,
                    "center": (
                        (occurrence_bbox[0] + occurrence_bbox[2]) / 2.0,
                        (occurrence_bbox[1] + occurrence_bbox[3]) / 2.0,
                    ),
                    "bbox": occurrence_bbox,
                    "source_record_id": source_record_id(revision_key, handle),
                    "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or ''}",
                    "occurrence_path": str(occurrence.get("occurrence_path") or ""),
                    "parent_occurrence_ref": occurrence.get("parent_occurrence"),
                    "cad_object_ref": source_object.get("source_id"),
                    "view_ref": context.get("view_id"),
                    "layer_name": source_object.get("layer_name"),
                    "rotation": source_object.get("rotation"),
                    "height": source_object.get("height")
                    or source_object.get("text_height"),
                }
            )
    return result


def collect_view_lines(
    *,
    context: Mapping[str, Any],
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
    layer_predicate: Callable[[str], bool],
    matrix: Any = None,
    include_open_polylines: bool = False,
    max_extent: float = LEADER_POLYLINE_MAX_EXTENT,
    max_polyline_points: int = LEADER_POLYLINE_MAX_POINTS,
) -> list[ViewLine]:
    """收集视图内的短开口路径，展平到世界坐标并可选套视图矩阵。

    LINE / 开口折线 / ARC 只是编码。原生 LEADER / MLEADER 的点列
    本身就是指示路径，箭头端在实体数据里，不按层名丢弃。
    """

    view_bbox = bbox4(context.get("bbox"))
    if view_bbox is None:
        return []
    result: list[ViewLine] = []
    for source_object in objects:
        layer_name = str(source_object.get("layer_name") or "")
        layer_leaf = layer_name.rsplit("$", 1)[-1]
        dxf = str(source_object.get("dxf") or "")
        is_native_leader = dxf in NATIVE_LEADER_DXF
        if not is_native_leader and not layer_predicate(layer_leaf):
            continue
        geometry = geometries.get(str(source_object.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        polylines: list[list[Sequence[float]]] = []
        if is_native_leader:
            polylines = native_leader_polylines(data)
        elif dxf == "LINE":
            start = data.get("start")
            end = data.get("end")
            if point_like(start) and point_like(end):
                polylines = [[start, end]]
        elif include_open_polylines and dxf in {
            "LWPOLYLINE",
            "POLYLINE",
        }:
            if data.get("closed"):
                continue
            points = data.get("points") or data.get("vertices")
            if (
                isinstance(points, Sequence)
                and 2 <= len(points) <= max_polyline_points
                and all(point_like(point) for point in points)
            ):
                polylines = [list(points)]
        elif include_open_polylines and dxf == "ARC":
            sampled = arc_path_points(data)
            if sampled is not None:
                polylines = [list(sampled)]
        entity_handle = str(source_object.get("handle") or "")
        for poly_index, local_points in enumerate(polylines):
            if len(local_points) < 2:
                continue
            path_handle = (
                entity_handle
                if len(polylines) == 1
                else f"{entity_handle}:{poly_index}"
            )
            for occurrence in occurrences_by_object.get(
                str(source_object.get("source_id") or ""), ()
            ):
                occurrence_bbox = bbox4(occurrence.get("bbox"))
                if occurrence_bbox is None:
                    occurrence_bbox = occurrence_world_bbox(
                        source_object, occurrence, geometries, transforms
                    )
                if occurrence_bbox is None or not center_in_bbox(
                    occurrence_bbox, view_bbox
                ):
                    continue
                occurrence_matrix = transforms.get(
                    str(occurrence.get("transform_ref") or "")
                )
                world_points = [
                    apply_matrix(point, occurrence_matrix) for point in local_points
                ]
                if matrix is not None:
                    world_points = [
                        apply_matrix(point, matrix) for point in world_points
                    ]
                xs = [point[0] for point in world_points]
                ys = [point[1] for point in world_points]
                if max(max(xs) - min(xs), max(ys) - min(ys)) > max_extent:
                    continue
                vertices = tuple((point[0], point[1]) for point in world_points)
                result.append(
                    ViewLine(
                        handle=path_handle,
                        layer_leaf=layer_leaf,
                        start=vertices[0],
                        end=vertices[-1],
                        source_record_id=source_record_id(
                            revision_key, entity_handle
                        ),
                        occurrence_id=(
                            f"occurrence:{occurrence.get('occurrence_path') or ''}"
                        ),
                        cad_object_ref=source_object.get("source_id"),
                        geometry_ref=source_object.get("geometry_ref"),
                        points=vertices,
                    )
                )
    return result
