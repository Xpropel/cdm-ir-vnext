"""Bridge-side hit-index supply: write beside render, GET reads cache only.

Calls ``cdm_ir.preview.hit_index``; does not change shower painting rules.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.preview.hit_index import (
    ALIGNMENT_RENDER_VIEW,
    ALIGNMENT_UNAVAILABLE,
    COORDINATE_FRAME,
    SCHEMA_VERSION,
    Y_AXIS,
    build_hit_index,
    hit_index_path_for_png,
    is_aligned_render_source,
    pick_pad_world,
    png_pixel_size,
    reject_forbidden_fields,
    write_hit_index,
)
from cdm_ir.preview.sheet_underlay import collect_underlay_from_working_set, working_set_view_bbox

from .catalog import (
    check_token,
    geometry_path,
    get_sheet,
    has_presenter_view,
    project_root,
    read_json,
    resolve_under,
)
from .errors import BridgeError

ALLOWED_DPI = frozenset({72, 96, 150, 300})
DEFAULT_DPI = 96
HIT_INDEX_READY = "ready"
HIT_INDEX_UNAVAILABLE = "unavailable"
HIT_INDEX_PENDING = "pending"


def _stem_for(kind: str, region_id: str | None) -> str:
    if kind == "working_set":
        return region_id or "working_set"
    return "sheet"


def _sidecar_world_xyxy(payload: Mapping[str, Any]) -> list[float] | None:
    box = payload.get("world_xyxy") or payload.get("frame_bbox")
    if isinstance(box, (list, tuple)) and len(box) >= 4:
        return [float(box[0]), float(box[1]), float(box[2]), float(box[3])]
    return None


def hit_cache_png(
    cache_root: Path,
    project_id: str,
    drawing_id: str,
    kind: str,
    region_id: str | None,
    dpi: int,
) -> Path:
    stem = _stem_for(kind, region_id)
    return resolve_under(cache_root, project_id, drawing_id, f"{stem}@{dpi}.png")


def unavailable_hit_index(
    *,
    project_id: str,
    drawing_id: str,
    kind: str,
    region_id: str | None,
    dpi: int,
    source: str = "compiler_preview",
    cache_key: str = "",
    view_xyxy: Sequence[float] | None = None,
    pixel_size: Sequence[int] | None = None,
) -> dict[str, Any]:
    box = [float(item) for item in (view_xyxy or (0.0, 0.0, 1.0, 1.0))[:4]]
    pixels = [int(item) for item in (pixel_size or (0, 0))[:2]]
    document = {
        "schema_version": SCHEMA_VERSION,
        "project_id": project_id,
        "drawing_id": drawing_id,
        "kind": kind,
        "region_id": region_id,
        "dpi": int(dpi),
        "source": source,
        "cache_key": cache_key,
        "view_xyxy": box,
        "pixel_size": pixels,
        "y_axis": Y_AXIS,
        "coordinate_frame": COORDINATE_FRAME,
        "pick_pad_world": pick_pad_world(box) if pixels[0] > 0 else 0.0,
        "alignment": ALIGNMENT_UNAVAILABLE,
        "reason_code": "no_aligned_index",
        "entities": [],
    }
    reject_forbidden_fields(document)
    return document


def load_cached_hit_index(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, Mapping):
        return None
    document = dict(payload)
    try:
        reject_forbidden_fields(document)
    except ValueError:
        return None
    return document


def resolve_hit_query(
    *,
    outputs_dir: Path,
    project_id: str,
    drawing_id: str,
    kind: str | None,
    region_id: str | None,
    dpi: int,
) -> dict[str, Any]:
    if dpi not in ALLOWED_DPI:
        raise BridgeError("bad_request", f"dpi must be one of {sorted(ALLOWED_DPI)}")
    project = check_token(project_id, kind="project_id")
    drawing = check_token(drawing_id, kind="drawing_id")
    sheet = get_sheet(outputs_dir, project, drawing)
    resolved_kind = kind or sheet["default_kind"]
    if resolved_kind not in {"sheet", "working_set"}:
        raise BridgeError("bad_request", "kind must be working_set or sheet")
    resolved_region = region_id
    if resolved_kind == "working_set":
        resolved_region = region_id or sheet.get("default_region_id")
        if not resolved_region:
            raise BridgeError("bad_request", "region_id is required for kind=working_set")
        check_token(str(resolved_region), kind="region_id")
    elif resolved_region:
        check_token(resolved_region, kind="region_id")
        resolved_region = None
    return {
        "project_id": project,
        "drawing_id": drawing,
        "kind": resolved_kind,
        "region_id": resolved_region,
        "dpi": int(dpi),
    }


def get_hit_index(
    *,
    outputs_dir: Path,
    cache_root: Path,
    project_id: str,
    drawing_id: str,
    kind: str | None,
    region_id: str | None,
    dpi: int | None,
) -> dict[str, Any]:
    """Read-only cache lookup. Missing sidecar → 200 + alignment=unavailable."""

    resolved = resolve_hit_query(
        outputs_dir=outputs_dir,
        project_id=project_id,
        drawing_id=drawing_id,
        kind=kind,
        region_id=region_id,
        dpi=int(dpi) if dpi is not None else DEFAULT_DPI,
    )
    png = hit_cache_png(
        cache_root,
        resolved["project_id"],
        resolved["drawing_id"],
        resolved["kind"],
        resolved["region_id"],
        resolved["dpi"],
    )
    document = load_cached_hit_index(hit_index_path_for_png(png))
    if document is not None:
        if document.get("alignment") == ALIGNMENT_UNAVAILABLE and not document.get("reason_code"):
            document = dict(document)
            document["reason_code"] = "no_aligned_index"
        return document
    source = "compiler_preview"
    sidecar = _load_png_sidecar(png)
    if isinstance(sidecar, Mapping) and sidecar.get("source"):
        source = str(sidecar.get("source"))
    return unavailable_hit_index(
        project_id=resolved["project_id"],
        drawing_id=resolved["drawing_id"],
        kind=resolved["kind"],
        region_id=resolved["region_id"],
        dpi=resolved["dpi"],
        source=source,
        cache_key=str((sidecar or {}).get("cache_key") or ""),
        view_xyxy=_sidecar_world_xyxy(sidecar) if sidecar else None,
        pixel_size=png_pixel_size(png),
    )


def ensure_hit_index(
    *,
    outputs_dir: Path,
    cache_root: Path,
    project_id: str,
    drawing_id: str,
    kind: str,
    region_id: str | None,
    dpi: int,
    source: str,
    cache_key: str,
    png_path: Path,
    pixel_size: Sequence[int] | None,
) -> tuple[str, dict[str, Any]]:
    """Write an aligned sidecar after render. compiler_preview writes nothing."""

    if not is_aligned_render_source(source):
        return HIT_INDEX_UNAVAILABLE, unavailable_hit_index(
            project_id=project_id,
            drawing_id=drawing_id,
            kind=kind,
            region_id=region_id,
            dpi=dpi,
            source=source,
            cache_key=cache_key,
            view_xyxy=None,
            pixel_size=pixel_size,
        )
    destination = hit_index_path_for_png(png_path)
    existing = load_cached_hit_index(destination)
    if (
        existing is not None
        and existing.get("cache_key") == cache_key
        and existing.get("alignment") == ALIGNMENT_RENDER_VIEW
    ):
        return HIT_INDEX_READY, existing
    pixels = list(pixel_size) if pixel_size and len(pixel_size) >= 2 else png_pixel_size(png_path)
    if pixels is None:
        return HIT_INDEX_UNAVAILABLE, unavailable_hit_index(
            project_id=project_id,
            drawing_id=drawing_id,
            kind=kind,
            region_id=region_id,
            dpi=dpi,
            source=source,
            cache_key=cache_key,
        )
    if kind == "working_set":
        document = _build_working_set_document(
            outputs_dir=outputs_dir,
            project_id=project_id,
            drawing_id=drawing_id,
            region_id=str(region_id or ""),
            dpi=dpi,
            source=source,
            cache_key=cache_key,
            pixel_size=pixels,
        )
    elif source == "presenter_cache":
        document = _build_presenter_document(
            outputs_dir=outputs_dir,
            project_id=project_id,
            drawing_id=drawing_id,
            dpi=dpi,
            source=source,
            cache_key=cache_key,
            pixel_size=pixels,
        )
    else:
        return HIT_INDEX_UNAVAILABLE, unavailable_hit_index(
            project_id=project_id,
            drawing_id=drawing_id,
            kind=kind,
            region_id=region_id,
            dpi=dpi,
            source=source,
            cache_key=cache_key,
            pixel_size=pixels,
        )
    write_hit_index(destination, document)
    return HIT_INDEX_READY, document


def _build_working_set_document(
    *,
    outputs_dir: Path,
    project_id: str,
    drawing_id: str,
    region_id: str,
    dpi: int,
    source: str,
    cache_key: str,
    pixel_size: Sequence[int],
) -> dict[str, Any]:
    geometry = read_json(geometry_path(outputs_dir, project_id, drawing_id, region_id))
    if not isinstance(geometry, Mapping):
        raise BridgeError("render_failed", "working-set geometry is not an object")
    underlay = collect_underlay_from_working_set(geometry)
    view = working_set_view_bbox(underlay, window=_payload_window(geometry))
    return build_hit_index(
        geometry,
        project_id=project_id,
        drawing_id=drawing_id,
        kind="working_set",
        region_id=region_id,
        dpi=dpi,
        source=source,
        cache_key=cache_key,
        view_xyxy=view,
        pixel_size=pixel_size,
    )


def _build_presenter_document(
    *,
    outputs_dir: Path,
    project_id: str,
    drawing_id: str,
    dpi: int,
    source: str,
    cache_key: str,
    pixel_size: Sequence[int],
) -> dict[str, Any]:
    root = project_root(outputs_dir, project_id)
    if not has_presenter_view(root):
        raise BridgeError("not_found", f"presenter-view missing: {drawing_id}")
    from cdm_ir.evidence.presenter_view import PresenterView

    sheet = PresenterView.open(root).sheet(drawing_id)
    view = list(sheet.view_bbox or sheet.frame_bbox)
    rows = _rows_from_presenter_records(sheet.records(), drawing_id)
    document = {
        "schema_version": SCHEMA_VERSION,
        "project_id": project_id,
        "drawing_id": drawing_id,
        "kind": "sheet",
        "region_id": None,
        "dpi": int(dpi),
        "source": source,
        "cache_key": cache_key,
        "view_xyxy": [float(item) for item in view[:4]],
        "pixel_size": [int(pixel_size[0]), int(pixel_size[1])],
        "y_axis": Y_AXIS,
        "coordinate_frame": COORDINATE_FRAME,
        "pick_pad_world": pick_pad_world(view),
        "alignment": ALIGNMENT_RENDER_VIEW,
        "entities": rows,
    }
    reject_forbidden_fields(document)
    return document


def _rows_from_presenter_records(
    records: Sequence[Mapping[str, Any]],
    drawing_id: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        graphic = str(record.get("graphic_kind") or "")
        dxf = str(record.get("dxf") or "").upper()
        if graphic == "insert" or dxf == "INSERT":
            continue
        if graphic == "dimension" or dxf.startswith("DIMENSION"):
            continue
        handle = str(record.get("handle") or "").strip() or None
        if not handle:
            continue
        box = record.get("bbox")
        if not isinstance(box, (list, tuple)) or len(box) < 4:
            continue
        rows.append(
            {
                "object_id": f"cad-entity:{drawing_id}:{handle}",
                "handle": handle,
                "instance_id": None,
                "dxf": dxf,
                "kind": _presenter_row_kind(graphic, dxf),
                "bbox": [float(box[0]), float(box[1]), float(box[2]), float(box[3])],
            }
        )
    return rows


def _presenter_row_kind(graphic: str, dxf: str) -> str:
    if graphic == "text" or dxf in {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}:
        return "text"
    if graphic == "hatch" or dxf in {"HATCH", "SOLID"}:
        return "fill"
    return "stroke"


def _payload_window(working_set: Mapping[str, Any]) -> Sequence[float] | None:
    box = working_set.get("world_xyxy")
    if isinstance(box, Sequence) and not isinstance(box, (str, bytes)) and len(box) >= 4:
        return [float(box[0]), float(box[1]), float(box[2]), float(box[3])]
    return None


def _load_png_sidecar(png_path: Path) -> dict[str, Any] | None:
    sidecar = Path(png_path).with_suffix(".json")
    if not sidecar.is_file():
        return None
    try:
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return dict(payload) if isinstance(payload, Mapping) else None


__all__ = [
    "HIT_INDEX_PENDING",
    "HIT_INDEX_READY",
    "HIT_INDEX_UNAVAILABLE",
    "ensure_hit_index",
    "get_hit_index",
    "hit_cache_png",
    "unavailable_hit_index",
]
