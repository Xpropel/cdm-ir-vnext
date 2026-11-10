"""Build the L2 drawing directory, sheets, title blocks, and primary views."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from .models import (
    SCHEMA_VERSION,
    Annotation,
    DeclaredSheet,
    DocumentObject,
    DocumentRelation,
    DrawingReference,
    DrawingDirectory,
    DrawingSet,
    Region,
    Sheet,
    SheetContext,
    Table,
    TableCell,
    TitleBlock,
    TitleBlockTemplate,
    View,
)
from .channels import resolve_channels, resolve_view_channels, title_primary_for_view
from .content import build_sheet_contents, derive_sheet_layout
from .access import DocumentAccess
from .frames import (
    FORMAT_RE,
    extract_title_block_templates,
    extract_title_blocks,
    extract_title_blocks_from_text_labels,
    frame_spec_from_xrecords,
    link_xrecords_to_inserts,
    read_frame_title_block,
    run_frame_cascade,
    unique_records as _unique_records,
)
from .note_semantics import build_note_semantics
from .partition import first_existing_raw_libredwg
from .reconciliation import pair_directory_frames, reconcile_directory
from .semantics import build_document_semantics
from .title_block_ladder import SCALE_SOURCE_FALLBACK, resolve_sheet_scale
from cdm_ir.disciplines.registry import specs as _discipline_specs

#: 图纸目录「图别」栏的国标图别代号闭集（GB/T 50001 图别：建施/结施/电施/
#: 暖施/水施……）。单一出处是 disciplines.registry 的 drawing_prefix，
#: 禁止在这里手抄字符串。
DISCIPLINE_COLUMN_CODES = frozenset(
    spec.drawing_prefix for spec in _discipline_specs()
)


# 图号仅在目录"图号"列锚定窗口内识别，列锚定本身即防误报，
# 无需再按前缀字母（如 N）做黑名单排除。
SHEET_NUMBER_RE = re.compile(
    r"^(?:结施[-−–/]?\d{2,3}|[A-Z]{1,2}[-−–]?\d{2,3})$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SupplementalSheet(Sheet):
    """Sheet added by a non-primary frame strategy (B/C); carries frame_strategy."""

    frame_strategy: str = ""
    frame_confidence: float = 0.0


def build_document_graph(
    fact_root: Union[str, Path],
    output_dir: Union[str, Path],
    *,
    source_records_path: Optional[Union[str, Path]] = None,
    cad_ir_root: Optional[Union[str, Path]] = None,
    sheet_packages_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Compile L1 facts into the stable L2 document graph.

    ``fact_root`` may be either a typed-source-fact package or the original
    LibreDWG result package.  ``source_records_path`` lets a future adapter
    provide the same public SourceRecord stream explicitly.
    """

    fact_path = Path(fact_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    context = _load_context(fact_path, source_records_path, cad_ir_root)
    records = context["records"]
    by_handle = {record["handle"]: record for record in records if record["handle"]}

    # 共识 1.2：S0 不闭合不得硬崩——目录/图签缺失记为闸门 fail 原因，
    # 管线继续产出降级产物（后续阶段携带“地基不牢”标记运行）。
    degraded_reasons: List[str] = []
    directory_rows, directory_header = _extract_directory(records)
    if not directory_rows or directory_header is None:
        degraded_reasons.append("no_drawing_directory")
        directory_rows = []
        directory_header = None

    revision_token = _revision_token(context["artifact_revision_id"])
    drawing_set_id = f"drawing-set:{revision_token}"
    directory_id = (
        f"drawing-directory:{revision_token}:{directory_header['handle']}"
        if directory_header is not None
        else f"drawing-directory:{revision_token}:missing"
    )
    coordinate_frame = context["coordinate_frame_id"]
    occurrences = _load_occurrences(context["cad_ir_root"])
    occurrence_bboxes = _occurrence_bboxes(occurrences)

    template_groups = extract_title_block_templates(records)
    title_groups = extract_title_blocks(records, template_groups)
    if not title_groups:
        degraded_reasons.append("no_title_block_attrib_groups")
        title_groups = extract_title_blocks_from_text_labels(
            _records_at_occurrence_points(records, occurrences),
            occurrence_bboxes=occurrence_bboxes,
        )

    # 图签识别证据阶梯接入点（docs/discuss.md 7.4）：第一级属性块直读缺字段时
    # 降级到第二级跨页结构交集恢复，仅补空缺字段、不覆盖直读值、不改既有流程。
    ladder_summary: Optional[Dict[str, Any]] = None
    if sheet_packages_dir is not None:
        title_groups, ladder_summary = _apply_title_block_ladder(
            title_groups,
            sheet_packages_dir=sheet_packages_dir,
            texts_source=context["source_records_path"],
            directory_rows=directory_rows,
        )
    linked_xrecords = link_xrecords_to_inserts(records, set(title_groups))

    template_records = _unique_records(
        [
            record
            for group in template_groups
            for record in [
                *group["definition_records"],
                *group["mapping_evidence"],
            ]
        ]
    )
    template_refs = [_source_ref(record) for record in template_records]
    template_tags = sorted(
        {
            str(record.get("tag") or "")
            for group in template_groups
            for record in group["definition_records"]
            if record.get("tag")
        }
        or {
            str(record.get("tag") or "")
            for group in title_groups.values()
            for record in group["attributes"]
            if record.get("tag")
        }
    )
    template_signature = "|".join(template_tags) or "semantic-title-fields"
    template_token = hashlib.sha1(template_signature.encode("utf-8")).hexdigest()[:12]
    template_id = f"title-block-template:{revision_token}:{template_token}"
    template_name = next(
        (
            str(record["owner_name"])
            for group in template_groups
            for record in group["definition_records"]
            if record.get("owner_name") and not str(record["owner_name"]).startswith("*")
        ),
        "title-block",
    )
    template = TitleBlockTemplate(
        title_block_template_id=template_id,
        name=template_name,
        attribute_tags=template_tags,
        definition_owner_refs=sorted(
            {str(group["owner_handle"]) for group in template_groups}
        ),
        source_refs=template_refs,
    )

    declared_objects: List[DeclaredSheet] = []
    for row in directory_rows:
        declared = DeclaredSheet(
            declared_sheet_id=f"declared-sheet:{revision_token}:{row['number_record']['handle']}",
            drawing_directory_ref=directory_id,
            sequence=row["sequence"],
            drawing_number=row["drawing_number"],
            title=row["title"],
            discipline=row["discipline"],
            declared_format=row["declared_format"],
            source_refs=[_source_ref(record) for record in row["evidence"]],
        )
        declared_objects.append(declared)

    title_blocks: List[TitleBlock] = []
    sheets: List[Sheet] = []
    views: List[View] = []
    layouts: Dict[str, Dict[str, Any]] = {}
    group_order = {row["drawing_number"]: row["sequence"] for row in directory_rows}
    ordered_groups = sorted(
        title_groups.items(),
        key=lambda item: (
            group_order.get(item[1]["fields"]["drawing_number"]["text"], 9999),
            item[0],
        ),
    )

    for insert_handle, title_group in ordered_groups:
        fields = title_group["fields"]
        insert = by_handle[insert_handle]
        drawing_number = str(fields["drawing_number"]["text"]).strip()
        title = str(fields["title"]["text"]).strip()
        scale = str((fields.get("scale") or {}).get("text") or "").strip()
        xrecords = linked_xrecords.get(insert_handle, [])
        frame_spec = frame_spec_from_xrecords(xrecords, insert)
        frame_bbox = title_group.get("frame_bbox") or _sheet_bbox_from_spec(
            occurrence_bboxes.get(insert_handle),
            frame_spec,
        )
        title_block_id = f"title-block:{revision_token}:{insert_handle}"
        sheet_id = f"sheet:{revision_token}:{insert_handle}"
        view_id = f"view:{revision_token}:{insert_handle}:primary"
        attribute_refs = [
            _source_ref(record)
            for record in _unique_records(title_group["attributes"])
        ]
        insert_ref = _source_ref(insert)
        layout = derive_sheet_layout(
            insert_ref,
            attribute_refs,
            frame_bbox,
            occurrences,
            by_handle,
        )

        title_blocks.append(
            TitleBlock(
                title_block_id=title_block_id,
                template_ref=template_id,
                drawing_number=drawing_number,
                title=title,
                scale=scale,
                insertion_point=insert["point"] or [],
                frame_bbox=frame_bbox,
                frame_spec=frame_spec,
                insert_ref=insert_ref,
                attribute_refs=attribute_refs,
                xrecord_refs=[_source_ref(record) for record in xrecords],
            )
        )
        views.append(
            View(
                view_id=view_id,
                sheet_ref=sheet_id,
                name=title,
                view_type=_classify_view(title),
                bbox=layout["main_bbox"],
                extent_basis=layout["bbox_basis"],
                coordinate_frame_ref=coordinate_frame,
                source_refs=[_source_ref(fields["title"])],
            )
        )
        sheets.append(
            Sheet(
                sheet_id=sheet_id,
                drawing_set_ref=drawing_set_id,
                drawing_number=drawing_number,
                title=title,
                discipline=None,
                scale=scale,
                bbox=frame_bbox,
                coordinate_frame_ref=coordinate_frame,
                title_block_ref=title_block_id,
                declared_sheet_ref=None,
                view_refs=[view_id],
                source_refs=[insert_ref, *attribute_refs],
            )
        )
        layouts[sheet_id] = layout

    frame_scan = run_frame_cascade(
        records=records,
        occurrence_bboxes=occurrence_bboxes,
        title_groups=title_groups,
        raw_export_path=first_existing_raw_libredwg(
            context["parser_root"],
            context["cad_ir_root"],
        ),
    )
    supplemental_sheets, supplemental_views = _build_supplemental_sheets(
        frame_scan["supplemental_candidates"],
        records=records,
        revision_token=revision_token,
        drawing_set_id=drawing_set_id,
        coordinate_frame=coordinate_frame,
    )
    for extra in supplemental_sheets:
        layouts[extra.sheet_id] = {
            "main_bbox": extra.bbox,
            "title_block_bbox": None,
            "bbox_basis": "supplemental_frame",
            "source_occurrence_refs": [],
            "source_refs": extra.source_refs,
        }
    pairing = pair_directory_frames(directory_rows, sheets)
    gate = reconcile_directory(directory_rows, sheets, pairing=pairing)
    sheets = _apply_directory_pairing(sheets, declared_objects, pairing)
    directory_targets = {
        declared_objects[match.declared_index].sequence: sheets[match.framed_index].sheet_id
        for match in pairing.matches
        if 0 <= match.declared_index < len(declared_objects)
        and 0 <= match.framed_index < len(sheets)
    }
    all_content_sheets = [*sheets, *supplemental_sheets]
    directory: Optional[DrawingDirectory] = None
    if directory_header is not None:
        directory_evidence = [directory_header]
        for row in directory_rows:
            directory_evidence.extend(row["evidence"])
        directory = DrawingDirectory(
            drawing_directory_id=directory_id,
            drawing_set_ref=drawing_set_id,
            title=directory_header["text"],
            bbox=_anchor_bbox(directory_evidence),
            bbox_basis="text_anchor_envelope",
            declared_sheet_refs=[item.declared_sheet_id for item in declared_objects],
            source_refs=[_source_ref(record) for record in _unique_records(directory_evidence)],
        )
    drawing_set = DrawingSet(
        drawing_set_id=drawing_set_id,
        artifact_revision_ref=context["artifact_revision_id"],
        coordinate_frame_ref=coordinate_frame,
        directory_ref=directory_id if directory is not None else "",
        sheet_refs=[sheet.sheet_id for sheet in all_content_sheets],
    )

    attributed_views = list(views)
    primary_views = [*attributed_views, *supplemental_views]
    content = build_sheet_contents(
        revision_token=revision_token,
        sheets=all_content_sheets,
        primary_views=primary_views,
        title_blocks=title_blocks,
        layouts=layouts,
        directory_rows=directory_rows,
        directory_header=directory_header or {},
        directory_id=directory_id,
        records=records,
        occurrences=occurrences,
        directory_targets=directory_targets,
    )
    sheets = [
        replace(
            sheet,
            view_refs=[
                *sheet.view_refs,
                *content["view_refs_by_sheet"].get(sheet.sheet_id, []),
            ],
        )
        for sheet in sheets
    ]
    supplemental_sheets = [
        replace(
            sheet,
            view_refs=[
                *sheet.view_refs,
                *content["view_refs_by_sheet"].get(sheet.sheet_id, []),
            ],
        )
        for sheet in supplemental_sheets
    ]
    views = [*primary_views, *content["views"]]
    sheet_contexts = _build_sheet_contexts(
        # Supplemental (frame-only) sheets carry no title block, so pairing the
        # three lists positionally drops every sheet once title_blocks is empty.
        sheets=[*sheets, *supplemental_sheets],
        views=primary_views,
        title_blocks=title_blocks,
        declared_objects=declared_objects,
    )
    relations = _build_relations(
        drawing_set=drawing_set,
        directory=directory,
        declared_objects=declared_objects,
        template=template,
        title_blocks=title_blocks,
        sheets=sheets,
        views=views,
        directory_sheet_ref=content.get("directory_sheet_ref"),
    )
    semantics = build_document_semantics(
        revision_token=revision_token,
        # Tables can live on supplemental (frame-only) sheets when the
        # drawing has no attributed title blocks; include them or the
        # sheet lookup KeyErrors.
        sheets=[*sheets, *supplemental_sheets],
        tables=content["tables"],
        cells=content["cells"],
    )
    note_semantics = build_note_semantics(
        revision_token=revision_token,
        sheets=sheets,
        regions=content["regions"],
        tables=content["tables"],
        cells=content["cells"],
        annotations=content["annotations"],
    )
    relations = _unique_relations(
        [
            *relations,
            *content["relations"],
            *semantics["relations"],
            *note_semantics["relations"],
        ]
    )

    if degraded_reasons:
        gate.status = "fail"
        gate.notes.extend(
            f"S0 foundation degraded: {reason}" for reason in degraded_reasons
        )

    objects: List[DocumentObject] = [
        drawing_set,
        *([directory] if directory is not None else []),
        *declared_objects,
        template,
    ]
    objects.extend(title_blocks)
    objects.extend(sheets)
    objects.extend(views)
    objects.extend(content["regions"])
    objects.extend(content["tables"])
    objects.extend(content["cells"])
    objects.extend(content["annotations"])
    objects.extend(content["drawing_references"])
    objects.extend(supplemental_sheets)

    destination.mkdir(parents=True, exist_ok=True)
    documents_path = destination / "documents.jsonl"
    relations_path = destination / "document_relations.jsonl"
    contexts_path = destination / "sheet_contexts.jsonl"
    regions_path = destination / "regions.jsonl"
    tables_path = destination / "tables.jsonl"
    annotations_path = destination / "annotations.jsonl"
    drawing_references_path = destination / "drawing_references.jsonl"
    table_observations_path = destination / "table_observations.jsonl"
    field_observations_path = destination / "field_observations.jsonl"
    semantic_observations_path = destination / "semantic_observations.jsonl"
    document_assertions_path = destination / "document_assertions.jsonl"
    semantic_candidates_path = destination / "semantic_candidates.jsonl"
    note_sections_path = destination / "note_sections.jsonl"
    note_items_path = destination / "note_items.jsonl"
    specification_rule_candidates_path = (
        destination / "specification_rule_candidates.jsonl"
    )
    _write_jsonl(documents_path, (item.to_dict() for item in objects))
    _write_jsonl(relations_path, (item.to_dict() for item in relations))
    _write_jsonl(contexts_path, (item.to_dict() for item in sheet_contexts))
    _write_jsonl(regions_path, (item.to_dict() for item in content["regions"]))
    _write_jsonl(
        tables_path,
        (item.to_dict() for item in [*content["tables"], *content["cells"]]),
    )
    _write_jsonl(annotations_path, (item.to_dict() for item in content["annotations"]))
    _write_jsonl(
        drawing_references_path,
        (item.to_dict() for item in content["drawing_references"]),
    )
    _write_jsonl(table_observations_path, semantics["table_observations"])
    _write_jsonl(field_observations_path, semantics["field_observations"])
    _write_jsonl(semantic_observations_path, semantics["semantic_observations"])
    _write_jsonl(document_assertions_path, semantics["semantic_assertions"])
    _write_jsonl(semantic_candidates_path, semantics["semantic_candidates"])
    _write_jsonl(note_sections_path, note_semantics["sections"])
    _write_jsonl(note_items_path, note_semantics["items"])
    _write_jsonl(
        specification_rule_candidates_path,
        note_semantics["rule_candidates"],
    )
    object_counts = Counter(item.object_type for item in objects)
    relation_counts = Counter(item.relation_type for item in relations)
    semantic_sheet_refs = {
        item["document_context"]["sheet_ref"]
        for item in semantics["semantic_observations"]
        if (item.get("document_context") or {}).get("sheet_ref")
    }
    semantic_sheet_refs.update(
        item["subject_ref"]
        for item in semantics["semantic_assertions"]
        if item.get("subject_ref")
    )
    semantic_sheet_refs.update(
        item["document_context"]["sheet_ref"]
        for item in semantics["semantic_candidates"]
        if (item.get("document_context") or {}).get("sheet_ref")
    )
    summary = {
        "schema_version": SCHEMA_VERSION,
        "drawing_set_id": drawing_set_id,
        "drawing_directory": {
            "drawing_directory_id": directory_id if directory is not None else None,
            "declared_sheet_count": len(declared_objects),
        },
        "documents": {
            "total": len(objects),
            "by_type": dict(sorted(object_counts.items())),
        },
        "relations": {
            "total": len(relations),
            "by_type": dict(sorted(relation_counts.items())),
        },
        "sheets": {
            "total": len(sheets),
            "drawing_numbers": [sheet.drawing_number for sheet in sheets],
        },
        "sheet_contexts": {
            "total": len(sheet_contexts),
            "drawing_numbers": [context.drawing_number for context in sheet_contexts],
            "by_category": dict(
                sorted(Counter(context.sheet_category for context in sheet_contexts).items())
            ),
            # 比例来源审计：fallback>0 就是报警信号（这类页在用默认比例撑判据）。
            "scale_sources": dict(
                sorted(Counter(context.scale_source for context in sheet_contexts).items())
            ),
            "scale_fallback_count": sum(
                1
                for context in sheet_contexts
                if context.scale_source == SCALE_SOURCE_FALLBACK
            ),
            "scale_fallback_pages": [
                context.drawing_number
                for context in sheet_contexts
                if context.scale_source == SCALE_SOURCE_FALLBACK
            ],
        },
        "sheet_contents": _sheet_content_summary(
            # Views/regions may be assigned to supplemental (frame-only)
            # sheets; the summary must know every content sheet or it
            # KeyErrors on drawings whose frames carry no attributes.
            sheets=[*sheets, *supplemental_sheets],
            views=views,
            regions=content["regions"],
            tables=content["tables"],
            cells=content["cells"],
            annotations=content["annotations"],
            drawing_references=content["drawing_references"],
        ),
        "document_semantics": {
            "table_observations": len(semantics["table_observations"]),
            "field_observations": len(semantics["field_observations"]),
            "semantic_observations": {
                "total": len(semantics["semantic_observations"]),
                "by_type": dict(
                    sorted(
                        Counter(
                            item["object_type"]
                            for item in semantics["semantic_observations"]
                        ).items()
                    )
                ),
            },
            "semantic_assertions": {
                "total": len(semantics["semantic_assertions"]),
                "by_type": dict(
                    sorted(
                        Counter(
                            item["object_type"]
                            for item in semantics["semantic_assertions"]
                        ).items()
                    )
                ),
            },
            "unresolved_semantic_candidates": len(
                semantics["semantic_candidates"]
            ),
        },
        "note_semantics": _note_semantics_summary(note_semantics),
        "semantic_source_sheets": [
            {
                "drawing_number": sheet.drawing_number,
                "sheet_id": sheet.sheet_id,
                "title": sheet.title,
                "view_refs": list(sheet.view_refs),
            }
            for sheet in sheets
            if sheet.sheet_id in semantic_sheet_refs
        ],
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-document-graph",
        "artifact_revision_id": context["artifact_revision_id"],
        "coordinate_frame_id": coordinate_frame,
        "inputs": {
            "fact_root": str(fact_path),
            "source_records": str(context["source_records_path"]),
            "cad_ir_root": str(context["cad_ir_root"]),
        },
        "outputs": {
            "documents": documents_path.name,
            "document_relations": relations_path.name,
            "sheet_contexts": contexts_path.name,
            "regions": regions_path.name,
            "tables": tables_path.name,
            "annotations": annotations_path.name,
            "drawing_references": drawing_references_path.name,
            "table_observations": table_observations_path.name,
            "field_observations": field_observations_path.name,
            "semantic_observations": semantic_observations_path.name,
            "document_assertions": document_assertions_path.name,
            "semantic_candidates": semantic_candidates_path.name,
            "note_sections": note_sections_path.name,
            "note_items": note_items_path.name,
            "specification_rule_candidates": specification_rule_candidates_path.name,
            "query_catalog": "query_catalog.json",
            "summary": "summary.json",
        },
        "content_summary": summary,
        "sheet_reconciliation": {
            "gate": gate.to_dict(),
            "s0_degraded": bool(degraded_reasons),
            "s0_degraded_reasons": degraded_reasons,
            "frame_detection": {
                "strategies": frame_scan["strategies"],
                "fused_candidate_count": len(frame_scan["candidates"]),
                "supplemental_candidates": frame_scan["supplemental_candidates"],
            },
            "supplemental_sheet_count": len(supplemental_sheets),
        },
    }
    if ladder_summary is not None:
        manifest["title_block_ladder"] = ladder_summary
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    DocumentAccess(destination).write_query_catalog()
    return manifest


_LADDER_FIELDS = ("drawing_number", "title", "scale")


def _apply_title_block_ladder(
    title_groups: Dict[str, Dict[str, Any]],
    *,
    sheet_packages_dir: Union[str, Path],
    texts_source: Union[str, Path],
    directory_rows: Sequence[Mapping[str, Any]],
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """第一级缺字段时降级到图签证据阶梯（第二级跨页结构交集）补齐。

    只补 drawing_number/title/scale 中直读为空的字段；恢复值以合成字段
    记录进组（携带证据 source_record_id），并在返回的 summary 里留痕。
    """

    missing: List[Tuple[str, str]] = [
        (insert_handle, fieldname)
        for insert_handle, group in title_groups.items()
        for fieldname in _LADDER_FIELDS
        if not str(group["fields"].get(fieldname, {}).get("text") or "").strip()
    ]
    summary: Dict[str, Any] = {
        "missing_field_count": len(missing),
        "recovered_fields": [],
        "status": "not_needed" if not missing else "attempted",
    }
    if not missing:
        return title_groups, summary

    from .title_block_ladder import recover_missing_title_fields

    recovery = recover_missing_title_fields(
        sheet_packages_dir=sheet_packages_dir,
        texts_source=texts_source,
        directory_numbers=[str(row["drawing_number"]) for row in directory_rows],
    )
    fields_by_handle = recovery.get("fields_by_handle") or {}
    for insert_handle, fieldname in missing:
        recovered = (fields_by_handle.get(insert_handle) or {}).get(fieldname)
        if not recovered or not str(recovered.get("value") or "").strip():
            continue
        if recovered.get("state") == "recovered_not_in_directory":
            continue
        evidence = recovered.get("evidence") or {}
        title_groups[insert_handle]["fields"][fieldname] = {
            "text": str(recovered["value"]).strip(),
            "source_record_id": evidence.get("source_record_id"),
            "handle": evidence.get("handle"),
            "recovery_state": recovered.get("state"),
        }
        summary["recovered_fields"].append(
            {
                "insert_handle": insert_handle,
                "field": fieldname,
                "value": str(recovered["value"]).strip(),
                "state": recovered.get("state"),
            }
        )
    summary["status"] = "recovered" if summary["recovered_fields"] else "no_recovery"
    return title_groups, summary


def _provisional_drawing_number(token: Any, index: int) -> str:
    """Frame-derived stand-in so a title-block-less sheet still has a page identity.

    ``drawing_number`` is the page key for object ids, candidate groups, sheet
    packages and the bridge catalog.  Leaving it empty collapses every sheet in
    the set onto one identity, so a frame-unique token stands in until the title
    block yields the real number.
    """

    cleaned = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "", str(token or ""))
    return cleaned or f"FRAME{index:03d}"


def _candidate_plot_scale(candidate: Mapping[str, Any]) -> Optional[float]:
    """World units per paper mm, as the frame's own paper match measured it."""

    paper = candidate.get("paper")
    if not isinstance(paper, Mapping):
        return None
    scale = paper.get("scale")
    if not isinstance(scale, (int, float)) or scale <= 0:
        return None
    return float(scale)


def _stated_field_refs(stated: Mapping[str, Any]) -> Optional[Dict[str, List[Dict[str, Any]]]]:
    """Which text entity each stated field was read off.

    A sheet's ``source_refs`` mixes the frame's own geometry with the texts read
    inside it, so it can prove the sheet exists but not which entity a given
    field came from. A field with nothing to cite is left out rather than given
    an empty list, so a value without provenance stays visibly without it.
    """

    by_field = {
        "title": list(stated.get("title_records") or ()),
        "drawing_number": (
            [stated["drawing_number_record"]] if stated.get("drawing_number_record") else []
        ),
    }
    refs = {
        field: [
            {**_source_ref(record), "text": str(record.get("text") or "")}
            for record in records
        ]
        for field, records in by_field.items()
        if records
    }
    return refs or None


def _build_supplemental_sheets(
    supplemental_candidates: Sequence[Mapping[str, Any]],
    *,
    records: Sequence[Mapping[str, Any]] = (),
    revision_token: str,
    drawing_set_id: str,
    coordinate_frame: str,
) -> Tuple[List[SupplementalSheet], List[View]]:
    sheets: List[SupplementalSheet] = []
    views: List[View] = []
    for index, candidate in enumerate(supplemental_candidates, 1):
        if not candidate.get("promotable"):
            continue
        strategy = str(candidate.get("strategy") or "")
        token = (
            candidate.get("insert_handle")
            or candidate.get("layout_name")
            or (candidate.get("evidence_refs") or [{}])[0].get("handle")
            or str(index)
        )
        sheet_id = f"sheet:{revision_token}:frame-{strategy}-{token}"
        view_id = f"view:{revision_token}:frame-{strategy}-{token}:primary"
        plot_scale = _candidate_plot_scale(candidate)
        stated = (
            read_frame_title_block(
                records, candidate.get("bbox") or (), plot_scale=plot_scale
            )
            if plot_scale
            else {}
        )
        title = str(stated.get("title") or candidate.get("layout_name") or "")
        source_refs = list(candidate.get("evidence_refs") or [])
        source_refs.extend(
            _source_ref(record)
            for record in [
                *(stated.get("title_records") or []),
                *([stated["drawing_number_record"]] if stated.get("drawing_number_record") else []),
            ]
        )
        sheets.append(
            SupplementalSheet(
                sheet_id=sheet_id,
                drawing_set_ref=drawing_set_id,
                drawing_number=_provisional_drawing_number(token, index),
                title=title,
                discipline=None,
                scale="",
                bbox=candidate.get("bbox"),
                coordinate_frame_ref=coordinate_frame,
                title_block_ref="",
                declared_sheet_ref=None,
                view_refs=[view_id],
                source_refs=source_refs,
                title_block_drawing_number=stated.get("drawing_number"),
                plot_scale=plot_scale,
                title_block_refs=_stated_field_refs(stated),
                frame_strategy=strategy,
                frame_confidence=float(candidate.get("confidence") or 0.0),
            )
        )
        views.append(
            View(
                view_id=view_id,
                sheet_ref=sheet_id,
                name=title or strategy,
                view_type=_classify_view(title) if title else "drawing_view",
                bbox=candidate.get("bbox"),
                extent_basis="supplemental_frame",
                coordinate_frame_ref=coordinate_frame,
                source_refs=source_refs,
            )
        )
    return sheets, views


def _load_context(
    fact_root: Path,
    source_records_path: Optional[Union[str, Path]],
    cad_ir_root: Optional[Union[str, Path]],
) -> Dict[str, Any]:
    manifest_path = fact_root / "manifest.json"
    manifest = _read_json(manifest_path) if manifest_path.exists() else {}
    explicit_records = (
        Path(source_records_path).expanduser().resolve() if source_records_path else None
    )
    typed_records = explicit_records or (
        fact_root / "source_records.jsonl"
        if (fact_root / "source_records.jsonl").exists()
        else None
    )

    if typed_records:
        raw_records = list(_read_jsonl(typed_records))
        records = [_normalise_typed_record(record) for record in raw_records]
        parser_root = Path(
            manifest.get("source", {}).get("parser_result_root", fact_root)
        ).expanduser().resolve()
        artifact_revision_id = str(
            manifest.get("artifact_revision_id")
            or raw_records[0].get("artifact_revision_id")
        )
        coordinate_frame_id = str(
            manifest.get("coordinate_frame_id")
            or raw_records[0].get("coordinate_frame_id")
        )
        records_path = typed_records
    else:
        parser_root = fact_root
        records_path = parser_root / "objects.jsonl"
        raw_export = _read_json(parser_root / "raw" / "libredwg.json")
        raw_objects = raw_export["OBJECTS"]
        records = [
            _normalise_parser_record(record, raw_objects[int(record["source_ordinal"])])
            for record in _read_jsonl(records_path)
        ]
        source_sha = str(manifest.get("source", {}).get("sha256") or parser_root.name)
        artifact_revision_id = "artifact-revision:sha256:" + source_sha
        coordinate_frame_id = "coordinate-frame:dwg-native:" + source_sha[:24]

    resolved_cad_ir = (
        Path(cad_ir_root).expanduser().resolve()
        if cad_ir_root
        else Path(str(parser_root) + "-cad-ir")
    )
    return {
        "records": records,
        "source_records_path": records_path,
        "parser_root": parser_root,
        "cad_ir_root": resolved_cad_ir,
        "artifact_revision_id": artifact_revision_id,
        "coordinate_frame_id": coordinate_frame_id,
    }


def _normalise_typed_record(record: Mapping[str, Any]) -> Dict[str, Any]:
    payload = record.get("payload") or {}
    kind = str(payload.get("kind") or "")
    text = ""
    if kind in {"TextPayload", "AttributePayload"}:
        text = str(payload.get("value") or "")
    elif kind == "MTextPayload":
        text = str(payload.get("contents") or "")
    elif kind == "AttributeDefinitionPayload":
        text = str(payload.get("default_value") or "")
    owner = record.get("owner") or {}
    layer = record.get("layer") or {}
    block = record.get("block") or {}
    return {
        "source_record_id": record.get("source_record_id"),
        "source_ordinal": int(record.get("source_ordinal", -1)),
        "handle": str(record.get("handle") or ""),
        "dxf": str(record.get("dxf_type") or record.get("source_type") or ""),
        "owner_handle": str(owner.get("handle") or ""),
        "owner_name": owner.get("name"),
        "layer_name": layer.get("name"),
        "block_handle": str(block.get("handle") or ""),
        "text": text,
        "tag": str(payload.get("tag") or ""),
        "prompt": str(payload.get("prompt") or ""),
        "point": payload.get("insertion_point"),
        "scale": payload.get("scale"),
        "height": payload.get("height") or payload.get("text_height"),
        "xrecord_entries": payload.get("entries") or [],
        "raw_ref": record.get("raw_ref"),
    }


def _normalise_parser_record(
    record: Mapping[str, Any], raw: Mapping[str, Any]
) -> Dict[str, Any]:
    dxf = str(record.get("dxf") or record.get("source_type") or "")
    text = record.get("text")
    if dxf in {"TEXT", "ATTRIB"}:
        text = raw.get("text_value", text)
    elif dxf == "MTEXT":
        text = raw.get("text", text)
    entries = [
        {"code": item[0], "value": item[1]}
        for item in raw.get("xdata") or []
        if isinstance(item, list) and len(item) >= 2
    ]
    handle = str(record.get("handle") or "")
    return {
        "source_record_id": f"source-record:libredwg:{handle}",
        "source_ordinal": int(record.get("source_ordinal", -1)),
        "handle": handle,
        "dxf": dxf,
        "owner_handle": str(record.get("owner_handle") or ""),
        "owner_name": record.get("owner_name"),
        "layer_name": record.get("layer"),
        "block_handle": str(record.get("block_handle") or ""),
        "text": str(text or ""),
        "tag": str(raw.get("tag") or ""),
        "prompt": str(raw.get("prompt") or raw.get("prompt_value") or ""),
        "point": raw.get("ins_pt") or record.get("geometry", {}).get("ins_pt"),
        "scale": raw.get("scale") or record.get("geometry", {}).get("scale"),
        "height": raw.get("height") or raw.get("text_height") or record.get("geometry", {}).get("height"),
        "xrecord_entries": entries,
        "raw_ref": record.get("raw_ref"),
    }


def _extract_directory(
    records: Sequence[Mapping[str, Any]],
) -> Tuple[List[Dict[str, Any]], Optional[Mapping[str, Any]]]:
    texts = [
        record
        for record in records
        if record["dxf"] in {"TEXT", "MTEXT"}
        and record["text"]
        and record["point"]
        and len(record["point"]) >= 2
    ]
    headers = [record for record in texts if record["text"].strip() == "图纸目录"]
    if not headers:
        return [], None
    header = headers[0]
    hx, hy = header["point"][:2]
    # 优先用"图号"列头实测定位图号列；找不到列头再退回
    # 相对标题的经验窗口。深度不设固定上限，改用行距突变截断，
    # 否则长目录（20+ 行）会被截断。
    number_header = next(
        (
            record
            for record in texts
            if record["text"].strip() == "图号"
            and abs(record["point"][0] - hx) <= 20000.0
            and 0.0 <= hy - record["point"][1] <= 6000.0
        ),
        None,
    )
    if number_header is not None:
        column_x = float(number_header["point"][0])
        x_low, x_high = column_x - 1500.0, column_x + 1500.0
        y_top = float(number_header["point"][1]) - 100.0
    else:
        x_low, x_high = hx + 1000.0, hx + 5000.0
        y_top = hy - 300.0
    number_records = [
        record
        for record in texts
        if SHEET_NUMBER_RE.fullmatch(record["text"].strip())
        and x_low <= record["point"][0] <= x_high
        and record["point"][1] <= y_top
    ]
    number_records.sort(key=lambda record: -record["point"][1])
    if number_records:
        kept = [number_records[0]]
        spacings: List[float] = []
        for record in number_records[1:]:
            gap = kept[-1]["point"][1] - record["point"][1]
            if spacings:
                median_gap = sorted(spacings)[len(spacings) // 2]
                if gap > max(3.0 * median_gap, 2500.0):
                    break
            elif gap > 8000.0:
                break
            kept.append(record)
            spacings.append(gap)
        number_records = kept
    title_header = next(
        (
            record
            for record in texts
            if record["text"].strip() == "图纸名称"
            and abs(record["point"][0] - hx) <= 20000.0
            and 0.0 <= hy - record["point"][1] <= 6000.0
        ),
        None,
    )
    rows: List[Dict[str, Any]] = []
    excluded = {"图纸名称", "图别", "图号", "规格", "版本号", "备注"} | DISCIPLINE_COLUMN_CODES
    for sequence, number_record in enumerate(number_records, 1):
        nx, ny = number_record["point"][:2]
        if title_header is not None:
            title_low = float(title_header["point"][0]) - 3000.0
            title_high = nx - 800.0
        else:
            title_low, title_high = nx - 12000.0, nx - 2500.0
        same_row = [record for record in texts if abs(record["point"][1] - ny) <= 160]
        title_candidates = [
            record
            for record in same_row
            if title_low <= record["point"][0] <= title_high
            and record["text"].strip() not in excluded
            and not FORMAT_RE.fullmatch(record["text"].strip())
            and not SHEET_NUMBER_RE.fullmatch(record["text"].strip())
        ]
        if not title_candidates:
            continue
        title_record = max(title_candidates, key=lambda record: len(record["text"]))
        discipline_record = next(
            (
                record
                for record in same_row
                if record["text"].strip() in DISCIPLINE_COLUMN_CODES
            ),
            None,
        )
        format_record = next(
            (
                record
                for record in same_row
                if FORMAT_RE.fullmatch(record["text"].strip())
                and record["point"][0] > nx
            ),
            None,
        )
        version_record = next(
            (
                record
                for record in same_row
                if record["text"].strip().isdigit()
                and format_record
                and record["point"][0] > format_record["point"][0]
            ),
            None,
        )
        evidence = [title_record, number_record]
        if discipline_record:
            evidence.append(discipline_record)
        if format_record:
            evidence.append(format_record)
        if version_record:
            evidence.append(version_record)
        rows.append(
            {
                "sequence": sequence,
                "drawing_number": number_record["text"].strip(),
                "title": title_record["text"].strip(),
                "discipline": discipline_record["text"].strip() if discipline_record else None,
                "declared_format": format_record["text"].strip() if format_record else None,
                "title_record": title_record,
                "discipline_record": discipline_record,
                "number_record": number_record,
                "format_record": format_record,
                "version_record": version_record,
                "remarks_record": None,
                "evidence": evidence,
            }
        )
    return rows, header


def _load_occurrences(cad_ir_root: Path) -> List[Dict[str, Any]]:
    path = cad_ir_root / "occurrences.jsonl"
    if not path.exists():
        return []
    result: List[Dict[str, Any]] = []
    for occurrence in _read_jsonl(path):
        object_ref = str(occurrence.get("object") or "")
        if not object_ref.startswith("cad:"):
            continue
        result.append(
            {
                "handle": object_ref[4:],
                "occurrence_path": occurrence.get("occurrence_path"),
                "parent_occurrence": occurrence.get("parent_occurrence"),
                "root_space": occurrence.get("root_space"),
                "bbox": occurrence.get("bbox"),
            }
        )
    return result


def _sheet_bbox_from_spec(
    occurrence_bbox: Optional[Sequence[float]],
    frame_spec: Optional[Mapping[str, Any]],
) -> Optional[List[float]]:
    """Prefer XRECORD 图框尺寸 when the INSERT box is only the stamp corner."""

    if occurrence_bbox and len(occurrence_bbox) >= 4:
        bbox = [float(occurrence_bbox[0]), float(occurrence_bbox[1]), float(occurrence_bbox[2]), float(occurrence_bbox[3])]
    else:
        bbox = None
    if not frame_spec:
        return bbox
    width = frame_spec.get("scaled_width")
    height = frame_spec.get("scaled_height")
    if not isinstance(width, (int, float)) or not isinstance(height, (int, float)):
        return bbox
    if width <= 0 or height <= 0:
        return bbox
    if bbox is None:
        return None
    occ_area = max(bbox[2] - bbox[0], 0.0) * max(bbox[3] - bbox[1], 0.0)
    if occ_area >= 0.25 * float(width) * float(height):
        return bbox
    return [bbox[2] - float(width), bbox[1], bbox[2], bbox[1] + float(height)]


def _records_at_occurrence_points(
    records: Sequence[Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """块内图签字用世界坐标和字高，不用定义里的局部点。"""

    by_handle = {
        str(record.get("handle") or ""): record
        for record in records
        if record.get("handle")
    }
    placed: set[str] = set()
    result: List[Dict[str, Any]] = []
    for occurrence in occurrences:
        handle = str(occurrence.get("handle") or "")
        record = by_handle.get(handle)
        if record is None or record.get("dxf") not in {"TEXT", "MTEXT", "ATTRIB", "INSERT"}:
            continue
        bbox = occurrence.get("bbox")
        if not bbox or len(bbox) < 4:
            continue
        item = dict(record)
        item["point"] = [
            (float(bbox[0]) + float(bbox[2])) / 2.0,
            (float(bbox[1]) + float(bbox[3])) / 2.0,
        ]
        item["height"] = max(abs(float(bbox[3]) - float(bbox[1])), abs(float(bbox[2]) - float(bbox[0])), 1.0)
        result.append(item)
        placed.add(handle)
    for record in records:
        handle = str(record.get("handle") or "")
        if handle in placed:
            continue
        if record.get("dxf") == "INSERT" and record.get("point"):
            result.append(dict(record))
    return result


def _occurrence_bboxes(
    occurrences: Sequence[Mapping[str, Any]],
) -> Dict[str, List[float]]:
    result: Dict[str, List[float]] = {}
    for occurrence in occurrences:
        if occurrence.get("bbox"):
            result.setdefault(str(occurrence["handle"]), occurrence["bbox"])
    return result


_WALL_PLAN_DETAIL_TOKENS = ("构造", "详图", "大样", "边缘构件")
_WALL_BODY_PLAN_BLOCK = ("详图", "大样", "剖面")


def _is_wall_plan_title(primary: str) -> bool:
    """图名主体是墙平面，不是墙身详图/边缘构件构造。"""

    if "剪力墙平面" in primary:
        return True
    if (
        "剪力墙" in primary
        and "配筋" in primary
        and not any(token in primary for token in _WALL_PLAN_DETAIL_TOKENS)
    ):
        return True
    return (
        "墙身" in primary
        and "平面" in primary
        and not any(token in primary for token in _WALL_BODY_PLAN_BLOCK)
    )


def _classify_view(title: str) -> str:
    primary = title_primary_for_view(title)
    if "总说明" in primary or "设计说明" in primary or "专篇" in primary:
        return "general_notes"
    if "清单" in primary or "材料表" in primary:
        return "schedule_or_list"
    # GB/T 50001 图名语法：「……系统图」是系统拓扑图样（配电系统图＝回路表、
    # 给水系统图＝立管拓扑），不是平面；须先于各专业平面词判定，
    # 否则「给水系统图」会被「给水」抢走。说明页的「……系统设计说明」
    # 已被上方 general_notes 拦截，不会落到这里。
    if "系统图" in primary:
        return "system_diagram"
    # 「……示意图」是示意性质图样（GB/T 50001 图样形式），不承担构件图种
    # 身份——「降板示意图」含「板」但不是 22G101 板平法施工图。
    if "示意图" in primary:
        return "schematic_view"
    if "承台" in primary:
        return "pile_cap_plan"
    if "桩" in primary:
        return "pile_plan"
    # 柱图的图名两种主流写法：柱平面布置图 / 柱配筋图。
    # 只有柱、无梁无板时才归柱图；"梁、板、柱施工图"这类混合图
    # 仍按下方梁图规则处理（当前单 view_type 模型的已知局限）。
    if "柱" in primary and "梁" not in primary and "板" not in primary:
        return "column_plan"
    if "板" in primary and "梁" not in primary:
        return "slab_plan"
    if "梁" in primary:
        return "beam_plan"
    if "板" in primary:
        return "slab_plan"
    if "门窗表" in primary:
        return "schedule_or_list"
    # 墙平面先于「墙身→剖面」。剪力墙平面 / 墙身平面是墙厚带图种；
    # 墙身详图/大样/剖面仍是 wall_section。柱/梁/板图名已在上方截住，
    # 所以「柱墙定位」主类型仍是 column_plan。
    if _is_wall_plan_title(primary):
        return "wall_plan"
    if "墙身" in primary:
        return "wall_section"
    if "立面" in primary:
        return "elevation"
    if "剖面" in primary:
        return "section"
    if "照明" in primary or "灯具平面" in primary:
        return "lighting_plan"
    if "动力" in primary or "配电平面" in primary:
        return "power_plan"
    if "弱电" in primary or "综合布线" in primary:
        return "weak_current_plan"
    if "防雷" in primary:
        return "lightning_plan"
    # GB/T 50786：接地（基础接地、接地装置）与防雷同族但图名独立成种。
    # 「防雷接地设计说明」已被 general_notes 拦截。
    if "接地" in primary:
        return "grounding_plan"
    if any(token in primary for token in ("通风", "防排烟", "排烟", "空调风")):
        return "duct_plan"
    if "喷淋" in primary or "自动喷水" in primary:
        return "sprinkler_plan"
    if "消火栓" in primary or "消防给水" in primary:
        return "fire_hydrant_plan"
    if "消防平面" in primary:
        return "weak_current_plan"
    if "给排水" in primary and "平面" in primary:
        return "water_drainage_plan"
    if "给水" in primary and "排水" not in primary:
        return "water_plan"
    if any(token in primary for token in ("排水", "污水", "废水", "雨水")) and "给水" not in primary:
        return "drainage_plan"
    if "建筑" in primary and "平面" in primary:
        return "architecture_plan"
    if any(token in primary for token in ("结构平面", "结构布置")):
        return "structural_plan"
    return "drawing_view"


def _apply_directory_pairing(
    sheets: Sequence[Sheet],
    declared_objects: Sequence[DeclaredSheet],
    pairing,
) -> List[Sheet]:
    """Bind declared rows to sheets; rewrite duplicate title-block numbers from the directory."""

    framed_counts = Counter(
        sheet.drawing_number for sheet in sheets if sheet.drawing_number
    )
    updated = list(sheets)
    for match in pairing.matches:
        if match.declared_index >= len(declared_objects):
            continue
        if match.framed_index >= len(updated):
            continue
        sheet = updated[match.framed_index]
        declared = declared_objects[match.declared_index]
        number = sheet.drawing_number
        if framed_counts[number] > 1:
            number = declared.drawing_number
        updated[match.framed_index] = replace(
            sheet,
            drawing_number=number,
            declared_sheet_ref=declared.declared_sheet_id,
            discipline=declared.discipline or sheet.discipline,
        )
    return updated


def _build_sheet_contexts(
    *,
    sheets: Sequence[Sheet],
    views: Sequence[View],
    title_blocks: Sequence[TitleBlock],
    declared_objects: Sequence[DeclaredSheet],
) -> List[SheetContext]:
    contexts: List[SheetContext] = []
    declared_by_id = {
        item.declared_sheet_id: item for item in declared_objects
    }
    view_by_sheet: Dict[str, View] = {}
    for candidate in views:
        view_by_sheet.setdefault(candidate.sheet_ref, candidate)
    title_block_by_id = {item.title_block_id: item for item in title_blocks}
    for sheet in sheets:
        view = view_by_sheet.get(sheet.sheet_id)
        if view is None:
            continue
        title_block = title_block_by_id.get(sheet.title_block_ref)
        frame_spec = title_block.frame_spec if title_block else None
        declared = declared_by_id.get(sheet.declared_sheet_ref or "")
        evidence = [
            *sheet.source_refs,
            *view.source_refs,
            *(title_block.xrecord_refs if title_block else []),
        ]
        if declared:
            evidence.extend(declared.source_refs)
        _scale_factor, scale_source = resolve_sheet_scale(
            {
                "scale": sheet.scale,
                "frame_spec": frame_spec,
                "plot_scale": sheet.plot_scale,
            }
        )
        sheet_category = _sheet_category(view.view_type, sheet.title)
        geometry_channel, reading_channel = resolve_channels(
            view.view_type, sheet_category
        )
        contexts.append(
            SheetContext(
                sheet_context_id=f"sheet-context:{sheet.sheet_id.removeprefix('sheet:')}",
                sheet_id=sheet.sheet_id,
                view_id=view.view_id,
                drawing_number=sheet.drawing_number,
                title_block_drawing_number=sheet.title_block_drawing_number,
                original_title=sheet.title,
                normalized_title=_normalize_title(sheet.title),
                declared_title=declared.title if declared else None,
                discipline=sheet.discipline,
                sheet_category=sheet_category,
                view_type=view.view_type,
                view_channels=list(
                    resolve_view_channels(sheet.title, view.view_type)
                ),
                level_scope_raw=_level_scope_raw(sheet.title),
                frame_format=(frame_spec or {}).get("format"),
                scale=sheet.scale,
                scale_source=scale_source,
                plot_scale=sheet.plot_scale,
                frame_spec=frame_spec,
                bbox=view.bbox or sheet.bbox,
                coordinate_frame_ref=sheet.coordinate_frame_ref,
                source_refs=[_source_ref_from_value(item) for item in _unique_source_refs(evidence)],
                geometry_channel=geometry_channel,
                reading_channel=reading_channel,
            )
        )
    return contexts


def _normalize_title(title: str) -> str:
    normalized = re.sub(r"\s+", "", title.strip())
    normalized = normalized.replace("~", "-").replace("～", "-").replace("—", "-")
    normalized = normalized.replace("(", "（").replace(")", "）")
    normalized = normalized.replace("柱子平面", "柱平面")
    return normalized


def _level_scope_raw(title: str) -> Optional[str]:
    compact = re.sub(r"\s+", "", title)
    interval = re.search(
        r"(基础顶|[-+−]?\d+\.\d{2,3}(?:标高)?)"
        r"(?:-|~|～|至)"
        r"([-+−]?\d+\.\d{2,3}(?:标高)?)",
        compact,
    )
    if interval:
        return f"{interval.group(1)}~{interval.group(2)}"
    named = list(
        re.finditer(
            r"(飘架层|地下[一二三四五六七八九十百零〇两\d]+层|"
            r"地上[一二三四五六七八九十百零〇两\d]+层|"
            r"[一二三四五六七八九十百零〇两\d]+层|屋面)",
            compact,
        )
    )
    if named:
        token = max((match.group(1) for match in named), key=len)
        return token.removeprefix("地上")
    return None


def _sheet_category(view_type: str, title: str) -> str:
    if view_type == "general_notes" and "图纸目录" in title:
        return "notes_and_directory"
    if view_type == "general_notes":
        return "general_notes"
    if view_type == "schedule_or_list":
        return "schedule"
    if view_type == "system_diagram":
        return "system_diagram"
    if view_type in {"pile_plan", "pile_cap_plan"}:
        return "foundation_plan"
    if view_type in {
        "column_plan",
        "beam_plan",
        "slab_plan",
        "wall_plan",
        "structural_plan",
    }:
        return "structural_plan"
    if view_type == "architecture_plan":
        return "architecture_plan"
    if view_type in {
        "lighting_plan",
        "power_plan",
        "weak_current_plan",
        "lightning_plan",
        "grounding_plan",
    }:
        return "electrical_plan"
    if view_type == "duct_plan":
        return "hvac_plan"
    if view_type in {
        "water_plan",
        "drainage_plan",
        "water_drainage_plan",
        "fire_hydrant_plan",
        "sprinkler_plan",
    }:
        return "plumbing_plan"
    if view_type in {"elevation", "section", "wall_section"}:
        return "section_or_elevation"
    return "drawing"


def _unique_source_refs(values: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    seen = set()
    result = []
    for value in values:
        key = value.get("source_record_id") or value.get("handle")
        if key and key not in seen:
            seen.add(key)
            result.append(value)
    return result


def _source_ref_from_value(value: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        key: value[key]
        for key in ("source_record_id", "handle", "raw_ref")
        if value.get(key) is not None
    }


def _build_relations(
    *,
    drawing_set: DrawingSet,
    directory: Optional[DrawingDirectory],
    declared_objects: Sequence[DeclaredSheet],
    template: TitleBlockTemplate,
    title_blocks: Sequence[TitleBlock],
    sheets: Sequence[Sheet],
    views: Sequence[View],
    directory_sheet_ref: Optional[str],
) -> List[DocumentRelation]:
    relations: List[DocumentRelation] = []

    def add(relation_type: str, source: str, target: str, evidence: Iterable[Dict[str, Any]] = ()) -> None:
        digest = hashlib.sha1(f"{relation_type}|{source}|{target}".encode("utf-8")).hexdigest()[:20]
        relations.append(
            DocumentRelation(
                relation_id=f"document-relation:{digest}",
                relation_type=relation_type,
                source_ref=source,
                target_ref=target,
                evidence_refs=list(evidence),
            )
        )

    if directory is not None:
        add("has_directory", drawing_set.drawing_set_id, directory.drawing_directory_id)
        for declared in declared_objects:
            add("declares", directory.drawing_directory_id, declared.declared_sheet_id, declared.source_refs)
    for title_block, sheet in zip(title_blocks, sheets):
        add("has_sheet", drawing_set.drawing_set_id, sheet.sheet_id)
        add("has_title_block", sheet.sheet_id, title_block.title_block_id, title_block.attribute_refs)
        add("instantiates", title_block.title_block_id, template.title_block_template_id)
        if sheet.declared_sheet_ref:
            add("corresponds_to", sheet.declared_sheet_ref, sheet.sheet_id)
    for view in views:
        add("has_view", view.sheet_ref, view.view_id, view.source_refs)
    if directory is not None and directory_sheet_ref:
        add(
            "located_on",
            directory.drawing_directory_id,
            directory_sheet_ref,
            directory.source_refs,
        )
    return relations


def _source_ref(record: Mapping[str, Any]) -> Dict[str, Any]:
    result = {
        "source_record_id": record.get("source_record_id"),
        "handle": record.get("handle"),
        "raw_ref": record.get("raw_ref"),
    }
    return {key: value for key, value in result.items() if value is not None}


def _unique_relations(
    relations: Sequence[DocumentRelation],
) -> List[DocumentRelation]:
    result: List[DocumentRelation] = []
    seen = set()
    for relation in relations:
        if relation.relation_id not in seen:
            seen.add(relation.relation_id)
            result.append(relation)
    return result


def _sheet_content_summary(
    *,
    sheets: Sequence[Sheet],
    views: Sequence[View],
    regions: Sequence[Region],
    tables: Sequence[Table],
    cells: Sequence[TableCell],
    annotations: Sequence[Annotation],
    drawing_references: Sequence[DrawingReference],
) -> Dict[str, Any]:
    table_sheet = {table.table_id: table.sheet_ref for table in tables}
    # Supplemental sheets have no drawing number; key them by sheet_id so
    # stacked anonymous frames do not collide on "".
    sheet_number = {
        sheet.sheet_id: sheet.drawing_number or sheet.sheet_id for sheet in sheets
    }
    by_sheet: Dict[str, Dict[str, int]] = {
        sheet.drawing_number or sheet.sheet_id: {
            "views": 0,
            "regions": 0,
            "tables": 0,
            "table_cells": 0,
            "annotations": 0,
            "drawing_references": 0,
        }
        for sheet in sheets
    }
    for view in views:
        by_sheet[sheet_number[view.sheet_ref]]["views"] += 1
    for region in regions:
        by_sheet[sheet_number[region.sheet_ref]]["regions"] += 1
    for table in tables:
        by_sheet[sheet_number[table.sheet_ref]]["tables"] += 1
    for cell in cells:
        by_sheet[sheet_number[table_sheet[cell.table_ref]]]["table_cells"] += 1
    for annotation in annotations:
        by_sheet[sheet_number[annotation.sheet_ref]]["annotations"] += 1
    for reference in drawing_references:
        by_sheet[sheet_number[reference.sheet_ref]]["drawing_references"] += 1
    return {
        "totals": {
            "views": len(views),
            "regions": len(regions),
            "tables": len(tables),
            "table_cells": len(cells),
            "annotations": len(annotations),
            "drawing_references": len(drawing_references),
        },
        "by_sheet": by_sheet,
    }


def _note_semantics_summary(note_semantics: Mapping[str, Any]) -> Dict[str, Any]:
    sections = note_semantics["sections"]
    items = note_semantics["items"]
    candidates = note_semantics["rule_candidates"]
    by_sheet: Dict[str, Dict[str, int]] = {}

    def sheet_counts(drawing_number: str) -> Dict[str, int]:
        return by_sheet.setdefault(
            drawing_number,
            {
                "note_sections": 0,
                "note_items": 0,
                "rule_candidates": 0,
                "scope_present": 0,
                "scope_missing": 0,
            },
        )

    for section in sections:
        sheet_counts(section["document_context"]["drawing_number"])[
            "note_sections"
        ] += 1
    for item in items:
        sheet_counts(item["document_context"]["drawing_number"])["note_items"] += 1
    for candidate in candidates:
        counts = sheet_counts(candidate["document_context"]["drawing_number"])
        counts["rule_candidates"] += 1
        counts[
            "scope_present"
            if candidate.get("applicability_scope_raw")
            else "scope_missing"
        ] += 1

    return {
        "note_sections": len(sections),
        "note_items": len(items),
        "rule_candidates": len(candidates),
        "by_sheet": dict(sorted(by_sheet.items())),
        "by_rule_type": dict(
            sorted(
                Counter(
                    candidate["primary_candidate_rule_type"]
                    for candidate in candidates
                ).items()
            )
        ),
        "scope_present": sum(
            bool(candidate.get("applicability_scope_raw"))
            for candidate in candidates
        ),
        "scope_missing": sum(
            not candidate.get("applicability_scope_raw")
            for candidate in candidates
        ),
    }


def _anchor_bbox(records: Sequence[Mapping[str, Any]]) -> List[float]:
    points = [record["point"] for record in records if record.get("point")]
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return [min(xs) - 300.0, min(ys) - 450.0, max(xs) + 1200.0, max(ys) + 450.0]


def _revision_token(artifact_revision_id: str) -> str:
    return artifact_revision_id.rsplit(":", 1)[-1][:24]


def _read_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    iter_jsonl_strict as _read_jsonl,
    write_json as _write_json,
    write_jsonl_compact as _write_jsonl,
)
