"""门窗身份（建施平面图面语法，不是图层名）。

一门/一窗成立，当且仅当同时满足：

1. 有类型编号。编号采用稳定字母族 + 数字的句法；字母族不是门/窗类别
   白名单。房间名、轴号、就近任何字都不是编号。
2. 图形是洞口符号：平开门为约 1/4 开启弧（铰链 + 关闭边 + 开启边等径），
   窗为墙身带里的扇线，不是房间轮廓、不是图框。
3. 编号落在该洞口的规定注写位（图例旁、开启侧或洞口沿线），
   不是房间正中，也不抄邻洞的号。

禁止：就近文字、就近对象回退；图层名 ``DOOR`` / ``WINDOW`` / ``A-DOOR``
当身份；无号洞口继承邻号；把结施板心编号规则改成门窗。

四层特权：本模块只钉第 1 层（GB/T 50001 图线/符号）和第 2 层
（GB/T 50104 门窗图例与编号）。立面材料、防火分区宜、院内图层
进出版审查卡，不在这里写成 if。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.architecture.rules.index_bubble import text_sits_in_bubble
from cdm_ir.disciplines.architecture.rules.mark_syntax import (
    TYPE_MARK_RE,
    allows_sash_door_hint,
    class_hint,
    is_type_mark_syntax,
    normalize_type_mark,
)
from cdm_ir.disciplines.common.physical_evidence import (
    LeaderTextIndex,
    build_leader_text_index,
    leaders_for_text,
    physical_opening_key,
    physical_text_key,
)

RULE_ID = "door_window_mark"
#: 无对象端门窗号在标注器标 awaiting，入座通道仍当号源。不是废弃。
AWAITING_OPENING_SYMBOL = "awaiting_opening_symbol"
SEATING_MARK_STATUSES = frozenset(
    {"", "paired", "unbound", AWAITING_OPENING_SYMBOL}
)
CONSUMED_BINDING_STATUSES = tuple(
    status for status in ("paired", "unbound", AWAITING_OPENING_SYMBOL)
)

MANIFEST = {
    "id": "door_extractor",
    "title": "门号入座",
    "discipline": "architecture",
    "grammar_layer": "discipline_notation",
    "depends_on": (
        "annotation_extractor",
        "index_bubble",
        "opening_symbol_extractor",
    ),
    "consumes": (
        "annotation_extractor",
        "index_bubble",
        "opening_symbol_extractor",
    ),
    "emits": ("door",),
    "code_paths": ("cdm_ir.disciplines.architecture.extractors.door",),
    "overlay": "candidates",
    "in_default_pipeline": True,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "identify_door_windows",
    "consumes_edge_types": ("mark_to_member",),
    "consumes_status_literals": CONSUMED_BINDING_STATUSES,
}

#: 兼容公开常量；句法的唯一来源在 ``mark_syntax``。
MARK_RE = TYPE_MARK_RE
#: 防火门常拆成三截：FM + 甲/乙/丙 + 四位洞口尺寸（可带类型后缀）。
#: 只在同一注写组里拼。
_FIRE_HEAD_RE = re.compile(r"^(?:GFM|FJM|FM)$", re.IGNORECASE)
_FIRE_SIZE_RE = re.compile(r"^\d{4}[A-Za-z]?$")
_FIRE_GRADES = {"甲", "乙", "丙"}
#: 同一注写行上相邻两截字的空隙：贴着写，不是页内就近。
_FIRE_LINE_TOL = 400.0
_FIRE_GAP_MAX = 500.0

#: 开启弧半径过短则不是门扇，是尺寸弧或轴号。
MIN_ARC_RADIUS = 400.0
#: 1/4 圆弧的夹角窗口（度）。线型名不是门槛。
QUARTER_ARC_DEG = (80.0, 100.0)
#: 窗扇在墙身带内的长度：洞口，不是整面房间边。
MIN_WINDOW_LENGTH = 400.0
MAX_WINDOW_LENGTH = 6000.0
#: 窗必须落在墙厚带里。墙厚是图形，不是图层。
MIN_WALL_THICKNESS = 80.0
MAX_WALL_THICKNESS = 600.0
#: 门号可写在铰链外侧墙身旁；窗号仍贴洞口，不沿立面抄邻窗。
SEAT_ALONG_PAD_RATIO = 0.20
SEAT_ALONG_PAD_MIN = 80.0
DOOR_ALONG_PAD_RATIO = 1.40
DOOR_ALONG_PAD_MIN = 400.0
#: 铰链到编号的上限，避免同一道墙上邻樘的座位叠在一起。
#: 1:100 上约 16 mm 图纸距离；再远就进房间心，不是图例旁。
DOOR_HINGE_DIST_RATIO = 2.00
#: 编号法向伸出：图例旁，到不了房间心。
#: 门号常写在铰链外侧墙身，伸出不随门宽等比缩小。
#: 1:100 上约 20 mm 图纸距离。
SEAT_OUTBOARD_RATIO = 0.90
SEAT_OUTBOARD_MIN = 350.0
SEAT_OUTBOARD_MAX = 2000.0
DOOR_OUTBOARD_MIN = 1200.0
#: 门号允许落在关闭边外侧（墙外），但不进房间纵深。
SEAT_INBOARD_RATIO = 0.15
#: 宽扇（折叠/防火大门）编号可写在开启边端点旁。窄扇端点球会吞邻号。
WIDE_LEAF_FOR_END_SEAT = 3000.0
#: 同 INSERT 对开：等径 1/4 摆且铰距 ≈ 2×半径，收成一樘座位。
#: 无共享父路径的视口弧不收。不是就近第二扇。
_DOUBLE_LEAF_HINGE_TOL = 50.0
_DOUBLE_LEAF_HINGE_RATIO = 0.08


@dataclass(frozen=True)
class DoorWindowIdentity:
    """规则命中的一门或一窗：类型编号 + 洞口符号 + 规定注写位。"""

    mark: str
    kind: str
    mark_item: Mapping[str, Any]
    opening: Mapping[str, Any]
    basis: str = RULE_ID

    def as_record(self) -> dict[str, Any]:
        center = _opening_center(self.opening)
        refs = _evidence_from(
            self.mark_item,
            self.opening,
            self.opening.get("paired_opening")
            if isinstance(self.opening.get("paired_opening"), Mapping)
            else None,
        )
        return {
            "kind": self.kind,
            "mark": self.mark,
            "basis": self.basis,
            "center": center,
            "source_record_id": refs[0] if refs else None,
            "occurrence_id": self.mark_item.get("occurrence_id")
            or self.opening.get("occurrence_id"),
            "evidence_refs": refs,
            "opening_geometry": _normalized_opening_geometry(self.opening),
        }


def is_type_mark(value: Any) -> bool:
    return is_type_mark_syntax(value)


def compose_fire_marks(
    texts: Sequence[Mapping[str, Any]],
    leaders: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """把拆开的防火门号拼成完整号。拼不成就放弃。

    只许：指示路径对象端相同，或同一注写组（共宿主 / 共 ATTRIB 属主 /
    同一注写行上按规定词序相邻）。禁止就近文字、禁止就近对象。
    """

    tokens = [_fire_token(item) for item in texts]
    tokens = [item for item in tokens if item is not None]
    if not tokens:
        return []

    groups: list[list[dict[str, Any]]] = []
    used: set[int] = set()
    for group in _fire_groups_by_host(tokens):
        packed = _fire_triplets(group, used)
        groups.extend(packed)
    for group in _fire_groups_by_leader(tokens, leaders):
        packed = _fire_triplets(group, used)
        groups.extend(packed)
    for group in _fire_groups_by_writing_line(tokens):
        packed = _fire_triplets(group, used)
        groups.extend(packed)

    found: list[dict[str, Any]] = []
    leader_index = build_leader_text_index(leaders)
    for group in groups:
        mark = _composed_fire_value(group)
        if mark is None:
            continue
        item = _composed_fire_item(group, mark, leader_index)
        if item is not None:
            found.append(item)
    return found


def opening_kind(opening: Mapping[str, Any]) -> str | None:
    """只认洞口符号。图层名即使叫 DOOR/WINDOW 也不给身份。"""

    declared = str(opening.get("kind") or "").strip().lower()
    if declared in {"door_arc", "door"} and _is_quarter_arc(opening):
        return "door"
    if declared in {"window_leaf", "window"} and _is_window_leaf(opening):
        return "window"
    return None


def mark_in_prescribed_seat(
    point: Sequence[float],
    opening: Mapping[str, Any],
    *,
    kind: str,
    relaxed: bool = False,
    interior: bool = False,
    along_family: str | None = None,
) -> bool:
    """编号必须在该洞口图例旁。禁止用距离最小的字或对象回退。"""

    frame = _opening_frame(opening, kind=kind)
    if frame is None:
        return False
    if kind == "door":
        return _door_mark_in_seat(point, opening, relaxed=relaxed)
    origin, along, normal, width = frame
    u, v = _to_uv(point, origin, along, normal)
    door_pad = along_family == "door"
    if interior:
        pad = 0.0
    elif door_pad:
        pad = max(DOOR_ALONG_PAD_MIN, DOOR_ALONG_PAD_RATIO * width)
    else:
        pad = max(SEAT_ALONG_PAD_MIN, SEAT_ALONG_PAD_RATIO * width)
    if door_pad:
        outboard = SEAT_OUTBOARD_MAX
    else:
        outboard = min(
            SEAT_OUTBOARD_MAX,
            max(SEAT_OUTBOARD_MIN, SEAT_OUTBOARD_RATIO * width),
        )
    return -pad <= u <= width + pad and abs(v) <= outboard


def mark_inside_index_bubble(
    mark: Mapping[str, Any],
    bubbles: Sequence[Any],
) -> bool:
    """圈内短号是索引，不是门窗编号。看字心，不看对象端。"""

    return bool(bubbles) and text_sits_in_bubble(mark, bubbles)


def identify_door_windows(
    marks: Sequence[Mapping[str, Any]],
    openings: Sequence[Mapping[str, Any]],
    *,
    index_bubbles: Sequence[Any] = (),
    schedule_marks: Sequence[str] = (),
) -> list[DoorWindowIdentity]:
    """执行门窗身份，只发布所有最大匹配中不变的文字—洞口对。"""

    if index_bubbles:
        marks = [
            item for item in marks if not mark_inside_index_bubble(item, index_bubbles)
        ]
    unique_seats: dict[tuple[str, str], tuple[str, Mapping[str, Any]]] = {}
    ordered_openings = sorted(
        openings,
        key=lambda item: (
            str(item.get("source_record_id") or ""),
            str(item.get("occurrence_id") or ""),
            str(item.get("kind") or ""),
        ),
    )
    for opening in ordered_openings:
        kind = opening_kind(opening)
        key = physical_opening_key(opening, kind=kind) if kind is not None else None
        if kind is not None and key is not None:
            unique_seats.setdefault((kind, key), (kind, opening))
    seats = _collapse_insert_double_leaf_door_seats(
        [unique_seats[key] for key in sorted(unique_seats)]
    )
    if not seats:
        return []

    admitted = _admitted_schedule_marks(schedule_marks)
    unique_marks: dict[tuple[str, str], tuple[str, Mapping[str, Any]]] = {}
    ordered_marks = sorted(
        marks,
        key=lambda item: (
            str(item.get("source_record_id") or ""),
            str(item.get("occurrence_id") or ""),
            str(item.get("value") or ""),
        ),
    )
    for item in ordered_marks:
        mark = normalize_type_mark(item.get("value"))
        if mark is None:
            continue
        if not _plan_mark_admitted(mark, admitted):
            continue
        point = _bind_point(item)
        if point is None:
            continue
        mark_key = physical_text_key(item) or _fallback_mark_key(item, mark)
        unique_marks.setdefault((mark, mark_key), (mark, item))
    mark_nodes = [unique_marks[key] for key in sorted(unique_marks)]
    if not mark_nodes:
        return []

    seat_index = {id(opening): index for index, (_kind, opening) in enumerate(seats)}
    edges: dict[int, tuple[int, ...]] = {}
    edge_records: dict[tuple[int, int], tuple[str, Mapping[str, Any]]] = {}
    for mark_index, (mark, item) in enumerate(mark_nodes):
        point = _bind_point(item)
        assert point is not None
        hits = _layered_mark_hits(point, seats, mark)
        indexes: set[int] = set()
        for kind, opening in hits:
            opening_index = seat_index.get(id(opening))
            if opening_index is None:
                continue
            indexes.add(opening_index)
            edge_records[(mark_index, opening_index)] = (kind, opening)
        edges[mark_index] = tuple(sorted(indexes))

    matching = _maximum_bipartite_matching(tuple(range(len(mark_nodes))), edges)
    maximum_size = len(matching)
    if maximum_size == 0:
        return []
    forced: list[tuple[int, int]] = []
    for pair in sorted(matching.items()):
        alternative = _maximum_bipartite_matching(
            tuple(range(len(mark_nodes))),
            edges,
            forbidden=pair,
        )
        if len(alternative) < maximum_size:
            forced.append(pair)

    found: list[DoorWindowIdentity] = []
    for mark_index, opening_index in forced:
        mark, item = mark_nodes[mark_index]
        edge = edge_records.get((mark_index, opening_index))
        if edge is None:
            continue
        kind, opening = edge
        found.append(
            DoorWindowIdentity(
                mark=mark,
                kind=kind,
                mark_item=item,
                opening=opening,
            )
        )
    found.sort(
        key=lambda item: (
            item.kind,
            item.mark,
            str(physical_opening_key(item.opening, kind=item.kind) or ""),
        )
    )
    return found


def _layered_mark_hits(
    point: tuple[float, float],
    seats: Sequence[tuple[str, Mapping[str, Any]]],
    mark: str,
) -> list[tuple[str, Mapping[str, Any]]]:
    for relaxed, interior in ((False, True), (False, False), (True, False)):
        hits = _hits_in_seat(
            point,
            seats,
            set(),
            mark,
            relaxed=relaxed,
            interior=interior,
        )
        if hits:
            return hits
    return []


def _maximum_bipartite_matching(
    left_nodes: Sequence[int],
    edges: Mapping[int, Sequence[int]],
    *,
    forbidden: tuple[int, int] | None = None,
) -> dict[int, int]:
    right_to_left: dict[int, int] = {}

    def augment(left: int, seen: set[int]) -> bool:
        for right in edges.get(left, ()):
            if forbidden == (left, right) or right in seen:
                continue
            seen.add(right)
            previous = right_to_left.get(right)
            if previous is None or augment(previous, seen):
                right_to_left[right] = left
                return True
        return False

    for left in left_nodes:
        augment(left, set())
    return {left: right for right, left in right_to_left.items()}


def _fallback_mark_key(item: Mapping[str, Any], mark: str) -> str:
    return repr(
        (
            mark.upper().replace(" ", ""),
            item.get("source_record_id"),
            item.get("occurrence_id"),
            _xy(item, "center_local", "center"),
            tuple(item.get("bbox") or ()),
        )
    )


def _hits_in_seat(
    point: tuple[float, float],
    seats: Sequence[tuple[str, Mapping[str, Any]]],
    used_openings: set[int],
    mark: str,
    *,
    relaxed: bool,
    interior: bool = False,
) -> list[tuple[str, Mapping[str, Any]]]:
    door_sash = class_hint(mark) == "door" and allows_sash_door_hint(mark)
    hits = [
        (kind, opening)
        for kind, opening in seats
        if id(opening) not in used_openings
        and mark_in_prescribed_seat(
            point,
            opening,
            kind=kind,
            relaxed=relaxed,
            interior=interior,
            along_family="door" if door_sash and kind == "window" else None,
        )
    ]
    return _unique_opening_hits(hits, mark, point=point)


def _unique_opening_hits(
    hits: Sequence[tuple[str, Mapping[str, Any]]],
    mark: str,
    *,
    point: tuple[float, float] | None = None,
) -> list[tuple[str, Mapping[str, Any]]]:
    """合并同一物理符号，并应用非排他的编号族类别提示。

    未知族和门窗组合族仍由唯一几何决定。已知门/窗族可在门弧与窗扇
    座位重叠时消歧；常见非防火门族的唯一扇线可表达推拉门。防火门族
    不得只凭扇线强转为门。
    """

    chosen = list(hits)
    hint = class_hint(mark)
    if hint in {"door", "window"} and chosen:
        typed = [item for item in chosen if item[0] == hint]
        if typed:
            chosen = typed
        elif hint == "door" and allows_sash_door_hint(mark):
            chosen = [item for item in chosen if item[0] == "window"]
        else:
            return []
    if len(chosen) <= 1:
        return _sash_door_if_hinted(chosen, mark)
    chosen = _collapse_same_opening(chosen)
    if point is not None and len(chosen) > 1:
        interior = [item for item in chosen if _along_interior(point, item[1], item[0])]
        if interior:
            chosen = _collapse_same_opening(interior)
    if hint == "combined" and len(chosen) > 1:
        clustered = _cluster_combined_hits(chosen)
        if len(clustered) == 1:
            chosen = clustered
    return _sash_door_if_hinted(chosen, mark)


def _sash_door_if_hinted(
    hits: list[tuple[str, Mapping[str, Any]]],
    mark: str,
) -> list[tuple[str, Mapping[str, Any]]]:
    if (
        len(hits) == 1
        and hits[0][0] == "window"
        and allows_sash_door_hint(mark)
    ):
        return [("door", hits[0][1])]
    return hits


def _collapse_same_opening(
    hits: Sequence[tuple[str, Mapping[str, Any]]],
) -> list[tuple[str, Mapping[str, Any]]]:
    if len(hits) <= 1:
        return list(hits)
    kinds = {kind for kind, _opening in hits}
    if kinds == {"door"}:
        hinges: set[tuple[int, int]] = set()
        nested_keys: list[str | None] = []
        for _kind, opening in hits:
            hinge = _xy(opening, "hinge")
            if hinge is None:
                return list(hits)
            hinges.add((int(round(hinge[0] / 50.0)), int(round(hinge[1] / 50.0))))
            nested_keys.append(_nested_insert_key(opening))
        if len(hinges) == 1:
            return [hits[0]]
        if (
            nested_keys
            and nested_keys[0] is not None
            and all(key == nested_keys[0] for key in nested_keys)
        ):
            return [hits[0]]
    if kinds == {"window"}:
        clustered = _cluster_window_hits(hits)
        if len(clustered) == 1:
            return [clustered[0]]
    return list(hits)


def _cluster_window_hits(
    hits: Sequence[tuple[str, Mapping[str, Any]]],
) -> list[tuple[str, Mapping[str, Any]]]:
    """同一墙厚带上重叠的平行扇线收成一樘。邻窗各算各的。"""

    parent = list(range(len(hits)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for i, _left in enumerate(hits):
        for j in range(i + 1, len(hits)):
            if _same_window_pair(hits[i][1], hits[j][1]):
                parent[find(j)] = find(i)
    groups: dict[int, tuple[str, Mapping[str, Any]]] = {}
    for index, item in enumerate(hits):
        groups.setdefault(find(index), item)
    return list(groups.values())


def _same_window_cluster(hits: Sequence[tuple[str, Mapping[str, Any]]]) -> bool:
    return len(hits) > 1 and len(_cluster_window_hits(hits)) == 1


def _same_window_pair(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    """同一墙厚带里等长重叠的平行扇线是一樘，不是隔壁两窗。"""

    a0 = _xy(left, "start")
    a1 = _xy(left, "end")
    b0 = _xy(right, "start")
    b1 = _xy(right, "end")
    if a0 is None or a1 is None or b0 is None or b1 is None:
        return False
    if not _nearly_parallel(a0, a1, b0, b1):
        return False
    left_len = _dist(a0, a1)
    right_len = _dist(b0, b1)
    if abs(left_len - right_len) > 0.25 * max(left_len, right_len):
        return False
    mid = ((b0[0] + b1[0]) / 2.0, (b0[1] + b1[1]) / 2.0)
    if _point_to_segment(mid, a0, a1) > MAX_WALL_THICKNESS:
        return False
    axis = _unit(_sub(a1, a0))
    if axis is None:
        return False
    left_span = _project_span(a0, a1, a0, axis)
    right_span = _project_span(b0, b1, a0, axis)
    overlap = min(left_span[1], right_span[1]) - max(left_span[0], right_span[0])
    return overlap >= 0.50 * min(left_len, right_len)


def _same_combined_band_pair(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    """门连窗：同一墙厚带上相邻扇线是一樘，不要求等长。"""

    a0 = _xy(left, "start")
    a1 = _xy(left, "end")
    b0 = _xy(right, "start")
    b1 = _xy(right, "end")
    if a0 is None or a1 is None or b0 is None or b1 is None:
        return False
    if not _nearly_parallel(a0, a1, b0, b1):
        return False
    mid = ((b0[0] + b1[0]) / 2.0, (b0[1] + b1[1]) / 2.0)
    if _point_to_segment(mid, a0, a1) > MAX_WALL_THICKNESS:
        return False
    axis = _unit(_sub(a1, a0))
    if axis is None:
        return False
    left_span = _project_span(a0, a1, a0, axis)
    right_span = _project_span(b0, b1, a0, axis)
    overlap = min(left_span[1], right_span[1]) - max(left_span[0], right_span[0])
    gap = max(left_span[0], right_span[0]) - min(left_span[1], right_span[1])
    return overlap >= 0.0 or gap <= MAX_WALL_THICKNESS


def _cluster_combined_hits(
    hits: Sequence[tuple[str, Mapping[str, Any]]],
) -> list[tuple[str, Mapping[str, Any]]]:
    windows = [item for item in hits if item[0] == "window"]
    others = [item for item in hits if item[0] != "window"]
    if len(windows) <= 1:
        return list(hits)
    parent = list(range(len(windows)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for i, _left in enumerate(windows):
        for j in range(i + 1, len(windows)):
            if _same_combined_band_pair(windows[i][1], windows[j][1]):
                parent[find(j)] = find(i)
    groups: dict[int, list[tuple[str, Mapping[str, Any]]]] = {}
    for index, item in enumerate(windows):
        groups.setdefault(find(index), []).append(item)
    clustered = [
        max(group, key=lambda item: _opening_length(item[1]))
        for group in groups.values()
    ]
    return clustered + others


def _opening_length(opening: Mapping[str, Any]) -> float:
    start = _xy(opening, "start")
    end = _xy(opening, "end")
    if start is None or end is None:
        return 0.0
    return _dist(start, end)


def _admitted_schedule_marks(schedule_marks: Sequence[str]) -> frozenset[str]:
    admitted: set[str] = set()
    for value in schedule_marks:
        mark = normalize_type_mark(value)
        if mark is not None:
            admitted.add(mark)
    return frozenset(admitted)


def _plan_mark_admitted(mark: str, schedule_marks: frozenset[str]) -> bool:
    """有门窗表时只收表内编号。C5 既不是尺寸形式也不在表内。"""

    if schedule_marks:
        return mark in schedule_marks
    return True


def _project_span(
    start: tuple[float, float],
    end: tuple[float, float],
    origin: tuple[float, float],
    axis: tuple[float, float],
) -> tuple[float, float]:
    s0 = (start[0] - origin[0]) * axis[0] + (start[1] - origin[1]) * axis[1]
    s1 = (end[0] - origin[0]) * axis[0] + (end[1] - origin[1]) * axis[1]
    return (s0, s1) if s0 <= s1 else (s1, s0)


def _along_interior(
    point: Sequence[float],
    opening: Mapping[str, Any],
    kind: str,
) -> bool:
    frame = _opening_frame(opening, kind=kind)
    if frame is None:
        return False
    origin, along, _normal, width = frame
    u, _v = _to_uv(point, origin, along, _normal)
    return 0.0 <= u <= width


def _nested_insert_key(opening: Mapping[str, Any]) -> str | None:
    """块内对开两扇共享同一 INSERT 父路径；视图级弧没有这层父。"""

    occ = str(opening.get("occurrence_id") or "")
    path = occ[len("occurrence:") :] if occ.startswith("occurrence:") else occ
    parts = [item for item in path.split("/") if item]
    if len(parts) < 4:
        return None
    return "/".join(parts[:-1])


def _collapse_insert_double_leaf_door_seats(
    seats: Sequence[tuple[str, Mapping[str, Any]]],
) -> list[tuple[str, Mapping[str, Any]]]:
    """入座前：同 INSERT 父路径 ∧ 等径 1/4 ∧ 铰距≈2r → 一樘门座位。

    只收 kind=door。视口级无父路径不收。窗座位原样返回。
    """

    doors = [opening for kind, opening in seats if kind == "door"]
    others = [(kind, opening) for kind, opening in seats if kind != "door"]
    if len(doors) < 2:
        return list(seats)

    groups: dict[str, list[Mapping[str, Any]]] = {}
    leftovers: list[Mapping[str, Any]] = []
    for opening in doors:
        key = _nested_insert_key(opening)
        if key is None:
            leftovers.append(opening)
            continue
        groups.setdefault(key, []).append(opening)

    collapsed: list[Mapping[str, Any]] = list(leftovers)
    for key in sorted(groups):
        group = sorted(
            groups[key],
            key=lambda item: (
                str(item.get("source_record_id") or ""),
                str(item.get("occurrence_id") or ""),
            ),
        )
        used: set[int] = set()
        for index, left in enumerate(group):
            if index in used:
                continue
            partner_index = next(
                (
                    other
                    for other in range(index + 1, len(group))
                    if other not in used
                    and _insert_double_leaf_pair(left, group[other])
                ),
                None,
            )
            if partner_index is None:
                used.add(index)
                collapsed.append(left)
                continue
            used.add(index)
            used.add(partner_index)
            collapsed.append(_merge_double_leaf_opening(left, group[partner_index]))

    merged = [("door", opening) for opening in collapsed] + others
    merged.sort(
        key=lambda item: (
            item[0],
            str(physical_opening_key(item[1], kind=item[0]) or ""),
            str(item[1].get("occurrence_id") or ""),
        )
    )
    return merged


def _insert_double_leaf_pair(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
) -> bool:
    if not _is_quarter_arc(left) or not _is_quarter_arc(right):
        return False
    hinge_left = _xy(left, "hinge")
    hinge_right = _xy(right, "hinge")
    leaf_left = _xy(left, "leaf_end", "closed_end")
    leaf_right = _xy(right, "leaf_end", "closed_end")
    if (
        hinge_left is None
        or hinge_right is None
        or leaf_left is None
        or leaf_right is None
    ):
        return False
    radius_left = _dist(hinge_left, leaf_left)
    radius_right = _dist(hinge_right, leaf_right)
    if radius_left < MIN_ARC_RADIUS or radius_right < MIN_ARC_RADIUS:
        return False
    if abs(radius_left - radius_right) > 0.12 * max(radius_left, radius_right):
        return False
    expected = radius_left + radius_right
    span = _dist(hinge_left, hinge_right)
    return abs(span - expected) <= max(
        _DOUBLE_LEAF_HINGE_TOL, _DOUBLE_LEAF_HINGE_RATIO * expected
    )


def _merge_double_leaf_opening(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
) -> dict[str, Any]:
    ordered = sorted(
        (left, right),
        key=lambda item: (
            str(item.get("source_record_id") or ""),
            str(item.get("occurrence_id") or ""),
        ),
    )
    primary = dict(ordered[0])
    secondary = dict(ordered[1])
    secondary.pop("paired_opening", None)
    primary["paired_opening"] = secondary
    return primary


def _attach_paired_door_leaf(
    normalized: dict[str, Any],
    opening: Mapping[str, Any],
) -> None:
    paired = opening.get("paired_opening")
    if not isinstance(paired, Mapping):
        return
    paired_geom = _normalized_opening_geometry(paired, symbol_kind="door_swing")
    paired_hinge = paired_geom.get("hinge")
    normalized["paired_leaf"] = {
        "hinge": paired_hinge,
        "leaf_end": paired_geom.get("leaf_end"),
        "swing_end": paired_geom.get("swing_end"),
        "radius": paired_geom.get("radius"),
        "leaf_segment": paired_geom.get("leaf_segment"),
        "swing_segment": paired_geom.get("swing_segment"),
        "span_deg": paired_geom.get("span_deg"),
        "source_record_id": paired_geom.get("source_record_id"),
        "occurrence_id": paired_geom.get("occurrence_id"),
    }
    hinge = normalized.get("hinge")
    if hinge is not None and paired_hinge is not None:
        normalized["hinges"] = [hinge, paired_hinge]
    extra = paired_geom.get("evidence_refs") or ()
    if extra:
        seen = set(normalized.get("evidence_refs") or ())
        refs = list(normalized.get("evidence_refs") or ())
        for value in extra:
            text = str(value or "").strip()
            if text and text not in seen:
                seen.add(text)
                refs.append(text)
        normalized["evidence_refs"] = refs


def is_seating_door_window_mark(item: Mapping[str, Any]) -> bool:
    """标注包里可流入入座的门窗号。awaiting_opening_symbol 等开启符号确认，不是丢弃。"""

    if str(item.get("kind") or "") != RULE_ID:
        return False
    return str(item.get("status") or "") in SEATING_MARK_STATUSES


def emit_mark_to_member_edges(
    seated: Sequence[Mapping[str, Any]],
    annotations: Sequence[Mapping[str, Any]],
    *,
    producer: str,
    revision: str,
    kind: str,
) -> list[dict[str, Any]]:
    """门窗号原生 ``mark_to_member``。已入座 bound；awaiting 未入座 deferred。禁止就近。"""

    from cdm_ir.assembly.view import FORBIDDEN_BASIS, SCHEMA_ID, SCHEMA_VERSION, validate_assembly_edge

    seated_sources = {
        source
        for record in seated
        for source in (_mark_source(record),)
        if source
    }
    by_source = {
        str(item.get("source_record_id") or "").strip(): item
        for item in annotations
        if isinstance(item, Mapping) and str(item.get("source_record_id") or "").strip()
    }
    edges: list[dict[str, Any]] = []
    for record in seated:
        if not isinstance(record, Mapping):
            continue
        source = _mark_source(record)
        group_id = str(record.get("candidate_group_id") or "").strip()
        if not source or not group_id:
            continue
        drawing = _edge_drawing(record)
        annotation = by_source.get(source) or {}
        basis = (
            "object_end_unique"
            if _has_object_end(annotation) or _has_object_end(record)
            else "prescribed_seat"
        )
        if basis in FORBIDDEN_BASIS or basis == "score_window":
            raise ValueError(f"mark_to_member 禁止 basis={basis}")
        occ = _mark_occurrence(record)
        edges.append(
            _native_mark_to_member_edge(
                revision=revision,
                left=_edge_endpoint(
                    "mark",
                    source_record_id=source,
                    occurrence_id=occ,
                    drawing_number=drawing,
                ),
                right=_edge_endpoint(
                    "member",
                    candidate_group_id=group_id,
                    drawing_number=drawing,
                ),
                basis=basis,
                status="bound",
                producer=producer,
                drawing_numbers=_edge_drawings(drawing),
                evidence_refs=_edge_refs((source, occ, group_id)),
                mark=str(record.get("mark") or ""),
                schema_id=SCHEMA_ID,
                schema_version=SCHEMA_VERSION,
                validate=validate_assembly_edge,
            )
        )
    for item in annotations:
        if not isinstance(item, Mapping) or not is_seating_door_window_mark(item):
            continue
        if str(item.get("status") or "") != AWAITING_OPENING_SYMBOL:
            continue
        source = str(item.get("source_record_id") or "").strip()
        if not source or source in seated_sources:
            continue
        if not _kind_owns_deferred(kind, item.get("value")):
            continue
        drawing = _edge_drawing(item)
        occ = str(item.get("occurrence_id") or "").strip()
        edges.append(
            _native_mark_to_member_edge(
                revision=revision,
                left=_edge_endpoint(
                    "mark",
                    source_record_id=source,
                    occurrence_id=occ,
                    drawing_number=drawing,
                ),
                right=_edge_endpoint("member", drawing_number=drawing),
                basis="prescribed_seat",
                status="deferred",
                producer=producer,
                drawing_numbers=_edge_drawings(drawing),
                evidence_refs=_edge_refs((source, occ)),
                mark=str(item.get("value") or ""),
                deferred_reason=AWAITING_OPENING_SYMBOL,
                schema_id=SCHEMA_ID,
                schema_version=SCHEMA_VERSION,
                validate=validate_assembly_edge,
            )
        )
    return edges


def write_native_mark_to_member_edges(
    destination: str | Path,
    *,
    kind: str,
) -> list[dict[str, Any]]:
    """把原生边写入 door/window 观察页 ``edges[]``。不改候选、不跑 L3。"""

    root = Path(destination).expanduser().resolve()
    extractor_id = "door_extractor" if kind == "door" else "window_extractor"
    path = root / "components" / extractor_id / "observations.jsonl"
    if not path.is_file():
        return []
    pages = _read_jsonl_rows(path)
    seated = [
        record
        for page in pages
        for record in (page.get("candidates") or ())
        if isinstance(record, Mapping)
    ]
    edges = emit_mark_to_member_edges(
        seated,
        load_seating_annotations(root),
        producer=extractor_id,
        revision=_page_revision(pages, root),
        kind=kind,
    )
    by_drawing: dict[str, list[dict[str, Any]]] = {}
    for edge in edges:
        for drawing in edge.get("drawing_numbers") or ():
            token = str(drawing or "").strip().upper()
            if token:
                by_drawing.setdefault(token, []).append(edge)
    written = []
    for page in pages:
        drawing = str(page.get("drawing_number") or "").strip().upper()
        page["edges"] = list(by_drawing.get(drawing) or ())
        written.extend(page["edges"])
    path.write_text(
        "".join(json.dumps(page, ensure_ascii=False, separators=(",", ":")) + "\n" for page in pages),
        encoding="utf-8",
    )
    _patch_extractor_consumes(root / "components" / extractor_id / "manifest.json")
    return written


def load_seating_annotations(destination: str | Path) -> list[dict[str, Any]]:
    root = Path(destination).expanduser().resolve()
    found: list[dict[str, Any]] = []
    path = root / "components" / "annotation_extractor" / "observations.jsonl"
    for page in _read_jsonl_rows(path):
        drawing = str(page.get("drawing_number") or "").strip()
        for item in page.get("annotations") or ():
            if not isinstance(item, Mapping):
                continue
            row = dict(item)
            if drawing and not row.get("drawing_number"):
                row["drawing_number"] = drawing
            found.append(row)
    return found


def _bind_point(item: Mapping[str, Any]) -> tuple[float, float] | None:
    """有唯一指示路径时只用对象端。awaiting 无路径才用编号自身位置。禁止就近。"""

    return _xy(item, "object_end") or _xy(item, "center_local", "center")


def _opening_center(opening: Mapping[str, Any]) -> tuple[float, float] | None:
    center = _xy(opening, "center_local", "center")
    if center is not None:
        return center
    start = _xy(opening, "start")
    end = _xy(opening, "end")
    if start is None or end is None:
        return None
    return ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)


def _normalized_opening_geometry(
    opening: Mapping[str, Any],
    *,
    symbol_kind: str | None = None,
) -> dict[str, Any]:
    """保留足以重建开启符号的几何，并携带其原始坐标与引用。"""

    source_kind = str(opening.get("kind") or "").strip() or None
    declared_kind = (source_kind or "").lower()
    if symbol_kind is None:
        symbol_kind = (
            "door_swing" if declared_kind in {"door", "door_arc"} else "window_sash"
        )
    center = (
        _xy(opening, "hinge", "center")
        if symbol_kind == "door_swing"
        else _opening_center(opening)
    )
    if center is None:
        center = _opening_center(opening)
    geometry_refs = opening.get("geometry_refs")
    if isinstance(geometry_refs, Sequence) and not isinstance(
        geometry_refs, (str, bytes)
    ):
        geometry_ref_list = [
            dict(value) if isinstance(value, Mapping) else value
            for value in geometry_refs
        ]
    elif geometry_refs is None:
        geometry_ref_list = []
    else:
        geometry_ref_list = [
            dict(geometry_refs) if isinstance(geometry_refs, Mapping) else geometry_refs
        ]
    raw_member_pairs = opening.get("member_pairs")
    member_pairs = (
        [dict(value) for value in raw_member_pairs if isinstance(value, Mapping)]
        if isinstance(raw_member_pairs, Sequence)
        and not isinstance(raw_member_pairs, (str, bytes))
        else []
    )

    normalized: dict[str, Any] = {
        "symbol_kind": symbol_kind,
        "source_kind": source_kind,
        "center": center,
        "coordinate_frame_ref": opening.get("coordinate_frame_ref"),
        "source_coordinate_frame_ref": opening.get("source_coordinate_frame_ref"),
        "length_unit": opening.get("length_unit"),
        "coordinate_unit_status": opening.get("coordinate_unit_status"),
        "unit_scale_to_meters": opening.get("unit_scale_to_meters"),
        "unit_conversion_basis": opening.get("unit_conversion_basis"),
        "transform_ref": opening.get("transform_ref"),
        "transform_id": opening.get("transform_id"),
        "source_record_id": opening.get("source_record_id"),
        "occurrence_id": opening.get("occurrence_id"),
        "cad_object_ref": opening.get("cad_object_ref"),
        "geometry_ref": opening.get("geometry_ref"),
        "geometry_refs": geometry_ref_list,
        "member_pairs": member_pairs,
        "evidence_refs": _evidence_from(opening),
    }
    if symbol_kind == "door_swing":
        hinge = _xy(opening, "hinge", "center")
        leaf_end = _xy(opening, "leaf_end", "closed_end", "start")
        swing_end = _xy(opening, "swing_end", "open_end", "end")
        radius = _number(opening.get("radius"))
        if radius is None and hinge is not None and leaf_end is not None:
            radius = _dist(hinge, leaf_end)
        normalized.update(
            {
                "hinge": hinge,
                "leaf_end": leaf_end,
                "swing_end": swing_end,
                "radius": radius,
                "arc_start": _xy(opening, "start") or leaf_end,
                "arc_end": _xy(opening, "end") or swing_end,
                "leaf_segment": (
                    {"start": hinge, "end": leaf_end}
                    if hinge is not None and leaf_end is not None
                    else None
                ),
                "swing_segment": (
                    {"start": hinge, "end": swing_end}
                    if hinge is not None and swing_end is not None
                    else None
                ),
                "span_deg": _number(opening.get("span_deg")),
            }
        )
        _attach_paired_door_leaf(normalized, opening)
        return normalized

    start = _xy(opening, "start")
    end = _xy(opening, "end")
    direction = (
        _unit(_sub(end, start)) if start is not None and end is not None else None
    )
    normalized.update(
        {
            "start": start,
            "end": end,
            "direction": direction,
            "length": _dist(start, end) if start is not None and end is not None else None,
            "wall_thickness": _number(opening.get("wall_thickness")),
        }
    )
    return normalized


def _evidence_from(*items: Mapping[str, Any] | None) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()
    visited: set[int] = set()

    def add(value: Any) -> None:
        text = str(value or "").strip()
        if not text or text in seen:
            return
        seen.add(text)
        refs.append(text)

    def collect_reference(value: Any) -> None:
        if isinstance(value, Mapping):
            collect(value)
            return
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            for nested in value:
                collect_reference(nested)
            return
        add(value)

    def collect(item: Mapping[str, Any]) -> None:
        identity = id(item)
        if identity in visited:
            return
        visited.add(identity)
        for key in (
            "source_record_id",
            "source_record_ids",
            "occurrence_id",
            "occurrence_ids",
            "cad_object_ref",
            "geometry_ref",
            "geometry_refs",
            "member_pairs",
            "evidence_refs",
        ):
            collect_reference(item.get(key))
        for side in ("left", "right"):
            segment = item.get(side)
            if isinstance(segment, Mapping):
                collect(segment)

    # 先走旧字段和旧顺序，确保已有记录的首引用（顶层 source_record_id）不变。
    for item in items:
        if not isinstance(item, Mapping):
            continue
        add(item.get("source_record_id"))
        add(item.get("occurrence_id"))
        extra = item.get("evidence_refs")
        if isinstance(extra, Sequence) and not isinstance(extra, (str, bytes)):
            for value in extra:
                if not isinstance(value, Mapping):
                    add(value)
        elif extra is not None:
            add(extra)
        for side in ("left", "right"):
            segment = item.get(side)
            if isinstance(segment, Mapping):
                add(segment.get("source_record_id"))
                add(segment.get("occurrence_id"))

    # 再补充 CAD/geometry 引用及嵌套引用；去重保持上述兼容顺序。
    for item in items:
        if not isinstance(item, Mapping):
            continue
        collect(item)
    return refs


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _door_mark_in_seat(
    point: Sequence[float],
    opening: Mapping[str, Any],
    *,
    relaxed: bool = False,
) -> bool:
    """一门座位：本扇或同 INSERT 对扇的规定注写位。不把两扇合成大盒子。"""

    if _door_in_either_hand(point, opening, relaxed=relaxed):
        return True
    paired = opening.get("paired_opening")
    return isinstance(paired, Mapping) and _door_in_either_hand(
        point, paired, relaxed=relaxed
    )


def _door_in_either_hand(
    point: Sequence[float],
    opening: Mapping[str, Any],
    *,
    relaxed: bool,
) -> bool:
    swapped = {
        **dict(opening),
        "leaf_end": opening.get("swing_end") or opening.get("open_end"),
        "swing_end": opening.get("leaf_end") or opening.get("closed_end"),
    }
    swapped.pop("paired_opening", None)
    return _door_in_frame(point, opening, relaxed=relaxed) or _door_in_frame(
        point, swapped, relaxed=relaxed
    )


def _door_in_frame(
    point: Sequence[float],
    opening: Mapping[str, Any],
    *,
    relaxed: bool = False,
) -> bool:
    frame = _opening_frame(opening, kind="door")
    if frame is None:
        return False
    origin, along, normal, width = frame
    point_xy = (float(point[0]), float(point[1]))
    if width >= WIDE_LEAF_FOR_END_SEAT:
        leaf = _xy(opening, "leaf_end", "closed_end")
        swing = _xy(opening, "swing_end", "open_end")
        if leaf is not None and _dist(point_xy, leaf) <= SEAT_OUTBOARD_MAX:
            return True
        if swing is not None and _dist(point_xy, swing) <= SEAT_OUTBOARD_MAX:
            return True
    hinge_ratio = DOOR_HINGE_DIST_RATIO
    hinge_span = min(width, 2000.0)
    if _dist(point_xy, origin) > hinge_ratio * hinge_span + 50.0:
        return False
    u, v = _to_uv(point, origin, along, normal)
    pad = max(DOOR_ALONG_PAD_MIN, DOOR_ALONG_PAD_RATIO * width)
    outboard_min = DOOR_OUTBOARD_MIN if relaxed else SEAT_OUTBOARD_MIN
    outboard = min(
        SEAT_OUTBOARD_MAX,
        max(outboard_min, SEAT_OUTBOARD_RATIO * width),
    )
    return -pad <= u <= width + pad and -outboard <= v <= outboard


def _is_quarter_arc(opening: Mapping[str, Any]) -> bool:
    hinge = _xy(opening, "hinge")
    leaf = _xy(opening, "leaf_end", "closed_end")
    swing = _xy(opening, "swing_end", "open_end")
    if hinge is None or leaf is None or swing is None:
        return False
    radius_leaf = _dist(hinge, leaf)
    radius_swing = _dist(hinge, swing)
    if radius_leaf < MIN_ARC_RADIUS or radius_swing < MIN_ARC_RADIUS:
        return False
    if abs(radius_leaf - radius_swing) > 0.12 * max(radius_leaf, radius_swing):
        return False
    angle = _angle_deg(_sub(leaf, hinge), _sub(swing, hinge))
    return QUARTER_ARC_DEG[0] <= angle <= QUARTER_ARC_DEG[1]


def _is_window_leaf(opening: Mapping[str, Any]) -> bool:
    start = _xy(opening, "start")
    end = _xy(opening, "end")
    if start is None or end is None:
        return False
    length = _dist(start, end)
    if length < MIN_WINDOW_LENGTH or length > MAX_WINDOW_LENGTH:
        return False
    thickness = opening.get("wall_thickness")
    try:
        band = float(thickness)
    except (TypeError, ValueError):
        return False
    return MIN_WALL_THICKNESS <= band <= MAX_WALL_THICKNESS


def _opening_frame(
    opening: Mapping[str, Any],
    *,
    kind: str,
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], float] | None:
    if kind == "door":
        hinge = _xy(opening, "hinge")
        leaf = _xy(opening, "leaf_end", "closed_end")
        swing = _xy(opening, "swing_end", "open_end")
        if hinge is None or leaf is None or swing is None:
            return None
        along = _unit(_sub(leaf, hinge))
        normal = _unit(_sub(swing, hinge))
        if along is None or normal is None:
            return None
        return hinge, along, normal, _dist(hinge, leaf)

    start = _xy(opening, "start")
    end = _xy(opening, "end")
    if start is None or end is None:
        return None
    along = _unit(_sub(end, start))
    if along is None:
        return None
    return start, along, (-along[1], along[0]), _dist(start, end)


def _xy(item: Mapping[str, Any] | None, *keys: str) -> tuple[float, float] | None:
    if not isinstance(item, Mapping):
        return None
    for key in keys:
        value = item.get(key)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) >= 2:
            return float(value[0]), float(value[1])
    return None


def _to_uv(
    point: Sequence[float],
    origin: tuple[float, float],
    along: tuple[float, float],
    normal: tuple[float, float],
) -> tuple[float, float]:
    dx = float(point[0]) - origin[0]
    dy = float(point[1]) - origin[1]
    return dx * along[0] + dy * along[1], dx * normal[0] + dy * normal[1]


def _sub(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    return a[0] - b[0], a[1] - b[1]


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _unit(vector: tuple[float, float]) -> tuple[float, float] | None:
    length = math.hypot(vector[0], vector[1])
    if length <= 1e-9:
        return None
    return vector[0] / length, vector[1] / length


def _nearly_parallel(
    a0: tuple[float, float],
    a1: tuple[float, float],
    b0: tuple[float, float],
    b1: tuple[float, float],
) -> bool:
    ua = _unit(_sub(a1, a0))
    ub = _unit(_sub(b1, b0))
    if ua is None or ub is None:
        return False
    return abs(abs(ua[0] * ub[0] + ua[1] * ub[1]) - 1.0) <= 0.02


def _point_to_segment(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    axis = _unit(_sub(end, start))
    if axis is None:
        return _dist(point, start)
    span = _dist(start, end)
    t = (point[0] - start[0]) * axis[0] + (point[1] - start[1]) * axis[1]
    t = min(max(t, 0.0), span)
    closest = (start[0] + axis[0] * t, start[1] + axis[1] * t)
    return _dist(point, closest)


def _angle_deg(a: tuple[float, float], b: tuple[float, float]) -> float:
    denom = math.hypot(*a) * math.hypot(*b)
    if denom <= 1e-9:
        return 0.0
    cosine = max(-1.0, min(1.0, (a[0] * b[0] + a[1] * b[1]) / denom))
    return math.degrees(math.acos(cosine))


def _fire_token(item: Mapping[str, Any]) -> dict[str, Any] | None:
    role = _fire_role(str(item.get("value") or "").strip())
    if role is None:
        return None
    center = _xy(item, "center_local", "center")
    if center is None:
        return None
    return {"role": role, "center": center, "item": item}


def _fire_role(value: str) -> str | None:
    if _FIRE_HEAD_RE.match(value):
        return "head"
    if value in _FIRE_GRADES:
        return "grade"
    if _FIRE_SIZE_RE.match(value):
        return "size"
    return None


def _fire_triplets(
    group: Sequence[dict[str, Any]],
    used: set[int],
) -> list[list[dict[str, Any]]]:
    available = [token for token in group if id(token["item"]) not in used]
    if len(available) < 3:
        return []
    xs = [token["center"][0] for token in available]
    ys = [token["center"][1] for token in available]
    vertical = max(xs) - min(xs) < max(ys) - min(ys)
    ordered = sorted(
        available,
        key=lambda token: token["center"][1] if vertical else token["center"][0],
    )
    found: list[list[dict[str, Any]]] = []
    index = 0
    while index <= len(ordered) - 3:
        window = ordered[index : index + 3]
        roles = {token["role"] for token in window}
        if roles == {"head", "grade", "size"}:
            found.append(list(window))
            for token in window:
                used.add(id(token["item"]))
            index += 3
            continue
        index += 1
    return found


def _fire_groups_by_host(
    tokens: Sequence[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for token in tokens:
        item = token["item"]
        host = _tight_host_key(item)
        if host is None:
            continue
        buckets.setdefault(host, []).append(token)
    return [group for group in buckets.values() if len(group) >= 3]


def _tight_host_key(item: Mapping[str, Any]) -> str | None:
    """共宿主 / 共 ATTRIB 属主。整页 xref / 楼层块太粗，不算一组。"""

    host = str(item.get("host_occurrence") or "").strip()
    host_dxf = str(item.get("host_dxf") or "").upper()
    host_texts = item.get("host_text_count")
    if host and host_dxf == "INSERT" and isinstance(host_texts, int) and host_texts <= 12:
        return f"host:{host}"
    owner = str(item.get("owner_ref") or "").strip()
    owner_dxf = str(item.get("owner_dxf") or "").upper()
    occurrence = str(item.get("occurrence_id") or "").strip()
    parent_occurrence = occurrence.rsplit("/", 1)[0] if "/" in occurrence else ""
    if owner and owner_dxf == "INSERT" and parent_occurrence:
        # owner_ref 是块定义，只有与物理父 occurrence 组合才能做宿主。
        return f"owner-instance:{owner}:{parent_occurrence}"
    return None


def _fire_groups_by_leader(
    tokens: Sequence[dict[str, Any]],
    leaders: Sequence[Mapping[str, Any]],
) -> list[list[dict[str, Any]]]:
    by_text = build_leader_text_index(leaders)
    buckets: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for token in tokens:
        hits = leaders_for_text(token["item"], by_text)
        if len(hits) != 1:
            continue
        end = hits[0].get("object_end")
        if not isinstance(end, (list, tuple)) or len(end) < 2:
            continue
        snapped = (int(round(float(end[0]) / 20.0)), int(round(float(end[1]) / 20.0)))
        buckets.setdefault(snapped, []).append(token)
    return [group for group in buckets.values() if len(group) >= 3]


def _fire_groups_by_writing_line(
    tokens: Sequence[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    """同一注写行上相邻的 FM + 等级 + 尺寸。不是页内就近。"""

    if len(tokens) < 3:
        return []
    remaining = list(tokens)
    groups: list[list[dict[str, Any]]] = []
    while remaining:
        seed = remaining.pop(0)
        line = [seed]
        changed = True
        while changed:
            changed = False
            leftover: list[dict[str, Any]] = []
            for token in remaining:
                if any(_on_writing_line(token, other) for other in line):
                    line.append(token)
                    changed = True
                else:
                    leftover.append(token)
            remaining = leftover
        for chunk in _split_writing_line(line):
            if len(chunk) >= 3:
                groups.append(chunk)
    return groups


def _on_writing_line(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    left_host = _tight_host_key(left["item"])
    right_host = _tight_host_key(right["item"])
    if left_host is not None and right_host is not None and left_host != right_host:
        return False
    a = left["center"]
    b = right["center"]
    dx = abs(a[0] - b[0])
    dy = abs(a[1] - b[1])
    if dx > _FIRE_LINE_TOL and dy > _FIRE_LINE_TOL:
        return False
    return _bbox_gap(left["item"], right["item"]) <= _FIRE_GAP_MAX


def _split_writing_line(
    tokens: Sequence[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    if len(tokens) <= 1:
        return [list(tokens)]
    xs = [token["center"][0] for token in tokens]
    ys = [token["center"][1] for token in tokens]
    vertical = max(xs) - min(xs) < max(ys) - min(ys)
    ordered = sorted(
        tokens,
        key=lambda token: token["center"][1] if vertical else token["center"][0],
    )
    chunks: list[list[dict[str, Any]]] = []
    current = [ordered[0]]
    for token in ordered[1:]:
        if _bbox_gap(current[-1]["item"], token["item"]) <= _FIRE_GAP_MAX:
            current.append(token)
        else:
            chunks.append(current)
            current = [token]
    chunks.append(current)
    return chunks


def _bbox_gap(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    a = left.get("bbox")
    b = right.get("bbox")
    if (
        isinstance(a, Sequence)
        and isinstance(b, Sequence)
        and not isinstance(a, (str, bytes))
        and not isinstance(b, (str, bytes))
        and len(a) >= 4
        and len(b) >= 4
    ):
        gap_x = max(0.0, max(float(a[0]), float(b[0])) - min(float(a[2]), float(b[2])))
        gap_y = max(0.0, max(float(a[1]), float(b[1])) - min(float(a[3]), float(b[3])))
        if gap_x == 0.0 or gap_y == 0.0:
            return 0.0
        return min(gap_x, gap_y)
    ca = _xy(left, "center_local", "center")
    cb = _xy(right, "center_local", "center")
    if ca is None or cb is None:
        return 1e9
    return _dist(ca, cb)


def _composed_fire_value(group: Sequence[dict[str, Any]]) -> str | None:
    head = next((token for token in group if token["role"] == "head"), None)
    grade = next((token for token in group if token["role"] == "grade"), None)
    size = next((token for token in group if token["role"] == "size"), None)
    if head is None or grade is None or size is None:
        return None
    prefix = str(head["item"].get("value") or "").strip().upper()
    digits = str(size["item"].get("value") or "").strip()
    if not prefix or not digits:
        return None
    return f"{prefix}{digits}"


def _composed_fire_item(
    group: Sequence[dict[str, Any]],
    mark: str,
    leader_index: LeaderTextIndex,
) -> dict[str, Any] | None:
    items = [token["item"] for token in group]
    refs = _evidence_from(*items)
    if not refs:
        return None
    xs = [token["center"][0] for token in group]
    ys = [token["center"][1] for token in group]
    center = ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)
    boxes = [
        item.get("bbox")
        for item in items
        if isinstance(item.get("bbox"), Sequence) and len(item.get("bbox") or ()) >= 4
    ]
    bbox = None
    if boxes:
        bbox = (
            min(float(box[0]) for box in boxes),
            min(float(box[1]) for box in boxes),
            max(float(box[2]) for box in boxes),
            max(float(box[3]) for box in boxes),
        )
        center = ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)
    ends: list[tuple[float, float]] = []
    for item in items:
        hits = leaders_for_text(item, leader_index)
        if len(hits) != 1:
            continue
        end = hits[0].get("object_end")
        if isinstance(end, (list, tuple)) and len(end) >= 2:
            ends.append((float(end[0]), float(end[1])))
    unique_ends = {(round(end[0], 1), round(end[1], 1)) for end in ends}
    object_end = ends[0] if len(unique_ends) == 1 else None
    return {
        "value": mark,
        "center": center,
        "center_local": center,
        "bbox": bbox,
        "object_end": object_end,
        "source_record_id": refs[0],
        "occurrence_id": items[0].get("occurrence_id"),
        "evidence_refs": refs,
        "composed": True,
    }


def _mark_source(record: Mapping[str, Any]) -> str:
    identity = record.get("identity")
    if isinstance(identity, Mapping):
        source = str(identity.get("source_record_id") or "").strip()
        if source:
            return source
    return str(record.get("source_record_id") or "").strip()


def _mark_occurrence(record: Mapping[str, Any]) -> str:
    identity = record.get("identity")
    if isinstance(identity, Mapping):
        occ = str(identity.get("occurrence_id") or "").strip()
        if occ:
            return occ
    return str(record.get("occurrence_id") or "").strip()


def _has_object_end(item: Mapping[str, Any] | None) -> bool:
    if not isinstance(item, Mapping):
        return False
    value = item.get("object_end")
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and len(value) >= 2
    )


def _kind_owns_deferred(kind: str, value: Any) -> bool:
    hint = class_hint(value)
    if kind == "window":
        return hint == "window"
    return hint != "window"


def _edge_drawing(record: Mapping[str, Any]) -> str:
    raw = record.get("drawing_number")
    if raw:
        return str(raw).strip().upper()
    return ""


def _edge_drawings(drawing: str) -> list[str]:
    token = str(drawing or "").strip().upper()
    return [token] if token else []


def _edge_endpoint(role: str, **keys: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"role": role}
    for key in (
        "source_record_id",
        "occurrence_id",
        "candidate_group_id",
        "drawing_number",
    ):
        value = keys.get(key)
        if isinstance(value, str) and value.strip():
            payload[key] = value.strip()
    return payload


def _edge_refs(values: Sequence[Any]) -> list[str]:
    found: list[str] = []
    for item in values:
        text = str(item or "").strip()
        if text.startswith(("source-record:", "occurrence:", "candidate-group:")):
            if text not in found:
                found.append(text)
    return found


def _native_mark_to_member_edge(
    *,
    revision: str,
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    basis: str,
    status: str,
    producer: str,
    drawing_numbers: Sequence[str],
    evidence_refs: Sequence[str],
    schema_id: str,
    schema_version: str,
    validate: Any,
    mark: str = "",
    deferred_reason: str = "",
) -> dict[str, Any]:
    digest = hashlib.sha256(
        "|".join(
            (
                "mark_to_member",
                str(left.get("source_record_id") or ""),
                str(left.get("occurrence_id") or ""),
                str(right.get("candidate_group_id") or ""),
                str(right.get("drawing_number") or ""),
                status,
                deferred_reason,
                mark,
            )
        ).encode("utf-8")
    ).hexdigest()[:12]
    payload: dict[str, Any] = {
        "schema_id": schema_id,
        "schema_version": schema_version,
        "edge_id": f"assembly-edge:{revision}:mark_to_member:{digest}",
        "edge_type": "mark_to_member",
        "left": dict(left),
        "right": dict(right),
        "basis": basis,
        "status": status,
        "producer": producer,
        "drawing_numbers": list(drawing_numbers),
        "evidence_refs": list(evidence_refs),
    }
    if mark:
        payload["mark"] = mark
    if status == "deferred":
        payload["deferred_reason"] = deferred_reason or AWAITING_OPENING_SYMBOL
    validate(payload)
    return payload


def _page_revision(pages: Sequence[Mapping[str, Any]], root: Path) -> str:
    for page in pages:
        for record in page.get("candidates") or ():
            if not isinstance(record, Mapping):
                continue
            parts = str(record.get("candidate_group_id") or "").split(":")
            if len(parts) >= 2 and parts[1]:
                return parts[1]
    path = root / "presenter-view" / "manifest.json"
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        rev = str(payload.get("revision_key") or "")
        if re.fullmatch(r"[0-9a-f]+", rev):
            return rev
    return "unknown"


def _read_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                rows.append(item)
    return rows


def _patch_extractor_consumes(path: Path) -> None:
    if not path.is_file():
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(payload, dict):
        return
    payload["consumes_edge_types"] = ["mark_to_member"]
    payload["consumes_status_literals"] = list(CONSUMED_BINDING_STATUSES)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[Any]:
    """Compatibility wrapper over the shared deterministic door preview adapter."""

    from cdm_ir.disciplines.architecture.extractors.preview import door_preview_geometry

    return door_preview_geometry(observation, sheet=sheet)
