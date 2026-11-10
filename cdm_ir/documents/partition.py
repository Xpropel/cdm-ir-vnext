"""物理切页：把 DWG 内容按图框坐标切成 N 份单页内容包（SheetContentPackage）。

对应 docs/discuss.md 第 2 节共识：

- **切实例不切定义**：切页对象是实体实例（CAD-IR occurrence，含块展开后的每一次
  出现，各自带世界坐标 bbox）。INSERT 实例按自身坐标判页，其引用的块定义只以
  引用清单随包记录（block_definition_refs），不物化复制定义几何。
- **判据**：实例 bbox 中心落在哪个图框 bbox 内。
- **嵌套图框先深后浅**：中心同时落在多个图框内时判给面积最小的框。
- **压线仲裁**：中心归属唯一但 bbox 与其他框相交的正常判页并记录 crossing；
  中心不在任何框内但 bbox 与某框相交的进 straddler 清单，不计入判入。
- **未归属桶是一等公民**：不落任何框（outside_all_frames）与算不出坐标
  （no_bbox）的实例进 unassigned，按类型/图层聚合统计。
- **覆盖率闸门**：判入率 ≥ pass_threshold 为 pass、≥ warn_threshold 为 warn、
  否则 fail（阈值参数化）。

数据源：

- 图框：``documents_dir/documents.jsonl`` 中 object_type=Sheet 的 bbox（S0 产物）。
- 实例：``cad_ir_root/occurrences.jsonl``（世界坐标 bbox）+ ``objects.jsonl``
  （dxf 类型 / 图层）+ ``transforms.jsonl``（世界变换矩阵）。
- raw 补充：occurrences 对 DIMENSION_*/HATCH/ARC/CIRCLE/SPLINE/SOLID 等类型
  不产 bbox，从 raw libredwg 导出取局部几何点、乘 occurrence 的世界变换补出
  bbox（bbox_source=raw_supplement）。TCH_* 天正代理实体在 raw 中只有二进制
  预览流、无坐标字段，无法补充，如实进 no_bbox 桶。

纯确定性代码，不调用 LLM。入口 :func:`partition_sheet_contents`。
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union


DEFAULT_PASS_THRESHOLD = 0.90
DEFAULT_WARN_THRESHOLD = 0.75
GATE_METRIC_NAME = "sheet_content_partition_coverage"
SHEET_PACKAGE_PREFIX = "sheet-package-"


# ---------------------------------------------------------------------------
# 图框与归属判定（纯函数，可单测）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SheetFrame:
    """One detected sheet frame the partition assigns instances into."""

    sheet_id: str
    drawing_number: str
    title: str
    bbox: Tuple[float, float, float, float]
    scale_factor: Optional[float] = None
    title_block_drawing_number: Optional[str] = None
    title_block_refs: Optional[Mapping[str, Any]] = None
    # 图名开出的构件通道。决定下游哪几个候选构建器为这一页开工，
    # 所以要随页走到入账，而不是只活在 sheet_contexts.jsonl 里。
    view_channels: Tuple[str, ...] = ()

    @property
    def area(self) -> float:
        return max(self.bbox[2] - self.bbox[0], 0.0) * max(
            self.bbox[3] - self.bbox[1], 0.0
        )


def bbox_center(bbox: Sequence[float]) -> Tuple[float, float]:
    return ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)


def bbox_contains_point(bbox: Sequence[float], point: Sequence[float]) -> bool:
    return bbox[0] <= point[0] <= bbox[2] and bbox[1] <= point[1] <= bbox[3]


def bbox_intersects(a: Sequence[float], b: Sequence[float]) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def assign_bbox(
    bbox: Sequence[float], frames: Sequence[SheetFrame]
) -> Dict[str, Any]:
    """Decide which frame owns one instance bbox.

    Returns ``{"kind": "assigned" | "straddler" | "unassigned", ...}``:

    - ``assigned``: center inside ≥1 frame; deepest (smallest-area) containing
      frame wins; other frames the bbox touches go to ``crossing_frame_ids``.
    - ``straddler``: center outside every frame but bbox intersects ≥1 frame;
      the intersecting frames are listed as ``candidate_frame_ids``.
    - ``unassigned``: bbox touches no frame at all.
    """

    center = bbox_center(bbox)
    containing = [frame for frame in frames if bbox_contains_point(frame.bbox, center)]
    if containing:
        winner = min(containing, key=lambda frame: (frame.area, frame.sheet_id))
        crossing = [
            frame.sheet_id
            for frame in frames
            if frame.sheet_id != winner.sheet_id and bbox_intersects(frame.bbox, bbox)
        ]
        return {"kind": "assigned", "frame": winner, "crossing_frame_ids": crossing}
    intersecting = [frame for frame in frames if bbox_intersects(frame.bbox, bbox)]
    if intersecting:
        return {
            "kind": "straddler",
            "candidate_frame_ids": [frame.sheet_id for frame in intersecting],
        }
    return {"kind": "unassigned"}


def compute_gate_metric(
    total_instances: int,
    assigned_instances: int,
    *,
    pass_threshold: float = DEFAULT_PASS_THRESHOLD,
    warn_threshold: float = DEFAULT_WARN_THRESHOLD,
) -> Dict[str, Any]:
    """覆盖率闸门：判入率 ≥ pass 为 pass、≥ warn 为 warn、否则 fail。"""

    ratio = assigned_instances / total_instances if total_instances else 0.0
    if ratio >= pass_threshold:
        status = "pass"
    elif ratio >= warn_threshold:
        status = "warn"
    else:
        status = "fail"
    return {
        "metric": GATE_METRIC_NAME,
        "status": status,
        "total_instances": total_instances,
        "assigned_instances": assigned_instances,
        "assigned_ratio": round(ratio, 6),
        "thresholds": {"pass": pass_threshold, "warn": warn_threshold},
    }


# ---------------------------------------------------------------------------
# 核心切页（对已加载的实例集合运行，纯函数，可单测）
# ---------------------------------------------------------------------------


def partition_instances(
    instances: Sequence[Mapping[str, Any]],
    frames: Sequence[SheetFrame],
    *,
    pass_threshold: float = DEFAULT_PASS_THRESHOLD,
    warn_threshold: float = DEFAULT_WARN_THRESHOLD,
) -> Dict[str, Any]:
    """Partition instance records into per-frame buckets plus diagnostics.

    Each instance mapping needs ``instance_id``; ``bbox`` (world, 4 floats) is
    optional — instances without one land in the ``no_bbox`` bucket. Any other
    keys (``handle``/``dxf``/``layer``/...) are carried through untouched.
    """

    by_sheet: Dict[str, List[Dict[str, Any]]] = {frame.sheet_id: [] for frame in frames}
    straddlers: List[Dict[str, Any]] = []
    unassigned: List[Dict[str, Any]] = []
    crossing_count = 0
    for instance in instances:
        entry = dict(instance)
        bbox = entry.get("bbox")
        if not bbox or len(bbox) < 4:
            entry["unassigned_reason"] = "no_bbox"
            unassigned.append(entry)
            continue
        verdict = assign_bbox(bbox, frames)
        if verdict["kind"] == "assigned":
            if verdict["crossing_frame_ids"]:
                entry["crossing_frame_ids"] = verdict["crossing_frame_ids"]
                crossing_count += 1
            by_sheet[verdict["frame"].sheet_id].append(entry)
        elif verdict["kind"] == "straddler":
            entry["candidate_frame_ids"] = verdict["candidate_frame_ids"]
            straddlers.append(entry)
        else:
            entry["unassigned_reason"] = "outside_all_frames"
            unassigned.append(entry)

    total = len(instances)
    assigned = sum(len(items) for items in by_sheet.values())
    parent_page: Dict[str, str] = {}
    for sheet_id, items in by_sheet.items():
        for item in items:
            parent_page[str(item["instance_id"])] = sheet_id
    parent_child_mismatch = sum(
        1
        for sheet_id, items in by_sheet.items()
        for item in items
        if item.get("parent_instance_id")
        and parent_page.get(str(item["parent_instance_id"]), sheet_id) != sheet_id
    )
    return {
        "frames": list(frames),
        "by_sheet": by_sheet,
        "straddlers": straddlers,
        "unassigned": unassigned,
        "metrics": {
            "total_instances": total,
            "assigned_instances": assigned,
            "straddler_instances": len(straddlers),
            "unassigned_instances": len(unassigned),
            "crossing_assigned_instances": crossing_count,
            "parent_child_page_mismatch": parent_child_mismatch,
            "per_sheet_counts": {
                sheet_id: len(items) for sheet_id, items in by_sheet.items()
            },
        },
        "gate": compute_gate_metric(
            total,
            assigned,
            pass_threshold=pass_threshold,
            warn_threshold=warn_threshold,
        ),
    }


def aggregate_bucket(entries: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """按类型/图层聚合一个桶（未归属桶是一等公民，需要可读统计）。"""

    by_type = Counter(str(entry.get("dxf") or "<unknown>") for entry in entries)
    by_layer = Counter(str(entry.get("layer") or "<unknown>") for entry in entries)
    by_reason = Counter(
        str(entry.get("unassigned_reason") or "") for entry in entries
    )
    result = {
        "count": len(entries),
        "by_type": dict(by_type.most_common()),
        "by_layer": dict(by_layer.most_common()),
    }
    if any(by_reason):
        result["by_reason"] = {key: value for key, value in by_reason.items() if key}
    return result


# ---------------------------------------------------------------------------
# 数据加载：documents 层图框 + CAD-IR occurrences + raw 补充
# ---------------------------------------------------------------------------


def _parse_scale_factor(scale_text: Any) -> Optional[float]:
    match = re.search(r"1\s*[:：]\s*(\d+(?:\.\d+)?)", str(scale_text or ""))
    if not match:
        return None
    factor = float(match.group(1))
    return factor if factor > 0 else None


def sheet_local_mm(
    bbox: Optional[Sequence[float]], frame: SheetFrame
) -> Optional[List[float]]:
    """世界坐标 bbox → 页内图纸毫米坐标（原点=图框左下角，除以出图比例）。"""

    if not bbox or len(bbox) < 4 or not frame.scale_factor:
        return None
    origin_x, origin_y = frame.bbox[0], frame.bbox[1]
    factor = frame.scale_factor
    return [
        round((bbox[0] - origin_x) / factor, 2),
        round((bbox[1] - origin_y) / factor, 2),
        round((bbox[2] - origin_x) / factor, 2),
        round((bbox[3] - origin_y) / factor, 2),
    ]


def load_sheet_frames(documents_path: Union[str, Path]) -> Tuple[List[SheetFrame], List[Dict[str, Any]]]:
    """Load Sheet records with usable bboxes; also report frames without one."""

    frames: List[SheetFrame] = []
    skipped: List[Dict[str, Any]] = []
    channels = _view_channels_by_sheet(Path(documents_path))
    for record in _read_jsonl(documents_path):
        if record.get("object_type") != "Sheet":
            continue
        bbox = record.get("bbox")
        if not bbox or len(bbox) < 4:
            skipped.append(
                {
                    "sheet_id": record.get("sheet_id"),
                    "drawing_number": record.get("drawing_number"),
                    "reason": "no_bbox",
                }
            )
            continue
        frames.append(
            SheetFrame(
                sheet_id=str(record.get("sheet_id") or ""),
                drawing_number=str(record.get("drawing_number") or ""),
                title=str(record.get("title") or ""),
                bbox=(float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])),
                scale_factor=_sheet_plot_scale(record),
                title_block_drawing_number=(
                    str(record.get("title_block_drawing_number") or "") or None
                ),
                title_block_refs=(
                    record.get("title_block_refs")
                    if isinstance(record.get("title_block_refs"), Mapping)
                    else None
                ),
                view_channels=channels.get(str(record.get("sheet_id") or ""), ()),
            )
        )
    return frames, skipped


def _view_channels_by_sheet(documents_path: Path) -> Dict[str, Tuple[str, ...]]:
    """图名开出的通道存在 sheet_contexts.jsonl 里，与 Sheet 记录同目录。"""

    contexts = documents_path.parent / "sheet_contexts.jsonl"
    if not contexts.is_file():
        return {}
    result: Dict[str, Tuple[str, ...]] = {}
    for record in _read_jsonl(contexts):
        if record.get("object_type") != "SheetContext":
            continue
        sheet_id = str(record.get("sheet_id") or "")
        raw = record.get("view_channels")
        if not sheet_id or not isinstance(raw, (list, tuple)):
            continue
        result[sheet_id] = tuple(str(item) for item in raw if str(item))
    return result


def _sheet_plot_scale(record: Mapping[str, Any]) -> Optional[float]:
    """World units per paper mm, for turning a world bbox into page mm.

    A frame that measured itself against a standard paper format states this
    outright. Otherwise it has to be read out of the title block's stated
    drawing scale, which is the same number only when the sheet is plotted at
    the scale its content is drawn at.
    """

    plot_scale = record.get("plot_scale")
    if isinstance(plot_scale, (int, float)) and plot_scale > 0:
        return float(plot_scale)
    return _parse_scale_factor(record.get("scale"))


def load_entity_catalog(cad_ir_root: Union[str, Path]) -> Dict[str, Dict[str, Any]]:
    """handle → {dxf, layer, block_name?, definition_ref?} from objects.jsonl."""

    root = Path(cad_ir_root)
    block_names: Dict[str, str] = {}
    catalog: Dict[str, Dict[str, Any]] = {}
    for record in _read_jsonl(root / "objects.jsonl"):
        object_type = record.get("object_type")
        handle = str(record.get("handle") or "")
        if not handle:
            continue
        if object_type == "block":
            block_names[handle] = str(record.get("name") or "")
        elif object_type == "entity":
            entry: Dict[str, Any] = {
                "dxf": str(record.get("dxf") or ""),
                "layer": str(record.get("layer_name") or ""),
            }
            definition_ref = record.get("definition_ref")
            if definition_ref:
                entry["definition_ref"] = str(definition_ref)
            catalog[handle] = entry
    for entry in catalog.values():
        definition_ref = entry.get("definition_ref")
        if definition_ref and definition_ref.startswith("cad:"):
            entry["block_name"] = block_names.get(definition_ref[4:], "")
    return catalog


def load_transforms(cad_ir_root: Union[str, Path]) -> Dict[str, List[List[float]]]:
    return {
        str(record.get("transform_id") or ""): record.get("matrix")
        for record in _read_jsonl(Path(cad_ir_root) / "transforms.jsonl")
        if record.get("transform_id") and record.get("matrix")
    }


def load_instances(
    cad_ir_root: Union[str, Path],
    *,
    raw_export_path: Optional[Union[str, Path]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Load every occurrence as one instance record, raw-supplementing bboxes.

    Returns ``(instances, supplement_report)``. Instances carry:
    ``instance_id`` (occurrence_path), ``handle``, ``dxf``, ``layer``, ``bbox``,
    ``bbox_source`` (``occurrence`` | ``raw_supplement``), ``parent_instance_id``,
    ``root_space``, ``is_insert`` (+``block_name``/``definition_ref``), and
    ``source_ref`` for provenance.
    """

    root = Path(cad_ir_root)
    catalog = load_entity_catalog(root)
    raw_local_bboxes: Dict[str, List[float]] = {}
    supplement_report: Dict[str, Any] = {
        "raw_export_available": False,
        "supplemented": 0,
        "supplemented_by_type": {},
        "unsupplementable_by_type": {},
    }
    if raw_export_path is not None and Path(raw_export_path).is_file():
        supplement_report["raw_export_available"] = True
        raw_local_bboxes = _raw_local_bboxes(raw_export_path)

    transforms: Optional[Dict[str, List[List[float]]]] = None
    instances: List[Dict[str, Any]] = []
    supplemented_types: Counter = Counter()
    unsupplementable_types: Counter = Counter()
    for occurrence in _read_jsonl(root / "occurrences.jsonl"):
        object_ref = str(occurrence.get("object") or "")
        if not object_ref.startswith("cad:"):
            continue
        handle = object_ref[4:]
        meta = catalog.get(handle, {})
        instance: Dict[str, Any] = {
            "instance_id": str(occurrence.get("occurrence_path") or ""),
            "handle": handle,
            "dxf": meta.get("dxf") or "",
            "layer": meta.get("layer") or "",
            "root_space": occurrence.get("root_space"),
            "source_ref": {"object": object_ref, "occurrence_path": occurrence.get("occurrence_path")},
        }
        parent = occurrence.get("parent_occurrence")
        if parent:
            instance["parent_instance_id"] = str(parent).replace("occurrence:", "", 1)
        if meta.get("dxf") == "INSERT":
            instance["is_insert"] = True
            if meta.get("block_name"):
                instance["block_name"] = meta["block_name"]
            if meta.get("definition_ref"):
                instance["definition_ref"] = meta["definition_ref"]
        bbox = occurrence.get("bbox")
        if bbox and len(bbox) >= 4:
            instance["bbox"] = [float(value) for value in bbox[:4]]
            instance["bbox_source"] = "occurrence"
        else:
            local = raw_local_bboxes.get(handle)
            matrix = None
            if local is not None:
                if transforms is None:
                    transforms = load_transforms(root)
                matrix = transforms.get(str(occurrence.get("transform_ref") or ""))
            if local is not None and matrix is not None:
                instance["bbox"] = _transform_bbox(local, matrix)
                instance["bbox_source"] = "raw_supplement"
                supplemented_types[instance["dxf"] or "<unknown>"] += 1
            else:
                unsupplementable_types[instance["dxf"] or "<unknown>"] += 1
        instances.append(instance)
    supplement_report["supplemented"] = sum(supplemented_types.values())
    supplement_report["supplemented_by_type"] = dict(supplemented_types.most_common())
    supplement_report["unsupplementable_by_type"] = dict(
        unsupplementable_types.most_common()
    )
    return instances, supplement_report


