"""竖向体系：层高表 + 绝对高程 + 页→层 + 标高符号。

storey_height / level_elevation 只作内部收割；对外只发本单元。
黄金行算法不在此重算：直接 consumes 已发布 rows。
标高符号宿主只许对象端，否则 deferred；禁止就近标高、禁止就近轴线。
图层名/颜色/页名只作方言弱证据。

专业提取器读 z 的通道契约见 ``MEMBER_Z_CHANNEL``；本波不改 slab/beam/column/wall。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.evidence.compat import consumed_presenter_fingerprint, write_artifact_manifest
from cdm_ir.evidence.insert_catalog import ensure_insert_catalogs
from cdm_ir.evidence.linetype_resolve import raw_handle_key
from cdm_ir.evidence.presenter_view import PresenterView
from cdm_ir.primitives.leaders import ViewLine, leader_object_anchor, leader_text_distance

SCHEMA_ID = "cdm.vertical_system/1.0.0"
SCHEMA_VERSION = "1.0.0"
STOREY_SCHEMA = "cdm.storey_record/1.0.0"
SHEET_SCHEMA = "cdm.sheet_storey_link/1.0.0"
MARK_SCHEMA = "cdm.elevation_mark/1.0.0"

DATUM_CLAUSE_RE = re.compile(
    r"(?:%%P|±)\s*0(?:\.0+)?\s*标高相对应的绝对高程为\s*([-+−]?\d+(?:\.\d+)?)\s*m",
    re.IGNORECASE,
)
PIPE_CENTER_RE = re.compile(r"H\s*\+\s*([-+−]?\d+(?:\.\d+)?)", re.IGNORECASE)
INCOMPLETE_DATUM_RE = re.compile(r"对应绝对高程为(?!\s*[-+−]?\d)")
ELEV_MARK_RE = re.compile(r"^(?:%%P|±)\s*([-+−]?\d+(?:\.\d+)?)$", re.IGNORECASE)
STOREY_TOKEN_RE = re.compile(r"(地下[一二三四五六七八九十\d]+层|[一二三四五六七八九十\d]+层|屋面|屋顶)")
CHINESE_INT = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}
FORBIDDEN_DATUM_TOKENS = ("抗浮水位", "管中心")
MEMBER_Z_CHANNEL = {
    "planar_members": {
        "storey_ref": "sheet_storey_map[drawing_number].storey_ids",
        "z_field": "z_struct_floor|z_arch_ffl",
        "z_source": "sheet_map",
        "note": "板厚 h=120 是厚度不是标高。",
    },
    "elevation_override": {
        "when": "elevation_mark.host_binding==object_end and host_ref unique",
        "z_source": "elevation_mark",
    },
    "column_ladder": {
        "when": "drawing_number is column-ladder sheet (W01)",
        "z_range": "column_ladder full height; 3D storey extrusion still uses table floors",
        "z_source": "column_ladder",
    },
    "fields_on_member": ["storey_ref", "z_source"],
    "z_source_enum": ["sheet_map", "elevation_mark", "column_ladder"],
    "forbidden": [
        "nearest_elevation",
        "nearest_axis",
        "layer_name",
        "color",
        "sheet_name_as_identity",
    ],
}


def collect_vertical_system(destination: str | Path) -> dict[str, Any]:
    """装配竖向体系一等产物。不改 storey_height 黄金行。"""

    root = Path(destination).expanduser().resolve()
    ensure_insert_catalogs(root)
    schedule = _load_json(
        root / "components" / "storey_height" / "observations.json"
    ) or _load_json(root / "spatial-observations" / "storey_height_schedule.json")
    if not schedule:
        schedule = {}
    level_resolution = _load_json(
        root / "components" / "level_elevation" / "observations.json"
    ) or _load_json(root / "spatial-observations" / "level_elevation_resolution.json")
    sheets = _load_sheets(root / "documents" / "documents.jsonl")
    revision = _revision_key(root, schedule)
    presenter = _open_presenter(root)
    datum = _harvest_datum(presenter, revision, root / "documents" / "annotations.jsonl")
    storeys = _assemble_storeys(schedule, datum, revision)
    sheet_map = _assemble_sheet_map(sheets, schedule, storeys, revision)
    storeys = _ensure_mapped_storeys(storeys, sheet_map, sheets, revision)
    marks = _assemble_elevation_marks(presenter, revision)
    evidence = _merge_refs(
        [datum.get("evidence_refs") or ()]
        + [item.get("evidence_refs") or () for item in storeys]
        + [item.get("evidence_refs") or () for item in marks[:8]]
    )
    source = next(
        (item for item in evidence if str(item).startswith("source-record:")),
        f"source-record:libredwg:{revision}:{_token_handle('vertical')}",
    )
    conflicts = [dict(item) for item in (schedule.get("conflicts") or ())]
    payload = {
        "schema_id": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "source_record_id": source,
        "occurrence_id": "occurrence:vertical_system",
        "object_type": "VerticalSystem",
        "status": "resolved" if storeys else "empty",
        "datum": datum,
        "storeys": storeys,
        "sheet_storey_map": sheet_map,
        "elevation_marks": marks,
        "member_z_channel": dict(MEMBER_Z_CHANNEL),
        "conflicts": conflicts,
        "conflict_count": len(conflicts),
        "evidence_refs": evidence,
        "consumed": {
            "storey_height_status": schedule.get("status"),
            "level_elevation_status": (level_resolution or {}).get("status"),
        },
    }
    return payload


def run_project_vertical_system(destination: str | Path) -> dict[str, Any]:
    root = Path(destination).expanduser().resolve()
    payload = collect_vertical_system(root)
    folder = root / "components" / "vertical_system"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "observations.json"
    path.write_text(_dump(payload), encoding="utf-8")
    consumed = consumed_presenter_fingerprint(root)
    for extractor_id in ("storey_height", "level_elevation", "title_block_ladder"):
        manifest = root / "components" / extractor_id / "manifest.json"
        digest = _manifest_fingerprint(manifest)
        if digest:
            consumed[extractor_id] = digest
    write_artifact_manifest(
        folder / "manifest.json",
        extractor_id="vertical_system",
        schema_ids=[SCHEMA_ID, STOREY_SCHEMA, SHEET_SCHEMA, MARK_SCHEMA],
        artifact_path=path,
        consumed=consumed,
        extra={"id": "vertical_system", "status": "resolved"},
        role="truth",
    )
    return {
        "id": "vertical_system",
        "status": payload.get("status"),
        "storey_count": len(payload.get("storeys") or ()),
        "sheet_count": len(payload.get("sheet_storey_map") or ()),
        "elevation_mark_count": len(payload.get("elevation_marks") or ()),
        "conflict_count": payload.get("conflict_count"),
        "source": str(path),
    }


def _harvest_datum(
    presenter: PresenterView | None,
    revision: str,
    annotations_path: Path | None = None,
) -> dict[str, Any]:
    relative_zero = 0.0
    texts = _all_texts(presenter)
    texts.extend(_annotation_texts(annotations_path, revision))
    complete: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen_complete: set[str] = set()
    seen_incomplete: set[str] = set()
    seen_rejected: set[str] = set()
    for item in texts:
        raw = str((item.get("text") or {}).get("content") or "")
        compact = _normalise(raw)
        handle = str(item.get("handle") or "").upper()
        source = str(item.get("source_record_id") or "")
        if not re.fullmatch(r"[0-9A-Fa-f]+", handle):
            continue
        if PIPE_CENTER_RE.search(raw) and "绝对高程为" not in compact:
            if handle not in seen_rejected:
                seen_rejected.add(handle)
                rejected.append(
                    {
                        "handle": handle,
                        "reason": "pipe_center_not_absolute_datum",
                        "source_record_id": source,
                    }
                )
            continue
        if any(token in compact for token in FORBIDDEN_DATUM_TOKENS):
            if handle not in seen_rejected:
                seen_rejected.add(handle)
                rejected.append(
                    {
                        "handle": handle,
                        "reason": "not_plus_minus_zero_clause",
                        "source_record_id": source,
                    }
                )
            continue
        match = DATUM_CLAUSE_RE.search(raw) or DATUM_CLAUSE_RE.search(compact)
        if match is not None:
            if handle in seen_complete:
                continue
            seen_complete.add(handle)
            value = _to_float(match.group(1))
            complete.append(
                {
                    "handle": handle,
                    "value": value,
                    "source_record_id": source,
                    "occurrence_id": item.get("occurrence_id"),
                    "drawing_number": item.get("drawing_number"),
                    "text": raw,
                }
            )
            continue
        if INCOMPLETE_DATUM_RE.search(compact) or INCOMPLETE_DATUM_RE.search(raw):
            if handle in seen_incomplete:
                continue
            seen_incomplete.add(handle)
            incomplete.append(
                {
                    "handle": handle,
                    "source_record_id": source,
                    "occurrence_id": item.get("occurrence_id"),
                    "drawing_number": item.get("drawing_number"),
                    "text": raw,
                }
            )
    if complete:
        chosen = complete[0]
        absolute = chosen.get("value")
        evidence = [
            str(item.get("source_record_id") or "")
            for item in complete
            if item.get("source_record_id")
        ]
        return {
            "relative_zero": relative_zero,
            "absolute_of_zero_m": absolute,
            "status": "resolved",
            "formula": f"Z_abs = Z_rel + {absolute}",
            "basis": "notes_plus_minus_zero_clause",
            "evidence_refs": evidence,
            "handles": [item.get("handle") for item in complete],
            "rejected": rejected,
        }
    evidence = [
        str(item.get("source_record_id") or "")
        for item in incomplete
        if item.get("source_record_id")
    ]
    return {
        "relative_zero": relative_zero,
        "absolute_of_zero_m": None,
        "status": "unresolved",
        "formula": None,
        "basis": "incomplete_absolute_clause" if incomplete else "missing",
        "evidence_refs": evidence,
        "handles": [item.get("handle") for item in incomplete],
        "rejected": rejected,
    }


def _assemble_storeys(
    schedule: Mapping[str, Any],
    datum: Mapping[str, Any],
    revision: str,
) -> list[dict[str, Any]]:
    notes_by_label = {
        str(item.get("label") or ""): item
        for item in ((schedule.get("notes") or {}).get("heights") or ())
    }
    derived_by_label = {
        str(item.get("level_name") or ""): item
        for item in schedule.get("derived_elevations") or ()
    }
    rows = list(schedule.get("rows") or ())
    labels: list[str] = []
    for row in rows:
        label = _canonical_label(str(row.get("storey_label") or ""))
        if label and label not in labels:
            labels.append(label)
    for name in schedule.get("named_storeys") or ():
        label = _canonical_label(str(name))
        if label and label not in labels:
            labels.append(label)
    storeys: list[dict[str, Any]] = []
    absolute = _to_float(datum.get("absolute_of_zero_m"))
    for label in labels:
        row = next(
            (
                item
                for item in rows
                if _canonical_label(str(item.get("storey_label") or "")) == label
            ),
            {},
        )
        derived = derived_by_label.get(label) or {}
        note = notes_by_label.get(label) or {}
        height_struct = _height_if_semantics(row, "structural")
        height_arch = _height_if_semantics(row, "architectural")
        if height_arch is None:
            height_arch = _to_float(note.get("height_m"))
        z_struct = _to_float(row.get("floor_elevation_m"))
        if z_struct is None and str(derived.get("elevation_semantics") or "").startswith(
            "structural"
        ):
            z_struct = _to_float(derived.get("elevation_m"))
        z_arch = None
        if str(derived.get("elevation_semantics") or "").startswith("architectural"):
            z_arch = _to_float(derived.get("elevation_m"))
        height = height_struct if height_struct is not None else height_arch
        floor = z_struct if z_struct is not None else z_arch
        top = None
        if floor is not None and height is not None:
            top = round(floor + height, 6)
        # Floor without height stays incomplete. Do not collapse to zero height.
        storey_id = _storey_id(label)
        evidence = _merge_refs(
            [
                row.get("evidence_refs") or (),
                derived.get("evidence_refs") or (),
                note.get("evidence_refs") or (),
            ]
        )
        source = next(
            (item for item in evidence if str(item).startswith("source-record:")),
            f"source-record:libredwg:{revision}:{_token_handle(storey_id)}",
        )
        storeys.append(
            {
                "schema_id": STOREY_SCHEMA,
                "schema_version": SCHEMA_VERSION,
                "source_record_id": source,
                "occurrence_id": f"occurrence:storey/{storey_id}",
                "storey_id": storey_id,
                "ordinal": _ordinal(label),
                "label": label,
                "height_structural_m": height_struct,
                "height_architectural_m": height_arch,
                "z_struct_floor": z_struct,
                "z_arch_ffl": z_arch,
                "z_abs_struct": _abs(z_struct, absolute),
                "z_abs_arch": _abs(z_arch, absolute),
                "z_range": [floor, top],
                "origin": row.get("origin") or derived.get("origin"),
                "evidence_refs": evidence,
            }
        )
    storeys.sort(key=lambda item: (item.get("ordinal") is None, item.get("ordinal") or 0))
    return storeys


def _assemble_sheet_map(
    sheets: Sequence[Mapping[str, Any]],
    schedule: Mapping[str, Any],
    storeys: Sequence[Mapping[str, Any]],
    revision: str,
) -> list[dict[str, Any]]:
    by_id = {str(item.get("storey_id")): item for item in storeys}
    by_label = {str(item.get("label")): item for item in storeys}
    ladder = schedule.get("column_ladder") or {}
    ladder_segments = list(ladder.get("segments") or ())
    plan_datums = {
        str(item.get("drawing_number") or ""): item
        for item in schedule.get("architectural_plan_datums") or ()
    }
    sheet_ranges = {
        str(item.get("drawing_number") or ""): item
        for item in schedule.get("sheet_ranges") or ()
    }
    rows: list[dict[str, Any]] = []
    for sheet in sheets:
        drawing = str(sheet.get("drawing_number") or "").upper()
        title = str(sheet.get("title") or "")
        if not drawing:
            continue
        storey_ids: list[str] = []
        basis = "title_token"
        z_range = None
        evidence = _sheet_evidence(sheet, revision)
        ladder_hit = next(
            (
                item
                for item in ladder_segments
                if str(item.get("drawing_number") or "").upper() == drawing
            ),
            None,
        )
        if ladder_hit is not None:
            low = _to_float(ladder_hit.get("low"))
            high = _to_float(ladder_hit.get("high"))
            if low is not None and high is not None:
                z_range = [low, high]
            storey_ids = [str(item.get("storey_id")) for item in storeys if item.get("storey_id")]
            basis = "column_ladder"
            evidence = _merge_refs([evidence, ladder_hit.get("evidence_refs") or ()])
        else:
            token = _title_storey_label(title)
            if token:
                storey = by_label.get(token) or by_id.get(_storey_id(token))
                if storey is None and token in {"屋顶", "屋面"}:
                    storey = by_label.get("屋面") or by_label.get("屋顶") or by_id.get("storey:roof")
                if storey is not None:
                    storey_ids = [str(storey.get("storey_id"))]
                elif token in {"屋顶", "屋面"}:
                    storey_ids = ["storey:roof"]
            plan = plan_datums.get(drawing)
            if plan is not None:
                basis = "plan_datum"
                evidence = _merge_refs([evidence, plan.get("evidence_refs") or ()])
            ranged = sheet_ranges.get(drawing)
            if ranged is not None:
                basis = "h_annotation"
                evidence = _merge_refs([evidence, ranged.get("evidence_refs") or ()])
                name = _canonical_label(str(ranged.get("storey_name") or ""))
                if name:
                    storey = by_label.get(name) or by_id.get(_storey_id(name))
                    if storey is not None:
                        storey_ids = [str(storey.get("storey_id"))]
        source = next(
            (item for item in evidence if str(item).startswith("source-record:libredwg:")),
            f"source-record:libredwg:{revision}:{_token_handle(drawing)}",
        )
        rows.append(
            {
                "schema_id": SHEET_SCHEMA,
                "schema_version": SCHEMA_VERSION,
                "source_record_id": source,
                "occurrence_id": f"occurrence:sheet/{drawing}",
                "drawing_number": drawing,
                "title": title,
                "storey_ids": storey_ids,
                "basis": basis,
                "z_range": z_range,
                "evidence_refs": evidence,
            }
        )
    rows.sort(key=lambda item: str(item.get("drawing_number") or ""))
    return rows


def _ensure_mapped_storeys(
    storeys: Sequence[Mapping[str, Any]],
    sheet_map: Sequence[Mapping[str, Any]],
    sheets: Sequence[Mapping[str, Any]],
    revision: str,
) -> list[dict[str, Any]]:
    rows = [dict(item) for item in storeys]
    have = {str(item.get("storey_id") or "") for item in rows}
    needed = {
        str(sid)
        for link in sheet_map
        for sid in link.get("storey_ids") or ()
        if sid
    }
    if "storey:roof" in needed and "storey:roof" not in have:
        title = next(
            (
                str(item.get("title") or "")
                for item in sheets
                if "屋顶" in str(item.get("title") or "")
            ),
            "",
        )
        label = "屋顶" if "屋顶" in title else "屋面"
        evidence = _sheet_evidence(
            next((item for item in sheets if label in str(item.get("title") or "")), {}),
            revision,
        )
        rows.append(_roof_storey(revision, label, evidence))
        rows.sort(key=lambda item: (item.get("ordinal") is None, item.get("ordinal") or 0))
    return rows


def _assemble_elevation_marks(
    presenter: PresenterView | None,
    revision: str,
) -> list[dict[str, Any]]:
    if presenter is None:
        return []
    marks: list[dict[str, Any]] = []
    for drawing in _presenter_drawings(presenter):
        try:
            sheet = presenter.sheet(drawing)
        except (OSError, FileNotFoundError, json.JSONDecodeError, ValueError, KeyError):
            continue
        triangles = _solid_triangles(sheet)
        paths = _path_lines(sheet)
        axis_segments = _axis_segments(sheet)
        for text in sheet.texts():
            content = str((text.get("text") or {}).get("content") or "").strip()
            match = ELEV_MARK_RE.match(_normalise(content)) or ELEV_MARK_RE.match(content)
            if match is None:
                continue
            if PIPE_CENTER_RE.search(content):
                continue
            value = _to_float(match.group(1))
            insertion = (text.get("text") or {}).get("insertion")
            point = _as_point(insertion) or _bbox_center(text.get("bbox"))
            triangle = _triangle_for_point(triangles, point)
            host_binding = "deferred"
            host_ref = None
            object_end = _object_end_for_text(paths, text, point)
            if object_end is not None and _hits_axis(object_end, axis_segments):
                object_end = None
            evidence = [str(text.get("source_record_id") or "")]
            if triangle and triangle.get("source_record_id"):
                evidence.append(str(triangle["source_record_id"]))
            handle = str(text.get("handle") or "")
            marks.append(
                {
                    "schema_id": MARK_SCHEMA,
                    "schema_version": SCHEMA_VERSION,
                    "source_record_id": str(text.get("source_record_id") or "")
                    or f"source-record:libredwg:{revision}:{handle}",
                    "occurrence_id": str(text.get("occurrence_id") or f"occurrence:{handle}"),
                    "handle": handle,
                    "drawing_number": drawing,
                    "value_m": value,
                    "semantics": "relative_zero" if value == 0.0 else "relative_elevation",
                    "host_ref": host_ref,
                    "host_binding": host_binding,
                    "object_end": list(object_end) if object_end else None,
                    "triangle": triangle,
                    "evidence_refs": [item for item in evidence if item],
                    "recognition_basis": {
                        "host_binding": "deferred",
                        "reason": "object_end_required_no_unique_non_axis_host",
                    },
                }
            )
    marks.sort(key=lambda item: (str(item.get("drawing_number") or ""), str(item.get("handle") or "")))
    return marks


def _solid_triangles(sheet: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for record in sheet.by_dxf("SOLID"):
        points: list[list[float]] = []
        for op in record.get("draw_ops") or ():
            if op.get("op") != "fill":
                continue
            for item in op.get("points") or ():
                point = _as_point(item)
                if point is None:
                    continue
                if not points or math.hypot(point[0] - points[-1][0], point[1] - points[-1][1]) > 1e-6:
                    points.append([point[0], point[1]])
        uniq: list[list[float]] = []
        for point in points:
            if not any(
                math.hypot(point[0] - other[0], point[1] - other[1]) < 1e-4 for other in uniq
            ):
                uniq.append(point)
        if len(uniq) != 3:
            continue
        cx = sum(item[0] for item in uniq) / 3.0
        cy = sum(item[1] for item in uniq) / 3.0
        found.append(
            {
                "handle": record.get("handle"),
                "source_record_id": record.get("source_record_id"),
                "points": uniq,
                "centroid": [cx, cy],
            }
        )
    return found


def _triangle_for_point(
    triangles: Sequence[Mapping[str, Any]],
    point: tuple[float, float] | None,
) -> dict[str, Any] | None:
    if point is None:
        return None
    hits: list[tuple[float, Mapping[str, Any]]] = []
    for item in triangles:
        centroid = item.get("centroid") or ()
        if len(centroid) < 2:
            continue
        dist = math.hypot(point[0] - float(centroid[0]), point[1] - float(centroid[1]))
        span = 0.0
        for vertex in item.get("points") or ():
            span = max(
                span,
                math.hypot(float(vertex[0]) - float(centroid[0]), float(vertex[1]) - float(centroid[1])),
            )
        limit = max(span * 2.5, 200.0)
        if dist <= limit:
            hits.append((dist, item))
    if len(hits) != 1:
        return None
    _, item = hits[0]
    return {
        "handle": item.get("handle"),
        "source_record_id": item.get("source_record_id"),
        "centroid": item.get("centroid"),
    }


def _path_lines(sheet: Any) -> list[ViewLine]:
    found: list[ViewLine] = []
    for record in list(sheet.paths()) + list(sheet.polylines()):
        geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
        start = end = None
        if geometry.get("type") == "Segment":
            start = _as_point(geometry.get("start"))
            end = _as_point(geometry.get("end"))
        elif geometry.get("type") == "Polyline":
            points = [pt for pt in (_as_point(item) for item in geometry.get("points") or ()) if pt]
            if len(points) >= 2:
                start, end = points[0], points[-1]
        if start is None or end is None:
            continue
        found.append(
            ViewLine(
                handle=str(record.get("handle") or ""),
                layer_leaf=str(record.get("layer_leaf") or ""),
                start=start,
                end=end,
                source_record_id=str(record.get("source_record_id") or ""),
                occurrence_id=str(record.get("occurrence_id") or ""),
                cad_object_ref=record.get("cad_object_ref"),
            )
        )
    return found


def _axis_segments(sheet: Any) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    found: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for record in sheet.paths():
        ltype = record.get("linetype_resolved") if isinstance(record.get("linetype_resolved"), Mapping) else {}
        if str(ltype.get("line_kind") or "") != "center":
            continue
        geometry = record.get("geometry") if isinstance(record.get("geometry"), Mapping) else {}
        start = _as_point(geometry.get("start"))
        end = _as_point(geometry.get("end"))
        if start and end:
            found.append((start, end))
    return found


def _object_end_for_text(
    paths: Sequence[ViewLine],
    text: Mapping[str, Any],
    point: tuple[float, float] | None,
) -> tuple[float, float] | None:
    height = (text.get("text") or {}).get("height") if isinstance(text.get("text"), Mapping) else None
    try:
        pad = max(float(height or 0.0) * 2.0, 80.0)
    except (TypeError, ValueError):
        pad = 80.0
    if point is None:
        return None
    box = (point[0] - pad, point[1] - pad, point[0] + pad, point[1] + pad)
    hits: list[ViewLine] = []
    for path in paths:
        if leader_text_distance(path, box) <= pad:
            hits.append(path)
    if len(hits) != 1:
        return None
    return leader_object_anchor(hits[0], box)


def _hits_axis(
    point: tuple[float, float],
    axes: Sequence[tuple[tuple[float, float], tuple[float, float]]],
    *,
    tol: float = 50.0,
) -> bool:
    for start, end in axes:
        if _point_to_segment(point, start, end) <= tol:
            return True
    return False


def _point_to_segment(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = dx * dx + dy * dy
    if length <= 1e-12:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    t = max(0.0, min(1.0, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length))
    return math.hypot(point[0] - (start[0] + t * dx), point[1] - (start[1] + t * dy))


def _title_storey_label(title: str) -> str | None:
    compact = _normalise(title)
    if compact.count("平面图") > 1:
        return None
    matches = [STOREY_TOKEN_RE.search(compact)]
    found = [item.group(1) for item in matches if item]
    if len(found) != 1:
        tokens = STOREY_TOKEN_RE.findall(compact)
        if len(set(_canonical_label(item) for item in tokens)) != 1:
            return None
        found = tokens[:1]
    if not found:
        return None
    return _canonical_label(found[0])


def _canonical_label(value: str) -> str:
    compact = _normalise(value).removeprefix("地上")
    if compact in {"屋面", "屋顶"}:
        return "屋面" if compact == "屋面" else "屋顶"
    match = re.fullmatch(r"(地下)?([一二三四五六七八九十\d]+)层", compact)
    if match is None:
        return compact
    number = _chinese_int(match.group(2))
    if number is None:
        return compact
    prefix = "地下" if match.group(1) else ""
    return f"{prefix}{_chinese_from_int(number)}层"


def _storey_id(label: str) -> str:
    compact = _canonical_label(label)
    if compact in {"屋面", "屋顶"}:
        return "storey:roof"
    match = re.fullmatch(r"(地下)?([一二三四五六七八九十\d]+)层", compact)
    if match is None:
        return f"storey:{compact}"
    number = _chinese_int(match.group(2)) or compact
    if match.group(1):
        return f"storey:basement-{number}"
    return f"storey:{number}"


def _ordinal(label: str) -> int | None:
    compact = _canonical_label(label)
    if compact in {"屋面", "屋顶"}:
        return 90
    match = re.fullmatch(r"(地下)?([一二三四五六七八九十\d]+)层", compact)
    if match is None:
        return None
    number = _chinese_int(match.group(2))
    if number is None:
        return None
    return -number if match.group(1) else number


def _roof_storey(revision: str, label: str, evidence: Sequence[str]) -> dict[str, Any]:
    source = next(
        (item for item in evidence if str(item).startswith("source-record:")),
        f"source-record:libredwg:{revision}:{_token_handle('roof')}",
    )
    return {
        "schema_id": STOREY_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "source_record_id": source,
        "occurrence_id": "occurrence:storey/storey:roof",
        "storey_id": "storey:roof",
        "ordinal": 90,
        "label": label,
        "height_structural_m": None,
        "height_architectural_m": None,
        "z_struct_floor": None,
        "z_arch_ffl": None,
        "z_abs_struct": None,
        "z_abs_arch": None,
        "z_range": [None, None],
        "origin": "title_token",
        "evidence_refs": list(evidence),
    }


def _height_if_semantics(row: Mapping[str, Any], kind: str) -> float | None:
    semantics = str(row.get("height_semantics") or "")
    value = _to_float(row.get("storey_height_m"))
    if value is None:
        return None
    if kind == "structural" and "structural" in semantics:
        return value
    if kind == "architectural" and "architectural" in semantics:
        return value
    return None


def _abs(value: float | None, datum: float | None) -> float | None:
    if value is None or datum is None:
        return None
    return round(value + datum, 6)


def _annotation_texts(path: Path | None, revision: str) -> list[dict[str, Any]]:
    if path is None or not path.is_file():
        return []
    found: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        record = json.loads(text)
        content = str(record.get("text") or "")
        if "绝对高程" not in content and "H+" not in content and "H＋" not in content:
            continue
        handle = ""
        source = ""
        for ref in record.get("source_refs") or ():
            token = str(ref)
            if token.startswith("source-record:libredwg:"):
                source = token
                handle = token.rsplit(":", 1)[-1]
                break
        if not source:
            handle = raw_handle_key(record.get("handle")) or handle
            if handle:
                source = f"source-record:libredwg:{revision}:{handle}"
        found.append(
            {
                "handle": handle,
                "source_record_id": source,
                "occurrence_id": f"occurrence:{handle}" if handle else "occurrence:datum",
                "text": {"content": content},
                "drawing_number": record.get("drawing_number"),
            }
        )
    return found


def _all_texts(presenter: PresenterView | None) -> list[dict[str, Any]]:
    if presenter is None:
        return []
    found: list[dict[str, Any]] = []
    for drawing in _presenter_drawings(presenter):
        try:
            sheet = presenter.sheet(drawing)
        except (OSError, FileNotFoundError, json.JSONDecodeError, ValueError, KeyError):
            continue
        for item in sheet.texts():
            row = dict(item.as_dict()) if hasattr(item, "as_dict") else dict(item)
            row["drawing_number"] = drawing
            found.append(row)
    return found


def _presenter_drawings(presenter: PresenterView) -> tuple[str, ...]:
    sheets = presenter.root / "sheets"
    if not sheets.is_dir():
        return ()
    return tuple(sorted(path.name for path in sheets.iterdir() if path.is_dir()))


def _open_presenter(root: Path) -> PresenterView | None:
    try:
        return PresenterView.open(root)
    except (OSError, FileNotFoundError, json.JSONDecodeError, ValueError):
        return None


def _load_sheets(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        record = json.loads(text)
        if record.get("object_type") != "Sheet":
            continue
        rows.append(record)
    return rows


def _sheet_evidence(sheet: Mapping[str, Any], revision: str) -> list[str]:
    refs = []
    for key in ("source_record_id", "sheet_id"):
        value = str(sheet.get(key) or "")
        if re.match(r"^source-record:libredwg:[0-9a-f]+:[0-9A-Fa-f]+$", value):
            refs.append(value)
    handle = raw_handle_key(sheet.get("handle"))
    if handle:
        refs.append(f"source-record:libredwg:{revision}:{handle}")
    drawing = str(sheet.get("drawing_number") or "SHEET").upper()
    if not refs:
        refs.append(f"source-record:libredwg:{revision}:{_token_handle(drawing)}")
    return refs


def _revision_key(root: Path, schedule: Mapping[str, Any]) -> str:
    presenter = root / "presenter-view" / "manifest.json"
    if presenter.is_file():
        payload = json.loads(presenter.read_text(encoding="utf-8"))
        rev = str(payload.get("revision_key") or "")
        if re.fullmatch(r"[0-9a-f]+", rev):
            return rev
    for ref in (schedule.get("notes") or {}).get("evidence_refs") or ():
        match = re.match(r"source-record:libredwg:([0-9a-f]+):", str(ref))
        if match:
            return match.group(1)
    return "unknown"


def _manifest_fingerprint(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    return str(payload.get("artifact_fingerprint") or "")


def _load_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, dict) else None


def _dump(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _merge_refs(groups: Sequence[Sequence[Any]]) -> list[str]:
    found: list[str] = []
    for group in groups:
        for item in group:
            text = str(item or "")
            if text and text not in found:
                found.append(text)
    return found


def _normalise(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", "", text).strip()


def _to_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace("−", "-"))
    except (TypeError, ValueError):
        return None


def _token_handle(token: str) -> str:
    return hashlib.sha1(str(token).encode("utf-8")).hexdigest()[:8].upper()


def _chinese_int(value: str) -> int | None:
    if value.isdigit():
        return int(value)
    if value in CHINESE_INT:
        return CHINESE_INT[value]
    return None


def _chinese_from_int(value: int) -> str:
    inverse = {number: token for token, number in CHINESE_INT.items()}
    return inverse.get(value, str(value))


def _as_point(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    try:
        return (float(value[0]), float(value[1]))
    except (TypeError, ValueError):
        return None


def _bbox_center(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 4:
        return None
    try:
        return ((float(value[0]) + float(value[2])) / 2.0, (float(value[1]) + float(value[3])) / 2.0)
    except (TypeError, ValueError):
        return None


MANIFEST = {
    "id": "vertical_system",
    "title": "竖向体系提取器",
    "discipline": "common",
    "grammar_layer": "discipline_notation",
    "depends_on": (
        "storey_height",
        "level_elevation",
        "title_block_extractor",
        "presenter_view",
    ),
    "consumes": (
        "storey_height",
        "level_elevation",
        "title_block_ladder",
        "presenter_view",
    ),
    "emits": ("vertical_system",),
    "code_paths": ("cdm_ir/extractors/common/vertical_system.py",),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "run_project_vertical_system",
    "description": "楼层表+绝对高程+页→层+标高符号；旧件降为内部收割。",
}
