"""Stable reference-oriented access to a materialized document graph."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Sequence


SCHEMA_VERSION = "0.1.0"
OBJECT_ID_KEYS = {
    "DrawingSet": "drawing_set_id",
    "DrawingDirectory": "drawing_directory_id",
    "DeclaredSheet": "declared_sheet_id",
    "TitleBlockTemplate": "title_block_template_id",
    "TitleBlock": "title_block_id",
    "Sheet": "sheet_id",
    "View": "view_id",
    "Region": "region_id",
    "Table": "table_id",
    "TableCell": "table_cell_id",
    "Annotation": "annotation_id",
    "DrawingReference": "drawing_reference_id",
    "TableObservation": "observation_id",
    "FieldObservation": "observation_id",
    "ColumnTypeObservation": "observation_id",
    "ScopeRuleObservation": "observation_id",
    "MaterialAssertion": "assertion_id",
    "ColumnTypeBindingCandidate": "candidate_id",
    "MaterialAssertionCandidate": "candidate_id",
    "NoteSectionObservation": "observation_id",
    "NoteItemObservation": "observation_id",
    "SpecificationRuleCandidate": "rule_candidate_id",
}


class DocumentAccess:
    """Read one document package without expanding referenced objects."""

    def __init__(self, documents_dir: str | Path) -> None:
        self.documents_dir = Path(documents_dir).expanduser().resolve()
        self.manifest = _read_json(self.documents_dir / "manifest.json")
        self.documents = list(_read_jsonl(self.documents_dir / "documents.jsonl"))
        outputs = self.manifest.get("outputs") or {}
        for output_name in (
            "table_observations",
            "field_observations",
            "semantic_observations",
            "document_assertions",
            "semantic_candidates",
            "note_sections",
            "note_items",
            "specification_rule_candidates",
        ):
            file_name = outputs.get(output_name)
            if file_name and (self.documents_dir / str(file_name)).is_file():
                self.documents.extend(
                    _read_jsonl(self.documents_dir / str(file_name))
                )
        self.by_type: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self.by_id: Dict[str, Dict[str, Any]] = {}
        for record in self.documents:
            object_type = str(record.get("object_type") or "Unknown")
            self.by_type[object_type].append(record)
            object_ref = _object_ref(record)
            if object_ref:
                self.by_id[object_ref] = record
        self.sheets_by_number = {}
        for record in self.by_type.get("Sheet", []):
            number = str(record.get("drawing_number") or "").upper()
            if number and number not in self.sheets_by_number:
                self.sheets_by_number[number] = record

    def list_sheets(self) -> List[Dict[str, Any]]:
        return [
            _project(
                record,
                "drawing_number",
                "title",
                "discipline",
                "scale",
                "view_refs",
            )
            for record in sorted(
                self.by_type.get("Sheet", []),
                key=lambda item: str(item.get("drawing_number") or ""),
            )
        ]

    def get_sheet(self, drawing_number_or_id: str) -> Dict[str, Any]:
        record = self.sheets_by_number.get(drawing_number_or_id.upper())
        if record is None:
            record = self._get_typed(drawing_number_or_id, "Sheet")
        return dict(record)

    def list_views(
        self,
        *,
        drawing_number: str | None = None,
        sheet_ref: str | None = None,
    ) -> List[Dict[str, Any]]:
        sheet_ref = self._sheet_ref(drawing_number, sheet_ref)
        return self._list_by_sheet(
            "View",
            sheet_ref,
            ("name", "view_type", "bbox", "coordinate_frame_ref"),
        )

    def list_regions(
        self,
        *,
        drawing_number: str | None = None,
        sheet_ref: str | None = None,
    ) -> List[Dict[str, Any]]:
        sheet_ref = self._sheet_ref(drawing_number, sheet_ref)
        return self._list_by_sheet(
            "Region",
            sheet_ref,
            ("name", "region_type", "view_ref", "parent_region_ref", "bbox"),
        )

    def list_tables(
        self,
        *,
        drawing_number: str | None = None,
        sheet_ref: str | None = None,
    ) -> List[Dict[str, Any]]:
        sheet_ref = self._sheet_ref(drawing_number, sheet_ref)
        return self._list_by_sheet(
            "Table",
            sheet_ref,
            (
                "title",
                "table_type",
                "view_ref",
                "region_ref",
                "row_count",
                "column_count",
                "structure_status",
            ),
        )

    def get_table(self, table_ref: str) -> Dict[str, Any]:
        table = self._get_typed(table_ref, "Table")
        cells = [
            record
            for record in self.by_type.get("TableCell", [])
            if record.get("table_ref") == table_ref
        ]
        rows: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
        for cell in sorted(
            cells,
            key=lambda item: (
                int(item.get("row_index", 0)),
                int(item.get("column_index", 0)),
            ),
        ):
            rows[int(cell.get("row_index", 0))].append(
                _project(
                    cell,
                    "table_ref",
                    "row_index",
                    "column_index",
                    "column_name",
                    "text",
                    "bbox",
                )
            )
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "TableQueryResult",
            "object_ref": table_ref,
            "table": dict(table),
            "rows": [
                {"row_index": row_index, "cells": row_cells}
                for row_index, row_cells in sorted(rows.items())
            ],
            "source_refs": list(table.get("source_refs") or []),
        }

    def get_drawing_directory(self) -> Dict[str, Any]:
        records = self.by_type.get("DrawingDirectory", [])
        if not records:
            raise KeyError("DrawingDirectory")
        return dict(records[0])

    def list_annotations(
        self,
        *,
        drawing_number: str | None = None,
        sheet_ref: str | None = None,
    ) -> List[Dict[str, Any]]:
        sheet_ref = self._sheet_ref(drawing_number, sheet_ref)
        return self._list_by_sheet(
            "Annotation",
            sheet_ref,
            ("annotation_type", "text", "view_ref", "region_ref", "bbox"),
        )

    def list_drawing_references(
        self,
        *,
        drawing_number: str | None = None,
        sheet_ref: str | None = None,
    ) -> List[Dict[str, Any]]:
        sheet_ref = self._sheet_ref(drawing_number, sheet_ref)
        return self._list_by_sheet(
            "DrawingReference",
            sheet_ref,
            (
                "reference_kind",
                "raw_text",
                "target_drawing_number",
                "target_sheet_ref",
                "view_ref",
                "region_ref",
            ),
        )

    def get_object(self, object_id: str) -> Dict[str, Any]:
        record = self.by_id.get(object_id)
        if record is None:
            raise KeyError(object_id)
        return dict(record)

    def list_unresolved_semantic_candidates(self) -> List[Dict[str, Any]]:
        return [
            record
            for object_type in (
                "ColumnTypeBindingCandidate",
                "MaterialAssertionCandidate",
            )
            for record in self.by_type.get(object_type, [])
            if record.get("selection_status") == "unresolved"
        ]

    def list_semantic_objects(
        self,
        *,
        drawing_number: str | None = None,
        object_type: str | None = None,
    ) -> List[Dict[str, Any]]:
        semantic_types = (
            "TableObservation",
            "FieldObservation",
            "ColumnTypeObservation",
            "ScopeRuleObservation",
            "MaterialAssertion",
            "ColumnTypeBindingCandidate",
            "MaterialAssertionCandidate",
        )
        selected_types = (object_type,) if object_type else semantic_types
        records = [
            record
            for selected_type in selected_types
            for record in self.by_type.get(selected_type, [])
        ]
        if drawing_number is not None:
            requested = drawing_number.upper()
            records = [
                record
                for record in records
                if str(
                    (record.get("document_context") or {}).get("drawing_number")
                    or ""
                ).upper()
                == requested
            ]
        return [
            _project(
                record,
                "status",
                "selection_status",
                "document_context",
                "table_ref",
                "table_observation_ref",
                "source_table_observation_ref",
                "profile",
                "scope_raw",
                "parsed_scope",
                "predicate",
                "value",
                "applicability",
                "reason_code",
            )
            for record in records
        ]

    def list_note_sections(
        self,
        *,
        drawing_number: str | None = None,
    ) -> List[Dict[str, Any]]:
        records = self._list_note_records(
            "NoteSectionObservation",
            drawing_number=drawing_number,
        )
        return [
            _project(
                record,
                "status",
                "document_context",
                "title_raw",
                "hierarchy",
                "bbox",
                "uncertainty_status",
            )
            for record in records
        ]

    def list_note_items(
        self,
        *,
        drawing_number: str | None = None,
        section_ref: str | None = None,
    ) -> List[Dict[str, Any]]:
        records = self._list_note_records(
            "NoteItemObservation",
            drawing_number=drawing_number,
        )
        if section_ref is not None:
            records = [
                record
                for record in records
                if record.get("section_ref") == section_ref
            ]
        return [
            _project(
                record,
                "status",
                "section_ref",
                "document_context",
                "item_role",
                "original_text",
                "hierarchy",
                "applicability_scope_raw",
                "bbox",
                "uncertainty_status",
            )
            for record in records
        ]

    def list_specification_rule_candidates(
        self,
        *,
        drawing_number: str | None = None,
        rule_type: str | None = None,
    ) -> List[Dict[str, Any]]:
        records = self._list_note_records(
            "SpecificationRuleCandidate",
            drawing_number=drawing_number,
        )
        if rule_type is not None:
            records = [
                record
                for record in records
                if rule_type in (record.get("candidate_rule_types") or [])
            ]
        return [
            _project(
                record,
                "note_item_ref",
                "document_context",
                "original_text",
                "hierarchy",
                "applicability_scope_raw",
                "primary_candidate_rule_type",
                "candidate_rule_types",
                "status",
                "uncertainty_status",
            )
            for record in records
        ]

    def query_catalog(self) -> Dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "DocumentQueryCatalog",
            "artifact_revision_id": self.manifest.get("artifact_revision_id"),
            "package_ref": "manifest.json",
            "object_counts": {
                object_type: len(records)
                for object_type, records in sorted(self.by_type.items())
            },
            "available_queries": [
                {
                    "name": "list_sheets",
                    "parameters": [],
                    "returns": "Sheet references with source_refs",
                },
                {
                    "name": "get_sheet",
                    "parameters": ["drawing_number_or_id"],
                    "returns": "one Sheet",
                },
                {
                    "name": "list_views",
                    "parameters": ["drawing_number?", "sheet_ref?"],
                    "returns": "View references with source_refs",
                },
                {
                    "name": "list_regions",
                    "parameters": ["drawing_number?", "sheet_ref?"],
                    "returns": "Region references with source_refs",
                },
                {
                    "name": "list_tables",
                    "parameters": ["drawing_number?", "sheet_ref?"],
                    "returns": "Table references with source_refs",
                },
                {
                    "name": "get_table",
                    "parameters": ["table_ref"],
                    "returns": "one Table and row-oriented TableCell references",
                },
                {
                    "name": "get_drawing_directory",
                    "parameters": [],
                    "returns": "one DrawingDirectory",
                },
                {
                    "name": "list_annotations",
                    "parameters": ["drawing_number?", "sheet_ref?"],
                    "returns": "Annotation references with source_refs",
                },
                {
                    "name": "list_drawing_references",
                    "parameters": ["drawing_number?", "sheet_ref?"],
                    "returns": "DrawingReference records with source_refs",
                },
                {
                    "name": "get_object",
                    "parameters": ["object_id"],
                    "returns": "one document object",
                },
                {
                    "name": "list_unresolved_semantic_candidates",
                    "parameters": [],
                    "returns": "unresolved semantic candidate references",
                },
                {
                    "name": "list_semantic_objects",
                    "parameters": ["drawing_number?", "object_type?"],
                    "returns": "formal table, field, schedule, scope, assertion, and candidate objects",
                },
                {
                    "name": "list_note_sections",
                    "parameters": ["drawing_number?"],
                    "returns": "note-section observations with explicit hierarchy",
                },
                {
                    "name": "list_note_items",
                    "parameters": ["drawing_number?", "section_ref?"],
                    "returns": "note-item observations with original text",
                },
                {
                    "name": "list_specification_rule_candidates",
                    "parameters": ["drawing_number?", "rule_type?"],
                    "returns": "unresolved specification-rule candidates",
                },
            ],
        }

    def write_query_catalog(self, output_path: str | Path | None = None) -> Dict[str, Any]:
        catalog = self.query_catalog()
        destination = (
            Path(output_path).expanduser().resolve()
            if output_path is not None
            else self.documents_dir / "query_catalog.json"
        )
        destination.write_text(
            json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return catalog

    def _get_typed(self, object_id: str, object_type: str) -> Dict[str, Any]:
        record = self.by_id.get(object_id)
        if record is None or record.get("object_type") != object_type:
            raise KeyError(object_id)
        return record

    def _sheet_ref(
        self,
        drawing_number: str | None,
        sheet_ref: str | None,
    ) -> str | None:
        if drawing_number is None:
            return sheet_ref
        sheet = self.get_sheet(drawing_number)
        resolved = str(sheet["sheet_id"])
        if sheet_ref is not None and sheet_ref != resolved:
            raise ValueError("drawing_number and sheet_ref identify different Sheets")
        return resolved

    def _list_by_sheet(
        self,
        object_type: str,
        sheet_ref: str | None,
        fields: Sequence[str],
    ) -> List[Dict[str, Any]]:
        records = self.by_type.get(object_type, [])
        if sheet_ref is not None:
            records = [record for record in records if record.get("sheet_ref") == sheet_ref]
        return [_project(record, *fields) for record in records]

    def _list_note_records(
        self,
        object_type: str,
        *,
        drawing_number: str | None,
    ) -> List[Dict[str, Any]]:
        records = self.by_type.get(object_type, [])
        if drawing_number is not None:
            requested = drawing_number.upper()
            records = [
                record
                for record in records
                if str(
                    (record.get("document_context") or {}).get("drawing_number")
                    or ""
                ).upper()
                == requested
            ]
        return records


def _object_ref(record: Mapping[str, Any]) -> str | None:
    key = OBJECT_ID_KEYS.get(str(record.get("object_type") or ""))
    value = record.get(key) if key else None
    return str(value) if value else None


def _project(record: Mapping[str, Any], *fields: str) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "object_type": record.get("object_type"),
        "object_ref": _object_ref(record),
    }
    for field in fields:
        if field in record:
            result[field] = record[field]
    result["source_refs"] = list(record.get("source_refs") or [])
    return result


def _read_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


from cdm_ir.core.io import iter_jsonl_strict as _read_jsonl  # noqa: E402（IO 收敛到 core）
