"""Sheet / working-set raster. Writes only under .runtime/desktop-cache/."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.preview.hit_index import desktop_png_cache_key, raster_dpi

from .catalog import (
    check_media_name,
    check_token,
    geometry_path,
    get_sheet,
    has_presenter_view,
    load_sheet_header,
    preview_png,
    project_root,
    read_json,
    read_json_prefix,
    resolve_under,
    sheet_drawing_id,
    sheet_package_paths,
)
from .errors import BridgeError
from .hit_index import ensure_hit_index

ALLOWED_DPI = frozenset({72, 96, 150, 300})
DEFAULT_DPI = 96
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
# Lockstep with preview.frame.DEFAULT_FIG_W. 600 remains the raster target;
# this cap only lowers dpi when figsize×dpi would allocate a huge RGBA buffer.
DEFAULT_FIG_W = 16.54
MAX_RASTER_PIXELS = 16_777_216
MIN_RASTER_DPI = 72
_RENDER_LOCKS_GUARD = threading.Lock()
_RENDER_LOCKS: dict[tuple[str, str], threading.Lock] = {}


def matplotlib_available() -> bool:
    try:
        import matplotlib  # noqa: F401
    except Exception:
        return False
    return True


def _sheet_render_lock(project_id: str, drawing_id: str) -> threading.Lock:
    key = (project_id, drawing_id)
    with _RENDER_LOCKS_GUARD:
        lock = _RENDER_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _RENDER_LOCKS[key] = lock
        return lock


def figure_inches(bbox: Sequence[float] | None, *, fig_w: float = DEFAULT_FIG_W) -> tuple[float, float]:
    """Same figsize rule as preview.frame.open_sheet_figure."""

    if bbox is None or len(bbox) < 4:
        return fig_w, fig_w / 1.414213562
    width = float(bbox[2]) - float(bbox[0])
    height = float(bbox[3]) - float(bbox[1])
    aspect = width / max(height, 1.0)
    width_in = fig_w if aspect >= 1 else fig_w * aspect
    height_in = width_in / max(aspect, 1e-9)
    return width_in, height_in


def estimate_raster_pixels(bbox: Sequence[float] | None, dpi: int) -> int:
    width_in, height_in = figure_inches(bbox)
    return int(round(width_in * dpi)) * int(round(height_in * dpi))


def capped_raster_dpi(requested_token: int, bbox: Sequence[float] | None = None) -> int:
    """Keep DISPLAY_SHEET_DPI (600) as the target; only drop when over the pixel cap."""

    target = raster_dpi(int(requested_token))
    pixels = estimate_raster_pixels(bbox, target)
    if pixels <= MAX_RASTER_PIXELS:
        return target
    width_in, height_in = figure_inches(bbox)
    area = max(width_in * height_in, 1e-9)
    actual = max(MIN_RASTER_DPI, int((MAX_RASTER_PIXELS / area) ** 0.5))
    while estimate_raster_pixels(bbox, actual) > MAX_RASTER_PIXELS and actual > MIN_RASTER_DPI:
        actual -= 1
    return actual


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


def _cache_key(
    project_id: str,
    drawing_id: str,
    kind: str,
    region_id: str,
    dpi: int,
    source_path: Path,
) -> str:
    return desktop_png_cache_key(
        project_id, drawing_id, kind, region_id, dpi, source_path,
    )


def _stem_for(kind: str, region_id: str | None) -> str:
    if kind == "working_set":
        return region_id or "working_set"
    return "sheet"


def _write_sidecar(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_sidecar(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    payload = read_json(path)
    return dict(payload) if isinstance(payload, Mapping) else None


def _world_xyxy(payload: Mapping[str, Any], fallback: list[float] | None = None) -> list[float] | None:
    box = payload.get("world_xyxy") or payload.get("frame_bbox")
    if isinstance(box, (list, tuple)) and len(box) >= 4:
        return [float(box[0]), float(box[1]), float(box[2]), float(box[3])]
    return fallback


def _media_url(project_id: str, drawing_id: str, stem: str, dpi: int) -> str:
    return f"/api/v1/media/{project_id}/{drawing_id}/{stem}@{dpi}.png"


def _sheet_package(root: Path, drawing_id: str) -> dict[str, Any]:
    for path in sheet_package_paths(root):
        header = load_sheet_header(path)
        if sheet_drawing_id(path, header) == drawing_id:
            return header
    raise BridgeError("not_found", f"sheet package not found: {drawing_id}")


def _require_matplotlib() -> None:
    if not matplotlib_available():
        raise BridgeError("renderer_unavailable", "matplotlib is not available")


def _raster_fields(requested: int, bbox: Sequence[float] | None) -> dict[str, Any]:
    actual = capped_raster_dpi(requested, bbox)
    fields: dict[str, Any] = {"raster_dpi": actual}
    if actual != raster_dpi(requested):
        fields["dpi_capped"] = True
    return fields


def _render_working_set(
    geometry_file: Path,
    destination: Path,
    dpi: int,
    hit_index: Mapping[str, Any] | None = None,
) -> int:
    _require_matplotlib()
    from cdm_ir.preview.shower import render_working_set

    payload = read_json(geometry_file)
    destination.parent.mkdir(parents=True, exist_ok=True)
    raster = capped_raster_dpi(dpi, _world_xyxy(payload))
    render_working_set(payload, destination, dpi=raster, hit_index=hit_index)
    return raster


def _attach_hit_index(
    result: dict[str, Any],
    *,
    outputs_dir: Path,
    cache_root: Path,
    cache_key: str,
    png_path: Path,
) -> dict[str, Any]:
    status, _document = ensure_hit_index(
        outputs_dir=outputs_dir,
        cache_root=cache_root,
        project_id=str(result["project_id"]),
        drawing_id=str(result["drawing_id"]),
        kind=str(result["kind"]),
        region_id=result.get("region_id"),
        dpi=int(result["dpi"]),
        source=str(result["source"]),
        cache_key=cache_key,
        png_path=png_path,
        pixel_size=result.get("pixel_size"),
    )
    result["hit_index_status"] = status
    return result


def _render_presenter(root: Path, drawing_id: str, destination: Path, dpi: int) -> int:
    _require_matplotlib()
    from cdm_ir.evidence.presenter_view import PresenterView
    from cdm_ir.preview.frame import add_title, open_sheet_figure, save_png
    from cdm_ir.preview.sheet_underlay import collect_sheet_underlay_from_view, draw_sheet_underlay
    from cdm_ir.preview.style import PresenterStyle

    view = PresenterView.open(root)
    sheet = view.sheet(drawing_id)
    underlay = collect_sheet_underlay_from_view(sheet.records())
    header = _sheet_package(root, drawing_id)
    title = str(header.get("title") or drawing_id)
    bbox = tuple(sheet.view_bbox or sheet.frame_bbox)
    presenter = PresenterStyle()
    raster = capped_raster_dpi(dpi, bbox)
    fig, axis = open_sheet_figure(bbox, dpi=raster, style=presenter)
    draw_sheet_underlay(axis, underlay, presenter)
    add_title(axis, bbox, f"{drawing_id}  {title}", style=presenter)
    destination.parent.mkdir(parents=True, exist_ok=True)
    save_png(fig, destination, style=presenter, flatten_gray=True)
    return raster


def render_drawing(
    *,
    outputs_dir: Path,
    cache_root: Path,
    project_id: str,
    drawing_id: str,
    kind: str | None,
    region_id: str | None,
    dpi: int,
) -> dict[str, Any]:
    if dpi not in ALLOWED_DPI:
        raise BridgeError("bad_request", f"dpi must be one of {sorted(ALLOWED_DPI)}")
    drawing = check_token(drawing_id, kind="drawing_id")
    with _sheet_render_lock(project_id, drawing):
        return _render_drawing_unlocked(
            outputs_dir=outputs_dir,
            cache_root=cache_root,
            project_id=project_id,
            drawing_id=drawing,
            kind=kind,
            region_id=region_id,
            dpi=dpi,
        )


def _render_drawing_unlocked(
    *,
    outputs_dir: Path,
    cache_root: Path,
    project_id: str,
    drawing_id: str,
    kind: str | None,
    region_id: str | None,
    dpi: int,
) -> dict[str, Any]:
    root = project_root(outputs_dir, project_id)
    drawing = drawing_id
    sheet = get_sheet(outputs_dir, project_id, drawing)
    resolved_kind = kind or sheet["default_kind"]
    if resolved_kind not in {"sheet", "working_set"}:
        raise BridgeError("render_failed", "no_sheet_raster")
    resolved_region = region_id
    if resolved_kind == "working_set":
        resolved_region = region_id or sheet.get("default_region_id")
        if not resolved_region:
            raise BridgeError("bad_request", "region_id is required for kind=working_set")
        check_token(resolved_region, kind="region_id")
    elif resolved_region:
        check_token(resolved_region, kind="region_id")

    stem = _stem_for(resolved_kind, resolved_region)
    cache_dir = resolve_under(cache_root, project_id, drawing)
    cache_dir.mkdir(parents=True, exist_ok=True)
    png_path = cache_dir / f"{stem}@{dpi}.png"
    meta_path = cache_dir / f"{stem}@{dpi}.json"

    if resolved_kind == "sheet":
        compiler = preview_png(root, drawing)
        if compiler.is_file():
            source = "compiler_preview"
            source_path = compiler
            key = _cache_key(project_id, drawing, resolved_kind, "", dpi, source_path)
            sidecar = _load_sidecar(meta_path)
            cache_hit = bool(sidecar and sidecar.get("cache_key") == key)
            header = _sheet_package(root, drawing)
            result = {
                "project_id": project_id,
                "drawing_id": drawing,
                "kind": resolved_kind,
                "region_id": None,
                "dpi": dpi,
                "source": source,
                "pixel_size": png_pixel_size(compiler),
                "png_url": _media_url(project_id, drawing, stem, dpi),
                "cache_hit": cache_hit,
                "world_xyxy": _world_xyxy(header),
            }
            _write_sidecar(meta_path, {
                **result,
                "cache_key": key,
                "serve_path": str(compiler),
            })
            return _attach_hit_index(
                result,
                outputs_dir=outputs_dir,
                cache_root=cache_root,
                cache_key=key,
                png_path=compiler,
            )
        if has_presenter_view(root):
            source = "presenter_cache"
            entities = root / "presenter-view" / "sheets" / drawing / "entities.jsonl"
            source_path = entities if entities.is_file() else root / "presenter-view" / "manifest.json"
            key = _cache_key(project_id, drawing, resolved_kind, "", dpi, source_path)
            sidecar = _load_sidecar(meta_path)
            cache_hit = bool(
                sidecar
                and sidecar.get("cache_key") == key
                and png_path.is_file()
            )
            if not cache_hit:
                try:
                    _render_presenter(root, drawing, png_path, dpi)
                except BridgeError:
                    raise
                except Exception as error:
                    raise BridgeError("render_failed", f"presenter render failed: {error}") from error
            header = _sheet_package(root, drawing)
            bbox = _world_xyxy(header)
            result = {
                "project_id": project_id,
                "drawing_id": drawing,
                "kind": resolved_kind,
                "region_id": None,
                "dpi": dpi,
                "source": source,
                "pixel_size": png_pixel_size(png_path),
                "png_url": _media_url(project_id, drawing, stem, dpi),
                "cache_hit": cache_hit,
                "world_xyxy": bbox,
                **_raster_fields(dpi, bbox),
            }
            _write_sidecar(meta_path, {**result, "cache_key": key, "serve_path": str(png_path)})
            return _attach_hit_index(
                result,
                outputs_dir=outputs_dir,
                cache_root=cache_root,
                cache_key=key,
                png_path=png_path,
            )
        raise BridgeError("render_failed", "no_sheet_raster")

    geo = geometry_path(outputs_dir, project_id, drawing, str(resolved_region))
    source = "shower_cache"
    key = _cache_key(project_id, drawing, resolved_kind, str(resolved_region), dpi, geo)
    sidecar = _load_sidecar(meta_path)
    cache_hit = bool(sidecar and sidecar.get("cache_key") == key and png_path.is_file())
    if not cache_hit:
        try:
            _render_working_set(
                geo,
                png_path,
                dpi,
                hit_index={
                    "project_id": project_id,
                    "drawing_id": drawing,
                    "kind": resolved_kind,
                    "region_id": resolved_region,
                    "source": source,
                    "cache_key": key,
                    "source_path": geo,
                },
            )
        except BridgeError:
            raise
        except Exception as error:
            raise BridgeError("render_failed", f"working-set render failed: {error}") from error
    header = read_json_prefix(geo, "entities")
    bbox = _world_xyxy(header)
    result = {
        "project_id": project_id,
        "drawing_id": drawing,
        "kind": resolved_kind,
        "region_id": resolved_region,
        "dpi": dpi,
        "source": source,
        "pixel_size": png_pixel_size(png_path),
        "png_url": _media_url(project_id, drawing, stem, dpi),
        "cache_hit": cache_hit,
        "world_xyxy": bbox,
        **_raster_fields(dpi, bbox),
    }
    _write_sidecar(meta_path, {**result, "cache_key": key, "serve_path": str(png_path)})
    return _attach_hit_index(
        result,
        outputs_dir=outputs_dir,
        cache_root=cache_root,
        cache_key=key,
        png_path=png_path,
    )


def resolve_media(
    *,
    outputs_dir: Path,
    cache_root: Path,
    project_id: str,
    drawing_id: str,
    filename: str,
) -> Path:
    project = check_token(project_id, kind="project_id")
    drawing = check_token(drawing_id, kind="drawing_id")
    name = check_media_name(filename)
    stem = name[:-4]
    meta = resolve_under(cache_root, project, drawing, f"{stem}.json")
    sidecar = _load_sidecar(meta)
    if sidecar:
        serve = Path(str(sidecar.get("serve_path") or ""))
        if serve.is_file():
            outputs = outputs_dir.expanduser().resolve()
            cache = cache_root.expanduser().resolve()
            resolved = serve.resolve()
            if resolved.is_relative_to(cache) or resolved.is_relative_to(outputs):
                if resolved.is_relative_to(outputs) and resolved.parent.name != "previews":
                    raise BridgeError("path_escape", "compiler media must be a preview PNG")
                return resolved
    png = resolve_under(cache_root, project, drawing, name)
    if png.is_file():
        return png
    compiler = preview_png(project_root(outputs_dir, project), drawing)
    if compiler.is_file() and stem.startswith("sheet@"):
        return compiler
    raise BridgeError("not_found", f"media not found: {filename}")


def default_kind_for(outputs_dir: Path, project_id: str, drawing_id: str) -> str:
    sheet = get_sheet(outputs_dir, project_id, drawing_id)
    return str(sheet["default_kind"])


__all__ = [
    "ALLOWED_DPI",
    "DEFAULT_DPI",
    "MAX_RASTER_PIXELS",
    "capped_raster_dpi",
    "matplotlib_available",
    "png_pixel_size",
    "render_drawing",
    "resolve_media",
    "default_kind_for",
]
