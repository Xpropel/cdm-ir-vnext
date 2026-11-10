"""炸开尺寸保底：数字与笔直线段长度互证；ArchTick 作箭头锚点。不是主力。"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Mapping, Sequence

from cdm_ir.spatial.annotation_kinds import parse_measure_number
from cdm_ir.spatial.axis_geometry import is_point, source_record_id
from cdm_ir.spatial.dimension_evidence import compact_refs, record_id_for


LENGTH_TOL_MM = 50.0
LENGTH_TOL_RATIO = 0.01
TEXT_LINE_PERP_MAX_MM = 2500.0
TEXT_LINE_ALONG_PAD_MM = 400.0
UNIQUE_PERP_MARGIN_MM = 80.0


def pair_measure_texts_to_segments(
    measures: Sequence[Mapping[str, Any]],
    segments: Sequence[Mapping[str, Any]],
    arch_ticks: Sequence[Mapping[str, Any]] = (),
    revision_key: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """数字与线段长度互证后，再要求字落在线段法向附近。一对多则放弃。

    ArchTick 是炸开尺寸的箭头：两锚点间距 ≈ 数字才成链。孤立箭头不就近绑数字。
    """

    ticks = [dict(item) for item in arch_ticks if is_point(item.get("center"))]
    tick_paired, used_text, used_ticks = _pair_texts_to_tick_pairs(
        measures, ticks, revision_key
    )
    by_text: dict[int, list[tuple[float, int]]] = defaultdict(list)
    for text_index, text in enumerate(measures):
        if text_index in used_text:
            continue
        value = parse_measure_number(str(text.get("value") or text.get("raw_text") or ""))
        center = text.get("center")
        if value is None or not is_point(center):
            continue
        point = (float(center[0]), float(center[1]))
        for segment_index, segment in enumerate(segments):
            length = float(segment["length"])
            if not _length_matches(length, value):
                continue
            perp, along = point_to_segment(point, segment["start"], segment["end"])
            if perp > TEXT_LINE_PERP_MAX_MM:
                continue
            if along < -TEXT_LINE_ALONG_PAD_MM or along > length + TEXT_LINE_ALONG_PAD_MM:
                continue
            by_text[text_index].append((perp, segment_index))
    unique: list[tuple[float, int, int]] = []
    for text_index, items in by_text.items():
        items.sort()
        if len(items) >= 2 and items[1][0] <= items[0][0] + UNIQUE_PERP_MARGIN_MM:
            continue
        unique.append((items[0][0], text_index, items[0][1]))
    unique.sort()
    used_segment: set[int] = set()
    paired: list[dict[str, Any]] = list(tick_paired)
    for perp, text_index, segment_index in unique:
        if segment_index in used_segment:
            continue
        text = measures[text_index]
        segment = segments[segment_index]
        used_text.add(text_index)
        used_segment.add(segment_index)
        value = parse_measure_number(str(text.get("value") or text.get("raw_text") or ""))
        start = list(segment["start"])
        end = list(segment["end"])
        handle = str(segment.get("handle") or text.get("handle") or "")
        text_id = _item_record_id(text, revision_key)
        segment_id = _item_record_id(segment, revision_key)
        nearby = _ticks_on_interval(ticks, start, end, used_ticks)
        used_ticks.update(nearby)
        tick_refs = []
        tick_meta = []
        for index in nearby:
            tick = ticks[index]
            tick_refs.extend([tick.get("source_record_id"), tick.get("occurrence_id")])
            entry = dict(tick)
            entry["role"] = "arch_tick"
            tick_meta.append(entry)
        record = {
            "value": value,
            "raw_text": text.get("value") or text.get("raw_text"),
            "kind": "linear",
            "method": "exploded_length",
            "evidence_state": "evidenced_feature",
            "start": start,
            "end": end,
            "length": segment["length"],
            "orientation": "h" if abs(end[0] - start[0]) >= abs(end[1] - start[1]) else "v",
            "text_center": list(text.get("center") or []),
            "perp_offset": perp,
            "layer_leaf": segment.get("layer_leaf"),
            "handle": handle,
            "source_record_id": segment_id or text_id,
            "chain_id": f"exploded:{segment_id or text_id or text_index}",
            "chain_role": "single",
            "evidence_refs": compact_refs(
                text_id,
                text.get("occurrence_id"),
                segment_id,
                segment.get("occurrence_id"),
                *tick_refs,
            ),
        }
        if tick_meta:
            record["arch_ticks"] = tick_meta
        paired.append(record)
    unmatched = [
        {
            "value": parse_measure_number(str(item.get("value") or item.get("raw_text") or "")),
            "raw_text": item.get("value") or item.get("raw_text"),
            "center": list(item.get("center") or []),
            "handle": item.get("handle"),
            "source_record_id": _item_record_id(item, revision_key) or item.get("source_record_id"),
            "evidence_state": "unmatched",
        }
        for index, item in enumerate(measures)
        if index not in used_text
    ]
    return paired, unmatched


def point_to_segment(
    point: Sequence[float],
    start: Sequence[float],
    end: Sequence[float],
) -> tuple[float, float]:
    dx = float(end[0]) - float(start[0])
    dy = float(end[1]) - float(start[1])
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return math.hypot(float(point[0]) - float(start[0]), float(point[1]) - float(start[1])), 0.0
    along = (
        (float(point[0]) - float(start[0])) * dx
        + (float(point[1]) - float(start[1])) * dy
    ) / length
    closest = (
        float(start[0]) + dx * (along / length),
        float(start[1]) + dy * (along / length),
    )
    perp = math.hypot(float(point[0]) - closest[0], float(point[1]) - closest[1])
    return perp, along


def _pair_texts_to_tick_pairs(
    measures: Sequence[Mapping[str, Any]],
    ticks: Sequence[Mapping[str, Any]],
    revision_key: str,
) -> tuple[list[dict[str, Any]], set[int], set[int]]:
    by_text: dict[int, list[tuple[float, int, int]]] = defaultdict(list)
    for text_index, text in enumerate(measures):
        value = parse_measure_number(str(text.get("value") or text.get("raw_text") or ""))
        center = text.get("center")
        if value is None or not is_point(center):
            continue
        point = (float(center[0]), float(center[1]))
        for i, left in enumerate(ticks):
            start = left["center"]
            for j in range(i + 1, len(ticks)):
                end = ticks[j]["center"]
                length = math.hypot(
                    float(end[0]) - float(start[0]),
                    float(end[1]) - float(start[1]),
                )
                if not _length_matches(length, value):
                    continue
                perp, along = point_to_segment(point, start, end)
                if perp > TEXT_LINE_PERP_MAX_MM:
                    continue
                if along < -TEXT_LINE_ALONG_PAD_MM or along > length + TEXT_LINE_ALONG_PAD_MM:
                    continue
                by_text[text_index].append((perp, i, j))
    unique: list[tuple[float, int, int, int]] = []
    for text_index, items in by_text.items():
        items.sort()
        if len(items) >= 2 and items[1][0] <= items[0][0] + UNIQUE_PERP_MARGIN_MM:
            continue
        perp, i, j = items[0]
        unique.append((perp, text_index, i, j))
    unique.sort()
    used_text: set[int] = set()
    used_ticks: set[int] = set()
    paired: list[dict[str, Any]] = []
    for perp, text_index, i, j in unique:
        if i in used_ticks or j in used_ticks:
            continue
        text = measures[text_index]
        left, right = ticks[i], ticks[j]
        used_text.add(text_index)
        used_ticks.add(i)
        used_ticks.add(j)
        start = list(left["center"])
        end = list(right["center"])
        value = parse_measure_number(str(text.get("value") or text.get("raw_text") or ""))
        text_id = _item_record_id(text, revision_key)
        left_id = _item_record_id(left, revision_key)
        right_id = _item_record_id(right, revision_key)
        handle = str(text.get("handle") or left.get("handle") or "")
        tick_meta = []
        for tick in (left, right):
            entry = dict(tick)
            entry["role"] = "arch_tick"
            tick_meta.append(entry)
        paired.append(
            {
                "value": value,
                "raw_text": text.get("value") or text.get("raw_text"),
                "kind": "linear",
                "method": "exploded_length",
                "evidence_state": "evidenced_feature",
                "start": start,
                "end": end,
                "length": math.hypot(end[0] - start[0], end[1] - start[1]),
                "orientation": "h" if abs(end[0] - start[0]) >= abs(end[1] - start[1]) else "v",
                "text_center": list(text.get("center") or []),
                "perp_offset": perp,
                "handle": handle,
                "source_record_id": text_id or left_id,
                "chain_id": f"exploded:{text_id or left_id or text_index}",
                "chain_role": "single",
                "arch_ticks": tick_meta,
                "evidence_refs": compact_refs(
                    text_id,
                    text.get("occurrence_id"),
                    left_id,
                    left.get("occurrence_id"),
                    right_id,
                    right.get("occurrence_id"),
                ),
            }
        )
    return paired, used_text, used_ticks


def _ticks_on_interval(
    ticks: Sequence[Mapping[str, Any]],
    start: Sequence[float],
    end: Sequence[float],
    used: set[int],
) -> list[int]:
    found: list[int] = []
    for index, tick in enumerate(ticks):
        if index in used:
            continue
        center = tick.get("center")
        if not is_point(center):
            continue
        ds = math.hypot(float(center[0]) - float(start[0]), float(center[1]) - float(start[1]))
        de = math.hypot(float(center[0]) - float(end[0]), float(center[1]) - float(end[1]))
        if min(ds, de) <= UNIQUE_PERP_MARGIN_MM + 40.0:
            found.append(index)
    return found


def _item_record_id(item: Mapping[str, Any], revision_key: str) -> str:
    existing = item.get("source_record_id")
    if existing:
        return str(existing)
    handle = str(item.get("handle") or "")
    return record_id_for(revision_key, handle) or (
        source_record_id(revision_key, handle) if revision_key and handle else ""
    )


def _length_matches(length: float, value: float) -> bool:
    return abs(length - abs(value)) <= max(LENGTH_TOL_MM, LENGTH_TOL_RATIO * abs(value))