# ---------------------------------------------------------------------------
# raw libredwg 局部几何 → 局部 bbox（occurrences 覆盖不到的类型）
# ---------------------------------------------------------------------------

_RAW_POINT_FIELDS = (
    "start",
    "end",
    "def_pt",
    "text_midpt",
    "xline1_pt",
    "xline2_pt",
    "clone_ins_pt",
    "ins_pt",
    "corner1",
    "corner2",
    "corner3",
    "corner4",
    "point",
)
_RAW_POINT_LIST_FIELDS = ("points", "fit_pts", "ctrl_pts")


def _raw_local_bboxes(raw_export_path: Union[str, Path]) -> Dict[str, List[float]]:
    """handle → 局部坐标 bbox。只为 occurrences 缺 bbox 的类型服务，尽量泛化。

    TCH_* 天正代理在 raw 中是 UNKNOWN_ENT（只有 preview 二进制流），无坐标字段，
    因此天然不在返回结果里——调用方将其归入 no_bbox 桶。
    """

    with Path(raw_export_path).open("r", encoding="utf-8") as handle_file:
        raw = json.load(handle_file)
    result: Dict[str, List[float]] = {}
    for item in raw.get("OBJECTS") or []:
        kind = item.get("entity")
        if not kind:
            continue
        handle = _raw_handle(item.get("handle"))
        if not handle:
            continue
        points = _raw_entity_points(item, kind)
        if not points:
            continue
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        result[handle] = [min(xs), min(ys), max(xs), max(ys)]
    return result


