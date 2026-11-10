"""Read-only scan of compiler outputs. Never writes into that tree."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from .errors import BridgeError

SAFE_TOKEN = re.compile(r"^[A-Za-z0-9._#\u4e00-\u9fff-]+$")
SAFE_SESSION = re.compile(r"^[A-Za-z0-9._#:\u4e00-\u9fff-]+$")
SAFE_MEDIA_NAME = re.compile(r"^[A-Za-z0-9._@#\u4e00-\u9fff-]+\.png$")
GEOMETRY_SUFFIX = "-geometry.json"
SHEET_PACKAGE_PREFIX = "sheet-package-"


def check_token(value: str, *, kind: str = "id") -> str:
    text = str(value or "").strip()
    pattern = SAFE_SESSION if kind == "session" else SAFE_TOKEN
    if not text or not pattern.match(text):
        raise BridgeError("path_escape", f"illegal {kind}: {value!r}")
    if ".." in text:
        raise BridgeError("path_escape", f"illegal {kind}: {value!r}")
    return text


def check_media_name(value: str) -> str:
    text = str(value or "").strip()
    if not text or not SAFE_MEDIA_NAME.match(text):
        raise BridgeError("path_escape", f"illegal media name: {value!r}")
    return text


def resolve_under(root: Path, *parts: str) -> Path:
    base = root.expanduser().resolve()
    candidate = base.joinpath(*parts).resolve()
    if candidate != base and not candidate.is_relative_to(base):
        raise BridgeError("path_escape", "path escapes the allowed root")
    return candidate


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_json_prefix(path: Path, stop_key: str = "entities") -> dict[str, Any]:
    """Parse object metadata before a bulky top-level array key."""

    with path.open(encoding="utf-8") as handle:
        chunk = handle.read(65536)
    match = re.search(rf'\n\s*"{re.escape(stop_key)}"\s*:', chunk)
    if match is None:
        payload = read_json(path)
        return dict(payload) if isinstance(payload, Mapping) else {}
    text = chunk[:match.start()].rstrip().rstrip(",") + "\n}"
    payload = json.loads(text)
    return dict(payload) if isinstance(payload, Mapping) else {}


def iter_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            if isinstance(row, Mapping):
                rows.append(dict(row))
    return rows


def project_root(outputs_dir: Path, project_id: str) -> Path:
    token = check_token(project_id, kind="project_id")
    root = resolve_under(outputs_dir, token)
    if not root.is_dir():
        raise BridgeError("not_found", f"project not found: {project_id}")
    if not (root / "workspace.json").is_file() and not (root / "sheet-packages").is_dir():
        raise BridgeError("not_found", f"project not found: {project_id}")
    return root


def geometry_dir(root: Path) -> Path:
    return root / "components" / "sheet_regions"


def list_geometry_files(root: Path, drawing_id: str | None = None) -> list[Path]:
    folder = geometry_dir(root)
    if not folder.is_dir():
        return []
    prefix = f"{drawing_id}-" if drawing_id else ""
    paths = [
        path for path in folder.iterdir()
        if path.is_file() and path.name.endswith(GEOMETRY_SUFFIX)
        and (not prefix or path.name.startswith(prefix))
    ]
    return sorted(paths, key=lambda item: item.name)


def region_id_from_geometry(drawing_id: str, path: Path) -> str:
    name = path.name
    head = f"{drawing_id}-"
    if not name.startswith(head) or not name.endswith(GEOMETRY_SUFFIX):
        return path.stem
    return name[len(head):-len(GEOMETRY_SUFFIX)]


def preview_png(root: Path, drawing_id: str) -> Path:
    return root / "previews" / f"{drawing_id}.png"


def list_preview_pngs(root: Path) -> list[Path]:
    folder = root / "previews"
    if not folder.is_dir():
        return []
    return sorted(
        path for path in folder.iterdir()
        if path.is_file() and path.suffix.lower() == ".png"
    )


def has_presenter_view(root: Path) -> bool:
    view = root / "presenter-view"
    return view.is_dir() and (view / "manifest.json").is_file()


def has_building_model(root: Path) -> bool:
    return (root / "building-model" / "building_objects.jsonl").is_file()


def has_l7_geometry(root: Path) -> bool:
    return (root / "geometry" / "parametric_geometries.jsonl").is_file()


def load_workspace(root: Path) -> dict[str, Any]:
    path = root / "workspace.json"
    if not path.is_file():
        return {}
    payload = read_json(path)
    return dict(payload) if isinstance(payload, Mapping) else {}


def sheet_package_paths(root: Path) -> list[Path]:
    """The sheet packages this project has, one per sheet.

    A package is named after the drawing number when the title block yields
    one and after the frame handle when it does not, so recompiling a project
    whose title blocks have since been read renames every package and leaves
    the previous run's file beside it. The folder then holds two packages per
    sheet carrying the same sheet_id and the same entities, and every consumer
    that walks the folder counts each sheet twice -- the census writes two
    catalog facts per sheet, the project sheet_count doubles, and so does the
    denominator of anything measured against it.

    Reading each header to collapse them costs a partial read per file, which
    is the price of the folder listing not being the sheet set.
    """

    folder = root / "sheet-packages"
    if not folder.is_dir():
        return []
    paths = [
        path for path in folder.iterdir()
        if path.is_file()
        and path.name.startswith(SHEET_PACKAGE_PREFIX)
        and path.suffix == ".json"
    ]
    return _one_package_per_sheet(sorted(paths, key=lambda item: item.name))


def _one_package_per_sheet(paths: list[Path]) -> list[Path]:
    """Keep the package that names its own drawing number, one per sheet_id.

    Naming its drawing number is what makes a package the newer of the pair:
    the older run had no number to write, which is why its file is named after
    the frame instead. A package that cannot say which sheet it belongs to has
    nothing to collapse on and is kept as it stands rather than dropped.
    """

    chosen: dict[str, tuple[Path, bool]] = {}
    order: list[str] = []
    for path in paths:
        header = load_sheet_header(path)
        sheet_id = str(header.get("sheet_id") or "").strip()
        key = sheet_id or f"package:{path.name}"
        names_itself = bool(str(header.get("drawing_number") or "").strip())
        previous = chosen.get(key)
        if previous is None:
            chosen[key] = (path, names_itself)
            order.append(key)
        elif names_itself and not previous[1]:
            chosen[key] = (path, names_itself)
    return [chosen[key][0] for key in order]


def load_sheet_header(path: Path) -> dict[str, Any]:
    return read_json_prefix(path, "entities")


def sheet_drawing_id(path: Path, header: Mapping[str, Any]) -> str:
    """Canonical drawing id for a sheet package.

    Falls back to the package filename when drawing_number is empty
    (e.g. supplemental sheets from frames without an attributed title block),
    so every consumer resolves the same id that list_sheets advertises.
    """
    drawing_id = str(header.get("drawing_number") or "").strip()
    if drawing_id:
        return drawing_id
    stem = path.stem
    return stem[len(SHEET_PACKAGE_PREFIX):] if stem.startswith(SHEET_PACKAGE_PREFIX) else stem


def load_sheet_titles(root: Path) -> dict[str, str]:
    return _sheet_context_values(root, "original_title")


def load_sheet_numbers(root: Path) -> dict[str, str]:
    """drawing id → title-block sheet number as written ("6/33")."""

    return _sheet_context_values(root, "title_block_drawing_number")


def _sheet_context_values(root: Path, field: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for row in iter_jsonl(root / "documents" / "sheet_contexts.jsonl"):
        drawing = str(row.get("drawing_number") or "").strip()
        value = str(row.get(field) or "").strip()
        if drawing and value and drawing not in values:
            values[drawing] = value
    return values


def default_view(root: Path, drawing_id: str, geometry_files: list[Path]) -> tuple[str, str | None]:
    workspace = load_workspace(root)
    preferred_region = str(workspace.get("default_region_id") or "").strip()
    if preferred_region:
        preferred = geometry_dir(root) / f"{drawing_id}-{preferred_region}-geometry.json"
        if preferred.is_file():
            return "working_set", preferred_region
    if geometry_files:
        return "working_set", region_id_from_geometry(drawing_id, geometry_files[0])
    if preview_png(root, drawing_id).is_file():
        return "sheet", None
    if has_presenter_view(root):
        return "sheet", None
    return "unavailable", None


def list_projects(
    outputs_dir: Path,
    *,
    prefer_ids: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    root = outputs_dir.expanduser().resolve()
    if not root.is_dir():
        raise BridgeError("not_found", f"outputs_dir is not a directory: {root}")
    projects: list[dict[str, Any]] = []
    for child in sorted(root.iterdir(), key=lambda item: item.name):
        if not child.is_dir():
            continue
        if not (child / "workspace.json").is_file() and not (child / "sheet-packages").is_dir():
            continue
        workspace = load_workspace(child)
        disciplines = [
            str(item) for item in (workspace.get("disciplines") or ()) if str(item).strip()
        ]
        title = str(workspace.get("building_name") or "").strip() or child.name
        projects.append({
            "project_id": child.name,
            "title": title,
            "disciplines": disciplines,
            "sheet_count": len(sheet_package_paths(child)),
            "working_set_count": len(list_geometry_files(child)),
            "preview_png_count": len(list_preview_pngs(child)),
            "has_presenter_view": has_presenter_view(child),
            "has_building_model": has_building_model(child),
            "readonly_root": str(child),
        })
    wanted = {str(item) for item in (prefer_ids or ()) if str(item).strip()}
    if wanted:
        preferred = [item for item in projects if item["project_id"] in wanted]
        others = [item for item in projects if item["project_id"] not in wanted]
        projects = preferred + others
    return {"outputs_dir": str(root), "projects": projects}


def list_sheets(outputs_dir: Path, project_id: str) -> dict[str, Any]:
    from cdm_ir.review.evidence_boxes import formal_number_label

    root = project_root(outputs_dir, project_id)
    titles = load_sheet_titles(root)
    numbers = load_sheet_numbers(root)
    sheets: list[dict[str, Any]] = []
    for path in sheet_package_paths(root):
        header = load_sheet_header(path)
        drawing_id = sheet_drawing_id(path, header)
        geos = list_geometry_files(root, drawing_id)
        kind, region_id = default_view(root, drawing_id, geos)
        title = str(header.get("title") or "").strip() or titles.get(drawing_id) or drawing_id
        scale = header.get("scale_factor")
        row = {
            "drawing_id": drawing_id,
            "sheet_ref": str(header.get("sheet_id") or "") or None,
            "title": title,
            "entity_count": int(header.get("entity_count") or 0),
            "scale_factor": float(scale) if scale is not None else None,
            "has_sheet_png": preview_png(root, drawing_id).is_file(),
            "working_set_count": len(geos),
            "default_kind": kind,
            "default_region_id": region_id,
        }
        number = (
            str(header.get("title_block_drawing_number") or "").strip()
            or numbers.get(drawing_id, "")
        )
        if number:
            row["title_block_drawing_number"] = formal_number_label(number)
        sheets.append(row)
    return {"project_id": project_id, "sheets": sheets}


def get_sheet(outputs_dir: Path, project_id: str, drawing_id: str) -> dict[str, Any]:
    drawing = check_token(drawing_id, kind="drawing_id")
    payload = list_sheets(outputs_dir, project_id)
    for sheet in payload["sheets"]:
        if sheet["drawing_id"] == drawing:
            return sheet
    raise BridgeError("not_found", f"sheet not found: {drawing_id}")


def list_regions(outputs_dir: Path, project_id: str, drawing_id: str) -> dict[str, Any]:
    root = project_root(outputs_dir, project_id)
    drawing = check_token(drawing_id, kind="drawing_id")
    regions: list[dict[str, Any]] = []
    for path in list_geometry_files(root, drawing):
        region_id = region_id_from_geometry(drawing, path)
        header = read_json_prefix(path, "entities")
        label = str(header.get("region") or "").strip() or region_id
        relpath = str(path.relative_to(root)).replace("\\", "/")
        regions.append({
            "region_id": region_id,
            "label": label,
            "geometry_relpath": relpath,
            "in_count": int(header.get("in_count") or 0),
        })
    return {"project_id": project_id, "drawing_id": drawing, "regions": regions}


def geometry_path(outputs_dir: Path, project_id: str, drawing_id: str, region_id: str) -> Path:
    root = project_root(outputs_dir, project_id)
    drawing = check_token(drawing_id, kind="drawing_id")
    region = check_token(region_id, kind="region_id")
    path = resolve_under(geometry_dir(root), f"{drawing}-{region}{GEOMETRY_SUFFIX}")
    if not path.is_file():
        raise BridgeError("not_found", f"working set not found: {drawing}/{region}")
    return path


def iter_shower3d_indexes(*roots: Path | None) -> list[Path]:
    """Find 3D_Shower Canvas packages under compiler outputs or artifacts."""

    found: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        if root is None:
            continue
        try:
            base = root.expanduser().resolve()
        except OSError:
            continue
        if not base.is_dir():
            continue
        candidates = [
            base / "3D_Shower" / "index.html",
            base / "outputs" / "3D_Shower" / "index.html",
        ]
        artifacts = base / "artifacts" / "render3d"
        if artifacts.is_dir():
            try:
                children = sorted(artifacts.iterdir(), key=lambda item: item.name)
            except OSError:
                children = []
            for child in children:
                if child.is_dir():
                    candidates.append(child / "3D_Shower" / "index.html")
        for path in candidates:
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if resolved in seen or not resolved.is_file():
                continue
            seen.add(resolved)
            found.append(resolved)
    return found


def readiness_3d(
    outputs_dir: Path,
    project_id: str,
    *,
    artifacts_root: Path | None = None,
) -> dict[str, Any]:
    root = project_root(outputs_dir, project_id)
    building = has_building_model(root)
    l7 = has_l7_geometry(root)
    packages = iter_shower3d_indexes(root, artifacts_root)
    secondary: list[str] = []
    if not building:
        secondary.append("missing_building_model")
    if not l7:
        secondary.append("missing_l7_geometry")
    if packages:
        return {
            "ready": True,
            "has_building_model": building,
            "has_l7_geometry": l7,
            "artifact_kind": "shower3d_canvas",
            "interactive": True,
            "reason_codes": secondary,
            "producer": "cdm_ir.preview.shower3d",
            "note": "已有 3D_Shower Canvas 轴测包，可在展示区旋转查看。building-model 与结构实体几何只是次级提示。",
        }
    return {
        "ready": False,
        "has_building_model": building,
        "has_l7_geometry": l7,
        "artifact_kind": "shower3d_canvas",
        "interactive": False,
        "reason_codes": ["missing_shower3d_package", *secondary],
        "producer": "cdm_ir.preview.shower3d",
        "note": "尚无 3D_Shower Canvas 包。building-model 与结构实体几何只是次级提示，不是 matplotlib PNG。",
    }
