"""把每页 view lines 按落点分到图面区，并初判 line_kind。

桶是整理不是身份：图层名/颜色不作硬门槛，也不做梁墙配对或板边回填。
线在世界坐标，分区 bbox 在图框归一纸面——只经 ``world_box_to_sheet`` 换算。
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.facts import CadFacts, load_cad_facts
from cdm_ir.core.io import read_jsonl, write_json, write_jsonl
from cdm_ir.core.revision import revision_key
from cdm_ir.documents.contexts import load_sheet_contexts
from cdm_ir.primitives.coords import world_box_to_sheet
from cdm_ir.primitives.leaders import ViewLine
from cdm_ir.primitives.line_kind import line_kind
from cdm_ir.primitives.view_collect import (
    collect_view_lines,
    fill_missing_occurrence_bboxes,
    source_record_id,
)
from cdm_ir.evidence.working_set import is_title_owner, skip_stroke_owner
from cdm_ir.spatial.plan_outlines import collect_plan_inserts, collect_plan_outlines

SCHEMA_VERSION = "0.1.0"
PACKAGE_KIND = "cdm-ir-line-buckets"
MATURITY = "experimental"

REGION_STRUCTURE = "结构信息区"
REGION_TEXT = "文字标注区"
REGION_TITLE = "图签区"
REGION_OUTSIDE = "区外"

_KIND_ALIASES = {
    "结构信息": REGION_STRUCTURE,
    "结构信息区": REGION_STRUCTURE,
    "主体": REGION_STRUCTURE,
    "详图": REGION_STRUCTURE,
    "文字标注": REGION_TEXT,
    "文字标注区": REGION_TEXT,
    "表格": REGION_TEXT,
    "说明": REGION_TEXT,
    "图签": REGION_TITLE,
    "图签区": REGION_TITLE,
    "title_block": REGION_TITLE,
}

# collect_view_lines 默认按引线尺度截断；分桶要收本页全部开口路径。
_BUCKET_MAX_EXTENT = 1.0e12
_BUCKET_MAX_POLYLINE_POINTS = 10_000


def accept_any_layer(_leaf: str) -> bool:
    """图层名不是门槛：所有层的线都入桶。"""

    return True


def as_box(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 4:
        return None
    try:
        return (float(value[0]), float(value[1]), float(value[2]), float(value[3]))
    except (TypeError, ValueError):
        return None


def as_paper(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) < 2:
        return None
    try:
        width, height = float(value[0]), float(value[1])
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return (width, height)


def frame_usable(frame: Sequence[float] | None) -> bool:
    box = as_box(frame)
    if box is None:
        return False
    return abs(box[2] - box[0]) > 1e-9 and abs(box[3] - box[1]) > 1e-9


def point_in_box(xy: Sequence[float], box: Sequence[float]) -> bool:
    return box[0] <= xy[0] <= box[2] and box[1] <= xy[1] <= box[3]


def box_area(box: Sequence[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def normalize_region_kind(kind: Any) -> str | None:
    return _KIND_ALIASES.get(str(kind or "").strip())


def world_point_to_sheet(
    xy: Sequence[float],
    frame: Sequence[float],
    paper: Sequence[float],
) -> tuple[float, float]:
    mapped = world_box_to_sheet((xy[0], xy[1], xy[0], xy[1]), frame, paper)
    return (mapped[0], mapped[1])


def _on_sheet_paper(sheet_xy: Sequence[float], paper: Sequence[float] | None) -> bool:
    """图框纸面内：热力小岛没包住的详图/表，仍是本页图面，不是区外。"""

    size = as_paper(paper)
    if size is None:
        return False
    width, height = size
    pad_x = max(width * 0.02, 2.0)
    pad_y = max(height * 0.02, 2.0)
    return (-pad_x) <= float(sheet_xy[0]) <= (width + pad_x) and (-pad_y) <= float(
        sheet_xy[1]
    ) <= (height + pad_y)


def assign_region_kind(
    sheet_xy: Sequence[float],
    regions: Sequence[Mapping[str, Any]],
    title_sheet: Sequence[float] | None = None,
    paper: Sequence[float] | None = None,
) -> str:
    """落点入区。图签优先；其余取面积最小的命中（更贴具体框）。

    热力小岛常常小于图框。框内没命中命名区的线仍是本页画法，
    升为结构信息区，不要判区外。
    """

    if title_sheet is not None and point_in_box(sheet_xy, title_sheet):
        return REGION_TITLE
    hits: list[tuple[float, str]] = []
    for region in regions:
        kind = normalize_region_kind(region.get("kind"))
        if kind not in {REGION_STRUCTURE, REGION_TEXT, REGION_TITLE}:
            continue
        box = as_box(region.get("bbox"))
        if box is None or not point_in_box(sheet_xy, box):
            continue
        area = float(region.get("area") or 0.0) or box_area(box)
        hits.append((area, kind))
    if hits:
        hits.sort(
            key=lambda item: (
                0 if item[1] == REGION_TITLE else 1,
                item[0],
                0 if item[1] == REGION_STRUCTURE else 1,
            )
        )
        return hits[0][1]
    if _on_sheet_paper(sheet_xy, paper):
        return REGION_STRUCTURE
    return REGION_OUTSIDE


def assign_world_point(
    world_xy: Sequence[float],
    *,
    frame: Sequence[float] | None,
    paper: Sequence[float] | None,
    regions: Sequence[Mapping[str, Any]] = (),
    title_world: Sequence[float] | None = None,
) -> str:
    """世界落点 → 区。图框退化时只认世界坐标下的图签框。"""

    title_box = as_box(title_world)
    if not frame_usable(frame) or as_paper(paper) is None:
        if title_box is not None and point_in_box(world_xy, title_box):
            return REGION_TITLE
        return REGION_OUTSIDE
    title_sheet = (
        world_box_to_sheet(title_box, frame, paper) if title_box is not None else None
    )
    return assign_region_kind(
        world_point_to_sheet(world_xy, frame, paper),
        regions,
        title_sheet,
        paper,
    )


def line_midpoint(line: ViewLine) -> tuple[float, float]:
    return (
        (float(line.start[0]) + float(line.end[0])) / 2.0,
        (float(line.start[1]) + float(line.end[1])) / 2.0,
    )


def collect_sheet_view_lines(
    context: Mapping[str, Any],
    *,
    revision: str,
    facts: CadFacts,
) -> list[ViewLine]:
    return collect_view_lines(
        context=context,
        revision_key=revision,
        objects=facts.objects,
        occurrences_by_object=facts.occurrences_by_object,
        geometries=facts.geometries,
        transforms=facts.transforms,
        layer_predicate=accept_any_layer,
        include_open_polylines=True,
        max_extent=_BUCKET_MAX_EXTENT,
        max_polyline_points=_BUCKET_MAX_POLYLINE_POINTS,
    )


def index_style_tables(
    objects: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Mapping[str, Any]], dict[str, Mapping[str, Any]]]:
    layers: dict[str, Mapping[str, Any]] = {}
    ltypes: dict[str, Mapping[str, Any]] = {}
    for item in objects:
        ref = str(item.get("source_id") or "")
        if not ref:
            continue
        if item.get("dxf") == "LAYER":
            layers[ref] = item
        elif item.get("dxf") == "LTYPE":
            ltypes[ref] = item
    return layers, ltypes


def classify_source_line_kind(
    source: Mapping[str, Any] | None,
    *,
    layer_leaf: str = "",
    layers: Mapping[str, Mapping[str, Any]] | None = None,
    ltypes: Mapping[str, Mapping[str, Any]] | None = None,
) -> str:
    """初判画法类。线型/图层字面只当 line_kind 的编码，不当构件身份。"""

    source = source or {}
    layers = layers or {}
    ltypes = ltypes or {}
    layer = layers.get(str(source.get("layer_ref") or ""), {})
    ltype = ltypes.get(
        str(source.get("linetype_ref") or layer.get("linetype_ref") or ""),
        {},
    )
    attrs = ltype.get("attributes") if isinstance(ltype.get("attributes"), Mapping) else {}
    return line_kind(
        str(source.get("linetype") or source.get("linetype_name") or ""),
        str(ltype.get("name") or ""),
        str(attrs.get("description") or ""),
        layer_leaf,
        str(source.get("layer_name") or ""),
        str(layer.get("name") or ""),
    )


def sheet_frame_and_paper(
    region_record: Mapping[str, Any] | None,
    context: Mapping[str, Any],
) -> tuple[Sequence[float] | None, Sequence[float] | None]:
    record = region_record or {}
    frame = as_box(record.get("frame_bbox")) or as_box(context.get("bbox"))
    paper = as_paper(record.get("paper_mm"))
    if paper is None:
        spec = context.get("frame_spec") if isinstance(context.get("frame_spec"), Mapping) else {}
        paper = as_paper((spec.get("width"), spec.get("height"))) if spec else None
    return frame, paper


def bucket_view_line(
    line: ViewLine,
    *,
    drawing_number: str,
    frame: Sequence[float] | None,
    paper: Sequence[float] | None,
    regions: Sequence[Mapping[str, Any]] = (),
    title_world: Sequence[float] | None = None,
    source: Mapping[str, Any] | None = None,
    layers: Mapping[str, Mapping[str, Any]] | None = None,
    ltypes: Mapping[str, Mapping[str, Any]] | None = None,
    owner_block: str = "",
) -> dict[str, Any]:
    if _skip_stroke_owner(owner_block):
        region_kind = REGION_TITLE
    else:
        region_kind = assign_world_point(
            line_midpoint(line),
            frame=frame,
            paper=paper,
            regions=regions,
            title_world=title_world,
        )
    record: dict[str, Any] = {
        "handle": line.handle,
        "drawing_number": drawing_number,
        "region_kind": region_kind,
        "line_kind": classify_source_line_kind(
            source,
            layer_leaf=line.layer_leaf,
            layers=layers,
            ltypes=ltypes,
        ),
        "evidence_refs": [line.source_record_id],
        "source_record_id": line.source_record_id,
    }
    if line.occurrence_id:
        record["occurrence_id"] = line.occurrence_id
    if owner_block:
        record["owner_block"] = owner_block
    return record


STROKE_REGIONS = frozenset({REGION_STRUCTURE, REGION_TEXT})
STROKE_KIND = {
    REGION_STRUCTURE: "plan_stroke",
    REGION_TEXT: "annotation_stroke",
}


def _skip_stroke_owner(owner: str) -> bool:
    """图签 / 字模 / 尺寸显示块不是图面画法。页上 *U 仍是图面线。"""

    return skip_stroke_owner(owner)


def plan_stroke_observations(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """结构信息区 / 文字标注区的线升为画法观察。线种是国标图面语法，不是构件身份。"""

    return region_stroke_observations(records, STROKE_REGIONS)


def region_stroke_observations(
    records: Sequence[Mapping[str, Any]],
    regions: Sequence[str] | frozenset[str],
) -> list[dict[str, Any]]:
    allowed = frozenset(regions)
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for item in records:
        if _skip_stroke_owner(str(item.get("owner_block") or "")):
            continue
        region = str(item.get("region_kind") or "")
        if region not in allowed:
            continue
        handle = str(item.get("handle") or "").upper()
        if not handle or handle in seen:
            continue
        refs = [ref for ref in (item.get("evidence_refs") or ()) if ref]
        source_id = str(item.get("source_record_id") or "")
        if source_id and source_id not in refs:
            refs.append(source_id)
        if not refs:
            continue
        seen.add(handle)
        rows.append(
            {
                "kind": STROKE_KIND.get(region, "region_stroke"),
                "region_kind": region,
                "line_kind": item.get("line_kind"),
                "handle": handle,
                "drawing_number": item.get("drawing_number"),
                "source_record_id": source_id or refs[0],
                "evidence_refs": refs,
                "recognition_basis": {
                    "method": "sheet_region_line_kind",
                    "layer_as_hard_gate": False,
                    "member_identity": False,
                },
            }
        )
    return rows


def outside_region_hints(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """区外线：只写提示，字段名避开 handle，避免被 coverage 扫成 consumed。"""

    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for item in records:
        if item.get("region_kind") != REGION_OUTSIDE:
            continue
        handle = str(item.get("handle") or "").upper()
        if not handle or handle in seen:
            continue
        seen.add(handle)
        rows.append({"region_handle": handle, "region_kind": REGION_OUTSIDE})
    return rows


def hatch_observations(
    objects: Sequence[Mapping[str, Any]],
    *,
    revision: str,
    block_names: Mapping[str, str],
) -> list[dict[str, Any]]:
    """非 logo 填充：图面填色，不是构件身份。"""

    rows: list[dict[str, Any]] = []
    for item in objects:
        if str(item.get("dxf") or "") != "HATCH":
            continue
        owner = block_names.get(str(item.get("owner_ref") or ""), "")
        if is_title_owner(owner):
            continue
        handle = str(item.get("handle") or "")
        if not handle:
            continue
        ref = source_record_id(revision, handle)
        rows.append(
            {
                "kind": "plan_hatch",
                "handle": handle,
                "owner_block": owner,
                "source_record_id": ref,
                "evidence_refs": [ref],
                "recognition_basis": {
                    "method": "sheet_hatch",
                    "layer_as_hard_gate": False,
                    "member_identity": False,
                },
            }
        )
    return rows


def load_sheet_region_records(sheet_regions_dir: str | Path) -> dict[str, dict[str, Any]]:
    by_drawing: dict[str, dict[str, Any]] = {}
    for row in read_jsonl(Path(sheet_regions_dir) / "sheet-regions.jsonl"):
        drawing = str(row.get("drawing_number") or "")
        if drawing:
            by_drawing[drawing] = row
    return by_drawing


def load_title_world_boxes(documents_dir: str | Path) -> dict[str, list[float]]:
    boxes: dict[str, list[float]] = {}
    for row in read_jsonl(Path(documents_dir) / "documents.jsonl"):
        if (
            row.get("object_type") == "Region"
            and row.get("region_type") == "title_block"
            and row.get("sheet_ref")
        ):
            box = as_box(row.get("bbox"))
            if box is not None:
                boxes[str(row["sheet_ref"])] = list(box)
    return boxes


def run_project_line_buckets(
    *,
    documents_dir: str | Path,
    cad_ir_root: str | Path,
    sheet_regions_dir: str | Path,
    output_dir: str | Path,
    facts_root: str | Path | None = None,
) -> dict[str, Any]:
    documents_path = Path(documents_dir).expanduser().resolve()
    cad_ir_path = Path(cad_ir_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)

    revision = revision_key(facts_root, documents_path, cad_ir_path)
    facts = load_cad_facts(cad_ir_path)
    fill_missing_occurrence_bboxes(
        facts.occurrences,
        objects=facts.objects,
        geometries=facts.geometries,
        transforms=facts.transforms,
    )
    contexts = load_sheet_contexts(documents_path)
    region_by_drawing = load_sheet_region_records(sheet_regions_dir)
    title_by_sheet = load_title_world_boxes(documents_path)
    layers, ltypes = index_style_tables(facts.objects)
    objects_by_handle = {
        str(item.get("handle") or ""): item
        for item in facts.objects
        if item.get("handle")
    }
    block_names = {
        str(item.get("source_id") or ""): str(item.get("name") or "")
        for item in facts.objects
        if item.get("object_type") == "block" and item.get("source_id")
    }

    records: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for context in contexts:
        drawing = str(context.get("drawing_number") or "")
        region_record = region_by_drawing.get(drawing)
        frame, paper = sheet_frame_and_paper(region_record, context)
        title_world = title_by_sheet.get(str(context.get("sheet_id") or ""))
        if title_world is None and region_record is not None:
            title_world = title_by_sheet.get(str(region_record.get("sheet_id") or ""))
        regions = list((region_record or {}).get("regions") or [])
        for line in collect_sheet_view_lines(context, revision=revision, facts=facts):
            key = (drawing, line.handle, line.occurrence_id)
            if key in seen:
                continue
            seen.add(key)
            source = facts.objects_by_ref.get(str(line.cad_object_ref or ""))
            if source is None:
                source = objects_by_handle.get(line.handle)
            owner = ""
            if source is not None:
                owner = block_names.get(str(source.get("owner_ref") or ""), "")
            records.append(
                bucket_view_line(
                    line,
                    drawing_number=drawing,
                    frame=frame,
                    paper=paper,
                    regions=regions,
                    title_world=title_world,
                    source=source,
                    layers=layers,
                    ltypes=ltypes,
                    owner_block=owner,
                )
            )

    from cdm_ir.evidence.compat import (
        consumed_presenter_fingerprint,
        project_root_from_output_dir,
        stamp_page_contract,
        write_artifact_manifest,
    )

    stamped_records = [
        stamp_page_contract(
            row,
            drawing_number=str(row.get("drawing_number") or ""),
            revision_key=revision,
            members=(row,),
            schema_id="cdm.line_bucket_observation/1.0.0",
        )
        for row in records
    ]
    write_jsonl(destination / "line_buckets.jsonl", stamped_records)
    strokes = plan_stroke_observations(records)
    stroke_dir = (
        destination.parent / "plan_strokes"
        if destination.name == "line_buckets"
        else destination / "plan_strokes"
    )
    stroke_dir.mkdir(parents=True, exist_ok=True)
    write_jsonl(stroke_dir / "observations.jsonl", strokes)
    hatches = hatch_observations(
        facts.objects, revision=revision, block_names=block_names
    )
    write_jsonl(stroke_dir / "hatches.jsonl", hatches)
    outlines = collect_plan_outlines(contexts, revision=revision, facts=facts)
    write_jsonl(stroke_dir / "outlines.jsonl", outlines)
    inserts = collect_plan_inserts(contexts, revision=revision, facts=facts)
    write_jsonl(stroke_dir / "inserts.jsonl", inserts)
    outside_rows = [
        stamp_page_contract(
            {
                **row,
                "source_record_id": f"source-record:libredwg:{revision}:{row.get('region_handle')}",
                "occurrence_id": f"occurrence:outside/{row.get('region_handle')}",
            },
            drawing_number=str(row.get("drawing_number") or "OUTSIDE"),
            revision_key=revision,
            members=(row,),
            schema_id="cdm.line_bucket_observation/1.0.0",
        )
        for row in outside_region_hints(stamped_records)
    ]
    write_jsonl(destination / "outside_region.jsonl", outside_rows)
    write_json(
        stroke_dir / "manifest.json",
        {
            "schema_version": SCHEMA_VERSION,
            "package_kind": "cdm-ir-plan-strokes",
            "revision_key": revision,
            "stroke_count": len(strokes),
            "hatch_count": len(hatches),
            "outline_count": len(outlines),
            "insert_count": len(inserts),
            "region_kind": REGION_STRUCTURE,
        },
    )
    by_region = Counter(item["region_kind"] for item in records)
    by_line_kind = Counter(item["line_kind"] for item in records)
    summary = {
        "schema_version": SCHEMA_VERSION,
        "maturity": MATURITY,
        "package_kind": PACKAGE_KIND,
        "revision_key": revision,
        "sheet_count": len(contexts),
        "line_count": len(records),
        "by_region": {
            REGION_STRUCTURE: by_region.get(REGION_STRUCTURE, 0),
            REGION_TEXT: by_region.get(REGION_TEXT, 0),
            REGION_TITLE: by_region.get(REGION_TITLE, 0),
            REGION_OUTSIDE: by_region.get(REGION_OUTSIDE, 0),
        },
        "by_line_kind": dict(by_line_kind),
        "plan_stroke_count": len(strokes),
        "hatch_count": len(hatches),
        "outline_count": len(outlines),
        "insert_count": len(inserts),
        "in_default_pipeline": False,
    }
    project_root = project_root_from_output_dir(destination)
    consumed = consumed_presenter_fingerprint(project_root) if project_root else {}
    write_artifact_manifest(
        destination / "manifest.json",
        extractor_id="line_buckets",
        schema_ids=["cdm.line_bucket_observation/1.0.0"],
        artifact_path=destination / "line_buckets.jsonl",
        consumed=consumed,
        extra=summary,
    )
    return summary
