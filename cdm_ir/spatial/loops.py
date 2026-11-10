"""线汤成环：把无序线段集合拼成闭合环（ezdxf.edgeminer 封装）。

对应 docs/04-外部项目借鉴评估.md 第 1 节的接入决策：

- 算法引擎用 ezdxf.edgeminer（MIT）。edgeminer 与 DXF 完全解耦
  （Edge 只是 起点/终点/payload），因此**输入是我们自己的世界坐标线段**
  （CAD-IR occurrence 展平后的几何），不做任何 DWG→DXF 转换，
  handle/instance_id 级证据锚定通过 Edge.payload 透传。
- `find_all_loops` 是递归回溯，最坏 O(n!)。本封装强制输入裁剪护栏：
  边数超过 ``max_edges`` 直接拒绝（:class:`LoopSearchRejected`），
  提示调用方先按图层/轴网区域把候选边裁小再喂。
- edgeminer 只在**端点邻近**（gap_tol 内）处连接边，不处理 T 形搭接/
  十字交叉——梁线网络里内梁端点落在周边梁线中段的情形必须先打断。
  :func:`node_segments` 提供确定性的两两求交打断预处理。

纯确定性代码，不调用 LLM。用途映射：板域围合（梁网络负空间）、
承台闭合轮廓、断线成环。
"""

from __future__ import annotations

import heapq
import json
import math
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence, Tuple

from ezdxf import edgeminer as _em

SCHEMA_VERSION = "0.1.0"

#: 默认输入护栏：超过该边数拒绝执行（评估文档要求"先裁小再喂"）。
DEFAULT_MAX_EDGES = 200
#: 默认回溯超时（秒）。超时后返回已找到的部分解并标记 timed_out。
DEFAULT_TIMEOUT = 10.0

Point2 = Tuple[float, float]


class LoopSearchRejected(ValueError):
    """输入裁剪护栏触发：边数超过 max_edges，拒绝进入 O(n!) 回溯。"""


@dataclass(frozen=True)
class SegmentInput:
    """一条待成环的世界坐标线段，source_ref 携带证据引用原样透传。

    source_ref 建议至少含 handle / instance_id（CAD-IR occurrence），
    本模块不解释其内容。
    """

    start: Point2
    end: Point2
    source_ref: Mapping[str, Any] = field(default_factory=dict)

    @property
    def length(self) -> float:
        return math.hypot(self.end[0] - self.start[0], self.end[1] - self.start[1])


@dataclass(frozen=True)
class ClosedLoop:
    """一个闭合环：顶点序列 + 面积 + 构成线段的源引用。"""

    vertices: Tuple[Point2, ...]
    area: float
    perimeter: float
    edge_count: int
    source_refs: Tuple[Mapping[str, Any], ...]

    @property
    def bbox(self) -> Tuple[float, float, float, float]:
        xs = [p[0] for p in self.vertices]
        ys = [p[1] for p in self.vertices]
        return (min(xs), min(ys), max(xs), max(ys))

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "ClosedLoop",
            "vertices": [list(p) for p in self.vertices],
            "area": self.area,
            "perimeter": self.perimeter,
            "edge_count": self.edge_count,
            "bbox": list(self.bbox),
            "source_refs": [dict(ref) for ref in self.source_refs],
        }


@dataclass(frozen=True)
class LoopSearchResult:
    """一次成环搜索的完整结果（含性能与守卫信息，便于写试验报告）。"""

    loops: Tuple[ClosedLoop, ...]
    edge_count: int
    gap_tol: float
    elapsed_seconds: float
    timed_out: bool
    dropped_degenerate: int

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "LoopSearchResult",
            "loop_count": len(self.loops),
            "edge_count": self.edge_count,
            "gap_tol": self.gap_tol,
            "elapsed_seconds": self.elapsed_seconds,
            "timed_out": self.timed_out,
            "dropped_degenerate": self.dropped_degenerate,
            "loops": [loop.to_record() for loop in self.loops],
        }


