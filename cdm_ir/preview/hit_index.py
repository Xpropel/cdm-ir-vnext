"""2D hit-index sidecar: bbox + entity keys aligned to a 2D_Shower PNG.

Contract: docs/vnext/interactor-blueprint.md §4.4–§4.5.
Only bbox + keys. No polylines, path, png_url, or fact_ref.
compiler_preview is unaligned: do not write a sidecar.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.preview.hatch_replay import hatch_loops
from cdm_ir.preview.sheet_underlay import (
    TEXT_DXF,
    _coerce_draw_value,
    _line_world,
    _polyline_world,
    _text_label,
    _working_set_entities,
    _working_space_data,
    decode_cad_text,
)
from cdm_ir.spatial.axis_geometry import is_point


SCHEMA_VERSION = "1.0.0"
Y_AXIS = "up"
COORDINATE_FRAME = "world"
# Keep in lockstep with preview.frame.DEFAULT_SHEET_DPI. Defined here so
# cache-key / desktop render can lift 96 without importing matplotlib.
LEGACY_CANVAS_DPI = 96
DISPLAY_SHEET_DPI = 600
ALIGNMENT_RENDER_VIEW = "render_view"
ALIGNMENT_UNAVAILABLE = "unavailable"
PICK_PAD_RATIO = 0.004
ALIGNED_SOURCES = frozenset({"shower_cache", "presenter_cache"})
KIND_CLOSED = frozenset({"stroke", "fill", "text", "dimension"})
FORBIDDEN_KEYS = frozenset({"path", "png_url", "fact_ref", "vertices", "points", "paths"})
_CACHE_PNG_NAME = re.compile(r"^(?P<stem>.+)@(?P<dpi>\d+)\.png$", re.IGNORECASE)
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def is_aligned_render_source(source: str) -> bool:
    return str(source or "") in ALIGNED_SOURCES


def cad_entity_object_id(drawing_id: str, entity: Mapping[str, Any]) -> str | None:
    instance_id, handle = _entity_ids(entity)
    token = instance_id or handle
    if not token:
        return None
    return f"cad-entity:{drawing_id}:{token}"


def raster_dpi(requested: int) -> int:
    """Matplotlib dpi for a client/API dpi token.

    ``96`` is the shipped desktop default and is too soft; it rasters at
    ``DISPLAY_SHEET_DPI`` (600). Other tokens keep the requested raster so
    72/150/300 stay explicit.
    """

    value = int(requested)
    if value == LEGACY_CANVAS_DPI:
        return DISPLAY_SHEET_DPI
    return value


def desktop_png_cache_key(
    project_id: str,
    drawing_id: str,
    kind: str,
    region_id: str,
    dpi: int,
    source_path: Path,
) -> str:
    """Same digest as desktop_bridge.render._cache_key."""

    info = source_path.stat()
    mtime_ns = int(getattr(info, "st_mtime_ns", int(info.st_mtime * 1_000_000_000)))
    size = int(info.st_size)
    raw = (
        f"{project_id}{drawing_id}{kind}{region_id}{int(dpi)}"
        f"r{raster_dpi(dpi)}{mtime_ns}{size}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def png_pixel_size(path: Path) -> list[int] | None:
    if not path.is_file():
        return None
    with path.open("rb") as handle:
        header = handle.read(24)
    if len(header) < 24 or header[:8] != PNG_MAGIC or header[12:16] != b"IHDR":
        return None
    width = int.from_bytes(header[16:20], "big")
    height = int.from_bytes(header[20:24], "big")
    return [width, height]


def axis_view_xyxy(axis) -> list[float]:
    xmin, xmax = axis.get_xlim()
    ymin, ymax = axis.get_ylim()
    return [_num(xmin), _num(ymin), _num(xmax), _num(ymax)]


def pick_pad_world(view_xyxy: Sequence[float]) -> float:
    xmin, ymin, xmax, ymax = (float(item) for item in view_xyxy[:4])
    short = min(abs(xmax - xmin), abs(ymax - ymin))
    return _num(short * PICK_PAD_RATIO)


def world_to_png(
    world_x: float,
    world_y: float,
    view_xyxy: Sequence[float],
    pixel_size: Sequence[int],
) -> tuple[float, float]:
    xmin, ymin, xmax, ymax = (float(item) for item in view_xyxy[:4])
    width, height = float(pixel_size[0]), float(pixel_size[1])
    span_x = xmax - xmin
    span_y = ymax - ymin
    u = 0.0 if abs(span_x) < 1e-15 else (float(world_x) - xmin) / span_x
    v = 0.0 if abs(span_y) < 1e-15 else (ymax - float(world_y)) / span_y
    return u * width, v * height


def png_to_world(
    png_x: float,
    png_y: float,
    view_xyxy: Sequence[float],
    pixel_size: Sequence[int],
) -> tuple[float, float]:
    xmin, ymin, xmax, ymax = (float(item) for item in view_xyxy[:4])
    width, height = float(pixel_size[0]), float(pixel_size[1])
    u = 0.0 if abs(width) < 1e-15 else float(png_x) / width
    v = 0.0 if abs(height) < 1e-15 else float(png_y) / height
    return xmin + u * (xmax - xmin), ymax - v * (ymax - ymin)


def hit_index_path_for_png(png_path: Path) -> Path:
    return Path(png_path).with_suffix(".hit.json")


def parse_cache_png_name(png_path: Path) -> tuple[str, int] | None:
    match = _CACHE_PNG_NAME.match(Path(png_path).name)
    if match is None:
        return None
    return match.group("stem"), int(match.group("dpi"))


def should_write_hit_sidecar(png_path: Path, source: str = "shower_cache") -> bool:
    if not is_aligned_render_source(source):
        return False
    path = Path(png_path)
    if "outputs" in path.parts:
        return False
    return parse_cache_png_name(path) is not None


def build_hit_entities(
    working_set: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    drawing_id: str = "",
    space: str = "world",
) -> list[dict[str, Any]]:
    """One bbox row per painted working-set entity. INSERT skipped; DIMENSION children only."""

    drawing = drawing_id or _payload_str(working_set, "drawing_number", "drawing_id")
    rows: list[dict[str, Any]] = []
    for entity in _working_set_entities(working_set):
        rows.extend(_entity_rows(entity, drawing_id=drawing, space=space))
    return rows


def build_hit_index(
    working_set: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    project_id: str,
    drawing_id: str,
    kind: str,
    region_id: str | None,
    dpi: int,
    source: str,
    cache_key: str,
    view_xyxy: Sequence[float],
    pixel_size: Sequence[int],
    space: str = "world",
) -> dict[str, Any]:
    if not is_aligned_render_source(source):
        raise ValueError(f"refusing to build hit-index for unaligned source {source!r}")
    rows = build_hit_entities(working_set, drawing_id=drawing_id, space=space)
    document = {
        "schema_version": SCHEMA_VERSION,
        "project_id": project_id,
        "drawing_id": drawing_id,
        "kind": kind,
        "region_id": region_id,
        "dpi": int(dpi),
        "source": source,
        "cache_key": cache_key,
        "view_xyxy": [_num(item) for item in view_xyxy[:4]],
        "pixel_size": [int(pixel_size[0]), int(pixel_size[1])],
        "y_axis": Y_AXIS,
        "coordinate_frame": COORDINATE_FRAME,
        "pick_pad_world": pick_pad_world(view_xyxy),
        "alignment": ALIGNMENT_RENDER_VIEW,
        "entities": rows,
    }
    reject_forbidden_fields(document)
    return document


def write_hit_index(path: Path, document: Mapping[str, Any]) -> Path:
    reject_forbidden_fields(document)
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(_dump(document), encoding="utf-8")
    return destination


def write_hit_index_for_png(
    png_path: Path,
    working_set: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    view_xyxy: Sequence[float],
    dpi: int,
    space: str = "world",
    hit_index: Mapping[str, Any] | None = None,
) -> Path | None:
    """Write `{stem}@{dpi}.hit.json` beside an aligned shower PNG. No-op if unaligned."""

    meta = dict(hit_index or {})
    source = str(meta.get("source") or "shower_cache")
    png = Path(png_path)
    if not should_write_hit_sidecar(png, source):
        return None
    pixels = png_pixel_size(png)
    if pixels is None:
        return None
    identity = _resolve_identity(png, working_set, dpi=dpi, view_xyxy=view_xyxy, meta=meta)
    document = build_hit_index(
        working_set,
        project_id=identity["project_id"],
        drawing_id=identity["drawing_id"],
        kind=identity["kind"],
        region_id=identity["region_id"],
        dpi=identity["dpi"],
        source=source,
        cache_key=identity["cache_key"],
        view_xyxy=view_xyxy,
        pixel_size=pixels,
        space=space,
    )
    return write_hit_index(hit_index_path_for_png(png), document)


def load_png_sidecar_cache_key(png_path: Path) -> str | None:
    sidecar = Path(png_path).with_suffix(".json")
    if not sidecar.is_file():
        return None
    try:
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, Mapping):
        return None
    key = payload.get("cache_key")
    return str(key) if key else None


def reject_forbidden_fields(document: Mapping[str, Any]) -> None:
    found = _forbidden_in(document)
    if found:
        raise ValueError(f"hit-index must not contain {sorted(found)}")


def _forbidden_in(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in FORBIDDEN_KEYS:
                found.add(str(key))
            found.update(_forbidden_in(item))
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        for item in value:
            found.update(_forbidden_in(item))
    return found


def _entity_rows(
    entity: Mapping[str, Any],
    *,
    drawing_id: str,
    space: str,
) -> list[dict[str, Any]]:
    dxf = str(entity.get("dxf") or "").upper()
    if dxf == "INSERT":
        return []
    if dxf.startswith("DIMENSION"):
        rows: list[dict[str, Any]] = []
        for child in entity.get("graphics") or ():
            if isinstance(child, Mapping):
                rows.extend(_entity_rows(child, drawing_id=drawing_id, space=space))
        return rows
    object_id = cad_entity_object_id(drawing_id, entity)
    if object_id is None:
        return []
    box = _entity_bbox(entity, space=space)
    if box is None:
        return []
    instance_id, handle = _entity_ids(entity)
    return [
        {
            "object_id": object_id,
            "handle": handle,
            "instance_id": instance_id,
            "dxf": dxf,
            "kind": _row_kind(dxf),
            "bbox": [_num(item) for item in box],
        }
    ]


def _entity_bbox(entity: Mapping[str, Any], *, space: str) -> list[float] | None:
    dxf = str(entity.get("dxf") or "").upper()
    data = _working_space_data(entity, space)
    if dxf == "LINE":
        endpoints = _line_world(data, None)
        if endpoints is None:
            return None
        return _points_bbox((endpoints[0], endpoints[1]))
    if dxf in {"LWPOLYLINE", "POLYLINE"}:
        return _points_bbox(_polyline_world(data, None))
    if dxf in {"CIRCLE", "ARC"}:
        center = _coerce_draw_value(data.get("center"))
        if not is_point(center) or data.get("radius") is None:
            return None
        radius = float(data["radius"])
        return [
            _num(float(center[0]) - radius),
            _num(float(center[1]) - radius),
            _num(float(center[0]) + radius),
            _num(float(center[1]) + radius),
        ]
    if dxf == "HATCH":
        points: list[Any] = []
        for loop in hatch_loops(data, None):
            points.extend(loop)
        return _points_bbox(points)
    if dxf == "SOLID":
        corners = [
            _coerce_draw_value(data.get(key))
            for key in ("corner1", "corner2", "corner4", "corner3")
        ]
        return _points_bbox([point for point in corners if is_point(point)])
    if dxf in TEXT_DXF:
        return _text_bbox(entity, data, dxf)
    return None


def _text_bbox(entity: Mapping[str, Any], data: Mapping[str, Any], dxf: str) -> list[float] | None:
    height_keys = ("text_height", "height") if dxf == "MTEXT" else ("height", "text_height")
    source = {
        "dxf": dxf,
        "text": entity.get("text") or data.get("text") or data.get("text_value") or "",
        "attributes": {
            key: data[key]
            for key in (
                "horiz_alignment",
                "vert_alignment",
                "width_factor",
                "attachment",
                "x_axis_dir",
                "rect_width",
                "linespace_factor",
            )
            if data.get(key) is not None
        },
    }
    label = _text_label(source, data, None, 1.0, height_keys=height_keys)
    if label is None:
        return None
    origin = label.get("origin") or (0.0, 0.0)
    ox, oy = float(origin[0]), float(origin[1])
    height = float(label["height"])
    text = decode_cad_text(str(label.get("text") or ""))
    lines = max(text.count("\n") + str(label.get("text") or "").count("\\P") + 1, 1)
    width_factor = float(label.get("width_factor") or 1.0)
    rect_width = float(label.get("rect_width") or 0.0)
    width = rect_width if rect_width > 0.0 else max(height * max(len(text), 1) * width_factor * 0.6, height)
    box_h = height * lines
    horiz = int(label.get("horiz") or 0)
    vert = int(label.get("vert") or 0)
    if horiz == 1:
        x0, x1 = ox - width / 2.0, ox + width / 2.0
    elif horiz == 2:
        x0, x1 = ox - width, ox
    else:
        x0, x1 = ox, ox + width
    if vert == 3:
        y0, y1 = oy - box_h, oy
    elif vert == 2:
        y0, y1 = oy - box_h / 2.0, oy + box_h / 2.0
    else:
        y0, y1 = oy, oy + box_h
    rotation = float(label.get("rotation") or 0.0)
    if abs(rotation) < 1e-9:
        return [x0, y0, x1, y1]
    return _rotated_aabb((ox, oy), x0, y0, x1, y1, rotation)


def _rotated_aabb(
    origin: tuple[float, float],
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    rotation_deg: float,
) -> list[float]:
    rad = math.radians(rotation_deg)
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    ox, oy = origin
    xs: list[float] = []
    ys: list[float] = []
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        dx, dy = x - ox, y - oy
        xs.append(ox + dx * cos_a - dy * sin_a)
        ys.append(oy + dx * sin_a + dy * cos_a)
    return [min(xs), min(ys), max(xs), max(ys)]


def _points_bbox(points: Sequence[Any]) -> list[float] | None:
    xs: list[float] = []
    ys: list[float] = []
    for point in points:
        if is_point(point):
            xs.append(float(point[0]))
            ys.append(float(point[1]))
    if not xs:
        return None
    return [min(xs), min(ys), max(xs), max(ys)]


def _row_kind(dxf: str) -> str:
    if dxf.startswith("DIMENSION"):
        return "dimension"
    if dxf in TEXT_DXF:
        return "text"
    if dxf in {"HATCH", "SOLID"}:
        return "fill"
    return "stroke"


def _entity_ids(entity: Mapping[str, Any]) -> tuple[str | None, str | None]:
    instance_id = str(entity.get("instance_id") or "").strip() or None
    handle = str(entity.get("handle") or "").strip() or None
    return instance_id, handle


def _resolve_identity(
    png_path: Path,
    working_set: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    dpi: int,
    view_xyxy: Sequence[float],
    meta: Mapping[str, Any],
) -> dict[str, Any]:
    parsed = parse_cache_png_name(png_path)
    stem = parsed[0] if parsed else ""
    file_dpi = parsed[1] if parsed else int(dpi)
    cache_ids = _desktop_cache_ids(png_path)
    drawing_id = str(
        meta.get("drawing_id")
        or _payload_str(working_set, "drawing_number", "drawing_id")
        or (cache_ids[1] if cache_ids else "")
    )
    project_id = str(
        meta.get("project_id")
        or _payload_str(working_set, "project_id")
        or (cache_ids[0] if cache_ids else "")
    )
    kind = str(meta.get("kind") or ("sheet" if stem == "sheet" else "working_set"))
    region_id = meta.get("region_id")
    if "region_id" not in meta:
        if kind == "working_set":
            region_id = _payload_str(working_set, "region", "region_id") or (
                stem if stem and stem != "sheet" else None
            )
        else:
            region_id = None
    cache_key = str(meta.get("cache_key") or "") or load_png_sidecar_cache_key(png_path)
    source_path = meta.get("source_path")
    if not cache_key and source_path:
        cache_key = desktop_png_cache_key(
            project_id,
            drawing_id,
            kind,
            str(region_id or ""),
            file_dpi,
            Path(source_path),
        )
    if not cache_key:
        cache_key = _fallback_cache_key(
            project_id,
            drawing_id,
            kind,
            str(region_id or ""),
            file_dpi,
            view_xyxy,
        )
    return {
        "project_id": project_id,
        "drawing_id": drawing_id,
        "kind": kind,
        "region_id": region_id,
        "dpi": file_dpi,
        "cache_key": cache_key,
    }


def _desktop_cache_ids(png_path: Path) -> tuple[str, str] | None:
    parts = Path(png_path).parts
    for index, part in enumerate(parts):
        if part == "desktop-cache" and index + 2 < len(parts):
            return parts[index + 1], parts[index + 2]
    return None


def _fallback_cache_key(
    project_id: str,
    drawing_id: str,
    kind: str,
    region_id: str,
    dpi: int,
    view_xyxy: Sequence[float],
) -> str:
    raw = json.dumps(
        {
            "project_id": project_id,
            "drawing_id": drawing_id,
            "kind": kind,
            "region_id": region_id,
            "dpi": int(dpi),
            "view_xyxy": [_num(item) for item in view_xyxy[:4]],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _payload_str(working_set: Mapping[str, Any] | Sequence[Mapping[str, Any]], *keys: str) -> str:
    if not isinstance(working_set, Mapping):
        return ""
    for key in keys:
        value = str(working_set.get(key) or "").strip()
        if value:
            return value
    return ""


def _dump(document: Mapping[str, Any]) -> str:
    return json.dumps(document, ensure_ascii=False, indent=2) + "\n"


def _num(value: float) -> float:
    number = float(value)
    if abs(number) < 1e-15:
        return 0.0
    return number


__all__ = [
    "ALIGNED_SOURCES",
    "ALIGNMENT_RENDER_VIEW",
    "ALIGNMENT_UNAVAILABLE",
    "COORDINATE_FRAME",
    "DISPLAY_SHEET_DPI",
    "KIND_CLOSED",
    "LEGACY_CANVAS_DPI",
    "PICK_PAD_RATIO",
    "SCHEMA_VERSION",
    "Y_AXIS",
    "axis_view_xyxy",
    "build_hit_entities",
    "build_hit_index",
    "cad_entity_object_id",
    "desktop_png_cache_key",
    "hit_index_path_for_png",
    "is_aligned_render_source",
    "parse_cache_png_name",
    "pick_pad_world",
    "png_pixel_size",
    "png_to_world",
    "raster_dpi",
    "should_write_hit_sidecar",
    "world_to_png",
    "write_hit_index",
    "write_hit_index_for_png",
]
