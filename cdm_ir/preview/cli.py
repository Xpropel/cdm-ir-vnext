"""python -m cdm_ir preview：原图底图 + 指定提取器叠层。不重跑提取。

2D_shower 整页（``--underlay-only``）写到 ``outputs/<project>/previews/{id}.png``：
灰黑一墨、切页包名单、LibreDWG raw，不含尺寸叠层、图例、提取器色。

``--geometry PATH.json`` 只画工作集，PNG 写在 JSON 旁（不覆盖 ``previews/{id}.png``）。

``--only UNIT``（可重复）每个提取器一张叠层 PNG：
``components/<unit>/previews/{drawing}-{unit}.png``。
尺寸提取器沿用 ``{drawing}-dimension.png``。多个 ``--only`` 另写
``overlay-previews/{drawing}-combined.png``。底图 ``previews/{id}.png`` 保持干净。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.facts import CadFacts, load_cad_facts
from cdm_ir.core.io import read_jsonl, write_json
from cdm_ir.disciplines import ALL_DISCIPLINES
from cdm_ir.extractors.manifests import EXTRACTOR_OVERLAY_ROLES
from cdm_ir.pipeline.context import PROJECT_ROOT, load_workspace_payload, resolve_output_root
from cdm_ir.projects import load_project_profile
from cdm_ir.pipeline.units import expand_tokens
from cdm_ir.preview.cad_fonts import font_file_index, wait_for_preferred_font
from cdm_ir.preview.frame import (
    DEFAULT_SHEET_DPI,
    add_legend,
    add_title,
    open_sheet_figure,
    save_png,
)
from cdm_ir.preview.overlay import OverlayItem, draw_overlay, underlay_highlights
from cdm_ir.preview.overlays import OVERLAY_ADAPTERS
from cdm_ir.preview.overlays.annotation import legend_handles as annotation_legend_handles
from cdm_ir.preview.overlays.axis import legend_handles as axis_legend_handles
from cdm_ir.preview.overlays.candidates import legend_handles as candidate_legend_handles
from cdm_ir.preview.overlays.dimension import (
    legend_handles as dimension_legend_handles,
    plan_bbox,
)
from cdm_ir.preview.overlays.regions import legend_handles as region_legend_handles
from cdm_ir.preview.overlays.table import legend_handles as table_legend_handles
from cdm_ir.preview.sheet_underlay import (
    collect_sheet_underlay,
    draw_sheet_underlay,
    header_ltscale,
    load_libredwg_document,
    load_sheet_package,
)
from cdm_ir.preview.style import PresenterStyle
from cdm_ir.spatial.axis_geometry import bbox


SUPPORTED_OVERLAYS = tuple(OVERLAY_ADAPTERS)
OVERLAY_TITLE = {
    "dimension_extractor": "尺寸提取器",
    "region_extractor": "区域提取器",
    "sheet_regions": "区域提取器",
    "rect_converter": "矩形转换器",
    "annotation_extractor": "标注提取器",
    "axis_extractor": "轴网提取器",
    "table_extractor": "表格提取器",
    "candidates": "构件候选",
    "slab_extractor": "板提取",
    "beam_extractor": "梁提取",
    "column_extractor": "柱提取",
    "structure_wall_band_extractor": "墙厚带提取",
    "door_extractor": "门提取",
    "window_extractor": "窗提取",
    "opening_symbol_extractor": "洞口符号",
    "area_note_extractor": "面积注写",
    "door_window_schedule_extractor": "门窗表",
    "wall_leaf_extractor": "墙身提取",
    "index_bubble": "索引圈",
    "electrical_circuit_symbol": "电气回路符号",
    "hvac_duct_run": "风管提取",
    "plumbing_pipe_run": "管线提取",
}
OVERLAY_SUFFIX = {
    "dimension_extractor": "dimension",
    "sheet_regions": "sheet_regions",
    "region_extractor": "sheet_regions",
    "annotation_extractor": "annotation_extractor",
    "axis_extractor": "axis_extractor",
    "table_extractor": "table_extractor",
    "candidates": "candidates",
}
OVERLAY_COUNT_KEY = {
    "dimension_extractor": "dimensions",
    "sheet_regions": "regions",
    "region_extractor": "regions",
    "annotation_extractor": "annotations",
    "axis_extractor": "axes",
    "table_extractor": "tables",
    "candidates": "candidates",
}
OVERLAY_LEGEND = {
    "dimension_extractor": dimension_legend_handles,
    "sheet_regions": region_legend_handles,
    "region_extractor": region_legend_handles,
    "annotation_extractor": annotation_legend_handles,
    "axis_extractor": axis_legend_handles,
    "table_extractor": table_legend_handles,
    "candidates": candidate_legend_handles,
}
UNDERLAY_PREVIEW_DIRNAME = "previews"
COMBINED_OVERLAY_DIRNAME = "overlay-previews"
UNDERLAY_MANIFEST = "underlay-manifest.json"


def command_preview(args: argparse.Namespace) -> int:
    if getattr(args, "geometry", None):
        return _command_preview_geometry(args)
    if getattr(args, "underlay_only", False):
        return _command_preview_underlay(args)
    if not args.only:
        print("error: 需要 --only UNIT、--underlay-only 或 --geometry PATH.json", file=sys.stderr)
        return 2
    try:
        units = _resolve_overlay_units(args.only or [])
    except KeyError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    unsupported = [item for item in units if item not in SUPPORTED_OVERLAYS]
    if unsupported:
        print(
            "error: 叠层不支持 "
            + ", ".join(unsupported)
            + "。已支持: "
            + ", ".join(SUPPORTED_OVERLAYS),
            file=sys.stderr,
        )
        return 2
    try:
        output_root = resolve_output_root(
            project=args.project,
            output_root=args.output_root,
        )
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    wait_for_preferred_font("tssdeng.shx", timeout=2.0)
    font_file_index.cache_clear()
    drawings = [item.strip() for item in (args.drawings or []) if item.strip()]
    try:
        payload = preview_overlays(
            output_root,
            units=units,
            drawings=drawings or None,
            dpi=args.dpi,
        )
    except (FileNotFoundError, KeyError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _command_preview_geometry(args: argparse.Namespace) -> int:
    from cdm_ir.preview.shower import preview_geometry_file

    path = Path(args.geometry).expanduser()
    if not path.is_file():
        print(f"error: 找不到 geometry JSON: {path}", file=sys.stderr)
        return 2
    destination = getattr(args, "output", None)
    try:
        payload = preview_geometry_file(
            path,
            destination=destination,
            dpi=int(getattr(args, "dpi", None) or DEFAULT_SHEET_DPI),
        )
    except (FileNotFoundError, OSError, ValueError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _command_preview_underlay(args: argparse.Namespace) -> int:
    wait_for_preferred_font("tssdeng.shx", timeout=2.0)
    font_file_index.cache_clear()
    drawings = [item.strip() for item in (args.drawings or []) if item.strip()]
    try:
        if args.project or args.output_root:
            roots = [
                resolve_output_root(
                    project=args.project,
                    output_root=args.output_root,
                )
            ]
            batch = False
        else:
            roots = list_output_projects(PROJECT_ROOT / "outputs")
            batch = True
        payload = preview_underlay_projects(
            roots,
            drawings=drawings or None,
            dpi=args.dpi,
        )
    except (FileNotFoundError, KeyError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if batch:
        payload["missing_disciplines"] = _missing_disciplines(
            PROJECT_ROOT / "outputs",
            roots,
        )
        write_json(PROJECT_ROOT / "outputs" / UNDERLAY_MANIFEST, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    failed = payload.get("failed_sheets", 0) or payload.get("failed_projects", 0)
    return 1 if failed else 0


def list_sheet_drawings(packages_dir: str | Path) -> list[str]:
    """切页包图号，按文件名 ``sheet-package-{id}.json``。"""

    drawings: list[str] = []
    for path in sorted(Path(packages_dir).glob("sheet-package-*.json")):
        token = path.stem.removeprefix("sheet-package-")
        if token:
            drawings.append(token)
    return drawings


def list_output_projects(outputs_root: str | Path) -> list[Path]:
    """Child dirs that have workspace.json or underlay artifacts."""

    root = Path(outputs_root)
    if not root.is_dir():
        return []
    found = [path for path in root.iterdir() if path.is_dir() and _is_output_project(path)]
    return sorted(found, key=_output_project_sort_key)


def _is_output_project(path: Path) -> bool:
    if (path / "workspace.json").is_file():
        return True
    previews = path / UNDERLAY_PREVIEW_DIRNAME
    if previews.is_dir() and (
        (previews / "manifest.json").is_file() or any(previews.glob("*.png"))
    ):
        return True
    return False


def _output_project_sort_key(path: Path) -> tuple[int, str]:
    payload = load_workspace_payload(path)
    ranks = []
    for item in payload.get("disciplines") or ():
        key = str(item or "").strip()
        if key in ALL_DISCIPLINES:
            ranks.append(ALL_DISCIPLINES.index(key))
    if ranks:
        return (min(ranks), path.name)
    return (len(ALL_DISCIPLINES), path.name)


def _missing_disciplines(outputs_root: Path, found: Sequence[Path]) -> list[str]:
    profile = load_project_profile(outputs_root)
    declared = list(profile.disciplines)
    if not declared and profile.sample_drawings:
        declared = list(profile.sample_drawings)
    present: set[str] = set()
    for path in found:
        present.update(load_project_profile(path).disciplines)
    return [item for item in declared if item not in present]


def preview_underlay_projects(
    output_roots: Sequence[str | Path],
    *,
    drawings: Sequence[str] | None = None,
    dpi: int = DEFAULT_SHEET_DPI,
    style: PresenterStyle | None = None,
) -> dict[str, Any]:
    """2D_shower 整页：每个有切页包的项目出 ``previews/{id}.png``。

    同一 CAD-IR + LibreDWG raw、且切页指纹相同的项目只渲一次，其余硬链到首份 PNG。
    """

    presenter = style or PresenterStyle()
    projects: list[dict[str, Any]] = []
    sheets: list[dict[str, Any]] = []
    cache: dict[tuple[str, str, tuple[Any, ...]], dict[str, Any]] = {}
    for raw_root in output_roots:
        destination = Path(raw_root).expanduser().resolve()
        report = _preview_one_underlay_project(
            destination,
            drawings=drawings,
            dpi=dpi,
            style=presenter,
            cache=cache,
        )
        projects.append(report)
        sheets.extend(report.get("sheets") or [])
        write_json(destination / UNDERLAY_PREVIEW_DIRNAME / "manifest.json", report)
    failed_projects = sum(1 for item in projects if item.get("status") not in {"ok", "aliased"})
    failed_sheets = sum(1 for item in sheets if item.get("status") not in {"ok", "aliased"})
    payload = {
        "kind": "sheet-underlay-previews",
        "description": "2D_shower 整页：sheet presenter，一墨，无提取器叠层/图例",
        "path_convention": "outputs/<project>/previews/{drawing_id}.png",
        "project_count": len(projects),
        "sheet_count": len(sheets),
        "ok_sheets": sum(1 for item in sheets if item.get("status") == "ok"),
        "aliased_sheets": sum(1 for item in sheets if item.get("status") == "aliased"),
        "failed_projects": failed_projects,
        "failed_sheets": failed_sheets,
        "projects": [
            {
                "project": item.get("project"),
                "status": item.get("status"),
                "preview_dir": item.get("preview_dir"),
                "sheet_count": len(item.get("sheets") or []),
                **(
                    {"error": item["error"]}
                    if item.get("error")
                    else {}
                ),
                **(
                    {"aliased_from": item["aliased_from"]}
                    if item.get("aliased_from")
                    else {}
                ),
            }
            for item in projects
        ],
        "sheets": [_sheet_listing(item) for item in sheets],
    }
    return payload


def run_project_underlay_previews(
    output_root: str | Path,
    *,
    drawings: Sequence[str] | None = None,
    dpi: int = DEFAULT_SHEET_DPI,
    style: PresenterStyle | None = None,
) -> dict[str, Any]:
    """Pipeline entry: 300 DPI 2D_shower 整页，一墨，无叠层。按页软失败。"""

    wait_for_preferred_font("tssdeng.shx", timeout=2.0)
    font_file_index.cache_clear()
    return preview_underlay_projects(
        [Path(output_root).expanduser().resolve()],
        drawings=drawings,
        dpi=dpi,
        style=style,
    )


def preview_sheet_underlays(
    output_root: str | Path,
    *,
    drawings: Sequence[str] | None = None,
    dpi: int = DEFAULT_SHEET_DPI,
    facts: CadFacts | None = None,
    raw_records: Sequence[Mapping[str, Any]] | None = None,
    style: PresenterStyle | None = None,
    drawing_ltscale: float = 1.0,
) -> dict[str, Any]:
    """单项目 2D_shower 整页。不读 ``observations.jsonl``，不调用 ``draw_overlay``。"""

    return _preview_one_underlay_project(
        Path(output_root).expanduser().resolve(),
        drawings=drawings,
        dpi=dpi,
        style=style or PresenterStyle(),
        cache=None,
        facts=facts,
        raw_records=raw_records,
        drawing_ltscale=drawing_ltscale,
    )


def _preview_one_underlay_project(
    destination: Path,
    *,
    drawings: Sequence[str] | None,
    dpi: int,
    style: PresenterStyle,
    cache: dict[tuple[str, str, tuple[Any, ...]], dict[str, Any]] | None,
    facts: CadFacts | None = None,
    raw_records: Sequence[Mapping[str, Any]] | None = None,
    drawing_ltscale: float = 1.0,
) -> dict[str, Any]:
    project = destination.name
    preview_dir = destination / UNDERLAY_PREVIEW_DIRNAME
    packages_dir = destination / "sheet-packages"
    if not packages_dir.is_dir():
        return _project_report(
            project,
            preview_dir,
            status="no_sheet_packages",
            error=f"缺少 L2 切页目录: {packages_dir}",
        )
    wanted = [item.strip().upper() for item in drawings] if drawings else None
    available = list_sheet_drawings(packages_dir)
    if wanted is None:
        targets = [item.upper() for item in available]
    else:
        targets = [item for item in wanted if item in {name.upper() for name in available}]
        missing = [item for item in wanted if item not in {name.upper() for name in available}]
        if missing and not targets:
            return _project_report(
                project,
                preview_dir,
                status="error",
                error=f"切页包里没有这些图: {', '.join(missing)}",
            )
    fingerprint = _sheet_fingerprint(packages_dir, targets)
    source_key: tuple[str, str, tuple[Any, ...]] | None = None
    if facts is None or raw_records is None:
        presenter_root = destination / "presenter-view"
        if (presenter_root / "manifest.json").is_file():
            from cdm_ir.evidence.presenter_view import PresenterView

            view = PresenterView.open(destination)
            preview_dir.mkdir(parents=True, exist_ok=True)
            sheets: list[dict[str, Any]] = []
            for drawing in targets:
                sheets.append(
                    _render_underlay_sheet(
                        project=project,
                        drawing=drawing,
                        packages_dir=packages_dir,
                        preview_dir=preview_dir,
                        facts=None,
                        records=(),
                        ltscale=1.0,
                        dpi=dpi,
                        style=style,
                        presenter_view=view,
                    )
                )
            report = _project_report(
                project,
                preview_dir,
                status="ok" if all(item.get("status") == "ok" for item in sheets) else "error",
                sheets=sheets,
                drawings=targets,
            )
            if cache is not None:
                cache[("presenter-view", str(presenter_root.resolve()), fingerprint)] = report
            return report
        try:
            cad_ir = _cad_ir_root(destination)
            raw_path = _libredwg_raw_path(cad_ir)
        except FileNotFoundError as error:
            return _project_report(
                project,
                preview_dir,
                status="missing_libredwg",
                error=str(error),
                drawings=targets,
            )
        if not raw_path.is_file():
            return _project_report(
                project,
                preview_dir,
                status="missing_libredwg",
                error=f"缺少 LibreDWG raw: {raw_path}",
                drawings=targets,
            )
        source_key = (str(cad_ir.resolve()), str(raw_path.resolve()), fingerprint)
        if cache is not None and source_key in cache:
            return _alias_underlay_project(
                destination,
                preview_dir,
                targets,
                cache[source_key],
            )
        loaded = load_cad_facts(cad_ir)
        records, header = load_libredwg_document(raw_path)
        ltscale = header_ltscale(header)
    else:
        loaded = facts
        records = list(raw_records)
        ltscale = drawing_ltscale
    preview_dir.mkdir(parents=True, exist_ok=True)
    sheets: list[dict[str, Any]] = []
    for drawing in targets:
        sheets.append(
            _render_underlay_sheet(
                project=project,
                drawing=drawing,
                packages_dir=packages_dir,
                preview_dir=preview_dir,
                facts=loaded,
                records=records,
                ltscale=ltscale,
                dpi=dpi,
                style=style,
            )
        )
    report = _project_report(
        project,
        preview_dir,
        status="ok" if all(item.get("status") == "ok" for item in sheets) else "error",
        sheets=sheets,
        drawings=targets,
    )
    if cache is not None and source_key is not None:
        cache[source_key] = report
    return report


def _render_underlay_sheet(
    *,
    project: str,
    drawing: str,
    packages_dir: Path,
    preview_dir: Path,
    facts: CadFacts | None,
    records: Sequence[Mapping[str, Any]],
    ltscale: float,
    dpi: int,
    style: PresenterStyle,
    presenter_view: Any = None,
) -> dict[str, Any]:
    png_path = preview_dir / f"{drawing}.png"
    try:
        sheet = load_sheet_package(packages_dir, drawing)
        frame_bbox = bbox(sheet.get("frame_bbox"))
        if frame_bbox is None:
            raise ValueError(f"{drawing} 切页包没有 frame_bbox")
        if presenter_view is not None:
            from cdm_ir.preview.sheet_underlay import collect_sheet_underlay_from_view

            view_sheet = presenter_view.sheet(drawing)
            underlay = collect_sheet_underlay_from_view(view_sheet.records(), style=style)
        else:
            if facts is None:
                raise ValueError("underlay 需要 PresenterView 或 CadFacts")
            underlay = collect_sheet_underlay(
                facts,
                frame_bbox=frame_bbox,
                entities=sheet.get("entities") or (),
                raw_records=records,
                drawing_ltscale=ltscale,
                style=style,
            )
        title = str(sheet.get("title") or "")
        print(f"underlay {project} {drawing} …", file=sys.stderr, flush=True)
        full = _render_sheet(
            drawing=drawing,
            title=title,
            underlay=underlay,
            view_bbox=frame_bbox,
            destination=png_path,
            dpi=dpi,
            style=style,
            flatten_gray=True,
        )
        return {
            "project": project,
            "drawing_id": drawing,
            "png": str(full),
            "pixel_size": _png_pixel_size(full),
            "status": "ok",
            "title": title,
            "sheet_package": sheet.get("_path"),
            "frame_bbox": list(frame_bbox),
            "package_entity_count": sheet.get("entity_count"),
            "underlay": {
                "counts": underlay.counts,
                "skipped": underlay.skipped,
            },
        }
    except Exception as error:  # noqa: BLE001 — per-sheet, continue others
        return {
            "project": project,
            "drawing_id": drawing,
            "png": str(png_path) if png_path.is_file() else None,
            "pixel_size": _png_pixel_size(png_path) if png_path.is_file() else None,
            "status": "error",
            "error": f"{type(error).__name__}: {error}",
        }


def _alias_underlay_project(
    destination: Path,
    preview_dir: Path,
    drawings: Sequence[str],
    source: Mapping[str, Any],
) -> dict[str, Any]:
    preview_dir.mkdir(parents=True, exist_ok=True)
    by_id = {
        str(item.get("drawing_id") or "").upper(): item
        for item in source.get("sheets") or []
    }
    sheets: list[dict[str, Any]] = []
    for drawing in drawings:
        origin = by_id.get(drawing)
        if origin is None or not origin.get("png"):
            sheets.append(
                {
                    "project": destination.name,
                    "drawing_id": drawing,
                    "png": None,
                    "pixel_size": None,
                    "status": "error",
                    "error": f"源项目 {source.get('project')} 没有 {drawing} 底图",
                    "aliased_from": source.get("project"),
                }
            )
            continue
        target = preview_dir / f"{drawing}.png"
        _hardlink_or_copy(Path(str(origin["png"])), target)
        sheets.append(
            {
                "project": destination.name,
                "drawing_id": drawing,
                "png": str(target),
                "pixel_size": origin.get("pixel_size"),
                "status": "aliased",
                "aliased_from": source.get("project"),
                "source_png": origin.get("png"),
            }
        )
    return _project_report(
        destination.name,
        preview_dir,
        status="aliased",
        sheets=sheets,
        drawings=list(drawings),
        aliased_from=str(source.get("project") or ""),
    )


def _project_report(
    project: str,
    preview_dir: Path,
    *,
    status: str,
    sheets: Sequence[Mapping[str, Any]] | None = None,
    drawings: Sequence[str] | None = None,
    error: str | None = None,
    aliased_from: str | None = None,
) -> dict[str, Any]:
    rows = [dict(item) for item in sheets or ()]
    if not rows and drawings and status in {"no_sheet_packages", "missing_libredwg", "error"}:
        rows = [
            {
                "project": project,
                "drawing_id": drawing,
                "png": None,
                "pixel_size": None,
                "status": status,
                "error": error,
            }
            for drawing in drawings
        ]
    report: dict[str, Any] = {
        "kind": "sheet-underlay-previews",
        "description": "2D_shower 整页：sheet presenter，一墨，无提取器叠层/图例",
        "path_convention": f"{project}/{UNDERLAY_PREVIEW_DIRNAME}/{{drawing_id}}.png",
        "project": project,
        "preview_dir": str(preview_dir),
        "status": status,
        "sheets": rows,
    }
    if error:
        report["error"] = error
    if aliased_from:
        report["aliased_from"] = aliased_from
    return report


def _sheet_fingerprint(packages_dir: Path, drawings: Sequence[str]) -> tuple[Any, ...]:
    rows: list[tuple[str, Any, Any]] = []
    for drawing in drawings:
        path = packages_dir / f"sheet-package-{drawing}.json"
        if not path.is_file():
            rows.append((drawing, None, None))
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows.append(
            (
                drawing,
                payload.get("entity_count"),
                _freeze(payload.get("frame_bbox")),
            )
        )
    return tuple(rows)


def _freeze(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, dict):
        return tuple(sorted((str(key), _freeze(item)) for key, item in value.items()))
    return value


def _sheet_listing(item: Mapping[str, Any]) -> dict[str, Any]:
    row = {
        "project": item.get("project"),
        "drawing_id": item.get("drawing_id"),
        "png": item.get("png"),
        "pixel_size": item.get("pixel_size"),
        "status": item.get("status"),
    }
    if item.get("error"):
        row["error"] = item["error"]
    if item.get("aliased_from"):
        row["aliased_from"] = item["aliased_from"]
    return row


def _png_pixel_size(path: Path) -> list[int] | None:
    if not path.is_file():
        return None
    from PIL import Image

    with Image.open(path) as image:
        return [int(image.size[0]), int(image.size[1])]


def _hardlink_or_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        destination.unlink()
    try:
        os.link(source, destination)
    except OSError:
        shutil.copy2(source, destination)


def preview_dimension_extractor(
    output_root: str | Path,
    *,
    drawings: Sequence[str] | None = None,
    dpi: int = DEFAULT_SHEET_DPI,
    facts: CadFacts | None = None,
    raw_records: Sequence[Mapping[str, Any]] | None = None,
    style: PresenterStyle | None = None,
) -> list[dict[str, Any]]:
    payload = preview_overlays(
        output_root,
        units=("dimension_extractor",),
        drawings=drawings,
        dpi=dpi,
        facts=facts,
        raw_records=raw_records,
        style=style,
    )
    return list(payload.get("extractors", {}).get("dimension_extractor") or [])


def preview_overlays(
    output_root: str | Path,
    *,
    units: Sequence[str],
    drawings: Sequence[str] | None = None,
    dpi: int = DEFAULT_SHEET_DPI,
    facts: CadFacts | None = None,
    raw_records: Sequence[Mapping[str, Any]] | None = None,
    style: PresenterStyle | None = None,
) -> dict[str, Any]:
    """Composite underlay + each extractor's unified overlay primitives."""

    destination = Path(output_root).expanduser().resolve()
    cad_ir = _cad_ir_root(destination)
    packages_dir = destination / "sheet-packages"
    if not packages_dir.is_dir():
        raise FileNotFoundError(f"缺少 L2 切页目录: {packages_dir}")
    unit_ids = [item for item in units if item]
    unknown = [item for item in unit_ids if item not in OVERLAY_ADAPTERS]
    if unknown:
        raise KeyError("叠层不支持 " + ", ".join(unknown))
    contexts = {
        str(item.get("drawing_number") or "").upper(): item
        for item in read_jsonl(destination / "documents" / "sheet_contexts.jsonl")
        if item.get("drawing_number")
    }
    presenter = style or PresenterStyle()
    presenter_view = None
    loaded = facts
    records: list[Mapping[str, Any]] = list(raw_records) if raw_records is not None else []
    ltscale = 1.0
    presenter_root = destination / "presenter-view"
    if facts is None and (presenter_root / "manifest.json").is_file():
        from cdm_ir.evidence.presenter_view import PresenterView

        presenter_view = PresenterView.open(destination)
    elif facts is None:
        loaded = load_cad_facts(cad_ir)
        raw_loaded, header = _load_libredwg_document(cad_ir)
        records = list(raw_loaded)
        ltscale = header_ltscale(header)
    elif raw_records is None:
        raw_loaded, header = _load_libredwg_document(cad_ir)
        records = list(raw_loaded)
        ltscale = header_ltscale(header)
    underlay_cache: dict[str, Any] = {}
    sheet_cache: dict[str, dict[str, Any]] = {}
    extractors: dict[str, list[dict[str, Any]]] = {}
    combined_items: dict[str, list[OverlayItem]] = {}
    combined_meta: dict[str, dict[str, Any]] = {}
    explicit = {item.upper() for item in drawings} if drawings else None

    for unit_id in unit_ids:
        adapt = OVERLAY_ADAPTERS[unit_id]
        observations = _load_unit_observations(destination, unit_id)
        if explicit is None:
            wanted = set(observations)
        else:
            wanted = set(explicit)
        preview_dir = destination / "components" / unit_id / "previews"
        preview_dir.mkdir(parents=True, exist_ok=True)
        manifests: list[dict[str, Any]] = []
        for drawing in sorted(wanted):
            observation = observations.get(drawing)
            if observation is None:
                raise KeyError(f"没有这些图的 {unit_id} 观察: {drawing}")
            sheet = sheet_cache.get(drawing)
            if sheet is None:
                sheet = load_sheet_package(packages_dir, drawing)
                sheet_cache[drawing] = sheet
            frame_bbox = bbox(sheet.get("frame_bbox"))
            if frame_bbox is None:
                raise ValueError(f"{drawing} 切页包没有 frame_bbox")
            context = contexts.get(drawing) or {
                "drawing_number": sheet.get("drawing_number") or drawing,
                "original_title": sheet.get("title"),
                "scale": f"1:{int(sheet.get('scale_factor') or 100)}",
            }
            overlay_items, overlay_counts = adapt(
                observation, sheet_context=context, sheet=sheet
            )
            if explicit is None and not overlay_items:
                continue
            if drawing not in underlay_cache:
                print(f"underlay {destination.name} {drawing} …", file=sys.stderr, flush=True)
                if presenter_view is not None:
                    from cdm_ir.preview.sheet_underlay import collect_sheet_underlay_from_view

                    underlay_cache[drawing] = collect_sheet_underlay_from_view(
                        presenter_view.sheet(drawing).records(),
                        style=presenter,
                    )
                else:
                    underlay_cache[drawing] = collect_sheet_underlay(
                        loaded,
                        frame_bbox=frame_bbox,
                        entities=sheet.get("entities") or (),
                        raw_records=records,
                        drawing_ltscale=ltscale,
                        style=presenter,
                    )
            underlay = underlay_cache[drawing]
            title = str(sheet.get("title") or context.get("original_title") or "")
            suffix = OVERLAY_SUFFIX.get(unit_id, unit_id)
            overlay_path = _render_sheet(
                drawing=drawing,
                title=title,
                underlay=underlay,
                view_bbox=frame_bbox,
                destination=preview_dir / f"{drawing}-{suffix}.png",
                dpi=dpi,
                title_extra=OVERLAY_TITLE.get(unit_id, unit_id),
                overlay_items=overlay_items,
                overlay_count=_overlay_count(unit_id, overlay_counts),
                legend_handles=(OVERLAY_LEGEND.get(unit_id) or candidate_legend_handles)(),
                style=presenter,
            )
            manifest: dict[str, Any] = {
                "extractor_id": unit_id,
                "drawing_number": drawing,
                "title": title,
                "sheet_package": sheet.get("_path"),
                "frame_bbox": list(frame_bbox),
                "package_entity_count": sheet.get("entity_count"),
                "overlay_png": str(overlay_path),
                "underlay": {
                    "counts": underlay.counts,
                    "skipped": underlay.skipped,
                },
                "overlay": {
                    **overlay_counts,
                    "item_count": len(overlay_items),
                    "full": str(overlay_path),
                },
            }
            if unit_id == "dimension_extractor":
                manifest.update(
                    _render_dimension_extras(
                        drawing=drawing,
                        title=title,
                        underlay=underlay,
                        frame_bbox=frame_bbox,
                        observation=observation,
                        overlay_items=overlay_items,
                        overlay_counts=overlay_counts,
                        preview_dir=preview_dir,
                        dpi=dpi,
                        style=presenter,
                    )
                )
            write_json(preview_dir / f"{drawing}-manifest.json", manifest)
            manifests.append(manifest)
            combined_items.setdefault(drawing, []).extend(overlay_items)
            combined_meta[drawing] = {
                "title": title,
                "frame_bbox": frame_bbox,
                "sheet": sheet,
            }
        extractors[unit_id] = manifests

    combined_manifests: list[dict[str, Any]] = []
    if len(unit_ids) > 1:
        combined_dir = destination / COMBINED_OVERLAY_DIRNAME
        combined_dir.mkdir(parents=True, exist_ok=True)
        for drawing, items in combined_items.items():
            meta = combined_meta[drawing]
            underlay = underlay_cache[drawing]
            path = _render_sheet(
                drawing=drawing,
                title=str(meta["title"]),
                underlay=underlay,
                view_bbox=meta["frame_bbox"],
                destination=combined_dir / f"{drawing}-combined.png",
                dpi=dpi,
                title_extra="叠层",
                overlay_items=items,
                overlay_count=len(items),
                style=presenter,
            )
            combined_manifests.append(
                {
                    "drawing_number": drawing,
                    "png": str(path),
                    "item_count": len(items),
                    "units": list(unit_ids),
                }
            )

    return {
        "kind": "extractor-overlay-previews",
        "description": "2D_shower + 提取器统一叠层 primitives；每提取器一张 PNG",
        "path_convention": "components/<unit>/previews/{drawing}-{unit}.png",
        "units": list(unit_ids),
        "extractors": extractors,
        "combined": combined_manifests or None,
    }


