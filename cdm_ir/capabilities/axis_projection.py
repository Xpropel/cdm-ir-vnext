"""Project compiler-island resolved axis families into Ground-shaped sources."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from cdm_ir.capabilities.cad_entity import cad_entity_key, handle_from_ref
from cdm_ir.spatial.axis_geometry import bbox, classify_axis_label


_RESOLVED_STATUSES = frozenset({
    "resolved", "resolved_subset", "resolved_inherited", "resolved_local",
    "labelled", "families_formed", "aligned",
})
_OBSERVED_LABEL_STATUS = "observed_axis_text"
_SLOT_LABEL_STATUS = "consensus_slot_label"
_ORDINAL_LABEL_STATUS = "provisional_spatial_order"


def load_compiler_axis_sources(port: Any) -> list[dict[str, Any]]:
    """Read already-resolved axis families. No YOLO, no LLM.

    A page whose index circles were never recognised carries null labels, so
    the label comes from the cross-sheet consensus instead: the view's
    ``*_ref_indices`` say which reference slot each local axis fell into, and
    the resolved grid names those slots. Every fact records which of the two
    the label came from; a consensus slot label is never dressed up as text
    somebody actually read off the drawing.
    """

    rows_fn = getattr(port, "axis_family_rows", None)
    rows = list(rows_fn() or []) if callable(rows_fn) else []
    assembly_fn = getattr(port, "axis_assembly", None)
    assembly = dict(assembly_fn() or {}) if callable(assembly_fn) else {}
    views = assembly.get("views") if isinstance(assembly.get("views"), Mapping) else {}
    consensus = assembly.get("consensus")
    fits = (
        consensus.get("fits")
        if isinstance(consensus, Mapping) and isinstance(consensus.get("fits"), Mapping)
        else {}
    )
    reference = _reference_labels(port)
    sources: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        view_key = str(row.get("view_ref") or "").strip()
        drawing = (
            str(row.get("drawing_number") or row.get("drawing_id") or "").strip()
            or _sheet_token(view_key)
        )
        view_state = _lookup(views, view_key, drawing)
        status = str(view_state.get("status") or row.get("status") or "").strip()
        numeric = [item for item in (row.get("numeric_axes") or ()) if isinstance(item, Mapping)]
        letter = [item for item in (row.get("letter_axes") or ()) if isinstance(item, Mapping)]
        if status not in _RESOLVED_STATUSES and not (len(numeric) >= 2 and len(letter) >= 2):
            continue
        if len(numeric) < 2 or len(letter) < 2:
            continue
        n_labels = list(row.get("numeric_labels") or [])
        l_labels = list(row.get("letter_labels") or [])
        n_refs = list(row.get("numeric_label_refs") or [])
        l_refs = list(row.get("letter_label_refs") or [])
        n_states = list(row.get("numeric_label_states") or [])
        l_states = list(row.get("letter_label_states") or [])
        if _lookup(fits, view_key, drawing).get("swapped"):
            # The assembly read this page's letter axes as the numeric family,
            # and its slot maps are indexed against that reading.
            numeric, letter = letter, numeric
            n_labels, l_labels = l_labels, n_labels
            n_refs, l_refs = l_refs, n_refs
            n_states, l_states = l_states, n_states
        for family, axes, labels, refs, states, slot_key in (
            ("numeric", numeric, n_labels, n_refs, n_states, "numeric_ref_indices"),
            ("letter", letter, l_labels, l_refs, l_states, "letter_ref_indices"),
        ):
            slots = list(view_state.get(slot_key) or ())
            for index, axis in enumerate(axes):
                label = labels[index] if index < len(labels) else None
                label_status = _OBSERVED_LABEL_STATUS
                label_refs = refs[index] if index < len(refs) else None
                read_as = str(states[index] or "") if index < len(states) else ""
                if not str(label or "").strip():
                    label, label_status = _slot_label(reference, family, slots, index)
                    label_refs = None
                    read_as = ""
                source = _source_from_member(
                    axis,
                    label=label,
                    family=family,
                    drawing_id=drawing,
                    row=row,
                    label_status=label_status,
                    label_refs=label_refs if isinstance(label_refs, Mapping) else None,
                    read_as=read_as,
                )
                if source is not None:
                    sources.append(source)
    return sources


def _sheet_token(view_ref: str) -> str:
    """Sheet id out of ``view:{revision}:{sheet}:{role}``.

    A set whose title blocks carry no number leaves every observation with an
    empty drawing_number, and the sheet census then advertises this same token
    (the package filename) as the drawing id.
    """

    parts = view_ref.split(":")
    return parts[2].strip() if len(parts) >= 4 else ""


def _lookup(table: Mapping[str, Any], *keys: str) -> Mapping[str, Any]:
    for key in keys:
        if not key:
            continue
        found = table.get(key)
        if isinstance(found, Mapping):
            return found
    return {}


def _slot_label(
    reference: Mapping[str, Sequence[str]],
    family: str,
    slots: Sequence[Any],
    index: int,
) -> tuple[str | None, str]:
    """Name one unlabelled axis after the consensus slot it aligned to."""

    if index >= len(slots):
        return None, ""
    slot = slots[index]
    if not isinstance(slot, int) or isinstance(slot, bool) or slot < 0:
        return None, ""
    named = reference.get(family) or ()
    if slot < len(named):
        return named[slot], _SLOT_LABEL_STATUS
    # Same fallback the grid builder uses when no slot carries observed text.
    ordinal = str(slot + 1) if family == "numeric" else _letter_label(slot)
    return ordinal, _ORDINAL_LABEL_STATUS


def _reference_labels(port: Any) -> dict[str, list[str]]:
    """Slot-ordered axis names from the resolved grid, per family."""

    rows_fn = getattr(port, "grid_axis_rows", None)
    rows = list(rows_fn() or []) if callable(rows_fn) else []
    ordered: dict[str, list[tuple[bool, float, int, str]]] = {"numeric": [], "letter": []}
    for order, row in enumerate(rows):
        if not isinstance(row, Mapping):
            continue
        if str(row.get("object_type") or "GridAxis") != "GridAxis":
            continue
        family = str(row.get("axis_family") or "").strip()
        label = str(row.get("label") or "").strip()
        if family not in ordered or not label:
            continue
        try:
            position = float(row.get("position"))
        except (TypeError, ValueError):
            ordered[family].append((True, 0.0, order, label))
            continue
        ordered[family].append((False, position, order, label))
    return {
        family: [item[3] for item in sorted(items)]
        for family, items in ordered.items()
    }


def _letter_label(index: int) -> str:
    result = ""
    value = index + 1
    while value:
        value, remainder = divmod(value - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _source_from_member(
    axis: Mapping[str, Any],
    *,
    label: Any,
    family: str,
    drawing_id: str,
    row: Mapping[str, Any],
    label_status: str = "",
    label_refs: Mapping[str, Any] | None = None,
    read_as: str = "",
) -> dict[str, Any] | None:
    text = str(label or axis.get("label") or "").strip()
    classified = classify_axis_label(text) if text else None
    if classified:
        text, family = classified[0], classified[1]
    if not text:
        return None
    box = _member_bbox(axis)
    handle = _member_handle(axis)
    cad = cad_entity_key(drawing_id, handle)
    geometry = axis.get("geometry_ref") if isinstance(axis.get("geometry_ref"), Mapping) else {}
    compiler_ref = str(
        geometry.get("source_record_id")
        or axis.get("source_record_id")
        or ""
    )
    status = label_status or _OBSERVED_LABEL_STATUS
    label_source = _label_source(label_refs, drawing_id, read_as)
    value: dict[str, Any] = {
        "label": text,
        "family": family,
        "bbox": box,
        "cad_entity": cad,
        "drawing_id": drawing_id,
        "label_status": status,
    }
    if label_source is not None:
        value["label_source"] = label_source
    return {
        "source_ref": compiler_ref or f"compiler:axis:{drawing_id}:{family}:{text}",
        "label": text,
        "family": family or "unknown",
        "bbox": box,
        "kind": "axis_source",
        "drawing_id": drawing_id,
        "cad_entity": cad,
        "handle": handle,
        "label_status": status,
        "label_source": label_source,
        "record": {
            "fact_kind": "axis_source",
            "evidence_class": "axis",
            "source_revision_hash": str(row.get("revision_key") or ""),
            "scope": {"drawing_ref": f"drawing:{drawing_id}"} if drawing_id else {},
            "value": dict(value),
        },
    }


def _label_source(
    label_refs: Mapping[str, Any] | None,
    drawing_id: str,
    read_as: str,
) -> dict[str, Any] | None:
    """名字读自哪个轴号圈：圈实体、圈内文字、以及读它的方式。

    没有圈就没有这一节。名字仍然可能是对的（天正私有流直读、跨页传号），
    但那不是「图上这个圈这么写的」，两者在事实里必须分得开。
    """

    if not isinstance(label_refs, Mapping):
        return None
    circle = str(label_refs.get("circle_ref") or "")
    text_ref = str(label_refs.get("text_ref") or "")
    if not circle and not text_ref:
        return None
    source: dict[str, Any] = {"read_from": str(label_refs.get("kind") or "axis_bubble")}
    if read_as:
        source["evidence_state"] = read_as
    if circle:
        source["circle_ref"] = circle
        handle = handle_from_ref(circle)
        if handle:
            source["circle_handle"] = handle
            source["circle_cad_entity"] = cad_entity_key(drawing_id, handle)
    if text_ref:
        source["text_ref"] = text_ref
        handle = handle_from_ref(text_ref)
        if handle:
            source["text_handle"] = handle
            source["text_cad_entity"] = cad_entity_key(drawing_id, handle)
    return source


def _member_bbox(axis: Mapping[str, Any]) -> list[float] | None:
    box = bbox(axis.get("bbox") or axis.get("extents"))
    if box is not None:
        return list(box)
    geometry = axis.get("geometry_ref") if isinstance(axis.get("geometry_ref"), Mapping) else {}
    start = axis.get("start") or geometry.get("start")
    end = axis.get("end") or geometry.get("end")
    if isinstance(start, Sequence) and isinstance(end, Sequence) and len(start) >= 2 and len(end) >= 2:
        try:
            xs = (float(start[0]), float(end[0]))
            ys = (float(start[1]), float(end[1]))
            return [min(xs), min(ys), max(xs), max(ys)]
        except (TypeError, ValueError):
            return None
    mid = axis.get("midpoint")
    if isinstance(mid, Sequence) and len(mid) >= 2:
        try:
            x, y = float(mid[0]), float(mid[1])
            return [x, y, x, y]
        except (TypeError, ValueError):
            return None
    return None


def _member_handle(axis: Mapping[str, Any]) -> str | None:
    geometry = axis.get("geometry_ref") if isinstance(axis.get("geometry_ref"), Mapping) else {}
    for raw in (
        axis.get("handle"),
        geometry.get("handle"),
        axis.get("source_record_id"),
        geometry.get("source_record_id"),
    ):
        found = handle_from_ref(raw) if raw and ":" in str(raw) else (str(raw).strip() if raw else "")
        if found:
            return found
    return None


__all__ = ["load_compiler_axis_sources"]
