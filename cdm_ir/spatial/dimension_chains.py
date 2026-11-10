"""尺寸链：共线分尺寸与总尺寸，强制 Σ分尺寸 = 总尺寸。"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Mapping, Sequence


CHAIN_LINE_TOL_MM = 80.0
CHAIN_SUM_TOL_MM = 50.0
CHAIN_GAP_TOL_MM = 50.0


def attach_chains(dimensions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """给每条尺寸补 chain_id / chain_status。TCH 已自带链；原生按共线聚。"""

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    leftovers: list[dict[str, Any]] = []
    for item in dimensions:
        record = dict(item)
        chain_id = str(record.get("chain_id") or "")
        if chain_id.startswith("tch:"):
            grouped[chain_id].append(record)
        else:
            leftovers.append(record)
    for cluster in _cluster_native(leftovers):
        if len(cluster) == 1:
            grouped[str(cluster[0].get("chain_id") or cluster[0].get("handle") or id(cluster[0]))].extend(cluster)
        else:
            key = _shared_chain_id(cluster)
            for item in cluster:
                item["chain_id"] = key
            grouped[key].extend(cluster)
    result: list[dict[str, Any]] = []
    for chain_id, members in grouped.items():
        status, total = _chain_status(members)
        for item in members:
            item["chain_id"] = chain_id
            item["chain_status"] = status
            item["chain_total"] = total
            if status == "broken" and item.get("evidence_state") == "evidenced_direct":
                item["evidence_state"] = "evidenced_feature"
            result.append(item)
    return result


def _cluster_native(items: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """共线尺寸线 + 测量向相邻，才收成一条链。平行的另一串不并。"""

    indexed = list(items)
    parent = list(range(len(indexed)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        a, b = find(left), find(right)
        if a != b:
            parent[a] = b

    meta: list[tuple[str, float | None, tuple[float, float] | None]] = []
    for item in indexed:
        axis = str(item.get("orientation") or "")
        meta.append((axis, _dim_line_position(item), _measure_range(item)))
    for i, (axis_i, pos_i, range_i) in enumerate(meta):
        if axis_i not in {"h", "v"} or pos_i is None or range_i is None:
            continue
        for j in range(i + 1, len(meta)):
            axis_j, pos_j, range_j = meta[j]
            if axis_j != axis_i or pos_j is None or range_j is None:
                continue
            if abs(pos_i - pos_j) > CHAIN_LINE_TOL_MM:
                continue
            if _ranges_touch(range_i, range_j, CHAIN_GAP_TOL_MM):
                union(i, j)
    groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for index, item in enumerate(indexed):
        groups[find(index)].append(item)
    return list(groups.values())


def _measure_range(item: Mapping[str, Any]) -> tuple[float, float] | None:
    start, end = item.get("start"), item.get("end")
    if not (isinstance(start, Sequence) and isinstance(end, Sequence)):
        return None
    if len(start) < 2 or len(end) < 2:
        return None
    axis = item.get("orientation")
    a = float(start[0 if axis == "h" else 1])
    b = float(end[0 if axis == "h" else 1])
    return (a, b) if a <= b else (b, a)


def _ranges_touch(
    first: tuple[float, float],
    second: tuple[float, float],
    tol: float,
) -> bool:
    return not (first[1] + tol < second[0] or second[1] + tol < first[0])


def _dim_line_position(item: Mapping[str, Any]) -> float | None:
    axis = item.get("orientation")
    def_pt = item.get("def_pt")
    start = item.get("start")
    if isinstance(def_pt, Sequence) and len(def_pt) >= 2:
        return float(def_pt[1]) if axis == "h" else float(def_pt[0])
    if isinstance(start, Sequence) and len(start) >= 2:
        return float(start[1]) if axis == "h" else float(start[0])
    return None


def _shared_chain_id(members: Sequence[Mapping[str, Any]]) -> str:
    handles = sorted(str(item.get("handle") or "") for item in members if item.get("handle"))
    if handles:
        return "native-chain:" + "+".join(handles[:4])
    return "native-chain:" + str(id(members[0]))


def _chain_status(members: Sequence[Mapping[str, Any]]) -> tuple[str, float | None]:
    if len(members) <= 1:
        value = members[0].get("value") if members else None
        return "single", _as_float(value)
    totals = [item for item in members if item.get("chain_role") == "total"]
    parts = [item for item in members if item.get("chain_role") == "part"]
    if not parts:
        values = [_as_float(item.get("value")) for item in members]
        values = [value for value in values if value is not None]
        if len(values) >= 3:
            largest = max(values)
            largest_hits = sum(1 for value in values if abs(value - largest) <= 1.0)
            rest = [value for value in values if abs(value - largest) > 1.0]
            if largest_hits == 1 and rest and abs(sum(rest) - largest) <= CHAIN_SUM_TOL_MM:
                _assign_inferred_roles(members, largest)
                return "ok", largest
        return "open", _as_float(members[0].get("value"))
    part_sum = sum(_as_float(item.get("value")) or 0.0 for item in parts)
    if totals:
        total = _as_float(totals[0].get("value"))
        if total is not None and abs(part_sum - total) <= CHAIN_SUM_TOL_MM:
            return "ok", total
        return "broken", total
    return "open", part_sum


def _assign_inferred_roles(members: Sequence[dict[str, Any]], total: float) -> None:
    assigned_total = False
    for item in members:
        value = _as_float(item.get("value"))
        if value is not None and abs(value - total) <= 1.0 and not assigned_total:
            item["chain_role"] = "total"
            assigned_total = True
        else:
            item["chain_role"] = "part"


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number