def _resolve_overlay_units(tokens: Sequence[str]) -> list[str]:
    """Accept overlay adapter ids or canonical pipeline unit ids."""

    units: list[str] = []
    for token in tokens:
        key = str(token).strip()
        if not key:
            continue
        if key in OVERLAY_ADAPTERS:
            if key not in units:
                units.append(key)
            continue
        for unit_id in expand_tokens([key]):
            if unit_id not in units:
                units.append(unit_id)
    return units


def _load_view_transforms(destination: Path) -> dict[str, dict[str, Any]]:
    return {
        str(item.get("drawing_number") or "").upper(): item
        for item in read_jsonl(destination / "spatial-observations" / "view_transforms.jsonl")
        if item.get("drawing_number")
    }


def _view_page_fields(transform: Mapping[str, Any] | None) -> dict[str, Any]:
    record = transform or {}
    payload = record.get("transform") if isinstance(record.get("transform"), Mapping) else {}
    origin = payload.get("view_origin") if isinstance(payload, Mapping) else None
    return {
        "view_transform": record,
        "view_origin": list(origin) if isinstance(origin, Sequence) and not isinstance(origin, (str, bytes)) else None,
    }


def _load_unit_observations(destination: Path, unit_id: str) -> dict[str, dict[str, Any]]:
    if unit_id == "candidates":
        return _load_candidate_observations(destination)
    artifact_id = {
        "region_extractor": "sheet_regions",
        "title_block_extractor": "title_block_ladder",
        "line_bucket_extractor": "line_buckets",
        "block_census_extractor": "block_census",
    }.get(unit_id, unit_id)
    folder = destination / "components" / artifact_id
    if artifact_id == "sheet_regions":
        path = folder / "sheet-regions.jsonl"
    else:
        path = folder / "observations.jsonl"
    if not path.is_file():
        raise FileNotFoundError(f"缺少提取产物: {path}")
    transforms = _load_view_transforms(destination)
    observations: dict[str, dict[str, Any]] = {}
    for item in read_jsonl(path):
        drawing = str(item.get("drawing_number") or "").upper()
        if not drawing:
            continue
        fields = _view_page_fields(transforms.get(drawing))
        if item.get("view_origin") is None:
            item["view_origin"] = fields["view_origin"]
        if "view_transform" not in item:
            item["view_transform"] = fields["view_transform"]
        observations[drawing] = item
    return observations


