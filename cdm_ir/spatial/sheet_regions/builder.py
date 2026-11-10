"""区域提取器：YOLO 闸门出纸面框。几何钉位置，文字另通道给身份。"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.io import component_write_escape, write_jsonl
from cdm_ir.preview.frame import DEFAULT_UNDERLAY_CONTRAST

from .geometry import center, fully_inside, point_in_box, rect_area
from .yolo import (
    CLASS_ROLES,
    YoloBox,
    boxes_from_raw,
    default_conf,
    default_imgsz,
    default_weights,
    detect_pngs,
    png_pixel_size,
)

SCHEMA_VERSION = "0.7.0"
MATURITY = "locked"
TITLE_SKIP_MARKERS = ("说明", "清单", "目录")
EVIDENCE_CAP = 8
CHANNEL = "yolo"


def blocked_title_marker(title: str) -> str | None:
    """图名含说明/清单/目录。标注提取器仍用；本提取器不再因此空页。"""

    compact = str(title or "")
    for marker in TITLE_SKIP_MARKERS:
        if marker in compact:
            return marker
    return None


def _ref_ids(row: Mapping[str, Any], handle: str | None = None) -> list[str]:
    refs: list[str] = []
    for item in row.get("source_refs") or []:
        if isinstance(item, Mapping) and item.get("source_record_id"):
            refs.append(str(item["source_record_id"]))
        elif isinstance(item, str) and item:
            refs.append(item)
    if handle:
        refs.append(str(handle))
    return list(dict.fromkeys(refs))


def _sample_refs(refs: Sequence[str], cap: int = EVIDENCE_CAP) -> list[str]:
    return list(dict.fromkeys(str(ref) for ref in refs if ref))[:cap]


def legend_regions_from_entities(
    entities: Sequence[Mapping[str, Any]],
    source_texts: Mapping[str, str],
    domain: Sequence[float] | None,
) -> list[dict[str, Any]]:
    """「图例」标题展开成图例区。图例提取器单测仍用；YOLO 闸门不再调用。"""

    from .geometry import clamp_box

    regions: list[dict[str, Any]] = []
    for order, entity in enumerate(entities, start=1):
        if str(entity.get("dxf") or "") not in {"TEXT", "MTEXT"}:
            continue
        handle = str(entity.get("handle") or "")
        value = source_texts.get(handle, "")
        compact = str(value or "").replace(" ", "")
        if "图例" not in compact or len(compact) > 24:
            continue
        box = entity.get("bbox_sheet_mm")
        if not box or len(box) < 4:
            continue
        width = max(float(box[2]) - float(box[0]), 1.0)
        height = max(float(box[3]) - float(box[1]), 1.0)
        seat = (
            float(box[0]) - width * 2.0,
            float(box[1]) - height * 22.0,
            float(box[2]) + width * 8.0,
            float(box[3]) + height * 1.5,
        )
        clamped = clamp_box(seat, domain) if domain is not None else list(seat)
        if not clamped:
            clamped = list(seat)
        regions.append(
            {
                "kind": "图例区",
                "label": "图例" if len(regions) == 0 else f"图例{order}",
                "name": "图例区",
                "channel": "legend_title",
                "bbox": [round(float(value), 1) for value in clamped],
                "area": round(rect_area(clamped), 1),
                "trim": None,
                "bbox_before_trim": None,
                "role": "legend",
                "has_table": False,
                "inside": None,
                "member_count": 1,
                "evidence_refs": _sample_refs(_ref_ids(entity, handle or None)),
            }
        )
    return regions


def _occupancy(
    entities: Sequence[Mapping[str, Any]],
    box: Sequence[float],
) -> tuple[int, list[str]]:
    refs: list[str] = []
    count = 0
    for entity in entities:
        sheet_box = entity.get("bbox_sheet_mm")
        if not sheet_box:
            continue
        if not point_in_box(center(sheet_box), box):
            continue
        count += 1
        handle = str(entity.get("handle") or "")
        refs.extend(_ref_ids(entity, handle or None))
    return count, _sample_refs(refs)


def _sheet_result(
    package: Mapping[str, Any],
    *,
    status: str,
    regions: Sequence[Mapping[str, Any]],
    group_meta: Mapping[str, Any],
    reason: str | None = None,
) -> dict[str, Any]:
    paper = package.get("sheet_mm_size") or [0.0, 0.0]
    frame = package.get("frame_bbox")
    types = [str(item) for item in group_meta.get("view_types") or () if item]
    row = {
        "schema_version": SCHEMA_VERSION,
        "maturity": MATURITY,
        "status": status,
        "drawing_number": package.get("drawing_number"),
        "sheet_id": package.get("sheet_id"),
        "title": package.get("title"),
        "paper_mm": [float(paper[0]), float(paper[1])] if len(paper) >= 2 else [0.0, 0.0],
        "frame_bbox": list(frame) if frame else None,
        "view_types": types,
        "group_meta": dict(group_meta),
        "closed_bodies": 0,
        "leftover_regions": [],
        "legend_regions": [],
        "regions": [dict(item) for item in regions],
        "dropped": [],
    }
    if reason:
        row["reason"] = reason
    return row


def _attach_inside(regions: list[dict[str, Any]]) -> None:
    ordered = sorted(regions, key=lambda item: float(item.get("area") or 0.0), reverse=True)
    for index, item in enumerate(ordered):
        box = item.get("bbox")
        if not box:
            continue
        host = next(
            (
                bigger
                for bigger in ordered[:index]
                if bigger.get("bbox") and fully_inside(box, bigger["bbox"])
            ),
            None,
        )
        if host is not None:
            item["inside"] = host.get("id")


def regions_from_boxes(
    boxes: Sequence[YoloBox],
    *,
    entities: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    by_kind: dict[str, list[YoloBox]] = defaultdict(list)
    for item in boxes:
        by_kind[item.kind].append(item)
    regions: list[dict[str, Any]] = []
    for kind in CLASS_ROLES:
        group = by_kind.get(kind) or []
        for order, item in enumerate(group, start=1):
            box = list(item.bbox_sheet_mm)
            member_n, refs = _occupancy(entities, box)
            label = kind if len(group) == 1 else f"{kind}{order}"
            regions.append(
                {
                    "id": f"{kind}-{order}",
                    "kind": kind,
                    "label": label,
                    "name": kind,
                    "channel": CHANNEL,
                    "bbox": box,
                    "bbox_png": [round(value, 1) for value in item.bbox_png],
                    "area": round(rect_area(box), 1),
                    "trim": None,
                    "bbox_before_trim": None,
                    "role": CLASS_ROLES[kind],
                    "has_table": kind == "表格",
                    "inside": None,
                    "member_count": member_n,
                    "confidence": round(item.confidence, 4),
                    "evidence_refs": refs,
                }
            )
    _attach_inside(regions)
    return [
        {
            "id": item.get("id"),
            "kind": item["kind"],
            "label": item["label"],
            "name": item["name"],
            "channel": item["channel"],
            "bbox": item["bbox"],
            "bbox_png": item.get("bbox_png"),
            "area": item["area"],
            "trim": item.get("trim"),
            "bbox_before_trim": item.get("bbox_before_trim"),
            "role": item["role"],
            "has_table": bool(item.get("has_table")),
            "inside": item.get("inside"),
            "member_count": item.get("member_count") or 0,
            "confidence": item.get("confidence"),
            "evidence_refs": _sample_refs(item.get("evidence_refs") or []),
        }
        for item in regions
    ]


def partition_sheet_regions(
    package: Mapping[str, Any],
    *,
    detections: Sequence[Mapping[str, Any]] | Sequence[YoloBox] = (),
    view_types: Sequence[str] = (),
    png_path: str | Path | None = None,
    png_size: Sequence[int] | None = None,
    detector_meta: Mapping[str, Any] | None = None,
    status: str = "extracted",
    reason: str | None = None,
    **_legacy: Any,
) -> dict[str, Any]:
    """把 YOLO 框写成一页观察。detections 可注入，单测不跑权重。"""

    del _legacy
    types = [str(item) for item in view_types if item]
    paper = package.get("sheet_mm_size") or [0.0, 0.0]
    paper_mm = [float(paper[0]), float(paper[1])] if len(paper) >= 2 else [0.0, 0.0]
    meta = {
        "source": CHANNEL,
        "view_types": types,
        "object_channel": CHANNEL,
        "leftover_source": "none",
        **dict(detector_meta or {}),
    }
    if png_path:
        meta["png"] = str(png_path)
    if png_size and len(png_size) >= 2:
        meta["png_size"] = [int(png_size[0]), int(png_size[1])]
    if status != "extracted":
        return _sheet_result(
            package,
            status=status,
            regions=[],
            group_meta=meta,
            reason=reason,
        )
    parsed: list[YoloBox] = []
    for item in detections or ():
        if isinstance(item, YoloBox):
            parsed.append(item)
            continue
        if not isinstance(item, Mapping):
            continue
        if item.get("bbox_sheet_mm"):
            box = [float(value) for value in item["bbox_sheet_mm"][:4]]
            kind = str(item.get("kind") or "")
            if kind not in CLASS_ROLES or box[2] <= box[0] or box[3] <= box[1]:
                continue
            png_box = item.get("bbox_png") or [0.0, 0.0, 0.0, 0.0]
            parsed.append(
                YoloBox(
                    kind=kind,
                    confidence=float(item.get("confidence") or 0.0),
                    bbox_png=(
                        float(png_box[0]),
                        float(png_box[1]),
                        float(png_box[2]),
                        float(png_box[3]),
                    ),
                    bbox_sheet_mm=(box[0], box[1], box[2], box[3]),
                )
            )
            continue
        if png_size and paper_mm[0] > 0:
            parsed.extend(
                boxes_from_raw([item], png_size=png_size, paper_mm=paper_mm)
            )
    regions = regions_from_boxes(parsed, entities=package.get("entities") or [])
    meta["region_count"] = len(regions)
    meta["class_counts"] = {
        kind: sum(1 for item in regions if item.get("kind") == kind) for kind in CLASS_ROLES
    }
    return _sheet_result(package, status="extracted", regions=regions, group_meta=meta)


def _resolve_underlay_png(
    drawing: str,
    *,
    underlay_dirs: Sequence[Path],
) -> Path | None:
    token = str(drawing or "").strip()
    if not token:
        return None
    for folder in underlay_dirs:
        candidate = folder / f"{token}.png"
        if candidate.is_file():
            return candidate
    return None


def _render_underlay_png(
    drawing: str,
    *,
    packages_dir: Path,
    cache_dir: Path,
    presenter_view: Any = None,
) -> Path | None:
    if presenter_view is None:
        return None
    from cdm_ir.preview.cli import _render_underlay_sheet
    from cdm_ir.preview.frame import DEFAULT_SHEET_DPI
    from cdm_ir.preview.style import PresenterStyle

    cache_dir.mkdir(parents=True, exist_ok=True)
    report = _render_underlay_sheet(
        project="",
        drawing=drawing,
        packages_dir=packages_dir,
        preview_dir=cache_dir,
        facts=None,
        records=(),
        ltscale=1.0,
        dpi=DEFAULT_SHEET_DPI,
        style=PresenterStyle(),
        presenter_view=presenter_view,
    )
    png = report.get("png")
    path = Path(str(png)) if png else cache_dir / f"{drawing}.png"
    if path.is_file() and report.get("status") == "ok":
        return path
    return None


def run_project_sheet_regions(
    *,
    documents_dir: str | Path,
    sheet_packages_dir: str | Path,
    source_facts_dir: str | Path,
    output_dir: str | Path,
    underlay_dir: str | Path | None = None,
    presenter_view_dir: str | Path | None = None,
    weights: str | Path | None = None,
    imgsz: int | None = None,
    conf: float | None = None,
    detections_by_drawing: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    axis_extraction_dir: str | Path | None = None,
    table_extraction_dir: str | Path | None = None,
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    del axis_extraction_dir, table_extraction_dir
    dest = Path(output_dir)
    skip = component_write_escape(dest, project_root)
    if skip is not None:
        return skip
    documents = Path(documents_dir)
    packages_dir = Path(sheet_packages_dir)
    source_dir = Path(source_facts_dir)
    dest.mkdir(parents=True, exist_ok=True)
    cache_dir = dest / "underlays"
    preview_dirs = []
    if underlay_dir:
        preview_dirs.append(Path(underlay_dir))
    project_root = dest.parent.parent if dest.parent.name == "components" else dest.parent
    preview_dirs.append(project_root / "previews")
    preview_dirs.append(cache_dir)

    views_by_sheet: dict[str, list[str]] = {}
    documents_path = documents / "documents.jsonl"
    if documents_path.is_file():
        from cdm_ir.core.io import read_jsonl

        for row in read_jsonl(documents_path):
            if (
                str(row.get("object_type") or "") == "View"
                and row.get("sheet_ref")
                and row.get("view_type")
            ):
                views_by_sheet.setdefault(str(row["sheet_ref"]), []).append(
                    str(row["view_type"])
                )

    presenter_view = None
    view_root = Path(presenter_view_dir) if presenter_view_dir else None
    if view_root is None:
        candidate = project_root / "presenter-view"
        if (candidate / "manifest.json").is_file():
            view_root = candidate
    if view_root is not None and (Path(view_root) / "manifest.json").is_file():
        from cdm_ir.evidence.presenter_view import PresenterView

        try:
            presenter_view = PresenterView.open(
                Path(view_root).parent
                if Path(view_root).name == "presenter-view"
                else Path(view_root)
            )
        except FileNotFoundError:
            presenter_view = None

    packages: list[dict[str, Any]] = []
    png_by_drawing: dict[str, Path] = {}
    need_detect: list[Path] = []
    injected = detections_by_drawing or {}
    for path in sorted(packages_dir.glob("sheet-package-*.json")):
        package = json.loads(path.read_text(encoding="utf-8"))
        drawing = str(package.get("drawing_number") or "")
        packages.append(package)
        if drawing in injected:
            continue
        png = _resolve_underlay_png(drawing, underlay_dirs=preview_dirs)
        if png is None:
            png = _render_underlay_png(
                drawing,
                packages_dir=packages_dir,
                cache_dir=cache_dir,
                presenter_view=presenter_view,
            )
        if png is None:
            continue
        png_by_drawing[drawing] = png
        need_detect.append(png)

    detected: dict[str, list[dict[str, Any]]] = {}
    resolved_weights = weights
    if resolved_weights is None:
        try:
            resolved_weights = default_weights()
        except FileNotFoundError:
            resolved_weights = None
    detector_meta = {
        "weights": str(Path(resolved_weights)) if resolved_weights else "",
        "imgsz": int(imgsz if imgsz is not None else default_imgsz()),
        "conf": float(conf if conf is not None else default_conf()),
        "underlay_contrast": DEFAULT_UNDERLAY_CONTRAST,
    }
    if need_detect:
        raw = detect_pngs(
            need_detect,
            weights=Path(detector_meta["weights"]) if detector_meta["weights"] else None,
            imgsz=int(detector_meta["imgsz"]),
            conf=float(detector_meta["conf"]),
        )
        by_path = {str(Path(key).resolve()): value for key, value in raw.items()}
        for drawing, png in png_by_drawing.items():
            detected[drawing] = list(by_path.get(str(png.resolve()), []))

    records = []
    for package in packages:
        drawing = str(package.get("drawing_number") or "")
        sheet_id = str(package.get("sheet_id") or "")
        if drawing in injected:
            records.append(
                partition_sheet_regions(
                    package,
                    detections=injected[drawing],
                    view_types=views_by_sheet.get(sheet_id, ()),
                    detector_meta=detector_meta,
                )
            )
            continue
        png = png_by_drawing.get(drawing)
        if png is None:
            records.append(
                partition_sheet_regions(
                    package,
                    view_types=views_by_sheet.get(sheet_id, ()),
                    detector_meta=detector_meta,
                    status="missing_underlay",
                    reason="missing_underlay",
                )
            )
            continue
        size = png_pixel_size(png)
        paper = package.get("sheet_mm_size") or [0.0, 0.0]
        boxes = boxes_from_raw(
            detected.get(drawing, ()),
            png_size=size,
            paper_mm=paper,
        )
        records.append(
            partition_sheet_regions(
                package,
                detections=boxes,
                view_types=views_by_sheet.get(sheet_id, ()),
                png_path=png,
                png_size=size,
                detector_meta=detector_meta,
            )
        )

    summary = {
        "schema_version": SCHEMA_VERSION,
        "maturity": MATURITY,
        "package_kind": "cdm-ir-sheet-regions",
        "sheet_count": len(records),
        "detector": CHANNEL,
        "weights": detector_meta["weights"],
        "imgsz": detector_meta["imgsz"],
        "conf": detector_meta["conf"],
        "main_regions": sum(
            1
            for record in records
            for region in record.get("regions") or []
            if region.get("kind") == "主体"
        ),
        "table_regions": sum(
            1
            for record in records
            for region in record.get("regions") or []
            if region.get("kind") == "表格"
        ),
        "note_regions": sum(
            1
            for record in records
            for region in record.get("regions") or []
            if region.get("kind") == "说明"
        ),
        "title_block_regions": sum(
            1
            for record in records
            for region in record.get("regions") or []
            if region.get("kind") == "图签"
        ),
        "detail_regions": sum(
            1
            for record in records
            for region in record.get("regions") or []
            if region.get("kind") == "详图"
        ),
        "text_regions": sum(
            1
            for record in records
            for region in record.get("regions") or []
            if region.get("kind") in {"表格", "说明"}
        ),
        "structure_regions": sum(
            1
            for record in records
            for region in record.get("regions") or []
            if region.get("kind") in {"主体", "详图"}
        ),
        "leftover_regions": 0,
        "legend_regions": 0,
        "skipped_title_count": 0,
        "missing_underlay_count": sum(
            1 for record in records if record.get("status") == "missing_underlay"
        ),
        "in_default_pipeline": True,
    }
    from cdm_ir.core.revision import revision_key as _revision_key
    from cdm_ir.evidence.compat import (
        consumed_presenter_fingerprint,
        project_root_from_output_dir,
        stamp_page_contract,
        write_artifact_manifest,
    )

    key = _revision_key(source_dir, documents, packages_dir)
    stamped = [
        stamp_page_contract(
            row,
            drawing_number=str(row.get("drawing_number") or ""),
            revision_key=key,
            members=list(row.get("regions") or ()) or (row,),
            schema_id="cdm.sheet_region_observation/1.0.0",
        )
        for row in records
    ]
    write_jsonl(dest / "sheet-regions.jsonl", stamped)
    write_jsonl(dest / "observations.jsonl", stamped)
    project_root = project_root_from_output_dir(dest)
    consumed = consumed_presenter_fingerprint(project_root) if project_root else {}
    write_artifact_manifest(
        dest / "manifest.json",
        extractor_id="sheet_regions",
        schema_ids=["cdm.sheet_region_observation/1.0.0"],
        artifact_path=dest / "observations.jsonl",
        consumed=consumed,
        extra=summary,
    )
    return summary
