"""原图可出图底图。

数据源是 L2 切页产物 ``sheet-package-*.json``，不是任何提取器。
画幅用图框 ``frame_bbox``（含图签），实体名单用切页判入的 instance。
几何、线宽、线型从 CAD-IR 还原；墨色一律灰黑 ``#4a4a4a``，不回放 CAD 层色/ACI。
只画 AutoCAD 出图会看见的实体：图层关闭 / 冻结 / 不可出图（含 Defpoints）、
实体 invisible、ATTRIB/ATTDEF 隐藏属性、高度为 0 的字，一律不画。
INSERT 本身不画（子实体已在切页名单里）。
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from matplotlib.collections import LineCollection
from matplotlib.patches import Arc, Circle, Polygon

from cdm_ir.core.facts import CadFacts
from cdm_ir.core.plot_visibility import (
    is_closed_bulge_loop,
    is_non_plot_layer,
    is_plot_visible,
)
from cdm_ir.documents.partition import bbox_center, bbox_contains_point
from cdm_ir.preview.cad_fonts import cad_baseline_spacing, draw_cad_glyphs, header_ltscale
from cdm_ir.preview.style import INK, PresenterStyle, chinese_font
from cdm_ir.preview.dashes import (
    arc_polyline,
    circle_polyline,
    tessellate_polyline,
    tessellate_segment,
)
from cdm_ir.preview.hatch_replay import (
    hatch_is_solid,
    hatch_loops,
    hatch_pattern_segments,
    tessellate_bulge_polyline,
)
from cdm_ir.spatial.axis_geometry import apply_matrix, bbox, is_point, line_endpoints


FILL_ALPHA = PresenterStyle().hatch_fill_alpha
POINT_ALPHA = PresenterStyle().point_alpha
TEXT_DXF = {"TEXT", "ATTRIB", "ATTDEF", "MTEXT"}
ATTRIB_DXF = {"ATTRIB", "ATTDEF"}
_RAW_DRAW_KEYS = (
    "start",
    "end",
    "points",
    "vertices",
    "bulges",
    "center",
    "radius",
    "start_angle",
    "end_angle",
    "ins_pt",
    "alignment_pt",
    "height",
    "text_height",
    "rotation",
    "thickness",
    "closed",
    "paths",
    "deflines",
    "corner1",
    "corner2",
    "corner3",
    "corner4",
    "position",
    "x",
    "y",
    "z",
    "const_width",
    "flag",
    "is_solid_fill",
    "name",
    "angle",
    "scale_spacing",
    "double_flag",
    "deflines",
    "pattern_type",
    "style",
    "rect_width",
    "rect_height",
    "linespace_factor",
    "linespace_style",
    "ltype_scale",
    "fit_pts",
    "fit_points",
    "ctrl_pts",
    "control_points",
    "knots",
    "degree",
    "axis_ratio",
    "sm_axis",
    "major_axis",
    "splineflags",
    "scenario",
    "knotparam",
    "weights",
)
_RAW_ATTR_KEYS = (
    "horiz_alignment",
    "vert_alignment",
    "width_factor",
    "attachment",
    "x_axis_dir",
    "text_value",
    "text",
    "dataflags",
    "generation",
    "linewt",
    "invisible",
    "flags",
    "ltype_scale",
    "ltype_flags",
    "style",
    "rect_width",
    "linespace_factor",
    "linespace_style",
)
_MTEXT_CODES = re.compile(
    r"\\[AQfFfHWwCcTt].*?;|\\px[^;]*;|\{|\}|\\L|\\l|\\O|\\o|\\K|\\k"
)

Point = tuple[float, float]
Segment = tuple[Point, Point]


def _raw_handle_key(value: Any) -> str:
    from cdm_ir.evidence.linetype_resolve import raw_handle_key

    return raw_handle_key(value)


def _resolve_dashes(
    source: Mapping[str, Any],
    raw: Mapping[str, Any],
    tables: Mapping[str, Any],
) -> tuple[Any, str]:
    from cdm_ir.evidence.linetype_resolve import resolve_dashes

    return resolve_dashes(source, raw, tables)


def _stroke_style(
    source: Mapping[str, Any],
    raw: Mapping[str, Any],
    tables: Mapping[str, Any],
) -> tuple[float, list[float] | None]:
    from cdm_ir.evidence.linetype_resolve import stroke_style

    return stroke_style(source, raw, tables)


@dataclass
class SheetUnderlay:
    lines: list[tuple[Segment, str, float, Any]] = field(default_factory=list)
    polylines: list[tuple[list[Point], str, float, Any]] = field(default_factory=list)
    circles: list[tuple[Point, float, str, float]] = field(default_factory=list)
    disks: list[tuple[Point, float, str, float]] = field(default_factory=list)
    arcs: list[tuple[Point, float, float, float, str, float]] = field(default_factory=list)
    fills: list[tuple[list[Point], str]] = field(default_factory=list)
    pattern_lines: list[tuple[Segment, str, float]] = field(default_factory=list)
    labels: list[dict[str, Any]] = field(default_factory=list)
    label_keys: set[tuple[Any, ...]] = field(default_factory=set)
    skipped: dict[str, int] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    line_refs: list[str] = field(default_factory=list)
    polyline_refs: list[str] = field(default_factory=list)
    circle_refs: list[str] = field(default_factory=list)
    disk_refs: list[str] = field(default_factory=list)
    arc_refs: list[str] = field(default_factory=list)
    fill_refs: list[str] = field(default_factory=list)
    pattern_refs: list[str] = field(default_factory=list)

    @property
    def segments(self) -> list[Segment]:
        return [item[0] for item in self.lines]


def _plot_skip_reason(
    source: Mapping[str, Any],
    raw: Mapping[str, Any] | None,
    tables: Mapping[str, Any],
    layer_hint: str = "",
    *,
    allow_noplot_closed_bulge: bool = False,
) -> str | None:
    """CAD 不出图则跳过。返回 skipped 计数键。"""

    visible, reason = is_plot_visible(
        source,
        tables,
        raw=raw,
        layer_hint=layer_hint,
        allow_noplot_closed_bulge=allow_noplot_closed_bulge,
    )
    return None if visible else reason


def decode_cad_text(raw: str) -> str:
    text = str(raw or "")
    text = text.replace("%%132", "φ").replace("%%c", "φ").replace("%%C", "φ")
    text = text.replace("%%d", "°").replace("%%p", "±").replace("%%u", "")
    text = text.replace("\\P", "\n").replace("\\~", " ")
    text = _MTEXT_CODES.sub("", text)
    return text.strip()


def load_libredwg_document(path: str | Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """LibreDWG raw：OBJECTS + HEADER（$LTSCALE）。"""

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    objects = payload.get("OBJECTS") if isinstance(payload, Mapping) else None
    if not isinstance(objects, list):
        raise ValueError(f"LibreDWG raw 没有 OBJECTS: {path}")
    header = payload.get("HEADER") if isinstance(payload, Mapping) else None
    return (
        [item for item in objects if isinstance(item, dict)],
        dict(header) if isinstance(header, Mapping) else {},
    )


def load_libredwg_raw(path: str | Path) -> list[dict[str, Any]]:
    """读 LibreDWG raw/libredwg.json 的 OBJECTS。底图优先用这份全字段。"""

    objects, _header = load_libredwg_document(path)
    return objects


def index_libredwg_raw(
    records: Sequence[Mapping[str, Any]],
) -> tuple[dict[int, Mapping[str, Any]], dict[str, Mapping[str, Any]]]:
    by_ordinal: dict[int, Mapping[str, Any]] = {}
    by_handle: dict[str, Mapping[str, Any]] = {}
    for ordinal, record in enumerate(records):
        by_ordinal[ordinal] = record
        key = _raw_handle_key(record.get("handle"))
        if key:
            by_handle[key] = record
    return by_ordinal, by_handle


def _lookup_raw(
    source: Mapping[str, Any] | None,
    by_handle: Mapping[str, Mapping[str, Any]] | None,
    by_ordinal: Mapping[int, Mapping[str, Any]] | None,
) -> Mapping[str, Any] | None:
    """Match CAD-IR object to raw OBJECTS: handle first, then source_ordinal."""

    if not isinstance(source, Mapping):
        return None
    handles = by_handle or {}
    ordinals = by_ordinal or {}
    key = _raw_handle_key(source.get("handle"))
    if key:
        found = handles.get(key)
        if found is not None:
            return found
    ordinal = source.get("source_ordinal")
    if ordinal is None:
        ordinal = _source_attrs(source).get("source_ordinal")
    try:
        index = int(ordinal)
    except (TypeError, ValueError):
        return None
    return ordinals.get(index)


def _merge_source_with_raw(
    source: Mapping[str, Any],
    raw: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Overlay raw text/style fields onto CAD-IR object attributes. Raw wins."""

    merged = dict(source or {})
    if not raw:
        return merged
    attrs = dict(_source_attrs(merged))
    for key in _RAW_ATTR_KEYS:
        value = raw.get(key)
        if value is not None:
            attrs[key] = value
    text = raw.get("text_value")
    if text is None:
        text = raw.get("text")
    if text is not None and str(text) != "":
        merged["text"] = text
        merged["text_value"] = text
        attrs["text_value"] = text
    if not merged.get("dxf"):
        dxf = raw.get("entity") or raw.get("object")
        if dxf:
            merged["dxf"] = str(dxf)
    if attrs:
        merged["attributes"] = attrs
    return merged


