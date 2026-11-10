"""标注宿主后处理：只消费 object_end。禁止就近对象 / 就近文字。

标注器本身保持 host_binding=deferred。本模块是可选后处理，
不进默认管线；专业提取器也可自己读 object_end。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from cdm_ir.spatial.axis_geometry import bbox, point_in_bbox

# 与梁 bind_leaders / BeamRun.contains_anchor 同一套容差，不另开门槛。
LEADER_BAND_TOL = 80.0
LEADER_ALONG_TOL = 300.0
MEMBER_MARK_KINDS = frozenset({"member_mark"})
SEATED_MEMBER_KINDS = frozenset({"beam", "column"})


def hosts_hit_by_object_end(
    object_end: Sequence[float] | None,
    hosts: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """对象端落在宿主几何内的全部命中。0 或 2+ 都不绑。"""

    if object_end is None or len(object_end) < 2:
        return []
    point = (float(object_end[0]), float(object_end[1]))
    hits: list[Mapping[str, Any]] = []
    for host in hosts:
        box = bbox(host.get("bbox"))
        if box is None:
            continue
        if point_in_bbox(point[0], point[1], box):
            hits.append(host)
    return hits


def link_annotation_hosts(
    annotations: Sequence[dict[str, Any]],
    hosts: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """只在 object_end 唯一命中一个宿主时写 host_ref。无对象端保持空。"""

    updated: list[dict[str, Any]] = []
    for item in annotations:
        record = dict(item)
        if record.get("host_ref"):
            updated.append(record)
            continue
        end = record.get("object_end")
        if not isinstance(end, Sequence) or isinstance(end, (str, bytes)):
            updated.append(record)
            continue
        hits = hosts_hit_by_object_end(end, hosts)
        if len(hits) == 1:
            host = hits[0]
            record["host_ref"] = (
                host.get("source_record_id")
                or host.get("cad_object_ref")
                or host.get("handle")
            )
        updated.append(record)
    return updated


def ordered_bbox(box: Sequence[float]) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def beam_band_contains_object_end(
    point: Sequence[float],
    axis: Mapping[str, Any] | None,
    *,
    band_tol: float = LEADER_BAND_TOL,
    along_tol: float = LEADER_ALONG_TOL,
) -> bool:
    """对象端是否落在身份器同一套世界/局部梁带内。"""

    if not isinstance(axis, Mapping):
        return False
    start = axis.get("start")
    end = axis.get("end")
    if (
        not isinstance(start, Sequence)
        or not isinstance(end, Sequence)
        or isinstance(start, (str, bytes))
        or isinstance(end, (str, bytes))
        or len(start) < 2
        or len(end) < 2
    ):
        return False
    try:
        width = float(axis.get("double_line_width") or 0.0)
        x, y = float(point[0]), float(point[1])
        x0, y0 = float(start[0]), float(start[1])
        x1, y1 = float(end[0]), float(end[1])
    except (TypeError, ValueError):
        return False
    orientation = str(axis.get("orientation") or "").lower()
    if orientation in {"x", "h"}:
        across, along = y, x
        center = (y0 + y1) / 2.0
        lo, hi = (min(x0, x1), max(x0, x1))
    elif orientation in {"y", "v"}:
        across, along = x, y
        center = (x0 + x1) / 2.0
        lo, hi = (min(y0, y1), max(y0, y1))
    else:
        return False
    half = width / 2.0 + band_tol
    return (
        center - half <= across <= center + half
        and lo - along_tol <= along <= hi + along_tol
    )


def column_world_box_contains(
    object_end: Sequence[float],
    host: Mapping[str, Any],
    *,
    local_point: Sequence[float] | None = None,
) -> bool:
    """柱用身份器世界框（source_bbox）。禁止把 CAD 对象端丢进局部 bbox。"""

    world_box = bbox(host.get("source_bbox"))
    if world_box is not None:
        box = ordered_bbox(world_box)
        return point_in_bbox(float(object_end[0]), float(object_end[1]), box)
    if local_point is None:
        return False
    local_box = bbox(host.get("bbox"))
    if local_box is None:
        return False
    return point_in_bbox(
        float(local_point[0]),
        float(local_point[1]),
        ordered_bbox(local_box),
    )


def seated_member_hosts_hit_by_object_end(
    object_end: Sequence[float] | None,
    hosts: Sequence[Mapping[str, Any]],
    *,
    local_point: Sequence[float] | None = None,
) -> list[Mapping[str, Any]]:
    """对象端落入已入座梁带/柱框的全部命中。墙叶与 raw LINE 不进列表。"""

    if object_end is None or len(object_end) < 2:
        return []
    world = (float(object_end[0]), float(object_end[1]))
    hits: list[Mapping[str, Any]] = []
    for host in hosts:
        kind = str(host.get("candidate_kind") or host.get("kind") or "")
        if kind not in SEATED_MEMBER_KINDS:
            continue
        if kind == "beam":
            point = local_point if local_point is not None else world
            if beam_band_contains_object_end(point, host.get("beam_axis_candidate")):
                hits.append(host)
            continue
        if column_world_box_contains(world, host, local_point=local_point):
            hits.append(host)
    return hits


def link_member_marks_to_seated_hosts(
    annotations: Sequence[dict[str, Any]],
    hosts: Sequence[Mapping[str, Any]] = (),
    *,
    local_points: Mapping[int, Sequence[float]] | None = None,
) -> list[dict[str, Any]]:
    """仅 member_mark + object_end + companion；唯一命中写 host_ref=CID。0/2+ 空。"""

    updated: list[dict[str, Any]] = []
    for index, item in enumerate(annotations):
        record = dict(item)
        if record.get("host_ref"):
            updated.append(record)
            continue
        if str(record.get("kind") or "") not in MEMBER_MARK_KINDS:
            updated.append(record)
            continue
        if not isinstance(record.get("companion"), Mapping):
            updated.append(record)
            continue
        end = record.get("object_end")
        if not isinstance(end, Sequence) or isinstance(end, (str, bytes)) or len(end) < 2:
            updated.append(record)
            continue
        local = None if local_points is None else local_points.get(index)
        hits = seated_member_hosts_hit_by_object_end(end, hosts, local_point=local)
        if len(hits) == 1:
            host = hits[0]
            record["host_ref"] = host.get("candidate_group_id") or host.get(
                "source_record_id"
            )
        updated.append(record)
    return updated
