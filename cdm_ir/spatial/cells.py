"""直交线网板胞提取：把轴平行的梁中心线网络切成矩形胞。

与 :mod:`cdm_ir.spatial.loops`（edgeminer 通用成环）互补：
板配筋图的梁中心线网络是轴平行直交网格，`find_all_loops` 会枚举
指数级的组合环，而这里只要"最小网格胞"。本模块用确定性的
坐标切分 + 边覆盖检查完成，不猜测、不闭合不存在的边。

覆盖检查允许有界间断：梁双线在交叉梁处断开（断口宽≈交叉梁宽），
因此一条胞边允许若干 ≤ ``max_gap`` 的间断，且总覆盖率必须达到
``min_coverage``。所有输入线段的 ``source_ref`` 透传到结果胞。

纯确定性代码，不调用 LLM。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence, Tuple

SCHEMA_VERSION = "0.1.0"

Point2 = Tuple[float, float]

#: 判定线段轴平行的角度容差（横向偏移/长度）。
DEFAULT_AXIS_TOL = 0.01
#: 同一条轴线的坐标聚类容差（世界单位，mm 图纸取 5）。
DEFAULT_CLUSTER_TOL = 5.0
#: 胞边覆盖允许的单个间断上限（交叉梁断口，mm 图纸取 800）。
DEFAULT_MAX_GAP = 800.0
#: 胞边最低覆盖率。
DEFAULT_MIN_COVERAGE = 0.7


@dataclass(frozen=True)
class AxisSegment:
    """一条轴平行线段：orientation 为 ``h``（y=const）或 ``v``（x=const）。"""

    orientation: str
    position: float
    start: float
    end: float
    source_ref: Mapping[str, Any] = field(default_factory=dict)

    @property
    def length(self) -> float:
        return abs(self.end - self.start)


@dataclass(frozen=True)
class RectCell:
    """一个矩形板胞（轴对齐），edge_coverage 记录四边覆盖率。"""

    x0: float
    y0: float
    x1: float
    y1: float
    edge_coverage: Mapping[str, float]
    source_refs: Tuple[Mapping[str, Any], ...]

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def depth(self) -> float:
        return self.y1 - self.y0

    @property
    def area(self) -> float:
        return self.width * self.depth

    @property
    def center(self) -> Point2:
        return ((self.x0 + self.x1) / 2.0, (self.y0 + self.y1) / 2.0)

    def contains(self, point: Sequence[float]) -> bool:
        return (
            self.x0 <= float(point[0]) <= self.x1
            and self.y0 <= float(point[1]) <= self.y1
        )

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "RectCell",
            "bbox": [self.x0, self.y0, self.x1, self.y1],
            "width": self.width,
            "depth": self.depth,
            "area": self.area,
            "center": list(self.center),
            "edge_coverage": dict(self.edge_coverage),
            "source_refs": [dict(ref) for ref in self.source_refs],
        }


def axis_segment(
    start: Sequence[float],
    end: Sequence[float],
    *,
    source_ref: Mapping[str, Any] | None = None,
    axis_tol: float = DEFAULT_AXIS_TOL,
) -> AxisSegment | None:
    """把线段归类成水平/垂直 AxisSegment；斜线返回 None（不参与）。"""

    x0, y0 = float(start[0]), float(start[1])
    x1, y1 = float(end[0]), float(end[1])
    dx, dy = x1 - x0, y1 - y0
    length = math.hypot(dx, dy)
    if length <= 0.0:
        return None
    ref = source_ref or {}
    if abs(dy) <= axis_tol * length:
        return AxisSegment(
            orientation="h",
            position=(y0 + y1) / 2.0,
            start=min(x0, x1),
            end=max(x0, x1),
            source_ref=ref,
        )
    if abs(dx) <= axis_tol * length:
        return AxisSegment(
            orientation="v",
            position=(x0 + x1) / 2.0,
            start=min(y0, y1),
            end=max(y0, y1),
            source_ref=ref,
        )
    return None


def cluster_positions(
    segments: Sequence[AxisSegment],
    *,
    tol: float = DEFAULT_CLUSTER_TOL,
) -> list[tuple[float, list[AxisSegment]]]:
    """按 position 把同向线段聚成轴线（返回按坐标升序的 (代表坐标, 成员)）。"""

    ordered = sorted(segments, key=lambda item: item.position)
    clusters: list[list[AxisSegment]] = []
    for segment in ordered:
        if clusters and abs(segment.position - clusters[-1][-1].position) <= tol:
            clusters[-1].append(segment)
        else:
            clusters.append([segment])
    return [
        (sum(item.position for item in members) / len(members), members)
        for members in clusters
    ]


def merged_intervals(
    segments: Sequence[AxisSegment],
    *,
    join_tol: float = 1.0,
) -> list[tuple[float, float]]:
    """合并同一轴线上的线段跨度（间隙 ≤ join_tol 视为连续）。"""

    spans = sorted((item.start, item.end) for item in segments)
    merged: list[list[float]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1] + join_tol:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(item[0], item[1]) for item in merged]


def _edge_coverage(
    intervals: Sequence[tuple[float, float]],
    low: float,
    high: float,
    *,
    max_gap: float,
) -> float:
    """[low, high] 被 intervals 覆盖的比例；出现超限间断返回 -1。"""

    span = high - low
    if span <= 0.0:
        return -1.0
    clipped = sorted(
        (max(low, start), min(high, end))
        for start, end in intervals
        if min(high, end) > max(low, start)
    )
    covered = 0.0
    cursor = low
    for start, end in clipped:
        if start - cursor > max_gap:
            return -1.0
        covered += end - max(start, cursor)
        cursor = max(cursor, end)
    if high - cursor > max_gap:
        return -1.0
    return covered / span


def rectilinear_cells(
    segments: Sequence[AxisSegment],
    *,
    cluster_tol: float = DEFAULT_CLUSTER_TOL,
    max_gap: float = DEFAULT_MAX_GAP,
    min_coverage: float = DEFAULT_MIN_COVERAGE,
    min_cell_size: float = 0.0,
) -> list[RectCell]:
    """在直交轴线网络里提取全部四边有覆盖的最小矩形胞。

    Args:
        segments: 轴平行线段（通常是梁中心线）。
        cluster_tol: 轴线坐标聚类容差。
        max_gap: 胞边允许的单个覆盖间断上限。
        min_coverage: 胞边最低覆盖率（0..1）。
        min_cell_size: 最小胞边长；过小的胞（如梁双线间隙）丢弃。
    """

    horizontal = [item for item in segments if item.orientation == "h"]
    vertical = [item for item in segments if item.orientation == "v"]
    y_axes = cluster_positions(horizontal, tol=cluster_tol)
    x_axes = cluster_positions(vertical, tol=cluster_tol)
    if len(x_axes) < 2 or len(y_axes) < 2:
        return []
    x_intervals = [
        (position, merged_intervals(members), members)
        for position, members in x_axes
    ]
    y_intervals = [
        (position, merged_intervals(members), members)
        for position, members in y_axes
    ]

    cells: list[RectCell] = []
    for column in range(len(x_intervals) - 1):
        x0, x0_spans, x0_members = x_intervals[column]
        x1, x1_spans, x1_members = x_intervals[column + 1]
        if x1 - x0 < min_cell_size:
            continue
        for row in range(len(y_intervals) - 1):
            y0, y0_spans, y0_members = y_intervals[row]
            y1, y1_spans, y1_members = y_intervals[row + 1]
            if y1 - y0 < min_cell_size:
                continue
            coverage = {
                "bottom": _edge_coverage(y0_spans, x0, x1, max_gap=max_gap),
                "top": _edge_coverage(y1_spans, x0, x1, max_gap=max_gap),
                "left": _edge_coverage(x0_spans, y0, y1, max_gap=max_gap),
                "right": _edge_coverage(x1_spans, y0, y1, max_gap=max_gap),
            }
            if any(value < min_coverage for value in coverage.values()):
                continue
            refs: list[Mapping[str, Any]] = []
            seen: set[int] = set()
            for members, low, high in (
                (y0_members, x0, x1),
                (y1_members, x0, x1),
                (x0_members, y0, y1),
                (x1_members, y0, y1),
            ):
                for member in members:
                    if member.end < low or member.start > high:
                        continue
                    marker = id(member.source_ref)
                    if marker in seen:
                        continue
                    seen.add(marker)
                    refs.append(member.source_ref)
            cells.append(
                RectCell(
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                    edge_coverage={
                        key: round(value, 6) for key, value in coverage.items()
                    },
                    source_refs=tuple(refs),
                )
            )
    return cells
