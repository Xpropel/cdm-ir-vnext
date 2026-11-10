"""波⑧ 下游 shim 与 PresenterView → 旧视口形状适配。

几何掏取只认 PresenterView 已钉字段。缺 radius / bbox / 路径端点则跳过，
禁止 9 mm 猜圆、禁止 bbox 中点冒充轴段。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from cdm_ir.evidence.presenter_view import PresenterView, SheetPresenterView
from cdm_ir.primitives.leaders import ViewLine
from cdm_ir.spatial.axis_geometry import (
    bbox as coerce_bbox,
    distance,
    inside,
    is_point,
    pad_bbox,
    point_in_bbox,
    unit,
)

SOURCE_RECORD_RE = re.compile(r"^source-record:libredwg:[0-9a-f]+:([0-9A-Fa-f]+)$")
OCCURRENCE_RE = re.compile(r"^occurrence:")
CAD_REF_RE = re.compile(r"^cad:([0-9A-Fa-f]+)$")
HANDLE_RE = re.compile(r"^[0-9A-Fa-f]+$")
MANIFEST_SCHEMA = "cdm.artifact_manifest/1.0.0"
TZ_SHANGHAI = timezone(timedelta(hours=8))


def try_open_presenter(project_root: str | Path | None) -> PresenterView | None:
    if not project_root:
        return None
    root = Path(project_root)
    if not (root / "presenter-view" / "manifest.json").is_file():
        if root.name == "presenter-view" and (root / "manifest.json").is_file():
            try:
                return PresenterView.open(root.parent)
            except (OSError, FileNotFoundError, json.JSONDecodeError, ValueError):
                return None
        return None
    try:
        return PresenterView.open(root)
    except (OSError, FileNotFoundError, json.JSONDecodeError, ValueError):
        return None


def try_sheet(
    presenter: PresenterView | None,
    drawing_number: str | None,
) -> SheetPresenterView | None:
    if presenter is None or not drawing_number:
        return None
    try:
        return presenter.sheet(str(drawing_number))
    except (OSError, FileNotFoundError, json.JSONDecodeError, ValueError, KeyError):
        return None


def project_root_from_output_dir(output_dir: str | Path | None) -> Path | None:
    if not output_dir:
        return None
    path = Path(output_dir).expanduser().resolve()
    if (path / "presenter-view").is_dir():
        return path
    if path.name == "spatial-observations" and (path.parent / "presenter-view").is_dir():
        return path.parent
    if path.parent.name == "components" and (path.parent.parent / "presenter-view").is_dir():
        return path.parent.parent
    if (path.parent / "presenter-view").is_dir():
        return path.parent
    return None


def sheet_drawings(presenter: PresenterView) -> tuple[str, ...]:
    sheets = presenter.root / "sheets"
    if not sheets.is_dir():
        return ()
    return tuple(sorted(path.name for path in sheets.iterdir() if path.is_dir()))


def canonicalize_evidence_ref(
    value: Any,
    *,
    revision_key: str | None = None,
) -> str | None:
    """cad:HANDLE / 裸 handle → source_record_id。不得把 occurrence: 收成规范键。"""

    if isinstance(value, Mapping):
        for key in ("source_record_id", "cad_object_ref", "handle"):
            found = canonicalize_evidence_ref(value.get(key), revision_key=revision_key)
            if found:
                return found
        return None
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("occurrence:"):
        return None
    if SOURCE_RECORD_RE.match(text):
        return text
    cad = CAD_REF_RE.match(text)
    if cad and revision_key:
        return f"source-record:libredwg:{revision_key}:{cad.group(1)}"
    if HANDLE_RE.match(text) and revision_key:
        return f"source-record:libredwg:{revision_key}:{text}"
    return None


def canonical_circle_radius(record: Mapping[str, Any]) -> float | None:
    geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
    identity = record.get("identity") if isinstance(record.get("identity"), Mapping) else {}
    nested = record.get("circle") if isinstance(record.get("circle"), Mapping) else None
    identity_circle = identity.get("circle") if isinstance(identity.get("circle"), Mapping) else None
    for value in (
        record.get("radius"),
        geometry.get("radius") if geometry else None,
        identity.get("radius") if identity else None,
        nested.get("radius") if nested else None,
        identity_circle.get("radius") if identity_circle else None,
    ):
        try:
            if value is None or value == "":
                continue
            radius = float(value)
        except (TypeError, ValueError):
            continue
        if radius > 0:
            return radius
    return None


def canonical_bbox(record: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    for key in ("bbox", "frame_bbox", "bbox_world", "source_bbox"):
        box = coerce_bbox(record.get(key))
        if box is not None:
            return box
    return None


def canonical_center(record: Mapping[str, Any]) -> tuple[float, float] | None:
    geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
    identity = record.get("identity") if isinstance(record.get("identity"), Mapping) else {}
    for value in (
        geometry.get("center") if geometry else None,
        record.get("center"),
        identity.get("center") if identity else None,
    ):
        if is_point(value):
            return float(value[0]), float(value[1])
    return None


def _xy(value: Any) -> tuple[float, float] | None:
    if not is_point(value):
        return None
    return float(value[0]), float(value[1])


def _linetype_center(record: Mapping[str, Any]) -> bool:
    resolved = record.get("linetype_resolved")
    if isinstance(resolved, Mapping):
        return str(resolved.get("line_kind") or "") == "center"
    return False


def _resolved_name(record: Mapping[str, Any]) -> str:
    resolved = record.get("linetype_resolved")
    if isinstance(resolved, Mapping):
        return str(resolved.get("name") or "")
    return ""


def circles_from_sheet(
    sheet: SheetPresenterView,
    *,
    paper_scale: float | None = None,
    dxf: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    wanted = {str(item).upper() for item in dxf} if dxf else None
    scale = paper_scale if paper_scale is not None else sheet.scale_denom
    result: list[dict[str, Any]] = []
    for record in sheet.circles():
        if wanted is not None and str(record.get("dxf") or "").upper() not in wanted:
            continue
        geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
        center = _xy(geometry.get("center") if geometry else None)
        try:
            radius = float(geometry.get("radius") if geometry else 0.0)
        except (TypeError, ValueError):
            radius = 0.0
        if center is None or radius <= 0:
            continue
        paper_d = geometry.get("paper_diameter_mm") if geometry else None
        if paper_d is None and scale:
            paper_d = 2.0 * radius / float(scale)
        result.append(
            {
                "center": center,
                "center_local": center,
                "radius": radius,
                "paper_diameter_mm": paper_d,
                "paper_scale": scale,
                "bbox": record.get("bbox"),
                "graphic": ("circle",),
                "signature": ("circle",),
                "layer_name": str(record.get("layer_name") or ""),
                "linetype_center": _linetype_center(record),
                "source_record_id": record.get("source_record_id"),
                "occurrence_id": record.get("occurrence_id"),
                "cad_object_ref": record.get("cad_object_ref"),
                "handle": str(record.get("handle") or ""),
                "dxf": str(record.get("dxf") or ""),
            }
        )
    return result


def texts_from_sheet(sheet: SheetPresenterView) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for record in sheet.texts():
        block = record.get("text") if isinstance(record.get("text"), Mapping) else {}
        value = str((block or {}).get("content") or "").strip()
        if not value:
            continue
        insertion = _xy((block or {}).get("insertion"))
        box = coerce_bbox(record.get("bbox") or (block or {}).get("bbox"))
        if insertion is None and box is not None:
            insertion = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
        if insertion is None:
            continue
        height = (block or {}).get("height")
        result.append(
            {
                "value": value,
                "center": insertion,
                "center_local": insertion,
                "bbox": list(box) if box else None,
                "handle": str(record.get("handle") or ""),
                "source_record_id": record.get("source_record_id"),
                "occurrence_id": record.get("occurrence_id"),
                "cad_object_ref": record.get("cad_object_ref"),
                "layer_name": record.get("layer_name") or (block or {}).get("layer_name"),
                "height": height,
                "rotation": (block or {}).get("rotation_deg"),
                "dxf": str(record.get("dxf") or (block or {}).get("dxf") or ""),
            }
        )
    return result


def paths_from_sheet(
    sheet: SheetPresenterView,
    *,
    include_arcs: bool = True,
) -> list[Any]:
    from cdm_ir.disciplines.common.cad_ir_view import ViewPath, _view_path_spans

    result: list[Any] = []
    for record in sheet.paths():
        geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
        start = _xy(geometry.get("start") if geometry else None)
        end = _xy(geometry.get("end") if geometry else None)
        if start is None or end is None:
            continue
        result.append(
            ViewPath(
                start=start,
                end=end,
                layer_leaf=str(record.get("layer_leaf") or ""),
                linetype=_resolved_name(record),
                dxf=str(record.get("dxf") or "LINE"),
                source_record_id=str(record.get("source_record_id") or ""),
                occurrence_id=str(record.get("occurrence_id") or ""),
                cad_object_ref=record.get("cad_object_ref"),
                handle=str(record.get("handle") or ""),
                points=(start, end),
                closed=False,
            )
        )
    for record in sheet.polylines():
        geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
        points = geometry.get("points") if geometry else None
        if not isinstance(points, Sequence) or len(points) < 2:
            continue
        world = [item for item in (_xy(point) for point in points) if item is not None]
        closed = bool(geometry.get("closed")) if geometry else False
        for start, end, pts in _view_path_spans(world, closed=closed):
            result.append(
                ViewPath(
                    start=start,
                    end=end,
                    layer_leaf=str(record.get("layer_leaf") or ""),
                    linetype=_resolved_name(record),
                    dxf=str(record.get("dxf") or "LWPOLYLINE"),
                    source_record_id=str(record.get("source_record_id") or ""),
                    occurrence_id=str(record.get("occurrence_id") or ""),
                    cad_object_ref=record.get("cad_object_ref"),
                    handle=str(record.get("handle") or ""),
                    points=pts,
                    closed=closed,
                )
            )
    if include_arcs:
        for record in sheet.arcs():
            geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
            start = _xy(geometry.get("start") if geometry else None)
            end = _xy(geometry.get("end") if geometry else None)
            if start is None or end is None:
                continue
            result.append(
                ViewPath(
                    start=start,
                    end=end,
                    layer_leaf=str(record.get("layer_leaf") or ""),
                    linetype=_resolved_name(record),
                    dxf=str(record.get("dxf") or "ARC"),
                    source_record_id=str(record.get("source_record_id") or ""),
                    occurrence_id=str(record.get("occurrence_id") or ""),
                    cad_object_ref=record.get("cad_object_ref"),
                    handle=str(record.get("handle") or ""),
                    points=(start, end),
                    closed=False,
                )
            )
    return result


def view_lines_from_sheet(sheet: SheetPresenterView) -> list[ViewLine]:
    result: list[ViewLine] = []
    for path in paths_from_sheet(sheet, include_arcs=False):
        result.append(path.as_view_line())
    return result


def arcs_from_sheet(sheet: SheetPresenterView) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for record in sheet.arcs():
        geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
        hinge = _xy(geometry.get("center") if geometry else None) or _xy(
            geometry.get("hinge") if geometry else None
        )
        start = _xy(geometry.get("start") if geometry else None)
        end = _xy(geometry.get("end") if geometry else None)
        try:
            radius = float(geometry.get("radius") if geometry else 0.0)
        except (TypeError, ValueError):
            radius = 0.0
        if hinge is None or radius <= 0:
            continue
        radial = []
        if start is not None:
            radial.append(start)
        if end is not None:
            radial.append(end)
        if len(radial) < 2:
            continue
        ordered = tuple(sorted(radial, key=lambda item: (round(item[0], 6), round(item[1], 6))))
        span = geometry.get("span_deg")
        if span is None:
            start_deg = geometry.get("start_angle_deg")
            end_deg = geometry.get("end_angle_deg")
            try:
                if start_deg is not None and end_deg is not None:
                    span = abs(float(end_deg) - float(start_deg))
            except (TypeError, ValueError):
                span = None
        result.append(
            {
                "kind": "door_arc",
                "hinge": hinge,
                "leaf_end": ordered[0],
                "swing_end": ordered[1],
                "radial_ends": ordered,
                "center": hinge,
                "radius": radius,
                "span_deg": span,
                "source_record_id": record.get("source_record_id"),
                "occurrence_id": record.get("occurrence_id"),
                "cad_object_ref": record.get("cad_object_ref"),
                "handle": str(record.get("handle") or ""),
            }
        )
    return result


def axis_lines_from_sheet(
    sheet: SheetPresenterView,
    context: Mapping[str, Any],
    *,
    revision_key: str,
    layer_role: Callable[[str], str],
) -> list[dict[str, Any]]:
    view_bbox = coerce_bbox(context.get("bbox")) or sheet.view_bbox
    result: list[dict[str, Any]] = []
    for record in sheet.paths():
        if str(record.get("dxf") or "").upper() != "LINE":
            continue
        geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
        start = _xy(geometry.get("start") if geometry else None)
        end = _xy(geometry.get("end") if geometry else None)
        if start is None or end is None:
            continue
        box = coerce_bbox(record.get("bbox"))
        if box is None or view_bbox is None or not inside(box, view_bbox):
            continue
        role = layer_role(str(record.get("layer_name") or ""))
        if role == "other":
            continue
        length = distance(start, end)
        direction = unit((end[0] - start[0], end[1] - start[1]))
        if direction is None:
            continue
        handle = str(record.get("handle") or "")
        result.append(
            {
                "start": start,
                "end": end,
                "midpoint": ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0),
                "direction": direction,
                "angle": math.atan2(direction[1], direction[0]) % math.pi,
                "length": length,
                "layer_role": role,
                "layer_name": str(record.get("layer_name") or ""),
                "linetype_center": _linetype_center(record),
                "linetype_resolved": record.get("linetype_resolved"),
                "raw_start": None,
                "raw_end": None,
                "geometry_ref": {
                    "drawing_number": str(context.get("drawing_number") or sheet.drawing_number),
                    "source_record_id": record.get("source_record_id")
                    or f"source-record:libredwg:{revision_key}:{handle}",
                    "occurrence_id": record.get("occurrence_id"),
                    "cad_object_ref": record.get("cad_object_ref"),
                    "cad_geometry_ref": record.get("transform_ref"),
                    "endpoint_basis": "presenter_view",
                },
            }
        )
    return result


def overlay_axis_linetypes(
    lines: Sequence[Mapping[str, Any]],
    sheet: SheetPresenterView,
) -> list[dict[str, Any]]:
    """轴线几何仍走 CAD-IR collect_view_lines；线型证据从 PresenterView 按 occurrence/handle 贴上。

    直接用 presenter paths() 当轴段集合会改聚类中点，连带尺寸 usage 黄金失败。
    """

    by_occurrence: dict[str, tuple[bool, Any]] = {}
    by_handle: dict[str, tuple[bool, Any]] = {}
    for record in sheet.paths():
        if str(record.get("dxf") or "").upper() != "LINE":
            continue
        center = _linetype_center(record)
        resolved = record.get("linetype_resolved")
        occurrence_id = str(record.get("occurrence_id") or "")
        handle = str(record.get("handle") or "")
        if occurrence_id:
            by_occurrence[occurrence_id] = (center, resolved)
        if handle:
            by_handle[handle] = (center, resolved)
    result: list[dict[str, Any]] = []
    for line in lines:
        updated = dict(line)
        ref = updated.get("geometry_ref") if isinstance(updated.get("geometry_ref"), Mapping) else {}
        occurrence_id = str((ref or {}).get("occurrence_id") or "")
        source_id = str((ref or {}).get("source_record_id") or "")
        handle = ""
        match = SOURCE_RECORD_RE.match(source_id)
        if match:
            handle = match.group(1)
        hit = by_occurrence.get(occurrence_id) or by_handle.get(handle)
        if hit is not None:
            updated["linetype_center"] = hit[0]
            if hit[1] is not None:
                updated["linetype_resolved"] = hit[1]
        result.append(updated)
    return result


def dimension_payloads_from_sheet(sheet: SheetPresenterView) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for record in sheet.dimensions():
        handle = str(record.get("handle") or "")
        if not handle:
            continue
        block = record.get("dimension") if isinstance(record.get("dimension"), Mapping) else {}
        result[handle] = {
            "handle": handle,
            "subtype": (block or {}).get("subtype") or "linear",
            "measurement": (block or {}).get("measurement"),
            "dimension_text": (block or {}).get("dimension_text") or "",
            "text_position": None,
            "definition_points": (block or {}).get("definition_points") or {},
            "source_record_id": record.get("source_record_id"),
            "occurrence_id": record.get("occurrence_id"),
            "layer_name": record.get("layer_name"),
            "dxf": str(record.get("dxf") or ""),
        }
    return result


def angular_deferred_from_sheet(sheet: SheetPresenterView) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for record in sheet.dimensions():
        dxf = str(record.get("dxf") or "").upper()
        block = record.get("dimension") if isinstance(record.get("dimension"), Mapping) else {}
        subtype = str((block or {}).get("subtype") or "").lower()
        angular = (
            "ANG" in dxf
            or subtype.startswith("angular")
            or subtype in {"ang2ln", "ang3pt", "angular_2_line", "angular_3_point"}
        )
        if not angular:
            continue
        found.append(
            {
                "schema_id": "cdm.identity_candidate/1.0.0",
                "schema_version": "1.0.0",
                "source_record_id": record.get("source_record_id"),
                "occurrence_id": record.get("occurrence_id"),
                "handle": record.get("handle"),
                "subtype": (block or {}).get("subtype") or dxf,
                "dxf": dxf,
                "reason": "angular_self_check_deferred",
            }
        )
    return found


def sha256_bytes(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes()) if path.is_file() else ""


def consumed_presenter_fingerprint(project_root: Path) -> dict[str, str]:
    manifest = project_root / "presenter-view" / "manifest.json"
    if not manifest.is_file():
        return {}
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    digest = payload.get("artifact_fingerprint")
    return {"presenter_view": str(digest)} if digest else {}


def write_artifact_manifest(
    path: Path,
    *,
    extractor_id: str,
    schema_ids: Sequence[str],
    artifact_path: Path | None,
    consumed: Mapping[str, str] | None = None,
    extra: Mapping[str, Any] | None = None,
    role: str = "truth",
    projects_from: str | None = None,
    source_content_hash: str | None = None,
) -> dict[str, Any]:
    digest = sha256_file(artifact_path) if artifact_path is not None else ""
    payload: dict[str, Any] = {
        "schema_id": MANIFEST_SCHEMA,
        "schema_version": "1.0.0",
        "extractor_id": extractor_id,
        "schema_ids": list(schema_ids),
        "produced_at": datetime.now(TZ_SHANGHAI).replace(microsecond=0).isoformat(),
        "artifact_fingerprint": digest,
        "consumed_fingerprints": dict(consumed or {}),
        "role": role,
        "projects_from": projects_from,
        "source_content_hash": source_content_hash,
    }
    if extra:
        reserved = {
            "schema_id",
            "schema_version",
            "artifact_fingerprint",
            "consumed_fingerprints",
        }
        for key, value in dict(extra).items():
            if key in reserved:
                continue
            payload[key] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return payload


def page_envelope_ids(
    members: Sequence[Mapping[str, Any]],
    *,
    drawing_number: str,
    revision_key: str,
) -> tuple[str, str]:
    for item in members:
        source = str(item.get("source_record_id") or "").strip()
        occ = str(item.get("occurrence_id") or "").strip()
        if SOURCE_RECORD_RE.match(source) and occ:
            return source, occ
        nested = item.get("geometry_ref")
        if isinstance(nested, Mapping):
            source = str(nested.get("source_record_id") or "").strip()
            occ = str(nested.get("occurrence_id") or "").strip()
            if SOURCE_RECORD_RE.match(source) and occ:
                return source, occ
    drawing = str(drawing_number or "PAGE").upper()
    token = hashlib.sha256(drawing.encode("utf-8")).hexdigest()[:8].upper()
    return (
        f"source-record:libredwg:{revision_key}:{token}",
        f"occurrence:page/{drawing}",
    )


def stamp_page_contract(
    row: dict[str, Any],
    *,
    drawing_number: str,
    revision_key: str,
    members: Sequence[Mapping[str, Any]] = (),
    schema_id: str,
) -> dict[str, Any]:
    source, occ = page_envelope_ids(
        tuple(members) or (row,),
        drawing_number=drawing_number,
        revision_key=revision_key,
    )
    row.setdefault("schema_id", schema_id)
    row["schema_version"] = "1.0.0"
    if not SOURCE_RECORD_RE.match(str(row.get("source_record_id") or "")):
        row["source_record_id"] = source
    if not str(row.get("occurrence_id") or "").startswith("occurrence:"):
        row["occurrence_id"] = occ
    if not row.get("evidence_refs"):
        row["evidence_refs"] = [row["source_record_id"]]
    return row


def enrich_identity_record(record: dict[str, Any]) -> dict[str, Any]:
    """给 CandidateGroup 补契约头与 geometry；不改 identity 摘要字段。"""

    kind = str(record.get("candidate_kind") or "")
    identity = record.get("identity") if isinstance(record.get("identity"), Mapping) else {}
    source = str(record.get("source_record_id") or "").strip()
    if not SOURCE_RECORD_RE.match(source):
        source = str(identity.get("source_record_id") or "").strip()
        if SOURCE_RECORD_RE.match(source):
            record["source_record_id"] = source
        else:
            refs = record.get("evidence_refs") or ()
            for ref in refs:
                text = str(ref or "")
                if SOURCE_RECORD_RE.match(text):
                    record["source_record_id"] = text
                    source = text
                    break
    occ = str(record.get("occurrence_id") or identity.get("occurrence_id") or "").strip()
    if occ:
        record["occurrence_id"] = occ
    record.setdefault("schema_id", "cdm.identity_candidate/1.0.0")
    record["schema_version"] = "1.0.0"
    geometry = record.get("geometry")
    if not isinstance(geometry, Mapping) or not geometry.get("type"):
        built = _geometry_from_identity(record, identity, kind)
        if built:
            record["geometry"] = built
    refs = list(record.get("evidence_refs") or [])
    cleaned: list[str] = []
    for item in refs:
        text = str(item or "")
        if text.startswith("source-record:"):
            cleaned.append(text)
        elif text.startswith("occurrence:"):
            if not record.get("occurrence_id"):
                record["occurrence_id"] = text
        elif text.startswith("cad:") or HANDLE_RE.match(text):
            continue
        else:
            cleaned.append(text)
    if source and source not in cleaned:
        cleaned.insert(0, source)
    if cleaned:
        record["evidence_refs"] = cleaned
    return record


def _geometry_from_identity(
    record: Mapping[str, Any],
    identity: Mapping[str, Any],
    kind: str,
) -> dict[str, Any] | None:
    radius = canonical_circle_radius(record) or canonical_circle_radius(identity)
    center = canonical_center(record)
    if kind == "index_bubble" or radius:
        if center is None:
            return None
        if radius is None or radius <= 0:
            return None
        payload = {
            "type": "Circle",
            "center": [center[0], center[1]],
            "radius": radius,
        }
        paper = identity.get("paper_diameter_mm") or record.get("paper_diameter_mm")
        if paper is not None:
            payload["paper_diameter_mm"] = paper
        return payload
    start = _xy(identity.get("start") or record.get("start"))
    end = _xy(identity.get("end") or record.get("end"))
    if start is not None and end is not None:
        return {"type": "Segment", "start": list(start), "end": list(end)}
    hinge = _xy(identity.get("hinge") or record.get("hinge"))
    if hinge is not None:
        try:
            arc_radius = float(identity.get("radius") or record.get("radius") or 0.0)
        except (TypeError, ValueError):
            arc_radius = 0.0
        if arc_radius > 0:
            return {
                "type": "Arc",
                "center": list(hinge),
                "radius": arc_radius,
                "start": list(_xy(identity.get("leaf_end")) or hinge),
                "end": list(_xy(identity.get("swing_end")) or hinge),
            }
    box = canonical_bbox(record) or canonical_bbox(identity)
    if box is not None:
        return {"type": "Rect", "bbox": list(box)}
    return None
