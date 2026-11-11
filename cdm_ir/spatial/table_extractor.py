"""表格提取器：证成格子表与附注栏后发布略大的矩形，供后续通道整块减去。

格子表 = 横竖格 + 短字。附注先证等长横格（竖格不够三列），再用
附注/说明头或条列长句确认；没有横格时，左齐的大块条列长句也可
成栏。都不是热力成团，不是就近文字。产物是本页图纸毫米矩形
（及世界坐标）。图名含 说明 / 清单 / 目录 的页不证格子表；其中
读图底座认作说明页的，按表格线读出文字表（``text_tables``：行列带、
有证据的表头、斜线不适用格），见 ``note_layout.text_table_payload``。
不解析层高 / 柱表语义，不替代 L2 ``tables.jsonl`` / ``reading.schedules``。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.io import component_write_escape, read_jsonl, write_json, write_jsonl
from cdm_ir.core.revision import revision_key
from cdm_ir.spatial.sheet_regions.axis_main import claim_axis_region, load_axis_by_drawing
from cdm_ir.spatial.sheet_regions.geometry import (
    content_box,
    intersection,
    rect_area,
    to_sheet,
)
from cdm_ir.spatial.exclusion import REGION_PAD_MM, claimed_boxes, pad_box
from cdm_ir.spatial.preview_geometry import (
    PreviewRect,
    PreviewShape,
    frame_and_paper,
    world_box,
)
from cdm_ir.spatial.table_lattice import (
    find_notes,
    find_tables,
    skip_table_lattice,
    tables_to_world,
)
from cdm_ir.spatial.axis_geometry import bbox as as_bbox

SCHEMA_VERSION = "1.0.0"
PACKAGE_KIND = "cdm-ir-table-extractor"


def load_table_observations(output_dir: str | Path) -> list[dict[str, Any]]:
    path = Path(output_dir).expanduser().resolve() / "observations.jsonl"
    if not path.is_file():
        return []
    return list(read_jsonl(path))


def load_table_world_boxes(output_dir: str | Path | None) -> dict[str, list[list[float]]]:
    """Padded world-mm exclusion rectangles, keyed by drawing number."""

    out: dict[str, list[list[float]]] = {}
    if output_dir is None:
        return out
    for row in load_table_observations(output_dir):
        drawing = str(row.get("drawing_number") or "")
        if not drawing or row.get("status") != "ok":
            continue
        boxes = claimed_boxes(row.get("tables") or [], key="bbox_world")
        if boxes:
            out[drawing] = boxes
    return out


def load_table_exclusion_boxes(output_dir: str | Path | None) -> dict[str, list[list[float]]]:
    """Padded sheet-mm exclusion rectangles, keyed by sheet_id."""

    out: dict[str, list[list[float]]] = {}
    if output_dir is None:
        return out
    for row in load_table_observations(output_dir):
        sheet_id = str(row.get("sheet_id") or "")
        if not sheet_id or row.get("status") != "ok":
            continue
        boxes = claimed_boxes(row.get("tables") or [], key="bbox")
        if boxes:
            out[sheet_id] = boxes
    return out


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """给效果展示器：每张表/附注栏一个世界坐标矩形。不交格内文字。"""

    frame, paper = frame_and_paper(observation, sheet)
    shapes: list[PreviewShape] = []
    for table in observation.get("tables") or ():
        if not isinstance(table, Mapping):
            continue
        box = as_bbox(table.get("bbox_world")) or world_box(table.get("bbox"), frame, paper)
        if box is None:
            continue
        kind = str(table.get("kind") or "")
        role = "notes" if kind == "notes" or "附注" in kind else "table"
        shapes.append(PreviewRect(bbox=box, role=role))
    return shapes


def load_sheet_tables(output_dir: str | Path | None) -> dict[str, list[dict[str, Any]]]:
    """Sheet-mm table records (padded ``bbox``) keyed by sheet_id."""

    out: dict[str, list[dict[str, Any]]] = {}
    if output_dir is None:
        return out
    for row in load_table_observations(output_dir):
        sheet_id = str(row.get("sheet_id") or "")
        if not sheet_id or row.get("status") != "ok":
            continue
        tables = [dict(table) for table in row.get("tables") or [] if table.get("bbox")]
        if tables:
            out[sheet_id] = tables
    return out


def _load_source_texts(source_records: Path) -> dict[str, str]:
    texts: dict[str, str] = {}
    if not source_records.is_file():
        return texts
    with source_records.open(encoding="utf-8") as handle:
        for line in handle:
            if "TextPayload" not in line and "MTextPayload" not in line:
                continue
            row = json.loads(line)
            payload = row.get("payload") or {}
            kind = payload.get("kind")
            if kind == "TextPayload":
                value = payload.get("value") or ""
            elif kind == "MTextPayload":
                value = payload.get("plain_text") or payload.get("contents") or ""
            else:
                continue
            value = str(value).strip()
            if value:
                texts[str(row.get("handle") or "")] = value
    texts.pop("", None)
    return texts


def _title_blocks(documents: Path) -> dict[str, list[float]]:
    titles: dict[str, list[float]] = {}
    docs_path = documents / "documents.jsonl"
    if not docs_path.is_file():
        return titles
    for row in read_jsonl(docs_path):
        if (
            str(row.get("object_type") or "") == "Region"
            and row.get("region_type") == "title_block"
            and row.get("sheet_ref")
            and row.get("bbox")
        ):
            titles[str(row["sheet_ref"])] = list(row["bbox"])
    return titles


def _axis_box(
    axis_observation: Mapping[str, Any] | None,
    frame: Sequence[float] | None,
    paper: Sequence[float],
    entities: Sequence[Mapping[str, Any]],
) -> list[float] | None:
    if not axis_observation or not frame:
        return None
    claim = claim_axis_region(
        axis_observation,
        frame,
        paper,
        entities=entities,
    )
    if claim.get("has_axes") and claim.get("envelope"):
        return list(claim["envelope"])
    return None


def _box_overlap(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) < 4 or len(right) < 4:
        return 0.0
    hit = intersection(left, right)
    if hit is None:
        return 0.0
    return rect_area(hit) / max(min(rect_area(left), rect_area(right)), 1e-6)


def extract_sheet_tables(
    package: Mapping[str, Any],
    *,
    source_texts: Mapping[str, str],
    axis_observation: Mapping[str, Any] | None = None,
    title_block: Sequence[float] | None = None,
) -> dict[str, Any]:
    """One sheet: skip by 图名, else prove lattices and 附注栏."""

    drawing = str(package.get("drawing_number") or "")
    sheet_id = str(package.get("sheet_id") or "")
    title = str(package.get("title") or "")
    paper = package.get("sheet_mm_size")
    frame = package.get("frame_bbox")
    base = {
        "schema_version": SCHEMA_VERSION,
        "drawing_number": drawing,
        "sheet_id": sheet_id,
        "title": title,
        "tables": [],
        "table_count": 0,
    }
    if skip_table_lattice(title):
        return {**base, "status": "skipped_title", "reason": "title_notes_or_schedule"}
    if not paper or not frame:
        return {**base, "status": "skipped_no_frame", "reason": "missing_paper_or_frame"}

    title_sheet = None
    if title_block:
        title_sheet = to_sheet(title_block, frame, paper)
    domain = content_box(float(paper[0]), float(paper[1]), title_sheet)
    axis_box = _axis_box(axis_observation, frame, paper, package.get("entities") or [])
    entities = package.get("entities") or []
    tables = find_tables(
        entities,
        source_texts,
        paper,
        axis_box=axis_box,
        title_sheet=title_sheet,
        content=domain,
    )
    notes = find_notes(
        entities,
        source_texts,
        paper,
        axis_box=axis_box,
        title_sheet=title_sheet,
        content=domain,
    )
    claimed = list(tables)
    for note in notes:
        if any(
            _box_overlap(note.get("bbox") or [], item.get("bbox") or []) >= 0.55
            for item in claimed
        ):
            continue
        claimed.append(note)
    paper_clip = [0.0, 0.0, float(paper[0]), float(paper[1])]
    records = []
    for table in claimed:
        tight = list(table.get("bbox") or [])
        if len(tight) < 4:
            continue
        region = pad_box(tight, REGION_PAD_MM, clip=paper_clip)
        item = dict(table)
        item["bbox_tight"] = [round(float(value), 1) for value in tight]
        item["bbox"] = region
        item["pad_mm"] = REGION_PAD_MM
        records.append(item)
    world = tables_to_world(records, frame, paper)
    for item, bbox_world in zip(records, world):
        item["bbox_world"] = bbox_world
    return {
        **base,
        "status": "ok",
        "axis_box": axis_box,
        "tables": records,
        "table_count": len(records),
    }


def notes_page_tables(row: Mapping[str, Any], port: Any) -> dict[str, Any]:
    """A sheet skipped by title: with its text tables when the reader base reads it as a notes page.

    ``tables`` stays empty (a notes page publishes no rectangle to subtract); the tables come as
    ``text_tables`` and the row turns ``ok``. Unchanged when ``port`` is None, the sheet is not a notes
    page, or no table is read on it.
    """

    if port is None:
        return dict(row)
    from cdm_ir.disciplines.structure.extractors.note_layout import note_sheet, text_table_payload

    note = note_sheet(port, str(row.get("drawing_number") or ""))
    if note is None or not note.notes_page or not note.tables:
        return dict(row)
    tables = text_table_payload(note)
    out = {key: value for key, value in row.items() if key != "reason"}
    out.update({
        "status": "ok",
        "lattice_skipped": row.get("reason"),
        "text_tables": tables,
        "text_table_count": len(tables),
    })
    return out


def _notes_port(destination: Path) -> Any:
    from cdm_ir.disciplines.structure.extractors.note_layout import project_sheet_port
    from cdm_ir.evidence.compat import project_root_from_output_dir

    root = project_root_from_output_dir(destination)
    return project_sheet_port(root) if root is not None else None


def run_project_table_extraction(
    *,
    documents_dir: str | Path,
    sheet_packages_dir: str | Path,
    source_facts_dir: str | Path,
    output_dir: str | Path,
    axis_extraction_dir: str | Path | None = None,
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    """Run the table extractor for every sheet and write a standalone package."""

    skip = component_write_escape(Path(output_dir).expanduser(), project_root)
    if skip is not None:
        return skip
    documents = Path(documents_dir).expanduser().resolve()
    packages_dir = Path(sheet_packages_dir).expanduser().resolve()
    source_dir = Path(source_facts_dir).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)

    key = revision_key(source_dir, documents, packages_dir)
    axes = load_axis_by_drawing(axis_extraction_dir)
    titles = _title_blocks(documents)
    source_texts = _load_source_texts(source_dir / "source_records.jsonl")
    notes_port = _notes_port(destination)

    observations: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for path in sorted(packages_dir.glob("sheet-package-*.json")):
        package = json.loads(path.read_text(encoding="utf-8"))
        drawing = str(package.get("drawing_number") or path.stem.split("-")[-1])
        sheet_id = str(package.get("sheet_id") or "")
        row = extract_sheet_tables(
            package,
            source_texts=source_texts,
            axis_observation=axes.get(drawing),
            title_block=titles.get(sheet_id),
        )
        if row.get("status") == "skipped_title":
            row = notes_page_tables(row, notes_port)
        if row.get("status") != "ok":
            skipped.append(
                {
                    "drawing_number": drawing,
                    "sheet_id": sheet_id,
                    "title": package.get("title"),
                    "reason": row.get("reason"),
                }
            )
        observations.append(row)

    compact = [
        {
            "drawing_number": item.get("drawing_number"),
            "sheet_id": item.get("sheet_id"),
            "status": item.get("status"),
            "table_count": item.get("table_count") or 0,
            **({"text_table_count": item["text_table_count"]} if "text_table_count" in item else {}),
        }
        for item in observations
    ]
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": PACKAGE_KIND,
        "revision_key": key,
        "summary": {
            "sheet_count": len(observations),
            "observation_count": sum(1 for item in observations if item.get("status") == "ok"),
            "skipped_count": len(skipped),
            "table_count": sum(item["table_count"] for item in compact),
            "text_table_count": sum(int(item.get("text_table_count") or 0) for item in observations),
        },
        "sheets": compact,
        "skipped": skipped,
    }
    from cdm_ir.evidence.compat import (
        consumed_presenter_fingerprint,
        project_root_from_output_dir,
        stamp_page_contract,
        write_artifact_manifest,
    )

    project_root = project_root_from_output_dir(destination)
    stamped = [
        stamp_page_contract(
            row,
            drawing_number=str(row.get("drawing_number") or ""),
            revision_key=key,
            members=list(row.get("tables") or ()) or (row,),
            schema_id="cdm.table_lattice/1.0.0",
        )
        for row in observations
    ]
    write_jsonl(destination / "observations.jsonl", stamped)
    consumed = consumed_presenter_fingerprint(project_root) if project_root else {}
    write_artifact_manifest(
        destination / "manifest.json",
        extractor_id="table_extractor",
        schema_ids=["cdm.table_lattice/1.0.0"],
        artifact_path=destination / "observations.jsonl",
        consumed=consumed,
        extra=manifest,
    )
    return manifest


__all__ = [
    "extract_sheet_tables",
    "notes_page_tables",
    "load_sheet_tables",
    "load_table_exclusion_boxes",
    "load_table_observations",
    "load_table_world_boxes",
    "preview_geometry",
    "run_project_table_extraction",
]