def _raw_entity_points(item: Mapping[str, Any], kind: str) -> List[Tuple[float, float]]:
    points: List[Tuple[float, float]] = []
    if kind in {"CIRCLE", "ARC"}:
        center = item.get("center")
        radius = item.get("radius")
        if center is not None and radius is not None:
            cx, cy = float(center[0]), float(center[1])
            r = float(radius)
            if kind == "CIRCLE":
                return [(cx - r, cy - r), (cx + r, cy + r)]
            return _arc_bbox_points(
                cx, cy, r, float(item.get("start_angle") or 0.0), float(item.get("end_angle") or 0.0)
            )
    if kind == "HATCH":
        for path in item.get("paths") or []:
            for seg in path.get("segs") or []:
                for key in ("first_endpoint", "second_endpoint", "center"):
                    value = seg.get(key)
                    if value is not None and len(value) >= 2:
                        points.append((float(value[0]), float(value[1])))
            for value in path.get("points") or []:
                if len(value) >= 2:
                    points.append((float(value[0]), float(value[1])))
            for node in path.get("polyline_paths") or []:
                value = node.get("point")
                if value is not None and len(value) >= 2:
                    points.append((float(value[0]), float(value[1])))
        return points
    for field in _RAW_POINT_FIELDS:
        value = item.get(field)
        if value is not None and isinstance(value, (list, tuple)) and len(value) >= 2:
            points.append((float(value[0]), float(value[1])))
    for field in _RAW_POINT_LIST_FIELDS:
        for value in item.get(field) or []:
            if isinstance(value, (list, tuple)) and len(value) >= 2:
                points.append((float(value[0]), float(value[1])))
    return points


