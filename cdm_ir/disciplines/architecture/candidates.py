"""建筑专业候选。身份规则在 rules/，CAD-IR 适配器只收集几何+注写。"""

from __future__ import annotations

import json
import hashlib
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.architecture.extractors import (
    compose_fire_marks,
    identify_area_notes,
    identify_door_windows,
    identify_opening_symbols,
    identify_schedule_rows,
    identify_schedule_text_rows,
    identify_wall_leaves,
    is_area_note,
    is_seating_door_window_mark,
    is_type_mark,
    resolve_wall_leaves,
)
from cdm_ir.disciplines.architecture.rules import identify_index_bubbles
from cdm_ir.disciplines.common.cad_ir_view import (
    iter_views,
    leaders_from_texts,
    marked_ray_swing_seats,
    parallel_pairs,
    parse_scale,
    quarter_swings_from_rays,
    try_load_bundle,
    view_arcs,
    view_bulge_arcs,
    view_circles,
    view_paths,
    view_texts,
    window_leaves_in_bands,
    opening_is_circle_diameter,
)
from cdm_ir.disciplines.common.records import wrap_identity_records
from cdm_ir.disciplines.common.physical_evidence import (
    build_leader_text_index,
    leaders_for_text,
    physical_segment_key,
)
from cdm_ir.documents.channels import title_primary_for_view
from cdm_ir.source.units import (
    millimeters_to_native,
    normalise_unit_context,
)
from cdm_ir.spatial.axis_geometry import apply_matrix
from cdm_ir.spatial.dimension_native import corroborated_interval

PLAN_VIEWS = {"architecture_plan", "drawing_view"}
_LEGACY_MM_UNITS = {
    "name": "millimeter",
    "status": "declared",
    "scale_to_meters": 0.001,
    "basis": "legacy_direct_collector_contract",
}
_PLAN_TITLE_EXCLUDE = (
    "专篇",
    "做法",
    "详图",
    "目录",
    "说明",
    "立面",
    "剖面",
    "表",
    # 总图与屋顶图的投影对象不同，不是楼层剖切面的单体墙/门窗。
    "总平面",
    "总图",
    "场地",
    "屋顶",
    "屋面",
    # 室内设计类平面表达完成面、铺装或家具，不发布建筑墙/门窗身份。
    "吊顶",
    "天花",
    "天棚",
    "家具",
    "布置",
    "地面平面",
    "铺装",
    "装修",
    "装饰",
)

_PREEXTRACTED_SCOPE_FIELDS = (
    ("building_ref", "building_id"),
    ("sheet_ref", "sheet_id", "source_sheet_ref"),
    ("view_ref", "view_id", "source_view_ref"),
    (
        "coordinate_frame_ref",
        "source_coordinate_frame_ref",
        "frame_ref",
    ),
    (
        "level_ref",
        "level_id",
        "storey_ref",
        "storey_id",
        "storey_scope_ref",
    ),
)


def collect_candidates(**payload: Any) -> list[dict[str, Any]]:
    """有编号且图形是洞口/墙身才收。没有证据不补造，返回空表。"""

    marks = list(payload.get("marks") or ())
    openings = list(payload.get("openings") or ())
    leaves = list(payload.get("wall_leaves") or payload.get("leaves") or ())
    coordinate_units = normalise_unit_context(
        payload.get("coordinate_units")
        if "coordinate_units" in payload
        else _LEGACY_MM_UNITS
    )
    if marks or openings or leaves:
        return _from_preextracted(
            marks,
            openings,
            leaves,
            coordinate_units=coordinate_units,
        )

    bundle = try_load_bundle(payload)
    if bundle is None:
        return []
    revision_key = str(payload.get("revision_key") or "unknown")
    from cdm_ir.evidence.compat import try_open_presenter, try_sheet

    presenter = try_open_presenter(payload.get("project_root") or payload.get("destination"))
    dimensions_by_view = _load_dimension_observations(
        payload.get("dimension_extraction_dir")
    )
    named_axes_by_view = _load_named_axis_observations(
        payload.get("axis_extraction_dir")
    )
    table_lattices_by_sheet = _load_table_lattice_observations(
        payload.get("table_extraction_dir")
    )
    annotation_marks_by_view, annotation_package_loaded = _load_annotation_mark_observations(
        payload.get("annotation_extraction_dir")
    )
    found: list[dict[str, Any]] = []
    plan_views: list[tuple[Mapping[str, Any], Mapping[str, Any]]] = []
    schedule_marks: list[str] = []
    for context, observation in iter_views(payload):
        if observation is None:
            continue
        if _is_architecture_plan_view(context):
            plan_views.append((context, observation))
            continue
        if _is_architecture_drawing(context) or _is_architecture_notes_page(context):
            hits = _collect_sheet_notes(
                bundle,
                context,
                revision_key,
                dimensions=dimensions_by_view.get(
                    str(context.get("view_id") or ""), ()
                ),
                presenter_sheet=try_sheet(presenter, context.get("drawing_number")),
            )
        else:
            continue
        for hit in hits:
            mark = hit.get("mark")
            if hit.get("kind") == "schedule_row" and mark:
                schedule_marks.append(str(mark))
        if not hits:
            continue
        found.extend(
            wrap_identity_records(
                hits,
                discipline="architecture",
                observation=observation,
                context=context,
                revision_key=revision_key,
            )
        )
    for context, observation in plan_views:
        hits = _collect_plan_hits(
            bundle,
            context,
            revision_key,
            named_axes=_named_axes_for_context(named_axes_by_view, context),
            table_lattices=_table_lattices_for_context(
                table_lattices_by_sheet, context
            ),
            coordinate_units=coordinate_units,
            annotation_marks=_annotation_marks_for_context(
                annotation_marks_by_view,
                context,
                loaded_package=annotation_package_loaded,
            ),
            schedule_marks=schedule_marks,
            presenter_sheet=try_sheet(presenter, context.get("drawing_number")),
        )
        if not hits:
            continue
        found.extend(
            wrap_identity_records(
                hits,
                discipline="architecture",
                observation=observation,
                context=context,
                revision_key=revision_key,
            )
        )
    extra = _collect_unframed_area_notes(bundle, payload, revision_key, found)
    found.extend(extra)
    extra_bubbles = _collect_unframed_index_bubbles(
        bundle, payload, revision_key, found, presenter=presenter
    )
    found.extend(extra_bubbles)
    return found


def _is_architecture_plan_view(context: Mapping[str, Any]) -> bool:
    """只在楼层剖切平面收墙和门窗；总图、屋顶、装修等另走各自图种。"""

    view_type = str(context.get("view_type") or "drawing_view")
    if view_type not in PLAN_VIEWS:
        return False
    title = title_primary_for_view(
        str(context.get("normalized_title") or context.get("original_title") or "")
    )
    if "平面图" not in title:
        return False
    if any(token in title for token in _PLAN_TITLE_EXCLUDE):
        return False
    if any(
        token in title
        for token in (
            "结构",
            "照明",
            "动力",
            "弱电",
            "防雷",
            "通风",
            "空调",
            "给水",
            "排水",
            "消防",
            "喷淋",
        )
    ):
        return False
    return True


def _is_architecture_drawing(context: Mapping[str, Any]) -> bool:
    """面积注写和索引圈可在平面、立面、详图。专篇目录走说明页。"""

    title = str(context.get("normalized_title") or context.get("original_title") or "")
    if any(token in title for token in ("专篇", "目录", "说明")):
        return False
    if any(
        token in title
        for token in (
            "结构",
            "照明",
            "动力",
            "弱电",
            "防雷",
            "通风",
            "空调",
            "给水",
            "排水",
            "消防",
            "喷淋",
        )
    ):
        return False
    return True


