"""同页放大样的比例自证。

页按 1:P 出图，详图按 1:D 画在同一模型里时，界线跨度 = 测量值 × (P/D)。
只认嵌套 INSERT 块内的 ``1:D`` 字，或同一嵌套块里多条尺寸共识的标准倍率。

不是就近文字：整页图签 ``1:P`` 的出现路径只有两级父，进不了嵌套块索引。
字面 1:D 与几何倍率对不上（写 1:25、跨度却是 6 倍）则作废。
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Mapping, Sequence

from cdm_ir.primitives.coords import parse_sheet_scale
from cdm_ir.primitives.view_collect import TEXT_DXF_TYPES

# 与 dimension_native 自证容差同一套数，避免循环导入。
LENGTH_TOL_MM = 50.0
LENGTH_TOL_RATIO = 0.01


SCALE_NOTE_RE = re.compile(r"^1\s*[:：]\s*(\d+(?:\.\d+)?)$")
# ISO 5455 / GB/T 50001 常用详图分母。不含页比例本身。
DETAIL_SCALE_DENOMS = frozenset(
    {5.0, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0, 75.0}
)
RATIO_REL_TOL = 0.02
MIN_CLUSTER = 2


def parse_detail_denom(value: Any) -> float | None:
    """整串 ``1:25`` / ``1：20`` → 分母。夹杂别的字不收。"""

    match = SCALE_NOTE_RE.fullmatch(str(value or "").strip())
    if match is None:
        return None
    denom = float(match.group(1))
    if denom <= 0 or denom not in DETAIL_SCALE_DENOMS:
        return None
    return denom


def nested_block_key(occurrence: Mapping[str, Any]) -> str | None:
    """嵌套详图块的父出现。整页 xref（父路径不足三段）返回 None。"""

    parent = str(occurrence.get("parent_occurrence") or "")
    if parent.startswith("occurrence:"):
        parts = [part for part in parent.split(":", 1)[1].split("/") if part]
        if len(parts) >= 3:
            return parent
    path = str(occurrence.get("occurrence_path") or "")
    parts = [part for part in path.split("/") if part]
    if len(parts) < 4:
        return None
    return "occurrence:" + "/".join(parts[:-1])


def index_block_detail_denoms(
    objects: Sequence[Mapping[str, Any]],
    occurrences_by_object: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, set[float]]:
    """嵌套块 → 块内声明的详图分母。"""

    indexed: dict[str, set[float]] = defaultdict(set)
    for source_object in objects:
        if str(source_object.get("dxf") or "") not in TEXT_DXF_TYPES:
            continue
        denom = parse_detail_denom(
            source_object.get("text") or source_object.get("text_value")
        )
        if denom is None:
            continue
        for occurrence in occurrences_by_object.get(str(source_object.get("source_id") or ""), ()):
            key = nested_block_key(occurrence)
            if key is None:
                continue
            indexed[key].add(denom)
    return dict(indexed)


def matching_detail_denom(
    span: float,
    measurement: float,
    sheet_denom: float,
    *,
    candidates: Sequence[float] | None = None,
) -> float | None:
    """跨度 ≈ 测量值 × (P/D) 时返回 D。多个候选取相对误差最小且 ≤ 2%。"""

    value = abs(measurement)
    if value <= 0 or sheet_denom <= 0 or span <= 0:
        return None
    implied = span / value
    best: float | None = None
    best_err = None
    for denom in candidates if candidates is not None else DETAIL_SCALE_DENOMS:
        if denom not in DETAIL_SCALE_DENOMS:
            continue
        ratio = sheet_denom / denom
        if ratio <= 1.0:
            continue
        expected = value * ratio
        if abs(span - expected) > max(LENGTH_TOL_MM, LENGTH_TOL_RATIO * expected):
            continue
        err = abs(implied - ratio) / ratio
        if err > RATIO_REL_TOL:
            continue
        if best is None or err < best_err:
            best = float(denom)
            best_err = err
    return best


def resolve_detail_scale(
    *,
    span: float,
    measurement: float,
    block_key: str | None,
    block_denoms: Mapping[str, set[float]],
    sheet_denom: float,
) -> dict[str, Any] | None:
    """同块声明的 1:D 与几何倍率对齐才成立。"""

    if not block_key:
        return None
    denoms = block_denoms.get(block_key) or set()
    if not denoms:
        return None
    denom = matching_detail_denom(
        span, measurement, sheet_denom, candidates=sorted(denoms)
    )
    if denom is None:
        return None
    return {
        "detail_denom": denom,
        "scale_ratio": sheet_denom / denom,
        "detail_scale": f"1:{int(denom) if denom.is_integer() else denom}",
        "scale_basis": "block_scale_note",
    }


def cluster_detail_scales(
    pending: Sequence[Mapping[str, Any]],
    *,
    sheet_denom: float,
) -> dict[int, dict[str, Any]]:
    """同一嵌套块内 ≥2 条尺寸共识同一个标准 P/D。返回 pending 下标 → 比例。"""

    groups: dict[str, list[int]] = defaultdict(list)
    for index, item in enumerate(pending):
        key = item.get("block_key")
        if isinstance(key, str) and key:
            groups[key].append(index)
    assigned: dict[int, dict[str, Any]] = {}
    for indexes in groups.values():
        votes: dict[float, list[int]] = defaultdict(list)
        for index in indexes:
            item = pending[index]
            denom = matching_detail_denom(
                float(item["span"]),
                float(item["measurement"]),
                sheet_denom,
            )
            if denom is None:
                continue
            votes[denom].append(index)
        for denom, members in votes.items():
            if len(members) < MIN_CLUSTER:
                continue
            record = {
                "detail_denom": denom,
                "scale_ratio": sheet_denom / denom,
                "detail_scale": f"1:{int(denom) if float(denom).is_integer() else denom}",
                "scale_basis": "block_scale_cluster",
            }
            for index in members:
                assigned[index] = record
    return assigned


def sheet_scale_denom(context: Mapping[str, Any]) -> float:
    return parse_sheet_scale(context)