def _load_candidate_observations(destination: Path) -> dict[str, dict[str, Any]]:
    path = destination / "spatial-observations" / "candidate_groups.jsonl"
    if not path.is_file():
        raise FileNotFoundError(f"缺少提取产物: {path}")
    transforms = _load_view_transforms(destination)
    view_to_drawing = {
        str(item.get("view_ref") or ""): str(item.get("drawing_number") or "").upper()
        for item in transforms.values()
        if item.get("view_ref") and item.get("drawing_number")
    }
    grouped: dict[str, list[dict[str, Any]]] = {}
    for record in read_jsonl(path):
        drawing = str(record.get("drawing_number") or "").upper()
        if not drawing:
            drawing = view_to_drawing.get(str(record.get("view_ref") or ""), "")
        if not drawing:
            continue
        grouped.setdefault(drawing, []).append(record)
    observations: dict[str, dict[str, Any]] = {}
    for drawing, candidates in grouped.items():
        observations[drawing] = {
            "drawing_number": drawing,
            "candidates": candidates,
            **_view_page_fields(transforms.get(drawing)),
        }
    return observations


def _overlay_count(unit_id: str, counts: Mapping[str, Any]) -> int:
    key = OVERLAY_COUNT_KEY.get(unit_id)
    if key and key in counts:
        return int(counts.get(key) or 0)
    roles = EXTRACTOR_OVERLAY_ROLES.get(unit_id)
    if roles:
        return sum(int(counts.get(role) or 0) for role in roles)
    return int(counts.get("item_count") or 0)


