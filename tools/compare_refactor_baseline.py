#!/usr/bin/env python3
"""重构黄金基线：从当前产物重算快照，并与 ``--golden`` 比对。

不跑管线、不改行为。实现波次结束后必须 ``PASS``。
Y-7 冻结计数在 ``examples/Y-7/golden_baseline.json``（示例图纸集，不是产品默认）。

用法::

    python tools/compare_refactor_baseline.py --golden examples/Y-7/golden_baseline.json
    python tools/compare_refactor_baseline.py --golden examples/Y-7/golden_baseline.json --write
    python tools/compare_refactor_baseline.py --outputs-root ... --golden ...
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.spatial.annotation_kinds import is_pairable_kind

DEFAULT_OUTPUTS = PROJECT_ROOT / "outputs"
SCHEMA_VERSION = "refactor-baseline-0818.1"
LEADER_BASIS_TOKENS = ("annotation_indicator", "leader")


def read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, dict) else {}


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line:
                continue
            item = json.loads(line)
            if isinstance(item, dict):
                rows.append(item)
    return rows


def sorted_counter(values: Iterable[Any]) -> dict[str, int]:
    counts: Counter[str] = Counter(str(item) for item in values)
    return dict(sorted(counts.items(), key=lambda pair: pair[0]))


def drawing_number_of(record: Mapping[str, Any]) -> str:
    raw = record.get("drawing_number")
    if raw:
        return str(raw).upper()
    view_placement = str(record.get("view_placement_ref") or "")
    match = re.search(r":([A-Za-z0-9]+):building(?:$|:)", view_placement)
    if match:
        return match.group(1).upper()
    observation = str(record.get("observation_ref") or "")
    match = re.search(r":([A-Za-z0-9]+):", observation)
    if match:
        return match.group(1).upper()
    group_id = str(record.get("candidate_group_id") or "")
    parts = group_id.split(":")
    if len(parts) >= 3:
        return parts[2].upper()
    return "?"


def mark_values(record: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    for item in record.get("member_mark_candidates") or ():
        if not isinstance(item, dict):
            continue
        value = str(item.get("value") or "").strip()
        if value:
            found.append(value)
    if found:
        return found
    identity = record.get("identity") if isinstance(record.get("identity"), dict) else {}
    for key in ("mark",):
        value = str(record.get(key) or identity.get(key) or "").strip()
        if value:
            found.append(value)
    return found


def leader_bound_marks(record: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    for item in record.get("member_mark_candidates") or ():
        if not isinstance(item, dict):
            continue
        basis = str(item.get("basis") or "").lower()
        if not any(token in basis for token in LEADER_BASIS_TOKENS):
            continue
        value = str(item.get("value") or "").strip()
        if value:
            found.append(value)
    return found


def unique_sorted(values: Iterable[str]) -> list[str]:
    return sorted({str(item) for item in values if str(item)})


def round_offsets(values: Sequence[Any], *, ndigits: int = 1) -> list[float]:
    rounded: list[float] = []
    for item in values:
        try:
            rounded.append(round(float(item), ndigits))
        except (TypeError, ValueError):
            continue
    return rounded


# 黄金 unbound = pairable unpaired。
# pairable kinds 与 ``is_pairable_kind`` 同一闭集：
#   结施默认：member_mark / section / elevation_note / rebar_note
#   建施词表：door_window_mark
#   机电词表：各自 PAIRABLE_KINDS（本战役不扩）
# 不计分母：other、candidate_slab_mark、slab_note，
# 以及 binding status=awaiting_opening_symbol（门窗号无对象端，改走开启符号入座）。
# 结构 other 217 只打 legend_candidate 预留，不迁出、不改分母。
AWAITING_OPENING_SYMBOL = "awaiting_opening_symbol"


def is_pairable_unbound(item: Mapping[str, Any]) -> bool:
    if str(item.get("status") or "") == AWAITING_OPENING_SYMBOL:
        return False
    if item.get("companion") is not None or item.get("object_end") is not None:
        return False
    return is_pairable_kind(str(item.get("kind") or ""))


def annotation_snapshot(project_dir: Path) -> dict[str, Any]:
    manifest = read_json(project_dir / "components" / "annotation_extractor" / "manifest.json")
    summary = manifest.get("summary") if isinstance(manifest.get("summary"), dict) else {}
    observations = read_jsonl(
        project_dir / "components" / "annotation_extractor" / "observations.jsonl"
    )
    sheets: dict[str, Any] = {}
    kind_total: Counter[str] = Counter()
    records = 0
    bound = 0
    unbound = 0
    for row in observations:
        drawing = str(row.get("drawing_number") or "?").upper()
        annotations = [
            item for item in (row.get("annotations") or ()) if isinstance(item, dict)
        ]
        kinds = sorted_counter(item.get("kind") or "unknown" for item in annotations)
        kind_total.update(kinds)
        sheet_records = len(annotations)
        sheet_bound = sum(1 for item in annotations if item.get("companion") is not None)
        sheet_unbound = sum(1 for item in annotations if is_pairable_unbound(item))
        records += sheet_records
        bound += sheet_bound
        unbound += sheet_unbound
        sheets[drawing] = {
            "records": sheet_records,
            "bound": sheet_bound,
            "unbound": sheet_unbound,
            "kinds": kinds,
            "roles": sorted_counter(item.get("role") or "unknown" for item in annotations),
            "status": row.get("status"),
        }
    for extra in manifest.get("sheets") or ():
        if not isinstance(extra, dict):
            continue
        drawing = str(extra.get("drawing_number") or "").upper()
        if drawing and drawing not in sheets:
            sheets[drawing] = {
                "records": int(extra.get("annotation_count") or 0),
                "bound": int(extra.get("paired_count") or 0),
                "unbound": int(extra.get("unpaired_count") or 0),
                "kinds": {},
                "roles": {},
                "status": extra.get("status"),
            }
    return {
        "source": "components/annotation_extractor",
        "records": records or int(summary.get("annotation_count") or 0),
        "bound": bound,
        "unbound": unbound,
        "kinds": dict(sorted(kind_total.items())),
        "skipped_count": int(summary.get("skipped_count") or 0),
        "sheets": dict(sorted(sheets.items())),
    }


def table_snapshot(project_dir: Path) -> dict[str, Any]:
    manifest = read_json(project_dir / "components" / "table_extractor" / "manifest.json")
    summary = manifest.get("summary") if isinstance(manifest.get("summary"), dict) else {}
    sheets: dict[str, int] = {}
    for row in manifest.get("sheets") or ():
        if not isinstance(row, dict):
            continue
        drawing = str(row.get("drawing_number") or "").upper()
        if not drawing:
            continue
        sheets[drawing] = int(row.get("table_count") or 0)
    return {
        "source": "components/table_extractor/manifest.json",
        "count": int(summary.get("table_count") or sum(sheets.values())),
        "sheets": dict(sorted(sheets.items())),
    }


def dimension_snapshot(project_dir: Path) -> dict[str, Any]:
    manifest = read_json(project_dir / "components" / "dimension_extractor" / "manifest.json")
    summary = manifest.get("summary") if isinstance(manifest.get("summary"), dict) else {}
    sheets: dict[str, Any] = {}
    for row in manifest.get("sheets") or ():
        if not isinstance(row, dict):
            continue
        drawing = str(row.get("drawing_number") or "").upper()
        if not drawing:
            continue
        sheets[drawing] = {
            "count": int(row.get("dimension_count") or 0),
            "status": row.get("status"),
            "usage_counts": dict(sorted((row.get("usage_counts") or {}).items()))
            if isinstance(row.get("usage_counts"), dict)
            else {},
        }
    return {
        "source": "components/dimension_extractor/manifest.json",
        "count": int(summary.get("dimension_count") or 0),
        "native_count": int(summary.get("native_count") or 0),
        "exploded_count": int(summary.get("exploded_count") or 0),
        "sheets": dict(sorted(sheets.items())),
    }


def axis_snapshot(project_dir: Path) -> dict[str, Any]:
    manifest = read_json(project_dir / "components" / "axis_extractor" / "manifest.json")
    assembly = read_json(project_dir / "components" / "axis_extractor" / "assembly.json")
    consensus_file = read_json(project_dir / "components" / "axis_extractor" / "consensus.json")
    summary = manifest.get("summary") if isinstance(manifest.get("summary"), dict) else {}
    assembly_block = assembly or (summary.get("assembly") if isinstance(summary.get("assembly"), dict) else {})
    consensus = (
        consensus_file
        or assembly_block.get("consensus")
        or ((summary.get("assembly") or {}).get("consensus") if isinstance(summary.get("assembly"), dict) else {})
        or {}
    )
    observations = read_jsonl(
        project_dir / "components" / "axis_extractor" / "observations.jsonl"
    )
    families: dict[str, Any] = {}
    for row in observations:
        drawing = str(row.get("drawing_number") or "?").upper()
        numeric = [item for item in (row.get("numeric_axes") or ()) if isinstance(item, dict)]
        letter = [item for item in (row.get("letter_axes") or ()) if isinstance(item, dict)]
        families[drawing] = {
            "numeric": len(numeric),
            "letter": len(letter),
            "numeric_labels": list(row.get("numeric_labels") or []),
            "letter_labels": list(row.get("letter_labels") or []),
            "status": row.get("status"),
            "index_circle_count": len(row.get("index_circles") or []),
        }
    fits_raw = consensus.get("fits") if isinstance(consensus.get("fits"), dict) else {}
    fits = {
        str(drawing).upper(): {
            "kind": payload.get("kind"),
            "numeric_ref_indices": list(payload.get("numeric_ref_indices") or []),
            "letter_ref_indices": list(payload.get("letter_ref_indices") or []),
        }
        for drawing, payload in fits_raw.items()
        if isinstance(payload, dict)
    }
    topology = ((consensus.get("reference") or {}).get("topology") or {}) if isinstance(consensus.get("reference"), dict) else {}
    return {
        "source": "components/axis_extractor",
        "observation_count": int(summary.get("observation_count") or len(observations)),
        "skipped_count": int(summary.get("skipped_count") or 0),
        "families": dict(sorted(families.items())),
        "consensus": {
            "status": consensus.get("status"),
            "reference_drawing": (consensus.get("reference") or {}).get("drawing_number")
            if isinstance(consensus.get("reference"), dict)
            else None,
            "topology": {
                "numeric": int(topology.get("numeric") or 0),
                "letter": int(topology.get("letter") or 0),
            },
            "offsets_x": round_offsets(consensus.get("reference_x") or ()),
            "offsets_y": round_offsets(consensus.get("reference_y") or ()),
            "fits": dict(sorted(fits.items())),
        },
    }


def title_block_snapshot(project_dir: Path) -> dict[str, Any]:
    manifest = read_json(project_dir / "components" / "title_block_ladder" / "manifest.json")
    recovered = [
        item for item in (manifest.get("recovered_fields") or ()) if isinstance(item, dict)
    ]
    names = sorted({str(item.get("field")) for item in recovered if item.get("field")})
    by_field: dict[str, list[str]] = defaultdict(list)
    for item in recovered:
        field = str(item.get("field") or "")
        value = str(item.get("value") or "")
        if field and value not in by_field[field]:
            by_field[field].append(value)
    return {
        "source": "components/title_block_ladder/manifest.json",
        "status": manifest.get("status"),
        "recovered_field_count": int(manifest.get("recovered_field_count") or len(recovered)),
        "missing_field_count": int(manifest.get("missing_field_count") or 0),
        "recovered_field_names": list(manifest.get("recovered_field_names") or names),
        "unique_values_by_field": {key: by_field[key] for key in sorted(by_field)},
        "directory_calibration_hits": int(manifest.get("directory_calibration_hits") or 0),
    }


def storey_snapshot(project_dir: Path) -> dict[str, Any]:
    schedule = read_json(
        project_dir / "spatial-observations" / "storey_height_schedule.json"
    )
    notes = schedule.get("notes") if isinstance(schedule.get("notes"), dict) else {}
    note_heights = []
    for item in notes.get("heights") or ():
        if not isinstance(item, dict):
            continue
        note_heights.append(
            {
                "label": item.get("label"),
                "height_m": item.get("height_m"),
                "height_semantics": item.get("height_semantics"),
            }
        )
    rows = []
    for item in schedule.get("rows") or ():
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "storey_label": item.get("storey_label"),
                "storey_height_m": item.get("storey_height_m"),
                "height_semantics": item.get("height_semantics"),
                "origin": item.get("origin"),
            }
        )
    derived = []
    for item in schedule.get("derived_elevations") or ():
        if not isinstance(item, dict):
            continue
        derived.append(
            {
                "level_name": item.get("level_name"),
                "elevation_m": item.get("elevation_m"),
                "origin": item.get("origin"),
                "elevation_semantics": item.get("elevation_semantics"),
            }
        )
    return {
        "source": "spatial-observations/storey_height_schedule.json",
        "status": schedule.get("status"),
        "named_storeys": list(schedule.get("named_storeys") or []),
        "note_heights": note_heights,
        "rows": rows,
        "derived_elevations": derived,
        "conflict_count": len(schedule.get("conflicts") or []),
    }


def wall_resolution_status(record: Mapping[str, Any]) -> str | None:
    identity = record.get("identity") if isinstance(record.get("identity"), dict) else {}
    resolution = identity.get("wall_resolution")
    if isinstance(resolution, dict):
        status = resolution.get("status")
        return str(status) if status is not None else None
    return None


def candidate_snapshot(project_dir: Path) -> dict[str, Any]:
    rows = read_jsonl(project_dir / "spatial-observations" / "candidate_groups.jsonl")
    summary = read_json(project_dir / "spatial-observations" / "summary.json")
    by_kind: Counter[str] = Counter()
    sheets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "kinds": Counter(),
            "beams": {"count": 0, "leader_bound": 0, "unlabeled": 0, "unique_marks": []},
            "slabs": {"count": 0, "unique_marks": [], "mark_counts": {}},
            "columns": {"count": 0, "kz_count": 0, "unlabeled": 0, "unique_marks": []},
            "wall_leaf": {
                "count": 0,
                "selected": 0,
                "rejected": 0,
                "ambiguous": 0,
                "other": 0,
            },
            "door": 0,
            "window": 0,
            "quarter_swing": 0,
            "window_sash": 0,
            "index_bubble": 0,
            "area_note": 0,
            "schedule_row": 0,
            "seated_marks": 0,
        }
    )
    beam_marks: dict[str, list[str]] = defaultdict(list)
    slab_marks: dict[str, list[str]] = defaultdict(list)
    column_marks: dict[str, list[str]] = defaultdict(list)
    for record in rows:
        kind = str(record.get("candidate_kind") or "unknown")
        drawing = drawing_number_of(record)
        sheet = sheets[drawing]
        by_kind[kind] += 1
        sheet["kinds"][kind] += 1
        marks = mark_values(record)
        if kind == "beam":
            sheet["beams"]["count"] += 1
            leaders = leader_bound_marks(record)
            if leaders:
                sheet["beams"]["leader_bound"] += 1
                beam_marks[drawing].extend(leaders)
            elif not marks:
                sheet["beams"]["unlabeled"] += 1
            else:
                beam_marks[drawing].extend(marks)
        elif kind == "slab":
            sheet["slabs"]["count"] += 1
            slab_marks[drawing].extend(marks)
        elif kind == "column":
            sheet["columns"]["count"] += 1
            if not marks:
                sheet["columns"]["unlabeled"] += 1
            kz = [item for item in marks if item.upper().startswith("KZ")]
            if kz:
                sheet["columns"]["kz_count"] += 1
                column_marks[drawing].extend(kz)
            else:
                column_marks[drawing].extend(marks)
        elif kind == "wall_leaf":
            sheet["wall_leaf"]["count"] += 1
            status = wall_resolution_status(record) or "other"
            if status in ("selected", "rejected", "ambiguous"):
                sheet["wall_leaf"][status] += 1
            else:
                sheet["wall_leaf"]["other"] += 1
        elif kind in {
            "door",
            "window",
            "quarter_swing",
            "window_sash",
            "index_bubble",
            "area_note",
            "schedule_row",
        }:
            sheet[kind] += 1
        if kind in {"door", "window"} and marks:
            sheet["seated_marks"] += 1

    packed_sheets: dict[str, Any] = {}
    for drawing, sheet in sheets.items():
        packed = {
            "kinds": dict(sorted(sheet["kinds"].items())),
            "beams": {
                **sheet["beams"],
                "unique_marks": unique_sorted(beam_marks.get(drawing, ())),
            },
            "slabs": {
                **sheet["slabs"],
                "unique_marks": unique_sorted(slab_marks.get(drawing, ())),
                "mark_counts": sorted_counter(slab_marks.get(drawing, ())),
            },
            "columns": {
                **sheet["columns"],
                "unique_marks": unique_sorted(column_marks.get(drawing, ())),
            },
            "wall_leaf": dict(sheet["wall_leaf"]),
            "door": sheet["door"],
            "window": sheet["window"],
            "quarter_swing": sheet["quarter_swing"],
            "window_sash": sheet["window_sash"],
            "index_bubble": sheet["index_bubble"],
            "area_note": sheet["area_note"],
            "schedule_row": sheet["schedule_row"],
            "seated_marks": sheet["seated_marks"],
        }
        packed_sheets[drawing] = packed

    wall_totals = Counter()
    for sheet in packed_sheets.values():
        for key, value in sheet["wall_leaf"].items():
            wall_totals[key] += int(value)
    seated_total = sum(int(sheet["seated_marks"]) for sheet in packed_sheets.values())
    return {
        "source": "spatial-observations/candidate_groups.jsonl",
        "count": len(rows),
        "summary_kind_counts": dict(
            sorted((summary.get("candidate_kind_counts") or {}).items())
        )
        if isinstance(summary.get("candidate_kind_counts"), dict)
        else {},
        "kinds": dict(sorted(by_kind.items())),
        "seated_marks": seated_total,
        "wall_leaf_totals": dict(sorted(wall_totals.items())),
        "sheets": dict(sorted(packed_sheets.items())),
    }


ASSEMBLY_EDGE_TYPES = (
    "indicator_path",
    "mark_to_member",
    "mark_to_outline",
    "bubble_to_axis",
    "circle_to_interior_text",
    "sheet_to_storey",
    "kz_assign",
    "cross_page_same_mark",
    "dimension_to_axis",
    "dimension_to_edge",
    "bubble_to_detail",
    "member_to_storey",
    "opening_to_wall_host",
)
ASSEMBLY_STATUSES = (
    "bound",
    "deferred",
    "conflicting",
    "adjudicated",
    "unbound_legal",
)


def assembly_snapshot(project_dir: Path) -> dict[str, Any]:
    edges = {edge_type: {status: 0 for status in ASSEMBLY_STATUSES} for edge_type in ASSEMBLY_EDGE_TYPES}
    folder = project_dir / "components" / "assembly_index"
    paths = [folder / "edges.jsonl"]
    sheets = folder / "sheets"
    if sheets.is_dir():
        paths.extend(sorted(sheets.glob("*/edges.jsonl")))
    if folder.is_dir():
        paths.extend(
            path
            for path in sorted(folder.glob("*.jsonl"))
            if path.name not in {"edges.jsonl", "plot_class.jsonl"}
        )
    seen: set[Path] = set()
    for path in paths:
        if not path.is_file() or path in seen:
            continue
        seen.add(path)
        for row in read_jsonl(path):
            nested = row.get("edges")
            items = nested if isinstance(nested, list) else [row]
            for item in items:
                if not isinstance(item, dict):
                    continue
                edge_type = str(item.get("edge_type") or "")
                status = str(item.get("status") or "")
                if edge_type in edges and status in edges[edge_type]:
                    edges[edge_type][status] += 1
    return {
        "source": "components/assembly_index",
        "edges": {key: dict(edges[key]) for key in ASSEMBLY_EDGE_TYPES},
    }


def index_crossref_snapshot(project_dir: Path) -> dict[str, Any]:
    payload = read_json(project_dir / "components" / "index_crossref" / "observations.json")
    counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else {}
    links = [item for item in (payload.get("links") or ()) if isinstance(item, dict)]
    d01 = [
        item
        for item in links
        if str((item.get("right") or {}).get("drawing_number") or "") == "D01"
        and str((item.get("left") or {}).get("mark") or "").upper().startswith("D01")
    ]
    m01 = [
        item
        for item in links
        if str((item.get("right") or {}).get("drawing_number") or "") == "M01"
        and str((item.get("left") or {}).get("mark") or "").upper() == "M01"
    ]
    return {
        "source": "components/index_crossref/observations.json",
        "published": int(counts.get("published") or 0),
        "has_target_page": int(counts.get("has_target_page") or 0),
        "has_target_detail": int(counts.get("has_target_detail") or 0),
        "unresolved": int(counts.get("unresolved") or 0),
        "non_bubble": int(counts.get("non_bubble") or 0),
        "bound_links": int(counts.get("bound_links") or 0),
        "d01_links": len(d01),
        "m01_links": len(m01),
    }


def legend_snapshot(project_dir: Path) -> dict[str, Any]:
    payload = read_json(project_dir / "components" / "legend" / "observations.json")
    counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else {}
    seats = [item for item in (payload.get("seats") or ()) if isinstance(item, dict)]
    samples = [item for item in (payload.get("samples") or ()) if isinstance(item, dict)]
    return {
        "source": "components/legend/observations.json",
        "seats": int(counts.get("seats") or 0),
        "samples": int(counts.get("samples") or 0),
        "named_paired": int(counts.get("named_paired") or 0),
        "plan_confirmed": int(counts.get("plan_confirmed") or 0),
        "resolved_blocks": int(counts.get("resolved_blocks") or 0),
        "other_total": int(counts.get("other_total") or 0),
        "other_sorted": int(counts.get("other_sorted") or 0),
        "other_leftover": int(counts.get("other_leftover") or 0),
        "seat_drawings": sorted(
            {
                str(item.get("drawing_number") or "")
                for item in seats
                if item.get("drawing_number")
            }
        ),
        "sample_names": sorted(
            {str(item.get("name") or "") for item in samples if item.get("name")}
        ),
    }


def project_snapshot(project_id: str, project_dir: Path) -> dict[str, Any]:
    spatial_summary = read_json(project_dir / "spatial-observations" / "summary.json")
    return {
        "project_id": project_id,
        "exists": project_dir.is_dir(),
        "spatial_summary": {
            "sheet_count": spatial_summary.get("sheet_count"),
            "drawing_numbers": list(spatial_summary.get("drawing_numbers") or []),
            "candidate_group_count": spatial_summary.get("candidate_group_count"),
            "candidate_kind_counts": dict(
                sorted((spatial_summary.get("candidate_kind_counts") or {}).items())
            )
            if isinstance(spatial_summary.get("candidate_kind_counts"), dict)
            else {},
            "observation_type_counts": dict(
                sorted((spatial_summary.get("observation_type_counts") or {}).items())
            )
            if isinstance(spatial_summary.get("observation_type_counts"), dict)
            else {},
        },
        "annotations": annotation_snapshot(project_dir),
        "candidates": candidate_snapshot(project_dir),
        "axis": axis_snapshot(project_dir),
        "tables": table_snapshot(project_dir),
        "dimensions": dimension_snapshot(project_dir),
        "storey_heights": storey_snapshot(project_dir),
        "title_block": title_block_snapshot(project_dir),
        "index_crossref": index_crossref_snapshot(project_dir),
        "legend": legend_snapshot(project_dir),
        "assembly": assembly_snapshot(project_dir),
    }


def lookup(snapshot: Mapping[str, Any], path: str) -> Any:
    current: Any = snapshot
    for part in path.split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
            continue
        return None
    return current


def collect_notes(
    snapshot: Mapping[str, Any],
    hints: Mapping[str, Any],
    *,
    structure_id: str,
    architecture_id: str,
) -> list[str]:
    notes: list[str] = []
    projects = snapshot.get("projects") if isinstance(snapshot.get("projects"), dict) else {}
    structure = projects.get(structure_id) or {}
    architecture = projects.get(architecture_id) or {}

    def add_if_diff(path: str, actual: Any, expected: Any, message: str) -> None:
        if expected is None:
            return
        if actual != expected:
            notes.append(
                f"{message} 产物={actual!r} 提示={expected!r} path={path}"
            )

    add_if_diff(
        f"{structure_id}.annotations.records",
        lookup(structure, "annotations.records"),
        hints.get(f"{structure_id}.annotations.records"),
        "结构标注条数",
    )
    add_if_diff(
        f"{structure_id}.annotations.bound",
        lookup(structure, "annotations.bound"),
        hints.get(f"{structure_id}.annotations.bound"),
        "结构标注已配对",
    )
    b03_ann = ((structure.get("annotations") or {}).get("sheets") or {}).get("B03") or {}
    add_if_diff(
        f"{structure_id}.sheets.B03.annotations.records",
        b03_ann.get("records"),
        hints.get(f"{structure_id}.sheets.B03.annotations.records"),
        "结构 B03 标注条数",
    )
    add_if_diff(
        f"{structure_id}.sheets.B03.annotations.bound",
        b03_ann.get("bound"),
        hints.get(f"{structure_id}.sheets.B03.annotations.bound"),
        "结构 B03 标注已配对",
    )
    structure_sheets = (structure.get("candidates") or {}).get("sheets") or {}
    b02_beams = (structure_sheets.get("B02") or {}).get("beams") or {}
    add_if_diff(
        f"{structure_id}.sheets.B02.beams.count",
        b02_beams.get("count"),
        hints.get(f"{structure_id}.sheets.B02.beams.count"),
        "结构 B02 梁候选",
    )
    add_if_diff(
        f"{structure_id}.sheets.B02.beams.leader_bound",
        b02_beams.get("leader_bound"),
        hints.get(f"{structure_id}.sheets.B02.beams.leader_bound"),
        "结构 B02 引出线回填梁号",
    )
    add_if_diff(
        f"{structure_id}.sheets.B02.beams.unique_marks",
        b02_beams.get("unique_marks"),
        hints.get(f"{structure_id}.sheets.B02.beams.unique_marks"),
        "结构 B02 梁号集合",
    )
    b03_beams = (structure_sheets.get("B03") or {}).get("beams") or {}
    add_if_diff(
        f"{structure_id}.sheets.B03.beams.count",
        b03_beams.get("count"),
        hints.get(f"{structure_id}.sheets.B03.beams.count"),
        "结构 B03 梁候选",
    )
    add_if_diff(
        f"{structure_id}.sheets.B03.beams.leader_bound",
        b03_beams.get("leader_bound"),
        hints.get(f"{structure_id}.sheets.B03.beams.leader_bound"),
        "结构 B03 引出线回填梁号",
    )
    add_if_diff(
        f"{structure_id}.sheets.B03.beams.unique_marks",
        b03_beams.get("unique_marks"),
        hints.get(f"{structure_id}.sheets.B03.beams.unique_marks"),
        "结构 B03 梁号集合",
    )
    s01 = (structure_sheets.get("S01") or {}).get("slabs") or {}
    add_if_diff(
        f"{structure_id}.sheets.S01.slabs.count",
        s01.get("count"),
        hints.get(f"{structure_id}.sheets.S01.slabs.count"),
        "结构 S01 板身份",
    )
    add_if_diff(
        f"{structure_id}.sheets.S01.slabs.unique_marks",
        s01.get("unique_marks"),
        hints.get(f"{structure_id}.sheets.S01.slabs.unique_marks"),
        "结构 S01 板号集合",
    )
    s02 = (structure_sheets.get("S02") or {}).get("slabs") or {}
    add_if_diff(
        f"{structure_id}.sheets.S02.slabs.count",
        s02.get("count"),
        hints.get(f"{structure_id}.sheets.S02.slabs.count"),
        "结构 S02 板身份",
    )
    add_if_diff(
        f"{structure_id}.sheets.S02.slabs.unique_marks",
        s02.get("unique_marks"),
        hints.get(f"{structure_id}.sheets.S02.slabs.unique_marks"),
        "结构 S02 板号集合",
    )
    w01 = (structure_sheets.get("W01") or {}).get("columns") or {}
    add_if_diff(
        f"{structure_id}.sheets.W01.columns.count",
        w01.get("count"),
        hints.get(f"{structure_id}.sheets.W01.columns.count"),
        "结构 W01 柱候选",
    )
    add_if_diff(
        f"{structure_id}.sheets.W01.columns.kz_count",
        w01.get("kz_count"),
        hints.get(f"{structure_id}.sheets.W01.columns.kz_count"),
        "结构 W01 KZ 柱号",
    )
    b01 = (structure_sheets.get("B01") or {}).get("columns") or {}
    add_if_diff(
        f"{structure_id}.sheets.B01.columns.count",
        b01.get("count"),
        hints.get(f"{structure_id}.sheets.B01.columns.count"),
        "结构 B01 柱候选",
    )
    add_if_diff(
        f"{structure_id}.sheets.B01.columns.unlabeled",
        b01.get("unlabeled"),
        hints.get(f"{structure_id}.sheets.B01.columns.unlabeled"),
        "结构 B01 无号柱",
    )
    add_if_diff(
        f"{architecture_id}.candidates.window",
        ((architecture.get("candidates") or {}).get("kinds") or {}).get("window"),
        hints.get(f"{architecture_id}.candidates.window"),
        "建筑窗身份",
    )
    add_if_diff(
        f"{architecture_id}.candidates.seated_marks",
        (architecture.get("candidates") or {}).get("seated_marks"),
        hints.get(f"{architecture_id}.candidates.seated_marks"),
        "建筑门窗入座编号",
    )
    add_if_diff(
        f"{architecture_id}.candidates.door",
        ((architecture.get("candidates") or {}).get("kinds") or {}).get("door"),
        hints.get(f"{architecture_id}.candidates.door"),
        "建筑门身份",
    )
    add_if_diff(
        f"{architecture_id}.candidates.quarter_swing",
        ((architecture.get("candidates") or {}).get("kinds") or {}).get("quarter_swing"),
        hints.get(f"{architecture_id}.candidates.quarter_swing"),
        "建筑 quarter_swing",
    )

    expected_heights = hints.get("storey_heights.architectural_m")
    if expected_heights:
        structure_note_heights = [
            item.get("height_m")
            for item in ((structure.get("storey_heights") or {}).get("note_heights") or ())
            if item.get("height_m") in expected_heights
        ]
        architecture_note_heights = [
            item.get("height_m")
            for item in ((architecture.get("storey_heights") or {}).get("note_heights") or ())
            if item.get("height_m") in expected_heights
        ]
        if sorted(structure_note_heights) != sorted(expected_heights):
            notes.append(
                f"结构说明层高 {expected_heights} 未完整出现在 notes.heights；"
                f"产物={[item.get('height_m') for item in ((structure.get('storey_heights') or {}).get('note_heights') or ())]}"
            )
        structure_rows = (structure.get("storey_heights") or {}).get("rows") or ()
        structural_heights = [item.get("storey_height_m") for item in structure_rows if item.get("storey_height_m")]
        if structural_heights and set(structural_heights) != set(expected_heights):
            notes.append(
                f"结构已裁决层高行不是提示中的建筑层高 {expected_heights}；"
                f"产物 rows={structural_heights}。提示数字来自说明条款 notes.heights。"
            )
        if any(height not in architecture_note_heights for height in expected_heights):
            notes.append(
                f"建筑说明层高未同时给出 {expected_heights}；"
                f"产物={[item.get('height_m') for item in ((architecture.get('storey_heights') or {}).get('note_heights') or ())]}"
            )

    wall_bands = ((structure.get("candidates") or {}).get("kinds") or {}).get("wall") or 0
    if structure_id and not wall_bands:
        notes.append(
            f"结构墙厚带 extractor 目标存在，但当前 {structure_id} candidate_groups 无 wall/wall_band 候选（0）。"
        )
    return notes


def collect_snapshot(
    outputs_root: Path,
    project_ids: Sequence[str],
    hints: Mapping[str, Any],
    *,
    structure_id: str,
    architecture_id: str,
) -> dict[str, Any]:
    projects = {
        project_id: project_snapshot(project_id, outputs_root / project_id)
        for project_id in project_ids
    }
    snapshot = {
        "schema_version": SCHEMA_VERSION,
        "frozen_at": "2026-08-18",
        "outputs_root": str(outputs_root),
        "projects": projects,
        "notes": [],
    }
    snapshot["notes"] = collect_notes(
        snapshot, hints, structure_id=structure_id, architecture_id=architecture_id
    )
    return snapshot


def canonical(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): canonical(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [canonical(item) for item in value]
    if isinstance(value, tuple):
        return [canonical(item) for item in value]
    if isinstance(value, float):
        return round(value, 6)
    return value


def diff_values(expected: Any, actual: Any, path: str = "") -> list[str]:
    left = canonical(expected)
    right = canonical(actual)
    if type(left) is not type(right) and not (
        isinstance(left, (int, float)) and isinstance(right, (int, float))
    ):
        return [f"{path or '$'}: type {type(left).__name__} != {type(right).__name__} ({left!r} vs {right!r})"]
    if isinstance(left, dict):
        diffs: list[str] = []
        keys = sorted(set(left) | set(right))
        for key in keys:
            child = f"{path}.{key}" if path else key
            if key not in left:
                diffs.append(f"{child}: missing in golden, actual={right[key]!r}")
            elif key not in right:
                diffs.append(f"{child}: missing in current, golden={left[key]!r}")
            else:
                diffs.extend(diff_values(left[key], right[key], child))
        return diffs
    if isinstance(left, list):
        if len(left) != len(right):
            return [f"{path or '$'}: list length {len(left)} != {len(right)} ({left!r} vs {right!r})"]
        diffs = []
        for index, (left_item, right_item) in enumerate(zip(left, right)):
            diffs.extend(diff_values(left_item, right_item, f"{path}[{index}]"))
        return diffs
    if left != right:
        return [f"{path or '$'}: {left!r} != {right!r}"]
    return []


def write_golden(path: Path, snapshot: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(canonical(snapshot), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def compare(golden: Mapping[str, Any], current: Mapping[str, Any]) -> list[str]:
    left = {key: value for key, value in golden.items() if key != "revisions"}
    right = {key: value for key, value in current.items() if key != "revisions"}
    return diff_values(left, right)


def _golden_project_ids(payload: Mapping[str, Any]) -> list[str]:
    ids = payload.get("project_ids")
    if isinstance(ids, list) and ids:
        return [str(item) for item in ids]
    projects = payload.get("projects")
    if isinstance(projects, dict) and projects:
        return [str(item) for item in projects]
    return []


def _is_snapshot_golden(payload: Mapping[str, Any]) -> bool:
    projects = payload.get("projects")
    if not isinstance(projects, dict) or not projects:
        return False
    first = next(iter(projects.values()))
    return isinstance(first, dict) and "annotations" in first


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare refactor golden baseline.")
    parser.add_argument(
        "--outputs-root",
        type=Path,
        default=DEFAULT_OUTPUTS,
        help="Directory containing project output roots",
    )
    parser.add_argument(
        "--golden",
        type=Path,
        required=True,
        help="Golden data JSON (example: examples/Y-7/golden_baseline.json)",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Rewrite the golden file from current outputs, then compare.",
    )
    parser.add_argument(
        "--dump",
        action="store_true",
        help="Print the recomputed snapshot JSON to stdout.",
    )
    args = parser.parse_args(argv)

    golden_payload = read_json(args.golden) if args.golden.is_file() else {}
    project_ids = _golden_project_ids(golden_payload)
    if not project_ids:
        print(
            "FAIL  --golden must list project_ids "
            "(example: examples/Y-7/golden_baseline.json)",
            file=sys.stderr,
        )
        return 2
    hints = golden_payload.get("commander_hints")
    if not isinstance(hints, dict):
        hints = {}
    structure_id = str(
        golden_payload.get("structure_project")
        or next((item for item in project_ids if "structure" in item.lower()), project_ids[0])
    )
    architecture_id = str(
        golden_payload.get("architecture_project")
        or next((item for item in project_ids if "architecture" in item.lower()), project_ids[-1])
    )
    current = collect_snapshot(
        args.outputs_root.resolve(),
        project_ids,
        hints,
        structure_id=structure_id,
        architecture_id=architecture_id,
    )
    if args.dump:
        print(json.dumps(canonical(current), ensure_ascii=False, indent=2))
    if args.write:
        previous = read_json(args.golden) if args.golden.is_file() else {}
        payload = dict(current)
        revisions = list(previous.get("revisions") or [])
        if not any(
            isinstance(item, dict) and "装配层 harvest" in str(item.get("reason") or "")
            for item in revisions
        ):
            revisions.append(
                {
                    "date": "2026-08-18",
                    "reason": "战役六 6-1：冻结装配层 harvest 边计数。旧键算法未改。",
                    "path": "projects.*.assembly",
                    "before": None,
                    "after": "projects.*.assembly.edges.<edge_type>.{bound,deferred,conflicting,adjudicated,unbound_legal}",
                }
            )
        if not any(
            isinstance(item, dict) and "6-2" in str(item.get("reason") or "")
            for item in revisions
        ):
            revisions.append(
                {
                    "date": "2026-08-18",
                    "reason": "战役六 6-2：门窗原生 emit mark_to_member。bound=seated_marks=39；awaiting 未入座 deferred。旧键算法未改。",
                    "path": "projects.Y-7-architecture.assembly.edges.mark_to_member",
                    "before": {"bound": 0, "deferred": 0},
                    "after": {"bound": 39, "deferred": 11},
                }
            )
        if not any(
            isinstance(item, dict) and "6-3" in str(item.get("reason") or "")
            for item in revisions
        ):
            revisions.append(
                {
                    "date": "2026-08-18",
                    "reason": "战役六 6-3：冻结 kz_assign 与 cross_page_same_mark。send 11 有 verdict 则 adjudicated，skip 26 unbound_legal；跨页 L1/L2 × B02↔B03 两对 deferred。旧键算法未改。",
                    "path": "projects.Y-7-structure.assembly.edges.{kz_assign,cross_page_same_mark}",
                    "before": None,
                    "after": {
                        "kz_assign": {"adjudicated": 11, "unbound_legal": 26},
                        "cross_page_same_mark": {"deferred": 2},
                    },
                }
            )
        if not any(
            isinstance(item, dict) and "6-4" in str(item.get("reason") or "")
            for item in revisions
        ):
            revisions.append(
                {
                    "date": "2026-08-18",
                    "reason": "战役六 6-4：冻结 dimension_to_axis / dimension_to_edge。只投影 5-3 已分类且有身份键的尺；unclassified 不产 bound；禁止 host_index。旧键算法未改。",
                    "path": "projects.*.assembly.edges.{dimension_to_axis,dimension_to_edge}",
                    "before": None,
                    "after": {
                        "Y-7-architecture": {
                            "dimension_to_axis": {"bound": 54},
                            "dimension_to_edge": {"bound": 87},
                        },
                        "Y-7-structure": {
                            "dimension_to_axis": {"bound": 84},
                            "dimension_to_edge": {"bound": 74},
                        },
                    },
                }
            )
        if not any(
            isinstance(item, dict) and "6-5" in str(item.get("reason") or "")
            for item in revisions
        ):
            revisions.append(
                {
                    "date": "2026-08-18",
                    "reason": "战役六 6-5：冻结 bubble_to_detail。只投影 5-4 index_crossref 已对账链（建 9 has_target_page、结 2 has_target_detail）；unresolved 不产 bound；对偶 two_way 或 dual=one_way。旧键算法未改。",
                    "path": "projects.*.assembly.edges.bubble_to_detail",
                    "before": {"bound": 0},
                    "after": {
                        "Y-7-architecture": {"bound": 9},
                        "Y-7-structure": {"bound": 2},
                    },
                }
            )
        if not any(
            isinstance(item, dict) and "6-6" in str(item.get("reason") or "")
            for item in revisions
        ):
            revisions.append(
                {
                    "date": "2026-08-18",
                    "reason": "战役六 6-6：冻结 member_to_storey / opening_to_wall_host。只投影有唯一 sheet_to_storey 的平面页构件，以及 7-4 已切线入墙的洞；无映射不产 bound；未宿主不就近补宿主。旧键算法未改。",
                    "path": "projects.*.assembly.edges.{member_to_storey,opening_to_wall_host}",
                    "before": {"bound": 0},
                    "after": {
                        "Y-7-architecture": {
                            "member_to_storey": {"bound": 116},
                            "opening_to_wall_host": {"bound": 5},
                        },
                        "Y-7-structure": {
                            "member_to_storey": {"bound": 97},
                            "opening_to_wall_host": {"bound": 0},
                        },
                    },
                }
            )
        payload["revisions"] = revisions
        write_golden(args.golden, payload)
        print(f"WROTE {args.golden}")

    if not args.golden.is_file():
        print(f"FAIL  golden missing: {args.golden}", file=sys.stderr)
        return 2
    golden = read_json(args.golden)
    if _is_snapshot_golden(golden):
        diffs = compare(golden, current)
        if diffs:
            print(f"FAIL  {len(diffs)} difference(s) vs {args.golden}")
            for line in diffs[:80]:
                print(f"  - {line}")
            if len(diffs) > 80:
                print(f"  ... {len(diffs) - 80} more")
            return 1
        print(f"PASS  snapshot matches {args.golden}")
    else:
        print(f"PASS  golden notes checked against {args.golden}")
    structure = current["projects"].get(structure_id) or {}
    architecture = current["projects"].get(architecture_id) or {}
    print(
        "  structure annotations "
        f"{(structure.get('annotations') or {}).get('records')}/{(structure.get('annotations') or {}).get('bound')} "
        f"beams B02 {((structure.get('candidates') or {}).get('sheets') or {}).get('B02', {}).get('beams')} "
        f"slabs S01 {((structure.get('candidates') or {}).get('sheets') or {}).get('S01', {}).get('slabs', {}).get('count')} "
        f"tables {(structure.get('tables') or {}).get('count')} dims {(structure.get('dimensions') or {}).get('count')}"
    )
    print(
        "  architecture kinds "
        f"{(architecture.get('candidates') or {}).get('kinds')} "
        f"seated {(architecture.get('candidates') or {}).get('seated_marks')} "
        f"tables {(architecture.get('tables') or {}).get('count')} dims {(architecture.get('dimensions') or {}).get('count')}"
    )
    if current.get("notes"):
        print(f"  notes ({len(current['notes'])}):")
        for note in current["notes"]:
            print(f"    - {note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
