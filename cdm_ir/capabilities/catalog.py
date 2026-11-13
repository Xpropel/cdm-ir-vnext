"""Full six-category capability catalog. Exemplar executors may be stubs."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from cdm_ir.capabilities.assist_tools import assist_resolve_spec, executors as assist_executors
from cdm_ir.capabilities.column_slab_tools import column_extractor_spec, slab_extractor_spec
from cdm_ir.capabilities.wall_tools import wall_extractor_spec
from cdm_ir.capabilities.compute_tools import compute_executors
from cdm_ir.capabilities.drawing_scope import DRAWING_IDS_FIELD, DRAWING_IDS_MAX, drawing_ids_property, per_drawing
from cdm_ir.capabilities.envelope import (
    EXTRACT_DATA_PROPERTIES,
    GROUND_DATA_PROPERTIES,
    MEASURE_DATA_PROPERTIES,
    PLAN_DATA_PROPERTIES,
    envelope_output_schema,
)
from cdm_ir.capabilities.extract_tools import SEARCH_TEXT_MAX_ITEMS, extract_executors
from cdm_ir.capabilities.paging import (
    ENVELOPE_ITEM_LIMIT,
    INLINE_BUDGET,
    REGION_DEFAULT_LIMIT,
    REGION_MAX_LIMIT,
    page_policy,
)
from cdm_ir.capabilities.findings_pending_tools import executors as findings_pending_executors
from cdm_ir.capabilities.findings_pending_tools import findings_pending_spec
from cdm_ir.capabilities.member_plan_tools import executors as member_plan_executors
from cdm_ir.capabilities.member_plan_tools import member_against_plan_spec
from cdm_ir.capabilities.plan_consistency_tools import (
    executors as plan_consistency_executors,
    plan_consistency_scan_spec,
)
from cdm_ir.capabilities.plan_overview_tools import executors as plan_overview_executors, plan_overview_check_spec
from cdm_ir.capabilities.plan_documents_tools import (
    CATALOG_DOCUMENTS_INPUT,
    DOCUMENTS_DATA_PROPERTIES,
    LOCATE_DATA_PROPERTIES,
    LOCATE_LIMIT_MAX,
    PLAN_LOCATE_INPUT,
    plan_documents_executors,
)
from cdm_ir.capabilities.plan_tools import CARD_LIMIT, PLAN_READ_DATA_PROPERTIES, PLAN_READ_LIMIT_MAX, plan_executors
from cdm_ir.capabilities.plan_image_tools import plan_image_executors, plan_image_reads, plan_read_images_spec
from cdm_ir.capabilities.requirement_plan_tools import executors as requirement_plan_executors
from cdm_ir.capabilities.requirement_plan_tools import requirements_against_plan_spec
from cdm_ir.capabilities.review_findings_tools import (
    LIST_DATA_PROPERTIES,
    LIST_LIMIT_MAX,
    RECORD_DATA_PROPERTIES,
    REVIEW_FINDINGS_LIST_INPUT,
    REVIEW_FINDINGS_RECORD_INPUT,
    findings_executors,
)
from cdm_ir.capabilities.review_tools import (
    MAX_COVERAGE_DETAILS,
    MAX_EVIDENCE_CARDS,
    MAX_FINDING_CARDS,
    RELATED_NOTES_PER_PAGE,
    review_executors,
)
from cdm_ir.capabilities.skeleton_tools import executors as skeleton_executors, project_skeleton_spec
from cdm_ir.capabilities.beam_tools import beam_extractor_spec, executors as beam_executors
from cdm_ir.capabilities.foundation_tools import executors as foundation_executors, foundation_extractor_spec
from cdm_ir.capabilities.models import CapabilitySpec, ResultSizePolicy
from cdm_ir.capabilities.registry import CapabilityRegistry
from cdm_ir.capabilities.stubs import not_enabled_executor
from cdm_ir.review.evidence_boxes import drawing_catalog


JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
ALL_SCOPE_FIELDS = (
    "project_ref", "drawing_ref", "sheet_ref", "region_ref", "building_ref",
    "storey_ref", "discipline",
)
APPROVED_GROUND_WRITERS = frozenset((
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
    "extract.structure_specialist_ground",
    "extract.column_extractor",
    "extract.slab_extractor",
    "compute.measure_distance",
    "plan.intake",
))

CLOSED_OBJECT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {},
}
FACT_REFS_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "fact_refs": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
        },
    },
}
EXTRACT_OUTPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "emitted_fact_refs": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
        "warnings": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "labels": {"type": "array", "items": {"type": "string"}},
        "count": {"type": "integer", "minimum": 0},
        "bbox": {
            "type": "array",
            "prefixItems": [
                {"type": "number"}, {"type": "number"},
                {"type": "number"}, {"type": "number"},
            ],
            "items": False,
            "minItems": 4,
            "maxItems": 4,
        },
        "sheet_count": {"type": "integer", "minimum": 0},
        "written_count": {"type": "integer", "minimum": 0},
        "reused_count": {"type": "integer", "minimum": 0},
        "reused": {"type": "boolean"},
        "page": {"type": "integer", "minimum": 1},
        "limit": {"type": "integer", "minimum": 1},
        "next_page": {"type": "integer", "minimum": 1},
        "drawing_id": {"type": "string"},
        "sheet_counts": {
            "type": "object",
            "additionalProperties": {"type": "integer", "minimum": 0},
        },
        "unit": {"type": "string"},
        "items": {"type": "array", "items": {"type": "object"}},
        "fields": {"type": "object"},
        "sheets": {"type": "array", "items": {"type": "object"}},
        "sheet_no": {"type": "string"},
        "sheet_name": {"type": "string"},
        "recovery_hint": {"type": "string"},
        "missing_source": {"type": "string"},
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
        "discrepancies": {"type": "array", "items": {"type": "object"}},
        "elevation_marks": {"type": "array"},
        "coverage": {"type": "object"},
        "discipline_counts": {"type": "object"},
    },
}
REGION_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "drawing_id": {"type": "string", "minLength": 1},
        "page": {"type": "integer", "minimum": 1},
        "limit": {
            "type": "integer", "minimum": 1,
            "description": f"每页最多 {REGION_MAX_LIMIT} 条，超出按 {REGION_MAX_LIMIT} 返回",
        },
    },
}
DRAWING_FACT_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "drawing_id": {"type": "string", "minLength": 1},
        "fact_refs": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
        },
    },
}
# Tools that read one drawing a call (``drawing_id``) given ``drawing_ids`` (``per_drawing``).
PER_DRAWING_EXTRACTORS = (
    "extract.annotation_object_end",
    "extract.column_schedule_table",
    "extract.door_window_schedule_extractor",
    "extract.pingfa_beam_mark",
    "extract.section_index_reconcile",
    "extract.structure_wall_band_extractor",
)
DRAWING_FACT_PAGE_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"要读的图，必填（只按 fact_refs 展开时可省），1～{DRAWING_IDS_MAX} 张：写 ui.catalog.sheets 的 drawing_id，"
            "标题栏图号（如 10/33）也认；多张图按图分组返回，看更多图就分批调用"
        ),
        "fact_refs": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
        },
        "page": {"type": "integer", "minimum": 1},
        "limit": {
            "type": "integer", "minimum": 1,
            "description": f"每页最多 {ENVELOPE_ITEM_LIMIT} 条，超出按 {ENVELOPE_ITEM_LIMIT} 返回",
        },
    },
}
IDENTITY_PAGE_NOTE = (
    f"每页 limit 默认且最多 {ENVELOPE_ITEM_LIMIT}，超出按 {ENVELOPE_ITEM_LIMIT} 返回，翻页用 page"
)
SEARCH_TEXT_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": [DRAWING_IDS_FIELD],
    "properties": {
        "text": {"type": "string"},
        "limit": {
            "type": "integer", "minimum": 1,
            "description": f"最多 {SEARCH_TEXT_MAX_ITEMS} 条，超出按 {SEARCH_TEXT_MAX_ITEMS} 返回",
        },
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"在哪几张图里查，必填，1～{DRAWING_IDS_MAX} 张：写 ui.catalog.sheets 的 drawing_id，标题栏图号（如 06/33）也认；"
            "用户问的是正在看的图就传 ui.state.get 的当前图；多张图按图分组返回，其他图上还有命中时会提示在哪些图"
        ),
    },
}
MEASURE_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["a", "b"],
    "properties": {
        "a": {"type": "string", "minLength": 1},
        "b": {"type": "string", "minLength": 1},
    },
}
MEASURE_OUTPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "distance": {"type": "number"},
        "unit": {"type": "string"},
        "derivation_ref": {"type": "string", "minLength": 1},
        "warnings": {"type": "array", "items": {"type": "string", "minLength": 1}},
    },
}
ADMIN_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {"source_ref": {"type": "string", "minLength": 1}},
}
PLAN_INTAKE_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "inbox_entry_id": {"type": "string"},
    },
}
PLAN_LIST_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {
        # Larger limits are clamped to 20 with a warning by the executor.
        "limit": {"type": "integer", "minimum": 1},
    },
}
PLAN_SECTIONS_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id"],
    "properties": {
        "inbox_entry_id": {"type": "string", "minLength": 1},
    },
}
PLAN_SEARCH_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "text": {"type": "string"},
        "member_id": {"type": "string"},
        "param_type": {"type": "string"},
        "inbox_entry_id": {"type": "string"},
        # Larger limits are clamped to 20 with a warning by the executor.
        "limit": {"type": "integer", "minimum": 1},
    },
}
PLAN_CROSS_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": [DRAWING_IDS_FIELD],
    "properties": {
        "inbox_entry_id": {"type": "string"},
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"拿来对账的图，必填，1～{DRAWING_IDS_MAX} 张（写 ui.catalog.sheets 的 drawing_id，标题栏图号也认）："
            "按方案参数涉及的构件挑对应的平面、配筋或详图；只用这几张图上的图纸事实对账，看更多图就分批调用"
        ),
        "member_id": {"type": "string"},
        "param_types": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
        "statuses": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
        "severities": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
    },
}
PLAN_ANNOTATE_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id", "annotations"],
    "properties": {
        "inbox_entry_id": {"type": "string", "minLength": 1},
        "annotations": {
            "type": "array",
            "minItems": 1,
            "maxItems": 100,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["finding_id", "comment"],
                "anyOf": [
                    {"required": ["anchor_text"]},
                    {"required": ["anchor"]},
                ],
                "properties": {
                    "finding_id": {"type": "string", "minLength": 1},
                    "anchor_text": {"type": "string", "minLength": 1},
                    "anchor": {"type": "string", "minLength": 1},
                    "comment": {"type": "string", "minLength": 1, "maxLength": 4000},
                    "severity": {"type": "string", "maxLength": 40},
                    "category": {"type": "string", "maxLength": 80},
                },
            },
        },
    },
}
PLAN_READ_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id"],
    "properties": {
        "inbox_entry_id": {"type": "string", "minLength": 1},
        "offset": {"type": "integer", "minimum": 0},
        # Larger limits are clamped to 50 with a warning by the executor.
        "limit": {"type": "integer", "minimum": 1},
        "section": {"type": "string"},
    },
}
DRAWING_EVIDENCE_FOR_PLAN_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id", DRAWING_IDS_FIELD],
    "properties": {
        "inbox_entry_id": {"type": "string", "minLength": 1},
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"取证据的图，必填，1～{DRAWING_IDS_MAX} 张：写 ui.catalog.sheets 的 drawing_id，标题栏图号（如 06/33）也认。"
            "按属性组从目录挑：强度、抗渗、保护层等通用要求看结构设计总说明类图，构件参数看对应的平面、配筋或详图；"
            "只返回这几张图的卡片（多张图按图分组），看更多图就分批调用"
        ),
        "filters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "offset": {"type": "integer", "minimum": 0},
                # Larger limits are clamped to MAX_EVIDENCE_CARDS with a warning by the executor.
                "limit": {"type": "integer", "minimum": 1},
                "properties": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "description": (
                        "按卡片 property 筛选；一组属性随页带上主题相关的通则（排在可判卡片之后），"
                        "写 note.general 则返回范围内全部通则"
                    ),
                },
                "object_classes": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                },
                "review_routes": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                },
            },
        },
    },
}
FULL_PLAN_REVIEW_INPUT = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id", DRAWING_IDS_FIELD],
    "properties": {
        "inbox_entry_id": {"type": "string", "minLength": 1},
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"拿来对账的图，必填，1～{DRAWING_IDS_MAX} 张（写 ui.catalog.sheets 的 drawing_id，标题栏图号也认）："
            "先给结构设计总说明类图，再按方案类型加对应构件的平面、配筋或详图；只用这几张图的候选对账，"
            "其他图上还有候选时会提示在哪些图，看更多图就分批调用"
        ),
        "filters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "classifications": {
                    "type": "array",
                    "items": {"type": "string", "enum": [
                        "consistent", "direct_conflict", "missing_in_plan",
                        "missing_in_drawing", "scope_mismatch",
                        "scheme_internal_conflict", "unresolved",
                    ]},
                },
                "priorities": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["P0", "P1", "insufficient"]},
                },
                "needs_model_review": {"type": "boolean"},
                "properties": {"type": "array", "items": {"type": "string", "minLength": 1}},
                # Larger limits are clamped to 20 with a warning by the executor.
                "limit": {"type": "integer", "minimum": 1},
                "offset": {"type": "integer", "minimum": 0},
            },
        },
        "coverage": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "plan_status": {"type": "string", "enum": ["complete", "partial"]},
                "include_details": {
                    "type": "boolean",
                    "description": f"附上各图纸覆盖记录的 status 与计数（最多 {MAX_COVERAGE_DETAILS} 条）",
                },
            },
        },
    },
}

CONSTITUTION_CAPABILITY_IDS: tuple[str, ...] = (
    "ground.query",
    "ground.expand",
    "ground.search_text",
    "extract.sheet_census",
    "extract.axis_extractor",
    "extract.column_extractor",
    "extract.table_extractor",
    "extract.annotation_extractor",
    "extract.dimension_extractor",
    "extract.line_bucket_extractor",
    "extract.block_census_extractor",
    "extract.index_bubble",
    "extract.index_crossref",
    "extract.legend",
    "extract.storey_height",
    "extract.level_elevation",
    "extract.vertical_system",
    "extract.slab_extractor",
    "extract.beam_extractor",
    "extract.foundation_extractor",
    "extract.structure_wall_band_extractor",
    "extract.structure_schedule_row_extractor",
    "extract.wall_leaf_extractor",
    "extract.door_extractor",
    "extract.window_extractor",
    "extract.opening_symbol_extractor",
    "extract.area_note_extractor",
    "extract.door_window_schedule_extractor",
    "extract.opening_sill_height",
    "extract.annotation_object_end",
    "extract.pingfa_beam_mark",
    "extract.storey_elevation_system",
    "extract.column_schedule_table",
    "extract.section_index_reconcile",
    "extract.project_skeleton",
    "compute.measure_distance",
    "workspace.compose",
    "governance.validate",
    "view.object.browse",
    "view.object.card",
    "view.object.properties",
    "view.object.relations",
    "view.object.documents",
    "view.evidence.trace",
    "view.governance.summary",
    "view.draft.preview",
    "view.answer.citations",
    "view.2d.descriptor",
    "view.3d.readiness",
    "view.render.request",
    "view.render.scene",
    "view.export.request",
    "ui.state.get",
    "ui.selection.resolve",
    "ui.catalog.sheets",
    "ui.catalog.regions",
    "ui.show_sheet",
    "ui.show_plan_check",
    "ui.show_scene",
    "ui.rotate_view",
    "ui.reset_view",
    "ui.set_display_mode",
    "view.sheet.render",
    "plan.list",
    "plan.read",
    "plan.sections",
    "plan.search",
    "plan.cross_check",
    "plan.consistency_scan",
    "review.plan_overview_check",
    "review.full_plan_against_drawings",
    "review.drawing_evidence_for_plan",
    "review.member_against_plan",
    "review.requirements_against_plan",
    "review.findings.pending",
    "plan.annotate_review",
    "review.findings.record",
    "review.findings.list",
    "ui.reveal_findings",
    "ui.catalog.documents",
    "plan.locate",
    "assist.resolve",
    "plan.read_images",
)

_EXTRACT_STUBS: tuple[tuple[str, str, str], ...] = (
    ("extract.axis_extractor", "common", "legacy axis extractor pipeline (not enabled)"),
    ("extract.table_extractor", "common", "extract table cells"),
    ("extract.annotation_extractor", "common", "extract annotations"),
    ("extract.dimension_extractor", "common", "extract dimensions"),
    ("extract.line_bucket_extractor", "common", "extract line buckets"),
    ("extract.block_census_extractor", "common", "extract block census"),
    ("extract.index_bubble", "common", "extract index bubbles"),
    ("extract.index_crossref", "common", "extract index cross-references"),
    ("extract.legend", "common", "extract legend samples"),
    ("extract.storey_height", "common", "extract storey heights"),
    ("extract.level_elevation", "common", "extract level elevations"),
    ("extract.vertical_system", "common", "extract vertical systems"),
    ("extract.structure_schedule_row_extractor", "structure", "extract structure schedule rows"),
    ("extract.wall_leaf_extractor", "architecture", "extract wall leaves"),
    ("extract.door_extractor", "architecture", "extract doors"),
    ("extract.window_extractor", "architecture", "extract windows"),
    ("extract.opening_symbol_extractor", "architecture", "extract opening symbols"),
    ("extract.area_note_extractor", "architecture", "extract area notes"),
    ("extract.opening_sill_height", "architecture", "extract evidenced opening sill heights (not enabled)"),
)

_INTERNAL_COMPUTE: tuple[tuple[str, str], ...] = (
    ("deterministic.compute.geometry", "internal geometry operations; not LLM-granted"),
    ("deterministic.compute.rectilinear_cells", "internal rectilinear cell extraction"),
    ("deterministic.compute.atomic_faces", "internal atomic face extraction"),
)


def build_full_catalog(
    registry: CapabilityRegistry,
    *,
    index: Any | None = None,
    view_service: Any | None = None,
    view_scope: Any | None = None,
    view_renderer: Any | None = None,
    validation_engine: Any | None = None,
    validation_context_resolver: Any | None = None,
    executors: Mapping[str, Callable[..., Any]] | None = None,
    intake_port: Any | None = None,
    plan_inbox: Any | None = None,
    findings_store: Any | None = None,
    compiler_outputs_dir: Any | None = None,
    assist: Any | None = None,
) -> CapabilityRegistry:
    del view_scope, view_renderer
    del validation_engine, validation_context_resolver
    overlay = assist.overlay(index=index) if assist is not None else None
    bound = {
        **extract_executors(
            index, intake_port=intake_port, compiler_outputs_dir=compiler_outputs_dir,
            assist_overlay=overlay,
        ),
        **compute_executors(),
        **plan_executors(
            index, plan_inbox=plan_inbox, image_reads=plan_image_reads(assist), compiler_outputs_dir=compiler_outputs_dir,
        ),
        **review_executors(index, compiler_outputs_dir=compiler_outputs_dir, assist_overlay=overlay),
        **findings_executors(
            findings_store=findings_store,
            plan_inbox=plan_inbox,
            compiler_outputs_dir=compiler_outputs_dir,
            index=index,
            view_service=view_service,
            assist_overlay=overlay,
        ),
        **plan_documents_executors(
            plan_inbox=plan_inbox,
            compiler_outputs_dir=compiler_outputs_dir,
            index=index,
            image_reads=plan_image_reads(assist),
        ),
        **plan_consistency_executors(plan_inbox=plan_inbox),
        **plan_overview_executors(
            plan_inbox=plan_inbox,
            compiler_outputs_dir=compiler_outputs_dir,
            image_reads=plan_image_reads(assist),
        ),
        **member_plan_executors(
            plan_inbox=plan_inbox,
            compiler_outputs_dir=compiler_outputs_dir,
            index=index,
            image_reads=plan_image_reads(assist),
        ),
        **requirement_plan_executors(
            plan_inbox=plan_inbox,
            compiler_outputs_dir=compiler_outputs_dir,
            index=index,
            image_reads=plan_image_reads(assist),
            assist_overlay=overlay,
        ),
        **findings_pending_executors(
            findings_store=findings_store,
            plan_inbox=plan_inbox,
            compiler_outputs_dir=compiler_outputs_dir,
            index=index,
            image_reads=plan_image_reads(assist),
            assist_overlay=overlay,
        ),
        **assist_executors(assist),
        **plan_image_executors(assist, plan_inbox=plan_inbox),
        **skeleton_executors(compiler_outputs_dir=compiler_outputs_dir),
        **beam_executors(compiler_outputs_dir=compiler_outputs_dir),
        **foundation_executors(compiler_outputs_dir=compiler_outputs_dir),
        **dict(executors or {}),
    }
    for capability_id in PER_DRAWING_EXTRACTORS:
        if capability_id in bound:
            bound[capability_id] = per_drawing(
                capability_id, bound[capability_id], lambda: drawing_catalog(compiler_outputs_dir),
            )
    for spec, disposition, enabled_hint in _catalog_specs():
        executor = bound.get(spec.capability_id)
        if executor is None:
            executor = not_enabled_executor(spec.capability_id)
            enabled = False
        else:
            enabled = bool(getattr(executor, "enabled", enabled_hint))
        registry.register(
            spec, executor, disposition=disposition, enabled=enabled,
        )
    return registry


def _catalog_specs() -> tuple[tuple[CapabilitySpec, str, bool], ...]:
    search_policy = page_policy(SEARCH_TEXT_MAX_ITEMS)
    extract_policy = ResultSizePolicy(max_items=50, max_bytes=65536, overflow="fail")
    intake_policy = ResultSizePolicy(
        max_items=80, max_bytes=65536, overflow="truncate_with_warning",
    )
    rows: list[tuple[CapabilitySpec, str, bool]] = []
    census_policy = ResultSizePolicy(
        max_items=80, max_bytes=INLINE_BUDGET, overflow="truncate_with_warning",
    )
    region_policy = page_policy(REGION_MAX_LIMIT)
    identity_policy = page_policy(ENVELOPE_ITEM_LIMIT)
    # Every emitted ref is returned, in three copies (~230 bytes per published
    # candidate), so a whole-project run goes over the inline budget and is
    # flagged.
    specialist_ground_policy = ResultSizePolicy(
        max_items=800, max_bytes=INLINE_BUDGET, overflow="truncate_with_warning",
    )
    rows.append((_search_text_spec(search_policy), "llm", True))
    rows.append((_axis_grid_spec(extract_policy), "internal", True))
    rows.append((_sheet_census_spec(census_policy), "llm", True))
    rows.append((_region_extractor_spec(region_policy), "internal", True))
    rows.append((_title_block_extractor_spec(extract_policy), "internal", True))
    rows.append((_annotation_object_end_spec(identity_policy), "llm", True))
    rows.append((_pingfa_beam_mark_spec(identity_policy), "llm", True))
    rows.append((_storey_elevation_system_spec(identity_policy), "llm", True))
    rows.append((_column_schedule_table_spec(identity_policy), "llm", True))
    rows.append((_door_window_schedule_spec(identity_policy), "llm", True))
    rows.append((_section_index_reconcile_spec(identity_policy), "llm", True))
    rows.append((
        _structure_specialist_ground_spec(specialist_ground_policy),
        "internal",
        True,
    ))
    rows.append((column_extractor_spec(), "llm", True))
    rows.append((wall_extractor_spec(), "llm", True))
    rows.append((slab_extractor_spec(), "llm", True))
    rows.append((project_skeleton_spec(), "llm", True))
    rows.append((beam_extractor_spec(), "llm", True))
    rows.append((foundation_extractor_spec(), "llm", True))
    for capability_id, discipline, purpose in _EXTRACT_STUBS:
        rows.append((
            _extract_spec(capability_id, discipline, purpose, extract_policy),
            "llm",
            False,
        ))
    rows.append((_measure_spec(), "llm", True))
    rows.append((
        _admin_spec(
            "extract.parser_pack_ground",
            "deterministic_extract",
            "import a parser-pack into Ground (admin)",
        ),
        "admin",
        False,
    ))
    rows.append((
        _admin_spec(
            "compute.ground_index",
            "deterministic_compute",
            "rebuild the Ground locator index (admin)",
        ),
        "admin",
        False,
    ))
    for capability_id, purpose in _INTERNAL_COMPUTE:
        category = (
            "deterministic_extract"
            if capability_id.endswith(("rectilinear_cells", "atomic_faces"))
            else "deterministic_compute"
        )
        rows.append((_internal_spec(capability_id, category, purpose), "internal", False))
    rows.append((_plan_intake_spec(intake_policy), "internal", True))
    plan_policy = ResultSizePolicy(
        max_items=20, max_bytes=INLINE_BUDGET, overflow="truncate_with_warning",
    )
    review_policy = ResultSizePolicy(
        max_items=20, max_bytes=INLINE_BUDGET, overflow="truncate_with_warning",
    )
    rows.append((_plan_list_spec(page_policy(CARD_LIMIT)), "llm", True))
    rows.append((_plan_read_spec(page_policy(PLAN_READ_LIMIT_MAX)), "llm", True))
    rows.append((_plan_sections_spec(page_policy(CARD_LIMIT)), "llm", True))
    rows.append((_plan_search_spec(page_policy(CARD_LIMIT)), "llm", True))
    rows.append((_plan_cross_check_spec(plan_policy), "llm", True))
    rows.append((plan_consistency_scan_spec(), "llm", True))
    rows.append((plan_overview_check_spec(), "llm", True))
    rows.append((_full_plan_review_spec(page_policy(MAX_FINDING_CARDS)), "llm", True))
    rows.append((_drawing_evidence_for_plan_spec(page_policy(MAX_EVIDENCE_CARDS)), "llm", True))
    rows.append((member_against_plan_spec(), "llm", True))
    rows.append((requirements_against_plan_spec(), "llm", True))
    rows.append((_plan_annotation_spec(review_policy), "llm", True))
    rows.append((_findings_record_spec(review_policy), "llm", True))
    rows.append((_findings_list_spec(page_policy(LIST_LIMIT_MAX)), "llm", True))
    rows.append((findings_pending_spec(), "llm", True))
    rows.append((_catalog_documents_spec(review_policy), "llm", True))
    rows.append((_plan_locate_spec(page_policy(LOCATE_LIMIT_MAX)), "llm", True))
    rows.append((assist_resolve_spec(), "llm", True))
    rows.append((plan_read_images_spec(), "llm", True))
    return tuple(rows)


def _search_text_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="ground.search_text",
        version="1.0.0",
        category="ground_query",
        discipline="common",
        purpose=(
            "search drawing-fact text and return summaries for closed-set admission; "
            f"drawing_ids 必填（1～{DRAWING_IDS_MAX} 张，drawing_id 或标题栏图号如 06/33），只在这几张图里查，"
            "其他图上还有命中时提示条数和图号；命中带 drawing_id 和图号 formal_number；"
            f"limit 默认且最多 {SEARCH_TEXT_MAX_ITEMS}，超出按 {SEARCH_TEXT_MAX_ITEMS} 返回，"
            "不分页，要看其余命中请换更具体的 text"
        ),
        input_schema=SEARCH_TEXT_INPUT,
        output_schema=envelope_output_schema(GROUND_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("GroundFact",),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "capability_not_enabled"),
        evidence_requirements=("permission_header", "scope"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _axis_grid_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="extract.axis_grid",
        version="1.0.0",
        category="deterministic_extract",
        discipline="common",
        purpose="assemble an axis grid from imported drawing facts",
        input_schema=FACT_REFS_INPUT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("GroundFact",),
        emits=("GroundFact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "precondition_missing"),
        evidence_requirements=("permission_header", "closed_fact_refs", "scope"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _sheet_census_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="extract.sheet_census",
        version="1.0.0",
        category="deterministic_extract",
        discipline="common",
        purpose="census the project sheet list (count, drawing_id, title); not per-sheet region frames",
        input_schema=CLOSED_OBJECT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("catalog_source",),
        emits=("GroundFact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "compiler_catalog_unavailable", "unknown_project"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _region_extractor_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="extract.region_extractor",
        version="1.0.0",
        category="deterministic_extract",
        discipline="common",
        purpose=(
            "extract per-sheet working-set frames (title-block/detail/notes boxes); "
            "not the project sheet census; "
            f"每页 limit 默认 {REGION_DEFAULT_LIMIT}，最多 {REGION_MAX_LIMIT}，"
            f"超出按 {REGION_MAX_LIMIT} 返回，翻页用 page"
        ),
        input_schema=REGION_INPUT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("catalog_source", "GroundFact"),
        emits=("GroundFact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "compiler_catalog_unavailable", "unknown_project"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _title_block_extractor_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="extract.title_block_extractor",
        version="1.0.0",
        category="deterministic_extract",
        discipline="common",
        purpose="extract title-block fields",
        input_schema=CLOSED_OBJECT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("catalog_source", "GroundFact"),
        emits=("GroundFact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "compiler_catalog_unavailable", "unknown_project"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _annotation_object_end_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="extract.annotation_object_end",
        version="1.0.0",
        category="deterministic_extract",
        discipline="common",
        purpose=(
            "bind annotation indicator paths at the object end only; unpaired stays unpaired; "
            + IDENTITY_PAGE_NOTE
        ),
        input_schema=DRAWING_FACT_PAGE_INPUT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("catalog_source", "GroundFact"),
        emits=("GroundFact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "compiler_catalog_unavailable"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _pingfa_beam_mark_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="extract.pingfa_beam_mark",
        version="1.0.0",
        category="deterministic_extract",
        discipline="structure",
        purpose=(
            "parse 22G101 drawing beam marks into drawing facts (not plan-side); no LLM; "
            + IDENTITY_PAGE_NOTE
        ),
        input_schema=DRAWING_FACT_PAGE_INPUT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("catalog_source", "GroundFact"),
        emits=("GroundFact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "compiler_catalog_unavailable"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _storey_elevation_system_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="extract.storey_elevation_system",
        version="1.0.0",
        category="deterministic_extract",
        discipline="common",
        purpose="report architecture and structure storey heights side by side; discrepancies are not adjudicated",
        input_schema=CLOSED_OBJECT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("catalog_source", "GroundFact"),
        emits=("GroundFact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "compiler_catalog_unavailable"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _column_schedule_table_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="extract.column_schedule_table",
        version="1.0.0",
        category="deterministic_extract",
        discipline="structure",
        purpose=(
            "extract 22G101 column-schedule identity rows (mark/section/elevation); "
            "do not copy onto plan; " + IDENTITY_PAGE_NOTE
        ),
        input_schema=DRAWING_FACT_PAGE_INPUT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("catalog_source", "GroundFact"),
        emits=("GroundFact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "compiler_catalog_unavailable"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _door_window_schedule_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="extract.door_window_schedule_extractor",
        version="1.0.0",
        category="deterministic_extract",
        discipline="architecture",
        purpose=(
            "project compiler door/window schedule identity rows (mark/width/height); "
            "do not copy onto plan; " + IDENTITY_PAGE_NOTE
        ),
        input_schema=DRAWING_FACT_PAGE_INPUT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("catalog_source", "GroundFact"),
        emits=("GroundFact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "compiler_catalog_unavailable"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _section_index_reconcile_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="extract.section_index_reconcile",
        version="1.0.0",
        category="deterministic_extract",
        discipline="common",
        purpose=(
            "reconcile index circles to sheet numbers; unbound stays unbound with reason; "
            + IDENTITY_PAGE_NOTE
        ),
        input_schema=DRAWING_FACT_PAGE_INPUT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("catalog_source", "GroundFact"),
        emits=("GroundFact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "compiler_catalog_unavailable"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _extract_spec(
    capability_id: str,
    discipline: str,
    purpose: str,
    policy: ResultSizePolicy,
) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=capability_id,
        version="1.0.0",
        category="deterministic_extract",
        discipline=discipline,
        purpose=purpose,
        input_schema=FACT_REFS_INPUT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("GroundFact",),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "capability_not_enabled"),
        evidence_requirements=("permission_header", "closed_fact_refs", "scope"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _structure_specialist_ground_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="extract.structure_specialist_ground",
        version="1.0.0",
        category="deterministic_extract",
        discipline="structure",
        purpose=(
            "publish every contract-valid, drawing-authoritative P0-P2 structure "
            "specialist candidate for model review; confidence only marks "
            "deterministic decision eligibility"
        ),
        input_schema=CLOSED_OBJECT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("catalog_source",),
        emits=("GroundFact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema", "catalog_source"),
        failure_modes=("invalid_input", "compiler_catalog_unavailable"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _measure_spec() -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="compute.measure_distance",
        version="1.0.0",
        category="deterministic_compute",
        discipline="common",
        purpose="measure distance between two drawing facts",
        input_schema=MEASURE_INPUT,
        output_schema=envelope_output_schema(MEASURE_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("GroundFact",),
        emits=("DeterministicDerivation",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "execution_failed"),
        evidence_requirements=("permission_header", "closed_fact_refs", "scope"),
        derivation_outputs=("DeterministicDerivation",),
    )


def _admin_spec(capability_id: str, category: str, purpose: str) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=capability_id,
        version="1.0.0",
        category=category,
        discipline="common",
        purpose=purpose,
        input_schema=ADMIN_INPUT,
        output_schema=CLOSED_OBJECT,
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("GroundFact",),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="high",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("capability_not_enabled",),
        evidence_requirements=("admin_authority",),
        derivation_outputs=("none",),
    )


def _internal_spec(capability_id: str, category: str, purpose: str) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=capability_id,
        version="1.0.0",
        category=category,
        discipline="common",
        purpose=purpose,
        input_schema=CLOSED_OBJECT,
        output_schema=CLOSED_OBJECT,
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("geometry_values",),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="high",
        timeout_seconds=10,
        validators=("input_schema", "output_schema"),
        invalidation=("capability", "schema"),
        failure_modes=("capability_not_enabled",),
        evidence_requirements=("caller_supplied_closed_values",),
        derivation_outputs=("none",),
    )


def _plan_intake_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="plan.intake",
        version="1.0.0",
        category="deterministic_extract",
        discipline="common",
        purpose="parse inbox plan documents into plan facts",
        input_schema=PLAN_INTAKE_INPUT,
        output_schema=envelope_output_schema(EXTRACT_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("inbox_reference",),
        emits=("GroundFact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="medium",
        timeout_seconds=300,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "unknown_inbox_entry"),
        evidence_requirements=("permission_header", "scope"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _plan_query_spec(
    capability_id: str,
    purpose: str,
    input_schema: dict[str, Any],
    policy: ResultSizePolicy,
    *,
    category: str = "ground_query",
    read_only: bool = True,
    data_properties: Mapping[str, Any] = PLAN_DATA_PROPERTIES,
) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=capability_id,
        version="1.0.0",
        category=category,
        discipline="common",
        purpose=purpose,
        input_schema=input_schema,
        output_schema=envelope_output_schema(data_properties),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("GroundFact",),
        emits=(),
        read_only=read_only,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema"),
        failure_modes=("invalid_input", "precondition_missing"),
        evidence_requirements=("permission_header", "scope"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _plan_list_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return _plan_query_spec(
        "plan.list",
        "list ingested construction-plan documents (plan-side); limit 最多 20，超出按 20 返回，不分页",
        PLAN_LIST_INPUT,
        policy,
    )


def _plan_sections_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return _plan_query_spec(
        "plan.sections",
        "list construction-plan chapter tree (plan-side); 只列前 20 节，不分页",
        PLAN_SECTIONS_INPUT, policy,
    )


def _plan_search_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return _plan_query_spec(
        "plan.search",
        "检索方案参数和正文（正文命中带逐字原文和章节路径）；limit 最多 20，超出按 20 返回，不分页",
        PLAN_SEARCH_INPUT,
        policy,
    )


def _plan_read_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return _plan_query_spec(
        "plan.read",
        "read paginated source-grounded plan paragraphs without extracting plan parameters; "
        "每页 limit 最多 50，超出按 50 返回",
        PLAN_READ_INPUT,
        policy,
        data_properties=PLAN_READ_DATA_PROPERTIES,
    )


def _plan_cross_check_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return _plan_query_spec(
        "plan.cross_check",
        "recompute plan-versus-drawing findings (plan-side vs drawing)",
        PLAN_CROSS_INPUT,
        policy,
        category="deterministic_compute",
    )


def _full_plan_review_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return _plan_query_spec(
        "review.full_plan_against_drawings",
        "export the full plan-vs-drawings comparison of one ingested construction plan: "
        "覆盖概览（方案参数与图纸候选对账，多数条目待复核），不等于审查完成；"
        f"每页 filters.limit 最多 {MAX_FINDING_CARDS}，超出按 {MAX_FINDING_CARDS} 返回，翻页用 filters.offset",
        FULL_PLAN_REVIEW_INPUT,
        policy,
        category="deterministic_compute",
    )


def _drawing_evidence_for_plan_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return _plan_query_spec(
        "review.drawing_evidence_for_plan",
        "read drawing-parsed facts for a model comparing the original plan document; "
        "先用 filters 缩小范围，"
        f"每页 filters.limit 最多 {MAX_EVIDENCE_CARDS}，超出按 {MAX_EVIDENCE_CARDS} 返回，翻页用 filters.offset；"
        "不能直接判定的卡片带 decision_eligibility_reasons；"
        "没有取值的通则（note.general）不单独占页：按属性组筛时随页带上主题相关的通则、"
        f"只按图号筛时带上该图通则，可判卡片翻完前每页至多 {RELATED_NOTES_PER_PAGE} 条、排在可判卡片之后；"
        "filters.properties 写 note.general 只看通则，也可用 ground.search_text 按原文检索",
        DRAWING_EVIDENCE_FOR_PLAN_INPUT,
        policy,
        category="ground_query",
    )


def _plan_annotation_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="plan.annotate_review",
        version="1.0.0",
        category="view",
        discipline="common",
        purpose=(
            "create a self-contained native Word-comment copy from model-reviewed "
            "plan findings without Office or OfficeCLI; never modify the inbox source; "
            "comment author is platform-fixed to CADH and cannot be model-supplied"
        ),
        input_schema=PLAN_ANNOTATE_INPUT,
        output_schema=envelope_output_schema(PLAN_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("inbox_reference",),
        emits=("Artifact",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=False,
        risk="medium",
        timeout_seconds=120,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "capability", "schema", "inbox_reference"),
        failure_modes=("invalid_input", "not_found", "precondition_missing"),
        evidence_requirements=("permission_header", "scope", "inbox_reference"),
        derivation_outputs=("Artifact",),
        result_size_policy=policy,
    )


def _findings_record_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="review.findings.record",
        version="1.0.0",
        category="view",
        discipline="common",
        purpose=(
            "记录模型审查方案得出的问题，每条必须带方案原文引用和图纸证据"
            "（图号 + CAD handle / fact_ref / object_ref）；"
            "只写审查问题库，不写进图纸事实库。上限：findings≤20 条，withdraw_finding_ids≤20 条；"
            "title≤60 字，label≤16 字，reason≤400 字，suggestion≤200 字，quote≤200 字，"
            "note≤120 字；evidence 1～6 项（仅 plan_internal 可省略），"
            "每项 handles、fact_refs、object_refs 去重后各只解析前 12 个"
        ),
        input_schema=REVIEW_FINDINGS_RECORD_INPUT,
        output_schema=envelope_output_schema(RECORD_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("inbox_reference", "GroundFact"),
        emits=("ReviewFinding",),
        read_only=False,
        deterministic=True,
        idempotent=True,
        concurrency_safe=False,
        risk="low",
        timeout_seconds=60,
        validators=("input_schema", "output_schema"),
        invalidation=("review_findings", "inbox_reference"),
        failure_modes=(
            "invalid_input", "not_found", "precondition_missing",
            "quote_not_found", "evidence_unresolved", "absence_contradicted",
        ),
        evidence_requirements=("permission_header", "scope", "inbox_reference"),
        derivation_outputs=("ReviewFinding",),
        result_size_policy=policy,
    )


def _findings_list_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="review.findings.list",
        version="1.0.0",
        category="view",
        discipline="common",
        purpose=(
            "列出已记录的审查问题卡片（不含坐标），可按方案、图纸、严重度、状态过滤，"
            "附按严重度和按图纸的计数；limit 默认 20，最多 50，超出按 50 返回"
        ),
        input_schema=REVIEW_FINDINGS_LIST_INPUT,
        output_schema=envelope_output_schema(LIST_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("ReviewFinding",),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("review_findings",),
        failure_modes=("invalid_input", "precondition_missing"),
        evidence_requirements=("permission_header", "scope"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _catalog_documents_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="ui.catalog.documents",
        version="1.0.0",
        category="view",
        discipline="common",
        purpose=(
            "列出当前工程里用户上传的资料（施工方案等）和图纸集概况；"
            "回答“我上传了什么、你在看哪份”之前先调用。方案图片有转写的按转写、标“图片转写·待核对”，"
            "未转写的内容未核对"
        ),
        input_schema=CATALOG_DOCUMENTS_INPUT,
        output_schema=envelope_output_schema(DOCUMENTS_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("inbox_reference", "GroundFact"),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "inbox_reference"),
        failure_modes=("invalid_input", "precondition_missing"),
        evidence_requirements=("permission_header", "scope"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


def _plan_locate_spec(policy: ResultSizePolicy) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id="plan.locate",
        version="1.0.0",
        category="ground_query",
        discipline="common",
        purpose=(
            "把方案某段原文对应到图纸上的候选证据（图号、图名、原文、handle、fact_ref），"
            "只给候选，不下结论；paragraph_id 与 query 至少给一个，query≤200 字，"
            "limit 默认 10，最多 20，超出按 20 返回"
        ),
        input_schema=PLAN_LOCATE_INPUT,
        output_schema=envelope_output_schema(LOCATE_DATA_PROPERTIES),
        scopes=ALL_SCOPE_FIELDS,
        prerequisites=(),
        consumes=("inbox_reference", "GroundFact"),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("ground", "inbox_reference"),
        failure_modes=("invalid_input", "not_found", "precondition_missing"),
        evidence_requirements=("permission_header", "scope"),
        derivation_outputs=("none",),
        result_size_policy=policy,
    )


__all__ = [
    "APPROVED_GROUND_WRITERS",
    "CONSTITUTION_CAPABILITY_IDS",
    "build_full_catalog",
]