def _is_architecture_notes_page(context: Mapping[str, Any]) -> bool:
    """目录/说明/专篇只收面积注和索引圈，不跑平面门窗。"""

    title = str(context.get("normalized_title") or context.get("original_title") or "")
    return any(token in title for token in ("专篇", "目录", "说明"))


def _collect_plan_hits(
    bundle: Any,
    context: Mapping[str, Any],
    revision_key: str,
    *,
    named_axes: Sequence[Mapping[str, Any]] = (),
    table_lattices: Sequence[Mapping[str, Any]] = (),
    coordinate_units: Mapping[str, Any] = _LEGACY_MM_UNITS,
    annotation_marks: Sequence[Mapping[str, Any]] | None = None,
    schedule_marks: Sequence[str] = (),
    presenter_sheet: Any = None,
) -> list[dict[str, Any]]:
    view_marks, view_openings, view_leaves, texts, paths, circles = _extract_view(
        bundle,
        context,
        revision_key,
        coordinate_units=coordinate_units,
        presenter_sheet=presenter_sheet,
    )
    hits: list[dict[str, Any]] = []
    units = normalise_unit_context(coordinate_units)
    unit_scale = units.get("scale_to_meters")
    native_millimeter_coordinates = (
        isinstance(unit_scale, (int, float))
        and math.isclose(float(unit_scale), 0.001, rel_tol=0.0, abs_tol=1e-15)
    )
    if unit_scale is None or not native_millimeter_coordinates:
        hits.append(
            _architecture_unit_gate_record(
                context,
                units,
                wall_enabled=unit_scale is not None,
                opening_enabled=False,
            )
        )
    identified: list[Any] = []
    index_bubbles = identify_index_bubbles(
        circles,
        texts,
        scale=parse_scale(context.get("scale")),
        leaders=leaders_from_texts(
            [item for item in texts if 0 < len(str(item.get("value") or "").strip()) <= 6],
            paths,
        )
        if texts
        else (),
    )
    view_marks = _plan_door_window_marks(view_marks, annotation_marks)
    if view_marks and view_openings:
        identified = identify_door_windows(
            view_marks,
            view_openings,
            index_bubbles=index_bubbles,
            schedule_marks=schedule_marks,
        )
        hits.extend(item.as_record() for item in identified)
    if view_leaves:
        raw_walls = identify_wall_leaves(view_leaves)
        view_ref = str(context.get("view_id") or "").strip() or None
        frame_ref = str(context.get("coordinate_frame_ref") or "").strip() or None
        # 墙消歧只吃已通过图面语法校验的开启几何。切线旁证不带
        # 门窗编号或编号文字中心。已入座门只把铰点交给墙叶：扇线共面
        # 不得否决骑轴共识厚带；无号摆不认门。
        resolved_opening_geometries: list[dict[str, Any]] = []
        for symbol in identify_opening_symbols(view_openings):
            geometry = symbol.as_record().get("opening_geometry")
            if not isinstance(geometry, Mapping):
                continue
            resolved_opening_geometries.append(
                {
                    **dict(geometry),
                    "geometry_status": "resolved",
                    "view_ref": view_ref,
                    "coordinate_frame_ref": frame_ref,
                }
            )
        wall_resolution = resolve_wall_leaves(
            raw_walls,
            scope_id=str(
                context.get("view_id")
                or context.get("sheet_id")
                or context.get("drawing_number")
                or "local"
            ),
            named_axes=named_axes,
            table_lattices=table_lattices,
            opening_geometries=resolved_opening_geometries,
            seated_door_geometries=_seated_door_geometries(
                identified, view_ref=view_ref, frame_ref=frame_ref
            ),
            view_ref=view_ref,
            coordinate_frame_ref=frame_ref,
        )
        hits.extend(item.as_record() for item in wall_resolution.decisions)
    used = [item.opening for item in identified]
    hits.extend(
        item.as_record()
        for item in identify_opening_symbols(view_openings, used=used)
        if item.as_record().get("source_record_id")
    )
    hits.extend(_sheet_note_records(texts, paths, circles, context))
    return hits


def _seated_door_geometries(
    identified: Sequence[Any],
    *,
    view_ref: str | None,
    frame_ref: str | None,
) -> list[dict[str, Any]]:
    """已入座门的开启几何。只传铰点，不把编号字符串交给墙消歧。"""

    found: list[dict[str, Any]] = []
    for item in identified:
        kind = str(getattr(item, "kind", "") or "")
        if kind != "door":
            continue
        record = item.as_record() if hasattr(item, "as_record") else item
        if not isinstance(record, Mapping):
            continue
        geometry = record.get("opening_geometry")
        if not isinstance(geometry, Mapping):
            continue
        found.append(
            {
                **dict(geometry),
                "geometry_status": "resolved",
                "view_ref": view_ref,
                "coordinate_frame_ref": frame_ref,
            }
        )
    return found


def _collect_sheet_notes(
    bundle: Any,
    context: Mapping[str, Any],
    revision_key: str,
    *,
    dimensions: Sequence[Mapping[str, Any]] = (),
    presenter_sheet: Any = None,
) -> list[dict[str, Any]]:
    texts = view_texts(
        bundle, context, revision_key=revision_key, presenter_sheet=presenter_sheet
    )
    _enrich_text_hosts(bundle, texts)
    paths = view_paths(
        bundle,
        context,
        revision_key=revision_key,
        include_arcs=False,
        presenter_sheet=presenter_sheet,
    )
    circles = view_circles(
        bundle, context, revision_key=revision_key, presenter_sheet=presenter_sheet
    )
    aligned_dimensions: list[dict[str, Any]] = []
    if _is_door_window_schedule(context):
        aligned_dimensions = _normalise_dimension_observations(dimensions)
        if not aligned_dimensions:
            aligned_dimensions = _view_aligned_dimensions(bundle, context, revision_key)
    return _sheet_note_records(texts, paths, circles, context, aligned_dimensions)


