"""通用线网引擎：把 _t3 导出炸成基础实体的管网线拼回链与网络。

几何在通用层，身份在专业规则包（plumbing.pipe_run / hvac.duct_run）。
本模块只做四件事，全部专业无关：

1. **收线**：一页视图内的 LINE / 开口折线 / ARC 走
   ``primitives.view_collect.collect_view_lines``（唯一收集实现）；
   SPLINE 先按采样折线重编码再进同一收集器——实体类型只是路径的编码。
2. **链化**：端点吻合 + 同向共线接续拼成链；容差一律纸面毫米，
   经 ``primitives.coords`` 按本页出图比例换算，禁止世界毫米裸阈值。
3. **双线配对**：平行等距的两条链合成一条「双线走廊」（暖通矩形风管、
   大管径给水的画法；与结施梁双线同构，但本层不 import observations）。
4. **成网**：链在端点交汇处结成节点（三通/弯头/接入点候选）。

身份绑定由专业规则包完成：本层把链/走廊/节点连同该页标注交给
``disciplines.<x>.rules`` 的绑定函数；绑不到身份的链保持
``unresolved`` 并保留全部证据——不许为凑数硬绑。

图签/说明/图例区的线不成链：优先用分区产物（sheet_regions），
其次 documents 的 title_block 区，都没有时用图框右缘竖条启发式
（_t3/本院图签方言，见 ``NetworkParams.title_strip_paper_mm``）。
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from cdm_ir.core.facts import load_cad_facts
from cdm_ir.core.io import read_jsonl, write_json, write_jsonl
from cdm_ir.core.revision import revision_key
from cdm_ir.dialects import get_dialect_pack
from cdm_ir.primitives.coords import parse_sheet_scale, sheet_box_to_world
from cdm_ir.primitives.leaders import ViewLine
from cdm_ir.primitives.view_collect import (
    TEXT_DXF_TYPES,
    apply_matrix,
    bbox4,
    center_in_bbox,
    collect_view_lines,
    occurrence_world_bbox,
    source_record_id,
)

SCHEMA_VERSION = "0.1.0"
PACKAGE_KIND = "cdm-ir-pipe-network"

#: 分桶收线：本页全部开口路径，不按引线尺度截断。
_COLLECT_MAX_EXTENT = 1.0e12
_COLLECT_MAX_POLYLINE_POINTS = 10_000

#: 图签区在图框归一纸面里的排除框来源标记。
FURNITURE_SOURCE_SHEET_REGIONS = "sheet_regions"
FURNITURE_SOURCE_TITLE_REGION = "documents_title_block"
FURNITURE_SOURCE_FRAME_STRIP = "frame_edge_strip"


def accept_any_layer(_leaf: str) -> bool:
    """图层名是编码不是规则：所有层的线都参与链化。"""

    return True


def _box4(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 4:
        return None
    try:
        return (float(value[0]), float(value[1]), float(value[2]), float(value[3]))
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class NetworkParams:
    """链化 / 双线 / 成网的几何判据（纸面毫米）。

    默认值是引擎中性值；专业判据（最小链长、双线间距范围等）由
    专业规则包给出并注明依据（国标或 _t3 方言），见
    ``disciplines.plumbing.rules.pipe_run.NETWORK_PARAMS`` 与
    ``disciplines.hvac.rules.duct_run.NETWORK_PARAMS``。
    """

    #: 端点吻合容差。_t3 炸线端点有数值噪声；取约一个粗线宽。
    join_tol_paper_mm: float = 1.0
    #: 同向共线接续的方向容差（度）。超过即弯头，不接续。
    angle_tol_deg: float = 8.0
    #: 短于此的链丢弃（炸开文字笔画、符号残线），成员计入 residual。
    #: 2 纸面毫米仍高于常见炸字笔画，但收得下管件之间的短干管。
    min_chain_paper_mm: float = 2.0
    #: 双线走廊净距范围。
    corridor_min_gap_paper_mm: float = 0.6
    corridor_max_gap_paper_mm: float = 35.0
    #: 双线走廊两链投影重叠的最小长度。
    corridor_min_overlap_paper_mm: float = 4.0
    #: 参与双线配对的链必须基本笔直（端距/折线长）。
    corridor_straightness: float = 0.9
    #: 双线两壁长度比下限（短/长）。图面语法：一对管壁大体等长；
    #: 长轴线与一段短平行线不是双线画法。
    corridor_min_length_ratio: float = 0.4
    #: 链端点吸附到节点 / 立管符号的容差。
    node_attach_paper_mm: float = 1.5
    #: 注写沿链就位的法向带宽（专业绑定用）。
    on_chain_band_paper_mm: float = 2.5
    #: 指示路径对象端落到链上的容差（专业绑定用）。
    object_end_band_paper_mm: float = 1.5
    #: 图框右缘图签竖条宽度（_t3/本院方言：图签沿右缘 0–80mm，
    #: 平面内容 90mm 起；无分区产物时的启发式排除）。
    title_strip_paper_mm: float = 85.0
    #: SPLINE 采样折线的最大点数。
    spline_sample_points: int = 8

    def world(self, paper_mm: float, scale: float) -> float:
        """纸面毫米 → 世界毫米。唯一换算出口，禁止裸阈值。"""

        return float(paper_mm) * float(scale)


# ---------------------------------------------------------------------------
# SPLINE 重编码：采样折线只是另一种路径编码，进同一收集器。
# ---------------------------------------------------------------------------


def _spline_points(data: Mapping[str, Any]) -> list[tuple[float, float]]:
    raw = data.get("fit_pts") or data.get("ctrl_pts") or ()
    points: list[tuple[float, float]] = []
    for item in raw:
        if isinstance(item, Mapping):
            try:
                points.append((float(item["x"]), float(item["y"])))
            except (KeyError, TypeError, ValueError):
                return []
        elif isinstance(item, Sequence) and len(item) >= 2:
            points.append((float(item[0]), float(item[1])))
    return points


def _downsample(points: Sequence[tuple[float, float]], limit: int) -> list[list[float]]:
    if len(points) <= limit:
        return [[x, y] for x, y in points]
    step = (len(points) - 1) / (limit - 1)
    picked = [points[round(index * step)] for index in range(limit)]
    picked[0], picked[-1] = points[0], points[-1]
    return [[x, y] for x, y in picked]


def encode_splines_as_polylines(
    objects: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
    *,
    sample_points: int = 8,
) -> tuple[list[dict[str, Any]], dict[str, Mapping[str, Any]]]:
    """SPLINE → 开口折线影子对象。收集循环仍是 collect_view_lines。"""

    shadow_objects: list[dict[str, Any]] = []
    shadow_geometries: dict[str, Mapping[str, Any]] = dict(geometries)
    for source in objects:
        if source.get("dxf") != "SPLINE":
            continue
        geometry = geometries.get(str(source.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        points = _spline_points(data)
        if len(points) < 2:
            continue
        key = f"spline-as-polyline:{source.get('geometry_ref')}"
        shadow_geometries[key] = {
            "data": {"points": _downsample(points, max(int(sample_points), 2))}
        }
        shadow = dict(source)
        shadow["dxf"] = "POLYLINE"
        shadow["geometry_ref"] = key
        shadow_objects.append(shadow)
    return shadow_objects, shadow_geometries


PATH_DXF = frozenset(
    {"LINE", "LWPOLYLINE", "POLYLINE", "POLYLINE_2D", "ARC", "SPLINE"}
)


def _xy_any(value: Any) -> tuple[float, float] | None:
    if isinstance(value, Mapping):
        try:
            return (float(value["x"]), float(value["y"]))
        except (KeyError, TypeError, ValueError):
            return None
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) >= 2:
        return (float(value[0]), float(value[1]))
    return None


def network_occurrence_bbox(
    source: Mapping[str, Any],
    occurrence: Mapping[str, Any],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
) -> tuple[float, float, float, float] | None:
    """本页线网用的世界盒。缺 occurrence.bbox 时从几何估，含 {x,y} 样条点。

    不改 ``view_collect`` 的全局 LINE 行为；只在 network 通道补盒。
    """

    box = bbox4(occurrence.get("bbox"))
    if box is not None:
        return box
    box = occurrence_world_bbox(source, occurrence, geometries, transforms)
    if box is not None:
        return box
    geometry = geometries.get(str(source.get("geometry_ref") or ""), {})
    data = geometry.get("data") if isinstance(geometry, Mapping) else None
    if not isinstance(data, Mapping):
        return None
    points = _spline_points(data)
    if len(points) < 2:
        for key in ("start", "end", "center"):
            point = _xy_any(data.get(key))
            if point is not None:
                points.append(point)
        for item in data.get("points") or ():
            point = _xy_any(item)
            if point is not None:
                points.append(point)
        radius = data.get("radius")
        if len(points) == 1 and radius is not None:
            try:
                pad = float(radius)
            except (TypeError, ValueError):
                pad = 0.0
            if pad > 0:
                cx, cy = points[0]
                points = [(cx - pad, cy - pad), (cx + pad, cy + pad)]
    if len(points) < 2:
        return None
    matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
    world = [apply_matrix(point, matrix) for point in points]
    xs = [point[0] for point in world]
    ys = [point[1] for point in world]
    return (min(xs), min(ys), max(xs), max(ys))


def fill_network_occurrences(
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    objects: Sequence[Mapping[str, Any]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    """复制 occurrence 并补缺 bbox。原 facts 不改。"""

    objects_by_ref = {
        str(item.get("source_id")): item for item in objects if item.get("source_id")
    }
    filled: dict[str, list[dict[str, Any]]] = {}
    for ref, occurrences in occurrences_by_object.items():
        source = objects_by_ref.get(str(ref))
        copies: list[dict[str, Any]] = []
        for occurrence in occurrences:
            copy = dict(occurrence)
            if bbox4(copy.get("bbox")) is None and source is not None:
                box = network_occurrence_bbox(source, copy, geometries, transforms)
                if box is not None:
                    copy["bbox"] = [box[0], box[1], box[2], box[3]]
                    copy["bbox_source"] = "network_geometry"
            copies.append(copy)
        filled[str(ref)] = copies
    return filled


def index_linetypes_and_layers(
    objects: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Mapping[str, Any]], dict[str, str]]:
    """图层与 LTYPE 名索引。线型名是编码，只用来归点划（轴线）。"""

    layers: dict[str, Mapping[str, Any]] = {}
    ltypes: dict[str, str] = {}
    for item in objects:
        dxf = str(item.get("dxf") or "")
        kind = str(item.get("object_type") or "")
        if kind == "layer" or dxf == "LAYER":
            for key in (item.get("source_id"), item.get("handle")):
                if key:
                    layers[str(key)] = item
        if dxf == "LTYPE" or item.get("class") == "LTYPE":
            name = str(item.get("name") or "")
            for key in (item.get("source_id"), item.get("handle")):
                if key:
                    ltypes[str(key)] = name
    return layers, ltypes


#: 与 ``observations.line_kind`` 同序：双点划先于点划。本层不 import observations。
_PHANTOM_STROKE = ("PHANTOM", "DASHDOTDOT", "双点")
_CENTER_STROKE = ("CENTER", "DASHDOT", "点划", "CENTERLINE")


def _is_center_stroke(*tokens: str) -> bool:
    raw = " ".join(str(token or "") for token in tokens).upper()
    if any(token in raw for token in _PHANTOM_STROKE):
        return False
    return any(token in raw for token in _CENTER_STROKE)


def source_is_center_line(
    source: Mapping[str, Any] | None,
    layers: Mapping[str, Mapping[str, Any]],
    ltypes: Mapping[str, str],
) -> bool:
    """点划 / CENTER 是轴线画法，不收成水管。"""

    if source is None:
        return False
    layer = layers.get(str(source.get("layer_ref") or ""), {})
    linetype_ref = source.get("linetype_ref") or layer.get("linetype_ref")
    linetype_name = ltypes.get(str(linetype_ref or ""), "")
    layer_name = str(source.get("layer_name") or layer.get("name") or "")
    return _is_center_stroke(
        linetype_name,
        str(source.get("linetype") or source.get("linetype_name") or ""),
        layer_name,
    )


def drop_sheet_furniture_lines(
    lines: Sequence[ViewLine],
    objects_by_ref: Mapping[str, Mapping[str, Any]],
    block_names: Mapping[str, str],
) -> list[ViewLine]:
    """院标 / 图签框笔画不成管。页边家具，不是正文线网。"""

    pack = get_dialect_pack()
    kept: list[ViewLine] = []
    for line in lines:
        source = objects_by_ref.get(str(line.cad_object_ref or ""))
        owner = ""
        if source is not None:
            owner = block_names.get(str(source.get("owner_ref") or ""), "")
        if owner in pack.logo_block_names or owner in pack.title_frame_blocks:
            continue
        kept.append(line)
    return kept


def drop_center_lines(
    lines: Sequence[ViewLine],
    objects_by_ref: Mapping[str, Mapping[str, Any]],
    layers: Mapping[str, Mapping[str, Any]],
    ltypes: Mapping[str, str],
) -> tuple[list[ViewLine], list[ViewLine]]:
    kept: list[ViewLine] = []
    dropped: list[ViewLine] = []
    for line in lines:
        source = objects_by_ref.get(str(line.cad_object_ref or ""))
        if source_is_center_line(source, layers, ltypes):
            dropped.append(line)
        else:
            kept.append(line)
    return kept, dropped


def member_record(line: ViewLine) -> dict[str, Any]:
    return {
        "handle": line.handle,
        "source_record_id": line.source_record_id,
        "occurrence_id": line.occurrence_id,
    }


def uninstantiated_path_members(
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    revision_key: str,
    layers: Mapping[str, Mapping[str, Any]] | None = None,
    ltypes: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """无 occurrence 的路径实体：CAD-IR 里有几何，视图收集器进不去。

    句柄仍写入观察，coverage 才能引用。点划轴线不收。
    """

    layer_index = layers or {}
    ltype_index = ltypes or {}
    members: list[dict[str, Any]] = []
    for source in objects:
        if str(source.get("dxf") or "") not in PATH_DXF:
            continue
        if str(source.get("object_type") or "entity") not in {"", "entity"}:
            continue
        ref = str(source.get("source_id") or "")
        if ref and occurrences_by_object.get(ref):
            continue
        if source_is_center_line(source, layer_index, ltype_index):
            continue
        handle = str(source.get("handle") or "")
        if not handle:
            continue
        members.append(
            {
                "handle": handle,
                "source_record_id": source_record_id(revision_key, handle),
                "dxf": str(source.get("dxf") or ""),
                "basis": "uninstantiated_path_encoding",
            }
        )
    return members


def collect_network_view_lines(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
    spline_objects: Sequence[Mapping[str, Any]] = (),
    spline_geometries: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[ViewLine]:
    """一页的候选网络线：LINE / 开口折线 / ARC + 采样后的 SPLINE。"""

    collected = collect_view_lines(
        context=context,
        revision_key=revision_key,
        objects=objects,
        occurrences_by_object=occurrences_by_object,
        geometries=geometries,
        transforms=transforms,
        layer_predicate=accept_any_layer,
        include_open_polylines=True,
        max_extent=_COLLECT_MAX_EXTENT,
        max_polyline_points=_COLLECT_MAX_POLYLINE_POINTS,
    )
    if spline_objects:
        collected.extend(
            collect_view_lines(
                context=context,
                revision_key=revision_key,
                objects=spline_objects,
                occurrences_by_object=occurrences_by_object,
                geometries=spline_geometries or {},
                transforms=transforms,
                layer_predicate=accept_any_layer,
                include_open_polylines=True,
                max_extent=_COLLECT_MAX_EXTENT,
                max_polyline_points=_COLLECT_MAX_POLYLINE_POINTS,
            )
        )
    seen: set[tuple[str, str]] = set()
    unique: list[ViewLine] = []
    for line in collected:
        key = (line.handle, line.occurrence_id)
        if key in seen:
            continue
        seen.add(key)
        unique.append(line)
    return unique


def _point_in_furniture(
    point: tuple[float, float],
    furniture_boxes: Sequence[tuple[tuple[float, float, float, float], str]],
) -> bool:
    x, y = point
    return any(box[0] <= x <= box[2] and box[1] <= y <= box[3] for box, _source in furniture_boxes)


def collect_network_view_circles(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """本页 CIRCLE。立管/阀门圆钉唯一节点；轴号泡不在管网节点上。"""

    view_bbox = bbox4(context.get("bbox"))
    if view_bbox is None:
        return []
    found: list[dict[str, Any]] = []
    for source in objects:
        if str(source.get("dxf") or "") != "CIRCLE":
            continue
        geometry = geometries.get(str(source.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        local = _xy_any(data.get("center"))
        try:
            radius = float(data.get("radius") or 0.0)
        except (TypeError, ValueError):
            radius = 0.0
        if local is None or radius <= 0:
            continue
        handle = str(source.get("handle") or "")
        for occurrence in occurrences_by_object.get(str(source.get("source_id") or ""), ()):
            box = bbox4(occurrence.get("bbox"))
            if box is None or not center_in_bbox(box, view_bbox):
                continue
            matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            center = apply_matrix(local, matrix)
            found.append(
                {
                    "handle": handle,
                    "source_record_id": source_record_id(revision_key, handle),
                    "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or handle}",
                    "center": (float(center[0]), float(center[1])),
                    "radius": radius,
                    "dxf": "CIRCLE",
                }
            )
    return found


def collect_network_view_leaders(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """本页 LEADER。指示路径是线网证据，不链化成管。"""

    view_bbox = bbox4(context.get("bbox"))
    if view_bbox is None:
        return []
    found: list[dict[str, Any]] = []
    for source in objects:
        if str(source.get("dxf") or "") != "LEADER":
            continue
        geometry = geometries.get(str(source.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        raw = data.get("points") or ()
        local = [_xy_any(item) for item in raw]
        points = [point for point in local if point is not None]
        if len(points) < 2:
            continue
        handle = str(source.get("handle") or "")
        for occurrence in occurrences_by_object.get(str(source.get("source_id") or ""), ()):
            box = bbox4(occurrence.get("bbox"))
            if box is None or not center_in_bbox(box, view_bbox):
                continue
            matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            world = [apply_matrix(point, matrix) for point in points]
            found.append(
                {
                    "handle": handle,
                    "source_record_id": source_record_id(revision_key, handle),
                    "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or handle}",
                    "points": [[float(item[0]), float(item[1])] for item in world],
                    "dxf": "LEADER",
                    "basis": "indicator_path",
                }
            )
    return found


def collect_network_identity_texts(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    discipline: str | None,
) -> list[dict[str, Any]]:
    """本页立管号 / 系统号 / 截面号。只收字模，不就近绑管。"""

    view_bbox = bbox4(context.get("bbox"))
    if view_bbox is None:
        return []
    predicate = _identity_text_predicate(discipline)
    found: list[dict[str, Any]] = []
    for source in objects:
        if str(source.get("dxf") or "") not in TEXT_DXF_TYPES:
            continue
        value = str(source.get("text") or source.get("text_value") or "").strip()
        if not value or not predicate(value):
            continue
        handle = str(source.get("handle") or "")
        for occurrence in occurrences_by_object.get(str(source.get("source_id") or ""), ()):
            box = bbox4(occurrence.get("bbox"))
            if box is None or not center_in_bbox(box, view_bbox):
                continue
            found.append(
                {
                    "handle": handle,
                    "source_record_id": source_record_id(revision_key, handle),
                    "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or handle}",
                    "value": value,
                    "center": (
                        (box[0] + box[2]) / 2.0,
                        (box[1] + box[3]) / 2.0,
                    ),
                    "dxf": str(source.get("dxf") or "TEXT"),
                    "basis": "identity_mark_text",
                }
            )
    return found


def _is_anonymous_shell_name(name: str) -> bool:
    """*A 字模 / *U 动态块。本层只认 AutoCAD 命名语法，不 import observations。"""

    text = str(name or "")
    if text in {"*MODEL_SPACE", "*PAPER_SPACE"}:
        return False
    return text.startswith("*A") or text.startswith("*U")


def collect_network_view_inserts(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """本页已放置 INSERT。*A/*U 与超大外参不收。"""

    view_bbox = bbox4(context.get("bbox"))
    if view_bbox is None:
        return []
    by_ref = {
        str(item.get("source_id") or ""): item
        for item in objects
        if item.get("source_id")
    }
    found: list[dict[str, Any]] = []
    for source in objects:
        if str(source.get("dxf") or "") != "INSERT":
            continue
        definition = str(
            source.get("block_definition_ref") or source.get("definition_ref") or ""
        )
        name = str((by_ref.get(definition) or {}).get("name") or source.get("name") or "")
        if _is_anonymous_shell_name(name):
            continue
        handle = str(source.get("handle") or "")
        for occurrence in occurrences_by_object.get(str(source.get("source_id") or ""), ()):
            box = bbox4(occurrence.get("bbox"))
            if box is None or not center_in_bbox(box, view_bbox):
                continue
            width = abs(box[2] - box[0])
            height = abs(box[3] - box[1])
            if min(width, height) > 2500.0:
                continue
            found.append(
                {
                    "handle": handle,
                    "source_record_id": source_record_id(revision_key, handle),
                    "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or handle}",
                    "center": (
                        (box[0] + box[2]) / 2.0,
                        (box[1] + box[3]) / 2.0,
                    ),
                    "bbox": box,
                    "cad_object_ref": source.get("source_id"),
                    "definition_ref": definition,
                    "block_definition_ref": definition,
                    "name": name,
                    "dxf": "INSERT",
                }
            )
    return found


def _identity_text_predicate(discipline: str | None):
    key = str(discipline or "").strip().lower()
    if key == "plumbing":
        from cdm_ir.disciplines.plumbing.rules import pipe_run

        return pipe_run.is_mark_text
    if key == "hvac":
        from cdm_ir.disciplines.hvac.rules import duct_run

        def _hvac(value: str) -> bool:
            return duct_run.is_identity_mark(value) or duct_run.is_section_mark(value)

        return _hvac
    return lambda _value: False


def attach_symbol_circles(
    circles: Sequence[Mapping[str, Any]],
    *,
    nodes: Sequence[Mapping[str, Any]],
    chains: Sequence[Mapping[str, Any]],
    scale: float,
    params: NetworkParams,
) -> list[dict[str, Any]]:
    """圆钉唯一管网节点或唯一链。轴号泡落在已滤掉的轴线上，进不来。"""

    attach = params.world(params.node_attach_paper_mm, scale)
    pinned: list[dict[str, Any]] = []
    for circle in circles:
        center = circle.get("center")
        if not isinstance(center, Sequence) or len(center) < 2:
            continue
        point = (float(center[0]), float(center[1]))
        try:
            radius = float(circle.get("radius") or 0.0)
        except (TypeError, ValueError):
            radius = 0.0
        paper_r = radius / max(float(scale), 1.0)
        if paper_r < 0.2 or paper_r > 8.0:
            continue
        node = _unique_node_position(point, nodes, attach + radius)
        hits = band_hits(point, chains, band_world=max(attach, radius))
        record = {
            "handle": circle.get("handle"),
            "source_record_id": circle.get("source_record_id"),
            "occurrence_id": circle.get("occurrence_id"),
            "dxf": "CIRCLE",
            "radius": radius,
        }
        if node is not None:
            record["basis"] = "circle_at_unique_node"
            record["node_id"] = node.get("node_id")
            pinned.append(record)
        elif len(hits) == 1:
            record["basis"] = "circle_on_unique_chain"
            record["chain_id"] = hits[0].get("chain_id")
            pinned.append(record)
    return pinned


def _unique_node_position(
    point: tuple[float, float],
    nodes: Sequence[Mapping[str, Any]],
    attach: float,
) -> Mapping[str, Any] | None:
    found: list[Mapping[str, Any]] = []
    for node in nodes:
        position = node.get("position")
        if not isinstance(position, Sequence) or len(position) < 2:
            continue
        if math.hypot(point[0] - float(position[0]), point[1] - float(position[1])) <= attach:
            found.append(node)
    if len(found) == 1:
        return found[0]
    return None


def attach_identified_chain_support(
    chain_records: Sequence[dict[str, Any]],
    *,
    dropped_lines: Sequence[ViewLine],
    leaders: Sequence[Mapping[str, Any]],
    symbol_members: Sequence[Mapping[str, Any]],
    inserts: Sequence[Mapping[str, Any]],
    objects: Sequence[Mapping[str, Any]],
    nodes: Sequence[Mapping[str, Any]],
    riser_bindings: Sequence[Mapping[str, Any]],
    revision_key: str,
    scale: float,
    params: NetworkParams,
    discipline: str | None,
) -> list[dict[str, Any]]:
    """已认定链：碎段、唯一对象端、唯一立管圆、器具二维子实体进 evidence。"""

    identified = [
        record for record in chain_records if record.get("status") == "identified"
    ]
    extra: list[dict[str, Any]] = []
    if not identified:
        return extra

    join = params.world(params.join_tol_paper_mm, scale)
    object_end_band = params.world(params.object_end_band_paper_mm, scale)
    identified_ids = {str(record.get("chain_id") or "") for record in identified}
    identified_nodes = {
        str(item.get("node_id") or "")
        for item in riser_bindings
        if item.get("node_id")
    }

    for line in dropped_lines:
        hits = [
            record
            for record in identified
            if _line_on_identified_chain(line, record, join)
        ]
        if len(hits) != 1:
            continue
        member = member_record(line)
        member["basis"] = "fragment_on_identified_chain"
        hits[0].setdefault("members", []).append(member)
        _extend_chain_evidence(hits[0], member)
        extra.append(member)

    for leader in leaders:
        points = leader.get("points") or ()
        if len(points) < 2:
            continue
        try:
            object_end = (float(points[-1][0]), float(points[-1][1]))
        except (TypeError, ValueError, IndexError):
            continue
        hits = band_hits(object_end, identified, band_world=object_end_band)
        if len(hits) != 1:
            continue
        member = {
            "handle": leader.get("handle"),
            "source_record_id": leader.get("source_record_id"),
            "occurrence_id": leader.get("occurrence_id"),
            "dxf": "LEADER",
            "basis": "unique_object_end_on_identified",
        }
        _extend_chain_evidence(hits[0], member)
        extra.append(member)

    for circle in symbol_members:
        host = _identified_circle_host(
            circle, identified, identified_ids, identified_nodes, nodes
        )
        if host is None:
            continue
        _extend_chain_evidence(host, circle)

    if str(discipline or "").strip().lower() != "plumbing" or not inserts:
        return extra

    from cdm_ir.disciplines.plumbing.rules import pipe_run

    for insert in inserts:
        center = insert.get("center")
        if not isinstance(center, Sequence) or len(center) < 2:
            continue
        if _is_anonymous_shell_name(str(insert.get("name") or "")):
            continue
        point = (float(center[0]), float(center[1]))
        hits = band_hits(point, identified, band_world=object_end_band)
        if len(hits) != 1:
            continue
        children = pipe_run.cited_definition_children(
            objects, insert, revision_key=revision_key
        )
        if not children:
            continue
        member = {
            "handle": insert.get("handle"),
            "source_record_id": insert.get("source_record_id"),
            "occurrence_id": insert.get("occurrence_id"),
            "dxf": "INSERT",
            "basis": "identified_fixture_insert",
        }
        _extend_chain_evidence(hits[0], member)
        extra.append(member)
        for child in children:
            _extend_chain_evidence(hits[0], child)
            extra.append(dict(child))
    return extra


def _line_on_identified_chain(
    line: ViewLine, chain: Mapping[str, Any], join: float
) -> bool:
    points = chain.get("points") or ()
    vertices = line.vertices()
    if len(vertices) < 2 or not points:
        return False
    return (
        point_polyline_distance(vertices[0], points) <= join
        and point_polyline_distance(vertices[-1], points) <= join
    )


def _identified_circle_host(
    circle: Mapping[str, Any],
    identified: Sequence[Mapping[str, Any]],
    identified_ids: set[str],
    identified_nodes: set[str],
    nodes: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    chain_id = str(circle.get("chain_id") or "")
    if chain_id and chain_id in identified_ids:
        matches = [item for item in identified if item.get("chain_id") == chain_id]
        return matches[0] if len(matches) == 1 else None
    node_id = str(circle.get("node_id") or "")
    if not node_id or node_id not in identified_nodes:
        return None
    node = next((item for item in nodes if item.get("node_id") == node_id), None)
    chain_ids = [
        str(item)
        for item in (node or {}).get("chain_ids") or ()
        if str(item) in identified_ids
    ]
    if len(chain_ids) != 1:
        return None
    matches = [item for item in identified if item.get("chain_id") == chain_ids[0]]
    return matches[0] if len(matches) == 1 else None


def _extend_chain_evidence(chain: dict[str, Any], member: Mapping[str, Any]) -> None:
    refs = list(chain.get("evidence_refs") or [])
    for key in ("source_record_id", "occurrence_id"):
        value = str(member.get(key) or "")
        if value:
            refs.append(value)
    chain["evidence_refs"] = list(dict.fromkeys(refs))


# ---------------------------------------------------------------------------
# 图签 / 说明 / 图例区排除
# ---------------------------------------------------------------------------


_EXCLUDE_REGION_KINDS = {"图签", "图签区", "文字标注", "文字标注区", "title_block"}
#: 材料表 / 安装详图里的「文字标注」区就是大样本身，不能当家具滤掉。
_TITLE_ONLY_REGION_KINDS = {"图签", "图签区", "title_block"}
#: 详图符号短于平面干管；0.3 纸面毫米仍高于炸字笔画。
_GEOMETRY_VIEW_MIN_CHAIN_PAPER_MM = 0.3


def load_furniture_world_boxes(
    documents_dir: str | Path,
    *,
    sheet_regions_path: str | Path | None = None,
) -> dict[str, list[tuple[tuple[float, float, float, float], str]]]:
    """每页应排除的世界框（图签 / 文字标注区）。

    键是 drawing_number（分区产物）与 sheet_ref（documents 的
    title_block 区），调用方两把钥匙都试。
    """

    boxes: dict[str, list[tuple[tuple[float, float, float, float], str]]] = {}
    if sheet_regions_path is not None and Path(sheet_regions_path).is_file():
        for record in read_jsonl(sheet_regions_path):
            drawing = str(record.get("drawing_number") or "")
            frame = record.get("frame_bbox")
            paper = record.get("paper_mm")
            if not drawing or not frame or not paper:
                continue
            for region in record.get("regions") or ():
                if not isinstance(region, Mapping):
                    continue
                kind = str(region.get("kind") or "").strip()
                if kind not in _EXCLUDE_REGION_KINDS:
                    continue
                box = _box4(region.get("bbox"))
                if box is None:
                    continue
                try:
                    world = sheet_box_to_world(box, frame, paper)
                except (TypeError, ValueError, ZeroDivisionError):
                    continue
                if world == (0.0, 0.0, 0.0, 0.0):
                    continue
                source = f"{FURNITURE_SOURCE_SHEET_REGIONS}:{kind}"
                boxes.setdefault(drawing, []).append((world, source))
    documents_path = Path(documents_dir).expanduser().resolve()
    for record in read_jsonl(documents_path / "documents.jsonl"):
        if (
            record.get("object_type") == "Region"
            and record.get("region_type") == "title_block"
            and record.get("sheet_ref")
        ):
            box = _box4(record.get("bbox"))
            if box is not None:
                boxes.setdefault(str(record["sheet_ref"]), []).append(
                    (box, FURNITURE_SOURCE_TITLE_REGION)
                )
    return boxes


def frame_strip_box(
    context: Mapping[str, Any],
    *,
    scale: float,
    strip_paper_mm: float,
) -> tuple[float, float, float, float] | None:
    """图框右缘竖条（图签栏启发式）。只在没有分区/区产物时兜底。"""

    view_box = _box4(context.get("bbox"))
    if view_box is None:
        return None
    strip_world = float(strip_paper_mm) * float(scale)
    if view_box[2] - view_box[0] <= strip_world:
        return None
    return (view_box[2] - strip_world, view_box[1], view_box[2], view_box[3])


def furniture_boxes_for_sheet(
    context: Mapping[str, Any],
    boxes_index: Mapping[str, Sequence[tuple[tuple[float, float, float, float], str]]],
    *,
    scale: float,
    params: NetworkParams,
) -> list[tuple[tuple[float, float, float, float], str]]:
    found: list[tuple[tuple[float, float, float, float], str]] = []
    for key in (
        str(context.get("drawing_number") or ""),
        str(context.get("sheet_id") or ""),
    ):
        if key and key in boxes_index:
            found.extend(boxes_index[key])
    view_type = str(context.get("view_type") or "")
    had_boxes = bool(found)
    if view_type in NETWORK_GEOMETRY_VIEWS:
        found = [
            (box, source)
            for box, source in found
            if _furniture_source_kind(source) in _TITLE_ONLY_REGION_KINDS
            or source in {FURNITURE_SOURCE_TITLE_REGION, FURNITURE_SOURCE_FRAME_STRIP}
        ]
    if not found and not had_boxes:
        strip = frame_strip_box(
            context, scale=scale, strip_paper_mm=params.title_strip_paper_mm
        )
        if strip is not None:
            found.append((strip, FURNITURE_SOURCE_FRAME_STRIP))
    return found


def _furniture_source_kind(source: str) -> str:
    text = str(source or "")
    if ":" in text:
        return text.rsplit(":", 1)[-1]
    return text


def _midpoint(line: ViewLine) -> tuple[float, float]:
    vertices = line.vertices()
    xs = [point[0] for point in vertices]
    ys = [point[1] for point in vertices]
    return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)


def split_furniture_lines(
    lines: Sequence[ViewLine],
    furniture_boxes: Sequence[tuple[tuple[float, float, float, float], str]],
) -> tuple[list[ViewLine], list[ViewLine]]:
    kept: list[ViewLine] = []
    excluded: list[ViewLine] = []
    for line in lines:
        mid = _midpoint(line)
        if any(
            box[0] <= mid[0] <= box[2] and box[1] <= mid[1] <= box[3]
            for box, _source in furniture_boxes
        ):
            excluded.append(line)
        else:
            kept.append(line)
    return kept, excluded


# ---------------------------------------------------------------------------
# 链化：端点吻合 + 同向共线接续
# ---------------------------------------------------------------------------


@dataclass
class Chain:
    """一条链：有序折线 + 成员证据。"""

    chain_id: str
    points: list[tuple[float, float]]
    members: list[dict[str, Any]]
    length_world: float

    def as_record(self, scale: float) -> dict[str, Any]:
        return {
            "chain_id": self.chain_id,
            "points": [[round(x, 2), round(y, 2)] for x, y in self.points],
            "length_world_mm": round(self.length_world, 2),
            "length_paper_mm": round(self.length_world / scale, 3) if scale > 0 else 0.0,
            "member_count": len(self.members),
            "members": self.members,
            "evidence_refs": _chain_evidence(self.members),
        }


def _chain_evidence(members: Sequence[Mapping[str, Any]]) -> list[str]:
    refs: list[str] = []
    for member in members:
        for key in ("source_record_id", "occurrence_id"):
            value = str(member.get(key) or "")
            if value:
                refs.append(value)
    return list(dict.fromkeys(refs))


class _UnionFind:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, index: int) -> int:
        while self.parent[index] != index:
            self.parent[index] = self.parent[self.parent[index]]
            index = self.parent[index]
        return index

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _clean_points(line: ViewLine) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    for point in line.vertices():
        candidate = (float(point[0]), float(point[1]))
        if points and math.hypot(
            candidate[0] - points[-1][0], candidate[1] - points[-1][1]
        ) <= 1e-9:
            continue
        points.append(candidate)
    return points


def _unit(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float] | None:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return None
    return (dx / length, dy / length)


def _end_tangent(points: Sequence[tuple[float, float]], end: int) -> tuple[float, float] | None:
    """端点向外的切向。end=0 为首端，end=1 为尾端。"""

    if len(points) < 2:
        return None
    if end == 0:
        return _unit(points[1], points[0])
    return _unit(points[-2], points[-1])


def _cluster_endpoints(
    endpoints: Sequence[tuple[float, float]],
    tol: float,
) -> list[int]:
    """近点聚类（网格 + 并查集），返回每端点的簇编号。"""

    cell = max(tol, 1e-6)
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for index, (x, y) in enumerate(endpoints):
        grid[(int(x // cell), int(y // cell))].append(index)
    uf = _UnionFind(len(endpoints))
    for (cx, cy), bucket in grid.items():
        neighbors: list[int] = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                neighbors.extend(grid.get((cx + dx, cy + dy), ()))
        for i in bucket:
            xi, yi = endpoints[i]
            for j in neighbors:
                if j <= i:
                    continue
                xj, yj = endpoints[j]
                if math.hypot(xi - xj, yi - yj) <= tol:
                    uf.union(i, j)
    roots: dict[int, int] = {}
    labels: list[int] = []
    for index in range(len(endpoints)):
        root = uf.find(index)
        labels.append(roots.setdefault(root, len(roots)))
    return labels


def build_chains(
    lines: Sequence[ViewLine],
    *,
    scale: float,
    params: NetworkParams,
) -> tuple[list[Chain], list[dict[str, Any]], list[ViewLine]]:
    """链化 + 成网。返回（保留链, 节点, 未入链的短链成员线）。

    - 端点吻合：两条路径端点距 ≤ join_tol（纸面毫米换算）。
    - 同向共线：两端向外切向夹角接近 180°（angle_tol 内）才接续；
      拐弯不接续——那是弯头，会成为节点。
    - 节点：≥2 条不同链的端点交汇处（弯头/三通候选），以及链端
      顶到另一条链身上的 T 接候选。
    """

    join_tol = params.world(params.join_tol_paper_mm, scale)
    angle_cos = math.cos(math.radians(params.angle_tol_deg))

    paths: list[list[tuple[float, float]]] = []
    path_lines: list[ViewLine] = []
    for line in lines:
        points = _clean_points(line)
        if len(points) >= 2:
            paths.append(points)
            path_lines.append(line)

    endpoints: list[tuple[float, float]] = []
    owners: list[tuple[int, int]] = []
    for index, points in enumerate(paths):
        endpoints.append(points[0])
        owners.append((index, 0))
        endpoints.append(points[-1])
        owners.append((index, 1))
    labels = _cluster_endpoints(endpoints, join_tol) if endpoints else []

    junction_members: dict[int, list[int]] = defaultdict(list)
    for endpoint_index, label in enumerate(labels):
        junction_members[label].append(endpoint_index)

    # 接续决策：仅在恰好两端交汇、且属不同路径、切向反向共线时接续。
    partner: dict[int, int] = {}
    for members in junction_members.values():
        if len(members) != 2:
            continue
        a, b = members
        path_a, end_a = owners[a]
        path_b, end_b = owners[b]
        if path_a == path_b:
            continue
        tangent_a = _end_tangent(paths[path_a], end_a)
        tangent_b = _end_tangent(paths[path_b], end_b)
        if tangent_a is None or tangent_b is None:
            continue
        dot = tangent_a[0] * tangent_b[0] + tangent_a[1] * tangent_b[1]
        if dot > -angle_cos:
            continue
        partner[a] = b
        partner[b] = a

    # 顺着接续关系走链。
    visited: set[int] = set()
    raw_chains: list[list[tuple[int, bool]]] = []
    for start in range(len(paths)):
        if start in visited:
            continue
        segments: list[tuple[int, bool]] = [(start, True)]
        visited.add(start)
        # 向尾端延伸。
        cursor, forward = start, True
        while True:
            end_index = cursor * 2 + (1 if forward else 0)
            mate = partner.get(end_index)
            if mate is None:
                break
            next_path, next_end = owners[mate]
            if next_path in visited:
                break
            next_forward = next_end == 0
            segments.append((next_path, next_forward))
            visited.add(next_path)
            cursor, forward = next_path, next_forward
        # 向首端延伸。
        cursor, forward = start, True
        while True:
            end_index = cursor * 2 + (0 if forward else 1)
            mate = partner.get(end_index)
            if mate is None:
                break
            prev_path, prev_end = owners[mate]
            if prev_path in visited:
                break
            prev_forward = prev_end == 1
            segments.insert(0, (prev_path, prev_forward))
            visited.add(prev_path)
            cursor, forward = prev_path, prev_forward
        raw_chains.append(segments)

    min_chain_world = params.world(params.min_chain_paper_mm, scale)
    chains: list[Chain] = []
    dropped_lines: list[ViewLine] = []
    chain_of_path: dict[int, str] = {}
    for segments in raw_chains:
        points: list[tuple[float, float]] = []
        members: list[dict[str, Any]] = []
        for path_index, forward in segments:
            path_points = paths[path_index] if forward else list(reversed(paths[path_index]))
            for point in path_points:
                if points and math.hypot(
                    point[0] - points[-1][0], point[1] - points[-1][1]
                ) <= 1e-9:
                    continue
                points.append(point)
            line = path_lines[path_index]
            members.append(
                {
                    "handle": line.handle,
                    "source_record_id": line.source_record_id,
                    "occurrence_id": line.occurrence_id,
                }
            )
        length = sum(
            math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:])
        )
        if length < min_chain_world:
            dropped_lines.extend(path_lines[index] for index, _ in segments)
            continue
        chain = Chain(
            chain_id=_chain_id(members),
            points=points,
            members=members,
            length_world=length,
        )
        chains.append(chain)
        for path_index, _forward in segments:
            chain_of_path[path_index] = chain.chain_id

    nodes = _build_nodes(
        paths,
        owners,
        labels,
        junction_members,
        partner,
        chain_of_path,
        chains,
        scale=scale,
        params=params,
    )
    return chains, nodes, dropped_lines


def _chain_id(members: Sequence[Mapping[str, Any]]) -> str:
    token = "|".join(
        str(member.get("occurrence_id") or member.get("source_record_id") or "")
        for member in members
    )
    return f"chain:{hashlib.sha1(token.encode('utf-8')).hexdigest()[:12]}"


def _build_nodes(
    paths: Sequence[Sequence[tuple[float, float]]],
    owners: Sequence[tuple[int, int]],
    labels: Sequence[int],
    junction_members: Mapping[int, Sequence[int]],
    partner: Mapping[int, int],
    chain_of_path: Mapping[int, str],
    chains: Sequence[Chain],
    *,
    scale: float,
    params: NetworkParams,
) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    # 端点交汇节点：接续掉的端不再是链端。
    for members in junction_members.values():
        terminal_chains: list[str] = []
        position_x = position_y = 0.0
        counted = 0
        for endpoint_index in members:
            if endpoint_index in partner:
                continue
            path_index, end = owners[endpoint_index]
            chain_id = chain_of_path.get(path_index)
            if chain_id is None:
                continue
            point = paths[path_index][0 if end == 0 else -1]
            position_x += point[0]
            position_y += point[1]
            counted += 1
            terminal_chains.append(chain_id)
        distinct = list(dict.fromkeys(terminal_chains))
        if len(distinct) < 2 or counted == 0:
            continue
        degree = len(terminal_chains)
        kind = "elbow_candidate" if degree == 2 else "tee_candidate"
        position = (position_x / counted, position_y / counted)
        nodes.append(
            {
                "node_id": _node_id(position, distinct),
                "kind": kind,
                "position": [round(position[0], 2), round(position[1], 2)],
                "degree": degree,
                "chain_ids": distinct,
                "basis": "endpoint_junction",
            }
        )

    # T 接候选：链端顶在另一条链身上（端点不吻合，但落在链身带内）。
    attach_tol = params.world(params.node_attach_paper_mm, scale)
    segment_grid: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    cell = max(attach_tol * 8.0, 1.0)
    for chain_index, chain in enumerate(chains):
        for seg_index, (a, b) in enumerate(zip(chain.points, chain.points[1:])):
            min_cx = int(min(a[0], b[0]) // cell)
            max_cx = int(max(a[0], b[0]) // cell)
            min_cy = int(min(a[1], b[1]) // cell)
            max_cy = int(max(a[1], b[1]) // cell)
            for cx in range(min_cx, max_cx + 1):
                for cy in range(min_cy, max_cy + 1):
                    segment_grid[(cx, cy)].append((chain_index, seg_index))
    seen_nodes = {
        (node["chain_ids"][0], node["chain_ids"][1] if len(node["chain_ids"]) > 1 else "")
        for node in nodes
    }
    for chain in chains:
        for terminal in (chain.points[0], chain.points[-1]):
            hits: list[str] = []
            bucket = segment_grid.get(
                (int(terminal[0] // cell), int(terminal[1] // cell)), ()
            )
            for other_index, seg_index in bucket:
                other = chains[other_index]
                if other.chain_id == chain.chain_id:
                    continue
                a = other.points[seg_index]
                b = other.points[seg_index + 1]
                if _point_segment_distance(terminal, a, b) <= attach_tol:
                    # 顶在链端附近的归端点交汇，不重复计。
                    if (
                        math.hypot(terminal[0] - other.points[0][0], terminal[1] - other.points[0][1])
                        <= attach_tol
                        or math.hypot(
                            terminal[0] - other.points[-1][0], terminal[1] - other.points[-1][1]
                        )
                        <= attach_tol
                    ):
                        continue
                    hits.append(other.chain_id)
            for other_id in dict.fromkeys(hits):
                key = (chain.chain_id, other_id)
                if key in seen_nodes or (other_id, chain.chain_id) in seen_nodes:
                    continue
                seen_nodes.add(key)
                nodes.append(
                    {
                        "node_id": _node_id(terminal, [chain.chain_id, other_id]),
                        "kind": "tee_candidate",
                        "position": [round(terminal[0], 2), round(terminal[1], 2)],
                        "degree": 3,
                        "chain_ids": [chain.chain_id, other_id],
                        "basis": "end_on_chain_body",
                    }
                )
    return nodes


def _node_id(position: Sequence[float], chain_ids: Sequence[str]) -> str:
    token = f"{position[0]:.1f},{position[1]:.1f}|" + "|".join(sorted(chain_ids))
    return f"node:{hashlib.sha1(token.encode('utf-8')).hexdigest()[:12]}"


# ---------------------------------------------------------------------------
# 双线配对：平行等距的两条链合成走廊
# ---------------------------------------------------------------------------


def list_corridor_candidates(
    chains: Sequence[Chain],
    *,
    scale: float,
    params: NetworkParams,
) -> list[dict[str, Any]]:
    """全部合法双线对（不互斥）。身份绑定按宽度检索这里，不依赖贪心提交。

    一条链可以同时是小管壁和大管壁——贪心「每链只配一次」会把大截面
    双线拆掉。候选表保留全部过门槛的对，提交走廊才互斥。
    """

    min_gap = params.world(params.corridor_min_gap_paper_mm, scale)
    max_gap = params.world(params.corridor_max_gap_paper_mm, scale)
    min_overlap = params.world(params.corridor_min_overlap_paper_mm, scale)
    angle_cos = math.cos(math.radians(params.angle_tol_deg))
    min_ratio = float(params.corridor_min_length_ratio)

    straight: list[tuple[int, tuple[float, float], tuple[float, float], tuple[float, float]]] = []
    for index, chain in enumerate(chains):
        start, end = chain.points[0], chain.points[-1]
        span = math.hypot(end[0] - start[0], end[1] - start[1])
        if chain.length_world <= 0 or span / chain.length_world < params.corridor_straightness:
            continue
        axis = _unit(start, end)
        if axis is None or span < min_overlap:
            continue
        straight.append((index, start, end, axis))

    candidates: list[dict[str, Any]] = []
    for i, (index_a, a0, a1, axis_a) in enumerate(straight):
        chain_a = chains[index_a]
        for index_b, b0, b1, axis_b in straight[i + 1 :]:
            chain_b = chains[index_b]
            longer = max(chain_a.length_world, chain_b.length_world)
            shorter = min(chain_a.length_world, chain_b.length_world)
            if longer <= 0 or shorter / longer < min_ratio:
                continue
            dot = axis_a[0] * axis_b[0] + axis_a[1] * axis_b[1]
            if abs(dot) < angle_cos:
                continue
            normal = (-axis_a[1], axis_a[0])
            gap_0 = abs((b0[0] - a0[0]) * normal[0] + (b0[1] - a0[1]) * normal[1])
            gap_1 = abs((b1[0] - a0[0]) * normal[0] + (b1[1] - a0[1]) * normal[1])
            if abs(gap_0 - gap_1) > max(min_gap, 0.15 * max(gap_0, gap_1)):
                continue  # 不等距：不是双线画法。
            gap = (gap_0 + gap_1) / 2.0
            if gap < min_gap or gap > max_gap:
                continue
            pa0 = a0[0] * axis_a[0] + a0[1] * axis_a[1]
            pa1 = a1[0] * axis_a[0] + a1[1] * axis_a[1]
            pb0 = b0[0] * axis_a[0] + b0[1] * axis_a[1]
            pb1 = b1[0] * axis_a[0] + b1[1] * axis_a[1]
            low = max(min(pa0, pa1), min(pb0, pb1))
            high = min(max(pa0, pa1), max(pb0, pb1))
            overlap = high - low
            if overlap < min_overlap:
                continue
            mid_offset = ((b0[0] - a0[0]) * normal[0] + (b0[1] - a0[1]) * normal[1]) / 2.0
            origin_normal = a0[0] * normal[0] + a0[1] * normal[1] + mid_offset
            start_point = (
                axis_a[0] * low + normal[0] * origin_normal,
                axis_a[1] * low + normal[1] * origin_normal,
            )
            end_point = (
                axis_a[0] * high + normal[0] * origin_normal,
                axis_a[1] * high + normal[1] * origin_normal,
            )
            candidates.append(
                {
                    "corridor_id": _corridor_id(chain_a.chain_id, chain_b.chain_id),
                    "chain_ids": [chain_a.chain_id, chain_b.chain_id],
                    "evidence_refs": list(
                        dict.fromkeys(
                            _chain_evidence(chain_a.members) + _chain_evidence(chain_b.members)
                        )
                    ),
                    "start": [round(start_point[0], 2), round(start_point[1], 2)],
                    "end": [round(end_point[0], 2), round(end_point[1], 2)],
                    "width_world_mm": round(gap, 2),
                    "width_paper_mm": round(gap / scale, 3) if scale > 0 else 0.0,
                    "overlap_world_mm": round(overlap, 2),
                    "_index_a": index_a,
                    "_index_b": index_b,
                }
            )
    return candidates


def pair_corridors(
    chains: Sequence[Chain],
    *,
    scale: float,
    params: NetworkParams,
) -> list[dict[str, Any]]:
    """平行等距双线 → 走廊。每条链最多进一条已提交走廊（贪心：重叠优先）。"""

    return commit_corridors(list_corridor_candidates(chains, scale=scale, params=params))


def commit_corridors(candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """互斥提交：重叠长者优先，每条链只用一次。"""

    ranked = sorted(
        candidates,
        key=lambda item: (-float(item.get("overlap_world_mm") or 0.0), float(item.get("width_world_mm") or 0.0)),
    )
    used: set[int] = set()
    corridors: list[dict[str, Any]] = []
    for item in ranked:
        index_a = item.get("_index_a")
        index_b = item.get("_index_b")
        if index_a in used or index_b in used:
            continue
        if index_a is not None:
            used.add(int(index_a))
        if index_b is not None:
            used.add(int(index_b))
        corridors.append({key: value for key, value in item.items() if not str(key).startswith("_")})
    return corridors


def promote_identified_corridors(
    corridors: Sequence[Mapping[str, Any]],
    candidates: Sequence[Mapping[str, Any]],
    identified_ids: Sequence[str],
) -> list[dict[str, Any]]:
    """把身份命中、但未被贪心提交的双线对补进走廊表。"""

    known = {str(item.get("corridor_id")) for item in corridors}
    promoted = [dict(item) for item in corridors]
    wanted = {str(item) for item in identified_ids if item}
    for candidate in candidates:
        corridor_id = str(candidate.get("corridor_id") or "")
        if corridor_id in wanted and corridor_id not in known:
            promoted.append({key: value for key, value in candidate.items() if not str(key).startswith("_")})
            known.add(corridor_id)
    return promoted


def _corridor_id(chain_a: str, chain_b: str) -> str:
    token = "|".join(sorted((chain_a, chain_b)))
    return f"corridor:{hashlib.sha1(token.encode('utf-8')).hexdigest()[:12]}"


# ---------------------------------------------------------------------------
# 几何小件（供专业绑定复用；判据参数由专业规则包给）
# ---------------------------------------------------------------------------


def _point_segment_distance(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    ax, ay = start
    bx, by = end
    px, py = point
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def point_polyline_distance(
    point: Sequence[float],
    points: Sequence[Sequence[float]],
) -> float:
    """点到折线的最近距离（世界毫米）。"""

    xy = (float(point[0]), float(point[1]))
    best = float("inf")
    for a, b in zip(points, points[1:]):
        best = min(
            best,
            _point_segment_distance(
                xy, (float(a[0]), float(a[1])), (float(b[0]), float(b[1]))
            ),
        )
    return best


def unique_hit(
    point: Sequence[float],
    targets: Sequence[Mapping[str, Any]],
    *,
    band_world: float,
    points_key: str = "points",
) -> Mapping[str, Any] | None:
    """带内唯一命中；多于一个即放弃（禁止就近挑选）。"""

    hits = band_hits(point, targets, band_world=band_world, points_key=points_key)
    if len(hits) == 1:
        return hits[0]
    return None


def band_hits(
    point: Sequence[float],
    targets: Sequence[Mapping[str, Any]],
    *,
    band_world: float,
    points_key: str = "points",
) -> list[Mapping[str, Any]]:
    """带内全部命中，交给调用方按自身规则裁决（不做就近排序）。"""

    return [
        target
        for target in targets
        if point_polyline_distance(point, target.get(points_key) or ()) <= band_world
    ]


def polyline_tangent_at(
    point: Sequence[float],
    points: Sequence[Sequence[float]],
) -> tuple[float, float] | None:
    """折线上离给定点最近一段的单位切向。"""

    xy = (float(point[0]), float(point[1]))
    best: tuple[float, tuple[float, float]] | None = None
    for a, b in zip(points, points[1:]):
        start = (float(a[0]), float(a[1]))
        end = (float(b[0]), float(b[1]))
        distance = _point_segment_distance(xy, start, end)
        if best is None or distance < best[0]:
            tangent = _unit(start, end)
            if tangent is not None:
                best = (distance, tangent)
    return best[1] if best else None


# ---------------------------------------------------------------------------
# 单页提取与项目入口
# ---------------------------------------------------------------------------


#: 详图 / 材料表 / 示意 / 说明页也收路径。说明页只做几何残段，不成身份。
NETWORK_GEOMETRY_VIEWS = frozenset(
    {"schedule_or_list", "schematic_view", "general_notes"}
)


def pipeline_plan_view_types() -> frozenset[str]:
    """管线类平面图种（闭集）：由专业规则包声明，本层只取并集。"""

    from cdm_ir.disciplines.hvac.candidates import PLAN_VIEWS as HVAC_PLAN_VIEWS
    from cdm_ir.disciplines.plumbing.candidates import PLAN_VIEWS as PLUMBING_PLAN_VIEWS

    return frozenset(PLUMBING_PLAN_VIEWS) | frozenset(HVAC_PLAN_VIEWS)


def _discipline_network_rules(discipline: str | None):
    """专业规则包的（判据参数, 绑定函数）。未知专业只跑几何，全 unresolved。"""

    key = str(discipline or "").strip().lower()
    if key == "plumbing":
        from cdm_ir.disciplines.plumbing.rules import pipe_run

        return pipe_run.NETWORK_PARAMS, pipe_run.bind_network_identities
    if key == "hvac":
        from cdm_ir.disciplines.hvac.rules import duct_run

        return duct_run.NETWORK_PARAMS, duct_run.bind_network_identities
    return NetworkParams(), None


def extract_sheet_network(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    lines: Sequence[ViewLine],
    objects_by_ref: Mapping[str, Mapping[str, Any]],
    furniture_boxes: Sequence[tuple[tuple[float, float, float, float], str]] = (),
    annotations: Sequence[Mapping[str, Any]] = (),
    circles: Sequence[Mapping[str, Any]] = (),
    leaders: Sequence[Mapping[str, Any]] = (),
    identity_texts: Sequence[Mapping[str, Any]] = (),
    inserts: Sequence[Mapping[str, Any]] = (),
    objects: Sequence[Mapping[str, Any]] = (),
    discipline: str | None = None,
    params: NetworkParams | None = None,
    binder: Callable[..., Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """一页的线网观察：链 + 节点 + 走廊 + 身份绑定。"""

    scale = parse_sheet_scale(context)
    if params is None or binder is None:
        default_params, default_binder = _discipline_network_rules(discipline)
        params = params or default_params
        binder = binder or default_binder

    kept_lines, excluded_lines = split_furniture_lines(lines, furniture_boxes)
    chains, nodes, dropped_lines = build_chains(kept_lines, scale=scale, params=params)
    corridor_candidates = list_corridor_candidates(chains, scale=scale, params=params)
    corridors = commit_corridors(corridor_candidates)

    chain_records = [chain.as_record(scale) for chain in chains]
    bindings: Mapping[str, Any] = {}
    if binder is not None:
        bindings = binder(
            chains=chain_records,
            corridors=corridors,
            corridor_candidates=corridor_candidates,
            nodes=nodes,
            annotations=annotations,
            scale=scale,
        )
    chain_identities: Mapping[str, Sequence[Mapping[str, Any]]] = (
        bindings.get("chain_identities") or {}
    )
    corridor_identities: Mapping[str, Sequence[Mapping[str, Any]]] = (
        bindings.get("corridor_identities") or {}
    )
    corridors = promote_identified_corridors(
        corridors, corridor_candidates, list(corridor_identities)
    )
    riser_bindings = list(bindings.get("riser_bindings") or ())
    unbound_marks = list(bindings.get("unbound_marks") or ())

    corridor_chain_ids = {
        chain_id for corridor in corridors for chain_id in corridor["chain_ids"]
    }
    for record in chain_records:
        identities = list(chain_identities.get(record["chain_id"]) or ())
        record["identities"] = identities
        in_identified_corridor = any(
            record["chain_id"] in corridor["chain_ids"]
            and corridor_identities.get(corridor["corridor_id"])
            for corridor in corridors
        )
        record["status"] = (
            "identified" if identities or in_identified_corridor else "unresolved"
        )
        record["in_corridor"] = record["chain_id"] in corridor_chain_ids
    for corridor in corridors:
        identities = list(corridor_identities.get(corridor["corridor_id"]) or ())
        corridor["identities"] = identities
        corridor["status"] = "identified" if identities else "unresolved"

    dxf_stats: dict[str, dict[str, int]] = {}

    def _bump(line: ViewLine, key: str) -> None:
        source = objects_by_ref.get(str(line.cad_object_ref or ""))
        dxf = str((source or {}).get("dxf") or "UNKNOWN")
        entry = dxf_stats.setdefault(
            dxf, {"collected": 0, "excluded_furniture": 0, "chained": 0, "dropped_short": 0}
        )
        entry[key] += 1

    chained_keys = {
        (member["handle"], member["occurrence_id"])
        for chain in chains
        for member in chain.members
    }
    for line in lines:
        _bump(line, "collected")
    for line in excluded_lines:
        _bump(line, "excluded_furniture")
    for line in dropped_lines:
        _bump(line, "dropped_short")
    for line in kept_lines:
        if (line.handle, line.occurrence_id) in chained_keys:
            _bump(line, "chained")

    identified_chains = sum(
        1 for record in chain_records if record["status"] == "identified"
    )
    residue_members = [member_record(line) for line in dropped_lines]
    title_boxes = [
        (box, source)
        for box, source in furniture_boxes
        if _furniture_source_kind(source) in _TITLE_ONLY_REGION_KINDS
        or source in {FURNITURE_SOURCE_TITLE_REGION, FURNITURE_SOURCE_FRAME_STRIP}
    ]
    kept_circles = [
        item
        for item in circles
        if not _point_in_furniture(tuple(item["center"][:2]), title_boxes)
    ]
    symbol_members = attach_symbol_circles(
        kept_circles, nodes=nodes, chains=chain_records, scale=scale, params=params
    )
    leader_members = [
        {
            "handle": item.get("handle"),
            "source_record_id": item.get("source_record_id"),
            "occurrence_id": item.get("occurrence_id"),
            "dxf": "LEADER",
            "basis": item.get("basis") or "indicator_path",
        }
        for item in leaders
        if item.get("handle")
        and not _point_in_furniture(
            (
                float((item.get("points") or [[0, 0]])[0][0]),
                float((item.get("points") or [[0, 0]])[0][1]),
            ),
            title_boxes,
        )
    ]
    mark_members = [
        {
            "handle": item.get("handle"),
            "source_record_id": item.get("source_record_id"),
            "occurrence_id": item.get("occurrence_id"),
            "value": item.get("value"),
            "dxf": item.get("dxf") or "TEXT",
            "basis": "identity_mark_text",
        }
        for item in identity_texts
        if item.get("handle")
        and not _point_in_furniture(tuple(item["center"][:2]), title_boxes)
    ]
    residue_members.extend(leader_members)
    residue_members.extend(symbol_members)
    residue_members.extend(mark_members)
    pinned_circle_handles = {
        str(item.get("handle") or "") for item in symbol_members if item.get("handle")
    }
    for circle in kept_circles:
        handle = str(circle.get("handle") or "")
        if not handle or handle in pinned_circle_handles:
            continue
        residue_members.append(
            {
                "handle": handle,
                "source_record_id": circle.get("source_record_id"),
                "occurrence_id": circle.get("occurrence_id"),
                "dxf": "CIRCLE",
                "basis": "in_frame_circle",
            }
        )
    support_members = attach_identified_chain_support(
        chain_records,
        dropped_lines=dropped_lines,
        leaders=leaders,
        symbol_members=symbol_members,
        inserts=inserts,
        objects=objects or list(objects_by_ref.values()),
        nodes=nodes,
        riser_bindings=riser_bindings,
        revision_key=revision_key,
        scale=scale,
        params=params,
        discipline=discipline,
    )
    residue_members.extend(support_members)
    evidence_refs = list(
        dict.fromkeys(
            [
                ref
                for chain in chain_records
                for ref in (chain.get("evidence_refs") or ())
                if ref
            ]
            + [
                str(member.get("source_record_id") or member.get("handle") or "")
                for member in residue_members
                if member.get("source_record_id") or member.get("handle")
            ]
        )
    )
    return {
        "drawing_number": str(context.get("drawing_number") or ""),
        "view_ref": str(context.get("view_id") or ""),
        "discipline": discipline,
        "status": "extracted" if chain_records or residue_members else "empty",
        "scale": scale,
        "chains": chain_records,
        "nodes": nodes,
        "corridors": corridors,
        "residue_members": residue_members,
        "evidence_refs": evidence_refs,
        "riser_bindings": riser_bindings,
        "unbound_identity_marks": unbound_marks,
        "counts": {
            "chain_count": len(chain_records),
            "identified_chain_count": identified_chains,
            "unresolved_chain_count": len(chain_records) - identified_chains,
            "node_count": len(nodes),
            "corridor_count": len(corridors),
            "identified_corridor_count": sum(
                1 for corridor in corridors if corridor["status"] == "identified"
            ),
            "riser_binding_count": len(riser_bindings),
            "unbound_identity_mark_count": len(unbound_marks),
            "residue_member_count": len(residue_members),
            "symbol_member_count": len(symbol_members),
            "leader_member_count": len(leader_members),
            "identity_mark_count": len(mark_members),
        },
        "line_stats": {
            "collected": len(lines),
            "excluded_furniture": len(excluded_lines),
            "chained": len(chained_keys),
            "dropped_short": len(dropped_lines),
            "by_dxf": dxf_stats,
        },
        "furniture_box_sources": sorted(
            {source for _box, source in furniture_boxes}
        ),
        "recognition_basis": {
            "method": "endpoint_chaining+double_line_corridor",
            "tolerance_frame": "paper_mm_via_sheet_scale",
            "join_tol_paper_mm": params.join_tol_paper_mm,
            "angle_tol_deg": params.angle_tol_deg,
            "min_chain_paper_mm": params.min_chain_paper_mm,
            "corridor_gap_paper_mm": [
                params.corridor_min_gap_paper_mm,
                params.corridor_max_gap_paper_mm,
            ],
            "identity_binding": "discipline_rules" if binder is not None else "none",
            "nearest_text_fallback": False,
        },
    }


def run_project_pipe_network_extraction(
    *,
    documents_dir: str | Path,
    cad_ir_root: str | Path,
    output_dir: str | Path,
    facts_root: str | Path | None = None,
    sheet_regions_dir: str | Path | None = None,
    disciplines: Sequence[str] | None = None,
) -> dict[str, Any]:
    """项目级入口：只处理管线类平面页，产物 observations.jsonl + manifest.json。

    与 ``annotation_extractor.run_project_annotation_extraction`` 同构：
    documents 给页清单与图种，CAD-IR 给实体，专业规则包给判据与身份。
    """

    from cdm_ir.documents.contexts import load_sheet_contexts
    from cdm_ir.spatial.annotation_extractor import (
        declared_sheet_discipline,
        extract_sheet_annotations,
        project_disciplines_for,
        resolve_sheet_regions_path,
        sheet_discipline,
    )

    documents_path = Path(documents_dir).expanduser().resolve()
    cad_ir_path = Path(cad_ir_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)

    key = revision_key(facts_root, documents_path, cad_ir_path)
    contexts = load_sheet_contexts(documents_path)
    facts = load_cad_facts(cad_ir_path)
    plan_views = pipeline_plan_view_types()
    project_scope = (
        tuple(disciplines)
        if disciplines is not None
        else project_disciplines_for(documents_path)
    )
    occurrences = fill_network_occurrences(
        facts.occurrences_by_object,
        objects=facts.objects,
        geometries=facts.geometries,
        transforms=facts.transforms,
    )
    layers, ltypes = index_linetypes_and_layers(facts.objects)
    block_names = {
        str(item.get("source_id") or ""): str(item.get("name") or "")
        for item in facts.objects
        if item.get("object_type") == "block" and item.get("source_id")
    }
    spline_objects, spline_geometries = encode_splines_as_polylines(
        facts.objects, facts.geometries
    )
    furniture_index = load_furniture_world_boxes(
        documents_path,
        sheet_regions_path=resolve_sheet_regions_path(
            sheet_regions_dir, output_dir=destination, documents_dir=documents_path
        ),
    )

    observations: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for context in contexts:
        drawing = str(context.get("drawing_number") or "")
        view_type = str(context.get("view_type") or "")
        is_plan = view_type in plan_views
        if not is_plan and view_type not in NETWORK_GEOMETRY_VIEWS:
            skipped.append(
                {
                    "drawing_number": drawing,
                    "reason": "not_pipeline_plan",
                    "view_type": view_type,
                    "original_title": context.get("original_title"),
                }
            )
            continue
        from cdm_ir.disciplines.registry import is_frozen_discipline

        declared = declared_sheet_discipline(context, project_scope)
        if is_frozen_discipline(declared):
            skipped.append(
                {
                    "drawing_number": drawing,
                    "reason": "frozen_discipline",
                    "view_type": view_type,
                    "original_title": context.get("original_title"),
                }
            )
            continue
        discipline = sheet_discipline(context, project_scope)
        params, binder = _discipline_network_rules(discipline)
        if not is_plan:
            binder = None
            params = replace(params, min_chain_paper_mm=_GEOMETRY_VIEW_MIN_CHAIN_PAPER_MM)
        scale = parse_sheet_scale(context)
        lines = collect_network_view_lines(
            context,
            revision_key=key,
            objects=facts.objects,
            occurrences_by_object=occurrences,
            geometries=facts.geometries,
            transforms=facts.transforms,
            spline_objects=spline_objects,
            spline_geometries=spline_geometries,
        )
        lines, _center_lines = drop_center_lines(
            lines, facts.objects_by_ref, layers, ltypes
        )
        lines = drop_sheet_furniture_lines(
            lines, facts.objects_by_ref, block_names
        )
        circles = collect_network_view_circles(
            context,
            revision_key=key,
            objects=facts.objects,
            occurrences_by_object=occurrences,
            geometries=facts.geometries,
            transforms=facts.transforms,
        )
        leaders = collect_network_view_leaders(
            context,
            revision_key=key,
            objects=facts.objects,
            occurrences_by_object=occurrences,
            geometries=facts.geometries,
            transforms=facts.transforms,
        )
        identity_texts = collect_network_identity_texts(
            context,
            revision_key=key,
            objects=facts.objects,
            occurrences_by_object=occurrences,
            discipline=discipline,
        )
        inserts = collect_network_view_inserts(
            context,
            revision_key=key,
            objects=facts.objects,
            occurrences_by_object=occurrences,
        )
        annotation_observation = extract_sheet_annotations(
            context,
            revision_key=key,
            objects=facts.objects,
            occurrences_by_object=facts.occurrences_by_object,
            geometries=facts.geometries,
            transforms=facts.transforms,
            discipline=discipline,
        )
        observations.append(
            extract_sheet_network(
                context,
                revision_key=key,
                lines=lines,
                objects_by_ref=facts.objects_by_ref,
                furniture_boxes=furniture_boxes_for_sheet(
                    context, furniture_index, scale=scale, params=params
                ),
                annotations=annotation_observation.get("annotations") or (),
                circles=circles,
                leaders=leaders,
                identity_texts=identity_texts,
                inserts=inserts,
                objects=facts.objects,
                discipline=discipline,
                params=params,
                binder=binder,
            )
        )

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": PACKAGE_KIND,
        "revision_key": key,
        "summary": _summarize(observations, skipped, contexts),
        "sheets": [
            {
                "drawing_number": item["drawing_number"],
                "discipline": item["discipline"],
                "status": item["status"],
                **item["counts"],
                "line_stats": item["line_stats"],
            }
            for item in observations
        ],
        "skipped": skipped,
    }
    write_jsonl(destination / "observations.jsonl", observations)
    write_json(destination / "manifest.json", manifest)
    return manifest


def _summarize(
    observations: Sequence[Mapping[str, Any]],
    skipped: Sequence[Mapping[str, Any]],
    contexts: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    by_dxf: dict[str, dict[str, int]] = {}
    for item in observations:
        for dxf, stats in (item.get("line_stats") or {}).get("by_dxf", {}).items():
            entry = by_dxf.setdefault(
                dxf,
                {"collected": 0, "excluded_furniture": 0, "chained": 0, "dropped_short": 0},
            )
            for stat_key, value in stats.items():
                entry[stat_key] = entry.get(stat_key, 0) + int(value)
    return {
        "sheet_context_count": len(contexts),
        "observation_count": len(observations),
        "skipped_count": len(skipped),
        "chain_count": sum(item["counts"]["chain_count"] for item in observations),
        "identified_chain_count": sum(
            item["counts"]["identified_chain_count"] for item in observations
        ),
        "unresolved_chain_count": sum(
            item["counts"]["unresolved_chain_count"] for item in observations
        ),
        "node_count": sum(item["counts"]["node_count"] for item in observations),
        "corridor_count": sum(item["counts"]["corridor_count"] for item in observations),
        "identified_corridor_count": sum(
            item["counts"]["identified_corridor_count"] for item in observations
        ),
        "riser_binding_count": sum(
            item["counts"]["riser_binding_count"] for item in observations
        ),
        "residue_member_count": sum(
            int((item.get("counts") or {}).get("residue_member_count") or 0)
            for item in observations
        ),
        "line_stats_by_dxf": by_dxf,
    }
