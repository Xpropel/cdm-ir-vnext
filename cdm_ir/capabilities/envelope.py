"""LLM-visible tool result envelope. Contract: docs/vnext/tool-envelope-blueprint.md."""

from __future__ import annotations

import json
from typing import Any, Mapping

from cdm_ir.spatial.axis_geometry import bbox as bbox4


STATUSES = ("ok", "empty", "truncated", "error")
ERROR_CODES = (
    "invalid_args",
    "not_found",
    "scope_denied",
    "precondition_missing",
    "not_enabled",
    "not_authorized",
    "repeated_identical_call",
    "result_size_exceeded",
    "timeout",
    "internal",
)
SUMMARY_MAX = 120
# A cad_text title runs to several KB. Fact cards clip it unless it is the only
# full copy (ground.expand keeps label / text / mark whole).
CARD_TITLE_MAX = 200
HINT_LIMIT = 3
FORBIDDEN_DATA_KEYS = frozenset({"png_url", "file_path", "traceback", "filePath"})
HASH_KEYS = frozenset({
    "content_hash", "source_revision_hash", "session_ref",
    "invoked_by_action", "permission_header_hash", "input_hash",
})
LIVE_EXTRACT = frozenset({
    "extract.axis_grid",
    "extract.sheet_census",
    "extract.region_extractor",
    "extract.title_block_extractor",
    "extract.annotation_object_end",
    "extract.pingfa_beam_mark",
    "extract.storey_elevation_system",
    "extract.column_schedule_table",
    "extract.door_window_schedule_extractor",
    "extract.section_index_reconcile",
    "extract.column_extractor",
    "extract.slab_extractor",
})

ENVELOPE_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": True,
    "required": [
        "ok", "status", "capability_id", "summary", "data", "counts",
        "refs", "page", "warnings", "next_hints", "error",
    ],
    "properties": {
        "ok": {"type": "boolean"},
        "status": {"type": "string", "enum": list(STATUSES)},
        "capability_id": {"type": "string"},
        "summary": {"type": "string", "minLength": 1},
        "data": {"type": ["object", "null"]},
        "counts": {
            "type": "object",
            "properties": {
                "total": {"type": "integer", "minimum": 0},
                "returned": {"type": "integer", "minimum": 0},
                "truncated": {"type": "boolean"},
            },
            "required": ["returned", "truncated"],
        },
        "refs": {
            "type": "object",
            "required": ["facts", "derivations", "artifacts", "objects", "drafts"],
            "properties": {
                "facts": {"type": "array", "items": {"type": "string"}},
                "derivations": {"type": "array", "items": {"type": "string"}},
                "artifacts": {"type": "array", "items": {"type": "string"}},
                "objects": {"type": "array", "items": {"type": "string"}},
                "drafts": {"type": "array", "items": {"type": "string"}},
            },
        },
        "page": {
            "type": ["object", "null"],
            "properties": {
                "cursor": {"type": ["string", "null"]},
                "next": {},
                "limit": {"type": "integer"},
                "page": {"type": "integer"},
            },
        },
        "warnings": {"type": "array", "items": {"type": "string"}},
        "next_hints": {
            "type": "array",
            "maxItems": HINT_LIMIT,
            "items": {
                "type": "object",
                "required": ["tool", "why"],
                "properties": {
                    "tool": {"type": "string"},
                    "why": {"type": "string"},
                },
            },
        },
        "error": {
            "type": ["object", "null"],
            "properties": {
                "code": {"type": "string", "enum": list(ERROR_CODES)},
                "message": {"type": "string"},
                "recovery_hint": {"type": "string", "minLength": 1},
                "details": {"type": "object"},
            },
            "required": ["code", "message", "recovery_hint"],
        },
        "provenance": {
            "type": ["object", "null"],
            "properties": {
                "producer": {"type": "string"},
                "producer_version": {"type": "string"},
            },
        },
        "emitted_fact_refs": {"type": "array", "items": {"type": "string"}},
    },
}

_OBJ_LIST = {"type": "array", "items": {"type": "object"}}
_STR_LIST = {"type": "array", "items": {"type": "string"}}
GROUND_DATA_PROPERTIES = {
    "facts": _OBJ_LIST,
    "items": _OBJ_LIST,
    "missing_refs": _STR_LIST,
    "emitted_fact_refs": _STR_LIST,
}
EXTRACT_DATA_PROPERTIES = {
    "emitted_fact_refs": _STR_LIST,
    "labels": _STR_LIST,
    "count": {"type": "integer", "minimum": 0},
    "bbox": {"type": "array", "items": {"type": "number"}},
    "sheet_count": {"type": "integer", "minimum": 0},
    "written_count": {"type": "integer", "minimum": 0},
    "reused_count": {"type": "integer", "minimum": 0},
    "reused": {"type": "boolean"},
    "page": {"type": "integer", "minimum": 1},
    "limit": {"type": "integer", "minimum": 1},
    "next_page": {"type": "integer", "minimum": 1},
    "drawing_id": {"type": "string"},
    "sheet_counts": {"type": "object"},
    "unit": {"type": "string"},
    "items": _OBJ_LIST,
    "fields": {"type": "object"},
    "sheets": _OBJ_LIST,
    "sheet_no": {"type": "string"},
    "sheet_name": {"type": "string"},
    "recovery_hint": {"type": "string"},
    "missing_source": {"type": "string"},
    "numeric": _STR_LIST,
    "letter": _STR_LIST,
    "grid": {"type": "string"},
    "paired_count": {"type": "integer", "minimum": 0},
    "unpaired_count": {"type": "integer", "minimum": 0},
    "parsed_count": {"type": "integer", "minimum": 0},
    "unresolved_count": {"type": "integer", "minimum": 0},
    "reason_counts": {"type": "object"},
    "discrepancy_count": {"type": "integer", "minimum": 0},
    "bound_count": {"type": "integer", "minimum": 0},
    "unbound_count": {"type": "integer", "minimum": 0},
    "identity_row_count": {"type": "integer", "minimum": 0},
    "sides": {"type": "object"},
    "discrepancies": _OBJ_LIST,
    "elevation_marks": {"type": "array"},
    "coverage": {"type": "object"},
    "discipline_counts": {"type": "object"},
}
MEASURE_DATA_PROPERTIES = {
    "distance": {"type": "number"},
    "unit": {"type": "string"},
    "derivation_ref": {"type": "string"},
}
COMPOSE_DATA_PROPERTIES = {
    "object_type": {"type": "string"},
    "draft_ref": {"type": "string"},
    "property_names": _STR_LIST,
    "unresolved_slots": {"type": "array"},
    "persisted": {"type": "boolean"},
    "assembly_spec": {"type": "object"},
}
VALIDATE_DATA_PROPERTIES = {
    "passed": {"type": "boolean"},
    "subject_ref": {"type": "string"},
    "failed_validators": _OBJ_LIST,
    "issues": _OBJ_LIST,
    "issue_count": {"type": "integer", "minimum": 0},
}
VIEW_DATA_PROPERTIES = {
    "cards": _OBJ_LIST,
    "publication_state": {"type": "string"},
    "view_status": {"type": "string"},
    "readiness": {"type": "string"},
    "artifact_ref": {"type": "string"},
    "artifact_refs": _STR_LIST,
    "meaning": {"type": "string"},
    "dpi": {"type": "integer"},
    "size_note": {"type": "string"},
    "preview": {"type": "boolean"},
    "entry_count": {"type": "integer"},
    "object_revision_refs": _STR_LIST,
    "format": {"type": "string"},
    "dimension": {"type": "string"},
    "export_kind": {"type": "string"},
    "reason_code": {"type": "string"},
}
PLAN_DATA_PROPERTIES = {
    "items": _OBJ_LIST,
    "chunks": _OBJ_LIST,
    "drawing_evidence": _OBJ_LIST,
    "documents": _OBJ_LIST,
    "sections": _OBJ_LIST,
    "hits": _OBJ_LIST,
    "findings": _OBJ_LIST,
    "finding_ids": _STR_LIST,
    "counts": {"type": "object"},
    "summary_counts": {"type": "object"},
    "status_severity_matrix": {"type": "object"},
    "plan_filename": {"type": "string"},
    "stored_name": {"type": "string"},
    "original_name": {"type": "string"},
    "inbox_entry_id": {"type": "string"},
    "title": {"type": "string"},
    "schema_version": {"type": ["string", "null"]},
    "governance": {"type": ["string", "null"]},
    "decision_policy": {"type": "string"},
    "source_counts": {"type": "object"},
    "page": {"type": "object"},
    "coverage": {"type": "object"},
    "artifact_ref": {"type": "string"},
    "artifact_relpath": {"type": "string"},
    "download_url": {"type": "string"},
    "annotation_count": {"type": "integer", "minimum": 0},
    "annotation_backend": {"type": "string"},
    "unmatched_count": {"type": "integer", "minimum": 0},
    "reused": {"type": "boolean"},
    "parse_status": {"type": "string"},
    "reading_policy": {"type": "string"},
    "reading_coverage": {"type": "object"},
}
UI_DATA_PROPERTIES = {
    "sheets": _OBJ_LIST,
    "regions": _OBJ_LIST,
    "snapshot": {"type": "object"},
    "command": {"type": "object"},
    "artifact_ref": {"type": "string"},
    "opened_refs": _STR_LIST,
    "ack": {"type": "string"},
    "reason_code": {"type": "string"},
    "meaning": {"type": "string"},
    "dpi": {"type": "integer"},
    "size_note": {"type": "string"},
    "request_id": {"type": "string"},
    "findings": _OBJ_LIST,
    "summary_counts": {"type": "object"},
    "plan_filename": {"type": "string"},
    "stored_name": {"type": "string"},
    "original_name": {"type": "string"},
    "inbox_entry_id": {"type": "string"},
    "title": {"type": "string"},
    "display_state": {"type": "object"},
    "hits": _OBJ_LIST,
    "miss_reason": {"type": "string"},
    "truncated": {"type": "boolean"},
    "limit": {"type": "integer"},
}

# Blueprint §2.6 UTF-8 JSON budgets (data unless noted).
BUDGET_LIMITS = {
    "envelope_skeleton": 800,
    "ground_search_data": 8 * 1024,
    "ground_query_card": 1536,
    "ground_expand_data": 12 * 1024,
    "extract_receipt": 4 * 1024,
    "compute": 1024,
    "workspace_compose": 4 * 1024,
    "governance": 4 * 1024,
    "view_object": 12 * 1024,
    "view_render": 2 * 1024,
    "ui_catalog": 16 * 1024,
    "ui_state": 4 * 1024,
    "error_envelope": 2 * 1024,
    "census_80": 16 * 1024,
}

_STUB_RECOVERY: dict[str, str] = {
    "extract.axis_extractor": (
        "extract.axis_extractor 本波未启用。轴网请用 extract.axis_grid，不要重试本 stub。"
    ),
    "extract.table_extractor": (
        "extract.table_extractor 本波未启用。"
        "表格所在页/区用 extract.sheet_census / extract.region_extractor；"
        "图签字段用 extract.title_block_extractor。不要重试本 stub。"
    ),
    "extract.annotation_extractor": (
        "extract.annotation_extractor 本波未启用。"
        "注释所在区用 extract.region_extractor；图签文字用 extract.title_block_extractor。"
    ),
    "extract.dimension_extractor": (
        "extract.dimension_extractor 本波未启用。"
        "两点距离用 compute.measure_distance；尺寸所在区用 extract.region_extractor。"
    ),
    "extract.line_bucket_extractor": (
        "extract.line_bucket_extractor 本波未启用。"
        "轴线用 extract.axis_grid；线所在区用 extract.region_extractor。"
    ),
    "extract.block_census_extractor": (
        "extract.block_census_extractor 本波未启用。图纸普查请用 extract.sheet_census。"
    ),
    "extract.index_bubble": (
        "extract.index_bubble 本波未启用。"
        "索引对账用 extract.section_index_reconcile；认页用 extract.sheet_census。"
        "不要重试本 stub。"
    ),
    "extract.index_crossref": (
        "extract.index_crossref 本波未启用。"
        "索引对账用 extract.section_index_reconcile；认页用 extract.sheet_census。"
        "禁止就近猜绑。不要重试本 stub。"
    ),
    "extract.legend": (
        "extract.legend 本波未启用。"
        "图例所在页/区用 extract.sheet_census / extract.region_extractor。"
    ),
    "extract.storey_height": (
        "extract.storey_height 本波未启用。"
        "层高/标高两侧对照用 extract.storey_elevation_system；认页用 extract.sheet_census。"
        "不要取一侧当真值。不要重试本 stub。"
    ),
    "extract.level_elevation": (
        "extract.level_elevation 本波未启用。"
        "标高两侧对照用 extract.storey_elevation_system；认页用 extract.sheet_census。"
        "不要重试本 stub。"
    ),
    "extract.vertical_system": (
        "extract.vertical_system 本波未启用。"
        "竖向体系用 extract.storey_elevation_system；认页用 extract.sheet_census。"
        "冲突只转述 discrepancy。不要重试本 stub。"
    ),
    "extract.beam_extractor": (
        "extract.beam_extractor 本波未启用，梁抽取尚未点亮。"
        "梁网位置用 extract.axis_grid；所在区用 extract.region_extractor。"
    ),
    "extract.structure_schedule_row_extractor": (
        "extract.structure_schedule_row_extractor 本波未启用。"
        "柱表身份行用 extract.column_schedule_table 或 extract.column_extractor"
        "（result_kind=schedule_rows）；表区用 extract.region_extractor。"
        "禁止抄到平面。不要重试本 stub。"
    ),
    "extract.wall_leaf_extractor": (
        "extract.wall_leaf_extractor 本波未启用。"
        "墙线所在页/区用 extract.sheet_census / extract.region_extractor。"
    ),
    "extract.door_extractor": (
        "extract.door_extractor 本波未启用。"
        "门所在页/区用 extract.sheet_census / extract.region_extractor。"
    ),
    "extract.window_extractor": (
        "extract.window_extractor 本波未启用。"
        "窗所在页/区用 extract.sheet_census / extract.region_extractor。"
    ),
    "extract.opening_symbol_extractor": (
        "extract.opening_symbol_extractor 本波未启用。洞口符号所在区用 extract.region_extractor。"
    ),
    "extract.area_note_extractor": (
        "extract.area_note_extractor 本波未启用。"
        "面积注写所在区用 extract.region_extractor；图签用 extract.title_block_extractor。"
    ),
    "extract.opening_sill_height": (
        "extract.opening_sill_height 本波未启用，窗台高度尚未点亮。"
        "不要并进 extract.door_extractor；认路用 extract.region_extractor。"
        "不要重试本 stub。"
    ),
    "view.object.browse": (
        "本波未注入 ViewService，view.object.browse 不可用。"
        "先 workspace.compose 组草案，认路用 extract.sheet_census / ui.catalog.sheets。"
    ),
    "view.object.card": (
        "本波未注入 ViewService，对象卡不可用。"
        "先 workspace.compose；认路用 extract.sheet_census / ui.catalog.sheets。"
    ),
    "view.object.properties": (
        "本波未注入 ViewService，对象属性不可用。先 workspace.compose。"
    ),
    "view.object.relations": (
        "本波未注入 ViewService，对象关系不可用。先 workspace.compose。"
    ),
    "view.object.documents": (
        "本波未注入 ViewService，文档绑定不可用。先 workspace.compose。"
    ),
    "view.evidence.trace": (
        "本波未注入 ViewService，证据追迹不可用。"
        "改用 ground.query / ground.expand 读 Ground 卡片。"
    ),
    "view.governance.summary": (
        "本波未注入 ViewService，治理摘要不可用。校验用 governance.validate。"
    ),
    "view.draft.preview": (
        "本波未注入 ViewService，草案预览不可用。先 workspace.compose 拿 draft_ref。"
    ),
    "view.answer.citations": (
        "本波未注入 ViewService，引用卡不可用。改用 ground.search_text / ground.query。"
    ),
    "view.2d.descriptor": (
        "本波未注入 ViewService，2D 描述不可用。"
        "认路用 extract.sheet_census / ui.catalog.sheets。"
    ),
    "view.3d.readiness": (
        "本波未注入 ViewService，3D 就绪不可用。"
        "宪法内没有独立 3D 工作集工具；认路用 extract.sheet_census / ui.catalog.sheets。不要重试本 stub。"
    ),
    "view.render.request": (
        "本波未注入 ViewService，渲染请求不可用。"
        "认路用 ui.catalog.sheets / extract.sheet_census。"
    ),
    "view.render.scene": (
        "本波未注入 ViewService，3D 场景不可用。"
        "认路用 extract.sheet_census / ui.catalog.sheets。不要重试本 stub。"
    ),
    "view.export.request": (
        "本波未注入 ViewService，导出不可用。认路用 extract.sheet_census / ui.catalog.sheets。"
    ),
}

