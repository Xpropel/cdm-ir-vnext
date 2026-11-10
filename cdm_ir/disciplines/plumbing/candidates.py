"""给排水专业候选。身份规则在 rules/，CAD-IR 适配器只收集几何+注写。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.common.cad_ir_view import (
    iter_views,
    leaders_from_texts,
    try_load_bundle,
    view_circles,
    view_insert_symbols,
    view_paths,
    view_texts,
)
from cdm_ir.disciplines.common.records import wrap_identity_records
from cdm_ir.disciplines.plumbing.rules.pipe_run import (
    drainage_note,
    enrich_pipe_run_record,
    fire_protection_note,
    identify_pipe_runs,
    records_from_network_sheet,
    sprinkler_note,
    water_supply_note,
)

PLAN_VIEWS = {
    "water_plan",
    "drainage_plan",
    "water_drainage_plan",
    "fire_hydrant_plan",
    "sprinkler_plan",
}
#: 先字后线：只取编号/对象端附近的管段。不是整页轴网。
MARK_WINDOW = 1500.0
OBJECT_WINDOW = 400.0
MIN_RUN_LENGTH = 80.0


def collect_candidates(**payload: Any) -> list[dict[str, Any]]:
    segments = list(payload.get("segments") or ())
    marks = list(payload.get("marks") or ())
    leaders = list(payload.get("leaders") or ())
    if segments or marks or leaders:
        runs = identify_pipe_runs(marks, segments, leaders=leaders)
        peers = [item.segment for item in runs]
        return [
            enrich_pipe_run_record(
                item.as_dict(),
                item.segment,
                peer_segments=peers,
                fragments=segments,
                leaders=leaders,
            )
            for item in runs
        ]

    bundle = try_load_bundle(payload)
    if bundle is None:
        return []
    revision_key = str(payload.get("revision_key") or "unknown")
    network_sheets = _load_network_sheets(payload)
    out: list[dict[str, Any]] = []
    for context, observation in iter_views(payload):
        if str(context.get("view_type") or "drawing_view") not in PLAN_VIEWS:
            continue
        extracted = _extract_view(bundle, context, revision_key)
        view_marks, view_segments, view_leaders, fragments, circles, inserts = extracted
        runs = identify_pipe_runs(view_marks, view_segments, leaders=view_leaders)
        peers = [item.segment for item in runs]
        hits = [
            enrich_pipe_run_record(
                item.as_dict(),
                item.segment,
                peer_segments=peers,
                fragments=fragments,
                leaders=view_leaders,
                circles=circles,
                inserts=inserts,
                objects=bundle.objects,
                revision_key=revision_key,
            )
            for item in runs
        ]
        hits = _merge_identity_hits(
            hits,
            records_from_network_sheet(
                network_sheets.get(str(context.get("drawing_number") or "")) or {}
            ),
        )
        if observation is None:
            continue
        out.extend(
            wrap_identity_records(
                hits,
                discipline="plumbing",
                observation=observation,
                context=context,
                revision_key=revision_key,
            )
        )
    return out


def _extract_view(
    bundle: Any,
    context: Mapping[str, Any],
    revision_key: str,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    texts = view_texts(bundle, context, revision_key=revision_key)
    marks = [item for item in texts if _is_identity_mark(item)]
    if not marks:
        return [], [], [], [], [], []
    paths = [
        item
        for item in view_paths(bundle, context, revision_key=revision_key, include_arcs=True)
        if item.stroke != "center"
    ]
    identity_paths = [
        item for item in paths if _length(item.start, item.end) >= MIN_RUN_LENGTH
    ]
    leaders = leaders_from_texts(marks, identity_paths)
    local = segments_near_marks(identity_paths, marks, leaders)
    nearby = segments_near_marks(paths, marks, leaders)
    local_ids = {item.occurrence_id for item in local}
    fragments = [
        _segment_with_handle(item)
        for item in nearby
        if item.occurrence_id not in local_ids
    ]
    circles = view_circles(bundle, context, revision_key=revision_key)
    inserts = [
        _insert_with_definition(item, bundle)
        for item in view_insert_symbols(bundle, context, revision_key=revision_key)
    ]
    return marks, [_segment_with_handle(item) for item in local], leaders, fragments, circles, inserts


def _load_network_sheets(payload: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    knowledge = payload.get("knowledge_dir")
    if not knowledge:
        return {}
    path = (
        Path(knowledge).expanduser().resolve().parent
        / "components"
        / "pipe_network"
        / "observations.jsonl"
    )
    if not path.is_file():
        return {}
    found: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        drawing = str(record.get("drawing_number") or "")
        if drawing:
            found[drawing] = record
    return found


def _merge_identity_hits(
    primary: Sequence[Mapping[str, Any]],
    extra: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for item in (*primary, *extra):
        src = str(item.get("source_record_id") or "")
        key = src or "|".join(
            (
                str(item.get("kind") or ""),
                str(item.get("mark") or ""),
                str(item.get("center") or ""),
            )
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(item))
    return out


def _insert_with_definition(insert: Mapping[str, Any], bundle: Any) -> dict[str, Any]:
    record = dict(insert)
    source = bundle.objects_by_ref.get(str(insert.get("cad_object_ref") or ""))
    if source is None:
        return record
    record["handle"] = source.get("handle")
    record["block_definition_ref"] = source.get("block_definition_ref") or source.get(
        "definition_ref"
    )
    record["definition_ref"] = record["block_definition_ref"]
    record["name"] = source.get("name") or source.get("block_name")
    return record


def segments_near_marks(
    paths: Sequence[Any],
    marks: Sequence[Mapping[str, Any]],
    leaders: Sequence[Mapping[str, Any]] = (),
) -> list[Any]:
    """只留编号窗口和指示路径对象端窗口里的线。禁止整页灌池后再挑最近。"""

    windows = _mark_windows(marks, leaders)
    if not windows:
        return []
    return [item for item in paths if _path_hits_windows(item, windows)]


def _segment_with_handle(path: Any) -> dict[str, Any]:
    segment = path.as_segment()
    segment["handle"] = path.handle
    segment["id"] = path.handle
    return segment


def _is_identity_mark(mark: Mapping[str, Any]) -> bool:
    return any(
        note(mark) is not None
        for note in (
            water_supply_note,
            drainage_note,
            fire_protection_note,
            sprinkler_note,
        )
    )


def _mark_windows(
    marks: Sequence[Mapping[str, Any]],
    leaders: Sequence[Mapping[str, Any]],
) -> list[tuple[float, float, float, float]]:
    windows: list[tuple[float, float, float, float]] = []
    for mark in marks:
        center = mark.get("center_local") or mark.get("center") or mark.get("point")
        if isinstance(center, Sequence) and not isinstance(center, (str, bytes)) and len(center) >= 2:
            windows.append(_pad_window(float(center[0]), float(center[1]), MARK_WINDOW))
    for leader in leaders:
        point = leader.get("object_end")
        if isinstance(point, Sequence) and not isinstance(point, (str, bytes)) and len(point) >= 2:
            windows.append(_pad_window(float(point[0]), float(point[1]), OBJECT_WINDOW))
    return windows


def _pad_window(x: float, y: float, pad: float) -> tuple[float, float, float, float]:
    return (x - pad, y - pad, x + pad, y + pad)


def _path_hits_windows(path: Any, windows: Sequence[tuple[float, float, float, float]]) -> bool:
    start = path.start
    end = path.end
    mid = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
    for window in windows:
        if (
            _point_in_window(start, window)
            or _point_in_window(end, window)
            or _point_in_window(mid, window)
            or _segment_hits_window(start, end, window)
        ):
            return True
    return False


def _point_in_window(
    point: tuple[float, float],
    window: tuple[float, float, float, float],
) -> bool:
    return window[0] <= point[0] <= window[2] and window[1] <= point[1] <= window[3]


def _segment_hits_window(
    start: tuple[float, float],
    end: tuple[float, float],
    window: tuple[float, float, float, float],
) -> bool:
    if max(start[0], end[0]) < window[0] or min(start[0], end[0]) > window[2]:
        return False
    if max(start[1], end[1]) < window[1] or min(start[1], end[1]) > window[3]:
        return False
    return True


def _length(start: tuple[float, float], end: tuple[float, float]) -> float:
    return ((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2) ** 0.5