def _render_dimension_extras(
    *,
    drawing: str,
    title: str,
    underlay,
    frame_bbox: tuple[float, float, float, float],
    observation: Mapping[str, Any],
    overlay_items: Sequence[OverlayItem],
    overlay_counts: Mapping[str, Any],
    preview_dir: Path,
    dpi: int,
    style: PresenterStyle,
) -> dict[str, Any]:
    full = _render_sheet(
        drawing=drawing,
        title=title,
        underlay=underlay,
        view_bbox=frame_bbox,
        destination=preview_dir / f"{drawing}.png",
        dpi=dpi,
        style=style,
        flatten_gray=True,
    )
    cropped = plan_bbox(observation)
    plan_path = None
    plan_overlay_path = None
    if cropped is not None:
        plan_path = _render_sheet(
            drawing=drawing,
            title=title,
            underlay=underlay,
            view_bbox=cropped,
            destination=preview_dir / f"{drawing}-plan.png",
            dpi=max(dpi, 200),
            style=style,
            flatten_gray=True,
        )
        plan_overlay_path = _render_sheet(
            drawing=drawing,
            title=title,
            underlay=underlay,
            view_bbox=cropped,
            destination=preview_dir / f"{drawing}-plan-dimension.png",
            dpi=max(dpi, 200),
            title_extra="尺寸提取 · 开间",
            overlay_items=overlay_items,
            overlay_count=int(overlay_counts.get("dimensions") or 0),
            legend_handles=dimension_legend_handles(),
            style=style,
        )
    return {
        "full": str(full),
        "plan": str(plan_path) if plan_path else None,
        "dimension": str(preview_dir / f"{drawing}-dimension.png"),
        "plan_dimension": str(plan_overlay_path) if plan_overlay_path else None,
        "overlay": {
            "dimensions": overlay_counts.get("dimensions", 0),
            "elevations": overlay_counts.get("elevations", 0),
            "deferred_elevation": len(observation.get("deferred_elevation") or []),
            "item_count": len(overlay_items),
            "full": str(preview_dir / f"{drawing}-dimension.png"),
            "plan": str(plan_overlay_path) if plan_overlay_path else None,
        },
    }