def _arc_bbox_points(
    cx: float, cy: float, r: float, start_angle: float, end_angle: float
) -> List[Tuple[float, float]]:
    """精确圆弧 bbox：端点 + 落在弧段内的四个象限极值点。"""

    span = (end_angle - start_angle) % (2 * math.pi)
    if span == 0.0:
        span = 2 * math.pi
    points = [
        (cx + r * math.cos(start_angle), cy + r * math.sin(start_angle)),
        (cx + r * math.cos(start_angle + span), cy + r * math.sin(start_angle + span)),
    ]
    for quadrant in range(4):
        angle = quadrant * math.pi / 2.0
        if (angle - start_angle) % (2 * math.pi) <= span:
            points.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    return points


def _transform_bbox(bbox: Sequence[float], matrix: Sequence[Sequence[float]]) -> List[float]:
    corners = [
        (bbox[0], bbox[1]),
        (bbox[2], bbox[1]),
        (bbox[2], bbox[3]),
        (bbox[0], bbox[3]),
    ]
    xs, ys = [], []
    for x, y in corners:
        xs.append(matrix[0][0] * x + matrix[0][1] * y + matrix[0][3])
        ys.append(matrix[1][0] * x + matrix[1][1] * y + matrix[1][3])
    return [min(xs), min(ys), max(xs), max(ys)]


