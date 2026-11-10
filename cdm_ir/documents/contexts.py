"""图纸语境（SheetContext）的公开加载入口。

原是 observations/builder 的私有函数，三个提取器都在越权引用；
升格为 documents 的公开 API：优先读 sheet_contexts.jsonl（语义分区
产物），缺失时从 documents.jsonl 现场合成最小语境。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.io import read_jsonl


def load_sheet_contexts(documents_dir: Path) -> list[dict[str, Any]]:
    sheet_contexts_path = documents_dir / "sheet_contexts.jsonl"
    if sheet_contexts_path.is_file():
        return [
            record
            for record in read_jsonl(sheet_contexts_path)
            if record.get("object_type") == "SheetContext"
        ]
    return sheet_contexts_from_documents(documents_dir / "documents.jsonl")


def sheet_contexts_from_documents(path: Path) -> list[dict[str, Any]]:
    records = read_jsonl(path)
    sheets = [record for record in records if record.get("object_type") == "Sheet"]
    views = {
        record["view_id"]: record
        for record in records
        if record.get("object_type") == "View"
    }
    contexts: list[dict[str, Any]] = []
    for sheet in sheets:
        view_id = (sheet.get("view_refs") or [None])[0]
        view = views.get(view_id, {})
        contexts.append(
            {
                "schema_version": "0.1.0",
                "object_type": "SheetContext",
                "sheet_context_id": str(sheet["sheet_id"]).replace(
                    "sheet:", "sheet-context:", 1
                ),
                "sheet_id": sheet["sheet_id"],
                "view_id": view_id,
                "drawing_number": sheet["drawing_number"],
                "title_block_drawing_number": sheet.get("title_block_drawing_number"),
                "original_title": sheet.get("title"),
                "normalized_title": sheet.get("title"),
                "discipline": sheet.get("discipline"),
                "sheet_category": "unknown",
                "view_type": view.get("view_type", "unknown"),
                "level_scope_raw": None,
                "scale": sheet.get("scale"),
                "plot_scale": sheet.get("plot_scale"),
                "bbox": sheet.get("bbox") or view.get("bbox") or [],
                "coordinate_frame_ref": (
                    view.get("coordinate_frame_ref")
                    or sheet.get("coordinate_frame_ref")
                ),
                "source_refs": merge_source_refs(
                    sheet.get("source_refs") or [],
                    view.get("source_refs") or [],
                ),
            }
        )
    return contexts


def merge_source_refs(
    first: Sequence[Mapping[str, Any]],
    second: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    merged: dict[str, Mapping[str, Any]] = {}
    for item in [*first, *second]:
        source_record_id = item.get("source_record_id")
        if source_record_id:
            merged[str(source_record_id)] = item
    return list(merged.values())
