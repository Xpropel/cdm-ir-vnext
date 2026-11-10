"""尺寸用途：开间 / 构件尺寸 / 定位偏移 / 立面链 / 详图对象。

对不上就 unclassified，不猜。宿主引用只写耐久身份键，不用列表下标。
装配边只投影已分类且有身份键的尺；unclassified / 仅 host_index 不产 bound。
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from typing import Any, Mapping, Sequence

from cdm_ir.spatial.axis_geometry import is_point


AXIS_SNAP_TOL_MM = 200.0
HOST_EDGE_TOL_MM = 80.0
STOREY_HEIGHT_TOL_MM = 50.0

DIMENSION_USAGES = frozenset(
    {
        "axis_bay",
        "object_size",
        "offset",
        "elevation_chain",
        "detail_object_size",
        "unclassified",
    }
)
HOST_KINDS = frozenset({"polygon", "beam", "wall_leaf", "window", "segment"})
CLASSIFIED_USAGES = frozenset(DIMENSION_USAGES - {"unclassified"})
AXIS_BAY_USAGE = "axis_bay"
EDGE_USAGES = frozenset({"object_size", "offset"})
DIMENSION_EDGE_PROJECTS_FROM = "components/dimension_extractor/observations.jsonl"


def classify_dimensions(
    dimensions: Sequence[Mapping[str, Any]],
    detection: Mapping[str, Any] | None,
    hosts: Sequence[Mapping[str, Any]] | None = None,
    *,
    sheet_kind: str | None = None,
    storey_heights: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    numeric = _axis_positions(detection, "numeric_axes") if detection else []
    letter = _axis_positions(detection, "letter_axes") if detection else []
    host_list = [host for host in (hosts or ()) if _host_identity_ref(host) is not None]
    kind = str(sheet_kind or "plan")
    heights = list(storey_heights or ())
    chain_sizes = Counter(str(item.get("chain_id") or "") for item in dimensions)
    result: list[dict[str, Any]] = []
    for item in dimensions:
        record = dict(item)
        start = record.get("start")
        end = record.get("end")
        if not (is_point(start) and is_point(end)):
            record["usage"] = "unclassified"
            result.append(record)
            continue
        a = (float(start[0]), float(start[1]))
        b = (float(end[0]), float(end[1]))
        orientation = str(record.get("orientation") or "")
        start_axis = _snap_axis(a, numeric, letter, orientation)
        end_axis = _snap_axis(b, numeric, letter, orientation)
        start_host = _snap_host(a, host_list)
        end_host = _snap_host(b, host_list)
        usage = "unclassified"
        refs: dict[str, Any] | None = None
        if kind == "elevation" and orientation == "v":
            usage = "elevation_chain"
            refs = _elevation_refs(record, chain_sizes, heights)
        elif (
            kind != "detail"
            and start_axis
            and end_axis
            and start_axis.get("family") == end_axis.get("family")
            and _axis_key(start_axis) != _axis_key(end_axis)
        ):
            usage = "axis_bay"
            refs = {
                "start_axis": _axis_ref(start_axis),
                "end_axis": _axis_ref(end_axis),
                "adjacent": _axes_adjacent(start_axis, end_axis),
            }
        elif start_host is not None and _same_host(start_host, end_host):
            if _value_fits_host(record.get("value"), start_host):
                usage = "detail_object_size" if kind == "detail" else "object_size"
                refs = {"host": _host_identity_ref(start_host)}
        elif (
            kind != "detail"
            and ((start_axis and end_host is not None) or (end_axis and start_host is not None))
        ):
            host = end_host if start_axis else start_host
            axis = start_axis or end_axis
            host_ref = _host_identity_ref(host) if host is not None else None
            if host_ref is not None and axis is not None:
                usage = "offset"
                refs = {"axis": _axis_ref(axis), "host": host_ref}
        record["usage"] = usage
        if refs:
            record["usage_refs"] = refs
        elif "usage_refs" in record:
            del record["usage_refs"]
        if usage in CLASSIFIED_USAGES:
            record["corroborated_by"] = usage
        result.append(record)
    return result


def _axis_positions(detection: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    family = "numeric" if key.startswith("numeric") else "letter"
    labels_key = "numeric_labels" if family == "numeric" else "letter_labels"
    labels = detection.get(labels_key) or []
    for index, axis in enumerate(detection.get(key) or []):
        if not isinstance(axis, Mapping):
            continue
        midpoint = axis.get("midpoint")
        if not is_point(midpoint):
            continue
        geometry = axis.get("geometry_ref") if isinstance(axis.get("geometry_ref"), Mapping) else {}
        result.append(
            {
                "family": family,
                "index": index,
                "x": float(midpoint[0]),
                "y": float(midpoint[1]),
                "label": labels[index] if index < len(labels) else None,
                "source_record_id": geometry.get("source_record_id"),
                "occurrence_id": geometry.get("occurrence_id"),
            }
        )
    return result


def _snap_axis(
    point: tuple[float, float],
    numeric: Sequence[Mapping[str, Any]],
    letter: Sequence[Mapping[str, Any]],
    orientation: str = "",
) -> dict[str, Any] | None:
    """横尺寸只对数字轴，竖尺寸只对字母轴。禁止跨族凑成开间。"""

    best: tuple[float, dict[str, Any]] | None = None
    if orientation != "v":
        for axis in numeric:
            error = abs(point[0] - float(axis["x"]))
            if error <= AXIS_SNAP_TOL_MM and (best is None or error < best[0]):
                best = (error, dict(axis))
    if orientation != "h":
        for axis in letter:
            error = abs(point[1] - float(axis["y"]))
            if error <= AXIS_SNAP_TOL_MM and (best is None or error < best[0]):
                best = (error, dict(axis))
    return None if best is None else best[1]


def _snap_host(point: tuple[float, float], hosts: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    for host in hosts:
        edges = host.get("edges") or ()
        hits = 0
        for edge in edges:
            if not isinstance(edge, Sequence) or len(edge) != 2:
                continue
            if _point_to_edge(point, edge[0], edge[1]) <= HOST_EDGE_TOL_MM:
                hits += 1
        if not hits:
            continue
        box = host.get("bbox")
        if box and not _point_in_padded_box(point, box, HOST_EDGE_TOL_MM):
            continue
        return dict(host)
    return None


def _point_to_edge(point: tuple[float, float], start: Sequence[float], end: Sequence[float]) -> float:
    dx = float(end[0]) - float(start[0])
    dy = float(end[1]) - float(start[1])
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return math.hypot(point[0] - float(start[0]), point[1] - float(start[1]))
    along = ((point[0] - float(start[0])) * dx + (point[1] - float(start[1])) * dy) / (length * length)
    along = min(1.0, max(0.0, along))
    closest = (float(start[0]) + dx * along, float(start[1]) + dy * along)
    return math.hypot(point[0] - closest[0], point[1] - closest[1])


def _point_in_padded_box(
    point: tuple[float, float],
    box: Sequence[float],
    pad: float,
) -> bool:
    return (
        box[0] - pad <= point[0] <= box[2] + pad
        and box[1] - pad <= point[1] <= box[3] + pad
    )


def _host_identity_ref(host: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if host is None:
        return None
    source = str(host.get("source_record_id") or "").strip()
    occurrence = str(host.get("occurrence_id") or "").strip()
    if not source or not occurrence:
        return None
    ref: dict[str, Any] = {
        "source_record_id": source,
        "occurrence_id": occurrence,
    }
    kind = str(host.get("host_kind") or host.get("kind") or "").strip()
    if kind:
        ref["host_kind"] = kind
    pair_source = str(host.get("pair_source_record_id") or "").strip()
    pair_occ = str(host.get("pair_occurrence_id") or "").strip()
    if pair_source and pair_occ:
        ref["pair_source_record_id"] = pair_source
        ref["pair_occurrence_id"] = pair_occ
    return ref


def _same_host(first: Mapping[str, Any] | None, second: Mapping[str, Any] | None) -> bool:
    left = _host_identity_ref(first)
    right = _host_identity_ref(second)
    if left is None or right is None:
        return False
    return (
        left["source_record_id"] == right["source_record_id"]
        and left["occurrence_id"] == right["occurrence_id"]
    )


def _axis_ref(axis: Mapping[str, Any]) -> dict[str, Any]:
    ref: dict[str, Any] = {
        "family": axis.get("family"),
        "label": axis.get("label"),
    }
    source = str(axis.get("source_record_id") or "").strip()
    occurrence = str(axis.get("occurrence_id") or "").strip()
    if source:
        ref["source_record_id"] = source
    if occurrence:
        ref["occurrence_id"] = occurrence
    return ref


def _axis_key(axis: Mapping[str, Any]) -> tuple[Any, ...]:
    source = str(axis.get("source_record_id") or "")
    occurrence = str(axis.get("occurrence_id") or "")
    if source or occurrence:
        return (axis.get("family"), source, occurrence)
    return (axis.get("family"), axis.get("index"), axis.get("label"))


def _axes_adjacent(start: Mapping[str, Any], end: Mapping[str, Any]) -> bool:
    try:
        return abs(int(start["index"]) - int(end["index"])) == 1
    except (KeyError, TypeError, ValueError):
        return False


def _value_fits_host(value: Any, host: Mapping[str, Any]) -> bool:
    """墙厚 / 窗宽必须对上边长；柱框与梁带仍只认两端同宿主。"""

    kind = str(host.get("host_kind") or host.get("kind") or "")
    try:
        number = float(value)
    except (TypeError, ValueError):
        return kind not in {"wall_leaf", "window"}
    if kind == "wall_leaf":
        thickness = host.get("thickness")
        return thickness is not None and abs(number - float(thickness)) <= HOST_EDGE_TOL_MM
    if kind == "window":
        span = host.get("span")
        thickness = host.get("thickness")
        if span is not None and abs(number - float(span)) <= HOST_EDGE_TOL_MM:
            return True
        if thickness is not None and abs(number - float(thickness)) <= HOST_EDGE_TOL_MM:
            return True
        return False
    return True


def _elevation_refs(
    record: Mapping[str, Any],
    chain_sizes: Mapping[str, int],
    heights: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    refs: dict[str, Any] = {"sheet_kind": "elevation"}
    chain_id = str(record.get("chain_id") or "")
    if chain_id:
        refs["chain_id"] = chain_id
        refs["chain_size"] = int(chain_sizes.get(chain_id) or 0)
    try:
        value = float(record.get("value"))
    except (TypeError, ValueError):
        return refs
    matched = [
        {
            "label": item.get("label"),
            "height_m": item.get("height_m"),
            "source": item.get("source"),
        }
        for item in heights
        if item.get("height_mm") is not None
        and abs(value - float(item["height_mm"])) <= STOREY_HEIGHT_TOL_MM
    ]
    if matched:
        refs["storey"] = matched[0]
    return refs


def emit_dimension_assembly_edges(
    dimensions: Sequence[Mapping[str, Any]],
    *,
    revision: str,
    drawing_number: str = "",
    producer: str = "dimension_extractor",
) -> list[dict[str, Any]]:
    """投影已分类且有身份键的尺。unclassified / 仅 host_index 不产 bound。"""

    edges: list[dict[str, Any]] = []
    drawing = str(drawing_number or "").strip().upper()
    for item in dimensions:
        if not isinstance(item, Mapping):
            continue
        edges.extend(
            _emit_one_dimension_edge(
                item,
                revision=revision,
                drawing=drawing,
                producer=producer,
            )
        )
    return edges


def _emit_one_dimension_edge(
    record: Mapping[str, Any],
    *,
    revision: str,
    drawing: str,
    producer: str,
) -> list[dict[str, Any]]:
    usage = str(record.get("usage") or "")
    if usage not in {AXIS_BAY_USAGE} | EDGE_USAGES:
        return []
    refs = record.get("usage_refs")
    if not isinstance(refs, Mapping):
        return []
    left = _dimension_endpoint(record, drawing)
    if left is None:
        return []
    if usage == AXIS_BAY_USAGE:
        start = _axis_identity(refs.get("start_axis"))
        end = _axis_identity(refs.get("end_axis"))
        if start is None or end is None:
            return []
        return [
            _dimension_edge(
                revision=revision,
                edge_type="dimension_to_axis",
                left=left,
                right=_endpoint("axis", start, drawing),
                evidence=(
                    left.get("source_record_id"),
                    left.get("occurrence_id"),
                    start["source_record_id"],
                    start["occurrence_id"],
                    end["source_record_id"],
                    end["occurrence_id"],
                ),
                producer=producer,
                drawing=drawing,
                usage=usage,
                end_axis=_endpoint("axis", end, drawing),
            )
        ]
    host = _host_identity(refs.get("host"))
    if host is None:
        return []
    extra: dict[str, Any] = {"usage": usage}
    axis = _axis_identity(refs.get("axis"))
    if axis is not None:
        extra["axis"] = _endpoint("axis", axis, drawing)
    evidence = [
        left.get("source_record_id"),
        left.get("occurrence_id"),
        host["source_record_id"],
        host["occurrence_id"],
        host.get("pair_source_record_id"),
        host.get("pair_occurrence_id"),
    ]
    if axis is not None:
        evidence.extend((axis["source_record_id"], axis["occurrence_id"]))
    return [
        _dimension_edge(
            revision=revision,
            edge_type="dimension_to_edge",
            left=left,
            right=_endpoint("edge", host, drawing),
            evidence=evidence,
            producer=producer,
            drawing=drawing,
            **extra,
        )
    ]


def _dimension_endpoint(record: Mapping[str, Any], drawing: str) -> dict[str, Any] | None:
    source = str(record.get("source_record_id") or "").strip()
    occurrence = str(record.get("occurrence_id") or "").strip()
    if not source or not occurrence:
        return None
    payload = {
        "role": "dimension",
        "source_record_id": source,
        "occurrence_id": occurrence,
    }
    if drawing:
        payload["drawing_number"] = drawing
    return payload


def _axis_identity(ref: Any) -> dict[str, Any] | None:
    if not isinstance(ref, Mapping):
        return None
    source = str(ref.get("source_record_id") or "").strip()
    occurrence = str(ref.get("occurrence_id") or "").strip()
    if not source or not occurrence:
        return None
    payload: dict[str, Any] = {
        "source_record_id": source,
        "occurrence_id": occurrence,
    }
    family = str(ref.get("family") or "").strip()
    if family:
        payload["family"] = family
    if "label" in ref and ref.get("label") is not None:
        payload["label"] = ref.get("label")
    return payload


def _host_identity(ref: Any) -> dict[str, Any] | None:
    if not isinstance(ref, Mapping):
        return None
    source = str(ref.get("source_record_id") or "").strip()
    occurrence = str(ref.get("occurrence_id") or "").strip()
    if not source or not occurrence:
        return None
    payload: dict[str, Any] = {
        "source_record_id": source,
        "occurrence_id": occurrence,
    }
    kind = str(ref.get("host_kind") or ref.get("kind") or "").strip()
    if kind:
        payload["host_kind"] = kind
    pair_source = str(ref.get("pair_source_record_id") or "").strip()
    pair_occ = str(ref.get("pair_occurrence_id") or "").strip()
    if pair_source and pair_occ:
        payload["pair_source_record_id"] = pair_source
        payload["pair_occurrence_id"] = pair_occ
    return payload


def _endpoint(role: str, identity: Mapping[str, Any], drawing: str) -> dict[str, Any]:
    payload: dict[str, Any] = {"role": role}
    for key in (
        "source_record_id",
        "occurrence_id",
        "host_kind",
        "family",
        "pair_source_record_id",
        "pair_occurrence_id",
    ):
        value = identity.get(key)
        if isinstance(value, str) and value.strip():
            payload[key] = value.strip()
    if "label" in identity and identity.get("label") is not None:
        payload["label"] = identity.get("label")
    if drawing:
        payload["drawing_number"] = drawing
    return payload


def _dimension_edge(
    *,
    revision: str,
    edge_type: str,
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    evidence: Sequence[Any],
    producer: str,
    drawing: str,
    **extra: Any,
) -> dict[str, Any]:
    from cdm_ir.assembly.view import SCHEMA_ID, SCHEMA_VERSION, validate_assembly_edge

    digest = _dimension_edge_digest(edge_type, left, right, extra.get("usage"), extra.get("end_axis"))
    refs: list[str] = []
    for item in evidence:
        text = str(item or "").strip()
        if text.startswith(("source-record:", "occurrence:", "candidate-group:")) and text not in refs:
            refs.append(text)
    payload: dict[str, Any] = {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "edge_id": f"assembly-edge:{revision}:{edge_type}:{digest}",
        "edge_type": edge_type,
        "left": dict(left),
        "right": dict(right),
        "basis": "object_end_unique",
        "status": "bound",
        "producer": producer,
        "drawing_numbers": [drawing] if drawing else [],
        "evidence_refs": refs,
        "role": "projection",
        "projects_from": DIMENSION_EDGE_PROJECTS_FROM,
    }
    for key, value in extra.items():
        if value is not None and value != "":
            payload[key] = value
    validate_assembly_edge(payload)
    return payload


def _dimension_edge_digest(
    edge_type: str,
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    *extra: Any,
) -> str:
    parts = [edge_type]
    for endpoint in (left, right):
        for key in (
            "role",
            "source_record_id",
            "occurrence_id",
            "candidate_group_id",
            "drawing_number",
            "storey_id",
        ):
            parts.append(str(endpoint.get(key) or ""))
    for item in extra:
        if isinstance(item, Mapping):
            parts.append(str(item.get("source_record_id") or ""))
            parts.append(str(item.get("occurrence_id") or ""))
        else:
            parts.append(str(item or ""))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12]