def _raw_handle(value: Any) -> Optional[str]:
    if isinstance(value, list) and value:
        return format(int(value[-1]), "X")
    if isinstance(value, str):
        return value
    return None


from cdm_ir.core.io import iter_jsonl_strict as _read_jsonl  # noqa: E402（IO 收敛到 core）


# ---------------------------------------------------------------------------
# 入口：跑完整切页并落盘
# ---------------------------------------------------------------------------


def partition_sheet_contents(
    *,
    documents_dir: Union[str, Path],
    cad_ir_root: Union[str, Path],
    raw_export_path: Optional[Union[str, Path]] = None,
    output_dir: Union[str, Path],
    pass_threshold: float = DEFAULT_PASS_THRESHOLD,
    warn_threshold: float = DEFAULT_WARN_THRESHOLD,
) -> Dict[str, Any]:
    """跑完整物理切页，落盘单页内容包与汇总，返回汇总 dict。

    - ``documents_dir``：documents 层输出目录（内含 documents.jsonl）。
    - ``cad_ir_root``：CAD-IR 目录（occurrences/objects/transforms.jsonl）。
    - ``raw_export_path``：raw libredwg.json；缺省时按 CAD-IR 目录名约定
      （``<name>-cad-ir`` → 同级 ``<name>/raw/libredwg.json``）自动探测。
    - ``output_dir``：写 ``sheet-package-<图号>.json`` × N + ``partition_summary.json``。
    """

    documents_dir = Path(documents_dir)
    cad_ir_root = Path(cad_ir_root)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if raw_export_path is None:
        raw_export_path = _default_raw_export_path(cad_ir_root)

    frames, skipped_frames = load_sheet_frames(documents_dir / "documents.jsonl")
    instances, supplement_report = load_instances(
        cad_ir_root, raw_export_path=raw_export_path
    )
    result = partition_instances(
        instances,
        frames,
        pass_threshold=pass_threshold,
        warn_threshold=warn_threshold,
    )

    frames_by_id = {frame.sheet_id: frame for frame in frames}
    package_files: Dict[str, str] = {}
    used_names: set = set()
    for sheet_id, entries in result["by_sheet"].items():
        frame = frames_by_id[sheet_id]
        file_name = _package_file_name(frame, used_names)
        used_names.add(file_name)
        package = _build_sheet_package(frame, entries)
        with (output_dir / file_name).open("w", encoding="utf-8") as handle:
            json.dump(package, handle, ensure_ascii=False, indent=2)
        package_files[sheet_id] = file_name

    retired_packages = _retire_stale_packages(output_dir, used_names)

    per_sheet_summary = []
    for frame in frames:
        entries = result["by_sheet"][frame.sheet_id]
        per_sheet_summary.append(
            {
                "sheet_id": frame.sheet_id,
                "drawing_number": frame.drawing_number,
                "title": frame.title,
                "entity_count": len(entries),
                "package_file": package_files[frame.sheet_id],
            }
        )

    summary = {
        "schema_version": "0.1.0",
        "object_type": "SheetContentPartitionSummary",
        "inputs": {
            "documents_dir": str(documents_dir),
            "cad_ir_root": str(cad_ir_root),
            "raw_export_path": str(raw_export_path) if raw_export_path else None,
        },
        "frame_count": len(frames),
        "frames_without_bbox": skipped_frames,
        "retired_packages": retired_packages,
        "metrics": result["metrics"],
        "gate": result["gate"],
        "raw_supplement": supplement_report,
        "sheets": per_sheet_summary,
        "straddlers": {
            "count": len(result["straddlers"]),
            "aggregate": aggregate_bucket(result["straddlers"]),
            "items": [
                _instance_ref(entry, extra=("candidate_frame_ids",))
                for entry in result["straddlers"]
            ],
        },
        "unassigned": {
            "count": len(result["unassigned"]),
            "aggregate": aggregate_bucket(result["unassigned"]),
            "items": [
                _instance_ref(entry, extra=("unassigned_reason",))
                for entry in result["unassigned"]
            ],
        },
    }
    with (output_dir / "partition_summary.json").open("w", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2)

    summary["assignment_by_instance"] = {
        str(entry["instance_id"]): sheet_id
        for sheet_id, entries in result["by_sheet"].items()
        for entry in entries
    }
    summary["unassigned_items"] = [
        _instance_ref(entry, extra=("unassigned_reason",))
        for entry in result["unassigned"]
    ]
    return summary


