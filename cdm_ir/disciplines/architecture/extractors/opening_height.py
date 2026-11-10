"""门窗高度提取器（隔离）。轴立面 Path A 的唯一调用者。

不加入 EXTRACTOR_MANIFESTS / ARCHITECTURE_EXTRACTOR_IDS / IDENTITY / EMBEDDED。
不重新识别门窗：只消费已入座且有类型号的成员。无编号不成行。
禁止就近、禁止 900 / 贴地 / 墙中居中 / 剖面广播。页→层只用 VerticalSystemView。
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.core.io import read_jsonl, write_json, write_jsonl
from cdm_ir.disciplines.architecture.opening_style.axis_elevation import (
    SILL_ORIGIN,
    binding_lookup,
    collect_axis_elevation_sills,
)
from cdm_ir.disciplines.architecture.opening_style.envelope import sizes_conflict
from cdm_ir.disciplines.architecture.opening_style.identity import (
    ELEVATION_SHEET,
    SKIP_DRAWINGS,
    bind_titles_to_frames,
    closed_frames_from_polylines,
    type_mark_titles,
)
from cdm_ir.disciplines.architecture.rules.mark_syntax import class_hint, normalize_type_mark
from cdm_ir.evidence.compat import (
    consumed_presenter_fingerprint,
    sha256_file,
    texts_from_sheet,
    try_open_presenter,
    write_artifact_manifest,
)
from cdm_ir.vertical.view import VerticalSystemView

EXTRACTOR_ID = "opening_height"
SCHEMA_ID = "cdm.opening_height/0.1.0"
SCHEMA_VERSION = "0.1.0"
COMPONENT_DIR = Path("components") / EXTRACTOR_ID
SILL_FORBIDDEN_MM = 900.0
HEIGHT_SIZE_TOL_MM = 5.0

MANIFEST = {
    "id": EXTRACTOR_ID,
    "title": "门窗高度提取器",
    "discipline": "architecture",
    "grammar_layer": "discipline_notation",
    "depends_on": (
        "presenter_view",
        "door_extractor",
        "window_extractor",
        "door_window_schedule_extractor",
        "vertical_system",
    ),
    "consumes": (
        "presenter_view",
        "door_extractor",
        "window_extractor",
        "door_window_schedule_extractor",
        "vertical_system",
    ),
    "emits": ("opening_height",),
    "code_paths": (
        "cdm_ir.disciplines.architecture.extractors.opening_height",
        "cdm_ir.disciplines.architecture.opening_style.axis_elevation",
    ),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "standalone",
    "entry": "run_project_opening_height",
}


def run_project_opening_height(destination: str | Path) -> dict[str, Any]:
    root = Path(destination).expanduser().resolve()
    payload = collect_opening_heights(root)
    folder = root / COMPONENT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "observations.jsonl"
    rows = list(payload.get("instances") or ())
    write_jsonl(path, rows)
    summary = dict(payload.get("summary") or {})
    write_json(folder / "summary.json", summary)
    consumed = dict(consumed_presenter_fingerprint(root))
    for rel in (
        "components/door_extractor/observations.jsonl",
        "components/window_extractor/observations.jsonl",
        "components/door_window_schedule_extractor/observations.jsonl",
        "components/vertical_system/observations.json",
    ):
        item = root / rel
        if item.is_file():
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
            "record_count": summary.get("instance_count"),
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
        "record_count": summary.get("instance_count"),
    }


def collect_opening_heights(destination: str | Path) -> dict[str, Any]:
    """先对已入座有号成员，再走 Path A。高度器未跑时调用方应保持 unresolved。"""

    root = Path(destination).expanduser().resolve()
    presenter = try_open_presenter(root)
    if presenter is None:
        raise FileNotFoundError(f"缺少 presenter-view: {root}")
    schedules = _load_schedule_rows(root)
    doors = _flatten_members(root / "components" / "door_extractor" / "observations.jsonl")
    windows = _flatten_members(
        root / "components" / "window_extractor" / "observations.jsonl"
    )
    members = doors + windows
    conflict_marks = _conflict_marks(presenter, schedules)
    axis_sills = collect_axis_elevation_sills(
        presenter,
        schedules,
        conflict_marks=sorted(conflict_marks),
    )
    lookup = binding_lookup(axis_sills)
    unique_heights = _unique_heights(schedules, axis_sills, conflict_marks)
    sheet_z = _sheet_z_index(
        root,
        {str(item.get("drawing_number") or "") for item in members},
    )
    instances = [
        _instance_record(member, lookup, unique_heights, sheet_z, conflict_marks)
        for member in members
    ]
    instances.sort(
        key=lambda item: (
            str(item.get("drawing") or ""),
            str(item.get("mark") or ""),
            str(item.get("candidate_group_id") or ""),
        )
    )
    summary = _summary(instances, axis_sills, conflict_marks)
    return {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "extractor_id": EXTRACTOR_ID,
        "in_default_pipeline": False,
        "axis_elevation_sills": axis_sills,
        "instances": instances,
        "summary": summary,
    }


def load_opening_heights(destination: str | Path) -> dict[str, dict[str, Any]]:
    """按 candidate_group_id 读已写出的高度观察。缺文件返回空表，不现场算 Path A。"""

    path = Path(destination).expanduser().resolve() / COMPONENT_DIR / "observations.jsonl"
    found: dict[str, dict[str, Any]] = {}
    for row in read_jsonl(path):
        group_id = str(row.get("candidate_group_id") or "")
        if group_id:
            found[group_id] = dict(row)
    return found


def _instance_record(
    member: Mapping[str, Any],
    lookup: Mapping[tuple[str, str], Mapping[str, Any]],
    unique_heights: Mapping[str, float],
    sheet_z: Mapping[str, Mapping[str, Any]],
    conflict_marks: set[str],
) -> dict[str, Any]:
    mark = str(member.get("mark") or "")
    group_id = str(member.get("candidate_group_id") or "")
    kind = str(member.get("candidate_kind") or member.get("kind") or "")
    drawing = str(member.get("drawing_number") or "")
    zinfo = sheet_z.get(drawing) if drawing else None
    storey = (zinfo or {}).get("storey_label")
    storey_text = str(storey) if storey else None
    plan = (zinfo or {}).get("plan_elevation_m")
    binding = None if mark in conflict_marks else lookup.get((mark, storey_text or ""))
    height_mm = unique_heights.get(mark)
    height_status = "evidenced" if height_mm is not None else "unresolved"
    evidence = _member_evidence(member)
    sill_mm = None
    sill_status = "unresolved"
    sill_origin = None
    z_bottom = None
    z_top = None
    wall_z0 = None
    wall_z1 = None
    z_status = "unresolved"
    path = "A"
    if (
        binding is not None
        and binding.get("sill_mm") is not None
        and str(binding.get("status") or "") == "bound"
    ):
        sill_mm = float(binding["sill_mm"])
        sill_status = "evidenced"
        sill_origin = str(binding.get("sill_origin") or SILL_ORIGIN)
        wall_z0 = sill_mm
        if plan is not None:
            z_bottom = float(plan) + sill_mm / 1000.0
            z_status = SILL_ORIGIN
        if height_mm is not None:
            wall_z1 = sill_mm + height_mm
            if z_bottom is not None:
                z_top = z_bottom + height_mm / 1000.0
        for ref in binding.get("evidence_refs") or ():
            text = str(ref or "").strip()
            if text and text not in evidence:
                evidence.append(text)
    source = member.get("source_record_id")
    occ = member.get("occurrence_id")
    identity = member.get("identity") if isinstance(member.get("identity"), Mapping) else {}
    if not source:
        source = identity.get("source_record_id")
    if not occ:
        occ = identity.get("occurrence_id")
    return {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "kind": kind,
        "candidate_kind": kind,
        "mark": mark,
        "candidate_group_id": group_id,
        "drawing": drawing,
        "drawing_number": drawing,
        "storey": storey_text,
        "storey_label": storey_text,
        "sill_mm": sill_mm,
        "sill_status": sill_status,
        "sill_origin": sill_origin,
        "sill_forbidden_mm": SILL_FORBIDDEN_MM,
        "height_mm": height_mm,
        "height_status": height_status,
        "z_bottom": z_bottom,
        "z_top": z_top,
        "z_status": z_status,
        "wall_z0": wall_z0,
        "wall_z1": wall_z1,
        "path": path,
        "sill_origin_path": path,
        "not_nearest_opening": True,
        "source_record_id": source,
        "occurrence_id": occ,
        "evidence": list(evidence),
        "evidence_refs": list(evidence),
    }


def _conflict_marks(presenter: Any, schedules: Sequence[Mapping[str, Any]]) -> set[str]:
    """表行宽高 vs 唯一外框，外加横门 amid 竖门。不依赖样式器。"""

    blocked: set[str] = set()
    by_mark: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for row in schedules:
        mark = str(row.get("mark") or "")
        width = _float_or_none(row.get("width_mm"))
        height = _float_or_none(row.get("height_mm"))
        if not mark or width is None or height is None:
            continue
        by_mark[mark].append((width, height))
    for mark, sizes in by_mark.items():
        first = sizes[0]
        if any(sizes_conflict(first[0], first[1], item[0], item[1]) for item in sizes[1:]):
            blocked.add(mark)
    door_schedule = [
        item
        for item in schedules
        if class_hint(item.get("mark")) == "door"
        and item.get("width_mm") is not None
        and item.get("height_mm") is not None
    ]
    for item in schedules:
        mark = str(item.get("mark") or "")
        if _landscape_door_among_portrait(
            mark,
            _float_or_none(item.get("width_mm")),
            _float_or_none(item.get("height_mm")),
            door_schedule,
        ):
            blocked.add(mark)
    if presenter is None:
        return blocked
    try:
        sheet = presenter.sheet(ELEVATION_SHEET)
    except (OSError, FileNotFoundError, KeyError, ValueError):
        return blocked
    texts = texts_from_sheet(sheet)
    polylines = [item.as_dict() for item in sheet.polylines()]
    titles = type_mark_titles(texts)
    frames = closed_frames_from_polylines(polylines)
    schedule_by_mark = {str(item["mark"]): item for item in schedules}
    for item in bind_titles_to_frames(titles, frames):
        if item.status != "bound" or item.frame is None:
            continue
        schedule = schedule_by_mark.get(item.mark)
        if schedule is None:
            continue
        if sizes_conflict(
            item.frame.width_mm,
            item.frame.height_mm,
            _float_or_none(schedule.get("width_mm")),
            _float_or_none(schedule.get("height_mm")),
        ):
            blocked.add(item.mark)
    return blocked


def _unique_heights(
    schedules: Sequence[Mapping[str, Any]],
    axis_sills: Mapping[str, Any],
    conflict_marks: set[str],
) -> dict[str, float]:
    """唯一表行高，或 Path A 已匹配外框高；二者冲突则不写入。"""

    from_schedule: dict[str, list[float]] = defaultdict(list)
    for row in schedules:
        mark = str(row.get("mark") or "")
        if not mark or mark in conflict_marks:
            continue
        height = _float_or_none(row.get("height_mm"))
        if height is not None:
            from_schedule[mark].append(height)
    schedule_unique: dict[str, float] = {}
    for mark, values in from_schedule.items():
        rounded = {round(item, 0) for item in values}
        if len(rounded) == 1:
            schedule_unique[mark] = float(values[0])
    frame_unique: dict[str, float] = {}
    for item in axis_sills.get("bindings") or ():
        if str(item.get("status") or "") != "bound":
            continue
        mark = str(item.get("mark") or "")
        if not mark or mark in conflict_marks:
            continue
        height = _float_or_none(item.get("height_mm"))
        if height is None:
            continue
        prev = frame_unique.get(mark)
        if prev is None:
            frame_unique[mark] = height
        elif sizes_conflict(prev, prev, height, height, tol=HEIGHT_SIZE_TOL_MM):
            frame_unique.pop(mark, None)
    found: dict[str, float] = {}
    marks = set(schedule_unique) | set(frame_unique)
    for mark in marks:
        left = schedule_unique.get(mark)
        right = frame_unique.get(mark)
        if left is not None and right is not None:
            if sizes_conflict(left, left, right, right, tol=HEIGHT_SIZE_TOL_MM):
                continue
            found[mark] = left
        elif left is not None:
            found[mark] = left
        elif right is not None:
            found[mark] = right
    return found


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


def _load_schedule_rows(root: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for row in read_jsonl(
        root / "components" / "door_window_schedule_extractor" / "observations.jsonl"
    ):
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
                    "source_record_id": item.get("source_record_id")
                    or identity.get("source_record_id"),
                    "occurrence_id": item.get("occurrence_id") or identity.get("occurrence_id"),
                    "width_mm": identity.get("width_mm"),
                    "height_mm": identity.get("height_mm"),
                    "evidence_refs": list(
                        item.get("evidence_refs") or identity.get("evidence_refs") or ()
                    ),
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
            if not item.get("candidate_group_id"):
                continue
            kind = str(item.get("candidate_kind") or item.get("kind") or "")
            if kind not in {"door", "window"}:
                continue
            found.append(dict(item, mark=mark, candidate_kind=kind))
    return found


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


def _member_evidence(member: Mapping[str, Any]) -> list[str]:
    refs: list[str] = []
    for key in ("source_record_id", "occurrence_id", "candidate_group_id"):
        text = str(member.get(key) or "").strip()
        if text and text not in refs:
            refs.append(text)
    for item in member.get("evidence_refs") or ():
        text = str(item or "").strip()
        if text and text not in refs:
            refs.append(text)
    return refs


def _summary(
    instances: Sequence[Mapping[str, Any]],
    axis_sills: Mapping[str, Any],
    conflict_marks: set[str],
) -> dict[str, Any]:
    evidenced = [item for item in instances if item.get("sill_status") == "evidenced"]
    return {
        "instance_count": len(instances),
        "door_instances": sum(1 for item in instances if item.get("kind") == "door"),
        "window_instances": sum(1 for item in instances if item.get("kind") == "window"),
        "evidenced_sill": len(evidenced),
        "unresolved_sill": sum(
            1 for item in instances if item.get("sill_status") == "unresolved"
        ),
        "path_a_bindings": sum(
            1
            for item in axis_sills.get("bindings") or ()
            if item.get("status") == "bound"
        ),
        "conflict_marks": sorted(conflict_marks),
        "sill_origin": SILL_ORIGIN,
        "path": "A",
        "in_default_pipeline": False,
    }


def _float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="门窗高度提取器（隔离，不进默认管线）")
    parser.add_argument("--root", required=True, help="outputs/<project> 根目录")
    args = parser.parse_args(argv)
    summary = run_project_opening_height(args.root)
    print(summary.get("source"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
