"""身份观察 → 效果展示器：只读已写出的几何字段，不改识别。"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from cdm_ir.spatial.axis_geometry import bbox as as_bbox
from cdm_ir.spatial.axis_geometry import is_point

BEAM_MARK_BASIS = "leader_line_bound_pingfa_annotation"


def candidate_records(observation: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    rows = observation.get("candidates")
    if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes)):
        return [item for item in rows if isinstance(item, Mapping)]
    if observation.get("candidate_kind"):
        return [observation]
    return []


def records_of(
    observation: Mapping[str, Any],
    kinds: Sequence[str],
) -> list[Mapping[str, Any]]:
    wanted = set(kinds)
    return [
        item
        for item in candidate_records(observation)
        if str(item.get("candidate_kind") or "") in wanted
    ]


def identity_of(record: Mapping[str, Any]) -> Mapping[str, Any]:
    identity = record.get("identity")
    return identity if isinstance(identity, Mapping) else {}


def view_origin(observation: Mapping[str, Any]) -> tuple[float, float] | None:
    raw = observation.get("view_origin")
    point = as_xy(raw)
    if point is not None:
        return point
    transform = observation.get("view_transform")
    if not isinstance(transform, Mapping):
        return None
    payload = (
        transform.get("transform")
        if isinstance(transform.get("transform"), Mapping)
        else transform
    )
    if not isinstance(payload, Mapping):
        return None
    return as_xy(payload.get("view_origin"))


def needs_transform(record: Mapping[str, Any]) -> bool:
    source = str(record.get("source_coordinate_frame_ref") or "")
    target = str(record.get("coordinate_frame_ref") or "")
    if not source or not target:
        return False
    return source != target


def world_bbox(
    record: Mapping[str, Any],
    origin: tuple[float, float] | None,
) -> tuple[float, float, float, float] | None:
    source = as_bbox(record.get("source_bbox"))
    if source is not None:
        return source
    local = as_bbox(record.get("bbox"))
    if local is None:
        return None
    if not needs_transform(record):
        return local
    if origin is None:
        return None
    return (
        local[0] + origin[0],
        local[1] + origin[1],
        local[2] + origin[0],
        local[3] + origin[1],
    )


def opening_bbox(record: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    identity = identity_of(record)
    opening = identity.get("opening_geometry")
    if not isinstance(opening, Mapping):
        opening = record.get("opening_geometry")
    if not isinstance(opening, Mapping):
        return None
    points: list[tuple[float, float]] = []
    for key in (
        "start",
        "end",
        "hinge",
        "leaf_end",
        "swing_end",
        "arc_start",
        "arc_end",
        "center",
    ):
        point = as_xy(opening.get(key))
        if point is not None:
            points.append(point)
    for key in ("leaf_segment", "swing_segment"):
        segment = opening.get(key)
        if not isinstance(segment, Mapping):
            continue
        for end in (segment.get("start"), segment.get("end")):
            point = as_xy(end)
            if point is not None:
                points.append(point)
    for pair in opening.get("member_pairs") or ():
        if not isinstance(pair, Mapping):
            continue
        for end in (pair.get("start"), pair.get("end")):
            point = as_xy(end)
            if point is not None:
                points.append(point)
    if len(points) < 2:
        return None
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return (min(xs), min(ys), max(xs), max(ys))


def selected_centerline(
    record: Mapping[str, Any],
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    identity = identity_of(record)
    resolution = identity.get("wall_resolution")
    status = ""
    if isinstance(resolution, Mapping):
        status = str(resolution.get("status") or "")
    if status != "selected":
        return None
    raw = identity.get("centerline")
    if raw is None:
        raw = record.get("centerline")
    points = as_points(raw)
    if len(points) < 2:
        return None
    return (points[0], points[-1])


def leader_segment(
    record: Mapping[str, Any],
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    identity = identity_of(record)
    leader = identity.get("leader")
    if not isinstance(leader, Mapping):
        leader = record.get("leader")
    if not isinstance(leader, Mapping):
        return None
    start = as_xy(leader.get("text_end") or leader.get("start"))
    end = as_xy(leader.get("object_end") or leader.get("end"))
    if start is None or end is None:
        return None
    return (start, end)


def as_xy(value: Any) -> tuple[float, float] | None:
    if not is_point(value):
        return None
    return (float(value[0]), float(value[1]))


def as_points(raw: Any) -> list[tuple[float, float]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    points: list[tuple[float, float]] = []
    for item in raw:
        point = as_xy(item)
        if point is not None:
            points.append(point)
    return points


def box_center(
    box: tuple[float, float, float, float] | None,
) -> tuple[float, float] | None:
    if box is None:
        return None
    return ((box[0] + box[2]) * 0.5, (box[1] + box[3]) * 0.5)


def marks(record: Mapping[str, Any], *, basis: str | None = None) -> list[str]:
    values: list[str] = []
    for item in record.get("member_mark_candidates") or ():
        if not isinstance(item, Mapping):
            continue
        if basis is not None and str(item.get("basis") or "") != basis:
            continue
        text = str(item.get("value") or "").strip()
        if text:
            values.append(text)
    return values


def first_mark(record: Mapping[str, Any]) -> str:
    values = marks(record)
    if values:
        return values[0]
    return str(record.get("mark") or identity_of(record).get("mark") or "").strip()


def kz_mark(record: Mapping[str, Any]) -> str:
    for item in record.get("member_mark_candidates") or ():
        if not isinstance(item, Mapping):
            continue
        text = str(item.get("value") or "").strip()
        if text.upper().startswith("KZ"):
            return text
    mark = str(record.get("mark") or "").strip()
    if mark.upper().startswith("KZ"):
        return mark
    return ""


def underlay_refs_of(record: Mapping[str, Any]) -> list[str]:
    """提取器已经钉死的底图对象引用。展示器只许给这些对象换色，不另写字。"""

    tokens: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        if isinstance(value, Mapping):
            for key in ("handle", "source_record_id", "occurrence_id", "cad_object_ref"):
                add(value.get(key))
            for ref in value.get("evidence_refs") or ():
                add(ref)
            return
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            for item in value:
                add(item)
            return
        text = str(value or "").strip()
        if not text or text in seen:
            return
        seen.add(text)
        tokens.append(text)

    add(record.get("handle"))
    add(record.get("source_record_id"))
    add(record.get("occurrence_id"))
    add(record.get("cad_object_ref"))
    add(record.get("evidence_refs"))
    add(record.get("geometry_refs"))
    add(record.get("beam_edges"))
    add(record.get("outline_handles"))
    for item in record.get("member_mark_candidates") or ():
        if not isinstance(item, Mapping):
            continue
        basis = str(item.get("basis") or "").lower()
        if any(token in basis for token in ("nearest", "unbound", "guess")):
            continue
        add(item)
    add(identity_of(record))
    return tokens