def default_raw_export_path(cad_ir_root: Path) -> Optional[Path]:
    """CAD-IR 目录的兄弟 raw 导出：``<name>-cad-ir`` → ``<name>/raw/libredwg.json``。

    命名约定命中时始终返回候选路径（文件可以还不存在），供切页与增量指纹共用。
    """

    name = cad_ir_root.name
    if name.endswith("-cad-ir"):
        return cad_ir_root.parent / name[: -len("-cad-ir")] / "raw" / "libredwg.json"
    return None


def raw_libredwg_candidates(*roots: Optional[Union[str, Path]]) -> tuple[Path, ...]:
    """Deduplicate raw LibreDWG export candidates from parser / CAD-IR roots."""

    seen: set[str] = set()
    paths: list[Path] = []
    for root in roots:
        if root is None:
            continue
        candidate_root = Path(root)
        extras: list[Optional[Path]] = []
        if candidate_root.suffix == ".json":
            extras.append(candidate_root)
        elif candidate_root.name.endswith("-cad-ir"):
            extras.append(default_raw_export_path(candidate_root))
        else:
            extras.append(candidate_root / "raw" / "libredwg.json")
            extras.append(default_raw_export_path(candidate_root))
        for candidate in extras:
            if candidate is None:
                continue
            key = str(candidate)
            if key in seen:
                continue
            seen.add(key)
            paths.append(candidate)
    return tuple(paths)


def first_existing_raw_libredwg(
    *roots: Optional[Union[str, Path]],
) -> Optional[Path]:
    """Return the first readable raw LibreDWG export among the candidate roots."""

    for path in raw_libredwg_candidates(*roots):
        if path.is_file():
            return path
    return None


def _default_raw_export_path(cad_ir_root: Path) -> Optional[Path]:
    candidate = default_raw_export_path(cad_ir_root)
    if candidate is not None and candidate.is_file():
        return candidate
    return None


