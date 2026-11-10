"""块定义复用时的物理证据键。

``source_record_id`` 是定义级身份，不能单独表示图上某一实例。
本模块只组合显式 occurrence 与规范化几何，不做就近回退。
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Mapping, Sequence


LeaderTextIndex = dict[str, dict[str, list[Mapping[str, Any]]]]


def physical_text_key(item: Mapping[str, Any]) -> str | None:
    """文字物理键：有 occurrence 时以它为实例，缺失时补几何。"""

    source = _text(item.get("text_source_record_id") or item.get("source_record_id"))
    occurrence = _text(
        item.get("text_occurrence_id") or item.get("occurrence_id")
    )
    if not source and not occurrence:
        return None
    geometry: Any = None
    if not occurrence:
        geometry = _first_geometry(item, ("bbox", "center_local", "center"))
        geometry = (geometry, _text(item.get("value")))
    return _digest("physical-text", (source, occurrence, geometry))


def physical_segment_key(
    item: Mapping[str, Any] | Any,
    *,
    kind: str = "segment",
) -> str | None:
    """线段在同一 occurrence 中仍可有多段，因此端点总是键的一部分。"""

    if isinstance(item, Mapping):
        source = _text(item.get("source_record_id"))
        occurrence = _text(item.get("occurrence_id"))
        start = _point(item.get("start"))
        end = _point(item.get("end"))
    else:
        source = _text(getattr(item, "source_record_id", None))
        occurrence = _text(getattr(item, "occurrence_id", None))
        start = _point(getattr(item, "start", None))
        end = _point(getattr(item, "end", None))
    if start is None or end is None:
        return None
    return _digest(
        f"physical-{kind}",
        (source, occurrence, tuple(sorted((start, end)))),
    )


def physical_opening_key(
    item: Mapping[str, Any],
    *,
    kind: str | None = None,
) -> str | None:
    """门的两径向线无序，窗的首尾无向；成员实例配对不压平。"""

    raw_kind = _text(kind or item.get("symbol_kind") or item.get("kind")).lower()
    source = _text(item.get("source_record_id"))
    occurrence = _text(item.get("occurrence_id"))
    frame = _text(item.get("coordinate_frame_ref"))
    member_keys = tuple(
        sorted(
            _text(member.get("physical_key"))
            for member in item.get("member_pairs") or ()
            if isinstance(member, Mapping) and _text(member.get("physical_key"))
        )
    )
    if raw_kind in {"door", "door_arc", "door_swing", "quarter_swing"}:
        hinge = _point(item.get("hinge") or item.get("center"))
        endpoints: set[tuple[float, float]] = set()
        radial_ends = item.get("radial_ends")
        if isinstance(radial_ends, Sequence) and not isinstance(
            radial_ends, (str, bytes)
        ):
            endpoints.update(
                point
                for value in radial_ends
                if (point := _point(value)) is not None
            )
        for key in ("leaf_end", "closed_end", "swing_end", "open_end"):
            point = _point(item.get(key))
            if point is not None:
                endpoints.add(point)
        geometry: Any = ("door", hinge, tuple(sorted(endpoints)))
    else:
        start = _point(item.get("start"))
        end = _point(item.get("end"))
        if start is None or end is None:
            return None
        geometry = ("window", tuple(sorted((start, end))))
    return _digest(
        "physical-opening",
        (source, occurrence, frame, geometry, member_keys),
    )


def build_leader_text_index(
    leaders: Sequence[Mapping[str, Any]],
) -> LeaderTextIndex:
    """新产物按 physical key 索引；source 索引只供旧无 occurrence 记录。"""

    physical: dict[str, list[Mapping[str, Any]]] = {}
    by_source: dict[str, list[Mapping[str, Any]]] = {}
    physical_seen: dict[str, set[tuple[Any, ...]]] = {}
    source_seen: dict[str, set[tuple[Any, ...]]] = {}
    for leader in leaders:
        signature = _leader_signature(leader)
        source = _text(leader.get("text_source_record_id"))
        if source:
            _append_unique_leader(
                by_source,
                source_seen,
                source,
                signature,
                leader,
            )
        key = _text(leader.get("text_physical_key"))
        text_occurrence = _text(leader.get("text_occurrence_id"))
        if text_occurrence:
            expected_key = physical_text_key(
                {
                    "source_record_id": source,
                    "occurrence_id": text_occurrence,
                }
            ) or ""
            # 明示 occurrence 是可复算的实例事实。预计算键若与它冲突，
            # 视为过期派生值，不得把引线索引到另一个块实例。
            key = expected_key if not key or key == expected_key else ""
        if key:
            _append_unique_leader(
                physical,
                physical_seen,
                key,
                signature,
                leader,
            )
    return {"physical": physical, "source": by_source}


def _append_unique_leader(
    index: dict[str, list[Mapping[str, Any]]],
    seen: dict[str, set[tuple[Any, ...]]],
    bucket: str,
    signature: tuple[Any, ...],
    leader: Mapping[str, Any],
) -> None:
    signatures = seen.setdefault(bucket, set())
    if signature in signatures:
        return
    signatures.add(signature)
    index.setdefault(bucket, []).append(leader)


def _leader_signature(item: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        _text(item.get("source_record_id")),
        _text(item.get("occurrence_id")),
        _text(item.get("cad_object_ref")),
        _text(item.get("geometry_ref")),
        _text(item.get("text_source_record_id")),
        _text(item.get("text_occurrence_id")),
        _text(item.get("text_physical_key")),
        _text(item.get("polarity")),
        tuple(
            (key, _point(item.get(key)))
            for key in ("start", "end", "text_end", "object_end")
        ),
    )


def leaders_for_text(
    text: Mapping[str, Any],
    index: LeaderTextIndex,
) -> tuple[Mapping[str, Any], ...]:
    """先严格匹配物理文字；存在实例证据时禁止退回 source。"""

    key = physical_text_key(text)
    if key:
        hits = index.get("physical", {}).get(key, ())
        if hits:
            return tuple(hits)
    source = _text(text.get("source_record_id"))
    source_hits = tuple(index.get("source", {}).get(source, ())) if source else ()
    if not source_hits:
        return ()
    if _text(text.get("occurrence_id")):
        return ()
    if any(
        _text(item.get("text_occurrence_id"))
        or _text(item.get("text_physical_key"))
        for item in source_hits
    ):
        return ()
    return source_hits


def _digest(prefix: str, payload: Any) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return f"{prefix}:{hashlib.sha256(encoded).hexdigest()[:24]}"


def _first_geometry(
    item: Mapping[str, Any],
    keys: Sequence[str],
) -> Any:
    for key in keys:
        value = item.get(key)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            numbers = _numbers(value)
            if numbers is not None:
                return numbers
    return None


def _numbers(value: Sequence[Any]) -> tuple[float, ...] | None:
    try:
        numbers = tuple(round(float(item), 6) for item in value)
    except (TypeError, ValueError):
        return None
    return numbers if numbers and all(math.isfinite(item) for item in numbers) else None


def _point(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    if len(value) < 2:
        return None
    numbers = _numbers(value[:2])
    return (numbers[0], numbers[1]) if numbers is not None else None


def _text(value: Any) -> str:
    return str(value or "").strip()


__all__ = [
    "LeaderTextIndex",
    "build_leader_text_index",
    "leaders_for_text",
    "physical_opening_key",
    "physical_segment_key",
    "physical_text_key",
]
