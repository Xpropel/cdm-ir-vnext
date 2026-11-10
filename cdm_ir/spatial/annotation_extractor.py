"""文字标注提取器：拼「组 + 可选伴生路径」，与轴线提取器同级。

图名含说明 / 清单 / 目录则整页不跑，与区域提取器同一条闸门，无开关。
两遍：先每页收字，再跨页认图签家具；表区/说明段禁止配对；
身份字收成行栈后再走极性装配。不解析平法，不绑宿主。
生产数据源是 PresenterView（sheet.texts / paths / leaders）；
缺视口时才回退 CAD-IR，供单测。禁止就近文字 / 就近对象回退。
门窗号无对象端标 awaiting_opening_symbol，不就近绑墙。
图例样品只打 legend_candidate 预留，本波不迁出。
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.io import component_write_escape
from cdm_ir.evidence.citations import extract_handles, normalize_handle
from cdm_ir.primitives import view_collect
from cdm_ir.primitives.coords import sheet_box_to_world
from cdm_ir.primitives.leaders import ViewLine
from cdm_ir.primitives.view_collect import (
    LEADER_POLYLINE_MAX_EXTENT,
    LEADER_POLYLINE_MAX_POINTS,
    NATIVE_LEADER_DXF,
    center_in_bbox,
)
from cdm_ir.spatial.annotation_furniture import (
    EMPTY_TITLE_STAMP_NAMES,
    boxes_overlap,
    center_in_any_box,
    is_frame_furniture,
    is_paper_size_text,
    is_sheet_mark_text,
    is_title_field_text,
    lock_frame_furniture,
    lock_values,
    relative_position,
    shares_sheet_edge,
)
from cdm_ir.spatial.annotation_groups import (
    attach_unpaired_stack_neighbors,
    group_annotation_rows,
)
from cdm_ir.spatial.annotation_kinds import (
    classify_annotation_kind,
    is_axis_token_text,
    is_identity_annotation_text,
    is_note_like_text,
    is_pairable_kind,
    is_pure_numeric_text,
)
from cdm_ir.spatial.annotation_normalize import normalize_annotation_text
from cdm_ir.spatial.annotation_regions import (
    assign_regions,
    detect_note_regions,
    detect_table_regions,
)
from cdm_ir.spatial.axis_geometry import bbox
from cdm_ir.spatial.extractor_io import (
    notes_skip_reason,
    read_jsonl,
    revision_key,
    write_json,
    write_jsonl,
)
from cdm_ir.spatial.sheet_regions.builder import TITLE_SKIP_MARKERS, blocked_title_marker

AWAITING_OPENING_SYMBOL = "awaiting_opening_symbol"
BINDING_STATUS_CLOSED_SET = frozenset({"paired", "unbound", AWAITING_OPENING_SYMBOL})
KIND_DOOR_WINDOW = "door_window_mark"
# Presenter decode_cad_text 把 %%132 收成 φ；标注通道走 cad_escapes 的 C 级。
_PRESENTER_REBAR_PHI_RE = re.compile(r"(?<=\d)[φΦ](?=\d)|(?<![\w])[φΦ](?=\d{1,2}@)")
LEGEND_SAMPLE_RE = re.compile(
    r"^(?:板|梁|柱|墙|节点[一二三四五六七八九十0-9]+|箍筋类型\d+)$"
)
LEGEND_NAMING_MAX_LEN = 16
LEGEND_NOTE_MARKERS = ("。", "；", ";", "注：", "注:", "表示为")


def sheet_title(context: Mapping[str, Any]) -> str:
    return str(
        context.get("original_title")
        or context.get("normalized_title")
        or context.get("title")
        or ""
    )


def sheet_skip_reason(context: Mapping[str, Any]) -> str | None:
    """图名含说明 / 清单 / 目录则整页不跑。无开关，view_type 不能绕过。

    与区域提取器、表格提取器同一条图名闸门。其余页再看几何通道分流。
    """

    if blocked_title_marker(sheet_title(context)):
        return "title_blocked"
    return notes_skip_reason(context)


def indicator_path_layer_ok(leaf: str) -> bool:
    """指示路径按几何认。轴网、图框、尺寸链、钢筋示意不承担归属。

    钢筋文字/引线层（REIN-TEXT、筋号）上的短开口路径仍是指示路径；
    与尺寸文字层同一条例外。天正/院内引线方言（A-Dim-Lead、
    DIM_LEADER、PUB_DIM、ANNO-LEAD）层名带 DIM 但仍是炸开的指示
    路径，不是尺寸链。原生 LEADER 实体不走本闸门。
    """

    upper = str(leaf or "").upper()
    if not upper:
        return False
    annotation_layer = any(
        token in upper
        for token in ("TEXT", "号", "LEADER", "LEAD", "引", "ANNO", "PUB_DIM")
    )
    if any(token in upper for token in ("AXIS", "轴", "GRID", "图签", "TITLE", "TBL", "VIEWPORT")):
        return False
    if upper in {"0", "DEFPOINTS", "TAB", "TABLE"}:
        return False
    # 墙柱窗楼梯散水是对象本身，不是指示路径。文字/引线层上的炸开段除外。
    if any(
        token in upper
        for token in ("WALL", "COL", "WIND", "STRS", "STAIR", "GRND", "WARE", "RAIL", "LINE-S")
    ) and not annotation_layer:
        return False
    if "REIN" in upper and not annotation_layer:
        return False
    if any(token in upper for token in ("DIM", "尺寸")) and not annotation_layer:
        return False
    return True


def indicator_path_collect_ok(leaf: str) -> bool:
    """收集闸：白名单照收；对象类层仍不收。钢筋示意层留给几何装配。

    层名不是否决贴字路径的唯一门槛。AXIS / 墙柱 / 尺寸链仍是对象本身。
    """

    if indicator_path_layer_ok(leaf):
        return True
    upper = str(leaf or "").upper()
    if not upper or upper in {"0", "DEFPOINTS"}:
        return False
    if any(token in upper for token in ("AXIS", "轴", "GRID", "图签", "TITLE", "TBL", "VIEWPORT")):
        return False
    if upper in {"TAB", "TABLE"}:
        return False
    if any(
        token in upper
        for token in ("WALL", "COL", "WIND", "STRS", "STAIR", "GRND", "WARE", "RAIL", "LINE-S")
    ):
        return False
    if any(token in upper for token in ("DIM", "尺寸")):
        return False
    return True


def collect_view_text_items(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    extra_bboxes: Sequence[Sequence[float]] | None = None,
    discipline: str | None = None,
) -> list[dict[str, Any]]:
    """基础收集见 primitives.view_collect；这里做归一化、分类与字高推断。

    ``extra_bboxes`` 是分区器给出的详图 / 结构信息区世界框。主视图外
    的构件标记走同一套 ``annotation_kinds``；纯数字、轴号单字、说明
    段落不收。``discipline`` 决定分类词表：结施/缺省走原结施词表，
    机电三专业加载各自 ``disciplines/<x>/rules/annotation_kinds``。
    """

    view_bbox = bbox(context.get("bbox"))
    if view_bbox is None and not extra_bboxes:
        return []
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    rel_bbox = view_bbox

    def add_from(collect_context: Mapping[str, Any], *, from_region: bool) -> None:
        collect_box = bbox(collect_context.get("bbox"))
        if collect_box is None:
            return
        for base in view_collect.collect_view_text_items(
            collect_context, objects, occurrences_by_object, revision_key
        ):
            key = (
                str(base.get("source_record_id") or ""),
                str(base.get("occurrence_id") or ""),
            )
            if key in seen:
                continue
            raw = str(base["value"])
            value = normalize_annotation_text(raw)
            if not value:
                continue
            if from_region:
                if is_note_like_text(value):
                    continue
                if not is_identity_annotation_text(value):
                    continue
            seen.add(key)
            center = base["center"]
            result.append(
                {
                    "raw_value": raw,
                    "value": value,
                    "kind": classify_annotation_kind(value, discipline),
                    "center": center,
                    "bbox": base["bbox"],
                    "rel": relative_position(center, rel_bbox or collect_box),
                    "source_record_id": base["source_record_id"],
                    "occurrence_id": base["occurrence_id"],
                    "occurrence_path": base["occurrence_path"],
                    "cad_object_ref": base["cad_object_ref"],
                    "view_ref": base["view_ref"],
                    "layer_name": base["layer_name"],
                    "rotation": base["rotation"],
                    "height": _inferred_height(base["height"], base["bbox"]),
                    "region_source": "sheet_region" if from_region else "view",
                }
            )

    if view_bbox is not None:
        add_from(context, from_region=False)
    for extra in extra_bboxes or ():
        extra_box = bbox(extra)
        if extra_box is None:
            continue
        extra_context = dict(context)
        extra_context["bbox"] = list(extra_box)
        add_from(extra_context, from_region=True)
    return result


def collect_view_indicator_paths(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
):
    """收集视图内短开口路径。LINE / 开口折线 / ARC 只是编码。"""

    return view_collect.collect_view_lines(
        context=context,
        revision_key=revision_key,
        objects=objects,
        occurrences_by_object=occurrences_by_object,
        geometries=geometries,
        transforms=transforms,
        layer_predicate=indicator_path_collect_ok,
        include_open_polylines=True,
    )


def _xy(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) < 2:
        return None
    try:
        return (float(value[0]), float(value[1]))
    except (TypeError, ValueError):
        return None


def _point_in_any_box(
    point: Sequence[float],
    boxes: Sequence[Sequence[float]],
) -> bool:
    for box in boxes:
        coerced = bbox(box)
        if coerced is None:
            continue
        if coerced[0] <= float(point[0]) <= coerced[2] and coerced[1] <= float(point[1]) <= coerced[3]:
            return True
    return False


def _extent_ok(points: Sequence[tuple[float, float]]) -> bool:
    if len(points) < 2:
        return False
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return max(max(xs) - min(xs), max(ys) - min(ys)) <= LEADER_POLYLINE_MAX_EXTENT


def _view_line_from_presenter(
    record: Mapping[str, Any],
    points: Sequence[tuple[float, float]],
    *,
    handle: str | None = None,
) -> ViewLine | None:
    if not _extent_ok(points):
        return None
    layer_name = str(record.get("layer_name") or "")
    leaf = str(record.get("layer_leaf") or layer_name.rsplit("$", 1)[-1])
    token = str(handle or record.get("handle") or "")
    return ViewLine(
        handle=token,
        layer_leaf=leaf,
        start=points[0],
        end=points[-1],
        source_record_id=str(record.get("source_record_id") or ""),
        occurrence_id=str(record.get("occurrence_id") or ""),
        cad_object_ref=record.get("cad_object_ref"),
        points=tuple(points),
    )


def _leader_points_from_record(record: Mapping[str, Any]) -> list[list[tuple[float, float]]]:
    geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
    found: list[list[tuple[float, float]]] = []
    raw_points = (geometry or {}).get("points") or (geometry or {}).get("vertices")
    if isinstance(raw_points, Sequence) and not isinstance(raw_points, (str, bytes)):
        world = [item for item in (_xy(point) for point in raw_points) if item is not None]
        if len(world) >= 2:
            found.append(world)
    for op in record.get("draw_ops") or ():
        if not isinstance(op, Mapping):
            continue
        start = _xy(op.get("start") or op.get("p0"))
        end = _xy(op.get("end") or op.get("p1"))
        if start is not None and end is not None:
            found.append([start, end])
        poly = op.get("points") or op.get("vertices")
        if isinstance(poly, Sequence) and not isinstance(poly, (str, bytes)):
            world = [item for item in (_xy(point) for point in poly) if item is not None]
            if len(world) >= 2:
                found.append(world)
    return found


def presenter_text_for_classify(content: str) -> str:
    """把视口展示用 φ 收成标注通道的钢筋级别字母，再走 normalize。"""

    return _PRESENTER_REBAR_PHI_RE.sub("C", str(content or ""))


def collect_presenter_text_items(
    sheet: Any,
    context: Mapping[str, Any],
    *,
    extra_bboxes: Sequence[Sequence[float]] | None = None,
    discipline: str | None = None,
) -> list[dict[str, Any]]:
    """PresenterView texts() → 与 CAD-IR collect 同形的字记录。"""

    view_bbox = bbox(context.get("bbox")) or bbox(getattr(sheet, "view_bbox", None))
    extras = [box for box in (bbox(item) for item in extra_bboxes or ()) if box]
    if view_bbox is None and not extras:
        return []
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    rel_bbox = view_bbox
    for record in sheet.texts():
        block = record.get("text") if isinstance(record.get("text"), Mapping) else {}
        raw = str((block or {}).get("content") or "").strip()
        if not raw:
            continue
        value = normalize_annotation_text(presenter_text_for_classify(raw))
        if not value:
            continue
        box = bbox(record.get("bbox") or (block or {}).get("bbox"))
        insertion = _xy((block or {}).get("insertion"))
        if insertion is None and box is not None:
            insertion = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
        if insertion is None:
            continue
        center = (
            ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0) if box is not None else insertion
        )
        in_view = view_bbox is not None and (
            view_bbox[0] <= center[0] <= view_bbox[2]
            and view_bbox[1] <= center[1] <= view_bbox[3]
        )
        in_extra = _point_in_any_box(center, extras)
        if not in_view and not in_extra:
            continue
        from_region = bool(in_extra and not in_view)
        if from_region:
            if is_note_like_text(value):
                continue
            if not is_identity_annotation_text(value):
                continue
        key = (
            str(record.get("source_record_id") or ""),
            str(record.get("occurrence_id") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        if box is None:
            height = (block or {}).get("height") or 1.0
            try:
                pad = max(float(height), 1.0)
            except (TypeError, ValueError):
                pad = 1.0
            box = (center[0] - pad, center[1] - pad, center[0] + pad, center[1] + pad)
        result.append(
            {
                "raw_value": raw,
                "value": value,
                "kind": classify_annotation_kind(value, discipline),
                "center": center,
                "bbox": list(box),
                "rel": relative_position(center, rel_bbox or box),
                "source_record_id": record.get("source_record_id"),
                "occurrence_id": record.get("occurrence_id"),
                "occurrence_path": str(record.get("occurrence_id") or "").removeprefix(
                    "occurrence:"
                ),
                "cad_object_ref": record.get("cad_object_ref"),
                "view_ref": context.get("view_id"),
                "layer_name": record.get("layer_name") or (block or {}).get("layer_name"),
                "rotation": (block or {}).get("rotation_deg") or record.get("rotation"),
                "height": _inferred_height((block or {}).get("height"), box),
                "region_source": "sheet_region" if from_region else "view",
            }
        )
    return result


def collect_presenter_indicator_paths(
    sheet: Any,
    context: Mapping[str, Any],
) -> list[ViewLine]:
    """PresenterView paths / 开口折线 / 原生 ARC / leaders → ViewLine。

    不收 bulge 派生弧，避免门扇弧冒充指示路径。层闸与 CAD-IR 收集同一条。
    """

    view_bbox = bbox(context.get("bbox")) or bbox(getattr(sheet, "view_bbox", None))
    if view_bbox is None:
        return []
    result: list[ViewLine] = []
    seen: set[tuple[str, tuple[float, float], tuple[float, float]]] = set()

    def add(record: Mapping[str, Any], points: Sequence[tuple[float, float]], *, handle: str | None = None) -> None:
        layer_name = str(record.get("layer_name") or "")
        leaf = str(record.get("layer_leaf") or layer_name.rsplit("$", 1)[-1])
        dxf = str(record.get("dxf") or "").upper()
        native = dxf in NATIVE_LEADER_DXF
        if not native and not indicator_path_collect_ok(leaf):
            return
        line = _view_line_from_presenter(record, points, handle=handle)
        if line is None:
            return
        box = (
            min(point[0] for point in line.vertices()),
            min(point[1] for point in line.vertices()),
            max(point[0] for point in line.vertices()),
            max(point[1] for point in line.vertices()),
        )
        if not center_in_bbox(box, view_bbox):
            return
        key = (line.handle, line.start, line.end)
        if key in seen:
            return
        seen.add(key)
        result.append(line)

    for record in sheet.paths():
        geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
        start = _xy((geometry or {}).get("start"))
        end = _xy((geometry or {}).get("end"))
        if start is None or end is None:
            continue
        add(record, (start, end))
    for record in sheet.polylines():
        geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
        if geometry.get("closed"):
            continue
        raw_points = geometry.get("points") if geometry else None
        if not isinstance(raw_points, Sequence) or isinstance(raw_points, (str, bytes)):
            continue
        if not (2 <= len(raw_points) <= LEADER_POLYLINE_MAX_POINTS):
            continue
        world = [item for item in (_xy(point) for point in raw_points) if item is not None]
        if len(world) < 2:
            continue
        add(record, world)
    for record in sheet.arcs():
        if str(record.get("dxf") or "").upper() != "ARC":
            continue
        geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
        start = _xy((geometry or {}).get("start"))
        end = _xy((geometry or {}).get("end"))
        if start is None or end is None:
            continue
        add(record, (start, end))
    for record in sheet.window(plot_visible_only=False, dxf=tuple(NATIVE_LEADER_DXF)):
        polylines = _leader_points_from_record(record)
        handle = str(record.get("handle") or "")
        for index, points in enumerate(polylines):
            token = handle if len(polylines) == 1 else f"{handle}:{index}"
            add(record, points, handle=token)
    return result


def collect_sheet_text_bundle_from_presenter(
    sheet: Any,
    context: Mapping[str, Any],
    *,
    extra_bboxes: Sequence[Sequence[float]] | None = None,
    discipline: str | None = None,
) -> dict[str, Any]:
    texts = collect_presenter_text_items(
        sheet,
        context,
        extra_bboxes=extra_bboxes,
        discipline=discipline,
    )
    return {
        "drawing_number": str(context.get("drawing_number") or ""),
        "view_ref": str(context.get("view_id") or ""),
        "view_bbox": list(context.get("bbox") or getattr(sheet, "view_bbox", None) or []),
        "texts": texts,
        "deferred_measure_count": sum(1 for item in texts if is_pure_numeric_text(item["value"])),
        "deferred_axis_token_count": sum(
            1
            for item in texts
            if is_axis_token_text(item["value"]) and not is_pure_numeric_text(item["value"])
        ),
    }


def is_legend_sample_name(value: str) -> bool:
    """页角样品命名语法，不是某张图的字符串枚举。"""

    text = normalize_annotation_text(value).replace(" ", "")
    return bool(text) and LEGEND_SAMPLE_RE.fullmatch(text) is not None


def _is_legend_title(value: str) -> bool:
    compact = normalize_annotation_text(value).replace(" ", "")
    return bool(compact) and "图例" in compact and len(compact) <= 24


def _is_legend_naming_text(value: str) -> bool:
    compact = normalize_annotation_text(value).replace(" ", "")
    if not compact or compact == "图例" or _is_legend_title(compact):
        return False
    if len(compact) > LEGEND_NAMING_MAX_LEN:
        return False
    if any(marker in compact for marker in LEGEND_NOTE_MARKERS):
        return False
    if compact[:1].isdigit() and "、" in compact[:3]:
        return False
    return True


def _legend_seats_from_titles(
    texts: Sequence[Mapping[str, Any]],
) -> list[tuple[float, float, float, float]]:
    seats: list[tuple[float, float, float, float]] = []
    for text in texts:
        if not _is_legend_title(str(text.get("value") or "")):
            continue
        box = bbox(text.get("bbox"))
        if box is None:
            continue
        width = max(box[2] - box[0], 1.0)
        height = max(box[3] - box[1], 1.0)
        seats.append(
            (
                box[0] - max(width * 2.0, 400.0),
                box[1] - max(height * 22.0, 2500.0),
                box[2] + max(width * 10.0, 4500.0),
                box[3] + max(height * 2.0, 400.0),
            )
        )
    return seats


def _mark_legend_candidates(
    annotations: Sequence[dict[str, Any]],
    catalog_texts: Sequence[Mapping[str, Any]],
) -> None:
    """只打预留标记，不迁出、不改 pairable 分母。"""

    seats = _legend_seats_from_titles(catalog_texts)
    for item in annotations:
        if str(item.get("kind") or "") != "other":
            item["legend_candidate"] = False
            continue
        value = str(item.get("value") or "")
        if is_legend_sample_name(value):
            item["legend_candidate"] = True
            continue
        center = item.get("center")
        in_seat = (
            isinstance(center, Sequence)
            and not isinstance(center, (str, bytes))
            and len(center) >= 2
            and _point_in_any_box(center, seats)
        )
        item["legend_candidate"] = bool(in_seat and _is_legend_naming_text(value))


def _apply_binding_status(annotations: Sequence[dict[str, Any]]) -> None:
    """门窗号无对象端 → awaiting_opening_symbol。不就近、不写 host_ref。"""

    for item in annotations:
        item.setdefault("legend_candidate", False)
        item["host_ref"] = item.get("host_ref")
        kind = str(item.get("kind") or "")
        has_object = item.get("object_end") is not None or item.get("companion") is not None
        if kind == KIND_DOOR_WINDOW and not has_object:
            item["status"] = AWAITING_OPENING_SYMBOL
        elif item.get("companion") is not None:
            item["status"] = "paired"
        else:
            item["status"] = item.get("status") or "unbound"


def is_pairable_unbound_record(item: Mapping[str, Any]) -> bool:
    """黄金 unbound 分母：pairable 且无指示路径，且不是 awaiting_opening_symbol。"""

    if str(item.get("status") or "") == AWAITING_OPENING_SYMBOL:
        return False
    if item.get("companion") is not None or item.get("object_end") is not None:
        return False
    return is_pairable_kind(str(item.get("kind") or ""))


def collect_sheet_text_bundle(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    extra_bboxes: Sequence[Sequence[float]] | None = None,
    discipline: str | None = None,
) -> dict[str, Any]:
    texts = collect_view_text_items(
        context,
        revision_key=revision_key,
        objects=objects,
        occurrences_by_object=occurrences_by_object,
        extra_bboxes=extra_bboxes,
        discipline=discipline,
    )
    return {
        "drawing_number": str(context.get("drawing_number") or ""),
        "view_ref": str(context.get("view_id") or ""),
        "view_bbox": list(context.get("bbox") or []),
        "texts": texts,
        "deferred_measure_count": sum(1 for item in texts if is_pure_numeric_text(item["value"])),
        "deferred_axis_token_count": sum(
            1
            for item in texts
            if is_axis_token_text(item["value"]) and not is_pure_numeric_text(item["value"])
        ),
    }


def extract_sheet_annotations(
    context: Mapping[str, Any],
    *,
    revision_key: str,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
    furniture: Mapping[str, Any] | None = None,
    extra_bboxes: Sequence[Sequence[float]] | None = None,
    discipline: str | None = None,
) -> dict[str, Any]:
    """一页文字标注。图名含说明/清单/目录整页空；详图仍提取。"""

    reason = sheet_skip_reason(context)
    if reason is not None:
        return _skipped_observation(context, reason=reason)

    bundle = collect_sheet_text_bundle(
        context,
        revision_key=revision_key,
        objects=objects,
        occurrences_by_object=occurrences_by_object,
        extra_bboxes=extra_bboxes,
        discipline=discipline,
    )
    paths = collect_view_indicator_paths(
        context,
        revision_key=revision_key,
        objects=objects,
        occurrences_by_object=occurrences_by_object,
        geometries=geometries,
        transforms=transforms,
    )
    return finish_sheet_annotations(
        bundle, paths, furniture=furniture, table_boxes=None
    )


def _ref_tokens(ref: Any) -> set[str]:
    text = str(ref or "").strip()
    if not text:
        return set()
    found = {text}
    if text.startswith("source-record:") or text.startswith("cad:"):
        found.add(text.rsplit(":", 1)[-1].upper())
    handle = normalize_handle(text.rsplit(":", 1)[-1] if ":" in text else text)
    if handle:
        found.add(handle)
    return {item for item in found if item}


def _circle_source_token(record: Mapping[str, Any]) -> str:
    identity = record.get("identity") if isinstance(record.get("identity"), Mapping) else {}
    for value in (
        record.get("source_record_id"),
        identity.get("source_record_id") if identity else None,
        record.get("handle"),
        identity.get("handle") if identity else None,
    ):
        text = str(value or "").strip()
        if text.startswith("source-record:"):
            return text
    return ""


def _candidate_text_refs(record: Mapping[str, Any]) -> list[str]:
    identity = record.get("identity") if isinstance(record.get("identity"), Mapping) else {}
    circle = _circle_source_token(record)
    circle_handle = circle.rsplit(":", 1)[-1].upper() if circle else ""
    refs: list[str] = []
    for value in (
        *(record.get("evidence_refs") or ()),
        *(identity.get("evidence_refs") or ()),
    ):
        text = str(value or "").strip()
        if text.startswith("source-record:") and text != circle:
            if text.rsplit(":", 1)[-1].upper() != circle_handle:
                refs.append(text)
    for mark in list(record.get("marks") or ()) + list(
        record.get("member_mark_candidates") or ()
    ):
        if not isinstance(mark, Mapping):
            continue
        evidence = mark.get("evidence") if isinstance(mark.get("evidence"), Mapping) else {}
        text = str((evidence or {}).get("source_record_id") or "").strip()
        if text.startswith("source-record:") and text != circle:
            refs.append(text)
    return refs


def claimed_index_label_ids(project_root: str | Path | None) -> set[str]:
    """轴网 index_circles.text_refs 与 index_bubble 候选（含 rejected）认领的文字。"""

    claimed: set[str] = set()
    if project_root is None:
        return claimed
    root = Path(project_root).expanduser().resolve()
    axis_path = root / "components" / "axis_extractor" / "observations.jsonl"
    if axis_path.is_file():
        for row in read_jsonl(axis_path):
            for circle in row.get("index_circles") or ():
                if not isinstance(circle, Mapping):
                    continue
                refs = circle.get("text_refs")
                if refs is None:
                    refs = circle.get("text_ref")
                if isinstance(refs, str):
                    refs = [refs]
                for ref in refs or ():
                    claimed.update(_ref_tokens(ref))
    bubble_dir = root / "components" / "index_bubble"
    for name in ("observations.jsonl", "rejected.jsonl"):
        path = bubble_dir / name
        if not path.is_file():
            continue
        for row in read_jsonl(path):
            records = [row]
            if isinstance(row.get("candidates"), list):
                records = [item for item in row["candidates"] if isinstance(item, Mapping)]
            for record in records:
                kind = str(record.get("candidate_kind") or "")
                if kind and kind != "index_bubble":
                    continue
                for ref in _candidate_text_refs(record):
                    claimed.update(_ref_tokens(ref))
    return claimed


def _annotation_claimed(item: Mapping[str, Any], claimed: set[str]) -> bool:
    if not claimed:
        return False
    for value in (
        item.get("source_record_id"),
        item.get("cad_object_ref"),
        *((line.get("source_record_id") if isinstance(line, Mapping) else None)
          for line in item.get("lines") or ()),
    ):
        if _ref_tokens(value) & claimed:
            return True
    return False


def _demote_index_claimed_door_window_marks(
    annotations: Sequence[dict[str, Any]],
    claimed: set[str],
) -> None:
    """对象端已认领的文字不得保持 door_window_mark。不就近、不按页名。"""

    for item in annotations:
        if str(item.get("kind") or "") != "door_window_mark":
            continue
        if not _annotation_claimed(item, claimed):
            continue
        item["kind"] = "other"
        for line in item.get("lines") or ():
            if isinstance(line, dict) and str(line.get("kind") or "") == "door_window_mark":
                line["kind"] = "other"


def finish_sheet_annotations(
    bundle: Mapping[str, Any],
    paths: Sequence[Any],
    *,
    furniture: Mapping[str, Any] | None = None,
    table_boxes: Sequence[Sequence[float]] | None = None,
    claimed_index_ids: set[str] | None = None,
) -> dict[str, Any]:
    from cdm_ir.primitives.annotation_analyzer import (
        identify_annotation_segments as assemble_annotations,
    )

    view_bbox = bbox(bundle.get("view_bbox"))
    texts = [dict(item) for item in bundle.get("texts") or []]
    furniture_items = []
    leftover = []
    for item in texts:
        if is_frame_furniture(item, furniture):
            item["region"] = "furniture"
            furniture_items.append(item)
        else:
            leftover.append(item)
    table_regions = detect_table_regions(leftover, lattice_boxes=table_boxes)
    note_regions = detect_note_regions(leftover)
    regions = [*table_regions, *note_regions]
    leftover = assign_regions(leftover, regions)
    table_items = [item for item in leftover if item.get("region") == "table"]
    note_items = [item for item in leftover if item.get("region") == "note"]
    identity = [
        item
        for item in leftover
        if not item.get("region")
        and is_identity_annotation_text(item["value"])
        and is_pairable_kind(str(item.get("kind") or ""))
    ]
    unpaired_other = [
        item
        for item in leftover
        if not item.get("region")
        and is_identity_annotation_text(item["value"])
        and not is_pairable_kind(str(item.get("kind") or ""))
    ]
    if view_bbox is None:
        return _empty_observation(
            bundle,
            method="no_view_bbox",
            deferred_measure_count=int(bundle.get("deferred_measure_count") or 0),
            deferred_axis_token_count=int(bundle.get("deferred_axis_token_count") or 0),
        )
    groups = group_annotation_rows(identity)
    assembled = assemble_annotations(
        groups,
        paths,
        text_bbox_fn=lambda mark: mark["bbox"],
        layer_fn=lambda mark: str(mark.get("layer_name") or "").rsplit("$", 1)[-1],
        text_center_fn=lambda mark: mark["center"],
        text_height_fn=lambda mark: mark.get("line_height") or mark.get("height"),
        path_layer_ok=indicator_path_layer_ok,
    )
    assembled = attach_unpaired_stack_neighbors(assembled)
    drawing = str(bundle.get("drawing_number") or "")
    records = [
        _group_record(item, drawing_number=drawing, index=index)
        for index, item in enumerate(assembled)
    ]
    other_records = [
        _singleton_unpaired(item, drawing_number=drawing, index=index)
        for index, item in enumerate(unpaired_other)
    ]
    annotations = records + other_records
    _demote_index_claimed_door_window_marks(annotations, claimed_index_ids or set())
    _mark_legend_candidates(annotations, leftover + furniture_items)
    _apply_binding_status(annotations)
    pairable = [item for item in annotations if is_pairable_kind(str(item.get("kind") or ""))]
    paired = sum(1 for item in pairable if item.get("companion") is not None)
    unpaired = sum(1 for item in pairable if is_pairable_unbound_record(item))
    styles = Counter(item.get("style") for item in records if item.get("companion"))
    evidence_refs = [
        ref
        for item in records
        for ref in (
            item.get("source_record_id"),
            item.get("occurrence_id"),
            (item.get("companion") or {}).get("source_record_id"),
        )
        if ref
    ]
    return {
        "drawing_number": drawing,
        "view_ref": str(bundle.get("view_ref") or ""),
        "status": "extracted" if annotations or furniture_items else "empty",
        "annotations": annotations,
        "frame_furniture": [_furniture_brief(item) for item in furniture_items],
        "furniture_handles": _furniture_handles(furniture_items),
        "table_texts": [_text_brief(item) for item in table_items],
        "note_paragraphs": [_text_brief(item) for item in note_items],
        "regions": {
            "tables": [dict(item) for item in table_regions],
            "notes": [dict(item) for item in note_regions],
        },
        "leader_consensus": {
            "hook": int(styles.get("hook") or 0),
            "straight": int(styles.get("straight") or 0),
        },
        "paired_count": paired,
        "unpaired_count": unpaired,
        "furniture_count": len(furniture_items),
        "table_text_count": len(table_items),
        "note_paragraph_count": len(note_items),
        "deferred_measure_count": int(bundle.get("deferred_measure_count") or 0),
        "deferred_axis_token_count": int(bundle.get("deferred_axis_token_count") or 0),
        "evidence_refs": list(dict.fromkeys(evidence_refs)),
        "view_bbox": list(view_bbox),
        "recognition_basis": {
            "method": "group_polarity_assembly",
            "host_binding": "deferred",
            "pure_numeric_excluded": True,
            "axis_tokens_excluded": True,
            "furniture_excluded": True,
            "table_pairing_blocked": True,
            "note_pairing_blocked": True,
            "pingfa_parsed": False,
            "awaiting_opening_symbol": KIND_DOOR_WINDOW,
            "legend_candidate_reserved": True,
        },
    }


def load_annotation_observations(output_dir: str | Path) -> list[dict[str, Any]]:
    return read_jsonl(Path(output_dir).expanduser().resolve() / "observations.jsonl")


STRUCTURE_REGION_KINDS = frozenset({"结构信息", "主体"})
DETAIL_REGION_MARKERS = ("详图",)


def is_structure_or_detail_region(region: Mapping[str, Any]) -> bool:
    kind = str(region.get("kind") or "")
    name = str(region.get("name") or "")
    label = str(region.get("label") or "")
    if kind in STRUCTURE_REGION_KINDS:
        return True
    return any(
        marker in kind or marker in name or marker in label
        for marker in DETAIL_REGION_MARKERS
    )


def resolve_sheet_regions_path(
    sheet_regions_dir: str | Path | None,
    *,
    output_dir: str | Path,
    documents_dir: str | Path,
) -> Path | None:
    candidates = []
    if sheet_regions_dir is not None:
        root = Path(sheet_regions_dir).expanduser().resolve()
        candidates.append(root / "sheet-regions.jsonl" if root.is_dir() else root)
    output_path = Path(output_dir).expanduser().resolve()
    candidates.append(output_path.parent / "sheet_regions" / "sheet-regions.jsonl")
    documents_path = Path(documents_dir).expanduser().resolve()
    candidates.append(
        documents_path.parent / "components" / "sheet_regions" / "sheet-regions.jsonl"
    )
    for path in candidates:
        if path.is_file():
            return path
    return None


def load_structure_region_world_boxes(
    sheet_regions_path: str | Path | None,
) -> dict[str, list[tuple[float, float, float, float]]]:
    """分区器纸面框 → 世界框，供收字范围扩到详图 / 结构信息区。"""

    if sheet_regions_path is None:
        return {}
    path = Path(sheet_regions_path)
    if not path.is_file():
        return {}
    boxes: dict[str, list[tuple[float, float, float, float]]] = {}
    for record in read_jsonl(path):
        drawing = str(record.get("drawing_number") or "")
        frame = record.get("frame_bbox")
        paper = record.get("paper_mm")
        if not drawing or not frame or not paper:
            continue
        for region in record.get("regions") or []:
            if not isinstance(region, Mapping):
                continue
            if not is_structure_or_detail_region(region):
                continue
            region_box = bbox(region.get("bbox"))
            if region_box is None:
                continue
            try:
                world = sheet_box_to_world(region_box, frame, paper)
            except (TypeError, ValueError, ZeroDivisionError):
                continue
            if world == (0.0, 0.0, 0.0, 0.0):
                continue
            boxes.setdefault(drawing, []).append(world)
    return boxes


def project_disciplines_for(documents_dir: str | Path) -> tuple[str, ...]:
    """项目专业清单：workspace.json（documents 的上级）> 空。

    只读已有 workspace/manifest，不新造判定路径；未知取值忽略。
    """

    from cdm_ir.disciplines.registry import is_frozen_discipline, normalize_disciplines
    from cdm_ir.pipeline.context import load_workspace_payload

    payload = load_workspace_payload(Path(documents_dir).expanduser().resolve().parent)
    raw = payload.get("disciplines")
    if not isinstance(raw, list):
        return ()
    resolved: list[str] = []
    for item in raw:
        try:
            normalized = normalize_disciplines((str(item),))
        except ValueError:
            continue
        for key in normalized:
            if is_frozen_discipline(key) or key in resolved:
                continue
            resolved.append(key)
    return tuple(resolved)


def declared_sheet_discipline(
    context: Mapping[str, Any],
    project_disciplines: Sequence[str] = (),
) -> str | None:
    """页上写明的专业，不管是否冻住。"""

    from cdm_ir.disciplines.registry import normalize_disciplines

    raw = str(context.get("discipline") or "").strip()
    if raw:
        try:
            normalized = normalize_disciplines((raw,))
        except ValueError:
            normalized = ()
        if len(normalized) == 1:
            return normalized[0]
    if len(project_disciplines) == 1:
        return project_disciplines[0]
    return None


def sheet_discipline(
    context: Mapping[str, Any],
    project_disciplines: Sequence[str] = (),
) -> str | None:
    """一页的专业：sheet context 的 discipline 字段优先；缺失时，
    单专业项目回落到项目专业；多专业或未知回 None（走默认结施词表）。
    冻住的机电专业回 None，不当正文词表。"""

    from cdm_ir.disciplines.registry import is_frozen_discipline

    found = declared_sheet_discipline(context, project_disciplines)
    if found is None or is_frozen_discipline(found):
        return None
    return found


def run_project_annotation_extraction(
    *,
    documents_dir: str | Path,
    cad_ir_root: str | Path,
    output_dir: str | Path,
    facts_root: str | Path | None = None,
    sheet_regions_dir: str | Path | None = None,
    table_extraction_dir: str | Path | None = None,
    disciplines: Sequence[str] | None = None,
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    from cdm_ir.core.facts import load_cad_facts
    from cdm_ir.documents.contexts import load_sheet_contexts
    from cdm_ir.evidence.compat import (
        project_root_from_output_dir as _project_root,
        try_open_presenter,
        try_sheet,
    )

    skip = component_write_escape(Path(output_dir).expanduser(), project_root)
    if skip is not None:
        return skip
    documents_path = Path(documents_dir).expanduser().resolve()
    cad_ir_path = Path(cad_ir_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)

    claimed_index_ids = claimed_index_label_ids(_project_root(destination))

    key = revision_key(facts_root, documents_path, cad_ir_path)
    contexts = load_sheet_contexts(documents_path)
    facts = load_cad_facts(cad_ir_path)
    objects = facts.objects
    geometries = facts.geometries
    transforms = facts.transforms
    occurrences_by_object = facts.occurrences_by_object
    project_root = _project_root(destination)
    presenter = try_open_presenter(project_root)

    region_boxes = load_structure_region_world_boxes(
        resolve_sheet_regions_path(
            sheet_regions_dir,
            output_dir=destination,
            documents_dir=documents_path,
        )
    )
    project_scope = (
        tuple(disciplines)
        if disciplines is not None
        else project_disciplines_for(documents_path)
    )
    bundles: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    kept_contexts: list[Mapping[str, Any]] = []
    furniture_bundles: list[dict[str, Any]] = []
    for context in contexts:
        drawing = str(context.get("drawing_number") or "")
        reason = sheet_skip_reason(context)
        if reason is not None:
            skipped.append(_skip_record(context, reason))
            continue
        presenter_sheet = try_sheet(presenter, drawing)
        extra = region_boxes.get(drawing) or ()
        discipline = sheet_discipline(context, project_scope)
        if presenter_sheet is not None:
            bundle = collect_sheet_text_bundle_from_presenter(
                presenter_sheet,
                context,
                extra_bboxes=extra,
                discipline=discipline,
            )
        else:
            bundle = collect_sheet_text_bundle(
                context,
                revision_key=key,
                objects=objects,
                occurrences_by_object=occurrences_by_object,
                extra_bboxes=extra,
                discipline=discipline,
            )
        furniture_bundles.append(bundle)
        kept_contexts.append(context)
        bundles.append(bundle)
    furniture = lock_frame_furniture(furniture_bundles)
    from cdm_ir.spatial.table_extractor import load_table_world_boxes

    lattice_boxes = load_table_world_boxes(table_extraction_dir)
    observations: list[dict[str, Any]] = []
    for context, bundle in zip(kept_contexts, bundles):
        drawing = str(context.get("drawing_number") or "")
        presenter_sheet = try_sheet(presenter, drawing)
        if presenter_sheet is not None:
            paths = collect_presenter_indicator_paths(presenter_sheet, context)
        else:
            paths = collect_view_indicator_paths(
                context,
                revision_key=key,
                objects=objects,
                occurrences_by_object=occurrences_by_object,
                geometries=geometries,
                transforms=transforms,
            )
        # 建施页格子表只证明「有表」，不关闭短字矩阵推断：漏检的整页表单
        # 会把表内短字漏成 unpaired_other。结施页格子表优先，避免把构件旁
        # 杂字收进表。不是页名分支。
        table_boxes = lattice_boxes.get(drawing)
        if sheet_discipline(context, project_scope) == "architecture":
            table_boxes = None
        observations.append(
            finish_sheet_annotations(
                bundle,
                paths,
                furniture=furniture,
                table_boxes=table_boxes,
                claimed_index_ids=claimed_index_ids,
            )
        )

    compact = [
        {
            "drawing_number": item.get("drawing_number"),
            "status": item.get("status"),
            "annotation_count": len(item.get("annotations") or []),
            "paired_count": item.get("paired_count") or 0,
            "unpaired_count": item.get("unpaired_count") or 0,
            "furniture_count": item.get("furniture_count") or 0,
            "table_text_count": item.get("table_text_count") or 0,
            "note_paragraph_count": item.get("note_paragraph_count") or 0,
            "deferred_measure_count": item.get("deferred_measure_count") or 0,
            "deferred_axis_token_count": item.get("deferred_axis_token_count") or 0,
            "leader_consensus": item.get("leader_consensus") or {},
        }
        for item in observations
    ]
    assembly = {
        "schema_version": "0.1.0",
        "package_kind": "cdm-ir-annotation-assembly",
        "furniture": {
            "min_pages": furniture.get("min_pages"),
            "sheet_count": furniture.get("sheet_count"),
            "item_count": furniture.get("item_count"),
            "items": furniture.get("items") or [],
        },
        "views": {
            str(item.get("drawing_number") or ""): {
                "leader_consensus": item.get("leader_consensus") or {},
                "regions": item.get("regions") or {},
                "furniture_count": item.get("furniture_count") or 0,
                "table_text_count": item.get("table_text_count") or 0,
                "note_paragraph_count": item.get("note_paragraph_count") or 0,
                "annotation_count": len(item.get("annotations") or []),
                "paired_count": item.get("paired_count") or 0,
            }
            for item in observations
        },
    }
    writable_furniture = {
        key: value for key, value in furniture.items() if key != "keys"
    }
    assembly["furniture"] = {
        **assembly["furniture"],
        **{key: value for key, value in writable_furniture.items() if key not in assembly["furniture"]},
    }
    manifest = {
        "schema_version": "0.1.0",
        "package_kind": "cdm-ir-annotation-extractor",
        "revision_key": key,
        "summary": {
            "sheet_context_count": len(contexts),
            "observation_count": len(observations),
            "skipped_count": len(skipped),
            "skipped_title_count": sum(
                1 for item in skipped if item.get("reason") == "title_blocked"
            ),
            "annotation_count": sum(item["annotation_count"] for item in compact),
            "paired_count": sum(item["paired_count"] for item in compact),
            "unpaired_count": sum(item["unpaired_count"] for item in compact),
            "furniture_count": sum(item["furniture_count"] for item in compact),
            "table_text_count": sum(item["table_text_count"] for item in compact),
            "note_paragraph_count": sum(item["note_paragraph_count"] for item in compact),
            "deferred_measure_count": sum(item["deferred_measure_count"] for item in compact),
            "row_stack_count": sum(
                1
                for item in observations
                for annotation in item.get("annotations") or []
                if annotation.get("role") == "row_stack"
            ),
        },
        "sheets": compact,
        "skipped": skipped,
    }
    furniture_rows = _furniture_region_rows(observations)
    seen_furniture = {str(row.get("region_handle") or "") for row in furniture_rows}
    for bundle in furniture_bundles:
        for item in bundle.get("texts") or ():
            if not is_frame_furniture(item, furniture):
                continue
            for handle in _furniture_handles([item]):
                token = str(handle or "").upper()
                if not token or token in seen_furniture:
                    continue
                seen_furniture.add(token)
                furniture_rows.append({"region_handle": token, "region_kind": "图签区"})
    offsheet = collect_offsheet_furniture_handles(
        objects=objects,
        occurrences_by_object=occurrences_by_object,
        contexts=contexts,
        lock=furniture,
        revision_key=key,
    )
    for handle in offsheet:
        token = str(handle or "").upper()
        if not token or token in seen_furniture:
            continue
        seen_furniture.add(token)
        furniture_rows.append({"region_handle": token, "region_kind": "图签区"})
    for item in observations:
        item.pop("furniture_handles", None)
    write_json(destination / "assembly.json", assembly)
    from cdm_ir.primitives.view_collect import source_record_id as _source_record_id
    from cdm_ir.evidence.compat import (
        consumed_presenter_fingerprint,
        project_root_from_output_dir,
        stamp_page_contract,
        write_artifact_manifest,
    )

    project_root = project_root_from_output_dir(destination)
    stamped_obs = [
        stamp_page_contract(
            row,
            drawing_number=str(row.get("drawing_number") or ""),
            revision_key=key,
            members=list(row.get("annotations") or ()) or (row,),
            schema_id="cdm.annotation_observation/1.0.0",
        )
        for row in observations
    ]
    stamped_furniture = [
        stamp_page_contract(
            {
                **row,
                "source_record_id": _source_record_id(
                    key, str(row.get("region_handle") or "FURNITURE")
                ),
                "occurrence_id": "occurrence:furniture/%s"
                % str(row.get("region_handle") or "FURNITURE"),
            },
            drawing_number=str(row.get("drawing_number") or "FURNITURE"),
            revision_key=key,
            members=(row,),
            schema_id="cdm.annotation_observation/1.0.0",
        )
        for row in furniture_rows
    ]
    write_jsonl(destination / "observations.jsonl", stamped_obs)
    write_jsonl(destination / "furniture_region.jsonl", stamped_furniture)
    consumed = consumed_presenter_fingerprint(project_root) if project_root else {}
    write_artifact_manifest(
        destination / "manifest.json",
        extractor_id="annotation_extractor",
        schema_ids=["cdm.annotation_observation/1.0.0"],
        artifact_path=destination / "observations.jsonl",
        consumed=consumed,
        extra=manifest,
    )
    return manifest


def collect_offsheet_furniture_handles(
    *,
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
    contexts: Sequence[Mapping[str, Any]],
    lock: Mapping[str, Any] | None,
    revision_key: str,
) -> list[str]:
    """图框外的图签栏、幅面字、空图章、图框接缝。不进构件通道。"""

    del revision_key
    sheet_boxes = [box for box in (bbox(item.get("bbox")) for item in contexts) if box]
    locked = lock_values(lock)
    names = _definition_names(objects)
    found: set[str] = set()
    title_boxes: list[tuple[float, float, float, float]] = []
    for source in objects:
        dxf = str(source.get("dxf") or "")
        handle = normalize_handle(str(source.get("handle") or ""))
        if not handle:
            continue
        if dxf == "INSERT":
            name = str(source.get("definition_name") or "") or names.get(
                str(
                    source.get("block_definition_ref")
                    or source.get("definition_ref")
                    or ""
                ),
                "",
            )
            if name in EMPTY_TITLE_STAMP_NAMES:
                found.add(handle)
            continue
        occs = occurrences_by_object.get(str(source.get("source_id") or ""), ())
        if dxf in {"TEXT", "MTEXT", "ATTRIB"}:
            value = str(source.get("text") or source.get("text_value") or "").strip()
            if not value:
                continue
            if not (
                value in locked
                or is_title_field_text(value)
                or is_paper_size_text(value)
                or is_sheet_mark_text(value)
            ):
                continue
            if not occs:
                found.add(handle)
                continue
            for occurrence in occs:
                box = bbox(occurrence.get("bbox"))
                if box is None:
                    continue
                center = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
                if not center_in_any_box(center, sheet_boxes):
                    found.add(handle)
                    title_boxes.append(box)
                    break
            continue
    for source in objects:
        dxf = str(source.get("dxf") or "")
        handle = normalize_handle(str(source.get("handle") or ""))
        if not handle or handle in found:
            continue
        occs = occurrences_by_object.get(str(source.get("source_id") or ""), ())
        if dxf in {"TEXT", "MTEXT", "ATTRIB"}:
            for occurrence in occs:
                box = bbox(occurrence.get("bbox"))
                if box is None:
                    continue
                center = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
                if center_in_any_box(center, sheet_boxes):
                    continue
                if any(boxes_overlap(box, other, pad=2000.0) for other in title_boxes):
                    found.add(handle)
                    title_boxes.append(box)
                    break
            continue
        if dxf not in {"LINE", "LWPOLYLINE", "POLYLINE"}:
            continue
        for occurrence in occs:
            box = bbox(occurrence.get("bbox"))
            if box is None:
                continue
            center = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
            if center_in_any_box(center, sheet_boxes):
                continue
            if shares_sheet_edge(box, sheet_boxes) or any(
                boxes_overlap(box, other, pad=2000.0) for other in title_boxes
            ):
                found.add(handle)
                break
    return sorted(found)


def _definition_names(objects: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    names: dict[str, str] = {}
    for item in objects:
        name = item.get("name")
        source_id = item.get("source_id")
        if name and source_id:
            names[str(source_id)] = str(name)
    return names


def _group_record(annotation: Any, *, drawing_number: str, index: int) -> dict[str, Any]:
    mark = annotation.mark if isinstance(annotation.mark, Mapping) else {}
    lines = [dict(item) for item in mark.get("lines") or []]
    if not lines:
        lines = [_line_from_mark(mark)]
    path = annotation.companion_path
    companion = None
    if path is not None:
        companion = {
            "handle": path.handle,
            "layer_leaf": path.layer_leaf,
            "start": list(path.start),
            "end": list(path.end),
            "source_record_id": path.source_record_id,
            "occurrence_id": path.occurrence_id,
            "points": [list(point) for point in path.vertices()],
        }
    return {
        "annotation_id": _annotation_id(drawing_number, lines, index),
        "role": mark.get("role") or "singleton",
        "value": str(mark.get("value") or ""),
        "kind": str(mark.get("kind") or classify_annotation_kind(str(mark.get("value") or ""))),
        "lines": [_text_brief(item) for item in lines],
        "center": list(annotation.text_center),
        "bbox": list(annotation.text_bbox),
        "height": mark.get("line_height") or mark.get("height"),
        "rotation": mark.get("rotation"),
        "layer_name": mark.get("layer_name"),
        "source_record_id": mark.get("source_record_id"),
        "occurrence_id": mark.get("occurrence_id"),
        "cad_object_ref": mark.get("cad_object_ref"),
        "basis": annotation.basis,
        "style": annotation.style,
        "polarity": annotation.polarity,
        "text_end": list(annotation.text_end) if annotation.text_end else None,
        "object_end": list(annotation.object_end) if annotation.object_end else None,
        "companion": companion,
        "host_ref": None,
        "status": "paired" if companion is not None else "unbound",
        "legend_candidate": False,
    }


def _singleton_unpaired(item: Mapping[str, Any], *, drawing_number: str, index: int) -> dict[str, Any]:
    lines = [dict(item)]
    return {
        "annotation_id": _annotation_id(drawing_number, lines, index + 1000),
        "role": "singleton",
        "value": item.get("value"),
        "kind": item.get("kind") or "other",
        "lines": [_text_brief(item)],
        "center": list(item.get("center") or []),
        "bbox": list(item.get("bbox") or []),
        "height": item.get("height"),
        "rotation": item.get("rotation"),
        "layer_name": item.get("layer_name"),
        "source_record_id": item.get("source_record_id"),
        "occurrence_id": item.get("occurrence_id"),
        "cad_object_ref": item.get("cad_object_ref"),
        "basis": "unpaired",
        "style": None,
        "polarity": None,
        "text_end": None,
        "object_end": None,
        "companion": None,
        "host_ref": None,
        "status": "unbound",
        "legend_candidate": False,
    }


def _text_brief(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "value": item.get("value"),
        "raw_value": item.get("raw_value") or item.get("value"),
        "kind": item.get("kind"),
        "center": list(item.get("center") or []),
        "bbox": list(item.get("bbox") or []),
        "source_record_id": item.get("source_record_id"),
        "occurrence_id": item.get("occurrence_id"),
        "layer_name": item.get("layer_name"),
        "height": item.get("height"),
    }


def _furniture_brief(item: Mapping[str, Any]) -> dict[str, Any]:
    """图签家具只留字面，不写 handle，避免公司名/签名被扫成正文 consumed。"""

    brief = _text_brief(item)
    brief.pop("source_record_id", None)
    brief.pop("occurrence_id", None)
    return brief


def _furniture_handles(items: Sequence[Mapping[str, Any]]) -> list[str]:
    found: set[str] = set()
    for item in items:
        handle = normalize_handle(str(item.get("handle") or ""))
        if handle:
            found.add(handle)
        found.update(extract_handles(item.get("source_record_id")))
        found.update(extract_handles(item.get("occurrence_id")))
    return sorted(found)


def _furniture_region_rows(observations: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """coverage 侧车：字段名避开 handle，避免被引用扫描再抬一次。"""

    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for item in observations:
        for handle in item.get("furniture_handles") or ():
            token = str(handle or "").upper()
            if not token or token in seen:
                continue
            seen.add(token)
            rows.append({"region_handle": token, "region_kind": "图签区"})
    return rows


def _line_from_mark(mark: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "value": mark.get("value"),
        "raw_value": mark.get("raw_value") or mark.get("value"),
        "kind": mark.get("kind"),
        "center": mark.get("center"),
        "bbox": mark.get("bbox"),
        "source_record_id": mark.get("source_record_id"),
        "occurrence_id": mark.get("occurrence_id"),
        "layer_name": mark.get("layer_name"),
        "height": mark.get("height"),
    }


def _annotation_id(drawing_number: str, lines: Sequence[Mapping[str, Any]], index: int) -> str:
    tokens = [
        str(item.get("occurrence_id") or item.get("source_record_id") or "")
        for item in lines
    ]
    digest = hashlib.sha1("|".join(tokens).encode("utf-8")).hexdigest()[:12]
    return f"annotation:{drawing_number.lower()}:{digest}:{index}"


def _skip_record(context: Mapping[str, Any], reason: str) -> dict[str, Any]:
    title = sheet_title(context)
    marker = blocked_title_marker(title)
    record = {
        "drawing_number": str(context.get("drawing_number") or ""),
        "reason": reason,
        "view_type": context.get("view_type"),
        "original_title": title or context.get("original_title"),
    }
    if marker:
        record["status"] = "skipped_title"
        record["blocked_marker"] = marker
        record["title_gate"] = list(TITLE_SKIP_MARKERS)
    return record


def _skipped_observation(context: Mapping[str, Any], *, reason: str) -> dict[str, Any]:
    marker = blocked_title_marker(sheet_title(context))
    payload = _empty_observation(
        context,
        method="skipped_title" if marker else reason,
    )
    payload["status"] = "skipped_title" if marker else "skipped"
    payload["reason"] = reason
    if marker:
        payload["blocked_marker"] = marker
        payload["title_gate"] = list(TITLE_SKIP_MARKERS)
        payload["annotations"] = []
    payload["recognition_basis"] = {
        "method": payload["recognition_basis"]["method"],
        "host_binding": "deferred",
        "title_gate": list(TITLE_SKIP_MARKERS),
        "pingfa_parsed": False,
    }
    return payload


def _empty_observation(
    context: Mapping[str, Any],
    *,
    method: str,
    deferred_measure_count: int = 0,
    deferred_axis_token_count: int = 0,
) -> dict[str, Any]:
    return {
        "drawing_number": str(context.get("drawing_number") or ""),
        "view_ref": str(context.get("view_ref") or context.get("view_id") or ""),
        "status": "empty",
        "annotations": [],
        "frame_furniture": [],
        "furniture_handles": [],
        "table_texts": [],
        "note_paragraphs": [],
        "regions": {"tables": [], "notes": []},
        "leader_consensus": {"hook": 0, "straight": 0},
        "paired_count": 0,
        "unpaired_count": 0,
        "furniture_count": 0,
        "table_text_count": 0,
        "note_paragraph_count": 0,
        "deferred_measure_count": deferred_measure_count,
        "deferred_axis_token_count": deferred_axis_token_count,
        "evidence_refs": [],
        "view_bbox": list(context.get("view_bbox") or context.get("bbox") or []),
        "recognition_basis": {
            "method": method,
            "host_binding": "deferred",
            "pure_numeric_excluded": True,
            "axis_tokens_excluded": True,
            "pingfa_parsed": False,
        },
    }


def _inferred_height(height: Any, box: Sequence[float]) -> float:
    try:
        if height is not None and float(height) > 1.0:
            return float(height)
    except (TypeError, ValueError):
        pass
    return min(max(float(box[2]) - float(box[0]), 1.0), max(float(box[3]) - float(box[1]), 1.0))
