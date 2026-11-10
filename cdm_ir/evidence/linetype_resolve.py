"""LAYER→LTYPE 解析的唯一实现。

从 ``preview.sheet_underlay._resolve_dashes`` / ``_stroke_style`` 抽出。
presenter 与 PresenterView 必须调用本模块，禁止再抄一份。
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Mapping, Sequence

from cdm_ir.dialects import get_dialect_pack
from cdm_ir.preview.dashes import cad_dash_lengths, is_continuous_pattern, scaled_pattern
from cdm_ir.preview.style import PresenterStyle
from cdm_ir.primitives.line_kind import line_kind as classify_line_kind

# 07_linetype_resolve.py 的 centerish 口径：已解析名含 CENTER/CENTRE。
# 与 line_kind() 不同：line_kind 把 DASHDOT 也收成 center，07 把 DASHDOT/DOTE 另计。
# centerish_gate / axis_xref_layers 是方言标定，不是国标门槛。读 get_dialect_pack()。
CENTERISH_METHOD = (
    "cad_ir.objects where dxf==LINE; per object (not occurrence, not INSERT-expanded); "
    "name from evidence.linetype_resolve.resolve_dashes (presenter _resolve_dashes); "
    "centerish iff 'CENTER' or 'CENTRE' in resolved name (07_linetype_resolve._class); "
    "not 10_center_count top-20 truncation"
)


def raw_handle_key(value: Any) -> str:
    """LibreDWG handle ``[code, size, value]`` → CAD-IR hex, strip leading zeros."""

    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (list, tuple)):
        if not value:
            return ""
        return raw_handle_key(value[-1])
    if isinstance(value, Mapping):
        for key in ("absolute", "value", "handle"):
            if key in value:
                return raw_handle_key(value[key])
        return ""
    if isinstance(value, int):
        return f"{value:X}" if value > 0 else ""
    text = str(value).strip().upper()
    if text.startswith("CAD:"):
        text = text[4:]
    if text.startswith("0X"):
        text = text[2:]
    try:
        number = int(text, 16)
    except ValueError:
        return ""
    return f"{number:X}" if number > 0 else ""


def lookup_table(
    ref: Any,
    cad_ir: Mapping[str, Mapping[str, Any]],
    raw_table: Mapping[str, Mapping[str, Any]],
) -> Mapping[str, Any]:
    if ref is None or ref == "":
        return {}
    keys = [str(ref)]
    handle = raw_handle_key(ref)
    if handle:
        keys.extend([handle, f"cad:{handle}"])
    for key in keys:
        found = cad_ir.get(key) or raw_table.get(key)
        if found:
            return found
    return {}


def resolve_dashes(
    source: Mapping[str, Any],
    raw: Mapping[str, Any],
    tables: Mapping[str, Any],
) -> tuple[Any, str]:
    """Return ``(dashes, ltype_name)``. Byte-compatible with sheet_underlay._resolve_dashes."""

    attrs = source.get("attributes") if isinstance(source.get("attributes"), Mapping) else {}
    if attrs.get("dashes"):
        return attrs.get("dashes"), str(source.get("linetype") or "")
    ltypes = tables.get("ltypes") or {}
    layers = tables.get("layers") or {}
    raw_ltypes = tables.get("raw_ltypes") or {}
    raw_layers = tables.get("raw_layers") or {}
    layer = layers.get(str(source.get("layer_ref") or ""), {})
    raw_layer = raw_layers.get(raw_handle_key(raw.get("layer")), {})
    refs = (
        source.get("linetype_ref"),
        raw.get("ltype"),
        layer.get("linetype_ref"),
        raw_layer.get("ltype"),
    )
    for ref in refs:
        ltype = lookup_table(ref, ltypes, raw_ltypes)
        if not ltype:
            continue
        ltype_attrs = ltype.get("attributes") if isinstance(ltype.get("attributes"), Mapping) else {}
        dashes = ltype.get("dashes") or ltype_attrs.get("dashes")
        name = str(ltype.get("name") or ltype_attrs.get("name") or "")
        return dashes, name
    return None, ""


def resolve_dashes_source(
    source: Mapping[str, Any],
    raw: Mapping[str, Any],
    tables: Mapping[str, Any],
) -> str:
    """Which ref supplied the name: entity / byblock / layer / continuous_default."""

    attrs = source.get("attributes") if isinstance(source.get("attributes"), Mapping) else {}
    if attrs.get("dashes"):
        return "entity"
    ltypes = tables.get("ltypes") or {}
    layers = tables.get("layers") or {}
    raw_ltypes = tables.get("raw_ltypes") or {}
    raw_layers = tables.get("raw_layers") or {}
    layer = layers.get(str(source.get("layer_ref") or ""), {})
    raw_layer = raw_layers.get(raw_handle_key(raw.get("layer")), {})
    tagged = (
        (source.get("linetype_ref"), "entity"),
        (raw.get("ltype"), "entity"),
        (layer.get("linetype_ref"), "layer"),
        (raw_layer.get("ltype"), "layer"),
    )
    for ref, origin in tagged:
        ltype = lookup_table(ref, ltypes, raw_ltypes)
        if not ltype:
            continue
        ltype_attrs = ltype.get("attributes") if isinstance(ltype.get("attributes"), Mapping) else {}
        name = str(ltype.get("name") or ltype_attrs.get("name") or "").upper()
        if name == "BYBLOCK":
            return "byblock"
        return origin
    return "continuous_default"


def stroke_style(
    source: Mapping[str, Any],
    raw: Mapping[str, Any],
    tables: Mapping[str, Any],
) -> tuple[float, list[float] | None]:
    """线宽 + 图面单位 dash 序列。连续线 pattern 为 None。"""

    attrs = source.get("attributes") if isinstance(source.get("attributes"), Mapping) else {}
    layers = tables["layers"]
    layer = layers.get(str(source.get("layer_ref") or ""), {})
    layer_attrs = layer.get("attributes") if isinstance(layer.get("attributes"), Mapping) else {}
    linewt = attrs.get("linewt")
    if linewt in (None, 0, 29):
        linewt = raw.get("linewt") if raw.get("linewt") not in (None, 0, 29) else layer_attrs.get("linewt")
    dashes, ltype_name = resolve_dashes(source, raw, tables)
    try:
        entity_scale = float(attrs.get("ltype_scale") or raw.get("ltype_scale") or 1.0)
    except (TypeError, ValueError):
        entity_scale = 1.0
    if entity_scale <= 0:
        entity_scale = 1.0
    drawing_scale = float(tables.get("drawing_ltscale") or 1.0)
    if drawing_scale <= 0:
        drawing_scale = 1.0
    presenter = tables.get("presenter") or PresenterStyle()
    width = presenter.stroke_width(linewt)
    if is_continuous_pattern(dashes, ltype_name):
        return width, None
    return width, scaled_pattern(dashes, drawing_scale * entity_scale)


def resolved_linetype(
    source: Mapping[str, Any],
    raw: Mapping[str, Any],
    tables: Mapping[str, Any],
) -> dict[str, Any]:
    dashes, name = resolve_dashes(source, raw, tables)
    origin = resolve_dashes_source(source, raw, tables)
    lengths = cad_dash_lengths(dashes)
    kind = classify_line_kind(name) if name else "solid"
    return {
        "name": name,
        "source": origin,
        "dashes": lengths,
        "line_kind": kind,
    }


def is_centerish_name(name: str) -> bool:
    """07_linetype_resolve._class centerish：字面含 CENTER/CENTRE。"""

    upper = str(name or "").upper()
    return "CENTER" in upper or "CENTRE" in upper


def count_centerish_line_objects(
    objects: Sequence[Mapping[str, Any]],
    raw_by_handle: Mapping[str, Mapping[str, Any]],
    tables: Mapping[str, Any],
) -> dict[str, Any]:
    """Presenter-style 07 口径：CAD-IR LINE 对象表，一条对象计一次。"""

    classes: Counter[str] = Counter()
    axis_layer_names: Counter[str] = Counter()
    axis_layer_center_handles: list[str] = []
    axis_xref_layers = get_dialect_pack().axis_xref_layers
    axis_layer_center_name = axis_xref_layers[0] if axis_xref_layers else ""
    n_line = 0
    line_kind_center = 0
    axis_layer_line_kind_center = 0
    for obj in objects:
        if obj.get("dxf") != "LINE":
            continue
        n_line += 1
        handle = raw_handle_key(obj.get("handle"))
        raw = raw_by_handle.get(handle) or {}
        _dashes, name = resolve_dashes(obj, raw, tables)
        if is_centerish_name(name):
            classes["centerish"] += 1
        elif "DASHDOT" in name.upper() or "DOTE" in name.upper():
            classes["dote_dashdot"] += 1
        elif "DASH" in name.upper() or "HIDDEN" in name.upper():
            classes["dashed_hidden"] += 1
        elif "CONTIN" in name.upper():
            classes["continuous"] += 1
        elif str(name).startswith("<"):
            classes["unresolved_or_special"] += 1
        else:
            classes["other"] += 1
        if classify_line_kind(name) == "center":
            line_kind_center += 1
        layer_name = str(obj.get("layer_name") or "")
        if "AXIS" in layer_name.upper() or "轴" in layer_name:
            axis_layer_names[name or "<unresolved>"] += 1
        if name in axis_xref_layers:
            axis_layer_center_handles.append(handle)
            if classify_line_kind(name) == "center":
                axis_layer_line_kind_center += 1
    return {
        "method": CENTERISH_METHOD,
        "n_line": n_line,
        "centerish": int(classes.get("centerish", 0)),
        "line_kind_center": line_kind_center,
        "classes": dict(classes),
        "axis_layer_resolved": dict(axis_layer_names),
        "axis_layer_center_name": axis_layer_center_name,
        "axis_layer_center_count": len(axis_layer_center_handles),
        "axis_layer_line_kind_center": axis_layer_line_kind_center,
        "axis_layer_center_handles": axis_layer_center_handles,
    }


# Re-export names the presenter historically used.
_resolve_dashes = resolve_dashes
_stroke_style = stroke_style
_lookup_table = lookup_table
_raw_handle_key = raw_handle_key