@dataclass(frozen=True)
class AtomicEdge:
    """One noded, undirected planar edge with every contributing source."""

    start: Point2
    end: Point2
    source_refs: Tuple[Mapping[str, Any], ...]

    @property
    def length(self) -> float:
        return math.hypot(self.end[0] - self.start[0], self.end[1] - self.start[1])

    def to_record(self) -> dict[str, Any]:
        return {
            "start": list(self.start),
            "end": list(self.end),
            "length": self.length,
            "source_refs": [dict(item) for item in self.source_refs],
        }


@dataclass(frozen=True)
class AtomicFace:
    """A minimal bounded planar face.

    ``vertices`` is the counter-clockwise outer boundary.  ``holes`` contains
    clockwise-independent rings of disconnected components directly inside
    that boundary.  Boundary edges retain all contributing source mappings.
    """

    vertices: Tuple[Point2, ...]
    holes: Tuple[Tuple[Point2, ...], ...]
    area: float
    perimeter: float
    boundary_edges: Tuple[AtomicEdge, ...]

    @property
    def bbox(self) -> Tuple[float, float, float, float]:
        xs = [point[0] for point in self.vertices]
        ys = [point[1] for point in self.vertices]
        return (min(xs), min(ys), max(xs), max(ys))

    @property
    def source_refs(self) -> Tuple[Mapping[str, Any], ...]:
        return _merge_source_refs(
            ref for edge in self.boundary_edges for ref in edge.source_refs
        )

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "AtomicPlanarFace",
            "vertices": [list(point) for point in self.vertices],
            "holes": [
                [list(point) for point in ring]
                for ring in self.holes
            ],
            "area": self.area,
            "perimeter": self.perimeter,
            "bbox": list(self.bbox),
            "boundary_edges": [edge.to_record() for edge in self.boundary_edges],
            "source_refs": [dict(item) for item in self.source_refs],
        }


@dataclass(frozen=True)
class AtomicFaceResult:
    """Deterministic planar subdivision result, including unresolved topology."""

    faces: Tuple[AtomicFace, ...]
    edges: Tuple[AtomicEdge, ...]
    input_edge_count: int
    candidate_pair_count: int
    dangling_node_count: int
    pruned_edge_count: int
    pruned_edges: Tuple[AtomicEdge, ...]
    invalid_walk_count: int
    invalid_component_count: int
    dropped_degenerate: int
    snap_tol: float

    @property
    def status(self) -> str:
        if self.invalid_component_count:
            return "partial_invalid_planar_components"
        if self.pruned_edge_count:
            return "resolved_with_pruned_open_chains"
        return "resolved"

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "AtomicFaceResult",
            "status": self.status,
            "face_count": len(self.faces),
            "edge_count": len(self.edges),
            "input_edge_count": self.input_edge_count,
            "candidate_pair_count": self.candidate_pair_count,
            "dangling_node_count": self.dangling_node_count,
            "pruned_edge_count": self.pruned_edge_count,
            "pruned_edges": [edge.to_record() for edge in self.pruned_edges],
            "invalid_walk_count": self.invalid_walk_count,
            "invalid_component_count": self.invalid_component_count,
            "dropped_degenerate": self.dropped_degenerate,
            "snap_tol": self.snap_tol,
            "faces": [face.to_record() for face in self.faces],
        }


def shoelace_area(vertices: Sequence[Point2]) -> float:
    """多边形无符号面积（shoelace）。"""

    n = len(vertices)
    acc = 0.0
    for i in range(n):
        x0, y0 = vertices[i]
        x1, y1 = vertices[(i + 1) % n]
        acc += x0 * y1 - x1 * y0
    return abs(acc) / 2.0


def explode_polyline(
    points: Sequence[Sequence[float]],
    *,
    closed: bool,
    source_ref: Mapping[str, Any],
) -> list[SegmentInput]:
    """把多段线顶点序列炸成独立线段（每段共享同一 source_ref）。

    用于"闭合轮廓拆散重拼"的受控验证，以及把 CAD-IR lwpolyline
    几何转为成环输入。
    """

    segs: list[SegmentInput] = []
    pts = [(float(p[0]), float(p[1])) for p in points]
    pair_count = len(pts) if closed else len(pts) - 1
    for i in range(pair_count):
        a = pts[i]
        b = pts[(i + 1) % len(pts)]
        if a != b:
            segs.append(SegmentInput(start=a, end=b, source_ref=source_ref))
    return segs


