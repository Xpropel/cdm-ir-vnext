"""轴线几何：族分裂、去重、近旁文字、轴号泡。提取器与装配器共用，不依赖 grids。"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from statistics import median
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.primitives.paper_symbol import (
    INDEX_TOKEN_RE,
    SAME_AS_MARKERS,
    confirmed_index_circle,
    paper_circle_role,
)


ANGLE_TOLERANCE = math.radians(5.0)
ORTHOGONAL_TOLERANCE = math.radians(10.0)

NUMERIC_LABEL_RE = re.compile(r"^\d{1,3}$")
LETTER_LABEL_RE = re.compile(r"^[A-Z]{1,3}$", re.IGNORECASE)
COMPOUND_NUMERIC_RE = re.compile(r"^\d{1,3}/\d{1,3}$")
COMPOUND_LETTER_RE = re.compile(r"^[A-Z]{1,3}/\d{1,3}$", re.IGNORECASE)
# 门窗/防火门号不是轴号。单字母 C/M 仍可以是轴号；带数字或 FM 这类词头不行。
OPENING_MARK_HEADS = frozenset(
    {"FM", "GFM", "FJM", "GC", "MLC", "MM", "BYC", "LC", "CM", "MC"}
)
OPENING_MARK_BODY_RE = re.compile(
    r"^(?:GFM|FJM|FM|MM|MLC|CM|MC|GC|LC|BYC|M|C)\s*-?\s*\d+[A-Z]?$",
    re.IGNORECASE,
)

# 轴号泡纸面直径约 8–10mm；略放宽以吸收比例取整。
BUBBLE_PAPER_DIAMETER_MIN_MM = 6.0
BUBBLE_PAPER_DIAMETER_MAX_MM = 14.0
# 天正炸开后常剩圆心处的极小 CIRCLE + ATTRIB。
BUBBLE_MARKER_RADIUS_MAX_MM = 80.0
# 圈心允许偏离轴线延长线的余量，纸面毫米。世界坐标即纸面毫米的图幅上，
# 相邻轴只隔几十个单位，这个余量若按世界单位写死就会把邻轴的圈也吃进来。
BUBBLE_PERP_SLACK_MM = 0.5

# 比例解析与世界→纸面换算收敛到坐标框架；此处再导出以保住既有调用点。
from cdm_ir.primitives.coords import (  # noqa: E402, F401
    DEFAULT_SHEET_SCALE,
    paper_diameter_mm,
    parse_sheet_scale,
)


def source_record_id(revision_key: str, handle: str) -> str:
    return f"source-record:libredwg:{revision_key}:{handle}"


def overlay_insert_handles(occurrence_id: str) -> list[str]:
    """``occurrence:space/sheetXref/overlay/leaf`` 里的功能包装 INSERT。

    第一段是空间，第二段是整页包装块，最后一段是叶子实体。
    中间段才是轴网/柱截面/梁边线的落页实例。
    """

    raw = str(occurrence_id or "")
    if raw.startswith("occurrence:"):
        raw = raw[len("occurrence:") :]
    parts = [part.upper() for part in raw.split("/") if part]
    if len(parts) < 4:
        return []
    return parts[2:-1]


def overlay_insert_source_refs(occurrence_id: str, revision_key: str) -> list[str]:
    return [
        source_record_id(revision_key, handle)
        for handle in overlay_insert_handles(occurrence_id)
    ]


def bbox(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 4:
        return None
    try:
        return tuple(float(item) for item in value)  # type: ignore[return-value]
    except (TypeError, ValueError):
        return None


def inside(
    inner: tuple[float, float, float, float],
    outer: tuple[float, float, float, float],
) -> bool:
    return (
        inner[0] >= outer[0]
        and inner[1] >= outer[1]
        and inner[2] <= outer[2]
        and inner[3] <= outer[3]
    )


def point_in_bbox(x: float, y: float, box: tuple[float, float, float, float]) -> bool:
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def pad_bbox(
    box: tuple[float, float, float, float], fraction: float
) -> tuple[float, float, float, float]:
    width = box[2] - box[0]
    height = box[3] - box[1]
    return (
        box[0] - width * fraction,
        box[1] - height * fraction,
        box[2] + width * fraction,
        box[3] + height * fraction,
    )


def is_point(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) >= 2


def unit(value: Sequence[float]) -> tuple[float, float] | None:
    length = math.hypot(float(value[0]), float(value[1]))
    if length <= 1e-9:
        return None
    return float(value[0]) / length, float(value[1]) / length


def distance(first: Sequence[float], second: Sequence[float]) -> float:
    return math.hypot(float(first[0]) - float(second[0]), float(first[1]) - float(second[1]))


def dot(first: Sequence[float], second: Sequence[float]) -> float:
    return float(first[0]) * float(second[0]) + float(first[1]) * float(second[1])


def angle_distance(first: float, second: float) -> float:
    gap = abs(first - second) % math.pi
    return min(gap, math.pi - gap)


def apply_matrix(point: Sequence[float], matrix: Any) -> tuple[float, float, float]:
    values = [float(point[0]), float(point[1]), float(point[2]) if len(point) > 2 else 0.0, 1.0]
    if not isinstance(matrix, Sequence) or len(matrix) < 4:
        return values[0], values[1], values[2]
    result = [
        sum(float(matrix[row][column]) * values[column] for column in range(4))
        for row in range(3)
    ]
    return result[0], result[1], result[2]


def line_intersection(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> tuple[float, float] | None:
    denominator = (a[0] - b[0]) * (c[1] - d[1]) - (a[1] - b[1]) * (c[0] - d[0])
    if abs(denominator) <= 1e-9:
        return None
    determinant_ab = a[0] * b[1] - a[1] * b[0]
    determinant_cd = c[0] * d[1] - c[1] * d[0]
    return (
        (determinant_ab * (c[0] - d[0]) - (a[0] - b[0]) * determinant_cd) / denominator,
        (determinant_ab * (c[1] - d[1]) - (a[1] - b[1]) * determinant_cd) / denominator,
    )


def mean_direction(values: Iterable[Sequence[float]]) -> tuple[float, float] | None:
    items = list(values)
    if not items:
        return None
    reference = unit(items[0])
    if reference is None:
        return None
    aligned = []
    for item in items:
        vector = unit(item)
        if vector is None:
            continue
        aligned.append(vector if dot(vector, reference) >= 0.0 else (-vector[0], -vector[1]))
    return unit((sum(item[0] for item in aligned), sum(item[1] for item in aligned)))


def classify_axis_label(value: str) -> tuple[str, str] | None:
    text = str(value or "").strip().upper()
    if not text:
        return None
    if text in OPENING_MARK_HEADS or OPENING_MARK_BODY_RE.fullmatch(text):
        return None
    if NUMERIC_LABEL_RE.fullmatch(text) or COMPOUND_NUMERIC_RE.fullmatch(text):
        return text, "numeric"
    if LETTER_LABEL_RE.fullmatch(text) or COMPOUND_LETTER_RE.fullmatch(text):
        return text, "letter"
    return None


def label_rank(label: str | None, family: str) -> int | None:
    if label is None:
        return None
    head = str(label).split("/", 1)[0]
    if family == "numeric" and NUMERIC_LABEL_RE.fullmatch(head):
        return int(head)
    if family == "letter" and LETTER_LABEL_RE.fullmatch(head):
        result = 0
        for character in head.upper():
            result = result * 26 + ord(character) - 64
        return result
    return None


def bubble_kind(radius: float, scale: float) -> str | None:
    diameter = paper_diameter_mm(radius, scale)
    if BUBBLE_PAPER_DIAMETER_MIN_MM <= diameter <= BUBBLE_PAPER_DIAMETER_MAX_MM:
        return "standard"
    if 0.0 < float(radius) <= BUBBLE_MARKER_RADIUS_MAX_MM:
        return "marker"
    return None


def center_linetype_bonus(source_object: Mapping[str, Any]) -> bool:
    attributes = source_object.get("attributes") if isinstance(source_object.get("attributes"), Mapping) else {}
    raw = " ".join(
        [
            str(source_object.get("linetype") or ""),
            str(source_object.get("ltype") or ""),
            str(attributes.get("ltype") or ""),
            str(attributes.get("linetype") or ""),
            str(source_object.get("layer_name") or ""),
        ]
    ).upper()
    return any(token in raw for token in ("CENTER", "DASHDOT", "点划", "CENTERLINE"))


def line_endpoints(
    source_object: Mapping[str, Any],
    occurrence: Mapping[str, Any],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
) -> tuple[
    tuple[tuple[float, float], tuple[float, float]] | None,
    str,
    tuple[tuple[float, float], tuple[float, float]] | None,
]:
    geometry = geometries.get(str(source_object.get("geometry_ref") or ""), {})
    data = geometry.get("data") if isinstance(geometry, Mapping) else None
    matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
    if isinstance(data, Mapping) and is_point(data.get("start")) and is_point(data.get("end")):
        start = apply_matrix(data["start"], matrix)
        end = apply_matrix(data["end"], matrix)
        raw_endpoints = (
            (float(data["start"][0]), float(data["start"][1])),
            (float(data["end"][0]), float(data["end"][1])),
        )
        return (
            ((start[0], start[1]), (end[0], end[1])),
            "cad_geometry_with_occurrence_transform",
            raw_endpoints,
        )
    occurrence_bbox = bbox(occurrence.get("bbox"))
    if occurrence_bbox is None:
        return None, "unresolved", None
    width = occurrence_bbox[2] - occurrence_bbox[0]
    height = occurrence_bbox[3] - occurrence_bbox[1]
    if width > 20.0 * max(height, 1e-9):
        y = (occurrence_bbox[1] + occurrence_bbox[3]) / 2.0
        return ((occurrence_bbox[0], y), (occurrence_bbox[2], y)), "occurrence_bbox_fallback", None
    if height > 20.0 * max(width, 1e-9):
        x = (occurrence_bbox[0] + occurrence_bbox[2]) / 2.0
        return ((x, occurrence_bbox[1]), (x, occurrence_bbox[3])), "occurrence_bbox_fallback", None
    return None, "unresolved", None


def collect_view_lines(
    context: Mapping[str, Any],
    *,
    view_bbox: tuple[float, float, float, float],
    revision_key: str,
    objects_by_ref: Mapping[str, Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
    layer_role,
) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for occurrence in occurrences:
        occurrence_bbox = bbox(occurrence.get("bbox"))
        if occurrence_bbox is None or not inside(occurrence_bbox, view_bbox):
            continue
        source_object = objects_by_ref.get(str(occurrence.get("object") or ""))
        if not source_object or source_object.get("dxf") != "LINE":
            continue
        role = layer_role(str(source_object.get("layer_name") or ""))
        if role == "other":
            continue
        endpoints, endpoint_basis, raw_endpoints = line_endpoints(
            source_object,
            occurrence,
            geometries,
            transforms,
        )
        if endpoints is None:
            continue
        start, end = endpoints
        length = distance(start, end)
        direction = unit((end[0] - start[0], end[1] - start[1]))
        if direction is None:
            continue
        handle = str(source_object.get("handle") or "")
        lines.append(
            {
                "start": start,
                "end": end,
                "midpoint": ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0),
                "direction": direction,
                "angle": math.atan2(direction[1], direction[0]) % math.pi,
                "length": length,
                "layer_role": role,
                "layer_name": str(source_object.get("layer_name") or ""),
                "linetype_center": center_linetype_bonus(source_object),
                "raw_start": raw_endpoints[0] if raw_endpoints else None,
                "raw_end": raw_endpoints[1] if raw_endpoints else None,
                "geometry_ref": {
                    "drawing_number": str(context["drawing_number"]),
                    "source_record_id": source_record_id(revision_key, handle),
                    "occurrence_id": f"occurrence:{occurrence['occurrence_path']}",
                    "cad_object_ref": source_object.get("source_id"),
                    "cad_geometry_ref": source_object.get("geometry_ref"),
                    "endpoint_basis": endpoint_basis,
                },
            }
        )
    return lines


def collect_view_circles(
    context: Mapping[str, Any],
    *,
    view_bbox: tuple[float, float, float, float],
    revision_key: str,
    objects_by_ref: Mapping[str, Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
) -> list[dict[str, Any]]:
    del context
    circles: list[dict[str, Any]] = []
    padded = pad_bbox(view_bbox, 0.08)
    for occurrence in occurrences:
        occurrence_bbox = bbox(occurrence.get("bbox"))
        source_object = objects_by_ref.get(str(occurrence.get("object") or ""), {})
        if source_object.get("dxf") != "CIRCLE":
            continue
        geometry = geometries.get(str(source_object.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
        center = None
        radius = None
        if isinstance(data, Mapping) and is_point(data.get("center")) and data.get("radius") is not None:
            world = apply_matrix(data["center"], matrix)
            center = (world[0], world[1])
            radius = float(data["radius"])
        elif occurrence_bbox is not None:
            center = (
                (occurrence_bbox[0] + occurrence_bbox[2]) / 2.0,
                (occurrence_bbox[1] + occurrence_bbox[3]) / 2.0,
            )
            radius = max(occurrence_bbox[2] - occurrence_bbox[0], occurrence_bbox[3] - occurrence_bbox[1]) / 2.0
        if center is None or radius is None or radius <= 0:
            continue
        if not point_in_bbox(center[0], center[1], padded):
            continue
        handle = str(source_object.get("handle") or "")
        circles.append(
            {
                "center": center,
                "radius": radius,
                "layer_name": str(source_object.get("layer_name") or ""),
                "linetype_center": center_linetype_bonus(source_object),
                "source_record_id": source_record_id(revision_key, handle),
                "handle": handle,
                "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or handle}",
            }
        )
    return circles


def collect_view_axis_labels(
    view_bbox: tuple[float, float, float, float],
    objects: Sequence[Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
    objects_by_ref: Mapping[str, Mapping[str, Any]],
    revision_key: str,
) -> list[dict[str, Any]]:
    del objects
    result: list[dict[str, Any]] = []
    padded = pad_bbox(view_bbox, 0.08)
    for occurrence in occurrences:
        occurrence_bbox = bbox(occurrence.get("bbox"))
        if occurrence_bbox is None:
            continue
        center = (
            (occurrence_bbox[0] + occurrence_bbox[2]) / 2.0,
            (occurrence_bbox[1] + occurrence_bbox[3]) / 2.0,
        )
        if not point_in_bbox(center[0], center[1], padded):
            continue
        source_object = objects_by_ref.get(str(occurrence.get("object") or ""), {})
        classified = classify_axis_label(
            str(source_object.get("text") or source_object.get("text_value") or "")
        )
        if classified is None:
            continue
        value, family = classified
        handle = str(source_object.get("handle") or "")
        result.append(
            {
                "value": value,
                "family": family,
                "center": center,
                "source_record_id": source_record_id(revision_key, handle),
                "handle": handle,
                "occurrence_id": f"occurrence:{occurrence['occurrence_path']}",
            }
        )
    return result


def collect_view_symbol_texts(
    view_bbox: tuple[float, float, float, float],
    occurrences: Sequence[Mapping[str, Any]],
    objects_by_ref: Mapping[str, Mapping[str, Any]],
    revision_key: str,
) -> list[dict[str, Any]]:
    """轴号、索引号、余同：只收圆内/轴端用得上的短字，不是就近搜索窗。"""

    result: list[dict[str, Any]] = []
    padded = pad_bbox(view_bbox, 0.08)
    for occurrence in occurrences:
        occurrence_bbox = bbox(occurrence.get("bbox"))
        if occurrence_bbox is None:
            continue
        center = (
            (occurrence_bbox[0] + occurrence_bbox[2]) / 2.0,
            (occurrence_bbox[1] + occurrence_bbox[3]) / 2.0,
        )
        if not point_in_bbox(center[0], center[1], padded):
            continue
        source_object = objects_by_ref.get(str(occurrence.get("object") or ""), {})
        text = str(source_object.get("text") or source_object.get("text_value") or "").strip()
        if not text:
            continue
        classified = classify_axis_label(text)
        if (
            classified is None
            and not INDEX_TOKEN_RE.fullmatch(text)
            and text not in SAME_AS_MARKERS
        ):
            continue
        handle = str(source_object.get("handle") or "")
        result.append(
            {
                "value": classified[0] if classified else text,
                "family": classified[1] if classified else "index",
                "center": center,
                "source_record_id": source_record_id(revision_key, handle),
                "handle": handle,
                "occurrence_id": f"occurrence:{occurrence['occurrence_path']}",
            }
        )
    return result


def collect_index_circles(
    circles: Sequence[Mapping[str, Any]],
    texts: Sequence[Mapping[str, Any]],
    *,
    paired_circle_refs: Sequence[str],
    scale: float,
) -> list[dict[str, Any]]:
    """未配上轴线的同径圆：圆内有索引号才成立，直径只是分类器。"""

    paired = {str(ref) for ref in paired_circle_refs if ref}
    found: list[dict[str, Any]] = []
    for circle in circles:
        ref = str(circle.get("source_record_id") or "")
        if ref in paired:
            continue
        radius = float(circle.get("radius") or 0.0)
        if radius <= 0:
            continue
        interior = [
            item
            for item in texts
            if distance(circle["center"], item["center"]) <= radius * 1.15
        ]
        diameter = paper_diameter_mm(radius, scale)
        if not confirmed_index_circle(
            diameter,
            on_axis_extension=False,
            interior_texts=[str(item.get("value") or "") for item in interior],
        ):
            continue
        found.append(
            {
                "role": paper_circle_role(diameter, on_axis_extension=False),
                "center": circle["center"],
                "radius": radius,
                "paper_diameter_mm": diameter,
                "source_record_id": ref,
                "handle": circle.get("handle"),
                "text_refs": [
                    item.get("source_record_id")
                    for item in interior
                    if item.get("source_record_id")
                ],
            }
        )
    return found


_TEMPLATE_IGNORE_DXF = frozenset({"BLOCK", "ENDBLK", "DICTIONARY"})
_TEMPLATE_CIRCLE_RADIUS_MAX = 2.0
_COLUMN_SECTION_TEXT_DXF = frozenset({"TEXT", "MTEXT", "ATTDEF", "ATTRIB"})
_COLUMN_SECTION_POLY_MIN = 8
_COLUMN_SECTION_POLY_MAX = 16
_COLUMN_SECTION_CHILD_MAX = 80
_COLUMN_SECTION_SIZE_MIN = 150.0
_COLUMN_SECTION_SIZE_MAX = 2500.0
_COLUMN_SECTION_SIZE_TOL = 25.0


def collect_symbol_template_refs(
    objects: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
    *,
    revision_key: str,
) -> list[str]:
    """天正轴号泡 / 索引圈的块定义：圆+属性，或属性+多段线。看图形差，不看块名。"""

    by_owner: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    headers: dict[str, Mapping[str, Any]] = {}
    placed: set[str] = set()
    for item in objects:
        owner = str(item.get("owner_ref") or "")
        if owner:
            by_owner[owner].append(item)
        if item.get("dxf") == "BLOCK_HEADER" and item.get("source_id"):
            headers[str(item["source_id"])] = item
        if item.get("dxf") == "INSERT" and item.get("block_definition_ref"):
            placed.add(str(item["block_definition_ref"]))

    refs: list[str] = []
    for owner, children in by_owner.items():
        if owner not in headers or owner not in placed:
            continue
        content = [
            child
            for child in children
            if child.get("dxf") not in _TEMPLATE_IGNORE_DXF
        ]
        counts = Counter(str(child.get("dxf") or "") for child in content)
        circles = [child for child in content if child.get("dxf") == "CIRCLE"]
        attdefs = [child for child in content if child.get("dxf") == "ATTDEF"]
        if (
            len(circles) == 1
            and 1 <= len(attdefs) <= 2
            and sum(counts.values()) <= 5
        ):
            radius = _definition_circle_radius(circles[0], geometries)
            if radius is None or radius > _TEMPLATE_CIRCLE_RADIUS_MAX:
                continue
            for child in (*circles, *attdefs):
                handle = str(child.get("handle") or "")
                if handle:
                    refs.append(source_record_id(revision_key, handle))
            continue
        if (
            len(attdefs) == 1
            and counts.get("LWPOLYLINE", 0) == 1
            and sum(counts.values()) <= 3
        ):
            handle = str(attdefs[0].get("handle") or "")
            if handle:
                refs.append(source_record_id(revision_key, handle))
    return list(dict.fromkeys(refs))


def collect_column_section_overlay_refs(
    objects: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
    *,
    revision_key: str,
    matching_sizes: Sequence[tuple[float, float]] = (),
    size_tol: float = _COLUMN_SECTION_SIZE_TOL,
) -> list[str]:
    """柱截面阵列包装 INSERT：封闭矩形 + 同数填充，无文字。看组成，不看块名。

    只回填已成立柱族的落页实例，不新开 CandidateGroup。
    ``matching_sizes`` 有值时，阵列里每一种截面都要能对上已有柱。
    """

    by_owner: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    headers: set[str] = set()
    inserts_by_def: dict[str, list[str]] = defaultdict(list)
    for item in objects:
        owner = str(item.get("owner_ref") or "")
        if owner:
            by_owner[owner].append(item)
        if item.get("dxf") == "BLOCK_HEADER" and item.get("source_id"):
            headers.add(str(item["source_id"]))
        if item.get("dxf") == "INSERT" and item.get("block_definition_ref"):
            handle = str(item.get("handle") or "")
            if handle:
                inserts_by_def[str(item["block_definition_ref"])].append(handle)

    allowed = {_normalized_section_size(width, depth) for width, depth in matching_sizes}
    allowed.discard(None)
    refs: list[str] = []
    for owner, children in by_owner.items():
        if owner not in headers or owner not in inserts_by_def:
            continue
        content = [
            child
            for child in children
            if child.get("dxf") not in _TEMPLATE_IGNORE_DXF
        ]
        if not (1 <= len(content) <= _COLUMN_SECTION_CHILD_MAX):
            continue
        if any(str(child.get("dxf") or "") in _COLUMN_SECTION_TEXT_DXF for child in content):
            continue
        polys = [child for child in content if child.get("dxf") == "LWPOLYLINE"]
        hatches = [child for child in content if child.get("dxf") == "HATCH"]
        if not (
            _COLUMN_SECTION_POLY_MIN <= len(polys) <= _COLUMN_SECTION_POLY_MAX
            and len(hatches) == len(polys)
        ):
            continue
        sizes: list[tuple[float, float]] = []
        accepted = True
        for poly in polys:
            size = _closed_rect_size(poly, geometries)
            if size is None:
                accepted = False
                break
            sizes.append(size)
        if not accepted:
            continue
        unique = set(sizes)
        if allowed and not all(
            any(
                abs(size[0] - item[0]) <= size_tol and abs(size[1] - item[1]) <= size_tol
                for item in allowed
            )
            for size in unique
        ):
            continue
        for handle in inserts_by_def[owner]:
            refs.append(source_record_id(revision_key, handle))
    return list(dict.fromkeys(refs))


def _normalized_section_size(
    width: float,
    depth: float,
) -> tuple[float, float] | None:
    try:
        first = float(width)
        second = float(depth)
    except (TypeError, ValueError):
        return None
    if min(first, second) < _COLUMN_SECTION_SIZE_MIN:
        return None
    if max(first, second) > _COLUMN_SECTION_SIZE_MAX:
        return None
    ordered = (min(first, second), max(first, second))
    return (round(ordered[0], 1), round(ordered[1], 1))


def _closed_rect_size(
    child: Mapping[str, Any],
    geometries: Mapping[str, Mapping[str, Any]],
) -> tuple[float, float] | None:
    geometry = geometries.get(str(child.get("geometry_ref") or ""), {})
    data = geometry.get("data") if isinstance(geometry, Mapping) else None
    if not isinstance(data, Mapping) or not data.get("closed"):
        return None
    points = data.get("points") or data.get("vertices")
    if not isinstance(points, Sequence) or len(points) < 3:
        return None
    try:
        xs = [float(point[0]) for point in points]
        ys = [float(point[1]) for point in points]
    except (TypeError, ValueError, IndexError):
        return None
    return _normalized_section_size(max(xs) - min(xs), max(ys) - min(ys))


def _definition_circle_radius(
    circle: Mapping[str, Any],
    geometries: Mapping[str, Mapping[str, Any]],
) -> float | None:
    geometry = geometries.get(str(circle.get("geometry_ref") or ""), {})
    data = geometry.get("data") if isinstance(geometry, Mapping) else None
    if not isinstance(data, Mapping) or data.get("radius") is None:
        return None
    try:
        return float(data["radius"])
    except (TypeError, ValueError):
        return None


def extension_window(
    view_bbox: tuple[float, float, float, float],
) -> tuple[float, float, float]:
    span = max(view_bbox[2] - view_bbox[0], view_bbox[3] - view_bbox[1], 1.0)
    return (0.015 * span, 0.15 * span, 0.03 * span)


def point_on_axis_extension(
    point: Sequence[float],
    line: Mapping[str, Any],
    *,
    max_perp: float,
    max_beyond: float,
    max_inward: float,
) -> float | None:
    start = line["start"]
    end = line["end"]
    direction = unit((end[0] - start[0], end[1] - start[1]))
    if direction is None:
        return None
    vector = (float(point[0]) - float(start[0]), float(point[1]) - float(start[1]))
    along = dot(vector, direction)
    perp = abs(dot(vector, (-direction[1], direction[0])))
    length = float(line.get("length") or distance(start, end))
    if perp > max_perp:
        return None
    if along < -max_beyond or along > length + max_beyond:
        return None
    if max_inward < along < length - max_inward:
        return None
    return perp


def match_axis_labels(
    lines: Sequence[Mapping[str, Any]],
    labels: Sequence[Mapping[str, Any]],
    view_bbox: tuple[float, float, float, float],
) -> dict[str, str]:
    max_perp, max_beyond, max_inward = extension_window(view_bbox)
    matches: dict[str, str] = {}
    used: set[int] = set()
    for line in lines:
        candidates: list[tuple[float, int, str]] = []
        for index, label in enumerate(labels):
            if index in used:
                continue
            if classify_axis_label(str(label.get("value") or "")) is None:
                continue
            perp = point_on_axis_extension(
                label["center"],
                line,
                max_perp=max_perp,
                max_beyond=max_beyond,
                max_inward=max_inward,
            )
            if perp is None:
                continue
            reach = min(
                distance(line["start"], label["center"]),
                distance(line["end"], label["center"]),
            )
            candidates.append((reach + perp, index, str(label["value"])))
        if candidates:
            _, index, value = min(candidates)
            used.add(index)
            matches[str(line["geometry_ref"]["occurrence_id"])] = value
    return matches


def pair_axis_bubbles(
    lines: Sequence[Mapping[str, Any]],
    circles: Sequence[Mapping[str, Any]],
    labels: Sequence[Mapping[str, Any]],
    *,
    view_bbox: tuple[float, float, float, float],
    scale: float,
    family: str | None = None,
) -> dict[str, dict[str, Any]]:
    """一对一：圆心在端点延长线上，圆内恰有一个短轴号。配不上的圆丢掉。"""

    max_perp, max_beyond, max_inward = extension_window(view_bbox)
    paper_search = max(5.0, BUBBLE_PAPER_DIAMETER_MAX_MM / 2.0) * scale
    candidates: list[tuple[float, int, int, Mapping[str, Any], Mapping[str, Any]]] = []
    for circle_index, circle in enumerate(circles):
        kind = bubble_kind(float(circle["radius"]), scale)
        if kind is None:
            continue
        text_radius = float(circle["radius"]) if kind == "standard" else paper_search
        inside_labels = []
        for label in labels:
            classified = classify_axis_label(str(label.get("value") or ""))
            if classified is None:
                continue
            if family and classified[1] != family:
                continue
            if distance(circle["center"], label["center"]) <= text_radius:
                inside_labels.append(label)
        if len(inside_labels) != 1:
            continue
        label = inside_labels[0]
        for line_index, line in enumerate(lines):
            perp = point_on_axis_extension(
                circle["center"],
                line,
                max_perp=max(
                    max_perp,
                    float(circle["radius"]) + BUBBLE_PERP_SLACK_MM * scale,
                ),
                max_beyond=max_beyond,
                max_inward=max_inward,
            )
            if perp is None:
                continue
            candidates.append((perp, line_index, circle_index, circle, label))
    candidates.sort(key=lambda item: item[0])
    paired: dict[str, dict[str, Any]] = {}
    used_lines: set[int] = set()
    used_circles: set[int] = set()
    for perp, line_index, circle_index, circle, label in candidates:
        if line_index in used_lines or circle_index in used_circles:
            continue
        used_lines.add(line_index)
        used_circles.add(circle_index)
        line = lines[line_index]
        paired[str(line["geometry_ref"]["occurrence_id"])] = {
            "value": str(label["value"]),
            "circle_ref": circle.get("source_record_id"),
            "text_ref": label.get("source_record_id"),
            "kind": bubble_kind(float(circle["radius"]), scale),
            "perp": perp,
        }
    return paired


def orthogonal_families(
    lines: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    clusters: list[dict[str, Any]] = []
    for line in sorted(lines, key=lambda item: float(item["length"]), reverse=True):
        for cluster in clusters:
            if angle_distance(float(line["angle"]), float(cluster["angle"])) <= ANGLE_TOLERANCE:
                cluster["lines"].append(dict(line))
                break
        else:
            clusters.append({"angle": float(line["angle"]), "lines": [dict(line)]})
    candidates = [cluster for cluster in clusters if len(cluster["lines"]) >= 2]
    best: tuple[float, list[dict[str, Any]], list[dict[str, Any]]] | None = None
    for index, first in enumerate(candidates):
        for second in candidates[index + 1 :]:
            separation = angle_distance(float(first["angle"]), float(second["angle"]))
            if abs(separation - math.pi / 2.0) > ORTHOGONAL_TOLERANCE:
                continue
            score = sum(float(item["length"]) for item in (*first["lines"], *second["lines"]))
            if best is None or score > best[0]:
                best = (score, first["lines"], second["lines"])
    return (best[1], best[2]) if best else None


def deduplicate_family(
    lines: Sequence[Mapping[str, Any]],
    view_bbox: tuple[float, float, float, float],
) -> list[dict[str, Any]]:
    """合并共线且轴向相接的碎段，保留并排平面的不相交有限轴段。"""

    direction = mean_direction(item["direction"] for item in lines)
    if direction is None:
        return []
    direction = _canonical_axis_direction(direction)
    normal = (-direction[1], direction[0])
    tolerance = max(1.0, 0.00005 * max(view_bbox[2] - view_bbox[0], view_bbox[3] - view_bbox[1]))
    prepared: list[dict[str, Any]] = []
    for item in lines:
        line = dict(item)
        start, end = line.get("start"), line.get("end")
        if not (is_point(start) and is_point(end)):
            continue
        line["cluster_position"] = dot(line["midpoint"], normal)
        line["_axis_span"] = tuple(sorted((dot(start, direction), dot(end, direction))))
        prepared.append(line)
    prepared.sort(
        key=lambda item: (
            float(item["cluster_position"]),
            float(item["_axis_span"][0]),
            float(item["_axis_span"][1]),
            _axis_line_identity_key(item),
        )
    )

    # 法向接近只说明“可能共线”。先以 complete-link 形成数值误差带，
    # 再按轴向区间分组；并排平面上同一 y/x 的有限轴段不会互相吞掉。
    normal_bands: list[list[dict[str, Any]]] = []
    for line in prepared:
        position = float(line["cluster_position"])
        for band in normal_bands:
            positions = [float(item["cluster_position"]) for item in band]
            if max(abs(position - other) for other in positions) <= tolerance:
                band.append(line)
                break
        else:
            normal_bands.append([line])

    result: list[dict[str, Any]] = []
    for band in normal_bands:
        ordered = sorted(
            band,
            key=lambda item: (
                float(item["_axis_span"][0]),
                float(item["_axis_span"][1]),
                _axis_line_identity_key(item),
            ),
        )
        connected: list[dict[str, Any]] = []
        connected_end = -math.inf
        for line in ordered:
            start, end = line["_axis_span"]
            if connected and float(start) > connected_end + tolerance:
                result.append(
                    _merge_axis_segment_group(connected, direction, normal)
                )
                connected = []
                connected_end = -math.inf
            connected.append(line)
            connected_end = max(connected_end, float(end))
        if connected:
            result.append(_merge_axis_segment_group(connected, direction, normal))
    result.sort(
        key=lambda item: (
            float(item["cluster_position"]),
            min(dot(item["start"], direction), dot(item["end"], direction)),
            max(dot(item["start"], direction), dot(item["end"], direction)),
            _axis_line_identity_key(item),
        )
    )
    return result


def _canonical_axis_direction(
    direction: tuple[float, float],
) -> tuple[float, float]:
    if (abs(direction[0]) >= abs(direction[1]) and direction[0] < 0.0) or (
        abs(direction[0]) < abs(direction[1]) and direction[1] < 0.0
    ):
        return (-direction[0], -direction[1])
    return direction


def _axis_line_identity_key(line: Mapping[str, Any]) -> tuple[Any, ...]:
    geometry = line.get("geometry_ref")
    if not isinstance(geometry, Mapping):
        geometry = {}
    start, end = line.get("start"), line.get("end")
    endpoints: tuple[Any, ...] = ()
    if is_point(start) and is_point(end):
        endpoints = tuple(
            sorted(
                (
                    (round(float(start[0]), 6), round(float(start[1]), 6)),
                    (round(float(end[0]), 6), round(float(end[1]), 6)),
                )
            )
        )
    return (
        str(geometry.get("occurrence_id") or ""),
        str(geometry.get("source_record_id") or ""),
        endpoints,
    )


def _merge_axis_segment_group(
    members: Sequence[Mapping[str, Any]],
    direction: tuple[float, float],
    normal: tuple[float, float],
) -> dict[str, Any]:
    representative = min(
        members,
        key=lambda item: (
            -float(item.get("length") or 0.0),
            _axis_line_identity_key(item),
        ),
    )
    start_position = min(float(item["_axis_span"][0]) for item in members)
    end_position = max(float(item["_axis_span"][1]) for item in members)
    normal_position = float(
        median(float(item["cluster_position"]) for item in members)
    )
    start = (
        direction[0] * start_position + normal[0] * normal_position,
        direction[1] * start_position + normal[1] * normal_position,
    )
    end = (
        direction[0] * end_position + normal[0] * normal_position,
        direction[1] * end_position + normal[1] * normal_position,
    )
    geometry_refs: list[dict[str, Any]] = []
    seen_geometry: set[tuple[Any, ...]] = set()
    for item in members:
        nested = item.get("member_geometry_refs")
        candidates = (
            nested
            if isinstance(nested, Sequence) and not isinstance(nested, (str, bytes))
            else (item.get("geometry_ref"),)
        )
        for geometry in candidates:
            if not isinstance(geometry, Mapping):
                continue
            key = (
                str(geometry.get("occurrence_id") or ""),
                str(geometry.get("source_record_id") or ""),
                str(geometry.get("cad_geometry_ref") or ""),
            )
            if key in seen_geometry:
                continue
            seen_geometry.add(key)
            geometry_refs.append(dict(geometry))
    geometry_refs.sort(
        key=lambda item: (
            str(item.get("occurrence_id") or ""),
            str(item.get("source_record_id") or ""),
            str(item.get("cad_geometry_ref") or ""),
        )
    )
    merged = {
        key: value
        for key, value in dict(representative).items()
        if key != "_axis_span"
    }
    merged.update(
        {
            "start": start,
            "end": end,
            "midpoint": ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0),
            "direction": direction,
            "angle": math.atan2(direction[1], direction[0]) % math.pi,
            "length": end_position - start_position,
            "cluster_position": normal_position,
            "member_geometry_refs": geometry_refs,
            "axis_segment_member_count": len(members),
            "deduplication_basis": (
                "single_axis_segment"
                if len(members) <= 1
                else "collinear_overlapping_or_continuous_segments"
            ),
        }
    )
    return merged


def order_family(
    lines: Sequence[Mapping[str, Any]],
    family: str,
    observed_labels: Mapping[str, str],
) -> list[dict[str, Any]]:
    direction = mean_direction(item["direction"] for item in lines)
    if direction is None:
        return list(lines)
    direction = _canonical_axis_direction(direction)
    normal = (-direction[1], direction[0])
    if family == "numeric":
        if (abs(normal[0]) >= abs(normal[1]) and normal[0] < 0.0) or (
            abs(normal[0]) < abs(normal[1]) and normal[1] < 0.0
        ):
            normal = (-normal[0], -normal[1])
    elif (abs(normal[1]) >= abs(normal[0]) and normal[1] < 0.0) or (
        abs(normal[1]) < abs(normal[0]) and normal[0] < 0.0
    ):
        normal = (-normal[0], -normal[1])
    del observed_labels
    return sorted(
        (dict(item) for item in lines),
        key=lambda item: (
            dot(item["midpoint"], normal),
            min(dot(item["start"], direction), dot(item["end"], direction)),
            max(dot(item["start"], direction), dot(item["end"], direction)),
            _axis_line_identity_key(item),
        ),
    )


def ordered_observed_labels(
    lines: Sequence[Mapping[str, Any]],
    labels: Mapping[str, str],
) -> list[str | None]:
    return [labels.get(str(item["geometry_ref"]["occurrence_id"])) for item in lines]


def axis_direction(axis: Mapping[str, Any]) -> tuple[float, float] | None:
    raw = axis.get("direction")
    if isinstance(raw, Sequence) and len(raw) >= 2:
        found = unit((float(raw[0]), float(raw[1])))
        if found is not None:
            return found
    start = axis.get("start")
    end = axis.get("end")
    if not (isinstance(start, Sequence) and isinstance(end, Sequence)):
        return None
    return unit((float(end[0]) - float(start[0]), float(end[1]) - float(start[1])))


def family_position_unit(axes: Sequence[Mapping[str, Any]]) -> tuple[float, float] | None:
    """轴线法向，指向位置增大的一侧。不用两根轴中点连线（长短不一会把轴系拧斜）。"""

    direction = mean_direction(
        item for item in (axis_direction(axis) for axis in axes) if item is not None
    )
    if direction is None:
        return None
    normal = (-direction[1], direction[0])
    if len(axes) >= 2:
        first = axes[0]["midpoint"]
        last = axes[-1]["midpoint"]
        if dot((last[0] - first[0], last[1] - first[1]), normal) < 0.0:
            normal = (-normal[0], -normal[1])
    return normal


def page_key(detection: Mapping[str, Any]) -> str:
    """Per-page dict key for the assembly layer.

    ``view_ref`` is unique per sheet; ``drawing_number`` is not — a set whose
    title blocks carry no number gives every page the same empty string, which
    silently folds the whole set onto one entry.
    """

    return (
        str(detection.get("view_ref") or "").strip()
        or str(detection.get("drawing_number") or "").strip()
    )


def family_positions(axes: Sequence[Mapping[str, Any]]) -> list[float]:
    axis_unit = family_position_unit(axes)
    if axis_unit is None:
        return [
            float(axis["cluster_position"])
            for axis in axes
            if axis.get("cluster_position") is not None
        ]
    return [dot(axis["midpoint"], axis_unit) for axis in axes]


def view_basis(detection: Mapping[str, Any]) -> dict[str, Any] | None:
    numeric = detection["numeric_axes"]
    letter = detection["letter_axes"]
    if len(numeric) < 2 or len(letter) < 2:
        return None
    x_unit = family_position_unit(numeric)
    y_unit = family_position_unit(letter)
    if x_unit is None or y_unit is None or abs(dot(x_unit, y_unit)) > math.sin(ORTHOGONAL_TOLERANCE):
        return None
    origin = line_intersection(
        numeric[0]["start"],
        numeric[0]["end"],
        letter[0]["start"],
        letter[0]["end"],
    )
    if origin is None:
        return None
    return {
        "origin": origin,
        "x_unit": x_unit,
        "y_unit": y_unit,
        "x_positions": [
            dot((item["midpoint"][0] - origin[0], item["midpoint"][1] - origin[1]), x_unit)
            for item in numeric
        ],
        "y_positions": [
            dot((item["midpoint"][0] - origin[0], item["midpoint"][1] - origin[1]), y_unit)
            for item in letter
        ],
    }


def shared_scale(
    reference_x: Sequence[float],
    reference_y: Sequence[float],
    view_x: Sequence[float],
    view_y: Sequence[float],
) -> float | None:
    if len(reference_x) != len(view_x) or len(reference_y) != len(view_y):
        return None
    reference_x_span = reference_x[-1] - reference_x[0]
    reference_y_span = reference_y[-1] - reference_y[0]
    view_x_span = view_x[-1] - view_x[0]
    view_y_span = view_y[-1] - view_y[0]
    if min(reference_x_span, reference_y_span, view_x_span, view_y_span) <= 0.0:
        return None
    scale_x = reference_x_span / view_x_span
    scale_y = reference_y_span / view_y_span
    if abs(scale_x - scale_y) / max(scale_x, scale_y) > 0.02:
        return None
    scale = (scale_x + scale_y) / 2.0
    for expected, actual in ((reference_x, view_x), (reference_y, view_y)):
        expected_span = expected[-1] - expected[0]
        tolerance = max(2.0, expected_span * 0.01)
        for expected_value, actual_value in zip(expected, actual):
            if abs((actual_value - actual[0]) * scale - (expected_value - expected[0])) > tolerance:
                return None
    return scale


def affine_transform(
    origin: tuple[float, float],
    x_unit: tuple[float, float],
    y_unit: tuple[float, float],
    scale: float,
    *,
    unit_status: str,
    unit_basis: str,
    grid_ref: str,
    grid_unit: str = "mm",
    grid_origin: tuple[float, float] = (0.0, 0.0),
) -> dict[str, Any]:
    return {
        "transform_kind": "detected_orthogonal_affine_2d_embedded_in_3d",
        "equation": "building_local = project(view_coordinate - detected_grid_origin)",
        "matrix_4x4": [
            [
                scale * x_unit[0],
                scale * x_unit[1],
                0.0,
                grid_origin[0] - scale * dot(origin, x_unit),
            ],
            [
                scale * y_unit[0],
                scale * y_unit[1],
                0.0,
                grid_origin[1] - scale * dot(origin, y_unit),
            ],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        "view_origin": [origin[0], origin[1], 0.0],
        "building_origin": [grid_origin[0], grid_origin[1], 0.0],
        "scale": scale,
        "rotation_degrees": math.degrees(math.atan2(x_unit[1], x_unit[0])),
        "length_unit": grid_unit if unit_status == "resolved" else None,
        "unit_status": unit_status,
        "unit_basis": unit_basis,
        "grid_system_ref": grid_ref,
        "basis": "detected_axis_geometry_and_cross_view_repeated_spacing",
    }


def swap_axis_families(detection: Mapping[str, Any]) -> dict[str, Any]:
    swapped = dict(detection)
    swapped["numeric_axes"] = list(detection.get("letter_axes") or [])
    swapped["letter_axes"] = list(detection.get("numeric_axes") or [])
    swapped["numeric_labels"] = list(detection.get("letter_labels") or [])
    swapped["letter_labels"] = list(detection.get("numeric_labels") or [])
    swapped["numeric_label_states"] = list(detection.get("letter_label_states") or [])
    swapped["letter_label_states"] = list(detection.get("numeric_label_states") or [])
    basis = dict(detection.get("recognition_basis") or {})
    basis["family_assignment"] = "swapped_to_match_reference"
    swapped["recognition_basis"] = basis
    return swapped
