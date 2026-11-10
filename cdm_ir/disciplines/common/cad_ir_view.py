"""从 CAD-IR 抽出一页里的字、线、弧、圆。图层名只是编码。"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.documents.partition import first_existing_raw_libredwg, load_instances
from cdm_ir.primitives.annotation_analyzer import resolve_polarity
from cdm_ir.primitives.leaders import ViewLine
from cdm_ir.evidence.bulge_normalize import (
    bulge_arc_ends,
    closed_lwpolyline_circle,
    closed_lwpolyline_circle_local,
    polyline_vertex_nodes,
)
from cdm_ir.primitives.line_kind import line_kind
from cdm_ir.primitives.view_collect import (
    fill_missing_occurrence_bboxes,
    geometry_world_bbox,
)

from .physical_evidence import physical_segment_key, physical_text_key

TEXT_DXF = {"TEXT", "MTEXT", "ATTRIB"}
PATH_DXF = {"LINE", "LWPOLYLINE", "POLYLINE", "ARC"}
_SCALE_RE = re.compile(r"1\s*[:：]\s*(\d+(?:\.\d+)?)")

WALL_MIN_GAP = 80.0
WALL_MAX_GAP = 600.0
WALL_MIN_LENGTH = 400.0
WINDOW_MIN_LENGTH = 400.0
WINDOW_MAX_LENGTH = 6000.0
#: 平开门扇：两根等长射线夹约 1/4 圆，与 ARC 开启弧同构。
#: 长度用图纸毫米，再乘本页比例；不要写死世界 2400。
DOOR_RAY_PAPER_MIN_MM = 4.0
DOOR_RAY_PAPER_MAX_MM = 80.0
DOOR_RAY_DEG = (70.0, 110.0)
#: 缺比例时按常见平面 1:100，只给无 context 的调用。
_DOOR_RAY_DEFAULT_SCALE = 100.0
#: 短边再长就不是灯具/开关块，是图框或外参。
MAX_DEVICE_SYMBOL_SIDE = 2500.0
PARALLEL_DOT = 0.98
LEADER_TEXT_TOL = 400.0
LEADER_MIN_LENGTH = 80.0
LEADER_MAX_LENGTH = 20000.0
CELL = 2000.0


@dataclass
class CadIrBundle:
    root: Path
    objects: list[dict[str, Any]]
    objects_by_ref: dict[str, dict[str, Any]]
    occurrences: list[dict[str, Any]]
    occurrences_by_object: dict[str, list[dict[str, Any]]]
    children_by_parent: dict[str, list[dict[str, Any]]]
    geometries: dict[str, dict[str, Any]]
    transforms: dict[str, Any]


@dataclass(frozen=True)
class ViewPath:
    start: tuple[float, float]
    end: tuple[float, float]
    layer_leaf: str
    linetype: str
    dxf: str
    source_record_id: str
    occurrence_id: str
    cad_object_ref: str | None = None
    geometry_ref: str | None = None
    handle: str = ""
    points: tuple[tuple[float, float], ...] = ()
    closed: bool | None = None

    @property
    def stroke(self) -> str:
        return line_kind(self.linetype, self.layer_leaf)

    def as_segment(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
            "layer": self.layer_leaf,
            "linetype": self.linetype,
            "stroke": self.stroke,
            "source_record_id": self.source_record_id,
            "occurrence_id": self.occurrence_id,
        }

    def as_view_line(self) -> ViewLine:
        return ViewLine(
            handle=self.handle,
            layer_leaf=self.layer_leaf,
            start=self.start,
            end=self.end,
            source_record_id=self.source_record_id,
            occurrence_id=self.occurrence_id,
            cad_object_ref=self.cad_object_ref,
            geometry_ref=self.geometry_ref,
            points=self.points or (self.start, self.end),
        )


def load_cad_ir(cad_ir_root: str | Path) -> CadIrBundle:
    root = Path(cad_ir_root).expanduser().resolve()
    objects = [item for item in _read_jsonl(root / "objects.jsonl")]
    occurrences = [item for item in _read_jsonl(root / "occurrences.jsonl")]
    geometries = {
        str(item["geometry_id"]): item
        for item in _read_jsonl(root / "geometries.jsonl")
        if item.get("geometry_id")
    }
    transforms = {
        str(item["transform_id"]): item.get("matrix")
        for item in _read_jsonl(root / "transforms.jsonl")
        if item.get("transform_id")
    }
    occurrences = supplement_occurrence_bboxes(
        occurrences,
        cad_ir_root=root,
        objects=objects,
        geometries=geometries,
        transforms=transforms,
    )
    objects_by_ref = {
        str(item["source_id"]): item for item in objects if item.get("source_id")
    }
    occurrences_by_object: dict[str, list[dict[str, Any]]] = defaultdict(list)
    children_by_parent: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for occurrence in occurrences:
        occurrences_by_object[str(occurrence.get("object") or "")].append(occurrence)
        parent = occurrence.get("parent_occurrence") or occurrence.get("parent_occurrence_ref")
        if parent:
            key = str(parent)
            children_by_parent[key].append(occurrence)
            if key.startswith("occurrence:"):
                children_by_parent[key[len("occurrence:") :]].append(occurrence)
    return CadIrBundle(
        root=root,
        objects=objects,
        objects_by_ref=objects_by_ref,
        occurrences=occurrences,
        occurrences_by_object=dict(occurrences_by_object),
        children_by_parent=dict(children_by_parent),
        geometries=geometries,
        transforms=transforms,
    )


def supplement_occurrence_bboxes(
    occurrences: Sequence[Mapping[str, Any]],
    *,
    cad_ir_root: str | Path,
    objects: Sequence[Mapping[str, Any]] = (),
    geometries: Mapping[str, Mapping[str, Any]] | None = None,
    transforms: Mapping[str, Any] | None = None,
    use_raw: bool | None = None,
) -> list[dict[str, Any]]:
    """缺 bbox 时：强制 raw 则先读 raw（世界盒），再对圆/弧/样条用几何估。"""

    objects_by_ref = {
        str(item.get("source_id")): item for item in objects if item.get("source_id")
    }
    filled = [item if isinstance(item, dict) else dict(item) for item in occurrences]
    want_raw = use_raw
    if want_raw is None:
        want_raw = any(
            not item.get("bbox")
            and str(
                (objects_by_ref.get(str(item.get("object") or "")) or {}).get("dxf") or ""
            )
            in TEXT_DXF
            for item in filled
        )
    if want_raw:
        raw_path = first_existing_raw_libredwg(cad_ir_root)
        if raw_path is not None:
            try:
                instances, _report = load_instances(cad_ir_root, raw_export_path=raw_path)
            except (OSError, ValueError, TypeError, KeyError):
                instances = []
            bbox_by_path = {
                str(instance.get("instance_id") or ""): instance.get("bbox")
                for instance in instances
                if instance.get("bbox")
            }
            for occurrence in filled:
                if occurrence.get("bbox"):
                    continue
                box = bbox_by_path.get(str(occurrence.get("occurrence_path") or ""))
                if box:
                    occurrence["bbox"] = list(box)
                    occurrence["bbox_source"] = "raw_supplement"
    if objects and geometries:
        fill_missing_occurrence_bboxes(
            filled,
            objects=objects,
            geometries=geometries,
            transforms=transforms or {},
        )
    return filled


def parse_scale(value: Any) -> float | None:
    if isinstance(value, (int, float)) and float(value) > 0:
        return float(value)
    match = _SCALE_RE.search(str(value or ""))
    if not match:
        return None
    factor = float(match.group(1))
    return factor if factor > 0 else None


def view_texts(
    bundle: CadIrBundle,
    context: Mapping[str, Any],
    *,
    revision_key: str,
    presenter_sheet: Any = None,
) -> list[dict[str, Any]]:
    if presenter_sheet is not None:
        from cdm_ir.evidence.compat import texts_from_sheet

        return texts_from_sheet(presenter_sheet)
    view_bbox = _bbox(context.get("bbox"))
    if view_bbox is None:
        return []
    result: list[dict[str, Any]] = []
    for source in bundle.objects:
        if source.get("dxf") not in TEXT_DXF:
            continue
        value = str(source.get("text") or source.get("text_value") or "").strip()
        if not value:
            continue
        for occurrence in bundle.occurrences_by_object.get(str(source.get("source_id") or ""), ()):
            box = _bbox(occurrence.get("bbox"))
            if box is None or not _center_in_bbox(box, view_bbox):
                continue
            result.append(
                {
                    "value": value,
                    "center": ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0),
                    "center_local": ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0),
                    "bbox": box,
                    "handle": str(source.get("handle") or ""),
                    "source_record_id": _source_record_id(revision_key, source.get("handle")),
                    "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or ''}",
                    "cad_object_ref": source.get("source_id"),
                    "layer_name": source.get("layer_name"),
                    "height": source.get("height") or source.get("text_height"),
                }
            )
    return result


def view_paths(
    bundle: CadIrBundle,
    context: Mapping[str, Any],
    *,
    revision_key: str,
    include_arcs: bool = True,
    presenter_sheet: Any = None,
) -> list[ViewPath]:
    if presenter_sheet is not None:
        from cdm_ir.evidence.compat import paths_from_sheet

        return paths_from_sheet(presenter_sheet, include_arcs=include_arcs)
    view_bbox = _bbox(context.get("bbox"))
    if view_bbox is None:
        return []
    result: list[ViewPath] = []
    for source in bundle.objects:
        dxf = str(source.get("dxf") or "")
        if dxf not in PATH_DXF:
            continue
        if dxf == "ARC" and not include_arcs:
            continue
        geometry = bundle.geometries.get(str(source.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        if dxf in {"LWPOLYLINE", "POLYLINE"} and _closed_lwpolyline_circle_local(data) is not None:
            # 两点 bulge=1 的闭合圆是索引圈，直径弦不是窗扇。
            continue
        local_points = _path_points(dxf, data)
        if len(local_points) < 2:
            continue
        layer_name = str(source.get("layer_name") or "")
        layer_leaf = layer_name.rsplit("$", 1)[-1]
        linetype = str(source.get("linetype") or source.get("linetype_name") or "")
        for occurrence in bundle.occurrences_by_object.get(str(source.get("source_id") or ""), ()):
            box = _bbox(occurrence.get("bbox"))
            if box is None or not _center_in_bbox(box, view_bbox):
                continue
            matrix = bundle.transforms.get(str(occurrence.get("transform_ref") or ""))
            world = [_apply_matrix(point, matrix) for point in local_points]
            polyline_closed = (
                bool(data.get("closed"))
                if dxf in {"LWPOLYLINE", "POLYLINE"}
                else None
            )
            for start, end, pts in _view_path_spans(
                world, closed=bool(polyline_closed)
            ):
                result.append(
                    ViewPath(
                        start=start,
                        end=end,
                        layer_leaf=layer_leaf,
                        linetype=linetype,
                        dxf=dxf,
                        source_record_id=_source_record_id(revision_key, source.get("handle")),
                        occurrence_id=f"occurrence:{occurrence.get('occurrence_path') or ''}",
                        cad_object_ref=source.get("source_id"),
                        geometry_ref=source.get("geometry_ref"),
                        handle=str(source.get("handle") or ""),
                        points=pts,
                        closed=polyline_closed,
                    )
                )
    return result


def view_arcs(
    bundle: CadIrBundle,
    context: Mapping[str, Any],
    *,
    revision_key: str,
    presenter_sheet: Any = None,
) -> list[dict[str, Any]]:
    if presenter_sheet is not None:
        from cdm_ir.evidence.compat import arcs_from_sheet

        return arcs_from_sheet(presenter_sheet)
    view_bbox = _bbox(context.get("bbox"))
    if view_bbox is None:
        return []
    result: list[dict[str, Any]] = []
    for source in bundle.objects:
        if source.get("dxf") != "ARC":
            continue
        geometry = bundle.geometries.get(str(source.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        local = _arc_ends(data)
        if local is None:
            continue
        for occurrence in bundle.occurrences_by_object.get(str(source.get("source_id") or ""), ()):
            box = _bbox(occurrence.get("bbox"))
            if box is None or not _center_in_bbox(box, view_bbox):
                continue
            matrix = bundle.transforms.get(str(occurrence.get("transform_ref") or ""))
            hinge = _apply_matrix(local["center"], matrix)
            leaf = _apply_matrix(local["start"], matrix)
            swing = _apply_matrix(local["end"], matrix)
            radial_ends = _ordered_radial_ends(
                (leaf[0], leaf[1]),
                (swing[0], swing[1]),
            )
            world_radius = 0.5 * (
                _length((hinge[0], hinge[1]), radial_ends[0])
                + _length((hinge[0], hinge[1]), radial_ends[1])
            )
            result.append(
                {
                    "kind": "door_arc",
                    "hinge": (hinge[0], hinge[1]),
                    # ARC 起终点不能证明哪根径向线是关闭扇边。
                    # 旧字段只作兼容别名；宿主求解必须遍历 radial_ends。
                    "leaf_end": radial_ends[0],
                    "swing_end": radial_ends[1],
                    "radial_ends": radial_ends,
                    "center": (hinge[0], hinge[1]),
                    "radius": world_radius,
                    "span_deg": local["span_deg"],
                    "source_record_id": _source_record_id(revision_key, source.get("handle")),
                    "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or ''}",
                    "cad_object_ref": source.get("source_id"),
                }
            )
    return result


def view_bulge_arcs(
    bundle: CadIrBundle,
    context: Mapping[str, Any],
    *,
    revision_key: str,
    presenter_sheet: Any = None,
) -> list[dict[str, Any]]:
    """开口多段线的凸度段也是圆弧。闭合云线/圆角框不是门扇。"""

    if presenter_sheet is not None:
        # PresenterView.arcs() 已含开口 bulge 弧，避免再解一次。
        return []
    view_bbox = _bbox(context.get("bbox"))
    if view_bbox is None:
        return []
    result: list[dict[str, Any]] = []
    for source in bundle.objects:
        dxf = str(source.get("dxf") or "")
        if dxf not in {"LWPOLYLINE", "POLYLINE"}:
            continue
        geometry = bundle.geometries.get(str(source.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping) or data.get("closed"):
            continue
        nodes = _polyline_vertex_nodes(data)
        if len(nodes) < 2:
            continue
        for occurrence in bundle.occurrences_by_object.get(str(source.get("source_id") or ""), ()):
            box = _bbox(occurrence.get("bbox"))
            if box is None or not _center_in_bbox(box, view_bbox):
                continue
            matrix = bundle.transforms.get(str(occurrence.get("transform_ref") or ""))
            world_nodes = [
                (_apply_matrix(point, matrix), bulge) for point, bulge in nodes
            ]
            count = len(world_nodes)
            for index in range(count - 1):
                start, bulge = world_nodes[index]
                end = world_nodes[index + 1][0]
                local = _bulge_arc_ends((start[0], start[1]), (end[0], end[1]), bulge)
                if local is None:
                    continue
                hinge = local["center"]
                radial_ends = _ordered_radial_ends(local["start"], local["end"])
                result.append(
                    {
                        "kind": "door_arc",
                        "hinge": hinge,
                        "leaf_end": radial_ends[0],
                        "swing_end": radial_ends[1],
                        "radial_ends": radial_ends,
                        "center": hinge,
                        "radius": local["radius"],
                        "span_deg": local["span_deg"],
                        "source_record_id": _source_record_id(
                            revision_key, source.get("handle")
                        ),
                        "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or ''}",
                        "cad_object_ref": source.get("source_id"),
                    }
                )
    return result


def view_circles(
    bundle: CadIrBundle,
    context: Mapping[str, Any],
    *,
    revision_key: str,
    presenter_sheet: Any = None,
) -> list[dict[str, Any]]:
    if presenter_sheet is not None:
        from cdm_ir.evidence.compat import circles_from_sheet
        from cdm_ir.primitives.coords import parse_sheet_scale

        scale = parse_sheet_scale(context) if context.get("scale") else presenter_sheet.scale_denom
        return circles_from_sheet(presenter_sheet, paper_scale=scale)
    view_bbox = _bbox(context.get("bbox"))
    if view_bbox is None:
        return []
    result: list[dict[str, Any]] = []
    for source in bundle.objects:
        dxf = str(source.get("dxf") or "")
        geometry = bundle.geometries.get(str(source.get("geometry_ref") or ""), {})
        data = geometry.get("data") if isinstance(geometry, Mapping) else None
        if not isinstance(data, Mapping):
            continue
        native_circle = dxf == "CIRCLE"
        polyline_circle = (
            dxf in {"LWPOLYLINE", "POLYLINE"}
            and _closed_lwpolyline_circle_local(data) is not None
        )
        if not native_circle and not polyline_circle:
            continue
        center = data.get("center")
        radius = data.get("radius")
        radius_value: float | None = None
        if native_circle:
            if not _point_like(center) or radius is None:
                continue
            try:
                radius_value = float(radius)
            except (TypeError, ValueError):
                continue
            if radius_value <= 0:
                continue
        for occurrence in bundle.occurrences_by_object.get(str(source.get("source_id") or ""), ()):
            box = _bbox(occurrence.get("bbox"))
            if box is None or not _center_in_bbox(box, view_bbox):
                continue
            matrix = bundle.transforms.get(str(occurrence.get("transform_ref") or ""))
            if polyline_circle:
                world_circle = _closed_lwpolyline_circle(data, matrix)
                if world_circle is None:
                    continue
                world = world_circle["center"]
                radius_value = float(world_circle["radius"])
            else:
                world = _apply_matrix(center, matrix)
            result.append(
                {
                    "center": (world[0], world[1]),
                    "center_local": (world[0], world[1]),
                    "radius": radius_value,
                    "bbox": box,
                    "graphic": ("circle",),
                    "signature": ("circle",),
                    "source_record_id": _source_record_id(revision_key, source.get("handle")),
                    "occurrence_id": f"occurrence:{occurrence.get('occurrence_path') or ''}",
                    "cad_object_ref": source.get("source_id"),
                }
            )
    return result


def view_insert_symbols(
    bundle: CadIrBundle,
    context: Mapping[str, Any],
    *,
    revision_key: str,
) -> list[dict[str, Any]]:
    view_bbox = _bbox(context.get("bbox"))
    if view_bbox is None:
        return []
    result: list[dict[str, Any]] = []
    for source in bundle.objects:
        if source.get("dxf") != "INSERT":
            continue
        for occurrence in bundle.occurrences_by_object.get(str(source.get("source_id") or ""), ()):
            box = _bbox(occurrence.get("bbox"))
            if box is None or not _center_in_bbox(box, view_bbox):
                continue
            path = str(occurrence.get("occurrence_path") or "")
            children = bundle.children_by_parent.get(path) or bundle.children_by_parent.get(
                f"occurrence:{path}", ()
            )
            width = abs(box[2] - box[0])
            height = abs(box[3] - box[1])
            if min(width, height) > MAX_DEVICE_SYMBOL_SIDE:
                continue
            tokens = _child_graphic_tokens(children, bundle)
            if not tokens:
                continue
            result.append(
                {
                    "center": ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0),
                    "center_local": ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0),
                    "bbox": box,
                    "graphic": tuple(sorted(tokens)),
                    "signature": tuple(sorted(tokens)),
                    "source_record_id": _source_record_id(revision_key, source.get("handle")),
                    "occurrence_id": f"occurrence:{path}",
                    "cad_object_ref": source.get("source_id"),
                }
            )
    return result


def parallel_pairs(
    paths: Sequence[ViewPath],
    *,
    min_gap: float = WALL_MIN_GAP,
    max_gap: float = WALL_MAX_GAP,
    min_length: float = WALL_MIN_LENGTH,
) -> list[dict[str, Any]]:
    """沿整条线段建空间索引后配平行双线。不看图层名。"""

    candidates = [item for item in paths if _length(item.start, item.end) >= min_length]
    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
    cells_by_candidate: list[tuple[tuple[int, int], ...]] = []
    for index, item in enumerate(candidates):
        cells = _segment_cells(item.start, item.end)
        cells_by_candidate.append(cells)
        for cell in cells:
            buckets[cell].append(index)

    found: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    cell_radius = max(0, int(math.ceil(max_gap / CELL)))
    for left_i, left in enumerate(candidates):
        neighbor: set[int] = set()
        for cx, cy in cells_by_candidate[left_i]:
            for dx in range(-cell_radius, cell_radius + 1):
                for dy in range(-cell_radius, cell_radius + 1):
                    neighbor.update(buckets.get((cx + dx, cy + dy), ()))
        for right_i in sorted(index for index in neighbor if index > left_i):
            key = (left_i, right_i)
            if key in seen:
                continue
            right = candidates[right_i]
            pair = _as_parallel_pair(
                left,
                right,
                min_gap=min_gap,
                max_gap=max_gap,
                min_length=min_length,
            )
            if pair is None:
                continue
            seen.add(key)
            found.append(pair)
    return found


def quarter_swings_from_rays(
    paths: Sequence[ViewPath],
    *,
    scale: float | None = None,
    arcs: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """两根等长射线只在另有弧形或墙切口证据时组成开启摆。

    射线上限是图纸毫米 × 本页比例。6 m 洞口在 1:100 上约 60 mm，
    不要用世界毫米 2400 一刀切。单独一个直角同时也是柱框、家具和网格
    的常见语法，不能只凭两根线补造门。已有真实 ARC 时由 ``view_arcs``
    发布，本函数不再复制一份射线候选。
    """

    factor = scale if scale and scale > 0 else _DOOR_RAY_DEFAULT_SCALE
    min_len = DOOR_RAY_PAPER_MIN_MM * factor
    max_len = DOOR_RAY_PAPER_MAX_MM * factor
    family_paths: dict[str | None, list[ViewPath]] = defaultdict(list)
    for path in paths:
        family_paths[_occurrence_parent(path.occurrence_id)].append(path)
    ends: dict[
        tuple[int, int],
        list[
            tuple[
                int,
                float,
                tuple[float, float],
                tuple[float, float],
                str | None,
            ]
        ],
    ] = defaultdict(list)
    ordered_paths = sorted(enumerate(paths), key=lambda item: _ray_path_sort_key(item[1]))
    for index, path in ordered_paths:
        length = _length(path.start, path.end)
        if length < min_len or length > max_len:
            continue
        if path.dxf == "ARC" or not _straight_ray_path(path):
            continue
        for hinge, leaf in ((path.start, path.end), (path.end, path.start)):
            key = (int(round(hinge[0] / 10.0)), int(round(hinge[1] / 10.0)))
            ends[key].append(
                (index, length, hinge, leaf, _occurrence_parent(path.occurrence_id))
            )

    proposals: list[dict[str, Any]] = []
    for bucket in sorted(ends):
        items = sorted(ends[bucket], key=_ray_end_sort_key)
        if len(items) < 2:
            continue
        for left_i, left in enumerate(items):
            for right in items[left_i + 1 :]:
                index_a, length_a, hinge_a, leaf_a, family_a = left
                index_b, length_b, hinge_b, leaf_b, family_b = right
                if index_a == index_b:
                    continue
                path_a, path_b = paths[index_a], paths[index_b]
                if _same_path_instance(path_a, path_b):
                    continue
                if abs(length_a - length_b) > 0.12 * max(length_a, length_b):
                    continue
                if family_a != family_b:
                    continue
                hinge_tolerance = max(2.0, 0.005 * max(length_a, length_b))
                if _length(hinge_a, hinge_b) > hinge_tolerance:
                    continue
                angle = _angle_deg(
                    (leaf_a[0] - hinge_a[0], leaf_a[1] - hinge_a[1]),
                    (leaf_b[0] - hinge_b[0], leaf_b[1] - hinge_b[1]),
                )
                if not (DOOR_RAY_DEG[0] <= angle <= DOOR_RAY_DEG[1]):
                    continue
                hinge = (
                    0.5 * (hinge_a[0] + hinge_b[0]),
                    0.5 * (hinge_a[1] + hinge_b[1]),
                )
                radial_ends = _ordered_radial_ends(leaf_a, leaf_b)
                if _matching_true_arc(arcs, hinge, radial_ends):
                    continue
                corroboration = _ray_swing_corroboration(
                    paths,
                    family_paths.get(family_a, ()),
                    path_a,
                    path_b,
                    hinge,
                    radial_ends,
                )
                if corroboration is None:
                    continue
                corroboration_kind, support_paths = corroboration
                member_pairs = sorted(
                    (
                        _physical_member_pair(path_a, kind="door-radial"),
                        _physical_member_pair(path_b, kind="door-radial"),
                    ),
                    key=_member_pair_sort_key,
                )
                support_pairs = sorted(
                    (
                        _physical_member_pair(path, kind="door-swing-support")
                        for path in support_paths
                    ),
                    key=_member_pair_sort_key,
                )
                primary = member_pairs[0]
                proposals.append(
                    {
                        "kind": "door_arc",
                        "hinge": hinge,
                        # 稳定排序只表示无序径向候选，不声称第一根是关闭边。
                        "leaf_end": radial_ends[0],
                        "swing_end": radial_ends[1],
                        "radial_ends": radial_ends,
                        "center": hinge,
                        "corroboration": corroboration_kind,
                        "source_record_id": primary.get("source_record_id"),
                        "occurrence_id": primary.get("occurrence_id"),
                        "source_record_ids": _sorted_refs(
                            item.get("source_record_id") for item in member_pairs
                        ),
                        "occurrence_ids": _sorted_refs(
                            item.get("occurrence_id") for item in member_pairs
                        ),
                        "member_pairs": member_pairs,
                        "corroboration_member_pairs": support_pairs,
                        "evidence_refs": _member_pair_evidence(
                            [*member_pairs, *support_pairs]
                        ),
                    }
                )
    found: list[dict[str, Any]] = []
    seen_geometry: set[tuple[Any, ...]] = set()
    for proposal in sorted(proposals, key=_swing_proposal_sort_key):
        key = _swing_geometry_key(proposal)
        if key in seen_geometry:
            continue
        seen_geometry.add(key)
        found.append(proposal)
    return found


def marked_ray_swing_seats(
    paths: Sequence[ViewPath],
    *,
    scale: float | None = None,
    exclude: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """只给有号全局匹配使用的弱门摆座位；绝不发布无号洞口。"""

    factor = scale if scale and scale > 0 else _DOOR_RAY_DEFAULT_SCALE
    limits = (DOOR_RAY_PAPER_MIN_MM * factor, DOOR_RAY_PAPER_MAX_MM * factor)
    by_family: dict[str | None, list[ViewPath]] = defaultdict(list)
    for path in paths:
        by_family[_occurrence_parent(path.occurrence_id)].append(path)
    candidates: list[dict[str, Any]] = []

    # 未闭合的三点 L 多段线在 CAD 里常用于省略真实弧；闭合矩形明确排除。
    for path in sorted(paths, key=_ray_path_sort_key):
        if path.dxf not in {"LWPOLYLINE", "POLYLINE"}:
            continue
        if path.closed is not False or len(path.points) != 3:
            continue
        family = _occurrence_parent(path.occurrence_id)
        if family == _occurrence_view_family(family):
            continue
        first = _span_view_path(path, path.points[1], path.points[0])
        second = _span_view_path(path, path.points[1], path.points[2])
        record = _mark_required_ray_record(first, second, limits, "open_l_polyline")
        if record:
            candidates.append(record)

    # 两根独立线只有在细粒度块内恰好就是全部线画法时才给编号座位。
    for family, members in sorted(by_family.items(), key=lambda item: str(item[0])):
        if family == _occurrence_view_family(family) or len(members) != 2:
            continue
        record = _mark_required_ray_record(
            members[0], members[1], limits, "two_line_symbol_block"
        )
        if record:
            candidates.append(record)

    blocked = {_swing_geometry_key(item) for item in exclude}
    found: list[dict[str, Any]] = []
    for item in sorted(candidates, key=_swing_proposal_sort_key):
        key = _swing_geometry_key(item)
        if key in blocked:
            continue
        blocked.add(key)
        found.append(item)
    return found


def _mark_required_ray_record(
    first: ViewPath,
    second: ViewPath,
    limits: tuple[float, float],
    basis: str,
) -> dict[str, Any] | None:
    if first.closed is True or second.closed is True or _same_path_instance(first, second):
        # 同一 open L 的两个派生 span 允许共 occurrence；闭合 polyline 仍拒绝。
        if basis != "open_l_polyline":
            return None
    first_length = _length(first.start, first.end)
    second_length = _length(second.start, second.end)
    if not (limits[0] <= first_length <= limits[1]):
        return None
    if abs(first_length - second_length) > 0.12 * max(first_length, second_length):
        return None
    shared = _shared_ray_hinge(first, second)
    if shared is None:
        return None
    hinge, first_end, second_end = shared
    angle = _angle_deg(
        (first_end[0] - hinge[0], first_end[1] - hinge[1]),
        (second_end[0] - hinge[0], second_end[1] - hinge[1]),
    )
    if not (DOOR_RAY_DEG[0] <= angle <= DOOR_RAY_DEG[1]):
        return None
    radial_ends = _ordered_radial_ends(first_end, second_end)
    member_pairs = sorted(
        (
            _physical_member_pair(first, kind="door-radial-seat"),
            _physical_member_pair(second, kind="door-radial-seat"),
        ),
        key=_member_pair_sort_key,
    )
    primary = member_pairs[0]
    return {
        "kind": "door_arc",
        "hinge": hinge,
        "leaf_end": radial_ends[0],
        "swing_end": radial_ends[1],
        "radial_ends": radial_ends,
        "center": hinge,
        "requires_type_mark": True,
        "corroboration": "type_mark_required",
        "weak_geometry_basis": basis,
        "source_record_id": primary.get("source_record_id"),
        "occurrence_id": primary.get("occurrence_id"),
        "source_record_ids": _sorted_refs(
            item.get("source_record_id") for item in member_pairs
        ),
        "occurrence_ids": _sorted_refs(
            item.get("occurrence_id") for item in member_pairs
        ),
        "member_pairs": member_pairs,
        "evidence_refs": _member_pair_evidence(member_pairs),
    }


def _shared_ray_hinge(
    first: ViewPath,
    second: ViewPath,
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float]] | None:
    tolerance = max(
        2.0,
        0.005
        * max(_length(first.start, first.end), _length(second.start, second.end)),
    )
    matches = [
        (left, right, left_other, right_other)
        for left, left_other in ((first.start, first.end), (first.end, first.start))
        for right, right_other in ((second.start, second.end), (second.end, second.start))
        if _length(left, right) <= tolerance
    ]
    if len(matches) != 1:
        return None
    left, right, first_end, second_end = matches[0]
    return (
        (0.5 * (left[0] + right[0]), 0.5 * (left[1] + right[1])),
        first_end,
        second_end,
    )


def _span_view_path(
    source: ViewPath,
    start: tuple[float, float],
    end: tuple[float, float],
) -> ViewPath:
    return ViewPath(
        start=start,
        end=end,
        layer_leaf=source.layer_leaf,
        linetype=source.linetype,
        dxf=source.dxf,
        source_record_id=source.source_record_id,
        occurrence_id=source.occurrence_id,
        cad_object_ref=source.cad_object_ref,
        geometry_ref=source.geometry_ref,
        handle=source.handle,
        points=(start, end),
        closed=source.closed,
    )


def _ray_path_sort_key(path: ViewPath) -> tuple[Any, ...]:
    return (
        str(path.occurrence_id or ""),
        str(path.source_record_id or ""),
        min(path.start, path.end),
        max(path.start, path.end),
    )


def _ray_end_sort_key(item: tuple[Any, ...]) -> tuple[Any, ...]:
    index, length, hinge, leaf, family = item
    return (str(family or ""), hinge, leaf, round(float(length), 6), int(index))


def _straight_ray_path(path: ViewPath) -> bool:
    points = path.points or (path.start, path.end)
    if len(points) <= 2:
        return True
    chord = _length(path.start, path.end)
    if chord <= 1e-9:
        return False
    deviation = max(
        _point_to_segment(point, path.start, path.end) for point in points[1:-1]
    )
    travel = sum(_length(left, right) for left, right in zip(points, points[1:]))
    return deviation <= max(2.0, 0.01 * chord) and travel <= 1.02 * chord


def _same_path_instance(left: ViewPath, right: ViewPath) -> bool:
    if left.occurrence_id and left.occurrence_id == right.occurrence_id:
        return True
    left_key = physical_segment_key(left, kind="door-radial")
    right_key = physical_segment_key(right, kind="door-radial")
    return left_key is not None and left_key == right_key


def _matching_true_arc(
    arcs: Sequence[Mapping[str, Any]],
    hinge: tuple[float, float],
    radial_ends: tuple[tuple[float, float], tuple[float, float]],
) -> bool:
    radius = 0.5 * sum(_length(hinge, point) for point in radial_ends)
    endpoint_tolerance = max(10.0, 0.05 * radius)
    for arc in arcs:
        try:
            span = float(arc.get("span_deg") or 0.0)
        except (TypeError, ValueError):
            continue
        arc_hinge = arc.get("hinge")
        arc_ends = arc.get("radial_ends")
        if not (DOOR_RAY_DEG[0] <= span <= DOOR_RAY_DEG[1]):
            continue
        if not _point_like(arc_hinge) or not isinstance(arc_ends, Sequence):
            continue
        if len(arc_ends) != 2 or not all(_point_like(point) for point in arc_ends):
            continue
        hinge_point = (float(arc_hinge[0]), float(arc_hinge[1]))
        if _length(hinge, hinge_point) > endpoint_tolerance:
            continue
        first = (float(arc_ends[0][0]), float(arc_ends[0][1]))
        second = (float(arc_ends[1][0]), float(arc_ends[1][1]))
        direct = _length(radial_ends[0], first) + _length(radial_ends[1], second)
        reverse = _length(radial_ends[0], second) + _length(radial_ends[1], first)
        if min(direct, reverse) <= 2.0 * endpoint_tolerance:
            return True
    return False


def _ray_swing_corroboration(
    all_paths: Sequence[ViewPath],
    same_family_paths: Sequence[ViewPath],
    first_ray: ViewPath,
    second_ray: ViewPath,
    hinge: tuple[float, float],
    radial_ends: tuple[tuple[float, float], tuple[float, float]],
) -> tuple[str, tuple[ViewPath, ...]] | None:
    curve = _exploded_curve_support(
        same_family_paths,
        (first_ray, second_ray),
        hinge,
        radial_ends,
    )
    if curve:
        return "exploded_curve", curve
    wall_cut = _wall_cut_support(
        all_paths,
        same_family_paths,
        (first_ray, second_ray),
        hinge,
        radial_ends,
    )
    if wall_cut:
        return "wall_cut", wall_cut
    return None


def _exploded_curve_support(
    family_paths: Sequence[ViewPath],
    radials: tuple[ViewPath, ViewPath],
    hinge: tuple[float, float],
    radial_ends: tuple[tuple[float, float], tuple[float, float]],
) -> tuple[ViewPath, ...]:
    radius = 0.5 * sum(_length(hinge, point) for point in radial_ends)
    if radius <= 1e-9:
        return ()
    start_vector = (
        radial_ends[0][0] - hinge[0],
        radial_ends[0][1] - hinge[1],
    )
    end_vector = (
        radial_ends[1][0] - hinge[0],
        radial_ends[1][1] - hinge[1],
    )
    direction = 1.0 if _cross(start_vector, end_vector) >= 0.0 else -1.0
    span = _directed_angle_deg(start_vector, end_vector, direction)
    if not (DOOR_RAY_DEG[0] <= span <= DOOR_RAY_DEG[1]):
        return ()
    excluded_occurrences = {path.occurrence_id for path in radials}
    radius_tolerance = max(10.0, 0.08 * radius)
    join_tolerance = max(2.0, 0.01 * radius)
    edges: list[
        tuple[float, float, tuple[float, float], tuple[float, float], ViewPath]
    ] = []
    for path in family_paths:
        if path.occurrence_id in excluded_occurrences:
            continue
        points = path.points or (path.start, path.end)
        for first, second in zip(points, points[1:]):
            if _length(first, second) <= join_tolerance:
                continue
            first_radius = _length(hinge, first)
            second_radius = _length(hinge, second)
            if (
                abs(first_radius - radius) > radius_tolerance
                or abs(second_radius - radius) > radius_tolerance
            ):
                continue
            first_progress = _curve_progress(
                hinge, first, start_vector, direction, span
            )
            second_progress = _curve_progress(
                hinge, second, start_vector, direction, span
            )
            if first_progress is None or second_progress is None:
                continue
            if second_progress < first_progress:
                first, second = second, first
                first_progress, second_progress = second_progress, first_progress
            if second_progress - first_progress < 1.0:
                continue
            if second_progress - first_progress > 60.0:
                continue
            edges.append((first_progress, second_progress, first, second, path))
    if len(edges) < 2 or len(edges) > 64:
        return ()
    edges.sort(
        key=lambda item: (
            item[0],
            item[1],
            _ray_path_sort_key(item[4]),
            item[2],
            item[3],
        )
    )
    queue: list[
        tuple[tuple[float, float], float, tuple[int, ...], tuple[ViewPath, ...], float]
    ] = []
    for edge_index, edge in enumerate(edges):
        start_progress, end_progress, start, end, path = edge
        if _length(start, radial_ends[0]) > join_tolerance:
            continue
        queue.append((end, end_progress, (edge_index,), (path,), _length(start, end)))
    cursor = 0
    while cursor < len(queue) and cursor < 512:
        point, progress, used, supports, travel = queue[cursor]
        cursor += 1
        if (
            len(used) >= 2
            and _length(point, radial_ends[1]) <= join_tolerance
            and travel >= 1.03 * _length(radial_ends[0], radial_ends[1])
        ):
            return tuple(sorted(set(supports), key=_ray_path_sort_key))
        if len(used) >= 24:
            continue
        for edge_index, edge in enumerate(edges):
            if edge_index in used:
                continue
            start_progress, end_progress, start, end, path = edge
            if start_progress + 1e-6 < progress:
                continue
            if _length(point, start) > join_tolerance:
                continue
            queue.append(
                (
                    end,
                    end_progress,
                    (*used, edge_index),
                    (*supports, path),
                    travel + _length(start, end),
                )
            )
    return ()


def _curve_progress(
    hinge: tuple[float, float],
    point: tuple[float, float],
    start_vector: tuple[float, float],
    direction: float,
    span: float,
) -> float | None:
    vector = (point[0] - hinge[0], point[1] - hinge[1])
    progress = _directed_angle_deg(start_vector, vector, direction)
    if progress > 355.0:
        progress -= 360.0
    tolerance = 3.0
    if progress < -tolerance or progress > span + tolerance:
        return None
    return min(max(progress, 0.0), span)


def _directed_angle_deg(
    first: tuple[float, float],
    second: tuple[float, float],
    direction: float,
) -> float:
    angle = math.degrees(
        math.atan2(direction * _cross(first, second), _dot(first, second))
    )
    return angle % 360.0


def _cross(a: tuple[float, float], b: tuple[float, float]) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _wall_cut_support(
    all_paths: Sequence[ViewPath],
    family_paths: Sequence[ViewPath],
    radials: tuple[ViewPath, ViewPath],
    hinge: tuple[float, float],
    radial_ends: tuple[tuple[float, float], tuple[float, float]],
) -> tuple[ViewPath, ...]:
    # 只有“细粒度块里恰好两根射线，墙线在块外”才能走无弧兜底。
    # 页级扁平线网和复杂家具块都保留为普通线，避免在密集正交网里猜门。
    if len(family_paths) != 2:
        return ()
    family = _occurrence_parent(radials[0].occurrence_id)
    view_family = _occurrence_view_family(family)
    excluded = {path.occurrence_id for path in radials}
    cut_options: list[tuple[ViewPath, tuple[ViewPath, ...]]] = []
    for cut_end in radial_ends:
        cut_ray = min(
            radials,
            key=lambda path: _length(_ray_leaf_end(path, hinge), cut_end),
        )
        support = _cut_face_paths(
            all_paths,
            excluded,
            view_family,
            hinge,
            cut_end,
        )
        if support:
            cut_options.append((cut_ray, support))
    if len({id(option[0]) for option in cut_options}) != 1:
        return ()
    return cut_options[0][1]


def _ray_leaf_end(
    path: ViewPath,
    hinge: tuple[float, float],
) -> tuple[float, float]:
    return path.end if _length(path.start, hinge) <= _length(path.end, hinge) else path.start


def _occurrence_view_family(family: str | None) -> str | None:
    if family is None:
        return None
    parts = family.split("/")
    return "/".join(parts[:2]) if len(parts) >= 2 else family


def _cut_face_paths(
    paths: Sequence[ViewPath],
    excluded_occurrences: set[str],
    view_family: str | None,
    hinge: tuple[float, float],
    cut_end: tuple[float, float],
) -> tuple[ViewPath, ...]:
    axis = _unit(hinge, cut_end)
    if axis is None:
        return ()
    normal = (-axis[1], axis[0])
    width = _length(hinge, cut_end)
    along_tolerance = max(30.0, 0.12 * width)
    extension = max(300.0, 0.35 * width)
    left: list[tuple[float, ViewPath]] = []
    right: list[tuple[float, ViewPath]] = []
    for path in paths:
        if path.occurrence_id in excluded_occurrences:
            continue
        if _occurrence_parent(path.occurrence_id) != view_family:
            continue
        path_axis = _unit(path.start, path.end)
        if path_axis is None or abs(abs(_dot(axis, path_axis)) - 1.0) > 0.02:
            continue
        if _length(path.start, path.end) < extension:
            continue
        start = (
            _dot((path.start[0] - hinge[0], path.start[1] - hinge[1]), axis),
            _dot((path.start[0] - hinge[0], path.start[1] - hinge[1]), normal),
        )
        end = (
            _dot((path.end[0] - hinge[0], path.end[1] - hinge[1]), axis),
            _dot((path.end[0] - hinge[0], path.end[1] - hinge[1]), normal),
        )
        low, high = sorted((start[0], end[0]))
        offset = 0.5 * (start[1] + end[1])
        if abs(offset) > WALL_MAX_GAP + 50.0:
            continue
        if abs(high) <= along_tolerance and low <= -extension:
            left.append((offset, path))
        if abs(low - width) <= along_tolerance and high >= width + extension:
            right.append((offset, path))
    for left_pair in _wall_face_offset_pairs(left):
        for right_pair in _wall_face_offset_pairs(right):
            if (
                abs(left_pair[0][0] - right_pair[0][0]) <= 40.0
                and abs(left_pair[1][0] - right_pair[1][0]) <= 40.0
            ):
                return tuple(
                    sorted(
                        {
                            left_pair[0][1],
                            left_pair[1][1],
                            right_pair[0][1],
                            right_pair[1][1],
                        },
                        key=_ray_path_sort_key,
                    )
                )
    return ()


def _wall_face_offset_pairs(
    values: Sequence[tuple[float, ViewPath]],
) -> list[tuple[tuple[float, ViewPath], tuple[float, ViewPath]]]:
    ordered = sorted(values, key=lambda item: (item[0], _ray_path_sort_key(item[1])))
    return [
        (left, right)
        for index, left in enumerate(ordered)
        for right in ordered[index + 1 :]
        if WALL_MIN_GAP <= right[0] - left[0] <= WALL_MAX_GAP
    ]


def _swing_proposal_sort_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        item.get("hinge"),
        item.get("radial_ends"),
        tuple(
            _member_pair_sort_key(member)
            for member in item.get("member_pairs") or ()
            if isinstance(member, Mapping)
        ),
    )


def _swing_geometry_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    hinge = item.get("hinge")
    ends = item.get("radial_ends")
    return (
        tuple(round(float(value), 3) for value in hinge),
        tuple(
            tuple(round(float(value), 3) for value in point)
            for point in ends
        ),
    )


def window_leaves_in_bands(
    paths: Sequence[ViewPath],
    pairs: Sequence[Mapping[str, Any]],
    *,
    min_length: float = WINDOW_MIN_LENGTH,
    max_length: float = WINDOW_MAX_LENGTH,
    band_margin: float = 20.0,
) -> list[dict[str, Any]]:
    leaves: list[dict[str, Any]] = []
    wall_face_keys = {
        key
        for pair in pairs
        for item in (pair.get("left"), pair.get("right"))
        if isinstance(item, Mapping)
        if (key := physical_segment_key(item, kind="line")) is not None
    }
    for path in paths:
        length = _length(path.start, path.end)
        if length < min_length or length > max_length:
            continue
        if physical_segment_key(path, kind="line") in wall_face_keys:
            continue
        for pair in pairs:
            thickness = float(pair.get("thickness") or 0.0)
            start_a = pair.get("start_a")
            end_a = pair.get("end_a")
            if not _point_like(start_a) or not _point_like(end_a):
                continue
            mid = ((path.start[0] + path.end[0]) / 2.0, (path.start[1] + path.end[1]) / 2.0)
            if _point_to_segment(mid, (start_a[0], start_a[1]), (end_a[0], end_a[1])) > thickness:
                continue
            if not _nearly_parallel(path.start, path.end, (start_a[0], start_a[1]), (end_a[0], end_a[1])):
                continue
            leaves.append(
                {
                    "kind": "window_leaf",
                    "start": path.start,
                    "end": path.end,
                    "wall_thickness": thickness,
                    "source_record_id": path.source_record_id,
                    "occurrence_id": path.occurrence_id,
                }
            )
            break
    leaves.extend(
        _multiline_window_openings(
            paths,
            pairs,
            min_length=min_length,
            max_length=max_length,
            band_margin=band_margin,
        )
    )
    return _dedupe_window_leaves(leaves)


def opening_is_circle_diameter(
    opening: Mapping[str, Any],
    circles: Sequence[Mapping[str, Any]],
    *,
    tol: float = 20.0,
) -> bool:
    """索引圈的直径线不是窗扇。圆心+半径来自圆，不看图层名。"""

    if str(opening.get("kind") or "") not in {"window_leaf", "window"}:
        return False
    start = opening.get("start")
    end = opening.get("end")
    if not _point_like(start) or not _point_like(end):
        return False
    mid = (
        0.5 * (float(start[0]) + float(end[0])),
        0.5 * (float(start[1]) + float(end[1])),
    )
    half = 0.5 * _length((float(start[0]), float(start[1])), (float(end[0]), float(end[1])))
    for circle in circles:
        center = circle.get("center") or circle.get("center_local")
        try:
            radius = float(circle.get("radius") or 0.0)
        except (TypeError, ValueError):
            continue
        if radius <= 0 or not _point_like(center):
            continue
        if abs(half - radius) > tol:
            continue
        if _length(mid, (float(center[0]), float(center[1]))) <= tol:
            return True
    return False


def leaders_from_texts(
    texts: Sequence[Mapping[str, Any]],
    paths: Sequence[ViewPath],
) -> list[dict[str, Any]]:
    """一端贴字、一端离字的路径。只用极性，不就近回退。"""

    short = [
        item
        for item in paths
        if LEADER_MIN_LENGTH <= _length(item.start, item.end) <= LEADER_MAX_LENGTH
    ]
    leaders: list[dict[str, Any]] = []
    for text in texts:
        box = _bbox(text.get("bbox"))
        if box is None:
            continue
        hits: list[ViewPath] = []
        for path in short:
            if min(_bbox_point_distance(box, path.start), _bbox_point_distance(box, path.end)) > LEADER_TEXT_TOL:
                continue
            other = path.end if _bbox_point_distance(box, path.start) <= _bbox_point_distance(box, path.end) else path.start
            if _bbox_point_distance(box, other) <= LEADER_TEXT_TOL:
                continue
            hits.append(path)
        if len(hits) != 1:
            continue
        path = hits[0]
        segment = resolve_polarity(path.as_view_line(), box, text_tol=LEADER_TEXT_TOL)
        leaders.append(
            {
                "start": path.start,
                "end": path.end,
                "text_end": segment.text_end,
                "object_end": segment.object_end,
                "polarity": segment.polarity,
                "source_record_id": path.source_record_id,
                "occurrence_id": path.occurrence_id,
                "text_source_record_id": text.get("source_record_id"),
                "text_occurrence_id": text.get("occurrence_id"),
                "text_physical_key": physical_text_key(text),
            }
        )
    return leaders


def iter_views(
    payload: Mapping[str, Any],
) -> Iterable[tuple[Mapping[str, Any], Mapping[str, Any] | None]]:
    observations = payload.get("observations") or ()
    by_number: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for observation in observations:
        number = str(
            (observation.get("document_context") or {}).get("drawing_number")
            or observation.get("drawing_number")
            or ""
        )
        if number:
            by_number[number].append(observation)
    for context in payload.get("contexts") or ():
        number = str(context.get("drawing_number") or "")
        yield context, _observation_for_context(context, by_number.get(number, ()))


def _observation_for_context(
    context: Mapping[str, Any],
    observations: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """重复图号时用视图/图纸作用域唯一对齐；仍歧义则拒绝串页。"""

    if not observations:
        return None
    context_refs = (
        (_scope_ref(context, "view_id", "view_ref"), 16),
        (_scope_ref(context, "sheet_id", "sheet_ref"), 8),
        (_scope_ref(context, "sheet_context_id", "sheet_context_ref"), 8),
        (_scope_ref(context, "drawing_set_ref"), 4),
        (_scope_ref(context, "building_ref"), 2),
        (_scope_ref(context, "coordinate_frame_ref"), 1),
    )
    ranked: list[tuple[int, Mapping[str, Any]]] = []
    for observation in observations:
        document_context = observation.get("document_context")
        document = document_context if isinstance(document_context, Mapping) else {}
        observation_refs = (
            _scope_ref(document, "view_ref", "view_id"),
            _scope_ref(document, "sheet_ref", "sheet_id"),
            _scope_ref(document, "sheet_context_ref", "sheet_context_id"),
            _scope_ref(document, "drawing_set_ref"),
            _scope_ref(observation, "building_ref"),
            _scope_ref(document, "coordinate_frame_ref"),
        )
        if any(
            context_ref and observation_ref and context_ref != observation_ref
            for (context_ref, _weight), observation_ref in zip(
                context_refs, observation_refs
            )
        ):
            continue
        score = sum(
            weight
            for (context_ref, weight), observation_ref in zip(
                context_refs, observation_refs
            )
            if context_ref and context_ref == observation_ref
        )
        ranked.append((score, observation))

    if len(observations) == 1:
        return ranked[0][1] if ranked else None
    if not ranked:
        return None
    best_score = max(score for score, _observation in ranked)
    best = [observation for score, observation in ranked if score == best_score]
    return best[0] if best_score > 0 and len(best) == 1 else None


def _scope_ref(item: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return ""


def try_load_bundle(payload: Mapping[str, Any]) -> CadIrBundle | None:
    root = payload.get("cad_ir_root")
    if not root:
        return None
    path = Path(root)
    if not (path / "objects.jsonl").is_file():
        return None
    return load_cad_ir(path)


def _child_graphic_tokens(
    children: Sequence[Mapping[str, Any]],
    bundle: CadIrBundle,
    *,
    depth: int = 0,
) -> set[str]:
    if depth > 4:
        return set()
    counts: dict[str, int] = defaultdict(int)
    nested: set[str] = set()
    for child in children:
        source = bundle.objects_by_ref.get(str(child.get("object") or ""))
        if source is None:
            continue
        dxf = str(source.get("dxf") or "").upper()
        if dxf in {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}:
            continue
        if dxf == "INSERT":
            path = str(child.get("occurrence_path") or "")
            grandchildren = bundle.children_by_parent.get(path) or bundle.children_by_parent.get(
                f"occurrence:{path}", ()
            )
            nested |= _child_graphic_tokens(grandchildren, bundle, depth=depth + 1)
            continue
        counts[dxf] += 1
    tokens: set[str] = set()
    if counts.get("CIRCLE"):
        tokens.add("circle")
    if counts.get("ARC"):
        tokens.add("arc")
    if counts.get("HATCH"):
        tokens.add("hatch")
    if counts.get("LINE", 0) >= 2:
        tokens.add("line:2+")
    elif counts.get("LINE"):
        tokens.add("line")
    if counts.get("LWPOLYLINE") or counts.get("POLYLINE"):
        tokens.add("polyline")
    return tokens | nested


def _path_points(dxf: str, data: Mapping[str, Any]) -> list[Sequence[float]]:
    if dxf == "LINE":
        start, end = data.get("start"), data.get("end")
        if _point_like(start) and _point_like(end):
            return [start, end]
        return []
    if dxf in {"LWPOLYLINE", "POLYLINE"}:
        points = data.get("points") or data.get("vertices")
        if isinstance(points, Sequence) and len(points) >= 2 and all(_point_like(item) for item in points):
            return list(points)
        return []
    if dxf == "ARC":
        ends = _arc_ends(data)
        if ends is None:
            return []
        return [ends["start"], ends["end"]]
    return []


def _arc_ends(data: Mapping[str, Any]) -> dict[str, Any] | None:
    center = data.get("center")
    radius = data.get("radius")
    start_angle = data.get("start_angle")
    end_angle = data.get("end_angle")
    if not _point_like(center) or radius is None or start_angle is None or end_angle is None:
        return None
    try:
        radius_value = float(radius)
        start = float(start_angle)
        end = float(end_angle)
    except (TypeError, ValueError):
        return None
    # 局部半径是块定义单位。天正门块常把 1/4 弧写成 0.5–1.0，插入时再放大。
    # 世界半径门槛在 ``_is_quarter_arc``，这里只丢掉退化圆。
    if radius_value <= 1e-9:
        return None
    span = (end - start) % (2.0 * math.pi)
    if span <= 1e-6:
        span = 2.0 * math.pi
    cx, cy = float(center[0]), float(center[1])
    start_point = (
        cx + radius_value * math.cos(start),
        cy + radius_value * math.sin(start),
    )
    end_point = (
        cx + radius_value * math.cos(start + span),
        cy + radius_value * math.sin(start + span),
    )
    return {
        "center": (cx, cy),
        "radius": radius_value,
        "start": start_point,
        "end": end_point,
        "radial_ends": _ordered_radial_ends(start_point, end_point),
        "span_deg": math.degrees(span),
    }


def _polyline_vertex_nodes(
    data: Mapping[str, Any],
) -> list[tuple[Sequence[float], float]]:
    return polyline_vertex_nodes(data)


def _closed_lwpolyline_circle_local(
    data: Mapping[str, Any],
) -> tuple[tuple[float, float], float] | None:
    """两点闭合且两段 |bulge|=1 的多段线是整圆，不是窗扇直径弦。"""

    return closed_lwpolyline_circle_local(data)


def _closed_lwpolyline_circle(
    data: Mapping[str, Any],
    matrix: Any,
) -> dict[str, Any] | None:
    return closed_lwpolyline_circle(data, matrix, apply_matrix=_apply_matrix)


def _bulge_arc_ends(
    start: tuple[float, float],
    end: tuple[float, float],
    bulge: float,
) -> dict[str, Any] | None:
    """DXF bulge = tan(θ/4)。返回世界坐标下的圆心与两端。"""

    return bulge_arc_ends(start, end, bulge)


def _as_parallel_pair(
    left: ViewPath,
    right: ViewPath,
    *,
    min_gap: float,
    max_gap: float,
    min_length: float,
) -> dict[str, Any] | None:
    u_left = _unit(left.start, left.end)
    u_right = _unit(right.start, right.end)
    if u_left is None or u_right is None:
        return None
    if abs(abs(_dot(u_left, u_right)) - 1.0) > (1.0 - PARALLEL_DOT):
        return None
    gap = abs((right.start[0] - left.start[0]) * u_left[1] - (right.start[1] - left.start[1]) * u_left[0])
    if gap < min_gap or gap > max_gap:
        return None
    if _length(left.start, left.end) < max(min_length, 2.0 * gap):
        return None
    if _length(right.start, right.end) < max(min_length, 2.0 * gap):
        return None
    return {
        "start_a": left.start,
        "end_a": left.end,
        "start_b": right.start,
        "end_b": right.end,
        "thickness": gap,
        "left": left.as_segment(),
        "right": right.as_segment(),
    }


def _segment_cells(
    start: tuple[float, float],
    end: tuple[float, float],
) -> tuple[tuple[int, int], ...]:
    """返回线段穿过的全部网格，避免索引只取中点而受平移影响。"""

    x0, y0 = start
    x1, y1 = end
    cell_x = int(math.floor(x0 / CELL))
    cell_y = int(math.floor(y0 / CELL))
    end_x = int(math.floor(x1 / CELL))
    end_y = int(math.floor(y1 / CELL))
    dx, dy = x1 - x0, y1 - y0
    step_x = 1 if dx > 0.0 else -1 if dx < 0.0 else 0
    step_y = 1 if dy > 0.0 else -1 if dy < 0.0 else 0
    delta_x = abs(CELL / dx) if step_x else math.inf
    delta_y = abs(CELL / dy) if step_y else math.inf
    boundary_x = (cell_x + (1 if step_x > 0 else 0)) * CELL
    boundary_y = (cell_y + (1 if step_y > 0 else 0)) * CELL
    next_x = (boundary_x - x0) / dx if step_x else math.inf
    next_y = (boundary_y - y0) / dy if step_y else math.inf
    cells = {(cell_x, cell_y)}
    while (cell_x, cell_y) != (end_x, end_y):
        if next_x < next_y:
            cell_x += step_x
            next_x += delta_x
        elif next_y < next_x:
            cell_y += step_y
            next_y += delta_y
        else:
            # 穿过格角时两个侧格都记录，保持超覆盖。
            cells.add((cell_x + step_x, cell_y))
            cells.add((cell_x, cell_y + step_y))
            cell_x += step_x
            cell_y += step_y
            next_x += delta_x
            next_y += delta_y
        cells.add((cell_x, cell_y))
    return tuple(sorted(cells))


def _ordered_radial_ends(
    first: tuple[float, float],
    second: tuple[float, float],
) -> tuple[tuple[float, float], tuple[float, float]]:
    """只对无序候选做稳定化，排序不承载关闭边/开启边语义。"""

    return (first, second) if first <= second else (second, first)


def _occurrence_parent(value: Any) -> str | None:
    occurrence = str(value or "").strip()
    return occurrence.rsplit("/", 1)[0] if "/" in occurrence else None


def _physical_member_pair(path: ViewPath, *, kind: str) -> dict[str, Any]:
    start, end = sorted((path.start, path.end))
    return {
        "physical_key": physical_segment_key(path, kind=kind),
        "source_record_id": path.source_record_id or None,
        "occurrence_id": path.occurrence_id or None,
        "cad_object_ref": path.cad_object_ref,
        "geometry_ref": path.geometry_ref,
        "start": list(start),
        "end": list(end),
    }


def _member_pair_sort_key(item: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(item.get("source_record_id") or ""),
        str(item.get("occurrence_id") or ""),
        str(item.get("physical_key") or ""),
    )


def _member_pair_evidence(
    members: Sequence[Mapping[str, Any]],
) -> list[str]:
    return list(
        dict.fromkeys(
            str(ref)
            for item in members
            for ref in (
                item.get("source_record_id"),
                item.get("occurrence_id"),
                item.get("cad_object_ref"),
                item.get("geometry_ref"),
            )
            if ref
        )
    )


def _multiline_window_openings(
    paths: Sequence[ViewPath],
    pairs: Sequence[Mapping[str, Any]],
    *,
    min_length: float = WINDOW_MIN_LENGTH,
    max_length: float = WINDOW_MAX_LENGTH,
    band_margin: float = 20.0,
) -> list[dict[str, Any]]:
    """墙厚带里三条以上等长平行线是窗扇，不是只有两根墙面线。"""

    groups: dict[frozenset[int], tuple[ViewPath, ...]] = {}
    for pair in pairs:
        thickness = float(pair.get("thickness") or 0.0)
        start_a = pair.get("start_a")
        end_a = pair.get("end_a")
        if not _point_like(start_a) or not _point_like(end_a):
            continue
        face = ((float(start_a[0]), float(start_a[1])), (float(end_a[0]), float(end_a[1])))
        pair_length = _length(face[0], face[1])
        if pair_length < min_length or pair_length > max_length:
            continue
        members: list[tuple[int, ViewPath]] = []
        for index, path in enumerate(paths):
            length = _length(path.start, path.end)
            if abs(length - pair_length) > 0.20 * pair_length:
                continue
            if not _nearly_parallel(path.start, path.end, face[0], face[1]):
                continue
            mid = ((path.start[0] + path.end[0]) / 2.0, (path.start[1] + path.end[1]) / 2.0)
            if _point_to_segment(mid, face[0], face[1]) > thickness + band_margin:
                continue
            members.append((index, path))
        if len(members) < 3:
            continue
        key = frozenset(index for index, _path in members)
        groups.setdefault(key, tuple(path for _index, path in members))

    # 同一多线窗会由多组 raw pair 重复触发。先保留成员最完整的集合，
    # 避免输入顺序决定哪一组假带先进入后续去重。
    maximal: list[tuple[frozenset[int], tuple[ViewPath, ...]]] = []
    for key, members in sorted(
        groups.items(),
        key=lambda item: (-len(item[0]), _window_member_group_key(item[1])),
    ):
        if any(key < selected_key for selected_key, _members in maximal):
            continue
        maximal.append((key, members))

    found = [_median_window_opening(members) for _key, members in maximal]
    found.sort(
        key=lambda item: (
            -int(item.get("member_count") or 0),
            tuple(item.get("source_record_ids") or ()),
            item.get("start"),
            item.get("end"),
        )
    )
    return _dedupe_window_leaves(found)


def _median_window_opening(members: Sequence[ViewPath]) -> dict[str, Any]:
    """用全部成员的轴向区间与法向位置中位数生成稳定中心线。"""

    doubled_x = 0.0
    doubled_y = 0.0
    for path in members:
        angle = math.atan2(
            path.end[1] - path.start[1], path.end[0] - path.start[0]
        ) % math.pi
        doubled_x += math.cos(2.0 * angle)
        doubled_y += math.sin(2.0 * angle)
    axis_angle = 0.5 * math.atan2(doubled_y, doubled_x)
    axis = (math.cos(axis_angle), math.sin(axis_angle))
    normal = (-axis[1], axis[0])

    interval_starts: list[float] = []
    interval_ends: list[float] = []
    normal_positions: list[float] = []
    for path in members:
        start_axis = _dot(path.start, axis)
        end_axis = _dot(path.end, axis)
        interval_starts.append(min(start_axis, end_axis))
        interval_ends.append(max(start_axis, end_axis))
        normal_positions.append(
            0.5 * (_dot(path.start, normal) + _dot(path.end, normal))
        )

    start_axis = float(median(interval_starts))
    end_axis = float(median(interval_ends))
    normal_position = float(median(normal_positions))
    start = (
        axis[0] * start_axis + normal[0] * normal_position,
        axis[1] * start_axis + normal[1] * normal_position,
    )
    end = (
        axis[0] * end_axis + normal[0] * normal_position,
        axis[1] * end_axis + normal[1] * normal_position,
    )
    if end < start:
        start, end = end, start

    source_record_ids = _sorted_refs(path.source_record_id for path in members)
    occurrence_ids = _sorted_refs(path.occurrence_id for path in members)
    cad_object_refs = _sorted_refs(path.cad_object_ref for path in members)
    geometry_refs = _sorted_refs(path.geometry_ref for path in members)
    member_pairs = sorted(
        (_physical_member_pair(path, kind="window-member") for path in members),
        key=_member_pair_sort_key,
    )
    primary_member = member_pairs[0] if member_pairs else {}
    evidence_refs = _ordered_unique_refs(
        source_record_ids,
        occurrence_ids,
        cad_object_refs,
        geometry_refs,
    )
    return {
        "kind": "window_leaf",
        "start": start,
        "end": end,
        "wall_thickness": max(normal_positions) - min(normal_positions),
        "member_count": len(members),
        "source_record_id": primary_member.get("source_record_id"),
        "source_record_ids": source_record_ids,
        "occurrence_id": primary_member.get("occurrence_id"),
        "occurrence_ids": occurrence_ids,
        "cad_object_refs": cad_object_refs,
        "geometry_refs": geometry_refs,
        "member_pairs": member_pairs,
        "evidence_refs": evidence_refs,
    }
def _window_member_group_key(members: Sequence[ViewPath]) -> tuple[Any, ...]:
    return tuple(
        sorted(
            (
                path.source_record_id,
                path.occurrence_id,
                min(path.start, path.end),
                max(path.start, path.end),
            )
            for path in members
        )
    )


def _sorted_refs(values: Iterable[Any]) -> list[str]:
    return sorted({str(value).strip() for value in values if str(value or "").strip()})


def _ordered_unique_refs(*groups: Sequence[str]) -> list[str]:
    found: list[str] = []
    for group in groups:
        for value in group:
            if value not in found:
                found.append(value)
    return found


def _dedupe_window_leaves(leaves: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """同一洞口的平行扇线只留一条，避免编号同时落在多条扇线上。"""

    unique: list[dict[str, Any]] = []
    for item in leaves:
        start = item.get("start")
        end = item.get("end")
        if not _point_like(start) or not _point_like(end):
            continue
        record = dict(item)
        if any(_same_window_opening(record, other) for other in unique):
            continue
        unique.append(record)
    return unique


def _same_window_opening(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    a0, a1 = left["start"], left["end"]
    b0, b1 = right["start"], right["end"]
    if not _nearly_parallel(a0, a1, b0, b1):
        return False
    mid = ((a0[0] + a1[0]) / 2.0, (a0[1] + a1[1]) / 2.0)
    thickness = max(float(left.get("wall_thickness") or 0.0), float(right.get("wall_thickness") or 0.0), 80.0)
    if _point_to_segment(mid, b0, b1) > thickness + 40.0:
        return False
    return abs(_length(a0, a1) - _length(b0, b1)) <= 0.25 * max(_length(a0, a1), _length(b0, b1))


def _angle_deg(a: tuple[float, float], b: tuple[float, float]) -> float:
    denom = math.hypot(*a) * math.hypot(*b)
    if denom <= 1e-9:
        return 0.0
    cosine = max(-1.0, min(1.0, (a[0] * b[0] + a[1] * b[1]) / denom))
    return math.degrees(math.acos(cosine))


def _nearly_parallel(
    a0: tuple[float, float],
    a1: tuple[float, float],
    b0: tuple[float, float],
    b1: tuple[float, float],
) -> bool:
    ua = _unit(a0, a1)
    ub = _unit(b0, b1)
    if ua is None or ub is None:
        return False
    return abs(abs(_dot(ua, ub)) - 1.0) <= (1.0 - PARALLEL_DOT)


def _unit(start: tuple[float, float], end: tuple[float, float]) -> tuple[float, float] | None:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return None
    return (dx / length, dy / length)


def _dot(a: tuple[float, float], b: tuple[float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _length(start: tuple[float, float], end: tuple[float, float]) -> float:
    return math.hypot(end[0] - start[0], end[1] - start[1])


def _point_to_segment(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    axis = _unit(start, end)
    if axis is None:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    span = _length(start, end)
    t = _dot((point[0] - start[0], point[1] - start[1]), axis)
    t = min(max(t, 0.0), span)
    closest = (start[0] + axis[0] * t, start[1] + axis[1] * t)
    return math.hypot(point[0] - closest[0], point[1] - closest[1])


def _bbox_from_geometry(
    source: Mapping[str, Any],
    occurrence: Mapping[str, Any],
    geometries: Mapping[str, Mapping[str, Any]],
    transforms: Mapping[str, Any],
) -> tuple[float, float, float, float] | None:
    """用对象几何估世界盒。字高不够时只钉插入点，不编宽度表。"""

    return geometry_world_bbox(source, occurrence, geometries, transforms)


def _bbox(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 4:
        return None
    try:
        return tuple(float(item) for item in value)  # type: ignore[return-value]
    except (TypeError, ValueError):
        return None


def _center_in_bbox(
    inner: tuple[float, float, float, float],
    outer: tuple[float, float, float, float],
) -> bool:
    center_x = (inner[0] + inner[2]) / 2.0
    center_y = (inner[1] + inner[3]) / 2.0
    return outer[0] <= center_x <= outer[2] and outer[1] <= center_y <= outer[3]


def _bbox_point_distance(box: tuple[float, float, float, float], point: tuple[float, float]) -> float:
    dx = max(box[0] - point[0], 0.0, point[0] - box[2])
    dy = max(box[1] - point[1], 0.0, point[1] - box[3])
    return math.hypot(dx, dy)


def _point_like(value: Any) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and len(value) >= 2
    )


def _apply_matrix(point: Sequence[float], matrix: Any) -> tuple[float, float, float]:
    values = [float(point[0]), float(point[1]), float(point[2]) if len(point) > 2 else 0.0, 1.0]
    if not isinstance(matrix, Sequence) or len(matrix) < 4:
        return values[0], values[1], values[2]
    result = [
        sum(float(matrix[row][column]) * values[column] for column in range(4))
        for row in range(3)
    ]
    return result[0], result[1], result[2]


def _source_record_id(revision_key: str, handle: Any) -> str:
    return f"source-record:libredwg:{revision_key}:{handle or ''}"


def _view_path_spans(
    world: Sequence[Sequence[float]],
    *,
    closed: bool,
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[tuple[float, float], ...]]]:
    """闭合多段线拆成边；开口多段线仍用首尾当一条路径。"""

    pts = [(float(point[0]), float(point[1])) for point in world]
    if len(pts) < 2:
        return []
    if not closed:
        return [(pts[0], pts[-1], tuple(pts))]
    ring = pts if pts[0] == pts[-1] else [*pts, pts[0]]
    spans: list[tuple[tuple[float, float], tuple[float, float], tuple[tuple[float, float], ...]]] = []
    for index in range(len(ring) - 1):
        start, end = ring[index], ring[index + 1]
        if start == end:
            continue
        spans.append((start, end, (start, end)))
    return spans


from cdm_ir.core.io import iter_jsonl_lenient as _read_jsonl  # noqa: E402  # IO 收敛到 core
