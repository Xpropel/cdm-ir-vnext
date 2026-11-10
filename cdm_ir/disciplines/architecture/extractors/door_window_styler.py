"""门窗样式器（隔离）。A1 题写位 + B1 包络 + 类型号投影。

不加入 EXTRACTOR_MANIFESTS / ARCHITECTURE_EXTRACTOR_IDS。
只由 tools/run_door_window_styler.py 或本模块 main 显式跑指定 --root。
禁止就近；无编号不立样式；无剖面不把厚度写成 evidenced；测试厚 50mm 只标 assumed_test。
窗台/z 只抄 ``opening_height``（先跑门窗高度提取器）。高度器未跑则实例 sill 保持 unresolved，
不在本器调用 ``collect_axis_elevation_sills``，禁止 900 mm 回退。
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.core.io import read_jsonl, write_json, write_jsonl
from cdm_ir.disciplines.architecture.extractors.opening_height import (
    load_opening_heights,
)
from cdm_ir.disciplines.architecture.opening_style.axis_elevation import SILL_ORIGIN
from cdm_ir.disciplines.architecture.opening_style.envelope import (
    PREVIEW_STYLE_STATUSES,
    TEST_THICKNESS_MM,
    attach_construction_parts,
    envelope_from_frame,
    schedule_envelope,
    sizes_conflict,
    stamp_test_thickness,
)
from cdm_ir.disciplines.architecture.opening_style.export_models import (
    MODEL_DIRNAME,
    write_style_models,
)
from cdm_ir.disciplines.architecture.opening_style.identity import (
    Binding,
    ClosedFrame,
    ELEVATION_SHEET,
    SKIP_DRAWINGS,
    bind_titles_to_frames,
    closed_frames_from_polylines,
    type_mark_titles,
)
from cdm_ir.disciplines.architecture.opening_style.instantiate import (
    instantiate_by_type_mark,
)
from cdm_ir.disciplines.architecture.rules.mark_syntax import class_hint, normalize_type_mark
from cdm_ir.evidence.compat import (
    consumed_presenter_fingerprint,
    texts_from_sheet,
    try_open_presenter,
    write_artifact_manifest,
)
from cdm_ir.vertical.view import VerticalSystemView

EXTRACTOR_ID = "door_window_styler"
SCHEMA_ID = "cdm.opening_style/0.1.0"
SCHEMA_VERSION = "0.1.0"
COMPONENT_DIR = Path("components") / EXTRACTOR_ID

MANIFEST = {
    "id": EXTRACTOR_ID,
    "title": "门窗样式器",
    "discipline": "architecture",
    "grammar_layer": "discipline_notation",
    "depends_on": (
        "presenter_view",
        "door_extractor",
        "window_extractor",
        "door_window_schedule_extractor",
        "opening_height",
    ),
    "consumes": (
        "presenter_view",
        "door_extractor",
        "window_extractor",
        "door_window_schedule_extractor",
        "opening_height",
    ),
    "emits": ("opening_style",),
    "code_paths": (
        "cdm_ir.disciplines.architecture.extractors.door_window_styler",
        "cdm_ir.disciplines.architecture.opening_style",
    ),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "standalone",
    "entry": "run_project_door_window_styler",
}

THICKNESS_NOTE = "no section frame; do not invent thickness"
TEST_THICKNESS_NOTE = "test extrusion 50mm from face-plane frame width; not section evidence"
SILL_NOTE = "no object-end sill; do not invent 900mm"
SIZE_TOL_MM = 5.0


def run_project_door_window_styler(destination: str | Path) -> dict[str, Any]:
    root = Path(destination).expanduser().resolve()
    payload = collect_opening_styles(root)
    folder = root / COMPONENT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "observations.jsonl"
    write_jsonl(path, [payload])
    catalog = write_style_models(folder / MODEL_DIRNAME, payload.get("styles") or ())
    summary = dict(payload.get("summary") or {})
    summary["model_count"] = catalog.get("model_count")
    summary["skipped_model_marks"] = catalog.get("skipped_marks")
    write_json(folder / "summary.json", summary)
    consumed = dict(consumed_presenter_fingerprint(root))
    for rel in (
        "components/door_extractor/observations.jsonl",
        "components/window_extractor/observations.jsonl",
        "components/door_window_schedule_extractor/observations.jsonl",
        "components/opening_height/observations.jsonl",
    ):
        item = root / rel
        if item.is_file():
            from cdm_ir.evidence.compat import sha256_file

            consumed[rel] = sha256_file(item)
    write_artifact_manifest(
        folder / "manifest.json",
        extractor_id=EXTRACTOR_ID,
        schema_ids=[SCHEMA_ID],
        artifact_path=path,
        consumed=consumed,
        extra={
            "id": EXTRACTOR_ID,
            "status": "standalone",
            "in_default_pipeline": False,
            "record_count": summary.get("style_count"),
            "instance_count": summary.get("instance_count"),
            "summary": summary,
        },
        role="truth",
    )
    return {
        "id": EXTRACTOR_ID,
        "status": "standalone",
        "in_default_pipeline": False,
        "summary": summary,
        "source": str(path),
        "models": str(folder / MODEL_DIRNAME),
        "model_count": summary.get("model_count"),
    }


def collect_opening_styles(destination: str | Path) -> dict[str, Any]:
    root = Path(destination).expanduser().resolve()
    presenter = try_open_presenter(root)
    if presenter is None:
        raise FileNotFoundError(f"缺少 presenter-view: {root}")
    schedules = _load_schedule_rows(root)
    doors = _flatten_members(root / "components" / "door_extractor" / "observations.jsonl")
    windows = _flatten_members(root / "components" / "window_extractor" / "observations.jsonl")
    hosts = _load_hosts(root)
    sheet = presenter.sheet(ELEVATION_SHEET)
    texts = texts_from_sheet(sheet)
    polylines = [item.as_dict() for item in sheet.polylines()]
    titles = type_mark_titles(texts)
    frames = closed_frames_from_polylines(polylines)
    bindings = bind_titles_to_frames(titles, frames)
    styles = _merge_styles(bindings, schedules, polylines)
    sheet_z = _sheet_z_index(
        root,
        {str(item.get("drawing_number") or "") for item in doors + windows},
    )
    instances = instantiate_by_type_mark(
        styles,
        doors + windows,
        hosts=hosts,
        heights_by_group=load_opening_heights(root),
        sheet_z=sheet_z,
    )
    evidence = _collect_evidence(styles, instances)
    source = next(
        (item for item in evidence if str(item).startswith("source-record:libredwg:")),
        "source-record:libredwg:unknown:STYLE",
    )
    occ = "occurrence:door_window_styler"
    for item in styles:
        title = item.get("title") if isinstance(item.get("title"), Mapping) else {}
        token = str(title.get("occurrence_id") or item.get("occurrence_id") or "")
        if token:
            occ = token
            break
    summary = _summary(styles, instances, bindings)
    return {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "drawing_number": ELEVATION_SHEET,
        "extractor_id": EXTRACTOR_ID,
        "in_default_pipeline": False,
        "skipped_drawings": sorted(SKIP_DRAWINGS),
        "source_record_id": source,
        "occurrence_id": occ,
        "evidence_refs": evidence[:32],
        "styles": styles,
        "instances": instances,
        "summary": summary,
    }


def _merge_styles(
    bindings: Sequence[Binding],
    schedules: Sequence[Mapping[str, Any]],
    polylines: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    bound_by_mark: dict[str, list[Binding]] = defaultdict(list)
    for item in bindings:
        if item.status == "bound" and item.frame is not None:
            bound_by_mark[item.mark].append(item)
    schedule_by_mark = {str(item["mark"]): item for item in schedules}
    marks = sorted(set(bound_by_mark) | set(schedule_by_mark))
    door_schedule = [
        item
        for item in schedules
        if class_hint(item.get("mark")) == "door"
        and item.get("width_mm") is not None
        and item.get("height_mm") is not None
    ]
    styles: list[dict[str, Any]] = []
    for mark in marks:
        bound = bound_by_mark.get(mark) or ()
        schedule = schedule_by_mark.get(mark)
        if len(bound) > 1:
            styles.append(
                _unresolved_style(
                    mark,
                    schedule,
                    reason="multiple_elevation_titles",
                )
            )
            continue
        elevation = bound[0] if len(bound) == 1 else None
        styles.append(
            _style_record(
                mark,
                elevation=elevation,
                schedule=schedule,
                polylines=polylines,
                door_schedule=door_schedule,
            )
        )
    styles.sort(key=lambda item: str(item.get("mark") or ""))
    return styles


def _style_record(
    mark: str,
    *,
    elevation: Binding | None,
    schedule: Mapping[str, Any] | None,
    polylines: Sequence[Mapping[str, Any]],
    door_schedule: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    frame: ClosedFrame | None = elevation.frame if elevation is not None else None
    schedule_w = _float_or_none((schedule or {}).get("width_mm"))
    schedule_h = _float_or_none((schedule or {}).get("height_mm"))
    conflicts: list[dict[str, Any]] = []
    envelope_only = frame is None
    status = "schedule_envelope_only" if envelope_only else "elevation_bound"
    if frame is not None and schedule is not None and sizes_conflict(
        frame.width_mm, frame.height_mm, schedule_w, schedule_h
    ):
        status = "schedule_conflict"
        conflicts.append(
            {
                "kind": "elevation_vs_schedule_size",
                "frame_mm": [frame.width_mm, frame.height_mm],
                "schedule_mm": [schedule_w, schedule_h],
            }
        )
    if envelope_only and _landscape_door_among_portrait(mark, schedule_w, schedule_h, door_schedule):
        status = "schedule_conflict"
        conflicts.append(
            {
                "kind": "schedule_envelope_landscape_door",
                "schedule_mm": [schedule_w, schedule_h],
                "note": "schedule-only door width>height while other door rows are portrait",
            }
        )
    if frame is not None:
        envelope = envelope_from_frame(frame)
        parts, inset = attach_construction_parts(frame, polylines)
    elif schedule_w is not None and schedule_h is not None:
        envelope = schedule_envelope(schedule_w, schedule_h)
        parts = [
            {
                "part_kind": "frame",
                "status": "unresolved",
                "envelope_from": "schedule_row",
                "assumed": False,
                "thickness_status": "unresolved",
                "sill_status": "unresolved",
            }
        ]
        inset = None
    else:
        envelope = None
        parts = []
        inset = None
    preview_ready = status in PREVIEW_STYLE_STATUSES and envelope is not None
    if preview_ready:
        envelope = stamp_test_thickness(envelope)
        thickness_mm: float | None = TEST_THICKNESS_MM
        thickness_status = "assumed_test"
        assumed = True
        thickness_note = TEST_THICKNESS_NOTE
    else:
        thickness_mm = None
        thickness_status = "unresolved"
        assumed = False
        thickness_note = THICKNESS_NOTE
    title = None
    if elevation is not None:
        title = {
            "source_record_id": elevation.title.source_record_id,
            "occurrence_id": elevation.title.occurrence_id,
            "cad_object_ref": elevation.title.cad_object_ref,
            "handle": elevation.title.handle,
            "center": list(elevation.title.center),
            "seat": "below_frame",
            "seat_gap_mm": elevation.seat_gap_mm,
        }
    frame_ref = None
    if frame is not None:
        frame_ref = {
            "handle": frame.handle,
            "source_record_id": frame.source_record_id,
            "occurrence_id": frame.occurrence_id,
            "cad_object_ref": frame.cad_object_ref,
            "bbox": list(frame.bbox),
            "width_mm": frame.width_mm,
            "height_mm": frame.height_mm,
        }
    source = (
        (title or {}).get("source_record_id")
        or (schedule or {}).get("source_record_id")
        or (frame_ref or {}).get("source_record_id")
    )
    occ = (
        (title or {}).get("occurrence_id")
        or (schedule or {}).get("occurrence_id")
        or (frame_ref or {}).get("occurrence_id")
    )
    return {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "kind": "opening_style",
        "solid_type": "opening_style",
        "mark": mark,
        "class_hint": class_hint(mark),
        "drawing_number": ELEVATION_SHEET,
        "style_status": status,
        "schedule_envelope_only": envelope_only,
        "assumed": assumed,
        "true_3d": False,
        "preview_ready": preview_ready,
        "solid_ready": False,
        "not_a_wall_boolean": True,
        "title": title,
        "frame_ref": frame_ref,
        "envelope": envelope,
        "face_inset": inset,
        "construction_parts": parts,
        "thickness_mm": thickness_mm,
        "thickness_status": thickness_status,
        "thickness_note": thickness_note,
        "sill_mm": None,
        "sill_status": "unresolved",
        "sill_note": SILL_NOTE,
        "datum": "unresolved",
        "schedule_ref": _schedule_ref(schedule) if schedule is not None else None,
        "conflicts": conflicts,
        "source_record_id": source,
        "occurrence_id": occ,
        "evidence_refs": _style_evidence(title, frame_ref, schedule),
    }


def _unresolved_style(
    mark: str,
    schedule: Mapping[str, Any] | None,
    *,
    reason: str,
) -> dict[str, Any]:
    return {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "kind": "opening_style",
        "solid_type": "opening_style",
        "mark": mark,
        "class_hint": class_hint(mark),
        "drawing_number": ELEVATION_SHEET,
        "style_status": "unresolved",
        "schedule_envelope_only": schedule is not None,
        "assumed": False,
        "true_3d": False,
        "preview_ready": False,
        "solid_ready": False,
        "not_a_wall_boolean": True,
        "conflicts": [{"kind": reason}],
        "thickness_mm": None,
        "thickness_status": "unresolved",
        "sill_mm": None,
        "sill_status": "unresolved",
        "schedule_ref": _schedule_ref(schedule) if schedule is not None else None,
        "source_record_id": (schedule or {}).get("source_record_id"),
        "occurrence_id": (schedule or {}).get("occurrence_id"),
        "evidence_refs": list((schedule or {}).get("evidence_refs") or ()),
    }


def _landscape_door_among_portrait(
    mark: str,
    width_mm: float | None,
    height_mm: float | None,
    door_schedule: Sequence[Mapping[str, Any]],
) -> bool:
    if class_hint(mark) != "door" or width_mm is None or height_mm is None:
        return False
    if height_mm >= width_mm:
        return False
    return any(
        str(item.get("mark") or "") != mark
        and float(item["height_mm"]) >= float(item["width_mm"])
        for item in door_schedule
    )


def _schedule_ref(schedule: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "mark": schedule.get("mark"),
        "candidate_group_id": schedule.get("candidate_group_id"),
        "source_record_id": schedule.get("source_record_id"),
        "occurrence_id": schedule.get("occurrence_id"),
        "width_mm": schedule.get("width_mm"),
        "height_mm": schedule.get("height_mm"),
        "quantity": schedule.get("quantity"),
        "material": schedule.get("material"),
        "fire_rating": schedule.get("fire_rating"),
    }


def _style_evidence(
    title: Mapping[str, Any] | None,
    frame_ref: Mapping[str, Any] | None,
    schedule: Mapping[str, Any] | None,
) -> list[str]:
    refs: list[str] = []
    for block in (title, frame_ref, schedule):
        if not block:
            continue
        for key in ("source_record_id", "occurrence_id", "cad_object_ref"):
            text = str(block.get(key) or "").strip()
            if text and text not in refs:
                refs.append(text)
        for item in block.get("evidence_refs") or ():
            text = str(item or "").strip()
            if text and text not in refs:
                refs.append(text)
    return refs


def _load_schedule_rows(root: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for row in read_jsonl(root / "components" / "door_window_schedule_extractor" / "observations.jsonl"):
        if str(row.get("drawing_number") or "").upper() in SKIP_DRAWINGS:
            continue
        for item in row.get("candidates") or ():
            mark = normalize_type_mark(item.get("mark"))
            if mark is None:
                continue
            identity = item.get("identity") if isinstance(item.get("identity"), Mapping) else {}
            found.append(
                {
                    "mark": mark,
                    "candidate_group_id": item.get("candidate_group_id"),
                    "source_record_id": item.get("source_record_id") or identity.get("source_record_id"),
                    "occurrence_id": item.get("occurrence_id") or identity.get("occurrence_id"),
                    "width_mm": identity.get("width_mm"),
                    "height_mm": identity.get("height_mm"),
                    "quantity": identity.get("quantity"),
                    "material": identity.get("material"),
                    "fire_rating": identity.get("fire_rating"),
                    "evidence_refs": list(item.get("evidence_refs") or identity.get("evidence_refs") or ()),
                    "drawing_number": item.get("drawing_number") or row.get("drawing_number"),
                }
            )
    return found


def _flatten_members(path: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for row in read_jsonl(path):
        for item in row.get("candidates") or ():
            mark = normalize_type_mark(item.get("mark"))
            if mark is None:
                continue
            found.append(dict(item, mark=mark))
    return found


def _load_hosts(root: Path) -> dict[str, dict[str, Any]]:
    hosts: dict[str, dict[str, Any]] = {}
    edges = root / "components" / "assembly_index" / "edges.jsonl"
    for row in read_jsonl(edges):
        if str(row.get("edge_type") or "") != "opening_to_wall_host":
            continue
        if str(row.get("status") or "") != "bound":
            continue
        left = row.get("left") if isinstance(row.get("left"), Mapping) else {}
        right = row.get("right") if isinstance(row.get("right"), Mapping) else {}
        group_id = str(left.get("candidate_group_id") or "")
        if not group_id:
            continue
        hosts[group_id] = {
            "host_resolved": True,
            "host_wall_ref": right.get("candidate_group_id"),
            "z_bottom": None,
            "z_top": None,
        }
    for row in read_jsonl(root / "components" / "solid_objects" / "observations.jsonl"):
        if str(row.get("geometry_status") or "") != "recorded_plan":
            continue
        group_id = str(row.get("candidate_group_id") or "")
        if not group_id:
            continue
        current = hosts.setdefault(
            group_id,
            {
                "host_resolved": bool(row.get("host_wall_ref")),
                "host_wall_ref": row.get("host_wall_ref"),
                "z_bottom": None,
                "z_top": None,
            },
        )
        current["host_resolved"] = True
        if row.get("host_wall_ref"):
            current["host_wall_ref"] = row.get("host_wall_ref")
        if row.get("z_bottom") is not None:
            current["z_bottom"] = row.get("z_bottom")
        if row.get("z_top") is not None:
            current["z_top"] = row.get("z_top")
    return hosts


def _collect_evidence(
    styles: Sequence[Mapping[str, Any]],
    instances: Sequence[Mapping[str, Any]],
) -> list[str]:
    refs: list[str] = []
    for item in styles:
        for ref in item.get("evidence_refs") or ():
            text = str(ref or "").strip()
            if text and text not in refs:
                refs.append(text)
    return refs


def _summary(
    styles: Sequence[Mapping[str, Any]],
    instances: Sequence[Mapping[str, Any]],
    bindings: Sequence[Binding],
) -> dict[str, Any]:
    by_status: dict[str, int] = defaultdict(int)
    for item in styles:
        by_status[str(item.get("style_status") or "")] += 1
    return {
        "style_count": len(styles),
        "instance_count": len(instances),
        "elevation_bound": by_status.get("elevation_bound", 0),
        "schedule_conflict": by_status.get("schedule_conflict", 0),
        "schedule_envelope_only": by_status.get("schedule_envelope_only", 0),
        "unresolved_titles": sum(1 for item in bindings if item.status == "unresolved"),
        "bound_titles": sum(1 for item in bindings if item.status == "bound"),
        "door_instances": sum(1 for item in instances if item.get("candidate_kind") == "door"),
        "window_instances": sum(1 for item in instances if item.get("candidate_kind") == "window"),
        "relative_z_doors": sum(
            1 for item in instances if item.get("coords") == "host_wall_bottom_plus_style_height"
        ),
        "axis_elevation_sill_instances": sum(
            1
            for item in instances
            if item.get("sill_status") == "evidenced" and item.get("sill_origin") == SILL_ORIGIN
        ),
        "true_3d": 0,
        "in_default_pipeline": False,
    }


def _sheet_z_index(root: Path, drawings: Iterable[str]) -> dict[str, dict[str, Any]]:
    view = VerticalSystemView.open(root)
    found: dict[str, dict[str, Any]] = {}
    for drawing in drawings:
        token = str(drawing or "").strip()
        if not token or token in found:
            continue
        sheet = view.resolve_sheet(token)
        found[token] = {
            "storey_label": sheet.storey_label,
            "plan_elevation_m": sheet.plan_elevation_m,
            "z_status": sheet.z_status,
            "storey_ref": sheet.storey_ref,
        }
    return found


def _float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="门窗样式器（隔离，不进默认管线）")
    parser.add_argument("--root", required=True, help="outputs/<project> 根目录")
    args = parser.parse_args(argv)
    summary = run_project_door_window_styler(args.root)
    print(summary.get("source"))
    print(summary.get("models"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
