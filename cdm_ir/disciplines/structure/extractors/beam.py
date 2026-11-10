"""梁提取器：双线配对 + 平法引线回填（B01 梁平面）。

对应 docs/m3-几何通道探底报告.md 第 C/E 节的实测结论：

- 梁 = 双线表达：同向平行、间距 100–600 的两簇共线线段配成一道梁，
  双线间距即绘制梁宽；中线为梁轴。
- 集中标注/编号标注通过**指示路径**与梁确定性绑定：
  近文字的一端在对象外，另一端落到梁双线带内。同页同类标注
  旁边反复出现的路径型才是标注段；直线、折线、圆弧只是画法。
  这比"就近文本"可靠——标注可以离对象很远，只有指示路径
  给出归属。
- 板身份见 :mod:`cdm_ir.disciplines.structure.extractors.slab`。
  本模块提供梁双线、`pair_beam_runs`（墙厚带复用）和板厚定义文字。
- 板平面（S01）无轴网解出的视图变换时，用两页共有的周边实线梁
  （BEAM 图层外边线）推导确定性平移，把板胞落到建筑局部坐标。

纯确定性代码：数值全部来自线几何与既有平法解析产物
（knowledge/rebar-notation/rebar_notation.json），不调用 LLM，
解不出的字段保持缺失。
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.bindings.span_supports import parse_mark_span_text
from cdm_ir.dialects import get_dialect_pack
from cdm_ir.spatial.axis_geometry import overlay_insert_source_refs
from cdm_ir.spatial.grids import GRID_UNIT
from cdm_ir.primitives.leaders import (  # noqa: F401  引线原语已搬家，保留再导出
    LEADER_TEXT_TOL,
    ViewLine,
    _bbox_point_distance,
    bbox_point_distance,
    compose_shared_endpoint_leaders,
    follow_indicator,
    indicator_has_text_bar,
    indicator_host_tol,
    indicator_max_extent,
    indicator_text_end,
    indicator_text_tol,
    indicators_near_text,
    leader_object_anchor,
    leader_part_handles,
    leader_text_distance,
    path_extent,
    path_topology_signature,
    point_in_ring,
    point_ring_distance,
    point_segment_distance,
    sheet_indicator_consensus,
    text_bar_axis,
    text_characteristic_size,
)
from cdm_ir.primitives.leaders import apply_matrix_point as _apply_matrix_point
from cdm_ir.spatial.cells import (
    AxisSegment,
    axis_segment,
    cluster_positions,
    merged_intervals,
    rectilinear_cells,
)

SCHEMA_VERSION = "0.1.0"
BEAM_BAND_RULE_ID = "beam_band"

#: 梁双线间距的允许范围（mm）。
MIN_BEAM_WIDTH = 100.0
MAX_BEAM_WIDTH = 600.0
#: 引线端点落入梁双线带的横向放宽量（mm）。
LEADER_BAND_TOL = 80.0
#: 引线端点沿梁向允许超出梁跨度的量（mm）。
LEADER_ALONG_TOL = 300.0
#: 跨页周边梁对齐推导平移时两侧残差的一致性容差（mm）。
TRANSLATION_TOL = 5.0
#: 板胞最小边长（mm），过滤掉梁双线自身缝隙。
MIN_CELL_SIZE = 800.0
#: 同轴梁跨柱间合并：中线必须落在同一轴上。
#: 50–150mm 的平移是另一道偏轴线，不能并进通梁。
COLLINEAR_CENTER_TOL = 25.0
COLLINEAR_MAX_GAP = 900.0
#: 通梁合并时抹掉交叉梁/次柱留下的窄缝，保留 ≥500 的轴列柱间断。
COLLINEAR_SPAN_JOIN_TOL = 400.0
#: 双线中间再画梁轴：半宽小于常见梁宽时按一根梁收，不整组丢掉。
#: 0/250/500 半宽 250，仍是两道梁或一根宽梁的歧义，不走这条。
CENTERLINE_HALF_MAX = 175.0
CENTERLINE_OUTER_MAX = 400.0
CENTERLINE_MID_TOL = 20.0

TOP_ELEVATION_RE = re.compile(r"梁顶标高\s*(?P<value>[-−]?\d+(?:\.\d+)?)")
SLAB_THICKNESS_DEF_RE = re.compile(
    r"^(?P<mark>[A-Z]{1,4}\d+[A-Za-z]?)\s+h\s*=\s*(?P<thickness>\d{2,4})$"
)
SLAB_MARK_RE = re.compile(r"^[A-Z]{1,4}\d+[A-Za-z]?$")
SLAB_TOP_DEFAULT_NOTE_RE = re.compile(r"未注明[^。;；]{0,10}板顶(?:面)?标高为\s*H")
#: 平法集中首行连写截面：`KL1(3) 300x750` / `300×750` / `300X750`。
PINGFA_SECTION_RE = re.compile(
    r"(?P<width>\d{2,4})\s*[xX×]\s*(?P<depth>\d{2,4})"
)
#: 区外后浇带/止水带大样标题。平面构件禁止从这里抄号。
DETAIL_COPY_TITLE_RE = re.compile(
    r"(后浇带|止水带).{0,16}(大样|构造|详图|节点)"
    r"|(大样|构造|详图|节点).{0,16}(后浇带|止水带)"
)
DETAIL_COPY_RADIUS = 12000.0

#: 梁线图层弱证据：叶名含 BEAM 且不含排除词。不是配对硬门槛。
BEAM_LINE_EXCLUDES = ("REIN", "TEXT", "NUM", "JZ", "_DE")

#: 平面构件边：只排除轴网/图签/尺寸/钢筋示意。不要求层名含 BEAM。
#: 院名等编码在方言包 ``plan_line_exclude_tokens``，不写死在本提取器。
_GENERIC_PLAN_LINE_EXCLUDES = (
    "AXIS",
    "轴",
    "图签",
    "TITLE",
    "TBL",
    "TBLK",
    "VIEWPORT",
    "REIN",
    "DIM",
    "尺寸",
    "BARCODE",
    "ANNO",
    "NUMB",
    "TABS",
    "标注",
    "GRID",
    "CTEXT",
    "TEXT",
    "说明",
)


# ---------------------------------------------------------------------------
# 基础数据结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BeamRun:
    """一道梁：双线配对结果（中线 + 宽 + 跨度信息）。"""

    orientation: str  # "h" 水平（y=const）| "v" 垂直（x=const）
    center: float
    width: float
    extent: tuple[float, float]
    span_count: int
    gap_intervals: tuple[tuple[float, float], ...]
    lines: tuple[ViewLine, ...]

    @property
    def start_point(self) -> tuple[float, float]:
        if self.orientation == "h":
            return (self.extent[0], self.center)
        return (self.center, self.extent[0])

    @property
    def end_point(self) -> tuple[float, float]:
        if self.orientation == "h":
            return (self.extent[1], self.center)
        return (self.center, self.extent[1])

    @property
    def midpoint(self) -> tuple[float, float]:
        mid = (self.extent[0] + self.extent[1]) / 2.0
        if self.orientation == "h":
            return (mid, self.center)
        return (self.center, mid)

    @property
    def band_bbox(self) -> tuple[float, float, float, float]:
        half = self.width / 2.0
        if self.orientation == "h":
            return (
                self.extent[0],
                self.center - half,
                self.extent[1],
                self.center + half,
            )
        return (
            self.center - half,
            self.extent[0],
            self.center + half,
            self.extent[1],
        )

    def contains_anchor(
        self,
        point: Sequence[float],
        *,
        band_tol: float = LEADER_BAND_TOL,
        along_tol: float = LEADER_ALONG_TOL,
    ) -> bool:
        x, y = float(point[0]), float(point[1])
        across, along = (y, x) if self.orientation == "h" else (x, y)
        half = self.width / 2.0 + band_tol
        return (
            self.center - half <= across <= self.center + half
            and self.extent[0] - along_tol <= along <= self.extent[1] + along_tol
        )

    def run_key(self) -> str:
        return json.dumps(
            {
                "orientation": self.orientation,
                "center": round(self.center, 1),
                "extent": [round(self.extent[0], 1), round(self.extent[1], 1)],
            },
            sort_keys=True,
        )


@dataclass(frozen=True)
class PingfaGroup:
    """rebar_notation.json 里一个平法标注组（集中/编号）在本视图局部坐标下的投影。"""

    candidate_id: str
    role: str
    mark: str
    parse: Mapping[str, Any]
    bbox: tuple[float, float, float, float]
    evidence_refs: tuple[str, ...]
    text_height: float | None = None


@dataclass(frozen=True)
class LeaderBinding:
    """一次引线绑定：标注组 → 梁。"""

    group: PingfaGroup
    run: BeamRun
    leader: ViewLine
    text_distance: float


# ---------------------------------------------------------------------------
# 梁双线配对
# ---------------------------------------------------------------------------


def is_beam_edge_layer(layer_leaf: str) -> bool:
    """图层弱证据。配对以平行双线几何为准，不要把本函数加成硬门槛。"""

    upper = str(layer_leaf or "").upper()
    if "BEAM" not in upper:
        return False
    return not any(token in upper for token in BEAM_LINE_EXCLUDES)


def is_plan_member_line(layer_leaf: str) -> bool:
    """平面区可参与梁/墙双线配对的线。无名层交给几何；轴网图签尺寸不进。"""

    upper = str(layer_leaf or "").upper()
    if not upper:
        return True
    excludes = _GENERIC_PLAN_LINE_EXCLUDES + get_dialect_pack().plan_line_exclude_tokens
    return not any(token in upper for token in excludes)


def is_off_plan_detail_title(value: str) -> bool:
    """后浇带/止水带大样标题，不是平面构件编号。"""

    return bool(DETAIL_COPY_TITLE_RE.search(str(value or "")))


def detail_title_centers(
    text_items: Sequence[Mapping[str, Any]],
) -> list[tuple[float, float]]:
    centers: list[tuple[float, float]] = []
    for item in text_items:
        if not is_off_plan_detail_title(str(item.get("value") or "")):
            continue
        center = item.get("center_local") or item.get("center")
        if not isinstance(center, Sequence) or len(center) < 2:
            continue
        centers.append((float(center[0]), float(center[1])))
    return centers


def near_off_plan_detail(
    point: Sequence[float] | None,
    titles: Sequence[Sequence[float]],
    *,
    radius: float = DETAIL_COPY_RADIUS,
) -> bool:
    if point is None or not titles:
        return False
    x, y = float(point[0]), float(point[1])
    return any(math.hypot(x - float(title[0]), y - float(title[1])) <= radius for title in titles)


def annotation_in_plan_envelope(
    center: Sequence[float],
    grid_index: Mapping[str, Any],
    *,
    span_ratio: float = 0.35,
    min_margin: float = 8000.0,
) -> bool:
    """集中标注可落在轴网外一圈；再远就是区外详图，不抄到平面。"""

    axes = grid_index.get("axes") or {}
    numeric = list(axes.get("numeric") or [])
    letter = list(axes.get("letter") or [])
    if not numeric or not letter:
        return True
    xs = [float(item["position"]) for item in numeric]
    ys = [float(item["position"]) for item in letter]
    span = max(max(xs) - min(xs), max(ys) - min(ys))
    margin = max(min_margin, span_ratio * span)
    return (
        min(xs) - margin <= float(center[0]) <= max(xs) + margin
        and min(ys) - margin <= float(center[1]) <= max(ys) + margin
    )


def is_drawn_centerline_triple(
    pos_a: float,
    pos_b: float,
    pos_c: float,
    *,
    min_width: float = MIN_BEAM_WIDTH,
    max_width: float = MAX_BEAM_WIDTH,
) -> bool:
    """三簇是「两边 + 居中梁轴」，不是两道梁抢一张脸。"""

    outer = float(pos_c) - float(pos_a)
    if not (min_width <= outer <= min(max_width, CENTERLINE_OUTER_MAX)):
        return False
    half = outer / 2.0
    if half > CENTERLINE_HALF_MAX:
        return False
    mid = 0.5 * (float(pos_a) + float(pos_c))
    return abs(float(pos_b) - mid) <= max(CENTERLINE_MID_TOL, 0.08 * outer)


def line_ref_tokens(line: ViewLine) -> tuple[str, ...]:
    """一条边的规范引用：source-record、occurrence、cad:、裸 handle。"""

    handle = str(line.handle or "").strip()
    tokens = [
        *line.evidence_refs,
        line.source_record_id,
        line.occurrence_id,
        line.cad_object_ref,
    ]
    if handle:
        tokens.append(handle)
        tokens.append(f"cad:{handle}")
    return tuple(dict.fromkeys(str(item) for item in tokens if item))


def run_evidence_refs(run: BeamRun) -> tuple[str, ...]:
    """一道双线带上的规范证据引用（含全部边线 handle）。"""

    return tuple(
        dict.fromkeys(
            ref
            for line in run.lines
            for ref in line_ref_tokens(line)
        )
    )


def attach_run_face_lines(
    run: BeamRun,
    lines: Sequence[ViewLine],
    *,
    cluster_tol: float = 5.0,
    along_tol: float = 80.0,
) -> BeamRun:
    """已认定梁的两张脸：共线边全部并进 run，不另造一根梁。"""

    extra = _face_lines_for_run(
        run, lines, cluster_tol=cluster_tol, along_tol=along_tol
    )
    if not extra:
        return run
    return BeamRun(
        orientation=run.orientation,
        center=run.center,
        width=run.width,
        extent=run.extent,
        span_count=run.span_count,
        gap_intervals=run.gap_intervals,
        lines=tuple(dict.fromkeys((*run.lines, *extra))),
    )


def _face_lines_for_run(
    run: BeamRun,
    lines: Sequence[ViewLine],
    *,
    cluster_tol: float,
    along_tol: float,
) -> list[ViewLine]:
    half = run.width / 2.0
    faces = (run.center - half, run.center + half)
    seen = {str(line.source_record_id or line.handle or "") for line in run.lines}
    found: list[ViewLine] = []
    for line in lines:
        key = str(line.source_record_id or line.handle or "")
        if not key or key in seen:
            continue
        segment = axis_segment(line.start, line.end, source_ref={"line": line})
        if segment is None or segment.orientation != run.orientation:
            continue
        if not any(abs(segment.position - face) <= cluster_tol for face in faces):
            continue
        if segment.end < run.extent[0] - along_tol or segment.start > run.extent[1] + along_tol:
            continue
        seen.add(key)
        found.append(line)
    return found


def lines_on_rect_boundary(
    bbox: Sequence[float],
    lines: Sequence[ViewLine],
    *,
    tol: float = 8.0,
) -> list[ViewLine]:
    """落在已认定柱/板矩形四边上的轴平行边。"""

    if len(bbox) != 4:
        return []
    x0, y0, x1, y1 = (float(item) for item in bbox)
    found: list[ViewLine] = []
    seen: set[str] = set()
    for line in lines:
        key = str(line.source_record_id or line.handle or "")
        if not key or key in seen:
            continue
        segment = axis_segment(line.start, line.end, source_ref={"line": line})
        if segment is None:
            continue
        if segment.orientation == "h":
            if abs(segment.position - y0) > tol and abs(segment.position - y1) > tol:
                continue
            if segment.end < x0 - tol or segment.start > x1 + tol:
                continue
        else:
            if abs(segment.position - x0) > tol and abs(segment.position - x1) > tol:
                continue
            if segment.end < y0 - tol or segment.start > y1 + tol:
                continue
        seen.add(key)
        found.append(line)
    return found


def beam_edge_records(run: BeamRun) -> list[dict[str, Any]]:
    """配对成功的双线边：每条边一行，带规范 source-record 引用。"""

    edges: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in run.lines:
        key = str(line.source_record_id or line.handle or "")
        if not key or key in seen:
            continue
        seen.add(key)
        edges.append(
            {
                "kind": "beam_edge",
                "basis": BEAM_BAND_RULE_ID,
                "handle": line.handle,
                "layer_leaf": line.layer_leaf,
                "source_record_id": line.source_record_id,
                "occurrence_id": line.occurrence_id,
                "cad_object_ref": line.cad_object_ref,
                "evidence_refs": list(line_ref_tokens(line)),
            }
        )
    return edges


def pair_beam_runs(
    lines: Sequence[ViewLine],
    *,
    min_width: float = MIN_BEAM_WIDTH,
    max_width: float = MAX_BEAM_WIDTH,
    cluster_tol: float = 5.0,
    span_join_tol: float = 60.0,
) -> tuple[list[BeamRun], dict[str, Any]]:
    """把平行双线两两配对成 BeamRun；返回 (runs, 诊断统计)。

    这是梁带 / 墙带共用的几何模板。间距语义由 ``min_width`` /
    ``max_width`` 决定（梁宽 100–600，墙厚另给）。图层名不是门槛。

    三簇跳过只在中间簇与两侧都有纵向重叠时才触发——不同开间里
    碰巧间距合法的线不能互相否决。相邻贪心之后，再对剩余簇按
    重叠配对，最后把同轴、柱宽间断的几段并成一道通梁。
    """

    segments: list[tuple[AxisSegment, ViewLine]] = []
    skipped_oblique = 0
    for line in lines:
        segment = axis_segment(line.start, line.end, source_ref={"line": line})
        if segment is None:
            skipped_oblique += 1
            continue
        segments.append((segment, line))

    runs: list[BeamRun] = []
    unpaired: list[float] = []
    ambiguous: list[float] = []
    second_pass_pairs = 0
    centerline_triples = 0
    for orientation in ("h", "v"):
        oriented = [seg for seg, _ in segments if seg.orientation == orientation]
        clusters = cluster_positions(oriented, tol=cluster_tol)
        used: set[int] = set()
        index = 0
        while index < len(clusters) - 1:
            if index in used:
                index += 1
                continue
            position, members = clusters[index]
            next_position, next_members = clusters[index + 1]
            gap = next_position - position
            if not (min_width <= gap <= max_width):
                index += 1
                continue
            # 三簇都合法宽、且存在同一纵向区段同时看见三张脸，才是归属歧义。
            # 中间簇落在外缘中点、半宽又小于常见梁宽：那是梁轴，按外缘收。
            if (
                index + 2 < len(clusters)
                and min_width
                <= clusters[index + 2][0] - next_position
                <= max_width
            ):
                intervals_a = merged_intervals(members, join_tol=span_join_tol)
                intervals_b = merged_intervals(next_members, join_tol=span_join_tol)
                intervals_c = merged_intervals(
                    clusters[index + 2][1], join_tol=span_join_tol
                )
                if _three_way_overlap(intervals_a, intervals_b, intervals_c) > 1.0:
                    pos_c = clusters[index + 2][0]
                    if is_drawn_centerline_triple(
                        position,
                        next_position,
                        pos_c,
                        min_width=min_width,
                        max_width=max_width,
                    ):
                        run = _run_from_clusters(
                            orientation,
                            position,
                            members,
                            pos_c,
                            clusters[index + 2][1],
                            span_join_tol=span_join_tol,
                            extra_members=next_members,
                        )
                        if run is not None:
                            runs.append(run)
                            used.update({index, index + 1, index + 2})
                            centerline_triples += 1
                            index += 3
                            continue
                    ambiguous.extend(
                        [position, next_position, clusters[index + 2][0]]
                    )
                    used.update({index, index + 1, index + 2})
                    index += 3
                    continue
            run = _run_from_clusters(
                orientation,
                position,
                members,
                next_position,
                next_members,
                span_join_tol=span_join_tol,
            )
            if run is None:
                index += 1
                continue
            runs.append(run)
            used.update({index, index + 1})
            index += 2
        leftover = [i for i in range(len(clusters)) if i not in used]
        leftovers: list[tuple[float, int, int]] = []
        for first, second in itertools.combinations(leftover, 2):
            pos_a, mem_a = clusters[first]
            pos_b, mem_b = clusters[second]
            gap = pos_b - pos_a
            if not (min_width <= gap <= max_width):
                continue
            intervals_a = merged_intervals(mem_a, join_tol=span_join_tol)
            intervals_b = merged_intervals(mem_b, join_tol=span_join_tol)
            overlap = _interval_overlap(intervals_a, intervals_b)
            if not _enough_interval_overlap(intervals_a, intervals_b, overlap):
                continue
            leftovers.append((overlap, first, second))
        leftovers.sort(reverse=True)
        for _, first, second in leftovers:
            if first in used or second in used:
                continue
            run = _run_from_clusters(
                orientation,
                clusters[first][0],
                clusters[first][1],
                clusters[second][0],
                clusters[second][1],
                span_join_tol=span_join_tol,
            )
            if run is None:
                continue
            runs.append(run)
            used.update({first, second})
            second_pass_pairs += 1
        unpaired.extend(
            clusters[i][0] for i in range(len(clusters)) if i not in used
        )
    before_merge = len(runs)
    runs = merge_collinear_beam_runs(
        runs, span_join_tol=COLLINEAR_SPAN_JOIN_TOL
    )
    diagnostics = {
        "input_lines": len(lines),
        "skipped_oblique": skipped_oblique,
        "paired_runs": len(runs),
        "second_pass_pairs": second_pass_pairs,
        "merged_collinear_runs": before_merge - len(runs),
        "centerline_triples": centerline_triples,
        "unpaired_axis_positions": [round(value, 1) for value in sorted(unpaired)],
        "ambiguous_axis_positions": [round(value, 1) for value in sorted(ambiguous)],
    }
    runs.sort(key=lambda run: (run.orientation, run.center))
    return runs, diagnostics


def merge_collinear_beam_runs(
    runs: Sequence[BeamRun],
    *,
    center_tol: float = COLLINEAR_CENTER_TOL,
    max_gap: float = COLLINEAR_MAX_GAP,
    span_join_tol: float = COLLINEAR_SPAN_JOIN_TOL,
) -> list[BeamRun]:
    """把同向、中线重合、中间只隔一道柱宽的梁段并成通梁。

    中线错开超过 ``center_tol`` 的段落（B 轴 1–2 / 7–8 偏下）保持独立。
    """

    merged: list[BeamRun] = []
    for orientation in ("h", "v"):
        group = [run for run in runs if run.orientation == orientation]
        group.sort(key=lambda run: run.extent[0])
        changed = True
        while changed:
            changed = False
            nxt: list[BeamRun] = []
            skip: set[int] = set()
            for index, run in enumerate(group):
                if index in skip:
                    continue
                partner_index = None
                for other_index in range(index + 1, len(group)):
                    if other_index in skip:
                        continue
                    other = group[other_index]
                    if abs(other.center - run.center) > center_tol:
                        continue
                    gap = _sequential_gap(run.extent, other.extent)
                    if gap is None or gap > max_gap:
                        continue
                    partner_index = other_index
                    break
                if partner_index is None:
                    nxt.append(run)
                    continue
                nxt.append(_merge_two_runs(run, group[partner_index], span_join_tol))
                skip.add(partner_index)
                changed = True
            group = nxt
        merged.extend(group)
    return merged


def _run_from_clusters(
    orientation: str,
    position: float,
    members: Sequence[AxisSegment],
    next_position: float,
    next_members: Sequence[AxisSegment],
    *,
    span_join_tol: float,
    extra_members: Sequence[AxisSegment] = (),
) -> BeamRun | None:
    intervals_a = merged_intervals(members, join_tol=span_join_tol)
    intervals_b = merged_intervals(next_members, join_tol=span_join_tol)
    if not intervals_a or not intervals_b:
        return None
    overlap = _interval_overlap(intervals_a, intervals_b)
    if not _enough_interval_overlap(intervals_a, intervals_b, overlap):
        return None
    member_lines = tuple(
        item.source_ref["line"]
        for item in (*members, *next_members, *extra_members)
        if isinstance(item.source_ref, Mapping) and item.source_ref.get("line")
    )
    hull = (
        min(intervals_a[0][0], intervals_b[0][0]),
        max(intervals_a[-1][1], intervals_b[-1][1]),
    )
    dominant = intervals_a if len(intervals_a) >= len(intervals_b) else intervals_b
    gaps = tuple(
        (dominant[i][1], dominant[i + 1][0])
        for i in range(len(dominant) - 1)
    )
    return BeamRun(
        orientation=orientation,
        center=(position + next_position) / 2.0,
        width=round(next_position - position, 3),
        extent=hull,
        span_count=max(len(intervals_a), len(intervals_b)),
        gap_intervals=gaps,
        lines=member_lines,
    )


def _enough_interval_overlap(
    first: Sequence[tuple[float, float]],
    second: Sequence[tuple[float, float]],
    overlap: float,
) -> bool:
    shorter = min(_intervals_length(first), _intervals_length(second))
    return shorter > 0.0 and overlap >= 0.5 * shorter


def _three_way_overlap(
    first: Sequence[tuple[float, float]],
    second: Sequence[tuple[float, float]],
    third: Sequence[tuple[float, float]],
) -> float:
    total = 0.0
    for a0, a1 in first:
        for b0, b1 in second:
            low, high = max(a0, b0), min(a1, b1)
            if high <= low:
                continue
            for c0, c1 in third:
                total += max(0.0, min(high, c1) - max(low, c0))
    return total


def _intervals_length(intervals: Sequence[tuple[float, float]]) -> float:
    return sum(end - start for start, end in intervals)


def _sequential_gap(
    first: tuple[float, float],
    second: tuple[float, float],
) -> float | None:
    left, right = (first, second) if first[0] <= second[0] else (second, first)
    if left[1] <= right[0]:
        return right[0] - left[1]
    return None


def _run_intervals(run: BeamRun) -> list[tuple[float, float]]:
    start = run.extent[0]
    intervals: list[tuple[float, float]] = []
    for gap_start, gap_end in run.gap_intervals:
        intervals.append((start, gap_start))
        start = gap_end
    intervals.append((start, run.extent[1]))
    return intervals


def _merge_two_runs(
    first: BeamRun,
    second: BeamRun,
    span_join_tol: float,
) -> BeamRun:
    length_first = first.extent[1] - first.extent[0]
    length_second = second.extent[1] - second.extent[0]
    longer = first if length_first >= length_second else second
    if abs(length_first - length_second) < 0.2 * max(length_first, length_second):
        width = max(first.width, second.width)
    else:
        width = longer.width
    pieces = [
        AxisSegment(first.orientation, first.center, start, end)
        for start, end in _run_intervals(first)
    ]
    pieces.extend(
        AxisSegment(second.orientation, second.center, start, end)
        for start, end in _run_intervals(second)
    )
    merged = merged_intervals(pieces, join_tol=span_join_tol)
    hull = (merged[0][0], merged[-1][1])
    gaps = tuple(
        (merged[index][1], merged[index + 1][0])
        for index in range(len(merged) - 1)
    )
    return BeamRun(
        orientation=first.orientation,
        center=longer.center,
        width=round(width, 3),
        extent=hull,
        span_count=len(merged),
        gap_intervals=gaps,
        lines=tuple(dict.fromkeys((*first.lines, *second.lines))),
    )


def _interval_overlap(
    first: Sequence[tuple[float, float]],
    second: Sequence[tuple[float, float]],
) -> float:
    total = 0.0
    for a0, a1 in first:
        for b0, b1 in second:
            total += max(0.0, min(a1, b1) - max(a0, b0))
    return total


# ---------------------------------------------------------------------------
# 平法标注组与引线绑定
# ---------------------------------------------------------------------------


def parse_mark_span_only(text: str) -> dict[str, Any] | None:
    """Deterministically parse a lone ``JLL3(2)`` / ``JLL3（2A）`` mark line."""

    return parse_mark_span_text(text, require_only=True)


def parse_pingfa_section_mm(text: str) -> list[int] | None:
    """Read ``300x750`` / ``300×750`` / ``300X750`` from the same 平法原文."""

    cleaned = unicodedata.normalize("NFKC", str(text or ""))
    match = PINGFA_SECTION_RE.search(cleaned)
    if match is None:
        return None
    return [int(match.group("width")), int(match.group("depth"))]


def parse_mark_span_and_section(text: str) -> dict[str, Any] | None:
    """Same-line 平法首行：编号 + 跨数，有 ``b×h`` 则升为集中标注。

    ``L4(1)`` 仍是仅编号。``KL1(3) 300x750`` 写出 ``section_mm``。
    禁止把另一行的截面拼到本行编号上。
    """

    recovered = parse_mark_span_text(text, require_only=False)
    if recovered is None:
        return None
    section = parse_pingfa_section_mm(text)
    if section is None:
        return recovered
    return {
        **recovered,
        "annotation_role": "concentrated",
        "section_mm": section,
    }


def _pingfa_line_texts(result: Mapping[str, Any]) -> list[str]:
    texts = [str(result.get("source_text") or "")]
    for line in result.get("lines") or []:
        if not isinstance(line, Mapping):
            continue
        texts.append(str(line.get("text") or line.get("display_text") or ""))
    return [text for text in texts if text.strip()]


def _recover_mark_section_from_texts(texts: Sequence[str]) -> dict[str, Any] | None:
    recovered: dict[str, Any] | None = None
    for text in texts:
        candidate = parse_mark_span_and_section(text)
        if candidate is None:
            continue
        if recovered is None or (
            candidate.get("section_mm") and not recovered.get("section_mm")
        ):
            recovered = candidate
        if candidate.get("section_mm"):
            return candidate
    return recovered


def _pingfa_parse_or_recover(result: Mapping[str, Any]) -> dict[str, Any]:
    """Use a resolved LLM parse, or recover mark/span/section from the same line.

    ``sampling_disagreement`` 只要该行本身能拼回 ``KL1(3) 300x750`` 就收。
    有 ``b×h`` 才写截面；仅编号不编梁高。
    """

    parse = dict(result.get("parse") or {})
    recovered = _recover_mark_section_from_texts(_pingfa_line_texts(result))
    state = str(result.get("state") or "")
    if parse.get("mark") and state in {"resolved", "resolved_with_unparsed"}:
        if (
            not parse.get("section_mm")
            and recovered
            and recovered.get("section_mm")
            and recovered.get("mark") == parse.get("mark")
        ):
            parse = {
                **parse,
                "section_mm": list(recovered["section_mm"]),
                "annotation_role": "concentrated",
            }
        return parse
    if recovered is None:
        return parse
    merged = {**parse, **recovered}
    if recovered.get("section_mm"):
        merged["annotation_role"] = "concentrated"
        merged["section_mm"] = list(recovered["section_mm"])
    return merged


def load_pingfa_groups(
    knowledge_dir: str | Path | None,
    *,
    sheet: str,
    matrix: Any = None,
) -> tuple[list[PingfaGroup], dict[str, Mapping[str, Any]]]:
    """读取平法解析产物并投影到视图局部坐标。

    返回 (标注组列表, mark → 集中标注声明 {parse, evidence_refs, candidate_id})。
    产物缺失/未请求时返回空，调用方如实降级（候选无编号无截面）。
    """

    if knowledge_dir is None:
        return [], {}
    path = Path(knowledge_dir) / "rebar-notation" / "rebar_notation.json"
    if not path.is_file():
        return [], {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    groups: list[PingfaGroup] = []
    declarations: dict[str, Mapping[str, Any]] = {}
    for result in payload.get("results") or []:
        if str(result.get("sheet") or "") != sheet:
            continue
        parse = _pingfa_parse_or_recover(result)
        mark = parse.get("mark")
        role = str(parse.get("annotation_role") or result.get("expected_role") or "")
        if not mark or role not in {"concentrated", "mark_only"}:
            continue
        boxes = [
            line.get("bbox")
            for line in result.get("lines") or []
            if isinstance(line.get("bbox"), Sequence) and len(line["bbox"]) == 4
        ]
        if not boxes:
            continue
        union = (
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        )
        local_low = _apply_matrix_point(matrix, (union[0], union[1]))
        local_high = _apply_matrix_point(matrix, (union[2], union[3]))
        bbox = (
            min(local_low[0], local_high[0]),
            min(local_low[1], local_high[1]),
            max(local_low[0], local_high[0]),
            max(local_low[1], local_high[1]),
        )
        line_shorts = [
            min(abs(float(box[2]) - float(box[0])), abs(float(box[3]) - float(box[1])))
            for box in boxes
        ]
        text_height = sorted(line_shorts)[len(line_shorts) // 2]
        group = PingfaGroup(
            candidate_id=str(result.get("candidate_id") or ""),
            role=role,
            mark=str(mark),
            parse=parse,
            bbox=bbox,
            evidence_refs=tuple(
                str(ref) for ref in result.get("evidence_refs") or []
            ),
            text_height=text_height if text_height > 1.0 else None,
        )
        groups.append(group)
        if role == "concentrated" and parse.get("section_mm"):
            declarations.setdefault(
                str(mark),
                {
                    "parse": parse,
                    "evidence_refs": list(group.evidence_refs),
                    "candidate_id": group.candidate_id,
                },
            )
    return groups, declarations


def pair_annotation_companions(
    items: Sequence[tuple[int, Sequence[float], str, Sequence[ViewLine]]],
    *,
    text_tol: float = LEADER_TEXT_TOL,
) -> dict[int, ViewLine]:
    """按本页重复的拓扑型一对一配对；实现见 annotation_analyzer。"""

    from cdm_ir.observations.annotation_analyzer import (
        pair_annotation_companions as pair_segments,
    )

    return pair_segments(items, text_tol=text_tol)


def bind_leaders(
    runs: Sequence[BeamRun],
    groups: Sequence[PingfaGroup],
    leaders: Sequence[ViewLine],
    *,
    text_tol: float = LEADER_TEXT_TOL,
    band_tol: float = LEADER_BAND_TOL,
    along_tol: float = LEADER_ALONG_TOL,
) -> tuple[list[LeaderBinding], dict[str, Any]]:
    """指示路径绑定：走通用 assemble + follow，宿主测试用梁带。"""

    from cdm_ir.observations.annotation_ownership import (
        assemble_annotations,
        bind_annotations_to_beam_runs,
    )

    annotations = assemble_annotations(
        groups,
        leaders,
        text_bbox_fn=lambda group: group.bbox,
        layer_fn=lambda _group: "",
        text_height_fn=lambda group: group.text_height,
        text_tol=None if text_tol == LEADER_TEXT_TOL else float(text_tol),
    )
    bound = bind_annotations_to_beam_runs(
        annotations,
        runs,
        band_tol=band_tol,
        along_tol=along_tol,
    )
    bindings: list[LeaderBinding] = []
    for annotation in annotations:
        hosted = bound.get(id(annotation.mark))
        if hosted is None:
            continue
        run, path = hosted
        if path is None:
            continue
        bindings.append(
            LeaderBinding(
                group=annotation.mark,
                run=run,
                leader=path,
                text_distance=round(leader_text_distance(path, annotation.text_bbox), 3),
            )
        )
    bound_parts = {
        part
        for binding in bindings
        for part in leader_part_handles(binding.leader.handle)
    }
    unbound_leaders = [
        leader.handle
        for leader in leaders
        if leader_part_handles(leader.handle).isdisjoint(bound_parts)
    ]
    bound_group_ids = {binding.group.candidate_id for binding in bindings}
    paired = [item for item in annotations if item.companion_path is not None]
    hit_none = 0
    hit_multi = 0
    hit_edge = 0
    hit_ok = 0
    hit_approach = 0
    hit_honest_multi = 0
    candidate_total = 0
    marks_with_unique = 0
    approach_examples: list[dict[str, Any]] = []
    from cdm_ir.observations.annotation_analyzer import (
        disambiguate_hosts_by_approach,
        object_end_approach_vector,
    )

    for annotation in annotations:
        candidate_total += len(annotation.candidate_segments)
        mark_unique = False
        for segment in annotation.candidate_segments:
            object_hits = [
                run
                for run in runs
                if run.contains_anchor(segment.object_end)
            ]
            text_hits = [
                run
                for run in runs
                if run.contains_anchor(segment.text_end)
            ]
            if len(object_hits) == 0:
                hit_none += 1
            elif len(object_hits) > 1:
                hit_multi += 1
                chosen = disambiguate_hosts_by_approach(
                    segment,
                    object_hits,
                    orientation_fn=lambda run: run.orientation,
                )
                vector = object_end_approach_vector(segment)
                if chosen is not None and chosen in text_hits:
                    chosen = None
                    reason = "approach_hits_member_edge"
                    hit_honest_multi += 1
                elif chosen is None:
                    hit_honest_multi += 1
                    reason = (
                        "no_approach_vector" if vector is None else "no_unique_approach"
                    )
                else:
                    hit_approach += 1
                    reason = "approach_bound"
                if len(approach_examples) < 8:
                    want = None
                    if vector is not None:
                        want = "h" if abs(vector[1]) >= abs(vector[0]) else "v"
                    approach_examples.append(
                        {
                            "path_handle": segment.path.handle,
                            "mark": getattr(annotation.mark, "mark", None),
                            "approach": None
                            if vector is None
                            else {
                                "dx": round(vector[0], 3),
                                "dy": round(vector[1], 3),
                                "want": want,
                            },
                            "chosen_handles": _run_handles(chosen),
                            "rejected_handles": [
                                handles
                                for run in object_hits
                                if run is not chosen
                                for handles in [_run_handles(run)]
                            ],
                            "reason": reason,
                        }
                    )
            elif object_hits[0] in text_hits:
                hit_edge += 1
            else:
                hit_ok += 1
                mark_unique = True
        if mark_unique:
            marks_with_unique += 1
    diagnostics = {
        "leader_count": len(leaders),
        "paired": len(paired),
        "candidate_total": candidate_total,
        "marks_with_unique": marks_with_unique,
        "object_end_hits": {
            "none": hit_none,
            "multi": hit_multi,
            "member_edge": hit_edge,
            "unique": hit_ok,
            "approach_resolved": hit_approach,
            "honest_multi_unbound": hit_honest_multi,
        },
        "approach_examples": approach_examples,
        "styles": {
            style: sum(1 for item in paired if item.style == style)
            for style in sorted({item.style for item in paired if item.style})
        },
        "bound": len(bindings),
        "unbound_leader_handles": unbound_leaders,
        "unbound_groups": [
            group.candidate_id
            for group in groups
            if group.candidate_id not in bound_group_ids
        ],
    }
    return bindings, diagnostics


def _run_handles(run: BeamRun | None) -> list[str]:
    if run is None:
        return []
    return list(dict.fromkeys(line.handle for line in run.lines if line.handle))


#: 尺寸链重合：法向距离与沿程重叠（mm）。不是图层门槛。
DIMENSION_CHAIN_PERP_TOL = 50.0
DIMENSION_CHAIN_MIN_OVERLAP = 80.0


def exploded_dimension_cluster_handles(
    objects: Sequence[Mapping[str, Any]],
    *,
    max_graphics: int = 40,
    max_graphics_per_dimension: float = 4.0,
) -> set[str]:
    """同一 BLOCK 里 DIMENSION 与少量 LINE 同居：炸开尺寸簇，不是整图 WBS。

    大块（图框/外参）里既有尺寸也有梁线，不能整块当作尺寸链。
    """

    by_owner: dict[str, list[Mapping[str, Any]]] = {}
    for item in objects:
        owner = str(item.get("owner_ref") or "")
        if not owner:
            continue
        by_owner.setdefault(owner, []).append(item)
    claimed: set[str] = set()
    for children in by_owner.values():
        n_dim = sum(
            1 for item in children if str(item.get("dxf") or "").startswith("DIMENSION")
        )
        if n_dim < 1:
            continue
        graphics = [
            item
            for item in children
            if str(item.get("dxf") or "") in {"LINE", "LWPOLYLINE", "ARC"}
        ]
        if len(graphics) > max_graphics:
            continue
        if len(graphics) > max_graphics_per_dimension * n_dim:
            continue
        for item in graphics:
            handle = str(item.get("handle") or "")
            if handle:
                claimed.add(handle.upper())
    return claimed


def drop_dimension_chain_paths(
    paths: Sequence[ViewLine],
    *,
    handles: Sequence[str] = (),
    segments: Sequence[tuple[Sequence[float], Sequence[float]]] = (),
) -> tuple[list[ViewLine], list[ViewLine]]:
    """从指示路径池里拆出尺寸链成员。

    语境：句柄属于 DIMENSION 匿名块子实体，或与已识别尺寸段共线重叠。
    几何：轴对齐线段沿同一轴重叠且法向距离 ≤ 50 mm。不用层名做唯一门槛。
    """

    claimed = {str(handle).upper() for handle in handles if handle}
    kept: list[ViewLine] = []
    dropped: list[ViewLine] = []
    for path in paths:
        parts = {part.upper() for part in leader_part_handles(path.handle)}
        source_handle = str(path.source_record_id or "").rsplit(":", 1)[-1].upper()
        if source_handle:
            parts.add(source_handle)
        if parts & claimed:
            dropped.append(path)
            continue
        if any(
            _path_overlaps_dimension_segment(path, start, end) for start, end in segments
        ):
            dropped.append(path)
            continue
        kept.append(path)
    return kept, dropped


def _path_overlaps_dimension_segment(
    path: ViewLine,
    start: Sequence[float],
    end: Sequence[float],
    *,
    perp_tol: float = DIMENSION_CHAIN_PERP_TOL,
    min_overlap: float = DIMENSION_CHAIN_MIN_OVERLAP,
) -> bool:
    vertices = path.vertices()
    for first, second in zip(vertices, vertices[1:]):
        if _axis_aligned_overlap(
            first, second, start, end, perp_tol=perp_tol, min_overlap=min_overlap
        ):
            return True
    return False


def _axis_aligned_overlap(
    a0: Sequence[float],
    a1: Sequence[float],
    b0: Sequence[float],
    b1: Sequence[float],
    *,
    perp_tol: float,
    min_overlap: float,
) -> bool:
    a_h = abs(float(a1[0]) - float(a0[0])) >= abs(float(a1[1]) - float(a0[1]))
    b_h = abs(float(b1[0]) - float(b0[0])) >= abs(float(b1[1]) - float(b0[1]))
    if a_h != b_h:
        return False
    if a_h:
        if abs((float(a0[1]) + float(a1[1])) / 2.0 - (float(b0[1]) + float(b1[1])) / 2.0) > perp_tol:
            return False
        a_lo, a_hi = sorted((float(a0[0]), float(a1[0])))
        b_lo, b_hi = sorted((float(b0[0]), float(b1[0])))
    else:
        if abs((float(a0[0]) + float(a1[0])) / 2.0 - (float(b0[0]) + float(b1[0])) / 2.0) > perp_tol:
            return False
        a_lo, a_hi = sorted((float(a0[1]), float(a1[1])))
        b_lo, b_hi = sorted((float(b0[1]), float(b1[1])))
    return min(a_hi, b_hi) - max(a_lo, b_lo) >= min_overlap


def parse_top_elevation_note(note: Any) -> float | None:
    """`梁顶标高6.000` → 6.0（米）；解析不出返回 None。"""

    if not note:
        return None
    match = TOP_ELEVATION_RE.search(str(note))
    if match is None:
        return None
    return float(match.group("value").replace("−", "-"))


# ---------------------------------------------------------------------------
# 跨页平移（板平面无视图变换时的确定性回退）
# ---------------------------------------------------------------------------


def derive_translation_from_perimeter(
    anchor_lines_local: Sequence[ViewLine],
    target_lines_view: Sequence[ViewLine],
    *,
    perimeter_layer_leaf: str = "BEAM",
    tol: float = TRANSLATION_TOL,
) -> dict[str, Any] | None:
    """用两页共有的周边实线梁外边线推导 view → 局部坐标的平移。

    anchor_lines_local: 已解出视图变换那页（如 B01）的梁线（建筑局部坐标）。
    target_lines_view: 未解出那页（如 S01）的梁线（视图坐标）。
    仅当两侧极值差一致（≤ tol）时返回 {dx, dy, evidence_refs, residuals}。
    """

    def _extremes(lines: Sequence[ViewLine]) -> dict[str, tuple[float, ViewLine] | None]:
        result: dict[str, tuple[float, ViewLine] | None] = {
            "min_x": None,
            "max_x": None,
            "min_y": None,
            "max_y": None,
        }
        for line in lines:
            if str(line.layer_leaf).upper() != perimeter_layer_leaf:
                continue
            segment = axis_segment(line.start, line.end)
            if segment is None:
                continue
            if segment.orientation == "v":
                for key, better in (("min_x", -1.0), ("max_x", 1.0)):
                    current = result[key]
                    if current is None or better * segment.position > better * current[0]:
                        result[key] = (segment.position, line)
            else:
                for key, better in (("min_y", -1.0), ("max_y", 1.0)):
                    current = result[key]
                    if current is None or better * segment.position > better * current[0]:
                        result[key] = (segment.position, line)
        return result

    anchor = _extremes(anchor_lines_local)
    target = _extremes(target_lines_view)
    if any(anchor[key] is None or target[key] is None for key in anchor):
        return None
    dx_low = target["min_x"][0] - anchor["min_x"][0]
    dx_high = target["max_x"][0] - anchor["max_x"][0]
    dy_low = target["min_y"][0] - anchor["min_y"][0]
    dy_high = target["max_y"][0] - anchor["max_y"][0]
    if abs(dx_low - dx_high) > tol or abs(dy_low - dy_high) > tol:
        return None
    evidence = []
    for key in ("min_x", "max_x", "min_y", "max_y"):
        evidence.extend(anchor[key][1].evidence_refs)
        evidence.extend(target[key][1].evidence_refs)
    return {
        "dx": (dx_low + dx_high) / 2.0,
        "dy": (dy_low + dy_high) / 2.0,
        "residual_x": round(abs(dx_low - dx_high), 3),
        "residual_y": round(abs(dy_low - dy_high), 3),
        "basis": "shared_perimeter_beam_outer_edge_correspondence",
        "evidence_refs": list(dict.fromkeys(evidence)),
    }


# ---------------------------------------------------------------------------
# 板胞
# ---------------------------------------------------------------------------


def slab_cells_from_runs(
    runs: Sequence[BeamRun],
    *,
    min_cell_size: float = MIN_CELL_SIZE,
):
    """把梁中线网络切成板胞（RectCell 列表）。"""

    centerlines: list[AxisSegment] = []
    for run in runs:
        run_refs = {
            "run_key": run.run_key(),
            "handles": [line.handle for line in run.lines],
            "evidence_refs": [
                ref for line in run.lines for ref in line.evidence_refs
            ],
        }
        side_intervals = merged_intervals(
            [
                segment
                for line in run.lines
                if (segment := axis_segment(line.start, line.end)) is not None
                and segment.orientation == run.orientation
            ],
            join_tol=1.0,
        )
        for start, end in side_intervals:
            centerlines.append(
                AxisSegment(
                    orientation=run.orientation,
                    position=run.center,
                    start=start,
                    end=end,
                    source_ref=run_refs,
                )
            )
    return rectilinear_cells(centerlines, min_cell_size=min_cell_size)




def parse_slab_thickness_definitions(
    texts: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """`WB1  h=110` 定义文字 → {mark: {thickness_mm, evidence_refs, source_text}}。"""

    definitions: dict[str, dict[str, Any]] = {}
    for item in texts:
        value = re.sub(r"\s+", " ", str(item.get("value") or "").strip())
        match = SLAB_THICKNESS_DEF_RE.fullmatch(value)
        if match is None:
            continue
        definitions.setdefault(
            match.group("mark"),
            {
                "thickness_mm": float(match.group("thickness")),
                "source_text": str(item.get("value")),
                "evidence_refs": [
                    str(item.get("source_record_id") or ""),
                    str(item.get("occurrence_id") or ""),
                ],
            },
        )
    return definitions


def find_slab_top_default_note(
    texts: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """页内附注"未注明的板顶面标高为H"，作为板顶取楼层标高的证据。"""

    for item in texts:
        value = str(item.get("value") or "")
        if SLAB_TOP_DEFAULT_NOTE_RE.search(value):
            return {
                "source_text": value,
                "evidence_refs": [
                    str(item.get("source_record_id") or ""),
                    str(item.get("occurrence_id") or ""),
                ],
            }
    return None


# ---------------------------------------------------------------------------
# 小工具（几何原语已搬 cdm_ir.primitives.leaders，文件头再导出）
# ---------------------------------------------------------------------------


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]

MANIFEST = {
    "id": "beam_extractor",
    "title": "梁身份提取器",
    "discipline": "structure",
    "grammar_layer": "gb_linework",
    "grammar_layers": ("gb_linework", "discipline_notation"),
    "depends_on": ("annotation_extractor", "dimension_extractor"),
    "consumes": ("annotation_extractor", "dimension_extractor", "knowledge"),
    "emits": "beam",
    "emits_artifact": "candidate_kind=beam",
    "code_paths": ("cdm_ir/disciplines/structure/extractors/beam.py",),
    "overlay": "beam_overlay_items",
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "pair_beam_runs",
}

def _beam_candidates(
    *,
    drawing_number: str,
    context: Mapping[str, Any],
    observation: Mapping[str, Any],
    knowledge_dir: str | Path | None,
    revision_key: str,
    grid_index: Mapping[str, Any],
    coordinate_frame_ref: str,
    annotation_extraction_dir: str | Path | None = None,
    dimension_extraction_dir: str | Path | None = None,
    **shared: Any,
) -> list[dict[str, Any]]:
    """梁平面：双线配对成梁 + 引线绑定平法标注（截面/编号/顶标高）。"""
    from cdm_ir.observations import candidates as _c
    _view_matrix = _c._view_matrix
    _view_lines = _c._view_lines
    _inside_grid_envelope = _c._inside_grid_envelope
    _view_text_items = _c._view_text_items
    _localize_text_items = _c._localize_text_items
    _filter_plan_pingfa = _c._filter_plan_pingfa
    _annotation_member_mark_pairs = _c._annotation_member_mark_pairs
    _dimension_chain_context = _c._dimension_chain_context
    _merge_pingfa_groups = _c._merge_pingfa_groups
    _merge_leader_diagnostics = _c._merge_leader_diagnostics
    _annotation_indicator_layer = _c._annotation_indicator_layer


    matrix = _view_matrix(grid_index, drawing_number)
    coordinates_resolved = matrix is not None
    lines = _view_lines(
        context=context,
        matrix=matrix,
        layer_predicate=is_plan_member_line,
        revision_key=revision_key,
        grid_index=grid_index,
        coordinate_frame_ref=coordinate_frame_ref,
        include_open_polylines=True,
        **shared,
    )
    runs, pairing_diagnostics = pair_beam_runs(lines)
    if coordinates_resolved:
        runs = [
            run
            for run in runs
            if _inside_grid_envelope(run.midpoint, grid_index)
        ]
    runs = [attach_run_face_lines(run, lines) for run in runs]
    text_items = _view_text_items(
        context,
        shared["objects"],
        shared["occurrences_by_object"],
        revision_key,
    )
    _localize_text_items(text_items, matrix)
    detail_centers = detail_title_centers(text_items)
    groups, declarations = load_pingfa_groups(
        knowledge_dir,
        sheet=drawing_number,
        matrix=matrix,
    )
    groups, declarations = _filter_plan_pingfa(
        groups, declarations, grid_index, detail_centers
    )
    package_pairs = _annotation_member_mark_pairs(
        annotation_extraction_dir,
        sheet=drawing_number,
        matrix=matrix,
    )
    raw_package_groups = [group for group, _path in package_pairs]
    package_groups, _package_declarations = _filter_plan_pingfa(
        raw_package_groups, {}, grid_index, detail_centers
    )
    kept_ids = {group.candidate_id for group in package_groups}
    package_paths = [
        path
        for group, path in package_pairs
        if path is not None and group.candidate_id in kept_ids
    ]
    declarations = {**_package_declarations, **declarations}
    groups = _merge_pingfa_groups(package_groups, groups)
    # 路径按几何收，不按梁号层白名单；尺寸链子线按句柄/共线重叠剔除。
    collected = _view_lines(
        context=context,
        matrix=matrix,
        layer_predicate=_annotation_indicator_layer,
        revision_key=revision_key,
        grid_index=grid_index,
        coordinate_frame_ref=coordinate_frame_ref,
        include_open_polylines=True,
        **shared,
    )
    dim_handles, dim_segments = _dimension_chain_context(
        dimension_extraction_dir,
        drawing_number,
        matrix,
        objects=shared.get("objects") or (),
    )
    leaders, dropped = drop_dimension_chain_paths(
        collected, handles=dim_handles, segments=dim_segments
    )
    member_handles = {
        part.upper()
        for line in lines
        for part in leader_part_handles(line.handle)
    }
    member_dropped = [
        path
        for path in leaders
        if {part.upper() for part in leader_part_handles(path.handle)}
        & member_handles
    ]
    leaders = [
        path
        for path in leaders
        if {part.upper() for part in leader_part_handles(path.handle)}.isdisjoint(
            member_handles
        )
    ]
    package_ids = {group.candidate_id for group in package_groups}
    leftover_groups = [
        group for group in groups if group.candidate_id not in package_ids
    ]
    package_bindings, package_diag = bind_leaders(
        runs, package_groups, package_paths
    )
    leftover_bindings, leftover_diag = bind_leaders(
        runs, leftover_groups, leaders
    )
    bindings = [*package_bindings, *leftover_bindings]
    binding_diagnostics = _merge_leader_diagnostics(package_diag, leftover_diag)
    binding_diagnostics["collected_paths"] = len(collected)
    binding_diagnostics["dimension_chain_dropped"] = len(dropped)
    binding_diagnostics["member_edge_dropped"] = len(member_dropped)
    binding_diagnostics["package_companion_paths"] = len(package_paths)
    binding_diagnostics["indicator_paths"] = len(package_paths) + len(leaders)
    binding_diagnostics["dimension_chain_criterion"] = (
        "DIMENSION *D child handle; compact same-owner DIMENSION cluster "
        "(LINE/LWPOLYLINE/ARC ≤40 and ≤4 per DIMENSION); or axis-aligned "
        f"collinear overlap perp≤{DIMENSION_CHAIN_PERP_TOL:g}mm "
        f"overlap≥{DIMENSION_CHAIN_MIN_OVERLAP:g}mm"
    )

    bindings_by_run: dict[str, list[LeaderBinding]] = defaultdict(list)
    for binding in bindings:
        bindings_by_run[binding.run.run_key()].append(binding)

    result: list[dict[str, Any]] = []
    for run in runs:
        run_bindings = bindings_by_run.get(run.run_key(), [])
        marks: dict[str, list[LeaderBinding]] = defaultdict(list)
        for binding in run_bindings:
            marks[binding.group.mark].append(binding)
        if not marks:
            marks[""] = []
        for mark, mark_bindings in sorted(marks.items()):
            result.append(
                _beam_candidate_record(
                    revision_key=revision_key,
                    drawing_number=drawing_number,
                    context=context,
                    observation=observation,
                    coordinate_frame_ref=coordinate_frame_ref,
                    grid_index=grid_index,
                    run=run,
                    mark=mark,
                    bindings=mark_bindings,
                    declaration=declarations.get(mark),
                    coordinates_resolved=coordinates_resolved,
                    diagnostics={
                        "pairing": pairing_diagnostics,
                        "leader_binding": binding_diagnostics,
                    },
                )
            )
    return result


def _beam_candidate_record(
    *,
    revision_key: str,
    drawing_number: str,
    context: Mapping[str, Any],
    observation: Mapping[str, Any],
    coordinate_frame_ref: str,
    grid_index: Mapping[str, Any],
    run: BeamRun,
    mark: str,
    bindings: Sequence[LeaderBinding],
    declaration: Mapping[str, Any] | None,
    coordinates_resolved: bool,
    diagnostics: Mapping[str, Any],
) -> dict[str, Any]:
    from cdm_ir.observations import candidates as _c
    _line_geometry_refs = _c._line_geometry_refs
    _ordered_refs = _c._ordered_refs
    _candidate_id = _c._candidate_id
    _clean = _c._clean
    _digest = _c._digest
    _source_record_id = _c._source_record_id
    _candidate_completeness = _c._candidate_completeness
    _parameter_requirements = _c._parameter_requirements
    _nearest_grid_location = _c._nearest_grid_location

    line_refs = _line_geometry_refs(run.lines)
    beam_edges = beam_edge_records(run)
    leader_refs = _line_geometry_refs(
        tuple(binding.leader for binding in bindings)
    )
    annotation_evidence = _ordered_refs(
        ref
        for binding in bindings
        for ref in (*binding.group.evidence_refs, *binding.leader.evidence_refs)
    )
    member_marks: list[dict[str, Any]] = []
    if mark:
        member_marks.append(
            {
                "value": mark,
                "role": "beam_mark",
                "basis": "leader_line_bound_pingfa_annotation",
                "confidence": 1.0,
                "evidence_refs": list(annotation_evidence),
            }
        )
    declaration_parse = (declaration or {}).get("parse") or {}
    declaration_evidence = list((declaration or {}).get("evidence_refs") or ())
    section = declaration_parse.get("section_mm")
    profile_candidate = None
    if isinstance(section, Sequence) and len(section) == 2:
        profile_candidate = {
            "kind": "rectangle",
            "width": float(section[0]),
            "depth": float(section[1]),
            "diameter": None,
            "unit": "mm",
            "depth_axis": "vertical_section_height",
            "basis": "pingfa_concentrated_annotation_section",
            "evidence_refs": declaration_evidence,
        }
    reinforcement_candidate = None
    if declaration_parse:
        reinforcement_fields = {
            key: declaration_parse.get(key)
            for key in (
                "stirrup",
                "top_bars",
                "bottom_bars",
                "side_bars",
                "erection_bars",
            )
            if declaration_parse.get(key) is not None
        }
        if reinforcement_fields:
            reinforcement_candidate = {
                **reinforcement_fields,
                "basis": "pingfa_concentrated_annotation",
                "evidence_refs": declaration_evidence,
            }
    top_note_text = next(
        (
            binding.group.parse.get("top_elevation_note")
            for binding in bindings
            if binding.group.parse.get("top_elevation_note")
        ),
        None,
    ) or declaration_parse.get("top_elevation_note")
    top_elevation_candidate = None
    top_value = parse_top_elevation_note(top_note_text)
    if top_value is not None:
        top_elevation_candidate = {
            "value_m": top_value,
            "source_text": str(top_note_text),
            "basis": "pingfa_top_elevation_note",
            "evidence_refs": _ordered_refs(
                (*annotation_evidence, *declaration_evidence)
            ),
        }
    annotation_span = declaration_parse.get("span_count") or next(
        (
            binding.group.parse.get("span_count")
            for binding in bindings
            if binding.group.parse.get("span_count")
        ),
        None,
    )
    center_local = run.midpoint if coordinates_resolved else None
    grid_location = _nearest_grid_location(revision_key, center_local, grid_index)
    level_scope = dict(observation.get("level_scope") or {})
    overlay_refs = [
        ref
        for item in line_refs
        for ref in overlay_insert_source_refs(str(item.get("occurrence_id") or ""), revision_key)
    ]
    evidence_refs = _ordered_refs(
        (
            *run_evidence_refs(run),
            *(ref["source_record_id"] for ref in line_refs),
            *(ref["occurrence_id"] for ref in line_refs),
            *(str(ref.get("handle") or "") for ref in line_refs),
            *overlay_refs,
            *annotation_evidence,
            *declaration_evidence,
        )
    )
    missing_parameters = [
        name
        for name, present in (
            ("section", profile_candidate is not None),
            (
                "top_elevation",
                top_elevation_candidate is not None
                or level_scope.get("status") == "resolved",
            ),
        )
        if not present
    ]
    candidate_id = (
        f"candidate-group:{revision_key}:{drawing_number.lower()}:beam:"
        f"{_digest(run.run_key() + '|' + mark)}"
    )
    width_matches_section = (
        abs(float(section[0]) - run.width) <= 1.0
        if isinstance(section, Sequence) and len(section) == 2
        else None
    )
    return {
        "schema_version": "0.1.0",
        "object_type": "CandidateGroup",
        "candidate_group_id": candidate_id,
        "revision": 1,
        "candidate_kind": "beam",
        "observation_ref": observation["observation_id"],
        "sheet_ref": context["sheet_id"],
        "view_ref": context["view_id"],
        "view_placement_ref": (
            f"view-placement:{revision_key}:{drawing_number.lower()}:building"
        ),
        "source_coordinate_frame_ref": context["coordinate_frame_ref"],
        "coordinate_frame_ref": (
            coordinate_frame_ref
            if coordinates_resolved
            else context["coordinate_frame_ref"]
        ),
        "source_bbox": None,
        "bbox": [_clean(value) for value in run.band_bbox],
        "center": [_clean(run.midpoint[0]), _clean(run.midpoint[1]), 0.0],
        "center_local": (
            [_clean(center_local[0]), _clean(center_local[1]), 0.0]
            if center_local is not None
            else None
        ),
        "length_unit": GRID_UNIT,
        "geometry_refs": [*line_refs, *leader_refs],
        "beam_edges": beam_edges,
        "evidence_refs": list(evidence_refs),
        "profile_candidate": profile_candidate,
        "member_mark_candidates": member_marks,
        "reinforcement_candidate": reinforcement_candidate,
        "beam_axis_candidate": {
            "orientation": "x" if run.orientation == "h" else "y",
            "start": [_clean(run.start_point[0]), _clean(run.start_point[1])],
            "end": [_clean(run.end_point[0]), _clean(run.end_point[1])],
            "length": _clean(run.extent[1] - run.extent[0]),
            "double_line_width": _clean(run.width),
            "span_count_from_lines": run.span_count,
            "span_count_from_annotation": annotation_span,
            "span_count_consistent": (
                run.span_count == annotation_span
                if annotation_span is not None
                else None
            ),
            "gap_intervals": [
                [_clean(start), _clean(end)] for start, end in run.gap_intervals
            ],
            "unit": GRID_UNIT,
            "basis": "double_line_pairing_centerline",
            "evidence_refs": [ref["source_record_id"] for ref in line_refs],
        },
        "top_elevation_note_candidate": top_elevation_candidate,
        "label_assignment_ref": None,
        "label_assignment_status": None,
        "grid_location_candidate": grid_location,
        "level_scope": level_scope,
        "material_candidate": None,
        "recognition_basis": {
            "method": BEAM_BAND_RULE_ID,
            "layer_as_hard_gate": False,
            "double_line_width": _clean(run.width),
            "section_width_matches_double_line": width_matches_section,
            "shared_plan_alignment_mark_count": len(bindings) or None,
            "diagnostics": dict(diagnostics),
            "fixed_handle_seed_used": False,
        },
        "confidence": {
            "score": None,
            "status": "deterministic_rule_anchored_not_calibrated",
            "geometry": 1.0,
            "coordinate": 1.0 if coordinates_resolved else None,
            "member_mark": 1.0 if member_marks else None,
        },
        "geometry_confidence": 1.0,
        "profile_confidence": 1.0 if profile_candidate else None,
        "grid_confidence": (
            1.0
            if grid_location.get("status") == "resolved_nearest_grid_intersection"
            else None
        ),
        "completeness": {
            "source_geometry": "complete",
            "profile": "complete" if profile_candidate else "missing",
            "plan_coordinate": "complete" if coordinates_resolved else "missing",
            "grid_location": "complete" if coordinates_resolved else "missing",
            "member_mark": "complete" if member_marks else "missing",
            "level_scope": (
                "complete" if level_scope.get("status") == "resolved" else "missing"
            ),
            "material": "missing",
            "vertical_parameters": (
                "complete"
                if not missing_parameters
                else "missing"
            ),
        },
        "parameter_requirements": {
            "required_for_true_3d": ["section", "top_elevation"],
            "missing": missing_parameters,
            "status": (
                "complete" if not missing_parameters else "parameters_incomplete"
            ),
        },
        "status": "evidence_anchored_candidate",
    }


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[Any]:
    """给效果展示器：每道已提取梁一个世界坐标矩形。不交平法正文。"""

    from cdm_ir.disciplines.structure.extractors.preview import beam_preview_geometry

    return beam_preview_geometry(observation, sheet=sheet)