# ---------------------------------------------------------------------------
# 预处理：T 形/十字交点打断（edgeminer 只认端点邻接，交叉点必须先变成端点）
# ---------------------------------------------------------------------------


def _segment_intersection_params(
    a: SegmentInput, b: SegmentInput, tol: float
) -> Tuple[list[float], list[float]]:
    """返回线段 a、b 上需要打断的参数 t（0..1，不含两端）。

    覆盖三种情形：真交叉、端点搭在对方中段（T 形）、共线重叠
    （把对方落在自己跨度内的端点也作为打断点）。
    """

    ax, ay = a.start
    bx, by = a.end
    cx, cy = b.start
    dx, dy = b.end
    r = (bx - ax, by - ay)
    s = (dx - cx, dy - cy)
    denom = r[0] * s[1] - r[1] * s[0]
    len_a = math.hypot(*r)
    len_b = math.hypot(*s)
    if len_a <= tol or len_b <= tol:
        return [], []
    cuts_a: list[float] = []
    cuts_b: list[float] = []
    eps_a = tol / len_a
    eps_b = tol / len_b
    if abs(denom) > 1e-12 * len_a * len_b:
        qp = (cx - ax, cy - ay)
        t = (qp[0] * s[1] - qp[1] * s[0]) / denom
        u = (qp[0] * r[1] - qp[1] * r[0]) / denom
        if -eps_a <= t <= 1 + eps_a and -eps_b <= u <= 1 + eps_b:
            if eps_a < t < 1 - eps_a:
                cuts_a.append(t)
            if eps_b < u < 1 - eps_b:
                cuts_b.append(u)
        return cuts_a, cuts_b
    # 平行：检查是否共线并互相投影端点
    qp = (cx - ax, cy - ay)
    cross = qp[0] * r[1] - qp[1] * r[0]
    if abs(cross) / len_a > tol:
        return [], []
    for px, py in (b.start, b.end):
        t = ((px - ax) * r[0] + (py - ay) * r[1]) / (len_a * len_a)
        if eps_a < t < 1 - eps_a:
            cuts_a.append(t)
    for px, py in (a.start, a.end):
        u = ((px - cx) * s[0] + (py - cy) * s[1]) / (len_b * len_b)
        if eps_b < u < 1 - eps_b:
            cuts_b.append(u)
    return cuts_a, cuts_b