def _render_sheet(
    *,
    drawing: str,
    title: str,
    underlay,
    view_bbox: tuple[float, float, float, float],
    destination: Path,
    dpi: int,
    title_extra: str = "",
    overlay_items: Sequence[OverlayItem] | None = None,
    overlay_count: int | None = None,
    legend_handles: Sequence | None = None,
    style: PresenterStyle | None = None,
    flatten_gray: bool = False,
) -> Path:
    presenter = style or PresenterStyle()
    fig, axis = open_sheet_figure(view_bbox, dpi=dpi, style=presenter)
    highlights = underlay_highlights(overlay_items) if overlay_items else None
    draw_sheet_underlay(axis, underlay, presenter, highlights=highlights)
    if overlay_items:
        draw_overlay(axis, overlay_items, presenter)
        extra = title_extra or "叠层"
        count = overlay_count if overlay_count is not None else len(overlay_items)
        heading = f"{drawing}  {title}  ·  {extra}  ·  {count} 条"
        add_title(axis, view_bbox, heading, style=presenter)
        if legend_handles:
            add_legend(axis, legend_handles, style=presenter)
    else:
        heading = f"{drawing}  {title}"
        if title_extra:
            heading = f"{heading}  ·  {title_extra}"
        add_title(axis, view_bbox, heading, style=presenter)
    return save_png(fig, destination, style=presenter, flatten_gray=flatten_gray)


