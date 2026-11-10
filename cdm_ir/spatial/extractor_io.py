"""提取器共用的说明页跳过；读写与修订指纹已收口到 cdm_ir.core。

本模块保留同名转发，避免同时改动所有调用方；新代码请直接引 core。
"""

from __future__ import annotations

from typing import Any, Mapping

from cdm_ir.core.io import read_jsonl, write_json, write_jsonl
from cdm_ir.core.revision import revision_key

# 旧 sheet context（无 geometry_channel 字段）的回退词表——是历史行为的
# 冻结快照，不是活映射；活映射在 cdm_ir/documents/channels.py，禁止在这里
# 追加图种。测试图基线依赖该回退产生与既往完全一致的跳页决策。
SKIP_VIEW_TYPES = {"general_notes", "schedule_or_list", "drawing_directory"}
SKIP_CATEGORIES = {"general_notes", "schedule", "notes_and_directory"}
# 轴提取器会按题名跳这些图种；尺寸通道必须仍吃原生 DIMENSION。
KEEP_DIMENSION_TITLE_MARKERS = ("详图", "束形", "剖面", "大样", "节点")


def notes_skip_reason(context: Mapping[str, Any]) -> str | None:
    """几何通道分流：geometry_channel 为 False 才跳，reason 写明图种。

    分流决策在 L2 落进 SheetContext（映射表见 documents/channels.py），
    这里只消费字段。系统图 / 总说明 / 材料表等 reading_channel 页在此
    跳过几何提取，但它们在阅读通道有归宿，不是静默丢弃。
    旧 sheet context 缺分流字段时回退到冻结词表与旧 reason，行为不变。
    详图、剖面、大样、节点、束形即使题名带这些字，也不在此跳——
    轴提取器的 skipped_detail 不得套过来。
    """

    geometry_channel = context.get("geometry_channel")
    if geometry_channel is None:
        view_type = str(context.get("view_type") or "")
        category = str(context.get("sheet_category") or "")
        if view_type in SKIP_VIEW_TYPES or category in SKIP_CATEGORIES:
            return "skipped_view_type"
        return None
    if bool(geometry_channel):
        return None
    kind = str(
        context.get("view_type") or context.get("sheet_category") or "unknown"
    )
    return f"skipped_non_geometry:{kind}"


__all__ = [
    "KEEP_DIMENSION_TITLE_MARKERS",
    "SKIP_CATEGORIES",
    "SKIP_VIEW_TYPES",
    "notes_skip_reason",
    "read_jsonl",
    "revision_key",
    "write_json",
    "write_jsonl",
]