def node_segments(
    segments: Sequence[SegmentInput], *, tol: float = 1e-6
) -> list[SegmentInput]:
    """把线段集合在所有相互交点处打断（noding），source_ref 原样继承。

    O(n²) 两两求交，适用于已按图层/区域裁小的候选集（几十~几百条）。
    完全重合的子段按端点圆整键去重，保留先出现者的 source_ref。
    """

    all_cuts: list[list[float]] = [[] for _ in segments]
    for i in range(len(segments)):
        for j in range(i + 1, len(segments)):
            cuts_i, cuts_j = _segment_intersection_params(
                segments[i], segments[j], tol
            )
            all_cuts[i].extend(cuts_i)
            all_cuts[j].extend(cuts_j)

    def _key(p: Point2, q: Point2) -> Tuple[Point2, Point2]:
        rp = (round(p[0] / tol) * tol, round(p[1] / tol) * tol)
        rq = (round(q[0] / tol) * tol, round(q[1] / tol) * tol)
        return (rp, rq) if rp <= rq else (rq, rp)

    seen: set[Tuple[Point2, Point2]] = set()
    result: list[SegmentInput] = []
    for seg, cuts in zip(segments, all_cuts):
        ts = sorted({0.0, 1.0, *cuts})
        ax, ay = seg.start
        vx, vy = seg.end[0] - ax, seg.end[1] - ay
        for t0, t1 in zip(ts, ts[1:]):
            p = (ax + vx * t0, ay + vy * t0)
            q = (ax + vx * t1, ay + vy * t1)
            if math.hypot(q[0] - p[0], q[1] - p[1]) <= tol:
                continue
            key = _key(p, q)
            if key in seen:
                continue
            seen.add(key)
            result.append(SegmentInput(start=p, end=q, source_ref=seg.source_ref))
    return result


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def find_closed_loops(
    segments: Iterable[SegmentInput],
    *,
    gap_tol: float,
    timeout: float = DEFAULT_TIMEOUT,
    max_edges: int = DEFAULT_MAX_EDGES,
) -> LoopSearchResult:
    """在线段集合中找全部简单闭合环。

    Args:
        segments: 世界坐标线段（source_ref 透传到结果环的证据引用）。
        gap_tol: 端点吸附容差（世界单位；出图比例 100 时 1mm 图纸≈100）。
        timeout: 回溯超时秒数。超时不抛错，返回部分解并置 timed_out=True。
        max_edges: 输入裁剪护栏；超过直接抛 :class:`LoopSearchRejected`。

    Raises:
        LoopSearchRejected: 边数超过 max_edges。find_all_loops 为 O(n!)
            回溯，必须先按图层/轴网区域过滤把候选边裁小再调用。
    """

    seg_list = list(segments)
    degenerate = [s for s in seg_list if s.length <= max(gap_tol, 1e-12)]
    usable = [s for s in seg_list if s.length > max(gap_tol, 1e-12)]
    if len(usable) > max_edges:
        raise LoopSearchRejected(
            f"输入 {len(usable)} 条边超过护栏 max_edges={max_edges}："
            "find_all_loops 是 O(n!) 回溯，请先按图层/轴网区域过滤，"
            "把候选边裁小后再调用（或显式调大 max_edges 并自担耗时）。"
        )

    edges = [
        _em.make_edge(s.start, s.end, payload=s) for s in usable
    ]
    started = time.perf_counter()
    timed_out = False
    if not edges:
        raw_loops: Sequence[Sequence[_em.Edge]] = ()
    else:
        deposit = _em.Deposit(edges, gap_tol=gap_tol)
        try:
            raw_loops = _em.find_all_loops(deposit, timeout=timeout)
        except _em.TimeoutError as err:
            raw_loops = tuple(tuple(_em.flatten(sol)) for sol in err.solutions)
            timed_out = True
    elapsed = time.perf_counter() - started

    loops = tuple(_loop_from_edges(loop) for loop in raw_loops)
    return LoopSearchResult(
        loops=loops,
        edge_count=len(edges),
        gap_tol=gap_tol,
        elapsed_seconds=elapsed,
        timed_out=timed_out,
        dropped_degenerate=len(degenerate),
    )


def _loop_from_edges(loop_edges: Sequence[_em.Edge]) -> ClosedLoop:
    vertices: list[Point2] = []
    refs: list[Mapping[str, Any]] = []
    seen_refs: set[int] = set()
    perimeter = 0.0
    for edge in loop_edges:
        vertices.append((edge.start.x, edge.start.y))
        perimeter += edge.length
        payload = edge.payload
        if isinstance(payload, SegmentInput):
            marker = id(payload.source_ref)
            if marker not in seen_refs:
                seen_refs.add(marker)
                refs.append(payload.source_ref)
    return ClosedLoop(
        vertices=tuple(vertices),
        area=shoelace_area(vertices),
        perimeter=perimeter,
        edge_count=len(loop_edges),
        source_refs=tuple(refs),
    )


# ---------------------------------------------------------------------------
# Deterministic planar subdivision: atomic bounded faces, not all simple loops
# ---------------------------------------------------------------------------


