#!/usr/bin/env python3
"""Query one materialized CDM-IR document graph."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DOCUMENTS_DIR = PROJECT_ROOT / "outputs" / "测试图" / "documents"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.documents import DocumentAccess


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--documents-dir", type=Path, default=DEFAULT_DOCUMENTS_DIR)
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("list-sheets")
    get_sheet = commands.add_parser("get-sheet")
    get_sheet.add_argument("drawing_number_or_id")

    for name in (
        "list-views",
        "list-regions",
        "list-tables",
        "list-annotations",
        "list-drawing-references",
    ):
        command = commands.add_parser(name)
        command.add_argument("--drawing-number")
        command.add_argument("--sheet-ref")

    get_table = commands.add_parser("get-table")
    get_table.add_argument("table_ref")
    commands.add_parser("get-drawing-directory")
    get_object = commands.add_parser("get-object")
    get_object.add_argument("object_id")
    commands.add_parser("list-unresolved-semantic-candidates")
    note_sections = commands.add_parser("list-note-sections")
    note_sections.add_argument("--drawing-number")
    note_items = commands.add_parser("list-note-items")
    note_items.add_argument("--drawing-number")
    note_items.add_argument("--section-ref")
    rule_candidates = commands.add_parser(
        "list-specification-rule-candidates"
    )
    rule_candidates.add_argument("--drawing-number")
    rule_candidates.add_argument("--rule-type")
    write_catalog = commands.add_parser("write-query-catalog")
    write_catalog.add_argument("--output", type=Path)

    arguments = parser.parse_args()
    access = DocumentAccess(arguments.documents_dir)
    result = _dispatch(access, arguments)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _dispatch(access: DocumentAccess, arguments: argparse.Namespace) -> Any:
    command = arguments.command
    if command == "list-sheets":
        return access.list_sheets()
    if command == "get-sheet":
        return access.get_sheet(arguments.drawing_number_or_id)
    if command == "list-views":
        return access.list_views(
            drawing_number=arguments.drawing_number,
            sheet_ref=arguments.sheet_ref,
        )
    if command == "list-regions":
        return access.list_regions(
            drawing_number=arguments.drawing_number,
            sheet_ref=arguments.sheet_ref,
        )
    if command == "list-tables":
        return access.list_tables(
            drawing_number=arguments.drawing_number,
            sheet_ref=arguments.sheet_ref,
        )
    if command == "get-table":
        return access.get_table(arguments.table_ref)
    if command == "get-drawing-directory":
        return access.get_drawing_directory()
    if command == "list-annotations":
        return access.list_annotations(
            drawing_number=arguments.drawing_number,
            sheet_ref=arguments.sheet_ref,
        )
    if command == "list-drawing-references":
        return access.list_drawing_references(
            drawing_number=arguments.drawing_number,
            sheet_ref=arguments.sheet_ref,
        )
    if command == "get-object":
        return access.get_object(arguments.object_id)
    if command == "list-unresolved-semantic-candidates":
        return access.list_unresolved_semantic_candidates()
    if command == "list-note-sections":
        return access.list_note_sections(
            drawing_number=arguments.drawing_number,
        )
    if command == "list-note-items":
        return access.list_note_items(
            drawing_number=arguments.drawing_number,
            section_ref=arguments.section_ref,
        )
    if command == "list-specification-rule-candidates":
        return access.list_specification_rule_candidates(
            drawing_number=arguments.drawing_number,
            rule_type=arguments.rule_type,
        )
    if command == "write-query-catalog":
        return access.write_query_catalog(arguments.output)
    raise ValueError(command)


if __name__ == "__main__":
    raise SystemExit(main())
