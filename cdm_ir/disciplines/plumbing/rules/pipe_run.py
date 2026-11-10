"""干管身份规则（制图约定，不是某张图的配方）。

一条干管成立，当且仅当同时满足：

1. 图上有一段管线几何。
2. 系统号或管径注写钉在该管段上：指示路径的对象端落到管段，
   或注写压在管段上。只用对象端绑定。
3. 给水、排水、消火栓、喷淋是四种身份，各自认各自的注写。
   无号不成干管。外伸空线、图框、同走向邻管都不继承编号。

禁止：就近文字、就近对象、按图层名 PIPE 认管、把消火栓与喷淋写成一种管。
图层名、颜色、线型名只是编码，不写进规则。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

RULE_ID = "pipe_run"

SYSTEM_WATER = "water_supply"
SYSTEM_DRAINAGE = "drainage"
SYSTEM_FIRE = "fire_hydrant"
SYSTEM_SPRINKLER = "sprinkler"

#: 沿管注写到管线的法向容差。压在管上，不是谁近算谁。
ON_RUN_NORMAL_TOL = 160.0
#: 立管号写在立管旁。带内必须只有这一根，禁止在多根里挑最近。
RISER_NORMAL_TOL = 500.0
#: 引线对象端落到管段的容差。
OBJECT_END_TOL = 160.0
#: 引线文字端必须贴着注写，否则这条路径不属该字。
TEXT_END_TOL = 400.0
#: 沿管方向允许略超出端点。
ALONG_TOL = 80.0

_DIAMETER = re.compile(r"(?:DN|DE|Φ|φ|∅)\s*\d{2,4}", re.I)
_WATER_NUMBER = re.compile(
    r"(给水|热水)|(?<![A-Z])(?:JL|JS|RL)\s*-?\s*\d+",
    re.I,
)
_DRAINAGE_NUMBER = re.compile(
    r"(排水|污水|废水|雨水)|(?<![A-Z])(?:WL|WS|FL|FS|YL|YS)\s*-?\s*\d+"
    r"|(?<![A-Z])Y\s*-\s*\d+",
    re.I,
)
_FIRE_NUMBER = re.compile(
    r"消火栓|(?<![A-Za-z])消防|(?<![A-Z])(?:XHL?|XHS|XF|XL)\s*-?\s*[A-Z0-9]+",
    re.I,
)
_SPRINKLER_NUMBER = re.compile(
    r"(喷淋|自动喷水)|(?<![A-Z])(?:ZP|ZSP|ZPL)\s*-?\s*\d+",
    re.I,
)
#: 纯汉字系统名不是立管号；XL-A 字母分区是号。
_BARE_SYSTEM_WORD = re.compile(
    r"^(给水|热水|排水|污水|废水|雨水|消火栓|消防|喷淋|自动喷水)$"
)


@dataclass(frozen=True)
class PipeRun:
    """规则命中的一条干管：系统身份 + 钉在管段上的注写。"""

    system: str
    mark: str
    mark_kind: str
    segment: Mapping[str, Any]
    mark_item: Mapping[str, Any]
    basis: str = RULE_ID

    def as_dict(self) -> dict[str, Any]:
        start = self.segment.get("start")
        end = self.segment.get("end")
        center = _segment_midpoint(self.segment)
        refs = [
            ref
            for ref in (
                self.mark_item.get("source_record_id"),
                self.mark_item.get("handle"),
                self.segment.get("source_record_id"),
                self.segment.get("handle") or self.segment.get("id"),
            )
            if ref
        ]
        return {
            "system": self.system,
            "kind": self.system or "pipe_run",
            "mark": self.mark,
            "mark_kind": self.mark_kind,
            "segment": dict(self.segment),
            "basis": self.basis,
            "start": start,
            "end": end,
            "center": center,
            "handle": self.mark_item.get("handle")
            or self.segment.get("handle")
            or self.segment.get("id"),
            "source_record_id": self.mark_item.get("source_record_id")
            or self.segment.get("source_record_id"),
            "occurrence_id": self.mark_item.get("occurrence_id")
            or self.segment.get("occurrence_id"),
            "segment_handle": self.segment.get("handle") or self.segment.get("id"),
            "evidence_refs": list(dict.fromkeys(refs)),
        }


_MARK_TEXT_WHOLE = re.compile(
    r"^(?:DN|DE|Φ|φ|∅)\s*\d{2,4}$"
    r"|^(?:YL|XL|WL|JL|JS|XH|ZP|Y)\s*-?\s*[A-Z0-9]{1,3}$",
    re.I,
)


def is_mark_text(text: str) -> bool:
    """立管号 / 系统号 / 短管径注写。整串是号，说明句里的 DN 进不来。"""

    value = canonical_mark_value(text)
    return bool(value) and _MARK_TEXT_WHOLE.fullmatch(value) is not None


def water_supply_note(mark: Mapping[str, Any]) -> tuple[str, str] | None:
    """给水注写。只认给水系统号或带给水身份的管径。"""

    return _system_note(mark, SYSTEM_WATER, _WATER_NUMBER)


def drainage_note(mark: Mapping[str, Any]) -> tuple[str, str] | None:
    """排水注写。只认排水/污水/废水/雨水系统号或带排水身份的管径。"""

    return _system_note(mark, SYSTEM_DRAINAGE, _DRAINAGE_NUMBER)


def fire_protection_note(mark: Mapping[str, Any]) -> tuple[str, str] | None:
    """消火栓注写。喷淋号进不来。"""

    return _system_note(mark, SYSTEM_FIRE, _FIRE_NUMBER)


def sprinkler_note(mark: Mapping[str, Any]) -> tuple[str, str] | None:
    """喷淋注写。消火栓号进不来。"""

    return _system_note(mark, SYSTEM_SPRINKLER, _SPRINKLER_NUMBER)


def identify_water_supply_mains(
    marks: Sequence[Mapping[str, Any]],
    segments: Sequence[Mapping[str, Any]],
    *,
    leaders: Sequence[Mapping[str, Any]] = (),
) -> list[PipeRun]:
    """给水干管。排水、消防注写进不来。"""

    return _identify_system(
        marks,
        segments,
        leaders=leaders,
        system=SYSTEM_WATER,
        note_fn=water_supply_note,
    )


def identify_drainage_mains(
    marks: Sequence[Mapping[str, Any]],
    segments: Sequence[Mapping[str, Any]],
    *,
    leaders: Sequence[Mapping[str, Any]] = (),
) -> list[PipeRun]:
    """排水干管。给水、消防注写进不来。"""

    return _identify_system(
        marks,
        segments,
        leaders=leaders,
        system=SYSTEM_DRAINAGE,
        note_fn=drainage_note,
    )


def identify_fire_protection_mains(
    marks: Sequence[Mapping[str, Any]],
    segments: Sequence[Mapping[str, Any]],
    *,
    leaders: Sequence[Mapping[str, Any]] = (),
) -> list[PipeRun]:
    """消火栓干管。给水、排水、喷淋注写进不来。"""

    return _identify_system(
        marks,
        segments,
        leaders=leaders,
        system=SYSTEM_FIRE,
        note_fn=fire_protection_note,
    )


def identify_sprinkler_mains(
    marks: Sequence[Mapping[str, Any]],
    segments: Sequence[Mapping[str, Any]],
    *,
    leaders: Sequence[Mapping[str, Any]] = (),
) -> list[PipeRun]:
    """喷淋干管。消火栓注写进不来。"""

    return _identify_system(
        marks,
        segments,
        leaders=leaders,
        system=SYSTEM_SPRINKLER,
        note_fn=sprinkler_note,
    )


def identify_pipe_runs(
    marks: Sequence[Mapping[str, Any]],
    segments: Sequence[Mapping[str, Any]],
    *,
    leaders: Sequence[Mapping[str, Any]] = (),
) -> list[PipeRun]:
    """分别跑四条通道，再合并。不是一条 if 混成一种管。"""

    found = [
        *identify_water_supply_mains(marks, segments, leaders=leaders),
        *identify_drainage_mains(marks, segments, leaders=leaders),
        *identify_fire_protection_mains(marks, segments, leaders=leaders),
        *identify_sprinkler_mains(marks, segments, leaders=leaders),
    ]
    found.sort(key=lambda item: (item.system, item.mark, _segment_id(item.segment)))
    return found


def pinned_segment(
    mark: Mapping[str, Any],
    segments: Sequence[Mapping[str, Any]],
    leaders: Sequence[Mapping[str, Any]] = (),
) -> Mapping[str, Any] | None:
    """注写钉到唯一管段。有路径只用对象端；无路径只认压在管上的字。"""

    center = _mark_center(mark)
    if center is None or not segments:
        return None

    by_leader = _unique_leader_host(center, segments, leaders)
    if by_leader is not None:
        return by_leader

    on_run = [
        segment
        for segment in segments
        if _point_hits_segment(center, segment, normal_tol=ON_RUN_NORMAL_TOL)
    ]
    if len(on_run) == 1:
        return on_run[0]
    if len(on_run) > 1:
        return _unique_endpoint_host(center, on_run) or _shared_riser_host(center, on_run)
    beside = [
        segment
        for segment in segments
        if _point_hits_segment(center, segment, normal_tol=RISER_NORMAL_TOL)
    ]
    if len(beside) == 1:
        return beside[0]
    if len(beside) > 1:
        return (
            _unique_endpoint_host(center, beside)
            or _shared_riser_host(center, beside)
            or _unique_junction_host(center, beside)
        )
    return _unique_endpoint_host(center, segments) or _unique_junction_host(
        center, segments
    )


def _identify_system(
    marks: Sequence[Mapping[str, Any]],
    segments: Sequence[Mapping[str, Any]],
    *,
    leaders: Sequence[Mapping[str, Any]],
    system: str,
    note_fn: Any,
) -> list[PipeRun]:
    if not marks or not segments:
        return []
    found: list[PipeRun] = []
    seen: set[tuple[str, str, str]] = set()
    for mark in marks:
        note = note_fn(mark)
        if note is None:
            continue
        text, kind = note
        segment = pinned_segment(mark, segments, leaders)
        if segment is None:
            continue
        key = (system, text, _segment_id(segment))
        if key in seen:
            continue
        seen.add(key)
        found.append(
            PipeRun(
                system=system,
                mark=text,
                mark_kind=kind,
                segment=segment,
                mark_item=mark,
            )
        )
    return found


def canonical_mark_value(value: str) -> str:
    """同一立管号左右各写一次：XL-2 | XL-2 → XL-2。"""

    parts = [part.strip() for part in re.split(r"[|｜]", str(value or "")) if part.strip()]
    if len(parts) >= 2 and len(set(parts)) == 1:
        return parts[0]
    return str(value or "").strip()


def _system_note(
    mark: Mapping[str, Any],
    system: str,
    number_re: re.Pattern[str],
) -> tuple[str, str] | None:
    value = canonical_mark_value(str(mark.get("value") or mark.get("text") or ""))
    if not value or len(value) > 24:
        return None
    if any(token in value for token in ("。", "；", ";", "是否", "规定", "注：", "注:")):
        return None
    declared = str(mark.get("system") or "").strip()
    if declared and declared != system:
        return None
    number = number_re.search(value)
    diameter = _DIAMETER.search(value)
    if number is not None:
        token = number.group(0)
        if _BARE_SYSTEM_WORD.fullmatch(token) and diameter is None:
            return None
        if len(value) > len(token) + 4 and diameter is None:
            return None
        return value, "system_number"
    if diameter is not None and declared == system:
        return diameter.group(0).replace(" ", ""), "diameter"
    return None


def _unique_endpoint_host(
    center: tuple[float, float],
    segments: Sequence[Mapping[str, Any]],
    *,
    end_tol: float = ON_RUN_NORMAL_TOL,
) -> Mapping[str, Any] | None:
    """立管号钉在唯一管端。多根中段擦过不算，禁止就近挑管。"""

    hits: list[Mapping[str, Any]] = []
    for segment in segments:
        start = _xy(segment.get("start"))
        end = _xy(segment.get("end"))
        if (start is not None and _distance(start, center) <= end_tol) or (
            end is not None and _distance(end, center) <= end_tol
        ):
            hits.append(segment)
    unique = {_segment_id(item): item for item in hits}
    if len(unique) == 1:
        return next(iter(unique.values()))
    return None


def _unique_junction_host(
    center: tuple[float, float],
    segments: Sequence[Mapping[str, Any]],
    *,
    cluster_tol: float = ALONG_TOL,
) -> Mapping[str, Any] | None:
    """立管号钉唯一交汇点。多于一个交汇点即放弃，禁止就近挑点。"""

    clusters: list[list[Any]] = []
    for segment in segments:
        for point in (_xy(segment.get("start")), _xy(segment.get("end"))):
            if point is None:
                continue
            placed = False
            for cluster in clusters:
                if _distance(point, cluster[0]) <= cluster_tol:
                    cluster[1].append(segment)
                    placed = True
                    break
            if not placed:
                clusters.append([point, [segment]])
    junctions = [
        cluster
        for cluster in clusters
        if len({_segment_id(item) for item in cluster[1]}) >= 2
        and _distance(cluster[0], center) <= RISER_NORMAL_TOL
    ]
    if len(junctions) != 1:
        return None
    unique: dict[str, Mapping[str, Any]] = {}
    for segment in junctions[0][1]:
        unique.setdefault(_segment_id(segment), segment)
    return min(unique.values(), key=_segment_length)


def _shared_riser_host(
    center: tuple[float, float],
    segments: Sequence[Mapping[str, Any]],
    *,
    cluster_tol: float = ALONG_TOL,
) -> Mapping[str, Any] | None:
    """多根交于一点且该点在立管号旁 → 同一立管，不是就近挑管。"""

    ends: list[tuple[tuple[float, float], Mapping[str, Any]]] = []
    for segment in segments:
        start = _xy(segment.get("start"))
        end = _xy(segment.get("end"))
        if start is not None:
            ends.append((start, segment))
        if end is not None:
            ends.append((end, segment))
    clusters: list[list[Any]] = []
    for point, segment in ends:
        placed = False
        for cluster in clusters:
            if _distance(point, cluster[0]) <= cluster_tol:
                cluster[1].append(segment)
                placed = True
                break
        if not placed:
            clusters.append([point, [segment]])
    near = [
        cluster
        for cluster in clusters
        if _distance(cluster[0], center) <= RISER_NORMAL_TOL
    ]
    junctions = [
        cluster
        for cluster in near
        if len({_segment_id(item) for item in cluster[1]}) >= 2
    ]
    if len(junctions) != 1:
        return None
    unique: dict[str, Mapping[str, Any]] = {}
    for segment in junctions[0][1]:
        unique.setdefault(_segment_id(segment), segment)
    return min(unique.values(), key=_segment_length)


def _segment_length(segment: Mapping[str, Any]) -> float:
    start = _xy(segment.get("start")) or (0.0, 0.0)
    end = _xy(segment.get("end")) or (0.0, 0.0)
    return _distance(start, end)


def _unique_leader_host(
    center: tuple[float, float],
    segments: Sequence[Mapping[str, Any]],
    leaders: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    hosts: list[Mapping[str, Any]] = []
    for leader in leaders:
        text_end, object_end = _leader_polarity(leader, center)
        if text_end is None or object_end is None:
            continue
        if _distance(text_end, center) > TEXT_END_TOL:
            continue
        object_hits = [
            segment
            for segment in segments
            if _point_hits_segment(object_end, segment, normal_tol=OBJECT_END_TOL)
        ]
        if len(object_hits) != 1:
            continue
        host = object_hits[0]
        if _point_hits_segment(text_end, host, normal_tol=OBJECT_END_TOL):
            continue
        hosts.append(host)
    unique = {_segment_id(item) for item in hosts}
    if len(unique) == 1:
        return hosts[0]
    return None


def _leader_polarity(
    leader: Mapping[str, Any],
    text_center: tuple[float, float],
) -> tuple[tuple[float, float], tuple[float, float]] | tuple[None, None]:
    start = _xy(leader.get("start"))
    end = _xy(leader.get("end"))
    if start is None or end is None:
        return None, None
    if _distance(start, text_center) <= _distance(end, text_center):
        return start, end
    return end, start


def _point_hits_segment(
    point: tuple[float, float],
    segment: Mapping[str, Any],
    *,
    normal_tol: float,
    along_tol: float = ALONG_TOL,
) -> bool:
    start = _xy(segment.get("start"))
    end = _xy(segment.get("end"))
    if start is None or end is None:
        return False
    ax, ay = start
    bx, by = end
    px, py = point
    dx = bx - ax
    dy = by - ay
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return math.hypot(px - ax, py - ay) <= normal_tol
    t = ((px - ax) * dx + (py - ay) * dy) / (length * length)
    pad = along_tol / length
    if t < -pad or t > 1.0 + pad:
        return False
    proj = (ax + t * dx, ay + t * dy)
    return _distance(point, proj) <= normal_tol


def _mark_center(mark: Mapping[str, Any]) -> tuple[float, float] | None:
    raw = mark.get("center_local") or mark.get("center")
    point = _xy(raw)
    if point is not None:
        return point
    box = mark.get("bbox") or mark.get("text_bbox")
    if isinstance(box, Sequence) and len(box) >= 4:
        return ((float(box[0]) + float(box[2])) / 2.0, (float(box[1]) + float(box[3])) / 2.0)
    return None


def _xy(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, Sequence) or len(value) < 2:
        return None
    return float(value[0]), float(value[1])


def _distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _segment_id(segment: Mapping[str, Any]) -> str:
    handle = str(segment.get("id") or segment.get("handle") or "")
    if handle:
        return handle
    start = _xy(segment.get("start")) or (0.0, 0.0)
    end = _xy(segment.get("end")) or (0.0, 0.0)
    return f"{start[0]:.1f},{start[1]:.1f}-{end[0]:.1f},{end[1]:.1f}"


def _segment_midpoint(segment: Mapping[str, Any]) -> tuple[float, float] | None:
    start = _xy(segment.get("start"))
    end = _xy(segment.get("end"))
    if start is None or end is None:
        return None
    return ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)


#: 已认定消火栓/阀门可引用的定义子实体。3D 实体和匿名字模不算。
CITED_FIXTURE_CHILD_DXF = frozenset({"LINE", "CIRCLE", "ARC", "LWPOLYLINE"})
SKIP_FIXTURE_CHILD_DXF = frozenset(
    {"3DFACE", "3DSOLID", "BODY", "REGION", "SOLID", "HATCH"}
)
MAX_CITED_FIXTURE_CHILDREN = 80


def is_anonymous_shell_name(name: str) -> bool:
    """*A 字模 / *U 动态块是壳，不是已放置的消火栓或阀门。"""

    text = str(name or "")
    if text in {"*MODEL_SPACE", "*PAPER_SPACE"}:
        return False
    return text.startswith("*A") or text.startswith("*U")


def is_cited_fixture_child_dxf(dxf: str) -> bool:
    """已认定器具只引用二维简图，不引用 3DFACE/BODY。"""

    key = str(dxf or "").upper()
    if key in SKIP_FIXTURE_CHILD_DXF:
        return False
    return key in CITED_FIXTURE_CHILD_DXF


def cited_definition_children(
    objects: Sequence[Mapping[str, Any]],
    insert: Mapping[str, Any],
    *,
    revision_key: str = "",
) -> list[dict[str, Any]]:
    """已放置 INSERT 的二维定义子实体。未放置定义、*A/*U、3D 阀体都不进。"""

    by_ref = {
        str(item.get("source_id") or ""): item
        for item in objects
        if item.get("source_id")
    }
    definition = str(
        insert.get("block_definition_ref") or insert.get("definition_ref") or ""
    )
    source = by_ref.get(str(insert.get("cad_object_ref") or ""))
    if not definition and source is not None:
        definition = str(
            source.get("block_definition_ref") or source.get("definition_ref") or ""
        )
    if not definition:
        return []
    record = by_ref.get(definition) or {}
    name = str(
        record.get("name")
        or insert.get("block_name")
        or insert.get("name")
        or ""
    )
    if is_anonymous_shell_name(name):
        return []
    found: list[dict[str, Any]] = []
    for item in objects:
        if str(item.get("owner_ref") or "") != definition:
            continue
        kind = str(item.get("object_type") or "entity")
        if kind and kind != "entity":
            continue
        dxf = str(item.get("dxf") or "").upper()
        handle = str(item.get("handle") or "")
        if not handle or not is_cited_fixture_child_dxf(dxf):
            continue
        found.append(
            {
                "handle": handle,
                "source_record_id": item.get("source_record_id")
                or f"source-record:libredwg:{revision_key}:{handle}",
                "dxf": dxf,
                "basis": "identified_fixture_definition_child",
            }
        )
    if len(found) > MAX_CITED_FIXTURE_CHILDREN:
        return []
    return found


def enrich_pipe_run_record(
    record: Mapping[str, Any],
    segment: Mapping[str, Any],
    *,
    peer_segments: Sequence[Mapping[str, Any]] = (),
    fragments: Sequence[Any] = (),
    leaders: Sequence[Mapping[str, Any]] = (),
    circles: Sequence[Mapping[str, Any]] = (),
    inserts: Sequence[Mapping[str, Any]] = (),
    objects: Sequence[Mapping[str, Any]] = (),
    revision_key: str = "",
) -> dict[str, Any]:
    """已认定干管：碎段、唯一对象端、唯一立管圆、器具二维子实体进 evidence。"""

    out = dict(record)
    refs = [str(ref) for ref in (out.get("evidence_refs") or ()) if ref]
    host_id = _segment_id(segment)
    peers = list(peer_segments) or [segment]

    for fragment in fragments:
        path = _as_path_segment(fragment)
        if path is None:
            continue
        if _segment_id(path) == host_id:
            continue
        if not _unique_on_segment(path, segment, peers, role="fragment"):
            continue
        refs.extend(_refs_of(path))

    for leader in leaders:
        object_end = _xy(leader.get("object_end") or leader.get("end"))
        if object_end is None:
            continue
        if not _unique_point_on_segment(object_end, segment, peers):
            continue
        refs.extend(_refs_of(leader))

    for circle in circles:
        center = _xy(circle.get("center") or circle.get("center_local"))
        if center is None:
            continue
        try:
            radius = float(circle.get("radius") or 0.0)
        except (TypeError, ValueError):
            radius = 0.0
        if radius > 200.0:
            continue
        if not _unique_riser_circle(center, segment, peers):
            continue
        refs.extend(_refs_of(circle))

    for insert in inserts:
        center = _xy(insert.get("center") or insert.get("center_local"))
        if center is None or not _unique_point_on_segment(center, segment, peers):
            continue
        refs.extend(_refs_of(insert))
        for child in cited_definition_children(
            objects, insert, revision_key=revision_key
        ):
            refs.extend(_refs_of(child))

    out["evidence_refs"] = list(dict.fromkeys(refs))
    return out


def _as_path_segment(item: Any) -> dict[str, Any] | None:
    if isinstance(item, Mapping):
        start = _xy(item.get("start"))
        end = _xy(item.get("end"))
        if start is None or end is None:
            return None
        return dict(item)
    start = _xy(getattr(item, "start", None))
    end = _xy(getattr(item, "end", None))
    if start is None or end is None:
        return None
    return {
        "start": start,
        "end": end,
        "handle": getattr(item, "handle", ""),
        "id": getattr(item, "handle", ""),
        "source_record_id": getattr(item, "source_record_id", ""),
        "occurrence_id": getattr(item, "occurrence_id", ""),
    }


def _refs_of(item: Mapping[str, Any]) -> list[str]:
    return [
        str(ref)
        for ref in (
            item.get("source_record_id"),
            item.get("handle"),
            item.get("id"),
        )
        if ref
    ]


def _unique_on_segment(
    path: Mapping[str, Any],
    host: Mapping[str, Any],
    peers: Sequence[Mapping[str, Any]],
    *,
    role: str,
) -> bool:
    start = _xy(path.get("start"))
    end = _xy(path.get("end"))
    if start is None or end is None:
        return False
    if role == "fragment":
        if not (
            _point_hits_segment(start, host, normal_tol=OBJECT_END_TOL)
            and _point_hits_segment(end, host, normal_tol=OBJECT_END_TOL)
        ):
            return False
    hits = [
        peer
        for peer in peers
        if _point_hits_segment(start, peer, normal_tol=OBJECT_END_TOL)
        and _point_hits_segment(end, peer, normal_tol=OBJECT_END_TOL)
    ]
    return len({_segment_id(item) for item in hits}) == 1 and _segment_id(hits[0]) == _segment_id(host)


def _unique_point_on_segment(
    point: tuple[float, float],
    host: Mapping[str, Any],
    peers: Sequence[Mapping[str, Any]],
) -> bool:
    hits = [
        peer
        for peer in peers
        if _point_hits_segment(point, peer, normal_tol=OBJECT_END_TOL)
    ]
    return len({_segment_id(item) for item in hits}) == 1 and _segment_id(hits[0]) == _segment_id(host)


def _unique_riser_circle(
    center: tuple[float, float],
    host: Mapping[str, Any],
    peers: Sequence[Mapping[str, Any]],
) -> bool:
    ends: list[tuple[str, tuple[float, float]]] = []
    for peer in peers:
        start = _xy(peer.get("start"))
        end = _xy(peer.get("end"))
        if start is not None:
            ends.append((_segment_id(peer), start))
        if end is not None:
            ends.append((_segment_id(peer), end))
    node_hits = [
        sid
        for sid, point in ends
        if _distance(center, point) <= OBJECT_END_TOL
    ]
    unique_nodes = set(node_hits)
    if len(unique_nodes) == 1 and next(iter(unique_nodes)) == _segment_id(host):
        return True
    if len(unique_nodes) > 1:
        return False
    return _unique_point_on_segment(center, host, peers)


# ---------------------------------------------------------------------------
# 线网通道：链身份绑定（几何引擎在 spatial.network_extractor，这里只有规则）
# ---------------------------------------------------------------------------

from cdm_ir.spatial.network_extractor import (  # noqa: E402  规则包引几何原语
    NetworkParams,
    band_hits,
    polyline_tangent_at,
)

#: 链化 / 双线 / 绑定判据。容差一律纸面毫米，依据注在字段旁。
NETWORK_PARAMS = NetworkParams(
    # _t3 炸线端点噪声 + 约一个粗线宽。（_t3 方言 + 图面语法）
    join_tol_paper_mm=1.0,
    # 单线给排水直段允许小折；超过即弯头断链。（图面语法）
    angle_tol_deg=10.0,
    # 短于 2 纸面毫米的链是炸字笔画；管件之间的短干管要留下。
    min_chain_paper_mm=2.0,
    # 双线画法净距：给水大管径双线 ≈ 管径/比例。DN50–DN3000 在
    # 1:100 下 0.5–30mm。（GB/T 50106 单双线画法）
    corridor_min_gap_paper_mm=0.5,
    corridor_max_gap_paper_mm=30.0,
    corridor_min_overlap_paper_mm=4.0,
    corridor_min_length_ratio=0.35,
    # 管径 / 系统号沿管注写：字贴管线书写，法向带 5mm，且注写
    # 长轴须与管段走向一致。（GB/T 50106 4.1 管径注写沿管线方向）
    on_chain_band_paper_mm=5.0,
    # 指示路径对象端触到管段：箭头贴对象。
    object_end_band_paper_mm=2.0,
    node_attach_paper_mm=2.5,
)

#: 立管 / 系统代号 → 四系统（GB/T 50106-2010 表 3.3.3 闭集，不是图层名）。
_SYSTEM_OF_CODE = {
    "J": SYSTEM_WATER,
    "RJ": SYSTEM_WATER,
    "R": SYSTEM_WATER,
    "X": SYSTEM_FIRE,
    "XH": SYSTEM_FIRE,
    "ZP": SYSTEM_SPRINKLER,
    "W": SYSTEM_DRAINAGE,
    "F": SYSTEM_DRAINAGE,
    "Y": SYSTEM_DRAINAGE,
    "T": SYSTEM_DRAINAGE,
    "N": SYSTEM_DRAINAGE,
    "K": SYSTEM_DRAINAGE,
}

_RISER_CODE_RE = re.compile(r"^([A-Z]{1,3})L\s*-\s*[0-9A-Z]{1,3}$")
_SYSTEM_MARK_RE = re.compile(r"^([A-Z]{1,3})\s*-\s*\d{1,3}$")

#: 线网身份只认这三种注写；坡度、尺寸对不是管道身份。
_NETWORK_IDENTITY_KINDS = ("pipe_diameter", "riser_mark", "system_mark")


def mark_system(value: str, kind: str) -> str | None:
    """注写的系统归属。管径注写不带系统；代号按国标闭集查。"""

    text = str(value or "").strip().upper()
    if kind == "riser_mark":
        match = _RISER_CODE_RE.match(text)
        if match:
            return _SYSTEM_OF_CODE.get(match.group(1))
        return None
    if kind == "system_mark":
        match = _SYSTEM_MARK_RE.match(text)
        if match:
            return _SYSTEM_OF_CODE.get(match.group(1))
        return None
    return None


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


def tangent_axis(tangent: Sequence[float] | None) -> str | None:
    """链段走向轴：接近水平 H、接近竖直 V，斜向不表态。"""

    if tangent is None:
        return None
    dx, dy = abs(float(tangent[0])), abs(float(tangent[1]))
    if dx >= dy * 2.0:
        return "H"
    if dy >= dx * 2.0:
        return "V"
    return None


def on_chain_host(
    annotation: Mapping[str, Any],
    chains: Sequence[Mapping[str, Any]],
    *,
    band_world: float,
) -> Mapping[str, Any] | None:
    """沿管就位：字在带内、长轴与管走向一致、且带内唯一。

    平行性是国标注写语法（管径沿管线方向注写），不是就近挑选；
    过滤后仍多于一条链即放弃。
    """

    center = _xy(annotation.get("center"))
    if center is None:
        return None
    hits = band_hits(center, chains, band_world=band_world)
    mark_axis = text_axis(annotation.get("bbox"))
    aligned = []
    for chain in hits:
        chain_axis = tangent_axis(
            polyline_tangent_at(center, chain.get("points") or ())
        )
        if mark_axis is None or chain_axis is None or mark_axis == chain_axis:
            aligned.append(chain)
    if len(aligned) == 1:
        return aligned[0]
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
    """给排水链身份：指示路径对象端绑定，或注写沿管就位。

    - 对象端落在多链交汇处时，立管注写挂到该处节点（立管即接入点）；
      管径注写无法归属唯一管段即放弃；
    - 沿管就位要求注写长轴与管段走向一致（国标注写语法）；
    - 带内多于一个宿主即放弃——禁止就近挑选、禁止无路径回退；
    - 绑不上的身份注写原样报出（unbound），不硬绑。
    """

    params = NETWORK_PARAMS
    on_chain_band = params.world(params.on_chain_band_paper_mm, scale)
    object_end_band = params.world(params.object_end_band_paper_mm, scale)
    node_attach = params.world(params.node_attach_paper_mm, scale)

    chain_identities: dict[str, list[dict[str, Any]]] = {}
    riser_bindings: list[dict[str, Any]] = []
    unbound: list[dict[str, Any]] = []

    for annotation in annotations:
        kind = str(annotation.get("kind") or "")
        if kind not in _NETWORK_IDENTITY_KINDS:
            continue
        value = canonical_mark_value(str(annotation.get("value") or ""))
        center = _xy(annotation.get("center"))
        if not value or center is None:
            continue
        object_end = _xy(annotation.get("object_end"))
        identity = {
            "kind": kind,
            "value": value,
            "system": mark_system(value, kind),
            "binding": None,
            "mark_source_record_id": annotation.get("source_record_id"),
            "mark_occurrence_id": annotation.get("occurrence_id"),
        }
        host: Mapping[str, Any] | None = None
        anchor: tuple[float, float] | None = None
        if object_end is not None:
            end_hits = band_hits(object_end, chains, band_world=object_end_band)
            if len(end_hits) == 1:
                host = end_hits[0]
                identity["binding"] = "leader_object_end"
                anchor = object_end
            elif len(end_hits) >= 2 and kind == "riser_mark":
                # 对象端落在多链交汇处：立管挂节点（三通/接入点）。
                node = _unique_node_at(object_end, nodes, node_attach)
                if node is not None:
                    identity["binding"] = "leader_object_end_node"
                    riser_bindings.append(
                        _riser_record(object_end, None, node, identity)
                    )
                    continue
        if host is None and identity["binding"] is None:
            host = on_chain_host(annotation, chains, band_world=on_chain_band)
            if host is not None:
                identity["binding"] = "on_chain"
                anchor = center
        if host is None and kind == "riser_mark":
            node = _unique_node_at(center, nodes, on_chain_band)
            if node is not None:
                identity["binding"] = "riser_node"
                riser_bindings.append(_riser_record(center, None, node, identity))
                continue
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
        chain_identities.setdefault(str(host["chain_id"]), []).append(identity)
        if kind == "riser_mark" and anchor is not None:
            node = _unique_node_at(anchor, nodes, node_attach)
            riser_bindings.append(_riser_record(anchor, host, node, identity))

    return {
        "chain_identities": chain_identities,
        "corridor_identities": {},
        "riser_bindings": riser_bindings,
        "unbound_marks": unbound,
        "rule_id": RULE_ID,
    }


def _unique_node_at(
    anchor: tuple[float, float],
    nodes: Sequence[Mapping[str, Any]],
    node_attach: float,
) -> Mapping[str, Any] | None:
    found = [
        node
        for node in nodes
        if (position := _xy(node.get("position"))) is not None
        and _distance(anchor, position) <= node_attach
    ]
    if len(found) == 1:
        return found[0]
    return None


def _riser_record(
    anchor: tuple[float, float],
    chain: Mapping[str, Any] | None,
    node: Mapping[str, Any] | None,
    identity: Mapping[str, Any],
) -> dict[str, Any]:
    """立管挂点：优先节点（接入点），其次链上位置。"""

    return {
        "mark": identity["value"],
        "system": identity.get("system"),
        "chain_id": (chain or {}).get("chain_id"),
        "node_id": (node or {}).get("node_id"),
        "chain_ids_at_node": list((node or {}).get("chain_ids") or ()),
        "position": [round(anchor[0], 2), round(anchor[1], 2)],
        "binding": identity.get("binding"),
        "kind": "riser",
        "basis": "riser_mark_indicator_path",
        "evidence_refs": [
            ref
            for ref in (
                identity.get("mark_source_record_id"),
                identity.get("mark_occurrence_id"),
            )
            if ref
        ],
    }


def records_from_network_sheet(observation: Mapping[str, Any]) -> list[dict[str, Any]]:
    """把线网已唯一钉上的立管/系统号收成 L3 记录。管径注写单独不成干管。"""

    found: list[dict[str, Any]] = []
    seen_src: set[str] = set()
    seen_mark: set[tuple[str, str]] = set()
    for chain in observation.get("chains") or ():
        if chain.get("status") != "identified":
            continue
        for ident in chain.get("identities") or ():
            record = _network_chain_record(chain, ident)
            if record is None:
                continue
            src = str(record.get("source_record_id") or "")
            key = (str(record.get("system") or ""), str(record.get("mark") or ""))
            if src and src in seen_src:
                continue
            if key in seen_mark:
                continue
            if src:
                seen_src.add(src)
            seen_mark.add(key)
            found.append(record)
    for riser in observation.get("riser_bindings") or ():
        record = _network_riser_record(riser)
        if record is None:
            continue
        src = str(record.get("source_record_id") or "")
        key = (str(record.get("system") or ""), str(record.get("mark") or ""))
        if src and src in seen_src:
            continue
        if key in seen_mark:
            continue
        if src:
            seen_src.add(src)
        seen_mark.add(key)
        found.append(record)
    return found


def _network_chain_record(
    chain: Mapping[str, Any], ident: Mapping[str, Any]
) -> dict[str, Any] | None:
    kind = str(ident.get("kind") or "")
    if kind not in {"riser_mark", "system_mark"}:
        return None
    value = str(ident.get("value") or "").strip()
    system = ident.get("system") or mark_system(value, kind)
    if not value or not system:
        return None
    points = list(chain.get("points") or ())
    start = _xy(points[0]) if points else None
    end = _xy(points[-1]) if points else None
    center = None
    if start is not None and end is not None:
        center = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
    src = str(ident.get("mark_source_record_id") or "")
    handle = src.rsplit(":", 1)[-1] if src else ""
    member_handle = ""
    members = list(chain.get("members") or ())
    if members:
        member_handle = str(members[0].get("handle") or "")
    refs = [
        ref
        for ref in (
            src,
            ident.get("mark_occurrence_id"),
            *(chain.get("evidence_refs") or ()),
        )
        if ref
    ]
    return {
        "system": system,
        "kind": system,
        "mark": value,
        "mark_kind": kind,
        "segment": {
            "start": start,
            "end": end,
            "handle": member_handle,
            "id": member_handle,
        },
        "basis": RULE_ID,
        "start": start,
        "end": end,
        "center": center,
        "handle": handle or member_handle,
        "source_record_id": src or None,
        "occurrence_id": ident.get("mark_occurrence_id"),
        "segment_handle": member_handle,
        "evidence_refs": list(dict.fromkeys(refs)),
    }


def _network_riser_record(riser: Mapping[str, Any]) -> dict[str, Any] | None:
    value = str(riser.get("mark") or "").strip()
    system = riser.get("system")
    if not value or not system:
        return None
    position = _xy(riser.get("position"))
    refs = [ref for ref in (riser.get("evidence_refs") or ()) if ref]
    src = next((ref for ref in refs if str(ref).startswith("source-record:")), "")
    handle = src.rsplit(":", 1)[-1] if src else ""
    return {
        "system": system,
        "kind": system,
        "mark": value,
        "mark_kind": "riser_mark",
        "segment": {"start": position, "end": position, "handle": handle, "id": handle},
        "basis": RULE_ID,
        "start": position,
        "end": position,
        "center": position,
        "handle": handle,
        "source_record_id": src or None,
        "occurrence_id": next(
            (ref for ref in refs if str(ref).startswith("occurrence:")), None
        ),
        "segment_handle": handle,
        "evidence_refs": list(dict.fromkeys(refs)),
    }