def find_atomic_planar_faces(
    segments: Iterable[SegmentInput],
    *,
    snap_tol: float = 1e-6,
) -> AtomicFaceResult:
    """Return the minimal bounded faces of a planar segment arrangement.

    This is deliberately separate from :func:`find_closed_loops`:
    ``edgeminer.find_all_loops`` enumerates supersets as well as minimal faces
    and has factorial worst-case behaviour.  Here, segments are noded with a
    sweep-window candidate search, coincident sub-edges merge their complete
    provenance, and a sorted half-edge walk visits every side exactly once.

    ``snap_tol`` is only numeric endpoint tolerance.  It must not be enlarged
    to close semantic gaps such as doors; callers add explicitly justified
    virtual boundary segments before invoking this function.
    """

    if not math.isfinite(snap_tol) or snap_tol <= 0.0:
        raise ValueError("snap_tol must be a positive finite number")
    original = list(segments)
    usable = [item for item in original if item.length > snap_tol]
    dropped = len(original) - len(usable)
    if not usable:
        return AtomicFaceResult(
            faces=(),
            edges=(),
            input_edge_count=len(original),
            candidate_pair_count=0,
            dangling_node_count=0,
            pruned_edge_count=0,
            pruned_edges=(),
            invalid_walk_count=0,
            invalid_component_count=0,
            dropped_degenerate=dropped,
            snap_tol=snap_tol,
        )

    cuts: list[list[float]] = [[] for _item in usable]
    pair_count = 0
    for left, right in _sweep_candidate_pairs(usable, snap_tol):
        pair_count += 1
        cuts_left, cuts_right = _segment_intersection_params(
            usable[left], usable[right], snap_tol
        )
        cuts[left].extend(cuts_left)
        cuts[right].extend(cuts_right)

    fragments: list[tuple[Point2, Point2, Mapping[str, Any]]] = []
    for segment, segment_cuts in zip(usable, cuts):
        ax, ay = segment.start
        dx = segment.end[0] - ax
        dy = segment.end[1] - ay
        ordered = _unique_parameters((0.0, 1.0, *segment_cuts), snap_tol / segment.length)
        for start_t, end_t in zip(ordered, ordered[1:]):
            start = (ax + dx * start_t, ay + dy * start_t)
            end = (ax + dx * end_t, ay + dy * end_t)
            if math.hypot(end[0] - start[0], end[1] - start[1]) <= snap_tol:
                dropped += 1
                continue
            fragments.append((start, end, segment.source_ref))

    nodes = _canonical_nodes(
        [point for start, end, _ref in fragments for point in (start, end)],
        snap_tol,
    )
    merged: dict[tuple[Point2, Point2], list[Mapping[str, Any]]] = {}
    for start, end, source_ref in fragments:
        first = nodes[start]
        second = nodes[end]
        if first == second:
            dropped += 1
            continue
        key = (first, second) if first < second else (second, first)
        merged.setdefault(key, []).append(source_ref)

    edges = tuple(
        AtomicEdge(start=key[0], end=key[1], source_refs=_merge_source_refs(refs))
        for key, refs in sorted(merged.items())
    )
    degree: dict[Point2, int] = {}
    for edge in edges:
        degree[edge.start] = degree.get(edge.start, 0) + 1
        degree[edge.end] = degree.get(edge.end, 0) + 1
    core_edges, pruned_edges = _prune_degree_one_trees(edges)
    faces, invalid_walks, invalid_components = _walk_atomic_faces(
        core_edges, snap_tol
    )
    return AtomicFaceResult(
        faces=faces,
        edges=edges,
        input_edge_count=len(original),
        candidate_pair_count=pair_count,
        dangling_node_count=sum(value == 1 for value in degree.values()),
        pruned_edge_count=len(pruned_edges),
        pruned_edges=pruned_edges,
        invalid_walk_count=invalid_walks,
        invalid_component_count=invalid_components,
        dropped_degenerate=dropped,
        snap_tol=snap_tol,
    )


def _sweep_candidate_pairs(
    segments: Sequence[SegmentInput],
    tol: float,
) -> Iterable[tuple[int, int]]:
    """Yield bbox-overlapping pairs using a deterministic x sweep window."""

    boxes = [
        (
            min(item.start[0], item.end[0]),
            min(item.start[1], item.end[1]),
            max(item.start[0], item.end[0]),
            max(item.start[1], item.end[1]),
        )
        for item in segments
    ]
    order = sorted(
        range(len(segments)),
        key=lambda index: (*boxes[index], index),
    )
    active: list[int] = []
    for current in order:
        left, bottom, _right, top = boxes[current]
        active = [index for index in active if boxes[index][2] >= left - tol]
        for other in active:
            other_box = boxes[other]
            if other_box[3] < bottom - tol or top < other_box[1] - tol:
                continue
            yield (other, current) if other < current else (current, other)
        active.append(current)


def _unique_parameters(values: Iterable[float], tolerance: float) -> list[float]:
    ordered = sorted(max(0.0, min(1.0, float(value))) for value in values)
    unique: list[float] = []
    for value in ordered:
        if unique and abs(value - unique[-1]) <= tolerance:
            continue
        unique.append(value)
    if not unique or unique[0] != 0.0:
        unique.insert(0, 0.0)
    if unique[-1] != 1.0:
        unique.append(1.0)
    return unique


