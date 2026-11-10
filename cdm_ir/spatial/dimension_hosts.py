"""尺寸语义用的轻量宿主边：梁双线带、柱/墙封闭框、已提取的墙叶/窗边。

不引 observations.frames。宿主必须带 source_record_id + occurrence_id。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.spatial.axis_geometry import apply_matrix, is_point, source_record_id


BEAM_GAP_MIN = 100.0
BEAM_GAP_MAX = 600.0
COLUMN_MIN = 150.0
COLUMN_MAX = 2500.0
DETAIL_BOX_MIN = 20.0
DETAIL_BOX_MAX = 8000.0
DETAIL_LINE_MIN = 80.0
DETAIL_GAP_MIN = 15.0
DETAIL_GAP_MAX = 800.0
PARALLEL_SIN_TOL = 0.12


def collect_host_edges(
    *,
    context: Mapping[str, Any],
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
    revision_key: str = "",
    detail: bool = False,
) -> list[dict[str, Any]]:
    from cdm_ir.spatial.axis_geometry import bbox, point_in_bbox

    view_bbox = bbox(context.get("bbox"))
    if view_bbox is None:
        return []
    box_min = DETAIL_BOX_MIN if detail else COLUMN_MIN
    box_max = DETAIL_BOX_MAX if detail else COLUMN_MAX
    lines: list[dict[str, Any]] = []
    boxes: list[dict[str, Any]] = []
    for source_object in objects:
        geometry = geometries.get(str(source_object.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        dxf = str(source_object.get("dxf") or "")
        leaf = str(source_object.get("layer_name") or "").rsplit("$", 1)[-1].upper()
        if any(token in leaf for token in ("AXIS", "轴", "DIM", "尺寸", "TITLE", "图签", "REIN")):
            continue
        handle = str(source_object.get("handle") or "")
        for occurrence in occurrences_by_object.get(str(source_object.get("source_id") or ""), ()):
            occurrence_bbox = bbox(occurrence.get("bbox"))
            if occurrence_bbox is None:
                continue
            cx = (occurrence_bbox[0] + occurrence_bbox[2]) / 2.0
            cy = (occurrence_bbox[1] + occurrence_bbox[3]) / 2.0
            if not point_in_bbox(cx, cy, view_bbox):
                continue
            matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            identity = {
                "source_record_id": source_record_id(revision_key, handle) if revision_key and handle else "",
                "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or handle}",
            }
            if not identity["source_record_id"]:
                continue
            if dxf == "LINE":
                start, end = data.get("start"), data.get("end")
                if not (is_point(start) and is_point(end)):
                    continue
                a = apply_matrix(start, matrix)
                b = apply_matrix(end, matrix)
                lines.append(
                    {
                        "start": (a[0], a[1]),
                        "end": (b[0], b[1]),
                        **identity,
                    }
                )
            elif dxf in {"LWPOLYLINE", "POLYLINE"} and data.get("closed"):
                points = data.get("points") or data.get("vertices") or ()
                if not isinstance(points, Sequence) or len(points) < 4:
                    continue
                world = [apply_matrix(point, matrix) for point in points if is_point(point)]
                if len(world) < 4:
                    continue
                xs = [point[0] for point in world]
                ys = [point[1] for point in world]
                width = max(xs) - min(xs)
                height = max(ys) - min(ys)
                if box_min <= width <= box_max and box_min <= height <= box_max:
                    boxes.append(
                        {
                            "kind": "polygon",
                            "host_kind": "polygon",
                            "bbox": (min(xs), min(ys), max(xs), max(ys)),
                            "edges": _ring_edges([(point[0], point[1]) for point in world]),
                            **identity,
                        }
                    )
    hosts = list(boxes)
    hosts.extend(_beam_pairs(lines, detail=detail))
    if detail:
        hosts.extend(_detail_line_hosts(lines))
    return hosts


def load_plan_component_hosts(
    project_root: str | Path | None,
    drawing_number: str,
) -> list[dict[str, Any]]:
    """只读已落盘的墙叶 / 窗边。提取器本身不改，没有产物就空。"""

    if not project_root or not drawing_number:
        return []
    root = Path(project_root)
    hosts: list[dict[str, Any]] = []
    hosts.extend(_hosts_from_wall_leaf(root, drawing_number))
    hosts.extend(_hosts_from_windows(root, drawing_number))
    return hosts


def _beam_pairs(lines: Sequence[Mapping[str, Any]], *, detail: bool = False) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    used: set[int] = set()
    min_len = DETAIL_LINE_MIN if detail else 400.0
    gap_min = DETAIL_GAP_MIN if detail else BEAM_GAP_MIN
    gap_max = DETAIL_GAP_MAX if detail else BEAM_GAP_MAX
    for i, first in enumerate(lines):
        if i in used:
            continue
        a1, a2 = first["start"], first["end"]
        dir_a = (a2[0] - a1[0], a2[1] - a1[1])
        len_a = math.hypot(*dir_a)
        if len_a < min_len:
            continue
        unit_a = (dir_a[0] / len_a, dir_a[1] / len_a)
        best: tuple[float, int] | None = None
        for j, second in enumerate(lines):
            if j <= i or j in used:
                continue
            b1, b2 = second["start"], second["end"]
            dir_b = (b2[0] - b1[0], b2[1] - b1[1])
            len_b = math.hypot(*dir_b)
            if len_b < min_len:
                continue
            cross = abs(unit_a[0] * dir_b[1] - unit_a[1] * dir_b[0]) / len_b
            if cross > PARALLEL_SIN_TOL:
                continue
            gap = _parallel_gap(a1, unit_a, b1)
            if not gap_min <= gap <= gap_max:
                continue
            if best is None or gap < best[0]:
                best = (gap, j)
        if best is None:
            continue
        used.add(i)
        used.add(best[1])
        other = lines[best[1]]
        result.append(
            {
                "kind": "beam",
                "host_kind": "beam",
                "gap": best[0],
                "edges": [(a1, a2), (other["start"], other["end"])],
                "source_record_id": first.get("source_record_id"),
                "occurrence_id": first.get("occurrence_id"),
                "pair_source_record_id": other.get("source_record_id"),
                "pair_occurrence_id": other.get("occurrence_id"),
            }
        )
    return result


def _detail_line_hosts(lines: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """详图单段对象边：两端落在同一条边上才成立，不就近凑宿主。"""

    hosts: list[dict[str, Any]] = []
    for line in lines:
        start, end = line.get("start"), line.get("end")
        if not (is_point(start) and is_point(end)):
            continue
        a = (float(start[0]), float(start[1]))
        b = (float(end[0]), float(end[1]))
        if math.hypot(b[0] - a[0], b[1] - a[1]) < DETAIL_LINE_MIN:
            continue
        source = str(line.get("source_record_id") or "")
        occurrence = str(line.get("occurrence_id") or "")
        if not source or not occurrence:
            continue
        xs = (a[0], b[0])
        ys = (a[1], b[1])
        hosts.append(
            {
                "kind": "segment",
                "host_kind": "segment",
                "edges": [(a, b)],
                "bbox": (min(xs), min(ys), max(xs), max(ys)),
                "source_record_id": source,
                "occurrence_id": occurrence,
            }
        )
    return hosts


def _parallel_gap(
    origin: tuple[float, float],
    unit: tuple[float, float],
    point: tuple[float, float],
) -> float:
    return abs((point[0] - origin[0]) * (-unit[1]) + (point[1] - origin[1]) * unit[0])


def _ring_edges(points: Sequence[tuple[float, float]]) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    closed = list(points)
    if closed[0] != closed[-1]:
        closed.append(closed[0])
    return [(closed[i], closed[i + 1]) for i in range(len(closed) - 1)]


def _hosts_from_wall_leaf(root: Path, drawing_number: str) -> list[dict[str, Any]]:
    path = root / "components" / "wall_leaf_extractor" / "observations.jsonl"
    row = _sheet_row(path, drawing_number)
    if row is None:
        return []
    hosts: list[dict[str, Any]] = []
    for candidate in row.get("candidates") or ():
        if not isinstance(candidate, Mapping):
            continue
        identity = candidate.get("identity") if isinstance(candidate.get("identity"), Mapping) else {}
        centerline = identity.get("centerline") or ()
        if not isinstance(centerline, Sequence) or len(centerline) != 2:
            continue
        start, end = centerline[0], centerline[1]
        if not (is_point(start) and is_point(end)):
            continue
        thickness = identity.get("thickness")
        try:
            gap = float(thickness)
        except (TypeError, ValueError):
            continue
        if gap <= 0:
            continue
        source = str(identity.get("source_record_id") or candidate.get("source_record_id") or "")
        occurrence = str(identity.get("occurrence_id") or candidate.get("occurrence_id") or "")
        if not source or not occurrence:
            continue
        a = (float(start[0]), float(start[1]))
        b = (float(end[0]), float(end[1]))
        faces = _offset_pair(a, b, gap / 2.0)
        if faces is None:
            continue
        xs = [a[0], b[0], faces[0][0][0], faces[0][1][0], faces[1][0][0], faces[1][1][0]]
        ys = [a[1], b[1], faces[0][0][1], faces[0][1][1], faces[1][0][1], faces[1][1][1]]
        hosts.append(
            {
                "kind": "wall_leaf",
                "host_kind": "wall_leaf",
                "thickness": gap,
                "edges": faces,
                "bbox": (min(xs), min(ys), max(xs), max(ys)),
                "source_record_id": source,
                "occurrence_id": occurrence,
            }
        )
    return hosts


def _hosts_from_windows(root: Path, drawing_number: str) -> list[dict[str, Any]]:
    path = root / "components" / "window_extractor" / "observations.jsonl"
    row = _sheet_row(path, drawing_number)
    if row is None:
        return []
    hosts: list[dict[str, Any]] = []
    for candidate in row.get("candidates") or ():
        if not isinstance(candidate, Mapping):
            continue
        identity = candidate.get("identity") if isinstance(candidate.get("identity"), Mapping) else {}
        opening = identity.get("opening_geometry") if isinstance(identity.get("opening_geometry"), Mapping) else {}
        pairs = opening.get("member_pairs") or ()
        edges: list[tuple[tuple[float, float], tuple[float, float]]] = []
        points: list[tuple[float, float]] = []
        for pair in pairs:
            if not isinstance(pair, Mapping):
                continue
            start, end = pair.get("start"), pair.get("end")
            if not (is_point(start) and is_point(end)):
                continue
            a = (float(start[0]), float(start[1]))
            b = (float(end[0]), float(end[1]))
            edges.append((a, b))
            points.extend((a, b))
        if not edges:
            continue
        source = str(identity.get("source_record_id") or candidate.get("source_record_id") or "")
        occurrence = str(identity.get("occurrence_id") or candidate.get("occurrence_id") or "")
        if not source or not occurrence:
            continue
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        span = opening.get("length")
        thickness = opening.get("wall_thickness")
        hosts.append(
            {
                "kind": "window",
                "host_kind": "window",
                "span": float(span) if span is not None else None,
                "thickness": float(thickness) if thickness is not None else None,
                "edges": edges,
                "bbox": (min(xs), min(ys), max(xs), max(ys)),
                "source_record_id": source,
                "occurrence_id": occurrence,
            }
        )
    return hosts


def _sheet_row(path: Path, drawing_number: str) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    wanted = str(drawing_number)
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            row = json.loads(text)
            if isinstance(row, dict) and str(row.get("drawing_number") or "") == wanted:
                return row
    return None


def _offset_pair(
    start: tuple[float, float],
    end: tuple[float, float],
    distance: float,
) -> list[tuple[tuple[float, float], tuple[float, float]]] | None:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return None
    nx = -dy / length
    ny = dx / length
    return [
        (
            (start[0] + nx * distance, start[1] + ny * distance),
            (end[0] + nx * distance, end[1] + ny * distance),
        ),
        (
            (start[0] - nx * distance, start[1] - ny * distance),
            (end[0] - nx * distance, end[1] - ny * distance),
        ),
    ]
