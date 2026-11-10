"""Compile sheet-internal regions, tables, annotations, and drawing references."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .models import (
    Annotation,
    DocumentRelation,
    DrawingReference,
    Region,
    Sheet,
    Table,
    TableCell,
    TitleBlock,
    View,
)


TEXT_TYPES = {"TEXT", "MTEXT"}
LINEWORK_TYPES = {"LINE", "LWPOLYLINE"}
DIRECTORY_COLUMNS = ("图纸名称", "图别", "图号", "规格", "版本号", "备注")


def derive_sheet_layout(
    insert_ref: Mapping[str, Any],
    attribute_refs: Sequence[Mapping[str, Any]],
    frame_bbox: Optional[Sequence[float]],
    occurrences: Sequence[Mapping[str, Any]],
    records_by_handle: Mapping[str, Mapping[str, Any]],
) -> Dict[str, Any]:
    """Derive the inner drawing area and title-block area from frame linework."""

    if not frame_bbox:
        return {
            "main_bbox": None,
            "title_block_bbox": None,
            "bbox_basis": "unavailable",
            "source_occurrence_refs": [],
            "source_refs": [],
        }
    frame = list(frame_bbox)
    root_occurrence = _source_occurrence(occurrences, insert_ref, frame)
    root_path = str((root_occurrence or {}).get("occurrence_path") or "")
    parent_ref = f"occurrence:{root_path}" if root_path else None
    direct = [
        occurrence
        for occurrence in occurrences
        if parent_ref
        and occurrence.get("parent_occurrence") == parent_ref
        and occurrence.get("bbox")
    ]
    inner_candidates = [
        occurrence
        for occurrence in direct
        if records_by_handle.get(str(occurrence.get("handle") or ""), {}).get("dxf")
        in LINEWORK_TYPES
        and _bbox_contained(occurrence["bbox"], frame)
        and not _same_bbox(occurrence["bbox"], frame)
    ]
    inner = (
        max(inner_candidates, key=lambda item: _bbox_area(item["bbox"]))["bbox"]
        if inner_candidates
        else frame
    )
    attribute_handles = {
        str(reference.get("handle") or "")
        for reference in attribute_refs
        if reference.get("handle")
    }
    attribute_occurrences = [
        occurrence
        for occurrence in occurrences
        if occurrence.get("bbox")
        and str(occurrence.get("handle") or "") in attribute_handles
        and (not root_path or _occurrence_in_tree(occurrence, root_path))
    ]
    attribute_bbox = (
        _bbox_union([occurrence["bbox"] for occurrence in attribute_occurrences])
        if attribute_occurrences
        else None
    )
    separators = []
    if attribute_bbox:
        for occurrence in direct:
            bbox = occurrence["bbox"]
            record = records_by_handle.get(occurrence.get("handle", ""), {})
            if (
                record.get("dxf") in LINEWORK_TYPES
                and _bbox_contained(bbox, inner)
                and _bbox_height(bbox) > 0.0
                and _bbox_width(bbox) <= max(1.0, _bbox_height(bbox) * 0.001)
                and _bbox_center(bbox)[0] <= attribute_bbox[0]
                and bbox[1] <= attribute_bbox[1]
                and bbox[3] >= attribute_bbox[3]
            ):
                separators.append(occurrence)
    separator = (
        max(separators, key=lambda item: _bbox_center(item["bbox"])[0])
        if separators
        else None
    )
    occurrence_evidence = [
        *([root_occurrence] if root_occurrence else []),
        *attribute_occurrences,
    ]
    if not separator:
        return {
            "main_bbox": list(inner),
            "title_block_bbox": None,
            "bbox_basis": "inner_frame_linework",
            "title_block_occurrence_path": root_path or None,
            "source_occurrence_refs": [
                _occurrence_ref(
                    occurrence,
                    records_by_handle.get(str(occurrence.get("handle") or "")),
                )
                for occurrence in occurrence_evidence
            ],
            "source_refs": _unique_refs(
                [
                    _source_ref(
                        records_by_handle.get(str(occurrence.get("handle") or ""))
                    )
                    for occurrence in occurrence_evidence
                ]
            ),
        }
    separator_bbox = separator["bbox"]
    main_bbox = [inner[0], inner[1], separator_bbox[0], inner[3]]
    title_bbox = [separator_bbox[0], separator_bbox[1], inner[2], separator_bbox[3]]
    occurrence_evidence.append(separator)
    return {
        "main_bbox": main_bbox,
        "title_block_bbox": title_bbox,
        "bbox_basis": "source_occurrence_and_title_separator_linework",
        "title_block_occurrence_path": root_path or None,
        "source_occurrence_refs": [
            _occurrence_ref(
                occurrence,
                records_by_handle.get(str(occurrence.get("handle") or "")),
            )
            for occurrence in occurrence_evidence
        ],
        "source_refs": _unique_refs(
            [
                _source_ref(
                    records_by_handle.get(str(occurrence.get("handle") or ""))
                )
                for occurrence in occurrence_evidence
            ]
        ),
    }


def build_sheet_contents(
    *,
    revision_token: str,
    sheets: Sequence[Sheet],
    primary_views: Sequence[View],
    title_blocks: Sequence[TitleBlock],
    layouts: Mapping[str, Mapping[str, Any]],
    directory_rows: Sequence[Mapping[str, Any]],
    directory_header: Mapping[str, Any],
    directory_id: str,
    records: Sequence[Mapping[str, Any]],
    occurrences: Sequence[Mapping[str, Any]],
    directory_targets: Optional[Mapping[int, str]] = None,
) -> Dict[str, Any]:
    """Materialize the document graph below Sheet and primary View."""

    records_by_handle = {record["handle"]: record for record in records if record.get("handle")}
    sheet_by_id = {sheet.sheet_id: sheet for sheet in sheets if sheet.sheet_id}
    regions: List[Region] = []
    tables: List[Table] = []
    cells: List[TableCell] = []
    annotations: List[Annotation] = []
    drawing_references: List[DrawingReference] = []
    auxiliary_views: List[View] = []
    relations: List[DocumentRelation] = []
    view_refs_by_sheet: Dict[str, List[str]] = defaultdict(list)
    directory_sheet_ref: Optional[str] = None

    occurrence_by_handle: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for occurrence in occurrences:
        if occurrence.get("handle") and occurrence.get("bbox"):
            occurrence_by_handle[occurrence["handle"]].append(occurrence)

    title_by_id = {
        title_block.title_block_id: title_block
        for title_block in title_blocks
        if title_block.title_block_id
    }
    view_by_sheet: Dict[str, Any] = {}
    for view in primary_views:
        view_by_sheet.setdefault(view.sheet_ref, view)
    for sheet in sheets:
        layout = layouts.get(sheet.sheet_id) or {}
        main_bbox = layout.get("main_bbox") or sheet.bbox
        if not main_bbox:
            continue
        title_block = title_by_id.get(sheet.title_block_ref)
        primary_view = view_by_sheet.get(sheet.sheet_id)
        if primary_view is None:
            continue
        if title_block is None:
            title_block = TitleBlock(
                title_block_id="",
                template_ref="",
                drawing_number=sheet.drawing_number,
                title=sheet.title,
                scale=sheet.scale,
                insertion_point=[],
                frame_bbox=sheet.bbox,
                frame_spec=None,
                insert_ref={},
                attribute_refs=[],
                xrecord_refs=[],
            )
        sheet_instances = _sheet_instances(
            sheet=sheet,
            main_bbox=main_bbox,
            title_block=title_block,
            occurrences=occurrences,
            records_by_handle=records_by_handle,
        )
        text_instances = [item for item in sheet_instances if item["record"].get("dxf") in TEXT_TYPES and item["record"].get("text")]
        has_directory = _contains_source_record(
            sheet_instances,
            directory_header,
        )
        has_risk_schedule = _is_risk_schedule(
            sheet=sheet,
            view=primary_view,
            text_instances=text_instances,
        )
        main_region_type = _main_region_type(
            primary_view.view_type,
            has_directory=has_directory,
            has_risk_schedule=has_risk_schedule,
        )
        main_region_id = f"region:{revision_token}:{sheet.drawing_number}:main"
        main_title_instances = _title_instances(text_instances, sheet.title)
        main_region = Region(
            region_id=main_region_id,
            sheet_ref=sheet.sheet_id,
            view_ref=primary_view.view_id,
            parent_region_ref=None,
            region_type=main_region_type,
            name=sheet.title,
            bbox=list(main_bbox),
            bbox_basis=layout.get("bbox_basis", "sheet_inner_frame"),
            source_occurrence_refs=[
                _occurrence_ref(item["occurrence"], item["record"])
                for item in main_title_instances
            ],
            source_refs=_unique_refs(
                [*primary_view.source_refs, *[_source_ref(item["record"]) for item in main_title_instances]]
            ),
        )
        regions.append(main_region)
        relations.extend(
            [
                _relation("has_region", sheet.sheet_id, main_region_id, main_region.source_refs),
                _relation("covers_region", primary_view.view_id, main_region_id, main_region.source_refs),
            ]
        )

        title_bbox = layout.get("title_block_bbox")
        if title_bbox:
            title_region = Region(
                region_id=f"region:{revision_token}:{sheet.drawing_number}:title-block",
                sheet_ref=sheet.sheet_id,
                view_ref=None,
                parent_region_ref=None,
                region_type="title_block",
                name=f"{sheet.drawing_number}图签栏",
                bbox=list(title_bbox),
                bbox_basis=layout.get("bbox_basis", "title_separator_linework"),
                source_occurrence_refs=list(layout.get("source_occurrence_refs") or []),
                source_refs=_unique_refs(
                    [title_block.insert_ref, *title_block.attribute_refs, *layout.get("source_refs", [])]
                ),
            )
            regions.append(title_region)
            relations.append(
                _relation("has_region", sheet.sheet_id, title_region.region_id, title_region.source_refs)
            )

        child_regions: List[Region] = []
        table_handles: set[str] = set()

        if has_directory:
            directory_sheet_ref = sheet.sheet_id
            directory_result = _build_directory_table(
                revision_token=revision_token,
                sheet=sheet,
                primary_view=primary_view,
                main_region=main_region,
                rows=directory_rows,
                directory_header=directory_header,
                records=records,
                sheet_instances=sheet_instances,
                occurrence_by_handle=occurrence_by_handle,
                sheet_by_id=sheet_by_id,
                directory_targets=directory_targets or {},
                directory_id=directory_id,
            )
            child_regions.extend(directory_result["regions"])
            tables.extend(directory_result["tables"])
            cells.extend(directory_result["cells"])
            drawing_references.extend(directory_result["drawing_references"])
            auxiliary_views.extend(directory_result["views"])
            relations.extend(directory_result["relations"])
            table_handles.update(directory_result["source_handles"])
            view_refs_by_sheet[sheet.sheet_id].extend(view.view_id for view in directory_result["views"])
            directory_bbox = directory_result["tables"][0].bbox
            outside_texts = [item for item in text_instances if not _center_in_bbox(item["occurrence"]["bbox"], directory_bbox)]
            if outside_texts:
                notes_bbox = _clip_bbox(
                    _expand_bbox(_bbox_union([item["occurrence"]["bbox"] for item in outside_texts]), 500.0, 500.0),
                    main_bbox,
                )
                notes_region = Region(
                    region_id=(
                        f"region:{revision_token}:{sheet.drawing_number}:notes"
                    ),
                    sheet_ref=sheet.sheet_id,
                    view_ref=primary_view.view_id,
                    parent_region_ref=main_region_id,
                    region_type="notes",
                    name=_discovered_notes_title(outside_texts, sheet.title),
                    bbox=notes_bbox,
                    bbox_basis="non_directory_text_envelope",
                    source_occurrence_refs=[
                        _occurrence_ref(item["occurrence"], item["record"])
                        for item in outside_texts[:24]
                    ],
                    source_refs=_unique_refs([_source_ref(item["record"]) for item in outside_texts]),
                )
                child_regions.append(notes_region)
                relations.extend(
                    [
                        _relation("contains_region", main_region_id, notes_region.region_id, notes_region.source_refs),
                        _relation("covers_region", primary_view.view_id, notes_region.region_id, notes_region.source_refs),
                    ]
                )

        if has_risk_schedule:
            risk_result = _build_risk_table(
                revision_token=revision_token,
                sheet=sheet,
                view=primary_view,
                main_region=main_region,
                text_instances=text_instances,
            )
            child_regions.extend(risk_result["regions"])
            tables.extend(risk_result["tables"])
            cells.extend(risk_result["cells"])
            relations.extend(risk_result["relations"])
            table_handles.update(risk_result["source_handles"])

        table_results = _build_candidate_tables(
            revision_token=revision_token,
            sheet=sheet,
            view=primary_view,
            main_region=main_region,
            instances=sheet_instances,
            skip_handles=table_handles,
        )
        child_regions.extend(table_results["regions"])
        tables.extend(table_results["tables"])
        cells.extend(table_results["cells"])
        relations.extend(table_results["relations"])
        table_handles.update(table_results["source_handles"])

        if primary_view.view_type in {"pile_plan", "pile_cap_plan", "column_plan", "beam_plan", "slab_plan"}:
            notes_region = _build_note_region(
                revision_token, sheet, primary_view, main_region, text_instances
            )
            if notes_region:
                child_regions.append(notes_region)
                relations.extend(
                    [
                        _relation("contains_region", main_region_id, notes_region.region_id, notes_region.source_refs),
                        _relation("covers_region", primary_view.view_id, notes_region.region_id, notes_region.source_refs),
                    ]
                )
            detail_result = _build_detail_regions(
                revision_token, sheet, primary_view, main_region, sheet_instances
            )
            child_regions.extend(detail_result["regions"])
            auxiliary_views.extend(detail_result["views"])
            relations.extend(detail_result["relations"])
            view_refs_by_sheet[sheet.sheet_id].extend(view.view_id for view in detail_result["views"])
            marker_result = _build_marker_regions(
                revision_token, sheet, primary_view, main_region, sheet_instances
            )
            child_regions.extend(marker_result["regions"])
            relations.extend(marker_result["relations"])

        regions.extend(child_regions)
        annotation_regions = [*child_regions, main_region]
        for item in text_instances:
            record = item["record"]
            if record["handle"] in table_handles:
                continue
            region = _best_region(item["occurrence"]["bbox"], annotation_regions)
            annotation = _annotation(
                revision_token=revision_token,
                sheet=sheet,
                view=primary_view,
                region=region,
                instance=item,
            )
            annotations.append(annotation)
            relations.append(
                _relation("contains_annotation", region.region_id, annotation.annotation_id, annotation.source_refs)
            )

    return {
        "regions": regions,
        "tables": tables,
        "cells": cells,
        "annotations": annotations,
        "drawing_references": drawing_references,
        "views": auxiliary_views,
        "relations": relations,
        "view_refs_by_sheet": dict(view_refs_by_sheet),
        "directory_sheet_ref": directory_sheet_ref,
    }


def _build_directory_table(
    *,
    revision_token: str,
    sheet: Sheet,
    primary_view: View,
    main_region: Region,
    rows: Sequence[Mapping[str, Any]],
    directory_header: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
    sheet_instances: Sequence[Mapping[str, Any]],
    occurrence_by_handle: Mapping[str, Sequence[Mapping[str, Any]]],
    sheet_by_id: Mapping[str, Sheet],
    directory_targets: Mapping[int, str],
    directory_id: str,
) -> Dict[str, Any]:
    headers = {
        record["text"].strip(): record
        for record in records
        if record.get("dxf") in TEXT_TYPES
        and record.get("text", "").strip() in DIRECTORY_COLUMNS
        and not record.get("owner_handle")
        and record.get("point")
        and main_region.bbox[0] <= record["point"][0] <= main_region.bbox[2]
        and main_region.bbox[1] <= record["point"][1] <= main_region.bbox[3]
    }
    evidence_records = [directory_header, *headers.values()]
    table_evidence_records = [*headers.values()]
    for row in rows:
        evidence_records.extend(row["evidence"])
        table_evidence_records.extend(row["evidence"])
    evidence_handles = {record["handle"] for record in evidence_records}
    table_evidence_handles = {
        record["handle"] for record in table_evidence_records
    }
    evidence_instances = [
        item
        for item in sheet_instances
        if item["record"]["handle"] in evidence_handles
    ]
    table_evidence_instances = [
        item
        for item in sheet_instances
        if item["record"]["handle"] in table_evidence_handles
    ]
    text_bbox = _bbox_union(
        [item["occurrence"]["bbox"] for item in table_evidence_instances]
    )
    window = _expand_bbox(text_bbox, 5000.0, 1500.0)
    grid_instances = [
        item
        for item in sheet_instances
        if item["record"].get("dxf") in LINEWORK_TYPES
        and window[0] <= item["occurrence"]["bbox"][0]
        and window[1] <= item["occurrence"]["bbox"][1]
        and item["occurrence"]["bbox"][2] <= window[2]
        and item["occurrence"]["bbox"][3] <= window[3]
        and (
            _bbox_width(item["occurrence"]["bbox"]) >= _bbox_width(text_bbox) * 0.55
            or _bbox_height(item["occurrence"]["bbox"]) >= _bbox_height(text_bbox) * 0.55
        )
    ]
    table_bbox = _clip_bbox(
        _bbox_union([text_bbox, *[item["occurrence"]["bbox"] for item in grid_instances]]),
        main_region.bbox,
    )
    x_boundaries, y_boundaries = _grid_boundaries(table_bbox, grid_instances)
    header_xs = [
        float(headers[name]["point"][0])
        for name in DIRECTORY_COLUMNS
        if headers.get(name) and headers[name].get("point")
    ]
    if len(header_xs) == len(DIRECTORY_COLUMNS):
        interior_boundaries = []
        for left, right in zip(header_xs, header_xs[1:]):
            candidates = [value for value in x_boundaries if left < value < right]
            if candidates:
                midpoint = (left + right) / 2.0
                interior_boundaries.append(
                    min(candidates, key=lambda value: abs(value - midpoint))
                )
        if len(interior_boundaries) == len(DIRECTORY_COLUMNS) - 1:
            x_boundaries = [
                x_boundaries[0],
                *interior_boundaries,
                x_boundaries[-1],
            ]
    directory_view = View(
        view_id=(
            f"view:{revision_token}:{sheet.drawing_number}:drawing-directory"
        ),
        sheet_ref=sheet.sheet_id,
        name="图纸目录",
        view_type="drawing_directory",
        bbox=table_bbox,
        extent_basis="directory_grid_linework",
        coordinate_frame_ref=sheet.coordinate_frame_ref,
        source_refs=_unique_refs([_source_ref(directory_header), *[_source_ref(record) for record in headers.values()]]),
    )
    region = Region(
        region_id=(
            f"region:{revision_token}:{sheet.drawing_number}:drawing-directory"
        ),
        sheet_ref=sheet.sheet_id,
        view_ref=directory_view.view_id,
        parent_region_ref=main_region.region_id,
        region_type="drawing_directory",
        name="图纸目录",
        bbox=table_bbox,
        bbox_basis="directory_text_and_grid_linework",
        source_occurrence_refs=[
            _occurrence_ref(item["occurrence"], item["record"])
            for item in [*evidence_instances, *grid_instances]
        ],
        source_refs=_unique_refs([_source_ref(record) for record in evidence_records]),
    )
    table_id = (
        f"table:{revision_token}:{sheet.drawing_number}:drawing-directory"
    )
    table_cells: List[TableCell] = []
    column_records = [headers.get(name) for name in DIRECTORY_COLUMNS]
    for column_index, (column_name, record) in enumerate(zip(DIRECTORY_COLUMNS, column_records)):
        table_cells.append(
            TableCell(
                table_cell_id=(
                    f"table-cell:{revision_token}:{sheet.drawing_number}:"
                    f"directory:0:{column_index}"
                ),
                table_ref=table_id,
                row_index=0,
                column_index=column_index,
                column_name=column_name,
                text=column_name,
                bbox=_cell_bbox(x_boundaries, y_boundaries, 0, column_index),
                source_refs=[_source_ref(record)] if record else [],
            )
        )
    row_fields = ("title_record", "discipline_record", "number_record", "format_record", "version_record", "remarks_record")
    for row in rows:
        for column_index, (column_name, field) in enumerate(zip(DIRECTORY_COLUMNS, row_fields)):
            record = row.get(field)
            table_cells.append(
                TableCell(
                    table_cell_id=(
                        f"table-cell:{revision_token}:{sheet.drawing_number}:"
                        f"directory:{row['sequence']}:{column_index}"
                    ),
                    table_ref=table_id,
                    row_index=row["sequence"],
                    column_index=column_index,
                    column_name=column_name,
                    text=record["text"].strip() if record else "",
                    bbox=_cell_bbox(x_boundaries, y_boundaries, row["sequence"], column_index),
                    source_refs=[_source_ref(record)] if record else [],
                )
            )
    table = Table(
        table_id=table_id,
        sheet_ref=sheet.sheet_id,
        view_ref=directory_view.view_id,
        region_ref=region.region_id,
        table_type="drawing_directory",
        title="图纸目录",
        bbox=table_bbox,
        bbox_basis="directory_grid_linework",
        structure_status="structured",
        row_count=1 + len(rows),
        column_count=len(DIRECTORY_COLUMNS),
        cell_refs=[cell.table_cell_id for cell in table_cells],
        source_refs=region.source_refs,
    )
    references: List[DrawingReference] = []
    for row in rows:
        target_id = directory_targets.get(int(row["sequence"]))
        target = sheet_by_id.get(target_id) if target_id else None
        references.append(
            DrawingReference(
                drawing_reference_id=(
                    f"drawing-reference:{revision_token}:{sheet.drawing_number}:"
                    f"{row['number_record']['handle']}"
                ),
                sheet_ref=sheet.sheet_id,
                view_ref=directory_view.view_id,
                region_ref=region.region_id,
                reference_kind="directory_entry",
                raw_text=row["drawing_number"],
                target_drawing_number=row["drawing_number"],
                target_sheet_ref=target.sheet_id if target else None,
                source_refs=[_source_ref(row["number_record"])],
            )
        )
    relations = [
        _relation("has_view", sheet.sheet_id, directory_view.view_id, directory_view.source_refs),
        _relation("contains_region", main_region.region_id, region.region_id, region.source_refs),
        _relation("covers_region", directory_view.view_id, region.region_id, region.source_refs),
        _relation("contains_table", region.region_id, table.table_id, table.source_refs),
        _relation("materializes_directory", table.table_id, directory_id, table.source_refs),
    ]
    relations.extend(
        _relation("has_cell", table.table_id, cell.table_cell_id, cell.source_refs)
        for cell in table_cells
    )
    for reference in references:
        relations.append(
            _relation("has_drawing_reference", region.region_id, reference.drawing_reference_id, reference.source_refs)
        )
        if reference.target_sheet_ref:
            relations.append(
                _relation("references_sheet", reference.drawing_reference_id, reference.target_sheet_ref, reference.source_refs)
            )
    return {
        "regions": [region],
        "tables": [table],
        "cells": table_cells,
        "drawing_references": references,
        "views": [directory_view],
        "relations": relations,
        "source_handles": evidence_handles,
    }


def _build_risk_table(
    *,
    revision_token: str,
    sheet: Sheet,
    view: View,
    main_region: Region,
    text_instances: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    title = _risk_schedule_title(sheet, text_instances)
    risk_texts = [
        item
        for item in text_instances
        if any(token in item["record"]["text"] for token in ("危大工程", "危险性较大", "基坑", "脚手架", "模板工程", "起重吊装"))
    ]
    if not risk_texts:
        risk_texts = list(text_instances)
    bbox = _clip_bbox(
        _expand_bbox(_bbox_union([item["occurrence"]["bbox"] for item in risk_texts]), 500.0, 500.0),
        main_region.bbox,
    )
    region = Region(
        region_id=(
            f"region:{revision_token}:{sheet.drawing_number}:risk-schedule"
        ),
        sheet_ref=sheet.sheet_id,
        view_ref=view.view_id,
        parent_region_ref=main_region.region_id,
        region_type="risk_schedule",
        name=title,
        bbox=bbox,
        bbox_basis="risk_text_occurrence_envelope",
        source_occurrence_refs=[
            _occurrence_ref(item["occurrence"], item["record"]) for item in risk_texts
        ],
        source_refs=_unique_refs([_source_ref(item["record"]) for item in risk_texts]),
    )
    table_id = f"table:{revision_token}:{sheet.drawing_number}:risk-schedule"
    candidate_cells, row_count, column_count = _candidate_cells(
        revision_token, table_id, risk_texts
    )
    table = Table(
        table_id=table_id,
        sheet_ref=sheet.sheet_id,
        view_ref=view.view_id,
        region_ref=region.region_id,
        table_type="risk_schedule",
        title=title,
        bbox=bbox,
        bbox_basis="risk_text_occurrence_envelope",
        structure_status="candidate",
        row_count=row_count,
        column_count=column_count,
        cell_refs=[cell.table_cell_id for cell in candidate_cells],
        source_refs=region.source_refs,
    )
    relations = [
        _relation("contains_region", main_region.region_id, region.region_id, region.source_refs),
        _relation("covers_region", view.view_id, region.region_id, region.source_refs),
        _relation("contains_table", region.region_id, table.table_id, table.source_refs),
    ]
    relations.extend(
        _relation("has_cell", table.table_id, cell.table_cell_id, cell.source_refs)
        for cell in candidate_cells
    )
    return {
        "regions": [region],
        "tables": [table],
        "cells": candidate_cells,
        "relations": relations,
        "source_handles": {item["record"]["handle"] for item in risk_texts},
    }


def _build_candidate_tables(
    *,
    revision_token: str,
    sheet: Sheet,
    view: View,
    main_region: Region,
    instances: Sequence[Mapping[str, Any]],
    skip_handles: set[str],
) -> Dict[str, Any]:
    text_instances = [
        item
        for item in instances
        if item["record"].get("dxf") in TEXT_TYPES
        and item["record"].get("text")
        and item["record"]["handle"] not in skip_handles
    ]
    anchors = [item for item in text_instances if _is_table_title(item["record"]["text"])]
    regions: List[Region] = []
    tables: List[Table] = []
    cells: List[TableCell] = []
    relations: List[DocumentRelation] = []
    source_handles: set[str] = set()
    accepted_bboxes: List[List[float]] = []
    for anchor in anchors:
        bbox = _candidate_bbox(anchor, instances, main_region.bbox, 11000.0, 7000.0)
        if any(_overlap_ratio(bbox, existing) > 0.65 for existing in accepted_bboxes):
            continue
        accepted_bboxes.append(bbox)
        handle = anchor["record"]["handle"]
        region_id = f"region:{revision_token}:{sheet.drawing_number}:table:{handle}"
        title = anchor["record"]["text"].strip()
        region = Region(
            region_id=region_id,
            sheet_ref=sheet.sheet_id,
            view_ref=view.view_id,
            parent_region_ref=main_region.region_id,
            region_type="table_candidate",
            name=title,
            bbox=bbox,
            bbox_basis="table_title_and_nearby_linework",
            source_occurrence_refs=[_occurrence_ref(anchor["occurrence"], anchor["record"])],
            source_refs=[_source_ref(anchor["record"])],
        )
        inside_texts = [item for item in text_instances if _center_in_bbox(item["occurrence"]["bbox"], bbox)]
        table_id = f"table:{revision_token}:{sheet.drawing_number}:{handle}"
        table_cells, row_count, column_count = _candidate_cells(
            revision_token, table_id, inside_texts
        )
        table = Table(
            table_id=table_id,
            sheet_ref=sheet.sheet_id,
            view_ref=view.view_id,
            region_ref=region_id,
            table_type="drawing_table",
            title=title,
            bbox=bbox,
            bbox_basis="table_title_and_nearby_linework",
            structure_status="candidate",
            row_count=row_count,
            column_count=column_count,
            cell_refs=[cell.table_cell_id for cell in table_cells],
            source_refs=_unique_refs([_source_ref(item["record"]) for item in inside_texts]),
        )
        regions.append(region)
        tables.append(table)
        cells.extend(table_cells)
        source_handles.update(item["record"]["handle"] for item in inside_texts)
        relations.extend(
            [
                _relation("contains_region", main_region.region_id, region_id, region.source_refs),
                _relation("covers_region", view.view_id, region_id, region.source_refs),
                _relation("contains_table", region_id, table_id, table.source_refs),
            ]
        )
        relations.extend(
            _relation("has_cell", table_id, cell.table_cell_id, cell.source_refs)
            for cell in table_cells
        )
    return {
        "regions": regions,
        "tables": tables,
        "cells": cells,
        "relations": relations,
        "source_handles": source_handles,
    }


def _build_note_region(
    revision_token: str,
    sheet: Sheet,
    view: View,
    main_region: Region,
    text_instances: Sequence[Mapping[str, Any]],
) -> Optional[Region]:
    anchors = [item for item in text_instances if _is_note_heading(item["record"]["text"])]
    if not anchors:
        return None
    anchor = max(anchors, key=lambda item: _bbox_center(item["occurrence"]["bbox"])[1])
    anchor_bbox = anchor["occurrence"]["bbox"]
    window = _clip_bbox(
        [anchor_bbox[0] - 1000.0, anchor_bbox[1] - 20000.0, anchor_bbox[0] + 19000.0, anchor_bbox[3] + 2000.0],
        main_region.bbox,
    )
    notes = [item for item in text_instances if _center_in_bbox(item["occurrence"]["bbox"], window)]
    if len(notes) < 2:
        return None
    bbox = _clip_bbox(
        _expand_bbox(_bbox_union([item["occurrence"]["bbox"] for item in notes]), 400.0, 400.0),
        main_region.bbox,
    )
    return Region(
        region_id=f"region:{revision_token}:{sheet.drawing_number}:notes",
        sheet_ref=sheet.sheet_id,
        view_ref=view.view_id,
        parent_region_ref=main_region.region_id,
        region_type="notes",
        name=anchor["record"]["text"].strip(),
        bbox=bbox,
        bbox_basis="note_heading_and_text_cluster",
        source_occurrence_refs=[_occurrence_ref(item["occurrence"], item["record"]) for item in notes],
        source_refs=_unique_refs([_source_ref(item["record"]) for item in notes]),
    )


def _build_detail_regions(
    revision_token: str,
    sheet: Sheet,
    primary_view: View,
    main_region: Region,
    instances: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    anchors = [
        item
        for item in instances
        if item["record"].get("dxf") in TEXT_TYPES
        and _is_detail_title(item["record"].get("text", ""))
    ]
    regions: List[Region] = []
    views: List[View] = []
    relations: List[DocumentRelation] = []
    accepted: List[List[float]] = []
    for anchor in anchors:
        bbox = _candidate_bbox(anchor, instances, main_region.bbox, 7500.0, 5500.0)
        if any(_overlap_ratio(bbox, existing) > 0.65 for existing in accepted):
            continue
        accepted.append(bbox)
        handle = anchor["record"]["handle"]
        view_type = "section" if "剖面" in anchor["record"]["text"] else "detail"
        view = View(
            view_id=f"view:{revision_token}:{sheet.drawing_number}:{view_type}:{handle}",
            sheet_ref=sheet.sheet_id,
            name=anchor["record"]["text"].strip(),
            view_type=view_type,
            bbox=bbox,
            extent_basis="detail_title_and_nearby_linework",
            coordinate_frame_ref=sheet.coordinate_frame_ref,
            source_refs=[_source_ref(anchor["record"])],
        )
        region = Region(
            region_id=f"region:{revision_token}:{sheet.drawing_number}:{view_type}:{handle}",
            sheet_ref=sheet.sheet_id,
            view_ref=view.view_id,
            parent_region_ref=main_region.region_id,
            region_type=f"{view_type}_candidate",
            name=view.name,
            bbox=bbox,
            bbox_basis=view.extent_basis,
            source_occurrence_refs=[_occurrence_ref(anchor["occurrence"], anchor["record"])],
            source_refs=view.source_refs,
        )
        views.append(view)
        regions.append(region)
        relations.extend(
            [
                _relation("has_view", sheet.sheet_id, view.view_id, view.source_refs),
                _relation("contains_region", main_region.region_id, region.region_id, region.source_refs),
                _relation("covers_region", view.view_id, region.region_id, region.source_refs),
            ]
        )
    return {"regions": regions, "views": views, "relations": relations}


def _build_marker_regions(
    revision_token: str,
    sheet: Sheet,
    view: View,
    main_region: Region,
    instances: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    regions: List[Region] = []
    relations: List[DocumentRelation] = []
    for item in instances:
        text = item["record"].get("text", "").strip()
        if text not in {"图例", "索引"}:
            continue
        bbox = _candidate_bbox(item, instances, main_region.bbox, 4000.0, 3500.0)
        region_type = "legend" if text == "图例" else "index"
        region = Region(
            region_id=f"region:{revision_token}:{sheet.drawing_number}:{region_type}:{item['record']['handle']}",
            sheet_ref=sheet.sheet_id,
            view_ref=view.view_id,
            parent_region_ref=main_region.region_id,
            region_type=region_type,
            name=text,
            bbox=bbox,
            bbox_basis=f"{region_type}_title_and_nearby_linework",
            source_occurrence_refs=[_occurrence_ref(item["occurrence"], item["record"])],
            source_refs=[_source_ref(item["record"])],
        )
        regions.append(region)
        relations.extend(
            [
                _relation("contains_region", main_region.region_id, region.region_id, region.source_refs),
                _relation("covers_region", view.view_id, region.region_id, region.source_refs),
            ]
        )
    return {"regions": regions, "relations": relations}


def _candidate_cells(
    revision_token: str,
    table_id: str,
    text_instances: Sequence[Mapping[str, Any]],
) -> Tuple[List[TableCell], int, int]:
    ordered = sorted(
        text_instances,
        key=lambda item: (-_bbox_center(item["occurrence"]["bbox"])[1], _bbox_center(item["occurrence"]["bbox"])[0]),
    )
    rows: List[List[Mapping[str, Any]]] = []
    for item in ordered:
        center_y = _bbox_center(item["occurrence"]["bbox"])[1]
        if not rows or abs(center_y - _bbox_center(rows[-1][0]["occurrence"]["bbox"])[1]) > 250.0:
            rows.append([item])
        else:
            rows[-1].append(item)
    cells: List[TableCell] = []
    for row_index, row in enumerate(rows):
        row.sort(key=lambda item: _bbox_center(item["occurrence"]["bbox"])[0])
        for column_index, item in enumerate(row):
            digest = hashlib.sha1(item["occurrence"]["occurrence_path"].encode("utf-8")).hexdigest()[:12]
            cells.append(
                TableCell(
                    table_cell_id=f"table-cell:{revision_token}:{digest}",
                    table_ref=table_id,
                    row_index=row_index,
                    column_index=column_index,
                    column_name=None,
                    text=item["record"]["text"],
                    bbox=list(item["occurrence"]["bbox"]),
                    source_refs=[_source_ref(item["record"])],
                )
            )
    return cells, len(rows), max((len(row) for row in rows), default=0)


def _annotation(
    *,
    revision_token: str,
    sheet: Sheet,
    view: View,
    region: Region,
    instance: Mapping[str, Any],
) -> Annotation:
    record = instance["record"]
    occurrence = instance["occurrence"]
    digest = hashlib.sha1(occurrence["occurrence_path"].encode("utf-8")).hexdigest()[:16]
    return Annotation(
        annotation_id=f"annotation:{revision_token}:{digest}",
        sheet_ref=sheet.sheet_id,
        view_ref=region.view_ref or view.view_id,
        region_ref=region.region_id,
        annotation_type=_annotation_type(record["text"], sheet.title),
        text=record["text"],
        bbox=list(occurrence["bbox"]),
        source_occurrence_ref=_occurrence_ref(occurrence, record),
        source_refs=[_source_ref(record)],
    )


def _sheet_instances(
    *,
    sheet: Sheet,
    main_bbox: Sequence[float],
    title_block: TitleBlock,
    occurrences: Sequence[Mapping[str, Any]],
    records_by_handle: Mapping[str, Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    root_occurrence = _source_occurrence(
        occurrences,
        title_block.insert_ref,
        title_block.frame_bbox or sheet.bbox,
    )
    title_path = str((root_occurrence or {}).get("occurrence_path") or "")
    title_source_handles = {
        str(reference.get("handle") or "")
        for reference in [title_block.insert_ref, *title_block.attribute_refs]
        if reference.get("handle")
    }
    result = []
    for occurrence in occurrences:
        bbox = occurrence.get("bbox")
        handle = occurrence.get("handle", "")
        record = records_by_handle.get(handle)
        if (
            not bbox
            or not record
            or (title_path and _occurrence_in_tree(occurrence, title_path))
            or (not title_path and str(handle) in title_source_handles)
            or not _center_in_bbox(bbox, sheet.bbox or main_bbox)
        ):
            continue
        result.append({"occurrence": occurrence, "record": record})
    return result


def _title_instances(
    text_instances: Sequence[Mapping[str, Any]], title: str
) -> List[Mapping[str, Any]]:
    normalized_title = _normalize_text(title)
    return [
        item
        for item in text_instances
        if _normalize_text(item["record"]["text"]).replace("子", "") == normalized_title.replace("子", "")
    ]


def _contains_source_record(
    instances: Sequence[Mapping[str, Any]],
    record: Mapping[str, Any],
) -> bool:
    handle = record.get("handle")
    return bool(
        handle
        and any(item["record"].get("handle") == handle for item in instances)
    )


def _is_risk_schedule(
    *,
    sheet: Sheet,
    view: View,
    text_instances: Sequence[Mapping[str, Any]],
) -> bool:
    texts = [
        sheet.title,
        view.name,
        *(str(item["record"].get("text") or "") for item in text_instances),
    ]
    compact_texts = [_normalize_text(text) for text in texts if text]
    if any(
        len(text) <= 40
        and ("危大工程" in text or "危险性较大" in text)
        and any(token in text for token in ("清单", "提示", "目录"))
        for text in compact_texts
    ):
        return True
    if view.view_type != "schedule_or_list":
        return False
    field_tokens = ("基坑", "脚手架", "模板支撑", "起重吊装", "拆除工程")
    matched_tokens = {
        token
        for token in field_tokens
        if any(token in text for text in compact_texts)
    }
    return bool(
        any("危险性较大的分部分项工程" in text for text in compact_texts)
        or len(matched_tokens) >= 3
    )


def _risk_schedule_title(
    sheet: Sheet,
    text_instances: Sequence[Mapping[str, Any]],
) -> str:
    candidates = [
        sheet.title,
        *(
            str(item["record"].get("text") or "").strip()
            for item in text_instances
        ),
    ]
    for value in candidates:
        compact = _normalize_text(value)
        if (
            len(compact) <= 40
            and ("危大工程" in compact or "危险性较大" in compact)
            and any(token in compact for token in ("清单", "提示", "目录"))
        ):
            return value.strip()
    return sheet.title


def _discovered_notes_title(
    text_instances: Sequence[Mapping[str, Any]],
    sheet_title: str,
) -> str:
    candidates = [
        str(item["record"].get("text") or "").strip()
        for item in text_instances
        if "说明" in str(item["record"].get("text") or "")
        and len(_normalize_text(str(item["record"].get("text") or ""))) <= 40
    ]
    if candidates:
        return min(
            candidates,
            key=lambda value: (
                0 if "总说明" in _normalize_text(value) else 1,
                len(_normalize_text(value)),
            ),
        )
    title_parts = re.split(r"[,，、]", sheet_title)
    return next((part.strip() for part in title_parts if "说明" in part), sheet_title)


def _main_region_type(
    view_type: str,
    *,
    has_directory: bool,
    has_risk_schedule: bool,
) -> str:
    if has_directory:
        return "sheet_content"
    if has_risk_schedule:
        return "risk_schedule"
    if view_type == "general_notes":
        return "notes"
    if view_type == "schedule_or_list":
        return "schedule"
    return "main_plan"


def _is_table_title(text: str) -> bool:
    compact = _normalize_text(text)
    if len(compact) > 40 or any(token in compact for token in ("下表", "表示", "表面")):
        return False
    return bool(
        re.search(r"^(?:表\d|.*(?:配筋表|腰筋表|层高表|抗压表))", compact)
    )


def _is_note_heading(text: str) -> bool:
    compact = _normalize_text(text)
    return bool(re.search(r"^(?:附注|说明|方桩说明)[:：]?$", compact))


def _is_detail_title(text: str) -> bool:
    compact = _normalize_text(text)
    return len(compact) <= 30 and any(token in compact for token in ("详图", "大样", "剖面")) and "详见" not in compact


def _annotation_type(text: str, sheet_title: str) -> str:
    compact = _normalize_text(text)
    if compact.replace("子", "") == _normalize_text(sheet_title).replace("子", ""):
        return "view_title"
    if compact in {"图例", "索引"}:
        return "legend_or_index_title"
    if _is_detail_title(text):
        return "detail_title"
    if _is_note_heading(text):
        return "note_heading"
    if "详见" in compact or "图集" in compact:
        return "reference_note"
    if re.match(r"^\d+(?:\.\d+)*[.、]", compact):
        return "numbered_note"
    return "text_annotation"


def _candidate_bbox(
    anchor: Mapping[str, Any],
    instances: Sequence[Mapping[str, Any]],
    main_bbox: Sequence[float],
    expand_x: float,
    expand_y: float,
) -> List[float]:
    anchor_bbox = anchor["occurrence"]["bbox"]
    window = _clip_bbox(_expand_bbox(anchor_bbox, expand_x, expand_y), main_bbox)
    nearby = [
        item["occurrence"]["bbox"]
        for item in instances
        if _center_in_bbox(item["occurrence"]["bbox"], window)
        and (
            item["record"].get("dxf") in TEXT_TYPES
            or (
                item["record"].get("dxf") in LINEWORK_TYPES
                and _bbox_width(item["occurrence"]["bbox"]) <= _bbox_width(window)
                and _bbox_height(item["occurrence"]["bbox"]) <= _bbox_height(window)
            )
        )
    ]
    return _clip_bbox(_bbox_union([anchor_bbox, *nearby]), main_bbox)


def _best_region(bbox: Sequence[float], regions: Sequence[Region]) -> Region:
    matches = [region for region in regions if _center_in_bbox(bbox, region.bbox)]
    return min(matches, key=lambda region: _bbox_area(region.bbox)) if matches else regions[-1]


def _grid_boundaries(
    table_bbox: Sequence[float], grid_instances: Sequence[Mapping[str, Any]]
) -> Tuple[List[float], List[float]]:
    width = _bbox_width(table_bbox)
    height = _bbox_height(table_bbox)
    xs = [table_bbox[0], table_bbox[2]]
    ys = [table_bbox[1], table_bbox[3]]
    for item in grid_instances:
        bbox = item["occurrence"]["bbox"]
        if _bbox_width(bbox) <= max(100.0, width * 0.01) and _bbox_height(bbox) >= height * 0.70:
            xs.append(_bbox_center(bbox)[0])
        if _bbox_height(bbox) <= max(100.0, height * 0.01) and _bbox_width(bbox) >= width * 0.70:
            ys.append(_bbox_center(bbox)[1])
    return _unique_numbers(xs, 120.0), _unique_numbers(ys, 120.0)


def _cell_bbox(
    xs: Sequence[float], ys: Sequence[float], row_index: int, column_index: int
) -> List[float]:
    if len(xs) < len(DIRECTORY_COLUMNS) + 1 or len(ys) < 14:
        return [xs[0], ys[0], xs[-1], ys[-1]]
    low_index = len(ys) - row_index - 2
    return [xs[column_index], ys[low_index], xs[column_index + 1], ys[low_index + 1]]


def _unique_numbers(values: Sequence[float], tolerance: float) -> List[float]:
    result: List[float] = []
    for value in sorted(values):
        if not result or abs(value - result[-1]) > tolerance:
            result.append(float(value))
    return result


def _source_ref(record: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    if not record:
        return {}
    return {
        key: record[key]
        for key in ("source_record_id", "handle", "raw_ref")
        if record.get(key) is not None
    }


def _occurrence_ref(
    occurrence: Mapping[str, Any], record: Optional[Mapping[str, Any]]
) -> Dict[str, Any]:
    result = {
        "occurrence_path": occurrence.get("occurrence_path"),
        "source_record_id": record.get("source_record_id") if record else None,
        "handle": occurrence.get("handle"),
        "bbox": occurrence.get("bbox"),
    }
    return {key: value for key, value in result.items() if value is not None}


def _source_occurrence(
    occurrences: Sequence[Mapping[str, Any]],
    source_ref: Mapping[str, Any],
    expected_bbox: Optional[Sequence[float]],
) -> Optional[Mapping[str, Any]]:
    handle = str(source_ref.get("handle") or "")
    candidates = [
        occurrence
        for occurrence in occurrences
        if handle
        and str(occurrence.get("handle") or "") == handle
        and occurrence.get("occurrence_path")
        and occurrence.get("bbox")
    ]
    if not candidates:
        return None
    if expected_bbox:
        return min(
            candidates,
            key=lambda occurrence: (
                0 if _same_bbox(occurrence["bbox"], expected_bbox) else 1,
                sum(
                    abs(float(actual) - float(expected))
                    for actual, expected in zip(occurrence["bbox"], expected_bbox)
                ),
                str(occurrence.get("occurrence_path") or ""),
            ),
        )
    return min(
        candidates,
        key=lambda occurrence: (
            str(occurrence.get("occurrence_path") or "").count("/"),
            str(occurrence.get("occurrence_path") or ""),
        ),
    )


def _occurrence_in_tree(occurrence: Mapping[str, Any], root_path: str) -> bool:
    path = str(occurrence.get("occurrence_path") or "")
    return bool(root_path and (path == root_path or path.startswith(root_path + "/")))


def _unique_refs(values: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    seen = set()
    for value in values:
        if not value:
            continue
        key = value.get("source_record_id") or value.get("handle")
        if key and key not in seen:
            seen.add(key)
            result.append(dict(value))
    return result


def _relation(
    relation_type: str,
    source: str,
    target: str,
    evidence: Iterable[Mapping[str, Any]] = (),
) -> DocumentRelation:
    digest = hashlib.sha1(f"{relation_type}|{source}|{target}".encode("utf-8")).hexdigest()[:20]
    return DocumentRelation(
        relation_id=f"document-relation:{digest}",
        relation_type=relation_type,
        source_ref=source,
        target_ref=target,
        evidence_refs=[dict(item) for item in evidence],
    )


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", "", value).replace("~", "-").replace("～", "-")


def _same_bbox(a: Sequence[float], b: Sequence[float], tolerance: float = 1.0) -> bool:
    return all(abs(float(x) - float(y)) <= tolerance for x, y in zip(a, b))


def _bbox_contained(
    bbox: Sequence[float], container: Sequence[float], tolerance: float = 1.0
) -> bool:
    return (
        bbox[0] >= container[0] - tolerance
        and bbox[1] >= container[1] - tolerance
        and bbox[2] <= container[2] + tolerance
        and bbox[3] <= container[3] + tolerance
    )


def _bbox_center(bbox: Sequence[float]) -> Tuple[float, float]:
    return ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)


def _bbox_width(bbox: Sequence[float]) -> float:
    return max(0.0, bbox[2] - bbox[0])


def _bbox_height(bbox: Sequence[float]) -> float:
    return max(0.0, bbox[3] - bbox[1])


def _bbox_area(bbox: Sequence[float]) -> float:
    return _bbox_width(bbox) * _bbox_height(bbox)


def _bbox_union(values: Sequence[Sequence[float]]) -> List[float]:
    valid = [value for value in values if value]
    return [
        min(value[0] for value in valid),
        min(value[1] for value in valid),
        max(value[2] for value in valid),
        max(value[3] for value in valid),
    ]


def _expand_bbox(bbox: Sequence[float], x: float, y: float) -> List[float]:
    return [bbox[0] - x, bbox[1] - y, bbox[2] + x, bbox[3] + y]


def _clip_bbox(bbox: Sequence[float], clip: Sequence[float]) -> List[float]:
    return [
        max(bbox[0], clip[0]),
        max(bbox[1], clip[1]),
        min(bbox[2], clip[2]),
        min(bbox[3], clip[3]),
    ]


def _center_in_bbox(bbox: Sequence[float], container: Sequence[float]) -> bool:
    x, y = _bbox_center(bbox)
    return container[0] <= x <= container[2] and container[1] <= y <= container[3]


def _bbox_intersects(a: Sequence[float], b: Sequence[float]) -> bool:
    return not (a[2] < b[0] or a[0] > b[2] or a[3] < b[1] or a[1] > b[3])


def _overlap_ratio(a: Sequence[float], b: Sequence[float]) -> float:
    intersection = [max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])]
    area = _bbox_area(intersection) if intersection[2] >= intersection[0] and intersection[3] >= intersection[1] else 0.0
    return area / max(1.0, min(_bbox_area(a), _bbox_area(b)))