def _coerce_draw_value(value: Any) -> Any:
    if isinstance(value, Mapping) and "x" in value and "y" in value:
        point = [float(value["x"]), float(value["y"])]
        if value.get("z") is not None:
            point.append(float(value["z"]))
        return point
    if isinstance(value, Mapping):
        return {str(key): _coerce_draw_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_coerce_draw_value(item) for item in value]
    return value


def _finalize_draw_data(data: dict[str, Any]) -> dict[str, Any]:
    if data.get("position") is None and data.get("x") is not None and data.get("y") is not None:
        z = data.get("z")
        data["position"] = [
            float(data["x"]),
            float(data["y"]),
            float(z) if z is not None else 0.0,
        ]
    flag = data.get("flag")
    closed = data.get("closed") in (True, 1, "1")
    if isinstance(flag, int) and not isinstance(flag, bool):
        closed = closed or bool(flag & 512) or bool(flag & 1)
    data["closed"] = closed
    return data


def _merge_draw_data(
    data: Mapping[str, Any] | None,
    raw: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Overlay raw geometry fields onto CAD-IR ``geometry.data``. Raw wins when present."""

    merged = dict(data or {})
    if not raw:
        return _finalize_draw_data(merged)
    for key in (*_RAW_DRAW_KEYS, *_RAW_ATTR_KEYS):
        if key in raw and raw[key] is not None:
            merged[key] = _coerce_draw_value(raw[key])
    return _finalize_draw_data(merged)


def _line_world(data: Mapping[str, Any], matrix: Any) -> Segment | None:
    start = _coerce_draw_value(data.get("start"))
    end = _coerce_draw_value(data.get("end"))
    if not (is_point(start) and is_point(end)):
        return None
    a = apply_matrix(start, matrix)
    b = apply_matrix(end, matrix)
    return ((a[0], a[1]), (b[0], b[1]))


def load_sheet_package(packages_dir: str | Path, drawing: str) -> dict[str, Any]:
    """读 L2 切页包。图号大小写不敏感。"""

    root = Path(packages_dir)
    wanted = drawing.strip().upper()
    exact = root / f"sheet-package-{drawing}.json"
    candidates = [exact] if exact.is_file() else []
    if not candidates:
        for path in sorted(root.glob("sheet-package-*.json")):
            token = path.stem.removeprefix("sheet-package-").split("-")[0].upper()
            if token == wanted:
                candidates.append(path)
    if not candidates:
        raise FileNotFoundError(f"缺少切页产物: {root / f'sheet-package-{drawing}.json'}")
    payload = json.loads(candidates[0].read_text(encoding="utf-8"))
    payload["_path"] = str(candidates[0])
    return payload


def collect_sheet_underlay(
    facts: CadFacts,
    *,
    frame_bbox: tuple[float, float, float, float],
    entities: Sequence[Mapping[str, Any]] | None = None,
    raw_records: Sequence[Mapping[str, Any]] | None = None,
    drawing_ltscale: float = 1.0,
    style: PresenterStyle | None = None,
) -> SheetUnderlay:
    """按切页名单回放本页。几何优先 LibreDWG raw；不读 ACI，着色留给 draw。"""

    underlay = SheetUnderlay(
        skipped={
            "missing_occurrence": 0,
            "not_on_sheet": 0,
            "empty": 0,
            "invisible": 0,
            "no_plot": 0,
            "frozen": 0,
            "layer_off": 0,
            "duplicate": 0,
        },
        counts={
            "line": 0,
            "polyline": 0,
            "circle": 0,
            "arc": 0,
            "fill": 0,
            "hatch": 0,
            "text": 0,
            "dimension": 0,
        },
    )
    layers, ltypes, styles, children = _index_tables(facts.objects)
    raw_by_ordinal, raw_by_handle = index_libredwg_raw(raw_records or ())
    raw_layers, raw_ltypes, raw_styles = _index_raw_tables(raw_records or ())
    tables = {
        "layers": layers,
        "ltypes": ltypes,
        "styles": styles,
        "children": children,
        "raw_by_handle": raw_by_handle,
        "raw_by_ordinal": raw_by_ordinal,
        "raw_layers": raw_layers,
        "raw_ltypes": raw_ltypes,
        "raw_styles": raw_styles,
        "drawing_ltscale": float(drawing_ltscale) if drawing_ltscale else 1.0,
        "presenter": style or PresenterStyle(),
    }
    by_path = {
        str(item.get("occurrence_path") or ""): item
        for item in facts.occurrences
        if item.get("occurrence_path")
    }
    if entities is not None:
        selected: list[tuple[Mapping[str, Any], str]] = []
        for entity in entities:
            path = str(entity.get("instance_id") or "")
            occurrence = by_path.get(path)
            if occurrence is None:
                underlay.skipped["missing_occurrence"] += 1
                continue
            selected.append((occurrence, str(entity.get("layer") or "")))
        package_objects = {str(item.get("object") or "") for item, _hint in selected}
        for occurrence, layer_hint in selected:
            _paint_occurrence(
                underlay,
                facts,
                occurrence,
                tables=tables,
                layer_hint=layer_hint,
                package_objects=package_objects,
            )
        _drop_exploded_mtext_copies(underlay)
        return underlay

    on_sheet: list[Mapping[str, Any]] = []
    for occurrence in facts.occurrences:
        occ_bbox = bbox(occurrence.get("bbox"))
        if occ_bbox is None:
            continue
        if not bbox_contains_point(frame_bbox, bbox_center(occ_bbox)):
            underlay.skipped["not_on_sheet"] += 1
            continue
        on_sheet.append(occurrence)
    package_objects = {str(item.get("object") or "") for item in on_sheet}
    for occurrence in on_sheet:
        _paint_occurrence(
            underlay,
            facts,
            occurrence,
            tables=tables,
            package_objects=package_objects,
        )
    _drop_exploded_mtext_copies(underlay)
    return underlay


def collect_sheet_underlay_from_view(
    records: Sequence[Mapping[str, Any]],
    *,
    style: PresenterStyle | None = None,
) -> SheetUnderlay:
    """只消费 PresenterView 记录画出底图。不再二次 merge raw。"""

    from cdm_ir.evidence.presenter_view import collect_underlay_from_records

    del style  # 墨色在 draw_sheet_underlay；ops 已带线宽
    return collect_underlay_from_records(records)


def collect_underlay_from_working_set(
    working_set: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    space: str = "world",
    style: PresenterStyle | None = None,
) -> SheetUnderlay:
    """Stroke only convert_rect working-set entities. No CAD-IR, no sheet replay.

    Coordinates come from ``entity[space]`` (``world`` or ``sheet_mm``).
    INSERT is skipped. DIMENSION paints ``graphics`` children only.
    Does not call ``_paint_occurrence`` or filter the rest of the sheet.
    """

    if space not in {"world", "sheet_mm"}:
        raise ValueError(f"space must be 'world' or 'sheet_mm', got {space!r}")
    underlay = SheetUnderlay(
        skipped={
            "insert": 0,
            "empty": 0,
            "duplicate": 0,
        },
        counts={
            "line": 0,
            "polyline": 0,
            "circle": 0,
            "arc": 0,
            "fill": 0,
            "hatch": 0,
            "text": 0,
            "dimension": 0,
        },
    )
    presenter = style or PresenterStyle()
    width = presenter.stroke_width(None)
    for entity in _working_set_entities(working_set):
        _paint_working_entity(underlay, entity, space=space, width=width)
    return underlay


def _working_set_entities(
    working_set: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    if isinstance(working_set, Mapping):
        rows = working_set.get("entities")
        if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes)):
            return [item for item in rows if isinstance(item, Mapping)]
        return []
    if isinstance(working_set, Sequence) and not isinstance(working_set, (str, bytes)):
        return [item for item in working_set if isinstance(item, Mapping)]
    return []


def _working_space_data(entity: Mapping[str, Any], space: str) -> dict[str, Any]:
    blob = entity.get(space)
    return dict(blob) if isinstance(blob, Mapping) else {}


def _working_ref(entity: Mapping[str, Any]) -> str:
    return str(entity.get("handle") or entity.get("instance_id") or "")


def _paint_working_entity(
    underlay: SheetUnderlay,
    entity: Mapping[str, Any],
    *,
    space: str,
    width: float,
) -> bool:
    """Paint one working-set row from already-projected vertices. True if ink landed."""

    dxf = str(entity.get("dxf") or "").upper()
    if dxf == "INSERT":
        underlay.skipped["insert"] = underlay.skipped.get("insert", 0) + 1
        return False
    if dxf.startswith("DIMENSION"):
        drew = False
        for child in entity.get("graphics") or ():
            if not isinstance(child, Mapping):
                continue
            if _paint_working_entity(underlay, child, space=space, width=width):
                drew = True
        if drew:
            underlay.counts["dimension"] = underlay.counts.get("dimension", 0) + 1
        else:
            underlay.skipped["empty"] = underlay.skipped.get("empty", 0) + 1
        return drew

    data = _working_space_data(entity, space)
    ref = _working_ref(entity)
    if dxf == "LINE":
        endpoints = _line_world(data, None)
        if endpoints is None:
            underlay.skipped["empty"] += 1
            return False
        _append_segments(underlay, tessellate_segment(endpoints, []), width, ref=ref)
        underlay.counts["line"] += 1
        return True
    if dxf in {"LWPOLYLINE", "POLYLINE"}:
        if _emit_polyline(underlay, _polyline_world(data, None), None, width, ref=ref):
            underlay.counts["polyline"] += 1
            return True
        underlay.skipped["empty"] += 1
        return False
    if dxf == "CIRCLE":
        center = _coerce_draw_value(data.get("center"))
        if is_point(center) and data.get("radius") is not None:
            radius = float(data["radius"])
            underlay.circles.append(((float(center[0]), float(center[1])), radius, INK, width))
            underlay.circle_refs.append(ref)
            underlay.counts["circle"] += 1
            return True
        underlay.skipped["empty"] += 1
        return False
    if dxf == "ARC":
        center = _coerce_draw_value(data.get("center"))
        if is_point(center) and data.get("radius") is not None:
            radius = float(data["radius"])
            start = math.degrees(float(data.get("start_angle") or 0.0))
            end = math.degrees(float(data.get("end_angle") or 0.0))
            underlay.arcs.append(
                ((float(center[0]), float(center[1])), radius, start, end, INK, width)
            )
            underlay.arc_refs.append(ref)
            underlay.counts["arc"] += 1
            return True
        underlay.skipped["empty"] += 1
        return False
    if dxf == "HATCH":
        loops = hatch_loops(data, None)
        solid = hatch_is_solid(data)
        drew = False
        if solid:
            for points in loops:
                underlay.fills.append((points, INK))
                underlay.fill_refs.append(ref)
                underlay.counts["fill"] += 1
                drew = True
        else:
            for segment in hatch_pattern_segments(data, loops, None):
                underlay.pattern_lines.append((segment, INK, max(0.28, width * 0.7)))
                underlay.pattern_refs.append(ref)
                drew = True
            if drew:
                underlay.counts["hatch"] += 1
            elif loops:
                for points in loops:
                    underlay.fills.append((points, INK))
                    underlay.fill_refs.append(ref)
                    underlay.counts["fill"] += 1
                    drew = True
        if not drew:
            underlay.skipped["empty"] += 1
        return drew
    if dxf == "SOLID":
        corners = [
            (float(point[0]), float(point[1]))
            for key in ("corner1", "corner2", "corner4", "corner3")
            if is_point(point := _coerce_draw_value(data.get(key)))
        ]
        if len(corners) >= 3:
            underlay.fills.append((corners, INK))
            underlay.fill_refs.append(ref)
            underlay.counts["fill"] += 1
            return True
        underlay.skipped["empty"] += 1
        return False
    if dxf in TEXT_DXF:
        source = {
            "dxf": dxf,
            "text": entity.get("text") or data.get("text") or data.get("text_value") or "",
            "attributes": {
                key: data[key]
                for key in (
                    "horiz_alignment",
                    "vert_alignment",
                    "width_factor",
                    "attachment",
                    "x_axis_dir",
                    "rect_width",
                    "linespace_factor",
                )
                if data.get(key) is not None
            },
        }
        height_keys = ("text_height", "height") if dxf == "MTEXT" else ("height", "text_height")
        label = _text_label(source, data, None, 1.0, height_keys=height_keys)
        if label is not None and _append_label(
            underlay,
            label,
            instance_id=str(entity.get("instance_id") or ""),
            handle=_working_ref(entity),
        ):
            underlay.counts["text"] += 1
            return True
        underlay.skipped["empty"] += 1
        return False
    if dxf == "POINT":
        underlay.skipped["point"] = underlay.skipped.get("point", 0) + 1
        return False
    underlay.skipped["empty"] += 1
    return False


def working_set_view_bbox(
    underlay: SheetUnderlay,
    *,
    pad_ratio: float = 0.06,
    window: Sequence[float] | None = None,
) -> tuple[float, float, float, float]:
    """Fit strokes (small pad). Caller window wins; never a full-sheet frame."""

    if window is not None:
        box = bbox(window)
        if box is not None:
            return _pad_view_bbox(box, pad_ratio)
    xs: list[float] = []
    ys: list[float] = []

    def _add_point(point: Any) -> None:
        if is_point(point):
            xs.append(float(point[0]))
            ys.append(float(point[1]))

    for segment, *_rest in underlay.lines:
        _add_point(segment[0])
        _add_point(segment[1])
    for points, *_rest in underlay.polylines:
        for point in points:
            _add_point(point)
    for center, radius, *_rest in underlay.circles:
        _add_point((center[0] - radius, center[1] - radius))
        _add_point((center[0] + radius, center[1] + radius))
    for center, radius, *_rest in underlay.disks:
        _add_point((center[0] - radius, center[1] - radius))
        _add_point((center[0] + radius, center[1] + radius))
    for center, radius, *_rest in underlay.arcs:
        _add_point((center[0] - radius, center[1] - radius))
        _add_point((center[0] + radius, center[1] + radius))
    for points, *_rest in underlay.fills:
        for point in points:
            _add_point(point)
    for segment, *_rest in underlay.pattern_lines:
        _add_point(segment[0])
        _add_point(segment[1])
    for item in underlay.labels:
        _add_point(item.get("origin"))
    if not xs:
        return (0.0, 0.0, 1.0, 1.0)
    return _pad_view_bbox((min(xs), min(ys), max(xs), max(ys)), pad_ratio)


def _pad_view_bbox(
    box: tuple[float, float, float, float],
    pad_ratio: float,
) -> tuple[float, float, float, float]:
    width = box[2] - box[0]
    height = box[3] - box[1]
    span = max(width, height, 1.0)
    pad = span * float(pad_ratio)
    if width <= 1e-9:
        pad = max(pad, 1.0)
    if height <= 1e-9:
        pad = max(pad, 1.0)
    return (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)


def _paint_occurrence(
    underlay: SheetUnderlay,
    facts: CadFacts,
    occurrence: Mapping[str, Any],
    *,
    tables: Mapping[str, Any],
    layer_hint: str = "",
    package_objects: set[str] | None = None,
) -> None:
    layers = tables["layers"]
    ltypes = tables["ltypes"]
    styles = tables["styles"]
    children = tables["children"]
    raw_by_handle = tables["raw_by_handle"]
    raw_by_ordinal = tables["raw_by_ordinal"]
    source = facts.objects_by_ref.get(str(occurrence.get("object") or ""), {})
    raw = _lookup_raw(source, raw_by_handle, raw_by_ordinal) or {}
    source = _merge_source_with_raw(source, raw)
    dxf = str(source.get("dxf") or raw.get("entity") or raw.get("object") or "")
    width, pattern = _stroke_style(source, raw, tables)
    matrix = facts.transforms.get(str(occurrence.get("transform_ref") or ""))
    scale = _matrix_scale(matrix)
    rotation = _matrix_rotation_deg(matrix)
    geometry = facts.geometries.get(str(source.get("geometry_ref") or ""), {})
    data = geometry.get("data") if isinstance(geometry, Mapping) else None
    data = data if isinstance(data, Mapping) else {}
    data = _merge_draw_data(data, raw)
    entity_ref = _raw_handle_key(raw.get("handle") or source.get("handle")) or str(
        source.get("source_id") or ""
    )
    skip = _plot_skip_reason(
        source,
        raw,
        tables,
        layer_hint,
        allow_noplot_closed_bulge=is_closed_bulge_loop(dxf, data),
    )
    if skip:
        underlay.skipped[skip] = underlay.skipped.get(skip, 0) + 1
        return

    if dxf == "LINE":
        endpoints = _line_world(data, matrix)
        if endpoints is None:
            endpoints, _basis, _raw = line_endpoints(
                source, occurrence, facts.geometries, facts.transforms
            )
        if endpoints is not None:
            _append_segments(
                underlay,
                tessellate_segment(endpoints, pattern or []),
                width,
                ref=entity_ref,
            )
            underlay.counts["line"] += 1
        else:
            underlay.skipped["empty"] += 1
    elif dxf in {"LWPOLYLINE", "POLYLINE"}:
        if _emit_polyline(
            underlay, _polyline_world(data, matrix), pattern, width, ref=entity_ref
        ):
            underlay.counts["polyline"] += 1
        else:
            underlay.skipped["empty"] += 1
    elif dxf == "ELLIPSE":
        if _emit_polyline(
            underlay, _ellipse_world(data, matrix), pattern, width, ref=entity_ref
        ):
            underlay.counts["polyline"] += 1
        else:
            underlay.skipped["empty"] += 1
    elif dxf == "SPLINE":
        if _emit_polyline(
            underlay, _spline_world(data, matrix), pattern, width, ref=entity_ref
        ):
            underlay.counts["polyline"] += 1
        else:
            underlay.skipped["empty"] += 1
    elif dxf == "CIRCLE":
        center = _coerce_draw_value(data.get("center"))
        if is_point(center) and data.get("radius") is not None:
            world = apply_matrix(center, matrix)
            radius = float(data["radius"]) * scale
            if pattern:
                _append_segments(
                    underlay,
                    tessellate_polyline(circle_polyline((world[0], world[1]), radius), pattern),
                    width,
                    ref=entity_ref,
                )
            else:
                underlay.circles.append(((world[0], world[1]), radius, INK, width))
                underlay.circle_refs.append(entity_ref)
            underlay.counts["circle"] += 1
        else:
            underlay.skipped["empty"] += 1
    elif dxf == "ARC":
        center = _coerce_draw_value(data.get("center"))
        if is_point(center) and data.get("radius") is not None:
            world = apply_matrix(center, matrix)
            radius = float(data["radius"]) * scale
            start = math.degrees(float(data.get("start_angle") or 0.0)) + rotation
            end = math.degrees(float(data.get("end_angle") or 0.0)) + rotation
            if pattern:
                _append_segments(
                    underlay,
                    tessellate_polyline(
                        arc_polyline((world[0], world[1]), radius, start, end), pattern
                    ),
                    width,
                    ref=entity_ref,
                )
            else:
                underlay.arcs.append(((world[0], world[1]), radius, start, end, INK, width))
                underlay.arc_refs.append(entity_ref)
            underlay.counts["arc"] += 1
        else:
            underlay.skipped["empty"] += 1
    elif dxf == "SOLID":
        corners = [
            apply_matrix(data[key], matrix)
            for key in ("corner1", "corner2", "corner4", "corner3")
            if is_point(data.get(key))
        ]
        if len(corners) >= 3:
            underlay.fills.append(([(point[0], point[1]) for point in corners], INK))
            underlay.fill_refs.append(entity_ref)
            underlay.counts["fill"] += 1
    elif dxf == "HATCH":
        loops = hatch_loops(data, matrix)
        disks = _hatch_disks(data, matrix, scale)
        solid = hatch_is_solid(data)
        drew = False
        if solid:
            for points in loops:
                underlay.fills.append((points, INK))
                underlay.fill_refs.append(entity_ref)
                underlay.counts["fill"] += 1
                drew = True
            for disk in disks:
                underlay.disks.append((*disk, INK, FILL_ALPHA))
                underlay.disk_refs.append(entity_ref)
                underlay.counts["fill"] += 1
                drew = True
        else:
            for segment in hatch_pattern_segments(data, loops, matrix):
                underlay.pattern_lines.append((segment, INK, max(0.28, width * 0.7)))
                underlay.pattern_refs.append(entity_ref)
                drew = True
            if drew:
                underlay.counts["hatch"] += 1
            elif loops:
                for points in loops:
                    underlay.fills.append((points, INK))
                    underlay.fill_refs.append(entity_ref)
                    underlay.counts["fill"] += 1
                    drew = True
        if not drew:
            underlay.skipped["empty"] += 1
    elif dxf.startswith("DIMENSION"):
        _paint_dimension(
            underlay,
            facts,
            source,
            data,
            matrix,
            INK,
            width,
            pattern,
            children=children,
            package_objects=package_objects,
            raw_by_handle=raw_by_handle,
            raw_by_ordinal=raw_by_ordinal,
            tables=tables,
            layer_hint=layer_hint,
            entity_ref=entity_ref,
        )
    elif dxf == "POINT":
        # AutoCAD POINT is PDMODE pixel/cross, not a filled disk.
        # Scaling radius by INSERT (often 100–500) painted room-sized gray blobs
        # on electrical underlays.
        if is_point(_coerce_draw_value(data.get("position") or data.get("point"))):
            underlay.skipped["point"] = underlay.skipped.get("point", 0) + 1
        else:
            underlay.skipped["empty"] += 1
    elif dxf in TEXT_DXF:
        height_keys = ("text_height", "height") if dxf == "MTEXT" else ("height",)
        label = _text_label(
            source,
            data,
            matrix,
            scale,
            height_keys=height_keys,
            styles=styles,
            raw_styles=tables["raw_styles"],
            raw_by_handle=raw_by_handle,
        )
        if label is not None:
            if _append_label(
                underlay,
                label,
                instance_id=str(occurrence.get("occurrence_path") or ""),
                handle=_raw_handle_key(raw.get("handle") or source.get("handle")),
            ):
                underlay.counts["text"] += 1
        else:
            underlay.skipped["empty"] += 1
    elif dxf == "INSERT":
        return
    else:
        underlay.skipped["empty"] += 1


def _append_segments(
    underlay: SheetUnderlay,
    segments: Sequence[Segment],
    width: float,
    *,
    ref: str = "",
) -> None:
    for segment in segments:
        underlay.lines.append((segment, INK, width, "solid"))
        underlay.line_refs.append(ref)


def _emit_polyline(
    underlay: SheetUnderlay,
    world: Sequence[Point],
    pattern: Sequence[float] | None,
    width: float,
    *,
    ref: str = "",
) -> bool:
    if len(world) < 2:
        return False
    if pattern:
        _append_segments(underlay, tessellate_polyline(world, pattern), width, ref=ref)
    else:
        underlay.polylines.append((list(world), INK, width, "solid"))
        underlay.polyline_refs.append(ref)
    return True


def _paired_refs(items: Sequence[Any], refs: Sequence[str]) -> list[str]:
    if len(refs) == len(items):
        return list(refs)
    return [""] * len(items)


def _highlight_ink(ref: str, highlights: Mapping[str, str] | None, default: str) -> str:
    if not highlights or not ref:
        return default
    from cdm_ir.preview.overlay import _underlay_ref_keys

    for key in _underlay_ref_keys(ref):
        color = highlights.get(key)
        if color:
            return color
    return default


def draw_sheet_underlay(
    axis,
    underlay: SheetUnderlay,
    style: PresenterStyle | None = None,
    *,
    highlights: Mapping[str, str] | None = None,
) -> None:
    """底图默认一墨。``highlights`` 只给提取器已点名的原图对象换色，不改几何、不另写字。"""

    presenter = style or PresenterStyle()
    ink = presenter.ink
    font_color = presenter.resolved_font_color
    snap_kw = presenter.artist_kwargs()
    grouped: dict[tuple[float, str], list[Segment]] = defaultdict(list)
    for (segment, _color, width, _linestyle), ref in zip(
        underlay.lines, _paired_refs(underlay.lines, underlay.line_refs)
    ):
        grouped[(width, _highlight_ink(ref, highlights, ink))].append(segment)
    for (segment, _color, width), ref in zip(
        underlay.pattern_lines, _paired_refs(underlay.pattern_lines, underlay.pattern_refs)
    ):
        grouped[(width, _highlight_ink(ref, highlights, ink))].append(segment)
    for (width, color), segments in grouped.items():
        axis.add_collection(
            LineCollection(
                segments,
                colors=color,
                linewidths=width,
                linestyles="solid",
                zorder=3 if color != ink else 2,
                antialiaseds=True,
                **snap_kw,
            )
        )
    for (points, _color, width, _linestyle), ref in zip(
        underlay.polylines, _paired_refs(underlay.polylines, underlay.polyline_refs)
    ):
        color = _highlight_ink(ref, highlights, ink)
        axis.plot(
            [point[0] for point in points],
            [point[1] for point in points],
            color=color,
            linewidth=width,
            linestyle="solid",
            solid_capstyle="round",
            zorder=3 if color != ink else 2,
            **snap_kw,
        )
    for (center, radius, _color, width), ref in zip(
        underlay.circles, _paired_refs(underlay.circles, underlay.circle_refs)
    ):
        color = _highlight_ink(ref, highlights, ink)
        axis.add_patch(
            Circle(
                center,
                radius,
                fill=False,
                edgecolor=color,
                facecolor="none",
                linewidth=width,
                zorder=3,
                **snap_kw,
            )
        )
    for (center, radius, _color, alpha), ref in zip(
        underlay.disks, _paired_refs(underlay.disks, underlay.disk_refs)
    ):
        if is_point_marker_disk(alpha) or disk_exceeds_sheet(axis, radius):
            continue
        color = _highlight_ink(ref, highlights, ink)
        axis.add_patch(
            Circle(
                center,
                radius,
                facecolor=color,
                edgecolor=color,
                linewidth=0,
                alpha=presenter.hatch_fill_alpha,
                zorder=1,
                **snap_kw,
            )
        )
    for (center, radius, start, end, _color, width), ref in zip(
        underlay.arcs, _paired_refs(underlay.arcs, underlay.arc_refs)
    ):
        color = _highlight_ink(ref, highlights, ink)
        axis.add_patch(
            Arc(
                center,
                2.0 * radius,
                2.0 * radius,
                angle=0.0,
                theta1=start,
                theta2=end,
                color=color,
                linewidth=width,
                zorder=3,
                **snap_kw,
            )
        )
    for (points, _color), ref in zip(
        underlay.fills, _paired_refs(underlay.fills, underlay.fill_refs)
    ):
        color = _highlight_ink(ref, highlights, ink)
        axis.add_patch(
            Polygon(
                points,
                closed=True,
                facecolor=color,
                edgecolor=color,
                linewidth=0,
                zorder=1,
                alpha=presenter.hatch_fill_alpha,
                **snap_kw,
            )
        )
    axis.figure.canvas.draw()
    for item in underlay.labels:
        label_ref = str(item.get("handle") or item.get("instance_id") or "")
        _draw_cad_text(
            axis,
            text=str(item["text"]),
            origin=item["origin"],
            height=float(item["height"]),
            rotation_deg=float(item["rotation"]),
            horiz=int(item.get("horiz") or 0),
            vert=int(item.get("vert") or 0),
            width_factor=float(item.get("width_factor") or 1.0),
            font_file=str(item.get("font_file") or ""),
            bigfont_file=str(item.get("bigfont_file") or ""),
            rect_width=float(item.get("rect_width") or 0.0),
            line_spacing=item.get("line_spacing"),
            is_mtext=bool(item.get("is_mtext")),
            font_color=_highlight_ink(label_ref, highlights, font_color),
            stroke_width=presenter.glyph_stroke_width,
            snap=presenter.snap,
        )


def is_point_marker_disk(alpha: float) -> bool:
    """PresenterView baked POINT markers with ``point_alpha``; hatch uses fill alpha."""

    return abs(float(alpha) - POINT_ALPHA) < 1e-9


def disk_exceeds_sheet(axis, radius: float, *, max_span_ratio: float = 0.02) -> bool:
    """Drop disks larger than a small fraction of the shorter sheet side."""

    xlim = axis.get_xlim()
    ylim = axis.get_ylim()
    span = min(abs(xlim[1] - xlim[0]), abs(ylim[1] - ylim[0]))
    return span > 0.0 and float(radius) > span * max_span_ratio


def _matrix_scale(matrix: Any) -> float:
    if not isinstance(matrix, Sequence) or len(matrix) < 2:
        return 1.0
    return math.hypot(float(matrix[0][0]), float(matrix[1][0]))


def _matrix_rotation_deg(matrix: Any) -> float:
    if not isinstance(matrix, Sequence) or len(matrix) < 2:
        return 0.0
    return math.degrees(math.atan2(float(matrix[1][0]), float(matrix[0][0])))


def _polyline_world(data: Mapping[str, Any], matrix: Any) -> list[Point]:
    nodes: list[tuple[Point, float]] = []
    for point, bulge in _polyline_nodes(data):
        coerced = _coerce_draw_value(point)
        if not is_point(coerced):
            continue
        mapped = apply_matrix(coerced, matrix)
        nodes.append(((mapped[0], mapped[1]), bulge))
    if not nodes:
        return []
    closed = bool(data.get("closed"))
    if any(abs(bulge) > 1e-12 for _point, bulge in nodes):
        return tessellate_bulge_polyline(nodes, closed=closed)
    world = [point for point, _bulge in nodes]
    if closed:
        world.append(world[0])
    return world


def _polyline_nodes(data: Mapping[str, Any]) -> list[tuple[Any, float]]:
    points = data.get("points") or data.get("vertices") or ()
    bulges = data.get("bulges") or ()
    nodes: list[tuple[Any, float]] = []
    for index, point in enumerate(points):
        bulge = 0.0
        vertex = point
        if isinstance(point, Mapping):
            if point.get("bulge") is not None:
                try:
                    bulge = float(point.get("bulge") or 0.0)
                except (TypeError, ValueError):
                    bulge = 0.0
            vertex = point.get("point") or point.get("pt") or point
        if abs(bulge) < 1e-15 and index < len(bulges):
            try:
                bulge = float(bulges[index] or 0.0)
            except (TypeError, ValueError):
                bulge = 0.0
        nodes.append((vertex, bulge))
    return nodes


def _ellipse_world(data: Mapping[str, Any], matrix: Any) -> list[Point]:
    center = _coerce_draw_value(data.get("center"))
    major = _coerce_draw_value(data.get("sm_axis") or data.get("major_axis") or data.get("major"))
    if not (is_point(center) and is_point(major)):
        return []
    try:
        ratio = float(data.get("axis_ratio") or data.get("radius_ratio") or data.get("minor_ratio") or 1.0)
    except (TypeError, ValueError):
        ratio = 1.0
    mx, my = float(major[0]), float(major[1])
    if math.hypot(mx, my) <= 1e-12:
        return []
    nx, ny = -my * ratio, mx * ratio
    try:
        start = float(data.get("start_angle") or 0.0)
    except (TypeError, ValueError):
        start = 0.0
    try:
        end = float(data.get("end_angle") if data.get("end_angle") is not None else (2.0 * math.pi))
    except (TypeError, ValueError):
        end = 2.0 * math.pi
    sweep = end - start
    if sweep <= 1e-12:
        sweep += 2.0 * math.pi
    closed = abs(sweep - 2.0 * math.pi) < 1e-6 or abs(sweep) < 1e-12
    samples = 64 if sweep > 6.0 else max(12, int(48 * sweep / math.pi))
    world: list[Point] = []
    for index in range(samples + 1):
        angle = start + sweep * index / samples
        local = (
            float(center[0]) + mx * math.cos(angle) + nx * math.sin(angle),
            float(center[1]) + my * math.cos(angle) + ny * math.sin(angle),
        )
        mapped = apply_matrix(local, matrix)
        world.append((mapped[0], mapped[1]))
    if closed and world and world[0] != world[-1]:
        world.append(world[0])
    return world


def _spline_world(data: Mapping[str, Any], matrix: Any) -> list[Point]:
    ctrl = [
        _coerce_draw_value(item)
        for item in (data.get("ctrl_pts") or data.get("control_points") or ())
    ]
    ctrl = [item for item in ctrl if is_point(item)]
    fit = [
        _coerce_draw_value(item)
        for item in (data.get("fit_pts") or data.get("fit_points") or data.get("points") or ())
    ]
    fit = [item for item in fit if is_point(item)]
    knots: list[float] = []
    for item in data.get("knots") or ():
        try:
            knots.append(float(item))
        except (TypeError, ValueError):
            continue
    try:
        degree = int(data.get("degree") or 3)
    except (TypeError, ValueError):
        degree = 3
    sampled: list[Any]
    if len(ctrl) >= 2 and len(knots) >= 2 and degree >= 1:
        sampled = _sample_bspline(ctrl, knots, degree)
    elif len(fit) >= 2:
        sampled = fit
    elif len(ctrl) >= 2:
        sampled = ctrl
    else:
        sampled = []
    world: list[Point] = []
    for point in sampled:
        mapped = apply_matrix(point, matrix)
        world.append((mapped[0], mapped[1]))
    closed = bool(data.get("closed"))
    flags = data.get("splineflags")
    if isinstance(flags, int) and not isinstance(flags, bool):
        closed = closed or bool(flags & 1)
    if closed and world and world[0] != world[-1]:
        world.append(world[0])
    return world


def _sample_bspline(
    ctrl: Sequence[Sequence[float]],
    knots: Sequence[float],
    degree: int,
    *,
    samples: int | None = None,
) -> list[Point]:
    points = [(float(item[0]), float(item[1])) for item in ctrl]
    n = len(points) - 1
    p = max(1, min(int(degree), n))
    if len(knots) < n + p + 2:
        return points
    u_start = float(knots[p])
    u_end = float(knots[n + 1])
    if u_end - u_start <= 1e-15:
        return points
    count = samples if samples is not None else max(24, n * 8)
    sampled: list[Point] = []
    for index in range(count + 1):
        u = u_start + (u_end - u_start) * index / count
        if index == count:
            u = min(u, u_end - 1e-12)
        sampled.append(_de_boor(points, knots, p, u))
    return sampled


def _de_boor(
    ctrl: Sequence[Point],
    knots: Sequence[float],
    degree: int,
    u: float,
) -> Point:
    n = len(ctrl) - 1
    p = degree
    u_end = float(knots[n + 1])
    if u >= u_end - 1e-15:
        return ctrl[-1]
    span = p
    for index in range(p, n + 1):
        if u < float(knots[index + 1]):
            span = index
            break
    else:
        span = n
    d = [ctrl[span - p + j] for j in range(p + 1)]
    for level in range(1, p + 1):
        for j in range(p, level - 1, -1):
            i = span - p + j
            denom = float(knots[i + p - level + 1]) - float(knots[i])
            alpha = 0.0 if abs(denom) < 1e-15 else (u - float(knots[i])) / denom
            prev = d[j - 1]
            cur = d[j]
            d[j] = (
                (1.0 - alpha) * prev[0] + alpha * cur[0],
                (1.0 - alpha) * prev[1] + alpha * cur[1],
            )
    return d[p]


def _hatch_polygons(data: Mapping[str, Any], matrix: Any) -> list[list[Point]]:
    polygons: list[list[Point]] = []
    for path in data.get("paths") or ():
        points: list[Point] = []
        for seg in path.get("segs") or ():
            if int(seg.get("curve_type") or 0) != 1:
                continue
            start = _coerce_draw_value(seg.get("first_endpoint"))
            end = _coerce_draw_value(seg.get("second_endpoint"))
            if is_point(start):
                world = apply_matrix(start, matrix)
                point = (world[0], world[1])
                if not points or points[-1] != point:
                    points.append(point)
            if is_point(end):
                world = apply_matrix(end, matrix)
                point = (world[0], world[1])
                if not points or points[-1] != point:
                    points.append(point)
        if len(points) >= 3:
            polygons.append(points)
    return polygons


# MTEXT DXF 71：1–9 对应九宫格，左上=1。
_MTEXT_ALIGN = {
    1: (0, 3),
    2: (1, 3),
    3: (2, 3),
    4: (0, 2),
    5: (1, 2),
    6: (2, 2),
    7: (0, 1),
    8: (1, 1),
    9: (2, 1),
}


def _source_attrs(source: Mapping[str, Any]) -> Mapping[str, Any]:
    attrs = source.get("attributes")
    return attrs if isinstance(attrs, Mapping) else {}


def _text_align(dxf: str, attrs: Mapping[str, Any]) -> tuple[int, int]:
    """LibreDWG horiz_alignment / vert_alignment / MTEXT attachment → (ha, va).

    ha: 0 left, 1 center, 2 right.
    va: 0 baseline, 1 bottom, 2 middle, 3 top.
    """

    if dxf == "MTEXT":
        try:
            attachment = int(attrs.get("attachment") or 1)
        except (TypeError, ValueError):
            attachment = 1
        return _MTEXT_ALIGN.get(attachment, (0, 3))
    try:
        horiz = int(attrs.get("horiz_alignment") or 0)
    except (TypeError, ValueError):
        horiz = 0
    try:
        vert = int(attrs.get("vert_alignment") or 0)
    except (TypeError, ValueError):
        vert = 0
    if horiz == 4:
        return 1, 2
    if horiz in {3, 5}:
        return 0, vert
    return horiz, vert


def _text_origin(data: Mapping[str, Any], horiz: int, vert: int) -> Any:
    """非左基线时 AutoCAD 用 alignment_pt（组码 11）作锚点。"""

    alignment = _coerce_draw_value(data.get("alignment_pt"))
    insert = _coerce_draw_value(data.get("ins_pt"))
    if (horiz or vert) and is_point(alignment):
        return alignment
    return insert


def _text_rotation_deg(data: Mapping[str, Any], source: Mapping[str, Any], matrix: Any) -> float:
    """实体 rotation（弧度）+ 块插入转角；MTEXT 再用 x_axis_dir。"""

    angle = _matrix_rotation_deg(matrix)
    if data.get("rotation") is not None:
        angle += math.degrees(float(data["rotation"]))
    elif str(source.get("dxf") or "") == "MTEXT":
        attrs = _source_attrs(source)
        axis = attrs.get("x_axis_dir") or data.get("x_axis_dir")
        if isinstance(axis, Sequence) and not isinstance(axis, (str, bytes)) and len(axis) >= 2:
            angle += math.degrees(math.atan2(float(axis[1]), float(axis[0])))
    return angle


def _append_label(
    underlay: SheetUnderlay,
    label: Mapping[str, Any],
    *,
    instance_id: str = "",
    handle: str = "",
) -> bool:
    """Draw each handle/instance once. Same TEXT in two INSERTs stays two labels."""

    origin = label.get("origin") or (0.0, 0.0)
    content_key = (
        "c",
        decode_cad_text(str(label.get("text") or "")),
        round(float(origin[0]), 2),
        round(float(origin[1]), 2),
        round(float(label.get("height") or 0.0), 2),
        round(float(label.get("rotation") or 0.0), 1),
    )
    if instance_id:
        key: tuple[Any, ...] = ("i", instance_id)
    elif handle:
        key = ("h", handle, round(float(origin[0]), 2), round(float(origin[1]), 2))
    else:
        key = content_key
    if key in underlay.label_keys or content_key in underlay.label_keys:
        underlay.skipped["duplicate"] = underlay.skipped.get("duplicate", 0) + 1
        return False
    underlay.label_keys.add(key)
    underlay.label_keys.add(content_key)
    row = dict(label)
    if handle:
        row["handle"] = handle
    if instance_id:
        row["instance_id"] = instance_id
    underlay.labels.append(row)
    return True


def _drop_exploded_mtext_copies(underlay: SheetUnderlay) -> None:
    """MTEXT already paints \\P lines. Skip TEXT copies of the same content in that block."""

    mtexts = [item for item in underlay.labels if item.get("is_mtext")]
    if not mtexts:
        return
    kept: list[dict[str, Any]] = []
    for item in underlay.labels:
        if item.get("is_mtext") or not _text_is_mtext_explode(item, mtexts):
            kept.append(item)
            continue
        underlay.skipped["duplicate"] = underlay.skipped.get("duplicate", 0) + 1
        underlay.counts["text"] = max(0, int(underlay.counts.get("text") or 0) - 1)
    underlay.labels = kept


def _text_is_mtext_explode(label: Mapping[str, Any], mtexts: Sequence[Mapping[str, Any]]) -> bool:
    text = decode_cad_text(str(label.get("text") or ""))
    if not text:
        return False
    origin = label.get("origin") or (0.0, 0.0)
    ox, oy = float(origin[0]), float(origin[1])
    height = float(label.get("height") or 0.0)
    for block in mtexts:
        raw = str(block.get("text") or "")
        lines = [decode_cad_text(part) for part in raw.replace("\\P", "\n").splitlines()]
        lines = [line for line in lines if line]
        if text not in lines:
            continue
        mx, my = float(block["origin"][0]), float(block["origin"][1])
        block_h = float(block.get("height") or height or 1.0)
        spacing = float(block.get("line_spacing") or cad_baseline_spacing(block_h, is_mtext=True))
        if abs(height - block_h) > 0.25 * max(block_h, 1.0) + 1e-6:
            continue
        if abs(ox - mx) <= max(4.0 * block_h, 1.0) and abs(oy - my) <= spacing * max(len(lines), 1) + block_h:
            return True
    return False


def _text_label(
    source: Mapping[str, Any],
    data: Mapping[str, Any],
    matrix: Any,
    scale: float,
    *,
    height_keys: Sequence[str] = ("height",),
    styles: Mapping[str, Mapping[str, Any]] | None = None,
    raw_styles: Mapping[str, Mapping[str, Any]] | None = None,
    raw_by_handle: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    attrs = dict(_source_attrs(source))
    for key in (
        "horiz_alignment",
        "vert_alignment",
        "width_factor",
        "attachment",
        "x_axis_dir",
        "text_value",
        "rect_width",
        "linespace_factor",
        "linespace_style",
        "style",
    ):
        if attrs.get(key) is None and data.get(key) is not None:
            attrs[key] = data[key]
    dxf = str(source.get("dxf") or "")
    horiz, vert = _text_align(dxf, attrs)
    origin = _text_origin(data, horiz, vert)
    if not is_point(origin):
        origin = _coerce_draw_value(origin)
    if not is_point(origin):
        return None
    world = apply_matrix(origin, matrix)
    height = None
    for key in height_keys:
        candidate = data.get(key)
        if candidate is None:
            candidate = attrs.get(key)
        if candidate is not None:
            try:
                height = float(candidate)
            except (TypeError, ValueError):
                height = None
            break
    if height is None or height <= 0:
        return None
    text = str(
        source.get("text")
        or source.get("text_value")
        or attrs.get("text_value")
        or data.get("text_value")
        or data.get("text")
        or ""
    )
    if not decode_cad_text(text) and "\\P" not in text:
        return None
    try:
        width_factor = float(attrs.get("width_factor") or 1.0)
    except (TypeError, ValueError):
        width_factor = 1.0
    if width_factor <= 0:
        width_factor = 1.0
    font_file, bigfont_file, style_width = _style_fonts(
        source,
        attrs,
        styles or {},
        raw_styles or {},
        raw_by_handle or {},
    )
    if style_width and abs(width_factor - 1.0) < 1e-9:
        width_factor = style_width
    try:
        rect_width = float(attrs.get("rect_width") or data.get("rect_width") or 0.0)
    except (TypeError, ValueError):
        rect_width = 0.0
    try:
        spacing_factor = float(attrs.get("linespace_factor") or 1.0)
    except (TypeError, ValueError):
        spacing_factor = 1.0
    if spacing_factor <= 0:
        spacing_factor = 1.0
    line_spacing = (
        cad_baseline_spacing(height * scale, is_mtext=True, factor=spacing_factor)
        if dxf == "MTEXT"
        else None
    )
    return {
        "text": text,
        "origin": (world[0], world[1]),
        "height": height * scale,
        "rotation": _text_rotation_deg(data, source, matrix),
        "horiz": horiz,
        "vert": vert,
        "width_factor": width_factor,
        "font_file": font_file,
        "bigfont_file": bigfont_file,
        "rect_width": rect_width * scale,
        "line_spacing": line_spacing,
        "is_mtext": dxf == "MTEXT",
    }


def _draw_cad_text(
    axis,
    *,
    text: str,
    origin: tuple[float, float],
    height: float,
    rotation_deg: float,
    horiz: int = 0,
    vert: int = 0,
    width_factor: float = 1.0,
    font_file: str = "",
    bigfont_file: str = "",
    rect_width: float = 0.0,
    line_spacing: float | None = None,
    is_mtext: bool = False,
    font_color: str = INK,
    stroke_width: float = 0.45,
    snap: bool = True,
) -> None:
    value = str(text or "")
    if not value.strip() and "\\P" not in value:
        return
    draw_cad_glyphs(
        axis,
        text=value,
        origin=origin,
        height=height,
        rotation_deg=rotation_deg,
        horiz=horiz,
        vert=vert,
        width_factor=width_factor,
        font_file=font_file,
        bigfont_file=bigfont_file,
        rect_width=rect_width,
        line_spacing=line_spacing,
        is_mtext=bool(is_mtext) or ("\\P" in value),
        ink=font_color,
        stroke_width=stroke_width,
        snap=snap,
    )


def _index_tables(
    objects: Sequence[Mapping[str, Any]],
) -> tuple[
    dict[str, Mapping[str, Any]],
    dict[str, Mapping[str, Any]],
    dict[str, Mapping[str, Any]],
    dict[str, list[Mapping[str, Any]]],
]:
    layers: dict[str, Mapping[str, Any]] = {}
    ltypes: dict[str, Mapping[str, Any]] = {}
    styles: dict[str, Mapping[str, Any]] = {}
    children: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in objects:
        dxf = str(item.get("dxf") or "")
        kind = str(item.get("object_type") or "")
        if kind == "layer" or dxf == "LAYER":
            for key in (item.get("source_id"), item.get("handle")):
                if key:
                    layers[str(key)] = item
        if dxf == "LTYPE" or item.get("class") == "LTYPE":
            for key in (item.get("source_id"), item.get("handle")):
                if key:
                    ltypes[str(key)] = item
        if dxf == "STYLE" or item.get("class") == "STYLE":
            for key in (item.get("source_id"), item.get("handle"), item.get("name")):
                if key:
                    styles[str(key)] = item
        owner = item.get("owner_ref")
        if owner:
            children[str(owner)].append(item)
    return layers, ltypes, styles, children


def _index_raw_tables(
    records: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Mapping[str, Any]], dict[str, Mapping[str, Any]], dict[str, Mapping[str, Any]]]:
    layers: dict[str, Mapping[str, Any]] = {}
    ltypes: dict[str, Mapping[str, Any]] = {}
    styles: dict[str, Mapping[str, Any]] = {}
    for record in records:
        kind = str(record.get("object") or record.get("entity") or "")
        key = _raw_handle_key(record.get("handle"))
        if not key:
            continue
        if kind == "LAYER":
            layers[key] = record
        elif kind == "LTYPE":
            ltypes[key] = record
        elif kind == "STYLE":
            styles[key] = record
            name = str(record.get("name") or "")
            if name:
                styles[name] = record
    return layers, ltypes, styles


def _style_fonts(
    source: Mapping[str, Any],
    attrs: Mapping[str, Any],
    styles: Mapping[str, Mapping[str, Any]],
    raw_styles: Mapping[str, Mapping[str, Any]],
    raw_by_handle: Mapping[str, Mapping[str, Any]],
) -> tuple[str, str, float | None]:
    refs = [
        source.get("text_style_ref"),
        source.get("style_ref"),
        attrs.get("style"),
    ]
    style: Mapping[str, Any] = {}
    for ref in refs:
        if ref is None or ref == "":
            continue
        if isinstance(ref, Mapping):
            key = str(ref.get("source_id") or ref.get("handle") or "")
        else:
            key = str(ref)
        style = styles.get(key) or styles.get(f"cad:{key}") or {}
        if not style:
            handle = _raw_handle_key(ref)
            style = raw_styles.get(handle) or raw_by_handle.get(handle) or {}
        if style:
            break
    style_attrs = style.get("attributes") if isinstance(style.get("attributes"), Mapping) else {}
    font_file = str(
        style_attrs.get("font_file") or style.get("font_file") or attrs.get("font_file") or ""
    )
    bigfont = str(
        style_attrs.get("bigfont_file") or style.get("bigfont_file") or attrs.get("bigfont_file") or ""
    )
    width = None
    try:
        if style_attrs.get("width_factor") is not None:
            width = float(style_attrs["width_factor"])
        elif style.get("width_factor") is not None:
            width = float(style["width_factor"])
    except (TypeError, ValueError):
        width = None
    return font_file, bigfont, width


def _line_width(code: Any) -> float:
    return PresenterStyle().stroke_width(code)


def _linestyle(name: str, dashes: Any = None) -> str:
    kind = _dash_kind(dashes)
    if kind:
        return kind
    raw = str(name or "").upper()
    if any(token in raw for token in ("CENTER", "DASHDOT", "DOTE", "点划")):
        return "dashdot"
    if any(token in raw for token in ("DASH", "HIDDEN", "虚")):
        return "dashed"
    return "solid"


def _dash_kind(dashes: Any) -> str | None:
    if not isinstance(dashes, Sequence) or isinstance(dashes, (str, bytes)):
        return None
    lengths: list[float] = []
    for item in dashes:
        value = item.get("length") if isinstance(item, Mapping) else item
        try:
            lengths.append(float(value))
        except (TypeError, ValueError):
            continue
    if not lengths:
        return None
    has_gap = any(item < 0.0 for item in lengths)
    has_dot = any(abs(item) < 1e-9 for item in lengths)
    if not has_gap and not has_dot:
        return "solid"
    if has_dot:
        return "dashdot"
    return "dashed"


def _world_xy(point: Any, matrix: Any) -> Point:
    world = apply_matrix(_coerce_draw_value(point), matrix)
    return (world[0], world[1])


def _paint_dimension(
    underlay: SheetUnderlay,
    facts: CadFacts,
    source: Mapping[str, Any],
    data: Mapping[str, Any],
    matrix: Any,
    _color: str,
    width: float,
    pattern: Any,
    *,
    children: Mapping[str, Sequence[Mapping[str, Any]]],
    package_objects: set[str] | None = None,
    raw_by_handle: Mapping[str, Mapping[str, Any]] | None = None,
    raw_by_ordinal: Mapping[int, Mapping[str, Any]] | None = None,
    tables: Mapping[str, Any] | None = None,
    layer_hint: str = "",
    entity_ref: str = "",
) -> None:
    """*D 子实体已在切页名单里则不再画一遍。不把 act_measurement / 隐藏字补成可见标注。"""

    block_ref = str(source.get("dimension_graphics_block_ref") or "")
    drew_children = False
    painted_child_text = False
    known = package_objects or set()
    scale = _matrix_scale(matrix)
    rotation = _matrix_rotation_deg(matrix)
    table_map = tables or {}
    for child in children.get(block_ref, ()):
        child_raw = _lookup_raw(child, raw_by_handle, raw_by_ordinal) or {}
        child = _merge_source_with_raw(child, child_raw)
        dxf = str(child.get("dxf") or child_raw.get("entity") or "")
        if dxf in {"BLOCK", "ENDBLK", "INSERT"}:
            continue
        skip = _plot_skip_reason(child, child_raw, table_map, layer_hint)
        if skip:
            if dxf in TEXT_DXF:
                painted_child_text = True
            continue
        child_id = str(child.get("source_id") or "")
        if child_id and child_id in known:
            if dxf in TEXT_DXF:
                painted_child_text = True
            drew_children = True
            continue
        geometry = facts.geometries.get(str(child.get("geometry_ref") or ""), {})
        child_data = geometry.get("data") if isinstance(geometry, Mapping) else None
        child_data = child_data if isinstance(child_data, Mapping) else {}
        child_data = _merge_draw_data(child_data, child_raw)
        if dxf == "LINE":
            endpoints = _line_world(child_data, matrix)
            if endpoints is not None:
                child_ref = _raw_handle_key(
                    child_raw.get("handle") or child.get("handle")
                ) or entity_ref
                _append_segments(
                    underlay,
                    tessellate_segment(endpoints, pattern or []),
                    width,
                    ref=child_ref,
                )
                drew_children = True
        elif dxf in {"LWPOLYLINE", "POLYLINE"}:
            if _emit_polyline(
                underlay,
                _polyline_world(child_data, matrix),
                pattern,
                width,
                ref=_raw_handle_key(child_raw.get("handle") or child.get("handle"))
                or entity_ref,
            ):
                drew_children = True
        elif dxf == "ELLIPSE":
            if _emit_polyline(
                underlay,
                _ellipse_world(child_data, matrix),
                pattern,
                width,
                ref=_raw_handle_key(child_raw.get("handle") or child.get("handle"))
                or entity_ref,
            ):
                drew_children = True
        elif dxf == "SPLINE":
            if _emit_polyline(
                underlay,
                _spline_world(child_data, matrix),
                pattern,
                width,
                ref=_raw_handle_key(child_raw.get("handle") or child.get("handle"))
                or entity_ref,
            ):
                drew_children = True
        elif dxf == "SOLID":
            corners = [
                _world_xy(child_data[key], matrix)
                for key in ("corner1", "corner2", "corner4", "corner3")
                if is_point(child_data.get(key))
            ]
            if len(corners) >= 3:
                underlay.fills.append((corners, INK))
                underlay.fill_refs.append(
                    _raw_handle_key(child_raw.get("handle") or child.get("handle"))
                    or entity_ref
                )
                drew_children = True
        elif dxf in TEXT_DXF:
            height_keys = ("text_height", "height") if dxf == "MTEXT" else ("height",)
            label = _text_label(
                child,
                child_data,
                matrix,
                scale,
                height_keys=height_keys,
            )
            if label is not None:
                if _append_label(
                    underlay,
                    label,
                    instance_id=str(child.get("source_id") or ""),
                    handle=_raw_handle_key(child_raw.get("handle") or child.get("handle")),
                ):
                    painted_child_text = True
                    drew_children = True
    added_text = False
    if not painted_child_text:
        mid = data.get("text_midpt")
        user_text = str(data.get("user_text") or "").strip()
        if is_point(mid) and user_text and user_text != "<>":
            world = _world_xy(mid, matrix)
            added_text = _append_label(
                underlay,
                {
                    "text": user_text,
                    "origin": world,
                    "height": 350.0 * scale,
                    "rotation": rotation,
                    "horiz": 1,
                    "vert": 2,
                    "width_factor": 1.0,
                },
                instance_id=str(source.get("source_id") or "") + ":dim-text",
                handle=_raw_handle_key(source.get("handle")) + ":dim-text",
            )
    if drew_children:
        underlay.counts["dimension"] += 1
        return
    start, end, def_pt = data.get("xline1_pt"), data.get("xline2_pt"), data.get("def_pt")
    if is_point(start) and is_point(end):
        a, b = _world_xy(start, matrix), _world_xy(end, matrix)
        if is_point(def_pt):
            pivot = _world_xy(def_pt, matrix)
            if abs(a[0] - b[0]) >= abs(a[1] - b[1]):
                a, b = (a[0], pivot[1]), (b[0], pivot[1])
            else:
                a, b = (pivot[0], a[1]), (pivot[0], b[1])
        _append_segments(underlay, ((a, b),), width, ref=entity_ref)
        drew_children = True
    if drew_children or added_text:
        underlay.counts["dimension"] += 1
    else:
        underlay.skipped["empty"] += 1


def _hatch_disks(
    data: Mapping[str, Any], matrix: Any, scale: float
) -> list[tuple[Point, float]]:
    disks: list[tuple[Point, float]] = []
    for path in data.get("paths") or ():
        for seg in path.get("segs") or ():
            if int(seg.get("curve_type") or 0) != 2:
                continue
            center = _coerce_draw_value(seg.get("center"))
            if not is_point(center) or seg.get("radius") is None:
                continue
            world = apply_matrix(center, matrix)
            disks.append(((world[0], world[1]), float(seg["radius"]) * scale))
    return disks