def _canonical_nodes(points: Sequence[Point2], tolerance: float) -> dict[Point2, Point2]:
    """Merge endpoint/intersection points transitively within ``tolerance``."""

    unique = sorted(set(points))
    parent = list(range(len(unique)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    buckets: dict[tuple[int, int], list[int]] = {}
    for index, point in enumerate(unique):
        bucket = (
            math.floor(point[0] / tolerance),
            math.floor(point[1] / tolerance),
        )
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for other in buckets.get((bucket[0] + dx, bucket[1] + dy), ()):
                    candidate = unique[other]
                    if math.hypot(
                        point[0] - candidate[0], point[1] - candidate[1]
                    ) <= tolerance:
                        first, second = find(index), find(other)
                        if first != second:
                            parent[max(first, second)] = min(first, second)
        buckets.setdefault(bucket, []).append(index)

    members: dict[int, list[Point2]] = {}
    for index, point in enumerate(unique):
        members.setdefault(find(index), []).append(point)
    canonical = {
        root: (
            sum(point[0] for point in group) / len(group),
            sum(point[1] for point in group) / len(group),
        )
        for root, group in members.items()
    }
    return {point: canonical[find(index)] for index, point in enumerate(unique)}


def _prune_degree_one_trees(
    edges: Sequence[AtomicEdge],
) -> tuple[Tuple[AtomicEdge, ...], Tuple[AtomicEdge, ...]]:
    """Return the graph 2-core and every iteratively removed tree edge."""

    incident: dict[Point2, set[int]] = {}
    for index, edge in enumerate(edges):
        incident.setdefault(edge.start, set()).add(index)
        incident.setdefault(edge.end, set()).add(index)
    degree = {node: len(indexes) for node, indexes in incident.items()}
    queue = [node for node, value in degree.items() if value == 1]
    heapq.heapify(queue)
    active = set(range(len(edges)))
    pruned: set[int] = set()
    while queue:
        node = heapq.heappop(queue)
        if degree.get(node) != 1:
            continue
        candidates = incident[node].intersection(active)
        if len(candidates) != 1:
            continue
        edge_index = next(iter(candidates))
        active.remove(edge_index)
        pruned.add(edge_index)
        edge = edges[edge_index]
        for endpoint in (edge.start, edge.end):
            degree[endpoint] -= 1
            if degree[endpoint] == 1:
                heapq.heappush(queue, endpoint)
    return (
        tuple(edges[index] for index in sorted(active)),
        tuple(edges[index] for index in sorted(pruned)),
    )


def _edge_components(edges: Sequence[AtomicEdge]) -> list[Tuple[AtomicEdge, ...]]:
    incident: dict[Point2, set[int]] = {}
    for index, edge in enumerate(edges):
        incident.setdefault(edge.start, set()).add(index)
        incident.setdefault(edge.end, set()).add(index)
    remaining = set(range(len(edges)))
    components: list[Tuple[AtomicEdge, ...]] = []
    while remaining:
        seed = min(remaining)
        stack = [seed]
        indexes: set[int] = set()
        while stack:
            index = stack.pop()
            if index in indexes:
                continue
            indexes.add(index)
            edge = edges[index]
            neighbours = incident[edge.start] | incident[edge.end]
            stack.extend(sorted(neighbours - indexes, reverse=True))
        remaining.difference_update(indexes)
        components.append(tuple(edges[index] for index in sorted(indexes)))
    return components


def _walk_atomic_faces(
    edges: Sequence[AtomicEdge],
    tolerance: float,
) -> tuple[Tuple[AtomicFace, ...], int, int]:
    rings: list[tuple[Tuple[Point2, ...], Tuple[AtomicEdge, ...]]] = []
    invalid_walks = 0
    invalid_components = 0
    for component in _edge_components(edges):
        component_rings, component_invalid = _walk_component_rings(
            component, tolerance
        )
        if component_invalid:
            invalid_walks += component_invalid
            invalid_components += 1
            continue
        rings.extend(component_rings)
    faces = _rings_to_faces(rings, tolerance)
    return tuple(sorted(faces, key=_face_sort_key)), invalid_walks, invalid_components


def _walk_component_rings(
    edges: Sequence[AtomicEdge],
    tolerance: float,
) -> tuple[list[tuple[Tuple[Point2, ...], Tuple[AtomicEdge, ...]]], int]:
    edge_by_key = {
        (edge.start, edge.end): edge
        for edge in edges
    }
    neighbours: dict[Point2, list[Point2]] = {}
    for edge in edges:
        neighbours.setdefault(edge.start, []).append(edge.end)
        neighbours.setdefault(edge.end, []).append(edge.start)
    for origin, targets in neighbours.items():
        targets.sort(
            key=lambda point: (
                math.atan2(point[1] - origin[1], point[0] - origin[0]),
                point,
            )
        )

    visited: set[tuple[Point2, Point2]] = set()
    rings: list[tuple[Tuple[Point2, ...], Tuple[AtomicEdge, ...]]] = []
    invalid = 0
    directed = sorted(
        (start, end)
        for edge in edges
        for start, end in ((edge.start, edge.end), (edge.end, edge.start))
    )
    max_steps = max(1, 2 * len(edges) + 1)
    for seed in directed:
        if seed in visited:
            continue
        current = seed
        walk: list[tuple[Point2, Point2]] = []
        local: set[tuple[Point2, Point2]] = set()
        closed = False
        for _step in range(max_steps):
            if current in local:
                closed = current == seed
                break
            if current in visited:
                break
            local.add(current)
            walk.append(current)
            start, end = current
            around = neighbours[end]
            try:
                reverse_index = around.index(start)
            except ValueError:
                break
            next_point = around[(reverse_index - 1) % len(around)]
            current = (end, next_point)
        if closed:
            visited.update(local)
        else:
            visited.update(local)
            invalid += 1
            continue
        vertices = tuple(item[0] for item in walk)
        if len(vertices) < 3 or len(set(vertices)) != len(vertices):
            invalid += 1
            continue
        signed_area = _signed_area(vertices)
        if signed_area <= tolerance * tolerance:
            continue
        canonical_vertices = _canonical_ring(vertices)
        boundary_edges = tuple(
            edge_by_key[(a, b) if a < b else (b, a)]
            for a, b in zip(
                canonical_vertices,
                (*canonical_vertices[1:], canonical_vertices[0]),
            )
        )
        rings.append((canonical_vertices, boundary_edges))

    return rings, invalid


def _rings_to_faces(
    rings: Sequence[tuple[Tuple[Point2, ...], Tuple[AtomicEdge, ...]]],
    tolerance: float,
) -> list[AtomicFace]:
    """Attach directly contained disconnected rings as holes of their parent."""

    parent: dict[int, int] = {}
    areas = [shoelace_area(vertices) for vertices, _edges in rings]
    edge_keys = [
        {
            (edge.start, edge.end) if edge.start < edge.end else (edge.end, edge.start)
            for edge in edges
        }
        for _vertices, edges in rings
    ]
    for child, (vertices, _edges) in enumerate(rings):
        point = _ring_interior_probe(vertices, tolerance)
        containers = [
            candidate
            for candidate, (outer, _outer_edges) in enumerate(rings)
            if candidate != child
            and areas[candidate] > areas[child]
            and edge_keys[candidate].isdisjoint(edge_keys[child])
            and _point_in_ring_strict(point, outer, tolerance)
        ]
        if containers:
            parent[child] = min(containers, key=lambda index: areas[index])

    faces: list[AtomicFace] = []
    for index, (vertices, outer_edges) in enumerate(rings):
        children = sorted(
            (child for child, owner in parent.items() if owner == index),
            key=lambda child: rings[child][0],
        )
        holes = tuple(rings[child][0] for child in children)
        hole_edges = tuple(edge for child in children for edge in rings[child][1])
        area = areas[index] - sum(areas[child] for child in children)
        if area <= tolerance * tolerance:
            continue
        perimeter = _ring_perimeter(vertices) + sum(
            _ring_perimeter(rings[child][0]) for child in children
        )
        faces.append(
            AtomicFace(
                vertices=vertices,
                holes=holes,
                area=area,
                perimeter=perimeter,
                boundary_edges=(*outer_edges, *hole_edges),
            )
        )
    return faces


def _signed_area(vertices: Sequence[Point2]) -> float:
    return sum(
        vertices[index][0] * vertices[(index + 1) % len(vertices)][1]
        - vertices[(index + 1) % len(vertices)][0] * vertices[index][1]
        for index in range(len(vertices))
    ) / 2.0


def _canonical_ring(vertices: Sequence[Point2]) -> Tuple[Point2, ...]:
    ring = tuple(vertices)
    if _signed_area(ring) < 0.0:
        ring = tuple(reversed(ring))
    rotations = [ring[index:] + ring[:index] for index in range(len(ring))]
    return min(rotations)


def _ring_perimeter(vertices: Sequence[Point2]) -> float:
    return sum(
        math.hypot(
            vertices[(index + 1) % len(vertices)][0] - vertices[index][0],
            vertices[(index + 1) % len(vertices)][1] - vertices[index][1],
        )
        for index in range(len(vertices))
    )


def _ring_interior_probe(vertices: Sequence[Point2], tolerance: float) -> Point2:
    """Return a point just inside the first counter-clockwise edge."""

    start, end = vertices[0], vertices[1]
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    if length <= tolerance:
        return start
    offset = max(tolerance * 4.0, min(length * 1e-6, 1e-3))
    return (
        (start[0] + end[0]) / 2.0 - dy / length * offset,
        (start[1] + end[1]) / 2.0 + dx / length * offset,
    )


def _point_in_ring_strict(
    point: Point2,
    vertices: Sequence[Point2],
    tolerance: float,
) -> bool:
    inside = False
    x, y = point
    for start, end in zip(vertices, (*vertices[1:], vertices[0])):
        if _point_segment_distance(point, start, end) <= tolerance:
            return False
        if (start[1] > y) == (end[1] > y):
            continue
        crossing_x = start[0] + (y - start[1]) * (end[0] - start[0]) / (
            end[1] - start[1]
        )
        if crossing_x > x:
            inside = not inside
    return inside


def _point_segment_distance(point: Point2, start: Point2, end: Point2) -> float:
    dx, dy = end[0] - start[0], end[1] - start[1]
    length_sq = dx * dx + dy * dy
    if length_sq <= 0.0:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    parameter = max(
        0.0,
        min(
            1.0,
            ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy)
            / length_sq,
        ),
    )
    nearest = (start[0] + parameter * dx, start[1] + parameter * dy)
    return math.hypot(point[0] - nearest[0], point[1] - nearest[1])


def _merge_source_refs(
    refs: Iterable[Mapping[str, Any]],
) -> Tuple[Mapping[str, Any], ...]:
    by_key: dict[str, Mapping[str, Any]] = {}
    for ref in refs:
        if not isinstance(ref, Mapping):
            continue
        try:
            key = json.dumps(ref, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError):
            key = repr(sorted((str(name), repr(value)) for name, value in ref.items()))
        by_key.setdefault(key, dict(ref))
    return tuple(by_key[key] for key in sorted(by_key))


def _face_sort_key(face: AtomicFace) -> tuple[Any, ...]:
    return (face.vertices, face.holes)


def filter_loops(
    loops: Sequence[ClosedLoop],
    *,
    min_area: Optional[float] = None,
    max_area: Optional[float] = None,
    max_aspect_ratio: Optional[float] = None,
) -> list[ClosedLoop]:
    """按面积/长宽比过滤环（如剔除梁双线自身构成的细长环）。

    长宽比用环 bbox 的长边/短边近似（轴对齐图纸够用）。
    """

    kept: list[ClosedLoop] = []
    for loop in loops:
        if min_area is not None and loop.area < min_area:
            continue
        if max_area is not None and loop.area > max_area:
            continue
        if max_aspect_ratio is not None:
            x0, y0, x1, y1 = loop.bbox
            w, h = x1 - x0, y1 - y0
            short = min(w, h)
            aspect = float("inf") if short <= 0 else max(w, h) / short
            if aspect > max_aspect_ratio:
                continue
        kept.append(loop)
    return kept
