"""暖通专业候选。身份规则在 rules/，CAD-IR 适配器只收集几何+注写。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.common.cad_ir_view import (
    iter_views,
    leaders_from_texts,
    try_load_bundle,
    view_paths,
    view_texts,
)
from cdm_ir.disciplines.common.records import wrap_identity_records
from cdm_ir.disciplines.hvac.rules.duct_run import (
    enrich_duct_run_record,
    identify_duct_runs,
    records_from_network_sheet,
)

PLAN_VIEWS = {"duct_plan"}


def collect_candidates(**payload: Any) -> list[dict[str, Any]]:
    marks = _as_seq(payload.get("marks") or payload.get("labels"))
    segments = _as_seq(payload.get("segments") or payload.get("lines"))
    leaders = _as_seq(payload.get("leaders") or payload.get("paths"))
    if marks or segments or leaders:
        if not marks and not segments and not leaders:
            return []
        runs = identify_duct_runs(marks, segments, leaders=leaders)
        return [
            enrich_duct_run_record(
                item.as_record(),
                item,
                peer_runs=runs,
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
        view_marks, view_segments, view_leaders, fragments = _extract_view(
            bundle, context, revision_key
        )
        runs = identify_duct_runs(view_marks, view_segments, leaders=view_leaders)
        hits = [
            enrich_duct_run_record(
                item.as_record(),
                item,
                peer_runs=runs,
                fragments=fragments,
                leaders=view_leaders,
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
                discipline="hvac",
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
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    texts = view_texts(bundle, context, revision_key=revision_key)
    paths = [
        item
        for item in view_paths(bundle, context, revision_key=revision_key, include_arcs=True)
        if item.stroke != "center"
    ]
    identity = [item for item in paths if _length(item.start, item.end) >= 200.0]
    fragments = [
        _segment_with_handle(item)
        for item in paths
        if _length(item.start, item.end) < 200.0
    ]
    segments = [_segment_with_handle(item) for item in identity]
    leaders = leaders_from_texts(texts, identity)
    return list(texts), segments, leaders, fragments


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


def _segment_with_handle(path: Any) -> dict[str, Any]:
    segment = path.as_segment()
    segment["handle"] = path.handle
    segment["id"] = path.handle
    return segment


def _length(start: tuple[float, float], end: tuple[float, float]) -> float:
    return ((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2) ** 0.5


def _as_seq(value: Any) -> Sequence[Mapping[str, Any]]:
    if not value:
        return ()
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return value
    return ()