_RECOVERY = {
    "invalid_args": "检查必填参数与类型，对照工具 schema 再调一次。",
    "not_found": "先用 ground.search_text 或 extract.sheet_census 拿到真实 id，再引用。",
    "scope_denied": "换到当前会话页的 fact_ref，或先提取再引用新写出的 ref。",
    "precondition_missing": "先确认 Ground 索引、画布连接或编译目录等前置条件。",
    "not_enabled": (
        "本波未启用该抽取。轴网用 extract.axis_grid；柱和板用 extract.column_extractor / "
        "extract.slab_extractor；页/区/图签用 extract.sheet_census / extract.region_extractor / "
        "extract.title_block_extractor。不要重试同一 stub。"
    ),
    "not_authorized": "不要再调此工具。改用宪法内能力。",
    "repeated_identical_call": "结果已在上下文，请引用已有 toolresult，换参数或换工具。",
    "result_size_exceeded": "结果超出该工具的单次大小上限，本次未返回内容；缩小输入范围后再查，不要原样重试。",
    "timeout": "缩小查询范围或分页。",
    "internal": "换一条相关工具，或报告内部错误；不要根据猜测编造结果。",
}

_HINTS_OK: dict[str, tuple[dict[str, str], ...]] = {
    "ground.search_text": (
        {"tool": "ground.expand", "why": "看命中事实的标量详情"},
        {"tool": "extract.axis_grid", "why": "若像轴号，装配轴网"},
    ),
    "ground.query": (
        {"tool": "compute.measure_distance", "why": "两点可量距"},
        {"tool": "workspace.compose", "why": "有身份后组草案"},
    ),
    "ground.expand": (
        {"tool": "compute.measure_distance", "why": "两点可量距"},
        {"tool": "extract.axis_grid", "why": "轴号齐了就装配"},
    ),
    "extract.axis_grid": (
        {"tool": "compute.measure_distance", "why": "量开间/进深"},
        {"tool": "workspace.compose", "why": "把轴网写入草案"},
    ),
    "extract.sheet_census": (
        {"tool": "ui.show_sheet", "why": "打开其中一页"},
        {"tool": "extract.region_extractor", "why": "抽出分区框"},
    ),
    "extract.region_extractor": (
        {"tool": "extract.title_block_extractor", "why": "读图签字段"},
        {"tool": "ui.show_sheet", "why": "打开对应页"},
    ),
    "extract.title_block_extractor": (
        {"tool": "ui.catalog.sheets", "why": "与目录对账"},
        {"tool": "ui.show_sheet", "why": "打开该页"},
    ),
    "extract.annotation_object_end": (
        {"tool": "extract.pingfa_beam_mark", "why": "已配对象端则可解析平法梁注写"},
        {"tool": "ground.search_text", "why": "按编号搜已写入的标注"},
    ),
    "extract.pingfa_beam_mark": (
        {"tool": "ground.search_text", "why": "按 KL/WKL 编号查已解析截面"},
    ),
    "extract.storey_elevation_system": (
        {"tool": "extract.column_schedule_table", "why": "柱表标高段与层高对账"},
        {"tool": "ground.search_text", "why": "按层名搜已写入的两侧证据"},
    ),
    "extract.column_schedule_table": (
        {"tool": "extract.storey_elevation_system", "why": "标高段对照层高两侧证据"},
        {"tool": "ground.search_text", "why": "按 KZ 编号查已写入柱表行"},
    ),
    "extract.door_window_schedule_extractor": (
        {"tool": "extract.region_extractor", "why": "先认门窗表所在区"},
        {"tool": "ground.search_text", "why": "按 M/C 编号查已写入门窗表行"},
    ),
    "extract.section_index_reconcile": (
        {"tool": "extract.sheet_census", "why": "核对目标图号是否在目录里"},
        {"tool": "ui.show_sheet", "why": "打开已绑定的目标页"},
    ),
    "compute.measure_distance": (
        {"tool": "workspace.compose", "why": "把跨距填进草案属性"},
    ),
    "workspace.compose": (
        {"tool": "governance.validate", "why": "校验刚写下的草案"},
        {"tool": "view.draft.preview", "why": "预览未决槽"},
    ),
    "governance.validate": (
        {"tool": "view.draft.preview", "why": "未过则补槽，已过可看草案"},
    ),
    "view.object.browse": (
        {"tool": "view.object.card", "why": "打开其中一条对象卡"},
    ),
    "view.object.card": (
        {"tool": "view.object.properties", "why": "只看属性"},
        {"tool": "view.2d.descriptor", "why": "看 2D 就绪"},
    ),
    "view.object.properties": (
        {"tool": "view.object.relations", "why": "看关系"},
    ),
    "view.object.relations": (
        {"tool": "view.object.documents", "why": "看文档绑定"},
    ),
    "view.object.documents": (
        {"tool": "view.evidence.trace", "why": "追一条证据"},
    ),
    "view.evidence.trace": (
        {"tool": "view.governance.summary", "why": "看议题与决定"},
    ),
    "view.governance.summary": (
        {"tool": "view.draft.preview", "why": "对照草案未决槽"},
    ),
    "view.draft.preview": (
        {"tool": "governance.validate", "why": "补槽后再验"},
    ),
    "view.answer.citations": (
        {"tool": "view.evidence.trace", "why": "核对引用证据"},
    ),
    "view.2d.descriptor": (
        {"tool": "view.render.request", "why": "就绪则可请求 2D 渲染"},
    ),
    "view.3d.readiness": (
        {"tool": "view.render.scene", "why": "就绪则可请求 3D 场景"},
    ),
    "view.render.request": (
        {"tool": "view.object.card", "why": "对照对象卡读产物含义"},
    ),
    "view.render.scene": (
        {"tool": "ui.show_scene", "why": "把刚产出的场景切到展示区"},
        {"tool": "view.3d.readiness", "why": "场景未出则先看就绪原因"},
    ),
    "view.export.request": (
        {"tool": "view.object.card", "why": "对照对象卡读导出含义"},
    ),
    "ui.state.get": (
        {"tool": "ui.catalog.sheets", "why": "按目录确认当前页"},
        {"tool": "ui.selection.resolve", "why": "点选、框选或 3D 点选后解析规范化对象"},
    ),
    "ui.selection.resolve": (
        {"tool": "view.object.card", "why": "ledger 命中后用 object_revision_ref 读参数卡；ground_fact 命中无参数卡，直接引用 preview"},
        {"tool": "ui.state.get", "why": "无入参时确认当前点选或框选"},
    ),
    "ui.catalog.sheets": (
        {"tool": "ui.show_sheet", "why": "打开其中一页"},
    ),
    "ui.catalog.regions": (
        {"tool": "ui.show_sheet", "why": "切到指定分区"},
    ),
    "ui.show_sheet": (
        {"tool": "view.sheet.render", "why": "需要页产物时再渲染"},
    ),
    "ui.show_plan_check": (
        {"tool": "ui.show_sheet", "why": "有 drawing_id 则打开对应页"},
        {"tool": "plan.search", "why": "看方案原文 quote"},
    ),
    "ui.show_scene": (
        {"tool": "ui.state.get", "why": "确认 3D 页签与点选对象"},
    ),
    "ui.rotate_view": (
        {"tool": "ui.state.get", "why": "确认当前旋转角"},
    ),
    "ui.reset_view": (
        {"tool": "ui.state.get", "why": "确认复位后的视口"},
    ),
    "ui.set_display_mode": (
        {"tool": "ui.state.get", "why": "确认当前展示模式"},
    ),
    "view.sheet.render": (
        {"tool": "view.object.browse", "why": "渲染后浏览本页对象"},
        {"tool": "view.object.card", "why": "读一条对象卡"},
    ),
    "plan.list": (
        {"tool": "plan.sections", "why": "看方案目录"},
        {"tool": "plan.cross_check", "why": "与图纸对账"},
    ),
    "plan.sections": (
        {"tool": "plan.search", "why": "按构件号搜原文"},
        {"tool": "plan.cross_check", "why": "与图纸对账"},
    ),
    "plan.search": (
        {"tool": "plan.cross_check", "why": "对命中参数做对账"},
        {"tool": "ui.show_sheet", "why": "若 hit 带 drawing_id 则切页"},
    ),
    "plan.cross_check": (
        {"tool": "ui.show_plan_check", "why": "把 finding_id 原样传入 findings 上屏，不要分页空转"},
        {"tool": "plan.search", "why": "看方案原文 quote"},
    ),
}

_HINTS_EMPTY: dict[str, tuple[dict[str, str], ...]] = {
    "ground.search_text": (
        {"tool": "extract.sheet_census", "why": "先认路看有哪些图"},
        {"tool": "ground.search_text", "why": "换更短的词再搜"},
    ),
    "ground.query": (
        {"tool": "ground.search_text", "why": "改搜索词或检查 ref 是否抄错"},
    ),
    "ground.expand": (
        {"tool": "ground.search_text", "why": "改搜索再拿真实 ref"},
    ),
    "extract.axis_grid": (
        {"tool": "extract.sheet_census", "why": "先认页，再投影编译岛轴网"},
        {"tool": "extract.axis_grid", "why": "有编译产物时再调以投影已 resolve 轴网"},
    ),
    "extract.annotation_object_end": (
        {"tool": "extract.region_extractor", "why": "先认区，表区/说明区不配"},
    ),
    "extract.pingfa_beam_mark": (
        {"tool": "extract.annotation_object_end", "why": "先绑对象端再读平法行栈"},
    ),
    "extract.storey_elevation_system": (
        {"tool": "extract.sheet_census", "why": "先认页再收层高表/说明"},
    ),
    "extract.column_schedule_table": (
        {"tool": "extract.region_extractor", "why": "先认表区；说明页可抽表不可配对"},
    ),
    "extract.door_window_schedule_extractor": (
        {"tool": "extract.region_extractor", "why": "先认门窗表所在区"},
    ),
    "extract.section_index_reconcile": (
        {"tool": "extract.sheet_census", "why": "先有图号目录才能对账，禁止就近"},
    ),
    "extract.sheet_census": (
        {"tool": "extract.sheet_census", "why": "确认编译 outputs / 项目绑定"},
    ),
    "extract.region_extractor": (
        {"tool": "extract.sheet_census", "why": "先普查拿 drawing_id"},
    ),
    "extract.title_block_extractor": (
        {"tool": "extract.sheet_census", "why": "先普查确认有图"},
    ),
    "view.object.browse": (
        {"tool": "workspace.compose", "why": "尚无对象时先 compose+validate"},
        {"tool": "governance.validate", "why": "草案需先过验证再浏览"},
    ),
    "ui.catalog.sheets": (
        {"tool": "extract.sheet_census", "why": "目录空则先普查编译产物"},
    ),
    "ui.catalog.regions": (
        {"tool": "ui.catalog.sheets", "why": "先确认 drawing_id"},
    ),
    "ui.state.get": (
        {"tool": "ui.catalog.sheets", "why": "无快照时先认路"},
    ),
    "ui.selection.resolve": (
        {"tool": "ui.state.get", "why": "先确认当前是否有点选或框选"},
        {"tool": "view.object.browse", "why": "无选择时改浏览已入账对象"},
    ),
    "ui.show_scene": (
        {"tool": "view.render.scene", "why": "先产出匹配 scene_scope 的包"},
    ),
    "ui.show_plan_check": (
        {"tool": "plan.cross_check", "why": "放宽 scope 再对一次"},
    ),
    "plan.list": (
        {"tool": "plan.list", "why": "上传 docx/txt 后等 plan_intake 再列一次"},
    ),
    "plan.sections": (
        {"tool": "plan.list", "why": "先确认 inbox_entry_id"},
    ),
    "plan.search": (
        {"tool": "plan.list", "why": "先确认项目里有方案"},
        {
            "tool": "plan.search",
            "why": "可换更短的词再搜一次；若确认方案未写该内容，必须如实回答方案中未找到，不得自行补全",
        },
    ),
    "plan.cross_check": (
        {"tool": "plan.list", "why": "先确认已 intake 的方案"},
    ),
}

_RUNTIME_CODE = {
    "schema_validation_failed": "invalid_args",
    "invalid_input": "invalid_args",
    "invalid_args": "invalid_args",
    "capability_not_enabled": "not_enabled",
    "not_enabled": "not_enabled",
    "denied_policy": "scope_denied",
    "denied_unknown_tool": "not_authorized",
    "not_authorized": "not_authorized",
    "unknown_sheet": "not_found",
    "unknown_region": "not_found",
    "unknown_context": "not_found",
    "unknown_drawing": "not_found",
    "frontend_not_connected": "precondition_missing",
    "unknown_project": "precondition_missing",
    "scope_project_mismatch": "scope_denied",
    "unsupported_view_mode": "invalid_args",
    "renderer_unavailable": "precondition_missing",
    "sheet_render_failed": "internal",
    "unknown_reference": "not_found",
    "preview_required": "invalid_args",
    "compiler_catalog_unavailable": "precondition_missing",
    "execution_timeout": "timeout",
    "timeout": "timeout",
    "result_size_exceeded": "result_size_exceeded",
    "repeated_identical_call": "repeated_identical_call",
    "execution_failed": "internal",
    "tool_failed": "internal",
}


