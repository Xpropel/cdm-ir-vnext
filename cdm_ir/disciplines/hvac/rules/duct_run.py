"""风管段身份规则（制图约定，不是某张图的配方）。

一条风管段成立，当且仅当同时满足：

1. 有系统/设备编号。尺寸（400×200）和标高（底 3.000）不是编号。
2. 几何是单线管段，或一对平行双线管段。
3. 编号钉在管段上，或指示路径的对象端落到管段。只用对象端。
4. 没有编号就不是风管设备。空管、图框、同尺寸邻段都不继承编号。

虚线只是画法证据（回风、下层、被挡都可能），不是身份。
图层名（含 DUCT / 风管）和颜色是编码，不写进规则。

禁止：就近文字、就近对象回退、按图层名认风管、为 K/PY/回风另写函数。
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.common import KIND_DASHED, line_kind

RULE_ID = "duct_run"

#: 双线管段净宽（mm）。只判断「是不是一对管壁」，不认某院管径表。
MIN_DUCT_WIDTH = 80.0
MAX_DUCT_WIDTH = 2500.0
#: 短于此时不构成管段（标注短横、图例样品）。
MIN_RUN_LENGTH = 400.0
#: 编号落到管段中线/双线带内的法向带宽（mm）。
ON_RUN_BAND = 400.0
#: 指示路径字端须贴编号。
TEXT_END_TOL = 600.0
#: 对象端落到管段的容差。
OBJECT_END_TOL = 400.0
#: 平行判定：单位方向点积绝对值须接近 1。
PARALLEL_DOT = 0.98
#: 双线配对空间分桶。只限制比较范围，不改管宽门槛。
_PAIR_CELL = 3000.0

_SIZE_RE = re.compile(
    r"^\d+(?:\.\d+)?\s*[x×X*]\s*\d+(?:\.\d+)?(?:\s*[x×X*]\s*\d+(?:\.\d+)?)?$"
)
_ELEV_RE = re.compile(
    r"^(?:底|中|顶|标高)\s*[=＝:]?\s*[-−]?\d+(?:\.\d+)?$"
    r"|^(?:h|H)\s*[=＝:]\s*[-−]?\d+(?:\.\d+)?$"
)
_UNIT_RE = re.compile(r"^\d+(?:\.\d+)?(?:kW|kVA|mm|m3/h|Pa|V|m|m2|m²)$", re.I)
_SYSTEM_MARK_RE = re.compile(
    r"^(?=[A-Za-z0-9-]*\d)[A-Za-z]{1,8}(?:-?[A-Za-z0-9]+){0,4}$"
    r"|^\d+[A-Za-z]{1,6}[A-Za-z0-9-]*$"
)
#: 建施门窗/洞口型号不是风管系统号。
_OPENING_TYPE = re.compile(
    r"^(?:GFM|FJM|MLC|BYC|GC|FM|MC|LC|M|C)\s*-?\s*\d+[A-Za-z]?$",
    re.I,
)
_SHEET_NO = re.compile(r"^[A-Z]\d{2}$")
_ATLAS_NO = re.compile(r"^\d{2}[A-Z]\d{3}$")


@dataclass(frozen=True)
class DuctRun:
    """规则命中的一段风管：编号 + 单线或双线几何。"""

    mark: str
    mark_item: Mapping[str, Any]
    geometry: str
    start: tuple[float, float]
    end: tuple[float, float]
    width: float | None
    stroke: str
    basis: str = RULE_ID
    handles: tuple[str, ...] = ()

    def as_record(self) -> dict[str, Any]:
        refs = [
            ref
            for ref in (
                self.mark_item.get("source_record_id"),
                self.mark_item.get("handle"),
                self.mark_item.get("occurrence_id"),
                *self.handles,
            )
            if ref
        ]
        return {
            "rule_id": self.basis,
            "kind": "duct_run",
            "mark": self.mark,
            "geometry": self.geometry,
            "start": self.start,
            "end": self.end,
            "center": (
                (self.start[0] + self.end[0]) / 2.0,
                (self.start[1] + self.end[1]) / 2.0,
            ),
            "width": self.width,
            "stroke": self.stroke,
            "basis": self.basis,
            "handle": self.mark_item.get("handle"),
            "source_record_id": self.mark_item.get("source_record_id"),
            "occurrence_id": self.mark_item.get("occurrence_id"),
            "handles": list(self.handles),
            "evidence_refs": list(dict.fromkeys(refs)),
        }


@dataclass(frozen=True)
class _Seg:
    start: tuple[float, float]
    end: tuple[float, float]
    stroke: str
    handle: str = ""
    source_record_id: str = ""
    occurrence_id: str = ""


@dataclass(frozen=True)
class _Run:
    geometry: str
    start: tuple[float, float]
    end: tuple[float, float]
    width: float | None
    stroke: str
    handle: str = ""
    source_record_id: str = ""
    occurrence_id: str = ""
    handles: tuple[str, ...] = ()


#: 小截面单线风管：注写宽/高不超过此世界毫米才允许钉唯一单链。
SINGLE_LINE_SECTION_MAX_WORLD = 500.0


def is_section_mark(text: str) -> bool:
    """矩形风管截面 宽×高。尺寸对是截面身份，须再钉到唯一双线管段。"""

    compact = re.sub(r"\s+", "", str(text or ""))
    return _SIZE_RE.match(compact) is not None


def is_identity_mark(text: str) -> bool:
    """系统/设备编号。尺寸、标高、说明句、轴号单字都不是身份。"""

    raw = str(text or "").strip()
    if not raw or len(raw) > 24:
        return False
    if any(token in raw for token in ("。", "；", "规定", "留洞", "注：", "注:")):
        return False
    compact = re.sub(r"\s+", "", raw)
    if _SIZE_RE.match(compact) or _ELEV_RE.match(compact) or _UNIT_RE.match(compact):
        return False
    if "mm" in compact.lower():
        return False
    if _OPENING_TYPE.match(compact) or _SHEET_NO.match(compact) or _ATLAS_NO.match(compact):
        return False
    if "-" not in compact and len(compact) < 6:
        return False
    return _SYSTEM_MARK_RE.match(compact) is not None


def identify_duct_runs(
    marks: Sequence[Mapping[str, Any]],
    segments: Sequence[Any],
    *,
    leaders: Sequence[Mapping[str, Any]] = (),
) -> list[DuctRun]:
    """执行风管身份规则。无号、未绑定、不是单/双线管段的，都不成立。"""

    runs = collect_runs(segments)
    if not runs:
        return []

    found: list[DuctRun] = []
    used_runs: set[int] = set()
    for item in marks:
        mark = str(item.get("value") or item.get("text") or item.get("mark") or "").strip()
        section = is_section_mark(mark)
        if not is_identity_mark(mark) and not section:
            continue
        point = _mark_point(item)
        if point is None:
            continue
        run_index = bind_mark_to_run(point, runs, leaders)
        if section:
            fitted = (
                run_index is not None
                and run_index not in used_runs
                and _section_fits_run(mark, runs[run_index])
            )
            if not fitted:
                run_index = _unique_parallel_section_host(item, mark, point, runs)
            if run_index is None or run_index in used_runs:
                continue
        elif run_index is None or run_index in used_runs:
            continue
        run = runs[run_index]
        used_runs.add(run_index)
        mark_item = dict(item)
        if run.source_record_id and not mark_item.get("source_record_id"):
            mark_item["source_record_id"] = run.source_record_id
        if run.handle and not mark_item.get("handle"):
            mark_item["handle"] = run.handle
        if run.occurrence_id and not mark_item.get("occurrence_id"):
            mark_item["occurrence_id"] = run.occurrence_id
        found.append(
            DuctRun(
                mark=mark,
                mark_item=mark_item,
                geometry=run.geometry,
                start=run.start,
                end=run.end,
                width=run.width,
                stroke=run.stroke,
                handles=run.handles or ((run.handle,) if run.handle else ()),
            )
        )
    found.sort(key=lambda item: (item.start[1], item.start[0], item.mark))
    return found


def _section_fits_run(mark: str, run: _Run) -> bool:
    """截面尺寸只钉双线，且实测净宽须对上注写宽或高。"""

    if run.geometry != "double" or run.width is None:
        return False
    pair = _section_pair(mark)
    if pair is None:
        return False
    measured = float(run.width)
    return any(
        abs(measured - float(value)) <= max(0.2 * float(value), 20.0)
        for value in pair
    )


def _section_pair(mark: str) -> tuple[float, float] | None:
    numbers = re.findall(r"\d+(?:\.\d+)?", re.sub(r"\s+", "", str(mark or "")))
    if len(numbers) < 2:
        return None
    return (float(numbers[0]), float(numbers[1]))


def _unique_parallel_section_host(
    item: Mapping[str, Any],
    mark: str,
    point: tuple[float, float],
    runs: Sequence[_Run],
) -> int | None:
    """截面号沿管平行注写：带内 + 长轴同向 + 唯一链。禁止就近。"""

    pair = _section_pair(mark)
    if pair is None:
        return None
    mark_axis = text_axis(item.get("bbox"))
    hits: list[int] = []
    for index, run in enumerate(runs):
        run_axis = _run_axis(run)
        if mark_axis is not None and run_axis is not None and mark_axis != run_axis:
            continue
        if run.geometry == "double":
            if not _section_fits_run(mark, run) or not mark_sits_on_run(point, run):
                continue
        else:
            if max(pair) > SINGLE_LINE_SECTION_MAX_WORLD:
                continue
            if not _point_hits_run(point, run, band=min(ON_RUN_BAND, 160.0)):
                continue
        hits.append(index)
    if len(hits) == 1:
        return hits[0]
    return None


def _run_axis(run: _Run) -> str | None:
    dx = abs(run.end[0] - run.start[0])
    dy = abs(run.end[1] - run.start[1])
    if dx >= dy * 2.0:
        return "H"
    if dy >= dx * 2.0:
        return "V"
    return None


def enrich_duct_run_record(
    record: Mapping[str, Any],
    run: Mapping[str, Any] | DuctRun,
    *,
    peer_runs: Sequence[Any] = (),
    fragments: Sequence[Any] = (),
    leaders: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """已认定风管：碎段与唯一对象端指示路径进 evidence。"""

    out = dict(record)
    refs = [str(ref) for ref in (out.get("evidence_refs") or ()) if ref]
    host = _run_as_geom(run)
    peers = [_run_as_geom(item) for item in peer_runs] or [host]
    for fragment in fragments:
        path = _path_geom(fragment)
        if path is None or not _unique_path_on_run(path, host, peers):
            continue
        refs.extend(_geom_refs(path))
    for leader in leaders:
        object_end = _as_point(leader.get("object_end") or leader.get("end"))
        if object_end is None or not _unique_point_on_run(object_end, host, peers):
            continue
        refs.extend(_geom_refs(leader))
    out["evidence_refs"] = list(dict.fromkeys(refs))
    return out


def _run_as_geom(run: Any) -> dict[str, Any]:
    if isinstance(run, DuctRun):
        handle = run.handles[0] if run.handles else ""
        return {"start": run.start, "end": run.end, "handle": handle, "id": handle}
    if isinstance(run, _Run):
        handle = run.handles[0] if run.handles else run.handle
        return {"start": run.start, "end": run.end, "handle": handle, "id": handle}
    handles = list(run.get("handles") or ())
    handle = str(handles[0] if handles else run.get("handle") or run.get("id") or "")
    return {
        "start": run.get("start"),
        "end": run.get("end"),
        "handle": handle,
        "id": handle,
    }


def _path_geom(item: Any) -> dict[str, Any] | None:
    if isinstance(item, Mapping):
        start = _as_point(item.get("start"))
        end = _as_point(item.get("end"))
        if start is None or end is None:
            return None
        return {
            "start": start,
            "end": end,
            "handle": item.get("handle") or item.get("id"),
            "source_record_id": item.get("source_record_id"),
        }
    start = _as_point(getattr(item, "start", None))
    end = _as_point(getattr(item, "end", None))
    if start is None or end is None:
        return None
    return {
        "start": start,
        "end": end,
        "handle": getattr(item, "handle", ""),
        "source_record_id": getattr(item, "source_record_id", ""),
    }


def _geom_refs(item: Mapping[str, Any]) -> list[str]:
    return [
        str(ref)
        for ref in (item.get("source_record_id"), item.get("handle"), item.get("id"))
        if ref
    ]


def _unique_path_on_run(
    path: Mapping[str, Any],
    host: Mapping[str, Any],
    peers: Sequence[Mapping[str, Any]],
) -> bool:
    start = _as_point(path.get("start"))
    end = _as_point(path.get("end"))
    if start is None or end is None:
        return False
    if not (_point_on_run_geom(start, host) and _point_on_run_geom(end, host)):
        return False
    hits = [
        peer
        for peer in peers
        if _point_on_run_geom(start, peer) and _point_on_run_geom(end, peer)
    ]
    if len(hits) != 1:
        return False
    return hits[0] is host or hits[0].get("handle") == host.get("handle")


def _unique_point_on_run(
    point: tuple[float, float],
    host: Mapping[str, Any],
    peers: Sequence[Mapping[str, Any]],
) -> bool:
    hits = [peer for peer in peers if _point_on_run_geom(point, peer)]
    return len(hits) == 1 and (
        hits[0] is host or hits[0].get("handle") == host.get("handle")
    )


def _point_on_run_geom(point: tuple[float, float], run: Mapping[str, Any]) -> bool:
    start = _as_point(run.get("start"))
    end = _as_point(run.get("end"))
    if start is None or end is None:
        return False
    return _point_to_segment(point, start, end) <= OBJECT_END_TOL and _projects_on_span(
        point, start, end
    )


def collect_runs(segments: Sequence[Any]) -> list[_Run]:
    """先配双线，剩下的够长单线各自成段。不看图层名。"""

    segs = [_as_seg(item) for item in segments]
    segs = [item for item in segs if item is not None and _length(item) >= MIN_RUN_LENGTH]
    doubles, leftovers = _pair_double_lines(segs)
    singles = [
        _Run(
            geometry="single",
            start=item.start,
            end=item.end,
            width=None,
            stroke=item.stroke,
            handle=item.handle,
            source_record_id=item.source_record_id,
            occurrence_id=item.occurrence_id,
            handles=(item.handle,) if item.handle else (),
        )
        for item in leftovers
    ]
    return [*doubles, *singles]


def bind_mark_to_run(
    point: tuple[float, float],
    runs: Sequence[_Run],
    leaders: Sequence[Mapping[str, Any]],
) -> int | None:
    """先看字是否落在管段上；否则只用指示路径对象端。禁止就近回退。"""

    on_run = [index for index, run in enumerate(runs) if mark_sits_on_run(point, run)]
    if len(on_run) == 1:
        return on_run[0]
    if len(on_run) > 1:
        return None

    hit: list[int] = []
    for leader in leaders:
        object_end = _leader_object_end(leader, point)
        if object_end is None:
            continue
        matched = [
            index
            for index, run in enumerate(runs)
            if _point_hits_run(object_end, run, band=OBJECT_END_TOL)
        ]
        if len(matched) == 1:
            hit.append(matched[0])
    unique = list(dict.fromkeys(hit))
    if len(unique) == 1:
        return unique[0]
    return None


def mark_sits_on_run(point: tuple[float, float], run: _Run) -> bool:
    band = ON_RUN_BAND
    if run.geometry == "double" and run.width is not None:
        band = max(band, float(run.width) * 0.5 + 20.0)
    return _point_hits_run(point, run, band=band)


def _pair_double_lines(segs: Sequence[_Seg]) -> tuple[list[_Run], list[_Seg]]:
    buckets: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    for index, item in enumerate(segs):
        angle_bin = _angle_bin(item.start, item.end)
        cx = int(((item.start[0] + item.end[0]) / 2.0) // _PAIR_CELL)
        cy = int(((item.start[1] + item.end[1]) / 2.0) // _PAIR_CELL)
        buckets[(angle_bin, cx, cy)].append(index)

    used: set[int] = set()
    doubles: list[_Run] = []
    seen: set[tuple[int, int]] = set()
    for (angle_bin, cx, cy), _indexes in buckets.items():
        neighbor: list[int] = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for extra in (0, 1, -1):
                    neighbor.extend(buckets.get((angle_bin + extra, cx + dx, cy + dy), ()))
        unique = list(dict.fromkeys(neighbor))
        for i, left_i in enumerate(unique):
            if left_i in used:
                continue
            left = segs[left_i]
            best: tuple[float, _Run, int] | None = None
            for right_i in unique[i + 1 :]:
                if right_i in used:
                    continue
                key = (min(left_i, right_i), max(left_i, right_i))
                if key in seen:
                    continue
                seen.add(key)
                paired = _as_double(left, segs[right_i])
                if paired is None:
                    continue
                overlap = _length_of(paired.start, paired.end)
                if best is None or overlap > best[0]:
                    best = (overlap, paired, right_i)
            if best is None:
                continue
            doubles.append(best[1])
            used.add(left_i)
            used.add(best[2])
    leftovers = [item for index, item in enumerate(segs) if index not in used]
    return doubles, leftovers


def _angle_bin(start: tuple[float, float], end: tuple[float, float]) -> int:
    angle = math.atan2(end[1] - start[1], end[0] - start[0]) % math.pi
    if angle > math.pi / 2.0:
        angle -= math.pi
    return int(round(angle / (5.0 * math.pi / 180.0)))


def _as_double(left: _Seg, right: _Seg) -> _Run | None:
    u_left = _unit(left.start, left.end)
    u_right = _unit(right.start, right.end)
    if u_left is None or u_right is None:
        return None
    if abs(abs(_dot(u_left, u_right)) - 1.0) > (1.0 - PARALLEL_DOT):
        return None
    width = _line_distance(left.start, u_left, right.start)
    if width < MIN_DUCT_WIDTH or width > MAX_DUCT_WIDTH:
        return None
    axis = u_left
    a0 = _project(left.start, axis)
    a1 = _project(left.end, axis)
    b0 = _project(right.start, axis)
    b1 = _project(right.end, axis)
    low = max(min(a0, a1), min(b0, b1))
    high = min(max(a0, a1), max(b0, b1))
    if high - low < MIN_RUN_LENGTH:
        return None
    origin = left.start
    mid = (
        (left.start[0] + right.start[0]) * 0.5,
        (left.start[1] + right.start[1]) * 0.5,
    )
    # 中线沿 left 方向，位置取两线中点在法向上的投影。
    normal = (-axis[1], axis[0])
    offset = _dot((mid[0] - origin[0], mid[1] - origin[1]), normal)
    start = (
        origin[0] + axis[0] * low + normal[0] * offset,
        origin[1] + axis[1] * low + normal[1] * offset,
    )
    end = (
        origin[0] + axis[0] * high + normal[0] * offset,
        origin[1] + axis[1] * high + normal[1] * offset,
    )
    stroke = left.stroke if left.stroke == right.stroke else "mixed"
    handles = tuple(
        handle for handle in (left.handle, right.handle) if handle
    )
    return _Run(
        geometry="double",
        start=start,
        end=end,
        width=width,
        stroke=stroke,
        handle=left.handle or right.handle,
        source_record_id=left.source_record_id or right.source_record_id,
        occurrence_id=left.occurrence_id or right.occurrence_id,
        handles=handles,
    )


def _point_hits_run(
    point: tuple[float, float],
    run: _Run,
    *,
    band: float,
) -> bool:
    return _point_to_segment(point, run.start, run.end) <= band and _projects_on_span(
        point, run.start, run.end
    )


def _leader_object_end(
    leader: Mapping[str, Any],
    mark_point: tuple[float, float],
) -> tuple[float, float] | None:
    start = _as_point(leader.get("start") or leader.get("text_end"))
    end = _as_point(leader.get("end") or leader.get("object_end"))
    if start is None or end is None:
        return None
    d_start = _dist(start, mark_point)
    d_end = _dist(end, mark_point)
    if min(d_start, d_end) > TEXT_END_TOL:
        return None
    if d_start <= d_end:
        text_end, object_end = start, end
    else:
        text_end, object_end = end, start
    if _dist(text_end, mark_point) > TEXT_END_TOL:
        return None
    if _dist(object_end, mark_point) <= TEXT_END_TOL:
        return None
    return object_end


def _as_seg(item: Any) -> _Seg | None:
    if isinstance(item, Mapping):
        start = _as_point(item.get("start"))
        end = _as_point(item.get("end"))
        tokens = (
            str(item.get("linetype") or ""),
            str(item.get("layer") or item.get("layer_leaf") or ""),
        )
    else:
        start = _as_point(getattr(item, "start", None))
        end = _as_point(getattr(item, "end", None))
        tokens = (
            str(getattr(item, "linetype", "") or ""),
            str(getattr(item, "layer_leaf", "") or getattr(item, "layer", "") or ""),
        )
    if start is None or end is None:
        return None
    stroke = "dashed" if line_kind(*tokens) == KIND_DASHED else "solid"
    if isinstance(item, Mapping):
        handle = str(item.get("handle") or item.get("id") or "")
        source_record = str(item.get("source_record_id") or "")
        occurrence = str(item.get("occurrence_id") or "")
    else:
        handle = str(getattr(item, "handle", "") or "")
        source_record = str(getattr(item, "source_record_id", "") or "")
        occurrence = str(getattr(item, "occurrence_id", "") or "")
    return _Seg(
        start=start,
        end=end,
        stroke=stroke,
        handle=handle,
        source_record_id=source_record,
        occurrence_id=occurrence,
    )


def _mark_point(item: Mapping[str, Any]) -> tuple[float, float] | None:
    return _as_point(
        item.get("center_local") or item.get("center") or item.get("point")
    )


def _as_point(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    if len(value) < 2:
        return None
    return (float(value[0]), float(value[1]))


def _unit(start: tuple[float, float], end: tuple[float, float]) -> tuple[float, float] | None:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length < 1.0:
        return None
    return (dx / length, dy / length)


def _dot(a: tuple[float, float], b: tuple[float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _length(seg: _Seg) -> float:
    return _dist(seg.start, seg.end)


def _length_of(start: tuple[float, float], end: tuple[float, float]) -> float:
    return _dist(start, end)


def _project(point: tuple[float, float], axis: tuple[float, float]) -> float:
    return _dot(point, axis)


def _line_distance(
    origin: tuple[float, float],
    axis: tuple[float, float],
    point: tuple[float, float],
) -> float:
    return abs((point[0] - origin[0]) * axis[1] - (point[1] - origin[1]) * axis[0])


def _point_to_segment(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    axis = _unit(start, end)
    if axis is None:
        return _dist(point, start)
    span = _dist(start, end)
    t = _dot((point[0] - start[0], point[1] - start[1]), axis)
    t = min(max(t, 0.0), span)
    closest = (start[0] + axis[0] * t, start[1] + axis[1] * t)
    return _dist(point, closest)


def _projects_on_span(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    along_tol: float = 80.0,
) -> bool:
    axis = _unit(start, end)
    if axis is None:
        return False
    span = _dist(start, end)
    t = _dot((point[0] - start[0], point[1] - start[1]), axis)
    return -along_tol <= t <= span + along_tol


# ---------------------------------------------------------------------------
# 线网通道：双线走廊 + 尺寸对身份（几何引擎在 spatial.network_extractor）
# ---------------------------------------------------------------------------

from cdm_ir.spatial.network_extractor import (  # noqa: E402  规则包引几何原语
    NetworkParams,
    band_hits,
    point_polyline_distance,
)

#: 链化 / 双线 / 绑定判据。容差一律纸面毫米，依据注在字段旁。
NETWORK_PARAMS = NetworkParams(
    # _t3 炸线端点噪声 + 约一个粗线宽。（_t3 方言 + 图面语法）
    join_tol_paper_mm=1.0,
    # 风管直段允许小折；超过即弯头断链。（图面语法）
    angle_tol_deg=10.0,
    # 短于 2 纸面毫米的链是炸字笔画 / 符号残线，不是管段。
    # 管件之间的短壁仍能成链。（图面语法，不是某张图的坐标）
    min_chain_paper_mm=2.0,
    # 矩形风管双线净距 = 风管宽/比例：常用 80–3500mm，
    # 1:100 下 0.8–35mm。（GB/T 50114 6.2 双线画法）
    corridor_min_gap_paper_mm=0.8,
    corridor_max_gap_paper_mm=35.0,
    corridor_min_overlap_paper_mm=4.0,
    corridor_min_length_ratio=0.35,
    # 尺寸对 / 系统号沿管注写带宽。（GB/T 50114 6.2.2 注写位置）
    on_chain_band_paper_mm=5.0,
    # 指示路径对象端触到管段：箭头贴对象。（图面语法 + _t3 噪声）
    object_end_band_paper_mm=2.0,
    node_attach_paper_mm=2.5,
)

#: 尺寸对写在风管旁（不压线）时允许的离线带（GB/T 50114 6.2.2：
#: 尺寸注写于风管上方或旁边）。配合实测宽度一致性一起用，单独不成立。
BESIDE_BAND_PAPER_MM = 12.0
#: 压管：注写落在双线净宽内。亚毫米垫是 _t3 炸线噪声，不是旁注带。
ON_DUCT_PAD_PAPER_MM = 0.6
#: 单线画法只收小截面。GB/T 50114 6.2：较大截面用双线；1:100 下
#: 5 纸面毫米 = 500 mm，超过则尺寸对不得绑到单线链（那是走廊的事）。
SINGLE_LINE_MAX_PAPER_MM = 5.0
#: 实测走廊净距与注写宽/高的一致容差：相对 20% 或 0.6 纸面毫米取大。
#: （_t3 炸线让边线有亚毫米漂移；20% 覆盖保温层画法差）
WIDTH_MATCH_RELATIVE = 0.2
WIDTH_MATCH_MIN_PAPER_MM = 0.6

#: 尺寸对分隔符：GB 用 ×，CAD 键盘变体 x/X/*（词表同步收 *）。
_PAIR_VALUE_RE = re.compile(r"^(\d{2,4})\s*[x×X*]\s*(\d{2,4})$")

#: 风管身份注写：尺寸对（宽x高）、圆风管 Ø 直径、系统编号。
#: 设备位号（JVF-AP-10）是设备身份不是管段身份，不绑链。
_CORRIDOR_IDENTITY_KINDS = ("dimension_pair",)
_CHAIN_IDENTITY_KINDS = ("pipe_diameter", "system_mark")


def pair_values(value: str) -> tuple[float, float] | None:
    match = _PAIR_VALUE_RE.match(re.sub(r"\s+", "", str(value or "")))
    if match is None:
        return None
    return float(match.group(1)), float(match.group(2))


def width_matches(measured: float, pair: tuple[float, float], scale: float) -> bool:
    """实测走廊净距须与注写宽或高一致，注写才归这条走廊。"""

    tol_floor = WIDTH_MATCH_MIN_PAPER_MM * scale
    return any(
        abs(measured - candidate) <= max(WIDTH_MATCH_RELATIVE * candidate, tol_floor)
        for candidate in pair
    )


def text_axis(bbox: Sequence[float] | None) -> str | None:
    """注写长轴：横写 H、竖写 V，近方形不表态。"""

    if not isinstance(bbox, Sequence) or len(bbox) < 4:
        return None
    width = float(bbox[2]) - float(bbox[0])
    height = float(bbox[3]) - float(bbox[1])
    if width >= height * 1.2:
        return "H"
    if height >= width * 1.2:
        return "V"
    return None


def _tangent_axis(points: Sequence[Sequence[float]], point: tuple[float, float]) -> str | None:
    from cdm_ir.spatial.network_extractor import polyline_tangent_at

    tangent = polyline_tangent_at(point, points)
    if tangent is None:
        return None
    dx, dy = abs(tangent[0]), abs(tangent[1])
    if dx >= dy * 2.0:
        return "H"
    if dy >= dx * 2.0:
        return "V"
    return None


def bind_network_identities(
    *,
    chains: Sequence[Mapping[str, Any]],
    corridors: Sequence[Mapping[str, Any]] = (),
    corridor_candidates: Sequence[Mapping[str, Any]] = (),
    nodes: Sequence[Mapping[str, Any]] = (),
    annotations: Sequence[Mapping[str, Any]] = (),
    scale: float = 100.0,
) -> dict[str, Any]:
    """暖通身份绑定：尺寸对给走廊宽度身份，单线小管走单线画法。

    - 尺寸对 → 走廊：在**全部合法双线候选**里检索（不是贪心提交后的
      子集）。先压管、再旁注；每步都要实测净距与注写宽/高一致且唯一。
      贪心「每链只配一次」会拆掉大截面双线，候选表把它们留着。
    - 尺寸对 → 单线链（GB/T 50114 单线画法：小截面风管单线绘制）：
      注写沿链就位（带内 + 长轴同向 + 唯一）；
    - Ø 圆风管 / 系统号 → 链：对象端触链或沿链就位，唯一才绑；
    - 设备位号（JVF-AP-10）是设备身份不是管段身份，不绑链；
    - 绑不上的身份注写原样报出，不硬绑。
    """

    params = NETWORK_PARAMS
    on_chain_band = params.world(params.on_chain_band_paper_mm, scale)
    object_end_band = params.world(params.object_end_band_paper_mm, scale)
    beside_band = BESIDE_BAND_PAPER_MM * scale

    pool = corridor_candidates or corridors
    corridor_targets = [
        {
            "corridor_id": corridor.get("corridor_id"),
            "points": [corridor.get("start"), corridor.get("end")],
            "width": float(corridor.get("width_world_mm") or 0.0),
        }
        for corridor in pool
        if corridor.get("start") and corridor.get("end")
    ]
    corridor_chain_ids = {
        chain_id
        for corridor in corridors
        for chain_id in corridor.get("chain_ids") or ()
    }
    single_chains = [
        chain for chain in chains if str(chain.get("chain_id")) not in corridor_chain_ids
    ]

    chain_identities: dict[str, list[dict[str, Any]]] = {}
    corridor_identities: dict[str, list[dict[str, Any]]] = {}
    unbound: list[dict[str, Any]] = []

    for annotation in annotations:
        kind = str(annotation.get("kind") or "")
        value = str(annotation.get("value") or "").strip()
        center = _as_point(annotation.get("center"))
        if not value or center is None:
            continue
        object_end = _as_point(annotation.get("object_end"))
        if kind in _CORRIDOR_IDENTITY_KINDS:
            pair = pair_values(value)
            target = None
            binding = None
            if pair is not None:
                target, binding = _corridor_host(
                    center, corridor_targets, pair,
                    beside_band=beside_band, scale=scale,
                )
            if target is not None:
                corridor_identities.setdefault(str(target["corridor_id"]), []).append(
                    _corridor_identity(value, kind, binding, target, annotation, pair)
                )
                continue
            if pair is not None and max(pair) > SINGLE_LINE_MAX_PAPER_MM * scale:
                unbound.append(
                    {
                        "value": value,
                        "kind": kind,
                        "reason": "large_section_not_single_line",
                        "source_record_id": annotation.get("source_record_id"),
                    }
                )
                continue
            host = _single_chain_host(
                annotation, center, single_chains, band_world=on_chain_band
            )
            if host is not None:
                chain_identities.setdefault(str(host["chain_id"]), []).append(
                    {
                        "kind": kind,
                        "value": value,
                        "binding": "on_chain_single_line",
                        "basis": "GB/T 50114 单线画法（小截面风管单线绘制）",
                        "width_pair_mm": list(pair) if pair else None,
                        "mark_source_record_id": annotation.get("source_record_id"),
                        "mark_occurrence_id": annotation.get("occurrence_id"),
                    }
                )
                continue
            unbound.append(
                {
                    "value": value,
                    "kind": kind,
                    "reason": "no_width_matched_corridor_or_unique_chain",
                    "source_record_id": annotation.get("source_record_id"),
                }
            )
        elif kind in _CHAIN_IDENTITY_KINDS:
            host = None
            binding = None
            if object_end is not None:
                hits = band_hits(object_end, single_chains, band_world=object_end_band)
                if len(hits) == 1:
                    host, binding = hits[0], "leader_object_end"
            if host is None:
                host = _single_chain_host(
                    annotation, center, single_chains, band_world=on_chain_band
                )
                if host is not None:
                    binding = "on_chain"
            if host is None:
                unbound.append(
                    {
                        "value": value,
                        "kind": kind,
                        "reason": "no_unique_chain_in_band",
                        "source_record_id": annotation.get("source_record_id"),
                    }
                )
                continue
            chain_identities.setdefault(str(host["chain_id"]), []).append(
                {
                    "kind": kind,
                    "value": value,
                    "binding": binding,
                    "mark_source_record_id": annotation.get("source_record_id"),
                    "mark_occurrence_id": annotation.get("occurrence_id"),
                }
            )

    return {
        "chain_identities": chain_identities,
        "corridor_identities": corridor_identities,
        "riser_bindings": [],
        "unbound_marks": unbound,
        "rule_id": RULE_ID,
    }


def _corridor_host(
    center: tuple[float, float],
    targets: Sequence[Mapping[str, Any]],
    pair: tuple[float, float],
    *,
    beside_band: float,
    scale: float,
) -> tuple[Mapping[str, Any] | None, str | None]:
    """尺寸对的宿主走廊：先压管、再旁注；每步都要宽度一致且唯一。

    字可能压在一条未匹配净宽的小管上，同时又落在大截面双线净宽内。
    先用压管带检索，避免旁注带宽把多条宽度相近的候选一起收进来。
    禁止在多个命中里就近挑选。
    """

    pad = ON_DUCT_PAD_PAPER_MM * scale
    matched: list[tuple[float, Mapping[str, Any]]] = []
    for target in targets:
        if not width_matches(target["width"], pair, scale):
            continue
        distance = point_polyline_distance(center, target["points"])
        matched.append((distance, target))

    on_duct = [
        target
        for distance, target in matched
        if distance <= target["width"] / 2.0 + pad
    ]
    if len(on_duct) == 1:
        return on_duct[0], "on_corridor_width_match"
    if len(on_duct) > 1:
        return None, None

    beside = [
        target
        for distance, target in matched
        if distance <= target["width"] / 2.0 + beside_band
    ]
    if len(beside) == 1:
        return beside[0], "beside_corridor_width_match"
    return None, None


def _single_chain_host(
    annotation: Mapping[str, Any],
    center: tuple[float, float],
    single_chains: Sequence[Mapping[str, Any]],
    *,
    band_world: float,
) -> Mapping[str, Any] | None:
    """沿链就位：带内 + 注写长轴与链走向一致 + 唯一。"""

    hits = band_hits(center, single_chains, band_world=band_world)
    mark_axis = text_axis(annotation.get("bbox"))
    aligned = []
    for chain in hits:
        chain_axis = _tangent_axis(chain.get("points") or (), center)
        if mark_axis is None or chain_axis is None or mark_axis == chain_axis:
            aligned.append(chain)
    if len(aligned) == 1:
        return aligned[0]
    return None


def _corridor_identity(
    value: str,
    kind: str,
    binding: str,
    target: Mapping[str, Any],
    annotation: Mapping[str, Any],
    pair: tuple[float, float] | None,
) -> dict[str, Any]:
    identity: dict[str, Any] = {
        "kind": kind,
        "value": value,
        "binding": binding,
        "mark_source_record_id": annotation.get("source_record_id"),
        "mark_occurrence_id": annotation.get("occurrence_id"),
    }
    if pair is not None:
        measured = float(target.get("width") or 0.0)
        identity["width_pair_mm"] = [pair[0], pair[1]]
        identity["measured_width_world_mm"] = round(measured, 2)
        identity["width_delta_world_mm"] = round(
            min(abs(measured - pair[0]), abs(measured - pair[1])), 2
        )
    return identity


def records_from_network_sheet(observation: Mapping[str, Any]) -> list[dict[str, Any]]:
    """把线网已唯一钉上的截面号收成 L3 风管。设备位号不进。"""

    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for corridor in observation.get("corridors") or ():
        if corridor.get("status") != "identified":
            continue
        start = _as_point(corridor.get("start"))
        end = _as_point(corridor.get("end"))
        if start is None or end is None:
            continue
        for ident in corridor.get("identities") or ():
            record = _network_section_record(
                ident,
                start=start,
                end=end,
                geometry="double",
                width=corridor.get("width_world_mm"),
                extra_refs=corridor.get("evidence_refs") or (),
            )
            src = str((record or {}).get("source_record_id") or "")
            if record is None or (src and src in seen):
                continue
            if src:
                seen.add(src)
            found.append(record)
    for chain in observation.get("chains") or ():
        if chain.get("status") != "identified":
            continue
        points = list(chain.get("points") or ())
        start = _as_point(points[0]) if points else None
        end = _as_point(points[-1]) if points else None
        if start is None or end is None:
            continue
        handles = tuple(
            str(member.get("handle") or "")
            for member in chain.get("members") or ()
            if member.get("handle")
        )
        for ident in chain.get("identities") or ():
            record = _network_section_record(
                ident,
                start=start,
                end=end,
                geometry="single",
                width=None,
                extra_refs=chain.get("evidence_refs") or (),
                handles=handles,
            )
            src = str((record or {}).get("source_record_id") or "")
            if record is None or (src and src in seen):
                continue
            if src:
                seen.add(src)
            found.append(record)
    return found


def _network_section_record(
    ident: Mapping[str, Any],
    *,
    start: tuple[float, float],
    end: tuple[float, float],
    geometry: str,
    width: Any,
    extra_refs: Sequence[Any] = (),
    handles: Sequence[str] = (),
) -> dict[str, Any] | None:
    if str(ident.get("kind") or "") != "dimension_pair":
        return None
    value = str(ident.get("value") or "").strip()
    if not value or not is_section_mark(value):
        return None
    src = str(ident.get("mark_source_record_id") or "")
    handle = src.rsplit(":", 1)[-1] if src else ""
    refs = [ref for ref in (src, ident.get("mark_occurrence_id"), *extra_refs, *handles) if ref]
    return {
        "rule_id": RULE_ID,
        "kind": "duct_run",
        "mark": value,
        "geometry": geometry,
        "start": start,
        "end": end,
        "center": ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0),
        "width": width,
        "stroke": "solid",
        "basis": RULE_ID,
        "handle": handle,
        "source_record_id": src or None,
        "occurrence_id": ident.get("mark_occurrence_id"),
        "handles": list(handles),
        "evidence_refs": list(dict.fromkeys(str(ref) for ref in refs)),
    }
