"""Plot-visibility from DWG flags — shared by the presenter and extractors.

A plotted sheet is the evidence surface. Extractors must not treat
plot-invisible entities as evidence: entity invisible bit, ATTRIB/ATTDEF
hidden flag, layer frozen, layer off (negative color), layer not-plottable,
or the AutoCAD Defpoints leaf name.

Visibility is DWG flag semantics, not layer/block names. Defpoints is the
one name the presenter already special-cases (reserved AutoCAD non-plot
layer; xref-qualified leaf after ``$``).

Skip reason strings match the sheet presenter counters: ``invisible``,
``frozen``, ``layer_off``, ``no_plot``. Closed-bulge polylines on a no-plot
layer are revision clouds and may still plot when
``allow_noplot_closed_bulge=True``; that exception does not override
invisible / frozen / layer-off.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

LAYER_FROZEN_BIT = 1
LAYER_PLOTTABLE_BIT = 16
ATTRIB_DXF = frozenset({"ATTRIB", "ATTDEF"})
SKIP_INVISIBLE = "invisible"
SKIP_FROZEN = "frozen"
SKIP_LAYER_OFF = "layer_off"
SKIP_NO_PLOT = "no_plot"

LayerLookup = Mapping[str, Any] | Callable[[Mapping[str, Any]], Mapping[str, Any]]

__all__ = [
    "ATTRIB_DXF",
    "LAYER_FROZEN_BIT",
    "LAYER_PLOTTABLE_BIT",
    "SKIP_FROZEN",
    "SKIP_INVISIBLE",
    "SKIP_LAYER_OFF",
    "SKIP_NO_PLOT",
    "entity_invisible",
    "is_closed_bulge_loop",
    "is_non_plot_layer",
    "is_plot_visible",
    "layer_name_is_defpoints",
    "layer_suppressed",
]


def entity_invisible(raw_or_source: Mapping[str, Any] | None) -> bool:
    """DXF 60 bit0：1 为隐藏。ATTRIB/ATTDEF 另看 flags bit0.

    ``raw_or_source`` may be a LibreDWG OBJECTS row or a CAD-IR object
    (``invisible`` / ATTRIB flags may sit on the record or in ``attributes``).
    """

    if not isinstance(raw_or_source, Mapping):
        return False
    return _entity_invisible_pair(raw_or_source, raw_or_source)


def layer_name_is_defpoints(layer: str) -> bool:
    """AutoCAD reserved non-plot layer. Leaf after ``$`` xref qualifier."""

    token = str(layer or "").strip()
    if not token:
        return False
    leaf = token.rsplit("$", 1)[-1]
    return leaf.upper() == "DEFPOINTS"


def layer_suppressed(
    layer_record: Mapping[str, Any] | None,
    *,
    layer_name: str = "",
) -> str | None:
    """Return ``frozen`` / ``layer_off`` / ``no_plot``, or None if the layer plots."""

    layer = layer_record if isinstance(layer_record, Mapping) else {}
    name = str(
        layer_name
        or layer.get("name")
        or layer.get("layer_name")
        or ""
    )
    if layer_name_is_defpoints(name):
        return SKIP_NO_PLOT
    flag0 = _layer_flag0(layer)
    if flag0 is not None and flag0 & LAYER_FROZEN_BIT:
        return SKIP_FROZEN
    color_index = _layer_color_index(layer)
    if color_index is not None and color_index < 0:
        return SKIP_LAYER_OFF
    if flag0 is not None and (flag0 & LAYER_PLOTTABLE_BIT) == 0:
        return SKIP_NO_PLOT
    return None


def is_non_plot_layer(layer: str, *, flag0: int | None = None) -> bool:
    """Defpoints 默认不出图；其余看 LibreDWG ``flag0`` 的冻结 / 可出图位。"""

    if layer_name_is_defpoints(layer):
        return True
    if flag0 is None:
        return False
    bits = int(flag0)
    if bits & LAYER_FROZEN_BIT:
        return True
    return (bits & LAYER_PLOTTABLE_BIT) == 0


def is_closed_bulge_loop(dxf: str, data: Mapping[str, Any] | None) -> bool:
    """Closed bulge polyline is a revision cloud; paint even if the layer is no-plot."""

    if dxf not in {"LWPOLYLINE", "POLYLINE"}:
        return False
    payload = data if isinstance(data, Mapping) else {}
    if not payload.get("closed"):
        return False
    return any(abs(bulge) > 1e-12 for _point, bulge in _polyline_nodes(payload))


def is_plot_visible(
    entity: Mapping[str, Any] | None,
    layer_lookup: LayerLookup | None = None,
    *,
    allow_noplot_closed_bulge: bool = False,
    layer_hint: str = "",
    raw: Mapping[str, Any] | None = None,
) -> tuple[bool, str | None]:
    """Return ``(visible, skip_reason)``. ``skip_reason`` is a presenter skip key.

    ``layer_lookup`` is a presenter tables dict (``layers`` / ``raw_layers``),
    a name-or-handle → layer-record mapping, or a callable ``entity → record``.
    """

    source = entity if isinstance(entity, Mapping) else {}
    raw_record = raw if isinstance(raw, Mapping) else None
    if _entity_invisible_pair(source, raw_record):
        return False, SKIP_INVISIBLE
    layer = _resolve_layer_record(source, raw_record, layer_lookup, layer_hint)
    name = str(
        source.get("layer_name")
        or layer.get("name")
        or layer.get("layer_name")
        or layer_hint
        or ""
    )
    reason = layer_suppressed(layer, layer_name=name)
    if reason == SKIP_NO_PLOT and allow_noplot_closed_bulge:
        return True, None
    if reason:
        return False, reason
    return True, None


def _entity_invisible_pair(
    source: Mapping[str, Any],
    raw: Mapping[str, Any] | None,
) -> bool:
    """Presenter order: raw invisible, then attributes, then source; ATTRIB flags on raw then attrs."""

    attrs = source.get("attributes") if isinstance(source.get("attributes"), Mapping) else {}
    dxf = str(source.get("dxf") or (raw or {}).get("entity") or (raw or {}).get("object") or "")
    for value in ((raw or {}).get("invisible"), attrs.get("invisible"), source.get("invisible")):
        parsed = _int_or_none(value)
        if parsed is not None and parsed & 1:
            return True
        if value is True:
            return True
    if dxf in ATTRIB_DXF:
        flags = (raw or {}).get("flags")
        if flags is None:
            flags = attrs.get("flags")
        parsed = _int_or_none(flags)
        if parsed is not None and parsed & 1:
            return True
    return False


def _resolve_layer_record(
    source: Mapping[str, Any],
    raw: Mapping[str, Any] | None,
    layer_lookup: LayerLookup | None,
    layer_hint: str,
) -> Mapping[str, Any]:
    if callable(layer_lookup):
        found = layer_lookup(source)
        return found if isinstance(found, Mapping) else {}
    layers, raw_layers = _layer_pools(layer_lookup)
    refs = [source.get("layer_ref")]
    if raw is not None:
        refs.append(raw.get("layer"))
    else:
        refs.append(source.get("layer"))
    for ref in refs:
        found = _lookup_table(ref, layers, raw_layers)
        if found:
            return found
    name = str(source.get("layer_name") or layer_hint or "")
    if not name:
        return {}
    for pool in (raw_layers, layers):
        for item in pool.values():
            item_name = str(item.get("name") or item.get("layer_name") or "")
            if item_name == name:
                return item
    return {}


def _layer_pools(
    layer_lookup: Mapping[str, Any] | None,
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    if not isinstance(layer_lookup, Mapping):
        return {}, {}
    if "layers" in layer_lookup or "raw_layers" in layer_lookup:
        layers = layer_lookup.get("layers") or {}
        raw_layers = layer_lookup.get("raw_layers") or {}
        return (
            layers if isinstance(layers, Mapping) else {},
            raw_layers if isinstance(raw_layers, Mapping) else {},
        )
    return layer_lookup, {}


def _lookup_table(
    ref: Any,
    cad_ir: Mapping[str, Any],
    raw_table: Mapping[str, Any],
) -> Mapping[str, Any]:
    if ref is None or ref == "":
        return {}
    keys = [str(ref)]
    handle = _handle_key(ref)
    if handle:
        keys.extend([handle, f"cad:{handle}"])
    for key in keys:
        found = cad_ir.get(key) or raw_table.get(key)
        if isinstance(found, Mapping):
            return found
    return {}


def _handle_key(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (list, tuple)):
        if not value:
            return ""
        return _handle_key(value[-1])
    if isinstance(value, Mapping):
        for key in ("absolute", "value", "handle"):
            if key in value:
                return _handle_key(value[key])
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


def _layer_flag0(layer: Mapping[str, Any]) -> int | None:
    attrs = layer.get("attributes") if isinstance(layer.get("attributes"), Mapping) else {}
    for value in (layer.get("flag0"), attrs.get("flag0")):
        parsed = _int_or_none(value)
        if parsed is not None:
            return parsed
    return None


def _layer_color_index(layer: Mapping[str, Any]) -> int | None:
    attrs = layer.get("attributes") if isinstance(layer.get("attributes"), Mapping) else {}
    color = layer.get("color")
    if color is None:
        color = attrs.get("color")
    if isinstance(color, Mapping):
        return _int_or_none(color.get("index"))
    return _int_or_none(color)


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return int(value) if isinstance(value, bool) else None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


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