def envelope_output_schema(
    data_properties: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Constitution output_schema: shared envelope shell + optional data keys."""

    properties = dict(ENVELOPE_SCHEMA["properties"])
    if data_properties:
        properties["data"] = {
            "type": ["object", "null"],
            "additionalProperties": True,
            "properties": dict(data_properties),
        }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": True,
        "required": list(ENVELOPE_SCHEMA["required"]),
        "properties": properties,
    }


def is_envelope_schema(schema: Mapping[str, Any] | None) -> bool:
    if not isinstance(schema, Mapping):
        return False
    props = schema.get("properties")
    required = schema.get("required") or ()
    if not isinstance(props, Mapping):
        return False
    return "ok" in props and "status" in props and "summary" in required


def executor_view(result: Mapping[str, Any] | None) -> dict[str, Any]:
    """Playbook / old-key tests: envelope.data plus refs/warnings."""

    if not isinstance(result, Mapping):
        return {}
    if not is_envelope(result):
        return dict(result)
    data = dict(result.get("data") or {})
    facts = [
        str(item) for item in (
            (result.get("refs") or {}).get("facts")
            or result.get("emitted_fact_refs")
            or data.get("emitted_fact_refs")
            or ()
        )
        if str(item).strip()
    ]
    data.setdefault("emitted_fact_refs", facts)
    data.setdefault(
        "warnings",
        [str(item) for item in (result.get("warnings") or ()) if str(item).strip()],
    )
    counts = result.get("counts") if isinstance(result.get("counts"), Mapping) else {}
    if "count" not in data and counts.get("returned") is not None:
        data["count"] = counts["returned"]
    page = result.get("page") if isinstance(result.get("page"), Mapping) else {}
    if page:
        data.setdefault("page", page.get("page"))
        data.setdefault("limit", page.get("limit"))
        if page.get("next") is not None:
            data.setdefault("next_page", page["next"])
    data["status"] = result.get("status")
    data["summary"] = result.get("summary")
    data["ok"] = result.get("ok")
    data["counts"] = dict(counts) if counts else data.get("counts")
    data["refs"] = dict(result.get("refs") or empty_refs())
    return {key: value for key, value in data.items() if value is not None}


def publication_view(result: Mapping[str, Any] | None) -> dict[str, Any]:
    """View/UI inner publication payload from an envelope or raw executor result."""

    if not isinstance(result, Mapping):
        return {}
    if not is_envelope(result):
        return dict(result)
    data = dict(result.get("data") or {})
    inner = data.get("publication_state") or data.get("view_status") or data.get("ack")
    if inner:
        data["status"] = inner
    elif result.get("status") == "error":
        data.setdefault("status", data.get("reason_code") or "blocked")
    artifacts = (
        data.get("artifact_refs")
        or (result.get("refs") or {}).get("artifacts")
        or ()
    )
    if artifacts:
        data["artifact_refs"] = list(artifacts)
    warnings = list(result.get("warnings") or data.get("warnings") or ())
    if warnings:
        data["warnings"] = warnings
    objects = (result.get("refs") or {}).get("objects") or ()
    if objects and not data.get("object_revision_refs"):
        data["object_revision_refs"] = list(objects)
    return data


def empty_refs() -> dict[str, list[str]]:
    return {
        "facts": [],
        "derivations": [],
        "artifacts": [],
        "objects": [],
        "drafts": [],
    }


def empty_counts(*, total: int | None = 0, returned: int = 0, truncated: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {"returned": int(returned), "truncated": bool(truncated)}
    if total is not None:
        payload["total"] = int(total)
    return payload


def clip_summary(text: str) -> str:
    value = " ".join(str(text or "").split())
    if not value:
        return "工具已返回结果。"
    if len(value) <= SUMMARY_MAX:
        return value
    return value[: SUMMARY_MAX - 1] + "…"


def recovery_hint_for(code: str, capability_id: str = "") -> str:
    ident = str(capability_id or "").strip()
    if code == "not_enabled":
        return stub_recovery(capability_id)
    if code == "precondition_missing":
        if ident.startswith("ui.") or ident == "view.sheet.render":
            return "等画布 EventSource 连上后再调；认路用 ui.catalog.sheets 或 extract.sheet_census。"
        if ident.startswith("view."):
            return (
                f"{ident} 需要已注入的 ViewService 或渲染器。"
                "认路用 extract.sheet_census / ui.catalog.sheets。"
            )
        if ident == "governance.validate":
            return "先 workspace.compose 得到草案，再使用服务端签发的 context_token。"
        if ident == "workspace.compose":
            return "检查 object_type / properties / evidence_refs，对照 assembly schema。"
    if code == "not_found":
        if ident.startswith("ui.") or ident == "view.sheet.render":
            return "先 ui.catalog.sheets 拿真实 drawing_id，再切页或渲染。"
        if ident.startswith("view.object") or ident == "view.evidence.trace":
            return "先 view.object.browse 拿真实 object_revision_ref。"
        if ident == "view.draft.preview":
            return "先 workspace.compose 拿 stable_key，并传 preview=true。"
        if ident == "governance.validate":
            return "context_token 不存在。先 workspace.compose，使用服务端签发的 token。"
    if code == "invalid_args" and ident == "view.draft.preview":
        return "草案预览必须传 preview=true 与已有 stable_key。"
    if code == "scope_denied" and ident.startswith("view."):
        return "换到当前会话页的对象修订，或先 compose+validate 再看卡。"
    return _RECOVERY.get(code, _RECOVERY["internal"])


def stub_recovery(capability_id: str) -> str:
    ident = str(capability_id or "").strip()
    found = _STUB_RECOVERY.get(ident)
    if found:
        return found
    if ident.startswith("view."):
        return (
            f"本波未注入 ViewService，{ident} 不可用。"
            "认路用 extract.sheet_census / ui.catalog.sheets。"
        )
    return (
        f"本波未启用 {ident or '该能力'}。"
        "轴网用 extract.axis_grid；页/区/图签用 extract.sheet_census / "
        "extract.region_extractor / extract.title_block_extractor；柱和板用 "
        "extract.column_extractor / extract.slab_extractor，其余构件抽取尚未点亮。"
    )


def hints(capability_id: str, status: str) -> list[dict[str, str]]:
    table = _HINTS_EMPTY if status == "empty" else _HINTS_OK
    if status == "error":
        return []
    rows = list(table.get(capability_id) or ())
    if status == "truncated" and capability_id == "ground.search_text":
        rows = [{"tool": "ground.search_text", "why": "换更具体的 text 再查"}] + rows
    return rows[:HINT_LIMIT]


def summarize(capability_id: str, data: Mapping[str, Any] | None, *, status: str = "ok") -> str:
    payload = dict(data or {})
    count = _list_count(payload)
    if status == "empty":
        return clip_summary(f"{capability_id} 未找到结果。")
    if status == "error":
        return clip_summary(f"{capability_id} 失败。")
    if status == "truncated":
        returned = payload.get("count", count)
        return clip_summary(f"{capability_id} 返回 {returned} 项，结果已截断。")
    return clip_summary(f"{capability_id} 返回 {count} 项。")


def is_envelope(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    return (
        isinstance(value.get("ok"), bool)
        and value.get("status") in STATUSES
        and isinstance(value.get("summary"), str)
        and str(value.get("summary")).strip() != ""
        and "capability_id" in value
        and "counts" in value
        and "refs" in value
    )


def host_rendered_text(value: Any) -> str:
    """The text the DSH cad-tools plugin puts in the model's context for ``value``.

    Mirrors renderEnvelope / slimEnvelope in desktop/dsh/plugins/cad-tools/src/invoke.ts:
    the summary, a non-empty recovery hint, then the envelope as indent-2 JSON
    without empty refs or a null page. Python prints a few floats differently
    from JSON.stringify (``1.0`` for ``1``), so the size is within a few bytes.
    """

    if not (
        isinstance(value, Mapping)
        and isinstance(value.get("ok"), bool)
        and all(isinstance(value.get(key), str) for key in ("status", "summary", "capability_id"))
    ):
        return json.dumps(value, ensure_ascii=False, indent=2)
    lines = [value["summary"]]
    error = value.get("error")
    hint = error.get("recovery_hint") if isinstance(error, Mapping) else None
    if isinstance(hint, str) and hint:
        lines.append(hint)
    slim = dict(value)
    refs = slim.get("refs")
    if not isinstance(refs, Mapping) or all(
        not isinstance(item, list) or not item for item in refs.values()
    ):
        slim.pop("refs", None)
    if slim.get("page") is None:
        slim.pop("page", None)
    lines.append(json.dumps(slim, ensure_ascii=False, indent=2))
    return "\n".join(lines)


def host_rendered_bytes(value: Any) -> int:
    return len(host_rendered_text(value).encode("utf-8"))


def fact_card(record: Mapping[str, Any], *, extra: bool = False) -> dict[str, Any]:
    payload = _record_payload(record)
    candidate = payload.get("candidate")
    if extra and isinstance(candidate, Mapping) and not payload.get("text") and candidate.get("raw_text"):
        # A published plan claim keeps its source text only in the candidate.
        # Query cards leave it there: 50 of them with 200-character titles go
        # over a query page's budget.
        payload = {**payload, "text": candidate["raw_text"]}
    ref = str(record.get("fact_ref") or record.get("record_id") or "").strip()
    card: dict[str, Any] = {
        "fact_ref": ref,
        "fact_kind": record.get("fact_kind"),
        "producer": record.get("producer"),
        "title": _card_title(record, payload),
        "evidence_class": record.get("evidence_class"),
    }
    box = _card_bbox(record, payload)
    unit = str(record.get("unit") or payload.get("unit") or "").strip()
    if box is not None:
        card["bbox"] = box
        card["unit"] = unit or "mm"
    elif unit:
        card["unit"] = unit
    n_points = _card_n_points(record, payload)
    if n_points is not None:
        card["n_points"] = n_points
    if extra:
        for key in ("label", "text", "mark"):
            found = payload.get(key)
            if isinstance(found, (str, int, float)) and str(found).strip():
                card[key] = str(found).strip()
    title = card["title"]
    scalars = {card.get(key) for key in ("label", "text", "mark")}
    if len(title) > CARD_TITLE_MAX and (not extra or title in scalars):
        card["title"] = title[: CARD_TITLE_MAX - 1] + "…"
        card["title_clipped"] = True
    return {key: value for key, value in card.items() if value not in (None, "")}


def wrap_ok(
    capability_id: str,
    summary: str,
    data: Mapping[str, Any] | None,
    *,
    counts: Mapping[str, Any] | None = None,
    refs: Mapping[str, Any] | None = None,
    page: Mapping[str, Any] | None = None,
    warnings: list[str] | None = None,
    next_hints: list[Mapping[str, str]] | None = None,
    provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return _build(
        capability_id, True, "ok", summary, data,
        counts=counts, refs=refs, page=page, warnings=warnings,
        next_hints=next_hints, error=None, provenance=provenance,
    )


def wrap_empty(
    capability_id: str,
    summary: str,
    data: Mapping[str, Any] | None = None,
    *,
    total: int = 0,
    refs: Mapping[str, Any] | None = None,
    page: Mapping[str, Any] | None = None,
    warnings: list[str] | None = None,
    next_hints: list[Mapping[str, str]] | None = None,
    recovery_hint: str | None = None,
) -> dict[str, Any]:
    """Nothing returned. ``total`` is what the query matched: 0, or more for a page past the end."""

    payload = dict(data or {})
    if recovery_hint:
        payload["recovery_hint"] = recovery_hint
    return _build(
        capability_id, True, "empty", summary, payload,
        counts=empty_counts(total=total, returned=0, truncated=False),
        refs=refs, page=page, warnings=warnings,
        next_hints=next_hints, error=None, provenance=None,
        recovery_hint=recovery_hint,
    )


def wrap_truncated(
    capability_id: str,
    summary: str,
    data: Mapping[str, Any] | None,
    *,
    counts: Mapping[str, Any] | None = None,
    refs: Mapping[str, Any] | None = None,
    page: Mapping[str, Any] | None = None,
    warnings: list[str] | None = None,
    next_hints: list[Mapping[str, str]] | None = None,
    provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload = dict(counts or {})
    payload.setdefault("truncated", True)
    payload.setdefault("returned", _list_count(data))
    return _build(
        capability_id, True, "truncated", summary, data,
        counts=payload, refs=refs, page=page, warnings=warnings,
        next_hints=next_hints, error=None, provenance=provenance,
    )


def wrap_error(
    capability_id: str,
    code: str,
    message: str,
    *,
    recovery_hint: str | None = None,
    details: Mapping[str, Any] | None = None,
    data: Mapping[str, Any] | None = None,
    warnings: list[str] | None = None,
    summary: str | None = None,
) -> dict[str, Any]:
    mapped = code if code in ERROR_CODES else "internal"
    hint = str(recovery_hint or recovery_hint_for(mapped, capability_id)).strip()
    error: dict[str, Any] = {
        "code": mapped,
        "message": str(message),
        "recovery_hint": hint,
    }
    if details:
        error["details"] = dict(details)
    text = summary or f"{capability_id or '工具'} 失败：{message}"
    return _build(
        capability_id, False, "error", text, data,
        counts=empty_counts(total=None, returned=0, truncated=False),
        refs=empty_refs(), page=None, warnings=warnings,
        next_hints=[], error=error, provenance=None,
    )


def classify_error(code: str, message: str = "", capability_id: str = "") -> str:
    raw_code = str(code or "").strip()
    text = f"{raw_code} {message} {capability_id}".casefold()
    if "capability_not_enabled" in text or "not enabled" in text:
        return "not_enabled"
    if "ground index is absent" in text or "writer is absent" in text:
        return "precondition_missing"
    if "no resolvable point" in text or "has no resolvable" in text:
        return "precondition_missing"
    if "frontend" in text and "not" in text:
        return "precondition_missing"
    if "compiler_catalog_unavailable" in text or "compiler outputs" in text:
        return "precondition_missing"
    if "outside allowed" in text or "outside allowed closure" in text:
        return "scope_denied"
    if "named fact_ref is not in ground" in text or "不在 ground" in text:
        return "not_found"
    if any(token in text for token in ("unknown_sheet", "unknown_region", "unknown_drawing", "unknown_context")):
        return "not_found"
    if "context_token" in text and "governance.validate" in capability_id:
        return "not_found"
    if raw_code == "denied_unknown_tool" and "governance.validate" in capability_id:
        return "not_found"
    if "unavailable without" in text and "validate" in text:
        return "precondition_missing"
    if "unknown validation context token" in text:
        return "not_found"
    if "renderer is not configured" in text or "scene renderer is not configured" in text:
        return "precondition_missing"
    if "outside the authorized view scope" in text or "scope is not present" in text:
        return "scope_denied"
    if "outside the canonical revision closure" in text:
        return "scope_denied"
    if "unknown server-bound record" in text or "unknown_reference" in text:
        return "not_found"
    if "preview" in text and "required" in text:
        return "invalid_args"
    if "invalid_args:" in text or (
        capability_id == "workspace.compose" and ("missing=" in text or "extra=" in text)
    ):
        return "invalid_args"
    if raw_code in ERROR_CODES:
        return raw_code
    mapped = _RUNTIME_CODE.get(raw_code)
    if mapped:
        return mapped
    if "schema" in text or "invalid_input" in text or "invalid_args" in text:
        return "invalid_args"
    return "internal"


def _schema_properties(schema: Any) -> Mapping[str, Any]:
    properties = schema.get("properties") if isinstance(schema, Mapping) else None
    return properties if isinstance(properties, Mapping) else {}


def size_narrowing_advice(
    input_schema: Mapping[str, Any] | None,
    arguments: Mapping[str, Any] | None = None,
) -> str:
    """How to ask this tool for a smaller result ("" if it takes nothing that narrows it).

    Names only parameters the tool takes; given the call's ``arguments``, only
    ones that act in its mode: a call that named fact_refs is told to send fewer,
    since ground.query ignores limit then; a call that asked for coverage
    details is told to drop them first, since they come with every page.
    """

    properties = _schema_properties(input_schema)
    args = arguments if isinstance(arguments, Mapping) else {}
    if "fact_refs" in properties and args.get("fact_refs"):
        return "少传 fact_refs，分批查询"
    coverage = args.get("coverage")
    if (
        "include_details" in _schema_properties(properties.get("coverage"))
        and isinstance(coverage, Mapping)
        and coverage.get("include_details")
    ):
        return "去掉 coverage.include_details 后重查，仍超出时再用更小的 filters.limit 分页读取"
    if "limit" in properties:
        if {"page", "offset"} & set(properties):
            return "用更小的 limit 分页读取"
        if set(properties) - {"limit"}:
            return "用更小的 limit 或更具体的条件重查"
        return "用更小的 limit 重查"
    if "limit" in _schema_properties(properties.get("filters")):
        return "用更小的 filters.limit 分页读取"
    if "fact_refs" in properties:
        return "少传 fact_refs，分批查询"
    narrowing = [name for name in ("drawing_id", "region_id") if name in properties]
    if narrowing:
        return f"指定 {' / '.join(narrowing)} 缩小范围后重查"
    return ""


def result_size_recovery(input_schema: Mapping[str, Any] | None) -> str:
    """result_size_exceeded advice naming only parameters the tool actually takes."""

    advice = size_narrowing_advice(input_schema)
    lead = "结果超出该工具的单次大小上限，本次未返回内容；"
    if advice:
        return lead + f"请{advice}。"
    return lead + "该工具没有可缩小范围的参数，不要原样重试。"


def from_runtime_denied(
    exc: Any, capability_id: str, *, input_schema: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    code = classify_error(getattr(exc, "code", "") or "", str(exc), capability_id)
    message = _human_denied_message(capability_id, code, str(exc))
    details: dict[str, Any] = {}
    if code == "invalid_args":
        details["runtime_message"] = _one_line(str(exc))
    scoped = None
    if code == "invalid_args":
        from cdm_ir.capabilities.drawing_scope import drawing_ids_schema_message

        scoped = drawing_ids_schema_message(str(exc))
    if scoped is not None:
        from cdm_ir.capabilities.drawing_scope import MISSING_HINT, TOO_MANY_HINT

        message = scoped
        hint = TOO_MANY_HINT if "分批" in scoped else MISSING_HINT
    elif code == "result_size_exceeded" and input_schema is not None:
        hint = result_size_recovery(input_schema)
    else:
        hint = recovery_hint_for(code, capability_id)
    return wrap_error(
        capability_id, code, message,
        recovery_hint=hint,
        details=details or None,
    )


def from_executor_payload(
    capability_id: str,
    raw: Any,
    *,
    arguments: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    ident = str(capability_id or "").strip()
    args = dict(arguments or {})
    if is_envelope(raw):
        return _normalize_envelope(raw, ident)
    payload = dict(raw) if isinstance(raw, Mapping) else {"result": raw}
    refined = _refine(ident, payload, args)
    if refined is not None:
        return refined
    return _wrap_generic(ident, payload, args)


def _build(
    capability_id: str,
    ok: bool,
    status: str,
    summary: str,
    data: Mapping[str, Any] | None,
    *,
    counts: Mapping[str, Any] | None,
    refs: Mapping[str, Any] | None,
    page: Mapping[str, Any] | None,
    warnings: list[str] | None,
    next_hints: list[Mapping[str, str]] | None,
    error: Mapping[str, Any] | None,
    provenance: Mapping[str, Any] | None,
    recovery_hint: str | None = None,
) -> dict[str, Any]:
    cleaned = _clean_data(data)
    ref_box = _refs_from(refs, cleaned)
    emitted = list(ref_box.get("facts") or [])
    envelope: dict[str, Any] = {
        "ok": bool(ok),
        "status": status,
        "capability_id": str(capability_id or ""),
        "summary": clip_summary(summary),
        "data": cleaned,
        "counts": dict(counts or empty_counts(total=None, returned=_list_count(cleaned))),
        "refs": ref_box,
        "page": dict(page) if page else None,
        "warnings": [str(item) for item in (warnings or ()) if str(item).strip()],
        "next_hints": [dict(item) for item in (next_hints if next_hints is not None else hints(capability_id, status))][:HINT_LIMIT],
        "error": dict(error) if error else None,
    }
    if provenance:
        envelope["provenance"] = {
            key: provenance[key]
            for key in ("producer", "producer_version")
            if provenance.get(key)
        }
    if recovery_hint:
        envelope["recovery_hint"] = str(recovery_hint)
    if emitted:
        envelope["emitted_fact_refs"] = emitted
        if isinstance(envelope["data"], dict):
            envelope["data"].setdefault("emitted_fact_refs", emitted)
    _assert_safe_text(envelope)
    return envelope


def _refine(
    capability_id: str,
    raw: dict[str, Any],
    arguments: dict[str, Any],
) -> dict[str, Any] | None:
    ui = _refine_ui(capability_id, raw)
    if ui is not None:
        return ui
    if capability_id == "ground.search_text":
        return _refine_search(raw, arguments)
    if capability_id == "ground.query":
        return _with_payload_hints(_refine_query(raw, arguments), raw)
    if capability_id == "ground.expand":
        return _refine_expand(raw, arguments)
    if capability_id == "extract.axis_grid":
        return _refine_axis_grid(raw)
    if capability_id == "extract.sheet_census":
        return _refine_census(raw)
    if capability_id == "extract.region_extractor":
        return _refine_region(raw, arguments)
    if capability_id == "extract.title_block_extractor":
        return _refine_title(raw)
    if capability_id == "extract.annotation_object_end":
        return _refine_annotation_object_end(raw)
    if capability_id == "extract.pingfa_beam_mark":
        return _refine_pingfa_beam_mark(raw)
    if capability_id == "extract.storey_elevation_system":
        return _refine_storey_elevation_system(raw)
    if capability_id == "extract.column_schedule_table":
        return _refine_column_schedule_table(raw)
    if capability_id == "extract.door_window_schedule_extractor":
        return _refine_door_window_schedule(raw)
    if capability_id == "extract.section_index_reconcile":
        return _refine_section_index_reconcile(raw)
    if capability_id == "extract.structure_specialist_ground":
        return _refine_structure_specialist_ground(raw)
    if capability_id == "compute.measure_distance":
        return _refine_measure(raw, arguments)
    if capability_id == "workspace.compose":
        return _refine_compose(raw, arguments)
    if capability_id == "governance.validate":
        return _refine_validate(raw, arguments)
    if capability_id.startswith("view.") and capability_id != "view.sheet.render":
        return _refine_view(capability_id, raw, arguments)
    return None


def _refine_ui(capability_id: str, raw: dict[str, Any]) -> dict[str, Any] | None:
    inner = str(raw.get("status") or "")
    reason = str(raw.get("reason_code") or "")
    warnings = [str(item) for item in (raw.get("warnings") or ()) if str(item).strip()]
    if capability_id == "ui.state.get" and (
        reason == "frontend_not_connected" or not raw.get("snapshot")
    ):
        if any("not been reported" in item for item in warnings):
            return wrap_empty(
                capability_id,
                "画布尚未上报状态，当前没有可用快照。",
                {"reason_code": reason} if reason else None,
                warnings=warnings,
            )
        if reason == "frontend_not_connected" or inner in {"blocked", "unavailable"}:
            return wrap_error(
                capability_id, "precondition_missing",
                "画布未连接，无法读取界面状态。",
                recovery_hint=recovery_hint_for("precondition_missing", capability_id),
                data={"reason_code": reason} if reason else None,
                warnings=warnings,
            )
    if inner in {"blocked", "unavailable"} and (
        capability_id.startswith("ui.") or capability_id == "view.sheet.render"
    ):
        code = classify_error(reason, " ".join(warnings), capability_id)
        message = _ui_error_message(capability_id, reason, warnings)
        return wrap_error(
            capability_id, code, message,
            recovery_hint=recovery_hint_for(code, capability_id),
            data={"reason_code": reason} if reason else None,
            warnings=warnings,
        )
    if capability_id.startswith("ui.") or capability_id == "view.sheet.render":
        if inner in {"ok", "accepted"}:
            data = _ui_data(raw)
            sheets = data.get("sheets") if isinstance(data, dict) else None
            regions = data.get("regions") if isinstance(data, dict) else None
            n = (
                len(sheets) if isinstance(sheets, list)
                else len(regions) if isinstance(regions, list)
                else len(data.get("opened_refs") or []) if capability_id in {"ui.show_sheet", "ui.show_scene"}
                else _list_count(data)
            )
            if capability_id == "ui.catalog.sheets" and not sheets:
                return wrap_empty(
                    capability_id, "目录在，但 0 页。", data,
                    warnings=warnings,
                )
            if capability_id == "ui.catalog.regions" and not regions:
                return wrap_empty(
                    capability_id, "本页目录在，但 0 个分区。", data,
                    warnings=warnings,
                )
            if capability_id == "ui.state.get" and not data.get("snapshot"):
                return wrap_empty(
                    capability_id,
                    "画布尚未上报状态，当前没有可用快照。",
                    {"reason_code": reason} if reason else None,
                    warnings=warnings,
                )
            if capability_id == "ui.selection.resolve":
                hits = data.get("hits") if isinstance(data.get("hits"), list) else []
                n = len(hits)
                miss = str(data.get("miss_reason") or "")
                refs = empty_refs()
                refs["objects"] = [
                    str(item.get("object_revision_ref"))
                    for item in hits
                    if isinstance(item, Mapping) and item.get("object_revision_ref")
                ]
                if not hits:
                    message = _selection_empty_summary(miss)
                    return wrap_empty(
                        capability_id, message, data,
                        warnings=warnings,
                    )
                summary = _ui_ok_summary(capability_id, inner, data, n)
                if data.get("truncated"):
                    return wrap_truncated(
                        capability_id,
                        f"{summary.rstrip('。')}；只列出前 {n} 条，还有命中未返回，请缩小选择范围后再查。",
                        data,
                        counts=empty_counts(total=None, returned=n, truncated=True),
                        refs=refs,
                        warnings=warnings,
                        next_hints=_selection_ok_hints(hits),
                    )
                return wrap_ok(
                    capability_id, summary, data,
                    counts=empty_counts(total=n, returned=n),
                    refs=refs,
                    warnings=warnings,
                    next_hints=_selection_ok_hints(hits),
                )
            summary = _ui_ok_summary(capability_id, inner, data, n)
            refs = empty_refs()
            artifact = data.get("artifact_ref")
            if artifact:
                refs["artifacts"] = [str(artifact)]
            return wrap_ok(
                capability_id, summary, data,
                counts=empty_counts(total=n if n else None, returned=n, truncated=False),
                refs=refs,
                warnings=warnings,
            )
    return None


def _refine_search(raw: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
    facts = [_as_card(item) for item in (raw.get("facts") or ()) if isinstance(item, Mapping)]
    warnings = list(raw.get("warnings") or [])
    truncated = "result_size_truncated" in warnings
    text = str(arguments.get("text") or "").strip()
    data = {
        "facts": facts,
        "emitted_fact_refs": list(raw.get("emitted_fact_refs") or [item.get("fact_ref") for item in facts]),
    }
    refs = empty_refs()
    refs["facts"] = [str(item) for item in data["emitted_fact_refs"] if item]
    limit = raw.get("limit") or arguments.get("limit")
    page = {"page": 1, "limit": int(limit or len(facts) or 20), "next": None}
    if not facts:
        query = f"『{text}』" if text else "给定条件"
        return wrap_empty(
            "ground.search_text",
            f"当前范围没有匹配{query}的 Ground 文本。",
            data,
            refs=refs,
            page=page,
            warnings=warnings,
        )
    counts = empty_counts(total=None, returned=len(facts), truncated=truncated)
    if truncated:
        warnings = list(dict.fromkeys([*warnings, "total_unknown"]))
        return wrap_truncated(
            "ground.search_text",
            f"图面文本命中若干条「{text or '查询'}」，本次返回 {len(facts)}。要看其余命中请换更具体的 text。",
            data,
            counts=counts,
            refs=refs,
            page=page,
            warnings=warnings,
        )
    return wrap_ok(
        "ground.search_text",
        f"图面文本命中 {len(facts)} 条「{text or '查询'}」。",
        data,
        counts=empty_counts(total=len(facts), returned=len(facts), truncated=False),
        refs=refs,
        page=page,
        warnings=warnings,
    )


def _named_refs(raw: Mapping[str, Any], arguments: Mapping[str, Any]) -> tuple[list[str], int]:
    """The fact_refs the executor looked up, and how many over its cap it left unread."""

    requested = [str(item) for item in (arguments.get("fact_refs") or ()) if str(item).strip()]
    queried = raw.get("queried_refs")
    if not isinstance(queried, (list, tuple)):
        return requested, 0
    named = [str(item) for item in queried if str(item).strip()]
    return named, max(len(requested) - len(named), 0)


def _with_payload_hints(envelope: dict[str, Any], raw: Mapping[str, Any]) -> dict[str, Any]:
    """``envelope`` with the executor's own next hints (``raw["next_hints"]``) before the standing ones."""

    extra = [dict(item) for item in raw.get("next_hints") or () if isinstance(item, Mapping)]
    if extra:
        envelope["next_hints"] = [*extra, *(envelope.get("next_hints") or ())][:HINT_LIMIT]
    return envelope


def _refine_query(raw: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
    cards = [_as_card(item) for item in (raw.get("facts") or ()) if isinstance(item, Mapping)]
    named, skipped = _named_refs(raw, arguments)
    found = {str(item.get("fact_ref") or "") for item in cards}
    missing = [item for item in named if item not in found]
    data: dict[str, Any] = {"facts": cards}
    refs = empty_refs()
    refs["facts"] = [str(item.get("fact_ref")) for item in cards if item.get("fact_ref")]
    warnings = list(raw.get("warnings") or [])
    if named and missing and not cards:
        return wrap_error(
            "ground.query", "not_found",
            f"这个 id 不在 Ground：{missing[0]}。",
            recovery_hint="先 catalog / search / browse 拿真 id。",
            data={"facts": [], "missing_refs": missing},
            details={"missing_refs": missing},
            warnings=warnings,
        )
    if missing:
        warnings.append("partial_not_found")
        data["missing_refs"] = missing
    clipped = sum(1 for item in cards if item.get("title_clipped"))
    if clipped:
        warnings.append(
            f"title_clipped：{clipped} 条事实的 title 超过 {CARD_TITLE_MAX} 字，只保留前 {CARD_TITLE_MAX - 1} 字"
            "并标 title_clipped: true，不能当原文引用；原文全文请用 ground.expand 按 fact_ref 取。"
        )
    if not cards:
        text = str(arguments.get("text") or "").strip()
        query = f"『{text}』" if text else "给定条件"
        return wrap_empty(
            "ground.query",
            f"查过了，没有匹配{query}的图纸事实。",
            data,
            refs=refs,
            warnings=warnings,
        )
    unit_note = "，bbox 单位 mm" if any(item.get("bbox") for item in cards) else ""
    summary = f"查到 {len(cards)} 条图纸事实{unit_note}。"
    if missing:
        summary = f"查到 {len(cards)} 条，另有 {len(missing)} 个 ref 不在图纸事实里。"
    if skipped:
        return wrap_truncated(
            "ground.query",
            f"{summary.rstrip('。')}；另有 {skipped} 个 fact_ref 超过单次上限未查，请分批再查。",
            data,
            counts=empty_counts(total=None, returned=len(cards), truncated=True),
            refs=refs,
            warnings=warnings,
        )
    if raw.get("truncated"):
        return wrap_truncated(
            "ground.query",
            f"查到 {len(cards)} 条图纸事实{unit_note}；还有结果未返回，请用更具体的 text 再查。",
            data,
            counts=empty_counts(total=None, returned=len(cards), truncated=True),
            refs=refs,
            warnings=list(dict.fromkeys([*warnings, "total_unknown"])),
        )
    return wrap_ok(
        "ground.query", summary, data,
        counts=empty_counts(total=len(cards) + len(missing), returned=len(cards), truncated=False),
        refs=refs,
        warnings=warnings,
    )


def _refine_expand(raw: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
    cards = [
        _as_card(item, extra=True)
        for item in (raw.get("facts") or ())
        if isinstance(item, Mapping)
    ]
    named, skipped = _named_refs(raw, arguments)
    found = {str(item.get("fact_ref") or "") for item in cards}
    missing = [item for item in named if item not in found]
    data: dict[str, Any] = {"facts": cards}
    refs = empty_refs()
    refs["facts"] = [str(item.get("fact_ref")) for item in cards if item.get("fact_ref")]
    warnings = list(raw.get("warnings") or [])
    if named and missing and not cards:
        return wrap_error(
            "ground.expand", "not_found",
            f"这个 id 不在 Ground：{missing[0]}。",
            recovery_hint="先 ground.search_text 拿真 id。",
            data={"facts": [], "missing_refs": missing},
            details={"missing_refs": missing},
            warnings=warnings,
        )
    if missing:
        warnings.append("partial_not_found")
        data["missing_refs"] = missing
    if not cards:
        return wrap_empty("ground.expand", "没有可展开的图纸事实。", data, refs=refs, warnings=warnings)
    summary = f"展开 {len(cards)} 条图纸事实（含 label/text/mark 标量）。"
    if skipped:
        return wrap_truncated(
            "ground.expand",
            f"{summary.rstrip('。')}；另有 {skipped} 个 fact_ref 超过单次上限未展开，请分批再展开。",
            data,
            counts=empty_counts(total=None, returned=len(cards), truncated=True),
            refs=refs,
            warnings=warnings,
        )
    return wrap_ok(
        "ground.expand",
        summary,
        data,
        counts=empty_counts(total=len(cards) + len(missing), returned=len(cards), truncated=False),
        refs=refs,
        warnings=warnings,
    )


def _refine_axis_grid(raw: dict[str, Any]) -> dict[str, Any]:
    labels = [str(item) for item in (raw.get("labels") or ()) if str(item)]
    warnings = list(raw.get("warnings") or [])
    refs = _refs_from_emitted(raw)
    items = list(raw.get("items") or [])
    if not items and labels:
        items = [{"label": label, "unit": "mm"} for label in labels]
    numeric = [item for item in labels if item.isdigit()]
    letter = [item for item in labels if item.isalpha()]
    data = {
        "labels": labels,
        "count": int(raw.get("count") or len(labels)),
        "unit": raw.get("unit") or "mm",
        "items": items,
        "emitted_fact_refs": list(raw.get("emitted_fact_refs") or []),
    }
    if numeric and letter:
        data["numeric"] = numeric
        data["letter"] = letter
        data["grid"] = f"{len(numeric)}x{len(letter)}"
    if raw.get("bbox") is not None:
        data["bbox"] = list(raw["bbox"])
    if raw.get("recovery_hint"):
        data["recovery_hint"] = raw["recovery_hint"]
    if raw.get("missing_source"):
        data["missing_source"] = raw["missing_source"]
    if not labels:
        hint = str(raw.get("recovery_hint") or (
            "当前 Ground 没有轴源事实。先 extract.sheet_census 认页，"
            "再调 extract.axis_grid 投影编译岛已 resolve 的轴网。"
            "不要打 stub extract.axis_extractor。"
        ))
        data["recovery_hint"] = hint
        return wrap_empty(
            "extract.axis_grid",
            "当前范围没有轴 / 轴号文字。",
            data,
            refs=refs,
            warnings=[item for item in warnings if item != "no_axis_source_facts"],
            recovery_hint=hint,
        )
    shown = "、".join(labels[:8])
    return wrap_ok(
        "extract.axis_grid",
        f"轴网已写入 {len(labels)} 根轴（{shown}），bbox 单位 mm。",
        data,
        counts=empty_counts(total=len(labels), returned=len(labels), truncated=False),
        refs=refs,
        warnings=warnings,
        provenance=_written_provenance("extract.axis_grid", raw),
    )


def _refine_census(raw: dict[str, Any]) -> dict[str, Any]:
    warnings = list(raw.get("warnings") or [])
    sheets = list(raw.get("sheets") or raw.get("items") or [])
    count = int(raw.get("sheet_count") or raw.get("count") or len(sheets))
    refs = _refs_from_emitted(raw)
    data = {
        "sheets": sheets,
        "count": count,
        "sheet_count": count,
        "labels": list(raw.get("labels") or []),
        "emitted_fact_refs": list(raw.get("emitted_fact_refs") or []),
        "reused": raw.get("reused"),
        "reused_count": raw.get("reused_count"),
    }
    if "compiler_catalog_unavailable" in warnings and count == 0 and not sheets:
        return wrap_error(
            "extract.sheet_census", "precondition_missing",
            "编译产物不可用。",
            recovery_hint="确认编译 outputs / workspace.json 已绑定当前项目。",
            data=data,
            warnings=warnings,
        )
    if count == 0:
        return wrap_empty(
            "extract.sheet_census",
            "目录在，但 0 页。",
            data,
            refs=refs,
            warnings=warnings,
        )
    sample = sheets[0] if sheets else {}
    title = str(sample.get("title") or (data["labels"][0] if data["labels"] else ""))
    drawing = str(sample.get("drawing_id") or title)
    extra = f"，例如 {title}（{drawing}）" if title else ""
    truncated = "result_size_truncated" in warnings
    builder = wrap_truncated if truncated else wrap_ok
    return builder(
        "extract.sheet_census",
        f"共 {count} 张图{extra}。",
        data,
        counts=empty_counts(total=count, returned=len(sheets) or count, truncated=truncated),
        refs=refs,
        warnings=warnings,
        provenance=_written_provenance("extract.sheet_census", raw),
    )


def _refine_region(raw: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
    warnings = list(raw.get("warnings") or [])
    items = list(raw.get("items") or [])
    labels = list(raw.get("labels") or [])
    count = int(raw.get("count") or len(items) or len(labels))
    refs = _refs_from_emitted(raw)
    page = {
        "page": int(raw.get("page") or arguments.get("page") or 1),
        "limit": int(raw.get("limit") or arguments.get("limit") or 16),
        "next": raw.get("next_page"),
    }
    data = {
        "items": items,
        "labels": labels,
        "count": count,
        "drawing_id": raw.get("drawing_id"),
        "sheet_counts": raw.get("sheet_counts") or {},
        "written_count": raw.get("written_count"),
        "reused": raw.get("reused"),
        "reused_count": raw.get("reused_count"),
        "page": page["page"],
        "limit": page["limit"],
        "next_page": page["next"],
        "emitted_fact_refs": list(raw.get("emitted_fact_refs") or []),
        "unit": "mm",
    }
    if "compiler_catalog_unavailable" in warnings and count == 0:
        return wrap_error(
            "extract.region_extractor", "precondition_missing",
            "编译产物不可用。",
            recovery_hint="确认编译 outputs 已绑定，或先跑 extract.sheet_census。",
            data=data,
            warnings=warnings,
        )
    if "unknown_drawing" in warnings:
        drawing = str(arguments.get("drawing_id") or raw.get("drawing_id") or "")
        return wrap_error(
            "extract.region_extractor", "not_found",
            f"这个 drawing_id 不在目录中：{drawing}。",
            recovery_hint="先 extract.sheet_census 拿真 drawing_id。",
            data=data,
            warnings=warnings,
            details={"drawing_id": drawing},
        )
    if count == 0 and not items:
        return wrap_empty(
            "extract.region_extractor",
            "当前页没有分区框。",
            data,
            refs=refs,
            page=page,
            warnings=warnings,
        )
    returned = len(items) or len(labels)
    truncated = page["next"] is not None or "result_size_truncated" in warnings
    summary = f"本页返回 {returned} 个分区，bbox 单位 mm。"
    if truncated:
        summary = f"分区共 {count} 个，本次返回 {returned}。用 page.next 续取。"
        return wrap_truncated(
            "extract.region_extractor", summary, data,
            counts=empty_counts(total=count, returned=returned, truncated=True),
            refs=refs, page=page, warnings=warnings,
            provenance=_written_provenance("extract.region_extractor", raw),
        )
    return wrap_ok(
        "extract.region_extractor", summary, data,
        counts=empty_counts(total=count, returned=returned, truncated=False),
        refs=refs, page=page, warnings=warnings,
        provenance=_written_provenance("extract.region_extractor", raw),
    )


def _refine_title(raw: dict[str, Any]) -> dict[str, Any]:
    warnings = list(raw.get("warnings") or [])
    fields = dict(raw.get("fields") or {})
    items = list(raw.get("items") or [])
    labels = list(raw.get("labels") or [])
    if not fields and items and isinstance(items[0], Mapping):
        fields = {key: items[0].get(key) for key in (
            "title", "sheet_name", "drawing_number", "sheet_no",
            "discipline", "scale", "field_source",
        )}
        fields = {key: value for key, value in fields.items() if value not in (None, "")}
    if fields.get("title") and not fields.get("sheet_name"):
        fields["sheet_name"] = fields["title"]
    if fields.get("drawing_number") and not fields.get("sheet_no"):
        fields["sheet_no"] = fields["drawing_number"]
    refs = _refs_from_emitted(raw)
    data = {
        "fields": fields,
        "items": items,
        "labels": labels,
        "count": int(raw.get("count") or len(items) or len(labels)),
        "emitted_fact_refs": list(raw.get("emitted_fact_refs") or []),
    }
    if "compiler_catalog_unavailable" in warnings and data["count"] == 0:
        return wrap_error(
            "extract.title_block_extractor", "precondition_missing",
            "编译产物不可用。",
            recovery_hint="确认编译 outputs 已绑定，或先跑 extract.sheet_census。",
            data=data,
            warnings=warnings,
        )
    if data["count"] == 0:
        return wrap_empty(
            "extract.title_block_extractor",
            "当前范围没有图签字段。",
            data,
            refs=refs,
            warnings=warnings,
        )
    title = str(fields.get("sheet_name") or fields.get("title") or (labels[0] if labels else "图签"))
    number = str(fields.get("sheet_no") or fields.get("drawing_number") or "")
    scale = str(fields.get("scale") or "")
    bits = [f"图签「{title}」"]
    if number:
        bits.append(f"图号 {number}")
    if scale:
        bits.append(f"比例 {scale}")
    return wrap_ok(
        "extract.title_block_extractor",
        "，".join(bits) + "。",
        data,
        counts=empty_counts(total=data["count"], returned=data["count"], truncated=False),
        refs=refs,
        warnings=warnings,
        provenance=_written_provenance("extract.title_block_extractor", raw),
    )


def _identity_page(
    raw: Mapping[str, Any], data: dict[str, Any],
) -> tuple[dict[str, Any] | None, bool]:
    """paginate_items' cursor (also copied into ``data``); truncated iff a next page exists."""

    if raw.get("page") is None:
        return None, "result_size_truncated" in (raw.get("warnings") or ())
    page = {
        "page": int(raw["page"]),
        "limit": int(raw.get("limit") or len(data.get("items") or ()) or 1),
        "next": raw.get("next_page"),
    }
    data.update({"page": page["page"], "limit": page["limit"], "next_page": page["next"]})
    return page, page["next"] is not None


def _wrap_identity(
    capability_id: str,
    summary: str,
    data: dict[str, Any],
    raw: Mapping[str, Any],
    *,
    refs: Mapping[str, Any],
    warnings: list[str],
) -> dict[str, Any]:
    page, truncated = _identity_page(raw, data)
    returned = len(data.get("items") or ())
    counts = empty_counts(total=data["count"], returned=returned, truncated=truncated)
    provenance = _written_provenance(capability_id, raw)
    if not truncated:
        return wrap_ok(
            capability_id, summary, data,
            counts=counts, refs=refs, page=page, warnings=warnings, provenance=provenance,
        )
    if page is not None:
        summary = f"{summary}本页 {returned}/{data['count']} 条，下一页用 page = {page['next']}。"
    return wrap_truncated(
        capability_id, summary, data,
        counts=counts, refs=refs, page=page, warnings=warnings, provenance=provenance,
    )


def _refine_annotation_object_end(raw: dict[str, Any]) -> dict[str, Any]:
    warnings = list(raw.get("warnings") or [])
    items = list(raw.get("items") or [])
    paired = int(raw.get("paired_count") or 0)
    unpaired = int(raw.get("unpaired_count") or 0)
    refs = _refs_from_emitted(raw)
    data = {
        "items": items,
        "count": int(raw.get("count") or len(items)),
        "paired_count": paired,
        "unpaired_count": unpaired,
        "reason_counts": raw.get("reason_counts") or {},
        "labels": list(raw.get("labels") or []),
        "emitted_fact_refs": list(raw.get("emitted_fact_refs") or []),
        "unit": "mm",
    }
    if "compiler_catalog_unavailable" in warnings and data["count"] == 0:
        return wrap_error(
            "extract.annotation_object_end", "precondition_missing",
            "编译产物不可用。",
            recovery_hint="确认编译 outputs 已绑定，或先跑 extract.sheet_census。",
            data=data, warnings=warnings,
        )
    if data["count"] == 0:
        return wrap_empty(
            "extract.annotation_object_end",
            "当前范围没有可绑定的标注。",
            data, refs=refs, warnings=warnings,
        )
    return _wrap_identity(
        "extract.annotation_object_end",
        f"标注对象端配对 {paired}，未配对 {unpaired}。禁止就近回退。",
        data, raw, refs=refs, warnings=warnings,
    )


def _refine_pingfa_beam_mark(raw: dict[str, Any]) -> dict[str, Any]:
    warnings = list(raw.get("warnings") or [])
    items = list(raw.get("items") or [])
    parsed = int(raw.get("parsed_count") or 0)
    unresolved = int(raw.get("unresolved_count") or 0)
    refs = _refs_from_emitted(raw)
    data = {
        "items": items,
        "count": int(raw.get("count") or len(items)),
        "parsed_count": parsed,
        "unresolved_count": unresolved,
        "reason_counts": raw.get("reason_counts") or {},
        "labels": list(raw.get("labels") or []),
        "emitted_fact_refs": list(raw.get("emitted_fact_refs") or []),
        "unit": "mm",
    }
    if "compiler_catalog_unavailable" in warnings and data["count"] == 0:
        return wrap_error(
            "extract.pingfa_beam_mark", "precondition_missing",
            "编译产物不可用。",
            recovery_hint="确认编译 outputs 已绑定，并先有标注行栈。",
            data=data, warnings=warnings,
        )
    if data["count"] == 0:
        return wrap_empty(
            "extract.pingfa_beam_mark",
            "当前范围没有平法梁注写候选。",
            data, refs=refs, warnings=warnings,
        )
    sample = next((item.get("mark") for item in items if item.get("mark")), "")
    extra = f"，例如 {sample}" if sample else ""
    return _wrap_identity(
        "extract.pingfa_beam_mark",
        f"平法梁注写解析 {parsed} 条，未解 {unresolved} 条{extra}。",
        data, raw, refs=refs, warnings=warnings,
    )


def _refine_storey_elevation_system(raw: dict[str, Any]) -> dict[str, Any]:
    warnings = list(raw.get("warnings") or [])
    discrepancies = list(raw.get("discrepancies") or [])
    sides = raw.get("sides") or {"architecture": [], "structure": []}
    refs = _refs_from_emitted(raw)
    data = {
        "items": list(raw.get("items") or []),
        "count": int(raw.get("count") or 0),
        "discrepancy_count": int(raw.get("discrepancy_count") or len(discrepancies)),
        "sides": sides,
        "discrepancies": discrepancies,
        "elevation_marks": list(raw.get("elevation_marks") or []),
        "labels": list(raw.get("labels") or []),
        "emitted_fact_refs": list(raw.get("emitted_fact_refs") or []),
        "unit": "m",
    }
    if "compiler_catalog_unavailable" in warnings and data["count"] == 0:
        return wrap_error(
            "extract.storey_elevation_system", "precondition_missing",
            "编译产物不可用。",
            recovery_hint="确认编译 outputs 已绑定，再调本能力收两侧层高。",
            data=data, warnings=warnings,
        )
    if data["count"] == 0 and not discrepancies:
        return wrap_empty(
            "extract.storey_elevation_system",
            "当前范围没有层高/标高证据。",
            data, refs=refs, warnings=warnings,
        )
    extra = f"，冲突 {data['discrepancy_count']} 条" if data["discrepancy_count"] else "，两侧未报冲突"
    return wrap_ok(
        "extract.storey_elevation_system",
        f"层高两侧已入证{extra}。禁止取平均或取一侧当真值。",
        data,
        counts=empty_counts(total=data["count"], returned=len(data["items"]), truncated=False),
        refs=refs, warnings=warnings,
        provenance=_written_provenance("extract.storey_elevation_system", raw),
    )


def _refine_column_schedule_table(raw: dict[str, Any]) -> dict[str, Any]:
    warnings = list(raw.get("warnings") or [])
    items = list(raw.get("items") or [])
    parsed = int(raw.get("parsed_count") or raw.get("identity_row_count") or 0)
    unresolved = int(raw.get("unresolved_count") or 0)
    refs = _refs_from_emitted(raw)
    data = {
        "items": items,
        "count": int(raw.get("count") or len(items)),
        "parsed_count": parsed,
        "unresolved_count": unresolved,
        "identity_row_count": int(raw.get("identity_row_count") or parsed),
        "reason_counts": raw.get("reason_counts") or {},
        "coverage": raw.get("coverage") or {},
        "labels": list(raw.get("labels") or []),
        "emitted_fact_refs": list(raw.get("emitted_fact_refs") or []),
        "unit": "mm",
    }
    if "compiler_catalog_unavailable" in warnings and data["count"] == 0:
        return wrap_error(
            "extract.column_schedule_table", "precondition_missing",
            "编译产物不可用。",
            recovery_hint="确认结施编译 outputs 已绑定，且表区已有格子。",
            data=data, warnings=warnings,
        )
    if data["count"] == 0:
        return wrap_empty(
            "extract.column_schedule_table",
            "当前范围没有柱表身份行。没有编号就不是身份。",
            data, refs=refs, warnings=warnings,
        )
    sample = next((item.get("mark") for item in items if item.get("mark")), "")
    extra = f"，例如 {sample}" if sample else ""
    if raw.get("source") == "section_detail":
        return _wrap_section_detail_schedule(data, raw, refs=refs, warnings=warnings, extra=extra)
    return _wrap_identity(
        "extract.column_schedule_table",
        f"柱表身份行 {parsed} 条{extra}。禁止抄到平面。",
        data, raw, refs=refs, warnings=warnings,
    )


def _wrap_section_detail_schedule(
    data: dict[str, Any],
    raw: Mapping[str, Any],
    *,
    refs: Mapping[str, Any],
    warnings: list[str],
    extra: str,
) -> dict[str, Any]:
    """Rows of section-detail column schedules, read and written by ``extract.column_extractor``
    (the only producer of those ``schedule_row`` facts): its refs are cited, never re-stamped."""

    capability_id = "extract.column_schedule_table"
    producer = str(raw.get("producer") or "extract.column_extractor")
    data["source"] = "section_detail"
    page, truncated = _identity_page(raw, data)
    returned = len(data["items"])
    summary = f"柱表行 {data['count']} 条（截面大样式柱表，由 {producer} 读出{extra}）。禁止抄到平面。"
    next_hints: list[Mapping[str, Any]] = []
    uncited = sum(1 for item in data["items"] if not item.get("fact_ref"))
    if uncited:
        args: dict[str, Any] = {"result_kind": "schedule_rows"}
        if raw.get("drawing_id"):
            args["drawing_ids"] = [str(raw["drawing_id"])]
        warnings = [*warnings, (
            f"uncited_rows：本页 {uncited} 条柱表行还没有被 {producer} 写入 Ground，没有 fact_ref；"
            f"要引用或画框，先调 {producer}（result_kind=schedule_rows），再引用它返回的 fact_ref。"
        )]
        next_hints.append({"tool": producer, "why": "写入本页没有 fact_ref 的柱表行，之后才能引用或画框", "args": args})
    next_hints.extend(_HINTS_OK[capability_id])
    counts = empty_counts(total=data["count"], returned=returned, truncated=truncated)
    provenance = {
        "producer": producer, "producer_version": str(raw.get("producer_version") or "1.0.0"),
    } if refs.get("facts") else None
    if not truncated:
        return wrap_ok(
            capability_id, summary, data, counts=counts, refs=refs, page=page,
            warnings=warnings, next_hints=next_hints, provenance=provenance,
        )
    if page is not None:
        summary = f"{summary}本页 {returned}/{data['count']} 条，下一页用 page = {page['next']}。"
    return wrap_truncated(
        capability_id, summary, data, counts=counts, refs=refs, page=page,
        warnings=warnings, next_hints=next_hints, provenance=provenance,
    )


def _refine_door_window_schedule(raw: dict[str, Any]) -> dict[str, Any]:
    warnings = list(raw.get("warnings") or [])
    items = list(raw.get("items") or [])
    parsed = int(raw.get("parsed_count") or raw.get("identity_row_count") or 0)
    unresolved = int(raw.get("unresolved_count") or 0)
    refs = _refs_from_emitted(raw)
    data = {
        "items": items,
        "count": int(raw.get("count") or len(items)),
        "parsed_count": parsed,
        "unresolved_count": unresolved,
        "identity_row_count": int(raw.get("identity_row_count") or parsed),
        "reason_counts": raw.get("reason_counts") or {},
        "labels": list(raw.get("labels") or []),
        "emitted_fact_refs": list(raw.get("emitted_fact_refs") or []),
        "unit": "mm",
    }
    if "compiler_catalog_unavailable" in warnings and data["count"] == 0:
        return wrap_error(
            "extract.door_window_schedule_extractor", "precondition_missing",
            "编译产物不可用。",
            recovery_hint="确认建施编译 outputs 已绑定，且门窗表 observations 存在。",
            data=data, warnings=warnings,
        )
    if data["count"] == 0:
        return wrap_empty(
            "extract.door_window_schedule_extractor",
            "当前范围没有门窗表身份行。没有编号就不是身份。",
            data, refs=refs, warnings=warnings,
        )
    sample = next((item.get("mark") for item in items if item.get("mark")), "")
    extra = f"，例如 {sample}" if sample else ""
    return _wrap_identity(
        "extract.door_window_schedule_extractor",
        f"门窗表身份行 {parsed} 条{extra}。禁止抄到平面。",
        data, raw, refs=refs, warnings=warnings,
    )


def _refine_section_index_reconcile(raw: dict[str, Any]) -> dict[str, Any]:
    warnings = list(raw.get("warnings") or [])
    items = list(raw.get("items") or [])
    bound = int(raw.get("bound_count") or 0)
    unbound = int(raw.get("unbound_count") or 0)
    refs = _refs_from_emitted(raw)
    data = {
        "items": items,
        "count": int(raw.get("count") or len(items)),
        "bound_count": bound,
        "unbound_count": unbound,
        "reason_counts": raw.get("reason_counts") or {},
        "discipline_counts": raw.get("discipline_counts") or {},
        "labels": list(raw.get("labels") or []),
        "emitted_fact_refs": list(raw.get("emitted_fact_refs") or []),
        "unit": "mm",
    }
    if "compiler_catalog_unavailable" in warnings and data["count"] == 0:
        return wrap_error(
            "extract.section_index_reconcile", "precondition_missing",
            "编译产物不可用。",
            recovery_hint="确认编译 outputs 已绑定，并先有图号目录。",
            data=data, warnings=warnings,
        )
    if data["count"] == 0:
        return wrap_empty(
            "extract.section_index_reconcile",
            "当前范围没有已发布的索引圈。",
            data, refs=refs, warnings=warnings,
        )
    return _wrap_identity(
        "extract.section_index_reconcile",
        f"索引对账 bound {bound}，unbound {unbound}。禁止就近猜绑。",
        data, raw, refs=refs, warnings=warnings,
    )


def _refine_structure_specialist_ground(raw: dict[str, Any]) -> dict[str, Any] | None:
    listed = [str(item) for item in (raw.get("emitted_fact_refs") or ()) if str(item).strip()]
    if not listed:
        return None
    total = max(int(raw.get("emitted_fact_ref_count") or 0), len(listed))
    summary = (
        f"已发布 {total} 条图纸事实，其中图纸候选 {int(raw.get('parsed_count') or 0)} 条"
        f"（{int(raw.get('unresolved_count') or 0)} 条需模型复核）。"
    )
    if len(listed) < total:
        summary += f"fact_ref 只列出 {len(listed)} 个，其余都已在图纸事实里，可用 ground.query 查询。"
    return wrap_ok(
        "extract.structure_specialist_ground", summary, _generic_data(raw),
        counts=empty_counts(total=total, returned=len(listed), truncated=len(listed) < total),
        refs=_refs_from_emitted(raw),
        warnings=[str(item) for item in (raw.get("warnings") or ()) if str(item).strip()],
        provenance=_written_provenance("extract.structure_specialist_ground", raw),
    )


def _refine_measure(raw: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
    distance = raw.get("distance")
    unit = str(raw.get("unit") or "mm")
    derivation = str(raw.get("derivation_ref") or "")
    refs = empty_refs()
    if derivation:
        refs["derivations"] = [derivation]
    data = {
        "distance": distance,
        "unit": unit,
        "derivation_ref": derivation,
    }
    left = _short_ref(arguments.get("a"))
    right = _short_ref(arguments.get("b"))
    if left and right:
        summary = f"{left} 到 {right} 为 {distance} {unit}。"
    else:
        summary = f"两点距离为 {distance} {unit}。"
    return wrap_ok(
        "compute.measure_distance",
        summary,
        data,
        counts=empty_counts(total=1, returned=1, truncated=False),
        refs=refs,
        provenance={"producer": "compute.measure_distance", "producer_version": "1.0.0"} if derivation else None,
    )


VIEW_BROWSE_LIMIT = 40
VIEW_ENTRY_LIMIT = 30
_RENDER_VIEW_IDS = frozenset({
    "view.render.request", "view.render.scene", "view.export.request",
})
_VIEW_FAIL_WARNINGS = {
    "unknown_reference": "not_found",
    "unknown_revision": "not_found",
    "preview_required": "invalid_args",
    "invalid_input": "invalid_args",
    "scope_denied": "scope_denied",
    "renderer_unavailable": "precondition_missing",
    "evidence_closure_failed": "scope_denied",
    "answer_publication_rejected": "scope_denied",
}


def _refine_compose(raw: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
    spec = raw.get("assembly_spec") if isinstance(raw.get("assembly_spec"), Mapping) else arguments
    spec = spec if isinstance(spec, Mapping) else {}
    object_type = str(raw.get("object_type") or spec.get("object_type") or "对象")
    properties = list(raw.get("property_names") or ())
    if not properties:
        properties = [
            str(item.get("property_name"))
            for item in (spec.get("properties") or ())
            if isinstance(item, Mapping) and item.get("property_name")
        ]
    slots = list(raw.get("unresolved_slots") or spec.get("unresolved_slots") or ())
    slot_names = [
        str(item.get("slot_name") if isinstance(item, Mapping) else item)
        for item in slots
        if item
    ]
    draft_ref = str(raw.get("draft_ref") or "").strip()
    persisted = bool(raw.get("persisted") or draft_ref)
    data: dict[str, Any] = {
        "object_type": object_type,
        "property_names": properties,
        "unresolved_slots": slot_names,
        "persisted": persisted,
    }
    if isinstance(raw.get("assembly_spec"), Mapping):
        data["assembly_spec"] = dict(raw["assembly_spec"])
    refs = empty_refs()
    if draft_ref:
        data["draft_ref"] = draft_ref
        refs["drafts"] = [draft_ref]
    n = len(properties) + len(slot_names)
    if persisted:
        summary = f"已组装 {object_type} 草案，{len(properties)} 个属性"
        if slot_names:
            summary += f"，{len(slot_names)} 个未决槽"
        summary += f"，draft_ref={draft_ref}。"
    else:
        summary = f"仅校验回声，未落库。组装了 {object_type}，{len(properties)} 个属性。"
    return wrap_ok(
        "workspace.compose", summary, data,
        counts=empty_counts(total=n or 1, returned=n or 1, truncated=False),
        refs=refs,
    )


def _refine_validate(raw: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any] | None:
    del arguments
    if "passed" not in raw and "results" not in raw:
        return None
    results = [item for item in (raw.get("results") or ()) if isinstance(item, Mapping)]
    failed: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    for item in results:
        card = {
            "validator_id": item.get("validator_id"),
            "reason_code": item.get("reason_code"),
            "message": item.get("message"),
        }
        card = {key: value for key, value in card.items() if value not in (None, "")}
        if item.get("required") and not item.get("passed"):
            failed.append(card)
        if item.get("issue_ref") or (item.get("required") and not item.get("passed")):
            issues.append(card)
    passed = bool(raw.get("passed")) if "passed" in raw else not failed
    data = {
        "passed": passed,
        "subject_ref": raw.get("subject_ref"),
        "failed_validators": failed,
        "issues": issues[:12],
        "issue_count": len(issues),
    }
    if passed:
        summary = "验证通过。"
    else:
        reasons = "、".join(
            str(item.get("reason_code") or item.get("validator_id") or "未通过")
            for item in failed[:3]
        ) or "未通过校验"
        summary = f"未通过：{reasons}。"
    return wrap_ok(
        "governance.validate", summary, data,
        counts=empty_counts(total=len(results), returned=len(failed) if not passed else len(results), truncated=False),
    )


def _refine_view(
    capability_id: str,
    raw: dict[str, Any],
    arguments: dict[str, Any],
) -> dict[str, Any]:
    warnings = [str(item) for item in (raw.get("warnings") or ()) if str(item).strip()]
    inner = str(raw.get("status") or "")
    descriptor = raw.get("view_descriptor") if isinstance(raw.get("view_descriptor"), Mapping) else {}
    entries = [item for item in (descriptor.get("entries") or ()) if isinstance(item, Mapping)]
    for warn in warnings:
        mapped = _VIEW_FAIL_WARNINGS.get(warn)
        if mapped:
            return wrap_error(
                capability_id, mapped,
                _view_fail_message(capability_id, warn),
                recovery_hint=recovery_hint_for(mapped, capability_id),
                data={"reason_code": warn, "view_status": inner or "blocked"},
                warnings=warnings,
            )
    joined = " ".join(warnings).casefold()
    if "outside the canonical revision closure" in joined:
        return wrap_error(
            capability_id, "scope_denied",
            "证据引用超出当前对象闭包。",
            recovery_hint=recovery_hint_for("scope_denied", capability_id),
            data={"view_status": inner or "blocked"},
            warnings=warnings,
        )
    artifacts = [str(item) for item in (raw.get("artifact_refs") or ()) if str(item).strip()]
    if capability_id in _RENDER_VIEW_IDS:
        return _refine_view_render(capability_id, raw, arguments, artifacts, warnings, inner)
    cards = [_view_card(item) for item in entries]
    if capability_id == "view.object.browse":
        if not cards:
            return wrap_empty(
                capability_id,
                "尚无已接受对象，先 compose+validate+commit。",
                {"cards": [], "publication_state": inner, "view_status": inner},
                warnings=warnings,
            )
        truncated = len(cards) > VIEW_BROWSE_LIMIT
        shown = cards[:VIEW_BROWSE_LIMIT]
        data = {"cards": shown, "publication_state": inner, "view_status": inner}
        refs = _view_refs(raw, shown)
        refs["objects"] = [str(card["ref"]) for card in shown if card.get("ref")]
        if truncated:
            return wrap_truncated(
                capability_id,
                f"已接受对象 {len(cards)} 个，本次返回 {len(shown)}。",
                data,
                counts=empty_counts(total=len(cards), returned=len(shown), truncated=True),
                refs=refs,
                warnings=warnings,
            )
        return wrap_ok(
            capability_id,
            f"已接受对象 {len(shown)} 个。",
            data,
            counts=empty_counts(total=len(shown), returned=len(shown), truncated=False),
            refs=refs,
            warnings=warnings,
        )
    if capability_id in {"view.2d.descriptor", "view.3d.readiness"}:
        label = "2D" if "2d" in capability_id else "3D"
        data = {
            "publication_state": inner,
            "view_status": inner,
            "readiness": inner,
            "cards": cards[:VIEW_ENTRY_LIMIT],
        }
        refs = _view_refs(raw, cards)
        if inner == "blocked":
            summary = f"{label} 几何尚未就绪。"
            return wrap_ok(
                capability_id, summary, data,
                counts=empty_counts(total=len(cards), returned=len(cards), truncated=False),
                refs=refs,
                warnings=list(dict.fromkeys(warnings)),
            )
        return wrap_ok(
            capability_id, f"{label} 描述已就绪。", data,
            counts=empty_counts(total=len(cards), returned=len(cards), truncated=False),
            refs=refs,
            warnings=warnings,
        )
    labels = {
        "view.object.card": "对象卡",
        "view.object.properties": "属性",
        "view.object.relations": "关系",
        "view.object.documents": "文档绑定",
        "view.evidence.trace": "证据",
        "view.governance.summary": "治理条目",
        "view.draft.preview": "草案",
        "view.answer.citations": "引用",
    }
    kind_label = labels.get(capability_id, "条目")
    if not cards and inner in {"accepted", "observed", "ok", "provisional_preview"}:
        return wrap_empty(
            capability_id,
            f"该对象没有{kind_label}。",
            {"cards": [], "publication_state": inner, "view_status": inner},
            warnings=warnings,
        )
    truncated = len(cards) > VIEW_ENTRY_LIMIT
    shown = cards[:VIEW_ENTRY_LIMIT]
    data = {
        "publication_state": inner,
        "view_status": inner,
        "preview": bool(raw.get("preview")),
        "cards": shown,
        "entry_count": len(cards),
    }
    if raw.get("object_revision_refs"):
        data["object_revision_refs"] = list(raw["object_revision_refs"])
    refs = _view_refs(raw, shown)
    summary = _view_data_summary(capability_id, shown, len(cards), arguments)
    if truncated:
        return wrap_truncated(
            capability_id, f"{summary} 已截断。", data,
            counts=empty_counts(total=len(cards), returned=len(shown), truncated=True),
            refs=refs,
            warnings=warnings,
        )
    return wrap_ok(
        capability_id, summary, data,
        counts=empty_counts(total=len(cards), returned=len(shown), truncated=False),
        refs=refs,
        warnings=warnings,
    )


def _refine_view_render(
    capability_id: str,
    raw: dict[str, Any],
    arguments: dict[str, Any],
    artifacts: list[str],
    warnings: list[str],
    inner: str,
) -> dict[str, Any]:
    real = [item for item in artifacts if item.startswith("artifact:") and not item.startswith("artifact:unsupported:")]
    if inner in {"blocked", "unavailable", "renderer_unavailable", "unsupported"} or not real:
        objects = [str(item) for item in (raw.get("object_revision_refs") or ()) if item]
        fail = {
            "view_status": inner or "blocked",
            "publication_state": inner,
        }
        if artifacts:
            fail["artifact_refs"] = artifacts
            fail["artifact_ref"] = artifacts[0]
        if objects:
            fail["object_revision_refs"] = objects
        if inner == "unsupported" or any("not configured" in item for item in warnings) or (
            artifacts and all(item.startswith("artifact:unsupported:") for item in artifacts)
        ):
            return wrap_error(
                capability_id, "precondition_missing",
                "渲染器未配置，没有可用产物。",
                recovery_hint=recovery_hint_for("precondition_missing", capability_id),
                data=fail,
                warnings=warnings,
            )
        return wrap_error(
            capability_id, "precondition_missing",
            "渲染未产出 artifact。",
            recovery_hint=recovery_hint_for("precondition_missing", capability_id),
            data=fail,
            warnings=warnings,
        )
    artifact = real[0]
    fmt = str(arguments.get("format") or "")
    dimension = str(arguments.get("dimension") or "")
    export_kind = str(arguments.get("export_kind") or "")
    dpi = _artifact_dpi(artifact)
    meaning = _render_meaning(capability_id, artifact, dimension, fmt, export_kind)
    data = {
        "artifact_ref": artifact,
        "artifact_refs": real,
        "meaning": meaning,
        "publication_state": inner,
        "view_status": inner,
        "format": fmt or None,
        "dimension": dimension or None,
        "export_kind": export_kind or None,
        "size_note": f"{dpi} DPI，不含像素。" if dpi else "产物为引用，不含像素。",
    }
    if dpi:
        data["dpi"] = dpi
    refs = empty_refs()
    refs["artifacts"] = real
    refs["objects"] = [str(item) for item in (raw.get("object_revision_refs") or ()) if item]
    if refs["objects"]:
        data["object_revision_refs"] = list(refs["objects"])
    return wrap_ok(
        capability_id, meaning, data,
        counts=empty_counts(total=len(real), returned=len(real), truncated=False),
        refs=refs,
        warnings=warnings,
    )


def _view_card(entry: Mapping[str, Any]) -> dict[str, Any]:
    value = entry.get("value")
    payload = _strip_hashes(value) if isinstance(value, Mapping) else {}
    kind = str(entry.get("entry_kind") or "")
    card: dict[str, Any] = {
        "kind": kind,
        "title": entry.get("name"),
        "ref": entry.get("record_ref"),
        "state": entry.get("state"),
    }
    if kind.endswith("_descriptor") or kind in {"2d_descriptor", "3d_descriptor"}:
        card["readiness"] = payload.get("readiness") or entry.get("state")
    else:
        for key in (
            "stable_key", "revision", "producer", "unit", "fact_kind",
            "dimension", "format", "export_kind", "scene_scope", "readiness",
        ):
            found = payload.get(key)
            if found not in (None, ""):
                card[key] = found
        if payload.get("unresolved_slots"):
            card["unresolved_slots"] = payload["unresolved_slots"]
        if not isinstance(value, Mapping) and value not in (None, ""):
            card["value"] = value
        elif isinstance(value, (str, int, float, bool)):
            card["value"] = value
        elif kind in {"property", "answer_fact"} and "value" in payload:
            scalar = payload.get("value")
            if isinstance(scalar, (str, int, float, bool)):
                card["value"] = scalar
    return {key: item for key, item in card.items() if item not in (None, "", [], {})}


def _view_refs(raw: Mapping[str, Any], cards: list[Mapping[str, Any]]) -> dict[str, list[str]]:
    refs = empty_refs()
    refs["objects"] = [str(item) for item in (raw.get("object_revision_refs") or ()) if item]
    refs["artifacts"] = [str(item) for item in (raw.get("artifact_refs") or ()) if item]
    refs["facts"] = [
        str(item) for item in (raw.get("evidence_refs") or ())
        if str(item).startswith("ground:")
    ]
    drafts = [
        str(item.get("ref"))
        for item in cards
        if str(item.get("kind") or "") == "draft" and item.get("ref")
    ]
    if drafts:
        refs["drafts"] = drafts
    return refs


def _view_data_summary(
    capability_id: str, cards: list[Mapping[str, Any]], total: int, arguments: Mapping[str, Any]
) -> str:
    if capability_id == "view.object.card":
        kinds = [str(item.get("kind") or "") for item in cards]
        n_prop = kinds.count("property")
        n_rel = kinds.count("relation")
        n_doc = kinds.count("document_binding")
        n_gov = sum(1 for item in kinds if item in {"issue", "decision"})
        return f"对象卡：{n_prop} 条属性 / {n_rel} 条关系 / {n_doc} 份文档 / {n_gov} 条治理。"
    if capability_id == "view.object.properties":
        return f"对象属性 {total} 条。"
    if capability_id == "view.object.relations":
        return f"对象关系 {total} 条。"
    if capability_id == "view.object.documents":
        return f"文档绑定 {total} 条。"
    if capability_id == "view.evidence.trace":
        card = cards[0] if cards else {}
        producer = card.get("producer") or "未知生产者"
        unit = card.get("unit")
        extra = f"，单位 {unit}" if unit else ""
        return f"证据 {card.get('title') or arguments.get('evidence_ref') or ''}，producer={producer}{extra}。"
    if capability_id == "view.governance.summary":
        kinds = [str(item.get("kind") or "") for item in cards]
        return f"治理摘要：议题 {kinds.count('issue')} / 决定 {kinds.count('decision')}。"
    if capability_id == "view.draft.preview":
        card = cards[0] if cards else {}
        slots = card.get("unresolved_slots") or []
        return f"草案预览 {card.get('title') or arguments.get('stable_key') or ''}，未决槽 {len(slots)}。"
    if capability_id == "view.answer.citations":
        return f"引用 {total} 条。"
    return f"{capability_id} 返回 {total} 项。"


def _view_fail_message(capability_id: str, reason: str) -> str:
    if reason == "unknown_reference":
        return f"{capability_id} 指名的修订或记录不存在。"
    if reason == "scope_denied":
        return "记录超出当前会话 View 范围。"
    if reason == "renderer_unavailable":
        return "渲染器未配置，没有可用产物。"
    if reason == "preview_required":
        return "草案预览必须显式传 preview=true。"
    return f"{capability_id} 未完成：{reason}。"


def _render_meaning(
    capability_id: str, artifact: str, dimension: str, fmt: str, export_kind: str
) -> str:
    if capability_id == "view.render.scene":
        return f"3D 场景 HTML 已排队，画布用 {artifact}。"
    if capability_id == "view.export.request":
        return f"导出 {export_kind or '产物'}（{fmt or 'file'}）已排队，用 {artifact}。"
    dim = dimension or "2d"
    return f"{dim.upper()} {fmt or '产物'} 已排队，画布用 {artifact}。"


def _artifact_dpi(artifact: str) -> int | None:
    tail = str(artifact or "").rstrip("/").split(":")[-1]
    if tail.isdigit():
        value = int(tail)
        if 36 <= value <= 600:
            return value
    return None


def _strip_hashes(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            key: _strip_hashes(child)
            for key, child in value.items()
            if key not in HASH_KEYS and key not in FORBIDDEN_DATA_KEYS
            and not str(key).endswith("_hash")
        }
    if isinstance(value, list):
        return [_strip_hashes(item) for item in value]
    return value


def _wrap_generic(
    capability_id: str,
    raw: dict[str, Any],
    arguments: dict[str, Any],
) -> dict[str, Any]:
    del arguments
    warnings = [str(item) for item in (raw.get("warnings") or ()) if str(item).strip()]
    inner = str(raw.get("status") or "")
    reason = str(raw.get("reason_code") or "")
    if inner in {"blocked", "unavailable"} and not raw.get("view_descriptor"):
        code = classify_error(reason, " ".join(warnings), capability_id)
        return wrap_error(
            capability_id, code,
            _ui_error_message(capability_id, reason, warnings),
            recovery_hint=recovery_hint_for(code, capability_id),
            data=_generic_data(raw),
            warnings=warnings,
        )
    data = _generic_data(raw)
    if inner in {"accepted", "observed", "blocked", "unsupported"}:
        data["publication_state"] = inner
        data["view_status"] = inner
    refs = _refs_from(None, data)
    n = _list_count(data)
    truncated = "result_size_truncated" in warnings or bool((raw.get("counts") or {}).get("truncated"))
    raw_counts = raw.get("counts") if isinstance(raw.get("counts"), Mapping) else {}
    if n == 0 and not _has_scalar_success(raw) and inner not in {"accepted", "observed", "ok"}:
        if "compiler_catalog_unavailable" in warnings:
            return wrap_error(
                capability_id, "precondition_missing",
                "编译产物不可用。",
                recovery_hint=recovery_hint_for("precondition_missing", capability_id),
                data=data,
                warnings=warnings,
            )
        return wrap_empty(
            capability_id,
            summarize(capability_id, data, status="empty"),
            data,
            refs=refs,
            warnings=warnings,
        )
    if truncated and n > 0:
        return wrap_truncated(
            capability_id,
            summarize(capability_id, data, status="truncated"),
            data,
            counts=empty_counts(
                total=raw_counts.get("total"),
                returned=int(raw_counts.get("returned") or n),
                truncated=True,
            ),
            refs=refs,
            warnings=warnings,
            provenance=_written_provenance(capability_id, raw),
        )
    summary = summarize(capability_id, data, status="ok")
    if inner == "blocked" and raw.get("view_descriptor"):
        summary = clip_summary(f"{capability_id} 已返回说明，几何尚未就绪。")
        warnings = list(dict.fromkeys([*warnings, *list(raw.get("reason_codes") or ())]))
    return wrap_ok(
        capability_id, summary, data,
        counts=empty_counts(total=n if n else None, returned=n, truncated=False),
        refs=refs,
        warnings=warnings,
        provenance=_written_provenance(capability_id, raw),
    )


def _generic_data(raw: Mapping[str, Any]) -> dict[str, Any]:
    skip = {"status", "reason_code", "capability_id"}
    data = {
        key: value
        for key, value in raw.items()
        if key not in skip and key not in HASH_KEYS
    }
    return _clean_data(data) or {}


def _ui_data(raw: Mapping[str, Any]) -> dict[str, Any]:
    keep = (
        "sheets", "regions", "snapshot", "artifact_ref", "opened_refs", "request_id",
        "hits", "miss_reason", "truncated", "limit",
    )
    data = {key: raw[key] for key in keep if key in raw and raw[key] not in (None, [], {})}
    command = raw.get("command")
    if isinstance(command, Mapping):
        slim = {
            key: command[key]
            for key in (
                "drawing_id", "view_mode", "region_id", "render_kind",
                "resolved_title", "fit", "scene_scope", "angle", "delta", "mode",
            )
            if command.get(key) not in (None, "")
        }
        if slim:
            data["command"] = slim
    if raw.get("reason_code"):
        data["reason_code"] = raw["reason_code"]
    if str(raw.get("status") or "") == "accepted":
        data["ack"] = "accepted"
    artifact = data.get("artifact_ref")
    if artifact:
        ref = str(artifact)
        if ref.startswith("artifact:render3d:"):
            data["meaning"] = f"3D 场景已切到画布，用 {ref}。"
            data["size_note"] = "SceneBundle HTML，不含像素。"
        else:
            dpi = _artifact_dpi(ref)
            data["meaning"] = f"2D 页栅格已就绪，画布用 {ref}。"
            data["size_note"] = f"{dpi} DPI 栅格，不含像素。" if dpi else "栅格产物，不含像素。"
            if dpi:
                data["dpi"] = dpi
    return data


def _ui_ok_summary(capability_id: str, inner: str, data: Mapping[str, Any], count: int) -> str:
    if capability_id == "ui.show_sheet":
        command = data.get("command") if isinstance(data.get("command"), Mapping) else {}
        title = str(command.get("resolved_title") or "")
        opened = data.get("opened_refs") or []
        drawing = ""
        if opened:
            drawing = str(opened[0]).split(":", 1)[-1]
        target = title or drawing or command.get("drawing_id") or "目标"
        return f"已切到 {target} 页。"
    if capability_id == "ui.show_scene":
        command = data.get("command") if isinstance(data.get("command"), Mapping) else {}
        label = str(command.get("resolved_title") or "")
        if not label:
            from cdm_ir.vnext.desktop_bridge.scene import scene_label
            label = scene_label(str(command.get("scene_scope") or ""))
        return f"已切到 {label} 场景。"
    if capability_id == "ui.rotate_view":
        command = data.get("command") if isinstance(data.get("command"), Mapping) else {}
        angle = command.get("angle")
        if angle in (0, 90, 180, 270):
            return f"已旋转到 {int(angle)}°。"
        return "已旋转图纸。"
    if capability_id == "ui.reset_view":
        return "已复位到适合窗口。"
    if capability_id == "ui.set_display_mode":
        command = data.get("command") if isinstance(data.get("command"), Mapping) else {}
        labels = {"shower": "展示器", "interactor": "交互器", "building": "主体模型"}
        label = labels.get(str(command.get("mode") or ""), "")
        return f"已切到{label}模式。" if label else "已切换展示模式。"
    if capability_id == "ui.catalog.sheets":
        return f"目录共 {count} 张图。"
    if capability_id == "ui.catalog.regions":
        return f"本页共 {count} 个分区。"
    if capability_id == "ui.selection.resolve":
        hits = data.get("hits") if isinstance(data.get("hits"), list) else []
        if not hits:
            return _selection_empty_summary(str(data.get("miss_reason") or ""))
        return _selection_hit_summary(hits)
    if capability_id == "ui.state.get":
        snapshot = data.get("snapshot") if isinstance(data.get("snapshot"), Mapping) else {}
        drawing = snapshot.get("drawing_id") or "当前页"
        labels = {"shower": "展示器", "interactor": "交互器", "building": "主体模型"}
        mode = snapshot.get("display_mode")
        if mode not in labels:
            if snapshot.get("view_mode") == "3d":
                mode = "building"
            elif snapshot.get("interaction_mode") in labels:
                mode = snapshot.get("interaction_mode")
            else:
                mode = "shower"
        rotation = snapshot.get("rotation", 0)
        if rotation not in (0, 90, 180, 270):
            rotation = 0
        return f"画布当前在 {drawing}，模式 {labels[str(mode)]}，旋转 {int(rotation)}°。"
    if capability_id == "view.sheet.render":
        ref = data.get("artifact_ref")
        dpi = data.get("dpi") or _artifact_dpi(str(ref or ""))
        if ref and dpi:
            return f"页渲染产物 {ref}，{dpi} DPI 栅格。"
        return f"页渲染产物 {ref}。" if ref else "页渲染已受理。"
    if inner == "accepted":
        return f"{capability_id} 已受理。"
    return summarize(capability_id, data, status="ok")


def _selection_ok_hints(hits: list[Any]) -> list[dict[str, str]]:
    """Source-aware next_hints. ground_fact must not lead with view.object.card."""

    ledger = False
    ground = False
    for item in hits:
        if not isinstance(item, Mapping):
            continue
        source = str(item.get("source") or "")
        if source == "ledger":
            ledger = True
        elif source == "ground_fact":
            ground = True
    if ledger:
        why = (
            "ledger 命中用 object_revision_ref 读参数卡；ground_fact 命中无参数卡，直接引用 preview"
            if ground
            else "用 object_revision_ref 读参数卡"
        )
        return [
            {"tool": "view.object.card", "why": why},
            {"tool": "ui.state.get", "why": "无入参时确认当前点选或框选"},
        ]
    if ground:
        return [
            {
                "tool": "ui.state.get",
                "why": "ground_fact 无参数卡，直接读本结果 preview，不要调 view.object.card",
            },
        ]
    return list(_HINTS_OK.get("ui.selection.resolve") or ())


def _selection_hit_summary(hits: list[Any]) -> str:
    """One-line resolve summary. ground_fact is not a compiler preview."""

    ledger = 0
    ground = 0
    compiler = 0
    for item in hits:
        if not isinstance(item, Mapping):
            continue
        source = str(item.get("source") or "")
        if source == "ledger":
            ledger += 1
        elif source == "ground_fact":
            ground += 1
        elif source == "compiler_preview":
            compiler += 1
    if ledger:
        extra = (
            f"，另有 {ground} 条观测事实（无参数卡，直接读 preview）"
            if ground
            else ""
        )
        return f"选中解析到 {ledger} 个已入账对象{extra}。"
    if ground:
        return (
            f"选中解析到 {ground} 条观测事实，尚未入账，无参数卡，请直接读 preview。"
        )
    if compiler:
        return f"选中解析到 {compiler} 个编译器预览对象，尚未入账。"
    return f"选中解析到 {len(hits)} 个命中。"


def _selection_empty_summary(miss_reason: str) -> str:
    if miss_reason == "no_selection":
        return "当前没有点选或框选，无法解析对象。"
    if miss_reason == "type_not_committed":
        return "该图元类型本波尚未入账，未命中规范化对象。"
    if miss_reason == "empty_region":
        return "框选区域内没有已入账或可预览的对象。"
    if miss_reason == "cross_project":
        return "选择不属于当前工程，已拒绝跨工程解析。"
    return "未命中规范化对象。"


def _ui_error_message(capability_id: str, reason: str, warnings: list[str]) -> str:
    if reason == "frontend_not_connected":
        return "画布未连接，展示没发出去。"
    if reason in {"unknown_sheet", "unknown_region", "unknown_drawing"}:
        return f"指名的对象不存在（{reason}）。"
    if reason == "invalid_input":
        return str(warnings[0]) if warnings else "参数不合法。"
    if reason == "unknown_project":
        return "项目目录不可用。"
    if reason == "scope_shard_missing":
        return "没有匹配 scene_scope 的 3D 场景包。"
    return f"{capability_id} 未完成：{reason or (warnings[0] if warnings else '未说明')}。"


def _as_card(item: Mapping[str, Any], *, extra: bool = False) -> dict[str, Any]:
    if item.get("fact_ref") and item.get("fact_kind") and "content_hash" not in item:
        allowed = {
            "fact_ref", "fact_kind", "title", "title_clipped", "producer", "unit", "bbox",
            "n_points", "evidence_class", "label", "text", "mark",
        }
        card = {key: value for key, value in item.items() if key in allowed}
        if card.get("bbox") and not card.get("unit"):
            card["unit"] = "mm"
        return card
    return fact_card(item, extra=extra)


def _record_payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    value = record.get("value")
    if not isinstance(value, Mapping):
        return {}
    payload = value.get("payload")
    return payload if isinstance(payload, Mapping) else value


def _card_title(record: Mapping[str, Any], payload: Mapping[str, Any]) -> str:
    for container in (payload, record):
        for key in ("title", "label", "text", "raw_text", "mark", "name"):
            found = container.get(key)
            if isinstance(found, (str, int, float)) and str(found).strip():
                return str(found).strip()
    return str(record.get("fact_kind") or "GroundFact")


def _card_bbox(record: Mapping[str, Any], payload: Mapping[str, Any]) -> list[float] | None:
    for container in (payload, record):
        box = bbox4(container.get("bbox") or container.get("extents"))
        if box is not None:
            return list(box)
    return None


def _is_xy(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) in (2, 3)
        and all(isinstance(item, (int, float)) and not isinstance(item, bool) for item in value)
    )


def _card_n_points(record: Mapping[str, Any], payload: Mapping[str, Any]) -> int | None:
    for container in (payload, record):
        found = container.get("n_points")
        if isinstance(found, int) and found >= 0:
            return found
        for key in ("vertices", "points"):
            ring = container.get(key)
            if isinstance(ring, (list, tuple)) and ring and all(_is_xy(item) for item in ring):
                return len(ring)
        for key in ("point", "center"):
            if _is_xy(container.get(key)):
                return 1
    return None


def _clean_data(data: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if data is None:
        return None
    cleaned: dict[str, Any] = {}
    for key, value in data.items():
        if key in FORBIDDEN_DATA_KEYS or key in HASH_KEYS:
            continue
        if value is None:
            continue
        if isinstance(value, str) and value.strip().casefold().startswith("data:image"):
            continue
        cleaned[key] = value
    return cleaned


def _refs_from(refs: Mapping[str, Any] | None, data: Mapping[str, Any] | None) -> dict[str, list[str]]:
    box = empty_refs()
    if isinstance(refs, Mapping):
        for key in box:
            box[key] = [str(item) for item in (refs.get(key) or ()) if str(item).strip()]
    payload = data or {}
    emitted = payload.get("emitted_fact_refs") or []
    if emitted and not box["facts"]:
        box["facts"] = [str(item) for item in emitted if str(item).strip()]
    derivation = payload.get("derivation_ref")
    if derivation and not box["derivations"]:
        box["derivations"] = [str(derivation)]
    artifact = payload.get("artifact_ref")
    artifacts = payload.get("artifact_refs")
    if artifact and not box["artifacts"]:
        box["artifacts"] = [str(artifact)]
    if isinstance(artifacts, list) and artifacts:
        box["artifacts"] = [str(item) for item in artifacts if str(item).strip()]
    draft = payload.get("draft_ref")
    if draft and not box["drafts"]:
        box["drafts"] = [str(draft)]
    objects = payload.get("object_revision_refs")
    if isinstance(objects, list) and objects and not box["objects"]:
        box["objects"] = [str(item) for item in objects if str(item).strip()]
    return box


def _refs_from_emitted(raw: Mapping[str, Any]) -> dict[str, list[str]]:
    refs = empty_refs()
    refs["facts"] = [str(item) for item in (raw.get("emitted_fact_refs") or ()) if str(item)]
    return refs


def _written_provenance(capability_id: str, raw: Mapping[str, Any]) -> dict[str, str] | None:
    if raw.get("emitted_fact_refs") or raw.get("derivation_ref"):
        return {"producer": capability_id, "producer_version": "1.0.0"}
    return None


def _list_count(data: Mapping[str, Any] | None) -> int:
    if not data:
        return 0
    for key in (
        "facts", "items", "sheets", "regions", "labels", "emitted_fact_refs", "cards",
        "documents", "sections", "hits", "findings",
    ):
        value = data.get(key)
        if isinstance(value, list):
            return len(value)
    if data.get("count") is not None:
        try:
            return int(data["count"])
        except (TypeError, ValueError):
            return 0
    return 0


def _has_scalar_success(raw: Mapping[str, Any]) -> bool:
    return any(key in raw for key in (
        "distance", "assembly_spec", "derivation_ref", "artifact_ref",
        "draft_ref", "passed", "artifact_refs",
    ))


def _short_ref(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text.split(":")[-1][:16]


def _one_line(text: str) -> str:
    return " ".join(str(text).split())[:240]


def _human_denied_message(capability_id: str, code: str, raw: str) -> str:
    text = _one_line(raw)
    if code == "not_enabled":
        return f"本波未启用 {capability_id}。"
    if code == "precondition_missing" and "index" in text.casefold():
        return "Ground 索引不存在，请先建立索引。"
    if code == "precondition_missing" and "point" in text.casefold():
        return "量距失败：目标没有 point/center/bbox。"
    if code == "precondition_missing" and "writer" in text.casefold():
        return f"{capability_id} 缺少 Ground 写入器。"
    if code == "not_found" and capability_id == "governance.validate":
        return "这个 context_token 不存在。"
    if code == "not_found":
        return f"指名的 ref 不在 Ground（{capability_id}）。"
    if code == "scope_denied":
        return "引用超出当前会话闭集。"
    if code == "invalid_args":
        return f"{capability_id} 参数不合法。"
    if code == "precondition_missing" and capability_id.startswith("view."):
        return f"{capability_id} 缺少 ViewService 或渲染器。"
    if "PermissionError" in text or "Traceback" in text:
        return f"{capability_id} 失败。"
    return f"{capability_id} 失败：{text}" if text else f"{capability_id} 失败。"


def _assert_safe_text(envelope: Mapping[str, Any]) -> None:
    blob = str(envelope.get("summary") or "")
    if "Traceback" in blob or "PermissionError" in blob:
        raise ValueError("envelope summary leaked exception text")


def _normalize_envelope(raw: Mapping[str, Any], capability_id: str) -> dict[str, Any]:
    payload = dict(raw)
    payload.setdefault("capability_id", capability_id)
    payload.setdefault("counts", empty_counts(total=None, returned=_list_count(payload.get("data"))))
    payload.setdefault("refs", empty_refs())
    payload.setdefault("warnings", [])
    payload.setdefault("next_hints", hints(capability_id, str(payload.get("status") or "ok")))
    payload.setdefault("page", None)
    payload.setdefault("error", None)
    payload.setdefault("data", payload.get("data"))
    return payload


__all__ = [
    "BUDGET_LIMITS",
    "COMPOSE_DATA_PROPERTIES",
    "ENVELOPE_SCHEMA",
    "ERROR_CODES",
    "EXTRACT_DATA_PROPERTIES",
    "GROUND_DATA_PROPERTIES",
    "LIVE_EXTRACT",
    "MEASURE_DATA_PROPERTIES",
    "PLAN_DATA_PROPERTIES",
    "STATUSES",
    "UI_DATA_PROPERTIES",
    "VALIDATE_DATA_PROPERTIES",
    "VIEW_DATA_PROPERTIES",
    "classify_error",
    "clip_summary",
    "empty_counts",
    "empty_refs",
    "envelope_output_schema",
    "executor_view",
    "fact_card",
    "publication_view",
    "from_executor_payload",
    "from_runtime_denied",
    "hints",
    "host_rendered_bytes",
    "host_rendered_text",
    "is_envelope",
    "is_envelope_schema",
    "recovery_hint_for",
    "result_size_recovery",
    "size_narrowing_advice",
    "stub_recovery",
    "summarize",
    "wrap_empty",
    "wrap_error",
    "wrap_ok",
    "wrap_truncated",
]