def _build_sheet_package(frame: SheetFrame, entries: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    block_refs: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        if entry.get("is_insert"):
            key = str(entry.get("definition_ref") or entry.get("block_name") or "")
            if not key:
                continue
            ref = block_refs.setdefault(
                key,
                {
                    "definition_ref": entry.get("definition_ref"),
                    "block_name": entry.get("block_name"),
                    "insert_count": 0,
                },
            )
            ref["insert_count"] += 1
    return {
        "schema_version": "0.1.0",
        "object_type": "SheetContentPackage",
        "sheet_id": frame.sheet_id,
        "drawing_number": frame.drawing_number,
        "title_block_drawing_number": frame.title_block_drawing_number,
        "title_block_refs": frame.title_block_refs,
        "title": frame.title,
        "view_channels": list(frame.view_channels),
        "frame_bbox": list(frame.bbox),
        "scale_factor": frame.scale_factor,
        "sheet_mm_size": (
            [
                round((frame.bbox[2] - frame.bbox[0]) / frame.scale_factor, 2),
                round((frame.bbox[3] - frame.bbox[1]) / frame.scale_factor, 2),
            ]
            if frame.scale_factor
            else None
        ),
        "entity_count": len(entries),
        "entity_types": dict(
            Counter(str(entry.get("dxf") or "<unknown>") for entry in entries).most_common()
        ),
        "block_definition_refs": sorted(
            block_refs.values(), key=lambda item: -item["insert_count"]
        ),
        "entities": [
            {
                **_instance_ref(
                    entry,
                    extra=(
                        "parent_instance_id",
                        "is_insert",
                        "block_name",
                        "definition_ref",
                        "crossing_frame_ids",
                    ),
                ),
                **(
                    {"bbox_sheet_mm": local}
                    if (local := sheet_local_mm(entry.get("bbox"), frame))
                    else {}
                ),
            }
            for entry in entries
        ],
    }


def _instance_ref(
    entry: Mapping[str, Any], *, extra: Sequence[str] = ()
) -> Dict[str, Any]:
    result = {
        "instance_id": entry.get("instance_id"),
        "handle": entry.get("handle"),
        "dxf": entry.get("dxf"),
        "layer": entry.get("layer"),
        "bbox": entry.get("bbox"),
        "bbox_source": entry.get("bbox_source"),
        "source_ref": entry.get("source_ref"),
    }
    for key in extra:
        if entry.get(key) is not None:
            result[key] = entry[key]
    return {key: value for key, value in result.items() if value is not None}


def _retire_stale_packages(output_dir: Path, written: Iterable[str]) -> List[str]:
    """Delete packages this run did not write.

    The package file is named after the sheet's drawing number, so a change in
    how that number is spelled renames every file and leaves the previous run's
    set beside the new one. Nothing downstream can tell the two apart -- the
    intake catalog enumerates the directory, so both halves are admitted and the
    project reports twice as many sheets as the drawing holds.
    """

    keep = set(written)
    retired: List[str] = []
    for path in sorted(output_dir.glob(f"{SHEET_PACKAGE_PREFIX}*.json")):
        if path.name in keep or not path.is_file():
            continue
        path.unlink()
        retired.append(path.name)
    return retired


def _package_file_name(frame: SheetFrame, used: set) -> str:
    token = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", frame.drawing_number or "")
    if not token:
        token = frame.sheet_id.rsplit(":", 1)[-1]
    name = f"{SHEET_PACKAGE_PREFIX}{token}.json"
    if name in used:
        tail = frame.sheet_id.rsplit(":", 1)[-1]
        name = f"{SHEET_PACKAGE_PREFIX}{token}-{tail}.json"
    return name


# ---------------------------------------------------------------------------
# 构造用例自检（python -m cdm_ir.documents.partition --selftest）
# ---------------------------------------------------------------------------


def _run_selftest() -> List[Tuple[str, bool, str]]:
    """构造用例：嵌套框先深后浅、压线仲裁、框外实体、空框、无坐标实体。"""

    outer = SheetFrame("sheet:outer", "P1", "大框", (0.0, 0.0, 100.0, 100.0))
    inner = SheetFrame("sheet:inner", "P1a", "详图小框（嵌套）", (10.0, 10.0, 40.0, 40.0))
    east = SheetFrame("sheet:east", "P2", "东侧框", (120.0, 0.0, 220.0, 100.0))
    empty = SheetFrame("sheet:empty", "P3", "空框", (300.0, 0.0, 400.0, 100.0))
    frames = [outer, inner, east, empty]

    instances = [
        # 1. 中心在嵌套小框内 → 判给面积最小的 inner（先深后浅）
        {"instance_id": "i-nested", "dxf": "LINE", "layer": "L1", "bbox": [12, 12, 20, 20]},
        # 2. 中心在大框内、小框外 → 判给 outer
        {"instance_id": "i-outer", "dxf": "LINE", "layer": "L1", "bbox": [60, 60, 80, 80]},
        # 3. 中心在 outer 内但 bbox 压到 east → 正常判 outer + crossing 记录
        {"instance_id": "i-crossing", "dxf": "TEXT", "layer": "L2", "bbox": [60, 40, 125, 60]},
        # 4. 中心恰在两框之间的缝隙、bbox 与 east 相交 → straddler
        {"instance_id": "i-straddle", "dxf": "TEXT", "layer": "L2", "bbox": [101, 40, 135, 60]},
        # 5. 完全在所有框之外 → unassigned/outside_all_frames
        {"instance_id": "i-outside", "dxf": "POINT", "layer": "L3", "bbox": [-50, -50, -40, -40]},
        # 6. 无坐标 → unassigned/no_bbox
        {"instance_id": "i-nobbox", "dxf": "TCH_AXIS_LABEL", "layer": "L4"},
        # 7. 中心正好落在 inner 边界上 → 闭区间包含，仍判 inner
        {"instance_id": "i-onedge", "dxf": "LINE", "layer": "L1", "bbox": [30, 38, 50, 42]},
    ]
    result = partition_instances(instances, frames, pass_threshold=0.9, warn_threshold=0.5)
    by_sheet = {
        sheet_id: [entry["instance_id"] for entry in entries]
        for sheet_id, entries in result["by_sheet"].items()
    }

    checks: List[Tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str) -> None:
        checks.append((name, condition, detail))

    check("嵌套框先深后浅", "i-nested" in by_sheet["sheet:inner"], str(by_sheet["sheet:inner"]))
    check("大框正常归属", "i-outer" in by_sheet["sheet:outer"], str(by_sheet["sheet:outer"]))
    crossing = next(
        (e for e in result["by_sheet"]["sheet:outer"] if e["instance_id"] == "i-crossing"),
        None,
    )
    check(
        "压线但中心唯一→正常判页+crossing",
        crossing is not None and crossing.get("crossing_frame_ids") == ["sheet:east"],
        str(crossing),
    )
    straddle_ids = [entry["instance_id"] for entry in result["straddlers"]]
    straddle = result["straddlers"][0] if result["straddlers"] else {}
    check(
        "中心框外+bbox相交→straddler",
        straddle_ids == ["i-straddle"]
        and straddle.get("candidate_frame_ids") == ["sheet:east"],
        str(straddle_ids),
    )
    reasons = {
        entry["instance_id"]: entry["unassigned_reason"] for entry in result["unassigned"]
    }
    check(
        "框外实体→unassigned",
        reasons.get("i-outside") == "outside_all_frames",
        str(reasons),
    )
    check("无坐标→no_bbox 桶", reasons.get("i-nobbox") == "no_bbox", str(reasons))
    check(
        "边界点闭区间归属",
        "i-onedge" in by_sheet["sheet:inner"],
        str(by_sheet["sheet:inner"]),
    )
    check("空框实体数为 0", by_sheet["sheet:empty"] == [], str(by_sheet["sheet:empty"]))
    metrics = result["metrics"]
    check(
        "覆盖率指标自洽",
        metrics["total_instances"] == 7
        and metrics["assigned_instances"] == 4
        and metrics["straddler_instances"] == 1
        and metrics["unassigned_instances"] == 2,
        str(metrics),
    )
    gate = result["gate"]
    check(
        "闸门阈值分级（4/7≈0.571→warn）",
        gate["status"] == "warn" and abs(gate["assigned_ratio"] - 4 / 7) < 1e-4,
        str(gate),
    )
    check(
        "闸门 fail 分支",
        compute_gate_metric(10, 3)["status"] == "fail"
        and compute_gate_metric(10, 10)["status"] == "pass"
        and compute_gate_metric(0, 0)["status"] == "fail",
        "",
    )
    return checks


def _main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="单页内容包物理切页")
    parser.add_argument("--selftest", action="store_true", help="跑构造用例自检")
    parser.add_argument("--documents-dir", help="documents 层目录（含 documents.jsonl）")
    parser.add_argument("--cad-ir-root", help="CAD-IR 目录")
    parser.add_argument("--raw-export", help="raw libredwg.json 路径（缺省自动探测）")
    parser.add_argument("--output-dir", help="内容包输出目录")
    parser.add_argument("--pass-threshold", type=float, default=DEFAULT_PASS_THRESHOLD)
    parser.add_argument("--warn-threshold", type=float, default=DEFAULT_WARN_THRESHOLD)
    args = parser.parse_args()

    if args.selftest:
        checks = _run_selftest()
        failed = [item for item in checks if not item[1]]
        for name, ok, detail in checks:
            print(f"[{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  详情: {detail}"))
        print(f"selftest: {len(checks) - len(failed)}/{len(checks)} passed")
        return 1 if failed else 0

    if not (args.documents_dir and args.cad_ir_root and args.output_dir):
        parser.error("非 --selftest 模式需要 --documents-dir/--cad-ir-root/--output-dir")
    summary = partition_sheet_contents(
        documents_dir=args.documents_dir,
        cad_ir_root=args.cad_ir_root,
        raw_export_path=args.raw_export,
        output_dir=args.output_dir,
        pass_threshold=args.pass_threshold,
        warn_threshold=args.warn_threshold,
    )
    gate = summary["gate"]
    print(
        f"frames={summary['frame_count']} total={gate['total_instances']} "
        f"assigned={gate['assigned_instances']} ratio={gate['assigned_ratio']:.4f} "
        f"gate={gate['status']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
