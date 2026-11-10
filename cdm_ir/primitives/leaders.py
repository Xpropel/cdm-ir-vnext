"""引线 / 指示路径几何原语（自 observations.frames 搬入，规则未改）。

指示路径一端是字、一端是对象；图层名、DXF 类型都只是编码。
本模块只有纯几何与本页共识计票，不做宿主绑定、不解析平法。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

#: 引线端点到标注组包围盒的最大距离（mm）。
LEADER_TEXT_TOL = 400.0


@dataclass(frozen=True)
class ViewLine:
    """一条已展平到目标坐标系的直线段（携带证据引用）。"""

    handle: str
    layer_leaf: str
    start: tuple[float, float]
    end: tuple[float, float]
    source_record_id: str
    occurrence_id: str
    cad_object_ref: str | None = None
    geometry_ref: str | None = None
    points: tuple[tuple[float, float], ...] = ()

    @property
    def evidence_refs(self) -> tuple[str, ...]:
        return (self.source_record_id, self.occurrence_id)

    def vertices(self) -> tuple[tuple[float, float], ...]:
        if len(self.points) >= 2:
            return tuple((float(point[0]), float(point[1])) for point in self.points)
        return (self.start, self.end)


def leader_text_distance(leader: ViewLine, bbox: Sequence[float]) -> float:
    """文字到指示路径的距离：看整条折线，不只看端点。"""

    box = (
        float(bbox[0]),
        float(bbox[1]),
        float(bbox[2]),
        float(bbox[3]),
    )
    return min(_bbox_point_distance(box, point) for point in leader.vertices())


def _text_box(text_bbox: Sequence[float]) -> tuple[float, float, float, float]:
    return (
        float(text_bbox[0]),
        float(text_bbox[1]),
        float(text_bbox[2]),
        float(text_bbox[3]),
    )


def indicator_text_end(
    leader: ViewLine,
    text_bbox: Sequence[float],
) -> tuple[float, float]:
    """指示路径靠近文字的一端。"""

    box = _text_box(text_bbox)
    if _bbox_point_distance(box, leader.start) <= _bbox_point_distance(box, leader.end):
        return leader.start
    return leader.end


def leader_object_anchor(
    leader: ViewLine,
    text_bbox: Sequence[float],
) -> tuple[float, float]:
    """指示路径靠近文字的一端认标注，另一端认对象。"""

    box = _text_box(text_bbox)
    if _bbox_point_distance(box, leader.start) <= _bbox_point_distance(box, leader.end):
        return leader.end
    return leader.start


def text_bar_axis(
    leader: ViewLine,
    text_bbox: Sequence[float],
    *,
    angle_sin_tol: float = 0.26,
    text_tol: float = LEADER_TEXT_TOL,
) -> str | None:
    """标注段的识别件：贴字、与文字长轴平行、且只是整条路径里的一小段。

    完整尺寸线、构件边往往也平行，但长度接近对象本身，不是这段短划。
    """

    box = _text_box(text_bbox)
    width = max(box[2] - box[0], 1.0)
    tall = max(box[3] - box[1], 1.0)
    if width >= tall:
        axis = (1.0, 0.0)
        axis_name = "H"
        text_long = width
    else:
        axis = (0.0, 1.0)
        axis_name = "V"
        text_long = tall
    vertices = leader.vertices()
    for start, end in zip(vertices, vertices[1:]):
        direction = (end[0] - start[0], end[1] - start[1])
        length = (direction[0] ** 2 + direction[1] ** 2) ** 0.5
        if length < 1.0:
            continue
        if length < 0.2 * text_long or length > 4.0 * text_long:
            continue
        cross = abs(axis[0] * direction[1] - axis[1] * direction[0]) / length
        if cross > angle_sin_tol:
            continue
        mid = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
        if _bbox_point_distance(box, mid) <= text_tol:
            return axis_name
    return None


def indicator_has_text_bar(
    leader: ViewLine,
    text_bbox: Sequence[float],
    *,
    angle_sin_tol: float = 0.26,
    text_tol: float = LEADER_TEXT_TOL,
) -> bool:
    """钩形画法的识别信号：有一段与文字长轴大致平行、且贴着文字。"""

    return (
        text_bar_axis(
            leader,
            text_bbox,
            angle_sin_tol=angle_sin_tol,
            text_tol=text_tol,
        )
        is not None
    )


def text_characteristic_size(
    text_bbox: Sequence[float],
    height: float | None = None,
) -> float:
    """本条标注的尺度：优先字高，否则用包围盒短边。

    指示路径的远近不能用全项目统一的毫米门槛——1:50 详图和
    1:150 平面上，纸上同样长短的引线在模型里差三倍。
    """

    if height is not None and float(height) > 1.0:
        return float(height)
    box = _text_box(text_bbox)
    width = max(box[2] - box[0], 1.0)
    tall = max(box[3] - box[1], 1.0)
    return min(width, tall)


def indicator_text_tol(size: float) -> float:
    return max(float(size) * 2.0, 50.0)


def annotation_layer_text_tol(size: float) -> float:
    """天正引线常停在字旁 2–3 个字高，仍是同一条指示路径的字端。"""

    return max(float(size) * 3.0, 50.0)


def path_text_end_touches(
    leader: ViewLine,
    text_bbox: Sequence[float],
    *,
    pad: float = 0.0,
) -> bool:
    """字端落在字盒（含行栈并盒）内或贴边。只用字端，不就近另找。"""

    box = _text_box(text_bbox)
    padded = (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)
    return _bbox_point_distance(padded, indicator_text_end(leader, box)) == 0.0


def path_in_text_band(
    leader: ViewLine,
    bbox: Sequence[float],
    *,
    pad: float,
) -> bool:
    """最近顶点落在字的阅读行/列上。横字看 Y，竖字看 X。

    用来把「同一条字带上的引线」和「尺寸链短横在另一条标高」分开，
    不是按距离找最近对象。
    """

    box = _text_box(bbox)
    nearest = min(leader.vertices(), key=lambda point: _bbox_point_distance(box, point))
    width = box[2] - box[0]
    tall = box[3] - box[1]
    if width >= tall:
        return (box[1] - pad) <= nearest[1] <= (box[3] + pad)
    return (box[0] - pad) <= nearest[0] <= (box[2] + pad)


def indicator_host_tol(size: float) -> float:
    return max(float(size) * 0.25, 20.0)


def indicator_max_extent(size: float) -> float:
    return max(float(size) * 25.0, 1000.0)


def path_extent(leader: ViewLine) -> float:
    vertices = leader.vertices()
    xs = [point[0] for point in vertices]
    ys = [point[1] for point in vertices]
    return max(max(xs) - min(xs), max(ys) - min(ys))


def path_topology_signature(
    leader: ViewLine,
    text_bbox: Sequence[float],
    *,
    text_tol: float = LEADER_TEXT_TOL,
) -> str:
    """路径的拓扑型，不含长度、不含 DXF 类型。

    同一页上 CT4 的钩可以比 CT6 的钩更长、夹角不同，型仍相同。
    分辨率只保留：开口、折点数、转弯左右、是否有贴字平行段。
    """

    vertices = leader.vertices()
    turns: list[str] = []
    for index in range(1, len(vertices) - 1):
        prev, current, nxt = vertices[index - 1], vertices[index], vertices[index + 1]
        cross = (current[0] - prev[0]) * (nxt[1] - current[1]) - (
            current[1] - prev[1]
        ) * (nxt[0] - current[0])
        if cross > 1e-6:
            turns.append("L")
        elif cross < -1e-6:
            turns.append("R")
        else:
            turns.append("C")
    bar = (
        "bar"
        if indicator_has_text_bar(leader, text_bbox, text_tol=text_tol)
        else "nobar"
    )
    return f"open:{len(vertices)}:{''.join(turns)}:{bar}"


def sheet_indicator_consensus(
    mark_signatures: Mapping[int, set[str]],
    *,
    minimum_support: int = 2,
) -> frozenset[str]:
    """同页同类标注旁边反复出现的路径型，就是这一页的标注段。

    按「覆盖了几条标注」计票，不按路径条数计票，避免一条标注
    旁边堆了多根同类线就刷票。支持数 < 2 时不做共识——单标
    注页不能从重复里学习，退回单条几何跟随。
    """

    if len(mark_signatures) < minimum_support:
        return frozenset()
    support: dict[str, int] = {}
    for signatures in mark_signatures.values():
        for signature in signatures:
            support[signature] = support.get(signature, 0) + 1
    eligible = {
        signature: count
        for signature, count in support.items()
        if count >= minimum_support
    }
    if not eligible:
        return frozenset()
    best = max(eligible.values())
    return frozenset(
        signature for signature, count in eligible.items() if count == best
    )


def follow_indicator(
    leader: ViewLine,
    text_bbox: Sequence[float],
    *,
    text_tol: float = LEADER_TEXT_TOL,
) -> tuple[float, float] | None:
    """标注归属的几何原语：一条短路径从文字指向对象。

    制图上常见画法，规则相同——
    1. 直引线：一端贴文字，另一端落在对象上；
    2. 钩形引线：先有一段与文字平行的短线，再折向对象。
    图层名、实体类型（LINE / 开口折线 / 两段相接的 LINE）都只是编码，
    不是规则本身。构件边线两端都在对象上，不算指示路径。
    """

    if leader_text_distance(leader, text_bbox) > text_tol:
        return None
    return leader_object_anchor(leader, text_bbox)


def compose_shared_endpoint_leaders(
    first: ViewLine,
    second: ViewLine,
    *,
    join_tol: float = 1.0,
) -> ViewLine | None:
    """两段短线若共用端点，拼成一条钩形指示路径。"""

    ends_a = (first.start, first.end)
    ends_b = (second.start, second.end)
    for left in ends_a:
        for right in ends_b:
            if ((left[0] - right[0]) ** 2 + (left[1] - right[1]) ** 2) ** 0.5 > join_tol:
                continue
            a_far = first.end if left == first.start else first.start
            b_far = second.end if right == second.start else second.start
            if ((a_far[0] - b_far[0]) ** 2 + (a_far[1] - b_far[1]) ** 2) ** 0.5 <= join_tol:
                return None
            return ViewLine(
                handle=f"{first.handle}+{second.handle}",
                layer_leaf=first.layer_leaf or second.layer_leaf,
                start=a_far,
                end=b_far,
                source_record_id=first.source_record_id,
                occurrence_id=first.occurrence_id,
                cad_object_ref=first.cad_object_ref,
                geometry_ref=first.geometry_ref,
                points=(a_far, left, b_far),
            )
    return None


def indicators_near_text(
    leaders: Sequence[ViewLine],
    text_bbox: Sequence[float],
    *,
    text_tol: float = LEADER_TEXT_TOL,
    max_extent: float | None = None,
) -> list[ViewLine]:
    """文字近旁的短路径，含两段共端点拼成的钩。"""

    near = [
        leader
        for leader in leaders
        if leader_text_distance(leader, text_bbox) <= text_tol
        and (max_extent is None or path_extent(leader) <= max_extent)
    ]
    composed = list(near)
    for index, first in enumerate(near):
        for second in near[index + 1 :]:
            hooked = compose_shared_endpoint_leaders(first, second)
            if hooked is not None:
                composed.append(hooked)
    return composed


def leader_part_handles(handle: str) -> set[str]:
    return {part for part in str(handle).split("+") if part}


def _bbox_point_distance(
    bbox: tuple[float, float, float, float],
    point: Sequence[float],
) -> float:
    x, y = float(point[0]), float(point[1])
    dx = max(bbox[0] - x, x - bbox[2], 0.0)
    dy = max(bbox[1] - y, y - bbox[3], 0.0)
    return (dx * dx + dy * dy) ** 0.5


#: 公开名；下划线版本保留给既有调用方。
bbox_point_distance = _bbox_point_distance


def point_segment_distance(
    point: Sequence[float],
    start: Sequence[float],
    end: Sequence[float],
) -> float:
    ax, ay = float(start[0]), float(start[1])
    bx, by = float(end[0]), float(end[1])
    px, py = float(point[0]), float(point[1])
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 <= 1e-12:
        return ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
    return ((px - (ax + t * dx)) ** 2 + (py - (ay + t * dy)) ** 2) ** 0.5


def point_ring_distance(
    point: Sequence[float],
    vertices: Sequence[Sequence[float]],
) -> float:
    cleaned = [(float(item[0]), float(item[1])) for item in vertices]
    if len(cleaned) < 2:
        return float("inf")
    if cleaned[0] != cleaned[-1]:
        cleaned.append(cleaned[0])
    return min(
        point_segment_distance(point, cleaned[index], cleaned[index + 1])
        for index in range(len(cleaned) - 1)
    )


def point_in_ring(
    point: Sequence[float],
    vertices: Sequence[Sequence[float]],
) -> bool:
    """Even-odd ray cast; boundary counts as inside."""

    if point_ring_distance(point, vertices) <= 1e-6:
        return True
    cleaned = [(float(item[0]), float(item[1])) for item in vertices]
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1]:
        cleaned = cleaned[:-1]
    if len(cleaned) < 3:
        return False
    x, y = float(point[0]), float(point[1])
    inside = False
    j = len(cleaned) - 1
    for i, (xi, yi) in enumerate(cleaned):
        xj, yj = cleaned[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-30) + xi:
            inside = not inside
        j = i
    return inside


def apply_matrix_point(matrix: Any, point: Sequence[float]) -> tuple[float, float]:
    if not isinstance(matrix, Sequence) or len(matrix) < 3:
        return (float(point[0]), float(point[1]))
    values = [float(point[0]), float(point[1]), 0.0, 1.0]
    return (
        sum(float(matrix[0][column]) * values[column] for column in range(4)),
        sum(float(matrix[1][column]) * values[column] for column in range(4)),
    )