def _cad_ir_root(output_root: Path) -> Path:
    payload = load_workspace_payload(output_root)
    raw = ((payload.get("paths") or {}).get("libredwg_cad_ir") or "")
    cad_ir = Path(str(raw)).expanduser()
    if not cad_ir.is_absolute():
        cad_ir = (output_root / cad_ir).resolve()
    if not cad_ir.is_dir():
        raise FileNotFoundError(f"CAD-IR not found: {cad_ir}")
    return cad_ir


def _libredwg_raw_path(cad_ir: Path) -> Path:
    """CAD-IR manifest ``source.export`` + ``source.raw_file`` → raw/libredwg.json."""

    manifest_path = cad_ir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"缺少 CAD-IR manifest: {manifest_path}")
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    source = payload.get("source") if isinstance(payload.get("source"), Mapping) else {}
    export = Path(str(source.get("export") or "")).expanduser()
    raw_file = str(source.get("raw_file") or "raw/libredwg.json")
    raw_path = Path(raw_file).expanduser()
    if not raw_path.is_absolute():
        if not str(export):
            raise FileNotFoundError(f"CAD-IR manifest 没有 source.export: {manifest_path}")
        raw_path = export / raw_path
    return raw_path.resolve()


def _load_libredwg_document(cad_ir: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    path = _libredwg_raw_path(cad_ir)
    if not path.is_file():
        raise FileNotFoundError(f"缺少 LibreDWG raw: {path}")
    return load_libredwg_document(path)


def _load_libredwg_raw(cad_ir: Path) -> list[dict[str, Any]]:
    objects, _header = _load_libredwg_document(cad_ir)
    return objects