def _sheet_note_records(
    texts: list[dict[str, Any]],
    paths: list[Any],
    circles: list[dict[str, Any]],
    context: Mapping[str, Any],
    dimensions: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    area_texts = [item for item in texts if is_area_note(item.get("value"))]
    leaders = leaders_from_texts(area_texts, paths) if area_texts else []
    hits = [item.as_record() for item in identify_area_notes(texts, leaders)]
    short_texts = [
        item for item in texts if 0 < len(str(item.get("value") or "").strip()) <= 6
    ]
    index_leaders = leaders_from_texts(short_texts, paths) if short_texts else []
    hits.extend(
        item.as_record()
        for item in identify_index_bubbles(
            circles,
            texts,
            scale=parse_scale(context.get("scale")),
            leaders=index_leaders,
        )
    )
    if _is_door_window_schedule(context):
        fire_leaders = leaders_from_texts(texts, paths)
        table_texts = [*texts, *compose_fire_marks(texts, fire_leaders)]
        table_rows = identify_schedule_text_rows(
            table_texts,
            scale=context.get("scale"),
        )
        schedule_marks = [row.as_mark() for row in table_rows]
        schedule_fields = [field for row in table_rows for field in row.extras]
        hits.extend(
            item.as_record()
            for item in identify_schedule_rows(
                schedule_marks,
                [*schedule_fields, *dimensions],
            )
        )
    return hits


def _is_door_window_schedule(context: Mapping[str, Any]) -> bool:
    title = str(context.get("normalized_title") or context.get("original_title") or "")
    return "门窗表" in title or "门窗详图" in title


def _view_aligned_dimensions(
    bundle: Any,
    context: Mapping[str, Any],
    revision_key: str,
) -> list[dict[str, Any]]:
    """门窗表页上的对齐尺寸。只收集，不绑平面洞口。"""

    view_box = context.get("bbox")
    if (
        not isinstance(view_box, Sequence)
        or isinstance(view_box, (str, bytes))
        or len(view_box) < 4
    ):
        return []
    try:
        outer = (
            float(view_box[0]),
            float(view_box[1]),
            float(view_box[2]),
            float(view_box[3]),
        )
    except (TypeError, ValueError):
        return []
    found: list[dict[str, Any]] = []
    for source in getattr(bundle, "objects", ()):
        if source.get("dxf") != "DIMENSION_ALIGNED":
            continue
        geometry = getattr(bundle, "geometries", {}).get(
            str(source.get("geometry_ref") or ""), {}
        )
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        measurement = _positive_number(
            data.get("act_measurement")
            if data.get("act_measurement") is not None
            else data.get("measurement")
        )
        first = _dimension_point(data.get("xline1_pt"))
        second = _dimension_point(data.get("xline2_pt"))
        if measurement is None or first is None or second is None:
            continue
        for occurrence in getattr(bundle, "occurrences_by_object", {}).get(
            str(source.get("source_id") or ""), ()
        ):
            box = occurrence.get("bbox")
            if (
                not isinstance(box, Sequence)
                or isinstance(box, (str, bytes))
                or len(box) < 4
            ):
                continue
            try:
                world = (
                    float(box[0]),
                    float(box[1]),
                    float(box[2]),
                    float(box[3]),
                )
            except (TypeError, ValueError):
                continue
            center = ((world[0] + world[2]) / 2.0, (world[1] + world[3]) / 2.0)
            if not (
                outer[0] <= center[0] <= outer[2] and outer[1] <= center[1] <= outer[3]
            ):
                continue
            matrix = getattr(bundle, "transforms", {}).get(
                str(occurrence.get("transform_ref") or "")
            )
            world_first = apply_matrix(first, matrix)
            world_second = apply_matrix(second, matrix)
            interval = corroborated_interval(
                (world_first[0], world_first[1]),
                (world_second[0], world_second[1]),
                measurement,
            )
            if interval is None:
                continue
            start, end, length, axis = interval
            text_point = _dimension_point(data.get("text_midpt"))
            if text_point is not None:
                world_text = apply_matrix(text_point, matrix)
                center = (world_text[0], world_text[1])
            handle = str(source.get("handle") or "")
            source_ref = f"source-record:libredwg:{revision_key}:{handle}"
            occurrence_ref = f"occurrence:{occurrence.get('occurrence_path') or ''}"
            found.append(
                {
                    "bbox": world,
                    "center": center,
                    "center_local": center,
                    "start": list(start),
                    "end": list(end),
                    "act_measurement": _clean_dimension_value(length),
                    "measurement": _clean_dimension_value(length),
                    "value": _clean_dimension_value(length),
                    "axis": axis,
                    "orientation": axis,
                    "method": "native_aligned_dimension_geometry",
                    "handle": handle,
                    "source_record_id": source_ref,
                    "occurrence_id": occurrence_ref,
                    "evidence_refs": [source_ref, occurrence_ref],
                }
            )
    return found


def _load_dimension_observations(
    root: Any,
) -> dict[str, list[dict[str, Any]]]:
    """读取尺寸提取器的页级结果；没有产物时由原生对齐尺寸兜底。"""

    if root is None:
        return {}
    path = Path(root).expanduser() / "observations.jsonl"
    if not path.is_file():
        return {}
    result: dict[str, list[dict[str, Any]]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        view_ref = str(record.get("view_ref") or "")
        dimensions = record.get("dimensions")
        if (
            not view_ref
            or not isinstance(dimensions, Sequence)
            or isinstance(dimensions, (str, bytes))
        ):
            continue
        result[view_ref] = [
            dict(item) for item in dimensions if isinstance(item, Mapping)
        ]
    return result


def _load_annotation_mark_observations(
    root: Any,
) -> tuple[dict[str, list[dict[str, Any]]], bool]:
    """读取文字标注包里的门窗编号。文件在才算加载，缺页是空表不是回退 CAD 字。"""

    if root is None:
        return {}, False
    path = Path(root).expanduser() / "observations.jsonl"
    if not path.is_file():
        return {}, False
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}, False
    by_view: dict[str, list[dict[str, Any]]] = {}
    by_drawing: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        view_ref = str(record.get("view_ref") or "").strip()
        drawing = str(record.get("drawing_number") or "").strip()
        annotations = record.get("annotations")
        if not isinstance(annotations, Sequence) or isinstance(annotations, (str, bytes)):
            continue
        marks = [
            dict(item)
            for item in annotations
            if isinstance(item, Mapping) and is_seating_door_window_mark(item)
        ]
        if view_ref:
            by_view.setdefault(view_ref, []).extend(marks)
        if drawing:
            by_drawing.setdefault(drawing, []).extend(marks)
    by_view.update({f"drawing:{key}": value for key, value in by_drawing.items()})
    return by_view, True


def _annotation_marks_for_context(
    loaded: Mapping[str, list[dict[str, Any]]],
    context: Mapping[str, Any],
    *,
    loaded_package: bool = False,
) -> list[dict[str, Any]] | None:
    if not loaded_package:
        return None
    view_ref = str(context.get("view_id") or context.get("view_ref") or "").strip()
    drawing = str(context.get("drawing_number") or "").strip()
    if view_ref and view_ref in loaded:
        return list(loaded[view_ref])
    drawing_key = f"drawing:{drawing}" if drawing else ""
    if drawing_key and drawing_key in loaded:
        return list(loaded[drawing_key])
    return []


def _plan_door_window_marks(
    cad_marks: Sequence[Mapping[str, Any]],
    annotation_marks: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """标注包在时只用门窗词表记录+拼好的防火号。禁止把索引圈字当编号。

    awaiting_opening_symbol 仍是号源：等开启符号入座，不是废弃。
    无非尺寸指示路径时用编号自身位置，禁止把 CAD 唯一引线叠回去。
    """

    fire = [dict(item) for item in cad_marks if item.get("composed")]
    if annotation_marks is None:
        return [dict(item) for item in cad_marks]
    converted = [
        mark
        for mark in (
            _annotation_as_mark(item)
            for item in annotation_marks
            if is_seating_door_window_mark(item)
        )
        if mark is not None
    ]
    return converted + fire


def _annotation_as_mark(item: Mapping[str, Any]) -> dict[str, Any] | None:
    value = str(item.get("value") or "").strip()
    if not value:
        return None
    center = item.get("center") or item.get("center_local")
    mark: dict[str, Any] = {
        "value": value,
        "center": center,
        "center_local": item.get("center_local") or center,
        "bbox": item.get("bbox"),
        "source_record_id": item.get("source_record_id"),
        "occurrence_id": item.get("occurrence_id"),
        "cad_object_ref": item.get("cad_object_ref"),
        "evidence_refs": [
            ref
            for ref in (item.get("source_record_id"), item.get("occurrence_id"))
            if ref
        ],
    }
    object_end = item.get("object_end")
    if (
        isinstance(object_end, Sequence)
        and not isinstance(object_end, (str, bytes))
        and len(object_end) >= 2
        and not _dimension_companion(item)
    ):
        mark["object_end"] = (float(object_end[0]), float(object_end[1]))
    return mark


def _dimension_companion(item: Mapping[str, Any]) -> bool:
    """尺寸引出线一端是尺寸界，不是门窗指示路径的对象端。"""

    companion = item.get("companion")
    if not isinstance(companion, Mapping):
        return False
    leaf = str(companion.get("layer_leaf") or companion.get("layer_name") or "")
    leaf = leaf.rsplit("$", 1)[-1]
    return "DIM" in leaf.upper()


def _load_named_axis_observations(
    root: Any,
) -> dict[str, list[dict[str, Any]]]:
    """读取轴提取器的具名线段，并以真实 view_ref 隔离坐标作用域。"""

    if root is None:
        return {}
    path = Path(root).expanduser() / "observations.jsonl"
    if not path.is_file():
        return {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    result: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        view_ref = str(record.get("view_ref") or "").strip()
        if not view_ref:
            continue
        axes: list[dict[str, Any]] = []
        for family in ("numeric", "letter"):
            members = record.get(f"{family}_axes")
            labels = record.get(f"{family}_labels")
            states = record.get(f"{family}_label_states")
            if not isinstance(members, Sequence) or isinstance(members, (str, bytes)):
                continue
            if not isinstance(labels, Sequence) or isinstance(labels, (str, bytes)):
                labels = ()
            if not isinstance(states, Sequence) or isinstance(states, (str, bytes)):
                states = ()
            for index, member in enumerate(members):
                if not isinstance(member, Mapping):
                    continue
                label = str(labels[index] or "").strip() if index < len(labels) else ""
                state = str(states[index] or "").strip() if index < len(states) else ""
                start = _dimension_point(member.get("start"))
                end = _dimension_point(member.get("end"))
                if not label or not state or start is None or end is None:
                    continue
                geometry_ref = (
                    member.get("geometry_ref")
                    if isinstance(member.get("geometry_ref"), Mapping)
                    else {}
                )
                source_refs = [
                    str(ref)
                    for ref in (
                        geometry_ref.get("source_record_id"),
                        geometry_ref.get("occurrence_id"),
                    )
                    if str(ref or "").strip()
                ]
                identity = {
                    "view_ref": view_ref,
                    "family": family,
                    "label": label,
                    "label_state": state,
                    "source_entity_refs": source_refs,
                    "start": [round(value, 6) for value in start],
                    "end": [round(value, 6) for value in end],
                }
                digest = hashlib.sha256(
                    json.dumps(
                        identity,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    ).encode("utf-8")
                ).hexdigest()[:24]
                axes.append(
                    {
                        **identity,
                        "axis_ref": "named-axis-evidence:" + digest,
                        "drawing_number": record.get("drawing_number"),
                    }
                )
        result[view_ref] = sorted(
            axes,
            key=lambda item: (
                str(item.get("family") or ""),
                str(item.get("label") or ""),
                str(item.get("axis_ref") or ""),
            ),
        )
    return result


def _named_axes_for_context(
    axes_by_view: Mapping[str, Sequence[Mapping[str, Any]]],
    context: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """只把同 view 的轴证据写入当前建筑候选，并钉住同一坐标框架。"""

    view_ref = str(context.get("view_id") or "").strip()
    if not view_ref:
        return []
    frame_ref = str(context.get("coordinate_frame_ref") or "").strip() or None
    return [
        {
            **dict(item),
            "view_ref": view_ref,
            "coordinate_frame_ref": frame_ref,
        }
        for item in axes_by_view.get(view_ref, ())
        if str(item.get("view_ref") or "") == view_ref
    ]


def _load_table_lattice_observations(
    root: Any,
) -> dict[str, list[dict[str, Any]]]:
    """读取表格提取器的格子表，按图号与 sheet 隔离。"""

    if root is None:
        return {}
    path = Path(root).expanduser() / "observations.jsonl"
    if not path.is_file():
        return {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    result: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if str(record.get("status") or "") != "ok":
            continue
        lattices: list[dict[str, Any]] = []
        for table in record.get("tables") or ():
            if not isinstance(table, Mapping):
                continue
            kind = str(table.get("kind") or "table")
            if kind == "notes":
                continue
            box = table.get("bbox_world") or table.get("bbox")
            strokes = [
                str(handle)
                for handle in table.get("strokes") or ()
                if str(handle or "").strip()
            ]
            if not box and not strokes:
                continue
            lattices.append(
                {
                    "kind": kind,
                    "bbox": list(box) if isinstance(box, Sequence) else box,
                    "strokes": strokes,
                    "drawing_number": record.get("drawing_number"),
                    "sheet_id": record.get("sheet_id"),
                }
            )
        if not lattices:
            continue
        for key in (
            str(record.get("sheet_id") or "").strip(),
            str(record.get("drawing_number") or "").strip(),
        ):
            if key:
                result.setdefault(key, []).extend(lattices)
    return result


def _table_lattices_for_context(
    tables_by_key: Mapping[str, Sequence[Mapping[str, Any]]],
    context: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """只把本页已证成的格子表交给墙消歧。"""

    keys = [
        str(context.get("sheet_id") or "").strip(),
        str(context.get("drawing_number") or "").strip(),
    ]
    found: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for key in keys:
        if not key:
            continue
        for item in tables_by_key.get(key, ()):
            identity = (
                tuple(item.get("strokes") or ()),
                tuple(item.get("bbox") or ()),
                str(item.get("kind") or ""),
            )
            if identity in seen:
                continue
            seen.add(identity)
            found.append(dict(item))
    return found


def _normalise_dimension_observations(
    dimensions: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """把通用尺寸观察适配成门窗表行规则需要的显式事实。"""

    result: list[dict[str, Any]] = []
    for item in dimensions:
        value = _positive_number(
            item.get("value")
            if item.get("value") is not None
            else item.get("measurement")
        )
        start = _dimension_point(item.get("start"))
        end = _dimension_point(item.get("end"))
        if value is None or start is None or end is None:
            continue
        axis = str(item.get("orientation") or item.get("axis") or "").lower()
        if axis not in {"h", "v"}:
            axis = "h" if abs(end[0] - start[0]) >= abs(end[1] - start[1]) else "v"
        center = (
            _dimension_point(item.get("text_center"))
            or _dimension_point(item.get("center"))
            or ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
        )
        bbox = item.get("bbox")
        if (
            not isinstance(bbox, Sequence)
            or isinstance(bbox, (str, bytes))
            or len(bbox) < 4
        ):
            bbox = [center[0], center[1], center[0], center[1]]
        source_ref = str(item.get("source_record_id") or "") or None
        occurrence_ref = str(item.get("occurrence_id") or "") or None
        refs = [
            str(ref)
            for ref in (
                source_ref,
                occurrence_ref,
                *(item.get("evidence_refs") or ()),
            )
            if ref
        ]
        result.append(
            {
                **dict(item),
                "bbox": list(bbox[:4]),
                "center": center,
                "center_local": center,
                "start": list(start),
                "end": list(end),
                "act_measurement": _clean_dimension_value(value),
                "measurement": _clean_dimension_value(value),
                "value": _clean_dimension_value(value),
                "axis": axis,
                "orientation": axis,
                "source_record_id": source_ref,
                "occurrence_id": occurrence_ref,
                "evidence_refs": list(dict.fromkeys(refs)),
            }
        )
    return result


def _dimension_point(value: Any) -> tuple[float, float] | None:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or len(value) < 2
    ):
        return None
    try:
        point = (float(value[0]), float(value[1]))
    except (TypeError, ValueError):
        return None
    return point if all(math.isfinite(number) for number in point) else None


def _positive_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0.0 else None


def _clean_dimension_value(value: float) -> float:
    rounded = round(float(value))
    if abs(float(value) - rounded) <= 0.01:
        return float(rounded)
    return round(float(value), 3)


def _from_preextracted(
    marks: list[Any],
    openings: list[Any],
    leaves: list[Any],
    *,
    coordinate_units: Mapping[str, Any] = _LEGACY_MM_UNITS,
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    resolved_units = normalise_unit_context(coordinate_units)
    if resolved_units.get("scale_to_meters") is None:
        return found
    unit_fields = _unit_fields(resolved_units)
    marks = [_record_with_units(item, unit_fields) for item in marks]
    openings = [_record_with_units(item, unit_fields) for item in openings]
    leaves = [_record_with_units(item, unit_fields) for item in leaves]
    allow_legacy_unscoped = not any(
        _preextracted_has_explicit_scope(record)
        for record in (*marks, *openings, *leaves)
    )
    if marks and openings:
        mark_groups = _group_preextracted_by_scope(
            marks,
            allow_legacy_unscoped=allow_legacy_unscoped,
        )
        opening_groups = _group_preextracted_by_scope(
            openings,
            allow_legacy_unscoped=allow_legacy_unscoped,
        )
        shared_scopes = set(mark_groups).intersection(opening_groups)
        for scope in sorted(shared_scopes, key=_preextracted_scope_sort_key):
            found.extend(
                _record_with_preextracted_scope(item.as_record(), scope)
                for item in identify_door_windows(
                    mark_groups[scope],
                    opening_groups[scope],
                )
            )
    if leaves:
        for scope, scoped_leaves in sorted(
            _group_preextracted_by_scope(
                leaves,
                allow_legacy_unscoped=allow_legacy_unscoped,
            ).items(),
            key=lambda item: _preextracted_scope_sort_key(item[0]),
        ):
            resolution = resolve_wall_leaves(
                identify_wall_leaves(scoped_leaves),
                scope_id=_preextracted_scope_id(scope),
                view_ref=scope[2],
                coordinate_frame_ref=scope[3],
            )
            found.extend(
                _record_with_preextracted_scope(item.as_record(), scope)
                for item in resolution.decisions
            )
    return found


def _group_preextracted_by_scope(
    records: Sequence[Any],
    *,
    allow_legacy_unscoped: bool,
) -> dict[tuple[str | None, ...], list[Mapping[str, Any]]]:
    grouped: dict[tuple[str | None, ...], list[Mapping[str, Any]]] = {}
    for record in records:
        if not isinstance(record, Mapping):
            continue
        scope = _preextracted_scope(record)
        if scope is None:
            # 单条记录内部已有相互冲突的作用域，不得选一个猜测。
            continue
        if not allow_legacy_unscoped and not any(scope):
            continue
        grouped.setdefault(scope, []).append(record)
    return grouped


def _preextracted_scope(
    record: Mapping[str, Any],
) -> tuple[str | None, ...] | None:
    sources = _preextracted_scope_sources(record)

    scope: list[str | None] = []
    for aliases in _PREEXTRACTED_SCOPE_FIELDS:
        values = {
            text
            for source in sources
            for alias in aliases
            if (text := str(source.get(alias) or "").strip())
        }
        if len(values) > 1:
            return None
        scope.append(next(iter(values), None))
    return tuple(scope)


def _preextracted_has_explicit_scope(record: Any) -> bool:
    if not isinstance(record, Mapping):
        return False
    return any(
        str(source.get(alias) or "").strip()
        for source in _preextracted_scope_sources(record)
        for aliases in _PREEXTRACTED_SCOPE_FIELDS
        for alias in aliases
    )


def _preextracted_scope_sources(
    record: Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    sources: list[Mapping[str, Any]] = []
    pending: list[Mapping[str, Any]] = [record]
    seen: set[int] = set()
    while pending:
        source = pending.pop(0)
        if id(source) in seen:
            continue
        seen.add(id(source))
        sources.append(source)
        for key in (
            "scope",
            "document_context",
            "context",
            "level_scope",
            "identity",
            "opening_geometry",
        ):
            nested = source.get(key)
            if isinstance(nested, Mapping):
                pending.append(nested)
    return sources


def _record_with_preextracted_scope(
    record: Mapping[str, Any],
    scope: tuple[str | None, ...],
) -> dict[str, Any]:
    result = dict(record)
    for key, value in zip(
        (
            "building_ref",
            "sheet_ref",
            "view_ref",
            "coordinate_frame_ref",
            "level_ref",
        ),
        scope,
        strict=True,
    ):
        if value is not None:
            result[key] = value
    return result


def _preextracted_scope_sort_key(scope: tuple[str | None, ...]) -> tuple[str, ...]:
    return tuple(value or "" for value in scope)


def _preextracted_scope_id(scope: tuple[str | None, ...]) -> str:
    encoded = json.dumps(
        scope,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return "preextracted-scope:" + hashlib.sha256(encoded).hexdigest()[:24]


def _extract_view(
    bundle: Any,
    context: Mapping[str, Any],
    revision_key: str,
    *,
    coordinate_units: Mapping[str, Any] = _LEGACY_MM_UNITS,
    presenter_sheet: Any = None,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[Any],
    list[dict[str, Any]],
]:
    # 门窗弧/墙带走 CAD-IR 实例。Presenter INSERT 视口会把嵌套门弧收成
    # 非 1/4 弧，opening_kind 全否。索引圈半径家族仍用 Presenter 圆。
    geometry_sheet = None
    texts = view_texts(
        bundle, context, revision_key=revision_key, presenter_sheet=geometry_sheet
    )
    _enrich_text_hosts(bundle, texts)
    paths = view_paths(
        bundle,
        context,
        revision_key=revision_key,
        include_arcs=False,
        presenter_sheet=geometry_sheet,
    )
    fire_leaders = leaders_from_texts(texts, paths)
    marks = [item for item in texts if is_type_mark(item.get("value"))]
    marks.extend(compose_fire_marks(texts, fire_leaders))
    _attach_leader_object_ends(marks, leaders_from_texts(marks, paths))
    units = normalise_unit_context(coordinate_units)
    native_per_mm = millimeters_to_native(1.0, units)
    if native_per_mm is None:
        circles = view_circles(
            bundle, context, revision_key=revision_key, presenter_sheet=presenter_sheet
        )
        return marks, [], [], texts, paths, circles
    openings: list[dict[str, Any]] = []
    native_millimeter_coordinates = math.isclose(
        float(units["scale_to_meters"]),
        0.001,
        rel_tol=0.0,
        abs_tol=1e-15,
    )
    if native_millimeter_coordinates:
        arcs = view_arcs(
            bundle, context, revision_key=revision_key, presenter_sheet=geometry_sheet
        )
        arcs.extend(
            view_bulge_arcs(
                bundle, context, revision_key=revision_key, presenter_sheet=geometry_sheet
            )
        )
        openings.extend(arcs)
        scale = parse_scale(context.get("scale"))
        swings = quarter_swings_from_rays(
            paths,
            scale=scale,
            arcs=arcs,
        )
        swings.extend(marked_ray_swing_seats(paths, scale=scale, exclude=swings))
        _attach_swing_sources(swings, paths)
        openings.extend(swings)
    pairs = parallel_pairs(
        paths,
        min_gap=80.0 * native_per_mm,
        max_gap=600.0 * native_per_mm,
        min_length=400.0 * native_per_mm,
    )
    if native_millimeter_coordinates:
        openings.extend(
            window_leaves_in_bands(
                paths,
                pairs,
                min_length=400.0 * native_per_mm,
                max_length=6000.0 * native_per_mm,
                band_margin=20.0 * native_per_mm,
            )
        )
    bubble_circles = view_circles(
        bundle, context, revision_key=revision_key, presenter_sheet=presenter_sheet
    )
    diameter_circles = view_circles(
        bundle, context, revision_key=revision_key, presenter_sheet=None
    )
    openings = [
        item
        for item in openings
        if not opening_is_circle_diameter(item, diameter_circles)
    ]
    unit_fields = _unit_fields(units)
    marks = [_record_with_units(item, unit_fields) for item in marks]
    openings = [_record_with_units(item, unit_fields) for item in openings]
    pairs = [_record_with_units(item, unit_fields) for item in pairs]
    return marks, openings, pairs, texts, paths, bubble_circles


def _unit_fields(units: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "length_unit": units.get("name"),
        "coordinate_unit_status": units.get("status"),
        "unit_scale_to_meters": units.get("scale_to_meters"),
        "unit_conversion_basis": units.get("basis"),
    }


def _record_with_units(
    record: Any,
    unit_fields: Mapping[str, Any],
) -> Any:
    if not isinstance(record, Mapping):
        return record
    return {**dict(record), **dict(unit_fields)}


def _architecture_unit_gate_record(
    context: Mapping[str, Any],
    units: Mapping[str, Any],
    *,
    wall_enabled: bool,
    opening_enabled: bool,
) -> dict[str, Any]:
    box = context.get("bbox")
    center = None
    if (
        isinstance(box, Sequence)
        and not isinstance(box, (str, bytes))
        and len(box) >= 4
    ):
        center = (
            (float(box[0]) + float(box[2])) / 2.0,
            (float(box[1]) + float(box[3])) / 2.0,
        )
    refs = [
        str(item["source_record_id"])
        for item in context.get("source_refs") or ()
        if isinstance(item, Mapping) and item.get("source_record_id")
    ]
    return {
        "kind": "architecture_geometry_unit_gate",
        "basis": "coordinate_unit_capability_gate",
        "center": center,
        "evidence_refs": list(dict.fromkeys(refs)),
        **_unit_fields(units),
        "gate_status": "partially_enabled" if wall_enabled else "blocked",
        "wall_identity_enabled": wall_enabled,
        "opening_identity_enabled": opening_enabled,
        "gate_reason": (
            "non_millimeter_wall_enabled_openings_conservatively_unresolved"
            if wall_enabled and not opening_enabled
            else "coordinate_unit_unresolved_all_geometry_identity_blocked"
        ),
    }


def _attach_leader_object_ends(
    marks: list[dict[str, Any]],
    leaders: list[dict[str, Any]],
) -> None:
    """指示路径只把对象端写回编号。没有唯一路径就不绑。"""

    by_text = build_leader_text_index(leaders)
    for mark in marks:
        hits = leaders_for_text(mark, by_text)
        if len(hits) != 1:
            continue
        object_end = hits[0].get("object_end")
        if not isinstance(object_end, (list, tuple)) or len(object_end) < 2:
            continue
        mark["object_end"] = (float(object_end[0]), float(object_end[1]))
        refs = list(mark.get("evidence_refs") or [])
        for key in ("source_record_id", "occurrence_id"):
            value = hits[0].get(key)
            if value and value not in refs:
                refs.append(value)
        if refs:
            mark["evidence_refs"] = refs


def _attach_swing_sources(
    swings: list[dict[str, Any]],
    paths: list[Any],
) -> None:
    """两射线摆没有自带引用时，按铰链+扇端对回视图路径。"""

    for swing in swings:
        if swing.get("source_record_id") and swing.get("evidence_refs"):
            continue
        hinge = swing.get("hinge")
        leaf = swing.get("leaf_end")
        open_end = swing.get("swing_end")
        if not _point2(hinge) or not _point2(leaf) or not _point2(open_end):
            continue
        matched_paths: list[Any] = []
        for path in paths:
            start, end = path.start, path.end
            matched = (
                _near(start, hinge) and (_near(end, leaf) or _near(end, open_end))
            ) or (_near(end, hinge) and (_near(start, leaf) or _near(start, open_end)))
            if not matched:
                continue
            matched_paths.append(path)
        member_pairs = sorted(
            (_swing_member_pair(path) for path in matched_paths),
            key=lambda item: (
                str(item.get("source_record_id") or ""),
                str(item.get("occurrence_id") or ""),
                str(item.get("physical_key") or ""),
            ),
        )
        if not member_pairs:
            continue
        primary = member_pairs[0]
        swing.setdefault("source_record_id", primary.get("source_record_id"))
        swing.setdefault("occurrence_id", primary.get("occurrence_id"))
        swing["source_record_ids"] = sorted(
            {
                str(item["source_record_id"])
                for item in member_pairs
                if item.get("source_record_id")
            }
        )
        swing["occurrence_ids"] = sorted(
            {
                str(item["occurrence_id"])
                for item in member_pairs
                if item.get("occurrence_id")
            }
        )
        swing["member_pairs"] = member_pairs
        swing["evidence_refs"] = list(
            dict.fromkeys(
                str(ref)
                for item in member_pairs
                for ref in (
                    item.get("source_record_id"),
                    item.get("occurrence_id"),
                    item.get("cad_object_ref"),
                    item.get("geometry_ref"),
                )
                if ref
            )
        )


def _swing_member_pair(path: Any) -> dict[str, Any]:
    start, end = sorted((path.start, path.end))
    return {
        "physical_key": physical_segment_key(path, kind="door-radial"),
        "source_record_id": path.source_record_id or None,
        "occurrence_id": path.occurrence_id or None,
        "cad_object_ref": path.cad_object_ref,
        "geometry_ref": path.geometry_ref,
        "start": list(start),
        "end": list(end),
    }


def _enrich_text_hosts(bundle: Any, texts: list[dict[str, Any]]) -> None:
    """把共宿主 / ATTRIB 属主写回字，供拆开防火号拼组。整页 xref 会因字数太多被丢掉。"""

    objects = getattr(bundle, "objects_by_ref", {})
    children = getattr(bundle, "children_by_parent", {})
    for text in texts:
        source = objects.get(str(text.get("cad_object_ref") or ""))
        if not isinstance(source, dict):
            continue
        owner_ref = source.get("owner_ref")
        owner = objects.get(str(owner_ref or ""))
        text["owner_ref"] = owner_ref
        text["owner_dxf"] = owner.get("dxf") if isinstance(owner, dict) else None
        occ = str(text.get("occurrence_id") or "")
        path = occ.split(":", 1)[-1]
        if "/" not in path:
            continue
        parent = path.rsplit("/", 1)[0]
        parent_id = f"occurrence:{parent}"
        text["host_occurrence"] = parent_id
        handle = parent.rsplit("/", 1)[-1]
        host = objects.get(f"cad:{handle}")
        text["host_dxf"] = host.get("dxf") if isinstance(host, dict) else None
        kids = children.get(parent_id) or ()
        text["host_text_count"] = sum(
            1
            for kid in kids
            if (objects.get(str(kid.get("object") or "")) or {}).get("dxf")
            in {"TEXT", "MTEXT", "ATTRIB"}
        )


def _collect_unframed_area_notes(
    bundle: Any,
    payload: Mapping[str, Any],
    revision_key: str,
    already: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """补收被视图采集漏掉、但仍能唯一落回真实视图的面积注写。"""

    cited_exact: set[tuple[str, str]] = set()
    for row in already:
        source_ref, occurrence_ref = _physical_source_occurrence(row)
        if source_ref and occurrence_ref:
            cited_exact.add((source_ref, occurrence_ref))
    texts = _bundle_texts(bundle, revision_key)
    notes = []
    for view_texts in _group_texts_by_unique_view(texts, payload):
        for item in identify_area_notes(view_texts):
            record = item.as_record()
            source_ref, occurrence_ref = _physical_source_occurrence(record)
            if (
                source_ref
                and occurrence_ref
                and (source_ref, occurrence_ref) in cited_exact
            ):
                continue
            notes.append(record)
    if not notes:
        return []
    return _wrap_records_in_unique_views(
        notes,
        payload,
        revision_key=revision_key,
    )


def _collect_unframed_index_bubbles(
    bundle: Any,
    payload: Mapping[str, Any],
    revision_key: str,
    already: list[dict[str, Any]],
    presenter: Any = None,
) -> list[dict[str, Any]]:
    """补收视口漏收、但仍能唯一落回真实视图的索引圈。"""

    cited_exact: set[tuple[str, str]] = set()
    cited_legacy_sources: set[str] = set()
    for row in already:
        source_ref, occurrence_ref = _physical_source_occurrence(row)
        if source_ref and occurrence_ref:
            cited_exact.add((source_ref, occurrence_ref))
        elif source_ref:
            cited_legacy_sources.add(source_ref)
    texts = _bundle_texts(bundle, revision_key, presenter=presenter)
    default_scale = _scale_from_payload(payload)
    sheets = _sheet_scale_boxes(payload)
    raw_circles = _bundle_circles(bundle, revision_key, presenter=presenter)
    circles = []
    for item in raw_circles:
        source_ref, occurrence_ref = _physical_source_occurrence(item)
        if (
            source_ref
            and occurrence_ref
            and (source_ref, occurrence_ref) in cited_exact
        ):
            continue
        if (
            source_ref
            and source_ref in cited_legacy_sources
        ):
            continue
        item["paper_scale"] = _scale_for_point(
            item.get("center"), sheets, default_scale
        )
        circles.append(item)
    if not circles:
        return []
    bubbles = [
        item.as_record()
        for item in identify_index_bubbles(circles, texts, scale=default_scale)
    ]
    if not bubbles:
        return []
    return _wrap_records_in_unique_views(
        bubbles,
        payload,
        revision_key=revision_key,
    )


def _wrap_records_in_unique_views(
    records: Sequence[Mapping[str, Any]],
    payload: Mapping[str, Any],
    *,
    revision_key: str,
) -> list[dict[str, Any]]:
    """CandidateGroup 必须有真实页/视图作用域；零或多命中都不发布。"""

    scoped_views = _scoped_views(payload)
    wrapped: list[dict[str, Any]] = []
    for record in records:
        point = record.get("center") or record.get("anchor")
        hits = _unique_view_hits(point, scoped_views)
        if hits is None or len(hits) != 1:
            continue
        context, observation = hits[0]
        rows = wrap_identity_records(
            [record],
            discipline="architecture",
            observation=observation,
            context=context,
            revision_key=revision_key,
        )
        for item in rows:
            item["scope_status"] = "resolved_unique_view_bbox"
            item["recognition_basis"] = {
                **dict(item.get("recognition_basis") or {}),
                "scope": "unique_containing_view_bbox",
            }
        wrapped.extend(rows)
    return wrapped


def _scoped_views(
    payload: Mapping[str, Any],
) -> list[
    tuple[
        Mapping[str, Any],
        Mapping[str, Any],
        tuple[float, float, float, float],
    ]
]:
    scoped_views: list[
        tuple[
            Mapping[str, Any],
            Mapping[str, Any],
            tuple[float, float, float, float],
        ]
    ] = []
    for context, observation in iter_views(payload):
        if observation is None:
            continue
        raw_box = context.get("bbox") or context.get("view_bbox")
        if (
            not isinstance(raw_box, Sequence)
            or isinstance(raw_box, (str, bytes))
            or len(raw_box) < 4
        ):
            continue
        try:
            box = tuple(float(raw_box[index]) for index in range(4))
        except (TypeError, ValueError):
            continue
        scoped_views.append((context, observation, box))  # type: ignore[arg-type]
    return scoped_views


def _unique_view_hits(
    point: Any,
    scoped_views: Sequence[
        tuple[
            Mapping[str, Any],
            Mapping[str, Any],
            tuple[float, float, float, float],
        ]
    ],
) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]] | None:
    if (
        not isinstance(point, Sequence)
        or isinstance(point, (str, bytes))
        or len(point) < 2
    ):
        return None
    try:
        x, y = float(point[0]), float(point[1])
    except (TypeError, ValueError):
        return None
    return [
        (context, observation)
        for context, observation, box in scoped_views
        if box[0] <= x <= box[2] and box[1] <= y <= box[3]
    ]


def _group_texts_by_unique_view(
    texts: Sequence[Mapping[str, Any]],
    payload: Mapping[str, Any],
) -> list[list[Mapping[str, Any]]]:
    """无框补收只吃唯一落入该 view bbox 的文字，禁止全图文字袋列走。"""

    scoped_views = _scoped_views(payload)
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for item in texts:
        hits = _unique_view_hits(
            item.get("center_local") or item.get("center"),
            scoped_views,
        )
        if hits is None or len(hits) != 1:
            continue
        view_ref = str(hits[0][0].get("view_id") or id(hits[0][0]))
        grouped.setdefault(view_ref, []).append(item)
    return list(grouped.values())


def _scale_from_payload(payload: Mapping[str, Any]) -> float | None:
    """只在整批确实只有一个视图时提供全局比例。

    多视图页的圆必须使用其唯一容纳视图的显式比例；不能从无关
    视图借第一个比例，也不默认 1:100。
    """

    contexts = [context for context, _observation in iter_views(payload)]
    if len(contexts) != 1:
        return None
    scale = parse_scale(contexts[0].get("scale"))
    return float(scale) if scale is not None and scale > 0 else None


def _sheet_scale_boxes(
    payload: Mapping[str, Any],
) -> list[tuple[float, tuple[float, float, float, float]]]:
    found: list[tuple[float, tuple[float, float, float, float]]] = []
    for context, _observation in iter_views(payload):
        scale = parse_scale(context.get("scale"))
        box = context.get("bbox")
        if (
            scale is None
            or scale <= 0
            or not isinstance(box, Sequence)
            or isinstance(box, (str, bytes))
            or len(box) < 4
        ):
            continue
        try:
            found.append(
                (
                    float(scale),
                    (float(box[0]), float(box[1]), float(box[2]), float(box[3])),
                )
            )
        except (TypeError, ValueError):
            continue
    return found


def _scale_for_point(
    point: Any,
    sheets: Sequence[tuple[float, tuple[float, float, float, float]]],
    default: float | None,
) -> float | None:
    if (
        not isinstance(point, Sequence)
        or isinstance(point, (str, bytes))
        or len(point) < 2
    ):
        return default
    try:
        x, y = float(point[0]), float(point[1])
    except (TypeError, ValueError):
        return default
    matches = {
        float(scale)
        for scale, box in sheets
        if box[0] <= x <= box[2] and box[1] <= y <= box[3]
    }
    if len(matches) == 1:
        return next(iter(matches))
    return default if not matches else None


def _bundle_circles(
    bundle: Any,
    revision_key: str,
    presenter: Any = None,
) -> list[dict[str, Any]]:
    if presenter is not None:
        from cdm_ir.evidence.compat import circles_from_sheet, sheet_drawings

        result: list[dict[str, Any]] = []
        for drawing in sheet_drawings(presenter):
            result.extend(
                circles_from_sheet(presenter.sheet(drawing), dxf=("CIRCLE",))
            )
        return result
    result: list[dict[str, Any]] = []
    geometries = getattr(bundle, "geometries", {})
    for source in getattr(bundle, "objects", ()):
        if source.get("dxf") != "CIRCLE":
            continue
        geometry = geometries.get(str(source.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        center = data.get("center")
        try:
            radius = float(data.get("radius") or 0.0)
        except (TypeError, ValueError):
            continue
        if radius <= 0 or not isinstance(center, Sequence) or len(center) < 2:
            continue
        for occurrence in getattr(bundle, "occurrences_by_object", {}).get(
            str(source.get("source_id") or ""), ()
        ):
            box = occurrence.get("bbox")
            if not isinstance(box, (list, tuple)) or len(box) < 4:
                continue
            transformed = _occurrence_circle_geometry(
                center,
                radius,
                occurrence,
                getattr(bundle, "transforms", {}),
            )
            if transformed is None:
                continue
            world, world_radius, radius_basis = transformed
            handle = str(source.get("handle") or "")
            result.append(
                {
                    "center": world,
                    "center_local": world,
                    "radius": world_radius,
                    "radius_basis": radius_basis,
                    "bbox": (
                        float(box[0]),
                        float(box[1]),
                        float(box[2]),
                        float(box[3]),
                    ),
                    "handle": handle,
                    "source_record_id": f"source-record:libredwg:{revision_key}:{handle}",
                    "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or ''}",
                    "cad_object_ref": source.get("source_id"),
                }
            )
    return result


def _occurrence_circle_geometry(
    center: Sequence[Any],
    radius: float,
    occurrence: Mapping[str, Any],
    transforms: Mapping[str, Any],
) -> tuple[tuple[float, float], float, str] | None:
    """将定义内圆心/半径一起变换到 occurrence 坐标。

    非等比缩放或剪切后已是椭圆，不再伪装成索引圈。变换缺失时只在
    occurrence 世界 bbox 仍能唯一证明圆形时回退。
    """

    matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
    if _matrix4(matrix):
        try:
            local = [
                float(center[0]),
                float(center[1]),
                float(center[2]) if len(center) > 2 else 0.0,
            ]
        except (TypeError, ValueError):
            return None
        world = apply_matrix(local, matrix)
        along_x = apply_matrix((local[0] + radius, local[1], local[2]), matrix)
        along_y = apply_matrix((local[0], local[1] + radius, local[2]), matrix)
        vector_x = (along_x[0] - world[0], along_x[1] - world[1])
        vector_y = (along_y[0] - world[0], along_y[1] - world[1])
        radius_x = math.hypot(*vector_x)
        radius_y = math.hypot(*vector_y)
        if (
            radius_x <= 0.0
            or radius_y <= 0.0
            or not math.isclose(radius_x, radius_y, rel_tol=1e-6, abs_tol=1e-9)
            or abs(vector_x[0] * vector_y[0] + vector_x[1] * vector_y[1])
            > 1e-6 * radius_x * radius_y
        ):
            return None
        return (
            (world[0], world[1]),
            (radius_x + radius_y) / 2.0,
            "occurrence_uniform_transform",
        )

    box = occurrence.get("bbox")
    if not isinstance(box, Sequence) or isinstance(box, (str, bytes)) or len(box) < 4:
        return None
    try:
        x1, y1, x2, y2 = (float(box[index]) for index in range(4))
    except (TypeError, ValueError):
        return None
    radius_x = abs(x2 - x1) / 2.0
    radius_y = abs(y2 - y1) / 2.0
    if (
        radius_x <= 0.0
        or radius_y <= 0.0
        or not math.isclose(radius_x, radius_y, rel_tol=1e-3, abs_tol=1e-6)
    ):
        return None
    return (
        ((x1 + x2) / 2.0, (y1 + y2) / 2.0),
        (radius_x + radius_y) / 2.0,
        "occurrence_world_bbox",
    )


def _matrix4(value: Any) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and len(value) >= 4
        and all(
            isinstance(row, Sequence)
            and not isinstance(row, (str, bytes))
            and len(row) >= 4
            for row in value[:4]
        )
    )


def _physical_source_occurrence(item: Mapping[str, Any]) -> tuple[str, str]:
    identity = item.get("identity")
    sources = [item, identity] if isinstance(identity, Mapping) else [item]
    source_ref = next(
        (
            str(source.get("source_record_id") or "").strip()
            for source in sources
            if str(source.get("source_record_id") or "").strip()
        ),
        "",
    )
    occurrence_ref = next(
        (
            str(source.get("occurrence_id") or "").strip()
            for source in sources
            if str(source.get("occurrence_id") or "").strip()
        ),
        "",
    )
    if source_ref and occurrence_ref:
        return source_ref, occurrence_ref
    refs = [
        str(ref).strip()
        for source in sources
        for ref in source.get("evidence_refs") or ()
        if str(ref or "").strip()
    ]
    if not source_ref:
        source_ref = next(
            (
                ref
                for ref in refs
                if ref.startswith("source-record:") or ref.startswith("cad:")
            ),
            "",
        )
    if not occurrence_ref:
        occurrence_ref = next(
            (ref for ref in refs if ref.startswith("occurrence:")), ""
        )
    return source_ref, occurrence_ref


def _bundle_texts(
    bundle: Any,
    revision_key: str,
    presenter: Any = None,
) -> list[dict[str, Any]]:
    if presenter is not None:
        from cdm_ir.evidence.compat import sheet_drawings, texts_from_sheet

        result: list[dict[str, Any]] = []
        for drawing in sheet_drawings(presenter):
            result.extend(texts_from_sheet(presenter.sheet(drawing)))
        return result
    result: list[dict[str, Any]] = []
    for source in getattr(bundle, "objects", ()):
        if source.get("dxf") not in {"TEXT", "MTEXT", "ATTRIB"}:
            continue
        value = str(source.get("text") or source.get("text_value") or "").strip()
        if not value:
            continue
        for occurrence in getattr(bundle, "occurrences_by_object", {}).get(
            str(source.get("source_id") or ""), ()
        ):
            box = occurrence.get("bbox")
            if not isinstance(box, (list, tuple)) or len(box) < 4:
                continue
            handle = str(source.get("handle") or "")
            center = (
                (float(box[0]) + float(box[2])) / 2.0,
                (float(box[1]) + float(box[3])) / 2.0,
            )
            result.append(
                {
                    "value": value,
                    "center": center,
                    "center_local": center,
                    "bbox": (
                        float(box[0]),
                        float(box[1]),
                        float(box[2]),
                        float(box[3]),
                    ),
                    "handle": handle,
                    "source_record_id": f"source-record:libredwg:{revision_key}:{handle}",
                    "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or ''}",
                    "cad_object_ref": source.get("source_id"),
                }
            )
    return result


def _point2(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and len(value) >= 2


def _near(a: Any, b: Any, tol: float = 25.0) -> bool:
    if not _point2(a) or not _point2(b):
        return False
    return (
        (float(a[0]) - float(b[0])) ** 2 + (float(a[1]) - float(b[1])) ** 2
    ) ** 0.5 <= tol
