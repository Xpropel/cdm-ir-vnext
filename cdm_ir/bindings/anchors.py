"""Anchor relations for evidence-to-object binding.

These decide *context*, not slot values. A label and a contour bind when they
share a DetailRegion or a leader, not merely because they are nearest.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

ANCHOR_KINDS = (
    "same_region",
    "inside_region",
    "leader_connected",
    "aligned_group",
    "nearby",
)


@dataclass(frozen=True, slots=True)
class DetailRegion:
    """One detail / primary-view context that owns marks, notes, and geometry."""

    region_id: str
    kind: str  # detail | primary_view
    view_ref: str | None = None
    bbox: tuple[float, float, float, float] | None = None
    member_refs: tuple[str, ...] = ()

    def to_record(self) -> dict[str, Any]:
        return {
            "region_id": self.region_id,
            "kind": self.kind,
            "view_ref": self.view_ref,
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "member_refs": list(self.member_refs),
        }


@dataclass(frozen=True, slots=True)
class AnchorHit:
    kind: str
    left_ref: str
    right_ref: str
    region_ref: str | None = None
    distance: float | None = None
    evidence_refs: tuple[str, ...] = ()

    def to_record(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "left_ref": self.left_ref,
            "right_ref": self.right_ref,
            "region_ref": self.region_ref,
            "distance": self.distance,
            "evidence_refs": list(self.evidence_refs),
        }


def point_in_bbox(
    point: Sequence[float] | None,
    bbox: Sequence[float] | None,
    *,
    pad: float = 0.0,
) -> bool:
    if point is None or bbox is None or len(point) < 2 or len(bbox) < 4:
        return False
    x, y = float(point[0]), float(point[1])
    min_x, min_y, max_x, max_y = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    if min_x > max_x:
        min_x, max_x = max_x, min_x
    if min_y > max_y:
        min_y, max_y = max_y, min_y
    return (min_x - pad) <= x <= (max_x + pad) and (min_y - pad) <= y <= (max_y + pad)


def bbox_overlap_ratio(
    first: Sequence[float] | None,
    second: Sequence[float] | None,
) -> float:
    if first is None or second is None or len(first) < 4 or len(second) < 4:
        return 0.0
    ax0, ay0, ax1, ay1 = _ordered_bbox(first)
    bx0, by0, bx1, by1 = _ordered_bbox(second)
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max((ax1 - ax0) * (ay1 - ay0), 1e-9)
    area_b = max((bx1 - bx0) * (by1 - by0), 1e-9)
    return inter / min(area_a, area_b)


def region_contains(region: DetailRegion, item: Mapping[str, Any], *, pad: float = 0.0) -> bool:
    if region.view_ref and item.get("view_ref") and region.view_ref != item.get("view_ref"):
        return False
    item_id = _item_ref(item)
    if item_id and item_id in region.member_refs:
        return True
    point = _item_point(item)
    if point_in_bbox(point, region.bbox, pad=pad):
        return True
    return bbox_overlap_ratio(item.get("bbox"), region.bbox) >= 0.8


def classify_anchor(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    *,
    regions: Sequence[DetailRegion] = (),
    nearby_limit: float = 1500.0,
    align_tol: float = 80.0,
) -> AnchorHit | None:
    """Return the strongest contextual relation, or None if none apply.

    Priority: leader_connected > same_region > inside_region > aligned_group > nearby.
    Nearest-neighbour alone is never sufficient for a same_region hit.
    """

    left_ref = _item_ref(left)
    right_ref = _item_ref(right)
    if _leader_connected(left, right):
        return AnchorHit(
            kind="leader_connected",
            left_ref=left_ref,
            right_ref=right_ref,
            evidence_refs=_union_refs(left, right),
        )

    shared = _shared_region(left, right, regions)
    if shared is not None:
        return AnchorHit(
            kind="same_region",
            left_ref=left_ref,
            right_ref=right_ref,
            region_ref=shared.region_id,
            evidence_refs=_union_refs(left, right, (shared.region_id,)),
        )

    enclosing = _enclosing_region(left, right, regions)
    if enclosing is not None:
        return AnchorHit(
            kind="inside_region",
            left_ref=left_ref,
            right_ref=right_ref,
            region_ref=enclosing.region_id,
            evidence_refs=_union_refs(left, right, (enclosing.region_id,)),
        )

    if _aligned(left, right, tol=align_tol):
        return AnchorHit(
            kind="aligned_group",
            left_ref=left_ref,
            right_ref=right_ref,
            distance=_distance(left, right),
            evidence_refs=_union_refs(left, right),
        )

    distance = _distance(left, right)
    if distance is not None and distance <= nearby_limit:
        return AnchorHit(
            kind="nearby",
            left_ref=left_ref,
            right_ref=right_ref,
            distance=distance,
            evidence_refs=_union_refs(left, right),
        )
    return None


def cluster_detail_region(
    *,
    region_id: str,
    view_ref: str | None,
    items: Sequence[Mapping[str, Any]],
    kind: str = "detail",
    pad: float = 200.0,
) -> DetailRegion:
    """Build one DetailRegion from co-visible marks, notes, and contours."""

    boxes = [_ordered_bbox(item["bbox"]) for item in items if item.get("bbox")]
    points = [_item_point(item) for item in items]
    xs = [box[0] for box in boxes] + [box[2] for box in boxes]
    ys = [box[1] for box in boxes] + [box[3] for box in boxes]
    xs.extend(point[0] for point in points if point is not None)
    ys.extend(point[1] for point in points if point is not None)
    bbox = None
    if xs and ys:
        bbox = (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
    return DetailRegion(
        region_id=region_id,
        kind=kind,
        view_ref=view_ref,
        bbox=bbox,
        member_refs=tuple(_item_ref(item) for item in items if _item_ref(item)),
    )


def _shared_region(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    regions: Sequence[DetailRegion],
) -> DetailRegion | None:
    for region in regions:
        if region_contains(region, left) and region_contains(region, right):
            return region
    return None


def _enclosing_region(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    regions: Sequence[DetailRegion],
) -> DetailRegion | None:
    for region in regions:
        inner, outer = left, right
        if region_contains(region, inner) and not region_contains(region, outer):
            return region
        if region_contains(region, outer) and not region_contains(region, inner):
            return region
    return None


def _leader_connected(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    if left.get("leader_connected_to") == _item_ref(right):
        return True
    if right.get("leader_connected_to") == _item_ref(left):
        return True
    left_end = left.get("leader_end")
    right_geom = right.get("axis") or right.get("boundary") or right.get("bbox")
    if left_end is not None and _point_on_geometry(left_end, right_geom):
        return True
    right_end = right.get("leader_end")
    left_geom = left.get("axis") or left.get("boundary") or left.get("bbox")
    if right_end is not None and _point_on_geometry(right_end, left_geom):
        return True
    return False


def _aligned(left: Mapping[str, Any], right: Mapping[str, Any], *, tol: float) -> bool:
    a = _item_point(left)
    b = _item_point(right)
    if a is None or b is None:
        return False
    return abs(a[0] - b[0]) <= tol or abs(a[1] - b[1]) <= tol


def _distance(left: Mapping[str, Any], right: Mapping[str, Any]) -> float | None:
    a = _item_point(left)
    b = _item_point(right)
    if a is None or b is None:
        return None
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _point_on_geometry(point: Any, geometry: Any, *, tol: float = 80.0) -> bool:
    if not isinstance(point, Sequence) or isinstance(point, (str, bytes)) or len(point) < 2:
        return False
    px, py = float(point[0]), float(point[1])
    if isinstance(geometry, Mapping):
        start = geometry.get("start")
        end = geometry.get("end")
        if (
            isinstance(start, Sequence)
            and isinstance(end, Sequence)
            and len(start) >= 2
            and len(end) >= 2
        ):
            return _point_to_segment(px, py, float(start[0]), float(start[1]), float(end[0]), float(end[1])) <= tol
        geometry = geometry.get("bbox")
    if isinstance(geometry, Sequence) and not isinstance(geometry, (str, bytes)) and len(geometry) >= 4:
        return point_in_bbox((px, py), geometry, pad=tol)
    return False


def _point_to_segment(
    px: float, py: float, x0: float, y0: float, x1: float, y1: float
) -> float:
    dx, dy = x1 - x0, y1 - y0
    length2 = dx * dx + dy * dy
    if length2 <= 1e-12:
        return ((px - x0) ** 2 + (py - y0) ** 2) ** 0.5
    t = max(0.0, min(1.0, ((px - x0) * dx + (py - y0) * dy) / length2))
    qx, qy = x0 + t * dx, y0 + t * dy
    return ((px - qx) ** 2 + (py - qy) ** 2) ** 0.5


def _ordered_bbox(bbox: Sequence[float]) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _item_ref(item: Mapping[str, Any]) -> str:
    for key in ("id", "ref", "candidate_group_id", "annotation_id", "region_id"):
        value = item.get(key)
        if value:
            return str(value)
    return ""


def _item_point(item: Mapping[str, Any]) -> tuple[float, float] | None:
    for key in ("center", "plan_center", "point"):
        value = item.get(key)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) >= 2:
            return float(value[0]), float(value[1])
    bbox = item.get("bbox")
    if isinstance(bbox, Sequence) and not isinstance(bbox, (str, bytes)) and len(bbox) >= 4:
        x0, y0, x1, y1 = _ordered_bbox(bbox)
        return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)
    return None


def _union_refs(
    *items: Mapping[str, Any] | Iterable[str],
) -> tuple[str, ...]:
    refs: list[str] = []
    for item in items:
        if isinstance(item, Mapping):
            for ref in item.get("evidence_refs") or ():
                if ref and str(ref) not in refs:
                    refs.append(str(ref))
        else:
            for ref in item:
                if ref and str(ref) not in refs:
                    refs.append(str(ref))
    return tuple(refs)
