"""DetailRegion binding for pile-cap vertical harvest.

Sheet-wide ``one CT mark + two elevations`` is a low-risk fallback only.
A cluster never copies CT5 elevations onto CT3, and never invents numbers
that are not present in the annotation text. Unmarked caps are not assigned
a mark.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from cdm_ir.bindings.anchors import classify_anchor, cluster_detail_region

CLUSTER_NEARBY_LIMIT = 2500.0
CLUSTER_ALIGN_TOL = 80.0

_CAP_MARK_RE = re.compile(r"^CT\d+[A-Za-z]?$", re.IGNORECASE)
_MARKED_THICKNESS_RE = re.compile(
    r"^(CT\d+[A-Za-z]?)\s*h\s*=\s*(\d+(?:\.\d+)?)\s*$",
    re.IGNORECASE,
)
_BARE_THICKNESS_RE = re.compile(r"^h\s*=\s*(\d+(?:\.\d+)?)\s*$", re.IGNORECASE)
_CAP_RANGE_RE = re.compile(
    r"标高为?[：:]\s*([-+−]?\d+\.\d+)\s*[~～]\s*([-+−]?\d+\.\d+)"
)
_CAP_ELEV_RE = re.compile(r"^[-+−]?\d+\.\d{2,3}$")
_CAP_EXCLUDE_RE = re.compile(r"梁顶|板顶|构造柱")

ORIGIN_RANGE = "mark_thickness_and_elevation_range"
ORIGIN_FALLBACK = "single_mark_two_elevations"


def harvest_detail_cap_verticals(
    documents_dir: str | Path,
) -> dict[str, dict[str, Any]]:
    """Bind CTn identity, ``h=`` thickness, and ``标高为：a~b`` inside a cluster.

    Returns ``mark → record`` with top/bottom/thickness taken only from text.
    """

    root = Path(documents_dir).expanduser().resolve()
    sheet_by_id = {
        str(record["sheet_id"]): record
        for record in _read_jsonl(root / "documents.jsonl")
        if record.get("object_type") == "Sheet" and record.get("sheet_id")
    }
    by_sheet: dict[str, list[dict[str, Any]]] = {}
    for record in _read_jsonl(root / "annotations.jsonl"):
        item = _parse_annotation(record, sheet_by_id)
        if item is None:
            continue
        by_sheet.setdefault(item["sheet_ref"], []).append(item)

    harvested: dict[str, dict[str, Any]] = {}
    for sheet_ref, items in by_sheet.items():
        sheet = sheet_by_id[sheet_ref]
        for cluster in _cluster_sheet_items(items):
            _bind_cluster(cluster, sheet, harvested, allow_fallback=True)
        _bind_sheet_fallback(items, sheet, harvested)
    return harvested


def _parse_annotation(
    record: Mapping[str, Any],
    sheet_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any] | None:
    text = str(record.get("text") or "").strip()
    sheet_ref = str(record.get("sheet_ref") or "")
    if not text or sheet_ref not in sheet_by_id:
        return None
    compact = re.sub(r"\s+", "", text)
    mark_match = _CAP_MARK_RE.fullmatch(compact)
    marked_thick = _MARKED_THICKNESS_RE.fullmatch(compact)
    bare_thick = _BARE_THICKNESS_RE.fullmatch(compact)
    range_match = _CAP_RANGE_RE.search(text)
    elev_ok = (
        _CAP_ELEV_RE.fullmatch(compact)
        and not _CAP_EXCLUDE_RE.search(text)
        and abs(float(compact.replace("−", "-"))) < 6
    )
    if not (mark_match or marked_thick or bare_thick or range_match or elev_ok):
        return None

    item: dict[str, Any] = {
        "id": str(record.get("annotation_id") or record.get("id") or ""),
        "text": text,
        "sheet_ref": sheet_ref,
        "view_ref": record.get("view_ref"),
        "bbox": record.get("bbox"),
        "center": _center(record),
        "evidence_refs": _source_refs(record),
        "roles": [],
        "mark": None,
        "thickness_m": None,
        "top_elevation_m": None,
        "bottom_elevation_m": None,
        "elevation_m": None,
    }
    if mark_match:
        item["mark"] = mark_match.group(0).upper()
        item["roles"].append("identity")
    if marked_thick:
        item["mark"] = marked_thick.group(1).upper()
        item["thickness_m"] = _thickness_from_text(marked_thick.group(2))
        item["roles"].extend(["identity", "thickness"])
    if bare_thick:
        item["thickness_m"] = _thickness_from_text(bare_thick.group(1))
        item["roles"].append("thickness")
    if range_match:
        first = float(range_match.group(1).replace("−", "-"))
        second = float(range_match.group(2).replace("−", "-"))
        top, bottom = max(first, second), min(first, second)
        item["top_elevation_m"] = top
        item["bottom_elevation_m"] = bottom
        item["thickness_m"] = item["thickness_m"] or round(top - bottom, 9)
        item["roles"].append("range")
    if elev_ok:
        item["elevation_m"] = float(compact.replace("−", "-"))
        item["roles"].append("elevation")
    if not item["id"]:
        item["id"] = f"text:{sheet_ref}:{text}"
    return item


def _cluster_sheet_items(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    located = [item for item in items if item.get("center") is not None]
    unlocated = [item for item in items if item.get("center") is None]
    clusters: list[list[dict[str, Any]]] = []
    if located:
        parent = list(range(len(located)))

        def find(index: int) -> int:
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        for i, left in enumerate(located):
            for j, right in enumerate(located[i + 1 :], start=i + 1):
                if _may_union(left, right, peers=located):
                    parent[find(j)] = find(i)
        grouped: dict[int, list[dict[str, Any]]] = {}
        for index, item in enumerate(located):
            grouped.setdefault(find(index), []).append(item)
        clusters.extend(grouped.values())
    if unlocated:
        clusters.append(unlocated)
    return clusters


def _may_union(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    *,
    peers: Sequence[Mapping[str, Any]] = (),
) -> bool:
    hit = classify_anchor(
        left,
        right,
        nearby_limit=CLUSTER_NEARBY_LIMIT,
        align_tol=CLUSTER_ALIGN_TOL,
    )
    if hit is None:
        return False
    if hit.kind == "same_region":
        return True
    complementary = _complementary_detail(left, right)
    if complementary and hit.kind in {"aligned_group", "nearby"}:
        return True
    if _unmarked_thickness_and_identity(left, right) and hit.kind in {
        "aligned_group",
        "nearby",
    }:
        thick = left if _has_role(left, "thickness") and not left.get("mark") else right
        mark = right if thick is left else left
        nearest = _nearest_identity(thick, peers or (left, right))
        return nearest is not None and nearest.get("id") == mark.get("id")
    return False


def _complementary_detail(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    """Nearby is enough only for thickness ↔ range or same-mark thickness.

    A bare CT3 must not join a CT5 ``h=`` / ``标高为`` block just because it
    sits on the same sheet.
    """

    if _has_role(left, "thickness") and _has_role(right, "range"):
        return True
    if _has_role(right, "thickness") and _has_role(left, "range"):
        return True
    if (
        _has_role(left, "thickness")
        and left.get("mark")
        and _has_role(right, "identity")
        and right.get("mark") == left.get("mark")
    ):
        return True
    if (
        _has_role(right, "thickness")
        and right.get("mark")
        and _has_role(left, "identity")
        and left.get("mark") == right.get("mark")
    ):
        return True
    return False


def _nearest_identity(
    thick: Mapping[str, Any],
    peers: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    best: Mapping[str, Any] | None = None
    best_distance: float | None = None
    for item in peers:
        if not _has_role(item, "identity"):
            continue
        hit = classify_anchor(
            thick,
            item,
            nearby_limit=CLUSTER_NEARBY_LIMIT,
            align_tol=CLUSTER_ALIGN_TOL,
        )
        if hit is None or hit.distance is None:
            continue
        if best_distance is None or hit.distance < best_distance:
            best = item
            best_distance = hit.distance
    return best


def _unmarked_thickness_and_identity(
    left: Mapping[str, Any], right: Mapping[str, Any]
) -> bool:
    return (
        _has_role(left, "thickness")
        and not left.get("mark")
        and _has_role(right, "identity")
    ) or (
        _has_role(right, "thickness")
        and not right.get("mark")
        and _has_role(left, "identity")
    )


def _bind_cluster(
    items: list[dict[str, Any]],
    sheet: Mapping[str, Any],
    harvested: dict[str, dict[str, Any]],
    *,
    allow_fallback: bool,
) -> None:
    region = cluster_detail_region(
        region_id=_region_id(items, sheet),
        view_ref=_shared_view(items),
        items=items,
    )
    identities = _unique_marks(items)
    dedicated = [item for item in items if item.get("mark") and _has_role(item, "thickness")]
    unmarked_thick = [
        item
        for item in items
        if _has_role(item, "thickness") and not item.get("mark")
    ]
    ranges = [item for item in items if _has_role(item, "range")]
    elevs = _unique_elevs(items)

    for thick in dedicated:
        mark = str(thick["mark"])
        if ranges:
            _store(
                harvested,
                _range_record(mark, thick, ranges[0], sheet, region.region_id, items),
            )
        elif allow_fallback and len(identities) == 1 and len(elevs) == 2:
            _store(
                harvested,
                _fallback_record(mark, items, sheet, region.region_id),
            )

    if (
        not dedicated
        and len(identities) == 1
        and unmarked_thick
        and ranges
    ):
        mark = identities[0]
        _store(
            harvested,
            _range_record(
                mark, unmarked_thick[0], ranges[0], sheet, region.region_id, items
            ),
        )

    if allow_fallback and len(identities) == 1 and len(elevs) == 2:
        mark = identities[0]
        if mark not in harvested:
            _store(
                harvested,
                _fallback_record(mark, items, sheet, region.region_id),
            )


def _bind_sheet_fallback(
    items: list[dict[str, Any]],
    sheet: Mapping[str, Any],
    harvested: dict[str, dict[str, Any]],
) -> None:
    """Old heuristic, only when the whole sheet is still one mark + two elevs."""

    identities = _unique_marks(items)
    elevs = _unique_elevs(items)
    if len(identities) != 1 or len(elevs) != 2:
        return
    mark = identities[0]
    if mark in harvested:
        return
    _store(
        harvested,
        _fallback_record(mark, items, sheet, region_id=None),
    )


def _range_record(
    mark: str,
    thick: Mapping[str, Any],
    chosen: Mapping[str, Any],
    sheet: Mapping[str, Any],
    region_id: str,
    cluster: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    thickness = chosen.get("thickness_m")
    if thickness is None:
        thickness = thick.get("thickness_m")
    return {
        "mark": mark,
        "top_elevation_m": chosen["top_elevation_m"],
        "bottom_elevation_m": chosen["bottom_elevation_m"],
        "thickness_m": thickness,
        "origin": ORIGIN_RANGE,
        "evidence_refs": _merge(
            thick.get("evidence_refs") or [],
            chosen.get("evidence_refs") or [],
            *(item.get("evidence_refs") or [] for item in cluster if item.get("mark") == mark),
        ),
        "drawing_number": str(sheet.get("drawing_number") or ""),
        "region_ref": region_id,
    }


def _fallback_record(
    mark: str,
    items: Iterable[Mapping[str, Any]],
    sheet: Mapping[str, Any],
    region_id: str | None,
) -> dict[str, Any]:
    elevs = _unique_elevs(items)
    top, bottom = max(elevs), min(elevs)
    refs = _merge(
        *(
            item.get("evidence_refs") or []
            for item in items
            if item.get("mark") == mark or _has_role(item, "elevation")
        )
    )
    record = {
        "mark": mark,
        "top_elevation_m": top,
        "bottom_elevation_m": bottom,
        "thickness_m": round(top - bottom, 9),
        "origin": ORIGIN_FALLBACK,
        "evidence_refs": refs,
        "drawing_number": str(sheet.get("drawing_number") or ""),
    }
    if region_id:
        record["region_ref"] = region_id
    return record


def _store(harvested: dict[str, dict[str, Any]], record: Mapping[str, Any]) -> None:
    mark = str(record["mark"])
    existing = harvested.get(mark)
    if existing is None or (
        existing.get("origin") == ORIGIN_FALLBACK
        and record.get("origin") == ORIGIN_RANGE
    ):
        harvested[mark] = dict(record)


def _unique_marks(items: Iterable[Mapping[str, Any]]) -> list[str]:
    marks: list[str] = []
    for item in items:
        mark = item.get("mark")
        if mark and mark not in marks:
            marks.append(str(mark))
    return marks


def _unique_elevs(items: Iterable[Mapping[str, Any]]) -> list[float]:
    values: list[float] = []
    for item in items:
        value = item.get("elevation_m")
        if value is None or value in values:
            continue
        values.append(float(value))
    return values


def _has_role(item: Mapping[str, Any], role: str) -> bool:
    return role in (item.get("roles") or ())


def _thickness_from_text(raw_text: str) -> float:
    raw = float(raw_text)
    return raw / 1000.0 if raw >= 20 else raw


def _center(record: Mapping[str, Any]) -> tuple[float, float] | None:
    for key in ("center", "plan_center", "point"):
        value = record.get(key)
        if isinstance(value, (list, tuple)) and len(value) >= 2:
            return float(value[0]), float(value[1])
    bbox = record.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) >= 4:
        return ((float(bbox[0]) + float(bbox[2])) / 2.0, (float(bbox[1]) + float(bbox[3])) / 2.0)
    return None


def _source_refs(record: Mapping[str, Any]) -> list[str]:
    refs: list[str] = []
    for item in record.get("source_refs") or ():
        if isinstance(item, Mapping):
            value = item.get("source_record_id") or item.get("source_ref") or item
        else:
            value = item
        text = str(value) if value else ""
        if text and text not in refs:
            refs.append(text)
    return refs


def _merge(*groups: Iterable[Any]) -> list[str]:
    merged: list[str] = []
    for group in groups:
        for item in group:
            text = str(item)
            if text and text not in merged:
                merged.append(text)
    return merged


def _region_id(items: Sequence[Mapping[str, Any]], sheet: Mapping[str, Any]) -> str:
    drawing = str(sheet.get("drawing_number") or sheet.get("sheet_id") or "sheet")
    marks = _unique_marks(items)
    label = marks[0] if len(marks) == 1 else "cluster"
    return f"detail:{drawing}:{label}"


def _shared_view(items: Iterable[Mapping[str, Any]]) -> str | None:
    views = {item.get("view_ref") for item in items if item.get("view_ref")}
    if len(views) == 1:
        return str(next(iter(views)))
    return None


from cdm_ir.core.io import iter_jsonl as _read_jsonl  # noqa: E402（IO 收敛到 core）

